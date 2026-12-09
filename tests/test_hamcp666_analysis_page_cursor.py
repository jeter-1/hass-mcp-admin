"""HAMCP-666: an analysis page's cursor advances past rows it did not deliver.

The response trimmer (``SuccessResponse.to_json``) drops whole rows from the
largest list when a reply is over the response bound, but it never corrects the
cursor or ``pagination.returned``. A page that was trimmed therefore reported
more rows than it delivered, and the next page started after the missing ones:
those findings were never shown. Dependency and impact now fit the page to the
response budget before they issue a cursor. These tests drive the real tools at
the real 60,000-character limit.
"""
import asyncio
import dataclasses
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.impact.service import ChangeImpactAnalysisService  # noqa: E402
from ha_mcp_engineering.tools import analysis  # noqa: E402
from tests import test_change_impact_analysis as impact_fixtures  # noqa: E402
from tests import test_entity_dependency_analysis as dependency_fixtures  # noqa: E402
from tests.test_rc6_integrity_response_budget import IntegrityResponseBudgetTests  # noqa: E402

LIMIT = 60000
# HA Admin's beta.19 case: entity_dependency_analysis, standard detail, a garage
# cover. 98 rows were delivered, ``returned`` said 100 and the cursor was at 100.
DEPENDENCY_ROWS = 120
DEPENDENCY_PAD = 300
IMPACT_ROWS = 60
IMPACT_PAD = 100
# The remove_entity rules give each referencing object two findings.
FINDINGS_PER_OBJECT = 2
IMPACT_FINDINGS = IMPACT_ROWS * FINDINGS_PER_OBJECT


def dependency_service(rows=DEPENDENCY_ROWS, pad=DEPENDENCY_PAD, response_limit=LIMIT):
    items = []
    for i in range(rows):
        item = dependency_fixtures.finding(
            relation="condition",
            path="$.condition[%d].entity_id" % i + "x" * pad,
            source_id="a-%03d" % i,
        )
        items.append(dataclasses.replace(item, source_name="N" * pad))
    provider = dependency_fixtures.FakeProvider(dependency_fixtures.scan(items))
    index = DependencyIndex(provider, ttl_seconds=300)
    return EntityDependencyAnalysisService(index, response_limit=response_limit)


def impact_service(rows=IMPACT_ROWS, pad=IMPACT_PAD, response_limit=LIMIT):
    references, direct = {}, []
    for i in range(rows):
        reference = "ev-%03d" % i
        object_id = "automation.c_%03d_" % i + "x" * pad
        references[reference] = impact_fixtures.evidence(
            reference, source_id="s-%03d" % i, object_id=object_id, summary="S" * 200)
        direct.append(impact_fixtures.dependency(
            reference, source_id="s-%03d" % i, object_id=object_id))
    provider = impact_fixtures.FakeProvider(
        impact_fixtures.bundle(direct=direct, references=references))
    return ChangeImpactAnalysisService(
        provider, clock=lambda: impact_fixtures.ANALYSIS_INSTANT,
        cursor_key=b"beta15-test-cursor-key-32-bytes!", response_limit=response_limit)


class Tools:
    """The real tool wrappers, at the real response bound."""

    @staticmethod
    async def dependency(service, **arguments):
        with patch.object(analysis, "DEPENDENCY_ANALYSIS", SimpleNamespace(require=lambda: service)), \
                patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=LIMIT)):
            raw = await analysis.entity_dependency_analysis(
                entity_id=dependency_fixtures.TARGET, **arguments)
        return Tools.parse(raw)

    @staticmethod
    async def impact(service, **arguments):
        with patch.object(analysis, "CHANGE_IMPACT_ANALYSIS", SimpleNamespace(require=lambda: service)), \
                patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=LIMIT)):
            raw = await analysis.change_impact_analysis(
                entity_id=impact_fixtures.TARGET, operation="remove_entity",
                source_types=["automation", "blueprint"], **arguments)
        return Tools.parse(raw)

    @staticmethod
    def parse(raw):
        assert len(raw) <= LIMIT, len(raw)
        return json.loads(raw)


def finding_key(kind, row):
    return row["finding_id"] if kind == "impact" else row["evidence_id"]


