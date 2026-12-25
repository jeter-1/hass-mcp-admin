"""HAMCP-797: which sent child under an ended parent is held, and when.

The parent has ended, so no pass claims the child again. Every registered
capability is in exactly one class: one reviewed read, or a real hold without
a read. An undo is always held. Doubt settles and releases nothing. The child
is only settled after its own evidence deadline and with no live claim.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_settlement as settlement

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.f3_runtime.repository import ExecutionClaimLost
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
from ha_mcp_engineering.governance.configuration_rollback_eligibility import TRIGGER
from ha_mcp_engineering.governance.models import ChangeOperation

READ = {
    "set_exact_input_boolean_state": ChangeOperation.SET_INPUT_BOOLEAN_STATE,
    "set_exact_input_select_option": ChangeOperation.SET_INPUT_SELECT_OPTION,
    "update_existing_dashboard": ChangeOperation.UPDATE_DASHBOARD,
}
UNREADABLE = GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)


class _Child(settlement._OperationalChild):
    def file(self, declaration):
        name = self.runtime.children.terminal_obligation_name(declaration["child_id"])
        if name not in self.runtime.children.terminal_obligation_names():
            return None
        return self.runtime.children.terminal_obligation(name)

    def unreadable_plan(self):
        return patch.object(
            self.service, "_load_for_projection", side_effect=UNREADABLE
        )

    def scan(self):
        """One slice of the historical scan, without the active recovery."""

        return self.runtime._reconcile_orphaned_children(
            declarations=self.runtime.children.all_declarations(),
            now=self.clock(),
            sweep_started=0.0,
            transition_limit=8,
            monotonic=lambda: 0.0,
        )


class DispositionTests(_Child):
    def disposition(
        self, capability, adapter, operation, *, undo=False, plan_id="p", evidence=()
    ):
        plan = SimpleNamespace(
            plan_id=plan_id,
            operation=operation,
            operations=(
                SimpleNamespace(risk=SimpleNamespace(evidence=list(evidence))),
            ),
            caller_context={"rollback_source_plan_id": "earlier"} if undo else {},
        )
        with (
            patch.object(self.service, "_load_for_projection", return_value=plan),
            patch.object(self.service, "plan_hash", return_value="h"),
        ):
            return self.runtime._ended_parent_disposition(
                {"capability_id": capability, "plan_id": "p", "plan_hash": "h"},
                SimpleNamespace(adapter_id=adapter),
            )

    def test_the_two_held_sets_are_closed(self):
        self.assertEqual(
            {
                "create_full_home_assistant_backup",
                "reload_home_assistant_configuration_domain",
                "restart_installed_home_assistant_addon",
                "restart_engineering_addon_self",
                "restart_home_assistant_core",
            },
            f3_runtime._TIMED_HOLD_CAPABILITIES,
        )
        self.assertEqual(
            {
                "start_installed_home_assistant_addon",
                "stop_installed_home_assistant_addon",
                "update_installed_home_assistant_addon",
                "set_installed_home_assistant_addon_options",
            },
            f3_runtime._LASTING_HOLD_CAPABILITIES,
        )

    def test_every_registered_capability_has_one_answer(self):
        held = f3_runtime._TIMED_HOLD_CAPABILITIES | f3_runtime._LASTING_HOLD_CAPABILITIES
        seen = set()
        for entry in self.runtime.registry.entries:
            capability, adapter = entry.capability_id, entry.adapter_id
            operation = READ.get(capability, ChangeOperation.CONFIGURATION_PLAN)
            seen.add(capability)
            with self.subTest(capability=capability):
                self.assertEqual(
                    "hold" if capability in held else "readback",
                    self.disposition(capability, adapter, operation),
                )
                self.assertEqual(
                    "hold",
                    self.disposition(capability, adapter, operation, undo=True),
                )
                self.assertEqual(
                    "undetermined", self.disposition(capability, "other", operation)
                )
                self.assertEqual(
                    "undetermined",
                    self.disposition(capability, adapter, operation, plan_id="q"),
                )
        self.assertLessEqual(held, seen)

    def test_a_marked_undo_without_a_source_plan_is_held(self):
        operation = READ["set_exact_input_boolean_state"]
        for evidence, expected in (
            ((), "readback"),
            (({"trigger": "something_else"},), "readback"),
            (({"trigger": TRIGGER},), "hold"),
        ):
            with self.subTest(evidence=evidence):
                self.assertEqual(
                    expected,
                    self.disposition(
                        "set_exact_input_boolean_state",
                        "operational_administration",
                        operation,
                        evidence=evidence,
                    ),
                )

    def test_an_unknown_capability_is_undetermined(self):
        for adapter in ("configuration_operation", "operational_administration"):
            self.assertEqual(
                "undetermined",
                self.disposition(
                    "a_later_capability", adapter, ChangeOperation.CONFIGURATION_PLAN
                ),
            )


class SettlementTimeTests(_Child):
    async def test_not_before_its_own_deadline_and_not_with_a_live_claim(self):
        _task, declaration = await self.stranded_reload()
        record = self.child(declaration)
        deadline = f3_runtime.parse_timestamp(
            record.dispatch_intent["evidence_deadline"], field_name="deadline"
        )
        claim = f3_runtime.parse_timestamp(record.claim_expires_at, field_name="claim")
        last = max(deadline, claim)
        due = self.runtime._unread_settlement_due
        self.assertFalse(due(record, now=last - timedelta(seconds=1)))
        self.assertTrue(due(record, now=last))
        for field, moment in (("deadline", deadline), ("claim", claim)):
            later = {"deadline": claim, "claim": deadline}[field] + timedelta(days=9)
            changed = SimpleNamespace(
                dispatch_intent={
                    "evidence_deadline": (
                        later if field == "deadline" else deadline
                    ).isoformat()
                },
                claim_expires_at=(later if field == "claim" else claim).isoformat(),
            )
            with self.subTest(later=field):
                self.assertFalse(due(changed, now=max(moment, last)))

    async def test_a_scan_before_the_deadline_changes_nothing(self):
        _task, declaration = await self.stranded_reload()
        with patch.object(
            F3RuntimeIntegration, "_unread_settlement_due", return_value=False
        ):
            await self.sweeps(3)
        self.assertFalse(self.child(declaration).terminal)
        self.assertIsNone(self.file(declaration))
        self.assertFalse(any(i.conflict_hold for i in self.runtime.locks.records()))

    async def test_a_claim_taken_meanwhile_is_never_overtaken(self):
        _task, declaration = await self.stranded_reload()
        record = self.child(declaration)
        settle = self.runtime.children.settle_unread_child
        for generation, seconds in (
            (record.claim_generation + 1, 0),
            (record.claim_generation, -3 * 86_400),
        ):
            with self.subTest(generation=generation, seconds=seconds):
                with self.assertRaises(ExecutionClaimLost):
                    settle(
                        declaration["child_id"],
                        expected_claim_generation=generation,
                        reason_code="terminal_parent_unverified",
                        now=self.clock() + timedelta(seconds=seconds),
                    )
                self.assertEqual(record.to_dict(), self.child(declaration).to_dict())

    async def test_an_owner_that_is_still_running_is_fenced(self):
        _task, declaration = await self.stranded_reload()
        record = self.child(declaration)
        await self.sweeps(2)
        with self.assertRaises(ExecutionClaimLost):
            self.runtime.children.record_verification(
                declaration["child_id"],
                owner_id=record.execution_identity().owner_id,
                claim_generation=record.claim_generation,
                outcome="observing",
                terminal=False,
                now=self.clock(),
            )
        self.assertTrue(self.child(declaration).terminal)


class SettlementTests(_Child):
    async def test_the_last_readback_evidence_stays(self):
        _task, declaration = await self.stranded_reload()
        before = self.child(declaration)
        evidence = {"evidence_hash": "a" * 64, "mismatch_fields": ["state"]}
        self.runtime.children.record_verification(
            declaration["child_id"],
            owner_id=before.execution_identity().owner_id,
            claim_generation=before.claim_generation,
            outcome="observing",
            terminal=False,
            evidence=evidence,
            now=self.clock(),
        )
        await self.sweeps(2)
        self.assertEqual(
            {**evidence, "manual_review_reason_code": "terminal_parent_unverified"},
            self.child(declaration).evidence,
        )
        self.assertEqual(1, self.child(declaration).dispatch_count)

    async def test_the_file_is_written_before_the_child_ends(self):
        _task, declaration = await self.stranded_reload()
        seen = []

        def stop(*_args, **_kwargs):
            seen.append(self.file(declaration))
            raise stranded._Crash()

        with patch.object(self.runtime.children, "settle_unread_child", stop):
            with self.assertRaises(stranded._Crash):
                self.scan()
        self.assertEqual("child_settling", seen[0]["reason"])
        self.assertFalse(self.child(declaration).terminal)
        self.scan()
        self.assertTrue(self.child(declaration).terminal)

    async def test_a_stop_before_the_hold_is_finished_from_the_file(self):
        _task, declaration = await self.stranded_reload()
        # Still inside the 24 hours in which the hold is kept.
        self.clock.advance(days=-2, hours=2)
        with patch.object(
            F3RuntimeIntegration, "_finish_hold", side_effect=stranded._Crash()
        ):
            with self.assertRaises(stranded._Crash):
                self.scan()
        self.assertTrue(self.child(declaration).terminal)
        self.assertFalse(any(i.conflict_hold for i in self.runtime.locks.records()))
        name = self.runtime.children.terminal_obligation_name(declaration["child_id"])
        self.runtime._settle_terminal_obligation(name, now=self.clock())
        (row,) = self.runtime.locks.records()
        self.assertTrue(row.conflict_hold)
        self.assertEqual(
            [{"key": row.key, "generation": row.generation, "mode": row.mode}],
            self.runtime.children.runtime(declaration["child_id"])[
                "selective_hold_tokens"
            ],
        )

    async def test_a_refused_hold_is_counted_and_the_child_stays_settled(self):
        _task, declaration = await self.stranded_reload()
        with patch.object(
            F3RuntimeIntegration, "_finish_hold", side_effect=ValueError("synthetic")
        ):
            failures = self.runtime._sweep_failures
            result = self.scan()
        self.assertEqual(1, result["terminalized"])
        self.assertEqual(failures + 1, self.runtime._sweep_failures)
        self.assertTrue(self.child(declaration).terminal)
        self.scan()
        self.assertTrue(all(i.conflict_hold for i in self.runtime.locks.records()))

    async def test_an_unreadable_lock_store_keeps_the_file(self):
        _task, declaration = await self.stranded_reload()
        # Still inside the 24 hours in which the hold is kept.
        self.clock.advance(days=-2, hours=2)
        self.scan()
        name = self.runtime.children.terminal_obligation_name(declaration["child_id"])
        with patch.object(
            self.runtime.locks, "records", side_effect=LockStorageError("synthetic")
        ):
            for _ in range(3):
                self.clock.advance(hours=1)
                self.runtime._settle_terminal_obligation(name, now=self.clock())
        self.assertIsNotNone(self.file(declaration))


class UndeterminedTests(_Child):
    async def test_an_unreadable_plan_settles_nothing_until_it_can_be_read(self):
        task_id, declaration = await self.stranded_reload()
        rows, parent = self.runtime.locks.records(), self.parent_bytes(task_id)
        with self.unreadable_plan():
            for _ in range(3):
                self.scan()
        self.assertFalse(self.child(declaration).terminal)
        self.assertEqual(rows, self.runtime.locks.records())
        stored = self.file(declaration)
        self.assertEqual("undetermined", stored["disposition"])
        self.assertIsNone(stored["audit"]["next_eligible_at"])
        self.assertEqual({}, self.runtime._readiness_faults)
        self.scan()
        self.assertTrue(self.child(declaration).terminal)
        self.assertEqual("child_settling", self.file(declaration)["reason"])
        self.assertEqual(parent, self.parent_bytes(task_id))

    async def test_the_file_is_written_once(self):
        _task, declaration = await self.stranded_reload()
        with self.unreadable_plan():
            self.assertEqual(1, self.scan()["processed"])
            with patch.object(
                self.runtime.children, "write_terminal_obligation",
                side_effect=AssertionError("written again"),
            ):
                self.assertEqual(0, self.scan()["processed"])


class LeftoverCleanupStepTests(_Child):
    """The step that ends the locks of a child with the release mark."""

    async def marked(self):
        task_id, declaration = await self.stranded_reload()
        children = self.runtime.children
        children.settle_unread_child(
            declaration["child_id"],
            expected_claim_generation=self.child(declaration).claim_generation,
            reason_code="terminal_parent_unverified",
            now=self.clock(),
        )
        children.update_runtime(
            declaration["child_id"],
            changes={"reconciliation_result": f3_runtime.TERMINAL_PARENT_CLEANUP_PENDING},
        )
        return task_id, declaration

    def unchanged(self, declaration):
        rows = self.runtime.locks.records()
        self.assertTrue(rows)
        self.assertFalse(
            self.runtime._finish_terminal_parent_child_cleanup(
                declaration, now=self.clock()
            )
        )
        self.assertEqual(rows, self.runtime.locks.records())
        self.assertTrue(
            self.runtime._terminal_parent_cleanup_marked(declaration["child_id"])
        )

    async def test_a_family_that_is_never_read_keeps_its_locks(self):
        _task, declaration = await self.marked()
        self.unchanged(declaration)

    async def test_an_undetermined_child_keeps_its_locks(self):
        task_id, declaration = await self.marked()
        self.service.task_repository._path(task_id).unlink()
        with patch.object(
            F3RuntimeIntegration,
            "_ended_parent_disposition",
            return_value="undetermined",
        ), patch.object(
            F3RuntimeIntegration, "_terminal_parent_readback_family", return_value=True
        ):
            self.unchanged(declaration)


class LeftoverCleanupMarkTests(stranded._StrandedFamilyHarness):
    """An undo with the release mark of an earlier version."""

    async def test_an_open_one_is_held_without_a_read(self):
        await self._marked(False)

    async def test_a_finished_one_is_held_and_not_released(self):
        await self._marked(True)

    async def test_an_undo_is_not_read_after_its_parent_ended(self):
        task_id = await self._dispatch_script_observing(failed_reads=100)
        child_id, _parent = await self._strand(task_id)
        runtime = self.runtime
        (declaration,) = runtime.children.declarations_for_task(task_id)
        reads, rows = self.gateway.post_write_reads, runtime.locks.records()
        with patch.object(F3RuntimeIntegration, "_undoes_a_change", return_value=True):
            self.assertFalse(
                await runtime._recover_terminal_parent_child(
                    declaration, now=self.clock[0]
                )
            )
        self.assertEqual(reads, self.gateway.post_write_reads)
        self.assertEqual(rows, runtime.locks.records())
        self.assertFalse(runtime.children.get(child_id).terminal)
        self.assertFalse(runtime._terminal_parent_cleanup_marked(child_id))

    async def test_a_confirmed_undo_is_released(self):
        task_id = await self._dispatch_script_observing(failed_reads=100)
        child_id, _parent = await self._strand(task_id)
        runtime = self.runtime
        (declaration,) = runtime.children.declarations_for_task(task_id)
        self.gateway.fail_reads_after_write = 0
        with patch.object(runtime.locks, "release", return_value=()), patch.object(
            F3RuntimeIntegration, "_release_terminal_parent_child_locks",
            return_value=1,
        ):
            await runtime._recover_terminal_parent_child(
                declaration, now=self.clock[0]
            )
        record = runtime.children.get(child_id)
        self.assertEqual("succeeded_verified", record.normalized_outcome)
        self.assertTrue(runtime._terminal_parent_cleanup_marked(child_id))
        self.assertTrue(runtime.locks.records())
        with patch.object(F3RuntimeIntegration, "_undoes_a_change", return_value=True):
            runtime._finish_terminal_parent_child_cleanup(
                declaration, now=self.clock[0]
            )
        self.assertEqual((), tuple(runtime.locks.records()))
        self.assertFalse(runtime._terminal_parent_cleanup_marked(child_id))

    async def _marked(self, ended):
        self.gateway.fail_reads_after_write = 0
        task_id = await self._dispatch_script_observing(failed_reads=100)
        child_id, _parent = await self._strand(task_id)
        runtime = self.runtime
        (declaration,) = runtime.children.declarations_for_task(task_id)
        record = runtime.children.get(child_id)
        if ended:
            runtime.children.settle_unread_child(
                child_id,
                expected_claim_generation=record.claim_generation,
                reason_code="terminal_parent_unverified",
                now=self.clock[0],
            )
        runtime.children.update_runtime(
            child_id,
            changes={"reconciliation_result": f3_runtime.TERMINAL_PARENT_CLEANUP_PENDING},
        )
        reads = self.gateway.post_write_reads
        settle, marks = runtime.children.settle_unread_child, []

        def settled(identifier, **kwargs):
            marks.append(runtime.children.runtime(identifier)["reconciliation_result"])
            return settle(identifier, **kwargs)

        with patch.object(
            F3RuntimeIntegration, "_undoes_a_change", return_value=True
        ), patch.object(runtime.children, "settle_unread_child", settled):
            for _ in range(3):
                self.clock[0] += timedelta(seconds=301)
                await runtime.recover_once("periodic")
        self.assertTrue(runtime.children.get(child_id).terminal)
        # The release mark is gone before the child ends, not after.
        self.assertEqual([] if ended else ["transition_processed"], marks)
        self.assertEqual(reads, self.gateway.post_write_reads)
        rows = [i for i in runtime.locks.records() if i.task_id == child_id]
        self.assertTrue(rows)
        self.assertTrue(all(i.conflict_hold for i in rows), rows)
        self.assertEqual(
            {(i.key, i.generation) for i in rows},
            {
                (i["key"], i["generation"])
                for i in runtime.children.runtime(child_id)["selective_hold_tokens"]
            },
        )


if __name__ == "__main__":
    unittest.main()
