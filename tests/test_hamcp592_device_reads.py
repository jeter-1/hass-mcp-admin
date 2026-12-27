"""HAMCP-592 A8: the native device read covers ``ha_get_device``.

``list_devices`` keeps its 2.13 query mode and adds, as decided in the
approved 2.14.0 decision sheet (B5 "devices: integration diagnostics as an
accepted difference"):

- summary fields on every row: ``sw_version``, ``via_device_id``,
  ``integration_type`` and ``integration_sources`` (ha-mcp 9.2.0
  ``_extract_zigbee_info`` and ``_classify_integration``) and
  ``effective_area_id`` (the device's area, else its main-device parent's);
- list filters ``area_id`` (effective area), ``integration`` (a named type or an
  identifier domain) and ``manufacturer`` (substring), with ``total_devices``,
  ``detail_level`` and the filter echoes;
- ``detail_level="full"``: the registry detail, the registry pairs through the
  reviewed HAMCP-319 pair allowlist, and the device's entities;
- an exact lookup by ``device_id`` or ``entity_id`` that serves the full row,
  with ``errors``, ``queried_by`` and ``queried_entity_id``.

Every refusal happens before any Core read. Synthetic Core fakes only; nothing
is contacted.
"""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from test_hamcp592_parity_matrix import native  # noqa: E402
from test_hamcp592_registry_reads import RegistryTestCase, types  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.registry_pairs import (  # noqa: E402
    CONNECTION_FORMATS,
    IDENTIFIER_FORMATS,
    project_registry_pairs,
)
from ha_mcp_engineering.tools import compatibility  # noqa: E402

DEVICE_LIST = "config/device_registry/list"
ENTITY_LIST = "config/entity_registry/list"
IEEE = "0x00124b0012345678"
SUMMARY_KEYS = {
    "id", "name", "manufacturer", "model", "area_id", "disabled_by", "sw_version",
    "via_device_id", "integration_type", "integration_sources", "effective_area_id",
    # HAMCP-677 (release 2.17.0 B2): the derived device identifiers, on every row.
    "ieee_address", "node_id",
}
FULL_KEYS = SUMMARY_KEYS | {
    "name_by_user", "default_name", "hw_version", "serial_number", "labels",
    "config_entries", "connections", "identifiers", "entities", "entity_count",
}


# HAMCP-652: moved here with the pair allowlist, from the test of the removed
# delegated device read. A pair passes only with a listed name and an exact value.
CONNECTION_POSITIVES = [
    ["mac", "aa:bb:cc:dd:ee:21"],
    ["bluetooth", "AA:BB:CC:DD:EE:22"],
    ["zigbee", "00:11:22:33:44:55:66:23"],
    ["upnp", "uuid:12345678-90ab-cdef-1234-567890abcd24"],
    ["ieee", "0x00124b0000000025"],
    ["ieee", "00:12:4b:00:00:00:00:26"],
]
IDENTIFIER_POSITIVES = [
    ["zha", "00:11:22:33:44:55:66:31"],
    ["zwave_js", "3967641190-32"],
    ["zwave_js", "3967641190-32-1"],
    ["zwave_js", "3967641190-32-271:4098:52"],
    ["matter", "deviceid_0123456789ABCDEF-00000000000000C3-MatterNodeDevice"],
    ["matter", "deviceid_0123456789ABCDEF-00000000000000C3-4"],
    ["mqtt", "zigbee2mqtt_0x00124b0000000035"],
    ["mqtt", "zigbee2mqtt_bridge_0x00124b0000000036"],
    ["hassio", "core"],
    ["hassio", "supervisor"],
    ["hassio", "host"],
    ["hassio", "OS"],
]
# Every one is withheld, both as a connection and as an identifier. CANARY marks
# a value that may appear nowhere in the reply.
PAIR_NEGATIVES = [
    # Names of Thread, Zigbee and other credentials
    ["network_key", "CANARY-network"],
    ["pskc", "CANARY-pskc"],
    ["active_dataset_tlvs", "CANARY-tlvs"],
    ["dataset", "CANARY-dataset"],
    ["zha_network_key", "CANARY-zha-network"],
    ["mac_key", "CANARY-mac-key"],
    ["api_key", "CANARY-api-key"],
    ["thread_credential", "CANARY-thread"],
    ["password", "CANARY-password"],
    # A listed name in another case or with more text, and a value that would pass
    ["MAC", "de:ad:be:ef:00:01"],
    ["Zha", "de:ad:be:ef:00:00:00:02"],
    ["mac_", "de:ad:be:ef:00:03"],
    ["zha_group", "de:ad:be:ef:00:00:00:04"],
    # A listed name and a value in another form
    ["mac", "CANARY-mac"],
    ["mac", "DE:AD:BE:EF:00:05"],
    ["mac", "de:ad:be:ef:00:05 CANARY"],
    ["mac", "CANARY de:ad:be:ef:00:05"],
    ["mac", ""],
    ["bluetooth", "DE:AD:BE:EF:00"],
    ["zigbee", "de:ad:be:ef:00:00:06"],
    ["zha", "de:ad:be:ef:00:00:06"],
    ["upnp", "uuid:CANARY"],
    ["ieee", "0xCANARY"],
    ["mqtt", "home/CANARY"],
    ["matter", "serial_CANARY"],
    ["zwave_js", "3967641190-77-g1"],
    ["hassio", "a0d7b954_CANARY"],
    ["hassio", "mount_synthetic77"],
    # Not a pair of two texts
    ["CANARY-one"],
    ["mac", "de:ad:be:ef:00:07", "CANARY-three"],
    [7, "CANARY-number"],
    ["mac", 8],
    [None, "CANARY-null"],
    ["mac", None],
    [["CANARY-nested"], "aa:bb:cc:dd:ee:41"],
    ["mac", ["de:ad:be:ef:00:08"]],
    [{"k": "CANARY-object"}, "aa:bb:cc:dd:ee:42"],
    ["mac", {"k": "CANARY-object"}],
    {"k": "CANARY", "l": "CANARY"},
    "CANARY-text",
    7,
    None,
]


