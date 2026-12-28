"""HAMCP-761, 779, 859 (S1): what a tool reply hides.

``shown`` is the last mask of every reply and of the panel. The replies of
release beta.25 are in ``tests/fixtures/hamcp779_reply_baseline.json``, made
by its own code. Every value is made up.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import html
import json
from pathlib import Path, PurePosixPath
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from generate_hamcp779_reply_baseline import MAPPINGS, OVERLAP, mapping_of, value_of  # noqa: E402
from hamcp779_finder_corpus import (  # noqa: E402
    ACCESS, GITHUB, KINDS, KNOWN, PATH_TOKEN, PHRASE, SHORT, SK, SK_PROJECT, cases,
)
from hamcp779_stored_support import STORES, StoredCase, files, squashed  # noqa: E402
from test_hamcp779_secret_finder import visible  # noqa: E402

from ha_mcp_engineering import approval_web, secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.models import responses  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json, shown  # noqa: E402
from ha_mcp_engineering.tools import governance as tools  # noqa: E402
from ha_mcp_engineering.tools.compatibility import _as_shown, stored_config_hash  # noqa: E402

SHA256 = "ab32164bf0f56b544b294e21dc7e2bb9cb07b3eb80d3a2855df4a6082adb97a8"
BASELINE = (ROOT / "tests/fixtures/hamcp779_reply_baseline.json").read_bytes()
MARKER = "[REDACTED:token]"
# The kinds this mask finds. The credential rules ran before it.
MASKED = tuple(KINDS[name][1] for name in (
    "known", "known_phrase", "wrapped", "wrapped_spaces", "phrase_joined",
    "phrase_wrapped", "github", "github_fine", "sk", "sk_project", "generated_path",
))
CAPITALS = "MadeUp9TargetName"


class ReplyCase(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.configure(KNOWN)


class BaselineTests(ReplyCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(hashlib.sha256(BASELINE).hexdigest(), SHA256)
        self.data = json.loads(BASELINE)
        self.assertEqual([row["text"] for row in self.data["texts"]], [text for _n, text, _s in cases()])

    def test_a_text_as_value_and_as_key(self) -> None:
        for (name, text, secrets), row in zip(cases(), self.data["texts"], strict=True):
            with self.subTest(name=name):
                old, new = row["reply"], json.loads(dump_json(value_of(text)))
                [key] = new["keyed"]
                self.assertEqual({new["value"], new["list"][0], key}, {new["value"]})
                self.assertEqual((new["list"][1], new["keyed"][key]), (7, "x"))
                was, now = visible(text, old["value"]), visible(text, new["value"])
                for place, char in enumerate(text):
                    if now[place] and not was[place] and not char.isspace():
                        self.fail(f"hidden before, shown now: {new['value']!r}")
                for secret in secrets:
                    if squashed(secret) not in map(squashed, MASKED):
                        continue
                    self.assertNotIn(squashed(secret), squashed(new["value"]))
                if not any(squashed(secret) in squashed(text) for secret in MASKED):
                    self.assertEqual(new, old)

    def test_a_mapping_whose_keys_read_alike(self) -> None:
        withheld = {
            "alike before", "alike before, not now", "alike only now",
            "wrapped and as written", "alike in both", "three", "a marker beside it",
        }
        for name, (known, keys) in MAPPINGS.items():
            with self.subTest(name=name):
                secret_set.configure(known)
                reply = json.loads(dump_json(mapping_of(keys)))
                self.assertEqual(reply["beside"], {"kept": 1})
                [made] = reply["made"]["deep"]
                self.assertEqual(made == MARKER, name in withheld, made)
                if self.data["mappings"][name]["made"]["deep"] == [MARKER]:
                    self.assertEqual(made, MARKER)
        self.assertEqual(made, {"plain": 1, "other": 1})

    def test_the_overlap_case_is_the_one_meant(self) -> None:
        secret_set.configure(OVERLAP)
        first, second = MAPPINGS["alike before, not now"][1]
        self.assertEqual((shown(first), shown(second)), (MARKER, MARKER + "Xabcd"))


class TreeTests(ReplyCase):
    def test_every_place_of_a_reply(self) -> None:
        class Text(str):
            def __str__(self) -> str:
                return "harmless"

        for secret in MASKED:
            if secret == PATH_TOKEN:
                secret = "/private_" + secret
            made = {
                "row": [{"deep": (secret, "kept")}, Text(secret), PurePosixPath(secret)],
                "keyed": {secret: {"next to it": 5}}, "text": f"it read {secret} , then stopped",
            }
            before = deepcopy(made)
            reply = dump_json(made)
            with self.subTest(secret=secret):
                self.assertNotIn(squashed(secret), squashed(json.loads(json.dumps(reply)).replace("\\n", "").replace("\\t", "")))
                self.assertEqual(reply.count(MARKER), 5, reply)
                self.assertEqual(made, before)
                read = json.loads(reply)
                self.assertEqual(read["row"][0]["deep"][1], "kept")
                self.assertEqual(list(read["keyed"].values()), [{"next to it": 5}])
                self.assertTrue(read["text"].startswith("it read "))
                self.assertTrue(read["text"].endswith(" , then stopped"))

    def test_a_generated_path_that_ends_at_a_known_secret(self) -> None:
        for behind in (ACCESS, "Zq9-made-up-\n    access-secret", ACCESS + SK):
            with self.subTest(behind=behind):
                self.assertEqual(shown(f"/private_{PATH_TOKEN}{behind} here"), "/[REDACTED:token] here")

    def test_a_configured_path_beside_a_new_find(self) -> None:
        self.addCleanup(secret_paths.reset)
        secret_paths.configure("http://made-host:9583/made-Up7path/mcp")
        text = f"see /made-Up7path/mcp and {KINDS['wrapped'][0]} here"
        self.assertNotIn("made-Up7path", shown(text))
        self.assertEqual(shown(text), f"see /{MARKER}/mcp and {MARKER} here")

    def test_a_generated_path_beside_a_known_secret_reads_as_before(self) -> None:
        # Nothing new is found, so the two markers of the earlier mask stay.
        secret_set.configure((".made-up-end-part",))
        path = "/private_" + PATH_TOKEN
        self.assertEqual(shown(f"see {path}.made-up-end-part here"), f"see /{MARKER}{MARKER} here")

    def test_what_holds_nothing_is_returned_itself(self) -> None:
        made = {"a": [1, 2.5, None, True, ("b", {"c": "d"})], "path": PurePosixPath("/hall"), "e": {}}
        self.assertIs(shown(made), made)
        self.assertIs(shown("The hall lamp was on."), shown("The hall lamp was on."))
        clean, other = {"kept": [1]}, ["kept too"]
        dirty = {"clean": clean, "dirty": [ACCESS, other], "pair": (GITHUB, 1)}
        copy = shown(dirty)
        self.assertIs(copy["clean"], clean)
        self.assertIs(copy["dirty"][1], other)
        self.assertEqual(copy["pair"], (MARKER, 1))
        self.assertEqual(dirty, {"clean": {"kept": [1]}, "dirty": [ACCESS, ["kept too"]], "pair": (GITHUB, 1)})

    def test_equal_keys_of_two_readings_are_no_change(self) -> None:
        # Two readings give two equal key objects. A page says that a value is
        # hidden when its shown copy is another object.
        def twice(first: dict, second: dict) -> list:
            return [json.loads(json.dumps(first)), {"in": [json.loads(json.dumps(second))]}]

        long = "Made up " + "x" * 220
        made = twice({"friendly_name": long, "9": 1}, {"friendly_name": long + "y", "9": {"9": 2}})
        self.assertIsNot(*(next(iter(row)) for row in (made[0], made[1]["in"][0])))
        self.assertIs(shown(made), made)
        for pair in (made, tuple(made)):
            page = approval_web._render_projection_snapshot({"state": "value", "value": pair})
            self.assertNotIn("hidden here", page)
            self.assertIn(long, page)
            self.assertFalse(approval_web._hides_a_value({"state": "value", "value": pair}))
        # The same with something to hide, as a value and as a key.
        for first, second in (
            ({"friendly_name": long}, {"friendly_name": f"{long} {GITHUB}"}),
            ({"friendly_name": f"{long} {GITHUB}"}, {"friendly_name": long}),
            ({"friendly_name": long, GITHUB: 1}, {"friendly_name": long, GITHUB: 2}),
        ):
            made = twice(first, second)
            before = deepcopy(made)
            snapshot = {"state": "value", "value": made}
            page = approval_web._render_projection_snapshot(snapshot)
            self.assertIn("A secret is hidden here", page)
            self.assertNotIn(GITHUB, page)
            self.assertIn(MARKER, page)
            self.assertTrue(approval_web._hides_a_value(snapshot))
            self.assertEqual(made, before)

    def test_a_value_that_is_too_deep_is_withheld(self) -> None:
        made = GITHUB
        for _step in range(205):
            made = [made]
        self.assertNotIn(GITHUB, dump_json(made))
        inner = shown(made)
        for _step in range(201):
            [inner] = inner
        self.assertEqual(inner, MARKER)

    def test_the_keys_of_many_rows_are_read_once(self) -> None:
        rows = [{"entity_id": index, "state": index, GITHUB: index} for index in range(300)]
        calls: list[str] = []
        real = responses._ExitMask.both

        def counted(mask, text, paths=True):
            calls.append(text)
            return real(mask, text, paths)

        with patch.object(responses._ExitMask, "both", counted):
            answer = shown(rows)
        self.assertEqual(sorted(calls), sorted(["entity_id", "state", GITHUB]))
        self.assertEqual(answer[299], {"entity_id": 299, "state": 299, MARKER: 299})
        # More different keys than are kept: every one is still masked.
        with patch.object(responses, "_KEY_MEMO", 2):
            many = shown([{f"{name} {GITHUB}": 1} for name in range(9)])
        self.assertEqual(many, [{f"{name} {MARKER}": 1} for name in range(9)])

    def test_a_secret_configured_later_is_hidden_from_then_on(self) -> None:
        self.assertEqual(shown(CAPITALS), CAPITALS)
        secret_set.configure((*KNOWN, CAPITALS))
        self.assertEqual(shown(CAPITALS), MARKER)
        secret_set.reset()
        self.assertEqual(shown([CAPITALS, ACCESS]), [CAPITALS, ACCESS])

    def test_a_reply_is_measured_as_it_is_shown(self) -> None:
        # Too long as it came, but not as it leaves: nothing is left out.
        made = {"rows": [{"note": SK_PROJECT, "n": index} for index in range(9)]}
        limit = 500
        self.assertGreater(len(json.dumps(made)), limit)
        reply, cut = responses.dump_json_with_truncation(made, limit)
        self.assertFalse(cut)
        self.assertEqual(json.loads(reply), {"rows": [{"note": MARKER, "n": index} for index in range(9)]})

    def test_a_secret_across_the_size_bound_shows_no_part(self) -> None:
        for secret in MASKED:
            text = "/private_" + secret if secret == PATH_TOKEN else secret
            for lead in range(0, 700, 37):
                made = {
                    "success": True, "operation": "made_up", "summary": "a" * lead + " " + text,
                    "data": {"rows": [{"note": "b" * lead + " " + text + " " + "c" * 90}] * 4},
                }
                for limit in (300, 700):
                    reply = dump_json(made, limit)
                    self.assertLessEqual(len(reply), limit)
                    bare = squashed(reply.replace("\\n", "").replace("\\t", ""))
                    for start in range(len(squashed(secret)) - 7):
                        self.assertNotIn(squashed(secret)[start:start + 8], bare)


class ShortPathTests(ReplyCase):
    """A configured path can be shorter, as it reads, than any other secret."""

    def configure(self, encoded: str) -> None:
        self.addCleanup(secret_paths.reset)
        secret_paths.configure(f"http://synthetic.invalid/{encoded}/mcp")

    # The path as the setting spells it -> as it reads: two to seven characters.
    SHORT_PATHS = {
        "%41%42%43": "/ABC", "%41%3C%42": "/A<B", "%C3%A9%C3%A8": "/\u00e9\u00e8",
        "%41%42%43%44%45%46": "/ABCDEF",
        **{f"%41%{ord(char):02X}%42": f"/A{char}B" for char in "\b\t\n\f\r"},
    }

    def test_it_is_hidden_as_value_key_and_list_item(self) -> None:
        for encoded, text in self.SHORT_PATHS.items():
            self.assertLess(len(text), secret_set.MIN_LENGTH)
            self.configure(encoded)
            for place, body, hidden in (
                ("value", {"value": text, "plain": "ABC"}, {"value": MARKER, "plain": "ABC"}),
                ("key", {"value": {text: "x"}}, {"value": {MARKER: "x"}}),
                ("list item", {"value": [text, 7]}, {"value": [MARKER, 7]}),
            ):
                with self.subTest(text=text, place=place, read="shown"):
                    self.assertEqual(shown(body), hidden)
                with self.subTest(text=text, place=place, read="reply"):
                    self.assertEqual(json.loads(dump_json(body)), hidden)
                # A page of rows is measured by this text.
                with self.subTest(text=text, place=place, read="measured"):
                    self.assertEqual(_as_shown(body, "value"), hidden)

    def test_two_keys_that_become_one_are_not_merged(self) -> None:
        self.configure("%41%42%43")
        reply = json.loads(dump_json({"/ABC": "first", "/%41%42%43": "second"}))
        self.assertEqual(reply, MARKER)

    def test_two_keys_alike_only_under_the_earlier_mask_are_not_merged(self) -> None:
        self.configure("%41%42%43")
        secret_set.configure(("12345678", "45678;ab"))
        first, second = "/ABC;ab", "12345678;ab"
        self.assertLess(len(first), secret_set.MIN_LENGTH)
        # The two read differently now. The earlier mask made one key of them.
        self.assertEqual(shown([first, second]), [MARKER + ";ab", MARKER])
        self.assertEqual(shown({first: "first", second: "second"}), MARKER)
        self.assertEqual(json.loads(dump_json({first: "first", second: "second"})), MARKER)

    def test_a_secret_of_exactly_the_shortest_length_is_hidden(self) -> None:
        text = "Ab3dEf6h"
        self.assertEqual(len(text), secret_set.MIN_LENGTH)
        # The second one has the shortest length only without its space.
        for secret in (text, "Ab3d Ef6h"):
            secret_set.configure((secret,))
            with self.subTest(secret=secret, read="shown"):
                self.assertEqual(shown(text), MARKER)
            with self.subTest(secret=secret, read="page"):
                self.assertEqual(approval_web._shown(text), MARKER)
            with self.subTest(secret=secret, read="a value is hidden"):
                self.assertTrue(approval_web._hides_a_value({"state": "value", "value": text}))
            with self.subTest(secret=secret, read="reply"):
                self.assertEqual(json.loads(dump_json({"x": text})), {"x": MARKER})

    def test_the_approval_page_hides_it_and_says_so(self) -> None:
        empty = {"state": "absent"}
        for encoded, text in self.SHORT_PATHS.items():
            self.configure(encoded)
            snapshot = {"state": "value", "value": text}
            with self.subTest(text=text, read="a value is hidden"):
                self.assertTrue(approval_web._hides_a_value(snapshot))
            with self.subTest(text=text, read="snapshot"):
                page = html.unescape(approval_web._render_projection_snapshot(snapshot))
                self.assertIn(MARKER, page)
                self.assertNotIn(json.dumps(text, ensure_ascii=False), page)
            with self.subTest(text=text, read="path"):
                path = "/" + text.replace("/", "~1")
                self.assertEqual(approval_web._shown_path(path), ("/" + MARKER, True))
            with self.subTest(text=text, read="page"):
                page = approval_web._render_complete_dashboard_projection([{
                    "operation_id": "made-up", "operation": "replace", "path": "/title",
                    "previous": empty, "proposed": snapshot,
                }])
                self.assertNotIn("displayed completely", page)

    def test_other_short_texts_are_returned_themselves(self) -> None:
        self.configure("%41%42%43")
        for text in ("", "x", "ABC", "/AB", "/abc", "a: b"):
            with self.subTest(text=text):
                self.assertIs(shown(text), text)
                self.assertFalse(approval_web._hides_a_value({"state": "value", "value": text}))
        body = {"alias": "lamp", "n": [1, "on"]}
        self.assertIs(shown(body), body)


class LockKeyTests(ReplyCase):
    """A lock key holds its target in lower case."""

    def setUp(self) -> None:
        super().setUp()
        secret_set.configure((*KNOWN, CAPITALS))

    def test_the_target_is_hidden_and_the_prefix_stays(self) -> None:
        for target, answer in (
            (ACCESS.lower(), MARKER),
            (CAPITALS.lower(), MARKER),
            ("".join(PHRASE.split()), MARKER),
            (GITHUB.lower(), MARKER),
            (SK.lower(), MARKER),
            (SK_PROJECT, MARKER),
            (f"hall_{ACCESS.lower()}_two", f"hall_{MARKER}_two"),
            (f"hall.{SK.lower()}", f"hall.{MARKER}"),
            (f"{CAPITALS.lower()}.{ACCESS.lower()}", f"{MARKER}.{MARKER}"),
        ):
            with self.subTest(target=target):
                key, masked = f"automation:{target}", f"automation:{answer}"
                self.assertEqual(shown(key), masked)
                reply = json.loads(dump_json({"keys": [key], "rows": {key: {"generation": 3}}}))
                self.assertEqual(reply, {"keys": [masked], "rows": {masked: {"generation": 3}}})

    def test_a_phrase_with_capitals(self) -> None:
        # A lock key holds no whitespace, so the phrase stands in it joined.
        secret_set.configure(("Made Up Phrase 9x",))
        self.assertEqual(shown("automation:madeupphrase9x"), f"automation:{MARKER}")

    def test_two_keys_that_read_alike_are_withheld(self) -> None:
        made = {f"automation:{ACCESS.lower()}": 1, f"automation:{SK.lower()}": 2}
        self.assertEqual(shown({"rows": made, "n": 1}), {"rows": MARKER, "n": 1})

    def test_nothing_else_is_read_that_way(self) -> None:
        long = "a" * 230
        for text in (
            "automation:hall_lamp", "automation:sk-" + "a" * 30, "automation:sk-" + "1" * 30,
            "automation:sk-ab3cd4ef5gh6", "automation:sk-" + "ab3cd4ef5-gh6jk7lm8np9",
            "automation:sk-dehnungs-und-streckuebungen",
            # No lock key: a longer text, no prefix, a second colon, a capital
            # letter in the prefix, a target over the limit.
            f"see automation:{ACCESS.lower()}", f"automation:{ACCESS.lower()} ", ACCESS.lower(),
            f"automation:{CAPITALS.lower()}:4", f"Automation:{CAPITALS.lower()}", SK.lower(),
            f"automation:{long}_{CAPITALS.lower()}_{CAPITALS.lower()}",
            # The prefix is never hidden.
            f"{CAPITALS.lower()}:hall_lamp",
        ):
            with self.subTest(text=text):
                self.assertEqual(shown(text), text)
                self.assertEqual(shown({text: 1}), {text: 1})


class ConfigHashTests(ReplyCase):
    """A hash of a text that the reply hides would let a reader test guesses."""

    def test_no_hash_where_the_reply_hides_a_text(self) -> None:
        for text in (text for text, secret, _old in KINDS.values() if secret in MASKED):
            for body in ({"alias": "Made up " + text}, {"alias": "x", "data": {text: 1}},
                         {"alias": "x", "sequence": [{"message": text}]}):
                with self.subTest(body=body):
                    self.assertIn(MARKER, dump_json(body))
                    self.assertEqual(stored_config_hash(body), (None, "redacted"))

    def test_no_hash_where_a_number_holds_a_known_secret(self) -> None:
        secret_set.configure(("90817263",))
        body = {"alias": "Made up", "delay": 1908172635}
        self.assertEqual(json.loads(dump_json(body)), MARKER)
        self.assertEqual(stored_config_hash(body), (None, "redacted"))

    def test_other_bodies_keep_their_hash(self) -> None:
        for body in ({"alias": "Made up hall lamp"}, {"alias": "x", "note": MARKER}, {"n": 90817263}):
            with self.subTest(body=body):
                text = json.dumps(body, sort_keys=True, separators=(",", ":"))
                self.assertEqual(json.loads(dump_json(body)), body)
                self.assertEqual(
                    stored_config_hash(body), (hashlib.sha256(text.encode()).hexdigest()[:16], None))


class ExecutionTaskTests(StoredCase):
    async def test_the_task_reply_hides_the_target_in_its_keys(self) -> None:
        self.configure((ACCESS, PHRASE))
        await self.open(STORES["held"])
        # A name that became a secret while the add-on ran.
        late = "Made9-Up-Target-Name"
        secret_set.configure((ACCESS, PHRASE, late))
        before = files(self.store)
        seen = {}
        with patch.object(tools.GOVERNANCE, "service", self.service):
            for item in self.runtime.reconciliation_items():
                target = item["target"].removeprefix("automation:")
                task_id = self.runtime.children.declaration(item["child_id"])["public_task_id"]
                raw = self.service.get_execution_task(task_id)
                seen[target] = (raw, await tools.get_execution_task(task_id))
        self.assertEqual(len(seen), 4)
        self.assertEqual(files(self.store), before)
        for target, (raw, reply) in seen.items():
            with self.subTest(target=target):
                key = f"automation:{target.lower()}"
                self.assertIn(key, json.dumps(raw))
                self.assertIn('"selective_hold_keys"', reply)
                if target == "ordinary_target":
                    self.assertIn(key, reply)
                    self.assertNotIn("REDACTED", reply)
                    continue
                self.assertNotIn(target.lower(), reply.lower())
                self.assertRegex(re.sub(r"\s+", "", reply), re.escape(f'"selective_hold_keys":["automation:{MARKER}"]'))


if __name__ == "__main__":
    unittest.main()
