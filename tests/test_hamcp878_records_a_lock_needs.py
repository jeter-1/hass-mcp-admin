"""HAMCP-878/900: the clean-up keeps what a lock, a hold or an entry still needs.

A held add-on restart kept its lock, but 90 days later the clean-up removed its
plan and task, and the administrator's release then answered
``CHANGE_PLAN_NOT_FOUND`` for good. Now a plan and its task stay while a lock
row, a hold, an unfinished step or an owed audit entry names them, and go at
the next start after that. A list that cannot be read proves nothing: then
nothing is removed.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp797_timed_hold_each_operation as timed
from tests import test_hamcp809_addon_restart_service as addon
from tests import test_hamcp809_addon_state_service as addon_state
from tests import test_hamcp875_retention_start as retention
from tests import test_hamcp879_damaged_record_start as damaged
from tests.test_execution_tasks import timestamp
from tests.test_hamcp797_beta24_holds import FIXTURES, _records

from ha_mcp_engineering import application
from ha_mcp_engineering.f3.executor import SimulatedProcessLoss
from ha_mcp_engineering.f3.locks import LockStorageError
from ha_mcp_engineering.f3.persistence import (
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.governance.task_models import ExecutionTaskState
from ha_mcp_engineering.governance.task_storage import (
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

ADMIN = "home_assistant_admin_ingress:fixture"
RELEASED = "hold_released_after_verified_resolution"


async def release(runtime, child_id):
    """The administrator's existing "release after a verified readback"."""

    declaration = runtime.children.declaration(child_id)
    stored = runtime.children.runtime(child_id)
    result = await runtime.reconcile_child(
        child_id=child_id,
        action="release_hold_after_verified_resolution",
        record_generation=stored["record_generation"],
        prepared_hash=declaration["prepared_operation_hash"],
        hold_generation_binding=",".join(
            f"{item['key']}:{item['generation']}"
            for item in stored["selective_hold_tokens"]
        ),
        authorized_principal=ADMIN,
    )
    return result["status"]


def still_needed(service, *plan_ids):
    """What the clean-up asks, with the task files these plans have now."""

    return service.f3_runtime.plans_still_needed({
        plan_id: service.task_repository.files_of_plan(plan_id)
        for plan_id in plan_ids})


def kept(service, plan_id):
    """Whether the plan and its task are still stored."""

    return (
        service.repository.get(plan_id) is not None,
        service.task_repository.get_for_plan(plan_id) is not None,
    )


class _HeldRestart(timed._OneDay):
    """One sent restart, then a start 91 or 200 days later."""

    # HAMCP-860 counts a lasting hold of a native add-on operation. A restart
    # hold is a timed one, so it is counted as waiting instead.
    waiting, native = 1, 0

    async def counted(self, runtime):
        found = (await runtime.async_health())["downgrade_inventory"]
        return found["pending"]["timed_hold_waiting"], found["native_addon_holds"]

    async def held(self, service, plan, days):
        runtime = self.running = service.f3_runtime
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        for _ in range(8):
            await self.after(timedelta(minutes=30))
        (declaration,) = runtime.children.declarations_for_task(result["task_id"])
        child_id = declaration["child_id"]
        self.assertEqual(
            "manual_review_required", runtime.children.get(child_id).normalized_outcome)
        self.assertEqual([True], [row.conflict_hold for row in runtime.locks.records()])
        sent = self.sends()
        self.clock.advance(days=days)
        service = await self.start()
        runtime = service.f3_runtime
        self.assertEqual((True, True), kept(service, plan["plan_id"]))
        self.assertEqual(1, len(runtime.locks.records()))
        self.assertEqual((self.waiting, self.native), await self.counted(runtime))
        self.verifies()
        self.assertEqual(RELEASED, await release(runtime, child_id))
        self.assertEqual((), runtime.locks.records())
        self.assertEqual((0, 0), await self.counted(runtime))
        await runtime.recover_once("startup")
        self.assertEqual({}, dict(runtime._readiness_faults))
        self.assertEqual(sent, self.sends())
        # Nothing needs the two records any more: the next start removes them.
        service = await self.start()
        self.assertEqual((False, False), kept(service, plan["plan_id"]))

    async def test_day_91(self):
        await self.held(*await self.sent(), 91)

    async def test_day_200(self):
        await self.held(*await self.sent(), 200)


