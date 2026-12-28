"""Schedule fixed HTTP traffic from outside the measured event loop."""

import argparse
import asyncio
from collections import Counter
from contextlib import suppress
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic_ns
from uuid import uuid4

from fixture import DIGEST, HOST
from observation import MODES, TRACED
from workload import SCENARIOS, digest, job_ids, selected, settings

SECOND = 1_000_000_000


@dataclass(frozen=True)
class Traffic:
    warmup: int = 20
    measured: int = 120
    period_ns: int = 25_000_000
    connections: int = 8
    queue: int = 8
    timeout_ns: int = 2 * SECOND


async def greeting(port, name):
    reader, writer = await asyncio.open_connection(HOST, port)
    try:
        writer.write(
            f"GET /hello/{name} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        headers, _, body = (await reader.read()).partition(b"\r\n\r\n")
        digest = sha256(body).hexdigest()
        if not headers.startswith(b"HTTP/1.1 200 "):
            return "wrong_status", digest
        if body != f"Hello, {name}".encode():
            return "wrong_body", digest
        return "ok", digest
    finally:
        writer.close()
        await writer.wait_closed()


async def dispatch(port, row, slots, timeout_ns):
    deadline = row["scheduled_ns"] + timeout_ns
    try:
        async with asyncio.timeout((deadline - monotonic_ns()) / SECOND):
            async with slots:
                now = monotonic_ns()
                if now >= deadline:
                    raise TimeoutError
                row["start_ns"] = now
                row["result"], row["sha256"] = await greeting(port, row["id"])
    except TimeoutError:
        row["result"] = "timeout"
    except ConnectionRefusedError:
        row["result"] = "refused"
    except OSError:
        row["result"] = "connection_error"
    row["finish_ns"] = monotonic_ns()
    # A busy generator can resume after the cutoff before its timeout fires.
    if row["finish_ns"] > deadline:
        row["result"] = "timeout"


def names(prefix, count):
    return [f"{prefix}{i + 1:04}" for i in range(count)]


async def phase(port, plan, prefix, count):
    slots = asyncio.Semaphore(plan.connections)
    pending = set()
    rows = []
    async with asyncio.TaskGroup() as group:
        origin = monotonic_ns()
        for i, name in enumerate(names(prefix, count)):
            due = origin + i * plan.period_ns
            while (remaining := due - monotonic_ns()) > 0:
                await asyncio.sleep(remaining / SECOND)
            now = monotonic_ns()
            row = dict(
                id=name,
                scheduled_ns=due,
                release_ns=now,
                start_ns=None,
                outstanding=len(pending),
                sha256=None,
            )
            rows.append(row)
            if now >= due + plan.timeout_ns:
                row.update(result="timeout", finish_ns=now)
            elif len(pending) >= plan.connections + plan.queue:
                row.update(result="overflow", finish_ns=now)
            else:
                task = group.create_task(dispatch(port, row, slots, plan.timeout_ns))
                pending.add(task)
                task.add_done_callback(pending.discard)
    return rows


def percentile(values, rank):
    return sorted(values)[(len(values) * rank - 1) // 100] if values else None


def summary(rows, plan, prefix, count):
    if [r["id"] for r in rows] != names(prefix, count):
        raise ValueError("missing, duplicated or misplaced client receipts")
    errors = Counter(row["result"] for row in rows)
    completed = errors.pop("ok", 0)
    elapsed = max(
        len(rows) * plan.period_ns,
        max(r["finish_ns"] for r in rows) - rows[0]["scheduled_ns"],
    )
    lag = [r["release_ns"] - r["scheduled_ns"] for r in rows]
    starts = [r for r in rows if r["start_ns"] is not None]
    delay = [r["start_ns"] - r["scheduled_ns"] for r in starts]
    return dict(
        offered=len(rows),
        dispatched=len(starts),
        completed=completed,
        errors=dict(errors),
        completed_per_second=completed * SECOND / elapsed,
        late_releases=sum(t >= plan.period_ns for t in lag),
        generator_p50_ns=percentile(lag, 50),
        generator_p95_ns=percentile(lag, 95),
        generator_max_ns=max(lag),
        dispatch_delay_p95_ns=percentile(delay, 95),
        results_sha256=sha256(
            "".join(
                f"{r['id']} {r['sha256']}\n" for r in rows if r["result"] == "ok"
            ).encode()
        ).hexdigest(),
    )


async def receive(process, capture_id):
    async with asyncio.timeout(10):
        raw = await process.stdout.readline()
    if not raw:
        raise EOFError
    message = json.loads(raw)
    if message.pop("capture_id") != capture_id:
        raise ValueError("mismatched capture ID")
    return message


async def bracket(process, capture_id, phase):
    before = monotonic_ns()
    process.stdin.write(f"{phase}\n".encode())
    await process.stdin.drain()
    mark = await receive(process, capture_id)
    after = monotonic_ns()
    if mark["phase"] != phase:
        raise ValueError("mismatched clock bracket")
    return dict(
        **mark,
        before_ns=before,
        after_ns=after,
        uncertainty_ns=(after - before + 1) // 2,
    )


def offsets(marks):
    """Conservative intersection for a constant server minus client offset."""
    if len(marks) != 2:
        return None
    low = max(m["server_ns"] - m["after_ns"] for m in marks)
    high = min(m["server_ns"] - m["before_ns"] for m in marks)
    return [low, high] if low <= high else None


def analyze(warmup, measured, handlers, plan, valid):
    expected = Counter(r["id"] for r in warmup + measured)
    actual = Counter(event["id"] for event in handlers)
    problems = dict(
        missing=list((expected - actual).elements()),
        unexpected=list((actual - expected).elements()),
    )
    warm = summary(warmup, plan, "w", plan.warmup)
    result = summary(measured, plan, "r", plan.measured)
    complete = (
        valid and expected == actual and not warm["errors"] and not result["errors"]
    )
    if complete:
        for label, field in (("scheduled", "scheduled_ns"), ("dispatch", "start_ns")):
            result[f"{label}_p95_ns"] = percentile(
                [r["finish_ns"] - r[field] for r in measured], 95
            )
    return dict(
        complete=complete, handler_errors=problems, warmup=warm, measured=result
    )


def work_complete(server, scenario, warmup, measured):
    config = settings(scenario)
    jobs = server.get("completed_jobs", [])
    split = server.get("warmup_jobs")

    def expected(rows):
        return sorted(job for row in rows for job in job_ids(row["id"], config))

    return (
        server.get("work") == config
        and type(split) is int
        and 0 <= split <= len(jobs)
        and sorted(jobs[:split]) == expected(warmup)
        and sorted(jobs[split:]) == expected(measured)
        and server.get("jobs_sha256") == digest(jobs)
    )


def ordered(event, scenario):
    keys = ["enter_ns"]
    upstream = settings(scenario)["upstream_ns"]
    if upstream and selected(event["id"]):
        keys.append("ack_ns")
        if (
            not 0
            < event.get("peer_wait_ns", 0)
            <= event.get("ack_ns", 0) - event["enter_ns"]
        ):
            return False
    elif "ack_ns" in event or "peer_wait_ns" in event:
        return False
    keys.extend(["ready_before_ns", "ready_ns", "resume_ns", "exit_ns"])
    times = [event.get(key) for key in keys]
    return all(type(t) is int for t in times) and times == sorted(times)


def valid_queue(report, server):
    # Service archives created before the queue experiment have neither field.
    if "queue_policy" not in report:
        return "queue_policy" not in server and "submitted_high_water" not in server
    policy = report["queue_policy"]
    peak = server.get("submitted_high_water")
    jobs = server.get("completed_jobs", [])
    if (
        policy not in ("all", "bounded")
        or server.get("queue_policy") != policy
        or type(peak) is not int
    ):
        return False
    if not jobs:
        return peak == 0
    batch = settings(report["scenario"])["jobs"]
    return peak == min(2, batch) if policy == "bounded" else batch <= peak <= len(jobs)


def recompute(report):
    plan = Traffic(**report["traffic"])
    mode, scenario = report["mode"], report["scenario"]
    server = report["server"]
    marks = report["brackets"]
    bounds = offsets(marks)
    rows = report["receipts"]
    warmup, measured = rows[: plan.warmup], rows[plan.warmup :]
    handlers = server.get("handlers", [])
    work_ok = work_complete(server, scenario, warmup, measured)
    valid = (
        bounds is not None
        and bounds == report["server_minus_client_ns"]
        and report["control_error"] is None
        and report["server_exit"] == 0
        and server.get("mode") == mode
        and server.get("wakeframe_loaded") is (mode in TRACED)
        and work_ok
        and valid_queue(report, server)
        and all(ordered(event, scenario) for event in handlers)
        and all(
            row["sha256"] == sha256(f"Hello, {row['id']}".encode()).hexdigest()
            for row in rows
            if row["result"] == "ok"
        )
    )
    result = analyze(warmup, measured, handlers, plan, valid)
    result["work_complete"] = work_ok
    return result


async def run(
    example=None, plan=Traffic(), *, scenario="idle", mode="off", queue_policy="all"
):
    capture_id = uuid4().hex
    command = [sys.executable, str(Path(__file__).with_name("server.py")), capture_id]
    command.extend(
        ["--scenario", scenario, "--mode", mode, "--queue-policy", queue_policy]
    )
    if example:
        command.extend(["--example", str(example)])
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=8 * 1024 * 1024,
    )
    marks = []
    server = {}
    failure = None
    try:
        port = (await receive(process, capture_id))["port"]
        warmup = await phase(port, plan, "w", plan.warmup)
        # Losing the child after startup must never shorten the offered load.
        try:
            marks.append(await bracket(process, capture_id, "start"))
        except (EOFError, ConnectionError, TimeoutError, ValueError) as error:
            failure = f"start: {type(error).__name__}"
        measured = await phase(port, plan, "r", plan.measured)
        if marks:
            try:
                marks.append(await bracket(process, capture_id, "stop"))
                server = await receive(process, capture_id)
                await asyncio.wait_for(process.wait(), 10)
            except (EOFError, ConnectionError, TimeoutError, ValueError) as error:
                failure = f"stop: {type(error).__name__}"
    finally:
        process.stdin.close()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.wait()
    report = dict(
        capture_id=capture_id,
        mode=mode,
        scenario=scenario,
        queue_policy=queue_policy,
        traffic=asdict(plan),
        backend="aiohttp" if example else "stdlib",
        example_sha256=DIGEST if example else None,
        brackets=marks,
        server_minus_client_ns=offsets(marks),
        server_exit=process.returncode,
        control_error=failure,
        server=server,
        receipts=warmup + measured,
    )
    report["summary"] = recompute(report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--example", type=Path, help="pinned copy of web_srv.py")
    parser.add_argument("--scenario", choices=SCENARIOS, default="idle")
    parser.add_argument("--mode", choices=MODES, default="off")
    args = parser.parse_args()
    report = asyncio.run(
        run(args.example, scenario=args.scenario, mode=args.mode), debug=False
    )
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["summary"]["complete"] else 1)
