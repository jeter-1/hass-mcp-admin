"""HAMCP-750 (release 2.18.0, C1b, design G22 to G24): trace watches across Core authority retirements.

A watch skipped because Core authority was unavailable or retired is behind.
When a generation is admitted again, the poller runs one catch-up tick at
once instead of waiting for the next 30 s tick, so runs still in Core's
5-trace ring are captured. The catch-up tick polls the watches that skipped
first, takes its own lease and normal tick budget, and revalidates every
command. Nothing is sent while no generation is admitted (G22). A watch
skipped only because the tick ran out of time is not behind. No field is
added: only the timing of the skip reasons changes.

Offline: the HAMCP-225 fake Core, audit, runtime and clock, and the HAMCP-431
skip helpers. Every value is synthetic.

HAMCP-783: no wait here has a wall-clock pass criterion. ``PollerClock``
replaces the poller's own sleeps: each one is recorded as a pause, a check
for authority and the wait for the next interval last until the test
releases them. A test waits for the poller's next pause and asserts where it
stopped.
The only timeout is a hang guard, which can fail a test but never pass one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp225_trace_snapshots import FakeRuntime  # noqa: E402
from tests.test_hamcp431_trace_watch_session import AUTHORITY  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots import poller as poller_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots.poller import TraceWatchPoller  # noqa: E402

# A hang guard only: a poller that never pauses fails here. No test passes on it.
HANG_GUARD_SECONDS = 120.0
# More ticks than any test expects (two) means catch-ups no longer stop.
RUNAWAY_TICKS = 4


class PollerClock:
    """The poller module's sleeps, timeouts and time readings, under the test.

    Each sleep is a pause, recorded in order: ``"check"`` (the catch-up check
    while authority is not admitted) and ``"interval"`` (the wait for the
    next regular tick) last until ``release``. ``"runaway"`` is recorded,
    and never ends, when the poller ticks more than ``RUNAWAY_TICKS`` times. Time
    is real; ``readings`` holds the poller's ``time.monotonic`` readings and
    ``timeouts`` the seconds of each ``asyncio.timeout`` it enters.
    """

    def __init__(self, check):
        self.check = check
        self.pauses = []
        self.readings = []
        self.timeouts = []
        self.released = 0
        # Each event is cleared only by the one task that waits on it.
        self.paused = asyncio.Event()  # the test waits
        self.resumed = asyncio.Event()  # the poller waits

    def record(self, kind):
        self.pauses.append(kind)
        self.paused.set()

    async def sleep(self, seconds):
        self.record("check" if seconds == self.check else "interval")
        granted = len(self.pauses)
        while self.released < granted:
            self.resumed.clear()
            await self.resumed.wait()

    def release(self):
        """End the poller's current pause: check authority again, or start the next tick."""

        self.released += 1
        self.resumed.set()

    def timeout(self, seconds):
        self.timeouts.append(seconds)
        return asyncio.timeout(seconds)

    def monotonic(self):
        value = time.monotonic()
        self.readings.append(value)
        return value


class ObservedPoller(TraceWatchPoller):
    async def tick(self):
        self.tick_calls = getattr(self, "tick_calls", 0) + 1
        if self.tick_calls > RUNAWAY_TICKS:
            self.clock.record("runaway")
            await asyncio.get_running_loop().create_future()  # never set
        await super().tick()


class _Module:
    """A module stand-in: ``names`` first, then the real module."""

    def __init__(self, module, **names):
        self.__dict__.update(names)
        self._module = module

    def __getattr__(self, name):
        return getattr(self._module, name)


class LeaseRuntime(FakeRuntime):
    """``revalidate`` fails with the lease alone, while the route still reads available."""

    def __init__(self):
        super().__init__()
        self.lease_ok = True

    def revalidate(self, authority, commits):
        self.calls.append(("revalidate",))
        return self.available and self.lease_ok


