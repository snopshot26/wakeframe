"""Install into the active CI environment and exercise the wheel in isolation."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = [sys.executable, "-I", "-m", "wakeframe"]

# A coarse host clock can produce byte-identical recordings of separate sleeps.
# For series only, step across a single 100 ms deadline by a known amount.
STEPPED_WORKER = """\
import asyncio
import sys

class ClockLoop(asyncio.SelectorEventLoop):
    now = 0.0

    def time(self):
        return self.now

async def work():
    asyncio.get_running_loop().now = int(sys.argv[1]) / 1000
    # Let the timer fire and its continuation run.
    for _ in range(3):
        await asyncio.sleep(0)

with asyncio.Runner(loop_factory=ClockLoop) as runner:
    runner.run(work())
"""


def series(root, limit, budget, code, status):
    result = subprocess.run(
        [*CLI, "series", "pairs.csv", limit, budget, "--json"],
        cwd=root,
        stdout=subprocess.PIPE,
    )
    if result.returncode != code:
        raise AssertionError(
            f"series {limit} {budget}: expected exit {code}, got {result.returncode}: "
            f"{result.stdout[:2000]!r}"
        )
    summary = json.loads(result.stdout)
    if summary["status"] != status:
        raise AssertionError(f"expected {status}: {summary}")
    return summary


def check_pairs(root):
    (root / "step.py").write_text(STEPPED_WORKER, encoding="utf-8")
    pairs = ["baseline,current"]
    for i in range(6):
        names = [f"baseline{i}.json", f"current{i}.json"]
        for offset, name in enumerate(names):
            subprocess.run(
                [
                    *CLI,
                    "run",
                    "--probes-only",
                    "--interval-ms",
                    "100",
                    "--json",
                    name,
                    "step.py",
                    str(101 + 2 * i + offset),
                ],
                cwd=root,
                check=True,
            )
        pairs.append(",".join(names))
    (root / "pairs.csv").write_text("\n".join(pairs), encoding="utf-8")
    summary = series(root, "--max-increase-ms", "1", 0, "pass")
    (run,) = summary["runs"]
    assert summary["pair_count"] == 6
    assert run["lower_ms"] == run["median_ms"] == run["upper_ms"] == 1
    series(root, "--max-increase-ms", "0", 1, "fail")
    series(root, "--p99-increase-ms", "1", 3, "review")
    (root / "current5.json").write_bytes((root / "baseline0.json").read_bytes())
    invalid = series(root, "--max-increase-ms", "1", 2, "invalid")
    assert "reused capture" in invalid["error"], invalid


def smoke(root, wheel):
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-deps", wheel],
        cwd=root,
        check=True,
    )
    subprocess.run(
        [*CLI, "demo", "--json", "sample.json", "--html", "sample.html"],
        cwd=root,
        check=True,
    )
    runs = json.loads((root / "sample.json").read_bytes())["runs"]
    assert len(runs) == 2 and all(run["probes"] for run in runs)
    assert b"Storm" in (root / "sample.html").read_bytes()
    subprocess.run(
        [*CLI, "export", "sample.json", "--trace", "trace.json"], cwd=root, check=True
    )
    assert json.loads((root / "trace.json").read_bytes())["traceEvents"]
    workload = root / "worker.py"
    workload.write_text(
        "import asyncio\nasyncio.run(asyncio.sleep(0.12))\n", encoding="utf-8"
    )
    subprocess.run(
        [*CLI, "run", "--probes-only", "--json", "live.json", "worker.py"],
        cwd=root,
        check=True,
    )
    (live,) = json.loads((root / "live.json").read_bytes())["runs"]
    assert live["probes_only"] and live["probes"]
    subprocess.run(
        [*CLI, "check", "live.json", "--max-lag-ms", "60000"], cwd=root, check=True
    )
    check_pairs(root)


if __name__ == "__main__":
    (wheel,) = Path(sys.argv[1]).resolve().glob("*.whl")
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(tmp), wheel)
