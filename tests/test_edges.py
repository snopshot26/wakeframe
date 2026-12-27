import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path

from wakeframe import Wakeframe
from wakeframe.__main__ import main


class EdgeCases(unittest.TestCase):
    def test_chdir(self):
        prev = Path.cwd()
        with tempfile.TemporaryDirectory() as folder:
            try:
                os.chdir(folder)
                Path("nested").mkdir()
                script = Path("nested/target.py")
                text = "import asyncio, os\nos.chdir('nested')\nasyncio.run(asyncio.sleep(.02))\n"
                script.write_text(text)
                main(["run", "--json", "target.py", str(script)])
                self.assertEqual((Path(folder) / script).read_text(), text)
            finally:
                os.chdir(prev)

    def test_hardlink(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "target.py"
            text = "import asyncio\nasyncio.run(asyncio.sleep(.02))\n"
            script.write_text(text)
            alias = Path(folder) / "alias.json"
            alias.hardlink_to(script)
            try:
                main(
                    [
                        "run",
                        "--html",
                        folder + "/report.html",
                        "--json",
                        str(alias),
                        str(script),
                    ]
                )
            except SystemExit:
                pass
            self.assertEqual(script.read_text(), text)

    def test_lag_phases(self):
        loop = asyncio.new_event_loop()
        try:
            with Wakeframe(loop=loop, interval_ms=3) as cap:
                loop.call_soon(time.sleep, 0.012)
                loop.call_at(cap._start + 0.004, time.sleep, 0.018)
                loop.run_until_complete(asyncio.sleep(0.05))
            p = cap.report()["runs"][0]["probes"][0]
            self.assertGreater(p["timer_lag_ms"], 7)
            self.assertGreater(p["resume_lag_ms"], 15)
            self.assertEqual(
                [s["callback"] for s in p["spans"] if s["end_ms"] - s["start_ms"] > 5],
                ["sleep", "sleep"],
            )
            self.assertLess(p["unattributed_ms"], 5)
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()


class InstrumentationTests(unittest.TestCase):
    def test_capacity_range(self):
        with self.assertRaises(ValueError):
            Wakeframe(capacity=10**30)

    def test_cli_bootstrap_attribution(self):
        import json

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "startup.py"
            path.write_text(
                "import asyncio, time\nasync def main():\n    time.sleep(.018)\n    await asyncio.sleep(.02)\nasyncio.run(main())\n"
            )
            main(
                [
                    "run",
                    "--interval-ms",
                    "2",
                    "--html",
                    str(root / "out.html"),
                    "--json",
                    str(root / "out.json"),
                    str(path),
                ]
            )
            probes = json.loads((root / "out.json").read_text())["runs"][0]["probes"]
            self.assertIn(
                "startup.py:5", [span["site"] for p in probes for span in p["spans"]]
            )
