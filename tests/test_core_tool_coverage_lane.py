"""Offline HAMCP-697 lane boundaries: the gateway lease mirror, no Docker or network."""
import ast
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call as mock_call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]
import core_tool_coverage_lane as lane  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    static_tool_core_route,
)
from ha_mcp_engineering.request_context import current_telemetry  # noqa: E402
from ha_mcp_engineering.tools import (  # noqa: E402
    get_registered_server,
    registered_tools,
)

D1_WRITE_LEASES = {
    "create_backup_plan": ("core.basic_websocket_read",),
    "create_reload_plan": (
        "core.configuration_validation", "core.state_service_discovery",
    ),
    # HAMCP-695: the row names the exact entry's config_entries/get_single.
    "create_config_entry_reload_plan": (
        "core.config_entry_read", "core.configuration_validation",
        "core.state_service_discovery",
    ),
    "create_home_assistant_restart_plan": (
        "core.basic_rest_read", "core.configuration_validation",
    ),
    "create_dashboard_update_plan": ("core.dashboard_configuration_read",),
}
CORE_INDEPENDENT = ("approve_change_plan", "apply_change_plan", "get_execution_task")
# The lane's read calls, exactly as run_reads sends them, and their lease rows.
D1_READ_LEASES = (
    ("render_template", {"template": "{{ 6 * 7 }}"}, ("core.template_semantics",)),
    ("render_template", {"template": "{{ lane_value * 2 }}", "variables": {"lane_value": 21},
                         "strict": True, "report_errors": True, "timeout": 5},
     ("core.template_semantics",)),
    ("render_template", {"condition": lane.LANE_CONDITION, "variables": {"lane_flag": True}},
     ("core.template_condition", "core.template_semantics")),
    ("list_services", {}, ("core.basic_websocket_read", "core.state_service_discovery")),
    ("list_services", {"domain": "homeassistant"},
     ("core.basic_websocket_read", "core.state_service_discovery")),
    ("get_entity", {"entity_id": ["a.one", lane.MISSING_ENTITY]},
     ("core.basic_rest_read", "core.direct_entity_state_read")),
    ("get_script_config", {"script_id": lane.SCRIPT_KEY},
     ("core.basic_rest_read", "core.basic_websocket_read")),
)
ADMITTED = {"capability_id": lane.CONDITION_CAPABILITY, "disposition": "admitted_compatible",
            "reason_code": "verified_capability_checks", "authority_source": "verified_compatibility"}
WITHHELD = {"capability_id": lane.CONDITION_CAPABILITY, "disposition": "withheld",
            "reason_code": "capability_unavailable", "authority_source": None}


class FakeRuntime:
    """Records the lease calls the lane makes; grants or refuses on request."""

    def __init__(self, *, grant=True, consume=True, revalidate=True, profiles=()):
        self.grant, self.allow_consume, self.allow_revalidate = grant, consume, revalidate
        self.calls = []
        self.profiles = list(profiles)

    def health_snapshot(self):
        return {"authority_profiles": self.profiles}

    def acquire(self, requirements, target=None):
        self.calls.append(("acquire", tuple(requirements), target))
        return "lease" if self.grant else None

    def consume(self, authority):
        self.calls.append(("consume", authority))
        return "commits" if self.allow_consume else None

    def revalidate(self, authority, commits):
        self.calls.append(("revalidate", authority, commits))
        return self.allow_revalidate

    def finish(self, commits):
        self.calls.append(("finish", commits))

    def release(self, authority):
        self.calls.append(("release", authority))


class FakeTool:
    """A tool that asks the request's authorizer once per Core dispatch."""

    def __init__(self, dispatches):
        self.dispatches = dispatches
        self.ran = False
        self.decisions = []
        self.telemetry = None

    async def run(self, arguments):
        self.ran = True
        self.telemetry = current_telemetry()
        for _ in range(self.dispatches):
            self.decisions.append(self.telemetry.authorize_core_dispatch())
        return json.dumps({"success": True, "data": {"arguments": arguments}})


def call(runtime, name, arguments, tool):
    with patch.object(lane, "_registered", return_value=tool):
        return asyncio.run(lane.call_tool(runtime, name, arguments))


