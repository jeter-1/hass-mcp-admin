"""HAMCP-797: a readback inside a Core restart window waits, then reads.

A child with a durable dispatch intent is only ever read back. Inside a Core
restart window that read cannot get Core authority, so today it ends the task
in manual review without reading anything. The four routes that reach the
readback must wait instead, change nothing, and read once the window closes:

* W1, the active sweep;
* W2, a child stranded under a terminal parent;
* W3, a re-apply of the same approved plan;
* W4, an admin's rerun of a nonterminal child.

Waiting children must not use up the sweep: work that needs no Core authority
still proceeds behind any number of them. Everything runs the real
``CoreRuntime`` and F3 runtime over synthetic transports.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests.support.core_gate import reconcile_through_gate
from tests.support.core_signed_reference_required import signed_reference_required

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.models import parse_timestamp
from ha_mcp_engineering.f3.persistence import (
    RECOVERY_CLAIM_BOUND,
    consecutive_recovery_claims,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

ADMIN = "home_assistant_admin_ingress:synthetic"
WAITERS = f3_runtime_module.RECOVERY_BATCH_SIZE


class _WindowFixture(window.ApplyDuringRecoveryTests):
    """The HAMCP-742 fixture without its tests."""

    async def approved_rename(self, entity_id: str) -> dict:
        self.add_entity(entity_id)
        created = await self.service.create_entity_metadata_plan(
            {"entity_id": entity_id, "name": window.RENAMED}
        )
        await self.approve(created)
        return created

    async def stop_after_intent(self, entity_id: str = window.PORCH) -> tuple[dict, dict]:
        """A child whose process stopped after its intent, before the send."""

        created = await self.approved_rename(entity_id)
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
        return created, declaration

    async def retained(self, entity_id: str) -> dict:
        """A stored task that never reached its dispatch intent."""

        created = await self.approved_rename(entity_id)
        plan = self.service._load(created["plan_id"])
        await self.runtime._initialize(plan, self.service.plan_hash(plan))
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        return declaration

    def record(self, declaration: dict):
        return self.runtime.children.get(declaration["child_id"])

    def assert_waited(self, declaration: dict, before: dict, calls: int) -> None:
        record = self.record(declaration)
        self.assertFalse(record.terminal, record.normalized_outcome)
        # A wait is not an attempt: it claims nothing and records nothing.
        self.assertEqual(record.to_dict(), before)
        self.assertEqual(self.ha_calls(), calls)
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(self.runtime._readiness_faults, {})

    async def restore(self, authority) -> None:
        restored = await reconcile_through_gate(authority.core, "failure_retry")
        self.assertEqual(restored["recovery"]["recovery_state"], "restored")

    def assert_read_once(self, declaration: dict) -> None:
        record = self.record(declaration)
        self.assertTrue(record.terminal)
        # The stop came before the send, so the read finds the old name.
        self.assertEqual(record.normalized_outcome, "verification_mismatch")
        self.assertEqual(record.dispatch_count, 1)
        self.assertEqual(self.ws.writes(), [])


for _name in dir(_WindowFixture):
    if _name.startswith("test_"):
        setattr(_WindowFixture, _name, None)


@signed_reference_required
class WindowReadbackTests(_WindowFixture):
    async def test_w1_the_sweep_waits_then_reads(self):
        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before, calls = self.record(declaration).to_dict(), self.ha_calls()
        for _sweep in range(3):
            await self.runtime.recover_once("periodic")
            self.assert_waited(declaration, before, calls)
            self.clock[0] += timedelta(seconds=30)
        await self.restore(authority)
        self.clock[0] += timedelta(minutes=5)
        await self.runtime.recover_once("periodic")
        self.assert_read_once(declaration)

    async def test_w2_a_child_under_a_terminal_parent_waits_then_reads(self):
        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        with patch.object(
            self.service, "_f3_owns_post_dispatch_reconciliation", return_value=False
        ):
            self.clock[0] += timedelta(days=2)
            await self.service.reconcile_execution_tasks(trigger="periodic")
        parent = self.service.task_repository.get(declaration["public_task_id"])
        self.assertIn(parent.state, TERMINAL_TASK_STATES)
        self.assertFalse(self.record(declaration).terminal)
        self.open_window(authority)
        before, calls = self.record(declaration).to_dict(), self.ha_calls()
        for _sweep in range(2):
            await self.runtime.recover_once("periodic")
            self.assert_waited(declaration, before, calls)
            self.clock[0] += timedelta(seconds=30)
        await self.restore(authority)
        self.clock[0] += timedelta(minutes=5)
        await self.runtime.recover_once("periodic")
        self.assert_read_once(declaration)
        # The recorded parent never changes.
        self.assertEqual(
            self.service.task_repository.get(parent.task_id).to_dict(), parent.to_dict()
        )

    async def test_w3_a_reapply_is_a_retryable_refusal_then_reads(self):
        authority = await self.use_signed_core()
        created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before, calls = self.record(declaration).to_dict(), self.ha_calls()
        with self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assertEqual(refused.exception.details["reason_code"], window.RECOVERING)
        self.assertIs(refused.exception.retryable, True)
        self.assert_waited(declaration, before, calls)
        await self.restore(authority)
        await self.apply(created)
        self.assert_read_once(declaration)

    async def test_a_late_reapply_reads_before_it_settles(self):
        """No window: the sweep's one final read is not lost to a reapply."""

        await self.use_signed_core()
        created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        await self.apply(created)
        self.assert_read_once(declaration)

    async def test_w4_an_admin_rerun_is_a_retryable_refusal_then_reads(self):
        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before, calls = self.record(declaration).to_dict(), self.ha_calls()

        async def rerun(action: str, **changed):
            runtime = self.runtime.children.runtime(declaration["child_id"])
            return await self.runtime.reconcile_child(**{
                "child_id": declaration["child_id"],
                "action": action,
                "record_generation": runtime["record_generation"],
                "prepared_hash": declaration["prepared_operation_hash"],
                "hold_generation_binding": "",
                "authorized_principal": ADMIN,
                **changed,
            })

        # The caller's own mistakes still come first.
        for changed, code in (
            ({"prepared_hash": "0" * 64}, ErrorCode.EXECUTION_TASK_INVALID_STATE),
            ({"authorized_principal": "someone"}, ErrorCode.AUTHENTICATION_FAILURE),
        ):
            with self.assertRaises(GovernanceError) as refused:
                await rerun("rerun_observation", **changed)
            self.assertEqual(refused.exception.code, code)
        for action in ("rerun_observation", "rerun_verification"):
            with self.assertRaises(GovernanceError, msg=action) as refused:
                await rerun(action)
            self.assertEqual(refused.exception.details["reason_code"], window.RECOVERING)
            self.assertIs(refused.exception.retryable, True)
            self.assert_waited(declaration, before, calls)
        await self.restore(authority)
        await rerun("rerun_observation")
        self.assert_read_once(declaration)


