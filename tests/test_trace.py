import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from wakeframe.__main__ import main
from tests.test_check import run_of, span


class TraceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.capture = root / "capture.json"
        self.trace = root / "trace.json"

    def save(self, *runs):
        self.capture.write_text(
            json.dumps(dict(version=1, runs=runs)), encoding="utf-8"
        )

    def invoke(self, target=None, expected=0):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = main(
                ["export", str(self.capture), "--trace", str(target or self.trace)]
            )
        self.assertEqual(result, expected, err.getvalue())
        if expected:
            self.assertIn("wakeframe export:", err.getvalue())
            return err.getvalue()
        return json.loads(self.trace.read_text(encoding="utf-8"))["traceEvents"]

    def test_directory_link_to_capture_is_not_replaced(self):
        self.save(run_of(1))
        link = self.trace.with_name("inputs")
        link.symlink_to(self.capture.parent, target_is_directory=True)
        self.capture = link / self.capture.name
        self.invoke(link, expected=2)
        self.assertTrue(link.is_symlink())
        self.assertTrue(self.capture.is_file())

    def test_real_legacy_recording(self):
        recording = Path(__file__).resolve().parents[1] / "examples" / "storm.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "wakeframe",
                "export",
                str(recording),
                "--trace",
                str(self.trace),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = json.loads(recording.read_text(encoding="utf-8"))["runs"]
        events = json.loads(self.trace.read_text(encoding="utf-8"))["traceEvents"]
        processes = [e for e in events if e["name"] == "process_name"]
        self.assertEqual(len(processes), len(runs))
        self.assertEqual(len({p["pid"] for p in processes}), len(runs))
        for run, process in zip(runs, processes):
            self.assertIn(run["name"], process["args"]["name"])
            rows = [e for e in events if e["pid"] == process["pid"]]
            timers = [e for e in rows if e["name"] == "Timer fired"]
            self.assertEqual(len(timers), len(run["probes"]))
            spans = [s for p in run["probes"] for s in p["spans"]]
            callbacks = [e for e in rows if "site" in e["args"]]
            self.assertEqual(len(callbacks), len(spans))
            for row, recorded in zip(callbacks, spans):
                self.assertEqual(row["args"]["site"], recorded["site"])
                self.assertEqual(row["name"], recorded["callback"])
                self.assertAlmostEqual(row["ts"], recorded["start_ms"] * 1000)
                self.assertAlmostEqual(
                    row["ts"] + row["dur"], recorded["end_ms"] * 1000
                )

    def test_tracks_submicroseconds_samples_and_early_firing(self):
        run = run_of(1, sampled=True)
        run.update(
            dropped_callbacks=1,
            dropped_probes=1,
            dropped_samples=2,
            sampling_failed=True,
        )
        run["probes"][0].update(
            fired_ms=9.99,
            timer_lag_ms=0,
            resume_lag_ms=1.01,
            spans=[span('é"test.py:1', 10.123456, 10.123457)],
            unattributed_ms=0.999999,
            samples=[dict(at_ms=10.1, stack=["zip.py:8", "run.py:3"])],
        )
        self.save(run, run)
        events = self.invoke()
        tracks = {
            e["tid"]: e["args"]["name"] for e in events if e["name"] == "thread_name"
        }
        self.assertEqual(len(tracks), 10)
        for pid in {e["pid"] for e in events}:
            rows = {e["name"]: e for e in events if e["pid"] == pid and e["ph"] != "M"}
            info = rows["Recording start"]["args"]
            for key in (
                "dropped_probes",
                "dropped_samples",
                "dropped_callbacks",
                "sampling_failed",
            ):
                self.assertEqual(info[key], run[key])
            for name, track, ts, duration in (
                ("Delayed wait", "Delayed waits", 10000, 1000),
                ("Timer fired", "Timer firings", 9990, None),
                ("work", "Callback overlaps", 10123.456, 0.001),
                ("zip.py:8", "Stack samples", 10100, None),
            ):
                row = rows[name]
                self.assertEqual(tracks[row["tid"]], track)
                self.assertEqual(row["ts"], ts)
                self.assertEqual(row.get("dur"), duration)
                self.assertEqual(row["ph"], "i" if duration is None else "X")
            self.assertEqual(rows["work"]["args"]["site"], 'é"test.py:1')
            self.assertEqual(rows["zip.py:8"]["args"]["stack"], "zip.py:8 <- run.py:3")
            self.assertEqual(rows["Delayed wait"]["args"]["unattributed_ms"], 0.999999)

    def test_no_invented_work_when_probe_early_or_pending(self):
        early = run_of(0)
        early.update(probes_only=True, callbacks=0)
        early["probes"][0].update(fired_ms=9.8, resumed_ms=9.9, resume_lag_ms=0.1)
        pending = run_of()
        pending.update(duration_ms=15, next_deadline_ms=10)
        self.save(early, pending)
        rows = [e for e in self.invoke() if e["ph"] != "M"]
        self.assertTrue(all(e["ph"] == "i" for e in rows))
        self.assertEqual([e["ts"] for e in rows], [0, 9800, 20000, 0, 15000])
        self.assertEqual(rows[-1]["args"]["unfinished_lag_ms"], 5)
        self.assertTrue(rows[2]["args"]["estimated_deadline"])

    def test_validation_and_write_failure_preserve_previous_trace(self):
        self.trace.write_text("previous", encoding="utf-8")
        invalid = run_of(1)
        invalid["probes"][0]["lag_ms"] = 10
        huge = run_of()
        huge["duration_ms"] = 10**13
        for runs, error in (
            ([], "no runs"),
            ([invalid], "inconsistent"),
            ([run_of(1), huge], "range"),
        ):
            self.save(*runs)
            self.assertIn(error, self.invoke(expected=2))
            self.assertEqual(self.trace.read_text(encoding="utf-8"), "previous")
            self.assertCountEqual(
                self.capture.parent.iterdir(), [self.capture, self.trace]
            )
        self.save(run_of(1))
        self.invoke(self.trace.parent, expected=2)

    def test_refuses_capture_aliases(self):
        self.save(run_of(1))
        original = self.capture.read_bytes()
        alias = self.capture.with_name("link")
        alias.symlink_to(self.capture)
        self.trace.hardlink_to(self.capture)
        for path in (self.capture, alias, self.trace):
            self.assertIn("separate", self.invoke(path, expected=2))
            self.assertEqual(path.read_bytes(), original)
