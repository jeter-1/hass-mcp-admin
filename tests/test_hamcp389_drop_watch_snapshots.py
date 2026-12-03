"""HAMCP-389: stuck trace-watch snapshots (release 2.13.0, decision sheet B6).

Josh, B6: "An optional drop_snapshots flag on remove-watch (default off,
audited) deletes that watch's held Engineering-local trace snapshots only
(never Home Assistant data, never manual or other watches' snapshots), plus a
stuck-snapshots signal in list/health."

A watch at its quota that refused a run as ``failures_protected`` in the last
hour is stuck (row ``stuck`` and ``recent_protected_count``, health ``stuck``);
each row also gives ``oldest_held_at``. ``remove`` with ``drop_snapshots``
deletes only that watch's own snapshots, after an audit row that lists them;
without it remove keeps them. The flag is refused on every other action.

Offline: the HAMCP-225 fake Core, audit, runtime and clock, and the HAMCP-431
and HAMCP-546 watch helpers, with a Core that answers per automation. Every
value is synthetic.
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

from tests.test_hamcp225_trace_snapshots import FakeCore, all_store_bytes, header  # noqa: E402
from tests.test_hamcp431_trace_watch_session import STORED_WATCH_KEYS  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering.routing import (  # noqa: E402
    _TRACE_SNAPSHOT_FIELDS, _trace_snapshot_audit_parameters,
)
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402


FLAG = "drop_snapshots"
OTHER = "zz_synthetic_other"


class PerAutomationCore(FakeCore):
    """``trace/list`` answers only the asked automation's runs."""

    async def command(self, payload):
        if payload.get("type") == "trace/list":
            self.sent.append(dict(payload))
            return [dict(row) for row in self.runs if row["item_id"] == payload["item_id"]]
        return await super().command(payload)


