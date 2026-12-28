import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering.capabilities import (  # noqa: E402
    CAPABILITY_PROVIDER_MATRIX,
    build_capability_catalog,
)
from ha_mcp_engineering.providers.upstream_contracts import (  # noqa: E402
    CONTRACT_FAMILY,
    ContractValidationError,
    ReleaseAttestation,
    decide_admission,
    load_attestations,
)

sys.path.insert(0, str(ROOT / "tests"))
from support.reviewed_ha_mcp_catalog import reviewed_tools  # noqa: E402


# HAMCP-437 I2c-2: the cases run on the exact 9.2.0 release, the only one 2.9.0
# admits. A synthetic unattested or signed 9.2.x release presents the 9.2.0 tool.
REVIEWED = "9.2.0"


def published_tool(version: str = REVIEWED) -> dict:
    return next(t for t in reviewed_tools(version) if t["name"] == "ha_config_get_dashboard")


def reviewed_entry() -> ReleaseAttestation:
    return next(
        item for item in load_attestations() if item.upstream_version == REVIEWED
    )


class RegistryAndDriftTests(unittest.IsolatedAsyncioTestCase):
    def test_pre_dev10_signed_entry_remains_readable(self):
        value = dict(reviewed_entry().__dict__)
        for key in (
            "raw_input_schema_fingerprint",
            "reviewed_security_descriptor_fingerprint",
            "fixture_runtime_descriptor_fingerprint",
            "published_runtime_descriptor_fingerprint",
        ):
            value.pop(key)
        restored = ReleaseAttestation.from_mapping(value)
        self.assertIsNone(restored.raw_input_schema_fingerprint)
        decision = decide_admission(
            server_name="ha-mcp",
            server_version=REVIEWED,
            protocol_version="2025-03-26",
            tool=published_tool(),
            attestations=((restored, "remote_cached"),),
        )
        self.assertTrue(decision.accepted)

    def test_informational_fingerprints_are_bounded_and_strict_when_present(self):
        value = dict(reviewed_entry().__dict__)
        value["raw_input_schema_fingerprint"] = "not-a-fingerprint"
        with self.assertRaises(ContractValidationError):
            ReleaseAttestation.from_mapping(value)


class CapabilityMetadataTests(unittest.TestCase):
    def test_active_catalog_and_provider_matrix_use_contract_family(self):
        catalog = build_capability_catalog()
        active = [
            item
            for item in catalog["beta_native"]
            if item["tool"] in {"list_dashboards", "get_dashboard_config"}
        ]
        self.assertEqual(len(active), 2)
        for item in active:
            # HAMCP-640: the dashboard reads are native Core reads; the compiled
            # ha-mcp contract family no longer describes them.
            self.assertEqual(item["trust_profile"], "dashboard-read-v1")
            self.assertEqual(item["fallback"], "none")
        for item in CAPABILITY_PROVIDER_MATRIX:
            if item["tool"] in {"list_dashboards", "get_dashboard_config"}:
                self.assertEqual(item["trust_profile"], "dashboard-read-v1")
                self.assertNotIn("version-pinned", item["security_justification"])
                self.assertIn("non-admin Core read", item["security_justification"])
                self.assertIn("upstream dispatch", item["security_justification"])
                self.assertNotIn(CONTRACT_FAMILY, item["security_justification"])
        serialized = json.dumps({"catalog": catalog, "matrix": CAPABILITY_PROVIDER_MATRIX})
        self.assertNotIn("ha_mcp_7_13_dashboard_read_v1", serialized)


if __name__ == "__main__":
    unittest.main()
