"""HAMCP-644 class sweep: reload, restarts and backup create.

No operational code names a tool of ha-mcp. The add-on restart joined the
sweep when its ha-mcp route went (HAMCP-898). Source-level and offline.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
NATIVE_TOOLS = ("ha_reload_core", "ha_restart", "ha_manage_backup",
                "ha_manage_app", "ha_get_app")
OPERATIONAL_SURFACE = (
    "providers/operational_backup.py",
    "governance/operational_lifecycle.py",
    "governance/operational.py",
)


def _source(relative):
    return (ENGINE / relative).read_text(encoding="utf-8")


class NativeOperationalClassSweep(unittest.TestCase):
    def test_no_ha_mcp_tool_name_for_the_native_operations(self):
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

    def test_f3_runtime_reads_no_addon_identity_of_ha_mcp(self):
        # No plan needs the add-on identity of ha-mcp any more (HAMCP-898):
        # the native identity is built from the plan, without a read.
        source = _source("f3_runtime/runtime.py")
        self.assertIn("def _native_operational_identity(plan", source)
        for gone in ("_provider_identity()", "provider_identity_reader",
                     "provider_lock_identity_changed"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, source)

    def test_backup_provider_does_not_use_the_release_catalog_gate(self):
        source = _source("providers/operational_backup.py")
        for name in ("validate_reviewed_release_catalog",
                     "admit_reviewed_catalog_for_dispatch",
                     "load_reviewed_upstream_release_registry",
                     "upstream_tool_policy"):
            with self.subTest(name=name):
                self.assertNotIn(name, source)


if __name__ == "__main__":
    unittest.main()