class LeaseMirror(unittest.TestCase):
    def test_d1_tools_are_registered_with_their_lease_rows(self):
        tools = registered_tools(get_registered_server())
        for name, requirements in D1_WRITE_LEASES.items():
            self.assertIn(name, tools)
            route = static_tool_core_route(name, {})
            self.assertEqual(route.classification, "mapped", name)
            self.assertEqual(tuple(route.requirements), requirements, name)
        for name in CORE_INDEPENDENT:
            self.assertIn(name, tools)
            self.assertEqual(static_tool_core_route(name, {}).classification,
                             "core_independent", name)

    def test_mapped_tool_acquires_exact_rows_consumes_then_revalidates(self):
        runtime, tool = FakeRuntime(), FakeTool(dispatches=2)
        reply = call(runtime, "create_reload_plan", {"reload_target": "automation"}, tool)
        self.assertTrue(reply["success"])
        self.assertEqual(tool.decisions, [True, True])
        self.assertEqual(runtime.calls, [
            ("acquire", D1_WRITE_LEASES["create_reload_plan"], None),
            ("consume", "lease"),
            ("revalidate", "lease", "commits"),
            ("finish", "commits"),
        ])
        self.assertEqual(tool.telemetry.caller_id, lane.LANE_CALLER)

    def test_dispatch_after_the_call_is_outside_the_lease(self):
        runtime, tool = FakeRuntime(), FakeTool(dispatches=1)
        call(runtime, "create_backup_plan", {}, tool)
        before = list(runtime.calls)
        self.assertFalse(tool.telemetry.authorize_core_dispatch())
        self.assertEqual(runtime.calls, before)

    def test_failed_revalidation_refuses_the_later_dispatch(self):
        runtime, tool = FakeRuntime(revalidate=False), FakeTool(dispatches=2)
        call(runtime, "create_backup_plan", {}, tool)
        self.assertEqual(tool.decisions, [True, False])

    def test_refused_consume_refuses_dispatch_and_releases(self):
        runtime, tool = FakeRuntime(consume=False), FakeTool(dispatches=1)
        call(runtime, "create_backup_plan", {}, tool)
        self.assertEqual(tool.decisions, [False])
        self.assertEqual(runtime.calls[-1], ("release", "lease"))

    def test_no_dispatch_releases_the_lease(self):
        runtime, tool = FakeRuntime(), FakeTool(dispatches=0)
        call(runtime, "create_dashboard_update_plan", {}, tool)
        self.assertEqual(runtime.calls, [
            ("acquire", D1_WRITE_LEASES["create_dashboard_update_plan"], None),
            ("release", "lease"),
        ])

    def test_lease_released_when_the_tool_raises(self):
        class Raising(FakeTool):
            async def run(self, arguments):
                await super().run(arguments)
                raise RuntimeError("boom")

        runtime, tool = FakeRuntime(), Raising(dispatches=1)
        with self.assertRaises(RuntimeError):
            call(runtime, "create_backup_plan", {}, tool)
        self.assertEqual(runtime.calls[-1], ("finish", "commits"))
        self.assertFalse(tool.telemetry.authorize_core_dispatch())

    def test_unavailable_lease_refuses_before_the_tool_runs(self):
        runtime, tool = FakeRuntime(grant=False), FakeTool(dispatches=1)
        with self.assertRaises(lane.ToolCallRefused) as refused:
            call(runtime, "create_reload_plan", {"reload_target": "automation"}, tool)
        self.assertEqual(refused.exception.reason, "core_capability_unavailable")
        self.assertFalse(tool.ran)

    def test_unmapped_tool_is_refused_without_acquire(self):
        runtime, tool = FakeRuntime(), FakeTool(dispatches=1)
        with self.assertRaises(lane.ToolCallRefused) as refused:
            call(runtime, "hamcp697_not_a_tool", {}, tool)
        self.assertEqual(refused.exception.reason, "core_route_unmapped")
        self.assertEqual(runtime.calls, [])
        self.assertFalse(tool.ran)

    def test_core_independent_tool_runs_without_a_lease(self):
        runtime, tool = FakeRuntime(), FakeTool(dispatches=1)
        call(runtime, "get_execution_task", {"task_id": "x"}, tool)
        self.assertEqual(runtime.calls, [])
        self.assertIsNone(tool.telemetry.core_dispatch_authorizer)

    def test_invalid_target_is_refused_before_acquire(self):
        from ha_mcp_engineering.ha_core_readmission.routes import StaticToolTargetRefused

        runtime, tool = FakeRuntime(), FakeTool(dispatches=1)
        refusal = StaticToolTargetRefused("invalid_lane_target", "entity_id")
        with patch("ha_mcp_engineering.ha_core_readmission.routes.static_tool_target",
                   side_effect=refusal):
            with self.assertRaises(lane.ToolCallRefused) as refused:
                call(runtime, "create_backup_plan", {}, tool)
        self.assertEqual(refused.exception.reason, "invalid_target:invalid_lane_target")
        self.assertEqual(runtime.calls, [])
        self.assertFalse(tool.ran)

    def test_unregistered_mapped_name_is_refused_before_acquire(self):
        runtime = FakeRuntime()
        with patch("ha_mcp_engineering.tools.registered_tools", return_value={}):
            with self.assertRaises(lane.ToolCallRefused) as refused:
                asyncio.run(lane.call_tool(runtime, "create_backup_plan", {}))
        self.assertEqual(refused.exception.reason, "not_registered")
        self.assertEqual(runtime.calls, [])


class ConditionTool(FakeTool):
    """render_template's condition mode: one Core dispatch, the flag's result."""

    def __init__(self, result=None):
        super().__init__(dispatches=1)
        self.result = result

    async def run(self, arguments):
        await super().run(arguments)
        flag = arguments["variables"]["lane_flag"] if self.result is None else self.result
        return json.dumps({"success": True, "data": {"success": True, "condition_result": flag,
                                                     "warnings": []}})


def condition(runtime, tool):
    with patch.object(lane, "_registered", return_value=tool):
        return asyncio.run(lane._condition_read(runtime))


class ReadLeases(unittest.TestCase):
    def test_each_lane_read_is_registered_with_its_exact_lease_rows(self):
        tools = registered_tools(get_registered_server())
        for name, arguments, requirements in D1_READ_LEASES:
            with self.subTest(name=name, arguments=sorted(arguments)):
                self.assertIn(name, tools)
                route = static_tool_core_route(name, arguments)
                self.assertEqual(route.classification, "mapped")
                self.assertEqual(tuple(route.requirements), requirements)

    def test_condition_dispatch_is_inside_its_lease(self):
        runtime, tool = FakeRuntime(profiles=[ADMITTED]), ConditionTool()
        outcome = condition(runtime, tool)
        self.assertEqual(outcome["result"], "admitted")
        self.assertEqual(outcome["condition_results"], [True, False])
        self.assertEqual(outcome["admission"], ADMITTED)
        self.assertEqual(runtime.calls[0], ("acquire", D1_READ_LEASES[2][2], None))
        self.assertEqual([c[0] for c in runtime.calls],
                         ["acquire", "consume", "finish"] * 2)

    def test_refused_condition_is_recorded_with_the_health_reason(self):
        runtime, tool = FakeRuntime(grant=False, profiles=[WITHHELD]), ConditionTool()
        outcome = condition(runtime, tool)
        self.assertEqual(outcome, {"admission": WITHHELD, "result": "refused",
                                   "refusal": "core_capability_unavailable"})
        self.assertFalse(tool.ran)

    def test_refusal_that_health_calls_admitted_fails_the_lane(self):
        runtime = FakeRuntime(grant=False, profiles=[ADMITTED])
        with self.assertRaisesRegex(lane.LaneCheckFailed, "condition_refusal_matches_health"):
            condition(runtime, ConditionTool())

    def test_refusal_for_another_reason_fails_the_lane(self):
        refused = lane.ToolCallRefused("render_template", "not_registered")
        with patch.object(lane, "_registered", side_effect=refused):
            with self.assertRaisesRegex(lane.LaneCheckFailed, "condition_refusal_matches_health"):
                asyncio.run(lane._condition_read(FakeRuntime(profiles=[WITHHELD])))

    def test_admission_that_health_calls_withheld_fails_the_lane(self):
        for profiles in ([WITHHELD], []):
            with self.subTest(profiles=profiles):
                with self.assertRaisesRegex(lane.LaneCheckFailed, "condition_admitted_matches_health"):
                    condition(FakeRuntime(profiles=profiles), ConditionTool())

    def test_wrong_condition_result_fails_the_lane(self):
        with self.assertRaisesRegex(lane.LaneCheckFailed, "condition_result"):
            condition(FakeRuntime(profiles=[ADMITTED]), ConditionTool(result=True))


