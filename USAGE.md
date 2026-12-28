# Wakeframe

Find which scheduled callbacks occupied a delayed asyncio probe's wait. Trace callbacks on a standard CPython 3.11–3.14 event loop or measure timing alone on asyncio and uvloop. The profiler has no runtime dependencies.

## Try it locally

Use an installed wheel or run from the source checkout root. This demo works offline in either case.

```sh
python -m wakeframe demo --html comparison.html --json comparison.json
```

Open `comparison.html` and select **Peak**. Keep `comparison.json` for the CLI or viewer. The wheel includes the demo code. The tests, fixed recordings under `examples/` and HTTP benchmark files are in the source checkout.

To test and install from source in a fresh environment, run

```sh
python -m unittest discover -v
python -m pip install .
```

To profile your own script, replace `service.py` and its arguments in this command.

```sh
wakeframe run --interval-ms 10 --capacity 50000 --json capture.json service.py --port 8000
```

Open the HTML file locally. The default output is `wakeframe.html`. Use distinct file names to keep reports. Existing output files are replaced. Put profiler options before the script name. Remaining arguments go to the script. Run only trusted scripts, which execute normally in this process.

The demo runs two bursts of 100 tasks with a synchronous three-millisecond sleep each. Then four workers share the same number of jobs and yield after each job. Look for the task creation lines in `demo.py`. Capping the number of ready tasks limits the work ahead of the probe. A blocking operation still occupies the loop. Actual timings depend on the machine.

The CLI captures calls to `asyncio.run()` and `asyncio.Runner.run()` on the invoking thread. Sequential calls produce separate runs held in memory until exit. Runner shutdown is outside the recording. Use the context manager for manually driven loops, long services, or a narrower window.

## Import saved recordings

Open a local HTML report, choose **Import JSON** and select one or more
Wakeframe version 1 files together. Files stay in the browser. If a file
cannot be read or contains contradictory data, the viewer keeps the
previous runs, reference and selected probe. **Reset** restores the
embedded recording.

