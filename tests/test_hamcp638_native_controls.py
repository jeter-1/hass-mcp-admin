"""HAMCP-638 class sweep: fan/power/helper controls must not depend on ha-mcp.

Red until the native provider lands: each test names one class of ha-mcp
dependency that the native replacement removes.  Source-level and offline.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
CONTROL_PROVIDERS = (
    "providers/upstream_fan.py",
    "providers/upstream_power.py",
    "providers/upstream_helper_value.py",
)
CONTROL_SURFACE = CONTROL_PROVIDERS + (
    "fan/adapter.py",
    "fan/service.py",
    "power/service.py",
    "helper_value/service.py",
    "tools/fan.py",
    "tools/power.py",
    "tools/helper.py",
)
HA_MCP_TOOLS = ("ha_get_state", "ha_list_services", "ha_call_service")


def _source(relative):
    return (ENGINE / relative).read_text(encoding="utf-8")


class NativeControlsClassSweep(unittest.TestCase):
    def test_no_ha_mcp_tool_name_on_the_control_surface(self):
        offenders = {
            relative: [name for name in HA_MCP_TOOLS if name in _source(relative)]
            for relative in CONTROL_SURFACE
        }
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_providers_do_not_open_an_ha_mcp_transport(self):
        offenders = [
            relative for relative in CONTROL_PROVIDERS
            if re.search(r"McpReadGatewayTransport|parse_upstream_dashboard_endpoint",
                         _source(relative))
        ]
        self.assertEqual(offenders, [])

    def test_providers_do_not_require_a_reviewed_ha_mcp_catalog(self):
        offenders = [
            relative for relative in CONTROL_PROVIDERS
            if re.search(r"REQUIRED_TOOLS|load_reviewed_upstream_release_registry",
                         _source(relative))
        ]
        self.assertEqual(offenders, [])

    def test_control_dispatch_takes_no_ha_mcp_provider_lock(self):
        self.assertNotIn("HA_MCP_PROVIDER_LOCK_KEY", _source("fan/adapter.py"))

    def test_control_readiness_names_no_ha_mcp_authority_token(self):
        offenders = [
            relative for relative in CONTROL_PROVIDERS
            if "provider_authority_token" in _source(relative)
        ]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