class FakeRest:
    def __init__(self, states=()):
        self.calls = []
        self.states = list(states)

    async def request(self, method, path, body=None):
        self.calls.append((method, str(path)))
        return self.states if str(path).endswith("/states") else {}


class ReplyTool(FakeTool):
    def __init__(self, reply):
        super().__init__(dispatches=1)
        self.reply = reply

    async def run(self, arguments):
        await super().run(arguments)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return json.dumps(self.reply)


def read(coroutine_function, tool, rest):
    with patch.object(lane, "_registered", return_value=tool):
        return asyncio.run(coroutine_function(FakeRuntime(), rest))


class LaneReads(unittest.TestCase):
    STATES = [{"entity_id": e} for e in ("sun.sun", "a.one", "b.two", "c.three")]

    def bulk(self, **overrides):
        data = {"success": True, "count": 3,
                "states": {e: {"entity_id": e} for e in ("a.one", "b.two", "c.three")},
                "errors": [{"entity_id": lane.MISSING_ENTITY}], "partial": True}
        return {"success": True, "data": {**data, **overrides}}

    def test_bulk_read_names_the_missing_id(self):
        result = read(lane._entity_reads, ReplyTool(self.bulk()), FakeRest(self.STATES))
        self.assertEqual(result, {"requested": 4, "served": 3, "missing": 1})

    def test_bulk_read_without_partial_or_errors_fails(self):
        for overrides in ({"partial": None}, {"errors": []}):
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(lane.LaneCheckFailed, "get_entity_bulk_missing"):
                    read(lane._entity_reads, ReplyTool(self.bulk(**overrides)), FakeRest(self.STATES))

    def test_bulk_read_with_wrong_states_fails(self):
        other = {e: {"entity_id": e} for e in ("a.one", "b.two", "sun.sun")}
        for wrong in (self.bulk(states={"a.one": {"entity_id": "a.one"}}, count=1),
                      self.bulk(states=other)):
            with self.subTest(states=sorted(wrong["data"]["states"])):
                with self.assertRaisesRegex(lane.LaneCheckFailed, "get_entity_bulk_states"):
                    read(lane._entity_reads, ReplyTool(wrong), FakeRest(self.STATES))

    def test_script_read_deletes_its_fixture_on_success_and_failure(self):
        script = "/config/script/config/" + lane.SCRIPT_KEY
        ok = {"success": True, "data": dict(lane.SCRIPT_BODY),
              "metadata": {"config_source": "stored", "script_id": lane.SCRIPT_KEY,
                           "entity_id": "script." + lane.SCRIPT_KEY}}
        for reply, error in ((ok, None), ({"success": False, "error_code": "x"}, lane.LaneCheckFailed),
                             (RuntimeError("boom"), RuntimeError),
                             ({**ok, "metadata": {**ok["metadata"], "config_source": "loaded"}},
                              lane.LaneCheckFailed)):
            with self.subTest(error=error):
                rest = FakeRest()
                if error is None:
                    read(lane._script_read, ReplyTool(reply), rest)
                else:
                    with self.assertRaises(error):
                        read(lane._script_read, ReplyTool(reply), rest)
                self.assertEqual([c[0] for c in rest.calls], ["POST", "DELETE"])
                self.assertTrue(all(c[1].endswith(script) for c in rest.calls))


class Approval(unittest.TestCase):
    def test_check_names_the_failed_step(self):
        with self.assertRaisesRegex(lane.LaneCheckFailed, "apply_succeeded"):
            lane._check(False, "apply_succeeded", state="failed")
        lane._check(True, "never")

    def test_failed_reply_is_a_lane_failure(self):
        with self.assertRaisesRegex(lane.LaneCheckFailed, "x_succeeded.*invalid_request"):
            lane._data("x", {"success": False, "error_code": "invalid_request"})
        self.assertEqual(lane._data("x", {"success": True, "data": {"a": 1}}), {"a": 1})


READS = {"registered_tool_reads": "PASS",
         "results": {"render_template_condition": {"admission": ADMITTED, "result": "admitted"}}}


