"""HAMCP-319 section 7 ledger row 16 (``ha_get_history``), re-pinned to ha-mcp 9.2.0. Offline.

Section 6.1 statistics projection ``ha-mcp-9.1.0-history-statistics-v1`` and
section 1.2 rule 3 state rows: the projection's registration, pins and
completeness, and the scenarios ``test_hamcp371_history_offsets`` projects.
HAMCP-652: the runs through the read gateway went with it. The fixtures are


class S (``tests/fixtures/ha_mcp_9_2_0/history/provenance.json``, cited at
ha-mcp 9.2.0 ``51e3aac7``; the 8.5.0 sides keep their 8.5.0 citations). Synthetic
data and credentials only; no live Home Assistant, no network.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]



from ha_mcp_engineering.providers import upstream_history_9_1 as history  # noqa: E402
from ha_mcp_engineering.providers import upstream_history_9_2 as history_9_2  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1  # noqa: E402

FIXTURES = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/responses.json").read_text("utf-8")
)
PROVENANCE = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/provenance.json").read_text("utf-8")
)
SCENARIOS = FIXTURES["scenarios"]
TOOL = "ha_get_history"
PINS = {"summary": False, "include_schema": False, "core_options": None}
CANARY = "SYNTHETIC-CANARY-319-HIST"
HISTORY_SCENARIOS = (
    "history_minimal", "history_attributes", "history_fields_typo", "history_timezone_failed",
)
STATISTICS_SCENARIOS = (
    "statistics_default_types", "statistics_requested_units_unknown_and_empty",
    "statistics_unitless_timezone_failed",
)
# HAMCP-437: the release the gateway cases drive, and its three count fields.
CURRENT = "9.2.0"


def scenario(name, version):
    entry = SCENARIOS[name]
    side = "ha_mcp_9_2_0" if version in ("9.1.0", CURRENT) else "ha_mcp_8_5_0"
    return deepcopy(entry["arguments"]), deepcopy(entry[side])


class Row16Tests(unittest.TestCase):
    """The history projection, its dispatch pins and its fixtures."""

    def test_91_parity_row_16_projection_registered_and_dispatch_pins(self):
        self.assertIs(upstream_reads_9_1._projector_tables()[TOOL][0], history.project)
        self.assertEqual(history.PROJECTION_ID, "ha-mcp-9.1.0-history-statistics-v1")
        # The 9.2.0 row runs its own time check and key filter, then the 9.1 projection.
        self.assertIs(history_9_2.PROJECTIONS[TOOL][0], history_9_2.project)
        self.assertEqual(history_9_2.dispatch_arguments({"entity_ids": "sensor.a"}),
                         {"entity_ids": "sensor.a", **PINS})
        self.assertEqual(history.dispatch_arguments({"entity_ids": "sensor.a"}),
                         {"entity_ids": "sensor.a", **PINS})
        # A caller value never overrides a pin.
        self.assertEqual(history.dispatch_arguments({"entity_ids": "sensor.a", "summary": True})["summary"], False)
        with self.assertRaises(ValueError):
            history.dispatch_arguments({"entity_ids": "sensor.a", "source": "statistics", "period": "decade"})

    def test_91_parity_row_16_completeness_reads_only_fixed_markers(self):
        unit = ("sensor.synthetic_energy: statistics output unit is unknown (statistics_metadata_missing); "
                "do not infer it from current state attributes.")
        self.assertEqual(history.completeness({"data": {"success": True}}), (False, []))
        self.assertEqual(history.completeness({"data": {"warnings": [unit, unit]}}),
                         (True, [history.UNITS_UNKNOWN_WARNING]))
        for payload in ({"data": {"warnings": [CANARY]}}, {"data": {"warnings": "x"}}, {"data": []}, None,
                        {"data": {"warnings": [{"text": CANARY}]}}):
            with self.subTest(payload=payload):
                self.assertEqual(history.completeness(payload), (True, [history.UNVERIFIED_WARNING]))

    def test_92_parity_row_16_fixture_provenance_covers_every_fixture(self):
        named = set(PROVENANCE["fixtures"])
        expected = {f"scenarios/{name}/{side}" for name in SCENARIOS for side in ("ha_mcp_9_2_0", "ha_mcp_8_5_0")}
        expected.add("refusals_8_5_0/statistics_invalid_period")
        self.assertEqual(named, expected)
        self.assertEqual({entry["class"] for entry in PROVENANCE["fixtures"].values()}, {"S"})


# HAMCP-511: HistorySlicesRowTests is retired. get_history_slices no longer
# maps through this row: it reads Core's /api/history/period natively
# (``history_slices/native.py``), so the gateway's slice reader, the
# per-release slice parsers and their envelopes are gone. Row 16 above still
# covers the delegated ``ha_get_history`` tool; the native read is covered by
# ``test_hamcp131_history_slices`` and ``test_hamcp511_native_history_slices``.


if __name__ == "__main__":
    unittest.main()
