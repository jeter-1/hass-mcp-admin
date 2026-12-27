"""HAMCP-735 (R724-01, D61b): retired delegated reads leave the provider matrix.

HAMCP-730 (#722) retired ha_get_integration, but CAPABILITY_PROVIDER_MATRIX
kept its row, so an unfiltered list_capabilities still published it with
selected_provider upstream_platform_reads.  Class rule: every name in
RETIRED_DELEGATED_READS that is not also a static Engineering tool is absent
from the matrix, from the published catalog and from the recorded
provider-matrix inventory.  Retired names with a same-named native tool
(ha_config_get_yaml, ha_get_skill_guide) keep their native row.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering.capabilities import (  # noqa: E402
    CAPABILITY_PROVIDER_MATRIX,
    build_capability_catalog,
)
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.tools import ENGINEERING_STATIC_TOOL_NAMES  # noqa: E402


MATRIX_JSON = ROOT / "docs" / "read_coverage_matrix.json"
RETIRED_WITHOUT_NATIVE = RETIRED_DELEGATED_READS - frozenset(ENGINEERING_STATIC_TOOL_NAMES)
RETIRED_WITH_NATIVE = RETIRED_DELEGATED_READS & frozenset(ENGINEERING_STATIC_TOOL_NAMES)


class RetiredMatrixRows(unittest.TestCase):
    def test_class_is_not_empty(self):
        # The rule must have something to bite on: the reviewer's case is in it.
        self.assertIn("ha_get_integration", RETIRED_WITHOUT_NATIVE)
        self.assertEqual(
            RETIRED_WITH_NATIVE,
            # HAMCP-860: ha_get_app retired in 2.21 and served natively.
            # HAMCP-897: so is ha_search.
            frozenset({"ha_config_get_yaml", "ha_get_skill_guide", "ha_get_app",
                       "ha_search"}),
        )

    def test_matrix_has_no_retired_delegated_row(self):
        tools = {row["tool"] for row in CAPABILITY_PROVIDER_MATRIX}
        self.assertEqual(sorted(tools & RETIRED_WITHOUT_NATIVE), [])

    def test_unfiltered_catalog_publishes_no_retired_row(self):
        published = {row["tool"] for row in build_capability_catalog()["provider_matrix"]}
        self.assertEqual(sorted(published & RETIRED_WITHOUT_NATIVE), [])
        self.assertEqual(len(published), len(CAPABILITY_PROVIDER_MATRIX))

    def test_same_named_native_rows_stay(self):
        rows = {row["tool"]: row for row in CAPABILITY_PROVIDER_MATRIX}
        for name in sorted(RETIRED_WITH_NATIVE):
            with self.subTest(name=name):
                self.assertIn(name, rows)
                self.assertEqual(rows[name]["selected_provider"], "engineering")
                self.assertEqual(rows[name]["trust_mode"], "reviewed_native_read")

    def test_no_matrix_row_selects_a_retired_upstream_read(self):
        for row in CAPABILITY_PROVIDER_MATRIX:
            if row["selected_provider"] != "engineering":
                with self.subTest(tool=row["tool"]):
                    self.assertNotIn(row["tool"], RETIRED_DELEGATED_READS)

    def test_recorded_inventory_has_no_retired_row(self):
        matrix = json.loads(MATRIX_JSON.read_text(encoding="utf-8"))
        items = matrix["inventory"]["provider_registry"]["items"]
        recorded = {key.split(":", 1)[1] for key in items if key.startswith("provider_matrix:")}
        self.assertEqual(sorted(recorded & RETIRED_WITHOUT_NATIVE), [])
        self.assertTrue(RETIRED_WITH_NATIVE <= recorded)


if __name__ == "__main__":
    unittest.main()
