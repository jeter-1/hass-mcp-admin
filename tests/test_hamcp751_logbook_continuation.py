"""get_logbook splits an over-limit window and returns a continuation (HAMCP-751, C2a).

Before HAMCP-751 a windowed read whose Core body passed 1 MiB (or 10,000
records, or 50,000 structure items) failed with
logbook_response_limit_exceeded and no continuation (E024). Now the window is
split the way get_automation_run_counts does it (HAMCP-476): earliest
sub-window first, at most MAX_SPLIT_GETS logbook GETs and MAX_SECONDS per call,
no sub-window shorter than MIN_SPLIT_SECONDS. A sub-window starting at a split
boundary ``b`` is requested from ``b - 1 us`` (Core's bounds are exclusive)
and each row is kept only by the sub-window that owns its own ``when``. The
reply holds the complete sub-windows read so far and a continuation at the
first unread one; a call that could read no sub-window refuses as before.
Every row still goes through the same sanitizer and projection.

The legacy hours-only list mode is unchanged. Offline and synthetic.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from tests.test_logbook_bounds import NOW, Clock, logbook
from ha_mcp_engineering.errors import (
    ERROR_CATALOG, ErrorCode, GovernanceError, HomeAssistantUnavailableError,
)

ONE_US = timedelta(microseconds=1)
START = NOW - timedelta(hours=24)
SECRET = "synthetic-known-secret-751"


def row(when, index, **fields):
    return {"when": when.isoformat(), "message": f"line {index:05}", **fields}


def spread(count, start=START, span=timedelta(hours=24)):
    step = span / count
    return [row(start + step * index + timedelta(seconds=1), index) for index in range(count)]


class Core:
    """Core's logbook: exclusive bounds, chronological rows, a body cap.

    A body with more than ``cap`` rows raises the transport's response_bytes
    limit, the way ``read_body`` does past 1 MiB. ``inclusive`` echoes the
    rows at both bounds (a Core that overlaps), so ownership must dedupe.
    """

    def __init__(self, rows, cap=10, *, inclusive=False, fail_at=None, tick=None, clock=None,
                 at=None):
        self.rows, self.cap, self.inclusive = rows, cap, inclusive
        self.at = at or (lambda r: datetime.fromisoformat(r["when"]))
        self.fail_at, self.tick, self.clock = fail_at, tick, clock
        self.calls, self.windows = [], []

    async def request(self, method, path, body=None, raw=False, expected_statuses=frozenset(), *,
                      logbook_read=False):
        self.calls.append((method, str(path), raw, logbook_read))
        if not logbook_read:
            raise AssertionError("no states read is expected")
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            raise HomeAssistantUnavailableError()
        if self.tick is not None:
            self.clock.now += self.tick
        split = urlsplit(str(path))
        low = datetime.fromisoformat(unquote(split.path).removeprefix("/logbook/"))
        query = parse_qs(split.query)
        high = datetime.fromisoformat(query["end_time"][0])
        self.windows.append((low, high, query.get("entity")))
        if self.inclusive:
            found = [r for r in self.rows if low <= self.at(r) <= high]
        else:
            found = [r for r in self.rows if low < self.at(r) < high]
        if len(found) > self.cap:
            raise logbook.limit_error("response_bytes", logbook.MAX_BYTES)
        return json.dumps(found)


class Monotonic:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SplitCase(unittest.IsolatedAsyncioTestCase):
    async def read(self, client, reader=None, response_limit=200_000, **kwargs):
        reader = reader or logbook.LogbookReader()
        arguments = {"hours": None, "entity_id": "", "response_limit": response_limit,
                     "start_time": START.isoformat(), "end_time": NOW.isoformat(), **kwargs}
        with patch.object(logbook, "datetime", Clock):
            raw = await reader.read(client, **arguments)
        self.assertFalse(reader._active)
        return json.loads(raw)

    async def walk(self, rows, cap=10, limit=60, **kwargs):
        """Follow continuations to the end; return the messages and GETs per call."""
        seen, gets, arguments = [], [], {}
        for _ in range(limit):
            client = Core(rows, cap, **kwargs)
            result = await self.read(client, **arguments)
            gets.append(len(client.calls))
            seen.extend(entry["message"] for entry in result["entries"])
            continuation = result["continuation"]
            if continuation is None:
                return seen, gets, result
            self.assertIsNotNone(continuation["start_time"])
            arguments = {"start_time": continuation["start_time"],
                         "end_time": continuation["end_time"]}
        self.fail("continuations did not converge")


class SplitTests(SplitCase):
    def test_the_get_ceiling_is_the_eight_the_description_promises(self):
        # Cursor r1 F751-1: every other test reads the constant, so pin it here.
        self.assertEqual(logbook.MAX_SPLIT_GETS, 8)

    def test_the_time_and_sub_window_limits_are_the_ones_the_description_promises(self):
        # The same class as F751-1: the description says 30 seconds and 60 seconds.
        self.assertEqual(logbook.MAX_SECONDS, 30)
        self.assertEqual(logbook.MIN_SPLIT_SECONDS, 60)

    def test_the_error_catalog_declares_the_skipped_sub_window_continuation(self):
        fields = ERROR_CATALOG[ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED].safe_detail_fields
        self.assertEqual(fields, ("reason", "limit", "endpoint_category", "continuation"))

    async def test_a_fitting_window_is_one_get_and_has_no_split_disclosure(self):
        rows = spread(8)
        client = Core(rows)
        result = await self.read(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["entries"], rows)
        self.assertNotIn("window_split", result)
        self.assertIsNone(result["continuation"])
        self.assertFalse(result["truncated"])

    async def test_an_over_limit_window_returns_the_earliest_sub_windows_and_a_continuation(self):
        rows = spread(60)
        client = Core(rows, cap=10)
        result = await self.read(client)
        self.assertGreater(len(client.calls), 1)
        self.assertLessEqual(len(client.calls), logbook.MAX_SPLIT_GETS)
        returned = result["entries"]
        self.assertTrue(returned)
        self.assertEqual(returned, rows[:len(returned)])
        split = result["window_split"]
        covered = datetime.fromisoformat(split["covered_until"])
        self.assertTrue(all(datetime.fromisoformat(r["when"]) < covered for r in returned))
        self.assertTrue(all(datetime.fromisoformat(r["when"]) >= covered for r in rows[len(returned):]))
        self.assertEqual(split["logbook_gets"], len(client.calls))
        self.assertEqual(split["max_logbook_gets"], logbook.MAX_SPLIT_GETS)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["continuation"], {
            "start_time": (covered - ONE_US).isoformat(), "end_time": NOW.isoformat(),
            "overlap_possible": False, "reason": "window_split"})
        self.assertEqual(result["required_action"], logbook.NARROW_WINDOW)

    async def test_following_continuations_reads_every_row_once(self):
        for cap in (3, 10, 25):
            with self.subTest(cap=cap):
                rows = spread(60)
                seen, gets, last = await self.walk(rows, cap=cap)
                self.assertEqual(seen, [r["message"] for r in rows])
                # The description promises 8; pin the literal, not the constant.
                self.assertTrue(all(count <= 8 for count in gets))
                self.assertFalse(last["truncated"])

    async def test_a_dense_burst_is_read_without_a_gap(self):
        # 40 rows inside ten minutes among sparse rows: deep splits, no loss.
        burst = [row(START + timedelta(hours=7, seconds=15 * i), 1000 + i) for i in range(40)]
        rows = sorted(spread(20) + burst, key=lambda r: r["when"])
        seen, _, _ = await self.walk(rows, cap=12, limit=200)
        self.assertEqual(seen, [r["message"] for r in rows])

    async def test_boundary_rows_are_owned_once(self):
        rows = spread(24)
        middle = START + (NOW - START) / 2
        rows += [row(middle - ONE_US, 9001), row(middle, 9002), row(middle + ONE_US, 9003)]
        rows.sort(key=lambda r: r["when"])
        seen, _, _ = await self.walk(rows, cap=10)
        self.assertEqual(seen, [r["message"] for r in rows])

    async def test_a_core_that_echoes_bounds_into_both_halves_is_deduplicated(self):
        # One call covers the whole window, so every boundary is inside it.
        rows = spread(24)
        middle = START + (NOW - START) / 2
        rows += [row(middle - ONE_US, 9001), row(middle, 9002), row(middle + ONE_US, 9003)]
        rows.sort(key=lambda r: r["when"])
        client = Core(rows, cap=10, inclusive=True)
        with patch.object(logbook, "MAX_SPLIT_GETS", 64):
            result = await self.read(client)
        self.assertIsNone(result["continuation"])
        self.assertEqual(result["entries"], rows)
        self.assertIn(middle, [high for _, high, _ in client.windows])
        self.assertIn(middle - ONE_US, [low for low, _, _ in client.windows])

    async def test_the_later_half_is_requested_from_one_microsecond_before_the_split(self):
        client = Core(spread(30), cap=10)
        await self.read(client)
        first_low, first_high, _ = client.windows[0]
        self.assertEqual((first_low, first_high), (START, NOW))
        later = [low for low, _, _ in client.windows[1:] if low != START]
        self.assertTrue(later)
        highs = {high for _, high, _ in client.windows}
        for low in later:
            # The earlier sibling ended at b; the next one starts at b - 1 us.
            self.assertIn(low + ONE_US, highs)

    async def test_a_168_hour_window_reaches_the_minimum_split_within_the_get_budget(self):
        # Every sub-window over a bound down to MIN_SPLIT: the eighth GET is
        # the first MIN_SPLIT sub-window, so the call refuses, and its
        # continuation starts after that skipped sub-window (G4).
        start = NOW - timedelta(hours=168)
        rows = [row(start + timedelta(seconds=2 * i + 1), i) for i in range(3000)]
        client = Core(rows, cap=1)
        with self.assertRaises(GovernanceError) as raised:
            await self.read(client, start_time=start.isoformat())
        self.assertEqual(raised.exception.code, ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED)
        self.assertLessEqual(len(client.calls), 8)
        low, high, _ = client.windows[-1]
        self.assertLess(high - low, 2 * logbook.MIN_SPLIT)
        continuation = raised.exception.details["continuation"]
        self.assertEqual(continuation["reason"], "oversized_sub_window_skipped")
        self.assertEqual(continuation["skipped_end_time"], high.isoformat())
        self.assertEqual(continuation["start_time"], (high - ONE_US).isoformat())

    async def test_a_168_hour_window_reads_its_first_readable_minimum_sub_window(self):
        start = NOW - timedelta(hours=168)
        rows = [row(start + timedelta(seconds=40 * i + 1), i) for i in range(400)]
        client = Core(rows, cap=2)
        result = await self.read(client, start_time=start.isoformat())
        self.assertLessEqual(len(client.calls), logbook.MAX_SPLIT_GETS)
        self.assertTrue(result["entries"])
        self.assertEqual(result["entries"], rows[:len(result["entries"])])
        self.assertEqual(result["continuation"]["reason"], "window_split")

    async def test_a_minimum_sub_window_still_over_the_limit_is_refused_when_nothing_was_read(self):
        burst = [row(START + timedelta(milliseconds=10 * i + 1), i) for i in range(50)]
        client = Core(burst, cap=5)
        reader = logbook.LogbookReader()
        with self.assertRaises(GovernanceError) as raised:
            await self.read(client, reader=reader)
        self.assertEqual(raised.exception.code, ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED)
        details = raised.exception.details
        self.assertEqual(details["reason"], "response_bytes")
        self.assertEqual(details["limit"], logbook.MAX_BYTES)
        self.assertLessEqual(len(client.calls), 8)
        shortest = min(high - low for low, high, _ in client.windows)
        self.assertGreaterEqual(shortest + ONE_US, timedelta(seconds=logbook.MIN_SPLIT_SECONDS))
        # G4: the refusal says plainly which sub-window it skipped as oversized
        # and continues after it, so the next call cannot repeat this one.
        continuation = details["continuation"]
        skipped_low = datetime.fromisoformat(continuation["skipped_start_time"])
        skipped_high = datetime.fromisoformat(continuation["skipped_end_time"])
        self.assertEqual(skipped_low, START)
        self.assertGreaterEqual(skipped_high - skipped_low, logbook.MIN_SPLIT)
        self.assertLess(skipped_high - skipped_low, 2 * logbook.MIN_SPLIT)
        self.assertEqual(continuation, {
            "start_time": (skipped_high - ONE_US).isoformat(), "end_time": NOW.isoformat(),
            "overlap_possible": False, "reason": "oversized_sub_window_skipped",
            "skipped_start_time": START.isoformat(), "skipped_end_time": skipped_high.isoformat()})
        self.assertTrue(all(skipped_low <= datetime.fromisoformat(r["when"]) < skipped_high for r in burst))
        later = await self.read(Core(burst, cap=5), start_time=continuation["start_time"])
        self.assertEqual(later["entries"], [])
        self.assertIsNone(later["continuation"])

    async def test_following_continuations_past_an_oversized_sub_window_discloses_it_and_reads_the_rest(self):
        early = spread(12, span=timedelta(hours=6))
        stuck_at = START + timedelta(hours=12)
        burst = [row(stuck_at + timedelta(milliseconds=10 * i + 1), 100 + i) for i in range(50)]
        late = spread(12, start=START + timedelta(hours=18), span=timedelta(hours=6))
        rows = early + burst + late
        seen, skipped, arguments = [], [], {}
        for _ in range(40):
            client = Core(rows, cap=5)
            try:
                result = await self.read(client, **arguments)
            except GovernanceError as refusal:
                continuation = refusal.details["continuation"]
                skipped.append((datetime.fromisoformat(continuation["skipped_start_time"]),
                                datetime.fromisoformat(continuation["skipped_end_time"])))
            else:
                seen.extend(entry["message"] for entry in result["entries"])
                continuation = result["continuation"]
                if continuation is None:
                    break
            arguments = {"start_time": continuation["start_time"], "end_time": continuation["end_time"]}
        else:
            self.fail("continuations did not converge")
        self.assertEqual(len(skipped), 1)
        low, high = skipped[0]
        self.assertLessEqual(low, stuck_at)
        self.assertLess(high - low, 2 * logbook.MIN_SPLIT)
        # Every row is returned once, or lies inside the one disclosed skipped sub-window.
        self.assertEqual(seen, [r["message"] for r in early + late])
        self.assertTrue(all(low <= datetime.fromisoformat(r["when"]) < high for r in burst))

    async def test_an_oversized_sub_window_is_not_skipped_while_it_can_still_split(self):
        # The GET budget runs out above MIN_SPLIT: refuse with no continuation.
        start = NOW - timedelta(hours=168)
        rows = [row(start + timedelta(seconds=2 * i + 1), i) for i in range(3000)]
        client = Core(rows, cap=1)
        with patch.object(logbook, "MAX_SPLIT_GETS", 4):
            with self.assertRaises(GovernanceError) as raised:
                await self.read(client, start_time=start.isoformat())
        self.assertEqual(len(client.calls), 4)
        self.assertNotIn("continuation", raised.exception.details)
        self.assertEqual(raised.exception.details["reason"], "response_bytes")

    async def test_a_minimum_sub_window_after_read_rows_returns_them_and_stops_there(self):
        early = [row(START + timedelta(seconds=5 + i), i) for i in range(3)]
        stuck_at = START + timedelta(hours=12)
        burst = [row(stuck_at + timedelta(milliseconds=10 * i + 1), 100 + i) for i in range(50)]
        client = Core(early + burst, cap=5)
        with patch.object(logbook, "MAX_SPLIT_GETS", 64):
            result = await self.read(client)
        self.assertEqual(result["entries"], early)
        self.assertEqual(result["window_split"]["stop_reason"], "sub_window_limit")
        continuation = result["continuation"]
        resume = datetime.fromisoformat(continuation["start_time"]) + ONE_US
        self.assertLessEqual(resume, stuck_at + timedelta(milliseconds=1))
        self.assertFalse(continuation["overlap_possible"])

    def assert_skipped(self, refusal, low, high):
        """The refusal names exactly ``[low, high)`` as skipped and continues after it."""
        self.assertEqual(refusal.code, ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED)
        self.assertEqual(refusal.details["reason"], "response_bytes")
        self.assertEqual(refusal.details["continuation"], {
            "start_time": (high - ONE_US).isoformat(), "end_time": NOW.isoformat(),
            "overlap_possible": False, "reason": "oversized_sub_window_skipped",
            "skipped_start_time": low.isoformat(), "skipped_end_time": high.isoformat()})

    async def test_a_direct_window_under_two_minimum_splits_still_over_a_bound_is_skipped(self):
        # Cursor r2 F751-3: a window that cannot split took the bare refusal,
        # so following it repeated the same GET.
        start = NOW - timedelta(seconds=90)
        burst = [row(start + timedelta(milliseconds=100 * i + 1), i) for i in range(40)]
        client = Core(burst, cap=5)
        with self.assertRaises(GovernanceError) as raised:
            await self.read(client, start_time=start.isoformat())
        self.assertEqual(len(client.calls), 1)
        self.assert_skipped(raised.exception, start, NOW)
        continuation = raised.exception.details["continuation"]
        after = Core(burst, cap=5)
        later = await self.read(after, start_time=continuation["start_time"],
                                end_time=continuation["end_time"])
        self.assertEqual(len(after.calls), 1)
        self.assertEqual(later["entries"], [])
        self.assertIsNone(later["continuation"])

    async def test_a_sub_window_limit_follow_up_names_its_slice_and_finishes(self):
        # The 200-second case from r2: three early rows, a burst in the second half.
        start = NOW - timedelta(seconds=200)
        early = [row(start + timedelta(seconds=5 + i), i) for i in range(3)]
        burst = [row(start + timedelta(seconds=150, milliseconds=100 * i + 1), 100 + i)
                 for i in range(40)]
        first = await self.read(Core(early + burst, cap=5), start_time=start.isoformat())
        self.assertEqual(first["entries"], early)
        continuation = first["continuation"]
        self.assertEqual(continuation["reason"], "window_split")
        resume = datetime.fromisoformat(continuation["start_time"])
        client = Core(early + burst, cap=5)
        with self.assertRaises(GovernanceError) as raised:
            await self.read(client, start_time=continuation["start_time"],
                            end_time=continuation["end_time"])
        self.assertEqual(len(client.calls), 1)
        # The slice is the follow-up's whole window, about 100 seconds, not a 60-second one.
        self.assertGreater(NOW - resume, logbook.MIN_SPLIT + timedelta(seconds=30))
        self.assertLess(NOW - resume, 2 * logbook.MIN_SPLIT)
        self.assert_skipped(raised.exception, resume, NOW)
        skip = raised.exception.details["continuation"]
        after = Core(early + burst, cap=5)
        last = await self.read(after, start_time=skip["start_time"], end_time=skip["end_time"])
        self.assertEqual(len(after.calls), 1)
        self.assertEqual(last["entries"], [])
        self.assertIsNone(last["continuation"])

    async def test_a_24_hour_walk_with_a_burst_in_its_last_seconds_discloses_the_tail_once(self):
        sparse = spread(23, span=timedelta(hours=23))
        tail = NOW - timedelta(seconds=20)
        burst = [row(tail + timedelta(milliseconds=100 * i + 1), 100 + i) for i in range(30)]
        rows = sparse + burst
        seen, skipped, arguments, refused_gets = [], [], {}, []
        for _ in range(40):
            client = Core(rows, cap=5)
            try:
                result = await self.read(client, **arguments)
            except GovernanceError as refusal:
                continuation = refusal.details["continuation"]
                refused_gets.append(len(client.calls))
                skipped.append((datetime.fromisoformat(continuation["skipped_start_time"]),
                                datetime.fromisoformat(continuation["skipped_end_time"])))
            else:
                seen.extend(entry["message"] for entry in result["entries"])
                continuation = result["continuation"]
                if continuation is None:
                    break
            arguments = {"start_time": continuation["start_time"], "end_time": continuation["end_time"]}
        else:
            self.fail("continuations did not converge")
        self.assertEqual(seen, [r["message"] for r in sparse])
        self.assertEqual(len(skipped), 1)
        low, high = skipped[0]
        self.assertEqual(high, NOW)
        self.assertGreaterEqual(high - low, logbook.MIN_SPLIT)
        self.assertLess(high - low, 2 * logbook.MIN_SPLIT)
        self.assertTrue(all(low <= datetime.fromisoformat(r["when"]) < high for r in burst))

    async def test_the_time_budget_stops_the_split(self):
        clock = Monotonic()
        client = Core(spread(60), cap=10, tick=12.0, clock=clock)
        with patch.object(logbook, "_monotonic", clock):
            result = await self.read(client)
        self.assertLessEqual(len(client.calls), 3)
        self.assertEqual(result["window_split"]["stop_reason"], "time_budget")
        self.assertEqual(result["continuation"]["reason"], "window_split")

    async def test_no_sub_get_is_started_after_the_deadline(self):
        clock, attempts = Monotonic(), []

        class Counted(Core):
            # A plain call records the attempt even if the GET is never awaited.
            def request(self, *args, **kwargs):
                attempts.append(clock.now)
                return super().request(*args, **kwargs)

        client = Counted(spread(60), cap=10, tick=12.0, clock=clock)
        with patch.object(logbook, "_monotonic", clock):
            result = await self.read(client)
        self.assertEqual(len(attempts), 3)
        self.assertTrue(all(at < 1000.0 + logbook.MAX_SECONDS for at in attempts))
        self.assertEqual(result["window_split"]["logbook_gets"], 3)
        self.assertEqual(result["window_split"]["stop_reason"], "time_budget")

    async def test_a_hanging_sub_get_is_cut_at_the_call_deadline(self):
        class Hang(Core):
            async def request(self, *args, **kwargs):
                if len(self.calls) == 2:
                    self.calls.append(None)
                    await asyncio.Event().wait()
                return await super().request(*args, **kwargs)

        rows = spread(30)
        with patch.object(logbook, "MAX_SECONDS", 0.3):
            result = await asyncio.wait_for(self.read(Hang(rows, cap=10)), 5)
        self.assertEqual(result["window_split"]["stop_reason"], "time_budget")
        self.assertEqual(result["window_split"]["logbook_gets"], 3)
        self.assertEqual(result["entries"], rows[:len(result["entries"])])
        self.assertTrue(result["entries"])
        self.assertEqual(result["continuation"]["reason"], "window_split")

    async def test_record_count_and_structure_item_limits_split_too(self):
        for reason in ("record_count", "structure_items"):
            with self.subTest(reason=reason):
                rows = spread(30)

                def decode(text, original=logbook._decode, reason=reason):
                    records = original(text)
                    if len(records) > 10:
                        raise logbook.limit_error(reason, 1)
                    return records

                with patch.object(logbook, "_decode", decode):
                    result = await self.read(Core(rows, cap=10_000))
                self.assertIn("window_split", result)
                self.assertTrue(result["entries"])
                self.assertEqual(result["entries"], rows[:len(result["entries"])])

    async def test_structure_depth_is_not_split(self):
        def decode(text):
            raise logbook.limit_error("structure_depth", logbook.MAX_DEPTH)

        client = Core(spread(4), cap=10_000)
        with patch.object(logbook, "_decode", decode):
            with self.assertRaises(GovernanceError) as raised:
                await self.read(client)
        self.assertEqual(raised.exception.details["reason"], "structure_depth")
        self.assertEqual(len(client.calls), 1)

    async def test_an_unusable_when_in_a_split_fails_closed(self):
        rows = spread(30)
        hidden = datetime.fromisoformat(rows[2]["when"])
        rows[2] = {"message": "line no-when"}
        at = lambda r: datetime.fromisoformat(r["when"]) if "when" in r else hidden
        reader = logbook.LogbookReader()
        with self.assertRaises(Exception) as raised:
            await self.read(Core(rows, cap=10, at=at), reader=reader)
        self.assertEqual(getattr(raised.exception, "code", None), ErrorCode.HA_API_ERROR)
        await asyncio.sleep(0.05)
        self.assertFalse(reader._active)

    async def test_an_unsplit_window_keeps_rows_without_a_usable_when(self):
        rows = spread(4) + [{"message": "line no-when"}]
        at = lambda r: datetime.fromisoformat(r["when"]) if "when" in r else NOW - ONE_US
        result = await self.read(Core(rows, cap=10, at=at))
        self.assertEqual(result["entries"], rows)

    async def test_the_split_stops_reading_once_the_reply_is_full(self):
        rows = [row(START + timedelta(minutes=10 * i + 1), i, message="x" * 400) for i in range(140)]
        client = Core(rows, cap=40)
        result = await self.read(client, response_limit=8_000)
        # The whole window, then the first quarter fills the reply: no more GETs.
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(result["window_split"]["stop_reason"], "response_budget")
        self.assertTrue(result["truncated"])
        self.assertTrue(result["continuation"]["overlap_possible"])

    async def test_an_entity_filter_is_sent_on_every_sub_window(self):
        client = Core(spread(30), cap=10)
        await self.read(client, entity_ids=["sensor.synthetic_a", "sensor.synthetic_b"])
        self.assertTrue(all(entity == ["sensor.synthetic_a,sensor.synthetic_b"]
                            for _, _, entity in client.windows))


class SanitizerTests(SplitCase):
    async def test_every_sub_window_goes_through_the_sanitizer(self):
        rows = spread(30)
        rows[25] = row(datetime.fromisoformat(rows[25]["when"]), 25, name=f"token {SECRET}")
        rows[3] = row(datetime.fromisoformat(rows[3]["when"]), 3, name=f"token {SECRET}")
        seen = []
        arguments = {}
        for _ in range(20):
            client = Core(rows, cap=10)
            reader = logbook.LogbookReader()
            with patch.object(logbook, "datetime", Clock):
                raw = await reader.read(
                    client, hours=None, entity_id="", response_limit=200_000,
                    secrets=(SECRET,), **{"start_time": START.isoformat(),
                                          "end_time": NOW.isoformat(), **arguments})
            self.assertNotIn(SECRET, raw)
            result = json.loads(raw)
            seen.extend(result["entries"])
            if result["continuation"] is None:
                break
            arguments = {"start_time": result["continuation"]["start_time"],
                         "end_time": result["continuation"]["end_time"]}
        self.assertEqual(len(seen), len(rows))

    async def test_decode_and_projection_run_off_the_event_loop_for_every_sub_window(self):
        loop_thread, threads = threading.current_thread(), []

        def spy(original):
            def wrapper(*args, **kwargs):
                threads.append((original.__name__, threading.current_thread()))
                return original(*args, **kwargs)
            return wrapper

        client = Core(spread(30), cap=10)
        with patch.object(logbook, "_decode", spy(logbook._decode)), \
                patch.object(logbook, "_fit", spy(logbook._fit)):
            await self.read(client)
        names = [name for name, _ in threads]
        # One decode per GET (an over-limit GET raises in the transport).
        self.assertGreaterEqual(names.count("_decode"), 4)
        self.assertEqual(names.count("_fit"), 1)
        self.assertTrue(all(thread is not loop_thread for _, thread in threads))


class SlotTests(SplitCase):
    async def test_the_slot_is_held_across_sub_gets_and_released_on_error(self):
        reader = logbook.LogbookReader()
        client = Core(spread(30), cap=10, fail_at=3)
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read(client, reader=reader)
        self.assertFalse(reader._active)
        self.assertEqual(len(client.calls), 3)

    async def test_a_concurrent_read_during_a_split_is_busy(self):
        reader = logbook.LogbookReader()
        gate, observed = asyncio.Event(), []

        class Slow(Core):
            async def request(self, *args, **kwargs):
                if len(self.calls) == 2:
                    observed.append(reader._active)
                    try:
                        await reader.read(Core([]), hours=None, entity_id="", response_limit=60_000,
                                          start_time=START.isoformat(), end_time=NOW.isoformat())
                    except GovernanceError as exc:
                        observed.append(exc.code)
                    gate.set()
                return await super().request(*args, **kwargs)

        await self.read(Slow(spread(30), cap=10), reader=reader)
        self.assertTrue(gate.is_set())
        self.assertEqual(observed, [True, ErrorCode.LOGBOOK_BUSY])

    async def test_cancellation_mid_split_releases_the_slot(self):
        reader = logbook.LogbookReader()
        started = asyncio.Event()

        class Hang(Core):
            async def request(self, *args, **kwargs):
                if len(self.calls) == 2:
                    self.calls.append(None)
                    started.set()
                    await asyncio.Event().wait()
                return await super().request(*args, **kwargs)

        task = asyncio.create_task(self.read(Hang(spread(30), cap=10), reader=reader))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        self.assertFalse(reader._active)


class LegacyTests(SplitCase):
    async def test_the_legacy_hours_mode_never_splits(self):
        reader = logbook.LogbookReader()
        client = Core(spread(30, start=NOW - timedelta(hours=12), span=timedelta(hours=12)), cap=10)
        with patch.object(logbook, "datetime", Clock):
            with self.assertRaises(GovernanceError) as raised:
                await reader.read(client, hours=12, entity_id="", response_limit=60_000)
        self.assertEqual(raised.exception.details["reason"], "response_bytes")
        self.assertEqual(len(client.calls), 1)
        self.assertFalse(reader._active)


if __name__ == "__main__":
    unittest.main()
