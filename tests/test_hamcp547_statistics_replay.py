"""HAMCP-547: get_statistics against replies captured from Home Assistant Core.

``tests/fixtures/hamcp547`` holds the WebSocket replies a disposable, pinned
Core 2026.11.3 gave to ``scripts/hamcp547_statistics_capture_local.py run``
over synthetic statistics (``provenance.json`` names the image digest, the
harness commit and each file's SHA-256). HAMCP-899 deleted that script with the
ha-mcp lanes; the harness commit ``ea389d79`` can still make the files. The replay client below answers a row
or inventory command only when its payload equals a captured request exactly,
so every command the reader sends here is one Core answered. Metadata replies
are the one derivation: the captured all-ids reply filtered to the requested
ids (``metadata_absent_only`` shows Core returns only the ids it holds), except
where a captured request matches exactly. No live Home Assistant.
"""

from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import paging  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.history_slices.service import ReadSlots  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.statistics_read import contracts as c  # noqa: E402
from ha_mcp_engineering.statistics_read import native, service  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/hamcp547"
BUDGET = 60_000 - paging.ENVELOPE_RESERVE_CHARS

TEMP = "sensor.hamcp547_synthetic_temperature"
WIND = "sensor.hamcp547_synthetic_wind_direction"
ENERGY = "sensor.hamcp547_synthetic_energy"
EXTERNAL = "hamcp547:synthetic_external"
POWER = "sensor.hamcp547_synthetic_power"
ABSENT = "sensor.hamcp547_synthetic_absent"


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def load(case: str) -> dict:
    return json.loads((FIXTURES / f"{case}.json").read_text(encoding="utf-8"))


CASES = {path.stem: json.loads(path.read_text(encoding="utf-8"))
         for path in sorted(FIXTURES.glob("*.json")) if path.stem not in {"provenance", "summary"}}
# Every captured window ends before the capture did.
NOW_MS = ms(load("provenance")["ended"])


def arguments_for(case: str, **change) -> dict:
    """The tool arguments whose row command is the captured request."""

    sent = CASES[case]["request"]
    arguments = {"statistic_ids": sent["statistic_ids"], "start": sent["start_time"], "end": sent["end_time"],
                 "period": sent["period"], "types": sent["types"]}
    arguments.update(change)
    return arguments


def kept(case: str, statistic_id: str) -> list[dict]:
    """The captured rows the half-open window keeps (``start`` before ``end``)."""

    end = ms(CASES[case]["request"]["end_time"])
    return [row for row in CASES[case]["result"].get(statistic_id, []) if row["start"] < end]


class ReplayRecorder:
    """Answers only the commands Core answered during the capture."""

    def __init__(self, token: str = "administrator"):
        self.token = token
        self.calls: list[dict] = []

    async def command(self, payload):
        self.calls.append(copy.deepcopy(payload))
        for case in CASES.values():
            if case["token"] == self.token and case["request"] == payload:
                if not case["success"]:
                    # clients/websocket.py: a Core error reply that is not an
                    # authorization code raises HomeAssistantApiError.
                    raise HomeAssistantApiError()
                return copy.deepcopy(case["result"])
        if payload.get("type") == c.METADATA_COMMAND:
            source = "metadata_after_import" if self.token == "administrator" else "ordinary_user_metadata"
            held = CASES[source]["result"]
            return [copy.deepcopy(entry) for entry in held if entry["statistic_id"] in payload["statistic_ids"]]
        raise AssertionError(f"no captured reply for {payload}")


class ReplayCore:
    generation = 3
    current_observation = SimpleNamespace(version="2026.11.3")

    def route_status(self, requirements):
        return {"available": True, "disposition": "admitted", "reason_codes": [], "generation": self.generation}


class Base(unittest.IsolatedAsyncioTestCase):
    token = "administrator"

    def setUp(self):
        self.recorder = ReplayRecorder(self.token)
        self.telemetry, context = begin_request()
        self.addCleanup(end_request, context)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.telemetry.core_dispatch_authorizer = lambda: True
        self.codec = CursorCodec(c.NAME)

    async def read(self, **arguments):
        req = c.validate_arguments(arguments, now_ms=NOW_MS)
        reader = native.StatisticsReader(self.recorder, ReplayCore())
        return await service.read(req, reader=reader, codec=self.codec, budget=BUDGET, slots=ReadSlots())

    async def walk(self, **arguments):
        rows, cursor, last = [], "", None
        while True:
            last = await self.read(**arguments, limit=1000, cursor=cursor)
            rows += last["rows"]
            if not last["has_more"]:
                return rows, last
            cursor = last["next_cursor"]

    def row_payloads(self):
        return [call for call in self.recorder.calls if call["type"] == c.ROWS_COMMAND]

    def assert_sent(self, *cases):
        self.assertEqual(self.row_payloads(), [CASES[case]["request"] for case in cases])