class HeldAddonRestartTests(_HeldRestart, timed.settlement._OperationalChild):
    def sends(self):
        return self.lifecycle.dispatch_count

    def verifies(self):
        self.lifecycle.mode = "success"
        self.lifecycle.verification_status = "verified"

    async def start(self):
        service = ChangeGovernanceService(
            ChangePlanRepository(Path(self.temp.name) / "plans"),
            addon.LegacyGateway(), self.service.audit, now=self.clock,
            lifecycle_gateway=self.lifecycle,
        )
        addon._with_f3(self, service, self.lifecycle)
        service.run_retention_cleanup()
        return service

    async def sent(self):
        self.lifecycle.mode = "ambiguous"
        self.lifecycle.verification_status = "pending"
        return self.service, await self._grant(
            await self.service.create_addon_restart_plan(
                addon_slug="local_test_addon"))


class HeldSelfRestartTests(_HeldRestart, timed._Own):
    starts = 1

    def sends(self):
        return len(self.supervisor.posts)

    def verifies(self):
        """The new process is the proof."""

    async def start(self):
        self.starts += 1
        self.repository = ChangePlanRepository(Path(self.temp.name) / "plans")
        service = self.service(self.lifecycle(f"synthetic-process-{self.starts}"))
        service.run_retention_cleanup()
        return service

    async def sent(self):
        service = await self.started(self.lifecycle())
        return service, await self.grant(
            service, await service.create_addon_restart_plan(addon_slug="self"))


class _State(addon_state.F3AddonStateTests):
    """Its harness only."""


for _name in dir(_State):
    if _name.startswith("test_"):
        setattr(_State, _name, None)


class HeldAddonStopTests(_HeldRestart, _State):
    """A stop has a lasting hold: the count of A2 goes from 1 to 0."""

    waiting, native = 0, 1

    async def asyncSetUp(self):
        # Not offered yet (HAMCP-809, D123b), but an older hold can exist.
        switch = patch.object(
            addon_state.service_module, "ADDON_ACTIONS_BEYOND_RESTART_OFFERED", True)
        switch.start()
        self.addCleanup(switch.stop)
        await super().asyncSetUp()

    def sends(self):
        return len(self.supervisor.posts)

    def verifies(self):
        self.supervisor.addons["core_vlc"] = {
            **self.supervisor.addons["core_vlc"], "state": "stopped"}

    async def start(self):
        self.repository = ChangePlanRepository(Path(self.temp.name) / "plans")
        service = self.service(self.lifecycle())
        service.run_retention_cleanup()
        return service

    async def sent(self):
        service, created = await self.planned("stop")
        self.supervisor.moves = False
        return service, await self.grant(service, created)


class VerifiedButStoppedRestartTests(timed._OneDay, timed.settlement._OperationalChild):
    async def test_the_start_up_pass_releases_it_on_day_91(self):
        """The restart was verified and the process stopped before the release."""

        plan = await self._grant(
            await self.service.create_addon_restart_plan(
                addon_slug="local_test_addon"))
        locks = type(self.runtime.locks)
        real, children = locks.release, self.runtime.children

        def stop(store, handle, *args, **kwargs):
            record = children.get(handle.owner.task_id)
            if record is not None and record.terminal:
                raise SimulatedProcessLoss("stop")
            return real(store, handle, *args, **kwargs)

        with patch.object(locks, "release", stop), self.assertRaises(
            SimulatedProcessLoss
        ):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertTrue(self.runtime.locks.records())
        self.clock.advance(days=91)
        service = await HeldAddonRestartTests.start(self)
        self.assertEqual((True, True), kept(service, plan["plan_id"]))
        await service.f3_runtime.recover_once("startup")
        self.assertEqual((), service.f3_runtime.locks.records())
        self.assertEqual(1, self.lifecycle.dispatch_count)