class RetirementCase(WatchCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.runtime = LeaseRuntime()
        self.service.core_runtime = self.runtime
        self.listed = []
        real = self.core.command

        async def command(payload):
            if payload["type"] == "trace/list":
                self.listed.append(payload["item_id"])
                if self.on_list is not None:
                    self.on_list(len(self.listed))
            return await real(payload)

        self.on_list = None
        self.service.command = command
        self.task = None

    async def asyncTearDown(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await super().asyncTearDown()

    def start(self, check=0.01):
        # Until the test releases the interval, only a catch-up tick can follow the first.
        self.clock = PollerClock(check)
        self.authority_deadlines = []
        real = poller_module.watch_poll_authority

        def authority(core_runtime, deadline):
            # The tick's start is the poller's last time reading before this.
            self.authority_deadlines.append(deadline - self.clock.readings[-1])
            return real(core_runtime, deadline)

        for name, value in (("asyncio", _Module(asyncio, sleep=self.clock.sleep,
                                            timeout=self.clock.timeout)),
                            ("time", _Module(time, monotonic=self.clock.monotonic)),
                            ("watch_poll_authority", authority)):
            patch = mock.patch.object(poller_module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.poller = ObservedPoller(self.service, self.runtime, catch_up_check_seconds=check)
        self.poller.clock = self.clock
        self.task = asyncio.create_task(self.poller.run())

    async def pause(self, number):
        """The poller's ``number``-th pause (from 1), once it has reached it."""

        try:
            async with asyncio.timeout(HANG_GUARD_SECONDS):
                while len(self.clock.pauses) < number:
                    if self.task.done():
                        self.fail(f"the poller stopped before pause {number}: {self.task!r}")
                    self.clock.paused.clear()
                    paused = asyncio.ensure_future(self.clock.paused.wait())
                    await asyncio.wait({paused, self.task}, return_when=asyncio.FIRST_COMPLETED)
                    paused.cancel()
        except TimeoutError:
            self.fail(f"hang guard: no pause {number} after {self.clock.pauses}")
        return self.clock.pauses[number - 1]

    def acquired(self):
        return [call for call in self.runtime.calls if call[0] == "acquire"]


class BehindTests(RetirementCase):
    """Which skips ask for a catch-up, and the order of the next tick."""

    async def test_an_unavailable_tick_puts_every_watch_behind(self):
        await self.add_watch("a1")
        await self.add_watch("zz_synthetic_b")
        await self.poll(authority=None)
        ids = {w["watch_id"] for w in self.index()["watches"]}
        self.assertEqual(self.service.behind, ids)
        await self.poll()
        self.assertEqual(self.service.behind, set())

    async def test_a_tick_out_of_time_puts_no_watch_behind(self):
        await self.add_watch("a1")
        await self.poll(deadline=time.monotonic() - 1)
        self.assertEqual(self.stored()["skipped_polls"], 1)
        self.assertEqual(self.service.behind, set())

    async def test_a_removed_watch_is_no_longer_behind(self):
        await self.add_watch("a1")
        await self.add_watch("zz_synthetic_b")
        await self.poll(authority=None)
        await self.service.watch(action="remove", automation_id="zz_synthetic_b")
        await self.poll(authority=None)
        self.assertEqual(self.service.behind, {self.stored("a1")["watch_id"]})

    async def test_watches_that_skipped_are_polled_first(self):
        await self.add_watch("a1", priority="high")
        await self.add_watch("zz_synthetic_b")
        await self.add_watch("zz_synthetic_c")
        await self.poll()
        self.assertEqual(self.listed[0], "a1")  # high priority first

        def retire(count):
            if count == 5:  # the second listing of the next tick
                self.runtime.generation += 1

        self.on_list = retire
        await self.poll()
        behind = {w["automation_id"] for w in self.index()["watches"]
                  if w["watch_id"] in self.service.behind}
        self.assertEqual(len(behind), 2)
        self.assertNotIn("a1", behind)
        self.listed.clear()
        await self.poll(authority=(self.runtime.generation, AUTHORITY[1]))
        self.assertEqual(set(self.listed[:2]), behind)
        self.assertEqual(self.listed[2], "a1")
        self.assertEqual(self.service.behind, set())

    async def test_behind_watches_keep_high_first_and_rotate(self):
        # #747 review r1: mixed priorities inside the behind group.
        await self.add_watch("a1", priority="high")
        await self.add_watch("zz_synthetic_b")
        await self.add_watch("zz_synthetic_c", priority="high")
        await self.add_watch("zz_synthetic_d")
        firsts = []
        for _ in range(2):
            await self.poll(authority=None)
            self.assertEqual(len(self.service.behind), 4)
            self.listed.clear()
            await self.poll()
            self.assertEqual(set(self.listed[:2]), {"a1", "zz_synthetic_c"})
            self.assertEqual(set(self.listed[2:4]), {"zz_synthetic_b", "zz_synthetic_d"})
            firsts.append((self.listed[0], self.listed[2]))
        # Each group keeps its own rotation: the next tick starts one further on.
        self.assertNotEqual(firsts[0][0], firsts[1][0])
        self.assertNotEqual(firsts[0][1], firsts[1][1])


class CatchUpTests(RetirementCase):
    """G23: one immediate tick when a generation is admitted again."""

    async def test_runs_still_in_the_ring_are_captured_when_authority_returns(self):
        await self.watched()
        self.runtime.available = False
        self.start()
        self.assertEqual(await self.pause(1), "check")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertTrue(self.service.paused)
        self.add_run("r1")
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), ["r1"])
        self.assertFalse(self.service.paused)
        self.assertEqual(len(self.acquired()), 1)
        self.assertEqual(self.service.behind, set())

    async def test_nothing_is_sent_while_no_generation_is_admitted(self):
        # G22: fail closed. The check reads the local route status only.
        await self.watched()
        sent = len(self.core.sent)
        self.runtime.available = False
        self.start()
        for number in range(1, 4):  # three checks, none admitted
            self.assertEqual(await self.pause(number), "check")
            self.clock.release()
        self.assertEqual(await self.pause(4), "check")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual(self.acquired(), [])
        self.assertEqual(self.stored()["skipped_polls"], 1)

    async def test_no_catch_up_when_nothing_is_behind(self):
        await self.watched()
        self.start()
        self.assertEqual(await self.pause(1), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))

    async def test_one_catch_up_per_interval(self):
        await self.watched()
        self.add_run("r1")

        def retire(payload):
            self.runtime.generation += 1

        self.core.on_get = retire  # every tick retires at its trace/get
        self.start()
        self.assertEqual(await self.pause(1), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), [])

    async def test_a_catch_up_tick_stays_inside_the_normal_tick_budget(self):
        await self.watched()
        self.runtime.available = False
        self.start()
        self.assertEqual(await self.pause(1), "check")
        budgets = []
        real = self.service.poll_once

        async def observe(**kwargs):
            # The tick's start is the poller's last time reading before its read.
            budgets.append((kwargs["deadline"] - self.clock.readings[-1],
                            kwargs["deadline"] - time.monotonic()))
            return await real(**kwargs)

        self.service.poll_once = observe
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(len(budgets), 1)
        self.assertEqual(self.clock.timeouts, [c.TICK_SECONDS] * 2)
        self.assertAlmostEqual(budgets[0][0], c.TICK_SECONDS * c.READ_SHARE, places=6)
        self.assertLessEqual(budgets[0][1], c.TICK_SECONDS * c.READ_SHARE)

    async def test_normal_and_catch_up_ticks_hold_authority_for_one_tick(self):
        await self.watched()
        self.runtime.available = False
        self.start()
        self.assertEqual(await self.pause(1), "check")
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(len(self.authority_deadlines), 2)  # the normal tick, then the catch-up
        for budget in self.authority_deadlines:
            self.assertAlmostEqual(budget, c.TICK_SECONDS, places=6)

    async def test_a_normal_tick_re_arms_the_catch_up(self):
        # One catch-up per interval, not one per poller: a later retirement is caught up too.
        await self.watched()

        def retire_once(payload):
            self.core.on_get = None
            self.runtime.generation += 1  # admitted at once: route_status reads available

        self.add_run("r1")
        self.core.on_get = retire_once
        self.start()
        self.assertEqual(await self.pause(1), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), ["r1"])
        self.add_run("r2")
        self.core.on_get = retire_once
        self.clock.release()  # the next regular tick
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (4, 2))
        self.assertEqual(self.held(), ["r1", "r2"])
        self.assertEqual(self.runtime.generation, 9)
        self.assertEqual(self.service.behind, set())


