"""HAMCP-546: condition-blocked capture for trace watches (release 2.12.0, PR C).

A watch added with include_condition_failures also captures failed_conditions
runs, in either mode (Q1). On such a watch, a failed_conditions run without
an error field whose path the watch already holds is not stored, evicts
nothing and is counted under duplicate_condition_blocked_count (Q2, runtime
only). Executed and failure runs keep their rules and the quota is unchanged;
at quota a blocked run is a non-failure in either mode and never evicts a
distinct failure (architect, within C4/C5). The flag lives in the watch
sidecar (C5): a store that never set it is written byte for byte as 2.11.0
wrote it, and a downgrade to 2.11.0 resets the sidecar, not the snapshots
(the generated fixture and its verdicts are checked here).

Offline: the HAMCP-225 fake Core, audit, runtime and clock, and the
HAMCP-431 and HAMCP-546 watch helpers. Every value is synthetic.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp225_trace_snapshots import all_store_bytes  # noqa: E402
from tests.test_hamcp296_trace_watch_lifecycle import WorstCaseSizeTests  # noqa: E402
import tests.test_hamcp431_trace_watch_session as watch_session  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import ERROR_TEXT, WatchCase, detail  # noqa: E402
from ha_mcp_engineering.routing import _trace_snapshot_audit_parameters  # noqa: E402
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots import service as service_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import store as store_module  # noqa: E402


HOUR = 3600
REPOSITORY = Path(__file__).resolve().parents[1]
GENERATOR = REPOSITORY / "scripts" / "generate_hamcp546_v2_11_0_trace_store_fixture.py"
FLAG = "include_condition_failures"
WORDS = (b"condition_capture", b"trace-watch-sidecar-v2", b"duplicate_condition_blocked",
         b"include_condition_failures")


class ConditionCase(WatchCase):
    async def flagged(self, mode="executed", **kwargs):
        await self.watched(mode=mode, include_condition_failures=True, **kwargs)
        return self.stored()["watch_id"]

    def slots(self):
        found = {}
        for name in store_module.SIDECAR_SLOTS:
            path = self.root / c.MODEL / name
            if path.exists():
                found[name] = json.loads(path.read_text())
        return found

    def newest_slot(self):
        return max(self.slots().values(), key=lambda value: value["generation"])

    def capture_rows(self):
        return [r for r in self.audit.rows if r["event"] == "trace_watch_capture"]

    def record_path(self, run_id):
        entry = next(e for e in self.index()["snapshots"] if e["run_id"] == run_id)
        return self.root / c.MODEL / "records" / (entry["snapshot_id"] + ".json")


class HeaderMatchTests(unittest.TestCase):
    def test_the_match_table(self):
        def run(execution, *, error=None, not_triggered=False):
            return SimpleNamespace(script_execution=execution, error=error,
                                   not_triggered=not_triggered)

        cases = [
            # (mode, conditions, run, matches)
            ("executed", False, run("finished"), True),
            ("executed", False, run("failed_conditions"), False),
            ("executed", True, run("failed_conditions"), True),
            ("failures", False, run("failed_conditions"), False),
            ("failures", True, run("failed_conditions"), True),
            ("failures", True, run("finished"), False),
            ("failures", False, run("failed_conditions", error=ERROR_TEXT), True),
            ("executed", True, run("failed_conditions", not_triggered=True), False),
            ("failures", True, run("failed_conditions", not_triggered=True), False),
            ("executed", True, run("finished", not_triggered=True), False),
            ("failures", True, run("error"), True),
        ]
        for mode, conditions, header, expected in cases:
            with self.subTest(mode=mode, conditions=conditions, run=vars(header)):
                self.assertIs(service_module.header_matches(mode, header, conditions), expected)
        # The default argument keeps the 2.11.0 table.
        self.assertIs(service_module.header_matches("executed", run("failed_conditions")), False)


class CaptureModeTests(ConditionCase):
    async def assert_not_captured(self, mode):
        await self.watched(mode=mode)
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("b2", "failed_conditions", path=1)
        self.assertEqual(self.held(), [])
        row = self.stored()
        self.assertEqual({"b1", "b2"} & set(row["seen_run_ids"]), {"b1", "b2"})
        self.assertEqual((row["uncaptured_runs"], row["captured_count"]), (0, 0))
        listed = await self.row()
        self.assertIs(listed[FLAG], False)
        self.assertEqual(listed["duplicate_condition_blocked_count"], 0)

    async def test_executed_mode_without_the_flag_never_captures_a_blocked_run(self):
        await self.assert_not_captured("executed")

    async def test_failures_mode_without_the_flag_never_captures_a_blocked_run(self):
        await self.assert_not_captured("failures")

    async def test_the_flag_captures_blocked_runs_in_executed_mode(self):
        await self.flagged("executed")
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("r2", path=2)
        self.add_run("n3", "failed_conditions", path=3)
        self.core.runs[-1]["not_triggered"] = True
        await self.poll()
        self.assertEqual(self.held(), ["b1", "r2"])
        self.assertIs((await self.row())[FLAG], True)

    async def test_the_flag_captures_blocked_runs_in_failures_mode_only(self):
        await self.flagged("failures")
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("r2", path=2)
        await self.capture("f3", "error", path=3)
        self.assertEqual(self.held(), ["b1", "f3"])
        self.assertEqual(self.stored()["uncaptured_runs"], 0)

    async def test_a_replacing_add_sets_the_flag_again(self):
        await self.flagged()
        await self.add_watch()
        self.assertIs((await self.row())[FLAG], False)
        await self.capture("b1", "failed_conditions", path=1)
        self.assertEqual(self.held(), [])
        await self.add_watch(include_condition_failures=True)
        self.assertIs((await self.row())[FLAG], True)
        await self.capture("b2", "failed_conditions", path=2)
        self.assertEqual(self.held(), ["b2"])

    async def test_the_add_audit_row_names_the_flag(self):
        await self.add_watch(include_condition_failures=True)
        await self.add_watch()
        rows = [r for r in self.audit.rows
                if r["event"] == "trace_watch_change" and r["result_status"] == "add"]
        self.assertEqual([r[FLAG] for r in rows], [True, False])


class ValidationTests(ConditionCase):
    def test_the_validator(self):
        c.validate_watch({"action": "add", "automation_id": "a1", FLAG: True})
        c.validate_watch({"action": "add", "automation_id": "a1", FLAG: False})
        refused = [{"action": "add", "automation_id": "a1", FLAG: value}
                   for value in ("yes", "true", 1, 0, None, [])]
        refused += [{"action": "list", FLAG: False}, {"action": "list", FLAG: True},
                    {"action": "renew", "automation_id": "a1", FLAG: True},
                    {"action": "renew", "automation_id": "", FLAG: False},
                    {"action": "remove", "automation_id": "a1", FLAG: True}]
        for arguments in refused:
            with self.subTest(arguments=arguments):
                with self.assertRaises(c.TraceSnapshotError):
                    c.validate_watch(arguments)

    async def test_the_service_refuses_it_on_another_action(self):
        await self.add_watch()
        before = (self.root / c.MODEL / "index.json").read_bytes()
        sent = len(self.core.sent)
        for action, automation_id in (("list", ""), ("renew", "a1"), ("renew", ""),
                                      ("remove", "a1")):
            for value in (True, "yes"):
                with self.subTest(action=action, value=value):
                    error = await self.refused(self.service.watch(
                        action=action, automation_id=automation_id,
                        include_condition_failures=value))
                    self.assertEqual(error.reason, "invalid_arguments")
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual((self.root / c.MODEL / "index.json").read_bytes(), before)
        self.assertEqual(len(self.index()["watches"]), 1)

    def test_the_tool_schema(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        self.assertEqual(tool.parameters["properties"][FLAG],
                         {"default": False, "title": "Include Condition Failures",
                          "type": "boolean"})
        self.assertNotIn(FLAG, tool.parameters.get("required", []))
        # The argument model is strict too, behind the closed raw check.
        model = tool.fn_metadata.arg_model
        self.assertIs(model.model_validate(
            {"action": "add", "automation_id": "a1", FLAG: True}).include_condition_failures, True)
        for value in ("true", 1, 0):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    model.model_validate({"action": "add", "automation_id": "a1", FLAG: value})
        text = " ".join(tool.description.split())
        for phrase in ("include_condition_failures (add only, refused on another action; "
                       "default false; a replacing add sets it again) also captures "
                       "failed_conditions runs in either mode",
                       "such a run without an error field whose path the watch already holds "
                       "is not stored and evicts nothing (duplicate_condition_blocked_count, "
                       "runtime only)",
                       # Cursor r2 R2-001: the failures-mode order is qualified.
                       "A failed_conditions run without an error field that only the "
                       "flag captures follows the executed order in either mode, so in "
                       "failures mode too it never evicts a distinct failure."):
            self.assertIn(phrase, text)

    async def test_the_tool_refuses_before_any_core_call(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        for arguments in ({"action": "add", "automation_id": "a1", FLAG: "yes"},
                          {"action": "add", "automation_id": "a1", FLAG: 1},
                          {"action": "list", FLAG: True},
                          {"action": "renew", "automation_id": "a1", FLAG: False}):
            with self.subTest(arguments=arguments):
                result = json.loads(await tool.run(arguments))
                self.assertIs(result["success"], False)
                self.assertEqual(result["error_code"], "invalid_request")
                self.assertEqual(result["details"]["reason"], "invalid_arguments")
                self.assertEqual(result["metadata"]["provider"], "none")
                self.assertEqual(result["timing"]["home_assistant_request_count"], 0)
        self.assertEqual(self.core.sent, [])

    def test_the_audit_parameters(self):
        def audit(**extra):
            return _trace_snapshot_audit_parameters(
                "set_automation_trace_watch", {"action": "add", "automation_id": "a1", **extra})

        self.assertIs(audit(include_condition_failures=True)[FLAG], True)
        self.assertIs(audit()[FLAG], False)
        self.assertIsNone(audit(include_condition_failures="x")[FLAG])
        self.assertIsNone(audit(include_condition_failures=1)[FLAG])
        self.assertIn(FLAG, audit(include_condition_failures=True)["argument_fields"])


class DuplicateTests(ConditionCase):
    async def test_a_repeated_blocked_path_is_stored_once(self):
        await self.flagged()
        for number in range(4):
            await self.capture(f"b{number}", "failed_conditions", path=1)
        self.assertEqual(self.held(), ["b0"])
        row = await self.row()
        self.assertEqual(row["duplicate_condition_blocked_count"], 3)
        self.assertEqual((row["captured_count"], row["evicted_count"], row["uncaptured_runs"]),
                         (1, 0, 0))
        self.assertEqual(len(self.capture_rows()), 1)
        self.assertTrue(all(f"b{n}" in self.stored()["seen_run_ids"] for n in range(4)))
        await self.capture("b4", "failed_conditions", path=2)
        self.assertEqual(self.held(), ["b0", "b4"])

    async def test_a_duplicate_in_the_same_poll_is_skipped(self):
        await self.flagged()
        self.add_run("b1", "failed_conditions", path=1)
        self.add_run("b2", "failed_conditions", path=1)
        self.add_run("b3", "failed_conditions", path=3)
        await self.poll()
        self.assertEqual(self.held(), ["b1", "b3"])
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 1)
        rows = self.capture_rows()
        self.assertEqual((len(rows), len(rows[0]["snapshot_ids"])), (1, 2))

    async def test_executed_and_failure_repeats_keep_their_rules(self):
        await self.flagged()
        await self.capture("r1", path=1)
        await self.capture("r2", path=1)
        await self.capture("f3", "error", path=2)
        await self.capture("f4", "error", path=2)
        await self.capture("e5", "failed_conditions", path=3, error=ERROR_TEXT)
        await self.capture("e6", "failed_conditions", path=3, error=ERROR_TEXT)
        self.assertEqual(self.held(), ["r1", "r2", "f3", "f4", "e5", "e6"])
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 0)

    async def test_a_watch_without_the_flag_never_skips(self):
        # An error-bearing failed_conditions run matches failures mode
        # without the flag, as in 2.11.0; repeats are all stored.
        await self.watched(mode="failures")
        await self.capture("e1", "failed_conditions", path=1, error=ERROR_TEXT)
        await self.capture("e2", "failed_conditions", path=1, error=ERROR_TEXT)
        self.assertEqual(self.held(), ["e1", "e2"])
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 0)

    async def test_a_blocked_run_is_distinct_from_a_finished_run_on_its_path(self):
        await self.flagged()
        await self.capture("r1", path=1)
        await self.capture("b2", "failed_conditions", path=1)
        await self.capture("b3", "failed_conditions", path=1)
        self.assertEqual(self.held(), ["r1", "b2"])

    async def test_an_unreadable_held_record_is_not_a_duplicate(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        self.restart()
        self.record_path("b1").write_bytes(b"{}")
        await self.capture("b2", "failed_conditions", path=1)
        self.assertEqual(self.held(), ["b1", "b2"])
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 0)

    async def test_a_held_record_is_read_back_after_a_restart(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        self.restart()
        await self.capture("b2", "failed_conditions", path=1)
        self.assertEqual(self.held(), ["b1"])
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 1)

    async def test_a_store_read_failure_fails_closed(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        self.restart()
        before = self.index()

        def broken(entry):
            raise service_module.StoreError("store_unavailable")

        self.add_run("b2", "failed_conditions", path=2)
        with patch.object(self.service.store, "read_record", broken):
            error = await self.refused(self.poll())
        self.assertEqual(error.reason, "store_unavailable")
        self.assertEqual(self.index(), before)
        self.assertNotIn("b2", self.stored()["seen_run_ids"])
        # Not marked seen, so the next poll takes it.
        await self.poll()
        self.assertEqual(self.held(), ["b1", "b2"])

    async def test_the_counter_is_runtime_only(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("b2", "failed_conditions", path=1)
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 1)
        self.assertNotIn(b"duplicate_condition_blocked", all_store_bytes(self.root))
        value, _ = await self.service.watch(action="list")
        self.assertIn("duplicate_condition_blocked_count", value["counter_scopes"])
        self.restart()
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 0)

    async def test_no_capture_row_when_every_run_is_skipped(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        rows = len(self.capture_rows())
        self.add_run("b2", "failed_conditions", path=1)
        self.add_run("b3", "failed_conditions", path=1)
        await self.poll()
        self.assertEqual(len(self.capture_rows()), rows)
        self.assertEqual((await self.row())["duplicate_condition_blocked_count"], 2)


class QuotaTests(ConditionCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        patcher = patch.object(c, "WATCH_QUOTA", 3)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_executed_mode_evicts_a_blocked_run_as_a_non_failure(self):
        await self.flagged()
        await self.capture("f1", "error", path=1)
        await self.capture("b2", "failed_conditions", path=2)
        await self.capture("f3", "error", path=3)
        await self.capture("f4", "error", path=4)
        self.assertEqual(self.held(), ["f1", "f3", "f4"])

    async def assert_failures_protected(self, mode):
        # Architect, within C4/C5: a blocked run is a non-failure in both
        # modes, so with only distinct failures held it is refused.
        await self.flagged(mode)
        for number in range(3):
            await self.capture(f"f{number}", "error", path=number)
        await self.capture("b3", "failed_conditions", path=3)
        self.assertEqual(self.held(), ["f0", "f1", "f2"])
        row = self.stored()
        self.assertEqual((row["uncaptured_runs"], row["evicted_count"]), (1, 0))
        self.assertIn("b3", row["seen_run_ids"])

    async def test_executed_mode_protects_distinct_failures_from_a_blocked_run(self):
        await self.assert_failures_protected("executed")

    async def test_failures_mode_protects_distinct_failures_from_a_blocked_run(self):
        await self.assert_failures_protected("failures")

    async def assert_oldest_blocked_replaced(self, mode):
        await self.flagged(mode)
        await self.capture("f0", "error", path=0)
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("f2", "error", path=2)
        await self.capture("b3", "failed_conditions", path=3)
        self.assertEqual(self.held(), ["f0", "f2", "b3"])
        self.assertEqual(self.stored()["evicted_count"], 1)

    async def test_executed_mode_a_blocked_run_replaces_the_oldest_blocked_run(self):
        await self.assert_oldest_blocked_replaced("executed")

    async def test_failures_mode_a_blocked_run_replaces_the_oldest_blocked_run(self):
        await self.assert_oldest_blocked_replaced("failures")

    async def test_failures_mode_a_blocked_run_takes_the_oldest_duplicate_first(self):
        await self.flagged("failures")
        await self.capture("f0", "error", path=0)
        await self.capture("f1", "error", path=0)
        await self.capture("b2", "failed_conditions", path=2)
        await self.capture("b3", "failed_conditions", path=3)
        self.assertEqual(self.held(), ["f1", "b2", "b3"])

    async def test_failures_mode_failure_captures_keep_the_oldest_first_rule(self):
        # Failure captures are unchanged: with no duplicate path held the
        # oldest goes, held blocked run or not. A failed_conditions run with
        # an error field is a failure, so it too evicts the oldest (Cursor r2
        # R2-002: here the failure f0, not the held blocked run b1).
        await self.flagged("failures")
        await self.capture("f0", "error", path=0)
        await self.capture("b1", "failed_conditions", path=1)
        await self.capture("f2", "error", path=2)
        self.assertEqual(self.held(), ["f0", "b1", "f2"])
        await self.capture("e3", "failed_conditions", path=3, error=ERROR_TEXT)
        self.assertEqual(self.held(), ["b1", "f2", "e3"])
        await self.capture("f4", "error", path=4)
        self.assertEqual(self.held(), ["f2", "e3", "f4"])
        await self.capture("e5", "failed_conditions", path=5, error=ERROR_TEXT)
        self.assertEqual(self.held(), ["e3", "f4", "e5"])

    async def test_an_unflagged_failures_watch_keeps_the_oldest_first_rule(self):
        # The header carries the error (so the run matches) and the record
        # does not: without the flag that run is not blocked and the oldest
        # still goes, as in 2.11.0.
        await self.watched(mode="failures")
        for number in range(3):
            await self.capture(f"f{number}", "error", path=number)
        self.add_run("x3", "failed_conditions", path=3, error=ERROR_TEXT)
        self.core.details["x3"] = detail({**self.core.runs[-1], "error": None})
        await self.poll()
        self.assertEqual(self.held(), ["f1", "f2", "x3"])
        record = json.loads(self.record_path("x3").read_text())
        self.assertIn(record["run"].get("error"), (None, ""))

    async def test_a_duplicate_at_quota_evicts_nothing(self):
        await self.flagged()
        await self.capture("b0", "failed_conditions", path=0)
        await self.capture("r1", path=1)
        await self.capture("r2", path=2)
        evicted = self.stored()["evicted_count"]
        await self.capture("b3", "failed_conditions", path=0)
        self.assertEqual(self.held(), ["b0", "r1", "r2"])
        row = self.stored()
        self.assertEqual((row["evicted_count"], row["uncaptured_runs"]), (evicted, 0))


class SidecarTests(ConditionCase):
    async def test_a_store_without_the_flag_holds_no_v2_byte(self):
        await self.watched()
        await self.capture("r1", path=1)
        await self.add_watch(automation_id="a2", mode="failures")
        await self.add_watch(automation_id="a2", mode="executed", priority="high")
        await self.service.watch(action="renew", automation_id="")
        data = all_store_bytes(self.root)
        for word in WORDS:
            self.assertNotIn(word, data)
        for value in self.slots().values():
            self.assertEqual(value["model"], c.SIDECAR_MODEL)
            self.assertEqual(set(value), store_module.SIDECAR_KEYS)

    async def test_the_flag_writes_a_v2_slot_and_survives_a_restart(self):
        watch_id = await self.flagged()
        slot = self.newest_slot()
        self.assertEqual(slot["model"], c.SIDECAR_MODEL_CONDITIONS)
        self.assertEqual(slot[store_module.CONDITION_KEY], [watch_id])
        self.assertEqual(set(slot), store_module.SIDECAR_KEYS | {store_module.CONDITION_KEY})
        self.restart()
        self.assertIs((await self.row())[FLAG], True)
        await self.capture("b1", "failed_conditions", path=1)
        self.assertEqual(self.held(), ["b1"])

    async def test_clearing_the_flag_writes_v1_and_the_other_slot_is_stale_until_the_next_write(self):
        await self.flagged()
        await self.add_watch()
        slots = sorted(self.slots().values(), key=lambda value: value["generation"])
        self.assertEqual([s["model"] for s in slots],
                         [c.SIDECAR_MODEL_CONDITIONS, c.SIDECAR_MODEL])
        self.assertEqual(set(slots[-1]), store_module.SIDECAR_KEYS)
        # The next sidecar write replaces the stale v2 slot.
        await self.add_watch(priority="high")
        self.assertEqual({s["model"] for s in self.slots().values()}, {c.SIDECAR_MODEL})
        for word in WORDS[:2]:
            self.assertNotIn(word, all_store_bytes(self.root))

    async def test_a_removed_watch_drops_its_flag(self):
        await self.flagged()
        await self.add_watch(automation_id="a2")
        await self.service.watch(action="remove", automation_id="a1")
        self.assertNotIn(store_module.CONDITION_KEY, self.newest_slot())

    async def test_a_lapse_and_reinstatement_keep_the_flag(self):
        watch_id = await self.flagged(duration_hours=1)
        self.clock.now += 3 * HOUR
        value, _ = await self.service.watch(action="list")
        self.assertEqual([(r["watch_id"], r[FLAG]) for r in value["lapsed"]], [(watch_id, True)])
        self.assertEqual(self.newest_slot()[store_module.CONDITION_KEY], [watch_id])
        value, _ = await self.service.watch(action="renew", automation_id="a1", duration_hours=24)
        self.assertEqual(value["renewed"][0]["outcome"], "reinstated")
        self.assertIs(value["watches"][0][FLAG], True)

    async def test_slot_damage_resets_the_flag_and_keeps_the_snapshots(self):
        await self.flagged()
        await self.capture("b1", "failed_conditions", path=1)
        for name in store_module.SIDECAR_SLOTS:
            path = self.root / c.MODEL / name
            if path.exists():
                path.write_bytes(b"[]")
        self.restart()
        self.assertEqual(self.held(), ["b1"])
        self.assertIs((await self.row())[FLAG], False)
        value, _ = await self.service.list()
        self.assertEqual([row["run_id"] for row in value["snapshots"]], ["b1"])

    def test_the_validator_negatives(self):
        base = {"model": c.SIDECAR_MODEL, "generation": 1, "index_sha256": "a" * 64,
                **store_module.empty_state()}
        store_module.validate_sidecar(base)
        good = {**base, "model": c.SIDECAR_MODEL_CONDITIONS,
                store_module.CONDITION_KEY: ["1" * 32, "2" * 32]}
        self.assertIs(store_module.validate_sidecar(good), good)
        ids = [f"{i + 1:032x}" for i in range(store_module.CONDITION_MAX)]
        store_module.validate_sidecar({**good, store_module.CONDITION_KEY: ids})
        bad = [
            {**good, store_module.CONDITION_KEY: []},
            {**good, store_module.CONDITION_KEY: ["2" * 32, "1" * 32]},
            {**good, store_module.CONDITION_KEY: ["1" * 32, "1" * 32]},
            {**good, store_module.CONDITION_KEY: ["G" * 32]},
            {**good, store_module.CONDITION_KEY: ["1" * 31]},
            {**good, store_module.CONDITION_KEY: "1" * 32},
            {**good, store_module.CONDITION_KEY: ids + [f"{999:032x}"]},
            {**good, "model": c.SIDECAR_MODEL},
            {**base, "model": c.SIDECAR_MODEL_CONDITIONS},
            {**good, "generation": 0},
            {**good, "extra": 1},
        ]
        for value in bad:
            with self.subTest(value={k: v for k, v in value.items() if k != "snapshots"}):
                with self.assertRaises(store_module.StoreError):
                    store_module.validate_sidecar(value)

    def test_the_worst_case_v2_slot_fits(self):
        helper = WorstCaseSizeTests()
        slot = {"model": c.SIDECAR_MODEL_CONDITIONS, "generation": 10**15,
                "index_sha256": "a" * 64,
                "snapshots": [helper.snapshot(i, c.SNAPSHOT_BYTES) for i in range(c.MAX_SNAPSHOTS)],
                "overflow": [helper.watch(i) for i in range(c.MAX_WATCHES)],
                "watch_meta": [{"watch_id": f"{i + 1:032x}", "priority": "normal",
                                "renewed_at_ms": 10**15} for i in range(c.MAX_WATCHES)],
                "lapsed": [{"watch_id": f"{i + 100:032x}", "automation_id": "l" * 250 + f"{i:06d}",
                            "mode": "failures", "priority": "normal", "created_at_ms": 10**15,
                            "expired_at_ms": 10**15, "reason": "displaced",
                            "captured_count": 10**15} for i in range(c.LAPSED_MAX)],
                "lapsed_dropped": 10**15,
                store_module.CONDITION_KEY: sorted(
                    [f"{i + 1:032x}" for i in range(c.MAX_WATCHES)]
                    + [f"{i + 100:032x}" for i in range(c.LAPSED_MAX)])}
        raw = c.canonical(store_module.validate_sidecar(slot))
        self.assertLess(len(raw), 3_700_000)
        self.assertLessEqual(len(raw), c.SIDECAR_BYTES)


def _generator():
    spec = importlib.util.spec_from_file_location("hamcp546_fixture_generator", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DowngradeFixtureTests(ConditionCase):
    """The generated 2.11.0 fixture: byte identity in the default modes, and the C5 verdicts."""

    @classmethod
    def setUpClass(cls):
        cls.generator = _generator()
        cls.fixture = REPOSITORY / "tests/fixtures" / cls.generator.FIXTURE_DIR
        cls.provenance = json.loads(
            (REPOSITORY / "tests/fixtures" / cls.generator.PROVENANCE_NAME).read_text())

    def fixture_files(self, name):
        return self.generator.store_files(self.fixture / name)

    async def written(self, variant):
        target = self.root.parent / f"{self.root.name}-{variant}"
        self.addCleanup(shutil.rmtree, target, ignore_errors=True)
        await self.generator.write_scenario(watch_session, target, variant)
        return self.generator.store_files(target)

    def test_the_provenance_pins_the_generator_the_source_and_every_file(self):
        p = self.provenance
        self.assertEqual(p["generator_sha256"], hashlib.sha256(GENERATOR.read_bytes()).hexdigest())
        self.assertEqual((p["source"]["release"], p["source"]["tag"], p["source"]["commit"]),
                         ("2.11.0", "v2.4.2-beta.15", "0d322932d1d11b813ee3bac7be0881fae4493786"))
        on_disk = {f"{name}/{path}": hashlib.sha256(raw).hexdigest()
                   for name in self.generator.STORES
                   for path, raw in self.fixture_files(name).items()}
        self.assertEqual(on_disk, p["files"])
        self.assertEqual(sorted(path.name for path in self.fixture.iterdir()),
                         sorted(self.generator.STORES))

    async def test_the_default_modes_write_the_2_11_0_bytes(self):
        self.assertEqual(await self.written("default"), self.fixture_files("v2_11_0_default"))

    async def test_the_current_stores_are_what_the_code_writes(self):
        for name, variant in (("current_flagged", "flagged"), ("current_cleared", "cleared")):
            with self.subTest(variant=variant):
                self.assertEqual(await self.written(variant), self.fixture_files(name))

    def slot_models(self, name):
        slots = [json.loads(raw) for path, raw in self.fixture_files(name).items()
                 if Path(path).name in store_module.SIDECAR_SLOTS]
        return [s["model"] for s in sorted(slots, key=lambda s: s["generation"])]

    def test_the_sidecar_models_on_disk(self):
        default = b"".join(self.fixture_files("v2_11_0_default").values())
        for word in WORDS:
            self.assertNotIn(word, default)
        self.assertEqual(self.slot_models("v2_11_0_default"), [c.SIDECAR_MODEL] * 2)
        self.assertEqual(self.slot_models("current_flagged")[-1], c.SIDECAR_MODEL_CONDITIONS)
        self.assertEqual(self.slot_models("current_cleared"),
                         [c.SIDECAR_MODEL_CONDITIONS, c.SIDECAR_MODEL])

    def test_the_shipped_2_11_0_verdicts(self):
        verdicts = self.provenance["verdicts"]
        shipped = verdicts["v2_11_0_default"]
        self.assertIs(shipped["lifecycle_reset"], False)
        self.assertEqual(shipped["priorities_after_load"]["a3"], "high")
        self.assertEqual([(r["automation_id"], r["reason"]) for r in shipped["lapsed_after_load"]],
                         [("a4", "expired")])
        for name in ("current_flagged", "current_cleared"):
            with self.subTest(store=name):
                verdict = verdicts[name]
                # C5: the sidecar resets (priority, renewal, lapsed) ...
                self.assertIs(verdict["lifecycle_reset"], True)
                self.assertEqual((verdict["watch_meta_after_load"], verdict["lapsed_after_load"]),
                                 ([], []))
                self.assertEqual(set(verdict["priorities_after_load"].values()), {"normal"})
                # ... and the snapshots stay listed and readable.
                self.assertIs(verdict["watch_ids_kept"], True)
                self.assertIs(verdict["listed_snapshot_ids_equal_v1_index"], True)
                self.assertIs(verdict["every_v1_snapshot_readable"], True)
                self.assertEqual(verdict["condition_blocked_snapshots_readable"], 1)

    def load(self, name):
        shutil.copytree(self.fixture / name / c.MODEL, self.root / c.MODEL)
        self.restart()

    async def test_the_current_code_reads_the_2_11_0_store_unchanged(self):
        self.load("v2_11_0_default")
        before = self.generator.store_files(self.root)
        value, _ = await self.service.watch(action="list")
        self.assertEqual({w["automation_id"]: (w["priority"], w[FLAG]) for w in value["watches"]},
                         {"a1": ("normal", False), "a2": ("normal", False), "a3": ("high", False)})
        self.assertEqual([(r["automation_id"], r[FLAG]) for r in value["lapsed"]], [("a4", False)])
        self.assertEqual(self.generator.store_files(self.root), before)

    async def test_the_current_code_reads_its_flagged_store_back(self):
        self.load("current_flagged")
        value, _ = await self.service.watch(action="list")
        self.assertEqual({w["automation_id"]: w[FLAG] for w in value["watches"]},
                         {"a1": False, "a2": True, "a3": False})
        self.assertEqual(sorted(e["run_id"] for e in self.index()["snapshots"]
                                if e["script_execution"] == "failed_conditions"), ["w3"])


class ConstantsTests(unittest.TestCase):
    def test_values(self):
        self.assertEqual((c.SIDECAR_MODEL, c.SIDECAR_MODEL_CONDITIONS),
                         ("trace-watch-sidecar-v1", "trace-watch-sidecar-v2"))
        self.assertEqual(store_module.CONDITION_MAX, 40)
        self.assertEqual(c.OUTCOMES[-1], "duplicate_condition_blocked")
        self.assertEqual(c.MAX_CAPTURES, 5)


if __name__ == "__main__":
    unittest.main()
