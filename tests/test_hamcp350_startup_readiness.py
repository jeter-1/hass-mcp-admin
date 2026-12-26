"""HAMCP-350, HAMCP-897: a start serves at once and waits for no ha-mcp.

Real MCP JSON-RPC runs through the ``AuthenticatedMcpGateway`` that
``create_application`` builds, into a fresh FastMCP streamable-http app
carrying every registered Engineering tool. An ha-mcp address is configured.
Until HAMCP-897 the endpoint held requests back for up to 20 s while the first
ha-mcp reconcile ran; now there is no reconcile. No socket, live Home Assistant
or deployed endpoint is used.
"""

from contextlib import AsyncExitStack, asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from mcp.server.fastmcp import FastMCP

from tests.support.process_isolation import restore_after_class
from tests.support.rate_limit import drain
from tests.test_beta_observability import preserve_create_application_state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402


SECRET = "synthetic-hamcp350-access-secret"
RETIRED = "ha_get_blueprint"
NATIVE_CALLS = (
    ("server_info", {"check_ha": False}),
    ("get_server_health", {"check_ha": False}),
    ("list_areas", {}),
)
MCP_HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}


def _settings(directory: str) -> Settings:
    return Settings(
        ha_url="http://synthetic-ha.invalid",
        ha_token="synthetic-token",
        access_secret=SECRET,
        port=8100,
        audit_path=str(Path(directory) / "audit.jsonl"),
        audit_enabled=False,
        rate_limit_per_minute=120,
        rate_limit_burst=1_000,
        destructive_services=frozenset(),
        governance_path=str(Path(directory) / "governance"),
        prewarm_enabled=False,
        upstream_dashboard_mcp_url=(
            "http://upstream:9583/synthetic-upstream-secret/mcp"
        ),
    )


def _parse_sse(response) -> dict:
    line = next(
        row
        for row in response.text.replace("\r", "").splitlines()
        if row.startswith("data: ")
    )
    return json.loads(line.removeprefix("data: "))


class StartupReadinessTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)

    async def asyncSetUp(self):
        preserve_create_application_state(self)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.server = FastMCP(
            "hamcp350-startup-readiness-test",
            host="127.0.0.1",
            port=8100,
            streamable_http_path="/mcp",
            stateless_http=True,
        )
        for tool in registered_tools(get_registered_server()).values():
            self.server.tool(
                name=tool.name,
                description=tool.description,
                annotations=tool.annotations,
            )(tool.fn)
        self.native_names = set(registered_tools(self.server))
        self.settings = _settings(self.directory.name)
        with patch.object(
            application, "get_registered_server", return_value=self.server
        ):
            self.gateway = application.create_application(self.settings)
        # No Core is reachable here; Core admission has its own tests.
        self.gateway._core_runtime = None
        self.ws = AsyncMock(
            return_value=[{"area_id": "kitchen", "name": "Kitchen"}]
        )
        self.enterContext(
            patch.object(compatibility.WEBSOCKET_CLIENT, "command", self.ws)
        )
        self.request_id = 0

    @asynccontextmanager
    async def serving(self):
        # The SDK session manager's task group must be entered and left in the
        # same task, so each test body owns the lifespan.
        # ``_serve`` runs this strict pass before any listener exists.
        await application._run_f3_recovery_pass("startup", strict=True)
        async with AsyncExitStack() as stack:
            lifespan = self.gateway.app.router.lifespan_context(
                self.gateway.app
            )
            await stack.enter_async_context(lifespan)
            self.client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.gateway),
                    base_url="http://127.0.0.1:8100",
                )
            )
            yield

    async def post(self, method, params=None):
        self.request_id += 1
        body = {"jsonrpc": "2.0", "id": self.request_id, "method": method}
        if params is not None:
            body["params"] = params
        return await self.client.post(
            f"/{SECRET}/mcp", json=body, headers=MCP_HEADERS
        )

    async def initialize(self):
        return await self.post(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "hamcp350-test", "version": "1"},
            },
        )

    async def call(self, name, arguments):
        response = await self.post(
            "tools/call", {"name": name, "arguments": arguments}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return _parse_sse(response)

    async def listed_names(self):
        response = await self.post("tools/list", {})
        self.assertEqual(response.status_code, 200, response.text)
        return {tool["name"] for tool in _parse_sse(response)["result"]["tools"]}

    async def ready(self):
        response = await self.client.get("/ready")
        return response.status_code, response.json()

    async def test_a_start_serves_the_native_tools_at_once(self):
        """No request marks a catalog ready, and none waits for a deadline."""

        async with self.serving():
            initialized = await self.initialize()
            self.assertEqual(initialized.status_code, 200, initialized.text)
            self.assertEqual(
                _parse_sse(initialized)["result"]["serverInfo"]["name"],
                self.server.name,
            )
            listed = await self.listed_names()
            self.assertEqual(listed, self.native_names)
            self.assertNotIn(RETIRED, listed)
            payloads = {}
            for name, arguments in NATIVE_CALLS:
                result = (await self.call(name, arguments))["result"]
                self.assertFalse(result.get("isError"), result)
                payloads[name] = result["content"][0]["text"]
        self.assertIn("Kitchen", payloads["list_areas"])
        for name in ("server_info", "get_server_health"):
            rendered = json.loads(payloads[name])
            self.assertTrue(rendered["success"], rendered)
            self.assertEqual(
                rendered["data"]["delegated_tools"], {"status": "retired"}, name
            )
            self.assertNotIn("synthetic-upstream-secret", payloads[name])

    async def test_readiness_requires_no_ha_mcp_catalog(self):
        async with self.serving():
            _, body = await self.ready()
        self.assertFalse(body["initial_reconciliation_required"])
        self.assertTrue(body["initial_reconciliation_complete"])
        self.assertFalse(body["initial_reconciliation_deadline_elapsed"])
        self.assertNotEqual(body["status"], "initial_reconciliation_pending")

    async def test_a_retired_read_is_refused(self):
        async with self.serving():
            await self.initialize()
            refused = await self.call(RETIRED, {})
        self.assertTrue(
            refused.get("error") or refused["result"].get("isError"), refused
        )

    async def test_secret_path_and_rate_limit_apply_from_the_first_request(self):
        async with self.serving():
            response = await self.client.post(
                "/not-the-secret/mcp", json={}, headers=MCP_HEADERS
            )
            self.assertEqual(response.status_code, 404)
            self.assertEqual((await self.initialize()).status_code, 200)
            drain(self.gateway.global_bucket)
            self.assertEqual((await self.initialize()).status_code, 429)


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
