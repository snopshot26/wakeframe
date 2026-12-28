# Let the request resume before all 32 jobs finish

**In this local service, the median paired reduction in scheduled client p95 was 39.62% with the profiler off.** All eight pairs improved. CPU time went up in all eight, by a median 28.12%. This change favors response time when the jobs are independent of the response.

[All 48 receipts summarized](runs.csv) · [Paired changes](effects.json) · [Scheduling code](../../workload.py) · [Blind diagnosis](../README.md)

## Follow a single request

After the [README replay](../../../../README.md#find-the-line-in-a-saved-http-request), use this command from the checkout root in a POSIX shell. The client and server recorded separate timestamps for request `r0015` in the same capture. Compute each duration on its own clock.

```sh
python - <<'PY'
import json
from pathlib import Path

case = Path("replay/diagnosis/full/dune/0001-a")
data = json.loads((case / "receipt.json").read_bytes())
client, = (r for r in data["receipts"] if r["id"] == "r0015")
handler, = (r for r in data["server"]["handlers"] if r["id"] == "r0015")
print("Client, ms", (client["finish_ns"] - client["scheduled_ns"]) / 1e6)
for mark in ("ready_ns", "ready_before_ns"):
    print("Ready to resume, ms", (handler["resume_ns"] - handler[mark]) / 1e6)
PY
```

Expect **70.450046 ms** at the client and **65.183674–65.203368 ms** from Future readiness to resumption. Two clock reads bracket `set_result`. The interval starts inside that bracket. It says nothing about when bytes arrived at a socket. Use the [clock bounds](../../README.md#separate-dependency-waits-from-local-work) before comparing the handler with the trace.

Try a 20 ms limit on the neighboring probe. This example deliberately returns **exit 1**.

```sh
python -m wakeframe check replay/diagnosis/full/dune/0001-a/trace.json --max-lag-ms 20
```

Look for `EXCEEDED`, `worst completed wait at 355 ms, uncovered 1.01 ms` and `scheduled at 'workload.py:125': 63.96 ms`. The probe timer fired 65.47 ms late and its continuation took another 0.61 ms. That continuation belongs to the probe. The handler's own wait comes from the two measurements above.

## Change the scheduling policy

At [the recorded line](https://github.com/snopshot26/wakeframe/blob/03e244d7b607846e2e97fae23d0d76dd4423fd8b/benchmarks/service/workload.py#L125), the handler submitted every job before waking its waiter. Here is the change inside `Work.release` from the [experiment patch](https://github.com/snopshot26/wakeframe/commit/0acc88b93cf606f101112988ed984fc242650159). Both versions are available in this checkout through `--compare-queue`. No patching is needed.

```diff
-        loop = asyncio.get_running_loop()
-        for job in job_ids(event["id"], self.config):
-            self.pending += 1
+        jobs = job_ids(event["id"], self.config)
+        if jobs:
+            self.waiting.extend(jobs)
+            self.pending += len(jobs)
             self.drained.clear()
-            loop.call_soon(self.run_job, job)
+            self.submit()
```

[`submit`](../../workload.py#L126-L134) subtracts the number still waiting in the private FIFO from the total pending. Under the bounded policy it fills only the two available slots. [Each job completion](../../workload.py#L115-L124) frees a slot and calls `submit` again if work remains.

To apply the complete change to a scratch copy, run this optional check at the root of a Git checkout with both revisions and the `patch` utility available. A silent `cmp` confirms that the result matches the measured implementation.

```sh
scratch=$(mktemp -d)
file=benchmarks/service/workload.py
git show "03e244d:$file" > "$scratch/workload.py"
git diff 03e244d 0acc88b -- "$file" > "$scratch/queue.patch"
patch "$scratch/workload.py" < "$scratch/queue.patch"
git show "0acc88b:$file" | cmp - "$scratch/workload.py"
```

Every fifth request has 32 background jobs. Each models 1.5 ms of synchronous work. The response body is computed by the same aiohttp handler in both arms.

* **A, all.** Submit all jobs with `call_soon` before fulfilling the Future. The waiting task gets a turn behind that burst.
* **B, bounded.** Keep the same FIFO order and at most two submitted jobs across all requests. On completion, submit another job. The waiting task can now resume between small batches.
* Both arms account for the entire pending list. The server drains warm-up jobs before starting the measurement and waits for all remaining work at the end. The client verifies each status and body. Replay checks completed job IDs, FIFO order, client/server clock brackets and the sequence of pairs.

The new policy limits work submitted to the event loop. Its private backlog is unbounded. A sustained overload still needs admission control. If correctness requires all jobs to finish before responding, this example is unsuitable. No timing results here describe a production deployment.

## Decision and cost

The [original design](../../README.md) fixed 20 warm-up requests, 120 measured at 40/s, eight connections, no retries, a deadline of 2 s from schedule and eight alternating AB/BA pairs. Each side starts a fresh server. The [pinned aiohttp 3.14.5 handler](../../README.md#check-the-handler) ran on CPython 3.12.16, Linux x86-64, i7-9750H, CPU affinity 1–3, alongside other applications. The workload is controlled, including the sleeps. There are 128 warm-up and 768 measured jobs per complete run.

| Series | Scheduled client p95 A → B, ms | Paired reduction, median [range] | Client throughput change | With drain | Server CPU change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Off, primary | 60.545 → 36.558 | 39.62% [29.92%, 45.57%] | +1.16% | +0.005% | +28.12% |
| Probes, first attempt | Incomplete | No decision | — | — | — |
| Probes, new full series | 59.891 → 36.208 | 39.42% [31.40%, 46.37%] | +1.04% | −0.110% | +8.21% |

Each p95 column shows a median across runs. Compute reductions **inside** each pair as `100 × (1 − B/A)`, then take the median. The minimum and maximum of eight effects give a conservative 99.2% interval for the population median if pairs are independent and continuous. On this shared machine the observed range is more informative than a coverage claim. Other changes use `100 × (B/A − 1)`. The primary requirement was a median reduction of at least 20%, positive lower bound, at most 5% median throughput loss, equal results and no lost work. All primary arms returned 120/120 and ran the same 896 jobs. The client dispatched on schedule within the period. Dispatched p95 went from 59.383 to 35.286 ms. Server CPU medians went from 157.05 to 199.80 ms. RSS medians stayed near 38 MiB.

The client rate accounts for the offered period and the last response. The extra throughput check divides 120 completions by the server interval through the final drain. Faster replies did not make the underlying work disappear. No p99 estimate is used.

### Why there are two probe blocks

The first diagnostic block includes a major stall on the shared host. In `0002-a` the generator fell 88.399 s behind and only 79/120 completed. There were 37 timeouts and four overflows, 640 completed jobs including warm-up and a 45.242 ms unfinished capture tail. That arm has no valid p95. Another pair, number 3, got **32.38% slower**. The entire block remains in [the original archive](probes-only.tar.xz) and returns incomplete. No cause is assigned to an application callback.

After host memory pressure subsided and a separate CAD run ended, we repeated the **entire** diagnostic block on the same code. [The new block](probes-confirm.tar.xz) has no response or observation loss. It is reported separately. Neither diagnostic series determines the primary result.

## Replay from a checkout

Use CPython 3.12, standard library only. Choose a fresh output directory.

```sh
export PYTHONPATH="$PWD"
python benchmarks/service/queue_effect.py --keep queue-data
python benchmarks/service/queue_effect.py --csv > measured.csv
diff -u benchmarks/service/results/queue/runs.csv measured.csv
python benchmarks/service/lab.py replay queue-data/off/off --pair 3
python benchmarks/service/lab.py replay queue-data/probes-confirm/probes-confirm --pair 4
```

The [off archive](off.tar.xz) contains client and server receipts with no Wakeframe import in the server. For the known failed series, `python benchmarks/service/lab.py replay queue-data/probes-only/probes-only` prints the incomplete report and exits 1. A changed receipt or inconsistent queue order exits 2. Use the included checksums and machine-readable results to distinguish archive integrity, client observations and diagnostic completeness. The clocks validate consistency on one host, not authenticity.

## Replay fixed records in CI

From the repository root run `python -m unittest discover -s benchmarks/service -p test_fixed.py -v`. The [workflow](../../../../.github/workflows/test.yml) replays the three archives without starting a server. A green test job means the CLI returned every expected status, including the original **review**. For your own budget, require exit 0 and stop on any other status.

After `--keep queue-data` above, each diagnostic directory has a separate `pairs.csv`. All eight rows use A as baseline and B as current, including trials that ran B first. The off block has no probes. Its **client** result comes from `off.verdict` in the JSON from `queue_effect.py`. Check this field explicitly. Successful replay also prints incomplete or missed results.

Try each command separately. These illustrative limits exercise the CLI on known observations. Set your own limits before collecting fresh data.

```sh
first=queue-data/probes-only/probes-only
repeat=queue-data/probes-confirm/probes-confirm
head -n 6 "$repeat/pairs.csv" > "$repeat/five.csv"

python -m wakeframe check "$repeat/0001-b/trace.json" --max-lag-ms 20  # 0 pass
python -m wakeframe check "$repeat/0001-a/trace.json" --max-lag-ms 20  # 1 exceeded
python -m wakeframe check "$repeat/0001-b/trace.json" --max-lag-ms -1  # 2 invalid
python -m wakeframe check "$first/0002-a/trace.json" --max-lag-ms 20   # 3 unreliable

python -m wakeframe series "$repeat/pairs.csv" --max-increase-ms 0    # 0 pass
python -m wakeframe series "$repeat/pairs.csv" --max-increase-ms -60  # 1 fail
python -m wakeframe series "$repeat/five.csv" --max-increase-ms 0     # 2 invalid
python -m wakeframe series "$first/pairs.csv" --max-increase-ms 0     # 3 review
```

* **Hard limit.** In the repeat's first pair the peak lag fell from 61.742 to 13.812 ms. In the first block the unfinished wait in `0002-a` already exceeded 20 ms. That check is unreliable even though completed probes also exceeded the cap.
* **Paired lag.** The first interval crosses zero with an upper endpoint of +8.317 ms. Its unfinished wait is shorter than the completed maximum, so the lag interval is still computable. The client failure still prevents any conclusion from that block. In the repeat, the median change in maximum lag was −46.965 ms [−50.132, −40.816]. Requiring a 60 ms reduction fails.
* **Client latency.** The unprofiled 39.62% reduction is a separate p95 result. A recording alone cannot verify that every response arrived or that the same work finished.

[Negative tests](../../test_fixed.py) change temporary copies only. A mismatched loop or broken JSON is invalid. Dropped probes, a pending wait beyond the measured peak or only 99 probes for a p99 comparison require review. Fewer than six pairs make the manifest invalid.

## Collect a new series separately

For the aiohttp experiment, install the [optional dependencies and example](../../README.md#check-the-handler) and replace `EXAMPLE` with its absolute path. Return to the checkout root in the same environment. For a standard library control, omit `--example EXAMPLE` from both commands. Keep the two experiments separate.

```sh
export PYTHONPATH="$PWD"
python benchmarks/service/lab.py collect baseline-run --scenario burst --mode off --compare-queue --pairs 8 --example EXAMPLE
python benchmarks/service/lab.py collect diagnostic-run --scenario burst --mode probes-only --compare-queue --pairs 8 --example EXAMPLE
```

The experiment adds version 2 queue plans. Existing version 1 mode comparisons remain readable. Each independent service build and the original collector have source digests in the archive. The replay checks were tightened after collection. No capture was rewritten.
