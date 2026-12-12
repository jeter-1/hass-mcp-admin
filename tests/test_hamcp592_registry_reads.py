"""HAMCP-592 A1 and A7: the native entity-registry lookup and the floors view.

A1 extends ``list_entity_registry`` with an exact lookup (``entity_ids``, 1-100
ids, read with ``config/entity_registry/get_entries``) and a ``unique_id``
resolver (optionally narrowed by ``domain`` and ``platform``). A lookup row
carries the registry fields ``ha_get_entity`` serves, Core's raw name as
``registry_name``, the derived flags, the effective area, floor and label
names, and the entity options filtered through a closed allowlist with a
withheld count. List mode (``query``) keeps its 2.13 row; ``domain`` and
``platform`` also filter it.

A7 adds ``view="floors"`` to ``list_areas``: floors by level with their areas
nested, the unassigned and orphaned areas and the counts, with closed
``fields`` and ``area_fields`` projections. The default view is unchanged.

Synthetic Core fakes only; nothing is contacted.
"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from test_hamcp592_parity_matrix import AREA_CORE, LAMP, LAMP_2, ENTITY, native  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

ABSENT = "light.synthetic_absent"
GET_ENTRIES = "config/entity_registry/get_entries"
ENTITY_LIST = "config/entity_registry/list"
DEVICE_LIST = "config/device_registry/list"
AREA_LIST = "config/area_registry/list"
FLOOR_LIST = "config/floor_registry/list"
LABEL_LIST = "config/label_registry/list"
LOOKUP_READS = (GET_ENTRIES, DEVICE_LIST, AREA_LIST, FLOOR_LIST, LABEL_LIST)


def extended(entry, **changes):
    """A synthetic ``get_entries`` value: Core's extended dict for a list row."""
    row = {**deepcopy(entry), "aliases": [], "capabilities": None, "device_class": None,
           "original_device_class": None, "original_icon": None}
    row.update(changes)
    return row


def device(device_id, area_id=None, parent=None, labels=()):
    return {"id": device_id, "area_id": area_id, "parent_device_id": parent,
            "labels": list(labels), "name": f"Synthetic {device_id}"}


DEVICES = [
    # The lamp's device has no area; its main-device parent does.
    device("synthetic-device-1", parent="synthetic-hub", labels=["synthetic_device_label"]),
    device("synthetic-hub", area_id="synthetic_office"),
]
FLOORS = [{"aliases": [], "created_at": 0.0, "floor_id": "synthetic_ground", "icon": None,
           "level": 0, "modified_at": 0.0, "name": "Synthetic Ground"}]
LABELS = [{"label_id": "synthetic_label", "name": "Synthetic Label", "color": None,
           "description": None, "icon": None, "created_at": 0.0, "modified_at": 0.0}]


def lookup_map(entries, devices=DEVICES, areas=AREA_CORE, floors=FLOORS, labels=LABELS):
    return {GET_ENTRIES: entries, DEVICE_LIST: devices, AREA_LIST: areas,
            FLOOR_LIST: floors, LABEL_LIST: labels}


def types(ws):
    return [call.args[0]["type"] for call in ws.await_args_list]


class RegistryTestCase(unittest.IsolatedAsyncioTestCase):

    # The facilitator turns a raised error into the failure envelope.
    async def refused(self, call, field, reason):
        reply, rest, ws = await native(call, ws_map={})
        self.assertIs(reply["success"], False)
        self.assertEqual((reply["error"], reply["error_code"]),
                         (GovernanceError.__name__, ErrorCode.VALIDATION_FAILURE.value))
        # HAMCP-707: a count refusal states its bound, so a reason may be the full details.
        expected = {"reason": reason} if isinstance(reason, str) else reason
        self.assertEqual(reply["details"], {"field": field, **expected})
        self.assertEqual((rest.await_count, ws.await_count), (0, 0))

    async def malformed(self, call, ws_map, category):
        reply, _, _ = await native(call, ws_map=ws_map)
        self.assertIs(reply["success"], False)
        self.assertEqual(reply["error"], HomeAssistantApiError.__name__)
        self.assertEqual(reply["details"],
                         {"endpoint_category": category, "status": "malformed_response"})


