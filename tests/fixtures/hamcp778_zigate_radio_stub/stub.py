"""HAMCP-778 test-only ZiGate radio stub (the radio side of the serial protocol, over TCP).

Core 2026.12.2 pins zha 2.5.2, which pins zigpy-zigate 0.14.0. The framing
follows that version's uart.py: send (36-46), data_received (48-81),
unescape (83-94), escape (96-103) and checksum (105-113). Replies follow
api.py RESPONSES (90-135) and the reads zigbee/application.py makes in
connect (42-62) and load_network_info (82-142). Test-only; never a product
path. Stdlib only, so it runs under ``python3 -I`` in the Core image.

Every command gets a Success status for it (api.py STATUS 0x8000: status,
sequence, packet type), then its reply where the client waits for one. A
command the stub has no reply for gets the status only, and is recorded like
every other. A raw APS request (0x0530) carrying a ZDO Node_Desc, Active_EP
or Simple_Desc request to the coordinator itself is answered with the
coordinator's own reply as a data indication (0x8002), as zigpy's startup
interview of the coordinator expects; every other raw APS request gets the
status only. Bytes that are not a valid host frame (another radio's probe,
as ZHA's detection sends them) are dropped, recorded, and never close the
connection.

The network is formed (a non-zero extended PAN id and coordinator NWK 0x0000)
so the client loads it rather than forming one; a lane that sees erase,
start-network, extended PAN id or channel mask commands formed a network and
fails. All values are synthetic: the addresses are locally administered
EUI-64s, and the network key and extended PAN id are disclosure canaries
that must never appear in a tool reply.
"""

import argparse
import asyncio
import json
import signal
import struct
import sys

START, ESCAPE, END = 0x01, 0x02, 0x03
STATUS = 0x8000
LQI = 0xC8
VERSION = (0x0005, 0x0321)  # firmware 3.21, the version zigbee/application.py:59 asks for
COORDINATOR_NWK = 0x0000
COORDINATOR_IEEE = "02:07:78:ff:fe:00:00:00"
DEVICE_IEEES = ("02:07:78:ff:fe:00:00:01", "02:07:78:ff:fe:00:00:02")
PAN_ID = 0x7781
EXTENDED_PAN_ID = 0x0778DEADBEEF0778
CHANNEL = 15
NETWORK_KEY_HEX = "778c0ffee0dd5eed778c0ffee0dd5eed"


def _pairs(hex_text):
    return ":".join(hex_text[i:i + 2] for i in range(0, len(hex_text), 2))


CANARIES = (NETWORK_KEY_HEX, _pairs(NETWORK_KEY_HEX), "%016x" % EXTENDED_PAN_ID, _pairs("%016x" % EXTENDED_PAN_ID))


def _ieee(text):
    return bytes.fromhex(text.replace(":", ""))  # zigpy-zigate's EUI64 is sent in display order


def _xor(*parts):
    chk = 0
    for part in parts:
        for b in part:
            chk ^= b
    return chk


def _escape(data):
    out = bytearray()
    for b in data:
        out += bytes([ESCAPE, b ^ 0x10]) if b < 0x10 else bytes([b])
    return bytes(out)


def _unescape(data):
    out, flip = bytearray(), False
    for b in data:
        if flip:
            flip = False
            out.append(b ^ 0x10)
        elif b == ESCAPE:
            flip = True
        else:
            out.append(b)
    return bytes(out)


def encode(cmd, data):
    """One radio-to-host frame: the length counts the trailing LQI byte, and
    the checksum covers the header, the LQI and the data (uart.py:66-75)."""
    head = struct.pack("!HH", cmd, len(data) + 1)
    body = head + bytes([_xor(head, bytes([LQI]), data)]) + data + bytes([LQI])
    return bytes([START]) + _escape(body) + bytes([END])


class Decoder:
    """Host-to-radio frames from a byte stream; ``dropped`` counts invalid ones."""

    def __init__(self):
        self.buffer = b""
        self.dropped = 0

    def feed(self, data):
        self.buffer += data
        frames = []
        while (end := self.buffer.find(bytes([END]))) >= 0:
            start = self.buffer.rfind(bytes([START]), 0, end)
            raw = self.buffer[start + 1:end] if start >= 0 else None
            self.buffer = self.buffer[end + 1:]
            frame = self._frame(raw)
            if frame is None:
                self.dropped += 1
            else:
                frames.append(frame)
        return frames

    @staticmethod
    def _frame(raw):
        if raw is None:
            return None
        body = _unescape(raw)
        if len(body) < 5:
            return None
        cmd, length, checksum = struct.unpack("!HHB", body[:5])
        data = body[5:]
        if length != len(data) or _xor(body[:4], data) != checksum:
            return None
        return cmd, data


def _network_state():
    return struct.pack("!H8sHQB", COORDINATOR_NWK, _ieee(COORDINATOR_IEEE), PAN_ID, EXTENDED_PAN_ID, CHANNEL)


def _devices():
    return b"".join(struct.pack("!BH8sBB", index, 0x7782 + index, _ieee(ieee), 1, LQI)
                    for index, ieee in enumerate(DEVICE_IEEES))


