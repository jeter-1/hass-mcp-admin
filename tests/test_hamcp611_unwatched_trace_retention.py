"""HAMCP-611 (R2) and HAMCP-504: a full trace ring says who keeps its runs.

Core keeps only the newest ``stored_traces`` runs per automation. An
automation nobody watches loses an older failure with no copy, so
``list_automation_traces`` now adds ``retention.watch`` when the ring is full
and the automation is not watched (suggest-only offer of the watch, nothing
dispatched, no new Core read), and a watched automation's ``ring_full``
follows the ring size its watch learned from the config instead of the
assumed 5. Reuses the HAMCP-546 harness (fake Core, audit, runtime, clock).
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp508_incomplete_results import _trace_rows, assert_trace_reads, trace_core  # noqa: E402
from tests.test_hamcp225_trace_snapshots import KNOWN  # noqa: E402
from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests.support.trace_registry_lease import trace_request  # noqa: E402
from ha_mcp_engineering.trace_snapshots import runtime as runtime_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import service as service_module  # noqa: E402


class StubRuntime:
    """A runtime whose watch state is fixed; counts how often it is asked."""

    def __init__(self, state):
        self.state = state
        self.asked = []

    def watch_state(self, automation_id):
        self.asked.append(automation_id)
        return self.state


class TraceReply(unittest.IsolatedAsyncioTestCase):
    async def call(self, rows, state="unconfigured", automation_id="a1"):
        command = trace_core(rows)
        runtime = (runtime_module.TraceSnapshotRuntime() if state == "unconfigured"
                   else StubRuntime(state))
        with trace_request(), patch.object(compatibility, "ws_command", new=command), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime):
            payload = json.loads(await compatibility.list_automation_traces(
                automation_id=automation_id))["data"]
        # The one trace/list read (after HAMCP-632's registry list), whatever
        # the watch says: no config read, no trace/get, and nothing dispatched
        # to the watch tool.
        assert_trace_reads(self, command, automation_id)
        self.payload = payload
        return payload["retention"], runtime


class UnwatchedFullRing(TraceReply):
    async def test_a_full_unwatched_ring_may_have_rotated_and_offers_the_watch(self):
        retention, runtime = await self.call(_trace_rows(5), {"watched": False})
        self.assertTrue(retention["ring_full"])
        self.assertEqual(runtime.asked, ["a1"])
        self.assertEqual(retention["watch"], {
            "watched": False, "ring_size": 5, "ring_size_source": "assumed_default",
            "runs_may_have_rotated": True, "note": retention["watch"]["note"],
            "watch_offer": {"tool": "set_automation_trace_watch", "suggestion_only": True,
                            "arguments": {"action": "add", "automation_id": "a1",
                                          "mode": "failures"}}})
        self.assertIn("no copy is kept", retention["watch"]["note"])

    async def test_a_ring_short_of_the_bound_stays_exactly_as_before(self):
        retention, _ = await self.call(_trace_rows(4), {"watched": False})
        self.assertNotIn("watch", retention)
        self.assertFalse(retention["ring_full"])

    async def test_a_full_not_triggered_ring_alone_counts(self):
        retention, _ = await self.call(_trace_rows(6, not_triggered=5), {"watched": False})
        self.assertTrue(retention["watch"]["runs_may_have_rotated"])

    async def test_an_unreadable_watch_list_still_discloses_and_says_it_does_not_know(self):
        retention, _ = await self.call(_trace_rows(5), None)
        self.assertIsNone(retention["watch"]["watched"])
        self.assertTrue(retention["watch"]["runs_may_have_rotated"])
        self.assertIn("watch_offer", retention["watch"])

    async def test_an_unconfigured_runtime_is_the_same_as_unknown(self):
        retention, _ = await self.call(_trace_rows(5))
        self.assertIsNone(retention["watch"]["watched"])
        retention, _ = await self.call(_trace_rows(4))
        self.assertNotIn("watch", retention)

    async def test_the_offer_is_withheld_for_an_id_that_is_not_a_config_id(self):
        retention, _ = await self.call(_trace_rows(5), {"watched": False}, automation_id="a 1")
        self.assertTrue(retention["watch"]["runs_may_have_rotated"])
        self.assertNotIn("watch_offer", retention["watch"])

    async def test_the_offer_dispatches_nothing(self):
        stub = StubRuntime({"watched": False})
        stub.watch = AsyncMock()
        stub.require = MagicMock()
        with trace_request(), patch.object(compatibility, "ws_command", new=AsyncMock(return_value=_trace_rows(5))), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=stub):
            await compatibility.list_automation_traces(automation_id="a1")
        stub.watch.assert_not_awaited()
        stub.require.assert_not_called()


class WatchedRing(TraceReply):
    def state(self, size, source="trace_config"):
        return {"watched": True, "ring_size": size, "ring_size_source": source}

    async def test_a_ring_of_ten_is_not_full_at_five_runs(self):
        retention, _ = await self.call(_trace_rows(5), self.state(10))
        self.assertFalse(retention["ring_full"])
        self.assertEqual((retention["watch"]["ring_size"], retention["watch"]["ring_size_source"]),
                         (10, "trace_config"))
        self.assertNotIn("runs_may_have_rotated", retention["watch"])
        self.assertNotIn("watch_offer", retention["watch"])

    async def test_a_ring_of_three_is_full_at_three_runs(self):
        retention, _ = await self.call(_trace_rows(3), self.state(3))
        self.assertTrue(retention["ring_full"])

    async def test_an_assumed_ring_says_so(self):
        retention, _ = await self.call(_trace_rows(5), self.state(5, "assumed_default"))
        self.assertTrue(retention["ring_full"])
        self.assertEqual(retention["watch"]["ring_size_source"], "assumed_default")

    async def test_a_truncated_list_below_the_learned_size_stays_full(self):
        # HAMCP-611 r1 (H611-1): 101 headers, learned size 101. The list is
        # cut at 100, so the count can never reach 101; it must not read as
        # spare capacity.
        retention, _ = await self.call(_trace_rows(101), self.state(101))
        self.assertTrue(self.payload["source_truncated"])
        self.assertEqual(retention["runs_ring_returned"], 100)
        self.assertTrue(retention["ring_full"])
        self.assertEqual(retention["watch"]["ring_size"], 101)

    async def test_a_truncated_list_stays_full_for_a_cap_far_above_the_bound(self):
        retention, _ = await self.call(_trace_rows(150), self.state(150))
        self.assertTrue(self.payload["source_truncated"])
        self.assertTrue(retention["ring_full"])

    async def test_a_complete_list_short_of_the_learned_size_is_not_full(self):
        # 80 headers against a learned 150: nothing was cut, the ring is short.
        retention, _ = await self.call(_trace_rows(80), self.state(150))
        self.assertFalse(self.payload["source_truncated"])
        self.assertFalse(retention["ring_full"])
        self.assertEqual(retention["watch"]["ring_size"], 150)

    async def test_a_truncated_list_for_an_unwatched_automation_is_unchanged(self):
        retention, _ = await self.call(_trace_rows(150), {"watched": False})
        self.assertTrue(self.payload["source_truncated"])
        self.assertTrue(retention["ring_full"])
        self.assertTrue(retention["watch"]["runs_may_have_rotated"])

    async def test_the_reply_is_otherwise_the_unwatched_reply(self):
        retention, _ = await self.call(_trace_rows(5), self.state(10))
        self.assertEqual(retention["runs_ring_returned"], 5)
        self.assertEqual(retention["default_stored_traces"], 5)
        self.assertFalse(retention["stored_traces_read"])


class ServiceWatchState(WatchCase):
    async def test_unobserved_means_none_not_unwatched(self):
        self.assertIsNone(self.service.watch_state("a1"))

    async def test_a_watch_is_watched_and_the_rest_are_not(self):
        await self.add_watch()
        state = self.service.watch_state("zz_synthetic_one")
        other = self.service.watch_state("zz_synthetic_other")
        self.assertIsNotNone(self.service.watched_ids)
        self.assertEqual(other, {"watched": False})
        del state

    async def test_the_ring_size_follows_the_newest_detail(self):
        await self.watched()
        automation_id = next(iter(self.service.watched_ids))
        self.assertEqual(self.service.watch_state(automation_id)["ring_size_source"],
                         "assumed_default")
        await self.capture("r1", trace={"stored_traces": 12})
        state = self.service.watch_state(automation_id)
        self.assertEqual((state["watched"], state["ring_size"], state["ring_size_source"]),
                         (True, 12, "trace_config"))

    async def test_a_removed_watch_is_unwatched_again(self):
        await self.watched()
        automation_id = next(iter(self.service.watched_ids))
        await self.service.watch(action="remove", automation_id=automation_id)
        self.assertEqual(self.service.watch_state(automation_id), {"watched": False})

    async def test_it_does_no_io_and_sends_no_core_frame(self):
        await self.watched()
        automation_id = next(iter(self.service.watched_ids))
        sent = len(self.core.sent)
        with patch.object(self.service.store, "load_index", side_effect=AssertionError("disk")), \
                patch.object(self.service.store, "write_index", side_effect=AssertionError("disk")):
            self.service.watch_state(automation_id)
            self.service.watch_state("zz_synthetic_other")
        self.assertEqual(len(self.core.sent), sent)

    async def test_a_withheld_id_is_found_by_the_id_the_caller_used(self):
        # An ID the trace screen withholds is stored as a keyed digest; the
        # lookup applies the same digest to the caller's ID.
        secret_like = f"zz_synthetic_{KNOWN}"
        await self.add_watch(secret_like)
        self.assertEqual(self.service.watch_state(secret_like)["watched"], True)
        self.assertTrue(all(key.startswith("withheld_") for key in self.service.watched_ids))
        self.assertEqual(self.service.watch_state("zz_synthetic_other"), {"watched": False})

    async def test_a_non_string_id_is_unknown_not_a_crash(self):
        await self.watched()
        self.assertIsNone(self.service.watch_state(None))


class RuntimeWatchState(unittest.TestCase):
    def test_an_unconfigured_runtime_has_no_answer(self):
        self.assertIsNone(runtime_module.TraceSnapshotRuntime().watch_state("a1"))

    def test_a_failing_service_has_no_answer(self):
        runtime = runtime_module.TraceSnapshotRuntime()
        runtime.service = MagicMock()
        runtime.service.watch_state.side_effect = RuntimeError("boom")
        self.assertIsNone(runtime.watch_state("a1"))

    def test_the_service_answer_passes_through(self):
        runtime = runtime_module.TraceSnapshotRuntime()
        runtime.service = MagicMock()
        runtime.service.watch_state.return_value = {"watched": False}
        self.assertEqual(runtime.watch_state("a1"), {"watched": False})


class DefaultsStayInStep(unittest.TestCase):
    def test_the_tool_and_the_service_assume_the_same_default(self):
        self.assertEqual(compatibility.CORE_DEFAULT_STORED_TRACES,
                         service_module.CORE_DEFAULT_STORED_TRACES)


if __name__ == "__main__":
    unittest.main()
