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
                name = frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
                return f"{name[:120]}:{frame.f_lineno}"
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
    ):
        if type(capacity) is not int or not 1 <= capacity <= sys.maxsize:
            raise ValueError("capacity must be a positive integer")
        if not math.isfinite(interval_ms) or interval_ms < 0.1:
            raise ValueError("interval_ms must be finite and at least 0.1")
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
        loop = self.loop or asyncio.get_running_loop()
        if (
            sys.implementation.name != "cpython"
            or not (3, 11) <= sys.version_info[:2] < (3, 15)
            or not isinstance(loop, asyncio.BaseEventLoop)
        ):
            raise RuntimeError(
                "Wakeframe requires a standard CPython 3.11–3.14 asyncio loop"
            )
        if loop.is_closed():
            raise RuntimeError("Cannot capture a closed loop")
        if not _exclusive.acquire(False):
            raise RuntimeError("Only one Wakeframe capture can be active per process")
        self.loop = loop
        thread_id = threading.get_ident()
        init = asyncio.Handle.__init__
        run = asyncio.Handle._run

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

        with ExitStack() as stack:
            stack.callback(_exclusive.release)
            if not self.probes_only:
                asyncio.Handle.__init__ = observe
                stack.callback(setattr, asyncio.Handle, "__init__", init)
                asyncio.Handle._run = execute
                stack.callback(setattr, asyncio.Handle, "_run", run)
            self._start = loop.time()
            self._schedule(self._start + self.interval)
            self._stack = stack.pop_all()
        return self

    def _schedule(self, deadline):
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
        self._schedule(deadline + steps * self.interval)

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
        run = dict(
            name=self.name,
            probes_only=self.probes_only,
            duration_ms=ms(self._end),
            interval_ms=self.interval * 1000,
            callbacks=self._n_events,
            dropped_callbacks=self._n_events - len(self._events),
            dropped_probes=self._n_probes - len(self._probes),
            probes=probes,
        )
        return {"version": 1, "runs": [run]}