class _Undo(stranded._StrandedFamilyHarness):
    """An undo hold that a real beta.24 process stored; it has no timed end."""

    def start(self, clean=True):
        self._compose()
        if clean:
            self.service.run_retention_cleanup()

    def open(self, days):
        self.fixture = _records()["undo_hold"]
        shutil.copytree(
            FIXTURES / "undo_hold" / "plans", self.root / "plans", dirs_exist_ok=True)
        self.clock[0] = datetime.fromisoformat(
            self.fixture["last_write_at"]) + timedelta(days=days)

    @property
    def plan_id(self):
        return self.runtime.children.declaration(self.fixture["child_id"])["plan_id"]

    def records(self):
        return sorted(
            str(path.relative_to(self.root))
            for path in (self.root / "plans").rglob("*.json"))

    async def passes(self, count):
        for _ in range(count):
            self.clock[0] += timedelta(seconds=30)
            await self.runtime.recover_once("periodic")

    async def ended(self, days=200):
        """The same store with the hold released: everything is removable."""

        self.open(days)
        self.start(clean=False)
        self.assertEqual(
            RELEASED, await release(self.runtime, self.fixture["child_id"]))


class HeldUndoTests(_Undo):
    async def test_the_existing_action_releases_it_on_every_day(self):
        for days in (1, 91, 200):
            with self.subTest(days=days):
                await self.asyncTearDown()
                await self.asyncSetUp()
                self.open(days)
                self.start()
                await self.runtime.recover_once("startup")
                self.assertEqual((True, True), kept(self.service, self.plan_id))
                self.assertEqual(1, len(self.runtime.locks.records()))
                self.assertEqual(
                    RELEASED, await release(self.runtime, self.fixture["child_id"]))
                self.assertEqual((), self.runtime.locks.records())
                self.assertEqual(
                    [], [call for call in self.gateway.calls if call[0] == "write"])
                self.start()
                gone = days > 90
                self.assertEqual((not gone,) * 2, kept(self.service, self.plan_id))

    async def test_a_task_whose_plan_is_already_gone_stays_too(self):
        self.open(200)
        self.start(clean=False)
        plan_id = self.plan_id
        next((self.root / "plans").rglob(f"{plan_id}.json")).unlink()
        self.start()
        self.assertEqual((False, True), kept(self.service, plan_id))
        self.assertEqual(1, len(self.runtime.locks.records()))


class NothingIsProvenTests(_Undo):
    async def test_a_list_that_cannot_be_read_removes_nothing(self):
        broken = {
            "lock rows": ("locks", "records", LockStorageError("x")),
            "owed entries": (
                "children", "terminal_obligation_names", ExecutionStorageError("x")),
            "the list of steps": (
                "children", "all_declarations", ExecutionRecordCorrupt("x")),
            "the steps in no list": (
                "children", "undeclared_children", ExecutionRecordCorrupt("x")),
            "a stored step": (
                "children", "record_and_runtime", ExecutionRecordCorrupt("x")),
        }
        await self.ended()
        before = self.records()
        for name, (store, method, error) in broken.items():
            with self.subTest(name), patch.object(
                getattr(self.runtime, store), method, side_effect=error
            ) as read, self.assertLogs(level="WARNING") as logged:
                self.assertEqual(0, self.service.run_retention_cleanup())
                read.assert_called()
                self.assertIn(
                    "governance_retention_skipped",
                    [getattr(line, "event", None) for line in logged.records])
            self.assertEqual(before, self.records())
        with patch.object(
            self.runtime.children, "terminal_obligation_names", return_value=("0" * 64,)
        ), patch.object(
            self.runtime.children, "terminal_obligation_child", return_value=None
        ):
            self.assertEqual(0, self.service.run_retention_cleanup())
        self.assertEqual(before, self.records())
        self.assertLess(0, self.service.run_retention_cleanup())
        self.assertLess(len(self.records()), len(before))
        self.assertEqual((False, False), kept(self.service, self.plan_id))

    async def test_without_f3_nothing_is_removed(self):
        await self.ended()
        before = self.records()
        self.service.f3_runtime = None
        self.assertEqual(0, self.service.run_retention_cleanup())
        self.assertEqual(before, self.records())

    async def test_a_plan_whose_own_task_cannot_be_read_stays(self):
        """Only that plan: the others can still be judged and go."""

        await self.ended()
        tasks, plan_id = self.service.task_repository, self.plan_id
        others = {
            entry.plan_id for entry in self.service.repository._entries.values()
        } - {plan_id}
        self.assertTrue(others)
        real = tasks.get_for_plan

        def unreadable(wanted):
            if wanted == plan_id:
                raise ExecutionTaskStorageError("x")
            return real(wanted)

        with patch.object(tasks, "get_for_plan", unreadable):
            self.service.run_retention_cleanup()
        self.assertEqual((True, True), kept(self.service, plan_id))
        for other in others:
            self.assertEqual((False, False), kept(self.service, other))


