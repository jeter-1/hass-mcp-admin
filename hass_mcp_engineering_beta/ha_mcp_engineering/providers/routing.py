"""Deterministic capability routing and explicit fallback enforcement."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from enum import Enum

from ..observability import METRICS
from .base import EngineeringEvidenceProvider
from .models import (
    EvidenceRequest,
    ProviderCapability,
    ProviderCompleteness,
    ProviderCoverage,
    ProviderError,
    ProviderFailureCategory,
    ProviderResult,
)


class CapabilityRoute(str, Enum):
    ENGINEERING_NATIVE = "engineering_native"
    STANDARD_MCP_PREFERRED = "standard_mcp_preferred"
    DIRECT_HA_REQUIRED = "direct_ha_required"
    TRANSITIONAL_DIRECT = "transitional_direct"
    UPSTREAM_DASHBOARD = "upstream_dashboard"
    UNSUPPORTED = "unsupported"
    PROHIBITED = "prohibited"


@dataclass(frozen=True)
class RoutingDecision:
    capability: ProviderCapability
    route: CapabilityRoute
    preferred_provider: str | None
    fallback_providers: tuple[str, ...] = ()
    explicit_direct_fallback_allowed: bool = False


_ENGINEERING_NATIVE = {
    ProviderCapability.INTEGRATION_INSPECTION,
    ProviderCapability.BACKUP_INVENTORY,
    ProviderCapability.RECORDER_SETTINGS,
    ProviderCapability.SCRIPT_TRACE,
    ProviderCapability.MARKETPLACE_INVENTORY,
    ProviderCapability.SECURITY_METADATA,
    ProviderCapability.THREAD_MATTER_TOPOLOGY,
    ProviderCapability.HISTORY_SLICES,
    ProviderCapability.AUTOMATION_RUN_COUNTS,
    ProviderCapability.NATIVE_SEARCH,
    ProviderCapability.UNREGISTERED_ENTITIES,
    ProviderCapability.CONFIGURATION_DEFINITIONS,
    ProviderCapability.AUTOMATION_BASELINE_CAPTURE,
    ProviderCapability.TRACE_SNAPSHOTS,
    ProviderCapability.AUTOMATION_BASELINE_COMPARE,
    ProviderCapability.DASHBOARD_INTEGRITY_ANALYSIS,
    ProviderCapability.TYPED_FAN_EXECUTION,
    ProviderCapability.TYPED_POWER_EXECUTION,
    ProviderCapability.TYPED_HELPER_VALUE_EXECUTION,
    ProviderCapability.TYPED_DEVICE_CONFIGURATION_EXECUTION,
    ProviderCapability.GOVERNANCE_PERSISTENCE,
    ProviderCapability.OPERATIONAL_ADMINISTRATION,
    ProviderCapability.RISK_ASSESSMENT,
    ProviderCapability.DEPENDENCY_ANALYSIS,
    ProviderCapability.RELIABILITY_ANALYSIS,
    ProviderCapability.IMPACT_ANALYSIS,
    ProviderCapability.CONFIGURATION_INTEGRITY_ANALYSIS,
    ProviderCapability.INCIDENT_CORRELATION,
    ProviderCapability.AUDIT,
    ProviderCapability.HANDOFF_GENERATION,
}
_STANDARD_PREFERRED = {
    ProviderCapability.ORDINARY_SERVICE_EXECUTION,
}
_DIRECT_REQUIRED = {
    ProviderCapability.AUTOMATION_CONFIG,
    ProviderCapability.AUTOMATION_TRACE,
    ProviderCapability.BLUEPRINT_SOURCE,
    ProviderCapability.CONFIG_VALIDATION,
    ProviderCapability.GOVERNED_APPLY,
    ProviderCapability.EXACT_VERIFICATION,
    ProviderCapability.GOVERNED_ROLLBACK,
}
_TRANSITIONAL_DIRECT = {
    ProviderCapability.BROAD_ENTITY_SEARCH,
    ProviderCapability.TEMPLATE_RENDER,
    ProviderCapability.HISTORY_READ,
    ProviderCapability.LOGBOOK_READ,
    ProviderCapability.ERROR_LOG_READ,
    ProviderCapability.AUTOMATION_LIST,
    ProviderCapability.DEVICE_REGISTRY_READ,
    ProviderCapability.ENTITY_REGISTRY_READ,
    ProviderCapability.BLUEPRINT_LIST,
    ProviderCapability.CURRENT_ENTITY_STATE,
    ProviderCapability.AREA_LOOKUP,
    ProviderCapability.SERVICE_DISCOVERY,
}
_UPSTREAM_DASHBOARD = {
    ProviderCapability.DASHBOARD_INVENTORY,
    ProviderCapability.DASHBOARD_CONFIGURATION_EVIDENCE,
}
_PROHIBITED = {
    ProviderCapability.LEGACY_AUTOMATION_WRITE,
    ProviderCapability.UNGOVERNED_PHYSICAL_ACTION,
    ProviderCapability.SECRET_BEARING_DIAGNOSTICS,
}


class RoutingPolicy:
    def resolve(self, capability: ProviderCapability) -> RoutingDecision:
        if capability == ProviderCapability.CORE_LOG_HISTORY:
            return RoutingDecision(capability, CapabilityRoute.ENGINEERING_NATIVE, "supervisor_core_logs")
        if capability == ProviderCapability.INCIDENT_LOGS:
            return RoutingDecision(capability, CapabilityRoute.ENGINEERING_NATIVE, "supervisor_incident_logs")
        if capability in _ENGINEERING_NATIVE:
            return RoutingDecision(capability, CapabilityRoute.ENGINEERING_NATIVE, "engineering")
        if capability in _STANDARD_PREFERRED:
            return RoutingDecision(
                capability,
                CapabilityRoute.STANDARD_MCP_PREFERRED,
                "standard_ha_mcp",
            )
        if capability in _DIRECT_REQUIRED:
            return RoutingDecision(capability, CapabilityRoute.DIRECT_HA_REQUIRED, "direct_ha_api")
        if capability in _TRANSITIONAL_DIRECT:
            return RoutingDecision(capability, CapabilityRoute.TRANSITIONAL_DIRECT, "direct_ha_api")
        if capability in _UPSTREAM_DASHBOARD:
            return RoutingDecision(
                capability,
                CapabilityRoute.UPSTREAM_DASHBOARD,
                "direct_ha_api",
            )
        if capability in _PROHIBITED:
            return RoutingDecision(capability, CapabilityRoute.PROHIBITED, None)
        return RoutingDecision(capability, CapabilityRoute.UNSUPPORTED, None)


TOOL_CAPABILITY_POLICY: dict[str, ProviderCapability] = {
    "get_integration_inspection": ProviderCapability.INTEGRATION_INSPECTION,
    "get_backup_inventory": ProviderCapability.BACKUP_INVENTORY,
    "get_recorder_settings": ProviderCapability.RECORDER_SETTINGS,
    "list_script_traces": ProviderCapability.SCRIPT_TRACE,
    "get_script_trace": ProviderCapability.SCRIPT_TRACE,
    "get_marketplace_inventory": ProviderCapability.MARKETPLACE_INVENTORY,
    "get_security_metadata": ProviderCapability.SECURITY_METADATA,
    "get_thread_matter_topology": ProviderCapability.THREAD_MATTER_TOPOLOGY,
    "get_unregistered_entities": ProviderCapability.UNREGISTERED_ENTITIES,
    "get_configuration_definitions": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-519: helper settings are configuration definitions of storage
    # helpers; the existing capability is reused, so no model changes.
    "get_helper_settings": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-445/591: the native scene, label, category and group lists are
    # configuration definitions too; the existing capability is reused, so
    # no model changes.
    "list_scenes": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_labels": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_categories": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_groups": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_helpers": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_dashboard_resources": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_assistant_exposure": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_assistant_exposure": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_zones": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_todo_lists": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_config_entries": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_repairs": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_dead_entities": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_config_flows": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_persons": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "list_themes": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_todo_items": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_calendar_events": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_scene_config": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_system_health": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "get_overview": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-592 PR-5: a script's stored or loaded configuration is a
    # configuration definition; the existing capability is reused.
    "get_script_config": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-642 (D25): the public YAML fragment read is the native mount reader.
    "ha_config_get_yaml": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-640 (D28): the best-practices guide is a native read of the shipped skill library.
    "ha_get_skill_guide": ProviderCapability.CONFIGURATION_DEFINITIONS,
    # HAMCP-809: the installed add-on inventory is a native Supervisor read.
    "ha_get_app": ProviderCapability.CONFIGURATION_DEFINITIONS,
    "capture_automation_baseline": ProviderCapability.AUTOMATION_BASELINE_CAPTURE,
    "capture_automation_trace": ProviderCapability.TRACE_SNAPSHOTS,
    "list_trace_snapshots": ProviderCapability.TRACE_SNAPSHOTS,
    "get_trace_snapshot": ProviderCapability.TRACE_SNAPSHOTS,
    "set_automation_trace_watch": ProviderCapability.TRACE_SNAPSHOTS,
    "compare_automation_baselines": ProviderCapability.AUTOMATION_BASELINE_COMPARE,
    "dashboard_integrity_analysis": ProviderCapability.DASHBOARD_INTEGRITY_ANALYSIS,
    "control_fan": ProviderCapability.TYPED_FAN_EXECUTION,
    "control_power": ProviderCapability.TYPED_POWER_EXECUTION,
    "control_helper": ProviderCapability.TYPED_HELPER_VALUE_EXECUTION,
    "control_device_configuration": ProviderCapability.TYPED_DEVICE_CONFIGURATION_EXECUTION,
    "server_info": ProviderCapability.HANDOFF_GENERATION,
    "list_capabilities": ProviderCapability.HANDOFF_GENERATION,
    "render_template": ProviderCapability.TEMPLATE_RENDER,
    "list_automation_traces": ProviderCapability.AUTOMATION_TRACE,
    "get_automation_trace": ProviderCapability.AUTOMATION_TRACE,
    "get_blueprint": ProviderCapability.BLUEPRINT_SOURCE,
    "check_config": ProviderCapability.CONFIG_VALIDATION,
    "get_audit_log": ProviderCapability.AUDIT,
    "get_history": ProviderCapability.HISTORY_READ,
    "get_logbook": ProviderCapability.LOGBOOK_READ,
    "get_error_log": ProviderCapability.ERROR_LOG_READ,
    "get_core_log_history": ProviderCapability.CORE_LOG_HISTORY,
    "get_incident_logs": ProviderCapability.INCIDENT_LOGS,
    "get_history_slices": ProviderCapability.HISTORY_SLICES,
    # HAMCP-547: the native recorder statistics read shares the history capability.
    "get_statistics": ProviderCapability.HISTORY_SLICES,
    "get_state_runs": ProviderCapability.HISTORY_SLICES,
    "get_automation_run_counts": ProviderCapability.AUTOMATION_RUN_COUNTS,
    "ha_search": ProviderCapability.NATIVE_SEARCH,
    "list_automations": ProviderCapability.AUTOMATION_LIST,
    "get_automation_config": ProviderCapability.AUTOMATION_CONFIG,
    "list_devices": ProviderCapability.DEVICE_REGISTRY_READ,
    "list_entity_registry": ProviderCapability.ENTITY_REGISTRY_READ,
    "search_entities": ProviderCapability.BROAD_ENTITY_SEARCH,
    "upsert_automation": ProviderCapability.LEGACY_AUTOMATION_WRITE,
    "get_entity": ProviderCapability.CURRENT_ENTITY_STATE,
    "search_services": ProviderCapability.SERVICE_DISCOVERY,
    "list_services": ProviderCapability.SERVICE_DISCOVERY,
    "list_areas": ProviderCapability.AREA_LOOKUP,
    "list_blueprints": ProviderCapability.BLUEPRINT_LIST,
    "call_service": ProviderCapability.ORDINARY_SERVICE_EXECUTION,
    "delete_automation": ProviderCapability.UNGOVERNED_PHYSICAL_ACTION,
    "reload_domain": ProviderCapability.ORDINARY_SERVICE_EXECUTION,
    "get_server_health": ProviderCapability.AUDIT,
    "create_change_plan": ProviderCapability.RISK_ASSESSMENT,
    "create_configuration_plan": ProviderCapability.RISK_ASSESSMENT,
    "create_dashboard_update_plan": ProviderCapability.RISK_ASSESSMENT,
    "create_backup_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_reload_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_config_entry_reload_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_addon_restart_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_home_assistant_restart_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_helper_state_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_entity_metadata_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_entity_availability_exposure_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_label_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_configuration_delete_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_helper_options_plan": ProviderCapability.OPERATIONAL_ADMINISTRATION,
    "create_dashboard_metadata_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_scene_configuration_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "create_input_select_option_plan": (
        ProviderCapability.OPERATIONAL_ADMINISTRATION
    ),
    "get_change_plan": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "list_change_plans": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "get_execution_task": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "inspect_governance_record": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "list_execution_tasks": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "cancel_execution_task": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "reverify_configuration_task": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "approve_change_plan": ProviderCapability.GOVERNANCE_PERSISTENCE,
    "apply_change_plan": ProviderCapability.GOVERNED_APPLY,
    "rollback_change": ProviderCapability.GOVERNED_ROLLBACK,
    "entity_dependency_analysis": ProviderCapability.DEPENDENCY_ANALYSIS,
    "automation_reliability_analysis": ProviderCapability.RELIABILITY_ANALYSIS,
    # HAMCP-229: the same reviewed reliability provider, repeated per item.
    "automation_reliability_batch_analysis": ProviderCapability.RELIABILITY_ANALYSIS,
    "change_impact_analysis": ProviderCapability.IMPACT_ANALYSIS,
    "configuration_integrity_analysis": ProviderCapability.CONFIGURATION_INTEGRITY_ANALYSIS,
    "incident_correlation": ProviderCapability.INCIDENT_CORRELATION,
    "handoff_generation": ProviderCapability.HANDOFF_GENERATION,
    "list_dashboards": ProviderCapability.DASHBOARD_INVENTORY,
    "get_dashboard_config": ProviderCapability.DASHBOARD_CONFIGURATION_EVIDENCE,
}

# These compatibility-visible operations have an argument-independent policy
# outcome.  The authenticated Streamable HTTP boundary may enforce them by
# name before FastMCP/Pydantic coerces caller arguments.  Keeping this allowlist
# next to the canonical routing table prevents the transport from inventing a
# second routing policy or exposing a generic validation bypass.
PREVALIDATION_ENFORCEMENT_TOOLS = frozenset(
    {
        "call_service",
        "delete_automation",
        "reload_domain",
        "upsert_automation",
    }
)


def requires_prevalidation_enforcement(tool_name: object) -> bool:
    return isinstance(tool_name, str) and tool_name in PREVALIDATION_ENFORCEMENT_TOOLS


ANALYTICAL_PROVIDER_POLICIES = {
    "dashboard_integrity_analysis": {
        "policy_id": "dashboard-integrity-v1", "access": "read", "orchestrator": "engineering",
        "scope": "one exact dashboard plus native states and entity registry; bounded frozen projection",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "capture_automation_baseline": {
        "policy_id": "loaded_automation_entities-v1", "access": "read", "orchestrator": "engineering",
        "scope": "bounded loaded-automation inventory and exact configuration hashes; stored caller-bound export",
        "writes_allowed": "engineering_local_evidence_only", "fallback_policy": "none",
    },
    "capture_automation_trace": {
        "policy_id": "automation-trace-snapshot-v1", "access": "read", "orchestrator": "engineering",
        "scope": "trace/list and trace/get for one automation (domain automation only); sanitized before an Engineering-local store",
        "writes_allowed": "engineering_local_evidence_only", "fallback_policy": "none",
    },
    "get_integration_inspection": {
        "policy_id": "alarmo_allowlist_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one verified Alarmo area/master using fixed native reads and sanitized frozen pagination",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_backup_inventory": {
        "policy_id": "backup_inventory_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "Core backup/config/info and backup/info only; bounded allowlisted projection",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_recorder_settings": {
        "policy_id": "recorder_settings_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "admitted YAML reader at fixed recorder/homeassistant paths, recorder/info and up to 50 recorder/entity_options/get; db_url withheld",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_script_traces": {
        "policy_id": "script_trace_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one exact script key; trace/list domain script only; shared sanitizer before normalization; admitted core.script_trace_read only",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_script_trace": {
        "policy_id": "script_trace_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one exact script key and run id; trace/get domain script only; shared sanitizer before output; admitted core.script_trace_read only",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_marketplace_inventory": {
        "policy_id": "marketplace_inventory_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "constant marketplace/repositories/list; installed repositories only; bounded store, fixed projection, shared sanitizer, Engineering-side paging; admitted core.marketplace_read only",
        "writes_allowed": "none",
        "fallback_policy": "hacs/repositories/list on the same connection only when the Marketplace reply error.code is exactly unknown_command",
    },
    "get_security_metadata": {
        "policy_id": "security_metadata_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "constant reads of auth/current_user, config/auth/list, http/config, get_config, homeassistant/expose_new_entities/get (KNOWN_ASSISTANTS), assist_pipeline/pipeline/list, conversation/agent/list and get_panels, each at most once; positive privacy projection, shared sanitizer, fixed byte cap; no Supervisor request; admitted core.security_metadata_read only",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_thread_matter_topology": {
        "policy_id": "thread_matter_topology_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "constant thread/list_datasets and matter/network_topology refresh=false; at most 2 commands on one connection; opaque per-response identifiers; credential-bearing sections refused whole; shared sanitizer; admitted core.thread_matter_topology_read only",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_history_slices": {
        "policy_id": "history_slices_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "fixed GET /api/history/period reads per slice window (one entity, Engineering-built absolute bounds, minimal_response, no_attributes, significant_changes_only=1, one attempt each, 1 MiB body), plus, on each page until slice 0 is checked, one read of the state at the window start ([start, start + 1 us)) and at most one re-read of slice 0 when the two disagree, under the tool's core.basic_rest_read lease; reader-side sanitizer; bounded offset paging; one running and three waiting reads per caller, two running globally, 10 s wait",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_statistics": {
        "policy_id": "statistics_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "the fixed Core WebSocket reads recorder/get_statistics_metadata (the requested 1-8 ids), recorder/statistics_during_period (one id per command, Engineering-built UTC bounds, at most 8 commands) and recorder/list_statistic_ids (no arguments) under the tool's core.basic_websocket_read lease; one attempt, 1 MiB reply bound; at most 10,000 planned rows; shared sanitizer; PC-1 cursor paging; read slots shared with get_state_runs, separate from the history slices",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_state_runs": {
        "policy_id": "state_runs_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one entity over at most 92 days: the get_history_slices GET /api/history/period request form per slice (7 days, halved to 1 hour only on the bare single-read refusal while the lease and route generation are unchanged; the first slice from 1 ms before the window start, after one read of the state at the window start itself ([start, start + 1 us)) and read once more from 1 microsecond earlier only when the two disagree, a later slice from at least 1 ms before its lower bound, earlier by 1 microsecond per previous-slice row at that instant) under the tool's core.basic_rest_read lease, or over at most 416 days the get_statistics recorder/get_statistics_metadata and hourly recorder/statistics_during_period commands under its core.basic_websocket_read lease; at most 24 Core reads, one attempt each; reduced on the server to run times and durations; read slots shared with get_statistics, separate from the history slices",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_automation_run_counts": {
        "policy_id": "automation_run_counts_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/logbook for 1-10 automation entities per request, bisected on a logbook limit within 8 GETs and 60 s (named) or 32 GETs and 120 s (all mode, after one GET /api/states, at most 200 automations); the logbook slot is held for the call; counts and times only",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "ha_search": {
        "policy_id": "native_search_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "the fixed Core reads in search.core_contracts.READS only (states; area, floor, label, entity and device registries; entity registry entries; search/related; input_* lists; the dashboard list and storage dashboard configurations, under core.dashboard_configuration_read when dashboards are searched, a YAML dashboard never read and a configuration scored, then dropped) under the request's Core lease; automation and script bodies from the read-only configuration mount as saved (search.core_contracts.CONFIG_FILES: configuration.yaml and its includes, packages and blueprints, secrets.yaml never opened, !secret and !env_var never resolved), no Core lease; flow-helper matches only through fixed internal ha_search sub-call pages on the 9.2.0 Row 25 route, never listed or aliased; bounded reply",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_unregistered_entities": {
        "policy_id": "unregistered_entities_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states, config/entity_registry/list, entity/source and up to 500 search/related; bounded projection",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_configuration_definitions": {
        "policy_id": "configuration_definitions_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "admitted YAML reader at fixed definition paths, GET /api/states and /api/config, entity registry, entity/source, config_entries/get for closed domains and manifest/get ha_mcp_tools; db_url and secrets withheld",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_helper_settings": {
        "policy_id": "helper_settings_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config/entity_registry/list and the selected input_*/list, timer/list and counter/list collection reads in search.core_contracts.READS only, under the request's Core lease; allowlist projection, input_text initial as presence and length only, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_scenes": {
        "policy_id": "scene_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states (scene rows) and config/entity_registry/list in search.core_contracts.READS only, under the request's Core lease; allowlist projection without state, context or scene body, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_labels": {
        "policy_id": "label_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config/label_registry/list (label_rows in search.core_contracts.READS) only, under the request's Core lease; allowlist projection, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_categories": {
        "policy_id": "category_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config/category_registry/list with one closed-pattern scope (category_rows in search.core_contracts.READS) only, under the request's Core lease; allowlist projection, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_groups": {
        "policy_id": "group_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states (group rows; state_rows in search.core_contracts.READS) only, under the request's Core lease; allowlist projection, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_helpers": {
        "policy_id": "helper_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one <type>/list storage collection (closed type set, no person) and config/entity_registry/list in search.core_contracts.READS only, under the request's Core lease; id and name projection without stored settings, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_dashboard_resources": {
        "policy_id": "dashboard_resource_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "lovelace/resources and lovelace/info in search.core_contracts.READS only, under the request's Core lease; id, type and stripped URL projection (no query, fragment or user information), shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_assistant_exposure": {
        "policy_id": "assistant_exposure_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config/entity_registry/get_entries for one strict entity id, homeassistant/expose_entity/list (admin-only) only when the entity has no registry entry, and states and the area, floor, label and device registries once, in search.core_contracts.READS only, under the request's Core lease; the known assistants' should_expose booleans, name, state, area, floor and labels only; shared sanitizer",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_assistant_exposure": {
        "policy_id": "assistant_exposure_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config/entity_registry/list and homeassistant/expose_entity/list (admin-only) once per call, config/entity_registry/get_entries for the page's registered entities only, and states and the area, floor, label and device registries once, in search.core_contracts.READS only, under the request's Core lease; the known assistants' should_expose booleans, name, state, area, floor and labels only; shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_zones": {
        "policy_id": "zone_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states (zone rows) and config/entity_registry/list in search.core_contracts.READS only, under the request's Core lease; latitude, longitude and person and device tracker ids returned (first 1000 each, HAMCP-599, marked personal_data), zone state never read, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_todo_lists": {
        "policy_id": "todo_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states (todo rows) and todo/item/list for the page's lists in search.core_contracts.READS only, under the request's Core lease; the list's open item count, item counts by status and up to 15 items' summary, status, due date and description (HAMCP-599) with each item's uid and completed time (HAMCP-679), shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_config_entries": {
        "policy_id": "config_entry_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config_entries/get and logger/log_info in search.core_contracts.READS, plus config_entries/subentries/list for include_subentries with one entry_id (admin token), under the request's Core lease; every entry's state, reason and log level, no entry data, options or unique_id, no subentry data or unique_id, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_repairs": {
        "policy_id": "repair_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "repairs/list_issues in search.core_contracts.READS only, under the request's Core lease; active issues, dismissed ones on request, no translation placeholders or learn-more URL, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_dead_entities": {
        "policy_id": "dead_entity_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states and config/entity_registry/list in search.core_contracts.READS only, under the request's Core lease; stale-restored states and orphaned registry rows with a since time, state values and attributes never read out, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_config_flows": {
        "policy_id": "config_flow_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "config_entries/flow/progress in search.core_contracts.READS only (admin only in Core: a non-admin token is refused), under the request's Core lease; each in-progress flow's id, integration, source and step, no context, title placeholders or discovery details, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_persons": {
        "policy_id": "person_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "person/list in search.core_contracts.READS only, under the request's Core lease; each person's name, source, device tracker ids and whether a user and a picture are set, the linked user id and the picture path never read out, shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "list_themes": {
        "policy_id": "theme_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "frontend/get_themes in search.core_contracts.READS only, under the request's Core lease; each theme's name and the default theme names, no CSS variable name or value read out, shared sanitizer, PC-1 cursor paging; an empty set without default_dark_theme is partial (themes_not_loaded)",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_todo_items": {
        "policy_id": "todo_item_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "todo/item/list for one todo.* entity id in search.core_contracts.READS only, under the request's Core lease; each item's summary, status, due date, description, uid and completed time (HAMCP-679), shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_calendar_events": {
        "policy_id": "calendar_event_list_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one GET of /api/calendars/<calendar entity id> with start and end query values in search.core_contracts.READS only, under the request's Core lease; each event's summary, start, end, all-day flag, description, location, recurring flag, uid, rrule, recurrence_id and status (HAMCP-678), shared sanitizer, PC-1 cursor paging",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_scene_config": {
        "policy_id": "scene_config_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one GET of /api/config/scene/config/<id> in search.core_contracts.READS only (admin only in Core: a non-admin token is refused), under the request's Core lease; the stored name, icon, member entity states and metadata for one id matching the scene id grammar, shared sanitizer; the route's POST and DELETE stay with their governed gateways and are not reachable from this read",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_system_health": {
        "policy_id": "system_health_read_v2", "access": "read", "orchestrator": "engineering",
        "scope": "one bounded system_health/info subscription (search.core_contracts.READS, clients/websocket.py read_system_health: capped time, frames and bytes, always closed) under the request's Core lease; SYSTEM_HEALTH_KEYS values only, typed values reduced to pending, failed or ok, other domains by name only, shared sanitizer; with include_radios=true only (HAMCP-747), thread/list_datasets, otbr/info and one thread/discover_routers mDNS browse window (clients/websocket.py read_thread_routers: 4 s, 1.5 s quiet, 64 routers, 256 frames, 64 KiB per frame, 1 MiB in all, always closed), admin only in Core, LAN identifiers as per-response x<k>/b<k> references, active_dataset_tlvs, url, instance names, addresses and host names never copied; radio=matter adds one matter/network_topology read with refresh false (clients/websocket.py read_matter_topology: own connection, 8 MiB frame, 30 s, always closed) and, with detail=nodes only (HAMCP-601), matter/node_diagnostics for the nodes of one page, at most radio_health.MATTER_PAGE_NODES; radio=zwave or radio=zigbee adds one config_entries/get read, sent once for both (HAMCP-675), then zwave_js/network_status for one loaded zwave_js entry (read_zwave_network_status: own connection, 4 MiB frame, 30 s; an entry id not found sends nothing) or zha/devices (read_zha_devices: own connection, 8 MiB frame, 30 s); matter/network_topology, zwave_js/network_status and zha/devices admin only in Core; every radio command is named here (HAMCP-800)",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_overview": {
        "policy_id": "overview_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/states, get_config, config/area_registry/list, config/entity_registry/list, config/device_registry/list and repairs/list_issues in search.core_contracts.READS only, under the request's Core lease; Core version, counts, repair issue fields, update entity ids and the location name, time zone and language (HAMCP-599); no coordinate, base URL, entity name, state text or attribute; shared sanitizer",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "get_script_config": {
        "policy_id": "script_config_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /api/config/script/config/<key>, then script/config for script.<key> only when nothing is stored (404); config/entity_registry/get_entries for that one entity id under the tool's own Core lease (storage key and category only); config hash only over a stored body the reply does not redact",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "ha_config_get_yaml": {
        "policy_id": "yaml_config_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "one dotted mapping-key path of the read-only configuration mount's configuration.yaml, with includes and packages followed inside the mount as Home Assistant loads them; !secret and !env_var named and never resolved, secrets.yaml never opened; shared redaction; no Home Assistant call and no upstream dispatch (HAMCP-642)",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "ha_get_skill_guide": {
        "policy_id": "skill_guide_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "the digest-pinned best-practices skill library shipped inside Engineering (skill list, file list or one shipped file by exact name); no path is built from an argument; no Home Assistant call, network read or upstream dispatch (HAMCP-640, D28)",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "ha_get_app": {
        "policy_id": "installed_app_inventory_read_v1", "access": "read", "orchestrator": "engineering",
        "scope": "GET /addons only, with the add-on's Supervisor token; GET /addons/<slug>/stats for at most 32 started add-ons on the returned page, at most 4 in flight; positive field allowlist; options are read only with include_options for one named slug at offset 0 (GET /addons/self/info and GET /addons/<slug>/info once each; Engineering's own add-on and add-ons whose logs are withheld are refused first; only classified values are shown, password-format and unclassified values are withheld by path); no store reload, no Core call and no upstream dispatch (HAMCP-809)",
        "writes_allowed": "none", "fallback_policy": "none",
    },
    "automation_reliability_analysis": {
        "policy_id": "single_automation_reliability_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "one automation plus bounded configuration, trace, entity, registry, blueprint, and sanitized System Log evidence",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
    "automation_reliability_batch_analysis": {
        "policy_id": "bounded_automation_set_reliability_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "at most 20 explicit automation IDs, each under single_automation_reliability_read bounds, within one 45 second budget",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
    "change_impact_analysis": {
        "policy_id": "single_entity_change_impact_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "one entity, one proposed rename/remove/disable operation, the shared dependency index, and bounded supporting evidence",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
    "configuration_integrity_analysis": {
        "policy_id": "global_configuration_integrity_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "bounded global state, entity-registry, dependency-index, source-coverage, and sanitized evidence inventories",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
    "incident_correlation": {
        "policy_id": "bounded_incident_correlation_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "one focus entity, one automation, or both with bounded trace, state, history, logbook, System Log, dependency, integrity, and reliability evidence",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
    "handoff_generation": {
        "policy_id": "bounded_handoff_generation_read",
        "access": "read",
        "orchestrator": "engineering",
        "scope": "one bounded system-status, focused-review, incident, or change handoff from internal read-only evidence services",
        "writes_allowed": "none",
        "fallback_policy": "none",
    },
}

# Canonical tools in this allowlist may execute their existing direct-HA
# implementation. Capability classification alone is intentionally insufficient:
# direct access is a tool-specific exception that must be reviewed explicitly.
DIRECT_HA_TOOL_EXCEPTIONS = frozenset(
    {
        "render_template",
        "list_automation_traces",
        "get_automation_trace",
        "get_blueprint",
        "check_config",
        "get_history",
        "get_logbook",
        "get_error_log",
        "list_automations",
        "get_automation_config",
        "list_devices",
        "list_entity_registry",
        "list_blueprints",
        "get_entity",
        "search_entities",
        "list_areas",
        "search_services",
        "list_services",
    }
)

DIRECT_HA_READ_POLICIES = {
    "render_template": {
        "policy_id": "bounded_template_render_read",
        "capability": ProviderCapability.TEMPLATE_RENDER.value,
        "access": "read",
        "justification": "Template validation requires bounded server-side rendering without persisting configuration, plus a bounded WebSocket listener read that is always unsubscribed.",
    },
    "list_automation_traces": {
        "policy_id": "bounded_automation_trace_list_read",
        "capability": ProviderCapability.AUTOMATION_TRACE.value,
        "access": "read",
        "justification": "Retained automation trace headers require the read-only trace WebSocket API.",
    },
    "get_automation_trace": {
        "policy_id": "bounded_automation_trace_read",
        "capability": ProviderCapability.AUTOMATION_TRACE.value,
        "access": "read",
        "justification": "One retained automation trace requires the read-only trace WebSocket API.",
    },
    "get_blueprint": {
        "policy_id": "bounded_blueprint_source_read",
        "capability": ProviderCapability.BLUEPRINT_SOURCE.value,
        "access": "read",
        "justification": "Exact blueprint evidence requires bounded read-only access to the mounted blueprint source.",
    },
    "check_config": {
        "policy_id": "configuration_validation_read",
        "capability": ProviderCapability.CONFIG_VALIDATION.value,
        "access": "read",
        "justification": "Home Assistant configuration validation performs no configuration mutation.",
    },
    "get_history": {
        "policy_id": "bounded_entity_history_read",
        "capability": ProviderCapability.HISTORY_READ.value,
        "access": "read",
        "justification": "Bounded exact entity history requires the Home Assistant history API; its statistics source reads the recorder's long-term statistics only while the native get_statistics policy admits them.",
    },
    "get_logbook": {
        "policy_id": "bounded_logbook_read",
        "capability": ProviderCapability.LOGBOOK_READ.value,
        "access": "read",
        "justification": "Bounded logbook evidence requires the Home Assistant logbook API.",
    },
    "get_error_log": {
        "policy_id": "structured_system_log_read",
        "capability": ProviderCapability.ERROR_LOG_READ.value,
        "access": "read",
        "justification": "Recent Core warnings and errors require the admin-only System Log WebSocket API.",
    },
    "get_entity": {
        "policy_id": "exact_entity_state_read",
        "capability": ProviderCapability.CURRENT_ENTITY_STATE.value,
        "access": "read",
        "justification": "Exact state and attributes require entity-ID REST lookup; one read-only GET /config supplies Home Assistant's time zone for the local-time copies.",
    },
    "search_entities": {
        "policy_id": "bounded_entity_state_search",
        "capability": ProviderCapability.BROAD_ENTITY_SEARCH.value,
        "access": "read",
        "justification": "Bounded entity discovery reads one read-only Home Assistant state inventory; no reviewed delegated provider supplies this search.",
    },
    "list_automations": {
        "policy_id": "bounded_automation_inventory_read",
        "capability": ProviderCapability.AUTOMATION_LIST.value,
        "access": "read",
        "justification": "Automation discovery requires bounded read-only state and configuration inventory access.",
    },
    "get_automation_config": {
        "policy_id": "exact_automation_config_read",
        "capability": ProviderCapability.AUTOMATION_CONFIG.value,
        "access": "read",
        "justification": "Exact automation configuration requires the read-only automation config endpoint, or for an automation entity_id the read-only automation/config WebSocket command followed by that endpoint for the id it returns.",
    },
    "list_devices": {
        "policy_id": "bounded_device_registry_read",
        "capability": ProviderCapability.DEVICE_REGISTRY_READ.value,
        "access": "read",
        "justification": "Device relationships require bounded read-only device-registry enumeration; an exact lookup that opts in (include_matter_diagnostics=true) adds one bounded read-only matter/node_diagnostics WebSocket read for that Matter node.",
    },
    "list_entity_registry": {
        "policy_id": "bounded_entity_registry_read",
        "capability": ProviderCapability.ENTITY_REGISTRY_READ.value,
        "access": "read",
        "justification": "Exact registry metadata requires bounded read-only entity-registry enumeration.",
    },
    "list_blueprints": {
        "policy_id": "bounded_blueprint_inventory_read",
        "capability": ProviderCapability.BLUEPRINT_LIST.value,
        "access": "read",
        "justification": "Blueprint discovery requires bounded read-only blueprint inventory access.",
    },
    "list_areas": {
        "policy_id": "complete_area_registry_read",
        "capability": ProviderCapability.AREA_LOOKUP.value,
        "access": "read",
        "justification": "Complete area enumeration requires the area-registry WebSocket API.",
    },
    "search_services": {
        "policy_id": "bounded_service_catalog_search",
        "capability": ProviderCapability.SERVICE_DISCOVERY.value,
        "access": "read",
        "justification": "Service discovery requires a bounded read of the service catalog.",
    },
    "list_services": {
        "policy_id": "bounded_service_schema_read",
        "capability": ProviderCapability.SERVICE_DISCOVERY.value,
        "access": "read",
        "justification": "Full service schemas require a bounded read of the service catalog and two read-only Core reads for translations.",
    },
}


def direct_ha_exception_for_tool(tool_name: str, *, access: str = "read") -> bool:
    """Return whether a canonical tool has an explicit matching direct-HA policy."""
    if tool_name not in DIRECT_HA_TOOL_EXCEPTIONS:
        return False
    policy = DIRECT_HA_READ_POLICIES.get(tool_name)
    capability = TOOL_CAPABILITY_POLICY.get(tool_name)
    return bool(
        policy
        and capability
        and policy["access"] == access
        and policy["capability"] == capability.value
    )


def direct_ha_policy_for_tool(tool_name: str) -> dict[str, str] | None:
    """Return safe public metadata for an explicit direct-read policy."""

    policy = DIRECT_HA_READ_POLICIES.get(tool_name)
    return dict(policy) if policy else None


def core_log_policy_allows_read() -> bool:
    """Dedicated native contract; no general Supervisor forwarding capability."""
    decision = routing_for_tool("get_core_log_history")
    return (
        decision.capability == ProviderCapability.CORE_LOG_HISTORY
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "supervisor_core_logs"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def history_slices_policy_allows_read() -> bool:
    """HAMCP-131/511: the native Core history read only; no delegated route or fallback."""
    decision = routing_for_tool("get_history_slices")
    return (
        decision.capability == ProviderCapability.HISTORY_SLICES
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def statistics_policy_allows_read() -> bool:
    """HAMCP-547: the native Core recorder statistics reads only; no delegated route or fallback."""
    decision = routing_for_tool("get_statistics")
    return (
        decision.capability == ProviderCapability.HISTORY_SLICES
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def state_runs_policy_allows_read() -> bool:
    """HAMCP-547: the native history and statistics reads only; no delegated route or fallback."""
    decision = routing_for_tool("get_state_runs")
    return (
        decision.capability == ProviderCapability.HISTORY_SLICES
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def automation_run_counts_policy_allows_read() -> bool:
    """HAMCP-476: the native logbook and states reads only; no fallback."""
    decision = routing_for_tool("get_automation_run_counts")
    return (
        decision.capability == ProviderCapability.AUTOMATION_RUN_COUNTS
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def native_search_policy_allows_read() -> bool:
    """HAMCP-501: native ha_search reads and its internal sub-call pages only; no fallback."""
    decision = routing_for_tool("ha_search")
    return (
        decision.capability == ProviderCapability.NATIVE_SEARCH
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def helper_settings_policy_allows_read() -> bool:
    """HAMCP-519: fixed Core helper collection and registry reads only; no fallback."""
    decision = routing_for_tool("get_helper_settings")
    return (
        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


NATIVE_LIST_TOOLS = frozenset({"list_scenes", "list_labels", "list_categories", "list_groups", "list_helpers",
                               "list_dashboard_resources", "get_assistant_exposure", "list_assistant_exposure",
                               "list_zones", "list_todo_lists", "get_system_health", "get_overview",
                               "list_config_entries", "list_repairs", "list_dead_entities",
                               "list_config_flows", "list_persons", "list_themes", "get_todo_items", "get_scene_config",
                               "get_calendar_events"})


def native_list_policy_allows_read(tool: str) -> bool:
    """HAMCP-445/591: a native list reads its fixed Core rows only; no fallback."""
    if tool not in NATIVE_LIST_TOOLS:
        return False
    decision = routing_for_tool(tool)
    return (
        decision.capability == ProviderCapability.CONFIGURATION_DEFINITIONS
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "engineering"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def incident_logs_policy_allows_read() -> bool:
    """HAMCP-131: fixed Supervisor journal reads only; no forwarding or fallback."""
    decision = routing_for_tool("get_incident_logs")
    return (
        decision.capability == ProviderCapability.INCIDENT_LOGS
        and decision.route == CapabilityRoute.ENGINEERING_NATIVE
        and decision.preferred_provider == "supervisor_incident_logs"
        and not decision.fallback_providers
        and not decision.explicit_direct_fallback_allowed
    )


def routing_for_tool(tool_name: str, policy: RoutingPolicy | None = None) -> RoutingDecision:
    capability = TOOL_CAPABILITY_POLICY.get(tool_name, ProviderCapability.UNSUPPORTED_EXPERIMENTAL)
    return (policy or RoutingPolicy()).resolve(capability)


class EvidenceRouter:
    def __init__(self, providers: list[EngineeringEvidenceProvider], policy: RoutingPolicy | None = None):
        self.providers = {provider.provider_id: provider for provider in providers}
        self.policy = policy or RoutingPolicy()

    async def fetch(self, request: EvidenceRequest) -> ProviderResult:
        decision = self.policy.resolve(request.capability)
        if decision.route in {CapabilityRoute.PROHIBITED, CapabilityRoute.UNSUPPORTED}:
            if decision.route == CapabilityRoute.PROHIBITED and request.allow_direct_fallback:
                METRICS.record_prohibited_fallback()
            return _policy_failure(request, decision.route)
        primary = await self._attempt(decision.preferred_provider, request)
        if primary.succeeded:
            return primary
        if not decision.fallback_providers:
            return primary
        if not decision.explicit_direct_fallback_allowed or not request.allow_direct_fallback:
            METRICS.record_prohibited_fallback()
            return primary
        for provider_id in decision.fallback_providers:
            METRICS.record_fallback_attempt()
            result = await self._attempt(provider_id, request)
            result = replace(result, fallback_occurred=True)
            if result.succeeded:
                METRICS.record_fallback_success()
                return result
            primary.warnings.append(f"Explicit fallback provider {provider_id} failed.")
        return primary

    async def _attempt(self, provider_id: str | None, request: EvidenceRequest) -> ProviderResult:
        provider = self.providers.get(provider_id) if provider_id else None
        dispatched = bool(provider and getattr(provider, "available", True))
        if not dispatched:
            result = ProviderResult(
                provider_id=provider_id or "none",
                capability=request.capability,
                completeness=ProviderCompleteness.UNAVAILABLE,
                failure=ProviderError(ProviderFailureCategory.UNAVAILABLE, "The selected provider is unavailable."),
                coverage=ProviderCoverage(1, 0, (provider_id or "none",)),
            )
        else:
            try:
                result = await provider.fetch(request)
            except (asyncio.TimeoutError, TimeoutError):
                result = ProviderResult(
                    provider_id=provider_id,
                    capability=request.capability,
                    completeness=ProviderCompleteness.FAILED,
                    failure=ProviderError(
                        ProviderFailureCategory.TIMEOUT,
                        "The selected provider timed out.",
                        True,
                    ),
                    coverage=ProviderCoverage(1, 0, (provider_id,)),
                )
            except Exception:
                result = ProviderResult(
                    provider_id=provider_id,
                    capability=request.capability,
                    completeness=ProviderCompleteness.FAILED,
                    failure=ProviderError(
                        ProviderFailureCategory.UPSTREAM_ERROR,
                        "The selected provider failed.",
                        True,
                    ),
                    coverage=ProviderCoverage(1, 0, (provider_id,)),
                )
        evidence_limit = max(1, min(request.max_evidence, 100))
        if len(result.evidence) > evidence_limit:
            result.evidence = result.evidence[:evidence_limit]
            result.completeness = ProviderCompleteness.PARTIAL
            result.warnings = [
                *result.warnings[:19],
                "Evidence was truncated; request a bounded drill-down.",
            ]
            METRICS.record_evidence_truncation()
        METRICS.record_provider_result(
            result.provider_id,
            result.completeness.value,
            dispatched=dispatched,
        )
        return result


def _policy_failure(request: EvidenceRequest, route: CapabilityRoute) -> ProviderResult:
    prohibited = route == CapabilityRoute.PROHIBITED
    return ProviderResult(
        provider_id="policy",
        capability=request.capability,
        completeness=ProviderCompleteness.FAILED,
        warnings=["Capability routing was denied by policy."],
        failure=ProviderError(
            ProviderFailureCategory.PROHIBITED if prohibited else ProviderFailureCategory.UNSUPPORTED,
            "The requested capability is prohibited." if prohibited else "The requested capability is unsupported.",
        ),
        coverage=ProviderCoverage(1, 0, ("policy",)),
    )
