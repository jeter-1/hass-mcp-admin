"""HAMCP-892: an owed release entry is counted right after its refusal.

An undo hold has no timed end, so nothing counts it. When the administrator
released one and the audit log refused the entry, health said "0 owed" until
the next pass. The entry itself was never lost: the stored decision keeps it.
Now the count is right at once.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from tests import test_hamcp797_downgrade_inventory as downgrade
from tests import test_hamcp797_release_audit as release_audit
from tests import test_hamcp878_records_a_lock_needs as needed

from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3.persistence import ExecutionStorageError


class OwedReleaseEntryTests(downgrade._Inventory, needed._Undo):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.open(1)
        self.start()
        await self.runtime.recover_once("startup")
        await self.passes(3)
        self.child_id = self.fixture["child_id"]
        self.assertEqual(0, await self.owed())
        self.written = []
        write = self.service.audit.write_batch
        self.refuse = True

        def batch(entries, **kwargs):
            if self.refuse:
                return 0
            self.written += entries
            return write(entries, **kwargs)

        patcher = patch.object(self.service.audit, "write_batch", batch)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def owed(self):
        f3 = (await self.health())["governance"]["f3"]
        return f3["terminal_obligations_pending"]

    def entries(self):
        return [
            item for item in self.written
            if item.get("event") == release_audit.EVENT]

    async def released(self):
        self.assertEqual(
            needed.RELEASED, await needed.release(self.runtime, self.child_id))
        self.assertEqual((), self.runtime.locks.records())

    async def delivered(self):
        self.refuse = False
        await self.passes(4)
        self.assertEqual(0, await self.owed())
        self.assertEqual(1, len(self.entries()))
        self.assertIsNone(
            self.runtime.children.runtime(self.child_id)["hold_release_authority"])
        self.assertEqual("drained", (await self.inventory())["status"])

    async def test_the_count_is_1_at_once_and_0_after_the_delivery(self):
        await self.released()
        self.assertEqual(1, await self.owed())
        await self.assert_pending("release_audit_owed")
        self.assertEqual([], self.entries())
        await self.delivered()

    async def test_a_delivered_entry_is_never_counted(self):
        self.refuse = False
        with patch.object(self.runtime, "_note_owed_release") as note:
            await self.released()
        note.assert_not_called()
        self.assertEqual(0, await self.owed())
        await self.delivered()

    async def test_nothing_owed_is_never_counted(self):
        self.refuse = False
        await self.released()
        children = self.runtime.children
        with patch.object(self.runtime, "_write_terminal_obligation") as write:
            self.runtime._note_owed_release(
                children.declaration(self.child_id), children.get(self.child_id))
        write.assert_not_called()

    async def test_an_unreadable_lock_list_does_not_fail_the_release(self):
        failures = self.runtime._sweep_failures
        note = self.runtime._note_owed_release

        def unreadable(*arguments):
            with patch.object(
                self.runtime.locks, "records", side_effect=LockStorageError("synthetic")
            ):
                note(*arguments)

        with patch.object(self.runtime, "_note_owed_release", unreadable):
            await self.released()
        self.assertEqual(failures + 1, self.runtime._sweep_failures)
        await self.assert_pending("release_audit_owed")
        await self.delivered()

    async def test_the_decision_keeps_the_entry_when_the_count_cannot_be_stored(self):
        failures = self.runtime._sweep_failures
        with patch.object(
            self.runtime, "_write_terminal_obligation",
            side_effect=ExecutionStorageError("synthetic"),
        ) as write:
            await self.released()
        write.assert_called_once()
        self.assertEqual(failures + 1, self.runtime._sweep_failures)
        self.assertEqual(0, await self.owed())
        self.assertIsNotNone(
            self.runtime.children.runtime(self.child_id)["hold_release_authority"])
        await self.assert_pending("release_audit_owed")
        await self.delivered()


if __name__ == "__main__":
    unittest.main()
