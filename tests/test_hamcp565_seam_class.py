"""HAMCP-565: a state exactly 1 ms before a later slice's start is not lost. Offline.

Core 2026.11.3 lists a row exactly at the requested start in neither its
start state nor its changes (see ``history_slices_sim``). Each later slice
is requested from its start - 1 ms, so a slice whose previous slice ends
with a state exactly there read the wrong state before it. The class:
every later seam, every run of states ending at that instant (lengths 1, 2,
3 and 5, alternating and repeated, duplicate timestamps), every page limit
that cuts a run across pages, against a global-collapse oracle. Then the
cursor fields that carry the back-off, forged one at a time.

The first slice (Q14 option A): the first page reads the state Core reports
at the window start itself ([start, start + 1 us)); only when slice 0's
derived start state disagrees with it is slice 0 read again from
start - 1 ms - 1 us. The same class of runs ending at start - 1 ms, the
detector request, the re-read count, the slice-0 cursor, and the fail-closed
cases.

Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from history_slices_sim import FakeReader, Recorder, core_row, us  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.history_slices import contracts as c  # noqa: E402
from ha_mcp_engineering.history_slices import native  # noqa: E402
from ha_mcp_engineering.history_slices import service as service_module  # noqa: E402
from ha_mcp_engineering.history_slices.service import HistorySliceService  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402


ENTITY = "sensor.synthetic_seam_565"
START_TEXT, END_TEXT = "2026-10-19T00:00:00Z", "2026-10-19T18:00:00Z"
START, END = us("2026-10-19T00:00:00"), us("2026-10-19T18:00:00")
SLICE_US = c.SLICE_SECONDS * 1_000_000
SEAMS = (START + SLICE_US, START + 2 * SLICE_US)
NOW_MS = us("2026-10-20T00:00:00") // 1000
LIMITS = (1, 2, 3, c.DEFAULT_LIMIT)
# State patterns for a run: alternating (every row a change) and repeated
# (some rows collapse into the state before them).
PATTERNS = {"alternating": ("a", "b", "a", "b", "a"), "repeated": ("a", "a", "b", "b", "c")}


def oracle(rows: list[tuple[int, str]]) -> tuple[str | None, list[tuple[int, str]]]:
    """The window's true start state and changes: one global collapse of every row."""

    rows = sorted(rows, key=lambda row: row[0])  # stable, like the recorder
    before = [state for ts_us, state in rows if ts_us < START]
    current = before[-1] if before else None
    start_state, changes = current, []
    for ts_us, state in rows:
        if START <= ts_us < END and state != current:
            changes.append((ts_us, state))
            current = state
    return start_state, changes


def seam_rows(seam: int, length: int, pattern: str, *, gap: int = 0) -> list[tuple[int, str]]:
    """A run of ``length`` states in consecutive microseconds ending ``gap`` before seam - 1 ms."""

    last = seam - c.OVERLAP_US - gap
    return [(last - length + 1 + index, PATTERNS[pattern][index]) for index in range(length)]


def first_rows(length: int, pattern: str, *, gap: int = 0) -> list[tuple[int, str]]:
    """A run of ``length`` states in consecutive microseconds ending ``gap`` before start - 1 ms."""

    last = START - c.OVERLAP_US - gap
    return [(last - length + 1 + index, PATTERNS[pattern][index]) for index in range(length)]


def history(*runs: list[tuple[int, str]]) -> list[tuple[int, str]]:
    rows = [(START - 3600 * 10**6, "z"), (START + 60 * 10**6, "y")]
    for run in runs:
        rows.extend(run)
    # One state just inside each later slice and one in its middle.
    for seam in SEAMS:
        rows.extend(((seam + 5 * 10**6, "x"), (seam + 3600 * 10**6, "w")))
    return rows


