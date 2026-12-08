"""HAMCP-646 listeners: the bounded ``render_template`` subscription (RED until implemented).

SEPARABLE from the rest of 646: this file only tests the proposed
``HomeAssistantWebSocketClient.read_template_render``. If Josh chooses the named
parity gap instead, delete this file and the method; nothing else depends on it.

Architect conditions (peer, 2026-12-08): bespoke and bounded, modelled on
``read_system_health``; one subscription; a hard timeout; a frame cap; an
EXPLICIT ``unsubscribe_events`` before the close (this differs from
``read_system_health``, which only closes); the connection is never reused.

Names and the frame shapes are PROPOSALS held in ``PROPOSED``. The peer follows
Core's ``render_template`` subscription as ha-mcp 9.2.0 reads it
(``client/rest_client.py`` ``_handle_render_template``): a result frame, then
``event`` frames carrying ``{"result", "listeners"}`` or ``{"error", "level"}``.
The ``unsubscribe_events`` shape is VERIFIED against Core 2026.11.3 and 2026.12.0 (identical handlers)
``websocket_api/commands.py`` (read 2026-12-08, fetched outside the worktree):
``{"type": "unsubscribe_events", "subscription": <positive int>}`` where the
subscription is the id of the original ``render_template`` command; Core replies
``result`` on success or error ``not_found`` when no subscription exists. Core
registers the subscription only AFTER a successful setup, so a refused command
(template error at setup, or ``Exceeded maximum execution time`` under
``timeout``) is a failed ``result`` frame with nothing to release. Not checked
against the Core version the house runs. Loopback peer, synthetic values only.
"""

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    HomeAssistantApiError, HomeAssistantTimeoutError, HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from tests.test_hamcp591_system_health_transport import TOKEN, Peer  # noqa: E402

PROPOSED = {"method": "read_template_render", "timeout_default": 3.0, "frame_cap": 32}
TEMPLATE = "{{ states('sensor.synthetic') }}"
LISTENERS = {"all": False, "entities": ["sensor.synthetic"], "domains": [], "time": False}
COMMAND = {"id": 1, "type": "render_template", "template": TEMPLATE, "timeout": 1.0, "report_errors": True}
UNSUBSCRIBE = {"id": 2, "type": "unsubscribe_events", "subscription": 1}
RESULT = {"id": 1, "type": "result", "success": True, "result": None}
VERDICT = {"id": 1, "type": "event", "event": {"result": "42", "listeners": LISTENERS}}
WARNING = {"id": 1, "type": "event", "event": {"error": "synthetic warning", "level": "WARNING"}}
ERROR = {"id": 1, "type": "event", "event": {"error": "synthetic template error", "level": "ERROR"}}
REFUSED = {"id": 1, "type": "result", "success": False,
           "error": {"code": "template_error", "message": "synthetic setup failure"}}


class Listeners(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peer = Peer()
        self.peer.frames = [RESULT, VERDICT]
        app = web.Application()

        async def route(request):
            return await self.peer.handler(request)
        app.router.add_get("/{path:.*}", route)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.client = HomeAssistantWebSocketClient(SimpleNamespace(
            websocket_url=f"ws://127.0.0.1:{port}/api/websocket", ha_token=TOKEN))
        self.telemetry, self.token = begin_request()
        self.telemetry.core_dispatch_authorizer = lambda: True

    async def asyncTearDown(self):
        end_request(self.token)
        await self.runner.cleanup()

    async def read(self, seconds=1.0):
        return await getattr(self.client, PROPOSED["method"])(TEMPLATE, seconds=seconds)

    async def assertClosed(self):
        await asyncio.wait_for(self.peer.done.wait(), 2)
        self.assertTrue(self.peer.closed_by_client.is_set())

    async def test_the_verdict_is_returned_then_the_subscription_is_explicitly_released(self):
        value = await self.read()
        self.assertEqual(value, {"result": "42", "listeners": LISTENERS})
        await self.assertClosed()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE])
        self.assertEqual(self.peer.connections, 1)

    async def test_an_error_verdict_is_a_classified_error_and_still_unsubscribes(self):
        self.peer.frames = [RESULT, WARNING, ERROR]
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await self.assertClosed()
        self.assertEqual(self.peer.received[-1], UNSUBSCRIBE)

    async def test_a_refused_command_is_a_classified_error_and_sends_no_unsubscribe(self):
        # Core registers the subscription only after a successful setup, so there is nothing to release.
        self.peer.frames = [REFUSED]
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await self.assertClosed()
        self.assertEqual(self.peer.received, [COMMAND])

    async def test_no_verdict_by_the_deadline_is_a_timeout_and_closes(self):
        self.peer.frames = [RESULT]
        with self.assertRaises(HomeAssistantTimeoutError):
            await self.read(0.3)
        await self.assertClosed()
        self.assertEqual(self.telemetry.ha_active_requests, 0)

    async def test_a_flood_of_warnings_is_cut_at_the_frame_cap(self):
        self.peer.frames = [RESULT, *([WARNING] * (PROPOSED["frame_cap"] * 4))]
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await self.assertClosed()

    async def test_an_unauthorized_dispatch_opens_no_connection(self):
        self.telemetry.core_dispatch_authorizer = lambda: False
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual(self.peer.connections, 0)

    async def test_the_connection_is_never_reused(self):
        await self.read()
        await self.assertClosed()
        self.peer.done.clear()
        self.peer.closed_by_client.clear()
        await self.read()
        self.assertEqual(self.peer.connections, 2)


if __name__ == "__main__":
    unittest.main()
