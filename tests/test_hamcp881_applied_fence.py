"""HAMCP-881, HAMCP-886: a plan that already says ``applied`` sends nothing new.

F3 stores ``applied`` only when every step is verified and the task has ended.
A plan that says so earlier contradicts its own steps. The older reconciler now
leaves such a task to F3, so F3 must not go on and send the steps that are left.
Every state here is forced: no known order of writes reaches it.
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp797_restored_plans as restored

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.storage import ChangePlanStorageError
from ha_mcp_engineering.governance.task_models import (
    TERMINAL_TASK_STATES,
    ExecutionTaskState,
)

# Where the three-step apply stopped, and how many changes were sent by then.
STOPS = {
    "approval used, first step not sent": 0,
    "first step allowed, not sent": 0,
    "first step sent": 1,
    "first step verified": 1,
    "second step claimed, not sent": 1,
    "second step sent": 2,
}
STATUSES = (
    PlanStatus.APPLYING,
    PlanStatus.VERIFICATION_REQUIRED,
    PlanStatus.APPLIED,
    PlanStatus.FAILED,
    PlanStatus.VERIFICATION_FAILED,
)
# Changes sent in the end by a1ccce95 (2.20.0), one number per plan status above.
# Made by running these same states on that source without the change.
BEFORE = {
    "approval used, first step not sent": (0, 0, 0, 1, 1),
    "first step allowed, not sent": (0, 0, 0, 0, 0),
    "first step sent": (3, 3, 1, 3, 1),
    "first step verified": (3, 3, 2, 2, 2),
    "second step claimed, not sent": (3, 3, 1, 3, 1),
    "second step sent": (3, 3, 2, 3, 2),
}
# HAMCP-911: here the plan says ``failed`` only because the start marked it.
# 2.20.0 sent one more step and then gave the plan up. Now the plan goes on, and
# every step goes out once.
FINISHES = {("approval used, first step not sent", PlanStatus.FAILED)}
# Here it says ``failed`` without the text of the start, so the start did not
# mark it. 2.20.0 sent one more step. Now nothing more is sent.
NOTHING_MORE = {("first step verified", PlanStatus.FAILED)}


class _Stopped(restored._LaterSteps):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # That check is for plans F3 finished itself; these are forced.
        off = patch.object(restored, "assert_applied_means_done", lambda *_args: None)
        off.start()
        self.addCleanup(off.stop)

    async def stopped(self, where):
        created = await self.create_hvac_plan()
        after, step = {
            "approval used, first step not sent": ("nothing", 0),
            "first step allowed, not sent": ("intent", 0),
            "first step sent": ("send", 0),
            "first step verified": ("send", 0),
            "second step claimed, not sent": ("nothing", 1),
            "second step sent": ("send", 1),
        }[where]
        await self.killed(created, after=after, step=step)
        if where == "first step verified":
            self.clock[0] += timedelta(minutes=6)
            await self.sweep("startup")
            self.assertEqual(
                [("succeeded_verified", 1), None, None], self.outcomes(created)
            )
        self.assertEqual(STOPS[where], len(self.sent()))
        return created

    def force(self, created, status):
        plan = self.plan(created)
        plan.status = status
        self.service.repository.save(plan)

    async def to_the_end(self, created):
        """Passes until the approval is over, then past every deadline."""

        await self.sweeps()
        self.clock[0] += timedelta(hours=3)
        await self.sweep()
        self.clock[0] += timedelta(hours=25)
        await self.sweep()
        await self.sweep()

    def assert_nothing_left(self):
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])


class AppliedTooEarlyTests(_Stopped):
    async def test_the_steps_that_are_left_are_not_sent(self):
        for where in ("first step sent", "first step verified"):
            with self.subTest(where=where):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.stopped(where)
                self.force(created, PlanStatus.APPLIED)
                await self.sweeps()
                self.assertEqual([self.HELPER], self.sent())
                self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
                # The refused step ends with its approval, like any other
                # approved step that could not be sent.
                self.clock[0] += timedelta(hours=3)
                await self.sweep()
                self.assert_stopped(created, verified=1, sent=[self.HELPER])
                self.assert_nothing_left()
                task = self.task(created)
                facts = self.runtime.public_task_facts(
                    self.service._public_task(task),
                    task,
                    self.runtime.dispatch_facts_for_task(task),
                )
                children = facts["verification_summary"]["children"]
                self.assertEqual([1, 0, 0], [c["dispatch_count"] for c in children])
                self.assertEqual(
                    1, len(facts["verification_summary"]["completed_operation_ids"])
                )
                health = self.service.task_repository.health()
                self.assertEqual(1, health["manual_review_count"])
                self.start_again()
                await self.recover()
                self.assert_stopped(created, verified=1, sent=[self.HELPER])

    async def test_the_stored_plan_decides_at_the_last_moment(self):
        """It changes after this pass loaded it and used the approval."""

        def missing(path):
            path.unlink()

        def unreadable(path):
            path.write_bytes(b"not json")

        for name, change in (
            ("applied", None), ("missing", missing), ("unreadable", unreadable)
        ):
            with self.subTest(stored=name):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.stopped("first step verified")
                (path,) = [
                    p
                    for p in self.service.repository._read_paths(created["plan_id"])
                    if p.exists()
                ]
                kept, original = path.read_bytes(), self.runtime._consume_approval
                changed = []

                async def consume(plan, task, declaration):
                    result = await original(plan, task, declaration)
                    if change is None:
                        self.force(created, PlanStatus.APPLIED)
                    else:
                        change(path)
                    changed.append(plan.status)
                    return result

                with patch.object(self.runtime, "_consume_approval", consume):
                    await self.sweep()
                self.assertNotIn(PlanStatus.APPLIED, changed)
                self.assertEqual(1, len(changed))
                self.assertEqual([self.HELPER], self.sent())
                self.assertIsNone(self.child(created, 1).dispatch_intent)
                if change is not None:
                    path.write_bytes(kept)

    async def test_an_unreadable_plan_is_left_where_it_is(self):
        """The look before the send only reads: it moves no damaged file."""

        created = await self.create_hvac_plan()
        await self.approve(created)
        repository = self.service.repository
        (path,) = [
            p for p in repository._read_paths(created["plan_id"]) if p.exists()
        ]
        guarded = f3_runtime._DispatchDeadlineRepository
        original = guarded.commit_dispatch_intent
        seen = []

        def commit(guard, task_id, **kwargs):
            kept = path.read_bytes()
            path.write_bytes(b"not json")
            try:
                return original(guard, task_id, **kwargs)
            except ChangePlanStorageError:
                moved = [p.name for p in repository.quarantine.glob("*")]
                seen.append((path.exists(), moved))
                raise
            finally:
                path.write_bytes(kept)

        with patch.object(guarded, "commit_dispatch_intent", commit):
            with self.assertRaises(GovernanceError):
                await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual([(True, [])], seen)
        self.assertEqual([], self.sent())
        self.assertIsNone(self.child(created, 0).dispatch_intent)

    async def test_an_ordinary_run_sends_every_step(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                await self.asyncTearDown()
                await self.asyncSetUp()
                if restart:
                    created = await self.stopped("first step sent")
                    await self.recover()
                else:
                    created = await self.create_hvac_plan()
                    await self.approve(created)
                    await self.service.apply(created["plan_id"], created["plan_hash"])
                self.assertEqual([self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())
                self.assertEqual([("succeeded_verified", 1)] * 3, self.outcomes(created))
                self.assertEqual(
                    ExecutionTaskState.SUCCEEDED_VERIFIED, self.task(created).state
                )
                self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
                self.assert_nothing_left()

    async def test_no_state_sends_more_than_before(self):
        for where, before in BEFORE.items():
            for status, sends in zip(STATUSES, before):
                with self.subTest(where=where, plan=status.value):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    created = await self.stopped(where)
                    self.force(created, status)
                    await self.to_the_end(created)
                    self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
                    self.assert_nothing_left()
                    if (where, status) in FINISHES:
                        self.assertLess(sends, 3)
                        self.assertEqual(
                            [self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())
                        self.assertEqual(
                            [("succeeded_verified", 1)] * 3, self.outcomes(created))
                        self.assertEqual(
                            PlanStatus.APPLIED, self.plan(created).status)
                        continue
                    if (
                        status is not PlanStatus.APPLIED
                        and (where, status) not in NOTHING_MORE
                    ):
                        self.assertEqual(sends, len(self.sent()))
                        continue
                    # What was sent when the plan was forced, and no more.
                    self.assertLessEqual(len(self.sent()), sends)
                    self.assertEqual(STOPS[where], len(self.sent()))
                    self.assertNotEqual(
                        ExecutionTaskState.SUCCEEDED_VERIFIED, self.task(created).state
                    )
                    self.assertNotEqual(PlanStatus.APPLIED, self.plan(created).status)


if __name__ == "__main__":
    unittest.main()
