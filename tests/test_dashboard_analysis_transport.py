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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))
from ha_mcp_engineering.clients.dashboard_analysis import CollectionBudget, DashboardAnalysisClient
from ha_mcp_engineering.dashboard_analysis import contracts as c
from ha_mcp_engineering.dashboard_analysis.provider import project_inventory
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
                    payload.update(getattr(self, "registry_override", {}))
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

    async def test_version_drift_after_login_prevents_registry_command(self):
        self.auth['ha_version'] = '2026.9.5'
        async with self.client.collection("2026.9.4", self.authorize, self.budget) as peer:
            with self.assertRaises(c.AnalysisError) as error:
                await peer.read("registry")
        self.assertEqual(error.exception.reason, "authority_drift")
        self.assertEqual(self.calls, ["websocket", "auth"])

    async def test_a_registry_answer_that_is_not_the_answer_is_refused(self):
        async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
            self.assertEqual(await peer.read("registry"), self.registry)
        for name, override in (
            ("other id", {"id": 2}),
            ("other type", {"type": "event"}),
            ("error beside a result", {"error": {"code": "unknown_error"}}),
        ):
            with self.subTest(name):
                self.registry_override = override
                async with self.client.collection("2026.9.4", self.authorize, CollectionBudget()) as peer:
                    with self.assertRaises(c.AnalysisError) as error:
                        await peer.read("registry")
                self.assertEqual(error.exception.reason, "malformed_response")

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
        with self.assertRaises(c.AnalysisError) as error:
            budget.charge(1)
        self.assertEqual(error.exception.reason, "response_limit")
        # A used-up budget stays used up, also while there is time left.
        with self.assertRaises(c.AnalysisError) as error:
            budget.remaining()
        self.assertEqual(error.exception.reason, "response_limit")
        now[0] = 40
        with self.assertRaises(c.AnalysisError) as error:
            budget.remaining()
        self.assertEqual(error.exception.reason, "timeout")

    def test_the_deadline_alone_ends_the_budget(self):
        now = [0]
        budget = CollectionBudget(clock=lambda: now[0])
        self.assertEqual(budget.remaining(), min(c.READ_SECONDS, c.COLLECTION_SECONDS))
        now[0] = c.COLLECTION_SECONDS
        with self.assertRaises(c.AnalysisError) as error:
            budget.remaining()
        self.assertEqual(error.exception.reason, "timeout")


if __name__ == '__main__':
    unittest.main()
