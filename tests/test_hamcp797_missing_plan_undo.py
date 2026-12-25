"""HAMCP-797 (F-A): a marked multi-step undo whose plan or task is gone.

Its children declare the whole lock set, so every key stays held and an
unrelated change is refused. The server still starts and shows the child.
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp135_governed_rollback as rollback


class _Undo(rollback.RollbackTests):
    """The governed undo fixture without its tests."""


for _name in dir(_Undo):
    if _name.startswith("test_"):
        setattr(_Undo, _name, None)


class MarkedUndoTests(_Undo):
    async def stopped_at(self, step):
        """Send ``step`` undo writes; the last one is never confirmed."""

        source = await self.fresh()
        _result, undo = await self.rollback(source)
        await self.approve(undo)
        sent, read = len(self.writes()), self.gateway.read

        async def read_until_the_step(*target):
            if len(self.writes()) >= sent + step:
                raise RuntimeError("synthetic readback unavailable")
            return await read(*target)

        self.gateway.read = read_until_the_step
        result = await self.apply_request(undo)
        self.gateway.read = read
        self.assertEqual("observing", result["task_state"])
        self.assertEqual(sent + step, len(self.writes()))
        declarations = self.runtime.children.declarations_for_task(
            result["task_id"]
        )
        self.assertGreaterEqual(len(declarations), 2)
        now = [self.service.now()]
        self.clock, self.service.now = now, lambda: now[0]
        with patch.object(
            self.service,
            "_f3_owns_post_dispatch_reconciliation",
            return_value=False,
        ):
            await self.service.reconcile_execution_tasks(trigger="periodic")
        self.clock[0] += timedelta(days=2)
        return undo["plan_id"], result["task_id"], declarations[step - 1]

    async def check(self, step, *, plan=False, task=False):
        plan_id, task_id, declaration = await self.stopped_at(step)
        child_id = declaration["child_id"]
        keys = {item.key for item in self.runtime.locks.records()}
        self.assertIn("home_assistant:core", keys)
        self.assertEqual(keys, set(declaration["selective_hold_keys"]))
        calls = len(self.gateway.calls)
        if plan:
            (path,) = (self.root / "plans").rglob(f"{plan_id}.json")
            path.unlink()
        if task:
            self.service.task_repository._path(task_id).unlink()
        await self.restart_runtime()
        for _ in range(2):
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        self.assertEqual(calls, len(self.gateway.calls))
        child = self.runtime.children.get(child_id)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertIn("terminal_parent_unverified", str(child.to_dict()))
        held = self.runtime.locks.records()
        self.assertEqual(keys, {item.key for item in held})
        self.assertTrue(all(item.conflict_hold for item in held))
        self.assertEqual({child_id}, {item.task_id for item in held})
        self.assertEqual(
            {(item.key, item.generation) for item in held},
            {
                (item["key"], item["generation"])
                for item in self.runtime.children.runtime(child_id)[
                    "selective_hold_tokens"
                ]
            },
        )
        health = self.runtime.health()
        self.assertEqual({}, dict(self.runtime._readiness_faults))
        if task:
            self.assertEqual(1, health["terminal_obligations_pending"])
        else:
            self.assertIn(
                child_id,
                [item["child_id"] for item in self.runtime._reconciliation_items()],
            )
        writes = len(self.writes())
        other = await self.create_automation_plan()
        await self.approve(other)
        refused = await self.apply_request(other)
        self.assertEqual("failed_pre_dispatch", refused["task_state"])
        (blocked,) = self.runtime.children.declarations_for_task(
            refused["task_id"]
        )
        self.assertEqual(
            "lock_conflict",
            self.runtime.children.get(blocked["child_id"]).normalized_outcome,
        )
        self.assertEqual(writes, len(self.writes()))

    async def test_first_step_plan_gone(self):
        await self.check(1, plan=True)

    async def test_second_step_plan_gone(self):
        await self.check(2, plan=True)

    async def test_first_step_task_gone(self):
        await self.check(1, task=True)

    async def test_second_step_both_gone(self):
        await self.check(2, plan=True, task=True)


if __name__ == "__main__":
    unittest.main()
