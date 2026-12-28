"""Short experiments. These assert structure and outcomes, never a speedup."""

from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import client
import lab
from observation import encode
import workload

ROOT = str(Path(__file__).resolve().parents[2])
SHORT = client.Traffic(warmup=1, measured=6, period_ns=10_000_000)


class WorkTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_handler_and_distinct_work(self):
        digests = set()
        for scenario, count in (
            ("idle", 0),
            ("upstream", 0),
            ("long", 1),
            ("burst", 32),
            ("mixed", 32),
        ):
            with self.subTest(scenario=scenario):
                report = await client.run(plan=SHORT, scenario=scenario)
                server = report["server"]
                self.assertTrue(report["summary"]["complete"])
                self.assertFalse(server["wakeframe_loaded"])
                self.assertNotIn("recording", server)
                digests.add(report["summary"]["measured"]["results_sha256"])
                self.assertEqual(
                    server["completed_jobs"], [f"r0005-{i:02}" for i in range(count)]
                )
                events = server["handlers"]
                self.assertTrue(all(client.ordered(e, scenario) for e in events))
                self.assertEqual(
                    [e["id"] for e in events if "ack_ns" in e],
                    ["r0005"] if scenario in ("upstream", "mixed") else [],
                )
                events[-1]["resume_ns"] = 0
                self.assertFalse(client.recompute(report)["complete"])
        self.assertEqual(len(digests), 1)

    async def test_drain_and_duplicate_job(self):
        report = await client.run(
            plan=client.Traffic(warmup=5, measured=5, period_ns=2_000_000),
            scenario="burst",
        )
        server = report["server"]
        self.assertTrue(report["summary"]["work_complete"])
        self.assertEqual(server["warmup_jobs"], 32)
        jobs = server["completed_jobs"]
        self.assertEqual(len(jobs), 64)
        jobs[-1] = jobs[-2]
        server["jobs_sha256"] = workload.digest(jobs)
        result = client.recompute(report)
        self.assertFalse(result["complete"])
        self.assertFalse(result["work_complete"])
        self.assertNotIn("scheduled_p95_ns", result["measured"])

    async def test_debug_thresholds(self):
        for mode, threshold in [("debug", 100), ("debug10", 10)]:
            report = await client.run(plan=SHORT, scenario="long", mode=mode)
            server = report["server"]
            self.assertTrue(report["summary"]["complete"])
            self.assertEqual(server["debug_threshold_ms"], threshold)
            self.assertFalse(server["wakeframe_loaded"])
            if threshold == 10:
                self.assertTrue(server["slow_callbacks_ms"])


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "runs"
        self.enterContext(patch.dict(os.environ, PYTHONPATH=ROOT))
        self.enterContext(patch.object(sys, "path", [ROOT, *sys.path]))

    def replace(self, key, report):
        # Even an edited receipt with a freshly computed checksum must reconcile.
        payload = encode(report)
        (self.root / key / "receipt.json").write_bytes(payload)
        index = lab.load(self.root / "index.json")
        index["receipts"][key] = sha256(payload).hexdigest()
        (self.root / "index.json").write_bytes(encode(index))

    async def test_pair_order_all_modes_and_independent_replay(self):
        await lab.collect(self.root, "burst", ["off", "full"], pairs=2, traffic=SHORT)
        replay = lab.replay(self.root)
        self.assertEqual(
            [r["run"] for r in replay["runs"]], ["0001-a", "0001-b", "0002-b", "0002-a"]
        )
        self.assertEqual(lab.replay(self.root, 2)["runs"], replay["runs"][2:])
        for result in replay["runs"]:
            self.assertTrue(result["summary"]["complete"])
            self.assertEqual(result["jobs"], 32)
            self.assertEqual(bool(result["trace"]), result["mode"] == "full")
        with self.assertRaises(FileExistsError):
            await lab.collect(self.root, "idle", ["off"], traffic=SHORT)
        with self.assertRaises(ValueError):
            lab.replay(self.root, 3)
        (self.root / "0002-a" / "receipt.json").unlink()
        with self.assertRaises(FileNotFoundError):
            lab.replay(self.root, 1)

    async def test_receipt_integrity_and_reuse(self):
        await lab.collect(self.root, "idle", ["off", "off"], traffic=SHORT)
        self.assertTrue(lab.replay(self.root)["archive_complete"])
        first = lab.load(self.root / "0001-a" / "receipt.json")
        key = "0001-b"
        second = lab.load(self.root / key / "receipt.json")
        self.replace(key, first)
        with self.assertRaisesRegex(ValueError, "reused capture"):
            lab.replay(self.root)
        self.replace(key, dict(first, capture_id=second["capture_id"]))
        with self.assertRaisesRegex(ValueError, "reused client"):
            lab.replay(self.root)
        second["summary"]["measured"]["completed"] = 0
        self.replace(key, second)
        with self.assertRaisesRegex(ValueError, "summary mismatch"):
            lab.replay(self.root)
        (self.root / key / "receipt.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "checksum"):
            lab.replay(self.root)
        (self.root / "index.json").unlink()
        with self.assertRaises(FileNotFoundError):
            lab.replay(self.root)

    async def test_trace_modes_and_origin(self):
        await lab.collect(self.root, "long", ["probes-only", "sampling"], traffic=SHORT)
        result = lab.replay(self.root)
        for row in result["runs"]:
            self.assertGreater(row["trace"]["probes"], 0)
            folder = self.root / row["run"]
            trace = lab.load(folder / "trace.json")
            self.assertEqual(trace["runs"][0]["name"], "Service")
            self.assertNotIn(str(Path.home()), str(trace))
            self.assertNotIn("Hello,", str(trace))
            self.assertNotIn("long", str(trace))
            server = lab.load(folder / "receipt.json")["server"]
            self.assertTrue(server["wakeframe_loaded"])
            for key in ("elapsed_ns", "cpu_ns", "analysis_ns", "serialization_ns"):
                self.assertGreaterEqual(server[key], 0)
        key = "0001-b"
        report = lab.load(self.root / key / "receipt.json")
        report["server"]["origin_ns"] = [0, 0]
        self.replace(key, report)
        with self.assertRaisesRegex(ValueError, "origin bounds"):
            lab.replay(self.root)

    async def test_duplicate_and_truncated_trace(self):
        await lab.collect(self.root, "idle", ["full", "full"], traffic=SHORT)
        first = (self.root / "0001-a" / "trace.json").read_bytes()
        key = "0001-b"
        path = self.root / key / "trace.json"
        path.write_bytes(first[:-10])
        with self.assertRaisesRegex(ValueError, "checksum"):
            lab.replay(self.root)
        path.write_bytes(first)
        report = lab.load(self.root / key / "receipt.json")
        report["server"].update(
            recording_sha256=sha256(first).hexdigest(), recording_bytes=len(first)
        )
        self.replace(key, report)
        with self.assertRaisesRegex(ValueError, "reused probe"):
            lab.replay(self.root)

    async def test_failed_run_keeps_denominator(self):
        plan = client.Traffic(warmup=1, measured=4, period_ns=1, timeout_ns=1)
        await lab.collect(self.root, "idle", ["off"], traffic=plan)
        result = lab.replay(self.root)
        self.assertFalse(result["archive_complete"])
        summary = result["runs"][0]["summary"]["measured"]
        self.assertEqual(summary["offered"], 4)
        self.assertEqual(summary["errors"], {"timeout": 4})
        self.assertNotIn("scheduled_p95_ns", summary)
