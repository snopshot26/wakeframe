import asyncio
import unittest

from wakeframe import Wakeframe


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_handle_hooks(self):
        before = (asyncio.Handle.__init__, asyncio.Handle._run)
        with Wakeframe(probes_only=True, interval_ms=1) as capture:
            self.assertEqual(before, (asyncio.Handle.__init__, asyncio.Handle._run))
            await asyncio.sleep(.015)
        run, = capture.report()["runs"]
        self.assertTrue(run["probes_only"])
        self.assertEqual(run["callbacks"], 0)
        self.assertTrue(run["probes"])
        for probe in run["probes"]:
            self.assertFalse(probe["spans"])
            self.assertEqual(probe["lag_ms"], probe["unattributed_ms"])
