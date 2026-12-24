"""HAMCP-797 (R2): each guard of the Core restart wait, on its own.

``test_hamcp797_window_recovery`` and ``_limits`` show the waits and their
limits. Some guards there stand behind another one, so these tests reach each
of them directly: the window that opens between two steps of one sweep, the
child that was never sent beside one that was, and what a refusal says.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_window_limits as limits
from tests.support.core_signed_reference_required import signed_reference_required

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3.models import parse_timestamp
from ha_mcp_engineering.f3.persistence import ExecutionStorageError
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.f3_runtime.runtime import (
    TERMINAL_PARENT_CLEANUP_PENDING,
    TERMINAL_PARENT_READBACK_RESULT,
)

SECOND = timedelta(seconds=1)


@signed_reference_required
class RaceTests(limits._Limits):
    """Core's authority goes away after the wait check, before the read."""

    async def lost_at_the_read(self, change):
        """One sweep between claim end and deadline; ``change`` runs in it."""

        children = self.runtime.children
        preflight = children.record_preflight

        def slow_preflight(*args, **kwargs):
            # The intent comes after the claim, so the claim runs out first.
            result = preflight(*args, **kwargs)
            self.clock[0] += timedelta(seconds=10)
            return result

        with patch.object(children, "record_preflight", slow_preflight):
            _created, declaration = await self.stop_after_intent()
        record = self.record(declaration)
        self.clock[0] = SECOND + parse_timestamp(
            record.claim_expires_at, field_name="claim_expires_at"
        )
        deadline = parse_timestamp(
            record.dispatch_intent["evidence_deadline"], field_name="evidence_deadline"
        )
        self.assertLess(self.clock[0], deadline)
        core, execute, results = self.runtime.core_runtime, self.runtime._execute_child, []

        def lost(*_args, **_kwargs):
            change(deadline)
            return None

        async def spy(*args, **kwargs):
            results.append(await execute(*args, **kwargs))
            return results[-1]

        with (
            patch.object(core, "acquire_f3", lost),
            patch.object(self.runtime, "_execute_child", spy),
        ):
            await self.runtime.recover_once("periodic")
        (result,) = results
        return declaration, result

    async def test_the_wait_is_named(self):
        authority = await self.use_signed_core()
        declaration, result = await self.lost_at_the_read(
            lambda _deadline: self.open_window(authority)
        )
        self.assertIn("recovery_waiting_for_core", result.diagnostic_codes)
        self.assertFalse(self.record(declaration).terminal)

    async def test_another_family_waits_before_its_deadline(self):
        authority = await self.use_signed_core()
        with limits.without_the_final_read():
            declaration, result = await self.lost_at_the_read(
                lambda _deadline: self.open_window(authority)
            )
        record = self.record(declaration)
        self.assertFalse(record.terminal, record.normalized_outcome)
        self.assertEqual(0, record.observation_attempts)
        self.assertIn("recovery_waiting_for_core", result.diagnostic_codes)

    async def test_another_family_ends_when_its_deadline_passes_meanwhile(self):
        authority = await self.use_signed_core()

        def too_late(deadline):
            self.open_window(authority)
            self.clock[0] = deadline + SECOND

        with limits.without_the_final_read():
            declaration, _result = await self.lost_at_the_read(too_late)
        record = self.record(declaration)
        self.assertTrue(record.terminal)
        self.assertEqual("manual_review_required", record.normalized_outcome)

    async def test_without_a_window_it_is_manual_review_as_before(self):
        await self.use_signed_core()
        declaration, _result = await self.lost_at_the_read(lambda _deadline: None)
        record = self.record(declaration)
        self.assertTrue(record.terminal)
        self.assertEqual("manual_review_required", record.normalized_outcome)
        self.assertIn(
            "core_verification_authority_unavailable",
            {code for event in record.events for code in event["diagnostic_codes"]},
        )