def core_device(device_id, *, identifiers=(), connections=(), manufacturer="Synthetic",
                area_id=None, parent=None, **changes):
    """One synthetic config/device_registry/list row in Core's shape."""
    row = {
        "area_id": area_id, "config_entries": ["01SYNTHETICENTRY"], "configuration_url": None,
        "connections": [list(pair) for pair in connections], "created_at": 0.0,
        "disabled_by": None, "entry_type": None, "hw_version": None, "id": device_id,
        "identifiers": [list(pair) for pair in identifiers], "labels": [],
        "manufacturer": manufacturer, "model": "S1", "model_id": None, "modified_at": 0.0,
        "name": f"Synthetic {device_id}", "name_by_user": None, "parent_device_id": parent,
        "primary_config_entry": "01SYNTHETICENTRY", "serial_number": None,
        "sw_version": "1.0.0", "via_device_id": parent,
    }
    row.update(changes)
    return row


def core_entity(entity_id, device_id, name=None, original_name="Synthetic entity",
                platform="synthetic"):
    return {"entity_id": entity_id, "device_id": device_id, "name": name,
            "original_name": original_name, "platform": platform, "area_id": None}


ZHA = core_device("synthetic-zha", identifiers=[("zha", "00:11:22:33:44:55:66:77")],
                  manufacturer="Synthetic Zigbee", area_id="synthetic_kitchen")
Z2M = core_device("synthetic-z2m", identifiers=[("mqtt", f"zigbee2mqtt_{IEEE}")],
                  manufacturer="Synthetic Button")
MQTT = core_device("synthetic-mqtt", identifiers=[("mqtt", "synthetic_node")])
ZWAVE = core_device("synthetic-zwave", identifiers=[("zwave_js", "1234-5")])
HUB = core_device("synthetic-hub", identifiers=[("hue", "synthetic-bridge"), ("matter", "x"),
                                                ("hue", "again")],
                  area_id="synthetic_office")
CHILD = core_device("synthetic-child", parent="synthetic-hub")
BARE = core_device("synthetic-bare")
REGISTRY = [ZHA, Z2M, MQTT, ZWAVE, HUB, CHILD, BARE]
ENTITIES = [
    core_entity("sensor.synthetic_child_b", "synthetic-child", platform="hue"),
    core_entity("light.synthetic_child_a", "synthetic-child", name="Child lamp", platform="hue"),
    core_entity("switch.synthetic_zha", "synthetic-zha", platform="zha"),
    core_entity("sun.synthetic", None, platform="sun"),
]


def rows_by_id(reply):
    return {row["id"]: row for row in reply["data"]["devices"]}


async def listed(ws_map=None, **kwargs):
    reply, _, ws = await native(lambda: compatibility.list_devices(**kwargs),
                                ws_map=ws_map or {DEVICE_LIST: REGISTRY, ENTITY_LIST: ENTITIES})
    return reply, ws


