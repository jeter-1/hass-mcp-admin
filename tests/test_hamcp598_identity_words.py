"""HAMCP-598 (D17, option D): an id or alias is not withheld for a word in it.

Synthetic fixtures only. ha-mcp scrubs resolved secret values; it never
withholds an id or an alias because it contains a word such as "auth".
Engineering already returns an automation's or script's id and alias under the
global sanitizer's standard (``list_automations``, ``get_automation_config``,
``get_script_config``). The configuration search used the credential-word screen
on the same two fields, which withheld a legitimate item and made ties between
items depend on a withheld value. The search now shows an item's own id and
alias unless the global sanitizer changes it: a configured known secret, a
credential pattern, a marker collision or a failed sanitization.
Every other string of a body keeps the full screen, and ``secrets.yaml`` stays
unopened.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests.test_hamcp481_native_search_engine import BODIES, reasons_of  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402

WORD_TEXTS = (
    "synthetic_auth_1700000000002", "synthetic_session_1700000000002",
    "synthetic_private_1700000000002", "synthetic_cookie_1700000000002",
    "synthetic_token_1700000000002", "synthetic_secret_1700000000002",
    "Private session cookie", "front_door_token_light",
)
KNOWN = "synthetic-known-598"
KNOWN_KEY = "synthetic_known_598"
SUNSET = [("automation.porch_lights", False, True)]


def shape(result, kind="automations"):
    return [(r["entity_id"], r["match_in_name"], r["match_in_config"]) for r in result[kind]]


class DisplayTests(unittest.TestCase):
    """The id/alias standard, on the reader's own display step."""

    def rule(self):
        return config_files._RuleK((KNOWN,))

    def shown(self, text, key="alias"):
        return config_files._display(self.rule(), {key: text}, key, ())

    def test_a_credential_word_does_not_withhold_an_id_or_an_alias(self):
        for text in WORD_TEXTS:
            for key in ("id", "alias"):
                with self.subTest(text=text, key=key):
                    self.assertEqual(self.shown(text, key), (text, "shown"))

    def test_a_secret_or_a_credential_pattern_still_withholds_it(self):
        for text in (KNOWN, f"porch {KNOWN} lights", "https://user:pw@host.example/x",
                     "password=synthetic-pw-598", "Bearer abcdefghijklmnop0123456789",
                     "[REDACTED:token]"):
            for key in ("id", "alias"):
                with self.subTest(text=text, key=key):
                    self.assertEqual(self.shown(text, key), (None, "withheld"))

    def test_a_reference_or_a_structure_is_still_withheld(self):
        rule = self.rule()
        self.assertEqual(config_files._display(rule, {"id": config_files.SecretRef("demo")}, "id", ()),
                         (None, "withheld"))
        for value in ({"a": 1}, ["x"]):
            self.assertEqual(config_files._display(rule, {"alias": value}, "alias", ()),
                             (None, "withheld"))
        self.assertEqual(config_files._display(rule, {}, "alias", ()), (None, "absent"))

    def test_a_non_text_scalar_is_shown_as_text_as_before(self):
        self.assertEqual(config_files._display(self.rule(), {"id": 1700000000002}, "id", ()),
                         ("1700000000002", "shown"))

    def test_a_body_string_keeps_the_credential_word_screen(self):
        # The change is the id and alias positions only (A18, decision 2).
        rule = self.rule()
        self.assertEqual(rule.withheld("synthetic auth token note", ("description",), 3, "value"),
                         (True, None))
        self.assertEqual(rule.withheld("synthetic auth token note", ("alias",), 3, "value"),
                         (True, None))
        self.assertEqual(rule.withheld("synthetic auth token note", ("alias",), 3, "identity"),
                         (False, "synthetic auth token note"))


