"""Apply absolute lag budgets to each run in a saved recording."""

import json
import math
import sys
from collections import Counter

from .recording import next_deadlines, read_runs

EXIT_CODES = {"pass": 0, "exceeded": 1, "invalid": 2, "unreliable": 3}
METRICS = {"max_lag_ms": "max", "p99_ms": "p99"}


def _limits(args):
    limits = {}
    for key in METRICS:
        raw = getattr(args, key)
        if raw is None:
            continue
        try:
            value = float(raw)
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value < 0:
            raise ValueError(
                f"--{key.replace('_', '-')} requires finite, nonnegative milliseconds"
            )
        limits[key] = value
    if not limits:
        raise ValueError("specify --max-lag-ms or --p99-ms or both")
    return limits


def _worst(probe):
    sites = Counter()
    for span in probe["spans"]:
        sites[span["site"]] += span["end_ms"] - span["start_ms"]
    stacks = Counter(tuple(hit["stack"]) for hit in probe.get("samples", ()))
    hotspot = None
    if stacks:
        stack, hits = stacks.most_common(1)[0]
        hotspot = dict(stack=list(stack), hits=hits, total=stacks.total())
    return dict(
        deadline_ms=probe["deadline_ms"],
        lag_ms=probe["lag_ms"],
        unattributed_ms=probe["unattributed_ms"],
        sites=[
            dict(site=site, occupied_ms=round(ms, 6))
            for site, ms in sites.most_common(3)
        ],
        hotspot=hotspot,
    )


def _unfinished_lag(run):
    if "next_deadline_ms" in run:
        early = late = run["next_deadline_ms"]
    else:
        previous = run["probes"][-1] if run["probes"] else None
        early, late = next_deadlines(run["interval_ms"], previous)

    def lag(deadline):
        return max(0, round(run["duration_ms"] - deadline, 6))

    return lag(late), lag(early)


def _measure(run, limits):
    lags = sorted(p["lag_ms"] for p in run["probes"])
    n = len(lags)
    reasons, warnings = [], []
    if run["dropped_probes"]:
        reasons.append(f"{run['dropped_probes']} dropped probes")
    if not n:
        reasons.append("no completed probes")
    elif n < 100 and "p99_ms" in limits:
        reasons.append("p99 requires at least 100 completed probes")
    unfinished, possible = _unfinished_lag(run)
    limit = min(limits.values())
    if possible > limit:
        if possible != unfinished:
            reasons.append(
                f"ambiguous unfinished probe deadline: {unfinished:.6g} or "
                f"{possible:.6g} ms late at shutdown"
            )
        else:
            reasons.append(
                f"unfinished probe at least {unfinished:.6g} ms late at shutdown"
            )
    for key in ("dropped_callbacks", "dropped_samples"):
        if run.get(key):
            warnings.append(f"{run[key]} {key.replace('_', ' ')}")
    if run.get("sampling_failed"):
        warnings.append("stack sampling failed")
    return dict(
        probes=n,
        unfinished_lag_ms=unfinished,
        max_lag_ms=lags[-1] if n else None,
        # ceil(.99*n) == n - floor(n/100), without floating-point error.
        p99_ms=lags[n - n // 100 - 1] if n >= 100 else None,
        reasons=reasons,
        warnings=warnings,
    )


def _compare(index, run, reference, limits):
    result = _measure(run, limits)
    result["name"] = run["name"]
    result["exceeded"] = [
        key
        for key, limit in limits.items()
        if result[key] is not None and result[key] > limit
    ]
    worst = max(run["probes"], key=lambda p: p["lag_ms"], default=None)
    result["worst"] = _worst(worst) if worst else None
    unreliable = bool(result["reasons"])
    if reference is not None:
        for key in ("name", "interval_ms", "probes_only", "sample_ms"):
            if run.get(key) != reference.get(key):
                raise ValueError(f"run {index}: baseline {key} differs")
        baseline = _measure(reference, limits)
        result["baseline"] = baseline
        unreliable = unreliable or bool(baseline["reasons"])
        result["delta"] = {
            key: round(result[key] - baseline[key], 6)
            for key in METRICS
            if not unreliable and result[key] is not None and baseline[key] is not None
        }
    result["status"] = (
        "unreliable" if unreliable else "exceeded" if result["exceeded"] else "pass"
    )
    return result


def _check(args):
    limits = _limits(args)
    runs = read_runs(args.capture)
    baseline = read_runs(args.baseline) if args.baseline else None
    if not runs or baseline == []:
        reason = "no runs in capture" if not runs else "no runs in baseline"
        return dict(status="unreliable", limits=limits, runs=[], error=reason)
    if baseline is not None and len(baseline) != len(runs):
        raise ValueError("baseline run count differs")
    results = [
        _compare(i + 1, run, baseline[i] if baseline else None, limits)
        for i, run in enumerate(runs)
    ]
    status = max((r["status"] for r in results), key=EXIT_CODES.get)
    return dict(status=status, limits=limits, runs=results)


def _metrics(row):
    values = [f"{row['probes']} probes"]
    for key, label in METRICS.items():
        if row[key] is not None:
            values.append(f"{label} {row[key]:.4g} ms")
    return ", ".join(values)


def _print_report(report):
    limits = report["limits"]
    budgets = ", ".join(f"{METRICS[k]} <= {v} ms" for k, v in limits.items())
    print(f"{report['status'].upper()}  {budgets}")
    for i, run in enumerate(report["runs"], 1):
        print(f"  {i}. {run['name']!a}  {run['status'].upper()}  {_metrics(run)}")
        for key in run["exceeded"]:
            print(f"     {METRICS[key]} exceeded: {run[key]} > {limits[key]} ms")
        if "baseline" in run:
            print(f"     baseline: {_metrics(run['baseline'])}")
            for key, delta in run["delta"].items():
                print(f"     {METRICS[key]} change: {delta:+.4g} ms")
        for prefix, row in (("", run), ("baseline ", run.get("baseline", {}))):
            for message in row.get("reasons", []) + row.get("warnings", []):
                print(f"     {prefix}{message}")
        worst = run["worst"]
        if worst:
            print(
                f"     worst completed wait at {worst['deadline_ms']:.6g} ms, "
                f"uncovered {worst['unattributed_ms']:.4g} ms"
            )
            for site in worst["sites"]:
                print(
                    f"     scheduled at {site['site']!a}: {site['occupied_ms']:.4g} ms"
                )
            hit = worst["hotspot"]
            if hit:
                frames = " <- ".join(ascii(s) for s in hit["stack"])
                print(f"     sampled {hit['hits']}/{hit['total']}: {frames}")
    if "error" in report:
        print(report["error"])


def check(args):
    try:
        report = _check(args)
    except ValueError as error:
        report = dict(status="invalid", error=str(error))
    if args.json:
        print(json.dumps(report, allow_nan=False))
    elif report["status"] == "invalid":
        print(f"wakeframe check: {report['error']}", file=sys.stderr)
    else:
        _print_report(report)
    return EXIT_CODES[report["status"]]
