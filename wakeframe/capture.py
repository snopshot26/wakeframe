"""Capture Handle execution intervals without replacing callback objects."""

import asyncio
import functools
import math
import sys
import threading
import types
import weakref
from collections import OrderedDict, deque
from contextlib import ExitStack

_exclusive = threading.Lock()


def _location(frame):
    name = frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{name[:120]}:{frame.f_lineno}"


def _snapshot(thread_id):
    # Drop the other threads immediately. Keep only strings between ticks.
    frame = sys._current_frames().get(thread_id)
    lines = []
    try:
        for _ in range(16):
            if frame is None:
                break
            module = frame.f_globals.get("__name__")
            if module == __name__ or (
                isinstance(module, str) and module.startswith("asyncio.")
            ):
                break
            if frame.f_lineno is not None:
                lines.append(_location(frame))
            frame = frame.f_back
        return lines
    finally:
        del frame


def _site():
    # Skip this module and asyncio's own scheduling helpers.
    frame = sys._getframe(2)
    try:
        for _ in range(20):
            if frame is None:
                break
            module = frame.f_globals.get("__name__", "")
            spec = frame.f_globals.get("__spec__")
            internal = module in (__name__, "wakeframe.__main__") or (
                module == "__main__"
                and getattr(spec, "name", "") == "wakeframe.__main__"
            )
            if not internal and not module.startswith("asyncio."):
                return _location(frame)
            frame = frame.f_back
        return "unknown"
    finally:
        del frame


def _lookup(table, obj):
    entry = table.get(id(obj))
    if entry is not None and entry[0]() is obj:
        return entry[1]


def _store(table, obj, value, capacity):
    table[id(obj)] = (weakref.ref(obj), value)
    table.move_to_end(id(obj))  # CPython can reuse ids of expired weak references.
    if len(table) > capacity:
        table.popitem(last=False)


def _label(callback):
    while type(callback) is functools.partial:
        callback = callback.func
    if type(callback) in (
        types.FunctionType,
        types.MethodType,
        types.BuiltinFunctionType,
    ):
        return callback.__name__[:120]
    return type(callback).__name__[:120]


