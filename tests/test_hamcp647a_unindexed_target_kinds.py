"""HAMCP-647a: change_impact_analysis never claims complete coverage while
device, area, label and floor targets are not read.

An automation that acts through ``area_id``, ``device_id``, ``label_id`` or
``floor_id`` can reach the target entity without any entity reference, so an
empty finding list is not proof of no impact. HAMCP-619 (2.18) reads those
targets into the required ``target_kinds`` row. An index build with no target
read still leaves that row required and not complete, so the final assessment
can only be incomplete. The pins changed by HAMCP-619 carry a one-line reason.
"""

import asyncio
from dataclasses import replace
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.impact.provider import DirectHaImpactProvider  # noqa: E402
from ha_mcp_engineering.impact.rules import (  # noqa: E402
    evaluate_impact_rules,
    final_assessment,
)
from tests import test_change_impact_analysis as base  # noqa: E402

REPLACEMENT = base.REPLACEMENT
TARGET = base.TARGET

# Pin changed (HAMCP-619): the row is renamed from unindexed_target_kinds because
# the targets are now read; this harness builds no target read.
ROW = "target_kinds"
KINDS = ("device", "area", "label", "floor")
SOURCE_SETS = (
    ["automation", "blueprint"],
    ["automation"],
    ["automation", "blueprint", "script", "scene", "group", "template", "dashboard"],
)


class TargetKindCoverageTests(unittest.IsolatedAsyncioTestCase):
    harness = base.DirectProviderTests("snapshot")

    async def collect(self, *, source_types, operation="remove_entity", dynamic=False,
                      replacement=None, destination_exists=False, duplicates=1):
        snapshot = self.harness.snapshot(duplicate_count=duplicates, dynamic=dynamic)
        provider = DirectHaImpactProvider(
            base.DirectProviderTests.Index(snapshot),
            base.DirectProviderTests.Rest(destination_exists=destination_exists),
            base.DirectProviderTests.WebSocket(),
        )
        return await provider.collect(
            {
                "entity_id": TARGET,
                "operation": operation,
                "replacement_entity_id": replacement,
                "include_indirect": True,
                "max_depth": 2,
                "source_types": source_types,
                "detail_level": "evidence",
                "limit": 20,
                "refresh_index": False,
                "analysis_timestamp": "2026-07-14T12:00:00Z",
            }
        )

    def item(self, bundle):
        items = [entry for entry in bundle.coverage if entry.source_type == ROW]
        self.assertEqual(len(items), 1, [entry.source_type for entry in bundle.coverage])
        return items[0]

    async def test_unread_target_kinds_are_a_required_unavailable_source(self):
        for sources in SOURCE_SETS:
            with self.subTest(sources=sources):
                bundle = await self.collect(source_types=sources, duplicates=0)
                entry = self.item(bundle)
                # Pin changed (HAMCP-619): not_supported became unavailable, since the
                # source exists now and only this index build did not read it.
                self.assertEqual(entry.completeness, "unavailable")
                self.assertTrue(entry.required_for_assessment)
                self.assertFalse(entry.assessment_complete)
                public = entry.public()
                self.assertFalse(public["assessment_complete"])
                text = " ".join(public["warnings"]).lower()
                for kind in KINDS:
                    self.assertIn(kind, text)

    async def test_complete_coverage_cannot_be_claimed_with_no_findings(self):
        for sources in SOURCE_SETS:
            with self.subTest(sources=sources):
                bundle = await self.collect(source_types=sources, duplicates=0)
                self.assertEqual(bundle.direct_dependencies, [])
                self.assertFalse(bundle.required_coverage_complete)
                self.assertTrue(bundle.source_partial)
                self.assertNotEqual(
                    final_assessment(evaluate_impact_rules(bundle), bundle),
                    "no_known_impacts_with_complete_coverage",
                )

    async def test_no_findings_with_every_indexed_source_complete_is_incomplete(self):
        bundle = await self.collect(source_types=["automation", "blueprint"], duplicates=0)
        # Pin changed (HAMCP-619): the filter names the renamed row.
        others = [entry for entry in bundle.coverage
                  if entry.source_type != ROW and entry.required_for_assessment]
        self.assertTrue(others)
        self.assertTrue(all(entry.assessment_complete for entry in others),
                        [(e.source_type, e.completeness) for e in others])
        # The harness world also yields area, device and System Log context
        # findings; keep only the coverage evidence so that no dependency or
        # context finding is left to decide the assessment.
        bare = replace(bundle, system_log_entries=[], evidence={
            key: value for key, value in bundle.evidence.items()
            if value.evidence_kind == "source_coverage_incomplete"})
        self.assertEqual(
            final_assessment(evaluate_impact_rules(bare), bare),
            "no_known_impacts_with_incomplete_coverage",
        )

    async def test_findings_and_blocking_precedence_are_unchanged(self):
        found = await self.collect(source_types=["automation", "blueprint"], duplicates=2)
        self.assertEqual(final_assessment(evaluate_impact_rules(found), found), "review_required")
        blocked = await self.collect(
            source_types=["automation", "blueprint"], operation="rename_entity",
            replacement=REPLACEMENT, destination_exists=True, duplicates=0,
        )
        self.assertEqual(final_assessment(evaluate_impact_rules(blocked), blocked),
                         "blocking_impacts_found")

    async def test_incomplete_coverage_is_disclosed_as_a_coverage_finding(self):
        bundle = await self.collect(source_types=["automation", "blueprint"], duplicates=0)
        rule_ids = {item.rule_id for item in evaluate_impact_rules(bundle)}
        self.assertIn("source_coverage_incomplete", rule_ids)


if __name__ == "__main__":
    unittest.main()
