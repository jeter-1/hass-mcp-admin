"""HAMCP-848: an unreadable lock store is not reported as a live lease.

Both cases wait, and must keep waiting (fail closed). Before 2.20.0 both
carried the code ``recovery_waiting_for_lock_lease``, so a storage fault read
like another worker's healthy lease. The new result code is for F3 children
only; the four typed write families share the line and keep today's code.
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp379_recovery_containment as containment
from tests import test_hamcp797_window_recovery as window
from tests.support.core_signed_reference_required import signed_reference_required

from ha_mcp_engineering.f3.executor import SharedOperationExecutor

LEASE = ("recovery_waiting_for_lock_lease",)
UNREADABLE = ("recovery_lock_store_unreadable",)


class _Codes:
    # The two helpers read only their arguments, so they are shared as they are.
    result_codes = containment.FanContainment.result_codes
    unreadable_lease_check = containment.FanContainment.unreadable_lease_check


class TypedCodeUnchangedTests(_Codes, containment.Scenario):
    """Controls: a typed task reports the lease code in both cases."""

    family = containment.FanContainment.family
    assert_waiting = containment.FanContainment.assert_waiting

    async def bound_pass(self, *, unreadable):
        process, request = await self.observing_live_task()
        rows = process.lock_rows(request.task_id)
        failures = process.service.recovery_failures
        spied, seen = self.result_codes()
        lease_check, raised = self.unreadable_lease_check(process)
        with spied, patch(containment.BOUND_REACHED, lambda record: True):
            if unreadable:
                with lease_check:
                    await process.service.recover_once()
            else:
                await process.service.recover_once()
        self.assertEqual(bool(raised), unreadable)
        self.assertIn(LEASE, seen)
        self.assertNotIn(UNREADABLE, seen)
        self.assert_waiting(
            process, request.task_id, rows=rows, failures=failures, sent=(1, 1)
        )
        # The fault itself shows in health, for these families too.
        self.assertEqual(
            process.service.health()["lock_store_unreadable_count"], len(raised)
        )

    @containment.virtual
    async def test_an_unreadable_store_keeps_the_typed_code(self):
        await self.bound_pass(unreadable=True)

    @containment.virtual
    async def test_a_live_lease_keeps_the_typed_code(self):
        await self.bound_pass(unreadable=False)


@signed_reference_required
class ChildLockStoreUnreadableTests(_Codes, window._WindowFixture):
    async def bound_pass(self, *, unreadable):
        await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        rows = [item.to_dict() for item in self.runtime.locks.records()]
        self.assertTrue(rows)
        # Past the claim, so the sweep may take it; the lock lease is made live.
        self.clock[0] += timedelta(minutes=5)
        spied, seen = self.result_codes()
        process = type("Process", (), {"service": self.runtime})()
        lease_check, raised = self.unreadable_lease_check(process)
        lease = patch.object(
            SharedOperationExecutor, "_recovery_lease_live", lambda *_args: True
        )
        with spied, patch(containment.BOUND_REACHED, lambda record: True), \
                patch.object(
                    SharedOperationExecutor, "_recovery_handle",
                    lambda executor, **kwargs: None,
                ), (lease_check if unreadable else lease):
            await self.runtime.recover_once("periodic")
        self.assertIn(UNREADABLE if unreadable else LEASE, seen)
        self.assertNotIn(LEASE if unreadable else UNREADABLE, seen)
        self.assertEqual(bool(raised), unreadable)
        record = self.record(declaration)
        self.assertFalse(record.terminal)
        self.assertEqual(record.dispatch_count, 1)
        self.assertEqual(
            [item.to_dict() for item in self.runtime.locks.records()], rows
        )
        self.assertEqual(self.ws.writes(), [])
        self.assertEqual(
            self.runtime.health()["lock_store_unreadable_count"], len(raised)
        )

    async def test_an_unreadable_store_has_its_own_code(self):
        await self.bound_pass(unreadable=True)

    async def test_a_live_lease_keeps_its_code(self):
        await self.bound_pass(unreadable=False)


if __name__ == "__main__":
    unittest.main()
