"""HAMCP-779, 761, 859: the finder of the shared sanitizer reads the original
text, and what it hides is the union with what the older pipeline hides.

- compared with beta.25's own answers over a labelled corpus: nothing hidden
  before is visible now, every labelled secret is hidden, text without a
  secret is unchanged, and the two forms that judge a stored record give
  beta.25's verdict and counts;
- known secrets with whitespace inside, bare tokens, generated ha-mcp paths;
- key collisions, log lines, and the identity record of produced strings.

Every secret is synthetic and assembled here. No live Home Assistant.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import random
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from hamcp779_finder_corpus import (  # noqa: E402
    ACCESS, GITHUB, GITHUB_FINE, KINDS, KNOWN, PATH_TOKEN, PHRASE, PLAIN, SHORT, SK, SK_PROJECT, cases,
)

from ha_mcp_engineering import sanitization as S  # noqa: E402
from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/hamcp779_finder_baseline.json"
FIXTURE_SHA256 = "ddc5d99af6ad96b245c36706d7f819604325e75d96e5abeb8f58ae5bb41af9e7"
BETA25 = "a1ccce956e40f664f93d22c04e7101c9ffcbb7fe"
TOKEN = "[REDACTED:token]"
WRAPPED = "Zq9-made-up-\n access-secret"


def reset() -> None:
    secret_paths.reset()
    secret_set.reset()


def setUpModule() -> None:
    reset()


tearDownModule = reset


def clean(value, **options) -> S.SanitizationResult:
    options.setdefault("known_secrets", KNOWN)
    return S.sanitize_untrusted_data(value, **options)


def answer(result: S.SanitizationResult) -> list:
    return [
        result.value, list(result.redaction_categories), result.redacted_field_count,
        result.truncated_field_count, result.marker_collision_count,
    ]


def visible(text: str, shown: str) -> list[bool]:
    """Which characters of ``text`` stand in ``shown``, whose markers stand
    for the parts left out; whitespace beside a marker counts as visible."""

    pieces = S.REDACTION_MARKER.split(shown)
    match = re.fullmatch("(.*?)".join(f"({re.escape(piece)})" for piece in pieces), text, re.S)
    if match is None:
        raise AssertionError(("not made of parts of the text", text, shown))
    seen = [False] * len(text)
    for index in range(len(pieces)):
        start, stop = match.span(2 * index + 1)
        seen[start:stop] = [True] * (stop - start)
    return seen


class BaselineTests(unittest.TestCase):
    """Beside beta.25's own answers, over the labelled corpus."""

    @classmethod
    def setUpClass(cls) -> None:
        raw = FIXTURE.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == FIXTURE_SHA256
        cls.data = json.loads(raw)
        cls.cases = list(zip(cases(), cls.data["cases"], strict=True))

    def test_the_corpus_is_the_one_the_older_code_read(self) -> None:
        self.assertEqual(
            self.data["commits"],
            {"beta25": BETA25, "base": "f721aee8f36701c20e24de187e8640fecd12d219"},
        )
        self.assertGreater(len(self.cases), 400)
        for (name, text, _secrets), old in self.cases:
            self.assertEqual(text, old["text"], name)
            # The revision the finder was built on answers as beta.25 did.
            self.assertNotIn("base", old, name)

    def test_nothing_hidden_before_is_visible_now(self) -> None:
        more = 0
        for (name, text, _secrets), old in self.cases:
            now = clean(text).value
            before = old["beta25"][0][0]
            if now == before:
                continue
            more += 1
            if now == S.MARKER_COLLISION:
                self.fail(name)
            shown, was = visible(text, now), visible(text, before)
            for place, char in enumerate(text):
                if shown[place] and not was[place] and not char.isspace():
                    self.fail((name, place, before, now))
        self.assertGreater(more, 250)

    def test_every_labelled_secret_is_hidden(self) -> None:
        old_leaks = 0
        for (name, text, secrets), old in self.cases:
            now = clean(text).value
            for secret in secrets:
                self.assertNotIn(secret, now, name)
                # Nor the last or first part of one.
                self.assertNotIn("".join(secret.split())[-7:], "".join(now.split()), name)
                self.assertNotIn(secret[:7], now, name)
                old_leaks += secret in old["beta25"][0][0]
        self.assertGreater(old_leaks, 150)

    def test_text_without_a_secret_is_the_same_text(self) -> None:
        for text in PLAIN:
            result = clean(text)
            self.assertEqual(result.value, text)
            self.assertEqual((result.redacted_field_count, result.redaction_categories), (0, ()))

    def test_where_the_finder_adds_nothing_the_answer_is_the_old_one(self) -> None:
        same = 0
        for (name, text, _secrets), old in self.cases:
            result = clean(text)
            if result.value == old["beta25"][0][0]:
                same += 1
                self.assertEqual(answer(result), old["beta25"][0], name)
            else:
                self.assertLessEqual(set(old["beta25"][0][1]), set(result.redaction_categories), name)
        self.assertGreater(same, 100)

    def test_the_two_judges_of_stored_records_give_the_old_verdict(self) -> None:
        kept = 0
        for (name, text, secrets), old in self.cases:
            strict, stored = old["beta25"]
            judged = S.sanitize_stored_record(text, known_secrets=KNOWN)
            self.assertEqual(answer(judged)[1:], strict[1:], name)
            rescanned = S.rescan_stored_plan(text, known_secrets=KNOWN)
            self.assertEqual(answer(rescanned)[1:], stored[1:], name)
            judge = S.rescan_stored_plan(text, known_secrets=KNOWN, judge=True)
            self.assertEqual(answer(judge)[1:], stored[1:], name)
            if not strict[1]:
                self.assertIs(judged.value, text)
            if not stored[1]:
                # Judged text is compared with a hash: it keeps its bytes.
                kept += bool(secrets)
                self.assertEqual(judge.value, stored[0], name)
            else:
                # What the release hid a part of is shown with every find hidden.
                self.assertEqual(judge.value, rescanned.value, name)
                for secret in secrets:
                    self.assertNotIn(secret, judge.value, name)
            if strict[1] and judged.value != S.MARKER_COLLISION:
                self.assertEqual(judged.value, clean(text).value, name)
            # Shown text hides every find, judged or not.
            for secret in secrets:
                self.assertNotIn(secret, rescanned.value, name)
        self.assertGreater(kept, 10)

    def test_a_judged_text_the_release_hid_shows_no_rest_of_a_secret(self) -> None:
        for text, hidden in (
            ("password=" + ACCESS + "tail3made", "password=[REDACTED:token]"),
            ("password=short3made and " + GITHUB, "password=[REDACTED:password] and [REDACTED:token]"),
        ):
            with self.subTest(hidden=hidden):
                judge = S.rescan_stored_plan(text, known_secrets=(ACCESS,), judge=True)
                self.assertTrue(judge.redaction_categories)
                self.assertEqual(judge.value, hidden)

    def test_random_mixtures(self) -> None:
        chosen = random.Random(779)
        parts = [text for text, _secret, _old in KINDS.values()]
        joints = ["", " ", ",", "\n", "&", ";", "'", "word", "password=", "https://a:", "@b/", *KNOWN]
        for _round in range(3_000):
            text = "".join(
                chosen.choice(parts if turn % 2 else joints) for turn in range(chosen.randint(2, 7))
            )
            spans = S.ScreenedSpans()
            now = clean(text, spans=spans).value
            sanitizer = S._Sanitizer(known_secrets=KNOWN, max_string=None)
            scan = sanitizer._scan(text)
            self.assertEqual(now, scan.text)
            covered = [False] * len(text)
            for start, stop in spans.replaced:
                covered[start:stop] = [True] * (stop - start)
            for start, stop in scan.hidden:
                self.assertTrue(all(covered[start:stop]), text)
            for secret in KNOWN:
                self.assertNotIn(secret, now)
                if secret != SHORT:
                    self.assertNotIn("".join(secret.split()), "".join(now.split()), text)
            rest = "".join(char for char, hidden in zip(text, covered) if not hidden)
            self.assertEqual("".join(rest.split()), "".join(S.REDACTION_MARKER.sub("", now).split()))


