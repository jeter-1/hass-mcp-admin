"""HAMCP-747 (2.18 A1): Thread health in ``get_system_health``.

Ruling 2026-12-14 on Builder A's design note: E0 plain Core websocket reads
only (``core.basic_websocket_read``) and every send inside the tool's lease;
E1 ``include_radios=true`` opts in, ``radio`` alone is refused; E2 one
bounded ``thread/discover_routers`` window (4 s, 1.5 s quiet, always closed),
coverage ``routers_seen_in_window``; E6 policy ``system_health_read_v2``.
A non-admin caller gets ``radios_admin_required`` and the rest of the reply.

Fixtures model Home Assistant Core 2026.12.2: ``thread/websocket_api.py``
(``thread/list_datasets``, ``thread/discover_routers``), ``thread/discovery.py``
``ThreadRouterDiscoveryData`` and ``otbr/websocket_api.py`` ``otbr/info``. All
three commands are ``require_admin``. Every value is synthetic; no live Home
Assistant.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from tests import test_hamcp591_native_system_health as health_suite  # noqa: E402
from tests.test_hamcp591_system_health_transport import TOKEN as HEALTH_TOKEN, Peer as HealthPeer  # noqa: E402
from tests.test_hamcp591_native_lists import ID_SECRET, SECRET, SyntheticCore, SyntheticWebSocket  # noqa: E402
from tests.test_hamcp676_core_lease_sends import LeaseGuard, violations  # noqa: E402
from tests.support.virtual_clock import VirtualClock  # noqa: E402
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.clients import websocket as ws_module  # noqa: E402
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, GovernanceError, HomeAssistantApiError, HomeAssistantTimeoutError,
)
from ha_mcp_engineering.native_reads import contracts, radio_health, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

HEALTH = contracts.SYSTEM_HEALTH
COMMAND = health_suite.COMMAND
DATASETS = "thread/list_datasets"
OTBR = "otbr/info"
ROUTERS = "thread/discover_routers"
RADIO_COMMANDS = (DATASETS, OTBR, ROUTERS)
# HAMCP-747 (A2): read with Thread when no radio is named; not loaded here
# unless a test says so (tests/test_hamcp747_matter_health.py covers it).
MATTER = "matter/network_topology"
# A3 (HAMCP-675): with no radio named, Z-Wave and Zigbee read the config entries once.
ENTRIES = "config_entries/get"
MATTER_NOT_LOADED = HomeAssistantApiError(details={"provider_error_code": "unknown_command"})

# Synthetic LAN identifiers: never returned, only x<k>/b<k> references.
EXTENDED_A = "aa11bb22cc33dd01"
EXTENDED_B = "aa11bb22cc33dd02"
AGENT_A = "0f1e2d3c4b5a69780f1e2d3c4b5a6901"
AGENT_B = "0f1e2d3c4b5a69780f1e2d3c4b5a6902"
EXT_PAN = "1111222233334444"
# Values Core returns that are never copied.
NEEDLES = {
    "active_dataset_tlvs": "0e08000000000001000035060004001fffe00208synthetictlvsneedle",
    "url": "http://192.0.2.47:8081/synthetic-otbr-url-needle",
    "instance_name": "Synthetic Instance Needle._meshcop._udp.local.",
    "addresses": "192.0.2.99",
    "server": "synthetic-server-needle.local.",
}


def dataset(index=1, **overrides):
    record = {
        "channel": 15, "created": "2026-12-01T10:00:00.000000+00:00",
        "dataset_id": f"01SYNTHETICDATASET{index:08d}", "extended_pan_id": EXT_PAN,
        "network_name": "Synthetic Mesh", "pan_id": "1a2b", "preferred": index == 1,
        "preferred_border_agent_id": AGENT_A if index == 1 else None,
        "preferred_extended_address": EXTENDED_A if index == 1 else None,
        "source": "Synthetic Source",
    }
    record.update(overrides)
    return record


def otbr_entry(extended=EXTENDED_A, agent=AGENT_A, **overrides):
    entry = {
        "active_dataset_tlvs": NEEDLES["active_dataset_tlvs"], "border_agent_id": agent, "channel": 15,
        "extended_address": extended, "extended_pan_id": EXT_PAN, "url": NEEDLES["url"],
    }
    entry.update(overrides)
    return entry


def otbr(*entries):
    entries = entries or (otbr_entry(),)
    return {entry["extended_address"]: entry for entry in entries}


def router_data(extended=EXTENDED_A, agent=AGENT_A, **overrides):
    data = {
        "instance_name": NEEDLES["instance_name"], "addresses": [NEEDLES["addresses"]],
        "border_agent_id": agent, "brand": "homeassistant", "extended_address": extended,
        "extended_pan_id": EXT_PAN, "model_name": "Synthetic Model", "network_name": "Synthetic Mesh",
        "server": NEEDLES["server"], "thread_version": "1.3.0", "unconfigured": None,
        "vendor_name": "Synthetic Vendor",
    }
    data.update(overrides)
    return data


def discovered(key, **data):
    return {"type": "router_discovered", "key": key, "data": router_data(**data)}


def removed(key):
    return {"type": "router_removed", "key": key}


def window(*events, end="quiet", truncated=False):
    if not events:
        events = (discovered("synthetic-a"), discovered("synthetic-b", extended=EXTENDED_B, agent=AGENT_B,
                                                        brand="synthetic_brand"))
    return {"events": list(events), "end": end, "truncated": truncated}


EXPECTED_DATASET = {
    "dataset_id": "01SYNTHETICDATASET00000001", "extended_pan_id": EXT_PAN, "pan_id": "1a2b", "channel": 15,
    "preferred": True, "created": "2026-12-01T10:00:00.000000+00:00", "preferred_border_agent_ref": "b1",
    "preferred_extended_address_ref": "x1", "network_name": "Synthetic Mesh", "source": "Synthetic Source",
}
EXPECTED_OTBR = {"extended_address_ref": "x1", "border_agent_ref": "b1", "channel": 15, "extended_pan_id": EXT_PAN}
EXPECTED_ROUTERS = [
    {"extended_address_ref": "x1", "border_agent_ref": "b1", "brand": "homeassistant",
     "vendor_name": "Synthetic Vendor", "model_name": "Synthetic Model", "thread_version": "1.3.0",
     "network_name": "Synthetic Mesh", "extended_pan_id": EXT_PAN, "unconfigured": None, "otbr_entry": True},
    {"extended_address_ref": "x2", "border_agent_ref": "b2", "brand": "synthetic_brand",
     "vendor_name": "Synthetic Vendor", "model_name": "Synthetic Model", "thread_version": "1.3.0",
     "network_name": "Synthetic Mesh", "extended_pan_id": EXT_PAN, "unconfigured": None, "otbr_entry": False},
]
WINDOW = {"seconds": 4.0, "quiet_seconds": 1.5}


class ThreadSocket(SyntheticWebSocket):
    """The two subscriptions recorded as the command they send, so the lease
    guard checks them; the two plain commands go through ``command``."""

    async def _subscription(self, command):
        self.calls.append(("command", {"type": command}))
        if self.hook:
            self.hook(command)
        value = self.values[command]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)

    async def read_system_health(self):
        return await self._subscription(COMMAND)

    async def read_thread_routers(self):
        return await self._subscription(ROUTERS)

    async def read_matter_topology(self):
        return await self._subscription(MATTER)


class ThreadBase(LeaseGuard, health_suite.HealthBase):
    """Every test also proves each send stays inside get_system_health's lease (E0 i)."""

    TOOL = "get_system_health"

    def setUp(self):
        super().setUp()
        self.socket = ThreadSocket(self.values, self.calls)
        self.values.update({DATASETS: {"datasets": [dataset()]}, OTBR: otbr(), ROUTERS: window(),
                            MATTER: MATTER_NOT_LOADED, ENTRIES: []})

    async def read(self, budget=health_suite.BUDGET, factory=None, **arguments):
        request = contracts.validate_list_arguments(arguments, HEALTH)
        return await service.get_system_health(request, session_factory=factory or self.factory,
                                               known_secrets=(SECRET, ID_SECRET), budget=budget,
                                               codec=CursorCodec(HEALTH.name))

    async def radios(self, **arguments):
        # Thread alone unless a test names another radio (A2 added Matter).
        arguments.setdefault("radio", "thread")
        return await self.read(include_radios=True, **arguments)

    async def refused(self, reason, **kwargs):
        with self.assertRaises(GovernanceError) as error:
            await self.read(**kwargs)
        self.assertRefused(reason, error)

    def sent(self):
        return [call[1]["type"] for call in self.calls]


