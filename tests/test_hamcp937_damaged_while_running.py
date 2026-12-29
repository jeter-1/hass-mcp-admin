"""HAMCP-937: a stored plan is damaged while the server runs.

Nothing is judged again while running, so the change of a damaged record is
only set aside at the next start. Until then health has to name the record
and the way out, also when no other usable plan is left in the store.

Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp777_set_aside_records as records  # noqa: E402
from tests import test_hamcp777_set_aside_steps as steps  # noqa: E402

from ha_mcp_engineering.governance.service import (  # noqa: E402
    STORAGE_REFUSAL_NEXT_STEP,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    file_stamp,
)


class OnlyPlanTests(steps._Reload):
    """The damaged plan is the only one in the store."""

    async def another_plan(self):
        """The whole record of a finished change that is not in the copies."""

        self.lifecycle.mode = "ok"
        self.lifecycle.verification_status = "verified"
        plan = await self.granted(self.service)
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (path,) = self.source.rglob(f"{plan['plan_id']}.json")
        return plan["plan_id"], path.read_bytes()

    async def assert_health(self, damage, *, inside=None):
        """Health answers, names the plan, and leaves the index alone."""

        for first in ("sync", "async"):
            with self.subTest(first=first):
                root = self.damaged_copy(None, source=self.alone)
                service = self.start(root)
                await self.sweep(service, self.clock(), "startup")
                path = self.stored(root, "plan")
                damage(path, root)
                if first == "sync":
                    # It reads no file again; the damage may not be met yet.
                    service.health_summary()
                found, generations = [], []
                for turn in range(4):
                    found.append(
                        service.health_summary() if turn % 2
                        else await service.async_health_summary())
                    generations.append(service.repository.generation)
                for health in found:
                    self.assertEqual("degraded", health["status"])
                    self.assertEqual("degraded", health["storage_status"])
                    self.assertEqual(1, health["total_plans"])
                    self.assertEqual(
                        [{"kind": "change_plan", "id": self.plan_id,
                          "state": "unusable"}], health["damaged_records"])
                    self.assertEqual(
                        STORAGE_REFUSAL_NEXT_STEP,
                        health["damaged_records_next_step"])
                self.assertEqual([generations[0]] * 4, generations)
                self.assertEqual(self.sent, self.sends())
                if inside is not None:
                    self.assertNotIn(inside, str(found))
                    self.assertEqual([], list(root.rglob(f"*{inside}*")))

    def damaged_copy(self, which, damage="corrupt", change=None, *, source=None):
        kept = self.source
        self.source = source or kept
        try:
            return super().damaged_copy(which, damage, change)
        finally:
            self.source = kept

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.make()
        self.alone = self.damaged_copy(None)

    async def test_the_file_names_another_id(self):
        path = self.stored(self.alone, "plan")
        await self.assert_health(
            steps._foreign, inside=steps._other_id(path)[1])

    async def test_the_file_holds_a_plan_that_is_not_in_the_store(self):
        other_id, record = await self.another_plan()
        await self.assert_health(
            lambda path, _root: path.write_bytes(record), inside=other_id)

    async def test_the_file_holds_no_record_at_all(self):
        await self.assert_health(steps._corrupt)

    async def test_a_folder_is_in_its_place(self):
        await self.assert_health(steps._unreadable)


class EmptyIndexTests(records.StoreCase):
    """An empty index beside a plan file: known and refused, or not seen."""

    def setUp(self):
        super().setUp()
        self.only = self.plan()
        self.plan_file(self.only).write_bytes(
            records.plan_bytes(uuid.uuid4().hex))

    def each_scan(self):
        """The three full scans; each has looked at the file and refused it."""

        for name, scan in (
            ("start", lambda _plans: None),
            ("list", lambda plans: plans.list()),
            ("health", records.health),
        ):
            plans = ChangePlanRepository(self.root)
            scan(plans)
            self.assertEqual({}, plans._entries)
            yield name, plans

    def from_outside(self, plan_id):
        """Another program puts a good file in place, whole."""

        whole = self.root / f"{plan_id}.new"
        whole.write_bytes(records.plan_bytes(plan_id))
        os.replace(whole, self.plan_file(plan_id))

    def written_later(self, content):
        """In the same file, and not within one tick of the file clock."""

        path = self.plan_file(self.only)
        before = file_stamp(path)
        for _ in range(200):
            path.write_bytes(content)
            if file_stamp(path) != before:
                return
            time.sleep(0.005)
        self.fail("the file clock stands still")

    def assert_found(self, plans, *plan_ids):
        self.assertFalse(plans.navigation_current())
        self.assertEqual(
            set(plan_ids), set(plans.navigation_plan_ids(limit=10)))
        self.assertTrue(plans.navigation_current())
        self.assertEqual(
            set(plan_ids), {plan.plan_id for plan in records.health(plans)})

    def test_a_refused_file_does_not_keep_the_index_stale(self):
        for scan, plans in self.each_scan():
            with self.subTest(scan=scan):
                before = plans.projection_fence()
                for _ in range(2):
                    self.assertTrue(plans.navigation_current())
                    self.assertEqual((), plans.navigation_plan_ids(limit=10))
                    self.assertEqual([], records.health(plans))
                    self.assertEqual(before, plans.projection_fence())
                self.assertEqual("degraded", plans.health()["status"])

    def test_a_new_file_is_found_at_the_next_look(self):
        for scan, plans in self.each_scan():
            with self.subTest(scan=scan):
                new = uuid.uuid4().hex
                self.from_outside(new)
                self.assert_found(plans, new)
                self.plan_file(new).unlink()

    def test_the_good_file_put_back_is_found_at_the_next_look(self):
        bad = self.plan_file(self.only).read_bytes()
        for scan, plans in self.each_scan():
            with self.subTest(scan=scan):
                self.from_outside(self.only)
                self.assert_found(plans, self.only)
                self.plan_file(self.only).write_bytes(bad)

    def test_the_good_record_written_into_the_same_file_is_found(self):
        """The folder does not change; the file does."""

        bad = self.plan_file(self.only).read_bytes()
        for scan, plans in self.each_scan():
            with self.subTest(scan=scan):
                folder = plans._directory_token()
                self.written_later(records.plan_bytes(self.only))
                self.assertEqual(folder, plans._directory_token())
                self.assert_found(plans, self.only)
                self.written_later(bad)

    def test_an_index_cleared_without_a_scan_is_rebuilt(self):
        good = self.plan()
        for clear in ("the entries", "the index"):
            with self.subTest(clear=clear):
                plans = ChangePlanRepository(self.root)
                self.assertEqual({good}, set(plans._entries))
                if clear == "the index":
                    plans._reset_navigation_index()
                else:
                    plans._entries.clear()
                    plans._ordered_keys.clear()
                    plans._status_keys.clear()
                self.assertTrue(plans._directory_token_current())
                self.assert_found(plans, good)

    def test_a_cleared_index_is_stale_beside_a_refused_file(self):
        plans = ChangePlanRepository(self.root)
        plans._reset_navigation_index()
        self.assertTrue(plans._directory_token_current())
        self.assertFalse(plans.navigation_current())


if __name__ == "__main__":
    unittest.main()