# ----- A1 exact lookup ---------------------------------------------------------

class EntityLookupTests(RegistryTestCase):

    async def test_an_exact_id_reads_get_entries_and_serves_the_full_row(self):
        entry = extended(LAMP, aliases=["Synthetic desk light", None], labels=["synthetic_label"],
                         device_class="synthetic_class", original_device_class="synthetic_orig",
                         categories={"helpers": "01SYNTHETICCATEGORY"}, icon="mdi:synthetic",
                         area_id=None)
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: entry}))
        self.assertEqual(types(ws), list(LOOKUP_READS))
        self.assertEqual(ws.await_args_list[0].args[0],
                         {"type": GET_ENTRIES, "entity_ids": [ENTITY]})
        data = reply["data"]
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["entities"], [{
            "entity_id": ENTITY, "name": "Synthetic Lamp", "platform": "synthetic",
            "device_id": "synthetic-device-1", "area_id": None, "disabled_by": None,
            "hidden_by": None, "entity_category": None,
            "registry_name": None, "original_name": "Synthetic Lamp",
            "aliases": ["Synthetic desk light", None],
            "categories": {"helpers": "01SYNTHETICCATEGORY"},
            "device_class": "synthetic_class", "original_device_class": "synthetic_orig",
            "icon": "mdi:synthetic", "labels": ["synthetic_label"],
            "unique_id": f"unique-{ENTITY}", "config_entry_id": "01SYNTHETICENTRY",
            "options": {}, "options_withheld": 0,
            "enabled": True, "hidden": False, "uses_device_name": False,
            # The area comes from the device's main-device parent; the labels
            # are the entity's and the device's, by label id, named.
            "area": "Synthetic Office", "floor": "Synthetic Ground",
            "label_names": ["synthetic_device_label", "Synthetic Label"],
        }])

    async def test_absent_ids_are_reported_and_present_ids_served(self):
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ABSENT, ENTITY, ENTITY]),
            ws_map=lookup_map({ENTITY: extended(LAMP), ABSENT: None}))
        # Duplicates collapse; the read is in entity_id order.
        self.assertEqual(ws.await_args_list[0].args[0],
                         {"type": GET_ENTRIES, "entity_ids": [ABSENT, ENTITY]})
        self.assertEqual([row["entity_id"] for row in reply["data"]["entities"]], [ENTITY])
        self.assertEqual(reply["data"]["errors"], [{"entity_id": ABSENT, "reason": "not_found"}])
        self.assertEqual(reply["data"]["total"], 1)

    async def test_only_absent_ids_skip_the_enrichment_reads(self):
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ABSENT]),
            ws_map={GET_ENTRIES: {ABSENT: None}})
        self.assertEqual(types(ws), [GET_ENTRIES])
        self.assertEqual(reply["data"]["entities"], [])
        self.assertEqual(reply["data"]["errors"], [{"entity_id": ABSENT, "reason": "not_found"}])

    async def test_an_exact_id_never_returns_a_substring_match(self):
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map={**lookup_map({ENTITY: extended(LAMP)}), ENTITY_LIST: [LAMP, LAMP_2]})
        self.assertNotIn(ENTITY_LIST, types(ws))
        self.assertEqual([row["entity_id"] for row in reply["data"]["entities"]], [ENTITY])

    async def test_derived_flags_follow_core(self):
        entry = extended(LAMP, name="", disabled_by="user", hidden_by="integration")
        reply, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: entry}))
        row = reply["data"]["entities"][0]
        self.assertEqual((row["enabled"], row["hidden"], row["uses_device_name"]), (False, True, True))
        self.assertEqual(row["registry_name"], "")
        # An empty name without a device follows nothing.
        entry = extended(LAMP, name="", device_id=None)
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: entry}))
        row = reply["data"]["entities"][0]
        self.assertFalse(row["uses_device_name"])
        self.assertEqual(row["area"], "Synthetic Office")  # the entity's own area

    async def test_unknown_area_floor_and_label_ids_name_nothing_or_the_id(self):
        entry = extended(LAMP, area_id="synthetic_gone", labels=["synthetic_unnamed"],
                         device_id=None)
        reply, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: entry}))
        row = reply["data"]["entities"][0]
        self.assertEqual((row["area"], row["floor"], row["label_names"]),
                         (None, None, ["synthetic_unnamed"]))

    async def test_a_conflicting_device_id_contributes_no_area_or_labels(self):
        devices = [*DEVICES, device("synthetic-device-1", area_id="synthetic_office",
                                    labels=["synthetic_label"])]
        reply, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: extended(LAMP, area_id=None)}, devices=devices))
        row = reply["data"]["entities"][0]
        self.assertEqual((row["area"], row["floor"], row["label_names"]), (None, None, []))

    async def test_lookup_pages_and_a_cursor_is_bound_to_its_ids(self):
        ids = [ENTITY, "light.synthetic_lamp_2"]
        entries = {ENTITY: extended(LAMP), ids[1]: extended(LAMP_2)}
        first, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=ids, limit=1),
            ws_map=lookup_map(entries))
        self.assertTrue(first["data"]["has_more"])
        cursor = first["data"]["next_cursor"]
        second, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=ids, limit=1, cursor=cursor),
            ws_map=lookup_map(entries))
        self.assertEqual([row["entity_id"] for row in second["data"]["entities"]], [ids[1]])
        for call in (lambda: compatibility.list_entity_registry(entity_ids=[ENTITY], cursor=cursor),
                     lambda: compatibility.list_entity_registry(cursor=cursor)):
            reply, _, ws = await native(
                call, ws_map={**lookup_map(entries), ENTITY_LIST: [LAMP, LAMP_2]})
            self.assertEqual(reply["error_code"], ErrorCode.INVALID_CURSOR.value)
            self.assertEqual(ws.await_count, 0)


