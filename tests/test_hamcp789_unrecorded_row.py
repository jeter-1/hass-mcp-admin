"""HAMCP-789 (R1, fix 3a): a lock row the settled attempt never recorded.

An attempt can stop after it takes its lock rows and before it records them.
When the next claim ends the change at the event bound, no token in the record
names those rows. They wait while their lease is live: that is not a fault and
it does not stop other changes. After that a pass releases them the one way
every such row goes (R814-C03): the complete set of one owner, for a change that
has ended, with one audited event. Any other set stays and is reported.
"""

from __future__ import annotations

from contextlib import suppress
import copy
from dataclasses import replace
from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import patch

from tests import test_f3_orphan_child_recovery as orphan
from tests import test_hamcp135_configuration_eligibility as undo_plans
from tests import test_hamcp789_event_bound_settle as bound

from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3.models import (
    ExecutorTiming,
    LockOwner,
    LockTiming,
    MAX_EXECUTION_EVENTS,
)
from ha_mcp_engineering.f3.persistence import (
    PRE_INTENT_BOUND_REASON,
    PRE_INTENT_SETTLE_BOUND,
)
from ha_mcp_engineering.f3_runtime import pre_dispatch_reasons
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.f3_runtime.repository import (
    UNRECORDED_LOCKS_BOUND_CODE as SAME_CLAIM,
    UNRECORDED_LOCKS_OTHER_CLAIM_CODE as OTHER_CLAIM,
)
from scripts import generate_hamcp789_beta24_full_record_fixture as generator

RELEASED = {SAME_CLAIM, OTHER_CLAIM}
LEASE = 120
PASS = timedelta(seconds=30)


class ReleaseCodesTests(unittest.TestCase):
    def test_the_restated_codes_are_the_stored_ones(self):
        self.assertEqual(RELEASED, pre_dispatch_reasons.LOCK_RELEASE_CODES)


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
        # The release of the rows adds its own event after the bound's.
        ends = [event["diagnostic_codes"] for event in record.events
                if not RELEASED & set(event["diagnostic_codes"])]
        self.assertIn(PRE_INTENT_BOUND_REASON, ends[-1])

    def releases(self):
        return [event for event in self.record().events
                if RELEASED & set(event["diagnostic_codes"])]

    def assert_released_once(self):
        """The rows are gone, with one event, which is in the audit log."""

        self.assertEqual((), self.rows())
        (event,) = self.releases()
        ident = f3_runtime._persisted_audit_event_id(self.child_id, event)
        lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(1, sum(
            entry.get("audit_event_id") == ident
            for entry in map(json.loads, lines)))
        return set(event["diagnostic_codes"]) & RELEASED

    def assert_the_reason_shown(self, task, state):
        """The user still reads why the change ended, not how its rows went."""

        shown = self.service.get_execution_task(task.task_id)
        self.assertEqual(state, shown["state"])
        reasons, todo = [], [shown]
        while todo:
            item = todo.pop()
            if isinstance(item, dict):
                if "reason_model" in item:
                    reasons.append(item["error_code"])
                todo += item.values()
            elif isinstance(item, list):
                todo += item
        self.assertEqual({PRE_INTENT_BOUND_REASON}, set(reasons))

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
        self.assertEqual({SAME_CLAIM}, self.assert_released_once())
        self.assertEqual(sends, self.sends())
        self.assert_ended_by_the_bound()
        state = self.service.get_execution_task(task.task_id)["state"]
        self.assert_the_reason_shown(task, state)
        return state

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

    async def test_which_rows_are_waited_for(self):
        """Only a live row of exactly this attempt; every other set is judged."""

        _task, *child = await self.one_step()
        self.stopped_at_the_bound(*child)
        self.writer.claim()
        record, row = self.record(), self.rows()[0]
        end = datetime.fromisoformat(row.lease_expires_at)

        def waits(record=record, row=row, now=end - timedelta(seconds=1)):
            return self.runtime._waits_after_the_bound(
                self.declaration, record, row, now=now)

        self.assertTrue(waits())
        self.assertFalse(waits(now=end))
        # Any owner of this attempt: each claim of it may be another process.
        self.assertTrue(waits(row=replace(row, owner_id="made-up-owner")))
        for part in ("task_id", "plan_id", "operation_id", "attempt_id"):
            with self.subTest(part):
                self.assertFalse(waits(row=replace(row, **{part: "made-up"})))
        self.assertFalse(waits(row=replace(row, conflict_hold=True)))
        events = [*record.events[:-1],
                  {**record.events[-1], "diagnostic_codes": ["made_up"]}]
        self.assertFalse(waits(record=replace(record, events=events)))
        self.assertFalse(waits(record=replace(record, dispatch_intent={"a": 1})))
        self.assertFalse(waits(record=replace(record, terminal=False)))


