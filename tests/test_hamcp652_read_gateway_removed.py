"""HAMCP-652, HAMCP-877: the ha-mcp read gateway and its readmission are gone.

HAMCP-465, HAMCP-467, HAMCP-468: so are the policy, the registry and the options.

A saved value of a former option stops nothing and is not read, no capability
entry carries the former category, and nothing imports a module or a name that
was deleted.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
PACKAGE = "ha_mcp_engineering"
sys.path[:0] = [str(BETA), str(ROOT)]

from ha_mcp_engineering import application, configuration  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    build_capability_catalog,
    capability_for_tool,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.health import HealthRegistry  # noqa: E402
from ha_mcp_engineering.mcp_sdk_compatibility import registered_tools  # noqa: E402
from ha_mcp_engineering.search import public_schema  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

# What an earlier version saved for the options that are gone.
FORMER_OPTIONS = {
    "upstream_dashboard_mcp_url": "http://synthetic-hamcp652.invalid:9583/made-up-path/mcp",
    "upstream_trust_registry_enabled": True,
    "upstream_trust_registry_public_key": "synthetic-hamcp652-trust-key",
    "ha_mcp_release_registry_enabled": True,
    "ha_mcp_release_registry_public_key": "synthetic-hamcp652-release-key",
}
FORMER_CATEGORY = "upstream_read_gateway"

DELETED_MODULES = frozenset({
    f"{PACKAGE}.providers.upstream_read_gateway",
    f"{PACKAGE}.providers.ha_2026_8_device_compatibility",
    f"{PACKAGE}.providers.upstream_device_projection",
    f"{PACKAGE}.ha_mcp_readmission.ha_mcp",
    f"{PACKAGE}.ha_mcp_readmission.coordinator",
    f"{PACKAGE}.ha_mcp_readmission.registry",
    # HAMCP-898: the ha-mcp client and the two providers that used it.
    f"{PACKAGE}.providers.upstream_dashboard",
    f"{PACKAGE}.providers.operational_lifecycle",
    f"{PACKAGE}.clients.mcp",
    f"{PACKAGE}.clients.upstream_read",
    # HAMCP-652: the policy, the registry, the pin and the read contracts.
    f"{PACKAGE}.upstream_tool_policy",
    f"{PACKAGE}.compatibility_family",
    f"{PACKAGE}.clients.ha_mcp_endpoint",
    f"{PACKAGE}.ha_mcp_readmission",
    f"{PACKAGE}.ha_mcp_readmission.models",
    f"{PACKAGE}.providers.upstream_registry",
    f"{PACKAGE}.providers.upstream_contracts",
    f"{PACKAGE}.providers.upstream_blueprint",
    f"{PACKAGE}.providers.upstream_history_9_1",
    f"{PACKAGE}.providers.upstream_history_9_2",
    f"{PACKAGE}.providers.upstream_platform_reads",
    f"{PACKAGE}.providers.upstream_reads_8_6",
    f"{PACKAGE}.providers.upstream_reads_9_1",
    f"{PACKAGE}.providers.upstream_reads_9_1_config",
    f"{PACKAGE}.providers.upstream_reads_9_1_entities",
    f"{PACKAGE}.providers.upstream_reads_9_2",
    f"{PACKAGE}.providers.upstream_reads_9_2_blueprint",
    f"{PACKAGE}.providers.upstream_reads_9_2_dashboard",
    f"{PACKAGE}.providers.upstream_reads_9_2_entities",
    f"{PACKAGE}.providers.upstream_reads_9_2_keys",
    f"{PACKAGE}.providers.upstream_reads_9_2_platform",
    f"{PACKAGE}.providers.upstream_search_8_6",
    f"{PACKAGE}.providers.upstream_yaml_reader",
    f"{PACKAGE}.providers.standard_mcp",
})
DELETED_NAMES = {
    f"{PACKAGE}.clients": frozenset({
        "DashboardTransportError", "McpDashboardHandshake", "McpDashboardRead",
        "McpDashboardTransport",
    }),
    f"{PACKAGE}.clients.dashboard_analysis": frozenset({
        "bounded_mcp_read",
    }),
    f"{PACKAGE}.capabilities": frozenset({
        "delegated_tools_admitted", "reviewed_delegated_read_names",
    }),
    f"{PACKAGE}.mcp_sdk_compatibility": frozenset({
        "install_bounded_stateful_session_manager",
        "current_listed_catalog_generation",
        "install_catalog_generation_gate", "initialize_reviewed_upstream_session",
        "ReviewedProtocolClientSession", "REVIEWED_UPSTREAM_PROTOCOL_VERSION",
    }),
    f"{PACKAGE}.search.subcalls": frozenset({
        "PAGE_SIZE_LADDER", "MAX_PAGE_CALLS", "PageResult", "SubcallOutcome",
        "PageTooLarge", "page_arguments", "scan", "worst_scrub",
    }),
}


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both, so this module's
    # synthetic values do not reach another module in the same test process.
    from ha_mcp_engineering import secret_set

    secret_set.reset()


def _settings() -> Settings:
    return Settings(
        ha_url="http://synthetic-ha.invalid",
        ha_token="synthetic-token",
        access_secret="synthetic-hamcp652-secret",
        port=8100,
        audit_path="/nonexistent/audit.jsonl",
        rate_limit_per_minute=60,
        rate_limit_burst=10,
        destructive_services=frozenset(),
    )


class RetiredOptionTests(unittest.TestCase):
    def start(self, settings):
        """Run ``main`` up to the point where the server would be served."""

        served, events = [], []

        async def serve(value):
            served.append(value)

        def record(_logger, level, event, message, **fields):
            events.append((level, event, message, fields))

        with (
            patch.object(application.secret_paths, "install_stream_guard"),
            patch.object(application, "configure_secret_set"),
            patch.object(application, "configure_logging"),
            patch.object(application, "load_settings", return_value=settings),
            patch.object(application, "_serve", serve),
            patch.object(application, "log_event", record),
        ):
            application.main()
        return served, events

    def saved(self, options):
        """The settings a start reads from the saved ``options``."""

        environment = {
            "SUPERVISOR_TOKEN": "synthetic-token",
            "UPSTREAM_DASHBOARD_MCP_URL": "http://from-environment.invalid:9583/mcp",
            "UPSTREAM_TRUST_REGISTRY_PUBLIC_KEY": "synthetic-hamcp652-from-environment",
            "HA_MCP_RELEASE_REGISTRY_PUBLIC_KEY": "synthetic-hamcp652-from-environment",
        }
        with patch.dict(os.environ, environment), \
                patch.object(configuration, "_read_options", return_value=options):
            return configuration.load_settings()

    def test_a_saved_former_option_changes_no_setting(self):
        self.assertEqual(5, len(FORMER_OPTIONS))
        plain = {"access_secret": "synthetic-hamcp652-secret"}
        settings = self.saved({**plain, **FORMER_OPTIONS})
        self.assertEqual(settings, self.saved(plain))
        self.assertEqual("synthetic-hamcp652-secret", settings.access_secret)
        for name in FORMER_OPTIONS:
            with self.subTest(option=name):
                self.assertFalse(hasattr(settings, name))
        kept = repr(vars(settings))
        self.assertNotIn("from-environment", kept)
        self.assertNotIn("synthetic-hamcp652.invalid", kept)

    def test_a_saved_former_option_does_not_stop_the_start(self):
        settings = self.saved(
            {"access_secret": "synthetic-hamcp652-secret", **FORMER_OPTIONS}
        )
        served, events = self.start(settings)
        self.assertEqual(served, [settings])
        self.assertEqual([event[1] for event in events], ["server_starting"])
        self.assertNotIn("upstream_dashboard", events[0][3]["context"])

    def test_the_add_on_offers_none_of_the_former_options(self):
        offered = yaml.safe_load((BETA / "config.yaml").read_text(encoding="utf-8"))
        for part in ("options", "schema"):
            with self.subTest(part=part):
                self.assertEqual(set(), set(FORMER_OPTIONS) & set(offered[part]))
                # The signed Core list keeps its own two.
                self.assertIn("ha_core_release_registry_enabled", offered[part])
                self.assertIn("ha_core_release_registry_public_key", offered[part])

    def test_health_says_retired(self):
        health = HealthRegistry()
        health.configure(_settings(), None, None)
        snapshot = health.snapshot({"checked": False, "status": "not_checked"})
        for block in ("upstream_read_gateway", "delegated_tools"):
            self.assertEqual(snapshot[block], {"status": "retired"}, block)
        self.assertEqual(snapshot["dynamic_upstream_tool_count"], 0)


class CapabilityCategoryTests(unittest.TestCase):
    def test_no_entry_carries_the_former_category(self):
        server = get_registered_server()
        names = [tool.name for tool in registered_tools(server).values()]
        self.assertGreater(len(names), 100)
        for name in names:
            with self.subTest(tool=name):
                capability = capability_for_tool(name)
                self.assertTrue(capability)
                self.assertNotEqual(capability["category"], FORMER_CATEGORY)
        catalog = build_capability_catalog()
        self.assertEqual(catalog["dynamic_upstream"], [])
        self.assertTrue(catalog["tools"] and catalog["beta_native"])
        filtered = build_capability_catalog(category=FORMER_CATEGORY)
        for section in ("tools", "beta_native", "planned", "dynamic_upstream",
                        "provider_matrix"):
            with self.subTest(section=section):
                self.assertEqual(filtered[section], [])


class MovedSearchSchemaTests(unittest.TestCase):
    def test_the_schema_and_its_fingerprint_are_unchanged(self):
        self.assertEqual(
            public_schema.schema_fingerprint(public_schema.HA_SEARCH_SCHEMA),
            "c6bd01c71eea48b7fbe75c8d86f762b2336ab685e99b3e16acd91bed73e3d5bf",
        )
        mixed = {"b": ["é", None, 1.5], "a": {"d": True, "c": "\u2028"}}
        self.assertEqual(public_schema.canonical_json(mixed),
                         '{"a":{"c":"\u2028","d":true},"b":["é",null,1.5]}'.encode())
        with self.assertRaises(ValueError):
            public_schema.canonical_json(float("nan"))


def _package_of(path: Path) -> list[str]:
    """The package a module's relative imports start from."""

    for base in (BETA, ROOT):
        if path.is_relative_to(base):
            return list(path.relative_to(base).parent.parts)
    raise ValueError(path)


