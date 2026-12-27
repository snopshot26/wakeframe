import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from wakeframe import Wakeframe, write_report
from wakeframe.__main__ import main
from wakeframe.recording import read_runs

try:
    import uvloop
except ImportError:
    uvloop = None


class PublicTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_handle_access_and_failed_entry_releases_lock(self):
        with patch.object(asyncio, "Handle", None):
            with self.assertRaisesRegex(RuntimeError, "probes_only"):
                with Wakeframe():
                    self.fail()
            with Wakeframe(probes_only=True, interval_ms=2) as capture:
                await asyncio.sleep(0.02)
        run = capture.report()["runs"][0]
        self.assertTrue(run["loop_impl"].startswith("asyncio."))
        self.assertTrue(run["probes"])
        with patch.object(asyncio.Handle, "_run", None):
            with self.assertRaisesRegex(RuntimeError, "probes_only"):
                with Wakeframe():
                    self.fail()
        with Wakeframe():
            pass

    async def test_millisecond_clock_skips_exact_tick_and_cancels_resume(self):
        loop = Mock(spec=["time", "is_closed", "call_at", "call_soon"])
        loop.is_closed.return_value = False
        loop.time.return_value = 559560.354
        with Wakeframe(loop=loop, probes_only=True, interval_ms=1) as capture:
            loop.time.return_value = 559560.368
            _, fire, deadline = loop.call_at.call_args.args
            fire(deadline)
            resume, *args = loop.call_soon.call_args.args
            resume(*args)
            # A pending continuation, instead of a timer, at shutdown.
            _, fire, deadline = loop.call_at.call_args.args
            loop.time.return_value = deadline
            fire(deadline)
        loop.call_soon.return_value.cancel.assert_called_once_with()
        run = capture.report()["runs"][0]
        self.assertEqual(run["probes"][0]["lag_ms"], 13)
        self.assertEqual(run["next_deadline_ms"], 15)

    async def test_large_clock_origin_and_exact_ticks(self):
        for start, interval in ((4194304.001, 1), (2**23, 1), (2**24, 10)):
            loop = Mock(spec=["time", "is_closed", "call_at", "call_soon"])
            loop.is_closed.return_value = False
            loop.time.return_value = float(start)
            with Wakeframe(
                loop=loop, probes_only=True, interval_ms=interval
            ) as capture:
                for tick in (2, 4, 6):
                    loop.time.return_value = (
                        round(start * 1000) + tick * interval
                    ) / 1000
                    _, fire, deadline = loop.call_at.call_args.args
                    fire(deadline)
                    resume, *args = loop.call_soon.call_args.args
                    resume(*args)
            with tempfile.TemporaryDirectory() as root:
                path = Path(root) / "run.json"
                write_report(capture.report(), json_path=path)
                run = read_runs(path)[0]
                self.assertEqual(len(run["probes"]), 3)
                self.assertAlmostEqual(run["next_deadline_ms"], 7 * interval, places=4)
                for p, tick in zip(run["probes"], (1, 3, 5)):
                    self.assertAlmostEqual(p["deadline_ms"], tick * interval, places=4)

    async def test_custom_loop_fails_closed(self):
        class CustomLoop(asyncio.SelectorEventLoop):
            pass

        loop = CustomLoop()
        self.addCleanup(loop.close)
        for options in ({}, {"probes_only": True, "sample_ms": 1}):
            with self.assertRaisesRegex(RuntimeError, "probes_only"):
                with Wakeframe(loop=loop, **options):
                    self.fail()
        with Wakeframe(loop=loop, probes_only=True):
            pass


@unittest.skipUnless(uvloop, "optional uvloop not installed")
class UVLoopTests(unittest.TestCase):
    def test_capture_and_shutdown(self):
        async def workload():
            for options in ({}, {"probes_only": True, "sample_ms": 1}):
                with self.assertRaisesRegex(RuntimeError, "probes_only"):
                    with Wakeframe(**options):
                        self.fail()
            with self.assertRaisesRegex(ValueError, "interval_ms"):
                with Wakeframe(probes_only=True, interval_ms=0.5):
                    self.fail()
            with Wakeframe(probes_only=True, interval_ms=1) as capture:
                time.sleep(0.02)
                await asyncio.sleep(0.04)
            self.assertTrue(capture._pending.cancelled())
            run = capture.report()["runs"][0]
            self.assertEqual(run["loop_impl"], "uvloop.Loop")
            self.assertEqual(run["callbacks"], 0)
            self.assertNotIn("sample_ms", run)
            self.assertGreater(run["probes"][0]["lag_ms"], 10)
            for probe in run["probes"]:
                self.assertEqual(probe["spans"], [])
                self.assertEqual(probe["unattributed_ms"], probe["lag_ms"])
            await asyncio.sleep(0.01)
            self.assertEqual(capture.report()["runs"][0], run)

        uvloop.run(workload())

    def test_cli_and_reader(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "work.py"
        script.write_text(
            "import asyncio, uvloop\nuvloop.run(asyncio.sleep(.03))\n",
            encoding="utf-8",
        )
        file = root / "timing.json"
        original = asyncio.Runner.run
        main(
            [
                "run",
                "--probes-only",
                "--interval-ms",
                "1",
                "--html",
                str(root / "out.html"),
                "--json",
                str(file),
                str(script),
            ]
        )
        self.assertIs(asyncio.Runner.run, original)
        (run,) = read_runs(file)
        self.assertEqual(run["loop_impl"], "uvloop.Loop")
        self.assertTrue(run["probes"])