class Diagnostics(unittest.TestCase):
    """The harness summary drops exception text; the lane prints its own lines."""

    def coverage(self, writes):
        lines = []

        async def reads(configured, core_runtime):
            return READS

        async def run_writes(configured, core_runtime):
            lines.append("writes started")
            if isinstance(writes, BaseException):
                raise writes
            return writes

        with patch.object(lane, "run_reads", reads), patch.object(lane, "run_writes", run_writes):
            try:
                asyncio.run(lane.run_coverage(None, None, lines.append))
            except AssertionError as exc:
                return lines, exc
        return lines, None

    def test_reads_and_condition_print_before_any_write(self):
        lines, error = self.coverage({"applied": 4})
        self.assertIsNone(error)
        self.assertEqual(lines[0], "Core tool coverage reads: " + json.dumps(READS, sort_keys=True))
        self.assertIn('"disposition": "admitted_compatible"', lines[0])
        self.assertEqual(lines[1], "writes started")
        self.assertEqual(json.loads(lines[2].split(": ", 1)[1]),
                         {"reads": READS, "writes": {"applied": 4}})

    def test_failed_write_prints_reads_then_its_label_and_reraises(self):
        failure = lane.LaneCheckFailed("x", "apply_reached_terminal_state",
                                       {"task_state": "dispatching", "deadline_seconds": 180})
        lines, error = self.coverage(failure)
        self.assertIs(error, failure)
        self.assertTrue(lines[0].startswith("Core tool coverage reads: "))
        self.assertEqual(lines[2], "Core tool coverage failure: " + json.dumps(
            {"check": "apply_reached_terminal_state",
             "detail": {"deadline_seconds": 180, "task_state": "dispatching"}}, sort_keys=True))
        self.assertFalse(any(line.startswith("Core tool coverage: ") for line in lines))

    def test_failure_line_keeps_identifiers_and_drops_free_text(self):
        try:
            lane._data("create_backup_plan", {
                "success": False, "error_code": "provider_unavailable",
                "error": "Core said: password=hunter2 failed", "details": {"reason": "x y"}})
        except lane.LaneCheckFailed as exc:
            line = lane.failure_line(exc)
        self.assertEqual(json.loads(line.split(": ", 1)[1]), {
            "check": "create_backup_plan_succeeded",
            "detail": {"details": {"reason": "<text>"}, "error": "<text>",
                       "error_code": "provider_unavailable"}})
        self.assertNotIn("hunter2", line)
        refused = lane.failure_line(lane.ToolCallRefused("render_template", "core_capability_unavailable"))
        self.assertIn('"check": "tool_call_refused"', refused)
        self.assertIn('"reason": "core_capability_unavailable"', refused)

    def test_apply_past_its_deadline_reports_the_task_record(self):
        events = [{"sequence": n, "event_type": "e" + str(n), "occurred_at": "t",
                   "state_before": "a", "state_after": "b", "changes": {"note": "Core text"}}
                  for n in range(1, 11)]
        record = {"state": "dispatching", "terminal_outcome": None, "manual_review_reason": None,
                  "event_count": 10, "lifecycle_events": events, "plan_text": "hidden"}
        calls = []

        async def call_tool(core_runtime, name, arguments):
            calls.append(name)
            if name == "apply_change_plan":
                return {"success": True, "data": {"task_state": "dispatching", "task_id": "t1"}}
            return {"success": True, "data": {"execution_task": record}}

        with patch.object(lane, "call_tool", call_tool):
            with self.assertRaises(lane.LaneCheckFailed) as caught:
                asyncio.run(lane._apply_until_terminal(
                    None, None, {"plan_id": "p", "plan_hash": "h"}, 0))
        self.assertEqual(calls, ["apply_change_plan", "get_execution_task"])
        self.assertEqual(caught.exception.label, "apply_reached_terminal_state")
        task = caught.exception.detail["execution_task"]
        self.assertEqual(task["state"], "dispatching")
        self.assertEqual(task["event_count"], 10)
        self.assertEqual([e["sequence"] for e in task["lifecycle_events"]], list(range(3, 11)))
        self.assertEqual(set(task["lifecycle_events"][0]), set(lane.LIFECYCLE_EVENT_FIELDS))
        self.assertNotIn("plan_text", task)
        self.assertIn('"state": "dispatching"', lane.failure_line(caught.exception))

    def test_unreadable_task_record_still_reports_the_deadline(self):
        async def call_tool(core_runtime, name, arguments):
            if name == "apply_change_plan":
                return {"success": True, "data": {"task_state": "dispatching", "task_id": "t1"}}
            return {"success": False, "error_code": "not_found"}

        with patch.object(lane, "call_tool", call_tool):
            with self.assertRaises(lane.LaneCheckFailed) as caught:
                asyncio.run(lane._apply_until_terminal(
                    None, None, {"plan_id": "p", "plan_hash": "h"}, 0))
        self.assertEqual(caught.exception.label, "apply_reached_terminal_state")
        self.assertEqual(caught.exception.detail["execution_task"],
                         {"record_unavailable": "LaneCheckFailed"})

    def test_failure_line_shows_iso_timestamps_and_the_child_deadline(self):
        child = {"operation_id": "create_full_backup", "state": "observation",
                 "evidence_deadline": "2026-12-13T00:11:02.123456+00:00",
                 "provider_response_recorded_at": "2026-12-13T00:09:02Z",
                 "lock_recovery": {"note": "Core text"}}
        events = [{"sequence": 5, "event_type": "observation_pending",
                   "occurred_at": "2026-12-13T00:09:02.5-06:00"}]
        near_misses = {
            "space": "2026-12-13 00:09:02+00:00",
            "no_zone": "2026-12-13T00:09:02",
            "suffix": "2026-12-13T00:09:02Z password=hunter2",
            "prefix": "at 2026-12-13T00:09:02Z",
            "wide_digits": "٢٠٢٦-12-13T00:09:02Z",
            "long_fraction": "2026-12-13T00:09:02.1234567Z",
        }
        exc = lane.LaneCheckFailed("x", "apply_reached_terminal_state", {
            "execution_task": {"f3_children": [child], "lifecycle_events": events},
            "near_misses": near_misses})
        line = lane.failure_line(exc)
        detail = json.loads(line.split(": ", 1)[1])["detail"]
        self.assertEqual(detail["execution_task"]["f3_children"], [{
            "operation_id": "create_full_backup", "state": "observation",
            "evidence_deadline": "2026-12-13T00:11:02.123456+00:00",
            "provider_response_recorded_at": "2026-12-13T00:09:02Z",
            "lock_recovery": "<nested>"}])
        self.assertEqual(detail["execution_task"]["lifecycle_events"][0]["occurred_at"],
                         "2026-12-13T00:09:02.5-06:00")
        self.assertEqual(detail["near_misses"], {key: "<text>" for key in near_misses})
        self.assertNotIn("hunter2", line)

    def test_backup_apply_waits_ten_minutes_and_others_keep_their_deadlines(self):
        self.assertEqual(lane.APPLY_DEADLINE_SECONDS,
                         {"backup": 600, "restart": 600, "default": 90})
        deadlines = {}
        real = lane._apply_until_terminal

        async def until_terminal(core_runtime, service, plan, deadline_seconds):
            deadlines[plan["plan_id"]] = deadline_seconds
            return await real(core_runtime, service, plan, deadline_seconds)

        with patch.object(lane, "_apply_until_terminal", until_terminal):
            run_writes(FakeWriteTools())
        self.assertEqual(deadlines.pop("create_backup_plan"), 600)
        self.assertEqual(sorted(deadlines), ["create_config_entry_reload_plan",
                                             "create_dashboard_update_plan",
                                             "create_reload_plan"])
        self.assertEqual(set(deadlines.values()), {90})



