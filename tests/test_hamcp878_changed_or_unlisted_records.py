"""HAMCP-878: what the clean-up may not miss right before a removal.

Three gaps of the first version. A record that changed after the look was
removed when only its id, status and times were compared (R1-F01). A step whose
task record is missing, or that no list of steps names, was not asked (R1-F02).
A finished step whose last clean-up mark was still set counted as done (R1-F03).
In each case both records go at a later clean-up, once nothing is open.
"""

from __future__ import annotations

from datetime import timedelta
import json
import os
import unittest
from unittest.mock import patch

from tests import test_hamcp135_governed_rollback as governed_rollback
from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_downgrade_inventory as inventory
from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp878_records_a_lock_needs as needed
from tests import test_hamcp879_damaged_record_start as damaged

from ha_mcp_engineering import application
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.f3_runtime.runtime import F3RuntimeIntegration
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.storage import (
    ChangePlanRepository,
    ChangePlanStorageError,
)

RETENTION = timedelta(days=91)


def without_its_tests(base):
    """The harness of a test class; its own tests stay where they are."""

    return {name: None for name in dir(base) if name.startswith("test_")}


def rewrite(path, change=lambda stored: None):
    """A save as the stores make it: a new file in the place of the old one."""

    stored = json.loads(path.read_text(encoding="utf-8"))
    change(stored)
    new = path.with_name(path.name + ".new")
    new.write_text(json.dumps(stored), encoding="utf-8")
    os.replace(new, path)


def drop_task(service, plan_id):
    """The task record is missing: lost, or its removal was the last thing."""

    tasks = service.task_repository
    task_id = tasks.get_for_plan(plan_id).task_id
    tasks._path(task_id, plan_id=plan_id).unlink()
    tasks._remove_entry(task_id)