class EntityOptionsTests(RegistryTestCase):
    """The options map is a closed allowlist; everything else is withheld and counted."""

    async def options(self, options):
        reply, _, _ = await native(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            ws_map=lookup_map({ENTITY: extended(LAMP, options=options)}))
        row = reply["data"]["entities"][0]
        return row["options"], row["options_withheld"], json.dumps(reply)

    async def test_allowed_keys_are_served(self):
        allowed = {
            "sensor": {"display_precision": 1, "suggested_display_precision": 2,
                       "unit_of_measurement": "°C"},
            "sensor.private": {"suggested_unit_of_measurement": "°C"},
            "number": {"unit_of_measurement": "W"},
            "weather": {"temperature_unit": "°C", "pressure_unit": "hPa",
                        "precipitation_unit": "mm", "wind_speed_unit": "km/h",
                        "visibility_unit": "km"},
            "conversation": {"should_expose": True},
            "cloud.alexa": {"should_expose": False},
            "cloud.google_assistant": {"should_expose": True},
            "switch_as_x": {"entity_id": "switch.synthetic_plug", "invert": False},
        }
        self.assertEqual(await self.options(deepcopy(allowed)), (allowed, 0, unittest.mock.ANY))

    async def test_other_keys_and_namespaces_are_withheld_and_counted(self):
        options, withheld, text = await self.options({
            "lock": {"default_code": "synthetic-code-0000"},
            "sensor": {"display_precision": 1, "synthetic_extra": "x"},
            "sensor.private": {"refresh_initial_entity_options": True},
            "light": {"favorite_colors": [{"hs_color": [1, 2]}]},
            "synthetic_integration": {"hash": "synthetic-hash", "other": 1},
            "cloud.google_assistant": {"should_expose": True, "disable_2fa": True},
            # A non-scalar value under an allowed key is withheld too.
            "number": {"unit_of_measurement": ["W"]},
            "weather": "not-a-map",
        })
        self.assertEqual(options, {"sensor": {"display_precision": 1},
                                   "cloud.google_assistant": {"should_expose": True}})
        self.assertEqual(withheld, 9)
        for secret in ("synthetic-code-0000", "synthetic-hash", "default_code", "disable_2fa"):
            self.assertNotIn(secret, text)

    async def test_an_options_value_that_is_not_a_map_is_malformed(self):
        await self.malformed(
            lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
            lookup_map({ENTITY: extended(LAMP, options=["synthetic"])}), "entity_registry")


