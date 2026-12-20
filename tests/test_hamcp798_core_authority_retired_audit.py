"""HAMCP-798: a Core authority retirement is diagnosable after the fact.

Design: the 2.19.0 E2 note (Builder B), accepted by the architect with
E2-1 = B, E2-2 = A, E2-3 = A and E2-4 = B; the 2.18 load-design ruling Q6 and
the R3 compatibility rule. Every retirement writes one additive
``core_authority_retired`` audit record whose fields come from closed sets
(no exception text and no ``detail``), and ``get_server_health`` keeps the
last ``close_cause`` and time in the Core-authority ``recovery`` section.

``close_cause`` is one of five values. ``heartbeat_timeout`` is emitted only
for aiohttp's own client-heartbeat error, which today's watcher never
produces because it sets no heartbeat (E2-1 = B, disclosed); a peer "No PONG"
close reaches the watcher as ``transport_error`` or ``server_closed``.

The lifecycle watcher runs unchanged against synthetic aiohttp sessions; the
runtime runs against synthetic sources. No live Home Assistant and no real
credential.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import json
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import WSMessage, WSMsgType

from tests import test_ha_core_2026_9_integration as core_tests
from tests.support.core_gate import reconcile_through_gate
from ha_mcp_engineering.governance.record_inspection import _APPROVAL_EVENT
from ha_mcp_engineering.ha_core_readmission import CoreRuntime
from ha_mcp_engineering.ha_core_readmission import runtime as runtime_module
from ha_mcp_engineering.ha_core_readmission.observation import PROBE_FAILURE_DETAILS
from ha_mcp_engineering.ha_core_readmission.source import AiohttpCoreSnapshotSource
from ha_mcp_engineering.health import compact_health
from ha_mcp_engineering.tools.compatibility import audit_record_matches_event


LOGGER = "ha_mcp_engineering.core_authority"
EVENT = "core_authority_retired"
MODEL = "ha-core-authority-retirement-audit-v1"
CLOSE_CAUSES = {
    "heartbeat_timeout", "server_closed", "transport_error", "auth_failed", "other",
}
SUMMARY_KEYS = {
    "model", "reason", "close_cause", "generation", "admitted", "recovery_state", "at",
}
CAPABILITY = ("core.basic_rest_read",)
MARKER = "SYNTHETIC-798-EXCEPTION-MARKER"
VERSION = "2026.9.0"


# -- the lifecycle watcher -------------------------------------------------


class _WatcherSocket:
    """One lifecycle socket: the auth handshake, then one ``receive()``."""

    def __init__(self, *, responses=None, outcome=None, close_code=None,
                 handshake_error=None):
        self.responses = list(responses if responses is not None else [
            {"type": "auth_required"},
            {"type": "auth_ok", "ha_version": VERSION},
        ])
        self.outcome = outcome
        self.close_code = close_code
        self.handshake_error = handshake_error
        self.sent: list[dict] = []
        self.receive_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return None

    async def receive_json(self):
        if self.handshake_error is not None:
            raise self.handshake_error
        return self.responses.pop(0)

    async def send_json(self, value):
        self.sent.append(deepcopy(value))

    async def receive(self):
        self.receive_calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class _WatcherSession:
    def __init__(self, websocket, *, connect_error=None):
        self.websocket = websocket
        self.connect_error = connect_error
        self.connect_kwargs: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _tb):
        return None

    def ws_connect(self, _url, **kwargs):
        self.connect_kwargs.append(dict(kwargs))
        if self.connect_error is not None:
            raise self.connect_error
        return self.websocket


class WatcherCloseCause(unittest.IsolatedAsyncioTestCase):
    """The watcher names how its socket ended, from a closed set."""

    async def watch(self, websocket=None, *, expected=VERSION, connect_error=None):
        websocket = websocket or _WatcherSocket()
        source = AiohttpCoreSnapshotSource(core_tests.settings())
        attached: list[bool] = []
        self.session = _WatcherSession(websocket, connect_error=connect_error)
        with patch(
            "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
            return_value=self.session,
        ):
            cause = await source.wait_for_connection_change(
                expected, lambda: attached.append(True)
            )
        self.assertIn(cause, CLOSE_CAUSES)
        return cause, attached

    async def test_each_socket_ending_maps_to_one_close_cause(self):
        cases = {
            "close frame": (WSMessage(WSMsgType.CLOSE, 1001, ""), None, "server_closed"),
            "closing": (WSMessage(WSMsgType.CLOSING, None, None), None, "server_closed"),
            "clean eof": (WSMessage(WSMsgType.CLOSED, None, None), 1000, "server_closed"),
            "lost connection": (WSMessage(WSMsgType.CLOSED, None, None), 1006, "transport_error"),
            "client heartbeat": (
                WSMessage(WSMsgType.ERROR, aiohttp.ServerTimeoutError(
                    "No PONG received after 15.0 seconds"), None),
                1006, "heartbeat_timeout",
            ),
            "protocol error": (
                WSMessage(WSMsgType.ERROR, aiohttp.WebSocketError(1002, MARKER), None),
                1002, "transport_error",
            ),
            "other error": (WSMessage(WSMsgType.ERROR, ValueError(MARKER), None), 1006,
                            "transport_error"),
            "text frame": (WSMessage(WSMsgType.TEXT, '{"type": "event"}', None), None, "other"),
            "binary frame": (WSMessage(WSMsgType.BINARY, b"x", None), None, "other"),
            "unrecognized": (object(), None, "other"),
            "receive raises": (aiohttp.ClientConnectionError(MARKER), None, "transport_error"),
        }
        for name, (outcome, close_code, expected) in cases.items():
            with self.subTest(name):
                websocket = _WatcherSocket(outcome=outcome, close_code=close_code)
                cause, attached = await self.watch(websocket)
                self.assertEqual(cause, expected)
                self.assertEqual(attached, [True])
                self.assertEqual(websocket.receive_calls, 1)

    async def test_failures_before_attachment_map_to_one_close_cause(self):
        cases = {
            "auth_invalid": (_WatcherSocket(responses=[
                {"type": "auth_required"}, {"type": "auth_invalid", "message": MARKER},
            ]), None, "auth_failed"),
            "no auth_required": (_WatcherSocket(responses=[{"type": "auth_ok"}]), None, "other"),
            "version moved": (_WatcherSocket(responses=[
                {"type": "auth_required"}, {"type": "auth_ok", "ha_version": "2026.9.1"},
            ]), None, "other"),
            "handshake raises": (_WatcherSocket(handshake_error=RuntimeError(MARKER)), None,
                                 "transport_error"),
            "connect raises": (_WatcherSocket(), OSError(MARKER), "transport_error"),
        }
        for name, (websocket, connect_error, expected) in cases.items():
            with self.subTest(name):
                cause, attached = await self.watch(websocket, connect_error=connect_error)
                self.assertEqual(cause, expected)
                self.assertEqual(attached, [])
                self.assertEqual(websocket.receive_calls, 0)

    async def test_invalid_expected_version_is_other_without_a_connection(self):
        for expected in ("", "x" * 65, None):
            with self.subTest(expected=expected):
                with patch(
                    "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
                    side_effect=AssertionError("no connection expected"),
                ):
                    source = AiohttpCoreSnapshotSource(core_tests.settings())
                    cause = await source.wait_for_connection_change(expected, lambda: None)
                self.assertEqual(cause, "other")

    async def test_no_exception_text_in_the_close_cause(self):
        for outcome in (RuntimeError(MARKER), aiohttp.ClientConnectionError(MARKER),
                        WSMessage(WSMsgType.ERROR, ValueError(MARKER), None)):
            with self.subTest(outcome=type(outcome).__name__):
                cause, _attached = await self.watch(_WatcherSocket(outcome=outcome))
                self.assertNotIn(MARKER, cause)
                self.assertEqual(cause, "transport_error")

    async def test_the_watcher_sets_no_heartbeat_and_sends_only_auth(self):
        # E2-1 = B: no client heartbeat, so no new retirement trigger; the
        # watcher sends the auth message and nothing else (r1 F4).
        websocket = _WatcherSocket(outcome=WSMessage(WSMsgType.CLOSE, 1001, ""))
        cause, attached = await self.watch(websocket)
        self.assertEqual((cause, attached), ("server_closed", [True]))
        (kwargs,) = self.session.connect_kwargs
        self.assertIsNone(kwargs.get("heartbeat"))
        self.assertEqual([message.get("type") for message in websocket.sent], ["auth"])

    async def test_cancellation_still_propagates(self):
        websocket = _WatcherSocket(outcome=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self.watch(websocket)


# -- the runtime ------------------------------------------------------------


class _WatchedSource(core_tests._MutableSource):
    """A source whose lifecycle watcher the test ends with a chosen result."""

    def __init__(self, snapshot):
        super().__init__(snapshot)
        self.lost = asyncio.Event()
        self.cause: object = "server_closed"
        self.raise_after_attach: BaseException | None = None
        # Versions whose watcher ends before attaching, with this result.
        self.refuse: dict[str, object] = {}
        self.hang: set[str] = set()

    async def wait_for_connection_change(self, expected_version, on_attached):
        if expected_version in self.hang:
            await asyncio.Event().wait()
        if expected_version in self.refuse:
            result = self.refuse[expected_version]
            if isinstance(result, BaseException):
                raise result
            return result
        on_attached()
        await self.lost.wait()
        self.lost.clear()
        if self.raise_after_attach is not None:
            raise self.raise_after_attach
        return self.cause


class _RaisingMixin:
    """The production collector sees the source raise (r1 F1)."""

    raises: BaseException | None = None

    async def capture_core_snapshot(self):
        if self.raises is not None:
            raise self.raises
        return await super().capture_core_snapshot()


class _RaisingSource(_RaisingMixin, core_tests._MutableSource):
    pass


class _RaisingWatchedSource(_RaisingMixin, _WatchedSource):
    pass


# A probe exception, its bounded detail, and the close cause it names.
PROBE_CASES = {
    "authentication": (RuntimeError("core_probe_authentication_failed"), "auth_failed"),
    "connection": (aiohttp.ClientConnectionError(MARKER), "transport_error"),
    "os error": (OSError(MARKER), "transport_error"),
    "timeout": (TimeoutError(MARKER), "transport_error"),
    "reconnect exhausted": (
        RuntimeError("core_probe_websocket_reconnect_exhausted"), "transport_error"),
    "client error": (aiohttp.ClientError(MARKER), "other"),
    "http failure": (RuntimeError("core_probe_http_failure"), "other"),
    "auth protocol": (RuntimeError("core_probe_auth_protocol_invalid"), "other"),
    "malformed": (ValueError(MARKER), "other"),
    "unclassified": (RuntimeError(MARKER), "other"),
}


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0)


class RetirementAudit(unittest.IsolatedAsyncioTestCase):
    """One closed audit record per retirement, on every retirement site."""

    async def asyncSetUp(self):
        self.events: list[dict] = []
        self.sink_result: object = True
        self.lock_held_in_sink: list[bool] = []
        self.runtimes: list[CoreRuntime] = []

    async def asyncTearDown(self):
        for core in self.runtimes:
            task = core._connection_monitor_task
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def sink(self, event):
        core = self.runtimes[-1]
        self.lock_held_in_sink.append(core._lock._is_owned())
        self.events.append(deepcopy(event))
        if isinstance(self.sink_result, BaseException):
            raise self.sink_result
        return self.sink_result

    async def admit(self, source):
        core = CoreRuntime()
        self.runtimes.append(core)
        core.configure(object(), source=source, audit_sink=self.sink)
        await core.reconcile_once("startup")
        self.assertIsNotNone(core.acquire(CAPABILITY))
        return core

    def retired(self):
        return [event for event in self.events if event.get("event") == EVENT]

    def assert_record(self, record, *, reason, close_cause, admitted=True):
        self.assertEqual(set(record), {"event", "result_status", "analysis_summary"})
        self.assertEqual(record["event"], EVENT)
        self.assertEqual(record["result_status"], "withheld")
        summary = record["analysis_summary"]
        self.assertEqual(set(summary), SUMMARY_KEYS)
        self.assertEqual(summary["model"], MODEL)
        self.assertEqual(summary["reason"], reason)
        self.assertEqual(summary["close_cause"], close_cause)
        self.assertIsInstance(summary["generation"], int)
        self.assertIs(summary["admitted"], admitted)
        self.assertIn(summary["recovery_state"], runtime_module.CORE_RECOVERY_STATES)
        self.assertIsNotNone(datetime.fromisoformat(summary["at"]).tzinfo)

    async def lose_connection(self, core, source, cause):
        source.cause = cause
        source.lost.set()
        await _settle()
        self.assertFalse(core.initialized)
        self.assertIsNone(core.acquire(CAPABILITY))

    # -- the connection path (the lifecycle watcher ended) --

    async def test_connection_path_records_the_watcher_close_cause(self):
        for cause in sorted(CLOSE_CAUSES):
            with self.subTest(cause=cause):
                self.events.clear()
                source = _WatchedSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                with self.assertLogs(LOGGER, level="INFO") as logs:
                    await self.lose_connection(core, source, cause)
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason="core_connection_changed",
                                   close_cause=cause)
                log = [r for r in logs.records if getattr(r, "event", None) == EVENT]
                self.assertEqual(len(log), 1)
                self.assertEqual(log[0].safe_context["close_cause"], cause)
                self.assertEqual(log[0].safe_context["at"],
                                 retired[0]["analysis_summary"]["at"])

    async def test_runtime_validates_the_close_cause_against_the_closed_set(self):
        for value in ("SYNTHETIC-UNKNOWN-CAUSE", "Server_Closed", "", None, 7, MARKER):
            with self.subTest(value=value):
                self.events.clear()
                source = _WatchedSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                await self.lose_connection(core, source, value)
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assertEqual(retired[0]["analysis_summary"]["close_cause"], "other")
                self.assertEqual(
                    core.health_projection()["recovery"]["last_retirement_close_cause"],
                    "other",
                )

    def test_the_audit_record_validates_its_own_close_cause(self):
        # Defence in depth: the record builder re-validates even a context
        # that did not come through the retirement record.
        for value in ("SYNTHETIC-UNKNOWN-CAUSE", None, 7, MARKER):
            with self.subTest(value=value):
                record = CoreRuntime._retirement_audit_event({
                    "reason": MARKER, "close_cause": value,
                    "generation": 1, "admitted": "yes", "detail": MARKER,
                    "recovery_state": "retrying", "at": "2026-12-01T00:00:00+00:00",
                })
                summary = record["analysis_summary"]
                self.assertEqual(summary["close_cause"], "other")
                self.assertEqual(summary["reason"], "other")
                self.assertIs(summary["admitted"], False)
                self.assertNotIn(MARKER, repr(record))

    async def test_a_watcher_exception_leaves_no_text_anywhere(self):
        source = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        source.raise_after_attach = RuntimeError(MARKER)
        with self.assertLogs(LOGGER, level="INFO") as logs:
            await self.lose_connection(core, source, "server_closed")
        retired = self.retired()
        self.assertEqual(len(retired), 1)
        self.assert_record(retired[0], reason="core_connection_changed",
                           close_cause="transport_error")
        texts = [json.dumps(self.events, default=str),
                 json.dumps(core.health_projection(), default=str),
                 json.dumps(core.health_snapshot(), default=str)]
        texts += [r.getMessage() + json.dumps(getattr(r, "safe_context", {}), default=str)
                  for r in logs.records]
        for text in texts:
            self.assertNotIn(MARKER, text)

    async def test_a_direct_request_validates_its_reason_and_close_cause(self):
        # r1 F2: the record builder, not only its callers, holds both closed
        # sets; nothing a caller passes reaches the log, audit or health.
        source = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        with self.assertLogs(LOGGER, level="INFO") as logs:
            core.request_reconciliation(
                connection_changed=True, reason=MARKER, close_cause=MARKER
            )
        (record,) = self.retired()
        self.assert_record(record, reason="other", close_cause="other")
        (log,) = [r for r in logs.records if getattr(r, "event", None) == EVENT]
        self.assertEqual(log.safe_context["reason"], "other")
        self.assertEqual(log.safe_context["close_cause"], "other")
        self.assertEqual(
            core.health_projection()["recovery"]["last_retirement_close_cause"], "other"
        )
        texts = [json.dumps(self.events, default=str),
                 json.dumps(core.health_projection(), default=str),
                 json.dumps(core.health_snapshot(), default=str)]
        texts += [r.getMessage() + json.dumps(getattr(r, "safe_context", {}), default=str)
                  for r in logs.records]
        for text in texts:
            self.assertNotIn(MARKER, text)

    async def test_an_unhashable_reason_or_close_cause_is_other(self):
        # agy r2 L1: an unhashable value is refused by type before the set
        # lookup, so it cannot raise in the record builder mid-retirement.
        source = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        core.request_reconciliation(
            connection_changed=True, reason=[MARKER], close_cause={MARKER: 1}
        )
        (record,) = self.retired()
        self.assert_record(record, reason="other", close_cause="other")
        self.assertEqual(
            core.health_projection()["recovery"]["last_retirement_close_cause"], "other"
        )

    # -- a raising probe (the production collector path, r1 F1) --

    def test_the_probe_close_cause_map_is_closed_and_conservative(self):
        mapping = runtime_module._PROBE_CLOSE_CAUSES
        self.assertEqual(mapping, {
            "core_probe_authentication_failed": "auth_failed",
            "core_probe_connection_failed": "transport_error",
            "core_probe_timeout": "transport_error",
            "core_probe_websocket_reconnect_exhausted": "transport_error",
        })
        self.assertLessEqual(set(mapping), set(PROBE_FAILURE_DETAILS))
        self.assertLessEqual(set(mapping.values()), CLOSE_CAUSES)

    async def assert_probe_retirement(self, source_type, reason):
        for name, (exc, cause) in PROBE_CASES.items():
            with self.subTest(name=name):
                self.events.clear()
                source = source_type(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                source.raises = exc
                with self.assertLogs(LOGGER, level="INFO") as logs:
                    await core.reconcile_once("periodic")
                    await _settle()
                self.assertIsNone(core.acquire(CAPABILITY))
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason=reason, close_cause=cause)
                self.assertEqual(
                    core.health_projection()["recovery"]["last_retirement_close_cause"],
                    cause,
                )
                texts = [json.dumps(self.events, default=str),
                         json.dumps(core.health_snapshot(), default=str)]
                texts += [r.getMessage()
                          + json.dumps(getattr(r, "safe_context", {}), default=str)
                          for r in logs.records]
                for text in texts:
                    self.assertNotIn(MARKER, text)

    async def test_a_raising_probe_names_its_close_cause_with_a_watcher(self):
        await self.assert_probe_retirement(
            _RaisingWatchedSource, "core_lifecycle_monitor_unavailable"
        )

    async def test_a_raising_probe_names_its_close_cause_without_a_watcher(self):
        await self.assert_probe_retirement(_RaisingSource, "core_observation_unavailable")

    # -- the monitor-unavailable path (:906) --

    async def test_incomplete_observation_maps_its_reason(self):
        cases = {"authenticated": ("authentication_failed", "auth_failed"),
                 "connected": ("transport_unavailable", "transport_error")}
        for field, (_observation_reason, cause) in cases.items():
            with self.subTest(field=field):
                self.events.clear()
                source = _WatchedSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                source.snapshot = {**source.snapshot, field: False}
                await core.reconcile_once("periodic")
                await _settle()
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason="core_lifecycle_monitor_unavailable",
                                   close_cause=cause)

    async def test_a_watcher_that_never_attaches_retires_nothing_more(self):
        # With ADMITTED authority, a version move has already retired it
        # before a new watcher attaches (``core_observed_version_changed``,
        # ``other``). The watcher's refusal (``auth_failed``) or attach
        # timeout then finds nothing to retire: exactly one record. The
        # unadmitted case is the next test.
        for mode in ("refuse", "hang"):
            with self.subTest(mode=mode):
                self.events.clear()
                source = _WatchedSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                source.snapshot = core_tests._core_2026_9_snapshot(version="2026.9.1")
                if mode == "refuse":
                    source.refuse["2026.9.1"] = "auth_failed"
                else:
                    source.hang.add("2026.9.1")
                with patch.object(
                    runtime_module, "CORE_MONITOR_ATTACHMENT_TIMEOUT_SECONDS", 0.01
                ):
                    await core.reconcile_once("periodic")
                await _settle()
                self.assertIsNone(core.acquire(CAPABILITY))
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason="core_observed_version_changed",
                                   close_cause="other")
                self.assertEqual(
                    core.health_projection()["recovery"]["last_retirement_close_cause"],
                    "other",
                )

    async def test_an_unadmitted_generation_keeps_the_never_attached_watcher_cause(self):
        # r1 F6: with no registry, a version move retires only admitted
        # authority. A published but unadmitted generation is then retired
        # here, by the watcher that never attached, with that watcher's own
        # cause. An attach timeout names no cause (``other``).
        cases = {
            "refused": ("auth_failed", "auth_failed"),
            "closed": ("server_closed", "server_closed"),
            "raised": (RuntimeError(MARKER), "transport_error"),
            "unknown": (MARKER, "other"),
            "timeout": (None, "other"),
        }
        for name, (result, cause) in cases.items():
            with self.subTest(name=name):
                self.events.clear()
                snapshot = core_tests._core_2026_9_snapshot()
                snapshot["capability_evidence"] = []
                source = _WatchedSource(snapshot)
                core = CoreRuntime()
                self.runtimes.append(core)
                core.configure(object(), source=source, audit_sink=self.sink)
                await core.reconcile_once("startup")
                self.assertTrue(core.initialized)
                self.assertIsNone(core.acquire(CAPABILITY))
                moved = core_tests._core_2026_9_snapshot(version="2026.9.1")
                moved["capability_evidence"] = []
                source.snapshot = moved
                if result is None:
                    source.hang.add("2026.9.1")
                else:
                    source.refuse["2026.9.1"] = result
                with patch.object(
                    runtime_module, "CORE_MONITOR_ATTACHMENT_TIMEOUT_SECONDS", 0.01
                ):
                    await core.reconcile_once("periodic")
                await _settle()
                self.assertFalse(core.initialized)
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason="core_lifecycle_monitor_unavailable",
                                   close_cause=cause, admitted=False)
                self.assertEqual(
                    core.health_projection()["recovery"]["last_retirement_close_cause"],
                    cause,
                )
                self.assertNotIn(MARKER, json.dumps(self.events, default=str))

    # -- the publication path (:1264, no lifecycle watcher) --

    async def test_publication_path_maps_its_observation_reason(self):
        cases = {"authenticated": ("authentication_failed", "auth_failed"),
                 "connected": ("transport_unavailable", "transport_error")}
        for field, (reason, cause) in cases.items():
            with self.subTest(field=field):
                self.events.clear()
                source = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                source.snapshot = {**source.snapshot, field: False}
                await core.reconcile_once("periodic")
                retired = self.retired()
                self.assertEqual(len(retired), 1)
                self.assert_record(retired[0], reason=reason, close_cause=cause)

    async def test_publication_path_other_reasons_are_other(self):
        source = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        source.snapshot = core_tests._core_2026_9_snapshot(session_id="moved-session")
        source.snapshot["websocket_get_config"] = {"version": "2026.9.1"}
        await core.reconcile_once("periodic")
        retired = self.retired()
        self.assertEqual(len(retired), 1)
        summary = retired[0]["analysis_summary"]
        self.assertNotIn(summary["reason"], {"authentication_failed", "transport_unavailable"})
        self.assertEqual(summary["close_cause"], "other")

    # -- the material path (:1776) --

    async def test_material_retirement_is_other(self):
        source = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        self.assertTrue(core._retire_observed_version_change("2026.9.9"))
        retired = self.retired()
        self.assertEqual(len(retired), 1)
        self.assert_record(retired[0], reason="core_observed_version_changed",
                           close_cause="other")

    async def test_a_published_but_unadmitted_generation_records_admitted_false(self):
        # No capability evidence: generation 1 is published with every
        # capability withheld, so retiring it retires no admitted authority.
        snapshot = core_tests._core_2026_9_snapshot()
        snapshot["capability_evidence"] = []
        core = CoreRuntime()
        self.runtimes.append(core)
        core.configure(object(), source=core_tests._MutableSource(snapshot),
                       audit_sink=self.sink)
        await core.reconcile_once("startup")
        self.assertTrue(core.initialized)
        self.assertIsNone(core.acquire(CAPABILITY))
        core.request_reconciliation(connection_changed=True, close_cause="server_closed")
        retired = self.retired()
        self.assertEqual(len(retired), 1)
        self.assert_record(retired[0], reason="core_connection_changed",
                           close_cause="server_closed", admitted=False)

    @staticmethod
    def registry(selection_token):
        """A synthetic enabled registry whose selection token the test moves."""

        return SimpleNamespace(
            enabled=True, selection_token=selection_token, snapshot=lambda: {},
            probe_profile_for=runtime_module.compiled_probe_profile,
        )

    async def test_registry_authority_change_is_recorded_outside_the_lock(self):
        # r1 F3: the registry site writes its record, outside the lock.
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        core._published_registry_token = "synthetic-token-a"
        token = {"value": "synthetic-token-a"}
        with patch.object(core, "_release_registry",
                          self.registry(lambda _version: token["value"])):
            core._sync_registry_authority()  # unchanged: nothing retires
            self.assertEqual(self.retired(), [])
            self.assertIsNotNone(core.acquire(CAPABILITY))
            token["value"] = "synthetic-token-b"
            with self.assertLogs(LOGGER, level="INFO") as logs:
                core._sync_registry_authority()
        (record,) = self.retired()
        self.assert_record(record, reason="core_registry_authority_changed",
                           close_cause="other")
        (log,) = [r for r in logs.records if getattr(r, "event", None) == EVENT]
        self.assertEqual(log.safe_context["reason"], "core_registry_authority_changed")
        recovery = core.health_projection()["recovery"]
        self.assertEqual(recovery["last_retirement_close_cause"], "other")
        self.assertEqual(recovery["last_retirement_at"], record["analysis_summary"]["at"])
        self.assertIsNone(core.acquire(CAPABILITY))
        self.assertEqual(set(self.lock_held_in_sink), {False})

    async def test_a_registry_move_during_semantic_evidence_is_audited_outside_the_lock(self):
        # r1 F5: the registry moves between the entry check and the locked
        # window. The evidence is refused and counted as before; the
        # retirement is logged and audited after the lock is released.
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        core._published_registry_token = "synthetic-token-a"
        failures = core.health_snapshot()["counters"]["lease_failures"]
        authority = SimpleNamespace(capability_ids=("core.dependency_helper_planning",))
        # The entry check sees the published token; every later read is moved.
        tokens = ["synthetic-token-a"]
        with patch.object(core, "_release_registry", self.registry(
            lambda _version: tokens.pop() if tokens else "synthetic-token-b"
        )):
            self.assertIsNone(core.dependency_semantic_evidence(authority, ()))
        (record,) = self.retired()
        self.assert_record(record, reason="core_registry_authority_changed",
                           close_cause="other")
        self.assertEqual(set(self.lock_held_in_sink), {False})
        self.assertEqual(
            core.health_snapshot()["counters"]["lease_failures"], failures + 1
        )
        self.assertIsNone(core.acquire(CAPABILITY))

    async def committed_planning(self, core):
        planning = ("core.dependency_helper_planning",)
        authority = core.acquire(planning)
        self.assertIsNotNone(authority)
        commits = core.consume(authority)
        self.assertTrue(commits)
        return authority, commits

    async def test_semantic_evidence_requires_the_committed_authority(self):
        # agy r2 F1: the locked authority check in the evidence window. The
        # registry does not move, so only that check can refuse.
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        core._published_registry_token = "synthetic-token-a"
        with patch.object(core, "_release_registry",
                          self.registry(lambda _version: "synthetic-token-a")):
            authority, commits = await self.committed_planning(core)
            evidence = core.dependency_semantic_evidence(authority, commits)
            self.assertIsNotNone(evidence)
            self.assertTrue(evidence.matches(authority.core_version))
            failures = core.health_snapshot()["counters"]["lease_failures"]
            self.assertIsNone(core.dependency_semantic_evidence(authority, ()))
            self.assertEqual(
                core.health_snapshot()["counters"]["lease_failures"], failures + 1
            )
        self.assertEqual(self.retired(), [])

    async def test_semantic_evidence_requires_the_planning_capability(self):
        # agy r3 L1: only a committed planning authority gets evidence. Every
        # other authority is refused without a lease failure or retirement.
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        core._published_registry_token = "synthetic-token-a"
        with patch.object(core, "_release_registry",
                          self.registry(lambda _version: "synthetic-token-a")):
            for capabilities in (
                CAPABILITY,
                ("core.template_semantics",),
                ("core.dependency_helper_planning", "core.template_semantics"),
            ):
                with self.subTest(capabilities=capabilities):
                    authority = core.acquire(capabilities)
                    self.assertIsNotNone(authority)
                    commits = core.consume(authority)
                    self.assertTrue(commits)
                    failures = core.health_snapshot()["counters"]["lease_failures"]
                    self.assertIsNone(core.dependency_semantic_evidence(authority, commits))
                    self.assertEqual(
                        core.health_snapshot()["counters"]["lease_failures"], failures
                    )
                    core.finish(commits)
            authority, commits = await self.committed_planning(core)
            self.assertIsNotNone(core.dependency_semantic_evidence(authority, commits))
        self.assertEqual(self.retired(), [])

    async def test_a_registry_move_at_the_evidence_check_is_audited_outside_the_lock(self):
        # agy r2 (r1 F5, second window): the registry moves after the locked
        # authority check, when the new evidence is checked. The evidence is
        # refused; the retirement is logged and audited outside the lock.
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        core._published_registry_token = "synthetic-token-a"
        tokens = ["synthetic-token-a"]
        with patch.object(core, "_release_registry", self.registry(
            lambda _version: tokens[0] if tokens else "synthetic-token-b"
        )):
            authority, commits = await self.committed_planning(core)
            # The entry check and the locked check see the published token;
            # every later read is moved.
            tokens[:] = ["synthetic-token-a", "synthetic-token-a"]
            core._release_registry.selection_token = (
                lambda _version: tokens.pop() if tokens else "synthetic-token-b"
            )
            self.assertIsNone(core.dependency_semantic_evidence(authority, commits))
        (record,) = self.retired()
        self.assert_record(record, reason="core_registry_authority_changed",
                           close_cause="other")
        self.assertEqual(set(self.lock_held_in_sink), {False})
        self.assertIsNone(core.acquire(CAPABILITY))

    # -- no record without a retirement --

    async def test_no_record_without_a_retirement(self):
        source = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        for _ in range(3):
            await core.reconcile_once("periodic")
        core.request_reconciliation()  # a wake, not a connection change
        await core.reconcile_once("periodic")
        self.assertEqual(self.retired(), [])
        await self.lose_connection(core, source, "server_closed")
        self.assertEqual(len(self.retired()), 1)
        # Restoration through the full gate writes no retirement record.
        await reconcile_through_gate(core)
        await _settle()
        self.assertIsNotNone(core.acquire(CAPABILITY))
        for _ in range(2):
            await core.reconcile_once("periodic")
        self.assertEqual(len(self.retired()), 1)

    # -- old readers ignore the new event --

    async def test_existing_readers_ignore_the_new_event(self):
        source = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        before = [event for event in self.events if event.get("event") != EVENT]
        await self.lose_connection(core, source, "server_closed")
        (record,) = self.retired()
        for name in ("home_assistant_core_authority_reconciled",
                     "home_assistant_core_authority_reconciliation_failed"):
            self.assertFalse(audit_record_matches_event(record, name))
        self.assertTrue(audit_record_matches_event(record, EVENT))
        self.assertIsNone(_APPROVAL_EVENT.search(record["event"]))
        # The existing records are unchanged in name and shape.
        self.assertEqual([e["event"] for e in before],
                         ["home_assistant_core_authority_reconciled"])
        self.assertEqual(before[0]["analysis_summary"]["model"],
                         runtime_module.RECONCILED_AUDIT_MODEL)

    # -- health: the last close cause and time --

    async def test_health_keeps_the_last_close_cause_and_time(self):
        source = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        recovery = core.health_projection()["recovery"]
        self.assertIsNone(recovery["last_retirement_close_cause"])
        self.assertIsNone(recovery["last_retirement_at"])
        await self.lose_connection(core, source, "transport_error")
        await reconcile_through_gate(core)
        await _settle()
        self.assertIsNotNone(core.acquire(CAPABILITY))
        await self.lose_connection(core, source, "server_closed")
        first, second = self.retired()
        recovery = core.health_projection()["recovery"]
        self.assertEqual(recovery["last_retirement_close_cause"], "server_closed")
        self.assertEqual(recovery["last_retirement_at"], second["analysis_summary"]["at"])
        self.assertNotEqual(first["analysis_summary"]["close_cause"],
                            recovery["last_retirement_close_cause"])
        full = {"home_assistant_core_authority": core.health_projection()}
        self.assertEqual(
            compact_health(full)["home_assistant_core_authority"]["recovery"],
            full["home_assistant_core_authority"]["recovery"],
        )
        self.assertEqual(core.health_snapshot()["recovery"], recovery)

    async def test_health_fields_carry_across_configure(self):
        source = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(source)
        await self.lose_connection(core, source, "transport_error")
        (record,) = self.retired()
        core.configure(object(), source=_WatchedSource(core_tests._core_2026_9_snapshot()),
                       audit_sink=self.sink)
        recovery = core.health_projection()["recovery"]
        self.assertEqual(recovery["last_retirement_close_cause"], "transport_error")
        self.assertEqual(recovery["last_retirement_at"], record["analysis_summary"]["at"])
        fresh = CoreRuntime()
        fresh.configure(object(), source=_WatchedSource(core_tests._core_2026_9_snapshot()))
        self.assertIsNone(fresh.health_projection()["recovery"]["last_retirement_close_cause"])

    # -- the sink --

    async def test_sink_failure_is_counted_and_never_raised(self):
        for result in (RuntimeError(MARKER), False):
            with self.subTest(result=type(result).__name__):
                self.events.clear()
                source = _WatchedSource(core_tests._core_2026_9_snapshot())
                core = await self.admit(source)
                failures = core.health_snapshot()["counters"]["audit_write_failures"]
                self.sink_result = result
                await self.lose_connection(core, source, "server_closed")
                self.sink_result = True
                self.assertEqual(len(self.retired()), 1)
                self.assertEqual(
                    core.health_snapshot()["counters"]["audit_write_failures"], failures + 1
                )
                self.assertEqual(
                    core.health_projection()["recovery"]["last_retirement_close_cause"],
                    "server_closed",
                )

    async def test_sink_runs_outside_the_runtime_lock(self):
        # One retirement on each site; the sink never runs under the lock.
        watched = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(watched)
        await self.lose_connection(core, watched, "server_closed")
        watched = _WatchedSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(watched)
        watched.snapshot = {**watched.snapshot, "authenticated": False}
        await core.reconcile_once("periodic")
        await _settle()
        plain = core_tests._MutableSource(core_tests._core_2026_9_snapshot())
        core = await self.admit(plain)
        plain.snapshot = {**plain.snapshot, "authenticated": False}
        await core.reconcile_once("periodic")
        core = await self.admit(core_tests._MutableSource(core_tests._core_2026_9_snapshot()))
        self.assertTrue(core._retire_observed_version_change("2026.9.9"))
        self.assertEqual(len(self.retired()), 4)
        self.assertEqual(set(self.lock_held_in_sink), {False})


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main()
