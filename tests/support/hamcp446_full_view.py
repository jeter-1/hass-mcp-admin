"""HAMCP-446: the 2.11.0 full-view bodies the summary change must not alter.

The three trace gets (``get_automation_trace``, ``get_trace_snapshot`` and the
script trace service behind ``get_script_trace``) gain a compact summary
view in 2.12.0. ``view="full"`` must return the 2.11.0 body byte for byte, and
the trace lists must keep every 2.11.0 byte (``list_automation_traces`` rows
gain exactly two keys; ``list_trace_snapshots`` without ``include_path`` is
unchanged).

This module renders fixed synthetic inputs through the production code. With
``--write`` it records the renders in ``tests/fixtures/hamcp446/
full_view_goldens.json``; it refuses unless HEAD is the 2.11.0 release tip
named below and the Engineering tree is clean, so the goldens can only come
from the shipped code. ``test_hamcp446_trace_path_summary`` renders the same
inputs with ``view="full"`` through the current code and compares. Tool
renders are the exact response text with one change: the envelope's measured
durations (``total_ms``, ``tool_ms``, ``duration_ms``) read 0, because they
differ between any two runs of the same code.

Every value is synthetic (``zz_synthetic`` names, ``hamcp162_synthetic``
needles); nothing is copied from a live system.

Usage (repository root, on a clean checkout of the 2.11.0 release tip):

    python tests/support/hamcp446_full_view.py --write
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
for entry in (str(ROOT), str(ROOT / "hass_mcp_engineering_beta")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import tests.hamcp162_synthetic as h  # noqa: E402
from tests.support.trace_registry_lease import admitting_lease  # noqa: E402


GOLDENS = ROOT / "tests" / "fixtures" / "hamcp446" / "full_view_goldens.json"
SOURCE_COMMIT = "9926c7daeaf99c4d5f2b85af352d912d334cea3d"  # release/2.11.0 tip
GENERATOR = "python tests/support/hamcp446_full_view.py --write"
AUTOMATION = "zz_synthetic_automation"
SCRIPT = "zz_synthetic_script"
CALLER = "zz_synthetic_caller"
REQUEST_ID = "zzsyntheticrequest446"
NOW = 1_793_000_000.0  # 2026-10-26, seconds
ACCESS_SECRET = "zz-synthetic-access-" + "secret-446"
HA_TOKEN = "zz-synthetic-ha-" + "token-446"
SNAPSHOT_SECRET = bytes(range(32))
CONTEXT = {"id": "01ZZSYNTHETICCONTEXT0000446", "parent_id": None, "user_id": None}
LAMP = "light.zz_synthetic_lamp"
CONFIG = {
    "id": AUTOMATION, "alias": "zz synthetic automation", "mode": "single",
    "triggers": [{"trigger": "state", "entity_id": LAMP, "to": "on"}],
    "conditions": [{"condition": "state", "entity_id": LAMP, "state": "on"}],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": LAMP}},
                {"choose": [{"conditions": [{"condition": "state", "entity_id": LAMP,
                                             "state": "off"}],
                             "sequence": [{"action": "light.turn_off",
                                           "target": {"entity_id": LAMP}}]}],
                 "default": [{"delay": {"seconds": 5}}]}],
}


def at(offset_ms: int) -> str:
    """A Core trace timestamp ``offset_ms`` after the synthetic run start."""

    seconds, millis = divmod(offset_ms, 1000)
    return f"2026-10-26T10:00:{seconds:02d}.{millis:03d}000+00:00"


def element(path: str, offset_ms: int, **fields: Any) -> dict[str, Any]:
    """One ``TraceElement.as_dict()``: path and timestamp, then Core's optional keys."""

    return {"path": path, "timestamp": at(offset_ms), **fields}


def trigger_variables(idx: str = "0") -> dict[str, Any]:
    return {"this": {"entity_id": "automation.zz_synthetic_automation", "state": "on"},
            "trigger": {"id": idx, "idx": idx, "alias": None, "platform": "state",
                        "entity_id": LAMP, "from_state": None, "to_state": None,
                        "for": None, "attribute": None,
                        "description": f"state of {LAMP}"}}


