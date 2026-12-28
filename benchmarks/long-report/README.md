# Can the viewer still find a short spike?

The last 96 ms wait in the synthetic recording shares a pixel with hundreds of other probes. It remained visible at 500,000 probes. Clicking the highest bar selected probe **250,001**, the earlier of two equal 112 ms peaks. The largest import took about seven seconds here. The browser validates the full file on its main thread and can pause during import.

## One observation per input

| Local JSON | Probes | File MiB | Import ms | Renderer RSS before → max MiB | Pick ms | Zoom ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Loopback, 65 s](results/service.json) | 45,913 | 7.8 | 923.8 | 102.1 → 170.9 | 17.2 | 21.8 |
| [Loopback, 90 s](results/extended.json) | 56,031 | 9.5 | 1,078.2 | 103.9 → 180.5 | 17.3 | 24.9 |
| [Synthetic](results/50000.json) | 50,000 | 7.4 | 1,046.9 | 101.7 → 161.6 | 15.0 | 28.7 |
| [Synthetic](results/500000.json) | 500,000 | 75.6 | 6,814.5 | 103.0 → 379.2 | 21.3 | 27.9 |

The loopback server used the [pinned aiohttp handler](../service/README.md), CPython 3.12.16 and the default selector loop. A separate process sent 20 warm-up requests, then 6,500 or 9,000 greetings on one persistent HTTP connection, targeting 100/s with one request outstanding. All statuses and bodies matched. The 1 ms probes-only capture includes client startup, warm-up and shutdown. The first capture fell short of 50,000 probes, so we extended the traffic from 65 to 90 s and increased capacity from 80,000 to 100,000. Neither ring evicted probes. Late wakes can skip scheduled ticks. These are controlled requests on a shared machine, with no claim about service latency in production.

The separate synthetic inputs use a 128 ms interval, a 0.25 ms baseline and a 32 ms peak every 997 probes starting with the first. The middle pair and final wait override that pattern. There are no callbacks or stacks. Durations represent generated timestamps.

## Repeat from the repository root

Use Linux, a fresh Python 3.12 environment and a fresh output directory. The service step requires the local copy of `web_srv.py` described in the [service setup](../service/README.md). Set `EXAMPLE` to that path. The synthetic checks work independently. Check available RAM and disk before each large run. We required at least 3 GiB of available memory and 1 GiB of free disk for the largest input.

```sh
python -m pip install playwright==1.66.1 -r benchmarks/service/requirements.txt
python -m playwright install chromium
export PYTHONPATH="$PWD"
b=benchmarks/long-report
d=$(mktemp -d)
python "$b/service.py" --example "$EXAMPLE" --output "$d/service.json"
python "$b/check.py" "$d/service.json"
for n in 50000 500000; do
  free -h && df -h "$d"
  python "$b/synthetic.py" "$n" "$d/$n.json"
  python "$b/check.py" "$d/$n.json"
done
node tests/report.cjs
```

Expect a JSON summary per check. A mismatch raises an exception. The summaries include SHA-256 of the input and zero-based peak indices. Live timings, counts and hashes will vary. For the initial shorter run, replace both occurrences of `9000` with `6500` and `100_000` with `80_000` in a copy of `service.py` in the same directory.

## What was measured

We ran the rows in order, each in a fresh offline Chromium 161.0.8219.4 process at 1440 × 1000 and device scale 1. The machine ran Linux 7.1.5 x86-64 with an Intel Core i7-9750H, about 23 GiB of RAM, other workloads and existing swap usage. We prefixed the measurements with `taskset -c 1,2,3`. No browser warm-up or cache flush. These single observations cannot establish a performance difference.

Import starts at the file input change event and ends two animation frames after the result appears. Pick and zoom run from the click event through two frames. They exclude pointer travel. RSS samples cover the renderer during import at approximately 10 ms intervals and can miss short peaks. They exclude other browser processes. The raw summaries also include V8 heap bytes before and after import without forced collection.

[The oracle](oracle.js) scans every probe for each view, checking the maximum and its index per occupied CSS pixel, including ties. All 788 occupied columns agreed in the overview and both half-width time windows. The check also covers hit testing, a mouse click on the peak, arrow controls by keyboard, and windows starting inside or exactly after the final wait. It checks the data used to draw bars, without comparing screenshots.

The file picker refuses a selection over **128 MiB total** before reading the first file. The Node test checks the boundary, multiple files and preservation of the current view. The cap leaves room for the largest measured input. It cannot guarantee a particular memory footprint. Many spans or runs can cost more than these fixtures. Use fewer files or a shorter capture when memory is tight. Embedded recordings load separately when opening an HTML file.
