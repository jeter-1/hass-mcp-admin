"""HAMCP-683 (release 2.17.0 unit B6): the native assistant exposure reads
add Core's legacy exposure store and the entity's name, state, area, floor
and labels (D2, nothing lost).

Architect rulings, 2026-12-11 (consolidated step 1):
- The legacy part comes from ``homeassistant/expose_entity/list``, admin
  only in Core (``require_admin``). A token that is not admin gets the
  registry exposure, partial, with the classified reason
  ``legacy_exposure_admin_required`` (Q2). The descriptions say so.
- Area is the effective area: the entity's own, else its device's, else the
  device's main parent's (one device registry read). Area, floor and labels
  carry ids and names. Legacy-only entities are rows in the main listing.
- Reads are batched (HAMCP-634): each source is read once per call, never
  once per row; ``get_entries`` stays one request per 50 ids.
- D5 item 6, an ACCEPTED LOSS: Core's list reports only true values, so an
  explicit ``should_expose`` false of an entity outside the registry is not
  read. ``.storage`` is never read. The descriptions say so.

Builder choices pinned here (sent to the architect with the tests):
- A registered entity's values come from its registry entry only, as in
  Core (``async_get_entity_settings``); for it the single read sends no
  legacy read at all, so a non-admin token loses nothing there.
- A legacy read that fails for another reason is
  ``legacy_exposure_unavailable``; a failed enrichment source is
  ``enrichment_unavailable`` and nulls only the fields it feeds.
- Labels are the entity's labels plus its device's (ha-mcp 9.2.0
  ``_effective_labels_for_entry``), sorted by id.
- ``friendly_name`` and ``state`` come from one ``GET /states``; an entity
  without a state has both null, which is not a partial reason.

Fixtures model Home Assistant Core 2026.12.2
(``components/homeassistant/exposed_entities.py`` ``ws_list_exposed_entities``
586-611: ``{"exposed_entities": {entity_id: {assistant: True}}}`` over the
legacy store and the registry, true values only). Every value is
synthetic; nothing is contacted.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL_AUDIT = ROOT / "TOOL_AUDIT.md"
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests import test_hamcp600_assistant_exposure_list as listing  # noqa: E402
from tests.test_hamcp591_native_lists import (  # noqa: E402
    ATTRIBUTE_NEEDLE, BUDGET, ID_SECRET, SECRET, registry_row, state, states,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.errors import AuthorizationError, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

SINGLE = contracts.ASSISTANT_EXPOSURE
LISTING = contracts.ASSISTANT_EXPOSURE_LIST
GET_ENTRIES = listing.GET_ENTRIES
EXPOSE_LIST = "homeassistant/expose_entity/list"
LAMP, STRIP, GROUP = listing.LAMP, listing.STRIP, listing.GROUP
YAML = "light.synthetic_yaml_lamp"
ASSISTANTS = core.EXPOSURE_ASSISTANTS
ALL_NONE = dict.fromkeys(ASSISTANTS)
LEASE = {"core.basic_websocket_read", "core.basic_rest_read", "core.non_device_registry_read",
         "core.direct_device_registry_read"}
NEW_FIELDS = {"entity_status", "friendly_name", "state", "area", "floor", "labels"}
ROW_KEYS = listing.ROW_KEYS | NEW_FIELDS
SINGLE_KEYS = {"schema", "completeness", "partial_reasons", "redaction", "sources", "entity_id",
               "entity_status", "exposed_to", "is_exposed_anywhere", "invalid_fields",
               "friendly_name", "state", "area", "floor", "labels"}

AREAS = [
    {"aliases": [], "area_id": "synthetic_kitchen", "floor_id": "synthetic_ground", "humidity_entity_id": None,
     "icon": None, "labels": [], "name": "Synthetic kitchen", "picture": None, "temperature_entity_id": None,
     "created_at": 1.0, "modified_at": 1.0},
    {"aliases": [], "area_id": "synthetic_den", "floor_id": None, "humidity_entity_id": None, "icon": None,
     "labels": [], "name": "Synthetic den", "picture": None, "temperature_entity_id": None,
     "created_at": 1.0, "modified_at": 1.0},
]
FLOORS = [{"aliases": [], "created_at": 1.0, "floor_id": "synthetic_ground", "icon": None, "level": 0,
           "modified_at": 1.0, "name": "Synthetic ground"}]
LABELS = [
    {"color": None, "created_at": 1.0, "description": None, "icon": None, "label_id": "synthetic_night",
     "modified_at": 1.0, "name": "Synthetic night"},
    {"color": None, "created_at": 1.0, "description": None, "icon": None, "label_id": "synthetic_device_tag",
     "modified_at": 1.0, "name": "Synthetic device tag"},
]


def device(device_id, area_id=None, parent=None, labels=()):
    """One ``config/device_registry/list`` row (Core 2026.12.2 keys used here)."""
    return {"area_id": area_id, "config_entries": [], "config_entries_subentries": {}, "configuration_url": None,
            "connections": [], "created_at": 1.0, "disabled_by": None, "entry_type": None, "hw_version": None,
            "id": device_id, "identifiers": [], "labels": list(labels), "manufacturer": "Synthetic",
            "model": "Synthetic", "model_id": None, "modified_at": 1.0, "name": f"Synthetic {device_id}",
            "name_by_user": None, "next_name_part": None, "parent_device_id": parent, "primary_config_entry": None,
            "serial_number": None, "sw_version": None, "via_device_id": None}


DEVICES = [device("synthetic_main", area_id="synthetic_den", labels=["synthetic_device_tag"]),
           device("synthetic_child", parent="synthetic_main")]
# Where each registered entity sits: its own area and labels, or its device.
PLACES = {
    LAMP: {"area_id": "synthetic_kitchen", "labels": ["synthetic_night"]},
    STRIP: {"device_id": "synthetic_main"},
    GROUP: {"device_id": "synthetic_child"},
}
# Core's list: true values only, registry and legacy store together. The
# registry part is ignored for a registered entity (its entry decides).
LEGACY = {
    YAML: {"conversation": True},
    LAMP: {"conversation": True, "cloud.google_assistant": True},
}

KITCHEN = {"area_id": "synthetic_kitchen", "name": "Synthetic kitchen"}
DEN = {"area_id": "synthetic_den", "name": "Synthetic den"}
GROUND = {"floor_id": "synthetic_ground", "name": "Synthetic ground"}
NIGHT = {"label_id": "synthetic_night", "name": "Synthetic night"}
DEVICE_TAG = {"label_id": "synthetic_device_tag", "name": "Synthetic device tag"}


def house_states():
    return [*states(), state(YAML, "on", friendly_name="Synthetic YAML lamp")]


def house_registry():
    rows = []
    for row in house_states():
        if row["entity_id"] == YAML:
            continue
        platform = {"scene.synthetic_vendor": "synthetic_vendor", LAMP: "synthetic_light",
                    STRIP: "synthetic_light", GROUP: "group"}.get(row["entity_id"], "homeassistant")
        rows.append(registry_row(row["entity_id"], platform, **PLACES.get(row["entity_id"], {})))
    return rows


class HouseBase(listing.ListBase):
    """A synthetic house: registry, devices, areas, floors, labels, states
    and Core's exposure list. Every Core frame is recorded."""

    def setUp(self):
        super().setUp()
        self.set_states(house_states(), registry=False)
        self.values["config/entity_registry/list"] = house_registry()
        self.values["config/area_registry/list"] = copy.deepcopy(AREAS)
        self.values["config/floor_registry/list"] = copy.deepcopy(FLOORS)
        self.values["config/label_registry/list"] = copy.deepcopy(LABELS)
        self.values["config/device_registry/list"] = copy.deepcopy(DEVICES)
        self.values[EXPOSE_LIST] = {"exposed_entities": copy.deepcopy(LEGACY)}
        self.entries[YAML] = None

    def default(self, entity_id):
        return {**super().default(entity_id), **PLACES.get(entity_id, {})}

    async def read(self, entity_id=LAMP, budget=BUDGET):
        request = contracts.validate_list_arguments({"entity_id": entity_id}, SINGLE)
        return await service.get_assistant_exposure(request, session_factory=self.factory,
                                                    known_secrets=(SECRET, ID_SECRET), budget=budget)

    def not_admin(self):
        self.values[EXPOSE_LIST] = AuthorizationError()

    def frames(self):
        return [f"GET {call[2]}" if call[0] == "rest" else call[1]["type"] for call in self.calls]

    def allowed(self, contract):
        return {core.READS[name].command.split("?")[0] for name in contract.reads}