def automation_detail(run_id: str, trace: dict[str, Any], *, execution: str = "finished",
                      finish_ms: int = 5_100, error: str | None = None,
                      not_triggered: bool = False, config: Any = None) -> dict[str, Any]:
    """``AutomationTrace.as_extended_dict()`` for synthetic automation ``AUTOMATION``."""

    detail: dict[str, Any] = {
        "last_step": list(trace)[-1] if trace else None, "run_id": run_id, "state": "stopped",
        "script_execution": execution, "timestamp": {"start": at(0), "finish": at(finish_ms)},
        "domain": "automation", "item_id": AUTOMATION,
    }
    if error is not None:
        detail["error"] = error
    if not_triggered:
        detail["not_triggered"] = True
    detail["trigger"] = f"state of {LAMP}"
    detail.update({"trace": trace, "config": CONFIG if config is None else config,
                   "blueprint_inputs": None, "context": CONTEXT})
    return detail


def automation_cases() -> dict[str, dict[str, Any]]:
    big_text = "y" * 1_500
    return {
        "choose_default_complete": automation_detail("zz_synthetic_run_choose", {
            "trigger/0": [element("trigger/0", 0, changed_variables=trigger_variables())],
            "condition/0": [element("condition/0", 1, result={"result": True})],
            "condition/0/entity_id/0": [element("condition/0/entity_id/0", 1, result={
                "result": True, "state": "on", "wanted_state": "on"})],
            "action/0": [element("action/0", 3, changed_variables={"context": CONTEXT}, result={
                "params": {"domain": "light", "service": "turn_on", "service_data": {},
                           "target": {"entity_id": [LAMP]}},
                "running_script": False})],
            "action/1": [element("action/1", 40, result={"choice": "default"})],
            "action/1/choose/0/conditions/0": [element("action/1/choose/0/conditions/0", 40, result={
                "result": False, "state": "on", "wanted_state": "off"})],
            "action/1/default/0": [element("action/1/default/0", 41, result={"delay": 5.0, "done": True})],
        }),
        "sanitized_partial": automation_detail("zz_synthetic_run_partial", {
            "trigger/0": [element("trigger/0", 0, changed_variables=trigger_variables())],
            "action/0": [element("action/0", 2, changed_variables={
                "password": h.needle("hamcp446_full_password")}, result={
                "params": {"domain": "notify", "service": "zz_synthetic_notify",
                           "service_data": {"message": "z" * 3_000}, "target": {}},
                "running_script": False})],
        }, config={**CONFIG, "cert": h.private_key_pem(h.needle("hamcp446_full_pem"))}),
        "not_triggered": automation_detail("zz_synthetic_run_not_triggered", {
            "trigger/0": [element("trigger/0", 0, changed_variables=trigger_variables(), result={
                "reason": "entity_value_not_numeric",
                "data": {"entity_id": "sensor.zz_synthetic_level", "value": "zz_synthetic_text"}})],
        }, execution="not_triggered", finish_ms=0, not_triggered=True),
        "bare_trigger_wait_stop": automation_detail("zz_synthetic_run_bare", {
            "trigger": [element("trigger", 0, changed_variables={
                "this": {"entity_id": "automation.zz_synthetic_automation", "state": "on"},
                "trigger": {"platform": None}})],
            "action/0": [element("action/0", 5, result={
                "wait": {"remaining": 0.0, "completed": False, "trigger": None}, "timeout": True})],
            "action/1": [element("action/1", 2_005, result={"stop": "zz synthetic stop", "error": False})],
        }, finish_ms=2_006),
        "multi_page": automation_detail("zz_synthetic_run_pages", {
            "trigger/0": [element("trigger/0", 0, changed_variables=trigger_variables())],
            **{f"action/{n}": [element(f"action/{n}", 10 + n, changed_variables={
                "zz_synthetic_text": big_text})] for n in range(30)},
        }),
    }


