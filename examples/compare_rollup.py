"""Collect matched SQLite workloads for the Wakeframe series command."""

import argparse
import csv
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="new folder for the paired recordings"
    )
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--rows", type=int, default=500_000)
    args = parser.parse_args()
    if not 6 <= args.pairs <= 1000 or args.rows < 1:
        parser.error("use 6 to 1000 pairs and a positive row count")

    workload = Path(__file__).resolve().with_name("rollup.py")
    folder = args.output.resolve()
    folder.mkdir(parents=True)
    pairs = []
    for i in range(args.pairs):
        # Counterbalance execution order. Keep the comparison direction fixed.
        modes = ["inline", "thread"]
        files = {mode: folder / f"{i + 1:03d}-{mode}.json" for mode in modes}
        for mode in modes[::-1] if i % 2 else modes:
            target = files[mode]
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "wakeframe",
                    "run",
                    "--probes-only",
                    "--json",
                    target,
                    "--html",
                    target.with_suffix(".html"),
                    workload,
                    mode,
                    "--rows",
                    str(args.rows),
                ],
                check=True,
            )
        pairs.append([files[mode].name for mode in modes])

    # Leave partial recordings for debugging, but publish no partial manifest.
    manifest = folder / "pairs.csv"
    with manifest.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["baseline", "current"])
        writer.writerows(pairs)
    print(manifest)


if __name__ == "__main__":
    main()
