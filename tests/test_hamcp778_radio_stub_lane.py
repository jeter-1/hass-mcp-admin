"""HAMCP-778: the radio stub lane's offline contract.

The lane runs Core's real ``zwave_js`` and ``zha`` integrations against two
test-only protocol stubs (a zwave-js-server and a ZiGate radio) and calls
``get_system_health`` for ``radio="zwave"`` and ``radio="zigbee"``. These
tests pin, without Docker or a Core:

- the ZiGate framing against an independent copy of zigpy-zigate 0.14.0's
  ``uart.py`` checks (the version zha 2.5.2 pins for Core 2026.12.2);
- each stub's replies over loopback, and its jsonl record;
- the expectations file, the stub hash pins and the lane's stub check;
- the acceptance step's success shape and each refusal.

Every value here is synthetic. The stubs are never a product path.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "scripts"), str(ROOT)]

import core_radio_stub_lane_local as lane  # noqa: E402
import radio_stub_acceptance as acceptance  # noqa: E402
from core_thread_matter_topology_local import Refusal  # noqa: E402
from ha_mcp_engineering.native_reads import radio_health  # noqa: E402
from tests.test_core_thread_matter_topology_local import LeaseRuntime, RadioCore, lane_entry  # noqa: E402
from tests.test_hamcp675_zwave_zigbee_health import zha_device  # noqa: E402

ZWAVE_DIR = ROOT / "tests/fixtures/hamcp778_zwave_js_server_stub"
ZIGATE_DIR = ROOT / "tests/fixtures/hamcp778_zigate_radio_stub"
EXPECTATIONS = ROOT / "docs/evidence/hamcp778/lane/r1-stub-expectations.json"
ZWAVE_ENTRY = "01SYNTHHAMCP778ZWAVE000000A"
ZHA_ENTRY = "01SYNTHHAMCP778ZHA00000000B"
TOKEN = "SYNTHETIC_HAMCP778_TOKEN"
SECRET = "SYNTHETIC_HAMCP778_SECRET"


def load(name: str, directory: Path):
    # No __pycache__ beside the stub: its directory must hold exactly the pinned file.
    spec = importlib.util.spec_from_file_location(name, directory / "stub.py")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


zigate = load("hamcp778_zigate_stub", ZIGATE_DIR)
zwave = load("hamcp778_zwave_stub", ZWAVE_DIR)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# compileall over tests/ (ci.yml, check.ps1) writes an ignored __pycache__
# beside each stub. The lane refuses it there; these tests read only the
# tracked files, as an extracted copy of the pinned commit holds them.
NOT_TRACKED = shutil.ignore_patterns("__pycache__")


def extracted_copy(test: unittest.TestCase, directory: Path) -> Path:
    (ROOT / ".artifacts").mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="hamcp778-", dir=ROOT / ".artifacts")).resolve()
    test.addCleanup(shutil.rmtree, work, True)
    shutil.copytree(directory, work / directory.name, ignore=NOT_TRACKED)
    return work / directory.name


# --- An independent copy of zigpy-zigate 0.14.0 uart.py, never the stub's code. ---

def ref_escape(data: bytes) -> bytes:
    # uart.py:96-103: every byte below 0x10 is sent as 0x02, byte ^ 0x10.
    out = bytearray()
    for b in data:
        out += bytes([0x02, b ^ 0x10]) if b < 0x10 else bytes([b])
    return bytes(out)


def ref_unescape(data: bytes) -> bytes:
    # uart.py:83-94
    out, flip = bytearray(), False
    for b in data:
        if flip:
            flip = False
            out.append(b ^ 0x10)
        elif b == 0x02:
            flip = True
        else:
            out.append(b)
    return bytes(out)


def ref_xor(*parts: bytes) -> int:
    chk = 0
    for part in parts:
        for b in part:
            chk ^= b
    return chk


def host_frame(cmd: int, data: bytes = b"") -> bytes:
    """What zigpy-zigate's UART.send writes (uart.py:36-46)."""
    length = len(data)
    chk = ref_xor(struct.pack("!HH", cmd, length), data)
    return b"\x01" + ref_escape(struct.pack("!HHB%ds" % length, cmd, length, chk, data)) + b"\x03"


def ref_parse(frame: bytes):
    """What UART.data_received admits from one framed message (uart.py:48-81,
    105-113): ``(cmd, data, lqi)``, or ``None`` where the client drops it."""
    if not frame or frame[0] != 0x01 or frame[-1] != 0x03:
        return None
    body = ref_unescape(frame[1:-1])
    if len(body) < 6:
        return None
    cmd, length, checksum, data, lqi = struct.unpack("!HHB%dsB" % (len(body) - 6), body)
    if len(body) - 5 != length:
        return None
    if ref_xor(body[:4], bytes([lqi]), data) != checksum:
        return None
    return cmd, data, lqi


def ref_frames(buffer: bytes):
    """Split a byte stream into framed messages as the client does."""
    frames = []
    while (end := buffer.find(b"\x03")) >= 0:
        start = buffer.rfind(b"\x01", 0, end)
        if start >= 0:
            frames.append(buffer[start:end + 1])
        buffer = buffer[end + 1:]
    return frames, buffer


STATUS = 0x8000
GET_VERSION, NETWORK_STATE_REQ, GET_NETWORK_KEY, GET_DEVICES_LIST = 0x0010, 0x0009, 0x0054, 0x0015
FORMING = (0x0012, 0x0024, 0x0020, 0x0021)  # erase, start network, set ext PAN id, set channel mask


class ZigateFramingTests(unittest.TestCase):
    CASES = ((0x8010, b"\x00\x05\x03\x21"), (0x8009, bytes(range(0, 21))), (0x8000, b""),
             (0x8015, b"\x01\x02\x03\x10\x0f"))

    def test_radio_frames_pass_the_pinned_client_checks(self):
        for cmd, data in self.CASES:
            with self.subTest(cmd=hex(cmd)):
                self.assertEqual(ref_parse(zigate.encode(cmd, data)), (cmd, data, zigate.LQI))

    def test_the_length_counts_the_lqi_byte(self):
        # The radio's length is len(data) + 1 (uart.py:66); a stub that sent
        # len(data), as the host does, would have every frame dropped.
        body = ref_unescape(zigate.encode(0x8010, b"\x00\x05\x03\x21")[1:-1])
        self.assertEqual(struct.unpack("!H", body[2:4])[0], 5)

    def test_every_byte_below_0x10_is_escaped(self):
        frame = zigate.encode(0x8009, bytes(range(0, 16)))
        self.assertFalse(any(b < 0x10 and b not in (0x01, 0x02, 0x03) for b in frame[1:-1]))
        self.assertNotIn(b"\x01", frame[1:-1])
        self.assertNotIn(b"\x03", frame[1:-1])

    def test_host_frames_decode_whole_split_and_back_to_back(self):
        one, two = host_frame(GET_VERSION), host_frame(0x0002, b"\x01")
        decoder = zigate.Decoder()
        self.assertEqual(decoder.feed(one + two), [(GET_VERSION, b""), (0x0002, b"\x01")])
        self.assertEqual(decoder.feed(one[:3]), [])
        self.assertEqual(decoder.feed(one[3:]), [(GET_VERSION, b"")])

    def test_malformed_host_frames_are_dropped_and_the_stream_survives(self):
        good = host_frame(GET_VERSION)
        # Command 0x0002, data 0x41: the checksum is 0x42, so 0x55 is wrong.
        bad_checksum = b"\x01" + ref_escape(struct.pack("!HHB1s", 0x0002, 1, 0x55, b"\x41")) + b"\x03"
        self.assertEqual(host_frame(0x0002, b"\x41"), bad_checksum.replace(b"\x55", b"\x42"))
        decoder = zigate.Decoder()
        stream = b"\x00\xffNOT-A-FRAME\x03" + bad_checksum + b"\x01\x02\x10\x03" + good
        self.assertEqual(decoder.feed(stream), [(GET_VERSION, b"")])
        self.assertEqual(decoder.dropped, 3)


