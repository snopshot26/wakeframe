import asyncio
import contextvars
import functools
import gc
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import weakref

from wakeframe import Wakeframe
from wakeframe.__main__ import _script, main
from wakeframe.check import _compare
from wakeframe.recording import read_runs


class SiteTests(unittest.TestCase):
    def capture(self, names):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in names:
            folder = root / name / "inner"
            folder.mkdir(parents=True)
            (folder / "worker.py").write_text(
                "import time\ndef block():\n    time.sleep(.035)\n"
                "def submit(loop):\n    loop.call_soon(block)\n"
            )
        script = root / "work.py"
        script.write_text(
            """import asyncio, runpy, sys
from pathlib import Path
jobs = [
    runpy.run_path(str(Path(__file__).parent / folder / "inner" / "worker.py"))["submit"]
    for folder in sys.argv[1:]
]
async def work():
    for submit in jobs:
        submit(asyncio.get_running_loop())
    await asyncio.sleep(.1)
asyncio.run(work())
"""
        )
        output = root / "out.json"
        main(
            [
                "run",
                "--interval-ms",
                "2",
                "--sample-ms",
                "1",
                "--html",
                str(root / "out.html"),
                "--json",
                str(output),
                str(script),
                *names,
            ]
        )
        (run,) = read_runs(output)
        for private in (str(root), *names, "inner"):
            self.assertNotIn(private, json.dumps(run))
        peak = max(run["probes"], key=lambda p: p["lag_ms"])
        sites = [s["site"] for s in peak["spans"] if s["callback"] == "block"]
        self.assertEqual(len(set(sites)), len(names))
        for site in sites:
            self.assertRegex(site, r"^[a-f0-9]{16}@worker\.py:5$")
            self.assertTrue(
                any(hit["stack"][0] == site[:-1] + "3" for hit in peak["samples"])
            )
        return run, sites

    def test_same_line_and_basename_across_checkouts(self):
        baseline, prior = self.capture(["private_one"])
        current, sites = self.capture(["private_two", "private_one"])
        self.assertEqual(prior, sites[1:])
        row = _compare(1, current, baseline, {"max_lag_ms": 1000})
        self.assertTrue(set(sites) <= {s["site"] for s in row["worst"]["sites"]})
        new = [
            s
            for s in row["worst_change"]["sites"]
            if s["site"] in sites and s["baseline_ms"] == 0
        ]
        self.assertEqual([s["site"] for s in new], sites[:1])

    def test_script_keeps_runner_replacement_without_capturing_more_runs(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "work.py"
        script.write_text(
            """import asyncio
saved = asyncio.Runner.run
def custom(self, *args, **kwargs):
    return saved(self, *args, **kwargs)
asyncio.Runner.run = custom
asyncio.run(asyncio.sleep(0))
"""
        )
        report = {"runs": []}
        with patch.object(asyncio.Runner, "run", asyncio.Runner.run):
            with self.assertWarnsRegex(RuntimeWarning, "Runner.run changed"):
                _script(script, [], report, {})
            self.assertEqual(asyncio.Runner.run.__name__, "custom")
            asyncio.run(asyncio.sleep(0))
            self.assertEqual(len(report["runs"]), 1)

    def test_script_rebinds_runner_class(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "work.py"
        script.write_text(
            "import asyncio\n"
            "class CustomRunner(asyncio.Runner): pass\n"
            "asyncio.Runner = CustomRunner\n"
        )
        runner = asyncio.Runner
        original = runner.run
        with (
            patch.object(asyncio, "Runner", runner),
            patch.object(runner, "run", original),
        ):
            _script(script, [], {"runs": []}, {})
            self.assertIsNot(asyncio.Runner, runner)
            self.assertIs(runner.run, original)

    def test_runner_warning_as_error_preserves_script_failure(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = root / "work.py"
        script.write_text(
            "import asyncio\n"
            "asyncio.Runner.run = None\n"
            "raise ValueError('script failure')\n"
        )
        with patch.object(asyncio.Runner, "run", asyncio.Runner.run):
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                with self.assertRaisesRegex(ValueError, "script failure") as caught:
                    _script(script, [], {"runs": []}, {})
            self.assertIn("Runner.run changed", caught.exception.__notes__[0])
            self.assertIsNone(asyncio.Runner.run)


class HookTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_function_uses_current_line_name_and_context(self):
        loop = asyncio.get_running_loop()
        value = contextvars.ContextVar("value", default="default")
        context = contextvars.copy_context()
        context.run(value.set, "explicit")
        seen = []

        def record():
            seen.append(value.get())

        with Wakeframe(source_root=Path(__file__).parent) as capture:
            first = sys._getframe().f_lineno + 2
            for _ in range(3):
                loop.call_soon(record, context=context)
            record.__name__ = "renamed"
            second = sys._getframe().f_lineno + 1
            loop.call_soon(record)
            await asyncio.sleep(0)
        self.assertEqual(seen, ["explicit"] * 3 + ["default"])
        origins = [
            origin
            for _, _, origin in capture._events
            if origin and origin[1] in ("record", "renamed")
        ]
        self.assertEqual(
            origins,
            [(f"test_sites.py:{first}", "record")] * 3
            + [(f"test_sites.py:{second}", "renamed")],
        )

    async def test_site_cache_evicts_without_retaining_callers(self):
        loop = asyncio.get_running_loop()

        class Payload:
            pass

        def register():
            payload = Payload()
            handle = asyncio.Handle(lambda: payload, (), loop)
            handle.cancel()
            return weakref.ref(payload)

        with Wakeframe(capacity=1, source_root=Path(__file__).parent) as capture:
            ref = register()
            gc.collect()
            self.assertIsNone(ref())
            line = sys._getframe().f_lineno + 1
            handle = asyncio.Handle(lambda: None, (), loop, context=None)
            self.assertEqual(capture._location.cache_info().currsize, 1)
            handle._run()
            self.assertEqual(
                capture._events[-1][2], (f"test_sites.py:{line}", "<lambda>")
            )
        self.assertFalse(hasattr(capture, "_location"))

    async def test_hook_warning_as_error_preserves_cancellation(self):
        original = asyncio.Handle._run
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            with self.assertRaises(asyncio.CancelledError) as caught:
                with Wakeframe() as capture:
                    asyncio.Handle._run = original
                    raise asyncio.CancelledError()
            self.assertIn("Handle _run changed", caught.exception.__notes__[0])
            self.assertTrue(capture._finished)
            with self.assertRaisesRegex(RuntimeWarning, "Handle _run changed"):
                with Wakeframe():
                    asyncio.Handle._run = original
        with Wakeframe():
            pass

    async def test_existing_hooks_fail_before_install(self):
        for name in ("__init__", "_run"):
            old = getattr(asyncio.Handle, name)

            @functools.wraps(old)
            def wrapper(*args, **kwargs):
                return old(*args, **kwargs)

            with patch.object(asyncio.Handle, name, wrapper):
                before = (asyncio.Handle.__init__, asyncio.Handle._run)
                with self.assertRaisesRegex(RuntimeError, "probes_only"):
                    with Wakeframe():
                        self.fail()
                with Wakeframe(probes_only=True):
                    await asyncio.sleep(0)
                self.assertEqual(before, (asyncio.Handle.__init__, asyncio.Handle._run))
        with Wakeframe():
            pass

    async def test_chained_hooks_survive_and_release_capture(self):
        old = asyncio.Handle.__init__, asyncio.Handle._run
        with (
            patch.object(asyncio.Handle, "__init__", old[0]),
            patch.object(asyncio.Handle, "_run", old[1]),
        ):
            with self.assertWarnsRegex(RuntimeWarning, "changed during capture"):
                with Wakeframe() as capture:
                    init, run = asyncio.Handle.__init__, asyncio.Handle._run

                    def chained_init(*args, **kwargs):
                        return init(*args, **kwargs)

                    def chained_run(handle):
                        return run(handle)

                    asyncio.Handle.__init__ = chained_init
                    asyncio.Handle._run = chained_run
                    await asyncio.sleep(0)
            self.assertIs(asyncio.Handle.__init__, chained_init)
            self.assertIs(asyncio.Handle._run, chained_run)
            before = capture.report()
            await asyncio.sleep(0)
            self.assertFalse(capture._handles)
            self.assertFalse(capture._tasks)
            self.assertEqual(capture.report(), before)
            ref = weakref.ref(capture)
            del capture
            gc.collect()
            self.assertIsNone(ref())
        with Wakeframe():
            pass
