# Changelog

## v0.8.0

- Select a probe to see timer and continuation lag, scheduling sites, callback fragments in order and gaps in coverage. The viewer preserves peaks when several probes share a pixel. [Inspect a 70 ms HTTP request](README.md#find-the-line-in-a-saved-http-request).
- Full tracing caches file and line labels. [Compare the capture cost](benchmarks/README.md) before interpreting small differences. For uvloop use `--probes-only` with an interval of at least 1 ms and no sampling.
- [Replay the queue experiment](benchmarks/service/results/queue/README.md). Across eight unprofiled pairs on one host, submitting two jobs at a time reduced client p95 by a median 39.62% and increased server CPU time by 28.12%. Traffic was artificial. The response could precede job completion and the backlog had no size limit. The first probes-only series remains incomplete.

### Upgrade from v0.7.0

Keep the old environment and recordings. From outside the source tree, use a fresh directory and CPython 3.11–3.14. On Linux, put the wheel, `storm.trace.json` and `SHA256SUMS.txt` from the v0.8.0 [release assets](https://github.com/snopshot26/wakeframe/releases) in `v080/`. To build those files locally, install the [pinned build tools](README.md#verify-a-release) in a separate environment and run `python tools/distribution.py /path/to/v080` at the source root. Use a new output directory.

```sh
(cd v080 && sha256sum -c SHA256SUMS.txt) &&
python3.12 -m venv .wf080 &&
.wf080/bin/python -m pip install --no-index v080/wakeframe-0.8.0-py3-none-any.whl &&
.wf080/bin/wakeframe demo --json new.json --html new.html &&
sha256sum new.json new.html > new.sha256
```

Open `new.html` and import a copy of your saved JSON. The recording format stays at version 1. The [viewer](USAGE.md#import-saved-recordings) rejects contradictory data and selections over 128 MiB in total. Older HTML files keep their embedded viewer.

Point CI at `.wf080/bin/wakeframe`. Pass each [check limit](USAGE.md#check-a-recording-in-ci) and `--baseline` once. A duplicate used to let the last value win. It now exits 2 with usage on stderr and no JSON. Keep separate recordings for each trial. [Series](USAGE.md#compare-repeated-trials-in-ci) compares probe lag. Measure client latency separately.

### Roll back to v0.7.0

Switch back to the saved environment or put all three [v0.7.0 assets](https://github.com/snopshot26/wakeframe/releases/tag/v0.7.0) in `v070/` and run the following from the same directory. Use fresh output names because the demo replaces existing files.

```sh
(cd v070 && sha256sum -c SHA256SUMS.txt) &&
python3.12 -m venv .wf070 &&
.wf070/bin/python -m pip install --no-index v070/wakeframe-0.7.0-py3-none-any.whl &&
.wf070/bin/wakeframe demo --json rollback.json --html rollback.html &&
sha256sum -c new.sha256
```

Point CI back to `.wf070/bin/wakeframe` and retain both sets of reports. Keep the duplicate options out of the old command too.
