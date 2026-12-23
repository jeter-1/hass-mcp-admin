"""The bounded trace-watch poller (HAMCP-225 decision W1).

Engineering's only periodic Core reader. Each tick owns one exact Core
authority lease for ``core.automation_trace_read``, the same way the
dependency index build does (``dependency/authority.py``): refusal is
installed before acquisition, the lease is consumed and revalidated on every
dispatch, and it is closed when the tick ends or overruns. A tick without
authority sends nothing and is counted against every watch as a skipped
poll. Ticks never overlap.

HAMCP-431: with a ``session`` (``clients.websocket.HeldWebSocketSession``)
the tick's reads share one held, authenticated connection instead of one
connection per frame. Every frame still passes this tick's dispatch gate.
The connection is bound to the tick's Core generation and closed when a tick
has no Core authority, when no watch is active, when a tick fails and at
shutdown; between ticks it stays open, idle, for at most its maximum age.

HAMCP-750 (C1b): a tick that left watches behind for want of Core authority
is followed by one catch-up tick as soon as a generation is admitted, before
the next regular tick, so runs still in Core's trace ring are captured. Until
then only the local route status is read; the catch-up tick takes its own
lease and budget like any tick, and at most one runs per interval.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import logging
import time

from ..logging_config import get_logger, log_event
from ..request_context import begin_request, end_request
from . import contracts as c


LOGGER = get_logger("trace_watch")


@contextmanager
def watch_poll_authority(core_runtime, deadline):
    """Yield ``(generation, version)`` or ``None``; never borrow caller authority."""

    telemetry, token = begin_request()
    telemetry.tool_name = "trace_watch_poll"
    telemetry.caller_id = "trace_watch"
    owner = asyncio.current_task()
    authority = None
    commits = None
    closed = False

    def authorize():
        nonlocal commits, closed
        if closed:
            return False
        if (authority is None or time.monotonic() >= deadline or owner is None
                or owner.cancelling() or owner.done()):
            closed = True
            return False
        if commits is None:
            commits = core_runtime.consume(authority)
        if commits is None or not core_runtime.revalidate(authority, commits):
            closed = True
            return False
        return True

    # Refuse first: no dispatch may exploit the no-authorizer default.
    telemetry.core_dispatch_authorizer = authorize
    try:
        if core_runtime is not None:
            status = core_runtime.route_status(c.REQUIREMENTS)
            if status.get("available") is True:
                authority = core_runtime.acquire(c.REQUIREMENTS)
        yield (None if authority is None else (authority.generation, authority.core_version))
    finally:
        closed = True
        telemetry.core_dispatch_authorizer = lambda: False
        try:
            if commits is not None:
                core_runtime.finish(commits)
            elif authority is not None:
                core_runtime.release(authority)
        finally:
            end_request(token)


class TraceWatchPoller:
    def __init__(self, service, core_runtime, *, interval=c.POLL_SECONDS,
                 tick_seconds=c.TICK_SECONDS, session=None,
                 catch_up_check_seconds=c.CATCH_UP_CHECK_SECONDS):
        self.service, self.core_runtime = service, core_runtime
        self.interval, self.tick_seconds = interval, tick_seconds
        self.catch_up_check_seconds = catch_up_check_seconds
        self.session = session
        self.task = None
        self.ticks = 0
        self.failed_ticks = 0
        self.catch_ups = 0
        self.catch_up_failures = 0

    @property
    def running(self):
        """HAMCP-781: the poller task exists and has not ended."""

        return self.task is not None and not self.task.done()

    async def tick(self):
        started = time.monotonic()
        deadline = started + self.tick_seconds
        session = self.session
        try:
            with watch_poll_authority(self.core_runtime, deadline) as authority:
                if session is not None:
                    if authority is None:
                        session.discard("authority_unavailable")
                    else:
                        session.bind(authority[0])
                async with asyncio.timeout(self.tick_seconds):
                    # Reads stop at the read share; the rest is the commit reserve.
                    active = await self.service.poll_once(
                        authority=authority, deadline=started + self.tick_seconds * c.READ_SHARE,
                        **({} if session is None else {"command": session.command}))
        except BaseException:
            if session is not None:
                session.discard("tick_failed")
            raise
        if session is not None and active is not True:
            session.discard("no_active_watch")

    def _admitted(self):
        """Core authority is admitted now: the local route status, no Core read."""

        if self.core_runtime is None:
            return False
        return self.core_runtime.route_status(c.REQUIREMENTS).get("available") is True

    async def _authority_returns(self, next_tick):
        """Whether to run a catch-up tick now, before the tick due at ``next_tick``."""

        if not self.service.behind:
            return False
        while not self._admitted():
            if next_tick - time.monotonic() <= self.catch_up_check_seconds:
                return False
            await asyncio.sleep(self.catch_up_check_seconds)
        return True

    async def _catch_up_due(self, next_tick):
        """HAMCP-781: a failed catch-up check waits for the regular tick, like a failed tick."""

        try:
            return await self._authority_returns(next_tick)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.catch_up_failures += 1
            log_event(LOGGER, logging.WARNING, "trace_watch_catch_up_failed",
                      "Trace watch catch-up check failed; waiting for the next interval.",
                      context={"reason": type(exc).__name__})
            return False

    async def run(self):
        caught_up = False
        while True:
            started = time.monotonic()
            try:
                await self.tick()
                self.ticks += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A busy store, a timed-out tick or a failed audit write is
                # retried at the next interval; no payload is logged.
                self.failed_ticks += 1
                reason = getattr(exc, "reason", None)
                log_event(LOGGER, logging.WARNING, "trace_watch_tick_failed",
                          "Trace watch tick failed; retrying at the next interval.",
                          context={"reason": reason if type(reason) is str else type(exc).__name__})
            try:
                # A catch-up tick is never followed by another (one per interval).
                if not caught_up and await self._catch_up_due(started + self.interval):
                    caught_up = True
                    self.catch_ups += 1
                    continue
                caught_up = False
                await asyncio.sleep(max(1.0, self.interval - (time.monotonic() - started)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # HAMCP-781: only cancellation ends polling; the next tick waits a full interval.
                caught_up = False
                log_event(LOGGER, logging.WARNING, "trace_watch_wait_failed",
                          "Trace watch wait failed; retrying at the next interval.",
                          context={"reason": type(exc).__name__})
                # HAMCP-831: floored like the regular wait, so a repeating
                # fault cannot spin the loop.
                await asyncio.sleep(max(1.0, self.interval))

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run(), name="trace-watch-poller")
        return self.task

    async def shutdown(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)
        if self.session is not None:
            await self.session.close("shutdown")