class DeviceSummaryTests(RegistryTestCase):

    async def test_the_plain_list_reads_only_the_device_registry_and_adds_summary_fields(self):
        reply, ws = await listed()
        self.assertEqual(types(ws), [DEVICE_LIST])
        data = reply["data"]
        self.assertEqual((data["total"], data["total_devices"], data["detail_level"]),
                         (7, 7, "summary"))
        for key in ("integration_filter", "area_filter", "manufacturer_filter", "filters",
                    "errors", "queried_by", "queried_entity_id"):
            self.assertNotIn(key, data)
        for row in data["devices"]:
            self.assertEqual(set(row), SUMMARY_KEYS)
        self.assertEqual(rows_by_id(reply)["synthetic-zha"], {
            "id": "synthetic-zha", "name": "Synthetic synthetic-zha",
            "manufacturer": "Synthetic Zigbee", "model": "S1", "area_id": "synthetic_kitchen",
            "disabled_by": None, "sw_version": "1.0.0", "via_device_id": None,
            "integration_type": "zha", "integration_sources": ["zha"],
            "effective_area_id": "synthetic_kitchen",
            "ieee_address": "00:11:22:33:44:55:66:77", "node_id": None,  # HAMCP-677
        })

    async def test_each_registry_command_is_sent_exactly(self):
        # Cursor #612 r1 (R1-01): no caller argument reaches either command.
        device = (({"type": DEVICE_LIST},), {})
        entity = (({"type": ENTITY_LIST},), {})
        for kwargs, expected in (
            ({}, [device]),
            ({"query": "synthetic", "area_id": "synthetic_office", "integration": "hue",
              "manufacturer": "synthetic"}, [device]),
            ({"detail_level": "full"}, [device, entity]),
            ({"device_id": "synthetic-zha"}, [device, entity]),
            ({"entity_id": "switch.synthetic_zha"}, [device, entity]),
        ):
            with self.subTest(kwargs=kwargs):
                _, ws = await listed(**kwargs)
                self.assertEqual([(call.args, call.kwargs) for call in ws.await_args_list],
                                 expected)

    async def test_integration_type_follows_the_upstream_classification(self):
        reply, _ = await listed()
        rows = rows_by_id(reply)
        self.assertEqual(
            {device_id: (row["integration_type"], row["integration_sources"])
             for device_id, row in rows.items()},
            {"synthetic-zha": ("zha", ["zha"]), "synthetic-z2m": ("zigbee2mqtt", ["mqtt"]),
             "synthetic-mqtt": ("mqtt", ["mqtt"]), "synthetic-zwave": ("zwave_js", ["zwave_js"]),
             "synthetic-hub": ("hue", ["hue", "matter"]), "synthetic-child": ("unknown", []),
             "synthetic-bare": ("unknown", [])})

    async def test_classification_precedence_and_odd_identifiers(self):
        cases = [
            # zha wins over zigbee2mqtt; zigbee2mqtt over zwave_js; zwave_js over mqtt.
            ([("mqtt", f"zigbee2mqtt_{IEEE}"), ("zha", "x")], "zha", ["mqtt", "zha"]),
            ([("zwave_js", "1-2"), ("mqtt", "ZIGBEE2MQTT_bridge")], "zigbee2mqtt",
             ["zwave_js", "mqtt"]),
            ([("mqtt", "plain"), ("zwave_js", "1-2")], "zwave_js", ["mqtt", "zwave_js"]),
            ([("hue", "x"), ("mqtt", "plain")], "mqtt", ["hue", "mqtt"]),
            # Short, non-list and non-string-domain entries are skipped; values may be any type.
            ([["solo"], "hue", [7, "x"], ["synthetic", 1, "extra"]], "synthetic", ["synthetic"]),
        ]
        for identifiers, expected_type, expected_sources in cases:
            with self.subTest(identifiers=identifiers):
                device = core_device("synthetic-odd", identifiers=())
                device["identifiers"] = [list(item) if isinstance(item, tuple) else item
                                         for item in identifiers]
                reply, _ = await listed({DEVICE_LIST: [device]})
                row = reply["data"]["devices"][0]
                self.assertEqual((row["integration_type"], row["integration_sources"]),
                                 (expected_type, expected_sources))
        for value in (None, "zha", {"zha": "x"}):
            with self.subTest(identifiers=value):
                reply, _ = await listed({DEVICE_LIST: [core_device("synthetic-odd",
                                                                   identifiers=value or ())
                                                       | {"identifiers": value}]})
                row = reply["data"]["devices"][0]
                self.assertEqual((row["integration_type"], row["integration_sources"]),
                                 ("unknown", []))

    async def test_effective_area_comes_from_the_main_device_parent(self):
        grandchild = core_device("synthetic-grandchild", parent="synthetic-child")
        reply, _ = await listed({DEVICE_LIST: [*REGISTRY, grandchild]})
        rows = rows_by_id(reply)
        self.assertEqual((rows["synthetic-child"]["area_id"],
                          rows["synthetic-child"]["effective_area_id"]),
                         (None, "synthetic_office"))
        # Only a main-device parent lends its area.
        self.assertIsNone(rows["synthetic-grandchild"]["effective_area_id"])
        self.assertIsNone(rows["synthetic-bare"]["effective_area_id"])

    async def test_a_parent_with_conflicting_rows_lends_no_area(self):
        conflicting = core_device("synthetic-hub", area_id="synthetic_attic")
        reply, _ = await listed({DEVICE_LIST: [HUB, conflicting, CHILD]})
        child = [row for row in reply["data"]["devices"] if row["id"] == "synthetic-child"][0]
        self.assertIsNone(child["effective_area_id"])

    async def test_a_user_name_wins(self):
        reply, _ = await listed({DEVICE_LIST: [core_device("synthetic-a", name_by_user="Renamed")]})
        self.assertEqual(reply["data"]["devices"][0]["name"], "Renamed")


