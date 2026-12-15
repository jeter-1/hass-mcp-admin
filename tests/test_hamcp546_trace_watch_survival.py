"""HAMCP-546: trace watches that survive (release 2.12.0, PR B).

A watch lasts up to 2,160 hours and 168 by default (Josh, C3 and Q3). Its
warning window scales with the term. A lapse notice appears on
list_trace_snapshots, the watch list and health only, never on a get
(DA-M5). The eviction order is: an unreadable record, then the oldest
duplicate path, then, in executed mode, the oldest non-failure. With only
distinct failures held, a new failure evicts the oldest failure and
anything else is refused as failures_protected (Josh, C4; HAMCP-389).

Offline: the HAMCP-225 fake Core, audit, runtime and clock, and the
HAMCP-431 watch helpers. Every value is synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.hamcp446_descriptor_changes import HAMCP446_DESCRIPTIONS  # noqa: E402
from tests.hamcp546_descriptor_changes import HAMCP546_DESCRIPTIONS  # noqa: E402
from tests.test_hamcp225_trace_snapshots import (  # noqa: E402
    KNOWN, PACKAGE, all_store_bytes, header,
)
from tests.test_hamcp431_trace_watch_session import (  # noqa: E402
    RUNTIME_ONLY, STORED_WATCH_KEYS, SkipCase,
)
from ha_mcp_engineering.routing import _trace_snapshot_audit_parameters  # noqa: E402
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots import service as service_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots.service import TraceSnapshotService  # noqa: E402


HOUR = 3600
# HAMCP-546 runtime-only names: never written to the store.
RUNTIME_ONLY_546 = (b"ring_size", b"unreadable_evicted", b"warning_window",
                    b"watch_notice", b"trace_watch_expiring", b"counter_scopes")
ERROR_TEXT = "zz synthetic error"


def detail(row, **config):
    """A ``trace/get`` reply for ``row``; ``config`` adds to the synthetic config."""

    return {**row, "config": {"alias": "Synthetic", **config}, "context": {"id": "ctx"},
            "blueprint_inputs": None,
            "trace": {"trigger/0": [{"path": "trigger/0", "timestamp": "t"}],
                      "action/0": [{"path": "action/0", "result": {"ok": True}}]}}


def window_hours(term_hours):
    return c.warning_window_ms(term_hours * HOUR * 1000) / (HOUR * 1000)


class WatchCase(SkipCase):
    """One run captured per poll; ``path`` sets the run's last step, so its signature."""

    def add_run(self, run_id, execution="finished", *, path=0, error=None, **config):
        row = {**header(run_id, execution, error=error), "last_step": f"action/{path}"}
        self.core.runs.append(row)
        if config:
            self.core.details[run_id] = detail(row, **config)

    async def capture(self, run_id, execution="finished", **kwargs):
        self.add_run(run_id, execution, **kwargs)
        await self.poll()

    async def watched(self, mode="executed", **kwargs):
        await self.add_watch(mode=mode, **kwargs)
        await self.poll()

    def held(self):
        return [e["run_id"] for e in sorted(self.index()["snapshots"],
                                            key=service_module.capture_order)]

    def restart(self):
        self.service = TraceSnapshotService(self.root, self.core.command, self.runtime, self.audit,
                                            known_secrets=(KNOWN,), clock=self.clock)

    async def listed(self):
        value, _ = await self.service.list()
        return value

    def expiring_rows(self):
        return [row for row in self.audit.rows if row["event"] == "trace_watch_expiring"]