class ProvenanceTests(unittest.TestCase):
    def test_every_fixture_matches_its_recorded_digest(self):
        provenance = load("provenance")
        members = {path.name for path in FIXTURES.iterdir() if path.name != "provenance.json"}
        self.assertEqual(set(provenance["member_sha256"]), members)
        for name, digest in provenance["member_sha256"].items():
            with self.subTest(name):
                self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), digest)
        self.assertEqual((provenance["result"], provenance["core"]["version"]), ("PASS", "2026.11.3"))
        self.assertEqual(provenance["secret_scan"]["files_removed_for_a_secret"], [])

    def test_the_capture_summary_lists_every_case(self):
        summary = load("summary")
        self.assertTrue(summary["all_steps_ok"])
        self.assertEqual(sorted(summary["cases"]), sorted(CASES))


class ReplayRowsTests(Base):
    async def test_the_design_worked_day_example(self):
        # Core returns 43 day rows; the 43rd starts at the requested end and
        # the half-open window drops it.
        self.assertEqual(len(CASES["day_temperature_worked"]["result"][TEMP]), 43)
        reply = await self.read(statistic_ids=[TEMP], start="2026-09-01T00:00:00-05:00",
                                end="2026-10-13T00:00:00-05:00", period="day", types=["mean", "min", "max"])
        self.assert_sent("day_temperature_worked")
        series = reply["series"][0]
        self.assertEqual((series["rows"], series["first_start"], series["last_start"]),
                         (42, "2026-09-01T05:00:00Z", "2026-10-12T05:00:00Z"))
        self.assertEqual((series["mean_type"], series["unit"]), ("arithmetic", "°C"))
        self.assertEqual((reply["partial"], reply["completeness"]), (False, "complete"))
        first = CASES["day_temperature_worked"]["result"][TEMP][0]
        self.assertEqual(reply["rows"][0], [0, "2026-09-01T05:00:00Z", first["mean"], first["min"], first["max"]])

    async def test_a_long_hourly_window_is_two_captured_commands_and_keeps_nulls(self):
        rows, last = await self.walk(statistic_ids=[TEMP], start="2026-08-01T05:00:00Z",
                                     end="2026-11-15T06:00:00Z", period="hour")
        self.assertEqual(self.row_payloads()[:2], [CASES["hour_temperature_full_chunk_0"]["request"],
                                                   CASES["hour_temperature_full_chunk_1"]["request"]])
        captured = (CASES["hour_temperature_full_chunk_0"]["result"][TEMP]
                    + CASES["hour_temperature_full_chunk_1"]["result"][TEMP])
        self.assertEqual((len(rows), last["total"], len(captured)), (2518, 2518, 2518))
        self.assertEqual([row[1] for row in rows], [c.format_utc(row["start"]) for row in captured])
        self.assertEqual([row[2:] for row in rows], [[row["mean"], row["min"], row["max"]] for row in captured])
        nulls = sum(value is None for row in rows for value in row[2:])
        self.assertEqual(nulls, json.dumps(captured).count("null"))
        self.assertGreater(nulls, 0)
        self.assertEqual(last["bounds"]["planned_rows"], 2545)

    async def test_one_type_and_a_null_row_value(self):
        reply = await self.read(statistic_ids=[TEMP], start="2026-08-01T05:00:00Z", end="2026-08-02T05:00:00Z",
                                period="hour", types=["mean"])
        self.assert_sent("hour_temperature_mean_only")
        self.assertEqual((reply["series"][0]["rows"], reply["columns"]), (23, ["series", "start", "mean"]))
        self.assertIn(None, [row[2] for row in reply["rows"]])

    async def test_rows_that_begin_after_the_window_start_are_reported(self):
        reply = await self.read(statistic_ids=[TEMP], start="2026-07-31T00:00:00Z", end="2026-08-01T12:00:00Z",
                                period="hour")
        self.assert_sent("hour_temperature_before_first")
        self.assertEqual((reply["series"][0]["rows"], reply["series"][0]["first_start"]),
                         (7, "2026-08-01T05:00:00Z"))
        self.assertEqual(reply["partial_reasons"], [{"reason": "rows_start_after_window_start", "statistic_id": TEMP}])

    async def test_an_unaligned_day_window_keeps_the_overlapping_first_day(self):
        reply = await self.read(statistic_ids=[TEMP], start="2026-09-01T17:30:00Z", end="2026-09-05T11:00:00Z",
                                period="day")
        self.assert_sent("day_temperature_unaligned")
        self.assertEqual((reply["series"][0]["rows"], reply["series"][0]["first_start"]),
                         (5, "2026-09-01T05:00:00Z"))
        self.assertFalse(reply["partial"])

    async def test_daylight_saving_end_hour_and_day(self):
        # America/Chicago leaves daylight saving on 1 November 2026: that
        # local day is 25 hours long and later days start at 06:00Z.
        hour = await self.read(**arguments_for("hour_energy_dst_end"))
        day = await self.read(**arguments_for("day_energy_dst_end"))
        self.assert_sent("hour_energy_dst_end", "day_energy_dst_end")
        self.assertEqual(hour["series"][0]["rows"], 26)
        spans = {c.format_utc(row["start"]): row["end"] - row["start"]
                 for row in CASES["day_energy_dst_end"]["result"][ENERGY]}
        self.assertEqual(spans["2026-11-01T05:00:00Z"], 25 * c.HOUR_MS)
        self.assertIn("2026-11-02T06:00:00Z", spans)
        self.assertEqual([row[1] for row in day["rows"]],
                         [c.format_utc(row["start"]) for row in kept("day_energy_dst_end", ENERGY)])
        self.assertEqual(day["series"][0]["types"], ["sum", "state", "change"])
        self.assertFalse(hour["partial"] or day["partial"])

    async def test_week_month_and_year(self):
        for case in ("week_energy", "month_energy", "year_energy"):
            with self.subTest(case):
                reply = await self.read(**arguments_for(case))
                rows = kept(case, ENERGY)
                self.assertTrue(rows)
                self.assertEqual([row[1] for row in reply["rows"]], [c.format_utc(row["start"]) for row in rows])
                self.assertEqual([row[2:] for row in reply["rows"]],
                                 [[row["sum"], row["state"], row["change"]] for row in rows])
                self.assertFalse(reply["partial"])
        self.assert_sent("week_energy", "month_energy", "year_energy")
        # The first week and the year begin before the window and overlap it.
        self.assertLess(CASES["week_energy"]["result"][ENERGY][0]["start"], ms("2026-08-01T05:00:00Z"))
        self.assertEqual(CASES["year_energy"]["result"][ENERGY][0]["start"], ms("2026-01-01T06:00:00Z"))

    async def test_an_external_statistic_reads_like_a_recorder_one(self):
        hour = await self.read(statistic_ids=[EXTERNAL], start="2026-10-01T05:00:00Z",
                               end="2026-10-08T05:00:00Z", period="hour")
        day = await self.read(statistic_ids=[EXTERNAL], start="2026-10-01T05:00:00Z",
                              end="2026-10-08T05:00:00Z", period="day")
        self.assert_sent("hour_external", "day_external")
        self.assertEqual((hour["series"][0]["rows"], day["series"][0]["rows"]), (168, 7))
        self.assertEqual((hour["series"][0]["source"], hour["series"][0]["unit"]), ("hamcp547", None))

    async def test_a_change_only_read(self):
        reply = await self.read(statistic_ids=[ENERGY], start="2026-09-01T05:00:00Z", end="2026-10-13T05:00:00Z",
                                period="day", types=["change"])
        self.assert_sent("day_energy_change")
        self.assertEqual((reply["series"][0]["rows"], reply["columns"]), (42, ["series", "start", "change"]))

    async def test_imported_circular_day_rows_read_as_core_gives_them(self):
        # Core 2026.11.3 reduces these imported hourly circular means to a
        # day mean of 0.0 with min and max null; returned as given.
        reply = await self.read(statistic_ids=[WIND], start="2026-09-01T05:00:00Z", end="2026-10-13T05:00:00Z",
                                period="day")
        self.assert_sent("day_wind_mean_min_max")
        self.assertEqual(reply["series"][0]["mean_type"], "circular")
        self.assertEqual({tuple(row[2:]) for row in reply["rows"]}, {(0.0, None, None)})

    async def test_five_minute_rows_of_a_live_sensor(self):
        # The capture set this window at run time from the live sensor's
        # first compiled five-minute row.
        reply = await self.read(**arguments_for("five_minute_power"))
        self.assert_sent("five_minute_power")
        rows = kept("five_minute_power", POWER)
        self.assertTrue(rows)
        self.assertEqual([row[1] for row in reply["rows"]], [c.format_utc(row["start"]) for row in rows])
        self.assertEqual(reply["series"][0]["mean_type"], "arithmetic")

    async def test_metadata_without_compiled_rows(self):
        # The capture ran before Core compiled an hour for the live sensor.
        self.assertEqual(CASES["hour_power"]["result"], {})
        reply = await self.read(**arguments_for("hour_power"))
        self.assert_sent("hour_power")
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_rows_in_window", "statistic_id": POWER}])

    async def test_an_absent_id_sends_the_captured_metadata_command_only(self):
        reply = await self.read(statistic_ids=[ABSENT], start="2026-09-01T05:00:00Z", end="2026-10-13T05:00:00Z",
                                period="hour", types=["mean"])
        self.assertEqual(self.recorder.calls, [CASES["metadata_absent_only"]["request"]])
        self.assertEqual(reply["series"], [])
        self.assertEqual(reply["partial_reasons"], [{"reason": "no_statistics_for_id", "statistic_id": ABSENT}])
        # Core would have answered a row command with an empty object.
        self.assertEqual(CASES["hour_absent"]["result"], {})

    async def test_two_ids_are_one_command_each(self):
        reply = await self.read(statistic_ids=[TEMP, WIND], start="2026-09-01T05:00:00Z",
                                end="2026-10-13T05:00:00Z", period="day")
        self.assert_sent("day_temperature_worked", "day_wind_mean_min_max")
        self.assertEqual([s["rows"] for s in reply["series"]], [42, 42])
        self.assertEqual([s["mean_type"] for s in reply["series"]], ["arithmetic", "circular"])
        # Core's own two-id command, never sent by the reader, fills a type
        # an id lacks with null; one id alone omits it (wrong_family below).
        mixed = CASES["rows_two_ids_mixed_families"]
        self.assertEqual(mixed["request"]["types"], ["mean", "sum"])
        self.assertEqual({row["sum"] for row in mixed["result"][TEMP]}, {None})
        self.assertEqual({row["mean"] for row in mixed["result"][ENERGY]}, {None})


