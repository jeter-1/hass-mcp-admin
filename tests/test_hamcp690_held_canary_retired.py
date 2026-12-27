"""HAMCP-690: run_held_read_canary removed and ha_get_operation_status retired.

Class tests for the retirement (D77, J10). The canary tool is gone from every
surface that named it: registration, capability metadata, provider routing,
Core independence, the provider capability enum and the gateway consumer
classes. Its only dispatched read, ha_get_operation_status, joins the retired
delegated reads, and its Core requirement row goes; HAMCP-652 deleted the read
gateway itself. The signed upstream policy is unchanged and still
classifies the read held_for_canary; Engineering refuses it all the same.
All values are synthetic or come from the committed reviewed captures.
"""

from __future__ import annotations

import asyncio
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
from ha_mcp_engineering.providers.models import ProviderCapability  # noqa: E402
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
from ha_mcp_engineering.ha_core_readmission.routes import RETIRED_DELEGATED_READS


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

    def test_the_canary_module_is_gone(self):
        self.assertIsNone(importlib.util.find_spec("ha_mcp_engineering.tools.canary"))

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


if __name__ == "__main__":
    unittest.main()
