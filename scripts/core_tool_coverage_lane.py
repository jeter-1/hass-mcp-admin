"""HAMCP-697: registered Engineering tools against the disposable Core.

Prep B call rule: a hit counts only when the lane invokes the registered
FastMCP tool, never a service method, a profile name or a raw Core command.
``call_tool`` mirrors the authenticated gateway's Core lease handling
(``routing.py``): an unmapped route is refused, a mapped route acquires its
exact requirements (and target) before the tool runs, the lease is consumed
on the first Core dispatch and revalidated on each later one, and it is
closed with the request. A Core-independent tool runs with no lease, as in
production.

D1 (writes): the five operational and dashboard write plans, each planned,
approved through the tool, decided by the external-approval stand-in, applied
through the tool and read back from Core. ``run_writes`` only plans and
approves the Home Assistant restart. ``run_restart_apply`` applies one
(HAMCP-732); the harness runs it once, after every other phase, because it
takes the disposable Core away.

D1 (reads): the reads B12 retires, run as tools (``run_reads``):
render_template plain, with B10's arguments (variables, strict, timeout,
report_errors) and as a condition test; list_services; get_entity with a
list; get_script_config on a lane-owned script. The condition test is the
admission proof for ``core.template_condition``: the lane records the
capability's disposition and reason from the runtime's health and either the
tool's result or the gateway mirror's refusal, and the two must agree.

Synthetic fixtures only: the backup password is a random in-memory value, the
dashboard is a lane-owned ``hamcp-697-contract`` dashboard that is deleted
afterwards, and the lane backup is deleted after its read-back.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import dataclasses
import json
from pathlib import Path
import re
import secrets
import tempfile
import time
from typing import Any
from unittest.mock import patch

LANE_CALLER = "real-ha-tool-coverage"
APPROVER = "home_assistant_admin_ingress:disposable-tool-coverage-reviewer"
DASHBOARD_URL_PATH = "hamcp-697-contract"
DASHBOARD_TITLE_BEFORE = "HAMCP-697 lane view"
DASHBOARD_TITLE_AFTER = "HAMCP-697 lane view applied"
BACKUP_NAME = "hamcp697-lane-backup"
SCRIPT_KEY = "hamcp697_lane_script"
SCRIPT_BODY = {
    "alias": "HAMCP-697 lane script",
    "mode": "single",
    "sequence": [{"delay": {"seconds": 0}}],
}
MISSING_ENTITY = "sensor.hamcp697_lane_missing"
CONDITION_CAPABILITY = "core.template_condition"
LANE_CONDITION = {"condition": "template", "value_template": "{{ lane_flag }}"}
ENTRY_ID = re.compile(r"[A-Za-z0-9]{20,40}")
TERMINAL_TASK_STATES = frozenset({
    "succeeded_verified", "failed_pre_dispatch", "failed_post_dispatch",
    "manual_review_required", "cancelled_pre_dispatch",
})
# Backup and restart verify over minutes (HAMCP-644 receipt); reload in seconds.
# A restart also waits for Core to boot and for the recovery gate's backoff and
# confirmations before anything may be read (HAMCP-732).
APPLY_DEADLINE_SECONDS = {"backup": 600, "restart": 600, "default": 90}


class ToolCallRefused(AssertionError):
    """The lane's gateway mirror refused a call before the tool ran."""

    def __init__(self, tool_name: str, reason: str):
        super().__init__(f"{tool_name}: {reason}")
        self.tool_name = tool_name
        self.reason = reason