class OptInTests(ThreadBase):
    async def test_without_include_radios_nothing_radio_is_read_or_returned(self):
        for arguments in ({}, {"include_radios": False}):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                self.opened.clear()
                reply = await self.read(**arguments)
                self.assertEqual(set(reply), health_suite.REPLY_KEYS)
                self.assertEqual(self.sent(), [COMMAND])
                self.assertEqual(self.opened, [("system_health",)])
                self.assertEqual(reply["platform"], health_suite.EXPECTED_PLATFORM)
                self.assertEqual(reply["withheld_sections"], [{
                    "section": "radio_networks", "domains": ["matter", "thread", "zha", "zwave_js"],
                    "reason": "opt_in_include_radios",
                    "detail": "Thread, Matter, Z-Wave and Zigbee health: include_radios=true"}])

    async def test_the_reply_without_radios_is_unchanged_but_for_the_withheld_entry(self):
        plain = await self.read()
        with patch.object(service, "SYSTEM_HEALTH_WITHHELD", ()):
            bare = await self.read()
        self.assertEqual(bare["withheld_sections"], [])
        bare["withheld_sections"] = plain["withheld_sections"]
        self.assertEqual(json.dumps(bare, sort_keys=True), json.dumps(plain, sort_keys=True))

    async def test_radio_without_include_radios_is_refused_before_any_read(self):
        for arguments in ({"radio": "thread"}, {"radio": "thread", "include_radios": False}):
            with self.subTest(arguments=arguments):
                await self.refused("invalid_arguments", **arguments)
        self.assertEqual((self.calls, self.opened), ([], []))

    def test_radio_takes_only_thread_or_matter_and_include_radios_only_a_boolean(self):
        for arguments in ({"include_radios": True, "radio": "zha"}, {"include_radios": True, "radio": "Thread"},
                          {"include_radios": True, "radio": ""}, {"include_radios": "true"},
                          {"include_radios": 1}, {"include_radios": True, "radio": ["thread"]}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError):
                contracts.validate_list_arguments(arguments, HEALTH)

    async def test_include_radios_opens_and_sends_the_three_reads_in_order(self):
        # A2: with no radio named, Matter's one read follows Thread's three;
        # A3: then the config entries, which here name no Z-Wave or ZHA entry.
        for arguments, matter in (({"include_radios": True}, True),
                                  ({"include_radios": True, "radio": "thread"}, False)):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                self.opened.clear()
                await self.read(**arguments)
                self.assertEqual(self.sent(), [COMMAND, *RADIO_COMMANDS, *([MATTER, ENTRIES] if matter else [])])
                self.assertEqual(self.opened, [("system_health", *core.RADIO_READS,
                                                *(("matter_topology", "config_entries", "zwave_network_status",
                                                   "zha_devices") if matter else ()))])