class UniqueIdTests(RegistryTestCase):

    PLUG = {**deepcopy(LAMP), "entity_id": "switch.synthetic_plug", "platform": "other",
            "unique_id": f"unique-{ENTITY}"}

    async def test_unique_id_matches_exactly_and_reads_the_full_rows(self):
        registry = [LAMP, LAMP_2, self.PLUG]
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(unique_id=f"unique-{ENTITY}"),
            ws_map={ENTITY_LIST: registry, **lookup_map(
                {ENTITY: extended(LAMP), "switch.synthetic_plug": extended(self.PLUG)})})
        self.assertEqual(types(ws)[:2], [ENTITY_LIST, GET_ENTRIES])
        self.assertEqual(ws.await_args_list[1].args[0]["entity_ids"],
                         [ENTITY, "switch.synthetic_plug"])
        self.assertEqual([row["entity_id"] for row in reply["data"]["entities"]],
                         [ENTITY, "switch.synthetic_plug"])
        self.assertIn("aliases", reply["data"]["entities"][0])

    async def test_domain_and_platform_narrow_the_match(self):
        registry = [LAMP, self.PLUG]
        rows = {ENTITY: extended(LAMP), "switch.synthetic_plug": extended(self.PLUG)}
        for kwargs, expected in (({"domain": "switch"}, ["switch.synthetic_plug"]),
                                 ({"platform": "synthetic"}, [ENTITY]),
                                 ({"domain": "light", "platform": "other"}, [])):
            with self.subTest(kwargs=kwargs):
                reply, _, _ = await native(
                    lambda: compatibility.list_entity_registry(unique_id=f"unique-{ENTITY}", **kwargs),
                    ws_map={ENTITY_LIST: registry,
                            **lookup_map({entity_id: rows[entity_id] for entity_id in expected})})
                self.assertEqual([row["entity_id"] for row in reply["data"]["entities"]], expected)

    async def test_a_cursor_is_bound_to_the_narrowing(self):
        # Both matches are synthetic lights, so each narrowing keeps the same match set:
        # only the arguments differ, and the cursor must still be refused.
        twin = {**deepcopy(LAMP_2), "unique_id": f"unique-{ENTITY}"}
        ws_map = {ENTITY_LIST: [LAMP, twin], **lookup_map(
            {ENTITY: extended(LAMP), twin["entity_id"]: extended(twin)})}
        first, _, _ = await native(
            lambda: compatibility.list_entity_registry(unique_id=f"unique-{ENTITY}", limit=1),
            ws_map=ws_map)
        self.assertTrue(first["data"]["has_more"])
        cursor = first["data"]["next_cursor"]
        second, _, _ = await native(
            lambda: compatibility.list_entity_registry(
                unique_id=f"unique-{ENTITY}", limit=1, cursor=cursor),
            ws_map=ws_map)
        self.assertEqual([row["entity_id"] for row in second["data"]["entities"]],
                         [twin["entity_id"]])
        for kwargs in ({"domain": "light"}, {"platform": "synthetic"}):
            with self.subTest(kwargs=kwargs):
                reply, _, ws = await native(
                    lambda: compatibility.list_entity_registry(
                        unique_id=f"unique-{ENTITY}", cursor=cursor, **kwargs),
                    ws_map=ws_map)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_CURSOR.value)
                self.assertEqual(ws.await_count, 0)

    async def test_no_match_reads_no_entries(self):
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(unique_id="unique-light.synthetic"),
            ws_map={ENTITY_LIST: [LAMP, LAMP_2]})
        self.assertEqual(types(ws), [ENTITY_LIST])
        self.assertEqual((reply["data"]["entities"], reply["data"]["errors"], reply["data"]["total"]),
                         ([], [], 0))

    async def test_an_entry_removed_between_reads_is_reported(self):
        reply, _, _ = await native(
            lambda: compatibility.list_entity_registry(unique_id=f"unique-{ENTITY}"),
            ws_map={ENTITY_LIST: [LAMP], GET_ENTRIES: {ENTITY: None}})
        self.assertEqual(reply["data"]["errors"], [{"entity_id": ENTITY, "reason": "not_found"}])


