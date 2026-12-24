"""HAMCP-789/797 fixture: a sent operational child whose result is not confirmed.

It holds no test of its own.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration

from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES


class _OperationalChild(integration.F3OperationalActivationTests):
    """The F3 operational fixture without its tests."""

    async def stranded_reload(self):
        """A sent reload, never confirmed, whose parent already ended."""

        self.lifecycle.mode = "ambiguous"
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        with patch.object(
            self.service, "_f3_owns_post_dispatch_reconciliation", return_value=False
        ):
            self.clock.advance(seconds=1000)
            await self.service.reconcile_execution_tasks(trigger="periodic")
        parent = self.service.task_repository.get(result["task_id"])
        self.assertIn(parent.state, TERMINAL_TASK_STATES)
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        self.assertFalse(self.child(declaration).terminal)
        self.clock.advance(days=2)
        return result["task_id"], declaration

    def child(self, declaration):
        return self.runtime.children.get(declaration["child_id"])

    def parent_bytes(self, task_id):
        return self.service.task_repository._path(task_id).read_bytes()

    async def sweeps(self, count):
        for _ in range(count):
            self.clock.advance(seconds=30)
            await self.runtime.recover_once("periodic")


for _name in dir(_OperationalChild):
    if _name.startswith("test_"):
        setattr(_OperationalChild, _name, None)


if __name__ == "__main__":
    unittest.main()
