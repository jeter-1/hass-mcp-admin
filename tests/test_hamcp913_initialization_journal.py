"""HAMCP-913: a change whose first files were only partly written.

A governed change first writes one journal file, then its task, its step
files and its manifest, and removes the journal. There is one journal for the
whole store. A disk error in between left it behind, and the next change
replaced it, so the first change stayed without a manifest for good. Now the
next change, or the next start, finishes what the journal names first. A task
that is stored already is never written again, and a journal that does not fit
the stored files is refused without changing any file.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_dev14_configuration_plans as plans
from tests import test_f3_runtime_integration as f3
from tests.hamcp878_fixtures import MIDDLE, OPENING, FailedListing

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3_runtime import repository as repository_module
from ha_mcp_engineering.f3_runtime.runtime import publish_set_aside_locks
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.task_storage import (
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

Children = repository_module.ChildExecutionRepository
StorageError = repository_module.ExecutionStorageError
STEPS = 3
OTHER = "other_thing"
DONE = "succeeded_verified"
REFUSED = "execution_task_storage_error"
CANCELLED = "cancelled_pre_dispatch"


def other_step(step, **changes):
    """A valid declaration that differs in ``changes``."""

    changed = {**step, **changes}
    changed.pop("declaration_hash")
    return {**changed, "declaration_hash": repository_module.canonical_hash(changed)}


class _Journal(plans.ConfigurationPlanTestCase):
    """Change A has three steps, change B one. ``broken`` names what breaks."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.clock = [datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)]
        self.service.now = lambda: self.clock[0]
        self.start()
        await self.runtime.recover_once("startup")
        self.a = await self.create_hvac_plan()
        await self.approve(self.a)
        self.b = await self.create_other_plan()
        await self.approve(self.b)
        self.broken = Counter()
        self.patches = []
        self.break_writes()

    async def asyncTearDown(self):
        while self.patches:
            self.patches.pop().stop()
        await super().asyncTearDown()

    def start(self):
        """A new process on the same files."""

        self.runtime = f3.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=f3._ExactFakeConfigurationGateway(self.gateway),
            backup_gateway=None,
            lifecycle_gateway=None,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime

    async def create_other_plan(self):
        operation = copy.deepcopy(plans.hvac_operations()[1])
        operation.update(
            operation_id="other", depends_on=[], action="create", target_id=OTHER
        )
        operation["proposed_config"]["alias"] = "Other"
        return await self.service.create_configuration_plan(
            title="Other", description="Another change", operations=[operation]
        )

    def break_writes(self):
        write, unlink = Children._atomic_write, Path.unlink
        save = ExecutionTaskRepository.save

        def broken(name):
            for key in (name, (name, threading.current_thread().name)):
                if self.broken[key] > 0:
                    self.broken[key] -= 1
                    return True
            return False

        def atomic_write(children, path, value):
            for name in ("child", "manifest"):
                if path.name.endswith(f".{name}.json") and broken(name):
                    raise StorageError("synthetic disk error")
            return write(children, path, value)

        def remove(path, *args, **kwargs):
            if path.name == ".initialization.json" and broken("delete"):
                raise OSError("synthetic disk error")
            return unlink(path, *args, **kwargs)

        def save_task(tasks, task):
            if broken("task"):
                raise ExecutionTaskStorageError("synthetic disk error")
            return save(tasks, task)

        for target, name, new in (
            (Children, "_atomic_write", atomic_write),
            (Path, "unlink", remove),
            (ExecutionTaskRepository, "save", save_task),
        ):
            patched = patch.object(target, name, new)
            patched.start()
            self.patches.append(patched)

    @property
    def folder(self):
        return self.root / "plans" / repository_module.CHILD_EXECUTION_NAMESPACE

    @property
    def journal(self):
        return self.folder / ".initialization.json"

    def files(self):
        """Every task and step file with its content."""

        root = self.root / "plans"
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*")
            if path.suffix in (".json", ".corrupt")
            and ("task" in str(path) or path.parent == self.folder)
            and "index" not in path.name
        }

    async def apply(self, created):
        """The state of the task, or the code of the refusal."""

        try:
            applied = await self.service.apply(
                created["plan_id"], created["plan_hash"]
            )
            return applied["task_state"]
        except GovernanceError as error:
            return error.code.value

    async def cancel(self, created):
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        await self.service.cancel_execution_task(task.task_id)

    async def passes(self, number=3):
        for _ in range(number):
            self.clock[0] += timedelta(minutes=10)
            await self.runtime.recover_once("periodic")
            await self.service.reconcile_execution_tasks(trigger="periodic")

    async def restart(self):
        self.start()
        await self.runtime.recover_once("startup")
        await self.passes()

    async def while_b_prepares(self, action):
        """B is past its checks and about to store its task when A runs."""

        prepare = type(self.runtime)._prepare
        reached, release = asyncio.Event(), asyncio.Event()

        async def held(runtime, plan, *args, **kwargs):
            result = await prepare(runtime, plan, *args, **kwargs)
            if plan.plan_id == self.b["plan_id"] and not reached.is_set():
                reached.set()
                await release.wait()
            return result

        with patch.object(type(self.runtime), "_prepare", held):
            applying = asyncio.create_task(self.apply(self.b))
            await asyncio.wait_for(reached.wait(), 30)
            try:
                await action()
            finally:
                release.set()
            return await asyncio.wait_for(applying, 60)

    def sent(self):
        targets = [call[3] for call in self.gateway.calls if call[0] == "write"]
        other = sum(OTHER in target for target in targets)
        return len(targets) - other, other

    def state(self, created):
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        return None if task is None else task.state.value

    def has_manifest(self, created):
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        return self.runtime.children.manifest_for_task(task.task_id) is not None

    def assert_ends(self, a=DONE, b=DONE, sent=(STEPS, 1), journal=False):
        self.assertEqual((a, b), (self.state(self.a), self.state(self.b)))
        self.assertEqual(sent, self.sent())
        self.assertEqual(journal, self.journal.exists())
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        for created, state in ((self.a, a), (self.b, b)):
            if state is not None:
                self.assertTrue(self.has_manifest(created))

    async def cut_off(self, name):
        """Change A is applied and its ``name`` write fails."""

        self.broken[name] = 1
        await self.apply(self.a)
        self.assertEqual(0, self.broken[name])
        self.assertEqual((0, 0), self.sent())
        self.assertTrue(self.journal.exists())
        self.assertIsNone(self.task_manifest())

    def task_manifest(self):
        task_id = json.loads(self.journal.read_text())["public_task"]["task_id"]
        return self.runtime.children.manifest_for_task(task_id)

    async def fresh(self):
        await self.asyncTearDown()
        await self.asyncSetUp()


