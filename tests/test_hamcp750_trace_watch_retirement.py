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
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp225_trace_snapshots import FakeRuntime  # noqa: E402
from tests.test_hamcp431_trace_watch_session import AUTHORITY, until  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots.poller import TraceWatchPoller  # noqa: E402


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
        # A 30 s interval: within a test, only a catch-up tick can follow the first.
        self.poller = TraceWatchPoller(self.service, self.runtime, catch_up_check_seconds=check)
        self.task = asyncio.create_task(self.poller.run())

    def acquired(self):
        return [call for call in self.runtime.calls if call[0] == "acquire"]

    async def settle(self, seconds=0.3):
        await asyncio.sleep(seconds)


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
        await until(lambda: self.poller.ticks == 1)
        self.assertTrue(self.service.paused)
        self.add_run("r1")
        self.runtime.available = True
        await until(lambda: self.held() == ["r1"] and self.poller.ticks == 2)
        self.assertEqual(self.poller.catch_ups, 1)
        self.assertFalse(self.service.paused)
        self.assertEqual(len(self.acquired()), 1)
        self.assertEqual(self.service.behind, set())

    async def test_nothing_is_sent_while_no_generation_is_admitted(self):
        # G22: fail closed. The check reads the local route status only.
        await self.watched()
        sent = len(self.core.sent)
        self.runtime.available = False
        self.start()
        await until(lambda: self.poller.ticks == 1)
        await self.settle()
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual(self.acquired(), [])
        self.assertEqual(self.stored()["skipped_polls"], 1)

    async def test_no_catch_up_when_nothing_is_behind(self):
        await self.watched()
        self.start()
        await until(lambda: self.poller.ticks == 1)
        await self.settle()
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))

    async def test_one_catch_up_per_interval(self):
        await self.watched()
        self.add_run("r1")

        def retire(payload):
            self.runtime.generation += 1

        self.core.on_get = retire  # every tick retires at its trace/get
        self.start()
        await until(lambda: self.poller.catch_ups == 1)
        await until(lambda: self.poller.ticks == 2)
        await self.settle()
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (2, 1))
        self.assertEqual(self.held(), [])

    async def test_a_catch_up_tick_stays_inside_the_normal_tick_budget(self):
        await self.watched()
        self.runtime.available = False
        self.start()
        await until(lambda: self.poller.ticks == 1)
        deadlines = []
        real = self.service.poll_once

        async def observe(**kwargs):
            deadlines.append(kwargs["deadline"] - time.monotonic())
            return await real(**kwargs)

        self.service.poll_once = observe
        self.runtime.available = True
        await until(lambda: self.poller.catch_ups == 1 and self.poller.ticks == 2)
        self.assertEqual(len(deadlines), 1)
        self.assertLessEqual(deadlines[0], c.TICK_SECONDS * c.READ_SHARE)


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
        await until(lambda: self.held() == ["r1"] and self.poller.ticks == 2)
        self.assertEqual(self.poller.catch_ups, 1)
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
        await until(lambda: self.poller.ticks == 1)
        await self.settle()
        self.assertEqual((self.poller.ticks, self.poller.catch_ups), (1, 0))
        self.assertEqual(self.held(), [])
        self.runtime.available = True
        await until(lambda: self.held() == ["r1"])
        self.assertEqual(self.poller.catch_ups, 1)

    async def test_every_catch_up_command_is_revalidated(self):
        await self.add_watch("a1")
        await self.add_watch("zz_synthetic_b")
        await self.poll()
        self.runtime.available = False
        self.start()
        await until(lambda: self.poller.ticks == 1)
        self.listed.clear()

        def lease_lost(count):
            self.runtime.lease_ok = False  # the route still reads available

        self.on_list = lease_lost
        self.runtime.available = True
        await until(lambda: self.poller.ticks == 2)
        self.assertEqual(self.poller.catch_ups, 1)
        self.assertEqual(len(self.listed), 1)  # the second watch's listing is refused


if __name__ == "__main__":
    unittest.main()
