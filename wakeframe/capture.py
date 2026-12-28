"""Capture Handle execution intervals without replacing callback objects."""

import asyncio
import functools
import math
import os
import sys
import threading
import types
import warnings
import weakref
from collections import OrderedDict, deque
from contextlib import ExitStack
from hashlib import sha256

_exclusive = threading.Lock()


def _warn_hook_change(message, failure):
    """Keep application failures and cancellation visible under -Werror."""
    try:
        warnings.warn(message, RuntimeWarning, stacklevel=2)
    except RuntimeWarning:
        if failure is None:
            raise
        failure.add_note(message)


def _locations(root, capacity):
    # Freeze both anchors before collecting frames, including on the sampler thread.
    cwd = os.getcwd()
    root = os.path.abspath(root) if root is not None else cwd

    @functools.lru_cache(maxsize=min(capacity, 1024))
    def label(filename):
        path = os.path.normpath(os.path.join(cwd, filename))
        try:
            key = os.path.relpath(path, root)
        except ValueError:  # Different Windows drives.
            key = path
        key = key.replace(os.sep, "/")
        name = key.replace("\\", "/").rsplit("/", 1)[-1]
        # Tag independently of discovery order, even if only one file occurs in
        # a recording. Include the full name before truncating for display.
        if key == name and len(name) <= 120 and "@" not in name:
            return name
        tag = sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        return f"{tag}@{name[:120]}"

    @functools.lru_cache(maxsize=min(capacity, 1024))
    def location(filename, line):
        return f"{label(filename)}:{line}"

    return location


def _snapshot(thread_id, location):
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
            line = frame.f_lineno
            if line is not None:
                lines.append(location(frame.f_code.co_filename, line))
            frame = frame.f_back
        return lines
    finally:
        del frame


def _site(location):
    # Skip _site, _origin and observe. Check the actual caller at every
    # registration, including wrappers and direct Handle construction.
    frame = sys._getframe(3)
    try:
        for _ in range(19):
            if frame is None:
                break
            module = frame.f_globals.get("__name__", "")
            # call_soon and _call_soon are both in base_events.
            if module != "asyncio.base_events" and not module.startswith("asyncio."):
                if module not in (__name__, "wakeframe.__main__") and not (
                    module == "__main__"
                    and getattr(frame.f_globals.get("__spec__"), "name", "")
                    == "wakeframe.__main__"
                ):
                    return location(frame.f_code.co_filename, frame.f_lineno)
            frame = frame.f_back
        return "unknown"
    finally:
        del frame


def _lookup(table, obj):
    entry = table.get(id(obj))
    if entry is not None and entry[0]() is obj:
        return entry[1]


def _store(table, obj, value, capacity):
    key = id(obj)
    table[key] = (weakref.ref(obj), value)
    table.move_to_end(key)  # CPython can reuse ids of expired weak references.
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
    """Single-use context manager. Enter on the event loop thread.

    If another tool replaces a Handle hook, the replacement stays installed.
    Wakeframe warns on exit. If warnings are treated as errors during an
    application failure or cancellation, the warning becomes an exception note.
    """

    def __init__(
        self,
        *,
        interval_ms=10,
        capacity=50_000,
        name="Capture",
        loop=None,
        probes_only=False,
        sample_ms=None,
        source_root=None,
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
        self.source_root = source_root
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
        if kind is types.FunctionType:
            return _site(self._location), callback.__name__[:120]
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
            origin = (_site(self._location), code.co_name[:120] if code else "task")
            _store(self._tasks, owner, origin, self.capacity)
            return origin
        return _site(self._location), _label(callback)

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
            if not self.probes_only or self.sample_ms is not None:
                self._location = _locations(self.source_root, self.capacity)
                stack.callback(delattr, self, "_location")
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
        capture = self
        thread_id = threading.get_ident()
        handle_type = getattr(asyncio, "Handle", None)
        methods = vars(handle_type) if isinstance(handle_type, type) else {}
        init = methods.get("__init__")
        run = methods.get("_run")

        def standard(method, name):
            # functools.wraps copies function attributes, but not the code object.
            return (
                type(method) is types.FunctionType
                and method.__module__ == "asyncio.events"
                and method.__code__.co_qualname == f"Handle.{name}"
            )

        if (
            handle_type is not asyncio.events.Handle
            or not standard(init, "__init__")
            or not standard(run, "_run")
            or not hasattr(handle_type, "_loop")
            or not callable(getattr(sys, "_getframe", None))
        ):
            raise RuntimeError(
                "Missing or modified CPython Handle tracing hooks. Use probes_only=True "
                "(--probes-only) for timing only."
            )

        def observe(self, callback, args, loop, context=None):
            init(self, callback, args, loop, context)
            active = capture
            if (
                active is not None
                and loop is active.loop
                and threading.get_ident() == thread_id
            ):
                try:
                    origin = active._origin(callback)
                    _store(active._handles, self, origin, active.capacity)
                except Exception:
                    # Opaque callable metadata must never prevent registration.
                    pass

        def execute(self):
            active = capture
            if (
                active is None
                or self._loop is not active.loop
                or threading.get_ident() != thread_id
            ):
                return run(self)
            loop = active.loop
            origin = _lookup(active._handles, self)
            start = loop.time()
            try:
                return run(self)
            finally:
                if capture is not None:
                    capture._events.append((start, loop.time(), origin))
                    capture._n_events += 1

        def restore(exc_type, failure, traceback):
            # Another tool may still delegate to a saved copy of either wrapper.
            nonlocal capture
            capture = None
            changed = []
            for name, hook, original in (
                ("__init__", observe, init),
                ("_run", execute, run),
            ):
                if methods.get(name) is hook:
                    setattr(handle_type, name, original)
                else:
                    changed.append(name)
            if changed:
                _warn_hook_change(
                    f"asyncio.Handle {', '.join(changed)} changed during capture. "
                    "Callback attribution may be incomplete.",
                    failure,
                )

        stack.push(restore)
        handle_type.__init__ = observe
        handle_type._run = execute

    def _sample(self, thread_id, stop):
        try:
            while not stop.wait(self.sample_ms / 1000):
                # Standard CPython loops use the same monotonic clock on both threads.
                now = self.loop.time()
                if now >= self._deadline:
                    lines = _snapshot(thread_id, self._location)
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
            try:
                self._stack.__exit__(*exc)
            finally:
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
