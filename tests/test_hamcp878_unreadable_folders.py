"""HAMCP-878: a folder that cannot be listed is not an empty folder.

``Path.glob`` answers "no files" for a folder whose listing fails. The clean-up
then took an unfinished step, a task, or a task set aside for not being there,
and removed the plan (R2-F01). Here the listing itself fails, at the call to the
operating system: when the folder is opened, or after the first names.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import timedelta
import errno
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp878_changed_or_unlisted_records as changed
from tests import test_hamcp878_records_a_lock_needs as needed

from ha_mcp_engineering.f3_runtime.repository import (
    ChildExecutionRepository,
    ExecutionStorageError,
)
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError

OPENING, MIDDLE, GONE = "at opening", "in the middle", "folder gone"


class CutOff:
    """One name of a real listing, and then the error; closed like a real one."""

    def __init__(self, listing, error):
        self.listing, self.error, self.given = listing, error, 0

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self.listing, None) if not self.given else None
        self.given += 1
        if entry is None:
            raise self.error()
        return entry

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.listing.close()


class FailedListing:
    """``os.scandir`` that fails for one folder, after ``good`` good listings."""

    def __init__(self, folder, how, good=0):
        self.folder, self.how, self.good = os.fspath(folder), how, good
        self.scandir = os.scandir
        self.listings = self.failed = 0

    def __call__(self, path="."):
        if os.fspath(path) != self.folder:
            return self.scandir(path)
        self.listings += 1
        if self.listings <= self.good:
            return self.scandir(path)
        if self.how == MIDDLE:
            return CutOff(self.scandir(path), self.error)
        raise self.error()

    def error(self):
        self.failed += 1
        number = errno.ENOENT if self.how == GONE else errno.EIO
        return OSError(number, os.strerror(number), self.folder)


class _Listing:
    """What both fixtures share; ``self.service`` and ``self.runtime`` are theirs."""

    @contextmanager
    def failing(self, folder, how, good=0):
        listing = FailedListing(folder, how, good)
        with patch("os.scandir", listing):
            yield
        self.assertLess(0, listing.failed, "the failure was never met")

    @contextmanager
    def around(self, store, method, folder, how):
        """The listing fails only while ``method`` runs."""

        real, met = getattr(store, method), []

        def then(*args, **kwargs):
            listing = FailedListing(folder, how)
            try:
                with patch("os.scandir", listing):
                    return real(*args, **kwargs)
            finally:
                met.append(listing.failed)

        with patch.object(store, method, then):
            yield
        self.assertLess(0, sum(met), "the failure was never met")

    def nothing_removed(self, folder, how, good=0):
        before = self.records()
        with self.assertLogs(level="WARNING") as logged:
            with self.failing(folder, how, good):
                removed = self.service.run_retention_cleanup()
            self.assertEqual((0, before), (removed, self.records()))
        self.assertIn("governance_retention_skipped", [
            getattr(line, "event", None) for line in logged.records])


class UnfinishedStepTests(_Listing, restored._LaterSteps):
    """The step was sent, its result is unproven, its task record is missing."""

    async def stays(self, how, *, good=0, listed=True):
        change = await self.cut_off()
        plan_id = change["plan_id"]
        task_id = self.task(change).task_id
        children = self.runtime.children
        child_id = children.declarations_for_task(task_id)[0]["child_id"]
        self.assertFalse(children.get(child_id).terminal)
        changed.drop_task(self.service, plan_id)
        if not listed:
            manifest = children.root / f"{task_id}.manifest.json"
            manifest.rename(manifest.with_name(manifest.name + ".away"))
        self.clock[0] += timedelta(days=200)
        self.assertIn(plan_id, self.service.repository.aged(self.clock[0]))
        # Its rows would keep the plan too: here only the step can.
        with patch.object(self.runtime.locks, "records", return_value=()):
            with self.failing(children.root, how, good):
                self.assertEqual(0, self.service.run_retention_cleanup())
            self.assertEqual((True, False), needed.kept(self.service, plan_id))
            self.service.run_retention_cleanup()
        self.assertEqual((True, False), needed.kept(self.service, plan_id))

    async def test_the_step_folder_fails_at_opening(self):
        await self.stays(OPENING)

    async def test_the_step_folder_fails_in_the_middle(self):
        await self.stays(MIDDLE)

    async def test_a_step_in_no_list_when_only_the_step_files_fail_at_opening(self):
        await self.stays(OPENING, good=1, listed=False)

    async def test_a_step_in_no_list_when_only_the_step_files_fail_in_the_middle(self):
        await self.stays(MIDDLE, good=1, listed=False)


class StepWithoutARecordTests(_Listing, restored._LaterSteps):
    """A lock row names a step that has no record; the task record is missing."""

    async def test_the_plan_of_the_named_step_stays(self):
        change = await self.cut_off()
        plan_id = change["plan_id"]
        self.clock[0] += timedelta(hours=30)
        await self.recover()
        children = self.runtime.children
        step = next(
            item["child_id"] for item in children.all_declarations()
            if children.get(item["child_id"]) is None)
        self.assertEqual((), self.runtime.locks.records())
        changed.drop_task(self.service, plan_id)
        self.clock[0] += timedelta(days=200)
        self.assertIn(plan_id, self.service.repository.aged(self.clock[0]))
        # The row says another plan than the step does: only the step can keep it.
        row = SimpleNamespace(
            task_id=step, plan_id="f" * len(plan_id), key="k", generation=1,
            conflict_hold=False)
        tasks = self.service.task_repository
        unreadable = patch.object(
            tasks, "plan_task_for_inspection",
            side_effect=ExecutionTaskStorageError("cannot be read"))
        with patch.object(self.runtime.locks, "records", return_value=(row,)):
            for name, reading in (("read", nullcontext()), ("unread", unreadable)):
                with self.subTest(name), reading:
                    self.service.run_retention_cleanup()
                    self.assertEqual(
                        (True, False), needed.kept(self.service, plan_id))
        self.service.run_retention_cleanup()
        self.assertEqual((False, False), needed.kept(self.service, plan_id))


class NothingIsProvenTests(_Listing, changed._Ended):
    """One old ended change that nothing needs; a failed listing still proves nothing."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.stored = self.plan_path.read_bytes(), self.task_path.read_bytes()

    def put_back(self):
        self.plan_path.write_bytes(self.stored[0])
        self.task_path.write_bytes(self.stored[1])
        for copy in self.service.task_repository.quarantine.glob("*"):
            copy.unlink()
        self.service.repository.rebuild_navigation_index()
        self.service.task_repository.rebuild_navigation_index()

    def assert_stored(self, plan, task):
        self.assertEqual(
            (plan, task), (self.plan_path.exists(), self.task_path.exists()))

    async def asyncTearDown(self):
        """Afterwards, with every folder readable, what nothing needs goes."""

        self.put_back()
        self.assertLess(0, self.service.run_retention_cleanup())
        self.assert_stored(False, False)
        await super().asyncTearDown()

    async def test_each_listing_that_says_what_is_still_needed(self):
        children = self.runtime.children.root
        aside = self.service.task_repository.quarantine
        for name, folder, how, good in (
            ("manifests", children, OPENING, 0),
            ("manifests", children, MIDDLE, 0),
            ("manifests", children, GONE, 0),
            ("step files", children, OPENING, 1),
            ("step files", children, MIDDLE, 1),
            ("step files", children, GONE, 1),
            ("tasks set aside", aside, OPENING, 0),
            ("tasks set aside", aside, MIDDLE, 0),
        ):
            self.put_back()
            with self.subTest(name, how=how):
                self.nothing_removed(folder, how, good)

    async def test_both_looks_at_the_task_folder(self):
        """Two failed looks are not "the same files as before"."""

        tasks = self.service.task_repository
        for how in (OPENING, MIDDLE, GONE):
            for there in (True, False):
                self.put_back()
                if not there:
                    changed.drop_task(self.service, self.plan)
                with self.subTest(how, task_there=there):
                    with self.around(tasks, "files_of_plan", tasks.root, how):
                        self.service.run_retention_cleanup()
                    self.assert_stored(True, there)
                with self.subTest(how, task_there=there, said="nothing is needed"):
                    with self.around(
                        tasks, "files_of_plan", tasks.root, how
                    ), patch.object(
                        self.runtime, "plans_still_needed", return_value=frozenset()
                    ):
                        self.service.run_retention_cleanup()
                    self.assert_stored(True, there)

    async def test_the_last_look_at_the_task_folder(self):
        """The task's file came after the first look, and the last one fails."""

        tasks, look = self.service.task_repository, self.runtime.plans_still_needed
        for how in (OPENING, MIDDLE, GONE):
            self.put_back()
            changed.drop_task(self.service, self.plan)
            listing = FailedListing(tasks.root, how)
            broken = patch("os.scandir", listing)

            def then_fail(asked):
                answer = look(asked)
                self.assertEqual(frozenset(), answer)
                self.task_path.write_bytes(self.stored[1])
                broken.start()
                return answer

            with self.subTest(how):
                try:
                    with patch.object(self.runtime, "plans_still_needed", then_fail):
                        self.service.run_retention_cleanup()
                finally:
                    broken.stop()
                self.assertLess(0, listing.failed)
                self.assert_stored(True, True)

    async def test_a_task_that_the_check_did_not_see(self):
        """Its file is there, and the check was told "no task" for the plan."""

        tasks = self.service.task_repository
        for how in (OPENING, MIDDLE, GONE):
            self.put_back()
            # Another folder time than the index saw makes it list again.
            os.utime(tasks.root, (1, 1))
            with self.subTest(how):
                with self.around(tasks, "get_for_plan", tasks.root, how):
                    self.service.run_retention_cleanup()
                self.assert_stored(True, True)

    async def test_a_task_that_only_the_check_saw(self):
        """The other way round: both looks found no file, the check read a task."""

        tasks = self.service.task_repository
        changed.drop_task(self.service, self.plan)
        with patch.object(tasks, "get_for_plan", return_value=self.task) as asked:
            self.service.run_retention_cleanup()
        self.assert_stored(True, False)
        asked.assert_any_call(self.plan)

    async def test_a_task_set_aside(self):
        """Its file is in the quarantine folder, which cannot be listed."""

        tasks = self.service.task_repository

        def set_aside():
            self.put_back()
            tasks._quarantine(self.task_path)
            tasks._remove_entry(self.task.task_id)
            self.assertEqual(1, len(os.listdir(tasks.quarantine)))

        for how in (OPENING, MIDDLE):
            set_aside()
            with self.subTest(how):
                self.nothing_removed(tasks.quarantine, how)
        set_aside()
        self.service.run_retention_cleanup()
        self.assert_stored(True, False)
        # Listed once for all plans; a later listing for this one may fail,
        # and is then answered like this.
        with patch.object(tasks, "get_for_plan", return_value=None):
            self.service.run_retention_cleanup()
        self.assert_stored(True, False)


