"""HAMCP-728 + 727 (E1): Core's bounded reason never carries part of a known secret.

728: ``_reason_text`` collapsed whitespace before the screen, so a known secret
that contains whitespace, or that Core's text wraps across a line, no longer
matched and was published whitespace-normalized. 727: the 256-character cut
could end inside a ``[REDACTED:...]`` marker. Every secret here is synthetic.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
from pathlib import Path
import re
import sys
import unittest
from unittest import mock
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.clients import rest as rest_module  # noqa: E402
from ha_mcp_engineering.clients.rest import bounded_provider_reason  # noqa: E402
from ha_mcp_engineering.clients.websocket import CONDITION_REFUSAL_MESSAGE  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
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
MARKER = "[REDACTED:token]"
CUT = "..."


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
        # R746-04: no "[" at all outside a whole marker; the texts here hold none of their own.
        self.assertNotIn("[", REDACTION_MARKER.sub("", text), text)


def expected_cut(text: str, limit: int = LIMIT) -> str:
    """The reply for ``text`` (already screened) cut to ``limit``, worked out by hand (727, R746-04/05).

    A marker that would cross the cut is dropped whole. If that leaves no
    marker, the whole text is withheld: the reply is one marker (R746-05).
    """
    if len(text) <= limit:
        return text
    end = limit - len(CUT)
    markers = list(REDACTION_MARKER.finditer(text))
    crossing = [marker for marker in markers if marker.start() < end < marker.end()]
    kept = text[:crossing[0].start()] if crossing else text[:end]
    if markers and not REDACTION_MARKER.search(kept):
        return MARKER
    return kept + CUT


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
        with mock.patch.object(rest_module, "_occurrence_pattern",
                               wraps=rest_module._occurrence_pattern) as built:
            text = self.message(body)
            self.assertEqual(built.call_count, 0)
            self.message(body + " " + wrapped(TOKEN, "\n"))
            self.assertGreater(built.call_count, 0)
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
                self.assertEqual(message, expected_cut("x" * start + " " + MARKER + " tail"))

    def test_the_cut_keeps_earlier_whole_markers(self):
        text = f"a {PLAIN} b " + "y" * (LIMIT - 30) + f" {ACCESS} tail"
        message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
        self.assertTrue(message.startswith("a [REDACTED:"))
        self.assert_whole_markers(message)
        self.assertTrue(message.endswith("..."))

    def test_every_marker_boundary_gives_the_exact_reply(self):
        # R746-04: an earlier whole marker is kept while a second one sweeps
        # across the cut, from wholly inside to wholly outside. Keeping even
        # the "[" of the crossing marker changes the reply.
        for gap in range(LIMIT - 60, LIMIT - 10):
            with self.subTest(gap=gap):
                text = f"a {PLAIN} b " + "y" * gap + f" {TOKEN} tail"
                message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
                self.assertEqual(message, expected_cut(f"a {MARKER} b " + "y" * gap + f" {MARKER} tail"))
                self.assertLessEqual(len(message), LIMIT)
                self.assert_whole_markers(message)

    def test_a_cut_marker_is_never_left_open(self):
        # R746-04: the cut keeps no "[" of a marker that crosses it.
        for start in range(LIMIT - 24, LIMIT - 2):
            with self.subTest(start=start):
                text = f"a {PLAIN} " + "z" * start + f" {TOKEN}"
                message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
                for length in range(1, len(MARKER)):
                    self.assertFalse(message.endswith(MARKER[:length] + CUT), message)
                self.assert_whole_markers(message)

    def test_a_cut_that_would_drop_every_marker_withholds_the_text(self):
        # R746-05: no marker is placed past the cut. If the cut would drop
        # every marker, the whole text is withheld, so the reply still says
        # it was redacted.
        for secret in (PLAIN, wrapped(TOKEN, "\n"), wrapped(ACCESS, "\t")):
            for start in (LIMIT - 4, LIMIT, LIMIT + 40, 1000):
                with self.subTest(secret=repr(secret[:6]), start=start):
                    text = "x" * start + " " + secret + " tail"
                    message = bounded_provider_reason(json.dumps({"message": text}), SECRETS)["message"]
                    self.assertEqual(message, MARKER)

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
                self.assertEqual(cut, expected_cut("s" * start + MARKER, SEGMENT_LIMIT))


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
                self.assertEqual(text, expected_cut("x" * start + " " + MARKER + " tail"))
                self.assertIs(details["redaction"]["applied"], True)


# R746-01/02: synthetic values with no eight-character piece in common.
COOKIE_SECRET = "e1synthCookieKq7RvT3mWx9Lp"
OTHER_VALUE = "e1otherValHj8Np2Ds4FgQz"
PHRASE = "e1 kq7 home assistant passkey vw2"
HOST = "homeassistant"
OUTER, INNER = "e1qzOuterHostnameInnerQz", "HostnameInner"
LEFT, RIGHT = "e1qzAlphaBravoCharlie", "CharlieDeltaEcho9q"


# What ``_reason_text`` of the base revision replied, made by running that code
# (tests/generate_hamcp728_base_replies.py). HAMCP-779 changed the answers of
# the shared sanitizer on purpose, so it no longer stands for that revision.
BASE_COMMIT = "ee2cb6a2b09f303860471b98f5ebc95772eb7eb4"
BASE_REPLIES = ROOT / "tests/fixtures/hamcp728_base_replies.json"
BASE_REPLIES_SHA256 = "981d6e724f41f8ec8b30146c6f9d5a9368c938534b09fed66dee033d50d8715c"


def base_replies() -> dict[tuple[str, tuple[str, ...]], str]:
    raw = BASE_REPLIES.read_bytes()
    if hashlib.sha256(raw).hexdigest() != BASE_REPLIES_SHA256:
        raise AssertionError("the recorded replies are not the generated ones")
    data = json.loads(raw)
    if data["commit"] != BASE_COMMIT:
        raise AssertionError("the recorded replies are of another revision")
    return {(item["message"], tuple(item["known_secrets"])): item["reply"] for item in data["replies"]}


def base_reply(message: str, known: tuple[str, ...]) -> str:
    """What the base revision (ee2cb6a2) replied, for exactly this message and order of secrets."""
    replies = base_replies()
    if (message, tuple(known)) not in replies:
        raise AssertionError("no recorded reply for this message and order of secrets")
    return replies[message, tuple(known)]


class BaseReplyDataTests(unittest.TestCase):
    def test_changed_data_fails(self):
        raw = BASE_REPLIES.read_bytes()
        self.assertEqual(len(base_replies()), 30)
        with patch.object(Path, "read_bytes", return_value=raw.replace(b"bad", b"bed", 1)):
            with self.assertRaisesRegex(AssertionError, "not the generated ones"):
                base_replies()

    def test_an_unknown_message_or_order_of_secrets_fails(self):
        (message, known), reply = next(pair for pair in base_replies().items() if len(pair[0][1]) == 2)
        self.assertEqual(base_reply(message, known), reply)
        for asked in ((message + " ", known), (message, known[:1]), (message, ())):
            with self.subTest(asked=asked), self.assertRaisesRegex(AssertionError, "no recorded reply"):
                base_reply(*asked)
        # Both orders are recorded, each on its own.
        self.assertIn((message, known[::-1]), base_replies())
        with patch.object(sys.modules[__name__], "base_replies", return_value={(message, known): reply}):
            with self.assertRaisesRegex(AssertionError, "no recorded reply"):
                base_reply(message, known[::-1])


class ScreenNeighbourTests(Leakage, unittest.TestCase):
    """R746-01: redacting a wrapped secret never uncovers a value the screen withheld."""

    CASES = (
        "Cookie: session={w}; other={o}",
        "Cookie: other={o}; session={w}",
        "Set-Cookie: a={w}; b={o}",
        'password="{w} {o}"',
        'password="{o} {w}"',
    )

    @classmethod
    def placed(cls) -> list[tuple[str, str]]:
        """Each message with the known secret in it: wrapped by Core, or holding its own whitespace."""
        written = [(wrapped(COOKIE_SECRET, separator), COOKIE_SECRET) for separator in ("\n", "\t", "\r\n  ")]
        written.append((ACCESS, ACCESS))
        return [(case.format(w=form, o=OTHER_VALUE), secret) for case in cls.CASES for form, secret in written]

    def test_the_reply_withholds_at_least_what_the_base_withheld(self):
        for message, secret in self.placed():
            with self.subTest(message=repr(message)):
                base = base_reply(message, (secret,))
                head = bounded_provider_reason(json.dumps({"message": message}), (secret,))["message"]
                for value in (secret, OTHER_VALUE):
                    # The base withheld both; the head must too.
                    self.assert_no_piece(base, value)
                    self.assert_no_piece(head, value)
                self.assert_whole_markers(head)


class OverlapTests(Leakage, unittest.TestCase):
    """R746-02: overlapping secrets, in either order, leave no piece of either."""

    PAIRS = ((PHRASE, HOST), (OUTER, INNER), (LEFT, RIGHT))

    def messages(self, first: str, second: str) -> list[str]:
        # LEFT and RIGHT share "Charlie": ``joined`` writes them as one run.
        joined = LEFT + RIGHT[len("Charlie"):] if (first, second) == (LEFT, RIGHT) else first
        return [f"bad {first} here", f"bad {wrapped(first, chr(10))} here", f"bad {squash(first)} here",
                f"bad {joined} here", f"bad {wrapped(joined, chr(9))} here"]

    def test_no_piece_of_either_secret_survives_in_either_order(self):
        for first, second in self.PAIRS:
            for message in self.messages(first, second):
                for known in ((first, second), (second, first)):
                    with self.subTest(message=repr(message), first=known[0][:6]):
                        text = bounded_provider_reason(json.dumps({"message": message}), known)["message"]
                        for secret in known:
                            self.assert_no_piece(text, secret)
                        self.assert_whole_markers(text)

    def test_a_secret_the_screen_split_withholds_the_whole_text(self):
        # Step (3): the screen replaced the hostname inside the access phrase
        # written without its spaces, leaving the phrase's ends. The base
        # published them; the reply is now withheld whole.
        message = "bad e1 kq7 homeassistant passkey vw2 here"
        for known in ((PHRASE, HOST), (HOST, PHRASE)):
            with self.subTest(first=known[0][:6]):
                self.assertIn("e1 kq7", base_reply(message, known))
                self.assertEqual(bounded_provider_reason(json.dumps({"message": message}), known)["message"],
                                 MARKER)

    def test_a_piece_the_text_holds_in_its_own_words_keeps_the_text(self):
        # Step (3) compares with the input outside every occurrence of a
        # secret, so the same piece written apart from it is not withheld.
        message = f"near {COOKIE_SECRET[:12]} and {wrapped(COOKIE_SECRET, chr(10))} here"
        text = bounded_provider_reason(json.dumps({"message": message}), (COOKIE_SECRET,))["message"]
        self.assertEqual(text, f"near {COOKIE_SECRET[:12]} and {MARKER} here")

    def test_an_exact_secret_beside_its_overlap_keeps_the_rest_of_the_text(self):
        for known in ((PHRASE, HOST), (HOST, PHRASE)):
            with self.subTest(first=known[0][:6]):
                text = bounded_provider_reason(json.dumps({"message": f"bad {PHRASE} here"}), known)["message"]
                self.assertEqual(text, f"bad {MARKER} here")

    def test_a_contained_wrapped_secret_is_one_marker_with_its_container(self):
        # Neither secret is in the text as written, so the screen leaves both.
        # Unmerged, the inner match would reopen the outer one's tail ("Qz").
        message = "bad e1qzOuterHostname\nInnerQz here"
        for known in ((OUTER, INNER), (INNER, OUTER)):
            with self.subTest(first=known[0][:6]):
                text = bounded_provider_reason(json.dumps({"message": message}), known)["message"]
                self.assertEqual(text, f"bad {MARKER} here")

    def test_a_secret_inside_an_exact_secret_it_is_not_written_in_keeps_the_text(self):
        # "Hostname Inner" is not in the text as written, so no screen splits
        # OUTER; its whitespace-free occurrence lies inside OUTER's, which
        # starts earlier, so the reply is the one marker.
        for known in ((OUTER, "Hostname Inner"), ("Hostname Inner", OUTER)):
            with self.subTest(first=known[0][:6]):
                text = bounded_provider_reason(json.dumps({"message": f"bad {OUTER} here"}), known)["message"]
                self.assertEqual(text, f"bad {MARKER} here")

    def test_an_exact_secret_holding_another_as_written_withholds_the_text(self):
        # INNER is in OUTER as written: screened first, it would split OUTER,
        # so the text is withheld in either order.
        for known in ((OUTER, INNER), (INNER, OUTER)):
            with self.subTest(first=known[0][:6]):
                text = bounded_provider_reason(json.dumps({"message": f"bad {OUTER} here"}), known)["message"]
                self.assertEqual(text, MARKER)

    def test_a_wrapped_secret_running_into_a_marker_takes_the_marker_whole(self):
        # The screen replaces both exact secrets. LATE then also matches from
        # the end of the first marker, so its match must absorb that marker.
        early, late = "e1qzFirstSecretAa", "n]e1qzTailSecretBb"
        message = f"bad {early}e1qzTail\nSecretBb and {late} here"
        for known in ((early, late), (late, early)):
            with self.subTest(first=known[0][:6]):
                text = bounded_provider_reason(json.dumps({"message": message}), known)["message"]
                self.assertEqual(text, f"bad {MARKER} and {MARKER} here")



# R746-02 (r2): an access phrase holding the hostname as written, Core
# wrapping it inside its first portion. The screen replaces the hostname and
# leaves both portions; in the second case the trailing portion also sits in
# a quoted password the rules screen on their own.
SPLIT_CASES = (("q7kX9v", "b4dR3z", ""), ("q7kX9v", "b4dR3zVwYk", ' password="b4dR3zVwYk"'))
SPLIT_ENDPOINT = f"https://{HOST}:8123/e1segQz7Kx9Lp2Vb/mcp"
COLLISION = "[REDACTED:redaction_marker_collision]"


def known_word_endpoint(word: str) -> str:
    """An endpoint whose userinfo user name is ``word``: a known secret on the serialized paths.

    HAMCP-726 (D68b): a query KEY name is no longer an endpoint secret, so the
    serialized cases that made a marker word known through ``?word=...`` make
    it known through the user name instead (the full endpoint list keeps it,
    with no length floor; the process-wide set keeps 8+ characters only).
    HAMCP-726 ruling: a credential key word (``token``, ``password``) is in
    neither list from any field, so those cases use a piece of the marker
    that is not a key word (``oken``, ``assword``); the key word is a control.
    """
    return f"https://{word}:e1segQz7Kx9Lp2Vb@synthetic-ha.invalid/mcp"


def query_key_endpoint(word: str) -> str:
    return f"https://synthetic-ha.invalid/mcp?{word}=e1segQz7Kx9Lp2Vb"
# Overlaps itself: "e1kq7" both opens and closes it.
SELF_OVERLAP = "e1kq7Rv2e1kq7"
# Wrapped where a shared rule (password=, Bearer, api_key=) ends its match.
RULE_SECRET = "e1Wq7kX9vb4dR3zVwYk"


def split_case(left: str, right: str, suffix: str) -> tuple[str, str]:
    """The access phrase and Core's message for one ``SPLIT_CASES`` row."""
    return f"{left} {HOST} {right}", f"bad {left[:3]}\n{left[3:]} {HOST} {right} here{suffix}"


