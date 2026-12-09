"""HAMCP-647b: ``get_overview.updates`` says how its ids were picked and capped.

``updates.entity_ids`` are the update entities whose state is exactly ``on``,
sorted, at most ``MAX_UPDATE_IDS``. The reply names that basis and the cap, so
a short or cut list is not read as every pending, skipped or latest update. The
labels never change which ids are returned, the count, or the partial reasons.
Reuses the HAMCP-591 overview harness; synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp591_native_lists import state  # noqa: E402
from tests.test_hamcp591_native_overview import OverviewBase  # noqa: E402
from ha_mcp_engineering.native_reads import contracts  # noqa: E402


class UpdateBasisTests(OverviewBase):
    async def updates(self, rows):
        self.values["/states"] = rows
        return (await self.read())["updates"]

    async def test_an_empty_list_still_names_its_basis_and_cap(self):
        updates = await self.updates([state("light.synthetic_lamp", "on")])
        self.assertEqual(updates["basis"], "state_on_only")
        self.assertEqual(updates["entity_ids_cap"], contracts.MAX_UPDATE_IDS)
        self.assertEqual((updates["count"], updates["entity_ids"]), (0, []))

    async def test_a_short_list_names_its_basis_and_cap(self):
        updates = await self.updates([state("update.synthetic_a", "on"), state("update.synthetic_b", "off")])
        self.assertEqual((updates["basis"], updates["entity_ids_cap"]), ("state_on_only", 64))
        self.assertEqual((updates["count"], updates["entity_ids"]), (1, ["update.synthetic_a"]))

    async def test_a_cut_list_names_the_cap_it_was_cut_at(self):
        updates = await self.updates([state(f"update.synthetic_{index:02d}", "on") for index in range(65)])
        self.assertEqual(updates["entity_ids_cap"], len(updates["entity_ids"]))
        self.assertEqual((updates["count"], updates["entity_ids_truncated"]), (65, True))

    async def test_the_labels_leave_completeness_alone(self):
        self.values["/states"] = [state("update.synthetic_a", "on")]
        reply = await self.read()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))


if __name__ == "__main__":
    unittest.main()
