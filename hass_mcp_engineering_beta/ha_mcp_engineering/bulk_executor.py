"""One bounded thread pool for bulk work (HAMCP-801/804, E1 S2).

Bulk ``to_thread`` work (YAML parses, dashboard decodes, trace pages, logbook
projections) used to share the loop's default executor with aiohttp's
ThreadedResolver. A large refresh could fill it, so DNS for ``supervisor``
starved: dashboard reads timed out (801) and the approval gate's role check
failed closed with 503 (804).

Every bulk site now awaits ``run_bulk``. The pool has a fixed number of
threads and no fallback: when it is full, work queues under the caller's own
timeout or budget and never spills to the default executor, which stays free
for DNS, the large Core frame parse and governance's own jobs.

A leaf module: it imports nothing from this package.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import contextvars
import functools
import threading
from typing import Any, TypeVar

BULK_WORKERS = 4
BULK_THREAD_PREFIX = "hamcp-bulk"

T = TypeVar("T")


class BulkExecutorClosed(RuntimeError):
    """The pool was shut down at stop; bulk work is refused, never rerouted."""


class BulkExecutor:
    """A fixed-size pool, created on first use and closed at stop."""

    def __init__(self, max_workers: int = BULK_WORKERS):
        self._max_workers = max_workers
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._closed = False
        self._in_flight = 0
        self._submitted_total = 0

    def start(self) -> None:
        """Open the pool (at serve start). Threads start on first use."""

        with self._lock:
            self._closed = False

    def shutdown(self) -> None:
        """Close at stop: cancel queued work, let running work finish in its
        thread, and do not wait for it."""

        with self._lock:
            pool, self._pool = self._pool, None
            self._closed = True
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def _open_pool_locked(self) -> ThreadPoolExecutor:
        if self._closed:
            raise BulkExecutorClosed("the bulk executor is shut down")
        if self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix=BULK_THREAD_PREFIX,
            )
        return self._pool

    def _finished(self, _future: Future[Any]) -> None:
        with self._lock:
            self._in_flight -= 1

    async def run(self, func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        """Run ``func(*args, **kwargs)`` on the pool with the caller's context
        copied, as ``asyncio.to_thread`` does."""

        context = contextvars.copy_context()
        call = functools.partial(func, *args, **kwargs)
        # R1-04: submit under the lock, so a stop from another thread either
        # lands first (BulkExecutorClosed) or waits until the job is queued
        # (then cancels it if it has not started). ``in_flight`` counts the
        # pool's work: a cancelled caller whose job already runs keeps its
        # slot counted until the thread returns.
        with self._lock:
            future = self._open_pool_locked().submit(context.run, call)
            self._in_flight += 1
            self._submitted_total += 1
        future.add_done_callback(self._finished)
        return await asyncio.wrap_future(future)

    def stats(self) -> dict[str, int]:
        """Counts only: no names, paths or exception text."""

        with self._lock:
            return {
                "max_workers": self._max_workers,
                "in_flight": self._in_flight,
                "submitted_total": self._submitted_total,
            }


BULK_EXECUTOR = BulkExecutor()


async def run_bulk(func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Await bulk thread work on the bounded pool (never the default executor)."""

    return await BULK_EXECUTOR.run(func, *args, **kwargs)
