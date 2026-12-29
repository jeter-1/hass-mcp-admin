"""HAMCP-777: real server starts with one damaged record.

The server runs with its real listeners and its real store. Only Home
Assistant is a stand-in, and it refuses every request.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp879_damaged_record_start as starts

from ha_mcp_engineering import application
from ha_mcp_engineering.f3.operational_adapter import (
    OperationalAdministrationAdapter,
)
from ha_mcp_engineering.governance import runtime as governance_runtime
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


def _copy_beside_the_live_file(path, _root):
    """The live file reads; a copy in quarantine says it was damaged once."""

    quarantine = path.parent / "quarantine"
    quarantine.mkdir(exist_ok=True)
    shutil.copy(path, quarantine / f"{path.stem}.1700000000.corrupt")


class LostRecordTests(OneDamagedRecordTests):
    """A sent change of which the plan, the task or both are cleanly gone."""

    test_a_sent_change = test_a_finished_change = None

    async def test_health_names_what_is_gone(self):
        locks = self.lock_rows()
        self.assertTrue(locks)
        for gone, state in (
            (("plan",), "plan_missing"),
            (("task",), "task_missing"),
            (("plan", "task"), "plan_and_task_missing"),
        ):
            with self.subTest(gone=gone):
                self.restore()
                for path in [self.path_of("sent", which) for which in gone]:
                    path.unlink()
                await self.served(self.open_probe)
                self.assertEqual("degraded", self.summary["status"])
                self.assertEqual(
                    [{"kind": "change_plan", "id": self.sent_plan,
                      "state": state}],
                    self.summary["damaged_records"])
                self.assertEqual(locks, self.lock_rows())
                self.assertEqual([], [
                    item for item in self.ha_requests
                    if not item.startswith("GET ")])


class FinishedJournalTests(starts._Served):
    """HAMCP-913: the manifest was stored, but its journal was not removed.

    Then one record of that change is damaged and the server starts. Nothing
    of the change is sent, or sent again; it is set aside, and another change
    goes through. The lifecycle gateway is the stand-in that counts sends.
    """

    # Core is a stand-in too. It gives its leave to a send when it is asked.
    CORE_GRANTS = (*starts._Served.CORE_GRANTS, "reconcile_once",
                   "acquire_f3", "acquire_f3_decision")

    async def finished_journal(self, stage):
        """Only the delete of the journal fails; the change goes on."""

        unlink = Path.unlink

        def refused(path, *args, **kwargs):
            if path.name == ".initialization.json":
                raise OSError("synthetic disk error")
            return unlink(path, *args, **kwargs)

        self.clock.value = datetime.now(timezone.utc)
        self.lifecycle.now = lambda: datetime.now(timezone.utc)
        self.lifecycle.mode = "ambiguous" if stage == "sent" else "success"
        plan = await self._grant(await self.reload())
        with patch.object(Path, "unlink", refused), (
            patch.object(OperationalAdministrationAdapter, "preflight",
                         side_effect=steps._Stop())
            if stage == "never sent" else nullcontext()
        ):
            try:
                result = await self.service.apply(
                    plan["plan_id"], plan["plan_hash"])
            except steps._Stop:
                result = {"task_state": "never sent"}
        self.assertEqual(
            {"sent": "observing", "ended": "succeeded_verified"}.get(
                stage, stage), result["task_state"])
        self.plan_id = plan["plan_id"]
        self.task_id = self.service.task_repository.get_for_plan(
            self.plan_id).task_id
        starts._one(self.root, f"{self.task_id}.manifest.json")
        self.assertEqual(1, len(self.journals()))
        self.assertEqual(int(stage != "never sent"), self.sends())
        self.sent, self.lifecycle.mode = self.sends(), "success"
        self.good = Path(self.temp.name) / "good"
        shutil.copytree(self.root, self.good)

    def sends(self):
        return self.lifecycle.dispatch_count

    def journals(self):
        return list(self.root.rglob(".initialization.json"))

    def stored(self):
        """Plan and task of the change, with the copies in quarantine."""

        return {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob(f"{self.plan_id}*") if path.is_file()
        }

    async def start(self, probe):
        with patch.object(
            governance_runtime, "OperationalLifecycleGateway",
            lambda *_args, **_kwargs: self.lifecycle,
        ):
            return await self.served(probe)

    async def another_change(self, service):
        with patch.object(self, "service", service):
            plan = await self._grant(
                await service.create_reload_plan(reload_target="script"))
            return (await service.apply(
                plan["plan_id"], plan["plan_hash"]))["task_state"]

    async def set_aside_and_passed_by(self):
        status, body = await self.ready()
        self.assertEqual((200, "ready"), (status, body["status"]))
        self.assertIs(True, body["f3_execution_ready"])
        service = application.GOVERNANCE.service
        self.assertEqual([], self.journals())
        for turn in range(2):
            self.assertEqual(
                {self.plan_id}, set(service.repository.set_aside.plan_ids))
            for _ in range(3):
                await service.f3_runtime.recover_once("periodic")
                await service.reconcile_execution_tasks(trigger="periodic")
            self.assertEqual(self.sent + turn, self.sends())
            self.assertEqual(self.before, self.stored())
            if not turn:
                self.assertEqual(
                    "succeeded_verified", await self.another_change(service))
        self.assertEqual(
            [], [item for item in self.ha_requests
                 if not item.startswith("GET ")])

    async def each_bad_half(self, stage):
        await self.finished_journal(stage)
        cases = [
            (which, name, damage)
            for which in ("plan", "task")
            for name, damage in steps.DAMAGES.items()
        ]
        cases.append(("task", "copy beside it", _copy_beside_the_live_file))
        for which, name, damage in cases:
            with self.subTest(record=which, damage=name):
                self.restore()
                self.lifecycle.dispatch_count = self.sent
                stem = (self.plan_id if which == "plan"
                        else f"{self.plan_id}.{self.task_id}")
                damage(starts._one(self.root, f"{stem}.json"), self.root)
                self.assertEqual(1, len(self.journals()))
                self.before = self.stored()
                await self.start(self.set_aside_and_passed_by)

    async def test_a_change_that_was_never_sent(self):
        await self.each_bad_half("never sent")

    async def test_a_change_that_was_sent(self):
        await self.each_bad_half("sent")

    async def test_a_change_that_ended(self):
        await self.each_bad_half("ended")


if __name__ == "__main__":
    unittest.main()
