"""HAMCP-897 (NEW-C): nothing in the server calls ha-mcp any more.

One real start runs here (``create_application`` and ``_serve``) with an
ha-mcp address configured and Core admitted. While its listener is open, the
health routes and every registered tool are called over MCP. Every way out to
ha-mcp is closed and counted: every MCP client session, the HTTP transport it
would run over, and a name lookup of the configured host. The count must stay
at zero, without an exception (HAMCP-898): the store of that start holds a plan
that ha-mcp once executed, and the other stored kinds each get a start of their
own. The plan-tool test shows that no new plan can become one.
"""

from __future__ import annotations

import asyncio
import contextlib
from copy import deepcopy
import dataclasses
from datetime import datetime, timedelta, timezone
import functools
import itertools
import json
from pathlib import Path
import shutil
import socket
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx
from mcp.client.session import ClientSession
from mcp.client.streamable_http import (
    StreamableHTTPTransport,
    streamablehttp_client,
)

from tests import test_beta_v2 as beta
from tests import test_hamcp898_stored_ha_mcp_plans as stored
from tests.support.process_isolation import restore_after_class
from tests.hamcp069b_fixtures import exposure_entry
from tests.hamcp071_fixtures import scene_registry_entry
from tests.hamcp232_helper_options_fixtures import (
    FILTER_LOWPASS,
    SyntheticOptionsFlowRest,
)
from tests.test_beta_observability import preserve_create_application_state
from tests.test_hamcp809_addon_lifecycle import (
    SELF,
    FakeSupervisor,
    info,
    self_record,
)