class LifetimeBoundsTests(WatchCase):
    """C3 and Q3: 1 to 2,160 hours, 168 by default; 2,161 is refused as today."""

    async def test_bounds_at_the_service(self):
        await self.add_watch("zz_synthetic_one", duration_hours=1)
        await self.add_watch("zz_synthetic_default")
        await self.add_watch("zz_synthetic_max", duration_hours=2160)
        value, _ = await self.service.watch(action="list")
        left = {w["automation_id"]: w["expires_in_seconds"] for w in value["watches"]}
        self.assertEqual(left, {"zz_synthetic_one": HOUR, "zz_synthetic_default": 168 * HOUR,
                                "zz_synthetic_max": 2160 * HOUR})
        self.assertEqual(value["limits"]["duration_hours"], 2160)
        self.assertEqual(value["limits"]["default_duration_hours"], 168)
        before = json.dumps(self.index(), sort_keys=True)
        for action, extra in (("add", {"automation_id": "zz_synthetic_over", "mode": "failures"}),
                              ("renew", {"automation_id": "zz_synthetic_max"}),
                              ("renew", {})):
            for hours in (2161, 0, True, 168.0):
                with self.subTest(action=action, hours=hours):
                    error = await self.refused(self.service.watch(action=action,
                                                                  duration_hours=hours, **extra))
                    self.assertEqual(error.reason, "invalid_arguments")
        self.assertEqual(json.dumps(self.index(), sort_keys=True), before)
        self.assertEqual(self.core.sent, [])

    async def test_renew_reaches_2160_hours_and_defaults_to_168(self):
        await self.add_watch(duration_hours=1)
        value, _ = await self.service.watch(action="renew", automation_id="a1",
                                            duration_hours=2160)
        self.assertEqual(value["watches"][0]["expires_in_seconds"], 2160 * HOUR)
        await self.add_watch("zz_synthetic_b", duration_hours=1)
        value, _ = await self.service.watch(action="renew", automation_id="zz_synthetic_b")
        row = next(w for w in value["watches"] if w["automation_id"] == "zz_synthetic_b")
        self.assertEqual(row["expires_in_seconds"], 168 * HOUR)

    def test_bounds_at_the_validator(self):
        for hours in (1, 168, 2160):
            c.validate_watch({"action": "add", "automation_id": "a1", "mode": "failures",
                              "duration_hours": hours})
            c.validate_watch({"action": "renew", "duration_hours": hours})
        for hours in (0, 2161, -1, True, 1.5, "168", None):
            with self.subTest(hours=hours):
                with self.assertRaises(c.TraceSnapshotError):
                    c.validate_watch({"action": "add", "automation_id": "a1",
                                      "mode": "failures", "duration_hours": hours})
        self.assertEqual((c.WATCH_MAX_HOURS, c.WATCH_DEFAULT_HOURS), (2160, 168))

    def test_the_audit_parameters_keep_only_an_in_bounds_duration(self):
        cases = ((2160, 2160), (1, 1), (2161, None), (0, None), (True, None))
        for hours, kept in cases:
            with self.subTest(hours=hours):
                audit = _trace_snapshot_audit_parameters("set_automation_trace_watch", {
                    "action": "add", "automation_id": "a1", "duration_hours": hours}, (KNOWN,))
                self.assertEqual(audit["duration_hours"], kept)
        audit = _trace_snapshot_audit_parameters("set_automation_trace_watch",
                                                 {"action": "add", "automation_id": "a1"}, (KNOWN,))
        self.assertEqual(audit["duration_hours"], 168)

    async def test_the_tool_refuses_2161_before_any_core_call(self):
        tool = tool_module.registered_tools()["set_automation_trace_watch"]
        self.assertEqual(tool.parameters["properties"]["duration_hours"],
                         {"default": 168, "maximum": 2160, "minimum": 1,
                          "title": "Duration Hours", "type": "integer"})
        for arguments in ({"action": "add", "automation_id": "a1", "duration_hours": 2161},
                          {"action": "renew", "automation_id": "a1", "duration_hours": 2161},
                          {"action": "renew", "duration_hours": 2161}):
            with self.subTest(arguments=arguments):
                rendered = json.loads(await tool.run(arguments))
                self.assertFalse(rendered["success"])
                self.assertEqual(rendered["error_code"], "invalid_request")
                self.assertEqual(rendered["details"]["reason"], "invalid_arguments")
                self.assertEqual(rendered["metadata"]["provider"], "none")
                self.assertEqual(rendered["timing"]["home_assistant_request_count"], 0)
        self.assertEqual(self.core.sent, [])

    def test_the_capability_and_descriptor_texts(self):
        source = (PACKAGE / "capabilities.py").read_text(encoding="utf-8")
        self.assertIn('"max_hours": 2160', source)
        self.assertIn("at most 20 watches and 2,160 hours;", source)
        self.assertEqual(HAMCP546_DESCRIPTIONS["list_trace_snapshots"]["HAMCP-446"],
                         HAMCP446_DESCRIPTIONS["list_trace_snapshots"]["2.12.0"])
        tool = tool_module.registered_tools()["list_trace_snapshots"]
        self.assertEqual(tool.description,
                         HAMCP546_DESCRIPTIONS["list_trace_snapshots"]["HAMCP-546"])
        watch_text = tool_module.registered_tools()["set_automation_trace_watch"].description
        for phrase in ("2,160", "168", "failures_protected", "ring_size", "counter_scopes"):
            self.assertIn(phrase, watch_text)

    def test_the_read_coverage_policy_states_the_bounds(self):
        # Cursor r1 R1-001: the hand-kept policy sentence survives --write.
        matrix = json.loads((Path(__file__).resolve().parents[1] / "docs"
                             / "read_coverage_matrix.json").read_text(encoding="utf-8"))

        def rows(node):
            if isinstance(node, dict):
                if node.get("tool") == "set_automation_trace_watch" and "policy" in node:
                    yield node["policy"]
                for value in node.values():
                    yield from rows(value)
            elif isinstance(node, list):
                for value in node:
                    yield from rows(value)

        policies = list(rows(matrix))
        self.assertEqual(len(policies), 1)
        self.assertIn(f"max {c.MAX_WATCHES} watches, {c.WATCH_MAX_HOURS:,} h, "
                      f"default {c.WATCH_DEFAULT_HOURS} h,", policies[0])


