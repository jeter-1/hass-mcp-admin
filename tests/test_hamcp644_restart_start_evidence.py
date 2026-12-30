"""HAMCP-644 / D24: Home Assistant restart proof from Core's own start entry.

Core 2026.12.0 never answers the restart call, so a response cannot be the
proof.  The proof is the durable one-dispatch intent, an observed outage, and
Core's own ``homeassistant`` "started" logbook entry later than that intent.
Offline: a fake REST serves the logbook; every other read serves ``/config``.
A busy or malformed window is ``unverified``, never a pass.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeProviderEvidence,
)
from ha_mcp_engineering.clients import logbook  # noqa: E402
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.f3.operational_observability import (  # noqa: E402
    OperationalMetrics,
)
from ha_mcp_engineering.f3.operational_strategies import (  # noqa: E402
    HomeAssistantRestartOperationStrategy,
)
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    START_EVIDENCE_MAX_ENTRIES,
    START_EVIDENCE_MAX_MATCHES,
    OperationalLifecycleGateway,
)
from tests.test_beta_observability import settings  # noqa: E402

SENT = datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc)
INTENT = SENT - timedelta(seconds=2)
DEADLINE = SENT + timedelta(seconds=240)
CONFIG = {"location_name": "Test Home", "version": "2026.12.0"}
RUNTIME = {
    "server_version": "2.4.2-beta.20",
    "build_sha": "a" * 40,
    "registered_tool_count": 74,
    "engineering_tool_count": 48,
    "delegated_tool_count": 26,
    "governance_storage_status": "healthy",
    "governance_plan_count": 1,
    "audit_storage_status": "healthy",
    "audit_write_failures": 0,
    "dependency_index_state": "valid",
    "dependency_prewarm_state": "complete",
    "upstream_version": "7.14.2",
    "upstream_catalog_fingerprint": "catalog-fingerprint",
    "upstream_admission_status": "admitted_exact",
    "fallback_count": 0,
}


def started(seconds, **overrides):
    value = {
        "domain": "homeassistant",
        "message": "started",
        "name": "Home Assistant",
        "when": (SENT + timedelta(seconds=seconds)).isoformat(),
    }
    value.update(overrides)
    return value


_DEFAULT = object()


class FakeRest:
    """Serves the logbook as the bounded ``raw`` text the real client returns."""

    def __init__(self, logbook=_DEFAULT, failure=None):
        self.logbook = [started(60)] if logbook is _DEFAULT else logbook
        self.failure = failure
        self.logbook_reads = []
        self.logbook_kwargs = []
        self.config_reads = 0

    async def request(self, method, path, *args, **kwargs):
        path = str(path)
        if path.startswith("/logbook/"):
            self.logbook_reads.append((method, path))
            self.logbook_kwargs.append(kwargs)
            if self.failure is not None:
                raise self.failure
            if isinstance(self.logbook, str):
                return self.logbook
            return json.dumps(self.logbook)
        self.config_reads += 1
        return dict(CONFIG)


class Native:
    """The native client; its probe is code-owned evidence, not a read."""

    async def probe(self, operation):
        return NativeProviderEvidence(operation)


def gateway(rest):
    async def valid():
        return {"status": "valid"}

    instance = OperationalLifecycleGateway(
        rest,
        None,
        configuration_validator=lambda: None,
        runtime_snapshot=lambda: deepcopy(RUNTIME),
        process_instance_id="process",
        native=Native(),
    )
    instance.configuration_validation = valid
    return instance


def baseline():
    return {
        "home_assistant": dict(CONFIG),
        "runtime": deepcopy(RUNTIME),
    }


def run(coro):
    return asyncio.run(coro)


def start_read(rest):
    return run(
        gateway(rest).read_home_assistant_start_evidence(SENT, DEADLINE)
    )


def verify(rest, **overrides):
    arguments = {
        "baseline": baseline(),
        "restart_dispatch_confirmed": True,
        "authoritative_outage_observed": True,
        "outage_observation_window_open": False,
        "outage_observation_deadline": DEADLINE.isoformat(),
        "restart_window_start": SENT.isoformat(),
    }
    arguments.update(overrides)
    return run(gateway(rest).verify_home_assistant_restart(**arguments))


class StartEvidenceReadTests(unittest.TestCase):
    def test_entry_after_the_send_is_found(self):
        result = start_read(FakeRest([started(60)]))
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["match_count"], 1)
        self.assertEqual(
            result["started_at"], (SENT + timedelta(seconds=60)).isoformat()
        )

    def test_entry_before_the_send_is_not_counted(self):
        result = start_read(FakeRest([started(-300), started(0)]))
        self.assertEqual(result["status"], "absent")
        self.assertEqual(result["match_count"], 0)

    def test_missing_start_entry_is_absent(self):
        other = {"domain": "light", "message": "turned on", "entity_id": "light.a",
                 "when": (SENT + timedelta(seconds=5)).isoformat()}
        for logbook in ([], [other]):
            with self.subTest(logbook=logbook):
                self.assertEqual(start_read(FakeRest(logbook))["status"], "absent")

    def test_only_the_exact_core_start_shape_counts(self):
        # Core's start entry has no ``entity_id`` key at all.  A present key,
        # even a falsy or non-string one, is a different row, never a start.
        near_misses = (
            started(60, domain="automation"),
            started(60, message="Started"),
            started(60, message="started up"),
            started(60, entity_id="sensor.uptime"),
            started(60, entity_id=False),
            started(60, entity_id=None),
            started(60, entity_id=""),
            started(60, entity_id=0),
            started(60, entity_id=[]),
        )
        for entry in near_misses:
            with self.subTest(entry=entry):
                self.assertEqual(start_read(FakeRest([entry]))["status"], "absent")

    def test_the_window_is_after_the_send_and_not_after_the_deadline(self):
        cases = (
            (0, "absent"),                       # exactly the send: not after it
            (0.000001, "found"),
            (240, "found"),                      # exactly the deadline: inside
            (240.000001, "absent"),
            (245, "absent"),                     # after the deadline: not this restart
        )
        for seconds, status in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(
                    start_read(FakeRest([started(seconds)]))["status"], status
                )

    def test_a_late_start_cannot_verify_a_restart(self):
        late = (DEADLINE + timedelta(minutes=1) - SENT).total_seconds()
        result = verify(FakeRest([started(late)]))
        self.assertEqual(result["status"], "pending")
        self.assertIn("restart_evidence", result["mismatch_fields"])

    def test_out_of_window_entries_are_ignored_not_malformed(self):
        entries = [started(-5), started(1000), started(60)]
        result = start_read(FakeRest(entries))
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["match_count"], 1)

    def test_a_matching_entry_with_a_bad_time_is_unverified(self):
        for when in (None, "x", 5, "2026-12-08T10:01:00"):
            with self.subTest(when=when):
                result = start_read(FakeRest([started(60), started(70, when=when)]))
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], "malformed")

    def test_duplicate_starts_use_the_earliest(self):
        result = start_read(FakeRest([started(90), started(60), started(75)]))
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["match_count"], 3)
        self.assertEqual(
            result["started_at"], (SENT + timedelta(seconds=60)).isoformat()
        )

    def test_too_many_starts_are_unverified(self):
        entries = [started(10 + n) for n in range(START_EVIDENCE_MAX_MATCHES + 1)]
        result = start_read(FakeRest(entries))
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "too_many_matches")

    def test_oversize_window_is_unverified(self):
        entries = [started(60)] + [
            {"domain": "sensor", "message": "changed", "entity_id": "sensor.a",
             "when": (SENT + timedelta(seconds=5)).isoformat()}
        ] * START_EVIDENCE_MAX_ENTRIES
        result = start_read(FakeRest(entries))
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "oversize")

    def test_window_at_the_size_limit_is_still_read(self):
        entries = [started(60)] + [
            {"domain": "sensor", "message": "changed", "entity_id": "sensor.a",
             "when": (SENT + timedelta(seconds=5)).isoformat()}
        ] * (START_EVIDENCE_MAX_ENTRIES - 1)
        self.assertEqual(start_read(FakeRest(entries))["status"], "found")

    def test_malformed_replies_are_unverified(self):
        cases = (
            {"not": "a list"},
            "text",
            "",
            None,
            [started(60), "not an object"],
            [started(60, when="not a time")],
            [started(60, when=None)],
            [started(60, when="2026-12-08T10:01:00")],  # no timezone
            '[{"domain": "homeassistant", "message": "started", "message": "x"}]',
            "[NaN]",
        )
        for logbook in cases:
            with self.subTest(logbook=logbook):
                result = start_read(FakeRest(logbook))
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], "malformed")

    def test_the_read_uses_the_bounded_logbook_transport(self):
        rest = FakeRest([started(60)])
        start_read(rest)
        self.assertEqual(len(rest.logbook_kwargs), 1)
        self.assertIs(rest.logbook_kwargs[0].get("logbook_read"), True)
        self.assertIs(rest.logbook_kwargs[0].get("raw"), True)

    def test_a_transport_limit_is_oversize_and_an_invalid_body_is_malformed(self):
        oversize = GovernanceError(
            ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED,
            details={"reason": "response_bytes", "endpoint_category": "logbook"},
        )
        invalid = HomeAssistantApiError(details={"endpoint_category": "logbook"})
        for failure, reason in ((oversize, "oversize"), (invalid, "malformed")):
            with self.subTest(reason=reason):
                rest = FakeRest(failure=failure)
                result = run(
                    gateway(rest).read_home_assistant_start_evidence(SENT, DEADLINE)
                )
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], reason)
                self.assertEqual(len(rest.logbook_reads), 1)

    def test_one_unfiltered_read_and_never_a_retry(self):
        rest = FakeRest([started(60)])
        start_read(rest)
        self.assertEqual(len(rest.logbook_reads), 1)
        method, path = rest.logbook_reads[0]
        self.assertEqual(method, "GET")
        self.assertIn("end_time=", path)
        self.assertNotIn("entity", path)

    def test_a_failing_read_is_not_retried(self):
        for failure in (
            AuthorizationError("denied"),
            HomeAssistantTimeoutError("slow"),
            HomeAssistantUnavailableError(),
            HomeAssistantApiError(details={"status": 503}),
            HomeAssistantApiError(details={"status": 500}),
        ):
            with self.subTest(failure=type(failure).__name__):
                rest = FakeRest(failure=failure)
                result = verify(rest)
                self.assertEqual(len(rest.logbook_reads), 1)
                self.assertEqual(result["status"], "pending")
                self.assertIn("restart_evidence", result["mismatch_fields"])
                evidence = result["evidence"]["restart_start_evidence"]
                self.assertEqual(evidence["status"], "unverified")


class RestartVerificationTests(unittest.TestCase):
    def test_outage_plus_later_start_entry_verifies(self):
        result = verify(FakeRest([started(60)]))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["mismatch_fields"], [])
        self.assertIn(
            "home_assistant_start_logbook_entry",
            result["evidence"]["restart_evidence_sources"],
        )
        self.assertIs(result["evidence"]["redispatch_performed"], False)

    def test_missing_or_early_start_entry_stays_pending(self):
        for logbook in ([], [started(-60)], [started(60, domain="light")]):
            with self.subTest(logbook=logbook):
                result = verify(FakeRest(logbook))
                self.assertEqual(result["status"], "pending")
                self.assertIn("restart_evidence", result["mismatch_fields"])
                self.assertNotIn(
                    "home_assistant_start_logbook_entry",
                    result["evidence"]["restart_evidence_sources"],
                )

    def test_a_busy_window_is_unverified_never_a_pass(self):
        busy = [started(60)] * (START_EVIDENCE_MAX_MATCHES + 1)
        result = verify(FakeRest(busy))
        self.assertEqual(result["status"], "pending")
        self.assertIn("restart_evidence", result["mismatch_fields"])

    def test_no_outage_or_no_send_means_no_logbook_read(self):
        for overrides in (
            {"authoritative_outage_observed": False,
             "outage_observation_window_open": True},
            {"restart_dispatch_confirmed": False},
        ):
            with self.subTest(overrides=overrides):
                rest = FakeRest([started(60)])
                result = verify(rest, **overrides)
                self.assertEqual(rest.logbook_reads, [])
                self.assertEqual(result["status"], "pending")

    def test_an_unavailable_window_is_unverified(self):
        for overrides in (
            {"restart_window_start": None},
            {"outage_observation_deadline": None},
            {"restart_window_start": "garbage"},
            {"outage_observation_deadline": SENT.isoformat()},
        ):
            with self.subTest(overrides=overrides):
                rest = FakeRest([started(60)])
                result = verify(rest, **overrides)
                self.assertEqual(rest.logbook_reads, [])
                self.assertEqual(result["status"], "pending")
                self.assertEqual(
                    result["evidence"]["restart_start_evidence"]["reason"],
                    "window_unavailable",
                )

    def test_identity_drift_still_blocks_a_found_entry(self):
        drifted = baseline()
        drifted["home_assistant"]["location_name"] = "Other Home"
        result = verify(FakeRest([started(60)]), baseline=drifted)
        self.assertEqual(result["status"], "pending")
        self.assertNotEqual(result["mismatch_fields"], [])


class RealTransportTests(unittest.IsolatedAsyncioTestCase):
    """The start-entry read through the real REST client against a fake server.

    The fake is the only thing replaced: the bounded logbook transport (byte
    cap, identity encoding, no redirect, no reconnect retry) is the real code.
    """

    async def asyncSetUp(self):
        self.calls = 0
        self.mode = "ok"
        self.queries = []
        app = web.Application()

        async def serve(request):
            self.calls += 1
            self.queries.append(request.query_string)
            if self.mode == "disconnect":
                request.transport.close()
                return web.Response()
            if self.mode == "redirect":
                raise web.HTTPFound("/api/logbook/repeated")
            if self.mode == "encoded":
                return web.Response(
                    body=gzip.compress(json.dumps([started(60)]).encode()),
                    headers={"Content-Encoding": "gzip"},
                )
            if self.mode == "utf8":
                return web.Response(body=b"\xff")
            if self.mode == "json":
                return web.Response(body=b"{not json")
            if self.mode == "object":
                return web.json_response({"entries": []})
            if self.mode == "http_500":
                return web.Response(status=500, text="synthetic-secret-body")
            if self.mode == "overflow":
                response = web.StreamResponse()
                await response.prepare(request)
                try:
                    await response.write(b" " * (logbook.MAX_BYTES - 2))
                    await response.write(b"[] ")
                    await response.write_eof()
                except ConnectionResetError:
                    pass
                return response
            return web.json_response([started(60)])

        app.router.add_get("/api/logbook/{start}", serve)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        client = HomeAssistantRestClient(
            replace(
                settings("/tmp/synthetic-unused-start-evidence-audit"),
                ha_url=f"http://127.0.0.1:{port}",
            )
        )
        self.gateway = gateway(client)

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def read(self):
        return await self.gateway.read_home_assistant_start_evidence(SENT, DEADLINE)

    async def test_a_bounded_read_finds_the_entry_with_one_request(self):
        result = await self.read()
        self.assertEqual(result["status"], "found")
        self.assertEqual(self.calls, 1)
        self.assertIn("end_time=", self.queries[0])
        self.assertNotIn("entity", self.queries[0])

    async def test_a_streamed_overflow_is_oversize_not_a_pass(self):
        self.mode = "overflow"
        result = await self.read()
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "oversize")
        self.assertEqual(self.calls, 1)

    async def test_encoded_non_text_and_non_list_bodies_are_malformed(self):
        for mode in ("encoded", "utf8", "json", "object", "redirect"):
            with self.subTest(mode=mode):
                self.mode = mode
                before = self.calls
                result = await self.read()
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], "malformed")
                self.assertEqual(self.calls, before + 1)

    async def test_a_dropped_connection_is_one_attempt_with_no_replay(self):
        from ha_mcp_engineering.governance.operational_lifecycle import (
            LifecycleGatewayError,
        )
        self.mode = "disconnect"
        with self.assertRaises(LifecycleGatewayError) as caught:
            await self.read()
        self.assertEqual(caught.exception.category, "provider_unavailable")
        self.assertEqual(self.calls, 1)

    async def test_an_http_error_is_a_gateway_error_without_the_body(self):
        from ha_mcp_engineering.governance.operational_lifecycle import (
            LifecycleGatewayError,
        )
        self.mode = "http_500"
        with self.assertRaises(LifecycleGatewayError) as caught:
            await self.read()
        self.assertNotIn("synthetic-secret-body", str(caught.exception))
        self.assertEqual(self.calls, 1)

    async def test_the_ordinary_read_path_is_never_used(self):
        with patch.object(
            logbook, "read_body", wraps=logbook.read_body
        ) as bounded:
            await self.read()
        self.assertEqual(bounded.call_count, 1)


class RecordingGateway:
    def __init__(self):
        self.calls = []

    async def verify_home_assistant_restart(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "status": "pending",
            "mismatch_fields": ["restart_evidence"],
            "evidence": {},
        }


def projection(**overrides):
    value = {
        "dispatch_intent_recorded": True,
        "dispatch_count": 1,
        "intent_committed_at": INTENT.isoformat(),
        "provider_send_at": SENT.isoformat(),
        "evidence_deadline": DEADLINE.isoformat(),
        "outage_observed": True,
        "reconnect_observed": True,
    }
    value.update(overrides)
    return SimpleNamespace(**value)


class StrategySendConfirmationTests(unittest.TestCase):
    def observe(self, evidence, *, response):
        gateway_ = RecordingGateway()
        strategy = HomeAssistantRestartOperationStrategy(
            gateway_, metrics=OperationalMetrics()
        )
        run(
            strategy.observe(
                SimpleNamespace(baseline=baseline()),
                provider_response_received=response,
                recovering=False,
                evidence=evidence,
            )
        )
        return gateway_.calls[0]

    def test_a_recorded_send_confirms_it_without_a_core_response(self):
        call = self.observe(projection(), response=False)
        self.assertIs(call["restart_dispatch_confirmed"], True)
        # The window starts at the send, not at the earlier durable intent:
        # an entry between the two cannot be the restart's own.
        self.assertEqual(call["restart_window_start"], SENT.isoformat())
        self.assertNotEqual(call["restart_window_start"], INTENT.isoformat())
        self.assertEqual(call["outage_observation_deadline"], DEADLINE.isoformat())

    def test_an_intent_without_a_send_is_not_a_confirmed_send(self):
        # Crash after the intent commit, or a connection failure before the
        # frame left: the intent alone proves authorization, not the send.
        for evidence in (
            projection(provider_send_at=None),
            projection(dispatch_intent_recorded=False, dispatch_count=0,
                       provider_send_at=None, intent_committed_at=None),
        ):
            with self.subTest(evidence=evidence):
                call = self.observe(evidence, response=False)
                self.assertIs(call["restart_dispatch_confirmed"], False)
                self.assertIsNone(call["restart_window_start"])

    def test_a_core_response_still_confirms_the_send(self):
        call = self.observe(
            projection(dispatch_intent_recorded=False, dispatch_count=0,
                       provider_send_at=None),
            response=True,
        )
        self.assertIs(call["restart_dispatch_confirmed"], True)


class ProviderSendTimeSourceTests(unittest.TestCase):
    """The reader reports only a recorded send, never the intent time."""

    CHILD = "child-1"
    OPERATION = SimpleNamespace(child_execution_id="child-1",
                                public_task_id="task-1")

    def reader(self, *, memory=None, persisted=None, load_fails=False):
        from ha_mcp_engineering.f3_runtime import dispatch_facts
        from ha_mcp_engineering.f3_runtime.runtime import (
            _OperationalEvidenceReader,
        )

        def load(_task_id):
            if load_fails:
                raise RuntimeError("storage unavailable")
            summary = {}
            if persisted is not None:
                summary[dispatch_facts.SEND_TIME_SUMMARY_KEY] = persisted
            return SimpleNamespace(verification_summary=summary)

        runtime = SimpleNamespace(
            _provider_call_started_at=dict(memory or {}),
            service=SimpleNamespace(_load_task=load),
        )
        return _OperationalEvidenceReader(runtime)

    def send_at(self, **kwargs):
        return self.reader(**kwargs)._provider_send_at(self.OPERATION)

    def test_the_in_memory_send_time_is_used(self):
        self.assertEqual(
            self.send_at(memory={self.CHILD: SENT.isoformat()}),
            SENT.isoformat(),
        )

    def test_the_persisted_send_time_survives_a_restart(self):
        self.assertEqual(
            self.send_at(persisted={self.CHILD: SENT.isoformat()}),
            SENT.isoformat(),
        )

    def test_the_projection_read_carries_the_send_time(self):
        reader = self.reader(memory={self.CHILD: SENT.isoformat()})
        record = SimpleNamespace(
            dispatch_intent={
                "committed_at": INTENT.isoformat(),
                "evidence_deadline": DEADLINE.isoformat(),
            },
            dispatch_count=1,
            provider_response_received=False,
            observation_attempts=0,
            verification_attempts=0,
            evidence={},
        )
        reader.runtime.children = SimpleNamespace(
            get=lambda _child: record,
            runtime=lambda _child: {
                "selective_hold_tokens": [],
                "operation_evidence": {
                    "provider_operation_id": None,
                    "provider_backup_id": None,
                    "outage_observed": True,
                    "reconnect_observed": True,
                    "provider_readmission_observed": False,
                },
                "backoff_seconds": 0,
                "next_eligible_at": None,
            },
        )
        projection_ = reader.read(
            SimpleNamespace(
                child_execution_id=self.CHILD,
                public_task_id="task-1",
                plan_id="plan-1",
            )
        )
        self.assertEqual(projection_.provider_send_at, SENT.isoformat())
        self.assertEqual(projection_.intent_committed_at, INTENT.isoformat())

    def test_no_recorded_send_is_none(self):
        # A crash after the intent commit, or a connection that failed before
        # the send, leaves nothing recorded: the intent time is not a stand-in.
        for kwargs in (
            {},
            {"persisted": {self.CHILD: None}},
            {"persisted": {"another-child": SENT.isoformat()}},
            {"persisted": "not-a-map"},
            {"load_fails": True},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.send_at(**kwargs))


if __name__ == "__main__":
    unittest.main()
