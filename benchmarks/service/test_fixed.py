"""Exercise the real CLI on archived HTTP runs without starting a service."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


class FixedQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())) / "data"
        result = subprocess.run(
            [sys.executable, HERE / "queue_effect.py", "--keep", root],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            check=True,
        )
        cls.root = root
        cls.effects = json.loads(result.stdout)
        cls.original = root / "probes-only/probes-only"
        cls.confirm = root / "probes-confirm/probes-confirm"
        cls.pairs = cls.confirm / "pairs.csv"
        cls.a = cls.confirm / "0001-a/trace.json"
        cls.b = cls.confirm / "0001-b/trace.json"

    def cli(self, code, command, *args):
        result = subprocess.run(
            [sys.executable, "-m", "wakeframe", command, *args, "--json"],
            cwd=ROOT,
            capture_output=True,
        )
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        expected = {
            "check": ("pass", "exceeded", "invalid", "unreliable"),
            "series": ("pass", "fail", "invalid", "review"),
        }
        self.assertEqual(report["status"], expected[command][code])
        return report

    def test_client_and_pair_identity(self):
        self.assertEqual(
            self.effects, json.loads((HERE / "results/queue/effects.json").read_bytes())
        )
        self.assertEqual(self.effects["off"]["verdict"], "met")
        self.assertEqual(self.effects["probes-only"]["verdict"], "incomplete")
        self.assertEqual(self.effects["probes-confirm"]["verdict"], "met")
        self.assertFalse((self.root / "off/off/pairs.csv").exists())
        for folder in (self.original, self.confirm):
            with (folder / "pairs.csv").open(encoding="utf-8", newline="") as file:
                self.assertEqual(
                    list(csv.reader(file)),
                    [["baseline", "current"]]
                    + [
                        [f"{i:04}-a/trace.json", f"{i:04}-b/trace.json"]
                        for i in range(1, 9)
                    ],
                )

    def test_hard_cap_and_original_unfinished_wait(self):
        self.cli(0, "check", self.b, "--max-lag-ms", "20")
        self.cli(1, "check", self.a, "--max-lag-ms", "20")
        self.cli(2, "check", self.b, "--max-lag-ms", "-1")
        self.cli(0, "check", self.b, "--max-lag-ms", "13.811578")
        self.cli(1, "check", self.b, "--max-lag-ms", "13.811577")
        failed = self.original / "0002-a/trace.json"
        (run,) = self.cli(3, "check", failed, "--max-lag-ms", "20")["runs"]
        self.assertEqual(run["unfinished_lag_ms"], 45.242032)
        self.assertIn("unfinished", run["reasons"][0])

    def test_lag_intervals_include_every_pair(self):
        flag = "--max-increase-ms"
        first = self.cli(3, "series", self.original / "pairs.csv", flag, "0")
        self.assertEqual(first["pair_count"], 8)
        self.assertEqual(first["runs"][0]["upper_ms"], 8.317049)
        (run,) = self.cli(0, "series", self.pairs, flag, "0")["runs"]
        self.assertEqual(len(run["pairs"]), 8)
        self.assertEqual(run["median_ms"], -46.965495)
        self.cli(1, "series", self.pairs, flag, "-60")
        self.cli(0, "series", self.pairs, flag, "-40.816165")
        self.cli(3, "series", self.pairs, flag, "-40.816166")

    def test_manifest_needs_six_distinct_pairs(self):
        lines = self.pairs.read_text(encoding="utf-8").splitlines()
        path = self.confirm / "subset.csv"
        for rows, code in ((lines[:6], 2), (lines[:7], 0), (lines + lines[1:2], 2)):
            path.write_text("\n".join(rows), encoding="utf-8")
            self.cli(code, "series", path, "--max-increase-ms", "0")

    def test_damaged_copy_cannot_pass(self):
        # The published archives and the extracted traces stay untouched.
        other = self.confirm / "changed.json"
        pairs = self.confirm / "changed.csv"
        pairs.write_text(
            self.pairs.read_text(encoding="utf-8").replace(
                "0001-b/trace.json", other.name
            ),
            encoding="utf-8",
        )

        def compare(code, metric="max"):
            flag = "--max-lag-ms" if metric == "max" else "--p99-ms"
            single = self.cli(code, "check", other, "--baseline", self.a, flag, "20")
            series = self.cli(code, "series", pairs, f"--{metric}-increase-ms", "0")
            if code == 3:
                self.assertTrue(single["runs"][0]["reasons"])
                (summary,) = series["runs"]
                self.assertIsNone(summary["median_ms"])
                self.assertEqual(len(summary["pairs"]), 8)
                pair = summary["pairs"][0]
                self.assertIsNone(pair["delta_ms"])
                return single["runs"][0]["reasons"][0], pair["reasons"][0]
            if code == 2:
                return single["error"], series["error"]

        other.write_bytes(self.b.read_bytes()[:-10])
        compare(2)
        for fields, code, reason in (
            ({"loop_impl": "different.Loop"}, 2, "loop_impl"),
            ({"dropped_probes": 1}, 3, "dropped probes"),
            ({"duration_ms": 4000}, 3, "unfinished"),
        ):
            data = json.loads(self.b.read_bytes())
            run = data["runs"][0]
            run.update(fields)
            if run["dropped_probes"]:
                del run["probes"][0]
            other.write_text(json.dumps(data), encoding="utf-8")
            for message in compare(code):
                self.assertIn(reason, message)

        for count, code in ((99, 3), (100, 0)):
            data = json.loads(self.b.read_bytes())
            run = data["runs"][0]
            run["next_deadline_ms"] = run["probes"][count]["deadline_ms"]
            del run["probes"][count:]
            run["duration_ms"] = run["probes"][-1]["resumed_ms"]
            other.write_text(json.dumps(data), encoding="utf-8")
            compare(code, "p99")
