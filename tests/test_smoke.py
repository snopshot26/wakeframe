import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools.smoke import STEPPED_WORKER
from wakeframe.__main__ import main
from wakeframe.recording import read_runs


class SmokeTests(unittest.TestCase):
    def test_coarse_clock_collision_and_distinct_steps(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        worker = root / "step.py"
        worker.write_text(STEPPED_WORKER, encoding="utf-8")

        def record(name, at):
            path = root / name
            with redirect_stderr(io.StringIO()):
                code = main(
                    [
                        "run",
                        "--probes-only",
                        "--interval-ms",
                        "100",
                        "--json",
                        str(path),
                        "--html",
                        str(root / "step.html"),
                        str(worker),
                        str(at),
                    ]
                )
            self.assertIsNone(code)
            (run,) = read_runs(path)
            self.assertEqual([p["lag_ms"] for p in run["probes"]], [at - 100])

        pairs = root / "pairs.csv"
        rows = ["baseline,current"]
        for i in range(6):
            rows.append(f"b{i}.json,c{i}.json")
            record(f"b{i}.json", 101 + 2 * i)
            record(f"c{i}.json", 102 + 2 * i)
        pairs.write_text("\n".join(rows), encoding="utf-8")

        def analyze(expected):
            with redirect_stdout(io.StringIO()) as out:
                code = main(["series", str(pairs), "--max-increase-ms", "1", "--json"])
            self.assertEqual(code, expected, out.getvalue())
            return json.loads(out.getvalue())

        self.assertEqual(analyze(0)["runs"][0]["median_ms"], 1)
        # Two fresh runs both landing on the eighth 15.625 ms clock tick.
        record("b0.json", 125)
        record("c0.json", 125)
        self.assertIn("reused capture", analyze(2)["error"])
