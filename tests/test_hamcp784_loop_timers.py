"""HAMCP-784c: the long-timer recorder that replaces elapsed bounds."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support.loop_timers import long_timers_fired  # noqa: E402


LONG = 0.05


class LongTimerRecorder(unittest.TestCase):
    def test_fired_long_timer_is_recorded_and_short_or_cancelled_are_not(self):
        async def cell():
            with long_timers_fired(LONG) as fired:
                await asyncio.sleep(LONG / 10)
                waiter = asyncio.ensure_future(asyncio.sleep(3600))
                await asyncio.sleep(0)
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
                self.assertEqual(fired, [])
                await asyncio.sleep(2 * LONG)
            return fired

        fired = asyncio.run(cell())
        self.assertEqual(len(fired), 1)
        self.assertGreaterEqual(fired[0][0], LONG)

    def test_concurrent_cells_and_their_child_tasks_keep_separate_records(self):
        async def cell(wait):
            with long_timers_fired(LONG) as fired:
                if wait:
                    await asyncio.ensure_future(asyncio.sleep(2 * LONG))
                else:
                    await asyncio.sleep(0)
            return fired

        async def scenario():
            loop = asyncio.get_running_loop()
            cells = await asyncio.gather(cell(True), cell(False))
            return cells, "call_at" in vars(loop)

        (waited, prompt), patched_after = asyncio.run(scenario())
        self.assertEqual(len(waited), 1)
        self.assertEqual(prompt, [])
        self.assertFalse(patched_after, "the recorder outlived its last cell")

    def test_a_timer_of_exactly_the_threshold_is_recorded(self):
        async def cell():
            with long_timers_fired(LONG) as fired:
                await asyncio.sleep(LONG)
            return fired

        self.assertEqual(len(asyncio.run(cell())), 1)

    def test_an_earlier_override_of_call_at_is_put_back(self):
        async def scenario():
            loop = asyncio.get_running_loop()
            earlier = loop.call_at
            loop.call_at = earlier
            with long_timers_fired(LONG):
                await asyncio.sleep(0)
            try:
                return vars(loop).get("call_at") is earlier
            finally:
                del loop.call_at

        self.assertTrue(asyncio.run(scenario()))

    def test_timers_outside_any_cell_are_not_recorded(self):
        async def scenario():
            # Created before the cell, so its context carries no record; it
            # schedules its long sleep while the recorder is installed.
            bystander = asyncio.ensure_future(asyncio.sleep(2 * LONG))
            with long_timers_fired(LONG) as fired:
                await bystander
            return fired

        self.assertEqual(asyncio.run(scenario()), [])


if __name__ == "__main__":
    unittest.main()