class SplitOverlapTests(Leakage, unittest.TestCase):
    """R746-02: coverage is decided per occurrence, never by counting pieces."""

    def fields(self, message: str, known: tuple[str, ...]) -> list[str]:
        reason = bounded_provider_reason(json.dumps({
            "message": message, "errors": [{"message": message, "path": [message]}]}), known)
        return [reason["message"], reason["errors"][0]["message"], reason["errors"][0]["path"][0]]

    def test_both_split_cases_are_withheld_in_every_field_and_order(self):
        for left, right, suffix in SPLIT_CASES:
            access, message = split_case(left, right, suffix)
            for known in ((access, HOST), (HOST, access)):
                with self.subTest(right=right, first=known[0][:6]):
                    # The base published both portions.
                    self.assertIn(left[3:], base_reply(message, known))
                    self.assertIn(right, base_reply(message, known))
                    self.assertEqual(self.fields(message, known), [MARKER] * 3)

    def test_repeated_text_outside_every_secret_keeps_the_text(self):
        # Control: the hostname alone, twice, and a portion in its own words
        # are each whole occurrences or none, so nothing is withheld.
        for left, right, suffix in SPLIT_CASES:
            access = split_case(left, right, suffix)[0]
            message = f"{HOST} down; {right} and {right}; {HOST} up"
            for known in ((access, HOST), (HOST, access)):
                with self.subTest(right=right, first=known[0][:6]):
                    reply = f"{MARKER} down; {right} and {right}; {MARKER} up"
                    self.assertEqual(self.fields(message, known),
                                     [reply, reply, expected_cut(reply, SEGMENT_LIMIT)])
        message = f"near {COOKIE_SECRET[:12]} {COOKIE_SECRET[:12]} and {wrapped(COOKIE_SECRET, chr(10))} here"
        self.assertEqual(self.fields(message, (COOKIE_SECRET,)),
                         [f"near {COOKIE_SECRET[:12]} {COOKIE_SECRET[:12]} and {MARKER} here"] * 3)

    def test_a_self_overlapping_wrapped_secret_is_one_marker(self):
        # Two occurrences share "e1kq7"; neither is in the text as written.
        message = "bad e1kq7Rv2e1\nkq7Rv2e1kq7 here"
        self.assertEqual(self.fields(message, (SELF_OVERLAP,)), [f"bad {MARKER} here"] * 3)

    def test_a_self_overlapping_secret_the_screen_split_withholds_the_text(self):
        # The screen replaces the second occurrence as written, which leaves
        # the first one's opening portion.
        message = "bad e1kq7Rv2\ne1kq7Rv2e1kq7 here"
        self.assertIn("e1kq7Rv2", base_reply(message, (SELF_OVERLAP,)))
        self.assertEqual(self.fields(message, (SELF_OVERLAP,)), [MARKER] * 3)

    def test_a_secret_overlapping_itself_as_written_stops_the_span_search(self):
        # R746 load: repeated, it overlaps itself every 8 characters, so the
        # search would keep a span for nearly every repetition. It stops at
        # the first overlap, which alone withholds the text.
        message = "bad " + "e1kq7Rv2" * 400 + "e1kq7 here"
        real, built = rest_module._exact_spans, []

        def counted(text, secret):
            spans = real(text, secret)
            built.append(len(spans or ()))
            return spans

        with patch.object(rest_module, "_exact_spans", counted):
            self.assertEqual(self.fields(message, (SELF_OVERLAP,)), [MARKER] * 3)
        self.assertTrue(built)
        self.assertLessEqual(max(built), 2)

    def test_a_rule_that_takes_part_of_a_wrapped_secret_withholds_the_text(self):
        # No exact occurrence touches it: a shared rule's marker takes the
        # opening portion, and the base published the rest.
        for rule in ("password=", "Bearer ", "api_key="):
            message = f"bad {rule}{RULE_SECRET[:9]}\n{RULE_SECRET[9:]} here"
            with self.subTest(rule=rule):
                self.assertIn(RULE_SECRET[9:], base_reply(message, (RULE_SECRET,)))
                self.assertEqual(self.fields(message, (RULE_SECRET,)), [MARKER] * 3)

    def test_an_empty_known_secret_is_ignored(self):
        self.assertEqual(self.fields(f"bad {PLAIN} here", ("", PLAIN)), [f"bad {MARKER} here"] * 3)
        self.assertEqual(self.fields("plain words", ("",)), ["plain words"] * 3)


