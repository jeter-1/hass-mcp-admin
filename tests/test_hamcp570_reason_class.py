"""HAMCP-570: closed reasons instead of Python class names, and microsecond times.

Class-wide over the shared mapping and the shared timestamp parser:

* ``map_exception`` gives every unmapped exception a closed ``reason``; no
  class name reaches ``details`` and no runtime source emits
  ``exception_type`` outside the log formatter.
* ``parse_timestamp_ms`` accepts one to six fraction digits for all four
  tools that share it (incident logs, history slices, state runs,
  statistics). A start rounds down and an end rounds up to whole
  milliseconds, so the effective window covers the request; each reply
  echoes that effective window. A seventh digit is still refused.

Offline and synthetic: no live Home Assistant, no house identifiers.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from history_slices_sim import FakeReader, Recorder, us  # noqa: E402
from incident_logs_journal_sim import SupervisorSim, ms, start as start_sim  # noqa: E402
from host_journal_support import journald_off_reader  # noqa: E402
import tests.test_hamcp131_incident_logs as incident_tests  # noqa: E402
import tests.test_hamcp547_state_runs as state_run_tests  # noqa: E402
import tests.test_hamcp547_statistics_read as statistics_tests  # noqa: E402

from ha_mcp_engineering import errors  # noqa: E402
from ha_mcp_engineering.errors import ERROR_CATALOG, ErrorCode, map_exception  # noqa: E402
from ha_mcp_engineering.history_slices import contracts as history_contracts  # noqa: E402
from ha_mcp_engineering.history_slices.service import HistorySliceService  # noqa: E402
from ha_mcp_engineering.incident_logs import contracts as incident_contracts  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.incident_logs.service import IncidentLogService  # noqa: E402
from ha_mcp_engineering.incident_logs.transport import JournalTransport  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.state_runs import contracts as state_run_contracts  # noqa: E402
from ha_mcp_engineering.statistics_read import contracts as statistics_contracts  # noqa: E402
from ha_mcp_engineering.tool_framework import run_structured  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
parse = incident_contracts.parse_timestamp_ms
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
CLOSED_REASONS = {"invalid_json", "invalid_arguments", "unclassified"}


def exact_us(text: str) -> int:
    """Independent oracle: exact UTC epoch microseconds of an ISO 8601 text."""

    return (datetime.fromisoformat(text.replace("Z", "+00:00")) - EPOCH) // timedelta(microseconds=1)


def floor_ms(value_us: int) -> int:
    return value_us // 1000


def ceil_ms(value_us: int) -> int:
    return -(-value_us // 1000)


def stamp(value_us: int, digits: int, zone: str = "Z") -> str:
    """An argument with exactly ``digits`` fraction digits (``value_us`` must fit)."""

    moment = EPOCH + timedelta(microseconds=value_us)
    if zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        moment = moment.astimezone(timezone(sign * timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))))
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    if digits:
        text += "." + f"{moment.microsecond:06d}"[:digits]
    return text + zone


class ParserClassTests(unittest.TestCase):
    def test_every_precision_and_offset_matches_the_exact_oracle(self):
        generator = random.Random(570)
        base = exact_us("2026-10-19T00:00:00Z")
        zones = ("Z", "+00:00", "-05:00", "+05:30", "-00:00", "+14:00")
        for digits in range(0, 7):
            for zone in zones:
                for _ in range(40):
                    value = base + generator.randrange(0, 86_400_000_000)
                    # Keep only the digits the text carries.
                    value -= value % (10 ** (6 - digits))
                    text = stamp(value, digits, zone)
                    with self.subTest(text=text):
                        self.assertEqual(exact_us(text), value)
                        self.assertEqual(parse(text), floor_ms(value))
                        self.assertEqual(parse(text, round_up=True), ceil_ms(value))
                        self.assertLessEqual(parse(text) * 1000, value)
                        self.assertGreaterEqual(parse(text, round_up=True) * 1000, value)
                        self.assertLess(parse(text, round_up=True) - parse(text), 2)

    def test_whole_milliseconds_never_round(self):
        for text in ("2026-10-19T12:00:00Z", "2026-10-19T12:00:00.1Z", "2026-10-19T12:00:00.12Z",
                     "2026-10-19T12:00:00.123Z", "2026-10-19T12:00:00.1230Z",
                     "2026-10-19T12:00:00.12300Z", "2026-10-19T12:00:00.123000Z"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), parse(text, round_up=True))
                self.assertEqual(parse(text) * 1000, exact_us(text))

    def test_each_sub_millisecond_digit_rounds(self):
        whole = parse("2026-10-19T12:00:00.123Z")
        for text in ("2026-10-19T12:00:00.1231Z", "2026-10-19T12:00:00.12301Z",
                     "2026-10-19T12:00:00.123001Z", "2026-10-19T12:00:00.123999Z"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), whole)
                self.assertEqual(parse(text, round_up=True), whole + 1)
        # Rounding up crosses a second, minute and day boundary exactly.
        self.assertEqual(parse("2026-10-19T23:59:59.999001Z", round_up=True),
                         parse("2026-10-20T00:00:00Z"))

    def test_finer_or_malformed_times_stay_refused(self):
        for value in ("2026-10-19T12:00:00.0000001Z", "2026-10-19T12:00:00.123456789Z",
                      "2026-10-19T12:00:00.Z", "2026-10-19T12:00:00.000001", "2026-10-19T12:00:00,000001Z",
                      "2026-10-19T12:00:00.00000aZ", "2026-02-30T12:00:00.000001Z", 1, None, b"x"):
            with self.subTest(value=value):
                for round_up in (False, True):
                    with self.assertRaises(ValueError):
                        parse(value, round_up=round_up)


class ContractClassTests(unittest.TestCase):
    """Each of the four contracts covers the requested window, in whole milliseconds."""

    START = "2026-10-19T07:00:00.000400Z"
    END = "2026-10-19T12:00:00.000400Z"

    def expected(self):
        return floor_ms(exact_us(self.START)), ceil_ms(exact_us(self.END))

    def test_incident_logs(self):
        args = incident_contracts.validate_arguments(
            {"sources": ["core"], "start": self.START, "end": self.END},
            now_ms=ms("2026-10-19T13:30:00.000"))
        self.assertEqual((args["start_ms"], args["end_ms"]), self.expected())

    def test_history_slices(self):
        args = history_contracts.validate_arguments(
            {"entity_id": "sensor.synthetic_history_570", "start": self.START, "end": self.END},
            now_ms=ms("2026-10-19T13:30:00.000"))
        start_ms, end_ms = self.expected()
        self.assertEqual((args["start_us"], args["end_us"]), (start_ms * 1000, end_ms * 1000))

    def test_state_runs(self):
        request = state_run_contracts.validate_arguments(
            {"entity_id": "sensor.synthetic_state_runs_570", "start": self.START, "end": self.END,
             "match": {"states": ["on"]}}, now_ms=ms("2026-10-19T13:30:00.000"))
        start_ms, end_ms = self.expected()
        self.assertEqual((request.start_us, request.end_us), (start_ms * 1000, end_ms * 1000))

    def test_statistics(self):
        request = statistics_contracts.validate_arguments(
            {"statistic_ids": ["sensor.synthetic_statistics_570"], "start": self.START, "end": self.END,
             "period": "hour"}, now_ms=ms("2026-10-19T13:30:00.000"))
        self.assertEqual((request.start_ms, request.end_ms), self.expected())

    def test_a_seventh_digit_is_one_closed_reason_in_every_contract(self):
        bad = "2026-10-19T07:00:00.0004000Z"
        now = ms("2026-10-19T13:30:00.000")
        with self.assertRaises(ValueError):
            incident_contracts.validate_arguments({"sources": ["core"], "start": bad}, now_ms=now)
        with self.assertRaises(ValueError):
            history_contracts.validate_arguments({"entity_id": "sensor.synthetic_history_570", "start": bad},
                                                 now_ms=now)
        for field in ("start", "end"):
            arguments = {"entity_id": "sensor.synthetic_state_runs_570", "start": self.START, "end": self.END,
                         "match": {"states": ["on"]}, field: bad}
            with self.assertRaises(state_run_contracts.StateRunsError) as caught:
                state_run_contracts.validate_arguments(arguments, now_ms=now)
            self.assertEqual(caught.exception.reason, "invalid_arguments")
            arguments = {"statistic_ids": ["sensor.synthetic_statistics_570"], "start": self.START,
                         "end": self.END, "period": "hour", field: bad}
            with self.assertRaises(statistics_contracts.StatisticsReadError) as caught:
                statistics_contracts.validate_arguments(arguments, now_ms=now)
            self.assertEqual(caught.exception.reason, "invalid_arguments")

    def test_the_maximum_span_is_checked_after_normalization(self):
        """Disclosed edge: a maximum-span request with sub-millisecond ends
        normalizes to 1 ms over the maximum and is refused like any longer
        window; the same span in whole milliseconds is accepted."""

        now = ms("2026-10-19T13:30:00.000")
        start, end = "2026-10-19T06:00:00.000400Z", "2026-10-19T12:00:00.000400Z"
        with self.assertRaises(ValueError):
            incident_contracts.validate_arguments({"sources": ["core"], "start": start, "end": end}, now_ms=now)
        args = incident_contracts.validate_arguments(
            {"sources": ["core"], "start": "2026-10-19T06:00:00.000Z", "end": "2026-10-19T12:00:00.000Z"},
            now_ms=now)
        self.assertEqual(args["end_ms"] - args["start_ms"], incident_contracts.MAX_WINDOW_SECONDS * 1000)

    def test_the_end_rounds_up_and_the_start_down_in_every_contract(self):
        """A one-microsecond window is one whole millisecond, never empty."""

        now = ms("2026-10-19T13:30:00.000")
        start, end = "2026-10-19T06:00:00.000400Z", "2026-10-19T06:00:00.000401Z"
        low = ms("2026-10-19T06:00:00.000")
        args = incident_contracts.validate_arguments({"sources": ["core"], "start": start, "end": end},
                                                     now_ms=now)
        self.assertEqual((args["start_ms"], args["end_ms"]), (low, low + 1))
        args = history_contracts.validate_arguments(
            {"entity_id": "sensor.synthetic_history_570", "start": start, "end": end}, now_ms=now)
        self.assertEqual((args["start_us"], args["end_us"]), (low * 1000, (low + 1) * 1000))
        request = state_run_contracts.validate_arguments(
            {"entity_id": "sensor.synthetic_state_runs_570", "start": start, "end": end,
             "match": {"states": ["on"]}}, now_ms=now)
        self.assertEqual((request.start_us, request.end_us), (low * 1000, (low + 1) * 1000))
        request = statistics_contracts.validate_arguments(
            {"statistic_ids": ["sensor.synthetic_statistics_570"], "start": start, "end": end,
             "period": "5minute"}, now_ms=now)
        self.assertEqual((request.start_ms, request.end_ms), (low, low + 1))


class IncidentLogWindowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sim = SupervisorSim(incident_tests.SUPERVISOR_TOKEN, render="utc", zone="America/Chicago")
        self.runner, self.url = await start_sim(self.sim)
        self.addAsyncCleanup(self.runner.cleanup)
        transport = JournalTransport(token_source=lambda: incident_tests.SUPERVISOR_TOKEN, timeout_seconds=2.0,
                                     base_url=self.url)
        codec = CursorCodec("incident_logs", key=b"k" * 32, clock=lambda: incident_tests.NOW / 1000)
        self.service = IncidentLogService(
            transport, known_secrets=(incident_tests.HA_TOKEN, incident_tests.ACCESS_SECRET), codec=codec,
            clock=lambda: incident_tests.NOW, zone_source=lambda: "America/Chicago",
            addon_zone_source=lambda: "America/Chicago", journal_reader=journald_off_reader())

    async def test_reply_echoes_and_reads_the_effective_window(self):
        incident_tests.fill(self.sim.journal(incident_tests.CORE), "2026-10-19T11:59:59.998", 6, 1, "core")
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_authenticated_caller"
        try:
            page = await self.service.read({"sources": ["core"], "start": "2026-10-19T12:00:00.000500Z",
                                            "end": "2026-10-19T12:00:00.001500Z"})
        finally:
            end_request(token)
        self.assertEqual((page["window"]["start"], page["window"]["end"]),
                         ("2026-10-19T12:00:00.000Z", "2026-10-19T12:00:00.002Z"))
        # Every entry of the effective window [.000, .002), and only those.
        self.assertEqual([entry["ts"][11:23] for entry in page["entries"]], ["12:00:00.000", "12:00:00.001"])
        self.assertTrue(page["complete"])


class HistorySliceWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_echoes_and_reads_the_effective_window(self):
        recorder = Recorder(entity_id="sensor.synthetic_history_570")
        for text, state in (("05:00:00", "idle"), ("06:00:00.000200", "heat"), ("09:00:00", "idle"),
                            ("12:00:00.000300", "heat"), ("12:00:00.000900", "idle"),
                            ("12:00:00.001000", "heat")):
            recorder.add(us(f"2026-10-19T{text}"), state)
        reader = FakeReader(recorder, known_secrets=())
        codec = CursorCodec("history_slices", key=b"h" * 32, clock=lambda: 0)
        now_ms = ms("2026-10-19T13:30:00.000")
        service = HistorySliceService(reader, known_secrets=(), codec=codec, clock=lambda: now_ms)
        pages = []
        arguments = {"entity_id": "sensor.synthetic_history_570", "start": "2026-10-19T06:00:00.000400Z",
                     "end": "2026-10-19T12:00:00.000400Z"}
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = reader.current
        try:
            pages.append(await service.read(arguments))
            while pages[-1]["next_cursor"]:
                self.assertLess(len(pages), 20)
                pages.append(await service.read({**arguments, "cursor": pages[-1]["next_cursor"]}))
        finally:
            end_request(token)
        self.assertEqual(reader.violations, [])
        for page in pages:
            self.assertEqual((page["window"]["start"], page["window"]["end"]),
                             ("2026-10-19T06:00:00.000Z", "2026-10-19T12:00:00.001Z"))
        states = [(entry["at"], entry["state"]) for page in pages for entry in page["states"]]
        # States in the effective window [06:00:00.000, 12:00:00.001) are
        # read, including those just outside the requested one; the state
        # at 12:00:00.001000 lies at the exclusive effective end.
        self.assertEqual(states, [(history_contracts.format_us(us(f"2026-10-19T{text}")), state)
                                  for text, state in (("06:00:00.000200", "heat"), ("09:00:00", "idle"),
                                                      ("12:00:00.000300", "heat"),
                                                      ("12:00:00.000900", "idle"))])


class StateRunWindowTests(state_run_tests.HistoryOracle):
    async def test_reply_echoes_the_effective_window_and_matches_the_oracle(self):
        generator = random.Random(5700)
        start_text, end_text = "2026-08-01T00:00:00.000250Z", "2026-08-02T00:00:00.000750Z"
        self.fill(generator, state_run_tests.S, state_run_tests.S + 2 * state_run_tests.DAY)
        req = state_run_contracts.validate_arguments(
            {"entity_id": state_run_tests.ENTITY, "start": start_text, "end": end_text,
             "match": {"states": ["on"]}, "top": 20}, now_ms=state_run_tests.NOW_MS)
        self.assertEqual((req.start_us, req.end_us),
                         (floor_ms(exact_us(start_text)) * 1000, ceil_ms(exact_us(end_text)) * 1000))
        reply = await self.read(req)
        self.assertEqual((reply["window"]["start"], reply["window"]["end"]),
                         (state_run_contracts.format_utc(req.start_us), state_run_contracts.format_utc(req.end_us)))
        self.assertEqual(reply["window"]["end"], "2026-08-02T00:00:00.001000Z")
        self.assert_oracle(reply, req, ["on"])


class StatisticsWindowTests(statistics_tests.Base):
    async def test_reply_echoes_the_effective_window(self):
        req = statistics_tests.rows_request(start="2026-11-20T00:00:00.000001Z", end="2026-11-20T23:59:59.999999Z")
        self.assertEqual((req.start_ms, req.end_ms),
                         (statistics_tests.ms("2026-11-20T00:00:00Z"), statistics_tests.ms("2026-11-21T00:00:00Z")))
        reply = await self.read(req)
        self.assertEqual(reply["window"], {"start": "2026-11-20T00:00:00Z", "end": "2026-11-21T00:00:00Z",
                                           "period": "hour", "end_exclusive": True})
        self.assertEqual(reply["series"][0]["rows"], 24)


class ClosedReasonClassTests(unittest.IsolatedAsyncioTestCase):
    class SyntheticInternalFault(Exception):
        pass

    def cases(self):
        import json as json_module

        try:
            json_module.loads("{")
        except json_module.JSONDecodeError as caught:
            decode_error = caught
        return [
            (ValueError("synthetic detail 570"), ErrorCode.INVALID_REQUEST, "invalid_arguments"),
            (TypeError("synthetic detail 570"), ErrorCode.INVALID_REQUEST, "invalid_arguments"),
            (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "synthetic detail 570"), ErrorCode.INVALID_REQUEST,
             "invalid_arguments"),
            (decode_error, ErrorCode.INVALID_REQUEST, "invalid_json"),
            (KeyError("synthetic detail 570"), ErrorCode.INTERNAL_SERVER_ERROR, "unclassified"),
            (RuntimeError("synthetic detail 570"), ErrorCode.INTERNAL_SERVER_ERROR, "unclassified"),
            (self.SyntheticInternalFault("synthetic detail 570"), ErrorCode.INTERNAL_SERVER_ERROR, "unclassified"),
        ]

    def test_every_unmapped_exception_has_one_closed_reason_and_no_class_name(self):
        for exc, code, reason in self.cases():
            with self.subTest(exc=type(exc).__name__):
                mapped, message, retryable, details = map_exception(exc)
                self.assertEqual(mapped, code)
                self.assertEqual(details, {"reason": reason})
                self.assertIn(details["reason"], errors.UNMAPPED_EXCEPTION_REASONS)
                text = json.dumps(details) + message
                self.assertNotIn(type(exc).__name__, text)
                self.assertNotIn("synthetic detail", text)
        self.assertEqual(errors.UNMAPPED_EXCEPTION_REASONS, CLOSED_REASONS)

    def test_engineering_errors_keep_their_own_details(self):
        exc = errors.GovernanceError(ErrorCode.INVALID_REQUEST, details={"reason": "synthetic_reason"})
        self.assertEqual(map_exception(exc)[3], {"reason": "synthetic_reason"})

    async def test_the_failure_reply_details_carry_the_closed_reason(self):
        for exc, code, reason in self.cases():
            async def action(exc=exc):
                raise exc

            with self.subTest(exc=type(exc).__name__):
                reply = json.loads(await run_structured("synthetic_operation_570", "", action))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code.value)
                self.assertEqual(reply["details"], {"reason": reason})
                self.assertNotIn(type(exc).__name__, json.dumps(reply["details"]))

    def test_no_catalog_entry_lists_exception_type_as_a_safe_detail(self):
        for code, definition in ERROR_CATALOG.items():
            with self.subTest(code=code.value):
                self.assertNotIn("exception_type", definition.safe_detail_fields)
        for code in (ErrorCode.INVALID_REQUEST, ErrorCode.INTERNAL_SERVER_ERROR):
            self.assertIn("reason", ERROR_CATALOG[code].safe_detail_fields)

    def test_no_runtime_source_emits_exception_type_outside_the_log_formatter(self):
        """Class sweep: the key appears only where log records are formatted."""

        found = []
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and node.value == "exception_type":
                    found.append(path.relative_to(PACKAGE).as_posix())
        self.assertEqual(sorted(set(found)), ["logging_config.py"])


if __name__ == "__main__":
    unittest.main()
