"""HAMCP-319 design section 3.2: which ha-mcp addresses the start accepts.

The parser of ``upstream_dashboard_mcp_url`` is the only configuration-time
refusal. The second step, which told a strict selector from a legacy one before
a session was used, went with the ha-mcp transports (HAMCP-898): no code of the
add-on opens an MCP client session any more. The option itself goes later.

Every secret and base value is synthetic.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))


from ha_mcp_engineering.application import validate_settings  # noqa: E402
from ha_mcp_engineering.configuration import (  # noqa: E402
    Settings,
    parse_upstream_dashboard_endpoint,
)

HOST = "http://ha-mcp.invalid:9583"
B = f"{HOST}/private_synthetictoken123"
UPSTREAM_CONFIG_ERROR = (
    "upstream_dashboard_mcp_url is malformed or lacks a secret-bearing credential"
)

# Design section 3.2 accept/reject table: (row, value, accepted).
ROWS: tuple[tuple[int, str, bool], ...] = (
    (1, f"{B}/catalog/full", True),
    (2, "https://ha-mcp.invalid/a/private_synthetictoken123/catalog/full", True),
    (3, f"{B}/catalog/full?x=1", True),
    (4, "http://u:synthetic-pass@ha-mcp.invalid:9583/base/catalog/full", True),
    (5, B, True),
    (5, f"{B}/", True),
    (5, f"{B}/mcp", True),
    (5, f"{HOST}/synthetic-upstream-secret/mcp/", True),
    (6, f"{B}/catalog/full/", True),
    (7, f"{B}/catalog//full", True),
    (7, f"{B}//catalog/full", True),
    (8, f"{B}/catalog/full/catalog/full", True),
    (8, f"{B}/catalog/search/catalog/full", True),
    (9, f"{B}/readonly/catalog/full", True),
    (9, f"{B}/default/catalog/full", True),
    (10, f"{B}/catalog/search", True),
    (10, f"{B}/catalog/other", True),
    (10, f"{B}/readonly", True),
    (11, f"{B}/Catalog/Full", True),
    (11, f"{B}/catalog/FULL", True),
    (12, f"{B}/catalog/full;mode=readonly", True),
    (12, f"{B};x/catalog/full", True),
    (13, f"{B}/catalog%2Ffull", True),
    (13, f"{B}/catalog/%66ull", True),
    (14, f"{HOST}/private%2Fsynthetictoken123/catalog/full", True),
    (14, f"{HOST}/a/%2E%2E/private_synthetictoken123/catalog/full", True),
    (14, f"{HOST}/synthetic%2Dupstream-secret/mcp", True),
    (15, f"{B}/./catalog/full", True),
    (15, f"{B}/x/../catalog/full", True),
    (15, f"{HOST}/../private_synthetictoken123/catalog/full", True),
    (16, "http://HA-MCP.invalid:9583/private_synthetictoken123/catalog/full", True),
    (16, "http://ha-mcp.invalid:80/private_synthetictoken123/catalog/full", True),
    (17, f"{B}/cata\tlog/full", True),
    (17, f"{B}\\catalog\\full", True),
    (18, f"{HOST}/short/catalog/full", False),
    (19, f"{B}/catalog/full#frag", False),
)

STEP0_MESSAGES = {
    18: "The upstream dashboard MCP URL must contain a secret-bearing path or credential.",
    19: "The upstream dashboard MCP URL must not include a fragment.",
}


def _settings(url: str) -> Settings:
    return Settings(
        ha_url="http://127.0.0.1:8123",
        ha_token="synthetic-no-real-token",
        access_secret="synthetic-no-real-secret",
        port=8100,
        audit_path="unused-synthetic",
        rate_limit_per_minute=120,
        rate_limit_burst=20,
        destructive_services=frozenset(),
        ha_timeout_seconds=30.0,
        upstream_dashboard_mcp_url=url,
    )


def _validate_errors(value: str) -> list[str]:
    try:
        validate_settings(_settings(value))
    except Exception as exc:  # noqa: BLE001 - the error list is the result
        return [str(exc), repr(getattr(exc, "details", None))]
    return []


class Step0CorpusTests(unittest.TestCase):
    """Section 8.2: Step 0 stays the only configuration-time refusal (DC2)."""

    def test_step0_rows_accept_and_refuse_as_today(self):
        for row, value, accepted in ROWS:
            with self.subTest(row=row, value=repr(value)):
                if accepted:
                    endpoint = parse_upstream_dashboard_endpoint(value)
                    self.assertIsNotNone(endpoint)
                    errors = _validate_errors(value)
                    self.assertFalse(
                        any(UPSTREAM_CONFIG_ERROR in item for item in errors), errors
                    )
                else:
                    with self.assertRaises(ValueError) as caught:
                        parse_upstream_dashboard_endpoint(value)
                    self.assertEqual(str(caught.exception), STEP0_MESSAGES[row])
                    self.assertNotIn("synthetictoken123", str(caught.exception))
                    errors = _validate_errors(value)
                    self.assertTrue(
                        any(UPSTREAM_CONFIG_ERROR in item for item in errors), errors
                    )
                    for item in errors:
                        self.assertNotIn("synthetictoken123", item)


def _mcp_client_uses(source: str) -> list[int]:
    """Lines that import or call an MCP client transport."""

    names = {"streamablehttp_client", "streamable_http_client", "sse_client"}
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if (isinstance(node, ast.alias) and node.name.split(".")[-1] in names)
        or (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.Attribute) and node.attr in names)
        or (isinstance(node, ast.ImportFrom)
            and (node.module or "").startswith("mcp.client"))
        or (isinstance(node, ast.alias) and node.name.startswith("mcp.client"))
    ]


class NoMcpClientTests(unittest.TestCase):
    def test_no_module_of_the_add_on_opens_an_mcp_client_session(self):
        paths = sorted(PACKAGE.rglob("*.py"))
        self.assertGreater(len(paths), 100)
        found = {
            path.relative_to(PACKAGE).as_posix(): lines
            for path in paths
            if (lines := _mcp_client_uses(path.read_text(encoding="utf-8")))
        }
        self.assertEqual({}, found)

    def test_the_scan_sees_each_form(self):
        for source in (
            "from mcp.client.streamable_http import streamablehttp_client\n",
            "import mcp.client.sse\n",
            "async def f(url):\n    async with streamablehttp_client(url):\n        pass\n",
            "async def f(m, url):\n    async with m.sse_client(url):\n        pass\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(_mcp_client_uses(source))
        self.assertEqual([], _mcp_client_uses("from mcp.server import fastmcp\n"))


if __name__ == "__main__":
    unittest.main()
