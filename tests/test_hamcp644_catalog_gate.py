"""HAMCP-644 / E022: an unrelated ha-mcp catalog change cannot block native work.

On beta.10 one unrelated upstream tool changed the catalog fingerprint, the
ha-mcp lifecycle provider's whole-catalog gate refused, and Home Assistant
restart, reload and add-on restart all failed with
``operational_contract_mismatch``.  Reload and Home Assistant restart are now
native and never consult that provider.  The add-on restart stays on ha-mcp
until the 2.17 add-on build and keeps the exact gate; that is disclosed, and
this file pins both halves so neither changes silently.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.f3.operational_observability import (  # noqa: E402
    OperationalMetrics,
)
from ha_mcp_engineering.f3.operational_strategies import (  # noqa: E402
    HomeAssistantRestartOperationStrategy,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NATIVE_PROVIDER,
    NativeOperationalProvider,
    native_provider_evidence,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleProviderError,
)

SERVICES = {
    "homeassistant": {"restart": {}, "reload_config_entry": {}},
    "automation": {"reload": {}},
}


class CatalogDriftedProvider:
    """The ha-mcp provider after an unrelated tool changed: every use refuses."""

    def __init__(self):
        self.calls = []

    async def probe(self, operation):
        self.calls.append(operation)
        raise OperationalLifecycleProviderError(
            "operational_contract_mismatch", dispatched=False
        )

    def health_snapshot(self):
        return {"provider": "upstream_operational_lifecycle"}


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def command(self, payload):
        self.sent.append(dict(payload))
        if payload["type"] == "get_services":
            return SERVICES
        if payload["type"] == "get_states":
            return [{"entity_id": "automation.one", "state": "on"}]
        return {}


class FakeRest:
    async def request(self, method, path):
        return {"location_name": "Home", "version": "2026.12.0"}


async def valid_configuration():
    return {"result": "valid", "errors": None}


def gateway(provider):
    ws = FakeWebSocket()
    return (
        OperationalLifecycleGateway(
            provider,
            FakeRest(),
            ws,
            configuration_validator=valid_configuration,
            runtime_snapshot=lambda: {},
            process_instance_id="process-one",
            native=NativeOperationalProvider(ws),
        ),
        ws,
    )


def run(coro):
    return asyncio.run(coro)


class NativeWorkIgnoresTheUpstreamCatalogTests(unittest.TestCase):
    def test_reload_and_restart_plan_while_the_upstream_catalog_has_drifted(self):
        provider = CatalogDriftedProvider()
        lifecycle, _ = gateway(provider)
        for operation, target in (
            ("controlled_reload", "automation"),
            ("restart_home_assistant", "core"),
        ):
            with self.subTest(operation=operation):
                evidence = run(lifecycle.planning_evidence(operation, target))
                self.assertEqual(
                    evidence["provider"]["provider"],
                    "direct_home_assistant_operational",
                )
        self.assertEqual(provider.calls, [])

    def test_native_evidence_carries_no_upstream_catalog_fingerprint(self):
        lifecycle, _ = gateway(CatalogDriftedProvider())
        evidence = run(lifecycle.planning_evidence("controlled_reload", "automation"))
        provider = evidence["provider"]
        self.assertIsNone(provider.get("catalog_fingerprint"))
        self.assertFalse(provider.get("tool_contract_fingerprints"))

    def test_add_on_restart_keeps_the_exact_catalog_gate(self):
        # Disclosed for the release docs: until the 2.17 add-on build, an
        # unrelated ha-mcp tool change blocks restart_addon, as on beta.10.
        provider = CatalogDriftedProvider()
        lifecycle, ws = gateway(provider)
        with self.assertRaises(LifecycleGatewayError) as ctx:
            run(lifecycle.planning_evidence("restart_addon", "local_test_addon"))
        self.assertEqual(ctx.exception.category, "operational_contract_mismatch")
        self.assertFalse(ctx.exception.dispatched)
        self.assertEqual(provider.calls, ["restart_addon"])
        self.assertEqual([p for p in ws.sent if p["type"] == "call_service"], [])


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
    "upstream_protocol": "2025-03-26",
    "upstream_catalog_fingerprint": "catalog-one",
    "upstream_admission_status": "admitted_exact",
    "fallback_count": 0,
}
HOME = {"location_name": "Home", "version": "2026.12.0"}
UPSTREAM_DRIFT = (
    {"upstream_version": "7.15.0"},
    {"upstream_protocol": "2026-01-01"},
    {"upstream_catalog_fingerprint": "catalog-two"},
    {"upstream_admission_status": "refused"},
    {"upstream_admission_status": None, "upstream_version": None,
     "upstream_catalog_fingerprint": None, "upstream_protocol": None},
    # R3: the registered and delegated counts derive from the upstream catalog.
    # One tool removed, one quarantined into the catalog's count, and every
    # delegated tool lost, with Engineering identity unchanged.
    {"registered_tool_count": 73, "delegated_tool_count": 25},
    {"registered_tool_count": 75, "delegated_tool_count": 27},
    {"registered_tool_count": 48, "delegated_tool_count": 0},
)


class FreshEvidenceGateway:
    def __init__(self, runtime):
        self.runtime = runtime

    async def planning_evidence(self, operation, target):
        return {
            "provider": native_provider_evidence(operation),
            "baseline": {
                "configuration_validation": {"status": "valid"},
                "home_assistant": dict(HOME),
                "runtime": self.runtime,
            },
        }


def prepared_restart():
    return SimpleNamespace(
        provider_id=NATIVE_PROVIDER,
        provider_evidence=native_provider_evidence("restart_home_assistant"),
        target=SimpleNamespace(target_id="core"),
        baseline={"home_assistant": dict(HOME), "runtime": deepcopy(RUNTIME)},
    )


def preflight(runtime):
    strategy = HomeAssistantRestartOperationStrategy(
        FreshEvidenceGateway(runtime), metrics=OperationalMetrics()
    )
    return run(strategy.preflight_evidence(prepared_restart()))


class NativeRestartIgnoresUpstreamStateTests(unittest.TestCase):
    """R3: an approved native restart reads no ha-mcp state at execution."""

    def test_unchanged_runtime_is_eligible(self):
        eligible, reason, _fields, _fresh = preflight(deepcopy(RUNTIME))
        self.assertTrue(eligible, reason)

    def test_upstream_drift_or_absence_does_not_hold_the_restart(self):
        for drift in UPSTREAM_DRIFT:
            with self.subTest(drift=drift):
                runtime = {**RUNTIME, **drift}
                eligible, reason, fields, _fresh = preflight(runtime)
                self.assertTrue(eligible, (reason, fields))

    def test_engineering_and_storage_checks_still_refuse(self):
        for drift in (
            {"build_sha": "b" * 40},
            {"server_version": "9.9.9"},
            {"engineering_tool_count": 49},
            {"governance_storage_status": "degraded"},
            {"audit_storage_status": "degraded"},
            {"audit_write_failures": 1},
            {"fallback_count": 1},
        ):
            with self.subTest(drift=drift):
                eligible, _reason, _fields, _fresh = preflight({**RUNTIME, **drift})
                self.assertFalse(eligible)

    @staticmethod
    def verify_restart(runtime):
        """Verify a native restart whose start entry is found, with ``runtime`` as the live snapshot."""
        started = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        deadline = started + timedelta(seconds=240)
        entry = {"domain": "homeassistant", "message": "started",
                 "when": (started + timedelta(seconds=60)).isoformat()}

        class Rest:
            async def request(self, method, path, *args, **kwargs):
                if str(path).startswith("/logbook/"):
                    return json.dumps([entry])
                return dict(HOME)

        provider = CatalogDriftedProvider()
        lifecycle = OperationalLifecycleGateway(
            provider,
            Rest(),
            None,
            configuration_validator=valid_configuration,
            runtime_snapshot=lambda: runtime,
            process_instance_id="process-one",
            native=NativeOperationalProvider(FakeWebSocket()),
        )

        async def valid():
            return {"status": "valid"}

        lifecycle.configuration_validation = valid
        result = run(
            lifecycle.verify_home_assistant_restart(
                baseline={"home_assistant": dict(HOME),
                          "runtime": deepcopy(RUNTIME)},
                restart_dispatch_confirmed=True,
                authoritative_outage_observed=True,
                outage_observation_window_open=False,
                outage_observation_deadline=deadline.isoformat(),
                restart_window_start=started.isoformat(),
            )
        )
        return result, provider

    def test_verification_ignores_upstream_state_and_the_provider_probe(self):
        for drift in UPSTREAM_DRIFT:
            with self.subTest(drift=drift):
                result, provider = self.verify_restart({**RUNTIME, **drift})
                self.assertEqual(result["status"], "verified", result)
                self.assertEqual(result["mismatch_fields"], [])
                self.assertEqual(provider.calls, [])

    def test_verification_still_refuses_a_changed_engineering_identity(self):
        # R3: the narrowed compare keeps every Engineering-owned field.  The start
        # entry is found in each case, so only the runtime compare can refuse.
        for drift in (
            {"server_version": "9.9.9"},
            {"build_sha": "b" * 40},
            {"engineering_tool_count": 49},
        ):
            with self.subTest(drift=drift):
                result, _provider = self.verify_restart({**RUNTIME, **drift})
                self.assertNotEqual(result["status"], "verified", result)
                self.assertIn("engineering_runtime", result["mismatch_fields"])


if __name__ == "__main__":
    unittest.main()
