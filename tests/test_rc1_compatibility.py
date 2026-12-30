import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_ROOT = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_ROOT))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    BETA_NATIVE_CAPABILITIES,
    CAPABILITIES,
    PLANNED_CAPABILITIES,
)
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import (  # noqa: E402
    ApprovalState,
    ChangeApproval,
    ChangeEvent,
    ChangeOperation,
    ChangePlan,
    ChangeRiskAssessment,
    ChangeRollback,
    ChangeSnapshot,
    ChangeTarget,
    PlanStatus,
    RiskLevel,
)
from ha_mcp_engineering.governance.normalize import (  # noqa: E402
    AUTOMATION_NORMALIZATION_VERSION,
    normalize_automation,
    stable_hash,
    state_fingerprint,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    APPROVAL_AUTHORITY_VERSION,
    APPROVAL_CHANNEL,
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    TERMINAL_STATUSES,
    ChangePlanRepository,
)
from ha_mcp_engineering.providers.routing import (  # noqa: E402
    DIRECT_HA_READ_POLICIES,
    DIRECT_HA_TOOL_EXCEPTIONS,
    TOOL_CAPABILITY_POLICY,
    routing_for_tool,
)
from ha_mcp_engineering.tools import get_registered_server, registered_tools  # noqa: E402
from ha_mcp_engineering.version import SCHEMA_VERSION  # noqa: E402


BETA26_BASELINE_SHA = "b64db57ddffc5108b9078717ce720440f5361412"
F2_EXISTING_TOOL_SCHEMA_SHA256 = "363476ec57de1d2adcd1a5dbcceae1ffdf674c728df4a7b926306feb74f5498e"
BETA26_SEARCH_ENTITIES_SCHEMA_SHA256 = "050632a52cb5baf438cfe71edfdb59ad2a715013d7684d2958cc40f4a2d00850"
BETA26_ENUM_SHA256 = "c415f5e344cc6cf4bdc4035c3a35dcbfa2870891ebf0508e897a916792ef9d91"
BETA26_CLASSIFICATION_SHA256 = "1a9dd62cd6a5c737b4cc65265b6f4f03e5532881f6d38b0e6f79994fa90a9684"
BETA26_ROUTING_SHA256 = "3fb2e0444b4d2af078499e4cdf2305067982438b3e68fdd9597edc0fcbad268e"
BETA26_DIRECT_POLICY_SHA256 = "f2719a8a6b78d9f5ec080cf79c1bf62498cdf95189daa0c50590b44978390850"
BETA26_TOOL_NAMES = (
    "apply_change_plan",
    "approve_change_plan",
    "automation_reliability_analysis",
    "call_service",
    "change_impact_analysis",
    "check_config",
    "configuration_integrity_analysis",
    "create_change_plan",
    "delete_automation",
    "entity_dependency_analysis",
    "get_audit_log",
    "get_automation_config",
    "get_automation_trace",
    "get_blueprint",
    "get_change_plan",
    "get_entity",
    "get_error_log",
    "get_history",
    "get_logbook",
    "get_server_health",
    "handoff_generation",
    "incident_correlation",
    "list_areas",
    "list_automation_traces",
    "list_automations",
    "list_blueprints",
    "list_capabilities",
    "list_change_plans",
    "list_devices",
    "list_entity_registry",
    "list_services",
    "reload_domain",
    "render_template",
    "rollback_change",
    "search_entities",
    "search_services",
    "server_info",
    "upsert_automation",
)
RC3A_ADDITIVE_TOOL_NAMES = (
    "get_dashboard_config",
    "list_dashboards",
)
DEV14_ADDITIVE_TOOL_NAMES = (
    "create_configuration_plan",
)
V2_1A_ADDITIVE_TOOL_NAMES = (
    "create_backup_plan",
)
V2_1A_BETA2_ADDITIVE_TOOL_NAMES = (
    "create_addon_restart_plan",
    "create_home_assistant_restart_plan",
    "create_reload_plan",
)
F1_ADDITIVE_TOOL_NAMES = (
    "cancel_execution_task",
    "get_execution_task",
    "list_execution_tasks",
)

NOW = datetime(2026, 7, 14, 12, 0, tzinfo=timezone.utc)
FUTURE = (NOW + timedelta(hours=4)).isoformat()
PAST = (NOW - timedelta(minutes=5)).isoformat()
CURRENT = {
    "alias": "RC1 persisted compatibility fixture",
    "description": "Before",
    "trigger": [{"platform": "event", "event_type": "rc1_fixture"}],
    "condition": [],
    "action": [{"service": "notify.fixture", "data": {"message": "Fixture"}}],
    "mode": "single",
}


