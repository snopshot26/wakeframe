"""Keep the application running through capture and instrumentation failures."""

import asyncio
import gc
import itertools
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import warnings
import weakref

from wakeframe import Wakeframe
from wakeframe.__main__ import _script


def hooks():
    return {"__init__": asyncio.Handle.__init__, "_run": asyncio.Handle._run}


class CompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_refusal_preserves_outer_and_debug(self):
        loop = asyncio.get_running_loop()
        for debug, outer, inner in itertools.product((False, True), repeat=3):
            with self.subTest(debug=debug, outer=outer, inner=inner):
                loop.set_debug(debug)
                before = hooks()
                with Wakeframe(probes_only=outer) as capture:
                    active = hooks()
                    self.assertEqual(loop.get_debug(), debug)
                    with self.assertRaisesRegex(RuntimeError, "Only one"):
                        with Wakeframe(probes_only=inner):
                            self.fail()
                    self.assertEqual(hooks(), active)
                    await asyncio.sleep(0)
                self.assertEqual(hooks(), before)
                self.assertEqual(loop.get_debug(), debug)
                (run,) = capture.report()["runs"]
                self.assertEqual(run["callbacks"] > 0, not outer)

    async def test_one_replacement_survives_application_failure(self):
        for debug, cancel, name in itertools.product(
            (False, True), (False, True), hooks()
        ):
            with self.subTest(debug=debug, cancel=cancel, name=name):
                asyncio.get_running_loop().set_debug(debug)
                await self.check_replacement(name, cancel)

    async def check_replacement(self, name, cancel):
        before = hooks()
        calls = 0

        def replacement(*args, **kwargs):
            nonlocal calls
            calls += 1
            return saved(*args, **kwargs)

        async def work():
            nonlocal saved
            with capture:
                saved = getattr(asyncio.Handle, name)
                setattr(asyncio.Handle, name, replacement)
                if cancel:
                    asyncio.current_task().cancel()
                await asyncio.sleep(0)
                raise ValueError("application failure")

        saved = None
        capture = Wakeframe()
        error = asyncio.CancelledError if cancel else ValueError
        with patch.object(asyncio.Handle, name, before[name]):
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                with self.assertRaises(error) as caught:
                    await asyncio.create_task(work())
            if not cancel:
                self.assertEqual(str(caught.exception), "application failure")
            self.assertIn(f"Handle {name} changed", caught.exception.__notes__[0])
            self.assertEqual(hooks(), {**before, name: replacement})
            self.assertTrue(capture._pending.cancelled())
            frozen = capture.report()
            calls = 0
            with Wakeframe(probes_only=True):
                await asyncio.sleep(0)
            self.assertGreater(calls, 0)
            self.assertEqual(capture.report(), frozen)
        with Wakeframe():
            await asyncio.sleep(0)
        self.assertEqual(hooks(), before)

    async def test_repeated_capture_releases_objects_and_threads(self):
        loop = asyncio.get_running_loop()
        before = hooks()

        async def window(probes_only, sample_ms):
            with Wakeframe(probes_only=probes_only, sample_ms=sample_ms) as capture:
                payload = asyncio.Event()
                task = asyncio.create_task(payload.wait())
                loop.call_soon(payload.set)
                self.assertTrue(await task)
            self.assertTrue(capture._pending.cancelled())
            self.assertEqual(hooks(), before)
            self.assertNotIn(
                "Wakeframe sampler", [t.name for t in threading.enumerate()]
            )
            return weakref.ref(capture), weakref.ref(task), weakref.ref(payload)

        for debug in (False, True):
            with self.subTest(debug=debug):
                loop.set_debug(debug)
                batch = []
                for _ in range(16):
                    for sample_ms, probes in itertools.product(
                        (None, 1), (False, True)
                    ):
                        batch.append(await window(probes, sample_ms))
                await asyncio.sleep(0)
                gc.collect()
                for kind, refs in zip(("capture", "task", "payload"), zip(*batch)):
                    self.assertEqual(sum(ref() is not None for ref in refs), 0, kind)


class RunnerTests(unittest.TestCase):
    def test_preinstalled_runner_wrapper_still_runs_after_script_error(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "app.py"
        script.write_text(
            "import asyncio\nasyncio.run(asyncio.sleep(0))\nraise ValueError('app')\n",
            encoding="utf-8",
        )
        original = asyncio.Runner.run
        calls = []

        def wrapper(runner, *args, **kwargs):
            calls.append(True)
            return original(runner, *args, **kwargs)

        report = {"runs": []}
        with patch.object(asyncio.Runner, "run", wrapper):
            with self.assertRaisesRegex(ValueError, "app"):
                _script(script, [], report, {})
            self.assertIs(asyncio.Runner.run, wrapper)
            asyncio.run(asyncio.sleep(0))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(report["runs"]), 1)
