"""HAMCP-188: inbound MCP contract re-verification for the pinned SDK bump.

The gateway attributes only JSON-object bodies, so JSON-RPC batch refusal is
owned by the SDK transport; these tests prove a batch never dispatches while
the equivalent single request still does.

HAMCP-652: the server is stateless whatever the retired registry option says.
The session checks of the pin bump went with the session mode, so the CVE in
the SDK's session retention is no longer reachable here. HAMCP-877: every call
sees the telemetry and the Core check of its own request.
"""

from datetime import timedelta
import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.clients.mcp import (  # noqa: E402
    _classified_transport_error,
    _iter_exceptions,
)
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.mcp_sdk_compatibility import (  # noqa: E402
    PINNED_MCP_SDK_VERSION,
    REVIEWED_UPSTREAM_PROTOCOL_VERSION,
)
from ha_mcp_engineering.mcp_server import create_mcp_server  # noqa: E402
from ha_mcp_engineering.request_context import current_telemetry  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from tests.same_thread_asgi_client import SameThreadAsgiTestClient  # noqa: E402

SECRET = "synthetic-hamcp188-secret"
HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
GATEWAY_POST_LIMIT_BYTES = 2_000_000
CORE_READ = "list_areas"
CLIENT_SESSION_ID = "synthetic0client0session0id0188"


def _initialize(request_id, version="2025-03-26"):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "synthetic-hamcp188", "version": "1.0.0"},
        },
    }


def _call(request_id, name="static_read"):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


def _data(response):
    for line in response.text.replace("\r", "").splitlines():
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    try:
        return response.json()
    except ValueError:
        return None


class _Harness:
    def __init__(self, directory, *, option_on=False, core_runtime=None):
        self.dispatched = {"static_read": 0, "other_read": 0}
        self.seen = []
        settings = Settings(
            ha_url="http://synthetic-ha.invalid",
            ha_token="synthetic-token",
            access_secret=SECRET,
            port=8100,
            audit_path=str(Path(directory) / "audit.jsonl"),
            rate_limit_per_minute=10_000,
            rate_limit_burst=1_000,
            destructive_services=frozenset(),
            ha_mcp_release_registry_enabled=option_on,
            ha_mcp_release_registry_public_key=("A" * 44) if option_on else None,
        )
        self.server = create_mcp_server(settings)

        @self.server.tool(name="static_read")
        async def static_read() -> str:
            self.dispatched["static_read"] += 1
            return "ok"

        @self.server.tool(name="other_read")
        async def other_read() -> str:
            self.dispatched["other_read"] += 1
            return "ok"

        # A stand-in under a real name: the gateway asks Core for its lease.
        @self.server.tool(name=CORE_READ)
        async def core_read() -> str:
            telemetry = current_telemetry()
            self.seen.append(
                (telemetry.request_id, telemetry.authorize_core_dispatch())
            )
            return "ok"

        self.gateway = AuthenticatedMcpGateway(
            self.server.streamable_http_app(),
            settings,
            AuditLogger(settings.audit_path, SECRET),
            core_runtime=core_runtime,
        )
        self.audit_path = Path(settings.audit_path)

    def client(self):
        return SameThreadAsgiTestClient(
            self.gateway,
            lifespan_app=self.gateway.app,
            base_url="http://127.0.0.1:8100",
        )


def _post(client, body, **headers):
    return client.post(
        f"/{SECRET}/mcp",
        content=json.dumps(body),
        headers={
            **HEADERS,
            **{name.replace("_", "-"): value for name, value in headers.items()},
        },
    )


class _Core:
    """Grants every lease; ``withdrawn`` takes the authority back after it."""

    def __init__(self):
        self.withdrawn = False
        self.commits = []

    def acquire(self, requirements, **_target):
        return object()

    def consume(self, authority):
        if self.withdrawn:
            return None
        self.commits.append(authority)
        return authority

    def revalidate(self, authority, commits):
        return authority is commits and not self.withdrawn

    def finish(self, commits):
        pass

    def release(self, authority):
        pass


