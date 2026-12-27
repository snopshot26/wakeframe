"""Install into the active CI environment and exercise the wheel in isolation."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (wheel,) = Path(sys.argv[1]).resolve().glob("*.whl")
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-deps", wheel],
        cwd=root,
        check=True,
    )
    cli = [sys.executable, "-I", "-m", "wakeframe"]
    subprocess.run(
        [*cli, "demo", "--json", "sample.json", "--html", "sample.html"],
        cwd=root,
        check=True,
    )
    runs = json.loads((root / "sample.json").read_bytes())["runs"]
    assert len(runs) == 2 and all(run["probes"] for run in runs)
    assert b"Storm" in (root / "sample.html").read_bytes()
    subprocess.run(
        [*cli, "export", "sample.json", "--trace", "trace.json"], cwd=root, check=True
    )
    assert json.loads((root / "trace.json").read_bytes())["traceEvents"]
