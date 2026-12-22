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
    DISPATCH_AUTHORITY_LOST, HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, HomeAssistantApiError, HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests.test_hamcp591_system_health_transport import TOKEN, Peer  # noqa: E402
from tests.support.virtual_clock import VirtualClock  # noqa: E402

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
    greeting_delay = 0.0

    async def handler(self, request):
        self.connections += 1
        if self.stage == "drop":
            request.transport.abort()
            return web.Response(status=500)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        try:
            if self.stage != "greeting":
                await asyncio.sleep(self.greeting_delay)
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
        self.clock = VirtualClock(asyncio.get_running_loop())
        self.addAsyncCleanup(self.restore_clock)  # cleanups run after asyncTearDown's server cleanup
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

    async def restore_clock(self):
        self.clock.restore()

    def now(self):
        return self.clock.time()

    def assertElapsed(self, started, expected, msg=None):
        # Virtual readings (``tests/support/virtual_clock.py``): the bound arithmetic itself,
        # not a wall-clock budget. The delta only absorbs float rounding of the large readings.
        self.assertAlmostEqual(self.now() - started, expected, delta=1e-6, msg=msg)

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

    async def test_warnings_before_the_result_are_read_and_dropped(self):
        # Core awaits its template preflight, which may log WARNING events, before the result.
        self.peer.frames = [WARNING, WARNING, RESULT, WARNING, VERDICT]
        self.assertEqual(await self.read(), {"result": "42", "listeners": LISTENERS})
        await self.assertClosed()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE])

    async def test_an_event_before_the_result_that_is_not_a_warning_is_refused_but_still_released(self):
        # The command was accepted after all: the result follows, so the subscription is released.
        cases = {"error level": ERROR, "a verdict": VERDICT, "other id": {**WARNING, "id": 2},
                 "extra key": {**WARNING, "extra": 1}}
        for name, event in cases.items():
            with self.subTest(name):
                self.reset()
                await self.assertRefused([event, RESULT, VERDICT], unsubscribed=True)

    async def test_a_flood_of_warnings_before_the_result_is_cut_at_the_frame_cap(self):
        await self.assertRefused([*([WARNING] * (PROPOSED["frame_cap"] * 4)), RESULT], unsubscribed=False)

    async def test_an_empty_template_is_read_like_any_other(self):
        self.assertEqual(await self.client.read_template_render("", seconds=1.0),
                         {"result": "42", "listeners": LISTENERS})
        await self.assertClosed()
        self.assertEqual(self.peer.received, [{**COMMAND, "template": ""}, UNSUBSCRIBE])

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
            "not a result": {**RESULT, "type": "event"},
        }
        for name, frame in cases.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.closed_by_client.clear()
                self.peer.received.clear()
                await self.assertRefused([frame, VERDICT], unsubscribed=False)
        # Core said ``success`` for our id: it registered the subscription, whatever else
        # the frame carries, so the refusal still releases it (Codex r1 R683-02).
        accepted = {
            "success without result": {"id": 1, "type": "result", "success": True},
            "success with error": {**RESULT, "error": {"code": "x"}},
        }
        for name, frame in accepted.items():
            with self.subTest(name):
                self.reset()
                await self.assertRefused([frame, VERDICT], unsubscribed=True)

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
        for template in (None, 1, b"x"):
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
                with self.assertRaises(HomeAssistantUnavailableError) as lost:
                    await self.read()
                self.assertIs(getattr(lost.exception, DISPATCH_AUTHORITY_LOST, False), True)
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
        with self.assertRaises(HomeAssistantUnavailableError) as unreachable:
            await self.read()
        self.assertFalse(hasattr(unreachable.exception, DISPATCH_AUTHORITY_LOST))
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_UNAVAILABLE.value)

    async def test_an_unauthorized_dispatch_records_the_provider_code_and_needs_a_real_authorizer(self):
        with self.subTest("authorizer says no"):
            self.telemetry.core_dispatch_authorizer = lambda: False
            with self.assertRaises(HomeAssistantUnavailableError) as lost:
                await self.read()
            self.assertIs(getattr(lost.exception, DISPATCH_AUTHORITY_LOST, False), True)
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
        started = self.now()
        with self.assertRaises(HomeAssistantTimeoutError):
            await self.read(0.5)
        # The deadline is ``seconds``; the unsubscribe and the close take no time on a Core that
        # answers them, so the read ends at the deadline itself.
        self.assertElapsed(started, 0.5)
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
                waited = 0.4 if name == "hang" else 0.0
                self.reset()
                started = self.now()
                with self.unsubscribe_behaviour(behaviour):
                    value = await self.read(0.4)
                self.assertEqual(value, {"result": "42", "listeners": LISTENERS})
                # A hung unsubscribe is cut at the grace (0.4 s), well inside the outer bound;
                # a failed one costs nothing.
                self.assertElapsed(started, waited)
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
        started = self.now()
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 3)
        # Each receive is bounded by ``seconds`` + grace (0.8 s), inside the outer 1.2 s.
        self.assertElapsed(started, 0.4 + 0.4)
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

    async def test_a_slow_auth_shortens_the_commands_timeout_to_what_the_bound_leaves(self):
        # seconds 0.4, grace 0.4: the outer bound is 1.2 s, each receive 0.8 s. A greeting and an auth_ok
        # held back 0.5 s each leave 0.2 s, so the command asks Core for no more; an ordinary
        # auth (above) still asks for the full 0.4.
        self.peer.greeting_delay = self.peer.delay = 0.5
        self.assertEqual((await self.read(0.4))["result"], "42")
        asked = self.peer.received[0]["timeout"]
        self.assertAlmostEqual(asked, 1.2 - 0.5 - 0.5, delta=1e-6)
        self.assertEqual({**self.peer.received[0], "timeout": 0.4}, {**COMMAND, "timeout": 0.4})

    async def test_a_slow_auth_leaves_the_cleanup_inside_the_outer_bound_plus_one_grace(self):
        # seconds 1.0, grace 1.0: the outer bound is 3.0 s. A greeting and an auth_ok held back 1.3 s
        # each leave 0.4 s; Core then goes silent. The command's deadline is clipped to the bound,
        # so the late-result read ends at 3.0 + 1.0 s, not at (now + seconds) + 1.0 s, about 4.6 s.
        self.peer.greeting_delay = self.peer.delay = 1.3
        self.peer.frames = []
        started = self.now()
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(1.0), 8)
        self.assertElapsed(started, 3.0 + 1.0)
        self.assertEqual(len(self.peer.received), 1)

    async def test_a_bound_already_spent_after_auth_sends_no_command(self):
        # Only the bound recorded at the start can end this read: the outer timeout is held back, so
        # an auth_ok that arrives after it must not be followed by a command (it would carry no time).
        real = asyncio.timeout
        self.peer.greeting_delay = self.peer.delay = 0.7  # seconds 0.4: the bound is 1.2 s
        with mock.patch.object(asyncio, "timeout", lambda delay: real(None if delay is None else delay + 5)):
            with self.assertRaises(HomeAssistantTimeoutError):
                await asyncio.wait_for(self.read(0.4), 8)
        self.assertEqual(self.peer.received, [])
        await self.assertClosed()

    async def test_a_connection_dropped_before_any_reply_is_unavailable_and_never_retried(self):
        self.peer.stage = "drop"
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual(self.peer.connections, 1)


