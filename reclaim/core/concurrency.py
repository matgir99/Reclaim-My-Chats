"""Concurrency primitives for multi-provider and intra-provider parallel sync.

Provides:
- `ContextSnapshot`: captures and restores thread-locals and `contextvars` across
  worker threads while isolating per-worker `engine._MISSED` lists.
- `run_bounded`: executes items across a bounded thread pool, preserving exact
  input order for results and merged missed-file records.
- `AdaptiveLimiter`: coordinates request concurrency, start-time pacing, and
  shared HTTP 429 cooldown/backoff across sibling workers of one provider.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from . import browser, config, engine, events, logs, retry

_UNSET = object()


def _get_attr(local: threading.local, name: str, default: Any = _UNSET) -> Any:
    return getattr(local, name, default)


def _restore_attr(local: threading.local, name: str, value: Any) -> None:
    if value is _UNSET:
        if hasattr(local, name):
            delattr(local, name)
    else:
        setattr(local, name, value)


@dataclass(frozen=True)
class ContextSnapshot:
    """Thread-local and contextvar state captured from a run's owning thread."""

    root: Any
    sink: Any
    stop: Any
    no_wait: Any
    quiet: Any
    recorder: Any
    rate_limiter: Any
    log_active: Any
    ctx: contextvars.Context

    @classmethod
    def capture(cls) -> ContextSnapshot:
        return cls(
            root=_get_attr(config._root_ctx, 'path'),
            sink=_get_attr(events._route, 'sink'),
            stop=_get_attr(engine._stop, 'event'),
            no_wait=_get_attr(browser._no_wait, 'active'),
            quiet=_get_attr(browser._no_wait, 'quiet'),
            recorder=_get_attr(retry._recorder, 'responses'),
            rate_limiter=_get_attr(retry._limiter, 'active'),
            log_active=_get_attr(logs._local, 'active'),
            ctx=contextvars.copy_context(),
        )

    def _swap_locals(self) -> tuple[tuple[threading.local, str, Any], ...]:
        bindings = (
            (config._root_ctx, 'path', self.root),
            (events._route, 'sink', self.sink),
            (engine._stop, 'event', self.stop),
            (browser._no_wait, 'active', self.no_wait),
            (browser._no_wait, 'quiet', self.quiet),
            (retry._recorder, 'responses', self.recorder),
            (retry._limiter, 'active', self.rate_limiter),
            (logs._local, 'active', self.log_active),
        )
        saved = tuple((local, name, _get_attr(local, name)) for local, name, _ in bindings)
        for local, name, value in bindings:
            _restore_attr(local, name, value)
        return saved

    @staticmethod
    def _restore_locals(saved: tuple[tuple[threading.local, str, Any], ...]) -> None:
        for local, name, value in saved:
            _restore_attr(local, name, value)

    def run[R](self, fn: Callable[..., R], *args: Any,
               collect_missed: bool = False, **kwargs: Any) -> Any:
        """Invoke `fn(*args, **kwargs)` inside this snapshot.

        When `collect_missed` is True, binds a fresh `engine._MISSED` list and
        returns `(result, collected_missed)`. Otherwise resets `engine._MISSED`
        to None so concurrent workers never share a mutable list reference.
        """
        saved = self._swap_locals()
        try:
            def invoke() -> Any:
                if collect_missed:
                    bucket: list[str] = []
                    token = engine._MISSED.set(bucket)
                    try:
                        return fn(*args, **kwargs), bucket
                    finally:
                        engine._MISSED.reset(token)
                token = engine._MISSED.set(None)
                try:
                    return fn(*args, **kwargs)
                finally:
                    engine._MISSED.reset(token)

            return self.ctx.copy().run(invoke)
        finally:
            self._restore_locals(saved)

    def wrap[R](self, fn: Callable[..., R]) -> Callable[..., R]:
        """Return a callable that executes `fn` inside this snapshot."""
        def wrapped(*args: Any, **kwargs: Any) -> R:
            return self.run(fn, *args, **kwargs)
        return wrapped


