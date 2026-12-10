"""HAMCP-641 R3 (Codex r2): the exact-image lane counts native saves at the transport boundary.

``lovelace_updated`` events miss a save Core rejects (``config_not_found`` fires no event), so the lane puts a
recording relay (``CoreRelay`` / ``SaveTap``) between the Engineering container and Core.  These tests run the
relay against disposable loopback sockets with synthetic data: the tap on hand-built RFC 6455 byte streams, and
the whole relay between a real aiohttp client and an in-process fake Core.  The relay under the real Core and
Engineering images is exercised only by the CI exact-image lanes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import struct
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tests", ROOT / "scripts", ROOT / "hass_mcp_engineering_beta"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from support import governed91_evidence as ev  # noqa: E402
from harness_send import harness_url  # noqa: E402

governed = ev.governed
MASK = b"\x01\x02\x03\x04"
UPGRADE = (b"GET /api/websocket HTTP/1.1\r\nHost: 127.0.0.1:1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           b"Sec-WebSocket-Key: c3ludGhldGljLWtleS0wMQ==\r\nSec-WebSocket-Version: 13\r\n"
           b"Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits\r\n\r\n")


def frame(payload, opcode=1, fin=True, masked=True, rsv=0):
    """One client frame as RFC 6455 lays it out."""

    if not isinstance(payload, bytes):
        payload = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
    first = (0x80 if fin else 0) | rsv | opcode
    size = len(payload)
    if size < 126:
        head = bytes([first, (0x80 if masked else 0) | size])
    elif size < 65536:
        head = bytes([first, (0x80 if masked else 0) | 126]) + struct.pack(">H", size)
    else:
        head = bytes([first, (0x80 if masked else 0) | 127]) + struct.pack(">Q", size)
    if not masked:
        return head + payload
    return head + MASK + bytes(b ^ MASK[i % 4] for i, b in enumerate(payload))


def save(url_path, ident=1):
    return {"id": ident, "type": "lovelace/config/save", "url_path": url_path, "config": {"views": []}}


def tap():
    relay = governed.CoreRelay(0, 0)
    return relay, governed.SaveTap(relay)


class SaveTapTests(unittest.TestCase):
    """The byte-stream reader, on hand-built streams."""

    def upgraded(self):
        relay, reader = tap()
        reader.feed(UPGRADE)
        return relay, reader

    def test_control_a_save_frame_is_recorded_per_dashboard(self):
        relay, reader = self.upgraded()
        data = frame({"id": 1, "type": "auth/current_user"}) + frame(save("lane")) + frame(save("energy", 2))
        self.assertEqual(reader.feed(data), data)
        self.assertEqual(relay.commands, ["lane", "energy"])
        self.assertFalse(relay.broken)
        self.assertEqual(relay.websockets, 1)

    def test_the_upgrade_is_forwarded_without_the_compression_extension(self):
        _relay, reader = tap()
        forwarded = reader.feed(UPGRADE)
        self.assertNotIn(b"Sec-WebSocket-Extensions", forwarded)
        self.assertEqual(forwarded, UPGRADE.replace(b"Sec-WebSocket-Extensions: permessage-deflate; "
                                                    b"client_max_window_bits\r\n", b""))

    def test_a_save_is_counted_however_the_stream_is_cut(self):
        for step in (1, 2, 3, 7, 50):
            with self.subTest(step=step):
                relay, reader = tap()
                data = (UPGRADE + frame(save("lane")) + frame(b"x" * 200 + b"{}", opcode=2) * 0
                        + frame(save("lane", 2)))
                out = b"".join(reader.feed(data[i:i + step]) for i in range(0, len(data), step))
                self.assertEqual(out, data.replace(b"Sec-WebSocket-Extensions: permessage-deflate; "
                                                   b"client_max_window_bits\r\n", b""))
                self.assertEqual(relay.commands, ["lane", "lane"])

    def test_a_save_is_recorded_before_its_last_bytes_are_returned_for_forwarding(self):
        relay, reader = self.upgraded()
        data = frame(save("lane"))
        reader.feed(data[:-1])
        self.assertEqual(relay.commands, [])
        returned = reader.feed(data[-1:])
        self.assertEqual((relay.commands, returned), (["lane"], data[-1:]))

    def test_long_frames_use_the_extended_lengths(self):
        relay, reader = self.upgraded()
        big = save("lane")
        big["config"] = {"views": [{"title": "x" * 300}]}
        huge = dict(big, id=2, config={"views": [{"title": "y" * 70000}]})
        reader.feed(frame(big) + frame(huge))
        self.assertEqual(relay.commands, ["lane", "lane"])

    def test_a_fragmented_message_and_interleaved_control_frames_are_reassembled(self):
        relay, reader = self.upgraded()
        text = json.dumps(save("lane")).encode()
        reader.feed(frame(text[:10], opcode=1, fin=False) + frame(b"", opcode=9) + frame(b"", opcode=10)
                    + frame(text[10:20], opcode=0, fin=False) + frame(text[20:], opcode=0, fin=True))
        self.assertEqual((relay.commands, relay.broken), (["lane"], False))

    def test_a_batch_frame_counts_each_save_in_it(self):
        relay, reader = self.upgraded()
        reader.feed(frame([save("lane"), {"id": 2, "type": "ping"}, save("energy", 3)]))
        self.assertEqual(relay.commands, ["lane", "energy"])

    def test_commands_that_are_not_a_save_are_not_counted(self):
        relay, reader = self.upgraded()
        reader.feed(frame({"id": 1, "type": "lovelace/config", "url_path": "lane"})
                    + frame({"id": 2, "type": "lovelace/dashboards/create", "url_path": "lane"})
                    + frame({"id": 3, "type": "lovelace/config/save_other"}) + frame("[1, 2, null]")
                    + frame({"id": 4, "note": "lovelace/config/save"}))
        self.assertEqual((relay.commands, relay.broken), ([], False))

    def test_a_save_without_a_dashboard_is_recorded_as_such(self):
        relay, reader = self.upgraded()
        reader.feed(frame({"id": 1, "type": "lovelace/config/save", "config": {}}))
        self.assertEqual(relay.commands, ["None"])

    def test_a_save_after_ordinary_http_requests_on_the_same_connection_is_found(self):
        relay, reader = tap()
        body = b'{"entity_id": "light.x"}'
        plain = (b"POST /api/services/light/turn_off HTTP/1.1\r\nHost: h\r\nContent-Length: %d\r\n\r\n" % len(body)
                 + body + b"GET /api/states HTTP/1.1\r\nHost: h\r\n\r\n")
        chunked = (b"POST /api/template HTTP/1.1\r\nHost: h\r\nTransfer-Encoding: chunked\r\n\r\n"
                   b"5\r\nhello\r\n3;ext=1\r\nabc\r\n0\r\nTrailer: x\r\n\r\n")
        data = plain + chunked + UPGRADE + frame(save("lane"))
        for step in (len(data), 1, 5):
            relay.commands.clear()
            relay.broken = False
            reader.__init__(relay)
            out = b"".join(reader.feed(data[i:i + step]) for i in range(0, len(data), step))
            with self.subTest(step=step):
                self.assertEqual((relay.commands, relay.broken), (["lane"], False))
                self.assertEqual(out, data.replace(b"Sec-WebSocket-Extensions: permessage-deflate; "
                                                   b"client_max_window_bits\r\n", b""))

    def test_a_body_that_looks_like_an_upgrade_or_a_frame_is_not_read_as_one(self):
        relay, reader = tap()
        body = UPGRADE + frame(save("lane"))
        reader.feed(b"POST /api/template HTTP/1.1\r\nHost: h\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        self.assertEqual((relay.commands, relay.broken, relay.websockets), ([], False, 0))

    def test_a_stream_the_tap_cannot_read_marks_the_relay_broken_and_is_still_forwarded(self):
        cases = {
            "binary frame": UPGRADE + frame(b"\x00\x01", opcode=2),
            "unmasked frame": UPGRADE + frame(save("lane"), masked=False),
            "compressed frame": UPGRADE + frame(save("lane"), rsv=0x40),
            "reserved opcode": UPGRADE + frame(b"{}", opcode=3),
            "not json": UPGRADE + frame(b"{not json"),
            "not utf-8": UPGRADE + frame(b"\xff\xfe"),
            "continuation without a start": UPGRADE + frame(b"{}", opcode=0),
            "new text inside a fragmented text": UPGRADE + frame(b'{"a"', fin=False) + frame(b"{}"),
            "upgrade to another protocol": b"GET /x HTTP/1.1\r\nHost: h\r\nUpgrade: h2c\r\n\r\n",
            "websocket upgrade on another route": b"GET /api/other HTTP/1.1\r\nUpgrade: websocket\r\n\r\n",
            "bad content length": b"POST /x HTTP/1.1\r\nContent-Length: nope\r\n\r\n",
            "not http": b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03" + b"\r\n\r\n",
            "bad chunk size": b"POST /x HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n",
            "oversized head": b"GET /x HTTP/1.1\r\nX: " + b"a" * (governed.MAX_HEAD + 10),
        }
        for name, data in cases.items():
            with self.subTest(name):
                relay, reader = tap()
                self.assertEqual(reader.feed(data).replace(b"Sec-WebSocket-Extensions: permessage-deflate; "
                                                           b"client_max_window_bits\r\n", b""),
                                 data.replace(b"Sec-WebSocket-Extensions: permessage-deflate; "
                                              b"client_max_window_bits\r\n", b""))
                self.assertTrue(relay.broken)
                self.assertEqual(relay.command_counts(0, "lane"),
                                 {"native_save_commands": None, "native_save_commands_any": None,
                                  "save_relay_live": False})

    def test_an_unstarted_relay_is_not_live_and_reports_no_counts(self):
        relay = governed.CoreRelay(0, 0)
        self.assertFalse(relay.active)
        self.assertIsNone(relay.command_counts(0, "lane")["native_save_commands"])

    def test_counts_cover_only_the_window_since_the_mark(self):
        relay = governed.CoreRelay(0, 0)
        relay.server = type("Serving", (), {"is_serving": staticmethod(lambda: True)})()
        relay.commands.extend(["lane", "energy"])
        mark = relay.mark_commands()
        relay.commands.extend(["lane", "lane", "energy"])
        self.assertEqual(relay.command_counts(mark, "lane"),
                         {"native_save_commands": 2, "native_save_commands_any": 3, "save_relay_live": True})
        self.assertEqual(relay.command_counts(0, "lane")["native_save_commands_any"], 5)


class LaneWiringTests(unittest.TestCase):
    """Engineering must reach Core only through the relay; the lane's own sockets must not."""

    def test_engineering_ha_url_names_the_relay_and_never_core(self):
        lines = governed.engineering_env("synthetic-token", "/mcp").splitlines()
        env = dict(line.split("=", 1) for line in lines)
        self.assertEqual(env["HA_URL"], f"http://127.0.0.1:{governed.RELAY_PORT}")
        self.assertNotEqual(governed.RELAY_PORT, governed.CORE_PORT)
        self.assertNotIn(str(governed.CORE_PORT), env["HA_URL"])
        self.assertEqual((env["HA_TOKEN"], env["SUPERVISOR_TOKEN"]), ("synthetic-token", "synthetic-token"))
        self.assertTrue(env["UPSTREAM_DASHBOARD_MCP_URL"].endswith("/mcp"))

    def test_the_relay_is_started_for_the_lane_and_reaches_core_on_its_port(self):
        import inspect
        source = inspect.getsource(governed.run_lane)
        self.assertIn("CoreRelay(RELAY_PORT, CORE_PORT)", source)
        self.assertIn("relay=relay", source)
        self.assertIn("lane.relay", inspect.getsource(governed.run_stage))


