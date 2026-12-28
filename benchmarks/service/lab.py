"""Collect fresh runs or replay a complete, checksummed service experiment."""

import argparse
import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import sys

import client
from fixture import DIGEST
from observation import CAPACITY, DEBUG, INTERVAL_MS, MODES, TRACED, encode
from workload import SCENARIOS, job_ids


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, value):
    payload = encode(value)
    with path.open("xb") as f:
        f.write(payload)
    return sha256(payload).hexdigest()


_UNINDEXED = object()


def load(path, expected=_UNINDEXED):
    payload = path.read_bytes()
    if expected is not _UNINDEXED:
        require(
            sha256(payload).hexdigest() == expected,
            f"checksum mismatch for {path.name}",
        )
    data = json.loads(payload)
    require(encode(data) == payload, f"expected canonical JSON in {path.name}")
    return data


def host():
    cpu = platform.machine()
    memory = None
    if sys.platform == "linux":
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.is_file():
            for line in cpuinfo.read_text().splitlines():
                if line.startswith("model name"):
                    cpu = line.partition(":")[2].strip()
                    break
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return dict(cpu=cpu, logical_cpus=os.cpu_count(), physical_memory_bytes=memory)


def sequence(plan):
    modes, count = plan["modes"], plan["pairs"]
    require(
        type(plan["version"]) is int and plan["version"] in (1, 2),
        "unsupported experiment version",
    )
    require(plan["backend"] in ("aiohttp", "stdlib"), "invalid handler")
    require(
        plan["traffic"].keys() == asdict(client.Traffic()).keys()
        and all(
            type(n) is int and n >= (0 if k == "queue" else 1)
            for k, n in plan["traffic"].items()
        ),
        "invalid traffic",
    )
    require(type(count) is int and 1 <= count <= 1000, "expected 1 to 1000 repetitions")
    require(plan["scenario"] in SCENARIOS, "invalid scenario")
    require(
        isinstance(modes, list)
        and len(modes) in (1, 2)
        and all(m in MODES for m in modes),
        "invalid modes",
    )
    if plan["version"] == 2:
        require(
            plan.get("policies") == ["all", "bounded"]
            and plan["scenario"] == "burst"
            and len(modes) == 2
            and modes[0] == modes[1],
            "queue comparison requires burst and one mode",
        )
    else:
        require("policies" not in plan, "unexpected queue settings")
    for i in range(1, count + 1):
        order = list(enumerate(modes))
        for index, mode in order if i % 2 else reversed(order):
            yield i, f"{i:04}-{'ab'[index]}", mode