def script_cases() -> dict[str, dict[str, Any]]:
    def detail(run_id, trace, execution="finished"):
        return {"last_step": list(trace)[-1], "run_id": run_id, "state": "stopped",
                "script_execution": execution, "timestamp": {"start": at(0), "finish": at(900)},
                "domain": "script", "item_id": SCRIPT, "trace": trace,
                "config": {"alias": "zz synthetic script", "sequence": [
                    {"action": "script.zz_synthetic_child"}, {"delay": {"seconds": 1}}]},
                "blueprint_inputs": None, "context": CONTEXT}
    return {
        "child_and_delay": detail("zz_synthetic_script_run", {
            "sequence/0": [element("sequence/0", 1, child_id={
                "domain": "script", "item_id": "zz_synthetic_child", "run_id": "zz_synthetic_child_run"},
                result={"params": {"domain": "script", "service": "zz_synthetic_child",
                                   "service_data": {}, "target": {}}, "running_script": True})],
            "sequence/1": [element("sequence/1", 2, result={"delay": 1.0, "done": True})],
        }),
        "sanitized_partial": detail("zz_synthetic_script_partial", {
            "sequence/0": [element("sequence/0", 1, error="token " + ACCESS_SECRET, result={
                "params": {"domain": "notify", "service": "zz_synthetic_notify",
                           "service_data": {"message": "q" * 2_500}, "target": {}},
                "running_script": False})],
        }, execution="error"),
    }


class _Runtime:
    """A Core runtime that grants every read (the snapshot service's fake)."""

    def __init__(self):
        self.current_observation = SimpleNamespace(version="2026.10.1")

    def route_status(self, requirements):
        return {"available": True, "generation": 7}

    def acquire(self, requirements):
        return SimpleNamespace(generation=7, core_version="2026.10.1")

    def consume(self, authority):
        return ("commit",)

    def revalidate(self, authority, commits):
        return True

    def finish(self, commits):
        return None

    def release(self, authority):
        return None


class _Audit:
    enabled = True

    def __init__(self):
        self.rows = []

    def write(self, entry):
        self.rows.append(entry)
        return True


def _header(detail: dict[str, Any]) -> dict[str, Any]:
    return {key: detail[key] for key in detail
            if key not in {"trace", "config", "blueprint_inputs", "context"}}


def canonical(value: Any) -> str:
    """A service value as compact JSON in its own key order (order is pinned too)."""

    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, default=str)


# The response envelope's measured durations: the only bytes that differ
# between two runs of the same code. Each value is replaced in place by 0, so
# every other byte, key order and spacing included, stays pinned.
_MEASURED = re.compile(r'("(?:total_ms|tool_ms|duration_ms)": )-?[0-9][0-9.eE+-]*')


def normalize(text: str) -> str:
    return _MEASURED.sub(r"\g<1>0", text)


# HAMCP-632: a storage id now names its automation entity from one entity
# registry list. These renders answer it with an empty registry, so the only
# difference from the 2.11.0 bytes is the one additive reason key, dropped here.
_UNRESOLVED = re.compile(r',\s*"automation_id_unresolved_reason": "not_in_entity_registry"')


def without_unresolved_reason(text: str) -> str:
    # Tolerant of zero: the generator also runs against the 2.11.0 source.
    return _UNRESOLVED.sub("", text)


def _record(text: str) -> dict[str, Any]:
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "chars": len(text),
            "text": text if len(text) <= 12_000 else None}


class _Ids:
    """Deterministic ``secrets.token_hex(16)`` values for snapshot and nonce ids."""

    def __init__(self):
        self.count = 0

    def __call__(self, size=16):
        self.count += 1
        return f"{self.count:0{size * 2}x}"


def _request(stack: ExitStack):
    from ha_mcp_engineering.request_context import begin_request, end_request

    telemetry, token = begin_request(REQUEST_ID)
    assert telemetry.request_id == REQUEST_ID
    telemetry.caller_id = CALLER
    telemetry.core_dispatch_authorizer = lambda: True
    stack.callback(end_request, token)
    # HAMCP-632: a config id's registry list is sent under its own lease.
    stack.enter_context(admitting_lease())
    return telemetry