class ReplayInventoryTests(Base):
    async def test_the_captured_inventory(self):
        reply = await self.read()
        self.assertEqual(self.recorder.calls, [CASES["inventory_after_import"]["request"]])
        captured = {entry["statistic_id"] for entry in CASES["inventory_after_import"]["result"]}
        self.assertEqual({row["statistic_id"] for row in reply["statistic_ids"]}, captured)
        self.assertEqual(len(captured), 6)
        by_id = {row["statistic_id"]: row for row in reply["statistic_ids"]}
        self.assertEqual(by_id[WIND]["types"], ["mean", "min", "max"])
        self.assertEqual(by_id[EXTERNAL]["types"], ["sum", "state", "change"])
        self.assertEqual((reply["partial"], reply["completeness"]), (False, "complete"))


class OrdinaryUserReplayTests(Base):
    token = "ordinary_user"

    async def test_an_ordinary_user_reads_the_same_rows_and_inventory(self):
        rows = await self.read(statistic_ids=[TEMP], start="2026-09-01T05:00:00Z", end="2026-10-13T05:00:00Z",
                               period="day", types=["mean", "min", "max"])
        inventory = await self.read()
        self.assertEqual(rows["series"][0]["rows"], 42)
        self.assertEqual(CASES["ordinary_user_day_temperature"]["result"],
                         CASES["day_temperature_worked"]["result"])
        self.assertEqual(len(inventory["statistic_ids"]), 6)