class ZigateStubTests(unittest.TestCase):
    def setUp(self):
        self.record = []
        self.stub = zigate.ZigateStub(self.record.append)

    def replies(self, cmd, data=b""):
        return self.stub.handle(cmd, data)

    def status_of(self, reply):
        cmd, data = reply
        self.assertEqual(cmd, STATUS)
        status, seq, packet_type = struct.unpack("!BBH", data[:4])
        return status, seq, packet_type

    def test_every_command_gets_a_success_status_for_it(self):
        for cmd in (GET_VERSION, 0x0002, 0x0016, 0x0806, 0x0530, 0x7777):
            with self.subTest(cmd=hex(cmd)):
                status, _, packet_type = self.status_of(self.replies(cmd)[0])
                self.assertEqual((status, packet_type), (0, cmd))

    def test_status_sequence_numbers_advance(self):
        first = self.status_of(self.replies(GET_VERSION)[0])[1]
        second = self.status_of(self.replies(GET_VERSION)[0])[1]
        self.assertEqual(second, (first + 1) % 256)

    def test_version_is_at_least_3_21(self):
        (_, (cmd, data)) = self.replies(GET_VERSION)
        self.assertEqual(cmd, 0x8010)
        _, version = struct.unpack("!HH", data)
        major, minor = version.to_bytes(2, "big")
        self.assertGreaterEqual(f"{major:x}.{minor:x}", "3.21")

    def test_network_state_is_a_formed_network(self):
        # zigbee/application.py:83-86 raises NetworkNotFormed on extpan 0 or nwk 0xFFFF.
        (_, (cmd, data)) = self.replies(NETWORK_STATE_REQ)
        self.assertEqual(cmd, 0x8009)
        nwk, ieee, pan, extpan, channel = struct.unpack("!H8sHQB", data)
        self.assertNotEqual(nwk, 0xFFFF)
        self.assertNotEqual(extpan, 0)
        self.assertIn(channel, range(11, 27))
        self.assertEqual(":".join(f"{b:02x}" for b in ieee), zigate.COORDINATOR_IEEE)

    def test_network_key_is_the_canary(self):
        (_, (cmd, data)) = self.replies(GET_NETWORK_KEY)
        self.assertEqual((cmd, data.hex()), (0x8054, zigate.NETWORK_KEY_HEX))

    def test_device_list_is_13_byte_entries_of_synthetic_devices(self):
        (_, (cmd, data)) = self.replies(GET_DEVICES_LIST)
        self.assertEqual(cmd, 0x8015)
        self.assertEqual(len(data) % 13, 0)
        entries = [struct.unpack("!BH8sBB", data[i:i + 13]) for i in range(0, len(data), 13)]
        self.assertEqual([":".join(f"{b:02x}" for b in e[2]) for e in entries], list(zigate.DEVICE_IEEES))

    def test_every_command_is_recorded(self):
        self.replies(GET_VERSION)
        self.replies(0x7777, b"\x00\x41")
        self.assertEqual(self.record, [{"kind": "command", "command": "0x0010", "args": ""},
                                       {"kind": "command", "command": "0x7777", "args": "0041"}])

    # zigpy interviews the coordinator at startup (zigate application.py:77-80,
    # Device.schedule_initialize) over raw APS 0x0530, then reads its
    # endpoint 1 (zigpy application.py, Core 2026.11.0 :1947-1948, 2026.12.0
    # :2191-2192; KeyError without it).
    @staticmethod
    def aps(cluster, zdo, *, addr_mode=0x02, nwk=0x0000, dst_ep=0, profile=0x0000):
        """A SEND_RAW_APS_DATA_PACKET body as zigpy-zigate api.py:516-529 serializes it."""
        return struct.pack("!BHBBHHBBB", addr_mode, nwk, 0, dst_ep, cluster, profile, 0x02, 0, len(zdo)) + zdo

    def indication(self, replies):
        (status, (cmd, data)) = replies
        self.assertEqual(self.status_of(status)[::2], (0, 0x0530))
        self.assertEqual(cmd, 0x8002)  # DATA_INDICATION, api.py RESPONSES
        state, profile, cluster, src_ep, dst_ep = struct.unpack("!BHHBB", data[:7])
        self.assertEqual((state, profile, src_ep, dst_ep), (0, 0x0000, 0, 0))
        self.assertEqual(data[7:13], b"\x02\x00\x00\x02\x00\x00")  # src and dst: NWK 0x0000
        return cluster, data[13:]

    def test_coordinator_node_descriptor(self):
        cluster, zdo = self.indication(self.replies(0x0530, self.aps(0x0002, b"\x41\x00\x00")))
        self.assertEqual(cluster, 0x8002)
        self.assertEqual(zdo[:4], b"\x41\x00\x00\x00")  # TSN, Success, NWKAddrOfInterest LE
        self.assertEqual(len(zdo[4:]), 13)  # zdo/types.py NodeDescriptor
        self.assertEqual(zdo[4] & 0x07, 0)  # logical type: coordinator

    def test_coordinator_active_endpoints_are_endpoint_1(self):
        cluster, zdo = self.indication(self.replies(0x0530, self.aps(0x0005, b"\x42\x00\x00")))
        self.assertEqual((cluster, zdo), (0x8005, b"\x42\x00\x00\x00\x01\x01"))

    def test_coordinator_simple_descriptor_has_no_basic_cluster(self):
        # Without Basic (0x0000) zigpy reads no model strings over ZCL.
        cluster, zdo = self.indication(self.replies(0x0530, self.aps(0x0004, b"\x43\x00\x00\x01")))
        self.assertEqual(cluster, 0x8004)
        self.assertEqual(zdo[:4], b"\x43\x00\x00\x00")
        descriptor = zdo[5:]
        self.assertEqual(zdo[4], len(descriptor))  # SizePrefixedSimpleDescriptor
        endpoint, profile, _device, _version, inputs = struct.unpack("<BHHBB", descriptor[:7])
        self.assertEqual((endpoint, profile, inputs, descriptor[7:]), (1, 0x0104, 0, b"\x00"))

    def test_other_aps_requests_get_the_status_only(self):
        cases = {"broadcast": self.aps(0x0036, b"\x44\x00\x00", addr_mode=0x04, nwk=0xFFFC),
                 "another device": self.aps(0x0002, b"\x45\xa1\x77", nwk=0x77a1),
                 "a ZCL frame": self.aps(0x0000, b"\x00\x46\x00", dst_ep=1, profile=0x0104),
                 "an unasked ZDO cluster": self.aps(0x0031, b"\x47\x00"),
                 "a truncated body": b"\x02\x00",
                 # Each below is a coordinator Node_Desc request but for one field.
                 "an IEEE address mode": self.aps(0x0002, b"\x48\x00\x00", addr_mode=0x03),
                 "an application endpoint": self.aps(0x0002, b"\x49\x00\x00", dst_ep=1),
                 "the HA profile": self.aps(0x0002, b"\x4a\x00\x00", profile=0x0104),
                 "a ZDO frame shorter than its length": self.aps(0x0002, b"\x4b\x00\x00")[:-1],
                 "an empty ZDO frame": self.aps(0x0002, b"")}
        for name, body in cases.items():
            with self.subTest(name):
                replies = self.replies(0x0530, body)
                self.assertEqual(len(replies), 1)
                self.assertEqual(self.status_of(replies[0])[::2], (0, 0x0530))

    def test_only_a_raw_aps_command_is_answered_with_an_indication(self):
        for cmd in (0x0002, 0x0531, 0x7777):
            with self.subTest(cmd=hex(cmd)):
                replies = self.replies(cmd, self.aps(0x0002, b"\x4c\x00\x00"))
                self.assertEqual(len(replies), 1)
                self.assertEqual(self.status_of(replies[0])[::2], (0, cmd))


class ZigateLoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.record = []
        self.server = await zigate.start("127.0.0.1", 0, self.record.append)
        self.addAsyncCleanup(self.close)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.server.close()
        await self.server.wait_closed()

    async def exchange(self, writer, reader, payload, want):
        writer.write(payload)
        await writer.drain()
        frames, buffer = [], b""
        while len(frames) < want:
            chunk = await asyncio.wait_for(reader.read(1024), 5)
            self.assertTrue(chunk, "stub closed the connection")
            found, buffer = ref_frames(buffer + chunk)
            frames += found
        return [ref_parse(frame) for frame in frames]

    async def test_garbage_then_a_command_over_tcp(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            # Another radio's probe bytes first, as ZHA's detection sends them.
            replies = await self.exchange(writer, reader, b"\x1a\xc0\x38\xbc\x7e\xfe\x00" + host_frame(GET_VERSION), 2)
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertEqual([reply[0] for reply in replies], [STATUS, 0x8010])
        self.assertTrue(all(reply is not None for reply in replies))
        self.assertEqual([r["command"] for r in self.record if r["kind"] == "command"], ["0x0010"])


class ZwaveStubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import aiohttp
        self.record = []
        self.runner, self.port = await zwave.start("127.0.0.1", 0, self.record.append)
        self.addAsyncCleanup(self.runner.cleanup)
        self.session = aiohttp.ClientSession()
        self.addAsyncCleanup(self.session.close)

    async def connect(self):
        ws = await self.session.ws_connect(f"http://127.0.0.1:{self.port}/")
        self.addAsyncCleanup(ws.close)
        return ws, await ws.receive_json(timeout=5)

    async def call(self, ws, command, **args):
        await ws.send_json({"messageId": command, "command": command, **args})
        return await ws.receive_json(timeout=5)

    async def test_the_version_message_matches_the_pinned_client_schema(self):
        _, version = await self.connect()
        # zwave-js-server-python const MIN/MAX_SERVER_SCHEMA_VERSION: 0.75.0 (Core
        # 2026.12.2) is 52, 0.74.0 (Core 2026.11.0, the local lane) is 51.
        self.assertEqual(version["type"], "version")
        self.assertLessEqual(version["minSchemaVersion"], 51)
        self.assertGreaterEqual(version["maxSchemaVersion"], 52)
        self.assertEqual(version["homeId"], zwave.HOME_ID)

    async def test_the_handshake_and_state(self):
        ws, _ = await self.connect()
        self.assertTrue((await self.call(ws, "initialize", schemaVersion=52))["success"])
        log = await self.call(ws, "driver.get_log_config")
        self.assertEqual(set(log["result"]["config"]), {"enabled", "level", "logToFile", "filename", "forceConsole"})
        state = (await self.call(ws, "start_listening"))["result"]["state"]
        controller, nodes = state["controller"], state["nodes"]
        for key in ("homeId", "ownNodeId", "inclusionState", "status", "isRebuildingRoutes", "statistics"):
            self.assertIn(key, controller)
        for node in nodes:
            for key in ("nodeId", "index", "status", "ready", "isControllerNode", "keepAwake", "protocol",
                        "values", "endpoints", "statistics"):
                self.assertIn(key, node)
        self.assertEqual([n["nodeId"] for n in nodes], [1, 7, 9])
        self.assertEqual((await self.call(ws, "controller.get_state"))["result"]["state"], controller)

    async def test_setup_reads_answer_and_unknown_commands_fail(self):
        ws, _ = await self.connect()
        self.assertEqual((await self.call(ws, "controller.get_provisioning_entries"))["result"], {"entries": []})
        # Setup asks once per ready node (zwave_js/__init__.py async_check_pre_provisioned_device,
        # 2026.11.0 :669, 2026.12.2 :671); no "entry" key is the client's None.
        entry = await self.call(ws, "controller.get_provisioning_entry", dskOrNodeId=7)
        self.assertEqual((entry["success"], entry["result"]), (True, {}))
        self.assertEqual((await self.call(ws, "node.has_device_config_changed", nodeId=7))["result"],
                         {"changed": False})
        unknown = await self.call(ws, "controller.begin_inclusion", options={})
        self.assertEqual((unknown["success"], unknown["errorCode"]), (False, "unknown_command"))
        self.assertEqual([(r["command"], r["args"]) for r in self.record if r["kind"] == "command"],
                         [("controller.get_provisioning_entries", {}),
                          ("controller.get_provisioning_entry", {"dskOrNodeId": 7}),
                          ("node.has_device_config_changed", {"nodeId": 7}),
                          ("controller.begin_inclusion", {"options": {}})])


def core_network_status(state: dict) -> dict:
    """What Core 2026.12.2 ``zwave_js/network_status`` returns for the stub
    (components/zwave_js/api.py:528-569, node_status at :400-415), mapped
    from the zwave-js-server state field by field."""
    controller = state["controller"]
    get = controller.get

    def node_status(node):
        return {"node_id": node["nodeId"], "is_routing": node.get("isRouting"), "status": node["status"],
                "is_secure": node.get("isSecure"), "ready": node["ready"],
                "zwave_plus_version": node.get("zwavePlusVersion"),
                "highest_security_class": node.get("highestSecurityClass"),
                "is_controller_node": node["isControllerNode"], "has_firmware_update_cc": False}
    return {
        "client": {"ws_server_url": f"ws://{lane.ZWAVE_ALIAS}:{lane.ZWAVE_PORT}", "state": "connected",
                   "driver_version": zwave.DRIVER_VERSION, "server_version": zwave.SERVER_VERSION,
                   "server_logging_enabled": False},
        "controller": {
            "home_id": get("homeId"), "sdk_version": get("sdkVersion"), "type": get("type"),
            "own_node_id": get("ownNodeId"), "is_primary": get("isPrimary"),
            "is_using_home_id_from_other_network": get("isUsingHomeIdFromOtherNetwork"),
            "is_sis_present": get("isSISPresent"), "was_real_primary": get("wasRealPrimary"),
            "is_suc": get("isSUC"), "node_type": get("nodeType"), "firmware_version": get("firmwareVersion"),
            "manufacturer_id": get("manufacturerId"), "product_id": get("productId"),
            "product_type": get("productType"), "supported_function_types": get("supportedFunctionTypes"),
            "suc_node_id": get("sucNodeId"), "supports_timers": get("supportsTimers"),
            "supports_long_range": get("supportsLongRange"), "is_rebuilding_routes": get("isRebuildingRoutes"),
            "inclusion_state": get("inclusionState"), "rf_region": get("rfRegion"), "status": get("status"),
            "nodes": [node_status(node) for node in state["nodes"]],
        },
    }


class ExpectationsTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))

    def test_the_committed_expectations_are_ready(self):
        self.assertIs(acceptance.ready_expectations(self.spec), self.spec)
        self.assertEqual(set(self.spec["stubs"]), {"zwave", "zigbee"})
        self.assertEqual(set(self.spec["expected"]), {"zwave", "zigbee"})

    def test_each_stub_is_one_file_pinned_by_hash(self):
        for radio, directory in (("zwave", ZWAVE_DIR), ("zigbee", ZIGATE_DIR)):
            with self.subTest(radio=radio):
                stub = self.spec["stubs"][radio]
                self.assertEqual(ROOT / stub["committed_dir"], directory)
                self.assertEqual(sorted(p.name for p in directory.iterdir() if p.name != "__pycache__"),
                                 ["stub.py"])
                self.assertEqual(stub["files"], {"stub.py": sha256(directory / "stub.py")})
                self.assertEqual(lane.verify_stub(extracted_copy(self, directory), stub)["files_verified"], 1)

    def test_the_stub_canaries_are_listed(self):
        canaries = self.spec["canaries"]
        for value in zigate.CANARIES + zwave.CANARIES:
            self.assertIn(value, canaries)

    def test_the_zwave_expectation_is_what_core_returns_for_the_stub(self):
        # The pinned network is Engineering's projection of the stub's own
        # state as Core maps it, so the stub and the expectations cannot drift.
        state = zwave.state()
        reply = core_network_status(state)
        read = radio_health.prepare_zwave(SimpleNamespace(status="ok", value=reply, partial=()))
        self.assertEqual(read.network, self.spec["expected"]["zwave"]["network"])

    def test_the_zigbee_expectation_counts_the_coordinator_and_the_seed(self):
        expected = self.spec["expected"]["zigbee"]["network"]["devices"]
        self.assertEqual(expected["total"], 1 + len(zigate.DEVICE_IEEES))
        self.assertEqual(self.spec["seed"]["zigbee_devices"], list(zigate.DEVICE_IEEES))
        self.assertEqual(sum(expected["availability"].values()), expected["total"])

    def test_refusals(self):
        def broken(mutate):
            spec = copy.deepcopy(self.spec)
            mutate(spec)
            return spec
        cases = {
            "r1_expectations_model_mismatch": lambda s: s.update(model="other"),
            "r1_stub_pending": lambda s: s.update(status="pending"),
            "r1_stub_pending ": lambda s: s["stubs"]["zwave"]["files"].update({"stub.py": "0" * 63}),
            "r1_stub_pending  ": lambda s: s["stubs"]["zigbee"].pop("committed_dir"),
            "r1_stub_pending   ": lambda s: s["stubs"].update(zwave=ZWAVE_DIR.relative_to(ROOT).as_posix()),
            "r1_canaries_pending": lambda s: s.update(canaries=s["canaries"][:2]),
            "r1_canaries_pending ": lambda s: s["canaries"].append("short"),
            "r1_canaries_pending  ": lambda s: s["canaries"].append(77877877),
            "r1_expectations_incomplete": lambda s: s["expected"].pop("zigbee"),
            "r1_expectations_incomplete ": lambda s: s["expected"]["zwave"].pop("network"),
            "r1_expectations_incomplete  ": lambda s: s.update(expected=["zwave", "zigbee"]),
            "r1_expectations_incomplete   ": lambda s: s.update(seed=[list(zigate.DEVICE_IEEES)]),
            "r1_expectations_incomplete    ": lambda s: s["seed"].update(zigbee_devices="02:07:78:ff:fe:00:00:01"),
        }
        for reason, mutate in cases.items():
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(acceptance.ExpectationsPending, reason.strip()):
                    acceptance.ready_expectations(broken(mutate))


class VerifyStubTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".artifacts").mkdir(exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix="hamcp778-", dir=ROOT / ".artifacts")).resolve()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.copy = self.work / "zigate"
        shutil.copytree(ZIGATE_DIR, self.copy, ignore=NOT_TRACKED)
        self.stub = {"committed_dir": ZIGATE_DIR.relative_to(ROOT).as_posix(),
                     "files": {"stub.py": sha256(ZIGATE_DIR / "stub.py")}}

    def refused(self, directory, reason):
        with self.assertRaisesRegex(Refusal, reason):
            lane.verify_stub(directory, self.stub)

    def test_an_extracted_copy_under_artifacts_passes(self):
        self.assertEqual(lane.verify_stub(self.copy, self.stub)["source"], "extracted_pinned_commit")

    def test_an_extra_file_refuses(self):
        (self.copy / "extra.json").write_text("{}", encoding="utf-8")
        self.refused(self.copy, "radio_stub_file_set_mismatch")

    def test_a_changed_stub_refuses(self):
        (self.copy / "stub.py").write_text("# changed\n", encoding="utf-8")
        self.refused(self.copy, "radio_stub_hash_mismatch")

    def test_a_directory_outside_artifacts_refuses(self):
        # A real directory that is neither the committed stub nor under .artifacts/
        # (a temporary directory would be under .artifacts/ when TMPDIR is there).
        self.refused(ZIGATE_DIR.parent, "radio_stub_directory_not_committed_or_task_artifact")
        self.refused(ROOT / ".artifacts", "radio_stub_directory_not_committed_or_task_artifact")

    def test_a_missing_directory_refuses(self):
        self.refused(self.work / "absent", "radio_stub_missing")

    def test_a_missing_file_refuses(self):
        (self.copy / "stub.py").unlink()
        self.refused(self.copy, "radio_stub_file_set_mismatch")

    def test_a_symlink_to_the_pinned_bytes_refuses(self):
        # The digest would match through the link; the link itself is refused.
        target = self.work / "real.py"
        shutil.copyfile(ZIGATE_DIR / "stub.py", target)
        (self.copy / "stub.py").unlink()
        (self.copy / "stub.py").symlink_to(target)
        self.refused(self.copy, "radio_stub_hash_mismatch")

    def test_a_symlinked_directory_refuses(self):
        # Under .artifacts/ and holding the pinned bytes, but reached through a link.
        link = self.work / "link"
        link.symlink_to(self.copy, target_is_directory=True)
        self.refused(link, "radio_stub_directory_not_committed_or_task_artifact")


