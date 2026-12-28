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
from datetime import timedelta
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp189_authority_cancel as authority_cancel
from tests import test_hamcp797_intent_projection as projection

from ha_mcp_engineering.governance.models import PlanStatus

SOURCE = Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta/ha_mcp_engineering"

# What a plan gets that says "failed" without any text, although a step was sent.
ALREADY_FAILED = {
    "error_code": "configuration_apply_failed",
    "reason": (
        "The plan was already stored as failed. Its sent steps are "
        "still checked, and no further step is sent."
    ),
}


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

    async def marked_failed(self, stop, info=None):
        """Killed with a recorded intent; then the plan says that it failed."""

        created, declaration = await stop()
        self.reopen()
        self.assertEqual([], self.parent(declaration).provider_attempts)
        plan = self.service._load(created["plan_id"])
        plan.status = PlanStatus.FAILED
        plan.execution_outcome = "failed_post_dispatch"
        plan.failure_information = info
        self.service.repository.save(plan)
        return created, declaration

    def assert_plan(self, created, status, outcome, info=None):
        plan = self.service._load(created["plan_id"])
        self.assertEqual((status, outcome), (plan.status, plan.execution_outcome))
        self.assertEqual(info or ALREADY_FAILED, plan.failure_information)

    def assert_reply(self, created, status, task_state, step, info=None):
        """What a user sees: the state, the kept text, and what was done."""

        shown = self.service.get_plan(created["plan_id"])
        self.assertEqual(status, shown["status"])
        self.assertEqual(info or ALREADY_FAILED, shown["failure_information"])
        self.assertTrue(shown["dispatch_may_have_occurred"])
        self.assertEqual(task_state, shown["execution_task"]["task_state"])
        summary = shown["execution_task"]["verification_summary"]
        (child,) = summary["children"]
        self.assertEqual(step, child["normalized_outcome"])
        verified = step == "succeeded_verified"
        self.assertEqual(
            ["applied_verified" if verified else "failed"],
            [each["execution_status"] for each in shown["operations"]],
        )
        done = ["entity_metadata"] if verified else []
        self.assertEqual(done, summary["completed_operation_ids"])

    async def test_another_failed_plan_is_open_until_its_step_is_checked(self):
        """HAMCP-911: nothing was carried out, so it ends failed as before."""

        created, declaration = await self.marked_failed(self.stop_after_intent)
        self.runtime._recovery_running = True
        await self.runtime.recover_once("periodic")
        self.runtime._recovery_running = False
        self.assert_plan(created, PlanStatus.VERIFICATION_REQUIRED, "observing")
        await self.settles(declaration, "verification_mismatch")
        self.assert_plan(created, PlanStatus.FAILED, "failed_post_dispatch")
        self.assert_reply(
            created, "failed", "failed_post_dispatch", "verification_mismatch"
        )
        self.assertEqual([], self.ws.writes())
        self.assertEqual(0, len(self.runtime.locks.records()))

    async def one_pass(self, order, trigger="periodic"):
        for loop in order:
            if loop == "recovery":
                await self.runtime.recover_once(trigger)
            else:
                await self.service.reconcile_execution_tasks(trigger=trigger)

    async def test_another_failed_plan_whose_step_was_carried_out(self):
        """HAMCP-911: the verified step counts, and the failure text stays."""

        other = {"error_code": "configuration_conflict", "reason": "synthetic"}
        for order in (("recovery", "older"), ("older", "recovery")):
            for info in (None, other):
                with self.subTest(first=order[0], text=info is not None):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    created, declaration = await self.marked_failed(
                        self.stop_after_send, info
                    )
                    # The killed process still holds its claim on the step.
                    await self.one_pass(order, "startup")
                    self.assert_plan(
                        created, PlanStatus.VERIFICATION_REQUIRED, "observing", info
                    )
                    for _ in range(3):
                        self.clock[0] += timedelta(minutes=6)
                        await self.one_pass(order)
                    self.assert_carried_out(created, declaration, info)
                    ended = self.stored(created)
                    self.clock[0] += timedelta(minutes=6)
                    await self.one_pass(order)
                    self.assertEqual(ended, self.stored(created))
                    # A second start: new objects over the files as they are now.
                    self.kill_point()
                    self.reopen()
                    await self.one_pass(order, "startup")
                    self.clock[0] += timedelta(minutes=6)
                    await self.one_pass(order)
                    self.assertEqual(ended, self.stored(created))
                    self.assert_carried_out(created, declaration, info)

    def stored(self, created):
        plan = self.service._load(created["plan_id"])
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        return plan.to_dict(), task.to_dict()

    def assert_carried_out(self, created, declaration, info):
        self.assert_plan(created, PlanStatus.APPLIED, "succeeded_verified", info)
        self.assert_reply(
            created, "applied", "succeeded_verified", "succeeded_verified", info
        )
        self.assertEqual(1, len(self.ws.writes()))
        self.assertEqual(1, self.record(declaration).dispatch_count)
        self.assertEqual(0, len(self.runtime.locks.records()))
        self.assertEqual(0, len(self.runtime._readiness_faults))

    def plan_path(self, created):
        (path,) = (self.root / "plans").rglob(f"{created['plan_id']}.json")
        return path


if __name__ == "__main__":
    unittest.main()
