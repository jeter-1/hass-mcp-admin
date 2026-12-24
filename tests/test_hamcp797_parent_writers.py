"""HAMCP-789/797 fixture: an operational F3 child, its parent, and a process restart.

It can end the child and stop before the audit delivery, restart the runtime on
the same store, and run the generic governance sweep. It holds no test of its own.
"""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_settlement as settlement

from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

PASSES = 4


class _Parents(settlement._OperationalChild):
    async def started(self, create):
        """A sent operation whose result is not known yet."""

        self.lifecycle.mode = "ambiguous"
        plan = await self._grant(await create())
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        (declaration,) = self.runtime.children.declarations_for_task(
            result["task_id"]
        )
        return plan["plan_id"], result["task_id"], declaration

    def reload(self):
        return self.service.create_reload_plan(reload_target="automation")

    def core_restart(self):
        return self.service.create_home_assistant_restart_plan()

    async def finished_child_active_parent(self, create, *, seconds=1900):
        """The process stops between the child's terminal write and its audit."""

        plan_id, task_id, declaration = await self.started(create)
        self.clock.advance(seconds=seconds)
        with patch.object(
            integration.F3RuntimeIntegration,
            "_audit_record_events",
            side_effect=stranded._Crash(),
        ):
            with self.assertRaises(stranded._Crash):
                await self.runtime.recover_once("periodic")
        self.assertTrue(self.child(declaration).terminal)
        self.assertNotIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        self.assertGreater(self.undelivered(declaration), 0)
        return plan_id, task_id, declaration

    def task(self, task_id):
        return self.service.task_repository.get(task_id)

    def plan_path(self, plan_id):
        (path,) = (Path(self.temp.name) / "plans").rglob(f"{plan_id}.json")
        return path

    def undelivered(self, declaration):
        child_id = declaration["child_id"]
        return (
            len(self.runtime.children.get(child_id).events)
            - self.runtime.children.runtime(child_id)["audited_event_count"]
        )

    def restart(self):
        self.runtime = integration.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(Path(self.temp.name) / "plans"),
            configuration_gateway=integration._UnusedExactConfigurationGateway(),
            backup_gateway=None,
            lifecycle_gateway=self.lifecycle,
            provider_identity_reader=integration._provider_identity,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime

    async def generic_sweep(self):
        await self.service.reconcile_execution_tasks(trigger="periodic")

    async def assert_delivered_after_restart(self, task_id, declaration):
        self.assertIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        self.assertGreater(self.undelivered(declaration), 0)
        parent, sends = self.parent_bytes(task_id), self.lifecycle.dispatch_count
        self.restart()
        await self.runtime.recover_once("startup")
        await self.sweeps(PASSES)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual(parent, self.parent_bytes(task_id))
        self.assertEqual(sends, self.lifecycle.dispatch_count)


if __name__ == "__main__":
    unittest.main()
