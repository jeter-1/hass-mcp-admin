"""HAMCP-797 (R3, rule 1): each timed operation keeps its lock for 24 hours.

For a full backup, a reload, an add-on restart, this add-on's own restart and
a Core restart: the operation was sent once and never confirmed, so it went to
manual review with its lock held. One second before 24 hours after the send
the lock is still held. At 24 hours it is released, and nothing is sent.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import unittest

from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from tests import test_f3_runtime_integration as integration
from tests import test_hamcp797_terminal_parent_settlement as settlement
from tests import test_hamcp809_addon_restart_service as addon_restart

DAY = timedelta(hours=24)


class _OneDay:
    """Follow one sent, never confirmed operation for 24 hours."""

    async def one_day(self, runtime, result, capability, *, late_sweeps=0):
        self.running = runtime
        self.assertEqual("observing", result["task_state"])
        (declaration,) = runtime.children.declarations_for_task(result["task_id"])
        self.assertEqual(capability, declaration["capability_id"])
        child_id = declaration["child_id"]
        intent = runtime.children.get(child_id).dispatch_intent
        sent = datetime.fromisoformat(intent["committed_at"])

        # Long past the evidence deadline of all but the backup, so manual
        # review came first and the lock is a hold.
        for _ in range(8):
            await self.after(timedelta(minutes=30))
        await self.at(sent + DAY - timedelta(seconds=1))
        rows = runtime.locks.records()
        self.assertTrue(rows)
        self.assertEqual({child_id}, {row.task_id for row in rows})

        await self.at(sent + DAY)
        for _ in range(late_sweeps):
            await self.after(timedelta(seconds=30))
        self.assertEqual((), runtime.locks.records())
        finished = runtime.children.runtime(child_id)
        self.assertEqual([], finished["selective_hold_tokens"])
        self.assertIsNone(finished["hold_release_authority"])
        child = runtime.children.get(child_id)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertEqual(1, child.dispatch_count)
        return rows

    async def after(self, wait):
        self.clock.advance(seconds=wait.total_seconds())
        await self.running.recover_once("periodic")

    async def at(self, moment):
        await self.after(moment - self.clock())

    async def begin(self, create):
        plan = await self._grant(await create)
        return await self.service.apply(plan["plan_id"], plan["plan_hash"])


class LifecycleOperationTests(_OneDay, settlement._OperationalChild):
    async def held_for_a_day(self, create, capability):
        self.lifecycle.mode = "ambiguous"
        self.lifecycle.verification_status = "pending"
        rows = await self.one_day(self.runtime, await self.begin(create), capability)
        self.assertTrue(all(row.conflict_hold for row in rows))
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_reload(self):
        await self.held_for_a_day(
            self.service.create_reload_plan(reload_target="automation"),
            "reload_home_assistant_configuration_domain",
        )

    async def test_addon_restart(self):
        await self.held_for_a_day(
            self.service.create_addon_restart_plan(addon_slug="local_test_addon"),
            "restart_installed_home_assistant_addon",
        )

    async def test_core_restart(self):
        await self.held_for_a_day(
            self.service.create_home_assistant_restart_plan(),
            "restart_home_assistant_core",
        )


class _Own(addon_restart.F3SelfAddonRestartTests):
    """The self-restart fixture without its tests."""


for _name in dir(_Own):
    if _name.startswith("test_"):
        setattr(_Own, _name, None)


class OwnRestartTests(_OneDay, _Own):
    async def test_own_restart(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        rows = await self.one_day(
            service.f3_runtime, result, "restart_engineering_addon_self"
        )
        self.assertTrue(all(row.conflict_hold for row in rows))
        self.assertEqual([addon_restart.SELF_POST], self.supervisor.posts)


class _Backup(integration.F3BackupActivationTests):
    test_full_backup_routes_once_through_f3 = None


class BackupOperationTests(_OneDay, _Backup):
    async def test_backup(self):
        self.gateway.mode = "ambiguous"
        self.gateway.verification = "pending"
        result = await self.begin(
            self.service.create_backup_plan(backup_name="F3 disposable")
        )
        # Its own evidence deadline is the same 24 hours. After the read one
        # second before, the next pass over it is five minutes later: the
        # child settles then, and its hold, already due, is released.
        await self.one_day(
            self.runtime,
            result,
            "create_full_home_assistant_backup",
            late_sweeps=12,
        )
        self.assertEqual(1, self.gateway.dispatch_count)


class TimedOperationListTests(unittest.TestCase):
    def test_these_are_all_of_them(self):
        self.assertEqual(
            {
                "create_full_home_assistant_backup",
                "reload_home_assistant_configuration_domain",
                "restart_installed_home_assistant_addon",
                "restart_engineering_addon_self",
                "restart_home_assistant_core",
            },
            runtime_module._TIMED_HOLD_CAPABILITIES,
        )


if __name__ == "__main__":
    unittest.main()
