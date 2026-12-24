"""HAMCP-797 (R3 half of Q1): what R3 does with an ``undetermined`` child.

The stored tokens of such a finished child disagree with its hold row, so
nobody can prove which hold it owns. The start accepts it unchanged (R1,
``test_hamcp797_start_mismatch``). R3's timed release must refuse it too,
however long it waits, and the inventory must never call that store drained.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp797_downgrade_inventory as inventory
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_start_mismatch as mismatch
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.f3_runtime.runtime import TERMINAL_PARENT_CLEANUP_PENDING


class UndeterminedHoldTests(
    mismatch._Facts, inventory._Inventory, releases._Releases
):
    async def after_a_day(self, *, differs, restart):
        declaration = await self.held()
        if differs:
            self.edit_rows(self.newer)
        if restart:
            self.restart()
            await self.runtime.recover_once("startup")
        before, sends = self.stored(declaration), self.lifecycle.dispatch_count
        self.readback_verifies()
        self.clock.advance(hours=25)
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual(sends, self.lifecycle.dispatch_count)
        return declaration, before

    async def test_the_timed_release_refuses_it(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration, before = await self.after_a_day(
                    differs=True, restart=restart
                )
                self.assert_unchanged(before, declaration)
                self.assertEqual([], self.reasons())
                again = await self.reload_again()
                self.assertEqual("failed_pre_dispatch", again["task_state"])

    async def test_the_inventory_is_not_drained(self):
        await self.after_a_day(differs=True, restart=False)
        await self.assert_pending("lock_undetermined")

    async def test_it_is_counted_beside_an_open_clean_up_too(self):
        declaration = await self.held()
        self.edit_rows(self.newer)
        self.runtime.children.update_runtime(
            declaration["child_id"],
            changes={"reconciliation_result": TERMINAL_PARENT_CLEANUP_PENDING},
        )
        await self.assert_pending("parent_cleanup_pending")
        await self.assert_pending("lock_undetermined")

    async def test_a_matching_hold_is_released_and_drained(self):
        """Control: only the difference keeps the hold."""

        for restart in (False, True):
            with self.subTest(restart=restart):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration, _before = await self.after_a_day(
                    differs=False, restart=restart
                )
                self.assertEqual([], self.rows())
                self.assertEqual([], self.tokens(declaration))
                self.assertEqual("drained", (await self.inventory())["status"])


if __name__ == "__main__":
    unittest.main()