class EntityListModeTests(RegistryTestCase):

    async def test_list_mode_keeps_its_row_and_reads_only_the_list(self):
        reply, _, ws = await native(lambda: compatibility.list_entity_registry("lamp"),
                                    ws_map={ENTITY_LIST: [LAMP]})
        self.assertEqual(types(ws), [ENTITY_LIST])
        self.assertNotIn("errors", reply["data"])
        self.assertEqual(set(reply["data"]["entities"][0]), {
            "entity_id", "name", "platform", "device_id", "area_id", "disabled_by",
            "hidden_by", "entity_category"})

    async def test_domain_and_platform_filter_list_mode(self):
        plug = UniqueIdTests.PLUG
        for kwargs, expected in (({"domain": "switch"}, ["switch.synthetic_plug"]),
                                 ({"platform": "synthetic"}, [ENTITY, "light.synthetic_lamp_2"]),
                                 ({"domain": "light", "platform": "other"}, [])):
            with self.subTest(kwargs=kwargs):
                reply, _, _ = await native(
                    lambda: compatibility.list_entity_registry(**kwargs),
                    ws_map={ENTITY_LIST: [LAMP, LAMP_2, plug]})
                self.assertEqual([row["entity_id"] for row in reply["data"]["entities"]], expected)

    async def test_a_list_cursor_is_bound_to_domain_and_platform(self):
        # Both lamps are synthetic lights, so every narrowing below keeps the same
        # match set: only the arguments differ, and the cursor must still be refused
        # (Cursor review #610 R1-01).
        ws_map = {ENTITY_LIST: [LAMP, LAMP_2]}
        for issued in ({"domain": "light"}, {"platform": "synthetic"}):
            first, _, _ = await native(
                lambda: compatibility.list_entity_registry(limit=1, **issued), ws_map=ws_map)
            self.assertTrue(first["data"]["has_more"])
            cursor = first["data"]["next_cursor"]
            second, _, _ = await native(
                lambda: compatibility.list_entity_registry(limit=1, cursor=cursor, **issued),
                ws_map=ws_map)
            self.assertEqual([row["entity_id"] for row in second["data"]["entities"]],
                             ["light.synthetic_lamp_2"])
            for replay in ({}, {"domain": "switch"}, {"domain": "light", "platform": "synthetic"},
                           {"platform": "synthetic"} if "domain" in issued else {"domain": "light"}):
                with self.subTest(issued=issued, replay=replay):
                    reply, _, ws = await native(
                        lambda: compatibility.list_entity_registry(cursor=cursor, **replay),
                        ws_map=ws_map)
                    self.assertEqual(reply["error_code"], ErrorCode.INVALID_CURSOR.value)
                    self.assertEqual(ws.await_count, 0)


