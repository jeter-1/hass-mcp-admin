"""HAMCP-648: integrity page clamp reasons and the result's own walk guidance.

LOCAL ONLY until Builder C's HAMCP-642 settles integrity/ ownership. Every
fixture is synthetic.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.integrity import service as integrity_service  # noqa: E402
from ha_mcp_engineering.integrity.service import MAX_PAGE_LIMIT, _effective_limit  # noqa: E402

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
        self.assertEqual(guidance.get("detail_level"), "compact")
        self.assertEqual(guidance.get("limit"), MAX_PAGE_LIMIT)
        self.assertEqual(guidance.get("follow"), "next_cursor")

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


if __name__ == "__main__":
    unittest.main()
