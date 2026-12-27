"""Read and validate saved version 1 recordings for offline analysis."""

import json
import math
from decimal import Decimal


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def _number(text):
    value = float(text)
    _require(math.isfinite(value), "non-finite JSON number")
    return value


def _fields(obj, kind, *names):
    _require(isinstance(obj, dict), "expected an object")
    for name in names:
        value = obj.get(name)
        _require(type(value) is kind, f"expected {kind.__name__} for {name}")
        if kind is int:
            _require(0 <= value < 2**53, f"invalid count for {name}")


def _times(obj, *names):
    _require(isinstance(obj, dict), "expected an object")
    for name in names:
        value = obj.get(name)
        _require(
            type(value) in (int, float) and 0 <= value < 2**53,
            f"invalid time for {name}",
        )


def _check_probe(probe, sampled, probes_only):
    _times(
        probe,
        "deadline_ms",
        "fired_ms",
        "resumed_ms",
        "lag_ms",
        "timer_lag_ms",
        "resume_lag_ms",
        "unattributed_ms",
    )
    start, fired, end = probe["deadline_ms"], probe["fired_ms"], probe["resumed_ms"]
    _require(fired <= end, "timer fired after resumption")

    # The recorder derives these values from the rounded timestamps. Timers
    # can fire early, so adding the two positive lag phases is not equivalent.
    def check_time(key, expected):
        _require(probe[key] == round(max(0, expected), 6), f"inconsistent {key}")

    check_time("lag_ms", end - start)
    check_time("timer_lag_ms", fired - start)
    check_time("resume_lag_ms", end - fired)
    _fields(probe, list, "spans")
    _require(not probes_only or not probe["spans"], "spans in probes-only mode")
    cursor = start
    covered = 0
    for span in probe["spans"]:
        _times(span, "start_ms", "end_ms")
        _fields(span, str, "site", "callback")
        a, b = span["start_ms"], span["end_ms"]
        _require(cursor <= a < b <= end, "overlapping or out-of-window span")
        cursor = b
        covered += b - a
    # Python versions differ in float summation. Allow one unit of the
    # recorder's final rounding for accumulated span lengths.
    _require(
        abs(probe["unattributed_ms"] + covered - probe["lag_ms"]) <= 0.000001,
        "inconsistent unattributed_ms",
    )

    _require(("samples" in probe) == sampled, "inconsistent sampling fields")
    if sampled:
        _fields(probe, list, "samples")
        for hit in probe["samples"]:
            _times(hit, "at_ms")
            _require(start <= hit["at_ms"] <= end, "out-of-window sample")
            _fields(hit, list, "stack")
            stack = hit["stack"]
            _require(
                1 <= len(stack) <= 16 and all(isinstance(s, str) for s in stack),
                "invalid sample stack",
            )


_CLOCK_ERROR_MS = 0.001


def next_deadlines(interval, previous):
    """Return the earliest and latest scheduled tick consistent with _resume."""
    if previous is None:
        return interval, interval
    # At long uptimes the absolute float clock can lose several nanoseconds.
    # Use the same bound for deciding which tick and validating its time.
    lag = previous["lag_ms"]
    error = _CLOCK_ERROR_MS + math.ulp(lag)

    def advance(delay):
        steps = max(1, math.floor(delay / interval) + 1)
        return previous["deadline_ms"] + steps * interval

    return advance(lag - error), advance(lag + error)


def _check_deadline(run, previous, deadline, key):
    if previous is None and run["dropped_probes"]:
        # The ring evicts a prefix, so only the first retained tick is unknown.
        return
    if previous is not None:
        _require(previous["deadline_ms"] < deadline, "unordered deadlines")
        _require(previous["resumed_ms"] <= deadline, "overlapping probe windows")
    expected = next_deadlines(run["interval_ms"], previous)
    # loop.time() adds intervals to an absolute float clock, then the report
    # subtracts the origin and rounds. Allow a microsecond of clock error.
    _require(
        any(
            math.isclose(deadline, t, abs_tol=_CLOCK_ERROR_MS, rel_tol=1e-15)
            for t in expected
        ),
        f"inconsistent {key} with probe cadence",
    )


def _validate(run):
    _fields(run, str, "name")
    if "loop_impl" in run:
        _fields(run, str, "loop_impl")
        _require(run["loop_impl"].strip(), "empty loop_impl")
    _fields(run, list, "probes")
    _fields(run, int, "callbacks", "dropped_callbacks", "dropped_probes")
    _require(run["dropped_callbacks"] <= run["callbacks"], "invalid dropped_callbacks")
    _times(run, "duration_ms", "interval_ms")
    _require(run["interval_ms"] >= 0.1, "invalid interval_ms")
    # Older v1 recordings omit this flag. Tracing counts even probe callbacks.
    run.setdefault("probes_only", run["callbacks"] == 0)
    _fields(run, bool, "probes_only")
    _require(
        not run["probes_only"] or not run["callbacks"], "callbacks in probes-only mode"
    )
    _require(
        run["probes_only"] or run["callbacks"] or not run["probes"],
        "traced probes require callbacks",
    )
    sampled = "sample_ms" in run
    if sampled:
        _times(run, "sample_ms")
        _require(run["sample_ms"] >= 1, "invalid sample_ms")
        _fields(run, int, "dropped_samples")
        _fields(run, bool, "sampling_failed")
    else:
        _require(
            "dropped_samples" not in run and "sampling_failed" not in run,
            "missing sample_ms",
        )
    previous = None
    for i, probe in enumerate(run["probes"], 1):
        try:
            _check_probe(probe, sampled, run["probes_only"])
            _check_deadline(run, previous, probe["deadline_ms"], "deadline_ms")
            _require(
                probe["resumed_ms"] <= run["duration_ms"], "probe exceeds run duration"
            )
            previous = probe
        except ValueError as error:
            raise ValueError(f"probe {i}: {error}") from error
    if "next_deadline_ms" in run:
        _times(run, "next_deadline_ms")
        _check_deadline(run, previous, run["next_deadline_ms"], "next_deadline_ms")


def read_runs(path):
    try:
        if not path.is_file():
            raise ValueError("expected an existing recording file")
        with path.open(encoding="utf-8") as source:
            data = json.load(
                source,
                object_pairs_hook=_object,
                parse_constant=_number,
                parse_float=_number,
            )
        _fields(data, int, "version")
        _require(data["version"] == 1, "expected recording version 1")
        _fields(data, list, "runs")
        for i, run in enumerate(data["runs"], 1):
            try:
                _validate(run)
            except ValueError as error:
                raise ValueError(f"run {i}: {error}") from error
        return data["runs"]
    except (ValueError, OSError, RecursionError) as error:
        raise ValueError(f"{str(path)!a}: {error}") from error


def difference(current, previous):
    # Compare the saved millisecond decimals, including at exact budget boundaries.
    return float(Decimal(str(current)) - Decimal(str(previous)))


def unfinished_lag(run):
    if "next_deadline_ms" in run:
        early = late = run["next_deadline_ms"]
    else:
        previous = run["probes"][-1] if run["probes"] else None
        early, late = next_deadlines(run["interval_ms"], previous)

    def lag(deadline):
        return max(0, round(difference(run["duration_ms"], deadline), 6))

    return lag(late), lag(early)
