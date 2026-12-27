import asyncio
from collections import Counter
from contextlib import redirect_stderr
import copy
from dataclasses import replace
import importlib.util
import inspect
import io
import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from tests.same_thread_asgi_client import SameThreadAsgiTestClient
from tests.support.process_isolation import restore_after_class
from tests.test_beta_observability import preserve_create_application_state
import yaml


ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_DIR = ROOT / "hass_mcp_admin"
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(PRODUCTION_DIR))
sys.path.insert(0, str(BETA_DIR))

production_spec = importlib.util.spec_from_file_location(
    "v1_server", PRODUCTION_DIR / "server.py"
)
production_server = importlib.util.module_from_spec(production_spec)
assert production_spec.loader is not None
production_spec.loader.exec_module(production_server)

from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.logging_config import JsonFormatter  # noqa: E402
from ha_mcp_engineering.observability import METRICS  # noqa: E402
from ha_mcp_engineering import capabilities as capability_catalog  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    CAPABILITIES,
    PLANNED_CAPABILITIES,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.governance import GOVERNANCE  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
)
from ha_mcp_engineering.dependency import DEPENDENCY_ANALYSIS  # noqa: E402
from ha_mcp_engineering.dependency.service import AnalysisOutput  # noqa: E402
from ha_mcp_engineering.reliability import RELIABILITY_ANALYSIS  # noqa: E402
from ha_mcp_engineering.reliability.models import ReliabilityAnalysisOutput  # noqa: E402
from ha_mcp_engineering.impact import CHANGE_IMPACT_ANALYSIS  # noqa: E402
from ha_mcp_engineering.impact.models import ImpactAnalysisOutput  # noqa: E402
from ha_mcp_engineering.integrity import CONFIGURATION_INTEGRITY_ANALYSIS  # noqa: E402
from ha_mcp_engineering.integrity.models import IntegrityAnalysisOutput  # noqa: E402
from ha_mcp_engineering.incident import INCIDENT_CORRELATION  # noqa: E402
from ha_mcp_engineering.incident.models import IncidentAnalysisOutput  # noqa: E402
from ha_mcp_engineering.providers import CANONICAL_DISPATCHER, StandardHaMcpGateway  # noqa: E402
from ha_mcp_engineering.clients.mcp import (  # noqa: E402
    McpDashboardHandshake,
    McpDashboardRead,
    REQUIRED_DASHBOARD_TOOL,
)
from ha_mcp_engineering.clients.upstream_read import (  # noqa: E402
    McpReadResult,
)
from ha_mcp_engineering.providers.upstream_dashboard import (  # noqa: E402
    UPSTREAM_DASHBOARD,
    _engineering_config_hash,
    _upstream_config_hash,
)
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    APP_READ_TOOL,
    ReviewedOperationalLifecycleProvider,
)
from ha_mcp_engineering.providers.supervisor_self import (  # noqa: E402
    SupervisorSelfAddonIdentity,
)
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402
from ha_mcp_engineering.version import SERVER_VERSION  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.runtime import (  # noqa: E402
    CORE_READMISSION,
)
from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence as core_capability_evidence,
    _snapshot as core_snapshot,
)


SECRET = "beta-regression-access-secret"
INITIALIZE_REQUEST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "beta-regression", "version": "1"},
    },
}


class FakeResponse:
    def __init__(self, status, body='{"message":"safe fake upstream response"}'):
        self.status = status
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def text(self):
        return self.body


class FakeSession:
    def __init__(self, status, body='{"message":"safe fake upstream response"}'):
        self.status = status
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def request(self, *args, **kwargs):
        return FakeResponse(self.status, self.body)


class FakeDashboardMcpTransport:
    def __init__(self):
        self.calls = []
        reviewed_tool = json.loads(
            (
                BETA_DIR
                / "ha_mcp_engineering"
                / "providers"
                / "contracts"
                / "ha_mcp_7_13_dashboard_read_v1.json"
            ).read_text(encoding="utf-8")
        )
        self.handshake = McpDashboardHandshake(
            protocol_version="2025-03-26",
            server_name="ha-mcp",
            server_version="7.13.0",
            tools=(reviewed_tool,),
            connection_latency_ms=1.5,
        )

    async def discover(self):
        return self.handshake

    async def execute_dashboard_read(self, arguments, validator):
        validator(self.handshake)
        self.calls.append(dict(arguments))
        if arguments.get("list_only"):
            payload = {
                "success": True,
                "action": "list",
                "dashboards": [
                    {
                        "id": "fixture_dashboard",
                        "url_path": "fixture-dashboard",
                        "title": "Fixture dashboard",
                        "show_in_sidebar": True,
                        "require_admin": False,
                    }
                ],
                "count": 1,
            }
        else:
            config = {
                "views": [
                    {
                        "title": "Fixture",
                        "cards": [{"type": "entities"}],
                    }
                ]
            }
            payload = {
                "success": True,
                "action": "get",
                "url_path": arguments["url_path"],
                "config": config,
                "config_hash": _upstream_config_hash(config),
            }
        return McpDashboardRead(
            handshake=self.handshake,
            call_result={
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": False,
            },
            tool_call_latency_ms=1.0,
        )


def beta_settings(audit_path: str) -> Settings:
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="test-token",
        access_secret=SECRET,
        port=8100,
        audit_path=audit_path,
        rate_limit_per_minute=120,
        rate_limit_burst=100,
        destructive_services=frozenset(),
        governance_path=str(Path(audit_path).parent / "governance"),
    )


class FakeGovernanceGateway:
    def __init__(self):
        self.configs = {
            "mcp_governance_test": {
                "alias": "Governance fixture",
                "trigger": [{"platform": "state", "entity_id": "binary_sensor.example"}],
                "condition": [],
                "action": [{"service": "notify.example", "data": {"message": "before"}}],
                "mode": "single",
            }
        }

    async def get(self, *args):
        import copy
        if len(args) == 1:
            automation_id = args[0]
        elif len(args) == 2 and args[0] == "automation":
            automation_id = args[1]
        else:
            raise AssertionError("unexpected synthetic configuration read")
        return copy.deepcopy(self.configs.get(automation_id))

    async def read(self, resource_type, resource_id):
        return await self.get(resource_type, resource_id)

    async def write(self, *args):
        import copy
        if len(args) == 2:
            automation_id, config = args
        elif len(args) == 4 and args[:2] == ("update", "automation"):
            _action, _resource_type, automation_id, config = args
        else:
            raise AssertionError("unexpected synthetic configuration write")
        self.configs[automation_id] = copy.deepcopy(config)
        return {"result": "ok"}

    async def validate(self):
        return {"result": "valid", "errors": None}

    async def validate_all(self):
        return await self.validate()


class FakeDependencyService:
    async def analyze(self, **kwargs):
        entity_id = kwargs["entity_id"].strip().lower()
        return AnalysisOutput(
            data={
                "target": {"entity_id": entity_id, "entity_exists": False, "registry_entry_exists": False, "domain": entity_id.split(".", 1)[0]},
                "overview": {"dependency_status": "not_detected", "direct_reference_count": 0},
                "assessment": {"rename_or_removal_status": "unknown_due_to_incomplete_coverage", "reason": "Coverage is incomplete."},
                "findings": [],
                "source_coverage": [{"source_type": "dashboard", "completeness": "unavailable"}],
                "pagination": {"requested_limit": 50, "effective_limit": 50, "maximum_limit": 100, "clamped": False, "clamp_reason": None, "returned": 0, "total": 0, "has_more": False, "next_cursor": None},
                "index": {"fingerprint": "safe-fingerprint", "generation": 1, "cache_hit": True, "lookup_duration_ms": 0.1, "original_build_duration_ms": 1.0, "current_request_duration_ms": 0.2},
            },
            warnings=["Dashboard configuration is unavailable."],
            metadata={"detail_level": kwargs.get("detail_level", "summary"), "partial": True},
            partial=True,
        )


class FakeReliabilityService:
    async def analyze(self, **kwargs):
        automation_id = kwargs["automation_id"]
        return ReliabilityAnalysisOutput(
            data={
                "target": {
                    "automation_id": automation_id,
                    "entity_id": "automation.reliability_fixture",
                    "friendly_name": "Reliability fixture",
                    "enabled": True,
                },
                "analysis_timestamp": "2026-07-12T12:00:00+00:00",
                "requested_lookback_hours": kwargs.get("lookback_hours", 168),
                "overall_assessment": "partial_evidence",
                "result_status": "partial",
                "finding_counts_by_severity": {"info": 1, "low": 0, "medium": 0, "high": 0, "critical": 0},
                "findings": [{"finding_id": "finding-safe", "rule_id": "no_recent_execution_evidence", "severity": "info"}],
                "evidence_references": [{"reference_id": "ev-safe", "source_type": "trace_coverage", "summary": "No trace evidence."}],
                "configuration_fingerprint": "safe-configuration-fingerprint",
                "evidence_source_coverage": [{"source_type": "automation_traces", "provider": "direct_ha_api", "completeness": "unavailable"}],
                "pagination": {"requested_limit": kwargs.get("limit", 20), "effective_limit": kwargs.get("limit", 20), "maximum_limit": 100, "returned": 1, "total": 1, "has_more": False, "next_cursor": None},
            },
            warnings=["Trace evidence is unavailable."],
            metadata={
                "routing": {"classification": "engineering_native", "provider": "engineering", "fallback_occurred": False},
                "source_coverage": [{"source_type": "automation_traces", "provider": "direct_ha_api", "completeness": "unavailable"}],
            },
            partial=True,
        )


class FakeImpactService:
    async def analyze(self, **kwargs):
        entity_id = kwargs["entity_id"]
        return ImpactAnalysisOutput(
            data={
                "target_entity_summary": {
                    "entity_id": entity_id,
                    "state_status": "available",
                },
                "requested_operation": kwargs["operation"],
                "analysis_timestamp": "2026-07-14T12:00:00Z",
                "final_assessment": "review_required",
                "result_status": "partial",
                "finding_count": 1,
                "findings": [
                    {
                        "finding_id": "impact-safe",
                        "rule_id": "direct_automation_reference",
                        "severity": "medium",
                    }
                ],
                "affected_object_groups": [],
                "evidence_references": [
                    {
                        "reference_id": "impact-evidence-safe",
                        "source_type": "automation",
                        "summary": "Bounded evidence.",
                    }
                ],
                "source_coverage_matrix": [
                    {
                        "source_type": "automation",
                        "completeness": "partial",
                    }
                ],
                "pagination": {
                    "requested_limit": 20,
                    "effective_limit": 20,
                    "maximum_limit": 100,
                    "returned": 1,
                    "total": 1,
                    "has_more": False,
                    "next_cursor": None,
                },
            },
            warnings=["Synthetic bounded impact warning."],
            metadata={
                "routing": {
                    "classification": "engineering_native",
                    "provider": "engineering",
                    "policy": "single_entity_change_impact_read",
                    "fallback_occurred": False,
                },
                "source_coverage": [
                    {"source_type": "automation", "completeness": "partial"}
                ],
            },
            partial=True,
        )


