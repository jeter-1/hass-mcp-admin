"""HAMCP-129: the catalog rows and Core routes of the former platform reads.

The ha-mcp adapters for platform health, installed apps and config entries went
with HAMCP-652. What stays: the names are retired, the catalog names the native
reads, and the signed Core list covers the supported releases.
"""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.capabilities import build_capability_catalog  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    RETIRED_DELEGATED_READS,
    delegated_requirements,
)

HEALTH, APP, INTEGRATION = "ha_get_system_health", "ha_get_app", "ha_get_integration"


class CatalogMetadataTests(unittest.TestCase):
    def test_capability_rows_are_truthful_and_bound(self):
        rows = {row["tool"]: row for row in build_capability_catalog()["provider_matrix"]}
        # HAMCP-735 (R724-01): the retired ha_get_integration has no matrix row.
        self.assertNotIn(INTEGRATION, rows)
        # HAMCP-860: the ha_get_app row is the native read's.
        self.assertEqual(rows[APP]["selected_provider"], "engineering")
        self.assertEqual(rows[APP]["trust_mode"], "reviewed_native_read")
        # HAMCP-897: nor has the retired ha_get_system_health; get_system_health
        # is the native read. No row selects an ha-mcp platform read any more.
        self.assertNotIn(HEALTH, rows)
        self.assertEqual(rows["get_system_health"]["selected_provider"], "engineering")
        self.assertNotIn("upstream_platform_reads", {row["selected_provider"] for row in rows.values()})

    def test_core_routes_cover_every_new_read(self):
        # HAMCP-897: ha_get_system_health, the last one, is retired too.
        self.assertEqual(delegated_requirements(HEALTH), ())
        self.assertIn(HEALTH, RETIRED_DELEGATED_READS)
        # HAMCP-860: ha_get_app is retired in 2.21 and has no row; its former
        # row is a fixture on CoreRouteTests.
        self.assertEqual(delegated_requirements(APP), ())
        self.assertIn(APP, RETIRED_DELEGATED_READS)
        # HAMCP-730: ha_get_integration is retired in 2.17 and has no row; its
        # former row is a fixture on CoreRouteTests.
        self.assertEqual(delegated_requirements(INTEGRATION), ())
        self.assertIn(INTEGRATION, RETIRED_DELEGATED_READS)

    def test_signed_core_registry_is_read_only_and_covers_supported_cores(self):
        registry = json.loads((ROOT / "upstream-trust/ha-core-release-registry.json").read_text())
        tip = registry["envelopes"][-1]
        self.assertEqual(tip["sequence"], 20)
        entries = {entry["version"]: entry for entry in tip["entries"]}
        self.assertEqual(sorted(entries), ["2026.10.0", "2026.10.1", "2026.10.3", "2026.11.0", "2026.11.3"])
        for version in ("2026.10.0", "2026.10.1", "2026.10.3", "2026.11.0", "2026.11.3"):
            with self.subTest(version=version):
                capabilities = {item["capability_id"] for item in entries[version]["capabilities"]}
                self.assertTrue({"core.basic_websocket_read", "core.basic_rest_read"} <= capabilities)
        revoked = {item["version"] for item in tip["revocations"]}
        self.assertEqual(revoked, {"2026.9.2", "2026.9.3", "2026.9.4"})
        self.assertFalse(revoked & set(entries))


if __name__ == "__main__":
    unittest.main()
