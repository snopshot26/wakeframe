"""Repeated observer-effect experiment. Run after pip install . from an idle host."""

import argparse
import asyncio
from contextlib import nullcontext
from math import ceil
from statistics import median
from time import perf_counter

from wakeframe import Wakeframe


async def trial(enabled, bursts, batch):
    loop = asyncio.get_running_loop()
    observed = []

    async def monitor():
        while True:
            start = loop.time()
            await asyncio.sleep(0.002)
            observed.append(max(0.0, (loop.time() - start) * 1000 - 2))

    with (
        Wakeframe(probes_only=enabled == "probes")
        if enabled != "off"
        else nullcontext()
    ):
        sentinel = asyncio.create_task(monitor())
        await asyncio.sleep(0)
        begin = perf_counter()
        for _ in range(bursts):
            for _ in range(batch):
                loop.call_soon(lambda: None)
            await asyncio.sleep(0.003)
        elapsed = perf_counter() - begin
        sentinel.cancel()
        await asyncio.gather(sentinel, return_exceptions=True)

    ordered = sorted(observed)
    return elapsed, ordered[ceil(len(ordered) * 0.99) - 1], len(ordered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--bursts", type=int, default=200)
    parser.add_argument("--batch", type=int, default=100)
    args = parser.parse_args()
    if min(args.rounds, args.bursts, args.batch) < 1:
        parser.error("all counts must be positive")
    modes = ["off", "probes", "full"]
    samples = {mode: [] for mode in modes}
    print("round,recording,elapsed_s,p99_lateness_ms,monitor_ticks")
    for i in range(args.rounds):
        for enabled in modes:
            # Rotate order between rounds to distribute warm-up effects.
            elapsed, lag, n = asyncio.run(trial(enabled, args.bursts, args.batch))
            samples[enabled].append(lag)
            print(f"{i + 1},{enabled},{elapsed:.6f},{lag:.6f},{n}")
        modes = modes[1:] + modes[:1]
    for enabled in samples:
        print(f"# recording={enabled} median p99 {median(samples[enabled]):.3f} ms")


if __name__ == "__main__":
    main()
