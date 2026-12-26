"""HAMCP-730: the 2.17 retirement of delegated reads (D10, plan unit B12).

Class tests for the retirement: the exact retired set (the 2.16 set of
HAMCP-652, with ha_get_operation_status from HAMCP-690, plus the 2.17 set), no
listing, aliasing or dispatch of a retired name, no Core requirement row for
one, the script read retired with dependency analysis still served by the
native reader, and the delegated reads that stay (their gap rows are open or
held for 2.18) still published.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    INTERNAL_ONLY_DELEGATED_READ_TOOLS,
    RETIRED_DELEGATED_READ_TOOLS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.providers.upstream_read_gateway import (  # noqa: E402
    UpstreamReadGateway,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import registered_tools  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    load_reviewed_upstream_release_registry,
)
from support.retired_2_17 import RETIRED_2_17  # noqa: E402
from support.retired_2_21 import RETIRED_2_21  # noqa: E402
from test_hamcp652_retired_delegated_reads import RETIRED as RETIRED_2_16  # noqa: E402
from test_readonly_upstream_gateway import FakeTransport, settings  # noqa: E402
from test_upstream_release_registry import (  # noqa: E402
    captured_tools,
    server_with_native_tools,
)


# Delegated reads that are not retired by this change. Each later 2.17
# retirement moves its name from here to RETIRED_2_17 in its own commit.
STILL_DELEGATED = frozenset({
    "ha_get_blueprint",  # B9, HAMCP-686
    "ha_get_system_health",  # 2.18
})
# Kept delegated routes that are not published under their own name: the
# internal search subcall read and the upstream blueprint tool, published as the
# ha_get_blueprint read.  (HAMCP-690 retired the held canary read.)
NOT_PUBLISHED = frozenset({"ha_search", "ha_manage_blueprints"})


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


_SPEC = importlib.util.spec_from_file_location(
    "hamcp730_exact_image_acceptance",
    ROOT / "scripts" / "exact_image_read_gateway_acceptance.py",
)
acceptance = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(acceptance)


class RetiredSet(unittest.TestCase):
    def test_the_retired_set_is_the_2_16_set_plus_the_2_17_set(self):
        # HAMCP-860: plus the 2.21 set (ha_get_app, native Supervisor read).
        self.assertEqual(RETIRED_DELEGATED_READS, RETIRED_2_16 | RETIRED_2_17 | RETIRED_2_21)
        self.assertEqual(len(RETIRED_2_16 & RETIRED_2_17), 0)
        self.assertEqual(len((RETIRED_2_16 | RETIRED_2_17) & RETIRED_2_21), 0)
        self.assertEqual(len(RETIRED_2_17), 14)
        self.assertEqual(len(RETIRED_DELEGATED_READ_TOOLS), len(RETIRED_DELEGATED_READS))

    def test_no_retired_name_has_a_core_requirement_row(self):
        self.assertEqual(RETIRED_DELEGATED_READS & set(DELEGATED_CORE_REQUIREMENTS), set())

    def test_the_kept_reads_are_not_retired_and_keep_their_core_requirement_rows(self):
        for name in sorted(STILL_DELEGATED | NOT_PUBLISHED):
            with self.subTest(tool=name):
                self.assertNotIn(name, RETIRED_DELEGATED_READS)
                self.assertIn(name, DELEGATED_CORE_REQUIREMENTS)

    def test_every_core_requirement_row_is_a_kept_read(self):
        self.assertEqual(
            set(DELEGATED_CORE_REQUIREMENTS) - STILL_DELEGATED - NOT_PUBLISHED, set()
        )
        self.assertIn("ha_search", INTERNAL_ONLY_DELEGATED_READ_TOOLS)

    def test_the_routes_comment_names_the_native_script_reader(self):
        source = Path(
            BETA, "ha_mcp_engineering", "ha_core_readmission", "routes.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("this route through UpstreamReadGateway.script_dependency_reader", source)
        self.assertIn("script_config.script_dependency_reader", source)


class RetiredReadsAreUnreachable(unittest.IsolatedAsyncioTestCase):
    async def test_no_2_17_retired_name_is_listed_aliased_or_dispatched(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        upstream_names = {route.entry.upstream_name for route in gateway._exposed.values()}
        for name in sorted(RETIRED_2_17):
            with self.subTest(tool=name):
                self.assertNotIn(name, tools)
                self.assertNotIn(name, gateway._registered_names)
                self.assertNotIn(name, upstream_names)
        self.assertEqual(set(gateway._registered_names) & RETIRED_DELEGATED_READS, set())
        self.assertEqual(transport.attempts, [])
        self.assertEqual(transport.calls, [])
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_the_still_delegated_reads_are_published(self):
        gateway, server, transport = await _gateway()
        tools = registered_tools(server)
        self.assertEqual(set(gateway._exposed), STILL_DELEGATED)
        for name in sorted(STILL_DELEGATED):
            with self.subTest(tool=name):
                self.assertIn(name, tools)
        upstream_names = {route.entry.upstream_name for route in gateway._exposed.values()}
        self.assertEqual(upstream_names & RETIRED_DELEGATED_READS, set())
        self.assertEqual(gateway._exposed["ha_get_blueprint"].entry.upstream_name, "ha_manage_blueprints")
        self.assertEqual(transport.calls, [])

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


class StrictFullLaneLastFailureCategory(unittest.IsolatedAsyncioTestCase):
    """The CI strict-full lane failed on 8bcc5bab: with every 9.2.0 error
    contract naming a retired read, no error call runs after the prevalidation
    probe, so the probe's argument_validation stays the last call failure."""

    async def test_the_probe_refusal_is_the_last_failure_when_no_error_call_runs(self):
        gateway, _server, transport = await _gateway()
        automatic = set(gateway._exposed)
        contracts = {
            name: expected
            for name, expected in acceptance.UPSTREAM_ERROR_CALLS.items()
            if expected["tool"] in automatic
            and (expected.get("reviewed_versions") is None or "9.2.0" in expected["reviewed_versions"])
        }
        self.assertEqual(contracts, {})
        self.assertEqual(
            acceptance.expected_last_call_failure_category_after(contracts),
            "argument_validation",
        )
        self.assertIsNone(gateway.health_snapshot()["last_call_failure_category"])
        _, token = begin_request("synthetic-hamcp730-prevalidation")
        try:
            result = json.loads(
                await gateway._registered_tool_registry.snapshot()["ha_get_blueprint"].run(
                    {"unknown": "value"}
                )
            )
        finally:
            end_request(token)
        self.assertIs(result["success"], False)
        self.assertEqual(result["error_code"], "invalid_request")
        self.assertEqual(result["details"]["failure_category"], "argument_validation")
        self.assertEqual(transport.calls, [])
        self.assertEqual(
            gateway.health_snapshot()["last_call_failure_category"],
            acceptance.expected_last_call_failure_category_after(contracts),
        )

    def test_a_later_error_call_still_decides_the_last_failure(self):
        expected = acceptance.expected_last_call_failure_category_after
        operational = {"failure_category": "upstream_error"}
        outcome = {"failure_category": "entity_not_found"}
        self.assertEqual(expected({"a": outcome, "b": operational}), "upstream_error")
        self.assertIsNone(expected({"a": operational, "b": outcome}))


if __name__ == "__main__":
    unittest.main()
