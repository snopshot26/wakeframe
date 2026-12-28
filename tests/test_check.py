import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from wakeframe.__main__ import main


def run_of(*lags, name="Batch", sampled=False):
    probes = []
    deadline = 10
    for lag in lags:
        resumed = deadline + lag
        probe = dict(
            deadline_ms=deadline,
            fired_ms=resumed,
            resumed_ms=resumed,
            lag_ms=lag,
            timer_lag_ms=lag,
            resume_lag_ms=0,
            spans=[],
            unattributed_ms=lag,
        )
        if sampled:
            probe["samples"] = []
        probes.append(probe)
        deadline += (int(lag // 10) + 1) * 10
    run = dict(
        name=name,
        probes_only=False,
        callbacks=2 * len(lags),
        dropped_callbacks=0,
        interval_ms=10,
        duration_ms=deadline,
        dropped_probes=0,
        probes=probes,
    )
    if sampled:
        run.update(sample_ms=1, sampling_failed=False, dropped_samples=0)
    return run


def span(site, start, end):
    return dict(site=site, callback="work", start_ms=start, end_ms=end)


class CheckTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = root / "capture.json"
        self.baseline = root / "baseline.json"

    def save(self, *runs, baseline=False):
        path = self.baseline if baseline else self.file
        path.write_text(json.dumps(dict(version=1, runs=runs)), encoding="utf-8")

    def invoke(self, expected, *args, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        command = ["check", str(self.file), *args]
        if as_json:
            command.append("--json")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(command)
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        self.assertEqual(err.getvalue(), "")
        if not as_json:
            return out.getvalue()
        result = json.loads(out.getvalue())
        self.assertEqual(
            result["status"], ["pass", "exceeded", "invalid", "unreliable"][expected]
        )
        return result

    def test_cli_process_and_legacy_capture(self):
        recording = Path(__file__).resolve().parents[1] / "examples" / "storm.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "wakeframe",
                "check",
                str(recording),
                "--max-lag-ms",
                "100",
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        storm, workers = json.loads(result.stdout)["runs"]
        self.assertEqual(storm["worst"]["sites"][0]["site"], "demo.py:14")
        self.assertEqual(workers["status"], "pass")

    def test_extreme_change_cannot_round_down_to_a_pass(self):
        self.save(run_of(10_000_000_000))
        self.save(run_of(0.000003), baseline=True)
        result = self.invoke(
            2, "--baseline", str(self.baseline), "--max-increase-ms", "9999999999.999996"
        )
        self.assertIn("precision", result["error"])

    def test_exact_limits_and_independent_runs(self):
        self.save(run_of(0), run_of(0.000001), run_of(0))
        result = self.invoke(1, "--max-lag-ms", "0")
        self.assertEqual(
            [r["status"] for r in result["runs"]], ["pass", "exceeded", "pass"]
        )
        self.invoke(0, "--max-lag-ms", ".000001")

    def test_nearest_rank_and_both_limits(self):
        for n in (100, 101, 199, 200):
            with self.subTest(count=n):
                self.save(run_of(*range(n, 0, -1)))
                rank = (99 * n + 99) // 100
                result = self.invoke(0, "--p99-ms", str(rank))
                self.assertEqual(result["runs"][0]["p99_ms"], rank)
                failure = self.invoke(1, "--p99-ms", str(rank - 1), "--max-lag-ms", "1")
                self.assertEqual(
                    failure["runs"][0]["exceeded"], ["max_lag_ms", "p99_ms"]
                )

    def test_unreliable_takes_precedence_and_preserves_evidence(self):
        self.save(run_of(*([5] * 100)), run_of(*([1] * 99)), run_of())
        a, b, c = self.invoke(3, "--p99-ms", "2")["runs"]
        self.assertEqual(a["status"], "exceeded")
        self.assertIsNone(b["p99_ms"])
        self.assertIn("100", b["reasons"][0])
        self.assertIsNone(c["worst"])
        self.assertIsNone(c["max_lag_ms"])
        self.save()
        self.assertIn("no runs", self.invoke(3, "--max-lag-ms", "10")["error"])

    def test_dropped_probes_prevent_pass_or_reliable_exceedance(self):
        run = run_of(3)
        run["dropped_probes"] = 1
        self.save(run)
        self.invoke(3, "--max-lag-ms", "4")
        failure = self.invoke(3, "--max-lag-ms", "2")["runs"][0]
        self.assertEqual(failure["exceeded"], ["max_lag_ms"])
        self.assertIn("dropped probes", failure["reasons"][0])

    def test_early_timer_and_probes_only(self):
        run = run_of(0)
        run.update(probes_only=True, callbacks=0)
        run["probes"][0].update(fired_ms=9.8, resumed_ms=9.9, resume_lag_ms=0.1)
        self.save(run)
        self.invoke(0, "--max-lag-ms", "0")

    def test_worst_evidence_is_local_and_diagnostic_loss_is_a_warning(self):
        run = run_of(9, 10, sampled=True)
        run.update(dropped_callbacks=1, dropped_samples=1, sampling_failed=True)
        first, worst = run["probes"]
        first.update(spans=[span("other.py:1", 10, 19)], unattributed_ms=0)
        worst.update(
            spans=[
                span("a.py:5", 20, 22),
                span("b.py:3", 22, 25),
                span("a.py:5", 25, 27),
            ],
            unattributed_ms=3,
            samples=[
                dict(at_ms=21, stack=["zip.py:7", "a.py:9"]),
                dict(at_ms=23, stack=["b.py:4"]),
                dict(at_ms=26, stack=["zip.py:7", "a.py:9"]),
            ],
        )
        self.save(run)
        args = ("--max-lag-ms", "10")
        result = self.invoke(0, *args)["runs"][0]
        self.assertEqual(len(result["warnings"]), 3)
        evidence = result["worst"]
        self.assertEqual(
            evidence["sites"],
            [dict(site="a.py:5", occupied_ms=4), dict(site="b.py:3", occupied_ms=3)],
        )
        self.assertEqual(evidence["unattributed_ms"], 3)
        self.assertEqual(
            evidence["hotspot"], dict(stack=["zip.py:7", "a.py:9"], hits=2, total=3)
        )
        output = self.invoke(0, *args, as_json=False)
        for text in ("a.py:5", "uncovered 3 ms", "sampled 2/3", "zip.py:7"):
            self.assertIn(text, output)

    def test_baseline_deltas_follow_order_even_with_repeated_names(self):
        self.save(run_of(4), run_of(2))
        self.save(run_of(2), run_of(6), baseline=True)
        output = self.invoke(0, "--max-lag-ms", "4", "--baseline", str(self.baseline))
        self.assertEqual(
            [r["delta"] for r in output["runs"]],
            [{"max_lag_ms": 2}, {"max_lag_ms": -4}],
        )

    def compare(self, expected, *args, as_json=True):
        return self.invoke(
            expected, "--baseline", str(self.baseline), *args, as_json=as_json
        )

    def test_loop_compatibility(self):
        current = run_of(1)
        current.update(probes_only=True, callbacks=0, loop_impl="uvloop.Loop")
        self.save(current)
        self.save(dict(current, loop_impl="asyncio.SelectorEventLoop"), baseline=True)
        self.assertIn("loop_impl", self.compare(2, "--max-lag-ms", "2")["error"])
        self.save(current, baseline=True)
        self.compare(0, "--max-lag-ms", "2")
        del current["loop_impl"]
        self.save(current, baseline=True)
        result = self.compare(0, "--max-lag-ms", "2")
        self.assertIn("legacy", result["runs"][0]["warnings"][0])
        for invalid in (None, 1, " "):
            self.save(dict(current, loop_impl=invalid))
            self.assertIn("loop_impl", self.invoke(2, "--max-lag-ms", "2")["error"])

    def test_signed_limits_at_decimal_boundaries(self):
        for current, prior, equal, below in [
            (0.4, 0.1, "0.3", "0.299999"),
            (0.2, 0.3, "-0.1", "-0.100001"),
            (0.099999, 0.1, "-1e-6", "-2e-6"),
            (0, 0, "0", "-1"),
        ]:
            with self.subTest(current=current, prior=prior):
                self.save(run_of(current))
                self.save(run_of(prior), baseline=True)
                result = self.compare(0, "--max-increase-ms", equal)
                self.assertEqual(result["limits"], {"max_increase_ms": float(equal)})
                self.assertEqual(
                    result["runs"][0]["delta"], {"max_lag_ms": float(equal)}
                )
                failure = self.compare(1, "--max-increase-ms", below)
                self.assertEqual(failure["runs"][0]["exceeded"], ["max_increase_ms"])

    def test_p99_change_uses_each_runs_own_rank(self):
        self.save(run_of(*([2] * 99), 12))
        self.save(run_of(*([1] * 198), 15, 16), baseline=True)
        self.compare(0, "--p99-increase-ms", "1")
        row = self.compare(1, "--p99-increase-ms", "0")["runs"][0]
        self.assertEqual(row["delta"], {"max_lag_ms": -4, "p99_ms": 1})
        self.assertEqual(row["exceeded"], ["p99_increase_ms"])
        args = (
            "--max-lag-ms",
            "11",
            "--p99-ms",
            "2",
            "--max-increase-ms",
            "-5",
            "--p99-increase-ms",
            "0",
        )
        row = self.compare(1, *args)["runs"][0]
        self.assertEqual(
            row["exceeded"], ["max_lag_ms", "max_increase_ms", "p99_increase_ms"]
        )
        text = self.compare(1, *args, as_json=False)
        self.assertIn("max increase exceeded: -4.0 > -5.0 ms", text)
        self.assertIn("p99 increase exceeded", text)

    def test_repeated_limits_and_baselines_cannot_override_a_failure(self):
        self.save(run_of(*([66] * 100)))
        self.save(run_of(*([0] * 100)), baseline=True)
        for flag in (
            "--max-lag-ms",
            "--p99-ms",
            "--max-increase-ms",
            "--p99-increase-ms",
        ):
            args = ["--baseline", str(self.baseline)] if "increase" in flag else []
            self.invoke(1, *args, flag, "20")
            self.invoke(0, *args, flag, "100")
            for first in ("20", "100", "invalid"):
                with self.subTest(flag=flag, first=first):
                    self.reject_duplicate(*args, flag, first, f"{flag}=100")
        self.reject_duplicate(
            "--baseline",
            str(self.baseline),
            "--max-increase-ms",
            "20",
            f"--baseline={self.file}",
        )

    def reject_duplicate(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as exc:
                main(["check", str(self.file), *args, "--json"])
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("only once", err.getvalue())

    def test_change_limits_require_valid_baseline_and_numbers(self):
        self.save(run_of(1))
        for key in ("--max-increase-ms", "--p99-increase-ms"):
            self.assertIn("--baseline", self.invoke(2, key, "1")["error"])
            self.compare(2, key, "1")
            for value in (
                "nan",
                "-inf",
                "1e309",
                "-1e-500",
                "1e-999999999999999999999",
                "0.0999999999999999999",
                "x",
            ):
                self.assertIn(key, self.compare(2, key, value)["error"])
        self.baseline.write_text('{"version":1,"runs":[', encoding="utf-8")
        self.assertIn(
            str(self.baseline), self.compare(2, "--max-increase-ms", "1")["error"]
        )
        self.save(run_of(1, name="Other"), baseline=True)
        self.assertIn("name", self.compare(2, "--max-increase-ms", "1")["error"])

    def test_changes_with_incomplete_recordings_fail_closed(self):
        good = run_of(*([1] * 100))
        for bad in (run_of(), run_of(*([1] * 99)), dict(good, dropped_probes=1)):
            for current, baseline in ((bad, good), (good, bad)):
                self.save(run_of(*([3] * 100)), current)
                self.save(good, baseline, baseline=True)
                a, b = self.compare(3, "--p99-increase-ms", "0")["runs"]
                self.assertEqual(a["status"], "exceeded")
                self.assertEqual(b["delta"], {})
                self.assertEqual(b["exceeded"], [])
                self.assertNotIn("worst_change", b)
                self.assertTrue((b if current is bad else b["baseline"])["reasons"])

    def test_shutdown_checks_reference_and_signed_ceiling(self):
        prior = run_of(0.3)
        self.save(prior, baseline=True)
        args = ("--max-increase-ms", "-0.1")
        self.save(dict(run_of(0.1), duration_ms=20.2))
        self.compare(0, *args)
        self.save(dict(run_of(0.1), duration_ms=20.200001))
        row = self.compare(3, *args)["runs"][0]
        self.assertIn("unfinished", row["reasons"][0])
        self.assertEqual(row["delta"], {})
        self.save(run_of(0.1))
        self.save(dict(prior, duration_ms=20.3), baseline=True)
        self.compare(0, *args)
        self.save(dict(prior, duration_ms=20.300001), baseline=True)
        row = self.compare(3, "--max-increase-ms", "100")["runs"][0]
        self.assertIn("unfinished", row["baseline"]["reasons"][0])

    def test_p99_shutdown_ceiling_is_independent_of_maximum(self):
        steady = run_of(*([1] * 99), 8)
        overdue = dict(steady, duration_ms=1013)
        self.save(overdue)
        self.save(steady, baseline=True)
        self.compare(0, "--max-increase-ms", "0", "--p99-increase-ms", "2")
        self.compare(3, "--max-increase-ms", "0", "--p99-increase-ms", "1.999999")
        self.save(steady)
        self.save(overdue, baseline=True)
        self.compare(0, "--max-increase-ms", "0")
        self.compare(3, "--p99-increase-ms", "2")

    def test_probes_only_reports_uncovered_difference(self):
        self.save(dict(run_of(1), probes_only=True, callbacks=0))
        self.save(dict(run_of(3), probes_only=True, callbacks=0), baseline=True)
        row = self.compare(0, "--max-increase-ms", "-2")["runs"][0]
        self.assertEqual(row["worst_change"], {"unattributed_ms": -2, "sites": []})

    def test_legacy_ambiguity_on_either_side_of_change(self):
        legacy = dict(run_of(9.999999), duration_ms=37)
        explicit = dict(legacy, next_deadline_ms=30)
        for current, baseline in ((legacy, explicit), (explicit, legacy)):
            self.save(current)
            self.save(baseline, baseline=True)
            row = self.compare(3, "--max-increase-ms", "0")["runs"][0]
            bad = row if current is legacy else row["baseline"]
            self.assertIn("ambiguous", bad["reasons"][0])
            self.assertEqual(row["delta"], {})
        self.save(explicit)
        self.save(explicit, baseline=True)
        self.compare(0, "--max-increase-ms", "0")

    def test_largest_increases_rank_all_sites_from_the_worst_pair(self):
        def recording(*sites, gap):
            at = 10
            spans = []
            for name, duration in sites:
                spans.append(span(name, at, at + duration))
                at += duration
            run = run_of(at - 10 + gap, 1)
            run["probes"][0].update(spans=spans, unattributed_ms=gap)
            return run

        common = (("a", 8), ("b", 7), ("c", 6))
        current = recording(
            *common, ("d", 1), ("e", 2), ("d", 3), ("f", 1), ("g", 1), gap=1
        )
        old = recording(*common, ("d", 1), ("gone", 3), gap=4)
        self.save(current)
        self.save(old, baseline=True)
        args = ("--max-increase-ms", "2")
        row = self.compare(0, *args)["runs"][0]
        self.assertEqual(row["baseline"]["worst"]["unattributed_ms"], 4)
        self.assertEqual(
            row["worst_change"],
            dict(
                unattributed_ms=-3,
                sites=[
                    dict(site="d", occupied_ms=4, baseline_ms=1, increase_ms=3),
                    dict(site="e", occupied_ms=2, baseline_ms=0, increase_ms=2),
                    dict(site="f", occupied_ms=1, baseline_ms=0, increase_ms=1),
                ],
            ),
        )
        output = self.compare(0, *args, as_json=False)
        self.assertIn("uncovered change -3.0 ms", output)
        self.assertIn("'d': +3.0 ms", output)
        for side in (current, old):
            side["dropped_callbacks"] = 1
            self.save(current)
            self.save(old, baseline=True)
            row = self.compare(0, *args)["runs"][0]
            self.assertNotIn("worst_change", row)
            self.assertIn("omitted", row["warnings"][-1])
            self.assertEqual(row["delta"], {"max_lag_ms": 1})
            side["dropped_callbacks"] = 0

    def test_baseline_incompatible_settings(self):
        self.save(run_of(2))
        for changes in [
            dict(name="Different"),
            dict(interval_ms=5),
            dict(probes_only=True, callbacks=0),
        ]:
            self.save({**run_of(2), **changes}, baseline=True)
            self.invoke(2, "--max-lag-ms", "3", "--baseline", str(self.baseline))
        for runs in [[run_of(2, sampled=True)], [run_of(2), run_of(2)]]:
            self.save(*runs, baseline=True)
            self.invoke(2, "--max-lag-ms", "3", "--baseline", str(self.baseline))

    def test_bad_baseline_cannot_pass(self):
        self.save(run_of(*range(100)))
        args = ("--baseline", str(self.baseline), "--p99-ms", "100")
        self.invoke(2, *args)
        self.save(baseline=True)
        self.invoke(3, *args)
        self.save(run_of(3), baseline=True)
        row = self.invoke(3, *args)["runs"][0]
        self.assertEqual(row["delta"], {})
        self.assertTrue(row["baseline"]["reasons"])

    def test_invalid_limits(self):
        self.save(run_of(1))
        self.invoke(2)
        for limit in ("nan", "inf", "1e900", "-1", "fast"):
            self.invoke(2, "--p99-ms", limit)

    def test_invalid_files(self):
        self.invoke(2, "--max-lag-ms", "1")
        for raw in [
            b"\xff",
            b"{",
            b"[]",
            b'{"version":true,"runs":[]}',
            b'{"version":2,"runs":[]}',
            b'{"version":1,"runs":[],"runs":[]}',
            b'{"version":1,"runs":[null]}',
            b"[" * 1500 + b"]" * 1500,
        ]:
            self.file.write_bytes(raw)
            self.invoke(2, "--max-lag-ms", "1")

    def test_missing_probe_or_fabricated_deadline_is_invalid(self):
        missing = run_of(1, 89, 1)
        del missing["probes"][1]
        missing["next_deadline_ms"] = 120
        prefix = run_of(1, 1)
        del prefix["probes"][0]
        shifted = run_of(15, 2)
        shifted["probes"][1].update(deadline_ms=25, fired_ms=27, resumed_ms=27)
        tail = dict(run_of(9), duration_ms=38, next_deadline_ms=29)
        args = ("--max-lag-ms", "10")
        for bad in (prefix, missing, shifted, tail, dict(run_of(), next_deadline_ms=5)):
            self.save(bad)
            self.assertIn("cadence", self.invoke(2, *args)["error"])
            self.save(run_of(1))
            self.save(bad, baseline=True)
            self.invoke(2, *args, "--baseline", str(self.baseline))
        self.save(dict(prefix, dropped_probes=1))
        self.invoke(3, *args)
        self.save(dict(missing, dropped_probes=1))
        self.invoke(2, *args)

    def test_rounded_tick_can_touch_the_previous_resumption(self):
        run = run_of(10, 2)
        run["duration_ms"] = 32
        for start, code in [(19.999999, 2), (20, 0), (30, 0)]:
            run["probes"][1].update(
                deadline_ms=start, fired_ms=start + 2, resumed_ms=start + 2
            )
            self.save(run)
            self.invoke(code, "--max-lag-ms", "10")

    def test_legacy_ambiguous_pending_timer_cannot_pass(self):
        run = dict(run_of(9.999999), duration_ms=37)
        self.save(run)
        args = ("--max-lag-ms", "10")
        row = self.invoke(3, *args)["runs"][0]
        self.assertEqual(row["unfinished_lag_ms"], 7)
        self.assertIn("ambiguous", row["reasons"][0])
        both = self.invoke(3, "--max-lag-ms", "5")["runs"][0]
        self.assertIn("ambiguous", both["reasons"][0])
        self.invoke(0, "--max-lag-ms", "17")
        self.save(run, baseline=True)
        self.save(dict(run, next_deadline_ms=30))
        self.invoke(0, *args)
        row = self.invoke(3, *args, "--baseline", str(self.baseline))["runs"][0]
        self.assertIn("ambiguous", row["baseline"]["reasons"][0])
        self.assertEqual(row["delta"], {})
        self.save(dict(run, next_deadline_ms=20))
        self.invoke(3, *args)

    def test_unfinished_stall_at_shutdown_blocks_a_pass(self):
        # Last deadline 1000, resumption 1023. Skip two ticks to 1030.
        run = run_of(*([1] * 99), 23)
        run["duration_ms"] = 1200
        for legacy in (True, False):
            if not legacy:
                run["next_deadline_ms"] = 1030.000001
            self.save(run)
            for limit in ("--max-lag-ms", "--p99-ms"):
                result = self.invoke(3, limit, "50")["runs"][0]
                self.assertAlmostEqual(result["unfinished_lag_ms"], 170, places=5)
                self.assertIn("unfinished", result["reasons"][0])
                self.assertEqual(result["p99_ms"], 1)
                self.assertEqual(result["max_lag_ms"], 23)
            self.invoke(0, "--max-lag-ms", "170")
        run["next_deadline_ms"] = 1250
        self.save(run)
        self.invoke(2, "--max-lag-ms", "50")

    def test_invalid_metadata(self):
        for changes in [
            dict(dropped_probes=-1),
            dict(probes_only=0),
            dict(interval_ms=0),
            dict(duration_ms=1),
            dict(callbacks=False),
            dict(callbacks=0),
            dict(probes=None),
            dict(sample_ms=1),
        ]:
            self.save({**run_of(2), **changes})
            self.invoke(2, "--max-lag-ms", "1")

    def test_invalid_data_in_non_worst_probe(self):
        for changes in [
            dict(lag_ms=False),
            dict(lag_ms=float("nan")),
            dict(lag_ms=0),
            dict(unattributed_ms=0),
            dict(fired_ms=13),
            dict(spans=[None]),
            dict(spans=[span("a", 10, 11), span("b", 10, 11)], unattributed_ms=0),
            dict(samples=[dict(at_ms=15, stack=["a"])]),
            dict(samples=[dict(at_ms=11, stack=[1])]),
        ]:
            with self.subTest(changes=changes):
                run = run_of(2, 8, sampled=True)
                run["probes"][0].update(changes)
                self.save(run)
                self.invoke(2, "--max-lag-ms", "20")

    def test_capture_text_cannot_emit_terminal_controls(self):
        self.save(run_of(1, name="line\n\x1b[2J"))
        text = self.invoke(0, "--max-lag-ms", "1", as_json=False)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("line\n", text)