class DropCase(WatchCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.core = PerAutomationCore()
        self.restart()
        patcher = patch.object(c, "WATCH_QUOTA", 2)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_run(self, run_id, execution="finished", *, path=0, error=None, item="a1", **config):
        row = {**header(run_id, execution, error=error), "last_step": f"action/{path}",
               "item_id": item}
        self.core.runs.append(row)

    async def capture(self, run_id, execution="finished", **kwargs):
        self.add_run(run_id, execution, **kwargs)
        await self.poll()

    def entries(self, **match):
        return sorted((e for e in self.index()["snapshots"]
                       if all(e[k] == v for k, v in match.items())),
                      key=lambda e: e["snapshot_id"])

    def files(self):
        return sorted(p.stem for p in (self.root / c.MODEL / "records").glob("*.json"))

    async def remove(self, automation_id="a1", **kwargs):
        value, _ = await self.service.watch(action="remove", automation_id=automation_id, **kwargs)
        return value

    def remove_rows(self):
        return [r for r in self.audit.rows
                if r["event"] == "trace_watch_change" and r["result_status"] == "remove"]

    async def stuck_watch(self, prefix=""):
        """a1 at quota with two distinct failures; a finished run was refused."""

        await self.watched()
        await self.capture(prefix + "f1", "error", error="synthetic", path=1)
        await self.capture(prefix + "f2", "aborted", path=2)
        await self.capture(prefix + "r3", path=3)
        held = self.entries(watch_id=self.stored()["watch_id"])
        self.assertEqual(sorted(e["run_id"] for e in held), [prefix + "f1", prefix + "f2"])

    async def mixed_store(self):
        """a1's watch snapshots, a manual a1 snapshot and another watch's snapshot."""

        await self.watched()
        await self.capture("w1", path=1)
        await self.capture("w2", path=2)
        self.add_run("m1", path=3)
        value, _ = await self.service.capture(automation_id="a1", run_id="m1")
        self.assertEqual(value["runs"][0]["outcome"], "captured")
        await self.add_watch(OTHER)
        await self.poll()
        await self.capture("o1", path=4, item=OTHER)
        self.assertEqual(len(self.entries(origin="trace_watch")), 3)
        self.assertEqual(len(self.entries(origin="manual")), 1)


class DropTests(DropCase):
    async def test_remove_without_the_flag_keeps_the_snapshots(self):
        await self.mixed_store()
        before, files = self.index()["snapshots"], self.files()
        value = await self.remove()
        self.assertEqual(value["dropped_snapshot_count"], 0)
        self.assertEqual(self.index()["snapshots"], before)
        self.assertEqual(self.files(), files)
        row = self.remove_rows()[-1]
        self.assertEqual((row[FLAG], row["dropped_snapshot_ids"]), (False, []))
        # The kept snapshots still name the removed watch; nothing lists them by watch.
        self.assertNotIn("a1", [w["automation_id"] for w in self.index()["watches"]])

    async def test_drop_deletes_only_that_watchs_own_snapshots(self):
        await self.mixed_store()
        own = [e["snapshot_id"] for e in self.entries(origin="trace_watch", automation_id="a1")]
        manual = [e["snapshot_id"] for e in self.entries(origin="manual")]
        other = [e["snapshot_id"] for e in self.entries(automation_id=OTHER)]
        self.assertEqual(len(own), 2)
        sent = len(self.core.sent)
        value = await self.remove(drop_snapshots=True)
        self.assertEqual(value["dropped_snapshot_count"], 2)
        left = sorted(e["snapshot_id"] for e in self.index()["snapshots"])
        self.assertEqual(left, sorted(manual + other))
        self.assertEqual(self.files(), sorted(manual + other))
        for snapshot_id in own:
            self.assertNotIn(snapshot_id.encode(), (self.root / c.MODEL / "index.json").read_bytes())
            self.assertNotIn(snapshot_id, self.service.signatures)
        # No Home Assistant call: the store is Engineering-local.
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual([w["automation_id"] for w in self.index()["watches"]], [OTHER])
        row = self.remove_rows()[-1]
        self.assertEqual((row[FLAG], row["dropped_snapshot_ids"]), (True, sorted(own)))
        self.assertEqual(row["automation_id"], "a1")

    async def test_the_other_watch_keeps_capturing_after_a_drop(self):
        await self.mixed_store()
        await self.remove(drop_snapshots=True)
        await self.capture("o2", path=5, item=OTHER)
        self.assertEqual(sorted(e["run_id"] for e in self.entries(automation_id=OTHER)),
                         ["o1", "o2"])

    async def test_a_watch_with_nothing_held_drops_nothing(self):
        await self.watched()
        value = await self.remove(drop_snapshots=True)
        self.assertEqual(value["dropped_snapshot_count"], 0)
        self.assertEqual(self.remove_rows()[-1]["dropped_snapshot_ids"], [])

    async def test_an_audit_failure_changes_nothing(self):
        await self.mixed_store()
        index = (self.root / c.MODEL / "index.json").read_bytes()
        files = self.files()
        self.audit.fail = True
        error = await self.refused(self.remove(drop_snapshots=True))
        self.assertEqual(error.reason, "audit_unavailable")
        self.assertEqual((self.root / c.MODEL / "index.json").read_bytes(), index)
        self.assertEqual(self.files(), files)
        self.assertEqual(len(self.entries(origin="trace_watch", automation_id="a1")), 2)

    async def test_an_unknown_watch_is_refused_and_nothing_is_dropped(self):
        await self.mixed_store()
        await self.remove()
        before, files = self.index()["snapshots"], self.files()
        error = await self.refused(self.remove(drop_snapshots=True))
        self.assertEqual(error.reason, "watch_not_found")
        self.assertEqual((self.index()["snapshots"], self.files()), (before, files))

    async def test_a_lapsed_watch_is_renewed_then_dropped(self):
        await self.add_watch(duration_hours=1)
        await self.poll()
        await self.capture("w1", path=1)
        own = [e["snapshot_id"] for e in self.entries(origin="trace_watch")]
        self.clock.now += 2 * 3600
        value, _ = await self.service.watch(action="list")
        self.assertEqual(value["watches"], [])
        error = await self.refused(self.remove(drop_snapshots=True))
        self.assertEqual(error.reason, "watch_not_found")
        self.assertEqual([e["snapshot_id"] for e in self.entries(origin="trace_watch")], own)
        value, _ = await self.service.watch(action="renew", automation_id="a1")
        self.assertEqual(value["renewed"][0]["outcome"], "reinstated")
        value = await self.remove(drop_snapshots=True)
        self.assertEqual(value["dropped_snapshot_count"], 1)
        self.assertEqual(self.entries(origin="trace_watch"), [])


class StuckTests(DropCase):
    async def test_a_refused_run_at_quota_marks_the_watch_stuck(self):
        await self.stuck_watch()
        row = await self.row()
        self.assertEqual((row["recent_protected_count"], row["stuck"]), (1, True))
        self.assertEqual(row["snapshots_held"], c.WATCH_QUOTA)
        await self.poll()
        health = self.service.watch_health()
        self.assertEqual(health["stuck"], [{"automation_id": "a1", "recent_protected_count": 1,
                                            "stuck_basis": "observed_refusal"}])
        self.assertEqual(health["stuck_count"], 1)

    async def test_stuck_outlasts_the_recent_window(self):
        # HAMCP-595: the refusal count ends with the window; the held
        # snapshots still leave nothing to evict, so the watch stays stuck.
        await self.stuck_watch()
        self.clock.now += c.RECENT_SECONDS
        row = await self.row()
        self.assertEqual((row["recent_protected_count"], row["stuck"], row["stuck_basis"]),
                         (0, True, "quota_full_unevictable"))
        self.assertEqual(row["uncaptured_runs"], 1)
        await self.poll()
        self.assertEqual(self.service.watch_health()["stuck"], [
            {"automation_id": "a1", "recent_protected_count": 0, "stuck_basis": "quota_full_unevictable"}])

    async def test_below_quota_is_not_stuck(self):
        await self.stuck_watch()
        with patch.object(c, "WATCH_QUOTA", 3):
            row = await self.row()
            self.assertEqual((row["recent_protected_count"], row["stuck"]), (1, False))

    async def test_a_churning_watch_is_not_stuck(self):
        await self.watched()
        for index, name in enumerate(("r1", "r2", "r3"), start=1):
            await self.capture(name, path=index)
        row = await self.row()
        self.assertEqual((row["recent_evicted_count"], row["recent_protected_count"],
                          row["stuck"]), (1, 0, False))

    async def test_drop_clears_a_stuck_watch(self):
        await self.stuck_watch()
        value = await self.remove(drop_snapshots=True)
        self.assertEqual(value["dropped_snapshot_count"], 2)
        self.assertEqual(self.service.recent_protections, {})
        health = self.service.watch_health()
        self.assertEqual((health["stuck"], health["stuck_count"]), ([], 0))
        self.assertEqual(self.index()["snapshots"], [])

    async def test_oldest_held_at(self):
        await self.watched()
        self.assertIsNone((await self.row())["oldest_held_at"])
        await self.capture("w1", path=1)
        first = self.entries(run_id="w1")[0]["captured_at_ms"]
        await self.capture("w2", path=2)
        self.assertEqual((await self.row())["oldest_held_at"], c.utc_text(first / 1000))
        await self.capture("w3", path=3)
        second = self.entries(run_id="w2")[0]["captured_at_ms"]
        self.assertEqual((await self.row())["oldest_held_at"], c.utc_text(second / 1000))

    async def test_runtime_fields_never_reach_the_store(self):
        await self.stuck_watch()
        await self.remove()
        await self.stuck_watch("again_")
        await self.remove(drop_snapshots=True)
        stored = all_store_bytes(self.root)
        for needle in (b"recent_protected", b"stuck", b"oldest_held", FLAG.encode(),
                       b"dropped_snapshot"):
            self.assertNotIn(needle, stored)
        await self.add_watch()
        self.assertEqual(set(self.stored()), STORED_WATCH_KEYS)

    def test_the_counter_scope(self):
        self.assertIn("since Engineering started", c.COUNTER_SCOPES["recent_protected_count"])


class ValidationTests(DropCase):
    def test_the_validator(self):
        for value in (True, False):
            c.validate_watch({"action": "remove", "automation_id": "a1", FLAG: value})
        refused = [{"action": "remove", "automation_id": "a1", FLAG: value}
                   for value in ("yes", "true", 1, 0, None, [])]
        refused += [{"action": "list", FLAG: False}, {"action": "list", FLAG: True},
                    {"action": "add", "automation_id": "a1", FLAG: False},
                    {"action": "add", "automation_id": "a1", FLAG: True},
                    {"action": "renew", "automation_id": "a1", FLAG: True},
                    {"action": "renew", "automation_id": "", FLAG: False},
                    {"action": "remove", "automation_id": "", FLAG: True}]
        for arguments in refused:
            with self.subTest(arguments=arguments):
                with self.assertRaises(c.TraceSnapshotError):
                    c.validate_watch(arguments)

    async def test_the_service_refuses_it_on_another_action(self):
        await self.mixed_store()
        before = (self.root / c.MODEL / "index.json").read_bytes()
        sent = len(self.core.sent)
        for action, automation_id in (("list", ""), ("add", "a1"), ("renew", "a1"),
                                      ("renew", "")):
            for value in (True, "yes"):
                with self.subTest(action=action, value=value):
                    error = await self.refused(self.service.watch(
                        action=action, automation_id=automation_id, drop_snapshots=value))
                    self.assertEqual(error.reason, "invalid_arguments")
        for value in ("yes", 1, None):
            with self.subTest(action="remove", value=value):
                error = await self.refused(self.remove(drop_snapshots=value))
                self.assertEqual(error.reason, "invalid_arguments")
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual((self.root / c.MODEL / "index.json").read_bytes(), before)

    def test_the_tool_schema(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        self.assertEqual(tool.parameters["properties"][FLAG],
                         {"default": False, "title": "Drop Snapshots", "type": "boolean"})
        self.assertNotIn(FLAG, tool.parameters.get("required", []))
        model = tool.fn_metadata.arg_model
        self.assertIs(model.model_validate(
            {"action": "remove", "automation_id": "a1", FLAG: True}).drop_snapshots, True)
        for value in ("true", 1, 0):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    model.model_validate({"action": "remove", "automation_id": "a1", FLAG: value})
        text = " ".join(tool.description.split())
        for phrase in ("drop_snapshots (remove only, refused on another action; default false) "
                       "also deletes that watch's own held snapshots from Engineering's store; "
                       "manual snapshots, other watches' snapshots and Home Assistant data are "
                       "never touched.",
                       "The audit row lists the deleted snapshot IDs",
                       "Without it remove keeps them until retention.",
                       "oldest_held_at", "recent_protected_count", "health names stuck watches"):
            self.assertIn(phrase, text)

    async def test_the_tool_refuses_before_any_core_call(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        for arguments in ({"action": "remove", "automation_id": "a1", FLAG: "yes"},
                          {"action": "remove", "automation_id": "a1", FLAG: 1},
                          {"action": "list", FLAG: False},
                          {"action": "add", "automation_id": "a1", FLAG: False},
                          {"action": "renew", "automation_id": "a1", FLAG: True}):
            with self.subTest(arguments=arguments):
                result = json.loads(await tool.run(arguments))
                self.assertIs(result["success"], False)
                self.assertEqual(result["error_code"], "invalid_request")
                self.assertEqual(result["details"]["reason"], "invalid_arguments")
                self.assertEqual(result["timing"]["home_assistant_request_count"], 0)
        self.assertEqual(self.core.sent, [])

    async def test_the_tool_passes_the_flag_to_the_service(self):
        await self.mixed_store()
        own = [e["snapshot_id"] for e in self.entries(origin="trace_watch", automation_id="a1")]
        kept = [e["snapshot_id"] for e in self.index()["snapshots"] if e["snapshot_id"] not in own]
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        runtime = type("Runtime", (), {"require": lambda _self: self.service})()
        with patch.object(tool_module, "TRACE_SNAPSHOTS", runtime):
            result = json.loads(await tool.run({"action": "remove", "automation_id": "a1", FLAG: True}))
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["data"]["dropped_snapshot_count"], 2)
        self.assertEqual([e["snapshot_id"] for e in self.index()["snapshots"]], kept)
        self.assertEqual(self.files(), sorted(kept))
        row = self.remove_rows()[-1]
        self.assertEqual((row[FLAG], row["dropped_snapshot_ids"]), (True, sorted(own)))

    def test_the_routing_allowlist_and_audit_parameters(self):
        self.assertIn(FLAG, _TRACE_SNAPSHOT_FIELDS["set_automation_trace_watch"])
        for tool_name, fields in _TRACE_SNAPSHOT_FIELDS.items():
            if tool_name != "set_automation_trace_watch":
                self.assertNotIn(FLAG, fields)
        audit = _trace_snapshot_audit_parameters(
            "set_automation_trace_watch", {"action": "remove", "automation_id": "a1", FLAG: True})
        self.assertIn(FLAG, audit["argument_fields"])
        self.assertIs(audit["unknown_fields_present"], False)


if __name__ == "__main__":
    unittest.main()
