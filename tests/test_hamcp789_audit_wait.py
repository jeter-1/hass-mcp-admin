"""HAMCP-789 (R1): a full record waits for the audit log and then settles.

Rule 3 (D128b): never lose an audit entry. When a full record must drop events
and the audit log does not have them yet, each exit first writes the owed
events to the log once. If the log still refuses, or fails in any way, the exit
is refused and nothing has changed: no event, no lock, no cleanup. With no
audit log, or with auditing disabled, nothing is owed and it settles at once.
"""

from __future__ import annotations

import ast
import copy
from dataclasses import replace
from datetime import timedelta
from functools import partial
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from tests import test_f3_orphan_child_recovery as orphan
from tests import test_f3_tokenless_lock_recovery as tokenless
from tests import test_hamcp789_beta24_full_records as shipped
from tests import test_hamcp789_event_bound_settle as bound

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3 import executor
from ha_mcp_engineering.f3.models import (
    MAX_EXECUTION_EVENTS,
    ExecutionIdentity,
    LockOwner,
)
from ha_mcp_engineering.f3.persistence import (
    PRE_INTENT_BOUND_REASON,
    PRE_INTENT_SETTLE_BOUND,
    RECOVERY_SETTLE_BOUND,
    RECORD_AUDIT_PENDING_REASON,
    ExecutionRecordCorrupt,
    ExecutionStorageError,
    record_audit_pending,
)
from ha_mcp_engineering.f3_runtime.runtime import (
    TERMINAL_PARENT_CLEANUP_PENDING,
)
from scripts import generate_hamcp789_beta24_full_record_fixture as generator

HASH = "a" * 64


def refuse(_entries, **_kwargs):
    return 0


def fail(_entries, **_kwargs):
    raise RuntimeError("synthetic audit fault")


