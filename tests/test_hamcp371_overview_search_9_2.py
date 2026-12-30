"""HAMCP-371 S11: ``name`` on search and overview rows, and ``ha_mcp_update``.

Research G rulings 2c and 2d, as the recorded output-key contract of ha-mcp
9.2.0 holds them. The native reads are held against that contract
(``tests/support/ha_mcp_920.py``), so its two ruled rows are pinned here. The
delegated reads and their health case went with ha-mcp (HAMCP-652).
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from tests.support import ha_mcp_920  # noqa: E402

READS = ha_mcp_920.CONTRACT["reads"]
OVERVIEW, SEARCH = "ha_get_overview", "ha_search"
UPDATE = ("current", "latest", "update_available")
UPDATE_DROPS = ("python_required", "upgrade_command")


class Contract(unittest.TestCase):

    def test_overview_row(self):
        row = READS[OVERVIEW]
        for name in ("name", "ha_mcp_update", *UPDATE):
            with self.subTest(name=name):
                self.assertEqual(row["new_in_9_2_0"][name]["status"], "admitted")
                self.assertTrue(row["new_in_9_2_0"][name]["source"].startswith("research G ruling 2d"))
                self.assertIn(name, ha_mcp_920.admitted(OVERVIEW))
        for name in UPDATE_DROPS:
            with self.subTest(name=name):
                self.assertIn(name, row["policy_drops"])
                self.assertIn(name, ha_mcp_920.policy_drops(OVERVIEW))
                self.assertNotIn(name, ha_mcp_920.admitted(OVERVIEW))
        # No receipt carries the object or an overview entity-row name.
        for name in ("ha_mcp_update", *UPDATE):
            self.assertEqual(row["new_in_9_2_0"][name]["observed_9_2_0_profiles"], [])

    def test_search_row(self):
        self.assertIn("name", ha_mcp_920.admitted(SEARCH))
        # Profile A carries ``name`` on other rows.
        self.assertIn("B", READS[SEARCH]["new_in_9_2_0"]["name"]["observed_9_2_0_profiles"])



if __name__ == "__main__":
    unittest.main()