async def collect(
    root,
    scenario,
    modes,
    pairs=1,
    example=None,
    traffic=client.Traffic(),
    *,
    compare_queue=False,
):
    plan = dict(
        version=1,
        scenario=scenario,
        modes=modes,
        pairs=pairs,
        backend="aiohttp" if example else "stdlib",
        traffic=asdict(traffic),
        host=host(),
        collector_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    if compare_queue:
        require(len(modes) == 1, "choose one mode for the queue comparison")
        plan.update(version=2, modes=modes * 2, policies=["all", "bounded"])
    order = list(sequence(plan))
    root.mkdir(mode=0o700)
    index = {"plan": save(root / "plan.json", plan), "receipts": {}}
    for _, key, mode in order:
        folder = root / key
        folder.mkdir()
        policy = "bounded" if compare_queue and key.endswith("-b") else "all"
        report = await client.run(
            example, traffic, scenario=scenario, mode=mode, queue_policy=policy
        )
        trace = report["server"].pop("recording", None)
        if trace is not None:
            save(folder / "trace.json", trace)
        index["receipts"][key] = save(folder / "receipt.json", report)
    # An interrupted collection has no final index or an unreadable one.
    save(root / "index.json", index)


def verify_clocks(report, traffic):
    rows = report["receipts"]
    warmup, measured = rows[: traffic.warmup], rows[traffic.warmup :]
    for phase in (warmup, measured):
        origin = phase[0]["scheduled_ns"]
        for i, row in enumerate(phase):
            due, release, start, end = (
                row[k] for k in ("scheduled_ns", "release_ns", "start_ns", "finish_ns")
            )
            require(
                due == origin + i * traffic.period_ns and due <= release <= end,
                "invalid request schedule",
            )
            if start is not None:
                require(release <= start <= end, "invalid dispatch")
            if row["result"] == "ok":
                require(
                    start is not None and end <= due + traffic.timeout_ns,
                    "invalid successful reply",
                )
    if not report["summary"]["complete"]:
        return
    begin, end = report["brackets"]
    for mark, name in zip((begin, end), ("start", "stop")):
        width = mark["after_ns"] - mark["before_ns"]
        require(
            mark["phase"] == name
            and width >= 0
            and mark["uncertainty_ns"] == (width + 1) // 2,
            "invalid clock bracket",
        )
    require(
        max(r["finish_ns"] for r in warmup) <= begin["before_ns"]
        and begin["after_ns"] <= measured[0]["scheduled_ns"]
        and max(r["finish_ns"] for r in measured) <= end["before_ns"],
        "measurement outside clock brackets",
    )
    by_id = {r["id"]: r for r in rows}
    low, high = report["server_minus_client_ns"]
    for event in report["server"]["handlers"]:
        row = by_id[event["id"]]
        require(
            row["start_ns"] + low <= event["enter_ns"] <= row["finish_ns"] + high,
            "handler outside request",
        )
        if row["id"].startswith("r"):
            require(
                begin["server_ns"]
                <= event["enter_ns"]
                <= event["exit_ns"]
                <= end["server_ns"],
                "handler outside measurement",
            )
        else:
            require(event["exit_ns"] <= begin["server_ns"], "undrained warmup")


def verify_queue(report, previous_end):
    """Validate the single-host FIFO experiment against its independent clocks."""
    rows = report["receipts"]
    require(
        previous_end is None or rows[0]["scheduled_ns"] >= previous_end,
        "queue runs overlap or are out of order",
    )
    latest = max(row["finish_ns"] for row in rows)
    if not report["summary"]["complete"]:
        # A failed arm can lack readiness marks or an entire server reply.
        return latest
    server = report["server"]
    start, stop = report["brackets"]
    elapsed = server["elapsed_ns"]
    require(
        type(elapsed) is int and elapsed >= stop["server_ns"] - start["server_ns"] > 0,
        "elapsed time excludes part of measurement",
    )
    # Jobs were submitted immediately before set_result, in ready timestamp
    # order. The legacy job digest verifies membership, not FIFO order.
    events = sorted(server["handlers"], key=lambda event: event["ready_before_ns"])
    jobs = [job for event in events for job in job_ids(event["id"], server["work"])]
    require(server["completed_jobs"] == jobs, "jobs did not finish in FIFO order")
    return max(latest, stop["after_ns"])


def verify_trace(path, report, seen):
    mode, server = report["mode"], report["server"]
    if mode not in TRACED or not server:
        require(
            not path.exists() and "recording_sha256" not in server, "unexpected trace"
        )
        return None

    from wakeframe.recording import read_runs, unfinished_lag

    trace = load(path, server["recording_sha256"])
    require(path.stat().st_size == server["recording_bytes"], "trace size mismatch")
    (run,) = read_runs(path)
    require(
        run["name"] == "Service" and run == trace["runs"][0],
        "unexpected trace identity",
    )
    require(
        run["interval_ms"] == INTERVAL_MS
        and "next_deadline_ms" in run
        and "loop_impl" in run
        and server["capacity"] == CAPACITY
        and run["probes_only"] is (mode == "probes-only")
        and run.get("sample_ms") == (INTERVAL_MS if mode == "sampling" else None),
        "recording mode mismatch",
    )
    fingerprint = sha256(encode(run["probes"])).digest()
    require(fingerprint not in seen, "reused probe sequence")
    seen.add(fingerprint)
    start_low, start_high = server["origin_ns"]
    end_low, end_high = server["end_ns"]
    begin, end = report["brackets"]
    duration_ns = round(run["duration_ms"] * 1e6)
    # The recorder subtracts two floating-point values and rounds to 1 ns.
    require(
        start_low
        <= start_high
        <= begin["server_ns"]
        <= end["server_ns"]
        <= end_low
        <= end_high
        and end_low - start_high - 1000 <= duration_ns <= end_high - start_low + 1000,
        "trace outside origin bounds",
    )
    tail = unfinished_lag(run)[1]
    return dict(
        probes=len(run["probes"]),
        max_lag_ms=max((p["lag_ms"] for p in run["probes"]), default=None),
        unfinished_ms=tail,
        dropped_probes=run["dropped_probes"],
        dropped_callbacks=run["dropped_callbacks"],
        dropped_samples=run.get("dropped_samples"),
        sampling_failed=run.get("sampling_failed"),
        complete=bool(run["probes"])
        and not any(
            run.get(k)
            for k in (
                "dropped_callbacks",
                "dropped_samples",
                "dropped_probes",
                "sampling_failed",
            )
        )
        and tail == 0,
    )


def replay(root, pair=None):
    index = load(root / "index.json")
    plan = load(root / "plan.json", index["plan"])
    order = list(sequence(plan))
    require(pair is None or 1 <= pair <= plan["pairs"], "pair outside experiment")
    require(
        set(index["receipts"]) == {key for _, key, _ in order}, "incomplete experiment"
    )
    traffic = client.Traffic(**plan["traffic"])
    seen_ids, seen_rows, seen_traces = set(), set(), set()
    sources = {}
    environment = None
    results = []
    complete = True
    previous_end = None
    for i, key, mode in order:
        folder = root / key
        report = load(folder / "receipt.json", index["receipts"][key])
        capture_id = report["capture_id"]
        require(
            re.fullmatch("[0-9a-f]{32}", capture_id) and capture_id not in seen_ids,
            "invalid or reused capture ID",
        )
        seen_ids.add(capture_id)
        fingerprint = sha256(encode(report["receipts"])).digest()
        require(fingerprint not in seen_rows, "reused client receipts")
        seen_rows.add(fingerprint)
        require(
            report["mode"] == mode
            and report["scenario"] == plan["scenario"]
            and report["traffic"] == plan["traffic"]
            and report["backend"] == plan["backend"]
            and report["example_sha256"]
            == (DIGEST if plan["backend"] == "aiohttp" else None),
            "run differs from plan",
        )
        expected_policy = (
            "bounded" if plan["version"] == 2 and key.endswith("-b") else "all"
        )
        require(
            report.get("queue_policy", "all" if plan["version"] == 1 else None)
            == expected_policy,
            "queue differs from plan",
        )
        summary = client.recompute(report)
        require(encode(summary) == encode(report["summary"]), "summary mismatch")
        verify_clocks(report, traffic)
        if plan["version"] == 2:
            previous_end = verify_queue(report, previous_end)
        server = report["server"]
        if server:
            env = server["environment"]
            require(
                server["debug_threshold_ms"] == DEBUG.get(mode),
                "debug threshold mismatch",
            )
            require(
                sha256(encode(env["sources"])).hexdigest() == env["build_sha256"],
                "build checksum mismatch",
            )
            for name, digest in env["sources"].items():
                require(sources.setdefault(name, digest) == digest, "build changed")
            current = {
                k: v for k, v in env.items() if k not in ("sources", "build_sha256")
            }
            require(
                environment is None or current == environment, "environment changed"
            )
            environment = current
        trace = verify_trace(folder / "trace.json", report, seen_traces)
        complete &= summary["complete"] and (trace is None or trace["complete"])
        if pair is None or i == pair:
            results.append(
                dict(
                    run=key,
                    mode=mode,
                    capture_id=capture_id,
                    summary=summary,
                    trace=trace,
                    cpu_ns=server.get("cpu_ns"),
                    peak_rss_bytes=server.get("peak_rss_bytes"),
                    slow_callbacks_ms=server.get("slow_callbacks_ms"),
                    jobs=len(server.get("completed_jobs", [])),
                    jobs_sha256=server.get("jobs_sha256"),
                    queue_policy=report.get("queue_policy", "all"),
                    submitted_high_water=server.get("submitted_high_water"),
                )
            )
    return dict(archive_complete=complete, scenario=plan["scenario"], runs=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("collect")
    create.add_argument("directory", type=Path)
    create.add_argument("--example", type=Path)
    create.add_argument("--scenario", choices=SCENARIOS, default="idle")
    create.add_argument("--mode", choices=MODES, default="off")
    compare = create.add_mutually_exclusive_group()
    compare.add_argument("--compare-mode", choices=MODES)
    compare.add_argument(
        "--compare-queue",
        action="store_true",
        help="pair all-at-once and bounded submission for the burst scenario",
    )
    create.add_argument(
        "--pairs", type=int, default=1, help="repetitions, paired with --compare-mode"
    )
    show = actions.add_parser("replay")
    show.add_argument("directory", type=Path)
    show.add_argument("--pair", type=int)
    args = parser.parse_args()
    try:
        if args.action == "collect":
            modes = [args.mode] + ([args.compare_mode] if args.compare_mode else [])
            asyncio.run(
                collect(
                    args.directory,
                    args.scenario,
                    modes,
                    args.pairs,
                    args.example,
                    compare_queue=args.compare_queue,
                ),
                debug=False,
            )
        result = replay(args.directory, getattr(args, "pair", None))
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0 if result["archive_complete"] else 1
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        ImportError,
        EOFError,
        TimeoutError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        print(f"lab: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