class JsonRpcBatchRefusalTests(unittest.TestCase):
    def assert_batch_refused(self, response):
        self.assertEqual(response.status_code, 400)
        payload = _data(response)
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["error"]["code"], types.INVALID_PARAMS)

    def test_stateless_batch_never_dispatches_while_single_call_does(self):
        with tempfile.TemporaryDirectory() as directory:
            harness = _Harness(directory)
            self.assertTrue(harness.server.settings.stateless_http)
            with harness.client() as client:
                single = _post(client, _call(1, "static_read"))
                self.assertEqual(single.status_code, 200)
                self.assertFalse(_data(single)["result"]["isError"])
                self.assertEqual(harness.dispatched["static_read"], 1)

                for batch in (
                    [_call(2, "static_read")],
                    [_call(3, "static_read"), _call(4, "other_read")],
                    [_initialize(5), _call(6, "static_read")],
                ):
                    with self.subTest(batch=[item["method"] for item in batch]):
                        self.assert_batch_refused(_post(client, batch))
                self.assertEqual(
                    harness.dispatched, {"static_read": 1, "other_read": 0}
                )


class ProtocolNegotiationTests(unittest.TestCase):
    def test_sdk_protocol_constants_are_unchanged(self):
        self.assertEqual(REVIEWED_UPSTREAM_PROTOCOL_VERSION, "2025-03-26")
        self.assertEqual(
            list(SUPPORTED_PROTOCOL_VERSIONS),
            ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"],
        )
        self.assertEqual(types.LATEST_PROTOCOL_VERSION, "2025-11-25")
        self.assertEqual(types.DEFAULT_NEGOTIATED_VERSION, "2025-03-26")

    def test_inbound_negotiation_opens_no_session_whatever_the_option_says(self):
        for option_on in (False, True):
            with self.subTest(option_on=option_on), tempfile.TemporaryDirectory() as directory:
                harness = _Harness(directory, option_on=option_on)
                with harness.client() as client:
                    for requested, negotiated in (
                        ("2025-03-26", "2025-03-26"),
                        ("2024-11-05", "2024-11-05"),
                        ("1999-01-01", types.LATEST_PROTOCOL_VERSION),
                    ):
                        response = _post(client, _initialize(1, requested))
                        self.assertEqual(response.status_code, 200)
                        result = _data(response)["result"]
                        self.assertEqual(result["protocolVersion"], negotiated)
                        self.assertFalse(
                            result["capabilities"]
                            .get("tools", {})
                            .get("listChanged", False)
                        )
                        self.assertNotIn("mcp-session-id", response.headers)


