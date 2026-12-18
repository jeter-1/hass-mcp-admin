"""HAMCP-790, HAMCP-794 and R-S1-6 A: mapping keys that collide are withheld.

The 2.19 S1 subset (D100b). A mapping whose keys render to the same text
lost one entry unseen: the strict and stored-plan sanitizers overwrote it
(790), and ``sanitize_context`` cut keys to 64 characters and kept the last
(R-S1-6). Now:

- G6b: the sanitizers withhold the whole mapping as ``[REDACTED:token]``
  once two keys collide. The loop still sanitizes every value, so counts and
  categories are at least base's; the mapping is counted once more.
- G7 (794): the collision marker and the withheld-mapping marker join the
  request's identity record, so a second pass keeps the text and recounts
  nothing.
- G16: ``sanitize_context`` and the configuration caller context withhold
  every entry whose truncated key collides, a third one included.

Synthetic values only. No live Home Assistant.
"""

from __future__ import annotations

from itertools import permutations
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering import sanitization as S  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    _sanitize_configuration_caller_context,
)
from ha_mcp_engineering.governance.validation import sanitize_context  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json  # noqa: E402

ALPHA = "synthetic790alpha"
BRAVO = "synthetic790bravo"
CHARLIE = "synthetic790charlie"
KNOWN = (ALPHA, BRAVO, CHARLIE)
WITHHELD = "[REDACTED:token]"
# Two keys the known-secret rule renders alike: "k-[REDACTED:token]".
LEFT = f"k-{ALPHA}"
RIGHT = f"k-{BRAVO}"
THIRD = f"k-{CHARLIE}"


def strict(value, registry=None):
    return S.sanitize_untrusted_data(value, known_secrets=KNOWN, registry=registry)


def stored(value):
    return S.rescan_stored_plan(value, known_secrets=KNOWN)


PASSES = (("strict", strict), ("stored", stored))


