"""Apply absolute and relative lag budgets to each run in a saved recording."""

import json
import math
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation

from .recording import next_deadlines, read_runs

EXIT_CODES = {"pass": 0, "exceeded": 1, "invalid": 2, "unreliable": 3}
METRICS = {"max_lag_ms": "max", "p99_ms": "p99"}
INCREASES = {"max_increase_ms": "max_lag_ms", "p99_increase_ms": "p99_ms"}
LABELS = {**METRICS, **{k: f"{METRICS[v]} increase" for k, v in INCREASES.items()}}


def _limits(args):
    limits = {}
    for key in LABELS:
        raw = getattr(args, key)
        if raw is None:
            continue
        option = "--" + key.replace("_", "-")
        signed = key in INCREASES
        kind = "finite" if signed else "finite, nonnegative"
        try:
            value = float(raw)
            precise = Decimal(raw)
        except (ValueError, InvalidOperation):
            raise ValueError(f"{option} requires {kind} milliseconds") from None
        if not math.isfinite(value) or (not signed and precise < 0):
            raise ValueError(f"{option} requires {kind} milliseconds")
        if precise != Decimal(str(value)):
            raise ValueError(f"{option} loses precision, use fewer digits")
        if signed and args.baseline is None:
            raise ValueError(f"{option} requires --baseline")
        limits[key] = value
    if not limits:
        raise ValueError(
            "specify --max-lag-ms, --p99-ms, --max-increase-ms or --p99-increase-ms"
        )
    return limits


def _difference(current, previous):
    # Compare the saved millisecond decimals, including at exact budget boundaries.
    return float(Decimal(str(current)) - Decimal(str(previous)))


def _regression_delta(current, previous):
    # Keep JSON numeric while refusing a rounded result that could change the verdict.
    exact = Decimal(str(current)) - Decimal(str(previous))
    measured = float(exact)
    if Decimal(str(measured)) != exact:
        raise ValueError("lag change exceeds the precision of a numeric report")
    return measured


def _worst(probe):
    if probe is None:
        return None, Counter()
    sites = Counter()
    for span in probe["spans"]:
        sites[span["site"]] += Decimal(str(span["end_ms"])) - Decimal(
            str(span["start_ms"])
        )
    stacks = Counter(tuple(hit["stack"]) for hit in probe.get("samples", ()))
    hotspot = None
    if stacks:
        stack, hits = stacks.most_common(1)[0]
        hotspot = dict(stack=list(stack), hits=hits, total=stacks.total())
    worst = dict(
        deadline_ms=probe["deadline_ms"],
        lag_ms=probe["lag_ms"],
        unattributed_ms=probe["unattributed_ms"],
        sites=[
            dict(site=site, occupied_ms=float(round(ms, 6)))
            for site, ms in sites.most_common(3)
        ],
        hotspot=hotspot,
    )
    return worst, sites


def _worst_change(worst, previous, sites, old_sites):
    # Subtract before ranking so a new, smaller site can outrank a busy stable one.
    increases = sites - old_sites
    return dict(
        unattributed_ms=_difference(
            worst["unattributed_ms"], previous["unattributed_ms"]
        ),
        sites=[
            dict(
                site=site,
                occupied_ms=float(round(sites[site], 6)),
                baseline_ms=float(round(old_sites[site], 6)),
                increase_ms=float(round(change, 6)),
            )
            for site, change in increases.most_common(3)
        ],
    )


def _unfinished_lag(run):
    if "next_deadline_ms" in run:
        early = late = run["next_deadline_ms"]
    else:
        previous = run["probes"][-1] if run["probes"] else None
        early, late = next_deadlines(run["interval_ms"], previous)

    def lag(deadline):
        return max(0, round(_difference(run["duration_ms"], deadline), 6))

    return lag(late), lag(early)