@signed_reference_required
class WindowOpensDuringReadTests(_WindowFixture):
    """The window opens after the wait check, before the read has authority.

    The read then has no authority to run. That is a wait, not evidence: the
    claim is given back, and the one read a configuration write gets at an
    expired deadline is still owed (a ruling condition on HAMCP-797).
    """

    async def race(self, *, past_deadline: bool) -> None:
        authority = await self.use_signed_core()
        children = self.runtime.children
        preflight = children.record_preflight

        def slow_preflight(*args, **kwargs):
            # As in production, the intent comes a little after the claim, so
            # the claim runs out before the evidence deadline does.
            result = preflight(*args, **kwargs)
            self.clock[0] += timedelta(seconds=10)
            return result

        with patch.object(children, "record_preflight", slow_preflight):
            _created, declaration = await self.stop_after_intent()
        if not past_deadline:
            # Only the claim has run out; the evidence deadline has not.
            claim = parse_timestamp(
                self.record(declaration).claim_expires_at,
                field_name="claim_expires_at",
            )
            self.clock[0] = claim + timedelta(seconds=1)
        else:
            self.clock[0] += timedelta(minutes=5)
        deadline = parse_timestamp(
            self.record(declaration).dispatch_intent["evidence_deadline"],
            field_name="evidence_deadline",
        )
        self.assertEqual(self.clock[0] >= deadline, past_deadline)
        rows = [item.key for item in self.runtime.locks.records()]
        acquire, opened = authority.core.acquire_f3, []

        def window_opens_first(prepared, *args, **kwargs):
            if not opened:
                opened.append(self.open_window(authority))
            return acquire(prepared, *args, **kwargs)

        calls = self.ha_calls()
        with patch.object(authority.core, "acquire_f3", window_opens_first):
            await self.runtime.recover_once("periodic")
        self.assertEqual(len(opened), 1)
        record = children.get(declaration["child_id"])
        self.assertFalse(record.terminal, record.normalized_outcome)
        self.assertEqual(record.observation_attempts, 0)
        self.assertEqual([item.key for item in self.runtime.locks.records()], rows)
        # Later sweeps of the same window add nothing at all.
        before = record.to_dict()
        for _sweep in range(3):
            self.clock[0] += timedelta(minutes=5)
            await self.runtime.recover_once("periodic")
            self.assertEqual(self.record(declaration).to_dict(), before)
        self.assertGreaterEqual(self.ha_calls(), calls)
        await self.restore(authority)
        self.clock[0] += timedelta(minutes=5)
        await self.runtime.recover_once("periodic")
        self.assert_read_once(declaration)
        self.assertEqual(self.record(declaration).observation_attempts, 1)

    async def test_returned_claims_stay_uncounted_after_reopening(self):
        """Ten races; the count is read back from disk by a new store."""

        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        for race in range(RECOVERY_CLAIM_BOUND + 2):
            self.clock[0] += timedelta(minutes=5)
            acquire, opened = authority.core.acquire_f3, []

            def window_opens_first(prepared, *args, **kwargs):
                if not opened:
                    opened.append(self.open_window(authority))
                return acquire(prepared, *args, **kwargs)

            with patch.object(authority.core, "acquire_f3", window_opens_first):
                await self.runtime.recover_once("periodic")
            self.assertEqual(1, len(opened), race)
            record = self.record(declaration)
            self.assertFalse(record.terminal, (race, record.normalized_outcome))
            self.assertEqual(0, record.observation_attempts)
            stored = type(self.runtime.children)(
                self.runtime.children.root.parent
            ).get(declaration["child_id"])
            self.assertEqual(0, consecutive_recovery_claims(stored.events), race)
            await self.restore(authority)
        self.clock[0] += timedelta(minutes=5)
        await self.runtime.recover_once("periodic")
        self.assert_read_once(declaration)

    async def test_before_the_deadline(self):
        await self.race(past_deadline=False)

    async def test_after_the_deadline(self):
        await self.race(past_deadline=True)