class CutOffChangeTests(_Journal):
    async def test_a_change_that_was_already_preparing_finishes_it(self):
        """Nothing is sent before the next start: the store had a fault."""

        for name in ("task", "child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                result = await self.while_b_prepares(lambda: self.cut_off(name))
                self.assertEqual(REFUSED, result)
                self.assertTrue(self.has_manifest(self.a))
                self.assertTrue(self.has_manifest(self.b))
                await self.passes()
                self.assertEqual((0, 0), self.sent())
                await self.restart()
                await self.apply(self.a)
                await self.apply(self.b)
                self.assert_ends()

    async def test_the_next_start_finishes_it(self):
        for name in ("task", "child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                await self.cut_off(name)
                self.assertEqual(REFUSED, await self.apply(self.b))
                self.assertIsNone(self.state(self.b))
                await self.restart()
                self.assertTrue(self.has_manifest(self.a))
                self.assertFalse(self.journal.exists())
                await self.apply(self.a)
                await self.apply(self.b)
                self.assert_ends()

    async def test_a_second_task_id_for_the_same_plan_is_refused(self):
        """The first task is finished before anyone asks who owns the plan."""

        caught = {}

        def capture(children, **arguments):
            caught.update(arguments)
            raise StorageError("synthetic stop")

        with patch.object(Children, "initialize_task_sequence", capture):
            await self.apply(self.a)
        children = self.runtime.children
        first = caught["task"].task_id
        stored = [caught["task"].to_dict(), list(caught["declarations"])]
        renamed = json.loads(json.dumps(stored).replace(first, "c" * 32))
        self.broken["task"] = 1
        with self.assertRaises(ExecutionTaskStorageError):
            children.initialize_task_sequence(**caught)
        with self.assertRaisesRegex(StorageError, "already owned"):
            children.initialize_task_sequence(
                task=type(caught["task"]).from_dict(renamed[0]),
                task_repository=caught["task_repository"],
                declarations=renamed[1],
                sequence_hash=caught["sequence_hash"],
            )
        self.assertIsNotNone(children.manifest_for_task(first))
        self.assertIsNone(children.manifest_for_task("c" * 32))
        await self.restart()
        await self.apply(self.a)
        await self.apply(self.b)
        self.assert_ends()

    async def test_two_changes_at_the_same_moment(self):
        """A stores its files in another thread while B looks at the journal."""

        caught = {}

        def capture(children, **arguments):
            caught.update(arguments, children=children)
            raise StorageError("synthetic stop")

        async def prepare_a():
            with patch.object(Children, "initialize_task_sequence", capture):
                await self.apply(self.a)

        failures = []

        def store_a():
            children = caught.pop("children")
            self.broken["manifest", "change-a"] = 1
            try:
                children.initialize_task_sequence(**caught)
            except StorageError as error:
                failures.append(error)

        thread = threading.Thread(target=store_a, name="change-a", daemon=True)
        settle, overtaken = Children._settle_initialization, []

        def settle_and_let_a_in(children, tasks):
            result = settle(children, tasks)
            if thread.ident is None:
                thread.start()
                thread.join(1)
                overtaken.append(not thread.is_alive())
            return result

        with patch.object(Children, "_settle_initialization", settle_and_let_a_in):
            await self.while_b_prepares(prepare_a)
            await asyncio.to_thread(thread.join, 30)
        self.assertEqual([False], overtaken)
        self.assertEqual(1, len(failures))
        await self.restart()
        await self.apply(self.a)
        await self.apply(self.b)
        self.assert_ends()


class LeftJournalTests(_Journal):
    """Everything is stored; only the journal could not be removed."""

    async def left(self):
        self.broken["delete"] = 1
        await self.apply(self.a)
        self.assertEqual(0, self.broken["delete"])
        await self.passes()
        self.assertTrue(self.journal.exists())

    async def test_a_start_removes_it_and_writes_no_task(self):
        await self.left()
        self.assertEqual((DONE, (STEPS, 0)), (self.state(self.a), self.sent()))
        saved = []
        save = ExecutionTaskRepository.save

        def noted(tasks, task):
            saved.append(task.task_id)
            return save(tasks, task)

        with patch.object(ExecutionTaskRepository, "save", noted):
            self.start()
        self.assertEqual([], saved)
        self.assertFalse(self.journal.exists())
        await self.restart()
        await self.apply(self.b)
        self.assert_ends()

    async def test_the_next_change_replaces_it(self):
        await self.left()
        await self.apply(self.b)
        self.assert_ends()
        await self.restart()
        self.assert_ends()

    async def test_a_start_that_cannot_remove_it_goes_on(self):
        await self.left()
        self.broken["delete"] = 1
        await self.restart()
        self.assertEqual(0, self.broken["delete"])
        self.assert_ends(b=None, sent=(STEPS, 0), journal=True)
        await self.restart()
        self.assert_ends(b=None, sent=(STEPS, 0))


class EndedMeanwhileTests(_Journal):
    """The change ended before the journal was finished: it stays ended."""

    async def test_cancelled_then_a_start(self):
        for name in ("child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                await self.cut_off(name)
                await self.cancel(self.a)
                await self.restart()
                self.assert_ends(a=CANCELLED, b=None, sent=(0, 0))
                await self.apply(self.a)
                await self.apply(self.b)
                self.assert_ends(a=CANCELLED, sent=(0, 1))

    async def test_cancelled_while_another_change_prepares(self):
        async def cut_off_and_cancel(name):
            await self.cut_off(name)
            await self.cancel(self.a)

        for name in ("child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                await self.while_b_prepares(lambda: cut_off_and_cancel(name))
                self.assertEqual(CANCELLED, self.state(self.a))
                self.assertTrue(self.has_manifest(self.a))
                await self.restart()
                await self.apply(self.a)
                await self.apply(self.b)
                self.assert_ends(a=CANCELLED, sent=(0, 1))

    async def test_the_approval_ended(self):
        for name in ("task", "child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                await self.cut_off(name)
                self.clock[0] += timedelta(days=3)
                await self.restart()
                await self.apply(self.a)
                await self.passes()
                self.assertEqual((0, 0), self.sent())
                self.assertFalse(self.journal.exists())
                self.assertTrue(self.has_manifest(self.a))
                self.assertTrue(
                    self.runtime.readiness_state()["execution_ready"]
                )


class RefusedJournalTests(_Journal):
    async def test_finishing_fails_too(self):
        """B is refused and the journal of A stays as it was."""

        for name in ("child", "manifest"):
            with self.subTest(name=name):
                await self.fresh()
                kept = []

                async def cut_off_twice():
                    await self.cut_off(name)
                    self.broken[name] = 1
                    kept.append(self.journal.read_bytes())

                result = await self.while_b_prepares(cut_off_twice)
                self.assertEqual(REFUSED, result)
                self.assertEqual(kept, [self.journal.read_bytes()])
                self.assertIsNone(self.state(self.b))
                await self.restart()
                await self.apply(self.a)
                await self.apply(self.b)
                self.assert_ends()

    def forge(self, what):
        if what == "not a journal":
            self.journal.write_text("{", encoding="utf-8")
            return
        value = json.loads(self.journal.read_text(encoding="utf-8"))
        if what == "other plan hash":
            text = json.dumps(value)
            self.assertIn(self.a["plan_hash"], text)
            value = json.loads(text.replace(self.a["plan_hash"], "b" * 64))
        elif what == "other events":
            event = value["public_task"]["events"][0]
            earlier = event["occurred_at"].replace("12:00", "11:00")
            self.assertNotEqual(event["occurred_at"], earlier)
            event["occurred_at"] = earlier
        elif what == "other step":
            value["declarations"][0]["attempt_id"] = "attempt-9"
        value["declarations"] = [other_step(step) for step in value["declarations"]]
        if what == "other hash":
            value["manifest_hash"] = "0" * 64
        else:
            value.pop("manifest_hash")
            value["manifest_hash"] = repository_module.canonical_hash(value)
        self.journal.write_text(json.dumps(value), encoding="utf-8")

    def files_of(self, created):
        return {name: digest for name, digest in self.files().items()
                if created["plan_id"] in name}

    def start_with_the_survey(self):
        """A new process that sets a damaged change aside, as the server does."""

        settings = SimpleNamespace(
            governance_path=str(self.root / "plans"), governance_retention_days=90)
        repository, survey, _restored = GovernanceRuntime._surveyed_plans(
            settings, ())
        self.addCleanup(
            publish_set_aside_locks, settings.governance_path, None)
        self.service.repository = repository
        self.service.task_repository = ExecutionTaskRepository(
            self.root / "plans", retention_days=90, set_aside=survey.records)
        self.start()
        self.runtime.prove_set_aside(survey)

    async def refused_without_a_change(self, damage, reason):
        """The next change and the next start refuse; no file changes."""

        for way in ("change", "start"):
            with self.subTest(way=way):
                await self.fresh()
                before = []

                async def damaged():
                    await damage()
                    before.append(self.files())

                if way == "change":
                    result = await self.while_b_prepares(damaged)
                    self.assertEqual(REFUSED, result)
                else:
                    await damaged()
                    with self.assertRaisesRegex(
                        (StorageError, ExecutionTaskStorageError), reason
                    ):
                        self.start()
                self.assertEqual(before, [self.files()])
                self.assertEqual(0, self.sent()[1])

    async def test_a_journal_that_does_not_fit_the_stored_files(self):
        for what, reason in (
            ("not a journal", "journal is corrupt"),
            ("other hash", "journal is corrupt"),
            ("other plan hash", "immutable identity changed"),
            ("other events", "history is not append-only"),
            ("other step", "child declaration changed"),
        ):
            with self.subTest(what=what):

                async def damage():
                    await self.cut_off("manifest")
                    self.forge(what)

                await self.refused_without_a_change(damage, reason)

    async def test_a_journal_that_does_not_fit_the_manifest(self):
        for what in ("other plan hash", "other events"):
            with self.subTest(what=what):

                async def damage():
                    self.broken["delete"] = 1
                    await self.apply(self.a)
                    self.assertTrue(self.journal.exists())
                    self.forge(what)

                await self.refused_without_a_change(
                    damage, "sequence authority changed"
                )

    async def test_a_quarantined_task_is_never_made_again(self):
        for live in (False, True):
            with self.subTest(live=live):

                async def damage():
                    await self.cut_off("manifest")
                    await self.cancel(self.a)
                    tasks = self.service.task_repository
                    path = next(tasks.root.glob(f"{self.a['plan_id']}.*.json"))
                    tasks.quarantine.mkdir(exist_ok=True)
                    copy_path = tasks.quarantine / f"{path.stem}.1700000000.corrupt"
                    shutil.copy(path, copy_path)
                    if not live:
                        path.unlink()
                    tasks.rebuild_navigation_index()

                await self.refused_without_a_change(damage, "is quarantined")
                self.assertEqual((0, 0), self.sent())

    async def test_a_task_is_not_made_again_when_its_folder_cannot_be_listed(self):
        """The task moved on; its first state must not replace that.

        With a task that can be read too (Codex round 1, F1B-03): another file
        or a quarantine copy of the same change may be behind the error.
        """

        for name, stored, live in (
            ("tasks", True, True), ("tasks", False, False),
            ("quarantine", True, False), ("quarantine", False, False),
            ("quarantine", True, True), ("quarantine", False, True),
        ):
            for how in (OPENING, MIDDLE):
                with self.subTest(folder=name, how=how, stored=stored, live=live):
                    await self.fresh()
                    await self.cut_off("manifest")
                    await self.cancel(self.a)
                    tasks = self.service.task_repository
                    tasks.quarantine.mkdir(exist_ok=True)
                    path = next(tasks.root.glob(f"{self.a['plan_id']}.*.json"))
                    folder = tasks.root
                    if name == "quarantine":
                        folder = tasks.quarantine
                        copy_path = folder / f"{path.stem}.1700000000.corrupt"
                        if stored:
                            shutil.copy(path, copy_path)
                        if not live:
                            path.unlink()
                    elif not stored:
                        path.unlink()
                    before = self.files()
                    failed = FailedListing(folder, how)
                    children = self.runtime.children
                    with patch.object(os, "scandir", failed):
                        with self.assertRaisesRegex(
                            StorageError, "^F3 task files cannot be listed$"
                        ):
                            children._settle_initialization(tasks)
                    self.assertTrue(failed.failed)
                    self.assertEqual(before, self.files())

    async def test_no_task_is_saved_when_only_the_last_listing_fails(self):
        """Every other look at the folder is good, so only this one can say it."""

        for how in (OPENING, MIDDLE):
            with self.subTest(how=how):
                await self.fresh()
                await self.cut_off("manifest")
                tasks = self.service.task_repository
                next(tasks.root.glob(f"{self.a['plan_id']}.*.json")).unlink()
                before, listed = self.files(), tasks.files_of_plan
                failed = FailedListing(tasks.root, how)

                def cut_off_listing(plan_id):
                    with patch.object(os, "scandir", failed):
                        return listed(plan_id)

                with patch.object(tasks, "files_of_plan", cut_off_listing), \
                        patch.object(tasks, "save") as save, \
                        self.assertRaisesRegex(
                            StorageError, "^F3 task files cannot be listed$"):
                    self.runtime.children._settle_initialization(tasks)
                save.assert_not_called()
                self.assertEqual(1, failed.failed)
                self.assertEqual(before, self.files())

    async def test_what_only_the_second_look_finds_is_refused_too(self):
        """The first look passes over an error that has gone at the second."""

        for name, live in (
            ("quarantine", False), ("quarantine", True), ("tasks", True),
        ):
            with self.subTest(folder=name, live=live):
                await self.fresh()
                await self.cut_off("manifest")
                await self.cancel(self.a)
                tasks = self.service.task_repository
                tasks.quarantine.mkdir(exist_ok=True)
                path = next(tasks.root.glob(f"{self.a['plan_id']}.*.json"))
                if name == "quarantine":
                    folder = tasks.quarantine
                    shutil.copy(
                        path, folder / f"{path.stem}.1700000000.corrupt")
                    if not live:
                        path.unlink()
                else:
                    folder = tasks.root
                    second = path.with_name(
                        f"{self.a['plan_id']}.{'c' * 32}.json")
                    shutil.copy(path, second)
                before = self.files()
                glob = Path.glob

                def first_look(self_path, pattern, *args, **kwargs):
                    found = list(glob(self_path, pattern, *args, **kwargs))
                    if self_path != folder:
                        return iter(found)
                    return iter([item for item in found if item == path])

                children = self.runtime.children
                with patch.object(Path, "glob", first_look):
                    with self.assertRaisesRegex(
                        StorageError, "^F3 task files cannot be listed$"
                    ):
                        children._settle_initialization(tasks)
                self.assertEqual(before, self.files())

    async def test_a_finished_change_ends_the_journal_whatever_its_task_is(self):
        """The manifest holds all that the journal holds, so nothing is lost.

        The journal goes, or is replaced by the next change. The damaged
        change stays set aside and no file of it is made or changed; another
        change goes through.
        """

        for live in (False, True):
            for way in ("start", "change"):
                with self.subTest(live=live, way=way):
                    await self.fresh()
                    self.broken["delete"] = 1
                    await self.apply(self.a)
                    self.assertTrue(self.journal.exists())
                    before = []

                    def damage():
                        tasks = self.service.task_repository
                        path = next(
                            tasks.root.glob(f"{self.a['plan_id']}.*.json"))
                        tasks.quarantine.mkdir(exist_ok=True)
                        shutil.copy(path, tasks.quarantine / (
                            f"{path.stem}.1700000000.corrupt"))
                        if not live:
                            path.unlink()
                        tasks.rebuild_navigation_index()
                        before.append(self.files_of(self.a))

                    if way == "start":
                        damage()
                        self.start_with_the_survey()
                        self.assertFalse(self.journal.exists())
                        self.assertEqual(before, [self.files_of(self.a)])
                    else:
                        async def damaged():
                            damage()

                        await self.while_b_prepares(damaged)
                        self.assertEqual(before, [self.files_of(self.a)])
                        self.assertTrue(self.has_manifest(self.b))
                        self.start_with_the_survey()
                    self.assertEqual(
                        {self.a["plan_id"]},
                        set(self.service.task_repository.set_aside.plan_ids))
                    await self.runtime.recover_once("startup")
                    await self.apply(self.b)
                    await self.passes()
                    self.assertEqual(DONE, self.state(self.b))
                    self.assertEqual((STEPS, 1), self.sent())
                    self.assertFalse(self.journal.exists())
                    self.assertEqual(before, [self.files_of(self.a)])
                    with self.assertRaises(ExecutionTaskStorageError):
                        self.state(self.a)

    async def test_every_step_is_looked_at_before_the_first_write(self):
        """Each of the three step files is missing, right or another one."""

        await self.cut_off("manifest")
        children = self.runtime.children
        tasks = self.service.task_repository
        value = json.loads(self.journal.read_text(encoding="utf-8"))
        steps = value["declarations"]
        self.assertEqual(STEPS, len(steps))
        task_path = next(tasks.root.glob(f"{self.a['plan_id']}.*.json"))
        task_bytes = task_path.read_bytes()
        manifest = children.root / f"{value['public_task']['task_id']}.manifest.json"
        refused = 0
        for stored, *found in itertools.product(
            (True, False), *[("missing", "right", "other")] * STEPS
        ):
            with self.subTest(stored=stored, found=found):
                manifest.unlink(missing_ok=True)
                self.journal.write_text(json.dumps(value), encoding="utf-8")
                task_path.unlink(missing_ok=True)
                if stored:
                    task_path.write_bytes(task_bytes)
                tasks.rebuild_navigation_index()
                for step, kind in zip(steps, found, strict=True):
                    children._path(step["child_id"]).unlink(missing_ok=True)
                    if kind != "missing":
                        written = step
                        if kind == "other":
                            written = other_step(step, attempt_id="attempt-9")
                        children._atomic_write(
                            children._path(step["child_id"]),
                            children._new_envelope(written),
                        )
                before = self.files()
                if "other" in found:
                    refused += 1
                    with self.assertRaisesRegex(StorageError, "declaration changed"):
                        children.recover_initialization(tasks)
                    self.assertEqual(before, self.files())
                    continue
                self.assertTrue(children.recover_initialization(tasks))
                self.assertFalse(self.journal.exists())
                self.assertEqual(value, json.loads(manifest.read_text()))
                self.assertEqual(
                    steps,
                    [
                        children._raw_envelope(step["child_id"])["declaration"]
                        for step in steps
                    ],
                )
                self.assertIsNotNone(tasks.get_for_plan(self.a["plan_id"]))
        self.assertEqual(38, refused)

    async def test_without_a_journal_nothing_is_done(self):
        before = self.files()
        self.assertFalse(
            self.runtime.children.recover_initialization(self.service.task_repository)
        )
        self.assertEqual(before, self.files())


if __name__ == "__main__":
    unittest.main()
