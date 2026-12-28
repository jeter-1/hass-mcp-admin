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

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest



ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.signed_registry.journal import TRUST_ANCHOR_KEY_ID  # noqa: E402
from ha_mcp_engineering.providers.upstream_contracts import (  # noqa: E402
    CONTRACT_FAMILY,
    decide_admission,
    load_attestations,
)
from signed_registry_fixtures import RegistrySigner  # noqa: E402
from support import frozen_signed_reuse  # noqa: E402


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
