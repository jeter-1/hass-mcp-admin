"""HAMCP-747 (2.18 A2): Matter health in ``get_system_health``.

Ruling 2026-12-14 on Builder A's design note: E0 plain Core websocket reads
only (``core.basic_websocket_read``) and every send inside the tool's lease;
E3 no watch (``refresh`` false, one read, no subscription); E4
``detail="nodes"`` pages at most 16 nodes; E5 partitions are derived from the
reported Thread links (``derived_from_links``), never Thread partition ids.

Fixtures model Home Assistant Core 2026.12.2 ``matter/api.py``
(``matter/network_topology``, ``require_admin``; ``not_supported`` for a
Matter Server schema below 13) and ``matter/node_diagnostics``, with
matter-python-client's ``NetworkNode`` shape from
``tests/test_hamcp231_thread_matter_topology.py``. Every value is synthetic;
no live Home Assistant.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from tests import test_hamcp231_thread_matter_topology as t231  # noqa: E402
from tests import test_hamcp747_thread_health as a1  # noqa: E402
from tests.test_hamcp591_native_lists import ID_SECRET, SECRET  # noqa: E402
from tests.test_hamcp676_core_lease_sends import violations  # noqa: E402
from ha_mcp_engineering import thread_matter_topology as topology  # noqa: E402
from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError, HomeAssistantUnavailableError,
)
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, radio_health, service  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

HEALTH = contracts.SYSTEM_HEALTH
COMMAND = a1.COMMAND
MATTER = a1.MATTER
DIAGNOSTICS = "matter/node_diagnostics"
node, link = t231.node, t231.link

# Synthetic LAN identifiers: never returned.
PAN_A = "1111222233334444"
PAN_B = "5555666677778888"
XA_BR_A = "1A2B3C4D5E6F7081"
XA_BR_B = "1A2B3C4D5E6F7082"
MAC = "02:00:5E:47:47:01"
IPV4 = "192.0.2.147"
FABRIC_ID = 9_847_201
# A Thread mesh-local address and a diagnostics network name (#750/HAMCP750-R1-01).
THREAD_IP = "fd11:2233:4455:6677:8899:aabb:ccdd:ee01"
DIAG_NETWORK = "DiagNetName99"
# Ruling on the #750 r1 non-author pass: more addresses, a string fabric id
# and a MAC the projection rejects.
THREAD_IP_OTHER = "fd11:2233:4455:6677:8899:aabb:ccdd:ee02"
THREAD_IP_THIRD = "fd11:2233:4455:6677:8899:aabb:ccdd:ee03"
THREAD_IP_FOURTH = "fd11:2233:4455:6677:8899:aabb:ccdd:ee04"
STRING_FABRIC_ID = "SynthFabricA7"
MALFORMED_MAC = "SynthMacZZ99"
LATER_FABRIC_ID = 5_550_123
LATER_STRING_FABRIC_ID = "SynthFabricB8"
# Carried by no other node on the page (they all keep FABRIC_ID).
FIRST_FABRIC_ID = 7_310_446


def device(index: int) -> str:
    return f"{index:032x}"


def home() -> dict:
    """Two Thread groups on different PANs, a cross-PAN link that joins
    nothing, an isolated Thread node, a Wi-Fi node and a commissioned node
    with no HA device."""

    return {
        "collected_at": 1_793_000_000_000,
        "nodes": [
            node(f"br_{XA_BR_A}", "border_router", "thread", ext_address=XA_BR_A, ext_pan_id=PAN_A,
                 role="leader", available=True, vendor_name="Synthetic BR"),
            node("1", "matter", "thread", node_id=1, role="router", available=True, ext_pan_id=PAN_A,
                 ha_device_id=device(1), vendor_name="Synthetic Lights", model_name="Bulb"),
            node("2", "matter", "thread", node_id=2, role="end_device", available=False, ext_pan_id=PAN_A,
                 ha_device_id=device(2)),
            node(f"br_{XA_BR_B}", "border_router", "thread", ext_address=XA_BR_B, ext_pan_id=PAN_B,
                 role="leader", available=True),
            node("3", "matter", "thread", node_id=3, role="end_device", available=True, ext_pan_id=PAN_B,
                 ha_device_id=device(3)),
            node("4", "matter", "thread", node_id=4, role="end_device", ext_pan_id=PAN_A),
            node("5", "matter", "wifi", node_id=5, available=True, ha_device_id=device(5)),
        ],
        "connections": [
            link("1", f"br_{XA_BR_A}"),
            link("2", "1", strength="medium"),
            link("3", f"br_{XA_BR_B}", strength="weak"),
            link("2", "3", strength="weak"),  # different PANs: joins nothing
        ],
    }


def chain(count: int) -> dict:
    """One border router and ``count`` Thread nodes, each linked to the
    one before; every node has an HA device."""

    nodes = [node(f"br_{XA_BR_A}", "border_router", "thread", ext_address=XA_BR_A, ext_pan_id=PAN_A,
                  role="leader", available=True)]
    connections = []
    previous = f"br_{XA_BR_A}"
    for index in range(1, count + 1):
        nodes.append(node(str(index), "matter", "thread", node_id=index, role="router", available=True,
                          ext_pan_id=PAN_A, ha_device_id=device(index)))
        connections.append(link(str(index), previous))
        previous = str(index)
    return {"collected_at": 1_793_000_000_000, "nodes": nodes, "connections": connections}


def fabric(index=1, **values):
    return {"fabric_index": index, "fabric_id": FABRIC_ID, "vendor_id": 4874,
            "vendor_name": "SyntheticCo", "fabric_label": "Home", **values}


def diagnostics(network_type="thread", **values):
    record = {
        "node_id": 1, "network_type": network_type, "node_type": "routing_end_device",
        "network_name": "Synthetic Mesh", "ip_adresses": [], "mac_address": MAC, "available": True,
        "active_fabrics": [fabric()], "active_fabric_index": 1,
    }
    record.update(values)
    return record


class MatterSocket(a1.ThreadSocket):
    """``matter/node_diagnostics`` answers per device id; everything else as A1."""

    def __init__(self, values, calls, per_device):
        super().__init__(values, calls)
        self.per_device = per_device

    async def command(self, payload):
        if payload["type"] != DIAGNOSTICS:
            return await super().command(payload)
        self.calls.append(("command", copy.deepcopy(payload)))
        value = self.per_device.get(payload["device_id"], diagnostics())
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)


class MatterBase(a1.ThreadBase):
    def setUp(self):
        super().setUp()
        self.per_device: dict = {}
        self.socket = MatterSocket(self.values, self.calls, self.per_device)
        self.values[MATTER] = home()
        self.codec = CursorCodec(HEALTH.name)
        self.clock = None

    async def read(self, budget=a1.health_suite.BUDGET, factory=None, **arguments):
        request = contracts.validate_list_arguments(arguments, HEALTH)
        extra = {"monotonic": self.clock} if self.clock else {}
        return await service.get_system_health(request, session_factory=factory or self.factory,
                                               known_secrets=(SECRET, ID_SECRET), budget=budget,
                                               codec=self.codec, **extra)

    async def matter(self, **arguments):
        return await self.read(include_radios=True, radio="matter", **arguments)

    async def nodes(self, **arguments):
        return await self.matter(detail="nodes", **arguments)

    def diagnosed(self):
        return [call[1]["device_id"] for call in self.calls if call[1]["type"] == DIAGNOSTICS]


class GateTests(MatterBase):
    async def test_detail_and_cursor_need_include_radios(self):
        for arguments in ({"detail": "summary"}, {"detail": "nodes"}, {"cursor": "abc"},
                          {"radio": "matter", "detail": "nodes", "include_radios": False}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_arguments", **arguments)
        self.assertEqual((self.calls, self.opened), ([], []))

    async def test_nodes_needs_radio_matter_and_a_cursor_needs_nodes(self):
        for arguments in ({"include_radios": True, "detail": "nodes"},
                          {"include_radios": True, "radio": "thread", "detail": "nodes"},
                          {"include_radios": True, "radio": "matter", "cursor": "abc"},
                          {"include_radios": True, "radio": "matter", "detail": "summary", "cursor": "abc"},
                          {"include_radios": True, "cursor": "abc"}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_arguments", **arguments)
        self.assertEqual((self.calls, self.opened), ([], []))

    def test_the_argument_grammar(self):
        for arguments in ({"include_radios": True, "detail": "Nodes"}, {"include_radios": True, "detail": ""},
                          {"include_radios": True, "detail": ["nodes"]},
                          {"include_radios": True, "cursor": "a b"}, {"include_radios": True, "cursor": 5},
                          {"include_radios": True, "cursor": "a" * 2049}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError):
                contracts.validate_list_arguments(arguments, HEALTH)

    async def test_a_forged_cursor_is_refused_before_any_read(self):
        with self.assertRaises(GovernanceError) as error:
            await self.nodes(cursor="Zm9yZ2Vk.Zm9yZ2Vk")
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual((self.calls, self.opened), ([], []))

    async def test_a_cursor_for_another_query_is_query_mismatch(self):
        cursor = self.codec.encode({"v": 1, "q": self.codec.fingerprint({"radio": "thread"}), "o": 16,
                                    "s": "0" * 32})
        with self.assertRaises(GovernanceError) as error:
            await self.nodes(cursor=cursor)
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.INVALID_CURSOR, "query_mismatch"))
        self.assertEqual(self.calls, [])


class SummaryTests(MatterBase):
    async def test_the_summary_sends_one_read_with_refresh_false_only(self):
        reply = await self.matter()
        self.assertEqual(self.sent(), [COMMAND, MATTER])
        self.assertEqual(self.opened, [("system_health", "matter_topology")])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        self.assertEqual(reply["withheld_sections"][0]["domains"], ["thread", "zha", "zwave_js"])
        self.assertNotIn("nodes", reply["radios"]["matter"])

    async def test_the_matter_section(self):
        matter = (await self.matter())["radios"]["matter"]
        self.assertEqual(list(matter), ["outcome", "source", "identifier_policy", "read_at", "complete", "completeness",
                                        "withheld_text_count", "topology", "upstream_activity"])
        self.assertEqual((matter["outcome"], matter["complete"], matter["completeness"]),
                         ("ok", True, []))
        self.assertEqual(matter["upstream_activity"], ["cached_graph", "may_start_br_discovery"])
        part = matter["topology"]
        self.assertEqual(part["status"], "ok")
        self.assertEqual(part["nodes"], {
            "total": 7, "summarized": 7,
            "by_kind": {"matter": 5, "border_router": 2},
            "by_role": {"end_device": 3, "leader": 2, "router": 1, "unset": 1},
            "by_network_type": {"thread": 6, "wifi": 1},
            "availability": {"available": 5, "unavailable": 1, "unknown": 1},
            "identity": {"ha_device": 4, "not_an_ha_device": 2, "ha_registry_match_missing": 1},
        })
        self.assertEqual((part["links"]["total"], part["links"]["summarized"], part["links"]["unresolved"],
                          part["links"]["by_network"]), (4, 4, 0, {"thread": 4}))

    async def test_partitions_are_derived_from_links_and_labelled(self):
        # Ruling E5: three groups; the cross-PAN link joins nothing.
        partitions = (await self.matter())["radios"]["matter"]["topology"]["partitions"]
        self.assertEqual({key: partitions[key] for key in ("basis", "method", "caveat")},
                         {"basis": "derived_from_links", "method": "connected_thread_links",
                          "caveat": "not_thread_partition_ids"})
        self.assertEqual(partitions["items"], [
            {"ref": "d1", "nodes": 3, "border_routers": 1, "ext_pan_ids": [PAN_A], "ext_pan_ids_truncated": False},
            {"ref": "d2", "nodes": 2, "border_routers": 1, "ext_pan_ids": [PAN_B], "ext_pan_ids_truncated": False},
            {"ref": "d3", "nodes": 1, "border_routers": 0, "ext_pan_ids": [PAN_A], "ext_pan_ids_truncated": False},
        ])
        self.assertEqual((partitions["total"], partitions["truncated"]), (3, False))

    async def test_a_link_without_a_stated_pan_joins(self):
        self.values[MATTER]["nodes"][4]["ext_pan_id"] = None
        partitions = (await self.matter())["radios"]["matter"]["topology"]["partitions"]
        self.assertEqual([item["nodes"] for item in partitions["items"]], [5, 1])

    async def test_a_non_thread_link_joins_nothing(self):
        self.values[MATTER]["connections"][0]["network"] = "wifi"
        partitions = (await self.matter())["radios"]["matter"]["topology"]["partitions"]
        self.assertEqual([item["nodes"] for item in partitions["items"]], [2, 2, 1, 1])

    def test_partitions_and_counts_are_capped(self):
        nodes = [{"id": f"g{index}", "network_type": "thread", "ext_pan_id": f"{index:016x}",
                  "kind": "matter"} for index in range(radio_health.MATTER_MAX_PARTITIONS + 1)]
        partitions, mapping = radio_health._partitions(nodes, [])
        self.assertEqual((len(partitions["items"]), partitions["total"], partitions["truncated"]),
                         (radio_health.MATTER_MAX_PARTITIONS, radio_health.MATTER_MAX_PARTITIONS + 1, True))
        self.assertEqual(len(mapping), len(nodes))
        pans = [{"id": f"g{index}", "network_type": "thread", "ext_pan_id": None, "kind": "matter"}
                for index in range(6)]
        for index, item in enumerate(pans):
            item["ext_pan_id"] = f"{index:016x}"
        links = [{"source": "g0", "target": f"g{index}", "network": "thread"} for index in range(1, 6)]
        pans[0]["ext_pan_id"] = None
        partitions, _mapping = radio_health._partitions(pans, links)
        (item,) = partitions["items"]
        self.assertEqual((len(item["ext_pan_ids"]), item["ext_pan_ids_truncated"]),
                         (radio_health.MATTER_PARTITION_EXT_PAN_IDS, True))
        many = radio_health._counts(str(index) for index in range(radio_health.MATTER_COUNT_KEYS + 3))
        self.assertEqual((len(many), many["_other"]), (radio_health.MATTER_COUNT_KEYS + 1, 3))

    async def test_no_lan_identifier_or_diagnostic_value_appears(self):
        reply = await self.nodes()
        # The disclosure list names the withheld fields; no value carries them.
        reply["radios"]["matter"]["nodes"].pop("diagnostics_withheld")
        rendered = json.dumps(reply)
        for needle in (XA_BR_A, XA_BR_B, MAC, str(FABRIC_ID), "Synthetic Mesh"):
            with self.subTest(needle):
                self.assertNotIn(needle, rendered)
        for key in ("ext_address", "fabric_id", "mac_address", "ip_addresses", "ip_adresses", "bssid", "ssid"):
            with self.subTest(key):
                self.assertNotIn(f'"{key}"', rendered)

    async def test_with_no_radio_named_matter_follows_thread(self):
        reply = await self.read(include_radios=True)
        # A3 (HAMCP-675): the config entries follow; here they name no Z-Wave or ZHA entry.
        self.assertEqual(self.sent(), [COMMAND, *a1.RADIO_COMMANDS, MATTER, a1.ENTRIES])
        self.assertEqual(reply["radios"]["requested"], ["thread", "matter", "zwave", "zigbee"])
        self.assertEqual(reply["radios"]["matter"]["outcome"], "ok")


class OutcomeTests(MatterBase):
    async def assertOutcome(self, value, outcome, status=None):
        self.values[MATTER] = value
        reply = await self.matter()
        matter = reply["radios"]["matter"]
        self.assertEqual((matter["outcome"], matter["complete"], matter["topology"]),
                         (outcome, False, {"status": status or outcome}))
        self.assertEqual(matter["upstream_activity"], [])
        return reply

    async def test_schema_below_13(self):
        reply = await self.assertOutcome(
            HomeAssistantApiError(details={"provider_error_code": "not_supported"}), "schema_below_13")
        self.assertEqual((reply["radios"]["outcome"], reply["partial_reasons"]), ("ok", []))

    async def test_integration_not_loaded(self):
        await self.assertOutcome(a1.MATTER_NOT_LOADED, "integration_not_loaded")

    async def test_admin_required_returns_the_rest(self):
        reply = await self.assertOutcome(AuthorizationError(), "admin_required")
        self.assertEqual(reply["radios"]["outcome"], "radios_admin_required")
        self.assertEqual(reply["platform"], a1.health_suite.EXPECTED_PLATFORM)

    async def test_another_code_is_a_read_error(self):
        reply = await self.assertOutcome(
            HomeAssistantApiError(details={"provider_error_code": "home_assistant_error"}), "read_error")
        self.assertEqual((reply["radios"]["outcome"], reply["partial_reasons"]), ("partial", ["radios_partial"]))

    async def test_a_malformed_graph_is_a_read_error(self):
        bad = home()
        bad["nodes"][1]["ha_device_id"] = "not-a-device-id"
        for value in ({"nodes": {}, "connections": []}, [], bad):
            with self.subTest(value=type(value).__name__):
                await self.assertOutcome(value, "read_error", "malformed_upstream_response")

    async def test_the_upstream_bound_is_read_error_before_projection(self):
        with patch.object(radio_health.topology, "project_topology") as projected:
            await self.assertOutcome({"nodes": [{}] * (core_reads.MATTER_MAX_NODES + 1), "connections": []},
                                     "read_error", "upstream_response_too_large")
            await self.assertOutcome({"nodes": [], "connections": [{}] * (core_reads.MATTER_MAX_CONNECTIONS + 1)},
                                     "read_error", "upstream_response_too_large")
        projected.assert_not_called()

    def test_the_bounds_restate_the_topology_module(self):
        self.assertEqual((core_reads.MATTER_MAX_NODES, core_reads.MATTER_MAX_CONNECTIONS),
                         (topology.MAX_UPSTREAM_NODES, topology.MAX_UPSTREAM_CONNECTIONS))
        at = core_reads.project_matter_topology({"nodes": [{}] * core_reads.MATTER_MAX_NODES,
                                                 "connections": [{}] * core_reads.MATTER_MAX_CONNECTIONS})
        self.assertEqual(at.status, core.COMPLETE)

    async def test_more_than_the_projected_nodes_is_partial_nodes_capped(self):
        self.values[MATTER] = chain(topology.MAX_NODES + 5)
        matter = (await self.matter())["radios"]["matter"]
        # Links to the nodes past the cap no longer resolve.
        self.assertEqual((matter["outcome"], matter["completeness"]),
                         ("partial", ["links_unresolved", "nodes_capped"]))
        self.assertEqual((matter["topology"]["nodes"]["total"], matter["topology"]["nodes"]["summarized"]),
                         (topology.MAX_NODES + 6, topology.MAX_NODES))

    async def test_an_unresolved_link_is_coverage_not_partial(self):
        self.values[MATTER]["connections"].append(link("1", "br_FFFFFFFFFFFFFFFF"))
        matter = (await self.matter())["radios"]["matter"]
        self.assertEqual((matter["outcome"], matter["completeness"]), ("ok", ["links_unresolved"]))

    async def test_projection_runs_off_the_event_loop(self):
        threads = []
        real = service.run_bulk

        async def recorded(function, *args, **kwargs):
            threads.append(function)
            return await real(function, *args, **kwargs)
        # HAMCP-801/804: the projection runs on the bounded bulk pool.
        with patch.object(service, "run_bulk", recorded):
            await self.matter()
        self.assertEqual(threads, [radio_health.prepare_matter])


class NodesPageTests(MatterBase):
    async def test_the_first_page_reads_diagnostics_for_its_ha_devices_only(self):
        reply = await self.nodes()
        self.assertEqual(self.opened, [("system_health", "matter_topology", "matter_node_diagnostics")])
        self.assertEqual(self.diagnosed(), [device(1), device(2), device(3), device(5)])
        page = reply["radios"]["matter"]["nodes"]
        self.assertEqual(list(page), ["items", "diagnostics_withheld", "returned", "total", "has_more",
                                      "next_cursor", "page_limit_reason"])
        self.assertEqual(page["diagnostics_withheld"], list(radio_health.DIAGNOSTICS_WITHHELD))
        self.assertEqual((page["returned"], page["total"], page["has_more"], page["next_cursor"]),
                         (7, 7, False, None))
        rows = {row["id"]: row for row in page["items"]}
        self.assertEqual([row["diagnostics"]["status"] for row in page["items"]],
                         ["no_ha_device", "ok", "ok", "no_ha_device", "ok", "no_ha_device", "ok"])
        self.assertEqual([row["partition"] for row in page["items"]], ["d1", "d1", "d1", "d2", "d2", "d3", None])
        light = rows["g2"]
        self.assertEqual(light["diagnostics"], {
            "status": "ok", "network_type": "thread", "node_type": "routing_end_device", "available": True,
            "active_fabric_index": 1,
            "fabrics": [{"fabric_index": 1, "vendor_id": 4874, "vendor_name": "SyntheticCo",
                         "fabric_label": "Home"}],
            "fabrics_total": 1, "fabrics_truncated": False})
        self.assertEqual((light["links_total"], light["links_truncated"]), (2, False))
        self.assertEqual([(item["peer"], item["strength"]) for item in light["links"]],
                         [("g1", "strong"), ("g3", "medium")])
        matter = reply["radios"]["matter"]
        self.assertIn("node_diagnostics_read", matter["upstream_activity"])
        self.assertEqual((matter["outcome"], matter["completeness"]), ("ok", []))

    async def test_pages_of_sixteen_resume_to_the_end(self):
        self.values[MATTER] = chain(40)
        seen, cursor, pages = [], "", 0
        while True:
            self.calls.clear()
            page = (await self.nodes(**({"cursor": cursor} if cursor else {})))["radios"]["matter"]["nodes"]
            pages += 1
            self.assertLessEqual(page["returned"], radio_health.MATTER_PAGE_NODES)
            self.assertLessEqual(len(self.diagnosed()), radio_health.MATTER_PAGE_NODES)
            seen += [row["id"] for row in page["items"]]
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual((pages, len(seen), len(set(seen))), (3, 41, 41))
        self.assertEqual(seen, [f"g{index}" for index in range(1, 42)])

    async def test_a_changed_node_set_refuses_the_cursor(self):
        self.values[MATTER] = chain(20)
        first = (await self.nodes())["radios"]["matter"]["nodes"]
        self.values[MATTER]["nodes"].append(node("99", "matter", "thread", node_id=99))
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.nodes(cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))
        self.assertEqual(self.diagnosed(), [])

    async def test_a_changed_node_order_refuses_the_cursor(self):
        self.values[MATTER] = chain(20)
        first = (await self.nodes())["radios"]["matter"]["nodes"]
        nodes = self.values[MATTER]["nodes"]
        nodes[1], nodes[2] = nodes[2], nodes[1]
        with self.assertRaises(GovernanceError) as error:
            await self.nodes(cursor=first["next_cursor"])
        self.assertEqual(error.exception.code, ErrorCode.STALE_CURSOR)

    async def test_a_changed_link_keeps_the_cursor(self):
        self.values[MATTER] = chain(20)
        first = (await self.nodes())["radios"]["matter"]["nodes"]
        self.values[MATTER]["connections"].pop()
        second = (await self.nodes(cursor=first["next_cursor"]))["radios"]["matter"]["nodes"]
        self.assertEqual(second["items"][0]["id"], f"g{first['returned'] + 1}")

    async def test_a_cursor_past_the_end_is_invalid(self):
        self.values[MATTER] = chain(20)
        digest = radio_health  # noqa: F841 (documentation: the digest below is the real set's)
        graph = radio_health.prepare_matter(core_reads.project_matter_topology(chain(20)))
        cursor = self.codec.encode({"v": 1, "q": self.codec.fingerprint(service.MATTER_NODES_QUERY),
                                    "o": len(graph.identities),
                                    "s": service.paging.set_digest(self.codec, graph.identities)})
        with self.assertRaises(GovernanceError) as error:
            await self.nodes(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)

    async def test_a_cursor_when_the_graph_is_unavailable_returns_no_nodes(self):
        self.values[MATTER] = chain(20)
        first = (await self.nodes())["radios"]["matter"]["nodes"]
        self.values[MATTER] = a1.MATTER_NOT_LOADED
        matter = (await self.nodes(cursor=first["next_cursor"]))["radios"]["matter"]
        self.assertEqual(matter["outcome"], "integration_not_loaded")
        self.assertNotIn("nodes", matter)

    async def test_a_small_budget_cuts_whole_rows_and_the_cursor_resumes(self):
        self.values[MATTER] = chain(16)
        full = await self.nodes()
        size = len(json.dumps(full, separators=(",", ":")))
        self.codec = CursorCodec(HEALTH.name)
        cut = await self.nodes(budget=size - 4000)
        page = cut["radios"]["matter"]["nodes"]
        self.assertTrue(page["has_more"])
        self.assertLess(page["returned"], 16)
        rest = (await self.nodes(budget=size - 4000, cursor=page["next_cursor"]))["radios"]["matter"]["nodes"]
        self.assertEqual(rest["items"][0]["id"], f"g{page['returned'] + 1}")

    async def test_links_per_row_are_capped(self):
        hub = chain(radio_health.MATTER_NODE_LINKS + 3)
        hub["connections"] = [link(str(index), f"br_{XA_BR_A}")
                              for index in range(1, radio_health.MATTER_NODE_LINKS + 4)]
        self.values[MATTER] = hub
        border = (await self.nodes())["radios"]["matter"]["nodes"]["items"][0]
        self.assertEqual((len(border["links"]), border["links_total"], border["links_truncated"]),
                         (radio_health.MATTER_NODE_LINKS, radio_health.MATTER_NODE_LINKS + 3, True))


class DiagnosticsTests(MatterBase):
    async def test_one_failing_node_is_reported_and_the_rest_read(self):
        self.per_device[device(1)] = AuthorizationError()
        self.per_device[device(2)] = HomeAssistantApiError(details={"provider_error_code": "node_not_found"})
        reply = await self.nodes()
        rows = {row["id"]: row for row in reply["radios"]["matter"]["nodes"]["items"]}
        self.assertEqual((rows["g2"]["diagnostics"], rows["g3"]["diagnostics"]),
                         ({"status": "admin_required"}, {"status": "read_error"}))
        self.assertEqual(rows["g5"]["diagnostics"]["status"], "ok")
        matter = reply["radios"]["matter"]
        self.assertEqual((matter["outcome"], matter["completeness"]), ("partial", ["diagnostics_partial"]))
        self.assertEqual(reply["partial_reasons"], ["radios_partial"])

    async def test_withheld_values_are_never_returned_and_screen_text(self):
        # The diagnostics MAC and IP are observed: topology text carrying them
        # is withheld too.
        self.per_device[device(5)] = diagnostics("wifi", ip_adresses=[IPV4], mac_address=MAC,
                                                 network_name="SynthWifiQ9")
        self.values[MATTER]["nodes"][6]["model_name"] = f"Plug {IPV4}"
        self.values[MATTER]["nodes"][1]["vendor_name"] = f"Lights {MAC}"
        reply = await self.nodes()
        rendered = json.dumps(reply)
        for needle in (IPV4, MAC, str(FABRIC_ID), "SynthWifiQ9", "Synthetic Mesh"):
            with self.subTest(needle):
                self.assertNotIn(needle, rendered)
        rows = {row["id"]: row for row in reply["radios"]["matter"]["nodes"]["items"]}
        self.assertEqual((rows["g7"]["model_name"], rows["g2"]["vendor_name"]), (None, None))
        self.assertEqual(reply["radios"]["matter"]["withheld_text_count"], 2)
        self.assertIn("text_withheld", reply["radios"]["matter"]["completeness"])

    async def embedded(self, value, omit=(), fabric_values=None, second_fabric=None, **values):
        """Node 1's diagnostics with ``value`` inside the first fabric's
        ``vendor_name`` and the second fabric's ``fabric_label``; ``omit``
        drops reply keys, ``fabric_values`` set keys on both fabrics and
        ``second_fabric`` on the second only."""

        fabric_values = fabric_values or {}
        record = diagnostics(
            active_fabrics=[fabric(1, vendor_name=f"Vendor {value}", **fabric_values),
                            fabric(2, fabric_label=f"Label {value}",
                                   **{**fabric_values, **(second_fabric or {})})],
            **values)
        for key in omit:
            del record[key]
        self.per_device[device(1)] = record
        reply = await self.nodes()
        self.assertNotIn(value, json.dumps(reply))
        rows = {row["id"]: row for row in reply["radios"]["matter"]["nodes"]["items"]}
        found = rows["g2"]["diagnostics"]
        self.assertEqual([(item["vendor_name"], item["fabric_label"]) for item in found["fabrics"]],
                         [(None, "Home"), ("SyntheticCo", None)])
        self.assertTrue(set(radio_health.DIAGNOSTICS_WITHHELD).isdisjoint(found))
        self.assertEqual(reply["radios"]["matter"]["withheld_text_count"], 2)

    async def test_a_thread_address_in_fabric_text_is_withheld(self):
        # #750/HAMCP750-R1-01: the projection clears a Thread node's
        # addresses, so the raw ones are observed before it.
        await self.embedded(THREAD_IP, ip_adresses=[THREAD_IP])

    async def test_a_later_thread_address_in_fabric_text_is_withheld(self):
        # Architect ruling on the #750 r1 non-author pass (P3): every address
        # is observed, not only the first.
        for position in (1, 2):
            with self.subTest(position=position):
                addresses = [THREAD_IP_OTHER, THREAD_IP_THIRD, THREAD_IP_FOURTH]
                addresses[position] = THREAD_IP
                await self.embedded(THREAD_IP, ip_adresses=addresses)

    async def test_an_over_cap_thread_address_in_fabric_text_is_withheld(self):
        """Pins the over-cap behaviour (architect ruling on the #750 Cursor r2
        cap-at-16 survivor): the projection keeps at most
        ``MATTER_MAX_ADDRESSES`` addresses (and none for a Thread node), but
        the raw observation walks every address, so the 17th, embedded in
        kept fabric text, is withheld."""

        addresses = [f"fd11:2233:4455:6677:8899:aabb:ccdd:{index:04x}"
                     for index in range(0x100, 0x100 + core_reads.MATTER_MAX_ADDRESSES)]
        await self.embedded(THREAD_IP, ip_adresses=[*addresses, THREAD_IP])

    async def test_the_correct_address_spelling_is_observed(self):
        # P1: a reply with "ip_addresses" and no "ip_adresses".
        await self.embedded(THREAD_IP, omit=("ip_adresses",), ip_addresses=[THREAD_IP])

    async def test_a_string_fabric_id_in_fabric_text_is_withheld(self):
        # P4: a fabric_id sent as a string is observed as sent.
        await self.embedded(STRING_FABRIC_ID, fabric_values={"fabric_id": STRING_FABRIC_ID})

    async def test_a_malformed_mac_in_fabric_text_is_withheld(self):
        # P7: the projection turns a malformed MAC INVALID, so only the raw
        # observation can screen it.
        await self.embedded(MALFORMED_MAC, mac_address=MALFORMED_MAC)

    async def test_the_diagnostics_network_name_in_fabric_text_is_withheld(self):
        await self.embedded(DIAG_NETWORK, network_name=DIAG_NETWORK)

    async def test_the_fabric_id_in_fabric_text_is_withheld(self):
        await self.embedded(str(FABRIC_ID))

    async def test_a_later_fabric_id_in_fabric_text_is_withheld(self):
        # #750/HAMCP750-R2-01: every fabric's id is observed, not only the
        # first. The first fabric keeps FABRIC_ID; the second has a distinct
        # id, sent as an int and, separately, as a string.
        for later, text in ((LATER_FABRIC_ID, str(LATER_FABRIC_ID)),
                            (LATER_STRING_FABRIC_ID, LATER_STRING_FABRIC_ID)):
            with self.subTest(later=later):
                await self.embedded(text, second_fabric={"fabric_id": later})

    async def test_the_first_fabric_id_alone_in_fabric_text_is_withheld(self):
        # #750/HAMCP750-R2-01, the mirror case: the first fabric's id is
        # embedded while the second fabric has a different one, so a walk
        # that skips the first fabric (or keeps only the last) cannot find
        # it on the second. Sent as an int and, separately, as a string;
        # the int is not FABRIC_ID, which the other nodes on the page carry.
        for first, later in ((FIRST_FABRIC_ID, LATER_FABRIC_ID),
                             (STRING_FABRIC_ID, LATER_STRING_FABRIC_ID)):
            with self.subTest(first=first):
                await self.embedded(str(first), fabric_values={"fabric_id": first},
                                    second_fabric={"fabric_id": later})

    async def test_the_node_row_has_no_network_name(self):
        # #750/HAMCP750-R1-03: the projected Thread network name is not
        # returned on a node row.
        self.values[MATTER]["nodes"][1]["network_name"] = "SynthMeshKept"
        reply = await self.nodes()
        self.assertNotIn("SynthMeshKept", json.dumps(reply))
        for row in reply["radios"]["matter"]["nodes"]["items"]:
            with self.subTest(row["id"]):
                self.assertNotIn("network_name", row)
                self.assertNotIn("network_name_withheld", row)

    async def test_fabrics_are_capped_without_fabric_ids(self):
        self.per_device[device(1)] = diagnostics(
            active_fabrics=[fabric(index) for index in range(1, radio_health.MATTER_MAX_FABRICS + 3)])
        rows = {row["id"]: row for row in (await self.nodes())["radios"]["matter"]["nodes"]["items"]}
        found = rows["g2"]["diagnostics"]
        self.assertEqual((len(found["fabrics"]), found["fabrics_total"], found["fabrics_truncated"]),
                         (radio_health.MATTER_MAX_FABRICS, radio_health.MATTER_MAX_FABRICS + 2, True))
        self.assertTrue(all("fabric_id" not in item for item in found["fabrics"]))

    async def test_diagnostics_drift_is_partial(self):
        self.per_device[device(1)] = diagnostics(available="yes")
        matter = (await self.nodes())["radios"]["matter"]
        self.assertEqual((matter["outcome"], matter["completeness"]), ("partial", ["field_drift"]))

    async def test_only_the_summary_text_is_screened_without_nodes(self):
        # Without detail=nodes no node text is returned, so none is withheld.
        self.values[MATTER]["nodes"][1]["vendor_name"] = f"Lights {XA_BR_A}"
        matter = (await self.matter())["radios"]["matter"]
        self.assertEqual((matter["withheld_text_count"], matter["outcome"]), (0, "ok"))

    async def test_the_deadline_stops_further_reads(self):
        ticks = iter([0.0, 1.0, 5.0, radio_health.MATTER_DEADLINE_SECONDS, 99.0, 99.0])
        self.clock = lambda: next(ticks)
        reply = await self.nodes()
        self.assertEqual(self.diagnosed(), [device(1), device(2)])
        rows = {row["id"]: row for row in reply["radios"]["matter"]["nodes"]["items"]}
        self.assertEqual([rows[name]["diagnostics"]["status"] for name in ("g2", "g3", "g5", "g7")],
                         ["ok", "ok", "not_read_deadline", "not_read_deadline"])
        matter = reply["radios"]["matter"]
        self.assertEqual((matter["outcome"], matter["completeness"]), ("partial", ["diagnostics_deadline"]))

    async def test_the_reads_are_one_at_a_time(self):
        active, peak = [0], [0]
        original = MatterSocket.command

        async def counted(socket, payload):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            await asyncio.sleep(0)
            try:
                return await original(socket, payload)
            finally:
                active[0] -= 1
        with patch.object(MatterSocket, "command", counted):
            await self.nodes()
        self.assertEqual(peak[0], 1)


class BudgetTests(MatterBase):
    async def test_partitions_are_trimmed_before_the_reply_refuses(self):
        self.values[MATTER] = {"collected_at": 1_793_000_000_000, "nodes": [
            node(str(index), "matter", "thread", node_id=index, ext_pan_id=f"{index:016x}")
            for index in range(1, 33)], "connections": []}
        full = await self.matter()
        size = len(json.dumps(full, separators=(",", ":")))
        reply = await self.matter(budget=size - 200)
        partitions = reply["radios"]["matter"]["topology"]["partitions"]
        self.assertLess(len(partitions["items"]), 32)
        self.assertEqual((partitions["total"], partitions["truncated"]), (32, True))
        self.assertEqual(reply["radios"]["matter"]["outcome"], "partial")
        self.assertIn("radios_truncated", reply["partial_reasons"])


class ContractTests(unittest.TestCase):
    def test_the_matter_rows(self):
        topology_read = core.READS["matter_topology"]
        self.assertEqual((topology_read.transport, topology_read.command, topology_read.requirement),
                         ("websocket", MATTER, core.BASIC_WEBSOCKET))
        self.assertEqual(core.READS["matter_node_diagnostics"].requirement, core.BASIC_WEBSOCKET)
        self.assertEqual(core.RADIO_READS, ("thread_datasets", "otbr_info", "thread_routers"))
        self.assertEqual(service.RADIO_READS["matter"], ("matter_topology",))
        self.assertEqual(core_reads._MATTER_TOPOLOGY_CODES,
                         {"unknown_command": "integration_not_loaded", "not_supported": "schema_below_13"})
        self.assertEqual(ws_module.MATTER_TOPOLOGY_ERROR_CODES, set(core_reads._MATTER_TOPOLOGY_CODES))
        self.assertLessEqual(set(core_reads._MATTER_TOPOLOGY_CODES.values()), core.UNAVAILABLE_REASONS)

    def test_the_lease_covers_the_matter_sends_and_nothing_else(self):
        opened = [("system_health", "matter_topology", "matter_node_diagnostics")]
        inside = [("command", {"type": command}) for command in (COMMAND, MATTER, DIAGNOSTICS)]
        self.assertEqual(violations("get_system_health", opened, inside), [])
        for command in ("matter/subscribe_network_topology", "matter/ping_node", "matter/interview_node",
                        "matter/commission", "matter/remove_matter_fabric", "matter/set_thread"):
            with self.subTest(command):
                self.assertEqual(len(violations("get_system_health", opened, [("command", {"type": command})])), 1)
        # Without detail=nodes the diagnostics read is not declared.
        self.assertEqual(len(violations("get_system_health", [("system_health", "matter_topology")],
                                        [("command", {"type": DIAGNOSTICS})])), 1)

    def test_the_closed_sets(self):
        self.assertEqual(radio_health.RADIOS, ("thread", "matter", "zwave", "zigbee"))
        self.assertIn("schema_below_13", radio_health.PART_STATUSES)
        self.assertEqual(radio_health.MATTER_PAGE_NODES, 16)
        self.assertEqual(set(radio_health.DIAGNOSTICS_WITHHELD),
                         {"fabric_id", "ip_addresses", "mac_address", "network_name"})


class ToolTests(MatterBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def health(self, **arguments):
        return json.loads(await tool_module.registered_system_health_tool().run(arguments))

    async def test_nodes_pages_through_the_tool(self):
        self.values[MATTER] = chain(20)
        first = await self.health(include_radios=True, radio="matter", detail="nodes")
        page = first["data"]["radios"]["matter"]["nodes"]
        self.assertEqual((page["returned"], page["has_more"]), (16, True))
        second = await self.health(include_radios=True, radio="matter", detail="nodes",
                                   cursor=page["next_cursor"])
        rest = second["data"]["radios"]["matter"]["nodes"]
        self.assertEqual((rest["returned"], rest["has_more"], rest["items"][0]["id"]), (5, False, "g17"))

    async def test_refused_arguments_dispatch_nothing(self):
        for arguments in ({"detail": "nodes"}, {"include_radios": True, "detail": "nodes"},
                          {"include_radios": True, "radio": "matter", "cursor": "abc"}):
            with self.subTest(arguments=arguments):
                response = await self.health(**arguments)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
        self.assertEqual(self.calls, [])


# The bounded topology read against a loopback WebSocket peer.
TOKEN = "SYNTHETIC_MATTER_TOPOLOGY_TOKEN"


class TopologyPeer:
    """Core's websocket: auth, then one ``matter/network_topology`` reply."""

    def __init__(self, reply=None, *, raw=None, auth="auth_ok", on_auth=None):
        self.reply, self.raw, self.auth, self.on_auth = reply, raw, auth, on_auth
        self.connections = 0
        self.auth_frames: list = []
        self.received: list = []
        self.closed = asyncio.Event()

    async def handler(self, request):
        self.connections += 1
        socket = web.WebSocketResponse(max_msg_size=0)
        await socket.prepare(request)
        try:
            await socket.send_json({"type": "auth_required"})
            self.auth_frames.append((await socket.receive_json())["type"])
            if self.on_auth is not None:
                self.on_auth()
            await socket.send_json({"type": self.auth})
            if self.auth != "auth_ok":
                return socket
            frame = await socket.receive()
            if frame.type != web.WSMsgType.TEXT:
                return socket
            message = json.loads(frame.data)
            self.received.append(message)
            if self.raw is not None:
                await socket.send_str(self.raw)
            else:
                await socket.send_json({"id": message["id"], "type": "result", **self.reply})
            await socket.receive()
        finally:
            self.closed.set()
        return socket


class TopologyTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.authorized = True
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized

    async def serve(self, peer):
        app = web.Application()
        app.router.add_get("/api/websocket", peer.handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(runner.cleanup)
        port = site._server.sockets[0].getsockname()[1]
        return HomeAssistantWebSocketClient(SimpleNamespace(websocket_url=f"ws://127.0.0.1:{port}/api/websocket",
                                                            ha_token=TOKEN, ha_timeout_seconds=2.0))

    async def test_one_command_with_refresh_false(self):
        peer = TopologyPeer({"success": True, "result": t231.topology_result()})
        client = await self.serve(peer)
        self.assertEqual(await client.read_matter_topology(), t231.topology_result())
        self.assertEqual(peer.received, [{"id": 1, "type": MATTER, "refresh": False}])

    async def test_kept_and_other_codes(self):
        for code, kept in (("not_supported", True), ("unknown_command", True), ("home_assistant_error", False)):
            with self.subTest(code=code):
                client = await self.serve(TopologyPeer({"success": False,
                                                        "error": {"code": code, "message": "synthetic"}}))
                with self.assertRaises(HomeAssistantApiError) as error:
                    await client.read_matter_topology()
                self.assertEqual(error.exception.details.get("provider_error_code") == code, kept)
                self.assertNotIn("synthetic", json.dumps(error.exception.details))

    async def test_unauthorized_is_an_authorization_error(self):
        client = await self.serve(TopologyPeer({"success": False,
                                                "error": {"code": "unauthorized", "message": "x"}}))
        with self.assertRaises(AuthorizationError):
            await client.read_matter_topology()

    async def test_a_frame_over_the_cap_is_refused(self):
        with patch.object(ws_module, "MATTER_TOPOLOGY_FRAME_BYTES", 4096):
            client = await self.serve(TopologyPeer({"success": True, "result": chain(100)}))
            with self.assertRaises(HomeAssistantApiError) as error:
                await client.read_matter_topology()
        self.assertEqual(error.exception.details.get("reason"), "response_too_large")

    async def test_a_non_strict_frame_is_malformed(self):
        for raw in ('{"id": 1, "type": "result", "success": true, "result": {"nodes": [], "nodes": []}}',
                    '{"id": 1, "type": "result", "success": true, "result": NaN}',
                    '{"id": 1, "type": "result", "success": true, "result": {"x": 1e999}}'):
            with self.subTest(raw=raw):
                client = await self.serve(TopologyPeer(raw=raw))
                with self.assertRaises(HomeAssistantApiError):
                    await client.read_matter_topology()

    async def test_no_connection_without_dispatch_authority(self):
        # #750/HAMCP750-R1-02: the check before the connection. Without it the
        # peer is connected and receives the auth frame (the token).
        peer = TopologyPeer({"success": True, "result": {}})
        client = await self.serve(peer)
        self.authorized = False
        with self.assertRaises(HomeAssistantUnavailableError):
            await client.read_matter_topology()
        self.assertEqual((peer.connections, peer.auth_frames, peer.received), (0, [], []))

    async def test_authority_revoked_during_auth_sends_no_command(self):
        # #750/HAMCP750-R1-02: the check after ``auth_ok``. Authority is
        # withdrawn after the auth frame and before ``auth_ok``.
        peer = TopologyPeer({"success": True, "result": {}})
        peer.on_auth = lambda: setattr(self, "authorized", False)
        client = await self.serve(peer)
        with self.assertRaises(HomeAssistantUnavailableError):
            await client.read_matter_topology()
        await asyncio.wait_for(peer.closed.wait(), 2)
        self.assertEqual((peer.connections, peer.auth_frames, peer.received), (1, ["auth"], []))

    async def test_failed_auth_sends_no_command(self):
        peer = TopologyPeer({"success": True, "result": {}}, auth="auth_invalid")
        client = await self.serve(peer)
        with self.assertRaises(Exception):
            await client.read_matter_topology()
        self.assertEqual(peer.received, [])


if __name__ == "__main__":
    unittest.main()
