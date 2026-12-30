"""HAMCP-738 D2 (T5): the F3 runtime sites stop whole-history task scans.

Four F3 runtime sites call ``task_repository.list()``, which deserializes
every execution task: the readiness storage audit, the legacy active-task
conflict check on each apply, the reconciliation steps and the dispatch
outcome counts (the last two whenever health is read uncollected, so once
per readiness check). D2 serves them from the task navigation index
(architect rulings D2-2, D2-3). Each site must then do no full task scan,
and its result must equal the collected health path, which reads every
task through ``collect_health`` and is unchanged by D2: that path is the
oracle here.

Fixture: ``tests.load_fixture.CI_HOUSE``, written by the current code
(provenance there). Offline; the synthetic Core only.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT),
]

from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from tests.load_fixture import (  # noqa: E402
    CI_HOUSE,
    HouseTemplate,
    lifted_time_budgets,
    release_shared_house_template,
    shared_house_template,
)

_TEMPLATE: HouseTemplate | None = None


def setUpModule() -> None:
    global _TEMPLATE
    logging.disable(logging.CRITICAL)
    _TEMPLATE = shared_house_template(CI_HOUSE)


def tearDownModule() -> None:
    release_shared_house_template(CI_HOUSE)
    logging.disable(logging.NOTSET)


class F3SiteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        if _TEMPLATE is None:
            self.skipTest("the house template was not built")
        self.scratch = tempfile.TemporaryDirectory(prefix="hamcp738-d2-")
        self.budgets = lifted_time_budgets()
        self.budgets.__enter__()
        self.house = await _TEMPLATE.open_copy(Path(self.scratch.name) / "house")
        self.runtime = self.house.runtime
        self.tasks = self.house.service.task_repository

    async def asyncTearDown(self) -> None:
        await self.house.service.aclose_projection_rebuild()
        self.house.close()
        self.budgets.__exit__(None, None, None)
        self.scratch.cleanup()

    def scans(self) -> int:
        return self.tasks.full_history_scan_count

    async def collected(self) -> dict:
        """The collected health data, from the path D2 leaves unchanged."""

        captured = {}
        original = self.runtime._health

        def capture(*, collected=None, **options):
            captured["data"] = collected
            return original(collected=collected, **options)

        with mock.patch.object(self.runtime, "_health", side_effect=capture):
            await self.runtime._async_health(tasks=None, plans=None, fence=None)
        return captured["data"]

    def test_the_house_has_the_parents_these_sites_read(self):
        parents = self.tasks.list()
        f3 = [
            task for task in parents
            if task.legacy_projection.get("execution_authority")
            == "f3_child_sequence"
        ]
        self.assertTrue(any(task.state.value in _TERMINAL for task in f3))
        self.assertTrue(any(task.state.value not in _TERMINAL for task in f3))

    def test_readiness_storage_audit_does_no_full_task_scan(self):
        before = self.scans()
        self.runtime._validate_readiness_storage()
        self.assertEqual(self.scans() - before, 0)

    # HAMCP-738 D2-F3 (Cursor r1; architect ruling 2026-12-15): the audit's
    # own task-index read rebuilds a stale index and so refuses ambiguous
    # ownership. ``_health`` reads the index too, so it is held to a no-op
    # here: the audit must not depend on what ``_health`` happens to read.

    def make_stale(self) -> None:
        # Provenance: a marker file made and removed in the task store root.
        # The directory stamp moves; no record or record name changes.
        marker = self.tasks.root / "hamcp738-d2-f3-marker.tmp"
        marker.write_text("", encoding="utf-8")
        marker.unlink()
        self.assertTrue(self.tasks._navigation_index_stale())

    def test_readiness_storage_audit_rebuilds_a_stale_task_index(self):
        self.make_stale()
        rebuilds, before = self.tasks.index_rebuild_count, self.scans()
        with mock.patch.object(self.runtime, "_health", return_value={}):
            self.runtime._validate_readiness_storage()
        self.assertEqual(self.tasks.index_rebuild_count - rebuilds, 1)
        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(self.scans() - before, 0)

    def test_readiness_storage_audit_refuses_ambiguous_task_ownership(self):
        parent = min(self.tasks.indexed_tasks(f3=True), key=lambda t: t.task_id)
        # Provenance: a second record for that parent's plan, written by
        # another process: the parent's own stored bytes with a fresh task
        # identifier and idempotency key (synthetic values), replaced in the
        # event history too so the record materializes and reads.
        task_id, key = "d2f3" + "0" * 28, "d2f3" + "0" * 60
        text = self.tasks._path(parent.task_id, plan_id=parent.plan_id).read_text(
            encoding="utf-8"
        )
        text = text.replace(parent.task_id, task_id).replace(
            parent.idempotency_key, key
        )
        twin = json.loads(text)
        self.assertEqual((twin["task_id"], twin["idempotency_key"]), (task_id, key))
        (self.tasks.root / f"{parent.plan_id}.{task_id}.json").write_text(
            text, encoding="utf-8"
        )
        self.assertTrue(self.tasks._navigation_index_stale())
        with mock.patch.object(self.runtime, "_health", return_value={}):
            with self.assertRaisesRegex(ExecutionTaskStorageError, "ambiguous"):
                self.runtime._validate_readiness_storage()

    def test_legacy_conflict_check_does_no_full_task_scan(self):
        before = self.scans()
        self.assertFalse(self.runtime._has_active_legacy_conflict(()))
        self.assertEqual(self.scans() - before, 0)

    async def test_reconciliation_items_match_the_collected_path(self):
        expected = (await self.collected())["reconciliation"]
        before = self.scans()
        actual = self.runtime.reconciliation_items()
        self.assertEqual(actual, expected)
        self.assertEqual(self.scans() - before, 0)

    def facts_for(self, collected) -> tuple[dict, set]:
        """The counts, and the parents whose dispatch facts were read."""

        seen = set()
        original = self.runtime.dispatch_facts_for_task

        def spy(task, **kwargs):
            seen.add(task.task_id)
            return original(task, **kwargs)

        with mock.patch.object(
            self.runtime, "dispatch_facts_for_task", side_effect=spy
        ):
            counts = self.runtime._dispatch_outcome_counts(collected)
        return counts, seen

    async def test_dispatch_outcome_counts_match_the_collected_path(self):
        data = await self.collected()
        expected, expected_parents = self.facts_for(data)
        before = self.scans()
        actual, actual_parents = self.facts_for(None)
        self.assertEqual(actual, expected)
        # Every F3 parent, terminal ones too (D2-3), is read on both paths.
        self.assertEqual(actual_parents, expected_parents)
        terminal = {
            task.task_id for task in data["parents"].values()
            if task.state.value in _TERMINAL
        }
        self.assertTrue(terminal & actual_parents)
        self.assertEqual(self.scans() - before, 0)

    def test_uncollected_health_does_no_full_task_scan(self):
        before = self.scans()
        self.runtime.health()
        self.assertEqual(self.scans() - before, 0)

    async def test_a_stale_index_is_rebuilt_once_then_read(self):
        # As after another process wrote the store: the observed directory
        # generation no longer matches, so the index is stale. The site
        # reconciles it (one rebuild, never a whole-history scan) and the
        # result still matches the collected path.
        self.tasks._observed_directory_token = None
        self.assertTrue(self.tasks._navigation_index_stale())
        rebuilds, scans = self.tasks.index_rebuild_count, self.scans()
        actual = self.runtime.reconciliation_items()
        self.assertEqual(self.tasks.index_rebuild_count - rebuilds, 1)
        self.assertEqual(self.scans() - scans, 0)
        # The oracle reads every task (a counted scan), so it runs after the
        # site's counts are taken.
        self.assertEqual(actual, (await self.collected())["reconciliation"])

    # The full scan these sites replaced skipped a record that did not read;
    # the index-served sites skip it too, and a corrupt one is quarantined
    # once, as the scan did.

    def parent(self, *, f3: bool | None = None) -> object:
        """A nonterminal task; ``f3`` None takes either authority."""

        return next(
            task for task in self.tasks.list()
            if task.state.value not in _TERMINAL
            and (f3 is None or (task.legacy_projection.get("execution_authority")
                                == "f3_child_sequence") == f3)
        )

    def damage(self, task) -> Path:
        path = self.tasks._path(task.task_id, plan_id=task.plan_id)
        path.write_text("{not json", encoding="utf-8")
        return path

    def quarantined(self) -> int:
        return len(list(self.tasks.quarantine.glob("*.corrupt")))

    def test_a_corrupt_nonterminal_task_is_skipped_by_the_conflict_check(self):
        # The check reads every nonterminal task before its own filters, so
        # any authority will do (CI_HOUSE's nonterminal tasks are F3 ones).
        self.damage(self.parent())
        self.assertFalse(self.runtime._has_active_legacy_conflict(()))
        self.assertEqual(self.quarantined(), 1)

    async def test_a_corrupt_f3_parent_is_skipped_by_the_outcome_counts(self):
        task = self.parent(f3=True)
        self.damage(task)
        actual, parents = self.facts_for(None)
        self.assertNotIn(task.task_id, parents)
        self.assertEqual(self.quarantined(), 1)
        # The collected path now reads the store without that record.
        expected, _ = self.facts_for(await self.collected())
        self.assertEqual(actual, expected)

    def test_an_unreadable_f3_parent_is_skipped_and_left_in_place(self):
        task = self.parent(f3=True)
        path = self.tasks._path(task.task_id, plan_id=task.plan_id)
        real = Path.read_text

        def read_text(self_path, *args, **kwargs):
            if self_path == path:
                raise PermissionError("synthetic unreadable record")
            return real(self_path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_text):
            _counts, parents = self.facts_for(None)
        self.assertNotIn(task.task_id, parents)
        self.assertTrue(path.exists())
        self.assertEqual(self.quarantined(), 0)

    # Architect condition (D2, 2.18): the index-served reads skip exactly the
    # records the base full scan skipped, with the same result. The twin is a
    # byte copy of the damaged store read by base ``list()``; HAMCP-777 (2.19)
    # owns any fail-closed redesign.

    def base_twin(self):
        from ha_mcp_engineering.governance.task_storage import (
            ExecutionTaskRepository,
        )

        twin = Path(self.scratch.name) / "twin"
        shutil.copytree(self.tasks.root, twin / self.tasks.root.name)
        return ExecutionTaskRepository(twin)

    def assert_skips_as_base(self, *, corrupt, unreadable, call, keep) -> None:
        for task in corrupt:
            self.damage(task)
        twin = self.base_twin()
        names = {
            self.tasks._path(task.task_id, plan_id=task.plan_id).name
            for task in unreadable
        }
        real = Path.read_text

        def read_text(self_path, *args, **kwargs):
            if self_path.name in names:
                raise PermissionError("synthetic unreadable record")
            return real(self_path, *args, **kwargs)

        self.assertFalse(self.tasks._navigation_index_stale())
        scans = self.scans()
        with mock.patch.object(Path, "read_text", read_text):
            new = call(self.tasks)
            old = [task for task in twin.list() if keep(task)]
        self.assertEqual(self.scans() - scans, 0)
        by_id = lambda tasks: {task.task_id: task.to_dict() for task in tasks}
        self.assertEqual(by_id(new), by_id(old))
        skipped = {task.task_id for task in (*corrupt, *unreadable)}
        self.assertFalse(skipped & set(by_id(new)))
        self.assertEqual(self.quarantined(), len(corrupt))
        self.assertEqual(
            len(list(twin.quarantine.glob("*.corrupt"))), len(corrupt)
        )

    def nonterminal(self) -> list:
        return sorted(
            (task for task in self.tasks.list()
             if task.state.value not in _TERMINAL),
            key=lambda task: task.task_id,
        )

    def test_the_conflict_check_read_skips_as_the_base_scan(self):
        first, second = self.nonterminal()[:2]
        self.assert_skips_as_base(
            corrupt=[first], unreadable=[second],
            call=lambda tasks: tasks.indexed_tasks(nonterminal=True),
            keep=lambda task: task.state.value not in _TERMINAL,
        )

    def test_the_outcome_count_read_skips_as_the_base_scan(self):
        f3 = [task for task in self.tasks.list()
              if task.legacy_projection.get("execution_authority")
              == "f3_child_sequence"]
        terminal = min(
            (task for task in f3 if task.state.value in _TERMINAL),
            key=lambda task: task.task_id,
        )
        live = min(
            (task for task in f3 if task.state.value not in _TERMINAL),
            key=lambda task: task.task_id,
        )
        self.assert_skips_as_base(
            corrupt=[terminal], unreadable=[live],
            call=lambda tasks: tasks.indexed_tasks(f3=True),
            keep=lambda task: task.legacy_projection.get("execution_authority")
            == "f3_child_sequence",
        )


_TERMINAL = {
    "succeeded_verified", "failed_pre_dispatch", "failed_post_dispatch",
    "manual_review_required", "cancelled_pre_dispatch",
}


if __name__ == "__main__":
    unittest.main()
