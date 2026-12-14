"""HAMCP-528: the PC-1 cursor of ``list_change_plans``.

``ChangeGovernanceService.list_plans`` pages the navigation index's
candidates for the status filter. The cursor is checked before the store is
read and the candidate set after it. Every plan is a synthetic terminal
fixture.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.service import ChangeGovernanceService  # noqa: E402
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CURSOR_TTL_SECONDS, CursorCodec  # noqa: E402
from tests.test_beta26_plan_store_scaling import _write_terminal_history  # noqa: E402
from tests.test_governance import CURRENT, Clock, FakeGateway  # noqa: E402


PAGE_KEYS = ("count", "plans", "projection_failures", "projection_failures_listed_on_this_page",
             "projection_failure_count",
             "projection_failures_truncated", "partial",
             # HAMCP-738 D1a: additive.
             "projection_index",
             "returned", "total", "has_more",
             "next_cursor", "page_limit_reason")
# Every walk loop is bounded so a broken cursor fails the test instead of hanging it.
MAX_WALK_PAGES = 1000


class PlanListHarness(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "plans"
        _write_terminal_history(self.root, 8)

    def service(self):
        return ChangeGovernanceService(
            ChangePlanRepository(self.root), FakeGateway({"synthetic_automation": CURRENT}), now=Clock())

    def walk(self, service, **arguments):
        page = service.list_plans(**arguments)
        pages = [page]
        while page["has_more"]:
            self.assertLess(len(pages), MAX_WALK_PAGES, "the walk did not end")
            page = service.list_plans(**arguments, cursor=page["next_cursor"])
            pages.append(page)
        return pages

    def refused(self, service, code, reason, **arguments):
        with patch.object(service.repository, "navigation_plan_ids",
                          wraps=service.repository.navigation_plan_ids) as read:
            with self.assertRaises(GovernanceError) as caught:
                service.list_plans(**arguments)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.details["reason"], reason)
        return read.call_count


class PlanListWalkTests(PlanListHarness):
    def test_a_walk_lists_every_plan_once_in_index_order(self):
        service = self.service()
        whole = service.list_plans(limit=100)
        self.assertEqual((whole["total"], whole["has_more"]), (8, False))
        for status in ("", "applied"):
            with self.subTest(status=status):
                pages = self.walk(service, status=status, limit=3)
                self.assertEqual([page["returned"] for page in pages], [3, 3, 2])
                self.assertEqual(
                    [plan["plan_id"] for page in pages for plan in page["plans"]],
                    [plan["plan_id"] for plan in whole["plans"]])
                self.assertEqual([page["page_limit_reason"] for page in pages], ["limit", "limit", None])
                self.assertTrue(all(page["total"] == 8 for page in pages))

    def test_the_reply_keeps_its_keys_and_adds_the_page_keys(self):
        page = self.service().list_plans(limit=3)
        self.assertEqual(tuple(page), PAGE_KEYS)
        self.assertEqual(page["count"], page["returned"])

    def test_a_status_with_no_plans_is_an_empty_last_page(self):
        page = self.service().list_plans(status="pending_approval", limit=3)
        self.assertEqual((page["plans"], page["total"], page["has_more"]), ([], 0, False))
        self.assertIsNone(page["next_cursor"])

    def test_the_byte_budget_moves_plans_to_the_next_page(self):
        service = self.service()
        whole = service.list_plans(limit=100)
        row = len(json.dumps(whole["plans"][0], separators=(",", ":")))
        budget = len(json.dumps(service.list_plans(limit=1), separators=(",", ":"))) + 2 * row + 400
        pages = self.walk(service, limit=100, page_budget_chars=budget)
        self.assertGreater(len(pages), 1)
        self.assertEqual(pages[0]["page_limit_reason"], "response_size_limit")
        for page in pages:
            self.assertLessEqual(len(json.dumps(page, separators=(",", ":"))), budget)
        self.assertEqual([plan["plan_id"] for page in pages for plan in page["plans"]],
                         [plan["plan_id"] for plan in whole["plans"]])

    def test_the_served_tool_passes_cursor_and_budget(self):
        from ha_mcp_engineering.tools import governance as tools

        calls = []

        class Recorder:
            # HAMCP-738 D1a: the tool awaits the page built in slices.
            async def async_list_plans(self, **arguments):
                calls.append(arguments)
                return {"count": 0, "plans": []}

        with patch.object(tools.GOVERNANCE, "require", lambda: Recorder()):
            import asyncio
            asyncio.run(tools.list_change_plans(status="applied", limit=4, cursor="SyntheticCursor"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["cursor"], "SyntheticCursor")
        self.assertEqual((calls[0]["status"], calls[0]["limit"]), ("applied", 4))
        self.assertEqual(calls[0]["page_budget_chars"],
                         tools.SETTINGS.response_size_limit - paging.ENVELOPE_RESERVE_CHARS)


class PlanListRefusalTests(PlanListHarness):
    def test_damaged_foreign_and_over_length_cursors_refuse_before_the_store_read(self):
        service = self.service()
        good = service.list_plans(limit=3)["next_cursor"]
        body, signature = good.split(".")
        foreign = CursorCodec("list_dashboards").encode(
            {"v": paging.CURSOR_VERSION, "q": "0" * 32, "o": 2, "s": "0" * 32})
        for name, cursor in (
            ("bit flip", body[:-1] + ("A" if body[-1] != "A" else "B") + "." + signature),
            ("signature swap", body + "." + signature[::-1]),
            ("foreign feature", foreign),
            ("over length", "a" * (paging.MAX_CURSOR_CHARS + 1)),
            ("wrong type", 7),
            ("garbage", "SyntheticBogusCursorText.SyntheticSignature"),
        ):
            with self.subTest(case=name):
                reads = self.refused(service, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                                     limit=3, cursor=cursor)
                self.assertEqual(reads, 0)

    def test_a_changed_status_filter_refuses_the_cursor(self):
        service = self.service()
        cursor = service.list_plans(limit=3)["next_cursor"]
        reads = self.refused(service, ErrorCode.INVALID_CURSOR, "query_mismatch",
                             status="applied", limit=3, cursor=cursor)
        self.assertEqual(reads, 0)

    def test_an_expired_cursor_is_stale_before_the_store_read(self):
        service = self.service()
        cursor = service.list_plans(limit=3)["next_cursor"]
        codec = service_module.PLAN_LIST_CURSORS
        later = codec._clock() + CURSOR_TTL_SECONDS + 5
        with patch.object(codec, "_clock", lambda: later):
            reads = self.refused(service, ErrorCode.STALE_CURSOR, "cursor_expired", limit=3, cursor=cursor)
        self.assertEqual(reads, 0)

    def test_a_restart_key_refuses_the_cursor(self):
        service = self.service()
        cursor = service.list_plans(limit=3)["next_cursor"]
        with patch.object(service_module, "PLAN_LIST_CURSORS", CursorCodec("list_change_plans")):
            self.refused(service, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid",
                         limit=3, cursor=cursor)

    def test_a_changed_plan_set_is_stale_after_the_store_read(self):
        cursor = self.service().list_plans(limit=3)["next_cursor"]
        _write_terminal_history(self.root, 9)
        reads = self.refused(self.service(), ErrorCode.STALE_CURSOR, "list_continuity_broken",
                             limit=3, cursor=cursor)
        self.assertEqual(reads, 1)
        (self.root / f"{9:032x}.json").unlink()
        (self.root / f"{8:032x}.json").unlink()
        self.refused(self.service(), ErrorCode.STALE_CURSOR, "list_continuity_broken",
                     limit=3, cursor=cursor)


if __name__ == "__main__":
    unittest.main()
