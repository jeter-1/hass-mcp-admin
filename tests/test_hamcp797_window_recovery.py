"""HAMCP-797 fixture: a sent child on the real ``CoreRuntime``, over synthetic transports.

It can stop the process after the durable intent, lose and restore Core
authority, and read the child back once. It holds no test of its own.
"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests.support.core_gate import reconcile_through_gate

from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module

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


if __name__ == "__main__":
    unittest.main()
