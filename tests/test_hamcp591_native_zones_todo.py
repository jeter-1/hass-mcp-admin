"""HAMCP-591: native zone list (``list_zones``) and to-do list list
(``list_todo_lists``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): personal data ships without its personal fields (B1);
zones return "id, name, entity_id, radius, passive, editable, source, icon,
and occupant COUNTS; withhold latitude/longitude and person/tracker ids" (C3);
to-do is "list-level only (entity_id, name, item counts by status); no item
text" (C4). B8 keeps the delegated twins (``ha_get_zone``, ``ha_get_todo``).
Q-A (Josh, "Q-A yes") approved the additive ``todo_items`` row.

Fixtures model Home Assistant Core 2026.11.3 replies: zone state rows
(``components/zone/__init__.py``), a storage zone's registry row (platform
``zone``, ``unique_id`` the stored id; YAML zones and ``zone.home`` are not
registered), to-do state rows and ``todo/item/list`` (``components/todo/
__init__.py``: ``{"items": [...]}``, ``status`` ``needs_action`` or
``completed``). Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    ATTRIBUTE_NEEDLE, BUDGET, ID_SECRET, SECRET, STATE_NEEDLE, Base, SyntheticWebSocket, registry_row, state,
)
from ha_mcp_engineering import capabilities, paging, sanitization  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_entities as upstream_entities  # noqa: E402
from ha_mcp_engineering.providers.upstream_reads_9_2_keys import ROWS as TWIN_ROWS  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.search import configs, engine  # noqa: E402
from ha_mcp_engineering.helper_settings import contracts as helper_contracts  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

ZONES = contracts.ZONES
TODO = contracts.TODO_LISTS
STATES = "/states"
REGISTRY = "config/entity_registry/list"
TODO_ITEMS = "todo/item/list"
HOME_NAME = "Synthetic home name"
# Values that must never reach a reply.
LATITUDE_NEEDLE = 12.3456789
LONGITUDE_NEEDLE = -98.7654321
PERSON_NEEDLE = "person.synthetic_occupant_needle"
TRACKER_NEEDLE = "device_tracker.synthetic_phone_needle"
SUMMARY_NEEDLE = "synthetic item summary needle"
DESCRIPTION_NEEDLE = "synthetic item description needle"
DUE_NEEDLE = "2026-12-24"
STORED_ID = "0123456789abcdef0123456789abcdef"
ZONE_KEYS = {"entity_id", "zone_id", "source", "name", "icon", "radius", "passive", "editable",
             "latitude", "longitude", "person_count", "person_ids", "person_ids_truncated",
             "device_tracker_count", "device_tracker_ids", "device_tracker_ids_truncated", "personal_data",
             "invalid_fields"}
ZONE_ABSENT = {"latitude": None, "longitude": None, "person_count": None, "person_ids": None,
               "person_ids_truncated": False, "device_tracker_count": None, "device_tracker_ids": None,
               "device_tracker_ids_truncated": False, "personal_data": []}
TODO_KEYS = {"entity_id", "name", "icon", "supported_features", "state", "state_reason", "item_counts", "items",
             "items_truncated", "invalid_fields"}
COUNT_KEYS = ("total", "needs_action", "completed", "no_status", "unrecognized")


def zone(object_id, name=None, /, **attributes):
    # Core 2026.11.3 ``Zone._generate_attrs`` plus the entity's icon and name.
    values = {"latitude": LATITUDE_NEEDLE, "longitude": LONGITUDE_NEEDLE, "radius": 100, "passive": False,
              "persons": [], "device_trackers": [], "editable": True, "icon": "mdi:map-marker",
              "friendly_name": name or f"Synthetic {object_id}"}
    values.update(attributes)
    return state(f"zone.{object_id}", str(len(values["persons"]) if type(values["persons"]) is list else 0),
                 **values)


def item(status="needs_action", **extra):
    # Core 2026.11.3 ``TodoItem`` as ``todo/item/list`` sends it.
    row = {"uid": "synthetic-uid", "summary": SUMMARY_NEEDLE, "status": status}
    row.update(extra)
    return row


def contracts_todo_kept():
    return core_reads.TODO_ITEMS_KEPT


def entry(summary=SUMMARY_NEEDLE, status="needs_action", due=None, description=None, uid="synthetic-uid",
          completed=None):
    # One returned item: the four fields, and since HAMCP-679 (release 2.17.0
    # B3) Core's uid and completed time.
    return {"summary": summary, "status": status, "due": due, "description": description, "uid": uid,
            "completed": completed}


def counts(total=0, needs_action=0, completed=0, no_status=0, unrecognized=0):
    return {"total": total, "needs_action": needs_action, "completed": completed, "no_status": no_status,
            "unrecognized": unrecognized}


class ZoneBase(Base):
    def setUp(self):
        super().setUp()
        self.values[STATES] = [
            zone("home", HOME_NAME, icon="mdi:home", radius=100, persons=[PERSON_NEEDLE]),
            zone("synthetic_office", radius=150.5, persons=[PERSON_NEEDLE, "person.synthetic_b"],
                 device_trackers=[TRACKER_NEEDLE]),
            zone("synthetic_yaml", editable=False, passive=True),
            state("light.synthetic_lamp", "on", friendly_name="Synthetic lamp"),
        ]
        self.values[REGISTRY] = [
            registry_row("zone.synthetic_office", "zone", unique_id=STORED_ID),
            registry_row("light.synthetic_lamp", "synthetic_light"),
        ]
        self.codec = CursorCodec(ZONES.name)

    async def run_list(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, ZONES)
        return await service.list_zones(request, session_factory=self.factory, known_secrets=(SECRET, ID_SECRET),
                                        codec=self.codec, budget=budget)

    async def refused(self, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(**arguments)
        self.assertRefused(reason, error)

    def rows(self, reply):
        return {row["entity_id"]: row for row in reply["zones"]}


class ZoneProjectionTests(ZoneBase):
    async def test_every_zone_is_projected_with_its_source(self):
        reply = await self.run_list()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("zone-list-v1", "complete", []))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (3, 3, False, None))
        rows = self.rows(reply)
        self.assertEqual(list(rows), ["zone.home", "zone.synthetic_office", "zone.synthetic_yaml"])
        self.assertEqual(rows["zone.home"], {
            "entity_id": "zone.home", "zone_id": None, "source": "not_stored", "name": HOME_NAME,
            "icon": "mdi:home", "radius": 100, "passive": False, "editable": True,
            "latitude": LATITUDE_NEEDLE, "longitude": LONGITUDE_NEEDLE, "person_count": 1,
            "person_ids": [PERSON_NEEDLE], "person_ids_truncated": False, "device_tracker_count": 0,
            "device_tracker_ids": [], "device_tracker_ids_truncated": False,
            "personal_data": ["latitude", "longitude", "person_ids"],
            "invalid_fields": []})
        self.assertEqual(rows["zone.synthetic_office"], {
            "entity_id": "zone.synthetic_office", "zone_id": STORED_ID, "source": "storage",
            "name": "Synthetic synthetic_office", "icon": "mdi:map-marker",
            "radius": 150.5, "passive": False, "editable": True, "latitude": LATITUDE_NEEDLE,
            "longitude": LONGITUDE_NEEDLE, "person_count": 2, "person_ids": [PERSON_NEEDLE, "person.synthetic_b"],
            "person_ids_truncated": False, "device_tracker_count": 1, "device_tracker_ids": [TRACKER_NEEDLE],
            "device_tracker_ids_truncated": False,
            "personal_data": ["device_tracker_ids", "latitude", "longitude", "person_ids"],
            "invalid_fields": []})
        self.assertEqual(rows["zone.synthetic_yaml"]["source"], "not_stored")
        self.assertEqual((rows["zone.synthetic_yaml"]["passive"], rows["zone.synthetic_yaml"]["editable"]),
                         (True, False))
        for row in rows.values():
            self.assertEqual(set(row), ZONE_KEYS)
        self.assertEqual([source["source"] for source in reply["sources"]], ["states", "entity_registry"])

    async def test_coordinates_and_occupant_ids_are_returned_unrounded_and_marked_personal(self):
        # HAMCP-599 (sheet B1, "your data to your own AI clients"): the
        # coordinates leave exactly as Core holds them; ``personal_data``
        # names every personal field the row returns.
        reply = await self.run_list()
        rows = self.rows(reply)
        office = rows["zone.synthetic_office"]
        self.assertEqual((office["latitude"], office["longitude"]), (LATITUDE_NEEDLE, LONGITUDE_NEEDLE))
        self.assertEqual(office["personal_data"], ["device_tracker_ids", "latitude", "longitude", "person_ids"])
        self.assertEqual(rows["zone.synthetic_yaml"]["personal_data"], ["latitude", "longitude"])
        rendered = json.dumps(reply)
        self.assertIn(repr(LATITUDE_NEEDLE), rendered)
        self.assertIn(repr(LONGITUDE_NEEDLE), rendered)

    async def test_a_zone_with_no_personal_value_returns_an_empty_marker(self):
        self.values[STATES] = [zone("synthetic_bare", latitude=None, longitude=None, persons=None,
                                    device_trackers=None)]
        [row] = (await self.run_list())["zones"]
        self.assertEqual(row["personal_data"], [])
        self.assertEqual((row["latitude"], row["longitude"], row["person_ids"], row["device_tracker_ids"]),
                         (None, None, None, None))
        self.assertEqual(row["invalid_fields"], [])

    async def test_the_state_never_reaches_the_reply(self):
        # The state (the person count as text) is never read; the id lists
        # and coordinates are the only personal fields, and the raw attribute
        # names do not appear as keys.
        reply = await self.run_list()
        for row in reply["zones"]:
            self.assertEqual(set(row), ZONE_KEYS)
        rendered = json.dumps(reply)
        for needle in ('"persons"', '"device_trackers"', "name_withheld", '"state"'):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, rendered)

    async def test_home_returns_its_name_location_and_occupants(self):
        # Q-F ("QF 2"): zone.home's name is returned like every other zone's;
        # HAMCP-599 returns its location and occupant ids too.
        self.values[STATES] = [zone("home", HOME_NAME, persons=[PERSON_NEEDLE, "person.synthetic_b"],
                                    device_trackers=[TRACKER_NEEDLE])]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual((row["entity_id"], row["name"], row["person_count"], row["device_tracker_count"]),
                         ("zone.home", HOME_NAME, 2, 1))
        self.assertNotIn("name_withheld", row)
        self.assertEqual(set(row), ZONE_KEYS)
        self.assertEqual((row["latitude"], row["longitude"]), (LATITUDE_NEEDLE, LONGITUDE_NEEDLE))
        self.assertEqual((row["person_ids"], row["device_tracker_ids"]),
                         ([PERSON_NEEDLE, "person.synthetic_b"], [TRACKER_NEEDLE]))

    async def test_occupant_lists_are_capped_like_group_members_with_the_full_count(self):
        persons = [f"person.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 5)]
        trackers = [f"device_tracker.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS)]
        self.values[STATES] = [zone("synthetic_office", persons=persons, device_trackers=trackers)]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual(row["person_ids"], persons[: contracts.MAX_MEMBERS])
        self.assertEqual((row["person_count"], row["person_ids_truncated"]), (len(persons), True))
        self.assertEqual(row["device_tracker_ids"], trackers)
        self.assertEqual((row["device_tracker_count"], row["device_tracker_ids_truncated"]),
                         (contracts.MAX_MEMBERS, False))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["member_list_truncated"]))
        self.assertEqual(row["invalid_fields"], [])

    async def test_a_tracker_list_over_the_cap_alone_is_partial_with_the_reason(self):
        trackers = [f"device_tracker.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.values[STATES] = [zone("synthetic_office", device_trackers=trackers)]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual((row["device_tracker_ids_truncated"], row["person_ids_truncated"]), (True, False))
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])

    async def test_a_zone_member_id_is_sanitized_like_any_returned_text(self):
        self.values[STATES] = [zone("synthetic_office", persons=[f"person.{SECRET}"])]
        reply = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_truncation_reason_is_kept_for_the_rows_the_page_returns_only(self):
        persons = [f"person.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.values[STATES] = [zone("synthetic_a", persons=persons), zone("synthetic_b")]
        first = await self.run_list(limit=1)
        self.assertEqual(first["partial_reasons"], ["member_list_truncated"])
        second = await self.run_list(limit=1, cursor=first["next_cursor"])
        self.assertEqual((second["partial_reasons"], second["completeness"]), ([], "complete"))

    async def test_absent_attributes_are_null_not_drift(self):
        row = state("zone.synthetic_bare", "0")
        self.values[STATES] = [row]
        [projected] = (await self.run_list())["zones"]
        self.assertEqual({key: projected[key] for key in ZONE_KEYS - {"entity_id", "zone_id", "source",
                                                                       "invalid_fields"}},
                         {"name": None, "icon": None, "radius": None, "passive": None, "editable": None,
                          **ZONE_ABSENT})
        self.assertEqual(projected["invalid_fields"], [])

    async def test_drifted_attributes_are_withheld_and_named(self):
        self.values[STATES] = [zone("synthetic_office", radius="100", passive="no", editable=1,
                                    persons=PERSON_NEEDLE, device_trackers=[TRACKER_NEEDLE, 7],
                                    friendly_name=7, icon=["mdi:x"], latitude="12.5", longitude=[1])]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual(row["invalid_fields"], ["device_tracker_count", "editable", "icon", "latitude",
                                                 "longitude", "name", "passive", "person_count", "radius"])
        self.assertEqual({key: row[key] for key in ZONE_KEYS - {"entity_id", "zone_id", "source",
                                                                 "invalid_fields"}},
                         {"name": None, "icon": None, "radius": None, "passive": None, "editable": None,
                          **ZONE_ABSENT})
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
        self.assertNotIn(PERSON_NEEDLE, json.dumps(reply))
        self.assertNotIn(TRACKER_NEEDLE, json.dumps(reply))

    async def test_a_coordinate_that_is_not_a_finite_in_range_number_is_withheld_and_named(self):
        for latitude, longitude, names in (
                (True, False, ["latitude", "longitude"]),
                (90.0001, 180.0001, ["latitude", "longitude"]),
                (-91, -181, ["latitude", "longitude"]),
                (float("nan"), float("inf"), ["latitude", "longitude"]),
                (90, -180, []),
                (0, 0, []),
                (-90.0, 180.0, [])):
            with self.subTest(latitude=latitude, longitude=longitude):
                self.values[STATES] = [zone("synthetic_office", latitude=latitude, longitude=longitude)]
                [row] = (await self.run_list())["zones"]
                self.assertEqual(row["invalid_fields"], names)
                self.assertEqual((row["latitude"], row["longitude"]) == (None, None), bool(names))
                if not names:
                    self.assertEqual((row["latitude"], row["longitude"]), (latitude, longitude))

    async def test_a_boolean_radius_is_drift(self):
        self.values[STATES] = [zone("synthetic_office", radius=True)]
        [row] = (await self.run_list())["zones"]
        self.assertEqual((row["radius"], row["invalid_fields"]), (None, ["radius"]))

    async def test_attributes_that_are_not_a_mapping_are_drift(self):
        self.values[STATES] = [{**zone("synthetic_office"), "attributes": ["synthetic"]}]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual(row["invalid_fields"], ["attributes"])
        self.assertEqual((row["name"], row["radius"], row["source"]), (None, None, "storage"))

    async def test_a_malformed_home_name_is_drift(self):
        self.values[STATES] = [zone("home", friendly_name=7)]
        reply = await self.run_list()
        [row] = reply["zones"]
        self.assertEqual((row["name"], row["invalid_fields"]), (None, ["name"]))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))

    async def test_only_zone_rows_are_listed(self):
        self.values[STATES].append(state("zonex.synthetic", "0"))
        self.values[STATES].append(state("person.synthetic_zone", "home"))
        reply = await self.run_list()
        self.assertEqual(reply["total"], 3)


class ZoneSourceTests(ZoneBase):
    async def test_an_unreadable_registry_is_partial_and_leaves_every_source_unknown(self):
        self.values[REGISTRY] = RuntimeError("synthetic")
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["entity_registry_unavailable"]))
        for row in reply["zones"]:
            with self.subTest(row["entity_id"]):
                self.assertEqual((row["source"], row["zone_id"], row["invalid_fields"]), (None, None, []))
        self.assertEqual([(source["source"], source["status"]) for source in reply["sources"]],
                         [("states", "complete"), ("entity_registry", "unavailable")])

    async def test_a_registry_that_dropped_rows_cannot_say_a_zone_is_not_stored(self):
        self.values[REGISTRY].append({"platform": "zone"})
        reply = await self.run_list()
        rows = self.rows(reply)
        self.assertEqual(rows["zone.synthetic_office"]["source"], "storage")
        self.assertEqual((rows["zone.home"]["source"], rows["zone.synthetic_yaml"]["source"]), (None, None))
        self.assertEqual(reply["partial_reasons"], ["malformed_rows"])

    async def test_another_platform_is_not_stored(self):
        self.values[REGISTRY][0]["platform"] = "synthetic_vendor"
        row = self.rows(await self.run_list())["zone.synthetic_office"]
        self.assertEqual((row["source"], row["zone_id"], row["invalid_fields"]), ("not_stored", None, []))

    async def test_a_drifted_platform_or_stored_id_is_named(self):
        for change, field in (({"platform": 7}, "source"), ({"unique_id": 7}, "zone_id"),
                              ({"unique_id": None}, "zone_id")):
            with self.subTest(change=change):
                self.values[REGISTRY][0] = {**registry_row("zone.synthetic_office", "zone", unique_id=STORED_ID),
                                            **change}
                reply = await self.run_list()
                row = self.rows(reply)["zone.synthetic_office"]
                self.assertEqual((row["source"], row["zone_id"], row["invalid_fields"]), (None, None, [field]))
                self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_registry_drift_elsewhere_never_marks_a_zone(self):
        self.values[REGISTRY][1]["platform"] = 7
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_an_unavailable_state_list_refuses_before_the_registry_read(self):
        self.values[STATES] = RuntimeError("synthetic")
        await self.refused("sources_unavailable")
        self.assertEqual(self.dispatched(), [STATES])

    async def test_only_the_two_reads_are_dispatched_in_order(self):
        await self.run_list()
        self.assertEqual(self.dispatched(), [STATES, REGISTRY])

    async def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        self.assertEqual(ZONES.reads, ("states", "entity_registry"))
        self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[ZONES.name]), set(ZONES.requirements))
        self.assertEqual(set(ZONES.requirements), {core.READS[name].requirement for name in ZONES.reads})


class ZoneAuthorityTests(ZoneBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in ZONES.requirements:
            with self.subTest(requirement):
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_during_either_read_is_refused(self):
        for path, sent in ((STATES, [STATES]), (REGISTRY, [STATES, REGISTRY])):
            with self.subTest(path):
                self.calls.clear()

                def bump(sent_path, path=path):
                    if sent_path == path:
                        self.core.generation += 1
                self.rest.hook = self.socket.hook = bump
                await self.refused("authority_unavailable")
                self.assertEqual(self.dispatched(), sent)


class ZoneSanitizationTests(ZoneBase):
    async def test_a_known_secret_in_a_name_is_redacted(self):
        self.values[STATES] = [zone("synthetic_office", f"Synthetic {SECRET}")]
        reply = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_secret_in_an_entity_id_never_reaches_the_reply(self):
        self.values[STATES] = [zone(ID_SECRET)]
        reply = await self.run_list()
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertEqual(reply["total"], 1)


class ZonePagingTests(ZoneBase):
    def setUp(self):
        super().setUp()
        self.values[STATES] = [zone(f"synthetic_{index:02d}") for index in range(25)]

    async def test_cursor_walk_returns_every_zone_once(self):
        ids, cursor, pages = [], "", 0
        while True:
            reply = await self.run_list(limit=10, cursor=cursor)
            pages += 1
            ids += [row["entity_id"] for row in reply["zones"]]
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual((pages, ids), (3, [f"zone.synthetic_{index:02d}" for index in range(25)]))

    async def test_a_changed_zone_set_refuses_the_cursor(self):
        first = await self.run_list(limit=10)
        self.values[STATES].append(zone("synthetic_new"))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_a_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec("list_scenes")
        cursor = other.encode({"v": paging.CURSOR_VERSION, "q": other.fingerprint({}), "o": 10, "s": "x"})
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_small_budget_pages_by_size(self):
        reply = await self.run_list(limit=25, budget=2_500)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 2_500)


class TodoWebSocket(SyntheticWebSocket):
    """``todo/item/list`` answers per ``entity_id``; an unknown entity is an
    error reply, as in Core."""

    async def command(self, payload):
        if payload.get("type") != TODO_ITEMS:
            return await super().command(payload)
        self.calls.append(("command", dict(payload)))
        if self.hook:
            self.hook(payload["type"])
        value = self.values[TODO_ITEMS].get(payload["entity_id"], RuntimeError("synthetic not_found"))
        if isinstance(value, BaseException):
            raise value
        return json.loads(json.dumps(value))


class TodoBase(Base):
    def setUp(self):
        super().setUp()
        self.socket = TodoWebSocket(self.values, self.calls)
        self.values[STATES] = [
            state("todo.synthetic_groceries", "2", friendly_name="Synthetic groceries", supported_features=15),
            state("todo.synthetic_chores", "1", friendly_name="Synthetic chores", icon="mdi:broom",
                  supported_features=7),
            state("light.synthetic_lamp", "on", friendly_name="Synthetic lamp"),
        ]
        self.values[TODO_ITEMS] = {
            "todo.synthetic_groceries": {"items": [
                item(description=DESCRIPTION_NEEDLE, due=DUE_NEEDLE), item(), item("completed")]},
            "todo.synthetic_chores": {"items": [item(), item("completed"), item("completed"),
                                                {"uid": "synthetic-uid", "summary": SUMMARY_NEEDLE}]},
        }
        self.codec = CursorCodec(TODO.name)

    async def run_list(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, TODO)
        return await service.list_todo_lists(request, session_factory=self.factory,
                                             known_secrets=(SECRET, ID_SECRET), codec=self.codec, budget=budget)

    async def refused(self, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(**arguments)
        self.assertRefused(reason, error)

    def rows(self, reply):
        return {row["entity_id"]: row for row in reply["todo_lists"]}

    def todo_reads(self):
        return [call[1]["entity_id"] for call in self.calls if call[0] == "command"
                and call[1]["type"] == TODO_ITEMS]


class TodoProjectionTests(TodoBase):
    async def test_every_list_is_projected_with_its_counts_and_items(self):
        reply = await self.run_list()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("todo-list-v1", "complete", []))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"]), (2, 2, False))
        rows = self.rows(reply)
        self.assertEqual(list(rows), ["todo.synthetic_chores", "todo.synthetic_groceries"])
        self.assertEqual(rows["todo.synthetic_chores"], {
            "entity_id": "todo.synthetic_chores", "name": "Synthetic chores", "icon": "mdi:broom",
            "supported_features": 7, "state": 1, "state_reason": None, "item_counts": counts(4, 1, 2, 1),
            "items": [entry(), entry(status="completed"), entry(status="completed"), entry(status=None)],
            "items_truncated": False, "invalid_fields": []})
        self.assertEqual(rows["todo.synthetic_groceries"]["item_counts"], counts(3, 2, 1))
        self.assertEqual(rows["todo.synthetic_groceries"]["items"], [
            entry(due=DUE_NEEDLE, description=DESCRIPTION_NEEDLE), entry(), entry(status="completed")])
        for row in rows.values():
            self.assertEqual(set(row), TODO_KEYS)
            self.assertEqual(tuple(row["item_counts"]), COUNT_KEYS)
            for kept in row["items"]:
                self.assertEqual(tuple(kept), ("summary", "status", "due", "description", "uid", "completed"))
        self.assertEqual([(source["source"], source["status"]) for source in reply["sources"]],
                         [("states", "complete"), ("todo_items", "complete")])

    async def test_item_text_uid_and_list_state_are_returned_but_no_other_state_text(self):
        # HAMCP-679 (release 2.17.0 B3) supersedes "uid and list state are not
        # returned"; another entity's state text still never is.
        rendered = json.dumps(await self.run_list())
        for needle in (SUMMARY_NEEDLE, DESCRIPTION_NEEDLE, DUE_NEEDLE, "synthetic-uid", '"state": 2'):
            with self.subTest(needle=needle):
                self.assertIn(needle, rendered)
        self.assertNotIn(STATE_NEEDLE, rendered)

    async def test_items_keep_core_order_and_the_cap_counts_the_rest(self):
        kept = contracts_todo_kept()
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item("completed" if index % 2 else "needs_action", summary=f"synthetic item {index}")
            for index in range(kept + 3)]}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertEqual([kept_item["summary"] for kept_item in row["items"]],
                         [f"synthetic item {index}" for index in range(kept)])
        self.assertEqual((row["item_counts"]["total"], row["items_truncated"]), (kept + 3, True))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["todo_items_truncated"]))
        self.assertNotIn(f"synthetic item {kept}", json.dumps(reply))
        self.assertFalse(self.rows(reply)["todo.synthetic_groceries"]["items_truncated"])

    async def test_exactly_the_cap_is_not_truncated(self):
        kept = contracts_todo_kept()
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item()] * kept}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertEqual((len(row["items"]), row["items_truncated"], reply["partial_reasons"]),
                         (kept, False, []))

    async def test_the_truncation_reason_counts_only_for_a_returned_list(self):
        kept = contracts_todo_kept()
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item()] * (kept + 1)}
        reply = await self.run_list(limit=1)
        self.assertEqual([row["entity_id"] for row in reply["todo_lists"]], ["todo.synthetic_chores"])
        self.assertEqual(reply["partial_reasons"], ["todo_items_truncated"])
        second = await self.run_list(limit=1, cursor=reply["next_cursor"])
        self.assertEqual(second["partial_reasons"], [])

    async def test_a_wrong_kind_item_text_is_withheld_and_named(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(), item(summary=7), item(due=["2026-12-24"], description={"synthetic": 1}),
            item(due=None, description=None)]}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertEqual(row["items"], [entry(), entry(summary=None), entry(), entry()])
        self.assertEqual(row["invalid_fields"], ["items[1].summary", "items[2].description", "items[2].due"])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
        self.assertEqual(row["item_counts"], counts(4, 4))

    async def test_a_drifted_item_beyond_the_cap_is_not_named(self):
        kept = contracts_todo_kept()
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item()] * kept + [item(summary=7)]}
        row = self.rows(await self.run_list())["todo.synthetic_chores"]
        self.assertEqual(row["invalid_fields"], [])

    async def test_a_secret_in_item_text_is_redacted(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(summary=f"call {SECRET} today", description=f"code {SECRET}")]}
        reply = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)

    async def test_long_item_text_is_shortened(self):
        long_text = "synthetic " * 300
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item(summary=long_text,
                                                                           description=long_text)]}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertLessEqual(len(row["items"][0]["summary"]), contracts.MAX_TEXT + 64)
        self.assertIn("truncated_text", reply["partial_reasons"])

    async def test_each_list_is_read_once_in_page_order(self):
        await self.run_list()
        self.assertEqual(self.dispatched(), [STATES, TODO_ITEMS, TODO_ITEMS])
        self.assertEqual(self.todo_reads(), ["todo.synthetic_chores", "todo.synthetic_groceries"])
        for call in self.calls[1:]:
            self.assertEqual(set(call[1]), {"type", "entity_id"})

    async def test_an_empty_list_set_sends_no_item_read(self):
        self.values[STATES] = [state("light.synthetic_lamp", "on")]
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["completeness"]), (0, "complete"))
        self.assertEqual(self.dispatched(), [STATES])
        self.assertEqual([source["source"] for source in reply["sources"]], ["states"])

    def test_the_cap_is_fifteen_items(self):
        # Up to 15 items; fewer when their JSON size passes TODO_ITEMS_MAX_BYTES (TodoByteBoundTests).
        self.assertEqual(core_reads.TODO_ITEMS_KEPT, 15)

    async def test_an_empty_list_counts_zero(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": []}
        row = self.rows(await self.run_list())["todo.synthetic_chores"]
        self.assertEqual(row["item_counts"], counts())

    async def test_an_unrecognized_status_is_counted_and_named(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"]["items"] += [item("synthetic_status"), item(7),
                                                                      "synthetic"]
        reply = await self.run_list()
        self.assertEqual(self.rows(reply)["todo.synthetic_chores"]["item_counts"], counts(7, 1, 2, 1, 3))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial", ["unrecognized_item_status"]))

    async def test_an_extra_reply_key_is_drift(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"]["synthetic"] = ATTRIBUTE_NEEDLE
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertEqual((row["item_counts"], row["invalid_fields"]), (counts(4, 1, 2, 1), []))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])
        self.assertNotIn(ATTRIBUTE_NEEDLE, json.dumps(reply))

    async def test_drifted_attributes_are_withheld_and_named(self):
        self.values[STATES][0]["attributes"].update(friendly_name=7, supported_features="15")
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_groceries"]
        self.assertEqual((row["name"], row["supported_features"], row["invalid_fields"]),
                         (None, None, ["name", "supported_features"]))
        self.assertEqual(row["item_counts"], counts(3, 2, 1))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_attributes_that_are_not_a_mapping_are_drift(self):
        self.values[STATES][0]["attributes"] = "synthetic"
        row = self.rows(await self.run_list())["todo.synthetic_groceries"]
        self.assertEqual((row["name"], row["invalid_fields"], row["item_counts"]),
                         (None, ["attributes"], counts(3, 2, 1)))


MAXIMAL_TEXT = {"ascii": "x", "cjk": "\u4efb", "supplementary": "\U0001f600"}


class TodoByteBoundTests(TodoBase):
    """HAMCP-599 (Codex #641 r2 R641-02): JSON escapes non-ASCII text (a CJK
    character is 6 bytes, a supplementary one 12), so the item cap alone let 15
    maximal items push a list row past the reply limit and the whole list was
    omitted. The kept items are also bounded by their JSON size."""

    def maximal(self, character, entity_id="todo.synthetic_chores", count=None):
        text = character * contracts.MAX_TEXT
        self.values[TODO_ITEMS][entity_id] = {"items": [
            item(summary=text, due="2026-12-24", description=text)] * (count or contracts_todo_kept())}

    def test_the_bound_is_measured_as_the_sanitizer_returns_text(self):
        self.assertEqual(core_reads._TODO_TEXT_CHARS, contracts.MAX_TEXT)
        self.assertEqual(core_reads._TODO_TRUNCATION_SUFFIX, sanitization.TRUNCATION_SUFFIX)

    def test_the_hand_counted_size_equals_json_dumps(self):
        texts = ["", "x", 'say "hi"\\', "\n\r\t\b\f\x00\x1f\x7f", "caf\u00e9", "\u4efb" * 3, "\U0001f600" * 3,
                 "\ud800", "mixed \u4efb \U0001f600 \"\\ end"]
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(core_reads._json_text_bytes(text), len(json.dumps(text)))
        for fields in ({"summary": "a", "status": None, "due": "2026-12-24", "description": "\u4efb\U0001f600"},
                       {"summary": None, "status": "completed", "due": None, "description": None},
                       {"summary": "x" * 5_000, "status": "needs_action", "due": "\u4efb" * 5_000,
                        "description": "\U0001f600" * 2_000}):
            with self.subTest(fields=list(fields)):
                shown = {key: (value[:contracts.MAX_TEXT] + sanitization.TRUNCATION_SUFFIX
                               if type(value) is str and len(value) > contracts.MAX_TEXT else value)
                         for key, value in fields.items()}
                self.assertEqual(core_reads._todo_entry_bytes(fields),
                                 len(json.dumps(shown, separators=(",", ":"))) + 1)

    def test_the_bound_leaves_a_list_row_room_in_the_default_reply(self):
        self.assertLessEqual(core_reads.TODO_ITEMS_MAX_BYTES + 5_000, BUDGET)

    async def test_maximal_text_keeps_the_list_and_its_counts_whatever_the_characters(self):
        for label, character in MAXIMAL_TEXT.items():
            for limit in (1, 20):
                with self.subTest(text=label, limit=limit):
                    self.maximal(character)
                    reply = await self.run_list(limit=limit)
                    row = self.rows(reply)["todo.synthetic_chores"]
                    self.assertNotIn("todo.synthetic_chores", reply.get("omitted_ids", []))
                    self.assertEqual(reply.get("omitted_oversized", 0), 0)
                    self.assertEqual(row["item_counts"], counts(15, 15))
                    kept = row["items"]
                    self.assertTrue(row["items_truncated"])
                    self.assertLess(len(kept), contracts_todo_kept())
                    self.assertLessEqual(len(json.dumps(kept, separators=(",", ":"))),
                                         core_reads.TODO_ITEMS_MAX_BYTES)
                    self.assertIn("todo_items_truncated", reply["partial_reasons"])
                    self.assertEqual(reply["completeness"], "partial")
                    self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), BUDGET)

    async def test_the_items_kept_are_the_first_ones_in_core_order(self):
        for label, character in MAXIMAL_TEXT.items():
            with self.subTest(text=label):
                text = character * contracts.MAX_TEXT
                self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
                    item(summary=f"{index:02d}{text}") for index in range(contracts_todo_kept())]}
                kept = self.rows(await self.run_list(limit=1))["todo.synthetic_chores"]["items"]
                self.assertGreaterEqual(len(kept), 1)
                self.assertEqual([entry["summary"][:2] for entry in kept],
                                 [f"{index:02d}" for index in range(len(kept))])

    async def test_a_page_of_maximal_lists_pages_without_omitting_a_list(self):
        for label, character in MAXIMAL_TEXT.items():
            with self.subTest(text=label):
                self.values[STATES] = [state(f"todo.synthetic_{index:02d}", "15") for index in range(4)]
                self.values[TODO_ITEMS] = {}
                for row in self.values[STATES]:
                    self.maximal(character, row["entity_id"])
                seen, cursor = [], None
                for _page in range(10):
                    arguments = {"limit": 4} | ({"cursor": cursor} if cursor else {})
                    reply = await self.run_list(**arguments)
                    self.assertEqual(reply.get("omitted_ids", []), [])
                    self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), BUDGET)
                    for row in reply["todo_lists"]:
                        self.assertEqual(row["item_counts"], counts(15, 15))
                        self.assertGreaterEqual(len(row["items"]), 1)
                        seen.append(row["entity_id"])
                    if not reply["has_more"]:
                        break
                    self.assertEqual(reply["page_limit_reason"], "response_size_limit")
                    cursor = reply["next_cursor"]
                self.assertEqual(seen, [f"todo.synthetic_{index:02d}" for index in range(4)])

    async def test_a_list_that_fits_is_not_truncated(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(summary="x" * 200, description="y" * 200)] * contracts_todo_kept()}
        row = self.rows(await self.run_list())["todo.synthetic_chores"]
        self.assertEqual((len(row["items"]), row["items_truncated"]), (contracts_todo_kept(), False))

    async def test_an_item_that_alone_passes_the_bound_drops_every_item_and_says_so(self):
        text = "\U0001f600" * contracts.MAX_TEXT
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(summary=text, due=text, description=text)] * 3}
        reply = await self.run_list()
        row = self.rows(reply)["todo.synthetic_chores"]
        self.assertEqual((row["items"], row["items_truncated"], row["item_counts"]["total"]), ([], True, 3))
        self.assertIn("todo_items_truncated", reply["partial_reasons"])

    async def test_text_past_the_sanitizer_length_is_measured_as_the_sanitizer_returns_it(self):
        # 100 000 raw characters are returned as 1024 plus the suffix, so they cost what a maximal field costs.
        text = "x" * 100_000
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item(summary=text)] * 2}
        row = self.rows(await self.run_list())["todo.synthetic_chores"]
        self.assertEqual((len(row["items"]), row["items_truncated"]), (2, False))

    async def test_redacted_item_text_still_fits_the_reply_limit(self):
        text = (f"{SECRET} " * 200)[:contracts.MAX_TEXT]
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [
            item(summary=text, description=text)] * contracts_todo_kept()}
        reply = await self.run_list(limit=1)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply.get("omitted_ids", []), [])
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), BUDGET)



class TodoSourceTests(TodoBase):
    async def test_one_failed_list_is_null_and_partial(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = RuntimeError("synthetic")
        reply = await self.run_list()
        rows = self.rows(reply)
        self.assertIsNone(rows["todo.synthetic_chores"]["item_counts"])
        self.assertEqual(rows["todo.synthetic_groceries"]["item_counts"], counts(3, 2, 1))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["item_counts_unavailable"]))
        [todo_source] = [source for source in reply["sources"] if source["source"] == "todo_items"]
        self.assertEqual((todo_source["status"], todo_source["partial"]), ("partial", ["item_failures"]))
        self.assertEqual((rows["todo.synthetic_chores"]["items"], rows["todo.synthetic_chores"]["items_truncated"]),
                         (None, False))

    async def test_every_list_failing_is_null_and_partial(self):
        for name in self.values[TODO_ITEMS]:
            self.values[TODO_ITEMS][name] = RuntimeError("synthetic")
        reply = await self.run_list()
        self.assertEqual([row["item_counts"] for row in reply["todo_lists"]], [None, None])
        self.assertEqual([row["items"] for row in reply["todo_lists"]], [None, None])
        self.assertEqual(reply["partial_reasons"], ["item_counts_unavailable"])
        [todo_source] = [source for source in reply["sources"] if source["source"] == "todo_items"]
        self.assertEqual(todo_source["status"], "unavailable")

    async def test_an_unreadable_reply_is_unavailable_for_that_list(self):
        for raw in (None, [], {"items": None}, {"items": {}}, {"synthetic": []}, "items"):
            with self.subTest(raw=raw):
                self.values[TODO_ITEMS]["todo.synthetic_chores"] = raw
                reply = await self.run_list()
                self.assertIsNone(self.rows(reply)["todo.synthetic_chores"]["item_counts"])
                self.assertEqual(reply["partial_reasons"], ["item_counts_unavailable"])

    async def test_an_oversized_list_is_unavailable_for_that_list(self):
        self.values[TODO_ITEMS]["todo.synthetic_chores"] = {"items": [item()] * (core.MAX_ITEMS + 1)}
        reply = await self.run_list()
        self.assertIsNone(self.rows(reply)["todo.synthetic_chores"]["item_counts"])
        self.assertEqual(reply["partial_reasons"], ["item_counts_unavailable"])

    async def test_an_unavailable_state_list_refuses_before_any_item_read(self):
        self.values[STATES] = RuntimeError("synthetic")
        await self.refused("sources_unavailable")
        self.assertEqual(self.dispatched(), [STATES])

    async def test_a_secret_shaped_list_id_is_read_by_its_core_id(self):
        entity_id = f"todo.{ID_SECRET}"
        self.values[STATES].append(state(entity_id, "0", friendly_name="Synthetic secret"))
        self.values[TODO_ITEMS][entity_id] = {"items": [item("completed")]}
        reply = await self.run_list()
        self.assertIn(entity_id, self.todo_reads())
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertIn(counts(1, 0, 1), [row["item_counts"] for row in reply["todo_lists"]])

    async def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        self.assertEqual(TODO.reads, ("states", "todo_items"))
        self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[TODO.name]), set(TODO.requirements))
        self.assertEqual(set(TODO.requirements), {core.READS[name].requirement for name in TODO.reads})


class TodoAuthorityTests(TodoBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in TODO.requirements:
            with self.subTest(requirement):
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_during_an_item_read_stops_the_reads(self):
        def bump(sent):
            if sent == TODO_ITEMS:
                self.core.generation += 1
        self.socket.hook = bump
        await self.refused("authority_unavailable")
        self.assertEqual(self.dispatched(), [STATES, TODO_ITEMS])


class TodoPagingTests(TodoBase):
    def setUp(self):
        super().setUp()
        self.values[STATES] = [state(f"todo.synthetic_{index:02d}", "1") for index in range(25)]
        self.values[TODO_ITEMS] = {f"todo.synthetic_{index:02d}": {"items": [item()] * index}
                                   for index in range(25)}

    async def test_only_the_pages_lists_are_read(self):
        first = await self.run_list(limit=10)
        self.assertEqual(self.todo_reads(), [f"todo.synthetic_{index:02d}" for index in range(10)])
        self.calls.clear()
        second = await self.run_list(limit=10, cursor=first["next_cursor"])
        self.assertEqual(self.todo_reads(), [f"todo.synthetic_{index:02d}" for index in range(10, 20)])
        self.assertEqual([row["item_counts"]["total"] for row in second["todo_lists"]], list(range(10, 20)))

    async def test_a_changed_list_set_refuses_the_cursor_before_any_item_read(self):
        first = await self.run_list(limit=10)
        self.calls.clear()
        self.values[STATES].append(state("todo.synthetic_new", "0"))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(limit=10, cursor=first["next_cursor"])
        self.assertEqual(error.exception.details["reason"], "list_continuity_broken")
        self.assertEqual(self.dispatched(), [STATES])

    async def test_a_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec("list_zones")
        cursor = other.encode({"v": paging.CURSOR_VERSION, "q": other.fingerprint({}), "o": 10, "s": "x"})
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_the_largest_page_reads_at_most_the_session_bound(self):
        self.values[STATES] = [state(f"todo.synthetic_{index:03d}", "0") for index in range(contracts.MAX_LIMIT + 5)]
        self.values[TODO_ITEMS] = {row["entity_id"]: {"items": []} for row in self.values[STATES]}
        await self.run_list(limit=contracts.MAX_LIMIT)
        self.assertEqual(self.todo_reads(), [f"todo.synthetic_{index:03d}" for index in range(contracts.MAX_LIMIT)])
        self.assertLessEqual(contracts.MAX_LIMIT, core.TODO_LISTS_PER_READ)

    async def test_small_budget_pages_by_size(self):
        reply = await self.run_list(limit=25, budget=2_500)
        self.assertTrue(reply["has_more"])
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 2_500)


class ArgumentTests(unittest.TestCase):
    def test_accepted_and_refused(self):
        for contract in (ZONES, TODO):
            with self.subTest(contract.name):
                request = contracts.validate_list_arguments({}, contract)
                self.assertEqual((request.limit, request.cursor), (contracts.DEFAULT_LIMIT, ""))
                for arguments in ({"entity_id": "zone.home"}, {"limit": 0}, {"limit": contracts.MAX_LIMIT + 1},
                                  {"limit": True}, {"synthetic": 1}):
                    with self.subTest(arguments=arguments), self.assertRaises(GovernanceError):
                        contracts.validate_list_arguments(arguments, contract)
                self.assertEqual(contract.filters, ())
                self.assertTrue(contract.paged)


class ToolTests(Base):
    def setUp(self):
        super().setUp()
        self.socket = TodoWebSocket(self.values, self.calls)
        self.values[STATES] = [zone("synthetic_a"), zone("synthetic_b"),
                               state("todo.synthetic_a", "1"), state("todo.synthetic_b", "0")]
        self.values[REGISTRY] = []
        self.values[TODO_ITEMS] = {"todo.synthetic_a": {"items": [item()]}, "todo.synthetic_b": {"items": []}}

    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def zones(self, **arguments):
        return json.loads(await tool_module.registered_zones_tool().run(arguments))

    async def todo(self, **arguments):
        return json.loads(await tool_module.registered_todo_lists_tool().run(arguments))

    async def test_success_envelopes(self):
        for response in (await self.zones(), await self.todo()):
            self.assertEqual({key: response["metadata"][key] for key in
                              ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                             {"provider": "engineering", "data_providers": ["direct_ha_api"],
                              "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
            self.assertEqual((response["warnings"], response["data"]["total"]), ([], 2))

    async def test_partial_results_warn(self):
        self.values[REGISTRY] = RuntimeError("synthetic")
        response = await self.zones()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._ZONES_PARTIAL]))
        self.values[TODO_ITEMS]["todo.synthetic_a"] = RuntimeError("synthetic")
        response = await self.todo()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._TODO_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for tool in (tool_module.registered_zones_tool, tool_module.registered_todo_lists_tool):
            for arguments in ({needle: 1}, {"limit": needle}, {"cursor": needle}, {"entity_id": "zone.home"}):
                with self.subTest(tool=tool.__name__, arguments=list(arguments)):
                    rendered = await tool().run(arguments)
                    response = json.loads(rendered)
                    self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value
                                     if "cursor" not in arguments else ErrorCode.INVALID_CURSOR.value)
                    self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_cursors_are_bound_to_their_tool(self):
        for call, codec, key in ((self.zones, tool_module.ZONE_CURSORS, "zones"),
                                 (self.todo, tool_module.TODO_CURSORS, "todo_lists")):
            first = await call(limit=1)
            cursor = first["data"]["next_cursor"]
            self.assertEqual(codec.decode(cursor)["o"], 1)
            for other in (tool_module.LABEL_CURSORS, tool_module.SCENE_CURSORS, tool_module.RESOURCE_CURSORS,
                          tool_module.ZONE_CURSORS, tool_module.TODO_CURSORS):
                if other is codec:
                    continue
                with self.subTest(tool=codec.feature, other=other.feature), self.assertRaises(GovernanceError):
                    other.decode(cursor)
            second = await call(limit=1, cursor=cursor)
            self.assertEqual(second["data"][key][0]["entity_id"].split(".")[1], "synthetic_b")

    async def test_policy_refusal_dispatches_nothing(self):
        for tool, name in ((tool_module.registered_zones_tool, ZONES.name),
                           (tool_module.registered_todo_lists_tool, TODO.name)):
            with self.subTest(name), patch.object(tool_module, "native_list_policy_allows_read",
                                                  return_value=False) as allowed:
                response = json.loads(await tool().run({}))
                allowed.assert_called_once_with(name)
                self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            for response in (await self.zones(), await self.todo()):
                self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])


class RegistrationTests(unittest.TestCase):
    def test_schemas_and_annotations(self):
        zones = tool_module.registered_zones_tool()
        todo = tool_module.registered_todo_lists_tool()
        self.assertEqual((zones.name, todo.name), (ZONES.name, TODO.name))
        for tool in (zones, todo):
            with self.subTest(tool.name):
                self.assertEqual(set(tool.parameters["properties"]), {"limit", "cursor"})
                self.assertNotIn("required", tool.parameters)
                self.assertFalse(tool.parameters["additionalProperties"])
                annotations = tool.annotations
                self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint,
                                  annotations.idempotentHint, annotations.openWorldHint), (True, False, True, False))
                self.assertIn("Read-only", tool.description)
        description = " ".join(zones.description.split())
        self.assertIn("latitude and longitude (unrounded) and the person and device tracker ids", description)
        self.assertIn("personal_data names the ones a zone returns", description)
        self.assertNotIn("never returned", description)
        self.assertIn("up to 15 items (summary, status, due, description", " ".join(todo.description.split()))
        self.assertNotIn("No item's text", todo.description)

    def test_registered_routed_and_cataloged(self):
        for contract, policy_id, requirements in (
                (ZONES, "zone_list_read_v1", (core.BASIC_REST, core.NON_DEVICE_REGISTRY)),
                (TODO, "todo_list_read_v1", (core.BASIC_REST, core.BASIC_WEBSOCKET))):
            name = contract.name
            with self.subTest(name):
                self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
                self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name],
                                 routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
                self.assertIn(name, routing.NATIVE_LIST_TOOLS)
                self.assertTrue(routing.native_list_policy_allows_read(name))
                policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
                self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"],
                                  policy["fallback_policy"]), (policy_id, "read", "none", "none"))
                entry = capabilities.capability_for_tool(name)
                self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"],
                                  entry["direct_write_allowed"], entry["data_providers"], entry["policy"]),
                                 ("read", "read", "none", False, ["direct_ha_api"], policy_id))
                [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
                self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                                 ("none", contract.profile, "engineering"))
                self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[name], requirements)
                self.assertEqual(set(contract.requirements), set(requirements))

    def test_the_disclosed_semantics_change_bumps_the_trust_profile(self):
        # HAMCP-599 (Codex #641 R641-01): the capability text and the profile
        # id change with what the read returns; schema and policy ids do not.
        # Integration review R-INT-01 (D32): the policy scope says the same.
        for contract, profile, schema, policy_id, returned, never, scope_returned, scope_never in (
                (ZONES, "zone-list-read-v2", "zone-list-v1", "zone_list_read_v1",
                 ("latitude and longitude", "person and device tracker ids", "personal_data"),
                 ("without coordinates", "never read out"),
                 ("latitude, longitude and person and device tracker ids returned", "personal_data"),
                 ("no coordinates", "counts only")),
                # HAMCP-679 (J8, D14): v3 when the uid, completed time and
                # list state are returned.
                (TODO, "todo-list-read-v3", "todo-list-v1", "todo_list_read_v1",
                 ("up to 15 items", "summary, status, due date, description, uid and completed"),
                 ("without item text", "no item summary"),
                 ("up to 15 items' summary, status, due date and description",),
                 ("no item text", "counts by status only"))):
            with self.subTest(contract.name):
                self.assertEqual((contract.profile, contract.schema), (profile, schema))
                [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == contract.name]
                self.assertEqual(matrix["trust_profile"], profile)
                self.assertEqual(routing.ANALYTICAL_PROVIDER_POLICIES[contract.name]["policy_id"], policy_id)
                text = matrix["required_semantics"] + " " + matrix["security_justification"]
                for phrase in returned:
                    self.assertIn(phrase, text)
                for phrase in never:
                    self.assertNotIn(phrase, text)
                scope = routing.ANALYTICAL_PROVIDER_POLICIES[contract.name]["scope"]
                for phrase in scope_returned:
                    self.assertIn(phrase, scope)
                for phrase in scope_never:
                    self.assertNotIn(phrase, scope)

    def test_cursor_audit_entries(self):
        for name in (ZONES.name, TODO.name):
            with self.subTest(name):
                self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[name], ("cursor",))
                self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[name], paging.MAX_CURSOR_CHARS)
                self.assertNotIn(name, tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        for name in (ZONES.name, TODO.name):
            allowed = routing.routing_for_tool(name)
            other_capability = next(capability for capability in routing.ProviderCapability
                                    if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
            weakened = {
                "other_capability": {"capability": other_capability},
                "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
                "other_provider": {"preferred_provider": "ha_mcp"},
                "fallback_provider": {"fallback_providers": ("ha_mcp",)},
                "direct_fallback": {"explicit_direct_fallback_allowed": True},
            }
            for label, change in weakened.items():
                decision = dataclasses.replace(allowed, **change)
                with self.subTest(name=name, change=label), patch.object(routing, "routing_for_tool",
                                                                          return_value=decision):
                    self.assertFalse(routing.native_list_policy_allows_read(name))

    def test_the_delegated_twins_stay_routed(self):
        # B1/B8: ha_get_zone and ha_get_todo stay until 2.15.
        for twin in ("ha_get_zone", "ha_get_todo"):
            with self.subTest(twin):
                self.assertIn(twin, upstream_entities.PROJECTIONS)
                self.assertIn(twin, TWIN_ROWS)


class CoreRowTests(unittest.TestCase):
    """Q-A: the ``todo_items`` row is additive and native search never
    issues it."""

    def test_the_new_row(self):
        read = core.READS["todo_items"]
        self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape, read.key),
                         ("websocket", TODO_ITEMS, core.BASIC_WEBSOCKET, False, "todo_items", None))
        self.assertIs(read.argument, core.STRICT_ENTITY_ID)
        self.assertNotIn("todo_items", core.WHOLE_ROWS)
        self.assertNotIn("todo_items", core.ROW_FIELDS)
        self.assertEqual(core.TODO_STATUSES, ("needs_action", "completed"))
        # One page's limit, no more: a wider bound would allow more item
        # reads per call than any page can use.
        self.assertEqual((core.TODO_LISTS_PER_READ, contracts.MAX_LIMIT), (200, 200))

    def test_native_search_and_helper_settings_never_declare_the_new_row(self):
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("synthetic", "todo.synthetic_a"):
                    request = configs.ConfigRequest(query, False, types, 10, 0)
                    reads |= set(configs.reads_for(request)) | set(engine.reads_for(None, request))
        reads |= set(helper_contracts.reads_for(helper_contracts.validate_arguments({})))
        self.assertTrue(reads)
        self.assertNotIn("todo_items", reads)
        package = Path(core.__file__).resolve().parent.parent
        for path in sorted([*(package / "search").glob("*.py"), *(package / "helper_settings").glob("*.py")]):
            if path.name in ("core_contracts.py", "core_reads.py"):
                continue
            with self.subTest(path=path.name):
                self.assertNotIn('"todo_items"', path.read_text(encoding="utf-8"))

    def test_the_payload_is_one_strict_todo_entity(self):
        self.assertEqual(core.todo_items_payload("todo.synthetic_a"),
                         {"type": TODO_ITEMS, "entity_id": "todo.synthetic_a"})
        for entity_id in ("todo", "todo.", "Todo.x", "todo.x y", "light.synthetic", "zone.home", "todox.a",
                          7, None, ["todo.a"]):
            with self.subTest(entity_id=entity_id), self.assertRaises(core.CoreReadError):
                core.todo_items_payload(entity_id)

    def test_counts(self):
        result = core_reads.project_todo_items({"items": [
            item(), item(), item("completed"), item(None), {"uid": "x"}]})
        self.assertEqual((result.status, result.partial), (core.COMPLETE, ()))
        self.assertEqual(dict(result.value), counts(5, 2, 1, 2))

    def test_items_are_kept_in_order_with_the_uid(self):
        result = core_reads.project_todo_items({"items": [
            item(description=DESCRIPTION_NEEDLE, due=DUE_NEEDLE), item("completed", summary="second"),
            {"uid": "synthetic-uid"}]})
        self.assertEqual([(fields, invalid) for fields, invalid in result.entries], [
            (entry(due=DUE_NEEDLE, description=DESCRIPTION_NEEDLE), ()),
            (entry("second", "completed"), ()),
            (entry(None, None), ())])
        self.assertEqual(result.dropped, 0)

    def test_items_past_the_cap_are_counted_not_kept(self):
        kept = core_reads.TODO_ITEMS_KEPT
        result = core_reads.project_todo_items({"items": [item()] * (kept + 4)})
        self.assertEqual((len(result.entries), result.dropped, result.value["total"]), (kept, 4, kept + 4))
        result = core_reads.project_todo_items({"items": [item()] * kept})
        self.assertEqual((len(result.entries), result.dropped), (kept, 0))

    def test_item_text_of_the_wrong_kind_is_withheld_and_named(self):
        result = core_reads.project_todo_items({"items": [
            item(), item(summary=7, due=1.5, description=["x"]), item(status="synthetic")]})
        self.assertEqual(result.entries[1], (entry(None, "needs_action"), (
            "items[1].summary", "items[1].due", "items[1].description")))
        # An unrecognized status is counted and withheld unnamed.
        self.assertEqual(result.entries[2], (entry(status=None), ()))
        self.assertEqual(result.value["unrecognized"], 1)

    def test_a_bad_item_is_an_empty_entry(self):
        for bad in ("needs_action", None, ["x"], 7):
            with self.subTest(bad=bad):
                result = core_reads.project_todo_items({"items": [bad]})
                self.assertEqual(result.entries, ((entry(None, None, uid=None), ()),))
                self.assertEqual(result.value["unrecognized"], 1)

    def test_unrecognized_items_are_drift(self):
        for bad in (item("synthetic"), item(7), item(["needs_action"]), "needs_action", None, ["x"]):
            with self.subTest(bad=bad):
                result = core_reads.project_todo_items({"items": [item(), bad]})
                self.assertEqual((result.status, result.partial), (core.PARTIAL, ("field_drift",)))
                self.assertEqual(dict(result.value), counts(2, 1, 0, 0, 1))

    def test_an_extra_reply_key_is_drift(self):
        result = core_reads.project_todo_items({"items": [item()], "synthetic": ATTRIBUTE_NEEDLE})
        self.assertEqual((result.status, result.partial), (core.PARTIAL, ("field_drift",)))
        self.assertEqual(dict(result.value), counts(1, 1))

    def test_an_unreadable_reply_is_unavailable(self):
        for raw in (None, [], {}, {"items": None}, {"items": {}}, {"items": "x"}, "items", 5):
            with self.subTest(raw=raw):
                result = core_reads.project_todo_items(raw)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))

    def test_an_oversized_reply_is_bounded(self):
        result = core_reads.project_todo_items({"items": [item()] * (core.MAX_ITEMS + 1)})
        self.assertEqual((result.status, result.reason, result.observed, result.value),
                         (core.UNAVAILABLE, "inventory_bound_exceeded", core.MAX_ITEMS + 1, None))
        self.assertEqual(core_reads.project_todo_items({"items": [item()] * core.MAX_ITEMS}).status, core.COMPLETE)


class SessionDeclarationTests(Base):
    """``todo_item_counts`` refuses an undeclared read or a bad entity list
    before anything is sent."""

    def setUp(self):
        super().setUp()
        self.socket = TodoWebSocket(self.values, self.calls)
        self.values[TODO_ITEMS] = {"todo.synthetic_a": {"items": [item()]}, "todo.synthetic_b": {"items": []}}

    async def assertSessionRefuses(self, reads, entity_ids):
        session = self.factory(reads)
        with self.assertRaises(core.CoreReadError) as error:
            await session.todo_item_counts(entity_ids)
        self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])

    async def test_an_undeclared_read_refuses(self):
        await self.assertSessionRefuses(("states",), ["todo.synthetic_a"])

    async def test_bad_entity_lists_refuse(self):
        too_many = [f"todo.synthetic_{index:03d}" for index in range(core.TODO_LISTS_PER_READ + 1)]
        for entity_ids in (too_many, ["todo.synthetic_a", "todo.synthetic_a"], "todo.synthetic_a",
                           {"todo.synthetic_a"}, None, ["light.synthetic"], ["todo.synthetic_a", "todo.X"],
                           ["todo.synthetic_a", 7]):
            with self.subTest(entity_ids=str(entity_ids)[:40]):
                await self.assertSessionRefuses(("states", "todo_items"), entity_ids)

    async def test_the_bound_is_accepted(self):
        entity_ids = [f"todo.synthetic_{index:03d}" for index in range(core.TODO_LISTS_PER_READ)]
        self.values[TODO_ITEMS] = dict.fromkeys(entity_ids, {"items": []})
        session = self.factory(("todo_items",))
        result = await session.todo_item_counts(entity_ids)
        self.assertEqual((result.status, len(result.items)), (core.COMPLETE, core.TODO_LISTS_PER_READ))
        self.assertEqual(len(session.sources), 1)

    async def test_an_empty_list_reads_and_records_nothing(self):
        session = self.factory(("todo_items",))
        result = await session.todo_item_counts(())
        self.assertEqual((result.status, dict(result.items), session.sources, self.calls),
                         (core.COMPLETE, {}, [], []))

    async def test_each_list_keeps_its_own_outcome(self):
        session = self.factory(("todo_items",))
        result = await session.todo_item_counts(["todo.synthetic_a", "todo.synthetic_missing", "todo.synthetic_b"])
        self.assertEqual((result.status, result.partial), (core.PARTIAL, ("item_failures",)))
        self.assertEqual([outcome.status for outcome in result.items.values()],
                         [core.COMPLETE, core.UNAVAILABLE, core.COMPLETE])
        self.assertEqual(dict(result.items["todo.synthetic_a"].value), counts(1, 1))

    async def test_a_drifted_list_makes_the_read_partial(self):
        # The service re-adds drift per row, so the record's own reason is
        # checked here.
        self.values[TODO_ITEMS]["todo.synthetic_a"] = {"items": [item()], "synthetic": ATTRIBUTE_NEEDLE}
        session = self.factory(("todo_items",))
        result = await session.todo_item_counts(["todo.synthetic_a", "todo.synthetic_b"])
        self.assertEqual((result.status, result.partial), (core.PARTIAL, ("field_drift",)))
        self.assertEqual([outcome.status for outcome in result.items.values()], [core.PARTIAL, core.COMPLETE])


class ParityTests(unittest.TestCase):
    """Every key the delegated twins admit maps to a native field, a native
    reply key, or a named exclusion. The twins stay (B1, B8)."""

    ZONE = {
        "entity_id": ("field", "entity_id"), "zone_id": ("field", "zone_id"), "id": ("field", "zone_id"),
        "name": ("field", "name"), "friendly_name": ("field", "name"), "icon": ("field", "icon"),
        "entity_icon": ("field", "icon"), "radius": ("field", "radius"), "passive": ("field", "passive"),
        "editable": ("field", "editable"), "source": ("field", "source"),
        "persons": ("field", "person_count"), "device_trackers": ("field", "device_tracker_count"),
        "zones": ("reply", "zones"), "count": ("reply", "returned"),
        "latitude": ("field", "latitude"), "longitude": ("field", "longitude"),
        "zone": ("excluded", "one zone's detail; ha_get_zone stays (B1)"),
        "message": ("excluded", "ha-mcp's own advice text"), "warnings": ("excluded", "the envelope's warnings"),
        "success": ("excluded", "the Engineering envelope reports success and errors"),
    }
    TODO = {
        "entity_id": ("field", "entity_id"), "friendly_name": ("field", "name"), "icon": ("field", "icon"),
        "supported_features": ("field", "supported_features"), "status": ("field", "item_counts"),
        "todo_lists": ("reply", "todo_lists"), "count": ("reply", "returned"),
        "state": ("field", "state"),  # HAMCP-679: the open item count
        "items": ("field", "items"), "summary": ("field", "items"),
        "uid": ("field", "items"),  # HAMCP-679: each item's uid
        "status_filter": ("excluded", "an argument of the item read; ha_get_todo stays (B1)"),
        "message": ("excluded", "ha-mcp's own advice text"), "warnings": ("excluded", "the envelope's warnings"),
        "success": ("excluded", "the Engineering envelope reports success and errors"),
    }

    def test_every_twin_key_is_mapped(self):
        self.assertEqual(set(self.ZONE), set(TWIN_ROWS["ha_get_zone"].admitted))
        self.assertEqual(set(self.TODO), set(TWIN_ROWS["ha_get_todo"].admitted))
        for table, keys, row_key in ((self.ZONE, ZONE_KEYS, "zones"), (self.TODO, TODO_KEYS, "todo_lists")):
            for key, (kind, target) in table.items():
                with self.subTest(key=key):
                    self.assertIn(kind, ("field", "reply", "excluded"))
                    if kind == "field":
                        self.assertIn(target, keys)
                    elif kind == "reply":
                        self.assertIn(target, {row_key, "returned", "total"})


class ProjectionUnitTests(unittest.TestCase):
    def test_zone_projection_returns_location_and_occupants_and_never_the_state(self):
        fields, invalid, own = projections.project_zone(zone(
            "synthetic_a", persons=["person.a"], device_trackers=["device_tracker.a"]))
        self.assertEqual((invalid, own), ([], set()))
        self.assertEqual((fields["latitude"], fields["longitude"]), (LATITUDE_NEEDLE, LONGITUDE_NEEDLE))
        self.assertEqual((fields["person_ids"], fields["device_tracker_ids"]),
                         (["person.a"], ["device_tracker.a"]))
        self.assertFalse({"persons", "device_trackers", "state"} & set(fields))
        other, _, _ = projections.project_zone(zone("synthetic_a", latitude=1.0, longitude=2.0,
                                                    persons=["person.b"], device_trackers=[]))
        self.assertNotEqual(fields, other)

    def test_todo_projection_withholds_a_state_that_is_not_an_open_count(self):
        # HAMCP-679 (release 2.17.0 B3): the state is read as the open count;
        # any other text is withheld and named, never returned.
        fields, invalid = projections.project_todo_list({"state": STATE_NEEDLE, "attributes": {"icon": "mdi:x"}})
        self.assertEqual((fields, invalid), ({"name": None, "icon": "mdi:x", "supported_features": None,
                                              "state": None, "state_reason": None}, ["state"]))

    def test_attributes_that_are_not_a_mapping_are_withheld_and_named(self):
        # The guard is checked directly: the state read already turns an
        # attributes value that is not a mapping into INVALID.
        for attributes in (["synthetic"], "synthetic", 7, None):
            with self.subTest(attributes=attributes):
                self.assertEqual(projections.project_zone({"attributes": attributes}), (
                    {"name": None, "icon": None, "radius": None, "passive": None, "editable": None,
                     **ZONE_ABSENT}, ["attributes"], set()))
                self.assertEqual(projections.project_todo_list({"state": "0", "attributes": attributes}),
                                 ({"name": None, "icon": None, "supported_features": None, "state": 0,
                                   "state_reason": None}, ["attributes"]))


if __name__ == "__main__":
    unittest.main()
