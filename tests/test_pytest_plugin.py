"""Exercise the opt-in fixture across a real pytest-asyncio process."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from wakeframe.recording import read_runs


@unittest.skipUnless(
    importlib.util.find_spec("pytest_asyncio"), "install the pytest extra"
)
class PluginTests(unittest.TestCase):
    def test_windows_failed_test_and_rerun(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "test_queue.py"
            script.write_text(
                """import asyncio
import time
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["test/param"])
async def test_queue(label, wakeframe_capture):
    with wakeframe_capture(interval_ms=2):
        await asyncio.sleep(0.04)
    with wakeframe_capture(interval_ms=2, probes_only=False):
        asyncio.get_running_loop().call_soon(time.sleep, .015)
        await asyncio.sleep(0.04)
        assert False, "original test failure"


def test_unused(wakeframe_capture):
    pass
""",
                encoding="utf-8",
            )
            output = root / "results"
            env = os.environ.copy()
            env.update(
                PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                PYTEST_ADDOPTS="",
                PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            )
            names = []
            for attempt in (1, 2):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-q",
                        "-p",
                        "pytest_asyncio.plugin",
                        "-p",
                        "wakeframe.pytest_plugin",
                        "--wakeframe-dir",
                        "results",
                        script.name,
                    ],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("original test failure", result.stdout)
                self.assertIn("1 failed, 1 passed", result.stdout)
                self.assertEqual(len(list(output.iterdir())), attempt)
            for dest in output.iterdir():
                self.assertTrue((dest / "report.html").is_file())
                runs = read_runs(dest / "capture.json")
                self.assertEqual([r["probes_only"] for r in runs], [True, False])
                self.assertTrue(all(r["probes"] for r in runs))
                self.assertTrue(
                    any(
                        span["site"].startswith("test_queue.py:")
                        for p in runs[1]["probes"]
                        for span in p["spans"]
                    )
                )
                names.append([r["name"] for r in runs])
                self.assertNotIn("test/param", str(names[-1]))
            self.assertEqual(names[0], names[1])
            self.assertEqual(len(set(names[0])), 2)
