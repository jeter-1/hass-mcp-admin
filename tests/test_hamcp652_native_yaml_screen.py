"""HAMCP-652: the native ``ha_config_get_yaml`` keeps the H4 screen properties.

The end-to-end H4 tests in ``test_hamcp162_h4_pipeline`` drove the delegated
reader, which is retired. The screen itself (``search/yaml_redaction``) is the
one the native tool uses, and its unit matrix and coverage tests stay in that
module. These tests pin the user-visible properties through the native tool
itself, on a synthetic mount:

- an opaque or PEM-shaped mapping key never leaves, at any nesting, with the
  199/200/201 boundary, lowercase PEM, lookalike markers and encoded keys;
- a wrapped base64 body under an innocent key is withheld, in a value and in a
  list item, and the same text on one line is the control;
- ordinary multi-line prose and ordinary keys stay visible, with nothing redacted;
- a planted configured secret never appears in any field of the reply.

Every secret is built at runtime by ``hamcp162_synthetic``; no live Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

import hamcp162_synthetic as syn  # noqa: E402
from test_hamcp642_yaml_config_tool import call  # noqa: E402


def read(value, *, known=()):
    """Read ``synthetic`` from a one-key configuration holding ``value``."""

    files = {"configuration.yaml": "synthetic: " + json.dumps(value) + "\nname: kitchen\n"}
    reply, _opened, _audit = call(files, {"yaml_path": "synthetic"}, known=tuple(known))
    return reply


def serialized(reply) -> str:
    return json.dumps(reply, ensure_ascii=False)


def absent(needle: str, reply) -> bool:
    return needle.casefold() not in serialized(reply).casefold()


class OpaqueAndPemKeys(unittest.TestCase):
    def shapes(self):
        blob = syn.opaque(220)
        pem = syn.pem("CERTIFICATE", "synthetic", lower=True).rsplit("\n", 1)[0]
        return [
            ("direct", {blob: 1}, blob),
            ("nested", {"outer": {blob: 1}}, blob),
            ("list", [{blob: 1}], blob),
            ("lookalike", {"[ɍedacted:" + blob + "]": 1}, blob),
            ("pem", {pem: 1}, pem),
        ]

    def test_the_five_h4_key_shapes_never_leave(self):
        for name, value, needle in self.shapes():
            with self.subTest(shape=name):
                reply = read(value)
                self.assertTrue(reply["success"], reply)
                self.assertTrue(absent(needle, reply))
                self.assertGreater(reply["data"]["redaction"]["redacted_field_count"], 0)

    def test_the_boundary_nesting_unlisted_pem_and_controls(self):
        blob = syn.opaque(220)
        lower_pem = syn.pem("CERTIFICATE", "synthetic", lower=True)
        cases = []
        for length in (199, 200, 201):
            key = syn.opaque(length)
            cases.append((f"boundary_{length}", {key: 1}, key, length < 200))
            cases.append((f"boundary_{length}_nested", {"a": [{"b": {key: 1}}]}, key, length < 200))
        for name, wrapped in (("unlisted_r", "[ɍedacted:" + blob + "]"),
                              ("unlisted_small_capital", "(ʀedacted " + blob + ")"),
                              ("unlisted_list", "<ɍedacted>" + blob)):
            cases.append((name, {"a": [{wrapped: 1}]}, blob, False))
        cases += [
            ("pem_lower_key", {lower_pem: 1}, lower_pem.split("\n")[0], False),
            ("pem_lower_nested", {"a": {"b": [{lower_pem: 1}]}}, lower_pem.split("\n")[0], False),
            ("control_encoded_key", {"%62" + blob[1:]: 1}, blob[1:], False),
            ("control_upper_pem_key", {syn.pem("CERTIFICATE", "synthetic"): 1}, "certificate", False),
            ("control_value", {"a": blob}, blob, False),
            ("visible_ordinary", {"purge_keep_days": 10, "name": "kitchen"}, "kitchen", True),
        ]
        for name, value, needle, visible in cases:
            with self.subTest(case=name):
                reply = read(value)
                self.assertTrue(reply["success"], reply)
                if visible:
                    self.assertIn(needle, serialized(reply))
                    self.assertEqual(reply["data"]["redaction"]["redacted_field_count"], 0)
                else:
                    self.assertTrue(absent(needle, reply), name)
                    self.assertGreater(reply["data"]["redaction"]["redacted_field_count"], 0)


class WrappedBodies(unittest.TestCase):
    def body(self, tag, separator, length=1200):
        marker = syn.needle(tag)
        return syn.wrapped(marker + syn.opaque(length - len(marker)), 64, separator), marker

    def test_a_wrapped_base64_body_is_withheld_under_an_innocent_key(self):
        for wrap, separator in (("newline", "\n"), ("space", " "), ("one_line", "")):
            text, marker = self.body("native" + wrap, separator)
            for shape, value in (("value", {"note": text}), ("list_item", {"notes": [text, "kitchen"]})):
                with self.subTest(wrap=wrap, shape=shape):
                    reply = read(value)
                    self.assertTrue(reply["success"], reply)
                    self.assertTrue(absent(marker, reply))
                    data = reply["data"]
                    if shape == "value":
                        self.assertEqual(data["value"]["note"], "[REDACTED:opaque_blob]")
                    else:
                        self.assertEqual(data["value"]["notes"], ["[REDACTED:opaque_blob]", "kitchen"])
                    self.assertEqual(data["redaction"]["categories"], ["opaque_blob"])

    def test_a_wrapped_body_used_as_a_key_is_withheld(self):
        # YAML limits an implicit key to 1024 characters; stay under it.
        text, marker = self.body("nativekey", "\n", 400)
        reply = read({"outer": {text: 1}, "name": "ha"})
        self.assertTrue(reply["success"], reply)
        self.assertTrue(absent(marker, reply))
        self.assertIn("ha", reply["data"]["value"].values())
        self.assertGreater(reply["data"]["redaction"]["redacted_field_count"], 0)


class OrdinaryTextStaysVisible(unittest.TestCase):
    PROSE = (
        "Turns on the hallway lights when motion is detected after sunset.\n"
        "The lights stay on for ten minutes, then dim to 20% before turning off.\n"
        "If someone is still moving, the timer restarts; nothing happens by day.\n"
        "Set the house mode to away on the dashboard to skip all of this.\n",
        "{% if is_state('sun.sun', 'below_horizon') %}\n"
        "  {{ states('sensor.hallway_lux') | float(0) < 40 }}\n"
        "{% else %}\n  false\n{% endif %}\n",
        "Reminder for the weekly backup: copy the snapshot to the NAS, check that "
        "the share is mounted, verify the size against last week's copy, and "
        "notify the household if anything looks wrong or the copy took too long.",
    )

    def test_multiline_prose_is_returned_unchanged_with_nothing_redacted(self):
        value = {"description": self.PROSE[0], "template": self.PROSE[1],
                 "notes": [self.PROSE[2], self.PROSE[0]]}
        reply = read(value)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["value"], value)
        self.assertEqual(reply["data"]["redaction"]["redacted_field_count"], 0)


class EveryFieldIsSealed(unittest.TestCase):
    def test_a_configured_secret_planted_in_a_value_a_key_and_a_list_never_leaves(self):
        planted = syn.needle("nativeplanted")
        value = {"plain": f"before {planted} after", planted + "_key": 1,
                 "items": ["x", planted, {"nested": planted}]}
        reply = read(value, known=(planted,))
        self.assertTrue(reply["success"], reply)
        self.assertTrue(absent(planted, reply))
        self.assertGreater(reply["data"]["redaction"]["redacted_field_count"], 0)

    def test_a_secret_shaped_requested_path_is_refused_without_reflection(self):
        planted = syn.needle("nativepath")
        reply, _opened, _audit = call({"configuration.yaml": "a: 1\n"},
                                      {"yaml_path": "sensor." + planted}, known=(planted,))
        self.assertTrue(absent(planted, reply))


if __name__ == "__main__":
    unittest.main()
