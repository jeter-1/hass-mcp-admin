"""HAMCP-644 class sweep: reload, Home Assistant restart and backup create.

Red until the native operations land.  Add-on restart stays on ha-mcp until
the 2.17 add-on build (D4), so only the three native operations are swept.
Source-level and offline.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
NATIVE_TOOLS = ("ha_reload_core", "ha_restart", "ha_manage_backup")
OPERATIONAL_SURFACE = (
    "providers/operational_lifecycle.py",
    "providers/operational_backup.py",
    "governance/operational_lifecycle.py",
    "governance/operational.py",
)


def _source(relative):
    return (ENGINE / relative).read_text(encoding="utf-8")


class NativeOperationalClassSweep(unittest.TestCase):
    def test_no_ha_mcp_tool_name_for_the_three_native_operations(self):
        offenders = {
            relative: [n for n in NATIVE_TOOLS
                       if re.search(r"""["']%s["']""" % n, _source(relative))]
            for relative in OPERATIONAL_SURFACE
        }
        self.assertEqual({k: v for k, v in offenders.items() if v}, {})

    def test_backup_provider_opens_no_ha_mcp_transport(self):
        self.assertNotRegex(
            _source("providers/operational_backup.py"),
            r"McpReadGatewayTransport|parse_upstream_dashboard_endpoint",
        )

    def test_f3_runtime_identity_is_not_unconditionally_the_addon_read(self):
        # Reload, HA restart and backup plans must not need the ha_get_app
        # add-on identity; only add-on restart keeps it.  Each of the three
        # places that read the add-on identity must see the native branch first.
        source = _source("f3_runtime/runtime.py")
        self.assertIn("def _native_operational_identity(plan", source)
        reads = [m.start() for m in re.finditer(
            r"await self\._provider_identity\(\)", source)]
        self.assertTrue(reads)
        for start in reads:
            window = source[max(0, start - 900):start]
            with self.subTest(offset=start):
                self.assertIn("_native_operational_identity(plan)", window)

    def test_backup_provider_does_not_use_the_release_catalog_gate(self):
        # After 644 the reviewed release-catalog gate serves only restart_addon.
        source = _source("providers/operational_backup.py")
        for name in ("validate_reviewed_release_catalog",
                     "admit_reviewed_catalog_for_dispatch",
                     "load_reviewed_upstream_release_registry",
                     "upstream_tool_policy"):
            with self.subTest(name=name):
                self.assertNotIn(name, source)


class AddonRestartStaysOnHaMcpUntil217(unittest.TestCase):
    """Guard (green today): restart_addon is out of 644's native scope (D4).

    It keeps dispatching through ha-mcp, with the add-on identity read and the
    whole-catalog gate, until the 2.17 add-on build.  A native rewrite of the
    other three operations must not silently drop or widen this path.
    """

    def test_addon_restart_tool_and_identity_read_remain(self):
        source = _source("providers/operational_lifecycle.py")
        self.assertRegex(source, r'APP_ACTION_TOOL\s*=\s*"ha_manage_app"')
        self.assertRegex(source, r'APP_READ_TOOL\s*=\s*"ha_get_app"')

    def test_catalog_gate_for_the_addon_path_remains(self):
        source = _source("providers/operational_lifecycle.py")
        self.assertIn("def _stock_catalog_tools(", source)
        self.assertIn("validate_reviewed_release_catalog(", source)


if __name__ == "__main__":
    unittest.main()
