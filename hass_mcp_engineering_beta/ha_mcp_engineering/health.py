"""Safe runtime state exposed by the beta-native health tool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .approval_identity import approval_identity_health
from .observability import METRICS
from .request_context import request_id_replacement_count
from .sanitization import marker_collision_health
from .capabilities import (
    BETA_NATIVE_CAPABILITIES,
    CAPABILITIES,
    delegated_tool_status,
    delegated_tools_admitted,
    dynamic_upstream_capabilities,
)
from .version import SERVER_ID, SERVER_NAME, SERVER_VERSION


@dataclass
class HealthRegistry:
    settings: Any = None
    audit: Any = None
    gateway: Any = None
    configuration_valid: bool = False
    governance: Any = None
    dependency: Any = None
    reliability: Any = None
    impact: Any = None
    integrity: Any = None
    incident: Any = None
    handoff: Any = None
    upstream_dashboard: Any = None
    upstream_read_gateway: Any = None
    core_readmission: Any = None
    fan_operations: Any = None
    power_operations: Any = None
    helper_value_operations: Any = None
    device_configuration_operations: Any = None

    def configure(
        self,
        settings,
        audit,
        gateway,
        governance=None,
        dependency=None,
        reliability=None,
        impact=None,
        integrity=None,
        incident=None,
        handoff=None,
        upstream_dashboard=None,
        upstream_read_gateway=None,
        core_readmission=None,
        fan_operations=None,
        power_operations=None,
        helper_value_operations=None,
        device_configuration_operations=None,
    ) -> None:
        self.settings = settings
        self.audit = audit
        self.gateway = gateway
        self.configuration_valid = True
        self.governance = governance
        self.dependency = dependency
        self.reliability = reliability
        self.impact = impact
        self.integrity = integrity
        self.incident = incident
        self.handoff = handoff
        self.upstream_dashboard = upstream_dashboard
        self.upstream_read_gateway = upstream_read_gateway
        self.core_readmission = core_readmission
        self.fan_operations = fan_operations
        self.power_operations = power_operations
        self.helper_value_operations = helper_value_operations
        self.device_configuration_operations = device_configuration_operations

    async def async_snapshot(
        self, ha_connection: dict[str, Any], *, deep_storage_audit: bool = False
    ) -> dict[str, Any]:
        governance = (
            await self.governance.async_health_summary(
                home_assistant_status=ha_connection.get(
                    "rest_status", ha_connection.get("status")
                ),
                home_assistant_websocket_status=ha_connection.get("websocket_status"),
                **({"deep_storage_audit": True} if deep_storage_audit else {}),
            )
            if self.governance else {"enabled": False, "storage": {"configured": False}}
        )
        # Assemble live authority/provider fields after yielding for history.
        return self.snapshot(ha_connection, governance_summary=governance)

    def snapshot(
        self, ha_connection: dict[str, Any],
        *, governance_summary: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        metrics = METRICS.snapshot()
        upstream_read_gateway = (
            self.upstream_read_gateway.health_projection()
            if self.upstream_read_gateway
            else {
                "configured": False,
                "initialized": False,
                "generic_delegation_available": False,
                "dynamically_exposed_count": 0,
                "writes_allowed": False,
                "direct_ha_fallback_allowed": False,
            }
        )
        return {
            "server": {"id": SERVER_ID, "name": SERVER_NAME, "version": SERVER_VERSION},
            "runtime": "home_assistant_addon" if self.settings and self.settings.ha_url == "http://supervisor/core" else "standalone",
            "uptime_seconds": metrics["uptime_seconds"],
            "home_assistant": ha_connection,
            "ordinary_fan": (self.fan_operations.health() if self.fan_operations else {"configured": False}),
            "ordinary_power": (self.power_operations.health() if self.power_operations else {"configured": False}),
            "ordinary_helper_value": (self.helper_value_operations.health() if self.helper_value_operations else {"configured": False}),
            "ordinary_device_configuration": (self.device_configuration_operations.health() if self.device_configuration_operations else {"configured": False}),
            "latency": {
                "mcp_operations": metrics["mcp_operation_latency"],
                "tools": metrics["tool_latency"],
                "home_assistant": metrics["home_assistant_latency"],
            },
            "transport": {
                "completed_request_count": metrics["transport_request_count"],
                "session_lifetime_in_latency": False,
            },
            "mcp_operation_count": metrics["mcp_operation_count"],
            "mcp_operation_methods": metrics["mcp_operation_methods"],
            "registered_tool_count": (
                len(CAPABILITIES)
                + len(BETA_NATIVE_CAPABILITIES)
                + len(dynamic_upstream_capabilities())
            ),
            "engineering_registered_tool_count": (
                len(CAPABILITIES) + len(BETA_NATIVE_CAPABILITIES)
            ),
            "dynamic_upstream_tool_count": len(dynamic_upstream_capabilities()),
            "audit": self.audit.state() if self.audit else {"enabled": False, "configured": False},
            # HAMCP-205: refused Ingress approval attempts (no identity, not an
            # administrator, role lookup failed) since process start. Counts only.
            "approval_identity": approval_identity_health(),
            "logging": {
                "structured": True,
                "level": self.settings.log_level if self.settings else "unknown",
                "redaction_filter": True,
            },
            # HAMCP-191 D3: how often look-alike marker text was replaced or
            # blocked a governed path, since process start. Counts only.
            # HAMCP-191 H4: inbound request IDs replaced after failing the
            # strict scan (a count; the rejected values are never kept).
            "sanitization": {
                "strict_marker_mode": True,
                **marker_collision_health(),
                "request_id_replacements": request_id_replacement_count(),
            },
            "recent_error_counts": metrics["recent_error_counts"],
            "domain_outcome_counts": metrics["domain_outcome_counts"],
            "provider_routing": {
                **metrics["provider_routing"],
                # HAMCP-414: reported from the current delegated-read
                # admission, not a fixed value.
                "standard_ha_mcp_delegation": (
                    "available" if delegated_tools_admitted() else "unavailable"
                ),
                "direct_fallback_requires_explicit_policy": True,
                "approved_direct_read_tools": [
                    "search_entities",
                    "get_entity",
                    "list_areas",
                    "search_services",
                    "list_services",
                ],
                "standard_ha_mcp_exact_mapping_count": 0,
            },
            "upstream_dashboard": (
                self.upstream_dashboard.health_snapshot()
                if self.upstream_dashboard
                else {
                    "configured": False,
                    "credential_present": False,
                    "reachable": False,
                    "capability_status": "unconfigured",
                    "trust_mode": None,
                    "trust_profile": None,
                    "reviewed_contract_match": False,
                    "expected_input_schema_fingerprint": None,
                    "observed_input_schema_fingerprint": None,
                    "input_schema_match": False,
                    "expected_reviewed_security_contract_fingerprint": None,
                    "observed_reviewed_security_contract_fingerprint": None,
                    "reviewed_security_contract_match": False,
                    "expected_fixture_runtime_descriptor_fingerprint": None,
                    "expected_published_runtime_descriptor_fingerprint": None,
                    "observed_runtime_descriptor_fingerprint": None,
                    "runtime_descriptor_match": False,
                    "published_runtime_descriptor_match": False,
                    "runtime_descriptor_drift": "not_observed",
                    "argument_constraints_active": True,
                    "screenshots_allowed": False,
                    "preference_writes_allowed": False,
                    "writes_allowed": False,
                }
            ),
            "upstream_read_gateway": upstream_read_gateway,
            "delegated_tools": delegated_tool_status(upstream_read_gateway),
            "home_assistant_core_authority": (
                self.core_readmission.health_projection()
                if self.core_readmission
                else {
                    "configured": False,
                    "initialized": False,
                    "observed_core_version": None,
                    "identity_agreement": False,
                    "fallback_count": 0,
                }
            ),
            "dependency_analysis": {
                **metrics["dependency_analysis"],
                "index": self.dependency.health() if self.dependency else {"configured": False},
            },
            "automation_reliability_analysis": {
                **metrics["automation_reliability_analysis"],
                "runtime": self.reliability.health() if self.reliability else {"configured": False},
            },
            "change_impact_analysis": {
                **metrics["change_impact_analysis"],
                "runtime": self.impact.health()
                if self.impact
                else {"configured": False},
            },
            "configuration_integrity_analysis": {
                **metrics["configuration_integrity_analysis"],
                "runtime": self.integrity.health()
                if self.integrity
                else {"configured": False},
            },
            "incident_correlation": {
                **metrics["incident_correlation"],
                "runtime": self.incident.health()
                if self.incident
                else {"configured": False},
            },
            "handoff_generation": {
                **metrics["handoff_generation"],
                "runtime": self.handoff.health()
                if self.handoff
                else {"configured": False},
            },
            "rate_limiter": self.gateway.rate_limiter_state() if self.gateway else {"configured": False},
            "redaction": {"enabled": bool(self.settings and self.settings.redaction_enabled)},
            "configuration": {"valid": self.configuration_valid},
            "tool_call_count": metrics["tool_call_count"],
            "retry_count": metrics["retry_count"],
            "timeout_count": metrics["timeout_count"],
            "governance": (
                governance_summary if governance_summary is not None else
                self.governance.health_summary(
                    home_assistant_status=ha_connection.get(
                        "rest_status", ha_connection.get("status")
                    ),
                    home_assistant_websocket_status=(
                        ha_connection.get("websocket_status")
                    ),
                )
                if self.governance
                else {"enabled": False, "storage": {"configured": False}}
            ),
        }


# HAMCP-753: the paths ``get_server_health(detail="compact")`` keeps. True keeps
# the whole value; a nested dict keeps only the keys it names.
COMPACT_HEALTH_PATHS: dict[str, Any] = {
    "server": True,
    "runtime": True,
    "uptime_seconds": True,
    "home_assistant": True,
    "configuration": True,
    "home_assistant_core_authority": {
        key: True
        for key in (
            "disposition", "configured", "initialized", "identity_agreement",
            "observed_core_version", "current_generation", "compatible_count",
            "held_count", "quarantined_count", "unavailable_count",
            "withheld_count", "projection_degraded", "projection_reason_code",
            "recovery",
        )
    },
    "provider_routing": {"standard_ha_mcp_delegation": True},
    "recent_error_counts": True,
    "domain_outcome_counts": True,
    "tool_call_count": True,
    "retry_count": True,
    "timeout_count": True,
    "governance": {
        **{
            key: True
            for key in (
                "enabled", "storage_status", "storage_corruption_count",
                "total_plans", "plans_awaiting_approval", "pending_plan_approvals",
                "active_apply_operations", "failed_apply_count",
                "rollback_pending_count", "projection_failure_count",
                "manual_review_warning",
                # HAMCP-811: why governance is pending, and for how long.
                "status", "pending_reason", "pending_fields",
                # HAMCP-829: which records cannot be used, and the way back.
                "damaged_records", "damaged_record_count",
                "damaged_records_next_step",
                "historical_validation",
            )
        },
        "f3": {
            key: True
            for key in (
                "status", "execution_ready", "readiness",
                "nonterminal_execution_count", "manual_review_count",
                "manual_review_count_basis", "corrupt_record_count",
                "dispatch_outcome_count_basis",
                # HAMCP-797: what recovery still owes, and whether an older
                # version may take over.
                "downgrade_inventory",
                "terminal_obligations_pending",
                "undetermined_lock_count",
            )
        },
        # HAMCP-813: every task record in manual review (F3 parents and
        # legacy tasks); F3's own count is its materialized children.
        "execution_tasks": {"storage": {"manual_review_count": True}},
    },
}


def _project(value: Any, paths: Any) -> Any:
    if paths is True or not isinstance(value, dict):
        return value
    return {
        key: _project(item, paths[key]) for key, item in value.items() if key in paths
    }


def _kept_paths(paths: dict[str, Any], prefix: tuple) -> Any:
    for key, item in paths.items():
        if item is True:
            yield (*prefix, key)
        else:
            yield from _kept_paths(item, (*prefix, key))


# HAMCP-869: what an oversized full answer leaves out last.
KEEP_LAST_HEALTH_PATHS = frozenset(_kept_paths(COMPACT_HEALTH_PATHS, ("data",)))


def compact_health(full: dict[str, Any]) -> dict[str, Any]:
    """The compact answer: the full answer's values at the kept paths, in its order."""
    return {**_project(full, COMPACT_HEALTH_PATHS), "full_detail_available": True}


# HAMCP-893: the health sections that can be read alone, with the governance
# keys that say whether the section is settled yet.
HEALTH_SECTIONS: dict[str, dict[str, Any]] = {
    "operational_administration": {
        "governance": {
            "status": True,
            "pending_reason": True,
            "pending_fields": True,
            "operational_administration": True,
        },
    },
}


def health_section(full: dict[str, Any], section: str) -> dict[str, Any]:
    """One section of the full answer, at the full answer's own path.

    ``available`` is false when the full answer has no such section either.
    """
    kept = _project(full, HEALTH_SECTIONS[section])
    governance = kept.get("governance")
    return {
        "section": section,
        "available": isinstance(governance, dict) and section in governance,
        **kept,
        "full_detail_available": True,
    }


HEALTH = HealthRegistry()