class CorePeer(Peer):
    """Core's ``render_template`` lifecycle (2026.12.0 ``websocket_api``, as read).

    The command handler runs as its own task: it awaits the template preflight
    (``preflight`` seconds, with ``warnings`` WARNING events on the way), THEN registers
    subscription 1 whether or not the socket is still open, then sends the result and the
    verdict if it can. ``unsubscribe_events`` removes a registered subscription (its removal
    callback runs); the close removes only those registered by then. ``refuse`` ends the
    preflight with a failed result and registers nothing.
    """

    preflight = 0.0
    warnings = 0
    refuse = False
    greeting_delay = 0.0  # held back before the greeting, and again before ``auth_ok``
    delivery = 0.0  # between the command's arrival and the start of its preflight

    def __init__(self):
        super().__init__()
        self.subscribed = False
        self.registrations = 0
        self.removals = 0

    def remove(self):
        if self.subscribed:
            self.subscribed = False
            self.removals += 1
            return True
        return False

    async def render(self, socket):
        await asyncio.sleep(self.delivery)
        step = self.preflight / (self.warnings + 1)
        for _ in range(self.warnings):
            await asyncio.sleep(step)
            if not socket.closed:
                await socket.send_json(WARNING)
        await asyncio.sleep(step)
        if self.refuse:
            if not socket.closed:
                await socket.send_json(REFUSED)
            return
        self.subscribed = True
        self.registrations += 1
        if not socket.closed:
            await socket.send_json(RESULT)
            await socket.send_json(VERDICT)

    async def handler(self, request):
        self.connections += 1
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        tasks = []
        try:
            await asyncio.sleep(self.greeting_delay)
            await socket.send_str(GREETING)
            await socket.receive_json()
            self.authenticated = True
            await asyncio.sleep(self.greeting_delay)
            await socket.send_json({"type": "auth_ok", "ha_version": "2026.11.3"})
            while True:
                message = await socket.receive()
                if message.type == web.WSMsgType.TEXT:
                    data = json.loads(message.data)
                    self.received.append(data)
                    if data["type"] == "render_template":
                        tasks.append(asyncio.ensure_future(self.render(socket)))
                    elif data["type"] == "unsubscribe_events":
                        ok = data["subscription"] == 1 and self.remove()
                        await socket.send_json(
                            {"id": data["id"], "type": "result", "success": True, "result": None} if ok else
                            {"id": data["id"], "type": "result", "success": False,
                             "error": {"code": "not_found"}})
                    continue
                if message.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSING, web.WSMsgType.CLOSED):
                    self.closed_by_client.set()
                break
            self.remove()  # the connection's close removes what is registered by now
            await asyncio.gather(*tasks, return_exceptions=True)  # a handler task outlives it
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await socket.close()
            self.done.set()
        return socket