class SingleTests(HouseBase):
    async def test_a_registered_entity_gains_name_state_area_floor_and_labels(self):
        reply = await self.read(LAMP)
        self.assertEqual(set(reply), SINGLE_KEYS)
        self.assertEqual(reply["schema"], "assistant-exposure-v2")
        self.assertEqual((reply["completeness"], reply["partial_reasons"], reply["entity_status"]),
                         ("complete", [], "registered"))
        self.assertEqual(reply["exposed_to"], {"cloud.alexa": False, "cloud.google_assistant": None,
                                               "conversation": True})
        self.assertEqual((reply["friendly_name"], reply["state"]), ("Synthetic lamp", "on"))
        self.assertEqual((reply["area"], reply["floor"], reply["labels"]), (KITCHEN, GROUND, [NIGHT]))

    async def test_a_registered_entitys_values_come_from_its_entry_and_no_legacy_read_is_sent(self):
        # The list says google True for the lamp; the entry stores nothing.
        reply = await self.read(LAMP)
        self.assertIsNone(reply["exposed_to"]["cloud.google_assistant"])
        self.assertNotIn(EXPOSE_LIST, self.frames())

    async def test_a_registered_entity_loses_nothing_without_admin(self):
        self.not_admin()
        reply = await self.read(LAMP)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_the_area_is_the_devices_then_its_main_parents(self):
        strip, group = await self.read(STRIP), await self.read(GROUP)
        self.assertEqual((strip["area"], strip["floor"], strip["labels"]), (DEN, None, [DEVICE_TAG]))
        self.assertEqual((group["area"], group["floor"], group["labels"]), (DEN, None, []))
        self.assertEqual((group["friendly_name"], group["state"]), (None, "on"))

    async def test_an_unregistered_entitys_legacy_true_is_now_found(self):
        reply = await self.read(YAML)
        self.assertEqual(reply["entity_status"], "not_registered")
        self.assertEqual(reply["exposed_to"], {**ALL_NONE, "conversation": True})
        self.assertIs(reply["is_exposed_anywhere"], True)
        # D5 item 6: a stored false outside the registry is not read, so the
        # other values stay unknown and the reply stays partial.
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["not_in_entity_registry"]))
        self.assertEqual((reply["friendly_name"], reply["state"]), ("Synthetic YAML lamp", "on"))
        self.assertEqual((reply["area"], reply["floor"], reply["labels"]), (None, None, []))

    async def test_an_unregistered_entity_absent_from_the_list_is_all_null(self):
        self.values[EXPOSE_LIST] = {"exposed_entities": {}}
        reply = await self.read(YAML)
        self.assertEqual((reply["exposed_to"], reply["is_exposed_anywhere"]), (ALL_NONE, None))
        self.assertEqual(reply["partial_reasons"], ["not_in_entity_registry"])

    async def test_without_admin_the_legacy_part_is_withheld_with_a_classified_reason(self):
        self.not_admin()
        reply = await self.read(YAML)
        self.assertEqual(reply["exposed_to"], ALL_NONE)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["legacy_exposure_admin_required", "not_in_entity_registry"]))

    async def test_a_legacy_read_that_fails_otherwise_is_unavailable_not_admin(self):
        for failure in (RuntimeError("synthetic"), ["not", "a", "mapping"], {"no_exposed_entities": {}},
                        {"exposed_entities": ["not", "a", "mapping"]}):
            with self.subTest(failure=failure):
                self.calls.clear()
                self.values[EXPOSE_LIST] = failure
                reply = await self.read(YAML)
                self.assertEqual(reply["exposed_to"], ALL_NONE)
                self.assertEqual(reply["partial_reasons"], ["legacy_exposure_unavailable", "not_in_entity_registry"])

    async def test_a_drifted_legacy_value_is_withheld_and_named(self):
        self.values[EXPOSE_LIST] = {"exposed_entities": {YAML: {"conversation": "yes", "cloud.alexa": True}}}
        reply = await self.read(YAML)
        self.assertEqual(reply["exposed_to"], {**ALL_NONE, "cloud.alexa": True})
        self.assertEqual(reply["invalid_fields"], ["conversation"])
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_failed_enrichment_source_nulls_only_its_fields(self):
        self.values["/states"] = RuntimeError("synthetic")
        reply = await self.read(LAMP)
        self.assertEqual((reply["friendly_name"], reply["state"]), (None, None))
        self.assertEqual((reply["area"], reply["floor"], reply["labels"]), (KITCHEN, GROUND, [NIGHT]))
        self.assertEqual(reply["exposed_to"]["conversation"], True)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["enrichment_unavailable"]))

    async def test_a_secret_in_a_friendly_name_is_redacted(self):
        self.set_states([*house_states()[:-1], state(YAML, "on", friendly_name=f"Lamp {SECRET}")], registry=False)
        reply = await self.read(YAML)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_every_frame_is_in_the_lease_and_each_source_is_read_once(self):
        for entity_id in (LAMP, YAML):
            with self.subTest(entity_id=entity_id):
                self.calls.clear()
                await self.read(entity_id)
                sent = self.frames()
                self.assertTrue(sent)
                self.assertEqual(set(sent) - self.allowed(SINGLE), set())
                self.assertEqual(len(sent), len(set(sent)), sent)