Select at most **128 MiB total** per import. Larger selections are rejected
before reading any file. Try fewer files or record a shorter capture.
The browser needs extra memory to decode and validate the data. A smaller
file can still exhaust memory, especially with many runs, callbacks or
samples. This limit applies to the file picker only. An HTML report already
contains its recording, which the browser loads when you open the page.
See the [long recording checks](https://github.com/snopshot26/wakeframe/blob/3bf902bdaab3f30407f1ec0808d22599606eb157/benchmarks/long-report/README.md).

A **Partial** row still shows the retained measurements. Select it to see
what is missing. Dropped records, failed sampling, an overdue probe at
shutdown or a run with no completed probes prevent a comparison in the
viewer. Use `wakeframe check` for a timing budget. Loss of callbacks or
stack samples alone leaves the recorded probe times usable for that check.

## Follow a delay to a scheduling line

Choose **Peak** to inspect the longest completed wait. Select a bar or use
the previous and next probe buttons to inspect another wait. Tab to a
button and press Enter or Space to use it from the keyboard.

1. Compare **Timer lag** with **Continuation lag**. The timer fires and
   queues a callback. Time until that callback runs approximates how long
   a ready task might wait. It does not measure when a socket or a
   particular request became ready. Callback overlap before and after
   firing counts only time from the deadline to resumption.
2. Under **Scheduling sites**, choose **Selected probe**. Sites are ranked
   by time inside that wait. In the source checkout's `examples/storm.json`, select
   Storm and inspect `demo.py:14`. It queues many `tiny_job` tasks.
   Expand **Callback fragments in execution order** to distinguish one long
   overlap from a series of short ones. Each fragment is clipped to the
   wait. The fragment count cannot establish queue depth.
3. Check the striped, **unattributed** portion. Gaps can include
   unobserved work. Even a fully covered peak cannot explain an entire
   request. A dependency can delay a client while probes run normally,
   including before a burst of local callbacks. Compare client and handler
   timings by request ID with aligned clocks before drawing conclusions.

With callback tracing off, **Record scheduling sites** shows a command
for a separate diagnostic run with the same interval. Use a standard
CPython loop with unmodified hooks and a fresh output path. Measure any
change in client latency independently with tracing off.

## Measure lag without tracing callbacks

For a low-overhead first pass, use `Wakeframe(probes_only=True)` without
sampling. This context uses the loop’s public clock, timer, scheduling and
cancellation APIs. It never inspects or modifies asyncio handles and starts
no helper thread. The report still separates timer delay from continuation
delay. All lag is unattributed.

For an application that already uses uvloop, run
`wakeframe run --probes-only --json timing.json service.py`. The CLI wraps
the public `asyncio.Runner.run` method used by `uvloop.run` and leaves loop
selection to the script. For an explicit window without wrapping the runner,
use the context manager directly. This example requires uvloop installed
separately.

```python
import asyncio
import uvloop
from wakeframe import Wakeframe, write_report

async def main():
    with Wakeframe(probes_only=True, interval_ms=5) as capture:
        await asyncio.sleep(0.2)
    write_report(capture.report(), json_path="timing.json")

uvloop.run(main())
```

uvloop has a millisecond clock. A zero delay can hide a submillisecond wait,
and a fractional deadline can fire early. Use an interval of at least 1 ms
on nonstandard loops. Other asyncio-compatible loops are untested. Callback
tracing and stack sampling both require a standard CPython loop. Wakeframe
rejects unsupported combinations at entry.

## Record a pytest window

Install the optional dependencies from the checkout. Save the example as `test_queue.py`.

```python
import asyncio
import pytest

@pytest.mark.asyncio
async def test_queue(wakeframe_capture):
    with wakeframe_capture(interval_ms=2):
        await asyncio.sleep(0.05)  # Replace this with the workload.
```

```sh
python -m pip install '.[pytest]'
python -m pytest -p wakeframe.pytest_plugin --wakeframe-dir results test_queue.py
```

The plugin loads only when requested. Enter a window on a running loop. Each window uses timing only by default. For callback tracing on standard CPython pass `probes_only=False`. Keep the loop running long enough for a delayed probe to resume.

During fixture teardown, each test that opened a window gets a fresh directory with `capture.json` and `report.html`. Sequential windows become separate runs. If the test raises, pytest still reports the failure and the fixture saves diagnostics. Treat a partial capture as diagnostic only. A failed test cannot establish a performance baseline. With no output option the files live under pytest's temporary directory.

Run names derive from the pytest node ID and window order. Use stable test paths, parameter IDs and ordering for comparisons. The report directory includes a random suffix so reruns and parallel workers do not overwrite one another.

## Open a recording in Perfetto

Convert a saved version 1 recording offline. The first command uses the
source checkout's two-run example. You can also open the exported
`storm.trace.json` from the release directly in Perfetto. The second
command uses your own capture.

```sh
python -m wakeframe export examples/storm.json --trace storm.trace.json
wakeframe export capture.json --trace trace.json
```

Choose **Open trace file** in [Perfetto](https://ui.perfetto.dev/) and
select the exported file. Expand **Run 1** and zoom into a long **Delayed
wait**. Click a callback beneath that interval and inspect `site` in the
event arguments to find its scheduling line. Use the `probe` number to
match events within one run.

Each run has its own labelled process starting at zero. Process and thread
IDs group observations for display. The alignment of two runs says nothing
about concurrency or wall-clock time. The file uses Chrome trace event JSON
with timestamps and durations in microseconds, including fractional values.
Arguments ending in `_ms` keep the recording's milliseconds.

| Track | How to read it |
| --- | --- |
| Recording | Select the start marker for retained probe count, tracing mode, drop counts and any sampling failure. Select the end marker for pending delay at shutdown. |
| Delayed waits | Positive lag from the planned deadline to the observed continuation. Inspect `unattributed_ms` for time without an observed callback. |
| Timer firings | One instant per completed probe, including early firings. Inspect `timer_lag_ms` and `resume_lag_ms` separately. An early timer can fire before the wait begins. |
| Callback overlaps | Only the portion of each observed callback inside a completed wait. A scheduling site can differ from the code that ran. |
| Stack samples | One instant per saved sample, labelled by its innermost frame. The `stack` argument lists callers outward. |

Empty tracks may be hidden. Gaps can reflect missed work, disabled tracing
or dropped records. Callback overlap and sampled stacks cannot establish
cause or CPU time. An unfinished probe produces no wait slice. At the end
marker, `unfinished_lag_ms` and `possible_lag_ms` give the lower and upper
estimates of delay already observed at shutdown. Older recordings lack the
next deadline, so the exporter estimates it from the probe cadence.

Export validates the recording with the same reader as `check`. Exit code 0
means the file was written, even for runs with losses or no completed probes.
A recording with no runs, invalid input, or an output error exits with 2.
Use a distinct output path. An existing trace is replaced only after a
successful conversion. Review names, scheduling sites and sampled frames
before sharing the file.

## Check a recording in CI

Save a fresh recording for each job. Check it only after the workload succeeds.
The recorder can also save partial results when a script fails. Use a unique
output path so a failed capture cannot leave an older result in use.

```sh
wakeframe run --interval-ms 10 --sample-ms 5 --json current.json workload.py &&
  wakeframe check current.json --max-lag-ms 50 --p99-ms 10 --json > result.json
```

Choose any combination of the four limits below. All values are in
milliseconds and must be finite. Use decimals that round-trip through a
Python float. Wakeframe rejects limits that would silently lose precision.
You can combine different limits. Supply each limit and `--baseline` at most
once. A duplicate is a command syntax error (exit 2, usage on stderr, no
JSON output). Check for repeated options when a CI job adds its own flags.

| Limit | What each run must meet |
| --- | --- |
| `--max-lag-ms N` | Maximum lag ≤ N, with N ≥ 0 |
| `--p99-ms N` | p99 lag ≤ N, with N ≥ 0 |
| `--max-increase-ms N` | Current maximum minus baseline maximum ≤ N |
| `--p99-increase-ms N` | Current p99 minus baseline p99 ≤ N |

Both increase limits require `--baseline`. Use 0 to reject any slowdown,
2 to allow up to 2 ms more lag, or −2 to require at least a 2 ms improvement.
Each run needs 100 completed probes on both sides for a p99 comparison.

Wakeframe compares each run's saved `lag_ms` values independently, before
formatting them for display. Equality passes. A fast run cannot cancel out a
slow one. The maximum uses all completed probes. The p99 uses the value at
one-based rank `ceil(0.99 × count)` in ascending order, without interpolation.
At 100 probes this is the second largest value. Use a maximum too if even a
single long stall matters.

The first command below uses a recording from the source checkout and intentionally exits
with code 1. Storm exceeds 100 ms while Four workers passes. The second
command caps both changes. The third also enforces an absolute maximum and
requires p99 to improve by at least 2 ms.

```sh
python -m wakeframe check examples/storm.json --max-lag-ms 100
python -m wakeframe check current.json --baseline previous.json --max-increase-ms 5 --p99-increase-ms 0
python -m wakeframe check current.json --baseline previous.json --max-lag-ms 50 --p99-increase-ms -2
```

With only absolute limits, a baseline shows **current minus previous** for
information. Positive means slower. Absolute limits apply to the current
run's completed probes. For example, a maximum of 25 ms against a baseline
of 18 ms passes an absolute limit of 50 ms and exceeds a 5 ms increase limit.
The combined check exits with code 1.
The recordings must have the same run count, names in order, probe interval,
tracing mode and sampling interval. Repeated names match by position.
When both runs include `loop_impl`, the loop classes must also match. If
either file lacks that field, the check warns and continues. Verify the
loop versions separately.
For older version 1 files without `probes_only`, a nonzero callback count
indicates tracing. Match workload, capacity, machine and Python build yourself.
Changes in these can dominate small differences.

| Exit | Status | Interpretation |
| --- | --- | --- |
| 0 | `pass` | Every run met all requested limits. |
| 1 | `exceeded` | At least one current run exceeded a limit. |
| 2 | `invalid` | Check the arguments, recording format or baseline compatibility. |
| 3 | `unreliable` | Either recording is empty, lost probes, ends with a probe already overdue by more than a limit, or has fewer than 100 probes in a run when p99 is requested. |

Invalid input takes priority. An unreliable run takes priority over an
exceeded limit. Unreliable pairs still list any observed absolute breaches
for retained probes. They omit changes and cannot pass a comparison.
Increase capacity for dropped probes. Record longer for a short run. Lost
callbacks, lost stack samples and sampler failures produce warnings because
they reduce diagnostic coverage while leaving the saved probe times intact.

With `--json`, stdout contains one object with `status`, `limits` and ordered
`runs`. Each run includes its own `status`, `probes` count, `max_lag_ms`,
`p99_ms`, `exceeded` metric names, `reasons`, `warnings` and `worst`.
Unavailable measurements are `null`. With a baseline, `baseline` contains
reference measurements including its own `worst`. The `delta` object includes
only reliable, available pairs under `max_lag_ms` and `p99_ms`. The `limits`
and `exceeded` fields use the option names with underscores. For example,
a maximum increase of 7 ms against a limit of 5 gives `delta.max_lag_ms`
of 7, `limits.max_increase_ms` of 5 and `"max_increase_ms"` in `exceeded`.
Invalid recordings or limits produce `status` and `error`. Command syntax
errors such as missing option arguments print usage to stderr.

For the first completed wait with peak lag in each run, inspect `worst.deadline_ms`, the
three busiest scheduling `sites` by combined overlap, and `unattributed_ms`
for uncovered time. The `hotspot` shows the most frequent full stack during
that wait, innermost frame first, with its hit count and total samples.
Without samples it is `null`. Overlap and stack frequency are clues to
investigate. Neither establishes causation.

For reliable pairs, `worst_change` compares the two peak waits. Its
`unattributed_ms` is the signed change in uncovered time. The `sites` list
ranks up to three positive occupancy increases, using all scheduling sites
before selecting the top three. Each item includes `site`, current
`occupied_ms`, `baseline_ms` (zero for a new site) and `increase_ms`.
If either run lost callbacks, Wakeframe warns and omits `worst_change`.
The two peaks can occur during different work, and a line number can move
between revisions. Check the source and sampled stacks before drawing
conclusions. These comparisons do not affect the exit code.

Only completed probes contribute to the maximum and p99. Missed ticks are
skipped. A blocking call just before shutdown can leave the last probe
unfinished. The check reports the delay already observed at shutdown as
`unfinished_lag_ms`. If that delay exceeds an absolute limit in either
recording, the pair is unreliable even if all completed probes passed.
For an increase limit, Wakeframe checks an overdue current probe against
the baseline metric plus the allowed change. It checks an overdue baseline
probe against the baseline's own completed metric. For example, a baseline
maximum of 18 ms and a 5 ms increase budget allow up to 23 ms of pending
delay in the current run and 18 ms in the baseline. This precaution does
not establish a p99 breach. Current recordings save `next_deadline_ms` for this check. Older files use the last
deadline and probe cadence to estimate it, allowing for skipped ticks and
rounding. If rounding leaves two possible deadlines, `unfinished_lag_ms`
shows the smaller delay. Either delay exceeding a limit makes the result
unreliable. Keep the loop running long enough after the workload to observe
the final resumption.

The check validates the first deadline, each subsequent tick and the pending
deadline against the recorded interval and skipped ticks. A gap inconsistent
with the previous resumption makes the file invalid. When the probe ring
has dropped earlier probes, the first retained deadline is unknown and the
run is already unreliable.

A hundred probes is the minimum for reporting p99. The tail may still vary.
Repeat representative workloads on a quiet machine before setting budgets.

## Compare repeated trials in CI

Use `series` to decide whether a typical paired change meets a budget.
Specify one metric exactly once. Syntax errors such as missing, repeated or
conflicting flags exit 2 with usage on stderr even with `--json`.
Positive changes mean slower, and a negative
budget requires improvement.

```sh
wakeframe series pairs.csv --max-increase-ms 2
wakeframe series pairs.csv --p99-increase-ms 0 --json > comparison.json
```

Record 6 to 1,000 independent trials. Within each trial run both versions
under matched conditions, randomizing which goes first. Hold the workload,
duration, warm-up and environment steady. Decide the number of trials in
advance and include all of them. Repeatedly testing until a pass or sharing
a baseline across trials undermines the confidence guarantee.

List one pair per row in a UTF-8 CSV. Both paths are relative to the CSV.

```csv
baseline,current
before/1.json,after/1.json
before/2.json,after/2.json
before/3.json,after/3.json
before/4.json,after/4.json
before/5.json,after/5.json
before/6.json,after/6.json
```

Every recording must contain the same set of unique, nonblank run names.
Order may vary. For each name, probe interval, tracing mode, sampling interval
and all known loop classes must match across the series. Missing legacy
loop metadata gives a warning. Reusing a file, link or byte-identical copy
is invalid. Distinct files alone cannot establish independence.

For each name, subtract the baseline metric from the current metric in each
pair. Each pair has equal weight. The estimate is the median of these
differences, averaging the two middle values for even counts. For independent,
identically distributed paired changes, the two-sided distribution-free
interval covers their population median with at least 95% confidence per
name. There is no adjustment for multiple names. For `n` pairs, take the
largest rank `k` with `P(Binomial(n, 0.5) < k) ≤ 0.025`. The endpoints are
the sorted differences at one-based ranks `k` and `n + 1 − k`. With six
pairs this spans the minimum through maximum (96.875% coverage). With nine
it spans the second smallest through second largest. Ties can make coverage
more conservative.

| Exit | Status | Decision |
| --- | --- | --- |
| 0 | `pass` | Every upper endpoint is at or below budget. |
| 1 | `fail` | At least one lower endpoint is above budget. |
| 2 | `invalid` | A budget, manifest or recording is invalid or incompatible. |
| 3 | `review` | No run failed and at least one interval crosses the budget or is unavailable. |

Invalid input takes priority. A run needs at least one completed probe on
each side, or 100 for p99. Dropped probes, insufficient probes or a pending
delay already greater than that recording's own measured metric make the
interval unavailable for the affected name. No pair is silently discarded.

With `--json`, read `status`, `metric`, `budget_ms`, `pair_count`, nominal
`coverage` as a fraction and `runs`. Each run includes `name`, `status`,
`median_ms`, `lower_ms`, `upper_ms` and `pairs` in CSV order. Each pair gives
`baseline_ms`, `current_ms`, `delta_ms`, `reasons` and `warnings`.
Unavailable values are `null`. Invalid inputs give `status` and `error`.

## Capture a specific operation

```python
import asyncio
from wakeframe import Wakeframe, write_report

async def main():
    with Wakeframe(interval_ms=5, capacity=20000, name="Batch") as capture:
        await asyncio.sleep(0.2)
    write_report(capture.report(), html_path="batch.html", json_path="batch.json")

asyncio.run(main())
```

Enter on the event loop thread and exit before reading the report. Each context is single-use. For a manually driven loop, wrap `loop.run_until_complete(...)` with `Wakeframe(loop=loop)`. Developer tools that also modify asyncio handles may conflict. Avoid overlapping captures, including a CLI run of a script containing its own capture.

## Inspect the running code

Use `python -m wakeframe run --sample-ms 5 --json sampled.json service.py`
or `Wakeframe(sample_ms=5)`. Sampling is off by default. The interval must be
at least 1 ms. It works with `--probes-only` on standard CPython loops too. Select a spike and read
**Sampled loop stacks** beneath scheduling sites. For example,
`gzip.py:629 ← service.py:12` points to the compression call on line 12,
even if a task was scheduled elsewhere. Whole run combines all completed waits.

One helper thread checks the deadline, then uses `sys._current_frames()` only
when a probe is due. The API briefly returns all threads. Wakeframe walks only
the captured loop thread, stopping at asyncio internals or 16 Python frames.
It uses the same file labels as scheduling sites. Version 1 runs with sampling add
`sample_ms`, `sampling_failed` and `dropped_samples` (evictions from a separate
capacity-sized ring). Each probe adds `samples` with `at_ms` and an innermost-first
`stack`. Samples outside completed waits are omitted. A sampling error stops
the sampler and leaves the timing report available.

Counts are statistical. Short work can be missed, native calls may appear
as a blocked Python caller, and GIL contention can delay or prevent snapshots.
A frequent stack suggests where to investigate, without measuring CPU time
or proving cause. Smaller intervals and more process threads increase overhead.
Sampling requires a GIL-enabled interpreter.

## What the numbers mean

JSON version 1 contains `version` and an array of `runs`. Each new run includes `name`, `loop_impl` (fully qualified loop class), `duration_ms`, `interval_ms`, `probes_only`, `callbacks` (observed executions including probes), `dropped_callbacks`, `dropped_probes` and `probes`. Times are milliseconds relative to the run's monotonic start.

| Probe field | Meaning |
| --- | --- |
| `deadline_ms` | Planned time passed to call_at |
| `fired_ms` | Entry to the timer callback |
| `resumed_ms` | Entry to the continuation it enqueued with call_soon, a proxy for task resumption |
| `timer_lag_ms` | Positive part of firing time minus deadline |
| `resume_lag_ms` | Time between firing and continuation |
| `lag_ms` | Positive part of resumption time minus deadline |
| `spans` | Observed callback intervals clipped to the deadline-to-resumption window |
| `unattributed_ms` | Lag minus covered intervals |

Each span includes `start_ms`, `end_ms`, `site` (file label and scheduling line) and `callback`. Add span lengths by site for total occupancy. asyncio may fire timers slightly early. Missed ticks are skipped to prevent probe backlogs. Captures shorter than one completed probe can be empty.

### Match sites across runs

Ordinary files at the source root appear as `service.py:12`. Files in other
directories include a tag, for example `78f50f0f22a3d595@worker.py:12`.
The tag distinguishes files with the same basename and line even when one
of them is absent from the baseline. The CLI uses the script directory as
the root, pytest uses its project root, and `Wakeframe()` uses the working
directory at entry. Set `Wakeframe(source_root=project_dir)` to choose a
consistent root when launching from different directories.

To identify a tagged file, take the first 16 hexadecimal digits of SHA-256
of its UTF-8 path relative to the root, using forward slashes. Names over
120 characters or containing `@` are tagged too. Paths on a different
Windows drive use the full path as hash input. Only labels appear in the
report. Tags can reveal a guessed path and are not an anonymity guarantee.
External dependencies can change tags between environments. Older recordings
used bare basenames throughout, so refresh baselines before comparing sites.

## Coverage and overhead

* Full tracing temporarily intercepts CPython's private Handle execution path and Handle construction, filtered by loop and thread. If another tool has already wrapped these methods, use `probes_only=True` or `--probes-only`. The CLI also temporarily wraps Runner.run. On exit, including errors and cancellation, Wakeframe removes its own hooks. If another tool replaced a hook, Wakeframe warns, leaves the replacement in place and disables its own wrapper. Discard attribution for that run. Only one capture per process is supported. Callback tracing excludes third-party loops, custom loop subclasses and eager task execution.
* Attribution uses the first visible scheduling frame outside asyncio. Tasks reuse the site of their first observed scheduling. For existing tasks, library wrappers and rescheduled tasks after metadata eviction, this can be a wakeup or framework line. Intervals measure elapsed time including blocking, preemption and error handlers. They show overlap and cannot establish causality.
* When a busy service schedules the same function from several places, Wakeframe checks the caller and line on every ordinary callback registration. It reuses formatted locations for up to `min(capacity, 1024)` file and line pairs per capture. This cache is shared with the sampler and holds no frames or callback objects. Eviction only costs another lookup and formatting pass.
* The capacity bounds each callback and probe ring and each metadata cache independently. Dropped counts track evicted records. Unknown origins, callbacks already running at entry, cross-thread submissions, expired metadata, probe dispatch, selector waits and unobserved runtime work can leave gaps. Reports omit callback arguments, source text and directory paths. Review report names, function names and file labels before sharing.
* Every observed callback incurs timing, metadata and lookup costs. Dense workloads can change significantly. Compare repeated profiled and unprofiled runs with an independent timer before relying on tail latency. The demo compares two profiled workloads and does not measure profiler overhead.

## Measure the observer effect

Use a short, repeatable workload first. Compare an uninstrumented run with timer probes alone and with full callback tracing. To skip Handle instrumentation, pass `--probes-only` before the script or use `Wakeframe(probes_only=True)`. This mode intentionally leaves the whole interval unattributed. The CLI still wraps Runner.run.

After installing from this checkout, run `python tools/overhead.py`. Each round rotates the order of the three modes. An independent two-millisecond sleep measures lateness while batches of empty callbacks run. The output gives a nearest-rank p99 per round and the median p99 per mode. Each round samples a different number of ticks. This deliberately stresses scheduling overhead. Rerun it on an idle machine and measure your own workload before interpreting small timing differences.
