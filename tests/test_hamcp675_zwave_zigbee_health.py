"""HAMCP-675 (2.18 A3): Z-Wave and Zigbee health in ``get_system_health``.

Design ``docs/HAMCP_651_ZWAVE_ZIGBEE_HEALTH_DESIGN.md`` section 8, under the
architect's A3 split (2026-12-14): (a) one ``zwave_js/network_status`` read
for the chosen config entry; (b) ``zwave`` and ``zigbee`` in the radio enum;
(c) the D57 baseline fields (ZHA ``lqi`` and ``rssi`` included), paging and
closed codes; (d) ``ambiguous_entry`` and ``no_integration``. J-A4 (D66b) adds
(e) the public ``entry_id`` input and ``entry_not_found`` and (f) ``entry_id``
once on each radio section. (g), radio metrics on the device tools, moved to
2.19 (HAMCP-776) and has no test here.

Fixtures model Home Assistant Core 2026.12.2 ``zwave_js/api.py``
(``websocket_network_status``, ``require_admin``, ``async_get_entry``:
``not_found``, ``not_loaded``) and ``zha/websocket_api.py``
(``websocket_get_devices``, ``require_admin``; ``zha_device_info``), with
``config_entries/get`` choosing the entry. Every value is synthetic; no live
Home Assistant.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp747_matter_health as a2  # noqa: E402
from tests import test_hamcp747_thread_health as a1  # noqa: E402
from tests.test_hamcp591_native_lists import SECRET  # noqa: E402
from tests.test_hamcp676_core_lease_sends import violations  # noqa: E402
from ha_mcp_engineering import bulk_executor, capabilities  # noqa: E402
from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError, HomeAssistantTimeoutError,
)
from ha_mcp_engineering.native_reads import contracts, radio_health, service  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

HEALTH = contracts.SYSTEM_HEALTH
COMMAND = a1.COMMAND
ENTRIES = "config_entries/get"
ZWAVE = "zwave_js/network_status"
ZHA = "zha/devices"

ZWAVE_ENTRY = "01SYNTHZWAVEENTRY00000000A1"
ZWAVE_ENTRY_B = "01SYNTHZWAVEENTRY00000000B2"
ZHA_ENTRY = "01SYNTHZHAENTRY0000000000C3"
# Values Core returns that are never copied.
WS_URL = "ws://192.0.2.61:3000/synthetic-zwave-server-needle"
DRIVER_VERSION = "15.99.1-synthetic-driver-needle"
EXT_PAN = "dd11ee22ff33aa44"
NWK = "0x7A51"
ZWAVE_CONTROLLER_INTS = ("home_id", "type", "own_node_id", "status", "inclusion_state", "rf_region")
ZWAVE_NODE_INTS = ("status", "highest_security_class", "zwave_plus_version")
ZIGBEE_DEVICE_INTS = ("lqi", "rssi")
HOME_ID = 3_967_100_001


def entry(entry_id, domain, state="loaded", title="Synthetic"):
    return {"entry_id": entry_id, "domain": domain, "title": title, "state": state, "source": "user",
            "supports_options": True, "disabled_by": None}


def ieee(index: int) -> str:
    return f"00:12:4b:00:1c:aa:{index // 256:02x}:{index % 256:02x}"


def zwave_node(node_id, status=4, **values):
    record = {"node_id": node_id, "is_routing": True, "status": status, "is_secure": False, "ready": True,
              "zwave_plus_version": 2, "highest_security_class": None, "is_controller_node": node_id == 1,
              "has_firmware_update_cc": False}
    record.update(values)
    return record


def zwave_network(*nodes, state="connected", **controller):
    nodes = list(nodes) if nodes else [zwave_node(1), zwave_node(2), zwave_node(3, status=3, ready=False)]
    record = {
        "home_id": HOME_ID, "type": 1, "own_node_id": 1, "is_primary": True, "is_suc": True,
        "sdk_version": "7.21.4", "firmware_version": "7.21.4", "status": 0, "inclusion_state": 0,
        "rf_region": 1, "is_rebuilding_routes": False, "supports_long_range": True,
        # Kept by Core, never copied here.
        "manufacturer_id": 134, "product_id": 90, "supported_function_types": [2, 3, 4],
        "nodes": nodes,
    }
    record.update(controller)
    return {"client": {"ws_server_url": WS_URL, "state": state, "driver_version": DRIVER_VERSION,
                       "server_version": "3.0.0", "server_logging_enabled": False},
            "controller": record}


EXPECTED_CONTROLLER = {
    "home_id": HOME_ID, "type": 1, "own_node_id": 1, "is_primary": True, "is_suc": True,
    "sdk_version": "7.21.4", "firmware_version": "7.21.4", "status": 0, "inclusion_state": 0, "rf_region": 1,
    "is_rebuilding_routes": False, "supports_long_range": True,
}


def neighbor(index, **values):
    record = {"device_type": "Router", "rx_on_when_idle": "On", "relationship": "Sibling",
              "extended_pan_id": EXT_PAN, "ieee": ieee(index), "nwk": NWK, "permit_joining": "NotAccepting",
              "depth": "1", "lqi": "180"}
    record.update(values)
    return record


def route(**values):
    record = {"dest_nwk": NWK, "route_status": "Active", "memory_constrained": False,
              "many_to_one": False, "route_record_required": False, "next_hop": NWK}
    record.update(values)
    return record


def zha_device(index, **values):
    record = {
        "ieee": ieee(index), "nwk": NWK, "name": f"SyntheticCo Plug {index}", "user_given_name": None,
        "manufacturer": "SyntheticCo", "model": "Plug", "lqi": 200, "rssi": -60, "available": True,
        "active_coordinator": index == 0, "device_type": "Router", "area_id": None, "quirk_applied": False,
        "signature": {"node_descriptor": "synthetic-signature-needle"},
        "entities": [{"entity_id": f"switch.synthetic_{index}", "name": "Synthetic"}],
        "neighbors": [neighbor(index + 1)],
        "routes": [route()],
    }
    record.update(values)
    return record


def zha_devices(count=3):
    return [zha_device(index, available=index != 2) for index in range(count)]


class RadioSocket(a2.MatterSocket):
    """The two dedicated readers recorded as the command they send."""

    async def _send(self, payload):
        self.calls.append(("command", copy.deepcopy(payload)))
        value = self.values[payload["type"]]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)

    async def read_zwave_network_status(self, entry_id):
        return await self._send({"type": ZWAVE, "entry_id": entry_id})

    async def read_zha_devices(self):
        return await self._send({"type": ZHA})


class RadioBase(a2.MatterBase):
    def setUp(self):
        super().setUp()
        self.socket = RadioSocket(self.values, self.calls, self.per_device)
        self.values.update({ENTRIES: [entry(ZWAVE_ENTRY, "zwave_js"), entry(ZHA_ENTRY, "zha"),
                                      entry("01SYNTHOTHERENTRY000000000D", "hue")],
                            ZWAVE: zwave_network(), ZHA: zha_devices()})

    async def zwave(self, **arguments):
        return await self.read(include_radios=True, radio="zwave", **arguments)

    async def zigbee(self, **arguments):
        return await self.read(include_radios=True, radio="zigbee", **arguments)

    def payloads(self, command):
        return [call[1] for call in self.calls if call[1]["type"] == command]


class GateTests(RadioBase):
    def test_the_radio_enum_and_grammar(self):
        for radio in ("thread", "matter", "zwave", "zigbee"):
            contracts.validate_list_arguments({"include_radios": True, "radio": radio}, HEALTH)
        for arguments in ({"include_radios": True, "radio": "zha"}, {"include_radios": True, "radio": "zwave_js"},
                          {"include_radios": True, "radio": "Zigbee"}, {"include_radios": True, "radio": "z2m"}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError):
                contracts.validate_list_arguments(arguments, HEALTH)

    async def test_nodes_and_cursors_by_radio(self):
        for arguments in ({"include_radios": True, "radio": "thread", "detail": "nodes"},
                          {"include_radios": True, "detail": "nodes"},
                          {"include_radios": True, "radio": "thread", "cursor": "abc"},
                          {"include_radios": True, "cursor": "abc"},
                          {"radio": "zwave"}, {"radio": "zigbee", "cursor": "abc"}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_arguments", **arguments)
        self.assertEqual((self.calls, self.opened), ([], []))
        for radio in ("zwave", "zigbee"):
            for extra in ({}, {"detail": "nodes"}):
                with self.subTest(radio=radio, extra=extra):
                    await self.read(include_radios=True, radio=radio, **extra)

    async def test_a_cursor_for_the_other_radio_is_query_mismatch(self):
        self.values[ZHA] = zha_devices(300)
        first = (await self.zigbee())["radios"]["zigbee"]["devices"]
        self.assertTrue(first["has_more"])
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.zwave(cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.INVALID_CURSOR, "query_mismatch"))
        self.assertEqual(self.calls, [])

    async def test_a_summary_cursor_does_not_continue_nodes(self):
        self.values[ZHA] = zha_devices(300)
        first = (await self.zigbee())["radios"]["zigbee"]["devices"]
        with self.assertRaises(GovernanceError) as error:
            await self.zigbee(detail="nodes", cursor=first["next_cursor"])
        self.assertEqual(error.exception.details["reason"], "query_mismatch")


class ReadsTests(RadioBase):
    async def test_with_no_radio_named_all_four_are_read_and_entries_once(self):
        reply = await self.read(include_radios=True)
        # The read order, pinned (architect, 2.18 A3): the radios in RADIOS order, and
        # config_entries/get once, just before the first radio that needs an entry.
        self.assertEqual(self.sent(), [COMMAND, *a1.RADIO_COMMANDS, a1.MATTER, ENTRIES, ZWAVE, ZHA])
        self.assertEqual(self.opened, [("system_health", *core.RADIO_READS, "matter_topology", "config_entries",
                                        "zwave_network_status", "zha_devices")])
        radios = reply["radios"]
        self.assertEqual(radios["requested"], ["thread", "matter", "zwave", "zigbee"])
        self.assertEqual((radios["zwave"]["outcome"], radios["zigbee"]["outcome"]), ("ok", "ok"))
        # Rows come only with the radio named alone.
        self.assertNotIn("nodes", radios["zwave"])
        self.assertNotIn("devices", radios["zigbee"])
        self.assertEqual(reply["withheld_sections"], [])

    async def test_the_entry_id_comes_from_the_single_entry_and_is_stated_once(self):
        reply = await self.zwave()
        self.assertEqual(self.payloads(ZWAVE), [{"type": ZWAVE, "entry_id": ZWAVE_ENTRY}])
        self.assertEqual(self.sent(), [COMMAND, ENTRIES, ZWAVE])
        self.assertEqual(self.opened, [("system_health", "config_entries", "zwave_network_status")])
        # (f): once per section, never per row.
        self.assertEqual(reply["radios"]["zwave"]["entry_id"], ZWAVE_ENTRY)
        self.assertEqual(json.dumps(reply).count(ZWAVE_ENTRY), 1)
        self.assertEqual(reply["withheld_sections"][0]["domains"], ["matter", "thread", "zha"])

    async def test_a_named_radio_reads_only_its_own(self):
        await self.zigbee()
        self.assertEqual(self.sent(), [COMMAND, ENTRIES, ZHA])
        self.assertEqual(self.payloads(ZHA), [{"type": ZHA}])

    async def test_no_entry_is_no_integration_and_not_a_fault(self):
        self.values[ENTRIES] = [entry("01SYNTHOTHERENTRY000000000D", "hue")]
        reply = await self.read(include_radios=True)
        self.assertEqual(self.sent(), [COMMAND, *a1.RADIO_COMMANDS, a1.MATTER, ENTRIES])
        for radio in ("zwave", "zigbee"):
            with self.subTest(radio):
                section = reply["radios"][radio]
                self.assertEqual((section["outcome"], section["complete"], section["network"],
                                  section["upstream_activity"]),
                                 ("no_integration", False, {"status": "not_read"}, []))
        self.assertEqual(reply["radios"]["outcome"], "ok")
        self.assertNotIn("radios_partial", reply["partial_reasons"])

    async def test_two_entries_are_ambiguous_send_nothing_and_the_other_radio_reads(self):
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js"), entry(ZWAVE_ENTRY_B, "zwave_js", "setup_retry"),
                                entry(ZHA_ENTRY, "zha")]
        reply = await self.read(include_radios=True)
        self.assertEqual(self.sent(), [COMMAND, *a1.RADIO_COMMANDS, a1.MATTER, ENTRIES, ZHA])
        zwave = reply["radios"]["zwave"]
        # The ids are listed so that entry_id can pick one (e).
        self.assertEqual((zwave["outcome"], zwave["entry_id"], zwave["entries"], zwave["network"]),
                         ("ambiguous_entry", None,
                          {"total": 2, "by_state": {"loaded": 1, "setup_retry": 1},
                           "items": [{"entry_id": ZWAVE_ENTRY, "state": "loaded"},
                                     {"entry_id": ZWAVE_ENTRY_B, "state": "setup_retry"}],
                           "truncated": False},
                          {"status": "not_read"}))
        self.assertEqual(reply["radios"]["zigbee"]["outcome"], "ok")
        self.assertEqual(reply["radios"]["outcome"], "partial")
        self.assertIn("radios_partial", reply["partial_reasons"])

    async def test_the_entry_list_is_bounded(self):
        self.values[ENTRIES] = [entry(f"01SYNTHZWAVEENTRY{index:010d}", "zwave_js")
                                for index in range(radio_health.ENTRY_ITEMS + 4)]
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual((zwave["entries"]["total"], len(zwave["entries"]["items"]), zwave["entries"]["truncated"]),
                         (radio_health.ENTRY_ITEMS + 4, radio_health.ENTRY_ITEMS, True))

    async def test_an_entry_state_outside_the_grammar_is_unknown_and_drift(self):
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js", f"Loaded {SECRET}")]
        reply = await self.zwave()
        zwave = reply["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], zwave["entries"]["by_state"], zwave["completeness"]),
                         ("not_loaded", {"unknown": 1}, ["field_drift"]))
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(self.sent(), [COMMAND, ENTRIES])

    async def test_an_unloaded_entry_is_not_loaded_and_sends_nothing(self):
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js", "setup_retry")]
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual(self.sent(), [COMMAND, ENTRIES])
        self.assertEqual((zwave["outcome"], zwave["entry_id"], zwave["entries"]),
                         ("not_loaded", ZWAVE_ENTRY,
                          {"total": 1, "by_state": {"setup_retry": 1},
                           "items": [{"entry_id": ZWAVE_ENTRY, "state": "setup_retry"}], "truncated": False}))

    async def test_an_entries_failure_fails_both_radios_and_sends_no_radio_command(self):
        self.values[ENTRIES] = HomeAssistantTimeoutError()
        reply = await self.read(include_radios=True)
        self.assertEqual(self.sent(), [COMMAND, *a1.RADIO_COMMANDS, a1.MATTER, ENTRIES])
        for radio in ("zwave", "zigbee"):
            self.assertEqual((reply["radios"][radio]["outcome"], reply["radios"][radio]["network"]),
                             ("read_error", {"status": "read_error"}))

    async def test_a_malformed_entry_list_is_a_read_error(self):
        self.values[ENTRIES] = {"entries": []}
        zigbee = (await self.zigbee())["radios"]["zigbee"]
        self.assertEqual((zigbee["outcome"], zigbee["network"]), ("read_error",
                                                                  {"status": "malformed_upstream_response"}))


class ZwaveTests(RadioBase):
    async def test_the_zwave_section(self):
        reply = await self.zwave()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        zwave = reply["radios"]["zwave"]
        self.assertEqual(list(zwave), ["outcome", "source", "entry_id", "read_at", "complete", "completeness",
                                       "withheld_text_count", "network", "nodes", "upstream_activity"])
        self.assertEqual((zwave["outcome"], zwave["source"], zwave["complete"], zwave["completeness"],
                          zwave["withheld_text_count"], zwave["upstream_activity"]),
                         ("ok", "core_websocket", True, [], 0, ["controller_state_read"]))
        self.assertEqual(zwave["read_at"], reply["sources"][-1]["observed_at"])
        self.assertEqual(zwave["network"], {
            "status": "ok", "client_state": "connected", "controller": EXPECTED_CONTROLLER,
            "nodes": {"total": 3, "by_status": {"alive": 2, "dead": 1}, "ready": 2}})
        self.assertEqual(zwave["nodes"]["items"][0], {
            "node_id": 1, "status": 4, "status_name": "alive", "ready": True, "is_routing": True,
            "is_secure": False, "highest_security_class": None, "zwave_plus_version": 2,
            "is_controller_node": True, "has_firmware_update_cc": False})
        self.assertEqual((zwave["nodes"]["returned"], zwave["nodes"]["total"], zwave["nodes"]["has_more"]),
                         (3, 3, False))

    async def test_client_detail_and_unlisted_controller_keys_are_never_copied(self):
        rendered = json.dumps(await self.zwave(detail="nodes"))
        for needle in (WS_URL, DRIVER_VERSION, "ws_server_url", "driver_version", "server_version",
                       "server_logging_enabled", "manufacturer_id", "supported_function_types"):
            with self.subTest(needle):
                self.assertNotIn(needle, rendered)

    async def test_status_names_are_closed(self):
        self.values[ZWAVE] = zwave_network(*(zwave_node(index + 1, status=status)
                                            for index, status in enumerate((0, 1, 2, 3, 4, 7))))
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual([row["status_name"] for row in zwave["nodes"]["items"]],
                         ["unknown", "asleep", "awake", "dead", "alive", "unknown"])
        self.assertEqual(zwave["network"]["nodes"]["by_status"],
                         {"unknown": 2, "alive": 1, "asleep": 1, "awake": 1, "dead": 1})

    async def test_a_disconnected_client_is_controller_offline(self):
        self.values[ZWAVE] = zwave_network(state="disconnected")
        reply = await self.zwave()
        zwave = reply["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], zwave["complete"], zwave["network"]["client_state"]),
                         ("controller_offline", False, "disconnected"))
        self.assertIn("radios_partial", reply["partial_reasons"])

    async def test_codes(self):
        error = lambda code: HomeAssistantApiError(details={"provider_error_code": code})  # noqa: E731
        for value, outcome, status in (
                (error("not_loaded"), "controller_offline", "integration_not_loaded"),
                (error("unknown_command"), "command_unavailable", "command_unavailable"),
                (error("not_found"), "entry_not_found", "entry_not_found"),
                (error("unknown_error"), "read_error", "provider_failure"),
                (HomeAssistantApiError(details={"provider_error_code": "home_assistant_error"}), "read_error",
                 "read_error"),
                (HomeAssistantTimeoutError(), "read_error", "read_error"),
                (AuthorizationError(), "admin_required", "admin_required")):
            with self.subTest(value=value, outcome=outcome):
                self.values[ZWAVE] = value
                zwave = (await self.zwave())["radios"]["zwave"]
                self.assertEqual((zwave["outcome"], zwave["network"], zwave["upstream_activity"]),
                                 (outcome, {"status": status}, []))
                self.assertNotIn("nodes", zwave)

    async def test_admin_required_returns_the_rest(self):
        self.values[ZWAVE] = AuthorizationError()
        self.values[ZHA] = AuthorizationError()
        reply = await self.read(include_radios=True)
        radios = reply["radios"]
        self.assertEqual((radios["zwave"]["outcome"], radios["zigbee"]["outcome"]),
                         ("admin_required", "admin_required"))
        self.assertEqual(radios["thread"]["outcome"], "ok")
        self.assertEqual(radios["outcome"], "partial")
        self.assertEqual(reply["platform"], a1.health_suite.EXPECTED_PLATFORM)

    async def test_every_radio_admin_required_but_absent_ones_is_radios_admin_required(self):
        for command in (*a1.RADIO_COMMANDS, a1.MATTER, ZWAVE):
            self.values[command] = AuthorizationError()
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js")]
        reply = await self.read(include_radios=True)
        self.assertEqual(reply["radios"]["zigbee"]["outcome"], "no_integration")
        self.assertEqual(reply["radios"]["outcome"], "radios_admin_required")
        self.assertEqual(reply["partial_reasons"], ["radios_admin_required"])

    async def test_a_malformed_reply_is_a_read_error(self):
        for value in ({"client": {}, "controller": {"nodes": {}}}, {"controller": {"nodes": []}}, [], None,
                      {"client": {"state": "connected"}, "controller": {"nodes": [1]}}):
            with self.subTest(value=value):
                self.values[ZWAVE] = value
                zwave = (await self.zwave())["radios"]["zwave"]
                self.assertEqual((zwave["outcome"], zwave["network"]),
                                 ("read_error", {"status": "malformed_upstream_response"}))

    async def test_the_node_bound_is_read_error_before_projection(self):
        self.values[ZWAVE] = zwave_network(*(zwave_node(index) for index in range(1, core_reads.ZWAVE_MAX_NODES + 2)))
        with patch.object(radio_health, "prepare_zwave", side_effect=AssertionError("projected")):
            reply = await self.zwave()
        zwave = reply["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], zwave["network"]),
                         ("read_error", {"status": "upstream_response_too_large"}))
        self.assertEqual(reply["sources"][-1]["observed"], core_reads.ZWAVE_MAX_NODES + 1)

    async def test_drift_is_partial_never_coerced(self):
        self.values[ZWAVE] = zwave_network(zwave_node(1), zwave_node(2, status="4", ready="yes"),
                                           rf_region=[1])
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], zwave["completeness"]), ("partial", ["field_drift"]))
        self.assertIsNone(zwave["network"]["controller"]["rf_region"])
        second = zwave["nodes"]["items"][1]
        self.assertEqual((second["status"], second["status_name"], second["ready"]), (None, "unknown", None))

    def test_the_int_fields_are_the_swept_ones(self):
        # The bool-as-int sweep below names every int field; a new one must join it.
        self.assertEqual([key for key, kind in radio_health._ZWAVE_CONTROLLER if kind is int],
                         list(ZWAVE_CONTROLLER_INTS))
        self.assertEqual([key for key, kind in radio_health._ZWAVE_NODE if kind is int], list(ZWAVE_NODE_INTS))

    async def test_a_bool_in_an_int_field_is_drift_never_kept(self):
        # mutA3 typed_coerces: a bool is an int subclass, so only an exact type check refuses it.
        for value in (True, False):
            for key in ZWAVE_CONTROLLER_INTS:
                with self.subTest(value=value, controller=key):
                    self.values[ZWAVE] = zwave_network(**{key: value})
                    zwave = (await self.zwave())["radios"]["zwave"]
                    self.assertIsNone(zwave["network"]["controller"][key])
                    self.assertEqual((zwave["outcome"], zwave["completeness"]), ("partial", ["field_drift"]))
            for key in ZWAVE_NODE_INTS:
                with self.subTest(value=value, node=key):
                    self.values[ZWAVE] = zwave_network(zwave_node(1), zwave_node(2, **{key: value}))
                    zwave = (await self.zwave())["radios"]["zwave"]
                    self.assertIsNone(zwave["nodes"]["items"][1][key])
                    self.assertEqual((zwave["outcome"], zwave["completeness"]), ("partial", ["field_drift"]))

    async def test_a_node_without_an_integer_id_or_claimed_twice_is_dropped(self):
        self.values[ZWAVE] = zwave_network(zwave_node(1), zwave_node("2"), zwave_node(3), zwave_node(3))
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual([row["node_id"] for row in zwave["nodes"]["items"]], [1])
        self.assertEqual(zwave["completeness"], ["duplicate_rows", "malformed_rows"])
        self.assertEqual(zwave["outcome"], "partial")

    async def test_a_negative_or_bool_node_id_is_dropped(self):
        # mutA3 malformed_zwave_kept: node ids are non-negative ints, and a bool is not one.
        for node_id in (-1, True, False):
            with self.subTest(node_id=node_id):
                self.values[ZWAVE] = zwave_network(zwave_node(1), zwave_node(node_id))
                zwave = (await self.zwave())["radios"]["zwave"]
                self.assertEqual([row["node_id"] for row in zwave["nodes"]["items"]], [1])
                self.assertEqual((zwave["outcome"], zwave["completeness"]), ("partial", ["malformed_rows"]))

    async def test_the_server_url_in_kept_text_is_withheld(self):
        # mutA3 ws_url_not_observed: ws_server_url is read only to be observed, so the controller's
        # kept text (its only text) that repeats it is withheld.
        for key in ("firmware_version", "sdk_version"):
            with self.subTest(key=key):
                self.values[ZWAVE] = zwave_network(**{key: f"7.21 {WS_URL}"})
                reply = await self.zwave()
                zwave = reply["radios"]["zwave"]
                self.assertNotIn(WS_URL, json.dumps(reply))
                self.assertIsNone(zwave["network"]["controller"][key])
                self.assertEqual(zwave["withheld_text_count"], 1)

    async def test_kept_text_is_screened(self):
        self.values[ZWAVE] = zwave_network(firmware_version=f"7.21 {SECRET}")
        reply = await self.zwave()
        self.assertNotIn(SECRET, json.dumps(reply))

    async def test_projection_runs_off_the_event_loop(self):
        # HAMCP-801: the projection runs on the bounded bulk pool, so the
        # recording wraps run_bulk and notes the thread each projection ran on.
        threads = []
        real = service.run_bulk

        async def recorded(function, *args, **kwargs):
            def call():
                ran.append(threading.current_thread().name)
                return function(*args, **kwargs)
            ran = []
            result = await real(call)
            threads.append((function, ran[0]))
            return result
        with patch.object(service, "run_bulk", recorded):
            await self.read(include_radios=True, radio="zwave")
            await self.read(include_radios=True, radio="zigbee")
        self.assertEqual([function for function, _ in threads],
                         [radio_health.prepare_zwave, radio_health.prepare_zigbee])
        for _, name in threads:
            self.assertTrue(name.startswith(bulk_executor.BULK_THREAD_PREFIX), name)
            self.assertNotEqual(name, threading.current_thread().name)


class ZigbeeTests(RadioBase):
    async def test_the_zigbee_section(self):
        reply = await self.zigbee()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        zigbee = reply["radios"]["zigbee"]
        self.assertEqual(list(zigbee), ["outcome", "source", "entry_id", "read_at", "complete", "completeness",
                                        "withheld_text_count", "network", "devices", "not_covered",
                                        "upstream_activity"])
        self.assertEqual((zigbee["outcome"], zigbee["complete"], zigbee["not_covered"],
                          zigbee["upstream_activity"]), ("ok", True, ["zigbee2mqtt"], ["device_list_read"]))
        self.assertEqual(zigbee["network"], {"status": "ok", "devices": {
            "total": 3, "availability": {"available": 2, "unavailable": 1, "unknown": 0}}})
        self.assertEqual(zigbee["devices"]["items"][1], {
            "ieee": ieee(1), "name": "SyntheticCo Plug 1", "manufacturer": "SyntheticCo", "model": "Plug",
            "lqi": 200, "rssi": -60, "available": True})

    async def test_nodes_adds_the_coordinator_flag_and_bounded_neighbors(self):
        self.values[ZHA] = [zha_device(0, neighbors=[neighbor(index) for index in range(1, 21)])]
        (row,) = (await self.zigbee(detail="nodes"))["radios"]["zigbee"]["devices"]["items"]
        self.assertTrue(row["active_coordinator"])
        self.assertEqual((row["neighbors"]["total"], row["neighbors"]["truncated"], len(row["neighbors"]["items"])),
                         (20, True, radio_health.ZIGBEE_NEIGHBORS))
        self.assertEqual(row["neighbors"]["items"][0], {"ieee": ieee(1), "relationship": "Sibling",
                                                         "device_type": "Router", "depth": "1", "lqi": "180"})

    async def test_unlisted_fields_are_never_copied(self):
        rendered = json.dumps(await self.zigbee(detail="nodes"))
        for needle in (EXT_PAN, NWK, "synthetic-signature-needle", "switch.synthetic_0", "permit_joining",
                       "rx_on_when_idle", "routes", "user_given_name", "quirk_applied"):
            with self.subTest(needle):
                self.assertNotIn(needle, rendered)

    async def test_codes(self):
        error = lambda code: HomeAssistantApiError(details={"provider_error_code": code})  # noqa: E731
        for value, outcome, status in (
                (error("unknown_error"), "gateway_unavailable", "provider_failure"),
                (error("unknown_command"), "command_unavailable", "command_unavailable"),
                (HomeAssistantTimeoutError(), "read_error", "read_error"),
                (AuthorizationError(), "admin_required", "admin_required")):
            with self.subTest(value=value):
                self.values[ZHA] = value
                zigbee = (await self.zigbee())["radios"]["zigbee"]
                self.assertEqual((zigbee["outcome"], zigbee["network"], zigbee["upstream_activity"]),
                                 (outcome, {"status": status}, []))

    async def test_a_frame_over_the_cap_fails_only_the_zigbee_section(self):
        # A house past the device bound: the frame cap refuses the reply
        # before parsing; the other radios and the rest of the reply return.
        self.values[ZHA] = HomeAssistantApiError(details={"reason": "response_too_large"})
        reply = await self.read(include_radios=True)
        radios = reply["radios"]
        self.assertEqual((radios["zigbee"]["outcome"], radios["zigbee"]["network"], radios["zigbee"]["complete"]),
                         ("read_error", {"status": "upstream_response_too_large"}, False))
        self.assertEqual({name: radios[name]["outcome"] for name in ("thread", "matter", "zwave")},
                         dict.fromkeys(("thread", "matter", "zwave"), "ok"))
        self.assertEqual((radios["outcome"], reply["partial_reasons"]), ("partial", ["radios_partial"]))

    async def test_rows_without_a_valid_ieee_or_claimed_twice_are_dropped(self):
        self.values[ZHA] = [zha_device(0), zha_device(1, ieee="not-an-ieee"), zha_device(2),
                            zha_device(3, ieee=ieee(2).upper())]
        zigbee = (await self.zigbee())["radios"]["zigbee"]
        self.assertEqual([row["ieee"] for row in zigbee["devices"]["items"]], [ieee(0)])
        self.assertEqual((zigbee["outcome"], zigbee["completeness"]),
                         ("partial", ["duplicate_rows", "malformed_rows"]))

    async def test_drift_is_partial_never_coerced(self):
        self.values[ZHA] = [zha_device(0, lqi="200", rssi=None, available="yes", name=7)]
        zigbee = (await self.zigbee())["radios"]["zigbee"]
        (row,) = zigbee["devices"]["items"]
        self.assertEqual((row["lqi"], row["rssi"], row["available"], row["name"]), (None, None, None, None))
        self.assertEqual((zigbee["outcome"], zigbee["completeness"]), ("partial", ["field_drift"]))
        self.assertEqual(zigbee["network"]["devices"]["availability"], {"available": 0, "unavailable": 0,
                                                                         "unknown": 1})

    async def test_a_bool_in_an_int_field_is_drift_never_kept(self):
        # mutA3 typed_coerces, swept to ZHA: lqi and rssi are its only int fields.
        for value in (True, False):
            for key in ZIGBEE_DEVICE_INTS:
                with self.subTest(value=value, device=key):
                    self.values[ZHA] = [zha_device(0, **{key: value})]
                    zigbee = (await self.zigbee())["radios"]["zigbee"]
                    self.assertIsNone(zigbee["devices"]["items"][0][key])
                    self.assertEqual((zigbee["outcome"], zigbee["completeness"]), ("partial", ["field_drift"]))

    async def test_a_neighbor_number_that_is_not_digit_text_is_drift(self):
        # A neighbor's depth and lqi are digit text in zha/devices; a bool or an int is drift.
        for value in (True, 1):
            for key in ("depth", "lqi"):
                with self.subTest(value=value, neighbor=key):
                    self.values[ZHA] = [zha_device(0, neighbors=[neighbor(1, **{key: value})])]
                    zigbee = (await self.zigbee(detail="nodes"))["radios"]["zigbee"]
                    self.assertIsNone(zigbee["devices"]["items"][0]["neighbors"]["items"][0][key])
                    self.assertEqual((zigbee["outcome"], zigbee["completeness"]), ("partial", ["field_drift"]))

    async def test_kept_text_is_screened(self):
        self.values[ZHA] = [zha_device(0, name=f"Plug {SECRET}")]
        reply = await self.zigbee()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertGreater(reply["redaction"]["redacted_field_count"] + reply["radios"]["zigbee"]["withheld_text_count"], 0)

    async def withheld(self, value, device, returned=False):
        # #750/HAMCP750-R1-01 class sweep: an identifier read but never
        # returned is observed, so kept text carrying it is withheld, with or
        # without detail="nodes"; a neighbor's id sits after another neighbor,
        # so observing only the first neighbor is caught.
        for detail in (None, "nodes"):
            with self.subTest(detail=detail):
                self.values[ZHA] = [device]
                reply = await (self.zigbee(detail=detail) if detail else self.zigbee())
                zigbee = reply["radios"]["zigbee"]
                (row,) = zigbee["devices"]["items"]
                if not returned:
                    self.assertNotIn(value, json.dumps(reply))
                self.assertEqual([row[key] for key in ("name", "manufacturer", "model")].count(None), 1)
                self.assertEqual(zigbee["withheld_text_count"], 1)

    async def test_the_device_nwk_in_kept_text_is_withheld(self):
        await self.withheld("0x1D2E", zha_device(0, nwk="0x1D2E", name="Plug 0x1D2E", neighbors=[]))

    async def test_a_neighbor_nwk_in_kept_text_is_withheld(self):
        await self.withheld("0x5E6F", zha_device(0, manufacturer="SyntheticCo 0x5E6F",
                                                  neighbors=[neighbor(1), neighbor(2, nwk="0x5E6F")]))

    async def test_a_route_dest_nwk_in_kept_text_is_withheld(self):
        # #753/HAMCP675-R1-01: route addresses are read, never returned; the
        # route sits after another route, so observing only the first fails.
        await self.withheld("0xBEEF", zha_device(0, name="Kitchen 0xBEEF", neighbors=[],
                                                  routes=[route(), route(dest_nwk="0xBEEF")]))

    async def test_a_route_next_hop_in_kept_text_is_withheld(self):
        await self.withheld("0x00AA", zha_device(0, model="Plug 0x00AA", neighbors=[],
                                                  routes=[route(), route(next_hop="0x00AA")]))

    async def test_an_integer_device_nwk_in_kept_text_is_withheld(self):
        # Core's device_info carries the device NWK as zigpy's integer type,
        # an int in JSON; kept text may carry it in hex or in decimal.
        for text in ("Plug 0x1D2E", "Plug 7470"):
            with self.subTest(text=text):
                await self.withheld(text.split()[1], zha_device(0, nwk=0x1D2E, name=text, neighbors=[]))

    async def test_an_integer_neighbor_nwk_in_kept_text_is_withheld(self):
        await self.withheld("0x3C4D", zha_device(0, manufacturer="SyntheticCo 0x3C4D",
                                                  neighbors=[neighbor(1), neighbor(2, nwk=0x3C4D)]))

    async def test_a_bool_nwk_is_not_an_address(self):
        # A bool is an int to isinstance; it is not an NWK, so it is never
        # observed as "0x0001" or "0x0000" and text carrying those is kept.
        for detail in (None, "nodes"):
            with self.subTest(detail=detail):
                self.values[ZHA] = [zha_device(0, nwk=True, name="Plug 0x0001", model="Hub 0x0000",
                                               neighbors=[neighbor(1), neighbor(2, nwk=False)])]
                reply = await (self.zigbee(detail=detail) if detail else self.zigbee())
                zigbee = reply["radios"]["zigbee"]
                (row,) = zigbee["devices"]["items"]
                self.assertEqual((row["name"], row["model"]), ("Plug 0x0001", "Hub 0x0000"))
                self.assertEqual(zigbee["withheld_text_count"], 0)

    async def test_the_device_ieee_in_kept_text_is_withheld(self):
        # The IEEE address is returned in its own field, never inside text.
        await self.withheld(ieee(0), zha_device(0, name=f"Plug {ieee(0).replace(':', '')}", neighbors=[]),
                            returned=True)

    async def test_a_neighbor_ieee_in_kept_text_is_withheld(self):
        await self.withheld(ieee(2), zha_device(0, model=f"Plug {ieee(2).replace(':', '')}",
                                                neighbors=[neighbor(1), neighbor(2)]), returned=True)

    async def test_a_neighbor_extended_pan_id_in_kept_text_is_withheld(self):
        await self.withheld("aa55bb66cc77dd88", zha_device(0, model="Plug aa55bb66cc77dd88",
                                                            neighbors=[neighbor(1), neighbor(2, extended_pan_id="aa55bb66cc77dd88")]))

    async def test_only_thread_and_matter_carry_the_identifier_policy(self):
        # #753/HAMCP675-R1-02: one parent value cannot be true for four
        # radios; Z-Wave and Zigbee return their own ids and carry none.
        radios = (await self.read(include_radios=True))["radios"]
        self.assertEqual(radios["requested"], ["thread", "matter", "zwave", "zigbee"])
        self.assertNotIn("identifier_policy", radios)
        self.assertEqual({name: radios[name].get("identifier_policy") for name in radios["requested"]},
                         {"thread": "opaque_per_response_v1", "matter": "opaque_per_response_v1",
                          "zwave": None, "zigbee": None})
        self.assertNotIn("identifier_policy", json.dumps((radios["zwave"], radios["zigbee"])))
        (row, *_) = (await self.zigbee())["radios"]["zigbee"]["devices"]["items"]
        self.assertEqual(row["ieee"], ieee(0))

    async def test_only_the_page_text_is_screened_without_rows(self):
        self.values[ZHA] = [zha_device(0, name=f"Plug {SECRET}")]
        reply = await self.read(include_radios=True)
        self.assertEqual(reply["radios"]["zigbee"]["withheld_text_count"], 0)
        self.assertEqual(reply["redaction"]["redacted_field_count"], 0)

    async def test_the_device_bound_is_read_error_before_projection(self):
        self.values[ZHA] = [{"ieee": ieee(index)} for index in range(core_reads.ZHA_MAX_DEVICES + 1)]
        with patch.object(radio_health, "prepare_zigbee", side_effect=AssertionError("projected")):
            zigbee = (await self.zigbee())["radios"]["zigbee"]
        self.assertEqual((zigbee["outcome"], zigbee["network"]),
                         ("read_error", {"status": "upstream_response_too_large"}))

    async def test_no_integration_still_names_zigbee2mqtt_as_not_covered(self):
        self.values[ENTRIES] = []
        zigbee = (await self.zigbee())["radios"]["zigbee"]
        self.assertEqual((zigbee["outcome"], zigbee["not_covered"]), ("no_integration", ["zigbee2mqtt"]))


class PagingTests(RadioBase):
    async def test_zigbee_pages_resume_to_the_end(self):
        self.values[ZHA] = zha_devices(300)
        seen, cursor = [], ""
        for _ in range(5):
            page = (await self.zigbee(**({"cursor": cursor} if cursor else {})))["radios"]["zigbee"]["devices"]
            seen.extend(row["ieee"] for row in page["items"])
            self.assertLessEqual(page["returned"], radio_health.RADIO_PAGE_ROWS)
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(seen, [ieee(index) for index in range(300)])

    async def test_a_changed_device_set_refuses_the_cursor(self):
        self.values[ZHA] = zha_devices(300)
        cursor = (await self.zigbee())["radios"]["zigbee"]["devices"]["next_cursor"]
        self.values[ZHA] = zha_devices(301)
        with self.assertRaises(GovernanceError) as error:
            await self.zigbee(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.STALE_CURSOR)

    async def test_a_changed_value_keeps_the_cursor(self):
        self.values[ZHA] = zha_devices(300)
        cursor = (await self.zigbee())["radios"]["zigbee"]["devices"]["next_cursor"]
        self.values[ZHA][5]["lqi"] = 12
        page = (await self.zigbee(cursor=cursor))["radios"]["zigbee"]["devices"]
        self.assertGreater(page["returned"], 0)

    async def test_zwave_nodes_page_and_the_section_is_partial_until_the_end(self):
        self.values[ZWAVE] = zwave_network(*(zwave_node(index) for index in range(1, 301)))
        reply = await self.zwave()
        zwave = reply["radios"]["zwave"]
        self.assertTrue(zwave["nodes"]["has_more"])
        self.assertEqual((zwave["outcome"], zwave["complete"]), ("ok", False))
        while zwave["nodes"]["has_more"]:
            rest = (await self.zwave(cursor=zwave["nodes"]["next_cursor"]))["radios"]["zwave"]
            self.assertEqual(rest["nodes"]["items"][0]["node_id"], zwave["nodes"]["items"][-1]["node_id"] + 1)
            zwave = rest
        self.assertEqual((zwave["nodes"]["items"][-1]["node_id"], zwave["complete"]), (300, True))

    async def test_a_small_budget_cuts_whole_rows_and_the_cursor_resumes(self):
        full = await self.zigbee()
        size = len(json.dumps(full, separators=(",", ":")))
        # A next_cursor is longer than a row: one byte short leaves one row.
        reply = await self.read(budget=size - 1, include_radios=True, radio="zigbee")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), size - 1)
        zigbee = reply["radios"]["zigbee"]
        page = zigbee["devices"]
        self.assertEqual((page["returned"], page["has_more"], zigbee["complete"]), (1, True, False))
        rest = (await self.zigbee(cursor=page["next_cursor"]))["radios"]["zigbee"]["devices"]
        self.assertEqual([row["ieee"] for row in rest["items"]], [ieee(1), ieee(2)])

    async def test_a_cursor_when_the_read_fails_returns_no_rows(self):
        self.values[ZHA] = zha_devices(300)
        cursor = (await self.zigbee())["radios"]["zigbee"]["devices"]["next_cursor"]
        self.values[ZHA] = AuthorizationError()
        zigbee = (await self.zigbee(cursor=cursor))["radios"]["zigbee"]
        self.assertEqual(zigbee["outcome"], "admin_required")
        self.assertNotIn("devices", zigbee)


class ContractTests(unittest.TestCase):
    def test_the_rows(self):
        status = core.READS["zwave_network_status"]
        self.assertEqual((status.transport, status.command, status.requirement, status.argument),
                         ("websocket", ZWAVE, core.BASIC_WEBSOCKET, core.CONFIG_ENTRY_ID))
        self.assertEqual(core.READS["zha_devices"].command, ZHA)
        self.assertEqual(core.zwave_network_status_payload(ZWAVE_ENTRY), {"type": ZWAVE, "entry_id": ZWAVE_ENTRY})
        for bad in ("", "a" * 65, "01/../x", 7, None):
            with self.subTest(bad=bad), self.assertRaises(core.CoreReadError):
                core.zwave_network_status_payload(bad)
        self.assertEqual(service.RADIO_READS["zwave"], ("config_entries", "zwave_network_status"))
        self.assertEqual(service.RADIO_READS["zigbee"], ("config_entries", "zha_devices"))
        self.assertEqual(service.RADIO_DOMAINS, {"thread": "thread", "matter": "matter", "zwave": "zwave_js",
                                                 "zigbee": "zha"})

    def test_the_codes(self):
        self.assertEqual(core_reads._ZWAVE_NETWORK_CODES, {
            "unknown_command": "command_unavailable", "not_found": "entry_not_found",
            "not_loaded": "integration_not_loaded", "unknown_error": "provider_failure"})
        self.assertEqual(core_reads._ZHA_DEVICES_CODES, {
            "unknown_command": "command_unavailable", "unknown_error": "provider_failure"})
        self.assertEqual(ws_module.ZWAVE_NETWORK_ERROR_CODES, set(core_reads._ZWAVE_NETWORK_CODES))
        self.assertEqual(ws_module.ZHA_DEVICES_ERROR_CODES, set(core_reads._ZHA_DEVICES_CODES))
        for codes in (core_reads._ZWAVE_NETWORK_CODES, core_reads._ZHA_DEVICES_CODES):
            self.assertLessEqual(set(codes.values()), core.UNAVAILABLE_REASONS)

    def test_the_lease_covers_the_sends_and_nothing_else(self):
        opened = [("system_health", "config_entries", "zwave_network_status", "zha_devices")]
        inside = [("command", {"type": command}) for command in (COMMAND, ENTRIES, ZWAVE, ZHA)]
        self.assertEqual(violations("get_system_health", opened, inside), [])
        # The stats fan-out (design section 8 test 10) and every write stay unreachable.
        for command in ("zwave_js/subscribe_node_statistics", "zwave_js/subscribe_controller_statistics",
                        "zwave_js/node_status", "zwave_js/begin_rebuilding_routes", "zwave_js/remove_node",
                        "zha/devices/reconfigure", "zha/topology/update", "zha/network/backups/create",
                        "zha/devices/permit", "zha/network_neighbors"):
            with self.subTest(command):
                self.assertEqual(len(violations("get_system_health", opened, [("command", {"type": command})])), 1)

    def test_the_closed_sets(self):
        self.assertEqual(radio_health.RADIOS, ("thread", "matter", "zwave", "zigbee"))
        self.assertLessEqual({"no_integration", "ambiguous_entry", "not_loaded", "controller_offline",
                              "gateway_unavailable", "command_unavailable", "entry_not_found"},
                             radio_health.RADIO_OUTCOMES)
        self.assertEqual(radio_health.ENTRY_ITEMS, 16)
        self.assertEqual(radio_health.ZWAVE_STATUS_NAMES,
                         {0: "unknown", 1: "asleep", 2: "awake", 3: "dead", 4: "alive"})
        self.assertEqual(radio_health.ZIGBEE_NOT_COVERED, ("zigbee2mqtt",))
        self.assertEqual(core_reads.ZWAVE_MAX_NODES, 4096)
        self.assertEqual(core_reads.ZHA_MAX_DEVICES, 4096)
        self.assertEqual(radio_health.RADIO_PAGE_ROWS, 128)
        self.assertEqual(radio_health.ZIGBEE_NEIGHBORS, 16)

    def test_the_frame_caps(self):
        self.assertEqual(ws_module.ZWAVE_NETWORK_FRAME_BYTES, 4_194_304)
        self.assertEqual(ws_module.ZHA_DEVICES_FRAME_BYTES, 8_388_608)
        self.assertEqual(ws_module.CONFIG_ENTRY_ID.pattern, core.CONFIG_ENTRY_ID.pattern)

    def test_the_catalog_row_does_not_grow(self):
        row = next(row for row in capabilities.CAPABILITY_PROVIDER_MATRIX
                   if row["tool"] == "get_system_health")
        self.assertIn("Z-Wave", row["required_semantics"])
        self.assertLessEqual(len(row["required_semantics"]) + len(row["security_justification"]), 912)
        # #753/HAMCP675-R1-02: the row and the tool description say which
        # radios alias their ids and which keep them, and the page sizes.
        justification = row["security_justification"]
        for claim in ("Thread/Matter device ids per-reply refs", "Z-Wave home/node ids, Zigbee IEEEs",
                      "pages <=16 Matter, <=128 others", "kept text repeats no id"):
            with self.subTest(claim):
                self.assertIn(claim, justification)
        self.assertNotIn("<=16 diagnostics a page", justification)
        # A Zigbee IEEE address is an EUI-64, a MAC-layer address, and it is
        # kept, so the row may deny only other MACs (architect, #753 r2 delta).
        self.assertIn("no TLVs, URLs, IPs, other MACs", justification)
        self.assertNotIn("URLs, MACs", justification)
        description = " ".join(tool_module.get_system_health.__doc__.split())
        self.assertIn("keep the Z-Wave home and node ids and the Zigbee IEEE address; only Thread and "
                      "Matter carry identifier_policy", description)


class ToolTests(RadioBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, a2.ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def health(self, **arguments):
        return json.loads(await tool_module.registered_system_health_tool().run(arguments))

    async def test_zwave_through_the_tool(self):
        response = await self.health(include_radios=True, radio="zwave")
        self.assertEqual(response["data"]["radios"]["zwave"]["outcome"], "ok")

    async def test_zigbee_pages_through_the_tool(self):
        self.values[ZHA] = zha_devices(200)
        first = await self.health(include_radios=True, radio="zigbee")
        page = first["data"]["radios"]["zigbee"]["devices"]
        self.assertTrue(page["has_more"])
        second = await self.health(include_radios=True, radio="zigbee", cursor=page["next_cursor"])
        self.assertFalse(second["data"]["radios"]["zigbee"]["devices"]["has_more"])


class EntryIdTests(RadioBase):
    """(e), J-A4 (D66b): ``entry_id`` picks the config entry (design section 4)."""

    def setUp(self):
        super().setUp()
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js"), entry(ZWAVE_ENTRY_B, "zwave_js"),
                                entry(ZHA_ENTRY, "zha")]

    def test_the_grammar(self):
        contracts.validate_list_arguments({"include_radios": True, "radio": "zwave", "entry_id": ZWAVE_ENTRY},
                                          HEALTH)
        for bad in ("", "a" * 65, "01/../x", "01 SYNTH"):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                contracts.validate_list_arguments({"include_radios": True, "radio": "zwave", "entry_id": bad},
                                                  HEALTH)

    async def test_entry_id_selects_one_of_several(self):
        zwave = (await self.zwave(entry_id=ZWAVE_ENTRY_B))["radios"]["zwave"]
        self.assertEqual(self.payloads(ZWAVE), [{"type": ZWAVE, "entry_id": ZWAVE_ENTRY_B}])
        self.assertEqual((zwave["outcome"], zwave["entry_id"]), ("ok", ZWAVE_ENTRY_B))
        self.assertNotIn("entries", zwave)

    async def test_without_entry_id_several_entries_are_ambiguous(self):
        zwave = (await self.zwave())["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], self.payloads(ZWAVE)), ("ambiguous_entry", []))

    async def test_an_entry_id_in_no_requested_list_is_entry_not_found_and_sends_nothing(self):
        for arguments in ({"radio": "zwave", "entry_id": "01SYNTHNOSUCHENTRY0000000E"},
                          {"radio": "zwave", "entry_id": ZHA_ENTRY}):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                zwave = (await self.read(include_radios=True, **arguments))["radios"]["zwave"]
                self.assertEqual((zwave["outcome"], zwave["entry_id"], zwave["network"]),
                                 ("entry_not_found", None, {"status": "not_read"}))
                self.assertEqual(zwave["entries"]["total"], 2)
                self.assertEqual(self.sent(), [COMMAND, ENTRIES])

    async def test_an_entry_id_on_the_other_radio_leaves_a_single_entry_selected(self):
        self.values[ENTRIES] = [entry(ZWAVE_ENTRY, "zwave_js"), entry(ZHA_ENTRY, "zha")]
        reply = await self.read(include_radios=True, entry_id=ZHA_ENTRY)
        radios = reply["radios"]
        self.assertEqual((radios["zwave"]["outcome"], radios["zwave"]["entry_id"]), ("ok", ZWAVE_ENTRY))
        self.assertEqual((radios["zigbee"]["outcome"], radios["zigbee"]["entry_id"]), ("ok", ZHA_ENTRY))

    async def test_core_not_found_is_entry_not_found(self):
        self.values[ZWAVE] = HomeAssistantApiError(details={"provider_error_code": "not_found"})
        zwave = (await self.zwave(entry_id=ZWAVE_ENTRY))["radios"]["zwave"]
        self.assertEqual((zwave["outcome"], zwave["network"], zwave["entry_id"]),
                         ("entry_not_found", {"status": "entry_not_found"}, ZWAVE_ENTRY))

    async def test_entry_id_is_refused_for_thread_matter_and_without_include_radios(self):
        for arguments in ({"include_radios": True, "radio": "thread", "entry_id": ZWAVE_ENTRY},
                          {"include_radios": True, "radio": "matter", "entry_id": ZWAVE_ENTRY},
                          {"radio": "zwave", "entry_id": ZWAVE_ENTRY}, {"entry_id": ZWAVE_ENTRY}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_arguments", **arguments)
        self.assertEqual((self.calls, self.opened), ([], []))

    async def test_the_cursor_is_bound_to_the_entry_id(self):
        self.values[ZWAVE] = zwave_network(*(zwave_node(index) for index in range(1, 301)))
        cursor = (await self.zwave(entry_id=ZWAVE_ENTRY))["radios"]["zwave"]["nodes"]["next_cursor"]
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.zwave(entry_id=ZWAVE_ENTRY_B, cursor=cursor)
        self.assertEqual(error.exception.details["reason"], "query_mismatch")
        self.assertEqual(self.calls, [])
        page = (await self.zwave(entry_id=ZWAVE_ENTRY, cursor=cursor))["radios"]["zwave"]["nodes"]
        self.assertGreater(page["returned"], 0)


class TransportPeer(a2.TopologyPeer):
    pass


class TransportTests(a2.TopologyTransportTests):
    async def test_one_network_status_command_for_the_entry(self):
        result = zwave_network()
        peer = TransportPeer({"success": True, "result": result})
        client = await self.serve(peer)
        self.assertEqual(await client.read_zwave_network_status(ZWAVE_ENTRY), result)
        self.assertEqual(peer.received, [{"id": 1, "type": ZWAVE, "entry_id": ZWAVE_ENTRY}])

    async def test_one_devices_command(self):
        result = zha_devices()
        peer = TransportPeer({"success": True, "result": result})
        client = await self.serve(peer)
        self.assertEqual(await client.read_zha_devices(), result)
        self.assertEqual(peer.received, [{"id": 1, "type": ZHA}])

    async def test_a_result_of_the_wrong_kind_is_malformed(self):
        for read, result in ((lambda client: client.read_zwave_network_status(ZWAVE_ENTRY), []),
                             (lambda client: client.read_zha_devices(), {})):
            with self.subTest(result=result):
                client = await self.serve(TransportPeer({"success": True, "result": result}))
                with self.assertRaises(HomeAssistantApiError) as error:
                    await read(client)
                self.assertNotIn("provider_error_code", error.exception.details)

    async def test_kept_codes_and_no_message_text(self):
        for read, code, kept in (
                (lambda client: client.read_zwave_network_status(ZWAVE_ENTRY), "not_loaded", True),
                (lambda client: client.read_zwave_network_status(ZWAVE_ENTRY), "not_found", True),
                (lambda client: client.read_zwave_network_status(ZWAVE_ENTRY), "unknown_error", True),
                (lambda client: client.read_zwave_network_status(ZWAVE_ENTRY), "home_assistant_error", False),
                (lambda client: client.read_zha_devices(), "unknown_error", True),
                (lambda client: client.read_zha_devices(), "not_loaded", False)):
            with self.subTest(code=code):
                client = await self.serve(TransportPeer({"success": False,
                                                         "error": {"code": code, "message": "synthetic"}}))
                with self.assertRaises(HomeAssistantApiError) as error:
                    await read(client)
                self.assertEqual(error.exception.details.get("provider_error_code") == code, kept)
                self.assertNotIn("synthetic", json.dumps(error.exception.details))

    async def test_frames_over_the_caps_are_refused(self):
        for constant, read, result in (
                ("ZWAVE_NETWORK_FRAME_BYTES", lambda client: client.read_zwave_network_status(ZWAVE_ENTRY),
                 zwave_network(*(zwave_node(index) for index in range(1, 60)))),
                ("ZHA_DEVICES_FRAME_BYTES", lambda client: client.read_zha_devices(), zha_devices(30))):
            with self.subTest(constant), patch.object(ws_module, constant, 4096):
                client = await self.serve(TransportPeer({"success": True, "result": result}))
                with self.assertRaises(HomeAssistantApiError) as error:
                    await read(client)
                self.assertEqual(error.exception.details.get("reason"), "response_too_large")

    async def test_an_invalid_entry_id_connects_nowhere(self):
        peer = TransportPeer({"success": True, "result": {}})
        client = await self.serve(peer)
        for bad in ("", "01/../x", 7):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                await client.read_zwave_network_status(bad)
        self.assertEqual(peer.received, [])


# The inherited Matter transport tests run in their own module, not again here.
for _name in [name for name in vars(a2.TopologyTransportTests) if name.startswith("test_")]:
    setattr(TransportTests, _name, None)


if __name__ == "__main__":
    unittest.main()