class ListTests(HouseBase):
    async def test_legacy_only_entities_are_rows_in_the_main_listing(self):
        reply = await self.report()
        rows = self.rows(reply)
        self.assertEqual((reply["schema"], reply["total"], reply["returned"]), ("assistant-exposure-list-v2", 7, 7))
        self.assertEqual(list(rows), sorted(rows))
        self.assertEqual(set(rows[YAML]), ROW_KEYS)
        self.assertEqual((rows[YAML]["entity_status"], rows[YAML]["exposed_to"], rows[YAML]["is_exposed_anywhere"]),
                         ("not_registered", {**ALL_NONE, "conversation": True}, True))
        self.assertEqual(rows[LAMP]["entity_status"], "registered")
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_each_row_gains_name_state_and_effective_area(self):
        rows = self.rows(await self.report())
        self.assertEqual(set(rows[LAMP]), ROW_KEYS)
        self.assertEqual({key: rows[LAMP][key] for key in ("friendly_name", "state", "area", "floor", "labels")},
                         {"friendly_name": "Synthetic lamp", "state": "on", "area": KITCHEN, "floor": GROUND,
                          "labels": [NIGHT]})
        self.assertEqual((rows[STRIP]["area"], rows[STRIP]["labels"]), (DEN, [DEVICE_TAG]))
        self.assertEqual((rows[GROUP]["area"], rows[GROUP]["friendly_name"]), (DEN, None))

    async def test_a_registered_rows_values_come_from_its_entry_not_the_list(self):
        rows = self.rows(await self.report())
        self.assertIsNone(rows[LAMP]["exposed_to"]["cloud.google_assistant"])

    async def test_the_coverage_says_what_is_read_and_the_accepted_loss(self):
        reply = await self.report()
        self.assertEqual(reply["coverage"], {
            "source": "entity_registry", "legacy_yaml_exposure": "read",
            "entities_without_registry_entry": "listed_when_exposed",
            "should_expose_false_outside_registry": "not_read"})

    async def test_without_admin_registered_rows_stay_and_the_reason_is_classified(self):
        self.not_admin()
        reply = await self.report()
        rows = self.rows(reply)
        self.assertNotIn(YAML, rows)
        self.assertEqual(reply["total"], 6)
        self.assertEqual(rows[LAMP]["exposed_to"]["conversation"], True)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["legacy_exposure_admin_required"]))

    async def test_a_legacy_read_that_fails_otherwise_is_unavailable(self):
        self.values[EXPOSE_LIST] = RuntimeError("synthetic")
        reply = await self.report()
        self.assertEqual(reply["total"], 6)
        self.assertEqual(reply["partial_reasons"], ["legacy_exposure_unavailable"])

    async def test_a_legacy_key_that_is_not_an_entity_id_is_drift_and_never_listed(self):
        self.values[EXPOSE_LIST] = {"exposed_entities": {**LEGACY, "Not An Entity": {"conversation": True}}}
        reply = await self.report()
        self.assertNotIn("Not An Entity", json.dumps(reply))
        self.assertEqual((reply["total"], reply["partial_reasons"]), (7, ["field_drift"]))

    async def test_a_failed_device_registry_nulls_only_the_device_areas(self):
        self.values["config/device_registry/list"] = RuntimeError("synthetic")
        reply = await self.report()
        rows = self.rows(reply)
        self.assertEqual(rows[LAMP]["area"], KITCHEN)
        self.assertIsNone(rows[STRIP]["area"])
        self.assertIsNone(rows[GROUP]["area"])
        self.assertEqual(reply["partial_reasons"], ["enrichment_unavailable"])

    async def test_pages_cover_every_row_once_with_legacy_rows_in_order(self):
        seen, cursor = [], ""
        for _ in range(10):
            reply = await self.report(limit=2, cursor=cursor)
            seen += [row["entity_id"] for row in reply["entities"]]
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual(seen, sorted({*(row["entity_id"] for row in house_registry()), YAML}))

    async def test_every_frame_is_in_the_lease_and_each_source_is_read_once(self):
        await self.report()
        sent = self.frames()
        self.assertEqual(set(sent) - self.allowed(LISTING), set())
        self.assertEqual(len(sent), len(set(sent)), sent)
        self.assertIn(EXPOSE_LIST, sent)


