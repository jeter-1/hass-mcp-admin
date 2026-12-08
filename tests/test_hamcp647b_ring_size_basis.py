"""HAMCP-647b: ``retention.ring_full`` says what ring size it was judged against.

``list_automation_traces`` judges fullness against Core's default ring of 5
unless a trace watch has learned the automation's real ``stored_traces``. The
reply names that basis in ``retention.ring_size_basis`` (``assumed_default`` or
the learned source), so an assumed 5 is never read as a measured ring. The
label never changes ``ring_full`` or any cap. Reuses the HAMCP-611 harness.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp508_incomplete_results import _trace_rows  # noqa: E402
from tests.test_hamcp611_unwatched_trace_retention import TraceReply  # noqa: E402


class RingSizeBasis(TraceReply):
    def watched(self, size, source="trace_config"):
        return {"watched": True, "ring_size": size, "ring_size_source": source}

    async def test_an_unconfigured_runtime_judges_against_the_assumed_default(self):
        for rows in (_trace_rows(2), _trace_rows(5)):
            with self.subTest(rows=len(rows)):
                retention, _ = await self.call(rows)
                self.assertEqual(retention["ring_size_basis"], "assumed_default")

    async def test_an_unwatched_automation_is_judged_against_the_assumed_default(self):
        for rows in (_trace_rows(2), _trace_rows(5)):
            with self.subTest(rows=len(rows)):
                retention, _ = await self.call(rows, {"watched": False})
                self.assertEqual(retention["ring_size_basis"], "assumed_default")

    async def test_an_unreadable_watch_list_is_the_assumed_default(self):
        retention, _ = await self.call(_trace_rows(5), None)
        self.assertEqual(retention["ring_size_basis"], "assumed_default")

    async def test_a_watch_that_learned_the_size_names_where_it_came_from(self):
        retention, _ = await self.call(_trace_rows(5), self.watched(10))
        self.assertEqual(retention["ring_size_basis"], "trace_config")
        self.assertFalse(retention["ring_full"])

    async def test_a_watch_that_assumed_the_size_says_so(self):
        retention, _ = await self.call(_trace_rows(5), self.watched(5, "assumed_default"))
        self.assertEqual(retention["ring_size_basis"], "assumed_default")

    async def test_the_label_agrees_with_the_watch_block_when_there_is_one(self):
        for state in ({"watched": False}, None, self.watched(3), self.watched(10, "assumed_default")):
            with self.subTest(state=state):
                retention, _ = await self.call(_trace_rows(5), state)
                self.assertEqual(retention["ring_size_basis"], retention["watch"]["ring_size_source"])

    async def test_the_label_leaves_fullness_and_the_bound_alone(self):
        retention, _ = await self.call(_trace_rows(5), {"watched": False})
        self.assertTrue(retention["ring_full"])
        self.assertEqual(retention["default_stored_traces"], 5)
        self.assertFalse(retention["stored_traces_read"])
        retention, _ = await self.call(_trace_rows(4), {"watched": False})
        self.assertFalse(retention["ring_full"])


if __name__ == "__main__":
    unittest.main()