class EntityRefusalTests(RegistryTestCase):
    """Every refusal happens before any Core read (the WS map is empty)."""

    async def test_argument_combinations_and_shapes_are_refused(self):
        call = compatibility.list_entity_registry
        cases = [
            ({"entity_ids": [ENTITY], "unique_id": "u"}, "unique_id", "exclusive_with_entity_ids"),
            ({"entity_ids": [ENTITY], "query": "lamp"}, "query", "not_allowed_with_lookup"),
            ({"unique_id": "u", "query": "lamp"}, "query", "not_allowed_with_lookup"),
            ({"entity_ids": [ENTITY], "domain": "light"}, "domain", "not_allowed_with_entity_ids"),
            ({"entity_ids": [ENTITY], "platform": "hue"}, "platform", "not_allowed_with_entity_ids"),
            ({"entity_ids": []}, "entity_ids", {"reason": "count_out_of_range", "minimum": 1, "maximum": 100}),
            ({"entity_ids": [f"light.synthetic_{n}" for n in range(101)]}, "entity_ids",
             {"reason": "count_out_of_range", "minimum": 1, "maximum": 100, "hint": "Pass at most 100 per call; split a longer list across calls."}),
            ({"entity_ids": ["Light.Synthetic"]}, "entity_ids", "not_an_entity_id"),
            ({"entity_ids": ["light.synthetic__lamp"]}, "entity_ids", "not_an_entity_id"),
            ({"entity_ids": [7]}, "entity_ids", "not_an_entity_id"),
            ({"entity_ids": ENTITY}, "entity_ids", "not_a_list"),
            ({"unique_id": "x" * 256}, "unique_id", "invalid"),
            ({"unique_id": "synthetic\nid"}, "unique_id", "invalid"),
            ({"domain": "Light"}, "domain", "invalid"),
            ({"platform": "synthetic platform"}, "platform", "invalid"),
            ({"domain": "x" * 65}, "domain", "invalid"),
        ]
        for kwargs, field, reason in cases:
            with self.subTest(kwargs=str(kwargs)[:80]):
                await self.refused(lambda: call(**kwargs), field, reason)

    async def test_refusals_follow_the_documented_order(self):
        # Each case breaks two adjacent rules; the earlier rule names the refusal.
        call = compatibility.list_entity_registry
        cases = [
            ({"entity_ids": ENTITY, "unique_id": "u"}, "entity_ids", "not_a_list"),
            ({"entity_ids": [ENTITY], "unique_id": "u", "query": "lamp"}, "unique_id",
             "exclusive_with_entity_ids"),
            ({"entity_ids": [ENTITY], "query": "lamp", "domain": "light"}, "query",
             "not_allowed_with_lookup"),
            ({"entity_ids": [], "domain": "light"}, "domain", "not_allowed_with_entity_ids"),
            ({"entity_ids": ["Light.Synthetic"] * 101}, "entity_ids",
             {"reason": "count_out_of_range", "minimum": 1, "maximum": 100, "hint": "Pass at most 100 per call; split a longer list across calls."}),
            ({"unique_id": "x" * 256, "domain": "Light"}, "unique_id", "invalid"),
            ({"domain": "Light", "platform": "synthetic platform"}, "domain", "invalid"),
        ]
        for kwargs, field, reason in cases:
            with self.subTest(kwargs=str(kwargs)[:80]):
                await self.refused(lambda: call(**kwargs), field, reason)

    async def test_one_hundred_ids_are_accepted(self):
        ids = [f"light.synthetic_{n}" for n in range(100)]
        reply, _, ws = await native(
            lambda: compatibility.list_entity_registry(entity_ids=ids),
            ws_map={GET_ENTRIES: {entity_id: None for entity_id in ids}})
        self.assertEqual(len(ws.await_args_list[0].args[0]["entity_ids"]), 100)
        self.assertEqual(len(reply["data"]["errors"]), 100)


