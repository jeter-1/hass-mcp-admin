"""HAMCP-446: the summary view of the three trace gets (2.12.0, PR A).

Offline and synthetic: the inputs are the ``tests/support/hamcp446_full_view``
cases (``zz_synthetic`` names, ``hamcp162_synthetic`` needles) and the
``test_hamcp225_trace_snapshots`` fakes. Core shapes are cited at Home
Assistant 2026.11.3 in ``trace_path_summary``'s docstring.

Covered: the full view is the 2.11.0 body byte for byte (C1); the summary's
class table, bounds and counters; signed summary cursors and their refusals
(C-3, C-4); ``include_path`` (C-5); list-row trigger screening (C-8); the
non-reflecting script inputs; audit carries no cursor material; and the
summary never shows an identity the screen withheld.
"""

from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "hass_mcp_engineering_beta").is_dir())
for _entry in (str(ROOT), str(ROOT / "hass_mcp_engineering_beta")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import tests.hamcp162_synthetic as h  # noqa: E402
import tests.support.hamcp446_full_view as fv  # noqa: E402
import tests.test_hamcp225_trace_snapshots as a  # noqa: E402

from ha_mcp_engineering import script_traces, trace_path_summary as tps  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.routing import _trace_snapshot_audit_parameters  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import script_traces as script_tool  # noqa: E402
from ha_mcp_engineering.trace_normalization import (  # noqa: E402
    fetch_normalized_trace_list, sanitize_trace_detail,
)
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402


GOLDENS = json.loads(fv.GOLDENS.read_text(encoding="utf-8"))
PASSWORD = h.needle("hamcp446_full_password")
PEM = h.needle("hamcp446_full_pem")


def many_steps(paths: int, entries: int = 6) -> dict:
    """A trace whose summary needs several 40,000-byte pages."""

    trace = {"trigger/0": [fv.element("trigger/0", 0, changed_variables=fv.trigger_variables())]}
    for n in range(paths):
        trace[f"action/{n}"] = [fv.element(f"action/{n}", 10 + n, result={
            "params": {"domain": "light", "service": "turn_on", "service_data": {},
                       "target": {"entity_id": [fv.LAMP]}}, "running_script": False})
            for _ in range(entries)]
    return trace


def summary_of(steps, **run):
    return tps.summarize(steps=list(steps.items()), run={"run_id": "zz_synthetic_run", **run},
                         trigger_text=None, partial=False)


def step(summary, path):
    return [row for row in summary["steps"] if row.get("path") == path]


def native(detail, **view):
    return fv.render_native(detail, view)


# ---------------------------------------------------------------------------
# C1: the full view and the lists keep every 2.11.0 byte
# ---------------------------------------------------------------------------


class FullViewIdentityTests(unittest.TestCase):
    def test_goldens_come_from_the_2_11_0_tip(self):
        self.assertEqual(GOLDENS["provenance"]["source_commit"], fv.SOURCE_COMMIT)
        self.assertEqual(GOLDENS["provenance"]["release"], "2.11.0 (2.4.2-beta.15)")

    def test_full_view_and_snapshot_lists_are_byte_identical(self):
        renders = asyncio.run(fv.render_all({"view": "full"}))
        golden = GOLDENS["renders"]
        for name in ("get_automation_trace", "trace_snapshots", "script_get_trace"):
            with self.subTest(render=name):
                self.assertEqual(renders[name], golden[name])

    def test_list_rows_gain_exactly_trigger_and_not_triggered(self):
        text = fv.normalize(asyncio.run(fv.render_native_list(list(fv.automation_cases().values()))))
        data = json.loads(text)
        flags = []
        for row in data["data"]["traces"]:
            self.assertEqual(list(row)[-2:], ["trigger", "not_triggered"])
            self.assertEqual(row.pop("trigger"), f"state of {fv.LAMP}")
            flags.append(row.pop("not_triggered"))
        self.assertEqual(flags.count(True), 1)
        # HAMCP-592 B5 adds the paging keys around the 2.11.0 ones; with no
        # paging input they describe one whole page, and the rest is unchanged.
        paging = {key: data["data"].pop(key) for key in (
            "automation_id", "total_available", "offset", "order", "has_more")}
        self.assertEqual(paging, {"automation_id": None, "total_available": len(data["data"]["traces"]),
                                  "offset": 0, "order": "newest", "has_more": False})
        # HAMCP-647b adds one label to the retention block; nothing else moves.
        self.assertEqual(data["data"]["retention"].pop("ring_size_basis"), "assumed_default")
        stripped = json.dumps(data, indent=2, default=str)
        self.assertEqual(hashlib.sha256(stripped.encode()).hexdigest(),
                         GOLDENS["renders"]["list_automation_traces"]["sha256"])

    def test_the_default_view_is_the_summary(self):
        for name, detail in fv.automation_cases().items():
            with self.subTest(case=name):
                envelope = json.loads(asyncio.run(native(detail)))
                self.assertEqual(envelope["data"]["view"], "summary")
                self.assertNotIn("trace", envelope["data"])
                self.assertNotEqual(fv._record(fv.normalize(json.dumps(envelope))),
                                    GOLDENS["renders"]["get_automation_trace"][name])


# ---------------------------------------------------------------------------
# The class table and its bounds (pure projection of a sanitized trace)
# ---------------------------------------------------------------------------


class ClassTableTests(unittest.TestCase):
    def test_kind_of_core_paths(self):
        # helpers/script.py and helpers/condition/tracing.py path forms.
        table = {
            "trigger/0": "trigger", "trigger": "trigger", "condition/0": "condition",
            "condition/0/entity_id/0": "condition", "action/0": "action", "sequence/0": "action",
            "action/1/choose/0/conditions/0": "condition", "action/1/default/0": "action",
            "action/2/repeat/while/0": "condition", "action/2/repeat/until/1": "condition",
            "action/3/if/condition/0": "condition", "action/3/then/0": "action",
            "action/4/conditions/0": "condition", "zz_unknown/0": "unknown",
        }
        self.assertEqual({path: tps.kind_of(path) for path in table}, table)

    def test_choose_default_projection_keeps_structure_and_drops_values(self):
        case = fv.automation_cases()["choose_default_complete"]
        summary = tps.summarize_detail(case, id_key="automation_id", item_id=fv.AUTOMATION,
                                       run_id=case["run_id"], partial=False)
        self.assertEqual(summary["trigger"], {"path": "trigger/0", "idx": "0", "id": "0", "alias": None,
                                              "description": f"state of {fv.LAMP}"})
        self.assertEqual([(b["path"], b["kind"], b["choice"]) for b in summary["branches"]],
                         [("action/1", "choose", "default")])
        self.assertEqual(step(summary, "action/0")[0]["service"], "light.turn_on")
        self.assertEqual(step(summary, "action/0")[0]["changed_variable_names"], ["context"])
        self.assertEqual(step(summary, "action/1/default/0")[0]["delay"], {"seconds": 5.0, "done": True})
        self.assertIs(step(summary, "action/1/choose/0/conditions/0")[0]["result"], False)
        self.assertEqual(summary["run"]["duration_ms"], 5_100)
        self.assertEqual(step(summary, "action/1")[0]["offset_ms"], 40)
        text = json.dumps(summary)
        for withheld in (fv.CONTEXT["id"], "wanted_state", "service_data", "zz synthetic automation",
                         "running_script"):
            self.assertNotIn(withheld, text)
        self.assertEqual({k: v for k, v in summary["integrity"].items() if k not in ("elements",
                          "elements_shown")}, {"unknown_result_keys": 0, "unknown_element_keys": 0,
                         "unknown_kinds": 0, "rejected_values": 0, "truncated_strings": 0,
                         "partial": False})

    def test_if_branch_and_wait_stop_rows(self):
        summary = summary_of({
            "action/0": [fv.element("action/0", 1, result={"choice": "then"})],
            "action/0/then/0": [fv.element("action/0/then/0", 2, result={
                "wait": {"remaining": None}, "timeout": False})],
            "action/1": [fv.element("action/1", 3, result={"wait": {"remaining": None}})],
            "action/2": [fv.element("action/2", 4, result={"stop": "zz synthetic stop text",
                                                            "error": True})],
        })
        self.assertEqual([(b["path"], b["kind"], b["choice"]) for b in summary["branches"]],
                         [("action/0", "if", "then")])
        self.assertEqual(step(summary, "action/0/then/0")[0]["wait"], {"timeout": False})
        # C-7a: a wait without a timeout key is not marked.
        self.assertEqual(step(summary, "action/1")[0]["wait"], {"timeout": None})
        self.assertEqual(step(summary, "action/2")[0]["stop"], {"error": True})
        self.assertNotIn("zz synthetic stop text", json.dumps(summary))

    def test_not_triggered_reason_is_a_closed_set(self):
        # C-7b: helpers/trigger/models.py {"reason", "data"}; data is full view only.
        for reason, shown in [*((r, r) for r in sorted(tps.NOT_TRIGGERED_REASONS)),
                              ("zz_synthetic_other", "unrecognized"), (7, "unrecognized")]:
            with self.subTest(reason=reason):
                summary = summary_of({"trigger/0": [fv.element("trigger/0", 0, result={
                    "reason": reason, "data": {"value": "zz_synthetic_reading"}})]})
                self.assertEqual(step(summary, "trigger/0")[0]["not_triggered_reason"], shown)
                self.assertNotIn("zz_synthetic_reading", json.dumps(summary))
        self.assertEqual(len(tps.NOT_TRIGGERED_REASONS), 5)

    def test_unknown_keys_kinds_and_bad_values_are_counted_never_named(self):
        summary = summary_of({
            "action/0": [{**fv.element("action/0", 1, result={"choice": "zz_bogus",
                                                               "zz_synthetic_result_key": 1}),
                          "zz_synthetic_element_key": 2}],
            "zz_unknown/0": [fv.element("zz_unknown/0", 2), fv.element("zz_unknown/0", 3)],
            "action/1": [fv.element("action/1", 4, error="e" * 600)],
            "action/2": ["zz_not_a_dict"],
        })
        counts = summary["integrity"]
        self.assertEqual((counts["unknown_result_keys"], counts["unknown_element_keys"],
                          counts["unknown_kinds"], counts["truncated_strings"]), (1, 1, 2, 1))
        self.assertEqual(counts["rejected_values"], 2)  # the bogus choice and the non-dict element
        self.assertEqual(len(step(summary, "action/1")[0]["error"]), tps.ERROR_CHARS)
        self.assertNotIn("zz_synthetic_result_key", json.dumps(summary))
        self.assertNotIn("zz_synthetic_element_key", json.dumps(summary))

    def test_repeated_paths_collapse_and_mark_core_cap(self):
        # helpers/script.py ACTION_TRACE_NODE_MAX_LEN 20: Core kept only the newest 20.
        summary = summary_of({"action/0": [fv.element("action/0", n) for n in range(20)]})
        rows = step(summary, "action/0")
        self.assertEqual([row.get("entry") for row in rows], [0, 1, 2, None, 17, 18, 19])
        self.assertEqual(rows[3]["collapsed"], 14)
        self.assertTrue(all(row["capped"] for row in rows if "entry" in row))
        self.assertEqual((summary["integrity"]["elements"], summary["integrity"]["elements_shown"]), (20, 6))
        few = step(summary_of({"action/0": [fv.element("action/0", n) for n in range(3)]}), "action/0")
        self.assertEqual([(row["entry"], row["n"], row["capped"]) for row in few],
                         [(0, 3, False), (1, 3, False), (2, 3, False)])

    def test_changed_variable_names_are_bounded(self):
        names = {f"zz_v{n}": "zz_synthetic_value" for n in range(12)}
        row = step(summary_of({"action/0": [fv.element("action/0", 1, changed_variables=names)]}),
                   "action/0")[0]
        self.assertEqual(len(row["changed_variable_names"]), tps.MAX_VARIABLE_NAMES)
        self.assertEqual(row["changed_variable_count"], 12)
        self.assertNotIn("zz_synthetic_value", json.dumps(row))

    def test_path_digest_bounds_choices(self):
        trace = {f"action/{n}": [fv.element(f"action/{n}", n, result={"choice": 0})] for n in range(12)}
        digest = tps.path_digest(summary_of(trace, script_execution="finished", last_step="action/11"))
        self.assertEqual(len(digest["choices"]), tps.MAX_PATH_CHOICES)
        self.assertEqual(digest["choices_total"], 12)
        self.assertEqual((digest["script_execution"], digest["last_step"]), ("finished", "action/11"))


# ---------------------------------------------------------------------------
# get_automation_trace: summary view, signed pages, refusals
# ---------------------------------------------------------------------------


async def native_call(detail, automation_id=fv.AUTOMATION, **arguments):
    """The tool's text for one synthetic Core reply, and the Core requests sent."""

    sent = []

    async def command(payload):
        sent.append(payload)
        return json.loads(json.dumps(detail))
    with ExitStack() as stack:
        fv._request(stack)
        stack.enter_context(patch.object(compatibility, "ws_command", command))
        stack.enter_context(patch.object(compatibility, "ACCESS_SECRET", fv.ACCESS_SECRET))
        stack.enter_context(patch.object(compatibility, "HA_TOKEN", fv.HA_TOKEN))
        text = await compatibility.get_automation_trace(automation_id, detail["run_id"], **arguments)
    return text, sent


def refusal(envelope):
    """A refused envelope as (code, details); the tool wrapper renders errors."""

    return SimpleNamespace(code=ErrorCode(envelope["error_code"]), details=envelope["details"])


class NativeSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, detail, automation_id=fv.AUTOMATION, **arguments):
        text, sent = await native_call(detail, automation_id, **arguments)
        envelope = json.loads(text)
        self.assertTrue(envelope["success"], envelope.get("details"))
        return envelope, text, sent

    async def refused(self, detail, **arguments):
        text, sent = await native_call(detail, **arguments)
        envelope = json.loads(text)
        self.assertFalse(envelope["success"])
        return refusal(envelope), sent

    async def test_partial_trace_withholds_needles_in_the_summary(self):
        envelope, text, _ = await self.call(fv.automation_cases()["sanitized_partial"])
        for needle in (PASSWORD, PEM, "z" * 3_000):
            self.assertNotIn(needle, text)
        self.assertTrue(envelope["data"]["integrity"]["partial"])
        self.assertEqual(envelope["metadata"]["completeness"], "partial")
        self.assertEqual(len(envelope["warnings"]), 1)

    async def test_summary_identity_is_screened_never_the_raw_argument(self):
        # Regression: the summary once echoed the automation_id argument.
        detail = {**fv.automation_cases()["choose_default_complete"], "item_id": fv.ACCESS_SECRET,
                  "run_id": fv.HA_TOKEN}
        for view in ("summary", "full"):
            with self.subTest(view=view):
                _, text, _ = await self.call(detail, automation_id=fv.ACCESS_SECRET, view=view)
                self.assertNotIn(fv.ACCESS_SECRET, text)
                self.assertNotIn(fv.HA_TOKEN, text)

    async def test_invalid_view_or_full_cursor_is_refused_before_core(self):
        detail = fv.automation_cases()["choose_default_complete"]
        for arguments, field in [({"view": "Full"}, "view"), ({"view": None}, "view"),
                                 ({"view": ["full"]}, "view"), ({"view": "full", "cursor": "x"}, "cursor")]:
            with self.subTest(arguments=arguments):
                error, sent = await self.refused(detail, **arguments)
                self.assertEqual(error.code, ErrorCode.VALIDATION_FAILURE)
                self.assertEqual(error.details["field"], field)
                self.assertEqual(sent, [])

    async def test_long_summary_pages_within_the_bound_and_rejoins_exactly(self):
        detail = fv.automation_detail("zz_synthetic_run_many", many_steps(70))
        expected = tps.summarize_detail(sanitize_trace_detail(detail, known_secrets=(
            fv.ACCESS_SECRET, fv.HA_TOKEN)).value, id_key="automation_id", item_id=fv.AUTOMATION,
            run_id=detail["run_id"], partial=False)
        pages, cursor = [], ""
        while True:
            envelope, _, _ = await self.call(detail, cursor=cursor)
            data = envelope["data"]
            self.assertLessEqual(len(json.dumps(data)), tps.PAGE_BYTES)
            pages.append(data)
            cursor = data["integrity"]["next_cursor"]
            if cursor is None:
                break
        self.assertGreater(len(pages), 1)
        self.assertEqual([p["integrity"]["page"] for p in pages],
                         [{"index": i, "count": len(pages)} for i in range(len(pages))])
        self.assertEqual([row for p in pages for row in p["steps"]], expected["steps"])
        self.assertEqual([row for p in pages for row in p["branches"]], expected["branches"])
        self.assertTrue(all(p["run"] == pages[0]["run"] and p["trigger"] == pages[0]["trigger"]
                            for p in pages))

    async def test_cursor_refusals(self):
        detail = fv.automation_detail("zz_synthetic_run_many", many_steps(70))
        first, _, _ = await self.call(detail)
        cursor = first["data"]["integrity"]["next_cursor"]
        with self.subTest(case="stale: the run changed between pages"):
            changed = copy.deepcopy(detail)
            changed["trace"]["action/0"][0]["timestamp"] = fv.at(9)
            error, _ = await self.refused(changed, cursor=cursor)
            self.assertEqual(error.code, ErrorCode.STALE_CURSOR)
        with self.subTest(case="another run"):
            other = {**detail, "run_id": "zz_synthetic_run_other"}
            error, sent = await self.refused(other, cursor=cursor)
            self.assertEqual((error.code, error.details["reason"]), (ErrorCode.INVALID_CURSOR, "query_mismatch"))
            self.assertEqual(sent, [])
        with self.subTest(case="tampered"):
            error, sent = await self.refused(detail, cursor=cursor[:-2] + ("AA" if cursor[-2:] != "AA" else "BB"))
            self.assertEqual(error.code, ErrorCode.INVALID_CURSOR)
            self.assertEqual(sent, [])
        with self.subTest(case="the script tool's cursor"):
            error, _ = await self.refused(detail, cursor=script_traces.GET_SCRIPT_TRACE_CURSORS.encode(
                {"v": 1, "q": "x", "o": 1, "s": "x"}))
            self.assertEqual(error.code, ErrorCode.INVALID_CURSOR)


