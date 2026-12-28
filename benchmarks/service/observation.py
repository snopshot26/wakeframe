"""Configure exactly one diagnostic mode in a fresh service process."""

import asyncio
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from importlib.metadata import version
import json
import logging
from pathlib import Path
import platform
import sys
from time import monotonic_ns, process_time_ns

TRACED = ("probes-only", "full", "sampling")
DEBUG = {"debug": 100, "debug10": 10}
MODES = ("off", *DEBUG, *TRACED)
INTERVAL_MS = 5
CAPACITY = 50_000


def encode(data):
    return (
        json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def environment(example, package):
    here = Path(__file__).parent
    sources = {
        name: sha256((here / name).read_bytes()).hexdigest()
        for name in (
            "client.py",
            "fixture.py",
            "server.py",
            "workload.py",
            "observation.py",
        )
    }
    if package:
        for name in ("__init__.py", "capture.py", "output.py"):
            sources[f"wakeframe/{name}"] = sha256(
                (package / name).read_bytes()
            ).hexdigest()
    deps = {}
    if example:
        for pin in (here / "requirements.txt").read_text().splitlines():
            name = pin.split("==")[0]
            deps[name] = version(name)
    return dict(
        python=platform.python_version(),
        implementation=platform.python_implementation(),
        system=platform.system(),
        release=platform.release(),
        machine=platform.machine(),
        dependencies=deps,
        sources=sources,
        build_sha256=sha256(encode(sources)).hexdigest(),
    )


def peak_rss_bytes():
    if sys.platform not in ("linux", "darwin"):
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


class SlowCallbacks(logging.Handler):
    """Do not retain reprs of asyncio Handles, arguments, paths or exceptions."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.durations_ms = []

    def emit(self, record):
        if record.msg == "Executing %s took %.3f seconds":
            self.durations_ms.append(round(record.args[1] * 1000, 6))


@contextmanager
def debug(mode):
    if mode not in DEBUG:
        yield None
        return
    loop = asyncio.get_running_loop()
    logger = logging.getLogger("asyncio")
    handler = SlowCallbacks()
    threshold = loop.slow_callback_duration
    logger.addHandler(handler)
    try:
        loop.set_debug(True)
        loop.slow_callback_duration = DEBUG[mode] / 1000
        yield handler.durations_ms
    finally:
        loop.set_debug(False)
        loop.slow_callback_duration = threshold
        logger.removeHandler(handler)


class Observation:
    def __init__(self, mode, example):
        self.capture = None
        package = None
        if mode in TRACED:
            import wakeframe

            package = Path(wakeframe.__file__).parent
            self.capture = wakeframe.Wakeframe(
                name="Service",
                interval_ms=INTERVAL_MS,
                capacity=CAPACITY,
                probes_only=mode == "probes-only",
                sample_ms=INTERVAL_MS if mode == "sampling" else None,
                source_root=Path(__file__).parent,
            )
        self.mode = mode
        self.data = dict(
            mode=mode,
            environment=environment(example, package),
            debug_threshold_ms=DEBUG.get(mode),
            capacity=CAPACITY if self.capture else None,
        )

    @contextmanager
    def measure(self):
        data = self.data
        with debug(self.mode) as warnings:
            cpu = process_time_ns()
            start = monotonic_ns()
            with self.capture or nullcontext():
                entered = monotonic_ns()
                yield
                exiting = monotonic_ns()
            end = monotonic_ns()
            data.update(
                cpu_ns=process_time_ns() - cpu,
                elapsed_ns=end - start,
                peak_rss_bytes=peak_rss_bytes(),
                slow_callbacks_ms=warnings,
            )
        if self.capture:
            # Standard CPython loop.time() reads the server monotonic clock.
            data.update(origin_ns=[start, entered], end_ns=[exiting, end])
            cpu = process_time_ns()
            start = monotonic_ns()
            recording = self.capture.report()
            data.update(
                analysis_ns=monotonic_ns() - start,
                analysis_cpu_ns=process_time_ns() - cpu,
            )
            cpu = process_time_ns()
            start = monotonic_ns()
            payload = encode(recording)
            data.update(
                serialization_ns=monotonic_ns() - start,
                serialization_cpu_ns=process_time_ns() - cpu,
                recording_sha256=sha256(payload).hexdigest(),
                recording_bytes=len(payload),
                recording=recording,
            )
        data["wakeframe_loaded"] = "wakeframe" in sys.modules