class GenerationChangeTests(RetirementCase):
    """G24: a generation change mid-tick."""

    async def test_the_rest_continue_under_a_generation_already_admitted(self):
        await self.watched()
        self.add_run("r1")

        def retire_once(payload):
            self.core.on_get = None
            self.runtime.generation += 1  # admitted at once: route_status reads available

        self.core.on_get = retire_once
        self.start()
        self.assertEqual(await self.pause(1), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), ["r1"])
        self.assertEqual(self.runtime.generation, 8)
        self.assertEqual(len(self.acquired()), 2)  # one lease per tick
        self.assertEqual(self.stored()["skipped_polls"], 1)

    async def test_the_rest_wait_while_the_new_generation_is_not_admitted(self):
        await self.watched()
        self.add_run("r1")

        def retire(payload):
            self.core.on_get = None
            self.runtime.generation += 1
            self.runtime.available = False

        self.core.on_get = retire
        self.start()
        self.assertEqual(await self.pause(1), "check")
        self.clock.release()  # still not admitted: it checks again
        self.assertEqual(await self.pause(2), "check")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertEqual(self.held(), [])
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(3), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), ["r1"])

    async def test_every_catch_up_command_is_revalidated(self):
        await self.add_watch("a1")
        await self.add_watch("zz_synthetic_b")
        await self.poll()
        self.runtime.available = False
        self.start()
        self.assertEqual(await self.pause(1), "check")
        self.listed.clear()

        def lease_lost(count):
            self.runtime.lease_ok = False  # the route still reads available

        self.on_list = lease_lost
        self.runtime.available = True
        self.clock.release()
        self.assertEqual(await self.pause(2), "interval")
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(len(self.listed), 1)  # the second watch's listing is refused


if __name__ == "__main__":
    unittest.main()
