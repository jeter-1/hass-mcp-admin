"""HAMCP-777: what the survey of a start says about damaged records.

The survey reads files only. A damaged change that can be named as a whole is
answered with its records; everything that stays unclear raises, and the start
then keeps all governed changes off. No file is written, moved or deleted.

Synthetic plans, tasks and manifests only; offline.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sys
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.f3_runtime.repository import (  # noqa: E402
    CHILD_EXECUTION_NAMESPACE,
    INITIALIZATION_MODEL,
    ChildExecutionRepository,
    ExecutionStorageError,
    canonical_hash,
)
from ha_mcp_engineering.governance import set_aside  # noqa: E402
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    NOTHING_SET_ASIDE,
    OPERATIONAL_NAMESPACE,
)
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    TERMINAL_TASK_STATES,
    ExecutionTask,
    ExecutionTaskState,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
    TASK_NAMESPACE,
)
from tests.test_hamcp777_set_aside_records import StoreCase, plan_bytes  # noqa: E402
from tests.hamcp878_fixtures import (  # noqa: E402
    MIDDLE,
    OPENING,
    FailedListing,
)


SECRET = "synthetic-secret-value-0123456789"


class SurveyCase(StoreCase):
    """One good change beside the damaged one, in every test."""

    def setUp(self):
        super().setUp()
        self.repository = ExecutionTaskRepository(self.root)
        self.steps_root = self.root / CHILD_EXECUTION_NAMESPACE
        self.steps_root.mkdir()
        self.good = self.change()
        self.bad = self.change()

    def change(self):
        plan_id = self.plan()
        item = self.task(self.repository, plan_id)
        self.manifest(item)
        return item

    def manifest(self, item, *, steps=2, plan_id=None, path=None, **changes):
        value = {
            "model": INITIALIZATION_MODEL,
            "public_task": item.to_dict(),
            "sequence_hash": "0" * 64,
            "declarations": [
                {
                    "child_id": canonical_hash([item.task_id, number]),
                    "public_task_id": item.task_id,
                    "plan_id": plan_id or item.plan_id,
                }
                for number in range(steps)
            ],
            **changes,
        }
        value["manifest_hash"] = canonical_hash(value)
        path = path or self.manifest_file(item)
        path.write_text(json.dumps(value), encoding="utf-8")
        return value

    def manifest_file(self, item) -> Path:
        return self.steps_root / f"{item.task_id}.manifest.json"

    def task_file(self, item) -> Path:
        return self.tasks_root / f"{item.plan_id}.{item.task_id}.json"

    def quarantined(self, path: Path, seconds: int = 1) -> Path:
        folder = path.parent / "quarantine"
        folder.mkdir(exist_ok=True)
        return folder / f"{path.stem}.{seconds}.corrupt"

    def survey(self, **options):
        before = self.files()
        try:
            return set_aside.survey_records(self.root, **options)
        finally:
            self.assertEqual(before, self.files())

    def only_change(self, **options):
        survey = self.survey(**options)
        self.assertEqual({self.bad.plan_id}, set(survey.changes))
        return survey.changes[self.bad.plan_id]

    def assert_unproven(self, reason: str, **options) -> None:
        with self.assertRaises(ExecutionTaskStorageError) as caught:
            self.survey(**options)
        self.assertEqual(reason, str(caught.exception))


class NamedChangeTests(SurveyCase):
    def test_good_records_give_an_empty_answer(self):
        survey = self.survey()
        self.assertEqual({}, survey.changes)
        self.assertEqual(NOTHING_SET_ASIDE, survey.records)
        self.assertEqual({self.good.plan_id, self.bad.plan_id}, survey.plan_ids)
        self.assertEqual(
            {item.task_id: item.plan_id for item in (self.good, self.bad)},
            survey.task_plans,
        )

    def test_an_empty_folder_gives_an_empty_answer(self):
        survey = set_aside.survey_records(self.root / "never written")
        self.assertEqual({}, survey.changes)

    def test_every_kind_of_damage_to_a_plan(self):
        path = self.plan_file(self.bad.plan_id)
        good = path.read_bytes()
        for name, content in {
            "empty": b"",
            "half": good[: len(good) // 2],
            "not text": b"\xff\xfe\x00",
            "a list": b"[]",
            "a number": b"7",
            "an empty object": b"{}",
            "nested too deep": b"[" * 100_000,
            "another plan": plan_bytes(uuid.uuid4().hex),
        }.items():
            with self.subTest(name):
                path.write_bytes(content)
                change = self.only_change()
                self.assertEqual((True, False), (change.plan_bad, change.task_bad))
                self.assertIsNone(change.plan)
                self.assertEqual(self.bad.task_id, change.task.task_id)
                self.assertEqual(2, len(change.declarations))

    def test_a_plan_that_cannot_be_opened(self):
        path = self.plan_file(self.bad.plan_id)
        path.unlink()
        path.mkdir()
        self.assertTrue(self.only_change().plan_bad)

    def test_every_kind_of_damage_to_a_task(self):
        path = self.task_file(self.bad)
        good = json.loads(path.read_text(encoding="utf-8"))
        for name, content in {
            "corrupt": "{",
            "a list": "[]",
            "another plan": json.dumps({**good, "plan_id": uuid.uuid4().hex}),
            "another task": json.dumps({**good, "task_id": uuid.uuid4().hex}),
        }.items():
            with self.subTest(name):
                path.write_text(content, encoding="utf-8")
                change = self.only_change()
                self.assertEqual((False, True), (change.plan_bad, change.task_bad))
                self.assertIsNone(change.task)
                self.assertEqual(self.bad.plan_id, change.plan.plan_id)
                self.assertEqual(self.bad.task_id, change.task_id)

    def test_the_task_file_holds_the_whole_task_of_another_change(self):
        """It is a good record, but it says nothing about this change."""

        ended = self.change()
        ended.append_event(
            "cancelled", ended.updated_at,
            new_state=ExecutionTaskState.CANCELLED_PRE_DISPATCH,
        )
        self.repository.save(ended)
        plan = self.plan_file(self.bad.plan_id)
        good = plan.read_bytes()
        for other, terminal in ((self.good, False), (ended, True)):
            raw = self.task_file(other).read_bytes()
            self.assertEqual(
                terminal,
                ExecutionTask.from_dict(json.loads(raw)).state
                in TERMINAL_TASK_STATES,
            )
            for plan_too in (False, True):
                with self.subTest(other_ended=terminal, plan_too=plan_too):
                    self.task_file(self.bad).write_bytes(raw)
                    plan.write_bytes(b"{" if plan_too else good)
                    survey = self.survey()
                    self.assertEqual({self.bad.plan_id}, set(survey.changes))
                    self.assertEqual({self.bad.task_id}, survey.records.bad_tasks)
                    change = survey.changes[self.bad.plan_id]
                    self.assertEqual(
                        (plan_too, True), (change.plan_bad, change.task_bad)
                    )
                    self.assertIsNone(change.task)
                    self.assertEqual(self.bad.task_id, change.task_id)
                    if plan_too:
                        self.assertFalse(change.readable_half_ended)

    def test_both_records_are_damaged(self):
        self.plan_file(self.bad.plan_id).write_text("{", encoding="utf-8")
        self.task_file(self.bad).write_text("{", encoding="utf-8")
        records = self.survey().records
        self.assertEqual({self.bad.plan_id}, records.bad_plans)
        self.assertEqual({self.bad.task_id}, records.bad_tasks)

    def test_the_records_name_the_whole_change(self):
        self.plan_file(self.bad.plan_id).write_text("{", encoding="utf-8")
        records = self.survey().records
        self.assertEqual({self.bad.plan_id}, records.plan_ids)
        self.assertEqual({self.bad.task_id}, records.task_ids)
        self.assertEqual(
            {canonical_hash([self.bad.task_id, number]) for number in range(2)},
            records.step_ids,
        )
        self.assertEqual({self.bad.plan_id}, records.bad_plans)
        self.assertEqual(frozenset(), records.bad_tasks)

    def test_a_plan_in_the_second_folder(self):
        folder = self.root / OPERATIONAL_NAMESPACE
        folder.mkdir()
        self.plan_file(self.bad.plan_id).rename(folder / f"{self.bad.plan_id}.json")
        self.assertEqual({}, self.survey().changes)
        (folder / f"{self.bad.plan_id}.json").write_text("{", encoding="utf-8")
        self.assertTrue(self.only_change().plan_bad)

    def test_a_plan_without_a_task(self):
        plan_id = self.plan()
        self.plan_file(plan_id).write_text("{", encoding="utf-8")
        survey = self.survey()
        change = survey.changes[plan_id]
        self.assertIsNone(change.task_id)
        self.assertEqual((), change.declarations)
        self.assertEqual({plan_id}, survey.records.plan_ids)
        self.assertEqual(frozenset(), survey.records.task_ids)


class QuarantineCopyTests(SurveyCase):
    def test_a_plan_of_which_only_a_copy_is_left(self):
        path = self.plan_file(self.bad.plan_id)
        path.rename(self.quarantined(path))
        survey = self.survey()
        self.assertTrue(survey.changes[self.bad.plan_id].plan_bad)
        self.assertEqual({self.bad.plan_id}, survey.only_quarantined)

    def test_many_copies_are_one_bad_record(self):
        path = self.plan_file(self.bad.plan_id)
        self.quarantined(path, 1).write_text("{", encoding="utf-8")
        path.rename(self.quarantined(path, 2))
        self.assertEqual({self.bad.plan_id}, self.survey().records.bad_plans)

    def test_a_plan_copy_beside_a_live_plan_changes_nothing(self):
        path = self.plan_file(self.bad.plan_id)
        self.quarantined(path).write_text("{", encoding="utf-8")
        self.assertEqual({}, self.survey().changes)

    def test_the_copy_of_an_effect_record_names_no_plan(self):
        folder = self.root / "quarantine"
        folder.mkdir()
        (folder / f"{uuid.uuid4().hex}.effects.1.corrupt").write_text("{")
        self.assertEqual({}, self.survey().changes)

    def test_a_task_copy_counts_with_and_without_a_live_file(self):
        path = self.task_file(self.bad)
        self.quarantined(path).write_bytes(path.read_bytes())
        for name in ("beside a live file", "alone"):
            with self.subTest(name):
                change = self.only_change()
                self.assertEqual((False, True), (change.plan_bad, change.task_bad))
                self.assertIsNone(change.task)
            path.unlink(missing_ok=True)

    def test_a_live_task_with_a_copy_is_never_the_readable_half(self):
        self.plan_file(self.bad.plan_id).write_text("{", encoding="utf-8")
        path = self.task_file(self.bad)
        self.quarantined(path).write_text("{", encoding="utf-8")
        change = self.only_change()
        self.assertIsNone(change.plan)
        self.assertIsNone(change.task)
        self.assertFalse(change.readable_half_ended)


class KnownSecretTests(SurveyCase):
    """An unfinished plan with such text can never be saved again."""

    def write(self, *, ended: bool) -> None:
        path = self.plan_file(self.bad.plan_id)
        value = json.loads(path.read_text(encoding="utf-8"))
        value["title"] = f"Note {SECRET}"
        if not ended:
            value["status"] = "applying"
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_an_unfinished_plan_is_bad_and_still_readable(self):
        self.write(ended=False)
        self.assertEqual({}, self.survey().changes)
        change = self.only_change(sensitive_values=("", SECRET))
        self.assertTrue(change.plan_bad)
        self.assertEqual(self.bad.plan_id, change.plan.plan_id)

    def test_a_finished_plan_is_not_set_aside(self):
        self.write(ended=True)
        self.assertEqual({}, self.survey(sensitive_values=(SECRET,)).changes)

    def test_a_plan_that_cannot_be_checked_is_bad(self):
        self.write(ended=False)
        with mock.patch.object(
            set_aside, "persistence_safety_errors", side_effect=RuntimeError
        ):
            self.assertTrue(self.only_change(sensitive_values=("other",)).plan_bad)


class UnclearTests(SurveyCase):
    def damage_plan(self) -> None:
        self.plan_file(self.bad.plan_id).write_text("{", encoding="utf-8")

    def damage_task(self) -> None:
        self.task_file(self.bad).write_text("{", encoding="utf-8")

    def test_file_names_that_name_no_record(self):
        path = self.root / "notes.json"
        path.write_text("{}", encoding="utf-8")
        self.assert_unproven("a plan record has no valid file name")
        path.rename(self.tasks_root / "notes.json")
        self.assert_unproven("a task record has no valid file name")
        folder = self.tasks_root / "quarantine"
        folder.mkdir(exist_ok=True)
        (self.tasks_root / "notes.json").rename(folder / "notes.corrupt")
        self.assert_unproven("a quarantined task record has no valid name")

    def test_one_plan_in_two_places(self):
        folder = self.root / OPERATIONAL_NAMESPACE
        folder.mkdir()
        path = self.plan_file(self.bad.plan_id)
        (folder / path.name).write_bytes(path.read_bytes())
        self.assert_unproven("a plan is stored in two places")

    def test_two_tasks_for_one_plan(self):
        other = f"{self.bad.plan_id}.{uuid.uuid4().hex}"
        self.damage_plan()
        path = self.tasks_root / f"{other}.json"
        path.write_text("{", encoding="utf-8")
        self.assert_unproven("a damaged change has two tasks")
        path.rename(self.quarantined(path))
        self.assert_unproven("a damaged change has two tasks")

    def test_two_manifests_for_one_plan(self):
        self.damage_plan()
        value = {**self.bad.to_dict(), "task_id": uuid.uuid4().hex}
        path = self.steps_root / f"{value['task_id']}.manifest.json"
        self.manifest(self.bad, path=path, public_task=value)
        self.assert_unproven("a damaged change has two tasks")

    def test_a_task_of_the_older_reconciler(self):
        self.manifest_file(self.bad).unlink()
        for damage in (self.damage_task, self.damage_plan):
            damage()
            self.assert_unproven("a damaged change has a task and no manifest")

    def test_the_other_record_is_gone(self):
        self.damage_plan()
        self.task_file(self.bad).unlink()
        self.assert_unproven("a damaged change has lost its task")

    def test_the_plan_of_a_damaged_task_is_gone(self):
        self.damage_task()
        self.plan_file(self.bad.plan_id).unlink()
        self.assert_unproven("a damaged change has lost its plan")

    def test_task_and_manifest_name_two_tasks(self):
        self.damage_task()
        path = self.task_file(self.bad)
        path.rename(self.tasks_root / f"{self.bad.plan_id}.{uuid.uuid4().hex}.json")
        self.assert_unproven("task and manifest of a damaged change differ")

    def test_a_manifest_names_two_plans(self):
        self.damage_plan()
        self.manifest(self.bad, plan_id=self.good.plan_id)
        self.assert_unproven("an execution manifest names two plans")

    def test_any_manifest_that_does_not_read(self):
        path = self.manifest_file(self.good)
        good = path.read_text(encoding="utf-8")
        value = json.loads(good)
        self.damage_plan()
        for name, content in {
            "corrupt": "{",
            "a list": "[]",
            "changed": json.dumps({**value, "sequence_hash": "1" * 64}),
            "no hash": json.dumps(
                {key: item for key, item in value.items() if key != "manifest_hash"}
            ),
        }.items():
            with self.subTest(name):
                path.write_text(content, encoding="utf-8")
                self.assert_unproven("an execution manifest cannot be read")
        path.write_text(good, encoding="utf-8")
        path.rename(self.steps_root / f"{uuid.uuid4().hex}.manifest.json")
        self.assert_unproven("an execution manifest cannot be read")

    def test_the_initialization_journal(self):
        journal = self.steps_root / ".initialization.json"
        self.manifest(self.good, path=journal)
        self.damage_plan()
        self.assertEqual({self.bad.plan_id}, set(self.survey().changes))
        # The same as the manifest in place: that set-up is finished.
        self.manifest(self.bad, path=journal)
        self.assertEqual({self.bad.plan_id}, set(self.survey().changes))
        self.manifest(self.bad, path=journal, sequence_hash="1" * 64)
        self.assert_unproven("the initialization journal names a damaged change")
        self.manifest(self.bad, path=journal)
        self.manifest_file(self.bad).unlink()
        self.assert_unproven("the initialization journal names a damaged change")
        journal.write_text("{", encoding="utf-8")
        self.assert_unproven("the initialization journal cannot be read")

    def test_without_a_damaged_record_the_manifests_are_not_read(self):
        """Then the F3 runtime itself decides about them, as before."""

        self.manifest_file(self.good).write_text("{", encoding="utf-8")
        self.assertEqual({}, self.survey().changes)

    def test_a_folder_that_cannot_be_read(self):
        with mock.patch.object(
            set_aside, "_read_tasks", side_effect=PermissionError("synthetic")
        ):
            self.assert_unproven("a record folder cannot be read")


class LookUpFails:
    """``os.lstat``/``os.stat`` that fail for one path."""

    def __init__(self, path, number=errno.EIO):
        self.path, self.number, self.failed = os.fspath(path), number, 0
        self.real = {"stat": os.stat, "lstat": os.lstat}

    def patched(self):
        return mock.patch.multiple(
            os,
            **{
                name: lambda path, *args, _name=name, **kwargs: self.look(
                    _name, path, *args, **kwargs
                )
                for name in self.real
            },
        )

    def look(self, name, path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == self.path:
            self.failed += 1
            raise OSError(self.number, os.strerror(self.number), self.path)
        return self.real[name](path, *args, **kwargs)


class UnlistedFolderTests(SurveyCase):
    """A folder that cannot be listed is never "nothing damaged"."""

    def folders(self):
        operational = self.root / OPERATIONAL_NAMESPACE
        folders = [
            self.root,
            operational,
            self.root / "quarantine",
            operational / "quarantine",
            self.tasks_root,
            self.tasks_root / "quarantine",
        ]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
        return folders

    def assert_no_answer(self, folder):
        for how in (OPENING, MIDDLE):
            with self.subTest(folder=folder.relative_to(self.root), how=how):
                before = self.files()
                failed = FailedListing(folder, how)
                with mock.patch.object(os, "scandir", failed):
                    with self.assertRaisesRegex(
                        ExecutionTaskStorageError, "^a record folder cannot be read$"
                    ):
                        set_aside.survey_records(self.root)
                self.assertEqual(1, failed.failed)
                self.assertEqual(before, self.files())

    def test_no_damage_is_seen(self):
        for folder in self.folders():
            self.assert_no_answer(folder)
        self.assertEqual({}, self.survey().changes)

    def test_the_damaged_record_is_in_the_folder(self):
        """The one file that says something is wrong cannot be seen."""

        self.folders()
        plan, task = self.plan_file(self.bad.plan_id), self.task_file(self.bad)
        for path in (plan, task, self.quarantined(task)):
            with self.subTest(path=path.relative_to(self.root)):
                content = path.read_bytes() if path.exists() else None
                path.write_text("{", encoding="utf-8")
                self.assertEqual({self.bad.plan_id}, set(self.survey().changes))
                self.assert_no_answer(path.parent)
                if content is None:
                    path.unlink()
                else:
                    path.write_bytes(content)

    def test_the_manifests_of_a_damaged_change(self):
        self.task_file(self.bad).write_text("{", encoding="utf-8")
        self.only_change()
        self.assert_no_answer(self.steps_root)

    def test_a_folder_or_the_journal_cannot_be_looked_up(self):
        self.task_file(self.bad).write_text("{", encoding="utf-8")
        journal = self.steps_root / ".initialization.json"
        for path in (*self.folders(), self.steps_root, journal):
            with self.subTest(path=path.relative_to(self.root)):
                fails = LookUpFails(path)
                with fails.patched(), self.assertRaisesRegex(
                    ExecutionTaskStorageError, "^a record folder cannot be read$"
                ):
                    set_aside.survey_records(self.root)
                self.assertEqual(1, fails.failed)


class MissingRecordLookUpTests(SurveyCase):
    """The look for a change that has lost its plan or its task."""

    def setUp(self):
        super().setUp()
        self.children = ChildExecutionRepository(self.root)
        self.found = set_aside.survey_records(self.root)

    def missing(self):
        return set_aside.changes_with_a_missing_record(
            self.root, self.found, children=self.children, rows=()
        )

    def test_the_step_folder_cannot_be_listed(self):
        self.assertEqual((), self.missing())
        for how in (OPENING, MIDDLE):
            with self.subTest(how=how):
                failed = FailedListing(self.steps_root, how)
                with mock.patch.object(os, "scandir", failed):
                    with self.assertRaisesRegex(
                        ExecutionStorageError, "^F3 manifests cannot be listed$"
                    ):
                        self.missing()
                self.assertEqual(1, failed.failed)

    def test_a_record_cannot_be_looked_up(self):
        plan, task = self.plan_file(self.bad.plan_id), self.task_file(self.bad)
        # Without its task the change is looked up file by file.
        self.found.task_plans.pop(self.bad.task_id)
        for path in (plan, task):
            for number in (errno.EIO, errno.EACCES):
                with self.subTest(path=path.name, number=number):
                    fails = LookUpFails(path, number)
                    with fails.patched(), self.assertRaisesRegex(
                        ExecutionTaskStorageError, "^a record cannot be looked up$"
                    ):
                        self.missing()
                    self.assertEqual(1, fails.failed)


if __name__ == "__main__":
    import unittest

    unittest.main()
