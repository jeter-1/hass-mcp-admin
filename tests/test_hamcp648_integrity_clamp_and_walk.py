"""HAMCP-648: integrity page clamp reasons and the result's own walk guidance.

LOCAL ONLY until Builder C's HAMCP-642 settles integrity/ ownership. Every
fixture is synthetic.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.integrity import service as integrity_service  # noqa: E402
from ha_mcp_engineering.integrity.service import MAX_PAGE_LIMIT, _effective_limit  # noqa: E402

from tests import test_configuration_integrity_analysis as fixtures  # noqa: E402
from tests.test_hamcp473_integrity_paging import make_service, read  # noqa: E402


class ClampReasonTests(unittest.TestCase):
    def test_every_clamp_names_a_reason_with_shipped_caps(self):
        # Green guard: with the shipped caps every clamp already has a reason.
        for level, cap in integrity_service.DETAIL_RESULT_CAPS.items():
            for requested in range(1, MAX_PAGE_LIMIT + 1):
                with self.subTest(level=level, requested=requested):
                    effective, reason = _effective_limit(requested, level)
                    self.assertEqual(reason is not None, effective != requested)

    def test_no_detail_cap_can_exceed_the_maximum_page_limit(self):
        # The maximum-page-limit clamp is unreachable: validation rejects a
        # limit above MAX_PAGE_LIMIT and every cap is at or below it. Raising
        # a cap above it would make that clamp reachable with no reason
        # named, so this guard fails first.
        for level, cap in integrity_service.DETAIL_RESULT_CAPS.items():
            with self.subTest(level=level):
                self.assertLessEqual(cap, MAX_PAGE_LIMIT)


class WalkGuidanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_partial_page_says_how_to_walk_the_rest(self):
        service, _provider = make_service()
        _raw, response = await read(service, detail_level="standard", limit=20)
        pagination = response["data"]["pagination"]
        self.assertTrue(pagination["has_more"])
        guidance = pagination.get("how_to_walk")
        self.assertIsInstance(guidance, dict)
        # The cursor is bound to the query's detail level, so the hint keeps it.
        self.assertEqual(guidance.get("detail_level"), "standard")
        self.assertEqual(guidance.get("limit"),
                         integrity_service.DETAIL_RESULT_CAPS["standard"])
        self.assertEqual(guidance.get("follow"), "next_cursor")

    async def test_following_the_hint_with_the_cursor_continues_the_walk(self):
        # R1: the triple on a page must work with that page's own cursor, for
        # every detail level, and advance the offset without a stale cursor.
        for level in ("summary", "standard", "evidence", "compact"):
            with self.subTest(level=level):
                service, _provider = make_service()
                _raw, first = await read(service, detail_level=level, limit=5)
                page = first["data"]["pagination"]
                self.assertTrue(page["has_more"])
                hint = page["how_to_walk"]
                self.assertEqual(hint["detail_level"], level)
                _raw, second = await read(
                    service, cursor=page["next_cursor"],
                    detail_level=hint["detail_level"], limit=hint["limit"])
                self.assertTrue(second["success"], second)
                self.assertNotEqual(second.get("error_code"), "stale_cursor")
                # The hint's limit is the level's full page; a response budget
                # may shorten a page, never lengthen it.
                self.assertLessEqual(second["data"]["pagination"]["effective_limit"],
                                     hint["limit"])
                self.assertTrue(second["data"]["findings"])
                self.assertFalse(
                    first["data"]["findings"][-1] in second["data"]["findings"])

    async def test_a_final_page_carries_no_walk_guidance(self):
        service, _provider = make_service()
        cursor = ""
        for _ in range(200):
            _raw, response = await read(service, cursor=cursor)
            pagination = response["data"]["pagination"]
            cursor = pagination["next_cursor"]
            if cursor is None:
                self.assertFalse(pagination["has_more"])
                self.assertIsNone(pagination.get("how_to_walk"))
                return
        self.fail("The walk did not terminate")


REPEATED_ANALYSIS_KEYS = (
    "source_coverage_matrix", "explicit_limitations", "counter_semantics",
    "index_and_cache_provenance", "dynamic_reference_summary", "findings_by_type",
    "timing_details",
)


def orphan_service(count=1045):
    registry = {f"sensor.orphan_{i}": {"platform": "demo", "disabled_by": None}
                for i in range(count)}
    return make_service(fixtures.bundle(registry=registry))


class ContinuationEnvelopeTests(unittest.IsolatedAsyncioTestCase):
    """Architect ruling (2026-12-08, relayed): a page read with a cursor carries
    a short envelope (totals, cursor, how_to_walk, no repeated analysis
    metadata), so a compact page holds about 90 findings, with no new input
    value. The first page keeps the full envelope."""

    async def pages(self, service):
        _raw, first = await read(service, include_orphan_candidates=True)
        cursor = first["data"]["pagination"]["next_cursor"]
        raw, second = await read(service, include_orphan_candidates=True, cursor=cursor)
        return first, second, raw

    async def test_the_first_page_keeps_the_full_envelope(self):
        # Green guard: nothing is removed from the page without a cursor.
        service, _ = orphan_service()
        first, _second, _raw = await self.pages(service)
        for key in REPEATED_ANALYSIS_KEYS:
            with self.subTest(key=key):
                self.assertIn(key, first["data"])
        self.assertTrue(first["metadata"])

    async def test_a_continuation_page_repeats_no_analysis_metadata(self):
        service, _ = orphan_service()
        _first, second, _raw = await self.pages(service)
        for key in REPEATED_ANALYSIS_KEYS:
            with self.subTest(key=key):
                self.assertNotIn(key, second["data"])
        self.assertLessEqual(len(json.dumps(second.get("metadata") or {})), 600)

    async def test_a_continuation_page_keeps_totals_cursor_and_walk_guidance(self):
        service, _ = orphan_service()
        first, second, _raw = await self.pages(service)
        data = second["data"]
        self.assertEqual(data["finding_count"], first["data"]["finding_count"])
        self.assertEqual(data["result_status"], "partial")
        pagination = data["pagination"]
        self.assertEqual(pagination["total"], 1045)
        self.assertTrue(pagination["next_cursor"])
        self.assertEqual(pagination["how_to_walk"]["follow"], "next_cursor")
        # The reader is told where the analysis metadata went.
        self.assertEqual(data.get("envelope"), "continuation")
        # The has_more warning alone would satisfy a bare truthiness check.
        self.assertIn(integrity_service.CONTINUATION_WARNING, second["warnings"])
        self.assertNotIn(integrity_service.CONTINUATION_WARNING, first["warnings"])

    async def test_a_compact_continuation_page_holds_at_least_75_findings(self):
        # Predicted 81 on this fixture by stripping the repeated keys from a
        # measured page (274 characters per finding); 50 today.
        service, _ = orphan_service()
        _first, second, raw = await self.pages(service)
        self.assertGreaterEqual(second["data"]["pagination"]["returned"], 75)
        self.assertLessEqual(len(raw.encode("utf-8")), integrity_service.COMPACT_PAGE_BUDGET_CHARS)

    async def test_every_finding_is_still_delivered_once_across_the_walk(self):
        service, _ = orphan_service()
        cursor, ids = "", []
        for _ in range(100):
            _raw, response = await read(service, include_orphan_candidates=True, cursor=cursor)
            ids += [item["finding_id"] for item in response["data"]["findings"]]
            cursor = response["data"]["pagination"]["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len(ids), 1045)
        self.assertEqual(len(set(ids)), 1045)


if __name__ == "__main__":
    unittest.main()
