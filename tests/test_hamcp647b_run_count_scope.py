"""HAMCP-647b: a run count says what its ``complete`` flag covers. Offline.

``complete: true`` on a run count means the logbook fetch budget held. It does
not mean every run happened or was kept: Core never logs a failed-condition
trigger or a mode-dropped run as ``automation_triggered``, and the recorder
may have purged older logbook rows. The result names that scope and the gaps
in its notes in every case, complete or partial, so a quiet automation is not read as a
proven zero. Synthetic data only.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from test_hamcp476_automation_run_counts import (  # noqa: E402
    NOW, FakeHome, Invariants, automations, run, state_row,
)

SCOPE = "logbook_fetch_budget"


class RunCountScopeTests(Invariants, unittest.IsolatedAsyncioTestCase):
    def assert_scope(self, result):
        self.assertEqual(result["complete_scope"], SCOPE)
        # The label restates the notes already carried; it never contradicts them.
        for note in ("recorder_retention_not_checked", "failed_condition_triggers_not_counted",
                     "mode_dropped_runs_not_counted"):
            self.assertIn(note, result["completeness_notes"])

    async def test_a_complete_named_result_carries_the_scope_and_gaps(self):
        a = automations(1)[0]
        result = await self.count(FakeHome([run(a, NOW - timedelta(hours=1))]), automation_ids=[a])
        self.assertTrue(result["complete"])
        self.assert_scope(result)

    async def test_a_zero_count_is_labelled_the_same_way(self):
        # A quiet automation, a purged logbook and a condition that always fails look the same.
        a = automations(1)[0]
        result = await self.count(FakeHome([state_row(a, NOW - timedelta(hours=1))]), automation_ids=[a])
        self.assertEqual(result["counts"][0]["runs"], 0)
        self.assert_scope(result)

    async def test_a_partial_result_carries_the_same_labels(self):
        ids = automations(25)
        home = FakeHome([run(ids[0], NOW - timedelta(hours=1))], limit=lambda lo, hi, entities: "record_count")
        result = await self.count(home, automation_ids=ids[:10])
        self.assertFalse(result["complete"])
        self.assert_scope(result)

    async def test_all_automations_mode_carries_the_scope_and_gaps(self):
        ids = automations(3)
        states = [{"entity_id": automation_id, "state": "on", "attributes": {}} for automation_id in ids]
        result = await self.count(FakeHome([run(ids[0], NOW - timedelta(hours=1))], states=states),
                                  all_automations=True)
        self.assert_scope(result)


if __name__ == "__main__":
    unittest.main()