class FakeService:
    """The administrator's Ingress decision stand-in approves every challenge."""

    async def issue_external_csrf(self, plan_id, challenge_id):
        return None, "nonce"

    async def decide_external_approval(self, **kwargs):
        return {"status": "approved"}


class FakeWriteTools:
    """Registered-tool replies for the five write plans; records every call."""

    def __init__(self, *, proposal=None, terminal="succeeded_verified"):
        self.calls = []
        self.proposal = proposal or {}
        self.terminal = terminal
        self.backups = {}

    async def __call__(self, core_runtime, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "approve_change_plan":
            return {"success": True, "data": {
                "external_approval_required": True, "challenge_id": "c",
                "approval_action": "apply"}}
        if name == "apply_change_plan":
            if arguments["plan_id"] == "create_backup_plan":
                self.backups["b1"] = lane.BACKUP_NAME
            return {"success": True, "data": {
                "task_state": self.terminal, "task_id": "t-" + arguments["plan_id"],
                "status": self.terminal, "redispatch_performed": False}}
        if name == "get_execution_task":
            return {"success": True, "data": {"execution_task": {
                "state": self.terminal, "terminal_outcome": self.terminal,
                "manual_review_reason": "restart_outcome_unverified"}}}
        plan = {"plan_id": name, "plan_hash": "h-" + name}
        proposed = {"status": "awaiting_approval", "provider_dispatch_occurred": False,
                    "plan": plan, **self.proposal}
        if name == "create_dashboard_update_plan":
            proposed = {**plan, "status": proposed["status"], "dry_run_results": {
                "provider_dispatch_occurred": proposed["provider_dispatch_occurred"]}}
        return {"success": True, "data": proposed}

    def applied(self):
        return [arguments["plan_id"] for name, arguments in self.calls
                if name == "apply_change_plan"]


class FakeWebsocket:
    def __init__(self, tools):
        self.tools = tools

    async def command(self, message):
        kind = message["type"]
        if kind == "config_entries/get":
            return [{"entry_id": "a" * 26, "domain": "sun", "state": "loaded",
                     "supports_unload": True, "source": "user", "disabled_by": None}]
        if kind == "lovelace/dashboards/create":
            return {"id": "dash"}
        if kind == "lovelace/config":
            return {"views": [{"title": lane.DASHBOARD_TITLE_AFTER}]}
        if kind == "backup/info":
            return {"backups": [{"backup_id": key, "name": value}
                                for key, value in self.tools.backups.items()]}
        if kind == "backup/delete":
            self.tools.backups.pop(message["backup_id"])
        return None


def run_writes(tools):
    @contextmanager
    def governance(configured, core_runtime, directory):
        yield FakeService()

    async def recovery(service, trigger):
        return None

    with patch.object(lane, "call_tool", tools), \
            patch.object(lane, "governance_runtime", governance), \
            patch.object(lane, "recovery_pass", recovery), \
            patch("ha_mcp_engineering.clients.websocket.HomeAssistantWebSocketClient",
                  lambda configured: FakeWebsocket(tools)):
        return asyncio.run(lane.run_writes(None, None))


def governed(tools, plan_tool="create_backup_plan", **kwargs):
    with patch.object(lane, "call_tool", tools):
        return asyncio.run(lane._governed(None, FakeService(), plan_tool, {}, **kwargs))


class WriteBounds(unittest.TestCase):
    """Cursor r1 F-697-1: the write lane can never apply a restart by mistake."""

    def test_restart_is_planned_and_approved_but_never_applied(self):
        tools = FakeWriteTools()
        result = run_writes(tools)
        self.assertEqual(tools.applied(), [
            "create_reload_plan", "create_config_entry_reload_plan",
            "create_dashboard_update_plan", "create_backup_plan"])
        restart = result["results"][-1]
        self.assertEqual(restart, {"tool": "create_home_assistant_restart_plan",
                                   "planned": True, "approved": True, "applied": False})
        self.assertIn(("approve_change_plan", {
            "plan_id": "create_home_assistant_restart_plan",
            "expected_plan_hash": "h-create_home_assistant_restart_plan"}), tools.calls)
        self.assertEqual(tools.backups, {})

    def test_proposal_that_dispatched_is_refused_before_approval(self):
        for plan_tool in ("create_home_assistant_restart_plan", "create_dashboard_update_plan"):
            tools = FakeWriteTools(proposal={"provider_dispatch_occurred": True})
            with self.assertRaises(lane.LaneCheckFailed) as caught:
                governed(tools, plan_tool, apply=False)
            self.assertEqual(caught.exception.label, plan_tool + "_proposal_only")
            self.assertEqual([name for name, _ in tools.calls], [plan_tool])

    def test_proposal_not_awaiting_approval_is_refused_before_approval(self):
        for status in ("approved", "applied", None):
            tools = FakeWriteTools(proposal={"status": status})
            with self.assertRaises(lane.LaneCheckFailed) as caught:
                governed(tools, "create_home_assistant_restart_plan", apply=False)
            self.assertEqual(caught.exception.detail,
                             {"status": status, "provider_dispatch_occurred": False})
            self.assertEqual(len(tools.calls), 1)

    def test_terminal_state_other_than_verified_fails_the_lane(self):
        for terminal in ("manual_review_required", "failed_post_dispatch"):
            tools = FakeWriteTools(terminal=terminal)
            with self.assertRaises(lane.LaneCheckFailed) as caught:
                governed(tools)
            self.assertEqual(caught.exception.label, "apply_verified")
            self.assertEqual(caught.exception.detail["task_state"], terminal)
            self.assertEqual(caught.exception.detail["execution_task"]["manual_review_reason"],
                             "restart_outcome_unverified")
        self.assertEqual(governed(FakeWriteTools())["task_state"], "succeeded_verified")

    def test_every_terminal_state_but_verified_fails_the_apply(self):
        # Cursor r2 F-697-3 (i): over the constant, so a new terminal state is covered.
        self.assertIn("succeeded_verified", lane.TERMINAL_TASK_STATES)
        for terminal in sorted(lane.TERMINAL_TASK_STATES - {"succeeded_verified"}):
            with self.subTest(terminal=terminal):
                with self.assertRaises(lane.LaneCheckFailed) as caught:
                    governed(FakeWriteTools(terminal=terminal))
                self.assertEqual(caught.exception.label, "apply_verified")
                self.assertEqual(caught.exception.detail["task_state"], terminal)

    def test_proposal_without_the_dispatch_fact_is_refused_before_approval(self):
        # Cursor r2 F-697-3 (ii): a missing provider_dispatch_occurred is not "no dispatch".
        for plan_tool in ("create_home_assistant_restart_plan", "create_dashboard_update_plan"):
            with self.subTest(plan_tool=plan_tool):
                tools = FakeWriteTools()

                async def without_fact(core_runtime, name, arguments):
                    reply = await tools(core_runtime, name, arguments)
                    data = reply["data"]
                    data.pop("provider_dispatch_occurred", None)
                    (data.get("dry_run_results") or {}).pop("provider_dispatch_occurred", None)
                    return reply

                with self.assertRaises(lane.LaneCheckFailed) as caught:
                    governed(without_fact, plan_tool, apply=False)
                self.assertEqual(caught.exception.label, plan_tool + "_proposal_only")
                self.assertIsNone(caught.exception.detail["provider_dispatch_occurred"])
                self.assertEqual([name for name, _ in tools.calls], [plan_tool])

    def test_only_the_harness_reaches_the_restart_apply_and_only_last(self):
        # HAMCP-732: the restart takes the disposable Core away, so its one caller
        # is the harness's last phase; the coverage lane itself never applies it.
        harness = ast.parse((ROOT / "scripts/real_ha_contract_tests.py").read_text())
        functions = {node.name: node for node in harness.body
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

        def callers(tree_functions, called):
            return [name for name, node in tree_functions.items()
                    for item in ast.walk(node) if isinstance(item, ast.Call)
                    and isinstance(item.func, ast.Name) and item.func.id == called]

        self.assertIn("_run_core_2026_9_child_contract", callers(functions, "run_coverage"))
        self.assertEqual(callers(functions, "run_restart_apply"),
                         ["_run_governed_core_restart_contract"])
        self.assertEqual(callers(functions, "_run_governed_core_restart_contract"),
                         ["run_contracts"])
        # After the try whose ``finally`` cleans the fixtures up, and only the
        # failure report follows it.
        body = functions["run_contracts"].body
        cleanup, restart, report = body[-3:]
        self.assertIsInstance(cleanup, ast.Try)
        self.assertIn("_cleanup_configuration_resources", ast.unparse(cleanup.finalbody))
        self.assertIn("_run_governed_core_restart_contract", ast.unparse(restart))
        self.assertEqual(ast.unparse(restart.test),
                         "failure is None and _core_test_authority(EXPECTED_HA_VERSION)")
        self.assertEqual(ast.unparse(report.test), "failure is not None")
        coverage = ast.parse((ROOT / "scripts/core_tool_coverage_lane.py").read_text())
        self.assertEqual(callers({node.name: node for node in ast.walk(coverage)
                                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))},
                                 "run_restart_apply"), [])
        for path in ROOT.joinpath("scripts").glob("*.py"):
            if path.name not in ("core_tool_coverage_lane.py", "real_ha_contract_tests.py"):
                self.assertNotIn("run_restart_apply", path.read_text(), path.name)


