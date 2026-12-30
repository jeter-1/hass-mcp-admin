"""HAMCP-777: a start that cannot prove which locks a damaged change needs.

Each test stops a real change, changes one stored fact, and starts again.
The start must raise, because then no governed change may run. Beside every
refusal stands the same start without the changed fact, which goes through.
The gateways are synthetic; nothing here talks to a Home Assistant.
"""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp777_restored_backup as restored
from tests import test_hamcp777_server_starts as served
from tests import test_hamcp777_set_aside_stays as stays
from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp911_interrupted_step as interrupted

from ha_mcp_engineering.f3_runtime.repository import canonical_hash
from ha_mcp_engineering.f3_runtime.runtime import (
    F3RuntimeIntegration,
    MAX_REFUSAL_DETAILS,
)
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError

OTHER_HASH = "0" * 64


def stored_json(path, change):
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    path.write_text(json.dumps(value), encoding="utf-8")


def seal(value, name):
    """The stored hash fits the changed content again."""

    value.pop(name, None)
    value[name] = canonical_hash(value)


def change_step(root, child_id, *, manifest, **fields):
    """Another valid declaration of one step, in its own file; with
    ``manifest`` in the manifest of its change as well."""

    def in_place(declaration):
        declaration.update(fields)
        seal(declaration, "declaration_hash")

    for path in root.rglob("*.child.json"):
        if json.loads(path.read_text())["declaration"]["child_id"] == child_id:
            stored_json(path, lambda value: in_place(value["declaration"]))

    def in_manifest(value):
        for declaration in value["declarations"]:
            if declaration["child_id"] == child_id:
                in_place(declaration)
        seal(value, "manifest_hash")

    if manifest:
        for path in root.rglob("*.manifest.json"):
            if child_id in path.read_text(encoding="utf-8"):
                stored_json(path, in_manifest)


def change_locks(root, change):
    (path,) = root.rglob("f3-operation-locks-v1/state.json")
    stored_json(path, change)


class _Kept:
    """The same stopped store for every case of a test."""

    def keep(self):
        self.kept = interrupted.kept_folder(self)
        shutil.copytree(self.root / "plans", self.kept)

    def put_kept_back(self):
        shutil.rmtree(self.root / "plans")
        shutil.copytree(self.kept, self.root / "plans")

    def assert_start_refused(self, reason, start):
        with self.assertRaises(ExecutionTaskStorageError) as caught:
            start()
        self.assertEqual(reason, str(caught.exception))


class StepsNameDifferentLocksTests(_Kept, restored.RestoredBackupTests):
    test_a_damaged_plan = test_a_damaged_task = None
    test_after_the_approval_ended_no_step_that_is_left_goes_out = None

    async def test_a_later_step_names_other_locks(self):
        created = await self.stopped_before(1)
        task_id = self.task(created).task_id
        declared = self.runtime.children.declarations_for_task(task_id)
        self.assertEqual(3, len(declared))
        self.keep()
        root = self.root / "plans"
        for name in (f"{created['plan_id']}.json",
                     f"{created['plan_id']}.{task_id}.json"):
            for changed in (None, *range(3)):
                with self.subTest(damaged=name, changed=changed):
                    self.put_kept_back()
                    if changed is not None:
                        change_step(
                            root, declared[changed]["child_id"], manifest=True,
                            complete_lock_request_hash=OTHER_HASH)
                    (path,) = root.rglob(name)
                    path.write_text("{", encoding="utf-8")
                    if changed is None:
                        self.start_with_a_survey()
                        self.assertTrue(
                            self.runtime.locks.set_aside_locks().reservations)
                    else:
                        self.assert_start_refused(
                            "the steps of a damaged change name different locks",
                            self.start_with_a_survey)