class RecordingWriter:
    """An upstream stream writer that notes what the relay had recorded when each write reached it."""

    def __init__(self, relay, upstream_reader=None):
        self.relay, self.upstream_reader, self.writes = relay, upstream_reader, []

    def write(self, data):
        self.writes.append((bytes(data), list(self.relay.commands)))

    async def drain(self):
        return None

    def can_write_eof(self):
        return True

    def write_eof(self):
        if self.upstream_reader is not None:
            self.upstream_reader.feed_eof()

    def close(self):
        return None


class RelayOrderingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_save_is_recorded_before_its_bytes_reach_core(self):
        relay = governed.CoreRelay(0, 1)
        upstream_reader, client_reader = asyncio.StreamReader(), asyncio.StreamReader()
        upstream = RecordingWriter(relay, upstream_reader)
        client_reader.feed_data(UPGRADE + frame(save("lane")))
        client_reader.feed_eof()

        async def connect(host, port):
            return upstream_reader, upstream

        with unittest.mock.patch.object(governed.asyncio, "open_connection", connect):
            await relay.serve(client_reader, RecordingWriter(relay))
        carrying = [snapshot for data, snapshot in upstream.writes if b"\x81" in data]
        self.assertTrue(carrying, "the save frame never reached the upstream writer")
        self.assertTrue(all(snapshot == ["lane"] for snapshot in carrying), upstream.writes)
        self.assertFalse(relay.failed)