class EntityMalformedTests(RegistryTestCase):

    async def test_malformed_core_replies_fail_closed(self):
        good = extended(LAMP)
        cases = {
            "not_a_map": (["synthetic"], {}),
            "entry_not_a_map": ({ENTITY: "synthetic"}, {}),
            "unrequested_key": ({ENTITY: good, "light.synthetic_other": None}, {}),
            "missing_key": ({}, {}),
            "entity_id_mismatch": ({ENTITY: {**good, "entity_id": "light.synthetic_other"}}, {}),
            "aliases": ({ENTITY: {**good, "aliases": "synthetic"}}, {}),
            "aliases_item": ({ENTITY: {**good, "aliases": [1]}}, {}),
            "labels": ({ENTITY: {**good, "labels": "synthetic_label"}}, {}),
            "categories": ({ENTITY: {**good, "categories": {"helpers": 1}}}, {}),
        }
        for name, (entries, _) in cases.items():
            with self.subTest(name=name):
                await self.malformed(
                    lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
                    lookup_map(entries), "entity_registry")

    async def test_malformed_enrichment_registries_fail_closed(self):
        entries = {ENTITY: extended(LAMP)}
        for name, category in ((DEVICE_LIST, "device_registry"), (AREA_LIST, "area_registry"),
                               (FLOOR_LIST, "floor_registry"), (LABEL_LIST, "label_registry")):
            for bad in ({"synthetic": 1}, ["synthetic"]):
                with self.subTest(name=name, bad=bad):
                    await self.malformed(
                        lambda: compatibility.list_entity_registry(entity_ids=[ENTITY]),
                        {**lookup_map(entries), name: bad}, category)

    async def test_a_malformed_list_fails_the_unique_id_resolver(self):
        await self.malformed(
            lambda: compatibility.list_entity_registry(unique_id="u"),
            {ENTITY_LIST: {"synthetic": 1}}, "entity_registry")


class EntityRequirementTests(unittest.TestCase):

    def test_lookup_modes_add_the_reads_they_make(self):
        base = ("core.non_device_registry_read",)
        lookup = tuple(sorted(
            (*base, "core.basic_websocket_read", "core.direct_device_registry_read")))
        for arguments, expected in (
                (None, base), ({}, base), ({"query": "lamp"}, base),
                ({"unique_id": ""}, base), ({"entity_ids": None}, base),
                ({"entity_ids": [ENTITY]}, lookup), ({"unique_id": "u"}, lookup),
                # A malformed value keeps the full set; its target is refused.
                ({"entity_ids": "light.x"}, lookup), ({"entity_ids": []}, lookup)):
            with self.subTest(arguments=arguments):
                self.assertEqual(static_tool_requirements("list_entity_registry", arguments),
                                 expected)


# ----- A7 floors view ----------------------------------------------------------

def area(area_id, floor_id, name=None):
    return {**deepcopy(AREA_CORE[0]), "area_id": area_id, "floor_id": floor_id,
            "name": name or f"Synthetic {area_id}"}


def floor(floor_id, level, name=None):
    return {**deepcopy(FLOORS[0]), "floor_id": floor_id, "level": level,
            "name": name or f"Synthetic {floor_id}"}


AREAS = [area("synthetic_office", "synthetic_ground"), area("synthetic_attic", "synthetic_top"),
         area("synthetic_shed", None), area("synthetic_lost", "synthetic_gone"),
         area("synthetic_blank", ""), area("synthetic_den", "synthetic_ground")]
FLOOR_ROWS = [floor("synthetic_top", 2), floor("synthetic_ground", None), floor("synthetic_cellar", -1),
              floor("synthetic_odd", "high")]