# --- The acceptance step on a synthetic Core client; never Core evidence. ---


class StubCore(RadioCore):
    def __init__(self):
        super().__init__()
        self.replies["config_entries/get"] = [lane_entry(ZWAVE_ENTRY, "zwave_js"), lane_entry(ZHA_ENTRY, "zha")]
        self.replies["zwave_js/network_status"] = core_network_status(zwave.state())
        self.replies["zha/devices"] = [zha_device(index, name=f"Synthetic Device {index}") for index in range(3)]


class AcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.core, self.runtime = StubCore(), LeaseRuntime()
        self.configured = SimpleNamespace(ha_token=TOKEN, access_secret=SECRET, upstream_dashboard_mcp_url="",
                                          websocket_url="ws://127.0.0.1:9/ws")
        spec = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
        # The committed expectations, so a stub or projection change cannot leave them behind.
        self.expected = spec["expected"]
        self.canaries = tuple(spec["canaries"]) + (TOKEN, SECRET)
        search = patch.multiple(acceptance.native_search.SEARCH, session_factory=None, known_secrets=())
        search.start()
        self.addCleanup(search.stop)

    async def step(self, radio, expected=None):
        return await acceptance.stub_radio_health(self.configured, self.runtime, self.canaries, radio,
                                                  expected or self.expected[radio], client=self.core.client)

    async def test_each_radio_passes_with_its_network_read_sent(self):
        for radio, command in (("zwave", "zwave_js/network_status"), ("zigbee", "zha/devices")):
            with self.subTest(radio=radio):
                self.core, self.runtime = StubCore(), LeaseRuntime()
                summary = await self.step(radio)
                commands = ["system_health/info", "config_entries/get", command]
                self.assertEqual((self.core.received, summary["commands_sent"]), (commands, commands))
                self.assertEqual(summary["opened"],
                                 [["system_health", "config_entries", acceptance.ENTRY_HEALTH_READS[radio]]])
                self.assertEqual(summary["arguments"], {"include_radios": True, "radio": radio})
                self.assertEqual((summary["outcome"], summary["radios_outcome"]), ("ok", "ok"))
                self.assertEqual(summary["network"], self.expected[radio]["network"])
                self.assertEqual(summary["entry_id"], ZWAVE_ENTRY if radio == "zwave" else ZHA_ENTRY)
                self.assertEqual((summary["lease_violations"], summary["canary_leaks"]), (0, 0))
                self.assertEqual(self.runtime.acquired, [acceptance.HEALTH_LEASE])

    async def test_no_integration_is_refused(self):
        self.core.replies["config_entries/get"] = [lane_entry("01SYNTHHAMCP778MET000000000", "met")]
        for radio in ("zwave", "zigbee"):
            with self.subTest(radio=radio), self.assertRaisesRegex(AssertionError, "stub_health_opened_or_sent"):
                await self.step(radio)

    async def test_a_partial_radio_is_refused(self):
        self.core.replies["zha/devices"][1]["lqi"] = "200"  # field drift
        with self.assertRaisesRegex(AssertionError, "stub_health_outcome"):
            await self.step("zigbee")

    async def test_an_offline_controller_is_refused(self):
        self.core.replies["zwave_js/network_status"]["client"]["state"] = "disconnected"
        with self.assertRaisesRegex(AssertionError, "stub_health_outcome"):
            await self.step("zwave")

    async def test_a_count_mismatch_is_refused(self):
        self.core.replies["zha/devices"].pop()
        with self.assertRaisesRegex(AssertionError, "stub_health_network"):
            await self.step("zigbee")

    async def test_a_canary_leak_is_refused(self):
        # The zigbee network is counts only, so no stub value can reach the
        # reply; a returned value stands in for a canary.
        self.canaries = (*self.canaries, "radio-health-v1")
        with self.assertRaisesRegex(AssertionError, "stub_health_canary_leak"):
            await self.step("zigbee")

    async def test_a_failed_network_read_is_refused(self):
        from ha_mcp_engineering.errors import HomeAssistantApiError
        self.core.replies["zwave_js/network_status"] = HomeAssistantApiError(
            details={"provider_error_code": "not_found"})
        with self.assertRaisesRegex(AssertionError, "stub_health_outcome"):
            await self.step("zwave")

    async def test_another_radio_fails_before_any_send(self):
        for radio in ("thread", "matter", "zwave_js"):
            with self.subTest(radio=radio), self.assertRaisesRegex(AssertionError, "stub_health_radio_unknown"):
                await self.step(radio, expected=self.expected["zigbee"])
        self.assertEqual(self.core.received, [])

    async def test_each_drift_in_the_recorded_call_is_refused(self):
        # One real call is recorded, then each check is shown to refuse a
        # single drift in it that the synthetic Core cannot produce on its own.
        recorded = []
        real = acceptance._health_call

        async def record(*args):
            recorded.append(await real(*args))
            return recorded[-1]
        with patch.object(acceptance, "_health_call", record):
            await self.step("zigbee")
        lease, opened, sent, reply = recorded[0]

        def drift(edit):
            changed = copy.deepcopy(reply)
            edit(changed["data"])
            return changed
        radios = lambda data: data["radios"]  # noqa: E731
        cases = (
            ("stub_health_tool_failed", sent, {"success": False, "error_code": "core_unavailable"}),
            ("stub_health_lease_violation", sent + ["config_entries/delete"], reply),
            ("stub_health_schema", sent, drift(lambda d: radios(d).update(schema="radio-health-v2"))),
            ("stub_health_schema", sent, drift(lambda d: radios(d).update(requested=["zigbee", "zwave"]))),
            ("stub_health_outcome", sent, drift(lambda d: radios(d).update(outcome="partial"))),
            # Each field of the section's own completeness, one at a time.
            ("stub_health_outcome", sent, drift(lambda d: radios(d)["zigbee"].update(outcome="partial"))),
            ("stub_health_outcome", sent, drift(lambda d: radios(d)["zigbee"].update(complete=False))),
            ("stub_health_outcome", sent, drift(lambda d: radios(d)["zigbee"].update(completeness=["devices"]))),
            ("stub_health_outcome", sent, drift(lambda d: radios(d)["zigbee"].update(withheld_text_count=1))),
            ("stub_health_outcome", sent, drift(lambda d: d["partial_reasons"].append("radios_partial"))),
            ("stub_health_network", sent, drift(lambda d: radios(d)["zigbee"].update(upstream_activity=[]))),
        )
        for index, (reason, commands, changed) in enumerate(cases):
            async def replay(*args, commands=commands, changed=changed):
                return lease, opened, commands, changed
            with self.subTest(index=index, reason=reason), patch.object(acceptance, "_health_call", replay), \
                    self.assertRaisesRegex(AssertionError, reason):
                await self.step("zigbee")


class StubRecordTests(unittest.TestCase):
    def lines(self, *records):
        return [json.dumps(r) for r in records] + [""]

    def test_the_zwave_record_must_show_the_network_read(self):
        ok = self.lines({"kind": "command", "command": "initialize", "args": {}},
                        {"kind": "command", "command": "start_listening", "args": {}},
                        {"kind": "command", "command": "controller.get_state", "args": {}})
        self.assertEqual(acceptance.check_stub_record(ok, "zwave")["network_reads"], 1)
        with self.assertRaisesRegex(AssertionError, "stub_record_network_read_missing"):
            acceptance.check_stub_record(ok[:2], "zwave")

    def test_the_zigate_record_must_show_a_loaded_network_and_no_forming(self):
        ok = self.lines({"kind": "command", "command": "0x0010", "args": ""},
                        {"kind": "command", "command": "0x0009", "args": ""},
                        {"kind": "dropped", "bytes": 7})
        self.assertEqual(acceptance.check_stub_record(ok, "zigbee")["forming_commands"], 0)
        for cmd in FORMING:
            with self.subTest(cmd=hex(cmd)), self.assertRaisesRegex(AssertionError, "stub_record_network_formed"):
                acceptance.check_stub_record(ok + self.lines({"kind": "command", "command": f"0x{cmd:04x}",
                                                              "args": ""}), "zigbee")
        with self.assertRaisesRegex(AssertionError, "stub_record_network_read_missing"):
            acceptance.check_stub_record(ok[:1], "zigbee")