class Lifecycle(Harness):
    """The exact Core ordering: nothing stays registered after a bounded read (Codex r1 R683-02)."""

    def make_peer(self):
        return CorePeer()

    async def settled(self):
        await self.assertClosed()
        self.assertFalse(self.peer.subscribed, "a subscription is still registered after the close")
        self.assertEqual(self.peer.registrations, self.peer.removals)

    async def test_a_slow_preflight_with_warnings_is_read_and_released(self):
        self.peer.preflight, self.peer.warnings = 0.3, 3
        self.assertEqual(await self.read(1.0), {"result": "42", "listeners": LISTENERS})
        await self.settled()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE])
        self.assertEqual(self.peer.registrations, 1)

    async def test_a_preflight_that_ends_after_the_deadline_still_has_its_subscription_released(self):
        # seconds 0.4: no result by 0.4 is a timeout, but Core registers at 0.6, inside the grace.
        self.peer.preflight, self.peer.warnings = 0.6, 2
        with self.assertRaises(HomeAssistantTimeoutError):
            await self.read(0.4)
        await self.settled()
        self.assertEqual(self.peer.registrations, 1)
        self.assertEqual(self.peer.received, [{**COMMAND, "timeout": 0.4}, {**UNSUBSCRIBE}])

    async def test_a_cancelled_read_during_setup_still_has_its_subscription_released(self):
        self.peer.preflight, self.peer.warnings = 0.4, 1
        task = asyncio.ensure_future(self.read(5.0))
        while not self.peer.received:
            await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.settled()
        self.assertEqual(self.peer.registrations, 1)

    async def test_a_refused_setup_registers_nothing_and_sends_no_unsubscribe(self):
        self.peer.preflight, self.peer.warnings, self.peer.refuse = 0.2, 2, True
        with self.assertRaises(HomeAssistantApiError):
            await self.read(1.0)
        await self.settled()
        self.assertEqual((self.peer.registrations, self.peer.received), (0, [COMMAND]))

    async def test_a_command_that_reached_core_before_its_write_stalled_is_released(self):
        # The write stalls AFTER the command was delivered, so the command counts as sent. Core's
        # preflight ends (1.4 s) after the outer bound (1.2 s) but inside the late-result grace.
        self.peer.preflight = 1.4
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            result = await original(connection, data, *args, **kwargs)
            if type(data) is dict and data.get("type") == "render_template":
                await asyncio.sleep(30)
            return result
        with mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json), \
                self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 5)
        await self.settled()
        self.assertEqual(self.peer.registrations, 1)
        self.assertEqual(self.peer.received, [{**COMMAND, "timeout": 0.4}, UNSUBSCRIBE])

    async def test_a_stalled_unsubscribe_write_does_not_turn_the_verdict_into_a_timeout(self):
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            if type(data) is dict and data.get("type") == "unsubscribe_events":
                await asyncio.sleep(30)
            return await original(connection, data, *args, **kwargs)
        with mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json):
            started = self.now()
            self.assertEqual(await asyncio.wait_for(self.read(0.4), 5), {"result": "42", "listeners": LISTENERS})
        # the unsubscribe waits one grace (0.4 s), then the close ends the subscription
        self.assertElapsed(started, 0.4)
        await self.assertClosed()

    async def test_a_preflight_that_outlasts_every_bound_is_still_a_bounded_timeout(self):
        # Not releasable by any read (documented residual risk); the call must still end.
        self.peer.preflight = 5.0
        started = self.now()
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 4)
        # The deadline, then the late-result read for one grace; nothing is registered to release.
        self.assertElapsed(started, 0.4 + 0.4)
        self.peer.preflight = 0.0


