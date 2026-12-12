"""HAMCP-677 (release 2.17.0 unit B2, non-radio part): native ``list_devices``
rows carry the device identifiers delegated ``ha_get_device`` derives.

Architect rulings, 2026-12-11 (consolidated step 1): zwave_js ``node_id`` is
in scope (an identifier, not a radio metric; D3 moves the radio metrics to
2.18), and ``ieee_address`` is on summary rows too, as delegated serves it.
The effective area is already carried (``effective_area_id``); nothing to add.

ha-mcp 9.2.0 ``tools_registry.py`` ``_get_device_info`` derives:
- ``ieee_address``: a ``zha`` identifier's value, a Z2M ``mqtt``
  ``zigbee2mqtt_[bridge_]0x<EUI-64>`` identifier's ``0x<EUI-64>``, else the
  first ``ieee`` connection;
- ``node_id``: for a zwave_js device, the node part of a
  ``zwave_js`` ``<home_id>-<node_id>[...]`` identifier, as a string.

Builder choices pinned here (sent to the architect with the tests):
- Both keys are on every row, null when there is none (native rows have a
  fixed shape; delegated omits an absent key).
- Only a pair that passes the reviewed HAMCP-319 formats is used; a value in
  any other format derives nothing, so an unreviewed value never reaches a
  summary row. Delegated echoes any value.
- Precedence is fixed, not identifier order: a zha identifier, else a Z2M
  identifier, else an ``ieee`` connection. (Delegated lets the last of a
  zha and a Z2M identifier win; a device with both is not a real shape.)
- ``node_id`` only when ``integration_type`` is zwave_js, as delegated; two
  reviewed identifiers naming different nodes give null.
- No Z2M ``friendly_name`` field: it equals ``name`` (name_by_user, else
  name), which every row already has. The hint strings stay out (D6).
- No new Core command, filter or lease change.

Synthetic EUI-64 values only; nothing is contacted.
"""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from test_hamcp592_device_reads import (  # noqa: E402
    DEVICE_LIST, ENTITY_LIST, FULL_KEYS, IEEE, REGISTRY, SUMMARY_KEYS, core_device, listed,
    rows_by_id,
)
from test_hamcp592_registry_reads import RegistryTestCase, types  # noqa: E402

from ha_mcp_engineering.tools import compatibility  # noqa: E402

NEW_KEYS = {"ieee_address", "node_id"}
ZHA_IEEE = "00:11:22:33:44:55:66:77"
CONNECTION_IEEE = "0x00124b00aabbccdd"
BRIDGE_IEEE = "0x00124b00ffeeddcc"


async def one_row(device, **kwargs):
    reply, ws = await listed({DEVICE_LIST: [device], ENTITY_LIST: []}, **kwargs)
    return reply["data"]["devices"][0], ws


class SummaryIdentifierTests(RegistryTestCase):

    async def test_every_summary_row_carries_both_keys(self):
        reply, ws = await listed()
        self.assertEqual(types(ws), [DEVICE_LIST])
        for row in reply["data"]["devices"]:
            with self.subTest(device=row["id"]):
                self.assertEqual(set(row), SUMMARY_KEYS | NEW_KEYS)

    async def test_the_fixture_devices_derive_as_delegated_does(self):
        rows = rows_by_id((await listed())[0])
        self.assertEqual({device_id: (row["ieee_address"], row["node_id"]) for device_id, row in rows.items()}, {
            "synthetic-zha": (ZHA_IEEE, None), "synthetic-z2m": (IEEE, None),
            "synthetic-mqtt": (None, None), "synthetic-zwave": (None, "5"),
            "synthetic-hub": (None, None), "synthetic-child": (None, None), "synthetic-bare": (None, None)})

    async def test_full_rows_and_lookups_carry_them_too(self):
        reply, _ = await listed(detail_level="full")
        for row in reply["data"]["devices"]:
            with self.subTest(device=row["id"]):
                # registry_pairs_withheld appears only when a pair was withheld.
                self.assertEqual(set(row) - {"registry_pairs_withheld"}, FULL_KEYS | NEW_KEYS)
        reply, _ = await listed(device_id="synthetic-zwave")
        self.assertEqual(reply["data"]["devices"][0]["node_id"], "5")
        reply, _ = await listed(device_id="synthetic-zha")
        self.assertEqual(reply["data"]["devices"][0]["ieee_address"], ZHA_IEEE)


