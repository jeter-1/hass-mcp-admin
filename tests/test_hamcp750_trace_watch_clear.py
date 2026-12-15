"""HAMCP-750 (release 2.18.0, C1a): clearing a watch's stale snapshots (E033).

Josh, D50 ("J-c2 Approved"): ``set_automation_trace_watch`` action
``clear`` (``automation_id``, optional ``older_than_hours``) deletes only that
watch's own held snapshots older than the cutoff, at most the watch quota per
call. It keeps the watch, its counters, its priority and its filter, and
audits every deleted ID. ``remove``/``drop_snapshots`` is unchanged.

Offline: the HAMCP-225 fake Core, audit, runtime and clock, and the HAMCP-389
drop helpers (watch quota 2). Every value is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp389_drop_watch_snapshots import OTHER, DropCase  # noqa: E402
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402


HOUR = 3600


class ClearCase(DropCase):
    async def clear(self, automation_id="a1", **kwargs):
        value, _ = await self.service.watch(action="clear", automation_id=automation_id, **kwargs)
        return value

    def clear_rows(self):
        return [r for r in self.audit.rows
                if r["event"] == "trace_watch_change" and r["result_status"] == "clear"]

    def own(self, automation_id="a1"):
        watch_id = self.stored(automation_id)["watch_id"]
        return sorted(e["snapshot_id"] for e in self.entries(origin="trace_watch", watch_id=watch_id))

    def ids_of(self, *run_ids):
        return sorted(e["snapshot_id"] for e in self.index()["snapshots"] if e["run_id"] in run_ids)


class ContractTests(unittest.TestCase):
    def check(self, arguments, ok):
        if ok:
            c.validate_watch(arguments)
            return
        with self.assertRaises(c.TraceSnapshotError) as raised:
            c.validate_watch(arguments)
        self.assertEqual(raised.exception.reason, "invalid_arguments")

    def test_clear_takes_an_automation_and_an_optional_cutoff(self):
        self.assertIn("clear", c.WATCH_ACTIONS)
        base = {"action": "clear", "automation_id": "a1"}
        self.check(base, True)
        for hours in (1, 24, c.WATCH_MAX_HOURS):
            self.check({**base, "older_than_hours": hours}, True)
        for hours in (0, -1, c.WATCH_MAX_HOURS + 1, True, 1.0, "1", None):
            with self.subTest(hours=hours):
                self.check({**base, "older_than_hours": hours}, False)
        for automation_id in ("", "a 1", "withheld_" + "0" * 32, 1):
            with self.subTest(automation_id=automation_id):
                self.check({**base, "automation_id": automation_id}, False)
        self.check({"action": "clear"}, False)

    def test_clear_refuses_every_other_input(self):
        base = {"action": "clear", "automation_id": "a1"}
        for field, value in (("mode", "failures"), ("duration_hours", 1), ("priority", "high"),
                             ("displace", False), ("include_lapsed", False),
                             ("include_condition_failures", False), ("drop_snapshots", False),
                             ("path_filter", ["action/1"]), ("filter_failures", False)):
            with self.subTest(field=field):
                self.check({**base, field: value}, False)

    def test_older_than_hours_is_a_clear_input_only(self):
        for arguments in ({"action": "add", "automation_id": "a1"},
                          {"action": "remove", "automation_id": "a1"},
                          {"action": "renew", "automation_id": "a1"}, {"action": "renew"},
                          {"action": "list"}):
            with self.subTest(action=arguments["action"]):
                self.check({**arguments, "older_than_hours": 1}, False)

class ClearTests(ClearCase):
    async def test_clear_deletes_only_that_watchs_own_snapshots(self):
        await self.mixed_store()
        own = self.own()
        manual = [e["snapshot_id"] for e in self.entries(origin="manual")]
        other = [e["snapshot_id"] for e in self.entries(automation_id=OTHER)]
        sent = len(self.core.sent)
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], 2)
        self.assertNotIn("dropped_snapshot_count", value)
        self.assertEqual(sorted(e["snapshot_id"] for e in self.index()["snapshots"]),
                         sorted(manual + other))
        self.assertEqual(self.files(), sorted(manual + other))
        for snapshot_id in own:
            self.assertNotIn(snapshot_id, self.service.signatures)
        # No Home Assistant call: the store is Engineering-local.
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual(sorted(w["automation_id"] for w in self.index()["watches"]),
                         sorted(["a1", OTHER]))

    async def test_an_earlier_watch_of_the_same_automation_is_not_cleared(self):
        # Own watch only: snapshots a removed watch left behind keep their old watch ID.
        await self.watched()
        await self.capture("old", path=1)
        await self.remove()
        await self.watched()
        await self.capture("new", path=2)
        kept = self.ids_of("old")
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], 1)
        self.assertEqual(sorted(e["snapshot_id"] for e in self.index()["snapshots"]), kept)

    async def test_the_cutoff(self):
        await self.watched()
        await self.capture("w1", path=1)
        self.clock.now += 2 * HOUR
        await self.capture("w2", path=2)
        stale = self.ids_of("w1")
        value = await self.clear(older_than_hours=2)
        self.assertEqual(value["cleared_snapshot_count"], 1)
        self.assertEqual([e["run_id"] for e in self.index()["snapshots"]], ["w2"])
        self.assertEqual(self.clear_rows()[-1]["cleared_snapshot_ids"], stale)
        self.assertEqual(self.clear_rows()[-1]["older_than_hours"], 2)
        value = await self.clear(older_than_hours=1)
        self.assertEqual(value["cleared_snapshot_count"], 0)
        self.assertEqual([e["run_id"] for e in self.index()["snapshots"]], ["w2"])

    async def test_a_snapshot_exactly_at_the_cutoff_stays(self):
        await self.watched()
        await self.capture("w1", path=1)
        self.clock.now += HOUR
        value = await self.clear(older_than_hours=1)
        self.assertEqual(value["cleared_snapshot_count"], 0)
        self.clock.now += 1
        value = await self.clear(older_than_hours=1)
        self.assertEqual(value["cleared_snapshot_count"], 1)

    async def test_at_most_the_quota_per_call_oldest_first(self):
        await self.watched()
        with patch.object(c, "WATCH_QUOTA", 3):
            for index, name in enumerate(("w1", "w2", "w3"), start=1):
                await self.capture(name, path=index)
        gone = self.ids_of("w1", "w2")
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], c.WATCH_QUOTA)
        self.assertEqual([e["run_id"] for e in self.index()["snapshots"]], ["w3"])
        self.assertEqual(self.clear_rows()[-1]["cleared_snapshot_ids"], gone)
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], 1)
        self.assertEqual(self.index()["snapshots"], [])

    async def test_the_watch_and_its_counters_are_kept(self):
        await self.stuck_watch()
        await self.service.watch(action="add", automation_id="a1", mode="executed",
                                 priority="high", include_condition_failures=True,
                                 path_filter=["action/1"])
        before = dict(self.stored())
        row = await self.row()
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], 2)
        self.assertEqual(self.stored(), before)
        after = value["watch"]
        for key in ("watch_id", "mode", "priority", "include_condition_failures", "path_filter",
                    "filter_failures", "captured_count", "evicted_count", "uncaptured_runs",
                    "skipped_polls", "expires_at", "recent_protected_count"):
            with self.subTest(key=key):
                self.assertEqual(after[key], row[key])
        self.assertEqual(after["snapshots_held"], 0)
        self.assertIs(value["changed"], True)
        # The cleared runs stay seen, so they are not captured again.
        sent = len(self.core.sent)
        await self.poll()
        self.assertEqual([p["type"] for p in self.core.sent[sent:]], ["trace/list"])

    async def test_clear_frees_a_stuck_watch(self):
        await self.stuck_watch()
        await self.clear()
        row = await self.row()
        self.assertEqual((row["snapshots_held"], row["stuck"]), (0, False))
        await self.capture("r4", path=4)
        self.assertEqual(self.held(), ["r4"])

    async def test_every_deleted_id_is_audited(self):
        await self.mixed_store()
        own = self.own()
        await self.clear()
        rows = self.clear_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["automation_id"], row["watch_id"], row["cleared_snapshot_ids"],
                          row["older_than_hours"], row["caller_id"]),
                         ("a1", self.stored()["watch_id"], own, None, self.caller))
        self.assertEqual(row["tool_name"], "set_automation_trace_watch")

    async def test_an_audit_failure_deletes_nothing(self):
        await self.mixed_store()
        index = (self.root / c.MODEL / "index.json").read_bytes()
        files = self.files()
        self.audit.fail = True
        error = await self.refused(self.clear())
        self.assertEqual(error.reason, "audit_unavailable")
        self.assertEqual((self.root / c.MODEL / "index.json").read_bytes(), index)
        self.assertEqual(self.files(), files)

    async def test_nothing_held_clears_nothing_and_is_audited(self):
        await self.watched()
        value = await self.clear()
        self.assertEqual(value["cleared_snapshot_count"], 0)
        self.assertEqual(self.clear_rows()[-1]["cleared_snapshot_ids"], [])

    async def test_no_active_watch_is_refused(self):
        await self.mixed_store()
        await self.remove()
        before, files = self.index()["snapshots"], self.files()
        error = await self.refused(self.clear())
        self.assertEqual(error.reason, "watch_not_found")
        self.assertEqual((self.index()["snapshots"], self.files()), (before, files))
        self.assertEqual(self.clear_rows(), [])

    async def test_refusals_through_the_service(self):
        await self.watched()
        await self.capture("w1", path=1)
        before = json.dumps(self.index(), sort_keys=True)
        for kwargs in ({"older_than_hours": 0}, {"older_than_hours": True},
                       {"drop_snapshots": True}, {"automation_id": ""}):
            with self.subTest(kwargs=kwargs):
                arguments = {"automation_id": "a1", **kwargs}
                error = await self.refused(self.service.watch(action="clear", **arguments))
                self.assertEqual(error.reason, "invalid_arguments")
        for action in ("add", "remove", "renew"):
            with self.subTest(action=action):
                error = await self.refused(self.service.watch(action=action, automation_id="a1",
                                                              older_than_hours=1))
                self.assertEqual(error.reason, "invalid_arguments")
        self.assertEqual(json.dumps(self.index(), sort_keys=True), before)

    async def test_remove_with_drop_snapshots_is_unchanged(self):
        await self.mixed_store()
        own = self.own()
        value = await self.remove(drop_snapshots=True)
        self.assertEqual(value["dropped_snapshot_count"], 2)
        self.assertNotIn("cleared_snapshot_count", value)
        self.assertEqual(self.remove_rows()[-1]["dropped_snapshot_ids"], own)


class ToolTests(ClearCase):
    def test_the_tool_schema(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        properties = tool.parameters["properties"]
        self.assertIn("clear", properties["action"]["enum"])
        self.assertNotIn("older_than_hours", tool.parameters.get("required", []))
        model = tool.fn_metadata.arg_model
        self.assertEqual(model.model_validate({"action": "clear", "automation_id": "a1",
                                               "older_than_hours": 3}).older_than_hours, 3)
        for value in (1.5, "2", True, 0, c.WATCH_MAX_HOURS + 1):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    model.model_validate({"action": "clear", "automation_id": "a1",
                                          "older_than_hours": value})
        text = " ".join(tool.description.split())
        for phrase in ("clear deletes the watch's own held snapshots", "older_than_hours",
                       "cleared_snapshot_count"):
            self.assertIn(phrase, text)

    async def test_the_tool_passes_clear_to_the_service(self):
        await self.mixed_store()
        own = self.own()
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        runtime = type("Runtime", (), {"require": lambda _self: self.service})()
        with patch.object(tool_module, "TRACE_SNAPSHOTS", runtime):
            result = json.loads(await tool.run({"action": "clear", "automation_id": "a1",
                                                "older_than_hours": 1}))
            self.assertIs(result["success"], True, result)
            self.assertEqual(result["data"]["cleared_snapshot_count"], 0)
            self.clock.now += 2 * HOUR
            result = json.loads(await tool.run({"action": "clear", "automation_id": "a1",
                                                "older_than_hours": 1}))
        self.assertEqual(result["data"]["cleared_snapshot_count"], 2)
        self.assertEqual(self.clear_rows()[-1]["cleared_snapshot_ids"], own)

    async def test_the_tool_refuses_before_any_core_call(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        for arguments in ({"action": "clear", "automation_id": "a1", "drop_snapshots": True},
                          {"action": "clear", "automation_id": "a1", "older_than_hours": 0},
                          {"action": "clear", "automation_id": ""},
                          {"action": "remove", "automation_id": "a1", "older_than_hours": 1}):
            with self.subTest(arguments=arguments):
                result = json.loads(await tool.run(arguments))
                self.assertIs(result["success"], False)
                self.assertEqual(result["error_code"], "invalid_request")
                self.assertEqual(result["timing"]["home_assistant_request_count"], 0)
        self.assertEqual(self.core.sent, [])


if __name__ == "__main__":
    unittest.main()
