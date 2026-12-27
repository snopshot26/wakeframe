import asyncio
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

from wakeframe import Wakeframe


class Sampling(unittest.IsolatedAsyncioTestCase):
    async def test_off_by_default(self):
        with patch.object(sys, "_current_frames") as frames:
            with Wakeframe(interval_ms=1) as cap:
                await asyncio.sleep(0.01)
            frames.assert_not_called()
        self.assertNotIn("sample_ms", cap.report()["runs"][0])
        for value in (0, -1, 0.9, float("nan"), float("inf"), True, "5"):
            with self.assertRaises(ValueError):
                Wakeframe(sample_ms=value)

    async def test_blocking_line_and_window(self):
        with Wakeframe(
            sample_ms=1,
            interval_ms=5,
            probes_only=True,
            source_root=Path(__file__).parent,
        ) as cap:
            line = sys._getframe().f_lineno + 1
            time.sleep(0.05)
            await asyncio.sleep(0.02)
        run = cap.report()["runs"][0]
        self.assertFalse(run["sampling_failed"])
        found = []
        for probe in run["probes"]:
            for hit in probe["samples"]:
                self.assertLessEqual(probe["deadline_ms"], hit["at_ms"])
                self.assertLessEqual(hit["at_ms"], probe["resumed_ms"])
                for location in hit["stack"]:
                    self.assertRegex(location, r"^[^/\\]+:\d+$")
                    found.append(location)
        self.assertIn(f"test_sampling.py:{line}", found)

    async def test_bounded_on_exception(self):
        with self.assertRaisesRegex(RuntimeError, "stop"):
            with Wakeframe(sample_ms=1, interval_ms=2, capacity=2) as cap:
                time.sleep(0.05)
                raise RuntimeError("stop")
        self.assertEqual(len(cap._samples), 2)
        self.assertGreater(cap.report()["runs"][0]["dropped_samples"], 0)
        self.assertNotIn("Wakeframe sampler", [t.name for t in threading.enumerate()])
        with Wakeframe():
            pass

    async def test_sampler_error_preserves_probes(self):
        with patch.object(sys, "_current_frames", side_effect=RuntimeError):
            with Wakeframe(sample_ms=1, interval_ms=2) as cap:
                time.sleep(0.04)
                await asyncio.sleep(0.01)
        run = cap.report()["runs"][0]
        self.assertTrue(run["sampling_failed"])
        self.assertTrue(run["probes"])
