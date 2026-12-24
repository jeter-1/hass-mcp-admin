"""HAMCP-797 (F-A): a sent child whose plan or parent task record is gone.

A record proven missing no longer stops recovery: the child settles to manual
review without a read or a send. Its lock is released only when its capability
can never be an undo; every other child keeps the keys its declaration names,
as a real conflict hold. A corrupt or unreadable record proves nothing.
"""

from __future__ import annotations

from datetime import timedelta
import os
import time
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.models import parse_timestamp
from ha_mcp_engineering.f3_runtime import registry, runtime as runtime_module


class _Crash(BaseException):
    pass


class _MissingPlan(stranded._StrandedFamilyHarness):
    SCRIPT_KEY = "script:set_hvac_comfort"

    def plan_path(self, plan_id):
        (path,) = (self.root / "plans").rglob(f"{plan_id}.json")
        return path

    async def sent_script(self):
        """A sent script change (undo-capable), its parent ended."""

        task_id = await self._dispatch_script_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        return child_id, self.plan_path(parent.plan_id), parent.plan_id

    async def finished_with_lock(self, plan):
        """A verified child whose lock release never reached the disk."""

        with patch.object(
            self.runtime.locks, "release", side_effect=lambda *_a, **_k: None
        ):
            result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        (declaration,) = self.runtime.children.declarations_for_task(
            result["task_id"]
        )
        self.assertTrue(self.keys(declaration["child_id"]))
        self.clock[0] += timedelta(days=2)
        return declaration["child_id"], self.plan_path(plan["plan_id"])

    async def finished_script(self):
        plan = await self._script_plan()
        await self.approve(plan)
        return await self.finished_with_lock(plan)

    async def sent_helper(self):
        """A sent helper state change (never an undo), its parent ended."""

        task_id = await self._dispatch_helper_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        return child_id, self.plan_path(parent.plan_id), task_id

    async def sent_undo(self):
        """A sent ordinary rollback without an inverse marker, parent ended."""

        created = await self.create_automation_plan()
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"]
        )
        plan = self.service._load(undo["rollback_plan_id"])
        undo = {
            "plan_id": plan.plan_id,
            "plan_hash": self.service.plan_hash(plan),
        }
        await self.approve(undo)
        forward, read = len(self.gateway.writes()), self.gateway.read

        async def read_until_the_undo(*target):
            if len(self.gateway.writes()) > forward:
                raise RuntimeError("synthetic readback unavailable")
            return await read(*target)

        self.gateway.read = read_until_the_undo
        result = await self.service.apply(undo["plan_id"], undo["plan_hash"])
        child_id, _parent = await self._strand(result["task_id"])
        return child_id, self.plan_path(undo["plan_id"]), result["task_id"]

    def task_path(self, task_id):
        return self.service.task_repository._path(task_id)

    def traffic(self):
        return (
            len(self.gateway.calls),
            self.helper.post_write_reads,
            self.helper.dispatch_count,
        )

    def rows(self, child_id):
        return [
            item.to_dict()
            for item in self.runtime.locks.records()
            if item.task_id == child_id
        ]

    def edit_rows(self, child_id, edit):
        def mutate(state):
            state["next_generation"] += 2000
            for item in state["records"]:
                if item.task_id == child_id:
                    edit(item)
            return None, True

        self.runtime.locks._transact(mutate)

    def assert_settled(self, child_id):
        child = self.runtime.children.get(child_id)
        self.assertTrue(child.terminal, child.normalized_outcome)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertIn("terminal_parent_unverified", str(child.to_dict()))
        self.assertEqual(1, child.dispatch_count)
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    def assert_held(self, child_id):
        """A real hold on exactly the declared keys, with stored tokens."""

        declared = set(
            self.runtime.children.declaration(child_id)["selective_hold_keys"]
        )
        rows = [
            item
            for item in self.runtime.locks.records()
            if item.task_id == child_id
        ]
        self.assertEqual(declared, {item.key for item in rows})
        self.assertTrue(all(item.conflict_hold for item in rows), rows)
        self.assertEqual(
            {(item.key, item.generation) for item in rows},
            {
                (item["key"], item["generation"])
                for item in self.runtime.children.runtime(child_id)[
                    "selective_hold_tokens"
                ]
            },
        )

    def keys(self, child_id):
        return {
            item.key
            for item in self.runtime.locks.records()
            if item.task_id == child_id
        }

    def release(self, child_id):
        """The ordinary release of the child's own locks."""

        return self.runtime.locks.release(
            self.runtime._observed_lock_handle(
                [i for i in self.runtime.locks.records() if i.task_id == child_id],
                runtime_module.PRODUCTION_LOCK_TIMING,
            )
        )

    def hold_without_sources(self, child_id):
        children = self.runtime.children
        self.runtime._hold_without_sources(
            children.declaration(child_id), children.get(child_id), now=self.clock[0]
        )

    def scan(self, child_id):
        """The scan of ended work alone, without the steps after it."""

        return self.runtime._reconcile_orphaned_children(
            declarations=(self.runtime.children.declaration(child_id),),
            now=self.clock[0],
            sweep_started=time.monotonic(),
            transition_limit=4,
        )

    async def recover(self, trigger="periodic"):
        self.clock[0] += timedelta(seconds=301)
        await self.runtime.recover_once(trigger)