class FakeSupervised:
    """A Core runtime whose supervisor runs until it is cancelled (or ends)."""

    def __init__(self, *, ends=False):
        self.ends = ends
        self.started = 0
        self.running = False

    async def supervise(self):
        self.started += 1
        self.running = True
        try:
            if not self.ends:
                await asyncio.Event().wait()
        finally:
            self.running = False


class FakeCoreAuthority:
    """The Core runtime as the composition uses it: values and one listener."""

    def __init__(self):
        self.listeners = []

    def health_snapshot(self):
        return {"observed_core_version": "2026.12.0", "current_generation": 4,
                "identity_agreement": True}

    def register_reconciliation_listener(self, listener):
        self.listeners.append(listener)


class LaneComposition(unittest.TestCase):
    """The real composition; the other cases here replace ``governance_runtime``.

    The lane itself runs in CI only, so a parameter that
    ``GovernanceRuntime.configure`` loses must fail here first.
    """

    def test_the_lane_composes_the_real_governance_runtime(self):
        from ha_mcp_engineering import dependency
        from ha_mcp_engineering.configuration import Settings
        from ha_mcp_engineering.governance.runtime import GOVERNANCE
        from ha_mcp_engineering.tools import governance as governance_tools
        from ha_mcp_engineering.version import SERVER_VERSION

        core_runtime = FakeCoreAuthority()
        shared_index = dependency.DEPENDENCY_ANALYSIS
        with tempfile.TemporaryDirectory() as directory:
            configured = Settings(
                ha_url="http://127.0.0.1:1",
                ha_token="lane-token",
                access_secret="lane-access-secret",
                port=8100,
                audit_path=str(Path(directory) / "elsewhere.jsonl"),
                rate_limit_per_minute=120,
                rate_limit_burst=20,
                destructive_services=frozenset(),
                governance_path=str(Path(directory) / "elsewhere"),
            )
            with lane.governance_runtime(
                configured, core_runtime, Path(directory)
            ) as service:
                self.assertIs(governance_tools.GOVERNANCE.require(), service)
                # The product's own values, not a stand-in: they follow the
                # lane's store, its audit log, its index and its Core.
                self.assertIsNot(dependency.DEPENDENCY_ANALYSIS, shared_index)
                index = dependency.DEPENDENCY_ANALYSIS.require().index
                snapshot = service.lifecycle_gateway.runtime_snapshot()
                self.assertEqual(
                    {
                        "server_version": SERVER_VERSION,
                        "governance_storage_status": "healthy",
                        "governance_plan_count": 0,
                        "audit_storage_status": "healthy",
                        "audit_write_failures": 0,
                        "dependency_index_state": "unbuilt",
                        "core_version": "2026.12.0",
                        "core_generation": 4,
                    },
                    {key: snapshot[key] for key in (
                        "server_version", "governance_storage_status",
                        "governance_plan_count", "audit_storage_status",
                        "audit_write_failures", "dependency_index_state",
                        "core_version", "core_generation",
                    )},
                )
                # A lost Core drops the lane's index, as it does the product's.
                built = asyncio.run(self.built_state(index))
                self.assertEqual("valid", built)
                for listener in core_runtime.listeners:
                    listener()
                self.assertEqual("invalidated", lane.index_state())
                self.assertEqual(
                    "invalidated",
                    service.lifecycle_gateway.runtime_snapshot()[
                        "dependency_index_state"],
                )
                provider = service.dashboard_gateway.provider
                self.assertEqual(
                    "GovernedDashboardProvider", type(provider).__name__
                )
                self.assertIs(core_runtime, service.f3_runtime.core_runtime)
                self.assertTrue((Path(directory) / "governance").is_dir())
                self.assertFalse((Path(directory) / "elsewhere").exists())
        self.assertIs(governance_tools.GOVERNANCE, GOVERNANCE)
        self.assertIs(dependency.DEPENDENCY_ANALYSIS, shared_index)

    @staticmethod
    async def built_state(index):
        """Build over a synthetic home; the lane builds over its disposable Core."""
        from tests.hamcp209_fixtures import (
            SyntheticHomeAssistant, SyntheticRest, SyntheticWebSocket)

        home = SyntheticHomeAssistant([])
        index.provider.rest_client = SyntheticRest(home)
        index.provider.websocket_client = SyntheticWebSocket(home)
        index.build_scope = None
        return await lane.built_index_state()