class Wakeframe:
    """Single-use context manager. Enter on the event loop thread."""

    def __init__(
        self,
        *,
        interval_ms=10,
        capacity=50_000,
        name="Capture",
        loop=None,
        probes_only=False,
        sample_ms=None,
    ):
        if type(capacity) is not int or not 1 <= capacity <= sys.maxsize:
            raise ValueError("capacity must be a positive integer")
        if not math.isfinite(interval_ms) or interval_ms < 0.1:
            raise ValueError("interval_ms must be finite and at least 0.1")
        self.sample_ms = sample_ms
        if sample_ms is not None:
            if (
                type(sample_ms) not in (float, int)
                or not 1 <= sample_ms < threading.TIMEOUT_MAX * 1000
            ):
                raise ValueError(
                    "sample_ms must be at least 1 and fit a thread timeout"
                )
            if not getattr(sys, "_is_gil_enabled", lambda: True)():
                raise ValueError("Stack sampling requires the CPython GIL")
            self._samples = deque(maxlen=capacity)
            self._n_samples = 0
            self._sampling_failed = False
        self.probes_only = probes_only
        self.capacity = capacity
        self.interval = interval_ms / 1000
        self.name = name
        self.loop = loop
        self._events = deque(maxlen=capacity)
        self._probes = deque(maxlen=capacity)
        self._handles = OrderedDict()
        self._tasks = OrderedDict()
        self._n_events = self._n_probes = 0
        self._pending = self._stack = None
        self._finished = False

    def _origin(self, callback):
        # Avoid triggering user-defined __getattr__ on arbitrary callable objects.
        kind = type(callback)
        owner = None
        if (
            kind in (types.MethodType, types.BuiltinMethodType)
            or kind.__name__ == "TaskStepMethWrapper"
        ):
            owner = callback.__self__
        if owner is self:
            return None
        # Other bound Task methods (cancel, result, etc.) are independent
        # requests. Only resuming the coroutine should reuse its origin.
        if isinstance(owner, asyncio.Task) and (
            kind.__name__ == "TaskStepMethWrapper"
            or callback.__name__ in ("task_wakeup", "__step", "__wakeup")
        ):
            previous = _lookup(self._tasks, owner)
            if previous:
                return previous
            coro = owner.get_coro()
            code = getattr(coro, "cr_code", None)
            origin = (_site(), code.co_name[:120] if code else "task")
            _store(self._tasks, owner, origin, self.capacity)
            return origin
        return _site(), _label(callback)

    def __enter__(self):
        if self._stack is not None:
            raise RuntimeError("Wakeframe contexts are single-use")
        loop = self.loop if self.loop is not None else asyncio.get_running_loop()
        standard = type(loop) in (
            asyncio.SelectorEventLoop,
            getattr(asyncio, "ProactorEventLoop", None),
        )
        if not self.probes_only or self.sample_ms is not None:
            if (
                not standard
                or sys.implementation.name != "cpython"
                or not (3, 11) <= sys.version_info[:2] < (3, 15)
            ):
                raise RuntimeError(
                    "Callback tracing and stack sampling require a standard CPython "
                    "3.11–3.14 asyncio loop. Use probes_only=True (--probes-only) "
                    "without sampling for timing only."
                )
        if not standard and self.interval < 0.001:
            raise ValueError("Nonstandard loops require interval_ms >= 1")
        if loop.is_closed():
            raise RuntimeError("Cannot capture a closed loop")
        self.loop = loop
        self._loop_impl = f"{type(loop).__module__}.{type(loop).__qualname__}"
        with ExitStack() as stack:
            if not _exclusive.acquire(False):
                raise RuntimeError(
                    "Only one Wakeframe capture can be active per process"
                )
            stack.callback(_exclusive.release)
            if not self.probes_only:
                self._trace_callbacks(stack)
            if self.sample_ms is not None:
                stop = threading.Event()
                worker = threading.Thread(
                    target=self._sample,
                    args=(threading.get_ident(), stop),
                    name="Wakeframe sampler",
                    daemon=True,
                )
                self._deadline = math.inf
                worker.start()
                stack.callback(worker.join)
                stack.callback(stop.set)
            self._start = loop.time()
            self._tick = 1
            self._schedule(self._start + self.interval)
            self._stack = stack.pop_all()
        return self

    def _trace_callbacks(self, stack):
        loop = self.loop
        thread_id = threading.get_ident()
        handle_type = getattr(asyncio, "Handle", None)
        init = vars(handle_type).get("__init__") if handle_type else None
        run = getattr(handle_type, "_run", None)
        if (
            not callable(init)
            or not callable(run)
            or not hasattr(handle_type, "_loop")
            or not callable(getattr(sys, "_getframe", None))
        ):
            raise RuntimeError(
                "Missing CPython Handle tracing hooks. Use probes_only=True "
                "(--probes-only) for timing only."
            )

        def observe(handle, callback, args, loop, *a, **kw):
            init(handle, callback, args, loop, *a, **kw)
            if loop is self.loop and threading.get_ident() == thread_id:
                try:
                    origin = self._origin(callback)
                    _store(self._handles, handle, origin, self.capacity)
                except Exception:
                    # Opaque callable metadata must never prevent registration.
                    pass

        def execute(handle):
            if handle._loop is not loop or threading.get_ident() != thread_id:
                return run(handle)
            origin = _lookup(self._handles, handle)
            start = loop.time()
            try:
                return run(handle)
            finally:
                end = loop.time()
                if not self._finished:
                    self._events.append((start, end, origin))
                    self._n_events += 1

        handle_type.__init__ = observe
        stack.callback(setattr, handle_type, "__init__", init)
        handle_type._run = execute
        stack.callback(setattr, handle_type, "_run", run)

    def _sample(self, thread_id, stop):
        try:
            while not stop.wait(self.sample_ms / 1000):
                # Standard CPython loops use the same monotonic clock on both threads.
                now = self.loop.time()
                if now >= self._deadline:
                    lines = _snapshot(thread_id)
                    if lines:
                        self._samples.append((now, lines))
                        self._n_samples += 1
        except Exception:
            # An audit hook can forbid stack access. Preserve the timing capture.
            self._sampling_failed = True

    def _schedule(self, deadline):
        self._deadline = deadline
        self._pending = self.loop.call_at(deadline, self._fire, deadline)

    def _fire(self, deadline):
        fired = self.loop.time()
        self._pending = self.loop.call_soon(self._resume, deadline, fired)

    def _resume(self, deadline, fired):
        resumed = self.loop.time()
        self._n_probes += 1
        self._probes.append((deadline, fired, resumed))
        # Advance the original cadence without a burst of catch-up probes.
        steps = max(1, math.floor((resumed - deadline) / self.interval) + 1)
        self._tick += steps
        following = self._start + self._tick * self.interval
        # Coarse clocks often land exactly on a tick. Compare at report
        # precision so float rounding cannot queue that same tick again.
        if following <= math.nextafter(resumed, math.inf) or round(
            (following - self._start) * 1000, 6
        ) <= round((resumed - self._start) * 1000, 6):
            self._tick += 1
            following = self._start + self._tick * self.interval
        self._schedule(following)

    def __exit__(self, *exc):
        try:
            self._pending.cancel()
            self._end = self.loop.time()
        finally:
            self._stack.close()
            self._handles.clear()
            self._tasks.clear()
            self._finished = True

    def report(self):
        """Return JSON-compatible data. The interval sweep is linear in retained data."""
        if not self._finished:
            raise RuntimeError("Exit the capture before requesting a report")

        def ms(t):
            return round((t - self._start) * 1000, 6)

        events = iter(self._events)
        event = next(events, None)
        samples = iter(getattr(self, "_samples", ()))
        sample = next(samples, None)
        probes = []
        for deadline, fired, resumed in self._probes:
            spans = []
            while event and event[0] < resumed:
                start, end, origin = event
                if end > deadline and origin:
                    a, b = ms(max(start, deadline)), ms(min(end, resumed))
                    if b > a:
                        spans.append(
                            dict(
                                start_ms=a, end_ms=b, site=origin[0], callback=origin[1]
                            )
                        )
                if end > resumed:
                    break
                event = next(events, None)
            lag = max(0, ms(resumed) - ms(deadline))
            covered = sum(s["end_ms"] - s["start_ms"] for s in spans)
            probes.append(
                dict(
                    deadline_ms=ms(deadline),
                    fired_ms=ms(fired),
                    resumed_ms=ms(resumed),
                    lag_ms=round(lag, 6),
                    timer_lag_ms=round(max(0, ms(fired) - ms(deadline)), 6),
                    resume_lag_ms=round(ms(resumed) - ms(fired), 6),
                    unattributed_ms=round(max(0, lag - covered), 6),
                    spans=spans,
                )
            )
            if self.sample_ms is not None:
                hits = []
                while sample and sample[0] < resumed:
                    when, lines = sample
                    if when >= deadline:
                        hits.append(dict(at_ms=ms(when), stack=lines))
                    sample = next(samples, None)
                probes[-1]["samples"] = hits
        run = dict(
            name=self.name,
            loop_impl=self._loop_impl,
            probes_only=self.probes_only,
            duration_ms=ms(self._end),
            next_deadline_ms=ms(self._deadline),
            interval_ms=self.interval * 1000,
            callbacks=self._n_events,
            dropped_callbacks=self._n_events - len(self._events),
            dropped_probes=self._n_probes - len(self._probes),
            probes=probes,
        )
        if self.sample_ms is not None:
            run.update(
                sample_ms=self.sample_ms,
                dropped_samples=self._n_samples - len(self._samples),
                sampling_failed=self._sampling_failed,
            )
        return {"version": 1, "runs": [run]}