class FakeCore:
    """Disposable Core: an HTTP route and ``/api/websocket`` that answers commands like Core would.

    A ``lovelace/config/save`` for ``missing`` is REJECTED (``config_not_found``, no event); for ``drop`` the
    socket is closed with no reply; any other dashboard is accepted.
    """

    def __init__(self):
        self.received, self.headers, self.posts = [], [], []

    async def __aenter__(self):
        from aiohttp import web
        app = web.Application()
        app.router.add_get("/api/websocket", self.websocket)
        app.router.add_get("/api/config", self.config)
        app.router.add_post("/api/template", self.template)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        await self.runner.cleanup()

    async def config(self, request):
        from aiohttp import web
        return web.json_response({"version": "synthetic"})

    async def template(self, request):
        from aiohttp import web
        self.posts.append(await request.read())
        return web.Response(text="rendered")

    async def websocket(self, request):
        from aiohttp import web
        self.headers.append(request.headers.get("Sec-WebSocket-Extensions"))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        async for message in ws:
            try:
                command = json.loads(message.data)
            except (TypeError, ValueError):
                continue
            self.received.append(command)
            if command.get("type") == "auth":
                await ws.send_json({"type": "auth_ok"})
                continue
            url_path = command.get("url_path")
            if command.get("type") == "lovelace/config/save" and url_path == "drop":
                await ws.close()
                break
            if command.get("type") == "lovelace/config/save" and url_path == "missing":
                await ws.send_json({"id": command["id"], "type": "result", "success": False,
                                    "error": {"code": "config_not_found", "message": "Config not found."}})
                continue
            await ws.send_json({"id": command["id"], "type": "result", "success": True, "result": None})
        return ws