# Command id -> (reply id, reply data). api.py CommandId / ResponseId.
REPLIES = {
    0x0010: lambda data: (0x8010, struct.pack("!HH", *VERSION)),          # GET_VERSION -> VERSION_LIST
    0x0009: lambda data: (0x8009, _network_state()),                      # NETWORK_STATE_REQ -> NETWORK_STATE_RSP
    0x0054: lambda data: (0x8054, bytes.fromhex(NETWORK_KEY_HEX)),        # GET_NETWORK_KEY -> GET_NETWORK_KEY_LIST
    0x0015: lambda data: (0x8015, _devices()),                            # GET_DEVICES_LIST -> GET_DEVICES_LIST_RSP
    0x0017: lambda data: (0x8017, struct.pack("!I", 0)),                  # GET_TIMESERVER -> GET_TIMESERVER_LIST
    0x0806: lambda data: (0x8806, (data or b"\x3f")[:1]),                 # AHI_SET_TX_POWER -> AHI_SET_TX_POWER_RSP
    0x0012: lambda data: (0x0302, b"\x00"),                               # ERASE_PERSISTENT_DATA -> PDM_LOADED
}


SEND_RAW_APS_DATA_PACKET = 0x0530
DATA_INDICATION = 0x8002
NWK_MODES = (0x02, 0x07)  # AddressMode NWK, NWK_NO_ACK
_COORDINATOR = struct.pack("!BH", 0x02, COORDINATOR_NWK)  # zigpy-zigate Address: mode, NWK


def _descriptor_rsp(tsn, descriptor):
    return bytes([tsn, 0]) + struct.pack("<H", COORDINATOR_NWK) + descriptor


# The coordinator's own ZDO replies (zigpy zdo/types.py; little-endian, TSN
# first): logical type coordinator on 2.4 GHz with a synthetic manufacturer
# code; one endpoint, 1, with no clusters, so no Basic cluster to read.
ZDO_REPLIES = {
    0x0002: lambda tsn: _descriptor_rsp(tsn, struct.pack("<BBBHBHHHB", 0x00, 0x40, 0x8F, 0x0778, 0x50,
                                                          0x00A0, 0x0000, 0x00A0, 0x00)),  # Node_Desc
    0x0005: lambda tsn: _descriptor_rsp(tsn, b"\x01\x01"),                                     # Active_EP
    0x0004: lambda tsn: _descriptor_rsp(tsn, bytes([8]) + struct.pack("<BHHBBB", 1, 0x0104, 0x0005,
                                                                           0, 0, 0)),          # Simple_Desc
}


def _coordinator_zdo(data):
    """The DATA_INDICATION answering a ZDO request to the coordinator, else None.

    The body is api.py COMMANDS[SEND_RAW_APS_DATA_PACKET]: mode, NWK, source
    and destination endpoints, cluster, profile, security, radius, then the
    length-prefixed ZDO frame."""
    if len(data) < 12:
        return None
    mode, nwk, _src_ep, dst_ep, cluster, profile, _security, _radius, length = struct.unpack("!BHBBHHBBB",
                                                                                           data[:12])
    zdo = data[12:12 + length]
    if (mode not in NWK_MODES or nwk != COORDINATOR_NWK or dst_ep != 0 or profile != 0
            or cluster not in ZDO_REPLIES or len(zdo) != length or not zdo):
        return None
    return DATA_INDICATION, (struct.pack("!BHHBB", 0, 0x0000, cluster ^ 0x8000, 0, 0)
                             + _COORDINATOR + _COORDINATOR + ZDO_REPLIES[cluster](zdo[0]))


class ZigateStub:
    def __init__(self, record):
        self.record = record
        self.seq = 0

    def handle(self, cmd, data):
        self.record({"kind": "command", "command": "0x%04x" % cmd, "args": data.hex()})
        replies = [(STATUS, struct.pack("!BBH", 0, self.seq, cmd))]
        self.seq = (self.seq + 1) % 256
        if cmd in REPLIES:
            replies.append(REPLIES[cmd](data))
        elif cmd == SEND_RAW_APS_DATA_PACKET and (indication := _coordinator_zdo(data)):
            replies.append(indication)
        return replies


class _Radio(asyncio.Protocol):
    def __init__(self, stub):
        self.stub = stub
        self.decoder = Decoder()
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport
        self.stub.record({"kind": "connection", "event": "open"})

    def data_received(self, data):
        before = self.decoder.dropped
        for cmd, payload in self.decoder.feed(data):
            for reply in self.stub.handle(cmd, payload):
                self.transport.write(encode(*reply))
        for _ in range(self.decoder.dropped - before):
            self.stub.record({"kind": "dropped"})

    def connection_lost(self, exc):
        self.stub.record({"kind": "connection", "event": "close"})


async def start(host, port, record):
    stub = ZigateStub(record)
    return await asyncio.get_running_loop().create_server(lambda: _Radio(stub), host, port)


async def _serve(args):
    out = open(args.out, "a", encoding="utf-8")

    def record(value):
        out.write(json.dumps(value, sort_keys=True) + "\n")
        out.flush()
    server = await start(args.host, args.port, record)
    stop = asyncio.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, stop.set)
    record({"kind": "listening", "port": server.sockets[0].getsockname()[1]})
    try:
        await stop.wait()
    finally:
        server.close()
        await server.wait_closed()
        out.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--host", default="0.0.0.0")
    asyncio.run(_serve(parser.parse_args(argv)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
