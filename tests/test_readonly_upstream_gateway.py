import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import types


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path[:0] = [str(BETA), str(ROOT)]

from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.clients.mcp import DashboardTransportError  # noqa: E402
from ha_mcp_engineering.clients.upstream_read import (  # noqa: E402
    BeforeDispatchFailure,
    CatalogValidationFailure,
    McpReadGatewayTransport,
)
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from tests.support.advertised_tool import advertised_tool  # noqa: E402
from ha_mcp_engineering.tools import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_COUNT,
    get_registered_server,
    registered_tools,
)
from ha_mcp_engineering.upstream_tool_policy import (  # noqa: E402
    POLICY_PATH,
    UpstreamToolPolicyError,
    load_upstream_tool_policy,
    runtime_annotation_fingerprint,
    runtime_description_fingerprint,
    schema_fingerprint,
)


SECRET = "synthetic-engineering-access-secret"


def settings(response_size_limit=60_000):
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="synthetic-ha-token",
        access_secret=SECRET,
        port=8100,
        audit_path="audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        response_size_limit=response_size_limit,
        upstream_dashboard_mcp_url=(
            "http://upstream:9583/synthetic-upstream-secret/mcp"
        ),
    )


def schema(field="entity_id"):
    return {
        "type": "object",
        "properties": {field: {"type": "string"}},
        "required": [field],
        "additionalProperties": False,
    }


class ReadGatewayTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_session_catalog_validation_precedes_tools_call(self):
        events = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            events.append("transport_enter")
            yield ("read", "write", lambda: "session-id")
            events.append("transport_exit")

        class Session:
            def __init__(self, *_args, **_kwargs):
                events.append("session_init")

            async def __aenter__(self):
                events.append("session_enter")
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                events.append("session_exit")

            async def initialize(self):
                events.append("initialize")
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="7.14.2"
                    ),
                )

            async def list_tools(self, cursor=None):
                self_cursor = cursor
                self.assert_cursor = self_cursor
                events.append("tools/list")
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_get_state",
                            description="Reviewed ha_get_state operation.",
                            inputSchema=schema(),
                            annotations=types.ToolAnnotations(
                                readOnlyHint=True,
                                destructiveHint=False,
                                idempotentHint=True,
                                openWorldHint=False,
                            ),
                        )
                    ]
                )

            async def call_tool(self, name, arguments, **_kwargs):
                events.append(f"tools/call:{name}")
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=json.dumps(
                                {
                                    "entity_id": arguments["entity_id"],
                                    "state": "above_horizon",
                                }
                            ),
                        )
                    ]
                )

        def validate(catalog):
            events.append("validator")
            self.assertEqual(catalog.server_name, "ha-mcp")
            self.assertEqual(catalog.server_version, "7.14.2")
            self.assertEqual(len(catalog.tools), 1)

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.0.0-rc2-dev15",
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
        ):
            result = await transport.execute_read(
                "ha_get_state",
                {"entity_id": "sun.sun"},
                timeout_seconds=3,
                catalog_validator=validate,
            )

        self.assertEqual(result.server_version, "7.14.2")
        self.assertLess(events.index("initialize"), events.index("tools/list"))
        self.assertLess(events.index("tools/list"), events.index("validator"))
        self.assertLess(
            events.index("validator"), events.index("tools/call:ha_get_state")
        )
        self.assertLess(
            events.index("tools/call:ha_get_state"),
            events.index("session_exit"),
        )

    async def test_retained_actual_session_rotation_stops_before_tools_call(self):
        events = []
        observed_session = ["actual-session-a"]

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            events.append("transport_enter")
            yield ("read", "write", lambda: observed_session[0])
            events.append("transport_exit")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                events.append("session_enter")
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                events.append("session_exit")

            async def initialize(self):
                events.append("initialize")
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="8.2.0"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                events.append("tools/list")
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_get_state",
                            description="Reviewed ha_get_state operation.",
                            inputSchema=schema(),
                        )
                    ]
                )

            async def call_tool(self, name, arguments, **_kwargs):
                events.append(f"tools/call:{name}")
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=json.dumps(arguments),
                        )
                    ]
                )

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=True,
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
        ):
            catalog = await transport.discover()
            self.assertEqual(catalog.session_id, "actual-session-a")
            await transport.execute_read(
                "ha_get_state",
                {"entity_id": "sun.sun"},
                timeout_seconds=3,
                catalog_validator=lambda value: self.assertEqual(
                    value.session_id, "actual-session-a"
                ),
            )
            self.assertEqual(events.count("tools/call:ha_get_state"), 1)

            observed_session[0] = "actual-session-b"
            with self.assertRaises(DashboardTransportError) as caught:
                await transport.execute_read(
                    "ha_get_state",
                    {"entity_id": "sun.sun"},
                    timeout_seconds=3,
                    catalog_validator=lambda _value: None,
                )
            self.assertEqual(caught.exception.category, "protocol_error")
            self.assertEqual(events.count("tools/call:ha_get_state"), 1)
            await asyncio.wait_for(transport.aclose(), timeout=1.0)
        self.assertEqual(events.count("initialize"), 1)
        self.assertEqual(events[-2:], ["session_exit", "transport_exit"])

    async def test_cross_task_transport_error_copy_preserves_evidence(self):
        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=True,
        )
        original = DashboardTransportError(
            "protocol_error",
            retryable=False,
            grouped_categories=("protocol_error", "invalid_response"),
            provider_response_received=True,
            http_response_received=True,
            failure_kind="provider_response_rejected",
            http_status_class="4xx",
        )

        copied = transport._copy_operation_error(original)

        self.assertIsNot(copied, original)
        self.assertIsInstance(copied, DashboardTransportError)
        self.assertEqual(copied.category, original.category)
        self.assertEqual(copied.retryable, original.retryable)
        self.assertEqual(
            copied.grouped_categories,
            original.grouped_categories,
        )
        self.assertEqual(
            copied.evidence_details(),
            original.evidence_details(),
        )
        cause = RuntimeError("synthetic private local failure")
        for typed in (
            BeforeDispatchFailure(cause),
            CatalogValidationFailure(cause),
            asyncio.CancelledError("synthetic cancellation"),
        ):
            with self.subTest(error_type=type(typed).__name__):
                typed_copy = transport._copy_operation_error(typed)
                self.assertIsNot(typed_copy, typed)
                self.assertIs(type(typed_copy), type(typed))
                if isinstance(
                    typed_copy,
                    (BeforeDispatchFailure, CatalogValidationFailure),
                ):
                    self.assertIs(typed_copy.cause, cause)

    async def test_retained_worker_failure_is_bounded_and_sanitized(self):
        async def fail_worker():
            await asyncio.sleep(0)
            raise RuntimeError("synthetic private worker failure")

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=True,
        )
        with (
            patch.object(transport, "_run_worker", fail_worker),
            self.assertRaises(DashboardTransportError) as caught,
        ):
            await asyncio.wait_for(transport.discover(), timeout=1.0)

        self.assertEqual(caught.exception.category, "internal_error")
        self.assertNotIn(
            "synthetic private worker failure",
            str(caught.exception),
        )

    async def test_retained_queue_wait_uses_end_to_end_operation_budget(self):
        first_call_started = asyncio.Event()
        release_first_call = asyncio.Event()
        calls = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            yield ("read", "write", lambda: "actual-session")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="8.2.0"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_get_state",
                            description="Reviewed ha_get_state operation.",
                            inputSchema=schema(),
                        )
                    ]
                )

            async def call_tool(self, _name, arguments, **_kwargs):
                calls.append(dict(arguments))
                if len(calls) == 1:
                    first_call_started.set()
                    await release_first_call.wait()
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text=json.dumps(arguments),
                        )
                    ]
                )

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=True,
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
        ):
            await transport.discover()
            first = asyncio.create_task(
                transport.execute_read(
                    "ha_get_state",
                    {"entity_id": "sun.first"},
                    timeout_seconds=3,
                    catalog_validator=lambda _catalog: None,
                )
            )
            await asyncio.wait_for(first_call_started.wait(), timeout=1.0)

            with self.assertRaises(DashboardTransportError) as caught:
                await asyncio.wait_for(
                    transport.execute_read(
                        "ha_get_state",
                        {"entity_id": "sun.second"},
                        timeout_seconds=1,
                        catalog_validator=lambda _catalog: None,
                    ),
                    timeout=1.5,
                )

            self.assertEqual(caught.exception.category, "timeout")
            self.assertEqual(calls, [{"entity_id": "sun.first"}])
            release_first_call.set()
            await asyncio.wait_for(first, timeout=1.0)
            await asyncio.wait_for(transport.aclose(), timeout=1.0)
        self.assertEqual(calls, [{"entity_id": "sun.first"}])

    async def test_retained_missing_upstream_session_id_fails_before_catalog(self):
        events = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            events.append("transport_enter")
            try:
                yield ("read", "write", lambda: None)
            finally:
                events.append("transport_exit")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                events.append("session_enter")
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                events.append("session_exit")

            async def initialize(self):
                events.append("initialize")
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="8.2.0"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                events.append("tools/list")
                return types.ListToolsResult(tools=[])

            async def call_tool(self, _name, _arguments, **_kwargs):
                events.append("tools/call")
                raise AssertionError("tools/call must remain unreachable")

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=True,
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
            self.assertRaises(DashboardTransportError) as caught,
        ):
            await asyncio.wait_for(transport.discover(), timeout=1.0)

        self.assertEqual(caught.exception.category, "protocol_error")
        await asyncio.wait_for(transport.aclose(), timeout=1.0)
        self.assertEqual(
            events,
            [
                "transport_enter",
                "session_enter",
                "initialize",
                "session_exit",
                "transport_exit",
            ],
        )

    async def test_same_session_validator_rejection_prevents_tools_call(self):
        events = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            yield ("read", "write", lambda: "session-id")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                events.append("initialize")
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="7.14.2"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                events.append("tools/list")
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_get_state",
                            description="Changed contract.",
                            inputSchema=schema("changed"),
                        )
                    ]
                )

            async def call_tool(self, _name, _arguments, **_kwargs):
                events.append("tools/call")
                raise AssertionError("tools/call must remain unreachable")

        def reject(_catalog):
            events.append("validator")
            raise DashboardTransportError("schema_mismatch")

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.0.0-rc2-dev15",
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
            self.assertRaises(DashboardTransportError) as caught,
        ):
            await transport.execute_read(
                "ha_get_state",
                {"entity_id": "sun.sun"},
                timeout_seconds=3,
                catalog_validator=reject,
            )
        self.assertEqual(caught.exception.category, "schema_mismatch")
        self.assertEqual(events, ["initialize", "tools/list", "validator"])

    async def test_untyped_validator_failure_is_wrapped_and_not_reflected(self):
        events = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            yield ("read", "write", lambda: "session-id")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="7.14.2"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                events.append("tools/list")
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_manage_backup",
                            description="Reviewed backup operation.",
                            inputSchema=schema("scope"),
                        )
                    ]
                )

            async def call_tool(self, _name, _arguments, **_kwargs):
                events.append("tools/call")
                raise AssertionError("tools/call must remain unreachable")

        validator_failure = RuntimeError(
            "synthetic-secret validator detail"
        )

        def reject(_catalog):
            events.append("validator")
            raise validator_failure

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.1.0-beta.1",
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read."
                "streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
            self.assertRaises(CatalogValidationFailure) as caught,
        ):
            await transport.execute_read(
                "ha_manage_backup",
                {
                    "scope": "snapshot",
                    "action": "create",
                    "name": "Exact backup",
                },
                timeout_seconds=3,
                catalog_validator=reject,
            )
        self.assertIs(caught.exception.cause, validator_failure)
        self.assertNotIn(
            "synthetic-secret", str(caught.exception)
        )
        self.assertEqual(events, ["tools/list", "validator"])

    async def test_pre_dispatch_failure_is_not_reclassified_as_upstream(self):
        events = []

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            yield ("read", "write", lambda: "session-id")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                events.append("initialize")
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="7.14.2"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                events.append("tools/list")
                return types.ListToolsResult(
                    tools=[
                        types.Tool(
                            name="ha_manage_backup",
                            description="Reviewed backup operation.",
                            inputSchema=schema("scope"),
                        )
                    ]
                )

            async def call_tool(self, _name, _arguments, **_kwargs):
                events.append("tools/call")
                raise AssertionError("tools/call must remain unreachable")

        local_failure = RuntimeError("synthetic persistence failure")

        async def before_dispatch():
            events.append("before_dispatch")
            raise local_failure

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.1.0-beta.1",
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
            self.assertRaises(BeforeDispatchFailure) as caught,
        ):
            await transport.execute_read(
                "ha_manage_backup",
                {
                    "scope": "snapshot",
                    "action": "create",
                    "name": "Exact backup",
                },
                timeout_seconds=3,
                catalog_validator=lambda _catalog: events.append(
                    "validator"
                ),
                before_dispatch=before_dispatch,
            )
        self.assertIs(caught.exception.cause, local_failure)
        self.assertEqual(
            events,
            [
                "initialize",
                "tools/list",
                "validator",
                "before_dispatch",
            ],
        )

    async def test_disabled_mode_preserves_independent_concurrent_exchanges(self):
        entered = 0
        both_entered = asyncio.Event()

        @asynccontextmanager
        async def fake_streamable(_url, **_kwargs):
            nonlocal entered
            entered += 1
            if entered == 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), timeout=1)
            yield ("read", "write", lambda: "synthetic-session")

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="8.2.0"
                    ),
                )

            async def list_tools(self, cursor=None):
                del cursor
                return types.ListToolsResult(tools=[])

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
            retain_session=False,
        )
        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                fake_streamable,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
        ):
            results = await asyncio.gather(
                transport.discover(),
                transport.discover(),
            )
        self.assertEqual(len(results), 2)
        self.assertEqual(entered, 2)
        self.assertIsNone(transport._worker)

    async def test_malformed_supplied_session_evidence_is_never_repaired(self):
        list_calls = 0

        class Session:
            def __init__(self, *_args, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, _exc_type, _exc, _tb):
                return None

            async def initialize(self):
                return types.InitializeResult(
                    protocolVersion="2025-03-26",
                    capabilities=types.ServerCapabilities(),
                    serverInfo=types.Implementation(
                        name="ha-mcp", version="8.2.0"
                    ),
                )

            async def list_tools(self, cursor=None):
                nonlocal list_calls
                del cursor
                list_calls += 1
                return types.ListToolsResult(tools=[])

        transport = McpReadGatewayTransport(
            "http://upstream.invalid/synthetic-secret/mcp",
            timeout_seconds=3,
            client_version="2.2.0-beta.55",
        )
        for invalid in ("", "x" * 513, 17):
            @asynccontextmanager
            async def fake_streamable(_url, **_kwargs):
                yield ("read", "write", lambda: invalid)

            with (
                self.subTest(invalid=type(invalid).__name__),
                patch(
                    "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                    fake_streamable,
                ),
                patch(
                    "ha_mcp_engineering.clients.upstream_read.ClientSession",
                    Session,
                ),
                self.assertRaises(DashboardTransportError) as caught,
            ):
                await transport.discover()
            self.assertEqual(caught.exception.category, "protocol_error")
        self.assertEqual(list_calls, 0)

        @asynccontextmanager
        async def no_session(_url, **_kwargs):
            yield ("read", "write", lambda: None)

        with (
            patch(
                "ha_mcp_engineering.clients.upstream_read.streamablehttp_client",
                no_session,
            ),
            patch(
                "ha_mcp_engineering.clients.upstream_read.ClientSession",
                Session,
            ),
        ):
            catalog = await transport.discover()
        self.assertTrue(catalog.session_id.startswith("ha-mcp-exchange-"))
        self.assertEqual(list_calls, 1)


class GenericReadAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_distinguishes_the_failure_classes_of_a_native_read(self):
        # A read without an audit branch of its own keeps the tool's own code.
        cases = (
            ("invalid_request", "validation-audit"),
            ("unsupported_operation", "capability-audit"),
            ("entity_not_found", "entity-not-found-audit"),
            ("automation_not_found", "automation-not-found-audit"),
            ("resource_not_found", "resource-not-found-audit"),
            ("authentication_failure", "authentication-audit"),
            ("provider_unavailable", "connection-audit"),
            ("provider_timeout", "timeout-audit"),
            ("provider_error", "upstream-failure-audit"),
        )
        for error_code, request_id in cases:
            with self.subTest(error_code=error_code):
                async def app(_scope, _receive, send):
                    body = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {
                                                "success": False,
                                                "operation": "get_history",
                                                "error_code": error_code,
                                                "message": (
                                                    f"safe response {SECRET}"
                                                ),
                                            }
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
                            "headers": [
                                (b"content-type", b"application/json")
                            ],
                        }
                    )
                    await send(
                        {
                            "type": "http.response.body",
                            "body": body,
                            "more_body": False,
                        }
                    )

                with tempfile.TemporaryDirectory() as directory:
                    audit_path = Path(directory) / "audit.jsonl"
                    configured = replace(
                        settings(), audit_path=str(audit_path)
                    )
                    routed = AuthenticatedMcpGateway(
                        app,
                        configured,
                        AuditLogger(str(audit_path), SECRET),
                    )
                    request = {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": "get_history",
                            "arguments": {"entity_id": "sun.sun"},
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

                    with advertised_tool("get_history", "entity_id"):
                        await routed(
                            {
                                "type": "http",
                                "method": "POST",
                                "path": f"/{SECRET}/mcp",
                                "raw_path": f"/{SECRET}/mcp".encode(),
                                "headers": [
                                    (b"host", b"127.0.0.1:8100"),
                                    (b"content-type", b"application/json"),
                                    (
                                        b"x-request-id",
                                        request_id.encode(),
                                    ),
                                ],
                                "client": ("127.0.0.1", 1),
                            },
                            receive,
                            send,
                        )
                    serialized = audit_path.read_text(encoding="utf-8")
                    record = json.loads(serialized.splitlines()[-1])

                self.assertEqual(record["tool_name"], "get_history")
                self.assertEqual(record["result_status"], "failure")
                self.assertEqual(record["error_code"], error_code)
                self.assertEqual(
                    record["parameters"]["argument_fields"],
                    ["entity_id"],
                )
                self.assertNotIn(SECRET, serialized)


class PolicyInventoryTests(unittest.TestCase):
    def test_reviewed_920_stock_inventory_is_classified_and_fail_closed(self):
        # HAMCP-437 I2a-D: the default policy is the reviewed 9.2.0 file. Its
        # 27 read routes are the 23 automatic reads plus the four compiled
        # wrapper reads (blueprint and platform adapters).
        value = load_upstream_tool_policy()
        self.assertEqual(len(value.tools), 77)
        self.assertEqual(
            value.classification_counts,
            {
                "automatic_read": 27,
                "held_for_canary": 1,
                "mixed_or_requires_wrapper": 10,
                "persistent_write": 32,
                "physical_or_high_risk_action": 4,
                "prohibited": 1,
                "unsupported": 2,
            },
        )
        automatic = {
            entry.upstream_name for entry in value.tools if entry.is_read_route
        }
        self.assertIn("ha_search", automatic)
        self.assertIn("ha_get_state", automatic)
        self.assertIn("ha_get_history", automatic)
        self.assertNotIn("ha_get_logs", automatic)
        self.assertIn("ha_get_device", automatic)
        self.assertNotIn("ha_call_service", automatic)
        self.assertNotIn("ha_config_get_dashboard", automatic)
        logs = value.by_name["ha_get_logs"]
        self.assertEqual(logs.classification, "mixed_or_requires_wrapper")
        self.assertIn("Generic delegation stays unavailable", logs.reason)

    def test_exact_runtime_description_authority_covers_only_automatic_reads(self):
        value = load_upstream_tool_policy()
        automatic = {
            entry.upstream_name for entry in value.tools if entry.is_read_route
        }
        fingerprints = (
            value.reviewed_runtime_description_fingerprints_by_name
        )
        self.assertEqual(set(fingerprints), automatic)
        self.assertEqual(len(fingerprints), 27)
        self.assertTrue(
            all(
                len(fingerprint) == 64
                and set(fingerprint) <= set("0123456789abcdef")
                for fingerprint in fingerprints.values()
            )
        )

    def test_exact_runtime_annotation_authority_covers_only_automatic_reads(self):
        value = load_upstream_tool_policy()
        automatic = {
            entry.upstream_name for entry in value.tools if entry.is_read_route
        }
        fingerprints = (
            value.reviewed_runtime_annotation_fingerprints_by_name
        )
        self.assertEqual(set(fingerprints), automatic)
        self.assertEqual(len(fingerprints), 27)
        self.assertTrue(
            all(
                len(fingerprint) == 64
                and set(fingerprint) <= set("0123456789abcdef")
                for fingerprint in fingerprints.values()
            )
        )
        # 9.2.0 holds ha_get_operation_status for canary: not a read route.
        self.assertNotIn("ha_get_operation_status", fingerprints)
        self.assertEqual(
            fingerprints["ha_get_skill_guide"],
            fingerprints["ha_get_state"],
        )
        self.assertNotEqual(
            fingerprints["ha_config_list_dashboard_resources"],
            fingerprints["ha_get_state"],
        )

    def test_exact_runtime_output_schema_authority_covers_only_automatic_reads(self):
        value = load_upstream_tool_policy()
        automatic = {
            entry.upstream_name for entry in value.tools if entry.is_read_route
        }
        fingerprints = (
            value.reviewed_runtime_output_schema_fingerprints_by_name
        )
        expected = schema_fingerprint(
            {"additionalProperties": True, "type": "object"}
        )
        self.assertEqual(set(fingerprints), automatic)
        self.assertEqual(len(fingerprints), 27)
        self.assertEqual(set(fingerprints.values()), {expected})

    def test_runtime_annotation_fingerprint_preserves_presence_and_safety(self):
        reviewed = {
            "readOnlyHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
            "title": "Get State",
        }
        fingerprint = runtime_annotation_fingerprint(reviewed)
        self.assertIsNotNone(fingerprint)
        renamed = dict(reviewed, title="Read State")
        self.assertEqual(
            runtime_annotation_fingerprint(renamed),
            fingerprint,
        )
        explicit_false = dict(reviewed, destructiveHint=False)
        self.assertNotEqual(
            runtime_annotation_fingerprint(explicit_false),
            fingerprint,
        )
        missing_idempotent = dict(reviewed)
        missing_idempotent.pop("idempotentHint")
        self.assertNotEqual(
            runtime_annotation_fingerprint(missing_idempotent),
            fingerprint,
        )
        invalid = (
            None,
            {},
            {"readOnlyHint": False},
            {"readOnlyHint": True, "destructiveHint": True},
            {"readOnlyHint": True, "openWorldHint": "false"},
            {"readOnlyHint": True, "unknownHint": False},
            {"readOnlyHint": True, "title": ""},
            {"readOnlyHint": True, "title": "\ud800"},
            {"readOnlyHint": True, "title": "x" * 513},
        )
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(runtime_annotation_fingerprint(value))

    def test_runtime_description_authority_policy_fails_closed(self):
        policy_path = POLICY_PATH
        original = json.loads(policy_path.read_text(encoding="utf-8"))
        automatic_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] == "automatic_read"
        )
        blocked_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] != "automatic_read"
        )
        cases = {}
        missing_field = dict(original)
        missing_field.pop("reviewed_runtime_description_fingerprints")
        cases["missing_field"] = missing_field
        missing_tool = json.loads(json.dumps(original))
        missing_tool["reviewed_runtime_description_fingerprints"].pop(
            automatic_name
        )
        cases["missing_tool"] = missing_tool
        blocked_tool = json.loads(json.dumps(original))
        blocked_tool["reviewed_runtime_description_fingerprints"][
            blocked_name
        ] = "0" * 64
        cases["blocked_tool"] = blocked_tool
        invalid_digest = json.loads(json.dumps(original))
        invalid_digest["reviewed_runtime_description_fingerprints"][
            automatic_name
        ] = "not-a-fingerprint"
        cases["invalid_digest"] = invalid_digest

        for label, malformed in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as raw:
                candidate = Path(raw) / "policy.json"
                candidate.write_text(
                    json.dumps(malformed),
                    encoding="utf-8",
                )
                with self.assertRaises(UpstreamToolPolicyError):
                    load_upstream_tool_policy(candidate)

    def test_runtime_annotation_authority_policy_fails_closed(self):
        policy_path = POLICY_PATH
        original = json.loads(policy_path.read_text(encoding="utf-8"))
        automatic_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] == "automatic_read"
        )
        blocked_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] != "automatic_read"
        )
        cases = {}
        missing_field = dict(original)
        missing_field.pop("reviewed_runtime_annotation_fingerprints")
        cases["missing_field"] = missing_field
        missing_tool = json.loads(json.dumps(original))
        missing_tool["reviewed_runtime_annotation_fingerprints"].pop(
            automatic_name
        )
        cases["missing_tool"] = missing_tool
        blocked_tool = json.loads(json.dumps(original))
        blocked_tool["reviewed_runtime_annotation_fingerprints"][
            blocked_name
        ] = "0" * 64
        cases["blocked_tool"] = blocked_tool
        invalid_digest = json.loads(json.dumps(original))
        invalid_digest["reviewed_runtime_annotation_fingerprints"][
            automatic_name
        ] = "not-a-fingerprint"
        cases["invalid_digest"] = invalid_digest

        for label, malformed in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as raw:
                candidate = Path(raw) / "policy.json"
                candidate.write_text(
                    json.dumps(malformed),
                    encoding="utf-8",
                )
                with self.assertRaises(UpstreamToolPolicyError):
                    load_upstream_tool_policy(candidate)

    def test_runtime_output_schema_authority_policy_fails_closed(self):
        policy_path = POLICY_PATH
        original = json.loads(policy_path.read_text(encoding="utf-8"))
        automatic_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] == "automatic_read"
        )
        blocked_name = next(
            entry["upstream_name"]
            for entry in original["tools"]
            if entry["classification"] != "automatic_read"
        )
        cases = {}
        missing_field = dict(original)
        missing_field.pop("reviewed_runtime_output_schema_fingerprints")
        cases["missing_field"] = missing_field
        missing_tool = json.loads(json.dumps(original))
        missing_tool["reviewed_runtime_output_schema_fingerprints"].pop(
            automatic_name
        )
        cases["missing_tool"] = missing_tool
        blocked_tool = json.loads(json.dumps(original))
        blocked_tool["reviewed_runtime_output_schema_fingerprints"][
            blocked_name
        ] = "0" * 64
        cases["blocked_tool"] = blocked_tool
        invalid_digest = json.loads(json.dumps(original))
        invalid_digest["reviewed_runtime_output_schema_fingerprints"][
            automatic_name
        ] = "not-a-fingerprint"
        cases["invalid_digest"] = invalid_digest

        for label, malformed in cases.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as raw:
                candidate = Path(raw) / "policy.json"
                candidate.write_text(
                    json.dumps(malformed),
                    encoding="utf-8",
                )
                with self.assertRaises(UpstreamToolPolicyError):
                    load_upstream_tool_policy(candidate)

    def test_reviewed_annotations_are_per_tool_and_security_owned(self):
        value = load_upstream_tool_policy()
        self.assertTrue(value.by_name["ha_get_hacs_info"].reviewed_annotations.open_world)
        self.assertTrue(value.by_name["ha_get_hacs_info"].reviewed_annotations.read_only)
        self.assertFalse(value.by_name["ha_get_state"].reviewed_annotations.open_world)
        self.assertFalse(value.by_name["ha_get_entity"].reviewed_annotations.open_world)
        automatic_annotations = {
            entry.upstream_name: entry.reviewed_annotations
            for entry in value.tools
            if entry.classification == "automatic_read"
        }
        self.assertEqual(len(automatic_annotations), 23)
        self.assertTrue(all(item.read_only for item in automatic_annotations.values()))
        self.assertTrue(all(not item.destructive for item in automatic_annotations.values()))

    def test_engineering_catalog_is_52_without_upstream_discovery(self):
        self.assertEqual(ENGINEERING_STATIC_TOOL_COUNT, 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-229 + HAMCP-290 + HAMCP-134: + reliability batch, marketplace inventory, security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: + automation run counts; HAMCP-501 W6: + native ha_search; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        self.assertEqual(
            len(registered_tools(get_registered_server()).values()),
            ENGINEERING_STATIC_TOOL_COUNT,
        )

    def test_exact_image_acceptance_is_committed_to_ci(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
        acceptance = (
            ROOT / "scripts" / "exact_image_read_gateway_acceptance.py"
        ).read_text(encoding="utf-8")
        self.assertEqual(
            ENGINEERING_STATIC_TOOL_COUNT,
            len(registered_tools(get_registered_server()).values()),
        )
        self.assertIn(
            "EXPECTED_ENGINEERING_BASELINE_COUNT = "
            "ENGINEERING_STATIC_TOOL_COUNT",
            acceptance,
        )
        self.assertIn(
            "len(base_names) == EXPECTED_ENGINEERING_BASELINE_COUNT",
            acceptance,
        )
        # HAMCP-437: the exact-image-read-gateway job is retired; the gateway
        # acceptance now runs in the strict-full lane on ha_mcp.current.
        self.assertNotIn("exact-image-read-gateway:", workflow)
        job = workflow.split("\n  exact-image-admission-lanes:\n", 1)[1].split(
            "\n  exact-image-admission-manifest-gate:\n", 1
        )[0]
        lanes = (ROOT / "scripts" / "exact_image_admission_lanes.py").read_text(
            encoding="utf-8"
        )
        runners = (
            ROOT / "scripts" / "exact_image_admission_91_runners.py"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "review_upstream_read_release.py ci-matrix",
            workflow,
        )
        self.assertIn(
            "fromJSON(needs.prepare_exact_image_matrix.outputs.admission)",
            job,
        )
        self.assertIn("exact_image_admission_lanes.py identity", job)
        self.assertIn('"identity_index_digest_mismatch"', lanes)
        self.assertIn(
            'labels.get("org.opencontainers.image.revision") == row.get("image_revision")',
            lanes,
        )
        self.assertIn(
            '"upstream-read-compatibility" / f"ha-mcp-{CANDIDATE_VERSION}.json"',
            runners,
        )
        self.assertNotIn(
            "68f386d9becfcc58476f1881a0025f4c6a3ae5874c15cdd61097b14156886292",
            workflow,
        )
        self.assertNotIn(
            "7917b2d385e16e43f45f92fc72a757e5c0aec8d88b3cd69fe64f3b5106cbfe36",
            workflow,
        )
        self.assertIn("fake_ha_read_gateway_contract_server.py", job)
        self.assertIn("exact_image_read_gateway_acceptance.py", job)
        self.assertIn("--engineering-endpoint", job)
        self.assertIn(
            '--upstream-version "$CANDIDATE_VERSION"', job
        )
        self.assertIn('"--add-host", "abcdef12-ha-mcp:127.0.0.1"', runners)
        self.assertIn(
            '--configured-upstream-endpoint "$STRICT_FULL_UPSTREAM_URL"', job
        )
        self.assertIn(
            "STRICT_FULL_UPSTREAM_URL: http://abcdef12-ha-mcp:18086/",
            job,
        )
        self.assertIn(
            "inspect_operational_lifecycle", acceptance
        )
        self.assertIn(
            '"startup_reconciliation_verified": True',
            acceptance,
        )
        self.assertIn('"binding_drift_refused": True', acceptance)
        self.assertIn("runtime_description_fingerprint", acceptance)
        self.assertIn("runtime_annotation_fingerprint", acceptance)
        self.assertIn(
            "reviewed_runtime_description_fingerprint_count",
            acceptance,
        )
        self.assertIn(
            "reviewed_runtime_annotation_fingerprint_count",
            acceptance,
        )
        self.assertIn(
            "reviewed_runtime_output_schema_fingerprint_count",
            acceptance,
        )
        self.assertIn(
            "reviewed_runtime_output_schema_fingerprints_by_name",
            acceptance,
        )
        # HAMCP-897: the lane proves that Engineering never contacts ha-mcp.
        # The harness's own counted contact shows the counter works at all.
        self.assertIn('"peer_requests_during_engineering"', acceptance)
        self.assertIn('"peer_request_control"', acceptance)
        self.assertIn("runners.refused_undispatched(", acceptance)
        self.assertIn('"ha_get_logs" not in names', acceptance)
        self.assertIn('"ha_call_service" not in names', acceptance)
        # HAMCP-501 W6: the partial search runs through native ha_search.
        self.assertIn("async def inspect_native_search(", acceptance)
        self.assertIn("native_search = await inspect_native_search(", acceptance)
        self.assertIn('"native_search": native_search', acceptance)
        self.assertIn('partial_data.get("partial") is True', acceptance)
        self.assertIn('item.get("entity_id") == "automation.gateway_fixture"', acceptance)
        # HAMCP-537 D-5: no configuration mount in the harness, so the
        # source fails, the disclosure is absent and never a warning.
        self.assertIn('["not_searched", "automation", "body_source_failed"]', acceptance)
        self.assertIn('"config_bodies" not in metadata', acceptance)
        self.assertIn('"files_as_saved" not in json.dumps(metadata.get("warning_codes"))', acceptance)
        self.assertIn('routing_after.get("partial_results", 0)', acceptance)
        for metric_name in (
            "requests_by_provider",
            "successful_requests_by_provider",
            "failures_by_provider",
            "fallback_attempts",
            "fallback_successes",
            "prohibited_fallback_attempts",
        ):
            self.assertIn(f'"{metric_name}"', acceptance)
        self.assertIn('record.get("tool_name") == "ha_search"', acceptance)
        self.assertIn('record.get("result_status") == expected_status', acceptance)
        self.assertIn('("partial", "partial", None)', acceptance)
        for error_name in (
            "provider_failure",
            "validation",
            "missing_entity",
            "missing_automation",
        ):
            self.assertIn(f'"{error_name}"', acceptance)
        for upstream_code in (
            "SERVICE_CALL_FAILED",
            "VALIDATION_FAILED",
            "ENTITY_NOT_FOUND",
            "RESOURCE_NOT_FOUND",
        ):
            self.assertIn(f'"{upstream_code}"', acceptance)
        fixture = (
            ROOT / "scripts" / "fake_ha_read_gateway_contract_server.py"
        ).read_text(encoding="utf-8")
        self.assertIn("automation.gateway_fixture_unreadable", fixture)
        self.assertIn("issue_57_synthetic_provider_failure", fixture)
        self.assertIn("STABLE_VERSION.fullmatch(value)", fixture)
        self.assertIn("type=_stable_version", fixture)
        for version in (
            "8.0.0",
            "8.1.0",
            "8.1.1",
            "8.2.0",
            "8.4.1",
            "8.4.3",
        ):
            self.assertIn(f'"live-{version}"', fixture)
        self.assertIn(
            'INSTALLED_ADDONS[0]["version"] = args.upstream_version',
            fixture,
        )
        # HAMCP-437: the disconnect and readmission lane retired with the job.
        self.assertNotIn("exact_image_readmission_acceptance.py", workflow)

    def test_the_application_never_starts_the_read_gateway(self):
        # HAMCP-897: no start configures, reconciles or supervises it.
        application = (
            BETA / "ha_mcp_engineering" / "application.py"
        ).read_text(encoding="utf-8")
        for name in (
            "UPSTREAM_READ_GATEWAY",
            "upstream_read_gateway",
            "UPSTREAM_DASHBOARD",
        ):
            self.assertNotIn(name, application)


def tearDownModule():
    # HAMCP-288: create_application installs the process-wide secret-path
    # redaction; reset it so this module's synthetic upstream URL does not
    # redact another module's data in the same test process.
    _hamcp288_secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
