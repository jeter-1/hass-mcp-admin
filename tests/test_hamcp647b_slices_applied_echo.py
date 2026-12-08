"""HAMCP-647b: get_history_slices names the window and the form it APPLIED.

The reply already carries the window actually read (``window.start``,
``window.end``, ``end_defaulted``, each slice's ``start``/``end``/
``requested_from``) and, in ``provider.provenance``, the query flags sent to
Core. These tests pin that those echo the values after defaulting and
normalization, tied to the bounds the reader really sent to Core, not the
caller's raw text. Test-only: no source changes. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

import test_hamcp131_history_slices as base  # noqa: E402
from history_slices_sim import parse_us, us  # noqa: E402

from ha_mcp_engineering.history_slices import contracts as c  # noqa: E402


class AppliedEchoTests(unittest.IsolatedAsyncioTestCase):
    setUp = base.HistorySliceTests.setUp
    tearDown = base.HistorySliceTests.tearDown
    make_service = base.HistorySliceTests.make_service
    read = base.HistorySliceTests.read

    async def test_a_defaulted_end_echoes_the_applied_end_the_reader_sent(self):
        reply = await self.read(start="2026-10-19T08:00:00Z", limit=5)
        applied = "2026-10-19T13:30:00.000Z"
        self.assertTrue(reply["window"]["end_defaulted"])
        self.assertEqual(reply["window"]["end"], applied)
        self.assertEqual(reply["coverage"]["slices"][-1]["end"], applied)
        self.assertEqual(max(parse_us(call["end_time"]) for call in self.recorder.calls), us("2026-10-19T13:30:00"))

    async def test_a_supplied_end_is_echoed_and_not_marked_defaulted(self):
        reply = await self.read(start="2026-10-19T08:00:00Z", end="2026-10-19T09:00:00Z", limit=5)
        self.assertFalse(reply["window"]["end_defaulted"])
        self.assertEqual(reply["window"]["end"], "2026-10-19T09:00:00.000Z")
        self.assertEqual(max(parse_us(call["end_time"]) for call in self.recorder.calls), us("2026-10-19T09:00:00"))

    async def test_an_offset_start_is_echoed_as_the_utc_bound_applied(self):
        # 10:00 at +02:00 is 08:00 UTC: the echo and the Core request name the
        # normalized bound, never the caller's text.
        reply = await self.read(start="2026-10-19T10:00:00+02:00", end="2026-10-19T09:00:00Z", limit=5)
        self.assertEqual(reply["window"]["start"], "2026-10-19T08:00:00.000Z")
        first = reply["coverage"]["slices"][0]
        self.assertEqual(first["start"], "2026-10-19T08:00:00.000Z")
        self.assertEqual(parse_us(first["requested_from"]), us("2026-10-19T08:00:00") - c.OVERLAP_US)
        self.assertEqual(min(parse_us(call["start_time"]) for call in self.recorder.calls),
                         us("2026-10-19T08:00:00") - c.OVERLAP_US)

    async def test_the_provenance_names_every_flag_sent_to_core(self):
        reply = await self.read(start="2026-10-19T08:00:00Z", end="2026-10-19T09:00:00Z", limit=5)
        provenance = reply["provider"]["provenance"]
        for flag in ("minimal_response", "no_attributes", "significant_changes_only=1"):
            with self.subTest(flag=flag):
                self.assertIn(flag, provenance)
        # The fake refuses any request without exactly these flags (tearDown
        # asserts no violations), so the prose and the request agree.
        self.assertTrue(self.recorder.calls)


if __name__ == "__main__":
    unittest.main()
