# Wakeframe

**Your asyncio service froze for 300 ms. Every callback took about 3 ms. Which line filled the queue?**

Wakeframe records the tasks and callbacks that ran while an event-loop probe was waiting. Open a spike to see how much time each scheduling site occupied, including work from tasks the waiting coroutine never called.

[**Inspect a recorded slowdown**](https://snopshot26.github.io/wakeframe/) · [Capture your script](USAGE.md#try-it-locally) · [CI checks](USAGE.md#check-a-recording-in-ci) · [Python API](USAGE.md#capture-a-specific-operation)

[![Two runs of the same work. One long queue delays a probe by 328 ms, four workers by 38 ms.](assets/queue.gif)](https://snopshot26.github.io/wakeframe/)

## Can an import job keep the service responsive?

[**Explore a replay of 2,964,624 NYC taxi pickups**](https://snopshot26.github.io/wakeframe/pickup.html) · [All 64 runs and reproduction steps](benchmarks/)

The same 46,323 callbacks produced the same pickup counts. Enqueuing them all at once gave a median peak delay of **589.38 ms**. Yielding every 64 callbacks brought it to **3.83 ms** in this replay. The producer controls that difference. Full tracing has a separate cost, measured against both probes and an uninstrumented loop.

The viewer now rescales the visible time window and preserves spikes when multiple probes share a pixel. Use the arrow controls to inspect individual probes on small screens. Run from this checkout for the updated viewer and capture code.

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

[Download the wheel](https://github.com/snopshot26/wakeframe/releases/latest) for CPython 3.11–3.14. Install it with `python -m pip install ./wakeframe-0.7.0-py3-none-any.whl`. Record the same workload on the reference revision and on the candidate. Use the same script name, loop, interpreter and capture settings.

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

## Record a program

Use standard CPython 3.11–3.14. From this checkout, run the following with no runtime dependencies.

```sh
python -m wakeframe demo --html demo.html --json demo.json
python -m wakeframe run --html run.html --json run.json your_script.py
```

Open `run.html` directly, or import multiple JSON files in the viewer to compare captures locally. Use `python -m pip install .` to install the `wakeframe` command. The target runs normally in your process. Only run trusted code. Reports include file basenames and callback names.

If the scheduling site only shows where a task started, add [`--sample-ms 5`](USAGE.md#inspect-the-running-code) before the script to inspect the loop thread’s Python stack during delays. Sampling is optional and can miss short calls.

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