class ThreadSectionTests(ThreadBase):
    async def test_the_thread_section_is_projected(self):
        reply = await self.radios()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        radios = reply["radios"]
        # #753/HAMCP675-R1-02: the identifier policy is the Thread section's,
        # not the parent's.
        self.assertEqual(list(radios), ["schema", "requested", "outcome", "thread"])
        self.assertEqual({key: radios[key] for key in ("schema", "requested", "outcome")},
                         {"schema": "radio-health-v1", "requested": ["thread"], "outcome": "ok"})
        thread = radios["thread"]
        self.assertEqual(thread["identifier_policy"], "opaque_per_response_v1")
        self.assertEqual(list(thread), ["outcome", "source", "identifier_policy", "read_at", "complete", "completeness",
                                        "withheld_text_count", "datasets", "otbr", "border_routers",
                                        "upstream_activity"])
        self.assertEqual((thread["outcome"], thread["source"], thread["complete"], thread["completeness"],
                          thread["withheld_text_count"]),
                         ("ok", "core_websocket", True, ["discovery_window_only"], 0))
        self.assertEqual(thread["read_at"], reply["sources"][-1]["observed_at"])
        self.assertEqual(thread["datasets"], {"status": "ok", "items": [EXPECTED_DATASET], "total": 1,
                                              "truncated": False})
        self.assertEqual(thread["otbr"], {"status": "ok", "items": [EXPECTED_OTBR], "total": 1,
                                          "truncated": False})
        self.assertEqual(thread["border_routers"], {
            "status": "ok", "items": EXPECTED_ROUTERS, "total": 2, "truncated": False,
            "window": {**WINDOW, "end": "quiet"}, "coverage": "routers_seen_in_window",
            "discovery": "mdns_browse"})
        self.assertEqual(thread["upstream_activity"], ["dataset_store_read", "otbr_api_read", "mdns_browse"])
        self.assertEqual(reply["withheld_sections"][0]["domains"], ["matter", "zha", "zwave_js"])
        self.assertEqual([(source["source"], source["status"]) for source in reply["sources"]],
                         [("system_health", core.COMPLETE), ("thread_datasets", core.COMPLETE),
                          ("otbr_info", core.COMPLETE), ("thread_routers", core.COMPLETE)])

    async def test_secrets_and_lan_identifiers_never_appear(self):
        rendered = json.dumps(await self.radios())
        for key, needle in NEEDLES.items():
            with self.subTest(key):
                self.assertNotIn(needle, rendered)
        for identifier in (EXTENDED_A, EXTENDED_B, AGENT_A, AGENT_B):
            self.assertNotIn(identifier, rendered)
        for key in ("active_dataset_tlvs", "url", "instance_name", "addresses", "server", "border_agent_id",
                    "extended_address", "preferred_border_agent_id", "preferred_extended_address"):
            with self.subTest(key):
                self.assertNotIn(f'"{key}"', rendered)

    async def test_references_are_shared_across_parts_and_per_response(self):
        # The second OTBR entry is first in Core's order: references follow first use.
        self.values[OTBR] = otbr(otbr_entry(EXTENDED_B, AGENT_B), otbr_entry())
        thread = (await self.radios())["radios"]["thread"]
        self.assertEqual([(item["extended_address_ref"], item["border_agent_ref"])
                          for item in thread["otbr"]["items"]], [("x2", "b2"), ("x1", "b1")])
        self.assertEqual([item["otbr_entry"] for item in thread["border_routers"]["items"]], [True, True])
        self.assertEqual([item["extended_address_ref"] for item in thread["border_routers"]["items"]],
                         ["x1", "x2"])

    async def test_an_otbr_only_identifier_in_router_text_is_withheld(self):
        # EXTENDED_B and AGENT_B come only from otbr/info: they are screened
        # out of router text too.
        self.values[OTBR] = otbr(otbr_entry(EXTENDED_B, AGENT_B))
        self.values[ROUTERS] = window(discovered("synthetic-a", network_name=f"Mesh {EXTENDED_B.upper()}",
                                                 model_name=f"Model {AGENT_B}"))
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        (router,) = thread["border_routers"]["items"]
        self.assertEqual((router["network_name"], router["network_name_withheld"], router["model_name"]),
                         (None, True, None))
        self.assertEqual(thread["withheld_text_count"], 2)
        self.assertNotIn(EXTENDED_B.upper(), json.dumps(reply))

    async def test_an_identifier_in_kept_text_is_withheld(self):
        self.values[ROUTERS] = window(discovered("synthetic-a", network_name=f"Mesh {EXTENDED_B.upper()}"),
                                      discovered("synthetic-b", extended=EXTENDED_B, agent=AGENT_B,
                                                 model_name=f"Model {AGENT_A}"))
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        first, second = thread["border_routers"]["items"]
        self.assertEqual((first["network_name"], first["network_name_withheld"]), (None, True))
        self.assertIsNone(second["model_name"])
        self.assertEqual(thread["withheld_text_count"], 2)
        self.assertEqual((thread["outcome"], thread["complete"]), ("partial", False))
        self.assertIn("text_withheld", thread["completeness"])
        self.assertEqual(reply["partial_reasons"], ["radios_partial"])
        self.assertNotIn(EXTENDED_B.upper(), json.dumps(reply))

    async def test_a_known_secret_in_kept_text_is_redacted(self):
        self.values[ROUTERS] = window(discovered("synthetic-a", vendor_name=f"Vendor {SECRET}"))
        reply = await self.radios()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertGreater(reply["redaction"]["redacted_field_count"], 0)

    async def test_long_text_is_shortened(self):
        self.values[ROUTERS] = window(discovered("synthetic-a", model_name="M" * 300))
        reply = await self.radios()
        model = reply["radios"]["thread"]["border_routers"]["items"][0]["model_name"]
        self.assertTrue(model.startswith("M" * 32))
        self.assertLess(len(model), 100)
        self.assertIn("truncated_text", reply["partial_reasons"])

    async def test_a_removed_router_is_folded_out(self):
        self.values[ROUTERS] = window(discovered("synthetic-a"), discovered("synthetic-b", extended=EXTENDED_B),
                                      removed("synthetic-a"), removed("synthetic-unknown"),
                                      discovered("synthetic-b", extended=EXTENDED_B, model_name="Later Model"))
        routers = (await self.radios())["radios"]["thread"]["border_routers"]
        self.assertEqual((routers["total"], [item["model_name"] for item in routers["items"]]),
                         (1, ["Later Model"]))

    async def test_no_router_seen_is_ok_and_named_window_only(self):
        self.values[ROUTERS] = {"events": [], "end": "window", "truncated": False}
        thread = (await self.radios())["radios"]["thread"]
        self.assertEqual((thread["outcome"], thread["complete"], thread["completeness"]),
                         ("ok", True, ["discovery_window_only"]))
        self.assertEqual(thread["border_routers"]["window"], {**WINDOW, "end": "window"})
        self.assertEqual(thread["border_routers"]["items"], [])

    async def test_a_transport_cap_is_partial_and_named(self):
        self.values[ROUTERS] = window(end="cap", truncated=True)
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        self.assertEqual((thread["outcome"], thread["border_routers"]["truncated"]), ("partial", True))
        self.assertEqual(thread["completeness"], ["discovery_window_only", "routers_capped"])
        self.assertEqual(reply["partial_reasons"], ["radios_partial"])

    async def test_more_routers_than_returned_are_counted(self):
        events = [discovered(f"synthetic-{index:02d}", extended=f"aa11bb22cc33{index:04x}",
                             agent=f"0f1e2d3c4b5a69780f1e2d3c4b5a{index:04x}")
                  for index in range(radio_health.MAX_ROUTERS + 3)]
        self.values[ROUTERS] = window(*events, end="window")
        routers = (await self.radios(budget=10 ** 7))["radios"]["thread"]["border_routers"]
        self.assertEqual((len(routers["items"]), routers["total"], routers["truncated"]),
                         (radio_health.MAX_ROUTERS, radio_health.MAX_ROUTERS + 3, True))

    async def test_more_datasets_than_returned_are_counted(self):
        self.values[DATASETS] = {"datasets": [dataset(index) for index in range(1, 20)]}
        thread = (await self.radios())["radios"]["thread"]
        self.assertEqual((len(thread["datasets"]["items"]), thread["datasets"]["total"],
                          thread["datasets"]["truncated"]), (16, 19, True))
        self.assertIn("datasets_truncated", thread["completeness"])
        self.assertEqual(thread["outcome"], "partial")

    async def test_field_drift_is_named_and_never_copied(self):
        # Each source alone, so each drift check is proved by itself.
        needle = "synthetic-drift-needle"
        drifted = {OTBR: otbr(otbr_entry(synthetic_new_key=needle)),
                   ROUTERS: window(discovered("synthetic-a", synthetic_new_key=needle))}
        clean = copy.deepcopy(self.values)
        for command, value in drifted.items():
            with self.subTest(command=command):
                self.values.update(copy.deepcopy(clean))
                self.values[command] = value
                reply = await self.radios()
                thread = reply["radios"]["thread"]
                self.assertIn("field_drift", thread["completeness"])
                self.assertEqual(thread["outcome"], "partial")
                self.assertNotIn(needle, json.dumps(reply))

    async def test_a_credential_shaped_key_refuses_only_its_part(self):
        self.values[DATASETS] = {"datasets": [dataset(network_key="00112233445566778899aabbccddeeff")]}
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        self.assertEqual(thread["datasets"], {"status": "malformed_upstream_response"})
        self.assertEqual((thread["otbr"]["status"], thread["border_routers"]["status"]), ("ok", "ok"))
        self.assertEqual(thread["outcome"], "partial")
        self.assertNotIn("00112233445566778899aabbccddeeff", json.dumps(reply))

    async def test_a_refused_dataset_still_screens_its_identifiers(self):
        # Cursor r1 HAMCP747-R1-01: the dataset's preferred ids come from no
        # other part; a credential-shaped key refuses the part, and router
        # text that carries them is still withheld.
        extended, agent = "aa11bb22cc33dd99", "0f1e2d3c4b5a69780f1e2d3c4b5a6999"
        self.values[DATASETS] = {"datasets": [dataset(network_key="00112233445566778899aabbccddeeff",
                                                      preferred_extended_address=extended,
                                                      preferred_border_agent_id=agent)]}
        self.values[ROUTERS] = window(discovered("synthetic-a", network_name=f"Mesh {extended.upper()}",
                                                 vendor_name=f"Vendor {agent[:16]}-{agent[16:]}"))
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        self.assertEqual(thread["datasets"], {"status": "malformed_upstream_response"})
        (router,) = thread["border_routers"]["items"]
        self.assertEqual((router["network_name"], router["network_name_withheld"]), (None, True))
        self.assertIsNone(router["vendor_name"])
        self.assertEqual(thread["withheld_text_count"], 2)
        rendered = json.dumps(reply).lower()
        for needle in (extended, agent[:16], "00112233445566778899aabbccddeeff"):
            self.assertNotIn(needle, rendered)

    async def test_malformed_values_refuse_only_their_part(self):
        cases = (
            (OTBR, otbr(otbr_entry(channel="15")), "otbr"),
            (OTBR, otbr(otbr_entry(channel=70000)), "otbr"),
            (OTBR, otbr(otbr_entry(extended_pan_id="not-hex")), "otbr"),
            (OTBR, otbr(otbr_entry(border_agent_id=7)), "otbr"),
            (OTBR, ["synthetic"], "otbr"),
            (OTBR, {"a": "synthetic"}, "otbr"),
            (ROUTERS, window(discovered("synthetic-a", unconfigured="yes")), "border_routers"),
            (ROUTERS, window(discovered("synthetic-a", brand=7)), "border_routers"),
            (ROUTERS, window(discovered("synthetic-a", extended_pan_id=1)), "border_routers"),
            (ROUTERS, {"events": [{"type": "synthetic", "key": "a"}], "end": "quiet", "truncated": False},
             "border_routers"),
            (ROUTERS, {"events": [], "end": "synthetic", "truncated": False}, "border_routers"),
            (DATASETS, {"datasets": "synthetic"}, "datasets"),
            (DATASETS, {"datasets": [dataset(channel="15")]}, "datasets"),
        )
        for command, value, part in cases:
            with self.subTest(command=command, value=value):
                self.setUp()
                self.values[command] = value
                thread = (await self.radios())["radios"]["thread"]
                self.assertEqual(thread[part], {"status": "malformed_upstream_response"})
                self.assertEqual(thread["outcome"], "partial")
                self.assertEqual({name: thread[name]["status"] for name in ("datasets", "otbr", "border_routers")
                                  if name != part}, dict.fromkeys(
                                      [name for name in ("datasets", "otbr", "border_routers") if name != part],
                                      "ok"))

    async def test_an_upstream_bound_is_too_large_not_malformed(self):
        self.values[DATASETS] = {"datasets": [dataset(index) for index in range(1, core_reads.THREAD_MAX_DATASETS + 2)]}
        self.values[OTBR] = {f"{index:016x}": otbr_entry(f"{index:016x}")
                             for index in range(core_reads.OTBR_MAX_ENTRIES + 1)}
        thread = (await self.radios())["radios"]["thread"]
        self.assertEqual((thread["datasets"], thread["otbr"]), ({"status": "upstream_response_too_large"},) * 2)


