"""Build and capability metadata for the HA MCP Engineering Server."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json

from .power.contracts import POWER_CONTRACTS, POWER_NATIVE_CONTRACT, POWER_SEMANTIC_CONTRACTS
from .helper_value.contracts import HELPER_CONTRACTS
from .device_configuration.contracts import PROVIDER as DEVICE_CONFIGURATION_PROVIDER
from .device_configuration.contracts import PROVIDER_CONTRACT as DEVICE_CONFIGURATION_PROVIDER_CONTRACT

from typing import Any

from .errors import InvalidRequestError
from .fan.contracts import CORE_VERSION, FAN_CONTRACTS, FAN_NATIVE_CONTRACT, FAN_SEMANTIC_CONTRACTS

from .version import (
    BUILD_DIRTY,
    BUILD_SHA,
    BUILD_TIME,
    SCHEMA_VERSION,
    SERVER_ID,
    SERVER_NAME,
    SERVER_VERSION,
)

# Public MCP capability catalog. Status values are intentionally stable so an
# MCP client can reason about the role of this server without scraping prose.
CAPABILITIES: tuple[dict[str, Any], ...] = (
    {"tool": "server_info", "category": "foundation", "status": "native", "risk": "read"},
    {"tool": "list_capabilities", "category": "foundation", "status": "native", "risk": "read"},
    {"tool": "render_template", "category": "evidence", "status": "native", "risk": "read"},
    {"tool": "list_automation_traces", "category": "evidence", "status": "native", "risk": "read"},
    {"tool": "get_automation_trace", "category": "evidence", "status": "native", "risk": "read"},
    {"tool": "get_blueprint", "category": "evidence", "status": "native", "risk": "read"},
    {"tool": "check_config", "category": "verification", "status": "native", "risk": "read"},
    {"tool": "get_audit_log", "category": "observability", "status": "native", "risk": "read"},
    {"tool": "get_history", "category": "evidence", "status": "transitional", "risk": "read"},
    {"tool": "get_logbook", "category": "evidence", "status": "transitional", "risk": "read"},
    {"tool": "get_error_log", "category": "evidence", "status": "transitional", "risk": "read"},
    {"tool": "list_automations", "category": "discovery", "status": "transitional", "risk": "read"},
    {"tool": "get_automation_config", "category": "discovery", "status": "transitional", "risk": "read"},
    {"tool": "list_devices", "category": "discovery", "status": "transitional", "risk": "read"},
    {"tool": "list_entity_registry", "category": "discovery", "status": "transitional", "risk": "read"},
    {"tool": "search_entities", "category": "discovery", "status": "transitional", "routing": "transitional_direct", "provider": "direct_ha_api", "risk": "read"},
    {
        "tool": "upsert_automation",
        "category": "configuration",
        "status": "transitional",
        "risk": "behavioral_write",
        "operation_class": "governed_redirect",
        "enforcement": "governed_redirect",
        "replacement": "create_change_plan",
        "routing": "prohibited",
        "provider": None,
        "fallback": "none",
        "direct_write_allowed": False,
    },
    {"tool": "get_entity", "category": "discovery", "status": "transitional", "routing": "transitional_direct", "provider": "direct_ha_api", "risk": "read"},
    {"tool": "search_services", "category": "discovery", "status": "transitional", "routing": "transitional_direct", "provider": "direct_ha_api", "risk": "read"},
    {"tool": "list_services", "category": "discovery", "status": "transitional", "routing": "transitional_direct", "provider": "direct_ha_api", "risk": "read"},
    {"tool": "list_areas", "category": "discovery", "status": "transitional", "routing": "transitional_direct", "provider": "direct_ha_api", "risk": "read"},
    {"tool": "list_blueprints", "category": "discovery", "status": "transitional", "risk": "read"},
    {
        "tool": "call_service", "category": "execution", "status": "deprecated",
        "risk": "physical_action", "operation_class": "provider_unavailable",
        "enforcement": "provider_unavailable", "routing": "standard_mcp_preferred",
        "provider": "standard_ha_mcp", "fallback": "none", "direct_write_allowed": False,
    },
    {
        "tool": "delete_automation", "category": "configuration", "status": "deprecated",
        "risk": "destructive", "operation_class": "prohibited", "enforcement": "prohibited",
        "routing": "prohibited", "provider": None, "fallback": "none", "direct_write_allowed": False,
    },
    {
        "tool": "reload_domain", "category": "execution", "status": "deprecated",
        "risk": "infrastructure", "operation_class": "provider_unavailable",
        "enforcement": "provider_unavailable", "routing": "standard_mcp_preferred",
        "provider": "standard_ha_mcp", "fallback": "none", "direct_write_allowed": False,
    },
)

PLANNED_CAPABILITIES: tuple[dict[str, str], ...] = ()

# HAMCP-181 PR2 review 1 (M2): a governed tool's static entry states only its
# policy requirement.  Its current admission comes from the governance
# service's admission snapshot (the one health projects); without one the
# catalog says it was not evaluated, never a static "pending" as current.
# The static entries spell the value as a literal: repository tooling reads
# this catalog with ``ast.literal_eval``.
CORE_ADMISSION_NOT_EVALUATED = "not_evaluated"

BETA_NATIVE_CAPABILITIES: tuple[dict[str, Any], ...] = (
    {
        "tool": "dashboard_integrity_analysis", "category": "analysis",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native", "provider": "engineering",
        "data_providers": ["direct_ha_api"], "fallback": "none",
        "policy": "dashboard-integrity-v1", "direct_write_allowed": False,
    },
    {
        "tool": "reverify_configuration_task", "category": "verification",
        "status": "beta_native", "risk": "engineering_evidence_write", "additive": True,
        "operation_class": "supplementary_configuration_verification",
        "routing": "engineering_native", "provider": "engineering", "fallback": "none",
        "home_assistant_provider": "direct_ha_api", "home_assistant_access": "read_and_validate",
        "policy": "exact_retained_configuration_readback_v1",
        "external_approval_required": False, "direct_write_allowed": False,
        "dispatch_allowed": False, "durable_evidence_write": True, "non_atomic": True,
    },
    {
        "tool": "capture_automation_baseline", "category": "evidence",
        "status": "beta_native", "risk": "engineering_evidence_write", "additive": True,
        "operation_class": "engineering_local_evidence_capture", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
        "home_assistant_provider": "direct_ha_api", "home_assistant_access": "read",
        "policy": "loaded_automation_entities-v1", "external_approval_required": False,
        "direct_write_allowed": False, "dispatch_allowed": False, "durable_evidence_write": True,
    },
    {
        "tool": "compare_automation_baselines", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": [], "fallback": "none",
        "policy": "automation-baseline-compare-v1", "direct_write_allowed": False,
    },
    {
        "tool": "capture_automation_trace", "category": "evidence",
        "status": "beta_native", "risk": "engineering_evidence_write", "additive": True,
        "operation_class": "engineering_local_evidence_capture", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
        "home_assistant_provider": "direct_ha_api", "home_assistant_access": "read",
        "policy": "automation-trace-snapshot-v1", "external_approval_required": False,
        "direct_write_allowed": False, "dispatch_allowed": False, "durable_evidence_write": True,
    },
    {
        "tool": "list_trace_snapshots", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": [], "fallback": "none",
        "policy": "automation-trace-snapshot-v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_trace_snapshot", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": [], "fallback": "none",
        "policy": "automation-trace-snapshot-v1", "direct_write_allowed": False,
    },
    {
        "tool": "set_automation_trace_watch", "category": "evidence",
        "status": "beta_native", "risk": "engineering_evidence_write", "additive": True,
        "operation_class": "engineering_local_watch_list", "routing": "engineering_native",
        "provider": "engineering", "data_providers": [], "fallback": "none",
        "policy": "automation-trace-watch-v1", "external_approval_required": False,
        "direct_write_allowed": False, "dispatch_allowed": False, "durable_evidence_write": True,
        "bounded_poller": {"max_watches": 20, "poll_seconds": 30, "max_hours": 2160,
                           "snapshot_quota": 20, "watch_snapshot_reservation": 400,
                           "priorities": ["high", "normal"], "lapsed_records": 20},
    },
    {
        "tool": "get_integration_inspection", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "alarmo_allowlist_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_backup_inventory", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "backup_inventory_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_recorder_settings", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api", "mounted_configuration"],
        "fallback": "none", "policy": "recorder_settings_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_unregistered_entities", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "unregistered_entities_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_configuration_definitions", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api", "mounted_configuration"],
        "fallback": "none", "policy": "configuration_definitions_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_helper_settings", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "helper_settings_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_scenes", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "scene_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_labels", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "label_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_categories", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "category_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_groups", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "group_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_helpers", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "helper_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_dashboard_resources", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "dashboard_resource_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_assistant_exposure", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "assistant_exposure_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_assistant_exposure", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "assistant_exposure_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_zones", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "zone_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_config_entries", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "config_entry_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_repairs", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "repair_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_dead_entities", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "dead_entity_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_config_flows", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "config_flow_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_persons", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "person_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_themes", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "theme_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_todo_items", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "todo_item_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_calendar_events", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "calendar_event_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_scene_config", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "scene_config_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "list_todo_lists", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "todo_list_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_system_health", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "system_health_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_overview", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "overview_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_script_config", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "script_config_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "ha_config_get_yaml", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["mounted_configuration"],
        "fallback": "none", "policy": "yaml_config_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "ha_get_skill_guide", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["shipped_skill_library"],
        "fallback": "none", "policy": "skill_guide_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_core_log_history", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "supervisor_core_logs", "fallback": "none",
        "policy": "bounded_core_journal_read_v1", "direct_write_allowed": False,
        "source": "core_journal", "transport": "supervisor_api",
        "retention_coverage": "unknown",
    },
    {
        "tool": "get_incident_logs", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "supervisor_incident_logs", "fallback": "none",
        "policy": "incident_window_journal_read_v1", "direct_write_allowed": False,
        "source": "supervisor_journal", "transport": "supervisor_api",
        "retention_coverage": "reported_per_source",
    },
    {
        "tool": "get_history_slices", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "history_slices_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_statistics", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "statistics_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_state_runs", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "state_runs_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "get_automation_run_counts", "category": "evidence",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering", "data_providers": ["direct_ha_api"],
        "fallback": "none", "policy": "automation_run_counts_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "ha_search", "category": "discovery",
        "status": "beta_native", "risk": "read", "additive": True,
        "operation_class": "read", "routing": "engineering_native",
        "provider": "engineering",
        "data_providers": ["direct_ha_api", "upstream_read_gateway", "mounted_configuration"],
        "fallback": "none", "policy": "native_search_read_v1", "direct_write_allowed": False,
    },
    {
        "tool": "control_power", "category": "ordinary_runtime_action",
        "status": "beta_native", "risk": "physical_action", "additive": True,
        "operation_class": "typed_power", "routing": "engineering_native",
        "provider": "upstream_typed_power", "fallback": "none",
        "policy": "authenticated_exact_light_switch_operation",
        "external_approval_required": False, "direct_write_allowed": False,
        "verification": "exact_ha_on_off_state",
    },
    {
        "tool": "control_helper", "category": "ordinary_runtime_action",
        "status": "beta_native", "risk": "physical_action", "additive": True,
        "operation_class": "typed_helper_value", "routing": "engineering_native",
        "provider": "upstream_typed_helper_value", "fallback": "none",
        "policy": "authenticated_exact_helper_value_operation",
        "external_approval_required": False, "direct_write_allowed": False,
        "verification": "exact_helper_value_or_documented_transition",
    },
    {
        "tool": "control_device_configuration", "category": "ordinary_runtime_action",
        "status": "beta_native", "risk": "physical_action", "additive": True,
        "operation_class": "typed_device_configuration", "routing": "engineering_native",
        "provider": "direct_home_assistant_device_configuration",
        "provider_contract": "direct-ha-exact-device-configuration-v1", "fallback": "none",
        "policy": "authenticated_exact_device_configuration_operation",
        "core_capabilities": ["core.device_configuration_entity_operation"],
        "external_approval_required": False, "direct_write_allowed": False,
        "verification": "exact_ha_state_readback_with_composite_fingerprint",
    },
    {
        "tool": "control_fan", "category": "ordinary_runtime_action",
        "status": "beta_native", "risk": "physical_action", "additive": True,
        "operation_class": "typed_fan", "routing": "engineering_native",
        "provider": "upstream_typed_fan", "fallback": "none",
        "policy": "authenticated_exact_fan_operation",
        "external_approval_required": False, "direct_write_allowed": False,
        "verification": "exact_ha_state_and_percentage",
    },
    {
        "tool": "run_held_read_canary",
        "category": "verification",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "operation_class": "held_read_canary",
        "routing": "engineering_native",
        "provider": "upstream_read_gateway",
        "policy": "exact_reviewed_held_read_evidence_only",
        "fallback": "none",
        "promotion_performed": False,
        "direct_write_allowed": False,
    },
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
    {
        "tool": "create_reload_plan",
        "category": "operational_administration",
        "status": "beta_native",
        "risk": "infrastructure_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_operational",
        "policy": "governed_controlled_reload_proposal",
        "fallback": "none",
        "external_approval_required": True,
        "rollback_available": False,
        "direct_write_allowed": False,
        "target_allowlist": [
            "automation",
            "script",
            "input_boolean",
            "input_number",
        ],
    },
    {
        "tool": "create_config_entry_reload_plan",
        "category": "operational_administration",
        "status": "beta_native",
        "risk": "infrastructure_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_operational",
        "policy": "governed_controlled_reload_proposal",
        "fallback": "none",
        "external_approval_required": True,
        "rollback_available": False,
        "direct_write_allowed": False,
        "target_allowlist": ["exact_config_entry_id"],
    },
    {
        "tool": "create_addon_restart_plan",
        "category": "operational_administration",
        "status": "beta_native",
        "risk": "high_risk_infrastructure_action",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "upstream_operational_lifecycle",
        "policy": "governed_exact_addon_restart_proposal",
        "fallback": "none",
        "external_approval_required": True,
        "rollback_available": False,
        "direct_write_allowed": False,
    },
    {
        "tool": "create_helper_state_plan",
        "category": "governed_runtime_action",
        "status": "beta_native",
        "risk": "low_risk_virtual_state_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_state",
        "provider_contract": "direct-ha-exact-input-boolean-v1",
        "policy": "governed_exact_input_boolean_state_proposal",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": False,
        "reverse_plan_available": True,
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "target_domain": "input_boolean",
        "desired_states": ["off", "on"],
    },
    {
        "tool": "create_entity_metadata_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "entity_registry_metadata_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_entity_registry",
        "policy": "governed_entity_registry_metadata_proposal",
        "core_capability": "core.entity_registry_metadata_operation",
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "fields": [
            "add_labels", "aliases", "area_id", "categories", "hidden",
            "icon", "name", "remove_labels",
        ],
        "label_creation": False,
    },
    {
        "tool": "create_entity_availability_exposure_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "entity_registry_availability_and_assistant_exposure_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_entity_registry",
        "policy": "governed_entity_availability_exposure_proposal",
        "resource_types": [
            "entity_registry_availability", "entity_assistant_exposure",
        ],
        "core_capabilities": [
            "core.entity_registry_availability_operation",
            "core.entity_assistant_exposure_operation",
        ],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "operations": ["disable", "enable", "expose", "unexpose"],
        "writable_assistants": ["cloud.google_assistant", "conversation"],
        "max_entities_per_plan": 8,
        "execution": "ordered_non_atomic_stop_on_first_failure",
    },
    {
        "tool": "create_label_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "label_registry_metadata_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_label_registry",
        "policy": "governed_label_registry_proposal",
        "resource_types": ["label_registry_entry", "entity_registry_metadata"],
        "core_capabilities": [
            "core.label_registry_operation",
            "core.entity_registry_metadata_operation",
        ],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": False,
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "operations": ["create", "update"],
        "fields": ["color", "description", "icon", "name"],
        "assignment": "entity_registry_metadata_add_labels",
        "label_deletion": False,
        "max_children_per_plan": 8,
        "execution": "ordered_non_atomic_stop_on_first_failure",
    },
    {
        "tool": "create_configuration_delete_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "automation_and_script_configuration_delete",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_configuration",
        "policy": "governed_configuration_delete_proposal",
        "resource_types": ["automation", "script"],
        "core_capabilities": ["core.configuration_delete_operation"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "dependency_evidence_disclosed": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "rollback": "recreate_exact_pre_image",
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "max_deletions_per_plan": 8,
        "execution": "ordered_non_atomic_stop_on_first_failure",
    },
    {
        "tool": "create_helper_options_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "config_entry_helper_options_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "home_assistant_config_entry_helper_options",
        "provider_contract": "compiled-core-config-entry-helper-options-operation-v1",
        "policy": "governed_config_entry_helper_options_proposal",
        "resource_types": ["config_entry_helper_options"],
        "core_capabilities": ["core.config_entry_helper_options_operation"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "dependency_evidence_disclosed": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "rollback": "separately_approved_restore_of_captured_visible_options",
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "helper_domains": ["filter", "statistics", "template"],
        "template_types": ["binary_sensor", "sensor"],
        "one_helper_domain_per_plan": True,
        "max_entries_per_plan": 8,
        "residual_concurrency_window_disclosed": True,
        "execution": "ordered_non_atomic_stop_on_first_failure",
    },
    {
        "tool": "create_dashboard_metadata_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "dashboard_metadata_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_dashboard_metadata",
        "provider_contract": "direct-ha-exact-dashboard-metadata-v1",
        "policy": "governed_dashboard_metadata_proposal",
        "resource_types": ["dashboard_metadata"],
        "core_capabilities": [
            "core.dashboard_configuration_read",
            "core.dashboard_metadata_operation",
        ],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "approval_policy": "standard_admin",
        "visibility_consequence_disclosed": True,
        "readback_required": True,
        "content_fingerprint_bound": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "rollback": "separately_approved_restore_of_captured_changed_fields",
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "fields": ["title", "icon", "show_in_sidebar", "require_admin"],
        "storage_mode_only": True,
        "default_dashboard_refused": True,
        "max_dashboards_per_plan": 1,
        "execution": "single_operation",
    },
    {
        "tool": "create_scene_configuration_plan",
        "category": "governed_configuration",
        "status": "beta_native",
        "risk": "scene_configuration_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_scene_configuration",
        "provider_contract": "direct-ha-exact-scene-configuration-v1",
        "policy": "governed_scene_configuration_proposal",
        "resource_types": ["scene_configuration"],
        "core_capabilities": ["core.scene_configuration_operation"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "approval_policy": "standard_admin_or_elevated_for_protected_members",
        "physical_consequence_classified": True,
        "activating_consumers_disclosed": True,
        "scene_activation": "never",
        "readback_required": True,
        "verification_scope": "stored_configuration_and_registry_identity",
        "loaded_state": "not_verified",
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "rollback": "separately_approved_restore_of_exact_prior_configuration",
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "fields": ["name", "icon", "entities"],
        "ui_managed_only": True,
        # HAMCP-329: creation is the optional ``action: create``, admitted by
        # its own Core profile; the tool never deletes a scene.
        "create_supported": True,
        "create": {
            "action": "create",
            "target": "one_absent_ui_scene_config_id",
            "required_fields": ["name", "entities"],
            "refused_fields": ["entity_id"],
            "entity_id": "assigned_by_home_assistant",
            "core_capabilities": ["core.scene_create_delete_operation"],
            "core_admission_requirement": "signed_core_registry_admission",
            "core_admission_provider": "scene_create_delete_provider",
            "core_admission": "not_evaluated",
            "loaded_state": "not_verified",
            "rollback": "separately_approved_delete_of_the_created_scene",
        },
        "delete_supported": False,
        "max_scenes_per_plan": 1,
        "execution": "single_operation",
    },
    {
        "tool": "create_input_select_option_plan",
        "category": "governed_runtime_action",
        "status": "beta_native",
        "risk": "low_risk_virtual_state_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_state",
        "provider_contract": "direct-ha-exact-input-select-option-v1",
        "policy": "governed_exact_input_select_option_proposal",
        "core_capabilities": ["core.typed_input_select_option_operation"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "fallback_occurred": False,
        "external_approval_required": True,
        "elevated_acknowledgement_when_classified": True,
        "dependency_evidence_disclosed": True,
        "readback_required": True,
        "recovery": "exact_readback_only_no_redispatch",
        "rollback_available": True,
        "rollback": "separately_approved_select_of_captured_prior_option",
        "direct_write_allowed": False,
        "apply_tool": "apply_change_plan",
        "target_domain": "input_select",
        "service": "input_select.select_option",
    },
    {
        "tool": "list_script_traces",
        "category": "evidence",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "direct_home_assistant_trace",
        "policy": "bounded_script_trace_list_read",
        "core_capabilities": ["core.script_trace_read"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "sanitized": "shared_untrusted_data_sanitizer",
    },
    {
        "tool": "get_script_trace",
        "category": "evidence",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "direct_home_assistant_trace",
        "policy": "bounded_script_trace_read",
        "core_capabilities": ["core.script_trace_read"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "sanitized": "shared_untrusted_data_sanitizer",
    },
    {
        # HAMCP-290: installed-only Marketplace inventory; owner-signed registry
        # sequence 18 signs core.marketplace_read for Core 2026.11.0 only.
        "tool": "get_marketplace_inventory",
        "category": "evidence",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "direct_home_assistant_marketplace",
        "policy": "bounded_marketplace_inventory_read",
        "core_capabilities": ["core.marketplace_read"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "hacs_repositories_list_on_exact_unknown_command",
        "sanitized": "shared_untrusted_data_sanitizer",
    },
    {
        # HAMCP-134: security posture metadata; dormant until the owner-signed
        # registry admits core.security_metadata_read.
        "tool": "get_security_metadata",
        "category": "evidence",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "direct_home_assistant_security_metadata",
        "policy": "bounded_security_metadata_read",
        "core_capabilities": ["core.security_metadata_read"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "sanitized": "shared_untrusted_data_sanitizer",
    },
    {
        # HAMCP-231: Thread datasets and the cached Matter topology
        # (refresh=false); dormant until the owner-signed registry admits
        # core.thread_matter_topology_read.
        "tool": "get_thread_matter_topology",
        "category": "evidence",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "direct_home_assistant_thread_matter",
        "policy": "bounded_thread_matter_topology_read",
        "core_capabilities": ["core.thread_matter_topology_read"],
        "core_admission_requirement": "signed_core_registry_admission",
        "core_admission": "not_evaluated",
        "fallback": "none",
        "sanitized": "shared_untrusted_data_sanitizer",
    },
    {
        "tool": "create_home_assistant_restart_plan",
        "category": "operational_administration",
        "status": "beta_native",
        "risk": "high_risk_infrastructure_action",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "direct_home_assistant_operational",
        "policy": "governed_home_assistant_restart_proposal",
        "fallback": "none",
        "external_approval_required": True,
        "rollback_available": False,
        "direct_write_allowed": False,
    },
    {
        "tool": "get_server_health",
        "category": "observability",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
    },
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
    {"tool": "create_change_plan", "category": "governance", "status": "beta_native", "risk": "behavioral_write", "additive": True, "operation_class": "proposal"},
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
            # HAMCP-346: settings updates of six storage-collection helpers.
            "counter",
            "input_button",
            "input_datetime",
            "input_select",
            "input_text",
            "timer",
        ],
        "direct_write_allowed": False,
        # HAMCP-346: update-only, one exact existing storage item per plan,
        # admitted only by its own dormant Core profile.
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
    {
        "tool": "create_dashboard_update_plan",
        "category": "governance",
        "status": "beta_native",
        "risk": "persistent_configuration_write",
        "additive": True,
        "operation_class": "proposal",
        "routing": "engineering_native",
        "provider": "upstream_dashboard",
        "policy": "bounded_existing_dashboard_update_non_atomic_v1",
        "fallback": "none",
        "external_approval_required": True,
        "direct_write_allowed": False,
        "non_atomic": True,
    },
    {"tool": "get_change_plan", "category": "governance", "status": "beta_native", "risk": "read", "additive": True},
    {"tool": "list_change_plans", "category": "governance", "status": "beta_native", "risk": "read", "additive": True},
    {
        "tool": "get_execution_task",
        "category": "execution_task",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "operation_class": "durable_task_read",
        "routing": "engineering_native",
        "provider": "engineering",
        "fallback": "none",
    },
    {
        "tool": "inspect_governance_record",
        "category": "governance",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "operation_class": "governance_record_inspection",
        "routing": "engineering_native",
        "provider": "engineering",
        "fallback": "none",
    },
    {
        "tool": "list_execution_tasks",
        "category": "execution_task",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "operation_class": "durable_task_list",
        "routing": "engineering_native",
        "provider": "engineering",
        "fallback": "none",
    },
    {
        "tool": "cancel_execution_task",
        "category": "execution_task",
        "status": "beta_native",
        "risk": "governance_write",
        "additive": True,
        "operation_class": "pre_dispatch_cancellation",
        "routing": "engineering_native",
        "provider": "engineering",
        "fallback": "none",
        "dispatch_allowed": False,
        "compensation_allowed": False,
    },
    {"tool": "approve_change_plan", "category": "governance", "status": "beta_native", "risk": "behavioral_write", "additive": True, "operation_class": "external_approval_request"},
    {"tool": "apply_change_plan", "category": "governance", "status": "beta_native", "risk": "behavioral_write", "additive": True, "operation_class": "governed_apply"},
    {
        "tool": "rollback_change",
        "category": "governance",
        "status": "beta_native",
        "risk": "behavioral_write",
        "additive": True,
        "operation_class": "governed_rollback",
        # HAMCP-298/329: a verified governed create rolls back as a separately
        # approved delete of the created object.  Automation and script
        # deletes use the configuration delete capability; these two do not.
        "created_scene_delete": {
            "resource_types": ["scene_configuration"],
            "reachability": "created_object_rollback_only",
            "core_capabilities": ["core.scene_create_delete_operation"],
            "core_admission_requirement": "signed_core_registry_admission",
            "core_admission_provider": "scene_create_delete_provider",
            "core_admission": "not_evaluated",
        },
        "created_helper_delete": {
            "resource_types": ["input_boolean", "input_number"],
            "reachability": "created_object_rollback_only",
            "core_capabilities": ["core.created_helper_delete_operation"],
            "core_admission_requirement": "signed_core_registry_admission",
            "core_admission_provider": "created_helper_delete_provider",
            "core_admission": "not_evaluated",
        },
    },
    {"tool": "entity_dependency_analysis", "category": "analysis", "status": "beta_native", "risk": "read", "additive": True},
    {
        "tool": "automation_reliability_analysis",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
    },
    {
        "tool": "automation_reliability_batch_analysis",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
        "policy": "bounded_automation_set_reliability_read",
        "fallback": "none",
    },
    {
        "tool": "change_impact_analysis",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
        "policy": "single_entity_change_impact_read",
    },
    {
        "tool": "configuration_integrity_analysis",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
        "policy": "global_configuration_integrity_read",
    },
    {
        "tool": "incident_correlation",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
        "policy": "bounded_incident_correlation_read",
        "fallback": "none",
    },
    {
        "tool": "handoff_generation",
        "category": "analysis",
        "status": "beta_native",
        "risk": "read",
        "additive": True,
        "routing": "engineering_native",
        "provider": "engineering",
        "policy": "bounded_handoff_generation_read",
        "fallback": "none",
    },
)


def _platform_read_profile(kind: str) -> str:
    # Mirrors providers.upstream_platform_reads.ADAPTER_BINDINGS (test-bound);
    # importing it here would be circular through providers/__init__.
    return ", ".join(f"ha-mcp-{v}-platform-{kind}-v1" for v in ("8.4.3", "8.5.0", "8.6.0", "9.1.0", "9.1.2", "9.2.0"))


CAPABILITY_PROVIDER_MATRIX: tuple[dict[str, Any], ...] = (
    {
        "tool": "dashboard_integrity_analysis", "capability": "dashboard_integrity_analysis",
        "required_semantics": "One exact dashboard, bounded literal references, potential configured controls and frozen sanitized pages.",
        "standard_ha_mcp_coverage": "exact_dashboard_read_only", "direct_ha_coverage": "states_and_entity_registry_only",
        "selected_provider": "engineering", "fallback_policy": "none", "completeness": "explicit_per_dimension_gaps",
        "security_justification": "Three existing Core profiles plus admitted upstream identity; no refresh, retry, writes or dashboard fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "dashboard-integrity-v1",
    },
    {
        "tool": "reverify_configuration_task", "capability": "configuration_reverification",
        "required_semantics": "Exact retained task/plan binding and supplementary dated verification receipts without redispatch.",
        "standard_ha_mcp_coverage": "unavailable", "direct_ha_coverage": "fixed_configuration_reads_and_validation",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "all_approved_objects_or_explicit_unresolved_result",
        "security_justification": "No caller configuration or provider; original execution stays immutable; current signed Core read authority and exact locks required.",
        "trust_mode": "reviewed_native_verification", "trust_profile": "exact_retained_configuration_readback_v1",
    },
    {
        "tool": "capture_automation_baseline", "capability": "automation_baseline_capture",
        "required_semantics": "Full returned configuration hashes with canonical IDs and non-atomic loaded-scope coverage.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "loaded_scope_only_with_explicit_omissions",
        "security_justification": "Administrator visibility, verified registry-lineage identity, fixed reads and frozen sanitized exports.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-baseline-read-v1",
    },
    {
        "tool": "compare_automation_baselines", "capability": "automation_baseline_compare",
        "required_semantics": "Stored-capture or recorded-fingerprint comparison; full-digest UNCHANGED, separate PREFIX_MATCH, one-side recorded ids UNKNOWN.",
        "standard_ha_mcp_coverage": "unavailable", "direct_ha_coverage": "not_used",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "bounded_details_with_omitted_count_and_screened_withheld_count",
        "security_justification": "Caller-bound digest-verified local baselines only; credential-screened output; no Home Assistant call.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-baseline-compare-v1",
    },
    {
        "tool": "capture_automation_trace", "capability": "trace_snapshots",
        "required_semantics": "Sanitized durable copies of retained automation traces before Core rotates them, with a per-run outcome and partial truth.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "per_run_outcomes_with_partial_when_redacted_omitted_or_refused",
        "security_justification": "Fixed trace/list and trace/get with domain automation under signed core.automation_trace_read; sanitized before an Engineering-local bounded store; no Home Assistant write or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-trace-snapshot-v1",
    },
    {
        "tool": "list_trace_snapshots", "capability": "trace_snapshots",
        "required_semantics": "Newest-first listing of stored snapshots with origin, completeness, expiry and store usage.",
        "standard_ha_mcp_coverage": "unavailable", "direct_ha_coverage": "not_used",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "bounded_page_with_caller_bound_cursor",
        "security_justification": "Local store only; strict re-sanitized exit; no Home Assistant call.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-trace-snapshot-v1",
    },
    {
        "tool": "get_trace_snapshot", "capability": "trace_snapshots",
        "required_semantics": "One stored snapshot in bounded pages with Core's step order and capture sanitization evidence.",
        "standard_ha_mcp_coverage": "unavailable", "direct_ha_coverage": "not_used",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_when_redacted_withheld_or_unit_omitted",
        "security_justification": "Digest-checked local record; strict re-sanitized exit (withheld strings stay withheld); no Home Assistant call.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-trace-snapshot-v1",
    },
    {
        "tool": "set_automation_trace_watch", "capability": "trace_snapshots",
        "required_semantics": "An owner-visible, audited, bounded watch list whose new runs are captured by a read-only poller.",
        "standard_ha_mcp_coverage": "unavailable", "direct_ha_coverage": "not_used",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "current_watch_list_in_every_response",
        "security_justification": "Local watch list only; at most 20 watches and 2,160 hours; renew and lapsed records are local; the poller holds its own signed Core read authority and pauses when unavailable; no Home Assistant write.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-trace-watch-v1",
    },
    {
        "tool": "get_integration_inspection", "capability": "integration_inspection",
        "required_semantics": "Configured Alarmo membership and modes; allowlisted non-atomic evidence, no observed protection claim.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "bounded_allowlisted_configuration_only",
        "security_justification": "Fixed native commands; separate Core applicability and Alarmo profile; no flows, writes or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "alarmo-configuration-read-v1",
    },
    {
        "tool": "get_backup_inventory", "capability": "backup_inventory",
        "required_semantics": "Backups across every Core backup agent, automatic-backup status and stated-threshold health facts; partial when any source, location or field is unreadable.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_location_or_field_unreadable",
        "security_justification": "Two fixed admin Core WebSocket reads; allowlist projection; encryption key reduced to a flag; no create, restore, delete, download, settings or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "backup-inventory-read-v1",
    },
    {
        "tool": "get_recorder_settings", "capability": "recorder_settings",
        "required_semantics": "Each recorder setting as configured, Core default or unknown with a reason; the filter and its Core case; runtime status; Core's per-entity recording answer beside the computed filter with drift flagged; partial when any source is unreadable.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_source_unreadable_or_default_unprovable",
        "security_justification": "Fixed reads: the admitted YAML reader at recorder and homeassistant paths, recorder/info and batched admin recorder/entity_options/get; allowlist projection; db_url and credentials never returned; no settings, purge or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "recorder-settings-read-v1",
    },
    {
        "tool": "get_unregistered_entities", "capability": "unregistered_entities",
        "required_semantics": "Entities with a state and no registry entry, the creating platform or a directly written state, and the config entry when exactly one resolves; definition location never asserted; partial when any source is unreadable.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_source_unreadable_or_limit_reached",
        "security_justification": "Fixed non-admin reads: GET /api/states, config/entity_registry/list, entity/source and batched search/related; no registry change or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "unregistered-entities-read-v1",
    },
    {
        "tool": "get_configuration_definitions", "capability": "configuration_definitions",
        "required_semantics": "Allowlisted YAML definitions of template, SQL and helper entities with the match method and confidence; UI entries reported as not readable without a flow; per-entity unavailability diagnosis; partial when any source is unreadable.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_source_unreadable_or_definition_unaddressable",
        "security_justification": "Fixed reads: the admitted YAML reader at fixed definition paths, GET /api/states (availability only), GET /api/config (components), config/entity_registry/list, entity/source, config_entries/get for a closed domain set and manifest/get ha_mcp_tools; allowlist projection; db_url, credentials and secret references never returned; no component command, flow, reload or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "configuration-definitions-read-v1",
    },
    {
        "tool": "get_helper_settings", "capability": "configuration_definitions",
        "required_semantics": "Each storage (UI) input, timer and counter helper's entity id, name, icon, initial value and allowlisted settings; input_text initial as presence and length only; YAML helpers not listed; PC-1 cursor pages; partial when any source is unreadable or a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_source_unreadable_or_field_drifts",
        "security_justification": "Fixed non-admin reads from search.core_contracts.READS: the selected input_*/list, timer/list and counter/list collections and config/entity_registry/list; allowlist projection; input_text initial text never returned; shared sanitizer; no create, update, delete, reload, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "helper-settings-read-v1",
    },
    {
        "tool": "list_scenes", "capability": "configuration_definitions",
        "required_semantics": "Each scene's entity id, name, icon, stored scene id, platform and bounded member entity ids; no scene body, state or context; PC-1 cursor pages; partial when the entity registry is unreadable or a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_registry_unreadable_or_field_drifts",
        "security_justification": "Fixed reads from search.core_contracts.READS: GET /api/states (scene rows only) and config/entity_registry/list; allowlist projection; scene state (last activation time), context and body never returned; shared sanitizer; no activation, create, update, delete, reload, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "scene-list-read-v1",
    },
    {
        "tool": "list_labels", "capability": "configuration_definitions",
        "required_semantics": "Each label's id, name, color, icon, description and created/modified times; optional label_id filter; PC-1 cursor pages; partial when a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed read from search.core_contracts.READS: config/label_registry/list (non-admin); allowlist projection; shared sanitizer; no create, update, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "label-list-read-v1",
    },
    {
        "tool": "list_categories", "capability": "configuration_definitions",
        "required_semantics": "One scope's categories: id, name, icon and created/modified times; scope closed pattern, optional category_id filter; PC-1 cursor pages; partial when a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed read from search.core_contracts.READS: config/category_registry/list with one closed-pattern scope (non-admin); allowlist projection; shared sanitizer; no create, update, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "category-list-read-v1",
    },
    {
        "tool": "list_groups", "capability": "configuration_definitions",
        "required_semantics": "Each group.* entity's id, name, icon, state, bounded member entity ids, order, auto, times and context; PC-1 cursor pages; partial when a field drifts or a member list is capped.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_members_capped",
        "security_justification": "One fixed read from search.core_contracts.READS: GET /api/states (group rows only); allowlist projection; shared sanitizer; no create, update, reload, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "group-list-read-v1",
    },
    {
        "tool": "list_helpers", "capability": "configuration_definitions",
        "required_semantics": "One storage helper type's ids, names and registry entity ids with an entity status; closed type set without person; PC-1 cursor pages; partial when a field drifts or the entity registry cannot answer.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_registry_unavailable",
        "security_justification": "Two fixed reads from search.core_contracts.READS: one <type>/list storage collection (non-admin) and config/entity_registry/list; id and name projection, every stored setting withheld; shared sanitizer; no create, update, reload, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "helper-list-read-v1",
    },
    {
        "tool": "list_dashboard_resources", "capability": "configuration_definitions",
        "required_semantics": "Dashboard resource ids (stored or YAML position), types and URLs without query, fragment or user information, with the resource mode; PC-1 cursor pages; partial when a field drifts or the mode cannot be read.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_mode_unavailable",
        "security_justification": "Two fixed non-admin reads from search.core_contracts.READS: lovelace/resources and lovelace/info; URL query, fragment and user information withheld; shared sanitizer; no create, update, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "dashboard-resource-list-read-v1",
    },
    {
        "tool": "get_assistant_exposure", "capability": "configuration_definitions",
        "required_semantics": "One entity's stored should_expose for each known assistant, null when nothing is stored; partial when the entity has no registry entry or a setting drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_not_registered",
        "security_justification": "One fixed non-admin read from search.core_contracts.READS: config/entity_registry/get_entries for one strict entity id, reduced to the known assistants' should_expose booleans; homeassistant/expose_entity/list is never sent; no exposure change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "assistant-exposure-read-v1",
    },
    {
        "tool": "list_assistant_exposure", "capability": "configuration_definitions",
        "required_semantics": "Every registered entity's stored should_expose for each known assistant, null when nothing is stored, in entity_id order with PC-1 cursor pages; discloses that an exposure kept outside the entity registry (legacy YAML-only) is not read; partial when an entity's setting cannot be read or drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_exposure_unavailable",
        "security_justification": "Two fixed non-admin reads from search.core_contracts.READS: config/entity_registry/list and, for the page's entities only, config/entity_registry/get_entries for one strict entity id, reduced to the known assistants' should_expose booleans; homeassistant/expose_entity/list is never sent; no exposure change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "assistant-exposure-list-read-v1",
    },
    {
        "tool": "list_zones", "capability": "configuration_definitions",
        "required_semantics": "Zone entity ids, names, icons, radius, passive and editable flags, source (storage or not stored), latitude and longitude, and the person and device tracker ids (first 1000 each, with their full counts and a truncation flag) with a personal_data marker naming the personal fields returned; PC-1 cursor pages; partial when a field drifts or the entity registry cannot answer.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_registry_unavailable",
        "security_justification": "Two fixed reads from search.core_contracts.READS: GET /api/states (zone rows only) and config/entity_registry/list; latitude, longitude and person and tracker ids are read out (HAMCP-599: personal data returned to the owner's own AI client, marked personal_data); zone state is never read; shared sanitizer; no create, update, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "zone-list-read-v2",
    },
    {
        "tool": "list_config_entries", "capability": "configuration_definitions",
        "required_semantics": "Every config entry's state, failure reason, log level and support flags, never its data, options or unique id; with entry_id and include_subentries that entry's subentry ids, types and titles (admin token; never their data or unique id); PC-1 pages; partial when log levels or subentries are unreadable or a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_log_levels_unavailable",
        "security_justification": "Fixed reads in search.core_contracts.READS: config_entries/get, logger/log_info (HAMCP-645) and, only for include_subentries with an entry_id, config_entries/subentries/list (admin token; HAMCP-601); data, options and unique_id never read out; shared sanitizer; no change, reload, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "config-entry-list-read-v1",
    },
    {
        "tool": "list_repairs", "capability": "configuration_definitions",
        "required_semantics": "Active repair issues (dismissed on request) with severity, translation key, fixability and times; PC-1 pages; partial when a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed non-admin read in search.core_contracts.READS: repairs/list_issues (HAMCP-645); placeholders and learn-more URLs not read out; shared sanitizer; no fix, dismissal, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "repair-list-read-v1",
    },
    {
        "tool": "list_dead_entities", "capability": "configuration_definitions",
        "required_semantics": "Stale-restored states and orphaned enabled registry rows with platform, config entry and since time; PC-1 pages; partial when the registry is unreadable or a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_registry_unavailable",
        "security_justification": "Two fixed reads in search.core_contracts.READS: GET /api/states, config/entity_registry/list (HAMCP-645); state values and attributes never read out; shared sanitizer; no removal, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "dead-entity-list-read-v1",
    },
    {
        "tool": "list_config_flows", "capability": "configuration_definitions",
        "required_semantics": "In-progress config flows with integration, source and step; PC-1 pages; a non-administrator token is refused; partial when a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed read in search.core_contracts.READS: config_entries/flow/progress, admin only in Core (HAMCP-645); context, placeholders and discovery details not read out; shared sanitizer; no flow start, abort, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "config-flow-list-read-v1",
    },
    {
        "tool": "list_persons", "capability": "configuration_definitions",
        "required_semantics": "Person helpers (storage and YAML) with name, source, tracker ids and whether a login user and picture are set; PC-1 pages; partial when a field drifts or a row is dropped.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_rows_dropped",
        "security_justification": "One fixed non-admin read in search.core_contracts.READS: person/list (HAMCP-645); user id and picture path never read out; shared sanitizer; no change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "person-list-read-v1",
    },
    {
        "tool": "list_themes", "capability": "configuration_definitions",
        "required_semantics": "Theme names and the default theme names; PC-1 pages; partial on dropped rows or themes_not_loaded.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons",
        "security_justification": "One fixed read, frontend/get_themes (HAMCP-621); no CSS body read out; no fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "theme-list-read-v1",
    },
    {
        "tool": "get_todo_items", "capability": "configuration_definitions",
        "required_semantics": "Items of one to-do list, optionally by status, with summary, status, due date and description; PC-1 pages; partial when a field drifts or a status is undefined.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed non-admin read in search.core_contracts.READS: todo/item/list for one todo.* id (HAMCP-645); item uid never read out; shared sanitizer; no item change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "todo-item-list-read-v1",
    },
    {
        "tool": "get_calendar_events", "capability": "configuration_definitions",
        "required_semantics": "Events of one calendar in one window with summary, start, end, all-day flag, description, location and recurrence; PC-1 pages; partial when a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed GET of the calendar events route in search.core_contracts.READS (HAMCP-645), one calendar.* id and one bounded window; event uid never read out; shared sanitizer; no event change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "calendar-event-list-read-v1",
    },
    {
        "tool": "get_scene_config", "capability": "configuration_definitions",
        "required_semantics": "One UI scene's stored name, icon, member entity states and metadata; a non-administrator token, YAML scene and unknown id are refused; partial when a field drifts or an entity key is dropped.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts",
        "security_justification": "One fixed GET of the scene configuration route in search.core_contracts.READS, admin only in Core (HAMCP-645), one id in the scene id grammar; the route's POST and DELETE are unreachable; shared sanitizer; no save, activation, deletion, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "scene-config-read-v1",
    },
    {
        "tool": "list_todo_lists", "capability": "configuration_definitions",
        "required_semantics": "To-do list entity ids, names, icons and supported features with item counts by status and up to 15 items of each list (summary, status, due date and description; fewer when their text is large; the rest counted, with a truncation flag); PC-1 cursor pages; partial when a field drifts or a list's items cannot be read.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_field_drifts_or_item_counts_unavailable",
        "security_justification": "Fixed non-admin reads from search.core_contracts.READS: GET /api/states (todo rows only) and todo/item/list for at most one page's lists, reduced to item counts by status and up to 15 items' summary, status, due date and description (HAMCP-599: item text returned to the owner's own AI client; secret-bearing text redacted by the shared sanitizer; the item uid is not read out); shared sanitizer; no item change, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "todo-list-read-v2",
    },
    {
        "tool": "get_system_health", "capability": "configuration_definitions",
        "required_semantics": "The homeassistant, hassio and cloud system health values ha_get_system_health returns, typed values reduced to pending, failed or ok, with each domain's status and the other domains' names; pending values resolved by update events within a bounded read; partial when the stream is unfinished, a value is pending, a domain failed or a field drifts.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_unfinished_pending_failed_or_field_drifts",
        "security_justification": "One fixed non-admin read from search.core_contracts.READS: one system_health/info subscription bounded in time, frames and bytes and always closed (clients/websocket.py read_system_health); SYSTEM_HEALTH_KEYS values only, no URL, date, error text or other domain's info read out; shared sanitizer; no other command, service call or fallback. Like ha_get_system_health, the read starts Core's cloud and version server reachability checks (open world, disclosed).",
        "trust_mode": "reviewed_native_read", "trust_profile": "system-health-read-v1",
    },
    {
        "tool": "get_overview", "capability": "configuration_definitions",
        "required_semantics": "The Core version, entity counts by domain with unavailable and unknown counts, entity counts by registry area, active repair issues with the dismissed count and the update entities that are on, as ha_get_overview summarizes them, with the location name, time zone and language (HAMCP-599) and without the base URL, entity names, state text or attributes (sheet C8); partial when a read is unavailable, a field drifts or a list is capped.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_read_unavailable_field_drifts_or_capped",
        "security_justification": "Fixed non-admin reads from search.core_contracts.READS: GET /api/states reduced to counts and update entity ids, get_config reduced to the version, location name, time zone and language, the area, entity and device registries reduced to area counts, and repairs/list_issues reduced to ten fixed fields; no coordinate, base URL, allowlist, path, component list, name, state text, attribute or translation placeholder read out; shared sanitizer; no service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "overview-read-v2",
    },
    {
        "tool": "get_script_config", "capability": "configuration_definitions",
        "required_semantics": "One script's configuration by key or script.<key>: the stored body under its registry storage key, or the loaded config when nothing is stored; config_source, a config hash over a stored unredacted body only (else null with a closed reason) and the script category in metadata, nothing injected into the body.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_when_the_configuration_is_cut_to_the_response_bound",
        "security_justification": "Fixed reads only: GET /api/config/script/config/<key> for a closed key pattern, script/config for script.<key> only after a 404, and config/entity_registry/get_entries for that one entity id under the tool's own Core lease; nothing reflected from a refused input; no run, change, reload, delete, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "script-config-read-v1",
    },
    {
        "tool": "get_core_log_history", "capability": "core_log_history",
        "required_semantics": "One bounded retained Core journal window with explicit source, sanitization and unknown retention coverage.",
        "standard_ha_mcp_coverage": "semantically_unsuitable",
        "direct_ha_coverage": "not_used",
        "selected_provider": "supervisor_core_logs", "fallback_policy": "none",
        "completeness": "partial_retention_and_window_completeness_unknown",
        "security_justification": "Fixed Supervisor GET /core/logs only; owner-approved homeassistant role is broader at the process boundary, but no caller-selected endpoint or write is exposed.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "bounded_core_journal_read_v1",
    },
    {
        "tool": "get_incident_logs", "capability": "incident_logs",
        "required_semantics": "One bounded time window merged across readable journal sources with per-source coverage, retention edge, gaps, filter skips, a signed continuity-checked cursor and every unreadable source reported with its exact reason.",
        "standard_ha_mcp_coverage": "semantically_unsuitable",
        "direct_ha_coverage": "not_used",
        "selected_provider": "supervisor_incident_logs", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_any_source_unavailable_gapped_or_limited",
        "security_justification": "Fixed Supervisor GET /core/logs and /addons/self/logs only, admitted for role homeassistant; supervisor, host, host:<category> and addon:<slug> are read from the host journal the Supervisor mounts read-only with journald: true, through fixed libsystemd symbol and field allowlists, never a Supervisor route that needs role manager; journald off or unreadable is reported unavailable with its reason; a credential-looking journal message is withheld whole; strict sanitizer at one exit.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "incident_window_journal_read_v1",
    },
    {
        "tool": "get_history_slices", "capability": "history_slices",
        "required_semantics": "One entity's state history over a bounded window in fixed time slices with per-page coverage, a signed cursor that re-checks the last state read and each slice-start state, and stale refusal when earlier history changed.",
        "standard_ha_mcp_coverage": "reviewed_argument_constrained", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_limited_redacted_or_upstream_failed",
        "security_justification": "Fixed Core GET /api/history/period reads per slice window, plus, on each page until slice 0 is checked, one same-form read of the state at the window start and at most one re-read of slice 0 when the two disagree, under the tool's core.basic_rest_read lease, with Engineering-built absolute bounds for one entity, minimal_response, no_attributes and significant_changes_only=1; one attempt per read with a 1 MiB body bound; known secrets redacted by the reader's sanitizer plus the strict sanitizer at one exit; bounded read slots; no delegated route, write or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "history-slices-read-v1",
    },
    {
        "tool": "get_statistics", "capability": "history_slices",
        "required_semantics": "Long-term recorder statistics for 1-8 statistic ids over a half-open window in one of six periods (mean, min, max, sum, state, change in each id's display unit), at most 10,000 planned rows, PC-1 cursor pages of at most 1,000 rows; without ids, the statistic id inventory; partial with reasons for missing ids, types or rows; ha_get_history stays the raw state history read.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_ids_types_or_rows_missing_or_text_redacted",
        "security_justification": "Three fixed Core WebSocket recorder reads (get_statistics_metadata, statistics_during_period one id per command, list_statistic_ids) under the tool's core.basic_websocket_read lease; Engineering-built UTC bounds; one attempt with a 1 MiB reply bound; at most 9 commands and 10,000 planned rows; strict representation checks; shared sanitizer on Core text plus one exit pass; bounded read slots; no import, adjust, clear, delegated route, write or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "statistics-read-v1",
    },
    {
        "tool": "get_state_runs", "capability": "history_slices",
        "required_semantics": "The longest runs of one entity in 1-8 states, or below or above a threshold, over a half-open window: exact from state history (at most 92 days) or hourly from long-term statistics (at most 416 days); the top 1-20 runs with start, end, seconds and open-edge flags, the run count and matched seconds; covered span and partial reasons; a scan that runs out of reads is a lower bound, with no continuation.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_history_gaps_rows_missing_or_read_budget_spent",
        "security_justification": "The reviewed get_history_slices history request (one entity, Engineering-built bounds, one attempt, 1 MiB body) or the reviewed get_statistics metadata and hourly row commands, under the tool's own Core leases; at most 24 Core reads; a slice halves only on the bare single-read refusal while the lease and route generation are unchanged; states never leave the server (the reply holds times and durations); shared sanitizer on the unit plus one exit pass; read slots shared with get_statistics; no delegated route, write or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "state-runs-v1",
    },
    {
        "tool": "get_automation_run_counts", "capability": "automation_run_counts",
        "required_semantics": "Runs (automation_triggered rows) per named automation, or for every current automation ranked by runs, over a bounded window with first and last run times; partial with the uncovered automations and intervals when a budget is spent or a window cannot be split further.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_budget_spent_or_window_unsplittable",
        "security_justification": "Fixed reads: GET /api/logbook for at most 10 automation entities per request, bisected within a fixed GET and time budget, and in all mode one GET /api/states; only automation IDs, counts and times are returned, never names, messages, sources or context IDs; the logbook slot is held for the call; no write or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "automation-run-counts-read-v1",
    },
    {
        "tool": "ha_search", "capability": "native_search",
        "required_semantics": "The 9.2.0 ha_search arguments and reply keys, answered from fixed Core reads and the read-only configuration mount: entity matching, area and state filters, configuration and reference matching, ordering and paging, with partial and its reasons whenever a source, a sub-call page or a budget cannot cover the request.",
        "standard_ha_mcp_coverage": "reviewed_argument_constrained", "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering", "fallback_policy": "none",
        "completeness": "partial_with_reasons_when_source_unavailable_subcall_incomplete_or_budget_spent",
        "security_justification": "Fixed Core REST and WebSocket reads under the native request's Core lease, the dashboard list and storage dashboard configurations among them when dashboards are searched (a YAML dashboard is never read; a configuration is scored, then dropped); automation and script bodies from the read-only configuration mount as saved (configuration.yaml and its includes, packages and blueprints; secrets.yaml never opened, !secret and !env_var never resolved; each body scored, then dropped; no Core API call); scene matches from Core state attributes; flow-helper matches (the route scrubs or withholds secret-bearing bodies) only through fixed internal ha_search sub-call pages on the 9.2.0 Row 25 route, which is never listed or aliased and is checked against the same lease at each page; known secrets withheld and the strict sanitizer at one exit; no write, service call or fallback.",
        "trust_mode": "reviewed_native_read", "trust_profile": "native-search-read-v1",
    },
    {
        "tool": "control_power", "capability": "typed_power_execution",
        "required_semantics": "One exact light/switch ON/OFF action under connector authority, durable ownership and independent HA state verification.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "complete_with_bound",
        "selected_provider": "upstream_typed_power", "fallback_policy": "none",
        "completeness": "reported_state_only_physical_feedback_not_verified",
        "security_justification": "The compiled native power contract fixes target, ON/OFF service and empty data over Core state, the Core service table and one closed call_service payload. No ha-mcp tool, generic service or uncertain-action replay.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": ", ".join((POWER_NATIVE_CONTRACT, *POWER_CONTRACTS, *POWER_SEMANTIC_CONTRACTS.values())),
        "core_applicability": "explicit_signed_core.typed_power_operation_only",
    },
    {
        "tool": "control_helper", "capability": "typed_helper_value_execution",
        "required_semantics": "One exact helper value change or transition (input_boolean, input_select, input_number, input_text, input_datetime, input_button, counter, timer) validated against live attributes, under connector authority, durable ownership and independent readback.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "complete_with_bound",
        "selected_provider": "upstream_typed_helper_value", "fallback_policy": "none",
        "completeness": "reported_state_only_consumer_coverage_incomplete",
        "security_justification": "A closed per-domain service allowlist fixes target, service and data keys over Core state, the Core service table and one closed call_service payload. No ha-mcp tool, generic services, arbitrary data or uncertain-action replay. Exact safety-critical dependency evidence requires a model-conveyed chat confirmation before any declaration.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": ", ".join(HELPER_CONTRACTS),
        "core_applicability": "explicit_signed_core.typed_helper_value_operation_only",
    },
    {
        "tool": "control_device_configuration", "capability": "typed_device_configuration_execution",
        "required_semantics": "One exact Matter device-configuration entity change (select option, switch on/off, or number value) on a config-category entity matched to a signed (domain, platform, translation_key) triple, under connector authority, durable ownership and exact readback.",
        "standard_ha_mcp_coverage": "semantically_unsuitable", "direct_ha_coverage": "complete_with_bound",
        "selected_provider": DEVICE_CONFIGURATION_PROVIDER, "fallback_policy": "none",
        "completeness": "reported_state_only_physical_feedback_not_verified",
        "security_justification": "Three signed (domain, platform, translation_key) triples and a closed per-domain service map fix target, service and data keys. No generic services, no return_response, no arbitrary data, no ha-mcp route and no uncertain-action replay.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": DEVICE_CONFIGURATION_PROVIDER_CONTRACT,
        "core_applicability": "explicit_signed_core.device_configuration_entity_operation_only",
    },
    {
        "tool": "control_fan",
        "capability": "typed_fan_execution",
        "required_semantics": "One exact fan action under authenticated connector authority, durable ownership and independent state/percentage verification.",
        "standard_ha_mcp_coverage": "semantically_unsuitable",
        "direct_ha_coverage": "complete_with_bound",
        "selected_provider": "upstream_typed_fan",
        "completeness": "reported_state_only_physical_feedback_not_verified",
        "fallback_policy": "none",
        "security_justification": (
            "The signed Core operation applicability and the compiled native fan contract fix "
            "target, service and arguments: one Core state read, the Core service table, and one "
            "closed call_service payload with the entity as target. No ha-mcp tool is called. "
            "The execution receipt identifies the selected exact contract. Generic services "
            "remain closed and uncertain dispatch is reconciled without replay. Receipts "
            "written by the earlier ha-mcp path stay readable for recovery only."
        ),
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": ", ".join((FAN_NATIVE_CONTRACT, *FAN_CONTRACTS, *FAN_SEMANTIC_CONTRACTS.values())),
        "core_applicability": "explicit_signed_core.typed_fan_operation_only",
    },
    {
        "tool": "ha_get_system_health",
        "capability": "platform_health",
        "required_semantics": "Allowlisted platform baseline plus enum-selected repairs, radio-network, dead-entity and theme sections with fixed error codes.",
        "standard_ha_mcp_coverage": "reviewed_argument_constrained",
        "direct_ha_coverage": "not_used",
        "selected_provider": "upstream_platform_reads",
        "completeness": "projected_allowlist_partial_disclosed",
        "fallback_policy": "none",
        "security_justification": "Engineering builds include only from the section enum; diagnostics, config_check and zha_network_full are never sent. The baseline starts Core cloud/Supervisor reachability probes (open world, disclosed). Positive allowlist before sanitization.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": _platform_read_profile("health"),
        "core_applicability": "basic_websocket_and_rest_profiles_commands_unattested",
    },
    {
        "tool": "ha_get_app",
        "capability": "installed_app_inventory",
        "required_semantics": "Installed add-on listing with Engineering-side slug filtering and optional stats for at most 32 started add-ons.",
        "standard_ha_mcp_coverage": "reviewed_argument_constrained",
        "direct_ha_coverage": "not_used",
        "selected_provider": "upstream_platform_reads",
        "completeness": "projected_allowlist_partial_disclosed",
        "fallback_policy": "none",
        "security_justification": "Engineering sends only source=installed and include_stats; slug is never sent, so add-on info and options are never requested. A stats-free pre-check refuses stats for more than 32 started add-ons; it is a sampled bound, because upstream re-lists before its stats fan-out. Supervisor is not attested by any Core profile.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": _platform_read_profile("apps"),
        "core_applicability": "basic_websocket_profile_command_and_supervisor_unattested",
    },
    {
        "tool": "ha_get_integration",
        "capability": "config_entry_status",
        "required_semantics": "Config-entry list with Engineering-side domain, query, state and entry_id filtering over a 200-entry upstream window.",
        "standard_ha_mcp_coverage": "reviewed_argument_constrained",
        "direct_ha_coverage": "not_used",
        "selected_provider": "upstream_platform_reads",
        "completeness": "projected_allowlist_partial_disclosed",
        "fallback_policy": "none",
        "security_justification": "Engineering forces list mode with include_options=false and exact_match=true; domain, entry_id and detail mode are never sent, so no options flow starts. E-mail-like title text is masked; host names may remain.",
        "trust_mode": "reviewed_argument_constrained",
        "trust_profile": _platform_read_profile("integrations"),
        "core_applicability": "basic_websocket_and_rest_profiles_commands_unattested",
    },
    {
        "tool": "ha_config_get_yaml",
        "capability": "yaml_configuration_read",
        "required_semantics": "One mapping-key path of configuration.yaml on the read-only configuration mount as Home Assistant loads it (YAML 1.1; includes and packages followed inside the mount), redacted, with !secret/!env_var as typed reference-name markers that are never resolved, and the files read, includes followed, packages merged and what was not read disclosed.",
        "standard_ha_mcp_coverage": "semantically_unsuitable",
        "direct_ha_coverage": "not_used",
        "selected_provider": "engineering",
        "completeness": "partial_when_a_value_is_redacted_or_a_package_merge_or_unread_file_is_disclosed",
        "fallback_policy": "none",
        "security_justification": "The one native YAML reader of search/config_files.py: the confined open of the read-only configuration mount (realpath inside the mount, no symlink at the last component, regular files only, bounded bytes, depth, alias and file counts), the deny floor, a constructor-free loader that never builds an object and never resolves !secret or !env_var, secrets.yaml never opened, the shared redaction layer and a failed-closed seal. Arguments are closed to yaml_path and file=configuration.yaml before any read. Engineering makes no write, service call, Home Assistant call or upstream dispatch.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "yaml-config-read-v1",
        "writes": "none",
    },
    {
        "tool": "ha_get_skill_guide",
        "capability": "skill_guide_read",
        "required_semantics": "Best-practices skill, verbatim, digest-pinned, in three tiers, with source.",
        "standard_ha_mcp_coverage": "semantically_unsuitable",
        "direct_ha_coverage": "not_used",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_shortened",
        "fallback_policy": "none",
        "security_justification": "Names match a closed, sha256-pinned manifest, never a path. No write, service call, network call or upstream dispatch.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "skill-guide-read-v1",
        "writes": "none",
    },
    {
        "tool": "list_dashboards",
        "capability": "dashboard_inventory",
        "required_semantics": "Bounded Core lovelace/dashboards/list metadata; default named separately.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_truncated",
        "fallback_policy": "none",
        "security_justification": "One fixed non-admin Core read, lovelace/dashboards/list; no write, service call, upstream dispatch or fallback.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "dashboard-read-v1",
    },
    {
        "tool": "get_dashboard_config",
        "capability": "dashboard_configuration_evidence",
        "required_semantics": "Exact dashboard configuration read by canonical URL path with a verified upstream-compatible optimistic-lock hash, a distinct full Engineering evidence hash, and bounded response handling; an optional view or card-path slice is cut from the verified, sanitized whole and keeps both whole-configuration hashes.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "reviewed_fixed_reads",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_unavailable",
        "fallback_policy": "none",
        "security_justification": "Fixed non-admin Core reads (list, lovelace/config); YAML dashboards: read-only mount file read. No mutation, service call, fallback or upstream dispatch.",
        "trust_mode": "reviewed_native_read",
        "trust_profile": "dashboard-read-v1",
    },
    {
        "tool": "handoff_generation",
        "capability": "handoff_generation",
        "required_semantics": "Bounded evidence-backed operational documentation that distinguishes facts, inferences, recommendations, limitations, completed work, and authorization boundaries.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "bounded_read_sources",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_incomplete",
        "fallback_policy": "none",
        "security_justification": "Read-only Engineering orchestration over bounded runtime, governance, dependency, integrity, reliability, and incident evidence; generated documentation is never authorization.",
    },
    {
        "tool": "incident_correlation",
        "capability": "incident_correlation",
        "required_semantics": "Bounded evidence-backed correlation around one entity, one automation, or both with ranked hypotheses and preserved contradictory evidence.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "bounded_read_sources",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_incomplete",
        "fallback_policy": "none",
        "security_justification": "Read-only Engineering orchestration over bounded administrative evidence; no service call, remediation, or write provider is permitted.",
    },
    {
        "tool": "configuration_integrity_analysis",
        "capability": "configuration_integrity_analysis",
        "required_semantics": "Bounded evidence-backed global detection of missing references, disabled or registry-only targets, orphan registry candidates, and unresolved dynamic references across automations, loaded, stored and YAML scripts, YAML templates, scenes, groups and dashboards.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "bounded_read_sources",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_incomplete",
        "fallback_policy": "none",
        "security_justification": "Read-only Engineering orchestration over one bounded state inventory, entity-registry inventory, and the shared dependency index with its script and reference-store diagnostics; no options flow is opened.",
    },
    {
        "tool": "change_impact_analysis",
        "capability": "impact_analysis",
        "required_semantics": "Bounded evidence-backed effects of renaming, removing, or disabling one entity.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "bounded_read_sources",
        "selected_provider": "engineering",
        "completeness": "complete_or_explicitly_incomplete",
        "fallback_policy": "none",
        "security_justification": "Read-only Engineering orchestration over the shared dependency index and bounded administrative evidence.",
    },
    {
        "tool": "search_entities",
        "capability": "broad_entity_search",
        "required_semantics": "Bounded state-machine search by entity_id or friendly_name with an optional exact domain filter.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "complete within the requested bound or explicitly truncated",
        "selected_provider": "direct_ha_api",
        "completeness": "complete_or_explicitly_truncated",
        "fallback_policy": "none",
        "security_justification": "One read-only state inventory with bounded output.",
    },
    {
        "tool": "get_entity",
        "capability": "current_entity_state",
        "required_semantics": "Exact current state and attributes selected by entity_id.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "complete",
        "selected_provider": "direct_ha_api",
        "completeness": "complete",
        "fallback_policy": "none",
        "security_justification": "Read-only exact entity-state endpoint.",
    },
    {
        "tool": "list_areas",
        "capability": "area_lookup",
        "required_semantics": "Complete Home Assistant area registry enumeration.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "complete",
        "selected_provider": "direct_ha_api",
        "completeness": "complete",
        "fallback_policy": "none",
        "security_justification": "Read-only area-registry WebSocket command.",
    },
    {
        "tool": "search_services",
        "capability": "service_discovery",
        "required_semantics": "Bounded search over the Home Assistant service catalog.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "complete",
        "selected_provider": "direct_ha_api",
        "completeness": "complete",
        "fallback_policy": "none",
        "security_justification": "Read-only service-catalog endpoint with an enforced result bound.",
    },
    {
        "tool": "list_services",
        "capability": "service_discovery",
        "required_semantics": "Bounded service catalog enumeration including field schemas.",
        "standard_ha_mcp_coverage": "unavailable",
        "direct_ha_coverage": "complete_with_bound",
        "selected_provider": "direct_ha_api",
        "completeness": "complete_or_explicitly_truncated",
        "fallback_policy": "none",
        "security_justification": "Read-only service-catalog endpoint with a fixed response bound.",
    },
)

# Process-local entries contain the independently matched subset from the
# latest successful upstream catalog evaluation. The observed version is
# evidence rather than a global admission gate. The static Engineering catalog
# remains available when discovery is absent or individual reads quarantine.
_DYNAMIC_UPSTREAM_CAPABILITIES: tuple[dict[str, Any], ...] = ()
_UPSTREAM_READ_GATEWAY_SUMMARY: dict[str, Any] = {
    "configured": False,
    "initialized": False,
    "generic_delegation_available": False,
    "dynamically_exposed_count": 0,
}


def replace_dynamic_upstream_capabilities(
    values: tuple[dict[str, Any], ...], gateway_summary: dict[str, Any]
) -> None:
    """Publish one validated dynamic snapshot for metadata and audit lookups."""

    global _DYNAMIC_UPSTREAM_CAPABILITIES, _UPSTREAM_READ_GATEWAY_SUMMARY
    _DYNAMIC_UPSTREAM_CAPABILITIES = tuple(dict(item) for item in values)
    _UPSTREAM_READ_GATEWAY_SUMMARY = dict(gateway_summary)


def dynamic_upstream_capabilities() -> tuple[dict[str, Any], ...]:
    return tuple(dict(item) for item in _DYNAMIC_UPSTREAM_CAPABILITIES)


def capability_for_tool(tool_name: str | None) -> dict[str, Any]:
    for item in (
        *CAPABILITIES,
        *BETA_NATIVE_CAPABILITIES,
        *_DYNAMIC_UPSTREAM_CAPABILITIES,
    ):
        if item["tool"] == tool_name:
            value = dict(item)
            value.setdefault("operation_class", "read" if item.get("risk") == "read" else "prohibited")
            return value
    return {}


# HAMCP-350 (a): fixed text, no URL, host, path or upstream detail.
DELEGATED_TOOLS_UNAVAILABLE_NOTICE = (
    "Delegated ha-mcp tools are not admitted, so only Engineering-native "
    "tools are available. Engineering keeps retrying ha-mcp in the "
    "background. After ha-mcp is admitted, start a new MCP client session "
    "to load the delegated tools."
)


def delegated_tool_status(gateway: dict[str, Any]) -> dict[str, Any]:
    """Say plainly whether delegated ha-mcp tools are currently admitted."""

    configured = gateway.get("configured") is True
    count = gateway.get("dynamically_exposed_count")
    if not configured or not isinstance(count, int) or isinstance(count, bool):
        count = 0
    admitted = configured and count > 0
    status = gateway.get("reconciliation_status")
    return {
        "configured": configured,
        "admitted": admitted,
        "admitted_tool_count": count,
        "reconciliation_status": status if isinstance(status, str) else None,
        "notice": (
            DELEGATED_TOOLS_UNAVAILABLE_NOTICE
            if configured and not admitted
            else None
        ),
    }


_REVIEWED_DELEGATED_READ_NAMES: frozenset[str] | None = None


def reviewed_delegated_read_names() -> frozenset[str]:
    """Names any reviewed ha-mcp release may publish as a delegated read.

    HAMCP-408 (HAAC-E051): names only, so a call to a delegated read that is
    not currently published can be refused truthfully. It grants nothing:
    routing and dispatch still require the current admitted capability.
    """

    global _REVIEWED_DELEGATED_READ_NAMES
    if _REVIEWED_DELEGATED_READ_NAMES is None:
        from .providers.upstream_read_gateway import ALIAS_PREFIX
        from .upstream_tool_policy import load_reviewed_upstream_release_registry

        try:
            releases = load_reviewed_upstream_release_registry().by_version.values()
        except Exception:
            releases = ()
        _REVIEWED_DELEGATED_READ_NAMES = frozenset(
            name
            for release in releases
            for entry in release.policy.tools
            if entry.is_read_route
            for name in (entry.exposed_name, ALIAS_PREFIX + entry.upstream_name)
        )
    return _REVIEWED_DELEGATED_READ_NAMES


def delegated_tools_admitted() -> bool:
    return delegated_tool_status(_UPSTREAM_READ_GATEWAY_SUMMARY)["admitted"]


def build_server_metadata(*, ha_url: str, runtime_mode: str, ha_connection: dict[str, Any]) -> dict[str, Any]:
    """Return stable server identity and runtime metadata."""
    return {
        "server": {
            "id": SERVER_ID,
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "schema_version": SCHEMA_VERSION,
            "build_sha": BUILD_SHA,
            "build_time": BUILD_TIME,
            "build_dirty": BUILD_DIRTY,
        },
        "runtime": {
            "mode": runtime_mode,
            "home_assistant_url": ha_url,
            "home_assistant_connection": ha_connection,
        },
        "tool_count": (
            len(CAPABILITIES)
            + len(BETA_NATIVE_CAPABILITIES)
            + len(_DYNAMIC_UPSTREAM_CAPABILITIES)
        ),
        "canonical_tool_count": len(CAPABILITIES),
        "engineering_registered_tool_count": (
            len(CAPABILITIES) + len(BETA_NATIVE_CAPABILITIES)
        ),
        "dynamic_upstream_tool_count": len(_DYNAMIC_UPSTREAM_CAPABILITIES),
        "upstream_read_gateway": dict(_UPSTREAM_READ_GATEWAY_SUMMARY),
        "delegated_tools": delegated_tool_status(_UPSTREAM_READ_GATEWAY_SUMMARY),
    }


def _with_current_admission(
    item: dict[str, Any], admission: dict[str, Any] | None
) -> dict[str, Any]:
    if admission is None:
        return item
    if "core_admission_requirement" in item:
        current = admission["tools"].get(item["tool"])
        if current is not None:
            item["core_admission"] = current
    # HAMCP-329/298: a nested block admitted by its own Core profile names its
    # provider group; the shared static block is replaced, never mutated.
    providers = admission.get("providers") or {}
    for key, block in list(item.items()):
        if isinstance(block, dict) and "core_admission_provider" in block:
            current = providers.get(block["core_admission_provider"])
            if current is not None:
                item[key] = {**block, "core_admission": current}
    return item


# HAMCP-247: list_capabilities sections a caller can request one at a time.
CATALOG_SECTIONS: tuple[str, ...] = (
    "tools",
    "beta_native",
    "dynamic_upstream",
    "provider_matrix",
    "upstream_read_gateway",
)
# Per-tool rows of the published gateway snapshot.  Every other gateway field
# is an identity, version, status or count field and is always returned.
GATEWAY_DETAIL_FIELDS: tuple[str, ...] = (
    "exposed_tools",
    "collision_mappings",
    "blocked_tools",
    "held_tools",
    "live_canary_required_tools",
    "core_withheld_tools",
    "readmission_withheld_tools",
    "quarantined_tools",
    "missing_tools",
    "unreviewed_tools",
    "optional_tools",
    "optional_sibling_drift",
)
_READMISSION_FIELD = "automatic_readmission.readmission_withheld_tools"
# Every gateway field a ``detail_cursor`` pages, each by its own identity.
GATEWAY_PAGE_FIELDS: tuple[str, ...] = (*GATEWAY_DETAIL_FIELDS, _READMISSION_FIELD)
_GATEWAY_ROW_NAME_KEYS = ("tool", "upstream_name", "exposed_name")
_CURSOR_PREFIX = "lc1."
_CURSOR_MAX_CHARS = 2_048
_CURSOR_KEYS = frozenset({"s", "f", "st", "ca", "o", "fp"})
# Room the success envelope needs around ``data`` (operation, summary,
# timing, request id and metadata are each well under a kilobyte).
CATALOG_ENVELOPE_RESERVE_CHARS = 4_000
_DROP_ORDER = (
    "provider_matrix",
    "upstream_read_gateway",
    "tool_index",
    "dynamic_upstream",
    "beta_native",
    "tools",
)


def _matches(item: dict[str, Any], status: str, category: str) -> bool:
    return (not status or item.get("status") == status) and (
        not category or item.get("category") == category
    )


def _gateway_row_names(row: Any) -> set[str]:
    if isinstance(row, str):
        return {row}
    if isinstance(row, dict):
        return {
            row[key]
            for key in _GATEWAY_ROW_NAME_KEYS
            if isinstance(row.get(key), str)
        }
    return set()


def _project_gateway(
    gateway: dict[str, Any], names: frozenset[str] | None, *, scope: str
) -> dict[str, Any]:
    """Return the gateway block with its per-tool detail narrowed.

    ``names`` None keeps every row.  Otherwise a row is kept only when it
    names a selected tool; scope ``summary`` drops the detail fields.  The
    unfiltered row counts are always stated so an empty list is never
    mistaken for "none exist".
    """

    value = dict(gateway)
    totals: dict[str, int] = {}
    for field in GATEWAY_DETAIL_FIELDS:
        rows = value.get(field)
        if not isinstance(rows, (list, dict)):
            continue
        totals[field] = len(rows)
        if scope == "summary":
            del value[field]
        elif names is not None and isinstance(rows, list):
            value[field] = [row for row in rows if _gateway_row_names(row) & names]
        elif names is not None:
            value[field] = {key: item for key, item in rows.items() if key in names}
    readmission = value.get("automatic_readmission")
    if isinstance(readmission, dict) and isinstance(
        readmission.get("readmission_withheld_tools"), list
    ):
        readmission = dict(readmission)
        if scope == "summary":
            del readmission["readmission_withheld_tools"]
        elif names is not None:
            readmission["readmission_withheld_tools"] = [
                row
                for row in readmission["readmission_withheld_tools"]
                if _gateway_row_names(row) & names
            ]
        value["automatic_readmission"] = readmission
    value["detail_scope"] = scope
    value["detail_total_counts"] = totals
    return value


def build_capability_catalog(
    *,
    status: str = "",
    category: str = "",
    core_admission: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the public capability catalog with optional exact filters.

    ``core_admission`` is the governance service's admission snapshot; the
    governed tools' current admission is projected from it.

    HAMCP-247: a filter narrows every section.  Tool lists keep the entries
    whose own status and category match; provider-matrix rows and gateway
    per-tool rows keep those naming a selected tool.
    """
    normalized_status = status.strip().lower()
    normalized_category = category.strip().lower()
    tools = [
        {**dict(item), "operation_class": item.get("operation_class", "read" if item.get("risk") == "read" else "prohibited")}
        for item in CAPABILITIES
        if _matches(item, normalized_status, normalized_category)
    ]
    dynamic_tools = [
        dict(item)
        for item in _DYNAMIC_UPSTREAM_CAPABILITIES
        if _matches(item, normalized_status, normalized_category)
    ]
    beta_native = [
        _with_current_admission(
            {**dict(item), "operation_class": item.get("operation_class", "read" if item.get("risk") == "read" else "prohibited")},
            core_admission,
        )
        for item in BETA_NATIVE_CAPABILITIES
        if _matches(item, normalized_status, normalized_category)
    ]
    if normalized_status or normalized_category:
        selected = frozenset(
            item["tool"] for item in (*tools, *beta_native, *dynamic_tools)
        )
        provider_matrix = [
            dict(item) for item in CAPABILITY_PROVIDER_MATRIX
            if item["tool"] in selected
        ]
        gateway = _project_gateway(
            _UPSTREAM_READ_GATEWAY_SUMMARY, selected, scope="selected_tools"
        )
    else:
        provider_matrix = [dict(item) for item in CAPABILITY_PROVIDER_MATRIX]
        gateway = dict(_UPSTREAM_READ_GATEWAY_SUMMARY)
    return {
        "count": len(tools),
        "filters": {
            "status": normalized_status or None,
            "category": normalized_category or None,
        },
        "tools": tools,
        "planned": [
            dict(item) for item in PLANNED_CAPABILITIES
            if _matches(item, normalized_status, normalized_category)
        ],
        "beta_native": beta_native,
        "core_admission": (
            {
                "status": core_admission["status"],
                "generation": core_admission["generation"],
            }
            if core_admission is not None
            else {"status": CORE_ADMISSION_NOT_EVALUATED, "generation": None}
        ),
        "dynamic_upstream": dynamic_tools,
        "upstream_read_gateway": gateway,
        "provider_matrix": provider_matrix,
        "registered_count": (
            len(CAPABILITIES)
            + len(BETA_NATIVE_CAPABILITIES)
            + len(_DYNAMIC_UPSTREAM_CAPABILITIES)
        ),
        "engineering_registered_count": (
            len(CAPABILITIES) + len(BETA_NATIVE_CAPABILITIES)
        ),
        "dynamic_upstream_count": len(_DYNAMIC_UPSTREAM_CAPABILITIES),
        "status_values": ["native", "transitional", "delegated", "deprecated", "beta_native", "planned", "unavailable"],
    }