class AreaFloorsTests(RegistryTestCase):

    async def floors(self, **kwargs):
        return await native(lambda: compatibility.list_areas(view="floors", **kwargs),
                            ws_map={AREA_LIST: AREAS, FLOOR_LIST: FLOOR_ROWS})

    async def test_the_default_view_is_unchanged(self):
        reply, _, ws = await native(compatibility.list_areas, ws_map={AREA_LIST: AREA_CORE})
        ws.assert_awaited_once_with({"type": AREA_LIST})
        self.assertEqual(reply["data"], AREA_CORE)

    async def test_floors_nest_their_areas_by_level(self):
        reply, _, ws = await self.floors()
        self.assertEqual(types(ws), [AREA_LIST, FLOOR_LIST])
        data = reply["data"]
        # Level ascending; a null or non-numeric level sorts as 0; ties keep Core's order.
        self.assertEqual([row["floor_id"] for row in data["floors"]],
                         ["synthetic_cellar", "synthetic_ground", "synthetic_odd", "synthetic_top"])
        ground = data["floors"][1]
        self.assertEqual({key: ground[key] for key in ("name", "level", "icon", "aliases")},
                         {"name": "Synthetic synthetic_ground", "level": None, "icon": None,
                          "aliases": []})
        self.assertEqual(ground["areas"], [AREAS[0], AREAS[5]])
        self.assertEqual(data["floors"][3]["areas"], [AREAS[1]])
        self.assertEqual(data["floors"][0]["areas"], [])
        self.assertEqual(data["unassigned_areas"], [AREAS[2]])
        # A floor_id that names no floor, the empty string included, is orphaned.
        self.assertEqual(data["orphaned_areas"], [AREAS[3], AREAS[4]])
        self.assertEqual({key: data[key] for key in (
            "floor_count", "area_count", "unassigned_count", "orphaned_count")},
            {"floor_count": 4, "area_count": 6, "unassigned_count": 1, "orphaned_count": 2})
        self.assertEqual(set(data), {"floors", "unassigned_areas", "orphaned_areas", "floor_count",
                                     "area_count", "unassigned_count", "orphaned_count"})

    async def test_projections_are_closed(self):
        reply, _, _ = await self.floors(fields=["floors", "area_count"], area_fields=["area_id"])
        data = reply["data"]
        self.assertEqual(set(data), {"floors", "area_count"})
        self.assertEqual(data["floors"][1]["areas"],
                         [{"area_id": "synthetic_office"}, {"area_id": "synthetic_den"}])
        self.assertIn("name", data["floors"][1])
        reply, _, _ = await self.floors(area_fields=["name", "floor_id"])
        self.assertEqual(reply["data"]["orphaned_areas"][0],
                         {"name": "Synthetic synthetic_lost", "floor_id": "synthetic_gone"})

    async def test_bad_views_and_projections_are_refused(self):
        call = compatibility.list_areas
        for kwargs, field, reason in (
                ({"view": "rooms"}, "view", "not_a_view"),
                ({"fields": ["floors"]}, "fields", "not_allowed_with_areas_view"),
                ({"area_fields": ["name"]}, "area_fields", "not_allowed_with_areas_view"),
                ({"view": "floors", "fields": ["message"]}, "fields", "unknown_key"),
                ({"view": "floors", "fields": []}, "fields", {"reason": "count_out_of_range", "minimum": 1}),
                ({"view": "floors", "fields": "floors"}, "fields", "not_a_list"),
                ({"view": "floors", "area_fields": ["synthetic_typo"]}, "area_fields", "unknown_key"),
                ({"view": "floors", "area_fields": [1]}, "area_fields", "unknown_key")):
            with self.subTest(kwargs=kwargs):
                await self.refused(lambda: call(**kwargs), field, reason)

    async def test_malformed_registries_fail_closed(self):
        for ws_map, category in (
                ({AREA_LIST: {"synthetic": 1}, FLOOR_LIST: FLOOR_ROWS}, "area_registry"),
                ({AREA_LIST: [{"name": "no id"}], FLOOR_LIST: FLOOR_ROWS}, "area_registry"),
                ({AREA_LIST: AREAS, FLOOR_LIST: ["synthetic"]}, "floor_registry"),
                ({AREA_LIST: AREAS, FLOOR_LIST: [{"name": "no id"}]}, "floor_registry")):
            with self.subTest(ws_map=str(ws_map)[:60]):
                await self.malformed(lambda: compatibility.list_areas(view="floors"), ws_map, category)

    def test_requirement_is_unchanged(self):
        for arguments in (None, {}, {"view": "floors"}):
            self.assertEqual(static_tool_requirements("list_areas", arguments),
                             ("core.non_device_registry_read",))


if __name__ == "__main__":
    unittest.main()
