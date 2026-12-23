"""HAMCP-591 B4: the bounded ``system_health/info`` subscription.

Actual loopback WebSocket peers, synthetic credentials and data, no external
services. The peer follows Core 2026.11.3 ``components/system_health``
``handle_info``: a result, an ``initial`` event, one ``update`` per pending
value, then ``finish``.
"""

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402

TOKEN = "SYNTHETIC_SYSTEM_HEALTH_TOKEN"
COMMAND = {"id": 1, "type": "system_health/info"}
RESULT = {"id": 1, "type": "result", "success": True, "result": None}
INITIAL_DATA = {
    "homeassistant": {"info": {"version": "2026.11.3", "installation_type": "Home Assistant OS"}},
    "cloud": {"info": {"logged_in": True, "can_reach_cloud": {"type": "pending"}},
              "manage_url": "/config/cloud"},
}


def event(body, *, identifier=1):
    return {"id": identifier, "type": "event", "event": body}


INITIAL = event({"type": "initial", "data": INITIAL_DATA})
UPDATE = event({"type": "update", "domain": "cloud", "key": "can_reach_cloud", "success": True, "data": "ok"})
FINISH = event({"type": "finish"})


class Peer:
    """One synthetic Core: ``frames`` are sent after the command arrives."""

    def __init__(self):
        self.frames = [RESULT, INITIAL, UPDATE, FINISH]
        self.hold = False          # after the frames, send nothing more
        self.drip = None           # seconds between repeated updates, forever
        self.flood = False         # updates without pause, forever
        self.auth_type = "auth_ok"
        self.auth_frame = None
        self.status = None
        self.redirect = None       # a path the first request is redirected to
        self.received = []         # every client frame after auth
        self.authenticated = False  # the auth frame arrived
        self.closed_by_client = asyncio.Event()
        self.done = asyncio.Event()
        self.connections = 0

    async def handler(self, request):
        self.connections += 1
        if self.status is not None:
            return web.Response(status=self.status)
        if self.redirect is not None and request.path != self.redirect:
            raise web.HTTPFound(self.redirect)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        try:
            await socket.send_str(self.auth_frame or '{"type":"auth_required","ha_version":"2026.11.3"}')
            auth = await socket.receive_json()
            assert auth == {"type": "auth", "access_token": TOKEN}
            self.authenticated = True
            await socket.send_json({"type": self.auth_type, "ha_version": "2026.11.3"})
            reader = asyncio.ensure_future(self.read(socket))
            try:
                await asyncio.sleep(0)
                for frame in self.frames:
                    if type(frame) is bytes:
                        await socket.send_bytes(frame)
                    else:
                        await (socket.send_str(frame) if type(frame) is str else socket.send_json(frame))
                if self.flood:
                    while not socket.closed:
                        await socket.send_json(UPDATE)
                        await asyncio.sleep(0)
                elif self.drip is not None:
                    while not socket.closed:
                        await asyncio.sleep(self.drip)
                        await socket.send_json(UPDATE)
                await reader
            finally:
                reader.cancel()
        except (Exception, asyncio.CancelledError):
            pass  # the client closed or refused first; the test checks what arrived
        finally:
            await socket.close()
            self.done.set()
        return socket

    async def read(self, socket):
        while True:
            message = await socket.receive()
            if message.type == web.WSMsgType.TEXT:
                self.received.append(json.loads(message.data))
                continue
            if message.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSING, web.WSMsgType.CLOSED):
                self.closed_by_client.set()
            return


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peer = Peer()
        app = web.Application()
        async def route(request):
            return await self.peer.handler(request)
        app.router.add_get("/{path:.*}", route)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.client = HomeAssistantWebSocketClient(SimpleNamespace(
            websocket_url=f"ws://127.0.0.1:{port}/api/websocket", ha_token=TOKEN))
        self.telemetry, self.token = begin_request()
        self.telemetry.core_dispatch_authorizer = lambda: True

    async def asyncTearDown(self):
        end_request(self.token)
        await self.runner.cleanup()

    async def read(self, seconds=1.0):
        return await self.client.read_system_health(seconds=seconds)

    async def assertClosed(self):
        """The peer saw the client close: Core then ends the subscription."""

        await asyncio.wait_for(self.peer.done.wait(), 2)
        self.assertTrue(self.peer.closed_by_client.is_set())
        # Only the one command; never an unsubscribe or any other frame.
        self.assertIn(self.peer.received, ([], [COMMAND]))

    async def test_finished_stream_one_command_and_closed(self):
        value = await self.read()
        self.assertEqual(value, {"initial": INITIAL["event"], "updates": [UPDATE["event"]], "finished": True})
        await self.assertClosed()
        self.assertEqual(self.peer.received, [COMMAND])
        self.assertEqual(self.peer.connections, 1)
        self.assertEqual((self.telemetry.ha_request_count, self.telemetry.ha_active_requests), (1, 0))
        self.assertIn("system_health/info", self.telemetry.endpoint_categories)
        self.assertFalse(self.telemetry.timeout_occurred)

    async def test_nothing_pending_finishes_after_initial(self):
        self.peer.frames = [RESULT, INITIAL, FINISH]
        value = await self.read()
        self.assertEqual((value["updates"], value["finished"]), ([], True))
        await self.assertClosed()

    async def test_finish_stops_reading(self):
        self.peer.frames = [RESULT, INITIAL, FINISH, UPDATE, "not json"]
        value = await self.read()
        self.assertEqual((value["updates"], value["finished"]), ([], True))
        await self.assertClosed()

    async def test_timeout_before_initial_is_a_timeout(self):
        for frames in ([], [RESULT]):
            self.peer = Peer()
            self.peer.frames = frames
            with self.subTest(frames=frames), self.assertRaises(HomeAssistantTimeoutError):
                await self.read(0.3)
            await self.assertClosed()
            self.assertTrue(self.telemetry.timeout_occurred)
            self.assertEqual(self.telemetry.ha_active_requests, 0)

    async def test_timeout_after_initial_returns_unfinished(self):
        self.peer.frames = [RESULT, INITIAL]
        value = await self.read(0.3)
        self.assertEqual(value, {"initial": INITIAL["event"], "updates": [], "finished": False})
        await self.assertClosed()
        self.assertTrue(self.telemetry.timeout_occurred)

    async def test_slow_never_ending_stream_is_cut_at_the_deadline(self):
        self.peer.frames = [RESULT, INITIAL]
        self.peer.drip = 0.05
        # HAMCP-784c: no elapsed bound. The read arms one deadline, the
        # caller's 0.4 s, and the stream ends there: a timeout, not the frame
        # cap (256 frames at 50 ms would raise malformed after ~13 s).
        armed = []

        class Recorded:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            def timeout(self, delay):
                armed.append(delay)
                return asyncio.timeout(delay)
        with mock.patch.object(ws_module, "asyncio", Recorded()):
            value = await self.read(0.4)
        self.assertEqual(armed, [0.4])
        self.assertTrue(self.telemetry.timeout_occurred)
        self.assertFalse(value["finished"])
        self.assertGreater(len(value["updates"]), 0)
        await self.assertClosed()

    async def test_fast_never_ending_stream_is_cut_at_the_frame_cap(self):
        self.peer.frames = [RESULT, INITIAL]
        self.peer.flood = True
        with self.assertRaises(HomeAssistantApiError) as found:
            await self.read(5.0)
        self.assertTrue(found.exception.details["provider_response_received"])
        await self.assertClosed()

    async def test_frame_cap_counts_every_frame(self):
        cap = ws_module.SYSTEM_HEALTH_FRAMES
        # auth_required, auth_ok, result, initial: the rest of the cap is updates.
        self.peer.frames = [RESULT, INITIAL] + [UPDATE] * (cap - 4) + [FINISH]
        with self.assertRaises(HomeAssistantApiError):
            await self.read(5.0)
        await self.assertClosed()

    async def test_stream_inside_the_frame_cap_is_read_whole(self):
        cap = ws_module.SYSTEM_HEALTH_FRAMES
        self.peer.frames = [RESULT, INITIAL] + [UPDATE] * (cap - 5) + [FINISH]
        value = await self.read(5.0)
        self.assertEqual((len(value["updates"]), value["finished"]), (cap - 5, True))
        await self.assertClosed()

    async def test_oversize_frame_is_refused(self):
        big = "x" * ws_module.SYSTEM_HEALTH_FRAME_BYTES
        self.peer.frames = [RESULT, event({"type": "initial", "data": {"synthetic": {"info": {"v": big}}}})]
        with self.assertRaises(HomeAssistantApiError) as found:
            await self.read()
        self.assertTrue(found.exception.details["provider_response_received"])
        await self.assertClosed()

    async def test_frame_at_the_byte_cap_is_read(self):
        overhead = len(json.dumps(event({"type": "initial", "data": {"s": {"info": {"v": ""}}}})).encode())
        filler = "x" * (ws_module.SYSTEM_HEALTH_FRAME_BYTES - overhead)
        initial = event({"type": "initial", "data": {"s": {"info": {"v": filler}}}})
        self.assertEqual(len(json.dumps(initial).encode()), ws_module.SYSTEM_HEALTH_FRAME_BYTES)
        self.peer.frames = [RESULT, json.dumps(initial), FINISH]
        value = await self.read()
        self.assertTrue(value["finished"])

    async def test_total_bytes_are_capped(self):
        chunk = "y" * (ws_module.SYSTEM_HEALTH_FRAME_BYTES - 200)
        frames = [RESULT, INITIAL]
        for index in range(ws_module.SYSTEM_HEALTH_BYTES // len(chunk) + 1):
            frames.append(event({"type": "update", "domain": "cloud", "key": f"k{index}", "success": True,
                                 "data": chunk}))
        self.peer.frames = frames + [FINISH]
        with self.assertRaises(HomeAssistantApiError):
            await self.read(5.0)
        await self.assertClosed()

    async def test_oversize_auth_frame_is_refused_before_auth(self):
        self.peer.auth_frame = json.dumps({"type": "auth_required", "pad": "z" * ws_module.SYSTEM_HEALTH_AUTH_BYTES})
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await asyncio.wait_for(self.peer.done.wait(), 2)
        self.assertEqual(self.peer.received, [])

    async def test_malformed_messages_are_refused(self):
        cases = [
            "not json",
            '{"id":1,"type":"result","success":true,"result":null,"result":null}',
            '{"id":1,"type":"result","success":true,"result":NaN}',
            '{"id":1,"type":"result","success":true,"result":1e999}',
            '[1]',
            '{"id":2,"type":"result","success":true,"result":null}',
            '{"id":true,"type":"result","success":true,"result":null}',
            '{"id":1,"type":"result","success":1,"result":null}',
            '{"id":1,"type":"result","success":true}',
            '{"id":1,"type":"result","success":true,"result":null,"error":{}}',
            json.dumps(INITIAL),
        ]
        events = [
            [RESULT, UPDATE],
            [RESULT, FINISH],
            [RESULT, INITIAL, INITIAL],
            [RESULT, INITIAL, event({"type": "synthetic"})],
            [RESULT, INITIAL, event({"type": "update"}, identifier=2)],
            [RESULT, INITIAL, {"id": 1, "type": "event", "event": {"type": "finish"}, "extra": 1}],
            [RESULT, INITIAL, {"id": 1, "type": "result", "success": True, "result": None}],
            [RESULT, INITIAL, event("finish")],
            [RESULT, INITIAL, event({"kind": "finish"})],
            [RESULT, event({"type": "initial", "data": {}}, identifier=True)],
        ]
        for frames in [[case] for case in cases] + events:
            self.peer = Peer()
            self.peer.frames = frames
            self.peer.hold = True
            with self.subTest(frames=frames), self.assertRaises(HomeAssistantApiError) as found:
                await self.read()
            self.assertTrue(found.exception.details["provider_response_received"])
            await self.assertClosed()

    async def test_a_binary_frame_is_refused(self):
        # Core sends text frames only; a binary frame is refused even when it holds a valid message.
        for frames in ([json.dumps(RESULT).encode()], [RESULT, json.dumps(INITIAL).encode(), FINISH]):
            self.peer = Peer()
            self.peer.frames = frames
            self.peer.hold = True
            with self.subTest(frames=frames), self.assertRaises(HomeAssistantApiError) as found:
                await self.read()
            self.assertTrue(found.exception.details["provider_response_received"])
            await self.assertClosed()

    async def test_a_greeting_other_than_auth_required_sends_nothing(self):
        for greeting in ('{"type":"auth_ok","ha_version":"2026.11.3"}', '{"type":"synthetic"}', "{}"):
            self.peer = Peer()
            self.peer.auth_frame = greeting
            with self.subTest(greeting=greeting), self.assertRaises(HomeAssistantApiError):
                await self.read()
            await asyncio.wait_for(self.peer.done.wait(), 2)
            # Neither the token nor the command was sent.
            self.assertEqual(self.peer.received, [])
            self.assertFalse(self.peer.authenticated)

    async def test_command_failure_maps_without_reflecting_text(self):
        for code, kind in (("unauthorized", AuthorizationError), ("forbidden", AuthorizationError),
                           ("unknown_command", HomeAssistantApiError),
                           ("SYNTHETIC_PRIVATE_CODE", HomeAssistantApiError)):
            self.peer = Peer()
            self.peer.frames = [{"id": 1, "type": "result", "success": False,
                                 "error": {"code": code, "message": "SYNTHETIC_PRIVATE_ERROR"}}]
            with self.subTest(code=code), self.assertRaises(kind) as found:
                await self.read()
            self.assertIs(type(found.exception), kind)
            self.assertTrue(found.exception.details["provider_response_received"])
            self.assertNotIn("SYNTHETIC_PRIVATE", repr(found.exception.details))
            await self.assertClosed()

    async def test_authentication_failure_sends_no_command(self):
        self.peer.auth_type = "auth_invalid"
        with self.assertRaises(AuthorizationError) as found:
            await self.read()
        self.assertTrue(found.exception.call_not_sent)
        await asyncio.wait_for(self.peer.done.wait(), 2)
        self.assertEqual(self.peer.received, [])

    async def test_handshake_refusal(self):
        for status, kind in ((401, AuthorizationError), (403, AuthorizationError), (500, HomeAssistantApiError)):
            self.peer.status = status
            with self.subTest(status=status), self.assertRaises(kind):
                await self.read()
        self.assertEqual(self.peer.received, [])

    async def test_redirect_is_not_followed(self):
        self.peer.redirect = "/elsewhere"
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual((self.peer.connections, self.peer.received), (1, []))

    async def test_environment_proxy_is_ignored(self):
        # A proxy from the environment is never used: the read reaches the
        # peer directly although the proxy port refuses every connection.
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{closed.getsockname()[1]}"
        try:
            with mock.patch.dict(os.environ, {name: proxy for name in (
                    "HTTP_PROXY", "HTTPS_PROXY", "WS_PROXY", "WSS_PROXY", "ALL_PROXY",
                    "http_proxy", "https_proxy", "ws_proxy", "wss_proxy", "all_proxy")}):
                for name in ("NO_PROXY", "no_proxy"):
                    os.environ.pop(name, None)
                value = await self.read()
        finally:
            closed.close()
        self.assertTrue(value["finished"])
        self.assertEqual(self.peer.connections, 1)

    async def test_unreachable_peer_is_unavailable(self):
        await self.runner.cleanup()
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.runner = web.AppRunner(web.Application())
        await self.runner.setup()

    async def test_authority_refused_before_connecting(self):
        for authorizer in (None, lambda: False):
            self.telemetry.core_dispatch_authorizer = authorizer
            with self.subTest(authorizer=authorizer), self.assertRaises(HomeAssistantUnavailableError):
                await self.read()
        self.assertEqual(self.peer.connections, 0)

    async def test_authority_lost_after_auth_sends_no_command(self):
        calls = [0]

        def authorize():
            calls[0] += 1
            return calls[0] < 2
        self.telemetry.core_dispatch_authorizer = authorize
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        await asyncio.wait_for(self.peer.done.wait(), 2)
        self.assertEqual(self.peer.received, [])

    async def test_authority_lost_before_publication_returns_nothing(self):
        for frames in ([RESULT, INITIAL, UPDATE, FINISH], [RESULT, INITIAL]):
            self.peer = Peer()
            self.peer.frames = frames
            calls = [0]

            def authorize():
                calls[0] += 1
                return calls[0] < 3
            self.telemetry.core_dispatch_authorizer = authorize
            with self.subTest(frames=len(frames)), self.assertRaises(HomeAssistantUnavailableError):
                await self.read(0.3)
            await self.assertClosed()
            self.assertEqual(self.peer.received, [COMMAND])

    async def test_seconds_is_bounded(self):
        for seconds in (0, -1, ws_module.SYSTEM_HEALTH_SECONDS + 0.001, float("nan"), float("inf"), True, "1"):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                await self.read(seconds)
        self.assertEqual(self.peer.connections, 0)
        self.assertEqual(self.telemetry.ha_request_count, 0)


class SourceTests(unittest.TestCase):
    def test_caps_are_fixed(self):
        self.assertEqual(ws_module.SYSTEM_HEALTH_COMMAND, "system_health/info")
        self.assertEqual(ws_module.SYSTEM_HEALTH_SECONDS, 10.0)
        self.assertEqual(ws_module.SYSTEM_HEALTH_AUTH_BYTES, 4_096)
        self.assertEqual(ws_module.SYSTEM_HEALTH_FRAME_BYTES, 262_144)
        self.assertEqual(ws_module.SYSTEM_HEALTH_BYTES, 1_048_576)
        self.assertEqual(ws_module.SYSTEM_HEALTH_FRAMES, 256)

    def test_the_subscription_sends_one_fixed_command(self):
        import inspect

        source = inspect.getsource(HomeAssistantWebSocketClient.read_system_health)
        source = source.split('"""', 2)[2]  # the code, not the docstring
        self.assertEqual(source.count(".send_json("), 2)  # auth, then the one command
        self.assertIn('send_json({"id": 1, "type": SYSTEM_HEALTH_COMMAND})', source)
        for forbidden in ("unsubscribe", "call_service", "supported_features", "coalesce"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