def _rendered_chars(value: Any) -> int:
    # The envelope serves its compact rendering whenever the indented one is
    # over the limit, so the compact size decides whether ``data`` fits.
    return len(json.dumps({"data": value}, separators=(",", ":"), default=str))


def _request(arguments: dict[str, str]) -> dict[str, Any]:
    return {"tool": "list_capabilities", "arguments": arguments}


def _catalog_fingerprint(core_admission: dict[str, Any] | None) -> str:
    """Fingerprint of the whole unfiltered catalog a cursor pages through."""

    text = json.dumps(
        build_capability_catalog(core_admission=core_admission),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _encode_cursor(state: dict[str, Any]) -> str:
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{_CURSOR_PREFIX}{body}.{hashlib.sha256(payload).hexdigest()[:12]}"


def _cursor_error(reason: str, cause: str, restart: dict[str, str]) -> InvalidRequestError:
    return InvalidRequestError(
        "The list_capabilities detail_cursor is stale; restart the crawl."
        if reason == "stale_cursor"
        else "The list_capabilities detail_cursor is not valid for this call.",
        details={
            "field": "detail_cursor",
            "reason": reason,
            "cause": cause,
            "restart": _request(restart),
        },
    )


def _decode_cursor(cursor: str, restart: dict[str, str]) -> dict[str, Any]:
    """The cursor's state, or ``invalid_cursor`` when it is not one we issued."""

    try:
        if len(cursor) > _CURSOR_MAX_CHARS or not cursor.startswith(_CURSOR_PREFIX):
            raise ValueError
        body, digest = cursor[len(_CURSOR_PREFIX):].split(".")
        payload = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        if hashlib.sha256(payload).hexdigest()[:12] != digest:
            raise ValueError
        state = json.loads(payload)
        if not isinstance(state, dict) or set(state) != _CURSOR_KEYS:
            raise ValueError
        if (
            state["s"] not in CATALOG_SECTIONS
            or (state["f"] is None) != (state["s"] != "upstream_read_gateway")
            or (state["f"] is not None and state["f"] not in GATEWAY_PAGE_FIELDS)
            or not all(isinstance(state[key], str) for key in ("st", "ca", "fp"))
            or type(state["o"]) is not int
            or state["o"] < 0
        ):
            raise ValueError
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError):
        raise _cursor_error("invalid_cursor", "malformed", restart) from None
    return state


