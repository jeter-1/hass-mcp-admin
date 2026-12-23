"""HAMCP-809 (D124b): 2.19 ships the beta.23 add-on surface.

- the catalog's add-on rows and the served add-on tool equal beta.23
  (``v2.4.2-beta.23``) exactly, and ``ha_get_app`` is not served statically;
- ``ha_get_app`` is the beta.23 delegated, platform-wrapped ha-mcp read: not
  retired, with its beta.23 Core requirement;
- the add-on's Supervisor role is ``homeassistant``, the beta.23 value;
- no Supervisor ``/addons`` call is reachable: the native read has no route
  policy and is not imported by the gateway, and a direct call of the dormant
  code is refused before any request;
- a delegated ``ha_get_app`` call is audited as in beta.23: the upstream read
  gateway provider, no fallback, and argument names only.

Every slug and value is synthetic.
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    capability_for_tool,
    replace_dynamic_upstream_capabilities,
)
from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.request_context import current_telemetry  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.tools.registry import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_NAMES,
    get_registered_server,
)
from ha_mcp_engineering.upstream_tool_policy import load_upstream_tool_policy  # noqa: E402
from tests.support.advertised_tool import advertised_tool  # noqa: E402
from tests.test_hamcp809_get_app_native import Supervisor, addon, call  # noqa: E402
from tests.test_readonly_upstream_gateway import SECRET, settings  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
ADDON_TOOLS = ("ha_get_app", "create_addon_restart_plan")
# Computed from the v2.4.2-beta.23 tree with the same function below.
BETA23_ADDON_ROWS_SHA256 = (
    "ced53ee304fa9bceb7a65c00444ff80c79f7ae61b131212da5198dff1f3dd4db"
)
BETA23_RESTART_TOOL_SHA256 = (
    "e3782ba9e4dddf50bb3bccf08c25d79195e8558a8859329a1dfda5d63dd66f9a"
)


def addon_rows_digest() -> str:
    rows = sorted(
        (
            [table_name, row]
            for table_name, table in (
                ("CAPABILITIES", capabilities.CAPABILITIES),
                ("BETA_NATIVE_CAPABILITIES", capabilities.BETA_NATIVE_CAPABILITIES),
                ("CAPABILITY_PROVIDER_MATRIX", capabilities.CAPABILITY_PROVIDER_MATRIX),
            )
            for row in table
            if row["tool"] in ADDON_TOOLS
        ),
        key=lambda item: (item[0], item[1]["tool"]),
    )
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, default=str).encode()
    ).hexdigest()


def served_tools():
    return get_registered_server()._tool_manager


class CatalogTests(unittest.TestCase):
    def test_the_addon_catalog_rows_equal_beta23(self):
        self.assertEqual(addon_rows_digest(), BETA23_ADDON_ROWS_SHA256)

    def test_the_served_restart_tool_equals_beta23(self):
        tool = served_tools().get_tool("create_addon_restart_plan")
        digest = hashlib.sha256(
            json.dumps(
                {"d": tool.description, "p": tool.parameters}, sort_keys=True
            ).encode()
        ).hexdigest()
        self.assertEqual(digest, BETA23_RESTART_TOOL_SHA256)

    def test_the_only_static_addon_tool_is_the_restart_plan(self):
        names = {
            tool.name
            for tool in served_tools().list_tools()
            if "addon" in tool.name
            or tool.name.endswith("_app")
            or "supervisor" in tool.name
        }
        self.assertEqual(names, {"create_addon_restart_plan"})
        self.assertNotIn("ha_get_app", ENGINEERING_STATIC_TOOL_NAMES)
        self.assertIsNone(served_tools().get_tool("ha_get_app"))
        self.assertNotIn(
            "ha_get_app",
            {row["tool"] for row in capabilities.BETA_NATIVE_CAPABILITIES},
        )


class DelegatedRouteTests(unittest.TestCase):
    def test_ha_get_app_is_the_beta23_delegated_read(self):
        self.assertNotIn("ha_get_app", RETIRED_DELEGATED_READS)
        self.assertEqual(
            DELEGATED_CORE_REQUIREMENTS["ha_get_app"], ("core.basic_websocket_read",)
        )
        (entry,) = [
            tool
            for tool in load_upstream_tool_policy().tools
            if tool.exposed_name == "ha_get_app"
        ]
        self.assertEqual(entry.upstream_name, "ha_get_app")
        self.assertEqual(entry.classification, "mixed_or_requires_wrapper")
        self.assertEqual(
            entry.argument_restrictions, ("ha-mcp-9.2.0-platform-apps-v1",)
        )
        (row,) = [
            row
            for row in capabilities.CAPABILITY_PROVIDER_MATRIX
            if row["tool"] == "ha_get_app"
        ]
        self.assertEqual(row["selected_provider"], "upstream_platform_reads")
        self.assertEqual(row["fallback_policy"], "none")


class ConfigRoleTests(unittest.TestCase):
    def test_the_supervisor_role_is_homeassistant(self):
        config = yaml.safe_load(
            (ROOT / "hass_mcp_engineering_beta" / "config.yaml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(config["hassio_role"], "homeassistant")


def imported_modules(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


class NoSupervisorAddonsReachTests(unittest.TestCase):
    def test_the_native_read_has_no_route_policy(self):
        self.assertNotIn("ha_get_app", provider_routing.TOOL_CAPABILITY_POLICY)
        self.assertNotIn("ha_get_app", provider_routing.ANALYTICAL_PROVIDER_POLICIES)
        decision = provider_routing.routing_for_tool("ha_get_app")
        self.assertEqual(decision.route, provider_routing.CapabilityRoute.UNSUPPORTED)
        self.assertIsNone(decision.preferred_provider)

    def test_no_served_module_imports_the_native_read(self):
        for module in ("routing.py", "tools/registry.py", "application.py"):
            with self.subTest(module=module):
                names = imported_modules(PACKAGE / module)
                self.assertEqual(
                    {name for name in names if name.endswith("addons")}, set()
                )

    def test_routing_has_no_ha_get_app_special_case(self):
        source = (PACKAGE / "routing.py").read_text(encoding="utf-8")
        self.assertNotIn("ha_get_app", source)

    def test_a_direct_call_of_the_dormant_read_sends_nothing(self):
        supervisor = Supervisor([addon("local_synthetic_tool")])
        reply, _ = call({}, supervisor)
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error_code"], "provider_prohibited")
        self.assertEqual(supervisor.requests, [])


class DelegatedAuditTests(unittest.IsolatedAsyncioTestCase):
    """A delegated ``ha_get_app`` call is audited as in beta.23."""

    async def test_the_audit_record_names_the_upstream_provider(self):
        async def app(_scope, _receive, send):
            telemetry = current_telemetry()
            telemetry.audit_context.update(
                {
                    "upstream_version_evidence": "9.2.0",
                    "upstream_identity_status": "accepted",
                }
            )
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "d124b-audit",
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"success": True, "operation": "ha_get_app"}
                                ),
                            }
                        ],
                        "isError": False,
                    },
                }
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})

        # The record the gateway publishes for an admitted delegated read.
        replace_dynamic_upstream_capabilities(
            (
                {
                    "tool": "ha_get_app",
                    "upstream_tool": "ha_get_app",
                    "status": "delegated",
                    "category": "upstream_read_gateway",
                    "risk": "read",
                    "operation_class": "automatic_read",
                    "provider": "upstream_read_gateway",
                    "fallback": "none",
                },
            ),
            {},
        )
        try:
            published = capability_for_tool("ha_get_app")
            with tempfile.TemporaryDirectory() as directory:
                audit_path = Path(directory) / "audit.jsonl"
                routed = AuthenticatedMcpGateway(
                    app,
                    replace(settings(), audit_path=str(audit_path)),
                    AuditLogger(str(audit_path), SECRET),
                )
                request = {
                    "jsonrpc": "2.0",
                    "id": "d124b-audit",
                    "method": "tools/call",
                    "params": {
                        "name": "ha_get_app",
                        "arguments": {"source": "installed", "include_stats": False},
                    },
                }
                delivered = False

                async def receive():
                    nonlocal delivered
                    if delivered:
                        return {"type": "http.disconnect"}
                    delivered = True
                    return {
                        "type": "http.request",
                        "body": json.dumps(request).encode(),
                        "more_body": False,
                    }

                async def send(_message):
                    return None

                with advertised_tool("ha_get_app", "include_stats", "source"):
                    await routed(
                        {
                            "type": "http",
                            "method": "POST",
                            "path": f"/{SECRET}/mcp",
                            "raw_path": f"/{SECRET}/mcp".encode(),
                            "headers": [
                                (b"host", b"127.0.0.1:8100"),
                                (b"content-type", b"application/json"),
                                (b"x-request-id", b"d124b-audit"),
                            ],
                            "client": ("127.0.0.1", 1),
                        },
                        receive,
                        send,
                    )
                record = json.loads(
                    audit_path.read_text(encoding="utf-8").splitlines()[-1]
                )
        finally:
            replace_dynamic_upstream_capabilities((), {})

        self.assertEqual(published["provider"], "upstream_read_gateway")
        self.assertEqual(published["fallback"], "none")
        self.assertEqual(record["tool_name"], "ha_get_app")
        self.assertEqual(record["capability_classification"], "delegated")
        self.assertEqual(record["operation_category"], "upstream_read_gateway")
        self.assertEqual(
            record["parameters"],
            {
                "argument_fields": ["include_stats", "source"],
                "classification": "automatic_read",
                "provider": "upstream_read_gateway",
                "upstream_identity_status": "accepted",
                "upstream_version_evidence": "9.2.0",
            },
        )
        self.assertNotIn(SECRET, json.dumps(record))


if __name__ == "__main__":
    unittest.main()
