"""HAMCP-778 test-only zwave-js-server stub (the server side of the WebSocket API subset).

Core 2026.12.2 pins zwave-js-server-python 0.75.0 (server schema 52); the
local lane's Core 2026.11.0 pins 0.74.0 (schema 51). The stub offers schemas
51 to 52, so each client takes its own (client.py:174-193 in both). The
handshake follows that client's connect and listen (client.py:200-262): the server's version
message, then initialize, driver.get_log_config and start_listening. The
state carries the keys the client reads with ``[]`` (model/controller and
model/node). The other commands answered are the ones Core's zwave_js setup
sends (components/zwave_js/__init__.py: driver.disable_statistics,
controller.get_provisioning_entries, controller.get_provisioning_entry per
ready node, node.has_device_config_changed) and the
read ``zwave_js/network_status`` sends (api.py:527: controller.get_state).
Test-only; never a product path. aiohttp is imported only to serve.

Every command is recorded. A command the stub has no reply for gets the
server's ``unknown_command`` error and changes nothing. All values are
synthetic; the driver and server versions and node names are disclosure
canaries, which Engineering never copies.
"""

import argparse
import asyncio
import copy
import json
import signal
import sys

MIN_SCHEMA, MAX_SCHEMA = 51, 52
HOME_ID = 0xC0DE0778
DRIVER_VERSION = "15.778.0-hamcp778-canary-driver"
SERVER_VERSION = "3.778.0-hamcp778-canary-server"
NODE_NAME = "HAMCP778-Canary-Node-"
CANARIES = (DRIVER_VERSION, SERVER_VERSION, NODE_NAME)
LOG_CONFIG = {"enabled": True, "level": "info", "logToFile": False, "filename": "", "forceConsole": False}
CONTROLLER_STATISTICS = {"messagesTX": 0, "messagesRX": 0, "messagesDroppedRX": 0, "messagesDroppedTX": 0,
                         "NAK": 0, "CAN": 0, "timeoutACK": 0, "timeoutResponse": 0, "timeoutCallback": 0}
NODE_STATISTICS = {"commandsTX": 0, "commandsRX": 0, "commandsDroppedRX": 0, "commandsDroppedTX": 0,
                   "timeoutResponse": 0}
# (node id, status, ready): NodeStatus 4 alive, 3 dead.
NODES = ((1, 4, True), (7, 4, True), (9, 3, False))


def _node(node_id, status, ready):
    controller = node_id == 1
    return {"nodeId": node_id, "index": 0, "status": status, "ready": ready, "isControllerNode": controller,
            "keepAwake": False, "protocol": 0, "isRouting": True, "isSecure": False, "isListening": True,
            "zwavePlusVersion": None if controller else 2,
            "interviewStage": "Complete" if ready else "ProtocolInfo",
            "name": NODE_NAME + str(node_id), "location": "", "values": [],
            "endpoints": [{"nodeId": node_id, "index": 0, "commandClasses": []}],
            "statistics": dict(NODE_STATISTICS)}


def _controller():
    return {"homeId": HOME_ID, "ownNodeId": 1, "type": 1, "sdkVersion": "7.99.78", "firmwareVersion": "7.99.78",
            "isPrimary": True, "isSUC": True, "isSISPresent": True, "wasRealPrimary": True,
            "isUsingHomeIdFromOtherNetwork": False, "nodeType": 0, "supportsTimers": False,
            "supportsLongRange": False, "isRebuildingRoutes": False, "inclusionState": 0, "rfRegion": 1,
            "status": 0, "statistics": dict(CONTROLLER_STATISTICS)}


def state():
    return {"driver": {"logConfig": dict(LOG_CONFIG), "statisticsEnabled": False},
            "controller": _controller(), "nodes": [_node(*node) for node in NODES]}


REPLIES = {
    "initialize": lambda msg: {},
    "driver.get_log_config": lambda msg: {"config": dict(LOG_CONFIG)},
    "start_listening": lambda msg: {"state": state()},
    "controller.get_state": lambda msg: {"state": _controller()},
    "controller.get_provisioning_entries": lambda msg: {"entries": []},
    "controller.get_provisioning_entry": lambda msg: {},  # no "entry": not pre-provisioned
    "node.has_device_config_changed": lambda msg: {"changed": False},
    "driver.disable_statistics": lambda msg: {},
    "driver.is_statistics_enabled": lambda msg: {"statisticsEnabled": False},
}


def version_message():
    return {"type": "version", "driverVersion": DRIVER_VERSION, "serverVersion": SERVER_VERSION,
            "homeId": HOME_ID, "minSchemaVersion": MIN_SCHEMA, "maxSchemaVersion": MAX_SCHEMA}


def reply(msg, record):
    """The result message for one command, recorded first."""
    command = msg.get("command")
    args = {k: copy.deepcopy(v) for k, v in msg.items() if k not in ("messageId", "command")}
    record({"kind": "command", "command": command, "args": args})
    if command in REPLIES:
        return {"type": "result", "messageId": msg.get("messageId"), "success": True,
                "result": REPLIES[command](msg)}
    return {"type": "result", "messageId": msg.get("messageId"), "success": False,
            "errorCode": "unknown_command", "message": "test stub: no reply for this command"}


async def start(host, port, record):
    from aiohttp import WSMsgType, web

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        record({"kind": "connection", "event": "open"})
        await ws.send_json(version_message())
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            try:
                msg = json.loads(message.data)
            except ValueError:
                record({"kind": "dropped"})
                continue
            if type(msg) is not dict:
                record({"kind": "dropped"})
                continue
            await ws.send_json(reply(msg, record))
        record({"kind": "connection", "event": "close"})
        return ws

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    return runner, runner.addresses[0][1]


async def _serve(args):
    out = open(args.out, "a", encoding="utf-8")

    def record(value):
        out.write(json.dumps(value, sort_keys=True) + "\n")
        out.flush()
    runner, port = await start(args.host, args.port, record)
    stop = asyncio.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, stop.set)
    record({"kind": "listening", "port": port})
    try:
        await stop.wait()
    finally:
        await runner.cleanup()
        out.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--host", default="0.0.0.0")
    asyncio.run(_serve(parser.parse_args(argv)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
