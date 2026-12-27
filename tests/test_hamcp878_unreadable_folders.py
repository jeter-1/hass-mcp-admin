"""HAMCP-878: a folder that cannot be listed is not an empty folder.

``Path.glob`` answers "no files" for a folder whose listing fails. The clean-up
then took an unfinished step, a task, or a task set aside for not being there,
and removed the plan (R2-F01). Here the listing itself fails, at the call to the
operating system: when the folder is opened, or after the first names.
"""

from __future__ import annotations

import builtins
from contextlib import contextmanager, nullcontext
from datetime import timedelta
import errno
from functools import partial
import io
import json
import os
import stat
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp878_changed_or_unlisted_records as changed
from tests import test_hamcp878_records_a_lock_needs as needed
from tests.hamcp878_fixtures import GONE, MIDDLE, OPENING, CutOff, FailedListing

from ha_mcp_engineering.f3_runtime.repository import (
    ChildExecutionRepository,
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError


class FailedRead:
    """Every open, stat and listing below ``root`` is counted; one fails.

    ``number`` says which. With ``again`` the same read of the same path fails
    each time after that too.
    """

    def __init__(self, root, number, how, again):
        self.root, self.number, self.how = os.fspath(root) + os.sep, number, how
        self.again, self.reads, self.failed, self.target = again, 0, 0, None
        self.real = {"scandir": os.scandir, "stat": os.stat, "open": io.open}

    def call(self, kind, path, *args, **kwargs):
        real = self.real[kind]
        if not isinstance(path, (str, os.PathLike)) or not os.fspath(
            path
        ).startswith(self.root):
            return real(path, *args, **kwargs)
        read = (kind, os.fspath(path))
        self.reads += 1
        if self.reads == self.number:
            self.target = read
        elif not (self.again and read == self.target):
            return real(path, *args, **kwargs)
        if self.how == MIDDLE and kind == "scandir" and self.is_folder(path):
            return CutOff(real(path), self.error)
        raise self.error()

    def is_folder(self, path):
        """A folder that is not there cannot fail in the middle."""

        try:
            return stat.S_ISDIR(self.real["stat"](path).st_mode)
        except FileNotFoundError:
            return False

    def error(self):
        self.failed += 1
        return OSError(errno.EIO, os.strerror(errno.EIO), self.target[1])

    @contextmanager
    def active(self):
        with patch("os.scandir", partial(self.call, "scandir")), patch(
            "os.stat", partial(self.call, "stat")
        ), patch("io.open", partial(self.call, "open")), patch.object(
            builtins, "open", partial(self.call, "open")
        ):
            yield


class _Listing:
    """What both fixtures share; ``self.service`` and ``self.runtime`` are theirs."""

    @contextmanager
    def failing(self, folder, how, good=0, bad=None):
        listing = FailedListing(folder, how, good, bad)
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

    def nothing_removed(self, folder=None, how=None, good=0, bad=None):
        """Without ``folder`` every listing works."""

        before = self.records()
        with self.assertLogs(level="WARNING") as logged:
            with self.failing(folder, how, good, bad) if folder else nullcontext():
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

    async def test_a_named_step_whose_file_is_missing(self):
        """Its list of steps is there, and one failed listing would hide that."""

        children = self.runtime.children
        files = {
            path: path.read_bytes() for path in (
                children._path(item["child_id"])
                for item in children.all_declarations()
                if item["plan_id"] == self.plan)}
        self.assertLess(0, len(files))
        self.assertEqual((), self.runtime.locks.records())
        for path in files:
            path.unlink()
        for how in (OPENING, MIDDLE, GONE):
            self.put_back()
            with self.subTest(how):
                self.nothing_removed(children.root, how, bad=1)
        self.put_back()
        with self.subTest("every folder can be listed"):
            self.nothing_removed()
        for path, content in files.items():
            path.write_bytes(content)

    async def test_a_list_of_steps_that_is_gone_when_it_is_read(self):
        """Listed, and nobody can say which steps it named."""

        children = self.runtime.children
        with self.subTest("a list that names no known change"):
            path = children.root / "gone.manifest.json"
            path.symlink_to(path.with_name("missing"))
            self.nothing_removed()
            path.unlink()
        with self.subTest("its own list, and its step files are missing too"):
            self.put_back()
            path = children.root / f"{self.task_path.stem.split('.')[1]}.manifest.json"
            declared = children.all_declarations()
            files = {path: path.read_bytes()} | {
                step: step.read_bytes() for step in (
                    children._path(item["child_id"]) for item in declared
                    if item["plan_id"] == self.plan)}
            self.assertLess(1, len(files))
            for file in files:
                file.unlink()
            path.symlink_to(path.with_name("missing"))
            self.nothing_removed()
            path.unlink()
            for file, content in files.items():
                file.write_bytes(content)

    async def test_a_step_file_that_is_gone_when_it_is_read(self):
        """Listed, in no list of steps, and nobody can say whose it was."""

        path = self.runtime.children.root / f"{'0' * 64}.child.json"
        path.symlink_to(path.with_name("missing"))
        self.nothing_removed()
        path.unlink()

    async def test_a_step_file_under_another_name(self):
        """Its content names a finished step, which has a file of its own."""

        children = self.runtime.children
        step = next(
            item["child_id"] for item in children.all_declarations()
            if item["plan_id"] == self.plan)
        path = children.root / f"{'0' * 64}.child.json"
        path.write_bytes(children._path(step).read_bytes())
        self.nothing_removed()
        path.unlink()

    async def test_more_lists_of_steps_than_the_store_may_have(self):
        with patch(
            "ha_mcp_engineering.f3_runtime.repository.MAX_F3_PUBLIC_TASKS", 1
        ):
            self.nothing_removed()

    async def test_the_task_files_could_not_be_listed(self):
        """The check itself never takes that for "the same files"."""

        for there in (True, False):
            self.put_back()
            if not there:
                changed.drop_task(self.service, self.plan)
            with self.subTest(task_there=there):
                self.assertEqual(
                    {self.plan}, self.runtime.plans_still_needed({self.plan: None}))
                self.assertEqual(
                    frozenset(), needed.still_needed(self.service, self.plan))

    async def test_a_hold_or_a_decided_release_alone(self):
        """The step's own record says it; every other answer is "nothing owed"."""

        read = self.runtime.children.record_and_runtime
        for name, changes in (
            ("neither", {}),
            ("a hold", {"selective_hold_tokens": [{"key": "k"}]}),
            ("a decided release", {"hold_release_authority": {"tokens": []}}),
        ):
            def stored(child_id):
                record, state = read(child_id)
                return record, {**state, **changes}

            with self.subTest(name), patch.object(
                self.runtime.children, "record_and_runtime", stored
            ), patch.object(
                self.runtime, "_terminal_duties",
                return_value=SimpleNamespace(open=False, lock_step=None),
            ), patch.object(
                self.runtime, "_finished_child_duties", return_value=set()
            ):
                self.assertEqual(
                    {self.plan} if changes else frozenset(),
                    needed.still_needed(self.service, self.plan))

    async def test_a_file_with_another_content_than_the_index_knows(self):
        """Not proven to be old and ended, so it is no candidate, and stays."""

        def recent(stored):
            # A task has the time of its end in its last event, too.
            stored.update(json.loads(json.dumps(stored).replace(
                stored["updated_at"], self.clock[0].isoformat())))

        repository, tasks = self.service.repository, self.service.task_repository
        aside = (
            repository.quarantine, repository.operational_quarantine,
            tasks.quarantine)
        for store, path in (
            (repository, self.plan_path), (tasks, self.task_path)
        ):
            for readable in (True, False):
                self.put_back()
                self.assertIn(self.plan, store.aged(self.clock[0]))
                if readable:
                    changed.rewrite(path, recent)
                    self.assertIsNotNone(
                        store._load(path, quarantine_corrupt=False))
                else:
                    path.write_text("{", encoding="utf-8")
                content = path.read_bytes()
                with self.subTest(type(store).__name__, readable=readable):
                    self.assertNotIn(self.plan, store.aged(self.clock[0]))
                    # Only looked at: not moved, not changed.
                    self.assertEqual(content, path.read_bytes())
                    self.assertEqual(
                        [], [copy for folder in aside for copy in folder.glob("*")])
                    self.service.run_retention_cleanup()
                    if store is repository:
                        self.assert_stored(True, True)
                    if store is repository or readable:
                        self.assertEqual(content, path.read_bytes())
                    else:
                        # The check then reads the task, and keeps its plan.
                        self.assertTrue(self.plan_path.exists())

    async def test_a_plan_whose_time_nobody_can_read(self):
        """The stores accept such a plan; it is never "old enough"."""

        repository = self.service.repository
        changed.rewrite(
            self.plan_path, lambda stored: stored.update(updated_at="no time"))
        repository.rebuild_navigation_index()
        self.assertEqual("no time", repository._entries[self.plan].updated_at)
        self.assertNotIn(self.plan, repository.aged(self.clock[0]))
        self.service.run_retention_cleanup()
        self.assert_stored(True, True)

    async def test_two_task_files_for_one_plan(self):
        tasks = self.service.task_repository
        other = self.task_path.with_name(f"{self.plan}.{'0' * 32}.json")
        other.write_bytes(self.stored[1])
        self.assertNotIn(self.plan, tasks.aged(self.clock[0]))
        self.service.run_retention_cleanup()
        self.assert_stored(True, True)
        self.assertTrue(other.exists())
        other.unlink()


class _EachRead:
    """The clean-up again and again; each time another one of its reads fails."""

    def stored(self):
        return {
            path: path.read_bytes() for path in self.root.rglob("*")
            if path.is_file() and path.suffix in {".json", ".corrupt"}}

    def back(self, before):
        now = self.stored()
        for path in now.keys() - before.keys():
            path.unlink()
        for path, content in before.items():
            if now.get(path) != content:
                path.write_bytes(content)
        for store in (self.service.repository, self.service.task_repository):
            store.rebuild_navigation_index()

    def assert_each_read_is_safe(self, *kept, stale=False):
        """A failed read never removes what the clean-up otherwise keeps."""

        tasks, before = self.service.task_repository, self.stored()
        self.back(before)
        self.service.run_retention_cleanup()
        left = self.stored().keys()
        self.assertLessEqual(set(kept), left)
        self.assertLess(len(left), len(before), "nothing was there to remove")
        met = set()
        for how, again in ((OPENING, False), (OPENING, True), (MIDDLE, True)):
            number = 0
            while True:
                number += 1
                self.back(before)
                if stale:
                    # The index then lists the folder again in the check.
                    os.utime(tasks.root, (1, 1))
                read = FailedRead(self.root, number, how, again)
                with read.active():
                    try:
                        self.service.run_retention_cleanup()
                    except Exception:  # noqa: BLE001 - the start goes on, too
                        pass
                if read.target is None:
                    break
                self.assertLess(0, read.failed, (how, again, read.target))
                met.add(read.target[0])
                self.assertEqual(
                    set(), left - self.stored().keys(), (how, again, read.target))
        self.assertEqual({"scandir", "stat", "open"}, met)
        self.back(before)


class EachReadOfAnUnfinishedChangeTests(_EachRead, restored._LaterSteps):
    async def old_change(self):
        """An old change without its task record, and one that may go."""

        gone = await self.create_hvac_plan()
        change = await self.cut_off()
        plan, stored = self.plan(change), self.plan(gone)
        stored.status = plan.status
        stored.updated_at = plan.updated_at
        self.service.repository.save(stored)
        return change

    async def test_an_unfinished_step(self):
        change = await self.old_change()
        children = self.runtime.children
        task_id = self.task(change).task_id
        changed.drop_task(self.service, change["plan_id"])
        self.clock[0] += timedelta(days=200)
        plan = next(self.root.rglob(f"{change['plan_id']}.json"))
        self.assert_each_read_is_safe(plan)
        with patch.object(self.runtime.locks, "records", return_value=()):
            self.assert_each_read_is_safe(plan)
            manifest = children.root / f"{task_id}.manifest.json"
            manifest.rename(manifest.with_name(manifest.name + ".away"))
            self.assert_each_read_is_safe(plan)


    async def test_a_step_without_a_record(self):
        change = await self.old_change()
        self.clock[0] += timedelta(hours=30)
        await self.recover()
        children = self.runtime.children
        step = next(
            item["child_id"] for item in children.all_declarations()
            if children.get(item["child_id"]) is None)
        changed.drop_task(self.service, change["plan_id"])
        self.clock[0] += timedelta(days=200)
        plan = next(self.root.rglob(f"{change['plan_id']}.json"))
        row = SimpleNamespace(
            task_id=step, plan_id="f" * len(change["plan_id"]), key="k",
            generation=1, conflict_hold=False)
        with patch.object(self.runtime.locks, "records", return_value=(row,)):
            self.assert_each_read_is_safe(plan)


class EachReadOfAnEndedUndoTests(_EachRead, needed._Undo):
    def files(self, plan_id):
        return [
            path for path in self.stored()
            if path.name.startswith(plan_id) and path.suffix == ".json"]

    async def test_a_hold(self):
        self.open(200)
        self.start(clean=False)
        self.assertNotEqual((), self.runtime.locks.records())
        self.assert_each_read_is_safe(*self.files(self.plan_id))
        with patch.object(self.runtime.locks, "records", return_value=()):
            self.assert_each_read_is_safe(*self.files(self.plan_id), stale=True)

    async def test_an_owed_entry(self):
        plan_id = await changed.ReleaseOwedWithoutATaskTests.owed(self)
        self.assert_each_read_is_safe(*self.files(plan_id))

    async def test_the_file_of_an_owed_entry(self):
        await self.ended()
        children = self.runtime.children
        name = children.terminal_obligation_name(next(
            item["child_id"] for item in children.all_declarations()
            if item["plan_id"] == self.plan_id))
        folder = children.terminal_obligation_directory
        folder.mkdir(exist_ok=True)
        # Its name alone says whose entry is owed.
        (folder / name).write_bytes(b"{}")
        self.assert_each_read_is_safe(*self.files(self.plan_id))

    async def test_a_plan_or_a_task_set_aside(self):
        await self.ended()
        plan_id, tasks = self.plan_id, self.service.task_repository
        plan, task = sorted(self.files(plan_id), key=lambda path: path.name.count("."))
        copy = tasks.quarantine / f"{task.stem}.1.corrupt"
        task.rename(copy)
        self.assert_each_read_is_safe(plan, stale=True)
        copy.rename(task)
        plan.rename(self.service.repository.quarantine / f"{plan_id}.1.corrupt")
        self.assert_each_read_is_safe(task, stale=True)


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

    def test_a_list_that_is_gone_is_an_error_only_for_the_clean_up(self):
        path = self.children.root / "gone.manifest.json"
        path.symlink_to(path.with_name("missing"))
        with self.assertRaises(ExecutionRecordCorrupt):
            self.children.all_declarations(strict=True)
        self.assertEqual((), self.children.all_declarations())


if __name__ == "__main__":
    unittest.main()
