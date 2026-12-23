"""Disposable loopback native peers and pre-decode limits; no household access."""

import asyncio
import json
import math
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import web
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.clients.dashboard_analysis import CollectionBudget, DashboardAnalysisClient
from ha_mcp_engineering.dashboard_analysis import contracts as c
from ha_mcp_engineering.dashboard_analysis.provider import project_inventory
from ha_mcp_engineering.request_context import begin_request, end_request
from support import loop_turns
from support.inventory_rows import registry_row, state_row
from ha_mcp_engineering.clients import dashboard_analysis as client_module


class DeadlineRecorder:
    """Stand-in for the client module's ``asyncio`` that captures deadlines.

    Production deadlines stay at their real, large values. A test expires the
    captured context deterministically with ``reschedule`` once the peer has
    confirmed receipt, so host load cannot expire it early or late.
    """

    def __init__(self):
        self.timeouts, self.timeouts_at = [], []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def timeout(self, delay):
        context = asyncio.timeout(delay)
        self.timeouts.append((delay, context))
        return context

    def timeout_at(self, when):
        context = asyncio.timeout_at(when)
        self.timeouts_at.append((when, context))
        return context


class FrozenMonotonic:
    """Client-module ``time`` stand-in with a fixed monotonic reading.

    The reading is integer-valued (rounded up, so real deadlines stay at least
    as far away), which keeps whole-second deadline arithmetic exact: a
    fractional reading made ``(now + 10) - now`` 9.999999999999993 (HAMCP-219).
    """

    def __init__(self):
        self.now = float(math.ceil(time.monotonic()))

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return self.now


class FrozenMonotonicArithmeticTests(unittest.TestCase):
    def test_whole_second_deadline_arithmetic_is_exact(self):
        # A fractional reading near a binade edge rounds (now + 10) - now.
        reading = 1020.123456789
        self.assertNotEqual((reading + c.READ_SECONDS) - reading, c.READ_SECONDS)
        with patch.object(time, 'monotonic', return_value=reading):
            clock = FrozenMonotonic()
        self.assertGreaterEqual(clock.now, reading)
        self.assertEqual(clock.now, math.floor(clock.now))
        self.assertEqual((clock.now + c.READ_SECONDS) - clock.now, c.READ_SECONDS)


class NativeTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.states_raw = b'[{"entity_id":"sensor.test","state":"unavailable"}]'
        self.status = 200
        self.encoding = "identity"
        self.delay = 0
        self.websocket_status = 200
        self.registry = [{"entity_id": "sensor.test", "disabled_by": None}]
        self.registry_error = False
        self.registry_error_code = "unauthorized"
        self.greeting = {"type": "auth_required", "ha_version": "2026.9.4"}
        self.auth = {"type": "auth_ok", "ha_version": "2026.9.4"}
        self.authorized = True
        self.authority_checks = 0
        app = web.Application()
        app.router.add_get('/api/states', self.states)
        app.router.add_get('/api/websocket', self.websocket)
        app.router.add_get('/forbidden', self.forbidden)
        if hasattr(self, "add_routes"):
            self.add_routes(app)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.client = DashboardAnalysisClient(SimpleNamespace(
            api_url=f'http://127.0.0.1:{port}/api', websocket_url=f'http://127.0.0.1:{port}/api/websocket',
            ha_token='synthetic-offline-token', ha_timeout_seconds=2))
        self.budget = CollectionBudget()

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def states(self, request):
        self.calls.append("states")
        gate = getattr(self, "states_gate", None)
        if gate is not None:
            self.states_entered.set()
            await gate.wait()
        await asyncio.sleep(self.delay)
        return web.Response(body=self.states_raw, status=self.status,
                            headers={"Content-Encoding": self.encoding, "Location": "/forbidden"})

    async def websocket(self, request):
        self.calls.append("websocket")
        if self.websocket_status != 200:
            return web.Response(status=self.websocket_status,
                                headers={"Location": "/forbidden"})
        ws = web.WebSocketResponse(compress=False)
        await ws.prepare(request)
        await ws.send_json(self.greeting)
        async for msg in ws:
            if msg.type.name != "TEXT":
                break
            incoming = json.loads(msg.data)
            if incoming.get("type") == "auth":
                self.calls.append("auth")
                await ws.send_json(self.auth)
            else:
                self.calls.append(incoming)
                if self.registry_error:
                    await ws.send_json({"id": incoming["id"], "type": "result", "success": False,
                                        "error": {"code": self.registry_error_code, "message": "synthetic-secret"}})
                else:
                    payload = {"id": incoming["id"], "type": "result", "success": True,
                               "result": self.registry}
                    raw = json.dumps(payload)
                    size = getattr(self, "registry_wire_bytes", len(raw))
                    await ws.send_str(raw + " " * max(0, size - len(raw)))
        return ws

    async def forbidden(self, request):
        self.calls.append("forbidden_redirect")
        return web.Response(status=403)

    def authorize(self):
        self.authority_checks += 1
        if not self.authorized:
            raise c.AnalysisError("authority_unavailable")

    async def test_exact_two_reads_and_closed_command_shape(self):
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            states = await peer.read("states")
            registry = await peer.read("registry")
        self.assertEqual(states[0]["state"], "unavailable")
        self.assertEqual(registry, self.registry)
        self.assertEqual(self.calls, ["states", "websocket", "auth", {"id": 1, "type": "config/entity_registry/list"}])
        self.assertTrue(peer.session.closed)
        self.assertTrue(peer.websocket.closed)
        self.assertEqual(self.budget.requests, 2)
        self.assertGreaterEqual(self.authority_checks, 5)

    async def test_full_inventory_rows_read_through_both_sources(self):
        # HAMCP-307: full Core-shaped rows at the entry bound, through the real
        # client paths; the whole-document parse refused about 2,600.
        self.registry = [registry_row(i) for i in range(c.INVENTORY_ENTRIES)]
        self.states_raw = json.dumps([state_row(i) for i in range(c.INVENTORY_ENTRIES)]).encode()
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            states = await peer.read("states")
            registry = await peer.read("registry")
        self.assertEqual(states[0], {"entity_id": "sensor.synthetic_00000", "state": "on"})
        self.assertEqual(registry[7], {"entity_id": "sensor.synthetic_00007", "disabled_by": "user"})
        for kind, value in (("states", states), ("registry", registry)):
            projected = project_inventory(kind, value)
            self.assertTrue(projected.complete)
            self.assertEqual(len(projected.records), c.INVENTORY_ENTRIES)

    async def test_retired_authority_after_greeting_prevents_authentication_message(self):
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            original = peer.receive
            async def retire(*args, **kwargs):
                value = await original(*args, **kwargs)
                self.authorized = False
                return value
            peer.receive = retire
            with self.assertRaises(c.AnalysisError):
                await peer.read("registry")
        self.assertEqual(self.calls, ["websocket"])
        self.assertEqual(self.budget.auth_requests, 0)
        self.assertEqual(self.budget.auth_frames, 1)

    async def test_unknown_repeated_and_unavailable_authority_never_dispatch(self):
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError):
                await peer.read("services")
            self.authorized = False
            with self.assertRaises(c.AnalysisError):
                await peer.read("states")
            self.authorized = True
            with self.assertRaises(c.AnalysisError):
                await peer.read("states")
        self.assertEqual(self.calls, [])

    async def test_oversize_http_refuses_before_decode(self):
        self.states_raw = b' ' * 1025
        with (patch.object(c, 'INVENTORY_BYTES', 1024), patch.object(c, 'parse') as parser,
              patch.object(c, 'parse_inventory') as inventory_parser):
            async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
                with self.assertRaises(c.AnalysisError) as error:
                    await peer.read("states")
        self.assertEqual(error.exception.reason, "response_limit")
        parser.assert_not_called()
        inventory_parser.assert_not_called()
        self.assertEqual(self.calls, ["states"])

    async def test_oversize_auth_refuses_before_decode(self):
        self.greeting['extra'] = 'x' * 1025
        with patch.object(c, 'AUTH_BYTES', 1024), patch.object(c, 'parse') as parser:
            async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
                with self.assertRaises(c.AnalysisError):
                    await peer.read("registry")
        parser.assert_not_called()
        self.assertEqual(self.calls, ["websocket"])

    async def test_oversize_registry_frame_never_reaches_registry_json_decode(self):
        self.registry_wire_bytes = 1026
        original, original_inventory, decoded_sizes = c.parse, c.parse_inventory, []
        def parser(raw, **kwargs):
            decoded_sizes.append(len(raw))
            return original(raw, **kwargs)
        def inventory_parser(raw, *args, **kwargs):
            decoded_sizes.append(len(raw))
            return original_inventory(raw, *args, **kwargs)
        with (patch.object(c, "INVENTORY_BYTES", 1024), patch.object(c, "parse", parser),
              patch.object(c, "parse_inventory", inventory_parser)):
            async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
                with self.assertRaises(c.AnalysisError):
                    await peer.read("registry")
        self.assertEqual(len(decoded_sizes), 2)  # greeting and auth_ok only
        self.assertTrue(all(size < 1024 for size in decoded_sizes))
        self.assertEqual(self.calls[-1], {"id": 1, "type": "config/entity_registry/list"})

    async def test_access_denial_not_partial_or_reflected(self):
        self.registry_error = True
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError) as error:
                await peer.read("registry")
        self.assertEqual(error.exception.reason, "access_denied")
        self.assertNotIn("synthetic-secret", str(error.exception))

    async def test_http_access_denial(self):
        for status in (401, 403):
            self.status = status
            async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                with self.assertRaises(c.AnalysisError) as error:
                    await peer.read("states")
            self.assertEqual(error.exception.reason, "access_denied")

    async def test_websocket_upgrade_access_denial_aborts(self):
        for status in (401, 403):
            self.websocket_status = status
            before = len(self.calls)
            async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                with self.assertRaises(c.AnalysisError) as error:
                    await peer.read("registry")
            self.assertEqual(error.exception.reason, "access_denied")
            self.assertFalse(error.exception.retryable)
            self.assertEqual(self.calls[before:], ["websocket"])
            self.assertTrue(peer.session.closed)

    async def test_websocket_redirect_is_never_followed(self):
        for status in (301, 302, 303, 307, 308):
            self.websocket_status = status
            before = len(self.calls)
            async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                with self.assertRaises(c.AnalysisError) as error:
                    await peer.read("registry")
            self.assertEqual(error.exception.reason, "source_unavailable")
            self.assertEqual(self.calls[before:], ["websocket"])
            self.assertTrue(peer.session.closed)

    async def test_unclassified_rejection_is_not_claimed_access_denial(self):
        self.registry_error = True
        self.registry_error_code = 'synthetic-unknown-rejection'
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError) as error:
                await peer.read("registry")
        self.assertEqual(error.exception.reason, "source_rejected")
        self.assertFalse(error.exception.retryable)
        self.assertNotIn(self.registry_error_code, str(error.exception))

    async def test_redirect_and_error_have_one_attempt(self):
        for status in (302, 503):
            self.status = status
            before = len(self.calls)
            async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                with self.assertRaises(c.AnalysisError):
                    await peer.read("states")
            self.assertEqual(len(self.calls), before + 1)

    async def test_compression_is_refused(self):
        self.encoding = "gzip"
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError) as error:
                await peer.read("states")
        self.assertEqual(error.exception.reason, "malformed_response")

    async def test_duplicate_and_nonfinite_wire_values_refuse(self):
        for raw in (b'[{"entity_id":"sensor.test","entity_id":"sensor.other"}]', b'[NaN]'):
            self.states_raw = raw
            async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                with self.assertRaises(c.AnalysisError):
                    await peer.read("states")

    async def test_version_drift_prevents_registry_command(self):
        self.greeting['ha_version'] = '2026.9.5'
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError) as error:
                await peer.read("registry")
        self.assertEqual(error.exception.reason, "authority_drift")
        self.assertEqual(self.calls, ["websocket"])

    async def test_deadline_no_retry_and_closes(self):
        # Production computes the real per-read deadline; the peer holds the
        # request and the captured asyncio.timeout is expired only after the
        # peer has received it (HAMCP-208/219). A frozen budget clock makes
        # the expected delay exact.
        self.client = DashboardAnalysisClient(SimpleNamespace(
            api_url=self.client._api_url, websocket_url=self.client._ws_url,
            ha_token='synthetic-offline-token', ha_timeout_seconds=60))
        self.assertEqual(self.client._read_timeout, c.READ_SECONDS)
        self.budget = CollectionBudget(clock=lambda: 0.0)
        self.states_gate, self.states_entered = asyncio.Event(), asyncio.Event()
        recorder = DeadlineRecorder()
        peer = None

        async def read_states():
            nonlocal peer
            async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
                await peer.read("states")

        with patch.object(client_module, "asyncio", recorder):
            task = asyncio.create_task(read_states())
            try:
                async with asyncio.timeout(10):
                    await self.states_entered.wait()
                self.assertEqual(len(recorder.timeouts), 1)
                self.assertFalse(task.done())
                recorder.timeouts[0][1].reschedule(asyncio.get_running_loop().time())
                with self.assertRaises(c.AnalysisError) as error:
                    async with asyncio.timeout(10):
                        await task
            finally:
                self.states_gate.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual([delay for delay, _ in recorder.timeouts],
                         [min(self.budget.remaining(), self.client._read_timeout)])
        self.assertEqual(recorder.timeouts[0][0], c.READ_SECONDS)
        self.assertEqual(error.exception.reason, "timeout")
        self.assertEqual(self.calls, ["states"])
        self.assertEqual(self.budget.requests, 1)
        self.assertTrue(peer.session.closed)

    async def test_authority_change_before_return_refuses(self):
        original = self.authorize
        def retire():
            if self.authority_checks == 1:
                self.authorized = False
            original()
        async with self.client.collection("2026.9.4", retire, self.budget) as peer:
            with self.assertRaises(c.AnalysisError):
                await peer.read("states")
        self.assertEqual(self.calls, ["states"])

    async def test_maximum_native_path_responsiveness(self):
        await self._maximum_native_path()

    async def _maximum_native_path(self):
        # HAMCP-784: structure, not wall clock or thread CPU. The 16 MiB
        # inventory decode and projection run in contracts.worker threads:
        # OffLoop records each worker function and the thread that ran it, and
        # the exact counts kill a worker call replaced by a direct call. The
        # guard sees ``time.sleep`` on the loop thread only; the HAMCP-208 and
        # HAMCP-219 400 ms stall probes still reject this body.
        raw = c.canonical([{'entity_id': f'sensor.sample{i}', 'state': 'unknown'}
                           for i in range(c.INVENTORY_ENTRIES)])
        self.states_raw = raw + b' ' * (c.INVENTORY_BYTES - len(raw))
        with loop_turns.SleepGuard() as guard, loop_turns.OffLoop(c) as off:
            async with self.client.collection('2026.9.4', self.authorize, CollectionBudget()) as peer:
                decoded = await peer.read('states')
                projection = await c.worker(project_inventory, 'states', decoded)
        self.assertEqual(guard.calls, [], 'time.sleep ran on the event-loop thread')
        self.assertEqual(off.on_loop(), [], 'a worker function ran on the event-loop thread')
        self.assertEqual(dict(off.calls), {'parse_inventory': 1, 'project_inventory': 1})
        self.assertEqual(len(projection.records), c.INVENTORY_ENTRIES)
        self.assertTrue(projection.complete)

