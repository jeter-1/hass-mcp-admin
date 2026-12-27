"""HAMCP-761, 779 (S1): the cases that design reviews named, with their ruled answers.

Text that an earlier release left out only for its length may appear, as long
as no secret is in it. What was withheld as a wrapped known secret still is. A
search over screened text does not tell a right guess from a wrong one. Every
value is made up.
"""

from __future__ import annotations

from functools import partial
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from hamcp640_support import row  # noqa: E402
from hamcp779_finder_corpus import ACCESS, KINDS  # noqa: E402
from hamcp779_stored_support import squashed  # noqa: E402
from tests import test_hamcp481_native_search_engine as native  # noqa: E402
from tests import test_hamcp640_core_dashboard as dashboards  # noqa: E402
from tests import test_hamcp876_redacted_pages as pages  # noqa: E402

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.configuration_definitions import credentials  # noqa: E402
from ha_mcp_engineering.incident_logs import host_journal  # noqa: E402
from ha_mcp_engineering.sanitization import marker_like_text, sanitize_untrusted_data  # noqa: E402
from ha_mcp_engineering.search.config_files import read_native_yaml_file  # noqa: E402

MARKER = "[REDACTED:token]"
WRAPPED = KINDS["wrapped"][0]
# No rule but that for known secrets hides this one.
PLAIN = "Quiet-lamp-orchard"
PLAIN_WRAPPED = "Quiet-lamp-\n    orchard"


class LeftOutForLengthTests(pages.RedactedPages):
    """R7-01 and r4 D06a."""

    def setUp(self) -> None:
        super().setUp()
        secret_set.configure([ACCESS])

    async def test_two_matching_rows_one_to_a_page(self) -> None:
        # The second row matches the query inside the hidden text only, and
        # its name holds the whole name of the first.
        for size in (100, 3_000, 6_400, 6_800, 7_200, 9_000):
            name = "access-secret " + "x" * size
            rows = [
                {"entity_id": "sensor.a_made", "state": "on", "attributes": {"friendly_name": name}},
                {"entity_id": "sensor.b_made", "state": "on",
                 "attributes": {"friendly_name": f"{WRAPPED} {name}"}},
            ]
            with self.subTest(size=size):
                walked = await self.walk(
                    "search_entities", rows, query="access-secret", limit=1, size_limit=8192)
                self.assertNotIn(squashed(ACCESS), squashed(json.dumps(walked).replace("\\n", "")))
                listed = self.seen("search_entities", walked)
                named = [name for page in walked for name in page.get("omitted_ids", ())]
                self.assertEqual(sorted(listed + named), ["sensor.a_made", "sensor.b_made"])
                self.assertEqual({page["total"] for page in walked}, {2})

    def test_text_behind_a_cut_may_appear_and_holds_no_secret(self) -> None:
        # The marker is shorter than what it replaces, so the cut comes later.
        spread = "\n".join(ACCESS)
        text = spread + " then " + "abcdefghij" * 6
        shown = sanitize_untrusted_data(text, known_secrets=(ACCESS,), max_string=60).value
        self.assertTrue(shown.startswith(MARKER + " then abc"), shown)
        self.assertNotIn(squashed(ACCESS)[:8], squashed(shown))


class YamlDashboardTests(dashboards.Base):
    """R7-02: the size that counts is that of what is shown."""

    LIMIT = 60_000

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(secret_set.reset)
        self.socket.listing = [row("synthetic-yaml", mode="yaml", filename="ui-lovelace.yaml")]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        Path(folder.name, "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
        self.file = Path(folder.name, "ui-lovelace.yaml")
        self.provider._yaml_reader = partial(read_native_yaml_file, bases=((folder.name, "mount_config"),))

    async def test_a_dashboard_that_fits_once_its_secrets_are_replaced(self) -> None:
        cards = [{"type": "markdown", "content": f"card {index}: " + "plain, " * 260
                  + (PLAIN_WRAPPED if index < 6 else "")} for index in range(36)]
        body = json.dumps({"title": "Made up", "views": [{"title": "Home", "cards": cards}]})
        self.assertGreater(len(body), self.LIMIT)
        self.file.write_text(body, encoding="utf-8")
        error = await self.failure(self.fetched("synthetic-yaml", response_limit=self.LIMIT))
        self.assertIs(error.details.get("configuration_returned"), False, error.details)

        secret_set.configure([PLAIN])
        result = await self.fetched("synthetic-yaml", response_limit=self.LIMIT)
        self.assertNotIn("orchard", json.dumps(result.data))
        shown = [card["content"] for card in result.data["configuration"]["views"][0]["cards"]]
        self.assertEqual(shown[6:], [card["content"] for card in cards[6:]])
        for content in shown[:6]:
            self.assertRegex(content, r"\A\[REDACTED:[a-z_]+\]\Z")
        self.assertEqual(result.completeness, "partial")


class SquashedCredentialTests(unittest.TestCase):
    """R7-05: the floor of eight characters is that of the new search only."""

    def test_three_controls_are_withheld_as_before(self) -> None:
        self.addCleanup(secret_set.reset)
        for secret, configured in (("Ab3 Cd4e", True), ("Kq7z", False), ("Mn5Op6Qr8s", True)):
            for given in ((secret,), ()) if configured else ((secret,),):
                secret_set.configure([secret] if configured else [])
                compact = "".join(secret.split())
                text = f"value {compact[:2]} {compact[2:]} here"
                with self.subTest(secret=secret, given=given):
                    self.assertNotIn(secret, text)
                    for labelled in (False, True):
                        self.assertEqual(
                            credentials.screen_rule(text, given, labelled=labelled),
                            (credentials.WITHHELD_MARKER, "known_secret.squashed"))
                    self.assertEqual(
                        host_journal.screen_text_rule(text.encode(), given)[2], "known_secret.squashed")


class GuessTests(native.World):
    """R7-06: a query is compared with what the reader may see."""

    async def test_a_right_and_a_wrong_guess_give_the_same_reply(self) -> None:
        self.addCleanup(secret_set.reset)
        for configured in (True, False):
            secret_set.reset()
            secret_set.configure([PLAIN] if configured else [])
            self.secrets = (PLAIN,) if configured else ()
            for entity_id in ("automation.morning", "script.wake"):
                self.bodies[entity_id]["description"] = f"Said {PLAIN_WRAPPED} aloud"
            for right, wrong in (("quiet-lamp", "quiet-lark"), ("orchard", "orphans")):
                replies = []
                for guess in (right, wrong):
                    result = await self.go(query=guess, include_config=True)
                    replies.append(json.dumps(result).replace(guess, "GUESS"))
                with self.subTest(right=right, configured=configured):
                    # Without a secret the right word is found: the search
                    # does read the description.
                    (self.assertEqual if configured else self.assertNotEqual)(*replies)
                    if configured:
                        self.assertNotIn(squashed(PLAIN), squashed(replies[0].replace("\\n", "")))


class AsteriskTests(unittest.TestCase):
    """R7-03: eight asterisks are an ordinary value; no reply writes them for a secret."""

    def test_asterisks_are_no_marker(self) -> None:
        self.assertFalse(marker_like_text("********"))
        self.assertNotIn("*", sanitize_untrusted_data(WRAPPED, known_secrets=(ACCESS,)).value)


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in (LeftOutForLengthTests, YamlDashboardTests, SquashedCredentialTests, GuessTests,
                 AsteriskTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


if __name__ == "__main__":
    unittest.main()
