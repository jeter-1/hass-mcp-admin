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
import builtins
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import pkgutil
import random
import re
import sys
import tempfile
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
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.dependency import index as dependency_index  # noqa: E402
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
# A fixed-offset synthetic zone (UTC-7, no DST), not any real household's.
SYNTHETIC_ZONE = "Etc/GMT+7"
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
        self.sim = SupervisorSim(incident_tests.SUPERVISOR_TOKEN, render="utc", zone=SYNTHETIC_ZONE)
        self.runner, self.url = await start_sim(self.sim)
        self.addAsyncCleanup(self.runner.cleanup)
        transport = JournalTransport(token_source=lambda: incident_tests.SUPERVISOR_TOKEN, timeout_seconds=2.0,
                                     base_url=self.url)
        codec = CursorCodec("incident_logs", key=b"k" * 32, clock=lambda: incident_tests.NOW / 1000)
        self.service = IncidentLogService(
            transport, known_secrets=(incident_tests.HA_TOKEN, incident_tests.ACCESS_SECRET), codec=codec,
            clock=lambda: incident_tests.NOW, zone_source=lambda: SYNTHETIC_ZONE,
            addon_zone_source=lambda: SYNTHETIC_ZONE, journal_reader=journald_off_reader())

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
                self.assertEqual(reply["error"], errors.INVALID_REQUEST_LABEL
                                 if code is ErrorCode.INVALID_REQUEST else errors.INTERNAL_ERROR_LABEL)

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


CATEGORY_SHAPE = re.compile(r"[a-z][a-z0-9_]{0,63}")
CLOSED_CATEGORIES = {code.value for code in ErrorCode} | {errors.TIMEOUT_CATEGORY, errors.IO_ERROR_CATEGORY}
CLOSED_LABELS = {errors.INVALID_REQUEST_LABEL, errors.INTERNAL_ERROR_LABEL}


def engineering_exception_classes():
    """Every exception class the package defines, imported module by module:
    the EngineeringServerError family and every other class (Q20 A)."""

    import ha_mcp_engineering

    for module in pkgutil.walk_packages(ha_mcp_engineering.__path__, "ha_mcp_engineering."):
        importlib.import_module(module.name)
    found, pending = set(), [BaseException]
    while pending:
        for child in pending.pop().__subclasses__():
            if child not in found:
                found.add(child)
                pending.append(child)
    # A synthetic class made by a test (module ha_mcp_engineering.synthetic_570)
    # can outlive that test until garbage collection; only a loaded module's
    # classes are the package's.
    return {cls for cls in found
            if cls.__module__.startswith("ha_mcp_engineering.") and cls.__module__ in sys.modules}


def engineering_error_classes():
    """The EngineeringServerError subclasses among them."""

    return {cls for cls in engineering_exception_classes()
            if issubclass(cls, errors.EngineeringServerError) and cls is not errors.EngineeringServerError}


def builtin_exception_classes():
    return sorted((value for value in vars(builtins).values()
                   if isinstance(value, type) and issubclass(value, Exception)),
                  key=lambda cls: cls.__name__)


def bare(cls):
    """An instance without running ``__init__`` (some take required arguments)."""

    if issubclass(cls, BaseExceptionGroup):
        return cls("synthetic group 570", [ValueError("synthetic detail 570")])
    return cls.__new__(cls)