class CoreRefusalTests(Base):
    def test_every_input_core_refused_is_refused_before_dispatch(self):
        base = {"statistic_ids": [TEMP], "start": "2026-09-01T05:00:00Z", "end": "2026-10-13T05:00:00Z",
                "period": "day", "types": ["mean"]}
        refused = {"error_bad_period": {"period": "fortnight"}, "error_bad_type": {"types": ["median"]},
                   "error_bad_start_time": {"start": "not-a-time"}, "error_bad_end_time": {"end": "not-a-time"},
                   "rows_empty_id_list": {"statistic_ids": []}}
        for case, change in refused.items():
            with self.subTest(case):
                self.assertFalse(CASES[case]["success"])
                with self.assertRaises(c.StatisticsReadError) as caught:
                    c.validate_arguments({**base, **change}, now_ms=NOW_MS)
                self.assertEqual(caught.exception.reason, "invalid_arguments")

    async def test_a_core_error_reply_is_a_closed_failure(self):
        reader = native.StatisticsReader(self.recorder, ReplayCore())
        reader.open()
        with self.assertRaises(c.StatisticsReadError) as caught:
            await reader._command(CASES["error_bad_type"]["request"])
        self.assertEqual(caught.exception.cause, "core_read_failed")
        self.assertNotIn("median", json.dumps(vars(caught.exception), default=str))

    def test_a_row_missing_a_requested_type_fails_closed(self):
        # Core omits a type the id lacks; the reader never asks for one, and
        # a reply without a requested type is not the pinned representation.
        reply = CASES["day_temperature_wrong_family"]["result"]
        self.assertEqual(set(reply[TEMP][0]), {"start", "end"})
        with self.assertRaises(native.Invalid):
            native.parse_rows(reply, TEMP, ms("2026-09-01T05:00:00Z"), ms("2026-10-13T05:00:00Z"), "day",
                              ("sum", "state", "change"))


if __name__ == "__main__":
    unittest.main()
