"""HAMCP-728 + 727 (E1): Core's bounded reason never carries part of a known secret.

728: ``_reason_text`` collapsed whitespace before the screen, so a known secret
that contains whitespace, or that Core's text wraps across a line, no longer
matched and was published whitespace-normalized. 727: the 256-character cut
could end inside a ``[REDACTED:...]`` marker. Every secret here is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.clients import rest as rest_module  # noqa: E402
from ha_mcp_engineering.clients.rest import bounded_provider_reason  # noqa: E402
from ha_mcp_engineering.sanitization import REDACTION_MARKER  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

LIMIT = rest_module.PROVIDER_REASON_MAX_TEXT_CHARS
SEGMENT_LIMIT = rest_module.PROVIDER_REASON_MAX_SEGMENT_CHARS
# An access secret may hold inner whitespace (configuration.py strips only its
# ends); the Core token is JWT-shaped; an endpoint credential segment decoded
# from ``%0A`` holds a newline.
ACCESS = "e1-synthetic\tpassphrase\tvalue-qz"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJlMS1zeW50aGV0aWMifQ.e1SyntheticSignatureQzQzQzQz"
ENDPOINT = "e1-synthetic\nsegment-credential-qz"
PLAIN = "e1-synthetic-plain-secret-qz"
SECRETS = (ACCESS, TOKEN, PLAIN)
PIECE = 8


def squash(text: str) -> str:
    return "".join(character for character in text if not character.isspace())


def pieces(secret: str) -> set[str]:
    compact = squash(secret)
    return {compact[index:index + PIECE] for index in range(len(compact) - PIECE + 1)}


def wrapped(secret: str, separator: str) -> str:
    """``secret`` as Core might print it: wrapped with ``separator`` and its own whitespace varied."""
    compact = squash(secret)
    middle = len(compact) // 2
    return compact[:middle] + separator + compact[middle:]


class Leakage:
    def assert_no_piece(self, text: str, secret: str) -> None:
        compact = squash(text)
        for piece in pieces(secret):
            self.assertNotIn(piece, compact)

    def assert_whole_markers(self, text: str) -> None:
        self.assertEqual(text.count("[REDACTED:"), len(REDACTION_MARKER.findall(text)), text)


class ReasonWhitespaceTests(Leakage, unittest.TestCase):
    def message(self, text: str, secrets=SECRETS) -> str:
        return bounded_provider_reason(json.dumps({"message": text}), secrets)["message"]

    def test_a_secret_holding_whitespace_is_removed(self):
        for secret in (ACCESS, ENDPOINT):
            with self.subTest(secret=repr(secret)):
                text = self.message(f"Error rendering template: bad {secret} here", (secret, TOKEN))
                self.assert_no_piece(text, secret)
                self.assertIn("[REDACTED:", text)
                self.assertTrue(text.startswith("Error rendering template: bad "))
                self.assertTrue(text.endswith(" here"))

    def test_a_secret_wrapped_by_core_is_removed_whatever_the_whitespace(self):
        separators = ("\n", "\r\n", "\t", "  ", "\n    ", "\u2028", "\u0085", "\x0b", "\x1f")
        for secret in (ACCESS, TOKEN, ENDPOINT, PLAIN):
            for separator in separators:
                with self.subTest(secret=repr(secret), separator=repr(separator)):
                    text = self.message(f"bad value {wrapped(secret, separator)} here",
                                        (ACCESS, TOKEN, ENDPOINT, PLAIN))
                    self.assert_no_piece(text, secret)
                    self.assertIn("[REDACTED:", text)

    def test_every_field_that_carries_text_is_covered(self):
        reason = bounded_provider_reason(json.dumps({
            "message": f"m {wrapped(ACCESS, chr(10))}",
            "errors": [{"message": f"e {wrapped(TOKEN, chr(13) + chr(10))}",
                        "path": ["actions", 0, wrapped(PLAIN, "\t")], "code": "c"}],
        }), SECRETS)
        rendered = json.dumps(reason)
        for secret in SECRETS:
            self.assert_no_piece(reason["message"], secret)
            self.assert_no_piece(reason["errors"][0]["message"], secret)
            for segment in reason["errors"][0]["path"]:
                if type(segment) is str:
                    self.assert_no_piece(segment, secret)
        self.assertNotIn(squash(PLAIN)[:PIECE], squash(rendered))

    def test_text_without_a_secret_is_only_collapsed(self):
        for text in ("Message malformed: required key not provided @ data['actions']",
                     "line one\n\tline  two\r\nthree",
                     "e1-synth etic plain secret qz is not the secret"):
            with self.subTest(text=text):
                self.assertEqual(self.message(text), " ".join(text.split()))

    def test_a_partial_secret_is_not_treated_as_the_secret(self):
        compact = squash(PLAIN)
        text = f"near {compact[:-1]}\n here"
        self.assertEqual(self.message(text), " ".join(text.split()))

    def test_a_short_secret_is_matched_only_in_its_own_whitespace(self):
        # Below the 8-character floor a secret is matched as written or
        # collapsed, never with whitespace added or removed.
        short = "qz7\tk2"
        for text in ("ok qz7\tk2 ok", "ok qz7 k2 ok", "ok qz7\n\n k2 ok"):
            with self.subTest(text=repr(text)):
                self.assertNotIn("qz7", self.message(text, (short,)))
        for text in ("ok qz7k2 ok", "ok q z7 k2 ok"):
            with self.subTest(text=repr(text)):
                self.assertEqual(self.message(text, (short,)), " ".join(text.split()))

    def test_the_floor_is_eight_characters_without_whitespace(self):
        at_floor, below = "qz7k2w9v", "qz7k2w9"
        self.assertNotIn("qz7", self.message("ok qz7k\n2w9v ok", (at_floor,)))
        self.assertEqual(self.message("ok qz7k\n2w9 ok", (below,)), "ok qz7k 2w9 ok")

    def test_regex_whitespace_is_python_whitespace(self):
        pattern = re.compile(r"\s")
        for code in range(0x110000):
            character = chr(code)
            if (pattern.fullmatch(character) is not None) != character.isspace():
                self.fail(f"\\s and str.isspace disagree on U+{code:04X}")

    def test_an_adversarial_body_inside_the_bound_completes(self):
        # Every character of a near miss is split by whitespace, the costliest
        # shape for a whitespace-tolerant match. The prefilter keeps the
        # pattern from being built at all unless the secret is present.
        compact = squash(TOKEN)
        near_miss = " ".join(compact[:-1]) + " "
        body = near_miss * ((rest_module.PROVIDER_REASON_MAX_BODY_CHARS - 200) // len(near_miss))
        with mock.patch.object(rest_module, "_wrapped_secret_pattern",
                               wraps=rest_module._wrapped_secret_pattern) as built:
            text = self.message(body)
            self.assertEqual(built.call_count, 0)
            self.message(body + " " + wrapped(TOKEN, "\n"))
            self.assertEqual(built.call_count, 1)
        self.assertLessEqual(len(text), LIMIT)
        self.assertNotIn("[REDACTED:", text)


class ReasonCutTests(Leakage, unittest.TestCase):
    def test_a_secret_around_the_cut_leaves_no_piece(self):
        for start in range(LIMIT - 40, LIMIT + 2):
            for secret in (ACCESS, TOKEN, PLAIN):
                with self.subTest(start=start, secret=repr(secret)):
                    text = "x" * start + " " + wrapped(secret, "\n") + " tail"
                    message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
                    self.assertLessEqual(len(message), LIMIT)
                    self.assert_no_piece(message, secret)
                    self.assert_whole_markers(message)

    def test_a_marker_is_never_cut(self):
        marker_length = len("[REDACTED:token]")
        for start in range(LIMIT - marker_length - 6, LIMIT + 2):
            with self.subTest(start=start):
                text = "x" * start + " " + PLAIN + " tail"
                message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
                self.assertLessEqual(len(message), LIMIT)
                self.assert_whole_markers(message)
                self.assertTrue(message.endswith((" tail", "...")), message)

    def test_the_cut_keeps_earlier_whole_markers(self):
        text = f"a {PLAIN} b " + "y" * (LIMIT - 30) + f" {ACCESS} tail"
        message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
        self.assertTrue(message.startswith("a [REDACTED:"))
        self.assert_whole_markers(message)
        self.assertTrue(message.endswith("..."))

    def test_a_path_segment_is_cut_on_a_marker_boundary(self):
        for start in range(SEGMENT_LIMIT - 24, SEGMENT_LIMIT + 2):
            with self.subTest(start=start):
                segment = "s" * start + PLAIN
                reason = bounded_provider_reason(json.dumps({
                    "message": "m", "errors": [{"message": "e", "path": [segment]}],
                }), SECRETS)
                cut = reason["errors"][0]["path"][0]
                self.assertLessEqual(len(cut), SEGMENT_LIMIT)
                self.assert_no_piece(cut, PLAIN)
                self.assert_whole_markers(cut)


class TemplateRefusalTests(Leakage, unittest.TestCase):
    """The template and condition refusals reuse ``_reason_text`` (compatibility.py)."""

    CLASSES = (("access_secret", (ACCESS,)), ("ha_token", (TOKEN,)), ("endpoint_secret", (ENDPOINT,)))

    def details(self, message: str) -> dict:
        return compatibility._template_rejection_details({}, self.CLASSES, message=message)

    def test_a_wrapped_secret_in_a_refusal_message_is_removed(self):
        for _name, (secret,) in self.CLASSES:
            for separator in ("\n", "\r\n", "\t"):
                with self.subTest(secret=repr(secret), separator=repr(separator)):
                    details = self.details(f"TemplateError: bad {wrapped(secret, separator)} here")
                    text = details["provider_reason"]["message"]
                    self.assert_no_piece(text, secret)
                    self.assert_no_piece(json.dumps(details), secret)
                    self.assertIn("[REDACTED:", text)

    def test_a_refusal_message_cut_at_a_marker_stays_whole(self):
        for start in range(LIMIT - 24, LIMIT + 2):
            with self.subTest(start=start):
                details = self.details("x" * start + " " + TOKEN + " tail")
                text = details["provider_reason"]["message"]
                self.assertLessEqual(len(text), LIMIT)
                self.assert_whole_markers(text)
                self.assert_no_piece(text, TOKEN)


if __name__ == "__main__":
    unittest.main()
