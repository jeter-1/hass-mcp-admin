"""HAMCP-547: the longest runs of one entity in a state (``get_state_runs``).

Release 2.12.0 decision sheet items E1 and D4 (Josh, 2026-11-28, as relayed
by the architect). ``history`` slices the unchanged HAMCP-511 history request
(``history_slices_sim.Recorder`` models Core 2026.11.3); ``statistics`` uses
the ``get_statistics`` reader at ``hour`` over the PR-A synthetic recorder.
The reducer is checked against brute-force oracles that never slice. Slices
halve only on the bare single-read refusal; a contract test pins that an
oversize body is that refusal through the real REST client against a
loopback peer. Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
from dataclasses import replace
import inspect
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from history_slices_sim import Recorder, core_row, parse_us, us  # noqa: E402
from tests.test_hamcp547_statistics_read import (  # noqa: E402
    ENERGY, ID_SECRET, NOW_MS, SECRET, TEMP, SyntheticCore, SyntheticRecorder,
)

from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient  # noqa: E402
from ha_mcp_engineering.clients.single_read import MAX_READ_BYTES, SINGLE_READ  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.history_slices import native  # noqa: E402
from ha_mcp_engineering.history_slices import service as history_service  # noqa: E402
from ha_mcp_engineering.history_slices.service import ReadSlots  # noqa: E402
from ha_mcp_engineering.incident_logs.contracts import format_ms  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.state_runs import contracts as c  # noqa: E402
from ha_mcp_engineering.state_runs import service  # noqa: E402
from ha_mcp_engineering.statistics_read import contracts as statistics_contracts  # noqa: E402
from ha_mcp_engineering.statistics_read import native as statistics_native  # noqa: E402
from ha_mcp_engineering.statistics_read import service as statistics_service  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402
from ha_mcp_engineering.tools import state_runs as tool_module  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
SECOND, HOUR, DAY = c.SECOND_US, c.HOUR_US, c.DAY_US
MS = 1000
CALLER = "synthetic_authenticated_caller"
ENTITY = "sensor.synthetic_state_runs_547"
S = us("2026-08-01T00:00:00")
HOUR_MS = statistics_contracts.HOUR_MS
# Synthetic, unmistakable credentials (assembled so no literal is secret-shaped).
HA_TOKEN = "synthetic-ha-" + "credential-547"
ACCESS_SECRET = "synthetic-access-" + "secret-547"


def iso(value_us: int) -> str:
    return c.format_utc(value_us)


def arg(value_us: int) -> str:
    """An argument timestamp in whole milliseconds (HAMCP-570: finer times are normalized)."""

    return format_ms(value_us // MS)


def history_request(start_us=S, end_us=S + DAY, *, match=None, top=c.DEFAULT_TOP, entity_id=ENTITY, **extra):
    arguments = {"entity_id": entity_id, "start": arg(start_us), "end": arg(end_us),
                 "match": match or {"states": ["on"]}, "top": top, **extra}
    return c.validate_arguments(arguments, now_ms=NOW_MS)


def statistics_request(start_ms, end_ms, *, match=None, entity_id=TEMP, **extra):
    arguments = {"entity_id": entity_id, "start": arg(start_ms * MS), "end": arg(end_ms * MS),
                 "match": match or {"below": 10}, "source": "statistics", **extra}
    return c.validate_arguments(arguments, now_ms=NOW_MS)


def settings(ha_url: str) -> Settings:
    return Settings(
        ha_url=ha_url, ha_token=HA_TOKEN, access_secret=ACCESS_SECRET, port=8100,
        audit_path="unused-synthetic", rate_limit_per_minute=120, rate_limit_burst=20,
        destructive_services=frozenset(), ha_timeout_seconds=1.0,
    )


class HistoryClient:
    """A fake Core REST client over ``Recorder``.

    ``refuse(span_us)`` raises the bare single-read refusal for a requested
    span; ``fail`` maps a call index to an exception; ``drop_start`` drops
    the start-state row of the listed call indexes; ``hook(index)`` runs
    before the reply.
    """

    def __init__(self, recorder: Recorder):
        self.recorder = recorder
        self.calls: list[tuple[int, int]] = []
        self.single_read: list[bool] = []
        self.refuse = None
        self.fail: dict[int, BaseException] = {}
        self.drop_start: set[int] = set()
        self.hook = None

    async def request(self, method, path, body=None, raw=False, expected_statuses=frozenset(), *,
                      logbook_read=False):
        query = dict(path.query)
        if (method, raw, body, path.template) != ("GET", True, None, "/history/period/{}"):
            raise AssertionError(f"unexpected request {method} {path!s}")
        start, end = parse_us(path.values[0]), parse_us(query["end_time"])
        index = len(self.calls)
        self.calls.append((start, end))
        self.single_read.append(SINGLE_READ.get())
        if self.hook is not None:
            self.hook(index)
        if index in self.fail:
            raise self.fail[index]
        if self.refuse is not None and self.refuse(end - start):
            raise HomeAssistantUnavailableError()
        entity_id = query["filter_entity_id"]
        rows = self.recorder.query(start, end) if entity_id == self.recorder.entity_id else []
        if index in self.drop_start and rows and rows[0][0] == start:
            rows = rows[1:]
        if not rows:
            return "[]"
        return json.dumps([[core_row(entity_id, ts, state, full=position == 0 or self.recorder.full_rows)
                            for position, (ts, state) in enumerate(rows)]])


def state_at(rows: list[tuple[int, str]], t: int) -> str | None:
    found = None
    for ts, state in rows:
        if ts > t:
            break
        found = state
    return found


def oracle_history(rows, start, end, states):
    """Runs over ``[max(start, first row), end)`` from the rows alone, never sliced."""

    rows = sorted(rows)
    first = next((ts for ts, _ in rows), None)
    if first is None or first >= end:
        return None
    cover = max(start, first)
    points = [cover] + [ts for ts, _ in rows if cover < ts < end] + [end]
    runs, matched = [], 0
    for t0, t1 in zip(points, points[1:]):
        if t0 >= t1:
            continue
        if state_at(rows, t0) in states:
            matched += t1 - t0
            if runs and runs[-1][1] == t0:
                runs[-1][1] = t1
            else:
                runs.append([t0, t1])
    return {"cover": cover, "runs": [(a, b, a == cover, b == end) for a, b in runs], "matched": matched}


def oracle_reduce(segments, top):
    """Brute force over unit cells (segment bounds are whole seconds)."""

    cells = []
    for t0, t1, value in segments:
        cells += [(t0 + index * SECOND, value) for index in range((t1 - t0) // SECOND)]
    runs, index = [], 0
    while index < len(cells):
        if cells[index][1] is True:
            begin = index
            while index < len(cells) and cells[index][1] is True:
                index += 1
            runs.append((cells[begin][0], cells[index - 1][0] + SECOND,
                         begin == 0 or cells[begin - 1][1] is None,
                         index == len(cells) or cells[index][1] is None))
        else:
            index += 1
    ordered = sorted(runs, key=lambda run: (-(run[1] - run[0]), run[0]))[:top]
    return ordered, len(runs), sum(SECOND for _, value in cells if value is True)


def as_runs(reply):
    return [(us(run["start"].rstrip("Z")), us(run["end"].rstrip("Z")), run["open_at_start"], run["open_at_end"])
            for run in reply["longest"]]


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = Recorder(entity_id=ENTITY)
        self.client = HistoryClient(self.history)
        self.stats = SyntheticRecorder()
        self.core = SyntheticCore()
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = CALLER
        self.authorized = True
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized

    def readers(self):
        return (native.NativeHistoryReader(self.client, known_secrets=(SECRET,)),
                service.StateRunsStatisticsReader(self.stats, self.core, known_secrets=(SECRET, ID_SECRET)))

    async def read(self, req, *, slots=None, readers=None):
        history_reader, statistics_reader = readers or self.readers()
        return await service.read(req, history_reader=history_reader, statistics_reader=statistics_reader,
                                  slots=slots or ReadSlots())

    async def refused(self, req, **kwargs) -> c.StateRunsError:
        with self.assertRaises(c.StateRunsError) as caught:
            await self.read(req, **kwargs)
        return caught.exception

    def slices(self):
        """The slice reads: every Core read after the HAMCP-576 detector read of [start, start + 1 us)."""

        (detector_start, detector_end), *slices = self.client.calls
        self.assertEqual(detector_end - detector_start, 1)
        return slices

    def spans(self):
        return [end - start - native_overlap() for start, end in self.slices()]


def native_overlap() -> int:
    from ha_mcp_engineering.history_slices.contracts import OVERLAP_US
    return OVERLAP_US


class ArgumentTests(unittest.TestCase):
    def test_valid_requests_and_defaults(self):
        req = history_request(top=None)
        self.assertEqual((req.source, req.states, req.statistic, req.top), ("history", ("on",), None, 5))
        below = statistics_request(0, HOUR_MS * 24, match={"below": 3})
        above = statistics_request(0, HOUR_MS * 24, match={"above": -2.5})
        self.assertEqual((below.statistic, below.below, above.statistic, above.above), ("max", 3.0, "min", -2.5))
        self.assertEqual(statistics_request(0, HOUR_MS, statistic="mean").statistic, "mean")

    def test_invalid_arguments_are_one_closed_reason(self):
        base = {"entity_id": ENTITY, "start": arg(S), "end": arg(S + DAY), "match": {"states": ["on"]}}
        cases = [
            [], {**base, "extra": 1}, {key: base[key] for key in ("entity_id", "start", "end")},
            {**base, "entity_id": "not an id"}, {**base, "source": "logbook"}, {**base, "top": 0},
            {**base, "top": 21}, {**base, "top": True}, {**base, "match": {}},
            {**base, "match": {"states": ["on"], "below": 1}}, {**base, "match": {"between": 1}},
            {**base, "match": {"states": []}}, {**base, "match": {"states": ["a"] * 2}},
            {**base, "match": {"states": [str(n) for n in range(9)]}}, {**base, "match": {"states": [""]}},
            {**base, "match": {"states": ["x" * 256]}}, {**base, "match": {"states": [1]}},
            {**base, "match": {"below": True}}, {**base, "match": {"below": float("nan")}},
            {**base, "match": {"above": 1e16}}, {**base, "match": {"below": "1"}},
            {**base, "statistic": "max"}, {**base, "source": "statistics"},
            {**base, "source": "statistics", "match": {"below": 1}, "statistic": "sum"},
            {**base, "start": "2026-08-01"}, {**base, "end": arg(S)}, {**base, "start": arg(S + 2 * DAY)},
            {**base, "start": "2026-08-01T00:00:00.0000001Z"},
            {**base, "end": "2027-11-28T00:00:00Z"}, {**base, "start": "1969-12-31T00:00:00Z"},
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(c.StateRunsError) as caught:
                    c.validate_arguments(arguments, now_ms=NOW_MS)
                self.assertEqual(caught.exception.reason, "invalid_arguments")
                self.assertEqual(caught.exception.code, ErrorCode.INVALID_REQUEST)

    def test_window_caps_per_source(self):
        history_request(S, S + 92 * DAY)
        with self.assertRaises(c.StateRunsError) as caught:
            history_request(S, S + 92 * DAY + SECOND)
        self.assertEqual((caught.exception.reason, caught.exception.details["max_days"]),
                         ("window_too_large", 92))
        end_ms = NOW_MS - DAY // MS
        statistics_request(end_ms - 416 * DAY // MS, end_ms)
        with self.assertRaises(c.StateRunsError) as caught:
            statistics_request(end_ms - 416 * DAY // MS - 1, end_ms)
        self.assertEqual((caught.exception.reason, caught.exception.details["max_days"]),
                         ("window_too_large", 416))

    def test_closed_error_reasons_and_causes(self):
        self.assertEqual(c.StateRunsError("synthetic").reason, "state_runs_unavailable")
        error = c.StateRunsError("state_runs_unavailable", cause="synthetic", detail="response_too_large")
        self.assertEqual((error.details["cause"], "detail" in error.details), ("core_read_unavailable", False))
        error = c.StateRunsError("state_runs_unavailable", cause="core_read_failed", detail="response_too_large")
        self.assertEqual(error.details["detail"], "response_too_large")
        busy = c.StateRunsError("read_in_progress", scope="synthetic")
        self.assertEqual((busy.code, busy.details["scope"]), (ErrorCode.READ_BUSY, "global"))
        self.assertEqual(c.StateRunsError("authority_unavailable").code, ErrorCode.PROVIDER_UNAVAILABLE)

    def test_format_utc(self):
        self.assertEqual(c.format_utc(S), "2026-08-01T00:00:00Z")
        self.assertEqual(c.format_utc(S + 5), "2026-08-01T00:00:00.000005Z")


class ReducerTests(unittest.TestCase):
    def test_reducer_matches_a_brute_force_oracle(self):
        for trial in range(400):
            # Each trial has its own fixed seed, named in the subTest, so one
            # failing trial reproduces alone.
            seed = 547_000 + trial
            generator = random.Random(seed)
            segments, t = [], S
            for _ in range(generator.randint(0, 25)):
                width = generator.randint(1, 6) * SECOND
                segments.append((t, t + width, generator.choice((True, True, False, None))))
                t += width
            top = generator.randint(1, 8)
            with self.subTest(seed=seed, trial=trial):
                longest, run_count, matched = service.reduce_runs(segments, top)
                expected, expected_count, expected_matched = oracle_reduce(segments, top)
                self.assertEqual([(us(run["start"].rstrip("Z")), us(run["end"].rstrip("Z")),
                                   run["open_at_start"], run["open_at_end"]) for run in longest], expected)
                self.assertEqual([run["seconds"] for run in longest],
                                 [(end - start) // SECOND for start, end, _, _ in expected])
                self.assertEqual((run_count, matched), (expected_count, expected_matched))

    def test_open_edges_and_floor_seconds(self):
        segments = [(S, S + 1500 * MS, True), (S + 1500 * MS, S + 3 * SECOND, False),
                    (S + 3 * SECOND, S + 4 * SECOND, True), (S + 4 * SECOND, S + 5 * SECOND, None),
                    (S + 5 * SECOND, S + 6 * SECOND, False), (S + 6 * SECOND, S + 9 * SECOND, True),
                    (S + 9 * SECOND, S + 10 * SECOND, False)]
        longest, run_count, matched = service.reduce_runs(segments, 5)
        self.assertEqual([(run["seconds"], run["open_at_start"], run["open_at_end"]) for run in longest],
                         [(3, False, False), (1, True, False), (1, False, True)])
        self.assertEqual((run_count, matched), (3, 5_500_000))
        # Ordered by exact length (1.5 s before 1 s); seconds floor.
        self.assertEqual(longest[1]["end"], "2026-08-01T00:00:01.500000Z")

    def test_matcher_compares_plain_decimals_strictly(self):
        below = service.matcher(history_request(match={"below": 10}))
        self.assertEqual([below(value) for value in ("9.5", "10", "-1e2", "nan", "inf", "0x5", "1_0", " 9",
                                                     "unavailable", 9, 10.0, True)],
                         [True, False, True, False, False, False, False, False, False, True, False, False])
        above = service.matcher(history_request(match={"above": 10}))
        self.assertEqual([above(value) for value in ("10.01", "10", "+11", "1e400")], [True, False, True, False])
        states = service.matcher(history_request(match={"states": ["on", "unknown"]}))
        self.assertEqual([states(value) for value in ("on", "unknown", "On", "off")], [True, True, False, False])


class HistoryOracle(Base):
    def fill(self, generator, start, end, *, before=True, states=("on", "off", "idle", "unavailable")):
        """Whole-second rows; consecutive rows always differ, so collapsing never hides one."""

        t = start - generator.randint(1, 3) * HOUR if before else start + generator.randint(0, 3) * HOUR
        last = None
        while t < end:
            state = generator.choice([state for state in states if state != last])
            self.history.add(t, state)
            last = state
            t += generator.choice((SECOND, 30 * SECOND, 17 * 60 * SECOND, 5 * HOUR, 2 * DAY + 7 * SECOND))
        return self.history.rows

    def assert_oracle(self, reply, req, states, *, budget=False):
        expected = oracle_history(self.history.rows, req.start_us, req.end_us, set(states))
        runs = as_runs(reply)
        if budget:
            # A lower bound: every run lies inside a true run, and the scan
            # stops at coverage.to.
            to = us(reply["coverage"]["to"].rstrip("Z"))
            for start, end, open_start, open_end in runs:
                self.assertTrue(any(a <= start and end <= b for a, b, _, _ in expected["runs"]))
                self.assertEqual(open_end, end == to)
            return
        self.assertEqual(runs, sorted(expected["runs"], key=lambda run: (-(run[1] - run[0]), run[0]))[:req.top])
        self.assertEqual(reply["run_count"], len(expected["runs"]))
        self.assertEqual(reply["matched_seconds"], expected["matched"] // SECOND)
        self.assertEqual(reply["coverage"]["from"], iso(expected["cover"]))
        self.assertEqual(reply["coverage"]["to"], iso(req.end_us))
        self.assertEqual(reply["coverage"]["seconds"], (req.end_us - expected["cover"]) // SECOND)
        self.assertEqual(reply["coverage"]["rows"],
                         int(any(ts < req.start_us for ts, _ in self.history.rows))
                         + sum(1 for ts, _ in self.history.rows if req.start_us <= ts < req.end_us))


class HistoryTests(HistoryOracle):
    async def test_history_runs_match_an_unsliced_oracle_with_and_without_halving(self):
        for trial in range(24):
            seed = 5_470_000 + trial
            generator = random.Random(seed)
            self.history.rows, self.client.calls = [], []
            before = trial % 3 != 0
            self.fill(generator, S, S + 20 * DAY, before=before)
            self.client.refuse = (lambda span: span > 2 * DAY + MS) if trial % 2 else None
            states = generator.choice((["on"], ["on", "idle"], ["unavailable"]))
            req = history_request(S, S + 20 * DAY, match={"states": states}, top=20)
            with self.subTest(seed=seed, trial=trial):
                reply = await self.read(req)
                self.assert_oracle(reply, req, states)
                reasons = [reason["reason"] for reason in reply["partial_reasons"]]
                late = self.history.rows[0][0] > S
                self.assertEqual(reasons, ["no_history_before"] if late else [])
                self.assertEqual(reply["bounds"]["core_reads"], len(self.client.calls))
                self.assertTrue(all(self.client.single_read))

    async def test_numeric_threshold_over_history_states(self):
        for offset, state in ((0, "4.5"), (HOUR, "12"), (2 * HOUR, "unavailable"), (3 * HOUR, "3"),
                              (4 * HOUR, "11.0")):
            self.history.add(S - HOUR + offset, state)
        # The row at S ("12") is in force from S; "unavailable" is not a number.
        reply = await self.read(history_request(S, S + 4 * HOUR, match={"below": 10}))
        self.assertEqual(as_runs(reply), [(S + 2 * HOUR, S + 3 * HOUR, False, False)])
        reply = await self.read(history_request(S, S + 4 * HOUR, match={"above": 10}))
        self.assertEqual(as_runs(reply), [(S, S + HOUR, True, False), (S + 3 * HOUR, S + 4 * HOUR, False, True)])

    async def test_slices_are_seven_days_with_a_one_millisecond_overlap(self):
        self.history.add(S - HOUR, "on")
        await self.read(history_request(S, S + 20 * DAY))
        overlap = native_overlap()
        self.assertEqual(self.client.calls, [(S, S + 1), (S - overlap, S + 7 * DAY),
                                             (S + 7 * DAY - overlap, S + 14 * DAY),
                                             (S + 14 * DAY - overlap, S + 20 * DAY)])

    async def test_rows_at_and_just_before_a_seam_are_each_seen_once(self):
        seam = S + 7 * DAY
        overlap = native_overlap()
        self.history.add(S - HOUR, "off")
        self.history.add(seam - overlap, "on")      # exactly at the second request's start
        self.history.add(seam - overlap // 2, "off")  # inside the overlap
        self.history.add(seam, "on")                # exactly at the seam
        self.history.add(seam + HOUR, "off")
        req = history_request(S, S + 10 * DAY)
        reply = await self.read(req)
        self.assert_oracle(reply, req, ["on"])
        self.assertEqual(as_runs(reply), [(seam, seam + HOUR, False, False),
                                          (seam - overlap, seam - overlap // 2, False, False)])
        self.assertEqual(reply["coverage"]["rows"], 5)

    async def test_a_seam_row_never_extends_the_previous_state(self):
        seam = S + 7 * DAY
        self.history.add(S - HOUR, "on")
        self.history.add(seam - native_overlap(), "off")
        reply = await self.read(history_request(S, S + 10 * DAY))
        self.assertEqual(as_runs(reply), [(S, seam - native_overlap(), True, False)])

    async def test_an_unaligned_start_slices_from_start_and_matches_the_unsliced_oracle(self):
        # Slices step 7 days of UTC time from the requested start, never
        # from a day boundary. Two starts: an odd minute and millisecond, and
        # one given with a Chicago CDT offset 0.75 s before the 2026-11-01
        # change to CST (07:00Z), ending on a CST offset. Rows sit on and
        # around every seam.
        overlap = native_overlap()
        windows = (
            (arg(S + 13 * 60 * SECOND + 7 * SECOND + 123 * MS), arg(S + 19 * DAY + 5 * HOUR + 41 * MS)),
            ("2026-11-01T01:59:59.250-05:00", "2026-11-20T08:17:00.500-06:00"),
        )
        for window, (start_text, end_text) in enumerate(windows):
            req = c.validate_arguments({"entity_id": ENTITY, "start": start_text, "end": end_text,
                                        "match": {"states": ["on"]}, "top": 20}, now_ms=NOW_MS)
            seams = [req.start_us + 7 * DAY, req.start_us + 14 * DAY]
            for trial in range(6):
                seed = 5_471_000 + 100 * window + trial
                generator = random.Random(seed)
                self.history.rows, self.client.calls = [], []
                self.fill(generator, req.start_us, req.end_us, before=trial % 3 != 0)
                # Each seam gets its own subset of edge rows; a seam with none
                # in (low - 1 ms, low] takes the previous slice's state.
                for seam in seams:
                    for ts in (seam - overlap, seam - overlap // 2, seam, seam + MS):
                        if generator.random() < 0.5:
                            self.history.add(ts, "on")
                # Consecutive rows always differ, so Core's collapsing hides none.
                rows, last = [], None
                for ts, state in sorted(self.history.rows):
                    if state == last:
                        state = generator.choice([other for other in ("on", "off", "idle") if other != last])
                    rows.append((ts, state))
                    last = state
                self.history.rows[:] = rows
                self.client.refuse = (lambda span: span > 2 * DAY + MS) if trial % 2 else None
                with self.subTest(seed=seed, start=start_text, trial=trial):
                    reply = await self.read(req)
                    # The same runs, run count, matched time and row count as
                    # the oracle that never slices: no gap and no double count.
                    self.assert_oracle(reply, req, ["on"])
                    # The accepted reads tile [start, end) end to end (a
                    # refused read is retried, halved, from the same low).
                    # Each is read from low - 1 ms, or the latest microsecond
                    # before it with no row of the previous slice.
                    refuse = self.client.refuse or (lambda span: False)
                    read = [(low, high) for low, high in self.slices() if not refuse(high - low)]
                    lows = [req.start_us] + [high for _, high in read[:-1]]
                    self.assertEqual(read[-1][1], req.end_us)
                    self.assertEqual(read[0][0], req.start_us - overlap)
                    stamped = {ts for ts, _ in rows}
                    for (begin, _), low in zip(read[1:], lows[1:]):
                        self.assertIn(low - overlap - begin, (0, 1))
                        self.assertNotIn(begin, stamped)
                    if not trial % 2:
                        self.assertEqual(lows, [req.start_us] + seams)
        self.assertEqual(req.start_us, us("2026-11-01T06:59:59.250"))

    async def test_a_row_at_the_seam_request_start_is_never_hidden(self):
        # A row stamped exactly at low - 1 ms that differs from the state
        # before it: Core would leave it out and collapse the later rows
        # against the older state, losing (a) a return to that state exactly
        # at low and (b) the first later return to it.
        overlap = native_overlap()
        seam = S + 7 * DAY
        cases = {
            "back at low": [(S - HOUR, "off"), (seam - overlap, "on"), (seam, "off"), (seam + MS, "on")],
            "back later": [(S - HOUR, "off"), (seam - overlap, "on"), (seam + HOUR, "off"), (seam + 2 * HOUR, "on")],
        }
        for label, history in cases.items():
            with self.subTest(label):
                self.history.rows, self.client.calls = [], []
                for ts, state in history:
                    self.history.add(ts, state)
                req = history_request(S, S + 9 * DAY, match={"states": ["on"]}, top=20)
                reply = await self.read(req)
                self.assert_oracle(reply, req, ["on"])
                self.assertEqual([low for low, _ in self.slices()], [S - overlap, seam - overlap - 1])
                self.assertEqual(reply["run_count"], 2)

    async def test_the_seam_request_start_walks_past_consecutive_rows(self):
        # Previous-slice rows at three consecutive microseconds ending at
        # low - 1 ms: the next request starts strictly before all of them,
        # one microsecond per row, not one step and stop.
        overlap = native_overlap()
        seam = S + 7 * DAY
        cluster = [seam - overlap - 2, seam - overlap - 1, seam - overlap]
        history = [(S - HOUR, "off"), *zip(cluster, ("on", "off", "on")),
                   (seam + HOUR, "off"), (seam + 2 * HOUR, "on")]
        for ts, state in history:
            self.history.add(ts, state)
        req = history_request(S, S + 9 * DAY, match={"states": ["on"]}, top=20)
        reply = await self.read(req)
        self.assert_oracle(reply, req, ["on"])
        starts = [low for low, _ in self.slices()]
        self.assertEqual(starts, [S - overlap, seam - overlap - 3])
        self.assertLess(starts[1], min(cluster))

    async def test_a_row_at_the_window_request_start_is_seen(self):
        # Formerly the disclosed residual (HAMCP-576): the first slice has no
        # previous slice, so Core hid a row stamped exactly at start - 1 ms
        # and collapsed the return to the older state. The detector read
        # disagrees with that first slice, which is read again 1 us earlier.
        overlap = native_overlap()
        for ts, state in ((S - HOUR, "off"), (S - overlap, "on"), (S + HOUR, "off"), (S + 2 * HOUR, "on")):
            self.history.add(ts, state)
        req = history_request(S, S + DAY, match={"states": ["on"]}, top=20)
        reply = await self.read(req)
        self.assertEqual([low for low, _ in self.client.calls], [S, S - overlap, S - overlap - 1])
        self.assert_oracle(reply, req, ["on"])
        self.assertEqual(as_runs(reply), [(S + 2 * HOUR, S + DAY, False, True), (S, S + HOUR, True, False)])
        self.assertEqual((reply["run_count"], reply["matched_seconds"]), (2, 23 * 3600))
        self.assertEqual(reply["partial_reasons"], [])

    async def test_halving_on_the_bare_refusal_stays_halved(self):
        self.history.add(S - HOUR, "on")
        self.client.refuse = lambda span: span > 2 * DAY + MS
        reply = await self.read(history_request(S, S + 7 * DAY))
        self.assertEqual(self.spans(), [7 * DAY, 7 * DAY // 2] + [7 * DAY // 4] * 4)
        self.assertEqual((reply["bounds"]["core_reads"], reply["partial"]), (7, False))
        self.assertEqual(as_runs(reply), [(S, S + 7 * DAY, True, True)])

    async def test_a_one_hour_slice_still_refused_fails_the_call(self):
        self.history.add(S - HOUR, "on")
        self.client.refuse = lambda span: span > 1  # every slice; not the detector read
        error = await self.refused(history_request(S, S + 7 * DAY))
        self.assertEqual((error.reason, error.cause), ("state_runs_unavailable", "core_read_unavailable"))
        sizes, size = [], 7 * DAY
        while True:
            sizes.append(size)
            if size <= HOUR:
                break
            size = max(HOUR, size // 2)
        self.assertEqual(self.spans(), sizes)
        self.assertEqual(sizes[-2:], [HOUR + HOUR * 5 // 16, HOUR])
        self.assertEqual(self.telemetry.audit_context["failure"], "core_read_unavailable")

    async def test_every_other_failure_fails_without_halving(self):
        class Subclass(HomeAssistantUnavailableError):
            pass

        cases = {
            "details": (HomeAssistantUnavailableError(details={"method": "GET"}), "core_read_unavailable"),
            "subclass": (Subclass(), "core_read_unavailable"),
            "timeout": (HomeAssistantTimeoutError(), "core_read_timeout"),
            "api": (HomeAssistantApiError(), "core_read_failed"),
            "other": (RuntimeError("synthetic"), "core_read_unavailable"),
        }
        self.history.add(S - HOUR, "on")
        for label, (exception, cause) in cases.items():
            # Read 0 is the HAMCP-576 detector, read 1 the first slice.
            for index in (0, 1):
                with self.subTest(label, index=index):
                    self.client.calls, self.client.fail = [], {index: exception}
                    error = await self.refused(history_request(S, S + 7 * DAY))
                    self.assertEqual(error.cause, cause)
                    self.assertEqual(len(self.client.calls), index + 1)
        self.client.calls, self.client.fail = [], {}
        with patch.object(self.client, "request", return_value=asyncio.sleep(0, "[[{}]]")):
            error = await self.refused(history_request(S, S + 7 * DAY))
        self.assertEqual(error.cause, "representation_invalid")

    async def test_a_refusal_with_changed_authority_never_halves(self):
        self.history.add(S - HOUR, "on")
        self.client.refuse = lambda span: True

        def bump(index):
            self.core.generation += 1
        self.client.hook = bump
        error = await self.refused(history_request(S, S + 7 * DAY))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(len(self.client.calls), 1)

        self.client.calls, self.core.generation = [], 7

        def lose(index):
            self.authorized = False
        self.client.hook = lose
        error = await self.refused(history_request(S, S + 7 * DAY))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(len(self.client.calls), 1)

        # The same at the first slice's refusal, after a good detector read.
        self.client.calls, self.core.generation, self.authorized = [], 7, True
        self.client.refuse = lambda span: span > 1

        def bump_at_the_slice(index):
            if index == 1:
                self.core.generation += 1
        self.client.hook = bump_at_the_slice
        error = await self.refused(history_request(S, S + 7 * DAY))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(len(self.client.calls), 2)

    async def test_authority_change_after_a_good_slice_fails_closed(self):
        self.history.add(S - HOUR, "on")

        def bump(index):
            if index == 2:  # after the detector read and one good slice
                self.core.generation += 1
        self.client.hook = bump
        error = await self.refused(history_request(S, S + 20 * DAY))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(len(self.client.calls), 3)

    async def test_the_history_slices_service_and_cached_read_are_never_entered(self):
        self.history.add(S - HOUR, "on")
        with patch.object(native.NativeHistoryReader, "read", side_effect=AssertionError("read")), \
                patch.object(history_service.HistorySliceService, "read", side_effect=AssertionError("service")):
            reply = await self.read(history_request(S, S + 20 * DAY))
        self.assertEqual(reply["run_count"], 1)
        tree = ast.parse((PACKAGE / "state_runs/service.py").read_text(encoding="utf-8"))
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertFalse({"HistorySliceService", "HISTORY_SLICES", "read_page"} & names)

    async def test_the_cached_read_keeps_its_own_mapping_of_the_bare_refusal(self):
        self.client.refuse = lambda span: True
        reader = native.NativeHistoryReader(self.client)
        start, end = "2026-08-01T00:00:00.000000+00:00", "2026-08-02T00:00:00.000000+00:00"
        self.assertEqual(await reader.read(ENTITY, start, end, 0, 10), "core_read_unavailable")
        self.assertEqual(await reader.read_slice(ENTITY, start, end), native.SLICE_REFUSED)
        self.assertEqual(await reader.read_slice(ENTITY, "2026-08-01", end), "representation_invalid")
        self.client.refuse = None
        self.authorized = False
        self.assertEqual(await reader.read_slice(ENTITY, start, end), "provider_authority_changed")

    async def test_the_slice_read_checks_its_times_and_the_authority_on_a_refusal(self):
        reader = native.NativeHistoryReader(self.client)
        start, end = "2026-08-01T00:00:00.000000+00:00", "2026-08-02T00:00:00.000000+00:00"
        # Parseable but not the request form: refused before any Core read.
        for times in ((start, "2026-08-02T00:00:00+00:00"), ("2026-08-01T00:00:00+00:00", end)):
            with self.subTest(times=times):
                self.assertEqual(await reader.read_slice(ENTITY, *times), "representation_invalid")
        self.assertEqual(self.client.calls, [])
        # A refusal while the lease is lost is the authority change, not a refusal to halve.
        self.client.refuse = lambda span: True

        def lose(index):
            self.authorized = False
        self.client.hook = lose
        self.assertEqual(await reader.read_slice(ENTITY, start, end), "provider_authority_changed")
        self.assertEqual(len(self.client.calls), 1)

    async def test_a_missing_start_state_is_a_history_gap(self):
        self.history.add(S - HOUR, "on")
        self.history.add(S + 8 * DAY, "off")
        self.history.add(S + 8 * DAY + HOUR, "on")
        self.client.drop_start = {2}  # the second slice, after the detector read
        reply = await self.read(history_request(S, S + 10 * DAY))
        self.assertEqual(as_runs(reply), [(S, S + 7 * DAY, True, True),
                                          (S + 8 * DAY + HOUR, S + 10 * DAY, False, True)])
        self.assertEqual(reply["partial_reasons"], [{"reason": "history_gap", "count": 1}])
        self.assertEqual(reply["coverage"]["seconds"], (10 * DAY - DAY) // SECOND)
        self.assertEqual(reply["completeness"], "partial")

    async def test_no_history_and_late_history(self):
        reply = await self.read(history_request(S, S + DAY))
        self.assertEqual((reply["coverage"]["from"], reply["longest"], reply["partial_reasons"]),
                         (None, [], [{"reason": "no_history_in_window"}]))
        self.history.add(S + HOUR, "on")
        reply = await self.read(history_request(S, S + DAY))
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_history_before", "before": iso(S + HOUR),
                                                     "hint": "see get_recorder_settings"}])
        self.assertEqual(as_runs(reply), [(S + HOUR, S + DAY, True, True)])

    async def test_states_never_leave_the_server(self):
        needle = "synthetic-state-needle-547"
        self.history.add(S - HOUR, needle)
        self.history.add(S + HOUR, "off")
        reply = await self.read(history_request(S, S + DAY, match={"states": [needle]}))
        self.assertEqual(as_runs(reply), [(S, S + HOUR, True, False)])
        self.assertNotIn(needle, json.dumps(reply))
        self.assertEqual(set(reply), {"schema", "entity_id", "window", "source", "statistic", "resolution_seconds",
                                      "unit", "coverage", "longest", "run_count", "matched_seconds", "partial",
                                      "partial_reasons", "completeness", "bounds", "provider", "data_providers",
                                      "fallback"})


class BudgetTests(HistoryOracle):
    async def test_an_out_of_budget_scan_is_a_lower_bound_without_continuation(self):
        generator = random.Random(5471)
        self.fill(generator, S, S + 92 * DAY)
        self.client.refuse = lambda span: span > DAY + MS
        req = history_request(S, S + 92 * DAY, match={"states": ["on", "idle"]}, top=20)
        reply = await self.read(req)
        self.assertEqual(len(self.client.calls), c.MAX_READS)
        self.assertEqual(reply["bounds"], {"core_reads": 24, "read_budget": 24})
        # The HAMCP-576 detector read is one of the 24.
        slice_us = 7 * DAY // 8
        self.assertEqual(self.spans(), [7 * DAY, 7 * DAY // 2, 7 * DAY // 4] + [slice_us] * 20)
        self.assertEqual(reply["coverage"]["to"], iso(S + 20 * slice_us))
        self.assertIn({"reason": "read_budget",
                       "hint": "a lower bound up to coverage.to; narrow the window or use source statistics"},
                      reply["partial_reasons"])
        self.assertEqual(reply["completeness"], "partial")
        self.assert_oracle(reply, req, ["on", "idle"], budget=True)
        rendered = json.dumps(reply)
        for word in ("cursor", "continuation", "next"):
            self.assertNotIn(word, rendered)

    async def test_a_run_at_the_budget_seam_is_open_at_end(self):
        self.history.add(S - HOUR, "on")
        self.client.refuse = lambda span: span > DAY + MS
        reply = await self.read(history_request(S, S + 92 * DAY))
        self.assertEqual(as_runs(reply), [(S, S + 20 * (7 * DAY // 8), True, True)])

    async def test_ninety_two_unrefused_days_fit_the_budget(self):
        self.history.add(S - HOUR, "on")
        reply = await self.read(history_request(S, S + 92 * DAY))
        # 14 slices and the HAMCP-576 detector read.
        self.assertEqual((reply["bounds"]["core_reads"], reply["partial"]), (15, False))


class StatisticsTests(Base):
    def values(self, values: dict[int, float | None]):
        def rows(payload):
            [statistic_id] = payload["statistic_ids"]
            [kind] = payload["types"]
            start, end = statistics_contracts_ms(payload["start_time"]), statistics_contracts_ms(payload["end_time"])
            found = [{"start": point, "end": point + HOUR_MS, kind: value}
                     for point, value in sorted(values.items()) if start <= point < end]
            return {statistic_id: found} if found else {}
        self.stats.rows = rows

    def row_commands(self):
        return [call for call in self.stats.calls if call["type"] == statistics_contracts.ROWS_COMMAND]

    async def test_hourly_runs_with_gaps_and_the_default_statistics(self):
        start = us("2026-11-20T00:00:00") // MS
        self.values({start: 4.0, start + HOUR_MS: 5.0, start + 2 * HOUR_MS: None, start + 3 * HOUR_MS: 6.0,
                     start + 4 * HOUR_MS: 20.0, start + 6 * HOUR_MS: 1.0})
        reply = await self.read(statistics_request(start, start + 8 * HOUR_MS))
        self.assertEqual(self.row_commands()[0]["types"], ["max"])
        self.assertEqual(as_runs(reply), [(start * MS, (start + 2 * HOUR_MS) * MS, True, True),
                                          (start * MS + 3 * HOUR, start * MS + 4 * HOUR, True, False),
                                          (start * MS + 6 * HOUR, start * MS + 7 * HOUR, True, True)])
        self.assertEqual(reply["partial_reasons"], [{"reason": "missing_rows", "count": 3}])
        self.assertEqual((reply["coverage"]["rows"], reply["coverage"]["missing_rows"], reply["coverage"]["seconds"]),
                         (5, 3, 5 * 3600))
        self.assertEqual((reply["unit"], reply["resolution_seconds"], reply["statistic"]), ("°C", 3600, "max"))
        self.assertEqual(reply["bounds"]["core_reads"], 2)
        self.stats.calls = []
        await self.read(statistics_request(start, start + 8 * HOUR_MS, match={"above": 3}))
        self.assertEqual(self.row_commands()[0]["types"], ["min"])

    async def test_a_partial_first_and_last_hour(self):
        start = us("2026-11-20T00:00:00") // MS
        self.values({start: 1.0, start + HOUR_MS: 1.0, start + 2 * HOUR_MS: 1.0})
        reply = await self.read(statistics_request(start + 30 * 60_000, start + 2 * HOUR_MS + 60_000))
        # The grid begins at the first whole hour; the last segment ends at end.
        self.assertEqual(as_runs(reply), [((start + HOUR_MS) * MS, (start + 2 * HOUR_MS + 60_000) * MS, True, True)])
        self.assertEqual(reply["coverage"]["from"], iso((start + HOUR_MS) * MS))

    async def test_a_window_with_no_hour_start_is_partial_and_reads_no_rows(self):
        # R1-001: an empty hourly grid is no answer, never a complete zero.
        start = us("2026-11-20T10:00:00") // MS
        self.values({start: 1.0, start + HOUR_MS: 1.0})
        reply = await self.read(statistics_request(start + 10 * 60_000, start + 40 * 60_000, match={"below": 5}))
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_hour_in_window"}])
        self.assertIn("no_hour_in_window", c.PARTIAL_REASONS)
        self.assertEqual((reply["partial"], reply["completeness"], reply["run_count"]), (True, "partial", 0))
        self.assertEqual((reply["coverage"]["from"], reply["coverage"]["to"], self.row_commands()), (None, None, []))
        # One hour start in the window, its row present: complete.
        self.stats.calls = []
        reply = await self.read(statistics_request(start + 10 * 60_000, start + HOUR_MS + 10 * 60_000,
                                                   match={"below": 5}))
        self.assertEqual((reply["partial_reasons"], reply["completeness"], reply["run_count"]), ([], "complete", 1))

    async def test_unusable_statistics_are_partial_and_read_no_rows(self):
        start = us("2026-11-20T00:00:00") // MS
        reply = await self.read(statistics_request(start, start + HOUR_MS, match={"below": 1}, statistic="mean",
                                                   entity_id=ENERGY))
        self.assertEqual(reply["partial_reasons"], [{"reason": "type_not_available", "statistic": "mean"}])
        self.assertEqual((reply["unit"], self.row_commands()), ("kWh", []))
        self.stats.calls = []
        reply = await self.read(statistics_request(start, start + HOUR_MS, entity_id="sensor.synthetic_absent_547"))
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_statistics_for_id"}])
        self.assertEqual(([call["type"] for call in self.stats.calls], reply["unit"]),
                         ([statistics_contracts.METADATA_COMMAND], None))

    async def test_a_long_window_reads_at_most_four_row_commands(self):
        end = us("2026-11-27T00:00:00") // MS
        reply = await self.read(statistics_request(end - 416 * DAY // MS, end))
        self.assertEqual(len(self.row_commands()), 4)
        self.assertEqual(reply["bounds"]["core_reads"], 5)

    async def test_a_duplicate_or_off_grid_row_fails_closed(self):
        start = us("2026-11-20T00:00:00") // MS
        for rows in ([{"start": start, "end": start + HOUR_MS, "max": 1.0}] * 2,
                     [{"start": start + 60_000, "end": start + HOUR_MS + 60_000, "max": 1.0}]):
            with self.subTest(rows=rows):
                self.stats.rows = lambda payload, rows=rows: {TEMP: rows}
                error = await self.refused(statistics_request(start, start + 2 * HOUR_MS))
                self.assertEqual(error.reason, "state_runs_unavailable")

    async def test_the_service_refuses_a_duplicate_or_off_grid_row_the_reader_passed(self):
        # Defense in depth: the reader already refuses both within a command.
        start = us("2026-11-20T00:00:00") // MS
        for rows in ([(start, start + HOUR_MS, (1.0,))] * 2,
                     [(start + 60_000, start + HOUR_MS + 60_000, (1.0,))]):
            with self.subTest(rows=rows):
                history_reader, statistics_reader = self.readers()

                async def fixed(*_args, rows=rows):
                    return rows
                statistics_reader.rows = fixed
                error = await self.refused(statistics_request(start, start + 2 * HOUR_MS),
                                           readers=(history_reader, statistics_reader))
                self.assertEqual(error.cause, "representation_invalid")

    async def test_statistics_failures_map_to_closed_causes(self):
        start = us("2026-11-20T00:00:00") // MS
        cases = {"timeout": (HomeAssistantTimeoutError(), "core_read_timeout"),
                 "api": (HomeAssistantApiError(), "core_read_failed")}
        for label, (exception, cause) in cases.items():
            with self.subTest(label):
                self.stats.fail = {statistics_contracts.ROWS_COMMAND: exception}
                error = await self.refused(statistics_request(start, start + HOUR_MS))
                self.assertEqual(error.cause, cause)
        self.stats.fail = {}
        self.core.available = False
        self.assertEqual((await self.refused(statistics_request(start, start + HOUR_MS))).reason,
                         "authority_unavailable")


def statistics_contracts_ms(text: str) -> int:
    return us(text.rstrip("Z").replace("+00:00", "")) // MS


class SanitizationTests(StatisticsTests):
    async def test_the_unit_passes_the_shared_sanitizer(self):
        start = us("2026-11-20T00:00:00") // MS
        self.values({start: 1.0})
        self.stats.metadata[TEMP]["display_unit_of_measurement"] = f"unit {SECRET}"
        reply = await self.read(statistics_request(start, start + HOUR_MS))
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn({"reason": "redacted_by_policy"}, reply["partial_reasons"])
        self.stats.metadata[TEMP]["display_unit_of_measurement"] = "u" * (statistics_contracts.MAX_TEXT + 40)
        reply = await self.read(statistics_request(start, start + HOUR_MS))
        self.assertIn({"reason": "truncated_text"}, reply["partial_reasons"])
        self.assertLess(len(reply["unit"]), statistics_contracts.MAX_TEXT + 40)

    async def test_a_failed_unit_sanitization_refuses(self):
        start = us("2026-11-20T00:00:00") // MS
        self.values({start: 1.0})
        failed = service.sanitize_untrusted_data("x")
        failed = dataclasses.replace(failed, failed_closed=True)
        with patch.object(service, "sanitize_untrusted_data", return_value=failed):
            error = await self.refused(statistics_request(start, start + HOUR_MS))
        self.assertEqual(error.cause, "sanitization_failed")

    async def test_a_redaction_in_the_exit_pass_refuses(self):
        entity_id = f"sensor.{ID_SECRET}"
        self.history.entity_id = entity_id
        self.history.add(S - HOUR, "on")
        error = await self.refused(history_request(S, S + DAY, entity_id=entity_id))
        self.assertEqual(error.cause, "sanitization_failed")
        self.assertEqual(self.telemetry.audit_context["failure"], "sanitization_failed")


class AuthorityTests(Base):
    async def test_refusals_before_any_core_read(self):
        req = history_request(S, S + DAY)
        history_reader, statistics_reader = self.readers()

        class Narrow(statistics_native.StatisticsReader):
            requirements = ("core.basic_websocket_read",)

        cases = {
            "no_statistics_reader": (history_reader, None),
            "no_history_reader": (None, statistics_reader),
            "unreviewed_history": (dataclasses.replace(history_reader) if False else
                                   type("Synthetic", (), {"version": "synthetic", "ready": lambda self: True})(),
                                   statistics_reader),
            "unreviewed_statistics": (history_reader, type("Synthetic", (), {
                "version": "synthetic", "requirements": c.CORE_REQUIREMENTS, "ready": lambda self: True})()),
            "get_statistics_requirements": (history_reader, Narrow(self.stats, self.core)),
            "no_core_runtime": (history_reader, service.StateRunsStatisticsReader(self.stats, None)),
            "no_history_client": (native.NativeHistoryReader(None), statistics_reader),
        }
        for label, readers in cases.items():
            with self.subTest(label):
                error = await self.refused(req, readers=readers)
                self.assertEqual(error.reason, "authority_unavailable")
        self.telemetry.caller_id = "anonymous"
        self.assertEqual((await self.refused(req)).reason, "authority_unavailable")
        self.telemetry.caller_id = CALLER
        self.telemetry.core_dispatch_authorizer = None
        self.assertEqual((await self.refused(req)).reason, "authority_unavailable")
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.authorized = False
        self.assertEqual((await self.refused(req)).reason, "authority_unavailable")
        self.authorized, self.core.available = True, False
        self.assertEqual((await self.refused(req)).reason, "authority_unavailable")
        self.assertEqual((self.client.calls, self.stats.calls), ([], []))

    async def test_statistics_source_needs_no_history_reader(self):
        start = us("2026-11-20T00:00:00") // MS
        _, statistics_reader = self.readers()
        reply = await self.read(statistics_request(start, start + HOUR_MS), readers=(None, statistics_reader))
        self.assertEqual(reply["source"], "statistics")

    async def test_the_audit_context_records_the_core_reads(self):
        self.history.add(S - HOUR, "on")
        await self.read(history_request(S, S + 20 * DAY))
        self.assertEqual({key: self.telemetry.audit_context[key] for key in
                          ("provider", "data_providers", "fallback", "operation", "upstream_calls", "failure")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "operation": "get_state_runs", "upstream_calls": 4, "failure": None})
        self.assertEqual((self.telemetry.result_status, self.telemetry.completeness), ("success", "complete"))
        self.client.calls, self.client.fail = [], {2: HomeAssistantTimeoutError()}
        await self.refused(history_request(S, S + 20 * DAY))
        self.assertEqual((self.telemetry.audit_context["upstream_calls"], self.telemetry.audit_context["failure"]),
                         (3, "core_read_timeout"))


class StubHistoryReader:
    """A history reader with no authority checks of its own: the service's rechecks alone must hold.

    ``replies`` are ``read_slice`` results in order; ``current`` lists the
    successive ``current()`` answers (then ``True``).
    """

    version = native.VERSION
    core_reads = 0

    def __init__(self, replies, current):
        self.replies, self.answers, self.calls = list(replies), list(current), 0

    def ready(self):
        return True

    def current(self):
        return self.answers.pop(0) if self.answers else True

    async def read_slice(self, entity_id, start, end):
        self.calls += 1
        return self.replies.pop(0)


# The HAMCP-576 detector read's reply: "on" in force at S, as the slices below have it.
DETECTED = [(S, "on")]


class ServiceRecheckTests(Base):
    """The scan's own lease and route rechecks, around every history read.

    Each read has one recheck before it and one after; the HAMCP-576
    detector read comes first.
    """

    async def scan(self, req, stub):
        _, statistics_reader = self.readers()
        return await self.refused(req, readers=(stub, statistics_reader))

    async def test_a_change_after_the_detector_read_fails_closed(self):
        stub = StubHistoryReader([DETECTED], [True, False])
        error = await self.scan(history_request(S, S + HOUR), stub)
        self.assertEqual((error.cause, stub.calls), ("provider_authority_changed", 1))

    async def test_a_change_after_the_last_read_fails_closed(self):
        stub = StubHistoryReader([DETECTED, [(S - HOUR, "on")]], [True, True, True, False])
        error = await self.scan(history_request(S, S + HOUR), stub)
        self.assertEqual((error.cause, stub.calls), ("provider_authority_changed", 2))

    async def test_a_change_between_slices_sends_no_further_read(self):
        stub = StubHistoryReader([DETECTED, [(S - HOUR, "on")], [(S - HOUR, "on")]], [True, True, True, True, False])
        error = await self.scan(history_request(S, S + 8 * DAY), stub)
        self.assertEqual((error.cause, stub.calls), ("provider_authority_changed", 2))

    async def test_a_change_with_the_refusal_is_not_read_as_too_large(self):
        # A one-hour slice: without the recheck it would fail as unreadable.
        stub = StubHistoryReader([DETECTED, native.SLICE_REFUSED], [True, True, True, False])
        error = await self.scan(history_request(S, S + HOUR), stub)
        self.assertEqual((error.cause, stub.calls), ("provider_authority_changed", 2))

    async def test_an_unchanged_authority_reads_through(self):
        stub = StubHistoryReader([DETECTED, [(S - HOUR, "on")], [(S - HOUR, "on")]], [])
        _, statistics_reader = self.readers()
        reply = await self.read(history_request(S, S + 8 * DAY), readers=(stub, statistics_reader))
        self.assertEqual((reply["run_count"], stub.calls), (1, 3))


class SlotTests(Base):
    def test_one_slot_set_shared_with_get_statistics(self):
        self.assertIs(service.READ_SLOTS, statistics_service.READ_SLOTS)
        self.assertIs(inspect.signature(service.read).parameters["slots"].default, statistics_service.READ_SLOTS)
        self.assertIsNot(service.READ_SLOTS, getattr(history_service.HISTORY_SLICES.service, "slots", None))

    async def test_busy_slots_refuse_as_read_busy_before_any_read(self):
        slots = ReadSlots(per_caller=1, queued_per_caller=0, global_reads=1, wait_seconds=0.05)
        async with slots.hold(CALLER):
            error = await self.refused(history_request(S, S + DAY), slots=slots)
        self.assertEqual((error.reason, error.code, error.details["scope"]),
                         ("read_in_progress", ErrorCode.READ_BUSY, "caller"))
        async with slots.hold("synthetic_other_caller"):
            error = await self.refused(history_request(S, S + DAY), slots=slots)
        self.assertEqual(error.details["scope"], "global")
        self.assertEqual(self.client.calls, [])

    async def test_a_get_statistics_read_holds_the_shared_slot(self):
        slots = ReadSlots(per_caller=1, queued_per_caller=0, global_reads=1, wait_seconds=0.05)
        with patch.object(statistics_service, "READ_SLOTS", slots):
            async with statistics_service.READ_SLOTS.hold(CALLER):
                error = await self.refused(history_request(S, S + DAY), slots=slots)
        self.assertEqual(error.reason, "read_in_progress")

    async def test_lease_lost_while_waiting_refuses_before_any_read(self):
        slots = ReadSlots(per_caller=1, queued_per_caller=1, global_reads=1, wait_seconds=1)
        holder = slots.hold(CALLER)
        await holder.__aenter__()
        task = asyncio.create_task(self.read(history_request(S, S + DAY), slots=slots))
        await asyncio.sleep(0.01)
        self.authorized = False
        await holder.__aexit__(None, None, None)
        with self.assertRaises(c.StateRunsError) as caught:
            await task
        self.assertEqual(caught.exception.reason, "authority_unavailable")
        self.assertEqual((self.client.calls, self.core.route_calls), ([], []))


class ToolTests(Base):
    async def asyncSetUp(self):
        runtime = patch.object(tool_module, "make_readers", side_effect=lambda: self.readers())
        runtime.start()
        self.addCleanup(runtime.stop)
        clock = patch.object(c.time, "time", return_value=NOW_MS / 1000)
        clock.start()
        self.addCleanup(clock.stop)
        self.history.add(S - HOUR, "on")
        self.history.add(S + HOUR, "off")

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.call(entity_id=ENTITY, start=arg(S), end=arg(S + DAY), match={"states": ["on"]})
        self.assertEqual(response["data"]["longest"][0]["seconds"], 3600)
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(self.telemetry.result_status, "success")

    async def test_partial_result_warns(self):
        response = await self.call(entity_id=ENTITY, start=arg(S - 2 * HOUR), end=arg(S + DAY),
                                   match={"states": ["on"]})
        self.assertEqual(response["metadata"]["completeness"], "partial")
        self.assertEqual(response["warnings"], [tool_module._PARTIAL])
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "synthetic-argument-needle"
        base = {"entity_id": ENTITY, "start": arg(S), "end": arg(S + DAY), "match": {"states": ["on"]}}
        for arguments in ({**base, "entity_id": needle}, {**base, needle: 1}, {**base, "start": needle},
                          {**base, "match": {needle: 1}}, {**base, "match": {"states": [needle], "below": 1}},
                          {**base, "top": needle}, {**base, "source": needle}, {"entity_id": ENTITY}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual(response["details"]["reason"], "invalid_arguments")
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.client.calls, [])

    async def test_argument_refusal_is_the_closed_state_runs_reply(self):
        # HAMCP-589 twin of get_history_slices: the boundary refusal is exactly the closed StateRunsError
        # reply, reflects nothing and reaches no reader.
        needle = "not-a-time"
        base = {"entity_id": ENTITY, "start": arg(S), "end": arg(S + DAY), "match": {"states": ["on"]}}
        with patch.object(tool_module, "make_readers", side_effect=AssertionError("dispatched past the boundary")):
            for parameter in ("start", "end"):
                arguments = {**base, parameter: needle}
                with self.subTest(parameter=parameter):
                    response = await self.call(**arguments)
                    self.assertEqual({key: response.get(key) for key in
                                      ("success", "operation", "error", "error_code", "details", "metadata")},
                                     {"success": False, "operation": "get_state_runs", "error": "StateRunsError",
                                      "error_code": ErrorCode.INVALID_REQUEST.value,
                                      # HAMCP-707: the closed parameter name, never the value.
                                      "details": {"reason": "invalid_arguments", "fallback_occurred": False,
                                                  "parameter": parameter},
                                      "metadata": {"provider": "none", "fallback_occurred": False}})
                    text = json.dumps(response)
                    for leaked in (needle, "ValueError", "GovernanceError"):
                        self.assertNotIn(leaked, text)
        self.assertEqual((self.client.calls, self.core.route_calls), ([], []))

    async def test_null_arguments_count_as_absent(self):
        response = await self.call(entity_id=ENTITY, start=arg(S), end=arg(S + DAY),
                                   match={"states": ["on"], "below": None}, source=None, statistic=None, top=None)
        self.assertNotIn("error_code", response)
        self.assertEqual((response["data"]["source"], len(response["data"]["longest"])), ("history", 1))

    async def test_window_too_large_states_the_ceiling(self):
        response = await self.call(entity_id=ENTITY, start=arg(S), end=arg(S + 93 * DAY), match={"states": ["on"]})
        self.assertEqual((response["error_code"], response["details"]["reason"], response["details"]["max_days"]),
                         (ErrorCode.INVALID_REQUEST.value, "window_too_large", 92))
        self.assertEqual(self.client.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "state_runs_policy_allows_read", return_value=False):
            response = await self.call(entity_id=ENTITY, start=arg(S), end=arg(S + DAY), match={"states": ["on"]})
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.client.calls, [])

    async def test_make_readers_composes_the_tool_runtime(self):
        self.addCleanup(patch.stopall)
        patch.stopall()
        history_reader, statistics_reader = tool_module.make_readers()
        self.assertIsInstance(history_reader, native.NativeHistoryReader)
        self.assertIs(history_reader.client, tool_module.REST_CLIENT)
        self.assertIsInstance(statistics_reader, service.StateRunsStatisticsReader)
        self.assertIs(statistics_reader.client, tool_module.WEBSOCKET_CLIENT)
        self.assertIs(statistics_reader.core_runtime, tool_module.CORE_READMISSION)
        self.assertEqual(statistics_reader.requirements, c.CORE_REQUIREMENTS)


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_tool()
        self.assertEqual(tool.name, "get_state_runs")
        self.assertFalse(tool.parameters["additionalProperties"])
        self.assertEqual(set(tool.parameters["properties"]),
                         {"entity_id", "start", "end", "match", "source", "statistic", "top"})
        self.assertEqual(set(tool.parameters["required"]), {"entity_id", "start", "end", "match"})
        match = json.dumps(tool.parameters)
        self.assertIn('"additionalProperties": false', match)
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        for phrase in ("Read-only", "92 days", "416 days", "24 times", "no_history_before", "Never returns"):
            self.assertIn(phrase, tool.description)

    def test_registered_routed_and_cataloged(self):
        self.assertIn("get_state_runs", tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY["get_state_runs"], routing.ProviderCapability.HISTORY_SLICES)
        self.assertTrue(routing.state_runs_policy_allows_read())
        policy = routing.ANALYTICAL_PROVIDER_POLICIES["get_state_runs"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("state_runs_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool("get_state_runs")
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"], entry["routing"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "state_runs_read_v1", "engineering_native"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "get_state_runs"]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"]), ("none", "state-runs-v1"))
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["get_state_runs"], c.CORE_REQUIREMENTS)
        self.assertEqual(service.StateRunsStatisticsReader.requirements, c.CORE_REQUIREMENTS)
        # get_statistics keeps its own requirement.
        self.assertEqual(statistics_native.StatisticsReader.requirements, statistics_contracts.CORE_REQUIREMENTS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool("get_state_runs")
        self.assertEqual((allowed.capability, allowed.route, allowed.preferred_provider,
                          allowed.fallback_providers, allowed.explicit_direct_fallback_allowed),
                         (routing.ProviderCapability.HISTORY_SLICES, routing.CapabilityRoute.ENGINEERING_NATIVE,
                          "engineering", (), False))
        other_capability = next(capability for capability in routing.ProviderCapability
                                if capability != routing.ProviderCapability.HISTORY_SLICES)
        weakened = {
            "other_capability": {"capability": other_capability},
            "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
            "direct_route": {"route": routing.CapabilityRoute.DIRECT_HA_REQUIRED},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "no_provider": {"preferred_provider": None},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        for label, change in weakened.items():
            decision = dataclasses.replace(allowed, **change)
            with self.subTest(label), patch.object(routing, "routing_for_tool", return_value=decision) as routed:
                self.assertFalse(routing.state_runs_policy_allows_read())
                routed.assert_called_once_with("get_state_runs")

    def test_every_bare_refusal_in_the_single_read_transport_has_no_details(self):
        # The halving contract: read_slice treats a bare refusal as "too
        # large to read whole"; single_read raises only bare ones.
        tree = ast.parse((PACKAGE / "clients/single_read.py").read_text(encoding="utf-8"))
        raises = [node.exc for node in ast.walk(tree) if isinstance(node, ast.Raise)]
        refusals = [node for node in raises if isinstance(node, ast.Call)
                    and getattr(node.func, "id", None) == "HomeAssistantUnavailableError"]
        self.assertEqual(len(refusals), 4)
        self.assertTrue(all(not node.args and not node.keywords for node in refusals))
        self.assertEqual(len(raises), len(refusals))


class OversizeLoopbackTests(unittest.IsolatedAsyncioTestCase):
    """The real REST client: an oversize body is the bare refusal, so slices halve."""

    async def asyncSetUp(self):
        self.recorder = Recorder(entity_id=ENTITY)
        self.recorder.add(S - HOUR, "on")
        self.recorder.add(S + 3 * DAY, "off")
        self.recorder.add(S + 4 * DAY, "on")
        self.requests: list[tuple[int, int]] = []
        self.mode = "oversize_long"

        async def handler(request):
            start, end = parse_us(request.match_info["start"]), parse_us(request.query["end_time"])
            self.requests.append((start, end))
            if self.mode == "redirect" or (self.mode == "redirect_slices" and end - start > 1):
                raise web.HTTPFound("/redirected")
            if self.mode == "oversize_long" and end - start > 2 * DAY + MS:
                return web.Response(body=b" " * (MAX_READ_BYTES + 1), content_type="application/json")
            return web.json_response(self.recorder.period_body(request.query["filter_entity_id"], start, end))

        app = web.Application()
        app.router.add_route("GET", "/api/history/period/{start}", handler)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.settings = settings(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}")

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def read(self, req):
        core = SyntheticCore()
        telemetry, token = begin_request()
        try:
            telemetry.caller_id = CALLER
            telemetry.core_dispatch_authorizer = lambda: True
            return await service.read(
                req, history_reader=native.reader_factory(self.settings)(),
                statistics_reader=service.StateRunsStatisticsReader(SyntheticRecorder(), core),
                slots=ReadSlots())
        finally:
            end_request(token)

    def slice_spans(self):
        # The first request is the HAMCP-576 detector read of [S, S + 1 us).
        self.assertEqual(self.requests[0], (S, S + 1))
        return [end - start - native_overlap() for start, end in self.requests[1:]]

    async def test_an_oversize_body_halves_the_slice_end_to_end(self):
        reply = await self.read(history_request(S, S + 7 * DAY))
        self.assertEqual(self.slice_spans(), [7 * DAY, 7 * DAY // 2] + [7 * DAY // 4] * 4)
        self.assertEqual(as_runs(reply), [(S, S + 3 * DAY, True, False), (S + 4 * DAY, S + 7 * DAY, False, True)])
        self.assertEqual(reply["bounds"]["core_reads"], 7)

    async def test_a_redirect_is_the_bare_refusal_too_and_is_never_followed(self):
        self.mode = "redirect_slices"
        with self.assertRaises(c.StateRunsError) as caught:
            await self.read(history_request(S, S + 2 * HOUR))
        self.assertEqual(caught.exception.cause, "core_read_unavailable")
        # 2 hours, then 1 hour, then the call fails; /redirected is never asked.
        self.assertEqual(self.slice_spans(), [2 * HOUR, HOUR])

    async def test_a_redirected_detector_read_fails_without_a_slice_read(self):
        self.mode = "redirect"
        with self.assertRaises(c.StateRunsError) as caught:
            await self.read(history_request(S, S + 2 * HOUR))
        self.assertEqual(caught.exception.cause, "core_read_unavailable")
        self.assertEqual(self.requests, [(S, S + 1)])


if __name__ == "__main__":
    unittest.main()
