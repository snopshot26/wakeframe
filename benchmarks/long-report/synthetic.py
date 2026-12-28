"""Stream a Wakeframe v1 fixture with sparse spikes, tied maxima and a long last wait."""

import argparse
import json
from pathlib import Path


def generate(path, count):
    # All waits finish before the next deadline. Binary fractions keep times exact.
    tick = 128
    run = dict(
        name=f"Synthetic {count}",
        interval_ms=tick,
        duration_ms=count * tick + 96,
        next_deadline_ms=(count + 1) * tick,
        probes_only=True,
        callbacks=0,
        dropped_probes=0,
        dropped_callbacks=0,
    )
    with path.open("x", encoding="ascii") as stream:
        stream.write('{"version":1,"runs":[' + json.dumps(run)[:-1] + ',"probes":[')
        for i in range(count):
            deadline = (i + 1) * tick
            lag = 32 if i % 997 == 0 else 0.25
            if i in (count // 2, count // 2 + 1):
                lag = 112
            if i == count - 1:
                lag = 96
            probe = dict(
                deadline_ms=deadline,
                fired_ms=deadline + lag,
                resumed_ms=deadline + lag,
                lag_ms=lag,
                timer_lag_ms=lag,
                resume_lag_ms=0,
                unattributed_ms=lag,
                spans=[],
            )
            if i:
                stream.write(",")
            stream.write(json.dumps(probe, separators=(",", ":")))
        stream.write("]}]}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int, choices=(50000, 500000))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    generate(args.output, args.count)