class ClientErrorNameClassTests(unittest.TestCase):
    """Q16 option 1 with Q20 A: FailureResponse.error names every exception
    class Engineering defines; only builtin and third-party classes map to a
    closed label. The client categories are closed."""

    def test_the_closed_name_set_is_exactly_the_package_exception_classes(self):
        classes = engineering_exception_classes()
        # Not vacuous: both families are present (40 and 130 names today).
        self.assertGreaterEqual(len(engineering_error_classes()), 39)
        self.assertGreaterEqual(len({cls for cls in classes
                                     if not issubclass(cls, errors.EngineeringServerError)}), 130)
        # A new Engineering exception class fails here until it is listed.
        self.assertEqual({cls.__name__ for cls in classes}, set(errors.CLIENT_ERROR_NAMES))
        self.assertFalse(CLOSED_LABELS & errors.CLIENT_ERROR_NAMES)
        self.assertFalse({cls.__name__ for cls in builtin_exception_classes()} & errors.CLIENT_ERROR_NAMES)

    def test_every_engineering_error_keeps_its_name_and_reports_its_code(self):
        for cls in sorted(engineering_error_classes() | {errors.EngineeringServerError},
                          key=lambda cls: cls.__name__):
            with self.subTest(cls=cls.__name__):
                exc = bare(cls)
                self.assertEqual(errors.client_error_name(exc), cls.__name__)
                category = errors.client_error_category(exc)
                self.assertIn(category, {code.value for code in ErrorCode})
                code = getattr(cls, "code", None)
                if isinstance(code, ErrorCode):
                    self.assertEqual(category, code.value)

    def test_every_other_engineering_exception_keeps_its_name_and_a_closed_category(self):
        others = sorted((cls for cls in engineering_exception_classes()
                         if not issubclass(cls, errors.EngineeringServerError)),
                        key=lambda cls: (cls.__name__, cls.__module__))
        for cls in others:
            with self.subTest(cls=f"{cls.__module__}.{cls.__name__}"):
                exc = bare(cls)
                self.assertEqual(errors.client_error_name(exc), cls.__name__)
                # Q20 is about the name only: the category stays closed.
                category = errors.client_error_category(exc)
                self.assertIn(category, CLOSED_CATEGORIES)
                self.assertNotEqual(category, cls.__name__)

    def test_every_builtin_exception_maps_to_a_closed_label_and_category(self):
        for cls in builtin_exception_classes():
            with self.subTest(cls=cls.__name__):
                exc = bare(cls)
                name = errors.client_error_name(exc)
                category = errors.client_error_category(exc)
                self.assertIn(name, CLOSED_LABELS)
                self.assertEqual(name == errors.INVALID_REQUEST_LABEL, issubclass(cls, (ValueError, TypeError)))
                self.assertIn(category, CLOSED_CATEGORIES)
                self.assertTrue(CATEGORY_SHAPE.fullmatch(category))
                self.assertNotEqual(category, cls.__name__)
                if issubclass(cls, TimeoutError):
                    expected = errors.TIMEOUT_CATEGORY
                elif issubclass(cls, OSError):
                    expected = errors.IO_ERROR_CATEGORY
                elif issubclass(cls, (ValueError, TypeError)):
                    expected = ErrorCode.INVALID_REQUEST.value
                else:
                    expected = ErrorCode.INTERNAL_SERVER_ERROR.value
                self.assertEqual(category, expected)

    def test_a_foreign_class_named_like_an_engineering_error_is_not_trusted(self):
        for name in sorted(errors.CLIENT_ERROR_NAMES):
            with self.subTest(name=name):
                foreign = type(name, (RuntimeError,), {})("synthetic detail 570")
                self.assertEqual(errors.client_error_name(foreign), errors.INTERNAL_ERROR_LABEL)
                self.assertEqual(errors.client_error_category(foreign), ErrorCode.INTERNAL_SERVER_ERROR.value)
                looks_invalid = type(name, (ValueError,), {})("synthetic detail 570")
                self.assertEqual(errors.client_error_name(looks_invalid), errors.INVALID_REQUEST_LABEL)
                # A subclass defined outside the package keeps no listed name.
                outside = type(name, (errors.EngineeringServerError,), {})(ErrorCode.READ_BUSY)
                self.assertEqual(errors.client_error_name(outside), "EngineeringServerError")
                for module in ("tests.synthetic_570", "ha_mcp_engineering_lookalike", "x.ha_mcp_engineering.y"):
                    with self.subTest(module=module):
                        moved = type(name, (RuntimeError,), {"__module__": module})("synthetic detail 570")
                        self.assertEqual(errors.client_error_name(moved), errors.INTERNAL_ERROR_LABEL)

    def test_an_unlisted_engineering_class_outside_the_family_maps_to_a_label(self):
        for base, label in ((RuntimeError, errors.INTERNAL_ERROR_LABEL), (ValueError, errors.INVALID_REQUEST_LABEL)):
            with self.subTest(base=base.__name__):
                unlisted = type("SyntheticUnlistedFailure570", (base,),
                                {"__module__": "ha_mcp_engineering.synthetic_570"})("synthetic detail 570")
                self.assertEqual(errors.client_error_name(unlisted), label)

    def test_a_live_synthetic_class_is_not_counted_as_the_package_s(self):
        # Held alive, as an earlier test's class can be until garbage collection.
        synthetic = type("SyntheticUnlistedFailure570", (RuntimeError,),
                         {"__module__": "ha_mcp_engineering.synthetic_570"})
        self.assertNotIn(synthetic, engineering_exception_classes())
        self.assertEqual({cls.__name__ for cls in engineering_exception_classes()}, set(errors.CLIENT_ERROR_NAMES))

    def test_an_unlisted_engineering_error_falls_back_to_the_base_name(self):
        class SyntheticUnreviewedError(errors.EngineeringServerError):
            code = ErrorCode.READ_BUSY

        exc = SyntheticUnreviewedError()
        self.assertEqual(errors.client_error_name(exc), "EngineeringServerError")
        self.assertEqual(errors.client_error_category(exc), ErrorCode.READ_BUSY.value)
        exc.code = "not_an_error_code"
        self.assertEqual(errors.client_error_category(exc), ErrorCode.INTERNAL_SERVER_ERROR.value)


class ClientFacingSiteTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failure_reply_names_only_closed_classes(self):
        cases = [(cls, bare(cls)) for cls in builtin_exception_classes()
                 if not issubclass(cls, (StopIteration, StopAsyncIteration))]
        cases.append((errors.GovernanceError, errors.GovernanceError(ErrorCode.READ_BUSY)))
        for cls, exc in cases:
            async def action(exc=exc):
                raise exc

            with self.subTest(cls=cls.__name__):
                reply = json.loads(await run_structured("synthetic_operation_570", "", action))
                self.assertFalse(reply["success"])
                self.assertIn(reply["error"], CLOSED_LABELS | errors.CLIENT_ERROR_NAMES)
                if not issubclass(cls, errors.EngineeringServerError):
                    self.assertNotEqual(reply["error"], cls.__name__)

    async def test_every_engineering_exception_reaches_the_reply_by_name(self):
        """Q20 A at the reply boundary: each Engineering class outside the
        EngineeringServerError family that ``except Exception`` sees keeps
        its own name in FailureResponse.error. (A bare EngineeringServerError
        lacks the attributes its mapping reads; that family is covered above
        and by GovernanceError in the previous test.)"""

        classes = sorted((cls for cls in engineering_exception_classes()
                          if issubclass(cls, Exception) and not issubclass(cls, errors.EngineeringServerError)),
                         key=lambda cls: (cls.__name__, cls.__module__))
        self.assertGreaterEqual(len(classes), 130)
        for cls in classes:
            async def action(exc=bare(cls)):
                raise exc

            with self.subTest(cls=f"{cls.__module__}.{cls.__name__}"):
                reply = json.loads(await run_structured("synthetic_operation_570", "", action))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error"], cls.__name__)

    def test_the_audit_health_category_is_closed_and_the_log_keeps_the_class(self):
        with tempfile.TemporaryDirectory() as folder:
            # The log path is a directory inside the scratch folder, so the
            # writer's sibling "<path>.lock" stays inside it too.
            target = os.path.join(folder, "audit-target-570")
            os.mkdir(target)
            logger = AuditLogger(target, "synthetic-secret-570")
            with self.assertLogs(logger.logger, level="ERROR") as logs:
                self.assertFalse(logger.write({"event": "synthetic_event_570"}))
            self.assertEqual(logger.state()["last_error_category"], errors.IO_ERROR_CATEGORY)
            self.assertEqual(logs.records[0].safe_context["error_type"], "IsADirectoryError")
        self.assertFalse(os.path.exists(folder + ".lock"))

    def test_the_dependency_index_keeps_only_snake_case_categories(self):
        def fault(base, category):
            exc = base("synthetic detail 570")
            exc.category = category
            return exc

        self.assertEqual(dependency_index._failure_category(fault(RuntimeError, "connectivity_not_ready")),
                         "connectivity_not_ready")
        self.assertEqual(dependency_index._failure_category(TimeoutError()), errors.TIMEOUT_CATEGORY)
        for category in ("SyntheticClassName", "", None, 7, "x" * 65, "has space"):
            with self.subTest(category=category):
                self.assertEqual(dependency_index._failure_category(fault(RuntimeError, category)),
                                 ErrorCode.INTERNAL_SERVER_ERROR.value)

    def test_every_failure_reply_error_is_a_closed_name(self):
        """Class sweep: in every ``FailureResponse(...)`` of the package,
        ``error=`` is a string literal, a plain name, or a
        ``client_error_name(...)`` call, and never reads ``__name__`` or
        ``__class__``. Failure helpers that take the exception as a parameter
        (outside any ``except`` handler) are covered here, not by the
        handler sweep below. The plain names today (``error``,
        ``refusal_error`` in routing.py) are bound only to string literals."""

        bad, mapped, total = [], 0, 0
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                func = getattr(node, "func", None)
                if not (isinstance(node, ast.Call)
                        and (getattr(func, "id", None) or getattr(func, "attr", None)) == "FailureResponse"):
                    continue
                total += 1
                value = next((k.value for k in node.keywords if k.arg == "error"), None)
                where = f"{path.relative_to(PACKAGE).as_posix()}:{node.lineno}"
                if value is None:
                    bad.append(f"{where} no error=")
                    continue
                reads_class = any(isinstance(n, ast.Attribute) and n.attr in ("__name__", "__class__")
                                  for n in ast.walk(value))
                closed = ((isinstance(value, ast.Constant) and isinstance(value.value, str))
                          or isinstance(value, ast.Name)
                          or (isinstance(value, ast.Call)
                              and getattr(value.func, "id", None) == "client_error_name"))
                if reads_class or not closed:
                    bad.append(f"{where} {ast.unparse(value)}")
                elif isinstance(value, ast.Call):
                    mapped += 1
        self.assertEqual(bad, [])
        # Not vacuous: the sweep reached the mapped call sites (tool
        # framework, provider dispatch, analysis, compatibility, dashboard).
        self.assertGreaterEqual(mapped, 11)
        self.assertGreaterEqual(total, 30)

    def test_no_caught_exception_class_name_leaves_a_log_call(self):
        """Class sweep: inside every ``except ... as name`` handler of the
        package, ``type(name).__name__`` or ``name.__class__.__name__`` is read
        only within a ``log_event`` call."""

        def names_class_of(node, bound):
            if not (isinstance(node, ast.Attribute) and node.attr == "__name__"):
                return False
            target = node.value
            if isinstance(target, ast.Call) and getattr(target.func, "id", None) == "type":
                return bool(target.args) and getattr(target.args[0], "id", None) == bound
            return (isinstance(target, ast.Attribute) and target.attr == "__class__"
                    and getattr(target.value, "id", None) == bound)

        def in_log_call(node, parents):
            while node is not None:
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "log_event":
                    return True
                node = parents.get(node)
            return False

        leaks, logged = [], 0
        for path in sorted(PACKAGE.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
            for handler in ast.walk(tree):
                if not (isinstance(handler, ast.ExceptHandler) and handler.name):
                    continue
                for statement in handler.body:
                    for node in ast.walk(statement):
                        if names_class_of(node, handler.name):
                            if in_log_call(node, parents):
                                logged += 1
                            else:
                                leaks.append(f"{path.relative_to(PACKAGE).as_posix()}:{node.lineno}")
        self.assertEqual(leaks, [])
        # The log copies keep the class name (application.py, audit.py,
        # governance/service.py, governance/approval_notifications.py,
        # trace_snapshots/poller.py).
        self.assertGreaterEqual(logged, 5)


if __name__ == "__main__":
    unittest.main()