def run_bounded[T, R](items: Sequence[T], fn: Callable[[T], R], *,
                      max_workers: int, thread_name_prefix: str = 'reclaim-io') -> list[R]:
    """Run `fn(item)` across at most `max_workers` threads, preserving input order.

    Propagates `ContextSnapshot` to every worker and isolates `engine._MISSED`
    per worker, appending collected entries to the caller's missed list in exact
    input order after all futures finish.
    """
    if not items:
        return []
    workers = max(1, min(int(max_workers), len(items)))
    if workers <= 1 or len(items) <= 1:
        return [fn(item) for item in items]
    snapshot = ContextSnapshot.capture()
    parent_missed = engine._MISSED.get()
    collect = parent_missed is not None
    with ThreadPoolExecutor(max_workers=workers,
                            thread_name_prefix=thread_name_prefix) as pool:
        futures = [
            pool.submit(snapshot.run, fn, item, collect_missed=collect)
            for item in items
        ]
        if collect:
            assert parent_missed is not None
            results: list[R] = []
            collected: list[str] = []
            for fut in futures:
                value, bucket = fut.result()
                results.append(value)
                collected.extend(bucket)
            parent_missed.extend(collected)
            return results
        return [fut.result() for fut in futures]


class AdaptiveLimiter:
    """Bounded concurrency, start-time pacing, and coordinated HTTP 429 backoff."""

    def __init__(self, max_workers: int = 1, pace: float = 0.0):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._max_workers = max(1, int(max_workers))
        self._limit = self._max_workers
        self._in_flight = 0
        self._pace = max(0.0, float(pace))
        self._next_start = 0.0
        self._cooldown_until = 0.0
        self._throttled = False

    @property
    def limit(self) -> int:
        with self._lock:
            return self._limit

    @property
    def pace(self) -> float:
        with self._lock:
            return self._pace

    @property
    def cooldown_remaining(self) -> float:
        with self._lock:
            return max(0.0, self._cooldown_until - time.monotonic())

    def _wait_step(self, wait_until: float) -> None:
        remaining = wait_until - time.monotonic()
        self._cond.wait(timeout=min(0.2, max(0.0, remaining)))

    def acquire(self, stop: Callable[[], bool] | None = None) -> bool:
        """Reserve a download slot, waiting for capacity, pacing, and 429 cooldown.

        Returns False immediately when `stop()` turns True.
        """
        with self._cond:
            while True:
                if stop is not None and stop():
                    return False
                if self._in_flight >= self._limit:
                    self._cond.wait(timeout=0.2)
                    continue
                now = time.monotonic()
                wait_until = max(self._cooldown_until, self._next_start)
                if now < wait_until:
                    self._wait_step(wait_until)
                    continue
                self._in_flight += 1
                if self._pace > 0:
                    self._next_start = time.monotonic() + self._pace
                return True

    def release(self) -> None:
        with self._cond:
            self._in_flight = max(0, self._in_flight - 1)
            self._cond.notify_all()

    def on_rate_limit(self, wait_seconds: float) -> float:
        """Apply a shared cooldown, collapse concurrency to 1, and double pacing.

        Returns the remaining cooldown seconds so callers do not stack sleeps.
        """
        with self._cond:
            now = time.monotonic()
            until = now + max(0.0, float(wait_seconds))
            if until > self._cooldown_until:
                self._cooldown_until = until
            if not self._throttled:
                self._throttled = True
                self._limit = 1
                self._pace = self._pace * 2
            self._cond.notify_all()
            return max(0.0, self._cooldown_until - time.monotonic())

    def wait_cooldown(self, stop: Callable[[], bool] | None = None) -> bool:
        """Wait until any active 429 cooldown expires; True if stopped."""
        with self._cond:
            while True:
                if stop is not None and stop():
                    return True
                now = time.monotonic()
                if now >= self._cooldown_until:
                    return False
                self._wait_step(self._cooldown_until)
