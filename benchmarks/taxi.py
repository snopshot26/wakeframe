"""Measure queue lag and tracing cost on one month of real pickup zone IDs."""

import argparse
from array import array
import asyncio
from collections import Counter
from contextlib import nullcontext
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

SHA256 = "b79cccf5fd3719b4412973c7253aee5b5882d1548449a2776fd4d12aaf94a880"
FIELDS = "pair,engine,mode,queue,cpu_ms,wall_ms,peak_ms,probes,callbacks".split(",")
CHUNK = 64


async def replay(zones, reference, mode, queue):
    from wakeframe import Wakeframe

    loop = asyncio.get_running_loop()
    counts = [0] * (max(reference) + 1)

    def count(start):
        for zone in zones[start : start + CHUNK]:
            counts[zone] += 1

    scope = (
        nullcontext()
        if mode == "off"
        else Wakeframe(
            name=queue, probes_only=mode == "probes", interval_ms=2, capacity=65536
        )
    )
    with scope as capture:
        cpu = time.process_time_ns()
        start = time.perf_counter_ns()
        for index in range(0, len(zones), CHUNK):
            loop.call_soon(count, index)
            if queue == "bounded" and (index // CHUNK + 1) % 64 == 0:
                await asyncio.sleep(0)
        await asyncio.sleep(0)  # drain the remaining count callbacks
        wall = time.perf_counter_ns() - start
        cpu = time.process_time_ns() - cpu
        await asyncio.sleep(0.01)  # let a delayed probe resume before exit

    if {k: n for k, n in enumerate(counts) if n} != reference:
        raise ValueError("Pickup histogram changed")
    result = dict(mode=mode, queue=queue, cpu_ms=cpu / 1e6, wall_ms=wall / 1e6)
    if capture is None:
        return result, None
    run = capture.report()["runs"][0]
    if not run["probes"] or run["dropped_callbacks"] or run["dropped_probes"]:
        raise ValueError("Incomplete recording")
    if mode == "full" and run["callbacks"] < (len(zones) + CHUNK - 1) // CHUNK:
        raise ValueError("Missing callbacks")
    result.update(
        peak_ms=max(p["lag_ms"] for p in run["probes"]),
        probes=len(run["probes"]),
        callbacks=run["callbacks"],
    )
    return result, run


def child(args):
    sys.path.insert(0, str(args.engine.resolve()))
    raw = args.input.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("Unexpected pickup IDs")
    zones = array("H", raw)
    if sys.byteorder != "little":
        zones.byteswap()
    result, run = asyncio.run(replay(zones, Counter(zones), args.mode, args.queue))
    print(json.dumps([result, run if args.mode == "probes" else None]))


def measure(args):
    engines = [
        ("v0.7.0", args.baseline),
        ("current", Path(__file__).resolve().parents[1]),
    ]
    args.output.mkdir(parents=True)
    with (args.output / "times.csv").open("x", newline="") as f:
        writer = csv.DictWriter(f, FIELDS, lineterminator="\n")
        writer.writeheader()
        for pair in range(1, 9):
            runs = {}
            cases = [(label, path, "full") for label, path in engines]
            cases += [("current", engines[-1][1], mode) for mode in ("probes", "off")]
            queues = ["burst", "bounded"]
            for label, path, mode in cases[::-1] if pair % 2 == 0 else cases:
                for queue in queues[::-1] if pair in (3, 4, 7, 8) else queues:
                    raw = subprocess.check_output(
                        [
                            sys.executable,
                            __file__,
                            args.input,
                            args.output,
                            "--engine",
                            path,
                            "--mode",
                            mode,
                            "--queue",
                            queue,
                        ]
                    )
                    result, run = json.loads(raw)
                    writer.writerow(dict(result, pair=pair, engine=label))
                    f.flush()
                    if run:
                        runs[queue] = run
            if pair == 1:
                with (args.output / "pickup.json").open("x") as out:
                    json.dump(
                        dict(version=1, runs=[runs[q] for q in queues]), out, indent=2
                    )
                    out.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--baseline", type=Path)
    group.add_argument("--engine", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--mode", choices=("off", "probes", "full"), help=argparse.SUPPRESS
    )
    parser.add_argument("--queue", choices=("burst", "bounded"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.engine:
        child(args)
    else:
        measure(args)
