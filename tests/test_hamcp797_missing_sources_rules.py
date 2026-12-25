"""HAMCP-797 (F-A, J1): a plan or parent task removed at other moments.

``test_hamcp797_missing_plan_passes`` removes the record after the parent has
ended. Here the parent is still active when the plan goes, or the child is one
of the timed operations, whose lock ends 24 hours after the send either way.
"""

from __future__ import annotations

from datetime import timedelta
import unittest

from tests import test_hamcp797_missing_plan_passes as missing
from tests import test_hamcp797_parent_writers as writers
from tests import test_hamcp797_unpromoted_hold as unpromoted


class ActiveParentTests(missing._MissingPlan):
    async def plan_goes_first(self, task_id):
        """Return the child after the plan went while its parent was active."""

        (declaration,) = self.runtime.children.declarations_for_task(task_id)
        child_id = declaration["child_id"]
        self.plan_path(declaration["plan_id"]).unlink()
        self.clock[0] += timedelta(days=2)
        rows, before = self.rows(child_id), self.traffic()
        self.assertTrue(rows)
        self._compose()
        # The start does not fail, and changes nothing yet.
        await self.runtime.recover_once("startup")
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))
        self.assertNotIn(
            self.service.task_repository.get(task_id).state,
            writers.TERMINAL_TASK_STATES,
        )
        # The generic sweep ends the parent; then the child settles.
        await self.service.reconcile_execution_tasks(trigger="periodic")
        self.assertIn(
            self.service.task_repository.get(task_id).state,
            writers.TERMINAL_TASK_STATES,
        )
        await self.recover()
        await self.recover()
        self.assert_settled(child_id)
        self.assertEqual(before, self.traffic())
        return child_id

    async def test_an_undo_capable_child_is_held(self):
        child_id = await self.plan_goes_first(
            await self._dispatch_script_observing(failed_reads=50)
        )
        self.assert_held(child_id)

    async def test_a_child_that_is_never_an_undo_is_released(self):
        child_id = await self.plan_goes_first(
            await self._dispatch_helper_observing(failed_reads=50)
        )
        self.assertEqual(set(), self.keys(child_id))


class TimedOperationTests(unpromoted._Unpromoted):
    def remove(self, declaration, *records):
        if "plan" in records:
            self.plan_path(declaration["plan_id"]).unlink()
        if "task" in records:
            self.service.task_repository._path(
                declaration["public_task_id"]
            ).unlink()

    async def held_then_released(self, *records):
        _task_id, declaration = await self.unpromoted("stopped")
        sends = self.lifecycle.dispatch_count
        await self.sweeps(unpromoted.PASSES)
        self.remove(declaration, *records)
        self.restart()
        await self.runtime.recover_once("startup")
        self.clock.advance(hours=22)
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual([(unpromoted.KEY, True)], self.rows())
        self.clock.advance(hours=2)
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual([], self.rows())
        self.assertEqual([], self.tokens(declaration))
        self.assertEqual(sends, self.lifecycle.dispatch_count)
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    async def test_plan_gone(self):
        await self.held_then_released("plan")

    async def test_task_gone(self):
        await self.held_then_released("task")

    async def test_both_gone(self):
        await self.held_then_released("plan", "task")

    async def released_at_once(self, *records):
        """Sent more than 24 hours ago and never settled."""

        _task_id, declaration = await self.stranded_reload()
        reads = self.lifecycle.verification_count
        self.remove(declaration, *records)
        self.restart()
        await self.runtime.recover_once("startup")
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual(
            "manual_review_required", self.child(declaration).normalized_outcome
        )
        self.assertEqual([], self.rows())
        self.assertEqual(reads, self.lifecycle.verification_count)
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_sent_long_ago_and_plan_gone(self):
        await self.released_at_once("plan")

    async def test_sent_long_ago_and_task_gone(self):
        await self.released_at_once("task")

    async def test_sent_long_ago_and_both_gone(self):
        await self.released_at_once("plan", "task")


if __name__ == "__main__":
    unittest.main()