class WarningWindowTests(WatchCase):
    """C3: a tenth of the term, between 48 and 168 hours, and never over half of it."""

    def test_the_window_table(self):
        # HAMCP-610 (Josh, 2026-12-04, A9): the floor is 48 h, not 24 h.
        table = {1: 0.5, 4: 2, 24: 12, 48: 24, 72: 36, 168: 48, 240: 48, 720: 72,
                 1680: 168, 2160: 168}
        self.assertEqual({term: window_hours(term) for term in table}, table)

    async def test_a_watch_is_expiring_only_inside_its_own_window(self):
        await self.add_watch("zz_synthetic_long", duration_hours=2160)
        await self.add_watch("zz_synthetic_week")
        await self.add_watch("zz_synthetic_day", duration_hours=24)

        async def soon():
            value, _ = await self.service.watch(action="list")
            return {w["automation_id"]: (w["expiring_soon"], w["warning_window_hours"])
                    for w in value["watches"]}

        self.assertEqual(await soon(), {"zz_synthetic_long": (False, 168),
                                        "zz_synthetic_week": (False, 48),
                                        "zz_synthetic_day": (False, 12)})
        self.clock.now += 12 * HOUR
        self.assertEqual((await soon())["zz_synthetic_day"], (True, 12))
        self.clock.now += (120 - 12) * HOUR - 60
        self.assertEqual((await soon())["zz_synthetic_week"], (False, 48))
        self.clock.now += 60
        self.assertEqual((await soon())["zz_synthetic_week"], (True, 48))
        self.clock.now += (1992 - 120) * HOUR - 60
        self.assertEqual((await soon())["zz_synthetic_long"], (False, 168))
        self.clock.now += 60
        self.assertEqual((await soon())["zz_synthetic_long"], (True, 168))

    async def test_a_renewal_starts_a_new_term_and_window(self):
        await self.add_watch(duration_hours=24)
        self.clock.now += 20 * HOUR
        value, _ = await self.service.watch(action="renew", automation_id="a1",
                                            duration_hours=720)
        row = value["watches"][0]
        self.assertEqual((row["expiring_soon"], row["warning_window_hours"]), (False, 72))
        # The lifecycle field keeps reporting the cap (C-6).
        self.assertEqual(value["lifecycle"]["warning_window_hours"], 168)


class NoticeTests(WatchCase):
    """C6, DA-M5: the notice on the snapshot list, the watch list and health only."""

    async def test_no_notice_outside_the_window(self):
        await self.add_watch()
        await self.poll()
        self.assertNotIn("watch_notice", await self.listed())
        value, _ = await self.service.watch(action="list")
        self.assertNotIn("watch_notice", value)
        self.assertNotIn("watch_notice", self.service.watch_health())

    async def test_an_expiring_watch_is_named_on_the_three_surfaces(self):
        await self.add_watch(duration_hours=24)
        self.clock.now += 20 * HOUR
        await self.poll()
        expected = {
            "expiring_count": 1, "soonest_hours_left": round((4 * HOUR - 60) / HOUR, 1),
            "lapsed_count": 0,
            "items": [{"automation_id": "a1", "status": "expiring",
                       "expires_at": c.utc_text(self.clock.now - 20 * HOUR + 24 * HOUR - 60),
                       "hours_left": round((4 * HOUR - 60) / HOUR, 1), "window_hours": 12}],
            "items_total": 1,
            "renew_with": "set_automation_trace_watch(action=\"renew\")",
        }
        self.assertEqual((await self.listed())["watch_notice"], expected)
        value, _ = await self.service.watch(action="list")
        self.assertEqual(value["watch_notice"], expected)
        self.assertEqual(self.service.watch_health()["watch_notice"], expected)

    async def test_a_lapsed_watch_is_named_for_seven_days(self):
        await self.add_watch(duration_hours=1)
        self.clock.now += 2 * HOUR
        notice = (await self.listed())["watch_notice"]
        self.assertEqual((notice["expiring_count"], notice["lapsed_count"],
                          notice["soonest_hours_left"]), (0, 1, None))
        self.assertEqual(notice["items"], [{
            "automation_id": "a1", "status": "lapsed", "reason": "expired",
            "expired_at": c.utc_text(self.clock.now - 2 * HOUR + HOUR)}])
        self.clock.now += c.LAPSED_RETENTION_SECONDS
        self.assertNotIn("watch_notice", await self.listed())

    async def test_items_are_capped_and_counted(self):
        for number in range(12):
            await self.add_watch(f"zz_synthetic_{number:02d}", duration_hours=24 + number)
        self.clock.now += 20 * HOUR
        notice = (await self.listed())["watch_notice"]
        self.assertEqual((notice["expiring_count"], notice["items_total"], len(notice["items"])),
                         (12, 12, c.NOTICE_ITEMS))
        self.assertEqual([item["automation_id"] for item in notice["items"]],
                         [f"zz_synthetic_{number:02d}" for number in range(10)])

    async def test_the_notice_is_screened(self):
        await self.add_watch(KNOWN, duration_hours=24)
        self.clock.now += 20 * HOUR
        await self.poll()
        listed = await self.listed()
        value, _ = await self.service.watch(action="list")
        health = self.service.watch_health()
        for surface in (listed, value, health):
            notice = surface["watch_notice"]
            self.assertEqual(notice["expiring_count"], 1)
            self.assertNotIn(KNOWN, json.dumps(surface))

    async def test_the_gets_and_a_capture_carry_the_notice(self):
        # HAMCP-610 (Josh, 2026-12-04, N1): superseding HAMCP-546 C-6, every
        # trace-family reply carries the notice while a watch is due. The
        # automation and script gets read it through the tool module.
        await self.add_watch(duration_hours=24)
        self.add_run("r1")
        await self.poll()
        self.clock.now += 20 * HOUR
        self.assertIn("watch_notice", await self.listed())
        snapshot_id = self.index()["snapshots"][0]["snapshot_id"]
        for view in ("summary", "full"):
            value, _ = await self.service.get(snapshot_id=snapshot_id, view=view)
            self.assertNotIn("watch_notice", json.dumps(value))  # the service; the tool adds it
        self.assertIsNotNone(self.service.trace_notice())
        self.assertEqual(self.service.trace_notice()["expiring_count"], 1)
        self.assertIn("trace_notice", (PACKAGE / "tools/trace_snapshots.py").read_text(encoding="utf-8"))
        self.assertIn("_trace_watch_notice", (PACKAGE / "tools/compatibility.py").read_text(encoding="utf-8"))
        # The trace readers that never reach the watch tools stay untouched.
        for name in ("script_traces.py", "trace_normalization.py", "trace_path_summary.py"):
            self.assertNotIn("watch_notice", (PACKAGE / name).read_text(encoding="utf-8"))

    async def test_add_renew_and_remove_carry_no_notice(self):
        # Cursor r1 R1-002: of the watch actions only list carries it.
        await self.add_watch(duration_hours=24)
        await self.add_watch("zz_synthetic_b", duration_hours=24)
        self.clock.now += 20 * HOUR
        value, _ = await self.service.watch(action="list")
        self.assertEqual(value["watch_notice"]["expiring_count"], 2)
        for action, arguments in (
                ("add", {"automation_id": "zz_synthetic_c", "mode": "failures"}),
                ("renew", {"automation_id": "zz_synthetic_b"}),
                ("remove", {"automation_id": "zz_synthetic_c"})):
            with self.subTest(action=action):
                value, _ = await self.service.watch(action=action, **arguments)
                self.assertNotIn("watch_notice", json.dumps(value))
        value, _ = await self.service.watch(action="list")
        self.assertEqual(value["watch_notice"]["expiring_count"], 1)

    async def test_the_notice_sends_nothing_to_core_and_writes_nothing(self):
        await self.add_watch(duration_hours=24)
        await self.poll()
        self.clock.now += 20 * HOUR
        sent = list(self.core.sent)
        before = all_store_bytes(self.root)
        self.assertIn("watch_notice", await self.listed())
        value, _ = await self.service.watch(action="list")
        self.assertIn("watch_notice", value)
        self.assertEqual(self.core.sent, sent)
        self.assertEqual(all_store_bytes(self.root), before)


