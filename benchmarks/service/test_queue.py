"""Check queue policy, identity, work accounting and reversals without speed assertions."""

import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import client
import lab
import workload

ROOT = str(Path(__file__).resolve().parents[2])


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_limit_across_requests_and_no_early_drain(self):
        work = workload.Work("burst", None, "bounded")
        loop = asyncio.get_running_loop()
        a, b = loop.create_future(), loop.create_future()
        with patch.object(workload, "sleep"):
            work.release({"id": "r0005"}, a)
            work.release({"id": "r0010"}, b)
            self.assertEqual(work.pending, 64)
            self.assertEqual(work.high_water, 2)
            self.assertFalse(work.drained.is_set())
            await asyncio.sleep(0)
            self.assertEqual(work.pending, 62)
            self.assertFalse(work.drained.is_set())
            await asyncio.wait_for(work.drained.wait(), 1)
        self.assertEqual(work.high_water, 2)
        self.assertEqual(work.pending, 0)
        self.assertFalse(work.waiting)
        self.assertEqual(
            work.done, [f"r{i:04}-{j:02}" for i in (5, 10) for j in range(32)]
        )
        self.assertTrue(a.done() and b.done())
        cancelled = loop.create_future()
        cancelled.cancel()
        work.release({"id": "r0015"}, cancelled)
        self.assertTrue(work.drained.is_set())
        self.assertEqual(len(work.done), 64)

    async def test_real_child_job_and_policy_receipts(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, PYTHONPATH=ROOT),
            patch.object(sys, "path", [ROOT, *sys.path]),
        ):
            archive = Path(tmp) / "queue"
            traffic = client.Traffic(warmup=5, measured=10, period_ns=5_000_000)
            await lab.collect(
                archive, "burst", ["off"], pairs=2, traffic=traffic, compare_queue=True
            )
            runs = lab.replay(archive)["runs"]
            self.assertEqual(
                [x["queue_policy"] for x in runs], ["all", "bounded", "bounded", "all"]
            )
            self.assertEqual(
                [x["run"] for x in runs], ["0001-a", "0001-b", "0002-b", "0002-a"]
            )
            self.assertEqual(
                len({x["summary"]["measured"]["results_sha256"] for x in runs}), 1
            )
            self.assertEqual(len({x["jobs_sha256"] for x in runs}), 1)
            for run in runs:
                self.assertTrue(run["summary"]["complete"])
                self.assertEqual(run["jobs"], 96)
                self.assertEqual(
                    run["submitted_high_water"],
                    2 if run["queue_policy"] == "bounded" else 32,
                )
            path = archive / "0001-b/receipt.json"
            report = lab.load(path)
            report["server"]["submitted_high_water"] = 3
            self.assertFalse(client.recompute(report)["complete"])
            report["server"]["submitted_high_water"] = 2
            report["server"]["queue_policy"] = "all"
            self.assertFalse(client.recompute(report)["complete"])
            report["queue_policy"] = "all"
            index = lab.load(archive / "index.json")
            path.unlink()
            index["receipts"]["0001-b"] = lab.save(path, report)
            (archive / "index.json").unlink()
            lab.save(archive / "index.json", index)
            with self.assertRaisesRegex(ValueError, "differs from plan"):
                lab.replay(archive)

    async def test_queue_order_and_clock_tampering(self):
        with patch.dict(os.environ, PYTHONPATH=ROOT):
            report = await client.run(
                plan=client.Traffic(warmup=1, measured=5), scenario="burst"
            )
        self.assertTrue(report["summary"]["complete"])
        end = lab.verify_queue(report, None)
        with self.assertRaisesRegex(ValueError, "out of order"):
            lab.verify_queue(report, end)
        server = report["server"]
        with (
            patch.dict(server, elapsed_ns=1),
            self.assertRaisesRegex(ValueError, "elapsed time"),
        ):
            lab.verify_queue(report, None)
        jobs = server["completed_jobs"]
        jobs[-1], jobs[-2] = jobs[-2], jobs[-1]
        with self.assertRaisesRegex(ValueError, "FIFO"):
            lab.verify_queue(report, None)

    async def test_one_change_per_experiment(self):
        with TemporaryDirectory() as tmp:
            for name, scenario, modes in (
                ("idle", "idle", ["off"]),
                ("mixed", "burst", ["off", "full"]),
            ):
                with self.assertRaises(ValueError):
                    await lab.collect(
                        Path(tmp) / name, scenario, modes, compare_queue=True
                    )
                self.assertFalse((Path(tmp) / name).exists())


class DecisionTests(unittest.TestCase):
    def example(self):
        return [
            dict(
                pair=n,
                policy=arm,
                capture_id=f"{n}-{arm}",
                client_complete=True,
                trace_complete=None,
                completed=120,
                jobs=896,
                results_sha256="responses",
                jobs_sha256="jobs",
                scheduled_p95_ns=value,
                per_second=40,
                drained_per_second=39,
                cpu_ns=123,
            )
            for n in range(1, 9)
            for arm, value in (("all", 100), ("bounded", 70))
        ]

    def test_missing_or_inconsistent_work_can_never_win(self):
        from queue_effect import effects

        sample = self.example()
        self.assertEqual(effects(sample)["verdict"], "met")
        with self.assertRaises(ValueError):
            effects(sample[:-1])
        with (
            patch.dict(sample[2], jobs=895),
            self.assertRaisesRegex(ValueError, "work"),
        ):
            effects(sample)
        with patch.dict(sample[1], client_complete=False, scheduled_p95_ns=None):
            decision = effects(sample)
            self.assertEqual(decision["verdict"], "incomplete")
            self.assertNotIn("p95_reduction_pct", decision)
        with patch.dict(sample[0], trace_complete=False):
            self.assertEqual(effects(sample)["verdict"], "incomplete")
        for faster in sample[1::2]:
            faster["per_second"] = 37
        self.assertEqual(effects(sample)["verdict"], "missed")

    def test_a_tie_crosses_the_interval_boundary(self):
        from queue_effect import effects

        sample = self.example()
        sample[-1]["scheduled_p95_ns"] = 100
        self.assertEqual(effects(sample)["verdict"], "missed")
