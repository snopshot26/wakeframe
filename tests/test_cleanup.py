import asyncio
import time
import unittest

from wakeframe import Wakeframe


class Cleanup(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup(self):
        loop = asyncio.get_running_loop()
        orig = asyncio.Handle._run, asyncio.Handle.__init__

        async def workload():
            with cap:
                await asyncio.sleep(100)

        cap = Wakeframe(interval_ms=1)
        t = asyncio.create_task(workload())
        await asyncio.sleep(0.01)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.assertTrue(cap._pending.cancelled())
        self.assertEqual(orig, (asyncio.Handle._run, asyncio.Handle.__init__))
        with Wakeframe():
            pass

    async def test_cancel_site(self):
        with Wakeframe(interval_ms=2) as cap:
            loop = asyncio.get_running_loop()
            t = asyncio.create_task(asyncio.sleep(1))
            loop.call_soon(time.sleep, 0.007)
            loop.call_soon(t.cancel)
            await asyncio.sleep(0.02)
        labels = [
            s["callback"] for p in cap.report()["runs"][0]["probes"] for s in p["spans"]
        ]
        self.assertIn("cancel", labels)
