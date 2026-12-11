"""HAMCP-644 / D22: the exact config-entry reload plan.

Offline.  A fake WebSocket records every command, so each test proves exactly
what was, and was not, sent to Core.  Core facts (2026.11.3 source; the
2026.12.0 source was not available locally): ``config_entries/get_single``
returns ``{"config_entry": {...}}`` and ``homeassistant.reload_config_entry``
takes ``entry_id``.
"""
import asyncio
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
)
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.providers import native_operational as native  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalProvider,
)
from ha_mcp_engineering.request_context import observe_provider_send  # noqa: E402

# Core mints entry ids with ulid_transform: 26 upper-case Crockford characters
# (measured on a real Core 2026.12.0 in scripts/core_operational_local.py).
ENTRY_ID = "01KC4Z07BY79KA1307SR9X4MV3"
LEGACY_ID = "0123456789abcdef0123456789abcdef"  # 32-character uuid hex
SERVICES = {
    "homeassistant": {"reload_config_entry": {}, "restart": {}},
    "automation": {"reload": {}},
}


def entry(**overrides):
    value = {
        "entry_id": ENTRY_ID,
        "domain": "hue",
        "title": "Living room bridge",
        "source": "user",
        "state": "loaded",
        "disabled_by": None,
    }
    value.update(overrides)
    return value


class FakeWebSocket:
    def __init__(self, *, entries=None, services=None, fail_on=None):
        self.sent = []
        self.entries = list(entries) if entries is not None else [entry()]
        self.services = SERVICES if services is None else services
        self.fail_on = fail_on or {}

    async def command(self, payload):
        self.sent.append(dict(payload))
        failure = self.fail_on.get(payload["type"])
        if failure is not None:
            raise failure
        if payload["type"] == "get_services":
            return self.services
        if payload["type"] == "config_entries/get_single":
            if not self.entries:
                raise HomeAssistantApiError(
                    "not_found", details={"code": "not_found"}
                )
            return {"config_entry": self.entries.pop(0)}
        return {}

    def writes(self):
        return [p for p in self.sent if p["type"] == "call_service"]


async def valid_configuration():
    return {"result": "valid", "errors": None}


def gateway(ws, *, native_provider=True):
    return OperationalLifecycleGateway(
        None,
        None,
        ws,
        configuration_validator=valid_configuration,
        runtime_snapshot=lambda: {},
        process_instance_id="process-one",
        native=NativeOperationalProvider(ws) if native_provider else None,
    )


def run(coro):
    return asyncio.run(coro)


class ConfigEntryPayloadTests(unittest.TestCase):
    def test_payload_is_the_one_closed_entry_call(self):
        self.assertEqual(
            native.reload_payload(ENTRY_ID),
            {
                "type": "call_service",
                "domain": "homeassistant",
                "service": "reload_config_entry",
                "service_data": {"entry_id": ENTRY_ID},
            },
        )

    def test_real_core_id_shapes_are_accepted(self):
        for value in (ENTRY_ID, ENTRY_ID.lower(), LEGACY_ID):
            with self.subTest(value=value):
                self.assertTrue(native.is_config_entry_id(value))
                self.assertEqual(
                    native.reload_payload(value)["service_data"],
                    {"entry_id": value},
                )

    def test_a_reviewed_domain_is_never_an_entry_id(self):
        for domain in native.NATIVE_RELOAD_DOMAINS:
            with self.subTest(domain=domain):
                self.assertFalse(native.is_config_entry_id(domain))

    def test_malformed_ids_are_refused(self):
        for value in (
            "",
            "short",
            ENTRY_ID[:19],
            ENTRY_ID + "0" * 15,
            ENTRY_ID[:-1] + "_",
            ENTRY_ID + " ",
            ENTRY_ID[:-1] + "/",
            "a" * 41,
            None,
            ["x" * 26],
        ):
            with self.subTest(value=value):
                self.assertFalse(native.is_config_entry_id(value))
                with self.assertRaises(native.NativeOperationalError):
                    native.reload_payload(value)


