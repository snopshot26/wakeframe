"""Recompute the published queue experiment, retaining every failed arm."""

import argparse
import csv
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median
import sys
import tempfile

import client
import lab
from results.verify import extract, read

DATA = Path(__file__).resolve().parent / "results" / "queue"
BLOCKS = ("off", "probes-only", "probes-confirm")


def block(folder, name):
    plan = read(folder / "plan.json")
    mode = "off" if name == "off" else "probes-only"
    if (
        plan.get("version") != 2
        or plan["pairs"] != 8
        or plan["modes"] != [mode, mode]
        or plan["traffic"] != asdict(client.Traffic())
        or plan["backend"] != "aiohttp"
    ):
        raise ValueError("not the specified eight-pair HTTP experiment")
    runs = lab.replay(folder)["runs"]
    for index, run in enumerate(runs):
        report = read(folder / run["run"] / "receipt.json")
        server = report["server"]
        metrics = run["summary"]["measured"]
        trace = run["trace"] or {}
        ok = run["summary"]["complete"]
        yield dict(
            block=name,
            pair=index // 2 + 1,
            order=index % 2 + 1,
            policy=run["queue_policy"],
            capture_id=run["capture_id"],
            client_complete=ok,
            trace_complete=trace.get("complete"),
            offered=metrics["offered"],
            completed=metrics["completed"],
            errors=json.dumps(metrics["errors"], sort_keys=True),
            submitted_peak=run["submitted_high_water"],
            jobs=run["jobs"],
            scheduled_p95_ns=metrics.get("scheduled_p95_ns"),
            dispatch_p95_ns=metrics.get("dispatch_p95_ns"),
            per_second=metrics["completed_per_second"],
            server_elapsed_ns=server["elapsed_ns"],
            drained_per_second=metrics["completed"] * 1e9 / server["elapsed_ns"]
            if ok
            else None,
            generator_max_ns=metrics["generator_max_ns"],
            late_releases=metrics["late_releases"],
            cpu_ns=server["cpu_ns"],
            rss_bytes=server["peak_rss_bytes"],
            dropped_probes=trace.get("dropped_probes"),
            unfinished_ms=trace.get("unfinished_ms"),
            results_sha256=metrics["results_sha256"],
            jobs_sha256=run["jobs_sha256"],
        )


def effects(rows):
    pairs = {}
    for row in rows:
        arms = pairs.setdefault(row["pair"], {})
        policy = row["policy"]
        if policy in arms:
            raise ValueError("reused arm")
        arms[policy] = row
    if sorted(pairs) != list(range(1, 9)) or any(
        set(arms) != {"all", "bounded"} for arms in pairs.values()
    ):
        raise ValueError("expected eight complete pairs of records")
    losses = [
        r["capture_id"]
        for r in rows
        if not r["client_complete"] or r["trace_complete"] is False
    ]
    if losses:
        return dict(verdict="incomplete", invalid_captures=losses)
    if (
        len({r["results_sha256"] for r in rows}) != 1
        or len({r["jobs_sha256"] for r in rows}) != 1
        or any(r["jobs"] != 896 or r["completed"] != 120 for r in rows)
    ):
        raise ValueError("mismatched work")

    def change(field, sign=1):
        values = [
            sign * 100 * (arm["bounded"][field] / arm["all"][field] - 1)
            for arm in pairs.values()
        ]
        return dict(median=median(values), minimum=min(values), maximum=max(values))

    delay = change("scheduled_p95_ns", -1)
    speed = change("per_second")
    effective = change("drained_per_second")
    qualified = delay["median"] >= 20 and delay["minimum"] > 0 and speed["median"] >= -5
    return dict(
        verdict="met" if qualified else "missed",
        p95_reduction_pct=delay,
        throughput_change_pct=speed,
        drained_change_pct=effective,
        cpu_change_pct=change("cpu_ns"),
    )


def process(root):
    rows = []
    for name in BLOCKS:
        folder = root / name
        extract(DATA / (name + ".tar.xz"), folder)
        rows.extend(block(folder / name, name))
    if len({r["capture_id"] for r in rows}) != 48:
        raise ValueError("reused run across blocks")
    return rows


def write_pairs(folder):
    # replay() verified the plan and policy for every arm. Execution order
    # alternates, but baseline is always "all", even on a BA pair.
    plan = read(folder / "plan.json")
    pairs = {}
    for number, key, _ in lab.sequence(plan):
        pairs.setdefault(number, []).append(f"{key}/trace.json")
    with (folder / "pairs.csv").open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(("baseline", "current"))
        for paths in pairs.values():
            writer.writerow(sorted(paths))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep",
        type=Path,
        help="save source JSON and probe pair manifests in a new directory",
    )
    parser.add_argument(
        "--csv", action="store_true", help="emit per-run values instead of the decision"
    )
    args = parser.parse_args()
    if args.keep:
        args.keep.mkdir()
        rows = process(args.keep)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            rows = process(Path(tmp))
    results = {
        name: effects([r for r in rows if r["block"] == name]) for name in BLOCKS
    }
    if args.keep:
        for name in ("probes-only", "probes-confirm"):
            write_pairs(args.keep / name / name)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(results, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
