"""HAMCP-732: a governed Core restart reaches ``succeeded_verified``.

The restart itself takes Core authority away. Losing it after the durable
intent is "still waiting" up to the evidence deadline: nothing is read without
authority, the restart is never sent again, and the task settles only from a
read made once authority is back, or at the deadline.

The Core runtime is the real one over synthetic transports; the lifecycle
provider is synthetic and closes the Core connection when it is sent the
restart, which is what Home Assistant does.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests.support.core_gate import reconcile_through_gate
from tests.support.core_signed_reference_required import signed_reference_required
from tests.test_hamcp276_dispatch_authority import signed_core

EVIDENCE_SECONDS = 1800


class _RestartFixture(integration.F3OperationalActivationTests):
    """The F3 operational fixture, without its tests, on a real Core runtime."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.authority = await signed_core(self)
        self.clock.value = datetime.now(timezone.utc)
        self.runtime.core_runtime = self.authority.core
        self.sent_at = []
        send = self.lifecycle.dispatch_home_assistant_restart

        async def restart(*, before_dispatch):
            result = await send(before_dispatch=before_dispatch)
            self.sent_at.append(self.clock.value)
            self.lose_core()
            return result

        self.lifecycle.dispatch_home_assistant_restart = restart

    def lose_core(self, close_cause="server_closed"):
        self.authority.core.request_reconciliation(
            connection_changed=True, close_cause=close_cause
        )

    async def restore_core(self):
        restored = await reconcile_through_gate(self.authority.core, "failure_retry")
        self.assertEqual("restored", restored["recovery"]["recovery_state"])

    async def apply_restart(self):
        plan = await self._grant(
            await self.service.create_home_assistant_restart_plan()
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        return plan, result, declaration

    def child(self, declaration):
        return self.runtime.children.get(declaration["child_id"])

    def state(self, result):
        return self.service.get_execution_task(result["task_id"])["state"]

    async def sweep(self, *, seconds=30):
        self.clock.advance(seconds=seconds)
        await self.runtime.recover_once("periodic")


for _name in dir(_RestartFixture):
    if _name.startswith("test_"):
        setattr(_RestartFixture, _name, None)


@signed_reference_required
class FullSweepOwnershipTests(_RestartFixture):
    """The production sweep runs two older reconcilers after F3 recovery.

    F3 never writes the plan-level dispatch facts the older restart reconciler
    reads, so without an owner check that one ends the parent of every pending
    F3 restart on its first pass. The control for restarts from before F3 is
    ``tests/test_beta11_restart_reconciliation.py``.
    """

    def lose_core(self, close_cause="server_closed"):
        """These cases keep Core authority; only the evidence is pending."""

    async def full_sweep(self, *, seconds=30):
        from ha_mcp_engineering import application

        self.clock.advance(seconds=seconds)
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass("periodic", strict=True)

    async def assert_verifies(self, plan, result, declaration):
        for _ in range(12):
            if self.child(declaration).terminal:
                break
            await self.full_sweep()
            self.assertIn(self.state(result), ("observing", "succeeded_verified"))
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertEqual("applied", self.service._load(plan["plan_id"]).status.value)
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual((), self.runtime.locks.records())

    async def test_a_pending_core_restart_is_left_to_f3(self):
        plan, result, declaration = await self.apply_restart()
        self.assertEqual("observing", self.state(result))
        await self.assert_verifies(plan, result, declaration)

    async def test_a_pending_addon_restart_is_left_to_f3(self):
        self.lifecycle.verification_status = "pending"
        plan = await self._grant(
            await self.service.create_addon_restart_plan(addon_slug="local_test_addon")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        self.assertEqual("observing", self.state(result))
        for _ in range(3):
            await self.full_sweep()
            self.assertEqual("observing", self.state(result))
        self.lifecycle.verification_status = "verified"
        await self.assert_verifies(plan, result, declaration)

    async def test_a_crash_between_approval_use_and_send_never_claims_a_send(self):
        plan = await self._grant(
            await self.service.create_home_assistant_restart_plan()
        )

        def stop(*_args, **_kwargs):
            raise asyncio.CancelledError("synthetic stop before the intent")

        with patch.object(self.runtime.children, "commit_dispatch_intent", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
        stored = self.service._load(plan["plan_id"])
        self.assertEqual("consumed", stored.approval.state.value)
        task = self.service.task_repository.get_for_plan(plan["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        # On its own, the older reconciler must not end what F3 still owns.
        await self.service.reconcile_operational_plans(trigger="periodic")
        for sweep in range(4):
            failure = self.service._load(plan["plan_id"]).failure_information or {}
            self.assertIsNot(failure.get("provider_dispatch_occurred"), True, sweep)
            await self.full_sweep()
        self.assertEqual(
            "failed_pre_dispatch",
            self.service.task_repository.get(task.task_id).state.value,
        )
        self.assertEqual("cancelled_pre_dispatch", self.child(declaration).normalized_outcome)
        self.assertEqual(0, self.lifecycle.dispatch_count)
        self.assertEqual((), self.runtime.locks.records())

    async def test_the_24_hour_limit_still_ends_an_f3_restart(self):
        _plan, result, _declaration = await self.apply_restart()
        # F3 recovery is unable to settle it; only the older passes run.
        for hours, expected in ((23, "observing"), (2, "manual_review_required")):
            self.clock.advance(hours=hours)
            await self.service.reconcile_execution_tasks(trigger="periodic")
            await self.service.reconcile_operational_plans(trigger="periodic")
            self.assertEqual(expected, self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)


if __name__ == "__main__":
    unittest.main()
