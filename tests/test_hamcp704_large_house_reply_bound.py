"""HAMCP-704: analysis replies on a large house stay within the reply ceiling.

The ceiling is ``SETTINGS.response_size_limit`` (60,000 characters by
default). Every reply of a full cursor walk must be no larger than the
ceiling, and nothing may be cut without a stated reason: a page is either
complete, or shorter than the limit asked for with a stated clamp reason, or
refused with a typed reason when even one row cannot fit. A walk must deliver
every row exactly once.

All values are synthetic. The house is large enough that the ceiling, not
only the detail level's cap, shortens pages: a cap-sized summary, standard or
compact page, and the first evidence page, do not fit. An evidence
continuation page at its cap of 20 does fit, and states the detail cap as its
clamp reason. These tests cover
configuration_integrity_analysis; handoff_generation's walk lands with its
HAMCP-704 runtime fix.
"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.integrity.service import ConfigurationIntegrityAnalysisService  # noqa: E402
from ha_mcp_engineering.tools import analysis  # noqa: E402
from tests import test_configuration_integrity_analysis as integrity_fixtures  # noqa: E402

LIMIT = 60_000
SMALL_LIMIT = 20_000
# Too small for the reply envelope and one row together.
TINY_LIMIT = 1_500
INTEGRITY_FINDINGS = 240


# -- integrity ---------------------------------------------------------------

def integrity_service(count=INTEGRITY_FINDINGS):
    refs = []
    for i in range(count):
        ref = integrity_fixtures.reference(
            f"sensor.synthetic_large_{i}",
            source_id=f"synthetic_large_{i}_" + "s" * 60,
            path="$.condition" + ".synthetic_nested" * 12 + f"[{i}].entity_id",
        )
        ref["source_name"] = "Synthetic large source " + "n" * 120
        ref["evidence_summary"] = "Synthetic evidence " + "e" * 240
        ref["excerpt"] = "Synthetic excerpt " + "x" * 240
        refs.append(ref)
    provider = integrity_fixtures.FakeProvider(integrity_fixtures.bundle(references=refs))
    service = ConfigurationIntegrityAnalysisService(
        provider, clock=lambda: integrity_fixtures.ANALYSIS_TIME,
        cursor_key=b"synthetic-hamcp704-reply-key-000",
    )
    return service, provider


async def integrity_reply(service, *, budget, **arguments):
    arguments = {"source_types": list(integrity_fixtures.SOURCE_TYPES),
                 "finding_types": ["missing_entity_reference"],
                 "include_orphan_candidates": False, "refresh_index": False,
                 "detail_level": "standard", "limit": 100, "cursor": "", **arguments}
    with patch.object(analysis, "CONFIGURATION_INTEGRITY_ANALYSIS", SimpleNamespace(require=lambda: service)), \
            patch.object(analysis, "SETTINGS", SimpleNamespace(response_size_limit=budget)):
        raw = await analysis.configuration_integrity_analysis(**arguments)
    return raw, json.loads(raw)


class ReplyBound(unittest.IsolatedAsyncioTestCase):
    def assert_within(self, raw, budget):
        self.assertLessEqual(len(raw), budget)
        self.assertLessEqual(len(raw.encode("utf-8")), budget)

    def assert_page_states_its_size(self, reply, rows_key, label):
        """A page is whole, or says why it holds fewer rows than were asked for."""
        self.assertTrue(reply["success"], (label, reply.get("error_code"), reply.get("details")))
        # A reply the general trimmer cut is not a page the cursor can trust.
        self.assertNotIn("response_completeness", reply, label)
        data = reply["data"]
        pagination = data["pagination"]
        self.assertEqual(pagination["returned"], len(data[rows_key]), label)
        self.assertEqual(bool(pagination["next_cursor"]), pagination["has_more"], label)
        if pagination["has_more"]:
            self.assertGreater(len(data[rows_key]), 0, label)
            if len(data[rows_key]) < pagination["requested_limit"]:
                self.assertTrue(pagination["clamped"], label)
                self.assertTrue(pagination["clamp_reason"], label)


class IntegrityLargeHouseTests(ReplyBound):
    async def walk(self, *, budget, detail_level):
        service, provider = integrity_service()
        cursor, ids, pages = "", [], 0
        for _ in range(INTEGRITY_FINDINGS + 1):
            raw, reply = await integrity_reply(
                service, budget=budget, detail_level=detail_level, cursor=cursor)
            label = (detail_level, budget, pages)
            self.assert_within(raw, budget)
            self.assert_page_states_its_size(reply, "findings", label)
            ids.extend(row["finding_id"] for row in reply["data"]["findings"])
            pages += 1
            cursor = reply["data"]["pagination"]["next_cursor"]
            if not cursor:
                break
        else:
            self.fail("the walk did not end")
        self.assertEqual(len(ids), INTEGRITY_FINDINGS, (detail_level, budget))
        self.assertEqual(len(set(ids)), INTEGRITY_FINDINGS, "a finding was delivered twice")
        self.assertEqual(len(provider.calls), 1)
        return pages

    async def test_every_detail_level_walks_whole_under_the_default_ceiling(self):
        for detail_level in ("summary", "standard", "evidence", "compact"):
            with self.subTest(detail_level=detail_level):
                self.assertGreater(await self.walk(budget=LIMIT, detail_level=detail_level), 1)

    async def test_every_detail_level_walks_whole_under_a_small_ceiling(self):
        for detail_level in ("summary", "standard", "evidence", "compact"):
            with self.subTest(detail_level=detail_level):
                await self.walk(budget=SMALL_LIMIT, detail_level=detail_level)

    async def test_a_budget_shortened_page_states_the_ceiling(self):
        service, _provider = integrity_service()
        raw, reply = await integrity_reply(service, budget=SMALL_LIMIT, detail_level="standard", limit=30)
        self.assert_within(raw, SMALL_LIMIT)
        pagination = reply["data"]["pagination"]
        self.assertLess(pagination["returned"], 30)
        self.assertEqual(pagination["clamp_reason"], "response_size_limit")

    async def test_a_row_that_cannot_fit_is_refused_with_a_typed_reason(self):
        service, _provider = integrity_service()
        raw, reply = await integrity_reply(service, budget=TINY_LIMIT, detail_level="standard", limit=1)
        self.assert_within(raw, TINY_LIMIT)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "analysis_unavailable")
        self.assertEqual(reply["details"].get("reason"), "complete_page_exceeds_response_budget")


if __name__ == "__main__":
    unittest.main()
