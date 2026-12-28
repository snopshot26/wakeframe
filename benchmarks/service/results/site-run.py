"""Alternate two local builds with the same full-mode HTTP experiment."""

import os
import subprocess
import sys
import json
from pathlib import Path

if len(sys.argv) != 5:
    raise SystemExit("usage: site-run.py ARCHIVE REFERENCE CANDIDATE EXAMPLE")
root, ref, cand, example = [Path(p).resolve() for p in sys.argv[1:]]
root.mkdir()
for n in range(1, 9):
    order = [("A", ref), ("B", cand)]
    for k, (label, tree) in enumerate(order if n % 2 else order[::-1], 1):
        base = root / f"{n:02}-{k}-{label}"
        run = subprocess.run(
            [
                sys.executable,
                "-B",
                str(tree / "benchmarks/service/lab.py"),
                "collect",
                str(base),
                "--example",
                str(example),
                "--scenario",
                "burst",
                "--mode",
                "full",
            ],
            env=dict(os.environ, PYTHONPATH=str(tree)),
            capture_output=True,
        )
        if run.returncode not in (0, 1) or run.stderr:
            raise RuntimeError(run.stderr.decode(errors="replace"))
        result = json.loads(run.stdout)
        (base / "summary.json").write_bytes(run.stdout)
        r = result["runs"][0]
        print(
            base.name,
            result["archive_complete"],
            r["cpu_ns"],
            r["summary"]["measured"]["scheduled_p95_ns"],
            flush=True,
        )