class ChangedBeforeRemovalTests(_Undo):
    async def between(self, change):
        """``change`` a stored record after the look and before the removal."""

        await self.ended()
        service, plan_id = self.service, self.plan_id
        task_id = service.task_repository.get_for_plan(plan_id).task_id
        paths = (
            next((self.root / "plans").rglob(f"{plan_id}.json")),
            service.task_repository._path(task_id, plan_id=plan_id),
        )
        look = self.runtime.plans_still_needed

        def then_change(plan_ids):
            answer = look(plan_ids)
            self.assertEqual(frozenset(), answer)
            for path in paths:
                change(path)
            return answer

        with patch.object(self.runtime, "plans_still_needed", then_change):
            service.run_retention_cleanup()
        return paths

    async def test_a_record_that_changed_stays(self):
        def later(path):
            stored = json.loads(path.read_text(encoding="utf-8"))
            stored["updated_at"] = self.clock[0].isoformat()
            path.write_text(json.dumps(stored), encoding="utf-8")

        for path in await self.between(later):
            self.assertTrue(path.exists(), path.name)

    async def test_a_record_that_cannot_be_read_stays_where_it_is(self):
        for path in await self.between(lambda path: path.write_text("{")):
            self.assertEqual("{", path.read_text(encoding="utf-8"))

    async def test_an_unchanged_record_goes(self):
        """Control: without a change both are removed."""

        for path in await self.between(lambda _path: None):
            self.assertFalse(path.exists(), path.name)


