"""HAMCP-547: native recorder statistics read (``get_statistics``).

Release 2.12.0 decision sheet item E1 (Josh, 2026-11-28, as relayed by the
architect): a read of the recorder's statistics beside the delegated
``ha_get_history``. Six periods, at most 8 ids, a 10,000-row ceiling, pages of
at most 1,000 rows with the PC-1 cursor; without ids, the statistic id
inventory. The synthetic recorder below models the Home Assistant Core
2026.11.3 WebSocket replies (``components/recorder/websocket_api.py`` and
``statistics.py``); a time zone is modeled only as the offset of local day
boundaries. Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import dataclasses
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import capabilities, paging  # noqa: E402
from ha_mcp_engineering.clients.single_read import MAX_READ_BYTES, SINGLE_READ  # noqa: E402
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.history_slices import contracts as history_contracts  # noqa: E402
from ha_mcp_engineering.history_slices.service import ReadSlots  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.statistics_read import contracts as c  # noqa: E402
from ha_mcp_engineering.statistics_read import native, service  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402
from ha_mcp_engineering.tools import statistics_read as tool_module  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
HOUR, DAY = c.HOUR_MS, c.DAY_MS
NOW_MS = 1_795_780_800_000  # 2026-11-27T12:00:00Z
SECRET = "synthetic-known-secret-547-token"
ID_SECRET = "synthetic_id_secret_547"
BUDGET = 60_000 - paging.ENVELOPE_RESERVE_CHARS

TEMP = "sensor.synthetic_temperature_547"
ENERGY = "sensor.synthetic_energy_547"
WIND = "sensor.synthetic_wind_direction_547"
MISSING = "binary_sensor.synthetic_missing_547"
EXTERNAL = "synthetic_import:energy_547"


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def meta(statistic_id, *, mean_type=1, has_sum=False, unit="°C", name=None, source="recorder",
         unit_class="temperature"):
    # Core 2026.11.3 statistics.py:1147-1165 (``_statistic_by_id_from_metadata``).
    return {"statistic_id": statistic_id, "display_unit_of_measurement": unit,
            "has_mean": mean_type == 1, "mean_type": mean_type, "has_sum": has_sum, "name": name,
            "source": source, "statistics_unit_of_measurement": unit, "unit_class": unit_class}


def value_for(statistic_id: str, start: int, name: str):
    base = (start // HOUR) % 24 + len(statistic_id) % 5
    return {"mean": base + 0.5, "min": float(base), "max": base + 1.0, "sum": base * 10.0,
            "state": base * 2.0, "change": 1.25}[name]


class SyntheticRecorder:
    """The three recorder commands as Core 2026.11.3 answers them.

    ``day_offset`` places HA-local midnight (UTC midnight plus the offset);
    day commands are widened to whole local days and ``end`` is extended to
    the end of the day that holds it (``statistics.py:2134-2178``). 5minute
    and hour rows are selected with ``start >= start_time`` and
    ``< end_time`` (``:1474-1479``).
    """

    def __init__(self):
        self.metadata = {TEMP: meta(TEMP), ENERGY: meta(ENERGY, mean_type=0, has_sum=True, unit="kWh",
                                                        unit_class="energy"),
                         WIND: meta(WIND, mean_type=2, unit="°", unit_class=None)}
        # [first, last) row starts the recorder holds, per id.
        self.held = {statistic_id: (ms("2026-01-01T00:00:00Z"), ms("2026-11-27T00:00:00Z"))
                     for statistic_id in self.metadata}
        self.day_offset = 0
        self.calls: list[dict] = []
        self.fail: dict[str, BaseException] = {}
        self.override: dict[str, object] = {}
        self.hook = None
        self.single_read: list[bool] = []

    async def command(self, payload):
        self.calls.append(copy.deepcopy(payload))
        self.single_read.append(SINGLE_READ.get())
        if self.hook:
            self.hook(payload)
        kind = payload["type"]
        if kind in self.fail:
            raise self.fail[kind]
        if kind in self.override:
            return copy.deepcopy(self.override[kind])
        if kind == c.METADATA_COMMAND:
            return [copy.deepcopy(self.metadata[item]) for item in payload["statistic_ids"]
                    if item in self.metadata]
        if kind == c.INVENTORY_COMMAND:
            return [copy.deepcopy(entry) for entry in self.metadata.values()]
        if kind == c.ROWS_COMMAND:
            return self.rows(payload)
        raise AssertionError(kind)

    def rows(self, payload):
        [statistic_id] = payload["statistic_ids"]
        start, end, period = ms(payload["start_time"]), ms(payload["end_time"]), payload["period"]
        entry = self.metadata.get(statistic_id)
        if entry is None:
            return {}
        have = c.available_types(entry["mean_type"], entry["has_sum"])
        first, last = self.held[statistic_id]
        if period in c.STEP_MS:
            step = c.STEP_MS[period]
            starts = range(-(-max(start, first) // step) * step, min(end, last), step)
            spans = [(point, point + step) for point in starts]
        elif period == "day":
            offset = self.day_offset
            low = (start - offset) // DAY * DAY + offset
            high = (end - offset) // DAY * DAY + offset + DAY
            spans = [(point, point + DAY) for point in range(low, high, DAY) if first <= point < last]
        else:
            raise AssertionError(period)
        rows = [{"start": low, "end": high, **{name: value_for(statistic_id, low, name)
                                                for name in payload["types"] if name in have}}
                for low, high in spans]
        return {statistic_id: rows} if rows else {}


class SyntheticCore:
    def __init__(self):
        self.available = True
        self.generation = 7
        self.current_observation = SimpleNamespace(version="2026.11.3")
        self.route_calls: list[tuple[str, ...]] = []

    def route_status(self, requirements):
        self.route_calls.append(requirements)
        return {"available": self.available, "disposition": "admitted", "reason_codes": [],
                "generation": self.generation}


def request(**arguments):
    return c.validate_arguments(arguments, now_ms=NOW_MS)


def rows_request(**extra):
    arguments = {"statistic_ids": [TEMP], "start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
                 "period": "hour"}
    arguments.update(extra)
    return request(**arguments)


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.recorder = SyntheticRecorder()
        self.core = SyntheticCore()
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.authorized = True
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.codec = CursorCodec(c.NAME)

    def reader(self):
        return native.StatisticsReader(self.recorder, self.core, known_secrets=(SECRET, ID_SECRET))

    async def read(self, req, *, budget=BUDGET, slots=None, reader=None):
        return await service.read(req, reader=reader or self.reader(), codec=self.codec, budget=budget,
                                  slots=slots or ReadSlots())

    async def refused(self, req, **kwargs) -> c.StatisticsReadError:
        with self.assertRaises(c.StatisticsReadError) as caught:
            await self.read(req, **kwargs)
        return caught.exception

    def commands(self):
        return [call["type"] for call in self.recorder.calls]


class ArgumentTests(unittest.TestCase):
    def test_rows_and_inventory_requests(self):
        req = rows_request(types=["max", "mean"])
        self.assertEqual((req.statistic_ids, req.period, req.types, req.types_explicit, req.limit, req.cursor),
                         ((TEMP,), "hour", ("mean", "max"), True, c.DEFAULT_LIMIT, ""))
        self.assertEqual((req.start_ms, req.end_ms), (ms("2026-11-20T00:00:00Z"), ms("2026-11-21T00:00:00Z")))
        self.assertFalse(req.inventory)
        self.assertEqual(rows_request().types, c.TYPES)
        self.assertFalse(rows_request().types_explicit)
        inventory = request(limit=10, cursor=None, start=None)
        self.assertTrue(inventory.inventory)
        self.assertEqual((inventory.limit, inventory.cursor), (10, ""))
        self.assertEqual(request(statistic_ids=[EXTERNAL], start="2026-11-20T00:00:00-05:00",
                                 end="2026-11-20T07:00:00+01:00", period="5minute").start_ms,
                         ms("2026-11-20T05:00:00Z"))

    def test_invalid_arguments_are_refused_with_one_closed_reason(self):
        base = {"statistic_ids": [TEMP], "start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
                "period": "hour"}
        cases = {
            "not_a_dict": None, "unknown_key": {"entity_id": TEMP},
            "limit_zero": {"limit": 0}, "limit_high": {"limit": 1001}, "limit_bool": {"limit": True},
            "limit_text": {"limit": "5"}, "cursor_long": {"cursor": "x" * 2049}, "cursor_int": {"cursor": 5},
            "inventory_with_period": {"period": "hour"}, "inventory_with_types": {"types": ["mean"]},
            "inventory_with_start": {"start": "2026-11-20T00:00:00Z"},
        }
        for label, arguments in cases.items():
            with self.subTest(label), self.assertRaises(c.StatisticsReadError) as caught:
                c.validate_arguments(arguments, now_ms=NOW_MS)
            self.assertEqual(caught.exception.reason, "invalid_arguments")
        rows = {
            "ids_text": {"statistic_ids": TEMP}, "ids_empty": {"statistic_ids": []},
            "ids_nine": {"statistic_ids": [f"sensor.synthetic_{n}" for n in range(9)]},
            "ids_duplicate": {"statistic_ids": [TEMP, TEMP]}, "id_upper": {"statistic_ids": ["sensor.Synthetic"]},
            "id_no_separator": {"statistic_ids": ["sensor_synthetic"]}, "id_long": {"statistic_ids": ["sensor." + "a" * 191]},
            "id_space": {"statistic_ids": ["sensor.synthetic "]}, "id_int": {"statistic_ids": [5]},
            "missing_start": {"start": None}, "missing_end": {"end": None}, "missing_period": {"period": None},
            "period_unknown": {"period": "minute"}, "types_unknown": {"types": ["mean_weight"]},
            "types_empty": {"types": []}, "types_duplicate": {"types": ["mean", "mean"]}, "types_text": {"types": "mean"},
            "start_no_offset": {"start": "2026-11-20T00:00:00"}, "start_date_only": {"start": "2026-11-20"},
            "start_epoch_number": {"start": 1_795_000_000}, "end_before_start": {"end": "2026-11-19T00:00:00Z"},
            "end_equals_start": {"end": "2026-11-20T00:00:00Z"}, "before_1970": {"start": "1969-12-31T00:00:00Z"},
            "end_future": {"end": "2026-11-27T12:02:01Z"}, "units": {"units": {"temperature": "°F"}},
        }
        for label, change in rows.items():
            arguments = {**base, **change}
            with self.subTest(label), self.assertRaises(c.StatisticsReadError) as caught:
                c.validate_arguments(arguments, now_ms=NOW_MS)
            self.assertEqual(caught.exception.reason, "invalid_arguments")
            self.assertEqual(caught.exception.details, {"reason": "invalid_arguments", "fallback_occurred": False})
        # The future skew bound is the incident logs' 120 s.
        self.assertEqual(c.validate_arguments({**base, "end": "2026-11-27T12:02:00Z"}, now_ms=NOW_MS).end_ms,
                         NOW_MS + 120_000)

    def test_row_ceiling_counts_every_id_and_states_its_bound(self):
        eight = [f"sensor.synthetic_{n}" for n in range(8)]
        ok = c.validate_arguments({"statistic_ids": eight, "start": "2026-09-01T00:00:00Z",
                                   "end": "2026-10-23T00:00:00Z", "period": "hour"}, now_ms=NOW_MS)
        self.assertEqual(len(ok.statistic_ids) * c.planned_rows(ok.start_ms, ok.end_ms, "hour"), 9984)
        with self.assertRaises(c.StatisticsReadError) as caught:
            c.validate_arguments({"statistic_ids": eight, "start": "2026-09-01T00:00:00Z",
                                  "end": "2026-10-24T00:00:00Z", "period": "hour"}, now_ms=NOW_MS)
        error = caught.exception
        self.assertEqual((error.code, error.details), (ErrorCode.INVALID_REQUEST, {
            "reason": "window_too_large", "fallback_occurred": False, "row_ceiling": 10_000, "planned_rows": 10_176}))
        # One id: 416 days hourly hold, 417 do not.
        self.assertEqual(c.planned_rows(0, 416 * DAY, "hour"), 9984)
        self.assertGreater(c.planned_rows(0, 417 * DAY, "hour"), c.MAX_ROWS)

    def test_planned_rows_is_an_upper_bound_for_every_period(self):
        self.assertEqual(c.planned_rows(0, HOUR, "hour"), 1)
        self.assertEqual(c.planned_rows(1, HOUR, "hour"), 0)  # no grid point in (0, 1h)
        self.assertEqual(c.planned_rows(1, HOUR + 1, "hour"), 1)
        self.assertEqual(c.planned_rows(0, HOUR, "5minute"), 12)
        # day and longer: one period more than the span holds at the shortest
        # local period (a daylight-saving day is 23 hours).
        self.assertEqual(c.planned_rows(0, DAY, "day"), 3)
        self.assertEqual(c.planned_rows(0, 42 * DAY, "day"), 45)
        self.assertGreaterEqual(c.planned_rows(0, 365 * DAY, "month"), 13)
        self.assertGreaterEqual(c.planned_rows(0, 366 * DAY, "year"), 2)
        self.assertGreaterEqual(c.planned_rows(0, 7 * DAY, "week"), 2)

    def test_chunks_cover_the_window_and_the_command_bound_holds_at_the_ceiling(self):
        for period in c.PERIODS:
            length = c.STEP_MS.get(period) or c.MIN_PERIOD_MS[period]
            for ids in range(1, c.MAX_IDS + 1):
                # The longest window the ceiling admits for this many ids.
                span = length
                while ids * c.planned_rows(0, span * 2, period) <= c.MAX_ROWS:
                    span *= 2
                low, high = span, span * 2
                while low + 1 < high:
                    middle = (low + high) // 2
                    low, high = (middle, high) if ids * c.planned_rows(7, 7 + middle, period) <= c.MAX_ROWS \
                        else (low, middle)
                windows = c.chunks(7, 7 + low, period)
                with self.subTest(period=period, ids=ids):
                    self.assertLessEqual(ids * len(windows), c.MAX_ROW_COMMANDS)
                    self.assertEqual(windows[0][0], 7)
                    self.assertEqual(windows[-1][1], 7 + low)
                    self.assertTrue(all(a[1] == b[0] for a, b in zip(windows, windows[1:])))
                    self.assertTrue(all(c.planned_rows(a, b, period) <= c.MAX_ROWS_PER_COMMAND for a, b in windows))
        self.assertEqual(c.chunks(1, 2, "hour"), [(1, 2)])

    def test_available_types_follow_mean_type_and_has_sum(self):
        self.assertEqual(c.available_types(0, True), ("sum", "state", "change"))
        self.assertEqual(c.available_types(1, False), ("mean", "min", "max"))
        # Circular means (a wind direction) have mean, min and max too.
        self.assertEqual(c.available_types(2, False), ("mean", "min", "max"))
        self.assertEqual(c.available_types(0, False), ())

    def test_format_utc(self):
        self.assertEqual(c.format_utc(ms("2026-11-20T05:00:00Z")), "2026-11-20T05:00:00Z")
        self.assertEqual(c.format_utc(ms("2026-11-20T05:00:00Z") + 7), "2026-11-20T05:00:00.007Z")
        self.assertEqual(c.format_utc(0), "1970-01-01T00:00:00Z")

    def test_closed_error_reasons_and_causes(self):
        self.assertEqual(c.StatisticsReadError("authority_unavailable").code, ErrorCode.PROVIDER_UNAVAILABLE)
        busy = c.StatisticsReadError("read_in_progress", scope="caller")
        self.assertEqual((busy.code, busy.details["scope"]), (ErrorCode.READ_BUSY, "caller"))
        self.assertEqual(c.StatisticsReadError("read_in_progress", scope="synthetic").details["scope"], "global")
        unknown = c.StatisticsReadError("synthetic_unknown_reason", cause="core_read_failed")
        self.assertEqual((unknown.reason, unknown.cause, unknown.code),
                         ("statistics_unavailable", "core_read_unavailable", ErrorCode.ANALYSIS_UNAVAILABLE))
        self.assertEqual(c.StatisticsReadError("statistics_unavailable", cause="synthetic").cause,
                         "core_read_unavailable")
        large = c.StatisticsReadError("statistics_unavailable", cause="core_read_failed", detail="response_too_large")
        self.assertEqual(large.details, {"reason": "statistics_unavailable", "fallback_occurred": False,
                                         "cause": "core_read_failed", "detail": "response_too_large"})
        self.assertNotIn("detail", c.StatisticsReadError("statistics_unavailable", cause="core_read_timeout",
                                                         detail="response_too_large").details)
        self.assertNotIn("detail", c.StatisticsReadError("statistics_unavailable", cause="core_read_failed",
                                                         detail="synthetic").details)


class ReaderTests(Base):
    async def opened(self):
        reader = self.reader()
        reader.open()
        return reader

    async def test_command_payloads_are_the_fixed_read_literals(self):
        reader = await self.opened()
        await reader.metadata((TEMP, MISSING))
        await reader.rows(TEMP, ms("2026-11-20T00:00:00Z"), ms("2026-11-20T00:00:00Z") + 1500, "5minute",
                          ("mean", "max"))
        await reader.inventory()
        self.assertEqual(self.recorder.calls, [
            {"type": "recorder/get_statistics_metadata", "statistic_ids": [TEMP, MISSING]},
            {"type": "recorder/statistics_during_period", "start_time": "2026-11-20T00:00:00Z",
             "end_time": "2026-11-20T00:00:01.500Z", "statistic_ids": [TEMP], "period": "5minute",
             "types": ["mean", "max"]},
            {"type": "recorder/list_statistic_ids"},
        ])
        # Every command is one single read; the scope is reset after it.
        self.assertEqual(self.recorder.single_read, [True, True, True])
        self.assertFalse(SINGLE_READ.get())
        self.assertEqual(reader.core_reads, 3)

    async def test_an_empty_metadata_list_is_never_sent(self):
        # An empty statistic_ids list reads every id's metadata in Core.
        reader = await self.opened()
        for ids in ((), ("Sensor.bad",)):
            with self.subTest(ids=ids), self.assertRaises(c.StatisticsReadError) as caught:
                await reader.metadata(ids)
            self.assertEqual(caught.exception.cause, "representation_invalid")
        self.assertEqual(self.recorder.calls, [])

    async def test_a_command_outside_the_set_is_refused_before_dispatch(self):
        reader = await self.opened()
        for kind in ("recorder/import_statistics", "recorder/clear_statistics", "recorder/update_statistics_metadata",
                     "recorder/adjust_sum_statistics", "call_service", None):
            with self.subTest(kind=kind), self.assertRaises(c.StatisticsReadError):
                await reader._command({"type": kind})
        self.assertEqual(self.recorder.calls, [])

    async def test_metadata_representation_is_strict(self):
        good = meta(TEMP)
        broken = {
            "missing_key": {k: v for k, v in good.items() if k != "has_mean"},
            "extra_key": {**good, "mean_weight": 1},
            "mean_type_bool": {**good, "mean_type": True},
            "mean_type_three": {**good, "mean_type": 3},
            "mean_type_float": {**good, "mean_type": 1.0},
            "has_sum_int": {**good, "has_sum": 1},
            "unit_number": {**good, "display_unit_of_measurement": 5},
            "source_null": {**good, "source": None},
            "unrequested_id": {**good, "statistic_id": ENERGY},
            "bad_id": {**good, "statistic_id": "Sensor.X"},
        }
        for label, entry in broken.items():
            self.recorder.override[c.METADATA_COMMAND] = [entry]
            reader = await self.opened()
            with self.subTest(label), self.assertRaises(c.StatisticsReadError) as caught:
                await reader.metadata((TEMP,))
            self.assertEqual(caught.exception.cause, "representation_invalid")
        for label, reply in {"duplicate": [good, good], "dict": {TEMP: good}, "null": None}.items():
            self.recorder.override[c.METADATA_COMMAND] = reply
            with self.subTest(label), self.assertRaises(c.StatisticsReadError):
                await (await self.opened()).metadata((TEMP,))

    async def test_row_representation_is_strict_and_null_is_legal(self):
        start = ms("2026-11-20T00:00:00Z")
        good = {"start": start, "end": start + HOUR, "mean": 1.5, "max": None}
        parsed = native.parse_rows({TEMP: [good]}, TEMP, start, start + DAY, "hour", ("mean", "max"))
        self.assertEqual(parsed, [(start, start + HOUR, (1.5, None))])
        self.assertEqual(native.parse_rows({}, TEMP, start, start + DAY, "hour", ("mean",)), [])
        broken = {
            "unknown_key": [{**good, "mean_weight": 1.0}],
            "missing_requested_key": [{"start": start, "end": start + HOUR, "mean": 1.5}],
            "float_start": [{**good, "start": float(start)}],
            "bool_end": [{**good, "end": True}],
            "iso_start": [{**good, "start": "2026-11-20T00:00:00Z"}],
            "sub_second_start": [{**good, "start": start + 1, "end": start + 1 + HOUR}],
            "end_not_after_start": [{**good, "end": start}],
            "not_increasing": [good, good],
            "off_grid": [{**good, "start": start + 1000, "end": start + 1000 + HOUR}],
            "wrong_length": [{**good, "end": start + 2 * HOUR}],
            "before_window": [{**good, "start": start - HOUR, "end": start}],
            "at_window_end": [{**good, "start": start + DAY, "end": start + DAY + HOUR}],
            "nan": [{**good, "mean": math.nan}],
            "infinity": [{**good, "mean": math.inf}],
            "text_value": [{**good, "mean": "1.5"}],
            "bool_value": [{**good, "mean": True}],
            "row_list": [[start, start + HOUR, 1.5, None]],
        }
        for label, rows in broken.items():
            with self.subTest(label), self.assertRaises(native.Invalid):
                native.parse_rows({TEMP: rows}, TEMP, start, start + DAY, "hour", ("mean", "max"))
        for label, reply in {"other_id": {ENERGY: [good]}, "list": [good], "rows_dict": {TEMP: good}}.items():
            with self.subTest(label), self.assertRaises(native.Invalid):
                native.parse_rows(reply, TEMP, start, start + DAY, "hour", ("mean", "max"))
        # day and longer: never shorter than the shortest local period.
        day = {"start": start, "end": start + DAY - HOUR, "mean": 1.0}
        self.assertEqual(len(native.parse_rows({TEMP: [day]}, TEMP, start, start + DAY, "day", ("mean",))), 1)
        with self.assertRaises(native.Invalid):
            native.parse_rows({TEMP: [{**day, "end": start + DAY - HOUR - 1000}]}, TEMP, start, start + DAY,
                              "day", ("mean",))
        month = {"start": start, "end": start + 28 * DAY - HOUR, "sum": 1.0}
        self.assertEqual(len(native.parse_rows({TEMP: [month]}, TEMP, start, start + DAY, "month", ("sum",))), 1)

    async def test_transport_failures_map_to_closed_causes(self):
        cases = {
            "timeout": (HomeAssistantTimeoutError(), "core_read_timeout", None),
            "api_error": (HomeAssistantApiError(), "core_read_failed", None),
            "authorization": (AuthorizationError(), "core_read_failed", None),
            "unavailable": (HomeAssistantUnavailableError(), "core_read_unavailable", None),
            "oversize": (aiohttp.WSMessageTypeError("synthetic-frame-needle"), "core_read_failed",
                         "response_too_large"),
            "not_json": (json.JSONDecodeError("synthetic-json-needle", "x", 0), "representation_invalid", None),
            "not_an_object": (AttributeError("synthetic-attr-needle"), "representation_invalid", None),
            "other": (RuntimeError("synthetic-runtime-needle"), "core_read_unavailable", None),
        }
        for label, (error, cause, detail) in cases.items():
            self.recorder.fail[c.INVENTORY_COMMAND] = error
            self.telemetry.error_code = None
            reader = await self.opened()
            with self.subTest(label), self.assertRaises(c.StatisticsReadError) as caught:
                await reader.inventory()
            self.assertEqual((caught.exception.cause, caught.exception.details.get("detail")), (cause, detail))
            self.assertNotIn("needle", json.dumps(caught.exception.details))
            # The transport's error code is restored: the call's error is this tool's.
            self.assertIsNone(self.telemetry.error_code)
            self.assertFalse(SINGLE_READ.get())

    async def test_lease_lost_during_the_command_is_an_authority_change(self):
        def lose(payload):
            self.authorized = False
        self.recorder.hook = lose
        self.recorder.fail[c.INVENTORY_COMMAND] = HomeAssistantUnavailableError()
        reader = await self.opened()
        with self.assertRaises(c.StatisticsReadError) as caught:
            await reader.inventory()
        self.assertEqual(caught.exception.cause, "provider_authority_changed")

    async def test_cancellation_propagates_and_resets_the_scope(self):
        self.recorder.fail[c.INVENTORY_COMMAND] = asyncio.CancelledError()
        reader = await self.opened()
        with self.assertRaises(asyncio.CancelledError):
            await reader.inventory()
        self.assertFalse(SINGLE_READ.get())

    async def test_authority_is_compared_before_and_after_every_command(self):
        changes = {
            "generation": lambda: setattr(self.core, "generation", 8),
            "core_version": lambda: setattr(self.core, "current_observation", SimpleNamespace(version="2026.12.0")),
            "route_unavailable": lambda: setattr(self.core, "available", False),
            "lease_denied": lambda: setattr(self, "authorized", False),
        }
        for label, change in changes.items():
            self.core, self.authorized = SyntheticCore(), True
            self.recorder.hook = lambda payload, change=change: change()
            reader = await self.opened()
            with self.subTest(label, when="after"), self.assertRaises(c.StatisticsReadError) as caught:
                await reader.inventory()
            self.assertEqual(caught.exception.cause, "provider_authority_changed")
            self.recorder.hook = None
            self.core, self.authorized = SyntheticCore(), True
            reader = await self.opened()
            change()
            calls = len(self.recorder.calls)
            with self.subTest(label, when="before"), self.assertRaises(c.StatisticsReadError):
                await reader.inventory()
            self.assertEqual(len(self.recorder.calls), calls)

    async def test_a_command_before_open_is_refused(self):
        with self.assertRaises(c.StatisticsReadError) as caught:
            await self.reader().inventory()
        self.assertEqual(caught.exception.reason, "authority_unavailable")
        self.assertEqual(self.recorder.calls, [])


class OversizeLoopbackTests(unittest.IsolatedAsyncioTestCase):
    """F16: aiohttp 3.14.4 surfaces a frame over the 1 MiB bound as WSMessageTypeError."""

    async def asyncSetUp(self):
        self.mode, self.commands = "oversize", []

        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"type": "auth_required"})
            await ws.receive_json()
            await ws.send_json({"type": "auth_ok"})
            self.commands.append(await ws.receive_json())
            if self.mode == "oversize":
                await ws.send_json({"id": 1, "type": "result", "success": True,
                                    "result": [{"statistic_id": "x" * (MAX_READ_BYTES + 1)}]})
            else:
                await ws.send_json({"id": 1, "type": "result", "success": True, "result": []})
            await ws.close()
            return ws

        app = web.Application()
        app.router.add_get("/api/websocket", handler)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        settings = Settings(ha_url=f"http://127.0.0.1:{port}", ha_token="synthetic-no-real-token",
                            access_secret="synthetic-no-real-secret", port=8100, audit_path="unused-synthetic",
                            rate_limit_per_minute=120, rate_limit_burst=20, destructive_services=frozenset(),
                            ha_timeout_seconds=2.0)
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.core_dispatch_authorizer = lambda: True
        self.reader = native.StatisticsReader(HomeAssistantWebSocketClient(settings), SyntheticCore())
        self.reader.open()

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_an_oversized_reply_fails_closed_as_response_too_large(self):
        self.assertEqual(aiohttp.__version__, "3.14.4")
        with self.assertRaises(c.StatisticsReadError) as caught:
            await asyncio.wait_for(self.reader.inventory(), 5)
        self.assertEqual((caught.exception.cause, caught.exception.details.get("detail")),
                         ("core_read_failed", "response_too_large"))
        self.assertEqual(self.commands, [{"id": 1, "type": "recorder/list_statistic_ids"}])
        self.assertFalse(SINGLE_READ.get())

    async def test_a_bounded_reply_is_read(self):
        self.mode = "small"
        self.assertEqual(await self.reader.inventory(), ([], 0))


class RowsTests(Base):
    async def test_hourly_rows_for_two_ids_with_their_available_columns(self):
        reply = await self.read(rows_request(statistic_ids=[TEMP, ENERGY]))
        self.assertEqual(self.commands(), [c.METADATA_COMMAND, c.ROWS_COMMAND, c.ROWS_COMMAND])
        self.assertEqual(self.recorder.calls[0]["statistic_ids"], [TEMP, ENERGY])
        self.assertEqual([call["types"] for call in self.recorder.calls[1:]],
                         [["mean", "min", "max"], ["sum", "state", "change"]])
        self.assertNotIn("units", json.dumps(self.recorder.calls))
        self.assertEqual(reply["columns"], ["series", "start", "mean", "min", "max", "sum", "state", "change"])
        self.assertEqual([(s["statistic_id"], s["mean_type"], s["has_sum"], s["types"], s["rows"]) for s in reply["series"]],
                         [(TEMP, "arithmetic", False, ["mean", "min", "max"], 24),
                          (ENERGY, "none", True, ["sum", "state", "change"], 24)])
        self.assertEqual(reply["series"][0]["unit"], "°C")
        self.assertEqual(reply["series"][0]["first_start"], "2026-11-20T00:00:00Z")
        self.assertEqual(reply["series"][0]["last_start"], "2026-11-20T23:00:00Z")
        first = reply["rows"][0]
        start = ms("2026-11-20T00:00:00Z")
        self.assertEqual(first, [0, "2026-11-20T00:00:00Z", value_for(TEMP, start, "mean"),
                                 value_for(TEMP, start, "min"), value_for(TEMP, start, "max"), None, None, None])
        self.assertEqual(reply["rows"][24][:2], [1, "2026-11-20T00:00:00Z"])
        self.assertEqual(reply["rows"][24][2:5], [None, None, None])
        self.assertEqual((reply["returned"], reply["total"], reply["has_more"], reply["next_cursor"]), (48, 48, False, None))
        self.assertEqual((reply["partial"], reply["partial_reasons"], reply["completeness"]), (False, [], "complete"))
        self.assertEqual(reply["window"], {"start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
                                           "period": "hour", "end_exclusive": True})
        self.assertEqual(reply["bounds"], {"planned_rows": 48, "row_ceiling": 10_000, "core_commands": 3})
        self.assertEqual((reply["provider"], reply["data_providers"], reply["fallback"]),
                         ("engineering", ["direct_ha_api"], "none"))
        self.assertEqual(self.core.route_calls[0], c.CORE_REQUIREMENTS)

    async def test_circular_mean_reads_mean_min_and_max(self):
        reply = await self.read(rows_request(statistic_ids=[WIND]))
        self.assertEqual(self.recorder.calls[1]["types"], ["mean", "min", "max"])
        self.assertEqual(reply["series"][0]["mean_type"], "circular")
        self.assertEqual(reply["columns"], ["series", "start", "mean", "min", "max"])

    async def test_explicit_types_the_id_lacks_are_partial_per_type(self):
        reply = await self.read(rows_request(statistic_ids=[TEMP, ENERGY], types=["mean", "sum"]))
        self.assertEqual([call.get("types") for call in self.recorder.calls[1:]], [["mean"], ["sum"]])
        self.assertEqual(reply["partial_reasons"], [
            {"reason": "type_not_available", "statistic_id": TEMP, "type": "sum"},
            {"reason": "type_not_available", "statistic_id": ENERGY, "type": "mean"},
        ])
        self.assertEqual((reply["partial"], reply["completeness"]), (True, "partial"))
        self.assertEqual(reply["columns"], ["series", "start", "mean", "sum"])

    async def test_an_id_with_none_of_the_types_sends_no_row_command(self):
        reply = await self.read(rows_request(types=["sum"]))
        self.assertEqual(self.commands(), [c.METADATA_COMMAND])
        self.assertEqual(reply["series"][0]["rows"], 0)
        self.assertEqual(reply["columns"], ["series", "start"])
        self.assertEqual(reply["partial_reasons"], [{"reason": "type_not_available", "statistic_id": TEMP, "type": "sum"}])

    async def test_an_id_without_metadata_is_partial_and_never_read(self):
        reply = await self.read(rows_request(statistic_ids=[MISSING, TEMP]))
        self.assertEqual([call["statistic_ids"] for call in self.recorder.calls], [[MISSING, TEMP], [TEMP]])
        self.assertEqual([s["statistic_id"] for s in reply["series"]], [TEMP])
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_statistics_for_id", "statistic_id": MISSING}])

    async def test_metadata_without_rows_is_no_rows_in_window(self):
        # A sensor with state_class is in Core's metadata before its first
        # compiled row (statistics.py merges recorder platform metadata).
        self.recorder.held[TEMP] = (ms("2026-11-26T00:00:00Z"), ms("2026-11-27T00:00:00Z"))
        reply = await self.read(rows_request())
        self.assertEqual(reply["series"][0]["rows"], 0)
        self.assertIsNone(reply["series"][0]["first_start"])
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_rows_in_window", "statistic_id": TEMP}])

    async def test_rows_starting_after_the_window_start_are_reported(self):
        self.recorder.held[TEMP] = (ms("2026-11-20T05:00:00Z"), ms("2026-11-27T00:00:00Z"))
        reply = await self.read(rows_request())
        self.assertEqual(reply["series"][0]["first_start"], "2026-11-20T05:00:00Z")
        self.assertEqual(reply["partial_reasons"], [{"reason": "rows_start_after_window_start", "statistic_id": TEMP}])

    async def test_day_rows_follow_the_half_open_window(self):
        # The design's worked example: local midnight is 05:00Z. Core returns
        # 43 day rows, the 43rd starting at the requested end; 42 are kept.
        self.recorder.day_offset = 5 * HOUR
        req = request(statistic_ids=[TEMP], start="2026-09-01T00:00:00-05:00", end="2026-10-13T00:00:00-05:00",
                      period="day", types=["mean", "min", "max"])
        direct = self.recorder.rows({"statistic_ids": [TEMP], "start_time": "2026-09-01T05:00:00Z",
                                     "end_time": "2026-10-13T05:00:00Z", "period": "day",
                                     "types": ["mean", "min", "max"]})
        self.assertEqual(len(direct[TEMP]), 43)
        reply = await self.read(req)
        series = reply["series"][0]
        self.assertEqual((series["rows"], series["first_start"], series["last_start"]),
                         (42, "2026-09-01T05:00:00Z", "2026-10-12T05:00:00Z"))
        self.assertEqual(reply["window"]["start"], "2026-09-01T05:00:00Z")
        self.assertFalse(reply["partial"])

    async def test_a_first_day_that_starts_before_the_window_overlaps_it_and_is_kept(self):
        self.recorder.day_offset = 5 * HOUR
        reply = await self.read(request(statistic_ids=[TEMP], start="2026-09-01T00:00:00Z",
                                        end="2026-09-03T00:00:00Z", period="day"))
        self.assertEqual([row[1] for row in reply["rows"]],
                         ["2026-08-31T05:00:00Z", "2026-09-01T05:00:00Z", "2026-09-02T05:00:00Z"])
        self.assertEqual(reply["series"][0]["first_start"], "2026-08-31T05:00:00Z")
        self.assertFalse(reply["partial"])

    async def test_a_long_window_is_split_and_seams_are_deduplicated(self):
        # One id over 9,984 five-minute rows: four commands of at most 2,500.
        req = request(statistic_ids=[TEMP], start="2026-01-02T00:00:00Z", end="2026-02-05T16:00:00Z",
                      period="5minute", limit=1000)
        reply = await self.read(req)
        windows = [(call["start_time"], call["end_time"]) for call in self.recorder.calls[1:]]
        self.assertEqual(len(windows), 4)
        self.assertEqual(windows[0][0], "2026-01-02T00:00:00Z")
        self.assertEqual(windows[-1][1], "2026-02-05T16:00:00Z")
        self.assertEqual([low for low, _ in windows[1:]], [high for _, high in windows[:-1]])
        self.assertEqual(reply["total"], 9_984)
        self.assertEqual(reply["total"], c.planned_rows(req.start_ms, req.end_ms, "5minute"))
        # Day commands are widened to whole days, so neighbours share their
        # seam day; each day is kept once.
        self.recorder.held[TEMP] = (ms("2000-01-01T00:00:00Z"), ms("2026-11-27T00:00:00Z"))
        self.recorder.calls.clear()
        day = await self.read(request(statistic_ids=[TEMP], start="2002-01-01T00:00:00Z",
                                      end="2026-11-02T00:00:00Z", period="day", limit=1000))
        self.assertEqual(len(self.recorder.calls), 1 + 4)
        days = (datetime(2026, 11, 2) - datetime(2002, 1, 1)).days
        self.assertEqual((days, day["total"]), (9_071, 9_071))
        starts, cursor = [], ""
        while True:
            page = await self.read(request(statistic_ids=[TEMP], start="2002-01-01T00:00:00Z",
                                           end="2026-11-02T00:00:00Z", period="day", limit=1000, cursor=cursor))
            starts += [row[1] for row in page["rows"]]
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual((len(starts), len(set(starts))), (9_071, 9_071))
        self.assertEqual(starts, sorted(starts))

    async def test_more_rows_than_planned_fail_closed(self):
        start = ms("2026-11-20T00:00:00Z")
        self.recorder.override[c.ROWS_COMMAND] = {TEMP: [
            {"start": start + n * DAY, "end": start + (n + 1) * DAY, "mean": 1.0, "min": 1.0, "max": 1.0}
            for n in range(-2, 5)]}
        error = await self.refused(request(statistic_ids=[TEMP], start="2026-11-20T00:00:00Z",
                                           end="2026-11-21T00:00:00Z", period="day"))
        self.assertEqual(error.cause, "representation_invalid")

    async def crafted(self, req, windows, replies):
        """Serve ``replies`` (one list of (start, end, values) per window) from the reader."""

        reader = self.reader()
        served = iter(replies)

        async def rows(*_args):
            return next(served)

        with patch.object(c, "chunks", return_value=windows), patch.object(reader, "rows", rows):
            return await self.read(req, reader=reader)

    async def test_a_seam_row_repeats_only_with_the_same_end(self):
        start = ms("2026-11-20T00:00:00Z")
        req = request(statistic_ids=[TEMP], start="2026-11-20T00:00:00Z", end="2026-11-22T00:00:00Z",
                      period="day")
        windows = [(start, start + DAY), (start + DAY, start + 2 * DAY)]
        first = [(start, start + DAY, (1.0, 1.0, 1.0)), (start + DAY, start + 2 * DAY, (2.0, 2.0, 2.0))]
        reply = await self.crafted(req, windows, [first, [(start + DAY, start + 2 * DAY, (2.0, 2.0, 2.0))]])
        self.assertEqual([row[1] for row in reply["rows"]], ["2026-11-20T00:00:00Z", "2026-11-21T00:00:00Z"])
        self.recorder.calls.clear()
        with self.assertRaises(c.StatisticsReadError) as caught:
            await self.crafted(req, windows, [first, [(start + DAY, start + 2 * DAY + HOUR, (2.0, 2.0, 2.0))]])
        self.assertEqual(caught.exception.cause, "representation_invalid")

    async def test_more_kept_rows_than_the_window_plan_fail_closed(self):
        # Each command stays inside its own plan, but together they exceed
        # the whole window's.
        start = ms("2026-11-20T00:00:00Z")
        req = request(statistic_ids=[TEMP], start="2026-11-20T00:00:00Z", end="2026-11-21T00:00:00Z",
                      period="day")
        half = start + DAY // 2
        each = c.planned_rows(start, half, "day")
        self.assertEqual(each, c.planned_rows(half, start + DAY, "day"))
        self.assertGreater(2 * each, c.planned_rows(start, start + DAY, "day"))
        step = DAY // (2 * each)
        replies = [[(low, low + step, (1.0, 1.0, 1.0)) for low in range(begin, begin + each * step, step)]
                   for begin in (start, start + each * step)]
        with self.assertRaises(c.StatisticsReadError) as caught:
            await self.crafted(req, [(start, half), (half, start + DAY)], replies)
        self.assertEqual(caught.exception.cause, "representation_invalid")

    async def test_the_command_bound_is_enforced_before_any_row_command(self):
        with patch.object(c, "chunks", return_value=[(0, 1)] * 9):
            error = await self.refused(rows_request())
        self.assertEqual(error.reason, "window_too_large")
        self.assertEqual(self.commands(), [c.METADATA_COMMAND])

    async def test_a_failed_row_command_fails_the_whole_call(self):
        self.recorder.fail[c.ROWS_COMMAND] = HomeAssistantTimeoutError()
        error = await self.refused(rows_request(statistic_ids=[TEMP, ENERGY]))
        self.assertEqual(error.cause, "core_read_timeout")
        self.assertEqual(self.commands(), [c.METADATA_COMMAND, c.ROWS_COMMAND])

    async def test_cursor_walk_returns_every_row_once(self):
        req = rows_request(statistic_ids=[TEMP, ENERGY], limit=20)
        seen, cursor, pages = [], "", 0
        while True:
            reply = await self.read(dataclasses.replace(req, cursor=cursor))
            seen += [tuple(row[:2]) for row in reply["rows"]]
            pages += 1
            self.assertEqual(len(reply["series"]), 2)
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual((pages, len(seen), len(set(seen))), (3, 48, 48))

    async def test_a_changed_row_set_refuses_the_cursor(self):
        first = await self.read(rows_request(limit=10))
        self.recorder.held[TEMP] = (ms("2026-11-20T03:00:00Z"), ms("2026-11-27T00:00:00Z"))
        with self.assertRaises(GovernanceError) as caught:
            await self.read(rows_request(limit=10, cursor=first["next_cursor"]))
        self.assertEqual(caught.exception.code, ErrorCode.STALE_CURSOR)

    async def test_a_cursor_for_another_query_is_refused_before_any_read(self):
        first = await self.read(rows_request(limit=10))
        self.recorder.calls.clear()
        for other in (rows_request(limit=10, period="5minute", end="2026-11-20T02:00:00Z"),
                      rows_request(limit=10, statistic_ids=[ENERGY]), rows_request(limit=10, types=["mean"]),
                      request(limit=10)):
            with self.subTest(other=other), self.assertRaises(GovernanceError):
                await self.read(dataclasses.replace(other, cursor=first["next_cursor"]))
        with self.assertRaises(GovernanceError):
            await self.read(rows_request(cursor="synthetic-tampered-cursor"))
        self.assertEqual(self.recorder.calls, [])

    async def test_small_budget_pages_by_size_and_too_small_refuses(self):
        reply = await self.read(rows_request(statistic_ids=[TEMP, ENERGY]), budget=3_000)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"), ensure_ascii=False)), 3_000)
        with self.assertRaises(GovernanceError):
            await self.read(rows_request(), budget=500)

    async def test_omitted_ids_from_the_pager_refuse(self):
        real = paging.fill_page

        def fill_page(*args, **kwargs):
            return {**real(*args, **kwargs), "omitted_ids": ["synthetic_omitted"]}

        for req in (rows_request(), request()):
            with self.subTest(inventory=req.inventory), patch.object(service.paging, "fill_page", fill_page):
                with self.assertRaises(GovernanceError) as caught:
                    await self.read(req)
                self.assertEqual(caught.exception.details["reason"], "page_exceeds_response_limit")

    async def test_the_whole_reply_is_checked_against_the_budget(self):
        # A pager that overshoots its share is caught by the final check.
        real = paging.fill_page

        def overshoot(*args, **kwargs):
            return real(*args, **{**kwargs, "budget": kwargs["budget"] + 1_000_000})

        for label, req in {"rows": rows_request(statistic_ids=[TEMP, ENERGY]), "inventory": request()}.items():
            with self.subTest(label):
                full = await self.read(req)
                self.assertFalse(full["has_more"])
                budget = len(json.dumps(full, separators=(",", ":"))) - 1
                paged = await self.read(req, budget=budget)
                self.assertTrue(paged["has_more"])
                with patch.object(service.paging, "fill_page", overshoot):
                    with self.assertRaises(GovernanceError) as caught:
                        await self.read(req, budget=budget)
                self.assertEqual(caught.exception.details["reason"], "page_exceeds_response_limit")


class InventoryTests(Base):
    async def test_inventory_lists_ids_with_their_types(self):
        reply = await self.read(request())
        self.assertEqual(self.recorder.calls, [{"type": c.INVENTORY_COMMAND}])
        self.assertEqual([row["statistic_id"] for row in reply["statistic_ids"]], sorted([TEMP, ENERGY, WIND]))
        energy = next(row for row in reply["statistic_ids"] if row["statistic_id"] == ENERGY)
        self.assertEqual(energy, {"statistic_id": ENERGY, "name": None, "source": "recorder", "unit": "kWh",
                                  "statistics_unit": "kWh", "unit_class": "energy", "mean_type": "none",
                                  "has_sum": True, "types": ["sum", "state", "change"]})
        self.assertEqual((reply["mode"], reply["partial"], reply["completeness"]), ("inventory", False, "complete"))
        self.assertEqual(reply["bounds"], {"core_commands": 1})

    async def test_unusable_ids_are_withheld_and_counted(self):
        self.recorder.metadata["Sensor.Odd"] = meta("Sensor.Odd")
        # An id the sanitizer would change is withheld too, never shown.
        self.recorder.metadata["sensor.x_" + ID_SECRET] = meta("sensor.x_" + ID_SECRET)
        reply = await self.read(request())
        self.assertEqual(len(reply["statistic_ids"]), 3)
        self.assertEqual(reply["partial_reasons"], [{"reason": "inventory_ids_withheld", "count": 2}])
        self.assertNotIn("Odd", json.dumps(reply))
        self.assertNotIn(ID_SECRET, json.dumps(reply))

    async def test_inventory_pages_and_a_changed_set_refuses_the_cursor(self):
        for n in range(30):
            self.recorder.metadata[f"sensor.synthetic_{n:02d}"] = meta(f"sensor.synthetic_{n:02d}")
        first = await self.read(request(limit=20))
        second = await self.read(request(limit=20, cursor=first["next_cursor"]))
        ids = [row["statistic_id"] for row in first["statistic_ids"] + second["statistic_ids"]]
        self.assertEqual((len(ids), len(set(ids)), second["has_more"]), (33, 33, False))
        self.recorder.metadata.pop("sensor.synthetic_00")
        with self.assertRaises(GovernanceError) as caught:
            await self.read(request(limit=20, cursor=first["next_cursor"]))
        self.assertEqual(caught.exception.code, ErrorCode.STALE_CURSOR)

    async def test_invalid_inventory_rows_fail_closed(self):
        for label, reply in {"not_list": {}, "row_text": ["sensor.x"],
                             "extra_key": [{**meta(TEMP), "extra": 1}],
                             "duplicate": [meta(TEMP), meta(TEMP)],
                             "id_number": [{**meta(TEMP), "statistic_id": 5}]}.items():
            self.recorder.override[c.INVENTORY_COMMAND] = reply
            with self.subTest(label):
                error = await self.refused(request())
                self.assertEqual(error.cause, "representation_invalid")


class SanitizationTests(Base):
    async def test_known_secret_in_core_text_is_redacted_and_partial(self):
        self.recorder.metadata[TEMP]["name"] = f"Synthetic {SECRET} name"
        reply = await self.read(rows_request())
        rendered = json.dumps(reply)
        self.assertNotIn(SECRET, rendered)
        self.assertIn({"reason": "redacted_by_policy"}, reply["partial_reasons"])
        inventory = await self.read(request())
        self.assertNotIn(SECRET, json.dumps(inventory))
        self.assertIn({"reason": "redacted_by_policy"}, inventory["partial_reasons"])

    async def test_long_text_is_truncated_and_partial(self):
        self.recorder.metadata[TEMP]["name"] = "n" * 400
        reply = await self.read(rows_request())
        self.assertLess(len(reply["series"][0]["name"]), 400)
        self.assertIn({"reason": "truncated_text"}, reply["partial_reasons"])

    async def test_failed_sanitization_refuses(self):
        failed = SimpleNamespace(failed_closed=True, value=None, redacted_field_count=0,
                                 truncated_field_count=0, redaction_categories=())
        with patch.object(service, "sanitize_untrusted_data", return_value=failed):
            error = await self.refused(rows_request())
        self.assertEqual(error.cause, "sanitization_failed")

    async def test_a_projection_that_loses_a_field_refuses(self):
        real = service.sanitize_untrusted_data

        def drop_source(value, **kwargs):
            result = real(value, **kwargs)
            if type(result.value) is dict and "source" in result.value:
                result = dataclasses.replace(result, value={k: v for k, v in result.value.items() if k != "source"})
            return result

        for req in (rows_request(), request()):
            with self.subTest(inventory=req.inventory), patch.object(service, "sanitize_untrusted_data",
                                                                      drop_source):
                error = await self.refused(req)
            self.assertEqual(error.cause, "sanitization_failed")

    async def test_a_redaction_in_the_exit_pass_refuses(self):
        # The schema name never passes the projection, so only the exit
        # pass can see it.
        reader = native.StatisticsReader(self.recorder, self.core, known_secrets=(c.SCHEMA,))
        for req in (rows_request(), request()):
            with self.subTest(inventory=req.inventory):
                self.recorder.calls.clear()
                error = await self.refused(req, reader=reader)
                self.assertEqual(error.cause, "sanitization_failed")


class AuthorityTests(Base):
    async def test_anonymous_caller_is_refused_before_any_read(self):
        self.telemetry.caller_id = "anonymous"
        error = await self.refused(rows_request())
        self.assertEqual(error.reason, "authority_unavailable")
        self.assertEqual(self.recorder.calls, [])

    async def test_missing_reader_authorizer_or_route_refuses(self):
        cases = {
            "no_client": lambda: native.StatisticsReader(None, self.core),
            "no_runtime": lambda: native.StatisticsReader(self.recorder, None),
            "unreviewed_version": lambda: SimpleNamespace(version="synthetic", ready=lambda: True),
        }
        for label, make in cases.items():
            with self.subTest(label):
                error = await self.refused(rows_request(), reader=make())
                self.assertEqual(error.reason, "authority_unavailable")
        self.telemetry.core_dispatch_authorizer = None
        self.assertEqual((await self.refused(rows_request())).reason, "authority_unavailable")
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.authorized = False
        self.assertEqual((await self.refused(rows_request())).reason, "authority_unavailable")
        self.authorized, self.core.available = True, False
        self.assertEqual((await self.refused(rows_request())).reason, "authority_unavailable")
        self.assertEqual(self.recorder.calls, [])

    async def test_generation_change_between_commands_fails_closed(self):
        def bump(payload):
            if payload["type"] == c.ROWS_COMMAND:
                self.core.generation += 1
        self.recorder.hook = bump
        error = await self.refused(rows_request(statistic_ids=[TEMP, ENERGY]))
        self.assertEqual(error.cause, "provider_authority_changed")
        self.assertEqual(self.commands(), [c.METADATA_COMMAND, c.ROWS_COMMAND])

    async def test_the_audit_context_records_the_core_commands_even_on_failure(self):
        await self.read(rows_request(statistic_ids=[TEMP, ENERGY]))
        self.assertEqual({key: self.telemetry.audit_context[key] for key in
                          ("provider", "data_providers", "fallback", "operation", "upstream_calls", "failure")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "operation": "get_statistics", "upstream_calls": 3, "failure": None})
        self.assertEqual((self.telemetry.result_status, self.telemetry.completeness), ("success", "complete"))
        self.recorder.fail[c.ROWS_COMMAND] = HomeAssistantApiError()
        await self.refused(rows_request())
        self.assertEqual((self.telemetry.audit_context["upstream_calls"], self.telemetry.audit_context["failure"]),
                         (2, "core_read_failed"))


class SlotTests(Base):
    async def test_get_statistics_shares_the_module_read_slots(self):
        self.assertIsInstance(service.READ_SLOTS, ReadSlots)
        history = __import__("ha_mcp_engineering.history_slices.service", fromlist=["HISTORY_SLICES"])
        self.assertIsNot(service.READ_SLOTS, getattr(history.HISTORY_SLICES.service, "slots", None))
        self.assertIsNot(service.READ_SLOTS, history.ReadSlots())
        self.assertEqual((service.READ_SLOTS.per_caller, service.READ_SLOTS.queued_per_caller,
                          service.READ_SLOTS.wait_seconds, service.READ_SLOTS._global.capacity),
                         (history_contracts.READS_PER_CALLER, history_contracts.QUEUED_READS_PER_CALLER,
                          history_contracts.READ_WAIT_SECONDS, history_contracts.READS_GLOBAL))

    async def test_busy_slots_refuse_as_read_busy_before_any_read(self):
        slots = ReadSlots(per_caller=1, queued_per_caller=0, global_reads=1, wait_seconds=0.05)
        async with slots.hold("synthetic_authenticated_caller"):
            error = await self.refused(rows_request(), slots=slots)
        self.assertEqual((error.reason, error.code, error.details["scope"]),
                         ("read_in_progress", ErrorCode.READ_BUSY, "caller"))
        async with slots.hold("synthetic_other_caller"):
            error = await self.refused(rows_request(), slots=slots)
        self.assertEqual(error.details["scope"], "global")
        self.assertEqual(self.recorder.calls, [])

    async def test_lease_lost_while_waiting_refuses_before_any_read(self):
        slots = ReadSlots(per_caller=1, queued_per_caller=1, global_reads=1, wait_seconds=1)
        holder = slots.hold("synthetic_authenticated_caller")
        await holder.__aenter__()
        task = asyncio.create_task(self.read(rows_request(), slots=slots))
        await asyncio.sleep(0.01)
        self.authorized = False
        await holder.__aexit__(None, None, None)
        with self.assertRaises(c.StatisticsReadError) as caught:
            await task
        self.assertEqual(caught.exception.reason, "authority_unavailable")
        self.assertEqual(self.recorder.calls, [])
        # Refused before the reader commits authority (no route lookup).
        self.assertEqual(self.core.route_calls, [])


class ToolTests(Base):
    async def asyncSetUp(self):
        runtime = patch.object(tool_module, "make_reader", side_effect=lambda: self.reader())
        runtime.start()
        self.addCleanup(runtime.stop)
        clock = patch.object(c.time, "time", return_value=NOW_MS / 1000)
        clock.start()
        self.addCleanup(clock.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.call(statistic_ids=[TEMP], start="2026-11-20T00:00:00Z", end="2026-11-21T00:00:00Z",
                                   period="hour")
        self.assertEqual(response["data"]["series"][0]["rows"], 24)
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(self.telemetry.result_status, "success")

    async def test_partial_result_warns(self):
        response = await self.call(statistic_ids=[MISSING], start="2026-11-20T00:00:00Z",
                                   end="2026-11-21T00:00:00Z", period="hour")
        self.assertEqual(response["metadata"]["completeness"], "partial")
        self.assertEqual(response["warnings"], [tool_module._PARTIAL])
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_inventory_through_the_tool(self):
        response = await self.call()
        self.assertEqual(len(response["data"]["statistic_ids"]), 3)

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "synthetic-argument-needle"
        for arguments in ({"statistic_ids": [needle]}, {needle: 1}, {"limit": 0}, {"cursor": needle * 200},
                          {"limit": True}, {"statistic_ids": [TEMP], "start": needle, "end": needle, "period": "hour"},
                          {"period": "hour"}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual(response["details"]["reason"], "invalid_arguments")
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.recorder.calls, [])

    async def test_null_arguments_count_as_absent(self):
        rows = {"statistic_ids": [TEMP], "start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
                "period": "hour"}
        for arguments in ({"limit": None}, {"cursor": None}, {"limit": None, "cursor": None},
                          {**rows, "limit": None, "cursor": None, "types": None}):
            with self.subTest(arguments=arguments):
                rendered = await tool_module.registered_tool().run(arguments)
                self.assertNotIn("input_value", rendered)
                data = json.loads(rendered)["data"]
                self.assertEqual(data["mode"], "rows" if "period" in arguments else "inventory")
        self.assertEqual(data["series"][0]["rows"], 24)

    async def test_window_too_large_states_the_ceiling(self):
        response = await self.call(statistic_ids=[TEMP], start="2025-01-01T00:00:00Z", end="2026-11-01T00:00:00Z",
                                   period="hour")
        self.assertEqual((response["error_code"], response["details"]["reason"], response["details"]["row_ceiling"]),
                         (ErrorCode.INVALID_REQUEST.value, "window_too_large", 10_000))
        self.assertEqual(self.recorder.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "statistics_policy_allows_read", return_value=False):
            response = await self.call()
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.recorder.calls, [])

    async def test_make_reader_composes_the_tool_runtime(self):
        self.addCleanup(patch.stopall)
        patch.stopall()
        reader = tool_module.make_reader()
        self.assertIsInstance(reader, native.StatisticsReader)
        self.assertIs(reader.client, tool_module.WEBSOCKET_CLIENT)
        self.assertIs(reader.core_runtime, tool_module.CORE_READMISSION)


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_tool()
        self.assertEqual(tool.name, "get_statistics")
        self.assertFalse(tool.parameters["additionalProperties"])
        self.assertEqual(set(tool.parameters["properties"]),
                         {"statistic_ids", "start", "end", "period", "types", "limit", "cursor"})
        self.assertEqual(tool.parameters.get("required", []), [])
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        for phrase in ("Read-only", "10,000", "ha_get_history", "end exclusive", "display unit"):
            self.assertIn(phrase, tool.description)

    def test_registered_routed_and_cataloged(self):
        self.assertIn("get_statistics", tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY["get_statistics"], routing.ProviderCapability.HISTORY_SLICES)
        self.assertTrue(routing.statistics_policy_allows_read())
        policy = routing.ANALYTICAL_PROVIDER_POLICIES["get_statistics"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("statistics_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool("get_statistics")
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"], entry["routing"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "statistics_read_v1", "engineering_native"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "get_statistics"]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"]), ("none", "statistics-read-v1"))
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["get_statistics"], c.CORE_REQUIREMENTS)
        # The delegated history read stays.
        self.assertIn("ha_get_history", json.dumps(capabilities.CAPABILITY_PROVIDER_MATRIX))

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool("get_statistics")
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
                self.assertFalse(routing.statistics_policy_allows_read())
                routed.assert_called_once_with("get_statistics")

    def test_only_the_three_read_commands_exist_in_the_package(self):
        # Every string literal that names a WebSocket command type.
        found = set()
        for path in (PACKAGE / "statistics_read").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found |= {node.value for node in ast.walk(tree)
                      if isinstance(node, ast.Constant) and isinstance(node.value, str)
                      and node.value.startswith("recorder/")}
        self.assertEqual(found, set(c.COMMANDS))
        self.assertEqual(c.COMMANDS, ("recorder/get_statistics_metadata", "recorder/statistics_during_period",
                                      "recorder/list_statistic_ids"))

    def test_no_statistics_write_command_exists_in_the_runtime_tree(self):
        # Class check over every runtime module: the only statistics command
        # literals are the three reads, and no recorder write is named at all.
        writes = ("import_statistics", "clear_statistics", "adjust_sum_statistics",
                  "update_statistics_metadata", "change_statistics_unit", "update_statistics_issues",
                  "validate_statistics")
        statistics_commands, write_names = set(), set()
        for path in PACKAGE.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value.startswith("recorder/") and "statistic" in node.value:
                        statistics_commands.add(node.value)
                    write_names |= {(path.name, name) for name in writes if name in node.value}
        self.assertEqual(statistics_commands, set(c.COMMANDS))
        self.assertEqual(write_names, set())

    def test_no_write_batch_or_delegated_reachability(self):
        forbidden = {"call_service", "command_batch", "request", "batch", "execute", "dispatch", "call_tool"}
        for path in (*(PACKAGE / "statistics_read").glob("*.py"), PACKAGE / "tools/statistics_read.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            called = {node.func.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
            modules = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
            modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                        for alias in node.names}
            names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                     for alias in node.names}
            with self.subTest(path=path.name):
                self.assertFalse(called & forbidden, called & forbidden)
                # No provider, gateway or REST module; no REST client.
                self.assertFalse({name for name in modules
                                  if "upstream" in name or "gateway" in name or "providers" in name
                                  and not name.endswith("providers.routing") or "rest" in name.lower()})
                self.assertFalse({name for name in names if "rest" in name.lower() or "gateway" in name.lower()})
        # The one client call is the reader's ``command``.
        tree = ast.parse((PACKAGE / "statistics_read/native.py").read_text(encoding="utf-8"))
        client_calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Attribute)
                        and node.func.value.attr == "client"]
        self.assertEqual([node.func.attr for node in client_calls], ["command"])


if __name__ == "__main__":
    unittest.main()