class OriginalTextTests(unittest.TestCase):
    """HAMCP-779: a replacement used to change what the next rule read."""

    def test_a_neighbour_of_a_replaced_part_is_hidden(self) -> None:
        for text, secret in (
            ("password=" + ACCESS + "tail3made", "tail3made"),
            ("https://made:" + ACCESS + "Yz4made@example.invalid/", "Yz4made"),
            ("/api/webhook/" + SHORT + "Ab5made", "Ab5made"),
        ):
            self.assertNotIn(secret, clean(text).value)

    def test_every_occurrence_and_overlap_of_a_known_secret(self) -> None:
        secret = "abcXabcXabc"
        result = clean("<abcXabcXabcXabc> and <abcXabcXabc>", known_secrets=(secret,))
        self.assertEqual(result.value, f"<{TOKEN}> and <{TOKEN}>")
        # Also below the length that is searched with whitespace, and in a
        # text without any.
        self.assertEqual(clean("<abc1SH2def>", known_secrets=("abc1SH", "SH2def")).value, f"<{TOKEN}>")
        self.assertEqual(clean("<abcXabcXabcXabc>", known_secrets=(secret,)).value, f"<{TOKEN}>")
        # One span for a run of overlapping hits, so a text made of nothing
        # else holds one, not one per character.
        self.assertEqual(S.overlapping_spans("a" * 5_000, "aa"), [[0, 5_000]])
        self.assertEqual(S.overlapping_spans("aabaa", "aa"), [[0, 2], [3, 5]])

    def test_overlapping_and_touching_finds_become_one_marker(self) -> None:
        first, second = "Overlap-one-SHARED", "SHARED-two-overlap"
        result = clean("a Overlap-one-SHARED-two-overlap b", known_secrets=(first, second))
        self.assertEqual(result.value, f"a {TOKEN} b")
        self.assertEqual(clean(f"a {ACCESS}{GITHUB} b").value, f"a {TOKEN} b")
        self.assertEqual(S.joined_spans([(3, 5), (0, 3), (6, 7), (1, 2)]), [(0, 5), (6, 7)])

    def test_the_category_is_that_of_the_first_part_found_before(self) -> None:
        result = clean("password=" + WRAPPED.replace("\n", ""))
        self.assertEqual(result.value, "password=[REDACTED:password]")
        self.assertEqual(result.redaction_categories, ("password", "token"))
        self.assertEqual(result.redacted_field_count, 1)
        # Also when a new find begins in front of the earlier one.
        result = clean("x made  password=Kq5made y", known_secrets=("made password=Kq5made",))
        self.assertEqual(result.value, "x [REDACTED:password] y")
        # No earlier find: the first new one names it.
        self.assertEqual(clean("x " + GITHUB).value, f"x {TOKEN}")

    def test_an_unquoted_parameter_ends_at_the_next_one(self) -> None:
        for before in ("", ACCESS + " "):
            text = before + "http://made.invalid/?token=Uv1made&safe=yes&password=Wx2made&page=3"
            shown = clean(text).value
            self.assertIn("&safe=yes&password=", shown)
            self.assertTrue(shown.endswith("&page=3"), shown)
            self.assertNotIn("Uv1made", shown)
            self.assertNotIn("Wx2made", shown)
        # Not a parameter of an address: the value runs to the next space.
        self.assertEqual(
            clean(ACCESS + " password=Wx2made&more=left").value, TOKEN + " password=[REDACTED:password]"
        )
        self.assertEqual(clean(f"password={ACCESS}&more=left").value, f"password={TOKEN}")
        # The same rule goes on behind a value that ended early.
        shown = clean(f"http://made.invalid/?token=Uv1made&secret={ACCESS}tail3made").value
        self.assertEqual(
            shown, f"http://made.invalid/?token=[REDACTED:url_credentials]&secret={TOKEN}"
        )

    def test_a_marker_look_alike_still_hides_the_whole_text(self) -> None:
        for look_alike in ("[REDACTED:token]", "\uff3bredacted\uff3d", "(truncated)"):
            result = clean(f"{look_alike} {WRAPPED} {GITHUB}")
            self.assertEqual(result.value, S.MARKER_COLLISION)
            self.assertEqual(result.marker_collision_count, 1)
            self.assertEqual(result.redaction_categories, (S.MARKER_COLLISION_CATEGORY, "token"))

    def test_a_look_alike_in_a_stored_record_keeps_the_older_categories(self) -> None:
        stored = S.sanitize_stored_record(f"{TOKEN} {GITHUB}", known_secrets=KNOWN)
        self.assertEqual(stored.value, S.MARKER_COLLISION)
        self.assertEqual(stored.redaction_categories, (S.MARKER_COLLISION_CATEGORY,))

    def test_a_known_secret_that_reads_like_part_of_a_marker(self) -> None:
        # The re-scan of stored plans reads such a secret inside its own
        # marker, so it no longer knows the places and shows nothing.
        known = (ACCESS, "REDACTED")
        text = f"{ACCESS} made {GITHUB}"
        self.assertEqual(S.rescan_stored_plan(text, known_secrets=known).value, TOKEN)
        self.assertEqual(clean(text, known_secrets=known).value, f"{TOKEN} made {TOKEN}")

    def test_the_shown_text_of_a_stored_plan(self) -> None:
        def shown(text, **more):
            return S.rescan_stored_plan(text, known_secrets=KNOWN, **more)

        # Two rules at one label: the rest of the text is still shown.
        self.assertEqual(
            shown('{"password": "Bearer Mn7made&setup code 1234-567-8901').value,
            '{"password": [REDACTED:password] [REDACTED:token]'
            "&setup code [REDACTED:matter_setup_code]",
        )
        # Finds side by side read as one marker, as everywhere.
        self.assertEqual(shown(f"a {GITHUB} {SK} b").value, f"a {TOKEN} b")
        # A marker longer than what it hides is no longer text: not counted.
        limit, known = 40, ("Ab3dEf6hJk9m",)
        text = "x" * (limit - 13) + "Ab3dEf 6hJk9m"
        cut = S.rescan_stored_plan(text, known_secrets=known, max_string=limit)
        self.assertEqual(cut.truncated_field_count, 0)
        self.assertEqual(cut.value, ("x" * (limit - 13) + TOKEN)[:limit] + S.TRUNCATION_SUFFIX)
        more = S.rescan_stored_plan(text + "y", known_secrets=known, max_string=limit)
        self.assertEqual(more.truncated_field_count, 1)

    def test_letters_that_fold_to_ascii_do_not_hide_a_label(self) -> None:
        # The rules ignore case, so they read these letters as i, k and s.
        for label in ("to\u212aen=", "pa\u017fsword=", "PA\u017fSWORD="):
            shown = clean(ACCESS + " " + label + ACCESS + "Hj5made").value
            self.assertNotIn("Hj5made", shown, label)