class FailureTests(ThreadBase):
    def fail_all(self, error):
        for command in RADIO_COMMANDS:
            self.values[command] = error

    async def test_a_non_admin_caller_gets_the_rest_of_the_reply(self):
        # T17: every radio read is admin only in Core.
        self.fail_all(AuthorizationError())
        reply = await self.radios()
        self.assertEqual(reply["platform"], health_suite.EXPECTED_PLATFORM)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["radios_admin_required"]))
        radios = reply["radios"]
        self.assertEqual(radios["outcome"], "radios_admin_required")
        thread = radios["thread"]
        self.assertEqual((thread["outcome"], thread["complete"], thread["upstream_activity"]),
                         ("admin_required", False, []))
        for part in ("datasets", "otbr", "border_routers"):
            self.assertEqual(thread[part], {"status": "admin_required"})
        self.assertEqual(self.sent(), [COMMAND, *RADIO_COMMANDS])

    async def test_an_admin_caller_reads_every_part(self):
        # T18: the same reads with an admin token.
        thread = (await self.radios())["radios"]["thread"]
        self.assertEqual([thread[part]["status"] for part in ("datasets", "otbr", "border_routers")], ["ok"] * 3)

    async def test_no_otbr_integration_is_not_a_failure(self):
        # A house whose border routers are not OpenThread (an eero-only network).
        self.values[OTBR] = HomeAssistantApiError(details={"provider_error_code": "unknown_command"})
        reply = await self.radios()
        thread = reply["radios"]["thread"]
        self.assertEqual(thread["otbr"], {"status": "integration_not_loaded"})
        self.assertEqual((thread["outcome"], reply["radios"]["outcome"], reply["partial_reasons"]),
                         ("ok", "ok", []))
        self.assertEqual(thread["upstream_activity"], ["dataset_store_read", "mdns_browse"])
        self.assertFalse(any(item["otbr_entry"] for item in thread["border_routers"]["items"]))

    async def test_no_thread_integration_at_all(self):
        for code in ("unknown_command", "not_loaded"):
            with self.subTest(code=code):
                self.fail_all(HomeAssistantApiError(details={"provider_error_code": code}))
                reply = await self.radios()
                self.assertEqual((reply["radios"]["thread"]["outcome"], reply["radios"]["outcome"]),
                                 ("integration_not_loaded", "ok"))
                self.assertEqual(reply["radios"]["thread"]["upstream_activity"], [])

    async def test_each_failure_is_closed_and_textless(self):
        needle = "synthetic-failure-text-needle"
        cases = (
            (HomeAssistantApiError(needle, details={"provider_error_code": "otbr_info_failed"}), "read_error"),
            (HomeAssistantApiError(needle), "read_error"),
            (HomeAssistantApiError(needle, details={"provider_error_code": "synthetic_code"}), "read_error"),
            (HomeAssistantTimeoutError(needle), "read_error"),
            (ValueError(needle), "read_error"),
            (HomeAssistantApiError(needle, details={"reason": "response_too_large"}), "upstream_response_too_large"),
        )
        for error, status in cases:
            for command, part in zip(RADIO_COMMANDS, ("datasets", "otbr", "border_routers")):
                with self.subTest(error=type(error).__name__, command=command):
                    self.setUp()
                    self.values[command] = error
                    reply = await self.radios()
                    thread = reply["radios"]["thread"]
                    self.assertEqual(thread[part], {"status": status})
                    self.assertEqual((thread["outcome"], reply["partial_reasons"]), ("partial", ["radios_partial"]))
                    self.assertNotIn(needle, json.dumps(reply))

    async def test_every_part_failing_is_a_read_error_not_a_tool_failure(self):
        self.fail_all(HomeAssistantTimeoutError())
        reply = await self.radios()
        self.assertEqual((reply["radios"]["thread"]["outcome"], reply["radios"]["outcome"]), ("read_error", "partial"))
        self.assertEqual(reply["platform"], health_suite.EXPECTED_PLATFORM)

    async def test_system_health_failing_still_refuses_before_any_radio_read(self):
        self.values[COMMAND] = HomeAssistantApiError("synthetic")
        await self.refused("sources_unavailable", include_radios=True)
        self.assertEqual(self.sent(), [COMMAND])

    async def test_an_authority_change_between_reads_refuses_the_whole_reply(self):
        for command in RADIO_COMMANDS:
            with self.subTest(command=command):
                self.setUp()

                def bump(sent, command=command):
                    if sent == command:
                        self.core.generation += 1
                self.socket.hook = bump
                await self.refused("authority_unavailable", include_radios=True)
                self.assertEqual(self.sent()[-1], command)

    async def test_a_screen_that_fails_closed_refuses(self):
        built = radio_health.thread_section

        def failed(*args, **kwargs):
            section, summary = built(*args, **kwargs)
            return section, dataclasses.replace(summary, failed_closed=True)
        with patch.object(radio_health, "thread_section", failed):
            await self.refused("sanitization_failed", include_radios=True)


