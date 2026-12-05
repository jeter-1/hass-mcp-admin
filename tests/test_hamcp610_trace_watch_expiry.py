"""HAMCP-610: a trace watch's expiry is announced, not only recorded.

Release 2.15.0, sheet A9 (Josh, 2026-12-04): the warning window keeps at least
48 h; every trace-family reply carries the bounded ``watch_notice``; one
fixed-text mobile push goes out per watch term when the warning window opens
and one when the watch lapses, through the approval notification service and
only when it is configured. Synthetic identifiers only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp225_trace_snapshots import KNOWN, VERSION, ServiceCase  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.governance.approval_notifications import (  # noqa: E402
    ApprovalNotificationManager,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402
from ha_mcp_engineering.trace_snapshots import service as service_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots.runtime import TraceSnapshotRuntime  # noqa: E402
from ha_mcp_engineering.trace_snapshots.store import StoreError  # noqa: E402


HOUR = 3600
AUTHORITY = (7, VERSION)
SLUG = "abc12345_synthetic_addon"
WATCH_A = "a" * 32
SERVICE = "notify.mobile_app_synthetic_phone"
# A planted identifier and secret-shaped text that must never reach a push.
PLANTED_ID = "synthetic_planted_automation_id"


class FakeNotifier:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def notify_trace_watch(self, kind, watch_id, expires_at_ms):
        self.calls.append((kind, watch_id, expires_at_ms))
        if self.fail:
            raise RuntimeError("synthetic notifier failure")
        return True


class FakeRest:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.error is not None:
            raise self.error
        return {"context": {"id": "synthetic"}}


class CapturingAudit:
    def __init__(self):
        self.rows = []

    def write(self, record):
        self.rows.append(record)
        return True


def manager(rest, *, service=SERVICE, audit=None, resolver="ok"):
    async def identity():
        return SimpleNamespace(slug=SLUG)

    return ApprovalNotificationManager(
        rest, audit, service=service, timeout_seconds=2,
        addon_identity_resolver=identity if resolver == "ok" else None)


class WatchCase(ServiceCase):
    async def add(self, automation_id, hours=100):
        value, _ = await self.service.watch(
            action="add", automation_id=automation_id, duration_hours=hours)
        return value

    async def tick(self):
        await self.service.poll_once(authority=AUTHORITY)

    def watches(self):
        return self.service.store.load_index()["watches"]


class WindowTests(unittest.TestCase):
    def test_the_minimum_window_is_48_hours(self):
        self.assertEqual(c.EXPIRY_WARNING_MIN_HOURS, 48)
        hour = 3_600_000
        # A tenth of a 100 h term is 10 h; the floor lifts it to 48 h.
        self.assertEqual(c.warning_window_ms(100 * hour), 48 * hour)
        # At most half the term still applies: 72 h gives 36 h, 4 h gives 2 h.
        self.assertEqual(c.warning_window_ms(72 * hour), 36 * hour)
        self.assertEqual(c.warning_window_ms(4 * hour), 2 * hour)
        # The cap is unchanged.
        self.assertEqual(c.warning_window_ms(5000 * hour), c.EXPIRY_WARNING_HOURS * hour)


class WindowServiceTests(WatchCase):
    async def test_a_watch_is_expiring_exactly_inside_the_window(self):
        await self.add("a1", 100)
        self.clock.now += 51 * HOUR  # 49 h left
        await self.tick()
        self.assertIsNone(self.service.trace_notice())
        self.clock.now += 2 * HOUR  # 47 h left
        await self.tick()
        notice = self.service.trace_notice()
        self.assertEqual((notice["expiring_count"], notice["items"][0]["status"]),
                         (1, "expiring"))
        self.assertEqual(notice["items"][0]["window_hours"], 48.0)


class NoticeTests(WatchCase):
    async def test_none_when_nothing_is_due_or_not_yet_observed(self):
        self.assertIsNone(self.service.trace_notice())
        await self.add("a1", 100)
        self.assertIsNone(self.service.trace_notice())

    async def test_expiring_then_lapsed_from_memory_only(self):
        await self.add("a1", 100)
        self.clock.now += 60 * HOUR
        await self.tick()
        sent = len(self.core.sent)
        files = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        notice = self.service.trace_notice()
        self.assertEqual(notice["expiring_count"], 1)
        self.assertEqual(notice["renew_with"], 'set_automation_trace_watch(action="renew")')
        # Reading the notice made no Core call and wrote nothing.
        self.assertEqual(len(self.core.sent), sent)
        self.assertEqual(files, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.clock.now += 50 * HOUR
        await self.tick()
        notice = self.service.trace_notice()
        self.assertEqual((notice["expiring_count"], notice["lapsed_count"]), (0, 1))
        self.assertEqual(notice["items"][0]["status"], "lapsed")

    async def test_a_failure_building_the_notice_gives_none(self):
        await self.add("a1", 100)
        self.clock.now += 60 * HOUR
        await self.tick()
        with patch.object(service_module, "sanitize_trace_detail",
                          side_effect=RuntimeError("synthetic")):
            self.assertIsNone(self.service.trace_notice())
        self.service.summary = "not a summary"
        self.assertIsNone(self.service.trace_notice())

    async def test_the_notice_is_screened_for_known_secrets(self):
        await self.add(KNOWN, 100)
        self.clock.now += 60 * HOUR
        await self.tick()
        self.assertNotIn(KNOWN, json.dumps(self.service.trace_notice()))


class RuntimeTests(unittest.TestCase):
    def test_unconfigured_runtime_gives_no_notice_and_attach_is_safe(self):
        runtime = TraceSnapshotRuntime()
        self.assertIsNone(runtime.trace_notice())
        runtime.attach_notifier(FakeNotifier())  # no service yet: nothing happens
        self.assertIsNone(runtime.service)

    def test_a_failing_service_gives_no_notice(self):
        runtime = TraceSnapshotRuntime()
        runtime.service = SimpleNamespace(trace_notice=lambda: 1 / 0)
        self.assertIsNone(runtime.trace_notice())


class ReplyCase(WatchCase):
    """Every trace-family reply carries the notice while one is due."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.runtime_holder = TraceSnapshotRuntime()
        self.runtime_holder.service = self.service
        patcher = patch.object(tool_module, "TRACE_SNAPSHOTS", self.runtime_holder)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("ha_mcp_engineering.trace_snapshots.runtime.TRACE_SNAPSHOTS",
                        self.runtime_holder)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def due(self):
        await self.add("a1", 100)
        self.clock.now += 60 * HOUR
        await self.tick()

    async def replies(self):
        """The four replies, as parsed objects with the place the notice lives."""

        self.core.add("r1", minute=1)
        captured = json.loads(await tool_module.capture_automation_trace(automation_id="a1"))
        listed = json.loads(await tool_module.list_trace_snapshots())
        snapshot_id = self.service.store.load_index()["snapshots"][0]["snapshot_id"]
        read = json.loads(await tool_module.get_trace_snapshot(snapshot_id=snapshot_id))
        rows = [{"run_id": "r1", "state": "stopped", "script_execution": "finished",
                 "last_step": "action/0",
                 "timestamp": {"start": "2026-10-26T00:00:00+00:00",
                               "finish": "2026-10-26T00:00:01+00:00"}}]
        with patch.object(compatibility, "ws_command", new=AsyncMock(return_value=rows)):
            traces = json.loads(await compatibility.list_automation_traces(automation_id="a1"))
        detail = {"run_id": "r1", "item_id": "a1", "domain": "automation", "trace": {}}
        with patch.object(compatibility, "ws_command", new=AsyncMock(return_value=detail)):
            full = json.loads(await compatibility.get_automation_trace(
                automation_id="a1", run_id="r1", view="full"))
            summary = json.loads(await compatibility.get_automation_trace(
                automation_id="a1", run_id="r1"))
        return captured, listed, read, traces, full, summary

    async def test_every_trace_reply_carries_the_notice_when_due(self):
        await self.due()
        captured, listed, read, traces, full, summary = await self.replies()
        for name, reply in (("capture", captured), ("get_snapshot", read),
                            ("get_trace_full", full), ("get_trace_summary", summary)):
            with self.subTest(name):
                self.assertEqual(reply["metadata"]["watch_notice"]["expiring_count"], 1)
        # list_trace_snapshots already carried it in data (HAMCP-546).
        self.assertEqual(listed["data"]["watch_notice"]["expiring_count"], 1)
        self.assertEqual(traces["data"]["watch_notice"]["expiring_count"], 1)

    async def test_no_notice_key_when_nothing_is_due(self):
        await self.add("a1", 100)
        await self.tick()
        captured, listed, read, traces, full, summary = await self.replies()
        for reply in (captured, read, full, summary):
            self.assertNotIn("watch_notice", reply["metadata"])
        self.assertNotIn("watch_notice", traces["data"])

    async def test_a_failing_notice_never_fails_a_read(self):
        await self.due()
        with patch.object(TraceSnapshotRuntime, "trace_notice", side_effect=RuntimeError("x")):
            captured, listed, read, traces, full, summary = await self.replies()
        self.assertTrue(captured["success"] and read["success"])
        self.assertTrue(full["success"] and summary["success"])
        self.assertNotIn("watch_notice", traces["data"])

    async def test_the_notice_is_bounded(self):
        for i in range(c.NOTICE_ITEMS + 5):
            await self.add(f"w{i}", 100)
        self.clock.now += 60 * HOUR
        await self.tick()
        captured, _, _, traces, _, _ = await self.replies()
        for notice in (captured["metadata"]["watch_notice"], traces["data"]["watch_notice"]):
            self.assertLessEqual(len(notice["items"]), c.NOTICE_ITEMS)
            self.assertEqual(notice["items_total"], c.NOTICE_ITEMS + 5)