def canonical_sha256(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def enum_rows(value, path=""):
    rows = []
    if isinstance(value, dict):
        if "enum" in value:
            rows.append([path, value["enum"]])
        for key, child in sorted(value.items()):
            rows.extend(enum_rows(child, f"{path}/{key}" if path else key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            rows.extend(enum_rows(child, f"{path}/{index}"))
    return rows


class RC1PublicContractTests(unittest.TestCase):
    def test_existing_tools_retain_the_exact_f2_compatible_contract(self):
        tools = registered_tools(get_registered_server()).values()
        names = tuple(sorted(tool.name for tool in tools))
        schemas = {tool.name: tool.parameters for tool in tools}
        from hamcp753_descriptor_changes import without_hamcp753_schema_changes  # + HAMCP-753
        schemas = without_hamcp753_schema_changes(self, schemas)
        from hamcp748_descriptor_changes import without_hamcp748_schema_changes  # + HAMCP-748
        schemas = without_hamcp748_schema_changes(self, schemas)
        from hamcp446_descriptor_changes import without_hamcp446_schema_changes  # + HAMCP-446
        schemas = without_hamcp446_schema_changes(self, schemas)
        from hamcp226_228_descriptor_changes import without_hamcp226_finding_type
        from hamcp473_descriptor_changes import without_hamcp473_inputs  # + HAMCP-473
        from hamcp579_descriptor_changes import without_hamcp579_finding_type  # + HAMCP-579
        schemas["configuration_integrity_analysis"] = without_hamcp226_finding_type(
            self, without_hamcp473_inputs(self, without_hamcp579_finding_type(
                self, schemas["configuration_integrity_analysis"])))
        from hamcp247_descriptor_changes import without_hamcp247_detail_section
        schemas["list_capabilities"] = without_hamcp247_detail_section(
            self, schemas["list_capabilities"])
        from hamcp294_descriptor_changes import without_hamcp294_inputs  # + HAMCP-294
        schemas["get_logbook"] = without_hamcp294_inputs(self, schemas["get_logbook"])
        from hamcp518_descriptor_changes import without_hamcp518_and_475_inputs  # + HAMCP-475, HAMCP-518
        schemas["get_audit_log"] = without_hamcp518_and_475_inputs(self, schemas["get_audit_log"])
        from hamcp686_descriptor_changes import without_hamcp686_schema_changes  # + HAMCP-686
        schemas = without_hamcp686_schema_changes(self, schemas)
        from hamcp673_descriptor_changes import without_hamcp673_schema_changes  # + HAMCP-673
        schemas = without_hamcp673_schema_changes(self, schemas)
        from hamcp582_descriptor_changes import without_hamcp582_schema_changes  # + HAMCP-582
        schemas = without_hamcp582_schema_changes(self, schemas)
        from hamcp710_descriptor_changes import without_hamcp710_schema_changes  # + HAMCP-710
        schemas = without_hamcp710_schema_changes(self, schemas)
        from hamcp592_descriptor_changes import without_hamcp592_schema_changes  # + HAMCP-592
        schemas = without_hamcp592_schema_changes(self, schemas)
        from hamcp425_descriptor_changes import without_hamcp425_schema_changes  # + HAMCP-425
        schemas = without_hamcp425_schema_changes(self, schemas)
        beta26_schemas = {
            name: schemas[name]
            for name in BETA26_TOOL_NAMES
        }
        enums = []
        for name, schema in sorted(beta26_schemas.items()):
            enums.extend(enum_rows(schema, name))
        self.assertEqual(
            names,
            tuple(
                sorted(
                    (
                        *BETA26_TOOL_NAMES,
                        "dashboard_integrity_analysis",
                        "get_integration_inspection",
                        "get_backup_inventory",
                        "get_recorder_settings",
                        "get_unregistered_entities",
                        "get_configuration_definitions",
                        "get_incident_logs",
                        "get_history_slices",
                        "capture_automation_baseline",
                        "get_core_log_history",
                        "reverify_configuration_task",
                        *RC3A_ADDITIVE_TOOL_NAMES,
                        *DEV14_ADDITIVE_TOOL_NAMES,
                        *V2_1A_ADDITIVE_TOOL_NAMES,
                        *V2_1A_BETA2_ADDITIVE_TOOL_NAMES,
                        *F1_ADDITIVE_TOOL_NAMES,
                        # HAMCP-644 D22: additive exact config-entry reload plan.
                        "create_config_entry_reload_plan",
                        "control_power",
                        "control_helper",
                        "control_device_configuration",  # + HAMCP-297
                        "control_fan",
                        "automation_reliability_batch_analysis",
                        "create_dashboard_update_plan",
                        "create_helper_state_plan",
                        "create_entity_metadata_plan",
                        "create_entity_availability_exposure_plan",
                        "create_label_plan",
                        "create_configuration_delete_plan",
                        "create_helper_options_plan",
                        "create_dashboard_metadata_plan",
                        "create_scene_configuration_plan",
                        "create_input_select_option_plan",
                        "list_script_traces",
                        "get_script_trace",
                        "capture_automation_trace",
                        "list_trace_snapshots",
                        "get_trace_snapshot",
                        "set_automation_trace_watch",
                        "compare_automation_baselines",
                        # HAMCP-253: read-only stuck-record inspection.
                        "inspect_governance_record",
                        # HAMCP-290: additive installed-only Marketplace read.
                        "get_marketplace_inventory",
                        # HAMCP-134: additive security posture metadata read.
                        "get_security_metadata",
                        # HAMCP-231: additive dormant Thread/Matter topology read.
                        "get_thread_matter_topology",
                        # HAMCP-476: additive automation run counts read.
                        "get_automation_run_counts",
                        # HAMCP-501 W6: additive native search (replaces the delegated read).
                        "ha_config_get_yaml",
                        "ha_get_skill_guide",  # + HAMCP-640 (D28): native skill library
                        "ha_get_app",  # + HAMCP-860: native, replaces the delegated read
                        "ha_search",
                        # HAMCP-519: additive storage helper settings read.
                        "get_helper_settings",
                        # HAMCP-547: additive recorder statistics read.
                        "get_statistics",
                        # HAMCP-547: additive state-run read.
                        "get_state_runs",
                        # HAMCP-445: additive scene list read.
                        "list_scenes",
                        # HAMCP-591: additive label, category and group list reads.
                        "list_labels",
                        "list_categories",
                        "list_groups",
                        # HAMCP-591: additive helper list read.
                        "list_helpers",
                        # HAMCP-591: additive dashboard resource list and assistant exposure reads.
                        "list_dashboard_resources",
                        "get_assistant_exposure",
                        # HAMCP-591: additive zone list and to-do list list reads.
                        "list_zones",
                        "list_todo_lists",
                        # HAMCP-591: additive system health read.
                        "get_system_health",
                        # HAMCP-591: additive overview read.
                        "get_overview",
                        # HAMCP-592 PR-5: additive script config read.
                        "get_script_config",
                        # HAMCP-600: additive assistant exposure list read.
                        "list_assistant_exposure",
                        # HAMCP-645: additive native reads.
                        "list_config_entries",
                        "list_repairs",
                        "list_dead_entities",
                        "list_config_flows",
                        "list_persons",
                        "list_themes",  # HAMCP-621
                        "get_todo_items",
                        "get_calendar_events",
                        "get_scene_config",
                    )
                )
            ),
        )
        self.assertEqual(
            canonical_sha256(beta26_schemas),
            F2_EXISTING_TOOL_SCHEMA_SHA256,
        )
        self.assertEqual(
            canonical_sha256(schemas["search_entities"]),
            BETA26_SEARCH_ENTITIES_SCHEMA_SHA256,
        )
        self.assertEqual(canonical_sha256(enums), BETA26_ENUM_SHA256)
        self.assertEqual(len(enums), 14)

    def test_rc2_routing_is_frozen_and_later_tools_are_additive(self):
        classifications = {
            item["tool"]: dict(item) for item in (*CAPABILITIES, *BETA_NATIVE_CAPABILITIES)
        }
        routing = {}
        for tool_name in sorted(TOOL_CAPABILITY_POLICY):
            decision = routing_for_tool(tool_name)
            routing[tool_name] = {
                "capability": TOOL_CAPABILITY_POLICY[tool_name].value,
                "route": decision.route.value,
                "preferred_provider": decision.preferred_provider,
                "fallback_providers": list(decision.fallback_providers),
                "explicit_direct_fallback_allowed": decision.explicit_direct_fallback_allowed,
            }
        self.assertEqual(
            classifications["search_entities"],
            {
                "tool": "search_entities",
                "category": "discovery",
                "status": "transitional",
                "routing": "transitional_direct",
                "provider": "direct_ha_api",
                "risk": "read",
            },
        )
        self.assertEqual(
            routing["search_entities"],
            {
                "capability": "broad_entity_search",
                "route": "transitional_direct",
                "preferred_provider": "direct_ha_api",
                "fallback_providers": [],
                "explicit_direct_fallback_allowed": False,
            },
        )
        self.assertIn("search_entities", DIRECT_HA_TOOL_EXCEPTIONS)
        self.assertEqual(
            DIRECT_HA_READ_POLICIES["search_entities"],
            {
                "policy_id": "bounded_entity_state_search",
                "capability": "broad_entity_search",
                "access": "read",
                "justification": "Bounded entity discovery reads one read-only Home Assistant state inventory; no reviewed delegated provider supplies this search.",
            },
        )
        self.assertEqual(
            classifications["list_dashboards"],
            {
                "tool": "list_dashboards",
                "category": "discovery",
                "status": "beta_native",
                "risk": "read",
                "additive": True,
                "operation_class": "read",
                "routing": "engineering_native",
                "provider": "engineering",
                "data_providers": ["direct_ha_api"],
                "policy": "dashboard_inventory_read",
                "fallback": "none",
                "direct_write_allowed": False,
                "trust_mode": "reviewed_native_read",
                "trust_profile": "dashboard-read-v1",
            },
        )
        self.assertEqual(
            classifications["get_dashboard_config"],
            {
                "tool": "get_dashboard_config",
                "category": "evidence",
                "status": "beta_native",
                "risk": "read",
                "additive": True,
                "operation_class": "read",
                "routing": "engineering_native",
                "provider": "engineering",
                "data_providers": ["direct_ha_api"],
                "policy": "exact_dashboard_configuration_read",
                "fallback": "none",
                "direct_write_allowed": False,
                "trust_mode": "reviewed_native_read",
                "trust_profile": "dashboard-read-v1",
            },
        )
        for tool_name, capability in (
            ("list_dashboards", "dashboard_inventory"),
            ("get_dashboard_config", "dashboard_configuration_evidence"),
        ):
            self.assertEqual(
                routing[tool_name],
                {
                    "capability": capability,
                    # HAMCP-640: Core is read natively; the route label is the
                    # unchanged dashboard capability route, the provider is direct.
                    "route": "upstream_dashboard",
                    "preferred_provider": "direct_ha_api",
                    "fallback_providers": [],
                    "explicit_direct_fallback_allowed": False,
                },
            )
        self.assertEqual(
            classifications["create_configuration_plan"],
            {
                "tool": "create_configuration_plan",
                "category": "governance",
                "status": "beta_native",
                "risk": "behavioral_write",
                "additive": True,
                "operation_class": "proposal",
                "routing": "engineering_native",
                "provider": "engineering",
                "policy": "bounded_ordered_configuration_plan_proposal",
                "fallback": "none",
                "supported_resources": [
                    "automation",
                    "script",
                    "input_boolean",
                    "input_number",
                    # HAMCP-346: dormant storage-helper settings updates.
                    "counter",
                    "input_button",
                    "input_datetime",
                    "input_select",
                    "input_text",
                    "timer",
                ],
                "direct_write_allowed": False,
                "storage_helper_settings_update": {
                    "resource_types": [
                        "counter",
                        "input_button",
                        "input_datetime",
                        "input_select",
                        "input_text",
                        "timer",
                    ],
                    "actions": ["update"],
                    "target": "one_exact_existing_storage_collection_helper_item",
                    "renamed_entity_id": "fails_closed_as_not_found",
                    "max_operations_per_plan": 1,
                    "keep_current_fields": ["input_text.initial"],
                    "core_capabilities": [
                        "core.storage_collection_helper_configuration_operation"
                    ],
                    "core_admission_requirement": "signed_core_registry_admission",
                    "core_admission": "not_evaluated",
                    "reload": "never",
                    "readback_required": True,
                    "rollback": "separately_approved_reverse_update",
                },
            },
        )
        self.assertEqual(
            routing["create_configuration_plan"],
            {
                "capability": "risk_assessment",
                "route": "engineering_native",
                "preferred_provider": "engineering",
                "fallback_providers": [],
                "explicit_direct_fallback_allowed": False,
            },
        )
        self.assertEqual(
            classifications["create_backup_plan"],
            {
                "tool": "create_backup_plan",
                "category": "operational_administration",
                "status": "beta_native",
                "risk": "infrastructure_write",
                "additive": True,
                "operation_class": "proposal",
                "routing": "engineering_native",
                "provider": "direct_home_assistant_operational",
                "policy": "governed_full_backup_create_proposal",
                "fallback": "none",
                "external_approval_required": True,
                "rollback_available": False,
                "direct_write_allowed": False,
            },
        )
        self.assertEqual(
            routing["create_backup_plan"],
            {
                "capability": "operational_administration",
                "route": "engineering_native",
                "preferred_provider": "engineering",
                "fallback_providers": [],
                "explicit_direct_fallback_allowed": False,
            },
        )

        baseline_classifications = {
            name: dict(classifications[name]) for name in BETA26_TOOL_NAMES
        }
        for item in baseline_classifications.values():
            item.pop("operation_class", None)
        baseline_classifications["search_entities"].pop("routing")
        baseline_classifications["search_entities"].pop("provider")
        # HAMCP-329/298: the created-object delete capabilities are additive
        # blocks on ``rollback_change``; every Beta 26 key is unchanged.
        for added in ("created_scene_delete", "created_helper_delete"):
            baseline_classifications["rollback_change"].pop(added)
        baseline_classifications.update(
            {
                "upsert_automation": {
                    "tool": "upsert_automation",
                    "category": "configuration",
                    "status": "transitional",
                    "risk": "behavioral_write",
                },
                "delete_automation": {
                    "tool": "delete_automation",
                    "category": "configuration",
                    "status": "deprecated",
                    "delegate": "ha-mcp",
                    "risk": "destructive",
                },
                "call_service": {
                    "tool": "call_service",
                    "category": "execution",
                    "status": "deprecated",
                    "delegate": "ha-mcp",
                    "risk": "physical_action",
                },
                "reload_domain": {
                    "tool": "reload_domain",
                    "category": "execution",
                    "status": "deprecated",
                    "delegate": "ha-mcp",
                    "risk": "infrastructure",
                },
            }
        )
        baseline_routing = {
            name: dict(routing[name]) for name in BETA26_TOOL_NAMES
        }
        baseline_routing["search_entities"].update(
            {
                "route": "standard_mcp_preferred",
                "preferred_provider": "standard_ha_mcp",
            }
        )
        for name in ("call_service", "reload_domain"):
            baseline_routing[name].update(
                {
                    "route": "standard_mcp_preferred",
                    "preferred_provider": "standard_ha_mcp",
                }
            )
        baseline_routing["upsert_automation"].update(
            {
                "route": "transitional_direct",
                "preferred_provider": "direct_ha_api",
            }
        )
        baseline_direct_policy = {
            "exceptions": sorted(
                (set(DIRECT_HA_TOOL_EXCEPTIONS) - {"search_entities"})
                | {"upsert_automation"}
            ),
            "policies": {
                name: dict(policy)
                for name, policy in DIRECT_HA_READ_POLICIES.items()
                if name != "search_entities"
            },
        }
        # HAMCP-541 Q19(a): the two justifications name the reads Josh admitted
        # (GET /config; the automation/config WebSocket read). Policy id,
        # capability and access are unchanged; the Beta 26 text is restored here.
        for name, beta26_text, admitted in (
            ("get_entity", "Exact state and attributes require entity-ID REST lookup.", "GET /config"),
            (
                "get_automation_config",
                "Exact automation configuration requires the read-only automation config endpoint.",
                "read-only automation/config WebSocket command",
            ),
            # HAMCP-592 A2: the statistics source, gated by get_statistics' policy.
            (
                "get_history",
                "Bounded exact entity history requires the Home Assistant history API.",
                "native get_statistics policy admits them",
            ),
            # HAMCP-674: the translation reads; the Beta 26 text is restored here.
            (
                "list_services",
                "Full service schemas require a bounded read of the service catalog.",
                "two read-only Core reads for translations",
            ),
            # HAMCP-673 (D32): the exact-lookup Matter opt-in's bounded read.
            (
                "list_devices",
                "Device relationships require bounded read-only device-registry enumeration.",
                "matter/node_diagnostics WebSocket read",
            ),
            # HAMCP-646: the render_template justification names the bounded listener read.
            (
                "render_template",
                "Template validation requires bounded server-side rendering without persisting configuration.",
                "bounded WebSocket listener read that is always unsubscribed",
            ),
        ):
            policy = baseline_direct_policy["policies"][name]
            self.assertTrue(policy["justification"].startswith(beta26_text[:-1]), name)
            self.assertIn(admitted, policy["justification"], name)
            self.assertEqual(policy["access"], "read", name)
            policy["justification"] = beta26_text
        self.assertEqual(
            canonical_sha256(baseline_classifications),
            BETA26_CLASSIFICATION_SHA256,
        )
        self.assertEqual(canonical_sha256(baseline_routing), BETA26_ROUTING_SHA256)
        self.assertEqual(
            canonical_sha256(baseline_direct_policy),
            BETA26_DIRECT_POLICY_SHA256,
        )
        self.assertEqual(len(CAPABILITIES), 25)
        self.assertEqual(len(classifications), 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library)
        self.assertEqual(PLANNED_CAPABILITIES, ())
        self.assertEqual(SCHEMA_VERSION, "1")


class FakeGateway:
    def __init__(self):
        self.reads = 0
        self.writes = 0

    async def get(self, automation_id):
        self.reads += 1
        return {**copy.deepcopy(CURRENT), "id": automation_id}

    async def write(self, automation_id, config):
        self.writes += 1
        return {"result": "ok"}

    async def validate(self):
        return {"result": "valid", "errors": None}


def persisted_plan(
    index,
    name,
    status,
    approval_state,
    *,
    authority_version=APPROVAL_AUTHORITY_VERSION,
    approval_kind="apply",
    expires_at=FUTURE,
):
    current = {**copy.deepcopy(CURRENT), "id": name}
    proposed = copy.deepcopy(CURRENT)
    proposed["description"] = f"After {name}"
    normalized_current = normalize_automation(current)
    normalized_proposed = normalize_automation(proposed)
    plan = ChangePlan(
        plan_id=f"{index:032x}",
        plan_version=1,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        expires_at=expires_at,
        status=status,
        title=f"Persisted {name}",
        description="Beta 26 persisted lifecycle fixture",
        requested_by="beta26-mcp-caller",
        target=ChangeTarget("automation", name),
        operation=ChangeOperation.UPDATE_AUTOMATION,
        proposed_config=proposed,
        current_config=current,
        normalized_proposed_config=normalized_proposed,
        normalized_current_config=normalized_current,
        current_state_fingerprint=state_fingerprint(current),
        proposed_config_hash=stable_hash(normalized_proposed),
        risk=ChangeRiskAssessment(level=RiskLevel.LOW, reasons=["description-only"]),
        normalization_version=AUTOMATION_NORMALIZATION_VERSION,
        validation_results={"valid": True, "errors": []},
        dry_run_results={
            "has_changes": True,
            "changed_fields": [
                {"field": "description", "before": "Before", "after": f"After {name}"}
            ],
        },
        approval=ChangeApproval(
            state=approval_state,
            authority_version=authority_version,
            channel=APPROVAL_CHANNEL if approval_state != ApprovalState.REQUIRED else None,
            approver_principal=(
                "home_assistant_admin_ingress:fixture"
                if approval_state in {ApprovalState.APPROVED, ApprovalState.CONSUMED}
                else None
            ),
            principal_separation_enforced=approval_state
            in {ApprovalState.APPROVED, ApprovalState.CONSUMED},
            approved_at=(NOW - timedelta(minutes=2)).isoformat()
            if approval_state in {ApprovalState.APPROVED, ApprovalState.CONSUMED}
            else None,
            approval_kind=approval_kind,
            approval_expires_at=FUTURE
            if approval_state in {ApprovalState.APPROVED, ApprovalState.CONSUMED}
            else None,
            consumed_at=(NOW - timedelta(minutes=1)).isoformat()
            if approval_state == ApprovalState.CONSUMED
            else None,
        ),
        rollback=ChangeRollback(available=False, status="not_yet_available"),
        events=[
            ChangeEvent(
                event=f"fixture_{name}",
                timestamp=NOW.isoformat(),
                request_id=f"beta26-{name}",
                caller_id="beta26-fixture",
                result_status="success",
            )
        ],
    )
    if status == PlanStatus.EXPIRED:
        plan.events.append(
            ChangeEvent(
                event="change_plan_expired",
                timestamp=NOW.isoformat(),
                request_id="beta26-expired",
                caller_id="system",
                result_status="rejected",
                error_code=ErrorCode.CHANGE_PLAN_EXPIRED.value,
            )
        )
    if approval_state == ApprovalState.EXPIRED:
        plan.events.append(
            ChangeEvent(
                event="external_approval_expired",
                timestamp=NOW.isoformat(),
                request_id="beta26-challenge-expired",
                caller_id="system",
                result_status="rejected",
                error_code=ErrorCode.EXTERNAL_APPROVAL_EXPIRED.value,
            )
        )
    if status in {PlanStatus.APPLIED, PlanStatus.ROLLED_BACK, PlanStatus.ROLLBACK_PENDING}:
        snapshot = copy.deepcopy(current)
        fingerprint = state_fingerprint(snapshot)
        plan.applied_at = (NOW - timedelta(minutes=3)).isoformat()
        plan.post_apply_fingerprint = fingerprint
        plan.snapshot = ChangeSnapshot(NOW.isoformat(), snapshot, fingerprint)
        plan.rollback = ChangeRollback(
            available=True,
            status=("awaiting_approval" if status == PlanStatus.ROLLBACK_PENDING else status.value),
            requested_at=NOW.isoformat() if status == PlanStatus.ROLLBACK_PENDING else None,
            expected_current_fingerprint=fingerprint,
            rolled_back_at=NOW.isoformat() if status == PlanStatus.ROLLED_BACK else None,
        )
    if approval_state == ApprovalState.EXTERNAL_PENDING:
        plan.approval.challenge_id = f"challenge-{name}"
        plan.approval.challenge_requested_at = NOW.isoformat()
        plan.approval.challenge_expires_at = FUTURE
        plan.approval.challenge_plan_version = plan.plan_version
        plan.approval.challenge_target_type = plan.target_type
        plan.approval.challenge_target_id = plan.target_id
        plan.approval.challenge_operation = plan.operation.value
        plan.approval.challenge_risk_level = plan.risk.level.value
    plan.approval.bound_plan_hash = ChangeGovernanceService.plan_hash(plan)
    return plan


def create_beta26_repository(root):
    repository = ChangePlanRepository(root)
    cases = (
        persisted_plan(1, "expired-plan", PlanStatus.EXPIRED, ApprovalState.INVALIDATED, expires_at=PAST),
        persisted_plan(2, "pending-challenge", PlanStatus.AWAITING_APPROVAL, ApprovalState.EXTERNAL_PENDING),
        persisted_plan(3, "expired-challenge", PlanStatus.AWAITING_APPROVAL, ApprovalState.EXPIRED),
        persisted_plan(4, "approved-plan", PlanStatus.APPROVED, ApprovalState.APPROVED),
        persisted_plan(5, "consumed-approval", PlanStatus.APPROVED, ApprovalState.CONSUMED),
        persisted_plan(6, "applied-plan", PlanStatus.APPLIED, ApprovalState.CONSUMED),
        persisted_plan(7, "rollback-pending", PlanStatus.ROLLBACK_PENDING, ApprovalState.EXTERNAL_PENDING, approval_kind="rollback"),
        persisted_plan(8, "rolled-back", PlanStatus.ROLLED_BACK, ApprovalState.CONSUMED, approval_kind="rollback"),
        persisted_plan(9, "rejected-plan", PlanStatus.REJECTED, ApprovalState.REJECTED),
        persisted_plan(10, "legacy-terminal", PlanStatus.APPLIED, ApprovalState.CONSUMED, authority_version=1),
        persisted_plan(11, "legacy-active", PlanStatus.APPROVED, ApprovalState.APPROVED, authority_version=1),
    )
    for plan in cases:
        repository.save(plan)
    return {plan.target_id: plan.plan_id for plan in cases}


def repository_snapshot(root):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(Path(root).glob("*.json"))
    }


class RC1InitializationTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_initialization_is_empty_healthy_and_write_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "plans"
            audit_path = Path(directory) / "audit.jsonl"
            repository = ChangePlanRepository(root)
            service = ChangeGovernanceService(
                repository,
                FakeGateway(),
                AuditLogger(str(audit_path), "rc1-clean-init-secret"),
                now=lambda: NOW,
            )
            self.assertEqual(repository.list(), [])
            self.assertEqual(service.pending_external_reviews(), [])
            health = service.health_summary()
            self.assertEqual(health["storage_status"], "healthy")
            self.assertEqual(health["total_plans"], 0)
            for field in (
                "pending_challenge_count",
                "granted_approval_count",
                "rejected_approval_count",
                "expired_challenge_count",
                "invalidated_challenge_count",
                "approval_consumption_count",
                "rejected_plans",
                "expired_plans",
                "active_apply_operations",
                "failed_apply_count",
                "rollback_pending_count",
            ):
                self.assertEqual(health[field], 0, field)
            self.assertFalse(audit_path.exists())
            self.assertEqual(list(root.glob("*.json")), [])

    async def test_beta26_upgrade_is_readable_idempotent_and_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "plans"
            ids = create_beta26_repository(root)
            before = repository_snapshot(root)
            raw_before = {
                name: json.loads((root / filename).read_text(encoding="utf-8"))
                for name, filename in (
                    (name, f"{plan_id}.json") for name, plan_id in ids.items()
                )
            }
            event_counts = {
                name: len(value["events"]) for name, value in raw_before.items()
            }
            hashes = {
                name: (
                    value["current_state_fingerprint"],
                    value["proposed_config_hash"],
                    value["approval"].get("bound_plan_hash"),
                    (value.get("snapshot") or {}).get("fingerprint"),
                )
                for name, value in raw_before.items()
            }
            gateway = FakeGateway()
            service = ChangeGovernanceService(
                ChangePlanRepository(root),
                gateway,
                AuditLogger(str(Path(directory) / "audit.jsonl"), "rc1-upgrade-secret"),
                now=lambda: NOW,
            )
            self.assertEqual(repository_snapshot(root), before)
            for _ in range(3):
                for plan_id in ids.values():
                    self.assertEqual(service.get_plan(plan_id)["plan_id"], plan_id)
                service.list_plans(limit=100)
                service.health_summary()
                service.pending_external_reviews()
            self.assertEqual(repository_snapshot(root), before)
            after = {
                name: service.repository.get(plan_id).to_dict()
                for name, plan_id in ids.items()
            }
            self.assertEqual(
                {name: len(value["events"]) for name, value in after.items()},
                event_counts,
            )
            self.assertEqual(
                {
                    name: (
                        value["current_state_fingerprint"],
                        value["proposed_config_hash"],
                        value["approval"].get("bound_plan_hash"),
                        (value.get("snapshot") or {}).get("fingerprint"),
                    )
                    for name, value in after.items()
                },
                hashes,
            )
            self.assertEqual(
                {name: value["status"] for name, value in after.items()},
                {name: value["status"] for name, value in raw_before.items()},
            )
            self.assertEqual(
                {name: value["approval"]["state"] for name, value in after.items()},
                {name: value["approval"]["state"] for name, value in raw_before.items()},
            )
            self.assertEqual(after["legacy-terminal"]["approval"]["authority_version"], 1)
            self.assertEqual(after["legacy-active"]["approval"]["authority_version"], 1)
            self.assertEqual(
                {item["plan_id"] for item in service.pending_external_reviews()},
                {ids["pending-challenge"], ids["rollback-pending"]},
            )
            self.assertFalse(
                service.get_plan(ids["approved-plan"])["apply_allowed"]
            )
            self.assertFalse(service.get_plan(ids["expired-challenge"])["apply_allowed"])
            self.assertEqual(gateway.reads, 0)
            self.assertEqual(gateway.writes, 0)
            for name in (
                "expired-plan",
                "applied-plan",
                "rolled-back",
                "rejected-plan",
                "legacy-terminal",
            ):
                self.assertIn(PlanStatus(after[name]["status"]), TERMINAL_STATUSES)

    async def test_executable_legacy_authority_fails_closed_without_provider_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "plans"
            ids = create_beta26_repository(root)
            gateway = FakeGateway()
            service = ChangeGovernanceService(
                ChangePlanRepository(root), gateway, now=lambda: NOW
            )
            plan = service.repository.get(ids["legacy-active"])
            with self.assertRaises(GovernanceError) as raised:
                await service.apply(plan.plan_id, service.plan_hash(plan))
            self.assertEqual(
                raised.exception.code,
                ErrorCode.POLICY_SNAPSHOT_REQUIRED,
            )
            self.assertEqual(gateway.reads, 0)
            self.assertEqual(gateway.writes, 0)
            rejected = service.repository.get(plan.plan_id)
            self.assertEqual(rejected.status, PlanStatus.APPROVED)
            self.assertEqual(rejected.approval.authority_version, 1)
            self.assertEqual(rejected.events[-1].event, "change_apply_rejected")


if __name__ == "__main__":
    unittest.main()