class BudgetTests(ThreadBase):
    def many_routers(self, count):
        self.values[ROUTERS] = window(*[
            discovered(f"synthetic-{index:02d}", extended=f"aa11bb22cc33{index:04x}",
                       agent=f"0f1e2d3c4b5a69780f1e2d3c4b5a{index:04x}") for index in range(count)], end="window")

    async def test_routers_are_cut_from_the_end_before_the_reply_refuses(self):
        self.many_routers(10)
        whole = await self.radios()
        size = len(service._compact(whole))
        reply = await self.radios(budget=size - 1)
        self.assertLessEqual(len(service._compact(reply)), size - 1)
        thread = reply["radios"]["thread"]
        routers = thread["border_routers"]
        self.assertLess(len(routers["items"]), 10)
        self.assertEqual(routers["items"], whole["radios"]["thread"]["border_routers"]["items"][:len(routers["items"])])
        self.assertEqual((routers["total"], routers["truncated"], thread["complete"], thread["outcome"]),
                         (10, True, False, "partial"))
        self.assertEqual(reply["radios"]["outcome"], "partial")
        self.assertIn("radios_truncated", reply["partial_reasons"])

    async def test_a_reply_too_large_without_routers_refuses(self):
        self.many_routers(3)
        bare = await self.radios()
        bare["radios"]["thread"]["border_routers"]["items"] = []
        with self.assertRaises(GovernanceError) as error:
            await self.radios(budget=len(service._compact(bare)) - 200)
        self.assertRefused("sources_unavailable", error)

    async def test_a_reply_inside_the_budget_is_not_cut(self):
        self.many_routers(10)
        whole = await self.radios()
        reply = await self.radios(budget=len(service._compact(whole)))
        self.assertEqual(reply, whole)
        self.assertNotIn("radios_truncated", reply["partial_reasons"])


class ProjectionTests(unittest.TestCase):
    def test_otbr_rows_drop_the_dataset_and_url_first(self):
        result = core_reads.project_otbr_info(otbr())
        self.assertEqual(result.status, core.COMPLETE)
        self.assertEqual(result.value, ({"border_agent_id": AGENT_A, "channel": 15, "extended_address": EXTENDED_A,
                                         "extended_pan_id": EXT_PAN},))
        self.assertNotIn(NEEDLES["active_dataset_tlvs"], repr(result))

    def test_router_rows_drop_the_name_addresses_and_server_first(self):
        result = core_reads.project_thread_routers(window())
        self.assertEqual(result.status, core.COMPLETE)
        for needle in NEEDLES.values():
            self.assertNotIn(needle, repr(result))
        self.assertEqual((result.value["end"], result.value["truncated"], result.value["removed"]),
                         ("quiet", False, 0))
        with self.assertRaises(TypeError):
            result.value["end"] = "window"

    def test_router_events_of_another_shape_are_invalid(self):
        for events in ([{"type": "router_discovered", "key": 1, "data": {}}],
                       [{"type": "router_discovered", "key": "a", "data": []}],
                       [{"type": "router_removed"}], ["synthetic"]):
            with self.subTest(events=events):
                result = core_reads.project_thread_routers({"events": events, "end": "quiet", "truncated": False})
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))
        for raw in (None, [], {"events": [], "end": "quiet"}, {"events": [], "end": "quiet", "truncated": 0}):
            with self.subTest(raw=raw):
                self.assertEqual(core_reads.project_thread_routers(raw).reason, "invalid_response")

    def test_dataset_reply_bounds(self):
        for raw in (None, [], {"datasets": {}}):
            with self.subTest(raw=raw):
                self.assertEqual(core_reads.project_thread_datasets(raw).reason, "invalid_response")
        over = core_reads.project_thread_datasets({"datasets": [{}] * (core_reads.THREAD_MAX_DATASETS + 1)})
        self.assertEqual((over.reason, over.observed),
                         ("inventory_bound_exceeded", core_reads.THREAD_MAX_DATASETS + 1))
        at = core_reads.project_thread_datasets({"datasets": [{}] * core_reads.THREAD_MAX_DATASETS})
        self.assertEqual(at.status, core.COMPLETE)

    def test_otbr_reply_bound(self):
        at = {f"{index:016x}": otbr_entry(f"{index:016x}") for index in range(core_reads.OTBR_MAX_ENTRIES)}
        self.assertEqual(core_reads.project_otbr_info(at).status, core.COMPLETE)
        at["synthetic"] = otbr_entry()
        self.assertEqual(core_reads.project_otbr_info(at).reason, "inventory_bound_exceeded")

    def test_extended_pan_ids_are_normalized(self):
        for value in ("11:11:22:22:33:33:44:44", "0x1111222233334444", "1111-2222-3333-4444", EXT_PAN.upper()):
            with self.subTest(value=value):
                self.assertEqual(radio_health._ext_pan_id(value), EXT_PAN)
        for value in ("111122223333444", "11112222333344445", "zz11222233334444", 1111222233334444, ""):
            with self.subTest(value=value), self.assertRaises(radio_health.topology.SectionRefused):
                radio_health._ext_pan_id(value)

    def test_the_closed_sets(self):
        # A3 (HAMCP-675) adds the Z-Wave and Zigbee statuses.
        self.assertEqual(set(radio_health._STATUS_BY_REASON.values()) | {"read_error"}
                         | {"command_unavailable", "provider_failure", "entry_not_found", "not_read"},
                         radio_health.PART_STATUSES)
        self.assertEqual(set(radio_health.UPSTREAM_ACTIVITY), {"datasets", "otbr", "border_routers"})
        self.assertEqual(core_reads._RADIO_CODES, {"unknown_command": "integration_not_loaded",
                                                   "not_loaded": "integration_not_loaded",
                                                   "otbr_info_failed": "provider_failure"})
        self.assertEqual(ws_module.RADIO_ERROR_CODES, set(core_reads._RADIO_CODES))
        self.assertLessEqual(set(core_reads._RADIO_CODES.values()), core.UNAVAILABLE_REASONS)

    def test_a_radio_code_is_mapped_only_for_the_radio_reads(self):
        # The same Core code from another websocket read stays command_failed.
        class Client:
            async def command(self, payload):
                raise HomeAssistantApiError(details={"provider_error_code": "not_loaded"})
        telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        session = core_reads.CoreReadSession(None, Client(), SyntheticCore(), ("thread_datasets", "label_registry"))

        async def both():
            return await session.thread_datasets(), await session.inventory("label_registry")
        datasets, labels = asyncio.run(both())
        self.assertEqual((datasets.reason, labels.reason), ("integration_not_loaded", "command_failed"))


