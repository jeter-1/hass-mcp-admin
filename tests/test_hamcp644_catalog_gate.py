"""HAMCP-644 / E022: an unrelated ha-mcp catalog change cannot block native work.

On beta.10 one unrelated upstream tool changed the catalog fingerprint, the
ha-mcp lifecycle provider's whole-catalog gate refused, and Home Assistant
restart, reload and add-on restart all failed with
``operational_contract_mismatch``.  Reload and Home Assistant restart are now
native.  HAMCP-898 removed that provider, so nothing can consult it; the
drifted ha-mcp fields of an older stored baseline still hold nothing back.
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
    OperationalLifecycleGateway,
    _engineering_runtime_ready,
    _runtime_identity_available,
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

SERVICES = {
    "homeassistant": {"restart": {}, "reload_config_entry": {}},
    "automation": {"reload": {}},
}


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


def gateway():
    ws = FakeWebSocket()
    return (
        OperationalLifecycleGateway(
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
    def test_reload_and_restart_plan_name_the_native_provider(self):
        lifecycle, _ = gateway()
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

    def test_native_evidence_carries_no_upstream_catalog_fingerprint(self):
        lifecycle, _ = gateway()
        evidence = run(lifecycle.planning_evidence("controlled_reload", "automation"))
        provider = evidence["provider"]
        self.assertIsNone(provider.get("catalog_fingerprint"))
        self.assertFalse(provider.get("tool_contract_fingerprints"))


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
    def __init__(self, runtime, home=None, configuration="valid"):
        self.runtime = runtime
        self.home = dict(HOME if home is None else home)
        self.configuration = configuration

    async def planning_evidence(self, operation, target, **_kwargs):
        return {
            "provider": native_provider_evidence(operation),
            "baseline": {
                "configuration_validation": {"status": self.configuration},
                "home_assistant": dict(self.home),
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


def preflight(runtime, home=None, configuration="valid"):
    strategy = HomeAssistantRestartOperationStrategy(
        FreshEvidenceGateway(runtime, home, configuration),
        metrics=OperationalMetrics(),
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
    def verify_restart(runtime, live_home=None, configuration="valid"):
        """Verify a native restart whose start entry is found, with ``runtime`` as the live snapshot."""
        started = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        deadline = started + timedelta(seconds=240)
        entry = {"domain": "homeassistant", "message": "started",
                 "when": (started + timedelta(seconds=60)).isoformat()}

        class Rest:
            async def request(self, method, path, *args, **kwargs):
                if str(path).startswith("/logbook/"):
                    return json.dumps([entry])
                return dict(HOME if live_home is None else live_home)

        lifecycle = OperationalLifecycleGateway(
            Rest(),
            None,
            configuration_validator=valid_configuration,
            runtime_snapshot=lambda: runtime,
            process_instance_id="process-one",
            native=NativeOperationalProvider(FakeWebSocket()),
        )

        async def validation():
            return {"status": configuration}

        lifecycle.configuration_validation = validation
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
        return result

    def test_verification_ignores_upstream_state(self):
        for drift in UPSTREAM_DRIFT:
            with self.subTest(drift=drift):
                result = self.verify_restart({**RUNTIME, **drift})
                self.assertEqual(result["status"], "verified", result)
                self.assertEqual(result["mismatch_fields"], [])

    def test_verification_still_refuses_a_changed_engineering_identity(self):
        # R3: the narrowed compare keeps every Engineering-owned field.  The start
        # entry is found in each case, so only the runtime compare can refuse.
        for drift in (
            {"server_version": "9.9.9"},
            {"build_sha": "b" * 40},
            {"engineering_tool_count": 49},
        ):
            with self.subTest(drift=drift):
                result = self.verify_restart({**RUNTIME, **drift})
                self.assertNotEqual(result["status"], "verified", result)
                self.assertIn("engineering_runtime", result["mismatch_fields"])


class NativeRestartKeepsItsOwnGuardsTests(unittest.TestCase):
    """HAMCP-644 D41: each guard the narrowed compare kept is pinned on its own.

    Every case changes exactly one input and leaves the rest equal to the
    baseline, so only that guard can refuse.  The unchanged control first
    proves the same inputs are accepted.
    """

    DRIFTED_HOME = (
        {"location_name": "Other Home"},
        {"version": "2026.12.1"},
    )

    def test_preflight_refuses_each_changed_identity_field(self):
        eligible, reason, _fields, _fresh = preflight(deepcopy(RUNTIME), dict(HOME))
        self.assertTrue(eligible, reason)
        for drift in self.DRIFTED_HOME:
            with self.subTest(drift=drift):
                eligible, reason, fields, _fresh = preflight(
                    deepcopy(RUNTIME), {**HOME, **drift}
                )
                self.assertFalse(eligible)
                self.assertEqual(reason, "stale_baseline")
                self.assertEqual(fields, ("runtime_identity",))

    def test_preflight_refuses_an_invalid_configuration(self):
        eligible, reason, fields, _fresh = preflight(
            deepcopy(RUNTIME), configuration="invalid"
        )
        self.assertFalse(eligible)
        self.assertEqual(reason, "configuration_invalid")
        self.assertEqual(fields, ("configuration_validation",))

    def test_preflight_refuses_unhealthy_storage_with_its_own_reason(self):
        for drift in (
            {"governance_storage_status": "degraded"},
            {"audit_storage_status": "degraded"},
        ):
            with self.subTest(drift=drift):
                eligible, reason, fields, _fresh = preflight({**RUNTIME, **drift})
                self.assertFalse(eligible)
                self.assertEqual(reason, "storage_unhealthy")
                self.assertEqual(fields, ("runtime_storage",))

    def verify(self, **arguments):
        return NativeRestartIgnoresUpstreamStateTests.verify_restart(
            deepcopy(RUNTIME), **arguments
        )

    def test_verification_control_is_verified(self):
        result = self.verify()
        self.assertEqual(result["status"], "verified", result)

    def test_verification_refuses_each_changed_identity_field(self):
        for drift in self.DRIFTED_HOME:
            with self.subTest(drift=drift):
                result = self.verify(live_home={**HOME, **drift})
                self.assertNotEqual(result["status"], "verified", result)
                self.assertEqual(result["mismatch_fields"], ["home_assistant_identity"])

    def test_verification_refuses_an_invalid_configuration(self):
        result = self.verify(configuration="invalid")
        self.assertNotEqual(result["status"], "verified", result)
        self.assertEqual(result["mismatch_fields"], ["configuration_validation"])

    def test_verification_refuses_degraded_storage(self):
        for field, mismatch in (
            ("governance_storage_status", "governance_storage"),
            ("audit_storage_status", "audit_storage"),
        ):
            with self.subTest(field=field):
                result = NativeRestartIgnoresUpstreamStateTests.verify_restart(
                    {**RUNTIME, field: "degraded"}
                )
                self.assertNotEqual(result["status"], "verified", result)
                self.assertEqual(result["mismatch_fields"], [mismatch])


class AddonRestartKeepsTheExactCountGateTests(unittest.TestCase):
    """HAMCP-644 D41: the Engineering add-on restart still compares both counts.

    The Home Assistant restart ignores them (R3); the restart of the Engineering
    add-on keeps its exact gate, and these cases fail if either count leaves it.
    """

    COUNTS = ("registered_tool_count", "delegated_tool_count")

    def test_identity_needs_both_counts_as_integers(self):
        self.assertTrue(_runtime_identity_available(deepcopy(RUNTIME)))
        for field in self.COUNTS:
            for broken in ("missing", None, "74", 74.0):
                with self.subTest(field=field, broken=broken):
                    runtime = deepcopy(RUNTIME)
                    if broken == "missing":
                        del runtime[field]
                    else:
                        runtime[field] = broken
                    self.assertFalse(_runtime_identity_available(runtime))

    def test_readiness_refuses_a_changed_count_when_every_other_field_matches(self):
        self.assertTrue(_engineering_runtime_ready(deepcopy(RUNTIME), deepcopy(RUNTIME)))
        for field in self.COUNTS:
            for delta in (-1, 1):
                with self.subTest(field=field, delta=delta):
                    current = deepcopy(RUNTIME)
                    current[field] += delta
                    self.assertFalse(_engineering_runtime_ready(deepcopy(RUNTIME), current))

    def verify_addon(self, runtime):
        from tests.test_hamcp809_addon_lifecycle import (
            RUNTIME as self_runtime, SELF, gateway, self_supervisor,
        )
        from ha_mcp_engineering.providers import supervisor_addons

        supervisor = self_supervisor()
        planned = run(
            gateway(supervisor, runtime=self_runtime).planning_evidence(
                "restart_self_addon", SELF.slug
            )
        )
        return run(
            gateway(
                supervisor, process_instance_id="restarted-process", runtime=runtime
            ).verify_self_addon_restart(
                SELF.slug,
                baseline=planned["baseline"],
                provider_response_received=False,
                provider_evidence=supervisor_addons.provider_evidence("self_restart"),
            )
        )

    def test_a_restarted_addon_with_a_changed_count_is_not_verified(self):
        from tests.test_hamcp809_addon_lifecycle import RUNTIME as self_runtime

        result = self.verify_addon(self_runtime)
        self.assertEqual(result["status"], "verified", result)
        for field in self.COUNTS:
            with self.subTest(field=field):
                result = self.verify_addon({**self_runtime, field: self_runtime[field] - 1})
                self.assertEqual(result["status"], "pending", result)
                self.assertEqual(result["mismatch_fields"], ["engineering_runtime"])


if __name__ == "__main__":
    unittest.main()
