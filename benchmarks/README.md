# When 46,323 small callbacks starve one event loop

An import worker can keep a service waiting even when each individual job finishes quickly. This replay counts trips by pickup zone using all **2,964,624 rows** in the [NYC Taxi and Limousine Commission](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page) January 2024 yellow taxi file. The pickup IDs and their order come from the file. The callback schedule is an experiment. Trip timestamps and live traffic are not replayed.

[Open the first pair of recordings](https://snopshot26.github.io/wakeframe/pickup.html) · [Recording JSON](pickup.json) · [All 64 timings](times.csv) · [Workload](taxi.py)

## One change in the producer

Each callback processes up to 64 rows. **Burst** schedules all 46,323 callbacks before yielding. **Bounded** yields to the loop after each group of 64 callbacks. Each process independently computes a reference histogram with Python's Counter and checks every zone. A mismatch, dropped callback record, dropped probe or empty recording fails the run.

| Submission | Median peak lag with probes | Range across 8 runs | Median CPU without capture | With probes | With full tracing |
| --- | ---: | ---: | ---: | ---: | ---: |
| Burst | 589.38 ms | 490.04–1,113.83 ms | 554.26 ms | 589.15 ms | 1,042.86 ms |
| Bounded | 3.83 ms | 3.59–5.25 ms | 534.89 ms | 545.79 ms | 884.50 ms |

These are medians of **per-run maxima** for lag and medians of per-run CPU times. The linked recording is pair 1 in probes-only mode. Its numbers differ from the medians. Choose **burst**, then **bounded**, and check the axis units when zooming.

For a producer you control, try limiting outstanding work and remeasure both latency and throughput. This experiment knows the cost of each chunk is small. Yielding between groups cannot interrupt one long blocking function. See the [asyncio guidance on blocking code](https://docs.python.org/3/library/asyncio-dev.html#running-blocking-code).

## What changed in the profiler

Full tracing now reuses up to 1,024 file-and-line labels, skips internal frames earlier and has a shorter path for plain functions. Capture still checks the registration site on each scheduling call. Relative to [v0.7.0](https://github.com/snopshot26/wakeframe/tree/v0.7.0), the median **paired** change in total workload CPU time with tracing was −14.31% for burst (lower in 7/8 pairs) and −11.47% for bounded (lower in 5/8). Compute each change as 100 × (current / baseline − 1) before taking the median.

Full tracing itself changes timing. In bounded runs, median peak lag under full tracing **rose** from 8.92 to 9.99 ms. Use probes first when evaluating a service. This run does not establish a general tail-latency improvement.

## Reproduce from the repository root

Use CPython 3.12 and a fresh output directory. Only data preparation requires PyArrow and NumPy. The source SHA-256 is checked before extraction, and every child verifies the little-endian pickup ID stream. A different upstream revision fails explicitly.

```sh
git clone --depth 1 --branch v0.7.0 https://github.com/snopshot26/wakeframe.git ../wakeframe-070
curl -fL https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-01.parquet -o january.parquet
python -m pip install pyarrow==23.0.1 numpy
python benchmarks/prepare.py january.parquet zones.bin
python benchmarks/taxi.py zones.bin results --baseline ../wakeframe-070
```

Each of 8 blocks runs both schedules in four conditions, in fresh processes. The harness alternates condition order and reverses schedule order every two blocks. Only full tracing compares both revisions. Off and probe-only measurements use the current checkout. The 2 ms probe interval and capacity of 65,536 are fixed. CPU and elapsed times exclude setup, reference counting, an extra 10 ms drain and report rendering. Probe maxima include the drain so a late continuation can be observed.

Recorded on a shared Linux x86-64 host, Intel Core i7-9750H, CPython 3.12.16, default asyncio selector loop, pinned to one logical CPU with `taskset -c 4`. Other workloads ran concurrently. Scheduler stalls and clock changes affect the observations. All runs are retained. Compare on your own host before choosing a batch size.