class ContractTests(unittest.TestCase):
    def test_the_three_rows(self):
        for name, command in zip(core.RADIO_READS, RADIO_COMMANDS):
            with self.subTest(name):
                read = core.READS[name]
                self.assertEqual((read.transport, read.command, read.requirement),
                                 ("websocket", command, core.BASIC_WEBSOCKET))

    def test_the_lease_covers_every_radio_send_and_nothing_else(self):
        opened = [("system_health", *core.RADIO_READS)]
        inside = [("command", {"type": command}) for command in (COMMAND, *RADIO_COMMANDS)]
        self.assertEqual(violations("get_system_health", opened, inside), [])
        for command in ("thread/add_dataset_tlv", "thread/set_preferred_dataset", "otbr/create_network",
                        "otbr/set_channel", "matter/node_diagnostics", "zha/devices"):
            with self.subTest(command):
                self.assertEqual(len(violations("get_system_health", opened, [("command", {"type": command})])), 1)

    def test_the_policy_is_v2_and_the_trust_profile_unchanged(self):
        # Ruling E6.
        (row,) = [row for row in capabilities.BETA_NATIVE_CAPABILITIES if row["tool"] == "get_system_health"]
        (matrix,) = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX
                     if row.get("tool") == "get_system_health"]
        self.assertEqual((routing.ANALYTICAL_PROVIDER_POLICIES["get_system_health"]["policy_id"], row["policy"]),
                         ("system_health_read_v2", "system_health_read_v2"))
        self.assertEqual((contracts.SYSTEM_HEALTH.profile, matrix["trust_profile"]),
                         ("system-health-read-v1", "system-health-read-v1"))

    def test_the_reported_window_is_the_window_read(self):
        self.assertEqual((radio_health.WINDOW_SECONDS, radio_health.WINDOW_QUIET),
                         (ws_module.THREAD_ROUTERS_SECONDS, ws_module.THREAD_ROUTERS_QUIET))

    def test_thread_matter_topology_is_byte_identical(self):
        # Ruling E0 (ii): the topology module is imported, never changed.
        changed = subprocess.run(
            ["git", "diff", "--quiet", "origin/main", "--",
             "hass_mcp_engineering_beta/ha_mcp_engineering/thread_matter_topology.py"],
            cwd=ROOT, capture_output=True)
        if changed.returncode == 128:
            self.skipTest("no origin/main in this checkout")
        self.assertEqual(changed.returncode, 0)


class ToolTests(ThreadBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def health(self, **arguments):
        return json.loads(await tool_module.registered_system_health_tool().run(arguments))

    async def test_include_radios_through_the_tool(self):
        response = await self.health(include_radios=True)
        self.assertEqual(response["data"]["radios"]["outcome"], "ok")
        self.assertEqual(response["metadata"]["completeness"], "complete")

    async def test_admin_required_warns_as_partial(self):
        for command in RADIO_COMMANDS:
            self.values[command] = AuthorizationError()
        response = await self.health(include_radios=True)
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._HEALTH_PARTIAL]))
        self.assertEqual(response["data"]["platform"], health_suite.EXPECTED_PLATFORM)

    async def test_refused_arguments_dispatch_nothing(self):
        for arguments in ({"radio": "thread"}, {"include_radios": "true"}, {"include_radios": True, "radio": "zha"}):
            with self.subTest(arguments=arguments):
                response = await self.health(**arguments)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
        self.assertEqual(self.calls, [])


# T6: the bounded router window against a loopback WebSocket peer.
TOKEN = "SYNTHETIC_THREAD_ROUTERS_TOKEN"
SEND = {"id": 1, "type": ROUTERS}
RESULT = {"id": 1, "type": "result", "success": True, "result": None}


def router_event(key, **data):
    return {"id": 1, "type": "event", "event": discovered(key, **data)}


class RouterPeer:
    """One synthetic Core: ``frames`` after the command; then ``drip`` repeats
    ``drip_frame`` every ``drip`` seconds, or ``flood`` sends it without pause."""

    def __init__(self):
        self.frames = [router_event("synthetic-a"), RESULT, router_event("synthetic-b", extended=EXTENDED_B)]
        self.drip = None
        self.flood = False
        self.drip_frame = router_event("synthetic-a")
        self.status = None
        self.auth_type = "auth_ok"
        self.auth_padding = ""
        self.received = []
        self.closed_by_client = asyncio.Event()
        self.done = asyncio.Event()
        self.connections = 0

    async def handler(self, request):
        self.connections += 1
        if self.status is not None:
            self.done.set()
            return web.Response(status=self.status)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        try:
            await socket.send_str('{"type":"auth_required","ha_version":"2026.12.2"}')
            auth = await socket.receive_json()
            assert auth == {"type": "auth", "access_token": TOKEN}
            await socket.send_json({"type": self.auth_type, "ha_version": "2026.12.2" + self.auth_padding})
            reader = asyncio.ensure_future(self.read(socket))
            try:
                await asyncio.sleep(0)
                for frame in self.frames:
                    await (socket.send_str(frame) if type(frame) is str else socket.send_json(frame))
                if self.flood:
                    while not socket.closed:
                        await socket.send_json(self.drip_frame)
                        await asyncio.sleep(0)
                elif self.drip is not None:
                    while not socket.closed:
                        await asyncio.sleep(self.drip)
                        await socket.send_json(self.drip_frame)
                await reader
            finally:
                reader.cancel()
        except (Exception, asyncio.CancelledError):
            pass
        finally:
            await socket.close()
            self.done.set()
        return socket

    async def read(self, socket):
        while True:
            message = await socket.receive()
            if message.type == web.WSMsgType.TEXT:
                self.received.append(json.loads(message.data))
                continue
            if message.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSING, web.WSMsgType.CLOSED):
                self.closed_by_client.set()
            return


class RouterTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = None
        # The debug loop logs each loopback server start at INFO.
        quiet = logging.getLogger("asyncio")
        self.addCleanup(quiet.setLevel, quiet.level)
        quiet.setLevel(logging.WARNING)
        self.peer = RouterPeer()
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
        # The server stops on real time, also after a test that failed mid-read.
        if self.clock is not None:
            self.clock.restore()
        if self.peer.connections:
            # Each handler has ended before the server stops.
            await asyncio.wait_for(self.peer.done.wait(), 3)
        await self.runner.cleanup()

    def virtual_clock(self):
        """HAMCP-827: the read's window and quiet period on a clock real time never moves."""
        self.clock = VirtualClock(asyncio.get_running_loop())
        return self.clock

    def assertElapsed(self, clock, started, expected):
        # The delta only absorbs float rounding of the large virtual readings.
        self.assertAlmostEqual(clock.time() - started, expected, delta=1e-6)

    async def read(self, seconds=0.8, quiet=0.2):
        return await self.client.read_thread_routers(seconds=seconds, quiet=quiet)

    async def assertClosed(self):
        await asyncio.wait_for(self.peer.done.wait(), 3)
        self.assertTrue(self.peer.closed_by_client.is_set())
        # Only the one command; never an unsubscribe or any other frame.
        self.assertIn(self.peer.received, ([], [SEND]))

    async def test_quiet_ends_the_window_with_events_before_and_after_the_result(self):
        clock = self.virtual_clock()
        started = clock.time()
        value = await self.read(seconds=2.0, quiet=0.2)
        self.assertElapsed(clock, started, 0.2)
        self.assertEqual(value, {"events": [self.peer.frames[0]["event"], self.peer.frames[2]["event"]],
                                 "end": "quiet", "truncated": False})
        await self.assertClosed()
        self.assertEqual((self.peer.received, self.peer.connections), ([SEND], 1))
        self.assertEqual((self.telemetry.ha_request_count, self.telemetry.ha_active_requests), (1, 0))

    async def test_no_router_runs_the_whole_window(self):
        self.peer.frames = [RESULT]
        clock = self.virtual_clock()
        started = clock.time()
        value = await self.read(seconds=0.5, quiet=0.1)
        self.assertElapsed(clock, started, 0.5)
        self.assertEqual(value, {"events": [], "end": "window", "truncated": False})
        await self.assertClosed()

    async def test_a_router_that_keeps_answering_is_cut_at_the_window(self):
        self.peer.drip = 0.05
        clock = self.virtual_clock()
        started = clock.time()
        value = await self.read(seconds=0.5, quiet=0.2)
        self.assertElapsed(clock, started, 0.5)
        self.assertEqual((value["end"], value["truncated"]), ("window", False))
        await self.assertClosed()

    async def test_one_router_past_the_cap_ends_the_read_truncated(self):
        cap = ws_module.THREAD_ROUTERS_MAX
        self.peer.frames = [RESULT] + [router_event(f"synthetic-{index:03d}") for index in range(cap + 5)]
        value = await self.read(seconds=2.0)
        self.assertEqual((len(value["events"]), value["end"], value["truncated"]), (cap, "cap", True))
        await self.assertClosed()

    async def test_exactly_the_cap_is_not_truncated(self):
        cap = ws_module.THREAD_ROUTERS_MAX
        self.peer.frames = [RESULT] + [router_event(f"synthetic-{index:03d}") for index in range(cap)]
        value = await self.read(seconds=2.0)
        self.assertEqual((len(value["events"]), value["end"], value["truncated"]), (cap, "quiet", False))

    async def test_a_flood_is_cut_at_the_frame_cap(self):
        self.peer.frames = [RESULT]
        self.peer.flood = True
        value = await self.read(seconds=4.0, quiet=4.0)
        self.assertEqual((value["end"], value["truncated"]), ("cap", True))
        self.assertLessEqual(len(value["events"]), ws_module.THREAD_ROUTERS_FRAMES)
        await self.assertClosed()

    async def test_the_cap_before_the_result_is_malformed(self):
        cap = ws_module.THREAD_ROUTERS_MAX
        self.peer.frames = [router_event(f"synthetic-{index:03d}") for index in range(cap + 1)]
        with self.assertRaises(HomeAssistantApiError):
            await self.read(seconds=2.0)
        await self.assertClosed()

    async def test_no_result_in_the_window_is_a_timeout(self):
        for frames in ([], [router_event("synthetic-a")]):
            self.peer = RouterPeer()
            self.peer.frames = frames
            with self.subTest(frames=len(frames)), self.assertRaises(HomeAssistantTimeoutError):
                await self.read(seconds=0.3, quiet=0.1)
            await self.assertClosed()
            self.assertTrue(self.telemetry.timeout_occurred)

    async def test_core_error_codes(self):
        for code, error in (("unknown_command", HomeAssistantApiError), ("unauthorized", AuthorizationError),
                            ("forbidden", AuthorizationError), ("synthetic_code", HomeAssistantApiError)):
            self.peer = RouterPeer()
            self.peer.frames = [{"id": 1, "type": "result", "success": False,
                                 "error": {"code": code, "message": "synthetic-message-needle"}}]
            with self.subTest(code=code), self.assertRaises(error) as found:
                await self.read()
            self.assertNotIn("synthetic-message-needle", repr(found.exception.details))
            self.assertEqual(found.exception.details.get("provider_error_code"),
                             code if code == "unknown_command" else None)
            await self.assertClosed()

    async def test_malformed_frames_refuse(self):
        frames = (
            "not json",
            {"id": 1, "type": "event", "event": {"type": "router_discovered", "key": "a"}},
            {"id": 1, "type": "event", "event": {"type": "router_discovered", "key": 1, "data": {}}},
            {"id": 1, "type": "event", "event": {"type": "router_removed", "key": "a", "data": {}}},
            {"id": 1, "type": "event", "event": {"type": "synthetic", "key": "a"}},
            {"id": 2, "type": "event", "event": {"type": "router_removed", "key": "a"}},
            {"id": 1, "type": "event", "event": {"type": "router_removed", "key": "a"}, "extra": 1},
            {"id": 2, "type": "result", "success": True, "result": None},
            '{"id": 1, "id": 1, "type": "result", "success": true, "result": null}',
            '{"id": 1, "type": "result", "success": true, "result": NaN}',
        )
        for frame in frames:
            self.peer = RouterPeer()
            self.peer.frames = [RESULT, frame] if not (type(frame) is dict and frame.get("type") == "result") \
                else [frame]
            with self.subTest(frame=frame), self.assertRaises(HomeAssistantApiError):
                await self.read()
            await self.assertClosed()

    async def test_a_second_result_refuses(self):
        self.peer.frames = [RESULT, RESULT]
        with self.assertRaises(HomeAssistantApiError):
            await self.read()

    async def test_an_oversize_frame_refuses(self):
        big = "x" * ws_module.THREAD_ROUTERS_FRAME_BYTES
        self.peer.frames = [RESULT, router_event("synthetic-a", model_name=big)]
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await self.assertClosed()

    async def test_a_frame_at_the_cap_is_read(self):
        event = router_event("synthetic-a", model_name="")
        pad = ws_module.THREAD_ROUTERS_FRAME_BYTES - len(json.dumps(event))
        event = router_event("synthetic-a", model_name="m" * pad)
        self.assertEqual(len(json.dumps(event)), ws_module.THREAD_ROUTERS_FRAME_BYTES)
        self.peer.frames = [RESULT, event]
        value = await self.read(seconds=2.0, quiet=0.2)
        self.assertEqual(value["events"], [event["event"]])
        await self.assertClosed()

    async def test_an_oversize_auth_frame_refuses_before_the_command(self):
        self.peer.auth_padding = "x" * ws_module.SYSTEM_HEALTH_AUTH_BYTES
        with self.assertRaises(HomeAssistantApiError):
            await self.read()
        await self.assertClosed()
        self.assertEqual(self.peer.received, [])

    async def test_handshake_and_auth_refusals_send_no_command(self):
        for status, error in ((401, AuthorizationError), (403, AuthorizationError), (500, HomeAssistantApiError)):
            self.peer = RouterPeer()
            self.peer.status = status
            with self.subTest(status=status), self.assertRaises(error):
                await self.read()
            self.assertEqual(self.peer.received, [])
        self.peer = RouterPeer()
        self.peer.auth_type = "auth_invalid"
        with self.assertRaises(AuthorizationError) as found:
            await self.read()
        self.assertTrue(found.exception.call_not_sent)
        await asyncio.wait_for(self.peer.done.wait(), 3)
        self.assertEqual(self.peer.received, [])

    async def test_no_dispatch_authority_sends_nothing(self):
        self.telemetry.core_dispatch_authorizer = lambda: False
        with self.assertRaises(ws_module.HomeAssistantUnavailableError):
            await self.read()
        self.assertEqual(self.peer.connections, 0)

    async def test_authority_lost_in_the_window_publishes_nothing(self):
        calls = []

        def authorizer():
            calls.append(1)
            return len(calls) < 3
        self.telemetry.core_dispatch_authorizer = authorizer
        with self.assertRaises(ws_module.HomeAssistantUnavailableError):
            await self.read()
        await self.assertClosed()

    async def test_a_router_before_the_result_starts_the_quiet_at_the_result(self):
        self.peer.frames = [router_event("synthetic-a"), RESULT]
        clock = self.virtual_clock()
        started = clock.time()
        value = await self.read(seconds=2.0, quiet=0.2)
        self.assertElapsed(clock, started, 0.2)
        self.assertEqual(value, {"events": [self.peer.frames[0]["event"]], "end": "quiet", "truncated": False})
        await self.assertClosed()

    async def test_the_byte_cap_ends_the_read_truncated(self):
        self.peer.frames = [RESULT] + [router_event(f"synthetic-{index:03d}", model_name="m" * 400)
                                       for index in range(20)]
        with patch.object(ws_module, "THREAD_ROUTERS_BYTES", 6000):
            value = await self.read(seconds=2.0)
        self.assertEqual((value["end"], value["truncated"]), ("cap", True))
        self.assertLess(0, len(value["events"]))
        self.assertLess(len(value["events"]), 20)
        await self.assertClosed()

    async def test_authority_lost_after_authentication_sends_no_command(self):
        calls = []

        def authorizer():
            calls.append(1)
            return len(calls) < 2
        self.telemetry.core_dispatch_authorizer = authorizer
        with self.assertRaises(ws_module.HomeAssistantUnavailableError):
            await self.read()
        await self.assertClosed()
        self.assertEqual((self.peer.received, self.peer.connections, len(calls)), ([], 1, 2))

    def test_the_window_arguments_are_bounded(self):
        for seconds, quiet in ((0, 0.1), (4.1, 1.0), (1.0, 2.0), (1.0, 0), (float("nan"), 1.0),
                               (float("inf"), 1.0), ("1", 0.5), (True, 0.5)):
            with self.subTest(seconds=seconds, quiet=quiet), self.assertRaises(ValueError):
                asyncio.run(self.client.read_thread_routers(seconds=seconds, quiet=quiet))


