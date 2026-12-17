"""HAMCP-781: a raise on the trace-watch poller's catch-up wait path does not end polling.

``TraceWatchPoller.run`` caught a failed tick, but not the catch-up check
that follows it (``service.behind`` and the local Core route status). A raise
there ended the task, and the task is not supervised, so polling stopped with
nothing in health to say so. The check now fails like a tick: counted,
logged by type name, and followed by the regular interval wait. Health says
whether the poller task is running.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_hamcp750_trace_watch_retirement import (  # noqa: E402
    HANG_GUARD_SECONDS, ObservedPoller, RetirementCase)
from ha_mcp_engineering.trace_snapshots import poller as poller_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots.runtime import TraceSnapshotRuntime  # noqa: E402


class WaitPathFault(RuntimeError):
    """A synthetic failure on the catch-up wait path."""


class _BehindFaultService:
    """The real service, except that ``behind`` raises while ``fault`` is set."""

    def __init__(self, service):
        self._service = service
        self.fault = False

    @property
    def behind(self):
        if self.fault:
            raise WaitPathFault("behind")
        return self._service.behind

    def __getattr__(self, name):
        return getattr(self._service, name)


class SettledMixin:
    async def settled(self):
        """The poller task ends before it pauses again.

        Event-driven, as ``pause``: a poller that swallowed the cancel reaches
        its next pause and fails here at once. The harness hang guard only
        bounds a hang; no test passes on it."""

        before = len(self.clock.pauses)
        try:
            async with asyncio.timeout(HANG_GUARD_SECONDS):
                while not self.task.done():
                    if len(self.clock.pauses) > before:
                        self.fail(f"the poller paused again after the cancel: {self.clock.pauses}")
                    self.clock.paused.clear()
                    paused = asyncio.ensure_future(self.clock.paused.wait())
                    await asyncio.wait({paused, self.task}, return_when=asyncio.FIRST_COMPLETED)
                    paused.cancel()
        except TimeoutError:
            self.fail(f"hang guard: the poller neither ended nor paused after {self.clock.pauses}")

    async def asyncTearDown(self):
        """The harness's teardown cancel, with the hang guard on its wait.

        ``RetirementCase`` awaits the cancelled poller without a bound, so a
        poller that swallows the cancel would hang the run instead of failing
        it. The guard only fails; the harness teardown then runs with no task."""

        task, self.task = self.task, None
        try:
            if task is not None and not task.done():
                task.cancel()
                try:
                    async with asyncio.timeout(HANG_GUARD_SECONDS):
                        await asyncio.gather(task, return_exceptions=True)
                except TimeoutError:
                    self.fail("hang guard: the poller did not end after the teardown cancel")
        finally:
            await super().asyncTearDown()


class WaitPathTests(SettledMixin, RetirementCase):
    def faulting_route_status(self):
        """``route_status`` raises after the first tick, until the test clears it."""

        real = self.runtime.route_status
        self.route_fault = False
        self.fault_with = WaitPathFault

        def route_status(requirements):
            if self.route_fault:
                raise self.fault_with("route_status")
            return real(requirements)

        self.runtime.route_status = route_status
        real_tick = ObservedPoller.tick

        async def tick(poller):
            await real_tick(poller)
            if poller.tick_calls == 1:
                self.route_fault = True

        patch = mock.patch.object(ObservedPoller, "tick", tick)
        patch.start()
        self.addCleanup(patch.stop)

    async def test_route_status_raising_on_the_wait_path_does_not_end_polling(self):
        await self.watched()
        self.runtime.available = False
        self.faulting_route_status()
        with self.assertLogs("ha_mcp_engineering.trace_watch", "WARNING") as logs:
            self.start()
            # The first tick left the watch behind; the check raised. The poller
            # waits for the next regular tick instead of ending.
            self.assertEqual(await self.pause(1), "interval")
        self.assertFalse(self.task.done())
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertEqual(self.poller.catch_up_failures, 1)
        self.assertEqual(self.poller.failed_ticks, 0)
        events = [(r.event, r.safe_context) for r in logs.records]
        self.assertEqual(events, [("trace_watch_catch_up_failed", {"reason": "WaitPathFault"})])
        # The type name only: never the exception's text.
        self.assertNotIn("route_status", "\n".join(logs.output))
        # Polling continues: the next regular tick runs once the fault clears.
        self.route_fault = False
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual(self.poller.ticks, 2)
        self.assertEqual(self.poller.catch_up_failures, 1)
        self.assertEqual(self.service.behind, set())

    async def test_behind_raising_on_the_wait_path_does_not_end_polling(self):
        await self.watched()
        self.start()
        proxy = _BehindFaultService(self.service)
        proxy.fault = True
        self.poller.service = proxy
        self.assertEqual(await self.pause(1), "interval")
        self.assertFalse(self.task.done())
        self.assertEqual(self.poller.catch_up_failures, 1)
        proxy.fault = False
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_up_failures), (2, 1))

    async def test_a_raise_from_the_interval_wait_does_not_end_polling(self):
        # The outer guard: any non-cancel failure after the tick waits a full interval.
        await self.watched()
        self.start()
        real_sleep = self.clock.sleep
        raised = []

        async def sleep(seconds):
            if not raised:
                raised.append(seconds)
                self.clock.record("interval")
                raise WaitPathFault("sleep")
            await real_sleep(seconds)

        poller_module.asyncio.sleep = sleep  # the start() stand-in module; restored on cleanup
        with self.assertLogs("ha_mcp_engineering.trace_watch", "WARNING") as logs:
            self.assertEqual(await self.pause(2), "interval")
        self.assertFalse(self.task.done())
        self.assertEqual([(r.event, r.safe_context) for r in logs.records],
                         [("trace_watch_wait_failed", {"reason": "WaitPathFault"})])
        self.assertEqual(self.poller.ticks, 1)
        self.clock.release()
        self.clock.release()
        self.assertEqual(await self.pause(3), "interval")
        self.assertEqual(self.poller.ticks, 2)

    async def test_cancel_still_ends_the_poller(self):
        await self.watched()
        self.start()
        self.assertEqual(await self.pause(1), "interval")
        self.task.cancel()
        await self.settled()
        self.assertTrue(self.task.cancelled())

    async def test_cancel_during_the_wait_path_is_not_swallowed(self):
        await self.watched()
        self.runtime.available = False
        self.faulting_route_status()
        # Cancellation raised by the check itself must end run(), not be counted.
        self.fault_with = lambda _text: asyncio.CancelledError()
        self.start()
        await self.settled()
        self.assertTrue(self.task.cancelled())
        self.assertEqual(self.poller.ticks, 1)
        self.assertEqual(self.poller.catch_up_failures, 0)
        self.assertEqual(self.clock.pauses, [])


class HealthTests(SettledMixin, RetirementCase):
    def runtime_for(self, poller):
        runtime = TraceSnapshotRuntime()
        runtime.service = self.service
        runtime.poller = poller
        return runtime

    async def test_health_says_the_poller_is_running(self):
        await self.watched()
        self.start()
        self.poller.task = self.task
        await self.pause(1)
        health = self.runtime_for(self.poller).health()
        self.assertIs(health["poller_running"], True)
        self.assertEqual(health["catch_up_failures"], 0)
        block = self.runtime_for(self.poller).watch_health()
        self.assertIs(block["poller_running"], True)

    async def test_health_says_a_finished_poller_is_not_running(self):
        await self.watched()
        self.start()
        self.poller.task = self.task
        await self.pause(1)
        self.task.cancel()
        await self.settled()
        health = self.runtime_for(self.poller).health()
        self.assertIs(health["poller_running"], False)

    async def test_health_says_a_poller_that_never_started_is_not_running(self):
        poller = poller_module.TraceWatchPoller(self.service, self.runtime)
        self.assertIs(self.runtime_for(poller).health()["poller_running"], False)

    async def test_a_poller_ended_by_an_exception_is_not_running(self):
        poller = poller_module.TraceWatchPoller(self.service, self.runtime)

        async def ended():
            raise WaitPathFault("ended")

        poller.task = asyncio.create_task(ended())
        await asyncio.gather(poller.task, return_exceptions=True)
        health = self.runtime_for(poller).health()
        self.assertIs(health["poller_running"], False)

    async def test_health_counts_catch_up_failures(self):
        poller = poller_module.TraceWatchPoller(self.service, self.runtime)
        poller.catch_up_failures = 3
        self.assertEqual(self.runtime_for(poller).health()["catch_up_failures"], 3)

    async def test_a_stand_in_poller_without_the_fields_still_reports(self):
        # Stand-ins used by older tests carry only ticks and failed_ticks.
        runtime = self.runtime_for(SimpleNamespace(ticks=1, failed_ticks=0))
        health = runtime.health()
        self.assertIs(health["poller_running"], False)
        self.assertEqual(health["catch_up_failures"], 0)


if __name__ == "__main__":
    unittest.main()
