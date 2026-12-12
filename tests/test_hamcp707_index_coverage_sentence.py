"""HAMCP-707 (D19 J15): a missing coverage row names no beta limit.

When the dependency index has no row for a requested source type, the impact
and integrity coverage rows said the inspection "is not supported by this
beta". The product is no longer a beta, and the true reason is that the index
did not supply that configuration. Both rows now say so.

Synthetic: the coverage builders are called with no index rows.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.impact.provider import DirectHaImpactProvider  # noqa: E402
from ha_mcp_engineering.impact.provider import SOURCE_TYPES as IMPACT_SOURCES  # noqa: E402
from ha_mcp_engineering.integrity.provider import DirectHaIntegrityProvider  # noqa: E402
from ha_mcp_engineering.integrity.provider import SOURCE_TYPES as INTEGRITY_SOURCES  # noqa: E402

SENTENCE = "The dependency index does not supply {} configuration for this analysis."


class MissingRowSentence(unittest.TestCase):
    def assert_rows(self, rows, source_types):
        self.assertEqual([row.source_type for row in rows], list(source_types))
        for row in rows:
            with self.subTest(source_type=row.source_type):
                self.assertEqual(row.completeness, "not_supported")
                self.assertEqual(row.warnings, [SENTENCE.format(row.source_type)])
                self.assertNotIn("beta", " ".join(row.warnings))

    def test_impact_rows(self):
        rows = DirectHaImpactProvider._static_coverage(
            None, [], set(IMPACT_SOURCES), [], rebuilt=True, sanitation_failures={},
            dynamic_uncertainty_counts={}, dynamic_truncated_counts={})
        self.assert_rows(rows, IMPACT_SOURCES)

    def test_integrity_rows(self):
        rows = DirectHaIntegrityProvider._configuration_coverage(
            None, [], set(INTEGRITY_SOURCES), [], [], sanitation_failures={}, rebuilt=True)
        self.assert_rows(rows, INTEGRITY_SOURCES)

    def test_no_coverage_sentence_names_a_beta(self):
        package = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
        for path in (package / "impact" / "provider.py", package / "integrity" / "provider.py"):
            with self.subTest(path=path.name):
                self.assertNotIn("by this beta", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
