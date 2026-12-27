"""HAMCP-690: run_held_read_canary removed and ha_get_operation_status retired.

Class tests for the retirement (D77, J10). The canary tool is gone from every
surface that named it: registration, capability metadata, provider routing,
Core independence, the provider capability enum, the gateway consumer classes,
the gateway method and its held-route state. Its only dispatched read,
ha_get_operation_status, joins the retired delegated reads: never listed,
aliased, dispatched or advertised as held, and its Core requirement row and
domain-outcome mapping go. The signed upstream policy is unchanged and still
classifies the read held_for_canary; Engineering refuses it all the same.
All values are synthetic or come from the committed reviewed captures.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering import observability  # noqa: E402
from ha_mcp_engineering import routing as top_routing  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (
    CORE_INDEPENDENT_STATIC_TOOLS,
    DELEGATED_CORE_REQUIREMENTS,
    RETIRED_DELEGATED_READ_TOOLS,
)
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway as gateway_module  # noqa: E402
from ha_mcp_engineering.providers.models import ProviderCapability  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
    _GatewayFailure,
)
from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_NAMES,
    compatibility,
    registered_tools,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from test_hamcp164_core_gate_fail_closed import (  # noqa: E402
    RecordingCore,
    call as http_call,
    failure_payload,
    gateway_for,
    tool_result,
)
from test_readonly_upstream_gateway import FakeTransport, settings  # noqa: E402
from test_upstream_release_registry import (  # noqa: E402
    captured_tools,
    server_with_native_tools,
)
from tests.support.retired_2_21 import (
    RETIRED_BEFORE_LAST as RETIRED_DELEGATED_READS,
    lift_last_retirements_for_module,
)


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()


CANARY = "run_held_read_canary"
HELD_READ = "ha_get_operation_status"
# Every reviewed release whose signed policy still holds the read.
HELD_VERSIONS = tuple(
    sorted(
        version
        for version, release in load_reviewed_upstream_release_registry().by_version.items()
        if HELD_READ in release.policy.by_name
        and release.policy.by_name[HELD_READ].classification == "held_for_canary"
    )
)


async def _gateway(version="9.2.0"):
    transport = FakeTransport(captured_tools(version), version=version)
    gateway = UpstreamReadGateway()
    gateway.configure(
        settings(),
        transport=transport,
        release_registry=load_reviewed_upstream_release_registry(),
        admission_validator=lambda _catalog: None,
    )
    server = server_with_native_tools()
    await gateway.initialize(server)
    return gateway, server, transport


class CanaryToolIsGone(unittest.TestCase):
    def test_no_server_registers_the_canary(self):
        self.assertNotIn(CANARY, ENGINEERING_STATIC_TOOL_NAMES)
        self.assertNotIn(CANARY, registered_tools(compatibility.mcp))

    def test_no_capability_row_names_the_canary(self):
        for table in (capabilities.CAPABILITIES, capabilities.BETA_NATIVE_CAPABILITIES):
            self.assertNotIn(CANARY, {row["tool"] for row in table})
        catalog = capabilities.build_capability_catalog()
        for section in ("tools", "beta_native", "provider_matrix"):
            with self.subTest(section=section):
                self.assertNotIn(CANARY, {row.get("tool") for row in catalog[section]})
        operation_classes = {
            row.get("operation_class") for row in capabilities.BETA_NATIVE_CAPABILITIES
        }
        self.assertNotIn("held_read_canary", operation_classes)

    def test_no_routing_table_or_core_map_names_the_canary(self):
        self.assertNotIn(CANARY, provider_routing.TOOL_CAPABILITY_POLICY)
        self.assertNotIn(CANARY, CORE_INDEPENDENT_STATIC_TOOLS)
        self.assertNotIn("HELD_READ_CANARY", ProviderCapability.__members__)
        self.assertNotIn("held_read_canary", {member.value for member in ProviderCapability})
        self.assertNotIn("held_read_canary", observability.GATEWAY_CONSUMERS)
        for module in (top_routing, provider_routing):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn(CANARY, source, module.__name__)

    def test_the_canary_module_and_gateway_method_are_gone(self):
        self.assertIsNone(importlib.util.find_spec("ha_mcp_engineering.tools.canary"))
        for name in ("run_held_read_canary", "_build_held_canary_routes"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(UpstreamReadGateway, name))
        for name in (
            "_HeldCanaryRoute",
            "_compare_held_tool_contract",
            "_held_operation_status_batch_outcomes",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(gateway_module, name))

    def test_calling_the_canary_by_name_is_an_unknown_tool(self):
        async def call():
            return await compatibility.mcp.call_tool(
                CANARY,
                {
                    "upstream_tool_name": HELD_READ,
                    "expected_compatibility_entry_id": "synthetic-entry",
                },
            )

        with self.assertRaises(Exception) as raised:
            asyncio.run(call())
        self.assertIn(CANARY, str(raised.exception))
        self.assertIn("Unknown tool", str(raised.exception))


class OperationStatusIsRetired(unittest.TestCase):
    def test_the_read_is_retired_and_has_no_core_requirement_row(self):
        self.assertIn(HELD_READ, RETIRED_DELEGATED_READS)
        self.assertEqual(RETIRED_DELEGATED_READ_TOOLS.count(HELD_READ), 1)
        self.assertNotIn(HELD_READ, DELEGATED_CORE_REQUIREMENTS)

    def test_no_domain_outcome_or_message_names_the_read(self):
        for table in (
            gateway_module._UPSTREAM_DOMAIN_OUTCOMES,
            gateway_module._UPSTREAM_DOMAIN_MESSAGES,
        ):
            self.assertEqual({tool for tool, _code in table if tool == HELD_READ}, set())

    def test_the_signed_policy_still_holds_the_read_unchanged(self):
        # The signed policy files are untouched (J10): Engineering, not the
        # policy, retires the read.
        self.assertIn("9.2.0", HELD_VERSIONS)
        for version in HELD_VERSIONS:
            with self.subTest(version=version):
                entry = (
                    load_reviewed_upstream_release_registry()
                    .by_version[version]
                    .policy.by_name[HELD_READ]
                )
                self.assertEqual(entry.classification, "held_for_canary")


class OperationStatusIsUnreachable(unittest.IsolatedAsyncioTestCase):
    async def test_no_reviewed_release_lists_aliases_or_advertises_it_as_held(self):
        for version in HELD_VERSIONS:
            with self.subTest(version=version):
                gateway, server, transport = await _gateway(version)
                tools = registered_tools(server)
                upstream_names = {
                    route.entry.upstream_name
                    for route in (*gateway._exposed.values(), *gateway._internal.values())
                }
                self.assertNotIn(HELD_READ, tools)
                self.assertNotIn(CANARY, tools)
                self.assertNotIn(HELD_READ, gateway._registered_names)
                self.assertNotIn(HELD_READ, upstream_names)
                self.assertFalse(hasattr(gateway, "_held_canaries"))
                snapshot = gateway.health_snapshot()
                self.assertEqual(snapshot["held_tools"], [])
                self.assertEqual(snapshot["live_canary_required_tools"], [])
                # Architect Q2 (ii): the count and the classification bucket
                # are filtered the same way as held_tools.
                self.assertEqual(snapshot["held_read_count"], 0)
                self.assertNotIn(
                    "held_for_canary", snapshot["blocked_classification_counts"]
                )
                self.assertEqual(transport.attempts, [])
                self.assertEqual(transport.calls, [])
                self.assertEqual(snapshot["fallback_count"], 0)

    async def test_the_static_snapshot_does_not_advertise_it_as_held(self):
        gateway = UpstreamReadGateway()
        gateway.configure(
            settings(),
            transport=FakeTransport(captured_tools("9.2.0"), version="9.2.0"),
            release_registry=load_reviewed_upstream_release_registry(),
            admission_validator=lambda _catalog: None,
        )
        snapshot = gateway.health_snapshot()
        self.assertEqual(snapshot["held_tools"], [])
        self.assertEqual(snapshot["live_canary_required_tools"], [])
        self.assertEqual(snapshot["held_read_count"], 0)
        self.assertNotIn("held_for_canary", snapshot["blocked_classification_counts"])

    async def test_a_planted_route_for_it_is_refused_before_dispatch(self):
        # Reaches the dispatch-time gate on a private instance by planting a
        # route in its own table, as a regression of admission would; it adds
        # no reachable path to the runtime.
        gateway, _server, transport = await _gateway()
        policy = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy
        entry = policy.by_name[HELD_READ]
        # HAMCP-730: ha_get_device is retired in 2.17; ha_get_system_health stays until 2.18.
        template = next(
            route
            for route in gateway._exposed.values()
            if route.entry.upstream_name == "ha_get_system_health"
        )
        route = dataclasses.replace(template, entry=entry)
        gateway._exposed["planted_operation_status"] = route
        before = gateway.health_snapshot()["prohibited_delegation_attempts"]
        with self.assertRaises(_GatewayFailure) as raised:
            await gateway._dispatch_current_route(
                exposed_name="planted_operation_status",
                arguments={"operation_id": "synthetic-operation"},
                reviewed_schema={},
                policy_entry=entry,
                admission_generation=route.generation,
                contract_fingerprint=route.contract_fingerprint,
                telemetry=None,
                route_context={},
                live_contract_failure={},
            )
        self.assertEqual(raised.exception.category, "prohibited_delegation")
        self.assertFalse(raised.exception.dispatched)
        self.assertEqual(
            gateway.health_snapshot()["prohibited_delegation_attempts"], before + 1
        )
        self.assertEqual(transport.calls, [])

    async def test_a_planted_route_with_a_read_entry_is_refused_by_the_retired_clause(self):
        # The held entry is not a read route, so the gate above refuses it on
        # that ground alone. Re-classify a copy as an automatic read so only
        # the retired clause stands between the route and dispatch.
        gateway, _server, transport = await _gateway()
        policy = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy
        # The signed policy still classifies the retired ha_get_device as an automatic
        # read; only its entry is copied here, its route is gone (HAMCP-730).
        device = policy.by_name["ha_get_device"]
        entry = dataclasses.replace(device, upstream_name=HELD_READ)
        self.assertTrue(entry.is_read_route)
        # HAMCP-730: ha_get_device is retired in 2.17; ha_get_system_health stays until 2.18.
        template = next(
            route
            for route in gateway._exposed.values()
            if route.entry.upstream_name == "ha_get_system_health"
        )
        route = dataclasses.replace(template, entry=entry)
        gateway._exposed["planted_operation_status"] = route
        with self.assertRaises(_GatewayFailure) as raised:
            await gateway._dispatch_current_route(
                exposed_name="planted_operation_status",
                arguments="not-a-dict",  # past the gate this is an argument_validation failure
                reviewed_schema={},
                policy_entry=entry,
                admission_generation=route.generation,
                contract_fingerprint=route.contract_fingerprint,
                telemetry=None,
                route_context={},
                live_contract_failure={},
            )
        self.assertEqual(raised.exception.category, "prohibited_delegation")
        self.assertEqual(transport.calls, [])


class RetiredNamesAreRefusedAtTheHttpGateway(unittest.IsolatedAsyncioTestCase):
    """Production installs the Core runtime, so an HTTP call to a retired name
    is refused as unmapped before Core and before the MCP application."""

    async def test_each_retired_name_is_refused_with_zero_provider_calls(self):
        for name in (CANARY, HELD_READ, f"ha_mcp__{HELD_READ}"):
            with self.subTest(tool=name):
                core = RecordingCore()
                gateway, app = gateway_for(core)
                body = await http_call(gateway, name, {})
                self.assertIs(tool_result(body)["isError"], True)
                payload = failure_payload(body)
                self.assertEqual(payload["error"], "CoreRequirementUnmapped")
                self.assertEqual(payload["error_code"], "unsupported_operation")
                details = payload["details"]
                self.assertFalse(details["core_authority_acquired"])
                self.assertFalse(details["provider_dispatch_occurred"])
                self.assertFalse(details["upstream_attempted"])
                self.assertEqual(details["home_assistant_request_count"], 0)
                self.assertEqual(details["upstream_request_count"], 0)
                self.assertEqual(app.calls, [])
                self.assertEqual(core.acquired, [])


class KeptReadsAreUnaffected(unittest.IsolatedAsyncioTestCase):
    async def test_the_kept_reads_still_publish(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        # HAMCP-730 (D10, 2.17) retires ha_get_device and ha_config_get_script; these
        # three stay until 2.18.  Script dependency analysis reads stored scripts
        # natively (script_config.script_dependency_reader, HAMCP-592 Q-I), so the
        # gateway's own reader is gone with the retired route.
        # HAMCP-860: the delegated ha_get_app is retired in 2.21 (native).
        self.assertNotIn("ha_get_app", tools)
        self.assertIn("ha_get_app", RETIRED_DELEGATED_READS)
        for name in ("ha_get_system_health", "ha_get_blueprint"):
            with self.subTest(tool=name):
                self.assertIn(name, tools)
                self.assertNotIn(name, RETIRED_DELEGATED_READS)
        self.assertIsNone(gateway.script_dependency_reader())
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