class WordIdentityTests(w3.World):
    # NativeBodyTests' helpers, without rerunning its tests.
    tree = w3.NativeBodyTests.tree
    drop_registry = w3.NativeBodyTests.drop_registry
    state = w3.NativeBodyTests.state

    def bind_porch(self, item_id, *, extra=()):
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "automation.porch_lights":
                row["unique_id"] = item_id
        self.state("automation.porch_lights")["attributes"]["id"] = item_id
        porch = {**BODIES["automation.porch_lights"], "id": item_id}
        self.files = self.tree(automations=[BODIES["automation.morning"], porch, *extra])

    async def test_an_automation_with_a_word_in_its_id_ties_and_matches_its_body(self):
        for item_id in WORD_TEXTS:
            with self.subTest(item_id=item_id):
                self.bind_porch(item_id)
                result = await self.go(query="sunset", search_types=["automation"])
                self.assertEqual(shape(result), SUNSET)
                self.assertEqual(reasons_of(result), {})
                self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 2})
                self.assertNotIn(item_id, json.dumps(result))

    async def test_an_id_less_automation_with_a_word_in_its_alias_ties_by_alias(self):
        alias = "Porch auth session lights"
        porch = {key: value for key, value in BODIES["automation.porch_lights"].items() if key != "id"}
        self.drop_registry("automation.porch_lights")
        del self.state("automation.porch_lights")["attributes"]["id"]
        self.state("automation.porch_lights")["attributes"]["friendly_name"] = alias
        self.files = self.tree(automations=[BODIES["automation.morning"], {**porch, "alias": alias}])
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(shape(result), SUNSET)
        self.assertEqual(reasons_of(result), {})

    async def test_two_items_with_one_word_id_are_a_plain_duplicate_and_tie_neither(self):
        item_id = "synthetic_auth_1700000000002"
        twin = {**BODIES["automation.porch_lights"], "id": item_id, "alias": "Twin"}
        self.bind_porch(item_id, extra=(twin,))
        result = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(result["automations"], [])
        self.assertEqual(dict(self.report["config_files"])["mapped"], {"automation": 1})

    async def test_a_script_with_a_word_in_its_alias_ties_and_shows_it(self):
        script = {**BODIES["script.wake"], "alias": "Private cookie wake"}
        self.files = self.tree(scripts={"wake": script})
        result = await self.go(query="switch.fan", search_types=["script"])
        self.assertEqual(shape(result, "scripts"), [("script.wake", False, True)])
        self.assertEqual(reasons_of(result), {})

    def bind_script(self, key):
        for row in self.values["config/entity_registry/list"]:
            if row["entity_id"] == "script.wake":
                row["unique_id"] = key
        self.files = self.tree(scripts={key: BODIES["script.wake"]})

    async def test_a_script_key_with_a_word_is_shown_and_its_body_is_searched(self):
        for key in ("auth_wake", "synthetic_session_wake", "cookie_token_wake"):
            with self.subTest(key=key):
                self.bind_script(key)
                result = await self.go(query="switch.fan", search_types=["script"])
                self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["scripts"]],
                                 [("script.wake", True)])
                self.assertEqual(reasons_of(result), {})
                self.assertEqual(dict(self.report["config_files"])["mapped"], {"script": 1})

    async def test_a_script_key_with_a_known_secret_is_withheld_and_never_shown(self):
        self.secrets = (KNOWN_KEY,)
        for key in (KNOWN_KEY, f"auth_{KNOWN_KEY}"):
            with self.subTest(key=key):
                self.bind_script(key)
                result = await self.go(query="wake", search_types=["script"])
                self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["scripts"]],
                                 [("script.wake", False)])
                self.assertIn(("not_searched", "script", "body_id_withheld"), reasons_of(result))
                self.assertNotIn(KNOWN_KEY, json.dumps(result))
                self.assertNotIn(KNOWN_KEY, json.dumps(self.report, default=str))
                body = await self.go(query="switch.fan", search_types=["script"])
                self.assertEqual(body["scripts"], [])

    async def test_a_script_body_string_with_a_word_is_still_not_matched_under_a_word_key(self):
        key = "auth_wake"
        self.bind_script(key)
        self.files = self.tree(scripts={key: {**BODIES["script.wake"], "description": "synthetic auth marker 598"}})
        result = await self.go(query="synthetic auth marker", search_types=["script"])
        self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["scripts"]]
                         if result["scripts"] else [], [])

    async def test_a_known_secret_id_is_still_withheld_and_never_shown(self):
        self.secrets = (KNOWN,)
        self.bind_porch(KNOWN)
        result = await self.go(query="porch", search_types=["automation"])
        self.assertEqual([(r["entity_id"], r["match_in_config"]) for r in result["automations"]],
                         [("automation.porch_lights", False)])
        self.assertIn(("not_searched", "automation", "body_id_withheld"), reasons_of(result))
        self.assertNotIn(KNOWN, json.dumps(result))
        self.assertNotIn(KNOWN, json.dumps(self.report, default=str))
        sunset = await self.go(query="sunset", search_types=["automation"])
        self.assertEqual(sunset["automations"], [])

    async def test_a_body_string_with_a_word_is_still_not_matched(self):
        body = {**BODIES["automation.porch_lights"], "description": "synthetic auth marker 598"}
        self.files = self.tree(automations=[BODIES["automation.morning"], body])
        result = await self.go(query="synthetic auth marker", search_types=["automation"])
        self.assertEqual(result["automations"], [])


