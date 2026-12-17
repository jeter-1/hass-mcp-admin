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
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import struct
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
            "r1_canaries_pending": lambda s: s.update(canaries=s["canaries"][:2]),
            "r1_expectations_incomplete": lambda s: s["expected"].pop("zigbee"),
            "r1_expectations_incomplete ": lambda s: s["expected"]["zwave"].pop("network"),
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


# --- The acceptance step on a synthetic Core client; never Core evidence. ---

ZIGBEE_EXPECTED = {"entry_domain": "zha",
                   "network": {"status": "ok", "devices": {"total": 3, "availability": {
                       "available": 3, "unavailable": 0, "unknown": 0}}},
                   "upstream_activity": ["device_list_read"]}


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
        self.expected = {"zwave": spec["expected"]["zwave"], "zigbee": ZIGBEE_EXPECTED}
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
                await self.step(radio, expected=ZIGBEE_EXPECTED)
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