# T7: the plain command path keeps a bounded Core code for the radio reads only.
class RadioCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        quiet = logging.getLogger("asyncio")
        self.addCleanup(quiet.setLevel, quiet.level)
        quiet.setLevel(logging.WARNING)
        self.peer = HealthPeer()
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
            websocket_url=f"ws://127.0.0.1:{port}/api/websocket", ha_token=HEALTH_TOKEN,
            ha_timeout_seconds=2.0))
        self.telemetry, self.token = begin_request()
        self.telemetry.core_dispatch_authorizer = lambda: True

    async def asyncTearDown(self):
        end_request(self.token)
        await self.runner.cleanup()

    async def refusal(self, command, code):
        self.peer = HealthPeer()
        self.peer.frames = [{"id": 1, "type": "result", "success": False,
                             "error": {"code": code, "message": "synthetic-message-needle"}}]
        with self.assertRaises(HomeAssistantApiError) as found:
            await self.client.command({"type": command})
        await asyncio.wait_for(self.peer.done.wait(), 3)
        self.assertEqual(self.peer.received, [{"id": 1, "type": command}])
        self.assertNotIn("synthetic-message-needle", repr(found.exception.details))
        return found.exception.details

    async def test_each_radio_code_is_kept(self):
        for command in sorted(ws_module.RADIO_COMMANDS):
            for code in sorted(ws_module.RADIO_ERROR_CODES):
                with self.subTest(command=command, code=code):
                    details = await self.refusal(command, code)
                    self.assertEqual(details.get("provider_error_code"), code)

    async def test_another_code_or_command_keeps_no_code(self):
        for command, code in (("thread/list_datasets", "synthetic_code"), ("otbr/info", "home_assistant_error"),
                              ("config/entity_registry/list", "not_loaded"),
                              ("config/entity_registry/list", "unknown_command")):
            with self.subTest(command=command, code=code):
                details = await self.refusal(command, code)
                self.assertNotIn("provider_error_code", details)


if __name__ == "__main__":
    unittest.main()