class ExpiringAuditTests(WatchCase):
    """Design f2: one trace_watch_expiring row per watch per term, best effort."""

    async def test_one_row_per_term(self):
        await self.add_watch(duration_hours=24)
        self.clock.now += 11 * HOUR
        await self.listed()
        self.assertEqual(self.expiring_rows(), [])
        self.clock.now += HOUR
        await self.listed()
        await self.poll()
        await self.service.watch(action="list")
        rows = self.expiring_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual({key: rows[0][key] for key in (
            "tool_name", "result_status", "automation_id", "window_hours")},
            {"tool_name": "set_automation_trace_watch", "result_status": "expiring",
             "automation_id": "a1", "window_hours": 12})
        await self.service.watch(action="renew", automation_id="a1", duration_hours=24)
        await self.listed()
        self.assertEqual(len(self.expiring_rows()), 1)
        self.clock.now += 12 * HOUR
        await self.listed()
        self.assertEqual(len(self.expiring_rows()), 2)

    async def test_a_failed_row_is_tried_again(self):
        await self.add_watch(duration_hours=24)
        self.clock.now += 13 * HOUR
        self.audit.fail = True
        await self.listed()
        self.assertEqual(self.expiring_rows(), [])
        self.assertEqual(self.service.announced, frozenset())
        self.audit.fail = False
        await self.listed()
        await self.listed()
        self.assertEqual(len(self.expiring_rows()), 1)

    async def test_a_removed_watch_is_forgotten(self):
        await self.add_watch(duration_hours=24)
        self.clock.now += 13 * HOUR
        await self.listed()
        await self.service.watch(action="remove", automation_id="a1")
        await self.listed()
        self.assertEqual(self.service.announced, frozenset())