def record(command):
    return json.dumps({"kind": "command", "command": command, "args": {}})


class RunTests(unittest.IsolatedAsyncioTestCase):
    """``acceptance.run`` around stand-in authority and health steps: order,
    cleanup, canaries, and the zwave call window (R772-04)."""

    async def asyncSetUp(self):
        self.spec = acceptance.ready_expectations(json.loads(EXPECTATIONS.read_text(encoding="utf-8")))
        self.configured = SimpleNamespace(ha_token=TOKEN, access_secret=SECRET)
        self.entry = {"capabilities": ("synthetic.capability",)}
        self.directory = Path("/nonexistent-hamcp778-run")
        self.events, self.closed, self.health_args = [], [], []
        self.available, self.health_raises = True, None
        # Core's setup reads before the mark; the health call's read inside the window.
        self.records = {"zwave": [record("initialize"), record("start_listening")],
                        "zigbee": [record("0x0010"), record("0x0009")]}
        self.zwave_window = ["controller.get_state"]
        self.leases = []
        self.runtime = SimpleNamespace(
            route_status=lambda lease: self.leases.append(lease) or {"available": self.available})

        async def authority(configured, entry, capabilities, path):
            self.events.append("authority")
            self.authority_args = (configured, entry, capabilities, path)
            return self.runtime

        async def close(runtime):
            self.events.append("close")
            self.closed.append(runtime)

        async def health(configured, runtime, canaries, radio, expected):
            self.events.append(f"health {radio}")
            self.health_args.append((runtime, canaries, radio, expected))
            if self.health_raises:
                raise self.health_raises
            if radio == "zwave":
                self.records["zwave"] += [record(c) for c in self.zwave_window]
            return {"radio": radio}

        for name, value in (("disposable_authority", authority), ("close_disposable_authority", close),
                            ("stub_radio_health", health)):
            stand_in = patch.object(acceptance, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    def read(self):
        self.events.append("records")
        return {radio: [*lines, ""] for radio, lines in self.records.items()}

    async def run_lane(self, mode="local"):
        return await acceptance.run(self.configured, self.entry, self.directory, mode=mode,
                                    expectations=self.spec, read_stub_records=self.read)

    async def test_both_radios_pass_with_the_window_and_cleanup(self):
        result = await self.run_lane()
        self.assertEqual(self.events, ["authority", "records", "health zwave", "records", "health zigbee", "close",
                                       "records"])
        self.assertEqual(self.authority_args, (self.configured, self.entry, self.entry["capabilities"],
                                               self.directory / "r1-registry.json"))
        self.assertEqual(self.closed, [self.runtime])
        # R772-09 S15: the lease the health calls use, not another one.
        self.assertEqual(self.leases, [acceptance.HEALTH_LEASE])
        self.assertEqual((result["result"], result["scenario"], result["canary_leaks"]), ("PASS", "radio_stub", 0))
        self.assertEqual(result["radio_health"], {"zwave": {"radio": "zwave"}, "zigbee": {"radio": "zigbee"}})
        self.assertEqual(result["stub_records"]["zwave"]["call_window"], ["controller.get_state"])
        self.assertEqual(result["stub_records"]["zigbee"]["forming_commands"], 0)
        self.assertEqual(result["profile"], acceptance.reference())

    async def test_each_step_gets_every_canary_and_its_committed_expectation(self):
        canaries = (*self.spec["canaries"], TOKEN, SECRET)
        result = await self.run_lane(mode="ci")
        self.assertEqual(self.health_args, [(self.runtime, canaries, radio, self.spec["expected"][radio])
                                            for radio in ("zwave", "zigbee")])
        self.assertEqual(result["canaries_checked"], len(canaries))

    async def test_a_formed_zigbee_network_is_refused(self):
        self.records["zigbee"].append(record("0x0024"))
        with self.assertRaisesRegex(AssertionError, "stub_record_network_formed"):
            await self.run_lane()
        self.assertEqual(self.closed, [self.runtime])

    async def test_the_zwave_window_holds_exactly_the_network_read(self):
        cases = {
            # The read only before the mark: Core's setup, not the health call.
            "read before the mark only": (["controller.get_state"], []),
            "no command in the window": ([], []),
            "another command in the window": ([], ["controller.get_state", "controller.get_provisioning_entries"]),
            "a command before the read": ([], ["start_listening", "controller.get_state"]),
            "the read twice": ([], ["controller.get_state", "controller.get_state"]),
        }
        for name, (before, window) in cases.items():
            with self.subTest(name):
                self.events, self.closed = [], []
                self.records["zwave"] = [record("initialize"), *map(record, before)]
                self.zwave_window = window
                with self.assertRaisesRegex(AssertionError, "stub_record_call_window"):
                    await self.run_lane()
                # Refused before the zigbee step; the authority still closes.
                self.assertNotIn("health zigbee", self.events)
                self.assertEqual(self.closed, [self.runtime])

    async def test_an_unavailable_lease_refuses_before_any_health_call(self):
        self.available = False
        with self.assertRaisesRegex(AssertionError, "stub_health_lease_unavailable"):
            await self.run_lane()
        self.assertEqual(self.events, ["authority", "close"])

    async def test_a_failed_health_step_still_closes(self):
        self.health_raises = AssertionError("stub_health_outcome")
        with self.assertRaisesRegex(AssertionError, "stub_health_outcome"):
            await self.run_lane()
        self.assertEqual(self.closed, [self.runtime])
        self.assertNotIn("health zigbee", self.events)

    async def test_an_unknown_mode_refuses_before_anything(self):
        with self.assertRaisesRegex(ValueError, "lane_mode_unknown"):
            await self.run_lane(mode="evidence")
        self.assertEqual(self.events, [])


# --- The lane's own Docker and Core steps, on stand-ins; never Docker or a Core. ---

NET_ID = "a" * 64
RUN = "hamcp778-synthetic-run"
SUBNET = "192.0.2.0/24"


def network(**changes):
    value = {"Id": NET_ID, "Name": lane.NETWORK, "Labels": {lane.a1.LABEL: RUN}, "Driver": "bridge",
             "Internal": True, "IPAM": {"Config": [{"Subnet": SUBNET, "Gateway": "192.0.2.1"}]}}
    value.update(changes)
    return value


class CreatedNetworkTests(unittest.TestCase):
    def created(self, reply, network_id=NET_ID, returncode=0):
        stdout = reply if type(reply) is str else json.dumps(reply)
        with patch.object(lane, "command", return_value=SimpleNamespace(returncode=returncode, stdout=stdout)) as ran:
            self.ran = ran
            return lane.created_network(network_id, RUN)

    def test_this_runs_internal_bridge_gives_its_subnet(self):
        self.assertEqual(self.created([network()]), SUBNET)
        self.ran.assert_called_once_with("docker", "network", "inspect", NET_ID, check=False)

    def test_a_malformed_id_refuses_before_any_command(self):
        for network_id in ("A" * 64, "a" * 63, NET_ID + "\n", f"{lane.NETWORK}", None):
            with self.subTest(network_id=network_id), self.assertRaisesRegex(Refusal, "lane_network_not_created_by_run"):
                try:
                    self.created([network()], network_id=network_id)
                finally:
                    self.ran.assert_not_called()

    def test_refusals(self):
        cases = (
            ("lane_network_not_created_by_run", [network(Id="b" * 64)], 0),
            ("lane_network_not_created_by_run", [network(Name="bridge")], 0),
            ("lane_network_not_created_by_run", [network(Labels={lane.a1.LABEL: "another-run"})], 0),
            ("lane_network_not_created_by_run", [network(Labels=None)], 0),
            ("lane_network_not_created_by_run", [network(), network()], 0),
            ("lane_network_not_created_by_run", [], 0),
            ("lane_network_not_created_by_run", "not json", 0),
            ("lane_network_not_created_by_run", [network()], 1),
            ("lane_requires_internal_bridge", [network(Driver="overlay")], 0),
            ("lane_requires_internal_bridge", [network(Internal=False)], 0),
            ("lane_requires_internal_bridge", [network(Internal="true")], 0),
            ("lane_network_subnet_unreadable", [network(IPAM={"Config": []})], 0),
            ("lane_network_subnet_unreadable", [network(IPAM=None)], 0),
            ("lane_network_subnet_unreadable", [network(IPAM={"Config": [{"Subnet": SUBNET}, {"Subnet": "198.51.100.0/24"}]})], 0),
            ("lane_network_subnet_unreadable", [network(IPAM={"Config": [{"Gateway": "192.0.2.1"}]})], 0),
        )
        for index, (reason, reply, returncode) in enumerate(cases):
            with self.subTest(index=index, reason=reason), self.assertRaisesRegex(Refusal, reason):
                self.created(reply, returncode=returncode)


def container(networks=None, ports=None):
    if networks is None:
        networks = {lane.NETWORK: {"NetworkID": NET_ID, "IPAddress": "192.0.2.7"}}
    return {"NetworkSettings": {"Networks": networks, "Ports": ports if ports is not None else {}}}


class AddressTests(unittest.TestCase):
    def address(self, data):
        with patch.object(lane, "inspect_owned", return_value=data) as inspected:
            try:
                return lane.address(lane.CORE, RUN, NET_ID)
            finally:
                inspected.assert_called_once_with("container", lane.CORE, RUN)

    def test_the_address_on_this_runs_network(self):
        self.assertEqual(self.address(container()), "192.0.2.7")
        # Exposed but unpublished ports are listed with no binding.
        self.assertEqual(self.address(container(ports={"8123/tcp": None})), "192.0.2.7")

    def test_refusals(self):
        on_lane = {"NetworkID": NET_ID, "IPAddress": "192.0.2.7"}
        cases = (
            ("lane_container_network_unsafe", None),
            ("lane_container_network_unsafe", container(networks={})),
            ("lane_container_network_unsafe", container(networks={lane.NETWORK: on_lane, "bridge": on_lane})),
            ("lane_container_network_unsafe", container(networks={"bridge": on_lane})),
            ("lane_container_network_unsafe", container(ports={"8123/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8123"}]})),
            ("lane_container_network_not_created_by_run",
             container(networks={lane.NETWORK: {"NetworkID": "b" * 64, "IPAddress": "192.0.2.7"}})),
            ("lane_container_address_missing", container(networks={lane.NETWORK: {"NetworkID": NET_ID}})),
            ("lane_container_address_missing",
             container(networks={lane.NETWORK: {"NetworkID": NET_ID, "IPAddress": ""}})),
        )
        for index, (reason, data) in enumerate(cases):
            with self.subTest(index=index, reason=reason), self.assertRaisesRegex(Refusal, reason):
                self.address(data)