def _gateway_field_rows(gateway: dict[str, Any], field: str) -> Any:
    """The rows of one gateway page field: a list or a mapping, or None."""

    if field == _READMISSION_FIELD:
        readmission = gateway.get("automatic_readmission")
        if not isinstance(readmission, dict):
            return None
        rows = readmission.get("readmission_withheld_tools")
        return rows if isinstance(rows, list) else None
    rows = gateway.get(field)
    return rows if isinstance(rows, (list, dict)) else None


def _page(
    rows: Any,
    offset: int,
    make: Any,
    fits: Any,
) -> dict[str, Any] | None:
    """The largest page of ``rows`` from ``offset`` that fits, or None.

    ``make(page_rows, next_offset)`` builds the page record; ``next_offset``
    None marks the final page.  Every page carries at least one row, so a
    crawl always progresses and ends.
    """

    items = list(rows.items()) if isinstance(rows, dict) else list(rows)

    def build(count: int, final: bool) -> dict[str, Any]:
        chosen = items[offset:offset + count]
        return make(
            dict(chosen) if isinstance(rows, dict) else chosen,
            None if final else offset + count,
        )

    remaining = len(items) - offset
    if remaining < 1:
        return None
    candidate = build(remaining, True)
    if fits(candidate):
        return candidate
    # Below the final page a page only grows with its row count (the next
    # cursor's offset grows with it), so the largest fitting count is found
    # by bisection.
    if remaining == 1 or not fits(build(1, False)):
        return None
    low, high = 1, remaining - 1
    while low < high:
        middle = (low + high + 1) // 2
        if fits(build(middle, False)):
            low = middle
        else:
            high = middle - 1
    return build(low, False)


