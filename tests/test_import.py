"""Shared version 1 import cases for read_runs and the offline viewer."""

import json
import tempfile
import unittest
from pathlib import Path

from wakeframe.recording import read_runs, unfinished_lag


class ImportTests(unittest.TestCase):
    def test_import_contract(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run.json"
        fixture = Path(__file__).parent / "fixtures" / "import.json"
        data = json.loads(fixture.read_text(encoding="utf-8"))
        for case in data["cases"]:
            with self.subTest(case=case["name"]):
                probes = [data["probe"] | p for p in case.get("probes", [{}])]
                run = data["run"] | case.get("run", {}) | {"probes": probes}
                raw = case.get("raw", json.dumps({"version": 1, "runs": [run]}))
                path.write_text(raw, encoding="utf-8")
                if case["expect"] == "reject":
                    with self.assertRaises(ValueError):
                        read_runs(path)
                    continue
                runs = read_runs(path)
                if not runs:
                    self.assertEqual(case["expect"], "partial")
                    continue
                (saved,) = runs
                if "off" in case:
                    self.assertIs(saved["probes_only"], case["off"])
                # Diagnostic loss is relevant to the viewer even when the CLI
                # can still evaluate a particular timing budget.
                partial = (
                    not saved["probes"]
                    or saved["dropped_probes"]
                    or saved["dropped_callbacks"]
                    or saved.get("dropped_samples")
                    or saved.get("sampling_failed")
                    or unfinished_lag(saved)[1] > 0
                )
                self.assertEqual(case["expect"], "partial" if partial else "complete")

    def test_legacy_peaks(self):
        path = Path(__file__).parents[1] / "examples" / "storm.json"
        runs = read_runs(path)
        self.assertEqual(
            [(len(r["probes"]), max(p["lag_ms"] for p in r["probes"])) for r in runs],
            [(62, 328.060928), (78, 37.856884)],
        )