class SeamCase(unittest.IsolatedAsyncioTestCase):
    def make(self, rows: list[tuple[int, str]]) -> None:
        self.recorder = Recorder(entity_id=ENTITY)
        for ts_us, state in rows:
            self.recorder.add(ts_us, state)
        self.reader = FakeReader(self.recorder)
        self.codec = CursorCodec("history_slices", key=b"s" * 32, clock=lambda: NOW_MS / 1000)
        self.service = HistorySliceService(self.reader, codec=self.codec, clock=lambda: NOW_MS)

    def tearDown(self):
        self.assertEqual(self.reader.violations, [])

    async def read(self, **arguments) -> dict:
        arguments = {"entity_id": ENTITY, "start": START_TEXT, "end": END_TEXT, **arguments}
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_seam_caller"
        telemetry.core_dispatch_authorizer = self.reader.current
        try:
            return await self.service.read(arguments)
        finally:
            end_request(token)

    def record_reads(self) -> list:
        """Each page's reader, recording its reads; call after ``make``."""

        factory, readers = self.reader, []

        def wrapped():
            readers.append(_DetectorReader(factory()))
            return readers[-1]

        self.service.reader_factory = wrapped
        return readers

    async def read_all(self, limit: int) -> tuple[dict, list[tuple[int, str]], list[dict]]:
        pages = [await self.read(limit=limit)]
        while pages[-1]["next_cursor"] is not None:
            self.assertLess(len(pages), 200)
            pages.append(await self.read(limit=limit, cursor=pages[-1]["next_cursor"]))
        states = [(us(row["at"].removesuffix("+00:00")), row["state"]) for page in pages for row in page["states"]]
        return pages[0], states, pages

    async def assert_exact(self, rows: list[tuple[int, str]], label: str) -> None:
        start_state, changes = oracle(rows)
        for limit in LIMITS:
            with self.subTest(case=label, limit=limit):
                self.make(rows)
                first, states, pages = await self.read_all(limit)
                self.assertEqual(first["state_at_window_start"]["state"], start_state)
                self.assertEqual(states, changes)
                for page in pages:
                    self.assertTrue(set(page["omissions"]) <= {"states_limit_reached"}, page["omissions"])
                self.assertTrue(pages[-1]["complete"])


