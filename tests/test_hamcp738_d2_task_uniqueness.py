"""HAMCP-738 D2 (T4): task ownership uniqueness without a full-store scan.

A new execution task must own its plan and its idempotency key alone. Today
``_require_unique`` proves that by deserializing every task record on each
new-task save. D2 (architect ruling D2-1) proves it from the navigation
index maps plus the plan-id filename globs over the store root and the
quarantine, but only while the index is current; a stale index falls back
to the full scan. These tests hold the refusal behaviour on every path and
bound the new-task save to no record reads beyond its own. The index's
filtered read (``indexed_tasks``) is held here too: it reads only the rows
its filter names.

Fixtures: synthetic tasks built here with fresh random identifiers, and
synthetic damaged or external files, each named where it is written.
Offline; no Home Assistant entry point is reached.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    new_execution_task,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

STAMP = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc).isoformat()


def task(
    *, plan_id: str | None = None, key: str | None = None,
    authority: str | None = None,
):
    projection = {
        "plan_status": "approved",
        "execution_outcome": "not_applied",
    }
    if authority is not None:
        projection["execution_authority"] = authority
    return new_execution_task(
        task_id=uuid.uuid4().hex,
        plan_id=plan_id or uuid.uuid4().hex,
        plan_hash="a" * 64,
        operation="controlled_reload",
        target={"target_type": "reload_domain", "target_id": "automation"},
        timestamp=STAMP,
        execution_request_id=uuid.uuid4().hex,
        idempotency_key=key or uuid.uuid4().hex * 2,
        approval_reference={
            "approval_kind": "apply",
            "authority_version": 2,
            "bound_plan_hash": "a" * 64,
        },
        legacy_projection=projection,
    )


class TaskUniquenessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = ExecutionTaskRepository(Path(self.tmp.name))

    def path(self, item) -> Path:
        return self.tasks.root / f"{item.plan_id}.{item.task_id}.json"

    def write_external(self, item) -> Path:
        # Provenance: a valid task record written by another process, byte
        # for byte as ``save`` would write it, after this index was built.
        path = self.path(item)
        path.write_text(
            json.dumps(item.to_dict(), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        return path

    def assert_refused(self, item) -> None:
        with self.assertRaises(ExecutionTaskStorageError):
            self.tasks.save(item)
        self.assertFalse(self.path(item).exists())
        self.assertNotIn(item.task_id, self.tasks._entries)

    def test_duplicate_plan_is_refused(self):
        first = task()
        self.tasks.save(first)
        self.assert_refused(task(plan_id=first.plan_id))

    def test_duplicate_idempotency_key_is_refused(self):
        first = task()
        self.tasks.save(first)
        self.assert_refused(task(key=first.idempotency_key))

    def test_unreadable_same_plan_file_is_refused(self):
        plan_id = uuid.uuid4().hex
        # Provenance: a task filename for this plan whose payload no longer
        # decodes. The index is then marked current, as a process whose
        # index predates the damage would hold it, so only the filename
        # glob over the store root can see this ownership.
        damaged = self.tasks.root / f"{plan_id}.{uuid.uuid4().hex}.json"
        damaged.write_text("{not json", encoding="utf-8")
        self.tasks._mark_navigation_current()
        # D2-F1: a name the index does not hold makes it stale whatever the
        # directory stamp says, so the old index is held by patching the
        # staleness check itself.
        self.assertTrue(self.tasks._navigation_index_stale())
        with mock.patch.object(
            self.tasks, "_navigation_index_stale", return_value=False
        ):
            self.assert_refused(task(plan_id=plan_id))
        self.assertTrue(damaged.exists())

    def test_quarantined_same_plan_file_is_refused(self):
        plan_id = uuid.uuid4().hex
        # Provenance: the quarantine name ``_quarantine`` gives a damaged
        # task file, ``{plan}.{task}.{epoch}.corrupt``.
        held = self.tasks.quarantine / (
            f"{plan_id}.{uuid.uuid4().hex}.1785585600.corrupt"
        )
        held.write_text("{not json", encoding="utf-8")
        self.assertFalse(self.tasks._navigation_index_stale())
        self.assert_refused(task(plan_id=plan_id))

    def test_a_plan_owned_under_another_filename_is_refused(self):
        owner = task()
        # Provenance: a valid task record whose filename names a different
        # plan from the one its payload owns, as an external writer could
        # leave it. No ``{plan}.*.json`` name reserves the owned plan, so
        # only the current index's plan map can see this ownership.
        misnamed = self.tasks.root / f"{uuid.uuid4().hex}.{owner.task_id}.json"
        misnamed.write_text(
            json.dumps(owner.to_dict(), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        self.tasks.rebuild_navigation_index()
        self.assertEqual(self.tasks._task_by_plan[owner.plan_id], owner.task_id)
        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(sorted(self.tasks.root.glob(f"{owner.plan_id}.*.json")), [])
        self.assert_refused(task(plan_id=owner.plan_id))
        self.assertTrue(misnamed.exists())

    def test_stale_index_falls_back_to_the_full_scan(self):
        self.tasks.save(task())
        external = task()
        self.write_external(external)
        self.assertTrue(self.tasks._navigation_index_stale())
        self.assertNotIn(external.idempotency_key, self.tasks._task_by_idempotency)
        # The guard itself, at the moment the index is stale: the index
        # maps cannot see the external owner, so only the full scan can.
        for candidate in (
            task(key=external.idempotency_key),
            task(plan_id=external.plan_id),
        ):
            with self.subTest(owner="key" if candidate.plan_id != external.plan_id else "plan"):
                with self.assertRaises(ExecutionTaskStorageError):
                    self.tasks._require_unique(candidate)
        # And through ``save``, which reconciles a stale index first.
        self.assert_refused(task(key=external.idempotency_key))

    def test_the_task_being_saved_is_not_its_own_conflict(self):
        item = task()
        self.tasks.save(item)
        # An existing task's transition is an append, never a new owner.
        self.tasks._require_unique(item)
        self.tasks.save(item)
        self.assertEqual(self.tasks.get_for_plan(item.plan_id).task_id, item.task_id)

    def test_new_task_save_reads_no_other_record_while_the_index_is_current(self):
        for _ in range(20):
            self.tasks.save(task())
        self.assertFalse(self.tasks._navigation_index_stale())
        before = self.tasks.records_deserialized
        self.tasks.save(task())
        self.assertEqual(self.tasks.records_deserialized - before, 0)


class UnreadableRecordIndexTests(unittest.TestCase):
    """HAMCP-738 D2-F1 (Cursor r1; architect ruling 2026-12-15).

    A rebuild that could not read a record still in the store root must not
    certify the index current, and nothing later may certify it current
    while the store root holds a task file name the index does not. Once the
    record reads, the next rebuild indexes it, and two owners of one plan
    are refused once both read. An unreadable read is a ``PermissionError``
    from ``Path.read_text`` for that one path.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = ExecutionTaskRepository(Path(self.tmp.name))

    def write_external(self, item) -> Path:
        # Provenance: as ``TaskUniquenessTests.write_external``.
        path = self.tasks.root / f"{item.plan_id}.{item.task_id}.json"
        path.write_text(
            json.dumps(item.to_dict(), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        return path

    def unreadable(self, path: Path):
        real = Path.read_text

        def read_text(self_path, *args, **kwargs):
            if self_path == path:
                raise PermissionError("synthetic unreadable record")
            return real(self_path, *args, **kwargs)

        return mock.patch.object(Path, "read_text", read_text)

    def test_a_record_the_rebuild_could_not_read_keeps_the_index_stale(self):
        # Cursor's first case: PermissionError during the rebuild, then a
        # normal read.
        hidden = task(authority="f3_child_sequence")
        path = self.write_external(hidden)
        with self.unreadable(path):
            self.tasks.rebuild_navigation_index()
            self.assertNotIn(hidden.task_id, self.tasks._entries)
            self.assertTrue(self.tasks._navigation_index_stale())
        self.assertTrue(path.exists())
        self.assertIn(
            hidden.task_id,
            [item.task_id for item in self.tasks.indexed_tasks(nonterminal=True)],
        )
        self.assertEqual(self.tasks.f3_task_ids(), (hidden.task_id,))
        self.assertEqual(
            [entry.task_id for entry in self.tasks.select_listed()],
            [hidden.task_id],
        )
        with self.assertRaises(ExecutionTaskStorageError):
            self.tasks._require_unique(task(key=hidden.idempotency_key))

    def test_a_save_does_not_certify_an_index_missing_a_record(self):
        hidden = task()
        path = self.write_external(hidden)
        other = task()
        with self.unreadable(path):
            self.tasks.rebuild_navigation_index()
            self.tasks.save(other)
            self.assertIn(other.task_id, self.tasks._entries)
            self.assertNotIn(hidden.task_id, self.tasks._entries)
            self.assertTrue(self.tasks._navigation_index_stale())
        self.assertEqual(
            sorted(entry.task_id for entry in self.tasks.select_listed()),
            sorted((hidden.task_id, other.task_id)),
        )
        self.assertFalse(self.tasks._navigation_index_stale())

    def test_two_owners_of_a_plan_are_refused_once_both_read(self):
        # Cursor's second case: a sibling for the same plan that failed to
        # load during the rebuild.
        first = task()
        second = task(plan_id=first.plan_id)
        self.write_external(first)
        path = self.write_external(second)
        with self.unreadable(path):
            self.tasks.rebuild_navigation_index()
            self.assertEqual(
                self.tasks._task_by_plan[first.plan_id], first.task_id
            )
            self.assertTrue(self.tasks._navigation_index_stale())
        for read in (
            lambda: self.tasks.get_for_plan(first.plan_id),
            self.tasks.select_listed,
        ):
            with self.assertRaisesRegex(ExecutionTaskStorageError, "ambiguous"):
                read()

    def test_a_quarantined_record_does_not_keep_the_index_stale(self):
        # A damaged record leaves the store root for the quarantine, so the
        # check does not turn every later read into a rebuild.
        self.tasks.save(task())
        damaged = self.tasks.root / f"{uuid.uuid4().hex}.{uuid.uuid4().hex}.json"
        damaged.write_text("{not json", encoding="utf-8")
        self.tasks.rebuild_navigation_index()
        self.assertFalse(damaged.exists())
        self.assertFalse(self.tasks._navigation_index_stale())
        rebuilds = self.tasks.index_rebuild_count
        self.tasks.select_listed()
        self.assertEqual(self.tasks.index_rebuild_count, rebuilds)

    def test_an_external_file_hidden_behind_a_current_stamp_is_seen(self):
        # The directory stamp is taken after an external record landed, as a
        # save that re-stamps the directory would take it; only the names
        # show the index does not hold that record.
        self.tasks.save(task())
        external = task()
        self.write_external(external)
        self.tasks._mark_navigation_current()
        self.assertTrue(self.tasks._navigation_index_stale())
        self.assertIn(
            external.task_id,
            [entry.task_id for entry in self.tasks.select_listed()],
        )

    def test_names_out_of_step_with_the_entries_keep_the_index_stale(self):
        # The names set alone cannot see a second name entry that repeats a
        # file name, so the check also needs one name per entry. No public
        # path builds that state today (``_put_entry`` and ``_remove_entry``
        # write both maps); this pins the check if one ever does.
        first, second = task(), task()
        self.tasks.save(first)
        self.tasks.save(second)
        self.assertFalse(self.tasks._navigation_index_stale())
        self.tasks._indexed_names["synthetic-extra-entry"] = (
            self.tasks._indexed_names[first.task_id]
        )
        self.assertEqual(
            set(self.tasks._indexed_names.values()), self.tasks._record_names()
        )
        self.assertTrue(self.tasks._navigation_index_stale())
        self.assertEqual(
            sorted(entry.task_id for entry in self.tasks.select_listed()),
            sorted((first.task_id, second.task_id)),
        )
        self.assertNotIn("synthetic-extra-entry", self.tasks._indexed_names)
        self.assertFalse(self.tasks._navigation_index_stale())

    def test_each_staleness_check_lists_the_names_once(self):
        # Cost, reported in the load_counts pins: one listing of the store
        # root's names per check, and no record read.
        self.tasks.save(task())
        checks = self.tasks.name_check_count
        reads = self.tasks.records_deserialized
        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(self.tasks.name_check_count, checks + 1)
        self.assertEqual(self.tasks.records_deserialized, reads)


class IndexedReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = ExecutionTaskRepository(Path(self.tmp.name))

    def test_the_f3_read_reads_only_f3_rows(self):
        # Provenance: ``f3_child_sequence`` is the F3 execution authority
        # the runtime writes into an F3 parent's legacy projection.
        parent = task(authority="f3_child_sequence")
        others = [task(), task(authority="legacy")]
        for item in (parent, *others):
            self.tasks.save(item)
        self.assertFalse(self.tasks._navigation_index_stale())
        before = self.tasks.records_deserialized
        read = self.tasks.indexed_tasks(f3=True)
        self.assertEqual([item.task_id for item in read], [parent.task_id])
        self.assertEqual(self.tasks.records_deserialized - before, 1)


class PlanInspectionReadTests(unittest.TestCase):
    """HAMCP-760: ``plan_task_for_inspection`` resolves a plan's task by the
    plan-id filename glob alone, so the glob itself must prove ownership:
    exactly one file, named for the task it holds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tasks = ExecutionTaskRepository(Path(self.tmp.name))
        self.tasks.root.mkdir(parents=True, exist_ok=True)

    def write(self, item, *, name: str | None = None) -> Path:
        # Provenance: a valid task record, byte for byte as ``save`` writes
        # it, under its canonical name unless ``name`` says otherwise.
        path = self.tasks.root / (name or f"{item.plan_id}.{item.task_id}.json")
        path.write_text(
            json.dumps(item.to_dict(), sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        return path

    def files(self) -> list[str]:
        return sorted(path.name for path in Path(self.tmp.name).rglob("*"))

    def test_one_canonical_file_is_the_plans_task(self):
        item = task()
        self.write(item)
        self.assertEqual(
            self.tasks.plan_task_for_inspection(item.plan_id).to_dict(),
            item.to_dict(),
        )

    def test_two_files_for_one_plan_are_ambiguous(self):
        first = task()
        second = task(plan_id=first.plan_id)
        self.write(first)
        self.write(second)
        before = self.files()
        with self.assertRaisesRegex(ExecutionTaskStorageError, "ambiguous"):
            self.tasks.plan_task_for_inspection(first.plan_id)
        self.assertEqual(self.files(), before)

    def test_a_file_not_named_for_the_task_it_holds_is_corrupt(self):
        item = task()
        # The file names the plan, but another task identifier.
        self.write(item, name=f"{item.plan_id}.{uuid.uuid4().hex}.json")
        before = self.files()
        with self.assertRaisesRegex(ExecutionTaskStorageError, "corrupt"):
            self.tasks.plan_task_for_inspection(item.plan_id)
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