class LatePeer(CorePeer):
    """Core answers the command only after the read's own deadline, with ``late`` frames
    (a dict is sent as JSON, a str as raw text) and registers nothing."""

    late = ()
    gap = 0.0

    async def render(self, socket):
        await asyncio.sleep(self.preflight)
        for frame in self.late:
            if socket.closed:
                return
            await (socket.send_str(frame) if type(frame) is str else socket.send_json(frame))
            await asyncio.sleep(self.gap)


class LateFrames(Harness):
    """What the late-result read (``settle``) accepts as Core accepting the command."""

    def make_peer(self):
        peer = LatePeer()
        peer.preflight = 0.6  # past seconds 0.4, inside the grace
        return peer

    async def timed_out(self, *late):
        self.peer.late = late
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 5)
        self.ended = self.now()
        await self.assertClosed()
        return self.peer.received

    async def test_a_late_accepting_result_is_released(self):
        self.assertEqual(await self.timed_out(RESULT), [{**COMMAND, "timeout": 0.4}, UNSUBSCRIBE])

    async def test_a_late_refusal_is_not_released(self):
        self.assertEqual(await self.timed_out(REFUSED), [{**COMMAND, "timeout": 0.4}])

    async def test_a_late_result_for_another_command_is_not_released(self):
        self.assertEqual(await self.timed_out({**RESULT, "id": 7}), [{**COMMAND, "timeout": 0.4}])

    async def test_a_late_result_with_a_boolean_id_is_not_released(self):
        self.assertEqual(await self.timed_out({**RESULT, "id": True}), [{**COMMAND, "timeout": 0.4}])

    async def test_a_late_warning_is_skipped_and_the_result_after_it_is_released(self):
        self.assertEqual(await self.timed_out(WARNING, RESULT), [{**COMMAND, "timeout": 0.4}, UNSUBSCRIBE])

    async def test_a_late_non_warning_event_ends_the_read_without_a_release(self):
        self.assertEqual(await self.timed_out(VERDICT, RESULT), [{**COMMAND, "timeout": 0.4}])

    async def test_a_late_frame_that_cannot_be_read_ends_the_read_as_the_timeout(self):
        self.assertEqual(await self.timed_out("not json", RESULT), [{**COMMAND, "timeout": 0.4}])

    async def test_a_stream_of_late_warnings_is_read_for_one_grace_only(self):
        self.peer.gap = 0.05
        started = self.now()
        await self.timed_out(*[WARNING] * 30)
        # seconds 0.4 + one late-result grace 0.4, under the outer bound (1.2 s) that would end a
        # read left open; 30 warnings alone span 1.5 s.
        self.assertAlmostEqual(self.ended - started, 0.4 + 0.4, delta=1e-6)


