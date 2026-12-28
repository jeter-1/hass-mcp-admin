"""HAMCP-652, HAMCP-877: the ha-mcp read gateway and its readmission are gone.

The option that switched them on is named once at start and stops nothing, no
capability entry carries the former category, and nothing imports a module or
a name that was deleted.
"""

from __future__ import annotations

import ast
import base64
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
PACKAGE = "ha_mcp_engineering"
sys.path[:0] = [str(BETA), str(ROOT)]

from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
)

from ha_mcp_engineering import application, upstream_tool_policy  # noqa: E402
from ha_mcp_engineering.capabilities import (  # noqa: E402
    build_capability_catalog,
    capability_for_tool,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.health import HealthRegistry  # noqa: E402
from ha_mcp_engineering.mcp_sdk_compatibility import registered_tools  # noqa: E402
from ha_mcp_engineering.providers.upstream_reads_9_2 import PUBLIC_SCHEMAS  # noqa: E402
from ha_mcp_engineering.search import public_schema  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

OPTION = "ha_mcp_release_registry_enabled"
SYNTHETIC_KEY = "synthetic-hamcp652-not-a-key"
# Missing, malformed and valid: what the option's key could be before 2.21.0.
KEYS = {
    "missing": "",
    "malformed": SYNTHETIC_KEY,
    "valid": base64.b64encode(
        Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        .public_key()
        .public_bytes_raw()
    ).decode("ascii"),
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
})
DELETED_NAMES = {
    f"{PACKAGE}.clients": frozenset({
        "DashboardTransportError", "McpDashboardHandshake", "McpDashboardRead",
        "McpDashboardTransport",
    }),
    f"{PACKAGE}.clients.dashboard_analysis": frozenset({
        "bounded_mcp_read",
    }),
    f"{PACKAGE}.clients.ha_mcp_endpoint": frozenset({
        "NoRedirectBinding", "UpstreamEndpointRefused",
        "ha_mcp_no_redirect_client_factory", "require_selector_agreement",
        "publish_endpoint_snapshot", "endpoint_snapshot",
    }),
    f"{PACKAGE}.capabilities": frozenset({"delegated_tools_admitted"}),
    f"{PACKAGE}.mcp_sdk_compatibility": frozenset({
        "install_bounded_stateful_session_manager",
        "current_listed_catalog_generation",
        "install_catalog_generation_gate",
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
    from ha_mcp_engineering import secret_paths, secret_set

    secret_paths.reset()
    secret_set.reset()


def _settings(option_on: bool, key: str = "") -> Settings:
    return Settings(
        ha_url="http://synthetic-ha.invalid",
        ha_token="synthetic-token",
        access_secret="synthetic-hamcp652-secret",
        port=8100,
        audit_path="/nonexistent/audit.jsonl",
        rate_limit_per_minute=60,
        rate_limit_burst=10,
        destructive_services=frozenset(),
        ha_mcp_release_registry_enabled=option_on,
        ha_mcp_release_registry_public_key=key,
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
            patch.object(application.secret_paths, "configure"),
            patch.object(application, "configure_secret_set"),
            patch.object(application, "configure_logging"),
            patch.object(application, "load_settings", return_value=settings),
            patch.object(application, "_serve", serve),
            patch.object(application, "log_event", record),
        ):
            application.main()
        return served, events

    def test_the_option_left_on_is_named_once_and_does_not_stop_the_start(self):
        # Nobody reads the key any more, so none of the three changes anything.
        for case, key in KEYS.items():
            with self.subTest(key=case):
                settings = _settings(True, key)
                served, events = self.start(settings)
                self.assertEqual(served, [settings])
                named = [
                    event for event in events if event[1] == "retired_option_ignored"
                ]
                self.assertEqual(len(named), 1)
                level, _event, _message, fields = named[0]
                self.assertEqual(level, application.logging.WARNING)
                self.assertEqual(fields, {"context": {"option": OPTION}})
                if key:
                    self.assertNotIn(key, json.dumps(events, default=str))

    def test_health_says_retired_whether_the_option_is_on_or_off(self):
        cases = [("off", _settings(False))]
        cases += [(case, _settings(True, key)) for case, key in KEYS.items()]
        for case, settings in cases:
            with self.subTest(case=case):
                health = HealthRegistry()
                health.configure(settings, None, None)
                snapshot = health.snapshot({"checked": False, "status": "not_checked"})
                for block in ("upstream_read_gateway", "delegated_tools"):
                    self.assertEqual(snapshot[block], {"status": "retired"}, block)
                self.assertEqual(snapshot["dynamic_upstream_tool_count"], 0)

    def test_the_option_left_off_is_not_mentioned(self):
        served, events = self.start(_settings(False))
        self.assertEqual(len(served), 1)
        self.assertEqual([event[1] for event in events], ["server_starting"])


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
    def test_the_moved_schema_and_its_fingerprint_are_unchanged(self):
        # The reviewed policy keeps its own copy until it is deleted.
        former = PUBLIC_SCHEMAS["ha_search"]
        self.assertEqual(public_schema.HA_SEARCH_SCHEMA, former)
        self.assertEqual(
            public_schema.schema_fingerprint(former),
            upstream_tool_policy.schema_fingerprint(former),
        )
        mixed = {"b": ["é", None, 1.5], "a": {"d": True, "c": "\u2028"}}
        self.assertEqual(
            public_schema.canonical_json(mixed),
            upstream_tool_policy.canonical_json(mixed),
        )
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
                self.assertFalse((BETA / (module.replace(".", "/") + ".py")).exists())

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
             f"{PACKAGE}.clients.ha_mcp_endpoint.NoRedirectBinding"),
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


if __name__ == "__main__":
    unittest.main()
