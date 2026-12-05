"""HAMCP-598 (on HAMCP-596): a withheld id, key or alias is tied by keyed digest.

Synthetic fixtures only. The credential-word screen withholds an automation id
that contains a word such as "auth", and Rule K withholds a script key equal
to a known secret. Such an item is tied to its loaded entity through a keyed
digest of the withheld value: the value is never shown, kept as text or
compared as text, and the tie raises no ``config_files_differ`` signal.

The reply and the audit say nothing about the tie. Every withheld item is
counted, in file items, as ``not_searched`` ``body_id_withheld`` (HAMCP-596),
tied or not, and ``body_not_read`` and the audit ``mapped`` count are those of
the shown items alone, so for a query the withheld item's body does not match a
complete reply and audit record is the same whether the withheld value equals
another value, differs from every other, or is ambiguous (Codex r1 R1). One
item carrying a value, shown or withheld, is the only tie: a shown item that a
withheld one duplicates is refused with it (R2).
"""

from __future__ import annotations

import copy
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
                self.assertEqual(reasons_of(result), {NOT_READ: 1, ID_WITHHELD: 1})
                self.assertEqual(warning_codes(result), ["entity_search_skipped"])
                self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})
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
        self.assertEqual(reasons_of(result), {("filtered", None, "sanitizer_redaction"): 1,
                                              ("not_searched", "script", "body_not_read"): 1,
                                              SCRIPT_ID_WITHHELD: 1})
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"script": 0})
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
        self.assertEqual(reasons_of(result)[SCRIPT_ID_WITHHELD], 1)
        self.assertNotIn(hidden, json.dumps(result))

    async def test_every_withheld_item_is_counted_and_none_raises_a_differ(self):
        # Two withheld-id items: one is the porch entity's, one has no loaded
        # entity. Both are counted, in items, and body_not_read counts the
        # entity no shown item names.
        unloaded = {**BODIES["automation.porch_lights"], "id": WITHHELD_IDS[1], "alias": "Unloaded"}
        self.bind_porch(WITHHELD_IDS[0], extra=(unloaded,))
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(shape(result), SUNSET)
        self.assertEqual(reasons_of(result), {ID_WITHHELD: 2, NOT_READ: 1})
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
        self.assertEqual(reasons_of(result), {NOT_READ: 1})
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


def canonical(result, report):
    """The complete reply and audit record as bytes, without the one clock field."""

    def clean(value):
        if isinstance(value, dict) or hasattr(value, "items"):
            return {key: clean(item) for key, item in value.items() if key != "duration_ms"}
        if isinstance(value, (list, tuple)):
            return [clean(item) for item in value]
        return value

    return json.dumps({"reply": clean(result), "audit": clean(report)}, sort_keys=True, default=str)