class PreResultWarnings(Harness):
    """Only a bare WARNING is skipped before the result (Codex r1 R683-02)."""

    async def test_a_warning_shaped_event_that_carries_a_verdict_is_not_skipped(self):
        carrying = {"id": 1, "type": "event", "event": {
            "level": "WARNING", "error": "synthetic warning", "result": "1", "listeners": LISTENERS}}
        self.peer.frames = [carrying, RESULT, VERDICT]
        with self.assertRaises(HomeAssistantApiError):
            await self.read(1.0)
        await self.assertClosed()


class Deadlines(Harness):
    """The one outer bound over every step (Codex r1 R683-03): reads, writes and the sum of them."""

    def make_peer(self):
        return QuietPeer()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.peer.frames = []  # Core answers nothing: any frame would come from no command

    def stalled_write(self, kind):
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            if type(data) is dict and data.get("type") == kind:
                await asyncio.sleep(30)  # aiohttp's send has no timeout of its own
            return await original(connection, data, *args, **kwargs)
        return mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json)

    async def test_a_stalled_auth_write_ends_at_the_outer_bound(self):
        started = self.now()
        with self.stalled_write("auth"), self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 3)
        # seconds + 2 * grace (1.2 s); the close then takes no time.
        self.assertElapsed(started, 0.4 + 2 * 0.4)
        self.assertEqual(self.peer.received, [])
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_TIMEOUT.value)
        self.assertTrue(self.telemetry.timeout_occurred)

    async def test_a_stalled_command_write_ends_at_the_outer_bound(self):
        started = self.now()
        with self.stalled_write("render_template"), self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.4), 4)
        # The outer bound (1.2 s), then the late-result read for one grace past it.
        self.assertElapsed(started, 0.4 + 2 * 0.4 + 0.4)
        self.assertEqual(self.peer.received, [])
        self.assertEqual(self.telemetry.error_code, ErrorCode.HA_TIMEOUT.value)

    async def test_phases_that_each_fit_their_receive_bound_but_not_the_sum_time_out(self):
        # seconds 1.0: each receive may take 2.0 s, the whole read 3.0 s. 1.75 s + 1.75 s passes
        # every receive bound and still must not run past the whole.
        self.peer.greeting_delay = self.peer.delay = 1.75
        started = self.now()
        with self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(1.0), 6)
        # The outer bound (3.0 s) ends it before the auth_ok at 3.5 s.
        self.assertElapsed(started, 1.0 + 2 * 1.0)
        self.assertEqual(self.peer.received, [])
        self.assertTrue(self.telemetry.timeout_occurred)