class HandOverTests(unittest.TestCase):
    def setUp(self):
        import real_ha_contract_tests as harness
        self.harness = harness

    def test_the_harness_gets_this_runs_core_and_subnet(self):
        with patch.object(lane, "created_network", return_value=SUBNET) as created, \
                patch.object(lane, "address", return_value="192.0.2.7") as found, \
                patch.object(self.harness, "use_internal_lane_core", return_value="http://192.0.2.7:8123") as use:
            origin, recorded = lane.hand_over_core(NET_ID, RUN)
        created.assert_called_once_with(NET_ID, RUN)
        found.assert_called_once_with(lane.CORE, RUN, NET_ID)
        use.assert_called_once_with("http://192.0.2.7:8123", SUBNET)
        self.assertEqual((origin, recorded),
                         ("http://192.0.2.7:8123", {"name": lane.NETWORK, "subnet": SUBNET, "target_address": "192.0.2.7"}))

    def test_a_refused_network_never_reaches_the_harness(self):
        with patch.object(lane, "created_network", side_effect=Refusal("lane_requires_internal_bridge")), \
                patch.object(lane, "address") as found, \
                patch.object(self.harness, "use_internal_lane_core") as use, \
                self.assertRaisesRegex(Refusal, "lane_requires_internal_bridge"):
            lane.hand_over_core(NET_ID, RUN)
        found.assert_not_called()
        use.assert_not_called()


ZHA_MENU = {"choose_setup_strategy": ["setup_strategy_recommended", "setup_strategy_advanced"],
            "choose_formation_strategy": ["form_new_network", "reuse_settings", "choose_automatic_backup",
                                          "upload_manual_backup"]}


def flow_step(step, kind="form", flow_id="f1", **extra):
    value = {"type": kind, "step_id": step, "flow_id": flow_id, **extra}
    if kind == "menu" and "menu_options" not in extra:
        value["menu_options"] = ZHA_MENU.get(step, [])
    return value


class ConfigureFlowTests(unittest.IsolatedAsyncioTestCase):
    """The two config flows, step by step, on a scripted Core."""

    def admin(self, replies):
        admin = object.__new__(lane.CoreAdmin)
        self.sent, self.loaded, replies = [], [], list(replies)

        async def core(method, path, body=None):
            self.sent.append((method, path, body))
            return replies.pop(0)

        async def wait_loaded(domain):
            self.loaded.append(domain)
        admin.core, admin.wait_loaded = core, wait_loaded
        return admin

    ZHA_DETECTED = (flow_step("choose_serial_port"), flow_step("verify_radio"),
                    flow_step("choose_setup_strategy", "menu"), flow_step("choose_formation_strategy", "menu"),
                    {"type": "create_entry"})

    async def test_a_zha_step_unknown_and_without_a_type_refuses_before_any_answer(self):
        with self.assertRaisesRegex(Refusal, "zha_flow_unexpected_step"):
            await self.admin(({"flow_id": "f1", "step_id": "not_a_zha_step"},)).configure_zha()
        self.assertEqual(len(self.sent), 1)

    async def test_zha_reuses_the_stubs_network(self):
        result = await self.admin(self.ZHA_DETECTED).configure_zha()
        self.assertEqual(result["steps"], ["choose_serial_port", "verify_radio", "choose_setup_strategy",
                                           "choose_formation_strategy"])
        self.assertEqual(self.sent[0], ("POST", "/api/config/config_entries/flow", {"handler": "zha"}))
        self.assertEqual(self.sent[1:], [("POST", "/api/config/config_entries/flow/f1", lane.ZHA_STEPS[step][1])
                                         for step in result["steps"]])
        bodies = json.dumps([body for _, _, body in self.sent])
        self.assertIn("reuse_settings", bodies)
        self.assertNotIn("form_new_network", bodies)
        self.assertNotIn("setup_strategy_recommended", bodies)
        self.assertEqual(self.loaded, ["zha"])

    async def test_zha_manual_radio_pick(self):
        replies = (flow_step("choose_serial_port"), flow_step("manual_pick_radio_type"),
                   flow_step("manual_port_config"), *self.ZHA_DETECTED[1:])
        result = await self.admin(replies).configure_zha()
        self.assertEqual(result["steps"][:3], ["choose_serial_port", "manual_pick_radio_type", "manual_port_config"])
        self.assertEqual(self.sent[2][2], {"radio_type": lane.ZIGATE_RADIO})

    async def test_zha_refusals(self):
        cases = (
            ("zha_flow_unexpected_step", (flow_step("form_new_network"),)),
            ("zha_flow_unexpected_step", (flow_step("choose_serial_port", "menu"),)),
            ("zha_flow_unexpected_step", (flow_step("choose_setup_strategy", "form"),)),
            ("zha_flow_unexpected_step", (flow_step("choose_serial_port"), flow_step("choose_serial_port"))),
            ("zha_flow_unexpected_step", ({"type": "abort", "reason": "not_zha_device"},)),
            ("zha_flow_option_missing", (flow_step("choose_serial_port"), flow_step("verify_radio"),
                                         flow_step("choose_setup_strategy", "menu"),
                                         flow_step("choose_formation_strategy", "menu",
                                                   menu_options=["form_new_network"]))),
            ("zha_flow_option_missing", (flow_step("choose_setup_strategy", "menu",
                                                   menu_options=["setup_strategy_recommended"]),)),
        )
        for index, (reason, replies) in enumerate(cases):
            with self.subTest(index=index, reason=reason):
                admin = self.admin(replies)
                with self.assertRaisesRegex(Refusal, reason):
                    await admin.configure_zha()
                # The refused step is never answered and nothing waits for a load.
                self.assertEqual(len(self.sent), len(replies))
                self.assertEqual(self.loaded, [])

    async def test_zwave_points_at_the_stub(self):
        result = await self.admin((flow_step("manual", flow_id="z1"), {"type": "create_entry"})).configure_zwave()
        self.assertEqual(result, {"steps": ["manual"]})
        self.assertEqual(self.sent, [("POST", "/api/config/config_entries/flow", {"handler": "zwave_js"}),
                                     ("POST", "/api/config/config_entries/flow/z1", {"url": "ws://zwave-stub:3000"})])
        self.assertEqual(self.loaded, ["zwave_js"])

    async def test_zwave_refusals(self):
        cases = (
            ("zwave_js_flow_unexpected_step", (flow_step("on_supervisor"),)),
            ("zwave_js_flow_unexpected_step", (flow_step("manual", "menu"),)),
            ("zwave_js_flow_unexpected_step", ({"type": "abort", "reason": "already_configured"},)),
            ("zwave_js_flow_not_created", (flow_step("manual"), flow_step("manual", errors={"base": "cannot_connect"}))),
            ("zwave_js_flow_not_created", (flow_step("manual"), {"type": "abort", "reason": "cannot_connect"})),
        )
        for index, (reason, replies) in enumerate(cases):
            with self.subTest(index=index, reason=reason):
                admin = self.admin(replies)
                with self.assertRaisesRegex(Refusal, reason):
                    await admin.configure_zwave()
                self.assertEqual(len(self.sent), len(replies))
                self.assertEqual(self.loaded, [])

    def entries(self, states, domain="zha"):
        admin = object.__new__(lane.CoreAdmin)
        self.polled, states = [], list(states)

        async def core(method, path, body=None):
            self.polled.append((method, path))
            state = states.pop(0) if len(states) > 1 else states[0]
            return [{"domain": "met", "state": "loaded"}, *([{"domain": domain, "state": state}] if state else [])]
        admin.core = core
        return admin

    async def asleep(self, admin, domain):
        slept = []

        async def sleep(seconds):
            slept.append(seconds)
        with patch.object(lane.asyncio, "sleep", sleep):
            try:
                await admin.wait_loaded(domain)
            finally:
                self.slept = slept

    async def test_wait_loaded_polls_until_loaded(self):
        await self.asleep(self.entries(["setup_in_progress", "setup_retry", "loaded"]), "zha")
        self.assertEqual(self.slept, [2, 2])
        self.assertEqual(self.polled, [("GET", "/api/config/config_entries/entry")] * 3)

    async def test_an_entry_that_never_loads_refuses(self):
        with self.assertRaisesRegex(Refusal, "zwave_js_not_loaded_from_stub"):
            await self.asleep(self.entries(["setup_retry"], "zwave_js"), "zwave_js")
        self.assertEqual(len(self.polled), 60)

    async def test_exactly_one_entry(self):
        with self.assertRaisesRegex(AssertionError, "zha_entry_count"):
            await self.asleep(self.entries([None]), "zha")
        admin = object.__new__(lane.CoreAdmin)

        async def two(method, path, body=None):
            return [{"domain": "zha", "state": "loaded"}, {"domain": "zha", "state": "loaded"}]
        admin.core = two
        with self.assertRaisesRegex(AssertionError, "zha_entry_count"):
            await admin.wait_loaded("zha")


