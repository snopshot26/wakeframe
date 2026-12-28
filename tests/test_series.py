import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from wakeframe.__main__ import main
from wakeframe.series import _interval
from .test_check import run_of


class SeriesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.csv = self.root / "pairs.csv"

    def save(self, filename, *runs):
        (self.root / filename).write_text(
            json.dumps(dict(version=1, runs=runs)), encoding="utf-8"
        )

    def build(self, changes, *, multi=False):
        rows = ["baseline,current"]
        for i, delta in enumerate(changes):
            rows.append(f'b{i}.json,"c,{i}.json"')
            baseline = [run_of(1 + i)]
            current = [run_of(1 + i + delta)]
            if multi:
                baseline.append(run_of(2, name="Second"))
                current.insert(0, run_of(5, name="Second"))
            for j, group in enumerate((baseline, current)):
                for run in group:
                    run.update(loop_impl="loop", callbacks=10 + i * 2 + j)
            self.save(f"b{i}.json", *baseline)
            self.save(f"c,{i}.json", *current)
        self.csv.write_text("\n".join(rows), encoding="utf-8")

    def invoke(self, expected, budget="0", metric="max", human=False):
        command = ["series", str(self.csv), f"--{metric}-increase-ms", budget]
        if not human:
            command.append("--json")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(command)
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        self.assertEqual(err.getvalue(), "")
        if human:
            return out.getvalue()
        data = json.loads(out.getvalue())
        self.assertEqual(data["status"], ("pass", "fail", "invalid", "review")[code])
        return data

    def test_exact_interval_and_boundaries(self):
        self.build([1, 4, 2, 3, 4, 0])
        report = self.invoke(0, "4")
        self.assertEqual(report["coverage"], 62 / 64)
        (row,) = report["runs"]
        self.assertEqual(
            (row["lower_ms"], row["median_ms"], row["upper_ms"]), (0, 2.5, 4)
        )
        self.assertEqual([p["delta_ms"] for p in row["pairs"]], [1, 4, 2, 3, 4, 0])
        self.invoke(3)
        self.invoke(1, "-1e-6")
        self.assertIn("median +2.5 ms", self.invoke(3, human=True))

    def test_tighter_interval_and_outliers(self):
        self.build([0, 8, 8, 8, 9, 11, 13, 14, 99])
        report = self.invoke(0, "14")
        self.assertEqual(report["coverage"], 1 - 20 / 512)
        (run,) = report["runs"]
        self.assertEqual(
            (run["lower_ms"], run["median_ms"], run["upper_ms"]), (8, 9, 14)
        )
        self.assertEqual(_interval(1000)[0], 468)

    def test_reordered_runs_and_worst_verdict(self):
        self.build([0, 0, 1, 1, 0, 0], multi=True)
        report = self.invoke(1)
        self.assertEqual(
            [(r["name"], r["status"]) for r in report["runs"]],
            [("Batch", "review"), ("Second", "fail")],
        )
        self.invoke(0, "3")

    def test_p99_decimal_signed_and_incomplete(self):
        self.build([0] * 6)
        for i in range(6):
            self.save(f"b{i}.json", run_of(*([0.3] * 99), 11 + i))
            self.save(f"c,{i}.json", run_of(*([0.2] * 99), 21 + i))
        (row,) = self.invoke(0, "-0.1", "p99")["runs"]
        self.assertEqual(row["median_ms"], -0.1)
        self.assertIn("legacy", row["pairs"][0]["warnings"][0])
        self.invoke(1, "-0.100001", "p99")
        self.save("c,5.json", run_of(*([0.2] * 99)))
        (row,) = self.invoke(3, "-0.1", "p99")["runs"]
        self.assertIsNone(row["lower_ms"])
        self.assertIsNone(row["pairs"][-1]["delta_ms"])
        self.assertIn("100", row["pairs"][-1]["reasons"][0])

    def test_unreliable_pair_is_never_discarded(self):
        self.build([0] * 7)
        for bad in (dict(run_of(1), dropped_probes=1), dict(run_of(1), duration_ms=25)):
            self.save("b0.json", bad)
            (run,) = self.invoke(3, "10")["runs"]
            self.assertIsNone(run["median_ms"])
            self.assertTrue(run["pairs"][0]["reasons"])
            self.assertEqual(len(run["pairs"]), 7)

    def test_matching_settings_across_pairs_even_if_first_is_legacy(self):
        self.build([0] * 6)
        self.save("b0.json", run_of(1))
        for bad in (
            dict(run_of(1), loop_impl="other"),
            run_of(1, sampled=True),
            dict(run_of(1), probes_only=True, callbacks=0),
            run_of(1, name="other"),
        ):
            self.save("b5.json", bad)
            self.assertIn("pair 6 baseline", self.invoke(2)["error"])
        for runs in ([], [run_of(1), run_of(2)], [run_of(1, name=" ")]):
            self.save("b5.json", *runs)
            self.assertIn("unique", self.invoke(2)["error"])

    def test_repeated_budget_cannot_hide_invalid_or_stricter_limit(self):
        self.build([1] * 6)
        for metric in ("max", "p99"):
            flag = f"--{metric}-increase-ms"
            for first in ("bogus", "0"):
                err = io.StringIO()
                with (
                    contextlib.redirect_stderr(err),
                    self.assertRaises(SystemExit) as raised,
                ):
                    main(["series", str(self.csv), flag, first, flag + "=10", "--json"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("only once", err.getvalue())

    def test_bad_manifest_or_budget(self):
        for raw in (
            b"\xff",
            b"",
            b"current,baseline",
            b"baseline,current\na,b,c",
            b"baseline,current\n,foo",
            b'baseline,current\n"a,b',
            b"baseline,current\n" + b"a,b\n" * 1001,
        ):
            self.csv.write_bytes(raw)
            self.invoke(2)
        self.build([0] * 5)
        self.assertIn("at least 6", self.invoke(2)["error"])
        self.build([0] * 6)
        for bad in ("nan", "1e999", "-1e-999", "0.100000000000000001"):
            self.assertIn("--max-increase-ms", self.invoke(2, bad)["error"])

    def test_duplicate_captures_and_invalid_recordings(self):
        self.build([0] * 6)
        last = self.root / "c,5.json"
        last.write_bytes((self.root / "b0.json").read_bytes())
        self.assertIn("reused", self.invoke(2)["error"])
        last.write_text("[]", encoding="utf-8")
        self.assertIn("pair 6 current", self.invoke(2)["error"])
        last.unlink()
        self.invoke(2)
        text = self.csv.read_text(encoding="utf-8")
        self.csv.write_text(text.replace("c,5.json", "./b0.json"), encoding="utf-8")
        self.assertIn("reused", self.invoke(2)["error"])
