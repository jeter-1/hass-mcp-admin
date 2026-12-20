"""HAMCP-242: public Core authority health itemizes every withheld capability.

``get_server_health.home_assistant_core_authority`` used to publish counts
only, so a client read ``unavailable_count`` 3 and ``withheld_count`` 3 as six
blocked capabilities.  The projection now lists each held, quarantined and
unavailable profile once, with its reason code and the Engineering static
tools that require it, and states the count semantics.  The counts are
unchanged and must agree with the list.

The live case replays the committed, owner-signed sequence-14 entry for Core
2026.10.3 (re-signed with an ephemeral test key; no release authority) through
the production runtime, health registry and response envelope.  Everything is
offline and synthetic.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from core_registry_fixtures import CoreSigner, NOW  # noqa: E402
from support.core_gate import reconcile_through_gate  # noqa: E402

from ha_mcp_engineering.health import HealthRegistry  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import coordinator as coordinator_module  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.coordinator import (  # noqa: E402
    COUNT_SEMANTICS,
    PROJECTION_INCONSISTENT,
    REFUSED_HEALTH_KEYS,
    WITHHELD_CAPABILITIES_LIMIT,
    CoreReadmissionCoordinator,
    withheld_capability_entries,
)
from ha_mcp_engineering.ha_core_readmission.models import (  # noqa: E402
    CORE_IDENTITY,
    MAX_CAPABILITIES,
    MAX_REPORT_BYTES,
    CoreAuthorityStatus,
    CoreDisposition,
    CoreReadmissionError,
)
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    CORE_CAPABILITY_PROFILES,
    CORE_NOVEMBER_BATCH_PROFILES,
    CORE_RUNTIME_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.registry import CoreReleaseRegistry  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    STATIC_TOOL_CORE_REQUIREMENTS,
    static_tools_requiring,
)
from ha_mcp_engineering.ha_core_readmission.runtime import CoreRuntime  # noqa: E402
from ha_mcp_engineering.tool_framework import run_structured  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_NAMES  # noqa: E402
from support.core_signed_reference_required import signed_reference_patch, signed_reference_required  # noqa: E402

from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence,
    _observation,
    _verified_authority,
)


LIVE_CORE = "2026.10.3"
INPUT_SELECT = "core.typed_input_select_option_operation"
SCRIPT_TRACE = "core.script_trace_read"
HELPER_OPTIONS = "core.config_entry_helper_options_operation"
DASHBOARD_METADATA = "core.dashboard_metadata_operation"  # HAMCP-106
DASHBOARD_CONFIGURATION = "core.dashboard_configuration_operation"  # HAMCP-641
TEMPLATE_CONDITION = "core.template_condition"  # HAMCP-710
CONFIG_ENTRY_READ = "core.config_entry_read"  # HAMCP-695
SCENE_CONFIGURATION = "core.scene_configuration_operation"  # HAMCP-071 seq 16
HELPER_VALUE = "core.typed_helper_value_operation"  # HAMCP-311 (signed-only)
MARKETPLACE = "core.marketplace_read"  # HAMCP-290 (dormant, no sequence names it)
SECURITY_METADATA = "core.security_metadata_read"  # HAMCP-134 (dormant, no sequence names it)
DEVICE_CONFIGURATION = "core.device_configuration_entity_operation"  # HAMCP-297 (dormant)
# HAMCP-329/298 (dormant until the combined seq-18 signing names them).
CREATED_HELPER_DELETE = "core.created_helper_delete_operation"
SCENE_CREATE_DELETE = "core.scene_create_delete_operation"
CREATED_OBJECT = (CREATED_HELPER_DELETE, SCENE_CREATE_DELETE)
TOPOLOGY = "core.thread_matter_topology_read"  # HAMCP-231 (dormant, no sequence names it)
# HAMCP-346 (dormant, no sequence names it)
STORAGE_HELPER = "core.storage_collection_helper_configuration_operation"
MISSING = "positive_authority_missing"

# The public block before HAMCP-242, in order; it must survive unchanged.
PRE_242_KEYS = (
    "model_version",
    "surface",
    "current_generation",
    "disposition",
    "compatible_count",
    "held_count",
    "quarantined_count",
    "unavailable_count",
    "withheld_count",
    "issued_lease_count",
    "active_commit_count",
    "retained_retirement_count",
    "capacity_exhaustion_count",
    "capacity_exhaustion_reason",
    "fallback_count",
    "configured",
    "initialized",
    "observed_core_version",
    "identity_agreement",
    "counters",
    "recovery",
    "release_registry",
    "recent_event_count",
)
NEW_KEYS = (
    "withheld_capabilities",
    "withheld_capabilities_truncated",
    "count_semantics",
)
# A refused block drops every value the decision partition feeds.
PARTITION_KEYS = (
    "disposition",
    "compatible_count",
    "held_count",
    "quarantined_count",
    "unavailable_count",
    "withheld_count",
) + NEW_KEYS
REFUSED_BLOCK_KEYS = (
    "model_version",
    "surface",
    "current_generation",
    "issued_lease_count",
    "active_commit_count",
    "retained_retirement_count",
    "capacity_exhaustion_count",
    "capacity_exhaustion_reason",
    "fallback_count",
    "projection_degraded",
    "projection_reason_code",
)
ENTRY_KEYS = ("capability_id", "disposition", "reason_code", "affected_tools")
IDENTIFIER = re.compile(r"^[a-z][a-z0-9_.]*$")

# The eight profiles the signed sequence-14 2026.10.3 entry does not name
# (three HAMCP-232/145, HAMCP-106 dashboard metadata, the HAMCP-071 seq 16
# scene configuration, the HAMCP-311 signed-only helper value profile, the
# HAMCP-290 dormant Marketplace read, the HAMCP-297 dormant device
# configuration profile and the HAMCP-231 dormant Thread/Matter topology
# read),
# with the tools routes.py maps to each (pinned by hand, not derived).
# control_helper is Core-independent in routes.py (it acquires its own
# signed exact-target authority), so the helper value profile maps no tool.
# control_device_configuration is Core-independent for the same reason
# (HAMCP-297), so the device configuration profile maps no tool either.
EXPECTED_LIVE_WITHHELD = [
    {
        "capability_id": HELPER_OPTIONS,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["create_helper_options_plan"],
    },
    # HAMCP-695: the config entry read, admitted on capability checks; this
    # signed-reference regime excludes it, so no sequence admits it here.
    {
        "capability_id": CONFIG_ENTRY_READ,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["create_config_entry_reload_plan"],
    },
    # HAMCP-329/298: dormant created-helper delete; no static tool maps it.
    {
        "capability_id": CREATED_HELPER_DELETE,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    # HAMCP-641: dormant native dashboard configuration save; no static tool maps it.
    {
        "capability_id": DASHBOARD_CONFIGURATION,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    {
        "capability_id": DASHBOARD_METADATA,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["create_dashboard_metadata_plan"],
    },
    # HAMCP-297: the dormant device configuration profile (projection order).
    {
        "capability_id": DEVICE_CONFIGURATION,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    # HAMCP-290: the dormant Marketplace read (projection order).
    {
        "capability_id": MARKETPLACE,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["get_marketplace_inventory"],
    },
    {
        "capability_id": SCENE_CONFIGURATION,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["create_scene_configuration_plan"],
    },
    # HAMCP-329/298: dormant scene create/delete; only the argument-
    # conditional create action requires it, so the static table maps none.
    {
        "capability_id": SCENE_CREATE_DELETE,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    {
        "capability_id": SCRIPT_TRACE,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["get_script_trace", "list_script_traces"],
    },
    # HAMCP-134: the dormant security metadata read (wired after #418).
    {
        "capability_id": SECURITY_METADATA,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["get_security_metadata"],
    },
    # HAMCP-346: the dormant storage-collection helper settings updates; only
    # the argument-conditional helper types require it, so the static table
    # maps none and create_configuration_plan stays listed for the others.
    {
        "capability_id": STORAGE_HELPER,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    # HAMCP-710: the template condition test; only render_template's
    # argument-conditional condition requires it, so the static table maps none.
    {
        "capability_id": TEMPLATE_CONDITION,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    # HAMCP-231: the dormant Thread/Matter topology read (projection order).
    {
        "capability_id": TOPOLOGY,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["get_thread_matter_topology"],
    },
    {
        "capability_id": HELPER_VALUE,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": [],
    },
    {
        "capability_id": INPUT_SELECT,
        "disposition": "unavailable",
        "reason_code": MISSING,
        "affected_tools": ["create_input_select_option_plan"],
    },
]

# Every runtime profile the static table maps, pinned by hand.  A profile
# absent here has no Engineering static tool (delegated reads only, or an
# F3/apply-time profile).
EXPECTED_AFFECTED_TOOLS = {
    "core.automation_baseline_metadata_read": ["capture_automation_baseline"],
    # HAMCP-501 W6 S1 b+: native ha_search reads no automation configuration.
    "core.automation_configuration_read": [
        "capture_automation_baseline",
        "get_automation_config",
        "list_automations",
    ],
    "core.automation_trace_read": [
        "automation_reliability_analysis",
        "automation_reliability_batch_analysis",
        "capture_automation_trace",
        "change_impact_analysis",
        "get_automation_trace",
        "list_automation_traces",
    ],
    "core.basic_rest_read": [
        "capture_automation_baseline",
        "create_home_assistant_restart_plan",
        "dashboard_integrity_analysis",
        "get_assistant_exposure",  # HAMCP-683
        "get_automation_run_counts",  # HAMCP-476
        "get_calendar_events",  # HAMCP-645
        "get_configuration_definitions",
        "get_entity",  # HAMCP-541 (Q26 a): GET /config for the time zone
        "get_history",
        "get_history_slices",
        "get_logbook",
        "get_overview",  # HAMCP-591
        "get_recorder_settings",
        "get_scene_config",  # HAMCP-645
        "get_script_config",  # HAMCP-592 PR-5
        "get_state_runs",  # HAMCP-547
        "get_unregistered_entities",
        "ha_search",  # HAMCP-501 W6
        "list_assistant_exposure",  # HAMCP-683
        "list_automations",  # HAMCP-692: GET /api/states
        "list_dead_entities",  # HAMCP-645
        "list_groups",  # HAMCP-591
        "list_scenes",  # HAMCP-445
        "list_todo_lists",  # HAMCP-591
        "list_zones",  # HAMCP-591
        "search_entities",  # HAMCP-691: GET /api/states
    ],
    "core.basic_websocket_read": [
        "capture_automation_baseline",
        # HAMCP-809 (A2 e7): create_addon_restart_plan plans through Supervisor only.
        "create_backup_plan",
        "get_assistant_exposure",  # HAMCP-591
        "get_backup_inventory",
        "get_configuration_definitions",
        "get_error_log",
        "get_helper_settings",  # HAMCP-519
        "get_integration_inspection",
        "get_overview",  # HAMCP-591
        "get_recorder_settings",
        "get_script_config",  # HAMCP-592 PR-5
        "get_state_runs",  # HAMCP-547
        "get_statistics",  # HAMCP-547
        "get_system_health",  # HAMCP-591
        "get_todo_items",  # HAMCP-645
        "get_unregistered_entities",
        "ha_search",  # HAMCP-501 W6
        "list_assistant_exposure",  # HAMCP-600
        "list_blueprints",
        "list_categories",  # HAMCP-591
        "list_config_entries",  # HAMCP-645
        "list_config_flows",  # HAMCP-645
        "list_dashboard_resources",  # HAMCP-591
        "list_helpers",  # HAMCP-591
        "list_persons",  # HAMCP-645
        "list_repairs",  # HAMCP-645
        "list_services",  # HAMCP-674
        "list_themes",  # HAMCP-621
        "list_todo_lists",  # HAMCP-591
    ],
    "core.config_entry_helper_options_operation": ["create_helper_options_plan"],
    "core.config_entry_read": ["create_config_entry_reload_plan"],  # HAMCP-695
    "core.configuration_delete_operation": ["create_configuration_delete_plan"],
    "core.configuration_validation": [
        "check_config",
        "create_config_entry_reload_plan",  # HAMCP-644 D22
        "create_home_assistant_restart_plan",
        "create_reload_plan",
    ],
    "core.dashboard_configuration_read": [
        "create_dashboard_metadata_plan",
        "create_dashboard_update_plan",
        "dashboard_integrity_analysis",
        "get_dashboard_config",
        "list_dashboards",
    ],
    "core.dashboard_metadata_operation": ["create_dashboard_metadata_plan"],
    "core.marketplace_read": ["get_marketplace_inventory"],  # HAMCP-290
    "core.thread_matter_topology_read": ["get_thread_matter_topology"],  # HAMCP-231
    "core.scene_configuration_operation": ["create_scene_configuration_plan"],
    "core.dependency_helper_planning": [
        "automation_reliability_analysis",
        "automation_reliability_batch_analysis",
        "change_impact_analysis",
        "configuration_integrity_analysis",
        "create_change_plan",
        "create_configuration_delete_plan",
        "create_configuration_plan",
        "create_entity_availability_exposure_plan",
        "create_entity_metadata_plan",
        "create_helper_options_plan",
        "create_helper_state_plan",
        "create_input_select_option_plan",
        "create_label_plan",
        "entity_dependency_analysis",
        "handoff_generation",
        "incident_correlation",
    ],
    "core.direct_device_registry_read": [
        "capture_automation_baseline",
        "get_assistant_exposure",  # HAMCP-683
        "get_overview",  # HAMCP-591
        "ha_search",  # HAMCP-501 W6
        "list_assistant_exposure",  # HAMCP-683
        "list_devices",
    ],
    "core.direct_entity_state_read": ["get_entity", "search_entities"],
    "core.entity_assistant_exposure_operation": [
        "create_entity_availability_exposure_plan",
    ],
    "core.entity_registry_availability_operation": [
        "create_entity_availability_exposure_plan",
    ],
    "core.entity_registry_metadata_operation": [
        "create_entity_metadata_plan",
        "create_label_plan",
    ],
    "core.integration_inspection_metadata_read": ["get_integration_inspection"],
    "core.label_registry_operation": ["create_label_plan"],
    "core.non_device_registry_read": [
        "capture_automation_baseline",
        "dashboard_integrity_analysis",
        "get_assistant_exposure",  # HAMCP-683
        "get_configuration_definitions",
        "get_helper_settings",  # HAMCP-519
        "get_overview",  # HAMCP-591
        "get_unregistered_entities",
        "ha_search",  # HAMCP-501 W6
        "list_areas",
        "list_assistant_exposure",  # HAMCP-600
        "list_dead_entities",  # HAMCP-645
        "list_entity_registry",
        "list_helpers",  # HAMCP-591
        "list_labels",  # HAMCP-591
        "list_scenes",  # HAMCP-445
        "list_zones",  # HAMCP-591
    ],
    "core.script_trace_read": ["get_script_trace", "list_script_traces"],
    "core.security_metadata_read": ["get_security_metadata"],  # HAMCP-134
    "core.state_service_discovery": [
        "create_config_entry_reload_plan",  # HAMCP-644 D22
        "create_reload_plan",
        "list_services",
        "search_services",
    ],
    "core.template_semantics": ["render_template"],
    "core.typed_input_select_option_operation": ["create_input_select_option_plan"],
}


def signed_sequence_14_entry(version: str = LIVE_CORE) -> dict:
    """The retained owner-signed sequence-14 entry for historical scenarios."""

    registry = json.loads(
        (ROOT / "upstream-trust/ha-core-release-registry.json").read_text()
    )
    (envelope,) = [item for item in registry["envelopes"] if item["sequence"] == 14]
    (entry,) = [item for item in envelope["entries"] if item["version"] == version]
    return deepcopy(entry)


def sequence_15_entry(sequence_16: bool = False) -> dict:
    """Sequence 14 plus the four dormant seq-15 November references (synthetic).

    HAMCP-071 seq 16: the scene configuration reference is signed by
    sequence 16, never by a sequence-15 lane; ``sequence_16`` adds it.
    """

    entry = signed_sequence_14_entry()
    named = {item["capability_id"] for item in entry["capabilities"]}
    entry["capabilities"] = sorted(
        entry["capabilities"]
        + [
            {
                key: profile.to_mapping()[key]
                for key in (
                    "capability_id",
                    "profile_id",
                    "profile_version",
                    "adapter_id",
                    "contract_fingerprint",
                )
            }
            for profile in CORE_NOVEMBER_BATCH_PROFILES
            if profile.capability_id not in named
            and (sequence_16 or profile.capability_id != SCENE_CONFIGURATION)
        ],
        key=lambda item: item["capability_id"],
    )
    return entry


def runtime_evidence() -> list[dict]:
    """Stable passing evidence for every runtime profile (synthetic)."""

    return [
        {
            "capability_id": profile.capability_id,
            "passed_checks": list(profile.required_checks),
            "semantic_fingerprint": (
                profile.contract_fingerprint
                if profile.capability_class.semantic
                else None
            ),
        }
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES
    ]


class _LiveSource:
    async def capture_core_snapshot(self) -> dict:
        return {
            "identity": CORE_IDENTITY,
            "connected": True,
            "authenticated": True,
            "session_id": "synthetic-hamcp242-core-session",
            "rest_config": {"version": LIVE_CORE},
            "websocket_auth_ok": {"type": "auth_ok", "ha_version": LIVE_CORE},
            "websocket_get_config": {"version": LIVE_CORE},
            "capability_evidence": runtime_evidence(),
        }


def assert_entries_are_identifiers(case: unittest.TestCase, entries: list[dict]) -> None:
    for entry in entries:
        case.assertEqual(tuple(entry), ENTRY_KEYS)
        for value in (entry["capability_id"], entry["reason_code"], *entry["affected_tools"]):
            case.assertRegex(value, IDENTIFIER)
        case.assertIn(entry["disposition"], {"held", "quarantined", "unavailable"})
        case.assertEqual(entry["affected_tools"], sorted(entry["affected_tools"]))
        case.assertTrue(set(entry["affected_tools"]) <= set(ENGINEERING_STATIC_TOOL_NAMES))


class _LiveCase(unittest.IsolatedAsyncioTestCase):
    """Core 2026.10.3 under the signed sequence-14 entry (beta.43 live)."""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.signer = CoreSigner()
        self.raw: bytes | None = None

        async def fetch(*_args):
            if self.raw is None:
                raise OSError("Synthetic authority unavailable")
            return self.raw

        self.registry = CoreReleaseRegistry(
            enabled=True,
            public_key=self.signer.public_key_base64,
            cache_path=Path(self.tmp.name) / "registry.json",
            fetcher=fetch,
            now=lambda: NOW,
        )
        self.core = CoreRuntime()
        self.core.configure(object(), source=_LiveSource(), release_registry=self.registry)

    async def admit(self, entry: dict) -> dict:
        self.raw = self.signer.journal_raw(entries=[entry], revocations=[], generated_at=NOW)
        self.assertTrue(await self.registry.refresh())
        await reconcile_through_gate(self.core, "startup")
        return self.core.health_projection()

    async def public_block(self) -> dict:
        """The block as a client reads it, through the final envelope."""

        registry = HealthRegistry(core_readmission=self.core)
        text = await run_structured(
            "get_server_health",
            "Returned safe beta operational health.",
            lambda: registry.snapshot({"checked": False, "status": "not_checked"}),
        )
        envelope = json.loads(text)
        self.assertTrue(envelope["success"])
        return envelope["data"]["home_assistant_core_authority"]


@signed_reference_required
class LiveCaseTests(_LiveCase):
    async def test_sequence_14_lists_exactly_the_three_pending_profiles(self):
        projection = await self.admit(signed_sequence_14_entry())
        self.assertEqual(projection["observed_core_version"], LIVE_CORE)
        # Counts byte-for-byte as beta.43 reports them.
        self.assertEqual(
            {key: projection[key] for key in (
                "compatible_count", "held_count", "quarantined_count",
                "unavailable_count", "withheld_count",
            )},
            {
                "compatible_count": 26,
                "held_count": 0,
                "quarantined_count": 0,
                # +1 HAMCP-106 dashboard metadata (dormant November batch),
                # +1 HAMCP-071 seq 16 scene configuration,
                # +1 HAMCP-311 signed-only helper value (no sequence names it)
                # +1 HAMCP-290 dormant Marketplace read (no sequence names it)
                # +1 HAMCP-134 dormant security metadata read (no sequence names it)
                # +1 HAMCP-297 dormant device configuration (no sequence names it)
                # +1 HAMCP-231 dormant Thread/Matter topology read (likewise)
                # +2 HAMCP-329/298 dormant created-object profiles
                # +1 HAMCP-346 dormant storage-collection helper settings updates
                # +1 HAMCP-641 native dashboard configuration save (no sequence names it)
                # +1 HAMCP-710 template condition test (likewise)
                # +1 HAMCP-695 config entry read (likewise)
                "unavailable_count": 16,
                "withheld_count": 16,
            },
        )
        self.assertEqual(projection["withheld_capabilities"], EXPECTED_LIVE_WITHHELD)
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        self.assertEqual(projection["count_semantics"], COUNT_SEMANTICS)
        self.assertEqual(
            projection["compatible_count"] + projection["withheld_count"],
            len(CORE_RUNTIME_CAPABILITY_PROFILES),
        )

        public = await self.public_block()
        self.assertEqual(public, json.loads(json.dumps(projection)))
        self.assertEqual(tuple(public), PRE_242_KEYS[:15] + NEW_KEYS + PRE_242_KEYS[15:])
        assert_entries_are_identifiers(self, public["withheld_capabilities"])
        # These eleven withheld profiles are still refused (HAMCP-290: + Marketplace;
        # HAMCP-297: + device configuration; HAMCP-231: + Thread/Matter topology).
        for capability in (
            INPUT_SELECT, SCRIPT_TRACE, HELPER_OPTIONS, DASHBOARD_METADATA, DASHBOARD_CONFIGURATION,
            SCENE_CONFIGURATION,
            HELPER_VALUE, MARKETPLACE, DEVICE_CONFIGURATION, *CREATED_OBJECT, TOPOLOGY,
            STORAGE_HELPER,  # HAMCP-346
            TEMPLATE_CONDITION,  # HAMCP-710
            CONFIG_ENTRY_READ,  # HAMCP-695
        ):
            self.assertIsNone(self.core.acquire((capability,)))

    async def test_after_sequence_15_the_list_is_empty_and_compatible_is_29(self):
        projection = await self.admit(sequence_15_entry())
        # The name predates HAMCP-106, which adds a 30th profile.  HAMCP-071
        # seq 16: sequence 15 does not name the scene configuration profile,
        # so it stays withheld until sequence 16.  HAMCP-311: no sequence
        # names the signed-only helper value profile, so it stays withheld too.
        # HAMCP-290: no sequence names the dormant Marketplace read either.
        # HAMCP-134: nor the dormant security metadata read.
        # HAMCP-297: nor the dormant device configuration profile.
        # HAMCP-231: nor the dormant Thread/Matter topology read.
        # HAMCP-641: the native dashboard configuration profile is admitted by
        # capability checks here, so it is the 31st compatible profile.
        # HAMCP-710: no sequence names the template condition test, so under
        # this signed-reference regime it stays withheld.
        self.assertEqual(projection["compatible_count"], 31)
        # HAMCP-329/298: + 2 dormant created-object profiles.
        # HAMCP-346: + the dormant storage-collection helper profile.
        # HAMCP-710: + the template condition test.  HAMCP-695: + the config
        # entry read.
        self.assertEqual(projection["withheld_count"], 11)  # HAMCP-231: + thread/matter topology
        self.assertEqual(projection["unavailable_count"], 11)  # HAMCP-231: + thread/matter topology
        self.assertEqual(
            projection["withheld_capabilities"],
            [item for item in EXPECTED_LIVE_WITHHELD
             if item["capability_id"] in (
                 SCENE_CONFIGURATION, HELPER_VALUE, MARKETPLACE, SECURITY_METADATA,
                 DEVICE_CONFIGURATION, *CREATED_OBJECT, TOPOLOGY, STORAGE_HELPER,
                 TEMPLATE_CONDITION, CONFIG_ENTRY_READ)],
        )
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        self.assertEqual(
            (await self.public_block())["withheld_capabilities"],
            projection["withheld_capabilities"],
        )
        self.assertIsNone(self.core.acquire((SCENE_CONFIGURATION,)))
        self.assertIsNone(self.core.acquire((HELPER_VALUE,)))
        self.assertIsNone(self.core.acquire((MARKETPLACE,)))  # HAMCP-290
        self.assertIsNone(self.core.acquire((SECURITY_METADATA,)))  # HAMCP-134
        self.assertIsNone(self.core.acquire((DEVICE_CONFIGURATION,)))  # HAMCP-297
        self.assertIsNone(self.core.acquire((TOPOLOGY,)))  # HAMCP-231
        self.assertIsNone(self.core.acquire((STORAGE_HELPER,)))  # HAMCP-346
        self.assertIsNone(self.core.acquire((TEMPLATE_CONDITION,)))  # HAMCP-710
        self.assertIsNone(self.core.acquire((CONFIG_ENTRY_READ,)))  # HAMCP-695

    async def test_after_sequence_16_the_list_is_empty_and_compatible_is_31(self):
        # HAMCP-071 seq 16: the synthetic sequence-16 entry names every
        # November profile.  The name predates HAMCP-311: no sequence names
        # the signed-only helper value profile, so it alone stays withheld
        # (31 of 32 runtime profiles compatible).
        projection = await self.admit(sequence_15_entry(sequence_16=True))
        # HAMCP-290: the dormant Marketplace read stays withheld as well.
        # HAMCP-134: and the dormant security metadata read.
        # HAMCP-297: and the dormant device configuration profile.
        # HAMCP-231: and the dormant Thread/Matter topology read.
        # HAMCP-641: + the native dashboard configuration profile (32nd).
        # HAMCP-710: the template condition test stays withheld (no sequence
        # names it).
        self.assertEqual(projection["compatible_count"], 32)
        # HAMCP-329/298: + 2 dormant created-object profiles.
        # HAMCP-346: + the dormant storage-collection helper profile.
        # HAMCP-710: + the template condition test.  HAMCP-695: + the config
        # entry read.
        self.assertEqual(projection["compatible_count"] + 10, len(CORE_RUNTIME_CAPABILITY_PROFILES))  # HAMCP-231: + thread/matter topology
        self.assertEqual(projection["withheld_count"], 10)  # HAMCP-231: + thread/matter topology
        self.assertEqual(projection["unavailable_count"], 10)  # HAMCP-231: + thread/matter topology
        expected = [item for item in EXPECTED_LIVE_WITHHELD
                    if item["capability_id"] in (HELPER_VALUE, MARKETPLACE, SECURITY_METADATA,
                                                 DEVICE_CONFIGURATION, *CREATED_OBJECT, TOPOLOGY,
                                                 STORAGE_HELPER, TEMPLATE_CONDITION,
                                                 CONFIG_ENTRY_READ)]
        self.assertEqual(projection["withheld_capabilities"], expected)
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        self.assertEqual((await self.public_block())["withheld_capabilities"], expected)
        self.assertIsNone(self.core.acquire((HELPER_VALUE,)))
        self.assertIsNone(self.core.acquire((MARKETPLACE,)))  # HAMCP-290
        self.assertIsNone(self.core.acquire((SECURITY_METADATA,)))  # HAMCP-134
        self.assertIsNone(self.core.acquire((DEVICE_CONFIGURATION,)))  # HAMCP-297
        self.assertIsNone(self.core.acquire((TOPOLOGY,)))  # HAMCP-231
        self.assertIsNone(self.core.acquire((STORAGE_HELPER,)))  # HAMCP-346
        self.assertIsNone(self.core.acquire((TEMPLATE_CONDITION,)))  # HAMCP-710
        self.assertIsNone(self.core.acquire((CONFIG_ENTRY_READ,)))  # HAMCP-695

    async def test_projection_adds_no_core_call_and_persists_nothing(self):
        await self.admit(signed_sequence_14_entry())
        before = sorted(path.name for path in Path(self.tmp.name).iterdir())
        source = self.core._source  # noqa: SLF001 - observation boundary
        calls = []
        original = source.capture_core_snapshot

        async def counted():
            calls.append(1)
            return await original()

        source.capture_core_snapshot = counted
        first = self.core.health_projection()
        second = await self.public_block()
        self.assertEqual(calls, [])
        self.assertEqual(first["withheld_capabilities"], second["withheld_capabilities"])
        self.assertEqual(sorted(path.name for path in Path(self.tmp.name).iterdir()), before)


class PublicEnvelopeRefusalTests(_LiveCase):
    """R1-H1: each consistency guard refuses only the Core-authority block.

    Faults are injected into the live-case runtime; the call goes through the
    public ``get_server_health`` tool with ``check_ha=False``.
    """

    async def asyncSetUp(self) -> None:
        # The admission below happens in setUp, so the patch is entered here.
        self.enterContext(signed_reference_patch())
        await super().asyncSetUp()
        await self.admit(signed_sequence_14_entry())
        patcher = patch.object(
            compatibility, "HEALTH", HealthRegistry(core_readmission=self.core)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.coordinator = self.core._coordinator  # noqa: SLF001 - fault boundary
        self.published = self.coordinator._published  # noqa: SLF001
        self.routes = self.route_table()
        self.nominal = await self.public_health()
        self.assertEqual(
            tuple(self.nominal["data"]["home_assistant_core_authority"]),
            PRE_242_KEYS[:15] + NEW_KEYS + PRE_242_KEYS[15:],
        )

    def route_table(self) -> dict:
        return {
            profile.capability_id: self.core.route_status((profile.capability_id,))
            for profile in CORE_RUNTIME_CAPABILITY_PROFILES
        }

    async def public_health(self) -> dict:
        envelope = json.loads(await compatibility.get_server_health(check_ha=False))
        self.assertIs(envelope["success"], True)
        return envelope

    def faulted_assessment(self, change) -> dict:
        assessment = self.coordinator.update_assessment()
        change(assessment)
        return assessment

    def partition_agrees(self, assessment: dict) -> bool:
        return (
            assessment["compatible_count"] + assessment["withheld_count"]
            == len(self.published.decisions)
        )

    async def assert_only_the_block_is_refused(self, envelope: dict) -> None:
        self.assertIs(envelope["success"], True)
        block = envelope["data"]["home_assistant_core_authority"]
        nominal = self.nominal["data"]["home_assistant_core_authority"]
        self.assertEqual(tuple(block), REFUSED_BLOCK_KEYS + PRE_242_KEYS[15:])
        self.assertIs(block["projection_degraded"], True)
        self.assertEqual(block["projection_reason_code"], PROJECTION_INCONSISTENT)
        for key in PARTITION_KEYS:
            self.assertNotIn(key, block)
        for key in REFUSED_HEALTH_KEYS + PRE_242_KEYS[15:]:
            self.assertEqual(block[key], nominal[key], key)
        # Every other section, and the envelope summary, is the nominal one.
        unrelated = ("home_assistant_core_authority", "uptime_seconds")
        self.assertEqual(
            {key: value for key, value in envelope["data"].items() if key not in unrelated},
            {key: value for key, value in self.nominal["data"].items() if key not in unrelated},
        )
        self.assertEqual(envelope["summary"], self.nominal["summary"])
        self.assertEqual(envelope["warnings"], self.nominal["warnings"])
        # Nothing persists: the next call returns the nominal block again.
        self.assertEqual(
            (await self.public_health())["data"]["home_assistant_core_authority"],
            nominal,
        )
        # Authority is untouched: same generation, same routes, same refusals.
        self.assertIs(self.coordinator._published, self.published)  # noqa: SLF001
        self.assertEqual(self.route_table(), self.routes)
        for capability in (INPUT_SELECT, SCRIPT_TRACE, HELPER_OPTIONS):
            self.assertIsNone(self.core.acquire((capability,)))

    async def assert_count_fault_refused(self, change) -> None:
        assessment = self.faulted_assessment(change)
        with patch.object(self.coordinator, "update_assessment", return_value=assessment):
            envelope = await self.public_health()
        await self.assert_only_the_block_is_refused(envelope)

    async def test_held_count_mismatch(self):
        def change(assessment):
            assessment["held_count"] += 1

        self.assertTrue(self.partition_agrees(self.faulted_assessment(change)))
        await self.assert_count_fault_refused(change)

    async def test_quarantined_count_mismatch(self):
        def change(assessment):
            assessment["quarantined_count"] += 1

        self.assertTrue(self.partition_agrees(self.faulted_assessment(change)))
        await self.assert_count_fault_refused(change)

    async def test_unavailable_count_mismatch(self):
        def change(assessment):
            assessment["unavailable_count"] -= 1

        self.assertTrue(self.partition_agrees(self.faulted_assessment(change)))
        await self.assert_count_fault_refused(change)

    async def test_withheld_total_mismatch(self):
        def change(assessment):
            assessment["withheld_count"] += 1
            assessment["compatible_count"] -= 1

        # Partition and per-class guards pass; only the total guard refuses.
        self.assertTrue(self.partition_agrees(self.faulted_assessment(change)))
        await self.assert_count_fault_refused(change)

    async def test_duplicate_capability_across_dispositions(self):
        def change(assessment):
            assessment["held_capabilities"] = [dict(assessment["unavailable_capabilities"][0])]
            assessment["held_count"] = 1
            assessment["withheld_count"] += 1
            assessment["compatible_count"] -= 1

        # Every count agrees; only the duplicate guard refuses.
        assessment = self.faulted_assessment(change)
        self.assertTrue(self.partition_agrees(assessment))
        self.assertEqual(
            assessment["withheld_count"],
            sum(
                len(assessment[key])
                for key in ("held_capabilities", "quarantined_capabilities", "unavailable_capabilities")
            ),
        )
        await self.assert_count_fault_refused(change)

    async def test_partition_count_mismatch(self):
        def change(assessment):
            assessment["compatible_count"] += 1

        self.assertFalse(self.partition_agrees(self.faulted_assessment(change)))
        await self.assert_count_fault_refused(change)

    async def test_unclassified_decision(self):
        first, *rest = self.published.decisions
        faulted = replace(
            self.published,
            decisions=(replace(first, disposition=CoreDisposition.VERIFYING), *rest),
        )
        with patch.object(self.coordinator, "_published", faulted):
            self.assertFalse(self.partition_agrees(self.coordinator.update_assessment()))
            envelope = await self.public_health()
        await self.assert_only_the_block_is_refused(envelope)


class DispositionTests(unittest.TestCase):
    """Each disposition class produces its own exact entry."""

    def project(self, *, evidence=None, authority=None) -> dict:
        coordinator = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES)
        observation = (
            _observation(evidence=evidence) if evidence is not None else _observation()
        )
        coordinator.reconcile(
            observation,
            authority if authority is not None else _verified_authority(),
        )
        return coordinator.health_projection()

    def authority_without(self, *capability_ids: str):
        return _verified_authority(
            capability_ids={
                profile.capability_id for profile in CORE_CAPABILITY_PROFILES
            } - set(capability_ids)
        )

    def assert_counts_agree(self, projection: dict) -> None:
        entries = projection["withheld_capabilities"]
        for disposition in ("held", "quarantined", "unavailable"):
            self.assertEqual(
                projection[f"{disposition}_count"],
                sum(item["disposition"] == disposition for item in entries),
            )
        self.assertEqual(projection["withheld_count"], len(entries))
        self.assertEqual(
            projection["withheld_count"],
            projection["held_count"]
            + projection["quarantined_count"]
            + projection["unavailable_count"],
        )
        self.assertEqual(
            projection["compatible_count"] + projection["withheld_count"],
            len(CORE_CAPABILITY_PROFILES),
        )
        assert_entries_are_identifiers(self, entries)

    def test_all_compatible_gives_an_empty_list(self):
        projection = self.project()
        self.assertEqual(projection["compatible_count"], len(CORE_CAPABILITY_PROFILES))
        self.assertEqual(projection["withheld_capabilities"], [])
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        self.assertEqual(projection["count_semantics"], COUNT_SEMANTICS)
        self.assert_counts_agree(projection)

    def test_held_entry(self):
        target = "core.state_service_discovery"
        authority = (
            *self.authority_without(target),
            *_verified_authority(
                capability_ids={target}, status=CoreAuthorityStatus.DENY_ONLY
            ),
        )
        projection = self.project(authority=authority)
        self.assertEqual(projection["held_count"], 1)
        self.assertEqual(
            projection["withheld_capabilities"],
            [{
                "capability_id": target,
                "disposition": "held",
                "reason_code": "verified_compatible_release",
                "affected_tools": [
                    "create_config_entry_reload_plan",
                    "create_reload_plan",
                    "list_services",
                    "search_services",
                ],
            }],
        )
        self.assert_counts_agree(projection)

    def test_quarantined_entry(self):
        target = "core.basic_rest_read"
        projection = self.project(evidence=_evidence(unstable={target}))
        self.assertEqual(projection["quarantined_count"], 1)
        self.assertEqual(
            projection["withheld_capabilities"],
            [{
                "capability_id": target,
                "disposition": "quarantined",
                # A missing required check is a contract change, not instability.
                "reason_code": "capability_contract_changed",
                "affected_tools": EXPECTED_AFFECTED_TOOLS[target],
            }],
        )
        self.assert_counts_agree(projection)

    def test_unavailable_entries(self):
        missing, absent = "core.template_semantics", "core.configuration_validation"
        projection = self.project(
            evidence=_evidence(omit={absent}),
            authority=self.authority_without(missing),
        )
        self.assertEqual(projection["unavailable_count"], 2)
        self.assertEqual(
            projection["withheld_capabilities"],
            [
                {
                    "capability_id": absent,
                    "disposition": "unavailable",
                    "reason_code": "capability_evidence_missing",
                    "affected_tools": EXPECTED_AFFECTED_TOOLS[absent],
                },
                {
                    "capability_id": missing,
                    "disposition": "unavailable",
                    "reason_code": MISSING,
                    "affected_tools": ["render_template"],
                },
            ],
        )
        self.assert_counts_agree(projection)

    def test_mixed_dispositions_are_one_sorted_list(self):
        held, quarantined, unavailable = (
            "core.state_service_discovery",
            "core.basic_rest_read",
            "core.automation_trace_read",
        )
        authority = (
            *self.authority_without(held, unavailable),
            *_verified_authority(
                capability_ids={held}, status=CoreAuthorityStatus.DENY_ONLY
            ),
        )
        projection = self.project(
            evidence=_evidence(unstable={quarantined}), authority=authority
        )
        self.assertEqual(
            [(item["capability_id"], item["disposition"]) for item in projection["withheld_capabilities"]],
            [
                (unavailable, "unavailable"),
                (quarantined, "quarantined"),
                (held, "held"),
            ],
        )
        self.assertEqual(
            (projection["held_count"], projection["quarantined_count"], projection["unavailable_count"]),
            (1, 1, 1),
        )
        self.assert_counts_agree(projection)

    def test_global_refusal_lists_every_profile_within_the_report_bound(self):
        coordinator = CoreReadmissionCoordinator(CORE_RUNTIME_CAPABILITY_PROFILES)
        coordinator.reconcile(
            _observation(LIVE_CORE, config_version="2026.10.2", evidence=runtime_evidence()),
            (),
        )
        projection = coordinator.health_projection()
        entries = projection["withheld_capabilities"]
        self.assertEqual(projection["compatible_count"], 0)
        self.assertEqual(len(entries), len(CORE_RUNTIME_CAPABILITY_PROFILES))
        self.assertEqual(
            [item["capability_id"] for item in entries],
            sorted(profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES),
        )
        self.assertEqual({item["reason_code"] for item in entries}, {"core_version_disagreement"})
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        encoded = json.dumps(projection, sort_keys=True).encode("utf-8")
        self.assertLessEqual(len(encoded), MAX_REPORT_BYTES)
        # The worst case stays a small share of the 60 000 character response.
        self.assertLess(len(encoded), 12_000)
        self.assert_counts_agree_runtime(projection)

    def assert_counts_agree_runtime(self, projection: dict) -> None:
        self.assertEqual(projection["withheld_count"], len(projection["withheld_capabilities"]))
        self.assertEqual(projection["unavailable_count"], len(CORE_RUNTIME_CAPABILITY_PROFILES))


def _assessment(held=(), quarantined=(), unavailable=()) -> dict:
    held, quarantined, unavailable = tuple(held), tuple(quarantined), tuple(unavailable)
    def items(values):
        return [{"capability_id": value, "reason_code": "synthetic_reason"} for value in values]

    return {
        "held_capabilities": items(held),
        "quarantined_capabilities": items(quarantined),
        "unavailable_capabilities": items(unavailable),
        "held_count": len(held),
        "quarantined_count": len(quarantined),
        "unavailable_count": len(unavailable),
        "withheld_count": len(held) + len(quarantined) + len(unavailable),
    }


class BoundAndConsistencyTests(unittest.TestCase):
    def test_limit_is_the_capability_bound(self):
        self.assertEqual(WITHHELD_CAPABILITIES_LIMIT, 64)
        self.assertEqual(WITHHELD_CAPABILITIES_LIMIT, MAX_CAPABILITIES)

    def test_sorted_by_capability_id_across_dispositions(self):
        entries, truncated = withheld_capability_entries(
            _assessment(held=("core.c",), quarantined=("core.a",), unavailable=("core.b",))
        )
        self.assertEqual(
            [(item["capability_id"], item["disposition"]) for item in entries],
            [("core.a", "quarantined"), ("core.b", "unavailable"), ("core.c", "held")],
        )
        self.assertIs(truncated, False)

    def test_exactly_64_is_not_truncated(self):
        names = [f"core.synthetic_{index:02d}" for index in range(64)]
        entries, truncated = withheld_capability_entries(_assessment(unavailable=reversed(names)))
        self.assertEqual([item["capability_id"] for item in entries], names)
        self.assertIs(truncated, False)

    def test_65_is_bounded_to_the_first_64_and_flagged(self):
        names = [f"core.synthetic_{index:02d}" for index in range(65)]
        split = (names[:20], names[20:40], names[40:])
        entries, truncated = withheld_capability_entries(
            _assessment(held=split[0][::-1], quarantined=split[1], unavailable=split[2][::-1])
        )
        self.assertEqual(len(entries), 64)
        self.assertEqual([item["capability_id"] for item in entries], names[:64])
        self.assertIs(truncated, True)

    def test_explicit_limit_flags_truncation(self):
        entries, truncated = withheld_capability_entries(
            _assessment(unavailable=("core.b", "core.a")), limit=1
        )
        self.assertEqual([item["capability_id"] for item in entries], ["core.a"])
        self.assertIs(truncated, True)

    def test_count_and_list_disagreement_refuses(self):
        for key in ("held_count", "quarantined_count", "unavailable_count", "withheld_count"):
            with self.subTest(key=key):
                assessment = _assessment(held=("core.a",), quarantined=("core.b",), unavailable=("core.c",))
                assessment[key] += 1
                with self.assertRaises(CoreReadmissionError) as raised:
                    withheld_capability_entries(assessment)
                self.assertEqual(raised.exception.code, "core_authority_projection_inconsistent")

    def test_duplicate_capability_across_dispositions_refuses(self):
        with self.assertRaises(CoreReadmissionError):
            withheld_capability_entries(_assessment(held=("core.a",), unavailable=("core.a",)))

    def test_unclassified_decision_refuses_only_the_health_block(self):
        coordinator = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES)
        coordinator.reconcile(_observation(), _verified_authority())
        generation = coordinator._published  # noqa: SLF001 - invariant probe
        first, *rest = generation.decisions
        coordinator._published = replace(  # noqa: SLF001
            generation,
            decisions=(replace(first, disposition=CoreDisposition.VERIFYING), *rest),
        )
        # The operator assessment keeps its pre-HAMCP-242 behaviour, so the
        # governance runtime snapshot that reads it is unaffected.
        assessment = coordinator.update_assessment()
        self.assertEqual(
            assessment["compatible_count"] + assessment["withheld_count"],
            len(CORE_CAPABILITY_PROFILES) - 1,
        )
        projection = coordinator.health_projection()
        self.assertEqual(tuple(projection), REFUSED_BLOCK_KEYS)
        self.assertEqual(projection["projection_reason_code"], PROJECTION_INCONSISTENT)

    def test_refused_block_keeps_only_partition_independent_fields(self):
        self.assertEqual(PROJECTION_INCONSISTENT, "core_authority_projection_inconsistent")
        self.assertFalse(set(REFUSED_HEALTH_KEYS) & set(PARTITION_KEYS))
        self.assertEqual(
            set(REFUSED_HEALTH_KEYS) | set(PARTITION_KEYS),
            set(PRE_242_KEYS[:15]) | set(NEW_KEYS),
        )

    def test_other_refusal_codes_are_not_contained(self):
        coordinator = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES)
        coordinator.reconcile(_observation(), _verified_authority())
        with patch.object(
            coordinator_module,
            "withheld_capability_entries",
            side_effect=CoreReadmissionError("profile_registry_invalid"),
        ):
            with self.assertRaises(CoreReadmissionError) as raised:
                coordinator.health_projection()
        self.assertEqual(raised.exception.code, "profile_registry_invalid")


class AffectedToolsTests(unittest.TestCase):
    def test_every_runtime_profile_maps_exactly(self):
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES:
            with self.subTest(capability=profile.capability_id):
                self.assertEqual(
                    list(static_tools_requiring(profile.capability_id)),
                    EXPECTED_AFFECTED_TOOLS.get(profile.capability_id, []),
                )

    def test_pinned_table_names_only_runtime_profiles(self):
        self.assertTrue(
            set(EXPECTED_AFFECTED_TOOLS)
            <= {profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES}
        )

    def test_mapping_agrees_with_the_requirement_table_both_ways(self):
        listed = {
            (tool, capability)
            for capability in {
                value for values in STATIC_TOOL_CORE_REQUIREMENTS.values() for value in values
            }
            for tool in static_tools_requiring(capability)
        }
        declared = {
            (tool, capability)
            for tool, values in STATIC_TOOL_CORE_REQUIREMENTS.items()
            for capability in values
        }
        self.assertEqual(listed, declared)

    def test_script_trace_pair_and_dormant_tools(self):
        self.assertEqual(static_tools_requiring(SCRIPT_TRACE), ("get_script_trace", "list_script_traces"))
        self.assertEqual(static_tools_requiring(INPUT_SELECT), ("create_input_select_option_plan",))
        self.assertEqual(static_tools_requiring(HELPER_OPTIONS), ("create_helper_options_plan",))
        self.assertEqual(
            static_tools_requiring(SCENE_CONFIGURATION), ("create_scene_configuration_plan",)
        )

    def test_delegated_and_unknown_names_are_not_listed(self):
        self.assertEqual(static_tools_requiring("core.unsupported_f3_operation"), ())
        self.assertEqual(static_tools_requiring("core.typed_fan_operation"), ())
        # HAMCP-501 W6: an internal-only delegated route shares its name with
        # the native tool that replaces it; every other delegated name stays out.
        delegated = set(DELEGATED_CORE_REQUIREMENTS) - routes.INTERNAL_ONLY_DELEGATED_READS
        self.assertTrue(routes.INTERNAL_ONLY_DELEGATED_READS <= set(DELEGATED_CORE_REQUIREMENTS))
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES:
            self.assertFalse(set(static_tools_requiring(profile.capability_id)) & delegated)

    def test_mapping_follows_the_requirement_table(self):
        original = dict(routes.STATIC_TOOL_CORE_REQUIREMENTS)
        self.addCleanup(lambda: (routes.STATIC_TOOL_CORE_REQUIREMENTS.clear(),
                                 routes.STATIC_TOOL_CORE_REQUIREMENTS.update(original)))
        routes.STATIC_TOOL_CORE_REQUIREMENTS.pop("get_script_trace")
        self.assertEqual(static_tools_requiring(SCRIPT_TRACE), ("list_script_traces",))

    def test_coordinator_uses_the_routes_mapping(self):
        self.assertIs(coordinator_module.static_tools_requiring, static_tools_requiring)


if __name__ == "__main__":
    unittest.main()