class FailureProtectionCornerTests(WatchCase):
    """The ruling's corner at the real quota of 20 (Josh, C4; HAMCP-389)."""

    async def fill(self):
        self.assertEqual(c.WATCH_QUOTA, 20)
        await self.watched()
        for number in range(20):
            await self.capture(f"f{number:02d}", "error", path=number)
        self.assertEqual(len(self.held()), 20)

    async def test_a_new_distinct_failure_evicts_the_oldest_failure(self):
        await self.fill()
        await self.capture("f20", "aborted", path=20)
        held = self.held()
        self.assertEqual((held[0], held[-1], len(held)), ("f01", "f20", 20))
        row = self.stored()
        self.assertEqual((row["captured_count"], row["evicted_count"], row["uncaptured_runs"]),
                         (21, 1, 0))

    async def test_a_new_success_is_refused_and_nothing_is_evicted(self):
        await self.fill()
        await self.capture("r20", path=20)
        self.assertEqual(self.held(), [f"f{number:02d}" for number in range(20)])
        row = self.stored()
        self.assertEqual((row["captured_count"], row["evicted_count"], row["uncaptured_runs"]),
                         (20, 0, 1))
        rows = [r for r in self.audit.rows if r["event"] == "trace_watch_capture"]
        self.assertEqual(len(rows), 20)

    async def test_a_distinct_error_only_failure_is_protected(self):
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched()
            await self.capture("e1", error=ERROR_TEXT, path=1)
            await self.capture("r2", path=2)
            await self.capture("r3", path=3)
            self.assertEqual(self.held(), ["e1", "r3"])
            await self.capture("e4", error=ERROR_TEXT, path=4)
            self.assertEqual(self.held(), ["e1", "e4"])
            await self.capture("r5", path=5)
        self.assertEqual(self.held(), ["e1", "e4"])
        self.assertEqual(self.stored()["uncaptured_runs"], 1)