from ha_mcp_engineering import application
from ha_mcp_engineering.bulk_executor import BULK_EXECUTOR
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
from ha_mcp_engineering.governance import GOVERNANCE
from ha_mcp_engineering.governance import runtime as governance_runtime
from ha_mcp_engineering.governance.operational_lifecycle import (
    _engineering_runtime_ready,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.ha_core_readmission.models import (
    CORE_IDENTITY,
    CORE_PROTOCOL,
    CoreAuthoritySelection,
    CoreAuthoritySource,
    CoreAuthorityStatus,
)
from ha_mcp_engineering.ha_core_readmission.profiles import (
    CORE_RUNTIME_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.providers.supervisor_addons import SupervisorRestTransport
from ha_mcp_engineering.providers.supervisor_self import (
    SupervisorSelfAddonIdentityResolver,
)
from ha_mcp_engineering.tools import registered_tools
from ha_mcp_engineering.tools.registry import get_registered_server

HA_MCP_HOST = "ha-mcp.invalid"
HA_MCP_URL = f"http://{HA_MCP_HOST}:9583/closed-upstream-path/mcp"
MCP_HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
HEX32, HEX64 = "a" * 32, "b" * 64
# A control call's ID starts with its own time and is refused when old.
OPERATION_ID = f"{int(time.time())}-" + "c" * 32
UUID = "00000000-0000-4000-8000-000000000001"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
START, END = (
    (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    for hours in (6, 1)
)
AUTOMATION = {
    "alias": "Synthetic automation",
    "trigger": [{"platform": "state", "entity_id": "binary_sensor.sample"}],
    "condition": [],
    "action": [{"service": "notify.sample", "data": {"message": "after"}}],
    "mode": "single",
}

# Every registered tool, with arguments its schema accepts. A tool that is
# missing here fails the test, so a new tool cannot escape the check.
ENTRY_ID = "A" * 26
ARGUMENTS: dict[str, dict] = {
    "apply_change_plan": {"plan_id": HEX32},
    "approve_change_plan": {"plan_id": HEX32, "expected_plan_hash": HEX64},
    "automation_reliability_analysis": {"automation_id": "sample"},
    "automation_reliability_batch_analysis": {"automation_ids": ["sample"]},
    "call_service": {"domain": "homeassistant", "service": "update_entity"},
    "cancel_execution_task": {"task_id": HEX32},
    "capture_automation_baseline": {},
    "capture_automation_trace": {"automation_id": "sample"},
    "change_impact_analysis": {
        "entity_id": "light.sample", "operation": "remove_entity",
    },
    "check_config": {},
    "compare_automation_baselines": {
        "earlier_capture_id": HEX32, "later_capture_id": "d" * 32,
    },
    "configuration_integrity_analysis": {},
    "control_device_configuration": {
        "entity_id": "switch.sample", "action": "turn_on",
        "operation_id": OPERATION_ID,
    },
    "control_fan": {
        "entity_id": "fan.sample", "action": "turn_on",
        "operation_id": OPERATION_ID,
    },
    "control_helper": {
        "entity_id": "input_boolean.sample", "action": "turn_on",
        "operation_id": OPERATION_ID,
    },
    "control_power": {
        "entity_id": "light.sample", "action": "turn_on",
        "operation_id": OPERATION_ID,
    },
    "create_addon_restart_plan": {"addon_slug": "sample_addon"},
    "create_backup_plan": {},
    "create_change_plan": {
        "title": "Synthetic", "description": "Synthetic change",
        "operation": "update_automation", "automation_id": "sample",
        "proposed_config": {**AUTOMATION, "alias": "Synthetic changed"},
    },
    "create_config_entry_reload_plan": {"entry_id": ENTRY_ID},
    "create_configuration_delete_plan": {
        "deletions": [{"resource_type": "script", "target_id": "sample"}],
        "reason": "Synthetic",
    },
    "create_configuration_plan": {
        "title": "Synthetic", "description": "Synthetic change",
        "operations": [{
            "operation_id": "change", "action": "update",
            "resource_type": "automation", "target_id": "sample",
            "proposed_config": AUTOMATION,
        }],
    },
    "create_dashboard_metadata_plan": {
        "url_path": "sample-board", "title": "Synthetic",
    },
    "create_dashboard_update_plan": {
        "title": "Synthetic", "description": "Synthetic change",
        "url_path": "sample-board",
        "patch_operations": [
            {"operation_id": "rename", "operation": "replace",
             "path": "/views/0/title", "value": "After"},
        ],
    },
    "create_entity_availability_exposure_plan": {
        "operation": "disable", "entity_ids": ["light.sample"],
    },
    "create_entity_metadata_plan": {
        "entity_id": "light.sample", "name": "Synthetic",
    },
    "create_helper_options_plan": {
        "changes": [{
            "entity_id": "sensor.sample", "set": {"precision": 1},
        }],
        "reason": "Synthetic",
    },
    "create_helper_state_plan": {
        "entity_id": "input_boolean.sample", "desired_state": "off",
    },
    "create_home_assistant_restart_plan": {},
    "create_input_select_option_plan": {
        "entity_id": "input_select.sample", "option": "One",
        "reason": "Synthetic",
    },
    "create_label_plan": {
        "operations": [{"operation": "create", "name": "Synthetic"}],
    },
    "create_reload_plan": {"reload_target": "automation"},
    "create_scene_configuration_plan": {"config_id": "sample", "name": "After"},
    "dashboard_integrity_analysis": {"url_path": "sample-board"},
    "delete_automation": {"automation_id": "sample"},
    "entity_dependency_analysis": {"entity_id": "light.sample"},
    "get_assistant_exposure": {"entity_id": "light.sample"},
    "get_audit_log": {},
    "get_automation_config": {"automation_id": "sample"},
    "get_automation_run_counts": {"automation_ids": ["automation.sample"]},
    "get_automation_trace": {"automation_id": "sample", "run_id": HEX32},
    "get_backup_inventory": {},
    "get_blueprint": {"path": "sample/blueprint.yaml"},
    "get_calendar_events": {
        "entity_id": "calendar.sample", "start": START, "end": END,
    },
    "get_change_plan": {"plan_id": HEX32},
    "get_configuration_definitions": {"entity_ids": ["light.sample"]},
    "get_core_log_history": {},
    "get_dashboard_config": {"url_path": "sample-board"},
    "get_entity": {"entity_id": "light.sample"},
    "get_error_log": {},
    "get_execution_task": {"task_id": HEX32},
    "get_helper_settings": {},
    "get_history": {"entity_id": "light.sample"},
    "get_history_slices": {"entity_id": "light.sample", "start": START},
    "get_incident_logs": {"sources": ["core"], "start": START},
    "get_integration_inspection": {
        "alarm_entity_id": "alarm_control_panel.sample",
    },
    "get_logbook": {"entity_id": "light.sample"},
    "get_marketplace_inventory": {},
    "get_overview": {},
    "get_recorder_settings": {},
    "get_scene_config": {"config_id": "sample"},
    "get_script_config": {"script_id": "sample"},
    "get_script_trace": {"script_id": "sample", "run_id": HEX32},
    "get_security_metadata": {},
    "get_server_health": {},
    "get_state_runs": {
        "entity_id": "light.sample", "start": START, "end": END,
        "match": {"states": ["on"]},
    },
    "get_statistics": {},
    "get_system_health": {},
    "get_thread_matter_topology": {},
    "get_todo_items": {"entity_id": "todo.sample"},
    "get_trace_snapshot": {"snapshot_id": HEX32},
    "get_unregistered_entities": {},
    "ha_config_get_yaml": {"yaml_path": "template"},
    "ha_get_app": {},
    "ha_get_skill_guide": {},
    "ha_search": {"query": "sample"},
    "handoff_generation": {},
    "incident_correlation": {"focus_entity_id": "light.sample"},
    "inspect_governance_record": {
        "record_kind": "change_plan", "record_id": HEX32,
    },
    "list_areas": {},
    "list_assistant_exposure": {},
    "list_automation_traces": {"automation_id": "sample"},
    "list_automations": {},
    "list_blueprints": {},
    "list_capabilities": {},
    "list_categories": {"scope": "automation"},
    "list_change_plans": {},
    "list_config_entries": {},
    "list_config_flows": {},
    "list_dashboard_resources": {},
    "list_dashboards": {},
    "list_dead_entities": {},
    "list_devices": {},
    "list_entity_registry": {},
    "list_execution_tasks": {},
    "list_groups": {},
    "list_helpers": {"helper_type": "all"},
    "list_labels": {},
    "list_persons": {},
    "list_repairs": {},
    "list_scenes": {},
    "list_script_traces": {"script_id": "sample"},
    "list_services": {},
    "list_themes": {},
    "list_todo_lists": {},
    "list_trace_snapshots": {},
    "list_zones": {},
    "reload_domain": {"domain": "automation"},
    "render_template": {"template": "{{ 1 }}"},
    "reverify_configuration_task": {
        "task_id": HEX32, "expected_plan_hash": HEX64, "request_id": UUID,
    },
    "rollback_change": {"plan_id": HEX32},
    "search_entities": {"query": "sample"},
    "search_services": {"query": "light"},
    "server_info": {},
    "set_automation_trace_watch": {"action": "list"},
    "upsert_automation": {
        "automation_id": "sample", "config_json": json.dumps(AUTOMATION),
    },
}

# Names an older client may still send; H1 retires the last of them.
RETIRED_NAMES = {
    "ha_get_blueprint": "upstream_not_admitted",
    "ha_mcp__ha_search": "upstream_not_admitted",
    "ha_get_system_health": "upstream_not_admitted",
    "ha_manage_blueprints": "core_requirement_unmapped",
    "ha_config_get_dashboard": "core_requirement_unmapped",
}


class HaMcpCall(RuntimeError):
    """A call to ha-mcp that the fence stopped."""


class Fence:
    """Close and count every way out to ha-mcp."""

    def __init__(self):
        self.attempts: list[str] = []
        self.lookups: set[str] = set()

    def _refuse(self, name):
        def refused(*_args, **_kwargs):
            self.attempts.append(name)
            raise HaMcpCall(name)
        return refused

    @contextlib.contextmanager
    def closed(self):
        def lookup(host, *_args, **_kwargs):
            name = host.decode() if isinstance(host, bytes) else str(host)
            self.lookups.add(name)
            if name == HA_MCP_HOST:
                self.attempts.append("lookup")
            # No name resolves here, so a tool that opens its own connection to
            # Home Assistant takes its real "Core cannot be reached" path.
            raise socket.gaierror(socket.EAI_NONAME, "synthetic: no such name")

        with contextlib.ExitStack() as stack:
            # The classes, not the functions that open them: a function can be
            # imported by name before this patch, and would then escape it.
            for opened in (ClientSession, StreamableHTTPTransport):
                stack.enter_context(patch.object(
                    opened, "__init__", self._refuse(opened.__name__)))
            stack.enter_context(patch.object(socket, "getaddrinfo", lookup))
            yield self


class SyntheticCoreSource:
    """A Core that proves every profile this release knows."""

    async def capture_core_snapshot(self):
        return beta.core_snapshot("2026.8.1", evidence=[
            {
                "capability_id": profile.capability_id,
                "passed_checks": list(profile.required_checks),
                "semantic_fingerprint": (
                    profile.contract_fingerprint
                    if profile.capability_class.semantic else None
                ),
            }
            for profile in CORE_RUNTIME_CAPABILITY_PROFILES
        ])


def every_profile_approved(version):
    """What the signed Core list would say if it approved every profile."""

    return tuple(
        CoreAuthoritySelection(
            source=CoreAuthoritySource.VERIFIED_COMPATIBILITY,
            status=CoreAuthorityStatus.POSITIVE,
            profile_id=profile.profile_id,
            profile_version=profile.profile_version,
            adapter_id=profile.adapter_id,
            subject_identity=CORE_IDENTITY, subject_version=version,
            protocol=CORE_PROTOCOL, capability_ids=(profile.capability_id,),
            reason_code="synthetic_positive_core_authority",
            evidence_fingerprint="sha256:" + "a" * 64,
        )
        for profile in CORE_RUNTIME_CAPABILITY_PROFILES
    )


STATES = [
    {
        "entity_id": entity_id, "state": "on",
        "attributes": {"friendly_name": "Synthetic"},
        "last_changed": "2026-12-01T00:00:00+00:00",
        "last_updated": "2026-12-01T00:00:00+00:00",
    }
    for entity_id in (
        "light.sample", "switch.sample", "fan.sample",
        "input_boolean.sample", "binary_sensor.sample",
        "automation.sample",
    )
] + [{
    "entity_id": "input_select.sample", "state": "Two",
    "attributes": {"options": ["One", "Two"]},
    "last_changed": "2026-12-01T00:00:00+00:00",
    "last_updated": "2026-12-01T00:00:00+00:00",
}]
SCENE = {
    "id": "sample", "name": "Before",
    "entities": {"light.sample": {"state": "on"}},
}
STATES.append({
    "entity_id": "scene.sample", "state": "unknown",
    "attributes": {
        "id": "sample", "friendly_name": "Before", "entity_id": ["light.sample"],
    },
    "last_changed": "2026-12-01T00:00:00+00:00",
    "last_updated": "2026-12-01T00:00:00+00:00",
})
HELPER_ENTRY_ID = "B" * 26
BOARD = {
    "id": "sample_board", "url_path": "sample-board", "mode": "storage",
    "title": "Before", "show_in_sidebar": True, "require_admin": False,
}
SERVICES = {
    domain: {"reload": {"fields": {}}, "turn_on": {"fields": {}}}
    for domain in ("automation", "script", "input_boolean", "input_number")
}
SERVICES["homeassistant"] = {"reload_config_entry": {"fields": {}}}


class OptionsFlow:
    """The options form of one synthetic filter helper."""

    config_entries: dict = {}
    entries: dict = {}

    def __init__(self):
        self.config_entries, self.entries = {}, {}
        self.rest = SyntheticOptionsFlowRest(self)
        self.rest.add_entry(
            HELPER_ENTRY_ID, "filter", "lowpass", FILTER_LOWPASS, ("sensor.sample",),
        )


FLOW = OptionsFlow()
SUPERVISOR = FakeSupervisor({"sample_addon": info("sample_addon")})
SUPERVISOR.self_record = self_record()


async def rest_reply(_client, method, path, *args, **kwargs):
    path = str(path)
    if path.startswith("/config/config_entries/options/flow"):
        return await FLOW.rest.request(method, path, *args, **kwargs)
    if path == "/config":
        return {"version": "2026.8.1", "location_name": "Synthetic",
                "state": "RUNNING", "components": ["automation"]}
    if path == "/config/core/check_config":
        return {"result": "valid", "errors": None, "warnings": None}
    if path.rstrip("/").endswith("/states"):
        return [dict(item) for item in STATES]
    if "/states/" in path:
        wanted = path.rsplit("/", 1)[-1]
        return next((dict(i) for i in STATES if i["entity_id"] == wanted), None)
    if "/config/automation/config/" in path:
        return {"id": "sample", **AUTOMATION}
    if "/config/script/config/" in path:
        return {"alias": "Synthetic", "sequence": [{"delay": 1}]}
    if "/config/scene/config/" in path:
        return json.loads(json.dumps(SCENE))
    if path.startswith("/logbook/"):
        return "[]"
    if path == "/template":
        return "synthetic"
    if path.rstrip("/").endswith("/services"):
        return [{"domain": "light", "services": {"turn_on": {}}}]
    return {}


async def websocket_reply(_client, payload, *_args, **_kwargs):
    kind = payload.get("type", "")
    if kind == "backup/info":
        return {"backups": [], "state": "idle", "last_action_event": None,
                "agent_errors": {}}
    if kind == "get_services":
        return SERVICES
    if kind == "get_states":
        return [dict(item) for item in STATES]
    if kind == "config_entries/get_single":
        entry_id = payload["entry_id"]
        return {"config_entry": FLOW.config_entries.get(entry_id) or {
            "entry_id": entry_id, "domain": "sample", "state": "loaded",
            "source": "user", "disabled_by": None, "title": "Synthetic",
        }}
    if kind == "config/entity_registry/get":
        entity_id = payload["entity_id"]
        return dict(FLOW.entries.get(entity_id) or exposure_entry(entity_id))
    if kind == "config/entity_registry/list":
        return [dict(item) for item in FLOW.entries.values()] + [
            exposure_entry("script.sample", platform="script", unique_id="sample",
                           id="a1" * 16),
            scene_registry_entry("scene.sample", "sample", SCENE)]
    if kind == "lovelace/dashboards/list":
        return [dict(BOARD)]
    if kind == "lovelace/config":
        return {"views": [{"title": "Before", "cards": []}]}
    return {} if kind.endswith(("/get", "/info")) else []


async def websocket_batch(client, payloads, *_args, **_kwargs):
    return [(True, await websocket_reply(client, item)) for item in payloads]


def every_core_profile_admitted():
    """Let each call through the real Core gate, which is not under test here.

    A call refused at that gate would end before its tool runs and prove
    nothing about ha-mcp.
    """

    configure = application.CORE_READMISSION.configure
    return patch.object(
        application.CORE_READMISSION, "configure",
        lambda *args, **kwargs: configure(
            *args, **{**kwargs, "authority_provider": every_profile_approved}),
    )


# Every name under which a stored record says "ha-mcp executes this".
HA_MCP_PROVIDERS = frozenset({
    "upstream_dashboard", "upstream_operational_backup",
    "upstream_operational_lifecycle", "upstream_read_gateway", "ha_mcp", "ha-mcp",
})
# A call refused with one of these never reached the code this module tests.
REFUSED_AT_THE_DOOR = (
    "pending_signed_registry_admission", "core_readmission", "invalid_arguments",
    "validation error", "unknown tool",
)


def named_providers(value, key=""):
    """Every provider name anywhere in a saved plan."""

    if isinstance(value, dict):
        for name, item in value.items():
            yield from named_providers(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from named_providers(item, key)
    elif isinstance(value, str) and key in {"provider", "provider_id", "provider_slug"}:
        yield value


class NoHaMcpCallTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)

    async def asyncSetUp(self):
        preserve_create_application_state(self)  # each test is one start
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(BULK_EXECUTOR.start)
        self.settings = dataclasses.replace(
            beta.beta_settings(str(Path(directory.name) / "audit.jsonl")),
            rate_limit_per_minute=6000, rate_limit_burst=1000,
            upstream_dashboard_mcp_url=HA_MCP_URL,
        )
        self.fence = Fence()
        self.replies: dict[str, dict] = {}
        self.plans: dict[str, list[dict]] = {}
        self.calling = ""
        self.request_id = 0
        self.now = None

    def keep_stored_plan(self, version, operation, state, *, later=timedelta()):
        """Start on one store that an older version wrote, at its own time."""

        record = stored.RECORDS[version][operation]
        shutil.copytree(
            stored.FIXTURES / version / operation / state / "plans",
            self.settings.governance_path,
        )
        begun, started = time.monotonic(), datetime.fromisoformat(record["clock"])
        self.now = lambda: started + later + timedelta(
            seconds=time.monotonic() - begun)
        return record

    async def serve(self, body):
        """One real start; ``body(client)`` runs while the listener is open."""

        gateways, build = [], application.create_application

        def create(settings):
            gateways.append(build(settings, core_snapshot_source=SyntheticCoreSource()))
            return gateways[-1]

        class Server:
            def __init__(self, serve):
                self.serve, self.should_exit = serve, False
                self.install_signal_handlers = lambda: None

        async def mcp_serve():
            gateway = gateways[-1]
            async with gateway.app.router.lifespan_context(gateway.app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=gateway),
                    base_url="http://127.0.0.1:8100",
                ) as client:
                    self.client = client
                    await body(client)

        async def approval_serve():
            await asyncio.Event().wait()

        listeners = []

        def approval_server(_config):
            async def serve():
                while not server.should_exit:
                    await asyncio.sleep(0.01)
            server = Server(serve)
            listeners.append(server)
            return server

        save = ChangePlanRepository.save

        def record_plan(repository, plan):
            self.plans.setdefault(self.calling, []).append(plan.to_dict())
            return save(repository, plan)

        # The registered server caches a session manager that can run once.
        get_registered_server()._session_manager = None
        with (
            self.fence.closed(),
            every_core_profile_admitted(),
            patch.object(ChangePlanRepository, "save", record_plan),
            patch.object(
                governance_runtime, "ChangeGovernanceService",
                functools.partial(
                    governance_runtime.ChangeGovernanceService, now=self.now)),
            patch.object(application, "create_application", create),
            patch.object(application, "create_approval_application",
                         return_value=object()),
            patch.object(application.uvicorn, "Config", lambda app, **_kwargs: app),
            patch.object(application.uvicorn, "Server", approval_server),
            patch.object(application, "create_mcp_listener",
                         side_effect=lambda _app, **_kwargs: Server(mcp_serve)),
            patch.object(HomeAssistantRestClient, "request", rest_reply),
            patch.object(HomeAssistantWebSocketClient, "command", websocket_reply),
            patch.object(HomeAssistantWebSocketClient, "command_batch",
                         websocket_batch),
            patch.object(SupervisorSelfAddonIdentityResolver, "resolve",
                         AsyncMock(return_value=SELF)),
            patch.object(SupervisorRestTransport, "precheck", lambda *_: None),
            patch.object(SupervisorRestTransport, "__call__",
                         lambda _transport, request: SUPERVISOR(request)),
        ):
            await asyncio.wait_for(application._serve(self.settings), timeout=110)

    async def call(self, name, arguments):
        self.request_id += 1
        self.calling = name
        response = await self.client.post(
            f"/{beta.SECRET}/mcp",
            json={
                "jsonrpc": "2.0", "id": self.request_id, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers=MCP_HEADERS,
        )
        self.assertEqual(200, response.status_code, response.text)
        line = next(
            row for row in response.text.replace("\r", "").splitlines()
            if row.startswith("data: ")
        )
        self.replies[name] = json.loads(line.removeprefix("data: "))
        return self.replies[name]

    def text(self, name):
        return self.replies[name]["result"]["content"][0]["text"]

    def error_code(self, name):
        """The closed code a tool ended with, or "" when it succeeded."""

        try:
            reply = json.loads(self.replies[name]["result"]["content"][0]["text"])
        except json.JSONDecodeError:
            return ""  # a tool whose success is plain text
        return str(reply.get("error_code") or "") if isinstance(reply, dict) else ""

    async def test_start_health_and_every_tool_never_try_ha_mcp(self):
        self.assertEqual(HA_MCP_HOST, urlsplit(HA_MCP_URL).hostname)
        registered = set(registered_tools(get_registered_server()))
        self.assertEqual(registered, set(ARGUMENTS))
        # A save that ha-mcp sent, whose outcome the older version never read.
        record = self.keep_stored_plan(
            "beta19", "dashboard_save", "sent", later=timedelta(hours=25))
        of_the_stored_plan = {
            "apply_change_plan": {
                "plan_id": record["plan_id"],
                "expected_plan_hash": record["plan_hash"]},
            "get_change_plan": {"plan_id": record["plan_id"]},
            "get_execution_task": {"task_id": record["task_id"]},
            "inspect_governance_record": {
                "record_kind": "change_plan", "record_id": record["plan_id"]},
        }

        async def body(client):
            await asyncio.sleep(0.05)  # the background start-up tasks run
            for path in ("/health", "/ready"):
                await client.get(path)
            for name in sorted(ARGUMENTS):
                before = len(self.fence.attempts)
                await self.call(
                    name, of_the_stored_plan.get(name, ARGUMENTS[name]))
                with self.subTest(tool=name):
                    self.assertEqual([], self.fence.attempts[before:])
                    text = json.dumps(self.replies[name]).lower()
                    for refusal in REFUSED_AT_THE_DOOR:
                        self.assertNotIn(refusal, text)
                    # Nor did it end in a fault this module's fakes caused.
                    self.assertNotIn("internal_server_error", self.error_code(name))
            for name, reason in RETIRED_NAMES.items():
                result = (await self.call(name, {}))["result"]
                with self.subTest(retired=name):
                    self.assertIs(True, result["isError"])
                    details = json.loads(result["content"][0]["text"])["details"]
                    self.assertEqual(reason, details["reason"])
                    self.assertIs(False, details["provider_dispatch_occurred"])
                    self.assertEqual(0, details["home_assistant_request_count"])

        await self.serve(body)
        # The stored save reached its end, and the tools met it there.
        self.assertIn(
            '"manual_review_required"', self.text("get_execution_task"))
        self.assertIn(record["plan_hash"], self.text("get_change_plan"))
        self.assertEqual(
            "duplicate_apply_attempt", self.error_code("apply_change_plan"))
        # No new plan can name ha-mcp: every plan tool saved a real plan here.
        plan_tools = {name for name in registered if name.startswith("create_")}
        self.assertEqual(17, len(plan_tools))
        for name in sorted(plan_tools):
            with self.subTest(plan_tool=name):
                self.assertTrue(self.plans.get(name), self.replies[name])
                for plan in self.plans[name]:
                    self.assertEqual(
                        set(), HA_MCP_PROVIDERS & set(named_providers(plan)))
        self.assertEqual([], self.fence.attempts)

    async def stored_plan(self, version, operation, state, later, code, end):
        """One start on one stored plan, and every tool that can move it."""

        record = self.keep_stored_plan(version, operation, state, later=later)

        async def body(client):
            for path in ("/health", "/ready"):
                await client.get(path)
            if end:
                for _ in range(100):  # the start-up recovery runs beside us
                    await self.call(
                        "get_execution_task", {"task_id": record["task_id"]})
                    if f'"{end}"' in self.text("get_execution_task"):
                        break
                    await asyncio.sleep(0.02)
                self.assertIn(f'"{end}"', self.text("get_execution_task"))
                await self.call(
                    "cancel_execution_task", {"task_id": record["task_id"]})
            named = {"plan_id": record["plan_id"],
                     "expected_plan_hash": record["plan_hash"]}
            for name in ("approve_change_plan", "apply_change_plan",
                         "rollback_change"):
                await self.call(name, named)
                self.assertTrue(self.error_code(name), self.text(name))
            self.assertEqual(code, self.error_code("apply_change_plan"))
            for name in ("get_change_plan", "list_change_plans",
                         "list_execution_tasks", "get_server_health"):
                await self.call(name, {"plan_id": record["plan_id"]}
                                if name == "get_change_plan" else {})
                self.assertEqual("", self.error_code(name), self.text(name))

        await self.serve(body)
        self.assertEqual([], self.fence.attempts)

    async def test_the_fence_sees_each_way_out(self):
        """The control: a call to ha-mcp, had one been tried, is counted."""

        with self.fence.closed():
            with contextlib.suppress(HaMcpCall):
                async with streamablehttp_client(HA_MCP_URL):
                    self.fail("a transport was opened")
            with self.assertRaises(HaMcpCall):
                ClientSession(None, None)
            async with httpx.AsyncClient() as client:
                with self.assertRaises(httpx.ConnectError):
                    await client.get(HA_MCP_URL)
        self.assertEqual(
            ["StreamableHTTPTransport", "ClientSession", "lookup"],
            self.fence.attempts)

    async def test_the_runtime_values_serve_native_restarts_only(self):
        """The four ha-mcp values are gone from the runtime block of a plan.

        Both native restarts compare that block, and must still pass. A restart
        of the ha-mcp add-on planned through ha-mcp by an older version must not:
        nothing can show any more that ha-mcp came back as it was.
        """

        async def body(_client):
            await asyncio.sleep(0.05)  # the background start-up tasks run
            service = GOVERNANCE.require()
            snapshot = service.lifecycle_gateway.runtime_snapshot
            runtime = snapshot()
            for key in ("upstream_version", "upstream_protocol",
                        "upstream_catalog_fingerprint", "upstream_admission_status"):
                self.assertIsNone(runtime[key], key)
            self.assertEqual(0, runtime["delegated_tool_count"])
            self.assertEqual(0, runtime["fallback_count"])
            self.assertTrue(_engineering_runtime_ready(runtime, snapshot()))

            def passes(plan):
                fresh = {**deepcopy(plan.operational.baseline), "runtime": snapshot()}
                return service._lifecycle_preflight_matches(
                    plan, plan.operational.provider_capability_evidence, fresh)

            for name, arguments in (
                ("create_home_assistant_restart_plan", None),
                ("create_addon_restart_plan", {"addon_slug": SELF.slug}),
            ):
                await self.call(name, arguments or ARGUMENTS[name])
                self.assertTrue(self.plans.get(name), self.replies[name])
                plan = service.repository.get(self.plans[name][-1]["plan_id"])
                with self.subTest(tool=name):
                    self.assertTrue(passes(plan))

            # The same plan as an older version stored it for the ha-mcp add-on.
            admitted = {
                "server_version": "9.2.0", "protocol_version": "2025-03-26",
                "catalog_fingerprint": "f" * 64,
            }
            baseline = plan.operational.baseline
            baseline["target_class"] = "upstream_ha_mcp_addon"
            self.assertTrue(passes(plan))  # only the four values can tell
            baseline["runtime"] = {
                **runtime, "upstream_version": admitted["server_version"],
                "upstream_protocol": admitted["protocol_version"],
                "upstream_catalog_fingerprint": admitted["catalog_fingerprint"],
                "upstream_admission_status": "admitted_exact",
            }
            self.assertFalse(passes(plan))

        await self.serve(body)
        self.assertEqual([], self.fence.attempts)

    async def health_says_retired(self, address):
        self.settings = dataclasses.replace(
            self.settings, upstream_dashboard_mcp_url=address)

        async def body(_client):
            await asyncio.sleep(0.05)  # the background start-up tasks run
            for name, arguments in (
                ("get_server_health", {"check_ha": True}),
                ("get_server_health", {"check_ha": False}),
                ("server_info", {}),
            ):
                await self.call(name, arguments)
                text = self.replies[name]["result"]["content"][0]["text"]
                data = json.loads(text).get("data")
                self.assertIsNotNone(data, text)
                blocks = {"upstream_read_gateway", "delegated_tools"}
                if name == "get_server_health":
                    blocks.add("upstream_dashboard")
                    self.assertEqual("retired", data["provider_routing"][
                        "standard_ha_mcp_delegation"])
                    self.assertEqual(0, data["dynamic_upstream_tool_count"])
                for block in sorted(blocks):
                    with self.subTest(tool=name, arguments=arguments, block=block):
                        self.assertEqual({"status": "retired"}, data[block])
            # HAMCP-893's read of one section goes the same way, without ha-mcp.
            await self.call(
                "get_server_health", {"detail": "operational_administration"})
            text = self.replies["get_server_health"]["result"]["content"][0]["text"]
            data = json.loads(text)["data"]
            self.assertEqual("operational_administration", data["section"])
            self.assertIs(True, data["available"], text)
            self.assertEqual(
                {"status": "retired"},
                data["governance"]["operational_administration"][
                    "lifecycle_provider"], text)

        await self.serve(body)
        self.assertEqual([], self.fence.attempts)

    async def test_health_says_retired_with_an_address(self):
        await self.health_says_retired(HA_MCP_URL)

    async def test_health_says_retired_without_an_address(self):
        await self.health_says_retired("")


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both, so this module's
    # synthetic values do not reach another module in the same test process.
    from ha_mcp_engineering import secret_paths, secret_set

    secret_paths.reset()
    secret_set.reset()


STORED_CASES = {
    # Still approved, and inside its approval: refused by name.
    "approved": (timedelta(), "operational_provider_unavailable", ""),
    # Stopped before its send: ended as not sent.
    "unsent": (timedelta(seconds=1900), "duplicate_apply_attempt",
               "failed_pre_dispatch"),
    # Sent, outcome unknown, past its evidence deadline: for a person.
    "sent": (timedelta(hours=25), "duplicate_apply_attempt",
             "manual_review_required"),
}


def _start_on(version, operation, state):
    async def test(self):
        await self.stored_plan(version, operation, state, *STORED_CASES[state])

    return test


# One test for each stored plan: a gateway can be started once in a test.
for _case in itertools.product(stored.SOURCES, stored.OPERATIONS, STORED_CASES):
    setattr(NoHaMcpCallTests, "test_a_start_never_tries_ha_mcp_for_" + "_".join(_case),
            _start_on(*_case))
del _case


if __name__ == "__main__":
    unittest.main()