class StatelessServerTests(unittest.TestCase):
    """HAMCP-652, HAMCP-877: no session, with the retired option on or off."""

    def each_option(self):
        for option_on in (False, True):
            with self.subTest(option_on=option_on), tempfile.TemporaryDirectory() as directory:
                yield option_on, directory

    def test_the_server_is_stateless_with_the_retired_option_on_or_off(self):
        self.assertEqual(PINNED_MCP_SDK_VERSION, "1.30.0")
        for option_on, directory in self.each_option():
            harness = _Harness(directory, option_on=option_on)
            manager = harness.server.session_manager
            self.assertIs(harness.server.settings.stateless_http, True)
            self.assertIs(manager.stateless, True)
            self.assertLess(GATEWAY_POST_LIMIT_BYTES, manager.max_request_body_size)
            with harness.client() as client:
                for body in (_initialize(1), _call(2)):
                    self.assertEqual(_post(client, body).status_code, 200)
                self.assertEqual(manager._server_instances, {})

    def test_a_session_id_sent_by_a_client_is_ignored_and_never_logged(self):
        for option_on, directory in self.each_option():
            harness = _Harness(directory, option_on=option_on)
            records = []

            class Keep(logging.Handler):
                def emit(self, record):
                    # Every field, not only the text a formatter would show.
                    records.append(f"{record.getMessage()} {record.__dict__!r}")

            keep = Keep(logging.NOTSET)
            loggers = [logging.getLogger()] + [
                logging.getLogger(name) for name in tuple(logging.root.manager.loggerDict)
            ]
            before = [(item, item.level, item.propagate) for item in loggers]
            try:
                for item in loggers:
                    item.setLevel(logging.DEBUG)
                    item.propagate = False
                    item.addHandler(keep)
                with harness.client() as client:
                    for number, body in enumerate((_initialize(1), _call(2)), 1):
                        response = _post(
                            client, body, mcp_session_id=CLIENT_SESSION_ID
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertNotIn("mcp-session-id", response.headers)
                        self.assertNotIn(CLIENT_SESSION_ID, response.text)
                        self.assertEqual(harness.dispatched["static_read"], number - 1)
            finally:
                for item, level, propagate in before:
                    item.removeHandler(keep)
                    item.setLevel(level)
                    item.propagate = propagate
            text = "\n".join(records)
            # The SDK and the gateway did log these requests.
            self.assertIn("mcp.server", text)
            self.assertIn("engineering", text)
            self.assertNotIn(CLIENT_SESSION_ID, text)
            audit = harness.audit_path.read_text(encoding="utf-8")
            self.assertIn("static_read", audit)
            self.assertNotIn(CLIENT_SESSION_ID, audit)

    def test_each_call_sees_its_own_telemetry_and_core_check(self):
        for option_on, directory in self.each_option():
            core = _Core()
            harness = _Harness(directory, option_on=option_on, core_runtime=core)
            with harness.client() as client:
                def ask(body, request_id):
                    # As a client that keeps the id of an earlier session.
                    response = _post(
                        client,
                        body,
                        x_request_id=request_id,
                        mcp_session_id=CLIENT_SESSION_ID,
                    )
                    self.assertEqual(response.status_code, 200)

                ask(_initialize(1), "req-opening")
                ask(_call(2, CORE_READ), "req-first")
                core.withdrawn = True
                ask(_call(3, CORE_READ), "req-withdrawn")
                core.withdrawn = False
                ask(_call(4, CORE_READ), "req-last")
            self.assertEqual(
                harness.seen,
                [("req-first", True), ("req-withdrawn", False), ("req-last", True)],
            )
            self.assertEqual(len(core.commits), 2)

    def test_oversized_post_is_refused_by_gateway_before_sdk(self):
        with tempfile.TemporaryDirectory() as directory:
            harness = _Harness(directory)
            with harness.client() as client:
                body = _call(1)
                body["params"]["arguments"] = {"pad": "x" * GATEWAY_POST_LIMIT_BYTES}
                response = _post(client, body)
                self.assertEqual(response.status_code, 413)
                self.assertEqual(response.json()["error"], "RequestTooLarge")
                self.assertEqual(harness.dispatched["static_read"], 0)


class _RedirectingUpstream(httpx.AsyncBaseTransport):
    """Synthetic upstream whose endpoint redirects; records every hit."""

    def __init__(self, location):
        self.location = location
        self.hits = []

    async def handle_async_request(self, request):
        await request.aread()
        self.hits.append((request.method, str(request.url)))
        if str(request.url) == "http://upstream.invalid/mcp":
            return httpx.Response(307, headers={"location": self.location})
        return httpx.Response(500)


class UpstreamClientRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def initialize_through(self, upstream):
        def factory(headers=None, timeout=None, auth=None):
            # 1.28.1's default client factory followed every redirect.
            return httpx.AsyncClient(
                transport=upstream,
                headers=headers,
                timeout=timeout,
                follow_redirects=True,
            )

        with self.assertRaises(BaseException) as raised:
            async with streamablehttp_client(
                "http://upstream.invalid/mcp",
                timeout=2,
                sse_read_timeout=2,
                terminate_on_close=True,
                httpx_client_factory=factory,
            ) as (read_stream, write_stream, _session_id):
                async with ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=timedelta(seconds=2),
                ) as session:
                    await session.initialize()
        return raised.exception

    async def test_cross_origin_redirect_is_not_followed(self):
        upstream = _RedirectingUpstream("http://other.invalid/mcp")
        exc = await self.initialize_through(upstream)
        self.assertEqual(upstream.hits, [("POST", "http://upstream.invalid/mcp")])
        leaves = list(_iter_exceptions(exc))
        self.assertTrue(
            any(
                isinstance(leaf, httpx.HTTPStatusError)
                and leaf.response.status_code == 307
                for leaf in leaves
            )
        )
        self.assertEqual(_classified_transport_error(exc).category, "upstream_error")

    async def test_same_origin_method_preserving_redirect_is_followed(self):
        upstream = _RedirectingUpstream("http://upstream.invalid/mcp/")
        exc = await self.initialize_through(upstream)
        self.assertEqual(
            upstream.hits,
            [
                ("POST", "http://upstream.invalid/mcp"),
                ("POST", "http://upstream.invalid/mcp/"),
            ],
        )
        self.assertEqual(_classified_transport_error(exc).category, "upstream_error")


if __name__ == "__main__":
    unittest.main()
