"""HAMCP-648: each count says what it counts, with a one-line relationship note.

``entity_dependency_analysis`` and ``change_impact_analysis`` return several
counts that look alike (direct and indirect, finding and unique object). A
``count_notes`` object beside the counts gives each ``*_count`` key one line
naming what it counts and how it relates to a sibling count. The numbers do
not change: the literal-value tests below are the guard. LOCAL ONLY: the
services sit under dependency/ and impact/, which overlap Builder C's 642.
Synthetic fixtures only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_change_impact_analysis as impact  # noqa: E402
from tests import test_entity_dependency_analysis as dependency  # noqa: E402

MAX_NOTE_CHARS = 200


def count_keys(block):
    return sorted(key for key in block if key.endswith("_count") and isinstance(block[key], int))


class CountNoteChecks:
    def check_notes(self, block, notes_holder):
        keys = count_keys(block)
        self.assertTrue(keys, "the fixture returned no counts")
        notes = notes_holder.get("count_notes")
        self.assertIsInstance(notes, dict, "count_notes is missing")
        for key in keys:
            with self.subTest(count=key):
                note = notes.get(key)
                self.assertIsInstance(note, str, f"no note for {key}")
                self.assertTrue(note.strip())
                self.assertNotIn("\n", note)
                self.assertLessEqual(len(note), MAX_NOTE_CHARS)
        self.assertEqual(set(notes) - set(keys), set(), "a note names a count that is not returned")


class DependencyCountNotes(CountNoteChecks, unittest.IsolatedAsyncioTestCase):
    async def analyze(self):
        provider = dependency.FakeProvider(dependency.scan([dependency.finding()]))
        service = dependency.EntityDependencyAnalysisService(
            dependency.DependencyIndex(provider, ttl_seconds=300))
        return await service.analyze(entity_id=dependency.TARGET)

    async def test_every_overview_count_has_a_one_line_note(self):
        result = await self.analyze()
        self.check_notes(result.data["overview"], result.data)

    async def test_the_overview_numbers_are_unchanged(self):
        # Guard: the notes add no number and change none.
        overview = (await self.analyze()).data["overview"]
        self.assertEqual(
            {key: overview[key] for key in count_keys(overview)},
            {"direct_reference_count": 1, "indirect_reference_count": 0,
             "unique_source_count": 1, "unresolved_dynamic_reference_count": 0})

    async def test_the_source_count_note_names_its_sibling_count(self):
        notes = (await self.analyze()).data.get("count_notes") or {}
        self.assertIn("direct_reference_count", notes.get("unique_source_count", ""))


class ImpactCountNotes(CountNoteChecks, unittest.IsolatedAsyncioTestCase):
    async def analyze(self):
        current, _provider = impact.service(impact.bundle())
        return await current.analyze(
            entity_id=impact.TARGET, operation="remove_entity",
            source_types=["automation", "blueprint"])

    async def test_every_top_level_count_has_a_one_line_note(self):
        result = await self.analyze()
        self.check_notes(result.data, result.data)

    async def test_the_impact_numbers_are_unchanged(self):
        data = (await self.analyze()).data
        self.assertEqual(
            {key: data[key] for key in count_keys(data)},
            {"finding_count": 0, "direct_finding_count": 0, "indirect_finding_count": 0,
             "unique_affected_object_count": 0, "unique_root_cause_count": 0,
             "direct_impact_count": 0, "indirect_impact_count": 0, "affected_object_count": 0})

    async def test_the_unique_object_note_names_the_finding_count(self):
        notes = (await self.analyze()).data.get("count_notes") or {}
        self.assertIn("finding_count", notes.get("unique_affected_object_count", ""))


if __name__ == "__main__":
    unittest.main()
