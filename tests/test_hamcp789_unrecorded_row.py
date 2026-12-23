"""HAMCP-789 (R1, fix 3a): a lock row the settled attempt never recorded.

An attempt can stop after it takes its lock rows and before it records them.
When the next claim ends the change at the event bound, no token in the record
names those rows. A later pass releases them, by exact task, plan, operation
and attempt, once their lease has expired. Until then they wait: that is not
a fault and it does not stop other changes.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import unittest

from tests import test_f3_orphan_child_recovery as orphan
from tests import test_hamcp135_configuration_eligibility as undo_plans
from tests import test_hamcp789_event_bound_settle as bound

from ha_mcp_engineering.f3.models import ExecutorTiming, LockOwner, LockTiming
from ha_mcp_engineering.f3.persistence import (
    PRE_INTENT_BOUND_REASON,
    PRE_INTENT_SETTLE_BOUND,
)
from scripts import generate_hamcp789_beta24_full_record_fixture as generator

LEASE = 120
PASS = timedelta(seconds=30)


class _UnrecordedRow(bound._OrphanFixture):
    earlier_tokens = True
    waits_again = True
    # What differs in the rows from the attempt they are found beside.
    differs = {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.instant = self.service.now()
        self.service.now = lambda: self.instant

    async def one_step(self):
        """A change with one step, about to be claimed."""

        created = await self.create_automation_plan()
        await self.approve(created)
        plan = self.service._load(created["plan_id"])
        task, prepared, requests = await self.runtime._initialize(
            plan, created["plan_hash"])
        task = self.runtime._enter_public_preflight(task)
        declaration = self.runtime.children.declarations_for_task(task.task_id)[0]
        return task, declaration, prepared[0], requests

    async def later_step(self):
        """The second step of a change whose first step is done."""

        plan, task, declarations, prepared, requests = (
            await self._initialized_hvac_sequence())
        await self._complete_sequence_child(
            plan=plan, task=task, declaration=declarations[0],
            operation=prepared[0], requests=requests)
        self.runtime._project(plan, task)
        return task, declarations[1], prepared[1], requests

    def stopped_at_the_bound(self, declaration, prepared, requests):
        """Grow the record; its last attempt took rows and recorded none."""

        self.declaration = declaration
        self.child_id = declaration["child_id"]
        writer = self.writer = generator._Writer(orphan, self, declaration)
        # The attempts lie in the past, so the approval is valid at the end.
        writer.now = self.instant - timedelta(seconds=31 * PRE_INTENT_SETTLE_BOUND)
        writer.claim()
        if self.earlier_tokens:
            for step in (writer.lock, writer.preflight, writer.retry):
                step()
        self.assertEqual((), self.rows())
        if not self.earlier_tokens:
            writer.now += timedelta(seconds=31)
        while len(self.record().events) < PRE_INTENT_SETTLE_BOUND - 2:
            writer.now += timedelta(seconds=31)
            self.runtime.children.claim(
                identity=writer.identity, prepared=orphan._PreparedStub(declaration),
                timing=ExecutorTiming(120, 30, 3, 3), now=writer.now)
        for _ in range(2):
            writer.claim()
        self.take(declaration, prepared, requests)
        record = self.record()
        self.assertEqual((PRE_INTENT_SETTLE_BOUND, False),
                         (len(record.events), record.terminal))
        self.assertEqual(self.earlier_tokens, bool(record.lock_tokens))
        recorded = {(i["key"], i["generation"]) for i in record.lock_tokens}
        self.assertTrue(self.rows())
        self.assertFalse(
            recorded & {(i.key, i.generation) for i in self.rows()})

    def take(self, declaration, prepared, requests):
        """Take the rows and stop before they are recorded."""

        # The claim and the rows have equal leases; the rows start a second
        # later, as in the executor.
        self.taken = self.writer.now + timedelta(seconds=1)
        self.runtime.locks.acquire_once(
            requests,
            owner=replace(
                LockOwner(self.writer.identity.owner_id, self.child_id,
                          declaration["plan_id"], prepared.operation,
                          declaration["attempt_id"]), **self.differs),
            timing=LockTiming(LEASE, 20, 0, 0.05), now=self.taken)

    def record(self):
        return self.runtime.children.get(self.child_id)

    def rows(self):
        return tuple(item for item in self.runtime.locks.records()
                     if item.task_id == self.child_id)

    def sends(self):
        return [item for item in self.gateway.calls if item[0] == "write"]

    async def sweep(self):
        await self.runtime.recover_once("periodic")
        self.assertEqual(0, self.runtime.health()["recovery_failures"])
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    def assert_ended_by_the_bound(self):
        record = self.record()
        self.assertEqual(
            ("failed_pre_dispatch", 0, None),
            (record.normalized_outcome, record.dispatch_count,
             record.dispatch_intent))
        self.assertIn(
            PRE_INTENT_BOUND_REASON, record.events[-1]["diagnostic_codes"])

    async def stop_before_the_release(self, step):
        """(a) The terminal record is stored; the process stops there."""

        task, *child = await step()
        self.stopped_at_the_bound(*child)
        sends = self.sends()
        self.writer.claim()
        self.instant = self.writer.now
        self.assert_ended_by_the_bound()
        self.assertTrue(self.rows())
        self._restart_runtime()
        for _ in range(3):
            await self.sweep()
            self.instant += PASS
        self.assertEqual((), self.rows())
        self.assertEqual(sends, self.sends())
        self.assert_ended_by_the_bound()
        return self.service.get_execution_task(task.task_id)["state"]

    async def pass_between_the_leases(self, step):
        """(b) The claim has expired and the lease of its rows has not."""

        task, *child = await step()
        self.stopped_at_the_bound(*child)
        sends, rows = self.sends(), self.rows()
        self.instant = self.taken + timedelta(seconds=LEASE - 0.5)
        await self.sweep()
        self.assert_ended_by_the_bound()
        self.assertEqual(rows, self.rows())
        if self.waits_again:
            # A second pass inside the lease waits as well.
            self.instant += timedelta(seconds=0.25)
            await self.sweep()
            self.assertEqual(rows, self.rows())
        for _ in range(2):
            self.instant += PASS
            await self.sweep()
        self.assertEqual((), self.rows())
        self.assertEqual(sends, self.sends())
        return self.service.get_execution_task(task.task_id)["state"]


class OneStepTests(_UnrecordedRow):
    async def test_a_stop_before_the_release(self):
        self.assertEqual(
            "failed_pre_dispatch",
            await self.stop_before_the_release(self.one_step))

    async def test_a_pass_between_the_leases(self):
        self.assertEqual(
            "failed_pre_dispatch",
            await self.pass_between_the_leases(self.one_step))


class NoTokensTests(OneStepTests):
    """The same, where no attempt ever recorded a token."""

    earlier_tokens = False


class OtherRowTests(_UnrecordedRow):
    """A row that is not exactly this attempt's stays, and is reported."""

    async def other_rows_stay(self, **differs):
        self.differs = differs
        _task, *child = await self.one_step()
        self.stopped_at_the_bound(*child)
        rows = self.rows()
        self.instant = self.writer.now + generator.PASS_INTERVAL
        for _ in range(3):
            await self.runtime.recover_once("periodic")
            self.instant += PASS
        self.assert_ended_by_the_bound()
        self.assertEqual(rows, self.rows())
        self.assertGreater(self.runtime.health()["recovery_failures"], 0)

    async def test_another_plan(self):
        await self.other_rows_stay(plan_id="made-up-plan")

    async def test_another_operation(self):
        await self.other_rows_stay(operation_id="made_up_operation")

    async def test_another_attempt(self):
        await self.other_rows_stay(attempt_id="made-up-attempt")

    async def test_each_part_of_the_match(self):
        _task, *child = await self.one_step()
        self.stopped_at_the_bound(*child)
        self.writer.claim()
        record, row = self.record(), self.rows()[0]

        def left(record=record, row=row):
            return self.runtime._left_by_the_bound(self.declaration, record, row)

        self.assertTrue(left())
        # Any owner of this attempt: each claim of it may be another process.
        self.assertTrue(left(row=replace(row, owner_id="made-up-owner")))
        for part in ("task_id", "plan_id", "operation_id", "attempt_id"):
            with self.subTest(part):
                self.assertFalse(left(row=replace(row, **{part: "made-up"})))
        self.assertFalse(left(row=replace(row, conflict_hold=True)))
        events = [*record.events[:-1],
                  {**record.events[-1], "diagnostic_codes": ["made_up"]}]
        self.assertFalse(left(record=replace(record, events=events)))
        self.assertFalse(left(record=replace(record, dispatch_intent={"a": 1})))
        self.assertFalse(left(record=replace(record, terminal=False)))