@signed_reference_required
class FinishedParentTests(limits._Limits):
    async def test_the_window_opens_after_the_child_was_chosen(self):
        authority = await self.use_signed_core()
        (declaration,) = await self.sent(1)
        await self.end_parents()
        self.open_window(authority)
        children, child_id = self.runtime.children, declaration["child_id"]
        before = (self.record(declaration).to_dict(), children.runtime(child_id))
        calls = self.ha_calls()
        (current,) = children.declarations_for_task(declaration["public_task_id"])
        with self.no_preparation():
            self.assertFalse(
                await self.runtime._recover_terminal_parent_child(
                    current, now=self.clock[0]
                )
            )
        self.assertEqual(
            before, (self.record(declaration).to_dict(), children.runtime(child_id))
        )
        self.assertEqual(calls, self.ha_calls())
        self.assertEqual({}, self.runtime._readiness_faults)

    async def test_locks_of_a_settled_child_are_released_in_the_window(self):
        """That cleanup reads nothing, so it needs no Core."""

        authority = await self.use_signed_core()
        (declaration,) = await self.sent(1)
        await self.end_parents()
        with patch.object(
            type(self.runtime.locks),
            "release",
            side_effect=LockStorageError("synthetic release failure"),
        ):
            await self.recover()
        child_id = declaration["child_id"]
        self.assertTrue(self.record(declaration).terminal)
        self.assertEqual(
            TERMINAL_PARENT_CLEANUP_PENDING,
            self.runtime.children.runtime(child_id)["reconciliation_result"],
        )
        self.assertTrue(self.runtime.locks.records())
        self.open_window(authority)
        calls = self.ha_calls()
        self.clock[0] += timedelta(minutes=6)
        await self.recover()
        self.assertEqual((), self.runtime.locks.records())
        # The cleanup itself ran, not only the release of expired leases.
        self.assertEqual(
            TERMINAL_PARENT_READBACK_RESULT,
            self.runtime.children.runtime(child_id)["reconciliation_result"],
        )
        self.assertEqual(calls, self.ha_calls())


@signed_reference_required
class SchedulingTests(limits._Limits):
    async def test_a_checkpointed_child_waits_unchanged(self):
        authority = await self.use_signed_core()
        waiting = await self.sent(2)
        self.no_time_limit()
        # An earlier sweep stopped after it had stored its choice.
        children = self.runtime.children
        children.replace_active_recovery_checkpoint(
            expected=children.active_recovery_checkpoint(),
            next_checkpoint=children.active_recovery_checkpoint_for_candidates(waiting),
        )
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before = self.records_of(waiting)
        result = await self.recover()
        self.assertEqual(before, self.records_of(waiting))
        self.assertEqual(0, result["recovery_transitions"])
        self.assertIsNone(children.active_recovery_checkpoint())

    async def test_a_window_that_opens_inside_the_sweep(self):
        """After the waiting children were set aside, before the pass."""

        authority = await self.use_signed_core()
        waiting = await self.sent(2)
        self.no_time_limit()
        self.clock[0] += timedelta(minutes=5)
        before = self.records_of(waiting)
        aside = self.runtime._set_waiters_aside

        def then_it_opens(*args, **kwargs):
            parts = aside(*args, **kwargs)
            self.open_window(authority)
            return parts

        with patch.object(self.runtime, "_set_waiters_aside", then_it_opens):
            result = await self.recover()
        self.assertEqual(before, self.records_of(waiting))
        self.assertEqual(0, result["recovery_transitions"])
        self.assertIsNone(self.runtime.children.active_recovery_checkpoint())
        # Both were looked at, so other tasks are next.
        self.assertIsNotNone(self.cursor())

    async def test_all_are_read_in_the_first_sweep_after_the_window(self):
        """Also those before the one where the last sweep stopped."""

        authority = await self.use_signed_core()
        waiting = await self.sent(4)
        self.no_time_limit()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        with limits.limit(3):
            await self.recover()
        await self.restore(authority)
        await self.recover()
        for declaration in waiting:
            self.assertTrue(self.record(declaration).terminal)

    def admit_only(self, *declarations):
        plans = {item["plan_id"] for item in declarations}
        return patch.object(
            self.runtime, "_entry_admitted", lambda plan: plan.plan_id in plans
        )

    async def test_after_the_window_an_unsent_child_holds_the_cursor_again(self):
        authority = await self.use_signed_core()
        first, second = sorted(
            [await self.retained("light.one"), await self.retained("light.two")],
            key=lambda item: item["public_task_id"],
        )
        self.no_time_limit()
        self.open_window(authority)
        with self.admit_only(second):
            await self.recover()
        self.assertIsNone(self.cursor())
        self.assertEqual({second["child_id"]}, self.runtime._waiters_seen)
        await self.restore(authority)
        # This sweep has room for the first one only.
        with patch.object(f3_runtime, "RECOVERY_BATCH_SIZE", 1):
            await self.recover()
        self.assertTrue(self.record(first).terminal)
        self.assertIsNone(self.record(second))
        self.assertIsNone(self.cursor())

    async def test_what_was_seen_before_the_cursor_moved_counts_no_longer(self):
        authority = await self.use_signed_core()
        waiting = [await self.retained(f"light.unsent_{i}") for i in range(3)]
        self.no_time_limit()
        self.open_window(authority)
        await self.recover()
        moved = self.cursor()
        (last,) = [
            item
            for item in waiting
            if item["public_task_id"] == moved["public_task_id"]
        ]
        # That task is gone, so the next page ends at another one.
        await self.end_parents([last])
        with limits.limit(1):
            await self.recover()
            self.assertEqual(moved, self.cursor())
            await self.recover()
        self.assertNotEqual(moved, self.cursor())


