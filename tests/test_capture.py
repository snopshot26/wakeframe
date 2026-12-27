import asyncio
import inspect
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from wakeframe import Wakeframe, write_report
from wakeframe.__main__ import main


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_site_and_clipping(self):
        async def busy():
            time.sleep(0.004)

        with Wakeframe(interval_ms=2, source_root=Path(__file__).parent) as capture:
            line = inspect.currentframe().f_lineno + 1
            tasks = [asyncio.create_task(busy()) for _ in range(6)]
            await asyncio.gather(*tasks)
            await asyncio.sleep(0.012)
        probes = capture.report()["runs"][0]["probes"]
        worst = max(probes, key=lambda probe: probe["lag_ms"])
        self.assertGreater(worst["lag_ms"], 10)
        site = f"test_capture.py:{line}"
        self.assertGreaterEqual(sum(s["site"] == site for s in worst["spans"]), 4)
        for p in probes:
            self.assertGreaterEqual(p["resumed_ms"], p["fired_ms"])
            covered = 0
            last = p["deadline_ms"]
            for span in p["spans"]:
                self.assertLessEqual(last, span["start_ms"])
                self.assertLessEqual(span["end_ms"], p["resumed_ms"])
                last = span["end_ms"]
                covered += span["end_ms"] - span["start_ms"]
            self.assertAlmostEqual(covered + p["unattributed_ms"], p["lag_ms"], places=5)

    async def test_callback_error_and_cancellation(self):
        loop = asyncio.get_running_loop()
        errors, values = [], []
        loop.set_exception_handler(lambda _, ctx: errors.append(ctx))
        try:
            with Wakeframe(interval_ms=1, source_root=Path(__file__).parent) as capture:
                loop.call_later(0.001, values.append, 1).cancel()
                loop.call_soon(int, "x")
                line = inspect.currentframe().f_lineno + 1
                loop.call_soon(time.sleep, 0.009)
                await asyncio.sleep(0.025)
            spans = [s for p in capture.report()["runs"][0]["probes"] for s in p["spans"]]
            self.assertTrue(any(s["site"] == f"test_capture.py:{line}" for s in spans))
            self.assertEqual(values, [])
            self.assertIsInstance(errors[0]["exception"], ValueError)
        finally:
            loop.set_exception_handler(None)

    async def test_restore(self):
        before = (asyncio.Handle._run, asyncio.Handle.__init__)
        with self.assertRaises(asyncio.CancelledError):
            with Wakeframe():
                with self.assertRaises(RuntimeError):
                    with Wakeframe():
                        pass
                raise asyncio.CancelledError
        self.assertEqual(before, (asyncio.Handle._run, asyncio.Handle.__init__))
        with Wakeframe() as capture:
            pass
        self.assertEqual(capture.report()["runs"][0]["probes"], [])

    async def test_capacity(self):
        with Wakeframe(capacity=2, interval_ms=1) as capture:
            for _ in range(5):
                await asyncio.sleep(0.005)
        run = capture.report()["runs"][0]
        self.assertEqual(len(run["probes"]), 2)
        self.assertGreater(run["dropped_callbacks"], 0)
        self.assertGreater(run["dropped_probes"], 0)
        self.assertGreater(run["probes"][0]["unattributed_ms"], 0)


class OutputTests(unittest.TestCase):
    def test_script_failure(self):
        before = (asyncio.Runner.run, sys.argv, sys.path)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "case.py"
            script.write_text("""import asyncio, sys
async def main():
    assert sys.argv[1:] == ["--flag"]
    await asyncio.sleep(0.03)
    raise RuntimeError("application error")
asyncio.run(main())
""", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "application error"):
                main(["run", "--html", str(root / "out.html"), "--json", str(root / "out.json"),
                      str(script), "--flag"])
            data = (root / "out.json").read_text()
            self.assertNotIn(folder, data)
            self.assertTrue(json.loads(data)["runs"][0]["probes"])
        self.assertEqual(before, (asyncio.Runner.run, sys.argv, sys.path))

    def test_html_escaping(self):
        with tempfile.TemporaryDirectory() as folder:
            html = Path(folder) / "out.html"
            attack = "</script><script>alert(42)</script>"
            write_report({"version": 1, "runs": [{"name": attack}]}, html_path=html)
            value = html.read_text(encoding="utf-8")
            self.assertNotIn(attack, value)
            self.assertNotIn("__REPORT_JSON__", value)
            self.assertIn(r"\u003c/script\u003e", value)

    def test_validation(self):
        for arg in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Wakeframe(interval_ms=arg)
        with self.assertRaises(ValueError):
            Wakeframe(capacity=0)
