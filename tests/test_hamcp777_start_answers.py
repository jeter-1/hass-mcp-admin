"""HAMCP-777: what a start says and reserves, one rule at a time.

The changes are real ones, made through F3: one with three steps that stopped
before one of them, and one with a single step that was sent. The gateways are
synthetic; nothing here talks to a Home Assistant.
"""

from __future__ import annotations

from datetime import timedelta
import json
import unittest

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