@signed_reference_required
class ReapplyTests(limits._Limits):
    def assert_refused(self, error, *, sent):
        details = error.details
        self.assertEqual(window.RECOVERING, details["reason_code"])
        self.assertIs(error.retryable, True)
        self.assertIs(details["execution_state_persisted"], True)
        self.assertIs(details["provider_dispatch_occurred"], sent)

    async def test_the_refusal_says_that_it_was_sent(self):
        authority = await self.use_signed_core()
        created, _declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        with self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assert_refused(refused.exception, sent=True)

    async def test_a_later_step_that_stopped_before_its_send(self):
        """The first step was sent and verified, the second only started."""

        authority = await self.use_signed_core()
        for entity_id in (window.PORCH, window.HALL):
            self.add_entity(entity_id)
        created = await self.service.create_entity_availability_exposure_plan(
            {"operation": "disable", "entity_ids": [window.PORCH, window.HALL]}
        )
        await self.approve(created)
        children = self.runtime.children
        commit, commits = children.commit_dispatch_intent, []

        def stop_at_the_second(*args, **kwargs):
            commits.append(args)
            if len(commits) == 2:
                raise asyncio.CancelledError("synthetic stop before the intent")
            return commit(*args, **kwargs)

        with patch.object(children, "commit_dispatch_intent", stop_at_the_second):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        first, second = children.declarations_for_task(task.task_id)
        self.assertEqual("succeeded_verified", self.record(first).normalized_outcome)
        self.assertIsNone(self.record(second).dispatch_intent)
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before, calls = self.records_of((first, second)), self.ha_calls()
        with self.no_preparation(), self.assertRaises(GovernanceError) as refused:
            await self.apply(created)
        self.assert_refused(refused.exception, sent=True)
        self.assertEqual(before, self.records_of((first, second)))
        self.assertEqual(calls, self.ha_calls())

    async def test_the_winner_of_a_collision_that_was_never_sent(self):
        """Another run only stored the task; this one adds nothing to it."""

        authority = await self.use_signed_core()
        created = await self.approved_rename("light.unsent")
        plan = self.service._load(created["plan_id"])
        self.open_window(authority)
        initialize = self.runtime._initialize

        async def stored_by_another_run(*args, **kwargs):
            await initialize(*args, **kwargs)
            raise ExecutionStorageError("synthetic collision")

        with (
            patch.object(self.runtime, "_initialize", stored_by_another_run),
            patch.object(self.runtime, "_refuse_unadmitted_entry", lambda _plan: None),
            # The window opens only after this run has passed its own check.
            patch.object(self.runtime, "_refuse_core_recovery_window", lambda: None),
            self.no_preparation(),
            self.assertRaises(GovernanceError) as refused,
        ):
            await self.runtime._apply(plan, created["plan_hash"])
        self.assert_refused(refused.exception, sent=False)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        self.assertIsNone(self.record(declaration))
        self.assertEqual([], self.ws.writes())

    async def test_a_late_reapply_of_another_family_ends_as_before(self):
        """No final read and no readback-only pass where none is allowed."""

        await self.use_signed_core()
        created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        execute, modes = self.runtime._execute_child, []

        async def spy(*args, **kwargs):
            modes.append(kwargs.get("readback_only", False))
            return await execute(*args, **kwargs)

        with (
            limits.without_the_final_read(),
            patch.object(self.runtime, "_execute_child", spy),
        ):
            await self.apply(created)
        self.assertEqual([False], modes)
        record = self.record(declaration)
        self.assertEqual("manual_review_required", record.normalized_outcome)
        self.assertEqual(0, record.observation_attempts)
        self.assertEqual([], self.ws.writes())


if __name__ == "__main__":
    unittest.main()