class InterruptedRead(Harness):
    """An interrupted read waits out Core's preflight before it closes (Codex r2 R683-02)."""

    def make_peer(self):
        return CorePeer()

    async def cancelled(self, seconds):
        # The elapsed reading runs from the start of the read; the command is sent at once.
        started = self.now()
        task = asyncio.ensure_future(self.read(seconds))
        while not self.peer.received:
            await asyncio.sleep(0.01)
        self.assertLess(self.now() - started, seconds)  # cancelled before the deadline
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        return self.now() - started

    async def test_a_cancel_inside_a_preflight_longer_than_one_grace_still_releases_the_subscription(self):
        # seconds 2.0: the grace is 1.0 s, Core's preflight 1.5 s, inside the command deadline.
        self.peer.preflight, self.peer.warnings = 1.5, 1
        await self.cancelled(2.0)
        await self.settled()
        self.assertEqual((self.peer.registrations, self.peer.removals), (1, 1))
        self.assertEqual(self.peer.received, [{**COMMAND, "timeout": 2.0}, UNSUBSCRIBE])

    async def test_an_unexpected_frame_inside_a_long_preflight_still_releases_the_subscription(self):
        # An exit that is not a cancel (here a verdict frame before the result) waits the same way.
        self.peer.preflight = 1.5

        async def render(socket):
            await socket.send_json(VERDICT)
            await CorePeer.render(self.peer, socket)
        self.peer.render = render
        with self.assertRaises(HomeAssistantApiError):
            await self.read(2.0)
        await self.settled()
        self.assertEqual((self.peer.registrations, self.peer.removals), (1, 1))

    async def test_a_core_that_never_answers_is_waited_for_until_the_command_deadline_and_one_grace(self):
        # Silent Core, seconds 0.6 (grace 0.6): the close comes at deadline + grace, not before,
        # and nothing registered is left to release.
        self.peer.preflight = 30.0
        elapsed = await self.cancelled(0.6)
        self.assertAlmostEqual(elapsed, 0.6 + 0.6, delta=1e-6)

    async def settled(self):
        await self.assertClosed()
        self.assertFalse(self.peer.subscribed, "a subscription is still registered after the close")
        self.assertEqual(self.peer.registrations, self.peer.removals)


class ClientBounds(Harness):
    """The library bounds behind the outer timeouts (HAMCP-784)."""

    async def test_the_client_timeouts_are_the_deadline_and_one_grace(self):
        # Another bound covers each of these in every stall case, so only the values themselves
        # can show that a layer was widened.
        # The grace is the deadline up to 1.0 s and then stays 1.0 s, so one case on each side.
        for seconds, bound, grace in ((0.3, 0.6, 0.3), (2.0, 3.0, 1.0)):
            with self.subTest(seconds=seconds), \
                    mock.patch.object(aiohttp, "ClientTimeout", wraps=aiohttp.ClientTimeout) as total, \
                    mock.patch.object(aiohttp, "ClientWSTimeout", wraps=aiohttp.ClientWSTimeout) as ws:
                await self.read(seconds)
                total.assert_called_once_with(total=bound)
                ws.assert_called_once_with(ws_receive=bound, ws_close=grace)