class CoreRelayTests(unittest.IsolatedAsyncioTestCase):
    """The whole relay between a real aiohttp client and the fake Core, on loopback sockets."""

    async def asyncSetUp(self):
        import aiohttp
        self.core = await FakeCore().__aenter__()
        self.relay = await governed.CoreRelay(0, self.core.port).__aenter__()
        self.client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        self.sockets = []

    async def asyncTearDown(self):
        for ws in self.sockets:
            await ws.close()
        await self.client.close()
        await self.relay.__aexit__()
        await self.core.__aexit__()

    def url(self, path, scheme="http"):
        return harness_url(f"{scheme}://127.0.0.1:{self.relay.listen_port}", path)

    async def session(self):
        ws = await self.client.ws_connect(self.url("/api/websocket", "ws"))
        self.sockets.append(ws)
        self.assertEqual((await ws.receive_json())["type"], "auth_required")
        await ws.send_json({"type": "auth", "access_token": "synthetic-token"})
        self.assertEqual((await ws.receive_json())["type"], "auth_ok")
        return ws

    async def send(self, ws, command):
        await ws.send_json(command)
        return await ws.receive_json()

    async def test_control_an_accepted_save_is_forwarded_answered_and_counted(self):
        ws = await self.session()
        reply = await self.send(ws, save("lane"))
        self.assertEqual((reply["success"], reply["id"]), (True, 1))
        self.assertEqual([c["url_path"] for c in self.core.received if c["type"].endswith("/save")], ["lane"])
        self.assertEqual(self.relay.command_counts(0, "lane"),
                         {"native_save_commands": 1, "native_save_commands_any": 1, "save_relay_live": True})
        self.assertEqual(self.core.headers, [None], "the compression extension must not reach Core")

    async def test_a_save_core_rejects_is_still_counted(self):
        ws = await self.session()
        reply = await self.send(ws, save("missing"))
        self.assertEqual((reply["success"], reply["error"]["code"]), (False, "config_not_found"))
        self.assertEqual(self.relay.command_counts(0, "missing")["native_save_commands"], 1)

    async def test_a_save_whose_reply_never_comes_and_whose_socket_closes_is_still_counted(self):
        ws = await self.session()
        await ws.send_json(save("drop"))
        self.assertTrue((await ws.receive()).type in (aiohttp_closed_types()))
        self.assertEqual(self.relay.command_counts(0, "drop")["native_save_commands"], 1)

    async def test_a_save_is_counted_when_the_client_closes_without_waiting_for_core(self):
        ws = await self.session()
        await ws.send_json(save("lane"))
        await ws.close()
        await asyncio.sleep(0.2)
        self.assertEqual(self.relay.command_counts(0, "lane")["native_save_commands"], 1)

    async def test_http_requests_pass_through_unchanged_and_are_not_counted(self):
        async with self.client.get(self.url("/api/config")) as response:
            self.assertEqual((response.status, await response.json()), (200, {"version": "synthetic"}))
        async with self.client.post(self.url("/api/template"), data=b"{{ 1 }}") as response:
            self.assertEqual((response.status, await response.text()), (200, "rendered"))
        self.assertEqual(self.core.posts, [b"{{ 1 }}"])
        # one pooled keep-alive connection serves a websocket upgrade next: still read as frames
        ws = await self.session()
        await self.send(ws, save("lane"))
        self.assertEqual(self.relay.command_counts(0, "lane")["native_save_commands"], 1)
        self.assertEqual(self.relay.command_counts(0, "lane")["save_relay_live"], True)

    async def test_commands_sent_straight_to_core_are_not_counted(self):
        # the lane's own sockets (seed, readback, event feed) never cross the relay
        import aiohttp
        async with aiohttp.ClientSession() as client:
            ws = await client.ws_connect(harness_url(f"ws://127.0.0.1:{self.core.port}", "/api/websocket"))
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": "synthetic-token"})
            await ws.receive_json()
            await ws.send_json(save("lane"))
            await ws.receive_json()
            await ws.close()
        self.assertEqual(self.relay.command_counts(0, "lane")["native_save_commands_any"], 0)

    async def test_two_concurrent_connections_are_each_read(self):
        first, second = await self.session(), await self.session()
        await first.send_json(save("lane", 1))
        await second.send_json(save("energy", 2))
        await first.receive_json()
        await second.receive_json()
        self.assertEqual(sorted(self.relay.commands), ["energy", "lane"])

    async def test_a_relay_that_stops_serving_is_not_live_and_counts_nothing(self):
        ws = await self.session()
        await self.send(ws, save("lane"))
        self.assertTrue(self.relay.active)
        self.relay.server.close()
        self.assertFalse(self.relay.active)
        self.assertEqual(self.relay.command_counts(0, "lane"),
                         {"native_save_commands": None, "native_save_commands_any": None,
                          "save_relay_live": False})

    async def test_a_stream_the_relay_cannot_read_makes_it_not_live_while_traffic_still_flows(self):
        import aiohttp
        ws = await self.session()
        await ws.send_bytes(b"\x00\x01")
        await asyncio.sleep(0.2)
        self.assertTrue(self.relay.broken)
        self.assertFalse(self.relay.active)
        self.assertIsNone(self.relay.command_counts(0, "lane")["native_save_commands"])
        self.assertIsNotNone(aiohttp)

    async def test_a_fault_in_the_tap_fails_the_relay_at_once_and_cuts_the_connection(self):
        ws = await self.session()
        original = governed.SaveTap.feed

        def broken_feed(tap_self, data):
            raise RuntimeError("synthetic tap fault")

        governed.SaveTap.feed = broken_feed
        try:
            await ws.send_json(save("lane"))
            message = await ws.receive()
        finally:
            governed.SaveTap.feed = original
        self.assertIn(message.type, aiohttp_closed_types())
        self.assertTrue(self.relay.failed)
        self.assertFalse(self.relay.active)
        self.assertEqual(self.relay.command_counts(0, "lane"),
                         {"native_save_commands": None, "native_save_commands_any": None,
                          "save_relay_live": False})

    async def test_a_core_that_is_down_closes_the_client_and_does_not_break_the_relay(self):
        await self.core.__aexit__()
        try:
            with self.assertRaises(Exception):
                async with self.client.get(self.url("/api/config")) as response:
                    await response.read()
        finally:
            self.core = await FakeCore().__aenter__()
        self.assertFalse(self.relay.failed)


def aiohttp_closed_types():
    import aiohttp
    return (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR)


if __name__ == "__main__":
    unittest.main()