class BulkTests(HouseBase):
    """HAMCP-634: a hundred rows still cost one read per source."""

    def setUp(self):
        super().setUp()
        lights = [state(f"light.synthetic_bulk_{index:03d}", "on", friendly_name=f"Bulk {index}")
                  for index in range(100)]
        self.set_states([*house_states(), *lights], registry=False)
        self.values["config/entity_registry/list"] = [
            *house_registry(), *(registry_row(row["entity_id"], "synthetic_light",
                                              area_id="synthetic_kitchen", labels=["synthetic_night"])
                                 for row in lights)]

    async def test_a_full_page_costs_one_read_per_source(self):
        reply = await self.report(limit=100)
        self.assertEqual(reply["returned"], 100)
        sent = self.frames()
        counts = {frame: sent.count(frame) for frame in set(sent)}
        self.assertLessEqual(counts.pop(GET_ENTRIES), math.ceil(100 / core.EXPOSURE_CHUNK))
        self.assertEqual(set(counts.values()), {1}, counts)


class GuardTests(HouseBase):
    """One test per guard the first mutant run (bc9d9c7c, 24/41) left alive."""

    async def test_a_lease_change_after_the_entry_read_is_refused_not_partial(self):
        for entity_id, frame in ((YAML, EXPOSE_LIST), (LAMP, "/states")):
            with self.subTest(entity_id=entity_id):
                def bump(sent, frame=frame):
                    if sent == frame:
                        self.core.generation += 1
                self.socket.hook = self.rest.hook = bump
                with self.assertRaises(GovernanceError) as error:
                    await self.read(entity_id)
                self.assertRefused("authority_unavailable", error)

    async def test_the_entitys_own_area_wins_over_its_devices(self):
        self.entries[LAMP] = self.default(LAMP) | {"device_id": "synthetic_main"}
        reply = await self.read(LAMP)
        self.assertEqual((reply["area"], reply["floor"]), (KITCHEN, GROUND))
        self.assertEqual(reply["labels"], [DEVICE_TAG, NIGHT])

    async def test_labels_are_sorted_by_id_whatever_order_core_sends(self):
        self.entries[LAMP] = self.default(LAMP) | {"labels": ["synthetic_night", "synthetic_device_tag"]}
        self.assertEqual((await self.read(LAMP))["labels"], [DEVICE_TAG, NIGHT])

    async def test_a_state_or_name_of_the_wrong_kind_is_withheld_and_named(self):
        rows = [row for row in house_states() if row["entity_id"] != LAMP]
        self.set_states([*rows, state(LAMP, 5, friendly_name=7)], registry=False)
        reply = await self.read(LAMP)
        self.assertEqual((reply["friendly_name"], reply["state"]), (None, None))
        self.assertEqual(reply["invalid_fields"], ["friendly_name", "state"])
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_a_placement_of_the_wrong_kind_is_withheld_and_named(self):
        for changed, field in (({"area_id": 5}, "area"), ({"device_id": 5}, "area"),
                               ({"labels": [5]}, "labels"), ({"labels": "synthetic_night"}, "labels")):
            with self.subTest(changed=changed):
                self.entries[LAMP] = self.default(LAMP) | changed
                reply = await self.read(LAMP)
                self.assertEqual(reply["invalid_fields"], [field])
                self.assertEqual(reply["partial_reasons"], ["field_drift"])
                if field == "area":
                    self.assertEqual((reply["area"], reply["floor"]), (None, None))
                    if "area_id" in changed:
                        self.assertEqual(reply["labels"], [NIGHT])
                else:
                    self.assertIsNone(reply["labels"])
                    self.assertEqual(reply["area"], KITCHEN)

    async def test_legacy_settings_that_are_not_a_mapping_are_every_assistant_invalid(self):
        self.values[EXPOSE_LIST] = {"exposed_entities": {YAML: "synthetic"}}
        reply = await self.read(YAML)
        self.assertEqual((reply["exposed_to"], reply["invalid_fields"]), (ALL_NONE, sorted(ASSISTANTS)))
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_legacy_row_with_no_value_is_not_listed(self):
        self.values[EXPOSE_LIST] = {"exposed_entities": {YAML: {}}}
        reply = await self.report()
        self.assertNotIn(YAML, self.rows(reply))
        self.assertEqual(reply["total"], 6)

    async def test_a_legacy_only_row_sends_no_get_entries(self):
        reply = await self.report()
        self.assertIn(YAML, self.rows(reply))
        self.assertNotIn(YAML, self.sent())

    async def test_a_registry_that_dropped_rows_marks_legacy_rows_unresolved(self):
        self.values["config/entity_registry/list"] = [*house_registry(), "synthetic"]
        rows = self.rows(await self.report())
        self.assertEqual((rows[YAML]["entity_status"], rows[LAMP]["entity_status"]), ("unresolved", "registered"))

    async def test_an_unread_device_registry_leaves_device_labels_unknown(self):
        self.values["config/device_registry/list"] = RuntimeError("synthetic")
        rows = self.rows(await self.report())
        self.assertEqual((rows[LAMP]["labels"], rows[STRIP]["labels"], rows[GROUP]["labels"]), ([NIGHT], None, None))