def deleted_imports(source: str, package: list[str]) -> list[str]:
    """Every deleted module or name that ``source`` imports."""

    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets = [(alias.name, None) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            prefix = package[:len(package) - node.level + 1] if node.level else []
            module = ".".join([*prefix, *filter(None, [node.module])])
            targets = [(module, alias.name) for alias in node.names]
        else:
            continue
        for module, name in targets:
            if module in DELETED_MODULES or f"{module}.{name}" in DELETED_MODULES:
                found.append(module if module in DELETED_MODULES else f"{module}.{name}")
            elif name in DELETED_NAMES.get(module, ()):
                found.append(f"{module}.{name}")
    return found


class DeletedImportTests(unittest.TestCase):
    def test_the_deleted_modules_have_no_file(self):
        for module in DELETED_MODULES:
            with self.subTest(module=module):
                path = BETA / module.replace(".", "/")
                self.assertFalse(path.with_suffix(".py").exists())
                self.assertFalse((path / "__init__.py").exists())

    def test_nothing_imports_a_deleted_module_or_name(self):
        paths = [
            *(BETA / PACKAGE).rglob("*.py"),
            *(ROOT / "scripts").glob("*.py"),
            # A fixture's generator names the old commit it ran on.
            *(path for path in (ROOT / "tests").rglob("*.py")
              if not path.is_relative_to(ROOT / "tests" / "fixtures")),
        ]
        self.assertGreater(len(paths), 1000)
        needles = {name.rpartition(".")[2] for name in DELETED_MODULES}
        needles.update(name for names in DELETED_NAMES.values() for name in names)
        for path in paths:
            source = path.read_text(encoding="utf-8")
            if any(needle in source for needle in needles):
                found = deleted_imports(source, _package_of(path))
                self.assertEqual(found, [], str(path.relative_to(ROOT)))

    def test_the_scan_finds_each_way_to_import_one(self):
        package = [PACKAGE, "tools"]
        for source, expected in (
            ("from ..providers import upstream_read_gateway",
             f"{PACKAGE}.providers.upstream_read_gateway"),
            ("from ..providers.upstream_read_gateway import X",
             f"{PACKAGE}.providers.upstream_read_gateway"),
            ("from ..providers import operational_lifecycle",
             f"{PACKAGE}.providers.operational_lifecycle"),
            ("from ..clients import McpDashboardTransport",
             f"{PACKAGE}.clients.McpDashboardTransport"),
            ("from ..clients.ha_mcp_endpoint import NoRedirectBinding",
             f"{PACKAGE}.clients.ha_mcp_endpoint"),
            ("from .. import upstream_tool_policy",
             f"{PACKAGE}.upstream_tool_policy"),
            (f"import {PACKAGE}.ha_mcp_readmission.registry",
             f"{PACKAGE}.ha_mcp_readmission.registry"),
            (f"from {PACKAGE}.search.subcalls import scan as s",
             f"{PACKAGE}.search.subcalls.scan"),
            ("def f():\n    from ..capabilities import delegated_tools_admitted",
             f"{PACKAGE}.capabilities.delegated_tools_admitted"),
        ):
            with self.subTest(source=source):
                self.assertEqual(deleted_imports(source, package), [expected])
        self.assertEqual(
            deleted_imports("from ..search.subcalls import body_match_unsafe", package), [])
        # The gateway of the same name under ``governance`` stays.
        self.assertEqual(deleted_imports(
            "from ..governance.operational_lifecycle import X", package), [])


# What the SDK offers to open a client session, under the names it exports.
_CLIENT_NAMES = frozenset({
    "ClientSession", "ClientSessionGroup", "sse_client", "stdio_client",
    "streamable_http_client", "streamablehttp_client", "websocket_client",
})


def _mcp_client_uses(source: str) -> list[int]:
    """Lines that import, name or call a part of the MCP SDK's client.

    Two names of the add-on's own stay allowed: ``aiohttp.ClientSession``, and
    ``websocket_client`` (its Home Assistant client) as long as nobody calls it
    like the SDK's function of that name.
    """

    tree = ast.parse(source)
    packages = {"mcp"} | {
        alias.asname for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names if alias.name == "mcp" and alias.asname
    }

    def in_client(name: str | None) -> bool:
        return name == "mcp.client" or (name or "").startswith("mcp.client.")

    def uses(node: ast.AST) -> bool:
        if isinstance(node, ast.Import):
            return any(in_client(alias.name) for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            return (in_client(node.module) or bool(names & _CLIENT_NAMES)
                    or (node.module == "mcp" and bool(names & {"client", "*"})))
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and in_client(node.value)
        if isinstance(node, ast.Call):
            return getattr(node.func, "id", getattr(node.func, "attr", "")) == "websocket_client"
        if isinstance(node, ast.Name):
            return node.id in _CLIENT_NAMES - {"websocket_client"}
        if isinstance(node, ast.Attribute):
            owner = node.value.id if isinstance(node.value, ast.Name) else None
            if node.attr == "client":
                return owner in packages
            return (node.attr in _CLIENT_NAMES - {"websocket_client"}
                    and (owner, node.attr) != ("aiohttp", "ClientSession"))
        return False

    return sorted({node.lineno for node in ast.walk(tree) if uses(node)})


class NoMcpClientTests(unittest.TestCase):
    def test_no_module_of_the_add_on_opens_an_mcp_client_session(self):
        paths = sorted((BETA / PACKAGE).rglob("*.py"))
        self.assertGreater(len(paths), 100)
        found = {
            path.relative_to(BETA / PACKAGE).as_posix(): lines
            for path in paths
            if (lines := _mcp_client_uses(path.read_text(encoding="utf-8")))
        }
        self.assertEqual({}, found)

    def test_the_scan_sees_each_form(self):
        for source in (
            "from mcp import ClientSession\n",
            "from mcp import ClientSession as Session\n",
            "from mcp import ClientSessionGroup\n",
            "from mcp import stdio_client\n",
            "from mcp import client\n",
            "from mcp import client as c\n",
            "from mcp import types, client\n",
            "from mcp import *\n",
            "import mcp.client\n",
            "import mcp.client.sse\n",
            "import mcp.client.session as s\n",
            "from mcp.client import session\n",
            "from mcp.client.session import *\n",
            "from mcp.client.stdio import stdio_client\n",
            "from mcp.client.streamable_http import streamablehttp_client\n",
            "from mcp.client.websocket import websocket_client\n",
            "importlib.import_module('mcp.client.sse')\n",
            # Used without an import that shows it.
            "s = ClientSession(read, write)\n",
            "s = mcp.ClientSession(read, write)\n",
            "s = module.ClientSessionGroup()\n",
            "c = mcp.client\n",
            "import mcp as sdk\nsdk.client.sse\n",
            "c = stdio_client(server)\n",
            "c = mcp.stdio_client(server)\n",
            "c = websocket_client(url)\n",
            "c = module.websocket_client(url)\n",
            "c = streamable_http_client(url)\n",
            "async def f(url):\n    async with streamablehttp_client(url):\n        pass\n",
            "async def f(m, url):\n    async with m.sse_client(url):\n        pass\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(_mcp_client_uses(source))

    def test_the_scan_allows_the_server_side_and_the_add_ons_own_names(self):
        for source in (
            "from mcp.server import fastmcp\n",
            "import mcp.server.fastmcp\n",
            "from mcp.server.fastmcp import FastMCP\n",
            "from mcp.server.fastmcp.tools.base import Tool\n",
            "from mcp import types\n",
            "import mcp.types as types\n",
            "from mcp.types import ToolAnnotations\n",
            # Not the SDK's: an HTTP session, and the Home Assistant websocket.
            "s = aiohttp.ClientSession(timeout=timeout)\n",
            "def f(websocket_client):\n    return websocket_client.command('x')\n",
            "self.websocket_client = websocket_client\n",
        ):
            with self.subTest(source=source):
                self.assertEqual([], _mcp_client_uses(source))


if __name__ == "__main__":
    unittest.main()
