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
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_hamcp750_trace_watch_retirement import (  # noqa: E402
    HANG_GUARD_SECONDS, ObservedPoller, PollerClock, RetirementCase)
from tests.test_beta_observability import (  # noqa: E402
    preserve_create_application_state, settings)
from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.trace_snapshots import poller as poller_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots.runtime import (  # noqa: E402
    TRACE_SNAPSHOTS, TraceSnapshotRuntime)


class WaitPathFault(RuntimeError):
    """A synthetic failure on the catch-up wait path."""


class Halt(BaseException):
    """A synthetic BaseException that is neither an Exception nor a cancel."""


# A secret-looking synthetic value carried in a raised message; it must never be logged.
SENTINEL = "hamcp781-synthetic-token-not-a-secret-7f3a9c"


class _BehindFaultService:
    """The real service, except that ``behind`` raises while ``fault`` is set."""

    def __init__(self, service):
        self._service = service
        self.fault = False

    @property
    def behind(self):
        if self.fault:
            raise WaitPathFault(SENTINEL)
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
        """The harness's teardown cancel, without its unbounded wait.

        ``RetirementCase`` awaits the cancelled poller without a bound, so a
        poller that swallows the cancel would hang the run instead of failing
        it. A poller started on the test clock is checked as ``settled``
        (PR773-R1-05): one that pauses again fails at once. Any other task
        waits under the hang guard, which only fails. The harness teardown
        then runs with no task."""

        task = self.task
        try:
            if task is not None and not task.done():
                task.cancel()
                # HAMCP-831: only the harness clock records the pauses ``settled`` reads.
                if isinstance(getattr(self, "clock", None), PollerClock):
                    await self.settled()
                else:
                    try:
                        async with asyncio.timeout(HANG_GUARD_SECONDS):
                            await asyncio.gather(task, return_exceptions=True)
                    except TimeoutError:
                        self.fail("hang guard: the poller did not end after the teardown cancel")
        finally:
            self.task = None
            if task is not None and not task.done():
                # A cancel during its recovery wait ends even a poller that swallowed the first.
                task.cancel()
            await super().asyncTearDown()


class WaitPathTests(SettledMixin, RetirementCase):
    def faulting_route_status(self):
        """``route_status`` raises after the first tick, until the test clears it."""

        real = self.runtime.route_status
        self.route_fault = False
        self.fault_with = WaitPathFault

        def route_status(requirements):
            if self.route_fault:
                raise self.fault_with(SENTINEL)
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
        self.assert_type_name_only(logs)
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
        with self.assertLogs("ha_mcp_engineering.trace_watch", "WARNING") as logs:
            self.assertEqual(await self.pause(1), "interval")
        self.assertEqual([(r.event, r.safe_context) for r in logs.records],
                         [("trace_watch_catch_up_failed", {"reason": "WaitPathFault"})])
        self.assert_type_name_only(logs)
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
        slept = []

        async def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 1:
                self.clock.record("interval")
                raise WaitPathFault(SENTINEL)
            await real_sleep(seconds)

        poller_module.asyncio.sleep = sleep  # the start() stand-in module; restored on cleanup
        with self.assertLogs("ha_mcp_engineering.trace_watch", "WARNING") as logs:
            self.assertEqual(await self.pause(2), "interval")
        self.assertFalse(self.task.done())
        self.assertEqual([(r.event, r.safe_context) for r in logs.records],
                         [("trace_watch_wait_failed", {"reason": "WaitPathFault"})])
        self.assert_type_name_only(logs)
        # PR773-R1-01: the recovery wait is the full interval, not a shorter retry.
        self.assertEqual(slept[1], self.poller.interval)
        # PR773-R1-03: the regular wait that raised was the bounded interval remainder.
        self.assertTrue(1.0 <= slept[0] <= self.poller.interval, slept)
        # A wait failure is not a catch-up failure.
        self.assertEqual((self.poller.ticks, self.poller.catch_up_failures), (1, 0))
        self.clock.release()
        self.clock.release()
        self.assertEqual(await self.pause(3), "interval")
        self.assertEqual(self.poller.ticks, 2)
        self.assertTrue(1.0 <= slept[2] <= self.poller.interval, slept)
        self.assertEqual(len(slept), 3)

    def assert_type_name_only(self, logs):
        """PR773-R1-02: the log names the exception type only: no text, no traceback."""

        self.assertNotIn(SENTINEL, "\n".join(logs.output))
        for record in logs.records:
            self.assertNotIn(SENTINEL, record.getMessage())
            self.assertNotIn(SENTINEL, repr(record.__dict__))
            # log_event passes exc_info=False when no traceback is asked for.
            self.assertFalse(record.exc_info)
            self.assertIsNone(record.exc_text)

    async def ended_by_halt(self):
        """The task ends with ``Halt`` and never pauses: event-driven, as ``settled``."""

        try:
            async with asyncio.timeout(HANG_GUARD_SECONDS):
                paused = asyncio.ensure_future(self.clock.paused.wait())
                await asyncio.wait({paused, self.task}, return_when=asyncio.FIRST_COMPLETED)
                paused.cancel()
        except TimeoutError:
            self.fail("hang guard: the poller neither ended nor paused")
        self.assertEqual(self.clock.pauses, [])
        self.assertTrue(self.task.done())
        self.assertIsInstance(self.task.exception(), Halt)

    async def test_a_halt_from_the_catch_up_check_is_not_caught(self):
        # Only Exception is caught: any other BaseException still ends the task
        # and is not counted as a catch-up failure.
        await self.watched()
        self.runtime.available = False
        self.faulting_route_status()
        self.fault_with = Halt
        with self.assertNoLogs("ha_mcp_engineering.trace_watch", "WARNING"):
            self.start()
            await self.ended_by_halt()
        self.assertEqual((self.poller.ticks, self.poller.catch_up_failures), (1, 0))

    async def test_a_halt_from_the_interval_wait_is_not_caught(self):
        await self.watched()
        self.start()
        slept = []

        async def sleep(seconds):
            # The first wait only: a poller that caught it would go on to pause.
            slept.append(seconds)
            if len(slept) == 1:
                raise Halt("wait")
            await self.clock.sleep(seconds)

        poller_module.asyncio.sleep = sleep  # the start() stand-in module; restored on cleanup
        with self.assertNoLogs("ha_mcp_engineering.trace_watch", "WARNING"):
            await self.ended_by_halt()
        self.assertEqual((self.poller.ticks, self.poller.catch_up_failures), (1, 0))

    async def test_the_recovery_wait_is_never_below_one_second(self):
        # HAMCP-831: an interval under one second must not spin on a repeating fault.
        await self.watched()
        self.start()
        self.poller.interval = 0.25  # positive, so a falsy-only default is not enough
        real_sleep = self.clock.sleep
        slept = []

        async def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 1:
                self.clock.record("interval")
                raise WaitPathFault(SENTINEL)
            await real_sleep(seconds)

        poller_module.asyncio.sleep = sleep
        with self.assertLogs("ha_mcp_engineering.trace_watch", "WARNING"):
            await self.pause(2)
        self.assertEqual(slept, [1.0, 1.0])

    async def test_teardown_ends_a_task_started_on_another_clock(self):
        # HAMCP-831: ``settled`` reads the harness clock only; the teardown of
        # this test errors if it treats another clock as that one.
        self.clock = SimpleNamespace()
        self.task = asyncio.create_task(asyncio.sleep(3600))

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


