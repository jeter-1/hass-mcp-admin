"""HAMCP-809 (D124b), after HAMCP-860 A1: the add-on tools that are served.

2.19 shipped the beta.23 add-on surface. A1 (release 2.21.0) serves the native
``ha_get_app`` (test_hamcp860_native_app_inventory pins it) and changes nothing
else, so the restart plan tool still equals beta.23 exactly and no other add-on
tool is served.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

RESTART_TOOL = "create_addon_restart_plan"
# Computed from the v2.4.2-beta.23 tree with the same functions below.
BETA23_RESTART_ROWS_SHA256 = (
    "ba2915dfbe29f643365a5922600a745b18402d67867ca9cdf2546b8575b8cb6c"
)
BETA23_RESTART_TOOL_SHA256 = (
    "e3782ba9e4dddf50bb3bccf08c25d79195e8558a8859329a1dfda5d63dd66f9a"
)


def restart_rows_digest() -> str:
    rows = [
        [table_name, row]
        for table_name in (
            "BETA_NATIVE_CAPABILITIES", "CAPABILITIES", "CAPABILITY_PROVIDER_MATRIX"
        )
        for row in getattr(capabilities, table_name)
        if row["tool"] == RESTART_TOOL
    ]
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, default=str).encode()
    ).hexdigest()


def served_tools():
    return get_registered_server()._tool_manager


class ServedAddonToolTests(unittest.TestCase):
    def test_the_restart_catalog_rows_equal_beta23(self):
        self.assertEqual(restart_rows_digest(), BETA23_RESTART_ROWS_SHA256)

    def test_the_served_restart_tool_equals_beta23(self):
        tool = served_tools().get_tool(RESTART_TOOL)
        digest = hashlib.sha256(
            json.dumps(
                {"d": tool.description, "p": tool.parameters}, sort_keys=True
            ).encode()
        ).hexdigest()
        self.assertEqual(digest, BETA23_RESTART_TOOL_SHA256)

    def test_the_static_addon_tools_are_the_list_and_the_restart_plan(self):
        names = {
            tool.name
            for tool in served_tools().list_tools()
            if "addon" in tool.name
            or tool.name.endswith("_app")
            or "supervisor" in tool.name
        }
        self.assertEqual(names, {"ha_get_app", RESTART_TOOL})


if __name__ == "__main__":
    unittest.main()
