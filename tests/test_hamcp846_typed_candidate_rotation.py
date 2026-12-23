"""HAMCP-846: every waiting typed-write task is reached by the recovery sweep.

A sweep reconciles at most eight tasks. Candidates come in file-name order, so
while the first eight stay unsettled a ninth is never reached.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hass_mcp_engineering_beta")]

from tests.test_typed_fan_review import RecoveryFixture  # noqa: E402

BATCH = 8


class CandidateRotationTests(RecoveryFixture, unittest.IsolatedAsyncioTestCase):
    async def waiting(self, count: int) -> list[str]:
        """Saved declarations with no execution record, in sweep order."""

        names = []
        for _index in range(count):
            request = self.request()
            self.service.save(await self.service.adapter.prepare(request))
            names.append(request.task_id)
        return sorted(names)

    async def sweeps(self, count: int, reconcile) -> list[list[str]]:
        seen: list[list[str]] = []

        async def spy(task_id):
            seen[-1].append(task_id)
            await reconcile(task_id)

        with patch.object(self.service, "reconcile", spy):
            for _sweep in range(count):
                seen.append([])
                await self.service.recover_once()
        return seen

    @staticmethod
    async def unsettled(_task_id):
        return None

    async def test_a_ninth_waiting_task_is_reached(self):
        waiting = await self.waiting(BATCH + 1)
        seen = await self.sweeps(2, self.unsettled)
        self.assertEqual(set(sum(seen, [])), set(waiting))
        for sweep in seen:
            self.assertLessEqual(len(sweep), BATCH)
            self.assertEqual(len(sweep), len(set(sweep)))

    async def test_every_task_is_reached_equally_often(self):
        waiting = await self.waiting(12)
        seen = sum(await self.sweeps(3, self.unsettled), [])
        self.assertEqual({name: seen.count(name) for name in waiting},
                         dict.fromkeys(waiting, 2))

    async def test_a_failing_task_does_not_stop_the_rotation(self):
        waiting = await self.waiting(BATCH + 1)

        async def fail(_task_id):
            raise RuntimeError("synthetic reconcile failure")

        seen = await self.sweeps(2, fail)
        self.assertEqual(set(sum(seen, [])), set(waiting))
        self.assertEqual(self.service.recovery_failures, 2 * BATCH)

    async def test_a_hanging_task_does_not_block_the_others(self):
        waiting = await self.waiting(3)

        async def hang(task_id):
            if task_id == waiting[0]:
                await asyncio.Event().wait()

        real = asyncio.timeout
        with patch("ha_mcp_engineering.fan.service.asyncio.timeout",
                   lambda _seconds: real(0.05)):
            seen = await self.sweeps(2, hang)
        self.assertEqual(set(sum(seen, [])), set(waiting))

    async def test_every_sweep_that_times_out_still_moves_on(self):
        waiting = await self.waiting(BATCH + 1)

        async def hang(_task_id):
            await asyncio.Event().wait()

        real = asyncio.timeout
        with patch("ha_mcp_engineering.fan.service.asyncio.timeout",
                   lambda _seconds: real(0.05)):
            seen = await self.sweeps(BATCH + 1, hang)
        self.assertEqual(sorted(sum(seen, [])), waiting)

    async def test_up_to_eight_tasks_are_all_reached_in_each_sweep(self):
        waiting = await self.waiting(BATCH)
        for sweep in await self.sweeps(3, self.unsettled):
            self.assertEqual(sorted(sweep), waiting)


if __name__ == "__main__":
    unittest.main()