READ_COVERAGE = {"source": "entity_registry", "legacy_yaml_exposure": "read",
                 "entities_without_registry_entry": "listed_when_exposed",
                 "should_expose_false_outside_registry": "not_read"}
# A failed legacy read: the values 2.15 disclosed when the list was never sent.
UNREAD_COVERAGE = {"source": "entity_registry", "legacy_yaml_exposure": "not_read",
                   "entities_without_registry_entry": "not_listed",
                   "should_expose_false_outside_registry": "not_read"}
LEGACY_FAILURES = (
    ("not_admin", AuthorizationError(), "legacy_exposure_admin_required"),
    ("raised", RuntimeError("synthetic"), "legacy_exposure_unavailable"),
    ("not_a_mapping", ["not", "a", "mapping"], "legacy_exposure_unavailable"),
    ("over_bound", {"exposed_entities": {f"light.synthetic_{index}": {"conversation": True}
                                         for index in range(core.MAX_ITEMS + 1)}}, "legacy_exposure_unavailable"),
)
DRIFT_NEEDLE = "synthetic_drift_677"
LEGACY_DRIFTS = (
    ("unknown_assistant", {"exposed_entities": {**copy.deepcopy(LEGACY),
                                                YAML: {"conversation": True, f"{DRIFT_NEEDLE}.assistant": True}}}),
    ("extra_top_level_key", {"exposed_entities": copy.deepcopy(LEGACY), DRIFT_NEEDLE: 1}),
)


