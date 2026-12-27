"""Export retained v1 observations as Chrome trace events."""

import json
import sys
from decimal import Decimal

from .output import atomic_text, same_file
from .recording import difference, read_runs, unfinished_lag

_TRACKS = (
    "Recording",
    "Delayed waits",
    "Timer firings",
    "Callback overlaps",
    "Stack samples",
)


def _us(ms):
    # Keep all six decimal places recorded in milliseconds. Perfetto stores ns.
    exact = Decimal(str(ms)) * 1000
    us = float(exact)
    if us * 1000 >= 2**63 or Decimal(str(us)) != exact:
        raise ValueError("time outside trace range or precision")
    return us


def _events(index, run):
    # Give even repeated run names disjoint process and thread identifiers.
    pid = 1 + (index - 1) * len(_TRACKS)
    recording, waits, timers, callbacks, samples = range(pid, pid + len(_TRACKS))
    label = f"Run {index}: {run['name']} (relative time)"
    yield dict(ph="M", pid=pid, tid=pid, name="process_name", args=dict(name=label))
    for offset, track in enumerate(_TRACKS):
        yield dict(
            ph="M", pid=pid, tid=pid + offset, name="thread_name", args=dict(name=track)
        )

    def event(tid, name, at, args, duration=None):
        fields = dict(
            pid=pid, tid=tid, cat="wakeframe", name=name, ts=_us(at), args=args
        )
        if duration is None:
            return dict(ph="i", s="t", **fields)
        return dict(ph="X", dur=_us(duration), **fields)

    info = {
        key: run[key]
        for key in (
            "duration_ms",
            "interval_ms",
            "probes_only",
            "loop_impl",
            "callbacks",
            "dropped_callbacks",
            "dropped_probes",
            "sample_ms",
            "dropped_samples",
            "sampling_failed",
        )
        if key in run
    }
    info["retained_probes"] = len(run["probes"])
    yield event(recording, "Recording start", 0, info)
    for number, probe in enumerate(run["probes"], 1):
        timing = {
            key: probe[key]
            for key in (
                "deadline_ms",
                "fired_ms",
                "resumed_ms",
                "timer_lag_ms",
                "resume_lag_ms",
                "lag_ms",
                "unattributed_ms",
            )
        }
        timing["probe"] = number
        if probe["lag_ms"] > 0:
            yield event(
                waits, "Delayed wait", probe["deadline_ms"], timing, probe["lag_ms"]
            )
        yield event(timers, "Timer fired", probe["fired_ms"], timing)
        for span in probe["spans"]:
            yield event(
                callbacks,
                span["callback"],
                span["start_ms"],
                dict(probe=number, site=span["site"]),
                difference(span["end_ms"], span["start_ms"]),
            )
        for hit in probe.get("samples", ()):
            stack = hit["stack"]
            yield event(
                samples,
                stack[0],
                hit["at_ms"],
                dict(probe=number, stack=" <- ".join(stack)),
            )

    lower, upper = unfinished_lag(run)
    end = dict(unfinished_lag_ms=lower, possible_lag_ms=upper)
    if "next_deadline_ms" in run:
        end["next_deadline_ms"] = run["next_deadline_ms"]
    else:
        end["estimated_deadline"] = True
    yield event(recording, "Recording end", run["duration_ms"], end)


def export(capture, trace):
    try:
        if same_file(capture, trace):
            raise ValueError("choose separate capture and trace files")
        runs = read_runs(capture)
        if not runs:
            raise ValueError("no runs in capture")
        # Stream into a temporary file so a large trace needs no second event list.
        with atomic_text(trace) as output:
            output.write('{"traceEvents":[')
            separator = ""
            for index, run in enumerate(runs, 1):
                for event in _events(index, run):
                    output.write(separator)
                    output.write(
                        json.dumps(event, allow_nan=False, separators=(",", ":"))
                    )
                    separator = ",\n"
            output.write("]}\n")
    except (OSError, ValueError, RuntimeError) as error:
        print(f"wakeframe export: {error}", file=sys.stderr)
        return 2
    return 0