class LaneCheckFailed(AssertionError):
    """A lane check failed; ``label`` is lane-authored, ``detail`` its facts."""

    def __init__(self, message: str, label: str = "", detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.label = label or message
        self.detail = dict(detail or {})


def _check(condition: bool, label: str, **detail: Any) -> None:
    if not condition:
        raise LaneCheckFailed(
            label + (" " + json.dumps(detail, sort_keys=True, default=str) if detail else ""),
            label, detail,
        )


# The harness's failure summary drops exception text, so the lane prints its
# own failure line. Only identifier-shaped strings and ISO 8601 timestamps
# (lifecycle times, a child's evidence_deadline) survive: no Core message,
# template text or secret reaches the log.
IDENTIFIER = re.compile(r"[a-z0-9_.:/-]{1,80}")
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
DETAIL_DEPTH = 4
DETAIL_ITEMS = 20


def _safe_detail(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if IDENTIFIER.fullmatch(value) or TIMESTAMP.fullmatch(value):
            return value
        return "<text>"
    if depth >= DETAIL_DEPTH:
        return "<nested>"
    if isinstance(value, dict):
        return {(str(key) if IDENTIFIER.fullmatch(str(key)) else "<key>"):
                _safe_detail(item, depth + 1)
                for key, item in list(value.items())[:DETAIL_ITEMS]}
    if isinstance(value, (list, tuple)):
        return [_safe_detail(item, depth + 1) for item in list(value)[:DETAIL_ITEMS]]
    return "<" + type(value).__name__ + ">"


def failure_line(exc: AssertionError) -> str:
    if isinstance(exc, ToolCallRefused):
        failure = {"check": "tool_call_refused", "detail": _safe_detail(
            {"tool": exc.tool_name, "reason": exc.reason})}
    elif isinstance(exc, LaneCheckFailed):
        failure = {"check": _safe_detail(exc.label), "detail": _safe_detail(exc.detail)}
    else:
        failure = {"check": "unclassified", "detail": {"type": type(exc).__name__}}
    return "Core tool coverage failure: " + json.dumps(failure, sort_keys=True)


def _registered(name: str):
    from ha_mcp_engineering.tools import get_registered_server, registered_tools

    tool = registered_tools(get_registered_server()).get(name)
    if tool is None:
        raise ToolCallRefused(name, "not_registered")
    return tool


async def call_tool(
    core_runtime: Any,
    name: str,
    arguments: dict[str, Any],
    *,
    caller: str = LANE_CALLER,
) -> dict[str, Any]:
    """Run one registered tool under the gateway's Core lease rules."""

    from ha_mcp_engineering.ha_core_readmission.routes import (
        CORE_ROUTE_UNMAPPED,
        StaticToolTargetRefused,
        static_tool_core_route,
        static_tool_target,
    )
    from ha_mcp_engineering.request_context import begin_request, end_request

    route = static_tool_core_route(name, arguments)
    if route.classification == CORE_ROUTE_UNMAPPED:
        raise ToolCallRefused(name, "core_route_unmapped")
    tool = _registered(name)
    requirements = tuple(route.requirements)
    authority = None
    if requirements:
        try:
            target = static_tool_target(name, arguments)
        except StaticToolTargetRefused as refusal:
            raise ToolCallRefused(name, "invalid_target:" + refusal.reason_code) from None
        authority = (
            core_runtime.acquire(requirements)
            if target is None
            else core_runtime.acquire(requirements, target=target)
        )
        if authority is None:
            raise ToolCallRefused(name, "core_capability_unavailable")
    commits = None

    def authorize_core_dispatch() -> bool:
        nonlocal commits
        if commits is not None:
            return core_runtime.revalidate(authority, commits)
        commits = core_runtime.consume(authority)
        return commits is not None

    telemetry, context = begin_request()
    telemetry.caller_id = caller
    if authority is not None:
        telemetry.core_dispatch_authorizer = authorize_core_dispatch
    try:
        rendered = await tool.run(arguments)
    finally:
        if authority is not None:
            telemetry.core_dispatch_authorizer = lambda: False
            if commits is not None:
                core_runtime.finish(commits)
            else:
                core_runtime.release(authority)
        end_request(context)
    return json.loads(rendered)


def _data(name: str, reply: dict[str, Any]) -> dict[str, Any]:
    _check(reply.get("success") is True, f"{name}_succeeded",
           error=reply.get("error"), error_code=reply.get("error_code"),
           details=reply.get("details"))
    return reply["data"]


@contextmanager
def governance_runtime(configured: Any, core_runtime: Any, directory: Path):
    """Compose governance as ``application.py`` does, in a lane-owned store.

    The registered governance tools read the module-level ``GOVERNANCE``;
    the lane patches it with this runtime for the duration of the block, and
    the dependency index with one of its own, so a restart plan and its proof
    see the product's own runtime values and a real index (HAMCP-961).
    """

    from ha_mcp_engineering import dependency as dependency_package
    from ha_mcp_engineering.application import operational_runtime_snapshot
    from ha_mcp_engineering.audit import AuditLogger
    from ha_mcp_engineering.clients import HomeAssistantRestClient
    from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
    from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime
    from ha_mcp_engineering.governance.runtime import GovernanceRuntime
    from ha_mcp_engineering.providers.core_dashboard import (
        CoreDashboardProvider,
        CoreDashboardSaver,
        GovernedDashboardProvider,
    )
    from ha_mcp_engineering.search.core_reads import CoreReadSession
    from ha_mcp_engineering.tools import governance as governance_tools

    settings = dataclasses.replace(
        configured,
        governance_path=str(directory / "governance"),
        audit_path=str(directory / "audit.jsonl"),
    )
    dashboards = CoreDashboardProvider()
    dashboards.configure(
        settings,
        lambda reads: CoreReadSession(
            HomeAssistantRestClient(settings),
            HomeAssistantWebSocketClient(settings),
            core_runtime,
            reads,
        ),
    )
    dependency = DependencyAnalysisRuntime()
    dependency.configure(
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        secret=settings.access_secret,
        timeout=settings.ha_timeout_seconds,
        core_runtime=core_runtime,
    )
    audit = AuditLogger(settings.audit_path, settings.access_secret)
    runtime = GovernanceRuntime()
    runtime.configure(
        settings,
        audit,
        HomeAssistantRestClient(settings),
        HomeAssistantWebSocketClient(settings),
        runtime_snapshot=lambda: operational_runtime_snapshot(
            audit, core_runtime, runtime, dependency
        ),
        dashboard_provider=GovernedDashboardProvider(
            dashboards,
            CoreDashboardSaver(
                command=HomeAssistantWebSocketClient(settings).command
            ),
            core_runtime,
        ),
        core_runtime=core_runtime,
    )
    service = runtime.require()
    # HAMCP-388: the server checks its stored records in the background after
    # it starts. The lane has no server, so it runs the same check here.
    service.health_summary()
    with patch.object(governance_tools, "GOVERNANCE", runtime), \
            patch.object(dependency_package, "DEPENDENCY_ANALYSIS", dependency):
        yield service


async def built_index_state() -> str:
    """Build the lane's dependency index as a reader does; its state after."""

    from ha_mcp_engineering import dependency as dependency_package

    await dependency_package.DEPENDENCY_ANALYSIS.require().index.get()
    return index_state()


def index_state() -> str:
    from ha_mcp_engineering import dependency as dependency_package

    return dependency_package.DEPENDENCY_ANALYSIS.health()["build_state"]


async def recovery_pass(service: Any, trigger: str) -> None:
    """F3 recovery and both older reconcilers, as one production sweep runs them.

    ``application._run_f3_recovery_pass`` runs these three in this order; its
    typed-control sweeps have no operation in this lane. Not a tool.

    Production runs it at startup (strict) and every 30 seconds; the lane
    runs it once at composition and on each poll while a task verifies.
    """

    await service.f3_runtime.recover_once(trigger)
    await service.reconcile_execution_tasks(trigger=trigger)
    await service.reconcile_operational_plans(trigger=trigger)


async def _approve(core_runtime: Any, service: Any, plan: dict[str, Any]) -> None:
    pending = _data("approve_change_plan", await call_tool(
        core_runtime, "approve_change_plan",
        {"plan_id": plan["plan_id"], "expected_plan_hash": plan["plan_hash"]},
    ))
    _check(pending.get("external_approval_required") is True,
           "approval_is_external", status=pending.get("status"))
    # Stand-in for the administrator's Ingress decision (not an MCP tool).
    for _ in range(2):
        _review, csrf = await service.issue_external_csrf(
            plan["plan_id"], pending["challenge_id"]
        )
        decided = await service.decide_external_approval(
            plan_id=plan["plan_id"],
            challenge_id=pending["challenge_id"],
            expected_plan_hash=plan["plan_hash"],
            approval_kind="apply",
            approval_action=pending["approval_action"],
            csrf_nonce=csrf,
            decision="approve",
            approver_principal=APPROVER,
        )
        if decided.get("status") != "approval_pending":
            break
        pending = {**pending, **decided}
    _check(decided.get("status") == "approved", "plan_approved",
           status=decided.get("status"))


# Task-record fields reported when an apply does not verify (not the approval).
APPLY_FAILURE_FIELDS = (
    "state", "terminal_outcome", "manual_review_reason", "f3_children",
    "verification_summary",
)
# The last lifecycle events of a task that missed its deadline, by field.
LIFECYCLE_EVENT_FIELDS = ("sequence", "event_type", "occurred_at", "state_before", "state_after")
LIFECYCLE_EVENT_COUNT = 8


async def _task_record(core_runtime: Any, task_id: Any) -> dict[str, Any]:
    """The task record's outcome fields and last lifecycle events, through the tool."""

    try:
        task = _data("get_execution_task", await call_tool(
            core_runtime, "get_execution_task", {"task_id": task_id},
        ))
    except AssertionError as exc:
        return {"record_unavailable": type(exc).__name__}
    record = task.get("execution_task") or task
    events = record.get("lifecycle_events") or []
    return {
        **{key: record.get(key) for key in APPLY_FAILURE_FIELDS},
        "event_count": record.get("event_count"),
        "lifecycle_events": [
            {key: event.get(key) for key in LIFECYCLE_EVENT_FIELDS}
            for event in events[-LIFECYCLE_EVENT_COUNT:] if isinstance(event, dict)
        ],
    }


async def _apply_until_terminal(
    core_runtime: Any, service: Any, plan: dict[str, Any], deadline_seconds: float
) -> dict[str, Any]:
    arguments = {"plan_id": plan["plan_id"], "expected_plan_hash": plan["plan_hash"]}
    applied = _data("apply_change_plan", await call_tool(
        core_runtime, "apply_change_plan", arguments,
    ))
    stop = time.monotonic() + deadline_seconds
    while applied.get("task_state") not in TERMINAL_TASK_STATES:
        if time.monotonic() >= stop:
            _check(False, "apply_reached_terminal_state",
                   task_state=applied.get("task_state"),
                   deadline_seconds=deadline_seconds,
                   execution_task=await _task_record(core_runtime, applied.get("task_id")))
        await asyncio.sleep(3)
        await recovery_pass(service, "periodic")
        task = _data("get_execution_task", await call_tool(
            core_runtime, "get_execution_task", {"task_id": applied["task_id"]},
        ))
        state = (task.get("execution_task") or task).get("state")
        if state in TERMINAL_TASK_STATES:
            # A re-apply of a terminal task returns its recorded result and
            # never dispatches again (HAMCP-184).
            applied = _data("apply_change_plan", await call_tool(
                core_runtime, "apply_change_plan", arguments,
            ))
            break
    if applied.get("task_state") != "succeeded_verified":
        # The task record says why; only the fields that explain the outcome.
        task = _data("get_execution_task", await call_tool(
            core_runtime, "get_execution_task", {"task_id": applied.get("task_id")},
        ))
        record = task.get("execution_task") or task
        _check(False, "apply_verified", task_state=applied.get("task_state"),
               status=applied.get("status"),
               pre_dispatch_refusal=applied.get("pre_dispatch_refusal"),
               execution_task={key: record.get(key) for key in APPLY_FAILURE_FIELDS})
    _check(applied.get("redispatch_performed") is False, "no_redispatch")
    return applied


async def _governed(
    core_runtime: Any,
    service: Any,
    plan_tool: str,
    arguments: dict[str, Any],
    *,
    apply: bool = True,
    deadline: str = "default",
) -> dict[str, Any]:
    proposed = _data(plan_tool, await call_tool(core_runtime, plan_tool, arguments))
    # Operational plans wrap the plan; the dashboard plan is the public plan
    # itself and states its no-dispatch fact in its dry-run results.
    plan = proposed.get("plan") if "plan" in proposed else proposed
    plan = plan if isinstance(plan, dict) else {}
    dispatched = (
        proposed["provider_dispatch_occurred"]
        if "provider_dispatch_occurred" in proposed
        else (plan.get("dry_run_results") or {}).get("provider_dispatch_occurred")
    )
    _check(proposed.get("status") == "awaiting_approval" and dispatched is False,
           f"{plan_tool}_proposal_only", status=proposed.get("status"),
           provider_dispatch_occurred=dispatched)
    _check(bool(plan.get("plan_id")) and bool(plan.get("plan_hash")),
           f"{plan_tool}_planned", keys=sorted(plan))
    await _approve(core_runtime, service, plan)
    result = {"tool": plan_tool, "planned": True, "approved": True,
              "applied": False}
    if apply:
        applied = await _apply_until_terminal(
            core_runtime, service, plan, APPLY_DEADLINE_SECONDS[deadline]
        )
        result.update(applied=True, task_state=applied["task_state"])
    return result


async def _loaded_reloadable_entry(websocket: Any) -> dict[str, Any]:
    async def probe():
        entries = await websocket.command({"type": "config_entries/get"})
        found = sorted(
            (item for item in entries
             if item.get("state") == "loaded" and not item.get("disabled_by")
             and item.get("source") != "ignore"
             and item.get("supports_unload") is True
             and ENTRY_ID.fullmatch(str(item.get("entry_id", "")))),
            # Prefer an entry other than the lane's own backup integration.
            key=lambda item: (item["domain"] == "backup", item["domain"]),
        )
        return found[0] if found else None

    stop = time.monotonic() + 90
    while time.monotonic() < stop:
        entry = await probe()
        if entry is not None:
            return entry
        await asyncio.sleep(3)
    raise LaneCheckFailed("no_loaded_reloadable_config_entry")


async def _create_lane_dashboard(websocket: Any) -> str:
    created = await websocket.command({
        "type": "lovelace/dashboards/create",
        "url_path": DASHBOARD_URL_PATH,
        "title": "HAMCP-697 lane",
        "mode": "storage",
        "require_admin": True,
        "show_in_sidebar": False,
    })
    await websocket.command({
        "type": "lovelace/config/save",
        "url_path": DASHBOARD_URL_PATH,
        "config": {"views": [{"title": DASHBOARD_TITLE_BEFORE, "cards": []}]},
    })
    return created["id"]


async def _backup_ids(websocket: Any) -> dict[str, str]:
    info = await websocket.command({"type": "backup/info"})
    return {
        str(item.get("backup_id")): str(item.get("name"))
        for item in (info or {}).get("backups") or []
    }


async def run_writes(configured: Any, core_runtime: Any) -> dict[str, Any]:
    """D1 on every tier: four applied write plans and a planned restart."""

    from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient

    websocket = HomeAssistantWebSocketClient(configured)
    results: list[dict[str, Any]] = []
    dashboard_id = None
    backups_before: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="hamcp697-tool-writes-") as directory:
        try:
            with governance_runtime(configured, core_runtime, Path(directory)) as service:
                await recovery_pass(service, "startup")
                # Reload: a reviewed domain, read back by the task verifier.
                results.append(await _governed(
                    core_runtime, service, "create_reload_plan",
                    {"reload_target": "automation"},
                ))

                entry = await _loaded_reloadable_entry(websocket)
                outcome = await _governed(
                    core_runtime, service, "create_config_entry_reload_plan",
                    {"entry_id": entry["entry_id"]},
                )
                entries = await websocket.command({"type": "config_entries/get"})
                after = next(item for item in entries
                             if item.get("entry_id") == entry["entry_id"])
                _check(after.get("state") == "loaded", "config_entry_loaded_after_reload",
                       state=after.get("state"))
                results.append({**outcome, "integration_domain": entry["domain"]})

                dashboard_id = await _create_lane_dashboard(websocket)
                results.append(await _governed(
                    core_runtime, service, "create_dashboard_update_plan",
                    {
                        "title": "HAMCP-697 lane dashboard update",
                        "description": "Rename the lane view through the registered tool.",
                        "url_path": DASHBOARD_URL_PATH,
                        "patch_operations": [{
                            "operation_id": "rename-view",
                            "operation": "replace",
                            "path": "/views/0/title",
                            "value": DASHBOARD_TITLE_AFTER,
                        }],
                    },
                ))
                saved = await websocket.command(
                    {"type": "lovelace/config", "url_path": DASHBOARD_URL_PATH}
                )
                _check(saved["views"][0]["title"] == DASHBOARD_TITLE_AFTER,
                       "dashboard_read_back")

                # A fresh Core has no backup password; a household's onboarding
                # sets one. The lane stands in with a random in-memory value.
                await websocket.command({
                    "type": "backup/config/update",
                    "create_backup": {"password": secrets.token_urlsafe(24)},
                })
                backups_before = await _backup_ids(websocket)
                results.append(await _governed(
                    core_runtime, service, "create_backup_plan",
                    {"backup_name": BACKUP_NAME, "expiration_minutes": 30},
                    deadline="backup",
                ))
                created = {
                    backup_id: name
                    for backup_id, name in (await _backup_ids(websocket)).items()
                    if backup_id not in backups_before
                }
                _check(list(created.values()) == [BACKUP_NAME], "backup_read_back",
                       created_count=len(created))

                # Restart: plan and approve only on this tier (ruling Q8).
                results.append(await _governed(
                    core_runtime, service, "create_home_assistant_restart_plan",
                    {"expiration_minutes": 30}, apply=False,
                ))
        finally:
            await _cleanup(websocket, dashboard_id, backups_before)
    return {"registered_tool_writes": "PASS", "results": results}


async def _cleanup(websocket: Any, dashboard_id: str | None,
                   backups_before: dict[str, str]) -> None:
    if dashboard_id is not None:
        await websocket.command(
            {"type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id}
        )
    for backup_id, name in (await _backup_ids(websocket)).items():
        if backup_id not in backups_before and name == BACKUP_NAME:
            await websocket.command({"type": "backup/delete", "backup_id": backup_id})
    remaining = await _backup_ids(websocket)
    _check(BACKUP_NAME not in remaining.values() or any(
        name == BACKUP_NAME for name in backups_before.values()
    ), "lane_backup_removed")


@contextmanager
def read_clients(configured: Any, core_runtime: Any):
    """The read tools' module clients and Core runtime, as ``application.py`` sets them."""

    from ha_mcp_engineering.clients import HomeAssistantRestClient
    from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
    from ha_mcp_engineering.tools import compatibility

    with patch.object(compatibility, "CORE_READMISSION", core_runtime), \
            patch.object(compatibility, "REST_CLIENT", HomeAssistantRestClient(configured)), \
            patch.object(compatibility, "WEBSOCKET_CLIENT", HomeAssistantWebSocketClient(configured)):
        yield


def capability_decision(core_runtime: Any, capability_id: str) -> dict[str, Any]:
    for decision in core_runtime.health_snapshot()["authority_profiles"]:
        if decision["capability_id"] == capability_id:
            return {key: decision.get(key) for key in
                    ("capability_id", "disposition", "reason_code", "authority_source")}
    return {"capability_id": capability_id, "disposition": "absent",
            "reason_code": None, "authority_source": None}


async def _render_reads(core_runtime: Any) -> dict[str, Any]:
    plain = _data("render_template", await call_tool(
        core_runtime, "render_template", {"template": "{{ 6 * 7 }}"}))
    _check(plain.get("result") == "42", "render_template_plain", result=plain.get("result"))
    _check(isinstance(plain.get("listeners"), dict) or "listeners_unavailable" in plain,
           "render_template_listeners")
    # B10's arguments: one websocket render with the caller's variables.
    argued = _data("render_template", await call_tool(core_runtime, "render_template", {
        "template": "{{ lane_value * 2 }}", "variables": {"lane_value": 21},
        "strict": True, "report_errors": True, "timeout": 5,
    }))
    # The websocket render returns Core's parsed value, not the REST text.
    _check(argued.get("result") == 42 and argued.get("warnings") == [],
           "render_template_arguments", result=argued.get("result"),
           warnings=argued.get("warnings"))
    # strict: an undefined variable is Core's template error, classified.
    failed = await call_tool(core_runtime, "render_template", {
        "template": "{{ lane_undefined }}", "strict": True, "report_errors": True,
    })
    _check(failed.get("success") is False
           and (failed.get("details") or {}).get("reason") == "template_error",
           "render_template_strict_refusal", error_code=failed.get("error_code"),
           reason=(failed.get("details") or {}).get("reason"))
    return {"plain": "PASS", "arguments": "PASS", "strict_refusal": "PASS"}


async def _condition_read(core_runtime: Any) -> dict[str, Any]:
    """The condition test through the real admission path, admitted or not."""

    decision = capability_decision(core_runtime, CONDITION_CAPABILITY)
    admitted = str(decision["disposition"]).startswith("admitted_")
    outcome: dict[str, Any] = {"admission": decision}
    results = []
    try:
        for flag in (True, False):
            tested = _data("render_template", await call_tool(
                core_runtime, "render_template",
                {"condition": LANE_CONDITION, "variables": {"lane_flag": flag}},
            ))
            _check(tested.get("condition_result") is flag and tested.get("warnings") == [],
                   "condition_result", expected=flag,
                   condition_result=tested.get("condition_result"),
                   warnings=tested.get("warnings"))
            results.append(flag)
    except ToolCallRefused as refusal:
        # The mirror's refusal and the runtime's health must say the same thing.
        _check(not admitted and refusal.reason == "core_capability_unavailable",
               "condition_refusal_matches_health", reason=refusal.reason, **decision)
        outcome.update(result="refused", refusal=refusal.reason)
        return outcome
    _check(admitted, "condition_admitted_matches_health", **decision)
    outcome.update(result="admitted", condition_results=results)
    return outcome


async def _service_reads(core_runtime: Any, rest: Any) -> dict[str, Any]:
    from ha_mcp_engineering.clients.paths import rest_path

    every = _data("list_services", await call_tool(core_runtime, "list_services", {}))
    core_services = await rest.request("GET", rest_path("/services"))
    total = sum(len(item.get("services") or {}) for item in core_services)
    _check(every.get("total_service_count") == total, "list_services_total",
           tool=every.get("total_service_count"), core=total)
    domain = _data("list_services", await call_tool(
        core_runtime, "list_services", {"domain": "homeassistant"}))
    expected = next(item["services"] for item in core_services
                    if item.get("domain") == "homeassistant")
    _check({item.get("domain") for item in domain.get("domains") or []} == {"homeassistant"}
           and domain.get("total_service_count") == len(expected)
           and domain.get("domain_filter") == "homeassistant",
           "list_services_domain", total=domain.get("total_service_count"),
           expected=len(expected))
    return {"all": every.get("total_service_count"), "homeassistant": len(expected)}


async def _entity_reads(core_runtime: Any, rest: Any) -> dict[str, Any]:
    from ha_mcp_engineering.clients.paths import rest_path

    states = await rest.request("GET", rest_path("/states"))
    picked = sorted(str(item["entity_id"]) for item in states)[:3]
    _check(len(picked) == 3, "entity_fixtures_present", count=len(picked))
    bulk = _data("get_entity", await call_tool(
        core_runtime, "get_entity", {"entity_id": [*picked, MISSING_ENTITY]}))
    _check(sorted(bulk.get("states") or {}) == picked and bulk.get("count") == 3,
           "get_entity_bulk_states", count=bulk.get("count"))
    _check(bulk.get("errors") == [{"entity_id": MISSING_ENTITY}] and bulk.get("partial") is True,
           "get_entity_bulk_missing", errors=bulk.get("errors"), partial=bulk.get("partial"))
    for entity_id in picked:
        _check(bulk["states"][entity_id].get("entity_id") == entity_id,
               "get_entity_bulk_identity", entity_id=entity_id)
    return {"requested": 4, "served": 3, "missing": 1}


async def _script_read(core_runtime: Any, rest: Any) -> dict[str, Any]:
    from ha_mcp_engineering.clients.paths import rest_path

    path = rest_path("/config/script/config/{}", SCRIPT_KEY)
    try:
        # Lane-owned fixture setup, outside the tool under test.
        await rest.request("POST", path, SCRIPT_BODY)
        reply = await call_tool(core_runtime, "get_script_config", {"script_id": SCRIPT_KEY})
        body = _data("get_script_config", reply)
        metadata = reply.get("metadata") or {}
        _check(body.get("sequence") == SCRIPT_BODY["sequence"]
               and body.get("alias") == SCRIPT_BODY["alias"],
               "get_script_config_body", keys=sorted(body))
        _check(metadata.get("config_source") == "stored"
               and metadata.get("script_id") == SCRIPT_KEY
               and metadata.get("entity_id") == "script." + SCRIPT_KEY,
               "get_script_config_metadata", config_source=metadata.get("config_source"),
               script_id=metadata.get("script_id"))
    except BaseException:
        # An uncertain create is still removed; the first failure is reported.
        try:
            await rest.request("DELETE", path)
        except Exception:
            pass
        raise
    await rest.request("DELETE", path)
    return {"config_source": "stored"}


async def run_reads(configured: Any, core_runtime: Any) -> dict[str, Any]:
    """D1 on every tier: the reads B12 retires, run as registered tools."""

    from ha_mcp_engineering.clients import HomeAssistantRestClient

    rest = HomeAssistantRestClient(configured)
    with read_clients(configured, core_runtime):
        results = {
            "render_template": await _render_reads(core_runtime),
            "render_template_condition": await _condition_read(core_runtime),
            "list_services": await _service_reads(core_runtime, rest),
            "get_entity": await _entity_reads(core_runtime, rest),
            "get_script_config": await _script_read(core_runtime, rest),
        }
    return {"registered_tool_reads": "PASS", "results": results}


async def run_coverage(configured: Any, core_runtime: Any, emit: Any = None) -> dict[str, Any]:
    """Reads, then writes; each result printed as soon as it exists.

    The reads line carries the ``core.template_condition`` admission proof, so
    it is printed before any write runs. A failed check prints the lane's own
    label and facts before it is re-raised (the harness summary drops them).
    """

    emit = emit or (lambda line: print(line, flush=True))
    try:
        reads = await run_reads(configured, core_runtime)
        emit("Core tool coverage reads: " + json.dumps(reads, sort_keys=True))
        writes = await run_writes(configured, core_runtime)
    except AssertionError as exc:
        emit(failure_line(exc))
        raise
    coverage = {"reads": reads, "writes": writes}
    emit("Core tool coverage: " + json.dumps(coverage, sort_keys=True))
    return coverage


async def run_restart_apply(
    configured: Any, core_runtime: Any, emit: Any = None
) -> dict[str, Any]:
    """Restart planned, approved and applied once; expects succeeded_verified.

    HAMCP-732. It takes Core away, so it must be the last phase that uses the
    disposable Core. The lane runs the runtime's own supervisor, as production
    does: only that brings Core authority back after the restart. The store is
    this function's own, so every child and lock in it belongs to this restart.
    The dependency index is built before the plan; the outage drops it, and the
    restart must verify all the same (HAMCP-961).
    """

    emit = emit or (lambda line: print(line, flush=True))
    supervisor = asyncio.create_task(core_runtime.supervise())
    try:
        with tempfile.TemporaryDirectory(prefix="hamcp697-tool-restart-") as directory:
            with governance_runtime(configured, core_runtime, Path(directory)) as service:
                await recovery_pass(service, "startup")
                before = await built_index_state()
                _check(before == "valid", "restart_index_built", state=before)
                outcome = await _governed(
                    core_runtime, service, "create_home_assistant_restart_plan",
                    {"expiration_minutes": 30}, deadline="restart",
                )
                dispatches = [
                    record.dispatch_count for record in service.f3_runtime.children.list()
                ]
                _check(dispatches == [1], "restart_dispatched_once", dispatches=dispatches)
                held = len(service.f3_runtime.locks.records())
                _check(held == 0, "restart_holds_no_lock", lock_count=held)
                after = index_state()
                _check(after == "invalidated", "restart_dropped_the_index", state=after)
        _check(not supervisor.done(), "core_supervisor_running")
    except AssertionError as exc:
        emit(failure_line(exc))
        raise
    finally:
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
    result = {"registered_tool_restart": "PASS",
              "results": [{**outcome, "dispatch_count": 1, "lock_count": 0}]}
    emit("Core tool coverage restart: " + json.dumps(result, sort_keys=True))
    return result