def build_capability_view(
    *,
    status: str = "",
    category: str = "",
    detail_section: str = "",
    detail_cursor: str = "",
    core_admission: dict[str, Any] | None = None,
    response_limit: int = 60_000,
) -> dict[str, Any]:
    """Return the bounded ``list_capabilities`` data (HAMCP-247).

    No filter and no section returns a summary; a status or category filter
    returns every section narrowed by it in the established catalog shape;
    ``detail_section`` returns that one section in full, filters still
    applying.  The result stays under ``response_limit``.  A summary or
    filtered view drops whole sections and names the call that returns each.
    A requested section that cannot fit is served in pages of its actual
    rows (a gateway by each omitted field) with a ``detail_cursor`` request
    for the next page; the final page carries none.
    """

    section = detail_section.strip().lower()
    if section and section not in CATALOG_SECTIONS:
        raise InvalidRequestError(
            "Unknown list_capabilities detail_section.",
            details={
                "field": "detail_section",
                "reason": "unknown_section",
                "allowed": list(CATALOG_SECTIONS),
            },
        )
    cursor = detail_cursor.strip()
    if cursor and not section:
        raise InvalidRequestError(
            "list_capabilities detail_cursor is valid only with detail_section.",
            details={
                "field": "detail_cursor",
                "reason": "cursor_requires_detail_section",
            },
        )
    catalog = build_capability_catalog(
        status=status, category=category, core_admission=core_admission
    )
    active = {key: value for key, value in catalog["filters"].items() if value}
    restart = {"detail_section": section, **active}
    state = _decode_cursor(cursor, restart) if cursor else None
    view = "section" if section else "filtered" if active else "summary"
    data = dict(catalog)
    data["filters"] = {**catalog["filters"], "detail_section": section or None}
    included = {name: "full" for name in CATALOG_SECTIONS}
    if view == "summary":
        for name in ("beta_native", "dynamic_upstream", "provider_matrix"):
            del data[name]
            included[name] = "omitted"
        data["upstream_read_gateway"] = _project_gateway(
            catalog["upstream_read_gateway"], None, scope="summary"
        )
        included["upstream_read_gateway"] = "summary"
        data["tool_index"] = [
            {"tool": item["tool"], "status": item["status"], "category": item["category"]}
            for item in (
                *catalog["tools"],
                *catalog["beta_native"],
                *catalog["dynamic_upstream"],
            )
        ]
    elif view == "section":
        for name in CATALOG_SECTIONS:
            if name != section:
                del data[name]
                included[name] = "omitted"
    gateway = catalog["upstream_read_gateway"]
    data["view"] = view
    data["server"] = {
        "id": SERVER_ID,
        "name": SERVER_NAME,
        "version": SERVER_VERSION,
        "schema_version": SCHEMA_VERSION,
        "build_sha": BUILD_SHA,
    }
    data["category_values"] = sorted(
        {
            item["category"]
            for item in (
                *CAPABILITIES,
                *BETA_NATIVE_CAPABILITIES,
                *_DYNAMIC_UPSTREAM_CAPABILITIES,
            )
        }
    )
    data["sections"] = {
        name: {
            "included": included[name],
            "item_count": (
                sum(
                    len(gateway[field])
                    for field in GATEWAY_DETAIL_FIELDS
                    if isinstance(gateway.get(field), (list, dict))
                )
                if name == "upstream_read_gateway"
                else len(catalog[name])
            ),
            "request": {"detail_section": name, **active},
        }
        for name in CATALOG_SECTIONS
    }
    budget = response_limit - CATALOG_ENVELOPE_RESERVE_CHARS
    omitted: list[str] = []
    retrieval: list[dict[str, Any]] = []
    # Present while sizing, so the size statement itself is counted.
    data["size_limit"] = {
        "budget_chars": budget,
        "omitted_sections": omitted,
        "retrieval": retrieval,
    }
    if view == "section" and (state is not None or _rendered_chars(data) > budget):
        _serve_section_page(data, section, active, state, core_admission, budget)
    elif _rendered_chars(data) > budget:
        # Secondary detail goes first; the tool lists are kept longest.
        for name in (n for n in _DROP_ORDER if n in data):
            if _rendered_chars(data) <= budget:
                break
            del data[name]
            omitted.append(name)
            if name in data["sections"]:
                data["sections"][name]["included"] = "omitted_size_limit"
            # The tool index is rebuilt from the three tool-list sections.
            for part in (
                ("tools", "beta_native", "dynamic_upstream")
                if name == "tool_index"
                else (name,)
            ):
                retrieval.append(_request(data["sections"][part]["request"]))
    return data


