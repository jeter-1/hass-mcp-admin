"""HAMCP-640: the size bounds on one Core dashboard frame.

``lovelace/config`` is read through ``command_batch``, which sets no
``max_msg_size`` of its own, so aiohttp's default of 4,194,304 bytes bounds one
frame (the 1,048,576-byte ``MAX_READ_BYTES`` applies to ``command`` under
``SINGLE_READ`` only). These tests run the real client against a loopback
aiohttp server that sends one synthetic ``result`` frame and prove that a
frame over the bound ends in a closed, named refusal: no hang, no unclassified
exception and no partial result treated as complete. Nothing leaves the host;
every value is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.errors import DashboardProviderError, ErrorCode, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    SESSION_READS, CoreDashboardProvider,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402

from hamcp640_support import LIMIT, NOW, SECRET, TOKEN, Core  # noqa: E402

FRAME_BOUND = 4 * 1024 * 1024
BODY_BOUND = 2 * 1024 * 1024
WAIT = 30


class FrameServer:
    """A loopback Core socket that answers the first command with one frame.

    With ``list_first`` an empty ``lovelace/dashboards/list`` is answered on
    its own connection (the client opens one per command) and the frame
    answers any other command.
    """

    def __init__(self, title_bytes: int, *, raw: str | None = None, id_offset: int = 0,
                 close: bool = False, binary: bool = False, bad_utf8: bool = False,
                 list_first: bool = False):
        self.title_bytes = title_bytes
        self.list_first = list_first
        self.raw = raw
        self.id_offset = id_offset
        self.close = close
        self.binary = binary
        self.bad_utf8 = bad_utf8
        self.frame_bytes = 0
        self.commands: list = []

    async def start(self):
        async def handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_str('{"type":"auth_required"}')
            await ws.receive_json()
            await ws.send_json({"type": "auth_ok"})
            command = await ws.receive_json()
            self.commands.append(command)
            if self.list_first and command["type"] == "lovelace/dashboards/list":
                # The default dashboard is read after the list (HAMCP-640 R1-01).
                await ws.send_json({"id": command["id"], "type": "result", "success": True, "result": []})
                await ws.receive()
                return ws
            if self.close:
                await ws.close()
                return ws
            frame = self.raw if self.raw is not None else json.dumps({
                "id": command["id"] + self.id_offset, "type": "result", "success": True,
                "result": {"views": [{"title": "x" * self.title_bytes, "cards": []}]},
            })
            self.frame_bytes = len(frame.encode())
            try:
                if self.binary:
                    await ws.send_bytes(frame.encode())
                elif self.bad_utf8:
                    # A TEXT frame whose payload is not UTF-8: a protocol
                    # error that is not a size error.
                    await ws._writer.send_frame(b"\xff\xfe", web.WSMsgType.TEXT)
                else:
                    await ws.send_str(frame)
                await ws.receive()
            except (ConnectionError, RuntimeError):
                pass
            return ws

        app = web.Application()
        app.router.add_get("/{path:.*}", handler)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.client = HomeAssistantWebSocketClient(SimpleNamespace(
            websocket_url=f"ws://127.0.0.1:{port}/api/websocket", ha_token=TOKEN,
            ha_timeout_seconds=10))

    async def stop(self):
        await self.runner.cleanup()


class FrameBoundTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True

    async def serve(self, title_bytes, **options):
        server = FrameServer(title_bytes, **options)
        await server.start()
        self.addAsyncCleanup(server.stop)
        return server

    def session(self, server):
        return CoreReadSession(None, server.client, Core(), SESSION_READS, clock=lambda: NOW)

    def provider(self, server):
        provider = CoreDashboardProvider()
        provider.configure(
            SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
            lambda reads: CoreReadSession(None, server.client, Core(), reads, clock=lambda: NOW),
            yaml_reader=None,
        )
        return provider

    async def test_a_frame_just_under_the_bound_is_read_whole(self):
        server = await self.serve(FRAME_BOUND - 1_000)
        result = await asyncio.wait_for(self.session(server).dashboard_body(None), WAIT)
        self.assertEqual(result.status, c.COMPLETE)
        self.assertEqual(len(result.value["views"][0]["title"]), FRAME_BOUND - 1_000)
        self.assertLess(server.frame_bytes, FRAME_BOUND)

    async def test_a_frame_over_the_bound_is_a_closed_refusal_not_a_result(self):
        server = await self.serve(FRAME_BOUND + 100_000)
        result = await asyncio.wait_for(self.session(server).dashboard_body(None), WAIT)
        self.assertEqual(result.status, c.UNAVAILABLE)
        self.assertEqual(result.reason, "response_too_large")
        self.assertIsNone(result.value)
        self.assertGreater(server.frame_bytes, FRAME_BOUND)
        self.assertEqual(server.commands[0]["type"], "lovelace/config")

    async def test_the_configuration_read_refuses_with_the_closed_provider_error(self):
        server = await self.serve(FRAME_BOUND + 100_000, list_first=True)
        with self.assertRaises(DashboardProviderError) as caught:
            await asyncio.wait_for(
                self.provider(server).get_dashboard_config(
                    url_path="default", force_reload=False, response_limit=LIMIT), WAIT)
        self.assertEqual([command["type"] for command in server.commands],
                         ["lovelace/dashboards/list", "lovelace/config"])
        self.assertEqual(caught.exception.code, ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE)
        self.assertNotIn("xxxx", json.dumps(caught.exception.details, default=str))
        details = caught.exception.details
        # The refusal is Engineering's own frame bound, stated in bytes, and
        # never reported as an upstream or ha-mcp failure.
        self.assertEqual(details["core_frame_limit_bytes"], FRAME_BOUND)
        self.assertEqual(details["refused_by"], "engineering_frame_limit")
        self.assertIs(details["configuration_returned"], False)
        self.assertIs(details["upstream_dispatch_occurred"], False)
        self.assertEqual(details["core_read_reason"], "response_too_large")

    async def test_a_batch_read_over_the_bound_fails_its_targets_and_is_never_complete(self):
        server = await self.serve(FRAME_BOUND + 100_000)
        result = await asyncio.wait_for(
            self.session(server).dashboard_configs((None,), lambda body: len(json.dumps(body))), WAIT)
        self.assertEqual(result.status, c.UNAVAILABLE)
        self.assertEqual(result.reason, "response_too_large")
        self.assertEqual(dict(result.value or {}), {})

    async def test_a_frame_over_the_body_bound_but_under_the_frame_bound_is_transported(self):
        server = await self.serve(BODY_BOUND + 100_000)
        result = await asyncio.wait_for(self.session(server).dashboard_body(None), WAIT)
        self.assertEqual(result.status, c.COMPLETE)
        self.assertGreater(server.frame_bytes, BODY_BOUND)
        self.assertLess(server.frame_bytes, FRAME_BOUND)

    async def test_the_client_names_an_over_bound_frame_and_nothing_else_by_that_reason(self):
        for options, reason in (
            ({"title_bytes": FRAME_BOUND + 100_000}, "response_too_large"),
            ({"title_bytes": 10, "raw": "not json"}, "malformed_response"),
            ({"title_bytes": 10, "id_offset": 7}, "malformed_response"),
            ({"title_bytes": 10, "close": True}, "malformed_response"),
            ({"title_bytes": 10, "binary": True}, "malformed_response"),
            ({"title_bytes": 10, "bad_utf8": True}, "malformed_response"),
        ):
            with self.subTest(reason=reason, options=sorted(options)):
                server = await self.serve(**options)
                with self.assertRaises(HomeAssistantApiError) as caught:
                    await asyncio.wait_for(
                        server.client.command_batch([{"type": "lovelace/config"}]), WAIT)
                self.assertEqual(caught.exception.details.get("reason"), reason)

    async def test_a_small_unparseable_or_misnumbered_frame_stays_a_generic_command_failure(self):
        for options in (
            {"title_bytes": 10, "raw": "not json"}, {"title_bytes": 10, "id_offset": 7},
            {"title_bytes": 10, "binary": True}, {"title_bytes": 10, "bad_utf8": True},
        ):
            with self.subTest(options=sorted(options)):
                server = await self.serve(**options)
                result = await asyncio.wait_for(self.session(server).dashboard_body(None), WAIT)
                self.assertEqual(result.status, c.UNAVAILABLE)
                self.assertEqual(result.reason, "command_failed")
                self.assertIsNone(result.value)


if __name__ == "__main__":
    unittest.main()