# ---------------------------------------------------------------------------
# get_script_trace: summary at the service, non-reflecting tool inputs
# ---------------------------------------------------------------------------


class ScriptSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        fv._request(stack)
        self.addCleanup(stack.close)

    def service(self, detail, sent):
        class Client:
            async def command(self, payload):
                sent.append(payload)
                return json.loads(json.dumps(detail))
        return script_traces.ScriptTraceService(Client(), fv._Runtime(),
                                                known_secrets=(fv.ACCESS_SECRET, fv.HA_TOKEN))

    async def test_summary_shows_child_and_no_trigger(self):
        detail = fv.script_cases()["child_and_delay"]
        sent = []
        value = await self.service(detail, sent).get_trace(fv.SCRIPT, detail["run_id"], "summary")
        self.assertEqual(value["view"], "summary")
        self.assertNotIn("trigger", value)
        self.assertEqual(step(value, "sequence/0")[0]["child"],
                         {"domain": "script", "item_id": "zz_synthetic_child"})
        self.assertEqual(step(value, "sequence/1")[0]["delay"], {"seconds": 1.0, "done": True})
        self.assertEqual(value["run"]["script_id"], fv.SCRIPT)
        self.assertNotIn("zz synthetic script", json.dumps(value))
        self.assertEqual(len(sent), 1)

    async def test_partial_script_summary_withholds_the_secret(self):
        detail = fv.script_cases()["sanitized_partial"]
        value = await self.service(detail, []).get_trace(fv.SCRIPT, detail["run_id"], "summary")
        self.assertNotIn(fv.ACCESS_SECRET, json.dumps(value))
        self.assertEqual(value["completeness"], "partial")
        self.assertTrue(value["integrity"]["partial"])

    async def test_bad_view_or_cursor_never_reaches_core(self):
        detail = fv.script_cases()["child_and_delay"]
        for view, cursor in [("FULL", ""), (None, ""), ("full", "x"), ("summary", 5)]:
            with self.subTest(view=view, cursor=cursor):
                sent = []
                with self.assertRaises(script_traces.ScriptTraceError):
                    await self.service(detail, sent).get_trace(fv.SCRIPT, detail["run_id"], view, cursor)
                self.assertEqual(sent, [])
        sent = []
        with self.assertRaises(GovernanceError) as raised:
            await self.service(detail, sent).get_trace(fv.SCRIPT, detail["run_id"], "summary", "zz-garbage")
        self.assertEqual(raised.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(sent, [])

    async def test_tool_refuses_without_reflecting_the_value(self):
        tool = script_tool.registered_get_tool()
        self.assertEqual(set(tool.parameters["properties"]), {"script_id", "run_id", "view", "cursor"})
        needle = h.needle("hamcp446_script_view")
        base = {"script_id": fv.SCRIPT, "run_id": "zz_synthetic_script_run"}
        cases = [{"view": needle}, {"view": "full", "cursor": "x"}, {"cursor": 5},
                 {"cursor": "a" * 2_049}, {"zz_extra": needle}]
        reached = []

        def require():
            # The tool wrapper renders any error, so record the reach itself.
            reached.append(True)
            raise RuntimeError("zz synthetic: the service was reached")
        with patch.object(script_tool, "SCRIPT_TRACES", SimpleNamespace(require=require)):
            for extra in cases:
                with self.subTest(extra=list(extra)):
                    text = await tool.run({**base, **extra})
                    rendered = json.loads(text)
                    self.assertFalse(rendered["success"])
                    self.assertEqual(rendered["details"]["reason"], "invalid_arguments")
                    self.assertNotIn(needle, text)
                    self.assertEqual(reached, [])
        # The list tool keeps its closed input set.
        listing = script_tool.registered_list_tool()
        text = await listing.run({"script_id": fv.SCRIPT, "view": "full"})
        self.assertFalse(json.loads(text)["success"])

    async def test_tool_defaults_to_the_summary_and_the_service_to_full(self):
        detail = fv.script_cases()["child_and_delay"]
        service = self.service(detail, [])
        base = {"script_id": fv.SCRIPT, "run_id": detail["run_id"]}
        with patch.object(script_tool, "SCRIPT_TRACES", SimpleNamespace(require=lambda: service)):
            for arguments, view in [(base, "summary"), ({**base, "view": "full"}, "full")]:
                with self.subTest(view=view):
                    text = await script_tool.registered_get_tool().run(arguments)
                    data = json.loads(text)["data"]
                    self.assertEqual("trace" in data, view == "full")
                    self.assertEqual(data.get("view"), "summary" if view == "summary" else None)
        # Only the tool is public; the service's own default keeps the 2.11.0
        # body for direct callers (the hash-pinned PR314 reviewer suite).
        value = await service.get_trace(fv.SCRIPT, detail["run_id"])
        self.assertIn("trace", value)
        self.assertNotIn("view", value)


# ---------------------------------------------------------------------------
# Snapshots: summary pages, cross-view cursors, include_path
# ---------------------------------------------------------------------------


class SnapshotSummaryTests(a.ServiceCase):
    async def capture(self, run_id, trace, **header):
        self.core.add(run_id, **header)
        self.core.details[run_id] = {**a.header(run_id, **header), "config": {"alias": "zz synthetic"},
                                     "context": {"id": "zz_ctx"}, "trace": trace}
        value, _ = await self.service.capture(automation_id="a1", run_id=run_id)
        self.assertEqual(value["runs"][0]["outcome"], "captured")
        return value["runs"][0]["snapshot_id"]

    async def test_default_view_is_a_summary_of_the_held_record(self):
        sid = await self.capture("r1", {
            "trigger/0": [{"path": "trigger/0", "timestamp": "2026-10-26T10:00:00+00:00"}],
            "action/0": [{"path": "action/0", "timestamp": "2026-10-26T10:00:00.5+00:00",
                          "result": {"choice": 1}}],
            "action/0/choose/1/sequence/0": [{"path": "action/0/choose/1/sequence/0",
                                              "changed_variables": {"zz_name": "zz_synthetic_value"}}]})
        value, partial = await self.service.get(snapshot_id=sid)
        self.assertEqual(value["view"], "summary")
        self.assertEqual((value["run"]["source"], value["run"]["snapshot_id"]), ("snapshot", sid))
        self.assertEqual(value["snapshot"]["snapshot_id"], sid)
        self.assertEqual([(b["path"], b["choice"]) for b in value["branches"]], [("action/0", 1)])
        self.assertNotIn("zz_synthetic_value", json.dumps(value))
        self.assertNotIn("config", value)
        self.assertFalse(partial)
        self.assertEqual(self.telemetry.audit_context.get("view"), "summary")

    async def test_a_cursor_opens_only_the_view_and_caller_that_issued_it(self):
        trace = {f"action/{n}": [{"path": f"action/{n}", "timestamp": "2026-10-26T10:00:01+00:00",
                                  "result": {"params": {"domain": "light", "service": "turn_on"}},
                                  "changed_variables": {"zz_text": "w" * 400}}] * 6 for n in range(70)}
        sid = await self.capture("r1", trace)
        summary, _ = await self.service.get(snapshot_id=sid, view="summary")
        full, _ = await self.service.get(snapshot_id=sid, view="full")
        summary_cursor, full_cursor = summary["integrity"]["next_cursor"], full["page"]["next_cursor"]
        self.assertIsNotNone(summary_cursor)
        self.assertIsNotNone(full_cursor)
        self.assertEqual(len(summary_cursor.split(":")), 3)  # C-4: the full cursor's text form
        second, _ = await self.service.get(snapshot_id=sid, view="summary", cursor=summary_cursor)
        self.assertEqual(second["integrity"]["page"]["index"], 1)
        for view, cursor in (("full", summary_cursor), ("summary", full_cursor)):
            with self.subTest(view=view):
                error = await self.refused(self.service.get(snapshot_id=sid, view=view, cursor=cursor))
                self.assertEqual(error.code, ErrorCode.INVALID_CURSOR)
        self.as_caller("callerzz9y8x7")
        error = await self.refused(self.service.get(snapshot_id=sid, view="summary", cursor=summary_cursor))
        self.assertEqual(error.code, ErrorCode.INVALID_CURSOR)

    async def test_invalid_view_is_refused(self):
        sid = await self.capture("r1", {"action/0": [{"path": "action/0"}]})
        for view in ("FULL", None, 1):
            with self.subTest(view=view):
                error = await self.refused(self.service.get(snapshot_id=sid, view=view))
                self.assertEqual(error.code, ErrorCode.INVALID_REQUEST)

    async def three(self):
        ids = []
        for n in range(3):
            ids.append(await self.capture(f"r{n}", {
                "action/0": [{"path": "action/0", "result": {"choice": n}}]}, minute=n))
            self.clock.now += 60
        return ids

    async def test_include_path_adds_each_rows_path_and_nothing_otherwise(self):
        await self.three()
        plain, _ = await self.service.list(automation_id="a1")
        self.assertTrue(all("path" not in row for row in plain["snapshots"]))
        value, partial = await self.service.list(automation_id="a1", include_path=True)
        self.assertFalse(partial)
        self.assertEqual([row["path"] for row in value["snapshots"]],
                         [{"script_execution": "finished", "last_step": "action/0",
                           "choices": [{"path": "action/0", "choice": n}]} for n in (2, 1, 0)])
        self.assertEqual([{k: v for k, v in row.items() if k != "path"} for row in value["snapshots"]],
                         plain["snapshots"])
        self.assertIs(self.telemetry.audit_context["include_path"], True)

    async def test_include_path_clamps_the_page_and_continues(self):
        self.assertEqual(c.PATH_LIST_LIMIT, 20)
        await self.three()
        with patch.object(c, "PATH_LIST_LIMIT", 2):
            first, _ = await self.service.list(automation_id="a1", limit=50, include_path=True)
            self.assertEqual(len(first["snapshots"]), 2)
            rest, _ = await self.service.list(automation_id="a1", limit=50, include_path=True,
                                              cursor=first["next_cursor"])
        self.assertEqual([row["path"]["choices"][0]["choice"] for row in first["snapshots"] + rest["snapshots"]],
                         [2, 1, 0])
        self.assertIsNone(rest["next_cursor"])

    async def test_include_path_trims_to_the_byte_bound_without_losing_a_row(self):
        await self.three()
        whole, _ = await self.service.list(automation_id="a1", include_path=True)
        with patch.object(c, "PAGE_BYTES", len(c.canonical(whole)) - 1):
            first, _ = await self.service.list(automation_id="a1", include_path=True)
            rest, _ = await self.service.list(automation_id="a1", include_path=True,
                                              cursor=first["next_cursor"])
        self.assertEqual(len(first["snapshots"]), 2)
        self.assertEqual(first["snapshots"] + rest["snapshots"], whole["snapshots"])

    async def test_unreadable_record_gives_a_null_path_and_its_reason(self):
        ids = await self.three()
        (self.service.store.records / (ids[1] + ".json")).write_bytes(b"{}")
        value, _ = await self.service.list(automation_id="a1", include_path=True)
        rows = {row["snapshot_id"]: row for row in value["snapshots"]}
        self.assertEqual((rows[ids[1]]["path"], rows[ids[1]]["path_unavailable"]), (None, "digest_mismatch"))
        self.assertIsNotNone(rows[ids[0]]["path"])
        self.assertIsNotNone(rows[ids[2]]["path"])

    async def test_include_path_must_be_a_bool(self):
        for value in ("true", 1, None):
            with self.subTest(value=value):
                error = await self.refused(self.service.list(include_path=value))
                self.assertEqual(error.code, ErrorCode.INVALID_REQUEST)


# ---------------------------------------------------------------------------
# Full-view-only fields: event_data, conversation_response, blueprint inputs
# ---------------------------------------------------------------------------

# Cursor r1 R1-02: plain, non-credential text, so no sanitizer withholds it;
# only the summary projection keeps it out.
EVENT_NOTE = "zz synthetic event note 446"
REPLY_NOTE = "zz synthetic conversation reply 446"
INPUT_NOTE = "zz synthetic blueprint input 446"
FULL_ONLY = (EVENT_NOTE, REPLY_NOTE, INPUT_NOTE)


def with_full_only_fields(detail, prefix):
    """``detail`` plus an event step, a conversation-response step and blueprint inputs."""

    detail = copy.deepcopy(detail)
    detail["trace"][f"{prefix}/7"] = [fv.element(f"{prefix}/7", 50, result={
        "event": "zz_synthetic_event", "event_data": {"note": EVENT_NOTE}})]
    detail["trace"][f"{prefix}/8"] = [fv.element(f"{prefix}/8", 51, result={
        "conversation_response": REPLY_NOTE})]
    detail["blueprint_inputs"] = {"use_blueprint": {"path": "zz_synthetic/blueprint.yaml",
                                                    "input": {"zz_note": INPUT_NOTE}}}
    return detail


class FullOnlyFieldTests(unittest.IsolatedAsyncioTestCase):
    def assert_summary_omits(self, summary_text, full_text, summary):
        for note in FULL_ONLY:
            with self.subTest(note=note):
                self.assertIn(note, full_text)  # the field reached this get
                self.assertNotIn(note, summary_text)
        self.assertEqual([row.get("event") for row in summary["steps"] if "event" in row],
                         ["zz_synthetic_event"])

    async def test_automation_summary_omits_full_only_fields(self):
        detail = with_full_only_fields(fv.automation_cases()["choose_default_complete"], "action")
        summary_text, _ = await native_call(detail)
        full_text, _ = await native_call(detail, view="full")
        self.assert_summary_omits(summary_text, full_text, json.loads(summary_text)["data"])

    async def test_script_summary_omits_full_only_fields(self):
        detail = with_full_only_fields(fv.script_cases()["child_and_delay"], "sequence")
        stack = ExitStack()
        fv._request(stack)
        self.addCleanup(stack.close)

        class Client:
            async def command(self, payload):
                return json.loads(json.dumps(detail))
        service = script_traces.ScriptTraceService(Client(), fv._Runtime(),
                                                   known_secrets=(fv.ACCESS_SECRET, fv.HA_TOKEN))
        summary = await service.get_trace(fv.SCRIPT, detail["run_id"], "summary")
        full = await service.get_trace(fv.SCRIPT, detail["run_id"], "full")
        self.assert_summary_omits(json.dumps(summary), json.dumps(full), summary)


class SnapshotFullOnlyFieldTests(a.ServiceCase):
    async def test_snapshot_summary_omits_full_only_fields(self):
        detail = with_full_only_fields({**a.header("r1"), "config": {"alias": "zz synthetic"},
                                        "context": {"id": "zz_ctx"}, "trace": {
                                            "action/0": [{"path": "action/0"}]}}, "action")
        self.core.add("r1")
        self.core.details["r1"] = detail
        value, _ = await self.service.capture(automation_id="a1", run_id="r1")
        sid = value["runs"][0]["snapshot_id"]
        summary, _ = await self.service.get(snapshot_id=sid)
        full, _ = await self.service.get(snapshot_id=sid, view="full")
        FullOnlyFieldTests.assert_summary_omits(self, json.dumps(summary), json.dumps(full), summary)


# ---------------------------------------------------------------------------
# list_automation_traces rows: the screened trigger (C-8)
# ---------------------------------------------------------------------------


class ListRowTriggerTests(unittest.IsolatedAsyncioTestCase):
    async def rows(self, triggers):
        headers = []
        for n, trigger in enumerate(triggers):
            row = a.header(f"r{n}", minute=n)
            if trigger is not ...:
                row["trigger"] = trigger
            headers.append(row)
        headers.append({**a.header("rn", minute=59), "not_triggered": True, "trigger": "zz quiet"})

        async def command(payload):
            return copy.deepcopy(headers)
        with ExitStack() as stack:
            fv._request(stack)
            stack.enter_context(patch.object(compatibility, "ws_command", command))
            stack.enter_context(patch.object(compatibility, "ACCESS_SECRET", fv.ACCESS_SECRET))
            stack.enter_context(patch.object(compatibility, "HA_TOKEN", fv.HA_TOKEN))
            text = await compatibility.list_automation_traces("a1")
        return {row["run_id"]: row for row in json.loads(text)["data"]["traces"]}, text

    async def test_trigger_is_screened_bounded_and_typed(self):
        password = h.needle("hamcp446_list_password")
        rows, text = await self.rows([f"state of {fv.LAMP}", "password=" + password,
                                      "token " + fv.ACCESS_SECRET, "x" * 500, 42, ...])
        self.assertEqual(rows["r0"]["trigger"], f"state of {fv.LAMP}")
        self.assertNotIn(password, text)
        self.assertNotIn(fv.ACCESS_SECRET, text)
        self.assertEqual(rows["r3"]["trigger"], "x" * 200)
        self.assertIsNone(rows["r4"]["trigger"])
        self.assertIsNone(rows["r5"]["trigger"])
        self.assertEqual({run: row["not_triggered"] for run, row in rows.items()},
                         {**{f"r{n}": False for n in range(6)}, "rn": True})

    async def test_trigger_hardened_forms_are_withheld_by_the_labelled_screen(self):
        # Cursor r1 R1-01: forms the later strict pass alone lets through, so
        # only the trace exit's labelled screen (sanitize_trace_detail) withholds them.
        needle = h.needle("hamcp446_list_hardened")
        forms = {
            "split": "pass\tword=" + needle,
            "percent": "pass%77ord%3D" + needle,
            "confusable": "pаssword=" + needle,
            "invisible": "pass​word=" + needle,
            "db_uri": "postgresql" + ":" + "//user:" + needle + "@example.invalid/db",
            "keyword": "password " + needle,
        }
        rows, text = await self.rows(list(forms.values()))
        self.assertNotIn(needle, text)
        for n, form in enumerate(forms):
            with self.subTest(form=form):
                self.assertIn(rows[f"r{n}"]["trigger"],
                              ("[withheld:credential_text]", "[withheld:unverifiable_text]"))

    async def test_other_callers_get_no_trigger(self):
        async def command(payload):
            return [{**a.header("r0"), "trigger": "zz synthetic trigger"}]
        listing = await fetch_normalized_trace_list(command, "a1")
        self.assertIsNone(listing.headers[0].trigger)
        self.assertNotIn("trigger", listing.headers[0].public())


# ---------------------------------------------------------------------------
# Audit: no cursor material; views and flags only when well-typed
# ---------------------------------------------------------------------------


class AuditTests(unittest.TestCase):
    def test_snapshot_audit_parameters(self):
        for value, shown in ((True, True), (False, False), ("true", None)):
            audit = _trace_snapshot_audit_parameters("list_trace_snapshots", {"include_path": value})
            self.assertIs(audit["include_path"], shown)
        for view, shown in (("full", "full"), ("summary", "summary"), ("FULL", None)):
            audit = _trace_snapshot_audit_parameters("get_trace_snapshot", {
                "snapshot_id": "0" * 32, "view": view, "cursor": "zz:1:zz"})
            self.assertEqual((audit["view"], audit["cursor_present"]), (shown, True))
            self.assertNotIn("zz:1:zz", json.dumps(audit))


class GatewayAuditTests(a.GatewayStackTests):
    def setUp(self):
        super().setUp()
        # The script trace service asks for its Core route first; none is granted.
        self.gateway_core.route_status = lambda requirements: {"available": False}

    def test_live_trace_gets_audit_no_cursor_or_bad_view(self):
        cursor = "zzsyntheticcursor" + h.needle("hamcp446_cursor")
        for name, arguments in (
                ("get_automation_trace", {"automation_id": "a1", "run_id": "r1", "cursor": cursor,
                                          "view": h.needle("hamcp446_view")}),
                ("get_script_trace", {"script_id": "zz_synthetic_script", "run_id": "r1", "cursor": cursor,
                                      "view": "summary"})):
            with self.subTest(tool=name):
                _, record, _ = self.call(name, arguments)
                text = json.dumps(record)
                self.assertNotIn(cursor, text)
                self.assertNotIn(h.needle("hamcp446_view"), text)
                parameters = record["parameters"]
                self.assertIs(parameters.get("cursor_present"), True)
                self.assertNotIn("cursor", parameters)
                self.assertEqual(parameters.get("view"), None if name == "get_automation_trace" else "summary")


for _name in a.GatewayStackTests.__dict__:
    if _name.startswith("test_"):
        setattr(GatewayAuditTests, _name, None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