def _serve_section_page(
    data: dict[str, Any],
    section: str,
    active: dict[str, str],
    state: dict[str, Any] | None,
    core_admission: dict[str, Any] | None,
    budget: int,
) -> None:
    """Replace ``data[section]`` with the page (or gateway part) that fits.

    ``state`` is the decoded cursor of a page request, or None for the
    section's first response.
    """

    fingerprint = _catalog_fingerprint(core_admission)
    restart = {"detail_section": section, **active}
    if state is not None:
        if state["s"] != section:
            raise _cursor_error("invalid_cursor", "section_mismatch", restart)
        if (state["st"], state["ca"]) != (
            active.get("status", ""), active.get("category", "")
        ):
            raise _cursor_error("invalid_cursor", "filter_mismatch", restart)
        if state["fp"] != fingerprint:
            raise _cursor_error("stale_cursor", "catalog_changed", restart)

    def next_request(field: str | None, offset: int) -> dict[str, Any]:
        return _request(
            {
                **restart,
                "detail_cursor": _encode_cursor(
                    {
                        "s": section,
                        "f": field,
                        "st": active.get("status", ""),
                        "ca": active.get("category", ""),
                        "o": offset,
                        "fp": fingerprint,
                    }
                ),
            }
        )

    def fits(candidate: dict[str, Any], included: str) -> bool:
        pending = candidate.get("retrieval", [])
        return _rendered_chars(
            {
                **data,
                section: candidate,
                "sections": {
                    **data["sections"],
                    section: {**data["sections"][section], "included": included},
                },
                "size_limit": {
                    **data["size_limit"],
                    "omitted_sections": [section] if pending else [],
                    "retrieval": pending,
                },
            }
        ) <= budget

    def serve(value: dict[str, Any], included: str) -> None:
        data[section] = value
        data["sections"][section]["included"] = included
        if value.get("retrieval"):
            data["size_limit"]["omitted_sections"].append(section)
            data["size_limit"]["retrieval"].extend(value["retrieval"])

    field = state["f"] if state is not None else None
    if section == "upstream_read_gateway" and state is None:
        serve(*_gateway_part(data[section], next_request, fits))
        return
    rows = (
        _gateway_field_rows(data[section], field)
        if field is not None
        else data[section]
    )
    offset = state["o"] if state is not None else 0
    count = len(rows) if isinstance(rows, (list, dict)) else 0
    if state is not None and offset >= count:
        raise _cursor_error("invalid_cursor", "position_out_of_range", restart)

    def make(page_rows: Any, next_offset: int | None) -> dict[str, Any]:
        record: dict[str, Any] = {"paged": True}
        if field is not None:
            record["field"] = field
        record["item_count"] = count
        record["page"] = {
            "offset": offset,
            "row_count": len(page_rows),
            "next_offset": next_offset,
            "final": next_offset is None,
        }
        record["rows"] = page_rows
        record["retrieval"] = (
            [] if next_offset is None else [next_request(field, next_offset)]
        )
        return record

    page = _page(rows, offset, make, lambda value: fits(value, "paged")) if count else None
    if page is None:
        # Not even one row fits beside the response's fixed fields; the
        # configured response limit is too small to page this section.
        page = {
            "omitted": True,
            "reason": "page_row_exceeds_response_limit",
            "item_count": count,
            "offset": offset,
            "retrieval": [],
        }
        if field is not None:
            page["field"] = field
        serve(page, "omitted_size_limit")
        return
    serve(page, "paged")