class LaterStepTests(_UnrecordedRow):
    async def test_a_stop_before_the_release(self):
        self.assertEqual(
            "manual_review_required",
            await self.stop_before_the_release(self.later_step))

    async def test_a_pass_between_the_leases(self):
        self.assertEqual(
            "manual_review_required",
            await self.pass_between_the_leases(self.later_step))


class UndoTests(_UnrecordedRow):
    """An undo keeps its own rule; the row never blocks its key for good."""

    earlier_tokens = False
    # Beta.24 reports a second pass in that second as a fault until the lease
    # ends. Passes are 30 s apart, and the undo's own rule is unchanged.
    waits_again = False

    async def undo_step(self):
        created = await undo_plans.EligibilityTests.create_retry_plan(self)
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"])
        plan = self.service._load(undo["rollback_plan_id"])
        digest = self.service.plan_hash(plan)
        await self.approve({"plan_id": plan.plan_id, "plan_hash": digest})
        plan = self.service._load(plan.plan_id)
        task, prepared, requests = await self.runtime._initialize(plan, digest)
        task = self.runtime._enter_public_preflight(task)
        declaration = self.runtime.children.declarations_for_task(task.task_id)[0]
        self.assertIsNotNone(
            self.runtime._inverse_lock_context(declaration["child_id"]))
        return task, declaration, prepared[0], requests

    def assert_ended_by_the_bound(self):
        """An undo with rows is cancelled first; it is never claimed again."""

        record = self.record()
        self.assertEqual(
            ("cancelled_pre_dispatch", 0, None),
            (record.normalized_outcome, record.dispatch_count,
             record.dispatch_intent))
        codes = [code for event in record.events
                 for code in event["diagnostic_codes"]]
        self.assertIn("inverse_interrupted_acquisition", codes)
        self.assertNotIn(PRE_INTENT_BOUND_REASON, codes)

    async def test_a_pass_between_the_leases(self):
        self.assertEqual(
            "failed_pre_dispatch",
            await self.pass_between_the_leases(self.undo_step))

    async def test_a_pass_after_both_leases(self):
        task, *child = await self.undo_step()
        self.stopped_at_the_bound(*child)
        self.instant = self.writer.now + generator.PASS_INTERVAL
        await self.sweep()
        self.assert_ended_by_the_bound()
        self.assertEqual((), self.rows())
        self.assertEqual(
            "failed_pre_dispatch",
            self.service.get_execution_task(task.task_id)["state"])


if __name__ == "__main__":
    unittest.main()
