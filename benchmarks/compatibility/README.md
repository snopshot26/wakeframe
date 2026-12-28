# Capture compatibility

When a tool already wraps `asyncio.Handle`, or the service uses uvloop,
start with `Wakeframe(probes_only=True, interval_ms=1)`. Omit `sample_ms`.
The CLI equivalent is `wakeframe run --probes-only service.py`.
Timing alone leaves the whole delay unattributed.

## Local results on 2026-12-28

Wakeframe 0.8.0.dev0 at `477513e` plus the [lifecycle tests](../../tests/test_compatibility.py).
Linux x86-64, GIL enabled, standard selector loop and uvloop 0.24.0.
Each environment used pytest 9.2.0 and pytest-asyncio 1.5.0.
The [individual outcomes](results.csv) cover the focused suite. Full discovery
includes that suite. No tests were skipped.

| CPython | Focused | Full discovery | Live captures / tasks / callback payloads after collection |
|---|---:|---:|---:|
| 3.11.18 | 34/34 | 87/87 | 0 / 0 / 0 |
| 3.12.16 | 34/34 | 87/87 | 0 / 0 / 0 |
| 3.13.15 | 34/34 | 87/87 | 0 / 0 / 0 |
| 3.14.8 | 34/34 | 87/87 | 0 / 0 / 0 |

| Condition | Observed behavior |
|---|---|
| Existing wrapper on either Handle method | Full tracing refused before installation. Timing worked and left the wrapper intact. |
| Another tool replaces one or both hooks during capture | Wakeframe left replacements in place and removed its remaining hook. Discard attribution for this run. With runtime warnings promoted to errors, the original task cancellation or exception survived with a note. |
| Nested full or timing capture | All four combinations refused the inner capture. The outer capture continued. Debug on and off behaved alike. |
| CLI and a wrapped Runner.run | A preinstalled wrapper still handled the next call after a script error. A later replacement survived exit without collecting extra runs. |
| uvloop | Full tracing, sampling and submillisecond intervals were rejected. Timing at 1 ms produced probes, no callback spans, and a readable CLI recording. |
| pytest-asyncio | Two real pytest invocations each kept the intentional test failure and wrote two windows in a separate result directory. |

The retention check runs 64 sequential windows with debug off and 64 with
debug on. Each batch cycles through full and timing modes with sampling off
and on. Each exit cancels its pending probe, restores both Handle methods
and leaves no sampler running. After one more loop turn and garbage collection,
weak references to all three objects in every window must be dead. A separate
3.12.16 control that retained each capture in a list failed with 64 survivors
in each batch. This check cannot establish a bound on process memory.

## Repeat from the repository root

Use a fresh virtual environment for each interpreter. The optional packages
are [pinned for this Linux run](requirements.txt). With Python and pip in
that environment, run

```sh
python -VV
python -m pip install --only-binary=:all: -r benchmarks/compatibility/requirements.txt
python -m unittest -v tests.test_capture tests.test_cleanup tests.test_probes \
  tests.test_public tests.test_pytest_plugin tests.test_sampling \
  tests.test_sites tests.test_compatibility
python -m unittest discover -v
```

Check the skip count. A missing optional package leaves its integrations
unverified. These local runs do not cover Windows, macOS, free-threaded
builds or third-party wrappers beyond the delegating test cases.