# R746-06: a known secret that both markers hold leaves no usable marker, so a
# reply that still holds a known secret is withheld (``None``) rather than kept
# or replaced by a marker that holds the secret.
BOTH_MARKERS = ("REDACTED", "[REDACTED:")
SECRET_MESSAGES = {
    "exact": f"bad {PLAIN} here",
    "wrapped": f"bad {wrapped(TOKEN, chr(10))} here",
    "rule": "bad password=e1synthRulePassQz here",
}


class MarkerFallbackTests(Leakage, unittest.TestCase):
    def reason(self, message: str, known: tuple[str, ...]) -> str | None:
        return rest_module._reason_text(message, LIMIT, known)

    def test_both_markers_unusable_withholds_the_reason(self):
        for word in BOTH_MARKERS:
            known = SECRETS + (word,)
            for name, message in SECRET_MESSAGES.items():
                with self.subTest(word=word, case=name):
                    self.assertIsNone(self.reason(message, known))

    def test_both_markers_unusable_keeps_a_reason_without_a_marker(self):
        for word in BOTH_MARKERS:
            with self.subTest(word=word):
                self.assertEqual(self.reason("plain words", SECRETS + (word,)), "plain words")

    def test_one_usable_marker_is_the_reply(self):
        # Controls: only the first marker holds "token"; only the second holds
        # "redaction_marker_collision" (the screen writes that marker for a
        # marker already in the text).
        cases = (
            ("token", "exact", COLLISION),
            ("token", "wrapped", COLLISION),
            ("redaction_marker_collision", "marker in text", MARKER),
        )
        messages = dict(SECRET_MESSAGES, **{"marker in text": "bad [REDACTED:other] here"})
        for word, name, expected in cases:
            with self.subTest(word=word, case=name):
                reply = self.reason(messages[name], SECRETS + (word,))
                self.assertEqual(reply, expected)
                self.assertNotIn(word, reply)

    def test_the_ordinary_reply_needs_no_fallback(self):
        self.assertEqual(self.reason(SECRET_MESSAGES["exact"], SECRETS + ("redaction_marker_collision",)),
                         f"bad {MARKER} here")

    def test_both_markers_unusable_in_every_bounded_field(self):
        known = SECRETS + ("REDACTED",)
        self.assertEqual(bounded_provider_reason(json.dumps({"message": SECRET_MESSAGES["exact"]}), known),
                         {"reason_detail": "unavailable"})
        reason = bounded_provider_reason(json.dumps({
            "message": "plain words",
            "errors": [{"message": SECRET_MESSAGES["wrapped"], "code": "c"},
                       {"message": "plain entry", "path": ["actions", 0, PLAIN]}],
        }), known)
        self.assertEqual(reason, {"message": "plain words",
                                  "errors": [{"message": "plain entry", "path": ["actions", 0, "?"]}],
                                  "errors_omitted": 1})
        for secret in SECRETS:
            self.assert_no_piece(json.dumps(reason), secret)


