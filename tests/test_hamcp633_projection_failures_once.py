"""HAMCP-633: ``list_change_plans`` reports its projection failures once.

Seen in the beta.19 installed acceptance (3i, HAMCP-626): the same four
``projection_failures`` rows came back on both pages of a limit=100 walk. The
failures belong to the result set, not to a page. Contract drafted here:

* the first page (no cursor) lists the rows, as today;
* a later page lists none (``projection_failures`` is ``[]``), says so with
  ``projection_failures_listed_on_this_page`` False, and still carries the
  result-set ``projection_failure_count`` and ``partial``;
* a single-page result lists them.

Every plan is a synthetic terminal fixture; failures are injected into the
navigation failure index.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp528_plan_list_cursor as base
from ha_mcp_engineering.errors import ErrorCode
from ha_mcp_engineering.governance.service import MAX_PLAN_PROJECTION_FAILURES

FAILED = {
    "synthetic_failure_a": ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
    "synthetic_failure_b": ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
}


class ProjectionFailuresOnceTests(base.PlanListHarness):
    def failing_service(self):
        service = self.service()
        service._ensure_projection_index_current()
        service._projection_failure_index.update(FAILED)
        return service

    def test_the_first_page_lists_the_failures(self):
        page = self.failing_service().list_plans(limit=3)
        self.assertEqual(len(page["projection_failures"]), len(FAILED))
        self.assertEqual(page["projection_failure_count"], len(FAILED))
        self.assertTrue(page["partial"])
        self.assertIs(page["projection_failures_listed_on_this_page"], True)

    def test_a_later_page_does_not_repeat_the_rows_but_keeps_the_count(self):
        pages = self.walk(self.failing_service(), limit=3)
        self.assertGreater(len(pages), 1)
        for later in pages[1:]:
            with self.subTest(returned=later["returned"]):
                self.assertEqual(later["projection_failures"], [])
                self.assertIs(later["projection_failures_listed_on_this_page"], False)
                self.assertEqual(later["projection_failure_count"], len(FAILED))
                self.assertTrue(later["partial"])
                self.assertFalse(later["projection_failures_truncated"])

    def test_the_rows_across_the_walk_are_the_failures_exactly_once(self):
        pages = self.walk(self.failing_service(), limit=3)
        rows = [row for page in pages for row in page["projection_failures"]]
        self.assertEqual(len(rows), len(FAILED))
        self.assertEqual({row["error_code"] for row in rows}, {ErrorCode.APPROVAL_AUTHORITY_MISMATCH.value})

    def test_a_single_page_result_lists_them(self):
        page = self.failing_service().list_plans(limit=100)
        self.assertFalse(page["has_more"])
        self.assertEqual(len(page["projection_failures"]), len(FAILED))
        self.assertIs(page["projection_failures_listed_on_this_page"], True)

    def test_a_truncated_list_says_so_on_the_first_page_only(self):
        # More failures than the cap: the first page lists the capped rows and
        # says the list is cut; a later page lists none and does not claim a cut.
        service = self.service()
        service._ensure_projection_index_current()
        count = MAX_PLAN_PROJECTION_FAILURES + 5
        service._projection_failure_index.update(
            {f"synthetic_failure_{i:03d}": ErrorCode.APPROVAL_AUTHORITY_MISMATCH for i in range(count)}
        )
        pages = self.walk(service, limit=3)
        self.assertEqual(len(pages[0]["projection_failures"]), MAX_PLAN_PROJECTION_FAILURES)
        self.assertIs(pages[0]["projection_failures_truncated"], True)
        for later in pages[1:]:
            self.assertEqual(later["projection_failures"], [])
            self.assertIs(later["projection_failures_truncated"], False)
            self.assertEqual(later["projection_failure_count"], count)

    def test_a_walk_without_failures_is_unchanged(self):
        # Guard (green today for the existing keys): no failure, no rows, not partial.
        for page in self.walk(self.service(), limit=3):
            self.assertEqual(page["projection_failures"], [])
            self.assertEqual(page["projection_failure_count"], 0)
            self.assertFalse(page["partial"])

    def test_the_contract_text_states_the_list_cap(self):
        # Cursor r1 HAMCP633-R1-DOC-01: the written bound is the code's bound.
        from pathlib import Path
        text = (Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"
                / "OBSERVABILITY.md").read_text(encoding="utf-8")
        start = text.index("`list_change_plans` lists projection failures once (HAMCP-633)")
        section = text[start:text.index("\n## ", start + 1)]
        self.assertIn(f"more than {MAX_PLAN_PROJECTION_FAILURES} plans fail", section)
        self.assertNotIn("more than eight plans fail", section)


if __name__ == "__main__":
    unittest.main()
