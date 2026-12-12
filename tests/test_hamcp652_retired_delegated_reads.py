"""HAMCP-652: retired delegated reads (D74).

Class tests for the retirement: the exact retired set, no listing, aliasing or
dispatch of a retired name, the kept-until-2.17 reads still delegated, the
add-on tools kept, the canary unreachable, and the native twins unaffected.

HAMCP-730 (D10, 2.17) retired 11 of the kept-until-2.17 reads, the script read
among them; test_hamcp730_retired_delegated_reads.py covers that set. This
module keeps the 2.16 set retired and checks the reads still kept.
"""

from __future__ import annotations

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
from ha_mcp_engineering import routing as top_routing  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    APP_ACTION_TOOL,
    APP_READ_TOOL,
)
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
    _GatewayFailure,
)
from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_NAMES,
    registered_tools,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from test_readonly_upstream_gateway import FakeTransport, settings  # noqa: E402
from test_upstream_release_registry import (  # noqa: E402
    captured_tools,
    server_with_native_tools,
)


RETIRED = frozenset({
    "ha_get_hacs_info",
    "ha_config_get_category",
    "ha_config_get_label",
    "ha_config_get_yaml",
    "ha_config_list_groups",
    "ha_get_automation_traces",
    "ha_get_entity",
    "ha_get_history",
    "ha_get_skill_guide",
    "ha_get_zone",
    "ha_list_floors_areas",
})
# Delegated reads whose native twin was not yet equal in 2.16: kept until 2.17.
# HAMCP-730 retires the ones whose gap row merged (RETIRED_DELEGATED_READS).
KEPT_UNTIL_2_17 = frozenset({
    "ha_get_system_health",
    "ha_config_list_helpers",
    "ha_get_device",
    "ha_config_get_calendar_events",
    "ha_get_todo",
    "ha_config_get_automation",
    "ha_config_get_scene",
    "ha_config_list_dashboard_resources",
    "ha_get_entity_exposure",
    "ha_get_overview",
    "ha_get_integration",
    "ha_get_blueprint",
    "ha_config_get_script",
    # The held-read canary dispatches this held route; both leave with HAMCP-690.
    "ha_get_operation_status",
})


async def _gateway():
    transport = FakeTransport(captured_tools("9.2.0"), version="9.2.0")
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


class RetiredSet(unittest.TestCase):
    def test_the_eleven_names_stay_retired(self):
        # HAMCP-730: the 2.17 retirements join them; that module pins the union.
        self.assertLessEqual(RETIRED, RETIRED_DELEGATED_READS)
        self.assertEqual(len(RETIRED), 11)

    def test_no_retired_name_has_a_core_requirement_row(self):
        self.assertEqual(RETIRED & set(DELEGATED_CORE_REQUIREMENTS), set())

    def test_the_kept_reads_are_not_retired(self):
        self.assertEqual(RETIRED & KEPT_UNTIL_2_17, set())
        self.assertEqual(len(KEPT_UNTIL_2_17), 14)

    def test_the_operation_status_read_keeps_its_core_requirement_row(self):
        # HAMCP-730 (D10): ha_config_get_script is retired in 2.17, so it has no
        # row; ha_get_operation_status keeps its row until HAMCP-690.
        self.assertIn("ha_get_operation_status", DELEGATED_CORE_REQUIREMENTS)
        self.assertNotIn("ha_get_operation_status", RETIRED_DELEGATED_READS)
        self.assertIn("ha_config_get_script", RETIRED_DELEGATED_READS)
        self.assertNotIn("ha_config_get_script", DELEGATED_CORE_REQUIREMENTS)

    def test_the_addon_tools_are_not_retired(self):
        self.assertEqual({APP_ACTION_TOOL, APP_READ_TOOL}, {"ha_manage_app", "ha_get_app"})
        self.assertEqual({APP_ACTION_TOOL, APP_READ_TOOL} & RETIRED, set())