class IeeeDerivationTests(RegistryTestCase):

    async def ieee(self, identifiers=(), connections=()):
        row, _ = await one_row(core_device("synthetic-ieee", identifiers=identifiers, connections=connections))
        return row["ieee_address"]

    async def test_a_z2m_bridge_identifier_gives_its_eui64(self):
        self.assertEqual(await self.ieee([("mqtt", f"zigbee2mqtt_bridge_{BRIDGE_IEEE}")]), BRIDGE_IEEE)

    async def test_the_first_ieee_connection_is_the_fallback(self):
        self.assertEqual(await self.ieee(connections=[("mac", "aa:bb:cc:dd:ee:01"), ("ieee", CONNECTION_IEEE),
                                                      ("ieee", "0x00124b0000000001")]), CONNECTION_IEEE)
        self.assertEqual(await self.ieee(connections=[("ieee", ZHA_IEEE)]), ZHA_IEEE)

    async def test_precedence_is_zha_then_z2m_then_a_connection(self):
        cases = (
            ([("mqtt", f"zigbee2mqtt_{IEEE}"), ("zha", ZHA_IEEE)], [("ieee", CONNECTION_IEEE)], ZHA_IEEE),
            ([("zha", ZHA_IEEE), ("mqtt", f"zigbee2mqtt_{IEEE}")], [], ZHA_IEEE),
            ([("mqtt", f"zigbee2mqtt_{IEEE}")], [("ieee", CONNECTION_IEEE)], IEEE),
            ([("mqtt", "synthetic_node")], [("ieee", CONNECTION_IEEE)], CONNECTION_IEEE),
        )
        for identifiers, connections, expected in cases:
            with self.subTest(identifiers=identifiers, connections=connections):
                self.assertEqual(await self.ieee(identifiers, connections), expected)

    async def test_a_value_outside_the_reviewed_formats_derives_nothing(self):
        needle = "synthetic-secret-677"
        cases = (
            [("zha", needle)], [("zha", "00:11:22:33:44:55:66")], [("zha", ZHA_IEEE.upper() + ":00")],
            [("mqtt", f"zigbee2mqtt_{needle}")], [("mqtt", "zigbee2mqtt_0x00124b001234567")],
            [("mqtt", f"zigbee2mqtt_{IEEE}_{needle}")], [("zha", 7)], [("zha", None)],
        )
        for identifiers in cases:
            with self.subTest(identifiers=identifiers):
                row, _ = await one_row(core_device("synthetic-bad", identifiers=identifiers))
                self.assertIsNone(row["ieee_address"])
                self.assertNotIn(needle, str(row))
        for connections in ([("ieee", needle)], [("ieee", 12345)], [("zigbee", ZHA_IEEE)]):
            with self.subTest(connections=connections):
                self.assertIsNone(await self.ieee(connections=connections))

    async def test_a_bad_zha_value_lets_a_later_reviewed_source_serve(self):
        self.assertEqual(await self.ieee([("zha", "synthetic"), ("mqtt", f"zigbee2mqtt_{IEEE}")]), IEEE)

    async def test_odd_registry_shapes_derive_nothing_and_still_list(self):
        for changes in ({"identifiers": None}, {"identifiers": "zha"}, {"connections": {"ieee": IEEE}},
                        {"identifiers": [["zha"]], "connections": [["ieee"]]}):
            with self.subTest(changes=changes):
                row, _ = await one_row(core_device("synthetic-odd") | changes)
                self.assertEqual((row["ieee_address"], row["node_id"]), (None, None))


class NodeIdTests(RegistryTestCase):

    async def node(self, identifiers):
        row, _ = await one_row(core_device("synthetic-node", identifiers=identifiers))
        return row["node_id"]

    async def test_every_reviewed_zwave_form_names_its_node_as_a_string(self):
        for value in ("1234567890-5", "1234567890-5-134", "1234567890-12-0:1:3"):
            with self.subTest(value=value):
                node = await self.node([("zwave_js", value)])
                self.assertEqual(node, value.split("-")[1])
                self.assertIsInstance(node, str)

    async def test_matching_identifiers_agree_and_conflicting_ones_give_null(self):
        self.assertEqual(await self.node([("zwave_js", "1234-5"), ("zwave_js", "1234-5-0:1:3")]), "5")
        self.assertIsNone(await self.node([("zwave_js", "1234-5"), ("zwave_js", "1234-6")]))

    async def test_only_zwave_js_identifiers_name_the_node(self):
        # A reviewed matter identifier also contains "-"; it is not a node.
        matter = ("matter", "deviceid_0123456789ABCDEF-0000000000000006-1")
        self.assertEqual(await self.node([("zwave_js", "1234-5"), matter]), "5")
        self.assertEqual(await self.node([matter, ("zwave_js", "1234-5")]), "5")

    async def test_only_a_zwave_js_device_has_a_node_id(self):
        # zha and zigbee2mqtt outrank zwave_js in integration_type, as delegated.
        for identifiers in ([("zha", ZHA_IEEE), ("zwave_js", "1234-5")],
                            [("mqtt", f"zigbee2mqtt_{IEEE}"), ("zwave_js", "1234-5")]):
            with self.subTest(identifiers=identifiers):
                self.assertIsNone(await self.node(identifiers))

    async def test_a_value_outside_the_reviewed_formats_gives_no_node(self):
        for value in ("1234", "1234-", "-5", "1234-12345", "synthetic-5", "1234-5-x", 5):
            with self.subTest(value=value):
                self.assertIsNone(await self.node([("zwave_js", value)]))


class ContractTests(RegistryTestCase):

    async def test_no_new_core_command_is_sent(self):
        for kwargs, expected in (({}, [DEVICE_LIST]), ({"detail_level": "full"}, [DEVICE_LIST, ENTITY_LIST])):
            with self.subTest(kwargs=kwargs):
                _, ws = await listed(**kwargs)
                self.assertEqual(types(ws), expected)

    async def test_no_friendly_name_or_hint_fields(self):
        reply, _ = await listed(detail_level="full")
        for row in reply["data"]["devices"]:
            for key in ("friendly_name", "mqtt_topic_hint", "zha_trigger_hint", "bridge"):
                with self.subTest(device=row["id"], key=key):
                    self.assertNotIn(key, row)

    async def test_the_registry_reply_is_left_unchanged(self):
        before = [dict(device) for device in REGISTRY]
        await listed()
        self.assertEqual([dict(device) for device in REGISTRY], before)

    def test_the_description_names_both_fields(self):
        text = " ".join((compatibility.list_devices.__doc__ or "").split())
        for word in ("ieee_address", "node_id", "zwave_js"):
            with self.subTest(word=word):
                self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
