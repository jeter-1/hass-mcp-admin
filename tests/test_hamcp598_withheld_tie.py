"""HAMCP-598 (on HAMCP-596): a withheld id, key or alias is tied by keyed digest.

Synthetic fixtures only. The credential-word screen withholds an automation id
that contains a word such as "auth", and Rule K withholds a script key equal
to a known secret. Such an item is tied to its loaded entity through a keyed
digest of the withheld value: the value is never shown, kept as text or
compared as text, and the tie raises no ``config_files_differ`` signal. An item
that ties to no loaded entity is still counted, in file items, as
``not_searched`` ``body_id_withheld`` (HAMCP-596).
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
from ha_mcp_engineering.search import config_files, reply  # noqa: E402
from ha_mcp_engineering.search.reply import warning_codes  # noqa: E402

# Synthetic ids the credential-word screen withholds (substring match).
WITHHELD_IDS = ("synthetic_auth_1700000000002", "synthetic_session_1700000000002",
                "synthetic_private_1700000000002", "synthetic_cookie_1700000000002")
NOT_READ = ("not_searched", "automation", "body_not_read")
ID_WITHHELD = ("not_searched", "automation", "body_id_withheld")
SCRIPT_ID_WITHHELD = ("not_searched", "script", "body_id_withheld")
SUNSET = [("automation.porch_lights", False, True)]


def shape(result, kind="automations"):
    return [(r["entity_id"], r["match_in_name"], r["match_in_config"]) for r in result[kind]]


class WithheldTieTests(w3.World):
    # NativeBodyTests' helpers, without rerunning its tests.
    tree = w3.NativeBodyTests.tree
    drop_registry = w3.NativeBodyTests.drop_registry
    state = w3.NativeBodyTests.state

    def bind_porch(self, item_id, *, extra=()):
        """The loaded porch entity, its registry row and its file item all
        carry ``item_id``, as Core would after loading that item."""

        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "automation.porch_lights":
                row["unique_id"] = item_id
        self.state("automation.porch_lights")["attributes"]["id"] = item_id
        porch = {**BODIES["automation.porch_lights"], "id": item_id}
        self.files = self.tree(automations=[BODIES["automation.morning"], porch, *extra])

    def bind_wake(self, key):
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "script.wake":
                row["unique_id"] = key
        self.secrets = (key,)
        self.files = self.tree(scripts={key: BODIES["script.wake"]})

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

    async def test_a_screened_automation_id_ties_its_body_and_is_never_shown(self):
        for item_id in WITHHELD_IDS:
            with self.subTest(item_id=item_id):
                self.bind_porch(item_id)
                result = await self.go(query="sunset", search_types=["automation"])
                self.assertEqual(shape(result), SUNSET)
                self.assertEqual(reasons_of(result), {})
                self.assertEqual(warning_codes(result), ["entity_search_skipped"])
                self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 2})
                self.assertNotIn(item_id, json.dumps(result))
                self.assertNotIn(item_id, json.dumps(self.report, default=str))
                # The withheld id is not part of the searched corpus.
                for needle in (item_id, "auth_1700"):
                    hidden = await self.go(query=needle, search_types=["automation"])
                    self.assertEqual(hidden["automations"], [])

    async def test_a_withheld_script_key_ties_its_body_and_is_never_shown(self):
        hidden = "synthetic_hidden_key_598"
        self.bind_wake(hidden)
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["scripts"]],
                         [("script.wake", True)])
        # The script id in the row is the withheld key, redacted on output.
        self.assertEqual(reasons_of(result), {("filtered", None, "sanitizer_redaction"): 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"script": 1})
        self.assertNotIn(hidden, json.dumps(result))
        self.assertNotIn(hidden, json.dumps(self.report, default=str))

    async def test_a_withheld_script_key_ties_by_entity_slug_without_a_registry_row(self):
        hidden = "synthetic_hidden_key_598"
        self.drop_registry("script.wake")
        self.state("script.wake")["entity_id"] = f"script.{hidden}"
        self.secrets = (hidden,)
        self.files = self.tree(scripts={hidden: BODIES["script.wake"]})
        result = await self.go(query="switch.fan", search_types=["script"])
        # The entity id carries the withheld key and is redacted on output.
        self.assertEqual([r["match_in_config"] for r in result["scripts"]], [True])
        self.assertNotIn(SCRIPT_ID_WITHHELD, reasons_of(result))
        self.assertNotIn(hidden, json.dumps(result))

    async def test_only_an_untied_withheld_item_is_counted_and_it_raises_no_differ(self):
        # Two withheld-id items: one is the porch entity's, one has no loaded
        # entity. The tied one is not counted; the untied one is, in items.
        unloaded = {**BODIES["automation.porch_lights"], "id": WITHHELD_IDS[1], "alias": "Unloaded"}
        self.bind_porch(WITHHELD_IDS[0], extra=(unloaded,))
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(shape(result), SUNSET)
        self.assertEqual(reasons_of(result), {ID_WITHHELD: 1})
        # The same file item with a shown id and no entity would raise
        # config_files_differ; a withheld one must not.
        self.assertNotIn("config_files_differ", warning_codes(result))

    async def test_a_duplicate_withheld_id_ties_neither_and_raises_no_differ(self):
        copy = {**BODIES["automation.porch_lights"], "id": WITHHELD_IDS[0], "alias": "Copy"}
        self.bind_porch(WITHHELD_IDS[0], extra=(copy,))
        result = await self.go(query="porch", search_types=["automation"])
        self.assertEqual(shape(result), [("automation.porch_lights", True, False)])
        self.assertEqual(reasons_of(result), {NOT_READ: 1, ID_WITHHELD: 2})
        self.assertNotIn("config_files_differ", warning_codes(result))
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})

    async def test_a_withheld_id_that_matches_no_entity_ties_nothing(self):
        # The entity carries another id: the withheld item is not its body.
        self.bind_porch(WITHHELD_IDS[0])
        self.state("automation.porch_lights")["attributes"]["id"] = "something_else"
        self.drop_registry("automation.porch_lights")
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(reasons_of(result), {NOT_READ: 1, ID_WITHHELD: 1})
        self.assertNotIn("config_files_differ", warning_codes(result))

    async def test_an_id_less_item_with_a_withheld_alias_ties_by_friendly_name(self):
        alias = "Porch auth lights"
        self.drop_registry("automation.porch_lights")
        state = self.state("automation.porch_lights")
        del state["attributes"]["id"]
        state["attributes"]["friendly_name"] = alias
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        self.files = self.tree(automations=[BODIES["automation.morning"], {**porch, "alias": alias}])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(shape(result), SUNSET)
        self.assertEqual(reasons_of(result), {})
        # A shown alias still ties, and an absent id with an absent alias does not.
        self.assertNotIn("config_files_differ", warning_codes(result))

    async def test_a_duplicate_withheld_alias_or_ambiguous_name_ties_nothing(self):
        alias = "Porch auth lights"
        self.drop_registry("automation.porch_lights")
        state = self.state("automation.porch_lights")
        del state["attributes"]["id"]
        state["attributes"]["friendly_name"] = alias
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        # Two file items with the same withheld alias.
        self.files = self.tree(automations=[BODIES["automation.morning"], {**porch, "alias": alias},
                                            {**porch, "alias": alias}])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertNotIn("config_files_differ", warning_codes(result))
        # Two loaded id-less entities with that name, one file item.
        twin = {"entity_id": "automation.twin", "state": "on",
                "attributes": {"friendly_name": alias}, "last_changed": state.get("last_changed"),
                "last_updated": state.get("last_updated")}
        self.values["states"].append({**state, **twin})
        self.files = self.tree(automations=[BODIES["automation.morning"], {**porch, "alias": alias}])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertNotIn("config_files_differ", warning_codes(result))

    async def test_a_screened_shown_alias_and_id_paths_are_unchanged(self):
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(shape(result), SUNSET)
        self.assertEqual(reasons_of(result), {})

    async def test_no_count_when_the_files_were_not_read(self):
        self.bind_porch(WITHHELD_IDS[0])
        self.files = failed_reader()
        result = await self.go(query="porch", search_types=["automation", "script"])
        codes = {code for _, _, code in reasons_of(result)}
        self.assertIn("body_source_failed", codes)
        self.assertNotIn("body_id_withheld", codes)


class ScriptDuplicateTests(unittest.TestCase):
    def test_two_items_with_one_withheld_key_tie_neither(self):
        from ha_mcp_engineering.search import configs

        digest = config_files.tie_digest("synthetic_hidden_key_598")
        items = tuple(config_files.ScriptBody(None, "withheld", None, "absent", {"n": n}, None, digest)
                      for n in (1, 2))
        registry = {"script.wake": {"platform": "script", "unique_id": "synthetic_hidden_key_598"}}
        result = configs._script_map(items, ["script.wake"], registry)
        self.assertEqual(result.bodies, {})
        self.assertEqual(result.mapped, 0)
        self.assertFalse(result.differ)
        one = configs._script_map(items[:1], ["script.wake"], registry)
        self.assertEqual(one.bodies, {"script.wake": {"n": 1}})
        self.assertFalse(one.differ)


class TieDigestTests(unittest.TestCase):
    def test_a_digest_is_keyed_stable_and_only_for_plain_scalars(self):
        first = config_files.tie_digest("synthetic_auth_1")
        self.assertEqual(first, config_files.tie_digest("synthetic_auth_1"))
        self.assertNotEqual(first, config_files.tie_digest("synthetic_auth_2"))
        self.assertEqual(config_files.tie_digest(12), config_files.tie_digest("12"))
        self.assertEqual(len(first), 32)
        for value in (None, True, 1.5, [], {}, b"x", object()):
            with self.subTest(value=value):
                self.assertIsNone(config_files.tie_digest(value))

    def test_a_digest_is_not_the_plain_hash_of_the_value(self):
        import hashlib

        value = "synthetic_auth_1"
        self.assertNotEqual(config_files.tie_digest(value), hashlib.sha256(value.encode()).digest())

    def test_the_digest_never_appears_in_a_body_repr(self):
        body = config_files.AutomationBody(None, "withheld", None, "absent", None, None,
                                           config_files.tie_digest("synthetic_auth_1"), None)
        script = config_files.ScriptBody(None, "withheld", None, "absent", None, None,
                                         config_files.tie_digest("synthetic_auth_1"), None)
        for item in (body, script):
            text = repr(item)
            self.assertNotIn("synthetic_auth_1", text)
            self.assertNotIn(config_files.tie_digest("synthetic_auth_1").hex(), text)
            self.assertNotIn("tie", text)


if __name__ == "__main__":
    unittest.main()