class LegacyOutcomeTests(HouseBase):
    """Cursor #712 r1: coverage (R712-01) and partial reasons (R712-02)
    follow this call's legacy read, not a fixed banner."""

    async def test_a_failed_legacy_read_says_it_was_not_read_and_keeps_registry_rows(self):
        for label, failure, reason in LEGACY_FAILURES:
            with self.subTest(failure=label):
                self.values[EXPOSE_LIST] = failure
                reply = await self.report()
                rows = self.rows(reply)
                self.assertEqual(reply["coverage"], UNREAD_COVERAGE)
                self.assertNotIn(YAML, json.dumps(reply))
                self.assertEqual(reply["total"], 6)
                self.assertIs(rows[LAMP]["exposed_to"]["conversation"], True)
                self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", [reason]))

    async def test_a_read_legacy_list_keeps_the_read_coverage_even_when_drifted(self):
        for label, payload in (("clean", {"exposed_entities": copy.deepcopy(LEGACY)}), *LEGACY_DRIFTS):
            with self.subTest(payload=label):
                self.values[EXPOSE_LIST] = payload
                self.assertEqual((await self.report())["coverage"], READ_COVERAGE)

    async def test_legacy_drift_makes_the_list_partial_and_keeps_known_values(self):
        for label, payload in LEGACY_DRIFTS:
            with self.subTest(payload=label):
                self.values[EXPOSE_LIST] = payload
                reply = await self.report()
                self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
                self.assertEqual(self.rows(reply)[YAML]["exposed_to"], {**ALL_NONE, "conversation": True})
                self.assertNotIn(DRIFT_NEEDLE, json.dumps(reply))

    async def test_legacy_drift_makes_an_unregistered_get_partial_and_keeps_known_values(self):
        for label, payload in LEGACY_DRIFTS:
            with self.subTest(payload=label):
                self.values[EXPOSE_LIST] = payload
                reply = await self.read(YAML)
                self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                                 ("partial", ["field_drift", "not_in_entity_registry"]))
                self.assertEqual(reply["exposed_to"], {**ALL_NONE, "conversation": True})
                self.assertEqual(reply["invalid_fields"], [])
                self.assertNotIn(DRIFT_NEEDLE, json.dumps(reply))

    async def test_a_registered_get_reads_no_legacy_list_so_its_drift_does_not_apply(self):
        for label, payload in LEGACY_DRIFTS:
            with self.subTest(payload=label):
                self.calls.clear()
                self.values[EXPOSE_LIST] = payload
                reply = await self.read(LAMP)
                self.assertNotIn(EXPOSE_LIST, self.frames())
                self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))