# R746 load: the scan for wrapped and overlapping occurrences runs only on a
# collapsed reason of at most ``CAP`` characters; a longer one that holds a
# known secret is withheld without it.
CAP = rest_module._SECRET_SCAN_MAX_CHARS
SCANS = ("_screen_splits_a_secret", "_redact_wrapped", "_occurrences", "_exact_spans")


@contextlib.contextmanager
def counted_scans():
    """The names of the scan helpers called inside the block, one per call."""
    calls: list[str] = []
    with contextlib.ExitStack() as stack:
        for name in SCANS:
            real = getattr(rest_module, name)

            def counted(*args, _real=real, _name=name, **kwargs):
                calls.append(_name)
                return _real(*args, **kwargs)

            stack.enter_context(patch.object(rest_module, name, counted))
        yield calls


def sized(head: str, size: int) -> str:
    """``head``, a space and ``x`` padding: ``size`` characters once whitespace is collapsed."""
    text = head + " " + "x" * (size - len(" ".join(head.split())) - 1)
    assert len(" ".join(text.split())) == size
    return text


class ScanCapTests(Leakage, unittest.TestCase):
    """R746 load: above the cap the reason is withheld and never scanned; at it, scanned as before."""

    def reason(self, message: str, known: tuple[str, ...] = SECRETS) -> str | None:
        return rest_module._reason_text(message, LIMIT, known)

    def test_the_cap_covers_every_rest_body_and_stays_within_the_ruled_bound(self):
        self.assertGreaterEqual(CAP, rest_module.PROVIDER_REASON_MAX_BODY_CHARS)
        self.assertLessEqual(CAP, 65_536)

    def test_a_reason_over_the_cap_holding_a_secret_is_withheld_unscanned(self):
        for head in (wrapped(TOKEN, "\n"), TOKEN, f"bad {wrapped(ACCESS, chr(10))}"):
            for size in (CAP + 1, CAP + 4096):
                with self.subTest(head=head[:12], size=size), counted_scans() as calls:
                    self.assertEqual(self.reason(sized(head, size)), MARKER)
                    self.assertEqual(calls, [])

    def test_a_reason_at_the_cap_is_scanned_and_kept(self):
        head = wrapped(TOKEN, "\n")
        for size in (CAP, CAP - 1):
            message = sized(head, size)
            with self.subTest(size=size), counted_scans() as calls:
                reply = self.reason(message)
                self.assertEqual(reply, expected_cut(f"{MARKER} " + "x" * (size - len(TOKEN) - 2)))
                self.assertIn("_screen_splits_a_secret", calls)
                self.assertIn("_redact_wrapped", calls)
                self.assert_no_piece(reply, TOKEN)

    def test_the_cap_counts_the_collapsed_reason(self):
        # Spread whitespace makes the raw text longer than the cap; collapsed, it is at the cap.
        message = sized(wrapped(TOKEN, "\n"), CAP).replace(" ", " \n\t ")
        self.assertGreater(len(message), CAP)
        with counted_scans() as calls:
            reply = self.reason(message)
        self.assertNotEqual(reply, MARKER)
        self.assertIn("_screen_splits_a_secret", calls)
        self.assert_no_piece(reply, TOKEN)

    def test_a_reason_over_the_cap_without_a_secret_is_kept(self):
        message = sized("plain words", CAP + 4096)
        with counted_scans() as calls:
            self.assertEqual(self.reason(message), expected_cut(" ".join(message.split())))
        self.assertEqual(calls, [])

    def test_the_largest_rest_body_is_scanned_as_before(self):
        head = wrapped(TOKEN, "\n")
        message = head + " " + "x" * (rest_module.PROVIDER_REASON_MAX_BODY_CHARS - len(head) - 20)
        body = json.dumps({"message": message})
        self.assertLessEqual(len(body), rest_module.PROVIDER_REASON_MAX_BODY_CHARS)
        with counted_scans() as calls:
            reason = bounded_provider_reason(body, SECRETS)
        self.assertEqual(reason["message"], expected_cut(f"{MARKER} " + "x" * (len(message) - len(head) - 1)))
        self.assertIn("_screen_splits_a_secret", calls)