class RecoveryPass(unittest.IsolatedAsyncioTestCase):
    """The real pass; the other cases here replace it."""

    async def test_it_runs_all_three_steps_of_a_production_sweep_in_order(self):
        for trigger in ("startup", "periodic"):
            with self.subTest(trigger):
                ran = []

                def step(name):
                    # Noted in the body: a call that nobody awaits does not run.
                    async def run(*args, **kwargs):
                        ran.append(getattr(mock_call, name)(*args, **kwargs))

                    return run

                service = SimpleNamespace(
                    f3_runtime=SimpleNamespace(recover_once=step("recover_once")),
                    reconcile_execution_tasks=step("reconcile_execution_tasks"),
                    reconcile_operational_plans=step("reconcile_operational_plans"),
                )
                await lane.recovery_pass(service, trigger)
                self.assertEqual(
                    [
                        mock_call.recover_once(trigger),
                        mock_call.reconcile_execution_tasks(trigger=trigger),
                        mock_call.reconcile_operational_plans(trigger=trigger),
                    ],
                    ran,
                )


class RestartApply(unittest.TestCase):
    """HAMCP-732: the restart phase's own checks, without a Core."""

    def apply(self, *, terminal="succeeded_verified", dispatches=(1,), locks=(),
              ends=False, built="valid", dropped="invalidated"):
        self.tools = FakeWriteTools(terminal=terminal)
        self.core = FakeSupervised(ends=ends)
        self.lines = []
        self.order = []
        service = FakeService()
        service.f3_runtime = SimpleNamespace(
            children=SimpleNamespace(list=lambda: tuple(
                SimpleNamespace(dispatch_count=count) for count in dispatches)),
            locks=SimpleNamespace(records=lambda: tuple(locks)))

        async def tools(core_runtime, name, arguments):
            self.assertIs(core_runtime, self.core)
            await asyncio.sleep(0)
            self.order.append((name, self.core.running))
            return await self.tools(core_runtime, name, arguments)

        @contextmanager
        def governance(configured, core_runtime, directory):
            yield service

        async def recovery(target, trigger):
            self.assertIs(target, service)
            self.order.append((trigger, None))

        async def built_index():
            self.order.append(("index", self.core.running))
            return built

        async def main():
            try:
                return await lane.run_restart_apply(None, self.core, self.lines.append)
            finally:
                self.left_running = self.core.running
                self.left_tasks = len(asyncio.all_tasks()) - 1

        with patch.object(lane, "call_tool", tools), \
                patch.object(lane, "governance_runtime", governance), \
                patch.object(lane, "built_index_state", built_index), \
                patch.object(lane, "index_state", lambda: dropped), \
                patch.object(lane, "recovery_pass", recovery):
            return asyncio.run(main())

    def refused(self, label, **kwargs):
        with self.assertRaises(lane.LaneCheckFailed) as caught:
            self.apply(**kwargs)
        self.assertEqual(caught.exception.label, label)
        # The failed check prints its own label, and nothing claims a pass.
        self.assertEqual(self.lines, [lane.failure_line(caught.exception)])
        self.assertFalse(self.left_running)
        self.assertEqual(self.left_tasks, 0)
        return caught.exception

    def test_one_restart_is_applied_under_the_running_supervisor(self):
        result = self.apply()
        self.assertEqual(self.tools.applied(), ["create_home_assistant_restart_plan"])
        self.assertEqual(self.order[0], ("startup", None))
        self.assertEqual([name for name, running in self.order if not running],
                         ["startup", "index"], self.order)
        self.assertEqual(self.core.started, 1)
        self.assertEqual(result, {"registered_tool_restart": "PASS", "results": [{
            "tool": "create_home_assistant_restart_plan", "planned": True,
            "approved": True, "applied": True, "task_state": "succeeded_verified",
            "dispatch_count": 1, "lock_count": 0}]})
        self.assertEqual(self.lines, ["Core tool coverage restart: "
                                      + json.dumps(result, sort_keys=True)])
        self.assertFalse(self.left_running)
        self.assertEqual(self.left_tasks, 0)

    def test_the_restart_waits_under_its_own_deadline(self):
        seen = []
        real = lane._apply_until_terminal

        async def until_terminal(core_runtime, service, plan, deadline_seconds):
            seen.append(deadline_seconds)
            return await real(core_runtime, service, plan, deadline_seconds)

        with patch.object(lane, "_apply_until_terminal", until_terminal):
            self.apply()
        self.assertEqual(seen, [lane.APPLY_DEADLINE_SECONDS["restart"]])

    def test_a_restart_that_does_not_verify_fails(self):
        for terminal in sorted(lane.TERMINAL_TASK_STATES - {"succeeded_verified"}):
            with self.subTest(terminal=terminal):
                self.refused("apply_verified", terminal=terminal)

    def test_anything_but_one_dispatch_fails(self):
        for dispatches in ((), (0,), (2,), (1, 1), (1, 0)):
            with self.subTest(dispatches=dispatches):
                failure = self.refused("restart_dispatched_once", dispatches=dispatches)
                self.assertEqual(failure.detail, {"dispatches": list(dispatches)})

    def test_a_held_lock_fails(self):
        failure = self.refused("restart_holds_no_lock", locks=("held",))
        self.assertEqual(failure.detail, {"lock_count": 1})

    def test_the_index_is_built_before_the_plan_and_dropped_by_the_outage(self):
        # HAMCP-961: without a built index the restart would prove nothing.
        self.apply()
        self.assertEqual([name for name, _running in self.order[:3]],
                         ["startup", "index", "create_home_assistant_restart_plan"])
        failure = self.refused("restart_index_built", built="unbuilt")
        self.assertEqual(failure.detail, {"state": "unbuilt"})
        self.assertEqual(self.tools.applied(), [])
        failure = self.refused("restart_dropped_the_index", dropped="valid")
        self.assertEqual(failure.detail, {"state": "valid"})

    def test_a_supervisor_that_ended_fails(self):
        self.refused("core_supervisor_running", ends=True)