class FakeIntegrityService:
    async def analyze(self, **kwargs):
        return IntegrityAnalysisOutput(
            data={
                "analysis_timestamp": "2026-07-20T12:00:00Z",
                "final_assessment": "review_required",
                "result_status": "partial",
                "finding_count": 1,
                "findings_by_severity": {"high": 1, "medium": 0, "low": 0, "info": 0},
                "findings_by_type": {"missing_entity_reference": 1},
                "findings_by_source_type": {"automation": 1},
                "unique_source_object_count": 1,
                "unique_target_entity_count": 1,
                "unique_orphan_candidate_count": 0,
                "unresolved_dynamic_reference_count": 0,
                "manual_review_required": True,
                "findings": [
                    {
                        "finding_id": "integrity-safe",
                        "finding_type": "missing_entity_reference",
                        "severity": "high",
                    }
                ],
                "source_coverage_matrix": [
                    {"source_type": "automation", "completeness": "partial"}
                ],
                "pagination": {
                    "requested_limit": kwargs.get("limit", 20),
                    "effective_limit": kwargs.get("limit", 20),
                    "maximum_limit": 100,
                    "returned": 1,
                    "total": 1,
                    "has_more": False,
                    "next_cursor": None,
                },
            },
            warnings=["Synthetic bounded integrity warning."],
            metadata={
                "routing": {
                    "lifecycle_status": "beta_native",
                    "classification": "engineering_native",
                    "provider": "engineering",
                    "policy": "global_configuration_integrity_read",
                    "access": "read",
                    "fallback_occurred": False,
                },
                "source_coverage": [
                    {"source_type": "automation", "completeness": "partial"}
                ],
            },
            partial=True,
        )


class FakeIncidentService:
    async def analyze(self, **kwargs):
        return IncidentAnalysisOutput(
            data={
                "analysis_timestamp": "2026-07-21T12:00:00Z",
                "incident_id": "incident-safe",
                "final_assessment": "assessment_incomplete",
                "result_status": "partial",
                "hypothesis_count": 1,
                "correlated_event_count": 2,
                "hypotheses": [{"hypothesis_id": "hypothesis-safe", "rule_id": "insufficient_evidence"}],
                "evidence_references": [{"reference_id": "incident-evidence-safe", "summary": "bounded evidence"}],
                "source_coverage_matrix": [{"source_type": "history", "completeness": "partial"}],
                "pagination": {"returned": 1, "total": 1, "has_more": False, "next_cursor": None},
            },
            warnings=["Synthetic bounded incident warning."],
            metadata={
                "routing": {
                    "lifecycle_status": "beta_native",
                    "classification": "engineering_native",
                    "provider": "engineering",
                    "policy": "bounded_incident_correlation_read",
                    "access": "read",
                    "fallback_occurred": False,
                },
                "source_coverage": [{"source_type": "history", "completeness": "partial"}],
            },
            partial=True,
        )


class AddonIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.production = yaml.safe_load((PRODUCTION_DIR / "retired-addon-config.yaml").read_text())
        cls.beta = yaml.safe_load((BETA_DIR / "config.yaml").read_text())

    def test_production_metadata_remains_v1_1_2(self):
        self.assertEqual(self.production["name"], "HA MCP Engineering Server")
        self.assertEqual(self.production["slug"], "hass_mcp_admin")
        self.assertEqual(self.production["version"], "1.1.2")
        self.assertEqual(self.production["ports"], {"8099/tcp": 8099})

    def test_beta_metadata_is_distinct_and_valid(self):
        self.assertEqual(self.beta["name"], "HA MCP Engineering Server Beta")
        self.assertEqual(self.beta["slug"], "hass_mcp_engineering_beta")
        self.assertEqual(self.beta["version"], SERVER_VERSION)
        self.assertEqual(self.beta["ports"], {"8100/tcp": 8100})
        self.assertNotEqual(self.beta["slug"], self.production["slug"])
        self.assertNotEqual(set(self.beta["ports"]), set(self.production["ports"]))
        self.assertEqual(
            self.beta["slug"].replace("_", "-"), "hass-mcp-engineering-beta"
        )

    def test_dependencies_are_exactly_pinned(self):
        production = (PRODUCTION_DIR / "requirements.txt").read_text().splitlines()
        beta = (BETA_DIR / "requirements.txt").read_text().splitlines()
        self.assertEqual(
            production,
            [
                "mcp==1.9.0",
                "aiohttp==3.9.5",
                "uvicorn==0.29.0",
            ],
        )
        self.assertEqual(
            beta,
            [
                "mcp==1.30.0",
                "aiohttp==3.14.4",
                "uvicorn==0.51.0",
                "starlette==1.3.1",
                "PyYAML==6.0.2",
                "cryptography==50.0.0",
                "jsonschema==4.25.1",
                "Jinja2==3.1.6",
            ],
        )
        self.assertTrue(all("==" in requirement for requirement in beta))
        for requirement in beta:
            with self.subTest(requirement=requirement):
                version = requirement.split("==", maxsplit=1)[1]
                self.assertRegex(version, r"^\d+(?:\.\d+)+(?:\.post\d+)?$")

    def test_required_v2_boundaries_and_documentation_exist(self):
        package = BETA_DIR / "ha_mcp_engineering"
        for relative_path in (
            "application.py",
            "mcp_server.py",
            "tools/registry.py",
            "routing.py",
            "clients/rest.py",
            "clients/websocket.py",
            "clients/mcp.py",
            "configuration.py",
            "models/responses.py",
            "models/failures.py",
            "audit.py",
            "sanitization.py",
            "capabilities.py",
            "version.py",
            "governance/models.py",
            "governance/normalize.py",
            "governance/risk.py",
            "governance/storage.py",
            "governance/service.py",
            "tools/governance.py",
            "facilitation/models.py",
            "providers/base.py",
            "providers/models.py",
            "providers/routing.py",
            "providers/standard_mcp.py",
            "providers/direct_ha.py",
            "providers/upstream_dashboard.py",
            "dependency/models.py",
            "dependency/extraction.py",
            "dependency/provider.py",
            "dependency/index.py",
            "dependency/service.py",
            "integrity/models.py",
            "integrity/provider.py",
            "integrity/rules.py",
            "integrity/service.py",
            "integrity/runtime.py",
            "tools/analysis.py",
            "tools/dashboard.py",
        ):
            self.assertTrue((package / relative_path).is_file(), relative_path)
        self.assertTrue((BETA_DIR / "README.md").is_file())
        self.assertTrue((BETA_DIR / "OBSERVABILITY.md").is_file())
        self.assertTrue((ROOT / "V2_BETA_ARCHITECTURE.md").is_file())
        self.assertTrue((ROOT / "docs" / "CHANGE_GOVERNANCE.md").is_file())
        self.assertTrue((ROOT / "docs" / "SECURITY.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC2_RELEASE_NOTES.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC2_ACCEPTANCE.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC3A_RELEASE_NOTES.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC3A_ACCEPTANCE.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC1DEV1_RELEASE_NOTES.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC1DEV1_ACCEPTANCE.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC1DEV2_RELEASE_NOTES.md").is_file())
        self.assertTrue((ROOT / "docs" / "RC1DEV2_ACCEPTANCE.md").is_file())
        self.assertTrue((ROOT / "docs" / "TOKEN_EFFICIENCY.md").is_file())
        self.assertTrue(
            (ROOT / "docs" / "CONFIGURATION_INTEGRITY_ANALYSIS.md").is_file()
        )
        self.assertTrue(
            (ROOT / "docs" / "architecture" / "ADR-002-ENGINEERING-MCP-FACILITATOR.md").is_file()
        )


class ToolParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.production_tools = {
            tool.name: tool for tool in registered_tools(production_server.mcp).values()
        }
        cls.beta_tools = {
            tool.name: tool for tool in registered_tools(get_registered_server()).values()
        }

    def test_all_25_tools_are_registered(self):
        self.assertEqual(len(self.production_tools), 25)
        self.assertEqual(len(self.beta_tools), 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events)
        self.assertEqual(
            set(self.production_tools),
            set(self.beta_tools)
            - {
                "dashboard_integrity_analysis",
                "reverify_configuration_task",
                "capture_automation_baseline",
                "get_integration_inspection",
                "get_backup_inventory",
                "get_recorder_settings",
                "get_unregistered_entities",
                "get_configuration_definitions",
                "get_incident_logs",
                "get_history_slices",
                "ha_search",  # HAMCP-501 W6: native, not a v1 tool
                "ha_config_get_yaml",  # HAMCP-642: native, not a v1 tool
                "ha_get_skill_guide",  # HAMCP-640 (D28): native, not a v1 tool
                "ha_get_app",  # HAMCP-860: native, not a v1 tool
                "get_core_log_history",
                "get_server_health",
                "list_dashboards",
                "get_dashboard_config",
                "create_backup_plan",
                "create_reload_plan",
                "create_config_entry_reload_plan",  # HAMCP-644 D22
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
                "create_addon_restart_plan",
                "create_home_assistant_restart_plan",
                "create_change_plan",
                "create_configuration_plan",
                "create_dashboard_update_plan",
                "get_change_plan",
                "list_change_plans",
                "get_execution_task",
                "inspect_governance_record",
                "list_execution_tasks",
                "cancel_execution_task",
                "approve_change_plan",
                "apply_change_plan",
                "rollback_change",
                "entity_dependency_analysis",
                "automation_reliability_analysis",
                "automation_reliability_batch_analysis",
                "change_impact_analysis",
                "configuration_integrity_analysis",
                "incident_correlation",
                "handoff_generation",
                "control_power",
                "control_helper",
                "control_device_configuration",  # + HAMCP-297
                "control_fan",
                "get_marketplace_inventory",  # HAMCP-290: Engineering-native read
                "get_security_metadata",  # HAMCP-134: Engineering-native read
                "get_thread_matter_topology",  # HAMCP-231: Engineering-native read
                "get_automation_run_counts",  # HAMCP-476: Engineering-native read
                "get_helper_settings",  # HAMCP-519: Engineering-native read
                "get_statistics",  # HAMCP-547: Engineering-native read
                "get_state_runs",  # HAMCP-547: Engineering-native read
                "list_scenes",  # HAMCP-445: Engineering-native read
                "list_labels",  # HAMCP-591: Engineering-native read
                "list_categories",  # HAMCP-591: Engineering-native read
                "list_groups",  # HAMCP-591: Engineering-native read
                "list_helpers",  # HAMCP-591: Engineering-native read
                "list_dashboard_resources",  # HAMCP-591: Engineering-native read
                "get_assistant_exposure",  # HAMCP-591: Engineering-native read
                "list_zones",  # HAMCP-591: Engineering-native read
                "list_todo_lists",  # HAMCP-591: Engineering-native read
                "get_system_health",  # HAMCP-591: Engineering-native read
                "get_overview",  # HAMCP-591: Engineering-native read
                "get_script_config",  # HAMCP-592 PR-5: Engineering-native read
                "list_assistant_exposure",  # HAMCP-600: Engineering-native read
                "list_config_entries",  # HAMCP-645: Engineering-native read
                "list_repairs",  # HAMCP-645: Engineering-native read
                "list_dead_entities",  # HAMCP-645: Engineering-native read
                "list_config_flows",  # HAMCP-645: Engineering-native read
                "list_persons",  # HAMCP-645: Engineering-native read
                "list_themes",  # HAMCP-621: Engineering-native read
                "get_todo_items",  # HAMCP-645: Engineering-native read
                "get_calendar_events",  # HAMCP-645: Engineering-native read
                "get_scene_config",  # HAMCP-645: Engineering-native read
            },
        )

    def test_tool_names_and_argument_schemas_match_v1_1_2(self):
        production_schemas = {
            name: tool.parameters for name, tool in self.production_tools.items()
        }
        beta_schemas = {
            name: self.beta_tools[name].parameters for name in self.production_tools
        }
        # HAMCP-247 adds exactly two optional list_capabilities inputs; every
        # stable v1 input, default and requirement is otherwise unchanged.
        listing = json.loads(json.dumps(beta_schemas["list_capabilities"]))
        for name, title in (
            ("detail_section", "Detail Section"),
            ("detail_cursor", "Detail Cursor"),
        ):
            self.assertEqual(
                listing["properties"].pop(name),
                {"default": "", "title": title, "type": "string"},
            )
            self.assertNotIn(name, listing.get("required", []))
        beta_schemas["list_capabilities"] = listing
        # HAMCP-294 adds exactly four optional get_logbook inputs; hours keeps
        # its v1.1.2 default and type (asserted by the helper).
        from tests.hamcp294_descriptor_changes import without_hamcp294_inputs
        beta_schemas["get_logbook"] = without_hamcp294_inputs(self, beta_schemas["get_logbook"])
        # HAMCP-475 adds exactly one optional get_audit_log input (cursor);
        # lines and event keep their v1.1.2 defaults (asserted by the helper).
        from tests.hamcp518_descriptor_changes import without_hamcp518_and_475_inputs
        beta_schemas["get_audit_log"] = without_hamcp518_and_475_inputs(self, beta_schemas["get_audit_log"])
        # HAMCP-425 adds exactly one optional cursor input to search_entities,
        # list_automations, list_devices and list_entity_registry; their other
        # inputs are unchanged (asserted by the helper).
        # HAMCP-592 adds the exact-lookup inputs to list_entity_registry and the
        # floors-view inputs to list_areas (asserted by the helper); undone first.
        # HAMCP-582 widens get_entity's entity_id to a list and adds fields and
        # attribute_keys (asserted by the helper).
        # HAMCP-673 adds the optional include_matter_diagnostics input to list_devices
        # (asserted by the helper); it is the newest change to that tool, undone first.
        from tests.hamcp686_descriptor_changes import without_hamcp686_schema_changes
        beta_schemas = without_hamcp686_schema_changes(self, beta_schemas)
        from tests.hamcp673_descriptor_changes import without_hamcp673_schema_changes
        beta_schemas = without_hamcp673_schema_changes(self, beta_schemas)
        from tests.hamcp582_descriptor_changes import without_hamcp582_schema_changes
        beta_schemas = without_hamcp582_schema_changes(self, beta_schemas)
        from tests.hamcp710_descriptor_changes import without_hamcp710_schema_changes
        beta_schemas = without_hamcp710_schema_changes(self, beta_schemas)
        from tests.hamcp592_descriptor_changes import without_hamcp592_schema_changes
        beta_schemas = without_hamcp592_schema_changes(self, beta_schemas)
        from tests.hamcp425_descriptor_changes import without_hamcp425_schema_changes
        beta_schemas = without_hamcp425_schema_changes(self, beta_schemas)
        # HAMCP-446 adds optional view and cursor inputs to get_automation_trace
        # (the only v1.1.2 trace tool here); its other inputs are unchanged.
        from tests.hamcp446_descriptor_changes import without_hamcp446_schema_changes
        beta_schemas = without_hamcp446_schema_changes(self, beta_schemas)
        self.assertEqual(beta_schemas, production_schemas)

    def test_capability_catalog_preserves_phase3c_provider_truth(self):
        production_catalog = {
            item["tool"]: item for item in production_server.build_capability_catalog()["tools"]
        }
        beta_catalog = {item["tool"]: item for item in CAPABILITIES}
        changed = {name for name in beta_catalog if beta_catalog[name] != production_catalog[name]}
        self.assertEqual(
            changed,
            {
                "search_entities",
                "get_entity",
                "list_areas",
                "search_services",
                "list_services",
                "upsert_automation",
                "delete_automation",
                "call_service",
                "reload_domain",
            },
        )
        for name in {"search_entities", "get_entity", "list_areas", "search_services", "list_services"}:
            self.assertEqual(beta_catalog[name]["status"], "transitional")
            self.assertEqual(beta_catalog[name]["routing"], "transitional_direct")
            self.assertEqual(beta_catalog[name]["provider"], "direct_ha_api")
            self.assertEqual(beta_catalog[name]["risk"], "read")
        self.assertEqual(beta_catalog["upsert_automation"]["enforcement"], "governed_redirect")
        self.assertEqual(beta_catalog["upsert_automation"]["replacement"], "create_change_plan")
        self.assertEqual(beta_catalog["delete_automation"]["enforcement"], "prohibited")
        for name in ("call_service", "reload_domain"):
            self.assertEqual(beta_catalog[name]["enforcement"], "provider_unavailable")
            self.assertEqual(beta_catalog[name]["provider"], "standard_ha_mcp")
            self.assertEqual(beta_catalog[name]["fallback"], "none")
        counts = Counter(item["status"] for item in CAPABILITIES)
        self.assertEqual(
            counts,
            {"native": 8, "transitional": 14, "deprecated": 3},
        )
        self.assertEqual(len(PLANNED_CAPABILITIES), 0)

    def test_server_info_reports_beta_identity(self):
        result = json.loads(asyncio.run(compatibility.server_info(check_ha=False)))
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["server"]["id"], "hass-mcp-engineering-beta")
        self.assertEqual(result["data"]["server"]["name"], "HA MCP Engineering Server Beta")
        self.assertEqual(result["data"]["server"]["version"], SERVER_VERSION)
        self.assertEqual(result["data"]["tool_count"], 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library)
        self.assertEqual(result["data"]["canonical_tool_count"], 25)

    def test_list_capabilities_reports_expected_catalog(self):
        result = json.loads(
            asyncio.run(compatibility.list_capabilities(detail_section="beta_native"))
        )
        self.assertTrue(result["success"])
        catalog = result["data"]
        self.assertEqual(catalog["count"], 25)
        self.assertEqual(catalog["registered_count"], 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events)
        self.assertEqual(len(catalog["planned"]), 0)
        self.assertEqual(
            [item["tool"] for item in catalog["beta_native"]],
            [
                "dashboard_integrity_analysis",
                "reverify_configuration_task",
                "capture_automation_baseline",
                "compare_automation_baselines",
                "capture_automation_trace",
                "list_trace_snapshots",
                "get_trace_snapshot",
                "set_automation_trace_watch",
                "get_integration_inspection",
                "get_backup_inventory",
                "get_recorder_settings",
                "get_unregistered_entities",
                "get_configuration_definitions",
                "get_helper_settings",  # HAMCP-519
                "list_scenes",  # HAMCP-445
                "list_labels",  # HAMCP-591
                "list_categories",  # HAMCP-591
                "list_groups",  # HAMCP-591
                "list_helpers",  # HAMCP-591
                "list_dashboard_resources",  # HAMCP-591
                "get_assistant_exposure",  # HAMCP-591
                "list_assistant_exposure",  # HAMCP-600
                "list_zones",  # HAMCP-591
                "list_config_entries",  # HAMCP-645
                "list_repairs",  # HAMCP-645
                "list_dead_entities",  # HAMCP-645
                "list_config_flows",  # HAMCP-645
                "list_persons",  # HAMCP-645
                "list_themes",  # HAMCP-621
                "get_todo_items",  # HAMCP-645
                "get_calendar_events",  # HAMCP-645
                "get_scene_config",  # HAMCP-645
                "list_todo_lists",  # HAMCP-591
                "get_system_health",  # HAMCP-591
                "get_overview",  # HAMCP-591
                "get_script_config",  # HAMCP-592 PR-5
                "ha_config_get_yaml",  # HAMCP-642
                "ha_get_skill_guide",  # HAMCP-640 (D28)
                "ha_get_app",  # HAMCP-860
                "get_core_log_history",
                "get_incident_logs",
                "get_history_slices",
                "get_statistics",  # HAMCP-547
                "get_state_runs",  # HAMCP-547
                "get_automation_run_counts",  # HAMCP-476
                "ha_search",  # HAMCP-501 W6: native, replaces the delegated read
                "control_power",
                "control_helper",
                "control_device_configuration",  # + HAMCP-297
                "control_fan",
                "create_backup_plan",
                "create_reload_plan",
                "create_config_entry_reload_plan",  # HAMCP-644 D22
                "create_addon_restart_plan",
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
                "get_marketplace_inventory",  # HAMCP-290
                "get_security_metadata",  # HAMCP-134
                "get_thread_matter_topology",  # HAMCP-231
                "create_home_assistant_restart_plan",
                "get_server_health",
                "list_dashboards",
                "get_dashboard_config",
                "create_change_plan",
                "create_configuration_plan",
                "create_dashboard_update_plan",
                "get_change_plan",
                "list_change_plans",
                "get_execution_task",
                "inspect_governance_record",
                "list_execution_tasks",
                "cancel_execution_task",
                "approve_change_plan",
                "apply_change_plan",
                "rollback_change",
                "entity_dependency_analysis",
                "automation_reliability_analysis",
                "automation_reliability_batch_analysis",
                "change_impact_analysis",
                "configuration_integrity_analysis",
                "incident_correlation",
                "handoff_generation",
            ],
        )

        def section(name):
            # HAMCP-668: a section over one reply is served in pages of its
            # rows; every detail_cursor is followed and the rows rejoined.
            arguments = {"detail_section": name}
            rows = []
            issued = set()
            while True:
                key = json.dumps(arguments, sort_keys=True)
                self.assertNotIn(key, issued, "repeated request")
                issued.add(key)
                response = json.loads(
                    asyncio.run(compatibility.list_capabilities(**arguments))
                )
                self.assertTrue(response["success"])
                value = response["data"][name]
                if isinstance(value, list):
                    self.assertEqual(rows, [], "a full section after a page")
                    return value
                self.assertTrue(value["paged"], value)
                self.assertTrue(value["rows"], "empty page")
                self.assertEqual(value["page"]["offset"], len(rows))
                rows.extend(value["rows"])
                if not value["retrieval"]:
                    return rows
                (request,) = value["retrieval"]
                arguments = request["arguments"]

        self.assertEqual(
            Counter(item["status"] for item in section("tools")),
            {"native": 8, "transitional": 14, "deprecated": 3},
        )
        provider_matrix = section("provider_matrix")
        self.assertEqual(len(provider_matrix), 61)  # HAMCP-897: - ha_get_system_health, the last upstream_platform_reads row; HAMCP-735: - retired ha_get_integration; + HAMCP-621 list_themes; + HAMCP-501 W6 native ha_search; + HAMCP-311 control_helper, HAMCP-297 control_device_configuration, HAMCP-476 get_automation_run_counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-640: + ha_get_skill_guide
        self.assertEqual(
            {item["selected_provider"] for item in provider_matrix},
            {"direct_ha_api", "supervisor_core_logs", "supervisor_incident_logs", "engineering", "upstream_typed_fan", "upstream_typed_power",
             "upstream_typed_helper_value",  # + HAMCP-311
             "direct_home_assistant_device_configuration"},  # + HAMCP-297
            # HAMCP-642: ha_config_get_yaml was the last ha_mcp_delegated row; HAMCP-640: no row selects upstream_dashboard any more
        )
        # HAMCP-668: grown past one reply, the matrix pages and the same
        # reader recovers every row, in order.
        synthetic = tuple(
            {**row, "tool": f"synthetic_paged_row_{index}", "required_semantics": "s" * 1_500}
            for index, row in enumerate(capability_catalog.CAPABILITY_PROVIDER_MATRIX[:12])
        )
        with patch.object(
            capability_catalog,
            "CAPABILITY_PROVIDER_MATRIX",
            capability_catalog.CAPABILITY_PROVIDER_MATRIX + synthetic,
        ):
            first = json.loads(
                asyncio.run(
                    compatibility.list_capabilities(detail_section="provider_matrix")
                )
            )["data"]
            self.assertEqual(first["sections"]["provider_matrix"]["included"], "paged")
            paged = section("provider_matrix")
            self.assertEqual(
                paged,
                capability_catalog.build_capability_catalog()["provider_matrix"],
            )
            self.assertEqual(len(paged), len(provider_matrix) + len(synthetic))


class BetaApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        # HAMCP-362: create_application() configures the process-wide
        # singletons in place. Unrestored, HEALTH kept this class's governance
        # runtime after tearDownClass removed its storage directory, and a
        # later module's get_server_health failed with
        # change_plan_storage_error.
        preserve_create_application_state(cls)
        class SyntheticCoreSource:
            async def capture_core_snapshot(self):
                return core_snapshot(
                    "2026.8.1",
                    evidence=core_capability_evidence(),
                )

        cls.tempdir = tempfile.TemporaryDirectory()
        settings = beta_settings(str(Path(cls.tempdir.name) / "audit.jsonl"))
        gateway = create_application(
            settings,
            core_snapshot_source=SyntheticCoreSource(),
        )
        asyncio.run(
            CORE_READMISSION.reconcile_once("startup")
        )
        asyncio.run(
            GOVERNANCE.require().f3_runtime.recover_once(
                "synthetic-application-startup"
            )
        )
        cls.client_context = SameThreadAsgiTestClient(
            gateway,
            lifespan_app=gateway.app,
            follow_redirects=False,
        )
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.tempdir.cleanup()

    def initialize(self, path: str):
        return self.client.post(
            path,
            content=json.dumps(INITIALIZE_REQUEST),
            headers={
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
            },
        )

    def rpc(self, method, params, *, request_id):
        response = self.client.post(
            f"/{SECRET}/mcp",
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            headers={
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
                "x-request-id": request_id,
            },
        )
        data_line = next(
            line
            for line in response.text.replace("\r", "").splitlines()
            if line.startswith("data: ")
        )
        return response, json.loads(data_line.removeprefix("data: "))

    def audit_record(self, request_id):
        path = Path(self.tempdir.name) / "audit.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        return next(
            record
            for record in reversed(records)
            if record.get("request_id") == request_id
        )

    def test_beta_application_starts_and_health_check_succeeds(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "ok")

    def test_authenticated_mcp_forms_initialize_without_redirects(self):
        for path in (f"/{SECRET}/mcp", f"/{SECRET}/mcp/"):
            with self.subTest(path=path):
                response = self.initialize(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("location", response.headers)
                self.assertIn("protocolVersion", response.text)

    def test_malformed_streamable_http_request_is_bounded_and_server_survives(self):
        response = self.client.post(
            f"/{SECRET}/mcp",
            content=b'{"jsonrpc":"2.0",',
            headers={
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
                "x-request-id": "malformed-mcp-request-123",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertLess(len(response.content), 1024)
        self.assertNotIn(SECRET, response.text)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_tools_list_exposes_all_beta_native_tools(self):
        initialized = self.initialize(f"/{SECRET}/mcp")
        self.assertEqual(initialized.status_code, 200)
        response, listing = self.rpc(
            "tools/list", {}, request_id="tools-list-request-123"
        )
        names = [tool["name"] for tool in listing["result"]["tools"]]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(names), 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-621: + list_themes; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library)
        dashboard_descriptors = {
            tool["name"]: tool
            for tool in listing["result"]["tools"]
            if tool["name"] in {"list_dashboards", "get_dashboard_config"}
        }
        self.assertEqual(
            set(dashboard_descriptors),
            {"list_dashboards", "get_dashboard_config"},
        )
        # Registration is invariant: an unconfigured/unavailable provider must
        # fail calls safely, never make its public tools disappear.
        provider_health = UPSTREAM_DASHBOARD.health_snapshot()
        self.assertFalse(provider_health["configured"])
        self.assertEqual(provider_health["capability_status"], "unconfigured")
        self.assertEqual(
            set(
                dashboard_descriptors["list_dashboards"]["inputSchema"][
                    "properties"
                ]
            ),
            {"limit", "cursor"},  # HAMCP-528: + the PC-1 cursor
        )
        self.assertEqual(
            dashboard_descriptors["list_dashboards"]["inputSchema"][
                "properties"
            ]["limit"],
            {
                "default": 100,
                "maximum": 200,
                "minimum": 1,
                "title": "Limit",
                "type": "integer",
            },
        )
        self.assertEqual(
            set(
                dashboard_descriptors["get_dashboard_config"]["inputSchema"][
                    "properties"
                ]
            ),
            {"url_path", "force_reload", "view", "card_path"},  # HAMCP-594: + the slice
        )
        self.assertEqual(
            dashboard_descriptors["get_dashboard_config"]["inputSchema"][
                "required"
            ],
            ["url_path"],
        )
        for descriptor in dashboard_descriptors.values():
            annotations = descriptor["annotations"]
            self.assertIs(annotations["readOnlyHint"], True)
            self.assertIs(annotations["destructiveHint"], False)
            self.assertIs(annotations["idempotentHint"], True)
            self.assertIs(annotations["openWorldHint"], False)
            encoded = json.dumps(
                {
                    "description": descriptor.get("description"),
                    "inputSchema": descriptor["inputSchema"],
                }
            ).lower()
            for prohibited in (
                "bearer",
                "credential",
                "password",
                "secret",
                "token",
                "upstream_dashboard_mcp_url",
                "http://",
                "https://",
            ):
                self.assertNotIn(prohibited, encoded)
        expected_beta_native = {
            "get_server_health",
            "create_backup_plan",
            "create_reload_plan",
            "create_config_entry_reload_plan",  # HAMCP-644 D22
            "create_helper_state_plan",
            "create_entity_metadata_plan",
            "create_entity_availability_exposure_plan",
            "create_label_plan",
            "create_configuration_delete_plan",
            "capture_automation_trace",
            "list_trace_snapshots",
            "get_trace_snapshot",
            "set_automation_trace_watch",
            "compare_automation_baselines",
            "create_addon_restart_plan",
            "create_home_assistant_restart_plan",
            "list_dashboards",
            "get_dashboard_config",
            "create_change_plan",
            "create_configuration_plan",
            "get_change_plan",
            "list_change_plans",
            "approve_change_plan",
            "apply_change_plan",
            "rollback_change",
            "entity_dependency_analysis",
            "automation_reliability_analysis",
            "automation_reliability_batch_analysis",
            "change_impact_analysis",
            "configuration_integrity_analysis",
            "incident_correlation",
            "handoff_generation",
        }
        self.assertTrue(expected_beta_native.issubset(names))
        dependency_schema = next(
            tool["inputSchema"]
            for tool in listing["result"]["tools"]
            if tool["name"] == "entity_dependency_analysis"
        )
        self.assertEqual(dependency_schema["type"], "object")
        for tool in listing["result"]["tools"]:
            json.dumps(tool["inputSchema"])

        response, call = self.rpc(
            "tools/call",
            {"name": "get_server_health", "arguments": {"check_ha": False}},
            request_id="health-call-request-123",
        )
        tool_payload = json.loads(call["result"]["content"][0]["text"])
        self.assertEqual(response.status_code, 200)
        self.assertFalse(call["result"]["isError"])
        self.assertTrue(tool_payload["success"])
        self.assertEqual(tool_payload["operation"], "get_server_health")
        self.assertEqual(tool_payload["request_id"], "health-call-request-123")

    def test_dashboard_reads_call_through_real_mcp_with_bounded_audit(self):
        initialized = self.initialize(f"/{SECRET}/mcp")
        self.assertEqual(initialized.status_code, 200)
        from hamcp640_support import native_dashboard

        with native_dashboard() as socket:
            response, listing = self.rpc(
                "tools/call",
                {"name": "list_dashboards", "arguments": {"limit": 10}},
                request_id="dashboard-list-request-123",
            )
            list_payload = json.loads(listing["result"]["content"][0]["text"])
            response2, config = self.rpc(
                "tools/call",
                {
                    "name": "get_dashboard_config",
                    "arguments": {
                        "url_path": "fixture-dashboard",
                        "force_reload": True,
                    },
                },
                request_id="dashboard-config-request-123",
            )
            config_payload = json.loads(config["result"]["content"][0]["text"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response2.status_code, 200)
        self.assertTrue(list_payload["success"])
        self.assertTrue(config_payload["success"])
        self.assertEqual(list_payload["metadata"]["data_providers"], ["direct_ha_api"])
        self.assertRegex(config_payload["data"]["config_hash"], r"^[0-9a-f]{16}$")
        self.assertRegex(
            config_payload["data"]["engineering_config_hash"],
            r"^[0-9a-f]{64}$",
        )
        self.assertEqual(
            config_payload["data"]["engineering_config_hash"],
            _engineering_config_hash(config_payload["data"]["configuration"]),
        )
        self.assertEqual([call[0] for call in socket.calls], ["command", "command", "batch"])
        list_audit = self.audit_record("dashboard-list-request-123")
        config_audit = self.audit_record("dashboard-config-request-123")
        self.assertEqual(list_audit["access"], "read")
        self.assertEqual(config_audit["access"], "read")
        self.assertEqual(
            config_audit["parameters"],
            {
                "force_reload": True,
                "provider": "direct_ha_api",
                "url_path": "fixture-dashboard",
                # HAMCP-594 (Q-E): the slice inputs, null when not given.
                "view": None,
                "card_path": None,
            },
        )
        audit_text = json.dumps([list_audit, config_audit])
        self.assertNotIn("synthetic-fastmcp-dashboard-secret", audit_text)

    def test_entity_dependency_analysis_calls_through_real_mcp(self):
        initialized = self.initialize(f"/{SECRET}/mcp")
        self.assertEqual(initialized.status_code, 200)
        previous = DEPENDENCY_ANALYSIS.service
        DEPENDENCY_ANALYSIS.service = FakeDependencyService()
        request_id = "dependency-analysis-request-123"
        try:
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "entity_dependency_analysis",
                    "arguments": {"entity_id": "sensor.removed_sensor"},
                },
                request_id=request_id,
            )
        finally:
            DEPENDENCY_ANALYSIS.service = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertFalse(payload["data"]["target"]["entity_exists"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(audit["tool_name"], "entity_dependency_analysis")
        self.assertEqual(audit["operation_category"], "analysis")
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["result_status"], "partial")
        self.assertEqual(audit["resource_ids"]["entity_id"], "sensor.removed_sensor")
        self.assertNotIn("findings", json.dumps(audit))

    def test_automation_reliability_analysis_calls_through_real_mcp_without_auditing_evidence(self):
        previous = RELIABILITY_ANALYSIS.service
        RELIABILITY_ANALYSIS.service = FakeReliabilityService()
        request_id = "reliability-analysis-request-123"
        try:
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "automation_reliability_analysis",
                    "arguments": {
                        "automation_id": "reliability_fixture",
                        "lookback_hours": 24,
                        "trace_limit": 5,
                        "detail_level": "standard",
                        "limit": 10,
                    },
                },
                request_id=request_id,
            )
        finally:
            RELIABILITY_ANALYSIS.service = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(payload["metadata"]["routing"]["classification"], "engineering_native")
        self.assertEqual(payload["metadata"]["routing"]["provider"], "engineering")
        self.assertEqual(audit["tool_name"], "automation_reliability_analysis")
        self.assertEqual(audit["operation_category"], "analysis")
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["result_status"], "partial")
        self.assertEqual(audit["resource_ids"], {"automation_id": "reliability_fixture"})
        audit_text = json.dumps(audit)
        self.assertNotIn("findings", audit_text)
        self.assertNotIn("evidence", audit_text)
        self.assertNotIn("configuration_fingerprint", audit_text)

    def test_incident_correlation_calls_through_real_mcp_with_bounded_audit(self):
        previous = INCIDENT_CORRELATION.service
        INCIDENT_CORRELATION.service = FakeIncidentService()
        request_id = "incident-correlation-request-123"
        raw_cursor = "signed-cursor-must-not-be-audited"
        try:
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "incident_correlation",
                    "arguments": {
                        "focus_entity_id": "sensor.incident_fixture",
                        "automation_id": "incident_automation",
                        "related_entity_ids": ["binary_sensor.related"],
                        "lookback_hours": 24,
                        "correlation_window_minutes": 10,
                        "trace_limit": 5,
                        "detail_level": "standard",
                        "limit": 2,
                        "cursor": raw_cursor,
                    },
                },
                request_id=request_id,
            )
        finally:
            INCIDENT_CORRELATION.service = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["capability_classification"], "beta_native")
        self.assertTrue(audit["parameters"]["cursor_present"])
        self.assertEqual(audit["parameters"]["related_entity_count"], 1)
        audit_text = json.dumps(audit)
        self.assertNotIn(raw_cursor, audit_text)
        self.assertNotIn("incident-evidence-safe", audit_text)
        self.assertNotIn("bounded evidence", audit_text)

    def test_handoff_generation_calls_through_real_mcp_with_bounded_audit(self):
        request_id = "handoff-generation-request-123"
        response, call = self.rpc(
            "tools/call",
            {
                "name": "handoff_generation",
                "arguments": {
                    "handoff_type": "system_status",
                    "include_runtime_health": False,
                    "include_governance_context": False,
                    "include_dependency_context": False,
                    "include_integrity_context": False,
                    "include_reliability_context": False,
                    "include_incident_context": False,
                    "include_recommendations": True,
                    "output_format": "both",
                    "limit": 10,
                },
            },
            request_id=request_id,
        )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "handoff_generation")
        self.assertIn("rendered_markdown", payload["data"])
        self.assertFalse(payload["data"]["authorization_boundaries"]["handoff_is_authorization"])
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["capability_classification"], "beta_native")
        self.assertEqual(audit["parameters"]["focus_entity_count"], 0)
        self.assertFalse(audit["parameters"]["cursor_present"])
        audit_text = json.dumps(audit)
        self.assertNotIn("rendered_markdown", audit_text)
        self.assertNotIn("handoff_items", audit_text)
        self.assertNotIn("evidence_references", audit_text)

    def test_change_impact_analysis_calls_through_real_mcp_without_auditing_evidence(self):
        previous = CHANGE_IMPACT_ANALYSIS.service
        CHANGE_IMPACT_ANALYSIS.service = FakeImpactService()
        request_id = "change-impact-analysis-request-123"
        try:
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "change_impact_analysis",
                    "arguments": {
                        "entity_id": "sensor.impact_fixture",
                        "operation": "remove_entity",
                        "source_types": ["automation", "blueprint"],
                        "detail_level": "standard",
                        "limit": 20,
                    },
                },
                request_id=request_id,
            )
        finally:
            CHANGE_IMPACT_ANALYSIS.service = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(
            payload["metadata"]["routing"]["classification"],
            "engineering_native",
        )
        self.assertEqual(payload["metadata"]["routing"]["provider"], "engineering")
        self.assertEqual(audit["tool_name"], "change_impact_analysis")
        self.assertEqual(audit["operation_category"], "analysis")
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["result_status"], "partial")
        self.assertEqual(
            audit["resource_ids"], {"entity_id": "sensor.impact_fixture"}
        )
        self.assertNotIn("cursor", audit["parameters"])
        audit_text = json.dumps(audit)
        self.assertNotIn("impact-safe", audit_text)
        self.assertNotIn("impact-evidence-safe", audit_text)
        self.assertNotIn("Bounded evidence", audit_text)

    def test_change_impact_validation_details_and_audit_are_safe_through_real_mcp(self):
        impact_service = CHANGE_IMPACT_ANALYSIS.require()
        request_id = "change-impact-validation-request-123"
        snapshot_count = len(impact_service.pagination_snapshots._values)
        upstream = AsyncMock(side_effect=AssertionError("upstream must not run"))
        with patch.object(impact_service.provider, "fetch", new=upstream):
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "change_impact_analysis",
                    "arguments": {
                        "entity_id": "sensor.impact_fixture",
                        "operation": "rename_entity",
                    },
                },
                request_id=request_id,
            )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(payload["details"]["field"], "replacement_entity_id")
        self.assertEqual(payload["details"]["reason"], "required_for_rename")
        coverage = payload["metadata"]["source_coverage"][0]
        self.assertEqual(coverage["failure_category"], "request_validation")
        self.assertFalse(coverage["upstream_attempted"])
        upstream.assert_not_awaited()
        self.assertEqual(
            len(impact_service.pagination_snapshots._values), snapshot_count
        )
        self.assertEqual(audit["result_status"], "failure")
        self.assertEqual(audit["error_code"], "invalid_request")
        self.assertNotIn("cursor", audit["parameters"])
        self.assertNotIn(SECRET, json.dumps(audit))

    def test_configuration_integrity_analysis_calls_through_real_mcp(self):
        previous = CONFIGURATION_INTEGRITY_ANALYSIS.service
        CONFIGURATION_INTEGRITY_ANALYSIS.service = FakeIntegrityService()
        request_id = "configuration-integrity-request-123"
        try:
            response, call = self.rpc(
                "tools/call",
                {
                    "name": "configuration_integrity_analysis",
                    "arguments": {
                        "source_types": ["automation"],
                        "finding_types": ["missing_entity_reference"],
                        "include_orphan_candidates": False,
                        "detail_level": "standard",
                        "limit": 20,
                    },
                },
                request_id=request_id,
            )
        finally:
            CONFIGURATION_INTEGRITY_ANALYSIS.service = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(payload["metadata"]["routing"]["provider"], "engineering")
        self.assertEqual(audit["tool_name"], "configuration_integrity_analysis")
        self.assertEqual(audit["operation_category"], "analysis")
        self.assertEqual(audit["access"], "read")
        self.assertEqual(audit["result_status"], "partial")
        self.assertEqual(audit["parameters"]["cursor_present"], False)
        audit_text = json.dumps(audit)
        self.assertNotIn("integrity-safe", audit_text)
        self.assertNotIn("Synthetic bounded integrity warning", audit_text)

    def test_exact_entity_direct_provider_routes_via_real_mcp(self):
        request_id = "direct-provider-integration-123"
        entity = {"entity_id": "sensor.facilitated", "state": "ready", "attributes": {}}
        # HAMCP-541 Q19(a): the state read, then one GET /config for the zone.
        with patch.object(compatibility, "rest", new=AsyncMock(side_effect=[entity, {"time_zone": "UTC"}])) as direct:
            response, call = self.rpc(
                "tools/call",
                {"name": "get_entity", "arguments": {"entity_id": "sensor.facilitated"}},
                request_id=request_id,
            )
        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["data"]["state"], "ready")
        self.assertEqual(payload["metadata"]["routing"]["provider"], "direct_ha_api")
        self.assertEqual(payload["metadata"]["routing"]["classification"], "transitional_direct")
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(
            [(awaited.args[0], str(awaited.args[1])) for awaited in direct.await_args_list],
            [("GET", "/states/sensor.facilitated"), ("GET", "/config")],
        )

    def test_entity_search_routes_direct_via_real_mcp_when_standard_is_unavailable(self):
        request_id = "direct-search-provider-integration-123"
        gateway = StandardHaMcpGateway()
        self.assertFalse(gateway.available)
        previous = CANONICAL_DISPATCHER.standard_provider
        CANONICAL_DISPATCHER.standard_provider = gateway
        states = [
            {
                "entity_id": "cover.garage",
                "state": "closed",
                "attributes": {"friendly_name": "Garage Door", "arbitrary": "omit"},
            }
        ]
        try:
            with patch.object(gateway, "fetch", new=AsyncMock()) as standard, patch.object(
                compatibility, "rest", new=AsyncMock(return_value=states)
            ) as direct:
                response, call = self.rpc(
                    "tools/call",
                    {
                        "name": "search_entities",
                        "arguments": {"query": "garage", "domain": "cover", "limit": 10},
                    },
                    request_id=request_id,
                )
        finally:
            CANONICAL_DISPATCHER.standard_provider = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["data"]["count"], 1)
        self.assertFalse(payload["data"]["truncated"])
        self.assertEqual(payload["metadata"]["routing"]["provider"], "direct_ha_api")
        self.assertEqual(payload["metadata"]["routing"]["classification"], "transitional_direct")
        self.assertEqual(
            payload["metadata"]["routing"]["direct_access_policy"]["policy_id"],
            "bounded_entity_state_search",
        )
        self.assertNotEqual(payload.get("error_code"), "provider_unavailable")
        self.assertEqual(payload["request_id"], request_id)
        direct.assert_awaited_once_with("GET", "/states")
        standard.assert_not_awaited()

    def test_system_log_payload_is_sanitized_before_response_logging_and_audit(self):
        request_id = "beta11-system-log-audit-123"
        synthetic_secret = "synthetic-beta11-log-secret-value"
        system_log = [
            {
                "timestamp": 1_789_000_000.0,
                "name": "homeassistant.components.synthetic",
                "level": "ERROR",
                "message": [f"Authorization: Bearer {synthetic_secret}"],
                "exception": f"/api/webhook/{synthetic_secret}",
                "count": 1,
                "source": ["components/synthetic/__init__.py", 42],
            }
        ]
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("ha_mcp_engineering.gateway")
        previous = (logger.handlers, logger.level, logger.propagate)
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            with patch.object(
                compatibility, "ws_command", new=AsyncMock(return_value=system_log)
            ):
                _, call = self.rpc(
                    "tools/call",
                    {"name": "get_error_log", "arguments": {"tail_lines": 50}},
                    request_id=request_id,
                )
        finally:
            logger.handlers, logger.level, logger.propagate = previous
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        response_text = json.dumps(payload)
        audit_text = json.dumps(audit)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["data"]["redaction_applied"])
        self.assertNotIn(synthetic_secret, response_text)
        self.assertNotIn(synthetic_secret, stream.getvalue())
        self.assertNotIn(synthetic_secret, audit_text)
        self.assertNotIn("message", audit_text)
        self.assertEqual(audit["parameters"], {"argument_fields": ["tail_lines"]})
        self.assertEqual(audit["request_id"], request_id)

    def test_governance_tools_call_end_to_end_through_real_mcp(self):
        initialized = self.initialize(f"/{SECRET}/mcp")
        self.assertEqual(initialized.status_code, 200)
        service = GOVERNANCE.require()
        previous_gateway = service.gateway
        synthetic_gateway = FakeGovernanceGateway()
        service.gateway = synthetic_gateway
        previous_f3_gateways = []
        for adapter in service.f3_runtime._configuration_adapters.values():
            # HAMCP-298: a created-object delete adapter reaches the same
            # audited gateway through its closed five-call view.
            audited = adapter.gateway
            if not hasattr(audited, "delegate"):
                audited = audited._gateway
            previous_f3_gateways.append((audited, audited.delegate._gateway))
            audited.delegate._gateway = synthetic_gateway
        try:
            proposed = {
                "alias": "Governance fixture",
                "description": "MCP-governed update",
                "trigger": [{"platform": "state", "entity_id": "binary_sensor.example"}],
                "condition": [],
                "action": [{"service": "notify.example", "data": {"message": "before"}}],
                "mode": "single",
            }
            _, create_call = self.rpc(
                "tools/call",
                {
                    "name": "create_change_plan",
                    "arguments": {
                        "title": "MCP governance integration",
                        "description": "Safe fixture",
                        "operation": "update_automation",
                        "automation_id": "mcp_governance_test",
                        "proposed_config": proposed,
                    },
                },
                request_id="governance-create-123",
            )
            created = json.loads(create_call["result"]["content"][0]["text"])
            self.assertTrue(created["success"])
            plan_id = created["data"]["plan_id"]
            plan_hash = created["data"]["plan_hash"]
            create_audit = self.audit_record("governance-create-123")
            self.assertEqual(create_audit["access"], "proposal")
            self.assertEqual(
                create_audit["analysis_summary"]["operation_class"],
                "proposal",
            )
            self.assertEqual(
                set(create_audit["parameters"]),
                {"automation_id", "operation"},
            )
            self.assertNotIn("MCP-governed update", json.dumps(create_audit))
            self.assertNotIn(SECRET, json.dumps(create_audit))

            calls = [
                ("get_change_plan", {"plan_id": plan_id}),
                ("list_change_plans", {"status": "awaiting_approval", "limit": 10}),
                ("approve_change_plan", {"plan_id": plan_id, "expected_plan_hash": plan_hash}),
            ]
            for index, (name, arguments) in enumerate(calls):
                _, call = self.rpc(
                    "tools/call",
                    {"name": name, "arguments": arguments},
                    request_id=f"governance-call-{index}-123",
                )
                payload = json.loads(call["result"]["content"][0]["text"])
                self.assertTrue(payload["success"], (name, payload))

            approval_request = payload["data"]
            self.assertEqual(approval_request["status"], "approval_pending")
            _, csrf = asyncio.run(
                service.issue_external_csrf(plan_id, approval_request["challenge_id"])
            )
            asyncio.run(
                service.decide_external_approval(
                    plan_id=plan_id,
                    challenge_id=approval_request["challenge_id"],
                    expected_plan_hash=plan_hash,
                    approval_kind="apply",
                    csrf_nonce=csrf,
                    decision="approve",
                    approver_principal="home_assistant_admin_ingress:integration-test",
                )
            )
            _, apply_call = self.rpc(
                "tools/call",
                {"name": "apply_change_plan", "arguments": {"plan_id": plan_id, "expected_plan_hash": plan_hash}},
                request_id="governance-apply-123",
            )
            self.assertTrue(json.loads(apply_call["result"]["content"][0]["text"])["success"])

            _, rollback_request_call = self.rpc(
                "tools/call",
                {"name": "rollback_change", "arguments": {"plan_id": plan_id}},
                request_id="governance-rollback-request-123",
            )
            rollback_request = json.loads(rollback_request_call["result"]["content"][0]["text"])
            self.assertTrue(rollback_request["success"])
            rollback_hash = rollback_request["data"]["plan_hash"]
            rollback_plan_id = rollback_request["data"]["rollback_plan_id"]

            _, approval_call = self.rpc(
                "tools/call",
                {"name": "approve_change_plan", "arguments": {"plan_id": rollback_plan_id, "expected_plan_hash": rollback_hash}},
                request_id="governance-rollback-approve-123",
            )
            rollback_approval = json.loads(approval_call["result"]["content"][0]["text"])
            self.assertTrue(rollback_approval["success"])
            rollback_pending = rollback_approval["data"]
            _, csrf = asyncio.run(
                service.issue_external_csrf(
                    rollback_plan_id, rollback_pending["challenge_id"]
                )
            )
            asyncio.run(
                service.decide_external_approval(
                    plan_id=rollback_plan_id,
                    challenge_id=rollback_pending["challenge_id"],
                    expected_plan_hash=rollback_hash,
                    approval_kind="apply",
                    csrf_nonce=csrf,
                    decision="approve",
                    approver_principal="home_assistant_admin_ingress:integration-test",
                )
            )
            _, rollback_call = self.rpc(
                "tools/call",
                {"name": "apply_change_plan", "arguments": {"plan_id": rollback_plan_id, "expected_plan_hash": rollback_hash}},
                request_id="governance-rollback-apply-123",
            )
            self.assertTrue(json.loads(rollback_call["result"]["content"][0]["text"])["success"])
        finally:
            for audited, gateway in previous_f3_gateways:
                audited.delegate._gateway = gateway
            service.gateway = previous_gateway

    def test_governance_input_schemas_are_intentional(self):
        tools = {tool.name: tool.parameters for tool in registered_tools(get_registered_server()).values()}
        expected_properties = {
            "create_backup_plan": {"backup_name", "expiration_minutes"},
            "create_reload_plan": {
                "reload_target",
                "expiration_minutes",
            },
            "create_config_entry_reload_plan": {
                "entry_id",
                "expiration_minutes",
            },  # HAMCP-644 D22
            "create_helper_state_plan": {
                "entity_id",
                "desired_state",
                "expiration_minutes",
            },
            "create_addon_restart_plan": {
                "addon_slug",
                "expiration_minutes",
            },
            "create_home_assistant_restart_plan": {
                "expiration_minutes",
            },
            "create_change_plan": {"title", "description", "operation", "automation_id", "proposed_config", "expiration_minutes", "caller_context"},
            "create_configuration_plan": {"title", "description", "operations", "expiration_minutes", "caller_context"},
            "get_change_plan": {
                "plan_id",
                "detail_section",
                "cursor",
                "page_size",
            },
            "list_change_plans": {"status", "limit", "cursor"},  # + HAMCP-528
            "approve_change_plan": {"plan_id", "expected_plan_hash", "approval_note"},
            "apply_change_plan": {"plan_id", "expected_plan_hash"},
            "rollback_change": {"plan_id", "expected_plan_hash"},
        }
        for name, properties in expected_properties.items():
            self.assertEqual(set(tools[name]["properties"]), properties)
        plan_read = tools["get_change_plan"]
        self.assertEqual(plan_read["required"], ["plan_id"])
        self.assertEqual(
            plan_read["properties"]["detail_section"]["enum"],
            ["summary", "obligation_evidence", "downstream_profiles"],
        )
        self.assertEqual(
            plan_read["properties"]["detail_section"]["default"],
            "summary",
        )
        self.assertEqual(plan_read["properties"]["cursor"]["maxLength"], 2048)
        self.assertEqual(plan_read["properties"]["page_size"]["minimum"], 1)
        self.assertEqual(plan_read["properties"]["page_size"]["maximum"], 100)

    def test_missing_addon_proposal_audit_is_bounded_domain_outcome(self):
        # HAMCP-437 I2a-D: the reviewed 9.2.0 catalog (the 7.14.2 row is
        # retired); the empty inventory carries the structured envelope.
        from tests.test_hamcp401_lifecycle_9_2_0 import catalog_920

        inventory = {
            "success": True,
            "addons": [],
            "summary": {
                "total_installed": 0,
                "running": 0,
                "stopped": 0,
                "updates_available": 0,
            },
        }

        class MissingAddonTransport:
            def __init__(self):
                self.catalog = catalog_920()
                self.calls = []

            async def discover(self):
                return self.catalog

            async def execute_read(
                self,
                tool_name,
                arguments,
                *,
                timeout_seconds,
                catalog_validator,
                before_dispatch=None,
            ):
                del timeout_seconds
                catalog_validator(self.catalog)
                if before_dispatch is not None:
                    prepared = before_dispatch()
                    if inspect.isawaitable(prepared):
                        await prepared
                self.calls.append((tool_name, copy.deepcopy(arguments)))
                return McpReadResult(
                    protocol_version=self.catalog.protocol_version,
                    server_name=self.catalog.server_name,
                    server_version=self.catalog.server_version,
                    call_result={
                        "content": [
                            {"type": "text", "text": json.dumps(inventory)}
                        ],
                        "structuredContent": copy.deepcopy(inventory),
                        "isError": False,
                    },
                    connection_latency_ms=1.0,
                    tool_call_latency_ms=1.0,
                )

        async def self_identity():
            return SupervisorSelfAddonIdentity(
                slug="df26dea6_hass_mcp_engineering_beta",
                name="HA MCP Engineering Server Beta",
                version="2.1.1-beta.2",
                repository="df26dea6",
            )

        service = GOVERNANCE.require()
        previous_gateway = service.lifecycle_gateway
        transport = MissingAddonTransport()
        provider = ReviewedOperationalLifecycleProvider()
        provider.configure(
            replace(
                beta_settings(
                    str(Path(self.tempdir.name) / "audit.jsonl")
                ),
                upstream_dashboard_mcp_url=(
                    "http://ha-mcp:9583/"
                    "synthetic-fastmcp-dashboard-secret/mcp"
                ),
            ),
            transport=transport,
        )
        asyncio.run(provider.probe("restart_addon"))
        service.lifecycle_gateway = OperationalLifecycleGateway(
            provider,
            None,
            None,
            configuration_validator=AsyncMock(),
            runtime_snapshot=lambda: {},
            process_instance_id="missing-addon-process",
            self_addon_identity_resolver=self_identity,
        )
        self.addCleanup(
            setattr,
            service,
            "lifecycle_gateway",
            previous_gateway,
        )
        governance_before = service.health_summary()
        approval_keys = {
            "pending_challenge_count",
            "plans_with_pending_external_challenge",
            "externally_approved_plans",
            "granted_approval_count",
            "rejected_approval_count",
            "expired_challenge_count",
            "invalidated_challenge_count",
            "approval_consumption_count",
        }
        approvals_before = {
            key: governance_before[key] for key in approval_keys
        }
        provider_before = copy.deepcopy(
            governance_before["operational_administration"][
                "lifecycle_provider"
            ]
        )
        restart_counters_before = copy.deepcopy(
            governance_before["operational_administration"][
                "operations"
            ]["restart_addon"]
        )
        metrics_before = METRICS.snapshot()
        domain_before = Counter(
            metrics_before["domain_outcome_counts"]
        )
        routing_failures_before = Counter(
            metrics_before["provider_routing"][
                "provider_operational_failures"
            ]
        )
        _, call = self.rpc(
            "tools/call",
            {
                "name": "create_addon_restart_plan",
                "arguments": {
                    "addon_slug": "ha_mcp"
                },
            },
            request_id="missing-addon-proposal-123",
        )

        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "addon_not_found")
        self.assertFalse(payload["retryable"])
        self.assertEqual(
            payload["metadata"]["classification"], "domain_outcome"
        )
        self.assertEqual(
            payload["metadata"]["completeness"], "not_found"
        )
        coverage = payload["metadata"]["source_coverage"][0]
        self.assertEqual(
            coverage["provider"], "upstream_operational_lifecycle"
        )
        self.assertEqual(
            coverage["source_type"], "installed_addon_inventory"
        )
        self.assertEqual(coverage["completeness"], "not_found")
        self.assertEqual(
            coverage["failure_category"],
            "domain_outcome_addon_not_found",
        )
        self.assertTrue(coverage["upstream_attempted"])
        self.assertFalse(coverage["fallback_occurred"])
        self.assertTrue(payload["timing"]["upstream_attempted"])
        self.assertEqual(payload["timing"]["upstream_request_count"], 1)
        self.assertEqual(
            transport.calls,
            [
                (
                    APP_READ_TOOL,
                    {"source": "installed", "include_stats": False},
                )
            ],
        )

        _, health_call = self.rpc(
            "tools/call",
            {
                "name": "get_server_health",
                "arguments": {"check_ha": False},
            },
            request_id="missing-addon-health-123",
        )
        health = json.loads(
            health_call["result"]["content"][0]["text"]
        )["data"]
        governance_after = health["governance"]
        provider_after = governance_after[
            "operational_administration"
        ]["lifecycle_provider"]
        metrics_after = METRICS.snapshot()
        self.assertEqual(
            health["domain_outcome_counts"].get(
                "addon_not_found", 0
            )
            - domain_before["addon_not_found"],
            1,
        )
        self.assertEqual(
            Counter(
                metrics_after["provider_routing"][
                    "provider_operational_failures"
                ]
            ),
            routing_failures_before,
        )
        self.assertEqual(
            provider_after["failure_counts"],
            provider_before["failure_counts"],
        )
        self.assertEqual(
            provider_after["operational_status"],
            provider_before["operational_status"],
        )
        self.assertTrue(provider_after["configured"])
        self.assertEqual(
            provider_after["selected_compatibility_entry_id"],
            provider_before["selected_compatibility_entry_id"],
        )
        self.assertEqual(
            provider_after["observed_upstream_version"],
            provider_before["observed_upstream_version"],
        )
        self.assertEqual(
            provider_after["domain_outcome_counts"].get(
                "addon_not_found", 0
            )
            - provider_before["domain_outcome_counts"].get(
                "addon_not_found", 0
            ),
            1,
        )
        self.assertEqual(
            governance_after["total_plans"],
            governance_before["total_plans"],
        )
        self.assertEqual(
            {
                key: governance_after[key] for key in approval_keys
            },
            approvals_before,
        )
        self.assertEqual(
            provider_after["dispatch_counts"],
            provider_before["dispatch_counts"],
        )
        self.assertEqual(
            provider_after["fallback_count"],
            provider_before["fallback_count"],
        )
        self.assertEqual(
            governance_after["operational_administration"][
                "operations"
            ]["restart_addon"],
            restart_counters_before,
        )
        record = self.audit_record("missing-addon-proposal-123")
        self.assertEqual(record["access"], "proposal")
        self.assertEqual(record["error_code"], "addon_not_found")
        self.assertEqual(
            record["parameters"], {"acknowledged": False, "action": "restart"}
        )
        self.assertEqual(
            record["analysis_summary"],
            {
                "operation_class": "proposal",
                "outcome_class": "domain_outcome",
            },
        )
        self.assertEqual(record["resource_ids"], {"addon_slug": "ha_mcp"})
        self.assertNotIn("plan_id", record["resource_ids"])

    def test_ambiguous_self_addon_proposal_audit_fails_closed(self):
        class AmbiguousSelfGateway:
            async def planning_evidence(self, _operation, _target, **_kwargs):
                raise LifecycleGatewayError(
                    "self_addon_identity_unavailable"
                )

        service = GOVERNANCE.require()
        previous_gateway = service.lifecycle_gateway
        plan_count = len(service.repository.list())
        try:
            service.lifecycle_gateway = AmbiguousSelfGateway()
            _, call = self.rpc(
                "tools/call",
                {
                    "name": "create_addon_restart_plan",
                    "arguments": {
                        "addon_slug": (
                            "df26dea6_hass_mcp_engineering_beta"
                        )
                    },
                },
                request_id="ambiguous-self-proposal-123",
            )
        finally:
            service.lifecycle_gateway = previous_gateway

        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertFalse(payload["success"])
        self.assertEqual(
            payload["error_code"],
            "self_addon_identity_unavailable",
        )
        # HAMCP-644: planning refusals name their classified reason and stage.
        self.assertEqual(
            payload["details"]["failure_category"],
            "self_addon_identity_unavailable",
        )
        self.assertEqual(payload["details"]["failure_stage"], "planning")
        self.assertIs(payload["details"]["provider_dispatch_occurred"], False)
        self.assertIs(payload["details"]["fallback_occurred"], False)
        self.assertEqual(len(service.repository.list()), plan_count)
        record = self.audit_record("ambiguous-self-proposal-123")
        self.assertEqual(record["access"], "proposal")
        self.assertEqual(
            record["error_code"],
            "self_addon_identity_unavailable",
        )
        self.assertEqual(
            record["parameters"], {"acknowledged": False, "action": "restart"}
        )
        self.assertEqual(
            record["analysis_summary"],
            {"operation_class": "proposal"},
        )
        self.assertEqual(
            record["resource_ids"],
            {"addon_slug": "df26dea6_hass_mcp_engineering_beta"},
        )

    def test_unknown_plan_ids_map_to_not_found_across_governance_tools(self):
        plan_id = "0" * 32
        service = GOVERNANCE.require()
        storage_before = service.repository.health()
        errors_before = Counter(METRICS.snapshot()["recent_error_counts"])
        cases = (
            ("get_change_plan", {"plan_id": plan_id}),
            ("approve_change_plan", {"plan_id": plan_id, "expected_plan_hash": "1" * 64}),
            ("apply_change_plan", {"plan_id": plan_id}),
            ("rollback_change", {"plan_id": plan_id}),
        )
        for index, (tool_name, arguments) in enumerate(cases):
            request_id = f"missing-plan-{index}-123"
            _, call = self.rpc(
                "tools/call",
                {"name": tool_name, "arguments": arguments},
                request_id=request_id,
            )
            payload = json.loads(call["result"]["content"][0]["text"])
            audit = self.audit_record(request_id)
            self.assertFalse(payload["success"])
            self.assertEqual(payload["error_code"], "change_plan_not_found")
            self.assertFalse(payload["retryable"])
            self.assertEqual(payload["request_id"], request_id)
            self.assertEqual(audit["result_status"], "failure")
            self.assertEqual(audit["error_code"], "change_plan_not_found")
        storage_after = service.repository.health()
        self.assertEqual(storage_after["write_failures"], storage_before["write_failures"])
        self.assertEqual(storage_after["corruption_count"], storage_before["corruption_count"])
        errors_after = Counter(METRICS.snapshot()["recent_error_counts"])
        self.assertEqual(
            errors_after["change_plan_storage_error"],
            errors_before["change_plan_storage_error"],
        )
        self.assertEqual(
            errors_after["change_plan_not_found"] - errors_before["change_plan_not_found"],
            len(cases),
        )
        _, health_call = self.rpc(
            "tools/call",
            {"name": "get_server_health", "arguments": {"check_ha": False}},
            request_id="missing-plan-health-123",
        )
        health = json.loads(health_call["result"]["content"][0]["text"])["data"]
        self.assertEqual(health["governance"]["storage_status"], "healthy")
        self.assertEqual(
            health["governance"]["storage"]["write_failures"],
            storage_before["write_failures"],
        )

    def _create_plan_through_mcp(self, automation_id, request_id, session):
        proposed = {
            "alias": "Beta 5 create probe",
            "trigger": [{"platform": "state", "entity_id": "binary_sensor.example"}],
            "condition": [],
            "action": [{"service": "notify.example", "data": {"message": "safe fixture"}}],
            "mode": "single",
        }
        with patch(
            "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
            return_value=session,
        ):
            return self.rpc(
                "tools/call",
                {
                    "name": "create_change_plan",
                    "arguments": {
                        "title": "Beta 5 create probe",
                        "description": "Safe regression fixture",
                        "operation": "create_automation",
                        "automation_id": automation_id,
                        "proposed_config": proposed,
                    },
                },
                request_id=request_id,
            )

    def test_absent_create_id_is_success_and_audit_is_success(self):
        request_id = "create-id-absent-request-123"
        errors_before = Counter(METRICS.snapshot()["recent_error_counts"])
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        loggers = [
            logging.getLogger("ha_mcp_engineering.gateway"),
            logging.getLogger("ha_mcp_engineering.governance"),
        ]
        previous = [(logger.handlers, logger.level, logger.propagate) for logger in loggers]
        for logger in loggers:
            logger.handlers = [handler]
            logger.setLevel(logging.INFO)
            logger.propagate = False
        try:
            _, call = self._create_plan_through_mcp(
                "beta5_absent_create", request_id, FakeSession(404)
            )
        finally:
            for logger, state in zip(loggers, previous):
                logger.handlers, logger.level, logger.propagate = state
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["request_id"], request_id)
        self.assertEqual(audit["result_status"], "success")
        self.assertIsNone(audit["error_code"])
        plan = GOVERNANCE.require().repository.get(payload["data"]["plan_id"])
        self.assertEqual(plan.status.value, "awaiting_approval")
        self.assertEqual(plan.events[-1].event, "change_plan_created")
        self.assertEqual(plan.events[-1].result_status, "success")
        self.assertEqual(plan.events[-1].request_id, request_id)
        self.assertIn(request_id, stream.getvalue())
        errors_after = Counter(METRICS.snapshot()["recent_error_counts"])
        self.assertEqual(
            errors_after["automation_not_found"],
            errors_before["automation_not_found"],
        )

    def test_existing_create_id_is_configuration_conflict(self):
        request_id = "create-id-collision-request-123"
        _, call = self._create_plan_through_mcp(
            "beta5_existing_create", request_id, FakeSession(200, '{"alias":"Already exists"}')
        )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "configuration_conflict")
        self.assertEqual(audit["error_code"], "configuration_conflict")
        self.assertEqual(audit["result_status"], "failure")

    def test_create_probe_upstream_500_is_real_api_failure(self):
        request_id = "create-id-upstream-500-request-123"
        _, call = self._create_plan_through_mcp(
            "beta5_upstream_failure", request_id, FakeSession(500)
        )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "home_assistant_api_error")
        self.assertEqual(audit["error_code"], "home_assistant_api_error")

    def test_create_probe_malformed_success_response_is_failure(self):
        request_id = "create-id-malformed-request-123"
        _, call = self._create_plan_through_mcp(
            "beta5_malformed_response", request_id, FakeSession(200, "not-json")
        )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "home_assistant_api_error")
        self.assertEqual(audit["error_code"], "home_assistant_api_error")

    def test_exact_entity_404_is_correlated_and_audited(self):
        request_id = "entity-404-request-123"
        errors_before = Counter(METRICS.snapshot()["recent_error_counts"])
        provider_before = Counter(
            METRICS.snapshot()["provider_routing"]["failures_by_provider"]
        )
        provider_requests_before = Counter(
            METRICS.snapshot()["provider_routing"]["requests_by_provider"]
        )
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("ha_mcp_engineering.gateway")
        old_handlers = logger.handlers
        old_level = logger.level
        old_propagate = logger.propagate
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            with patch(
                "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                return_value=FakeSession(404),
            ):
                response, call = self.rpc(
                    "tools/call",
                    {
                        "name": "get_entity",
                        "arguments": {
                            "entity_id": "sensor.beta_smoke_test_nonexistent"
                        },
                    },
                    request_id=request_id,
                )
        finally:
            logger.handlers = old_handlers
            logger.setLevel(old_level)
            logger.propagate = old_propagate
        tool_payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertEqual(response.headers["x-request-id"], request_id)
        self.assertFalse(tool_payload["success"])
        self.assertEqual(tool_payload["error_code"], "entity_not_found")
        self.assertEqual(tool_payload["request_id"], request_id)
        self.assertEqual(audit["result_status"], "failure")
        self.assertEqual(audit["error_code"], "entity_not_found")
        self.assertEqual(audit["request_id"], request_id)
        self.assertIn(request_id, stream.getvalue())
        self.assertNotIn(SECRET, stream.getvalue())
        errors_after = Counter(METRICS.snapshot()["recent_error_counts"])
        provider_after = Counter(
            METRICS.snapshot()["provider_routing"]["failures_by_provider"]
        )
        provider_requests_after = Counter(
            METRICS.snapshot()["provider_routing"]["requests_by_provider"]
        )
        self.assertEqual(
            errors_after["entity_not_found"] - errors_before["entity_not_found"],
            1,
        )
        self.assertEqual(
            provider_after["direct_ha_api"] - provider_before["direct_ha_api"],
            0,
        )
        self.assertEqual(
            provider_requests_after["direct_ha_api"]
            - provider_requests_before["direct_ha_api"],
            1,
        )

    def test_invalid_entity_is_counted_once_without_upstream_access(self):
        request_id = "entity-invalid-request-123"
        errors_before = Counter(METRICS.snapshot()["recent_error_counts"])
        provider_before = Counter(
            METRICS.snapshot()["provider_routing"]["failures_by_provider"]
        )
        provider_requests_before = Counter(
            METRICS.snapshot()["provider_routing"]["requests_by_provider"]
        )
        with patch.object(compatibility, "rest", new=AsyncMock()) as direct:
            _, call = self.rpc(
                "tools/call",
                {"name": "get_entity", "arguments": {"entity_id": "../config"}},
                request_id=request_id,
            )
        payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        coverage = payload["metadata"]["source_coverage"][0]
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(payload["timing"]["home_assistant_ms"], 0.0)
        self.assertEqual(coverage["failure_category"], "request_validation")
        self.assertFalse(coverage["upstream_attempted"])
        self.assertEqual(audit["error_code"], "invalid_request")
        direct.assert_not_awaited()
        errors_after = Counter(METRICS.snapshot()["recent_error_counts"])
        provider_after = Counter(
            METRICS.snapshot()["provider_routing"]["failures_by_provider"]
        )
        provider_requests_after = Counter(
            METRICS.snapshot()["provider_routing"]["requests_by_provider"]
        )
        self.assertEqual(
            errors_after["invalid_request"] - errors_before["invalid_request"],
            1,
        )
        self.assertEqual(
            provider_after["direct_ha_api"] - provider_before["direct_ha_api"],
            0,
        )
        self.assertEqual(
            provider_requests_after["direct_ha_api"]
            - provider_requests_before["direct_ha_api"],
            0,
        )

    def test_invalid_handoff_does_not_become_engineering_provider_failure(self):
        request_id = "handoff-invalid-request-123"
        routing_before = copy.deepcopy(METRICS.snapshot()["provider_routing"])
        handoff_before = copy.deepcopy(METRICS.snapshot()["handoff_generation"])
        _, call = self.rpc(
            "tools/call",
            {
                "name": "handoff_generation",
                "arguments": {"handoff_type": "focused_review"},
            },
            request_id=request_id,
        )
        payload = json.loads(call["result"]["content"][0]["text"])
        routing_after = METRICS.snapshot()["provider_routing"]
        handoff_after = METRICS.snapshot()["handoff_generation"]
        audit = self.audit_record(request_id)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(payload["timing"]["home_assistant_request_count"], 0)
        self.assertFalse(payload["timing"]["upstream_attempted"])
        self.assertEqual(
            routing_before["requests_by_provider"],
            routing_after["requests_by_provider"],
        )
        self.assertEqual(
            routing_before["successful_requests_by_provider"],
            routing_after["successful_requests_by_provider"],
        )
        self.assertEqual(
            routing_before["failures_by_provider"],
            routing_after["failures_by_provider"],
        )
        self.assertEqual(
            handoff_after["source_failures"] - handoff_before["source_failures"],
            0,
        )
        self.assertEqual(audit["error_code"], "invalid_request")
        self.assertEqual(audit["ha_endpoint_categories"], [])

    def test_exact_entity_500_is_audited_as_upstream_failure(self):
        request_id = "entity-500-request-123"
        with patch(
            "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
            return_value=FakeSession(500),
        ):
            _, call = self.rpc(
                "tools/call",
                {"name": "get_entity", "arguments": {"entity_id": "sensor.fake"}},
                request_id=request_id,
            )
        tool_payload = json.loads(call["result"]["content"][0]["text"])
        audit = self.audit_record(request_id)
        self.assertFalse(tool_payload["success"])
        self.assertEqual(tool_payload["error_code"], "home_assistant_api_error")
        self.assertEqual(audit["result_status"], "failure")
        self.assertEqual(audit["error_code"], "home_assistant_api_error")

    def test_unauthenticated_root_paths_are_rejected(self):
        provider_before = METRICS.snapshot()["provider_routing"]
        for path in ("/mcp", "/mcp/"):
            with self.subTest(path=path):
                self.assertEqual(self.initialize(path).status_code, 404)
        provider_after = METRICS.snapshot()["provider_routing"]
        self.assertEqual(
            provider_before["requests_by_provider"],
            provider_after["requests_by_provider"],
        )
        self.assertEqual(
            provider_before["failures_by_provider"],
            provider_after["failures_by_provider"],
        )

    def test_secret_is_redacted_from_audit_records(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            audit = AuditLogger(str(path), SECRET)
            audit.write({"event": "auth_failure", "path": f"/{SECRET}x/mcp"})
            contents = path.read_text()
            self.assertNotIn(SECRET, contents)
            self.assertIn("[REDACTED:token]", contents)

    def test_startup_log_does_not_contain_secret(self):
        settings = beta_settings(str(Path(self.tempdir.name) / "startup-audit.jsonl"))
        output = io.StringIO()
        with patch("ha_mcp_engineering.application.load_settings", return_value=settings), patch(
            "ha_mcp_engineering.application._serve",
            new=AsyncMock(),
        ), redirect_stderr(output):
            from ha_mcp_engineering.application import main

            main()
        self.assertNotIn(SECRET, output.getvalue())
        self.assertIn('"event": "server_starting"', output.getvalue())


def tearDownModule():
    # HAMCP-288: create_application installs the process-wide secret-path
    # redaction; reset it so this module's synthetic upstream URL does not
    # redact another module's data in the same test process.
    _hamcp288_secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
