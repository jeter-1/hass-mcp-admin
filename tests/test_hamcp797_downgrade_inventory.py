"""HAMCP-789/797 (R220-04): "drained" is said only when nothing is left.

An older version may be installed only after every recovery duty has ended.
Every asynchronous health call says so from the child records and the lock
store, never from the obligation files: an old duty may not have a file yet.
Any duty rules "drained" out. A walk that was overtaken or met an unreadable
record gives no inventory at all, and no inventory means not drained.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import shutil
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_obligation_scan as scan
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.f3.persistence import ExecutionStorageError
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.health import HealthRegistry, compact_health

BLOCK = "downgrade_inventory"
STATUSES = {"drained", "pending"}


class _Inventory:
    async def health(self, *, deep=False):
        registry = HealthRegistry()
        registry.governance = self.service
        return await registry.async_snapshot(
            {"status": "not_checked"}, deep_storage_audit=deep
        )

    async def inventory(self):
        found = (await self.health())["governance"]["f3"].get(BLOCK)
        self.assertIsNotNone(found, "the health check has no inventory")
        self.assertIn(found["status"], STATUSES)
        self.assertIsNotNone(datetime.fromisoformat(found["checked_at"]).tzinfo)
        return found

    async def assert_pending(self, kind):
        found = await self.inventory()
        self.assertEqual("pending", found["status"])
        self.assertEqual(1, found["pending"].get(kind), found)

    async def assert_no_inventory(self):
        """The whole call is refused, so nobody can read "drained" from it."""

        with self.assertRaises((GovernanceError, ExecutionStorageError)):
            await self.health()


class DowngradeInventoryTests(_Inventory, scan._Scan):
    async def done(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        self.assertEqual(0, self.undelivered(declaration))
        return declaration

    # -- one duty of each kind ----------------------------------------------

    async def test_a_child_that_is_not_finished(self):
        await self.started(self.reload)
        await self.assert_pending("child_not_finished")

    async def test_a_parent_that_is_not_finished(self):
        await self.finished_child_active_parent(self.reload)
        await self.assert_pending("parent_not_finished")

    async def test_an_audit_tail(self):
        await self.tails(1)
        await self.assert_pending("audit_tail_undelivered")

    async def test_a_file_whose_duty_is_counted_is_not_counted_again(self):
        await self.tails(1)
        self.assertTrue(self.runtime.children.terminal_obligation_names())
        pending = (await self.inventory())["pending"]
        self.assertEqual(
            {"audit_tail_undelivered": 1},
            {kind: count for kind, count in pending.items() if count},
        )

    async def test_a_lock_that_never_became_a_hold(self):
        await self.unpromoted("failed")
        await self.assert_pending("hold_not_made")

    async def test_a_hold_that_waits_for_24_hours(self):
        await self.held()
        await self.assert_pending("timed_hold_waiting")
        self.assertEqual(0, (await self.inventory())["permanent_holds"])

    async def test_a_release_whose_audit_entry_is_owed(self):
        declaration = await self.held()
        self.readback_verifies()
        with self.refusing():
            await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())
        await self.assert_pending("release_audit_owed")

    async def test_a_cleanup_that_is_pending(self):
        declaration = await self.done()
        self.runtime.children.update_runtime(
            declaration["child_id"],
            changes={
                "reconciliation_result": runtime_module.TERMINAL_PARENT_CLEANUP_PENDING
            },
        )
        await self.assert_pending("parent_cleanup_pending")

    async def test_a_lock_nobody_can_attribute(self):
        await self.unpromoted("failed")
        path = self.runtime.locks.state_path
        state = json.loads(path.read_text(encoding="utf-8"))
        for row in state["records"]:
            row["generation"] += 1
        state["next_generation"] += 1
        path.write_text(json.dumps(state), encoding="utf-8")
        await self.sweeps(unpromoted.PASSES)
        await self.assert_pending("lock_undetermined")

    async def test_an_obligation_file_nobody_can_read(self):
        await self.done()
        self.unreadable_files(1)
        await self.assert_pending("obligation_file")

    async def test_locks_of_a_child_that_was_never_sent(self):
        """Ended before the send; the process stopped before the clean-up."""

        plan = await self._grant(await self.reload())
        with patch.object(
            SharedOperationExecutor, "_validate_preflight", return_value="rejected"
        ), patch.object(
            self.runtime.locks, "release", side_effect=stranded._Crash()
        ), self.assertRaises(stranded._Crash):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(0, self.lifecycle.dispatch_count)
        await self.sweeps(1)
        self.assertIn((unpromoted.KEY, False), self.rows())
        found = await self.inventory()
        self.assertEqual("pending", found["status"])
        self.assertEqual(
            {"unsent_lock_cleanup": 1},
            {kind: count for kind, count in found["pending"].items() if count},
        )
        self.clock.advance(seconds=200)
        await self.sweeps(2)
        self.assertEqual([], self.rows())
        self.assertEqual("drained", (await self.inventory())["status"])

    # -- when it may say drained --------------------------------------------

    async def test_drained_when_everything_ended(self):
        await self.done()
        found = await self.inventory()
        self.assertEqual("drained", found["status"])
        self.assertFalse(any(found["pending"].values()), found)

    async def test_the_deep_flag_changes_nothing(self):
        await self.done()
        for deep in (False, True):
            block = (await self.health(deep=deep))["governance"]["f3"][BLOCK]
            self.assertEqual("drained", block["status"])

    async def test_a_duty_added_between_two_ordinary_calls(self):
        await self.done()
        self.assertEqual("drained", (await self.inventory())["status"])
        await self.tails(1)
        await self.assert_pending("audit_tail_undelivered")

    async def test_the_synchronous_path_never_says_drained(self):
        await self.done()
        self.assertEqual("drained", (await self.inventory())["status"])
        block = self.runtime.health()[BLOCK]
        self.assertEqual("not_checked", block["status"])
        self.assertNotIn("drained", json.dumps(block))

    async def test_the_startup_reply_never_says_drained(self):
        await self.done()
        self.service.health_summary()
        self.service.historical_validation_wait_seconds = 0
        job = self.service.start_historical_validation()
        early = await self.service.async_health_summary()
        self.assertEqual("in_progress", early["historical_validation"]["state"])
        self.assertNotIn("drained", json.dumps(early, default=str))
        await job
        self.assertEqual("drained", (await self.inventory())["status"])

    async def test_a_check_during_the_startup_validation(self):
        await self.tails(1)
        self.service.start_historical_validation()
        await self.assert_pending("audit_tail_undelivered")

    async def test_duties_beyond_the_first_page_without_any_file(self):
        found = await self.tails(6)
        shutil.rmtree(self.directory, ignore_errors=True)
        with patch.object(runtime_module, "RECOVERY_DECLARATION_PAGE_SIZE", 2):
            self.restart()
            for _ in range(12):
                left = sum(self.undelivered(item) > 0 for item in found)
                state = await self.inventory()
                if not left:
                    break
                self.assertEqual("pending", state["status"])
                self.assertEqual(left, state["pending"]["audit_tail_undelivered"])
                await self.sweeps(1)
        self.assertEqual("drained", (await self.inventory())["status"])

    # -- a walk that proves nothing -----------------------------------------

    async def test_a_change_during_the_walk(self):
        declaration = await self.done()
        self.assertEqual("drained", (await self.inventory())["status"])
        children = self.runtime.children
        collect = children.collect_health

        async def overtaken(fence):
            data = await collect(fence)
            children.update_runtime(
                declaration["child_id"], changes={"audited_event_count": 0}
            )
            return data

        with patch.object(children, "collect_health", overtaken):
            await self.assert_no_inventory()

    async def during_the_walk(self, action):
        """Run one step after the walk has read every record."""

        children = self.runtime.children
        collect, ran = children.collect_health, []

        async def then(fence):
            data = await collect(fence)
            if not ran:
                ran.append(True)
                result = action()
                if hasattr(result, "__await__"):
                    await result
            return data

        with patch.object(children, "collect_health", then):
            try:
                return await self.health()
            finally:
                self.assertEqual([True], ran)

    async def test_an_obligation_file_that_appears_during_the_walk(self):
        await self.done()
        self.directory.mkdir(exist_ok=True)
        with self.assertRaises(GovernanceError):
            await self.during_the_walk(lambda: self.unreadable_files(1))

    async def test_a_file_that_appears_while_the_answer_is_put_together(self):
        await self.done()
        self.directory.mkdir(exist_ok=True)
        answer = self.runtime._health

        def then(**kwargs):
            result = answer(**kwargs)
            self.unreadable_files(1)
            return result

        # Asked of the runtime itself: the caller above it checks once more.
        full = await self.runtime.async_health()
        self.assertEqual("drained", full[BLOCK]["status"])
        with patch.object(self.runtime, "_health", then):
            with self.assertRaises(GovernanceError):
                await self.runtime.async_health()

    async def test_an_idle_scan_does_not_end_the_walk(self):
        """Saving the scan position is no duty; it waits for the walk."""

        self.unreadable_files(20)
        await self.done()
        await self.sweeps(2)
        cursor = self.directory / scan.CURSOR
        before = cursor.read_bytes()
        full = await self.during_the_walk(
            lambda: self.runtime.recover_once("periodic")
        )
        self.assertEqual("pending", full["governance"]["f3"][BLOCK]["status"])
        self.assertEqual(before, cursor.read_bytes())
        await self.sweeps(1)
        self.assertNotEqual(before, cursor.read_bytes())

    async def test_a_scan_with_nothing_to_do_writes_no_cursor(self):
        await self.done()
        await self.sweeps(3)
        self.assertFalse((self.directory / scan.CURSOR).exists())

    async def test_a_scan_that_stays_at_one_file_writes_its_position_once(self):
        await self.done()
        self.unreadable_files(1)
        await self.sweeps(2)
        self.assertTrue((self.directory / scan.CURSOR).exists())
        with patch.object(
            self.runtime.children, "advance_terminal_obligation_cursor"
        ) as write:
            await self.sweeps(2)
        write.assert_not_called()

    async def test_a_child_record_nobody_can_read(self):
        declaration = await self.done()
        self.assertEqual("drained", (await self.inventory())["status"])
        self.runtime.children._path(declaration["child_id"]).write_bytes(b"not json")
        await self.assert_no_inventory()

    # -- the compact answer --------------------------------------------------

    async def test_the_compact_answer_keeps_the_three_fields(self):
        await self.tails(1)
        full = await self.health()
        f3 = full["governance"]["f3"]
        compact = compact_health(full)["governance"]["f3"]
        for key in (BLOCK, "terminal_obligations_pending", "undetermined_lock_count"):
            with self.subTest(key):
                self.assertIn(key, f3)
                self.assertEqual(f3[key], compact.get(key))


class PermanentHoldTests(_Inventory, holds._Holds, stranded._StrandedFamilyHarness):
    writes = holds.UndoHoldTests.writes
    sent_undo = holds.UndoHoldTests.sent_undo

    async def test_the_hold_of_an_undo_is_listed_apart(self):
        _result, declaration, _lost = await self.sent_undo()
        self.clock[0] += timedelta(seconds=1900)
        for _ in range(3):
            await self.runtime.recover_once("periodic")
            self.clock[0] += timedelta(seconds=30)
        self.assert_held(self.runtime, declaration)
        found = await self.inventory()
        self.assertEqual("drained", found["status"], found)
        self.assertEqual(1, found["permanent_holds"])


if __name__ == "__main__":
    unittest.main()