class WhatKeepsAPlanTests(_Undo):
    async def test_an_owed_audit_entry_keeps_both(self):
        for file_fails in (False, True):
            with self.subTest(file_fails=file_fails):
                await self.asyncTearDown()
                await self.asyncSetUp()
                self.open(1)
                self.start()
                await self.runtime.recover_once("startup")
                await self.passes(3)
                children = self.runtime.children
                write = children.write_terminal_obligation
                with patch.object(
                    self.service.audit, "write_batch", lambda entries, **_kwargs: 0
                ), patch.object(
                    children, "write_terminal_obligation",
                    side_effect=ExecutionStorageError("x") if file_fails else write,
                ):
                    self.assertEqual(RELEASED, await release(
                        self.runtime, self.fixture["child_id"]))
                self.assertEqual((), self.runtime.locks.records())
                self.assertEqual(
                    0 if file_fails else 1, len(children.terminal_obligation_names()))
                self.clock[0] += timedelta(days=200)
                self.service.run_retention_cleanup()
                self.assertEqual((True, True), kept(self.service, self.plan_id))
                await self.passes(4)
                self.clock[0] += timedelta(days=200)
                self.service.run_retention_cleanup()
                self.assertEqual((False, False), kept(self.service, self.plan_id))

    async def test_each_reason_keeps_both_by_itself(self):
        """One stored fact at a time, on a change that is otherwise removable."""

        await self.ended()
        runtime, children = self.runtime, self.runtime.children
        child_id, plan_id = self.fixture["child_id"], self.plan_id
        read, step = children.record_and_runtime, runtime._terminal_duties
        task = self.service.task_repository.get_for_plan

        def unfinished(wanted):
            found, state = read(wanted)
            return (SimpleNamespace(terminal=False) if wanted == child_id else found), state

        def state(**changes):
            def changed(wanted):
                found, stored = read(wanted)
                return found, {**stored, **(changes if wanted == child_id else {})}
            return changed

        def duties(open_):
            return lambda declaration, *args, **kwargs: (
                SimpleNamespace(open=open_, lock_step=None)
                if declaration["child_id"] == child_id
                else step(declaration, *args, **kwargs))

        still = patch.object(runtime, "_terminal_duties", duties(False))
        reasons = {
            "an unfinished task": (patch.object(
                self.service.task_repository, "get_for_plan",
                lambda wanted: task(wanted) if wanted != plan_id else SimpleNamespace(
                    state=ExecutionTaskState.DISPATCHING,
                    task_id=task(wanted).task_id)),
                still),
            "a lock row": (patch.object(
                runtime.locks, "records",
                return_value=(SimpleNamespace(plan_id=plan_id, task_id="0" * 64),)),
                still),
            "an owed entry's file": (
                patch.object(children, "terminal_obligation_names",
                             return_value=("0" * 64,)),
                patch.object(children, "terminal_obligation_child",
                             return_value={"plan_id": plan_id}),
                still),
            "an unfinished step": (patch.object(
                children, "record_and_runtime", unfinished), still),
            "a hold": (patch.object(children, "record_and_runtime", state(
                selective_hold_tokens=[{"key": "k"}])), still),
            "a decided release": (patch.object(children, "record_and_runtime", state(
                hold_release_authority={"tokens": []})), still),
            "an open duty": (patch.object(runtime, "_terminal_duties", duties(True)),),
        }
        aged = tuple(self.service.repository.aged(self.clock[0]))
        self.assertIn(plan_id, aged)
        for name, patches in reasons.items():
            with self.subTest(name):
                for item in patches:
                    item.start()
                try:
                    needed = still_needed(self.service, *aged)
                finally:
                    for item in patches:
                        item.stop()
                self.assertEqual({plan_id}, set(needed))
        with still:
            self.assertEqual(frozenset(), still_needed(self.service, *aged))

    async def test_nothing_is_read_when_nothing_is_old(self):
        await self.ended(days=1)
        with patch.object(self.runtime, "plans_still_needed") as look:
            self.assertEqual(0, self.service.run_retention_cleanup())
        look.assert_not_called()


class LaterStepTests(restored._LaterSteps):
    async def test_an_unfinished_change_stays(self):
        change = await self.cut_off()
        self.clock[0] += timedelta(days=200)
        self.service.run_retention_cleanup()
        self.assertEqual((True, True), kept(self.service, change["plan_id"]))

    async def test_a_later_step_that_never_started_keeps_nothing(self):
        change = await self.cut_off()
        self.clock[0] += timedelta(hours=30)
        await self.recover()
        self.assertIn(None, [
            self.runtime.children.get(item["child_id"])
            for item in self.runtime.children.all_declarations()])
        self.assertEqual((), self.runtime.locks.records())
        self.clock[0] += timedelta(days=200)
        await self.sweep()
        self.service.run_retention_cleanup()
        self.assertEqual((False, False), kept(self.service, change["plan_id"]))


class OldEndedPlansOnlyTests(restored._LaterSteps):
    async def created(self):
        return (await self.create_hvac_plan())["plan_id"]

    async def ended(self):
        plan_id = await self.created()
        self.clock[0] += timedelta(days=2)
        self.service.get_plan(plan_id)
        self.assertEqual(
            PlanStatus.EXPIRED, self.service.repository.get(plan_id).status)
        return plan_id

    async def test_an_open_plan_and_a_recent_one_stay(self):
        old, open_ = await self.ended(), await self.created()
        self.clock[0] += timedelta(days=200)
        self.assertEqual(
            {old}, set(self.service.repository.aged(self.clock[0])))
        recent = await self.ended()
        self.assertEqual(1, self.service.run_retention_cleanup())
        self.assertIsNone(self.service.repository.get(old))
        for plan_id in (open_, recent):
            self.assertIsNotNone(self.service.repository.get(plan_id))