class ProjectionGuardTests(unittest.TestCase):
    """``core_reads.project_exposed_entities``: each drift is named."""

    def project(self, raw):
        return core_reads.project_exposed_entities(raw)

    def test_a_clean_reply_is_complete(self):
        result = self.project({"exposed_entities": {YAML: {"conversation": True}}})
        self.assertEqual((result.status, result.partial), (core.COMPLETE, ()))

    def test_an_unknown_assistant_is_drift_and_the_known_values_stay(self):
        result = self.project({"exposed_entities": {YAML: {"conversation": True, "synthetic.assistant": True}}})
        self.assertEqual(result.partial, ("field_drift",))
        self.assertEqual(dict(result.value[YAML]), {**ALL_NONE, "conversation": True})

    def test_an_unknown_top_level_key_is_drift(self):
        result = self.project({"exposed_entities": {}, "synthetic": 1})
        self.assertEqual(result.partial, ("field_drift",))

    def test_settings_that_are_not_a_mapping_are_every_assistant_invalid(self):
        result = self.project({"exposed_entities": {YAML: ["conversation"]}})
        self.assertEqual(result.partial, ("field_drift",))
        self.assertEqual(dict(result.value[YAML]), dict.fromkeys(ASSISTANTS, core_reads.INVALID))

    def test_a_list_over_the_item_bound_is_withheld(self):
        listed = {f"light.synthetic_{index}": {"conversation": True} for index in range(core.MAX_ITEMS + 1)}
        result = self.project({"exposed_entities": listed})
        self.assertEqual((result.status, result.reason, result.value, result.observed),
                         (core.UNAVAILABLE, "inventory_bound_exceeded", None, core.MAX_ITEMS + 1))


class LeaseTests(unittest.TestCase):
    """HAMCP-689: every command the tools newly send is in their lease row."""

    def test_the_legacy_list_is_a_declared_admin_read(self):
        read = core.READS["exposed_entities"]
        self.assertEqual((read.transport, read.command, read.requirement),
                         ("websocket", EXPOSE_LIST, "core.basic_websocket_read"))

    def test_each_contract_reads_the_legacy_list_states_and_registries(self):
        for contract in (SINGLE, LISTING):
            with self.subTest(contract=contract.name):
                self.assertLessEqual({"exposed_entities", "entity_exposure_entries", "area_registry",
                                      "floor_registry", "label_registry", "device_registry"}, set(contract.reads))
                self.assertTrue({"states", "state_rows"} & set(contract.reads))

    def test_each_read_is_inside_the_tools_static_lease_row(self):
        for contract in (SINGLE, LISTING):
            with self.subTest(contract=contract.name):
                row = set(STATIC_TOOL_CORE_REQUIREMENTS[contract.name])
                self.assertEqual(row, LEASE)
                self.assertLessEqual({core.READS[name].requirement for name in contract.reads}, row)
                self.assertLessEqual(set(contract.requirements), row)

    def test_the_new_reasons_are_closed_contract_reasons(self):
        for contract in (SINGLE, LISTING):
            with self.subTest(contract=contract.name):
                self.assertLessEqual({"legacy_exposure_admin_required", "legacy_exposure_unavailable",
                                      "enrichment_unavailable"}, set(contract.partial_reasons))