class BudgetTests(unittest.TestCase):
    def test_aggregate_bytes_and_collection_deadline(self):
        now = [0]
        budget = CollectionBudget(clock=lambda: now[0])
        budget.charge(c.TOTAL_BYTES)
        with self.assertRaises(c.AnalysisError):
            budget.charge(1)
        now[0] = 40
        with self.assertRaises(c.AnalysisError):
            budget.remaining()


class SdkValidations:
    """Record each message the locked SDK validates: its size and thread (HAMCP-784)."""

    def __enter__(self):
        import threading
        from mcp.client import streamable_http
        self.sizes, self.threads = [], set()
        original = streamable_http.JSONRPCMessage.model_validate_json

        def validate(data, *args, **kwargs):
            self.sizes.append(len(data))
            self.threads.add(threading.get_ident())
            return original(data, *args, **kwargs)

        self._patch = patch.object(streamable_http.JSONRPCMessage, 'model_validate_json', validate)
        self._patch.start()
        return self

    def __exit__(self, *exc):
        self._patch.stop()
        return False


class UpstreamTransportTests(unittest.IsolatedAsyncioTestCase):
    """Real locked SDK against one disposable MCP-shaped loopback peer."""

    async def asyncSetUp(self):
        import threading
        from ha_mcp_engineering.clients.mcp import McpDashboardTransport
        self.owner = threading.get_ident()
        self.calls, self.authority_threads, self.validator_threads = [], [], []
        self.arguments = {'url_path': 'synthetic', 'list_only': False,
                          'force_reload': True, 'include_screenshot': False}
        self.available = True
        self.reject = None
        self.mode = 'json'
        self.call_raw = None
        self.init_padding = ''
        self.catalog_count = 1
        self.catalog_padding = ''
        self.catalog_pages = 0
        self.repeat_cursor = False
        self.failure_at, self.failure_status = None, 200
        self.drop_at = None
        self.delay_at, self.delay = None, 0
        self.release_delay = None
        self.hold_delete, self.released_in_delete = None, False
        self.entered = asyncio.Event()
        self.retire_after_call = False
        app = web.Application()
        app.router.add_route('*', '/mcp', self.handle)
        app.router.add_route('*', '/forbidden', self.forbidden)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.transport = McpDashboardTransport(f'http://127.0.0.1:{port}/mcp',
                                               timeout_seconds=2, client_version='synthetic')
        self.budget = CollectionBudget()

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def forbidden(self, request):
        self.calls.append('forbidden')
        return web.Response(status=403)

    async def handle(self, request):
        if request.method != 'POST':
            self.calls.append(request.method)
            if request.method == 'DELETE' and self.hold_delete is not None:
                # HAMCP-568: deliver the held reply while the client's
                # teardown waits on its session DELETE.
                self.release_delay.set()
                self.released_in_delete = True
                await self.hold_delete.wait()
            return web.Response(status=204 if request.method == 'DELETE' else 405)
        message = await request.json()
        method = message['method']
        self.calls.append(method)
        if method == self.drop_at:
            request.transport.close()
            return web.Response()
        if self.delay_at == method:
            self.entered.set()
            if self.release_delay is None:
                await asyncio.sleep(self.delay)
            else:
                await self.release_delay.wait()
        if method == self.failure_at:
            return web.Response(status=self.failure_status, text='synthetic-private-error',
                                headers={'Location': '/forbidden'})
        if method == 'notifications/initialized':
            return web.Response(status=202)
        if method == 'initialize':
            value = {'protocolVersion': '2025-03-26', 'capabilities': {'tools': {}},
                     'serverInfo': {'name': 'synthetic-ha-mcp', 'version': '0.0.0'},
                     'instructions': self.init_padding}
        elif method == 'tools/list':
            value = {'tools': [{'name': 'ha_config_get_dashboard' if i == 0 else f'synthetic_{i}',
                                'description': self.catalog_padding,
                                'inputSchema': {'type': 'object', 'properties': {}}}
                               for i in range(self.catalog_count)]}
            if self.repeat_cursor:
                value['nextCursor'] = 'synthetic-repeat'
            if self.calls.count('tools/list') < self.catalog_pages:
                value['nextCursor'] = str(self.calls.count('tools/list'))
        elif method == 'tools/call':
            self.assertEqual(message['params'], {'name': 'ha_config_get_dashboard', 'arguments': self.arguments})
            value = {'content': [{'type': 'text', 'text': '{}'}], 'isError': False}
            if self.retire_after_call:
                self.available = False
        else:
            self.fail('Unexpected upstream method')
        raw = self.call_raw if method == 'tools/call' and self.call_raw is not None else c.canonical({
            'jsonrpc': '2.0', 'id': message['id'], 'result': value})
        headers = {'mcp-session-id': 'synthetic-analysis-session'}
        if method == 'tools/call' and self.mode != 'json':
            body = (b'id: synthetic-resume\ndata:\n\n' if self.mode == 'incomplete_sse'
                    else b'event: message\ndata: ' + raw + b'\n\n')
            return web.Response(body=body, content_type='text/event-stream', headers=headers)
        return web.Response(body=raw, content_type='application/json', headers=headers)

    def authorize(self):
        import threading
        self.authority_threads.append(threading.get_ident())
        if not self.available:
            raise c.AnalysisError('authority_unavailable')

    def validate(self, handshake):
        import threading
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.validator_threads.append(threading.get_ident())
        self.assertEqual(handshake.protocol_version, '2025-03-26')
        if self.reject:
            raise DashboardTransportError(self.reject, retryable=False)

    async def call(self, arguments=None):
        return await self.transport.execute_analysis_read(
            self.arguments if arguments is None else arguments,
            self.validate, authorize=self.authorize, budget=self.budget)

    async def test_upstream_telemetry_balanced_after_exchange_failures(self):
        from datetime import timedelta
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        for mode in ('refusal', 'disconnect', 'malformed', 'admission', 'timeout'):
            with self.subTest(mode=mode):
                telemetry, token = begin_request()
                self.calls.clear()
                self.budget = CollectionBudget()
                self.failure_at = 'tools/call' if mode == 'refusal' else None
                self.failure_status = 403
                self.drop_at = 'tools/call' if mode == 'disconnect' else None
                self.call_raw = b'{' if mode == 'malformed' else None
                self.reject = 'input_schema_mismatch' if mode == 'admission' else None
                self.delay_at, self.delay = ('initialize', 0) if mode == 'timeout' else (None, 0)
                # Every mode keeps a large real deadline, so none can expire
                # by host load. The timeout mode holds initialize at the peer
                # and expires the module's own whole-exchange timeout_at only
                # after the peer has received it (HAMCP-208/219).
                self.transport._timeout = timedelta(seconds=60)
                try:
                    if mode == 'timeout':
                        self.budget = CollectionBudget(clock=lambda: 0.0)
                        self.release_delay = asyncio.Event()
                        self.entered.clear()
                        recorder, clock = DeadlineRecorder(), FrozenMonotonic()
                        with patch.object(client_module, 'asyncio', recorder), \
                                patch.object(client_module, 'time', clock):
                            task = asyncio.create_task(self.call())
                            try:
                                async with asyncio.timeout(10):
                                    await self.entered.wait()
                                self.assertEqual(self.calls, ['initialize'])
                                self.assertEqual(len(recorder.timeouts_at), 1)
                                self.assertFalse(task.done())
                                recorder.timeouts_at[0][1].reschedule(
                                    asyncio.get_running_loop().time())
                                with self.assertRaises(DashboardTransportError) as error:
                                    async with asyncio.timeout(10):
                                        await task
                            finally:
                                self.release_delay.set()
                                if not task.done():
                                    task.cancel()
                                await asyncio.gather(task, return_exceptions=True)
                        self.assertEqual(error.exception.category, 'timeout')
                        self.assertEqual(
                            [when for when, _ in recorder.timeouts_at],
                            [clock.now + min(self.budget.remaining(),
                                             self.transport._timeout.total_seconds())])
                        self.assertEqual(recorder.timeouts_at[0][0] - clock.now, c.READ_SECONDS)
                    else:
                        self.release_delay = None
                        with self.assertRaises((DashboardTransportError, c.AnalysisError)) as error:
                            await self.call()
                        if isinstance(error.exception, DashboardTransportError):
                            self.assertNotEqual(error.exception.category, 'timeout')
                        else:
                            self.assertNotEqual(error.exception.reason, 'timeout')
                    self.assertIn('initialize', self.calls)
                    self.assertEqual(telemetry.upstream_request_count, 1)
                    self.assertEqual(telemetry.upstream_active_requests, 0)
                    self.assertEqual(telemetry.upstream_max_concurrent_requests, 1)
                    self.assertGreater(telemetry.upstream_duration_ms, 0)
                    self.assertGreater(telemetry.upstream_wall_clock_span_ms, 0)
                    self.assertEqual(self.calls.count('tools/call'),
                                     0 if mode in ('admission', 'timeout') else 1)
                    self.assertNotIn('GET', self.calls)
                finally:
                    end_request(token)

    async def test_upstream_telemetry_balanced_after_cancellation(self):
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        # The peer holds the reply until the cancelled call has finished, so
        # the cancel cannot meet the reply (HAMCP-568).
        self.delay_at, self.release_delay = 'tools/list', asyncio.Event()
        task = asyncio.create_task(self.call())
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            self.assertEqual(telemetry.upstream_request_count, 1)
            self.assertEqual(telemetry.upstream_active_requests, 1)
        finally:
            task.cancel()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
            finally:
                self.release_delay.set()
        self.assertEqual(telemetry.upstream_request_count, 1)
        self.assertEqual(telemetry.upstream_active_requests, 0)
        self.assertEqual(telemetry.upstream_max_concurrent_requests, 1)
        self.assertGreater(telemetry.upstream_duration_ms, 0)
        self.assertGreater(telemetry.upstream_wall_clock_span_ms, 0)
        before = list(self.calls), telemetry.upstream_duration_ms
        await asyncio.sleep(.1)
        self.assertEqual(before, (self.calls, telemetry.upstream_duration_ms))
        self.assertNotIn('tools/call', self.calls)

    async def test_upstream_telemetry_zero_before_first_wire_dispatch(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        await self.test_wrong_selector_or_unavailable_authority_zero_wire_requests()
        self.available = True
        self.budget.exhausted = True
        with self.assertRaises(c.AnalysisError):
            await self.call()
        self.budget = CollectionBudget()
        original = c.worker
        async def retire(function, *args, **kwargs):
            result = await original(function, *args, **kwargs)
            self.available = False
            return result
        with patch.object(c, 'worker', retire):
            with self.assertRaises((c.AnalysisError, DashboardTransportError)):
                await self.call()
        self.assertFalse(self.available)  # Reached the pre-dispatch SDK work.
        self.assertEqual(self.calls, [])
        self.assertEqual(self.budget.requests, 0)
        self.assertEqual(telemetry.upstream_request_count, 0)
        self.assertEqual(telemetry.upstream_active_requests, 0)
        self.assertEqual(telemetry.upstream_max_concurrent_requests, 0)
        self.assertEqual(telemetry.upstream_duration_ms, 0)
        self.assertEqual(telemetry.upstream_wall_clock_span_ms, 0)
        self.assertIsNone(telemetry.upstream_span_started)
        self.assertIsNone(telemetry.upstream_span_finished)

    async def test_json_and_sse_success_one_call_no_get_and_owner_thread_admission(self):
        for mode in ('json', 'sse'):
            self.mode = mode
            self.calls.clear()
            self.budget = CollectionBudget()
            result = await self.call()
            self.assertFalse(result.call_result['isError'])
            self.assertEqual(self.calls, ['initialize', 'notifications/initialized', 'tools/list', 'tools/call', 'DELETE'])
            self.assertEqual(self.budget.requests, 5)
            self.assertEqual(set(self.authority_threads), {self.owner})
            self.assertEqual(set(self.validator_threads), {self.owner})
            self.assertGreater(self.budget.bytes, 0)

    async def test_wrong_selector_or_unavailable_authority_zero_wire_requests(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        for arguments in ({'list_only': True, 'include_screenshot': False},
                          dict(self.arguments, force_reload=False),
                          dict(self.arguments, include_screenshot=True),
                          dict(self.arguments, url_path='../synthetic')):
            with self.assertRaises(DashboardTransportError):
                await self.call(arguments)
        self.available = False
        with self.assertRaises(c.AnalysisError):
            await self.call()
        self.assertEqual(self.calls, [])

    async def test_nonboolean_wire_error_flag_refuses_before_sdk_coercion(self):
        for value in (0, 1, "false", None):
            self.budget = CollectionBudget()
            self.call_raw = c.canonical({"jsonrpc": "2.0", "id": 2, "result": {
                "content": [{"type": "text", "text": "{}"}], "isError": value}})
            with self.assertRaises(c.AnalysisError) as error:
                await self.call()
            self.assertEqual(error.exception.reason, "malformed_response")
            self.assertFalse(error.exception.retryable)

    async def test_sdk_debug_logs_withhold_analysis_values_but_preserve_other_contexts(self):
        import logging
        from ha_mcp_engineering.clients.dashboard_analysis import _SDK_LOGGERS
        records = []
        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))
        capture = Capture()
        loggers = [logging.getLogger(name) for name in _SDK_LOGGERS]
        levels = [logger.level for logger in loggers]
        disabled = [logger.disabled for logger in loggers]
        self.arguments["url_path"] = "synthetic-private-path"
        self.transport._url += "?token=synthetic-endpoint-private"
        self.call_raw = c.canonical({"jsonrpc": "2.0", "id": 2, "result": {
            "content": [{"type": "text", "text": "synthetic-payload-private"}], "isError": False}})
        self.delay_at, self.delay = "tools/list", .02
        async def concurrent():
            await self.entered.wait()
            loggers[0].debug("synthetic-ordinary-concurrent-log")
        other = asyncio.create_task(concurrent())
        try:
            for logger in loggers:
                logger.addHandler(capture)
                logger.setLevel(logging.DEBUG)
                # The old transport disables several SDK loggers by default.
                # Exercise the stronger privacy contract even if an embedding
                # application explicitly re-enables DEBUG diagnostics.
                logger.disabled = False
            await self.call()
            await other
            loggers[0].debug("synthetic-ordinary-after-log")
        finally:
            other.cancel()
            await asyncio.gather(other, return_exceptions=True)
            for logger, level, was_disabled in zip(loggers, levels, disabled):
                logger.removeHandler(capture)
                logger.setLevel(level)
                logger.disabled = was_disabled
        joined = "\n".join(records)
        self.assertIn("synthetic-ordinary-concurrent-log", joined)
        self.assertIn("synthetic-ordinary-after-log", joined)
        for private in ("synthetic-private-path", "synthetic-endpoint-private", "synthetic-payload-private"):
            self.assertNotIn(private, joined)

    async def test_admission_refusal_no_repeat_or_dashboard_dispatch(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.reject = 'upstream_attestation_missing'
        with self.assertRaises(DashboardTransportError) as error:
            await self.call()
        self.assertEqual(error.exception.category, self.reject)
        self.assertEqual(self.calls.count('initialize'), 1)
        self.assertEqual(self.calls.count('tools/list'), 1)
        self.assertNotIn('tools/call', self.calls)
        self.assertNotIn('GET', self.calls)

    async def test_oversize_json_and_sse_refuse_before_decoding_on_worker(self):
        import threading
        original = c.parse
        parsed = []
        def observe(raw, **kwargs):
            parsed.append((len(raw), threading.get_ident()))
            return original(raw, **kwargs)
        self.call_raw = b' ' * 1025
        for mode in ('json', 'sse'):
            self.mode = mode
            self.budget = CollectionBudget()
            with patch.object(c, 'DASHBOARD_BYTES', 1024), patch.object(c, 'parse', observe):
                with self.assertRaises(c.AnalysisError) as error:
                    await self.call()
            self.assertEqual(error.exception.reason, 'response_limit')
        self.assertTrue(parsed)
        self.assertTrue(all(size <= 1024 and thread != self.owner for size, thread in parsed))

    async def test_auth_and_aggregate_bounds(self):
        self.init_padding = 'x' * 2048
        with patch.object(c, 'AUTH_BYTES', 1024), self.assertRaises(c.AnalysisError) as error:
            await self.call()
        self.assertEqual(error.exception.reason, 'response_limit')
        self.assertEqual(self.calls, ['initialize'])
        self.init_padding = ''
        self.calls.clear()
        self.budget = CollectionBudget()
        self.budget.bytes = c.TOTAL_BYTES - 10
        with self.assertRaises(c.AnalysisError):
            await self.call()
        self.assertEqual(self.calls, ['initialize'])

    async def test_redirect_auth_and_server_failure_no_retry_or_reflection(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.failure_at = 'tools/call'
        # HAMCP-319 §3.3: a 3xx sets the shared latch; no redirect is followed.
        for status, category in ((302, 'upstream_redirect_refused'), (401, 'authentication_failed'),
                                 (403, 'authentication_failed'), (503, 'upstream_error')):
            self.failure_status = status
            self.calls.clear()
            self.budget = CollectionBudget()
            with self.assertRaises(DashboardTransportError) as error:
                await self.call()
            self.assertEqual(error.exception.category, category)
            self.assertEqual(self.calls.count('tools/call'), 1)
            self.assertNotIn('GET', self.calls)
            self.assertNotIn('forbidden', self.calls)
            self.assertNotIn('synthetic-private-error', str(error.exception))

    async def test_duplicate_keys_nonfinite_and_incomplete_sse_refuse(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        for raw in (b'{"jsonrpc":"2.0","id":2,"id":2,"result":{}}', b'{"x":NaN}'):
            self.call_raw = raw
            self.budget = CollectionBudget()
            with self.assertRaises(c.AnalysisError) as error:
                await self.call()
            self.assertEqual(error.exception.reason, 'malformed_response')
        self.call_raw = None
        self.mode = 'incomplete_sse'
        self.calls.clear()
        self.budget = CollectionBudget()
        with self.assertRaises(DashboardTransportError) as error:
            await self.call()
        self.assertEqual(error.exception.category, 'protocol_error')
        self.assertEqual(self.calls.count('tools/call'), 1)
        self.assertNotIn('GET', self.calls)

    async def test_disconnect_never_repeats_application_call(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.drop_at = 'tools/call'
        with self.assertRaises(DashboardTransportError):
            await self.call()
        self.assertEqual(self.calls.count('tools/call'), 1)
        self.assertEqual(self.calls.count('initialize'), 1)
        self.assertNotIn('GET', self.calls)

    async def test_rpc_rejection_and_identity_contradiction_do_not_reflect(self):
        import io
        import logging
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        secret = 'SYNTHETIC_PRIVATE_RPC_MESSAGE'
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            for message in ({'jsonrpc': '2.0', 'id': 2,
                             'error': {'code': -32603, 'message': secret}},
                            {'jsonrpc': '2.0', 'id': 999, 'result': {'private': secret}}):
                self.call_raw = c.canonical(message)
                self.budget = CollectionBudget()
                with self.assertRaises(DashboardTransportError) as error:
                    await self.call()
                self.assertNotIn(secret, str(error.exception))
                self.assertNotIn(secret, repr(error.exception.evidence_details()))
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)
        self.assertNotIn(secret, stream.getvalue())

    async def test_catalog_descriptor_limit_and_cursor_cycle_prevent_call(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.catalog_count = 501
        with self.assertRaises(DashboardTransportError):
            await self.call()
        self.assertNotIn('tools/call', self.calls)
        self.catalog_count = 1
        self.repeat_cursor = True
        self.calls.clear()
        self.budget = CollectionBudget()
        with self.assertRaises(DashboardTransportError):
            await self.call()
        self.assertEqual(self.calls.count('tools/list'), 2)
        self.assertNotIn('tools/call', self.calls)

    async def test_catalog_page_limit_and_read_deadline(self):
        from datetime import timedelta
        from ha_mcp_engineering.clients.mcp import DashboardTransportError
        self.catalog_pages = 21
        with self.assertRaises(DashboardTransportError):
            await self.call()
        self.assertEqual(self.calls.count('tools/list'), 20)
        self.assertNotIn('tools/call', self.calls)
        self.catalog_pages = 0
        self.calls.clear()
        self.budget = CollectionBudget()
        # The whole-exchange deadline also includes initialization/discovery.
        # Expire its real timeout only after the peer confirms dispatch, so
        # scheduler contention cannot turn this into a pre-dispatch timeout.
        self.transport._timeout = timedelta(seconds=5)
        self.delay_at = 'tools/call'
        self.release_delay = asyncio.Event()
        deadline = None
        original_timeout_at = asyncio.timeout_at

        def capture_deadline(when):
            nonlocal deadline
            context = original_timeout_at(when)
            if asyncio.current_task() is task and deadline is None:
                deadline = context
            return context

        with patch.object(asyncio, 'timeout_at', side_effect=capture_deadline):
            task = asyncio.create_task(self.call())
            try:
                await asyncio.wait_for(self.entered.wait(), 3)
                self.assertEqual(self.calls.count('tools/call'), 1)
                self.assertIsNotNone(deadline)
                deadline.reschedule(asyncio.get_running_loop().time())
                with self.assertRaises(DashboardTransportError) as error:
                    await asyncio.wait_for(task, 3)
                self.assertEqual(error.exception.category, 'timeout')
            finally:
                self.release_delay.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.calls.count('tools/call'), 1)
        self.assertNotIn('GET', self.calls)

    async def test_authority_retirement_after_response_aborts(self):
        self.retire_after_call = True
        with self.assertRaises(c.AnalysisError) as error:
            await self.call()
        self.assertEqual(error.exception.reason, 'authority_unavailable')
        self.assertEqual(self.calls.count('tools/call'), 1)

    async def test_cancelled_discovery_drains_worker_without_later_call(self):
        # The reply stays held until the cancelled call has finished, so the
        # cancel cannot meet the reply (HAMCP-568).
        self.delay_at, self.release_delay = 'tools/list', asyncio.Event()
        task = asyncio.create_task(self.call())
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        finally:
            self.release_delay.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertNotIn('tools/call', self.calls)
        before = list(self.calls)
        await asyncio.sleep(.1)
        self.assertEqual(self.calls, before)

    async def cancel_at_discovery_reply(self):
        """Return what a call cancelled during discovery raises when the held
        tools/list reply reaches the client during its session teardown.

        The peer releases that reply only from inside the client's session
        DELETE and holds the DELETE open, so the reply always meets the closed
        SDK read stream. No timing alignment is involved (HAMCP-568).
        """
        from datetime import timedelta
        # A large real deadline, so no timeout can end the call first.
        self.transport._timeout = timedelta(seconds=60)
        self.delay_at, self.release_delay = 'tools/list', asyncio.Event()
        self.hold_delete = asyncio.Event()
        task = asyncio.create_task(self.call())
        try:
            async with asyncio.timeout(10):
                await self.entered.wait()
            task.cancel()
            try:
                async with asyncio.timeout(10):
                    await task
            except BaseException as error:  # noqa: BLE001 - the outcome is the result
                return error
            return None
        finally:
            self.hold_delete.set()
            self.release_delay.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_cancel_at_discovery_reply_reaches_teardown_window(self):
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        outcome = await self.cancel_at_discovery_reply()
        # The reply was released only inside the held DELETE.
        self.assertEqual(self.calls, ['initialize', 'notifications/initialized',
                                      'tools/list', 'DELETE'])
        self.assertTrue(self.released_in_delete)
        # The caller's cancel stays a cancellation, never internal_error.
        self.assertIsInstance(outcome, asyncio.CancelledError)
        self.assertEqual(telemetry.upstream_request_count, 1)
        self.assertEqual(telemetry.upstream_active_requests, 0)
        self.assertNotIn('tools/call', self.calls)

    async def test_cancel_at_discovery_reply_stays_cancellation(self):
        """HAMCP-568: a caller cancel that meets the reply in the SDK's
        teardown surfaces as the caller's CancelledError, not as an upstream
        internal_error transport failure (class: tests/test_hamcp568_caller_cancel_class.py).
        """
        outcome = await self.cancel_at_discovery_reply()
        self.assertIsInstance(outcome, asyncio.CancelledError)

    async def test_dns_cancellation_does_not_wait_for_worker_loop_shutdown(self):
        import socket
        import threading
        from ha_mcp_engineering.clients.mcp import McpDashboardTransport
        # A large real read deadline, so the exchange cannot time out by host
        # load before it is cancelled (HAMCP-208/219).
        self.transport = McpDashboardTransport('http://synthetic.invalid/mcp',
                                               timeout_seconds=60, client_version='synthetic')
        entered = asyncio.Event()
        release = threading.Event()
        resolver_returned = threading.Event()
        loop = asyncio.get_running_loop()
        def blocked_resolver(*args, **kwargs):
            self.assertIn(args[0], ('synthetic.invalid', b'synthetic.invalid'))
            loop.call_soon_threadsafe(entered.set)
            # No wall-clock bound: DNS stays withheld until the test releases
            # it in its finally block, whatever the host load.
            release.wait()
            resolver_returned.set()
            raise socket.gaierror('synthetic resolver refusal')
        with patch.object(socket, 'getaddrinfo', blocked_resolver):
            task = asyncio.create_task(self.call())
            try:
                async with asyncio.timeout(10):
                    await entered.wait()
                task.cancel()
                # Functional ownership check: cancellation must finish while
                # DNS is still withheld, not wait for a per-call loop shutdown.
                # Waiting for the resolver would hang until the guard fires.
                async with asyncio.timeout(10):
                    await asyncio.wait([task])
                self.assertTrue(task.cancelled())
                self.assertFalse(release.is_set())
                self.assertFalse(resolver_returned.is_set())
                self.assertEqual(self.calls, [])
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        # Hang guard only: the released resolver returns promptly.
        self.assertTrue(await asyncio.to_thread(resolver_returned.wait, 10))

    def at_limit_call(self, request_id, padding=0):
        raw = c.canonical({'jsonrpc': '2.0', 'id': request_id, 'result': {
            'content': [{'type': 'text', 'text': '{}'}], 'isError': False}})
        return raw + b' ' * (c.DASHBOARD_BYTES - len(raw) + padding)

    async def test_maximum_upstream_transport_responsiveness(self):
        await self._maximum_upstream_path()

    async def test_sse_reply_is_decoded_off_the_loop(self):
        # HAMCP-784: the SSE reply takes its own worker calls, one to parse the
        # event and one canonical() for the body handed to the SDK.
        self.mode = 'sse'
        with loop_turns.OffLoop(c) as off:
            result = await self.call()
        self.assertFalse(result.call_result['isError'])
        self.assertEqual(off.on_loop(), [], 'a worker function ran on the event-loop thread')
        self.assertEqual(off.calls['canonical'], 1)
        self.assertEqual(off.calls['parse'], 7)

    async def _maximum_upstream_path(self):
        # HAMCP-784: structure, not wall clock or thread CPU. Decoding and
        # dumping run in contracts.worker threads: OffLoop records each worker
        # function and the thread that ran it, and the exact counts kill a
        # worker call replaced by a direct call. The guard sees ``time.sleep``
        # on the loop thread only; the HAMCP-208 and HAMCP-219 400 ms stall
        # probes still reject this body. Disclosed residual: the locked SDK
        # still validates each response (JSONRPCMessage.model_validate_json)
        # on the loop thread. SdkValidations pins what reaches it, and
        # test_sdk_validates_only_bounded_messages pins the limits.
        self.call_raw = self.at_limit_call(2)
        self.catalog_count = 500
        self.catalog_padding = 'x' * 3500
        with loop_turns.SleepGuard() as guard, loop_turns.OffLoop(c) as off, SdkValidations() as sdk:
            result = await self.call()
        self.assertEqual(guard.calls, [], 'time.sleep ran on the event-loop thread')
        self.assertEqual(off.on_loop(), [], 'a worker function ran on the event-loop thread')
        self.assertEqual(dict(off.calls), {'parse': 7, '_bounded_mcp_read.<locals>.dump_tools': 1,
                                           '_bounded_mcp_read.<locals>.dump_result': 1})
        self.assertFalse(result.call_result['isError'])
        self.assertEqual(len(result.handshake.tools), 500)
        # initialize, one catalog page, the call: the call at exactly the bound.
        self.assertEqual(len(sdk.sizes), 3)
        self.assertEqual(max(sdk.sizes), c.DASHBOARD_BYTES)

    async def test_sdk_validates_only_bounded_messages(self):
        # HAMCP-784 structural pin for the disclosed on-loop SDK validation:
        # each message the SDK validates is at most DASHBOARD_BYTES, and one
        # exchange validates at most MAX_TOOL_CATALOG_PAGES + 2 messages
        # (initialize, every catalog page, the call).
        from ha_mcp_engineering.clients.mcp import DashboardTransportError, MAX_TOOL_CATALOG_PAGES
        self.assertEqual(MAX_TOOL_CATALOG_PAGES, 20)
        self.assertEqual(c.DASHBOARD_BYTES, 2 * 1024 * 1024)
        call_id = MAX_TOOL_CATALOG_PAGES + 1
        with self.subTest(case='at_both_limits'):
            self.calls.clear()
            self.catalog_pages = MAX_TOOL_CATALOG_PAGES
            self.call_raw = self.at_limit_call(call_id)
            self.budget = CollectionBudget()
            with SdkValidations() as sdk:
                result = await self.call()
            self.assertFalse(result.call_result['isError'])
            self.assertEqual(self.calls.count('tools/list'), MAX_TOOL_CATALOG_PAGES)
            self.assertEqual(len(sdk.sizes), MAX_TOOL_CATALOG_PAGES + 2)
            self.assertEqual(max(sdk.sizes), c.DASHBOARD_BYTES)
            self.assertEqual(sdk.threads, {self.owner})
        with self.subTest(case='one_byte_over'):
            self.calls.clear()
            self.call_raw = self.at_limit_call(call_id, padding=1)
            self.budget = CollectionBudget()
            with SdkValidations() as sdk, self.assertRaises(c.AnalysisError) as error:
                await self.call()
            self.assertEqual(error.exception.reason, 'response_limit')
            self.assertEqual(self.calls.count('tools/call'), 1)
            self.assertEqual(len(sdk.sizes), MAX_TOOL_CATALOG_PAGES + 1)
            self.assertLessEqual(max(sdk.sizes), c.DASHBOARD_BYTES)
        with self.subTest(case='one_page_over'):
            self.calls.clear()
            self.catalog_pages = MAX_TOOL_CATALOG_PAGES + 1
            self.call_raw = None
            self.budget = CollectionBudget()
            with SdkValidations() as sdk, self.assertRaises(DashboardTransportError) as caught:
                await self.call()
            # The catalog loop stops first ("invalid_response"); the fence's own
            # page count ("prohibited_argument") is pinned by
            # RequestOperationCountTests, so each layer is killed on its own.
            self.assertEqual(caught.exception.category, 'invalid_response')
            self.assertEqual(self.calls.count('tools/list'), MAX_TOOL_CATALOG_PAGES)
            self.assertNotIn('tools/call', self.calls)
            self.assertEqual(len(sdk.sizes), MAX_TOOL_CATALOG_PAGES + 1)
            self.assertLessEqual(max(sdk.sizes), c.DASHBOARD_BYTES)


class RequestOperationCountTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-784b: the fence's own per-operation count, without the SDK.

    ``_bounded_mcp_read`` stops paging after MAX_TOOL_CATALOG_PAGES, and the
    fence (``_AnalysisMcpHttp._request``) refuses a page past it as well. The
    two guards are layered, so these tests drive the fence directly: each one
    is killed by a mutant on the fence's own bound.
    """

    URL = "http://127.0.0.1:1/mcp"

    async def asyncSetUp(self):
        self.dispatched = []
        test = self

        class Delegate:
            async def handle_async_request(inner, request):
                message = json.loads(request.content)
                test.dispatched.append(message["method"])
                result = ({"tools": []} if message["method"] == "tools/list"
                          else {"content": [], "isError": False})
                return httpx.Response(
                    200, headers={"Content-Type": "application/json"},
                    content=c.canonical({"jsonrpc": "2.0", "id": message["id"], "result": result}),
                )

        self.fence = client_module._AnalysisMcpHttp(
            self.URL, {}, CollectionBudget(), asyncio.current_task(), lambda: None,
            time.monotonic() + 60)
        self.fence.delegate = Delegate()

    def post(self, request_id, method, params):
        return httpx.Request("POST", self.URL, content=c.canonical(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}))

    async def test_fence_refuses_the_page_after_the_catalog_maximum(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError, MAX_TOOL_CATALOG_PAGES

        self.assertEqual(MAX_TOOL_CATALOG_PAGES, 20)
        for request_id in range(MAX_TOOL_CATALOG_PAGES):
            response = await self.fence._request(self.post(request_id, "tools/list", {}))
            self.assertEqual(response.status_code, 200)
        with self.assertRaises(DashboardTransportError) as caught:
            await self.fence._request(self.post(MAX_TOOL_CATALOG_PAGES, "tools/list", {}))
        self.assertEqual(caught.exception.category, "prohibited_argument")
        # The refused page never reaches the delegate.
        self.assertEqual(self.dispatched, ["tools/list"] * MAX_TOOL_CATALOG_PAGES)

    async def test_fence_refuses_a_second_tools_call(self):
        from ha_mcp_engineering.clients.mcp import DashboardTransportError, REQUIRED_DASHBOARD_TOOL

        params = {"name": REQUIRED_DASHBOARD_TOOL, "arguments": {}}
        response = await self.fence._request(self.post(1, "tools/call", params))
        self.assertEqual(response.status_code, 200)
        with self.assertRaises(DashboardTransportError) as caught:
            await self.fence._request(self.post(2, "tools/call", params))
        self.assertEqual(caught.exception.category, "prohibited_argument")
        self.assertEqual(self.dispatched, ["tools/call"])


if __name__ == '__main__':
    unittest.main()