class PushFromServiceTests(WatchCase):
    async def test_one_call_per_window_and_none_before_it(self):
        notifier = FakeNotifier()
        self.service.notifier = notifier
        await self.add("a1", 100)
        await self.add("other", 2000)
        self.clock.now += 51 * HOUR  # 49 h left
        await self.tick()
        self.assertEqual(notifier.calls, [])
        self.clock.now += 2 * HOUR  # 47 h left
        await self.tick()
        expiring = [w for w in self.watches() if w["automation_id"] != "other"][0]
        self.assertEqual(notifier.calls, [("expiring", expiring["watch_id"],
                                           expiring["expires_at_ms"])])

    async def test_a_lapse_calls_once_more_with_the_same_term(self):
        notifier = FakeNotifier()
        self.service.notifier = notifier
        await self.add("a1", 100)
        watch = self.watches()[0]
        self.clock.now += 60 * HOUR
        await self.tick()
        self.clock.now += 50 * HOUR
        await self.tick()
        await self.tick()
        kinds = [(k, w, e) for k, w, e in notifier.calls if k == "expired"]
        self.assertEqual(kinds, [("expired", watch["watch_id"], watch["expires_at_ms"])])

    async def test_a_renew_is_a_new_term(self):
        notifier = FakeNotifier()
        self.service.notifier = notifier
        await self.add("a1", 100)
        first = self.watches()[0]["expires_at_ms"]
        self.clock.now += 60 * HOUR
        await self.tick()
        value, _ = await self.service.watch(action="renew", automation_id="a1",
                                            duration_hours=100)
        renewed = self.watches()[0]["expires_at_ms"]
        self.assertNotEqual(first, renewed)
        self.clock.now += 70 * HOUR
        await self.tick()
        self.assertEqual({e for k, _, e in notifier.calls if k == "expiring"}, {first, renewed})

    def expired_pushes(self):
        return [call for call in self.service.notifier.calls if call[0] == "expired"]

    def expired_rows(self):
        return [row for row in self.audit.rows if row["event"] == "trace_watch_expired"]

    async def test_a_lapse_saved_by_a_poll_commit_is_pushed_and_audited_once(self):
        # R1-2: the sweep inside _commit saved the lapse and returned early.
        self.service.notifier = FakeNotifier()
        await self.add("a1", 100)
        watch = self.watches()[0]
        self.clock.now += 101 * HOUR
        outcomes, *_ = self.service._commit(
            [], service_module._ms(self.clock.now), watch_id=watch["watch_id"])
        self.assertEqual(outcomes, {})
        self.assertEqual(self.watches(), [])
        self.assertEqual(self.expired_pushes(),
                         [("expired", watch["watch_id"], watch["expires_at_ms"])])
        self.assertEqual(len(self.expired_rows()), 1)
        # A later tick does not repeat the push or the row.
        self.clock.now += HOUR
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.expired_pushes()), 1)
        self.assertEqual(len(self.expired_rows()), 1)

    async def test_a_lapse_saved_by_a_failing_watch_call_is_pushed_and_audited_once(self):
        # R1-2: _tidy_after saved the lapse, then the call raised.
        calls = {
            "remove": lambda: self.service.watch(action="remove", automation_id="missing"),
            "renew": lambda: self.service.watch(action="renew", automation_id="missing",
                                                duration_hours=10),
        }
        for name, call in calls.items():
            with self.subTest(call=name):
                self.audit.rows.clear()
                self.service.notifier = FakeNotifier()
                await self.add(f"a-{name}", 100)
                watch = next(w for w in self.watches() if w["automation_id"] == f"a-{name}")
                self.clock.now += 101 * HOUR
                with self.assertRaises(c.TraceSnapshotError):
                    await call()
                self.assertEqual(self.expired_pushes(),
                                 [("expired", watch["watch_id"], watch["expires_at_ms"])])
                self.assertEqual(len(self.expired_rows()), 1)
                self.clock.now += HOUR
                await self.tick()
                self.assertEqual(len(self.expired_pushes()), 1)
                self.assertEqual(len(self.expired_rows()), 1)

    async def assert_lapse_once_then_quiet(self, watch, *, ticks=2):
        """Exactly one push and one audit row for ``watch``, then none on later ticks."""

        expected = [("expired", watch["watch_id"], watch["expires_at_ms"])]
        self.assertEqual(self.expired_pushes(), expected)
        self.assertEqual(len(self.expired_rows()), 1)
        for _ in range(ticks):
            self.clock.now += HOUR
            await self.tick()
        self.assertEqual(self.expired_pushes(), expected)
        self.assertEqual(len(self.expired_rows()), 1)

    async def lapse_one(self, name="a1"):
        self.service.notifier = FakeNotifier()
        self.audit.rows.clear()
        await self.add(name, 100)
        watch = next(w for w in self.watches() if w["automation_id"] == name)
        self.clock.now += 101 * HOUR
        return watch

    async def test_a_commit_that_names_no_watch_audits_the_lapse_once(self):
        # R1-2 (a): the early return of _commit when nothing is stored and no
        # watch is named saves the sweep and must announce it once.
        watch = await self.lapse_one()
        outcomes, *_ = self.service._commit([], service_module._ms(self.clock.now))
        self.assertEqual(outcomes, {})
        await self.assert_lapse_once_then_quiet(watch)

    async def test_a_commit_for_a_live_watch_audits_another_watchs_lapse_once(self):
        # R1-2 (a): the end of _commit, with a live watch named.
        await self.service.watch(action="add", automation_id="live", duration_hours=500)
        live = next(w for w in self.watches() if w["automation_id"] == "live")
        watch = await self.lapse_one()
        self.service._commit([], service_module._ms(self.clock.now), watch_id=live["watch_id"])
        await self.assert_lapse_once_then_quiet(watch)

    async def test_each_refusal_after_a_sweep_audits_the_lapse_once(self):
        # R1-2 (b): _tidy_after saved the lapse, then the call refused.
        for name, call in {
            "remove not found": lambda: self.service.watch(
                action="remove", automation_id="missing"),
            "renew not found": lambda: self.service.watch(
                action="renew", automation_id="missing", duration_hours=10),
        }.items():
            with self.subTest(call=name):
                watch = await self.lapse_one(f"r-{len(name)}")
                with self.assertRaises(c.TraceSnapshotError):
                    await call()
                await self.assert_lapse_once_then_quiet(watch)

    async def test_the_watch_limit_refusals_cannot_follow_a_lapse(self):
        # R1-2 (b): both watch_limit arms test the count after the sweep, and a
        # sweep that lapsed a watch has just freed a slot, so the refusal is
        # unreachable with a lapse. With the table full and no lapse, the
        # refusal pushes and audits nothing; with a lapse, the add succeeds
        # and the lapse is announced exactly once.
        self.service.notifier = FakeNotifier()
        with patch.object(c, "MAX_WATCHES", 2):
            await self.add("full-1", 100)
            await self.add("full-2", 200)
            self.audit.rows.clear()
            with self.assertRaises(c.TraceSnapshotError) as refused:
                await self.add("full-3", 100)
            self.assertEqual(refused.exception.reason, "watch_limit")
            self.assertEqual((self.expired_pushes(), self.expired_rows()), ([], []))
            first = next(w for w in self.watches() if w["automation_id"] == "full-1")
            self.clock.now += 101 * HOUR
            await self.add("full-3", 100)
            await self.assert_lapse_once_then_quiet(first)

    async def test_a_failing_tidy_after_the_save_still_audits_and_pushes_once(self):
        # R1-2: the lapse is on disk before _tidy raises, so it is announced
        # once, on that call, and never again.
        paths = {
            "poll commit, watch lapsed": lambda w: self.service._commit(
                [], service_module._ms(self.clock.now), watch_id=w["watch_id"]),
            "poll commit, no watch named": lambda w: self.service._commit(
                [], service_module._ms(self.clock.now)),
            "poll commit, live watch": lambda w: self.service._commit(
                [], service_module._ms(self.clock.now), watch_id=next(
                    x["watch_id"] for x in self.watches() if x["automation_id"] == "other")),
            "sweep": lambda w: self.service._maintain(service_module._ms(self.clock.now)),
            "add": lambda w: self.service.watch(action="add", automation_id="other",
                                                duration_hours=10),
            "remove not found": lambda w: self.service.watch(
                action="remove", automation_id="missing"),
            "renew not found": lambda w: self.service.watch(
                action="renew", automation_id="missing", duration_hours=10),
            "renew other": lambda w: self.service.watch(
                action="renew", automation_id="other", duration_hours=10),
        }
        for name, call in paths.items():
            with self.subTest(path=name):
                await self.service.watch(action="add", automation_id="other", duration_hours=500)
                watch = await self.lapse_one(f"t-{len(name)}")
                with patch.object(self.service, "_tidy", side_effect=StoreError("synthetic")):
                    with self.assertRaises((StoreError, c.TraceSnapshotError)):
                        result = call(watch)
                        if hasattr(result, "__await__"):
                            await result
                await self.assert_lapse_once_then_quiet(watch)

    async def test_a_poll_that_expires_the_watch_still_pushes_once(self):
        self.service.notifier = FakeNotifier()
        await self.add("a1", 100)
        self.clock.now += 101 * HOUR
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.expired_pushes()), 1)
        self.assertEqual(len(self.expired_rows()), 1)

    async def test_a_failing_notifier_never_fails_the_tick_or_the_audit_row(self):
        self.service.notifier = FakeNotifier(fail=True)
        await self.add("a1", 100)
        self.clock.now += 60 * HOUR
        self.assertTrue(await self.service.poll_once(authority=AUTHORITY))
        self.assertIn("trace_watch_expiring", [r["event"] for r in self.audit.rows])
        self.clock.now += 50 * HOUR
        await self.tick()
        self.assertIn("trace_watch_expired", [r["event"] for r in self.audit.rows])

    async def test_no_notifier_changes_nothing(self):
        self.assertIsNone(self.service.notifier)
        await self.add("a1", 100)
        self.clock.now += 60 * HOUR
        await self.tick()
        self.assertIn("trace_watch_expiring", [r["event"] for r in self.audit.rows])

    async def test_attach_reaches_the_service(self):
        runtime = TraceSnapshotRuntime()
        runtime.service = self.service
        notifier = FakeNotifier()
        runtime.attach_notifier(notifier)
        self.assertIs(self.service.notifier, notifier)