class MappingCollisionTests(unittest.TestCase):
    """G6b: both sanitizer passes, through to the serialized text."""

    def assert_withheld(self, result, *needles):
        self.assertEqual(result.value, WITHHELD)
        rendered = json.dumps(result.value)
        for needle in needles:
            self.assertNotIn(needle, rendered)

    def test_a_collision_the_rule_creates_withholds_the_mapping(self):
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run({LEFT: "needle790left", RIGHT: "needle790right"})
                self.assert_withheld(result, "needle790left", "needle790right")
                # Two keys redacted, then the mapping once.
                self.assertEqual(result.redacted_field_count, 3)
                self.assertEqual(result.redaction_categories, ("token",))

    def test_the_order_of_the_keys_does_not_matter(self):
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                forward = run({LEFT: "needle790left", RIGHT: "needle790right"})
                reverse = run({RIGHT: "needle790right", LEFT: "needle790left"})
                self.assertEqual(forward, reverse)
                self.assert_withheld(reverse, "needle790left", "needle790right")

    def test_a_nested_collision_withholds_only_its_own_mapping(self):
        value = {
            "outer": {
                "inner": {LEFT: "needle790left", RIGHT: {"password": "needle790pw"}},
                "sibling": "kept790",
            },
            "deeper": {"one": {"two": {LEFT: 1, RIGHT: 2}, "beside": "kept790b"}},
            "top": "kept790t",
        }
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run(value)
                self.assertEqual(result.value, {
                    "outer": {"inner": WITHHELD, "sibling": "kept790"},
                    "deeper": {"one": {"two": WITHHELD, "beside": "kept790b"}},
                    "top": "kept790t",
                })
                rendered = json.dumps(result.value)
                for needle in ("needle790left", "needle790pw"):
                    self.assertNotIn(needle, rendered)
                # The withheld entry's own password is still counted.
                self.assertIn("password", result.redaction_categories)

    def test_three_keys_that_render_alike_withhold_their_mapping_in_any_order(self):
        # S1-R1-01: a third colliding key, nested, through to the serialized text.
        entries = ((LEFT, "needle790left"), (RIGHT, "needle790right"), (THIRD, "needle790third"))
        for order in permutations(entries):
            value = {"outer": {"inner": dict(order), "sibling": "kept790"}, "top": "kept790t"}
            for name, run in PASSES:
                with self.subTest(sanitizer=name, order=[key for key, _ in order]):
                    result = run(value)
                    self.assertEqual(result.value, {
                        "outer": {"inner": WITHHELD, "sibling": "kept790"},
                        "top": "kept790t",
                    })
                    # Three keys redacted, then the mapping once.
                    self.assertEqual(result.redacted_field_count, 4)
                    self.assertEqual(result.redaction_categories, ("token",))
                    rendered = dump_json(result.value)
                    self.assertEqual(json.loads(rendered), result.value)
                    for needle in ("needle790left", "needle790right", "needle790third"):
                        self.assertNotIn(needle, rendered)

    def test_counts_are_at_least_base_when_the_collision_comes_first(self):
        # Base sanitized every value and kept the last colliding entry; it
        # counted the four keys and values below. The withheld mapping adds one.
        value = {LEFT: 1, RIGHT: 2, "password": "needle790pw", "note": f"x {ALPHA}"}
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run(value)
                self.assertEqual(result.value, WITHHELD)
                self.assertEqual(result.redacted_field_count, 5)
                self.assertEqual(result.redaction_categories, ("password", "token"))

    def test_marker_keys_that_collide_keep_their_collision_count(self):
        result = strict({"[REDACTED:token]": "needle790a", "[REDACTED:password]": "needle790b"})
        self.assert_withheld(result, "needle790a", "needle790b")
        self.assertEqual(result.marker_collision_count, 2)
        self.assertEqual(result.redacted_field_count, 3)
        self.assertEqual(
            result.redaction_categories, (S.MARKER_COLLISION_CATEGORY, "token")
        )

    def test_a_stored_marker_key_collides_with_a_redacted_key(self):
        for value in (
            {WITHHELD: "needle790a", ALPHA: "needle790b"},
            # The repeated-marker fold makes the second key read as the first.
            {WITHHELD: "needle790a", f"{WITHHELD}{ALPHA}": "needle790b"},
        ):
            with self.subTest(value=list(value)):
                result = stored(value)
                self.assert_withheld(result, "needle790a", "needle790b")
                self.assertEqual(result.redacted_field_count, 2)

    def test_several_collisions_in_one_mapping_withhold_it_once(self):
        value = {LEFT: 1, RIGHT: 2, f"m-{ALPHA}-n": 3, f"m-{BRAVO}-n": 4}
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run(value)
                self.assertEqual(result.value, WITHHELD)
                self.assertEqual(result.redacted_field_count, 5)

    def test_an_int_key_and_its_text_collide(self):
        # JSON renders both as "1"; keeping one would drop the other.
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run({1: "needle790int", "1": "needle790str"})
                self.assert_withheld(result, "needle790int", "needle790str")
                self.assertEqual(result.redacted_field_count, 1)

    def test_distinct_keys_are_unchanged(self):
        value = {LEFT: "kept790", "other": {"inner": "kept790b"}, 1: "one", "2": "two"}
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run(value)
                self.assertEqual(result.value, {
                    "k-[REDACTED:token]": "kept790",
                    "other": {"inner": "kept790b"},
                    "1": "one",
                    "2": "two",
                })
                self.assertEqual(result.redacted_field_count, 1)

    def test_a_collision_inside_a_list_withholds_that_item(self):
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run([{"plain": 1}, {LEFT: 1, RIGHT: 2}])
                self.assertEqual(result.value, [{"plain": 1}, WITHHELD])

    def test_a_later_marker_look_alike_is_still_counted_as_a_collision(self):
        # PR776-R1-02: the entries after an early collision are still scanned.
        for name, run in PASSES:
            with self.subTest(sanitizer=name):
                result = run({LEFT: 1, RIGHT: 2, "note": "[REDACTED:token]"})
                self.assertEqual(result.value, WITHHELD)
                if name == "strict":
                    self.assertEqual(result.marker_collision_count, 1)
                    self.assertEqual(result.redacted_field_count, 4)


