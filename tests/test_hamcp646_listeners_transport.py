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
import json
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    SYSTEM_HEALTH_AUTH_BYTES, SYSTEM_HEALTH_BYTES, SYSTEM_HEALTH_FRAME_BYTES,
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, HomeAssistantApiError, HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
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
GREETING = '{"type":"auth_required","ha_version":"2026.11.3"}'  # what ``Peer`` sends first
AUTH_OK = json.dumps({"type": "auth_ok", "ha_version": "2026.11.3"})


class QuietPeer(Peer):
    """A Core that goes quiet at ``stage``, or holds ``auth_ok`` back for ``delay`` seconds."""

    stage = None  # "greeting": silent from the start; "auth_ok": silent after auth; "drop": no HTTP reply
    delay = 0.0

    async def handler(self, request):
        self.connections += 1
        if self.stage == "drop":
            request.transport.abort()
            return web.Response(status=500)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        try:
            if self.stage != "greeting":
                await socket.send_str(GREETING)
                await socket.receive_json()
                self.authenticated = True
            if self.stage in ("greeting", "auth_ok"):
                await self.read(socket)
                return socket
            await asyncio.sleep(self.delay)
            await socket.send_json({"type": "auth_ok", "ha_version": "2026.11.3"})
            reader = asyncio.ensure_future(self.read(socket))
            try:
                await asyncio.sleep(0)
                for frame in self.frames:
                    await (socket.send_str(frame) if type(frame) is str else socket.send_json(frame))
                await reader
            finally:
                reader.cancel()
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            await socket.close()
            self.done.set()
        return socket


class Harness(unittest.IsolatedAsyncioTestCase):
    def make_peer(self):
        return Peer()

    async def asyncSetUp(self):
        self.peer = self.make_peer()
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

    def reset(self):
        self.peer.done.clear()
        self.peer.closed_by_client.clear()
        self.peer.received.clear()