class SerializedRefusalTests(Leakage, unittest.IsolatedAsyncioTestCase):
    """R746-01/02/03 through the registered tool: the template and the condition refusal replies."""

    async def reply(self, message: str, *, condition: bool, access: str = COOKIE_SECRET,
                    endpoint: str = "https://synthetic-ha.invalid/e1segQz7Kx9Lp2Vb/mcp") -> tuple[dict, str]:
        """The reply, and its ``details`` serialized: the rest of the envelope holds fixed words."""
        if condition:
            refusal = HomeAssistantApiError(details={
                "method": "WEBSOCKET", "endpoint_category": "test_condition",
                "provider_response_received": True, "provider_error_code": "invalid_format"})
            setattr(refusal, CONDITION_REFUSAL_MESSAGE, message)
            test, read = AsyncMock(side_effect=refusal), AsyncMock()
            arguments = {"condition": {"condition": "template", "value_template": "{{ synthetic_value > 1 }}"}}
        else:
            test, read = AsyncMock(), AsyncMock(return_value={"outcome": "template_error", "error": message})
            arguments = {"template": "{{ synthetic }}", "report_errors": True}
        client = type("Ws", (), {"read_template_render": read, "read_condition_test": test})()
        telemetry, token = begin_request("synthetic-hamcp728")
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch.object(compatibility, "rest", new=AsyncMock(return_value="ok")), \
                    patch.object(compatibility, "WEBSOCKET_CLIENT", new=client), \
                    patch.object(compatibility, "ACCESS_SECRET", access), \
                    patch.object(compatibility, "HA_TOKEN", TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=endpoint)):
                text = await compatibility.render_template(**arguments)
        finally:
            end_request(token)
        reply = json.loads(text)
        return reply, json.dumps(reply["details"])

    async def test_a_wrapped_secret_never_uncovers_its_neighbour(self):
        for message, secret in ScreenNeighbourTests.placed():
            for condition in (False, True):
                with self.subTest(message=repr(message), condition=condition):
                    reply, text = await self.reply(message, condition=condition, access=secret)
                    for value in (secret, OTHER_VALUE):
                        self.assert_no_piece(text, value)
                    self.assert_whole_markers(reply["details"]["provider_reason"]["message"])
                    self.assertIs(reply["details"]["redaction"]["applied"], True)

    async def test_an_access_phrase_holding_the_hostname_leaves_no_piece(self):
        endpoint = f"https://{HOST}:8123/e1segQz7Kx9Lp2Vb/mcp"
        for message in (f"bad {PHRASE} here", f"bad {wrapped(PHRASE, chr(10))} here",
                        "bad e1 kq7 home\n  assistant passkey vw2 here",
                        "bad e1 kq7 homeassistant passkey vw2 here"):
            for condition in (False, True):
                with self.subTest(message=repr(message), condition=condition):
                    reply, text = await self.reply(message, condition=condition, access=PHRASE,
                                                   endpoint=endpoint)
                    self.assert_no_piece(text, PHRASE)
                    self.assertNotIn(HOST, text)
                    self.assert_whole_markers(reply["details"]["provider_reason"]["message"])
                    self.assertIs(reply["details"]["redaction"]["applied"], True)

    async def test_a_wrapped_secret_past_the_cut_keeps_the_redaction_notice(self):
        # R746-03/05: the wrapped secret is not named (HAMCP-761); the cut
        # would drop its marker, so the whole text is withheld and the reply
        # still reports redaction.
        for secret in (COOKIE_SECRET, TOKEN):
            for start in (LIMIT - 8, LIMIT + 40):
                for condition in (False, True):
                    with self.subTest(secret=secret[:6], start=start, condition=condition):
                        reply, text = await self.reply("x" * start + " " + wrapped(secret, "\n") + " tail",
                                                       condition=condition)
                        self.assert_no_piece(text, secret)
                        self.assertEqual(reply["details"]["provider_reason"]["message"], MARKER)
                        self.assertIs(reply["details"]["redaction"]["applied"], True)
                        self.assertIn("token", reply["details"]["redaction"]["categories"])

    async def test_a_refusal_over_the_cap_is_withheld_unscanned_on_both_paths(self):
        # R746 load: the template frame is up to 256 KiB, the condition frame up to 4 MiB.
        head = f"bad {wrapped(COOKIE_SECRET, chr(10))}"
        for size, scanned in ((CAP, True), (CAP + 1, False), (262_144, False)):
            for condition in (False, True):
                with self.subTest(size=size, condition=condition), counted_scans() as calls:
                    reply, text = await self.reply(sized(head, size), condition=condition)
                    reason = reply["details"]["provider_reason"]["message"]
                    self.assert_no_piece(text, COOKIE_SECRET)
                    self.assertIs(reply["details"]["redaction"]["applied"], True)
                    if scanned:
                        self.assertEqual(reason, expected_cut(f"bad {MARKER} " + "x" * (size - 4 - len(COOKIE_SECRET) - 2)))
                        self.assertIn("_screen_splits_a_secret", calls)
                    else:
                        self.assertEqual(reason, MARKER)
                        self.assertEqual(calls, [])

    async def test_both_split_cases_are_withheld_in_both_serialized_replies(self):
        # R746-02: the endpoint's hostname is a known secret; the access phrase holds it.
        for left, right, suffix in SPLIT_CASES:
            access, message = split_case(left, right, suffix)
            for condition in (False, True):
                with self.subTest(right=right, condition=condition):
                    reply, text = await self.reply(message, condition=condition, access=access,
                                                   endpoint=SPLIT_ENDPOINT)
                    self.assertEqual(reply["details"]["provider_reason"]["message"], MARKER)
                    self.assertNotIn(left[3:], text)
                    self.assertNotIn(right, text)
                    self.assertIs(reply["details"]["redaction"]["applied"], True)

    async def test_a_marker_word_as_a_known_secret_never_breaks_the_bound_or_a_marker(self):
        # R746-05: the word ``token`` is a known secret, and the later screen
        # replaces it inside any "[REDACTED:token]". A reply holding it is
        # withheld as the collision marker; the control word changes nothing.
        # HAMCP-726 (D68b and its ruling): ``oken``, a piece of the marker, is
        # known through the endpoint user name; ``token`` is a key word, known
        # from no field (user name or query key), so it is a control.
        cookie = wrapped(COOKIE_SECRET, "\n")
        before = f"a {cookie} b " + "y" * 300
        cases = {
            "before": (before, expected_cut(f"a {MARKER} b " + "y" * 300)),
            "across": ("x" * (LIMIT - 8) + " " + cookie + " tail", MARKER),
            "beyond": ("x" * 300 + " " + cookie, MARKER),
            "before and beyond": (before + " " + cookie, expected_cut(f"a {MARKER} b " + "y" * 300)),
        }
        for via, key, known in (("user", "oken", True), ("user", "kqz", False),
                                ("user", "token", False), ("query", "token", False)):
            endpoint = (known_word_endpoint if via == "user" else query_key_endpoint)(key)
            for name, (message, control) in cases.items():
                for condition in (False, True):
                    with self.subTest(via=via, key=key, case=name, condition=condition):
                        reply, text = await self.reply(message, condition=condition, endpoint=endpoint)
                        reason = reply["details"]["provider_reason"]["message"]
                        expected = COLLISION if known else control
                        self.assertEqual(reason, expected)
                        self.assertLessEqual(len(reason), LIMIT)
                        self.assert_whole_markers(reason)
                        self.assert_no_piece(text, COOKIE_SECRET)
                        redaction = reply["details"]["redaction"]
                        self.assertIs(redaction["applied"], True)
                        self.assertEqual(redaction["categories"],
                                         ["redaction_marker_collision" if known else "token"])

    async def test_both_markers_unusable_withholds_the_reason_on_both_paths(self):
        # R746-06: the known word ``REDACTED`` is in both markers. A reason that
        # needs a marker is withheld; the refusal keeps its class. Controls: a
        # word in one marker only, a word in neither, and a reason with no marker.
        # HAMCP-726 (D68b): the word is known through the endpoint user name; as
        # a query key it is no longer known (last control). Its ruling: ``oken``
        # stands for ``token``, a key word known from no field (a control).
        cookie = f"bad {COOKIE_SECRET} here"
        messages = {"exact": cookie, "wrapped": f"bad {wrapped(COOKIE_SECRET, chr(10))} here",
                    "rule": SECRET_MESSAGES["rule"]}
        cases = [("REDACTED", name, message, None) for name, message in messages.items()]
        cases += [("REDACTED", "plain", "plain words only", "plain words only"),
                  ("oken", "exact", cookie, COLLISION),
                  ("token", "exact", cookie, f"bad {MARKER} here"),
                  ("kqzwvbnm", "exact", cookie, f"bad {MARKER} here")]
        cases = [(known_word_endpoint(key), key, name, message, expected)
                 for key, name, message, expected in cases]
        cases += [(query_key_endpoint("REDACTED"), "REDACTED as a query key", name, message,
                   {"exact": f"bad {MARKER} here", "wrapped": f"bad {MARKER} here",
                    "rule": "bad password=[REDACTED:password] here"}[name])
                  for name, message in messages.items()]
        for endpoint, key, name, message, expected in cases:
            for condition in (False, True):
                with self.subTest(key=key, case=name, condition=condition):
                    reply, text = await self.reply(message, condition=condition, endpoint=endpoint)
                    self.assertEqual(reply["error_code"], "home_assistant_api_error")
                    self.assertEqual(reply["details"]["reason"],
                                     "condition_invalid" if condition else "template_error")
                    if expected is None:
                        self.assertNotIn("provider_reason", reply["details"])
                    else:
                        self.assertEqual(reply["details"]["provider_reason"]["message"], expected)
                    self.assert_no_piece(text, COOKIE_SECRET)
                    self.assertNotIn("e1synthRulePassQz", text)
                    if name == "exact":
                        self.assertIn("access_secret", reply["details"]["redaction"]["classes"])

    async def test_secret_marker_wins_when_both_are_usable(self):
        # The known word ``password`` is in the rule's ``[REDACTED:password]``
        # but in neither fallback marker, so the reply is the first one.
        # HAMCP-726 (D68b and its ruling): on the serialized paths a key word
        # is known from no field, so ``assword`` (known through the user name;
        # the message spells the field in capitals so the word is only in the
        # rule's marker) is the case, and ``password`` from the user name or a
        # query key is a control: the rule's marker is the reply.
        # The controls are isolated endpoint-list behaviour: ``reply`` patches
        # the endpoint setting only, and neither startup screen is configured.
        # With both configured, the user-name control is the next test.
        message = "login failed Password: e1synthPassQz7 here"
        with self.subTest(path="helper"):
            self.assertEqual(rest_module._reason_text(message, LIMIT, SECRETS + ("password",)), MARKER)
        ruled = "login failed Password: [REDACTED:password] here"
        for via, word, text, expected in (
                ("user", "assword", "login failed PASSWORD: e1synthPassQz7 here", MARKER),
                ("user", "password", message, ruled), ("query", "password", message, ruled)):
            endpoint = (known_word_endpoint if via == "user" else query_key_endpoint)(word)
            for condition in (False, True):
                with self.subTest(via=via, word=word, condition=condition, screens="endpoint list only"):
                    self.assertFalse(secret_paths.fragments() or secret_set.configured())
                    reply, serialized = await self.reply(text, condition=condition, endpoint=endpoint)
                    self.assertEqual(reply["error_code"], "home_assistant_api_error")
                    self.assertEqual(reply["details"]["provider_reason"]["message"], expected)
                    self.assertNotIn("e1synthPassQz7", serialized)
                    self.assertNotIn("e1segQz7Kx9Lp2Vb", serialized)

    async def test_a_key_word_user_name_under_both_startup_screens_is_the_collision_marker(self):
        # HAMCP-726 r2 ruling (R756-04): the user-name ``password`` control with
        # both startup screens configured, in their startup order. The endpoint
        # path screen's own collision marker is the reply (HAMCP-779 behaviour,
        # unchanged here): the value stays withheld and the refusal class is kept.
        endpoint = known_word_endpoint("password")
        self.addCleanup(secret_set.reset)
        self.addCleanup(secret_paths.reset)
        secret_paths.configure(endpoint)
        application.configure_secret_set(Settings(
            ha_url="http://supervisor/core", ha_token=TOKEN, access_secret=COOKIE_SECRET, port=8100,
            audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
            destructive_services=frozenset(), upstream_dashboard_mcp_url=endpoint))
        self.assertTrue(secret_paths.fragments() and secret_set.configured())
        for condition in (False, True):
            with self.subTest(condition=condition):
                reply, serialized = await self.reply(
                    "login failed Password: e1synthPassQz7 here", condition=condition, endpoint=endpoint)
                self.assertEqual(reply["error_code"], "home_assistant_api_error")
                self.assertEqual(reply["details"]["reason"],
                                 "condition_invalid" if condition else "template_error")
                self.assertEqual(reply["details"]["provider_reason"]["message"], COLLISION)
                self.assertNotIn("e1synthPassQz7", serialized)
                self.assertNotIn("e1segQz7Kx9Lp2Vb", serialized)


if __name__ == "__main__":
    unittest.main()
