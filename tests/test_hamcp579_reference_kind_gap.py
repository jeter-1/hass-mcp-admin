"""HAMCP-579: the integrity reply states what its reference checks do not cover.

Entity IDs are checked, service names are checked as ``service_name_check``
states, and device IDs are not checked (devices: HAMCP-619). A client must not
read a clean reply as proof that every device reference is valid.
The reply says so in one ``explicit_limitations`` sentence on the first page at every detail level;
a continuation page carries a warning that points to the first page instead (HAMCP-648).
These tests run the real integrity service over a synthetic home that calls a
service that does not exist and names a device that does not exist, and prove:

* the gap is stated on every detail level of the first page, and a continuation page
  points to the first page instead of repeating it;
* the gap is stated even when the reply has no finding at all;
* the reply has no device finding type and never names a device ID, so the
  sentence is not hiding a device check that already ran;
* the existing limitations are kept and the list is deterministic.

Every value is synthetic. No live dependency is used.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.integrity.models import FINDING_TYPES  # noqa: E402
from ha_mcp_engineering.integrity.service import _limitations  # noqa: E402
from tests.hamcp212_fixtures import script  # noqa: E402
from tests.test_hamcp482_integrity_scripts_templates import Harness, home, sequence  # noqa: E402


MISSING_SERVICE = "synthetic_domain_579.synthetic_missing_service"
MISSING_DEVICE = "synthetic_device_579"

GAP = "Entity IDs are checked; service names as service_name_check states; device IDs are not."


def gap_scripts():
    return [script("synthetic_gap_579", sequence(
        {"action": MISSING_SERVICE},
        {"action": "light.turn_on", "target": {"device_id": MISSING_DEVICE}},
    ))]


def stated(data, fragment):
    return [item for item in data["explicit_limitations"] if fragment in item]


class ReferenceKindGapTests(Harness):
    maxDiff = None

    async def test_the_gap_is_stated_at_every_detail_level(self):
        await self.setup_home(home(scripts=gap_scripts()))
        for level in ("summary", "standard", "evidence"):
            with self.subTest(detail_level=level):
                data = (await self.integrity(detail_level=level)).data
                self.assertEqual(len(stated(data, GAP)), 1)

    async def test_a_continuation_page_points_to_the_first_page_for_the_gap(self):
        await self.setup_home(home(scripts=gap_scripts()))
        first = (await self.integrity(limit=1)).data
        cursor = first["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        second_result = await self.integrity(limit=1, cursor=cursor)
        second = second_result.data
        self.assertEqual(len(stated(first, GAP)), 1)
        # HAMCP-648: a continuation page does not repeat the limitations; it
        # says they are on the first page of the result set.
        self.assertNotIn("explicit_limitations", second)
        self.assertEqual(second.get("envelope"), "continuation")
        self.assertTrue(any("limitations" in w and "first page" in w
                            for w in second_result.warnings))

    async def test_the_gap_is_stated_when_the_reply_has_no_finding(self):
        await self.setup_home(home(scripts=gap_scripts()))
        data = (await self.integrity(
            source_types=["script"], finding_types=["unavailable_entity_reference"],
            include_orphan_candidates=False)).data
        self.assertEqual(data["findings"], [])
        self.assertEqual(len(stated(data, GAP)), 1)

    async def test_no_device_finding_is_reported(self):
        await self.setup_home(home(scripts=gap_scripts()))
        data = (await self.integrity()).data
        reported = {item["finding_type"] for item in data["findings"]}
        self.assertTrue(reported <= set(FINDING_TYPES))
        self.assertFalse([name for name in FINDING_TYPES if "device" in name])
        for item in data["findings"]:
            self.assertNotIn(MISSING_DEVICE, str(item))


class LimitationListTests(unittest.TestCase):
    def test_the_list_is_deterministic_and_keeps_the_existing_statements(self):
        first = _limitations()
        self.assertEqual(first, _limitations())
        self.assertEqual(len(first), len(set(first)))
        for kept in (
            "No registry candidate is automatically safe to delete.",
            "Dynamic templates may conceal active use and never produce an invented target entity ID.",
            "This operation is read-only and never generates deletion commands or cleanup plans.",
        ):
            self.assertIn(kept, first)

    def test_the_gap_sentence_is_stated_once_and_short(self):
        # Every reply carries it, and a compact page has a fixed byte budget
        # (HAMCP-492), so a longer sentence costs findings per page.
        matching = [item for item in _limitations() if GAP in item]
        self.assertEqual(len(matching), 1)
        self.assertLess(len(matching[0]), 100)


if __name__ == "__main__":
    unittest.main()
