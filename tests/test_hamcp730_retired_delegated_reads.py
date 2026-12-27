"""HAMCP-730, HAMCP-897: every delegated ha-mcp read is retired.

Class tests for the retirement: the exact retired set (the 2.16 set of
HAMCP-652, with ha_get_operation_status from HAMCP-690, the 2.17 set and both
2.21 sets), no listing, aliasing or dispatch of a retired name, no Core
requirement row for one, and the script read retired with dependency analysis
still served by the native reader.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    INTERNAL_ONLY_DELEGATED_READS,
    RETIRED_DELEGATED_READ_TOOLS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
)
from ha_mcp_engineering.tools import registered_tools  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from support.retired_2_17 import RETIRED_2_17  # noqa: E402
from support.retired_2_21 import RETIRED_2_21, RETIRED_2_21_LAST  # noqa: E402
from test_hamcp652_retired_delegated_reads import RETIRED as RETIRED_2_16  # noqa: E402
from test_readonly_upstream_gateway import FakeTransport, settings  # noqa: E402
from test_upstream_release_registry import (  # noqa: E402
    captured_tools,
    server_with_native_tools,
)


# Retired delegated names that an Engineering-native tool now owns.
NATIVE_NAMES = frozenset({"ha_config_get_yaml", "ha_get_app", "ha_get_skill_guide", "ha_search"})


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
    def test_the_retired_set_is_the_union_of_every_release_s_set(self):
        # HAMCP-860: ha_get_app; HAMCP-897: the last four.
        sets = (RETIRED_2_16, RETIRED_2_17, RETIRED_2_21, RETIRED_2_21_LAST)
        self.assertEqual(RETIRED_DELEGATED_READS, frozenset().union(*sets))
        self.assertEqual(sum(map(len, sets)), len(RETIRED_DELEGATED_READS))
        self.assertEqual(len(RETIRED_2_17), 14)
        self.assertEqual(len(RETIRED_DELEGATED_READ_TOOLS), len(RETIRED_DELEGATED_READS))

    def test_no_read_is_internal_only_or_has_a_core_requirement_row(self):
        self.assertEqual(INTERNAL_ONLY_DELEGATED_READS, frozenset())
        self.assertEqual(DELEGATED_CORE_REQUIREMENTS, {})

    def test_every_read_any_reviewed_release_routes_is_retired(self):
        releases = load_reviewed_upstream_release_registry().by_version
        self.assertTrue(releases)
        for version, release in releases.items():
            with self.subTest(version=version):
                reads = {entry.upstream_name for entry in release.policy.tools if entry.is_read_route}
                self.assertTrue(reads)
                self.assertEqual(reads - RETIRED_DELEGATED_READS, set())

    def test_the_routes_comment_names_the_native_script_reader(self):
        source = Path(
            BETA, "ha_mcp_engineering", "ha_core_readmission", "routes.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("this route through UpstreamReadGateway.script_dependency_reader", source)
        self.assertIn("script_config.script_dependency_reader", source)


class RetiredReadsAreUnreachable(unittest.IsolatedAsyncioTestCase):
    async def test_no_retired_name_is_listed_aliased_or_dispatched(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        upstream_names = {route.entry.upstream_name for route in gateway._exposed.values()}
        for name in sorted(RETIRED_DELEGATED_READS - NATIVE_NAMES):
            with self.subTest(tool=name):
                self.assertNotIn(name, tools)
                self.assertNotIn(name, gateway._registered_names)
                self.assertNotIn(name, upstream_names)
        self.assertEqual(set(gateway._registered_names), set())
        self.assertEqual(gateway._exposed, {})
        self.assertEqual(transport.attempts, [])
        self.assertEqual(transport.calls, [])
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_the_gateway_script_reader_is_retired_with_its_route(self):
        # Production dependency analysis reads stored scripts natively
        # (application.py wires script_config.script_dependency_reader,
        # HAMCP-592 Q-I); the gateway's own reader needs the retired route.
        gateway, _server, transport = await _gateway()
        self.assertIsNone(gateway.script_dependency_reader())
        self.assertEqual(transport.calls, [])


class NativeScriptReaderIsWired(unittest.TestCase):
    def test_application_wires_the_native_script_reader(self):
        source = Path(BETA, "ha_mcp_engineering", "application.py").read_text(encoding="utf-8")
        self.assertIn(
            "script_reader_factory = (\n"
            "        lambda: script_config.script_dependency_reader(audit=audit)\n"
            "    )",
            source,
        )
        self.assertNotIn("UPSTREAM_READ_GATEWAY.script_dependency_reader", source)


if __name__ == "__main__":
    unittest.main()