class ConfigEntryPlanningTests(unittest.TestCase):
    def test_planning_binds_identity_without_state_or_title(self):
        ws = FakeWebSocket()
        evidence = run(
            gateway(ws).planning_evidence("controlled_reload", ENTRY_ID)
        )
        baseline = evidence["baseline"]
        self.assertEqual(
            baseline["service"], "homeassistant.reload_config_entry"
        )
        self.assertEqual(
            baseline["domain_evidence"],
            {
                "kind": "config_entry",
                "entry_id": ENTRY_ID,
                "integration_domain": "hue",
                "source": "user",
                "state_inventory_readable": True,
            },
        )
        self.assertEqual(baseline["entry_state"], "loaded")
        self.assertNotIn("Living room", repr(baseline))
        self.assertEqual(ws.writes(), [])

    def test_entry_state_change_does_not_change_the_bound_identity(self):
        first = run(
            gateway(FakeWebSocket()).planning_evidence(
                "controlled_reload", ENTRY_ID
            )
        )
        second = run(
            gateway(
                FakeWebSocket(entries=[entry(state="setup_retry", title="x")])
            ).planning_evidence("controlled_reload", ENTRY_ID)
        )
        self.assertEqual(
            first["baseline"]["domain_evidence"],
            second["baseline"]["domain_evidence"],
        )

    def assert_refused(self, ws, category, *, native_provider=True):
        with self.assertRaises(LifecycleGatewayError) as ctx:
            run(
                gateway(ws, native_provider=native_provider).planning_evidence(
                    "controlled_reload", ENTRY_ID
                )
            )
        self.assertEqual(ctx.exception.category, category)
        self.assertFalse(ctx.exception.dispatched)
        self.assertEqual(ws.writes(), [])

    def test_unknown_entry_is_refused(self):
        self.assert_refused(FakeWebSocket(entries=[]), "resource_not_found")

    def test_disabled_entry_is_refused(self):
        self.assert_refused(
            FakeWebSocket(entries=[entry(disabled_by="user")]),
            "invalid_request",
        )

    def test_ignored_entry_is_refused(self):
        self.assert_refused(
            FakeWebSocket(entries=[entry(source="ignore", state="not_loaded")]),
            "invalid_request",
        )

    def test_entry_reply_for_another_id_is_refused(self):
        self.assert_refused(
            FakeWebSocket(entries=[entry(entry_id="z" * 26)]),
            "invalid_response",
        )

    def test_malformed_entry_is_refused(self):
        for bad in (
            entry(domain=None),
            entry(state=None),
            entry(source=3),
        ):
            with self.subTest(bad=bad):
                self.assert_refused(
                    FakeWebSocket(entries=[bad]), "invalid_response"
                )

    def test_missing_service_is_refused(self):
        self.assert_refused(
            FakeWebSocket(services={"automation": {"reload": {}}}),
            "service_unavailable",
        )

    def test_without_the_native_provider_nothing_is_read_or_sent(self):
        ws = FakeWebSocket()
        self.assert_refused(ws, "provider_unavailable", native_provider=False)
        self.assertEqual(ws.sent, [])

    def test_transport_failures_are_classified(self):
        cases = (
            (AuthorizationError("denied"), "permission_failure"),
            (HomeAssistantTimeoutError("slow"), "provider_timeout"),
        )
        for failure, category in cases:
            with self.subTest(category=category):
                self.assert_refused(
                    FakeWebSocket(fail_on={"config_entries/get_single": failure}),
                    category,
                )


class ConfigEntryDispatchTests(unittest.TestCase):
    def test_dispatch_sends_exactly_one_closed_call_after_before_dispatch(self):
        ws = FakeWebSocket()
        order = []

        def before():
            order.append("before")

        def observer():
            order.append("mark")

        async def go():
            with observe_provider_send(observer):
                return await gateway(ws).dispatch_reload(
                    ENTRY_ID, before_dispatch=before
                )

        result = run(go())
        self.assertEqual(order, ["before", "mark"])
        self.assertEqual(
            ws.writes(),
            [
                {
                    "type": "call_service",
                    "domain": "homeassistant",
                    "service": "reload_config_entry",
                    "service_data": {"entry_id": ENTRY_ID},
                }
            ],
        )
        self.assertTrue(result.provider_response_received)
        self.assertEqual(
            result.response["service"], "homeassistant.reload_config_entry"
        )


class ConfigEntryVerificationTests(unittest.TestCase):
    def verify(self, **overrides):
        ws = FakeWebSocket(entries=[entry(**overrides)])
        return run(gateway(ws).verify_reload(ENTRY_ID)), ws

    def test_loaded_is_verified(self):
        result, ws = self.verify(state="loaded")
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["mismatch_fields"], [])
        self.assertIs(result["evidence"]["redispatch_performed"], False)
        self.assertEqual(ws.writes(), [])

    def test_transitional_states_are_pending(self):
        for state in ("setup_in_progress", "setup_retry"):
            with self.subTest(state=state):
                result, _ = self.verify(state=state)
                self.assertEqual(result["status"], "pending")

    def test_failure_states_are_failed_never_verified(self):
        for state in (
            "setup_error",
            "migration_error",
            "not_loaded",
            "failed_unload",
            "unload_in_progress",
        ):
            with self.subTest(state=state):
                result, _ = self.verify(state=state)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(
                    result["mismatch_fields"], ["config_entry_state"]
                )

    def test_entry_disabled_after_dispatch_is_not_verified(self):
        with self.assertRaises(LifecycleGatewayError) as ctx:
            self.verify(disabled_by="user")
        self.assertEqual(ctx.exception.category, "invalid_request")

    def test_entry_removed_after_dispatch_fails(self):
        ws = FakeWebSocket(entries=[])
        result = run(gateway(ws).verify_reload(ENTRY_ID))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["mismatch_fields"], ["config_entry"])


if __name__ == "__main__":
    unittest.main()
