# What held up this HTTP response?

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