class EmptyFolderTests(changed._Ended):
    async def test_a_task_folder_that_is_really_empty(self):
        """No task file at all: the plan's own record is the last one, and goes."""

        tasks = self.service.task_repository
        for path in tasks.root.glob("*.json"):
            path.unlink()
        tasks.rebuild_navigation_index()
        with os.scandir(tasks.root) as entries:
            self.assertEqual(
                [], [entry.name for entry in entries if entry.name.endswith(".json")])
        self.assertEqual((), tasks.files_of_plan(self.plan))
        self.service.run_retention_cleanup()
        self.assertFalse(self.plan_path.exists())


class StrictListingTests(unittest.TestCase):
    """The listing for the clean-up; the other callers keep the one they had."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.children = ChildExecutionRepository(Path(folder.name) / "children")

    def test_an_empty_folder_has_no_steps(self):
        self.assertEqual((), self.children.all_declarations(strict=True))
        self.assertEqual((), self.children.undeclared_children(()))

    def test_a_failed_listing_is_an_error_only_for_the_clean_up(self):
        for how in (OPENING, MIDDLE, GONE):
            with self.subTest(how), patch(
                "os.scandir", FailedListing(self.children.root, how)
            ):
                with self.assertRaises(ExecutionStorageError):
                    self.children.all_declarations(strict=True)
                with self.assertRaises(ExecutionStorageError):
                    self.children.undeclared_children(())
                self.assertEqual((), self.children.all_declarations())


if __name__ == "__main__":
    unittest.main()