class RetiredReadsAreUnreachable(unittest.IsolatedAsyncioTestCase):
    async def test_no_retired_name_is_listed_aliased_or_dispatched(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        upstream_names = {route.entry.upstream_name for route in gateway._exposed.values()}
        for name in sorted(RETIRED):
            with self.subTest(tool=name):
                self.assertNotIn(name, tools)
                self.assertNotIn(name, gateway._registered_names)
                self.assertNotIn(name, upstream_names)
        # Any alias the gateway publishes is for a kept read, never a retired one.
        self.assertEqual(set(gateway._registered_names) & RETIRED, set())
        self.assertEqual(transport.attempts, [])
        self.assertEqual(transport.calls, [])
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_the_kept_reads_and_the_gateway_still_publish(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        # ha_get_operation_status is held for the canary, so it is never published.
        # HAMCP-730: the kept reads it retires in 2.17 are not published either.
        for name in sorted(KEPT_UNTIL_2_17 - RETIRED_DELEGATED_READS - {"ha_get_operation_status"}):
            with self.subTest(tool=name):
                self.assertIn(name, tools)
        for name in sorted(KEPT_UNTIL_2_17 & RETIRED_DELEGATED_READS):
            with self.subTest(tool=name):
                self.assertNotIn(name, tools)
        self.assertNotIn("ha_get_operation_status", tools)
        self.assertEqual(gateway.health_snapshot()["held_tools"], ["ha_get_operation_status"])
        self.assertEqual(transport.calls, [])

    async def test_the_optional_yaml_reader_is_withheld_for_every_purpose(self):
        from ha_mcp_engineering.providers.upstream_read_gateway import YAML_READER_PURPOSES

        gateway, _server, transport = await _gateway()
        for purpose in YAML_READER_PURPOSES:
            with self.subTest(purpose=purpose):
                self.assertIsNone(gateway.yaml_config_reader(purpose=purpose))
        self.assertEqual(transport.calls, [])

    async def test_script_dependency_analysis_does_not_need_a_delegated_read(self):
        # HAMCP-730 (D10, 2.17): ha_config_get_script is retired with its route,
        # so the gateway's own script reader is gone. Dependency analysis reads
        # stored scripts natively (application.py wires
        # script_config.script_dependency_reader, HAMCP-592 Q-I; HAMCP-687).
        gateway, _server, transport = await _gateway()
        self.assertIsNone(gateway.script_dependency_reader())
        self.assertNotIn("ha_config_get_script", RETIRED)
        self.assertIn("ha_config_get_script", RETIRED_DELEGATED_READS)
        self.assertEqual(transport.calls, [])


class DispatchTimeRetiredClause(unittest.IsolatedAsyncioTestCase):
    """The dispatch-time retired clause of ``_dispatch_current_route``.

    A retired read is never registered, so a call never reaches that clause and
    the listing tests stay green without it. The enforced gate is admission.
    This test reaches the clause on a private gateway instance by planting a
    route for a retired read in its own route table, as a regression of the
    admission step would; it adds no reachable path to the runtime. Removing the
    clause makes the planted route pass the gate, which this test then sees.
    """

    async def _planted(self, upstream_name):
        gateway, _server, transport = await _gateway()
        policy = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy
        entry = policy.by_name[upstream_name]
        # HAMCP-730: ha_get_device is retired, so the template is ha_get_overview.
        template = next(
            route
            for route in gateway._exposed.values()
            if route.entry.upstream_name == "ha_get_overview"
        )
        route = dataclasses.replace(template, entry=entry)
        gateway._exposed[f"planted_{upstream_name}"] = route
        return gateway, transport, route, entry

    async def _dispatch(self, gateway, route, entry, name):
        return await gateway._dispatch_current_route(
            exposed_name=name,
            arguments="not-a-dict",  # past the gate this is an argument_validation failure
            reviewed_schema={},
            policy_entry=entry,
            admission_generation=route.generation,
            contract_fingerprint=route.contract_fingerprint,
            telemetry=None,
            route_context={},
            live_contract_failure={},
        )

    async def test_a_planted_retired_route_is_refused_as_prohibited_delegation(self):
        for name in sorted(RETIRED_DELEGATED_READS):
            entry = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy.by_name.get(name)
            if entry is None or not entry.is_read_route:
                continue  # the optional reader and the unsupported read are not read routes
            with self.subTest(tool=name):
                gateway, transport, route, entry = await self._planted(name)
                before = gateway.health_snapshot()["prohibited_delegation_attempts"]
                with self.assertRaises(_GatewayFailure) as raised:
                    await self._dispatch(gateway, route, entry, f"planted_{name}")
                self.assertEqual(raised.exception.category, "prohibited_delegation")
                self.assertFalse(raised.exception.dispatched)
                self.assertEqual(
                    gateway.health_snapshot()["prohibited_delegation_attempts"], before + 1
                )
                self.assertEqual(transport.calls, [])

    async def test_the_same_planting_for_a_kept_read_passes_the_gate(self):
        gateway, _server, transport = await _gateway()
        entry = load_reviewed_upstream_release_registry().by_version["9.2.0"].policy.by_name["ha_get_overview"]
        route = next(
            r for r in gateway._exposed.values() if r.entry.upstream_name == "ha_get_overview"
        )
        name = next(n for n, r in gateway._exposed.items() if r is route)
        with self.assertRaises(_GatewayFailure) as raised:
            await self._dispatch(gateway, route, entry, name)
        # Past the gate: the call fails on its arguments, before any dispatch.
        self.assertEqual(raised.exception.category, "argument_validation")
        self.assertEqual(transport.calls, [])


class HeldCanaryStays(unittest.IsolatedAsyncioTestCase):
    async def test_the_canary_tool_and_method_remain_and_its_read_is_held_not_retired(self):
        gateway, server, transport = await _gateway()
        self.assertTrue(hasattr(gateway, "run_held_read_canary"))
        # The canary tool is an Engineering static tool, not a gateway-published read.
        self.assertIn("run_held_read_canary", ENGINEERING_STATIC_TOOL_NAMES)
        self.assertNotIn("ha_get_operation_status", RETIRED_DELEGATED_READS)
        self.assertNotIn("ha_get_operation_status", registered_tools(server))
        self.assertIsNotNone(importlib.util.find_spec("ha_mcp_engineering.tools.canary"))
        self.assertEqual(transport.calls, [])
        self.assertEqual(transport.attempts, [])

    def test_routing_and_capabilities_still_name_the_canary(self):
        for module in (top_routing, provider_routing):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertIn("run_held_read_canary", source, module.__name__)
        registered = {row["tool"] for row in capabilities.CAPABILITIES}
        self.assertIn("run_held_read_canary", {*registered, *ENGINEERING_STATIC_TOOL_NAMES})


class NativeTwinsAreUnaffected(unittest.TestCase):
    def test_native_yaml_and_skill_guide_stay_registered(self):
        for name in ("ha_config_get_yaml", "ha_get_skill_guide"):
            with self.subTest(tool=name):
                self.assertIn(name, ENGINEERING_STATIC_TOOL_NAMES)
                self.assertIn(name, RETIRED)  # the delegated route, not the native tool


if __name__ == "__main__":
    unittest.main()