class InterruptedAfterSlowAuth(Harness):
    """An early exit with the outer bound still armed (Codex r3 R683-02).

    Codex's case: seconds 3.0, grace 1.0, so the outer bound is 5.0 s. A greeting and an ``auth_ok``
    held back 1.75 s each end the auth at 3.5 s, so the command asks Core for the 1.5 s the bound
    leaves. It reaches the preflight 0.3 s later, which lasts 1.35 s, so Core registers at about
    5.15 s: after the outer bound, inside the command's deadline plus the grace. The read is
    interrupted at 3.5 s, before the outer bound fires, so only the cleanup's own bounds may end
    the late-result read.
    """

    def make_peer(self):
        peer = CorePeer()
        peer.greeting_delay, peer.delivery, peer.preflight = 1.75, 0.3, 1.35
        return peer

    async def settled(self):
        await self.assertClosed()
        self.assertFalse(self.peer.subscribed, "a subscription is still registered after the close")
        self.assertEqual((self.peer.registrations, self.peer.removals), (1, 1))
        asked = self.peer.received[0]["timeout"]
        self.assertAlmostEqual(asked, 5.0 - 2 * 1.75, delta=1e-6)
        self.assertEqual(self.peer.received, [{**COMMAND, "timeout": asked}, UNSUBSCRIBE])

    async def test_a_cancel_before_the_outer_bound_still_waits_for_the_registration_then_releases_it(self):
        started = self.now()
        task = asyncio.ensure_future(self.read(3.0))
        while not self.peer.received:
            await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        # The read ends when Core registers (auth 3.5 + delivery 0.3 + preflight 1.35 = 5.15 s),
        # past the outer bound (5.0 s) and inside deadline + grace (6.0 s).
        self.assertElapsed(started, 2 * 1.75 + 0.3 + 1.35)
        await self.settled()

    async def test_an_unexpected_frame_before_the_outer_bound_still_waits_for_the_registration(self):
        async def render(socket):
            await asyncio.sleep(self.peer.delivery)
            await socket.send_json(VERDICT)  # a verdict before the result: refused at once
            await CorePeer.render(self.peer, socket)
        self.peer.render = render
        started = self.now()
        with self.assertRaises(HomeAssistantApiError):
            await self.read(3.0)
        # The verdict comes at 3.8 s; Core then registers after another delivery and the
        # preflight (5.45 s), past the outer bound and inside deadline + grace (6.0 s).
        self.assertElapsed(started, 2 * 1.75 + 0.3 + 0.3 + 1.35)
        await self.settled()

    async def test_an_unsubscribe_still_in_flight_when_the_outer_bound_would_fire_is_not_cut(self):
        # Core accepted the command (the result is read) and the verdict never comes. The read is
        # cancelled at 4.7 s; the unsubscribe write is slow (0.5 s), so the outer bound (5.0 s) would
        # fire inside it. The unsubscribe must still reach Core before the close.
        async def render(socket):
            self.peer.subscribed = True
            self.peer.registrations += 1
            await socket.send_json(RESULT)
        self.peer.render = render
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            if type(data) is dict and data.get("type") == "unsubscribe_events":
                await asyncio.sleep(0.5)
            return await original(connection, data, *args, **kwargs)
        with mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json):
            task = asyncio.ensure_future(self.read(3.0))
            while not self.peer.received:
                await asyncio.sleep(0.01)
            await asyncio.sleep(1.2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await self.settled()


class CloseBounds(Harness):
    """The whole close, its frame write included, is bounded (Codex r2 R683-03)."""

    def stalled_close(self):
        original = aiohttp.http_websocket.WebSocketWriter.close  # the client's writer masks

        async def close(writer, *args, **kwargs):
            if writer.use_mask:
                await asyncio.sleep(30)
            return await original(writer, *args, **kwargs)
        return mock.patch.object(aiohttp.http_websocket.WebSocketWriter, "close", close)

    async def test_a_stalled_close_write_after_the_verdict_does_not_hold_the_read(self):
        started = self.now()
        with self.stalled_close():
            value = await asyncio.wait_for(self.read(0.3), 4)
        self.assertEqual(value["result"], "42")
        # The verdict at once, then the close cut at its grace (0.3 s).
        self.assertElapsed(started, 0.3)

    async def test_a_stalled_close_write_after_the_outer_bound_ends_as_the_timeout(self):
        # The command is delivered, then its write never returns: the outer bound (0.9 s) fires,
        # and the cleanup after it (late-result read, close) is what must still be bounded.
        self.peer.frames = []
        original = aiohttp.ClientWebSocketResponse.send_json

        async def send_json(connection, data, *args, **kwargs):
            result = await original(connection, data, *args, **kwargs)
            if type(data) is dict and data.get("type") == "render_template":
                await asyncio.sleep(30)
            return result
        started = self.now()
        with mock.patch.object(aiohttp.ClientWebSocketResponse, "send_json", send_json), \
                self.stalled_close(), self.assertRaises(HomeAssistantTimeoutError):
            await asyncio.wait_for(self.read(0.3), 5)
        # The outer bound (0.9 s), the late-result read for one grace, the close cut at its grace.
        self.assertElapsed(started, 0.9 + 0.3 + 0.3)


class PublicTool(unittest.IsolatedAsyncioTestCase):
    """The public ``render_template`` over the real client and a loopback Core."""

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
        self.telemetry, self.token = begin_request("synthetic-hamcp646-public")
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.telemetry.core_dispatch_authorizer = lambda: True

    async def asyncTearDown(self):
        end_request(self.token)
        await self.runner.cleanup()

    async def render(self, template="{{ 1 + 1 }}", text="2"):
        with mock.patch.object(compatibility, "rest", new=mock.AsyncMock(return_value=text)), \
                mock.patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.client):
            raw = await compatibility.render_template(template)
        return json.loads(raw), raw

    async def test_a_lost_dispatch_authority_refuses_whatever_the_rest_read_returned(self):
        # Checks, in order: before the connection, after auth_ok, after the close (Codex r1 R683-01).
        for allowed in (0, 1, 2):
            with self.subTest(allowed=allowed):
                calls = []
                self.telemetry.core_dispatch_authorizer = lambda: (calls.append(1) or len(calls) <= allowed)
                self.telemetry.error_code = None
                self.peer.received.clear()
                self.peer.connections = 0
                reply, raw = await self.render()
                self.assertIs(reply["success"], False)
                self.assertNotIn("data", reply)
                self.assertNotIn("listeners", raw)
                self.assertEqual(reply["error_code"], ErrorCode.HA_UNAVAILABLE.value)
                self.assertEqual(self.peer.connections, 0 if allowed == 0 else 1)

    async def read_for(self, seconds):
        original = HomeAssistantWebSocketClient.read_template_render.__get__(self.client)

        async def shorter(template, **_kwargs):
            return await original(template, seconds=seconds)
        self.client.read_template_render = shorter

    async def test_a_lost_authority_is_not_hidden_by_a_listener_failure(self):
        # Codex r2 R683-01. Checks, in order: before the connection, after auth_ok, after the close.
        # Revoked at the last one, behind each listener failure: the rest text is not published.
        cases = {
            "api error": ([RESULT, ERROR], 2, 3.0),
            "timeout": ([RESULT], 2, 0.3),
            "unavailable": (None, 1, 3.0),
        }
        for name, (frames, allowed, seconds) in cases.items():
            with self.subTest(name):
                calls = []
                self.telemetry.core_dispatch_authorizer = lambda: (calls.append(1) or len(calls) <= allowed)
                self.telemetry.error_code = None
                await self.read_for(seconds)
                if frames is None:
                    await self.runner.cleanup()
                else:
                    self.peer.frames = frames
                reply, raw = await self.render()
                self.assertIs(reply["success"], False)
                self.assertNotIn("data", reply)
                self.assertNotIn("listeners", raw)
                self.assertNotIn('"result"', raw)
                self.assertEqual(reply["error_code"], ErrorCode.HA_UNAVAILABLE.value)
                self.assertEqual(len(calls), allowed + 1)

    async def test_a_listener_failure_with_authority_kept_still_preserves_the_rest_text(self):
        cases = {
            "api error": ([RESULT, ERROR], 3.0, ErrorCode.HA_API_ERROR),
            "timeout": ([RESULT], 0.3, ErrorCode.HA_TIMEOUT),
        }
        for name, (frames, seconds, code) in cases.items():
            with self.subTest(name):
                self.telemetry.error_code = None
                await self.read_for(seconds)
                self.peer.frames = frames
                reply, _raw = await self.render()
                self.assertIs(reply["data"]["success"], True)
                self.assertEqual(reply["data"]["result"], "2")
                self.assertIsNone(reply["data"]["listeners"])
                self.assertEqual(reply["data"]["listeners_unavailable"], code.value)
                self.assertIsNone(self.telemetry.error_code)


    async def test_an_unreachable_core_keeps_the_rest_text_and_says_why_the_listeners_are_missing(self):
        await self.runner.cleanup()
        reply, _raw = await self.render()
        self.assertIs(reply["data"]["success"], True)
        self.assertEqual(reply["data"]["result"], "2")
        self.assertIsNone(reply["data"]["listeners"])
        self.assertEqual(reply["data"]["listeners_unavailable"], ErrorCode.HA_UNAVAILABLE.value)
        self.assertIsNone(self.telemetry.error_code)

    async def test_an_empty_template_keeps_its_successful_empty_result(self):
        # Core renders "" as "" over REST; the listeners read must not turn that into an error.
        reply, _raw = await self.render("", "")
        self.assertIs(reply["data"]["success"], True)
        self.assertEqual(reply["data"]["result"], "")
        self.assertEqual(reply["data"]["listeners"], LISTENERS)
        self.assertNotIn("listeners_unavailable", reply["data"])
        self.assertEqual(self.peer.received[0]["template"], "")


if __name__ == "__main__":
    unittest.main()