class WithheldEqualityTests(WithheldTieTests):
    """Paired worlds (Codex r1 R1): only the withheld value in the file differs,
    and nothing a query that does not match the item's body can see does."""

    PUBLIC = WITHHELD_IDS[0]
    OTHER = "synthetic_auth_1700000000009"
    QUERIES = ("zzzunrelated", "morning", "kitchen", "routine")

    async def sees(self, query, search_types):
        result = await self.go(query=query, search_types=search_types)
        return canonical(result, self.report)

    async def automation_world(self, *file_ids):
        """The porch entity is public with ``PUBLIC``; the file carries these ids."""

        self.values.clear()
        self.values.update(copy.deepcopy(self.baseline))
        self.bind_porch(self.PUBLIC)
        items = [{**BODIES["automation.porch_lights"], "id": value, "alias": f"Item {index}"}
                 for index, value in enumerate(file_ids)]
        self.files = self.tree(automations=[BODIES["automation.morning"], *items])
        return {query: await self.sees(query, ["automation"]) for query in self.QUERIES}

    async def script_world(self, *file_keys):
        self.values.clear()
        self.values.update(copy.deepcopy(self.baseline))
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "script.wake":
                row["unique_id"] = self.PUBLIC
        self.secrets = (self.PUBLIC, self.OTHER)
        self.files = self.tree(scripts={key: BODIES["script.wake"] for key in file_keys})
        return {query: await self.sees(query, ["script"]) for query in self.QUERIES}

    def setUp(self):
        super().setUp()
        self.baseline = copy.deepcopy(self.values)

    async def test_an_automation_reply_and_audit_do_not_tell_equal_from_different(self):
        equal = await self.automation_world(self.PUBLIC)
        different = await self.automation_world(self.OTHER)
        self.assertEqual(equal, different)

    async def test_an_ambiguous_automation_value_looks_like_a_unique_one(self):
        # One value is carried twice (ambiguous) or once with a second, different value.
        ambiguous = await self.automation_world(self.PUBLIC, self.PUBLIC)
        unique = await self.automation_world(self.PUBLIC, self.OTHER)
        separate = await self.automation_world(self.OTHER, self.OTHER)
        self.assertEqual(ambiguous, unique)
        self.assertEqual(ambiguous, separate)

    async def test_a_script_reply_and_audit_do_not_tell_equal_from_different(self):
        equal = await self.script_world(self.PUBLIC)
        different = await self.script_world(self.OTHER)
        self.assertEqual(equal, different)
        # A mapping cannot carry one key twice, so the script analog of the
        # mixed world is a withheld key beside an unrelated shown one.
        beside_equal = await self.script_world(self.PUBLIC, "plain_script")
        beside_different = await self.script_world(self.OTHER, "plain_script")
        self.assertEqual(beside_equal, beside_different)

    async def matching(self, query, *file_ids):
        await self.automation_world(*file_ids)
        result = await self.go(query=query, search_types=["automation"])
        return canonical(result, self.report)

    async def test_a_refused_item_gives_one_reply_to_a_query_its_body_matches(self):
        # Architect condition 1: a duplicate or ambiguous withheld value is never
        # searched, so a matching query is answered the same whatever the values.
        third = "synthetic_auth_1700000000010"
        refused_equal = await self.matching("sunset", self.PUBLIC, self.PUBLIC)
        self.assertEqual(refused_equal, await self.matching("sunset", self.OTHER, self.OTHER))
        # Three items: a refused pair beside an unrelated withheld one, either order.
        for order in ((0, 1, 0), (1, 0, 0), (0, 0, 1)):
            values = (self.PUBLIC, third)
            refused = await self.matching("sunset", *(values[i] for i in order))
            control = await self.matching("sunset", *((self.OTHER, third)[i] for i in order))
            self.assertEqual(refused, control, order)
        result = json.loads(refused_equal)["reply"]
        self.assertEqual(result["automations"], [])

    async def test_a_withheld_value_that_is_not_the_public_id_is_not_confirmable_by_any_query(self):
        # Architect condition 2: the tie only ever confirms equality with the
        # entity's own public id. A query equal to the withheld value, or to a
        # near variant of it, is answered the same whatever that value is.
        first, second = self.OTHER, "synthetic_auth_1700000000010"
        for query in (first, second, first[:-1], first + "0", first.upper(), "sunset"):
            with self.subTest(query=query):
                one = await self.matching(query, first)
                other = await self.matching(query, second)
                self.assertEqual(one, other)
                self.assertEqual(json.loads(one)["reply"]["automations"], [])

    async def test_the_worlds_do_differ_where_the_body_is_authorized_search(self):
        # The control: a query the withheld item's body matches is the feature.
        await self.automation_world(self.PUBLIC)
        tied = await self.go(query="sunset", search_types=["automation"])
        await self.automation_world(self.OTHER)
        untied = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual([r["entity_id"] for r in tied["automations"]], ["automation.porch_lights"])
        self.assertEqual(untied["automations"], [])

    async def test_a_withheld_value_that_equals_nothing_shown_or_tied_is_counted_the_same(self):
        # Distinct-value control: a second, unrelated withheld item.
        result = await self.go(query="zzzunrelated", search_types=["automation"])
        self.assertEqual(reasons_of(result), {})


