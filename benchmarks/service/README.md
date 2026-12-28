# What held up this HTTP response?

[Queue experiment and 48 archived runs](results/queue/README.md) · [Blind diagnosis and capture cost](results/README.md)

The test endpoint is [`hello` from aiohttp 3.14.5](https://github.com/aio-libs/aiohttp/blob/f17c631bddcfd4ec712342db28f1d3381a3fec71/examples/web_srv.py). The client sends a local ID in the URL and checks the status and every response byte. The traffic, background work and upstream waits are controlled experiments. They do not model the performance of an aiohttp deployment.

## Check the handler

Use a clean CPython 3.12 environment from this directory. The first command uses only the standard library. To exercise the real handler, install the optional packages in that environment and download the [upstream example](https://github.com/aio-libs/aiohttp/blob/f17c631bddcfd4ec712342db28f1d3381a3fec71/examples/web_srv.py) to a fresh path outside the repository. Keep its [upstream terms](https://github.com/aio-libs/aiohttp/blob/f17c631bddcfd4ec712342db28f1d3381a3fec71/LICENSE.txt) with the source.

```sh
python fixture.py
python -m pip install -r requirements.txt
d=$(mktemp -d)
curl -fLsS https://raw.githubusercontent.com/aio-libs/aiohttp/f17c631bddcfd4ec712342db28f1d3381a3fec71/examples/web_srv.py -o "$d/web_srv.py"
python fixture.py --example "$d/web_srv.py"
python fixture.py --example "$d/web_srv.py" --debug
```

Expect `HTTP 200 Hello, r0001` on all three checks. Remove only the downloaded example and its temporary directory when done. The fixture verifies SHA-256 `28c6ca3b07cc2aa0fc7e722b1ba69cee5f2b4fde12ec2daadf2a648c0dd4abe6` before running the file. It intercepts only the example's automatic startup to bind an ephemeral port on 127.0.0.1. A changed file must fail. A debug warning during import or startup falls outside the experiment.

## Measurement plan

The primary endpoint is the nearest-rank 95th percentile of client finish time minus **scheduled** send time. Also report actual dispatch delay, latency from dispatch, completed requests per second, timeouts, wrong responses and generator backlog. A fast response to the wrong request fails the run. A missing request stays in the denominator. A late generator can mask a service delay. Report the generator distribution even on a failed run.

| Design choice | Fixed before measuring |
| --- | --- |
| Traffic | 20 warm-up requests, drain, then 120 requests at 40/s, every 25 ms. A separate client process, at most eight live connections, bounded queue, 2 s deadline from schedule. No retries. |
| Work | Each fifth request triggers the same side work. The burst is 32 local jobs with a 1.5 ms synchronous wait each. Verify every completed job ID and drain before ending the run. Keep the handler and payload unchanged across variants. |
| Diagnostic controls | Idle, a delayed dependency with an otherwise idle loop, one blocking callback, many short callbacks and a mixture. Measure controlled Future readiness and resumption independently of the profiler. No inference about when a network packet arrived. |
| Comparator | Ordinary client timings, plus asyncio debug with its default 100 ms threshold and a separate 10 ms diagnostic. Startup is outside the measured interval. Record machinery overhead separately. |
| Sampling | Record probes every 5 ms. Test off, probes only, callback tracing and tracing with stack samples at 5 ms in separate processes. Never pool modes. |
| Attribution | Join by request ID and monotonic clock brackets with uncertainty. Keep ambiguous overlaps unattributed. Scramble capture names for the blind review. |
| Confirmation | Eight fresh pairs per mode for off and probes only, AB then BA, alternating, with all measured pairs retained. The first version uses the original scheduling policy. The second changes only the diagnosed source. Include service CPU, high-water memory, dropped records and full client receipts. |
| Decision | For each pair use 100 × (1 − candidate p95 / original p95). Require a median reduction of at least 20% without profiling, positive lower bound on the paired interval, median throughput loss at most 5%, no new errors and identical completed work. Use the min and max of the eight paired effects as a conservative distribution-free interval for the median under independent, continuous pairs. With eight pairs this covers 99.2% under those assumptions. Report p95 only for complete runs and omit p99. |

Report a missed target even if a probe improved. Never silently replace slow or failed runs. On a shared host, pairing limits drift but cannot establish independence. The endpoint alone cannot identify the source of a delay. The diagnostic run must justify the change tested in the unprofiled pairs.

## Collect client receipts

From this directory, run either command in a fresh output directory. The second uses the optional example from the handler check. These checks exercise the idle service. They start one child process on an ephemeral loopback port with profiling disabled.

```sh
out=$(mktemp -d)
python client.py > "$out/control.json"
python client.py --example "$d/web_srv.py" > "$out/example.json"
python -Werror -m unittest discover -s . -v
```

Expect exit 0, `summary.complete` true, 120 measured completions and identical measured `results_sha256`. The digest covers lines of `ID SHA256-of-body` followed by a newline, in schedule order. Warm-up IDs start with `w`, measured IDs with `r`. A failed exchange after startup leaves a receipt. Exit 1 or a missing summary means stop before comparing latency.

Each new HTTP/1.1 connection occupies one of eight slots. Another eight requests can wait for a slot. Queue overflow, expiry before dispatch, refused connections and incorrect replies all count against the offered total. Timestamps use monotonic nanoseconds. For each receipt, subtract `scheduled_ns` from `release_ns` for generator lag. A release at least one period late increments `late_releases`. Subtract `start_ns` from `finish_ns` for latency including connection setup. Throughput divides successful replies by the longer of the offered window (three seconds) and the time from the first scheduled request through the last finish.

Match handler entries only by ID within the same `capture_id`. Two pipe exchanges bracket the measured phase. Each server mark lies between the corresponding client send and receive, up to a clock offset. Half the round trip bounds the midpoint uncertainty. Assuming a constant offset, intersect both ranges of `[server − receive, server − send]` to obtain `server_minus_client_ns`. Inconsistent bounds or missing or duplicate IDs invalidate the run. These marks cannot establish when bytes arrived at a socket. A profiler's elapsed times require their own origin on the server clock.

## Separate dependency waits from local work

Use the same handler and request schedule in every case. The controlled work sits just before the greeting. Only IDs divisible by five receive extra work, in both warm-up and measurement. For the three recording modes, install Wakeframe in the environment or point Python at this checkout. From this directory, keep the optional example from above to exercise aiohttp. Omit `--example` to run the standard library control instead.

```sh
export PYTHONPATH="$(cd ../.. && pwd)"
out=$(mktemp -d)
python client.py --scenario upstream --mode off > "$out/dependency.json"
python lab.py collect "$out/incident" --example "$d/web_srv.py" --scenario burst --mode full
python lab.py replay "$out/incident"
python - "$out/incident" <<'PYTHON'
import json, sys
from pathlib import Path
from wakeframe import write_report

folder = Path(sys.argv[1]) / "0001-a"
write_report(json.loads((folder / "trace.json").read_bytes()), html_path=folder / "report.html")
PYTHON
```

Check `archive_complete` before interpreting an incident. Open `0001-a/report.html` locally. Find one delayed request, for example `r0005`, in `0001-a/receipt.json`. Join its `receipts` row and `server.handlers` entry by ID. Compare the scheduled response latency with the two stages below. Other requests may overlap or finish out of order.

| Scenario | Added work per selected request | Expected evidence |
| --- | --- | --- |
| `idle` | None | Both stages short under light load. Use this to see normal local variation. |
| `upstream` | Wait for a loopback peer in a third process to delay its acknowledgement by 48 ms | Time before readiness, with a measured peer wait. The service loop can still respond to probes. A slow reply alone cannot identify a local scheduling site. |
| `long` | One blocking callback of 48 ms | Time after readiness, with a single long neighboring callback. |
| `burst` | 32 callbacks queued with `call_soon`, each blocking for 1.5 ms | Time after readiness, with many short neighbors at a common scheduling site. |
| `mixed` | Peer wait followed by the burst | Both stages can be slow. The local profile can explain only part of the delay. |

* **Before readiness.** Start at `enter_ns`. Each handler awaits a controlled Future. A selected upstream call also records `peer_wait_ns` from the peer's own clock and `ack_ns` when the application reads its reply. This interval includes local processing. Neither timestamp establishes socket readiness.
* **After readiness.** The server calls `set_result` between `ready_before_ns` and `ready_ns`. Local jobs are queued just before that call. The continuation records `resume_ns` on waking. Its delay is between `resume_ns − ready_ns` and `resume_ns − ready_before_ns`. The greeting runs before `exit_ns`. Client time outside the handler remains separate.

The server brackets entry into the profiler with `origin_ns` and exit with `end_ns`. For a trace coordinate in milliseconds, add that value times one million to **both** origin bounds for a server time range in nanoseconds. Allow 1 µs for float conversion. To express it on the client clock, subtract the upper offset from the lower time and the lower offset from the upper time. Keep uncertain overlaps separate. A neighboring callback is evidence of occupied loop time, without proof of request ownership.

## Archive and replay

Use a fresh directory per collection. This example alternates the order of two diagnostic modes. It measures no change to the scheduling policy.

```sh
python lab.py collect "$out/pairs" --scenario burst --mode off --compare-mode full --pairs 2
python lab.py replay "$out/pairs" --pair 2
```

Expect rows `0002-b` then `0002-a`. In each successful burst run, check 120 measured greetings and 896 jobs including 128 in warm-up. Replay recomputes both latency percentiles and the throughput and error table. It checks the whole archive even when displaying one pair. Never combine mode rows into a single latency distribution.

| Mode | Measurement in a fresh service process |
| --- | --- |
| `off` | Application marks only. No Wakeframe import. |
| `debug`, `debug10` | asyncio debug warnings at 100 ms or 10 ms, with durations only. No Wakeframe import. Short callbacks can escape both thresholds. |
| `probes-only` | Timer and continuation at 5 ms cadence without callback hooks. |
| `full` | Same probes with callback tracing. |
| `sampling` | Full tracing plus stack sampling every 5 ms. |

Each run drains its warm-up and all background work. At shutdown two loop turns allow an already due timer and its continuation to finish. `server.cpu_ns` and `elapsed_ns` cover the measured server window including any active profiler. `peak_rss_bytes` is the process high-water mark through that point on Linux and macOS, including startup. Other platforms report null. Only the traced modes time report generation (`analysis_ns`) and one canonical JSON encoding (`serialization_ns`) separately, with corresponding CPU times. Those costs exclude transfer and disk writes.

* `plan.json` records machine information, load, scenario and order before launch. The final `index.json` contains SHA-256 checksums for the plan and receipts. Each receipt records handler and package versions, hashes of measured source files, the mode, IDs, app marks, server counters and the checksum of its separate v1 recording when present. The job digest covers sorted job IDs, one per line with a final newline. Replay verifies the actual list against the schedule on each side of the warm-up boundary.
* Exit 0 means all runs and requested traces are complete. Exit 1 retains unsuccessful requests, incomplete work, dropped observations, sampling failure or an overdue probe at shutdown. Inspect `summary.complete` and `trace.complete` separately. Exit 2 indicates a collection or verification error, including a missing file, changed checksum, reused capture, invalid trace or inconsistent summary. Preserve every failed attempt. Checksums detect accidental changes and are not signatures.
* For a blind review, copy only the neutral `trace.json` files under shuffled names. Keep the mapping and full receipts separate until comparison. The experiment stores synthetic IDs and hashes without message bodies, absolute paths or debug representations. Review filenames, callback names, environment details and all traces before sharing.