class DescriptionTests(unittest.TestCase):
    @staticmethod
    def text(function):
        return " ".join((function.__doc__ or "").split())

    def test_both_descriptions_name_admin_the_reason_the_fields_and_the_accepted_loss(self):
        for function in (tool_module.get_assistant_exposure, tool_module.list_assistant_exposure):
            text = self.text(function)
            for word in ("admin", "legacy_exposure_admin_required", "friendly_name", "state", "area", "floor",
                         "labels", "false", "not read"):
                with self.subTest(tool=function.__name__, word=word):
                    self.assertIn(word, text)

    def test_the_old_not_read_claims_are_gone(self):
        self.assertNotIn("which this tool does not read", self.text(tool_module.get_assistant_exposure))
        self.assertNotIn("(legacy YAML-only exposure) is not listed", self.text(tool_module.list_assistant_exposure))

    def test_the_routing_scopes_name_the_legacy_read(self):
        for name in (SINGLE.name, LISTING.name):
            with self.subTest(tool=name):
                scope = routing.ANALYTICAL_PROVIDER_POLICIES[name]["scope"]
                self.assertIn(EXPOSE_LIST, scope)
                self.assertNotIn(f"{EXPOSE_LIST} never sent", scope)




class TrustWordingTests(unittest.TestCase):
    """Architect ruling 23:3x: the trust profiles move to v2, and the READS
    docstring and both capability rows say plainly that the legacy read is
    admin-only, when it is sent, and that a refusal never fails the
    registry part. No "non-admin" wording may cover it."""

    PROFILES = {SINGLE.name: "assistant-exposure-read-v2", LISTING.name: "assistant-exposure-list-read-v2"}

    @staticmethod
    def row(name):
        (row,) = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
        return row

    def test_the_trust_profiles_are_v2_everywhere(self):
        audit = TOOL_AUDIT.read_text(encoding="utf-8")
        for contract in (SINGLE, LISTING):
            with self.subTest(tool=contract.name):
                profile = self.PROFILES[contract.name]
                self.assertEqual(contract.profile, profile)
                self.assertEqual(self.row(contract.name)["trust_profile"], profile)
                self.assertIn(f"`{profile}`", audit)
                self.assertNotIn(f"`{profile[:-1]}1`", audit)

    def test_the_reply_schemas_are_v2(self):
        # Architect 23:33: the coverage meaning changes, so the schema ids move too.
        self.assertEqual((SINGLE.schema, LISTING.schema), ("assistant-exposure-v2", "assistant-exposure-list-v2"))

    def test_each_capability_row_says_admin_only_when_sent_and_refusal_is_partial(self):
        when = {SINGLE.name: "only for an entity without a registry entry", LISTING.name: "once per call"}
        for name in (SINGLE.name, LISTING.name):
            row = self.row(name)
            text = " ".join(str(row[key]) for key in ("required_semantics", "completeness",
                                                      "security_justification"))
            for words in ("homeassistant/expose_entity/list", "admin-only", when[name],
                          "legacy_exposure_admin_required", "never fails the registry"):
                with self.subTest(tool=name, words=words):
                    self.assertIn(words, text)
            with self.subTest(tool=name, words="no never-sent claim"):
                self.assertNotIn("expose_entity/list is never sent", text)
                self.assertNotIn("non-admin", row["security_justification"])

    def test_the_reads_docstring_says_admin_only(self):
        text = " ".join((core.__doc__ or "").split())
        self.assertNotIn("``homeassistant/expose_entity/list`` command is still never sent", text)
        self.assertRegex(text, r"``exposed_entities`` is ``homeassistant/expose_entity/list``[^.]*admin-only")


if __name__ == "__main__":
    unittest.main()