def _gateway_part(
    value: dict[str, Any], next_request: Any, fits: Any
) -> tuple[dict[str, Any], str]:
    """The gateway's first response when its full detail cannot fit.

    Identity, version and count fields stay; the largest per-tool fields are
    dropped until it fits, each with the cursor request that pages its own
    rows.  An empty field is never dropped, so every cursor has a row.  Below
    the limit at which the identity fields fit, the gateway is ``omitted``
    and its identity is not retrievable at that limit.
    """

    value = dict(value)
    omitted: dict[str, int] = {}
    pending: list[dict[str, Any]] = []
    value["detail_complete"] = False
    value["detail_omitted_fields"] = omitted
    value["retrieval"] = pending

    def drop(field: str) -> None:
        if field == _READMISSION_FIELD:
            readmission = dict(value["automatic_readmission"])
            omitted[field] = len(readmission.pop("readmission_withheld_tools"))
            value["automatic_readmission"] = readmission
        else:
            omitted[field] = len(value.pop(field))
        pending.append(next_request(field, 0))

    candidates = [
        field
        for field in GATEWAY_DETAIL_FIELDS
        if isinstance(value.get(field), (list, dict)) and value[field]
    ]
    candidates.sort(key=lambda field: _rendered_chars(value[field]), reverse=True)
    if _gateway_field_rows(value, _READMISSION_FIELD):
        candidates.append(_READMISSION_FIELD)
    for field in candidates:
        if fits(value, "partial"):
            break
        drop(field)
    if fits(value, "partial"):
        return value, "partial"
    # Even the identity and count fields cannot fit.  The loop above has
    # dropped every nonempty field, so each is still paged by its own cursor.
    record = {
        "omitted": True,
        "reason": "section_exceeds_response_limit",
        "detail_total_counts": value.get("detail_total_counts", {}),
        "detail_omitted_fields": omitted,
        "retrieval": pending,
    }
    if not fits(record, "omitted_size_limit"):
        # The limit is too small for even the field cursors: say so, with no
        # retrieval the response could not carry.
        record = {
            "omitted": True,
            "reason": "section_exceeds_response_limit",
            "detail_omitted_fields": omitted,
            "retrieval": [],
        }
        if not fits(record, "omitted_size_limit"):
            del record["detail_omitted_fields"]
    return record, "omitted_size_limit"
