"""HAMCP-777: real server starts with one damaged record.

The server runs with its real listeners and its real store. Only Home
Assistant is a stand-in, and it refuses every request.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp879_damaged_record_start as starts

from ha_mcp_engineering import application
from ha_mcp_engineering.governance.storage import move_to_quarantine

STARTS = 3


class OneDamagedRecordTests(starts._Served):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.finished_and_sent()

    def records(self):
        return {
            path.relative_to(self.root): path.read_bytes()
            for name in (self.finished_plan, self.sent_plan)
            for path in self.root.rglob(f"{name}*.json")
            if path.is_file()
        }

    def path_of(self, change, which):
        plan = getattr(self, f"{change}_plan")
        task = getattr(self, f"{change}_task")
        name = f"{plan}.json" if which == "plan" else f"{plan}.{task}.json"
        return starts._one(self.root, name)

    async def open_probe(self):
        status, body = await self.ready()
        runtime = application.GOVERNANCE
        self.assertEqual((200, "ready"), (status, body["status"]))
        self.assertIs(True, body["f3_execution_ready"])
        self.assertIsNone(runtime.storage_error)
        self.summary = await runtime.service.async_health_summary()
        self.listed = runtime.service.list_plans()
        health = await runtime.service.f3_runtime.async_health()
        return (health.get("downgrade_inventory") or {}).get("status")

    async def each_damage(self, change):
        for which in ("plan", "task"):
            for damage, apply_damage in steps.DAMAGES.items():
                self.restore()
                locks = self.lock_rows()
                path = self.path_of(change, which).relative_to(self.root)
                good = self.records()
                apply_damage(self.root / path, self.root)
                stored = self.records()
                for start in range(STARTS):
                    with self.subTest(record=which, damage=damage, start=start + 1):
                        inventory = await self.served(self.open_probe)
                        self.assertEqual("pending", inventory)
                        self.assert_named(change, which)
                        self.assertEqual([], [
                            item for item in self.ha_requests
                            if not item.startswith("GET ")])
                        now = self.records()
                        self.assertEqual(stored.get(path), now.get(path))
                        for other in set(good) - {path}:
                            self.assertEqual(good[other], now[other])
                        self.assertEqual(locks, self.lock_rows())

    def assert_named(self, change, which):
        """Health and the plan list name the damaged record, once."""

        plan = getattr(self, f"{change}_plan")
        named = ("change_plan", plan) if which == "plan" else (
            "execution_task", getattr(self, f"{change}_task"))
        self.assertEqual("degraded", self.summary["status"])
        self.assertEqual(1, self.summary["damaged_record_count"])
        self.assertEqual(
            [{"kind": named[0], "id": named[1], "state": "unusable"}],
            self.summary["damaged_records"])
        self.assertIs(True, self.listed["partial"])
        self.assertEqual(
            [plan], [row["plan_id"] for row in self.listed["projection_failures"]])

    async def test_a_sent_change(self):
        self.assertTrue(self.lock_rows())
        await self.each_damage("sent")

    async def test_a_finished_change(self):
        await self.each_damage("finished")


class RestoredPlanTests(OneDamagedRecordTests):
    test_a_sent_change = test_a_finished_change = None

    async def test_a_good_plan_in_quarantine_comes_back_and_is_counted(self):
        path = self.path_of("sent", "plan")
        stored = path.read_bytes()
        self.assertEqual(
            "moved", move_to_quarantine(path, path.parent / "quarantine"))
        self.assertFalse(path.exists())

        async def probe():
            await self.open_probe()
            service = application.GOVERNANCE.service
            self.assertEqual(frozenset(), service.repository.set_aside.plan_ids)
            self.assertNotIn("damaged_records", self.summary)
            self.assertNotIn("partial", {
                key for key, value in self.listed.items() if value is True})
            return service.repository.quarantine_restoration["restored"]

        self.assertEqual(1, await self.served(probe))
        self.assertEqual(stored, self.path_of("sent", "plan").read_bytes())
        self.assertEqual(0, await self.served(probe))


if __name__ == "__main__":
    unittest.main()
