"""HAMCP-779 (S1): dependency evidence keeps the bytes a stored plan was
approved with, though the finder now reads a secret in them.

The evidence of a stored plan is built again before each dispatch and compared
with its fingerprint. A text only the new finder reads another way must
therefore stay as it is here; it is hidden where it leaves the server. Every
value is made up.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from hamcp779_finder_corpus import GITHUB, GITHUB_FINE, KINDS, SK  # noqa: E402
from test_beta39_evidence_bounds import _obligation  # noqa: E402

from ha_mcp_engineering.dependency.models import MAX_OBLIGATION_VALUE_BYTES  # noqa: E402

LISTS = {
    "exact_entity_ids": "input_boolean.", "literal_selectors": "", "context_provenance": "",
    "possible_entity_domains": "",
}
TEXTS = ("external_template_name", "source_name", "source_state")
# New finds that need no configured secret; the evidence is built without one.
NEW = (GITHUB, GITHUB_FINE, SK, KINDS["generated_path"][0])


class StoredEvidenceTests(unittest.TestCase):
    def made(self, **fields):
        return _obligation(outcome="exact_dependency", lock_projection="exact", **fields)

    def test_a_new_find_changes_no_evidence(self):
        for text in NEW:
            for name, prefix in LISTS.items():
                with self.subTest(field=name, text=text[:6]):
                    item = self.made(**{name: (prefix + text, "plain")})
                    self.assertEqual(getattr(item, name), (prefix + text, "plain"))
                    self.assertFalse(item.evidence_bounded)
                    self.assertEqual(
                        (item.outcome, item.lock_projection), ("exact_dependency", "exact"))
            for name in TEXTS:
                with self.subTest(field=name, text=text[:6]):
                    item = self.made(**{name: text})
                    self.assertEqual(getattr(item, name), text)
                    self.assertFalse(item.evidence_bounded)

    def test_what_the_release_found_is_still_a_digest(self):
        old = KINDS["password"][0]
        for name in LISTS:
            with self.subTest(field=name):
                item = self.made(**{name: (f"{old} {GITHUB}",)})
                self.assertRegex(getattr(item, name)[0], r"^sha256:[0-9a-f]{32}$")
                self.assertTrue(item.evidence_bounded)
                # Never "no dependency": the loss closes the plan.
                self.assertEqual(
                    (item.outcome, item.lock_projection),
                    ("coverage_failure", "coverage_failure"))
        for name in TEXTS:
            with self.subTest(field=name):
                item = self.made(**{name: old})
                self.assertRegex(getattr(item, name), r"^sha256:[0-9a-f]{32}$")
                self.assertTrue(item.evidence_bounded)

    def test_an_exclusion_that_loses_its_evidence_is_no_exclusion(self):
        item = _obligation(
            outcome="proven_target_exclusion",
            exact_entity_ids=("light." + KINDS["password"][0],),
        )
        self.assertEqual(item.outcome, "coverage_failure")
        kept = _obligation(outcome="proven_target_exclusion", exact_entity_ids=("light." + GITHUB,))
        self.assertEqual(kept.exact_entity_ids, ("light." + GITHUB,))
        self.assertEqual(kept.outcome, "proven_target_exclusion")

    def test_a_long_copy_of_its_own_place(self):
        for middle, digested in ((GITHUB, True), (KINDS["password"][0], False)):
            with self.subTest(digested=digested):
                path = "$." + middle + "." + "x" * MAX_OBLIGATION_VALUE_BYTES
                item = self.made(
                    config_path=path, context_provenance=("configuration_path:" + path,))
                self.assertEqual(item.context_digested, digested)
                self.assertEqual(
                    item.outcome, "exact_dependency" if digested else "coverage_failure")


if __name__ == "__main__":
    unittest.main()
