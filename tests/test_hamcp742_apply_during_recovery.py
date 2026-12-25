"""HAMCP-742: an apply inside a Core restart window is a retryable refusal.

A connection movement (a Core restart or update) withdraws admitted Core
authority, and the runtime re-verifies it on its recovery pacing. Reads in
that window already refuse with the retryable ``core_authority_recovering``
(HAMCP-498). An F3 apply in the same window used to pass entry, create its
task, take its locks and then fail preflight with
``dispatch_authority_unavailable``: the task ended ``failed_pre_dispatch``,
and the approved plan could never be applied again.

The apply now refuses at entry while the window is open, with the read's code
and reason and ``retryable`` true, before the task, child or lock stores
change. The same approved plan applies once the window closes.

Everything here runs the real ``CoreRuntime`` under a TEST-signed registry,
the real F3 runtime and synthetic Home Assistant transports
(``tests/hamcp232_helper_options_fixtures.py``). Nothing reaches a live
system.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_hamcp276_dispatch_authority import (
    KILOWATT,
    PENDING,
    RealCoreServiceTests,
)
from tests.support.core_gate import reconcile_through_gate
from tests.support.core_signed_reference_required import signed_reference_required

from ha_mcp_engineering.errors import ErrorCode, GovernanceError, map_exception
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module
from ha_mcp_engineering.governance import helper_options as contract
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES, ExecutionTaskState
from ha_mcp_engineering.ha_core_readmission import runtime as core_runtime_module

RECOVERING = "core_authority_recovering"
PORCH = "light.porch"
HALL = "light.hall"
RENAMED = "Porch light"
WINDOW_KEYS = {
    "reason", "reason_code", "recovery_state", "retired_at",
    "next_recovery_attempt_at", "confirmations", "confirmations_required",
    "execution_state_persisted", "provider_dispatch_occurred",
}


def tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


@signed_reference_required
class ApplyDuringRecoveryTests(RealCoreServiceTests):
    """Reuses the HAMCP-276 real-Core service fixture. Its own tests are
    inherited and run here too; they are cheap and pin the baseline.

    The window tests use an entity metadata plan: its signed profile ships, so
    entry admission does not gate it, and before this change it passed entry
    and ended ``failed_pre_dispatch`` (the HAMCP-742 report). A dormant-profile
    plan (helper options here) is refused at entry as pending admission, the
    same precedence as reads."""

    def stores(self) -> dict[str, bytes]:
        # Every durable store the apply could touch: plans, tasks, children,
        # manifests and locks live under the fixture root. The audit log is
        # an append-only record of the refusal, not execution state.
        stored = tree(self.root)
        stored.pop("audit.jsonl", None)
        return stored

    async def approved_metadata(self) -> dict:
        self.add_entity(PORCH)
        created = await self.service.create_entity_metadata_plan(
            {"entity_id": PORCH, "name": RENAMED}
        )
        await self.approve(created)
        return created

    def open_window(self, authority) -> dict:
        authority.core.request_reconciliation(connection_changed=True)
        recovery = authority.core.health_projection()["recovery"]
        self.assertEqual(recovery["recovery_state"], "retrying")
        return recovery

    def assert_recovering(self, refused: GovernanceError, recovery: dict) -> None:
        self.assertEqual(refused.code, ErrorCode.PROVIDER_UNAVAILABLE)
        details = refused.details
        self.assertEqual(set(details), WINDOW_KEYS)
        self.assertEqual(details["reason_code"], RECOVERING)
        self.assertEqual(details["reason"], RECOVERING)
        self.assertEqual(details["recovery_state"], recovery["recovery_state"])
        self.assertEqual(details["retired_at"], recovery["retired_at"])
        self.assertIs(details["execution_state_persisted"], False)
        self.assertIs(details["provider_dispatch_occurred"], False)
        # The client sees a retryable refusal, as reads in the window do,
        # under the unchanged client error name (HAMCP-570).
        self.assertIs(refused.retryable, True)
        code, _message, retryable, mapped = map_exception(refused)
        self.assertEqual(code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertIs(retryable, True)
        self.assertEqual(mapped["reason_code"], RECOVERING)
        self.assertEqual(type(refused).__name__, "GovernanceError")

    def no_preparation(self):
        # PR767-R1-01: the refusal comes before preparation, which fills the
        # prepared caches and can read provider identity or raise its own
        # refusal. A refusal reached only after preparation fails here.
        async def refuse_preparation(*args, **kwargs):
            raise AssertionError("a refused apply reached preparation")

        return patch.object(self.runtime, "_load_prepared", refuse_preparation)

    async def assert_refused_unchanged(self, created: dict, recovery: dict) -> GovernanceError:
        before = self.stores()
        calls = self.ha_calls()
        with self.no_preparation(), self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assert_recovering(refused.exception, recovery)
        # Nothing was written and nothing was sent.
        self.assertEqual(self.stores(), before)
        self.assertIsNone(self.repository.get(created["plan_id"]).approval.consumed_at)
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(self.ha_calls(), calls)
        return refused.exception

    def assert_renamed_once(self, result: dict, created: dict) -> None:
        self.assertEqual(result["task_state"], "succeeded_verified", result)
        self.assertEqual(len(self.ws.writes()), 1)
        self.assertIsNotNone(self.repository.get(created["plan_id"]).approval.consumed_at)

    async def test_apply_in_a_restart_window_is_refused_before_any_task(self):
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        recovery = self.open_window(authority)
        await self.assert_refused_unchanged(created, recovery)
        self.assertIsNone(self.service.task_repository.get_for_plan(created["plan_id"]))
        # Every retry inside the window gets the same answer, still with no
        # task: the refusal never makes the plan unappliable.
        await self.assert_refused_unchanged(created, recovery)
        self.assertIsNone(self.service.task_repository.get_for_plan(created["plan_id"]))

    async def test_the_same_approved_plan_applies_once_the_window_closes(self):
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        await self.assert_refused_unchanged(created, self.open_window(authority))
        restored = await reconcile_through_gate(authority.core, "failure_retry")
        self.assertEqual(restored["recovery"]["recovery_state"], "restored")
        self.assert_renamed_once(await self.apply(created), created)

    async def test_the_window_stays_refused_while_confirming(self):
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        self.open_window(authority)
        await authority.core.reconcile_once("failure_retry")
        recovery = authority.core.health_projection()["recovery"]
        self.assertEqual(recovery["recovery_state"], "confirming")
        refused = await self.assert_refused_unchanged(created, recovery)
        self.assertEqual(refused.details["confirmations"], recovery["confirmations"])
        self.assertIsNone(self.service.task_repository.get_for_plan(created["plan_id"]))

    async def test_a_retained_pre_intent_task_is_refused_in_the_window(self):
        # A task stored with no dispatch intent (a restart between task
        # creation and preflight) is refused on re-apply like a first apply,
        # and stays applicable.
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        plan = self.service._load(created["plan_id"])
        await self.runtime._initialize(plan, self.service.plan_hash(plan))
        retained = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertIsNotNone(retained)
        await self.assert_refused_unchanged(created, self.open_window(authority))
        await reconcile_through_gate(authority.core, "failure_retry")
        result = await self.apply(created)
        self.assertEqual(result["task_id"], retained.task_id)
        self.assert_renamed_once(result, created)

    async def test_a_retained_task_in_preflight_is_refused_in_the_window(self):
        # PR767-R1-02: a retained task stopped in PREFLIGHT (preflight began,
        # no dispatch intent yet) is pre-intent too: refused in the window
        # like a CREATED one, then applied once the window closes.
        authority = await self.use_signed_core()
        created, retained = await self.retained_pre_intent()
        started = self.runtime._enter_public_preflight(retained)
        self.assertEqual(started.state, ExecutionTaskState.PREFLIGHT)
        self.assertTrue(self.runtime._pre_intent_task(started))
        await self.assert_refused_unchanged(created, self.open_window(authority))
        self.assertEqual(
            self.service.task_repository.get(retained.task_id).state, ExecutionTaskState.PREFLIGHT
        )
        await reconcile_through_gate(authority.core, "failure_retry")
        result = await self.apply(created)
        self.assertEqual(result["task_id"], retained.task_id)
        self.assert_renamed_once(result, created)

    async def test_a_wrong_hash_reapply_in_the_window_is_a_hash_mismatch(self):
        # PR767-R1-03: the caller-intent hash guard comes first. A retained
        # pre-intent re-apply in the window with a wrong or empty hash gets
        # APPROVAL_HASH_MISMATCH, not the window's retryable refusal.
        authority = await self.use_signed_core()
        created, retained = await self.retained_pre_intent()
        self.open_window(authority)
        before, calls = self.stores(), self.ha_calls()
        for wrong in ("0" * 64, ""):
            with self.no_preparation(), self.assertRaises(GovernanceError) as refused:
                await self.service.apply(created["plan_id"], wrong)
            self.assertEqual(refused.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH, wrong)
            self.assertNotEqual(refused.exception.details.get("reason_code"), RECOVERING)
        self.assertEqual(self.stores(), before)
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(self.service.task_repository.get(retained.task_id).state, retained.state)
        self.assertIsNone(self.repository.get(created["plan_id"]).approval.consumed_at)

    async def retained_pre_intent(self) -> tuple[dict, object]:
        created = await self.approved_metadata()
        plan = self.service._load(created["plan_id"])
        await self.runtime._initialize(plan, self.service.plan_hash(plan))
        retained = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertIsNotNone(retained)
        return created, retained

    async def test_recovery_sweeps_keep_a_retained_pre_intent_task_in_the_window(self):
        # Cursor r1 HAMCP-742-PREINTENT-SWEEP: the startup and periodic sweeps
        # wait out the window too. They never fail the retained task, so the
        # approved plan stays applicable once the window closes.
        authority = await self.use_signed_core()
        created, retained = await self.retained_pre_intent()
        self.open_window(authority)
        calls = self.ha_calls()
        for _sweep in range(2):
            await self.runtime.recover_once("periodic")
            task = self.service.task_repository.get(retained.task_id)
            self.assertNotIn(task.state, TERMINAL_TASK_STATES)
            plan = self.repository.get(created["plan_id"])
            self.assertNotEqual(plan.status, "failed")
            self.assertIsNone(plan.approval.consumed_at)
            for declaration in self.runtime.children.declarations_for_task(task.task_id):
                child = self.runtime.children.get(declaration["child_id"])
                self.assertTrue(child is None or not child.terminal)
                self.assertTrue(child is None or child.dispatch_intent is None)
            # A wait, not a fault: readiness stays clean.
            self.assertEqual(self.runtime._readiness_faults, {})
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(self.ha_calls(), calls)
        await reconcile_through_gate(authority.core, "failure_retry")
        result = await self.apply(created)
        self.assertEqual(result["task_id"], retained.task_id)
        self.assert_renamed_once(result, created)

    async def test_the_sweep_wait_is_per_child_beside_a_sibling_with_intent(self):
        # The gate is the child's own dispatch intent, not the task's: after
        # the first child of a two-entity plan was dispatched and verified,
        # a stop before the second child leaves a task whose sibling holds
        # an intent. The second, pre-intent child would reach preflight, so
        # it waits in the window; the verified sibling is left as it was.
        authority = await self.use_signed_core()
        self.add_entity(PORCH)
        self.add_entity(HALL)
        created = await self.service.create_entity_availability_exposure_plan(
            {"operation": "disable", "entity_ids": [PORCH, HALL]}
        )
        await self.approve(created)
        executed = []
        execute = self.runtime._execute_child

        async def stop_before_the_second(*args, **kwargs):
            executed.append(args[2]["operation_ordinal"])
            if len(executed) == 2:
                raise asyncio.CancelledError("synthetic stop between children")
            return await execute(*args, **kwargs)

        with patch.object(self.runtime, "_execute_child", stop_before_the_second):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        first, second = self.runtime.children.declarations_for_task(task.task_id)
        sibling = self.runtime.children.get(first["child_id"])
        self.assertEqual(sibling.normalized_outcome, "succeeded_verified")
        self.assertIsNotNone(sibling.dispatch_intent)
        self.assertIsNone(self.runtime.children.get(second["child_id"]))
        self.assertFalse(self.runtime._pre_intent_task(task))
        self.assertNotIn(task.state, TERMINAL_TASK_STATES)
        sibling_before = sibling.to_dict()
        self.open_window(authority)
        calls = self.ha_calls()
        for _sweep in range(2):
            await self.runtime.recover_once("periodic")
            task = self.service.task_repository.get(task.task_id)
            self.assertNotIn(task.state, TERMINAL_TASK_STATES)
            self.assertIsNone(self.runtime.children.get(second["child_id"]))
            self.assertEqual(
                self.runtime.children.get(first["child_id"]).to_dict(), sibling_before
            )
            self.assertEqual(self.runtime._readiness_faults, {})
        # HAMCP-797: a re-apply is refused for the same step, without a trace.
        with self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assertEqual(refused.exception.details["reason_code"], RECOVERING)
        self.assertIs(refused.exception.retryable, True)
        self.assertIsNone(self.runtime.children.get(second["child_id"]))
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(len(self.ws.writes()), 1)
        await reconcile_through_gate(authority.core, "failure_retry")
        await self.runtime.recover_once("periodic")
        task = self.service.task_repository.get(task.task_id)
        self.assertEqual(task.state, "succeeded_verified")
        self.assertEqual(len(self.ws.writes()), 2)

    async def test_expiry_ends_a_retained_pre_intent_task_in_the_window(self):
        # O9 comes before the HAMCP-742 wait: past its expiry deadline, a
        # retained pre-intent child ends locally even while a Core window is
        # open. No provider or provider-identity contact may precede, delay
        # or gate that ending, so the window check is never reached.
        authority = await self.use_signed_core()
        created, retained = await self.retained_pre_intent()
        (declaration,) = self.runtime.children.declarations_for_task(retained.task_id)
        child_id = declaration["child_id"]
        self.assertIsNone(self.runtime.children.get(child_id))
        self.open_window(authority)
        plan = self.service._load(created["plan_id"])
        self.clock[0] = f3_runtime_module._dispatch_authority_expiry(plan) + timedelta(
            seconds=f3_runtime_module.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS + 1
        )
        calls = self.ha_calls()
        ended, window_checks, prepared, executed, sweeps = [], [], [], [], []
        terminate = self.runtime._terminate_expired_pre_intent
        sweep = self.runtime._recover_active_candidates
        refuse = self.runtime._refuse_core_recovery_window

        def spy_terminate(*args, **kwargs):
            ended.append(terminate(*args, **kwargs))
            return ended[-1]

        def spy_refuse(*args, **kwargs):
            window_checks.append(True)
            return refuse(*args, **kwargs)

        async def spy_sweep(*args, **kwargs):
            sweeps.append(await sweep(*args, **kwargs))
            return sweeps[-1]

        async def no_prepare(*args, **kwargs):
            prepared.append(True)
            raise AssertionError("expired work reached preparation")

        async def no_execute(*args, **kwargs):
            executed.append(True)
            raise AssertionError("expired work reached the executor")

        with patch.object(self.runtime, "_terminate_expired_pre_intent", spy_terminate), \
                patch.object(self.runtime, "_refuse_core_recovery_window", spy_refuse), \
                patch.object(self.runtime, "_load_prepared", no_prepare), \
                patch.object(self.runtime, "_execute_child", no_execute), \
                patch.object(self.runtime, "_recover_active_candidates", spy_sweep):
            await self.runtime.recover_once("periodic")
        self.assertEqual(ended, [True])
        self.assertEqual(window_checks, [])
        self.assertEqual((prepared, executed), ([], []))
        # The sweep may run in pages; only the expiry ending counts.
        settled = [item for page in sweeps for item in page["settled_child_ids"]]
        retried = [item for page in sweeps for item in page["retry_child_ids"]]
        self.assertEqual(settled, [child_id])
        self.assertNotIn(child_id, retried)
        self.assertEqual(sum(page["processed"] for page in sweeps), 1)
        child = self.runtime.children.get(child_id)
        self.assertTrue(child.terminal)
        self.assertIsNone(child.dispatch_intent)
        self.assertEqual(child.normalized_outcome, "preflight_rejected")
        task = self.service.task_repository.get(retained.task_id)
        self.assertEqual(task.state, "failed_pre_dispatch")
        self.assertEqual(self.runtime._readiness_faults, {})
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(self.ha_calls(), calls)
        # The window is still open: the ending did not wait for it.
        recovery = authority.core.health_projection()["recovery"]
        self.assertEqual(recovery["recovery_state"], "retrying")

    async def swept_post_intent(self, *, window: bool) -> tuple[list, object, int]:
        # A single-child plan stopped after its durable dispatch intent and
        # before the send leaves the child in post-intent readback.  The
        # service clock then passes the stopped apply's claim lease.
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        children = self.runtime.children
        commit = children.commit_dispatch_intent

        def commit_then_stop(*args, **kwargs):
            commit(*args, **kwargs)
            raise asyncio.CancelledError("synthetic stop after the intent")

        with patch.object(children, "commit_dispatch_intent", commit_then_stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = children.declarations_for_task(task.task_id)
        record = children.get(declaration["child_id"])
        self.assertIsNotNone(record.dispatch_intent)
        self.assertFalse(record.terminal)
        self.assertEqual(
            self.runtime._active_recovery_mode(record),
            f3_runtime_module._RECOVERY_MODE_POST_INTENT,
        )
        self.assertEqual(self.ws.writes(), [])
        self.clock[0] += timedelta(minutes=5)
        if window:
            self.open_window(authority)
        calls = self.ha_calls()
        readbacks = []
        execute = self.runtime._execute_child

        async def spy(*args, **kwargs):
            readbacks.append(kwargs.get("readback_only", False))
            return await execute(*args, **kwargs)

        with patch.object(self.runtime, "_execute_child", spy):
            await self.runtime.recover_once("periodic")
        self.assertEqual(self.runtime._readiness_faults, {})
        self.assertEqual(self.ws.writes(), [])
        return (
            readbacks,
            children.get(declaration["child_id"]),
            self.ha_calls() - calls,
        )

    async def test_post_intent_readback_waits_in_the_window(self):
        # HAMCP-797 replaced the HAMCP-742 pin here: a child with a durable
        # intent used to end in manual review inside the window without any
        # read. It now waits; the read comes when the window has closed.
        readbacks, record, reads = await self.swept_post_intent(window=True)
        self.assertEqual(readbacks, [])
        self.assertFalse(record.terminal)
        self.assertEqual(record.observation_attempts, 0)
        self.assertEqual(reads, 0)

    async def test_post_intent_readback_outside_a_window(self):
        readbacks, record, reads = await self.swept_post_intent(window=False)
        self.assertEqual(readbacks, [True])
        self.assertTrue(record.terminal)
        self.assertEqual(record.normalized_outcome, "verification_mismatch")
        self.assertEqual(reads, 1)

    async def test_an_unreadable_projection_adds_no_sweep_wait(self):
        # Doubt never newly holds recovery: with a healthy core and a
        # projection that throws, the sweep runs the retained task through.
        await self.use_signed_core()
        created, retained = await self.retained_pre_intent()

        def unreadable():
            raise RuntimeError("synthetic projection failure")

        with patch.object(self.runtime.core_runtime, "health_projection", unreadable):
            await self.runtime.recover_once("periodic")
        task = self.service.task_repository.get(retained.task_id)
        self.assertEqual(task.state, "succeeded_verified")
        self.assertEqual(len(self.ws.writes()), 1)
        self.assertNotEqual(self.repository.get(created["plan_id"]).status, "failed")

    async def test_outside_a_window_the_apply_is_unchanged(self):
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        self.assertEqual(
            authority.core.health_projection()["recovery"]["recovery_state"], "stable"
        )
        self.assert_renamed_once(await self.apply(created), created)

    async def test_a_pending_signed_admission_keeps_precedence(self):
        # A dormant-profile plan in the window keeps the entry admission
        # refusal (disclosed limitation, the same order as reads).
        authority = await self.use_signed_core()
        self.add_template_sensor()
        created = await self.approved_options(KILOWATT)
        self.open_window(authority)
        with self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assertEqual(refused.exception.code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(refused.exception.details["reason_code"], PENDING)
        self.assertIs(refused.exception.retryable, False)
        self.assertIsNone(self.service.task_repository.get_for_plan(created["plan_id"]))

    # HAMCP-812: the retained-task guard in ``_apply`` refuses a pre-intent
    # re-apply in the order of a first apply, and leaves terminal and
    # post-intent re-applies to their recorded result or recovery path.

    async def test_a_retained_pre_intent_reapply_keeps_pending_precedence(self):
        # A retained pre-intent task of a dormant-profile plan, re-applied in
        # the window, gets the pending-admission refusal (not retryable), not
        # the window's retryable refusal: the same order as a first apply.
        authority = await self.use_signed_core()
        self.add_template_sensor()
        created = await self.approved_options(KILOWATT)
        plan = self.service._load(created["plan_id"])
        await self.runtime._initialize(plan, self.service.plan_hash(plan))
        retained = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertIsNotNone(retained)
        self.assertNotIn(retained.state, TERMINAL_TASK_STATES)
        self.assertTrue(self.runtime._pre_intent_task(retained))
        self.open_window(authority)
        before, calls = self.stores(), self.ha_calls()
        with self.no_preparation(), self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assertEqual(refused.exception.code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(refused.exception.details["reason_code"], PENDING)
        self.assertIs(refused.exception.retryable, False)
        self.assertIs(refused.exception.details["execution_state_persisted"], False)
        self.assertIs(refused.exception.details["provider_dispatch_occurred"], False)
        self.assertEqual(self.stores(), before)
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(self.ws.writes(), [])
        self.assertIsNone(self.repository.get(created["plan_id"]).approval.consumed_at)

    async def assert_recorded_answer(self, created: dict, task_id: str, state: str) -> dict:
        # A terminal re-apply in the window is answered from the record (a
        # result for a success, the existing duplicate-apply refusal for a
        # failure): never the window's refusal, no send, no read, and no
        # store change beyond the task's own duplicate_apply_prevented event.
        before, calls, writes = self.stores(), self.ha_calls(), len(self.ws.writes())
        events = len(self.service.task_repository.get(task_id).events)
        executed = []

        async def no_execute(*args, **kwargs):
            executed.append(True)
            raise AssertionError("a terminal re-apply reached the executor")

        with patch.object(self.runtime, "_execute_child", no_execute):
            try:
                answer = await self.apply(created)
            except GovernanceError as refused:
                self.assertNotEqual(state, "succeeded_verified", refused.details)
                self.assertEqual(refused.code, ErrorCode.DUPLICATE_APPLY_ATTEMPT)
                self.assertNotEqual(refused.details.get("reason_code"), RECOVERING)
                self.assertEqual(refused.details.get("task_state"), state, refused.details)
                self.assertEqual(refused.details.get("task_id"), task_id, refused.details)
                self.assertIs(refused.retryable, False)
                answer = refused.details
            else:
                self.assertEqual(state, "succeeded_verified")
                self.assertEqual(answer["task_id"], task_id)
                self.assertEqual(answer["task_state"], state)
                self.assertEqual(answer["status"], "already_applied")
                self.assertIs(answer["redispatch_performed"], False)
        self.assertEqual(executed, [])
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(len(self.ws.writes()), writes)
        after = self.stores()
        changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
        task = self.service.task_repository.get(task_id)
        self.assertEqual(task.state, state)
        self.assertLessEqual(len(changed), 1, changed)
        if changed:
            self.assertIn(task_id, changed[0])
            self.assertEqual(task.events[-1].event_type, "duplicate_apply_prevented")
        self.assertEqual(len(task.events), events + len(changed))
        return answer

    async def test_a_succeeded_reapply_in_the_window_returns_its_recorded_result(self):
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        first = await self.apply(created)
        self.assert_renamed_once(first, created)
        self.open_window(authority)
        await self.assert_recorded_answer(created, first["task_id"], "succeeded_verified")

    async def test_a_pre_intent_terminal_reapply_in_the_window_is_answered_from_its_record(self):
        # A retained pre-intent task that ended before any dispatch intent
        # (O9 expiry) is terminal AND pre-intent: its re-apply in the window
        # still gets its recorded duplicate-apply refusal, never the window's.
        authority = await self.use_signed_core()
        created, retained = await self.retained_pre_intent()
        plan = self.service._load(created["plan_id"])
        self.clock[0] = f3_runtime_module._dispatch_authority_expiry(plan) + timedelta(
            seconds=f3_runtime_module.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS + 1
        )
        await self.runtime.recover_once("periodic")
        ended = self.service.task_repository.get(retained.task_id)
        self.assertEqual(ended.state, "failed_pre_dispatch")
        self.assertTrue(self.runtime._pre_intent_task(ended))
        self.open_window(authority)
        await self.assert_recorded_answer(created, retained.task_id, "failed_pre_dispatch")
        self.assertEqual(self.ws.writes(), [])

    async def test_a_post_intent_reapply_in_the_window_is_a_retryable_refusal(self):
        # HAMCP-797 replaced the HAMCP-742 pin here: this re-apply used to
        # settle the task as manual review without a read. It is now refused
        # as recovering, says that an attempt is recorded, and changes no
        # execution state.
        authority = await self.use_signed_core()
        created = await self.approved_metadata()
        children = self.runtime.children
        commit = children.commit_dispatch_intent

        def commit_then_stop(*args, **kwargs):
            commit(*args, **kwargs)
            raise asyncio.CancelledError("synthetic stop after the intent")

        with patch.object(children, "commit_dispatch_intent", commit_then_stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = children.declarations_for_task(task.task_id)
        self.assertIsNotNone(children.get(declaration["child_id"]).dispatch_intent)
        self.assertFalse(self.runtime._pre_intent_task(task))
        self.assertNotIn(task.state, TERMINAL_TASK_STATES)
        self.clock[0] += timedelta(minutes=5)
        recovery = self.open_window(authority)
        before = children.get(declaration["child_id"]).to_dict()
        executed = []

        async def spy(*args, **kwargs):
            executed.append(args[2]["child_id"])

        calls = self.ha_calls()
        with patch.object(self.runtime, "_execute_child", spy):
            with self.assertRaises(GovernanceError) as refused:
                await self.apply(created)
        self.assertEqual(refused.exception.code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertIs(refused.exception.retryable, True)
        details = refused.exception.details
        self.assertEqual(details["reason_code"], RECOVERING)
        self.assertLessEqual(WINDOW_KEYS, set(details))
        self.assertEqual(details["recovery_state"], recovery["recovery_state"])
        self.assertEqual(details["retired_at"], recovery["retired_at"])
        self.assertIs(details["execution_state_persisted"], True)
        self.assertIsNot(details["provider_dispatch_occurred"], False)
        self.assertEqual(executed, [])
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(self.runtime._readiness_faults, {})
        self.assertEqual(children.get(declaration["child_id"]).to_dict(), before)
        self.assertNotIn(
            self.service.task_repository.get(task.task_id).state, TERMINAL_TASK_STATES
        )
        self.assertEqual(self.ws.writes(), [])

    async def test_an_unreadable_projection_adds_no_refusal(self):
        # Doubt about the window never newly blocks an apply: the existing
        # gates (entry admission, the preflight lease) still decide.
        await self.use_signed_core()
        created = await self.approved_metadata()

        def unreadable():
            raise RuntimeError("synthetic projection failure")

        with patch.object(self.runtime.core_runtime, "health_projection", unreadable):
            result = await self.apply(created)
        self.assert_renamed_once(result, created)


del RealCoreServiceTests  # its own module collects it


class RecoveryWindowRuleTests(unittest.TestCase):
    """The one window rule that reads and applies share."""

    RETIRED = "2026-11-25T15:20:14+00:00"

    def window(self, **recovery):
        return core_runtime_module.core_recovery_window(recovery)

    def test_transient_states_after_a_retirement_are_a_window(self):
        for state in ("retrying", "backing_off", "confirming"):
            with self.subTest(state=state):
                details = self.window(
                    recovery_state=state, retired_at=self.RETIRED,
                    last_restored_at=None, next_recovery_attempt_at=None,
                    confirmations=0, confirmations_required=2,
                )
                self.assertEqual(details["reason_code"], RECOVERING)
                self.assertEqual(details["recovery_state"], state)

    def test_other_states_are_not_a_window(self):
        for state in ("stable", "restored", "incompatible", None, "unknown"):
            with self.subTest(state=state):
                self.assertEqual(
                    self.window(recovery_state=state, retired_at=self.RETIRED), {}
                )

    def test_a_later_restoration_closes_the_window_and_an_equal_one_does_not(self):
        retired = datetime.fromisoformat(self.RETIRED)
        later = (retired + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            self.window(recovery_state="retrying", retired_at=self.RETIRED,
                        last_restored_at=later),
            {},
        )
        # One-second precision: an equal pair is a new window.
        self.assertEqual(
            self.window(recovery_state="retrying", retired_at=self.RETIRED,
                        last_restored_at=self.RETIRED)["reason_code"],
            RECOVERING,
        )

    def test_malformed_input_is_not_a_window(self):
        for recovery in (
            None, [], "retrying",
            {"recovery_state": "retrying"},
            {"recovery_state": "retrying", "retired_at": "not a time"},
            {"recovery_state": "retrying", "retired_at": self.RETIRED,
             "last_restored_at": 7},
        ):
            with self.subTest(recovery=recovery):
                self.assertEqual(core_runtime_module.core_recovery_window(recovery), {})

    def test_routing_reports_the_same_window(self):
        from ha_mcp_engineering.routing import AuthenticatedMcpGateway
        from tests.test_hamcp498_core_restart_retryable import _ProjectedRuntime

        recovery = {
            "recovery_state": "backing_off", "retired_at": self.RETIRED,
            "last_restored_at": None,
            "next_recovery_attempt_at": "2026-11-25T15:21:14+00:00",
            "confirmations": 0, "confirmations_required": 2,
        }
        router = object.__new__(AuthenticatedMcpGateway)
        router._core_runtime = _ProjectedRuntime(recovery)
        self.assertEqual(
            router._core_recovery_details(),
            core_runtime_module.core_recovery_window(recovery),
        )


if __name__ == "__main__":
    unittest.main()