@dataclasses.dataclass(frozen=True)
class SyntheticSettings:
    ha_url: str
    ha_token: str
    access_secret: str
    upstream_dashboard_mcp_url: str = ""
    audit_path: str = ""


class ExerciseTests(unittest.IsolatedAsyncioTestCase):
    """``exercise``: the harness, both flows and every running identity before acceptance."""

    URL = "http://192.0.2.7:8123"
    IMAGE = "example.invalid/synthetic-core:2026.11.0"
    DIGEST = "sha256:" + "c" * 64
    MEMORY = "2g"

    async def asyncSetUp(self):
        import real_ha_contract_tests as harness
        (ROOT / ".artifacts").mkdir(exist_ok=True)
        self.run_dir = Path(tempfile.mkdtemp(prefix="hamcp778-", dir=ROOT / ".artifacts")).resolve()
        self.addCleanup(shutil.rmtree, self.run_dir, True)
        (self.run_dir / "zwave.jsonl").write_text(record("controller.get_state") + "\n", encoding="utf-8")
        self.records = {"zwave": self.run_dir / "zwave.jsonl", "zigbee": self.run_dir / "absent.jsonl"}
        self.calls = []
        self.settings = SyntheticSettings(self.URL, TOKEN, SECRET)
        self.observed = {"version": lane.a1.VERSION, "components": ["met", "zwave_js", "zha"]}
        self.containers = {name: {"Image": self.DIGEST, "Config": {"Image": self.IMAGE},
                                  "HostConfig": {"Memory": lane.host.memory_bytes(memory)}}
                           for name, memory in ((lane.CORE, self.MEMORY), (lane.ZWAVE_STUB, lane.STUB_MEMORY),
                                                (lane.ZIGATE_STUB, lane.STUB_MEMORY))}
        test = self

        class Admin:
            def __init__(self, ha_url, token):
                test.calls.append(("admin", ha_url, token))

            async def configure_zwave(self):
                test.calls.append("zwave")
                return {"steps": ["manual"]}

            async def configure_zha(self):
                test.calls.append("zha")
                return {"steps": ["choose_serial_port"]}

            async def core(self, method, path, body=None):
                test.calls.append((method, path))
                return test.observed

        async def bootstrap():
            self.calls.append("bootstrap")
            return TOKEN

        async def ready(client):
            self.calls.append(("ready", client))

        async def run(configured, entry, run_dir, *, mode, expectations, read_stub_records):
            self.calls.append(("run", mode))
            self.run_args = (configured, entry, run_dir, expectations, read_stub_records())
            return {"result": "PASS"}

        for stand_in in (
                patch.object(harness, "HA_URL", self.URL),
                patch.object(harness, "bootstrap_disposable_admin", bootstrap),
                patch.object(harness, "settings", lambda token: self.settings),
                patch.object(harness, "wait_for_runtime_ready", ready),
                patch("ha_mcp_engineering.clients.HomeAssistantRestClient", lambda configured: ("rest", configured)),
                patch.object(lane, "CoreAdmin", Admin),
                patch.object(lane, "inspect_owned", lambda kind, name, run_id: (
                    self.containers.get(name) if (kind, run_id) == ("container", RUN) else None)),
                patch.object(lane.a1, "cached_image", lambda image: self.DIGEST if image == self.IMAGE else None),
                patch.object(acceptance, "run", run)):
            stand_in.start()
            self.addCleanup(stand_in.stop)
        self.harness = harness

    async def exercise(self, mode="local", ha_url=None, **kwargs):
        return await lane.exercise(self.run_dir, {"entry": "synthetic"}, {"spec": "synthetic"}, self.IMAGE, RUN,
                                   self.MEMORY, self.records, ha_url or self.URL, mode=mode, **kwargs)

    async def test_the_pass_shape(self):
        result = await self.exercise()
        configured = replace(self.settings, audit_path=str(self.run_dir / "audit.jsonl"))
        self.assertEqual(self.calls, ["bootstrap", ("ready", ("rest", configured)), ("admin", self.URL, TOKEN),
                                      "zwave", "zha", ("GET", "/api/config"), ("run", "local")])
        self.assertEqual(self.run_args, (configured, {"entry": "synthetic"}, self.run_dir, {"spec": "synthetic"},
                                         {"zwave": [record("controller.get_state")], "zigbee": []}))
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(result["integration_setup"], {"zwave": {"steps": ["manual"]},
                                                       "zigbee": {"steps": ["choose_serial_port"]}})
        self.assertEqual(result["images"], {name: {"image": self.IMAGE, "config_digest": self.DIGEST,
                                                   "memory_bytes": data["HostConfig"]["Memory"]}
                                            for name, data in self.containers.items()})

    async def test_the_mode_is_passed_through(self):
        await self.exercise(mode="ci")
        self.assertEqual(self.calls[-1], ("run", "ci"))

    async def test_another_core_address_refuses_before_bootstrap(self):
        with self.assertRaisesRegex(Refusal, "harness_core_address_mismatch"):
            await self.exercise(ha_url="http://192.0.2.8:8123")
        self.assertEqual(self.calls, [])

    async def test_an_upstream_refuses(self):
        self.settings = SyntheticSettings(self.URL, TOKEN, SECRET, upstream_dashboard_mcp_url="http://192.0.2.9/mcp")
        with self.assertRaisesRegex(Refusal, "upstream_not_expected"):
            await self.exercise()
        self.assertEqual(self.calls, ["bootstrap"])

    async def test_the_running_core_must_be_the_version_with_both_integrations(self):
        for observed in ({"version": "2026.12.2", "components": ["zwave_js", "zha"]},
                         {"version": lane.a1.VERSION, "components": ["zwave_js"]},
                         {"version": lane.a1.VERSION, "components": ["zha"]},
                         {"version": lane.a1.VERSION}):
            with self.subTest(observed=observed):
                self.calls, self.observed = [], observed
                with self.assertRaisesRegex(Refusal, "running_integration_set_mismatch"):
                    await self.exercise()
                self.assertNotIn(("run", "local"), self.calls)

    async def test_the_running_core_must_be_the_version_given_not_the_default(self):
        # R772-09 S11: in CI the release's own version, which need not be the local journal's.
        self.assertNotEqual(lane.a1.VERSION, "2026.12.2")
        self.observed = {"version": "2026.12.2", "components": ["zwave_js", "zha"]}
        result = await self.exercise(mode="ci", version="2026.12.2")
        self.assertEqual((result["result"], self.calls[-1]), ("PASS", ("run", "ci")))
        self.calls, self.observed = [], {"version": lane.a1.VERSION, "components": ["zwave_js", "zha"]}
        with self.assertRaisesRegex(Refusal, "running_integration_set_mismatch"):
            await self.exercise(mode="ci", version="2026.12.2")
        self.assertNotIn(("run", "ci"), self.calls)

    async def test_each_running_container_must_be_the_image_and_memory(self):
        def changed(name, edit):
            data = copy.deepcopy(self.containers)
            edit(data[name])
            return data
        for name in (lane.CORE, lane.ZWAVE_STUB, lane.ZIGATE_STUB):
            cases = (
                ("running_image_mismatch", changed(name, lambda d: d.update(Image="sha256:" + "d" * 64))),
                ("running_image_mismatch", changed(name, lambda d: d["Config"].update(Image="example.invalid/other:1"))),
                ("running_image_mismatch", {k: v for k, v in self.containers.items() if k != name}),
                ("running_container_memory_mismatch", changed(name, lambda d: d["HostConfig"].update(Memory=0))),
                ("running_container_memory_mismatch", changed(name, lambda d: d.pop("HostConfig"))),
            )
            for index, (reason, containers) in enumerate(cases):
                with self.subTest(name=name, index=index, reason=reason):
                    original, self.containers, self.calls = self.containers, containers, []
                    try:
                        with self.assertRaisesRegex(Refusal, reason):
                            await self.exercise()
                    finally:
                        self.containers = original
                    self.assertNotIn(("run", "local"), self.calls)