class CollidingBranchTests(unittest.TestCase):
    """PR776-R1-01: every branch of the mapping loop joins the collision check.

    Each test puts the second colliding entry on one branch other than the
    plain value scan: a preserved reference marker, a sensitive key, and a
    scan that fails.
    """

    def test_a_preserved_reference_marker_entry_collides(self):
        preserve = S.ReferenceMarkerRegistry()
        minted = preserve.mint(kind="secret", name="synthetic_790_ref")
        for value in ({LEFT: "needle790left", RIGHT: minted},
                      {RIGHT: minted, LEFT: "needle790left"}):
            with self.subTest(order=list(value)):
                result = S.sanitize_untrusted_data(
                    value, known_secrets=KNOWN, preserve_reference_markers=preserve)
                self.assertEqual(result.value, WITHHELD)
                self.assertNotIn("needle790left", json.dumps(result.value))
                # Two keys redacted, then the mapping once.
                self.assertEqual(result.redacted_field_count, 3)
                self.assertEqual(result.redaction_categories, ("token",))

    def test_a_sensitive_key_entry_collides(self):
        # max_string=5 cuts both keys to "passw...", and the second one is a
        # sensitive key, so its value is never scanned.
        for value in ({"passwx": "needle790", "password": "needle790pw"},
                      {"password": "needle790pw", "passwx": "needle790"}):
            for name, sanitize in (("strict", S.sanitize_untrusted_data),
                                   ("stored", S.rescan_stored_plan)):
                with self.subTest(sanitizer=name, order=list(value)):
                    result = sanitize(value, known_secrets=KNOWN, max_string=5)
                    self.assertEqual(result.value, WITHHELD)
                    self.assertEqual(result.redacted_field_count, 2)
                    self.assertEqual(result.redaction_categories, ("password", "token"))

    def test_an_entry_whose_value_scan_fails_collides(self):
        original = S._Sanitizer.sanitize

        def failing(self, value, path=()):
            if value == "BOOM790":
                raise RuntimeError("synthetic scan failure")
            return original(self, value, path)

        for value in ({LEFT: "needle790left", RIGHT: "BOOM790"},
                      {RIGHT: "BOOM790", LEFT: "needle790left"}):
            with self.subTest(order=list(value)), \
                    mock.patch.object(S._Sanitizer, "sanitize", failing):
                result = strict(value)
                self.assertEqual(result.value, WITHHELD)
                self.assertTrue(result.failed_closed)
                # Two keys, the failure, then the mapping once.
                self.assertEqual(result.redacted_field_count, 4)
                self.assertEqual(
                    result.redaction_categories, ("sanitization_failure", "token"))

    def test_two_keys_whose_scan_fails_collide(self):
        # Both keys are withheld as the failure marker, which reads alike.
        def failing(self, text):
            raise RuntimeError("synthetic scan failure")

        with mock.patch.object(S._Sanitizer, "_sanitize_string", failing):
            result = strict({"a": 1, "b": 2})
        self.assertEqual(result.value, WITHHELD)
        self.assertTrue(result.failed_closed)
        self.assertEqual(result.redacted_field_count, 3)
        self.assertEqual(result.redaction_categories, ("sanitization_failure", "token"))


