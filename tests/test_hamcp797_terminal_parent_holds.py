"""HAMCP-797 (C4): an add-on update or an undo under an ended parent is held.

Rule 1 releases the lock of five named operations only. Every other unlisted
family keeps a real conflict hold with its tokens stored, so the existing
administrator recheck and release still work on it. Nothing is sent again.
A hold that was lost and is made later is never timed out either (R220-02).
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp809_addon_update_service as update

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.locks import DurableLockError
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

setUpModule = update.setUpModule
tearDownModule = update.tearDownModule

PRINCIPAL = "home_assistant_admin_ingress:synthetic-admin"
SWEEPS = 3


class _Holds:
    def only_child(self, runtime, task_id):
        (declaration,) = runtime.children.declarations_for_task(task_id)
        return declaration

    async def end_the_parent(self, service, task_id):
        """The generic sweep ends the parent, as beta versions did."""

        with patch.object(
            service, "_f3_owns_post_dispatch_reconciliation", return_value=False
        ):
            await service.reconcile_execution_tasks(trigger="periodic")
        self.assertIn(
            service.task_repository.get(task_id).state, TERMINAL_TASK_STATES
        )

    def assert_held(self, runtime, declaration):
        child = runtime.children.get(declaration["child_id"])
        self.assertTrue(child.terminal, child.normalized_outcome)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        held = runtime.locks.records()
        self.assertTrue(held)
        self.assertTrue(all(item.conflict_hold for item in held), held)
        stored = runtime.children.runtime(declaration["child_id"])
        self.assertEqual(
            {(item.key, item.generation) for item in held},
            {
                (item["key"], item["generation"])
                for item in stored["selective_hold_tokens"]
            },
        )

    async def release(self, runtime, declaration):
        state = runtime.children.runtime(declaration["child_id"])
        return await runtime.reconcile_child(
            child_id=declaration["child_id"],
            action="release_hold_after_verified_resolution",
            record_generation=state["record_generation"],
            prepared_hash=declaration["prepared_operation_hash"],
            hold_generation_binding=",".join(
                f"{item['key']}:{item['generation']}"
                for item in state["selective_hold_tokens"]
            ),
            authorized_principal=PRINCIPAL,
        )


class _Update(update.F3AddonUpdateTests):
    """The add-on update fixture without its tests."""


for _name in dir(_Update):
    if _name.startswith("test_"):
        setattr(_Update, _name, None)


class AddonUpdateHoldTests(_Holds, _Update):
    async def held_update(self):
        self.supervisor.post_failure = update.sa.TransportFailure(
            sent=True, timeout=True
        )
        service, plan = await self.granted()
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        runtime = service.f3_runtime
        declaration = self.only_child(runtime, result["task_id"])
        self.clock.advance(seconds=1000)
        await self.end_the_parent(service, result["task_id"])
        self.assertFalse(runtime.children.get(declaration["child_id"]).terminal)
        self.clock.advance(days=2)
        sends = len(self.supervisor.posts)
        for _ in range(SWEEPS):
            self.clock.advance(seconds=30)
            await runtime.recover_once("periodic")
        self.assert_held(runtime, declaration)
        self.assertEqual(sends, len(self.supervisor.posts))
        self.supervisor.addons[update.SLUG]["version"] = "1.1.0"
        return runtime, declaration

    async def test_it_is_held_and_an_admin_can_release_it(self):
        """The read stores evidence itself, which must not refuse the release."""

        runtime, declaration = await self.held_update()
        sends = len(self.supervisor.posts)
        await self.release(runtime, declaration)
        self.assertEqual((), runtime.locks.records())
        self.assertEqual(sends, len(self.supervisor.posts))

    async def test_a_change_before_the_read_stores_its_evidence_refuses(self):
        runtime, declaration = await self.held_update()
        store, seen = runtime.children.update_runtime, []

        def changed_first(child_id, *, changes, **kwargs):
            if "operation_evidence" in changes:
                seen.append(child_id)
                store(child_id, changes={"backoff_seconds": 0})
            return store(child_id, changes=changes, **kwargs)

        with (
            patch.object(runtime.children, "update_runtime", changed_first),
            self.assertRaises(GovernanceError) as refused,
        ):
            await self.release(runtime, declaration)
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_INVALID_STATE, refused.exception.code
        )
        self.assertEqual([declaration["child_id"]], seen)
        self.assert_held(runtime, declaration)
        self.assertIsNone(
            runtime.children.runtime(declaration["child_id"])["hold_release_authority"]
        )


class UndoHoldTests(_Holds, stranded._StrandedFamilyHarness):
    def writes(self):
        return sum(call[0] == "write" for call in self.gateway.calls)

    async def sent_undo(self):
        """An undo that was sent and whose result cannot be read."""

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
        forward, read, lost = self.writes(), self.gateway.read, [True]

        async def read_after_the_undo(*target):
            if lost[0] and self.writes() > forward:
                raise RuntimeError("synthetic readback unavailable")
            return await read(*target)

        self.gateway.read = read_after_the_undo
        result = await self.service.apply(undo["plan_id"], undo["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        return result, self.only_child(self.runtime, result["task_id"]), lost

    async def test_it_is_held_and_an_admin_can_release_it(self):
        result, declaration, lost = await self.sent_undo()
        await self.end_the_parent(self.service, result["task_id"])
        self.clock[0] += timedelta(days=2)
        writes = self.writes()
        for _ in range(SWEEPS):
            self.clock[0] += timedelta(seconds=30)
            await self.runtime.recover_once("periodic")
        self.assert_held(self.runtime, declaration)
        lost[0] = False
        await self.release(self.runtime, declaration)
        self.assertEqual((), self.runtime.locks.records())
        self.assertEqual(writes, self.writes())

    async def test_a_lost_promotion_is_finished_and_never_timed_out(self):
        """R220-02: the undo's hold is made later and 24 hours do not end it."""

        _result, declaration, _lost = await self.sent_undo()
        writes = self.writes()
        self.clock[0] += timedelta(seconds=1900)
        with patch.object(
            self.runtime.locks,
            "promote_to_conflict_hold",
            side_effect=DurableLockError("synthetic"),
        ):
            await self.runtime.recover_once("periodic")
        self.assertTrue(
            self.runtime.children.get(declaration["child_id"]).terminal
        )
        self.assertFalse(
            any(item.conflict_hold for item in self.runtime.locks.records())
        )
        for _ in range(SWEEPS):
            self.clock[0] += timedelta(hours=25)
            await self.runtime.recover_once("periodic")
        self.assert_held(self.runtime, declaration)
        self.assertEqual(writes, self.writes())


if __name__ == "__main__":
    unittest.main()
