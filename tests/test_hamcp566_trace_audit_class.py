"""HAMCP-566: a trace_watch_capture audit row names each snapshot once.

One poll commits up to five runs. A later run of the same poll can evict an
earlier one by the C4 rules. That snapshot was stored and evicted in the same
commit, so its audit row lists it once, in ``evicted_snapshot_ids`` only, and
``same_poll_store_evict_count`` says how many such snapshots the row holds
(absent when none). Counters stay truthful: captured +1, evicted +1. The
record write is unchanged (B7, 2.13.0 decision sheet).

Class test: both modes, quotas 1-3, every pre-held count, one to five runs
per poll, mixed outcomes and duplicate paths, against an oracle built from
the records the commit wrote. Offline; every value is synthetic.
"""

from __future__ import annotations

from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp546_trace_watch_survival import WatchCase  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402

EXECUTIONS = ("finished", "error", "aborted")
SAME_POLL = "same_poll_store_evict_count"


class SamePollAuditTests(WatchCase):
    async def fresh(self):
        await self.asyncTearDown()
        await self.asyncSetUp()

    def captures(self):
        return [r for r in self.audit.rows if r["event"] == "trace_watch_capture"]

    async def polled(self, runs):
        """Poll ``runs``; return (written IDs, evicted IDs, new audit rows, counter deltas)."""

        before = dict(self.stored())
        rows = len(self.captures())
        held = {e["snapshot_id"] for e in self.index()["snapshots"]}
        written = []
        original = self.service.store.write_record

        def recording(snapshot_id, raw):
            written.append(snapshot_id)
            return original(snapshot_id, raw)

        for run_id, execution, path in runs:
            self.add_run(run_id, execution, path=path)
        with patch.object(self.service.store, "write_record", recording):
            await self.poll()
        after = self.stored()
        now = {e["snapshot_id"] for e in self.index()["snapshots"]}
        evicted = (held | set(written)) - now
        deltas = (after["captured_count"] - before["captured_count"],
                  after["evicted_count"] - before["evicted_count"])
        return written, evicted, self.captures()[rows:], deltas

    def assert_once(self, written, evicted, rows, deltas):
        self.assertEqual(deltas, (len(written), len(evicted)))
        if not (written or evicted):
            self.assertEqual(rows, [])
            return 0
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["snapshot_ids"], [i for i in written if i not in evicted])
        self.assertEqual(set(row["evicted_snapshot_ids"]), evicted)
        self.assertEqual(len(row["evicted_snapshot_ids"]), len(evicted))
        self.assertFalse(set(row["snapshot_ids"]) & set(row["evicted_snapshot_ids"]))
        for snapshot_id in written:
            self.assertEqual((snapshot_id in row["snapshot_ids"])
                             + (snapshot_id in row["evicted_snapshot_ids"]), 1)
        both = len(set(written) & evicted)
        if both:
            self.assertEqual(row[SAME_POLL], both)
        else:
            self.assertNotIn(SAME_POLL, row)
        return both

    async def test_each_snapshot_is_listed_once_across_the_class(self):
        chooser = random.Random(566)
        seen = {"same_poll": 0, "earlier_poll_only": 0, "plain": 0}
        cases = 0
        for mode in ("executed", "failures"):
            for quota in (1, 2, 3):
                for preheld in range(quota + 1):
                    for count in range(1, 6):
                        for _ in range(2):
                            cases += 1
                            await self.fresh()
                            with self.subTest(mode=mode, quota=quota, preheld=preheld,
                                              count=count, case=cases), \
                                    patch.object(c, "WATCH_QUOTA", quota):
                                await self.watched(mode=mode)
                                for number in range(preheld):
                                    await self.capture(f"p{number}", "error", path=number)
                                runs = [(f"n{number}", chooser.choice(EXECUTIONS),
                                         chooser.randrange(4)) for number in range(count)]
                                outcome = await self.polled(runs)
                                both = self.assert_once(*outcome)
                                written, evicted = outcome[0], outcome[1]
                                if both:
                                    seen["same_poll"] += 1
                                elif evicted:
                                    seen["earlier_poll_only"] += 1
                                elif written:
                                    seen["plain"] += 1
        # The class reaches every shape: polls that evict their own captures,
        # polls that evict only earlier ones, and polls that evict none.
        self.assertTrue(all(seen.values()), seen)

    async def test_five_finished_runs_at_quota_one_list_four_once(self):
        with patch.object(c, "WATCH_QUOTA", 1):
            await self.watched()
            written, evicted, rows, deltas = await self.polled(
                [(f"r{n}", "finished", n) for n in range(5)])
            self.assertEqual(self.held(), ["r4"])
            self.assertEqual(self.assert_once(written, evicted, rows, deltas), 4)
            self.assertEqual(len(rows[0]["snapshot_ids"]), 1)
            self.assertEqual(rows[0][SAME_POLL], 4)

    async def test_failures_mode_lists_an_earlier_and_a_same_poll_eviction(self):
        # Quota 1, failures mode: d1 evicts the held f0, then d2 evicts d1 of
        # the same poll; d1 is listed only as evicted.
        with patch.object(c, "WATCH_QUOTA", 1):
            await self.watched(mode="failures")
            await self.capture("f0", "error", path=0)
            written, evicted, rows, deltas = await self.polled(
                [("d1", "error", 1), ("d2", "error", 2)])
            self.assertEqual(self.held(), ["d2"])
            self.assertEqual(self.assert_once(written, evicted, rows, deltas), 1)
            self.assertEqual(len(rows[0]["evicted_snapshot_ids"]), 2)

    async def test_no_same_poll_eviction_adds_no_field(self):
        with patch.object(c, "WATCH_QUOTA", 3):
            await self.watched()
            await self.capture("r0", path=0)
            outcome = await self.polled([("r1", "finished", 1), ("r2", "finished", 2)])
            self.assertEqual(self.assert_once(*outcome), 0)
            self.assertEqual(len(outcome[2][0]["snapshot_ids"]), 2)

    async def test_the_counters_still_count_a_same_poll_eviction(self):
        with patch.object(c, "WATCH_QUOTA", 1):
            await self.watched()
            await self.polled([("r1", "finished", 1), ("r2", "finished", 2)])
            row = await self.row()
            self.assertEqual((row["captured_count"], row["evicted_count"]), (2, 1))
            self.assertEqual(self.held(), ["r2"])


if __name__ == "__main__":
    unittest.main()