class MixedShownWithheldTests(unittest.TestCase):
    """Uniqueness holds across both representations (Codex r1 R2), and the
    diagnostics are those of the shown items alone."""

    SHARED = "synthetic_shared_598"
    OTHER = "synthetic_other_598"

    def automation(self, *, shown_first, withheld_value, alias=False):
        from types import SimpleNamespace
        from ha_mcp_engineering.search import configs

        tie = config_files.tie_digest
        if alias:
            shown = config_files.AutomationBody(None, "absent", self.SHARED, "shown", {"n": "shown"}, None)
            withheld = config_files.AutomationBody(None, "absent", None, "withheld", {"n": "withheld"},
                                                   None, None, tie(withheld_value))
            attributes = {}
            rows = {"automation.one": SimpleNamespace(attributes=attributes, friendly_name=self.SHARED)}
            registry = {}
        else:
            shown = config_files.AutomationBody(self.SHARED, "shown", None, "absent", {"n": "shown"}, None)
            withheld = config_files.AutomationBody(None, "withheld", None, "absent", {"n": "withheld"},
                                                   None, tie(withheld_value), None)
            rows = {"automation.one": SimpleNamespace(attributes={"id": self.SHARED}, friendly_name="One")}
            registry = {"automation.one": {"platform": "automation", "unique_id": self.SHARED}}
        items = (shown, withheld) if shown_first else (withheld, shown)
        return configs._automation_map(items, ["automation.one"], registry, SimpleNamespace(rows=rows))

    def test_a_shown_item_a_withheld_one_duplicates_is_refused_in_either_order(self):
        for alias in (False, True):
            for shown_first in (True, False):
                with self.subTest(alias=alias, shown_first=shown_first):
                    equal = self.automation(shown_first=shown_first, withheld_value=self.SHARED, alias=alias)
                    control = self.automation(shown_first=shown_first, withheld_value=self.OTHER, alias=alias)
                    self.assertEqual(equal.bodies, {})
                    self.assertEqual(control.bodies, {"automation.one": {"n": "shown"}})
                    # What a count reads is the same in both.
                    for field in ("shown_bodies", "mapped", "differ"):
                        self.assertEqual(getattr(equal, field), getattr(control, field), field)
                    self.assertEqual(equal.shown_bodies, {"automation.one"})
                    self.assertEqual(equal.mapped, 1)
                    self.assertFalse(equal.differ)

    def test_a_withheld_item_and_a_shown_one_for_one_entity_by_different_values_tie_neither(self):
        from types import SimpleNamespace
        from ha_mcp_engineering.search import configs

        tie = config_files.tie_digest
        # The shown item ties by registry unique id; the withheld value is the
        # entity's other identifier, its state attribute.
        shown = config_files.AutomationBody("unique-1", "shown", None, "absent", {"n": "shown"}, None)
        withheld = config_files.AutomationBody(None, "withheld", None, "absent", {"n": "w"}, None,
                                               tie("attribute-1"), None)
        control = config_files.AutomationBody(None, "withheld", None, "absent", {"n": "w"}, None,
                                              tie("elsewhere"), None)
        rows = {"automation.one": SimpleNamespace(attributes={"id": "attribute-1"}, friendly_name="One")}
        registry = {"automation.one": {"platform": "automation", "unique_id": "unique-1"}}
        for items in ((shown, withheld), (withheld, shown)):
            equal = configs._automation_map(items, ["automation.one"], registry, SimpleNamespace(rows=rows))
            other = configs._automation_map(items[:1] if items[0] is shown else items[1:],
                                            ["automation.one"], registry, SimpleNamespace(rows=rows))
            control_map = configs._automation_map(
                (shown, control) if items[0] is shown else (control, shown),
                ["automation.one"], registry, SimpleNamespace(rows=rows))
            self.assertEqual(equal.bodies, {})
            self.assertEqual(control_map.bodies, {"automation.one": {"n": "shown"}})
            for field in ("shown_bodies", "mapped", "differ"):
                self.assertEqual(getattr(equal, field), getattr(control_map, field), field)
            self.assertEqual(other.bodies, {"automation.one": {"n": "shown"}})

    def test_a_shown_script_key_a_withheld_one_duplicates_is_refused_in_either_order(self):
        from ha_mcp_engineering.search import configs

        tie = config_files.tie_digest
        registry = {"script.wake": {"platform": "script", "unique_id": self.SHARED}}
        for shown_first in (True, False):
            for value, refused in ((self.SHARED, True), (self.OTHER, False)):
                with self.subTest(shown_first=shown_first, value=value):
                    shown = config_files.ScriptBody(self.SHARED, "shown", None, "absent", {"n": 1}, None)
                    withheld = config_files.ScriptBody(None, "withheld", None, "absent", {"n": 2}, None,
                                                       tie(value))
                    items = (shown, withheld) if shown_first else (withheld, shown)
                    result = configs._script_map(items, ["script.wake"], registry)
                    self.assertEqual(result.bodies, {} if refused else {"script.wake": {"n": 1}})
                    self.assertEqual(result.shown_bodies, {"script.wake"})
                    self.assertEqual(result.mapped, 1)
                    self.assertFalse(result.differ)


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