class _Ended(needed._Undo):
    """Both records of one old ended change that nothing needs any more."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.ended()
        self.plan = self.plan_id
        self.task = self.service.task_repository.get_for_plan(self.plan)
        self.plan_path = next((self.root / "plans").rglob(f"{self.plan}.json"))
        self.task_path = self.service.task_repository._path(
            self.task.task_id, plan_id=self.plan)

    def cleaned(self, change):
        """``change`` something after the look and before the removal."""

        look = self.runtime.plans_still_needed

        def then_change(plan_ids):
            answer = look(plan_ids)
            self.assertEqual(frozenset(), answer)
            self.assertIn(self.plan, plan_ids)
            change()
            return answer

        with patch.object(self.runtime, "plans_still_needed", then_change):
            self.service.run_retention_cleanup()
        return self.plan_path.exists(), self.task_path.exists()

    def assert_the_next_one_removes_both(self):
        self.start()
        self.assertEqual(
            (False, False), (self.plan_path.exists(), self.task_path.exists()))


class ChangedContentTests(_Ended):
    """R1-F01: any other file than the one that was judged stays."""

    async def test_only_the_plan_changed_outside_the_listed_fields(self):
        before = self.service.repository._entries[self.plan]
        self.assertEqual((True, True), self.cleaned(lambda: rewrite(
            self.plan_path, lambda stored: stored["warnings"].append("Synthetic"))))
        repository = self.service.repository
        self.assertEqual(
            before, repository._navigation_entry(repository.get(self.plan)))
        self.assert_the_next_one_removes_both()

    async def test_only_the_task_changed_outside_the_listed_fields(self):
        def change(stored):
            stored["events"][-1]["request_id"] = "synthetic-other-request"

        tasks = self.service.task_repository
        before = tasks._entries[self.task.task_id]
        self.assertEqual(
            (True, True), self.cleaned(lambda: rewrite(self.task_path, change)))
        self.assertEqual(
            before, tasks._navigation_entry(tasks.get(self.task.task_id)))
        self.assert_the_next_one_removes_both()

    async def test_a_changed_task_whose_plan_is_already_gone(self):
        self.plan_path.unlink()
        self.service.repository._remove_entry(self.plan)
        self.assertEqual(
            (False, True), self.cleaned(lambda: rewrite(self.task_path)))
        self.assert_the_next_one_removes_both()

    async def test_the_same_content_in_a_new_file(self):
        for path in (self.plan_path, self.task_path):
            with self.subTest(path.parent.name):
                self.assertEqual((True, True), self.cleaned(lambda: rewrite(path)))
        self.assert_the_next_one_removes_both()

    async def test_a_save_right_after_the_content_was_read(self):
        """The identity is older than the content, so it no longer fits."""

        for store, path in (
            (self.service.repository, self.plan_path),
            (self.service.task_repository, self.task_path),
        ):
            with self.subTest(type(store).__name__):
                load = store._load

                def then_save(wanted, *args, **kwargs):
                    found = load(wanted, *args, **kwargs)
                    if wanted == path:
                        rewrite(path)
                    return found

                with patch.object(store, "_load", then_save):
                    aged = store.aged(self.clock[0])
                self.assertIn(self.plan, aged)
                others = len(aged) - 1
                self.assertEqual(others, store.cleanup(aged=aged))
                self.assertTrue(path.exists())

    async def test_a_task_that_came_or_went(self):
        """The look read another task than the one that is there now."""

        other = self.task_path.with_name(f"{self.plan}.{'0' * 32}.json")
        self.assertEqual((True, True), self.cleaned(
            lambda: other.write_bytes(self.task_path.read_bytes())))
        other.unlink()
        self.assertEqual((True, False), self.cleaned(self.task_path.unlink))
        self.assert_the_next_one_removes_both()

    async def test_an_identity_nobody_can_read(self):
        repository, tasks = self.service.repository, self.service.task_repository
        for store, name in ((repository, "record_fence"), (tasks, "_record_stamp")):
            with self.subTest(name, when="at the look"), patch.object(
                store, name, return_value=None
            ):
                self.assertEqual({}, store.aged(self.clock[0]))
                self.service.run_retention_cleanup()
            self.assertEqual((True, True), needed.kept(self.service, self.plan))
            with self.subTest(name, when="at the removal"):
                broken = patch.object(store, name, return_value=None)
                self.addCleanup(patch.stopall)
                self.assertEqual((True, True), self.cleaned(broken.start))
                broken.stop()
        self.assert_the_next_one_removes_both()

    async def test_control_nothing_changed(self):
        self.assertEqual((False, False), self.cleaned(lambda: None))

    async def test_the_task_of_an_open_plan_stays(self):
        """A task record goes with its plan and never before it."""

        repository = self.service.repository
        plan = repository.get(self.plan)
        ended = plan.status
        plan.status = PlanStatus.VERIFICATION_REQUIRED
        repository.save(plan)
        self.assertNotIn(self.plan, repository.aged(self.clock[0]))
        self.assertIn(
            self.plan, self.service.task_repository.aged(self.clock[0]))
        self.assertEqual((True, True), self.cleaned(lambda: None))
        plan.status = ended
        repository.save(plan)
        self.assert_the_next_one_removes_both()


def cannot_be_asked(root, plan_path):
    """name -> what makes "is this plan still stored" a question without an
    answer, and what puts the plan back."""

    stored = plan_path.read_bytes()
    second = root / plan_path.name
    if second == plan_path:
        second = root / "operational-administration-v3" / plan_path.name

    def loop():
        plan_path.unlink()
        plan_path.symlink_to(plan_path)

    def file_again():
        plan_path.unlink()
        plan_path.write_bytes(stored)

    return {
        "read error": (loop, file_again),
        "two files for one plan": (
            lambda: second.write_bytes(stored), second.unlink),
    }


class PlanCannotBeAskedTests(_Ended):
    async def test_no_task_is_removed(self):
        """Without an answer the clean-up ends, and every task stays."""

        tasks = self.service.task_repository
        for name, (damage, repair) in cannot_be_asked(
            self.root / "plans", self.plan_path
        ).items():
            with self.subTest(name):
                before = sorted(tasks.root.glob("*.json"))
                self.assertIn(self.task_path, before)
                with self.assertRaises(ChangePlanStorageError):
                    self.cleaned(damage)
                self.assertEqual(before, sorted(tasks.root.glob("*.json")))
                self.assertTrue(os.path.lexists(self.plan_path))
                repair()
        self.assert_the_next_one_removes_both()


class PlanCannotBeAskedAtAStartTests(damaged._Served):
    async def test_the_start_goes_on(self):
        await self.finished_and_sent(age_hours=2400)
        plan = damaged._one(self.root, f"{self.finished_plan}.json")
        task = damaged._one(self.root, f".{self.finished_task}.json")
        look = F3RuntimeIntegration.plans_still_needed

        async def ready():
            service = application.GOVERNANCE.service
            return service.f3_runtime.readiness_state()["execution_ready"]

        for name, (damage, repair) in cannot_be_asked(self.root, plan).items():
            def then_damage(runtime, plan_ids):
                answer = look(runtime, plan_ids)
                self.assertNotIn(self.finished_plan, answer)
                damage()
                return answer

            with self.subTest(name), patch.object(
                F3RuntimeIntegration, "plans_still_needed", then_damage
            ), patch.object(application, "log_event") as logged:
                self.assertIs(True, await self.served(ready))
                self.assertIn(
                    "governance_retention_failed",
                    [call.args[2] for call in logged.call_args_list])
                self.assertTrue(task.exists())
            repair()
        self.assertIs(True, await self.served(ready))
        self.assertEqual((False, False), (plan.exists(), task.exists()))


class PlanInQuarantineTests(_Ended):
    """A plan that was moved to quarantine is not gone."""

    def folders(self):
        repository = self.service.repository
        return repository.quarantine, repository.operational_quarantine

    async def test_its_task_stays_for_a_copy_in_either_folder(self):
        for number in (0, 1):
            with self.subTest(folder=number):
                await self.asyncTearDown()
                await self.asyncSetUp()
                self.plan_path.unlink()
                copy = self.folders()[number] / f"{self.plan}.1.corrupt"
                copy.write_text("{", encoding="utf-8")
                self.start()
                self.assertEqual((False, True), needed.kept(self.service, self.plan))
                self.start()
                self.assertEqual((False, True), needed.kept(self.service, self.plan))
                # Control: no copy and no plan, so the task goes.
                copy.unlink()
                self.assert_the_next_one_removes_both()

    async def test_a_folder_that_cannot_be_listed(self):
        """Any plan may be in it: no task is removed."""

        self.plan_path.unlink()
        for folder in self.folders():
            with self.subTest(folder.parent.name):
                self.start(clean=False)
                tasks = self.service.task_repository
                before = sorted(tasks.root.glob("*.json"))
                self.assertIn(self.task_path, before)
                folder.rename(folder.with_name("away"))
                try:
                    folder.write_text("not a folder", encoding="utf-8")
                    self.service.run_retention_cleanup()
                    self.assertEqual(before, sorted(tasks.root.glob("*.json")))
                finally:
                    folder.unlink(missing_ok=True)
                    folder.with_name("away").rename(folder)
        self.assert_the_next_one_removes_both()

    async def test_the_folders_are_listed_once_and_after_the_plans(self):
        order = []

        def noted(name):
            real = getattr(ChangePlanRepository, name)

            def step(repository, *args, **kwargs):
                order.append(name)
                return real(repository, *args, **kwargs)

            return patch.object(ChangePlanRepository, name, step)

        self.assertLess(
            1, len(self.service.task_repository.aged(self.clock[0])))
        with noted("cleanup"), noted("quarantine_listing"):
            self.service.run_retention_cleanup()
        self.assertEqual(["cleanup", "quarantine_listing"], order)

    async def test_a_plan_that_comes_back_later_has_its_task(self):
        """An older version could not read the plan and moved it, unchanged."""

        self.service.repository._quarantine(self.plan_path)
        self.service.run_retention_cleanup()
        self.assertEqual(
            (False, True), (self.plan_path.exists(), self.task_path.exists()))
        self.start(clean=False)
        self.assertEqual(
            self.task.task_id,
            self.service.task_repository.get_for_plan(self.plan).task_id)
        self.assertIsNotNone(self.service.repository.get(self.plan))
        self.assertEqual([], list(self.folders()[0].iterdir()))
        self.assert_the_next_one_removes_both()


class DamagedPlanAtAStartTests(damaged._Served):
    async def test_its_old_task_stays(self):
        """Both kinds of plan, through three real starts.

        HAMCP-777: the damaged plan is set aside where it is. It counts as
        still stored, so its task stays too, until the plan is whole again.
        """

        await self.finished_and_sent(age_hours=2400)
        task = damaged._one(self.root, f".{self.finished_task}.json")

        async def ready():
            service = application.GOVERNANCE.service
            return service.f3_runtime.readiness_state()["execution_ready"]

        found = damaged._one(self.root, f"{self.finished_plan}.json")
        for folder in (self.root, self.root / "operational-administration-v3"):
            with self.subTest(folder.name):
                self.restore()
                whole = found.read_bytes()
                found.unlink()
                plan = folder / found.name
                damaged._corrupt(plan)
                for _start in range(damaged.STARTS):
                    self.assertIs(True, await self.served(ready))
                    self.assertEqual(
                        (True, True), (plan.exists(), task.exists()))
                    self.assertEqual([], list(
                        (folder / "quarantine").glob(f"{plan.stem}.*.corrupt")))
                # Control: with the plan back, a start removes both.
                plan.unlink()
                found.write_bytes(whole)
                self.assertIs(True, await self.served(ready))
                self.assertEqual(
                    (False, False), (found.exists(), task.exists()))


class PlanNamedByAnUndoTests(governed_rollback.RollbackTests):
    locals().update(without_its_tests(governed_rollback.RollbackTests))

    async def test_its_old_task_stays(self):
        """An undo planned later saves its source again: the task is old by
        then, the plan is not. The undo reads both."""

        began = self.service.now()
        source, _result = await self.forward()
        self.service.now = lambda: began + timedelta(days=60)
        _answer, undo = await self.rollback(source)
        self.service.now = lambda: began + timedelta(days=91)
        plan_id = source["plan_id"]
        plan = self.service.repository.get(plan_id)
        self.assertEqual(undo["plan_id"], plan.rollback.request_id)
        self.assertNotIn(plan_id, self.service.repository.aged(self.service.now()))
        self.assertIn(
            plan_id, self.service.task_repository.aged(self.service.now()))
        self.assertEqual(
            frozenset(), needed.still_needed(self.service, plan_id))
        self.service.run_retention_cleanup()
        self.assertEqual((True, True), needed.kept(self.service, plan_id))
        self.service.now = lambda: began + timedelta(days=152)
        self.service.run_retention_cleanup()
        self.assertEqual((False, False), needed.kept(self.service, plan_id))


class ReleaseOwedWithoutATaskTests(needed._Undo):
    """R1-F02: a decided release whose entry is owed; no row, no file, no task."""

    async def owed(self):
        self.open(1)
        self.start()
        await self.runtime.recover_once("startup")
        await self.passes(3)
        children = self.runtime.children
        with patch.object(
            self.service.audit, "write_batch", lambda entries, **_kwargs: 0
        ), patch.object(
            children, "write_terminal_obligation",
            side_effect=needed.ExecutionStorageError("x"),
        ):
            self.assertEqual(needed.RELEASED, await needed.release(
                self.runtime, self.fixture["child_id"]))
        self.assertEqual((), self.runtime.locks.records())
        self.assertEqual((), children.terminal_obligation_names())
        plan_id = self.plan_id
        drop_task(self.service, plan_id)
        self.clock[0] += timedelta(days=200)
        return plan_id

    async def closes(self, plan_id):
        """The entry is delivered; then the next start removes the plan."""

        child_id = self.fixture["child_id"]
        self.assertIsNotNone(
            self.runtime.children.runtime(child_id)["hold_release_authority"])
        await self.runtime.recover_once("startup")
        await self.passes(8)
        self.assertIsNone(
            self.runtime.children.runtime(child_id)["hold_release_authority"])
        self.assertEqual((True, False), needed.kept(self.service, plan_id))
        self.start()
        self.assertEqual((False, False), needed.kept(self.service, plan_id))

    async def test_the_plan_stays_until_the_entry_is_delivered(self):
        plan_id = await self.owed()
        self.start()
        self.assertEqual((True, False), needed.kept(self.service, plan_id))
        await self.closes(plan_id)

    async def test_outside_the_first_page_of_the_recovery(self):
        plan_id = await self.owed()
        first = self.runtime.children.all_declarations()[0]["child_id"]
        self.assertNotEqual(self.fixture["child_id"], first)
        with patch.object(
            runtime_module, "ORPHAN_RECOVERY_SCAN_LIMIT", 1
        ), patch.object(runtime_module, "RECOVERY_DECLARATION_PAGE_SIZE", 1):
            self.start()
            self.assertEqual((True, False), needed.kept(self.service, plan_id))
            await self.closes(plan_id)

    async def test_a_step_that_no_list_of_steps_names(self):
        plan_id = await self.owed()
        children = self.runtime.children
        task_id = children.declaration(self.fixture["child_id"])["public_task_id"]
        manifest = children.root / f"{task_id}.manifest.json"
        away = manifest.with_name(manifest.name + ".away")
        manifest.rename(away)
        self.assertNotIn(self.fixture["child_id"], [
            item["child_id"] for item in children.all_declarations()])
        self.start()
        self.assertEqual((True, False), needed.kept(self.service, plan_id))
        away.rename(manifest)
        await self.closes(plan_id)

    async def test_only_a_file_in_no_list_is_opened(self):
        self.open(200)
        self.start(clean=False)
        children = self.runtime.children
        declared = children.all_declarations()
        self.assertEqual(2, len(declared))
        with patch.object(children, "_envelope_at", wraps=children._envelope_at) as read:
            self.assertEqual((), children.undeclared_children(declared))
            read.assert_not_called()
            (left,) = children.undeclared_children(declared[1:])
            read.assert_called_once()
        self.assertEqual(declared[0]["child_id"], left["child_id"])

    async def test_a_file_in_no_list_that_cannot_be_read(self):
        """Nobody can say whose it is, so nothing is removed at all."""

        await self.ended()
        path = self.runtime.children.root / f"{'0' * 64}.child.json"
        path.write_text("{", encoding="utf-8")
        before = self.records()
        with self.assertLogs(level="WARNING") as logged:
            self.assertEqual(0, self.service.run_retention_cleanup())
        self.assertIn("governance_retention_skipped", [
            getattr(line, "event", None) for line in logged.records])
        self.assertEqual(before, self.records())
        path.unlink()
        self.assertLess(0, self.service.run_retention_cleanup())

    async def test_more_files_than_the_store_may_have(self):
        await self.ended()
        before = self.records()
        with patch(
            "ha_mcp_engineering.f3_runtime.repository.MAX_F3_CHILD_EXECUTIONS", 1
        ):
            self.assertEqual(0, self.service.run_retention_cleanup())
        self.assertEqual(before, self.records())


class UnfinishedStepWithoutATaskTests(restored._LaterSteps):
    async def test_the_plan_stays_until_the_step_has_ended(self):
        """R1-F02: the step was sent; its result is not proven yet."""

        change = await self.cut_off()
        plan_id = change["plan_id"]
        child_id = self.runtime.children.declarations_for_task(
            self.task(change).task_id)[0]["child_id"]
        drop_task(self.service, plan_id)
        self.clock[0] += timedelta(days=200)
        self.assertIn(plan_id, self.service.repository.aged(self.clock[0]))
        self.assertFalse(self.runtime.children.get(child_id).terminal)
        # Its rows would keep the plan too: here only the step can.
        with patch.object(self.runtime.locks, "records", return_value=()):
            self.service.run_retention_cleanup()
        self.assertEqual((True, False), needed.kept(self.service, plan_id))
        await self.sweep("startup")
        for _ in range(8):
            self.clock[0] += timedelta(hours=1)
            await self.sweep()
        self.assertTrue(self.runtime.children.get(child_id).terminal)
        self.assertEqual((), self.runtime.locks.records())
        self.clock[0] += timedelta(days=200)
        self.service.run_retention_cleanup()
        self.assertEqual((False, False), needed.kept(self.service, plan_id))


_Script = type(
    "_Script", (stranded.ConfigurationScriptFamilyTests,),
    without_its_tests(stranded.ConfigurationScriptFamilyTests))


class InterruptedCleanUpMarkTests(_Script):
    """R1-F03: stopped after the last lock was released, before the mark went."""

    async def test_both_stay_until_the_recovery_has_ended_it(self):
        original = F3RuntimeIntegration._release_terminal_parent_child_locks

        def release_then_stop(runtime, declaration, record):
            original(runtime, declaration, record)
            raise stranded._Crash()

        _task_id, child_id, *_rest = await self._stop_during_cleanup(
            lambda: patch.object(
                F3RuntimeIntegration, "_release_terminal_parent_child_locks",
                release_then_stop))
        self.assertEqual((), self.runtime.locks.records())
        plan_id = self.runtime.children.declaration(child_id)["plan_id"]
        # A new process ends the plan and stops before its first recovery.
        self._compose()
        self.service.get_plan(plan_id)
        self.assertEqual(PlanStatus.EXPIRED, self.repository.get(plan_id).status)
        self.clock[0] += RETENTION
        self._compose()
        self.assertIn(plan_id, self.repository.aged(self.clock[0]))
        self.service.run_retention_cleanup()
        self.assertEqual((True, True), needed.kept(self.service, plan_id))
        self.assertEqual(
            runtime_module.TERMINAL_PARENT_CLEANUP_PENDING, self._marker(child_id))
        self._reads_unavailable(0)
        await self.runtime.recover_once("startup")
        await self._pass()
        self.assertEqual(
            runtime_module.TERMINAL_PARENT_READBACK_RESULT, self._marker(child_id))
        self._compose()
        self.service.run_retention_cleanup()
        self.assertEqual((False, False), needed.kept(self.service, plan_id))


_Inventory = type(
    "_Inventory", (inventory.DowngradeInventoryTests,),
    without_its_tests(inventory.DowngradeInventoryTests))


class EveryDutyOfTheInventoryTests(_Inventory):
    """What health still counts before a downgrade also keeps the plan."""

    async def finished_lock_cleanup(self):
        """Verified, then the process stopped before the locks were released."""

        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        locks, children = type(self.runtime.locks), self.runtime.children
        real = locks.release

        def stop(store, handle, *args, **kwargs):
            record = children.get(handle.owner.task_id)
            if record is not None and record.terminal:
                raise stranded._Crash()
            return real(store, handle, *args, **kwargs)

        with patch.object(locks, "release", stop), self.assertRaises(stranded._Crash):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        await self.assert_pending("finished_lock_cleanup")

    async def unsent_lock_cleanup(self):
        plan = await self._grant(await self.reload())
        with patch.object(
            inventory.SharedOperationExecutor, "_validate_preflight",
            return_value="rejected",
        ), patch.object(
            self.runtime.locks, "release", side_effect=stranded._Crash()
        ), self.assertRaises(stranded._Crash):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        await self.sweeps(1)
        await self.assert_pending("unsent_lock_cleanup")

    async def test_each_one_keeps_the_plan(self):
        cases = inventory.DowngradeInventoryTests
        states = {
            "child_not_finished": cases.test_a_child_that_is_not_finished,
            "parent_not_finished": cases.test_a_parent_that_is_not_finished,
            "audit_tail_undelivered": cases.test_an_audit_tail,
            "hold_not_made": cases.test_a_lock_that_never_became_a_hold,
            "timed_hold_waiting": cases.test_a_hold_that_waits_for_24_hours,
            "release_audit_owed": cases.test_a_release_whose_audit_entry_is_owed,
            "parent_cleanup_pending": cases.test_a_cleanup_that_is_pending,
            "unsent_lock_cleanup": type(self).unsent_lock_cleanup,
            "finished_lock_cleanup": type(self).finished_lock_cleanup,
            "lock_undetermined": cases.test_a_lock_nobody_can_attribute,
            "obligation_file": cases.test_an_obligation_file_nobody_can_read,
        }
        self.assertEqual(set(runtime_module._DOWNGRADE_DUTIES), set(states))
        for kind, state in states.items():
            for task_missing in (False, True):
                if task_missing and kind == "parent_not_finished":
                    # The duty is the task's own: without it there is none.
                    continue
                with self.subTest(kind, task_missing=task_missing):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    # Each state proves itself that the inventory counts it.
                    await state(self)
                    (declaration,) = self.runtime.children.all_declarations()
                    plan_id = declaration["plan_id"]
                    if task_missing:
                        drop_task(self.service, plan_id)
                    answer = needed.still_needed(self.service, plan_id)
                    # A file nobody can read may be any plan's: no plan goes.
                    self.assertEqual(
                        None if kind == "obligation_file" else {plan_id}, answer)
                    self.clock.advance(days=200)
                    self.service.run_retention_cleanup()
                    self.assertEqual(
                        (True, not task_missing), needed.kept(self.service, plan_id))


if __name__ == "__main__":
    unittest.main()
