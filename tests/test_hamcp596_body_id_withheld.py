"""HAMCP-596 (Q-B C1): a file item whose id or key was withheld is counted.

Synthetic fixtures only. An automation id equal to a configured known secret,
and a script key equal to one, are withheld. Such an item ties to no loaded
entity, so its entity is name-only (``body_not_read``, counted in entities).
The closed code ``not_searched`` ``body_id_withheld`` now counts those file
items, in items. No guard changes: the id is still never tied, compared or
shown. HAMCP-598 (D17): a credential word in an id or alias no longer
withholds it (tests/test_hamcp598_identity_words.py), so these fixtures are
known secrets, not words.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.config_files_fixtures import failed_reader  # noqa: E402
from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests.test_hamcp481_native_search_engine import BODIES, reasons_of  # noqa: E402
from ha_mcp_engineering.search import reply  # noqa: E402

# Synthetic ids that are configured known secrets, so the search withholds them.
WITHHELD_IDS = ("synthetic_known_a_1700000000002", "synthetic_known_b_1700000000002",
                "synthetic_known_c_1700000000002", "synthetic_known_d_1700000000002")
NOT_READ = ("not_searched", "automation", "body_not_read")
ID_WITHHELD = ("not_searched", "automation", "body_id_withheld")


class BodyIdWithheldTests(w3.World):
    # NativeBodyTests' helpers, without rerunning its tests.
    tree = w3.NativeBodyTests.tree
    drop_registry = w3.NativeBodyTests.drop_registry
    state = w3.NativeBodyTests.state

    def bind_porch(self, item_id):
        """The loaded porch entity, its registry row and its file item all
        carry ``item_id``, as Core would after loading that item. The id is a
        configured known secret, so the search withholds it."""

        self.secrets = (item_id,)
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "automation.porch_lights":
                row["unique_id"] = item_id
        self.state("automation.porch_lights")["attributes"]["id"] = item_id
        porch = {**BODIES["automation.porch_lights"], "id": item_id}
        self.files = self.tree(automations=[BODIES["automation.morning"], porch])

    def test_the_code_is_in_the_closed_vocabulary_once(self):
        self.assertIn("body_id_withheld", reply.REASON_CODES["not_searched"])
        others = {code for reason, codes in reply.REASON_CODES.items() if reason != "not_searched"
                  for code in codes}
        self.assertNotIn("body_id_withheld", others)
        reasons = reply.Reasons()
        reasons.add("not_searched", "automation", "body_id_withheld", 2)
        reasons.add("not_searched", "script", "body_id_withheld", 0)
        self.assertEqual(reasons.entries(), [{"reason": "not_searched", "search_type": "automation",
                                              "code": "body_id_withheld", "count": 2}])

    async def test_a_screened_automation_id_is_counted_and_never_shown(self):
        for item_id in WITHHELD_IDS:
            with self.subTest(item_id=item_id):
                self.bind_porch(item_id)
                result = await self.go(query="porch", search_types=["automation"])
                # Still not tied (no guard change): name match only.
                self.assertEqual([(r["entity_id"], r["match_in_name"], r["match_in_config"])
                                  for r in result["automations"]],
                                 [("automation.porch_lights", True, False)])
                self.assertEqual(reasons_of(result), {NOT_READ: 1, ID_WITHHELD: 1})
                self.assertIs(result["partial"], True)
                self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})
                self.assertNotIn(item_id, json.dumps(result))
                self.assertNotIn(item_id, json.dumps(self.report, default=str))
                sunset = await self.go(query="sunset", search_types=["automation"])
                self.assertEqual(sunset["automations"], [])

    async def test_a_withheld_script_key_is_counted_and_never_shown(self):
        hidden = "synthetic_hidden_key_596"
        self.secrets = (hidden,)
        self.files = self.tree(scripts={"wake": BODIES["script.wake"],
                                        hidden: {"alias": "Hidden", "sequence": []}})
        result = await self.go(query="wake", search_types=["script"])
        self.assertEqual([r["entity_id"] for r in result["scripts"]], ["script.wake"])
        self.assertEqual(reasons_of(result), {("not_searched", "script", "body_id_withheld"): 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"script": 1})
        self.assertNotIn(hidden, json.dumps(result))

    async def test_the_count_is_in_file_items_not_entities(self):
        # Two withheld-id items: one is the porch entity's, one has no loaded
        # entity. body_not_read counts the one name-only entity;
        # body_id_withheld counts both items.
        self.bind_porch(WITHHELD_IDS[0])
        unloaded = {**BODIES["automation.porch_lights"], "id": WITHHELD_IDS[1], "alias": "Unloaded"}
        porch = {**BODIES["automation.porch_lights"], "id": WITHHELD_IDS[0]}
        self.secrets = WITHHELD_IDS[:2]
        self.files = self.tree(automations=[BODIES["automation.morning"], porch, unloaded])
        result = await self.go(query="porch", search_types=["automation"])
        self.assertEqual(reasons_of(result), {NOT_READ: 1, ID_WITHHELD: 2})

    async def test_only_a_withheld_id_counts(self):
        # A shown id ties as before; an absent id, or an id-less item whose
        # alias is withheld, is not a withheld id.
        result = await self.go(query="porch", search_types=["automation"])
        self.assertEqual(reasons_of(result), {})
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        self.drop_registry("automation.porch_lights")
        del self.state("automation.porch_lights")["attributes"]["id"]
        self.secrets = ("Porch hidden lights",)
        for alias in ("Porch lights", "Porch hidden lights"):
            with self.subTest(alias=alias):
                self.files = self.tree(automations=[BODIES["automation.morning"], {**porch, "alias": alias}])
                result = await self.go(query="porch", search_types=["automation"])
                self.assertNotIn(ID_WITHHELD, reasons_of(result))

    async def test_no_count_when_the_files_were_not_read(self):
        self.bind_porch(WITHHELD_IDS[0])
        self.files = failed_reader()
        result = await self.go(query="porch", search_types=["automation", "script"])
        codes = {code for _, _, code in reasons_of(result)}
        self.assertIn("body_source_failed", codes)
        self.assertNotIn("body_id_withheld", codes)


if __name__ == "__main__":
    unittest.main()