class EvictionOrderTests(WatchCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        patcher = patch.object(c, "WATCH_QUOTA", 3)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_oldest_duplicate_goes_before_a_non_failure(self):
        await self.watched()
        await self.capture("r1", path=1)
        await self.capture("f2", "error", path=2)
        await self.capture("f3", "error", path=2)
        await self.capture("r4", path=4)
        self.assertEqual(self.held(), ["r1", "f3", "r4"])

    async def test_an_error_only_failure_duplicates_a_success_on_the_same_path(self):
        await self.watched()
        await self.capture("f0", "error", path=0)
        await self.capture("e1", error=ERROR_TEXT, path=1)
        await self.capture("r2", path=1)
        await self.capture("r3", path=3)
        self.assertEqual(self.held(), ["f0", "r2", "r3"])

    async def test_the_new_capture_counts_toward_a_duplicate(self):
        await self.watched()
        await self.capture("f1", "error", path=1)
        await self.capture("f2", "error", path=2)
        await self.capture("f3", "error", path=3)
        await self.capture("f4", "error", path=2)
        self.assertEqual(self.held(), ["f1", "f3", "f4"])

    async def test_failures_mode_takes_the_oldest_duplicate_else_the_oldest(self):
        await self.watched(mode="failures")
        await self.capture("f1", "error", path=1)
        await self.capture("f2", "error", path=2)
        await self.capture("f3", "error", path=2)
        await self.capture("f4", "error", path=4)
        self.assertEqual(self.held(), ["f1", "f3", "f4"])
        await self.capture("f5", "error", path=5)
        self.assertEqual(self.held(), ["f3", "f4", "f5"])
        self.assertEqual(self.stored()["uncaptured_runs"], 0)

    async def test_failures_mode_takes_the_oldest_even_past_a_held_success(self):
        # A re-add switches the mode and keeps what the watch holds.
        await self.watched()
        await self.capture("f1", "error", path=1)
        await self.capture("r2", path=2)
        await self.capture("f3", "error", path=3)
        await self.add_watch(mode="failures")
        await self.capture("f4", "error", path=4)
        self.assertEqual(self.held(), ["r2", "f3", "f4"])

    async def test_an_unreadable_record_goes_first_and_is_counted(self):
        await self.watched()
        await self.capture("r1", path=1)
        await self.capture("f2", "error", path=2)
        await self.capture("f3", "error", path=3)
        # The cache knows every held signature until a restart; after one
        # the record must be read, and a damaged record is evicted first.
        self.restart()
        entry = next(e for e in self.index()["snapshots"] if e["run_id"] == "f3")
        path = self.root / c.MODEL / "records" / (entry["snapshot_id"] + ".json")
        path.write_bytes(b"{}")
        await self.capture("r4", path=4)
        self.assertEqual(self.held(), ["r1", "f2", "r4"])
        self.assertFalse(path.exists())
        row = await self.row()
        self.assertEqual((row["evicted_count"], row["unreadable_evicted_count"]), (1, 1))
        self.restart()
        row = await self.row()
        self.assertEqual((row["evicted_count"], row["unreadable_evicted_count"]), (1, 0))


class GeneratedSequenceTests(WatchCase):
    """A seeded sequence of paths and outcomes against a model of the ruling."""

    QUOTA = 4
    STEPS = 48

    @staticmethod
    def model(held, new, mode, quota):
        """``(held after, refused)``; ``held`` is ``[(run_id, signature, failure)]`` oldest first."""

        if len(held) < quota:
            return [*held, new], False
        counts = {new[1]: 1}
        for item in held:
            counts[item[1]] = counts.get(item[1], 0) + 1
        duplicate = next((item for item in held if counts[item[1]] > 1), None)
        ordinary = next((item for item in held if not item[2]), None)
        if duplicate is not None:
            victim = duplicate
        elif mode == "failures":
            victim = held[0]
        elif ordinary is not None:
            victim = ordinary
        elif new[2]:
            victim = held[0]
        else:
            return held, True
        return [item for item in held if item is not victim] + [new], False

    async def sequence(self, seed, mode, restart_at=None):
        generator = random.Random(546_000 + seed)
        await self.watched(mode=mode)
        expected, refused, offered = [], 0, 0
        for step in range(self.STEPS):
            if step == restart_at:
                self.restart()
            kind = generator.choice(("success", "failure", "error_only"))
            path = generator.randrange(4)
            run_id = f"z{step:03d}"
            execution = "error" if kind == "failure" else "finished"
            error = ERROR_TEXT if kind == "error_only" else None
            await self.capture(run_id, execution, path=path, error=error)
            failure = kind != "success"
            if mode == "failures" and not failure:
                continue
            offered += 1
            expected, was_refused = self.model(expected, (run_id, (execution, path), failure),
                                               mode, self.QUOTA)
            refused += was_refused
            with self.subTest(seed=seed, mode=mode, step=step):
                self.assertEqual(self.held(), [item[0] for item in expected])
        row = self.stored()
        self.assertEqual(row["uncaptured_runs"], refused)
        self.assertEqual(row["captured_count"] + row["uncaptured_runs"], offered)
        self.assertEqual(row["captured_count"] - row["evicted_count"], len(self.held()))
        return refused

    async def test_generated_sequences(self):
        refusals = {}
        with patch.object(c, "WATCH_QUOTA", self.QUOTA):
            for seed in range(3):
                for mode in ("executed", "failures"):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    refusals[(seed, mode)] = await self.sequence(
                        seed, mode, restart_at=self.STEPS // 2 if seed == 2 else None)
        # Failures mode never refuses; executed mode met the corner at least once.
        self.assertEqual({key: n for key, n in refusals.items() if key[1] == "failures"},
                         {(seed, "failures"): 0 for seed in range(3)})
        self.assertGreater(sum(n for key, n in refusals.items() if key[1] == "executed"), 0)

    async def test_all_distinct_failures_corner_in_a_sequence(self):
        with patch.object(c, "WATCH_QUOTA", self.QUOTA):
            await self.watched()
            for number in range(self.QUOTA):
                await self.capture(f"f{number}", "failed_single", path=number)
            await self.capture("r9", path=9)
            await self.capture("e9", error=ERROR_TEXT, path=8)
        self.assertEqual(self.held(), ["f1", "f2", "f3", "e9"])
        self.assertEqual(self.stored()["uncaptured_runs"], 1)


class SignatureCacheTests(WatchCase):
    async def test_the_cache_holds_only_held_snapshots_and_rebuilds_after_a_restart(self):
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched()
            await self.capture("f1", "error", path=1)
            await self.capture("r2", path=2)
            held = {e["snapshot_id"] for e in self.index()["snapshots"]}
            self.assertEqual(set(self.service.signatures), held)
            self.restart()
            self.assertEqual(self.service.signatures, {})
            await self.capture("r3", path=3)
            self.assertEqual(self.held(), ["f1", "r3"])
            self.assertEqual(set(self.service.signatures),
                             {e["snapshot_id"] for e in self.index()["snapshots"]})

    async def test_a_store_read_failure_on_a_cache_miss_stores_nothing(self):
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched()
            await self.capture("f1", "error", path=1)
            await self.capture("r2", path=2)
            self.restart()
            before = self.held()

            def broken(entry):
                raise service_module.StoreError("store_unavailable")

            self.add_run("r3", path=3)
            with patch.object(self.service.store, "read_record", broken):
                error = await self.refused(self.poll())
            self.assertEqual(error.reason, "store_unavailable")
            self.assertEqual(self.held(), before)
            self.assertEqual(self.stored()["captured_count"], 2)
            # The run was not marked seen, so the next poll takes it.
            await self.poll()
            self.assertEqual(self.held(), ["f1", "r3"])


class BatchCommitTests(WatchCase):
    """One poll captures up to five runs; a later one never reads an earlier one's
    unwritten record, so none is evicted as unreadable."""

    async def batch(self, *runs):
        for run_id, execution, path in runs:
            self.add_run(run_id, execution, path=path)
        await self.poll()

    async def assert_clean(self, overlap=()):
        """No unreadable eviction; counts reconcile; files match the index.

        ``overlap`` names this poll's captures that a later capture in the
        same poll evicts by the C4 rules. HAMCP-566: the audit row lists
        those once, as evicted only, and counts them.
        """

        row = await self.row()
        self.assertEqual(row["unreadable_evicted_count"], 0)
        self.assertEqual(row["captured_count"] - row["evicted_count"], len(self.held()))
        runs = {e["snapshot_id"]: e["run_id"] for e in self.index()["snapshots"]}
        kept, same_poll = set(), 0
        for audit in (r for r in self.audit.rows if r["event"] == "trace_watch_capture"):
            self.assertFalse(set(audit["snapshot_ids"]) & set(audit["evicted_snapshot_ids"]))
            kept |= set(audit["snapshot_ids"])
            same_poll += audit.get("same_poll_store_evict_count", 0)
        self.assertEqual(same_poll, len(overlap))
        self.assertLessEqual(set(runs), kept)
        records = self.root / c.MODEL / "records"
        self.assertEqual({p.stem for p in records.glob("*.json")},
                         {e["snapshot_id"] for e in self.index()["snapshots"]})

    async def test_executed_mode_at_quota(self):
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched()
            await self.capture("r1", path=1)
            await self.capture("r2", path=2)
            await self.batch(("r3", "finished", 3), ("r4", "finished", 4))
            self.assertEqual(self.held(), ["r2", "r3", "r4"])
            await self.assert_clean()

    async def test_failures_mode_at_quota(self):
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched(mode="failures")
            await self.capture("f1", "error", path=1)
            await self.capture("f2", "error", path=2)
            await self.batch(("f3", "error", 3), ("f4", "aborted", 4))
            self.assertEqual(self.held(), ["f2", "f3", "f4"])
            await self.assert_clean()

    async def test_five_runs_in_one_poll_past_the_quota(self):
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched()
            await self.capture("r0", path=0)
            # Snapshot IDs that fall as the runs rise: a tie broken by the ID
            # would evict the newest of this poll first.
            falling = iter(range(10**6, 0, -1))
            with patch.object(service_module.secrets, "token_hex",
                              lambda size: f"{next(falling):0{2 * size}x}"):
                await self.batch(*((f"r{n}", "finished", n) for n in range(1, 6)))
            self.assertEqual(self.held(), ["r3", "r4", "r5"])
            # r0 goes, then r1 and r2 from this same poll: the oldest non-failures.
            await self.assert_clean(overlap=("r1", "r2"))

    async def test_one_poll_keeps_the_latest_starts_not_the_largest_run_ids(self):
        # Cursor r2 R2-001: run IDs sort opposite to their starts, so only
        # the start in capture_order keeps the three latest runs.
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched()
            for minute, run_id in enumerate(("q5", "q4", "q3", "q2", "q1"), start=1):
                self.core.runs.append({**header(run_id, minute=minute),
                                       "last_step": f"action/{minute}"})
            await self.poll()
            self.assertEqual(self.held(), ["q3", "q2", "q1"])
            await self.assert_clean(overlap=("q5", "q4"))

    async def test_a_same_poll_duplicate_is_compared_by_its_prepared_path(self):
        # Cursor r2 R2-002: d2 duplicates d1's path, which is not on disk yet;
        # the older distinct failure f0 stays.
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched(mode="failures")
            await self.capture("f0", "error", path=0)
            await self.batch(("d1", "error", 1), ("d2", "error", 1))
            self.assertEqual(self.held(), ["f0", "d2"])
            await self.assert_clean(overlap=("d1",))

    async def test_two_distinct_failures_in_one_poll_at_twenty(self):
        self.assertEqual(c.WATCH_QUOTA, 20)
        await self.watched()
        for number in range(20):
            await self.capture(f"f{number:02d}", "error", path=number)
        await self.batch(("f20", "aborted", 20), ("f21", "error", 21))
        self.assertEqual(self.held(), [f"f{number:02d}" for number in range(2, 22)])
        row = self.stored()
        self.assertEqual((row["captured_count"], row["evicted_count"], row["uncaptured_runs"]),
                         (22, 2, 0))
        await self.assert_clean()

    async def test_a_success_after_a_failure_in_one_poll_at_twenty_is_refused(self):
        await self.watched()
        for number in range(20):
            await self.capture(f"f{number:02d}", "error", path=number)
        await self.batch(("f20", "error", 20), ("r21", "finished", 21))
        self.assertEqual(self.held(), [f"f{number:02d}" for number in range(1, 21)])
        self.assertEqual(self.stored()["uncaptured_runs"], 1)
        await self.assert_clean()


class CounterTests(WatchCase):
    async def test_counters_reconcile_across_captures_evictions_refusals_and_a_restart(self):
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched()
            for number in range(3):
                await self.capture(f"f{number}", "error", path=number)
            await self.capture("r3", path=3)          # refused: only distinct failures
            await self.capture("f4", "error", path=4)  # evicts f0
            self.restart()
            entry = next(e for e in self.index()["snapshots"] if e["run_id"] == "f1")
            (self.root / c.MODEL / "records" / (entry["snapshot_id"] + ".json")).write_bytes(b"x")
            await self.capture("f5", "error", path=5)  # evicts the unreadable f1
            await self.capture("f6", "error", path=4)  # evicts f4, the oldest duplicate
            row = await self.row()
        self.assertEqual(self.held(), ["f2", "f5", "f6"])
        self.assertEqual({key: row[key] for key in c.COUNTER_SCOPES}, {
            "captured_count": 6, "evicted_count": 3, "unreadable_evicted_count": 1,
            "snapshots_held": 3, "uncaptured_runs": 1,
            "duplicate_condition_blocked_count": 0,
            # HAMCP-389: runtime only; r3's refusal was before the restart.
            "recent_protected_count": 0,
            # HAMCP-750: runtime only, like recent_protected_count.
            "filtered_out_count": 0})
        self.assertEqual(row["captured_count"] - row["evicted_count"], row["snapshots_held"])
        value, _ = await self.service.watch(action="list")
        self.assertEqual(value["counter_scopes"], c.COUNTER_SCOPES)
        self.assertEqual(set(c.COUNTER_SCOPES), {"captured_count", "evicted_count",
                                                 "unreadable_evicted_count", "snapshots_held",
                                                 "uncaptured_runs",
                                                 "duplicate_condition_blocked_count",
                                                 "recent_protected_count",
                                                 "filtered_out_count"})

    async def test_no_extra_core_frames(self):
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched()
            for number in range(4):
                await self.capture(f"f{number}", "error", path=number)
            self.restart()
            await self.capture("f9", "error", path=9)
            self.clock.now += 2 * c.WATCH_DEFAULT_HOURS * HOUR
            await self.listed()
        kinds = [(p["type"], p.get("run_id")) for p in self.core.sent]
        gets = [run_id for kind, run_id in kinds if kind == "trace/get"]
        self.assertEqual(gets, ["f0", "f1", "f2", "f3", "f9"])
        self.assertEqual({kind for kind, _ in kinds}, {"trace/list", "trace/get"})


class RingSizeTests(WatchCase):
    async def test_assumed_until_a_capture_then_from_the_config(self):
        await self.watched()
        row = await self.row()
        self.assertEqual((row["ring_size"], row["ring_size_source"]), (5, "assumed_default"))
        await self.capture("r1", trace={"stored_traces": 12})
        row = await self.row()
        self.assertEqual((row["ring_size"], row["ring_size_source"]), (12, "trace_config"))
        await self.capture("r2")
        row = await self.row()
        self.assertEqual((row["ring_size"], row["ring_size_source"]), (5, "trace_config"))

    def test_an_unreadable_ring_is_assumed(self):
        def record(config):
            return {"trace": {"config": config}}

        cases = [
            (record({"alias": "Synthetic"}), (5, "trace_config")),
            (record({"trace": {}}), (5, "trace_config")),
            (record({"trace": {"stored_traces": 1}}), (1, "trace_config")),
            (record({"trace": {"stored_traces": 0}}), (5, "assumed_default")),
            (record({"trace": {"stored_traces": True}}), (5, "assumed_default")),
            (record({"trace": {"stored_traces": "12"}}), (5, "assumed_default")),
            (record({"trace": {"stored_traces": 12.0}}), (5, "assumed_default")),
            (record({"trace": "zz"}), (5, "assumed_default")),
            (record(None), (5, "assumed_default")),
            ({}, (5, "assumed_default")),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(service_module.ring_size(value), expected)

    async def test_a_larger_ring_reports_a_gap_only_when_full(self):
        await self.watched()
        await self.capture("r1", trace={"stored_traces": 7})
        for number in range(2, 7):
            self.add_run(f"r{number}", trace={"stored_traces": 7})
        await self.poll()
        self.assertEqual((await self.row())["retention_gap_polls"], 0)
        self.add_run("r7", trace={"stored_traces": 7})
        await self.poll()
        self.assertEqual((await self.row())["retention_gap_polls"], 1)

    async def test_the_assumed_ring_reports_a_gap_at_five(self):
        await self.watched()
        for number in range(1, 6):
            self.add_run(f"r{number}", trace={"stored_traces": "zz"})
        await self.poll()
        row = await self.row()
        self.assertEqual((row["ring_size_source"], row["retention_gap_polls"]),
                         ("assumed_default", 1))


class NothingPersistedTests(WatchCase):
    async def test_the_new_runtime_fields_never_reach_the_store(self):
        with patch.object(c, "WATCH_QUOTA", 2):
            await self.watched(duration_hours=24)
            for number in range(3):
                await self.capture(f"r{number}", path=number, trace={"stored_traces": 9})
            self.restart()
            entry = self.index()["snapshots"][0]
            (self.root / c.MODEL / "records" / (entry["snapshot_id"] + ".json")).write_bytes(b"x")
            await self.capture("r3", path=3)
            self.clock.now += 20 * HOUR
            await self.listed()
            value, _ = await self.service.watch(action="list")
        self.assertIn("watch_notice", value)
        self.assertEqual(value["watches"][0]["unreadable_evicted_count"], 1)
        self.assertEqual(len(self.expiring_rows()), 1)
        stored = all_store_bytes(self.root)
        for needle in (*RUNTIME_ONLY, *RUNTIME_ONLY_546):
            self.assertNotIn(needle, stored)
        self.assertEqual(set(self.stored()), STORED_WATCH_KEYS)


class ConstantsTests(unittest.TestCase):
    def test_go_values(self):
        self.assertEqual((c.WATCH_MAX_HOURS, c.WATCH_DEFAULT_HOURS, c.EXPIRY_WARNING_HOURS,
                          c.EXPIRY_WARNING_MIN_HOURS, c.NOTICE_ITEMS), (2160, 168, 168, 48, 10))
        # C6: no larger caps.
        self.assertEqual((c.WATCH_QUOTA, c.WATCH_STORE_SNAPSHOTS, c.WATCH_STORE_BYTES),
                         (20, 400, 100 * 1024 * 1024))
        self.assertEqual((service_module.RING_FROM_CONFIG, service_module.RING_ASSUMED),
                         ("trace_config", "assumed_default"))


if __name__ == "__main__":
    unittest.main()