class ProvenMissingPlanTests(_MissingPlan):
    async def test_startup_and_later_passes_settle_and_hold_the_target(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        before = self.traffic()
        self._compose()
        await self.recover("startup")
        await self.recover()
        self.assertEqual(before, self.traffic())
        self.assert_settled(child_id)
        self.assert_held(child_id)
        self.assertEqual({self.SCRIPT_KEY}, self.keys(child_id))

    async def test_an_unrelated_change_succeeds_and_the_target_stays_held(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        await self.recover()
        result, writes = await self._unrelated_apply()
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assertEqual(1, writes)
        self.assert_held(child_id)

    async def test_a_child_that_is_never_an_undo_settles_and_is_released(self):
        child_id, path, _task_id = await self.sent_helper()
        path.unlink()
        before = self.traffic()
        await self.recover()
        self.assertEqual(before, self.traffic())
        self.assert_settled(child_id)
        self.assertEqual(set(), self.keys(child_id))

    async def test_a_capability_not_on_the_list_is_held(self):
        child_id, path, _task_id = await self.sent_helper()
        path.unlink()
        with patch.object(
            runtime_module, "_NEVER_AN_UNDO_CAPABILITIES", frozenset()
        ):
            await self.recover()
        self.assert_settled(child_id)
        self.assert_held(child_id)

    async def test_nothing_settles_before_the_childs_own_deadline(self):
        task_id = await self._dispatch_script_observing(failed_reads=50)
        (declaration,) = self.runtime.children.declarations_for_task(task_id)
        with patch.object(
            self.service,
            "_f3_owns_post_dispatch_reconciliation",
            return_value=False,
        ):
            await self.service.reconcile_execution_tasks(trigger="periodic")
        parent = self.service.task_repository.get(task_id)
        self.assertEqual("manual_review_required", parent.state.value)
        self.plan_path(parent.plan_id).unlink()
        rows = self.rows(declaration["child_id"])
        self.clock[0] += timedelta(seconds=60)
        await self.runtime.recover_once("periodic")
        self.assertFalse(
            self.runtime.children.get(declaration["child_id"]).terminal
        )
        self.assertEqual(rows, self.rows(declaration["child_id"]))

    async def test_a_finished_child_that_no_undo_can_own_is_released(self):
        child_id, path = await self.finished_with_lock(await self._helper_plan())
        path.unlink()
        await self.recover()
        self.assertEqual(set(), self.keys(child_id))

    async def test_a_finished_undo_capable_child_keeps_its_target_lock(self):
        child_id, path = await self.finished_script()
        path.unlink()
        await self.recover()
        self.assert_held(child_id)

    async def test_health_shows_a_finished_child_that_still_holds_a_lock(self):
        child_id, path = await self.finished_script()
        path.unlink()
        self.assertEqual(
            [child_id],
            [item["child_id"] for item in self.runtime._reconciliation_items()],
        )
        self.runtime.health()
        self.assertEqual({}, dict(self.runtime._readiness_faults))


class HoldSafetyTests(_MissingPlan):
    """The hold is exact, survives a crash, and never beats a live owner."""

    async def test_a_crash_before_the_tokens_are_stored_heals_at_startup(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        update = self.runtime.children.update_runtime

        def crash(identifier, *, changes, **options):
            if changes.get("selective_hold_tokens"):
                raise _Crash()
            return update(identifier, changes=changes, **options)

        with patch.object(
            self.runtime.children, "update_runtime", side_effect=crash
        ):
            with self.assertRaises(_Crash):
                await self.recover()
        self._compose()
        await self.recover("startup")
        await self.recover()
        self.assert_settled(child_id)
        self.assert_held(child_id)

    async def test_a_lease_renewed_just_before_the_promotion_wins(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        promote = self.runtime.locks.promote_selective_conflict_hold
        called = []

        def renewed_first(*args, **options):
            called.append(True)
            until = (self.clock[0] + timedelta(seconds=60)).isoformat()
            self.edit_rows(
                child_id, lambda item: setattr(item, "lease_expires_at", until)
            )
            return promote(*args, **options)

        keys = self.keys(child_id)
        with patch.object(
            self.runtime.locks,
            "promote_selective_conflict_hold",
            side_effect=renewed_first,
        ):
            await self.recover()
        self.assertTrue(called)
        self.assertEqual(keys, self.keys(child_id))
        self.assertFalse(
            any(item["conflict_hold"] for item in self.rows(child_id))
        )
        self.assertEqual(
            [], self.runtime.children.runtime(child_id)["selective_hold_tokens"]
        )

    async def test_locks_with_another_token_are_left_alone(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()

        def later_generation(item):
            item.generation += 1000

        self.edit_rows(child_id, later_generation)
        rows = self.rows(child_id)
        await self.recover()
        await self.recover()
        self.assertEqual(rows, self.rows(child_id))
        self.assertEqual(
            [], self.runtime.children.runtime(child_id)["selective_hold_tokens"]
        )


    async def test_an_ordinary_release_leaves_the_locks_of_a_sent_child(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        rows = self.rows(child_id)
        self.assertEqual((), self.release(child_id))
        self.assertEqual(rows, self.rows(child_id))

    async def test_an_open_child_gets_no_hold(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        rows = self.rows(child_id)
        self.hold_without_sources(child_id)
        self.assertEqual(rows, self.rows(child_id))

    async def test_a_child_whose_release_is_not_finished_gets_no_hold(self):
        child_id, path = await self.finished_script()
        path.unlink()
        rows, children = self.rows(child_id), self.runtime.children
        for marker in (
            runtime_module.TERMINAL_PARENT_CLEANUP_PENDING, "transition_processed"
        ):
            self.assertEqual(rows, self.rows(child_id))
            children.update_runtime(
                child_id, changes={"reconciliation_result": marker}
            )
            self.hold_without_sources(child_id)
        self.assert_held(child_id)

    async def test_a_finished_child_gets_its_hold_only_when_all_is_over(self):
        child_id, path = await self.finished_script()
        path.unlink()
        rows, children, now = self.rows(child_id), self.runtime.children, self.clock[0]
        deadline = children.get(child_id).dispatch_intent["evidence_deadline"]
        with self.subTest("before its deadline"):
            self.clock[0] = parse_timestamp(
                deadline, field_name="evidence_deadline"
            ) - timedelta(seconds=1)
            with patch.object(self.runtime, "_finish_hold") as finish:
                self.hold_without_sources(child_id)
            finish.assert_not_called()
            self.assertEqual(rows, self.rows(child_id))
        self.clock[0] = now
        with self.subTest("under an active parent"), patch.object(
            self.runtime, "_parent_ended_or_missing", return_value=False
        ):
            self.hold_without_sources(child_id)
            self.assertEqual(rows, self.rows(child_id))
        released = {**children.runtime(child_id), "hold_release_authority": {}}
        with self.subTest("already released"), patch.object(
            children, "runtime", return_value=released
        ):
            self.hold_without_sources(child_id)
            self.assertEqual(rows, self.rows(child_id))
        self.hold_without_sources(child_id)
        self.assert_held(child_id)

    async def test_a_sent_child_is_no_unsent_one(self):
        child_id, path = await self.finished_script()
        path.unlink()
        children = self.runtime.children
        self.assertIsNotNone(children.get(child_id).dispatch_intent)
        self.assertIsNone(
            self.runtime._unsent_lock_step(
                children.declaration(child_id),
                children.get(child_id),
                self.runtime.locks.records(),
            )
        )

    async def test_a_child_without_a_record_keeps_its_locks(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        rows = self.rows(child_id)
        with patch.object(self.runtime.children, "get", return_value=None):
            self.assertEqual((), self.release(child_id))
        self.assertEqual(rows, self.rows(child_id))


class MarkedCleanupTests(_MissingPlan):
    """The plan of a finished child with the release mark is gone."""

    def mark(self, child_id):
        children = self.runtime.children
        children.settle_unread_child(
            child_id,
            expected_claim_generation=children.get(child_id).claim_generation,
            reason_code="terminal_parent_unverified",
            now=self.clock[0],
        )
        children.update_runtime(
            child_id,
            changes={
                "reconciliation_result": runtime_module.TERMINAL_PARENT_CLEANUP_PENDING
            },
        )

    async def test_the_cleanup_step_leaves_what_may_be_an_undo(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        self.mark(child_id)
        rows, runtime = self.rows(child_id), self.runtime
        runtime._finish_terminal_parent_child_cleanup(
            runtime.children.declaration(child_id), now=self.clock[0]
        )
        self.assertEqual(rows, self.rows(child_id))
        self.assertFalse(runtime._terminal_parent_cleanup_marked(child_id))
        self.assertEqual({}, dict(runtime._readiness_faults))

    async def released(self, gone):
        child_id, plan, task_id = await self.sent_helper()
        (plan if gone == "plan" else self.task_path(task_id)).unlink()
        self.mark(child_id)
        with patch.object(self.runtime, "_settle_unread_child") as settle:
            await self.recover()
        settle.assert_not_called()
        self.assert_settled(child_id)
        self.assertEqual(set(), self.keys(child_id))

    async def test_without_its_plan_it_is_released_and_not_ended_twice(self):
        await self.released("plan")

    async def test_without_its_task_it_is_released_and_not_ended_twice(self):
        await self.released("task")


class ProvenMissingTaskTests(_MissingPlan):
    """The parent task record is gone; the plan may still be there."""

    async def settle(self, child_id, *paths):
        for path in paths:
            path.unlink()
        before = self.traffic()
        self._compose()
        await self.recover("startup")
        await self.recover()
        self.assertEqual(before, self.traffic())
        self.assert_settled(child_id)

    async def test_an_ordinary_change_settles_and_is_released(self):
        child_id, _path, plan_id = await self.sent_script()
        task = self.service.task_repository.get_for_plan(plan_id).task_id
        await self.settle(child_id, self.task_path(task))
        self.assertEqual(set(), self.keys(child_id))

    async def test_an_unmarked_undo_settles_and_is_held(self):
        child_id, _path, task_id = await self.sent_undo()
        await self.settle(child_id, self.task_path(task_id))
        self.assert_held(child_id)

    async def test_without_plan_and_task_an_undo_capable_child_is_held(self):
        child_id, path, plan_id = await self.sent_script()
        task = self.service.task_repository.get_for_plan(plan_id).task_id
        await self.settle(child_id, path, self.task_path(task))
        self.assert_held(child_id)

    async def test_a_sent_child_before_its_deadline_is_not_ended_as_unsent(self):
        child_id, path, plan_id = await self.sent_script()
        task = self.service.task_repository.get_for_plan(plan_id).task_id
        for gone in (path, self.task_path(task)):
            gone.unlink()
        children = self.runtime.children
        record = children.get(child_id)
        self.assertIsNotNone(record.dispatch_intent)
        self.clock[0] = parse_timestamp(
            record.dispatch_intent["evidence_deadline"],
            field_name="evidence_deadline",
        ) - timedelta(seconds=1)
        # Its claim is over already; only its deadline is still to come.
        record.claim_expires_at = (
            self.clock[0] - timedelta(seconds=1)
        ).isoformat()
        rows, names = self.rows(child_id), children.terminal_obligation_names()
        with patch.object(children, "get", return_value=record):
            self.scan(child_id)
        self.assertEqual(names, children.terminal_obligation_names())
        self.assertEqual(rows, self.rows(child_id))
        self.assertFalse(children.get(child_id).terminal)

    async def test_a_corrupt_task_is_not_missing(self):
        child_id, path, plan_id = await self.sent_script()
        task = self.service.task_repository.get_for_plan(plan_id).task_id
        path.unlink()
        self.task_path(task).write_text("{", encoding="utf-8")
        rows = self.rows(child_id)
        for number in (1, 2):
            with self.subTest(number=number):
                with self.assertRaises(Exception):
                    await self.recover()
                self.assertFalse(self.runtime.children.get(child_id).terminal)
                self.assertEqual(rows, self.rows(child_id))


    async def test_a_plan_that_owns_another_task_has_one(self):
        child_id, _path, plan_id = await self.sent_script()
        tasks = self.service.task_repository
        path = self.task_path(tasks.get_for_plan(plan_id).task_id)
        declaration = {
            **self.runtime.children.declaration(child_id),
            "public_task_id": "f" * 32,
        }
        self.assertEqual(frozenset(), self.runtime._missing_sources(declaration))
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(GovernanceError):
            self.runtime._missing_sources(declaration)
        # The question alone moves no damaged file.
        self.assertTrue(path.exists())
        with self.assertRaises(Exception):
            tasks.get(self.runtime.children.declaration(child_id)["public_task_id"])
        self.assertFalse(path.exists())
        with self.assertRaises(GovernanceError):
            self.runtime._missing_sources(declaration)

    async def test_only_a_child_whose_task_is_proven_gone_is_counted(self):
        child_id, path, task_id = await self.sent_helper()
        count = self.runtime._pending_obligation_count
        self.assertTrue(self.keys(child_id))
        self.assertEqual(0, count())
        with patch.object(
            self.service.task_repository, "f3_task_ids", return_value=()
        ):
            self.assertEqual(0, count())
            path.unlink()
            self.task_path(task_id).unlink()
            self.assertEqual(1, count())

    async def test_asking_for_a_damaged_task_moves_nothing(self):
        child_id, _path, plan_id = await self.sent_script()
        path = self.task_path(self.service.task_repository.get_for_plan(plan_id).task_id)
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(GovernanceError):
            self.runtime._missing_sources(self.runtime.children.declaration(child_id))
        self.assertTrue(path.exists())


class NeverAnUndoListTests(unittest.TestCase):
    """A closed list: a new capability is held until somebody decides."""

    def test_the_list_is_exactly_two_registered_capabilities(self):
        listed = runtime_module._NEVER_AN_UNDO_CAPABILITIES
        self.assertEqual(
            {"set_exact_input_boolean_state", "update_existing_dashboard"},
            set(listed),
        )
        self.assertEqual(
            {
                registry.HELPER_STATE_REGISTRATION[0],
                runtime_module.DASHBOARD_CAPABILITY_ID,
            },
            set(listed),
        )
        self.assertFalse(
            listed & set(runtime_module._INVERSE_LOCK_CAPABILITIES)
        )


class NotProvenMissingTests(_MissingPlan):
    async def assert_each_pass_fails(self, child_id, passes):
        held = self.keys(child_id)
        for number in range(1, passes + 1):
            with self.subTest(number=number):
                with self.assertRaises(GovernanceError):
                    await self.recover()
                self.assertEqual(held, self.keys(child_id))

    async def test_a_parent_not_found_once_settles_nothing(self):
        child_id, path, _plan_id = await self.sent_script()
        path.unlink()
        rows = self.rows(child_id)
        with patch.object(self.service.task_repository, "get", return_value=None):
            self.scan(child_id)
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        self.assertEqual(rows, self.rows(child_id))
        self.scan(child_id)
        self.assert_settled(child_id)

    async def test_not_found_once_is_no_proof(self):
        child_id, _path, _plan_id = await self.sent_script()
        rows = self.rows(child_id)
        with patch.object(
            self.runtime,
            "_inverse_lock_context",
            side_effect=GovernanceError(ErrorCode.CHANGE_PLAN_NOT_FOUND),
        ):
            with self.assertRaises(GovernanceError):
                self.release(child_id)
        self.assertEqual(rows, self.rows(child_id))

    async def test_a_corrupt_plan_fails_the_first_and_the_second_pass(self):
        child_id, path, _plan_id = await self.sent_script()
        path.write_text("{", encoding="utf-8")
        await self.assert_each_pass_fails(child_id, 2)

    async def test_a_plan_already_quarantined_still_fails_the_pass(self):
        child_id, path, plan_id = await self.sent_script()
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(Exception):
            self.service.repository.get(plan_id)
        self.assertFalse(path.exists())
        await self.assert_each_pass_fails(child_id, 1)

    @unittest.skipIf(os.geteuid() == 0, "root ignores file modes")
    async def test_an_unreadable_plan_fails_the_pass_until_it_is_readable(self):
        child_id, path, _plan_id = await self.sent_script()
        path.chmod(0)
        self.addCleanup(lambda: path.exists() and path.chmod(0o600))
        await self.assert_each_pass_fails(child_id, 2)
        path.chmod(0o600)
        await self.recover()


if __name__ == "__main__":
    unittest.main()