class DeviceFilterTests(RegistryTestCase):

    async def ids(self, **kwargs):
        reply, ws = await listed(**kwargs)
        self.assertTrue(reply["success"], reply)
        return sorted(row["id"] for row in reply["data"]["devices"]), reply["data"], ws

    async def test_area_filter_uses_the_effective_area(self):
        ids, data, ws = await self.ids(area_id="synthetic_office")
        self.assertEqual(ids, ["synthetic-child", "synthetic-hub"])
        self.assertEqual(types(ws), [DEVICE_LIST])
        self.assertEqual((data["area_filter"], data["filters"], data["total_devices"]),
                         ("synthetic_office", ["area_id=synthetic_office"], 7))

    async def test_manufacturer_filter_is_a_case_insensitive_substring(self):
        ids, data, _ = await self.ids(manufacturer="ZIGBEE")
        self.assertEqual(ids, ["synthetic-zha"])
        self.assertEqual((data["manufacturer_filter"], data["filters"]),
                         ("ZIGBEE", ["manufacturer=ZIGBEE"]))
        reply, _ = await listed({DEVICE_LIST: [core_device("synthetic-a", manufacturer=None)]},
                                manufacturer="synthetic")
        self.assertEqual(reply["data"]["devices"], [])

    async def test_integration_filter_matches_a_named_type_or_a_source(self):
        cases = {
            "zigbee2mqtt": ["synthetic-z2m"],
            "zha": ["synthetic-zha"],
            "zwave_js": ["synthetic-zwave"],
            # Not a named type: any device with an mqtt identifier, z2m included.
            "mqtt": ["synthetic-mqtt", "synthetic-z2m"],
            "matter": ["synthetic-hub"],
            "unknown": [],
            " ZHA ": ["synthetic-zha"],
        }
        for integration, expected in cases.items():
            with self.subTest(integration=integration):
                ids, data, _ = await self.ids(integration=integration)
                self.assertEqual(ids, expected)
                normalized = integration.strip().lower()
                self.assertEqual((data["integration_filter"], data["filters"]),
                                 (normalized, [f"integration={normalized}"]))

    async def test_filters_combine_with_each_other_and_with_query(self):
        ids, data, _ = await self.ids(integration="hue", area_id="synthetic_office",
                                      manufacturer="synthetic")
        self.assertEqual(ids, ["synthetic-hub"])
        self.assertEqual(data["filters"], ["integration=hue", "area_id=synthetic_office",
                                           "manufacturer=synthetic"])
        ids, _, _ = await self.ids(integration="mqtt", query="z2m")
        self.assertEqual(ids, ["synthetic-z2m"])
        ids, _, _ = await self.ids(area_id="synthetic_office", query="zha")
        self.assertEqual(ids, [])

    async def test_empty_filters_are_not_echoed(self):
        _, data, _ = await self.ids(integration="  ", area_id="", manufacturer="")
        self.assertEqual(data["total"], 7)
        self.assertNotIn("filters", data)


