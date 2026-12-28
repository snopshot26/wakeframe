# The client waited. Was the event loop busy?

[Client and server measurements](pairs.csv) · [Blind review](diagnosis.csv) · [Hook profile](profile.csv) · [Experiment design](../README.md)

A request that spent 50 ms waiting on a peer and one blocked behind 32 small jobs had similar client times. Their remedies differ. In the first trace another response overtook the slow request while probes kept firing. In the second, 32 fragments from one scheduling line filled most of a single late probe.

These are **controlled loopback experiments** with a real [aiohttp handler](../README.md), deliberate waits and artificial traffic. They do not estimate the performance of a deployed service. The code at [03e244d](https://github.com/snopshot26/wakeframe/tree/03e244d) generated these files. Line numbers refer to that revision.

## Check the results offline

From the repository root with CPython 3.12, standard library only, choose a new folder.

```sh
export PYTHONPATH="$PWD"
python benchmarks/service/results/verify.py --keep replay > observed.csv
diff -u benchmarks/service/results/pairs.csv observed.csv
python benchmarks/service/lab.py replay replay/capture-full/full --pair 3
python benchmarks/service/lab.py replay replay/diagnosis/full/dune
python -m wakeframe export replay/diagnosis/full/dune/0001-a/trace.json --trace dune.trace.json
```

For the interactive view, open [the local viewer](../../../docs/index.html) and select the original `trace.json` from the previous command.

[verify.py](verify.py) checks the five [archive digests](checksums.json), unpacks the JSON and replays 79 distinct service runs. Omit `--keep replay` to use temporary storage. Each run directory has a receipt with IDs, clock brackets, checksums and the machine configuration. Trace files exist only for captured runs. No request bodies, hostnames or absolute file paths are needed. The 64 rows in `pairs.csv` cover three capture blocks and a separate optimization trial. The other 15 runs are five diagnostic scenarios under three modes.

## What a reviewer could tell before seeing the handler

The reviewer received five shuffled captures and a table of planned, client and handler timestamps with error bounds. No handler code, scenario labels, peer timings, Future timing marks or debug output. The last two columns below use the independent marks revealed **after** the classifications. They are medians for 24 selected requests per scenario, in milliseconds. Readiness is bracketed by two clock reads around `set_result`. The wait bounds span that uncertainty.

| Case | Blind reading | Largest probe lag | Job fragments in it | Unattributed | Entry to just before readiness | Ready to resume |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| atlas | Nonblocking wait, resource unknown | 6.06 | 0 | 100% | 50.09 | 0.013–0.024 |
| cedar | Wait followed by a burst | 56.88 | 32 | 1.28% | 50.16 | 54.106–54.119 |
| marble | One long callback | 48.18 | 1 | 0.57% | 0.06 | 48.136–48.146 |
| raven | Quiet control | 3.60 | 0 | 100% | 0.05 | 0.012–0.029 |
| dune | A burst plus other uncertain intervals | 66.07 | 32 | 1.53% | 0.47 | 55.999–56.020 |

For **dune** select 355 ms. The timer fired at 420.466 ms and the probe resumed at 421.073 ms. Of 37 observed fragments, 32 were `run_job` from [workload.py line 125](https://github.com/snopshot26/wakeframe/blob/03e244d/benchmarks/service/workload.py#L125). The union covered 65.063 ms. Only the handler for `r0015` overlapped the peak, while three clients were waiting. Fragments do not identify the owner of a callback, instantaneous queue depth or the CPU used. Another long handler and several uncovered intervals remain unexplained.

For **atlas** the largest probe lag ended before the slowest client's start. Request `r0116` completed while `r0115` was pending. The lead of `r0117` was too small to call. After applying clock uncertainty, 29 of 33 reversed pairs in atlas and 28 of 32 in cedar remained distinct. The actual peer is known from the setup. A trace alone cannot distinguish a network wait from an asynchronous timer. This was one blind review on five examples.

Separately, asyncio debug at 100 ms logged zero slow callbacks in all five runs. At 10 ms the counts were 1, 1, 24, 0 and 4 in table order. That threshold exposed the single long callback every time. The warnings alone did not account for the 24 queue bursts. Debug runs used separate processes.

## What observation cost

Eight alternating off/on pairs **per row**, each side a new server, warm-up of 20, then 120 scheduled requests at 40/s, with 32 synchronous 1.5 ms jobs every fifth request. CPython 3.12.16, aiohttp 3.14.5, Linux x86-64, i7-9750H, CPU affinity 1–3, other applications running. The table shows per-side medians, then medians of within-pair percentage changes. CPU covers the measured server interval including capture setup and drain, excluding the later report and encoding. RSS is process high-water memory at capture exit. Analysis and serialization below are wall time. All times in ms.

| Mode | CPU off → on | CPU change | RSS MiB off → on | Scheduled p95 off → on | p95 change | Analyze / encode |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Probes only | 132.23 → 164.35 | +22.49% | 37.72 → 37.96 | 56.16 → 60.95 | +3.86% | 5.27 / 2.89 |
| Full | 91.50 → 162.49 | +73.29% | 37.90 → 38.46 | 53.15 → 53.70 | +1.02% | 6.30 / 5.31 |
| Sampling | 81.42 → 167.86 | +107.19% | 37.92 → 38.75 | 52.80 → 53.51 | +1.36% | 8.13 / 4.79 |

All 48 runs returned the expected responses and completed 896 jobs including warm-up. No dropped observations or incomplete captures. Blank entries in the CSV indicate unavailable measurements. The unprofiled baseline drifted. In the probes-only block generator delay reached 24.983 ms and paired p95 changes ranged from −2.27% to +36.55%. Compare **within** a block. No ranking of modes by client time follows from these numbers.

### An optimization we did not ship

[profile_hooks.py](profile_hooks.py) inserted thread CPU clocks inside the functions of a disposable copy. The two diagnostic runs are separate from the paired measurements. Registration took 68.17 ms in full mode, including 36.21 ms in origin lookup and 16.79 ms in caller traversal over 1,970 calls. Sampling stack snapshots took 6.10 ms over 277 calls in the sampling run. The nested totals include instrumentation cost and cannot be added. The existing encoder clock uses process CPU.

[The experiment](site.patch) skipped a second lookup for adjacent asyncio frames sharing a namespace. Require 5% median server CPU reduction with an improvement in every pair, no client p95 regression over 5% by median, intact attribution and complete evidence. Eight full-mode pairs improved CPU in four, with a 1.09% median reduction and changes ranging from −11.90% to +4.35%. Median scheduled p95 fell 0.49%. Control `04-2-A` has a 0.001684 ms unfinished tail. Its client result is valid but its diagnostic replay exits 1. Every repeat is included. The original traversal stays in use.

To repeat on the original revision, use the [pinned example and dependencies](../README.md) and empty output paths. Replace `EXAMPLE` with the local upstream file. From the checkout root with its virtual environment active, use

```sh
export PYTHONPATH="$PWD"
python benchmarks/service/lab.py collect full-block --example EXAMPLE --scenario burst --mode off --compare-mode full --pairs 8
python benchmarks/service/results/profile_hooks.py EXAMPLE hook-runs > hooks.csv
```

Repeat the first command in different output folders with `probes-only` and `sampling`. To repeat the discarded experiment, apply `site.patch` only to a disposable copy of the original tree. From a checkout containing these results, run `python benchmarks/service/results/site-run.py NEW_FOLDER ORIGINAL_TREE PATCHED_TREE EXAMPLE`. The results scripts can be copied into the same location in the original tree.
