"""Assess the median lag change across independent pairs of recordings."""

import csv
import hashlib
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from statistics import median

from .check import (
    INCREASES,
    METRICS,
    _check_settings,
    _limit,
    _measure,
    _regression_delta,
)
from .recording import read_runs

EXIT_CODES = {"pass": 0, "fail": 1, "invalid": 2, "review": 3}
MAX_PAIRS = 1000


def _manifest(path):
    pairs = []
    if not path.is_file():
        raise ValueError(f"expected an existing CSV file: {str(path)!a}")
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.reader(source, strict=True)
        if next(rows, None) != ["baseline", "current"]:
            raise ValueError("expected CSV header baseline,current")
        for row in rows:
            if len(pairs) >= MAX_PAIRS:
                raise ValueError(f"at most {MAX_PAIRS} pairs allowed")
            if len(row) != 2 or any(
                not name.strip() or Path(name).anchor or "\0" in name for name in row
            ):
                raise ValueError(f"line {rows.line_num}: expected two relative paths")
            pairs.append(tuple(path.parent / name for name in row))
    if len(pairs) < 6:
        raise ValueError("at least 6 pairs required for a 95% median interval")
    return pairs


def _capture(path, seen, settings, limits):
    if not path.is_file():
        raise ValueError(f"expected a recording file: {str(path)!a}")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").digest()
    if digest in seen:
        raise ValueError(
            f"reused capture {str(path)!a}, first seen as {seen[digest]!a}"
        )
    seen[digest] = str(path)
    runs = read_runs(path)
    names = {r["name"] for r in runs}
    if not names or len(names) != len(runs) or not all(n.strip() for n in names):
        raise ValueError("expected one or more unique, nonblank run names")
    if settings and names != settings.keys():
        raise ValueError("run names differ from first baseline")

    results = {}
    for run in runs:
        name = run["name"]
        reference = settings.setdefault(name, {})
        if reference:
            _check_settings(ascii(name), run, reference)
        # Keep the first known loop even if the first recording was legacy.
        for key in ("name", "interval_ms", "probes_only", "sample_ms", "loop_impl"):
            if key in run:
                reference.setdefault(key, run[key])
        result, _ = _measure(run, limits)
        if "loop_impl" not in run:
            result["warnings"].append("legacy recording, loop compatibility unknown")
        results[name] = result
    return results


def _pair(baseline, current, metric):
    pair = dict(baseline_ms=baseline[metric], current_ms=current[metric])
    for key in ("reasons", "warnings"):
        pair[key] = [
            f"{side}: {message}"
            for side, result in (("baseline", baseline), ("current", current))
            for message in result[key]
        ]
    pair["delta_ms"] = (
        None
        if pair["reasons"]
        else _regression_delta(pair["current_ms"], pair["baseline_ms"])
    )
    return pair


def _interval(n):
    # Exclude at most 1/40 of the Binomial(n, 1/2) mass per tail.
    # The first term that would exceed the allowance gives the one-based lower rank.
    total = 1 << n
    tail = 0
    for index in range(n):
        term = math.comb(n, index)
        if 40 * (tail + term) > total:
            return index - 1, (total - 2 * tail) / total
        tail += term


def _summary(name, pairs, index, budget):
    result = dict(
        name=name,
        status="review",
        pairs=pairs,
        median_ms=None,
        lower_ms=None,
        upper_ms=None,
    )
    if any(p["reasons"] for p in pairs):
        return result
    changes = sorted(p["delta_ms"] for p in pairs)
    lower, upper = changes[index], changes[-1 - index]
    middle = median([Decimal(str(v)) for v in changes])
    if Decimal(str(float(middle))) != middle:
        raise ValueError("median exceeds the precision of a numeric report")
    result.update(median_ms=float(middle), lower_ms=lower, upper_ms=upper)
    if upper <= budget:
        result["status"] = "pass"
    elif lower > budget:
        result["status"] = "fail"
    return result


def _analyze(args):
    key = "p99_increase_ms" if args.p99_increase_ms is not None else "max_increase_ms"
    metric = INCREASES[key]
    budget = _limit(key, getattr(args, key))
    files = _manifest(args.pairs)
    settings, seen, groups = {}, {}, {}
    for i, paths in enumerate(files, 1):
        measures = []
        for side, path in zip(("baseline", "current"), paths):
            try:
                measures.append(_capture(path, seen, settings, {key: budget}))
            except (ValueError, OSError) as error:
                raise ValueError(f"pair {i} {side}: {error}") from error
        baseline, current = measures
        for name in baseline:
            groups.setdefault(name, []).append(
                _pair(baseline[name], current[name], metric)
            )

    index, coverage = _interval(len(files))
    runs = [_summary(name, pairs, index, budget) for name, pairs in groups.items()]
    statuses = {r["status"] for r in runs}
    status = (
        "fail" if "fail" in statuses else "review" if "review" in statuses else "pass"
    )
    return dict(
        status=status,
        pair_count=len(files),
        metric=METRICS[metric],
        budget_ms=budget,
        coverage=coverage,
        runs=runs,
    )


def _print_report(report):
    print(
        f"{report['status'].upper()}  {report['pair_count']} pairs, "
        f"median {report['metric']} increase <= {report['budget_ms']} ms, "
        f"{report['coverage']:.3%} interval"
    )
    for run in report["runs"]:
        stats = "interval unavailable"
        if run["median_ms"] is not None:
            stats = (
                f"median {run['median_ms']:+} ms, "
                f"[{run['lower_ms']:+}, {run['upper_ms']:+}] ms"
            )
        print(f"  {run['name']!a}  {run['status'].upper()}  {stats}")
        deltas = [
            f"{p['delta_ms']:+}" if p["delta_ms"] is not None else "?"
            for p in run["pairs"]
        ]
        print(f"    paired changes (ms): {', '.join(deltas)}")
        for i, pair in enumerate(run["pairs"], 1):
            for message in pair["reasons"] + pair["warnings"]:
                print(f"    pair {i} {message}")


def series(args):
    try:
        report = _analyze(args)
    except (ValueError, csv.Error, OSError) as error:
        report = dict(status="invalid", error=str(error))
    if args.json:
        print(json.dumps(report, allow_nan=False))
    elif report["status"] == "invalid":
        print(f"wakeframe series: {report['error']}", file=sys.stderr)
    else:
        _print_report(report)
    return EXIT_CODES[report["status"]]
