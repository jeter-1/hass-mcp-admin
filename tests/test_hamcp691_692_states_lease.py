"""HAMCP-691/692: search_entities and list_automations lease the states list.

Both tools send ``GET /api/states`` (tools/compatibility.py).  Their static
Core rows named only core.direct_entity_state_read (one entity's state) and
core.automation_configuration_read, and neither profile declares the states
list; core.basic_rest_read does (``rest_states_list``).  Each row now also
names core.basic_rest_read, so a Core that does not admit it refuses the tool
before the MCP application, with zero provider or Home Assistant calls.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    CORE_CAPABILITY_PROFILES,
)
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    STATIC_TOOL_CORE_REQUIREMENTS,
    static_tool_requirements,
)
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
# Imported as a module so unittest does not collect its test classes here.
import tests.test_ha_core_2026_9_integration as core9  # noqa: E402
from tests.test_readonly_upstream_gateway import settings  # noqa: E402


STATES_LIST_TOOLS = {
    # HAMCP-691
    "search_entities": ("core.basic_rest_read", "core.direct_entity_state_read"),
    # HAMCP-692
    "list_automations": ("core.automation_configuration_read", "core.basic_rest_read"),
}


def _checks(profile_id: str) -> tuple[str, ...]:
    profile = next(p for p in CORE_CAPABILITY_PROFILES if p.capability_id == profile_id)
    return profile.required_checks


class StatesListRowTests(unittest.TestCase):
    def test_each_row_names_the_profile_that_declares_the_states_list(self):
        for tool, expected in STATES_LIST_TOOLS.items():
            with self.subTest(tool=tool):
                self.assertEqual(
                    tuple(sorted(STATIC_TOOL_CORE_REQUIREMENTS[tool])), expected
                )
                self.assertEqual(
                    tuple(sorted(static_tool_requirements(tool, {}))), expected
                )

    def test_the_added_profile_is_the_one_that_checks_the_states_list(self):
        self.assertIn("rest_states_list", _checks("core.basic_rest_read"))
        # The original row profiles do not check the states list, which is
        # why each row needed the addition.
        for profile in ("core.direct_entity_state_read", "core.automation_configuration_read"):
            with self.subTest(profile=profile):
                self.assertNotIn("rest_states_list", _checks(profile))


class StatesListLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities

        replace_dynamic_upstream_capabilities((), {})

    async def _gateway(self, evidence):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(
            core9._snapshot("2026.9.1", evidence=evidence)
        )
        app = core9._RecordingMcpApp()
        configured = settings()
        gateway = AuthenticatedMcpGateway(
            app,
            configured,
            AuditLogger("unused", configured.access_secret, enabled=False),
            core_runtime=runtime,
        )
        return gateway, app, runtime

    async def test_without_basic_rest_read_each_tool_refuses_before_the_provider(self):
        evidence = [
            item
            for item in core9._core_2026_9_evidence(version="2026.9.1")
            if item["capability_id"] != "core.basic_rest_read"
        ]
        gateway, app, runtime = await self._gateway(evidence)
        for tool in STATES_LIST_TOOLS:
            with self.subTest(tool=tool):
                refused = await core9.Core20269StaticRouteTests._call(gateway, tool)
                self.assertIn(b"CoreCapabilityUnavailable", refused)
        # The MCP application owns every REST call; nothing entered it, so
        # zero GET /api/states was sent.
        self.assertEqual(app.calls, [])
        self.assertEqual(runtime.health_snapshot()["fallback_count"], 0)

    async def test_with_every_row_profile_admitted_each_tool_reaches_the_provider(self):
        gateway, app, _runtime = await self._gateway(
            core9._core_2026_9_evidence(version="2026.9.1")
        )
        for tool in STATES_LIST_TOOLS:
            with self.subTest(tool=tool):
                before = len(app.calls)
                admitted = await core9.Core20269StaticRouteTests._call(gateway, tool)
                self.assertNotIn(b"CoreCapabilityUnavailable", admitted)
                self.assertEqual(len(app.calls), before + 1)


if __name__ == "__main__":
    unittest.main()
