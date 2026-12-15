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

import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT),
]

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

        def capture(*, collected=None):
            captured["data"] = collected
            return original(collected=collected)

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
        self.assertEqual(actual, (await self.collected())["reconciliation"])
        self.assertEqual(self.tasks.index_rebuild_count - rebuilds, 1)
        self.assertEqual(self.scans() - scans, 0)


_TERMINAL = {
    "succeeded_verified", "failed_pre_dispatch", "failed_post_dispatch",
    "manual_review_required", "cancelled_pre_dispatch",
}


if __name__ == "__main__":
    unittest.main()