class DeviceFullTests(RegistryTestCase):

    async def test_full_rows_add_registry_detail_and_entities(self):
        hub = core_device("synthetic-hub", area_id="synthetic_office",
                          identifiers=[("matter", "deviceid_0123456789ABCDEF-00000000000000A1-1")],
                          connections=[("mac", "aa:bb:cc:dd:ee:01")],
                          name_by_user="Hub", hw_version="2", serial_number="SYNTH-1",
                          labels=["synthetic_label"], config_entries=["01SYNTHA", "01SYNTHB"])
        reply, ws = await listed({DEVICE_LIST: [hub, CHILD], ENTITY_LIST: ENTITIES},
                                 detail_level="full")
        self.assertEqual(types(ws), [DEVICE_LIST, ENTITY_LIST])
        self.assertEqual(reply["data"]["detail_level"], "full")
        rows = rows_by_id(reply)
        for row in rows.values():
            self.assertEqual(set(row), FULL_KEYS)
        self.assertEqual({key: rows["synthetic-hub"][key] for key in FULL_KEYS - SUMMARY_KEYS}, {
            "name_by_user": "Hub", "default_name": "Synthetic synthetic-hub", "hw_version": "2",
            "serial_number": "SYNTH-1", "labels": ["synthetic_label"],
            "config_entries": ["01SYNTHA", "01SYNTHB"],
            "connections": [["mac", "aa:bb:cc:dd:ee:01"]],
            "identifiers": [["matter", "deviceid_0123456789ABCDEF-00000000000000A1-1"]],
            "entities": [], "entity_count": 0,
        })
        self.assertEqual(rows["synthetic-hub"]["name"], "Hub")
        # Entities sorted by entity_id; name is the registry name, else the original name.
        self.assertEqual(rows["synthetic-child"]["entities"], [
            {"entity_id": "light.synthetic_child_a", "name": "Child lamp", "platform": "hue"},
            {"entity_id": "sensor.synthetic_child_b", "name": "Synthetic entity",
             "platform": "hue"},
        ])
        self.assertEqual(rows["synthetic-child"]["entity_count"], 2)

    async def test_registry_pairs_outside_the_allowlist_are_withheld_and_counted(self):
        device = core_device(
            "synthetic-pairs",
            identifiers=[("zha", "00:11:22:33:44:55:66:77"), ("synthetic", "secret-value"),
                         ("zha", "00:11:22:33:44:55:66:77")],
            connections=[("mac", "AA:BB:CC:DD:EE:01"), ("bluetooth", "AA:BB:CC:DD:EE:02")])
        device["connections"].append(["mac"])
        reply, _ = await listed({DEVICE_LIST: [device], ENTITY_LIST: []}, detail_level="full")
        row = reply["data"]["devices"][0]
        self.assertEqual(row["identifiers"], [["zha", "00:11:22:33:44:55:66:77"]])
        self.assertEqual(row["connections"], [["bluetooth", "AA:BB:CC:DD:EE:02"]])
        self.assertEqual(row["registry_pairs_withheld"], {"connections": 2, "identifiers": 1})
        self.assertNotIn("secret-value", str(reply))
        # The withheld pair still names its domain as a source.
        self.assertEqual(row["integration_sources"], ["zha", "synthetic"])
        for name in ("connections", "identifiers"):
            with self.subTest(name=name):
                bad = core_device("synthetic-bad") | {name: "not-a-list"}
                reply, _ = await listed({DEVICE_LIST: [bad], ENTITY_LIST: []},
                                        detail_level="full")
                row = reply["data"]["devices"][0]
                self.assertEqual(row[name], [])
                self.assertEqual(row["registry_pairs_withheld"][name], 1)

    async def test_every_reviewed_pair_form_passes_and_every_other_is_withheld(self):
        device = core_device("synthetic-pairs") | {
            "connections": CONNECTION_POSITIVES + PAIR_NEGATIVES,
            "identifiers": IDENTIFIER_POSITIVES + PAIR_NEGATIVES}
        reply, _ = await listed({DEVICE_LIST: [device], ENTITY_LIST: []}, detail_level="full")
        row = reply["data"]["devices"][0]
        self.assertEqual(row["connections"], CONNECTION_POSITIVES)
        self.assertEqual(row["identifiers"], IDENTIFIER_POSITIVES)
        self.assertEqual(row["registry_pairs_withheld"],
                         {"connections": len(PAIR_NEGATIVES), "identifiers": len(PAIR_NEGATIVES)})
        self.assertNotIn("CANARY", str(reply))

    async def test_each_withheld_pair_is_withheld_alone(self):
        for pair in PAIR_NEGATIVES:
            for formats in (CONNECTION_FORMATS, IDENTIFIER_FORMATS):
                with self.subTest(pair=pair):
                    self.assertEqual(project_registry_pairs([pair], formats), ([], 1))

    async def test_only_the_first_64_pairs_are_looked_at(self):
        macs = [["mac", f"aa:bb:cc:dd:ee:{index:02x}"] for index in range(66)]
        zha = [["zha", f"00:11:22:33:44:55:66:{index:02x}"] for index in range(66)]
        for count, withheld in ((64, None), (65, 1), (66, 2)):
            with self.subTest(count=count):
                device = core_device("synthetic-many", connections=macs[:count],
                                     identifiers=zha[:count])
                reply, _ = await listed({DEVICE_LIST: [device], ENTITY_LIST: []},
                                        detail_level="full")
                row = reply["data"]["devices"][0]
                self.assertEqual(row["connections"], macs[:64])
                self.assertEqual(row["identifiers"], zha[:64])
                self.assertEqual(row.get("registry_pairs_withheld"), withheld and {
                    "connections": withheld, "identifiers": withheld})

    async def test_a_child_row_names_its_single_config_entry(self):
        child = core_device("synthetic-child", parent="synthetic-hub")
        del child["config_entries"]
        child["config_entry_id"] = "01SYNTHCHILD"
        reply, _ = await listed({DEVICE_LIST: [HUB, child], ENTITY_LIST: []},
                                detail_level="full")
        self.assertEqual(rows_by_id(reply)["synthetic-child"]["config_entries"], ["01SYNTHCHILD"])
        del child["config_entry_id"]
        reply, _ = await listed({DEVICE_LIST: [child], ENTITY_LIST: []}, detail_level="full")
        self.assertEqual(reply["data"]["devices"][0]["config_entries"], [])

    async def test_full_list_filters_like_summary(self):
        reply, _ = await listed(integration="zha", detail_level="full")
        self.assertEqual([row["id"] for row in reply["data"]["devices"]], ["synthetic-zha"])
        self.assertEqual(reply["data"]["devices"][0]["entities"], [
            {"entity_id": "switch.synthetic_zha", "name": "Synthetic entity", "platform": "zha"}])


