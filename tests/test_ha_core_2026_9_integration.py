"""Core 2026.9 source authority and production readmission integration tests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from jsonschema import validate
from mcp.server.fastmcp import FastMCP
from yarl import URL


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.ha_core_readmission import (  # noqa: E402
    CORE_2026_9_1_AUTHORITY,
    CORE_2026_9_AUTHORITY,
    CORE_CAPABILITY_PROFILES,
    DELEGATED_CORE_REQUIREMENTS,
    DEVICE_DEPENDENT_DELEGATED_TOOLS,
    CoreAuthoritySource,
    CoreAuthorityStatus,
    CoreDisposition,
    CoreReadmissionCoordinator,
    CoreRuntime,
    assess_device_entity_semantics,
    assess_device_registry,
    assess_ha_mcp_device_projection,
    compiled_exact_authority,
    delegated_requirements,
    f3_requirements,
    static_tool_requirements,
    stable_observation,
)
from ha_mcp_engineering.ha_core_readmission.device_registry import (  # noqa: E402
    MAX_DEVICE_RECORD_BYTES,
    MAX_DEVICE_RECORDS,
)
from ha_mcp_engineering.ha_core_readmission.source import (  # noqa: E402
    AUTOMATION_CONTRACT_PROBE_ENTITY_ID,
    MAX_CORE_PROBE_BYTES,
    AiohttpCoreSnapshotSource,
    capability_evidence_for_probes,
)
from ha_mcp_engineering.f3.contracts import (  # noqa: E402
    AdapterCapabilityDescriptor,
)
from ha_mcp_engineering.ha_core_readmission.coordinator import COUNT_SEMANTICS  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.models import MAX_REPORT_BYTES  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    CORE_RUNTIME_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.health import HealthRegistry  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    _CoreDispatchAuthorityGuard,
    _CoreVerificationAdapter,
)
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.clients.paths import rest_path  # noqa: E402
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient  # noqa: E402
from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.errors import HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_COUNT,
    registered_tools,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
)
from ha_mcp_engineering.request_context import current_telemetry  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence,
    _snapshot,
)
from tests.support import frozen_signed_reuse  # noqa: E402
from tests.support import internal_search_page  # noqa: E402
from tests.support.shipped_920_reads import READS_920  # noqa: E402
from tests.support.core_gate import reconcile_through_gate  # noqa: E402
from tests.f3_synthetic_adapter import (  # noqa: E402
    prepared_dashboard_operation,
)
from tests.test_ha_mcp_production_readmission import (  # noqa: E402
    _capture_for_release,
)
from tests.test_readonly_upstream_gateway import (  # noqa: E402
    FakeTransport,
    settings,
)


AUTHORITY_FIXTURE = ROOT / "tests" / "fixtures" / "ha_core_2026_9_authority.json"
DEVICE_FIXTURE = ROOT / "tests" / "fixtures" / "ha_core_2026_9_device_registry.json"
LANE_FIXTURE = ROOT / "tests" / "fixtures" / "ha_core_2026_9_disposable_lane.json"


class _CoreBoundDashboardOperation:
    """Bind the generic F3 fixture to the production dashboard identity."""

    capability_id = "update_existing_dashboard"
    capability_identity = "update_existing_dashboard"

    def __init__(self) -> None:
        self._prepared = prepared_dashboard_operation()

    def __getattr__(self, name: str):
        return getattr(self._prepared, name)


def _fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _core_2026_9_evidence(
    version: str = "2026.9.0", *, dashboard_save: bool = False
) -> list[dict]:
    """Probe evidence for the signed compiled set.

    HAMCP-641: ``dashboard_save`` adds only the runtime-only
    ``core.dashboard_configuration_operation`` row, produced by the product
    probe (which always passes ``include_entity_metadata`` in production). It
    is opt-in because a coordinator built on the compiled signed set would
    quarantine that row as an uncompiled capability.
    """
    registry = _fixture(DEVICE_FIXTURE)
    evidence = _core_2026_9_probe_evidence(
        version, registry, include_entity_metadata=dashboard_save
    )
    if not dashboard_save:
        return evidence
    compiled = {item["capability_id"] for item in _core_2026_9_probe_evidence(
        version, registry, include_entity_metadata=False
    )}
    return [
        item
        for item in evidence
        if item["capability_id"] in compiled
        or item["capability_id"] == "core.dashboard_configuration_operation"
    ]


def _core_2026_9_probe_evidence(
    version: str, registry: dict, *, include_entity_metadata: bool
) -> list[dict]:
    return capability_evidence_for_probes(
        include_entity_metadata=include_entity_metadata,
        version=version,
        rest_config={"version": version},
        states=[
            {
                "entity_id": "sensor.synthetic",
                "state": "ready",
                "attributes": {},
            }
        ],
        services=[{"domain": "light", "services": {}}],
        websocket_config={"version": version},
        configuration_validation={
            "result": "valid",
            "errors": None,
            "warnings": None,
        },
        websocket_results={
            "areas": [{"area_id": "garage"}],
            "floors": [{"floor_id": "ground"}],
            "labels": [{"label_id": "synthetic"}],
            "entities": registry["entities"],
            "devices": registry["devices"],
            "dashboards": [{"url_path": "synthetic-dashboard"}],
            "automation": {"id": "synthetic"},
            "dashboard": {"views": []},
            "trace_list": [],
            "trace_get": {
                "_ha_mcp_engineering_expected_probe_error": "not_found"
            },
        },
    )


def _core_2026_9_snapshot(
    *,
    version: str = "2026.9.0",
    session_id: str = "core-session-2026-9",
    dashboard_save: bool = False,
) -> dict:
    return _snapshot(
        version,
        session_id=session_id,
        evidence=_core_2026_9_evidence(version, dashboard_save=dashboard_save),
    )


def _effective_projection(fixture: dict) -> dict:
    devices = {item["id"]: item for item in fixture["devices"]}

    def device_area(device_id: str) -> str | None:
        device = devices[device_id]
        if device["area_id"] is not None:
            return device["area_id"]
        parent = device["parent_device_id"]
        return devices[parent]["area_id"] if parent is not None else None

    return {
        "devices": [
            {
                "device_id": device_id,
                "parent_device_id": device["parent_device_id"],
                "effective_area_id": device_area(device_id),
            }
            for device_id, device in sorted(devices.items())
        ],
        "entities": [
            {
                "entity_id": entity["entity_id"],
                "effective_area_id": (
                    entity["area_id"]
                    if entity["area_id"] is not None
                    else device_area(entity["device_id"])
                ),
            }
            for entity in sorted(
                fixture["entities"], key=lambda item: item["entity_id"]
            )
        ],
    }


class _MutableSource:
    def __init__(self, snapshot: dict):
        self.snapshot = snapshot
        self.calls = 0

    async def capture_core_snapshot(self):
        self.calls += 1
        return deepcopy(self.snapshot)


class _SyntheticWebSocket:
    def __init__(self, response: dict):
        self.response = response
        self.sent: list[dict] = []
        self.receive_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return None

    async def send_json(self, value: dict) -> None:
        self.sent.append(value)

    async def receive_json(self) -> dict:
        self.receive_calls += 1
        return deepcopy(self.response)


class _SequenceWebSocket(_SyntheticWebSocket):
    def __init__(self, responses: list[dict]):
        super().__init__({})
        self.responses = responses

    async def receive_json(self) -> dict:
        self.receive_calls += 1
        return deepcopy(self.responses.pop(0))


class _TrackingSequenceWebSocket(_SequenceWebSocket):
    def __init__(self, responses: list[Any]):
        super().__init__(responses)
        self.exit_calls = 0

    async def __aexit__(self, _exc_type, _exc, _tb):
        self.exit_calls += 1
        return None

    async def receive_json(self) -> dict:
        self.receive_calls += 1
        value = self.responses.pop(0)
        if isinstance(value, BaseException):
            raise value
        return deepcopy(value)


class _ProbeSession:
    def __init__(self, websocket):
        self.websocket = websocket

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return None

    def ws_connect(self, _url, **_kwargs):
        return self.websocket


class _ProbeSessionSequence(_ProbeSession):
    def __init__(self, websockets):
        super().__init__(None)
        self.websockets = list(websockets)
        self.ws_connect_calls = 0

    def ws_connect(self, _url, **_kwargs):
        self.ws_connect_calls += 1
        return self.websockets.pop(0)


class _RawJsonContent:
    def __init__(self, payload: bytes):
        self.chunks = [payload, b""]

    async def read(self, _size):
        return self.chunks.pop(0)


class _RawJsonResponse:
    status = 200

    def __init__(self, payload: bytes):
        self.content = _RawJsonContent(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return None


class _RawJsonSnapshotSession(_ProbeSession):
    def __init__(self, rest_payloads, validation_payload, websocket):
        super().__init__(websocket)
        self.rest_payloads = rest_payloads
        self.validation_payload = validation_payload

    def get(self, url, **_kwargs):
        url = str(url)  # HAMCP-200: the transport passes a verified yarl URL.
        path = next(path for path in self.rest_payloads if url.endswith(path))
        return _RawJsonResponse(self.rest_payloads[path])

    def post(self, _url, **_kwargs):
        return _RawJsonResponse(self.validation_payload)


def _complete_probe_websocket(version: str) -> _SequenceWebSocket:
    def success(command_id, result):
        return {
            "id": command_id,
            "type": "result",
            "success": True,
            "result": result,
        }

    return _SequenceWebSocket(
        [
            {"type": "auth_required"},
            {"type": "auth_ok", "ha_version": version},
            success(1, {"version": version}),
            success(2, []),
            success(3, []),
            success(4, []),
            success(5, []),
            success(6, []),
            success(7, []),
            success(8, {"views": []}),
            success(9, {"id": "synthetic"}),
            success(10, []),
            {
                "id": 11,
                "type": "result",
                "success": False,
                "error": {
                    "code": "not_found",
                    "message": "The trace could not be found",
                },
            },
        ]
    )


class _RecordingMcpApp:
    def __init__(self):
        self.calls: list[dict] = []

    async def __call__(self, scope, receive, send) -> None:
        self.calls.append(dict(scope))
        await receive()
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "core-route-test",
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps({"success": True})}
                    ],
                    "isError": False,
                },
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send(
            {"type": "http.response.body", "body": body, "more_body": False}
        )


# HAMCP-710 (D20): the template condition check is emitted beside the
# template-semantics check for every probe profile. A coordinator built from
# the compiled profiles alone (production uses the runtime set, runtime.py)
# quarantines it as capability_not_compiled and admits nothing for it.
TEMPLATE_CONDITION = "core.template_condition"


def _compiled_decisions(result):
    extra = [item for item in result.generation.decisions
             if item.capability_id == TEMPLATE_CONDITION]
    assert [(item.disposition, item.reason_code) for item in extra] == [
        (CoreDisposition.QUARANTINED, "capability_not_compiled")], extra
    return [item for item in result.generation.decisions
            if item.capability_id != TEMPLATE_CONDITION]


class Core20269AuthorityTests(unittest.TestCase):
    def test_immutable_authority_fixture_matches_compiled_profile(self):
        authority = _fixture(AUTHORITY_FIXTURE)
        self.assertEqual(
            authority["home_assistant_core"]["releases"]["2026.9.0"],
            CORE_2026_9_AUTHORITY,
        )
        self.assertEqual(
            authority["home_assistant_core"]["releases"]["2026.9.1"],
            CORE_2026_9_1_AUTHORITY,
        )
        self.assertEqual(
            authority["ha_mcp"]["source_commit"],
            "eac7a3aa7063432e9af17e7d7726040e909c7b8f",
        )
        self.assertTrue(
            authority["ha_mcp"]["child_device_change"]["included_in_tag"]
        )
        self.assertGreater(
            authority["ha_mcp"]["child_device_change"][
                "parent_device_id_source_match_count"
            ],
            0,
        )
        self.assertGreater(
            authority["ha_mcp"]["child_device_change"][
                "effective_area_source_match_count"
            ],
            0,
        )
        trace = authority["home_assistant_core"][
            "automation_trace_contract"
        ]
        self.assertEqual(
            set(trace["source_file_sha256"]),
            {"2026.7.2", "2026.8.0", "2026.8.1", "2026.9.0", "2026.9.1"},
        )
        self.assertEqual(
            set(trace["source_file_sha256"].values()),
            {
                "0496bed78479981fabe09d7473e6f497b6d0ab0ff2f9cf472b2114e03763e634"
            },
        )
        self.assertEqual(
            trace["trace_get_missing_error"],
            {
                "code": "not_found",
                "message": "The trace could not be found",
            },
        )

    def test_core_2026_9_exact_profiles_are_fully_admitted(self):
        observation = stable_observation(
            _core_2026_9_snapshot(), _core_2026_9_snapshot()
        )
        result = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES).reconcile(
            observation, compiled_exact_authority("2026.9.0")
        )
        self.assertEqual(result.disposition, CoreDisposition.ADMITTED_EXACT)
        decisions = {
            item.capability_id: item for item in _compiled_decisions(result)
        }
        self.assertEqual(len(decisions), len(CORE_CAPABILITY_PROFILES))
        self.assertTrue(
            all(
                decision.disposition == CoreDisposition.ADMITTED_EXACT
                for decision in decisions.values()
            )
        )

    def test_core_2026_9_1_patch_profiles_are_fully_admitted(self):
        observation = stable_observation(
            _core_2026_9_snapshot(version="2026.9.1"),
            _core_2026_9_snapshot(version="2026.9.1"),
        )
        result = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES).reconcile(
            observation, compiled_exact_authority("2026.9.1")
        )
        self.assertEqual(result.disposition, CoreDisposition.ADMITTED_EXACT)
        self.assertTrue(
            all(
                item.disposition == CoreDisposition.ADMITTED_EXACT
                for item in _compiled_decisions(result)
            )
        )

    def test_pre_2026_9_profiles_remain_fully_admitted(self):
        for version in ("2026.7.2", "2026.8.0", "2026.8.1"):
            with self.subTest(version=version):
                snapshot = _snapshot(version, evidence=_evidence())
                result = CoreReadmissionCoordinator(
                    CORE_CAPABILITY_PROFILES
                ).reconcile(
                    stable_observation(snapshot, deepcopy(snapshot)),
                    compiled_exact_authority(version),
                )
                self.assertEqual(result.disposition, CoreDisposition.ADMITTED_EXACT)
                self.assertTrue(
                    all(item.disposition.admitted for item in result.generation.decisions)
                )

    def test_unknown_core_release_has_no_authority(self):
        self.assertEqual(compiled_exact_authority("2026.9.2"), ())

    def test_probe_projection_refuses_duplicate_or_incomplete_surfaces(self):
        registry = _fixture(DEVICE_FIXTURE)
        evidence = capability_evidence_for_probes(
            version="2026.9.0",
            rest_config={"version": "2026.9.0"},
            states=[
                {"entity_id": "sensor.duplicate", "state": "on", "attributes": {}},
                {"entity_id": "sensor.duplicate", "state": "off", "attributes": {}},
            ],
            services=[{"domain": "light", "services": {}}],
            websocket_config={"version": "2026.9.0"},
            websocket_results={
                "areas": [{"area_id": "garage"}],
                "floors": [{"floor_id": "ground"}],
                "labels": [{"label_id": "synthetic"}],
                "entities": registry["entities"],
                "devices": registry["devices"],
                "dashboards": None,
                "automation": {"id": "synthetic"},
                "dashboard": {"views": []},
            },
        )
        admitted = {item["capability_id"] for item in evidence}
        self.assertNotIn("core.basic_rest_read", admitted)
        self.assertNotIn("core.state_service_discovery", admitted)
        self.assertNotIn("core.direct_entity_state_read", admitted)
        self.assertNotIn("core.dashboard_configuration_read", admitted)

    def test_malformed_device_registry_withholds_dependency_planning_only(self):
        registry = _fixture(DEVICE_FIXTURE)
        evidence = capability_evidence_for_probes(
            version="2026.9.1",
            rest_config={"version": "2026.9.1"},
            states=[
                {
                    "entity_id": "sensor.synthetic",
                    "state": "ready",
                    "attributes": {},
                }
            ],
            services=[{"domain": "light", "services": {}}],
            websocket_config={"version": "2026.9.1"},
            websocket_results={
                "areas": [{"area_id": "garage"}],
                "floors": [{"floor_id": "ground"}],
                "labels": [{"label_id": "synthetic"}],
                "entities": registry["entities"],
                "devices": [{"id": "malformed-device"}],
                "dashboards": [{"url_path": "synthetic-dashboard"}],
                "automation": {"id": "synthetic"},
                "dashboard": {"views": []},
            },
        )
        admitted = {item["capability_id"] for item in evidence}
        self.assertNotIn("core.direct_device_registry_read", admitted)
        self.assertNotIn("core.delegated_device_effective_area", admitted)
        self.assertNotIn("core.dependency_helper_planning", admitted)
        self.assertIn("core.basic_rest_read", admitted)
        self.assertIn("core.basic_websocket_read", admitted)
        self.assertIn("core.non_device_registry_read", admitted)
        self.assertIn("core.template_semantics", admitted)

        snapshot = _snapshot("2026.9.1", evidence=evidence)
        result = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES).reconcile(
            stable_observation(snapshot, deepcopy(snapshot)),
            compiled_exact_authority("2026.9.1"),
        )
        planning = result.generation.decision_for(
            "core.dependency_helper_planning"
        )
        ordinary = result.generation.decision_for("core.basic_rest_read")
        self.assertFalse(planning.disposition.admitted)
        self.assertEqual(planning.reason_code, "capability_evidence_missing")
        self.assertTrue(ordinary.disposition.admitted)


class Core20269SourceTests(unittest.IsolatedAsyncioTestCase):
    def test_configuration_validation_is_not_inferred_from_config_identity(self):
        registry = _fixture(DEVICE_FIXTURE)
        inputs = dict(
            version="2026.9.1",
            rest_config={"version": "2026.9.1"},
            states=[],
            services=[],
            websocket_config={"version": "2026.9.1"},
            websocket_results={
                "areas": [],
                "floors": [],
                "labels": [],
                "entities": registry["entities"],
                "devices": registry["devices"],
                "dashboards": [],
                "automation": {"id": "synthetic"},
                "dashboard": {"views": []},
                "trace_list": [],
                "trace_get": {
                    "_ha_mcp_engineering_expected_probe_error": "not_found"
                },
            },
        )
        evidence = capability_evidence_for_probes(**inputs)
        admitted = {item["capability_id"] for item in evidence}

        self.assertIn("core.basic_rest_read", admitted)
        self.assertNotIn("core.configuration_validation", admitted)

        for response in (
            {"result": "valid", "errors": None, "warnings": None},
            {
                "result": "valid",
                "errors": None,
                "warnings": "Synthetic warning",
            },
            {
                "result": "invalid",
                "errors": "Synthetic configuration error",
                "warnings": None,
            },
        ):
            with self.subTest(response=response):
                admitted = {
                    item["capability_id"]
                    for item in capability_evidence_for_probes(
                        **inputs,
                        configuration_validation=response,
                    )
                }
                self.assertIn("core.configuration_validation", admitted)

        for response in (
            {"result": "valid", "errors": "unexpected", "warnings": None},
            {"result": "invalid", "errors": None, "warnings": None},
            {"result": "unknown", "errors": None, "warnings": None},
            {
                "result": "valid",
                "errors": None,
                "warnings": None,
                "extra": True,
            },
            {"result": "valid", "errors": None, "warnings": float("nan")},
        ):
            with self.subTest(response=response):
                admitted = {
                    item["capability_id"]
                    for item in capability_evidence_for_probes(
                        **inputs,
                        configuration_validation=response,
                    )
                }
                self.assertNotIn("core.configuration_validation", admitted)

    def test_nonfinite_rest_evidence_projection_withholds_authority(self):
        inputs = {
            "version": "2026.9.1",
            "rest_config": {"version": "2026.9.1"},
            "states": [
                {
                    "entity_id": "sensor.synthetic",
                    "state": "on",
                    "attributes": {},
                }
            ],
            "services": [{"domain": "light", "services": {}}],
            "websocket_config": {"version": "2026.9.1"},
            "websocket_results": {
                "areas": [],
                "floors": [],
                "labels": [],
                "entities": [],
                "devices": [],
                "dashboards": [],
                "dashboard": {"views": []},
                "automation": {"id": "synthetic"},
                "trace_list": [],
                "trace_get": {
                    "_ha_mcp_engineering_expected_probe_error": "not_found"
                },
            },
            "configuration_validation": {
                "result": "valid",
                "errors": None,
                "warnings": None,
            },
        }
        constants = (
            ("nan", float("nan")),
            ("positive_infinity", float("inf")),
            ("negative_infinity", float("-inf")),
        )

        for constant_name, constant in constants:
            for surface in ("config", "states", "services"):
                with self.subTest(
                    constant=constant_name,
                    surface=surface,
                ):
                    candidate = deepcopy(inputs)
                    if surface == "config":
                        candidate["rest_config"]["bad"] = constant
                    elif surface == "states":
                        candidate["states"][0]["attributes"]["bad"] = constant
                    else:
                        candidate["services"][0]["services"]["synthetic"] = {
                            "bad": constant
                        }
                    admitted = {
                        item["capability_id"]
                        for item in capability_evidence_for_probes(**candidate)
                    }

                    if surface == "config":
                        for capability_id in (
                            "core.basic_rest_read",
                            "core.configuration_validation",
                            "core.f3_mutation_verification",
                            "core.governed_configuration_operation",
                        ):
                            self.assertNotIn(capability_id, admitted)
                    elif surface == "states":
                        for capability_id in (
                            "core.basic_rest_read",
                            "core.state_service_discovery",
                            "core.direct_entity_state_read",
                            "core.typed_helper_operation",
                        ):
                            self.assertNotIn(capability_id, admitted)
                    else:
                        self.assertNotIn(
                            "core.state_service_discovery", admitted
                        )
                        self.assertIn("core.basic_rest_read", admitted)
                        self.assertIn(
                            "core.direct_entity_state_read", admitted
                        )
                        self.assertIn("core.typed_helper_operation", admitted)

    async def test_nonfinite_websocket_result_is_a_bounded_probe_failure(self):
        source = AiohttpCoreSnapshotSource(object())
        websocket = _SyntheticWebSocket(
            {
                "id": 5,
                "type": "result",
                "success": True,
                "result": [{"entity_id": "sensor.synthetic", "value": float("nan")}],
            }
        )

        with self.assertRaisesRegex(RuntimeError, "core_probe_command_failed"):
            await source._command(
                websocket,
                5,
                "config/entity_registry/list",
            )

    async def test_nonfinite_rest_json_is_capability_local_or_identity_fatal(self):
        version = "2026.9.1"
        valid_rest = {
            "/config": b'{"version":"2026.9.1"}',
            "/states": (
                b'[{"entity_id":"sensor.synthetic","state":"on",'
                b'"attributes":{}}]'
            ),
            "/services": b'[{"domain":"light","services":{}}]',
        }
        valid_validation = (
            b'{"result":"valid","errors":null,"warnings":null}'
        )

        for constant in ("NaN", "Infinity", "-Infinity"):
            for surface in ("config", "states", "services", "validation"):
                with self.subTest(constant=constant, surface=surface):
                    rest_payloads = dict(valid_rest)
                    validation_payload = valid_validation
                    encoded_constant = constant.encode("ascii")
                    if surface == "config":
                        rest_payloads["/config"] = (
                            b'{"version":"2026.9.1","bad":'
                            + encoded_constant
                            + b"}"
                        )
                    elif surface == "states":
                        rest_payloads["/states"] = (
                            b'[{"entity_id":"sensor.synthetic","state":"on",'
                            b'"attributes":{"bad":'
                            + encoded_constant
                            + b"}}]"
                        )
                    elif surface == "services":
                        rest_payloads["/services"] = (
                            b'[{"domain":"light","services":{"synthetic":'
                            b'{"bad":'
                            + encoded_constant
                            + b"}}}]"
                        )
                    else:
                        validation_payload = (
                            b'{"result":"valid","errors":null,"warnings":'
                            + encoded_constant
                            + b"}"
                        )

                    source = AiohttpCoreSnapshotSource(settings())
                    session = _RawJsonSnapshotSession(
                        rest_payloads,
                        validation_payload,
                        _complete_probe_websocket(version),
                    )
                    with patch(
                        "ha_mcp_engineering.ha_core_readmission.source."
                        "aiohttp.ClientSession",
                        return_value=session,
                    ):
                        if surface == "config":
                            with self.assertRaises(ValueError):
                                await source.capture_core_snapshot()
                            continue
                        snapshot = await source.capture_core_snapshot()

                    admitted = {
                        item["capability_id"]
                        for item in snapshot["capability_evidence"]
                    }
                    if surface == "states":
                        for capability_id in (
                            "core.basic_rest_read",
                            "core.state_service_discovery",
                            "core.direct_entity_state_read",
                            "core.typed_helper_operation",
                        ):
                            self.assertNotIn(capability_id, admitted)
                        self.assertIn("core.configuration_validation", admitted)
                    elif surface == "services":
                        self.assertNotIn(
                            "core.state_service_discovery", admitted
                        )
                        self.assertIn("core.basic_rest_read", admitted)
                        self.assertIn(
                            "core.direct_entity_state_read", admitted
                        )
                        self.assertIn("core.typed_helper_operation", admitted)
                    else:
                        self.assertNotIn(
                            "core.configuration_validation", admitted
                        )
                        self.assertIn("core.basic_rest_read", admitted)
                        self.assertIn("core.basic_websocket_read", admitted)

    async def test_strict_rest_decoder_preserves_valid_json(self):
        source = AiohttpCoreSnapshotSource(object())

        for value in (
            {"version": "2026.9.1"},
            [
                {
                    "entity_id": "sensor.synthetic",
                    "state": "on",
                    "attributes": {"numeric": 1.25, "enabled": True},
                }
            ],
            [{"domain": "light", "services": {}}],
        ):
            with self.subTest(value=value):
                payload = json.dumps(
                    value,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                self.assertEqual(
                    await source._bounded_response_json(
                        _RawJsonResponse(payload)
                    ),
                    value,
                )

    async def test_states_transport_failure_retires_the_observation(self):
        class ProbeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path == "/states":
                raise ConnectionError("synthetic Core disconnect")
            raise AssertionError(path)

        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=ProbeSession(),
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
        ):
            with self.assertRaisesRegex(ConnectionError, "Core disconnect"):
                await source.capture_core_snapshot()

    async def test_states_probe_failure_withholds_only_state_capabilities(self):
        class ProbeWebSocket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def send_json(self, _value):
                return None

        class ProbeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def ws_connect(self, _url, **_kwargs):
                return ProbeWebSocket()

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path == "/states":
                raise RuntimeError("synthetic oversized state inventory")
            if path == "/services":
                return [{"domain": "light", "services": {}}]
            raise AssertionError(path)

        async def command(
            _websocket,
            _command_id,
            command_type,
            _arguments=None,
            *,
            expected_errors=(),
        ):
            del expected_errors
            if command_type == "get_config":
                return {"version": "2026.9.1"}
            if command_type == "lovelace/config":
                return {"views": []}
            if command_type == "automation/config":
                return {"id": "synthetic"}
            if command_type == "trace/get":
                return {
                    "_ha_mcp_engineering_expected_probe_error": "not_found"
                }
            return []

        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=ProbeSession(),
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
            patch.object(
                source,
                "_receive_mapping",
                side_effect=[
                    {"type": "auth_required"},
                    {"type": "auth_ok", "ha_version": "2026.9.1"},
                ],
            ),
            patch.object(source, "_command", side_effect=command),
        ):
            snapshot = await source.capture_core_snapshot()

        admitted = {
            item["capability_id"] for item in snapshot["capability_evidence"]
        }
        self.assertNotIn("core.basic_rest_read", admitted)
        self.assertNotIn("core.direct_entity_state_read", admitted)
        self.assertNotIn("core.state_service_discovery", admitted)
        self.assertIn("core.basic_websocket_read", admitted)
        self.assertIn("core.non_device_registry_read", admitted)
        self.assertIn("core.automation_configuration_read", admitted)
        self.assertIn("core.automation_trace_read", admitted)
        self.assertIn("core.dashboard_configuration_read", admitted)

    async def test_services_probe_failure_withholds_only_service_discovery(self):
        class ProbeWebSocket:
            def __init__(self):
                self.responses = [
                    {"type": "auth_required"},
                    {"type": "auth_ok", "ha_version": "2026.9.1"},
                    {
                        "id": 1,
                        "type": "result",
                        "success": True,
                        "result": {"version": "2026.9.1"},
                    },
                    *[
                        {
                            "id": command_id,
                            "type": "result",
                            "success": True,
                            "result": [],
                        }
                        for command_id in range(2, 8)
                    ],
                    {
                        "id": 8,
                        "type": "result",
                        "success": False,
                        "error": {
                            "code": "config_not_found",
                            "message": "No config found.",
                        },
                    },
                    {
                        "id": 9,
                        "type": "result",
                        "success": False,
                        "error": {
                            "code": "not_found",
                            "message": "Entity not found",
                        },
                    },
                    {
                        "id": 10,
                        "type": "result",
                        "success": True,
                        "result": [],
                    },
                    {
                        "id": 11,
                        "type": "result",
                        "success": False,
                        "error": {
                            "code": "not_found",
                            "message": "The trace could not be found",
                        },
                    },
                ]
                self.sent = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def receive_json(self):
                return deepcopy(self.responses.pop(0))

            async def send_json(self, value):
                self.sent.append(deepcopy(value))

        class ProbeSession:
            def __init__(self, websocket):
                self.websocket = websocket

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def ws_connect(self, _url, **_kwargs):
                return self.websocket

        for failure in (
            RuntimeError("synthetic services failure"),
            asyncio.TimeoutError("synthetic services timeout"),
        ):
            with self.subTest(failure=type(failure).__name__):

                async def rest_json(_session, path):
                    if path == "/config":
                        return {"version": "2026.9.1"}
                    if path == "/states":
                        return []
                    if path == "/services":
                        raise failure
                    raise AssertionError(path)

                source = AiohttpCoreSnapshotSource(settings())
                websocket = ProbeWebSocket()
                with (
                    patch(
                        "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                        return_value=ProbeSession(websocket),
                    ),
                    patch.object(source, "_rest_json", side_effect=rest_json),
                    patch.object(
                        source,
                        "_check_configuration_json",
                        return_value={
                            "result": "valid",
                            "errors": None,
                            "warnings": None,
                        },
                    ),
                ):
                    snapshot = await source.capture_core_snapshot()

                admitted = {
                    item["capability_id"]
                    for item in snapshot["capability_evidence"]
                }
                self.assertIn("core.basic_rest_read", admitted)
                self.assertIn("core.direct_entity_state_read", admitted)
                self.assertNotIn("core.state_service_discovery", admitted)
                self.assertEqual(
                    websocket.sent[-2:],
                    [
                        {
                            "id": 10,
                            "type": "trace/list",
                            "domain": "automation",
                            "item_id": (
                                "ha_mcp_engineering_contract_probe_0000000000000000"
                            ),
                        },
                        {
                            "id": 11,
                            "type": "trace/get",
                            "domain": "automation",
                            "item_id": (
                                "ha_mcp_engineering_contract_probe_0000000000000000"
                            ),
                            "run_id": "00000000000000000000000000000000",
                        },
                    ],
                )

    async def test_unavailable_check_config_withholds_only_validation_authority(self):
        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        async def command(
            _websocket,
            _command_id,
            command_type,
            _arguments=None,
            *,
            expected_errors=(),
        ):
            del expected_errors
            if command_type == "get_config":
                return {"version": "2026.9.1"}
            if command_type in {"lovelace/config", "automation/config"}:
                return {}
            if command_type == "trace/get":
                return {
                    "_ha_mcp_engineering_expected_probe_error": "not_found"
                }
            return []

        source = AiohttpCoreSnapshotSource(settings())
        websocket = _SyntheticWebSocket({})
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=_ProbeSession(websocket),
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                side_effect=RuntimeError("synthetic endpoint unavailable"),
            ),
            patch.object(
                source,
                "_receive_mapping",
                side_effect=[
                    {"type": "auth_required"},
                    {"type": "auth_ok", "ha_version": "2026.9.1"},
                ],
            ),
            patch.object(source, "_command", side_effect=command),
        ):
            snapshot = await source.capture_core_snapshot()

        admitted = {
            item["capability_id"] for item in snapshot["capability_evidence"]
        }
        self.assertNotIn("core.configuration_validation", admitted)
        self.assertIn("core.basic_rest_read", admitted)
        self.assertIn("core.basic_websocket_read", admitted)
        self.assertIn("core.governed_configuration_operation", admitted)

    async def test_nonfinite_registry_result_withholds_only_registry_authority(self):
        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        def success(command_id, result):
            return {
                "id": command_id,
                "type": "result",
                "success": True,
                "result": result,
            }

        def missing(command_id, message):
            return {
                "id": command_id,
                "type": "result",
                "success": False,
                "error": {"code": "not_found", "message": message},
            }

        websocket = _SequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                success(2, []),
                success(3, []),
                success(4, []),
                success(
                    5,
                    [
                        {
                            "entity_id": "sensor.synthetic",
                            "value": float("nan"),
                        }
                    ],
                ),
                success(6, []),
                success(7, []),
                success(8, {"views": []}),
                missing(9, "Entity not found"),
                success(10, []),
                missing(11, "The trace could not be found"),
            ]
        )
        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=_ProbeSession(websocket),
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
        ):
            snapshot = await source.capture_core_snapshot()

        admitted = {
            item["capability_id"] for item in snapshot["capability_evidence"]
        }
        self.assertNotIn("core.non_device_registry_read", admitted)
        self.assertIn("core.basic_rest_read", admitted)
        self.assertIn("core.basic_websocket_read", admitted)
        self.assertIn("core.dashboard_configuration_read", admitted)
        self.assertIn("core.automation_configuration_read", admitted)
        self.assertEqual(len(websocket.sent), 12)

    async def test_websocket_command_timeout_reconnects_without_reusing_socket(self):
        def success(command_id, result):
            return {
                "id": command_id,
                "type": "result",
                "success": True,
                "result": result,
            }

        def missing(command_id, message):
            return {
                "id": command_id,
                "type": "result",
                "success": False,
                "error": {"code": "not_found", "message": message},
            }

        first = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                success(2, []),
                asyncio.TimeoutError("synthetic floor registry timeout"),
                success(3, [{"floor_id": "late-floor"}]),
            ]
        )
        second = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                success(4, []),
                success(5, []),
                success(6, []),
                success(7, []),
                success(8, {"views": []}),
                missing(9, "Entity not found"),
                success(10, []),
                missing(11, "The trace could not be found"),
            ]
        )
        session = _ProbeSessionSequence([first, second])

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=session,
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
        ):
            snapshot = await source.capture_core_snapshot()

        admitted = {
            item["capability_id"] for item in snapshot["capability_evidence"]
        }
        self.assertEqual(session.ws_connect_calls, 2)
        self.assertEqual(first.exit_calls, 1)
        self.assertEqual(second.exit_calls, 1)
        self.assertEqual(
            [item["id"] for item in first.sent if "id" in item],
            [1, 2, 3],
        )
        self.assertEqual(
            [item["id"] for item in second.sent if "id" in item],
            [1, 4, 5, 6, 7, 8, 9, 10, 11],
        )
        self.assertEqual(len(first.responses), 1)
        self.assertNotIn("core.non_device_registry_read", admitted)
        self.assertIn("core.basic_rest_read", admitted)
        self.assertIn("core.basic_websocket_read", admitted)
        self.assertIn("core.dashboard_configuration_read", admitted)
        self.assertIn("core.automation_configuration_read", admitted)
        self.assertIn("core.automation_trace_read", admitted)

    async def test_websocket_timeout_reconnect_version_drift_fails_closed(self):
        def success(command_id, result):
            return {
                "id": command_id,
                "type": "result",
                "success": True,
                "result": result,
            }

        first = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                asyncio.TimeoutError("synthetic registry timeout"),
            ]
        )
        second = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.0"},
            ]
        )
        session = _ProbeSessionSequence([first, second])

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=session,
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "core_probe_version_changed"
            ):
                await source.capture_core_snapshot()

        self.assertEqual(session.ws_connect_calls, 2)
        self.assertEqual(first.exit_calls, 1)
        self.assertEqual(second.exit_calls, 1)

    async def test_websocket_timeout_reconnect_epoch_drift_fails_closed(self):
        def success(command_id, result):
            return {
                "id": command_id,
                "type": "result",
                "success": True,
                "result": result,
            }

        source = AiohttpCoreSnapshotSource(settings())

        class EpochChangingSocket(_TrackingSequenceWebSocket):
            async def receive_json(self):
                if self.responses and self.responses[0] == "change_epoch":
                    self.receive_calls += 1
                    self.responses.pop(0)
                    source.mark_connection_changed()
                    raise asyncio.TimeoutError("synthetic registry timeout")
                return await super().receive_json()

        first = EpochChangingSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                "change_epoch",
            ]
        )
        unused = _TrackingSequenceWebSocket([])
        session = _ProbeSessionSequence([first, unused])

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=session,
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "core_probe_connection_epoch_changed"
            ):
                await source.capture_core_snapshot()

        self.assertEqual(session.ws_connect_calls, 1)
        self.assertEqual(first.exit_calls, 1)

    async def test_websocket_timeout_reconnect_attempts_are_bounded(self):
        def success(command_id, result):
            return {
                "id": command_id,
                "type": "result",
                "success": True,
                "result": result,
            }

        first = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                asyncio.TimeoutError("synthetic first timeout"),
            ]
        )
        second = _TrackingSequenceWebSocket(
            [
                {"type": "auth_required"},
                {"type": "auth_ok", "ha_version": "2026.9.1"},
                success(1, {"version": "2026.9.1"}),
                asyncio.TimeoutError("synthetic second timeout"),
            ]
        )
        unused = _TrackingSequenceWebSocket([])
        session = _ProbeSessionSequence([first, second, unused])

        async def rest_json(_session, path):
            if path == "/config":
                return {"version": "2026.9.1"}
            if path in {"/states", "/services"}:
                return []
            raise AssertionError(path)

        source = AiohttpCoreSnapshotSource(settings())
        with (
            patch(
                "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                return_value=session,
            ),
            patch.object(source, "_rest_json", side_effect=rest_json),
            patch.object(
                source,
                "_check_configuration_json",
                return_value={
                    "result": "valid",
                    "errors": None,
                    "warnings": None,
                },
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "core_probe_websocket_reconnect_exhausted"
            ):
                await source.capture_core_snapshot()

        self.assertEqual(session.ws_connect_calls, 2)
        self.assertEqual(first.exit_calls, 1)
        self.assertEqual(second.exit_calls, 1)

    def test_trace_contract_evidence_is_independent_of_automation_configuration(self):
        registry = _fixture(DEVICE_FIXTURE)
        common = {
            "areas": [],
            "floors": [],
            "labels": [],
            "entities": registry["entities"],
            "devices": registry["devices"],
            "dashboards": [],
            "automation": {"id": "synthetic"},
            "dashboard": {"views": []},
        }
        without_trace = capability_evidence_for_probes(
            version="2026.9.1",
            rest_config={"version": "2026.9.1"},
            states=[],
            services=[],
            websocket_config={"version": "2026.9.1"},
            websocket_results=common,
        )
        malformed_trace = capability_evidence_for_probes(
            version="2026.9.1",
            rest_config={"version": "2026.9.1"},
            states=[],
            services=[],
            websocket_config={"version": "2026.9.1"},
            websocket_results={
                **common,
                "trace_list": {"not": "a list"},
                "trace_get": {"not": "reviewed evidence"},
            },
        )
        for evidence in (without_trace, malformed_trace):
            with self.subTest(evidence=evidence):
                admitted = {item["capability_id"] for item in evidence}
                self.assertIn("core.automation_configuration_read", admitted)
                self.assertNotIn("core.automation_trace_read", admitted)

    async def test_connection_monitor_authenticates_without_ha_command(self):
        class LifecycleWebSocket:
            def __init__(self):
                self.responses = [
                    {"type": "auth_required"},
                    {"type": "auth_ok", "ha_version": "2026.9.1"},
                ]
                self.sent = []
                self.receive_calls = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def receive_json(self):
                return self.responses.pop(0)

            async def send_json(self, value):
                self.sent.append(deepcopy(value))

            async def receive(self):
                self.receive_calls += 1
                return object()

        class LifecycleSession:
            def __init__(self, websocket):
                self.websocket = websocket
                self.ws_connect_calls = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def ws_connect(self, url, **kwargs):
                self.ws_connect_calls.append((url, kwargs))
                return self.websocket

        websocket = LifecycleWebSocket()
        session = LifecycleSession(websocket)
        configured = settings()
        source = AiohttpCoreSnapshotSource(configured)
        attached = []
        with patch(
            "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
            return_value=session,
        ):
            await source.wait_for_connection_change(
                "2026.9.1",
                lambda: attached.append(True),
            )

        self.assertEqual(
            websocket.sent,
            [{"type": "auth", "access_token": configured.ha_token}],
        )
        self.assertEqual(websocket.receive_calls, 1)
        self.assertEqual(attached, [True])
        self.assertEqual(len(session.ws_connect_calls), 1)
        self.assertEqual(
            session.ws_connect_calls[0][0], configured.websocket_url
        )

    async def test_exact_missing_resources_prove_empty_installation_read_contracts(
        self,
    ):
        source = AiohttpCoreSnapshotSource(object())
        automation_websocket = _SyntheticWebSocket(
            {
                "id": 9,
                "type": "result",
                "success": False,
                "error": {"code": "not_found", "message": "Entity not found"},
            }
        )
        dashboard_websocket = _SyntheticWebSocket(
            {
                "id": 8,
                "type": "result",
                "success": False,
                "error": {
                    "code": "config_not_found",
                    "message": "Unknown config specified: None",
                },
            }
        )

        automation = await source._command(
            automation_websocket,
            9,
            "automation/config",
            {"entity_id": AUTOMATION_CONTRACT_PROBE_ENTITY_ID},
            expected_errors=(("not_found", "Entity not found"),),
        )
        dashboard = await source._command(
            dashboard_websocket,
            8,
            "lovelace/config",
            expected_errors=(
                ("config_not_found", "Unknown config specified: None"),
                ("config_not_found", "No config found."),
            ),
        )
        evidence = capability_evidence_for_probes(
            version="2026.9.1",
            rest_config={"version": "2026.9.1"},
            states=[],
            services=[],
            websocket_config={"version": "2026.9.1"},
            websocket_results={
                "areas": [],
                "floors": [],
                "labels": [],
                "entities": [],
                "devices": [],
                "dashboards": [],
                "automation": automation,
                "dashboard": dashboard,
            },
        )
        admitted = {item["capability_id"] for item in evidence}

        self.assertIn("core.automation_configuration_read", admitted)
        self.assertIn("core.dashboard_configuration_read", admitted)
        self.assertEqual(
            automation_websocket.sent,
            [
                {
                    "id": 9,
                    "type": "automation/config",
                    "entity_id": AUTOMATION_CONTRACT_PROBE_ENTITY_ID,
                }
            ],
        )
        self.assertEqual(
            dashboard_websocket.sent,
            [{"id": 8, "type": "lovelace/config"}],
        )
        source_snapshot = _snapshot("2026.9.1", evidence=evidence)
        runtime_source = _MutableSource(source_snapshot)
        runtime = CoreRuntime()
        runtime.configure(object(), source=runtime_source)
        await runtime.reconcile_once("startup")
        for tool_name in (
            "list_automations",
            "get_automation_config",
            "list_dashboards",
            "get_dashboard_config",
            "create_dashboard_update_plan",
        ):
            with self.subTest(tool_name=tool_name):
                authority = runtime.acquire(static_tool_requirements(tool_name))
                self.assertIsNotNone(authority)
                self.assertTrue(runtime.release(authority))

    async def test_rest_probe_reads_fragmented_bounded_response_to_eof(self):
        encoded = json.dumps(
            {"version": "2026.9.1"}, separators=(",", ":")
        ).encode("utf-8")

        class FragmentedContent:
            def __init__(self):
                self.chunks = [encoded[:7], encoded[7:], b""]
                self.read_sizes: list[int] = []

            async def read(self, size):
                self.read_sizes.append(size)
                return self.chunks.pop(0)

        class Response:
            status = 200

            def __init__(self):
                self.content = FragmentedContent()

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, _url, **_kwargs):
                return self.response

        session = Session()
        result = await AiohttpCoreSnapshotSource(settings())._rest_json(
            session, rest_path("/config")
        )

        self.assertEqual(result, {"version": "2026.9.1"})
        self.assertGreaterEqual(len(session.response.content.read_sizes), 3)

    async def test_rest_probe_stops_at_bounded_fragmented_overflow(self):
        class OversizedContent:
            def __init__(self):
                self.remaining = MAX_CORE_PROBE_BYTES + 1

            async def read(self, size):
                count = min(size, self.remaining)
                self.remaining -= count
                return b"x" * count

        class Response:
            status = 200

            def __init__(self):
                self.content = OversizedContent()

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

        class Session:
            def get(self, _url, **_kwargs):
                return Response()

        with self.assertRaisesRegex(
            RuntimeError, "core_probe_response_oversized"
        ):
            await AiohttpCoreSnapshotSource(settings())._rest_json(
                Session(), rest_path("/states")
            )

    async def test_check_config_probe_uses_only_the_exact_read_only_endpoint(self):
        encoded = json.dumps(
            {"result": "valid", "errors": None, "warnings": None},
            separators=(",", ":"),
        ).encode("utf-8")

        class Content:
            def __init__(self):
                self.chunks = [encoded, b""]

            async def read(self, _size):
                return self.chunks.pop(0)

        class Response:
            status = 200

            def __init__(self):
                self.content = Content()

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

        class Session:
            def __init__(self):
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return Response()

        configured = settings()
        session = Session()
        result = await AiohttpCoreSnapshotSource(
            configured
        )._check_configuration_json(session)

        self.assertEqual(
            result,
            {"result": "valid", "errors": None, "warnings": None},
        )
        self.assertEqual(
            session.calls,
            [
                (
                    URL(configured.api_url + "/config/core/check_config"),
                    {
                        "headers": {
                            "Authorization": f"Bearer {configured.ha_token}",
                            "Content-Type": "application/json",
                        },
                        "allow_redirects": False,
                    },
                )
            ],
        )

    async def test_unexpected_missing_resource_envelopes_remain_withheld(self):
        source = AiohttpCoreSnapshotSource(object())
        malformed = (
            {
                "id": 9,
                "type": "result",
                "success": False,
                "error": {"code": "unknown", "message": "Entity not found"},
            },
            {
                "id": 9,
                "type": "result",
                "success": False,
                "error": {"code": "not_found", "message": "Changed message"},
            },
            {
                "id": 9,
                "type": "result",
                "success": False,
                "error": {
                    "code": "not_found",
                    "message": "Entity not found",
                    "extra": True,
                },
            },
            {
                "id": 9,
                "type": "result",
                "success": False,
                "error": {"code": "not_found", "message": "Entity not found"},
                "extra": True,
            },
        )
        for response in malformed:
            with self.subTest(response=response):
                with self.assertRaisesRegex(
                    RuntimeError, "core_probe_command_failed"
                ):
                    await source._command(
                        _SyntheticWebSocket(response),
                        9,
                        "automation/config",
                        {"entity_id": AUTOMATION_CONTRACT_PROBE_ENTITY_ID},
                        expected_errors=(("not_found", "Entity not found"),),
                    )

    async def test_unexpected_websocket_frame_fails_without_unbounded_skip(self):
        websocket = _SyntheticWebSocket(
            {"id": 99, "type": "result", "success": True, "result": {}}
        )
        source = AiohttpCoreSnapshotSource(object())

        with self.assertRaisesRegex(RuntimeError, "core_probe_command_failed"):
            await source._command(websocket, 1, "get_config")

        self.assertEqual(websocket.receive_calls, 1)
        self.assertEqual(
            websocket.sent,
            [{"id": 1, "type": "get_config"}],
        )

    def test_core_probe_source_contains_only_reviewed_validation_post(self):
        source = (
            BETA
            / "ha_mcp_engineering"
            / "ha_core_readmission"
            / "source.py"
        ).read_text(encoding="utf-8")
        self.assertIn("session.get(", source)
        self.assertEqual(source.count("session.post("), 1)
        self.assertIn("/config/core/check_config", source)
        self.assertNotIn("session.put(", source)
        self.assertNotIn("session.delete(", source)
        self.assertNotIn("call_service", source)
        self.assertNotIn("ha_config_set", source)

    def test_alarmo_lane_follows_every_core_slot_with_real_interval_and_verified_cleanup(self):
        import yaml
        from unittest.mock import patch
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        job = workflow["jobs"]["real-ha-contract-tests"]
        self.assertEqual(job["strategy"]["matrix"],
                         "${{ fromJSON(needs.prepare_exact_image_matrix.outputs.real_ha) }}")
        if str(ROOT / "tests") not in sys.path:
            sys.path.append(str(ROOT / "tests"))
        from support.support_window_matrix import rows as support_rows
        matrix = support_rows("real_ha", "full")
        pr = support_rows("real_ha", "pr")
        # HAMCP-159: every non-empty Core slot is its own Alarmo matrix job,
        # bound to that slot's committed Core source provenance.
        from support.support_window_matrix import support_window as loaded_support_window
        window_module = loaded_support_window()
        window = window_module.load(ROOT)
        filled = window_module.core_slots(window, window_module.SLOTS)
        # HAMCP-406: current is required; the rollback may be empty.
        self.assertEqual(filled[0], "current")
        self.assertEqual([row["support_slot"] for row in matrix], list(filled))
        self.assertEqual([row["support_slot"] for row in pr], [s for s in filled if s != "rollback"])
        self.assertEqual(len({row["ha_version"] for row in matrix}), len(matrix))
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]), patch.dict(sys.modules):
            from core_registry_contract_lane import lane_entry
            for lane in matrix:
                version = lane["ha_version"]
                provenance = _fixture(ROOT / "tests/fixtures" / (
                    "core_" + version.replace(".", "_") + "_lane_provenance.json"))
                with self.subTest(slot=lane["support_slot"]):
                    self.assertIs(lane["alarmo"], True)
                    self.assertEqual(lane["ha_image"],
                                     "ghcr.io/home-assistant/home-assistant:" + version + "@"
                                     + provenance["image_index_digest"])
                    self.assertEqual(lane["core_source_commit"], provenance["source_commit"])
                    self.assertEqual(lane["core_source_sha256"], provenance["source_archive_sha256"])
                    self.assertEqual(lane["ha_mcp_version"], "9.2.0")  # HAMCP-437: ha_mcp.current
                    self.assertEqual(lane_entry(version), provenance)
        self.assertEqual(job["timeout-minutes"], 50)
        steps = job["steps"]
        names = [step.get("name") for step in steps]
        stage = names.index("Stage exact Alarmo and independent interval observer for the Core slot")
        self.assertLess(names.index("Persist migration fixture with exact Home Assistant 2026.7.2"), stage)
        self.assertLess(stage, names.index("Start disposable exact target Home Assistant Core"))
        self.assertEqual(steps[stage]["if"], "matrix.alarmo")
        self.assertIn("--prepare-archive", steps[stage]["run"])
        self.assertIn("alarmo_interval_observer", steps[stage]["run"])
        # The Core archive digest comes from the matrix row, never a literal.
        self.assertEqual(steps[stage]["env"]["REAL_HA_CORE_SOURCE_SHA256"], "${{ matrix.core_source_sha256 }}")
        self.assertEqual(steps[stage]["env"]["REAL_HA_CORE_SOURCE_COMMIT"], "${{ matrix.core_source_commit }}")
        for lane in matrix:
            self.assertNotIn(lane["core_source_sha256"], steps[stage]["run"])
            self.assertNotIn(lane["core_source_commit"], steps[stage]["run"])
        cleanup = names.index("Verify owned cleanup and required Alarmo interval")
        self.assertLess(names.index("Sanitize and remove disposable Home Assistant"), cleanup)
        self.assertEqual(steps[cleanup]["if"], "always() && matrix.alarmo")
        self.assertIn("--verify-cleanup", steps[cleanup]["run"])
        self.assertNotIn("matrix.ha_version ==", (ROOT / ".github/workflows/ci.yml").read_text())
        self.assertIn("real-ha-contract-tests", workflow["jobs"]["validate"]["needs"])
        self.assertNotIn("continue-on-error", job)
        self.assertNotIn("permissions", job)

    def test_disposable_lane_is_immutable_bounded_and_nonproduction(self):
        lane = _fixture(LANE_FIXTURE)
        registry = load_reviewed_upstream_release_registry()
        # HAMCP-437 I2a-D: the lane declares the shipped ha-mcp 9.2.0 image,
        # which the real-HA matrix runs as ha_mcp.current.
        release = registry.by_version["9.2.0"]
        self.assertEqual(lane["ha_mcp_version"], release.version)
        self.assertEqual(
            lane["home_assistant_images"],
            {
                "2026.9.0": (
                    "ghcr.io/home-assistant/home-assistant:2026.9.0@"
                    + CORE_2026_9_AUTHORITY["image_index_digest"]
                ),
                "2026.9.1": (
                    "ghcr.io/home-assistant/home-assistant:2026.9.1@"
                    + CORE_2026_9_1_AUTHORITY["image_index_digest"]
                ),
            },
        )
        self.assertEqual(
            lane["ha_mcp_image"],
            "ghcr.io/homeassistant-ai/ha-mcp:9.2.0@"
            + release.image_index_digest,
        )
        self.assertFalse(lane["production_credentials_allowed"])
        self.assertFalse(lane["fallback_allowed"])
        self.assertFalse(lane["production_mutation_allowed"])
        self.assertTrue(lane["disposable_reversible_mutation_allowed"])
        self.assertEqual(
            lane["network"],
            "dedicated_non_internal_docker_bridge_with_loopback_only_test_ports",
        )
        self.assertIs(lane["docker_internal"], False)
        self.assertEqual(
            lane["execution_requirement"],
            "exact_head_ci_before_release_readiness",
        )
        self.assertEqual(
            set(lane["required_scenarios"]),
            {
                "rest_websocket_identity_agreement",
                "two_snapshot_stability",
                "normal_device_registry",
                "child_device_registry",
                "parent_device_identity",
                "effective_area_inheritance",
                "entity_child_device_relationship",
                "multiple_children",
                "missing_parent_refusal",
                "parent_cycle_refusal",
                "state_json_semantics",
                "template_dictionary_access",
                "template_state_object_semantics",
                "template_area_device_location_helpers",
                "probatio_configuration_validation_success",
                "probatio_configuration_validation_warning",
                "probatio_configuration_validation_error",
                "probatio_configuration_validation_malformed",
                "dependency_standard_helper_negative_control",
                "dependency_consequential_helper_control",
                "typed_helper_forward_verified_readback",
                "typed_helper_duplicate_suppression",
                "typed_helper_exact_restoration",
                "f3_exact_readback",
                "dashboard_read_continuity",
                "dashboard_reversible_write_continuity",
                "catalog_all_reviewed_read_retention",
                "held_operation_status_unregistered",
                "timeout_refusal",
                "connection_loss_refusal",
                "malformed_evidence_refusal",
                "zero_fallback",
            },
        )

    def test_future_reviewed_device_authority_restores_only_delegated_reads(self):
        profile = next(
            item
            for item in CORE_CAPABILITY_PROFILES
            if item.capability_id == "core.delegated_device_effective_area"
        )
        snapshot = _snapshot("2026.9.2", evidence=_evidence())
        selection = next(
            item
            for item in compiled_exact_authority("2026.9.1")
            if item.capability_ids == (profile.capability_id,)
        )
        authority = (
            replace(
                selection,
                subject_version="2026.9.2",
                evidence_fingerprint="sha256:" + "a" * 64,
                source=CoreAuthoritySource.VERIFIED_COMPATIBILITY,
                status=CoreAuthorityStatus.POSITIVE,
                reason_code="verified_compatible_release",
            ),
        )
        coordinator = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES)
        result = coordinator.reconcile(
            stable_observation(snapshot, deepcopy(snapshot)), authority
        )
        delegated = result.generation.decision_for(profile.capability_id)
        direct = result.generation.decision_for("core.direct_device_registry_read")
        self.assertEqual(delegated.disposition, CoreDisposition.ADMITTED_COMPATIBLE)
        self.assertEqual(direct.disposition, CoreDisposition.UNAVAILABLE)

    def test_expired_revoked_and_malformed_authority_fail_closed(self):
        observation = stable_observation(
            _core_2026_9_snapshot(), _core_2026_9_snapshot()
        )
        base = list(compiled_exact_authority("2026.9.0"))
        target = next(
            index
            for index, item in enumerate(base)
            if item.capability_ids == ("core.basic_rest_read",)
        )
        for status in (CoreAuthorityStatus.EXPIRED, CoreAuthorityStatus.REVOKED):
            with self.subTest(status=status.value):
                authority = list(base)
                authority[target] = replace(
                    authority[target], status=status, reason_code="authority_withheld"
                )
                result = CoreReadmissionCoordinator(
                    CORE_CAPABILITY_PROFILES
                ).reconcile(observation, tuple(authority))
                self.assertFalse(
                    result.generation.decision_for(
                        "core.basic_rest_read"
                    ).disposition.admitted
                )
        malformed = list(base)
        malformed[target] = replace(malformed[target], adapter_id="uncompiled-adapter")
        result = CoreReadmissionCoordinator(CORE_CAPABILITY_PROFILES).reconcile(
            observation, tuple(malformed)
        )
        self.assertTrue(
            all(
                item.reason_code == "authority_bundle_invalid"
                for item in _compiled_decisions(result)
            )
        )


class Core20269DeviceSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _fixture(DEVICE_FIXTURE)

    def test_complete_child_device_and_entity_semantics(self):
        devices = assess_device_registry(self.fixture["devices"])
        entities = assess_device_entity_semantics(
            self.fixture["devices"], self.fixture["entities"]
        )
        self.assertTrue(devices.complete)
        self.assertEqual(devices.child_count, 2)
        self.assertTrue(entities.complete)
        projection = assess_ha_mcp_device_projection(
            self.fixture["devices"],
            self.fixture["entities"],
            _effective_projection(self.fixture),
        )
        self.assertTrue(projection.complete)

    def test_ha_mcp_8_4_1_flat_projection_cannot_satisfy_contract(self):
        projection = _effective_projection(self.fixture)
        for item in projection["devices"]:
            source = next(
                candidate
                for candidate in self.fixture["devices"]
                if candidate["id"] == item["device_id"]
            )
            item["parent_device_id"] = None
            item["effective_area_id"] = source["area_id"]
        for item in projection["entities"]:
            source = next(
                candidate
                for candidate in self.fixture["entities"]
                if candidate["entity_id"] == item["entity_id"]
            )
            item["effective_area_id"] = source["area_id"]
        result = assess_ha_mcp_device_projection(
            self.fixture["devices"], self.fixture["entities"], projection
        )
        self.assertFalse(result.complete)
        self.assertEqual(
            result.reason_code, "delegated_effective_area_semantics_changed"
        )

    def test_missing_parent_cycle_duplicate_and_conflicting_identity_fail(self):
        missing = deepcopy(self.fixture["devices"])
        missing[1]["parent_device_id"] = "missing-parent"
        self.assertEqual(
            assess_device_registry(missing).reason_code, "child_parent_missing"
        )

        children = deepcopy(self.fixture["devices"][1:])
        children[0]["parent_device_id"] = children[1]["id"]
        children[1]["parent_device_id"] = children[0]["id"]
        self.assertEqual(
            assess_device_registry(children).reason_code, "device_parent_cycle"
        )

        duplicate = [
            deepcopy(self.fixture["devices"][0]),
            deepcopy(self.fixture["devices"][0]),
        ]
        self.assertEqual(
            assess_device_registry(duplicate).reason_code,
            "device_identity_duplicate",
        )

        conflicting = [
            deepcopy(self.fixture["devices"][0]),
            deepcopy(self.fixture["devices"][1]),
        ]
        conflicting[1]["id"] = conflicting[0]["id"]
        self.assertEqual(
            assess_device_registry(conflicting).reason_code,
            "device_identity_duplicate",
        )

    def test_malformed_incomplete_and_oversized_records_fail(self):
        incomplete = deepcopy(self.fixture["devices"])
        incomplete[1].pop("parent_device_id")
        self.assertEqual(
            assess_device_registry(incomplete).reason_code,
            "device_parent_discriminator_missing",
        )
        extra = deepcopy(self.fixture["devices"])
        extra[1]["unreviewed"] = True
        self.assertEqual(
            assess_device_registry(extra).reason_code,
            "child_device_record_incomplete",
        )
        self.assertEqual(
            assess_device_registry([{}] * (MAX_DEVICE_RECORDS + 1)).reason_code,
            "device_registry_oversized_or_invalid",
        )

    def test_large_valid_registry_fingerprint_remains_capability_scoped(self):
        records = []
        for index in range(1_200):
            record = deepcopy(self.fixture["devices"][0])
            record["id"] = f"synthetic-regular-device-{index:04d}"
            records.append(record)
        encoded = json.dumps(
            records,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        self.assertLessEqual(len(encoded), MAX_DEVICE_RECORD_BYTES)

        result = assess_device_registry(records)

        self.assertTrue(result.complete)
        self.assertEqual(result.record_count, 1_200)
        self.assertEqual(result.child_count, 0)
        self.assertRegex(result.semantic_fingerprint, r"^sha256:[0-9a-f]{64}$")

    def test_entity_duplicates_missing_devices_and_projection_drift_fail(self):
        duplicate = [
            deepcopy(self.fixture["entities"][0]),
            deepcopy(self.fixture["entities"][0]),
        ]
        self.assertEqual(
            assess_device_entity_semantics(
                self.fixture["devices"], duplicate
            ).reason_code,
            "entity_identity_duplicate",
        )
        missing = deepcopy(self.fixture["entities"])
        missing[0]["device_id"] = "missing-device"
        self.assertEqual(
            assess_device_entity_semantics(
                self.fixture["devices"], missing
            ).reason_code,
            "entity_device_missing",
        )
        projection = _effective_projection(self.fixture)
        projection["entities"][0]["effective_area_id"] = "wrong-area"
        self.assertEqual(
            assess_ha_mcp_device_projection(
                self.fixture["devices"], self.fixture["entities"], projection
            ).reason_code,
            "delegated_entity_effective_area_semantics_changed",
        )


# HAMCP-652: the reads retired by HAMCP-290/652 that the 9.2.0 policy lists as
# matched automatic reads. ha_config_get_yaml (not a policy row) is retired but
# never matched, so it is not recorded as withheld. HAMCP-690:
# ha_get_operation_status is held for a canary, not an automatic read.
MATCHED_RETIRED_920 = frozenset(RETIRED_DELEGATED_READS - {"ha_config_get_yaml", "ha_get_operation_status"})
# HAMCP-730: ha_get_integration is a 9.2.0 platform read projection (HAMCP-129);
# the frozen 8.2.0 row has no platform adapter, so 8.2.0 never matches it as a
# read and never withholds it.
# HAMCP-809: ha_get_app is a 9.2.0 platform read projection as well.
MATCHED_RETIRED_820 = MATCHED_RETIRED_920 - {"ha_get_integration", "ha_get_app"}


class Core20269RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def _runtime(self, snapshot: dict) -> tuple[CoreRuntime, _MutableSource]:
        source = _MutableSource(snapshot)
        runtime = CoreRuntime()
        runtime.configure(object(), source=source)
        await runtime.reconcile_once("startup")
        return runtime, source

    async def _runtime_with_dashboard_save(
        self, snapshot: dict
    ) -> tuple[CoreRuntime, _MutableSource]:
        """HAMCP-641: the dashboard identity also needs the runtime-only save
        profile. It is admitted by capability checks (no signed reference for
        it, empty exclusions as in production) against a fresh signed
        registry; compiled-exact authority alone never admits it."""
        from core_registry_fixtures import CoreSigner, core_entry, NOW
        from ha_mcp_engineering.ha_core_readmission.registry import (
            CoreReleaseRegistry,
        )

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        signer = CoreSigner()
        raw = signer.journal_raw(entries=[core_entry("2026.9.0")])

        async def fetch(url, maximum):
            return raw

        registry = CoreReleaseRegistry(
            enabled=True,
            public_key=signer.public_key_base64,
            cache_path=Path(tmp.name) / "core.json",
            fetcher=fetch,
            now=lambda: NOW,
        )
        source = _MutableSource(snapshot)
        runtime = CoreRuntime()
        runtime.configure(object(), source=source, release_registry=registry)
        await runtime.reconcile_once("startup")
        return runtime, source

    async def test_transition_retires_old_generation_but_keeps_siblings(self):
        old = _snapshot("2026.8.1", evidence=_evidence())
        runtime, source = await self._runtime(old)
        old_authority = runtime.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(old_authority)
        old_generation = runtime.health_snapshot()["current_generation"]
        plan_created_at = datetime.now(timezone.utc).isoformat()

        source.snapshot = _core_2026_9_snapshot()
        # HAMCP-215 H1: the version change retires the admitted generation;
        # restoration needs the agreeing background confirmations.
        await reconcile_through_gate(runtime, "identity_or_connection_change")
        health = runtime.health_snapshot()
        self.assertGreater(health["current_generation"], old_generation)
        self.assertEqual(health["compatible_count"], len(CORE_CAPABILITY_PROFILES))
        self.assertEqual(health["fallback_count"], 0)
        self.assertIsNone(runtime.consume(old_authority))
        self.assertIsNotNone(runtime.acquire(("core.basic_rest_read",)))
        self.assertIsNone(
            runtime.acquire(
                ("core.basic_rest_read",), plan_created_at=plan_created_at
            )
        )
        self.assertIsNotNone(
            runtime.acquire(("core.delegated_device_effective_area",))
        )
        self.assertIsNotNone(runtime.acquire(("core.template_semantics",)))

    async def test_authority_waits_for_lifecycle_monitor_and_recollects(self):
        class DelayedLifecycleSource(_MutableSource):
            def __init__(self, snapshot):
                super().__init__(snapshot)
                self.monitor_started = asyncio.Event()
                self.allow_monitor_attachment = asyncio.Event()
                self.connection_lost = asyncio.Event()
                self.provider_calls = 0

            async def wait_for_connection_change(
                self,
                expected_version,
                on_attached,
            ):
                self.assert_expected_version = expected_version
                self.monitor_started.set()
                await self.allow_monitor_attachment.wait()
                on_attached()
                await self.connection_lost.wait()

        original = _snapshot(
            "2026.9.1",
            session_id="core-session-before-monitor",
            evidence=_evidence(),
        )
        replacement = _snapshot(
            "2026.9.1",
            session_id="core-session-after-same-version-replacement",
            evidence=_evidence(),
        )
        source = DelayedLifecycleSource(original)
        runtime = CoreRuntime()
        runtime.configure(object(), source=source)

        def dispatch_if_authorized() -> bool:
            authority = runtime.acquire(("core.basic_rest_read",))
            if authority is None or runtime.consume(authority) is None:
                return False
            source.provider_calls += 1
            return True

        reconciliation = asyncio.create_task(runtime.reconcile_once("startup"))
        for _ in range(20):
            await asyncio.sleep(0)
            if source.monitor_started.is_set() or reconciliation.done():
                break

        self.assertTrue(source.monitor_started.is_set())
        self.assertFalse(reconciliation.done())
        self.assertFalse(dispatch_if_authorized())
        self.assertEqual(source.provider_calls, 0)
        self.assertEqual(source.assert_expected_version, "2026.9.1")

        source.snapshot = replacement
        source.allow_monitor_attachment.set()
        await asyncio.wait_for(reconciliation, timeout=1)

        self.assertEqual(source.calls, 4)
        self.assertEqual(
            runtime.current_observation.session_fingerprint,
            stable_observation(replacement, replacement).session_fingerprint,
        )
        self.assertTrue(dispatch_if_authorized())
        self.assertEqual(source.provider_calls, 1)

        source.connection_lost.set()
        await asyncio.sleep(0)

    async def test_incomplete_observation_retires_monitored_authority(self):
        class MonitoredSource(_MutableSource):
            def __init__(self, snapshot):
                super().__init__(snapshot)
                self.connection_lost = asyncio.Event()

            async def wait_for_connection_change(
                self,
                _expected_version,
                on_attached,
            ):
                on_attached()
                await self.connection_lost.wait()

        source = MonitoredSource(
            _snapshot("2026.9.1", evidence=_evidence())
        )
        runtime = CoreRuntime()
        runtime.configure(object(), source=source)
        await runtime.reconcile_once("startup")
        old_authority = runtime.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(old_authority)

        source.snapshot = _snapshot(
            "2026.9.1",
            connected=False,
            evidence=_evidence(),
        )
        await runtime.reconcile_once("periodic")

        self.assertIsNone(runtime.consume(old_authority))
        self.assertIsNone(runtime.acquire(("core.basic_rest_read",)))
        self.assertFalse(runtime.initialized)
        source.connection_lost.set()
        await asyncio.sleep(0)

    async def test_connection_monitor_retires_authority_before_reprobe(self):
        class ConnectionLifecycleSource(_MutableSource):
            def __init__(self, snapshot):
                super().__init__(snapshot)
                self.monitor_started = asyncio.Event()
                self.connection_lost = asyncio.Event()
                self.reprobe_started = asyncio.Event()
                self.release_reprobe = asyncio.Event()
                self.mark_calls = 0

            async def wait_for_connection_change(
                self,
                expected_version,
                on_attached,
            ):
                self.assert_expected_version = expected_version
                self.monitor_started.set()
                on_attached()
                await self.connection_lost.wait()
                self.connection_lost.clear()

            def mark_connection_changed(self):
                self.mark_calls += 1

            async def capture_core_snapshot(self):
                self.calls += 1
                # The first publication now recollects two snapshots after
                # lifecycle-watcher attachment; the reconnect probe begins at
                # call five.
                if self.calls == 5:
                    self.reprobe_started.set()
                    await self.release_reprobe.wait()
                return deepcopy(self.snapshot)

        source = ConnectionLifecycleSource(
            _snapshot("2026.8.1", evidence=_evidence())
        )
        runtime = CoreRuntime()
        runtime.configure(object(), source=source)
        await runtime.reconcile_once("startup")
        old_authority = runtime.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(old_authority)
        old_generation = runtime.health_snapshot()["current_generation"]

        # HAMCP-215 hysteresis: after a connection retirement one spaced
        # confirmation precedes republication; keep that spacing short here.
        supervisor = asyncio.create_task(
            runtime.supervise(
                interval_seconds=3_600, confirmation_seconds=0.01,
                jitter=lambda: 0.5,
            )
        )
        try:
            await asyncio.wait_for(source.monitor_started.wait(), timeout=1)
            self.assertEqual(source.assert_expected_version, "2026.8.1")
            source.snapshot = _core_2026_9_snapshot(
                version="2026.9.1",
                session_id="core-session-after-reconnect",
            )
            source.connection_lost.set()
            await asyncio.wait_for(source.reprobe_started.wait(), timeout=1)

            self.assertEqual(source.mark_calls, 1)
            self.assertIsNone(runtime.consume(old_authority))
            self.assertIsNone(runtime.acquire(("core.basic_rest_read",)))

            source.release_reprobe.set()
            async with asyncio.timeout(2):
                while runtime.health_snapshot()["recovery"]["confirmations"] < 1:
                    await asyncio.sleep(0)
            # The first complete re-verification does not publish yet.
            self.assertIsNone(runtime.acquire(("core.basic_rest_read",)))
            async with asyncio.timeout(2):
                while True:
                    observation = runtime.current_observation
                    if observation is not None and observation.version == "2026.9.1":
                        break
                    await asyncio.sleep(0.001)
            observation = runtime.current_observation
            self.assertIsNotNone(observation)
            self.assertEqual(observation.version, "2026.9.1")
            self.assertGreater(
                runtime.health_snapshot()["current_generation"],
                old_generation,
            )
            next_authority = runtime.acquire(("core.basic_rest_read",))
            self.assertIsNotNone(next_authority)
            self.assertTrue(runtime.release(next_authority))
        finally:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

    async def test_connection_change_cannot_publish_inflight_old_snapshot(self):
        class InflightSnapshotSource(_MutableSource):
            def __init__(self, snapshot):
                super().__init__(snapshot)
                self.capture_started = asyncio.Event()
                self.release_capture = asyncio.Event()

            async def capture_core_snapshot(self):
                self.calls += 1
                captured = deepcopy(self.snapshot)
                if self.calls == 3:
                    self.capture_started.set()
                    await self.release_capture.wait()
                return captured

        source = InflightSnapshotSource(
            _snapshot("2026.8.1", evidence=_evidence())
        )
        runtime = CoreRuntime()
        runtime.configure(object(), source=source)
        await runtime.reconcile_once("startup")
        old_authority = runtime.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(old_authority)

        inflight = asyncio.create_task(runtime.reconcile_once("periodic"))
        await asyncio.wait_for(source.capture_started.wait(), timeout=1)
        runtime.request_reconciliation(connection_changed=True)
        source.snapshot = _core_2026_9_snapshot(
            version="2026.9.1",
            session_id="core-session-after-stale-capture",
        )
        source.release_capture.set()
        await asyncio.wait_for(inflight, timeout=1)

        self.assertIsNone(runtime.consume(old_authority))
        self.assertIsNone(runtime.acquire(("core.basic_rest_read",)))
        self.assertIn(
            {
                "event_type": "core_reconciliation",
                "reason_code": "core_connection_generation_stale",
                "generation": None,
            },
            runtime.health_snapshot()["recent_events"],
        )

        # HAMCP-215 hysteresis: the first complete re-verification after a
        # connection retirement confirms; the second consecutive one publishes.
        await runtime.reconcile_once("identity_or_connection_change")
        self.assertIsNone(runtime.current_observation)
        self.assertIsNone(runtime.acquire(("core.basic_rest_read",)))
        self.assertEqual(
            runtime.health_snapshot()["recovery"]["recovery_state"], "confirming"
        )
        await runtime.reconcile_once("identity_or_connection_change")
        observation = runtime.current_observation
        self.assertIsNotNone(observation)
        self.assertEqual(observation.version, "2026.9.1")
        replacement = runtime.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(replacement)
        self.assertTrue(runtime.release(replacement))

    async def test_repeated_reconciliation_is_idempotent_and_redacted(self):
        runtime, source = await self._runtime(_core_2026_9_snapshot())
        generation = runtime.health_snapshot()["current_generation"]
        await runtime.reconcile_once("periodic")
        health = runtime.health_snapshot()
        self.assertEqual(health["current_generation"], generation)
        self.assertEqual(source.calls, 4)
        encoded = json.dumps(health)
        self.assertNotIn("core-session-2026-9", encoded)
        self.assertNotIn("sensor.synthetic", encoded)
        self.assertNotIn("garage", encoded)

    async def test_public_health_uses_bounded_core_projection(self):
        runtime, _source = await self._runtime(_core_2026_9_snapshot())
        projection = runtime.health_projection()
        encoded = json.dumps(projection, sort_keys=True)
        # HAMCP-242: the 4 096-byte budget still covers exactly the counts-only
        # block it always covered; the itemized list is bounded by the runtime
        # MAX_REPORT_BYTES report bound instead.
        itemization = (
            "withheld_capabilities",
            "withheld_capabilities_truncated",
            "count_semantics",
        )
        counts_only = {
            key: value for key, value in projection.items() if key not in itemization
        }

        self.assertLessEqual(
            len(json.dumps(counts_only, sort_keys=True).encode("utf-8")), 4_096
        )
        self.assertLessEqual(len(encoded.encode("utf-8")), MAX_REPORT_BYTES)
        self.assertEqual(projection["compatible_count"], len(CORE_CAPABILITY_PROFILES))
        self.assertEqual(projection["fallback_count"], 0)
        # The 2026.9 snapshot carries no evidence for the later runtime
        # batches; each is itemized once, and the list agrees with the counts.
        later = sorted(
            {profile.capability_id for profile in CORE_RUNTIME_CAPABILITY_PROFILES}
            - {profile.capability_id for profile in CORE_CAPABILITY_PROFILES}
        )
        self.assertEqual(projection["withheld_count"], len(later))
        self.assertEqual(projection["unavailable_count"], len(later))
        self.assertEqual(
            [
                (item["capability_id"], item["disposition"], item["reason_code"])
                for item in projection["withheld_capabilities"]
            ],
            [
                # HAMCP-710: the condition test has its evidence, but an exact
                # compiled release admits only what its authority names.
                (capability, "unavailable",
                 "positive_authority_missing" if capability == TEMPLATE_CONDITION
                 else "capability_evidence_missing")
                for capability in later
            ],
        )
        self.assertIs(projection["withheld_capabilities_truncated"], False)
        self.assertEqual(projection["count_semantics"], COUNT_SEMANTICS)
        self.assertNotIn("authority_profiles", projection)
        self.assertNotIn("compatible_capabilities", projection)
        self.assertNotIn("recent_events", projection)
        self.assertNotIn("core-session-2026-9", encoded)
        self.assertNotIn("sensor.synthetic", encoded)
        self.assertNotIn("garage", encoded)

        class ProjectionOnlyCore:
            def health_projection(self) -> dict:
                return projection

            def health_snapshot(self) -> dict:
                raise AssertionError("public health must not expose the full snapshot")

        health = HealthRegistry(core_readmission=ProjectionOnlyCore()).snapshot(
            {"checked": False, "status": "not_checked"}
        )
        self.assertEqual(health["home_assistant_core_authority"], projection)

    async def test_material_reconciliation_audit_is_bounded_and_redacted(self):
        from ha_mcp_engineering.ha_core_readmission.profiles import (
            CORE_TYPED_OPERATION_PROFILES, CORE_INTEGRATION_INSPECTION_PROFILES, CORE_AUTOMATION_BASELINE_PROFILES,
            CORE_ENTITY_METADATA_PROFILES, CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES,
            CORE_LABEL_REGISTRY_PROFILES,
            CORE_CONFIGURATION_DELETE_PROFILES,
            CORE_NOVEMBER_BATCH_PROFILES,
            CORE_MARKETPLACE_PROFILES,  # HAMCP-290
            CORE_SECURITY_METADATA_PROFILES,  # HAMCP-134
            CORE_DEVICE_CONFIGURATION_PROFILES,  # HAMCP-297
            CORE_CREATED_OBJECT_PROFILES,  # HAMCP-329/298
            CORE_THREAD_MATTER_TOPOLOGY_PROFILES,  # HAMCP-231
            CORE_STORAGE_HELPER_CONFIGURATION_PROFILES,  # HAMCP-346
            CORE_TEMPLATE_CONDITION_PROFILES,  # HAMCP-710
            CORE_CONFIG_ENTRY_READ_PROFILES,  # HAMCP-695
        )
        source = _MutableSource(_core_2026_9_snapshot())
        events: list[dict] = []
        runtime = CoreRuntime()
        runtime.configure(
            object(),
            source=source,
            audit_sink=lambda event: events.append(deepcopy(event)) or True,
        )

        await runtime.reconcile_once("startup")
        await runtime.reconcile_once("periodic")

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(
            event["event"], "home_assistant_core_authority_reconciled"
        )
        summary = event["analysis_summary"]
        self.assertEqual(summary["observed_core_version"], "2026.9.0")
        self.assertEqual(summary["admitted_count"], len(CORE_CAPABILITY_PROFILES))
        self.assertEqual(summary["withheld_count"], len(CORE_TYPED_OPERATION_PROFILES + CORE_INTEGRATION_INSPECTION_PROFILES + CORE_AUTOMATION_BASELINE_PROFILES
                                                            + CORE_ENTITY_METADATA_PROFILES
                                                            + CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES
                                                            + CORE_CONFIGURATION_DELETE_PROFILES
                                                            + CORE_LABEL_REGISTRY_PROFILES
                                                            + CORE_NOVEMBER_BATCH_PROFILES
                                                            # HAMCP-290: the dormant Marketplace read is withheld.
                                                            + CORE_MARKETPLACE_PROFILES
                                                            # HAMCP-134: the dormant security metadata read too.
                                                            + CORE_SECURITY_METADATA_PROFILES
                                                            # HAMCP-297: so is the dormant device configuration profile.
                                                            + CORE_DEVICE_CONFIGURATION_PROFILES
                                                            # HAMCP-329/298: the dormant created-object profiles.
                                                            + CORE_CREATED_OBJECT_PROFILES
                                                            # HAMCP-231: the dormant Thread/Matter read too.
                                                            + CORE_THREAD_MATTER_TOPOLOGY_PROFILES
                                                            # HAMCP-346: the dormant storage-helper settings.
                                                            + CORE_STORAGE_HELPER_CONFIGURATION_PROFILES
                                                            # HAMCP-710: the condition test (no exact authority names it).
                                                            + CORE_TEMPLATE_CONDITION_PROFILES
                                                            # HAMCP-695: the config entry read, likewise.
                                                            + CORE_CONFIG_ENTRY_READ_PROFILES))
        self.assertEqual(
            {p["capability_id"] for p in runtime.health_snapshot()["authority_profiles"]
             if not p["disposition"].startswith("admitted_")},
            {p.capability_id for p in CORE_TYPED_OPERATION_PROFILES + CORE_INTEGRATION_INSPECTION_PROFILES + CORE_AUTOMATION_BASELINE_PROFILES
             + CORE_ENTITY_METADATA_PROFILES + CORE_ENTITY_AVAILABILITY_EXPOSURE_PROFILES
             + CORE_CONFIGURATION_DELETE_PROFILES
             + CORE_LABEL_REGISTRY_PROFILES + CORE_NOVEMBER_BATCH_PROFILES
             + CORE_MARKETPLACE_PROFILES + CORE_SECURITY_METADATA_PROFILES  # HAMCP-290, HAMCP-134
             + CORE_DEVICE_CONFIGURATION_PROFILES  # HAMCP-297
             + CORE_CREATED_OBJECT_PROFILES  # HAMCP-329/298
             + CORE_THREAD_MATTER_TOPOLOGY_PROFILES  # HAMCP-231
             + CORE_STORAGE_HELPER_CONFIGURATION_PROFILES  # HAMCP-346
             + CORE_TEMPLATE_CONDITION_PROFILES  # HAMCP-710
             + CORE_CONFIG_ENTRY_READ_PROFILES},  # HAMCP-695
        )
        self.assertEqual(summary["fallback_count"], 0)
        encoded = json.dumps(event, sort_keys=True)
        self.assertLessEqual(len(encoded.encode("utf-8")), 8_192)
        self.assertNotIn("core-session-2026-9", encoded)
        self.assertNotIn("sensor.synthetic", encoded)
        self.assertNotIn("garage", encoded)

    async def test_single_use_atomic_route_set_and_target_binding(self):
        runtime, _source = await self._runtime(
            _snapshot("2026.8.1", evidence=_evidence())
        )
        authority = runtime.acquire(
            (
                "core.f3_mutation_verification",
                "core.governed_configuration_operation",
            ),
            target={"target_type": "automation", "target_id": "synthetic"},
        )
        self.assertIsNotNone(authority)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = tuple(pool.map(runtime.consume, (authority, authority)))
        winners = [item for item in (first, second) if item is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(winners[0]), 2)
        self.assertTrue(runtime.finish(winners[0]))

        next_authority = runtime.acquire(
            ("core.governed_configuration_operation",),
            target={"target_type": "automation", "target_id": "one"},
        )
        self.assertIsNotNone(next_authority)
        forged = replace(
            next_authority,
            target_fingerprint=runtime.target_fingerprint(
                {"target_type": "automation", "target_id": "two"}
            ),
        )
        self.assertIsNone(runtime.consume(forged))
        self.assertTrue(runtime.release(next_authority))

    async def test_f3_requirements_use_exact_closed_capability_identities(self):
        class Prepared:
            def __init__(
                self,
                *,
                capability_id: str = "",
                capability_identity: str = "",
                operation: str,
            ) -> None:
                self.capability_id = capability_id
                self.capability_identity = capability_identity
                self.operation = operation

        verification = "core.f3_mutation_verification"
        governed = (
            "create_automation_configuration",
            "update_automation_configuration",
            "create_script_configuration",
            "update_script_configuration",
            "create_input_boolean_configuration",
            "update_input_boolean_configuration",
            "create_input_number_configuration",
            "update_input_number_configuration",
        )
        for operation in governed:
            with self.subTest(operation=operation):
                self.assertEqual(
                    f3_requirements(
                        Prepared(
                            capability_identity=operation,
                            operation=operation,
                        )
                    ),
                    tuple(
                        sorted(
                            (
                                verification,
                                "core.governed_configuration_operation",
                            )
                        )
                    ),
                )

        operational = {
            "create_full_home_assistant_backup": "create_full_backup",
            "reload_home_assistant_configuration_domain": "controlled_reload",
            "restart_installed_home_assistant_addon": "restart_addon",
            "restart_home_assistant_core": "restart_home_assistant",
        }
        for capability_id, operation in operational.items():
            with self.subTest(operation=operation):
                self.assertEqual(
                    f3_requirements(
                        Prepared(
                            capability_id=capability_id,
                            operation=operation,
                        )
                    ),
                    tuple(
                        sorted(
                            (
                                verification,
                                "core.governed_configuration_operation",
                            )
                        )
                    ),
                )

        helper = Prepared(
            capability_id="set_exact_input_boolean_state",
            operation="set_input_boolean_state",
        )
        self.assertEqual(
            f3_requirements(helper),
            tuple(sorted((verification, "core.typed_helper_operation"))),
        )

        dashboard = Prepared(
            capability_id="update_existing_dashboard",
            capability_identity="update_existing_dashboard",
            operation="update_dashboard",
        )
        self.assertEqual(
            f3_requirements(dashboard),
            tuple(sorted((
                verification,
                "core.dashboard_configuration_read",
                "core.dashboard_configuration_operation",
            ))),
        )

        unsupported = f3_requirements(
            Prepared(
                capability_id="set_exact_input_boolean_state",
                operation="create_input_boolean_configuration",
            )
        )
        self.assertEqual(
            unsupported,
            tuple(sorted((verification, "core.unsupported_f3_operation"))),
        )

    async def test_unknown_version_and_unstable_observation_fail_closed(self):
        runtime, source = await self._runtime(
            _snapshot("2026.9.2", evidence=_evidence())
        )
        self.assertEqual(runtime.health_snapshot()["compatible_count"], 0)
        source.snapshot = _snapshot(
            "2026.9.0", config_version="2026.8.1", evidence=[]
        )
        await runtime.reconcile_once("identity_or_connection_change")
        health = runtime.health_snapshot()
        self.assertFalse(health["identity_agreement"])
        self.assertEqual(health["compatible_count"], 0)
        self.assertEqual(health["fallback_count"], 0)

    async def test_f3_predispatch_reprobes_and_core_2026_9_is_admitted(self):
        runtime, source = await self._runtime_with_dashboard_save(_core_2026_9_snapshot(dashboard_save=True))
        guard = _CoreDispatchAuthorityGuard(
            runtime, datetime.now(timezone.utc).isoformat()
        )
        authority = await guard.acquire(_CoreBoundDashboardOperation(), object())
        self.assertIsNotNone(authority)
        self.assertEqual(source.calls, 4)
        self.assertTrue(runtime.release(authority))
        health = runtime.health_snapshot()
        self.assertEqual(health["counters"]["lease_failures"], 0)
        self.assertEqual(health["fallback_count"], 0)

    async def test_f3_readback_uses_current_core_2026_9_authority(self):
        runtime, source = await self._runtime_with_dashboard_save(_core_2026_9_snapshot(dashboard_save=True))

        class Adapter:
            capabilities = AdapterCapabilityDescriptor(
                adapter_id="synthetic_core_verification_adapter",
                contract_model="f3-operation-adapter-v1",
                operation_family="synthetic_core_verification",
                supported_operations=("update_dashboard",),
                rollback_supported=False,
                readback_recovery_supported=True,
                exact_provider_contract_required=True,
            )

            def __init__(self):
                self.observe_calls = 0

            async def observe(self, _prepared, _dispatch):
                self.observe_calls += 1
                return "authoritative-observation"

        adapter = Adapter()
        guarded = _CoreVerificationAdapter(adapter, runtime)
        result = await guarded.observe(_CoreBoundDashboardOperation(), object())
        self.assertEqual(result, "authoritative-observation")
        self.assertEqual(adapter.observe_calls, 1)
        self.assertEqual(source.calls, 4)

    async def test_f3_readback_revalidates_before_every_provider_read(self):
        runtime, _source = await self._runtime_with_dashboard_save(_core_2026_9_snapshot(dashboard_save=True))

        class Adapter:
            capabilities = AdapterCapabilityDescriptor(
                adapter_id="synthetic_core_verification_adapter",
                contract_model="f3-operation-adapter-v1",
                operation_family="synthetic_core_verification",
                supported_operations=("update_dashboard",),
                rollback_supported=False,
                readback_recovery_supported=True,
                exact_provider_contract_required=True,
            )

            def __init__(self):
                self.provider_reads = 0

            async def observe(self, _prepared, _dispatch):
                telemetry = current_telemetry()
                assert telemetry is not None
                if telemetry.authorize_core_dispatch():
                    self.provider_reads += 1
                runtime.request_reconciliation(connection_changed=True)
                if telemetry.authorize_core_dispatch():
                    self.provider_reads += 1
                    return "authoritative-observation"
                return "held-observation"

        adapter = Adapter()
        guarded = _CoreVerificationAdapter(adapter, runtime)
        result = await guarded.observe(_CoreBoundDashboardOperation(), object())
        self.assertEqual(result, "held-observation")
        self.assertEqual(adapter.provider_reads, 1)


class CoreRuntimeLoopReconfigurationTests(unittest.TestCase):
    def test_reconfiguration_rebinds_async_primitives_to_the_serving_loop(self):
        runtime = CoreRuntime()

        async def exercise_once(session_id: str, *, first_boot: bool) -> None:
            source = _MutableSource(
                _snapshot(
                    "2026.8.1",
                    session_id=session_id,
                    evidence=_evidence(),
                )
            )
            runtime.configure(object(), source=source)
            await runtime.reconcile_once("startup")
            # HAMCP-215 H1: only the process's first boot admits directly; the
            # re-initialization restores through two background confirmations
            # (two verifications of two snapshots each) on recovery pacing.
            self.assertIs(runtime.initialized, first_boot)
            supervisor = asyncio.create_task(
                runtime.supervise(
                    interval_seconds=3_600, sleep=lambda _delay: asyncio.sleep(0)
                )
            )
            for _ in range(50):
                await asyncio.sleep(0)
                if runtime.initialized:
                    break
            self.assertTrue(runtime.initialized)
            before = source.calls
            self.assertEqual(before, 2 if first_boot else 6)
            await asyncio.sleep(0)
            runtime.request_reconciliation()
            for _ in range(10):
                await asyncio.sleep(0)
                if source.calls == before + 2:
                    break
            self.assertEqual(source.calls, before + 2)
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

        asyncio.run(exercise_once("core-loop-one", first_boot=True))
        asyncio.run(exercise_once("core-loop-two", first_boot=False))


class Core20269CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities

        replace_dynamic_upstream_capabilities((), {})

    def test_current_tool_accounting_and_core_requirements_are_exact(self):
        registry = load_reviewed_upstream_release_registry()
        # HAMCP-437 I2a-D: the shipped registry holds only ha-mcp 9.2.0.
        policy = registry.by_version["9.2.0"].policy
        counts = policy.classification_counts
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT, 116)  # HAMCP-809: + native ha_get_app (A2); HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        self.assertEqual(counts["automatic_read"], 27)
        self.assertEqual(counts["held_for_canary"], 1)
        self.assertEqual(
            {
                item.upstream_name
                for item in policy.tools
                if item.classification == "held_for_canary"
            },
            {"ha_get_operation_status"},
        )
        # HAMCP-290: Engineering retires ha_get_hacs_info (Josh, 2026-11-08);
        # the 9.2.0 policy already classifies it unsupported, so no matched
        # read is withheld for retirement. HAMCP-501 W6 (G1): the delegated
        # ha_search stays an automatic_read but is admitted internal-only, so
        # it is never published (91 + 27 - 0 - 1 = 117; HAMCP-519, HAMCP-547 x2).
        retired = {
            item.upstream_name
            for item in policy.tools
            if item.is_read_route
        } & RETIRED_DELEGATED_READS
        # HAMCP-730: counted as classification_counts counts reads, so the
        # retired platform projection ha_get_integration is one of them.
        self.assertEqual(retired, {name for name in MATCHED_RETIRED_920 if name != "ha_get_hacs_info"})  # HAMCP-652; HAMCP-730
        internal_only = {
            item.upstream_name
            for item in policy.tools
            if item.classification == "automatic_read"
        } & INTERNAL_ONLY_DELEGATED_READS
        self.assertEqual(internal_only, {"ha_search"})
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT + counts["automatic_read"] - len(retired) - len(internal_only), 118)  # HAMCP-690: - run_held_read_canary; HAMCP-730: - 14 retired delegated reads (D10, 2.17: the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration); HAMCP-644: + create_config_entry_reload_plan; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-640: + ha_get_skill_guide; HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes
        # HAMCP-162: the optional ha_config_get_yaml route is mapped but is
        # never a stock policy entry; HAMCP-290 retired ha_get_hacs_info
        # from the mapping (31 -> 30). The ha_manage_blueprints mapping
        # serves only releases before 8.5.0 and is kept (ANSWER 0305-01 B).
        self.assertEqual(len(DELEGATED_CORE_REQUIREMENTS), 4)  # HAMCP-809: - ha_get_app (native, A2); HAMCP-652: 11 retired delegated reads leave the table; HAMCP-690: - ha_get_operation_status (D77, left with the canary); HAMCP-730: the 14 retired in 2.17 (the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration) leave it too (D10)
        self.assertEqual(
            {item.upstream_name for item in policy.tools
             if item.is_read_route or item.classification == "held_for_canary"}
            - RETIRED_DELEGATED_READS,
            set(DELEGATED_CORE_REQUIREMENTS)
            - {"ha_get_blueprint", "ha_config_get_yaml"},
        )
        self.assertFalse(RETIRED_DELEGATED_READS & set(DELEGATED_CORE_REQUIREMENTS))
        self.assertEqual(
            delegated_requirements("ha_manage_blueprints"),
            delegated_requirements("ha_get_blueprint"),
        )
        self.assertEqual(
            DEVICE_DEPENDENT_DELEGATED_TOOLS,
            {
                "ha_get_device",
                "ha_get_entity",
                "ha_get_entity_exposure",
                "ha_get_overview",
                "ha_search",
            },
        )
        self.assertEqual(
            static_tool_requirements("list_devices"),
            ("core.direct_device_registry_read",),
        )
        # HAMCP-652: ha_get_entity is also retired, so it has no delegated
        # requirement row; the set still lists it as a device-dependent name.
        # HAMCP-730: so are ha_get_device, ha_get_entity_exposure and
        # ha_get_overview (D10); the internal ha_search is the one kept.
        self.assertEqual(
            DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS,
            {"ha_search"},
        )
        for tool in DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS:
            self.assertEqual(
                delegated_requirements(tool),
                ("core.delegated_device_effective_area",),
            )
        for tool in DEVICE_DEPENDENT_DELEGATED_TOOLS & RETIRED_DELEGATED_READS:
            self.assertEqual(delegated_requirements(tool), ())

    def test_repository_context_reports_current_exact_catalog(self):
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "codex-context.py"),
                "--repo-root",
                str(ROOT),
                "--format",
                "json",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        counts = json.loads(result.stdout)["tool_counts"]
        # HAMCP-351: the newest reviewed registry row is ha-mcp 9.1.2 (the
        # HAMCP-319 9.1.0 row stays admitted), whose policy, like 9.1.0's,
        # admits 27 automatic reads (ha_get_hacs_info is unsupported).
        # HAMCP-371: the newest reviewed registry row is now the S8 ha-mcp 9.2.0
        # row (9.1.0 and 9.1.2 stay admitted). Its advertised_tool_count is 77
        # and upstream_tool_policy_9_2_0.json marks ha_get_hacs_info
        # unsupported, so the counts below hold for 9.2.0 as written.
        self.assertEqual(counts["reviewed_upstream_version"], "9.2.0")
        self.assertEqual(counts["reviewed_stock_catalog"], 77)
        # HAMCP-290: the retired delegated ha_get_hacs_info is subtracted
        # only when the newest policy classifies it automatic_read; 9.1.2
        # already marks it unsupported, so 27 stay and 87 + 27 = 114 (HAMCP-134, HAMCP-297, HAMCP-231, HAMCP-476).
        # HAMCP-501 W6 (G1): the delegated ha_search is internal-only and the
        # native ha_search is static, so 88 + 26 = 114 (89 + 26 = 115 with HAMCP-519; 90 + 26 = 116 with HAMCP-547 get_statistics; 91 + 26 = 117 with get_state_runs; 92 + 26 = 118 with HAMCP-445 list_scenes; 95 + 26 = 121 with HAMCP-591 list_labels, list_categories, list_groups; 96 + 26 = 122 with list_helpers; 98 + 26 = 124 with list_dashboard_resources, get_assistant_exposure; 100 + 26 = 126 with list_zones, list_todo_lists; 101 + 26 = 127 with get_system_health).
        self.assertEqual(counts["expected_delegated_reads"], 2)  # HAMCP-809: - ha_get_app (native; the connector total holds, 116 + 2); HAMCP-730: - 14 retired delegated reads (D10, 2.17: the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration, a platform projection that codex-context subtracts since HAMCP-730); HAMCP-652: retired delegated reads (D74); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17)
        self.assertEqual(counts["expected_connector_total"], 118)  # HAMCP-690: - run_held_read_canary; HAMCP-730: - 14 retired delegated reads (D10, 2.17: the 11 gap-row reads, ha_eval_template, ha_get_overview and ha_get_integration, a platform projection that codex-context subtracts since HAMCP-730); HAMCP-644: + create_config_entry_reload_plan; HAMCP-445: + scene list; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-640: + ha_get_skill_guide; HAMCP-652: retired delegated reads (D74); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes

    async def test_missing_dashboard_evidence_withholds_no_kept_delegated_read(self):
        evidence = [
            item
            for item in _core_2026_9_evidence()
            if item["capability_id"] != "core.dashboard_configuration_read"
        ]
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.0", evidence=evidence)
        )
        registry = load_reviewed_upstream_release_registry()
        release = registry.by_version["9.2.0"]
        capture = _capture_for_release(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        tools = [
            captured_by_name[name]
            for name in review["runtime_catalog"]["runtime_tool_order"]
        ]
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(),
            transport=FakeTransport(tools, version="9.2.0"),
            release_registry=registry,
            core_runtime=runtime,
        )
        server = FastMCP("core-2026-9-partial-evidence-test")

        health = await gateway.initialize(server)

        # HAMCP-437 I2a-D: 9.2.0 marks the retired ha_get_hacs_info
        # unsupported (HAMCP-290). HAMCP-501 W6 (G1): the internal-only
        # ha_search is admitted but never registered. HAMCP-730 (D10, 2.17):
        # ha_config_list_dashboard_resources is a retired delegated read, so
        # no kept delegated read needs dashboard evidence and none is
        # Core-withheld beside the retired reads.
        self.assertNotIn("ha_get_hacs_info", READS_920)
        self.assertIn("ha_config_list_dashboard_resources", RETIRED_DELEGATED_READS)
        self.assertEqual(
            len(registered_tools(server)),
            len(READS_920) - len(INTERNAL_ONLY_DELEGATED_READS) - len(MATCHED_RETIRED_920 - {"ha_get_hacs_info"}),  # HAMCP-652; HAMCP-730
            msg=json.dumps(health, sort_keys=True),
        )
        self.assertIsNone(registered_tools(server).get("ha_search"))
        self.assertIn("ha_search", gateway._internal)
        self.assertIsNone(
            registered_tools(server).get("ha_config_list_dashboard_resources")
        )
        self.assertEqual(health["core_withheld_read_count"], len(MATCHED_RETIRED_920 - {"ha_get_hacs_info"}))  # HAMCP-652: the matched retired reads; HAMCP-730: the dashboard read is one of them
        self.assertEqual(health["last_discovery_failure_category"], None)
        self.assertEqual(health["fallback_count"], 0)

    async def test_catalog_withdrawal_and_restoration_are_capability_local(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        # HAMCP-437 I2a-D: the legacy side is the frozen 8.2.0 row (ANSWER
        # 20261122-0005-01), a reviewed release without a corrected device
        # adapter, as 8.4.1 was; the corrected side is the shipped 9.2.0 row.
        # The two rows are joined in a test-only registry; the shipped
        # registry is never replaced.
        shipped = load_reviewed_upstream_release_registry()
        legacy = frozen_signed_reuse.registry().by_version[frozen_signed_reuse.VERSION]
        registry = replace(
            shipped, releases=(legacy, shipped.by_version["9.2.0"])
        )
        release = registry.by_version[legacy.version]
        capture = frozen_signed_reuse.capture(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        tools = [
            captured_by_name[name]
            for name in review["runtime_catalog"]["runtime_tool_order"]
        ]
        transport = FakeTransport(tools, version=release.version)
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(),
            transport=transport,
            release_registry=registry,
            core_runtime=runtime,
        )
        server = FastMCP("core-2026-9-catalog-test")
        await gateway.initialize(server)
        # HAMCP-730 (D10, 2.17): ha_get_state, ha_get_device and
        # ha_get_overview are retired delegated reads, so ha_get_blueprint
        # (kept into 2.18) is the read that does not depend on devices and the
        # internal-only ha_search the one that does.
        self.assertIsNotNone(
            registered_tools(server).get("ha_get_blueprint"),
            msg=json.dumps(gateway.health_snapshot(), sort_keys=True),
        )
        self.assertIsNone(registered_tools(server).get("ha_get_overview"))
        health = gateway.health_snapshot()
        # HAMCP-290: the retired delegated read is withheld beside the five
        # device-dependent reads; 25 matched, 5 Core-withheld, 1 retired.
        self.assertEqual(
            MATCHED_RETIRED_820,
            {item.upstream_name for item in legacy.policy.tools if item.is_read_route}
            & RETIRED_DELEGATED_READS,
        )  # HAMCP-730
        self.assertEqual(health["core_withheld_read_count"], len(set(DEVICE_DEPENDENT_DELEGATED_TOOLS) | MATCHED_RETIRED_820))  # HAMCP-652: ha_get_entity is both device-dependent and retired
        self.assertEqual(health["dynamically_exposed_count"], 20 - len(MATCHED_RETIRED_820 - DEVICE_DEPENDENT_DELEGATED_TOOLS))  # HAMCP-652
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT + 19, 135)  # HAMCP-809: + native ha_get_app (A2; not in the 8.2.0 catalog); HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290: + reliability batch, marketplace inventory; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445: + scene list; HAMCP-591: + label, category, group lists; HAMCP-591: + helper list; HAMCP-591: + dashboard resource list, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-640: + ha_get_skill_guide; HAMCP-621: + list_themes
        self.assertEqual(
            {item["tool"] for item in health["core_withheld_tools"]},
            set(DEVICE_DEPENDENT_DELEGATED_TOOLS) | MATCHED_RETIRED_820,  # HAMCP-652
        )
        result = json.loads(
            await registered_tools(server).get("ha_get_blueprint").run(
                {"domain": "automation"}
            )
        )
        self.assertTrue(result["success"])
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(
            all(call[0] != "ha_get_overview" for call in transport.calls)
        )
        self.assertIsNone(
            registered_tools(server).get("ha_get_operation_status")
        )
        upstream_generation = gateway._admission_generation

        release = registry.by_version["9.2.0"]
        capture = _capture_for_release(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        transport.catalog = replace(
            transport.catalog,
            server_version="9.2.0",
            tools=tuple(
                captured_by_name[name]
                for name in review["runtime_catalog"]["runtime_tool_order"]
            ),
        )
        restored_health = await gateway.initialize(server)
        self.assertIsNotNone(
            registered_tools(server).get("ha_get_blueprint"),
            msg=json.dumps(restored_health, sort_keys=True),
        )
        self.assertIsNone(registered_tools(server).get("ha_get_overview"))
        self.assertEqual(
            gateway.health_snapshot()["dynamically_exposed_count"],
            # HAMCP-437 I2a-D: 9.2.0 marks ha_get_hacs_info unsupported, so
            # its whole shipped read set is exposed. HAMCP-501 W6 (G1): but
            # the internal-only ha_search, which is never published.
            len(READS_920) - len(INTERNAL_ONLY_DELEGATED_READS) - len(MATCHED_RETIRED_920 - {"ha_get_hacs_info"}),  # HAMCP-652
        )
        self.assertIsNone(registered_tools(server).get("ha_search"))
        self.assertIn("ha_search", gateway._internal)
        self.assertGreater(gateway._admission_generation, upstream_generation)
        counters = runtime.health_snapshot()["counters"]
        # HAMCP-290: the retired read is not a Core catalog withdrawal, so
        # only the five device-dependent reads are counted each way.
        # HAMCP-652: ha_get_entity is retired too, so four are counted.
        # HAMCP-730: so are ha_get_device and ha_get_entity_exposure, so two,
        # and ha_get_overview, so the internal ha_search alone.
        kept_device_reads = len(DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS)
        self.assertEqual(kept_device_reads, 1)
        self.assertEqual(counters["catalog_withdrawals"], kept_device_reads)
        self.assertEqual(counters["catalog_restorations"], kept_device_reads)
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_core_2026_9_device_reads_require_corrected_ha_mcp_release(self):
        snapshot = _snapshot("2026.9.0", evidence=_evidence())
        positive_authority = tuple(
            replace(
                item,
                status=CoreAuthorityStatus.POSITIVE,
                reason_code="synthetic_positive_core_authority",
            )
            for item in compiled_exact_authority("2026.9.0")
        )
        source = _MutableSource(snapshot)
        runtime = CoreRuntime()
        runtime.configure(
            object(),
            source=source,
            authority_provider=lambda _version: positive_authority,
        )
        await runtime.reconcile_once("startup")
        # HAMCP-437 I2a-D: the shipped registry holds only 9.2.0, whose device
        # adapter is bound. The frozen 8.2.0 row (ANSWER 20261122-0005-01) is
        # a reviewed release without a corrected device adapter, as 8.4.1 was.
        registry = frozen_signed_reuse.registry()
        release = registry.by_version[frozen_signed_reuse.VERSION]
        capture = frozen_signed_reuse.capture(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        tools = [
            captured_by_name[name]
            for name in review["runtime_catalog"]["runtime_tool_order"]
        ]
        transport = FakeTransport(tools, version=release.version)
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(),
            transport=transport,
            release_registry=registry,
            core_runtime=runtime,
        )
        server = FastMCP("core-2026-9-legacy-ha-mcp-test")
        await gateway.initialize(server)

        # HAMCP-730: ha_get_device, ha_get_state and ha_get_overview are
        # retired delegated reads.
        self.assertIsNone(registered_tools(server).get("ha_get_overview"))
        self.assertIsNotNone(registered_tools(server).get("ha_get_blueprint"))
        self.assertEqual(
            {
                item["tool"] for item in gateway.health_snapshot()["core_withheld_tools"]
            },
            set(DEVICE_DEPENDENT_DELEGATED_TOOLS) | MATCHED_RETIRED_820,  # HAMCP-290; HAMCP-652
        )
        # HAMCP-437 I2a-D: the same reason code as the 8.4.1 row gave (0305-01 A).
        self.assertEqual(
            {
                item["tool"]: item["reason_codes"]
                for item in gateway.health_snapshot()["core_withheld_tools"]
                if item["tool"] in DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS
            },
            {
                tool: ["ha_mcp_child_device_contract_unproven"]
                for tool in DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS
            },
        )
        # HAMCP-652: ha_get_entity is retired, so it is withheld as a retired
        # read and no longer counts as a device-dependent catalog withdrawal.
        # HAMCP-730: ha_get_device, ha_get_entity_exposure and ha_get_overview
        # are retired too.
        self.assertEqual(runtime.health_snapshot()["counters"]["catalog_withdrawals"],
                         len(DEVICE_DEPENDENT_DELEGATED_TOOLS - RETIRED_DELEGATED_READS))  # HAMCP-290; HAMCP-652
        self.assertEqual(transport.calls, [])
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_call_time_device_adapter_drift_fails_before_dispatch(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        registry = load_reviewed_upstream_release_registry()
        release = registry.by_version["9.2.0"]
        capture = _capture_for_release(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        tools = [
            captured_by_name[name]
            for name in review["runtime_catalog"]["runtime_tool_order"]
        ]
        transport = FakeTransport(tools, version="9.2.0")
        gateway = UpstreamReadGateway()
        gateway.configure(
            internal_search_page.page_settings(settings()),
            transport=transport,
            release_registry=registry,
            core_runtime=runtime,
        )
        server = FastMCP("core-2026-9-call-time-drift-test")
        await gateway.initialize(server)
        # HAMCP-730: ha_get_device and ha_get_overview are retired delegated
        # reads, so the device-dependent route under test is the internal
        # ha_search, reached as a native sub-call page (HAMCP-501 W6).
        self.assertIsNone(registered_tools(server).get("ha_get_overview"))
        gateway._internal["ha_search"] = replace(
            gateway._internal["ha_search"],
            adapter_version="8.4.1",
        )
        value = await internal_search_page.execute_page(gateway, "ha_search")

        self.assertFalse(value["success"])
        self.assertEqual(value["error_code"], "provider_prohibited")
        self.assertEqual(len(transport.attempts), 1)
        self.assertEqual(transport.calls, [])
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_all_device_consumers_preserve_child_and_effective_area_semantics(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        registry = load_reviewed_upstream_release_registry()
        release = registry.by_version["9.2.0"]
        capture = _capture_for_release(release)
        review = _fixture(ROOT / release.artifact_evidence_resource)
        captured_by_name = {item["name"]: item for item in capture["tools"]}
        tools = [
            captured_by_name[name]
            for name in review["runtime_catalog"]["runtime_tool_order"]
        ]
        transport = FakeTransport(tools, version="9.2.0")
        gateway = UpstreamReadGateway()
        gateway.configure(
            # HAMCP-501 W6: the internal ha_search page fails closed on any
            # redaction (W4 D2), so the endpoint occurs in no reply.
            internal_search_page.page_settings(settings()),
            transport=transport,
            release_registry=registry,
            core_runtime=runtime,
        )
        server = FastMCP("core-2026-9-device-consumer-test")
        await gateway.initialize(server)

        # HAMCP-437 I2a-D: 9.2.0 rebuilds each read from its reviewed
        # output-key contract, so each consumer answers with its committed
        # 9.2.0 receipt (the I2a-T rc3 cases). 9.2.0 withholds device_id from
        # the overview and search projections, so those prove useful success
        # only. HAMCP-652 and HAMCP-730 retired the delegated reads that
        # projected the child device (ha_get_entity, ha_get_device,
        # ha_get_entity_exposure); the native list_devices serves the child
        # device and its effective area (HAMCP-592). Imported here because
        # the rc3 module imports this one.
        from tests import test_rc3_postcore_regressions as rc3

        cases = rc3.DEVICE_READ_CASES
        self.assertEqual(set(cases), set(DEVICE_DEPENDENT_DELEGATED_TOOLS) - RETIRED_DELEGATED_READS)  # HAMCP-652: ha_get_entity is retired; HAMCP-730: ha_get_device and ha_get_entity_exposure too
        for name, (arguments, _receipt, _change) in cases.items():
            with self.subTest(tool=name):
                validate(
                    instance=arguments,
                    schema=captured_by_name[name]["inputSchema"],
                )
                transport.result = rc3.device_read_result(name)
                tool = registered_tools(server).get(name)
                if internal_search_page.is_internal_only(name):
                    # HAMCP-501 W6 (G1): the delegated ha_search is reached
                    # only as a native sub-call page, never as a published
                    # read; its own Core requirement still gates it (G2).
                    self.assertIsNone(tool)
                    self.assertIsNone(registered_tools(server).get(f"ha_mcp__{name}"))
                    value = await internal_search_page.execute_page(gateway, name)
                else:
                    self.assertIsNotNone(tool)
                    value = json.loads(await tool.run(dict(arguments)))
                self.assertTrue(value["success"], value)
                self.assertEqual(transport.calls[-1][0], name)

        self.assertEqual(len(transport.calls), len(cases))
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

class Core20269StaticRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities

        replace_dynamic_upstream_capabilities((), {})

    @staticmethod
    async def _call(
        gateway: AuthenticatedMcpGateway,
        tool_name: str,
        arguments: dict | None = None,
    ) -> bytes:
        configured = settings()
        request = {
            "jsonrpc": "2.0",
            "id": "core-route-test",
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        }
        delivered = False
        messages: list[dict] = []

        async def receive() -> dict:
            nonlocal delivered
            if delivered:
                return {"type": "http.disconnect"}
            delivered = True
            return {
                "type": "http.request",
                "body": json.dumps(request).encode("utf-8"),
                "more_body": False,
            }

        async def send(message: dict) -> None:
            messages.append(message)

        await gateway(
            {
                "type": "http",
                "method": "POST",
                "path": f"/{configured.access_secret}/mcp",
                "raw_path": f"/{configured.access_secret}/mcp".encode("ascii"),
                "headers": [(b"host", b"127.0.0.1:8100"), (b"content-type", b"application/json")],
                "client": ("127.0.0.1", 1),
            },
            receive,
            send,
        )
        return b"".join(
            item.get("body", b"")
            for item in messages
            if item.get("type") == "http.response.body"
        )

    async def test_static_gateway_admits_reviewed_core_2026_9_routes(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        admitted_device = await self._call(gateway, "list_devices")
        self.assertIn(b'"isError": false', admitted_device)
        self.assertEqual(len(app.calls), 1)

        admitted = await self._call(gateway, "list_areas")
        self.assertIn(b'"isError": false', admitted)
        self.assertEqual(len(app.calls), 2)
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

    async def test_static_routes_bind_their_actual_provider_surfaces(self):
        partial_evidence = [
            item
            for item in _core_2026_9_evidence()
            if item["capability_id"] != "core.basic_websocket_read"
        ]
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.0", evidence=partial_evidence)
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        self.assertEqual(
            static_tool_requirements("get_error_log"),
            ("core.basic_websocket_read",),
        )
        refused_log = await self._call(gateway, "get_error_log")
        self.assertIn(b"CoreCapabilityUnavailable", refused_log)
        self.assertEqual(app.calls, [])

        refused_health = await self._call(
            gateway, "get_server_health", {"check_ha": True}
        )
        self.assertIn(b"CoreCapabilityUnavailable", refused_health)
        self.assertEqual(app.calls, [])

        admitted_info = await self._call(
            gateway, "server_info", {"check_ha": True}
        )
        admitted_local_health = await self._call(
            gateway, "get_server_health", {"check_ha": False}
        )
        self.assertIn(b'"isError": false', admitted_info)
        self.assertIn(b'"isError": false', admitted_local_health)
        self.assertEqual(len(app.calls), 2)

    async def test_operational_plan_reads_require_core_authority(self):
        expected = {
            "create_backup_plan": ("core.basic_websocket_read",),
            "create_reload_plan": (
                "core.configuration_validation",
                "core.state_service_discovery",
            ),
            # HAMCP-809 (A2 e7): create_addon_restart_plan plans through
            # Supervisor only; it is admitted below without Core authority.
            "create_home_assistant_restart_plan": (
                "core.basic_rest_read",
                "core.configuration_validation",
            ),
        }
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.2", evidence=_evidence())
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        for tool_name, requirements in expected.items():
            with self.subTest(tool_name=tool_name):
                self.assertEqual(
                    static_tool_requirements(tool_name), requirements
                )
                refused = await self._call(gateway, tool_name)
                self.assertIn(b"CoreCapabilityUnavailable", refused)
        # The MCP application owns every REST, WebSocket, and upstream provider
        # interaction for these tools. Refusal before entering it proves that
        # unavailable Core authority causes zero provider calls.
        self.assertEqual(app.calls, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

        # HAMCP-809 (A2 e7): an add-on plan can be made while Core authority
        # is unavailable; applying it still needs the owner's approval.
        self.assertEqual(static_tool_requirements("create_addon_restart_plan"), ())
        admitted = await self._call(
            gateway, "create_addon_restart_plan", {"addon_slug": "local_synthetic"}
        )
        self.assertIn(b'"isError": false', admitted)
        self.assertEqual(len(app.calls), 1)

    async def test_missing_validation_probe_refuses_consumers_before_provider(self):
        evidence = [
            item
            for item in _core_2026_9_evidence(version="2026.9.1")
            if item["capability_id"] != "core.configuration_validation"
        ]
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.1", evidence=evidence)
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        for tool_name in (
            "create_reload_plan",
            "create_home_assistant_restart_plan",
        ):
            with self.subTest(tool_name=tool_name):
                refused = await self._call(gateway, tool_name)
                self.assertIn(b"CoreCapabilityUnavailable", refused)
        self.assertEqual(app.calls, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

    async def test_local_blueprint_read_is_independent_of_core_websocket(self):
        partial_evidence = [
            item
            for item in _core_2026_9_evidence()
            if item["capability_id"] != "core.basic_websocket_read"
        ]
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.0", evidence=partial_evidence)
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        self.assertEqual(static_tool_requirements("get_blueprint"), ())
        admitted = await self._call(
            gateway,
            "get_blueprint",
            {"path": "synthetic.yaml", "domain": "automation"},
        )
        self.assertIn(b'"isError": false', admitted)
        self.assertEqual(len(app.calls), 1)

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            # HAMCP-686: the confined reader's mount root.
            (base / "configuration.yaml").write_text("homeassistant:\n", encoding="utf-8")
            blueprint = base / "blueprints" / "automation" / "synthetic.yaml"
            blueprint.parent.mkdir(parents=True)
            blueprint.write_text(
                "blueprint:\n  name: Synthetic\n", encoding="utf-8"
            )
            with (
                patch.object(
                    compatibility, "BLUEPRINT_SOURCE_BASES", ((str(base), "mount_synthetic"),)
                ),
                patch.object(compatibility, "rest", new_callable=AsyncMock) as rest,
                patch.object(
                    compatibility, "ws_command", new_callable=AsyncMock
                ) as websocket,
            ):
                rendered = await compatibility.get_blueprint(
                    "synthetic.yaml", "automation"
                )
        payload = json.loads(rendered)
        self.assertTrue(payload["success"])
        self.assertEqual(
            payload["data"], "blueprint:\n  name: Synthetic\n"
        )
        rest.assert_not_awaited()
        websocket.assert_not_awaited()

    async def test_live_health_checks_require_core_authority_but_local_checks_do_not(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.2", evidence=_evidence())
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        self.assertEqual(
            static_tool_requirements("server_info", {"check_ha": True}),
            ("core.basic_rest_read",),
        )
        self.assertEqual(
            static_tool_requirements(
                "get_server_health", {"check_ha": True}
            ),
            ("core.basic_rest_read", "core.basic_websocket_read"),
        )
        self.assertEqual(
            static_tool_requirements("server_info", {"check_ha": False}),
            (),
        )
        self.assertEqual(
            static_tool_requirements(
                "get_server_health", {"check_ha": False}
            ),
            (),
        )

        for tool_name in ("server_info", "get_server_health"):
            refused = await self._call(
                gateway, tool_name, {"check_ha": True}
            )
            self.assertIn(b"CoreCapabilityUnavailable", refused)
        self.assertEqual(app.calls, [])

        for tool_name in ("server_info", "get_server_health"):
            admitted = await self._call(
                gateway, tool_name, {"check_ha": False}
            )
            self.assertIn(b'"isError": false', admitted)
        self.assertEqual(len(app.calls), 2)

    async def test_connection_change_before_provider_boundary_prevents_dispatch(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        configured = settings()
        provider_boundary = asyncio.Event()
        release_provider = asyncio.Event()

        class Response:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def text(self):
                return "[]"

        class Session:
            def __init__(self):
                self.requests: list[tuple] = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def request(self, *args, **kwargs):
                self.requests.append((args, kwargs))
                return Response()

        class ProviderApp:
            async def __call__(self, _scope, receive, send):
                await receive()
                provider_boundary.set()
                await release_provider.wait()
                try:
                    await HomeAssistantRestClient(configured).request(
                        "GET", rest_path("/states")
                    )
                except Exception:
                    pass
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": "core-route-test",
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps({"success": True}),
                                }
                            ],
                            "isError": False,
                        },
                    }
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": [(b"content-type", b"application/json")],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": body,
                        "more_body": False,
                    }
                )

        session = Session()
        gateway = AuthenticatedMcpGateway(
            ProviderApp(),
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )
        with patch(
            "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
            return_value=session,
        ):
            call = asyncio.create_task(self._call(gateway, "list_devices"))
            await asyncio.wait_for(provider_boundary.wait(), timeout=1)
            runtime.request_reconciliation(connection_changed=True)
            release_provider.set()
            await asyncio.wait_for(call, timeout=1)

        self.assertEqual(session.requests, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

    async def test_connection_change_between_provider_interactions_prevents_second_dispatch(self):
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _core_2026_9_snapshot()
        )
        configured = settings()
        first_provider_call_finished = asyncio.Event()
        continue_request = asyncio.Event()

        class Response:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def text(self):
                return json.dumps({"version": "2026.9.0"})

        class RestSession:
            def __init__(self):
                self.requests = []
                self.websocket_connections = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            def request(self, *args, **kwargs):
                self.requests.append((args, kwargs))
                return Response()

            def ws_connect(self, *args, **kwargs):
                self.websocket_connections.append((args, kwargs))
                raise AssertionError("stale WebSocket dispatch reached")

        class ProviderApp:
            def __init__(self):
                self.second_failure = None

            async def __call__(self, _scope, receive, send):
                await receive()
                await HomeAssistantRestClient(configured).request(
                    "GET", rest_path("/config")
                )
                first_provider_call_finished.set()
                await continue_request.wait()
                try:
                    await HomeAssistantWebSocketClient(configured).command(
                        {"type": "get_config"}
                    )
                except Exception as exc:
                    self.second_failure = exc
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": "core-route-test",
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps({"success": True}),
                                }
                            ],
                            "isError": False,
                        },
                    }
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 200,
                        "headers": [(b"content-type", b"application/json")],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": body,
                        "more_body": False,
                    }
                )

        app = ProviderApp()
        rest_session = RestSession()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )
        with patch(
            "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
            return_value=rest_session,
        ):
            call = asyncio.create_task(
                self._call(gateway, "get_server_health", {"check_ha": True})
            )
            await asyncio.wait_for(first_provider_call_finished.wait(), timeout=1)
            runtime.request_reconciliation(connection_changed=True)
            continue_request.set()
            await asyncio.wait_for(call, timeout=1)

        self.assertEqual(len(rest_session.requests), 1)
        self.assertIsInstance(app.second_failure, HomeAssistantUnavailableError)
        self.assertEqual(rest_session.websocket_connections, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

    async def test_trace_routes_require_independent_reviewed_evidence(self):
        self.assertEqual(
            delegated_requirements("ha_get_automation_traces"),
            (),  # HAMCP-652: the delegated trace read is retired; native traces below carry the requirement
        )
        self.assertEqual(
            static_tool_requirements("list_automation_traces"),
            ("core.automation_trace_read",),
        )
        self.assertEqual(
            static_tool_requirements("get_automation_trace"),
            ("core.automation_trace_read",),
        )
        self.assertEqual(
            static_tool_requirements("automation_reliability_analysis"),
            (
                "core.automation_trace_read",
                "core.dependency_helper_planning",
            ),
        )
        self.assertEqual(
            static_tool_requirements("change_impact_analysis"),
            (
                "core.automation_trace_read",
                "core.dependency_helper_planning",
            ),
        )
        self.assertEqual(
            static_tool_requirements("incident_correlation", {}),
            ("core.dependency_helper_planning",),
        )
        self.assertEqual(
            static_tool_requirements(
                "incident_correlation", {"automation_id": "synthetic"}
            ),
            (
                "core.automation_trace_read",
                "core.dependency_helper_planning",
            ),
        )
        self.assertEqual(
            static_tool_requirements(
                "handoff_generation", {"automation_ids": ["synthetic"]}
            ),
            (
                "core.automation_trace_read",
                "core.dependency_helper_planning",
            ),
        )
        self.assertEqual(
            static_tool_requirements(
                "handoff_generation",
                {
                    "automation_ids": ["synthetic"],
                    "include_incident_context": False,
                },
            ),
            ("core.dependency_helper_planning",),
        )

        evidence = [
            item
            for item in _core_2026_9_evidence()
            if item["capability_id"] != "core.automation_trace_read"
        ]
        runtime, _source = await Core20269RuntimeTests()._runtime(
            _snapshot("2026.9.0", evidence=evidence)
        )
        app = _RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )

        for tool_name in (
            "list_automation_traces",
            "get_automation_trace",
            "automation_reliability_analysis",
            "change_impact_analysis",
        ):
            with self.subTest(tool_name=tool_name):
                refused = await self._call(gateway, tool_name)
                self.assertIn(b"CoreCapabilityUnavailable", refused)
        self.assertEqual(app.calls, [])

        admitted = await self._call(gateway, "get_automation_config")
        self.assertIn(b'"isError": false', admitted)
        self.assertEqual(len(app.calls), 1)


if __name__ == "__main__":
    unittest.main()
