"""HAMCP-777: the two record stores with changes that are out of use.

The survey of a start names the changes that must not be used. Their records
leave every listing, are refused by id and are not touched. These tests also
hold what a store does with a record that holds another identity than its
file name, which records it remembers as not usable, and that a record is
never deleted when its move to quarantine fails.

Synthetic plans and tasks only; offline.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance import storage as storage_module  # noqa: E402
from ha_mcp_engineering.governance.models import ChangePlan  # noqa: E402
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    ChangePlanStorageError,
    SetAsideRecords,
    move_to_quarantine,
)
from ha_mcp_engineering.governance.task_models import ExecutionTask  # noqa: E402
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
    TASK_NAMESPACE,
)
from tests.test_beta26_plan_store_scaling import (  # noqa: E402
    _terminal_plan_payload,
)
from tests.test_hamcp738_d2_task_uniqueness import task as new_task  # noqa: E402


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def plan_bytes(plan_id: str) -> bytes:
    return canonical(
        ChangePlan.from_dict(_terminal_plan_payload(plan_id)).to_dict()
    )


def health(store):
    """What the health scan collects."""

    return asyncio.run(store.collect_health(
        checkpoint=lambda: None, watch=lambda _path: None
    ))


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @property
    def tasks_root(self) -> Path:
        return self.root / TASK_NAMESPACE

    def files(self) -> dict[str, bytes]:
        """Every record and quarantine copy, by its place."""

        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file() and path.suffix in {".json", ".corrupt"}
        }

    def plan(self) -> str:
        plan_id = uuid.uuid4().hex
        (self.root / f"{plan_id}.json").write_bytes(plan_bytes(plan_id))
        return plan_id

    def plan_file(self, plan_id: str) -> Path:
        return self.root / f"{plan_id}.json"

    def task(self, repository, plan_id: str | None = None):
        item = new_task(plan_id=plan_id)
        repository.save(item)
        return item

    def task_file(self, item) -> Path:
        return self.tasks_root / f"{item.plan_id}.{item.task_id}.json"

    def deny_move(self, *paths):
        real = os.replace

        def replace(source, destination, *args, **kwargs):
            if Path(source) in paths:
                raise PermissionError("synthetic move denied")
            return real(source, destination, *args, **kwargs)

        return mock.patch.object(os, "replace", replace)


class SetAsidePlanTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.used, self.out = self.plan(), self.plan()
        # Damaged on disk: reading it anywhere would move it.
        self.plan_file(self.out).write_bytes(b'{"broken"')
        self.before = self.files()
        self.plans = ChangePlanRepository(
            self.root,
            set_aside=SetAsideRecords(
                plan_ids=frozenset({self.out}), bad_plans=frozenset({self.out})
            ),
        )

    def test_every_listing_leaves_it_out_and_its_file_alone(self):
        self.assertEqual(
            [plan.plan_id for plan in self.plans.list()], [self.used]
        )
        self.assertEqual(set(self.plans._entries), {self.used})

        self.assertEqual(
            [plan.plan_id for plan in health(self.plans)], [self.used]
        )
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.plans.corruption_count, 1)

    def test_it_does_not_keep_the_index_stale(self):
        self.assertFalse(self.plans._navigation_stale())
        reads = self.plans.records_deserialized
        self.plans._ensure_navigation_index()
        self.assertEqual(self.plans.records_deserialized, reads)

    def test_a_store_with_nothing_else_is_an_empty_one(self):
        self.plan_file(self.used).unlink()
        plans = ChangePlanRepository(
            self.root,
            set_aside=SetAsideRecords(plan_ids=frozenset({self.out})),
        )
        self.assertEqual(plans.list(), [])
        self.assertFalse(plans._empty_index_has_persisted_records())

    def test_every_use_by_id_is_refused(self):
        for use in (self.plans.get, self.plans.read_for_inspection):
            with self.subTest(use=use.__name__):
                with self.assertRaisesRegex(ChangePlanStorageError, "set aside"):
                    use(self.out)
        # Its id stays taken as well, with the record gone or not.
        for gone in (False, True):
            if gone:
                self.plan_file(self.out).unlink()
            with self.subTest(gone=gone):
                with self.assertRaisesRegex(ChangePlanStorageError, "set aside"):
                    self.plans.save(ChangePlan.from_dict(
                        _terminal_plan_payload(self.out)
                    ))
                self.assertEqual(self.plan_file(self.out).exists(), not gone)
        self.assertEqual(self.plans.get(self.used).plan_id, self.used)

    def test_its_quarantine_copy_does_not_return(self):
        self.plan_file(self.out).unlink()
        copy = self.root / "quarantine" / f"{self.out}.1792595054.corrupt"
        copy.write_bytes(plan_bytes(self.out))
        report = self.plans.restore_quarantined_records()
        self.assertTrue(copy.exists())
        self.assertFalse(self.plan_file(self.out).exists())
        self.assertIn("change_set_aside", json.dumps(report))


class RepeatedSurveyTests(StoreCase):
    def test_a_plan_that_came_back_is_read(self):
        used, back, out = self.plan(), self.plan(), self.plan()
        plans = ChangePlanRepository(self.root, set_aside=SetAsideRecords(
            plan_ids=frozenset({back, out}), bad_plans=frozenset({back, out})
        ))
        self.assertEqual(plans.corruption_count, 2)
        plans.replace_set_aside(SetAsideRecords(
            plan_ids=frozenset({out}), bad_plans=frozenset({out})
        ))
        self.assertEqual({p.plan_id for p in plans.list()}, {used, back})
        self.assertEqual(plans.get(back).plan_id, back)
        self.assertEqual(plans.corruption_count, 1)
        with self.assertRaises(ChangePlanStorageError):
            plans.get(out)

    def test_a_plan_that_came_back_is_listed_without_another_read(self):
        """The index has it at once; no later change of the folder is needed."""

        used, back = self.plan(), self.plan()
        plans = ChangePlanRepository(self.root, set_aside=SetAsideRecords(
            plan_ids=frozenset({back}), bad_plans=frozenset({back})
        ))
        self.assertFalse(plans.is_listed(back))
        plans.replace_set_aside(SetAsideRecords())
        self.assertTrue(plans.is_listed(back))
        self.assertTrue(plans.is_listed(used))
        self.assertEqual({used, back}, set(plans.navigation_plan_ids()))
        self.assertFalse(plans._navigation_stale())

    def test_a_plan_that_is_newly_left_out_goes_without_a_second_scan(self):
        used, out = self.plan(), self.plan()
        plans = ChangePlanRepository(self.root)
        reads = plans.records_deserialized
        plans.replace_set_aside(SetAsideRecords(plan_ids=frozenset({out})))
        self.assertEqual(plans.records_deserialized, reads)
        self.assertEqual(set(plans._entries), {used})
        self.assertFalse(plans._navigation_stale())


class SetAsideTaskTests(StoreCase):
    def setUp(self):
        super().setUp()
        first = ExecutionTaskRepository(self.root)
        self.used, self.out = self.task(first), self.task(first)
        self.task_file(self.out).write_bytes(b'{"broken"')
        self.before = self.files()
        self.tasks = ExecutionTaskRepository(
            self.root,
            set_aside=SetAsideRecords(
                plan_ids=frozenset({self.out.plan_id}),
                task_ids=frozenset({self.out.task_id}),
                bad_tasks=frozenset({self.out.task_id}),
            ),
        )

    def test_every_listing_leaves_it_out_and_its_file_alone(self):
        only = [self.used.task_id]
        self.assertEqual([t.task_id for t in self.tasks.list()], only)
        self.assertEqual([t.task_id for t in self.tasks.indexed_tasks()], only)

        self.assertEqual([t.task_id for t in health(self.tasks)], only)
        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.tasks.corruption_count, 1)
        self.assertEqual(self.tasks.unusable_records(), ())

    def test_every_use_by_either_id_is_refused(self):
        uses = {
            "get": lambda: self.tasks.get(self.out.task_id),
            "inspect": lambda: self.tasks.read_for_inspection(self.out.task_id),
            "plan": lambda: self.tasks.get_for_plan(self.out.plan_id),
            "inspect plan": lambda: self.tasks.plan_task_for_inspection(
                self.out.plan_id
            ),
            "save": lambda: self.tasks.save(self.out),
            "another task of the plan": lambda: self.tasks.save(
                new_task(plan_id=self.out.plan_id)
            ),
        }
        for name, use in uses.items():
            with self.subTest(use=name):
                with self.assertRaisesRegex(
                    ExecutionTaskStorageError, "set aside"
                ):
                    use()
        self.assertEqual(self.files(), self.before)
        self.assertEqual(
            self.tasks.get(self.used.task_id).task_id, self.used.task_id
        )

    def test_its_id_alone_is_refused_when_its_file_is_gone(self):
        """No file is left that would lead from the task to its plan."""

        self.task_file(self.out).unlink()
        for name, use in {
            "get": self.tasks.get,
            "inspect": self.tasks.read_for_inspection,
        }.items():
            with self.subTest(use=name):
                with self.assertRaisesRegex(
                    ExecutionTaskStorageError, "set aside"
                ):
                    use(self.out.task_id)
                self.assertIsNone(use(uuid.uuid4().hex))

    def test_a_task_the_survey_knows_only_by_its_plan(self):
        # The task file is whole and only the plan is damaged.
        tasks = ExecutionTaskRepository(self.root, set_aside=SetAsideRecords(
            plan_ids=frozenset({self.used.plan_id, self.out.plan_id})
        ))
        self.assertEqual(tasks.list(), [])
        with self.assertRaisesRegex(ExecutionTaskStorageError, "set aside"):
            tasks.get(self.used.task_id)
        self.assertEqual(self.files(), self.before)


class OtherIdentityTests(StoreCase):
    def test_a_plan_file_that_holds_another_plan(self):
        named, other, absent = self.plan(), self.plan(), uuid.uuid4().hex
        for inside in (other, absent):
            with self.subTest(other_plan_exists=inside == other):
                plans = ChangePlanRepository(self.root)
                self.plan_file(named).write_bytes(plan_bytes(inside))
                for _ in range(2):
                    with self.assertRaises(ChangePlanStorageError):
                        plans.get(named)
                    self.assertNotIn(
                        inside if inside == absent else named,
                        [plan.plan_id for plan in plans.list()],
                    )
                    self.assertEqual(
                        self.plan_file(named).read_bytes(), plan_bytes(inside)
                    )
                self.assertEqual(
                    self.plan_file(other).read_bytes(), plan_bytes(other)
                )
                self.assertFalse(self.plan_file(absent).exists())
                self.assertEqual(plans.unusable_plan_ids(), (named,))

    def test_a_task_file_that_holds_another_task(self):
        for exists in (True, False):
            with self.subTest(other_task_exists=exists):
                self.root = self.root / f"other-{exists}"
                self.root.mkdir()
                tasks = ExecutionTaskRepository(self.root)
                named, other = self.task(tasks), self.task(tasks)
                raw = self.task_file(other).read_bytes()
                if not exists:
                    self.task_file(other).unlink()
                self.task_file(named).write_bytes(raw)
                for _ in range(2):
                    with self.assertRaises(ExecutionTaskStorageError):
                        tasks.get(named.task_id)
                    self.assertEqual(
                        [task.task_id for task in tasks.list()],
                        [other.task_id] if exists else [],
                    )
                    self.assertEqual(self.task_file(named).read_bytes(), raw)
                if exists:
                    self.assertEqual(self.task_file(other).read_bytes(), raw)
                else:
                    self.assertFalse(self.task_file(other).exists())
                self.assertIn(
                    (named.plan_id, named.task_id), tasks.unusable_records()
                )

    def test_two_tasks_that_share_one_thing_only(self):
        """Each of the three is owned once; one that is shared is enough."""

        for shared in ("nothing", "task_id", "plan_id", "idempotency_key"):
            with self.subTest(shared=shared):
                self.root = self.root / shared
                self.root.mkdir()
                tasks = ExecutionTaskRepository(self.root)
                first, second = self.task(tasks), self.task(tasks)
                path = self.task_file(second)
                if shared != "nothing":
                    raw = path.read_text(encoding="utf-8").replace(
                        getattr(second, shared), getattr(first, shared)
                    )
                    path.unlink()
                    second = ExecutionTask.from_dict(json.loads(raw))
                    self.assertFalse(self.task_file(second).exists())
                    self.task_file(second).write_text(raw, encoding="utf-8")
                self.assertEqual(
                    [] if shared == "nothing" else [shared],
                    [
                        name for name in ("task_id", "plan_id", "idempotency_key")
                        if getattr(first, name) == getattr(second, name)
                    ],
                )
                before = self.files()
                self.assertEqual(2, len(before))
                if shared == "nothing":
                    store = ExecutionTaskRepository(self.root)
                    self.assertEqual(
                        2, store.rebuild_navigation_index()["indexed_records"]
                    )
                    continue
                with self.assertRaisesRegex(
                    ExecutionTaskStorageError, "ownership is ambiguous"
                ):
                    ExecutionTaskRepository(self.root)
                self.assertEqual(before, self.files())

    def test_a_copy_under_a_name_that_names_no_task(self):
        """Only a copy whose name names a task is passed over."""

        tasks = ExecutionTaskRepository(self.root)
        item, named = self.task(tasks), self.task(tasks)
        raw = self.task_file(item).read_bytes()
        self.task_file(named).write_bytes(raw)
        store = ExecutionTaskRepository(self.root)
        self.assertEqual(1, store.rebuild_navigation_index()["indexed_records"])
        self.task_file(named).unlink()
        (self.tasks_root / "copy.json").write_bytes(raw)
        before = self.files()
        with self.assertRaisesRegex(
            ExecutionTaskStorageError, "ownership is ambiguous"
        ):
            ExecutionTaskRepository(self.root)
        self.assertEqual(before, self.files())

    def test_health_refuses_a_file_name_that_names_no_task(self):
        """Its record is whole, but nobody can say whose file it is."""

        tasks = ExecutionTaskRepository(self.root)
        item = self.task(tasks)
        self.task_file(item).rename(self.tasks_root / "note.json")
        before = self.files()
        with self.assertRaisesRegex(
            ExecutionTaskStorageError, "path is not canonical"
        ):
            health(tasks)
        self.assertEqual(before, self.files())

    def test_a_reader_that_only_looks_notes_it_and_moves_nothing(self):
        plan_id, plans = self.plan(), ChangePlanRepository(self.root)
        tasks = ExecutionTaskRepository(self.root)
        named, other = self.task(tasks), self.task(tasks)
        self.plan_file(plan_id).write_bytes(plan_bytes(uuid.uuid4().hex))
        self.task_file(named).write_bytes(self.task_file(other).read_bytes())
        self.task_file(other).unlink()
        before = self.files()
        looks = {
            "plan": lambda: plans.read_for_inspection(
                plan_id, allow_identity_mismatch=True),
            "all plans": plans.read_all_for_inspection,
            "task": lambda: tasks.read_for_inspection(
                named.task_id, allow_identity_mismatch=True),
            "reviews": tasks.manual_review_task_ids,
            "task index": tasks.rebuild_navigation_index,
        }
        for name, look in looks.items():
            with self.subTest(look=name):
                look()
                self.assertEqual(self.files(), before)
        for store in (plans, tasks):
            with self.subTest(health=type(store).__name__):
                # HAMCP-829: health leaves it out, and answers for the rest.
                self.assertEqual([], health(store))
                self.assertEqual(self.files(), before)
        self.assertEqual(plans.unusable_plan_ids(), (plan_id,))
        self.assertEqual(
            tasks.unusable_records(), ((named.plan_id, named.task_id),)
        )

    def test_an_indexed_row_stays_where_it_is_and_is_remembered(self):
        tasks = ExecutionTaskRepository(self.root)
        named, other = self.task(tasks), self.task(tasks)
        raw = self.task_file(other).read_bytes()
        # In place, so that the index stays current (HAMCP-814).
        with open(self.task_file(named), "r+b") as handle:
            handle.write(raw)
            handle.truncate()
        with self.assertRaisesRegex(
            ExecutionTaskStorageError, "identity changed"
        ):
            tasks.indexed_tasks()
        self.assertEqual(self.task_file(named).read_bytes(), raw)
        self.assertEqual(
            tasks.unusable_records(), ((named.plan_id, named.task_id),)
        )


class RememberedRecordTests(StoreCase):
    def test_a_bad_record_is_remembered_however_it_was_met(self):
        ways = {
            "list": lambda store, _id: store.list(),
            "by id": lambda store, item: store.get(item),
            "index": lambda store, _id: store.rebuild_navigation_index(),
            "health": lambda store, _id: health(store),
        }
        for name, meet in ways.items():
            with self.subTest(way=name):
                plan_id, plans = self.plan(), ChangePlanRepository(self.root)
                tasks = ExecutionTaskRepository(self.root)
                item = self.task(tasks)
                self.plan_file(plan_id).write_bytes(b"{")
                self.task_file(item).write_bytes(b"{")
                for store, record in ((plans, plan_id), (tasks, item.task_id)):
                    try:
                        meet(store, record)
                    except (ChangePlanStorageError, ExecutionTaskStorageError):
                        pass
                key = (item.plan_id, item.task_id)
                self.assertEqual(plans.unusable_plan_ids(), (plan_id,))
                self.assertEqual(tasks.unusable_records(), (key,))
                # Gone from the store, still not known: only a start forgets.
                plans.rebuild_navigation_index()
                tasks.rebuild_navigation_index()
                self.assertEqual(plans.unusable_plan_ids(), (plan_id,))
                self.assertEqual(tasks.unusable_records(), (key,))

    def test_a_read_that_fails_is_remembered_and_moves_nothing(self):
        plan_id, plans = self.plan(), ChangePlanRepository(self.root)
        tasks = ExecutionTaskRepository(self.root)
        item = self.task(tasks)
        before = self.files()
        with mock.patch.object(
            Path, "read_text", side_effect=PermissionError("synthetic")
        ), mock.patch.object(
            storage_module, "_read_record_text",
            side_effect=PermissionError("synthetic"),
        ):
            with self.assertRaises(ChangePlanStorageError):
                plans.get(plan_id)
            with self.assertRaises(ExecutionTaskStorageError):
                tasks.get(item.task_id)
        self.assertEqual(self.files(), before)
        self.assertEqual(plans.unusable_plan_ids(), (plan_id,))
        self.assertEqual(
            tasks.unusable_records(), ((item.plan_id, item.task_id),)
        )

    def test_a_task_that_can_be_read_again_is_listed_again(self):
        """Its file did not change, so only a new read can tell."""

        tasks = ExecutionTaskRepository(self.root)
        item, other = self.task(tasks), self.task(tasks)
        real = storage_module._read_record_text

        def listed():
            return {task.task_id for task in tasks.indexed_tasks()}

        def refuse(real):
            def read(path, *args, **kwargs):
                if path == self.task_file(item):
                    raise OSError(errno.EIO, "synthetic")
                return real(path, *args, **kwargs)
            return read

        with mock.patch.object(
            Path, "read_text", refuse(Path.read_text)
        ), mock.patch.object(
            Path, "read_bytes", refuse(Path.read_bytes)
        ), mock.patch.object(
            storage_module, "_read_record_text", refuse(real)
        ):
            tasks.rebuild_navigation_index()
            self.assertEqual({other.task_id}, listed())
        self.assertEqual({item.task_id, other.task_id}, listed())

    def test_a_task_file_that_was_replaced_is_listed_again(self):
        """Written in place: the folder says nothing, only the file does."""

        tasks = ExecutionTaskRepository(self.root)
        item, other = self.task(tasks), self.task(tasks)
        path = self.task_file(item)
        good = path.read_bytes()
        path.write_bytes(b"{broken")
        with self.deny_move(path):
            tasks.rebuild_navigation_index()
            rebuilt = tasks.index_rebuild_count
            self.assertEqual(
                [other.task_id],
                [task.task_id for task in tasks.indexed_tasks()])
            self.assertEqual(rebuilt, tasks.index_rebuild_count)
            path.write_bytes(good)
            self.assertEqual(
                {item.task_id, other.task_id},
                {task.task_id for task in tasks.indexed_tasks()})

    def test_a_file_that_comes_or_goes_during_a_save_is_seen(self):
        """The save notes the folder's stamp after it; the names still tell."""

        for change in ("comes", "goes"):
            with self.subTest(file=change):
                tasks = ExecutionTaskRepository(self.root)
                kept, saved, coming = self.task(tasks), new_task(), new_task()

                def meanwhile(point):
                    if point != "after_task_replace":
                        return
                    if change == "comes":
                        self.task_file(coming).write_bytes(
                            canonical(coming.to_dict()))
                    else:
                        self.task_file(kept).unlink()

                before = {row.task_id for row in tasks.select_listed()}
                with mock.patch.object(tasks, "_inject", meanwhile):
                    tasks.save(saved)
                self.assertEqual(
                    tasks._observed_directory_token, tasks._directory_token())
                self.assertEqual(
                    before | {saved.task_id, coming.task_id}
                    if change == "comes"
                    else before - {kept.task_id} | {saved.task_id},
                    {row.task_id for row in tasks.select_listed()})

    def test_an_inspection_of_a_bad_record_does_not_note_it(self):
        """Only a reader that could change something notes a bad record."""

        plan_id, plans = self.plan(), ChangePlanRepository(self.root)
        tasks = ExecutionTaskRepository(self.root)
        item = self.task(tasks)
        cases = (
            (plans, plan_id, self.plan_file(plan_id),
             plans.unusable_plan_ids, plan_id),
            (tasks, item.task_id, self.task_file(item),
             tasks.unusable_records, (item.plan_id, item.task_id)),
        )
        unread = PermissionError("synthetic")
        failing = (
            mock.patch.object(Path, "read_text", side_effect=unread),
            mock.patch.object(
                storage_module, "_read_record_text", side_effect=unread),
        )

        def refused(read, record):
            with self.assertRaises(
                (ChangePlanStorageError, ExecutionTaskStorageError)):
                read(record)

        for store, record, path, noted, name in cases:
            with self.subTest(store=type(store).__name__, damage="unread"):
                with failing[0], failing[1]:
                    refused(store.read_for_inspection, record)
                self.assertEqual((), noted())
        for store, record, path, noted, name in cases:
            with self.subTest(store=type(store).__name__, damage="corrupt"):
                path.write_bytes(b"{")
                refused(store.read_for_inspection, record)
                self.assertEqual((), noted())
                self.assertEqual(0, store.corruption_count)
                self.assertEqual(b"{", path.read_bytes())
                store.list()
                self.assertEqual((name,), noted())

    def test_a_name_that_says_neither_plan_nor_task(self):
        tasks = ExecutionTaskRepository(self.root)
        (self.tasks_root / "note.json").write_bytes(b"{")
        tasks.list()
        self.assertEqual(tasks.unusable_records(), (None,))