class DeviceLookupTests(RegistryTestCase):

    async def test_a_device_id_serves_its_full_row(self):
        reply, ws = await listed(device_id="synthetic-child")
        self.assertEqual(types(ws), [DEVICE_LIST, ENTITY_LIST])
        data = reply["data"]
        self.assertEqual([row["id"] for row in data["devices"]], ["synthetic-child"])
        self.assertEqual(set(data["devices"][0]), FULL_KEYS)
        self.assertEqual(data["devices"][0]["entity_count"], 2)
        self.assertEqual((data["errors"], data["queried_by"], data["queried_entity_id"]),
                         ([], "device_id", None))
        for key in ("total_devices", "detail_level", "filters"):
            self.assertNotIn(key, data)

    async def test_an_entity_id_serves_its_device(self):
        reply, _ = await listed(entity_id="light.synthetic_child_a")
        data = reply["data"]
        self.assertEqual([row["id"] for row in data["devices"]], ["synthetic-child"])
        self.assertEqual((data["errors"], data["queried_by"], data["queried_entity_id"]),
                         ([], "entity_id", "light.synthetic_child_a"))

    async def test_a_lookup_is_always_full(self):
        reply, _ = await listed(device_id="synthetic-zha", detail_level="summary")
        self.assertEqual(set(reply["data"]["devices"][0]), FULL_KEYS)

    async def test_misses_are_named_in_errors(self):
        orphan = core_entity("light.synthetic_orphan", "synthetic-gone")
        ws_map = {DEVICE_LIST: REGISTRY, ENTITY_LIST: [*ENTITIES, orphan]}
        cases = [
            ({"device_id": "synthetic-gone"}, {"device_id": "synthetic-gone", "reason": "not_found"}),
            ({"entity_id": "light.synthetic_absent"},
             {"entity_id": "light.synthetic_absent", "reason": "not_found"}),
            ({"entity_id": "sun.synthetic"}, {"entity_id": "sun.synthetic", "reason": "no_device"}),
            ({"entity_id": "light.synthetic_orphan"},
             {"entity_id": "light.synthetic_orphan", "reason": "device_not_found"}),
        ]
        for kwargs, error in cases:
            with self.subTest(kwargs=kwargs):
                reply, _ = await listed(ws_map, **kwargs)
                data = reply["data"]
                self.assertEqual((data["devices"], data["errors"], data["total"]), ([], [error], 0))

    async def test_a_looked_up_device_with_conflicting_rows_is_malformed(self):
        conflicting = core_device("synthetic-hub", area_id="synthetic_attic")
        for kwargs in ({"device_id": "synthetic-hub"}, {"entity_id": "light.synthetic_hub"}):
            with self.subTest(kwargs=kwargs):
                await self.malformed(
                    lambda: compatibility.list_devices(**kwargs),
                    {DEVICE_LIST: [HUB, conflicting],
                     ENTITY_LIST: [core_entity("light.synthetic_hub", "synthetic-hub")]},
                    "device_registry")
        # An identical duplicate row is not a conflict.
        reply, _ = await listed({DEVICE_LIST: [HUB, deepcopy(HUB)], ENTITY_LIST: []},
                                device_id="synthetic-hub")
        self.assertEqual([row["id"] for row in reply["data"]["devices"]], ["synthetic-hub"])

    async def test_an_entity_with_conflicting_device_ids_is_malformed(self):
        twin = core_entity("light.synthetic_child_a", "synthetic-hub")
        await self.malformed(
            lambda: compatibility.list_devices(entity_id="light.synthetic_child_a"),
            {DEVICE_LIST: REGISTRY, ENTITY_LIST: [*ENTITIES, twin]}, "entity_registry")