class PageCursorTests(unittest.IsolatedAsyncioTestCase):
    async def walk(self, kind, service, **arguments):
        """Every page of one query, following ``next_cursor`` to the end."""
        call = Tools.impact if kind == "impact" else Tools.dependency
        pages, cursor = [], ""
        for _ in range(200):
            reply = await call(service, cursor=cursor, **arguments)
            self.assertTrue(reply["success"], reply)
            self.assertFalse(reply.get("response_completeness", {}).get("truncated"), reply.get("response_completeness"))
            data = reply["data"]
            pages.append(data)
            cursor = data["pagination"]["next_cursor"]
            if not cursor:
                return pages
        self.fail("the walk did not end")

    def keys(self, kind, pages):
        return [finding_key(kind, row) for page in pages for row in page["findings"]]

    def assert_every_page_is_honest(self, kind, pages):
        for number, page in enumerate(pages):
            pagination = page["pagination"]
            self.assertEqual(pagination["returned"], len(page["findings"]), (kind, number))
            self.assertEqual(bool(pagination["next_cursor"]), pagination["has_more"], (kind, number))
            self.assertGreater(len(page["findings"]), 0, (kind, number))

    # -- the defect, per service, at the real limit ---------------------------

    async def test_dependency_trimmed_page_resumes_at_first_undelivered_row(self):
        service = dependency_service()
        pages = await self.walk("dependency", service, detail_level="standard", limit=100)
        self.assertGreater(len(pages), 1)
        # The first page was budget-trimmed: it holds fewer rows than the cap.
        self.assertLess(len(pages[0]["findings"]), 100)
        self.assert_every_page_is_honest("dependency", pages)
        keys = self.keys("dependency", pages)
        self.assertEqual(len(keys), DEPENDENCY_ROWS)
        self.assertEqual(len(set(keys)), len(keys), "a row was delivered twice")

    async def test_dependency_pages_equal_the_summary_detail_set(self):
        standard = await self.walk("dependency", dependency_service(), detail_level="standard", limit=100)
        summary = await self.walk("dependency", dependency_service(), detail_level="summary", limit=100)
        self.assertEqual(
            sorted(self.keys("dependency", standard)), sorted(self.keys("dependency", summary)))
        self.assertEqual(len(self.keys("dependency", summary)), DEPENDENCY_ROWS)

    async def test_dependency_evidence_detail_loses_no_row(self):
        pages = await self.walk("dependency", dependency_service(), detail_level="evidence", limit=100)
        self.assert_every_page_is_honest("dependency", pages)
        self.assertEqual(len(set(self.keys("dependency", pages))), DEPENDENCY_ROWS)

    async def test_impact_trimmed_page_resumes_at_first_undelivered_row(self):
        service = impact_service()
        pages = await self.walk("impact", service, detail_level="standard", limit=100)
        self.assertGreater(len(pages), 1)
        self.assertLess(len(pages[0]["findings"]), 30)
        self.assert_every_page_is_honest("impact", pages)
        keys = self.keys("impact", pages)
        self.assertEqual(len(keys), IMPACT_FINDINGS)
        self.assertEqual(len(set(keys)), len(keys), "a row was delivered twice")
        self.assertEqual(pages[0]["finding_count"], IMPACT_FINDINGS)

    async def test_impact_pages_equal_the_summary_detail_set(self):
        standard = await self.walk("impact", impact_service(), detail_level="standard", limit=100)
        summary = await self.walk("impact", impact_service(), detail_level="summary", limit=100)
        self.assertEqual(
            sorted(self.keys("impact", standard)), sorted(self.keys("impact", summary)))
        self.assertEqual(len(self.keys("impact", summary)), IMPACT_FINDINGS)

    async def test_impact_evidence_detail_loses_no_row(self):
        pages = await self.walk("impact", impact_service(pad=300), detail_level="evidence", limit=100)
        self.assert_every_page_is_honest("impact", pages)
        self.assertEqual(len(set(self.keys("impact", pages))), IMPACT_FINDINGS)

    async def test_impact_page_lists_belong_to_the_delivered_rows_only(self):
        pages = await self.walk("impact", impact_service(), detail_level="standard", limit=100)
        for page in pages:
            delivered = {row["finding_id"] for row in page["findings"]}
            for group in page["affected_object_groups"]:
                self.assertTrue(delivered.intersection(group["finding_ids"]))
            referenced = {ref for row in page["findings"] for ref in row["evidence_references"]}
            self.assertEqual({row["reference_id"] for row in page["evidence_references"]}, referenced)

    async def test_a_page_that_fits_is_unchanged(self):
        dependency = await Tools.dependency(
            dependency_service(rows=10, pad=10), detail_level="standard", limit=100)
        self.assertEqual(dependency["data"]["pagination"]["returned"], 10)
        self.assertIsNone(dependency["data"]["pagination"]["next_cursor"])
        impact = await Tools.impact(impact_service(rows=5, pad=10), detail_level="standard", limit=100)
        self.assertEqual(impact["data"]["pagination"]["returned"], 5 * FINDINGS_PER_OBJECT)
        self.assertIsNone(impact["data"]["pagination"]["next_cursor"])

    async def test_the_requested_limit_still_applies_below_the_budget(self):
        dependency = await Tools.dependency(
            dependency_service(rows=20, pad=10), detail_level="standard", limit=7)
        self.assertEqual(dependency["data"]["pagination"]["returned"], 7)
        self.assertEqual(len(dependency["data"]["findings"]), 7)
        self.assertTrue(dependency["data"]["pagination"]["next_cursor"])

    # -- refusal: nothing is silently dropped when not even one row fits ------

    async def test_dependency_refuses_when_no_complete_row_fits(self):
        service = dependency_service(rows=3, pad=10, response_limit=5000)
        with self.assertRaises(GovernanceError) as raised:
            await service.analyze(entity_id=dependency_fixtures.TARGET, detail_level="standard", limit=100)
        self.assertEqual(raised.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)
        self.assertEqual(
            raised.exception.details["reason"], "complete_page_exceeds_response_budget")

    async def test_impact_refuses_when_no_complete_row_fits(self):
        service = impact_service(rows=3, pad=10, response_limit=5000)
        with self.assertRaises(GovernanceError) as raised:
            await service.analyze(
                entity_id=impact_fixtures.TARGET, operation="remove_entity",
                detail_level="standard", limit=100)
        self.assertEqual(raised.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)
        self.assertEqual(
            raised.exception.details["reason"], "complete_page_exceeds_response_budget")

    async def test_impact_continuation_refuses_and_keeps_the_cursor_usable(self):
        service = impact_service()
        first = await Tools.impact(service, detail_level="standard", limit=100)
        cursor = first["data"]["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        delivered = len(first["data"]["findings"])
        service.response_limit = 5000
        refused = await Tools.impact(service, detail_level="standard", limit=100, cursor=cursor)
        self.assertFalse(refused["success"], refused)
        self.assertIn("complete_page_exceeds_response_budget", json.dumps(refused))
        service.response_limit = LIMIT
        resumed = await Tools.impact(service, detail_level="standard", limit=100, cursor=cursor)
        self.assertTrue(resumed["success"], resumed)
        every = self.keys("impact", await self.walk("impact", impact_service(), detail_level="standard", limit=100))
        self.assertEqual(finding_key("impact", resumed["data"]["findings"][0]), every[delivered])
        self.assertEqual(resumed["data"]["pagination"]["returned"], len(resumed["data"]["findings"]))

    async def test_impact_snapshot_is_held_until_the_last_page_then_released(self):
        service = impact_service()
        store = service.pagination_snapshots._values
        cursor, held = "", []
        for _ in range(200):
            reply = await Tools.impact(service, detail_level="standard", limit=100, cursor=cursor)
            self.assertTrue(reply["success"], reply)
            cursor = reply["data"]["pagination"]["next_cursor"]
            held.append(len(store))
            if not cursor:
                break
        self.assertGreater(len(held), 1)
        self.assertTrue(all(count == 1 for count in held[:-1]), held)
        self.assertEqual(held[-1], 0, held)

    # -- the service's own fit, apart from the tool wrapper -------------------

    async def test_dependency_service_page_fits_its_budget_by_itself(self):
        for budget in (12000, 20000, 40000):
            service = dependency_service(response_limit=budget)
            output = await service.analyze(
                entity_id=dependency_fixtures.TARGET, detail_level="standard", limit=100)
            size = len(json.dumps(output.data, separators=(",", ":"), default=str))
            self.assertLessEqual(size, budget, budget)
            pagination = output.data["pagination"]
            self.assertEqual(pagination["returned"], len(output.data["findings"]))

    async def test_impact_service_page_fits_its_budget_by_itself(self):
        for budget in (30000, 40000, 50000):
            service = impact_service(response_limit=budget)
            output = await service.analyze(
                entity_id=impact_fixtures.TARGET, operation="remove_entity",
                detail_level="standard", limit=100)
            size = len(json.dumps(output.data, separators=(",", ":"), default=str))
            self.assertLessEqual(size, budget, budget)
            pagination = output.data["pagination"]
            self.assertEqual(pagination["returned"], len(output.data["findings"]))


class CrossToolCursorGuard(unittest.IsolatedAsyncioTestCase):
    """Any analysis tool that hands out a cursor delivered the rows it counted.

    Integrity is included as a regression pin: it was already safe (it renders
    each candidate page through the real wrapper), and this keeps it so.
    """

    async def integrity(self):
        helper = IntegrityResponseBudgetTests("make_service")
        service, _provider = helper.make_service(31)
        return await helper.read(service, limit=100)

    async def first_pages(self):
        return {
            "entity_dependency_analysis": await Tools.dependency(
                dependency_service(), detail_level="standard", limit=100),
            "change_impact_analysis": await Tools.impact(
                impact_service(), detail_level="standard", limit=100),
            "configuration_integrity_analysis": await self.integrity(),
        }

    async def test_returned_equals_the_delivered_array_or_no_cursor(self):
        replies = await self.first_pages()
        for tool, reply in replies.items():
            with self.subTest(tool=tool):
                self.assertTrue(reply["success"], reply)
                self.assertFalse(reply.get("response_completeness", {}).get("truncated"))
                data = reply["data"]
                pagination = data.get("pagination") or {}
                cursor = pagination.get("next_cursor")
                if cursor:
                    self.assertEqual(pagination["returned"], len(data["findings"]))
                    self.assertTrue(pagination.get("has_more"))

    async def test_each_guarded_tool_is_actually_paged_in_this_fixture(self):
        replies = await self.first_pages()
        for tool, reply in replies.items():
            with self.subTest(tool=tool):
                self.assertTrue(reply["data"]["pagination"]["next_cursor"])


if __name__ == "__main__":
    unittest.main()