async def render_native(detail: dict[str, Any], view: dict[str, Any]) -> str:
    """The exact ``get_automation_trace`` text for one synthetic Core reply."""

    from ha_mcp_engineering.tools import compatibility

    async def command(payload):
        if payload == {"type": "config/entity_registry/list"}:
            return []
        assert payload == {"type": "trace/get", "domain": "automation", "item_id": AUTOMATION,
                           "run_id": detail["run_id"]}, payload
        return json.loads(json.dumps(detail))

    with ExitStack() as stack:
        _request(stack)
        stack.enter_context(patch.object(compatibility, "ws_command", command))
        stack.enter_context(patch.object(compatibility, "ACCESS_SECRET", ACCESS_SECRET))
        stack.enter_context(patch.object(compatibility, "HA_TOKEN", HA_TOKEN))
        return without_unresolved_reason(
            await compatibility.get_automation_trace(AUTOMATION, detail["run_id"], **view))


async def render_native_list(details: list[dict[str, Any]]) -> str:
    """The exact ``list_automation_traces`` text for synthetic Core headers."""

    from ha_mcp_engineering.tools import compatibility

    async def command(payload):
        if payload == {"type": "config/entity_registry/list"}:
            return []
        assert payload == {"type": "trace/list", "domain": "automation", "item_id": AUTOMATION}, payload
        return [_header(detail) for detail in details]

    with ExitStack() as stack:
        _request(stack)
        stack.enter_context(patch.object(compatibility, "ws_command", command))
        stack.enter_context(patch.object(compatibility, "ACCESS_SECRET", ACCESS_SECRET))
        stack.enter_context(patch.object(compatibility, "HA_TOKEN", HA_TOKEN))
        return without_unresolved_reason(await compatibility.list_automation_traces(AUTOMATION))


async def render_snapshots(cases: dict[str, dict[str, Any]], view: dict[str, Any]) -> dict[str, Any]:
    """Capture each case, then read every page at the service and the tool.

    The service secret, ids, clock, caller and request id are fixed, so every
    cursor and digest is reproducible. ``view`` goes to the gets only: the
    lists are pinned with their default inputs.
    """

    from ha_mcp_engineering.tools import trace_snapshots as tool_module
    from ha_mcp_engineering.trace_snapshots import service as service_module
    from ha_mcp_engineering.trace_snapshots.runtime import TraceSnapshotRuntime

    details = {detail["run_id"]: detail for detail in cases.values()}

    async def command(payload):
        assert payload.get("domain") == "automation" and payload.get("item_id") == AUTOMATION, payload
        if payload["type"] == "trace/list":
            return [_header(detail) for detail in details.values()]
        assert payload["type"] == "trace/get", payload
        return json.loads(json.dumps(details[payload["run_id"]]))

    out: dict[str, Any] = {}
    with ExitStack() as stack, tempfile.TemporaryDirectory() as directory:
        _request(stack)
        # Only the service module's view of ``secrets`` is fixed.
        stack.enter_context(patch.object(service_module, "secrets", SimpleNamespace(
            token_bytes=lambda size=32: SNAPSHOT_SECRET, token_hex=_Ids())))
        service = service_module.TraceSnapshotService(
            Path(directory), command, _Runtime(), _Audit(),
            known_secrets=(ACCESS_SECRET, HA_TOKEN), clock=lambda: NOW)
        runtime = TraceSnapshotRuntime()
        runtime.service = service
        stack.enter_context(patch.object(tool_module, "TRACE_SNAPSHOTS", runtime))
        for name, detail in cases.items():
            captured, _ = await service.capture(automation_id=AUTOMATION, run_id=detail["run_id"])
            snapshot_id = captured["runs"][0]["snapshot_id"]
            pages, cursor = [], ""
            while True:
                value, partial = await service.get(snapshot_id=snapshot_id, cursor=cursor, **view)
                text = await tool_module.get_trace_snapshot(snapshot_id=snapshot_id, cursor=cursor, **view)
                pages.append({"service": _record(canonical([value, partial])),
                              "tool": _record(normalize(text))})
                cursor = value["page"]["next_cursor"]
                if cursor is None:
                    break
            out[name] = pages
        first, _ = await service.list(automation_id=AUTOMATION, limit=2)
        second, _ = await service.list(automation_id=AUTOMATION, limit=2, cursor=first["next_cursor"])
        out["list_first_page"] = _record(canonical(first))
        out["list_second_page"] = _record(canonical(second))
        first_text = await tool_module.list_trace_snapshots(automation_id=AUTOMATION, limit=2)
        out["list_tool_first_page"] = _record(normalize(first_text))
        out["list_tool_second_page"] = _record(normalize(await tool_module.list_trace_snapshots(
            automation_id=AUTOMATION, limit=2, cursor=json.loads(first_text)["data"]["next_cursor"])))
    return out


