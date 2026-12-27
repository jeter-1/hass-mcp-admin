"""Signed future-release reuse continuity, formerly on ha-mcp 8.4.3 (HAMCP-437).

I2a-D removes the 8.4.3 row, so per ANSWER 20261122-0005-01 A3:

- signed future-release reuse, drift, expiry, the capability-scoped blueprint
  transition and the signed dashboard family run on the frozen 8.2.0 fixture
  (``support/frozen_signed_reuse``, the same fixture as Ruling 2), as the
  synthetic future release 8.2.1. 8.2.0 has no platform-read adapters, so the
  8.4.3 withholding of the three version-bound platform wrappers
  (``platform_read_binding_absent``) has no frozen equivalent and is not
  asserted here;
- the public health projection and the exact dashboard read authority guard
  shipped behaviour and run on the shipped 9.2.0 row;
- retired: the 8.4.3 exact authority and exact-count tests, and the four
  legacy signed-entry tests, whose ``_LEGACY_SIGNED_POLICY_BINDINGS`` table was
  removed;
- retired in 2.21 (HAMCP-652): every test that read through the ha-mcp read
  gateway or its signed readmission, which were deleted.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest



ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.clients.mcp import (  # noqa: E402
    McpDashboardHandshake,
    McpDashboardRead,
)
from ha_mcp_engineering.f3_dashboard.provider import (  # noqa: E402
    SETTER_PROFILE_ID,
    provider_contract_hash,
)
from ha_mcp_engineering.signed_registry.journal import TRUST_ANCHOR_KEY_ID  # noqa: E402
from ha_mcp_engineering.providers.upstream_contracts import (  # noqa: E402
    CONTRACT_FAMILY,
    decide_admission,
    load_attestations,
)
from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    UpstreamDashboardProvider,
)
from signed_registry_fixtures import RegistrySigner  # noqa: E402
from support import frozen_signed_reuse  # noqa: E402
from support.ha_mcp_captures import capture as shipped_capture  # noqa: E402
from test_ha_mcp_production_readmission import _settings  # noqa: E402


# The frozen 8.2.0 policy's read routes: the shipped 9.2.0 reads without the
# three platform reads 8.2.0 predates, plus the retired ha_get_hacs_info,
# which 8.2.0 still classifies as a read.
FROZEN_READS = frozenset(
    {
        "ha_config_get_automation",
        "ha_config_get_calendar_events",
        "ha_config_get_category",
        "ha_config_get_label",
        "ha_config_get_scene",
        "ha_config_get_script",
        "ha_config_list_dashboard_resources",
        "ha_config_list_groups",
        "ha_config_list_helpers",
        "ha_eval_template",
        "ha_get_automation_traces",
        "ha_get_blueprint",
        "ha_get_device",
        "ha_get_entity",
        "ha_get_entity_exposure",
        "ha_get_hacs_info",
        "ha_get_history",
        "ha_get_overview",
        "ha_get_skill_guide",
        "ha_get_state",
        "ha_get_todo",
        "ha_get_zone",
        "ha_list_floors_areas",
        "ha_list_services",
        "ha_search",
    }
)
# The synthetic future release that signed reuse admits on the frozen row.
FUTURE = "8.2.1"
SHIPPED = "9.2.0"


class _DashboardTransport:
    def __init__(self, tools: list[dict], *, version: str = SHIPPED) -> None:
        self.handshake = McpDashboardHandshake(
            protocol_version="2025-03-26",
            server_name="ha-mcp",
            server_version=version,
            tools=tuple(deepcopy(tools)),
            connection_latency_ms=1.0,
        )
        self.calls = 0

    async def execute_dashboard_read(self, arguments, capability_validator):
        capability_validator(self.handshake)
        self.calls += 1
        # One row: 9.2.0 reports a failed registry read as an empty list, so
        # an empty list is partial by design.
        row = {
            "id": "operations",
            "url_path": "operations",
            "mode": "storage",
            "title": "Operations",
            "require_admin": False,
            "show_in_sidebar": True,
        }
        return McpDashboardRead(
            handshake=self.handshake,
            call_result={
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "success": True,
                                "action": "list",
                                "dashboards": [row],
                                "count": 1,
                            }
                        ),
                    }
                ],
                "isError": False,
            },
            tool_call_latency_ms=1.0,
        )


class Beta58HaMcp843ContinuityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.compiled = frozen_signed_reuse.registry()
        self.release = self.compiled.by_version[frozen_signed_reuse.VERSION]
        self.capture = frozen_signed_reuse.capture(self.release)
        self.signer = RegistrySigner(key_id=TRUST_ANCHOR_KEY_ID)
        self.now = datetime(2026, 9, 4, 20, tzinfo=timezone.utc)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # Each initialized gateway publishes its catalog process-wide.

    def test_frozen_row_read_routes_are_pinned(self) -> None:
        reads = {e.exposed_name for e in self.release.policy.tools if e.is_read_route}
        self.assertEqual(reads, FROZEN_READS)
        self.assertEqual(
            self.release.policy.classification_counts["automatic_read"],
            len(FROZEN_READS),
        )

    async def test_ha_mcp_dashboard_read_carries_no_setter_authority(self) -> None:
        transport = _DashboardTransport(shipped_capture(SHIPPED)["tools"])
        provider = UpstreamDashboardProvider()
        provider.configure(
            _settings(self.signer.public_key_base64), transport=transport
        )
        result = await provider.list_dashboards(limit=5, response_limit=60_000)
        self.assertEqual(result.completeness, "complete")
        self.assertEqual(transport.calls, 1)
        # HAMCP-641: the ha-mcp getter read carries no setter authority.  The
        # setter is Core's own save, admitted by the compiled native profile
        # (ADR-025), so ha-mcp can no longer supply or imply write authority.
        self.assertIsNone(result.provider_authority)
        self.assertEqual(SETTER_PROFILE_ID, "core.dashboard_configuration_operation")
        self.assertRegex(provider_contract_hash(), r"^[0-9a-f]{64}$")

    def test_signed_dashboard_data_selects_only_one_compiled_family(self) -> None:
        current = next(
            item
            for item in load_attestations()
            if item.upstream_version == frozen_signed_reuse.VERSION
        )
        future = replace(
            current,
            entry_id=f"ha-mcp-v{FUTURE}-synthetic",
            upstream_version=FUTURE,
            source_tag=f"v{FUTURE}",
        )
        tool = next(
            item
            for item in self.capture["tools"]
            if item["name"] == "ha_config_get_dashboard"
        )
        decision = decide_admission(
            server_name="ha-mcp",
            server_version=FUTURE,
            protocol_version="2025-03-26",
            tool=tool,
            attestations=((future, "remote_fresh"),),
        )
        self.assertTrue(decision.accepted)
        self.assertNotEqual(current.contract_family, CONTRACT_FAMILY)
        conflict = replace(
            future,
            entry_id=f"ha-mcp-v{FUTURE}-conflict",
            contract_family=CONTRACT_FAMILY,
        )
        refused = decide_admission(
            server_name="ha-mcp",
            server_version=FUTURE,
            protocol_version="2025-03-26",
            tool=tool,
            attestations=(
                (future, "remote_fresh"),
                (conflict, "remote_fresh"),
            ),
        )
        self.assertFalse(refused.accepted)
        self.assertEqual(refused.failure_category, "conflicting_attestation_entry")


if __name__ == "__main__":
    unittest.main()
