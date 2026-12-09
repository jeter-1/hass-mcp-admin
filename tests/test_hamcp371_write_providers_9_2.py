"""HAMCP-371 SB: the 9.2.0 release rows that name the retired ha-mcp power, fan and helper contracts.

HAMCP-638 moved the typed power, fan and helper-value controls from three
ha-mcp tool calls (``ha_get_state``, ``ha_list_services``, ``ha_call_service``)
to a native Core provider.  The per-version ha-mcp 9.2.0 catalog binding, the
required-descriptor drift refusals, the unbound or unreviewed-peer refusals and
the strict ``/catalog/full`` endpoint-form refusals no longer exist for these
controls, and neither do the 9.2.0 peer harness and the two suites that re-ran
the shipped typed tests against the 9.2.0 capture.

What still applies is kept here: the retained 9.2.0 rows keep naming the S8
registry entry ``ha-mcp-v9.2.0-9de5bf6c`` and source commit ``51e3aac7``, because
a receipt written by the ha-mcp path keeps its contract string and stays
readable for recovery; the native provider refuses to prepare or dispatch those
strings (``tests/test_native_control_provider.py``).

No endpoint, household target or production material is used.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.fan.contracts import FAN_CONTRACTS, FAN_RELEASES  # noqa: E402
from ha_mcp_engineering.helper_value.contracts import HELPER_RELEASES  # noqa: E402
from ha_mcp_engineering.power.contracts import POWER_CONTRACTS, POWER_RELEASES  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import load_reviewed_upstream_release_registry  # noqa: E402

VERSION = "9.2.0"
ENTRY = "ha-mcp-v9.2.0-9de5bf6c"
SOURCE = "51e3aac788482a081807591cd5d58d07dc4e540b"
ROWS = {"power": POWER_RELEASES, "fan": FAN_RELEASES, "helper": HELPER_RELEASES}


class ReleaseRows(unittest.TestCase):

    def test_rows_name_the_reviewed_920_registry_entry(self):
        release = load_reviewed_upstream_release_registry().by_version[VERSION]
        self.assertEqual((release.entry_id, release.source_commit), (ENTRY, SOURCE))
        self.assertEqual(release.provider_disposition("read_gateway"), "admitted")
        for kind, rows in ROWS.items():
            with self.subTest(kind=kind):
                self.assertEqual(rows[VERSION][:2], (ENTRY, SOURCE))
        self.assertEqual(POWER_RELEASES[VERSION][2], "core-2026.9.2-ha-mcp-9.2.0-single-power-v1")
        self.assertEqual(FAN_RELEASES[VERSION][2], "core-2026.9.2-ha-mcp-9.2.0-single-fan-v1")
        self.assertIn(POWER_RELEASES[VERSION][2], POWER_CONTRACTS)
        self.assertIn(FAN_RELEASES[VERSION][2], FAN_CONTRACTS)


if __name__ == "__main__":
    unittest.main()