class ManagerPushTests(unittest.IsolatedAsyncioTestCase):
    async def push(self, mgr, kind="expiring", watch_id=WATCH_A, expires=1_000):
        queued = mgr.notify_trace_watch(kind, watch_id, expires)
        while not mgr.queue.empty():
            await mgr.process_next()
        return queued

    async def test_unconfigured_pushes_nothing(self):
        rest = FakeRest()
        mgr = manager(rest, service="")
        self.assertFalse(await self.push(mgr))
        self.assertEqual((rest.calls, mgr.queue.qsize()), ([], 0))

    async def test_the_push_is_fixed_text_with_a_relative_target(self):
        rest = FakeRest()
        audit = CapturingAudit()
        mgr = manager(rest, audit=audit)
        self.assertTrue(await self.push(mgr))
        (method, path, body), = rest.calls
        self.assertEqual((method, path), ("POST", "/services/notify/mobile_app_synthetic_phone"))
        self.assertEqual(set(body), {"title", "message", "data"})
        self.assertEqual(body["message"], "A Home Assistant trace watch is about to expire.")
        self.assertEqual(set(body["data"]), {"tag", "url", "clickAction"})
        self.assertEqual(body["data"]["url"], f"/app/{SLUG}")
        self.assertRegex(body["data"]["tag"], r"^ha_mcp_trace_watch_[0-9a-f]{24}$")
        self.assertNotIn("actions", body["data"])
        rendered = json.dumps(body) + json.dumps(audit.rows)
        for forbidden in (WATCH_A, "1000", "hour", "automation."):
            self.assertNotIn(forbidden, rendered)

    async def test_once_per_term_and_kind_and_a_new_term_rearms(self):
        rest = FakeRest()
        mgr = manager(rest)
        self.assertTrue(await self.push(mgr))
        self.assertFalse(await self.push(mgr))
        self.assertFalse(await self.push(mgr))
        self.assertEqual(len(rest.calls), 1)
        self.assertTrue(await self.push(mgr, expires=2_000))  # renewed term
        self.assertEqual(len(rest.calls), 2)

    async def test_the_lapse_shares_the_terms_tag_and_changes_the_text(self):
        rest = FakeRest()
        mgr = manager(rest)
        await self.push(mgr, "expiring")
        await self.push(mgr, "expired")
        first, second = (call[2] for call in rest.calls)
        self.assertEqual(first["data"]["tag"], second["data"]["tag"])
        self.assertEqual(second["message"], "A Home Assistant trace watch has expired.")
        self.assertNotEqual(first["message"], second["message"])

    async def test_other_terms_get_other_tags(self):
        rest = FakeRest()
        mgr = manager(rest)
        await self.push(mgr, expires=1_000)
        await self.push(mgr, expires=2_000)
        await self.push(mgr, watch_id="b" * 32, expires=1_000)
        self.assertEqual(len({call[2]["data"]["tag"] for call in rest.calls}), 3)

    async def test_unsafe_input_queues_nothing(self):
        rest = FakeRest()
        mgr = manager(rest)
        for kind, watch_id, expires in (
                ("approval", WATCH_A, 1), ("expiring", PLANTED_ID, 1),
                ("expiring", WATCH_A.upper(), 1), ("expiring", "../" + "a" * 29, 1),
                ("expiring", WATCH_A, "1"), ("expiring", WATCH_A, None), ("expiring", None, 1)):
            with self.subTest(kind=kind, watch_id=watch_id):
                self.assertFalse(mgr.notify_trace_watch(kind, watch_id, expires))
        self.assertEqual((rest.calls, mgr.queue.qsize()), ([], 0))

    async def test_a_full_queue_returns_false_without_raising(self):
        mgr = manager(FakeRest())
        for i in range(256):
            mgr.queue.put_nowait(object())
        self.assertFalse(mgr.notify_trace_watch("expiring", WATCH_A, 1))
        health = mgr.health_snapshot()
        # Named as a full queue, not folded into the catch-all internal error.
        self.assertEqual((health["trace_watch_failed"], health["queue_full"],
                          health["last_trace_watch_failure_category"]), (1, 1, "queue_full"))
        # R1-4: the approval-notification category is not touched.
        self.assertIsNone(health["last_failure_category"])

    async def test_trace_watch_failures_keep_their_own_category(self):
        # An approval failure category survives a later trace-watch failure, and
        # the other way round.
        rest = FakeRest(error=HomeAssistantApiError(details={"status": 400}))
        mgr = manager(rest)
        mgr._last_failure_category = "provider_rejected"
        await self.push(mgr)
        health = mgr.health_snapshot()
        self.assertEqual(health["last_failure_category"], "provider_rejected")
        self.assertEqual(health["last_trace_watch_failure_category"], "provider_rejected")
        mgr._last_failure_category = "authentication_failure"
        rest.error = RuntimeError("synthetic")
        await self.push(mgr, kind="expired", watch_id="b" * 32)
        health = mgr.health_snapshot()
        self.assertEqual(health["last_failure_category"], "authentication_failure")
        self.assertEqual(health["last_trace_watch_failure_category"], "internal_error")

    async def test_an_internal_enqueue_failure_keeps_the_trace_watch_category(self):
        mgr = manager(FakeRest())
        mgr._last_failure_category = "provider_rejected"
        with patch.object(mgr.queue, "put_nowait", side_effect=RuntimeError("synthetic")):
            self.assertFalse(mgr.notify_trace_watch("expiring", WATCH_A, 1))
        health = mgr.health_snapshot()
        self.assertEqual((health["trace_watch_failed"],
                          health["last_trace_watch_failure_category"],
                          health["last_failure_category"]),
                         (1, "internal_error", "provider_rejected"))

    async def test_delivery_failures_stay_local_and_are_counted(self):
        cases = (
            (HomeAssistantApiError(details={"status": 401}), "authentication_failure"),
            (HomeAssistantApiError(details={"status": 400}), "provider_rejected"),
            (RuntimeError("synthetic"), "internal_error"),
        )
        for error, category in cases:
            with self.subTest(category=category):
                audit = CapturingAudit()
                mgr = manager(FakeRest(error=error), audit=audit)
                self.assertTrue(await self.push(mgr))  # process_next did not raise
                health = mgr.health_snapshot()
                self.assertEqual((health["trace_watch_submitted"], health["trace_watch_failed"]),
                                 (0, 1))
                self.assertEqual(audit.rows[-1]["failure_category"], category)
                self.assertEqual(audit.rows[-1]["event"], "trace_watch_notification_failed")

    async def test_an_unresolved_addon_identity_sends_nothing(self):
        rest = FakeRest()
        mgr = manager(rest, resolver=None)
        self.assertTrue(await self.push(mgr))
        self.assertEqual(rest.calls, [])
        self.assertEqual(mgr.health_snapshot()["trace_watch_failed"], 1)

    async def test_the_success_audit_row_is_closed_and_secret_free(self):
        audit = CapturingAudit()
        mgr = manager(FakeRest(), audit=audit)
        await self.push(mgr)
        row, = audit.rows
        self.assertEqual(row["event"], "trace_watch_notification_submitted")
        self.assertEqual(row["trace_watch_kind"], "expiring")
        self.assertFalse(row["approval_authority_changed"])
        self.assertNotIn(WATCH_A, json.dumps(row))

    async def test_approval_counters_are_not_touched(self):
        mgr = manager(FakeRest())
        await self.push(mgr)
        health = mgr.health_snapshot()
        for name in ("queued", "submitted", "delivered", "failed", "clear_queued"):
            self.assertEqual(health[name], 0, name)
        self.assertEqual((health["trace_watch_queued"], health["trace_watch_submitted"]), (1, 1))