class Admitted(Exception):
    """Raised in place of the run id: everything before it is the local admission."""


class LocalAdmissionTests(unittest.TestCase):
    """R772-01, the lane's own local admission in _main: a dirty checkout, a disposable name already in
    use, a run directory that is not new under .artifacts/, and a checkout that moved during the resource
    wait each refuse before any container, network or run directory. Every host command is a mock."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / ".artifacts").mkdir()
        (self.root / "outside").mkdir()

    def admit(self, run_dir=None, dirty=False, existing=(), moved=False):
        self.commands, self.verified, self.waited, self.cached = [], [], [], []
        heads = iter(("a" * 40, ("b" if moved else "a") * 40))

        def command(*args, check=True, **_kwargs):
            self.commands.append(args)
            if args[:2] == ("git", "status"):
                return SimpleNamespace(returncode=0, stdout=b" M scripts/x.py\n" if dirty else b"")
            if args[:2] == ("git", "rev-parse"):
                return SimpleNamespace(returncode=0, stdout=(next(heads) + "\n").encode())
            if args[0] == "docker" and args[2] == "inspect":
                return SimpleNamespace(returncode=0 if args[3] in existing else 1, stdout=b"")
            raise AssertionError(f"not an admission command: {args}")

        def wait(path):
            self.waited.append(path)
            return {"admitted": True}
        self.run_dir = run_dir or self.root / ".artifacts" / "run"
        argv = ["--mode", "local", "--pull", "never", "--journal", "j", "--source-archive", "a",
                "--run-dir", str(self.run_dir)]
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "CORE_EVIDENCE_CONTEXT")}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(lane, "ROOT", self.root), \
                patch.object(lane, "command", side_effect=command), \
                patch.object(lane, "verify_stub", side_effect=lambda d, _s: self.verified.append(d) or {}), \
                patch.object(lane.a1, "inputs", return_value=({}, {"contract_fingerprint": "f"}, {})), \
                patch.object(lane.a1, "images", return_value=("core", "fixture")), \
                patch.object(lane.a1, "cached_image", side_effect=self.cached.append), \
                patch.object(lane.resources, "wait_for_admission", side_effect=wait), \
                patch.object(lane, "uuid4", side_effect=Admitted):
            lane._main(argv)

    def refused(self, refusal, **kwargs):
        with self.assertRaises(Refusal) as caught:
            self.admit(**kwargs)
        self.assertEqual(str(caught.exception), refusal)
        self.assertFalse([c for c in self.commands if c[0] == "docker" and c[2] != "inspect"])

    def test_a_clean_checkout_with_free_names_and_a_new_directory_is_admitted(self):
        with self.assertRaises(Admitted):
            self.admit()
        names = [(c[1], c[3]) for c in self.commands if c[0] == "docker"]
        self.assertEqual(names, [("container", lane.CORE), ("container", lane.ZWAVE_STUB),
                                 ("container", lane.ZIGATE_STUB), ("container", lane.SEED),
                                 ("network", lane.NETWORK)])
        self.assertEqual([c[:2] for c in self.commands if c[0] == "git"],
                         [("git", "status"), ("git", "rev-parse"), ("git", "rev-parse")])
        self.assertEqual(self.waited, [self.run_dir / "resource-admission.json"])
        self.assertEqual(stat.S_IMODE(self.run_dir.stat().st_mode), 0o700)
        # R772-09 S04: both local images are confirmed cached; nothing is pulled.
        self.assertEqual(self.cached, ["core", "fixture"])

    def test_a_dirty_checkout_refuses_before_the_stubs_or_any_name(self):
        self.refused("clean_committed_checkout_required", dirty=True)
        self.assertEqual(self.commands, [("git", "status", "--porcelain", "--untracked-files=normal")])
        self.assertEqual((self.verified, self.waited, self.run_dir.exists()), ([], [], False))

    def test_each_disposable_name_already_in_use_refuses(self):
        for name in (lane.CORE, lane.ZWAVE_STUB, lane.ZIGATE_STUB, lane.SEED, lane.NETWORK):
            with self.subTest(name=name):
                self.refused("disposable_name_already_exists", existing=(name,))
                self.assertEqual((self.waited, self.run_dir.exists()), ([], False))

    def test_a_run_directory_that_is_not_new_under_artifacts_refuses(self):
        artifacts = self.root / ".artifacts"
        (artifacts / "link").symlink_to(self.root / "outside")
        for run_dir in (self.root / "outside" / "run", artifacts, artifacts / "link" / "run",
                        self.root / ".artifacts-other" / "run"):
            with self.subTest(run_dir=run_dir):
                self.refused("new_task_artifact_directory_required", run_dir=run_dir)
                self.assertEqual(self.waited, [])
        self.assertEqual(list((self.root / "outside").iterdir()), [])
        (artifacts / "used").mkdir()
        with self.assertRaises(FileExistsError):
            self.admit(run_dir=artifacts / "used")
        self.assertEqual(self.waited, [])

    def test_a_checkout_that_moves_during_the_wait_refuses_before_any_container(self):
        self.refused("checkout_changed_during_admission", moved=True)
        self.assertEqual(self.waited, [self.run_dir / "resource-admission.json"])
        self.assertEqual([c[:2] for c in self.commands if c[0] == "git"][-1], ("git", "rev-parse"))

class CoreSendTests(unittest.IsolatedAsyncioTestCase):
    """The lane's own Core client: a rooted path that no harness route allows is refused before any
    request, and an error status is never returned as a reply. The session is a scripted fake."""

    URL = "http://127.0.0.1:8123"

    async def send(self, path, status=200):
        import lane_session
        import real_ha_contract_tests as harness
        self.requests = []
        requests = self.requests

        class Reply:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return False

            async def json(self):
                return {"reply": True}
        reply = Reply()
        reply.status = status

        class Session(Reply):
            def request(self, method, url, **_kwargs):
                requests.append((method, str(url)))
                return reply
        admin = object.__new__(lane.CoreAdmin)
        admin.ha_url, admin.token = self.URL, "synthetic-token"
        with patch.object(harness, "accepted_lane_core", return_value=self.URL), \
                patch.object(lane_session, "lane_session", lambda **_kwargs: Session()):
            return await admin.core("GET", path)

    async def test_an_allowed_route_answered_with_success_returns_the_reply(self):
        self.assertEqual(await self.send("/api/config/config_entries/entry"), {"reply": True})
        self.assertEqual(self.requests, [("GET", self.URL + "/api/config/config_entries/entry")])

    async def test_a_path_no_harness_route_allows_is_refused_before_any_request(self):
        from harness_send import HarnessRouteError
        for path in ("/api/services/homeassistant/restart", "/api/config/core/restart", "/api/config?x=1"):
            with self.subTest(path=path):
                with self.assertRaises(HarnessRouteError):
                    await self.send(path)
                self.assertEqual(self.requests, [])

    async def test_an_error_status_is_never_returned_as_a_reply(self):
        for status in (400, 401, 404, 500):
            with self.subTest(status=status):
                with self.assertRaises(AssertionError):
                    await self.send("/api/config", status=status)
                self.assertEqual(self.requests, [("GET", self.URL + "/api/config")])


class AssertionsRequiredTests(unittest.TestCase):
    def test_main_refuses_when_assertions_are_compiled_out(self):
        # As core_marketplace_read_local: the refusal is reachable only under -O.
        # No arguments are given, so were it gone, argparse would exit 2 first.
        code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport core_radio_stub_lane_local as lane\n"
                "try:\n    lane._main([])\nexcept lane.Refusal as refusal:\n"
                "    print(__debug__, type(refusal).__name__, *refusal.args)\n")
        for flags, expected in ((("-O",), (0, "False Refusal assertions_required")), ((), (2, ""))):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, "-I", "-B", *flags, "-c", code, str(ROOT / "scripts")],
                                        capture_output=True, text=True, timeout=60, cwd=ROOT)
                self.assertEqual((result.returncode, result.stdout.strip()), expected, result.stderr[-400:])


class SyntheticIdentifierTests(unittest.TestCase):
    """Public repository: every address in the stubs is from the synthetic set."""

    EUI64 = re.compile(r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){7}\b")
    IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

    def test_only_synthetic_addresses(self):
        for directory in (ZWAVE_DIR, ZIGATE_DIR):
            text = (directory / "stub.py").read_text(encoding="utf-8")
            with self.subTest(stub=directory.name):
                for value in self.EUI64.findall(text):
                    self.assertRegex(value.lower(), r"^02:07:78:ff:fe:00:00:0[0-9]$")
                self.assertLessEqual(set(self.IPV4.findall(text)), {"0.0.0.0", "127.0.0.1"})
                self.assertNotRegex(text, r"(?i)\.(?:local|lan|home|internal)\b")


if __name__ == "__main__":
    unittest.main()