def _measure(run, limits, baseline=None):
    lags = sorted(p["lag_ms"] for p in run["probes"])
    n = len(lags)
    reasons, warnings = [], []
    if run["dropped_probes"]:
        reasons.append(f"{run['dropped_probes']} dropped probes")
    if not n:
        reasons.append("no completed probes")
    elif n < 100 and ("p99_ms" in limits or "p99_increase_ms" in limits):
        reasons.append("p99 requires at least 100 completed probes")
    unfinished, possible = _unfinished_lag(run)
    metrics = {
        "max_lag_ms": lags[-1] if n else None,
        # ceil(.99*n) == n - floor(n/100), without floating-point error.
        "p99_ms": lags[n - n // 100 - 1] if n >= 100 else None,
    }

    def unsafe(key, limit):
        if key in METRICS:
            return possible > limit
        metric = INCREASES[key]
        if baseline is None:
            # A late baseline tail can change the reference itself.
            return metrics[metric] is not None and possible > metrics[metric]
        prior = baseline[metric]
        return prior is not None and _regression_delta(possible, prior) > limit

    if possible > 0 and any(unsafe(k, v) for k, v in limits.items()):
        if possible != unfinished:
            reasons.append(
                f"ambiguous unfinished probe deadline: {unfinished} or "
                f"{possible} ms late at shutdown"
            )
        else:
            reasons.append(
                f"unfinished probe at least {unfinished} ms late at shutdown"
            )
    for key in ("dropped_callbacks", "dropped_samples"):
        if run.get(key):
            warnings.append(f"{run[key]} {key.replace('_', ' ')}")
    if run.get("sampling_failed"):
        warnings.append("stack sampling failed")
    peak = max(run["probes"], key=lambda p: p["lag_ms"], default=None)
    worst, sites = _worst(peak)
    return dict(
        probes=n,
        unfinished_lag_ms=unfinished,
        **metrics,
        reasons=reasons,
        warnings=warnings,
        worst=worst,
    ), sites


def _observed(row, key):
    if key in INCREASES:
        return row["delta"].get(INCREASES[key])
    return row[key]


def _compare(index, run, reference, limits):
    baseline = None
    if reference is not None:
        for key in ("name", "interval_ms", "probes_only", "sample_ms"):
            if run.get(key) != reference.get(key):
                raise ValueError(f"run {index}: baseline {key} differs")
        baseline, old_sites = _measure(reference, limits)
    result, sites = _measure(run, limits, baseline)
    result["name"] = run["name"]
    unreliable = bool(result["reasons"])
    if baseline is not None:
        result["baseline"] = baseline
        unreliable = unreliable or bool(baseline["reasons"])
        result["delta"] = {
            key: _regression_delta(result[key], baseline[key])
            for key in METRICS
            if not unreliable and result[key] is not None and baseline[key] is not None
        }
        if run["dropped_callbacks"] or reference["dropped_callbacks"]:
            result["warnings"].append(
                "worst wait comparison omitted due to dropped callbacks"
            )
        elif not unreliable:
            result["worst_change"] = _worst_change(
                result["worst"], baseline["worst"], sites, old_sites
            )
    result["exceeded"] = [
        key
        for key, limit in limits.items()
        if (value := _observed(result, key)) is not None and value > limit
    ]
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
            values.append(f"{label} {row[key]} ms")
    return ", ".join(values)


def _print_report(report):
    limits = report["limits"]
    budgets = ", ".join(f"{LABELS[k]} <= {v} ms" for k, v in limits.items())
    print(f"{report['status'].upper()}  {budgets}")
    for i, run in enumerate(report["runs"], 1):
        print(f"  {i}. {run['name']!a}  {run['status'].upper()}  {_metrics(run)}")
        for key in run["exceeded"]:
            print(
                f"     {LABELS[key]} exceeded: {_observed(run, key)} > {limits[key]} ms"
            )
        if "baseline" in run:
            print(f"     baseline: {_metrics(run['baseline'])}")
            for key, delta in run["delta"].items():
                print(f"     {METRICS[key]} change: {delta:+} ms")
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
        if "worst_change" in run:
            change = run["worst_change"]
            print(
                "     worst waits compared (overlap alone cannot establish cause): "
                f"uncovered change {change['unattributed_ms']:+} ms"
            )
            for site in change["sites"]:
                print(
                    f"     scheduled at {site['site']!a}: {site['increase_ms']:+} ms "
                    f"({site['baseline_ms']} -> {site['occupied_ms']} ms)"
                )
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