class Listeners(Harness):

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

    # ---- guards: each case below is one refusal the method must keep ----

    async def assertRefused(self, frames, error=HomeAssistantApiError, *, unsubscribed):
        self.peer.frames = frames
        with self.assertRaises(error) as caught:
            await self.read()
        await self.assertClosed()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE] if unsubscribed else [COMMAND])
        self.assertEqual(self.telemetry.ha_active_requests, 0)
        return caught.exception

    def verdict(self, **changes):
        return {"id": 1, "type": "event", "event": {"result": "42", "listeners": {**LISTENERS, **changes}}}

    async def test_a_malformed_listeners_shape_is_refused_and_released(self):
        cases = {
            "missing key": {"all": False, "entities": [], "domains": []},
            "extra key": {**LISTENERS, "extra": []},
            "all not bool": {**LISTENERS, "all": 0},
            "time not bool": {**LISTENERS, "time": "no"},
            "entities not list": {**LISTENERS, "entities": "sensor.synthetic"},
            "domains not list": {**LISTENERS, "domains": {}},
            "entity not str": {**LISTENERS, "entities": ["sensor.synthetic", 1]},
            "domain not str": {**LISTENERS, "domains": [None]},
        }
        for name, listeners in cases.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                await self.assertRefused(
                    [RESULT, {"id": 1, "type": "event", "event": {"result": "42", "listeners": listeners}}],
                    unsubscribed=True)
        with self.subTest("not a dict"):
            self.peer.done.clear()
            self.peer.closed_by_client.clear()
            self.peer.received.clear()
            await self.assertRefused(
                [RESULT, {"id": 1, "type": "event", "event": {"result": "42", "listeners": []}}],
                unsubscribed=True)

    async def test_an_event_that_is_not_ours_is_refused_and_released(self):
        cases = {
            "other id": {**VERDICT, "id": 2},
            "non-int id": {**VERDICT, "id": "1"},
            "bool id": {**VERDICT, "id": True},
            "wrong type": {**VERDICT, "type": "result"},
            "extra key": {**VERDICT, "extra": 1},
            "event not dict": {"id": 1, "type": "event", "event": []},
            "verdict with error": {"id": 1, "type": "event", "event": {
                "result": "42", "listeners": LISTENERS, "error": "synthetic"}},
            "verdict without result": {"id": 1, "type": "event", "event": {"listeners": LISTENERS}},
            "warning without text": {"id": 1, "type": "event", "event": {"error": 1, "level": "WARNING"}},
            "unknown level": {"id": 1, "type": "event", "event": {"error": "x", "level": "INFO"}},
        }
        for name, event in cases.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                await self.assertRefused([RESULT, event], unsubscribed=True)

    async def test_a_result_frame_that_is_not_a_clean_acceptance_is_refused(self):
        cases = {
            "other id": {**RESULT, "id": 2},
            "bool id": {**RESULT, "id": True},
            "float id": {**RESULT, "id": 1.0},
            "success not bool": {**RESULT, "success": 1},
            "success without result": {"id": 1, "type": "result", "success": True},
            "success with error": {**RESULT, "error": {"code": "x"}},
            "not a result": {**RESULT, "type": "event"},
        }
        for name, frame in cases.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                await self.assertRefused([frame, VERDICT], unsubscribed=False)

    async def test_an_authorization_refusal_is_an_authorization_error_and_sends_no_unsubscribe(self):
        for code in ("unauthorized", "forbidden"):
            with self.subTest(code):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                await self.assertRefused(
                    [{"id": 1, "type": "result", "success": False, "error": {"code": code}}],
                    AuthorizationError, unsubscribed=False)

    async def test_core_error_text_is_never_carried(self):
        error = await self.assertRefused([REFUSED], unsubscribed=False)
        self.assertNotIn("synthetic setup failure", repr(error.details) + str(error))
        self.peer.done.clear()
        self.peer.closed_by_client.clear()
        self.peer.received.clear()
        error = await self.assertRefused([RESULT, ERROR], unsubscribed=True)
        self.assertNotIn("synthetic template error", repr(error.details) + str(error))

    async def test_a_failed_authentication_sends_no_command(self):
        self.peer.auth_type = "auth_invalid"
        with self.assertRaises(AuthorizationError) as caught:
            await self.read()
        await self.assertClosed()
        self.assertEqual(self.peer.received, [])
        self.assertTrue(caught.exception.call_not_sent)

    async def test_a_rejected_handshake_is_classified(self):
        for status, kind, code in ((401, AuthorizationError, ErrorCode.AUTHORIZATION_FAILURE),
                                   (403, AuthorizationError, ErrorCode.AUTHORIZATION_FAILURE),
                                   (500, HomeAssistantApiError, ErrorCode.HA_API_ERROR)):
            with self.subTest(status=status):
                self.peer.status = status
                self.telemetry.error_code = None
                with self.assertRaises(kind):
                    await self.read()
                self.assertEqual(self.telemetry.error_code, code.value)

    async def test_a_wrong_greeting_sends_no_auth_or_command(self):
        self.peer.auth_frame = '{"type":"hello"}'
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        self.assertFalse(self.peer.authenticated)
        self.assertEqual(self.peer.received, [])

    async def test_the_frame_cap_counts_every_frame_and_admits_exactly_the_cap(self):
        # Two auth frames, the result, the warnings and the verdict: 32 in all.
        cap = PROPOSED["frame_cap"]
        self.peer.frames = [RESULT, *([WARNING] * (cap - 4)), VERDICT]
        self.assertEqual((await self.read())["result"], "42")
        await self.assertClosed()
        self.peer.done.clear()
        self.peer.closed_by_client.clear()
        self.peer.received.clear()
        await self.assertRefused([RESULT, *([WARNING] * (cap - 3)), VERDICT], unsubscribed=True)

    async def test_a_frame_over_the_size_cap_a_binary_frame_and_bad_json_are_refused(self):
        big = '{"id":1,"type":"event","event":{"result":"%s","listeners":{}}}' % ("x" * SYSTEM_HEALTH_FRAME_BYTES)
        for name, frame in {"oversize": big, "binary": b"{}", "not json": "{", "not an object": "[]",
                            "duplicate key": '{"id":1,"id":1}', "constant": '{"id":NaN}'}.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                # An oversize frame makes aiohttp close the socket itself: nothing is left to
                # send an unsubscribe on, and the close ends the subscription.
                await self.assertRefused([RESULT, frame], unsubscribed=name != "oversize")

    async def test_bad_arguments_open_no_connection(self):
        for seconds in (0, -1, 10.5, float("nan"), float("inf"), True, "3", None):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                await self.client.read_template_render(TEMPLATE, seconds=seconds)
        for template in ("", None, 1, b"x"):
            with self.subTest(template=template), self.assertRaises(ValueError):
                await self.client.read_template_render(template)
        self.assertEqual(self.peer.connections, 0)
        self.peer.frames = [RESULT, VERDICT]
        self.assertEqual((await self.client.read_template_render(TEMPLATE, seconds=10.0))["result"], "42")

    async def test_authority_is_rechecked_after_auth_and_after_the_close(self):
        # Three checks: before the connection, after auth_ok, after the close.
        for allowed in (1, 2):
            with self.subTest(allowed=allowed):
                calls = []
                self.telemetry.core_dispatch_authorizer = lambda: (calls.append(1) or len(calls) <= allowed)
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                self.peer.frames = [RESULT, VERDICT]
                with self.assertRaises(HomeAssistantUnavailableError):
                    await self.read()
                await self.assertClosed()
                # Revoked after auth: the command is not written; after the close: it was.
                self.assertEqual(self.peer.received, [] if allowed == 1 else [COMMAND, UNSUBSCRIBE])

    # ---- the request's error code, the timing bounds and the byte budgets ----

    async def test_a_failed_authentication_records_the_authorization_code(self):
        self.peer.auth_type = "auth_invalid"
        with self.assertRaises(AuthorizationError):
            await self.read()
        self.assertEqual(self.telemetry.error_code, ErrorCode.AUTHORIZATION_FAILURE.value)

    async def test_an_authorization_refusal_records_the_authorization_code(self):
        await self.assertRefused(
            [{"id": 1, "type": "result", "success": False, "error": {"code": "unauthorized"}}],
            AuthorizationError, unsubscribed=False)
        self.assertEqual(self.telemetry.error_code, ErrorCode.AUTHORIZATION_FAILURE.value)

    async def test_a_refusal_whose_error_is_not_an_object_is_a_plain_api_error(self):
        # ``unauthorized`` as a bare string or list is not Core's error object: no authorization claim.
        for name, error in {"string": "unauthorized", "list": ["unauthorized"], "null": None}.items():
            with self.subTest(name):
                self.reset()
                self.telemetry.error_code = None
                await self.assertRefused([{"id": 1, "type": "result", "success": False, "error": error}],
                                         HomeAssistantApiError, unsubscribed=False)
                self.assertEqual(self.telemetry.error_code, ErrorCode.HA_API_ERROR.value)
        self.reset()
        await self.assertRefused([{"id": 1, "type": "result", "success": False}],
                                 HomeAssistantApiError, unsubscribed=False)

    async def test_an_unreachable_peer_is_unavailable_and_records_that_code(self):
        await self.runner.cleanup()
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_UNAVAILABLE.value)

    async def test_an_unauthorized_dispatch_records_the_provider_code_and_needs_a_real_authorizer(self):
        with self.subTest("authorizer says no"):
            self.telemetry.core_dispatch_authorizer = lambda: False
            with self.assertRaises(HomeAssistantUnavailableError):
                await self.read()
            self.assertEqual(self.telemetry.error_code, ErrorCode.PROVIDER_UNAVAILABLE.value)
        with self.subTest("no authorizer is not authority"):
            self.telemetry.core_dispatch_authorizer = None
            with self.assertRaises(HomeAssistantUnavailableError):
                await self.read()
        with self.subTest("no request context is not authority"):
            with mock.patch.object(ws_module, "current_telemetry", return_value=None):
                with self.assertRaises(HomeAssistantUnavailableError):
                    await self.read()
        self.assertEqual(self.peer.connections, 0)

    async def test_the_no_verdict_timeout_is_bounded_unsubscribes_and_is_recorded(self):
        self.peer.frames = [RESULT]
        started = time.monotonic()
        with self.assertRaises(HomeAssistantTimeoutError):
            await self.read(0.5)
        # The deadline is ``seconds``; the grace past it is only for the unsubscribe and the close.
        self.assertLess(time.monotonic() - started, 0.85)
        await self.assertClosed()
        self.assertEqual(self.peer.received, [{**COMMAND, "timeout": 0.5}, UNSUBSCRIBE])
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_TIMEOUT.value)
        self.assertTrue(self.telemetry.timeout_occurred)

    def unsubscribe_behaviour(self, behaviour):
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            if type(data) is dict and data.get("type") == "unsubscribe_events":
                return await behaviour()
            return await original(connection, data, *args, **kwargs)
        return mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json)

    async def test_an_unsubscribe_that_fails_or_hangs_does_not_lose_the_verdict(self):
        async def reset_by_peer():
            raise ConnectionResetError()

        async def connection_error():
            raise aiohttp.ClientConnectionError()

        async def closing():
            raise RuntimeError("closing")

        async def timed_out():
            raise TimeoutError()

        async def hangs():
            await asyncio.sleep(30)

        for name, behaviour in {"reset": reset_by_peer, "client error": connection_error,
                                "runtime error": closing, "timeout": timed_out, "hang": hangs}.items():
            with self.subTest(name):
                self.reset()
                started = time.monotonic()
                with self.unsubscribe_behaviour(behaviour):
                    value = await self.read(0.4)
                self.assertEqual(value, {"result": "42", "listeners": LISTENERS})
                # A hung unsubscribe is cut at the grace (0.4 s), well inside the outer bound.
                self.assertLess(time.monotonic() - started, 0.7)
                await self.assertClosed()

    async def test_the_redirect_the_environment_proxy_and_a_dropped_connection_are_not_followed_or_retried(self):
        with self.subTest("redirect"):
            self.peer.redirect = "/elsewhere"
            with self.assertRaises(HomeAssistantUnavailableError):
                await self.read()
            self.assertEqual((self.peer.connections, self.peer.received), (1, []))
        with self.subTest("proxy"):
            self.peer.redirect = None
            self.peer.connections = 0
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
            self.assertEqual(value["result"], "42")
            self.assertEqual(self.peer.connections, 1)

    async def test_a_duplicate_key_a_constant_and_a_non_finite_float_are_refused_in_an_event(self):
        listeners = json.dumps(LISTENERS)
        frames = {
            "duplicate key": '{"id":1,"type":"event","event":{"result":"42","result":"43","listeners":%s}}' % listeners,
            "NaN": '{"id":1,"type":"event","event":{"result":NaN,"listeners":%s}}' % listeners,
            "Infinity": '{"id":1,"type":"event","event":{"result":Infinity,"listeners":%s}}' % listeners,
            "overflowing float": '{"id":1,"type":"event","event":{"result":1e999,"listeners":%s}}' % listeners,
        }
        for name, frame in frames.items():
            with self.subTest(name):
                self.reset()
                await self.assertRefused([RESULT, frame], unsubscribed=True)
        self.reset()
        finite = '{"id":1,"type":"event","event":{"result":1.5,"listeners":%s}}' % listeners
        self.peer.frames = [RESULT, finite]
        self.assertEqual((await self.read())["result"], 1.5)

    def event_of_size(self, size, **fields):
        def make(pad):
            return json.dumps({"id": 1, "type": "event", "event": {"error": pad, "level": "WARNING"}})
        text = make("x" * (size - len(make("").encode())))
        self.assertEqual(len(text.encode()), size)
        return text

    async def test_an_event_may_be_exactly_the_cap_and_one_byte_more_is_cut_off(self):
        limit = SYSTEM_HEALTH_FRAME_BYTES
        self.peer.frames = [RESULT, self.event_of_size(limit), VERDICT]
        self.assertEqual((await self.read())["result"], "42")
        await self.assertClosed()
        self.reset()
        # aiohttp's own message cap (limit + 1) closes the socket: nothing is left to unsubscribe on.
        await self.assertRefused([RESULT, self.event_of_size(limit + 1), VERDICT], unsubscribed=False)

    async def test_an_auth_frame_may_be_exactly_the_auth_cap_and_not_a_byte_more(self):
        def greeting(size):
            make = lambda pad: '{"type":"auth_required","pad":"%s"}' % pad
            text = make("x" * (size - len(make(""))))
            self.assertEqual(len(text.encode()), size)
            return text
        self.peer.auth_frame = greeting(SYSTEM_HEALTH_AUTH_BYTES)
        self.assertEqual((await self.read())["result"], "42")
        await self.assertClosed()
        self.reset()
        self.peer.authenticated = False
        self.peer.auth_frame = greeting(SYSTEM_HEALTH_AUTH_BYTES + 1)
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        self.assertFalse(self.peer.authenticated)

    async def test_the_total_byte_budget_admits_exactly_the_cap_and_not_a_byte_more(self):
        small = sum(len(text.encode()) for text in (GREETING, AUTH_OK, json.dumps(RESULT), json.dumps(VERDICT)))
        big = 3 * SYSTEM_HEALTH_FRAME_BYTES
        last = SYSTEM_HEALTH_BYTES - small - big
        self.assertTrue(0 < last < SYSTEM_HEALTH_FRAME_BYTES)

        def frames(extra):
            return [RESULT, *[self.event_of_size(SYSTEM_HEALTH_FRAME_BYTES)] * 3,
                    self.event_of_size(last + extra), VERDICT]
        self.peer.frames = frames(0)
        self.assertEqual((await self.read(5.0))["result"], "42")
        await self.assertClosed()
        self.reset()
        self.peer.frames = frames(1)
        with self.assertRaises(HomeAssistantApiError):
            await self.read(5.0)
        await self.assertClosed()


class Stalls(Harness):
    """A Core that goes quiet: every wait is bounded by ``seconds`` plus the one grace."""

    def make_peer(self):
        return QuietPeer()

    async def stalled(self, stage):
        self.peer.stage = stage
        started = time.monotonic()
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 3)
        self.assertLess(time.monotonic() - started, 1.2)
        await self.assertClosed()
        self.assertEqual(self.peer.received, [])
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_TIMEOUT.value)
        self.assertTrue(self.telemetry.timeout_occurred)

    async def test_a_silent_greeting_times_out_inside_the_bound(self):
        await self.stalled("greeting")

    async def test_a_silent_auth_ok_times_out_inside_the_bound_and_sends_no_command(self):
        await self.stalled("auth_ok")

    async def test_a_slow_auth_ok_still_gets_the_full_deadline_for_the_verdict(self):
        # The grace is real: 0.5 s of auth against ``seconds`` 0.4 still completes (limit 0.8 s).
        self.peer.delay = 0.5
        self.assertEqual((await self.read(0.4))["result"], "42")

    async def test_a_connection_dropped_before_any_reply_is_unavailable_and_never_retried(self):
        self.peer.stage = "drop"
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual(self.peer.connections, 1)


if __name__ == "__main__":
    unittest.main()