class QuarantineTests(StoreCase):
    def stores(self):
        """Each store with one damaged record: (store, path, its folder)."""

        plan_id, plans = self.plan(), ChangePlanRepository(self.root)
        tasks = ExecutionTaskRepository(self.root)
        item = self.task(tasks)
        return (
            (plans, self.plan_file(plan_id)),
            (tasks, self.task_file(item)),
        )

    def test_a_second_copy_never_replaces_the_first(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__), mock.patch.object(
                storage_module, "datetime"
            ) as clock:
                clock.now.return_value = datetime(
                    2026, 8, 1, 12, 0, tzinfo=timezone.utc
                )
                for raw in (b"{first", b"{second", b"{third"):
                    path.write_bytes(raw)
                    store._quarantine(path)
                copies = sorted(store.quarantine.glob("*.corrupt"))
                self.assertEqual(
                    [copy.read_bytes() for copy in copies],
                    [b"{first", b"{second", b"{third"],
                )
                for copy in copies:
                    self.assertRegex(copy.name, r"\.[0-9]{1,20}\.corrupt$")

    def test_a_record_that_cannot_be_moved_stays_and_counts_once(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__):
                path.write_bytes(b"{broken")
                with self.deny_move(path):
                    for _ in range(3):
                        store.list()
                        self.assertEqual(path.read_bytes(), b"{broken")
                self.assertEqual(store.corruption_count, 1)
                self.assertEqual(store.quarantine_outcomes["removed"], 0)
                self.assertGreater(store.quarantine_outcomes["failed"], 0)
                # The move works again: the same record is not counted twice.
                store.list()
                self.assertFalse(path.exists())
                self.assertEqual(store.corruption_count, 1)
                self.assertEqual(store.quarantine_outcomes["moved"], 1)

    def test_reading_a_record_that_stays_again_changes_nothing(self):
        """Else each read of it would make the next health start over."""

        for store, path in self.stores():
            with self.subTest(store=type(store).__name__):
                path.write_bytes(b"{broken")
                record = path.stem.rpartition(".")[2]

                def counters():
                    return (store.generation, store.quarantine_generation,
                            store.index_invalidation_count)

                def refused():
                    with self.assertRaises(
                        (ChangePlanStorageError, ExecutionTaskStorageError)):
                        store.get(record)

                with self.deny_move(path):
                    refused()
                    store.rebuild_navigation_index()
                    before = counters()
                    for _ in range(3):
                        refused()
                    self.assertEqual(before, counters())
                self.assertEqual(b"{broken", path.read_bytes())

    def test_health_moves_no_record_that_changed_after_its_read(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__):
                good, real = path.read_bytes(), store._load
                path.write_bytes(b"{broken")

                def load(which, *args, **kwargs):
                    try:
                        return real(which, *args, **kwargs)
                    finally:
                        if which == path:
                            path.write_bytes(good)

                with mock.patch.object(store, "_load", load):
                    with self.assertRaisesRegex(
                        (ChangePlanStorageError, ExecutionTaskStorageError),
                        "health_snapshot_superseded",
                    ):
                        health(store)
                self.assertEqual(good, path.read_bytes())
                self.assertEqual(0, store.quarantine_outcomes["moved"])
                self.assertEqual(1, len(health(store)))

    def test_a_record_that_comes_back_damaged_counts_again(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__):
                for times in (1, 2, 3):
                    path.write_bytes(b"{broken")
                    store.list()
                    self.assertFalse(path.exists())
                    self.assertEqual(times, store.corruption_count)
                    self.assertEqual(times, store.quarantine_outcomes["moved"])

    def test_a_record_that_is_already_gone_is_no_outcome(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__):
                before = dict(store.quarantine_outcomes)
                path.unlink()
                store._quarantine(path)
                self.assertEqual(before, store.quarantine_outcomes)
                self.assertEqual({0}, set(before.values()))

    def deny_look(self, wanted, error):
        """``lstat`` of matching names fails with ``error``; the disk is not empty."""
        real = os.lstat

        def look(path, *args, **kwargs):
            if wanted(Path(path)):
                raise OSError(error, "synthetic")
            return real(path, *args, **kwargs)

        return mock.patch.object(os, "lstat", look)

    def test_a_name_that_cannot_be_looked_up_is_not_free(self):
        """Codex round 1, F1B-06: an unknown name may hold another copy."""
        for error in (errno.EIO, errno.EACCES):
            for store, path in self.stores():
                with self.subTest(error=error, store=type(store).__name__):
                    raw = path.read_bytes()
                    # Another copy is there, under every name that is tried.
                    second = int(datetime.now().timestamp())
                    store.quarantine.mkdir(exist_ok=True)
                    copies = [
                        store.quarantine / f"{path.stem}.{second + later}.corrupt"
                        for later in range(40)
                    ]
                    for copy in copies:
                        copy.write_bytes(b"another copy")
                    with self.deny_look(
                        lambda name: name.suffix == ".corrupt", error):
                        self.assertEqual(
                            "failed", move_to_quarantine(path, store.quarantine))
                        store._quarantine(path)
                    self.assertEqual(raw, path.read_bytes())
                    self.assertEqual(
                        {b"another copy"}, {copy.read_bytes() for copy in copies})
                    self.assertEqual(1, store.quarantine_outcomes["failed"])
                    self.assertEqual(0, store.quarantine_outcomes["moved"])
                    # The names can be read again: a free one is taken.
                    self.assertEqual(
                        "moved", move_to_quarantine(path, store.quarantine))
                    self.assertEqual(
                        {b"another copy"}, {copy.read_bytes() for copy in copies})
                    path.write_bytes(raw)
                    for copy in store.quarantine.glob("*.corrupt"):
                        copy.unlink()

    def test_a_record_that_cannot_be_looked_up_is_not_gone(self):
        for error in (errno.EIO, errno.EACCES):
            for store, path in self.stores():
                with self.subTest(error=error, store=type(store).__name__):
                    raw = path.read_bytes()
                    store.quarantine.mkdir(exist_ok=True)
                    with self.deny_move(path), self.deny_look(
                        lambda name, path=path: name == path, error):
                        self.assertEqual(
                            "failed", move_to_quarantine(path, store.quarantine))
                    self.assertEqual(raw, path.read_bytes())
                    path.unlink()
                    self.assertIsNone(move_to_quarantine(path, store.quarantine))
                    path.write_bytes(raw)

    def test_no_free_name_leaves_the_record(self):
        for store, path in self.stores():
            with self.subTest(store=type(store).__name__), mock.patch.object(
                storage_module, "MAX_QUARANTINE_NAME_ATTEMPTS", 0
            ):
                store._quarantine(path)
                self.assertTrue(path.exists())
                self.assertEqual(store.quarantine_outcomes["failed"], 1)

    def test_the_effect_upgrade_pass_still_removes(self):
        plan_id, plans = self.plan(), ChangePlanRepository(self.root)
        path = self.plan_file(plan_id)
        counts = {"removed": 0, "failed": 0, "quarantined": 0, "moved": 0}
        with self.deny_move(path):
            plans._quarantine_effect_record(path, counts)
        self.assertFalse(path.exists())
        self.assertEqual(plans.quarantine_outcomes["removed"], 1)


if __name__ == "__main__":
    unittest.main()