class _Full(bound._FullRecords):
    """A child with exactly 128 events and nothing delivered yet."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.full(MAX_EXECUTION_EVENTS)

    def full(self, length):
        stored, self.now, self.generation, self.identity = self.snapshots[length]
        self.path.write_bytes(stored)
        self.assertEqual(0, self.cursor())

    def cursor(self):
        return self.runtime.children.runtime(self.child_id)["audited_event_count"]

    def child(self):
        return self.runtime.children.get(self.child_id)

    def fence(self):
        return {
            "owner_id": self.identity.owner_id,
            "claim_generation": self.generation,
            "now": self.now,
        }

    def exits(self):
        """Every way a record without an intent can end, with its outcome."""

        children, child_id = self.runtime.children, self.child_id
        late = self.now + bound.LEASE

        def next_claim():
            self.now = late
            return self.claim()

        return {
            "next claim": (next_claim, "failed_pre_dispatch"),
            "expiry": (
                lambda: children.terminalize_expired_claim_pre_dispatch(
                    child_id, expected_claim_generation=self.generation,
                    diagnostic_codes=("plan_expired",), now=late,
                ),
                "preflight_rejected",
            ),
            "cancel": (
                lambda: children.cancel(
                    child_id, now=late,
                    diagnostic_codes=("terminal_zero_dispatch_parent",),
                    expected_claim_generation=self.generation,
                    require_expired_claim=True,
                ),
                "cancelled_pre_dispatch",
            ),
            "failed lock acquisition": (
                lambda: children.fail_lock_acquisition(
                    child_id, cleanup=lambda: self.cleaned.append(True),
                    **self.fence(),
                ),
                "failed_pre_dispatch",
            ),
            "executor refusal": (
                lambda: children.terminalize_pre_dispatch(
                    child_id, outcome="lock_conflict",
                    diagnostic_codes=("lock_conflict",), **self.fence(),
                ),
                "lock_conflict",
            ),
            "no change needed": (
                lambda: children.terminalize_verified_no_dispatch(
                    child_id, resulting_state_fingerprint=HASH,
                    evidence_hash=HASH, diagnostic_codes=(), **self.fence(),
                ),
                "succeeded_verified",
            ),
        }

    def each_exit(self):
        for name in self.exits():
            with self.subTest(name):
                self.full(MAX_EXECUTION_EVENTS)
                self.cleaned = []
                yield name, *self.exits()[name]


class ExitWaitTests(_Full):
    async def test_a_refusing_log_changes_nothing(self):
        for sink in (refuse, fail):
            for _name, leave, _outcome in self.each_exit():
                before, rows = self.path.read_bytes(), self.runtime.locks.records()
                with patch.object(self.service.audit, "write_batch", sink):
                    with self.assertRaises(ExecutionStorageError) as refused:
                        leave()
                self.assertTrue(record_audit_pending(refused.exception))
                self.assertEqual(before, self.path.read_bytes())
                self.assertEqual(rows, self.runtime.locks.records())
                self.assertEqual([], self.cleaned)

    async def test_an_accepting_log_gets_every_event_once(self):
        for name, leave, outcome in self.each_exit():
            owed, batches = self.child().events, []
            write = self.service.audit.write_batch

            def counted(entries, **kwargs):
                batches.append(tuple(entries))
                return write(batches[-1], **kwargs)

            with patch.object(self.service.audit, "write_batch", counted):
                leave()
            self.assert_settled(outcome)
            # The failed acquisition also reports its own cleanup, as before.
            cleanup = [1] * (name == "failed lock acquisition")
            self.assertEqual(
                [len(owed), *cleanup], [len(batch) for batch in batches])
            self.assertEqual([True] * len(cleanup), self.cleaned)
            # Everything delivered stays counted, less what was then dropped.
            record = self.child()
            new = 2 if name == "failed lock acquisition" else 1
            self.assertEqual(len(record.events) - new, self.cursor())

    async def test_nothing_is_owed_without_an_audit_log(self):
        for how in ("none", "disabled"):
            for _name, leave, outcome in self.each_exit():
                audit = self.service.audit
                try:
                    if how == "none":
                        self.service.audit = None
                    else:
                        audit.enabled = False
                    leave()
                finally:
                    self.service.audit, audit.enabled = audit, True
                self.assert_settled(outcome)

    async def test_a_store_without_a_flush_counts_only_the_stored_cursor(self):
        children = self.runtime.children
        for _name, leave, _outcome in self.each_exit():
            before = self.path.read_bytes()
            with patch.object(children, "audit_flush", None):
                with self.assertRaises(ExecutionStorageError):
                    leave()
            self.assertEqual(before, self.path.read_bytes())

    async def test_a_flush_in_doubt_ends_the_step(self):
        """Only a flush that says True lets the refused step run again."""

        for name, flush in {
            "refused": lambda _child: False,
            "no answer": lambda _child: None,
            "fault": Mock(side_effect=RuntimeError("synthetic")),
        }.items():
            with self.subTest(name):
                step = Mock(side_effect=ExecutionStorageError(
                    RECORD_AUDIT_PENDING_REASON))
                self.runtime.children.audit_flush = flush
                with self.assertRaises(ExecutionStorageError) as error:
                    self.runtime.children._with_audit_flush(self.child_id, step)
                self.assertTrue(record_audit_pending(error.exception))
                self.assertEqual(1, step.call_count)

    async def test_a_record_below_the_bound_never_asks_the_log(self):
        with patch.object(self.runtime.children, "audit_flush", self.fail):
            self.full(120)
            self.cleaned = []
            self.exits()["cancel"][0]()
        self.assert_settled("cancelled_pre_dispatch")


class CursorTests(_Full):
    """The cursor moves with a trim in the same write, and never by doubt."""

    def set_cursor(self, value):
        envelope = json.loads(self.path.read_text(encoding="utf-8"))
        envelope["runtime"]["audited_event_count"] = value
        self.path.write_text(
            json.dumps(envelope, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

    def cancel(self):
        self.cleaned = []
        return self.exits()["cancel"][0]()

    async def test_only_dropped_events_before_the_cursor_move_it(self):
        self.set_cursor(20)
        with patch.object(self.runtime.children, "audit_flush", self.fail):
            self.assertTrue(self.cancel())
        self.assertEqual(MAX_EXECUTION_EVENTS, len(self.child().events) + 2)
        self.assertEqual(20 - 3, self.cursor())

    async def test_a_cursor_past_the_history_is_refused(self):
        with patch.object(self.runtime.children, "_raw_envelope", self.skewed()):
            before = self.path.read_bytes()
            with self.assertRaises(ExecutionRecordCorrupt):
                self.cancel()
        self.assertEqual(before, self.path.read_bytes())

    def skewed(self):
        inner = self.runtime.children._raw_envelope

        def read(child_id):
            envelope = inner(child_id)
            envelope["runtime"]["audited_event_count"] = MAX_EXECUTION_EVENTS + 1
            return envelope

        return read

    async def test_a_rewritten_history_is_refused(self):
        def rewrite(record):
            record.events[2]["diagnostic_codes"] = ["made_up_other"]

        before = self.path.read_bytes()
        with self.assertRaises(ExecutionRecordCorrupt):
            self.runtime.children.mutate_claimed(
                self.child_id, owner_id=self.identity.owner_id,
                claim_generation=self.generation, mutator=rewrite,
            )
        self.assertEqual(before, self.path.read_bytes())

    async def test_a_completion_counts_only_for_the_delivered_events(self):
        children = self.runtime.children
        events = self.child().events
        self.assertTrue(children.advance_audit_cursor(self.child_id, events, 50))
        self.assertTrue(children.advance_audit_cursor(self.child_id, events, 30))
        self.assertEqual(50, self.cursor())
        other = json.loads(json.dumps(events))
        other[59]["occurred_at"] = other[0]["occurred_at"]
        self.assertFalse(children.advance_audit_cursor(self.child_id, other, 60))
        self.assertFalse(
            children.advance_audit_cursor(self.child_id, events * 2, len(events) + 1)
        )
        self.assertEqual(50, self.cursor())
        self.assertTrue(children.advance_audit_cursor(self.child_id, other, 59))
        self.assertEqual(59, self.cursor())


class NoValidTrimTests(_Full):
    async def test_a_delivered_record_with_nothing_to_drop_fails_closed(self):
        """Everything was delivered; the append then fails as it always did."""

        self.assertTrue(self.runtime._flush_child_audit(self.child_id))
        before = self.path.read_bytes()
        for _name, leave, _outcome in self.each_exit():
            self.path.write_bytes(before)
            with patch(
                "ha_mcp_engineering.f3_runtime.repository.trim_plan",
                lambda *_args: None,
            ):
                with self.assertRaises((ValueError, ExecutionStorageError)) as error:
                    leave()
            self.assertFalse(record_audit_pending(error.exception))
            self.assertEqual(before, self.path.read_bytes())


class UnrecordedLockTests(tokenless.TokenlessRuntimeTests):
    """The last writer: locks bound to a full record that already ended."""

    async def full(self):
        """A record cancelled at 128 events beside its unrecorded locks."""

        created = await self.create_automation_plan()
        await self.approve(created)
        plan = self.service._load(created["plan_id"])
        task, prepared, complete = await self.runtime._initialize(
            plan, created["plan_hash"])
        task = self.runtime._enter_public_preflight(task)
        declaration = self.runtime.children.declarations_for_task(task.task_id)[0]
        children = self.runtime.children
        identity = ExecutionIdentity(
            declaration["child_id"], declaration["plan_id"],
            declaration["attempt_id"], declaration["request_id"], "synthetic-owner")
        children.settles_at_event_bound = False
        for _ in range(MAX_EXECUTION_EVENTS - 1):
            self.instant += generator.PASS_INTERVAL
            children.claim(identity=identity, prepared=prepared[0],
                           timing=tokenless.EXECUTION_TIMING, now=self.instant)
        self.runtime.locks.acquire_once(
            complete,
            owner=LockOwner(identity.owner_id, identity.task_id, identity.plan_id,
                            prepared[0].operation, identity.attempt_id),
            timing=tokenless.LOCK_TIMING, now=self.instant)
        children.cancel(identity.task_id, now=self.instant)
        del children.settles_at_event_bound
        with patch.object(self.service.audit, "write_batch", refuse):
            self.runtime._project(plan, task)
        self.instant += generator.PASS_INTERVAL
        record = children.get(identity.task_id)
        self.assertEqual((MAX_EXECUTION_EVENTS, True, []),
                         (len(record.events), record.terminal, record.lock_tokens))
        self.assertEqual(
            0, children.runtime(identity.task_id)["audited_event_count"])
        return children, identity.task_id

    async def test_a_full_record_waits_then_binds_its_locks(self):
        children, child_id = await self.full()
        stored, rows = children.get(child_id).to_dict(), self.runtime.locks.records()
        self.assertTrue(rows)
        with patch.object(self.service.audit, "write_batch", refuse):
            for _ in range(3):
                self.instant += generator.PASS_INTERVAL
                await self.runtime.recover_once("periodic")
                self.assertEqual(stored, children.get(child_id).to_dict())
                self.assertEqual(rows, self.runtime.locks.records())
                # The wait is not a fault: it is not counted as a failure and
                # does not stop other changes.
                self.assertEqual(0, self.runtime.health()["recovery_failures"])
                self.assertTrue(self.runtime.readiness_state()["execution_ready"])
                self.assertEqual(
                    RECORD_AUDIT_PENDING_REASON,
                    children.runtime(child_id)["reconciliation_result"])
        self.instant += timedelta(seconds=600)
        await self.runtime.recover_once("periodic")
        record = children.get(child_id)
        self.assertEqual((), self.runtime.locks.records())
        self.assertEqual(len(rows), len(record.lock_tokens))
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        self.assertEqual(("cancelled_pre_dispatch", 0),
                         (record.normalized_outcome, record.dispatch_count))


    async def stopped_at_the_bound(self, minutes):
        """A stop between taking the locks and recording them, at the bound."""

        create = partial(
            self.service.create_configuration_plan, expiration_minutes=minutes)
        with patch.object(self.service, "create_configuration_plan", create):
            created = await self.create_automation_plan()
        await self.approve(created)
        plan = self.service._load(created["plan_id"])
        task, prepared, complete = await self.runtime._initialize(
            plan, created["plan_hash"])
        task = self.runtime._enter_public_preflight(task)
        declaration = self.runtime.children.declarations_for_task(task.task_id)[0]
        children, child_id = self.runtime.children, declaration["child_id"]
        identity = ExecutionIdentity(
            child_id, declaration["plan_id"], declaration["attempt_id"],
            declaration["request_id"], "synthetic-owner")
        for _ in range(PRE_INTENT_SETTLE_BOUND):
            self.instant += generator.PASS_INTERVAL
            children.claim(identity=identity, prepared=prepared[0],
                           timing=tokenless.EXECUTION_TIMING, now=self.instant)
        self.runtime.locks.acquire_once(
            complete,
            owner=LockOwner(child_id, child_id, identity.plan_id,
                            prepared[0].operation, identity.attempt_id),
            timing=tokenless.LOCK_TIMING, now=self.instant)
        record = children.get(child_id)
        self.assertEqual((PRE_INTENT_SETTLE_BOUND, False, []),
                         (len(record.events), record.terminal, record.lock_tokens))
        self.assertTrue(self.runtime.locks.records())
        self.instant += generator.PASS_INTERVAL
        await self.runtime.recover_once("periodic")
        self.assertTrue(children.get(child_id).terminal)
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        # The change itself ends with that pass; the next one frees its rows.
        self.instant += timedelta(seconds=30)
        await self.runtime.recover_once("periodic")
        record = children.get(child_id)
        self.assertEqual((), self.runtime.locks.records())
        self.assertEqual(0, record.dispatch_count)
        return record.normalized_outcome, [
            event["diagnostic_codes"] for event in record.events[-2:]]

    async def test_the_bound_also_releases_a_lock_it_never_recorded(self):
        # The plan can still be sent, so the bound is what ends the change.
        outcome, codes = await self.stopped_at_the_bound(1440)
        self.assertEqual("failed_pre_dispatch", outcome)
        self.assertIn(PRE_INTENT_BOUND_REASON, codes[0])
        # Then its rows, taken by another owner than the last claim's.
        self.assertIn("unrecorded_locks_of_another_claim", codes[1])

    async def test_an_expired_plan_ends_before_the_bound(self):
        # R814-A2: the expiry rule also ends a step with unrecorded rows, and
        # it runs before another claim could meet the bound.
        outcome, codes = await self.stopped_at_the_bound(120)
        self.assertEqual("preflight_rejected", outcome)
        self.assertIn("plan_expired", codes[0])
        # Then its rows, taken by another owner than the last claim's.
        self.assertIn("unrecorded_locks_of_another_claim", codes[1])


# Only this class's own test, not the ones it inherits.
for _name in dir(tokenless.TokenlessRuntimeTests):
    if _name.startswith("test_"):
        setattr(UnrecordedLockTests, _name, None)


class TwoErrorsTests(bound._OrphanFixture):
    """A pass that meets two errors waits only when both are the audit wait."""

    async def pass_with(self, first, late):
        _task, declaration = await self._preintent_active_child("two-errors")
        child_id = declaration["child_id"]
        record = self.runtime.children.get(child_id)
        now = self.service.now()
        before = self.runtime._sweep_failures
        with patch.object(self.service, "now", lambda: now), \
                patch.object(self.runtime, "_load_prepared",
                             side_effect=first) as load, \
                patch.object(self.runtime, "_terminate_expired_pre_intent",
                             side_effect=late) as terminate:
            await self.runtime._recover_active_candidates(
                ((declaration, record),),
                now=now, sweep_started=0.0, transition_limit=1,
                recovery_mode="pre_intent", monotonic=lambda: 0.0)
        self.assertEqual((1, 1), (load.call_count, terminate.call_count))
        return (
            self.runtime.children.runtime(child_id)["reconciliation_result"],
            self.runtime._sweep_failures - before,
            "recovery_child:" + child_id in self.runtime._readiness_faults,
        )

    async def test_a_fault_before_the_audit_wait_is_recorded(self):
        self.assertEqual(
            ("bounded_retry", 1, True),
            await self.pass_with(
                RuntimeError("synthetic"),
                ExecutionStorageError(RECORD_AUDIT_PENDING_REASON)))

    async def test_a_fault_after_the_audit_wait_is_recorded(self):
        self.assertEqual(
            ("bounded_retry", 1, True),
            await self.pass_with(
                ExecutionStorageError(RECORD_AUDIT_PENDING_REASON),
                RuntimeError("synthetic")))

    async def test_two_audit_waits_only_wait(self):
        wait = ExecutionStorageError(RECORD_AUDIT_PENDING_REASON)
        self.assertEqual(
            (RECORD_AUDIT_PENDING_REASON, 0, False),
            await self.pass_with(wait, wait))


class LaterStepTests(bound._OrphanFixture):
    """C1: a later step stops after an earlier one was already done."""

    async def test_the_change_goes_to_manual_review(self):
        plan, task, declarations, prepared, requests = (
            await self._initialized_hvac_sequence()
        )
        await self._complete_sequence_child(
            plan=plan, task=task, declaration=declarations[0],
            operation=prepared[0], requests=requests,
        )
        self.runtime._project(plan, task)
        writer = generator._Writer(orphan, self, declarations[1])
        writer.now = self.service.now()
        for _ in range(PRE_INTENT_SETTLE_BOUND + 1):
            writer.claim()
        record = self.runtime.children.get(declarations[1]["child_id"])
        self.assertEqual("failed_pre_dispatch", record.normalized_outcome)
        self.assertIn(PRE_INTENT_BOUND_REASON, record.events[-1]["diagnostic_codes"])
        sends = [item for item in self.gateway.calls if item[0] == "write"]
        for _ in range(4):
            await self.runtime.recover_once("periodic")
        public = self.service.get_execution_task(task.task_id)
        self.assertEqual("manual_review_required", public["state"])
        self.assertEqual(
            sends, [item for item in self.gateway.calls if item[0] == "write"])
        first = self.runtime.children.get(declarations[0]["child_id"])
        self.assertEqual(("succeeded_verified", 1),
                         (first.normalized_outcome, first.dispatch_count))
        third = self.runtime.children.get(declarations[2]["child_id"])
        self.assertTrue(third is None or third.dispatch_count == 0)


class ApplyWaitTests(bound._OrphanFixture):
    async def test_an_apply_gets_a_retryable_refusal(self):
        created = await self.create_automation_plan()
        await self.approve(created)
        waiting = ExecutionStorageError(RECORD_AUDIT_PENDING_REASON)
        with patch.object(self.runtime.children, "claim", side_effect=waiting):
            with self.assertRaises(GovernanceError) as refused:
                await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(ErrorCode.CHANGE_IN_PROGRESS, refused.exception.code)
        self.assertTrue(refused.exception.retryable)
        self.assertEqual(
            RECORD_AUDIT_PENDING_REASON, refused.exception.details["reason"])
        self.assertEqual([], [i for i in self.gateway.calls if i[0] == "write"])
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])


class NothingToDropTests(bound._OrphanFixture):
    """A sent record at 128 events with no bookkeeping to drop.

    No shipped path is known to write it. Reads stop at 32 observations and 32
    verifications, and the runtime refuses to cancel a sent change before it
    asks this store. The test fills one by hand. As before this change, no
    further event fits (rule 7): it loses nothing and is never called unsent.
    """

    async def test_it_keeps_its_history_and_never_ends_unsent(self):
        _task, declaration = await self._preintent_active_child("sent")
        child_id, children = declaration["child_id"], self.runtime.children
        writer = generator._Writer(orphan, self, declaration)
        for step in (writer.claim, writer.lock, writer.preflight):
            step()
        children.commit_dispatch_intent(
            child_id, request_id=declaration["request_id"],
            provider_operation="synthetic", provider_arguments_hash=HASH,
            timing=bound.TIMING, **writer._fence())
        children.settles_at_event_bound = False
        while len(children.get(child_id).events) < MAX_EXECUTION_EVENTS:
            children.cancel(child_id, now=writer.now)
        del children.settles_at_event_bound
        events = children.get(child_id).events
        writer.now += generator.PASS_INTERVAL
        claim = children.claim(
            identity=writer.identity, prepared=orphan._PreparedStub(declaration),
            timing=bound.TIMING, now=writer.now, recovery_containment=True)
        writer.generation = claim.claim_generation
        with self.assertRaises((ExecutionStorageError, ValueError)) as refused:
            children.record_verification(
                child_id, outcome="manual_review_required", terminal=True,
                **writer._fence())
        self.assertFalse(record_audit_pending(refused.exception))
        record = children.get(child_id)
        self.assertEqual(events, record.events)
        self.assertEqual((1, False, None), (
            record.dispatch_count, record.terminal, record.normalized_outcome))
        self.assertIsNotNone(record.dispatch_intent)


    async def test_refused_cancels_leave_room_for_the_settlement(self):
        """A sent record: refused cancels stop adding events at 120."""

        _task, declaration = await self._preintent_active_child("sent")
        child_id, children = declaration["child_id"], self.runtime.children
        writer = generator._Writer(orphan, self, declaration)
        for step in (writer.claim, writer.lock, writer.preflight):
            step()
        children.commit_dispatch_intent(
            child_id, request_id=declaration["request_id"],
            provider_operation="synthetic", provider_arguments_hash=HASH,
            timing=bound.TIMING, **writer._fence())
        for _ in range(MAX_EXECUTION_EVENTS + 5):
            self.assertFalse(children.cancel(child_id, now=writer.now))
        record = children.get(child_id)
        self.assertEqual(RECOVERY_SETTLE_BOUND, len(record.events))
        self.assertEqual((1, False), (record.dispatch_count, record.terminal))


class BoundNumberTests(bound._OrphanFixture):
    """The bound is derived from what the writers really append."""

    # Every step of the shared executor that can write to the record.
    WRITERS = {
        "claim", "record_locks", "record_preflight", "commit_dispatch_intent",
        "record_dispatch_result", "record_observation", "record_verification",
        "yield_claim", "replace_recovery_locks", "record_pre_intent_retry",
        "terminalize_pre_dispatch", "terminalize_verified_no_dispatch",
        "fail_lock_acquisition", "cancel",
    }

    def test_the_executor_has_no_other_writer(self):
        """A new one must be added to the longest passes below."""

        source = Path(executor.__file__).read_text(encoding="utf-8")
        called = {
            node.func.attr
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "execution_repository"
        }
        self.assertEqual(self.WRITERS, called - {"get"})

    async def test_one_more_pass_and_its_recovery_fit(self):
        """The longest pass that sends, then the longest one that only reads."""

        _task, declaration = await self._preintent_active_child("numbers")
        child_id, children = declaration["child_id"], self.runtime.children
        writer = generator._Writer(orphan, self, declaration)
        contained = {"recovery_containment": True}

        def intent():
            children.commit_dispatch_intent(
                child_id, request_id=declaration["request_id"],
                provider_operation="synthetic", provider_arguments_hash=HASH,
                timing=bound.TIMING, **writer._fence(),
            )

        def result():
            children.record_dispatch_result(
                child_id, outcome="observing", provider_response_received=True,
                **writer._fence(),
            )

        def observe():
            children.record_observation(
                child_id, outcome="observing", **writer._fence())

        def verify():
            children.record_verification(
                child_id, outcome="observing", terminal=False, **writer._fence())

        def give_back():
            children.yield_claim(child_id, **writer._fence(), **contained)

        def review():
            children.record_verification(
                child_id, outcome="manual_review_required", terminal=True,
                **writer._fence())

        def reclaim():
            writer.now += generator.PASS_INTERVAL
            writer.identity = replace(writer.identity, owner_id="runtime-reader")
            writer.generation = children.claim(
                identity=writer.identity, prepared=orphan._PreparedStub(declaration),
                timing=bound.TIMING, now=writer.now, **contained,
            ).claim_generation

        def take_over():
            handle = replace(writer.handle, owner=replace(
                writer.handle.owner, owner_id=writer.identity.owner_id))
            children.replace_recovery_locks(
                child_id, handle=handle, **writer._fence(), **contained)

        def added(*steps):
            before = len(children.get(child_id).events)
            for step in steps:
                step()
            return len(children.get(child_id).events) - before

        writer.claim()
        sending = added(
            writer.claim, writer.lock, writer.preflight, intent, result, observe,
            verify, give_back,
        )
        reading = added(reclaim, take_over, observe, verify, review)
        self.assertEqual((8, 5), (sending, reading))
        self.assertTrue(children.get(child_id).terminal)
        # The last length at which a claim still tries again.
        last = PRE_INTENT_SETTLE_BOUND - 1
        self.assertLess(last + sending, RECOVERY_SETTLE_BOUND)
        self.assertLessEqual(last + sending + reading, MAX_EXECUTION_EVENTS)

    async def test_the_bound_itself(self):
        """One below it a claim still tries; at it the child ends unsent."""

        _task, declaration = await self._preintent_active_child("numbers")
        writer = generator._Writer(orphan, self, declaration)
        children = self.runtime.children
        for length in range(1, PRE_INTENT_SETTLE_BOUND + 1):
            writer.claim()
            record = children.get(declaration["child_id"])
            self.assertEqual((length, False), (len(record.events), record.terminal))
        writer.claim()
        record = children.get(declaration["child_id"])
        self.assertTrue(record.terminal)
        self.assertEqual("failed_pre_dispatch", record.normalized_outcome)
        self.assertIn(PRE_INTENT_BOUND_REASON, record.events[-1]["diagnostic_codes"])


class SweepTests(shipped.ShippedFullRecordTests):
    """The same through recovery itself, on records written by beta.24."""

    test_current_code_reads_the_records_unchanged = None
    test_pre_intent_record_settles_without_a_send = None
    test_post_intent_record_settles_and_keeps_its_intent = None

    def writes(self, harness):
        return [call for call in harness.gateway.calls if call[0] == "write"]

    async def once(self, harness, trigger="periodic"):
        self.now += timedelta(seconds=305)
        await harness.runtime.recover_once(trigger)

    async def test_no_log_and_a_disabled_log_settle_both_kinds(self):
        for kind in shipped.KINDS:
            for how in ("none", "disabled"):
                with self.subTest(kind=kind, how=how):
                    harness = await self.reopen(kind)
                    if how == "none":
                        harness.service.audit = None
                    else:
                        harness.service.audit.enabled = False
                    await self.sweep(harness)
                    record = self.child(harness)
                    self.assertTrue(record.terminal)
                    self.assertEqual(self.facts["dispatch_count"], record.dispatch_count)
                    self.assertEqual([], self.writes(harness))

    async def test_health_counts_the_wait_and_new_changes_stay_possible(self):
        harness = await self.reopen("pre_intent_full")
        with patch.object(harness.service.audit, "write_batch", refuse):
            await self.once(harness, "startup")
            for _ in range(3):
                await self.once(harness)
                self.assertEqual(1, harness.runtime.health()["audit_blocked_count"])
                self.assertEqual(0, harness.runtime.health()["recovery_failures"])
                self.assertTrue(harness.runtime.readiness_state()["execution_ready"])
            runtime = harness.runtime.children.runtime(self.facts["child_id"])
            self.assertEqual(
                RECORD_AUDIT_PENDING_REASON, runtime["reconciliation_result"]
            )
            self.assertIsNotNone(runtime["next_eligible_at"])
        for _ in range(3):
            await self.once(harness)
        self.assertEqual(0, harness.runtime.health()["audit_blocked_count"])
        self.assertEqual("failed_pre_dispatch", self.child(harness).normalized_outcome)
        self.assertEqual([], self.writes(harness))

    async def test_health_also_counts_a_wait_under_a_finished_task(self):
        """R814-06: the cleanup marker stays, and the wait is still counted."""

        harness = await self.reopen("post_intent_full")
        task = harness.service.task_repository.get(self.facts["task_id"])
        harness.service._manual_review_task(task, "synthetic_terminal_parent", None)
        self.now += timedelta(days=2)
        with patch.object(harness.service.audit, "write_batch", refuse):
            await self.once(harness, "startup")
            for _ in range(3):
                await self.once(harness)
                self.assertEqual(1, harness.runtime.health()["audit_blocked_count"])
                self.assertEqual(
                    1, (await harness.runtime.async_health())["audit_blocked_count"]
                )
            runtime = harness.runtime.children.runtime(self.facts["child_id"])
            self.assertEqual(
                TERMINAL_PARENT_CLEANUP_PENDING, runtime["reconciliation_result"]
            )
        for _ in range(3):
            await self.once(harness)
        self.assertTrue(self.child(harness).terminal)
        self.assertEqual(0, harness.runtime.health()["audit_blocked_count"])
        self.assertEqual([], self.writes(harness))

    async def test_the_cleanup_marker_alone_is_not_a_wait(self):
        """Counted only when full, with events the audit log does not have."""

        harness = await self.reopen("post_intent_full")
        child_id, runtime = self.facts["child_id"], harness.runtime
        record = runtime.children.get(child_id)
        envelope = {
            "declaration": runtime.children.declaration(child_id),
            "runtime": {
                **runtime.children.runtime(child_id),
                "reconciliation_result": TERMINAL_PARENT_CLEANUP_PENDING,
            },
        }
        full = len(record.events)
        self.assertEqual(MAX_EXECUTION_EVENTS, full)

        def count(events, audited, absent=False):
            waiting = copy.deepcopy(record)
            waiting.events = waiting.events[:events]
            envelope["runtime"]["audited_event_count"] = audited
            with patch.object(runtime.children, "audit_absent", lambda: absent):
                return runtime._unsettled_counts(
                    {
                        "materialized": [waiting],
                        "lock_records": (),
                        "envelopes": {child_id: envelope},
                    }
                )["audit_blocked_count"]

        self.assertEqual(1, count(full, 0))
        self.assertEqual(1, count(full, full - 1))
        self.assertEqual(0, count(full, full))
        self.assertEqual(0, count(full - 1, 0))
        # Without an audit log there is nothing to wait for.
        self.assertEqual(0, count(full, 0, absent=True))

    async def test_an_operator_cancel_waits_and_then_works(self):
        harness = await self.reopen("pre_intent_full")
        self.now += timedelta(seconds=305)
        task_id = self.facts["task_id"]
        before = self.child(harness).to_dict()
        with patch.object(harness.service.audit, "write_batch", refuse):
            with self.assertRaises(GovernanceError) as refused:
                await harness.runtime.cancel(harness.service._load_task(task_id))
        self.assertEqual(ErrorCode.CHANGE_IN_PROGRESS, refused.exception.code)
        self.assertTrue(refused.exception.retryable)
        self.assertEqual(
            RECORD_AUDIT_PENDING_REASON, refused.exception.details["reason"]
        )
        self.assertEqual(before, self.child(harness).to_dict())
        await harness.runtime.cancel(harness.service._load_task(task_id))
        self.assertEqual(
            "cancelled_pre_dispatch", self.child(harness).normalized_outcome
        )
        self.assertEqual([], self.writes(harness))

    async def test_a_stopped_change_needs_a_new_plan(self):
        """C1, one step: the owner is told, and the old plan stays used up."""

        harness = await self.reopen("pre_intent_full")
        await self.sweep(harness)
        record = self.child(harness)
        self.assertIn(PRE_INTENT_BOUND_REASON, record.events[-1]["diagnostic_codes"])
        task = harness.service.task_repository.get(self.facts["task_id"])
        self.assertEqual("failed_pre_dispatch", task.state.value)
        plan = harness.service._load(task.plan_id)
        self.assertEqual("failed", plan.status.value)
        self.assertIn(
            "create and approve a new plan",
            json.dumps(harness.service.get_execution_task(task.task_id)),
        )
        events = len(record.events)
        try:
            await harness.service.apply(plan.plan_id, harness.service.plan_hash(plan))
        except GovernanceError:
            pass
        self.assertEqual(events, len(self.child(harness).events))
        self.assertEqual([], self.writes(harness))


if __name__ == "__main__":
    unittest.main()