class IdentityTests(unittest.TestCase):
    """G7 (794): Engineering's markers are kept by identity, never recounted."""

    def test_a_collision_marker_is_registered_and_not_recounted(self):
        registry = S.ReferenceMarkerRegistry()
        first = strict({"note": "[REDACTED:token]"}, registry)
        self.assertEqual(first.value, {"note": S.MARKER_COLLISION})
        self.assertEqual(first.marker_collision_count, 1)
        self.assertTrue(registry.output(first.value["note"], KNOWN))
        second = strict(first.value, registry)
        self.assertEqual(second.value, first.value)
        self.assertIs(second.value["note"], first.value["note"])
        self.assertEqual(second.marker_collision_count, 0)
        self.assertEqual(second.redacted_field_count, 0)
        self.assertEqual(second.redaction_categories, ())

    def test_a_collision_marker_without_the_record_is_scanned_again(self):
        first = strict({"note": "[REDACTED:token]"})
        second = strict(first.value)
        self.assertEqual(second.value, first.value)
        self.assertEqual(second.marker_collision_count, 1)

    def test_a_withheld_mapping_marker_is_registered_and_not_recounted(self):
        registry = S.ReferenceMarkerRegistry()
        first = strict({"outer": {LEFT: 1, RIGHT: 2}}, registry)
        self.assertEqual(first.value, {"outer": WITHHELD})
        self.assertTrue(registry.output(first.value["outer"], KNOWN))
        second = strict(first.value, registry)
        self.assertIs(second.value["outer"], first.value["outer"])
        self.assertEqual(second.redacted_field_count, 0)
        self.assertEqual(second.marker_collision_count, 0)

    def test_equal_text_that_is_not_the_registered_object_is_scanned(self):
        # PR776-R1-02: the record keeps Engineering's own object, not its text.
        registry = S.ReferenceMarkerRegistry()
        first = strict({"outer": {LEFT: 1, RIGHT: 2}}, registry)
        look_alike = "".join(["[REDACTED:", "token]"])
        self.assertEqual(look_alike, first.value["outer"])
        self.assertIsNot(look_alike, first.value["outer"])
        self.assertFalse(registry.output(look_alike, KNOWN))
        second = strict({"outer": look_alike}, registry)
        self.assertEqual(second.value, {"outer": S.MARKER_COLLISION})
        self.assertEqual(second.marker_collision_count, 1)


class TruncatedKeyTests(unittest.TestCase):
    """G16 (R-S1-6 A): a truncated key that collides withholds its whole group."""

    FIRST = "a" * 64 + "1"
    SECOND = "a" * 64 + "2"
    THIRD = "a" * 64 + "3"
    LONG = "b" * 70

    def screens(self):
        return (
            ("sanitize_context", lambda context: sanitize_context(context, KNOWN)),
            ("caller_context", lambda context: _sanitize_configuration_caller_context(
                context, known_secrets=KNOWN)),
        )

    def test_two_keys_that_share_their_first_64_characters_are_both_withheld(self):
        for name, screen in self.screens():
            with self.subTest(screen=name):
                self.assertEqual(
                    screen({self.FIRST: "one", "kept": "yes", self.SECOND: "two"}),
                    {"kept": "yes"},
                )

    def test_a_third_key_does_not_bring_the_group_back(self):
        for name, screen in self.screens():
            with self.subTest(screen=name):
                self.assertEqual(
                    screen({self.FIRST: "one", self.SECOND: "two", self.THIRD: "three"}),
                    {},
                )

    def test_an_int_key_and_its_text_are_both_withheld(self):
        for name, screen in self.screens():
            with self.subTest(screen=name):
                self.assertEqual(screen({1: "one", "1": "two", "kept": 3}), {"kept": 3})

    def test_a_long_key_that_collides_with_nothing_is_truncated_as_before(self):
        for name, screen in self.screens():
            with self.subTest(screen=name):
                self.assertEqual(
                    screen({self.LONG: "kept", "short": 1}),
                    {"b" * 64: "kept", "short": 1},
                )

    def test_a_screened_out_entry_does_not_join_a_group(self):
        # The secret-bearing entry is never written, so the other one is
        # kept under its truncated key, as in base.
        for name, screen in self.screens():
            with self.subTest(screen=name):
                self.assertEqual(
                    screen({self.FIRST: f"x {ALPHA}", self.SECOND: "two"}),
                    {"a" * 64: "two"},
                )
                # PR776-R1-02: in either order.
                self.assertEqual(
                    screen({self.SECOND: "two", self.FIRST: f"x {ALPHA}"}),
                    {"a" * 64: "two"},
                )

    def test_a_non_scalar_entry_does_not_join_a_group(self):
        # PR776-R1-02: a non-scalar entry is never written, as in base.
        for name, screen in self.screens():
            for value in ({self.FIRST: "one", self.SECOND: {"nested": 1}},
                          {self.SECOND: ["nested"], self.FIRST: "one"}):
                with self.subTest(screen=name, order=list(value)):
                    self.assertEqual(screen(value), {"a" * 64: "one"})


if __name__ == "__main__":
    unittest.main()