class _Session:
    def __init__(self):
        self.closed = []

    async def close(self, reason):
        self.closed.append(reason)


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-831: ``start`` and ``shutdown`` of the real poller."""

    def setUp(self):
        self.ticked = asyncio.Event()

        async def tick(poller):
            self.ticked.set()

        patch = mock.patch.object(poller_module.TraceWatchPoller, "tick", tick)
        patch.start()
        self.addCleanup(patch.stop)
        self.session = _Session()
        self.poller = poller_module.TraceWatchPoller(
            SimpleNamespace(behind=False), None, interval=3600, session=self.session)

    async def bounded(self, awaitable):
        async with asyncio.timeout(HANG_GUARD_SECONDS):
            return await awaitable

    async def test_start_runs_one_task_and_shutdown_ends_it(self):
        task = self.poller.start()
        self.addCleanup(task.cancel)
        self.assertIs(self.poller.start(), task)
        self.assertIs(self.poller.running, True)
        await self.bounded(self.ticked.wait())
        await self.bounded(self.poller.shutdown())
        self.assertTrue(task.cancelled())
        self.assertIs(self.poller.running, False)
        self.assertEqual(self.session.closed, ["shutdown"])

    async def test_start_after_shutdown_runs_a_new_task(self):
        first = self.poller.start()
        self.addCleanup(first.cancel)
        await self.bounded(self.ticked.wait())
        await self.bounded(self.poller.shutdown())
        self.ticked.clear()
        second = self.poller.start()
        self.addCleanup(second.cancel)
        self.assertIsNot(second, first)
        await self.bounded(self.ticked.wait())
        await self.bounded(self.poller.shutdown())

    async def test_shutdown_without_a_start_closes_the_session(self):
        await self.bounded(self.poller.shutdown())
        self.assertIsNone(self.poller.task)
        self.assertEqual(self.session.closed, ["shutdown"])


class ServerHealthTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-831: the poller's failure count is in health without the Core probe."""

    async def test_check_ha_false_reports_catch_up_failures(self):
        directory = tempfile.TemporaryDirectory(prefix="hamcp831-")
        self.addCleanup(directory.cleanup)
        preserve_create_application_state(self)
        create_application(settings(str(Path(directory.name) / "audit.jsonl")))
        poller = SimpleNamespace(ticks=4, failed_ticks=0, running=True, catch_up_failures=3)
        service = SimpleNamespace(paused=False, watch_health=lambda: {})
        with mock.patch.object(TRACE_SNAPSHOTS, "service", service), \
                mock.patch.object(TRACE_SNAPSHOTS, "poller", poller):
            payload = json.loads(await compatibility.get_server_health(check_ha=False))
        block = payload["data"]["trace_watches"]
        self.assertEqual((block["catch_up_failures"], block["poller_running"]), (3, True))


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
        # Running means the poller says exactly True, not any truthy value.
        for running in (1, "yes", [True]):
            with self.subTest(running=running):
                stand_in = SimpleNamespace(ticks=1, failed_ticks=0, running=running)
                self.assertIs(self.runtime_for(stand_in).health()["poller_running"], False)


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
