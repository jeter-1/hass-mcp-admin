"""HAMCP-777: what a start says and reserves, one rule at a time.

The changes are real ones, made through F3: one with three steps that stopped
before one of them, and one with a single step that was sent. The gateways are
synthetic; nothing here talks to a Home Assistant.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
import json
import shutil
import unittest
from unittest.mock import patch

from tests import test_f3_lock_manager as lock_tests
from tests import test_hamcp777_restored_backup as restored
from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp911_interrupted_step as interrupted

from ha_mcp_engineering.f3_runtime.repository import (
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.governance import set_aside
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError


def lock_rows(root):
    return next(root.rglob("f3-operation-locks-v1/state.json"))


class ThreeStepTests(interrupted._Interrupted):
    """A change of three steps; the process stopped before one of them."""

    start_with_a_survey = restored.RestoredBackupTests.start_with_a_survey

    def files(self):
        plans = self.root / "plans"
        task_id = self.task(self.created).task_id
        (plan,) = plans.rglob(f"{self.created['plan_id']}.json")
        (task,) = plans.rglob(f"{self.created['plan_id']}.{task_id}.json")
        return plan, task

    def step_file(self, number):
        task_id = self.task(self.created).task_id
        declaration = self.runtime.children.declarations_for_task(task_id)[number]
        return self.runtime.children._path(declaration["child_id"])

    def missing(self, survey=None):
        """The look itself; a refusal is an answer here as well."""

        plans = self.root / "plans"
        try:
            return set_aside.changes_with_a_missing_record(
                plans,
                survey or set_aside.survey_records(plans),
                children=self.runtime.children,
                rows=self.runtime.locks.records(),
            )
        except (ExecutionStorageError, ExecutionTaskStorageError) as exc:
            return exc

    async def test_a_change_with_both_records_lacks_none(self):
        """Also when the survey did not see its task."""

        for step in range(3):
            with self.subTest(step=step):
                await self.fresh()
                await self.stopped_before(step)
                survey = set_aside.survey_records(self.root / "plans")
                self.assertEqual((), self.missing(survey))
                survey.task_plans.pop(self.task(self.created).task_id)
                self.assertEqual((), self.missing(survey))

    async def test_a_damaged_change_is_not_also_one_with_a_missing_record(self):
        for which in range(2):
            for damage in ("corrupt", "quarantined", "only in quarantine"):
                with self.subTest(which=("plan", "task")[which], damage=damage):
                    await self.fresh()
                    await self.stopped_before(1)
                    path = self.files()[which]
                    if damage == "only in quarantine":
                        folder = path.parent / "quarantine"
                        folder.mkdir(exist_ok=True)
                        path.write_text("{", encoding="utf-8")
                        path.rename(folder / f"{path.stem}.1.corrupt")
                    else:
                        steps.DAMAGES[damage](path, self.root / "plans")
                    survey = set_aside.survey_records(self.root / "plans")
                    self.assertEqual(
                        {self.created["plan_id"]}, set(survey.changes))
                    self.assertEqual((), self.missing(survey))

    async def test_a_change_that_failed_partway_needs_no_record_any_more(self):
        """Its later steps have no record and never will."""

        for which in range(2):
            with self.subTest(which=("plan", "task")[which]):
                await self.fresh()
                await self.stopped_before(0)
                task_id = self.task(self.created).task_id
                files = self.files()
                await self.passes(
                    interrupted.ORDERS[0], 25 * 3600 * interrupted.SECOND)
                children = self.runtime.children
                records = [
                    children.get(step["child_id"])
                    for step in children.declarations_for_task(task_id)
                ]
                self.assertTrue(records[0].terminal)
                self.assertNotEqual(
                    "succeeded_verified", records[0].normalized_outcome)
                self.assertEqual([None, None], records[1:])
                files[which].unlink()
                self.assertEqual((), self.missing())

    async def test_a_step_that_does_not_read_is_no_answer(self):
        """No record is missed here before every step was read."""

        for which in range(2):
            for number in (0, 2):
                for damage in ("gone", "corrupt"):
                    with self.subTest(which=which, step=number, damage=damage):
                        await self.fresh()
                        await self.stopped_before(1)
                        step = self.step_file(number)
                        self.files()[which].unlink()
                        (named,) = self.missing()
                        self.assertEqual(
                            (self.created["plan_id"], which == 0, which == 1),
                            (named.plan_id, named.plan_missing, named.task_missing),
                        )
                        if damage == "gone":
                            step.unlink()
                        else:
                            step.write_text("{", encoding="utf-8")
                        self.assertIsInstance(
                            self.missing(), ExecutionRecordCorrupt)

    async def test_a_readable_plan_alone_says_its_locks(self):
        """Without a lock row, for a change of more than one step."""

        for step in range(3):
            with self.subTest(step=step):
                await self.fresh()
                await self.stopped_before(step)
                rows = lock_rows(self.root / "plans")
                self.files()[1].write_text("{", encoding="utf-8")
                self.start_with_a_survey()
                expected = self.runtime.locks.set_aside_locks().reservations
                self.assertTrue(expected)
                state = json.loads(rows.read_text(encoding="utf-8"))
                state["records"] = []
                rows.write_text(json.dumps(state), encoding="utf-8")
                try:
                    self.start_with_a_survey()
                except ExecutionTaskStorageError as exc:
                    self.fail(f"the start refused: {exc}")
                self.assertEqual((), tuple(self.runtime.locks.records()))
                self.assertEqual(
                    {(item.key, item.mode) for item in expected},
                    {(item.key, item.mode) for item in
                     self.runtime.locks.set_aside_locks().reservations},
                )

    async def stopped_before_any_step(self):
        """The change is approved and stored; none of its steps has a record."""

        self.created = await self.create_hvac_plan()
        await self.approve(self.created)
        kept = self.root.with_name(self.root.name + "-no-step")
        self.addCleanup(shutil.rmtree, kept, ignore_errors=True)

        def stop(*_args, **_kwargs):
            shutil.copytree(self.root, kept)
            raise SystemExit("synthetic kill")

        with patch.object(self.runtime.children, "claim", stop), \
                self.assertRaises(SystemExit):
            await self.service.apply(
                self.created["plan_id"], self.created["plan_hash"])
        shutil.rmtree(self.root)
        shutil.copytree(kept, self.root)
        self.start_again()
        self.assertEqual([None, None, None], self.records())
        self.assertEqual((), tuple(self.runtime.locks.records()))

    def step_ids(self):
        task_id = self.task(self.created).task_id
        return [step["child_id"] for step in
                self.runtime.children.declarations_for_task(task_id)]

    def records(self):
        return [self.runtime.children.get(step) for step in self.step_ids()]

    async def test_a_change_that_ended_before_any_step_needs_no_lock(self):
        """Its task alone says that it ended: there is no step to ask."""

        await self.stopped_before_any_step()
        self.clock[0] += 25 * 3600 * interrupted.SECOND
        for number in range(3):
            await self.service.reconcile_execution_tasks(
                trigger="periodic" if number else "startup")
        self.assertEqual(
            "failed_pre_dispatch", self.task(self.created).state.value)
        self.assertEqual([None, None, None], self.records())
        damaged = self.created["plan_id"]
        self.files()[0].write_text("{", encoding="utf-8")
        try:
            self.start_with_a_survey()
        except ExecutionTaskStorageError as exc:
            self.fail(f"the start refused: {exc}")
        aside = self.runtime.locks.set_aside_locks()
        self.assertEqual(
            {damaged}, {step.plan_id for step in aside.steps.values()})
        self.assertEqual((), aside.reservations)

        await self.runtime.recover_once("startup")
        self.created = await self.create_hvac_plan()
        self.assertNotEqual(damaged, self.created["plan_id"])
        await self.approve(self.created)
        result = await self.service.apply(
            self.created["plan_id"], self.created["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assertEqual(3, len(self.sent()))

    async def assert_both_damaged_and_no_lock_needed(self):
        """Neither record can say that the change ended; its steps can."""

        damaged = self.created["plan_id"]
        for path in self.files():
            path.write_text("{", encoding="utf-8")
        try:
            self.start_with_a_survey()
        except ExecutionTaskStorageError as exc:
            self.fail(f"the start refused: {exc}")
        aside = self.runtime.locks.set_aside_locks()
        self.assertEqual(
            {damaged}, {step.plan_id for step in aside.steps.values()})
        self.assertEqual((), aside.reservations)

        await self.runtime.recover_once("startup")
        before = len(self.sent())
        self.created = await self.create_hvac_plan()
        await self.approve(self.created)
        result = await self.service.apply(
            self.created["plan_id"], self.created["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assertEqual(before + 3, len(self.sent()))

    async def test_a_change_with_all_steps_done_needs_no_lock(self):
        self.created = await self.create_hvac_plan()
        await self.approve(self.created)
        as_before = copy.deepcopy(self.gateway.configs)
        await self.service.apply(
            self.created["plan_id"], self.created["plan_hash"])
        self.assertEqual(
            ["succeeded_verified"] * 3,
            [record.normalized_outcome for record in self.records()])
        self.gateway.configs = as_before
        await self.assert_both_damaged_and_no_lock_needed()

    async def test_a_change_with_a_failed_step_needs_no_lock(self):
        """Its later steps have no record and never will."""

        await self.stopped_before(0)
        await self.passes(
            interrupted.ORDERS[0], 25 * 3600 * interrupted.SECOND)
        first, *later = self.records()
        self.assertTrue(first.terminal)
        self.assertNotEqual("succeeded_verified", first.normalized_outcome)
        self.assertEqual([None, None], later)
        await self.assert_both_damaged_and_no_lock_needed()

    async def test_a_lock_without_a_row_belongs_to_the_step_that_is_open(self):
        """The first step that has not ended, not the last one of the change."""

        for step in (None, 0, 1, 2):
            with self.subTest(stopped_before=step):
                await self.fresh()
                if step is None:
                    await self.stopped_before_any_step()
                else:
                    await self.stopped_before(step)
                    rows = lock_rows(self.root / "plans")
                    state = json.loads(rows.read_text(encoding="utf-8"))
                    state["records"] = []
                    rows.write_text(json.dumps(state), encoding="utf-8")
                open_step = self.step_ids()[step or 0]
                self.files()[1].write_text("{", encoding="utf-8")
                self.start_with_a_survey()
                locks = self.runtime.locks
                self.assertEqual((), tuple(locks.records()))
                aside = locks.set_aside_locks()
                self.assertTrue(aside.reservations)
                self.assertEqual(
                    {open_step}, {item.task_id for item in aside.reservations})
                blockers = locks.set_aside_blockers(
                    [
                        lock_tests.LockRequest(
                            item.key, (lock_tests.LockScope.RESOURCE,),
                            lock_tests.LockMode.EXCLUSIVE, ("synthetic",))
                        for item in aside.reservations
                    ],
                    now=self.service.now(),
                )
                self.assertEqual(
                    {(item.key, open_step, self.created["plan_id"],
                      aside.steps[open_step].ends_after_send)
                     for item in aside.reservations},
                    {(item.key, item.task_id, item.plan_id,
                      item.ends_after_send) for item in blockers},
                )


class OneSentStepTests(steps._Reload, unittest.IsolatedAsyncioTestCase):
    """One reload that was sent and has no known result."""

    def locks(self, service):
        return {
            (item.key, item.mode) for item in self.reserved(service)}

    async def test_the_step_alone_says_its_locks(self):
        """Its plan does not read, and its lock rows are not the ones it took."""

        await self.make()
        self.at(self.sent_at + timedelta(seconds=60))
        expected = self.locks(self.start(self.damaged_copy("plan")))
        self.assertTrue(expected)
        for change in (steps._mode, steps._one_gone, steps._all_gone):
            with self.subTest(change=change.__name__):
                root = self.damaged_copy("plan", change=change)
                try:
                    service = self.start(root)
                except ExecutionTaskStorageError as exc:
                    self.fail(f"the start refused: {exc}")
                self.assertEqual(expected, self.locks(service))

    async def test_an_ended_step_does_not_stop_an_unrelated_change(self):
        """Its rows are ordinary ones and their lease is over.

        They stop the same change. Another one needs only what both can share.
        """

        await self.make_ended(steps.MANUAL)
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(which)
                self.at(self.ended_at + timedelta(seconds=5))
                service = self.start(root)
                self.assertEqual((), self.reserved(service))
                await self.sweep(service, self.clock(), "startup")
                self.at(self.ended_at + timedelta(minutes=15))
                held = [row for row in service.f3_runtime.locks.records()
                        if row.task_id == self.child_id]
                self.assertIn(
                    ("home_assistant:core", "shared"),
                    {(row.key, row.mode) for row in held})
                for row in held:
                    self.assertFalse(row.conflict_hold)
                    self.assertLess(
                        datetime.fromisoformat(row.lease_expires_at),
                        self.clock())
                self.lifecycle.mode = "success"
                with patch.object(
                    self, "create",
                    lambda other: other.create_reload_plan(
                        reload_target="script"),
                ):
                    result, sent = await self.again(service)
                self.assertEqual("succeeded_verified", result["task_state"])
                self.assertEqual(1, sent)

    async def test_what_an_earlier_start_reserved_is_over(self):
        """A later start in the same process that fails keeps none of it."""

        await self.make()
        self.at(self.sent_at + timedelta(seconds=60))
        root = self.damaged_copy("plan")
        locks = self.start(root).f3_runtime.locks
        self.assertTrue(locks.set_aside_locks().reservations)
        self.assertEqual({self.child_id}, set(locks.set_aside_locks().steps))
        # A name that belongs to no change: the next survey refuses.
        folder = self.stored(root, "task").parent / "quarantine"
        folder.mkdir(exist_ok=True)
        (folder / "unnamed.corrupt").write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(
            ExecutionTaskStorageError, "quarantined task record has no valid name"
        ):
            self.start(root)
        self.assertEqual((), locks.set_aside_locks().reservations)
        self.assertEqual({}, locks.set_aside_locks().steps)


if __name__ == "__main__":
    unittest.main()