@signed_reference_required
class WindowFairnessTests(_WindowFixture):
    async def sweeps(self, count: int) -> set[str]:
        selected: set[str] = set()
        run = self.runtime._recover_active_candidates

        async def spy(*args, **kwargs):
            page = await run(*args, **kwargs)
            selected.update(page["selected_child_ids"])
            return page

        # The time budget has its own tests; this is about the batch limit.
        self.runtime._recovery_monotonic = lambda: 0.0
        with patch.object(self.runtime, "_recover_active_candidates", spy):
            for _sweep in range(count):
                await self.runtime.recover_once("periodic")
                self.clock[0] += timedelta(seconds=30)
        return selected

    async def test_pre_intent_waiters_are_all_reached(self):
        authority = await self.use_signed_core()
        waiting = {
            (await self.retained(f"light.waiter_{index:02d}"))["child_id"]
            for index in range(WAITERS + 1)
        }
        self.open_window(authority)
        self.assertEqual(await self.sweeps(4) & waiting, waiting)

    async def test_expiry_proceeds_behind_post_intent_waiters(self):
        authority = await self.use_signed_core()
        expiring = await self.retained("light.expiring")
        plan = self.service._load(
            self.service.task_repository.get(expiring["public_task_id"]).plan_id
        )
        waiting = [
            (await self.stop_after_intent(f"light.waiter_{index:02d}"))[1]
            for index in range(WAITERS)
        ]
        self.clock[0] = f3_runtime_module._dispatch_authority_expiry(plan) + timedelta(
            seconds=f3_runtime_module.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS + 1
        )
        self.open_window(authority)
        before = {item["child_id"]: self.record(item).to_dict() for item in waiting}
        await self.sweeps(3)
        self.assertEqual(
            {item["child_id"]: self.record(item).to_dict() for item in waiting}, before
        )
        self.assertTrue(self.record(expiring).terminal)
        self.assertEqual(self.record(expiring).normalized_outcome, "preflight_rejected")
        self.assertEqual(self.ws.writes(), [])


if __name__ == "__main__":
    unittest.main()