class _EndedAtTheBound(_UnrecordedRow):
    async def ended(self, step=None):
        """The end is stored, both leases are over, nothing is released yet."""

        self.task, *child = await (step or self.one_step)()
        self.stopped_at_the_bound(*child)
        self.writer.claim()
        self.assert_ended_by_the_bound()
        self.instant = self.writer.now + timedelta(seconds=2 * LEASE)
        self._restart_runtime()

    async def again(self):
        await self.asyncTearDown()
        await self.asyncSetUp()

    def edit(self, change):
        def mutate(state):
            own = [i for i in state["records"] if i.task_id == self.child_id]
            rest = [i for i in state["records"] if i.task_id != self.child_id]
            state["records"] = sorted(
                rest + change(own), key=lambda item: item.key.encode())
            return None, True

        self.runtime.locks._transact(mutate)


class IncompleteSetTests(_EndedAtTheBound):
    """R814-C03: the end at the bound is no proof about the rows."""

    async def assert_kept(self):
        rows, record = self.rows(), self.record().to_dict()
        self.assertGreater(len(rows), 1)
        for _ in range(4):
            await self.runtime.recover_once("periodic")
            self.instant += 12 * PASS
        self.assertEqual(rows, self.rows())
        self.assertEqual(record, self.record().to_dict())
        self.assertEqual([], self.sends())
        self.assertGreater(self.runtime.health()["recovery_failures"], 0)
        self.assertFalse(self.runtime.readiness_state()["execution_ready"])

    async def test_the_change_is_still_open(self):
        await self.ended()
        with patch.object(self.runtime, "_project",
                          side_effect=RuntimeError("synthetic stop")):
            await self.assert_kept()
        # Once the change itself has ended, the same rows go.
        for _ in range(4):
            await self.runtime.recover_once("periodic")
            self.instant += 12 * PASS
        self.assert_released_once()
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    async def test_other_sets(self):
        def renewed(item):
            def later(value):
                return (datetime.fromisoformat(value) + PASS).isoformat()

            return replace(item, last_renewed_at=later(item.last_renewed_at),
                           lease_expires_at=later(item.lease_expires_at))

        changes = {
            "one row missing": lambda rows: rows[1:],
            "two owners": lambda rows: [
                replace(rows[0], owner_id="made-up-owner"), *rows[1:]],
            "one renewed row": lambda rows: [renewed(rows[0]), *rows[1:]],
        }
        for case, change in changes.items():
            with self.subTest(case):
                await self.again()
                await self.ended()
                before = self.rows()
                self.edit(change)
                self.assertNotEqual(before, self.rows())
                await self.assert_kept()
                item, = [i for i in self.runtime.reconciliation_items()
                         if i["child_id"] == self.child_id]
                self.assertEqual("ownership_proof_unavailable",
                                 item["lock_recovery"]["last_failure_category"])

    async def test_a_hold_release_authority(self):
        await self.ended()
        children = self.runtime.children
        original, settle = children._raw_envelope, children.settle_unrecorded_locks
        asked = []

        def authority(child_id):
            envelope = copy.deepcopy(original(child_id))
            envelope["runtime"]["hold_release_authority"] = {"made": "up"}
            return envelope

        def settled(*args, **kwargs):
            asked.append(1)
            with patch.object(children, "_raw_envelope", authority):
                return settle(*args, **kwargs)

        with patch.object(children, "settle_unrecorded_locks", settled):
            await self.assert_kept()
        self.assertTrue(asked)


class IncompleteSetNoTokensTests(IncompleteSetTests):
    earlier_tokens = False


class CompleteSetTests(_EndedAtTheBound):
    """The rows of one whole acquisition go, with one event, exactly once."""

    async def passes(self, count=4):
        for _ in range(count):
            await self.runtime.recover_once("periodic")
            self.instant += 12 * PASS

    async def test_after_a_stop_between_the_event_and_the_release(self):
        await self.ended()
        rows = self.rows()

        def loss(stage):
            if stage == "after_unrecorded_token_binding_before_release":
                raise SystemExit("synthetic")

        self.runtime.locks._fault_hook = loss
        with self.assertRaises(SystemExit):
            await self.passes()
        self.assertEqual(rows, self.rows())
        self.assertEqual(1, len(self.releases()))
        self._restart_runtime()
        await self.passes()
        self.assertEqual({SAME_CLAIM}, self.assert_released_once())
        self.assert_the_reason_shown(self.task, "failed_pre_dispatch")

    async def test_after_failed_lock_writes(self):
        await self.ended()
        rows, failed = self.rows(), []

        def fails(*_args, **_kwargs):
            failed.append(1)
            raise LockStorageError("synthetic")

        with patch.object(self.runtime.locks, "_write_state", fails):
            for _ in range(MAX_EXECUTION_EVENTS + 2):
                with suppress(LockStorageError):
                    await self.runtime.recover_once("periodic")
                self.instant += 12 * PASS
        self.assertGreater(len(failed), MAX_EXECUTION_EVENTS)
        self.assertEqual(rows, self.rows())
        self.assertEqual(1, len(self.releases()))
        await self.passes()
        self.assertEqual({SAME_CLAIM}, self.assert_released_once())
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    async def test_rows_of_an_earlier_claim(self):
        """The process that ended the change is not the one that took them."""

        self.differs = {"owner_id": "made-up-earlier-process"}
        await self.ended()
        await self.passes()
        self.assertEqual({OTHER_CLAIM}, self.assert_released_once())
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])


class CompleteSetNoTokensTests(CompleteSetTests):
    earlier_tokens = False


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