class WiringTests(unittest.TestCase):
    def test_startup_attaches_the_notifier_only_when_the_service_is_configured(self):
        source = (Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"
                  / "ha_mcp_engineering" / "application.py").read_text()
        guard = "if notification_manager is not None and notification_manager.configured:"
        self.assertEqual(source.count(guard), 1)
        block = source.split(guard, 1)[1].split("notification_task = asyncio.create_task", 1)[0]
        self.assertIn("TRACE_SNAPSHOTS.attach_notifier(notification_manager)", block)
        self.assertEqual(source.count("attach_notifier("), 1)


class EndToEndTests(WatchCase):
    async def test_service_to_manager_sends_one_push_per_term(self):
        rest = FakeRest()
        mgr = manager(rest)
        self.service.notifier = mgr
        await self.add(PLANTED_ID, 100)
        self.clock.now += 60 * HOUR
        for _ in range(3):
            await self.tick()
        while not mgr.queue.empty():
            await mgr.process_next()
        self.assertEqual(len(rest.calls), 1)
        self.assertNotIn(PLANTED_ID, json.dumps(rest.calls[0][2]))
        self.clock.now += 50 * HOUR
        for _ in range(2):
            await self.tick()
        while not mgr.queue.empty():
            await mgr.process_next()
        self.assertEqual([c_[2]["message"] for c_ in rest.calls],
                         ["A Home Assistant trace watch is about to expire.",
                          "A Home Assistant trace watch has expired."])


if __name__ == "__main__":
    unittest.main()