class DeviceRefusalTests(RegistryTestCase):
    """Every refusal happens before any Core read (the WS map is empty)."""

    async def test_shapes_and_combinations_are_refused(self):
        call = compatibility.list_devices
        cases = [
            ({"device_id": 7}, "device_id", "invalid"),
            ({"device_id": "x" * 256}, "device_id", "invalid"),
            ({"device_id": "synthetic\nid"}, "device_id", "invalid"),
            ({"entity_id": "Light.Synthetic"}, "entity_id", "not_an_entity_id"),
            ({"entity_id": "light.synthetic__lamp"}, "entity_id", "not_an_entity_id"),
            ({"entity_id": None}, "entity_id", "not_an_entity_id"),
            ({"area_id": "x" * 256}, "area_id", "invalid"),
            ({"area_id": None}, "area_id", "invalid"),
            ({"manufacturer": "synthetic\tco"}, "manufacturer", "invalid"),
            ({"integration": "zigbee 2 mqtt"}, "integration", "invalid"),
            ({"integration": "x" * 65}, "integration", "invalid"),
            ({"integration": 7}, "integration", "invalid"),
            ({"detail_level": "everything"}, "detail_level", "not_a_detail_level"),
            ({"device_id": "a", "entity_id": "light.synthetic"}, "entity_id",
             "exclusive_with_device_id"),
            ({"device_id": "a", "query": "lamp"}, "query", "not_allowed_with_lookup"),
            ({"entity_id": "light.synthetic", "query": "lamp"}, "query", "not_allowed_with_lookup"),
            ({"device_id": "a", "area_id": "office"}, "area_id", "not_allowed_with_lookup"),
            ({"entity_id": "light.synthetic", "integration": "zha"}, "integration",
             "not_allowed_with_lookup"),
            ({"device_id": "a", "manufacturer": "x"}, "manufacturer", "not_allowed_with_lookup"),
        ]
        for kwargs, field, reason in cases:
            with self.subTest(kwargs=str(kwargs)[:80]):
                await self.refused(lambda: call(**kwargs), field, reason)

    async def test_refusals_follow_the_documented_order(self):
        # Each case breaks two rules; the earlier rule names the refusal.
        call = compatibility.list_devices
        cases = [
            ({"device_id": 7, "entity_id": "Light.X"}, "device_id", "invalid"),
            ({"entity_id": "Light.X", "area_id": None}, "entity_id", "not_an_entity_id"),
            ({"area_id": None, "manufacturer": None}, "area_id", "invalid"),
            ({"manufacturer": None, "integration": "x y"}, "manufacturer", "invalid"),
            ({"integration": "x y", "detail_level": "all"}, "integration", "invalid"),
            ({"detail_level": "all", "device_id": "a", "entity_id": "light.synthetic"},
             "detail_level", "not_a_detail_level"),
            ({"device_id": "a", "entity_id": "light.synthetic", "query": "lamp"}, "entity_id",
             "exclusive_with_device_id"),
            ({"device_id": "a", "query": "lamp", "area_id": "office"}, "query",
             "not_allowed_with_lookup"),
            ({"device_id": "a", "area_id": "office", "integration": "zha"}, "area_id",
             "not_allowed_with_lookup"),
            ({"device_id": "a", "integration": "zha", "manufacturer": "x"}, "integration",
             "not_allowed_with_lookup"),
        ]
        for kwargs, field, reason in cases:
            with self.subTest(kwargs=str(kwargs)[:80]):
                await self.refused(lambda: call(**kwargs), field, reason)

    async def test_boundary_values_are_accepted(self):
        for kwargs in ({"device_id": "x" * 255}, {"area_id": "x" * 255},
                       {"manufacturer": "x" * 255}, {"integration": "x" * 64},
                       {"entity_id": "light.synthetic"}):
            with self.subTest(kwargs=str(kwargs)[:40]):
                reply, _ = await listed({DEVICE_LIST: [], ENTITY_LIST: []}, **kwargs)
                self.assertTrue(reply["success"], reply)