class OldEndedTasksOnlyTests(retention.RetentionTokenTests):
    """The same for the task store; its own tests stay where they are."""

    def finished(self, seconds):
        task = self.task()
        self.writer.save(task)
        with patch.object(retention, "timestamp", lambda _offset: timestamp(seconds)):
            self.finish(task)
        self.writer.save(task)
        return task

    def test_an_open_task_and_a_recent_one_stay(self):
        recent = self.finished(2 * 86400)
        store = ExecutionTaskRepository(self.root, retention_days=90)
        self.assertEqual(
            {self.aged.plan_id}, set(store.aged(retention.LATER)))
        self.assertEqual(1, store.cleanup(now=retention.LATER))
        self.assertIsNone(store.get(self.aged.task_id))
        for task in (self.open, recent):
            self.assertIsNotNone(store.get(task.task_id))

    def test_a_task_that_changed_before_its_removal_stays(self):
        real = self.store._navigation_entry
        with patch.object(
            self.store, "_navigation_entry",
            lambda task: dataclasses.replace(real(task), updated_at=timestamp(5)),
        ):
            self.assertEqual(0, self.store.cleanup(now=retention.LATER))
        self.clean()


for _name in dir(retention.RetentionTokenTests):
    if _name.startswith("test_"):
        setattr(OldEndedTasksOnlyTests, _name, None)


class CleanUpAtTheStartTests(damaged._Served):
    """The same through a real start of the server."""

    def ended(self):
        return [
            path for path in self.root.rglob("*.json")
            if path.name.endswith(
                (f"{self.finished_plan}.json", f".{self.finished_task}.json"))]

    async def test_a_normal_start_removes_the_old_ended_change_only(self):
        await self.finished_and_sent(age_hours=2400)
        self.assertEqual(2, len(self.ended()))
        await self.served()
        self.assertEqual([], self.ended())
        self.assertTrue(list(self.root.rglob(f"{self.sent_plan}.json")))

    async def test_no_clean_up_after_the_restricted_mode_has_begun(self):
        """Whatever finds the damage, an old ended change is still there."""

        await self.finished_and_sent(age_hours=2400)
        for name, (damage, _code, _record, changes) in (
            damaged.DamagedRecordStartTests.damages(self).items()
        ):
            with self.subTest(damage=name):
                self.restore()
                damage()
                # These files cannot be read as rows at all.
                unreadable = name == "lock store corrupt" or name.startswith(
                    "lock store, ")
                rows = None if unreadable else self.lock_rows()

                async def probe():
                    self.assertIsNone(application.GOVERNANCE.service)
                    self.assertEqual(2, len(self.ended()))
                    with patch.object(
                        ChangeGovernanceService, "run_retention_cleanup"
                    ) as clean:
                        await self.tool("list_change_plans")
                        await self.health()
                    clean.assert_not_called()

                await self.served(probe, **changes)
                if rows is not None:
                    self.assertEqual(rows, self.lock_rows())
                self.assertTrue([
                    path for path in self.root.rglob("*")
                    if self.sent_task in path.name])

    async def test_records_are_put_back_before_the_clean_up_looks(self):
        order = []

        def noted(name):
            real = getattr(ChangePlanRepository, name)

            def step(repository, *args, **kwargs):
                order.append(name)
                return real(repository, *args, **kwargs)

            return patch.object(ChangePlanRepository, name, step)

        await self.finished_and_sent(age_hours=2400)
        with noted("restore_quarantined_records"), noted("cleanup"), noted(
            "recover_incomplete"
        ):
            await self.served()
        self.assertEqual(
            ["restore_quarantined_records", "recover_incomplete", "cleanup"], order)


def tearDownModule():
    # The real starts of this module set process-wide state (HAMCP-953).
    damaged.tearDownModule()


if __name__ == "__main__":
    unittest.main()
