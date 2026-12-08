"""HAMCP-644 / D24: Home Assistant restart proof from Core's own start entry.

Core 2026.12.0 never answers the restart call, so a response cannot be the
proof.  The proof is the durable one-dispatch intent, an observed outage, and
Core's own ``homeassistant`` "started" logbook entry later than that intent.
Offline: a fake REST serves the logbook; every other read serves ``/config``.
A busy or malformed window is ``unverified``, never a pass.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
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

SENT = datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc)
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
    def __init__(self, logbook=_DEFAULT, failure=None):
        self.logbook = [started(60)] if logbook is _DEFAULT else logbook
        self.failure = failure
        self.logbook_reads = []
        self.config_reads = 0

    async def request(self, method, path, **kwargs):
        path = str(path)
        if path.startswith("/logbook/"):
            self.logbook_reads.append((method, path))
            if self.failure is not None:
                raise self.failure
            return self.logbook
        self.config_reads += 1
        return dict(CONFIG)


class Provider:
    async def probe(self, _operation):
        return SimpleNamespace(
            server_version="7.14.2",
            as_dict=lambda: {"server_version": "7.14.2"},
        )


def gateway(rest):
    async def valid():
        return {"status": "valid"}

    instance = OperationalLifecycleGateway(
        Provider(),
        rest,
        None,
        configuration_validator=lambda: None,
        runtime_snapshot=lambda: deepcopy(RUNTIME),
        process_instance_id="process",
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
        near_misses = (
            started(60, domain="automation"),
            started(60, message="Started"),
            started(60, message="started up"),
            started(60, entity_id="sensor.uptime"),
        )
        for entry in near_misses:
            with self.subTest(entry=entry):
                self.assertEqual(start_read(FakeRest([entry]))["status"], "absent")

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
            None,
            [started(60), "not an object"],
            [started(60, when="not a time")],
            [started(60, when=None)],
            [started(60, when="2026-12-08T10:01:00")],  # no timezone
        )
        for logbook in cases:
            with self.subTest(logbook=logbook):
                result = start_read(FakeRest(logbook))
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], "malformed")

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
        "intent_committed_at": SENT.isoformat(),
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

    def test_durable_intent_confirms_the_send_without_a_core_response(self):
        call = self.observe(projection(), response=False)
        self.assertIs(call["restart_dispatch_confirmed"], True)
        self.assertEqual(call["restart_window_start"], SENT.isoformat())
        self.assertEqual(call["outage_observation_deadline"], DEADLINE.isoformat())

    def test_no_intent_means_no_confirmed_send(self):
        for evidence in (
            projection(dispatch_intent_recorded=False, dispatch_count=0,
                       intent_committed_at=None),
            projection(dispatch_intent_recorded=False, dispatch_count=0),
        ):
            with self.subTest(evidence=evidence):
                call = self.observe(evidence, response=False)
                self.assertIs(call["restart_dispatch_confirmed"], False)

    def test_a_core_response_still_confirms_the_send(self):
        call = self.observe(
            projection(dispatch_intent_recorded=False, dispatch_count=0),
            response=True,
        )
        self.assertIs(call["restart_dispatch_confirmed"], True)


if __name__ == "__main__":
    unittest.main()
