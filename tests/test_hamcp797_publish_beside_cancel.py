"""HAMCP-797 (E4): publishing an intent never blocks the server beside a cancel.

An F3 cancel holds the projection transaction across an ``await``. The file
lock is taken again on a new handle, so a second projection on the same thread
would block the whole server if that ``await`` ever gave up the event loop. It
does not: preparing a cancel contacts nothing and finishes in one step. These
tests keep it that way, and show that the publication step takes the
transaction only when it has something to write.
"""

from __future__ import annotations

import ast
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp189_authority_cancel as authority_cancel
from tests import test_hamcp797_intent_projection as projection

from ha_mcp_engineering.governance.models import PlanStatus

SOURCE = Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta/ha_mcp_engineering"


def awaited(path, name):
    """What each coroutine of this name awaits, as source text."""

    found = [
        [
            ast.unparse(item)
            for item in ast.walk(node)
            if isinstance(item, (ast.Await, ast.AsyncFor, ast.AsyncWith))
        ]
        for node in ast.walk(ast.parse((SOURCE / path).read_text(encoding="utf-8")))
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name
    ]
    return found


class CancelStepTests(authority_cancel.DurableCancelTests):
    async def cancel_in_one_step(self, *, addon):
        _approved, _plan, task = await self.initialized(addon=addon)
        cancel = self.service.cancel_execution_task(task.task_id)
        with self.assertRaises(StopIteration) as done:
            cancel.send(None)
        self.assertEqual("cancelled_pre_dispatch", done.exception.value["status"])

    async def test_a_reload_cancel_never_gives_up_the_loop(self):
        await self.cancel_in_one_step(addon=False)

    async def test_an_addon_restart_cancel_never_gives_up_the_loop(self):
        await self.cancel_in_one_step(addon=True)

    async def test_no_adapter_waits_while_it_prepares(self):
        for path in ("f3_dashboard/adapter.py", "f3_configuration/adapter.py"):
            self.assertEqual([[]], awaited(path, "prepare"), path)
        self.assertEqual(
            [["await self._prepare(proposal, allow_expired=False)"]],
            awaited("f3/operational_adapter.py", "prepare"),
        )
        self.assertEqual([[]], awaited("f3/operational_adapter.py", "_prepare"))


for _name in dir(authority_cancel.DurableCancelTests):
    if _name.startswith("test_") and _name not in vars(CancelStepTests):
        setattr(CancelStepTests, _name, None)


class PublishTests(projection._ProductionSweep):
    async def test_a_pass_with_nothing_to_write_takes_no_transaction(self):
        _created, declaration = await self.stop_after_intent()
        self.runtime._recovery_running = True
        await self.sweep()
        self.assert_published(declaration, response=False)
        with patch.object(
            self.runtime.children,
            "public_projection_transaction",
            side_effect=AssertionError("nothing to write"),
        ):
            await self.runtime.recover_once("periodic")
        self.runtime._recovery_running = False

    async def test_a_missing_plan_still_publishes_the_attempt(self):
        """The plan is proven gone: the attempt is stored and nothing raises."""

        created, declaration = await self.stop_after_intent()
        self.reopen()
        self.plan_path(created).unlink()
        self.runtime._recovery_running = True
        await self.sweep()
        self.runtime._recovery_running = False
        task = self.parent(declaration)
        self.assertEqual(1, len(task.provider_attempts))
        self.assertNotEqual(projection.FALSE_END, task.state.value)

    async def test_an_unreadable_plan_is_not_a_missing_one(self):
        created, declaration = await self.stop_after_intent()
        self.reopen()
        self.plan_path(created).write_text("{", encoding="utf-8")
        self.runtime._recovery_running = True
        for attempt in ("damaged", "still damaged"):
            with self.subTest(attempt), self.assertRaises(Exception):
                await self.sweep()
        self.runtime._recovery_running = False
        self.assertEqual([], self.parent(declaration).provider_attempts)

    async def test_another_failed_plan_is_not_repaired(self):
        created, _declaration = await self.stop_after_intent()
        plan = self.service._load(created["plan_id"])
        plan.status = PlanStatus.FAILED
        plan.execution_outcome = "failed_post_dispatch"
        self.service.repository.save(plan)
        self.runtime._recovery_running = True
        await self.runtime.recover_once("periodic")
        self.runtime._recovery_running = False
        after = self.service._load(created["plan_id"])
        self.assertEqual(
            (PlanStatus.FAILED, "failed_post_dispatch"),
            (after.status, after.execution_outcome),
        )

    def plan_path(self, created):
        (path,) = (self.root / "plans").rglob(f"{created['plan_id']}.json")
        return path


if __name__ == "__main__":
    unittest.main()