class UnprovenLocksTests(_Kept, stays._Configuration):
    """One sent script step; its plan or its task is damaged."""

    async def stopped(self):
        self.child_id = await self.observing_script()
        self.declaration = self.runtime.children.declaration(self.child_id)
        self.held = {(row.key, row.mode) for row in self.runtime.locks.records()}
        self.assertLess(1, len(self.held))
        self.make_readable()
        # A store that has set the change aside does not say where it lies.
        self.paths = {
            "plan": self.plan_path(self.declaration["plan_id"]),
            "task": self.task_path(self.declaration["public_task_id"]),
        }
        self.keep()

    def damaged(self, which):
        self.put_kept_back()
        self.paths[which].write_text("{", encoding="utf-8")
        return self.root / "plans"

    def assert_reserved(self):
        aside = self.runtime.locks.set_aside_locks()
        self.assertEqual(
            self.held, {(item.key, item.mode) for item in aside.reservations})
        self.assertEqual(
            {self.declaration["plan_id"]},
            {item.plan_id for item in aside.reservations})

    async def test_rows_that_prove_nothing(self):
        """No readable plan, and rows that are not the ones it asked for."""

        await self.stopped()
        for name, change in {
            "one gone": lambda state: state["records"].pop(),
            "all gone": lambda state: state["records"].clear(),
            "other mode": lambda state: steps._mode(state, state["records"]),
        }.items():
            with self.subTest(rows=name):
                change_locks(self.damaged("plan"), change)
                self.assert_start_refused(
                    "the locks of a damaged change are not proven", self.start)
                # The readable plan says it without the rows.
                change_locks(self.damaged("task"), change)
                self.start()
                self.assert_reserved()
        self.damaged("plan")
        self.start()
        self.assert_reserved()
        await self.runtime.recover_once("startup")
        result, sent = await self._unrelated_apply()
        self.assertEqual(("succeeded_verified", 1), (result["task_state"], sent))

    async def test_a_row_of_a_step_nobody_knows(self):
        await self.stopped()

        def one_more(state):
            row = dict(state["records"][-1], key="script:synthetic_other",
                       task_id=OTHER_HASH, generation=state["next_generation"])
            state["next_generation"] += 1
            state["records"].append(row)

        for which in ("plan", "task"):
            with self.subTest(damaged=which):
                self.damaged(which)
                self.start()
                self.assert_reserved()
                change_locks(self.damaged(which), one_more)
                self.assert_start_refused(
                    "a stored lock belongs to no known step", self.start)

    async def test_a_step_that_its_manifest_does_not_know_like_this(self):
        await self.stopped()
        for which in ("plan", "task"):
            for manifest in (True, False):
                with self.subTest(damaged=which, manifest_too=manifest):
                    change_step(
                        self.damaged(which), self.child_id, manifest=manifest,
                        attempt_id="synthetic-other-attempt")
                    if manifest:
                        self.start()
                        self.assert_reserved()
                    else:
                        self.assert_start_refused(
                            "a step of a damaged change differs", self.start)

    async def test_a_plan_that_now_asks_for_other_locks(self):
        """A version that counts the locks in another way does not decide."""

        await self.stopped()
        prepare = F3RuntimeIntegration._prepare

        async def one_less(*args, **options):
            prepared, requests, sequence = await prepare(*args, **options)
            return prepared, tuple(requests)[:-1], sequence

        with patch.object(F3RuntimeIntegration, "_prepare", one_less):
            self.damaged("task")
            self.start()
            self.assert_reserved()
            change_locks(
                self.damaged("task"), lambda state: state["records"].clear())
            self.assert_start_refused(
                "the locks of a damaged change are not proven", self.start)


class LostRecordTests(steps._Reload):
    """A sent change of which a record is cleanly gone."""

    async def test_it_opens_only_with_all_its_locks(self):
        await self.make()
        for gone in (("plan",), ("task",), ("plan", "task")):
            for change in (None, steps._mode, steps._one_gone, steps._all_gone):
                with self.subTest(gone=gone, change=change):
                    root = self.damaged_copy(None, change=change)
                    for which in gone:
                        self.stored(root, which).unlink()
                    if change is None:
                        service = self.start(root)
                        (missing,) = service.missing_records
                        self.assertEqual(
                            (self.plan_id, "plan" in gone, "task" in gone),
                            (missing.plan_id, missing.plan_missing,
                             missing.task_missing))
                        self.assertTrue(self.rows(service))
                    else:
                        with self.assertRaises(ExecutionTaskStorageError) as caught:
                            self.start(root)
                        self.assertEqual(
                            "a sent step has lost its record and its locks",
                            str(caught.exception))


class OtherManifestTests(stays.UnreadableOldTaskTests):
    """The manifest under the name of a damaged old task."""

    test_every_new_change_is_refused_until_a_restart = None
    test_a_readable_old_task_keeps_its_text = None
    test_a_damaged_task_with_its_manifest_stops_nobody_else = None

    async def test_it_counts_only_for_its_own_change(self):
        for own in (True, False):
            with self.subTest(own=own):
                await self.asyncTearDown()
                await self.asyncSetUp()
                path = await self.old_task()
                task = json.loads(path.read_text(encoding="utf-8"))
                if not own:
                    task["plan_id"] = "e" * 32
                value = {
                    "model": "f3-public-task-initialization-v1",
                    "public_task": task, "sequence_hash": OTHER_HASH,
                    "declarations": [],
                }
                seal(value, "manifest_hash")
                children = self.service.f3_runtime.children
                (children.root / f"{self.task_id}.manifest.json").write_text(
                    json.dumps(value), encoding="utf-8")
                self.assertEqual(
                    task["plan_id"], children.manifest_for_task(self.task_id)
                    ["public_task"]["plan_id"])
                path.write_text("{", encoding="utf-8")
                result, sent = await self.other_change()
                self.assertEqual(
                    ("succeeded_verified", 1) if own
                    else ("failed_pre_dispatch", 0),
                    (result["task_state"], sent))


