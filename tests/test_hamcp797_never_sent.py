"""HAMCP-797 (item 13): a child that was never sent, its plan or task gone.

A child whose stored record proves that nothing was sent ends as
``cancelled_pre_dispatch``, and then its own exact locks are released. Locks
nobody can prove are left alone, counted, and never fail a start or a pass.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import shutil
import unittest
from unittest.mock import patch

from tests import test_hamcp797_missing_plan_passes as missing
from tests import test_hamcp797_missing_plan_undo as marked

from ha_mcp_engineering.f3.models import ExecutorTiming, parse_timestamp
from ha_mcp_engineering.f3_runtime import repository, runtime as runtime_module
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

PENDING = "terminal_obligations_pending"
UNDETERMINED = "undetermined_lock_count"
COLUMNS = ("plan", "task", "both")
CHILDREN = repository.ChildExecutionRepository


class _Stop(BaseException):
    pass


def stop_at(real, number):
    """Call ``real`` until the given call, which stops the process instead."""

    calls = [0]

    def call(*args, **options):
        calls[0] += 1
        if calls[0] == number:
            raise _Stop()
        return real(*args, **options)

    return call


class _NeverSent:
    """What both fixtures share: removing records, starts, and the outcome."""

    def remove(self, plan_id, task_id, column):
        if column in ("plan", "both"):
            (path,) = (self.root / "plans").rglob(f"{plan_id}.json")
            path.unlink()
        if column in ("task", "both"):
            self.service.task_repository._path(task_id).unlink()

    async def end_parent(self):
        with patch.object(
            self.service,
            "_f3_owns_post_dispatch_reconciliation",
            return_value=False,
        ):
            await self.service.reconcile_execution_tasks(trigger="periodic")

    def mine(self, child_id):
        return [
            item for item in self.runtime.locks.records() if item.task_id == child_id
        ]

    async def settle(self, plan_id, task_id, column):
        """Both waits have passed; a strict start, then two passes."""

        self.clock[0] += timedelta(days=2)
        if column in ("plan", "none"):
            await self.end_parent()
        self.remove(plan_id, task_id, column)
        sent = self.sent()
        await self.start()
        for _ in range(2):
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        self.assertEqual(sent, self.sent())

    def assert_ended(self, child_id, *, locks=0):
        child = self.runtime.children.get(child_id)
        self.assertTrue(child.terminal)
        self.assertEqual("cancelled_pre_dispatch", child.normalized_outcome)
        self.assertIsNone(child.dispatch_intent)
        self.assertEqual(0, child.dispatch_count)
        self.assertEqual(locks, len(self.mine(child_id)))
        self.assertFalse(any(item.conflict_hold for item in self.mine(child_id)))
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    def assert_counts(self, count):
        health = self.runtime.health()
        self.assertEqual(count, health.get(PENDING, 0))
        self.assertEqual(count, health.get(UNDETERMINED, 0))


class _OneStep(_NeverSent, missing._MissingPlan):
    def sent(self):
        return len(self.gateway.writes()) + self.helper.dispatch_count

    async def start(self):
        self._compose()
        await self.runtime.recover_once("startup")

    async def plan(self, kind):
        if kind == "helper":
            return await self._helper_plan()
        if kind == "script":
            plan = await self._script_plan()
            await self.approve(plan)
            return plan
        created = await self.create_automation_plan()
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"]
        )
        stored = self.service._load(undo["rollback_plan_id"])
        plan = {
            "plan_id": stored.plan_id,
            "plan_hash": self.service.plan_hash(stored),
        }
        await self.approve(plan)
        return plan

    async def stopped(self, kind, *, tokens=True):
        """Stop with the locks taken, before the intent or before the tokens."""

        plan = await self.plan(kind)
        sent = self.sent()
        name = "commit_dispatch_intent" if tokens else "record_locks"
        crash = stop_at(getattr(CHILDREN, name), 1)
        with (
            patch.object(CHILDREN, name, crash),
            patch.object(
                runtime_module._InverseAcquisitionRepository,
                "record_locks",
                crash if not tokens else CHILDREN.record_locks,
            ),
            self.assertRaises(_Stop),
        ):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        task_id = self.service.task_repository.get_for_plan(plan["plan_id"]).task_id
        (declaration,) = self.runtime.children.declarations_for_task(task_id)
        child_id = declaration["child_id"]
        child = self.runtime.children.get(child_id)
        self.assertFalse(child.terminal)
        self.assertIsNone(child.dispatch_intent)
        self.assertEqual(tokens, bool(child.lock_tokens))
        self.assertTrue(self.mine(child_id))
        self.assertEqual(sent, self.sent())
        return plan["plan_id"], task_id, child_id


class StoredTokenTests(_OneStep):
    """The locks and their tokens are stored: the child ends, all is released."""

    async def check(self, kind, column):
        plan_id, task_id, child_id = await self.stopped(kind)
        await self.settle(plan_id, task_id, column)
        self.assert_ended(child_id)
        self.assert_counts(0)
        if kind == "script":
            result, writes = await self._unrelated_apply()
            self.assertEqual("succeeded_verified", result["task_state"])
            self.assertEqual(1, writes)


class UnstoredTokenTests(_OneStep):
    """The locks were taken but their tokens never reached the record."""

    async def check(self, kind, column):
        plan_id, task_id, child_id = await self.stopped(kind, tokens=False)
        rows = len(self.mine(child_id))
        await self.settle(plan_id, task_id, column)
        # Today's own rule still settles contracts 1 and 2 while the task exists.
        released = column == "plan" and kind != "helper"
        self.assert_ended(child_id, locks=0 if released else rows)
        self.assert_counts(0 if released else 1)
        if kind == "script":
            result, writes = await self._unrelated_apply()
            if released:
                self.assertEqual("succeeded_verified", result["task_state"])
            else:
                self._assert_blocked(result, writes)


class ControlTests(_OneStep):
    async def test_with_plan_and_task_present_it_ends_and_is_released(self):
        plan_id, task_id, child_id = await self.stopped("script")
        await self.settle(plan_id, task_id, "none")
        self.assert_ended(child_id)
        self.assert_counts(0)


class GuardTests(_OneStep):
    async def gone(self, *, seconds=230):
        plan_id, task_id, child_id = await self.stopped("script")
        self.remove(plan_id, task_id, "both")
        self.clock[0] += timedelta(seconds=seconds)
        return child_id

    async def later(self):
        self.clock[0] += timedelta(seconds=301)
        await self.runtime.recover_once("periodic")

    async def test_nothing_ends_while_the_claim_is_live(self):
        child_id = await self.gone(seconds=30)
        rows = self.rows(child_id)
        await self.start()
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))
        await self.later()
        await self.later()
        self.assert_ended(child_id)

    async def test_with_the_plan_present_its_authority_must_have_expired(self):
        plan_id, task_id, child_id = await self.stopped("script")
        expiry = runtime_module._dispatch_authority_expiry(self.service._load(plan_id))
        end = expiry + timedelta(
            seconds=runtime_module.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS
        )
        self.remove(plan_id, task_id, "task")
        rows = self.rows(child_id)
        self.clock[0] = end - timedelta(seconds=1)
        await self.start()
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))
        self.clock[0] = end + timedelta(seconds=1)
        await self.start()
        await self.later()
        self.assert_ended(child_id)

    async def test_a_crash_between_ending_and_releasing_is_finished(self):
        child_id = await self.gone()
        with patch.object(
            runtime_module.RuntimeLockStore, "release", side_effect=_Stop()
        ):
            with self.assertRaises(_Stop):
                await self.start()
        ended = self.runtime.children.get(child_id)
        self.assertEqual("cancelled_pre_dispatch", ended.normalized_outcome)
        self.assertTrue(self.mine(child_id))
        with patch.object(
            CHILDREN, "cancel", side_effect=AssertionError("ended twice")
        ):
            await self.start()
        self.assert_ended(child_id)

    async def test_a_late_executor_cannot_send(self):
        child_id = await self.gone()
        child = self.runtime.children.get(child_id)
        await self.start()
        with self.assertRaisesRegex(Exception, "terminal execution"):
            self.runtime.children.commit_dispatch_intent(
                child_id,
                owner_id=child.identity["owner_id"],
                claim_generation=child.claim_generation,
                request_id=child.identity["request_id"],
                provider_operation=child.operation,
                provider_arguments_hash="0" * 64,
                timing=ExecutorTiming(120, 120, 32, 32),
                now=self.clock[0],
            )
        self.assert_ended(child_id)

    async def test_a_renewed_lease_is_waited_for(self):
        child_id = await self.gone()
        until = self.clock[0] + timedelta(seconds=90)

        def renew(item):
            item.lease_expires_at = until.isoformat()

        self.edit_rows(child_id, renew)
        rows = self.rows(child_id)
        await self.start()
        self.assertEqual(rows, self.rows(child_id))
        await self.later()
        self.assert_ended(child_id)

    async def test_a_lock_of_another_generation_is_left_alone(self):
        child_id = await self.gone()

        def newer(item):
            item.generation += 1000

        self.edit_rows(child_id, newer)
        rows = self.rows(child_id)
        await self.start()
        await self.later()
        self.assert_ended(child_id, locks=len(rows))
        self.assertEqual(rows, self.rows(child_id))
        self.assert_counts(1)

    async def test_a_corrupt_plan_or_task_still_fails_the_start(self):
        for broken in ("plan", "task"):
            with self.subTest(broken):
                await self.asyncTearDown()
                await self.asyncSetUp()
                plan_id, task_id, child_id = await self.stopped("script")
                path = (
                    self.plan_path(plan_id)
                    if broken == "plan"
                    else self.task_path(task_id)
                )
                self.remove(plan_id, task_id, "task" if broken == "plan" else "plan")
                path.write_text("{", encoding="utf-8")
                self.clock[0] += timedelta(days=2)
                child = self.runtime.children.get(child_id).to_dict()
                rows = self.rows(child_id)
                with self.assertRaises(Exception):
                    await self.start()
                self.assertEqual(child, self.runtime.children.get(child_id).to_dict())
                self.assertEqual(rows, self.rows(child_id))


class StepRuleTests(_OneStep):
    """Each step by itself: a later pass would hide a rule that is missing."""

    async def child(self, column="both", *, seconds=230):
        plan_id, task_id, child_id = await self.stopped("script")
        self.remove(plan_id, task_id, column)
        self.clock[0] += timedelta(seconds=seconds)
        children = self.runtime.children
        return child_id, children.declaration(child_id), children.get(child_id)

    def end(self, declaration, record):
        return self.runtime._end_unsent_child(declaration, record, now=self.clock[0])

    async def test_both_steps_wait_for_a_live_claim(self):
        child_id, declaration, record = await self.child(seconds=30)
        rows = self.rows(child_id)
        self.assertIs(
            False,
            self.runtime._unsent_end_due(
                declaration, record, None, now=self.clock[0]
            ),
        )
        self.assertFalse(self.end(declaration, record))
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))

    async def test_another_generation_is_not_ended(self):
        child_id, declaration, record = await self.child()
        rows = self.rows(child_id)
        seen = replace(record, claim_generation=record.claim_generation + 1)
        self.assertFalse(self.end(declaration, seen))
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))

    async def test_the_file_is_first_and_the_record_decides(self):
        child_id, declaration, record = await self.child()
        children, real, files = self.runtime.children, CHILDREN.cancel, []

        def lost(owner, *args, **options):
            files.extend(children.terminal_obligation_names())
            self.assertTrue(real(owner, *args, **options))
            return False

        with patch.object(CHILDREN, "cancel", lost):
            self.assertTrue(self.end(declaration, record))
        self.assertEqual([children.terminal_obligation_name(child_id)], files)
        self.assert_ended(child_id)

    async def test_a_parent_not_found_once_is_not_gone(self):
        _child_id, declaration, record = await self.child("plan")
        self.assertIsNone(
            self.runtime._unsent_end_due(
                declaration, record, None, now=self.clock[0]
            )
        )

    async def test_locks_are_proven_for_either_unsent_ending_but_no_hold(self):
        child_id, declaration, record = await self.child()
        rows = [
            item for item in self.runtime.locks.records() if item.task_id == child_id
        ]
        for outcome in ("cancelled_pre_dispatch", "preflight_rejected"):
            with self.subTest(outcome):
                ended = replace(
                    record, terminal=True, state="terminal", normalized_outcome=outcome
                )
                step = self.runtime._unsent_lock_step
                self.assertEqual("release_unsent", step(declaration, ended, rows))
                held = [replace(rows[0], conflict_hold=True), *rows[1:]]
                self.assertEqual("undetermined", step(declaration, ended, held))

    async def test_the_hold_of_another_child_of_its_plan_stays(self):
        child_id, declaration, record = await self.child()
        other = "another-child"

        def add(state):
            own = next(i for i in state["records"] if i.task_id == child_id)
            generation = state["next_generation"]
            state["next_generation"] += 1
            state["records"].append(replace(
                own, key="script:zz_other", task_id=other,
                generation=generation, conflict_hold=True,
            ))
            return None, True

        self.runtime.locks._transact(add)
        self.assertTrue(self.end(declaration, record))
        self.assertEqual([], self.mine(child_id))
        (held,) = self.mine(other)
        self.assertTrue(held.conflict_hold)

    async def test_a_child_of_an_open_task_is_not_ended_here(self):
        child_id, declaration, _record = await self.child("plan")
        parent = self.service.task_repository.get(declaration["public_task_id"])
        self.assertNotIn(parent.state, TERMINAL_TASK_STATES)
        rows = self.rows(child_id)
        self.scan(child_id)
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))

    async def test_an_older_fault_of_an_unsent_child_is_cleared(self):
        plan_id, task_id, child_id = await self.stopped("script", tokens=False)
        await self.settle(plan_id, task_id, "both")
        self.assertTrue(self.mine(child_id))
        self.runtime._readiness_fault("recovery_child:" + child_id)
        self.scan(child_id)
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    async def test_a_sent_child_is_not_ended_before_its_deadline(self):
        child_id, path, plan_id = await self.sent_script()
        task_id = self.service.task_repository.get_for_plan(plan_id).task_id
        path.unlink()
        self.task_path(task_id).unlink()
        record = self.runtime.children.get(child_id)
        self.clock[0] = parse_timestamp(
            record.claim_expires_at, field_name="claim_expires_at"
        ) + timedelta(seconds=1)
        self.assertFalse(
            self.runtime._unread_settlement_due(record, now=self.clock[0])
        )
        rows = self.rows(child_id)
        with patch.object(CHILDREN, "cancel") as cancel:
            self.scan(child_id)
        cancel.assert_not_called()
        self.assertEqual(rows, self.rows(child_id))
        self.assertEqual(
            record.to_dict(), self.runtime.children.get(child_id).to_dict()
        )


class NoAuditLogTests(_OneStep):
    """Codex R3-C03: without an audit log every child still ends and is released.

    ``_compose`` builds a service with an audit log, so each start takes it
    away again, and the recovery steps themselves record what they found.
    """

    def without_audit(self):
        """Compose again without a log; yields what the recovery scan saw."""

        self._compose()
        self.service.audit = None
        scan, seen = self.runtime._reconcile_orphaned_children, []

        def observed(*args, **options):
            seen.append(self.service.audit)
            return scan(*args, **options)

        return seen, patch.object(
            self.runtime, "_reconcile_orphaned_children", observed
        )

    async def start(self):
        seen, observed = self.without_audit()
        with observed:
            await self.runtime.recover_once("startup")
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        self.assertEqual([None, None], seen)

    def assert_no_file(self):
        self.assertEqual((), self.runtime.children.terminal_obligation_names())
        self.assert_counts(0)

    async def test_plan_task_or_both_gone(self):
        for column in COLUMNS:
            with self.subTest(column):
                await self.asyncTearDown()
                await self.asyncSetUp()
                plan_id, task_id, child_id = await self.stopped("script")
                await self.settle(plan_id, task_id, column)
                self.assert_ended(child_id)
                self.assert_no_file()

    async def test_no_rows_left(self):
        plan_id, task_id, child_id = await self.stopped("script")
        self.runtime.locks._transact(
            lambda state: (state["records"].clear(), True)
        )
        self.assertEqual([], self.mine(child_id))
        await self.settle(plan_id, task_id, "both")
        self.assert_ended(child_id)
        self.assert_no_file()

    async def test_a_stop_between_ending_and_releasing(self):
        plan_id, task_id, child_id = await self.stopped("script")
        self.remove(plan_id, task_id, "both")
        self.clock[0] += timedelta(days=2)
        seen, observed = self.without_audit()
        with observed, patch.object(
            runtime_module.RuntimeLockStore, "release", side_effect=_Stop()
        ), self.assertRaises(_Stop):
            await self.runtime.recover_once("startup")
        self.assertEqual([None], seen)
        ended = self.runtime.children.get(child_id)
        self.assertEqual("cancelled_pre_dispatch", ended.normalized_outcome)
        self.assertTrue(self.mine(child_id))
        self.assertEqual(1, len(self.runtime.children.terminal_obligation_names()))
        with patch.object(
            CHILDREN, "cancel", side_effect=AssertionError("ended twice")
        ):
            await self.start()
        self.assert_ended(child_id)
        self.assert_no_file()

    async def sent_child(self, *, stop):
        """A sent change that no undo can own: settled, then released."""

        child_id, path, _task_id = await self.sent_helper()
        path.unlink()
        self.clock[0] += timedelta(seconds=301)
        self.assertTrue(self.mine(child_id))
        if stop:
            seen, observed = self.without_audit()
            with observed, patch.object(
                self.runtime,
                "_finish_terminal_parent_child_cleanup",
                side_effect=_Stop(),
            ), self.assertRaises(_Stop):
                await self.runtime.recover_once("startup")
            self.assertEqual([None], seen)
            self.assertTrue(self.runtime.children.get(child_id).terminal)
            self.assertTrue(self.mine(child_id))
        await self.start()
        self.assert_settled(child_id)
        self.assertEqual([], self.mine(child_id))
        self.assert_no_file()

    async def test_a_sent_child_to_release(self):
        await self.sent_child(stop=False)

    async def test_a_sent_child_whose_release_was_cut_off(self):
        await self.sent_child(stop=True)


class CancelAnswerTests(_OneStep):
    """[E1] When ``cancel`` is called, and what its answer means."""

    async def gone(self):
        plan_id, task_id, child_id = await self.stopped("script")
        self.remove(plan_id, task_id, "both")
        self.clock[0] += timedelta(seconds=230)
        return child_id

    async def test_a_child_already_ended_before_dispatch_is_released(self):
        child_id = await self.gone()
        child = self.runtime.children.get(child_id)
        self.runtime.children.terminalize_expired_claim_pre_dispatch(
            child_id,
            expected_claim_generation=child.claim_generation,
            diagnostic_codes=(runtime_module.ORPHAN_RECONCILIATION_REASON,),
            now=self.clock[0],
        )
        ended = self.runtime.children.get(child_id)
        self.assertEqual("preflight_rejected", ended.normalized_outcome)
        self.assertTrue(self.mine(child_id))
        with patch.object(
            CHILDREN, "cancel", side_effect=AssertionError("already ended")
        ):
            await self.start()
        self.assertEqual([], self.mine(child_id))
        after = self.runtime.children.get(child_id)
        self.assertEqual("preflight_rejected", after.normalized_outcome)

    async def test_a_refused_ending_releases_nothing_in_that_pass(self):
        child_id = await self.gone()
        rows = self.rows(child_id)
        with patch.object(CHILDREN, "cancel", return_value=False) as cancel:
            await self.start()
        cancel.assert_called_once()
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))
        self.clock[0] += timedelta(seconds=301)
        await self.runtime.recover_once("periodic")
        self.assert_ended(child_id)

    async def test_an_ending_that_won_elsewhere_is_read_from_the_record(self):
        """False can also mean that the child has just been ended."""

        child_id = await self.gone()
        real = CHILDREN.cancel

        def lost(children, *args, **options):
            self.assertTrue(real(children, *args, **options))
            return False

        with patch.object(CHILDREN, "cancel", lost):
            await self.start()
        self.assert_ended(child_id)

    async def test_a_sent_child_is_never_cancelled(self):
        child_id, path, plan_id = await self.sent_script()
        task_id = self.service.task_repository.get_for_plan(plan_id).task_id
        path.unlink()
        self.task_path(task_id).unlink()
        with patch.object(CHILDREN, "cancel", side_effect=AssertionError("sent")):
            await self.start()
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        events = str(self.runtime.children.get(child_id).to_dict())
        self.assertNotIn("cancellation_rejected", events)
        self.assertTrue(self.mine(child_id))


class MarkedUndoTests(_NeverSent, marked._Undo):
    """A two-step undo that stopped before its second step was sent."""

    def sent(self):
        return len(self.writes())

    async def start(self):
        await self.restart_runtime()

    async def stopped(self, stage):
        source = await self.fresh()
        _result, undo = await self.rollback(source)
        await self.approve(undo)
        sent = self.sent()
        inverse = runtime_module._InverseAcquisitionRepository
        if stage == "stored":
            crash = stop_at(CHILDREN.commit_dispatch_intent, 2)
            patches = [patch.object(CHILDREN, "commit_dispatch_intent", crash)]
        elif stage == "unrecorded":
            crash = stop_at(CHILDREN.record_locks, 2)
            patches = [
                patch.object(owner, "record_locks", crash)
                for owner in (CHILDREN, inverse)
            ]
        elif stage == "claimed":
            patches = [
                patch.object(
                    self.runtime.locks, "transfer_complete", side_effect=_Stop()
                )
            ]
        else:
            patches = [patch.object(CHILDREN, "claim", stop_at(CHILDREN.claim, 2))]
        for item in patches:
            item.start()
        try:
            with self.assertRaises(_Stop):
                await self.apply_request(undo)
        finally:
            for item in patches:
                item.stop()
        self.assertEqual(sent + 1, self.sent())
        task_id = self.service.task_repository.get_for_plan(undo["plan_id"]).task_id
        first, second = self.runtime.children.declarations_for_task(task_id)[:2]
        now = [self.service.now()]
        self.clock, self.service.now = now, lambda: now[0]
        return undo["plan_id"], task_id, first["child_id"], second["child_id"]

    async def cases(self, stage, columns=COLUMNS, change=None):
        """Preparing the undo is slow: every case starts from one store copy."""

        plan_id, task_id, first, second = await self.stopped(stage)
        verified = self.runtime.children.get(first)
        self.assertEqual("succeeded_verified", verified.normalized_outcome)
        keys = {item.key for item in self.runtime.locks.records()}
        self.assertIn("home_assistant:core", keys)
        if change is not None:
            change(first, second)
        plans, copy, began = self.root / "plans", self.root / "copy", self.clock[0]
        shutil.copytree(plans, copy)
        for column in columns:
            shutil.rmtree(plans)
            shutil.copytree(copy, plans)
            self.service.task_repository.rebuild_navigation_index()
            self.clock[0] = began
            with self.subTest(column=column):
                await self.settle(plan_id, task_id, column)
                after = self.runtime.children.get(first)
                self.assertEqual("succeeded_verified", after.normalized_outcome)
                self.assertEqual({}, dict(self.runtime._readiness_faults))
                yield column, task_id, first, second, keys

    async def test_step_2_with_stored_tokens_ends_and_all_is_released(self):
        async for column, task_id, first, second, _keys in self.cases("stored"):
            self.assertEqual([], self.mine(first))
            self.assert_ended(second)
            self.assert_counts(0)
            if column == "plan":
                # Half done: the record never reads as a completed undo.
                task = self.service.task_repository.get(task_id)
                self.assertNotEqual("succeeded_verified", task.state.value)

    async def test_step_2_without_stored_tokens(self):
        async for column, _task, first, second, keys in self.cases("unrecorded"):
            self.assertEqual([], self.mine(first))
            released = column == "plan"
            self.assert_ended(second, locks=0 if released else len(keys))
            self.assert_counts(0 if released else 1)
            if not released:
                await self.assert_plan_read_once(len(keys))

    async def assert_plan_read_once(self, rows):
        """Locks kept for good must not cost a plan read for each of them.

        Else every pass, and so every start, runs out of its time.
        """

        self.assertGreater(rows, 1)
        integration = runtime_module.F3RuntimeIntegration
        with patch.object(
            integration, "_inverse_lock_context", autospec=True,
            side_effect=integration._inverse_lock_context,
        ) as context:
            await self.runtime.recover_once("periodic")
        self.assertEqual(1, context.call_count)
        self.assertTrue(self.runtime._last_sweep_complete)

    def assert_step_1_held(self, first, keys):
        """Step 1 WAS sent, so its locks stay as a real hold on every key."""

        held = self.mine(first)
        self.assertEqual(keys, {item.key for item in held})
        self.assertTrue(all(item.conflict_hold for item in held))

    async def test_step_2_claimed_without_locks_keeps_step_1_held(self):
        async for _column, _task, first, second, keys in self.cases("claimed"):
            self.assert_step_1_held(first, keys)
            self.assert_ended(second)

    async def test_step_2_without_a_record_keeps_step_1_held(self):
        async for _column, _task, first, second, keys in self.cases("unclaimed"):
            self.assert_step_1_held(first, keys)
            self.assertIsNone(self.runtime.children.get(second))

    async def test_locks_of_a_child_without_a_record_are_left_alone(self):
        """No record is not proof that nothing was sent."""

        def give_to_step_2(first, second):
            def mutate(state):
                for item in state["records"]:
                    if item.task_id == first:
                        item.task_id = second
                return None, True

            self.runtime.locks._transact(mutate)

        async for _column, _task, _first, second, keys in self.cases(
            "unclaimed", ("both",), give_to_step_2
        ):
            self.assertIsNone(self.runtime.children.get(second))
            self.assertEqual(keys, {item.key for item in self.mine(second)})
            self.assertFalse(any(item.conflict_hold for item in self.mine(second)))
            self.assert_counts(1)


def _cells(case, rows):
    for row in rows:
        for column in COLUMNS:

            async def test(self, row=row, column=column):
                await self.check(row, column)

            setattr(case, f"test_{row}_{column}_gone", test)


_cells(StoredTokenTests, ("helper", "script", "undo"))
_cells(UnstoredTokenTests, ("helper", "script", "undo"))


if __name__ == "__main__":
    unittest.main()
