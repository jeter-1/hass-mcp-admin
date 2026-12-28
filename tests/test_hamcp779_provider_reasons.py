"""HAMCP-761, 779 (S1): Core's own words after the shared finder.

The finder hides a wrapped secret itself, so the check that a screen did not
take only a part of one reads what was really replaced. A message that holds
a secret is kept with a marker where that is proved, and withheld whole
otherwise. Every value is made up.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from hamcp779_finder_corpus import GITHUB, SK  # noqa: E402
from hamcp779_stored_support import squashed  # noqa: E402
import test_hamcp728_reason_secret_whitespace as older  # noqa: E402

from ha_mcp_engineering import sanitization, secret_set  # noqa: E402
from ha_mcp_engineering.clients import rest  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

ACCESS, PLAIN = "Zq9-made-up-access-secret", "Vt4-made-up-core-token"
WRAPPED = "Zq9-made-up-\n    access-secret"
# As it stands in a message, whose whitespace is collapsed first.
IN_LINE = "Zq9-made-up- access-secret"
# Seven characters without whitespace: below the floor of the finder.
UNDER_FLOOR = "zq\tghp_a"
MARKER = "[REDACTED:token]"
CAP = rest._SECRET_SCAN_MAX_CHARS


class ReasonCase(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.reset()

    def places(self, message: str, known: tuple[str, ...]) -> dict[str, str]:
        """The message in every field of a reason that carries free text."""

        reason = rest.bounded_provider_reason(json.dumps({
            "message": message,
            "errors": [{"message": message, "path": ["triggers", 0, message], "code": "invalid"}],
        }), known)
        [entry] = reason["errors"]
        self.assertEqual(entry["path"][:2], ["triggers", 0])
        return {"message": reason["message"], "entry": entry["message"], "path": entry["path"][2]}


class CoveredTests(ReasonCase):
    def test_a_wrapped_secret_is_a_marker_in_every_field(self) -> None:
        for name, reply in self.places(f"bad {WRAPPED} here", (ACCESS,)).items():
            with self.subTest(name=name):
                self.assertEqual(reply, f"bad {MARKER} here")

    def test_a_bare_token_is_a_marker_in_every_field(self) -> None:
        for token in (GITHUB, SK):
            for name, reply in self.places(f"bad {token} here", (ACCESS,)).items():
                with self.subTest(name=name, token=token):
                    self.assertEqual(reply, f"bad {MARKER} here")

    def test_a_neighbour_of_a_wrapped_secret_keeps_the_message(self) -> None:
        # Side by side the finds are one span; each occurrence lies whole in it.
        for text in (PLAIN + WRAPPED, WRAPPED + PLAIN, WRAPPED + WRAPPED,
                     GITHUB + WRAPPED, WRAPPED + GITHUB):
            for known in ((ACCESS, PLAIN), (PLAIN, ACCESS)):
                for name, reply in self.places(f"bad {text} here", known).items():
                    with self.subTest(name=name, text=text):
                        self.assertTrue(reply.startswith(f"bad {MARKER}"), reply)
                        self.assertTrue(reply.endswith(" here"), reply)
                        for secret in (ACCESS, PLAIN, GITHUB):
                            self.assertNotIn(squashed(secret), squashed(reply))
                            self.assertNotIn(squashed(secret)[-8:], squashed(reply))

    def test_a_secret_far_from_a_hidden_part_keeps_the_message(self) -> None:
        # A rule takes a value of its own, before or behind the occurrence.
        for text, reply in (
            (f"password=Hj5made then {WRAPPED} here", f"password=[REDACTED:password] then {MARKER} here"),
            (f"bad {WRAPPED} then password=Hj5made", f"bad {MARKER} then password=[REDACTED:password]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(rest._reason_text(text, 300, (ACCESS,)), reply)


class WithheldTests(ReasonCase):
    def test_a_secret_that_is_covered_only_in_part(self) -> None:
        # The end of the short secret is the start of a bare token, and the
        # finder does not look for so short a value with whitespace inside.
        for name, reply in self.places("bad zq ghp_a" + "B7k" * 9 + " here", (UNDER_FLOOR,)).items():
            with self.subTest(name=name):
                self.assertEqual(reply, MARKER)

    def test_a_secret_whose_start_is_the_end_of_a_token(self) -> None:
        # The token is replaced; the rest of the short secret would stay.
        text = "bad ghp_a" + "B7k" * 9 + " zq9 here"
        for name, reply in self.places(text, ("B7k\tzq9",)).items():
            with self.subTest(name=name):
                self.assertEqual(reply, MARKER)
        self.assertEqual(rest._reason_text(text, 300, (ACCESS,)), f"bad {MARKER} zq9 here")

    def test_a_rule_that_takes_a_part_of_it(self) -> None:
        for name, reply in self.places(f"bad password={WRAPPED} here", (ACCESS,)).items():
            with self.subTest(name=name):
                self.assertEqual(reply, MARKER)

    def test_two_written_secrets_that_overlap(self) -> None:
        # Both stand as written and share "Echo-made": still withheld whole.
        first, second = "Alpha-made-Echo-made", "Echo-made-Golf-made"
        for known in ((first, second), (second, first)):
            for name, reply in self.places("bad Alpha-made-Echo-made-Golf-made here", known).items():
                with self.subTest(name=name, known=known):
                    self.assertEqual(reply, MARKER)

    def test_the_spans_are_those_of_the_one_screen(self) -> None:
        calls = []
        real = rest.sanitize_untrusted_data

        def counted(*args, **kwargs):
            calls.append(args)
            return real(*args, **kwargs)

        with patch.object(rest, "sanitize_untrusted_data", counted):
            self.assertEqual(rest._reason_text(f"bad {WRAPPED} here", 300, (ACCESS,)), f"bad {MARKER} here")
        self.assertEqual(calls, [(f"bad {IN_LINE} here",)])


class LengthTests(ReasonCase):
    """Over the limit a message with a secret is withheld before any search."""

    CLASSES = (("access_secret", (ACCESS,)), ("ha_token", (PLAIN,)), ("endpoint_secret", ()))

    def counted(self, call):
        """The reply, and how often the shared screen and its search ran on a
        text of the length of a large message."""

        calls = {"screen": 0, "search": 0}
        screen, search = rest.sanitize_untrusted_data, sanitization.wrapped_spans

        def screened(value, **more):
            calls["screen"] += 1
            return screen(value, **more)

        def searched(value, forms):
            calls["search"] += len(value) > CAP // 2
            return search(value, forms)

        with patch.object(rest, "sanitize_untrusted_data", screened), \
                patch.object(sanitization, "wrapped_spans", searched):
            return call(), calls

    def test_just_below_at_and_above(self) -> None:
        for size, over in ((CAP - 1, False), (CAP, False), (CAP + 1, True), (CAP * 3, True)):
            for head, holds in ((WRAPPED, True), (ACCESS, True), ("plain words", False)):
                with self.subTest(size=size, head=head):
                    message = older.sized(head, size)
                    reply, calls = self.counted(lambda: rest._reason_text(message, 300, (ACCESS,)))
                    if holds and over:
                        self.assertEqual((reply, calls), (MARKER, {"screen": 0, "search": 0}))
                        continue
                    self.assertEqual(calls["screen"], 1)
                    self.assertGreaterEqual(calls["search"], 1)
                    shown = f"{MARKER} xxx" if holds else "plain words xxx"
                    self.assertTrue(reply.startswith(shown), reply[:60])
                    self.assertTrue(reply.endswith("xxx..."), reply[-20:])

    def test_the_limit_counts_the_collapsed_text(self) -> None:
        message = older.sized(WRAPPED, CAP).replace(" ", " \n\t ")
        self.assertGreater(len(message), CAP)
        reply, calls = self.counted(lambda: rest._reason_text(message, 300, (ACCESS,)))
        self.assertTrue(reply.startswith(f"{MARKER} xxx"), reply[:60])
        self.assertEqual(calls["screen"], 1)

    def test_a_large_template_and_condition_reply(self) -> None:
        # Both go through this one function; only they can be that long.
        for reason in ("template_error", "condition_invalid"):
            for head, holds in ((WRAPPED, True), ("plain words", False)):
                with self.subTest(reason=reason, head=head):
                    message = older.sized(head, CAP * 2)
                    details, calls = self.counted(lambda: compatibility._template_rejection_details(
                        {}, self.CLASSES, reason=reason, message=message))
                    self.assertEqual(calls["screen"], 0 if holds else 1)
                    text = details["provider_reason"]["message"]
                    self.assertEqual(details["reason"], reason)
                    if holds:
                        self.assertEqual(text, MARKER)
                        self.assertEqual(details["redaction"]["classes"], ["access_secret"])
                    else:
                        self.assertTrue(text.startswith("plain words xxx"), text[:40])
                        self.assertNotIn("redaction", details)


class TemplateClassTests(ReasonCase):
    """A wrapped secret names its class, as the one written whole does."""

    CLASSES = (("access_secret", (ACCESS,)), ("ha_token", (PLAIN,)), ("endpoint_secret", ()))
    FORMS = (ACCESS, WRAPPED, " ".join(ACCESS))

    def test_a_reply_names_the_class(self) -> None:
        for form in self.FORMS:
            for value in ({"result": f"it is {form} now"}, {"listeners": {"entities": [form]}}, {form: 1}):
                with self.subTest(value=value):
                    safe, redaction = compatibility._redact_template_reply(value, self.CLASSES)
                    self.assertNotIn(squashed(ACCESS), squashed(json.dumps(safe).replace("\\n", "")))
                    self.assertEqual(redaction["classes"], ["access_secret"])
                    self.assertIs(redaction["applied"], True)
                    self.assertIn("token", redaction["categories"])

    def test_a_reply_without_a_secret_names_none(self) -> None:
        value = {"result": "it is warm now", "listeners": {"entities": ["sensor.hall"]}}
        self.assertEqual(compatibility._redact_template_reply(value, self.CLASSES), (value, None))

    def test_a_rejection_names_the_class_and_shows_no_part(self) -> None:
        for form in self.FORMS:
            carried = {"provider_reason": {"message": f"bad {form} here"}}
            for name, call in {
                "message": lambda: compatibility._template_rejection_details(
                    {}, self.CLASSES, message=f"bad {form} here"),
                "carried": lambda: compatibility._template_rejection_details(carried, self.CLASSES),
                "warning": lambda: compatibility._template_rejection_details(
                    {}, self.CLASSES, warnings=[f"bad {form} here"]),
            }.items():
                with self.subTest(name=name, form=form):
                    details = call()
                    text = json.dumps(details).replace("\\n", "")
                    self.assertNotIn(squashed(ACCESS), squashed(text))
                    self.assertIn(f"bad {MARKER} here", text)
                    self.assertEqual(details["redaction"]["classes"], ["access_secret"])

    def test_two_classes_side_by_side(self) -> None:
        for text in (f"bad {WRAPPED}{PLAIN} here", f"bad {PLAIN}{WRAPPED} here"):
            carried = {"provider_reason": {"message": text}}
            details = compatibility._template_rejection_details(carried, self.CLASSES)
            message = details["provider_reason"]["message"]
            with self.subTest(text=text):
                self.assertEqual(message, f"bad {MARKER} here")
                self.assertEqual(sorted(details["redaction"]["classes"]), ["access_secret", "ha_token"])

    def test_a_short_secret_as_written_beside_a_wrapped_one(self) -> None:
        # Below the length that is searched with whitespace inside.
        classes = (("access_secret", (ACCESS,)), ("ha_token", ("short77",)))
        carried = {"provider_reason": {"message": f"bad {WRAPPED} and short77 here"}}
        details = compatibility._template_rejection_details(carried, classes)
        self.assertEqual(details["provider_reason"]["message"], f"bad {MARKER} and {MARKER} here")
        self.assertEqual(sorted(details["redaction"]["classes"]), ["access_secret", "ha_token"])


if __name__ == "__main__":
    unittest.main()