SECOND_KEY = "synthetic_known_598_b"
# Same length as KNOWN_KEY, so a pair of worlds differ in no file size.
THIRD_KEY = "synthetic_known_599"


class WithheldKeyCountTests(w3.World):
    """HAMCP-598 R5 (D20): the withheld-key count is static.

    The reply carries ``not_searched`` ``body_id_withheld`` for the script keys
    that were withheld. Raw keys are deduplicated before they are withheld
    (``config_files._read_items``), so two sections that share a hidden key
    report one and two sections with different hidden keys report two. That
    count depends on the configuration files only: no query, and no
    client-controlled input, changes it, and a hidden key is never compared
    with the query text. These worlds are paired to pin that.
    """

    tree = w3.NativeBodyTests.tree
    QUERIES = ("wake", "switch.fan", "synthetic_nothing_matches_598", KNOWN_KEY, SECOND_KEY, THIRD_KEY)

    def world(self, first, second=None, *, shown=False, hidden=None):
        """Script keys withheld by configuration: ``first`` in ``scripts.yaml``
        and ``second`` in a second ``script`` section; ``shown`` adds a visible
        script ``wake`` to the first; ``hidden`` is the body of every withheld
        key (default: the ``wake`` body)."""

        self.secrets = (KNOWN_KEY, SECOND_KEY, THIRD_KEY)
        body = BODIES["script.wake"]
        hidden = body if hidden is None else hidden
        # Each script gets its own copy: one shared object would be written as
        # a YAML anchor and alias, and the file size would then depend on it.
        scripts = {**({"wake": copy.deepcopy(body)} if shown else {}),
                   **{key: copy.deepcopy(hidden) for key in first}}
        extra = {}
        if second:
            extra = {"scripts_more.yaml": w3.dump({key: copy.deepcopy(hidden) for key in second})}
        files = self.tree(scripts=scripts, **extra)
        if second:
            files.files["configuration.yaml"] += "script more: !include scripts_more.yaml\n"
        self.files = files

    async def replies(self):
        """Every query's reply in the current world, keys not shown."""

        replies = {}
        for query in self.QUERIES:
            result = await self.go(query=query, search_types=["script"])
            self.assertNotIn(KNOWN_KEY, json.dumps(result))
            self.assertNotIn(SECOND_KEY, json.dumps(result))
            self.assertNotIn(THIRD_KEY, json.dumps(result))
            # The report is compared whole but for the elapsed time, which is
            # the one field that differs between any two runs.
            report = {k: v for k, v in dict(self.report["config_files"]).items() if k != "duration_ms"}
            replies[query] = (json.dumps(result, sort_keys=True), reasons_of(result), report)
        return replies

    def count(self, replies, query):
        return dict(replies[query][1]).get(("not_searched", "script", "body_id_withheld"), 0)

    async def check_static(self, shown):
        worlds = {}
        for label, (first, second) in {
            "different": ((KNOWN_KEY,), (SECOND_KEY,)),
            "equal": ((KNOWN_KEY,), (KNOWN_KEY,)),
            "one": ((KNOWN_KEY,), None),
            "absent": ((), None),
        }.items():
            self.world(first, second, shown=shown)
            worlds[label] = await self.replies()
        expected = {"different": 2, "equal": 1, "one": 1, "absent": 0}
        for label, replies in worlds.items():
            with self.subTest(world=label, shown=shown):
                # The count is the same for every query, including a query that
                # equals a hidden key or the other one.
                self.assertEqual({self.count(replies, query) for query in self.QUERIES}, {expected[label]})
        return worlds

    async def test_the_count_is_the_same_for_every_query_alone(self):
        await self.check_static(shown=False)

    async def test_the_count_is_the_same_for_every_query_beside_a_shown_script(self):
        worlds = await self.check_static(shown=True)
        # The shown script is found by its body in every world.
        for label, replies in worlds.items():
            with self.subTest(world=label):
                self.assertIn("script.wake", replies["switch.fan"][0])

    async def test_the_worlds_differ_only_in_the_static_count(self):
        # A hidden key that equals the query, or the other hidden key, or is
        # absent, changes the count by the files only; the rows are identical.
        for shown in (False, True):
            worlds = await self.check_static(shown=shown)
            for query in self.QUERIES:
                with self.subTest(query=query, shown=shown):
                    rows = {label: json.loads(replies[query][0]).get("scripts")
                            for label, replies in worlds.items()}
                    self.assertEqual(len({json.dumps(value, sort_keys=True) for value in rows.values()}), 1)

    async def test_a_key_equal_to_the_query_is_not_distinguished_from_one_that_is_not(self):
        # Two worlds that differ only in which key is withheld, so that for
        # KNOWN_KEY the hidden key equals the query text and for THIRD_KEY
        # (the same length) it does not: for every query, the full reply, its
        # reasons and the config_files report are byte-identical.
        for shown in (False, True):
            self.world((KNOWN_KEY,), None, shown=shown)
            first = await self.replies()
            self.world((THIRD_KEY,), None, shown=shown)
            second = await self.replies()
            for query in self.QUERIES:
                with self.subTest(query=query, shown=shown):
                    self.assertEqual(first[query], second[query])

    async def test_a_hidden_script_body_is_not_distinguished_whatever_it_contains(self):
        # The key is withheld in both worlds; the hidden body matches the query
        # in one (it names switch.fan, the wake body) and nothing in the other.
        # A withheld key's body is never searched, so no query tells them
        # apart: the full reply, its reasons and the report are byte-identical.
        quiet = {"alias": "Quiet", "sequence": [{"delay": "00:00:01"}]}
        # Pad the quiet body to the matching body's size, so the files differ
        # in no byte count, only in what the hidden body says.
        size = len(w3.dump({KNOWN_KEY: BODIES["script.wake"]}))
        pad = size - len(w3.dump({KNOWN_KEY: {**quiet, "description": "x"}})) + 1
        self.assertGreaterEqual(pad, 1)
        quiet = {**quiet, "description": "x" * pad}
        self.assertEqual(len(w3.dump({KNOWN_KEY: quiet})), size)
        for shown in (False, True):
            self.world((KNOWN_KEY,), None, shown=shown)
            matching = await self.replies()
            self.world((KNOWN_KEY,), None, shown=shown, hidden=quiet)
            other = await self.replies()
            for query in self.QUERIES:
                with self.subTest(query=query, shown=shown):
                    self.assertEqual(matching[query], other[query])
        # The same with the hidden key's body matching nothing a query asks:
        # the corpus word is checked, so the matching world does name it.
        self.assertIn("switch.fan", json.dumps(BODIES["script.wake"]))
        self.assertNotIn("switch.fan", json.dumps(quiet))


if __name__ == "__main__":
    unittest.main()