class DeviceMalformedTests(RegistryTestCase):

    async def test_malformed_device_registry_replies_fail_the_read(self):
        for value in (None, {"id": "x"}, [{"name": "no id"}], [{"id": 5}], ["row"]):
            with self.subTest(value=value):
                await self.malformed(compatibility.list_devices, {DEVICE_LIST: value},
                                     "device_registry")

    async def test_malformed_full_detail_fields_fail_the_read(self):
        cases = [
            {"labels": "synthetic_label"}, {"labels": [7]},
            {"config_entries": "01SYNTH"}, {"config_entries": [""]},
            {"config_entries": [None]},
        ]
        for change in cases:
            with self.subTest(change=change):
                await self.malformed(
                    lambda: compatibility.list_devices(detail_level="full"),
                    {DEVICE_LIST: [core_device("synthetic-a") | change], ENTITY_LIST: []},
                    "device_registry")

    async def test_malformed_entity_registry_replies_fail_a_full_read(self):
        for value in (None, [{"device_id": "synthetic-a"}], [{"entity_id": 5}], ["row"]):
            with self.subTest(value=value):
                await self.malformed(
                    lambda: compatibility.list_devices(device_id="synthetic-a"),
                    {DEVICE_LIST: [core_device("synthetic-a")], ENTITY_LIST: value},
                    "entity_registry")


class DeviceCursorTests(RegistryTestCase):

    async def test_a_plain_cursor_keeps_its_2_13_binding(self):
        first, _ = await listed(limit=2)
        self.assertTrue(first["data"]["has_more"])
        cursor = first["data"]["next_cursor"]
        second, _ = await listed(limit=2, cursor=cursor, query="", detail_level="summary")
        self.assertTrue(second["success"], second)
        self.assertEqual(second["data"]["devices"][0]["id"], sorted(d["id"] for d in REGISTRY)[2])
        # The payload carries the 2.13 key exactly, so a cursor a 2.13 server
        # issued still opens after the upgrade.
        codec = compatibility.LIST_DEVICES_CURSORS
        for query in ("", "Synthetic"):
            with self.subTest(query=query):
                page, _ = await listed(limit=1, query=query)
                payload = codec.decode(page["data"]["next_cursor"])
                self.assertEqual(payload["q"], codec.fingerprint({"query": query.lower()}))

    async def test_a_cursor_is_bound_to_the_filters_and_detail_level(self):
        first, _ = await listed(limit=1, integration="mqtt")
        cursor = first["data"]["next_cursor"]
        second, _ = await listed(limit=1, integration="mqtt", cursor=cursor)
        self.assertEqual([row["id"] for row in second["data"]["devices"]], ["synthetic-z2m"])
        for kwargs in ({}, {"integration": "mqtt", "detail_level": "full"},
                       {"integration": "mqtt", "area_id": "synthetic_office"},
                       {"integration": "mqtt", "manufacturer": "synthetic"},
                       {"integration": "mqtt", "query": "synthetic"}):
            with self.subTest(kwargs=kwargs):
                reply, ws = await listed(limit=1, cursor=cursor, **kwargs)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_CURSOR.value)
                self.assertEqual(ws.await_count, 0)
        # The normalized integration is the binding: case and spaces do not matter.
        reply, _ = await listed(limit=1, integration=" MQTT ", cursor=cursor)
        self.assertTrue(reply["success"], reply)

    async def test_a_lookup_cursor_is_bound_to_its_target(self):
        first, _ = await listed(limit=1, device_id="synthetic-hub")
        self.assertFalse(first["data"]["has_more"])
        plain, _ = await listed(limit=1)
        cursor = plain["data"]["next_cursor"]
        for kwargs in ({"device_id": "synthetic-hub"}, {"entity_id": "light.synthetic_child_a"}):
            with self.subTest(kwargs=kwargs):
                reply, ws = await listed(limit=1, cursor=cursor, **kwargs)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_CURSOR.value)
                self.assertEqual(ws.await_count, 0)


class DeviceRequirementTests(unittest.TestCase):

    def test_a_lookup_or_full_detail_also_requires_the_entity_registry_read(self):
        base = ("core.direct_device_registry_read",)
        full = tuple(sorted((*base, "core.non_device_registry_read")))
        cases = [
            (None, base), ({}, base), ({"query": "lamp"}, base),
            ({"integration": "zha", "area_id": "office", "manufacturer": "x"}, base),
            ({"detail_level": "summary"}, base), ({"device_id": ""}, base),
            ({"entity_id": ""}, base),
            ({"detail_level": "full"}, full), ({"device_id": "synthetic-hub"}, full),
            ({"entity_id": "light.synthetic"}, full),
            # A malformed value keeps the full set; the call itself is refused.
            ({"device_id": 7}, full), ({"entity_id": None}, full),
            ({"detail_level": "everything"}, full),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(static_tool_requirements("list_devices", arguments), expected)


if __name__ == "__main__":
    unittest.main()