class SeamClassTests(SeamCase):
    async def test_every_run_ending_at_a_later_seams_last_millisecond_is_exact(self):
        for seam_index, seam in enumerate(SEAMS):
            for length in (1, 2, 3, 5):
                for pattern in PATTERNS:
                    await self.assert_exact(history(seam_rows(seam, length, pattern)),
                                            f"seam{seam_index + 1}-len{length}-{pattern}")

    async def test_runs_at_both_seams_at_once_are_exact(self):
        for length in (1, 2, 5):
            rows = history(seam_rows(SEAMS[0], length, "alternating"), seam_rows(SEAMS[1], length, "repeated"))
            await self.assert_exact(rows, f"both-len{length}")

    async def test_runs_ending_just_before_or_after_the_instant_are_exact(self):
        for seam in SEAMS:
            # Ending 1 µs before seam - 1 ms: the request start state.
            await self.assert_exact(history(seam_rows(seam, 3, "alternating", gap=1)), "gap1")
            # Ending 1 µs after it: inside the request.
            await self.assert_exact(history(seam_rows(seam, 3, "alternating", gap=-1)), "gap-1")
            # A state exactly at the seam itself.
            await self.assert_exact(history(seam_rows(seam, 2, "alternating"), [(seam, "s")]), "at-seam")

    async def test_duplicate_timestamps_at_the_instant_are_exact(self):
        for seam in SEAMS:
            instant = seam - c.OVERLAP_US
            await self.assert_exact(history([(instant - 1, "a"), (instant, "b"), (instant, "c")]), "dup-at")
            await self.assert_exact(history([(instant - 1, "a"), (instant - 1, "b"), (instant, "c")]), "dup-before")

    async def test_the_back_off_is_reported_and_only_where_needed(self):
        self.make(history(seam_rows(SEAMS[0], 2, "alternating"), seam_rows(SEAMS[1], 2, "alternating", gap=1)))
        page = await self.read()
        requested = [row["requested_from"] for row in page["coverage"]["slices"]]
        self.assertEqual(requested, [c.format_us(START - c.OVERLAP_US),
                                     c.format_us(SEAMS[0] - c.OVERLAP_US - 1),
                                     c.format_us(SEAMS[1] - c.OVERLAP_US)])
        # The first request is the window-start detector read.
        starts = [call["start_time"] for call in self.recorder.calls]
        self.assertEqual(starts, [c.format_us(START)] + requested)

    async def test_a_collapsed_state_at_the_instant_needs_no_back_off(self):
        # The last state of slice 0 equals the one before it, so Core never
        # lists it; the hidden row carries the state already read.
        self.make(history([(SEAMS[0] - c.OVERLAP_US - 1, "q"), (SEAMS[0] - c.OVERLAP_US, "q")]))
        page = await self.read()
        self.assertEqual(page["coverage"]["slices"][1]["requested_from"], c.format_us(SEAMS[0] - c.OVERLAP_US))
        self.assertEqual(oracle(self.recorder.rows)[1], [(us(row["at"].removesuffix("+00:00")), row["state"])
                                                        for row in page["states"]])

    async def test_continuation_verification_rereads_the_backed_off_window(self):
        self.make(history(seam_rows(SEAMS[0], 2, "alternating")))
        backed_off = c.format_us(SEAMS[0] - c.OVERLAP_US - 1)
        cursor = None
        positions = []
        for _ in range(4):
            before = len(self.recorder.calls)
            page = await self.read(limit=2, **({"cursor": cursor} if cursor else {}))
            if cursor is not None and positions[-1]["k"] >= 1 and (positions[-1]["o"] or positions[-1]["k"] > 1):
                # The page re-read slice 1 to verify it: from the same
                # backed-off start as its scan.
                self.assertIn(backed_off, [call["start_time"] for call in self.recorder.calls[before:]])
            self.assertEqual(page["omissions"], [] if page["next_cursor"] is None else ["states_limit_reached"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
            positions.append(self.codec.decode(cursor)["p"])
        # Slice 1 is backed off while current (b) and once finished (g).
        self.assertEqual([(p["k"], p["b"], [row[4] for row in p["g"]]) for p in positions[1:3]],
                         [(1, 1, [0]), (2, 0, [0, 1])])

    async def test_a_backed_off_first_read_asks_for_its_extra_state(self):
        # The backed-off read lists one more state before the slice start
        # (the one at the instant), so its first read asks for one more than
        # the same read not backed off, and the pages end the same way.
        first, pages = {}, {}
        for gap in (0, 1):
            self.make(history(seam_rows(SEAMS[0], 2, "alternating", gap=gap)))
            readers = self.record_reads()
            _, states, all_pages = await self.read_all(1)
            pages[gap] = (states, [page["coverage"]["complete_until"]["inclusive"] for page in all_pages])
            starts = {c.format_us(SEAMS[0] - c.OVERLAP_US - back) for back in (0, 1)}
            first[gap] = next(read for reader in readers for read in reader.reads if read[0] in starts)
        self.assertEqual(first[0], (c.format_us(SEAMS[0] - c.OVERLAP_US - 1), 0, first[1][2] + 1))
        self.assertEqual(first[1][:2], (c.format_us(SEAMS[0] - c.OVERLAP_US), 0))
        self.assertEqual([len(states) for states, _ in pages.values()], [len(pages[1][0])] * 2)
        self.assertEqual(pages[0][1], pages[1][1])


class SeamCursorTests(SeamCase):
    LATER = history(seam_rows(SEAMS[0], 2, "alternating"))

    async def asyncSetUp(self):
        # Page 2 stops inside slice 1, read backed off (b = 1); page 3 stops
        # in slice 2 with slice 1 finished and backed off (g row b = 1).
        self.make(self.LATER)
        page = await self.read(limit=2)
        page = await self.read(limit=2, cursor=page["next_cursor"])
        self.later = self.codec.decode(page["next_cursor"])
        self.assertEqual((self.later["p"]["k"], self.later["p"]["b"]), (1, 1))
        self.assertEqual(len(self.later["p"]["g"][0]), 5)
        page = await self.read(limit=2, cursor=page["next_cursor"])
        self.latest = self.codec.decode(page["next_cursor"])
        self.assertEqual([row[4] for row in self.latest["p"]["g"]], [0, 1])

    async def refused(self, payload: dict, reason: str) -> None:
        before = len(self.recorder.calls)
        with self.assertRaises(GovernanceError) as raised:
            await self.read(limit=3, cursor=self.codec.encode(payload))
        self.assertEqual(raised.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(raised.exception.details["reason"], reason)
        self.assertEqual(len(self.recorder.calls), before)

    def forged(self, base: dict, **changes) -> dict:
        return {**base, "p": {**base["p"], **changes}}

    async def test_the_genuine_cursors_resume(self):
        for payload in (self.later, self.latest):
            self.make(self.LATER)
            page = await self.read(limit=2, cursor=self.codec.encode(payload))
            self.assertEqual(page["omissions"], [] if page["next_cursor"] is None else ["states_limit_reached"])

    async def test_a_version_1_cursor_is_refused(self):
        await self.refused({**self.later, "v": 1}, "query_mismatch")

    async def test_forged_back_off_fields_are_refused(self):
        bad = "integrity_or_format_invalid"
        await self.refused(self.forged(self.later, b=2), bad)
        await self.refused(self.forged(self.later, b=-1), bad)
        await self.refused(self.forged(self.later, b=True), bad)
        await self.refused(self.forged(self.later, b=None), bad)
        without = dict(self.later["p"])
        without.pop("b")
        await self.refused({**self.later, "p": without}, bad)
        # The in-slice flag never travels in a cursor.
        await self.refused(self.forged(self.later, e=0), bad)

    async def test_forged_finished_slice_rows_are_refused(self):
        bad = "integrity_or_format_invalid"
        first, second = self.latest["p"]["g"]
        for rows in ([first[:4], second], [first, second[:4]],
                     [first, [*second[:4], 2]], [first, [*second[:4], -1]], [first, [*second[:4], True]],
                     [first, [*second, 0]]):
            with self.subTest(rows=rows):
                await self.refused(self.forged(self.latest, g=rows), bad)


class FirstSliceTests(SeamCase):
    """Q14 option A: the detector read and the one slice-0 re-read."""

    MISMATCH = history(first_rows(2, "alternating"))

    def starts(self) -> list[str]:
        return [call["start_time"] for call in self.recorder.calls]

    async def test_every_run_ending_at_the_first_slices_last_millisecond_is_exact(self):
        for length in (1, 2, 3, 5):
            for pattern in PATTERNS:
                for gap in (0, 1, -1):
                    await self.assert_exact(history(first_rows(length, pattern, gap=gap)),
                                            f"first-len{length}-{pattern}-gap{gap}")
        await self.assert_exact(history(first_rows(2, "alternating"), [(START, "s")]), "first-at-start")
        instant = START - c.OVERLAP_US
        await self.assert_exact(history([(instant - 1, "a"), (instant, "b"), (instant, "c")]), "first-dup-at")
        await self.assert_exact(history([(instant - 1, "a"), (instant - 1, "b"), (instant, "c")]),
                                "first-dup-before")
        await self.assert_exact(history(first_rows(2, "alternating"), seam_rows(SEAMS[0], 2, "repeated")),
                                "first-and-seam")

    async def test_the_detector_request_is_the_window_start_microsecond(self):
        self.make(history())
        page = await self.read()
        first = self.recorder.calls[0]
        self.assertEqual((first["entity_id"], first["start_time"], first["end_time"]),
                         (ENTITY, c.format_us(START), c.format_us(START + 1)))
        self.assertEqual(page["state_at_window_start"], {"since": None, "state": "z"})

    async def test_slice_0_is_read_again_only_when_it_disagrees(self):
        plain = [c.format_us(START), c.format_us(START - c.OVERLAP_US)] + [
            c.format_us(seam - c.OVERLAP_US) for seam in SEAMS]
        # No state at start - 1 ms, or one that collapses into the state
        # before it: one extra request, the detector.
        for rows in (history(), history(first_rows(2, "alternating", gap=1)),
                     history([(START - c.OVERLAP_US - 1, "q"), (START - c.OVERLAP_US, "q")])):
            self.make(rows)
            page = await self.read()
            self.assertEqual(self.starts(), plain)
            self.assertEqual(page["upstream_calls"], 4)
            self.assertEqual(page["coverage"]["slices"][0]["requested_from"], c.format_us(START - c.OVERLAP_US))
        # A changed state exactly at start - 1 ms: slice 0 once more, backed off.
        self.make(self.MISMATCH)
        page = await self.read()
        backed_off = c.format_us(START - c.OVERLAP_US - 1)
        self.assertEqual(self.starts(), plain[:2] + [backed_off] + plain[2:])
        self.assertEqual(page["upstream_calls"], 5)
        self.assertEqual(page["coverage"]["slices"][0]["requested_from"], backed_off)
        self.assertEqual(page["state_at_window_start"], {"since": c.format_us(START - c.OVERLAP_US), "state": "b"})
        self.assertTrue(page["complete"])

    async def test_a_backed_off_synthetic_start_state_has_no_since(self):
        # The hidden row at start - 1 ms - 1 us differs; the row at
        # start - 1 ms repeats the state before both, so Core collapses it
        # and reports only the prevailing state at the backed-off start.
        self.make(history([(START - c.OVERLAP_US - 1, "a"), (START - c.OVERLAP_US, "z")]))
        page = await self.read()
        self.assertEqual(page["coverage"]["slices"][0]["requested_from"], c.format_us(START - c.OVERLAP_US - 1))
        self.assertEqual(page["state_at_window_start"], {"since": None, "state": "z"})

    async def test_slice_0_carries_its_back_off_in_the_cursor(self):
        # Two more states in slice 0, so limit 1 stops inside it.
        self.make(self.MISMATCH + [(START + 120 * 10**6, "v"), (START + 180 * 10**6, "u")])
        backed_off = c.format_us(START - c.OVERLAP_US - 1)
        page = await self.read(limit=1)
        current = self.codec.decode(page["next_cursor"])["p"]
        self.assertEqual((current["k"], current["b"]), (0, 1))
        # The continuation verifies slice 0 from the backed-off start, with
        # no new detector read, and resumes.
        before = len(self.recorder.calls)
        page = await self.read(limit=1, cursor=page["next_cursor"])
        self.assertEqual(self.starts()[before], backed_off)
        self.assertNotIn(c.format_us(START), self.starts()[before:])
        self.assertEqual(page["omissions"], ["states_limit_reached"])
        cursor = page["next_cursor"]
        while True:
            position = self.codec.decode(cursor)["p"]
            if position["k"] >= 1:
                break
            page = await self.read(limit=1, cursor=cursor)
            cursor = page["next_cursor"]
        self.assertEqual(position["g"][0][4], 1)
        before = len(self.recorder.calls)
        page = await self.read(limit=1, cursor=cursor)
        self.assertEqual(self.starts()[before], backed_off)
        self.assertEqual(page["omissions"], [] if page["next_cursor"] is None else ["states_limit_reached"])

    async def test_disagreement_after_the_re_read_fails_closed(self):
        self.make(self.MISMATCH)

        def move(index: int) -> None:
            if index == 2:  # the re-read: a new state inside the overlap
                self.recorder.add(START - c.OVERLAP_US // 2, "c")

        self.reader.before_call = move
        page = await self.read()
        self.assertEqual(len(self.recorder.calls), 3)
        self.assertIn("continuity_broken", page["omissions"])
        self.assertIsNone(page["state_at_window_start"])
        self.assertIsNone(page["next_cursor"])
        self.assertFalse(page["complete"])

    async def test_a_failed_detector_read_fails_the_page(self):
        self.make(history())
        self.reader.fail_at = {0}
        page = await self.read()
        self.assertEqual(len(self.recorder.calls), 1)
        self.assertEqual(page["completeness"], "failed")
        self.assertIsNone(page["state_at_window_start"])
        self.assertEqual(page["states"], [])
        self.assertIsNotNone(page["next_cursor"])

    async def test_an_invalid_detector_body_is_refused(self):
        bodies = {
            # The parser admits this one; only the detector's row count refuses it.
            "two rows": [[core_row(ENTITY, START, "a", full=True), core_row(ENTITY, START, "b", full=False)]],
            # The parser refuses rows outside the requested window.
            "after the start": [[core_row(ENTITY, START + 1, "a", full=True)]],
            "before the start": [[core_row(ENTITY, START - 1, "a", full=True)]],
        }
        for label, body in bodies.items():
            with self.subTest(body=label):
                self.make(history())
                self.reader.transform = lambda result, body=body: body if len(self.recorder.calls) == 1 else result
                page = await self.read()
                self.assertEqual(len(self.recorder.calls), 1)
                self.assertIn("representation_invalid", page["omissions"])
                self.assertIsNone(page["state_at_window_start"])
                self.assertIsNone(page["next_cursor"])

    async def test_the_re_read_drops_the_first_reads_gateway_partial_flag(self):
        # The first slice-0 read carries a state the reader truncates (one
        # inside the slice, so the next slice's start state still agrees); the
        # re-read does not, so the page is not partial.
        long_state = "v" * (native.MAX_SANITIZED_STRING + 100)

        def lengthen(index: int, result):
            for row in result[0] if index == 1 else ():
                if row["state"] == "v":
                    row["state"] = long_state
            return result

        middle = [(START + 30 * 10**6, "v")]
        for rows, rereads in ((history(middle), False), (history(first_rows(2, "alternating"), middle), True)):
            with self.subTest(rereads=rereads):
                self.make(rows)
                self.reader.transform = lambda result: lengthen(len(self.recorder.calls) - 1, result)
                page = await self.read()
                self.assertEqual(len(self.recorder.calls), 5 if rereads else 4)
                # Without a re-read the truncation shows, so the probe is live.
                self.assertEqual("gateway_redacted_or_truncated" in page["omissions"], not rereads)
                self.assertEqual(page["coverage"]["slices"][0]["gateway_redacted_or_truncated"], not rereads)
                self.assertEqual(page["complete"], rereads)

    async def test_the_re_read_drops_the_first_reads_start_state(self):
        # No state before the window, so the detector finds none. History
        # changes between the reads: the first slice-0 read shows a state at
        # start - 1 ms, the re-read shows none. The start state is the re-read's.
        self.make([(START + 60 * 10**6, "y")])

        def earlier(result):
            if len(self.recorder.calls) != 2:
                return result
            rows = [{"state": row["state"], "last_changed": row["last_changed"]} for row in result[0]] if result else []
            return [[core_row(ENTITY, START - c.OVERLAP_US, "q", full=True), *rows]]

        self.reader.transform = earlier
        page = await self.read()
        self.assertEqual(self.starts()[:3], [c.format_us(START), c.format_us(START - c.OVERLAP_US),
                                             c.format_us(START - c.OVERLAP_US - 1)])
        self.assertIsNone(page["state_at_window_start"])
        self.assertEqual([row["state"] for row in page["states"]], ["y"])
        self.assertTrue(page["complete"])


class FirstSliceRetryTests(SeamCase):
    """Review R1-H1: a cursor issued before slice 0 is checked keeps the detector."""

    # A changed state exactly at start - 1 ms, then a return to the state before it.
    ROWS = [(START - 3600 * 10**6, "z"), (START - c.OVERLAP_US, "b"), (START + 1800 * 10**6, "z")]

    def starts(self, since: int = 0) -> list[str]:
        return [call["start_time"] for call in self.recorder.calls[since:]]

    async def continue_from(self, page: dict, limit: int = c.DEFAULT_LIMIT) -> list[dict]:
        pages = []
        while page["next_cursor"] is not None:
            self.assertLess(len(pages), 200)
            page = await self.read(limit=limit, cursor=page["next_cursor"])
            pages.append(page)
        return pages

    @staticmethod
    def flat(pages: list[dict]) -> list[tuple[int, str]]:
        return [(us(row["at"].removesuffix("+00:00")), row["state"]) for page in pages for row in page["states"]]

    async def test_a_retry_after_each_first_page_failure_matches_a_fresh_read(self):
        self.make(self.ROWS)
        fresh, states, _ = await self.read_all(c.DEFAULT_LIMIT)
        self.assertEqual(fresh["state_at_window_start"], {"since": c.format_us(START - c.OVERLAP_US), "state": "b"})
        self.assertEqual(states, oracle(self.ROWS)[1])
        backed_off = c.format_us(START - c.OVERLAP_US - 1)
        # Fail the detector, the first slice-0 read, then the re-read. The
        # cursor carries the re-read flag and the detector digest it has.
        for failed, carried in ((0, (0, False)), (1, (0, True)), (2, (1, True))):
            with self.subTest(failed=failed):
                self.make(self.ROWS)
                self.reader.fail_at = {failed}
                page = await self.read()
                self.assertIn("core_read_timeout", page["omissions"])
                self.assertIsNone(page["state_at_window_start"])
                self.assertEqual(page["states"], [])
                position = self.codec.decode(page["next_cursor"])["p"]
                self.assertEqual((position["k"], position["o"], position["c"]), (0, 0, 0))
                self.assertEqual((position["b"], position["x"] is not None), carried)
                before = len(self.recorder.calls)
                pages = await self.continue_from(page)
                # The retry reads the detector again, then slice 0 backed off.
                self.assertEqual(self.starts(before)[0], c.format_us(START))
                self.assertIn(backed_off, self.starts(before))
                self.assertEqual(pages[0]["state_at_window_start"], fresh["state_at_window_start"])
                self.assertEqual(self.flat(pages), states)
                self.assertTrue(pages[-1]["complete"])

    async def test_an_overlap_change_before_the_retry_is_stale(self):
        # After the detector read succeeded: its result is in the cursor.
        for failed in (1, 2):
            with self.subTest(failed=failed):
                self.make(self.ROWS)
                self.reader.fail_at = {failed}
                page = await self.read()
                self.recorder.add(START - c.OVERLAP_US // 2, "c")
                before = len(self.recorder.calls)
                with self.assertRaises(GovernanceError) as raised:
                    await self.read(cursor=page["next_cursor"])
                self.assertEqual(raised.exception.code, ErrorCode.STALE_CURSOR)
                self.assertEqual(raised.exception.details["reason"], "history_continuity_broken")
                # Only the detector read ran.
                self.assertEqual(self.starts(before), [c.format_us(START)])

    async def test_an_overlap_change_after_the_retrys_detector_is_stale(self):
        # The retry's detector agrees with the cursor; the backed-off re-read
        # then disagrees with it: the one-page fail-closed case, on a retry.
        self.make(self.ROWS)
        self.reader.fail_at = {2}
        page = await self.read()
        before = len(self.recorder.calls)

        def move(index: int) -> None:
            if index == before + 1:
                self.recorder.add(START - c.OVERLAP_US // 2, "c")

        self.reader.before_call = move
        with self.assertRaises(GovernanceError) as raised:
            await self.read(cursor=page["next_cursor"])
        self.assertEqual(raised.exception.code, ErrorCode.STALE_CURSOR)
        self.assertEqual(raised.exception.details["reason"], "history_continuity_broken")
        self.assertEqual(self.starts(before), [c.format_us(START), c.format_us(START - c.OVERLAP_US - 1)])

    async def test_a_retry_after_a_failed_detector_reads_changed_history_fresh(self):
        # No detector result was ever returned, so the retry is a fresh read.
        self.make(self.ROWS)
        self.reader.fail_at = {0}
        page = await self.read()
        self.recorder.add(START - c.OVERLAP_US // 2, "c")
        pages = await self.continue_from(page)
        self.assertEqual(pages[0]["state_at_window_start"],
                         {"since": c.format_us(START - c.OVERLAP_US // 2), "state": "c"})
        self.assertEqual(self.flat(pages), oracle(self.recorder.rows)[1])
        self.assertTrue(pages[-1]["complete"])

    async def test_slice_0s_entries_before_the_start_are_read_in_its_first_call(self):
        # Forty states inside the 1 ms before the start. At limit 1 a read of
        # need + 2 entries per call would stop at the call limit before the
        # start check, leaving a cursor no page could check.
        rows = [(START - 3600 * 10**6, "z")]
        rows += [(START - c.OVERLAP_US + 20 * index, f"p{index:02d}") for index in range(40)]
        rows += [(START + 60 * 10**6, "y"), (START + 120 * 10**6, "x")]
        self.make(rows)
        fresh, states, _ = await self.read_all(c.DEFAULT_LIMIT)
        self.assertEqual(fresh["state_at_window_start"],
                         {"since": c.format_us(START - c.OVERLAP_US + 780), "state": "p39"})
        self.make(rows)
        readers = self.record_reads()
        page = await self.read(limit=1)
        # The detector, then one read of slice 0 that holds all forty.
        self.assertEqual([read[:2] for read in readers[0].reads],
                         [(c.format_us(START), 0), (c.format_us(START - c.OVERLAP_US), 0)])
        self.assertEqual(page["state_at_window_start"], fresh["state_at_window_start"])
        self.assertEqual(page["omissions"], ["states_limit_reached"])
        position = self.codec.decode(page["next_cursor"])["p"]
        self.assertEqual((position["k"], position["c"]), (0, 1))
        pages = [page, *await self.continue_from(page, limit=1)]
        self.assertEqual(self.flat(pages), states)
        self.assertTrue(pages[-1]["complete"])

    async def test_a_slice_0_cursor_inside_the_unchecked_entries_is_refused(self):
        self.make(self.ROWS)
        self.reader.fail_at = {0}
        payload = self.codec.decode((await self.read())["next_cursor"])
        self.assertEqual((payload["p"]["k"], payload["p"]["c"]), (0, 0))
        # The control, checked: the format passes and verification refuses
        # the made-up digests.
        for checked, code, reason in ((0, ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid"),
                                      (1, ErrorCode.STALE_CURSOR, "history_continuity_broken")):
            with self.subTest(checked=checked):
                forged = {**payload, "p": {**payload["p"], "o": 1, "a": "0" * 32, "h": "0" * 32, "c": checked}}
                before = len(self.recorder.calls)
                with self.assertRaises(GovernanceError) as raised:
                    await self.read(cursor=self.codec.encode(forged))
                self.assertEqual((raised.exception.code, raised.exception.details["reason"]), (code, reason))
                self.assertEqual(len(self.recorder.calls) > before, bool(checked))

    async def test_a_checked_slice_0_cursor_reads_no_detector(self):
        # The control: once slice 0 is checked, a continuation verifies it
        # and does not report the start state again.
        self.make(self.ROWS + [(START + 120 * 10**6, "v"), (START + 180 * 10**6, "u")])
        page = await self.read(limit=1)
        self.assertEqual(page["state_at_window_start"]["state"], "b")
        self.assertEqual(self.codec.decode(page["next_cursor"])["p"]["c"], 1)
        before = len(self.recorder.calls)
        page = await self.read(limit=1, cursor=page["next_cursor"])
        self.assertNotIn(c.format_us(START), self.starts(before))
        self.assertEqual(page["state_at_window_start"], "reported_on_first_page_only")


class ByteTrimSeamTests(SeamCase):
    """Review R1-H2: a response-byte trim that keeps a slice's last state."""

    @staticmethod
    def rows(before: int) -> list[tuple[int, str]]:
        pad = "é" * 250
        rows = [(START - 3600 * 10**6, "z")]
        rows += [(START + index * 600 * 10**6, f"s{index:02d}{pad}") for index in range(1, before + 1)]
        rows.append((SEAMS[0] - c.OVERLAP_US, "SEAM"))
        rows += [(SEAMS[0] + index * 300 * 10**6, f"{index:02d}{pad}") for index in range(1, 21)]
        return rows

    async def test_a_trim_at_a_slices_last_state_carries_the_next_back_off(self):
        hits = 0
        for before in range(15, 31):
            rows = self.rows(before)
            self.make(rows)
            page = await self.read(limit=100)
            if not page["states"] or page["states"][-1]["state"] != "SEAM":
                continue
            hits += 1
            with self.subTest(before=before):
                self.assertIn("response_bytes_limit", page["omissions"])
                self.assertEqual(page["coverage"]["complete_until"],
                                 {"at": c.format_public(SEAMS[0]), "inclusive": False})
                position = self.codec.decode(page["next_cursor"])["p"]
                self.assertEqual((position["k"], position["o"], position["b"]), (1, 0, 1))
                pages = [page]
                while pages[-1]["next_cursor"] is not None:
                    self.assertLess(len(pages), 50)
                    pages.append(await self.read(limit=100, cursor=pages[-1]["next_cursor"]))
                for later in pages:
                    self.assertNotIn("continuity_broken", later["omissions"])
                self.assertEqual(pages[1]["coverage"]["slices"][0]["requested_from"],
                                 c.format_us(SEAMS[0] - c.OVERLAP_US - 1))
                states = FirstSliceRetryTests.flat(pages)
                self.assertTrue(pages[-1]["complete"])
                self.assertEqual(states, oracle(rows)[1])
                self.make(rows)
                _, small, small_pages = await self.read_all(10)
                self.assertTrue(small_pages[-1]["complete"])
                self.assertEqual(states, small)
        # The fixture must reach the case: some size cuts at the seam state.
        self.assertGreater(hits, 0)


class _DetectorReader:
    """The real reader, except at the detector read.

    The native parser already refuses most bodies the detector's own checks
    exist for (a row outside the window, a page shorter than its total), so
    those checks are reached only through a reader result in the reviewed
    tuple shape. ``lease_lost`` loses the lease at the detector's own check:
    the page checks it once before the scan, the detector second.
    """

    def __init__(self, inner, result=None, *, lease_lost=False):
        self.inner, self.result, self.lease_lost = inner, result, lease_lost
        self.current_checks, self.reads = 0, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def current(self) -> bool:
        self.current_checks += 1
        if self.lease_lost and self.current_checks == 2:
            return False
        return self.inner.current()

    async def read(self, entity_id, start, end, offset, limit):
        self.reads.append((start, offset, limit))
        if self.result is not None and end == c.format_us(START + 1):
            return self.result
        return await self.inner.read(entity_id, start, end, offset, limit)


class DetectorGuardTests(SeamCase):
    """Each check in ``_detect`` on its own."""

    def wrap(self, result=None, *, lease_lost=False) -> None:
        self.make(history())
        factory = self.reader
        self.service.reader_factory = lambda: _DetectorReader(factory(), result, lease_lost=lease_lost)

    async def test_each_out_of_contract_detector_result_is_refused(self):
        results = {
            "two rows at the start": ([(START, "a"), (START, "b")], 2, False),
            "fewer rows than the total": ([], 1, False),
            "more rows than were read": ([(START, "a"), (START, "b")], 3, False),
            "a row after the start": ([(START + 1, "a")], 1, False),
            "a row before the start": ([(START - 1, "a")], 1, False),
        }
        for label, result in results.items():
            with self.subTest(result=label):
                self.wrap(result)
                page = await self.read()
                self.assertEqual(self.recorder.calls, [])
                self.assertIn("representation_invalid", page["omissions"])
                self.assertIsNone(page["state_at_window_start"])
                self.assertIsNone(page["next_cursor"])

    async def test_a_valid_detector_result_through_the_wrapper_is_used(self):
        # The control: the wrapper itself does not cause the refusals above.
        self.wrap(([(START, "z")], 1, False))
        page = await self.read()
        self.assertEqual(len(self.recorder.calls), 3)
        self.assertEqual(page["omissions"], [])
        self.assertEqual(page["state_at_window_start"], {"since": None, "state": "z"})
        self.assertTrue(page["complete"])

    async def test_a_lease_lost_at_the_detector_reads_nothing(self):
        self.wrap(lease_lost=True)
        page = await self.read()
        self.assertEqual(self.recorder.calls, [])
        self.assertIn("provider_authority_changed", page["omissions"])
        self.assertIsNone(page["state_at_window_start"])


if __name__ == "__main__":
    unittest.main()
