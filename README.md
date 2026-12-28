# Wakeframe

**An asyncio request took 70 ms. Which line kept the handler waiting?**

Wakeframe shows which callbacks ran while an event-loop probe was waiting and where they were scheduled. In this local HTTP experiment, a single line queued 32 jobs ahead of a ready handler. With profiling off, submitting two at a time cut client p95 by **39.62%** and raised server CPU time by **28.12%** (median paired changes).

[Try your script](#record-a-program) · [CI checks](USAGE.md#check-a-recording-in-ci) · [Python API](USAGE.md#capture-a-specific-operation) · [Open the Storm demo](https://snopshot26.github.io/wakeframe/)

## Find the line in a saved HTTP request

This is a controlled replay with a real [aiohttp handler](benchmarks/service/README.md), artificial traffic and deliberate blocking waits. The [lab recordings](benchmarks/service/results/README.md) contain no customer data.

From the **development checkout** root, use CPython 3.12 and a POSIX shell. No installation, server or network access is needed. The [benchmark files](benchmarks/service/) ship with the source. To use a wheel built from this checkout, copy `benchmarks/service/` into a fresh directory under the same relative path and run there.

Choose fresh output paths. The first command verifies and unpacks the recordings. The second builds a standalone report for the case called `dune`.

```sh
python benchmarks/service/results/verify.py --keep replay > observed.csv
python -c "import json, pathlib, wakeframe
trace = pathlib.Path('replay/diagnosis/full/dune/0001-a/trace.json')
wakeframe.write_report(json.loads(trace.read_bytes()), html_path='dune.html')"
```

1. Open `dune.html` locally and choose **Peak**. The probe due at **355 ms** waited **66.07 ms**. Its timer fired 65.47 ms late and the continuation waited another 0.61 ms.
2. Under **Scheduling sites**, choose **Selected probe**. The top row is [`workload.py:125` in the recorded revision](https://github.com/snopshot26/wakeframe/blob/03e244d7b607846e2e97fae23d0d76dd4423fd8b/benchmarks/service/workload.py#L125). Expand **Callback fragments in execution order**. You should find 32 `run_job` fragments from that line occupying **63.96 ms** in total. Stripes mark **1.01 ms** of unattributed time.
3. [Check request `r0015` independently](benchmarks/service/results/queue/README.md#follow-a-single-request). The client measured **70.45 ms** from the scheduled send. The handler waited **65.18–65.20 ms** after its Future became ready. Three requests were in flight during the peak. The probe alone cannot tie a callback to a request.

In separate runs, **asyncio debug** logged zero slow callbacks at 100 ms and four at 10 ms across 24 bursts. The 10 ms threshold caught all 24 single long callbacks in a [control case](benchmarks/service/results/README.md#what-a-reviewer-could-tell-before-seeing-the-handler). A per-callback threshold can miss the time spent behind many short jobs.

## Did the client benefit?

The original loop called `call_soon` for every job before waking the handler. The [patch](benchmarks/service/results/queue/README.md#change-the-scheduling-policy) keeps the backlog in a FIFO and submits at most two jobs across all requests. [The scheduling call is now on line 132](benchmarks/service/workload.py#L132). Only use this approach if the response can safely precede job completion. The private queue can still grow without bound.

Replay the client receipts and check the repeated probe measurements separately.

```sh
python benchmarks/service/queue_effect.py --keep queue-data
python -m wakeframe series queue-data/probes-confirm/probes-confirm/pairs.csv --max-increase-ms 0
```

| Eight alternating pairs per series | Client p95, all → two at a time | Median paired reduction | JSON verdict |
| --- | ---: | ---: | --- |
| Profiler off, primary result | 60.545 → 36.558 ms | 39.62% (29.92–45.57%) | `off` → `met` |
| Probes only, first attempt | One run returned 79/120 | No decision | `probes-only` → `incomplete` |
| Probes only, full repeat | 59.891 → 36.208 ms | 39.42% (31.40–46.37%) | `probes-confirm` → `met` |

The client scheduled 120 requests at 40/s after warm-up and timed each reply from its scheduled send. Every unprofiled run returned all 120 correct replies and finished 896 jobs including warm-up. Median paired throughput rose 1.16%. The table shows medians of run p95s and the range of within-pair reductions on one shared host.

Expect `PASS` and a median change of **−46.965495 ms** from `series`. This compares peak probe lag on the repeat. The first attempt returns `REVIEW` (exit 3). [Try the hard limit and both series](benchmarks/service/results/queue/README.md#replay-fixed-records-in-ci) or [collect fresh pairs](benchmarks/service/results/queue/README.md#collect-a-new-series-separately).

[Download the diagnostic recordings](https://raw.githubusercontent.com/snopshot26/wakeframe/3512951f4b8119e497ab3740a097469edfc352a9/benchmarks/service/results/diagnosis.tar.xz) · [Unprofiled receipts](https://raw.githubusercontent.com/snopshot26/wakeframe/0acc88b93cf606f101112988ed984fc242650159/benchmarks/service/results/queue/off.tar.xz) · [All 48 runs](benchmarks/service/results/queue/runs.csv) · [Methods](benchmarks/service/results/queue/README.md) · [Checksums](benchmarks/service/results/queue/checksums.json)

## Record a program

Use standard CPython 3.11–3.14. Run from the checkout, or install it in an active virtual environment with `python -m pip install .` for the `wakeframe` command. Replace `your_script.py` with a trusted script that calls `asyncio.run()` or `asyncio.Runner.run()`. For a long-running service, [capture a specific operation](USAGE.md#capture-a-specific-operation).

```sh
python -m wakeframe run --probes-only --html timing.html --json timing.json your_script.py
python -m wakeframe run --html run.html --json run.json your_script.py
```

Start with timing alone under reproducible load. If client delays coincide with late probes, repeat with the second command on a standard CPython loop. Open `run.html` and follow **Peak** to the scheduling line. Add [`--sample-ms 5`](USAGE.md#inspect-the-running-code) before the script to look for a blocking call. Sampling can miss short calls. Review names and stacks before sharing.

If probes stay quiet, check dependency and application timestamps by request ID. A slow client can be waiting on a peer. Leave gaps unexplained when clocks or IDs are ambiguous. Test changes with profiling off, checking response contents, errors and completed work under the same offered load.

## Pick a capture mode

| What you need | How to run it | What you get |
| --- | --- | --- |
| Measure a service on asyncio or uvloop | `wakeframe run --probes-only service.py` | Timer and continuation latency using public loop methods |
| Inspect callbacks on standard CPython | `wakeframe run service.py` | Scheduling sites and callback spans inside waits |
| Reproduce a delay in a test | [pytest fixture](USAGE.md#record-a-pytest-window) | An HTML report and JSON for each participating test, even on failure |

Start with timing only. Full tracing hooks CPython internals and can change queue latency. The viewer and CI checker flag mismatched loop implementations. On uvloop, treat submillisecond delays as unresolved. [Timing guide](USAGE.md#measure-lag-without-tracing-callbacks)

**Comparing two checkouts?** Two packages can both schedule work at `worker.py:12`. Wakeframe prefixes nested file names with a short tag derived from the relative path. Moving the project as a whole keeps that tag stable. [Choose a source root](USAGE.md#match-sites-across-runs) and refresh old baselines before comparing scheduling sites.

## Did moving SQLite off the loop help consistently?

From a checkout with Wakeframe installed, run the same SQLite aggregation in a fresh process for each measurement. The example verifies the totals and alternates which version goes first.

```sh
python examples/compare_rollup.py measurements --pairs 8
wakeframe series measurements/pairs.csv --max-increase-ms 0
```

Each pair contributes one change in peak lag, **thread minus inline**. The command reports a distribution-free interval for the median change. An interval crossing the budget returns **review** (exit 3). Use independent repetitions under comparable load. Keep [individual hard limits](USAGE.md#check-a-recording-in-ci) for spikes that must never pass.

## Find the line in a minute

[![Two runs of the same work. One long queue delays a probe by 328 ms, four workers by 38 ms.](assets/queue.gif)](https://snopshot26.github.io/wakeframe/)

Run `python -m wakeframe demo --html demo.html --json demo.json` to make your own recording, or try the saved example.

1. Open **Storm** in the [offline report viewer](https://snopshot26.github.io/wakeframe/). Select the tallest spike.
2. In **Scheduling sites**, find `tiny_job` and follow its origin to [demo.py](wakeframe/demo.py#L14). That line schedules a hundred tasks at once.
3. Switch to **Four workers**. The same number of jobs share four workers that yield between jobs. See how the largest delay and the list of neighbours change.

The demo makes two bursts of 100 jobs, each with a blocking 3 ms sleep. In [this recording](examples/storm.json), peak probe delay fell from **328.06 ms to 37.86 ms**. Both runs are instrumented. The example illustrates queue depth, and your timings will vary.

## Inspect the same freeze in Perfetto

Export the [recording](examples/storm.json) from the repository root. Open the result in [Perfetto](https://ui.perfetto.dev/) and zoom in on the longest **Delayed wait** in Storm. Compare the timer firing with the callback spans below the wait.

```sh
python -m wakeframe export examples/storm.json --trace storm.trace.json
```

Run [this SQL query](examples/summary.sql) in Perfetto to reproduce the table. Each recording starts at its own zero. The totals sum delayed probe time and say nothing about CPU usage.

| Recording | Delayed waits | Peak | Total delayed time |
| --- | ---: | ---: | ---: |
| Storm | 62 | 328.06 ms | 722.35 ms |
| Four workers | 78 | 37.86 ms | 619.09 ms |

The export runs offline. Review file names, callback names and sampled stacks before sharing a trace. [Tracks and coverage](USAGE.md#open-a-recording-in-perfetto)

## Stop a slowdown before it ships

For the [v0.7.0 release](https://github.com/snopshot26/wakeframe/releases/tag/v0.7.0), download its wheel and install it with `python -m pip install ./wakeframe-0.7.0-py3-none-any.whl`. Record the same workload on the reference revision and on the candidate. Use the same script name, loop, interpreter and capture settings.

```sh
# Reference revision
wakeframe run --json reference.json --html reference.html workload.py
# Candidate revision
wakeframe run --json candidate.json --html candidate.html workload.py
wakeframe check candidate.json --baseline reference.json --max-increase-ms 10 --p99-increase-ms 2
```

This allows a 10 ms increase in the worst wait and 2 ms in p99. Each run needs at least 100 completed probes for the p99 check. The CLI lists sites that occupied more time during the worst wait. Changed source lines can move a site between groups.

To explore the difference visually, import both files together, pick the earlier row and click **Use selected run as reference**. Select the other row to see changes in either direction. The viewer labels files locally. Use the CLI for the validated CI verdict.

## When p99 misses the freeze

A single slow operation can fall outside the 99th percentile. In [this SQLite workload](examples/rollup.py), the event loop runs a sales report over one million generated rows. Both runs check the same total of 4,999,500,000 cents across 127 stores. The second moves the database work to a thread.

| One local run | Completed probes | p99 | Longest wait | 100 ms peak budget |
| --- | ---: | ---: | ---: | --- |
| Inline query | 121 | 2.17 ms | **333.42 ms** | Exceeded |
| Worker thread | 149 | 2.08 ms | **2.15 ms** | Passed |

On the longest inline wait, the recorder traced scheduling to [line 52](examples/rollup.py#L52). The most frequent sampled stack contained [the SQL call](examples/rollup.py#L25) in 40 of 65 snapshots. Timing depends on the machine. The measurements describe event-loop responsiveness. To measure query speed, time the database call separately.

Run from this checkout. The first check deliberately tests the slower version against the same budget. The second also prints changes relative to that recording.

```sh
python -m wakeframe run --sample-ms 5 --json inline.json --html inline.html examples/rollup.py inline
python -m wakeframe run --sample-ms 5 --json thread.json --html thread.html examples/rollup.py thread
python -m wakeframe check inline.json --max-lag-ms 100 --p99-ms 50
python -m wakeframe check thread.json --max-lag-ms 100 --p99-ms 50 --baseline inline.json
```

[Use the checker in CI](USAGE.md#check-a-recording-in-ci). Each run must pass independently. If a pending probe already exceeds a limit when recording ends, the check flags incomplete evidence. It never assigns a made-up finish time.

## Can an import job keep the service responsive?

[**Explore a replay of 2,964,624 NYC taxi pickups**](https://snopshot26.github.io/wakeframe/pickup.html) · [All 64 runs and reproduction steps](benchmarks/)

The same 46,323 callbacks produced the same pickup counts. Enqueuing them all at once gave a median peak delay of **589.38 ms**. Yielding every 64 callbacks brought it to **3.83 ms** in this replay. The producer controls that difference. Full tracing has a separate cost, measured against both probes and an uninstrumented loop.

The viewer now rescales the visible time window and preserves spikes when multiple probes share a pixel. Use the arrow controls to inspect individual probes on small screens. Run from this checkout for the updated viewer and capture code.

## Why two clocks matter

A probe has a scheduled deadline, an instant when its timer fires, and an instant when the continuation queued by that timer runs. A timer can be on time while its continuation sits behind a burst of work. Wakeframe measures both intervals, clips callback spans to each wait and leaves uncovered time visible.

The probe is a proxy for a waiting task. A scheduling site shows where work entered the queue. A long overlap can include blocking I/O, OS scheduling and other effects. For implementation details see [capture.py](wakeframe/capture.py) and [the reporting contract](USAGE.md).

## Measure the cost of measuring

Full tracing changes scheduling. Compare a normal run with `--probes-only` and full tracing before interpreting small differences. The lighter mode skips the callback hooks and leaves time unattributed.

In one [six-round stress test](examples/observer.csv) with bursts of empty callbacks, the median across rounds of the independent timer’s p99 lateness was 1.21 ms uninstrumented, 1.23 ms with probes and 6.12 ms with full tracing. This workload makes recorder overhead especially visible. [Run the experiment](USAGE.md#measure-the-observer-effect) on your own machine.

Only one capture can be active per process. The recorder temporarily wraps private CPython asyncio internals. Full callback tracing excludes third-party event loops and eager task execution. See [limits and eviction behaviour](USAGE.md#coverage-and-overhead).

## Find a blocking call inside a task

Try [this compression workload](examples/pack.py) with any local CSV that fits comfortably in memory. Each run reads the file, compresses it and verifies the round trip without writing the contents to disk. Use a large enough file to keep compression busy for several sample periods.

```sh
python -m wakeframe run --sample-ms 5 --html inline.html --json inline.json examples/pack.py measurements.csv inline
python -m wakeframe run --sample-ms 5 --html thread.html --json thread.json examples/pack.py measurements.csv thread
```

Open either HTML report and import both JSON files together. In the inline run, inspect the longest delay. The scheduling site points to the [entry point](examples/pack.py#L21). Stack samples can also include the [compression call](examples/pack.py#L12). In the second run that call moves to a worker thread. The sampler only follows the event-loop thread, so the absence of that line does not measure how much CPU the worker used.

## Verify a release

[Distribution checks](https://github.com/snopshot26/wakeframe/actions/workflows/distribution.yml) rebuild the archives and compare every attached file byte for byte on release publication. The package test installs the wheel and runs the demo and trace export on Linux, Windows and macOS. It checks the resulting data without imposing machine-specific timing thresholds.

Starting with v0.6.0, check out the matching tag on Linux with Python 3.12. Download all release assets into `downloaded/`, excluding GitHub's automatic source archives. From a clean checkout and fresh environment run

```sh
python -m pip install setuptools==84.2.1 wheel==0.48.0 packaging==26.4
python tools/distribution.py rebuilt --verify downloaded
```