class RefusalDetailTests(steps._Reload):
    """Which text a refused step gets when more than one could fit."""

    async def test_the_change_that_does_not_end_by_itself_comes_first(self):
        runtime = self.service.f3_runtime
        ends = SimpleNamespace(plan_id="a" * 32, ends_after_send=True)
        stays_held = SimpleNamespace(plan_id="b" * 32, ends_after_send=False)
        for blockers in ((ends, stays_held), (stays_held, ends)):
            with self.subTest(first=blockers[0].plan_id[0]):
                runtime._note_set_aside_refusal("step", blockers)
                _check, detail = runtime._refusal_details["step"]
                self.assertIn(f"Change {stays_held.plan_id} is set aside", detail)
                self.assertNotIn(ends.plan_id, detail)
                self.assertNotIn("ends by itself 24 hours", detail)
        runtime._note_set_aside_refusal("step", (ends,))
        self.assertIn(ends.plan_id, runtime._refusal_details["step"][1])
        runtime._note_set_aside_refusal("step", ())
        self.assertNotIn("step", runtime._refusal_details)

    async def test_a_text_for_another_check_is_not_used(self):
        await self.make()
        service = self.start(self.damaged_copy(None))
        await self.sweep(service, self.sent_at, "startup")
        plan = await self.granted(service)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("lock_acquisition", result["pre_dispatch_refusal"]["check"])
        runtime = service.f3_runtime
        (declaration,) = runtime.children.declarations_for_task(result["task_id"])
        child_id = declaration["child_id"]
        record = runtime.children.get(child_id)
        ordinary = runtime._refusal_reason(declaration, record)
        for check, detail in (
            ("legacy_task_conflict", ordinary["detail"]),
            ("lock_acquisition", "synthetic detail"),
        ):
            with self.subTest(check=check):
                runtime._note_refusal(child_id, check, "synthetic detail")
                self.assertEqual(
                    {**ordinary, "detail": detail},
                    runtime._refusal_reason(declaration, record))
                self.assertNotIn(child_id, runtime._refusal_details)

    async def test_the_kept_texts_have_a_bound(self):
        runtime = self.service.f3_runtime
        names = [f"step-{number}" for number in range(MAX_REFUSAL_DETAILS + 5)]
        for name in names:
            runtime._note_refusal(name, "lock_acquisition", name)
        self.assertEqual(
            names[-MAX_REFUSAL_DETAILS:], list(runtime._refusal_details))


class SecretAtTheStartTests(served.OneDamagedRecordTests):
    """The token of this start stands in a stored plan that is not finished."""

    test_a_sent_change = test_a_finished_change = None
    TOKEN = "restart_home_assistant_plan_created"

    async def test_that_change_is_set_aside_and_the_server_is_ready(self):
        path = self.path_of("sent", "plan")
        self.assertIn(self.TOKEN, path.read_text(encoding="utf-8"))
        self.assertNotIn(
            self.TOKEN, self.path_of("finished", "plan").read_text(encoding="utf-8"))
        stored, locks = path.read_bytes(), self.lock_rows()
        for token in ("another-synthetic-token", self.TOKEN):
            with self.subTest(token=token):
                await self.served(self.open_probe, ha_token=token)
                if token == self.TOKEN:
                    self.assert_named("sent", "plan")
                else:
                    self.assertNotIn("damaged_records", self.summary)
                    self.assertNotIn("projection_failures", {
                        key for key, value in self.listed.items() if value})
                self.assertEqual(
                    [self.finished_plan] if token == self.TOKEN
                    else sorted((self.finished_plan, self.sent_plan)),
                    sorted(row["plan_id"] for row in self.listed["plans"]))
                self.assertEqual(stored, path.read_bytes())
                self.assertEqual(locks, self.lock_rows())


def _own_tests_only(*classes):
    # The cases of the base classes have their own modules.
    for case in classes:
        for name in dir(case):
            if name.startswith("test_") and name not in vars(case):
                setattr(case, name, None)


_own_tests_only(LostRecordTests, OtherManifestTests, RefusalDetailTests,
                StepsNameDifferentLocksTests, UnprovenLocksTests)


def tearDownModule():
    # The real starts of this module set process-wide state (HAMCP-953).
    served.starts.tearDownModule()


if __name__ == "__main__":
    unittest.main()
