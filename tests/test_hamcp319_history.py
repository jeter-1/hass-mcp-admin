"""HAMCP-319 section 7 ledger row 16 (``ha_get_history``): the recorded fixtures. Offline.

HAMCP-652 removed the ha-mcp read gateway and its projections; the native reads
are covered by ``test_hamcp131_history_slices`` and
``test_hamcp511_native_history_slices``.  ``test_hamcp592_parity_matrix`` still
compares a native read with these fixtures, so their provenance stays checked.
They are class S (``tests/fixtures/ha_mcp_9_2_0/history/provenance.json``, cited
at ha-mcp 9.2.0 ``51e3aac7``; the 8.5.0 sides keep their 8.5.0 citations).
Synthetic data and credentials only; no live Home Assistant, no network.
"""
from __future__ import annotations

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

FIXTURES = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/responses.json").read_text("utf-8")
)
PROVENANCE = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/provenance.json").read_text("utf-8")
)
SCENARIOS = FIXTURES["scenarios"]


class Row16Tests(unittest.TestCase):
    """Every recorded history fixture has a provenance entry."""

    def test_92_parity_row_16_fixture_provenance_covers_every_fixture(self):
        named = set(PROVENANCE["fixtures"])
        expected = {f"scenarios/{name}/{side}" for name in SCENARIOS for side in ("ha_mcp_9_2_0", "ha_mcp_8_5_0")}
        expected.add("refusals_8_5_0/statistics_invalid_period")
        self.assertEqual(named, expected)
        self.assertEqual({entry["class"] for entry in PROVENANCE["fixtures"].values()}, {"S"})


if __name__ == "__main__":
    unittest.main()