async def render_scripts(cases: dict[str, dict[str, Any]], view: dict[str, Any],
                         tool_view: dict[str, Any]) -> dict[str, Any]:
    """The script trace service value and the ``get_script_trace`` text."""

    from ha_mcp_engineering import script_traces
    from ha_mcp_engineering.tools import script_traces as tool_module

    out: dict[str, Any] = {}
    for name, detail in cases.items():
        class Client:
            async def command(self, payload, detail=detail):
                assert payload == {"type": "trace/get", "domain": "script", "item_id": SCRIPT,
                                   "run_id": detail["run_id"]}, payload
                return json.loads(json.dumps(detail))

        service = script_traces.ScriptTraceService(Client(), _Runtime(),
                                                   known_secrets=(ACCESS_SECRET, HA_TOKEN))
        with ExitStack() as stack:
            _request(stack)
            value = await service.get_trace(SCRIPT, detail["run_id"], **view)
        with ExitStack() as stack:
            _request(stack)
            stack.enter_context(patch.object(tool_module, "SCRIPT_TRACES",
                                             SimpleNamespace(require=lambda service=service: service)))
            text = await tool_module.get_script_trace(SCRIPT, detail["run_id"], **tool_view)
        out[name] = {"service": _record(canonical(value)), "tool": _record(normalize(text))}
    return out


async def render_all(view: dict[str, Any], *, script_tool_view: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every pinned render. ``script_tool_view`` defaults to ``view``."""

    automations = automation_cases()
    return {
        "get_automation_trace": {name: _record(normalize(await render_native(detail, view)))
                                 for name, detail in automations.items()},
        "list_automation_traces": _record(normalize(await render_native_list(list(automations.values())))),
        "trace_snapshots": await render_snapshots(automations, view),
        "script_get_trace": await render_scripts(
            script_cases(), view, view if script_tool_view is None else script_tool_view),
    }


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="record the goldens (2.11.0 tip only)")
    arguments = parser.parse_args(argv)
    if not arguments.write:
        parser.error("nothing to do: pass --write on a clean 2.11.0 tip checkout")
    head = _git("rev-parse", "HEAD")
    dirty = _git("status", "--porcelain", "--", "hass_mcp_engineering_beta")
    if head != SOURCE_COMMIT or dirty:
        print(f"refused: HEAD {head} (need {SOURCE_COMMIT}); Engineering tree clean: {not dirty}",
              file=sys.stderr)
        return 1
    renders = asyncio.run(render_all({}))
    GOLDENS.parent.mkdir(parents=True, exist_ok=True)
    GOLDENS.write_text(json.dumps({
        "provenance": {"source_commit": SOURCE_COMMIT, "release": "2.11.0 (2.4.2-beta.15)",
                       "generator": GENERATOR,
                       "inputs": "synthetic only, defined in tests/support/hamcp446_full_view.py"},
        "renders": renders,
    }, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {GOLDENS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
