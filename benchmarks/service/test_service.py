"""Short functional checks for the loopback experiment, without aiohttp."""

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from hashlib import sha256
from time import monotonic_ns
import unittest
from unittest.mock import patch

import client
import fixture
from server import Service


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_cap(self):
        active = peak = 0
        release = asyncio.Event()

        async def gated(port, name):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            if peak == 8:
                release.set()
            await release.wait()
            active -= 1
            return "ok", "test"

        with patch.object(client, "greeting", gated):
            rows = await client.phase(0, client.Traffic(period_ns=1), "r", 17)
        self.assertEqual(peak, 8)
        self.assertEqual([r["result"] for r in rows], ["ok"] * 16 + ["overflow"])
        self.assertEqual(client.percentile(range(1, 121), 95), 114)

    async def test_foreign_request_is_anonymous(self):
        service = Service()
        async with service.observe("unknown-name"):
            self.assertFalse(service.idle.is_set())
        self.assertTrue(service.idle.is_set())
        self.assertIsNone(service.events[0]["id"])

    async def test_two_process_control(self):
        plan = client.Traffic(warmup=1, measured=3, period_ns=2_000_000)
        report = await client.run(plan=plan)
        self.assertTrue(report["summary"]["complete"])
        self.assertFalse(report["server"]["wakeframe_loaded"])
        rows = report["receipts"]
        self.assertEqual([r["id"] for r in rows], ["w0001", "r0001", "r0002", "r0003"])
        measured = report["summary"]["measured"]
        for label, field in (("scheduled", "scheduled_ns"), ("dispatch", "start_ns")):
            self.assertEqual(
                measured[f"{label}_p95_ns"],
                max(r["finish_ns"] - r[field] for r in rows[1:]),
            )
        self.assertEqual(
            rows[-1]["scheduled_ns"] - rows[1]["scheduled_ns"], 2 * plan.period_ns
        )
        begin, end = report["brackets"]
        self.assertLessEqual(rows[0]["finish_ns"], begin["before_ns"])
        self.assertLessEqual(begin["after_ns"], rows[1]["scheduled_ns"])
        self.assertLessEqual(max(r["finish_ns"] for r in rows), end["before_ns"])
        self.assertIsNotNone(report["server_minus_client_ns"])

        events = report["server"]["handlers"]
        # Exactly overlapping event times cannot rescue duplicated or absent IDs.
        duplicate = [dict(id="r0001", enter_ns=1, exit_ns=2)] * 4
        for bad in [duplicate, events[:-1]]:
            result = client.analyze(rows[:1], rows[1:], bad, plan, True)
            self.assertFalse(result["complete"])
            self.assertIn("r0003", result["handler_errors"]["missing"])
            self.assertNotIn("scheduled_p95_ns", result["measured"])
        with self.assertRaises(ValueError):
            client.analyze(rows[:1], rows[1:-1], events[:-1], plan, True)

    async def test_reverse_order(self):
        reverse = []
        second_sent = asyncio.Event()

        @asynccontextmanager
        async def observe(name):
            if name == "r0001":
                await second_sent.wait()
            yield
            reverse.append(name)
            second_sent.set()

        plan = client.Traffic(measured=2, period_ns=1_000_000)
        for handler in (fixture.control, partial(fixture.control, observe=observe)):
            async with await asyncio.start_server(handler, fixture.HOST, 0) as server:
                rows = await client.phase(
                    server.sockets[0].getsockname()[1], plan, "r", 2
                )
                stats = client.summary(rows, plan, "r", 2)
                self.assertEqual(stats["completed"], 2)
                for row in rows:
                    self.assertEqual(
                        row["sha256"],
                        sha256(f"Hello, {row['id']}".encode()).hexdigest(),
                    )
                if handler is fixture.control:
                    digest = stats["results_sha256"]
                else:
                    self.assertEqual(stats["results_sha256"], digest)
                    self.assertEqual(reverse, ["r0002", "r0001"])

    async def test_wrong_response(self):
        async def wrong(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 " + status + b" Test\r\n\r\nHello, r9999")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        for status, error in [(b"200", "wrong_body"), (b"500", "wrong_status")]:
            async with await asyncio.start_server(wrong, fixture.HOST, 0) as server:
                rows = await client.phase(
                    server.sockets[0].getsockname()[1], client.Traffic(), "r", 1
                )
            self.assertEqual(rows[0]["result"], error)

    async def test_timeout_queue_bound_and_refusal(self):
        async def silent(reader, writer):
            await reader.read()
            writer.close()
            await writer.wait_closed()

        plan = client.Traffic(
            measured=5, period_ns=1, connections=1, queue=1, timeout_ns=100_000_000
        )
        async with await asyncio.start_server(silent, fixture.HOST, 0) as server:
            port = server.sockets[0].getsockname()[1]
            rows = await client.phase(port, plan, "r", 5)
        stats = client.summary(rows, plan, "r", 5)
        self.assertEqual(stats["offered"], 5)
        self.assertEqual(stats["completed"], 0)
        self.assertEqual(stats["errors"], {"overflow": 3, "timeout": 2})
        self.assertGreater(stats["late_releases"], 0)
        refused = await client.phase(port, plan, "r", 1)
        self.assertEqual(refused[0]["result"], "refused")

    async def test_deadline_precedes_dispatch(self):
        row = dict(scheduled_ns=monotonic_ns() - client.SECOND, start_ns=None)
        with patch.object(client, "greeting") as request:
            await client.dispatch(0, row, asyncio.Semaphore(1), 1_000_000)
        request.assert_not_awaited()
        self.assertEqual(row["result"], "timeout")
        self.assertIsNone(row["start_ns"])

    async def test_stop_child_after_warmup(self):
        exchange = client.bracket

        async def stop(process, capture_id, phase):
            if phase == "start":
                process.kill()
                await process.wait()
            return await exchange(process, capture_id, phase)

        with patch.object(client, "bracket", stop):
            report = await client.run(plan=client.Traffic(warmup=1, measured=3))
        stats = report["summary"]["measured"]
        self.assertEqual(stats["offered"], 3)
        self.assertEqual(stats["errors"], {"refused": 3})
        self.assertFalse(report["summary"]["complete"])
        self.assertNotIn("scheduled_p95_ns", stats)

    def test_clock_intersection(self):
        first = dict(before_ns=10, after_ns=15, server_ns=19)
        second = dict(before_ns=20, after_ns=25, server_ns=27)
        self.assertEqual(client.offsets([first, second]), [4, 7])
        self.assertIsNone(client.offsets([first, dict(second, server_ns=50)]))
        self.assertIsNone(client.offsets([first]))