class RestartPhase(unittest.TestCase):
    """The harness runs the restart after a clean run only, and reports it."""

    def run_contracts(self, *, restart=None, earlier=None, authority=True):
        import real_ha_contract_tests as harness

        self.phases = []

        def step(name, error=None, value=None):
            async def run(*_args, **_kwargs):
                self.phases.append(name)
                if error is not None:
                    raise error
                return value
            return run

        rest = SimpleNamespace(settings=None, request=self.request)
        websocket = SimpleNamespace(command=self.command)
        gateway = SimpleNamespace(read=step("read"), validate_all=step("validate"))
        trace = SimpleNamespace(headers=[SimpleNamespace(run_id="r", started_at="t")])
        replaced = {
            "TOKEN_PATH": None,
            "bootstrap_disposable_admin": step("bootstrap", value="synthetic"),
            "settings": lambda token: None,
            "HomeAssistantRestClient": lambda configured: rest,
            "HomeAssistantWebSocketClient": lambda configured: websocket,
            "ConfigurationResourceGateway": lambda *args: gateway,
            "AutomationGateway": lambda *args: None,
            "_assert_strict_configuration_check": lambda value: None,
            "_device_contract_phase": lambda version: harness.CHILD_CONTRACT_PHASE,
            "harness_request": step("harness_request"),
            "fetch_normalized_trace_list": step("trace", value=trace),
            "_core_test_authority": lambda version: authority,
            "EXPECTED_HA_VERSION": "2026.12.0",
            "_run_governed_core_restart_contract": step("restart", restart),
            "_cleanup_configuration_resources": step("cleanup"),
            "_run_core_2026_9_child_contract": step("child", earlier),
        }
        for name in ("wait_for_runtime_ready", "_assert_http_configuration_contract",
                     "_run_governed_configuration_contract",
                     "_run_governed_helper_state_contract",
                     "_run_legacy_automation_compatibility_contract",
                     "_run_f2_policy_acceptance_contract", "_run_direct_update_contract"):
            replaced[name] = step(name)

        async def no_wait(_seconds):
            return None

        with patch.multiple(harness, **replaced), \
                patch.object(harness.asyncio, "sleep", no_wait):
            asyncio.run(harness.run_contracts())

    async def request(self, _method, path, *_args, **_kwargs):
        return {"version": "2026.12.0"} if str(path).endswith("/config") else []

    async def command(self, message):
        if message["type"] == "get_services":
            return {"synthetic": {}}
        return {"trace": {}, "config": {}} if message["type"] == "trace/get" else []

    def test_the_restart_runs_once_after_the_cleanup(self):
        self.run_contracts()
        self.assertEqual(self.phases.count("restart"), 1)
        self.assertEqual(self.phases[-2:], ["cleanup", "restart"])

    def test_a_failed_restart_names_its_phase(self):
        error = lane.LaneCheckFailed("apply_verified")
        with self.assertRaises(lane.LaneCheckFailed) as caught:
            self.run_contracts(restart=error)
        self.assertIs(caught.exception, error)
        self.assertEqual(caught.exception.contract_phase, "governed_core_restart")

    def test_no_restart_after_an_earlier_failure(self):
        with self.assertRaises(RuntimeError) as caught:
            self.run_contracts(earlier=RuntimeError("synthetic"))
        self.assertNotIn("restart", self.phases)
        self.assertNotEqual(caught.exception.contract_phase, "governed_core_restart")

    def test_no_restart_on_a_core_without_lane_authority(self):
        self.run_contracts(authority=False)
        self.assertNotIn("restart", self.phases)

    def test_the_phase_retires_its_own_core_runtime_pass_or_fail(self):
        import core_registry_contract_lane as registry
        import real_ha_contract_tests as harness

        for error in (None, lane.LaneCheckFailed("apply_verified")):
            with self.subTest(error=error):
                calls = []

                class Core:
                    _connection_monitor_task = None

                    def request_reconciliation(self, **kwargs):
                        calls.append(("retired", kwargs))
                        self.lost.set()

                async def configure(runtime, configured, *, cache_path, **_kwargs):
                    async def monitor():
                        await runtime.lost.wait()
                        calls.append("monitor ended")

                    runtime.lost = asyncio.Event()
                    runtime._connection_monitor_task = asyncio.create_task(monitor())
                    calls.append(("configured", configured))

                async def restart(configured, runtime):
                    calls.append(("restart", configured))
                    if error is not None:
                        raise error

                with patch.multiple(harness, CoreRuntime=Core, settings=lambda token: token), \
                        patch.object(registry, "configure_with_test_authority", configure), \
                        patch.object(lane, "run_restart_apply", restart):
                    phase = harness._run_governed_core_restart_contract("synthetic")
                    if error is None:
                        asyncio.run(phase)
                    else:
                        with self.assertRaises(lane.LaneCheckFailed) as caught:
                            asyncio.run(phase)
                        self.assertIs(caught.exception, error)
                self.assertEqual(calls, [
                    ("configured", "synthetic"), ("restart", "synthetic"),
                    ("retired", {"connection_changed": True}), "monitor ended",
                ])


if __name__ == "__main__":
    unittest.main()
