"""HAMCP-652, HAMCP-897: the gateway class publishes none of the real 9.2.0 catalog.

No started add-on connects the class any more (test_hamcp897_no_ha_mcp_call).
Until HAMCP-652 removes it, this pins that even a connected and admitted gateway
would withhold every read of the reviewed 82-tool catalog.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

import test_hamcp162_yaml_admission as adm  # noqa: E402

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    RETIRED_DELEGATED_READS,
)

OPTIONAL = {
    "ha_config_get_yaml": "withheld:delegated_read_retired",
    **{name: "prohibited_withheld" for name in (
        "ha_delete_file", "ha_list_files", "ha_read_file", "ha_write_file")},
}


class EveryReadIsWithheld(adm.Harness):
    async def test_the_real_catalog_is_recognised_and_nothing_is_published(self):
        # The real 82-tool 9.2.0 catalog: 77 reviewed plus the 5 optional filesystem tools.
        gateway, transport = await self.gateway("9.2.0")
        view = gateway.health_projection()
        self.assertEqual(view["upstream_advertised_tool_count"], 82)
        # All 27 reviewed reads are recognised, retired and withheld.
        self.assertEqual(view["reviewed_automatic_read_count"], 27)
        self.assertEqual(view["exact_matched_automatic_read_count"], 27)
        self.assertEqual(view["core_withheld_read_count"], 27)
        self.assertEqual(view["dynamically_exposed_count"], 0)
        self.assertEqual(view["exposed_tools"], [])
        self.assertEqual(gateway._exposed, {})
        self.assertEqual(
            {entry.upstream_name for entry in gateway._policy.tools if entry.is_read_route}
            - RETIRED_DELEGATED_READS,
            set(),
        )
        self.assertEqual(
            {name: view["optional_tools"].get(name) for name in OPTIONAL}, OPTIONAL)
        self.assertEqual(transport.sent, [])


if __name__ == "__main__":
    unittest.main()