class WrappedSecretTests(unittest.TestCase):
    """HAMCP-761: a known secret with whitespace between its characters."""

    def test_any_whitespace_anywhere(self) -> None:
        for gap in (" ", "\n", "\r\n    ", "\t", "\u00a0", "\u2028", " \n\t "):
            for at in range(1, len(ACCESS)):
                text = f"before {ACCESS[:at]}{gap}{ACCESS[at:]} after"
                self.assertEqual(clean(text).value, f"before {TOKEN} after", (gap, at))

    def test_a_secret_that_holds_whitespace(self) -> None:
        for text in (PHRASE, PHRASE.replace(" ", ""), PHRASE.replace(" ", "\n"), "".join(c + " " for c in PHRASE).strip()):
            self.assertEqual(clean(f"<{text}>").value, f"<{TOKEN}>")

    def test_the_floor_of_eight_characters(self) -> None:
        self.assertEqual(S.WRAPPED_SECRET_FLOOR, 8)
        self.assertEqual(clean("a1b2 c3d4", known_secrets=("a1b2c3d4",)).value, TOKEN)
        # Seven characters other than whitespace, also when the secret has a space.
        for secret, text in (("a1b2c3d", "a1b2 c3d"), ("a1b2 c3d", "a1b2c3d"), ("a1b2 c3d", "a1b2  c3d")):
            self.assertEqual(clean(text, known_secrets=(secret,)).value, text)
            self.assertEqual(clean(secret, known_secrets=(secret,)).value, TOKEN)

    def test_a_public_endpoint_entry_is_not_searched_with_whitespace(self) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.configure([ACCESS], public=["made-host.example.invalid"])
        known = ("made-host.example.invalid",)
        self.assertEqual(clean("made-host.\nexample.invalid", known_secrets=known).value, "made-host.\nexample.invalid")
        self.assertEqual(clean("made-host.example.invalid", known_secrets=known).value, TOKEN)

    def test_the_places_are_those_of_the_pattern_of_the_provider_reasons(self) -> None:
        chosen = random.Random(761)
        for _round in range(4_000):
            secret = "".join(chosen.choice("ab-") for _ in range(chosen.randint(8, 11)))
            text = "".join(
                chosen.choice(("a", "b", "-", " ", "\n", secret, " ".join(secret)))
                for _ in range(chosen.randint(1, 12))
            )
            pattern = re.compile(r"\s*".join(map(re.escape, secret)))
            wanted, at = [], 0
            while match := pattern.search(text, at):
                wanted.append(match.span())
                at = match.start() + 1
            found = S.wrapped_spans(text, S.wrapped_forms((secret,)))
            if "".join(text.split()) == text:
                # Without whitespace the secret stands there as written.
                self.assertEqual(found, [])
            else:
                self.assertEqual(S.joined_spans(found), self.overlapping(wanted), (secret, text))

    @staticmethod
    def overlapping(spans):
        return S.joined_spans(spans)

    def test_the_place_is_right_far_into_a_long_text(self) -> None:
        window = S._COPY_WINDOW
        for at in (window - 30, window - 5, window, 2 * window - 3, 3 * window + 17):
            filler = ("word  " * (at // 6 + 1))[: at]
            text = filler + "<" + WRAPPED + ">" + filler
            self.assertEqual(
                S.wrapped_spans(text, S.wrapped_forms(KNOWN)), [(at + 1, at + 1 + len(WRAPPED))], at
            )

    def test_the_shortest_known_secret_is_found_in_a_text_of_its_length(self) -> None:
        # The search passes over a text shorter than every form it looks for.
        spaced = "ab c1d2 e3f4"
        compact = "".join(spaced.split())
        for known in ((WRAPPED * 2, ACCESS, spaced), (spaced, ACCESS)):
            forms = S.wrapped_forms(known)
            self.assertEqual(list(forms), sorted(forms, key=len))
            self.assertEqual(S.wrapped_spans(compact, forms), [(0, len(compact))])
            self.assertEqual(S.wrapped_spans(compact[1:], forms), [])
            self.assertEqual(clean(compact, known_secrets=known).value, TOKEN)
            stored = S.rescan_stored_plan({"note": compact}, known_secrets=known)
            self.assertEqual(stored.value, {"note": TOKEN})

    def test_the_identity_record_checks_the_wrapped_form(self) -> None:
        registry = S.ReferenceMarkerRegistry()
        kept = registry.register_output(f"{TOKEN} {WRAPPED}", ())
        self.assertTrue(registry.output(kept))
        self.assertFalse(registry.output(kept, KNOWN))
        self.assertTrue(registry.output(registry.register_output(kept + " ", KNOWN), KNOWN))


class BareTokenTests(unittest.TestCase):
    """HAMCP-859: tokens with a public prefix and no label beside them."""

    def test_the_forms(self) -> None:
        for token in (
            GITHUB, GITHUB_FINE, SK, SK_PROJECT, *(f"gh{letter}_" + "a1" * 10 for letter in "opusr"),
            "sk-" + "Ab3" * 6 + "ab", "sk-made-" + "abcdefg1" * 4, "sk-a-b-c-d-" + "a" * 31 + "1",
            "sk-name-with-many-parts-and-then-" + "Ab3dEf6hAb3dEf6h",
        ):
            for text in (token, f"it is {token}.", f'"{token}"', f"={token}", f"/{token}/"):
                shown = clean(text)
                self.assertNotIn(token, shown.value)
                self.assertEqual(shown.value, text.replace(token, TOKEN))
                self.assertEqual(shown.redaction_categories, ("token",))

    def test_ordinary_names_stay(self) -> None:
        for text in (
            "ghp_" + "a" * 19, "xghp_" + "a1" * 12, "9ghp_" + "a1" * 12, "ghx_" + "a1" * 12, "ghp-" + "a1" * 12,
            "github_pat_" + "a" * 19, "xgithub_pat_" + "a" * 24,
            "sk-" + "a1B" * 5, "sk-" + "a1" * 10, "sk-" + "A1" * 10, "sk-" + "aB" * 10,
            "ask-" + "Ab3" * 8, "_sk-" + "Ab3" * 8, "-sk-" + "Ab3" * 8, "9sk-" + "Ab3" * 8,
            "sk-made-" + "a" * 32, "sk-made-" + "1" * 32, "sk-made-" + "abcdefg1" * 3 + "abcdefg",
            "sk-a-b-c-d-e-" + "abcdefg1" * 4, "sk-made-prefix9x-" * 1 + "abcdefg1" * 3,
            "sk-" + "kitchen-ceiling-lamp-left-1", "SK-" + "Ab3" * 8,
            # A run of 15, and a first part of nine.
            "sk-" + "Ab3" * 5 + "-made", "sk-ninechars-" + "abcdefg1" * 4,
        ):
            self.assertEqual(clean(text).value, text)

    def test_right_behind_a_hidden_part(self) -> None:
        for token in (GITHUB, GITHUB_FINE, SK, SK_PROJECT):
            self.assertEqual(clean(ACCESS + token).value, TOKEN)
            self.assertEqual(clean("Bearer Mn7made" + "\n" + token).value, f"Bearer {TOKEN}")
        for name in ("sk-" + "kitchen-ceiling-lamp-left-1", "ghp_short"):
            self.assertEqual(clean(ACCESS + name).value, TOKEN + name)

    def test_right_behind_a_new_find(self) -> None:
        # What only the finder hides is no part of a word either.
        wrapped, path = "Zq9-made-up-\n    access-secret", "/private_" + PATH_TOKEN
        for token in (GITHUB, GITHUB_FINE, SK, SK_PROJECT):
            with self.subTest(token=token):
                self.assertEqual(clean("bad " + wrapped + token).value, f"bad {TOKEN}")
                self.assertEqual(clean(path + ACCESS + token).value, f"/{TOKEN}")
                self.assertEqual(clean(path + wrapped + token).value, f"/{TOKEN}")
                # Also behind the rest of a secret that overlaps another one,
                self.assertEqual(clean(
                    "Alpha-made-Echo-made-Golf-made" + token,
                    known_secrets=("Alpha-made-Echo-made", "Echo-made-Golf-made"),
                ).value, TOKEN)
                # and behind what a rule finds only because a secret in front
                # of its word was replaced.
                self.assertEqual(
                    clean(ACCESS + "setup code 1234-567-8901" + token).value,
                    f"{TOKEN}setup code [REDACTED:matter_setup_code]",
                )
        for name in ("sk-" + "kitchen-ceiling-lamp-left-1", "ghp_short"):
            self.assertEqual(clean(wrapped + name).value, TOKEN + name)

    def test_a_generated_path_that_ends_at_a_wrapped_secret(self) -> None:
        path = "/private_" + PATH_TOKEN
        for text in (path + ACCESS, path + "Zq9-made-up-\n    access-secret", path + " ".join(ACCESS)):
            with self.subTest(text=text):
                self.assertEqual(clean(text + " here").value, f"/{TOKEN} here")

    def test_without_the_capital_only_on_request(self) -> None:
        lowered = SK.lower()
        self.assertEqual(S.bare_token_spans(lowered), [])
        self.assertEqual(S.bare_token_spans(lowered, capital=False), [(0, len(lowered))])
        self.assertEqual(S.bare_token_spans("sk-kitchen-ceiling-lamp-left", capital=False), [])


class GeneratedPathTests(unittest.TestCase):
    def test_masked_without_a_setting_in_every_form(self) -> None:
        for text in (
            f"http://made:9583/private_{PATH_TOKEN}/mcp", f"private_{PATH_TOKEN}",
            f"%2Fprivate_{PATH_TOKEN}", f"http:\\/\\/made\\/private_{PATH_TOKEN}",
        ):
            result = clean(text)
            self.assertNotIn(PATH_TOKEN, result.value)
            self.assertEqual(result.redaction_categories, ("token",))

    def test_a_token_that_ends_where_a_hidden_part_begins(self) -> None:
        shown = clean(f"/private_{PATH_TOKEN}{ACCESS}").value
        self.assertNotIn(PATH_TOKEN, shown)


class CollisionTests(unittest.TestCase):
    """A mapping whose keys now read alike is withheld whole (HAMCP-790)."""

    def judge(
        self, value, *, withheld: bool, fields: int, stored_fields: int, stored_withheld=True, known=KNOWN
    ) -> None:
        registry = S.ReferenceMarkerRegistry()
        result = clean({"made": value, "beside": {"kept": 1}}, registry=registry, known_secrets=known)
        self.assertEqual(result.value["beside"], {"kept": 1})
        self.assertEqual(result.value["made"] == TOKEN, withheld, result.value)
        self.assertEqual(result.redacted_field_count, fields)
        if withheld:
            # The marker is the one emitted for this mapping.
            self.assertTrue(registry.output(result.value["made"], known))
        stored = S.sanitize_stored_record({"made": value}, known_secrets=known)
        self.assertEqual(stored.value["made"] == TOKEN, stored_withheld)
        self.assertEqual(stored.redacted_field_count, stored_fields)
        plan = S.rescan_stored_plan({"made": value}, known_secrets=known)
        self.assertEqual(plan.value["made"] == TOKEN, withheld, plan.value)
        self.assertEqual(plan.redacted_field_count, stored_fields)

    def test_alike_before(self) -> None:
        self.judge({ACCESS: 1, SHORT: 2}, withheld=True, fields=3, stored_fields=3)

    def test_alike_only_in_the_text_before(self) -> None:
        # The older text of both is one marker with the same rest; the
        # finder hides a further, different part of one of them.
        first, second = f"password={ACCESS}", f"password={SHORT}"
        self.judge({first: 1, second: 2}, withheld=True, fields=3, stored_fields=3)
        glued = {ACCESS + GITHUB: 1, SHORT + GITHUB: 2}
        self.judge(glued, withheld=True, fields=3, stored_fields=3)
        scans = [S._Sanitizer(known_secrets=KNOWN, max_string=None)._scan(key) for key in glued]
        self.assertEqual(scans[0].base_text, scans[1].base_text)

    def test_no_longer_alike_with_the_finder(self) -> None:
        # Withheld before: a finder that hides more of one key shows none.
        known = ("abcXabc", "Mn7made")
        keys = {"abcXabcXabc": 1, "Mn7madeXabc": 2}
        self.assertEqual([clean(key, known_secrets=known).value for key in keys], [TOKEN, TOKEN + "Xabc"])
        self.judge(keys, withheld=True, fields=3, stored_fields=3, known=known)

    def test_a_stored_record_does_not_count_a_collision_of_the_finder(self) -> None:
        self.judge(
            {f"password={ACCESS}tail1": 1, f"password={ACCESS}tail2": 2},
            withheld=True, fields=3, stored_fields=2,
        )

    def test_alike_only_with_the_finder(self) -> None:
        self.judge({GITHUB: 1, SK: 2}, withheld=True, fields=3, stored_fields=0, stored_withheld=False)
        self.judge({WRAPPED: 1, ACCESS: 2}, withheld=True, fields=3, stored_fields=1, stored_withheld=False)

    def test_three_keys_and_one_that_differs(self) -> None:
        self.judge(
            {GITHUB: 1, "plain": 0, SK: 2, SK_PROJECT: 3},
            withheld=True, fields=4, stored_fields=0, stored_withheld=False,
        )
        self.judge({GITHUB: 1, "plain": 0}, withheld=False, fields=1, stored_fields=0, stored_withheld=False)

    def test_nested_values_are_still_counted(self) -> None:
        self.judge(
            {GITHUB: {"password": "x"}, SK: ACCESS},
            withheld=True, fields=5, stored_fields=2, stored_withheld=False,
        )


class LogLineTests(unittest.TestCase):
    def test_a_find_over_a_line_break_keeps_the_lines(self) -> None:
        lines = ["start", "Zq9-made-up-", "access-secret end", "key " + GITHUB, "last\r", "made up", "pass phrase x"]
        result = S.sanitize_log_lines(lines, known_secrets=KNOWN)
        self.assertEqual(len(result.value), len(lines))
        self.assertEqual(result.value[0], "start")
        self.assertEqual(result.value[3], "key " + TOKEN)
        self.assertEqual(result.value[4], "last\r")
        text = "\n".join(result.value)
        for part in ("Zq9", "access-secret", "made up", "phrase"):
            self.assertNotIn(part, text)
        self.assertIn(" end", result.value[2])


class ProducedStringTests(unittest.TestCase):
    """A string the stored-record form let through is no finished output."""

    def test_the_ordinary_call_scans_it_again(self) -> None:
        registry = S.ReferenceMarkerRegistry()
        text = GITHUB + " " + "x" * 80
        kept = S.sanitize_stored_record(text, known_secrets=KNOWN, registry=registry, max_string=60).value
        self.assertIn(GITHUB, kept)
        self.assertTrue(registry.output(kept, KNOWN, stored_record=True))
        self.assertFalse(registry.output(kept, KNOWN))
        self.assertNotIn(GITHUB, clean(kept, registry=registry).value)
        own = clean(GITHUB + " x", registry=registry).value
        self.assertIs(clean(own, registry=registry).value, own)
        self.assertIs(S.sanitize_stored_record(own, known_secrets=KNOWN, registry=registry).value, own)

    def test_an_inherited_record_keeps_the_difference(self) -> None:
        older = S.ReferenceMarkerRegistry()
        text = older.register_output(GITHUB + " made", KNOWN, screened=False)
        registry = S.ReferenceMarkerRegistry(inherits=older)
        self.assertTrue(registry.output(text, KNOWN, stored_record=True))
        self.assertFalse(registry.output(text, KNOWN))


class CutTests(unittest.TestCase):
    def test_a_cut_never_splits_a_marker(self) -> None:
        text = "abcd [REDACTED:webhook_identifier] tail"
        for limit in range(len(text) + 3):
            shown = S.cut_text(text, limit)
            self.assertLessEqual(len(shown), limit)
            self.assertTrue(text.startswith(shown))
            self.assertEqual("[" in shown, limit >= 34)
        self.assertEqual(S.cut_text(text, 5), "abcd ")
        self.assertEqual(S.cut_text(text, 38), text[:38])
        self.assertEqual(S.cut_text("plain text", 4), "plai")


if __name__ == "__main__":
    unittest.main()
