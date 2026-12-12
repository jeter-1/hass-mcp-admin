"""HAMCP-591 / HAMCP-445: native read-only scene list (``list_scenes``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): native reads replace delegated ha-mcp reads; no
personal fields (B1). A scene is listed from ``GET /api/states`` (``scene.*``
rows) with its platform from ``config/entity_registry/list``; its body, its
state (the last activation time) and its context are never returned.

Fixtures model Home Assistant Core 2026.11.3 rows: a state object
(``core.py`` ``State.as_dict``), the UI scene's attributes
(``components/homeassistant/scene.py``: ``entity_id`` members and ``id``)
and an entity registry row. Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import capabilities, paging  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
SECRET = "synthetic-known-secret-591-token"
# A known secret that fits an entity id, for identity redaction.
ID_SECRET = "synthetic_id_secret_591_token"
STATE_NEEDLE = "2026-11-30T20:00:00.000000+00:00"
CONTEXT_NEEDLE = "synthetic-context-user-needle"
ATTRIBUTE_NEEDLE = "synthetic-unlisted-attribute-needle"
BUDGET = 60_000 - paging.ENVELOPE_RESERVE_CHARS
SCENES = contracts.SCENES


def state(entity_id, value=STATE_NEEDLE, /, **attributes):
    # Core 2026.11.3 State.as_dict keys.
    return {"entity_id": entity_id, "state": value, "attributes": attributes,
            "last_changed": "2026-11-30T20:00:00+00:00", "last_reported": "2026-11-30T20:00:00+00:00",
            "last_updated": "2026-11-30T20:00:00+00:00",
            "context": {"id": "01JSYNTHETICCONTEXT", "parent_id": None, "user_id": CONTEXT_NEEDLE}}


def registry_row(entity_id, platform, **values):
    return {"area_id": None, "categories": {}, "config_entry_id": None, "config_subentry_id": None,
            "created_at": 1.0, "device_id": None, "disabled_by": None, "entity_category": None,
            "entity_id": entity_id, "hidden_by": None, "icon": None, "id": "01JSYNTHETIC" + entity_id,
            "labels": [], "modified_at": 1.0, "name": None, "next_name_part": None, "options": {},
            "original_name": None, "platform": platform, "translation_key": None,
            "unique_id": "synthetic-" + entity_id, **values}


def states():
    return [
        state("scene.synthetic_evening", friendly_name="Synthetic evening", icon="mdi:weather-night",
              id="1700000000001", entity_id=["light.synthetic_lamp", "light.synthetic_strip"]),
        state("scene.synthetic_morning", friendly_name="Synthetic morning", id="1700000000002",
              entity_id=["light.synthetic_lamp"]),
        # An integration scene: no ``id`` and no member list.
        state("scene.synthetic_vendor", friendly_name="Synthetic vendor", group_name=ATTRIBUTE_NEEDLE),
        state("light.synthetic_lamp", "on", friendly_name="Synthetic lamp"),
        state("light.synthetic_strip", "off", friendly_name="Synthetic strip"),
        state("group.synthetic_lights", "on", entity_id=["light.synthetic_lamp"], order=0, auto=False),
    ]


def registry_for(rows):
    platforms = {"scene.synthetic_vendor": "synthetic_vendor", "light.synthetic_lamp": "synthetic_light",
                 "light.synthetic_strip": "synthetic_light", "group.synthetic_lights": "group"}
    return [registry_row(row["entity_id"], platforms.get(row["entity_id"], "homeassistant"))
            for row in rows if type(row) is dict and "entity_id" in row]


class SyntheticCore:
    def __init__(self):
        self.unavailable: set[str] = set()
        self.generation = 7
        self.current_observation = SimpleNamespace(version="2026.11.3")

    def route_status(self, requirements):
        return {"available": bool(requirements) and not set(requirements) & self.unavailable,
                "disposition": "admitted", "reason_codes": [], "generation": self.generation}


class SyntheticRest:
    def __init__(self, values, calls):
        self.values, self.calls, self.hook = values, calls, None

    async def request(self, method, path, **kwargs):
        self.calls.append(("rest", method, str(path)))
        if self.hook:
            self.hook(str(path))
        value = self.values[str(path)]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)


class SyntheticWebSocket:
    def __init__(self, values, calls):
        self.values, self.calls, self.hook = values, calls, None

    async def command(self, payload):
        self.calls.append(("command", copy.deepcopy(payload)))
        if self.hook:
            self.hook(payload["type"])
        value = self.values[payload["type"]]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)

    async def command_batch(self, payloads):
        self.calls.append(("batch", copy.deepcopy(payloads)))
        raise AssertionError("list_scenes dispatches no batch read")


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        rows = states()
        self.values = {"/states": rows, "config/entity_registry/list": registry_for(rows)}
        self.calls: list = []
        self.rest = SyntheticRest(self.values, self.calls)
        self.socket = SyntheticWebSocket(self.values, self.calls)
        self.core = SyntheticCore()
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.authorized = True
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.codec = CursorCodec(SCENES.name)

    def factory(self, reads):
        return CoreReadSession(self.rest, self.socket, self.core, reads, clock=lambda: NOW)

    def set_states(self, rows, registry=True):
        self.values["/states"] = rows
        if registry:
            self.values["config/entity_registry/list"] = registry_for(rows)

    def scene(self, object_id, **attributes):
        attributes.setdefault("friendly_name", f"Synthetic {object_id}")
        return state(f"scene.{object_id}", **attributes)

    async def report(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, SCENES)
        return await service.list_scenes(request, session_factory=self.factory,
                                         known_secrets=(SECRET, ID_SECRET), codec=self.codec, budget=budget)

    def dispatched(self):
        return [call[2] if call[0] == "rest" else call[1]["type"] for call in self.calls]

    def by_id(self, reply):
        return {row["entity_id"]: row for row in reply["scenes"]}

    def assertRefused(self, reason, error):
        self.assertIs(type(error.exception), GovernanceError)
        self.assertEqual(error.exception.details, {"reason": reason})


class ProjectionTests(Base):
    async def test_every_scene_is_projected_and_nothing_else_is_listed(self):
        reply = await self.report()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("scene-list-v1", "complete", []))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (3, 3, False, None))
        rows = self.by_id(reply)
        self.assertEqual(list(rows), ["scene.synthetic_evening", "scene.synthetic_morning",
                                      "scene.synthetic_vendor"])
        self.assertEqual(rows["scene.synthetic_evening"], {
            "entity_id": "scene.synthetic_evening", "name": "Synthetic evening", "icon": "mdi:weather-night",
            "scene_id": "1700000000001", "platform": "homeassistant", "platform_status": "resolved",
            "member_count": 2, "entity_ids": ["light.synthetic_lamp", "light.synthetic_strip"],
            "entity_ids_truncated": False, "invalid_fields": []})
        self.assertEqual(rows["scene.synthetic_morning"]["icon"], None)
        self.assertEqual(rows["scene.synthetic_vendor"], {
            "entity_id": "scene.synthetic_vendor", "name": "Synthetic vendor", "icon": None, "scene_id": None,
            "platform": "synthetic_vendor", "platform_status": "resolved", "member_count": None,
            "entity_ids": None, "entity_ids_truncated": False, "invalid_fields": []})
        self.assertEqual(reply["redaction"], {"redacted_field_count": 0, "categories": [],
                                              "truncated_field_count": 0})
        self.assertEqual([source["source"] for source in reply["sources"]], ["states", "entity_registry"])

    async def test_state_context_and_unlisted_attributes_are_never_returned(self):
        rendered = json.dumps(await self.report())
        for needle in (STATE_NEEDLE, CONTEXT_NEEDLE, ATTRIBUTE_NEEDLE, "last_changed", "context",
                       "01JSYNTHETIC", "Synthetic lamp"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, rendered)

    async def test_absent_optional_attributes_are_not_drift(self):
        self.set_states([self.scene("synthetic_bare", friendly_name=None)])
        del self.values["/states"][0]["attributes"]["friendly_name"]
        reply = await self.report()
        [row] = reply["scenes"]
        self.assertEqual((row["name"], row["icon"], row["scene_id"], row["member_count"], row["invalid_fields"]),
                         (None, None, None, None, []))
        self.assertEqual(reply["completeness"], "complete")

    async def test_attribute_drift_withholds_the_value_and_is_partial(self):
        self.set_states([
            self.scene("synthetic_a", entity_id="light.synthetic_lamp"),
            self.scene("synthetic_b", entity_id=["light.synthetic_lamp", 7]),
            self.scene("synthetic_c", id=1700000000003, icon=["mdi:x"]),
            self.scene("synthetic_d", friendly_name=True),
        ])
        reply = await self.report()
        rows = self.by_id(reply)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
        self.assertEqual((rows["scene.synthetic_a"]["entity_ids"], rows["scene.synthetic_a"]["member_count"],
                          rows["scene.synthetic_a"]["invalid_fields"]), (None, None, ["entity_ids"]))
        self.assertEqual(rows["scene.synthetic_b"]["invalid_fields"], ["entity_ids"])
        self.assertIsNone(rows["scene.synthetic_b"]["entity_ids"])
        self.assertEqual((rows["scene.synthetic_c"]["scene_id"], rows["scene.synthetic_c"]["icon"],
                          rows["scene.synthetic_c"]["invalid_fields"]), (None, None, ["icon", "scene_id"]))
        self.assertEqual((rows["scene.synthetic_d"]["name"], rows["scene.synthetic_d"]["invalid_fields"]),
                         (None, ["name"]))

    async def test_attributes_that_are_not_a_mapping_withhold_every_attribute(self):
        row = self.scene("synthetic_a")
        row["attributes"] = ["synthetic"]
        self.set_states([row])
        reply = await self.report()
        [scene] = reply["scenes"]
        self.assertEqual((scene["name"], scene["scene_id"], scene["entity_ids"], scene["invalid_fields"]),
                         (None, None, None, ["attributes"]))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_drift_outside_scenes_does_not_make_the_list_partial(self):
        rows = states()
        rows[3]["attributes"] = "synthetic-not-a-mapping"
        rows[4]["state"] = 5
        self.set_states(rows)
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["total"]), ("complete", 3))

    async def test_member_list_is_capped_with_its_count(self):
        members = [f"light.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 50)]
        self.set_states([self.scene("synthetic_big", entity_id=members)])
        reply = await self.report()
        [row] = reply["scenes"]
        self.assertEqual((row["member_count"], len(row["entity_ids"]), row["entity_ids_truncated"]),
                         (contracts.MAX_MEMBERS + 50, contracts.MAX_MEMBERS, True))
        self.assertEqual(row["entity_ids"], members[: contracts.MAX_MEMBERS])
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])

    async def test_a_list_at_the_cap_is_not_truncated(self):
        members = [f"light.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS)]
        self.set_states([self.scene("synthetic_full", entity_id=members)])
        reply = await self.report()
        self.assertEqual((reply["scenes"][0]["entity_ids_truncated"], reply["completeness"]), (False, "complete"))

    async def test_malformed_and_duplicate_state_rows_are_reported(self):
        rows = states()
        rows += [{"entity_id": "Scene.Bad", "state": "x", "attributes": {}}, "synthetic-not-a-row",
                 copy.deepcopy(rows[0])]
        self.set_states(rows)
        rows[-1]["attributes"]["friendly_name"] = "synthetic-duplicate-needle"
        reply = await self.report()
        self.assertEqual(reply["partial_reasons"], ["duplicate_rows", "malformed_rows"])
        # core_reads.project_rows keeps the first row of an identity.
        self.assertEqual(self.by_id(reply)["scene.synthetic_evening"]["name"], "Synthetic evening")
        self.assertNotIn("synthetic-duplicate-needle", json.dumps(reply))
        self.assertEqual(reply["total"], 3)

    async def test_an_empty_state_list_is_a_complete_empty_list(self):
        self.set_states([])
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["total"], reply["scenes"]), ("complete", 0, []))


class PlatformTests(Base):
    async def test_not_registered_when_the_registry_is_complete(self):
        self.values["config/entity_registry/list"] = [
            row for row in self.values["config/entity_registry/list"] if row["entity_id"] != "scene.synthetic_morning"]
        row = self.by_id(await self.report())["scene.synthetic_morning"]
        self.assertEqual((row["platform"], row["platform_status"]), (None, "not_registered"))

    async def test_unresolved_when_the_registry_dropped_rows(self):
        registry = [row for row in self.values["config/entity_registry/list"]
                    if row["entity_id"] != "scene.synthetic_morning"]
        registry.append({"entity_id": "not an id"})
        self.values["config/entity_registry/list"] = registry
        reply = await self.report()
        row = self.by_id(reply)["scene.synthetic_morning"]
        self.assertEqual((row["platform"], row["platform_status"]), (None, "unresolved"))
        self.assertIn("malformed_rows", reply["partial_reasons"])
        self.assertEqual(self.by_id(reply)["scene.synthetic_evening"]["platform_status"], "resolved")

    async def test_unresolved_when_the_registry_is_unavailable(self):
        self.values["config/entity_registry/list"] = RuntimeError("synthetic")
        reply = await self.report()
        self.assertEqual(reply["partial_reasons"], ["entity_registry_unavailable"])
        self.assertEqual({(row["platform"], row["platform_status"]) for row in reply["scenes"]},
                         {(None, "unresolved")})

    async def test_platform_drift_is_per_scene(self):
        registry = self.values["config/entity_registry/list"]
        for row in registry:
            if row["entity_id"] in ("scene.synthetic_morning", "light.synthetic_lamp"):
                row["platform"] = 9
        reply = await self.report()
        rows = self.by_id(reply)
        self.assertEqual((rows["scene.synthetic_morning"]["platform"], rows["scene.synthetic_morning"]["platform_status"],
                          rows["scene.synthetic_morning"]["invalid_fields"]), (None, "unresolved", ["platform"]))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])
        self.values["config/entity_registry/list"] = [
            row for row in registry if row["entity_id"] != "scene.synthetic_morning"]
        # Drift in a non-scene registry row alone leaves the list complete.
        self.assertEqual((await self.report())["completeness"], "complete")


class SourceTests(Base):
    async def test_unavailable_states_refuse(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}):
            with self.subTest(value=type(value).__name__):
                self.values["/states"] = value
                with self.assertRaises(GovernanceError) as error:
                    await self.report()
                self.assertRefused("sources_unavailable", error)

    async def test_oversized_state_list_refuses(self):
        self.values["/states"] = [state(f"light.synthetic_{index}") for index in range(core.MAX_ITEMS + 1)]
        with self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("sources_unavailable", error)

    async def test_only_the_declared_reads_are_dispatched(self):
        await self.report()
        self.assertEqual(self.dispatched(), ["/states", "config/entity_registry/list"])
        self.assertEqual(self.calls[0][:2], ("rest", "GET"))
        self.assertEqual(self.calls[1][1], {"type": "config/entity_registry/list"})

    def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        self.assertEqual(SCENES.reads, ("states", "entity_registry"))
        for name in SCENES.reads:
            read = core.READS[name]
            self.assertEqual(read.shape, "rows")
        self.assertEqual(core.requirements_for(frozenset(SCENES.reads)),
                         tuple(sorted(SCENES.requirements)))
        self.assertEqual(set(SCENES.requirements), {core.BASIC_REST, core.NON_DEVICE_REGISTRY})
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["list_scenes"], SCENES.requirements)


class AuthorityTests(Base):
    async def assertRefusedBeforeDispatch(self, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.report(**arguments)
        self.assertRefused("authority_unavailable", error)
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in SCENES.requirements:
            with self.subTest(requirement):
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(path):
            self.core.generation += 1
        self.rest.hook = bump
        with self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("authority_unavailable", error)
        self.assertNotIn("config/entity_registry/list", self.dispatched())


class SanitizationTests(Base):
    async def test_known_secret_is_redacted_and_counted(self):
        self.set_states([self.scene("synthetic_a", friendly_name=f"Evening {SECRET}",
                                    entity_id=[f"light.{SECRET}"])])
        reply = await self.report()
        rendered = json.dumps(reply)
        self.assertNotIn(SECRET, rendered)
        self.assertEqual(reply["redaction"]["redacted_field_count"], 2)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["redacted_by_policy"]))

    async def test_secret_in_an_entity_id_never_reaches_the_identity(self):
        self.set_states([self.scene(ID_SECRET), self.scene("synthetic_b")])
        reply = await self.report()
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertEqual(reply["total"], 2)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_two_ids_the_sanitizer_makes_equal_are_dropped(self):
        self.set_states([self.scene(f"{ID_SECRET}_a"), self.scene(f"{ID_SECRET}_b"), self.scene("synthetic_c")])
        original = service.sanitize_untrusted_data

        # The id pass maps both secret-bearing ids to one sanitized id.
        def collapsing(value, **kwargs):
            if type(value) is str and ID_SECRET in value:
                value = "scene.same"
            return original(value, **kwargs)
        with patch.object(service, "sanitize_untrusted_data", collapsing):
            reply = await self.report()
        self.assertEqual(list(self.by_id(reply)), ["scene.synthetic_c"])
        self.assertIn("duplicate_rows", reply["partial_reasons"])

    async def test_an_id_redaction_counts_only_on_the_page_that_returns_it(self):
        self.set_states([self.scene("synthetic_a"), self.scene("synthetic_b"),
                         self.scene(ID_SECRET, friendly_name="Synthetic plain name")])
        first = await self.report(limit=2)
        second = await self.report(limit=2, cursor=first["next_cursor"])
        self.assertEqual(len([*first["scenes"], *second["scenes"]]), 3)
        counts = [(page["redaction"]["redacted_field_count"], "redacted_by_policy" in page["partial_reasons"])
                  for page in (first, second)]
        self.assertEqual(sorted(counts), [(0, False), (1, True)])

    async def test_long_text_is_truncated_and_counted(self):
        self.set_states([self.scene("synthetic_a", friendly_name="n" * (contracts.MAX_TEXT + 10))])
        reply = await self.report()
        self.assertLessEqual(len(reply["scenes"][0]["name"]), contracts.MAX_TEXT + 64)
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)
        self.assertEqual(reply["partial_reasons"], ["truncated_text"])

    async def test_failed_sanitization_refuses(self):
        failed = SimpleNamespace(failed_closed=True, value=None, redacted_field_count=0,
                                 truncated_field_count=0, redaction_categories=())
        with patch.object(service, "sanitize_untrusted_data", return_value=failed), \
                self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("sanitization_failed", error)


class PagingTests(Base):
    def setUp(self):
        super().setUp()
        self.set_states([self.scene(f"synthetic_{index:02d}") for index in range(25)])

    async def test_cursor_walk_returns_every_scene_once(self):
        ids, cursor, pages = [], "", 0
        while True:
            reply = await self.report(limit=10, cursor=cursor)
            pages += 1
            ids += [row["entity_id"] for row in reply["scenes"]]
            self.assertEqual(reply["total"], 25)
            if not reply["has_more"]:
                self.assertIsNone(reply["next_cursor"])
                break
            self.assertEqual(reply["page_limit_reason"], "limit")
            cursor = reply["next_cursor"]
        self.assertEqual(pages, 3)
        self.assertEqual(ids, [f"scene.synthetic_{index:02d}" for index in range(25)])

    async def test_changed_scene_set_refuses_the_cursor(self):
        first = await self.report(limit=10)
        self.values["/states"].append(self.scene("synthetic_new"))
        with self.assertRaises(GovernanceError) as error:
            await self.report(limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_a_changed_non_scene_state_keeps_the_cursor(self):
        first = await self.report(limit=10)
        self.values["/states"].append(state("light.synthetic_new"))
        second = await self.report(limit=10, cursor=first["next_cursor"])
        self.assertEqual(second["scenes"][0]["entity_id"], "scene.synthetic_10")

    async def test_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec("get_helper_settings")
        cursor = other.encode({"v": paging.CURSOR_VERSION, "q": other.fingerprint({}), "o": 10, "s": "x"})
        with self.assertRaises(GovernanceError) as error:
            await self.report(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_tampered_cursor_is_refused_before_any_read(self):
        first = await self.report(limit=10)
        self.calls.clear()
        cursor = first["next_cursor"]
        # Change one signature character (``+ "AA"`` was a no-op about once
        # in 1024 runs); the last stays canonical.
        tampered = cursor[:-2] + ("B" if cursor[-2] != "B" else "C") + cursor[-1]
        with self.assertRaises(GovernanceError) as error:
            await self.report(cursor=tampered)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_small_budget_pages_by_size_and_too_small_refuses(self):
        reply = await self.report(limit=25, budget=3_000)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 3_000)
        with self.assertRaises(GovernanceError) as error:
            await self.report(budget=800)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")


class RowReasonPagingTests(Base):
    async def test_a_row_reason_is_carried_only_by_the_page_that_holds_it(self):
        self.set_states([self.scene("synthetic_a"), self.scene("synthetic_b"),
                         self.scene("synthetic_c", entity_id="light.synthetic_lamp")])
        first = await self.report(limit=2)
        second = await self.report(limit=2, cursor=first["next_cursor"])
        self.assertEqual((first["completeness"], first["partial_reasons"]), ("complete", []))
        self.assertEqual(second["partial_reasons"], ["field_drift"])

    async def test_member_truncation_is_carried_only_by_its_page(self):
        members = [f"light.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.set_states([self.scene("synthetic_a", entity_id=members), self.scene("synthetic_b")])
        first = await self.report(limit=1)
        second = await self.report(limit=1, cursor=first["next_cursor"])
        self.assertEqual((first["partial_reasons"], second["partial_reasons"]), (["member_list_truncated"], []))


class GuardTests(Base):
    """Each guard the HAMCP-591 mutation check first found unasserted."""

    async def test_dropped_state_rows_are_reported_beside_a_complete_registry(self):
        # Only the state read drops a row, so the reason can come only from it.
        self.set_states([*states(), "synthetic-not-a-row"], registry=False)
        reply = await self.report()
        self.assertEqual(reply["partial_reasons"], ["malformed_rows"])
        self.assertEqual(reply["total"], 3)

    async def test_a_page_counts_only_the_rows_it_returns(self):
        # The window holds three rows and the size budget returns fewer: the
        # last row's redaction belongs to the page that returns it.
        self.set_states([self.scene("synthetic_a"), self.scene("synthetic_b"),
                         self.scene("synthetic_c", friendly_name=f"Synthetic {SECRET}")])
        whole = await self.report(limit=3)
        budget = len(json.dumps(whole, separators=(",", ":"))) - 1
        first = await self.report(limit=3, budget=budget)
        self.assertEqual(first["page_limit_reason"], "response_size_limit")
        self.assertNotIn("scene.synthetic_c", self.by_id(first))
        self.assertEqual((first["completeness"], first["redaction"]["redacted_field_count"]), ("complete", 0))
        second = await self.report(limit=3, budget=budget, cursor=first["next_cursor"])
        self.assertIn("scene.synthetic_c", self.by_id(second))
        self.assertEqual((second["redaction"]["redacted_field_count"], second["partial_reasons"]),
                         (1, ["redacted_by_policy"]))

    async def test_a_cut_row_keeps_its_id_count_and_its_reason(self):
        # A row the page budget cannot hold is cut to a disclosed prefix (HAMCP-601
        # R1) instead of dropped: it keeps its redacted id and its full member count.
        members = [f"light.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.set_states([self.scene(ID_SECRET, entity_id=members), self.scene("synthetic_b")])
        reply = await self.report(budget=3_000)
        self.assertNotIn("omitted_ids", reply)
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        cut = reply["scenes"][0]
        self.assertEqual(cut["entity_id"], "scene.[REDACTED:token]")
        self.assertEqual(cut["member_count"], contracts.MAX_MEMBERS + 1)
        self.assertTrue(cut["entity_ids_truncated"])
        self.assertLess(len(cut["entity_ids"]), contracts.MAX_MEMBERS)
        self.assertEqual(reply["redaction"]["redacted_field_count"], 2)
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated", "redacted_by_policy"])

    async def test_a_page_over_the_budget_refuses(self):
        # fill_page sizes the page against the window's head, so the final
        # check holds only if paging misbehaves; a padded page proves it.
        original = paging.fill_page

        def padded(window, **kwargs):
            return {**original(window, **kwargs), "synthetic_padding": "x" * kwargs["budget"]}
        with patch.object(service.paging, "fill_page", padded), \
                self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")

    async def test_a_failed_closed_sanitizer_refuses_whatever_value_it_returns(self):
        def failed(value, **kwargs):
            return SimpleNamespace(failed_closed=True, value=value, redacted_field_count=0,
                                   truncated_field_count=0, redaction_categories=())
        with patch.object(service, "sanitize_untrusted_data", failed), \
                self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("sanitization_failed", error)

    def test_a_registry_platform_that_is_not_text_is_drift(self):
        # The core projection already types ``platform``; the service does
        # not rely on it.
        registry = SimpleNamespace(status="complete", dropped=0,
                                   value={"scene.synthetic_a": {"platform": 9}})
        invalid: list[str] = []
        self.assertEqual(service._platform("scene.synthetic_a", registry, invalid), (None, "unresolved"))
        self.assertEqual(invalid, ["platform"])

    def test_scene_attributes_that_are_not_a_mapping_are_drift(self):
        # The core projection already types ``attributes``; the projection
        # does not rely on it.
        for attributes in (["synthetic"], "synthetic", 5):
            with self.subTest(attributes=attributes):
                fields, invalid, truncated = projections.project_scene(
                    {"state": "x", "attributes": attributes})
                self.assertEqual((fields["name"], fields["entity_ids"], invalid, truncated),
                                 (None, None, ["attributes"], False))


class ArgumentTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(contracts.validate_list_arguments({}, SCENES),
                         contracts.ListRequest(contracts.DEFAULT_LIMIT, ""))
        self.assertEqual((contracts.DEFAULT_LIMIT, contracts.MAX_LIMIT, contracts.MAX_TEXT), (100, 200, 1024))

    def test_invalid_arguments_are_refused(self):
        for arguments in ([], {"limit": 0}, {"limit": contracts.MAX_LIMIT + 1}, {"limit": True},
                          {"limit": 1.0}, {"limit": "5"}, {"cursor": 5}, {"cursor": None},
                          {"cursor": "x" * (paging.MAX_CURSOR_CHARS + 1)}, {"domain": "scene"}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                contracts.validate_list_arguments(arguments, SCENES)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_closed_error_reasons(self):
        self.assertEqual(contracts.refusal("synthetic-unknown").details, {"reason": "sources_unavailable"})
        self.assertEqual(contracts.refusal("authority_unavailable").code, ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(contracts.refusal("invalid_arguments").code, ErrorCode.INVALID_REQUEST)
        self.assertEqual(contracts.refusal("sanitization_failed").code, ErrorCode.ANALYSIS_UNAVAILABLE)


class ToolTests(Base):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_scenes_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.call()
        self.assertEqual(response["data"]["total"], 3)
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(self.telemetry.result_status, "success")

    async def test_partial_result_warns(self):
        self.values["config/entity_registry/list"] = RuntimeError("synthetic")
        response = await self.call()
        self.assertEqual(response["metadata"]["completeness"], "partial")
        self.assertEqual(response["warnings"], [tool_module._SCENES_PARTIAL])
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_redaction_warns(self):
        self.values["/states"][0]["attributes"]["friendly_name"] = f"Evening {SECRET}"
        response = await self.call()
        self.assertIn(tool_module._REDACTED, response["warnings"])

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "synthetic-argument-needle"
        for arguments in ({needle: 1}, {"limit": 0}, {"cursor": needle * 200}, {"limit": True},
                          {"limit": needle}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_scenes_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual(response["details"], {"reason": "invalid_arguments"})
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "native_list_policy_allows_read", return_value=False):
            response = await self.call()
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.call()
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])

    async def test_cursor_walk_through_the_tool(self):
        self.set_states([self.scene(f"synthetic_{index:02d}") for index in range(5)])
        first = (await self.call(limit=3))["data"]
        second = (await self.call(limit=3, cursor=first["next_cursor"]))["data"]
        self.assertEqual(len(first["scenes"]) + len(second["scenes"]), 5)
        self.assertFalse(second["has_more"])


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_scenes_tool()
        self.assertEqual(tool.name, "list_scenes")
        self.assertFalse(tool.parameters["additionalProperties"])
        self.assertEqual(set(tool.parameters["properties"]), {"limit", "cursor"})
        self.assertEqual(tool.parameters.get("required", []), [])
        self.assertEqual(tool.parameters["properties"]["cursor"]["maxLength"], paging.MAX_CURSOR_CHARS)
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        for phrase in ("Read-only", "are never", "Never activates"):
            self.assertIn(phrase, tool.description)

    def test_registered_routed_and_cataloged(self):
        self.assertIn("list_scenes", tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY["list_scenes"],
                         routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.native_list_policy_allows_read("list_scenes"))
        policy = routing.ANALYTICAL_PROVIDER_POLICIES["list_scenes"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("scene_list_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool("list_scenes")
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "scene_list_read_v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "list_scenes"]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                         ("none", "scene-list-read-v1", "engineering"))

    def test_cursor_audit_entries(self):
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS["list_scenes"], ("cursor",))
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS["list_scenes"], paging.MAX_CURSOR_CHARS)
        self.assertNotIn("list_scenes", tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool("list_scenes")
        self.assertEqual((allowed.capability, allowed.route, allowed.preferred_provider,
                          allowed.fallback_providers, allowed.explicit_direct_fallback_allowed),
                         (routing.ProviderCapability.CONFIGURATION_DEFINITIONS,
                          routing.CapabilityRoute.ENGINEERING_NATIVE, "engineering", (), False))
        other_capability = next(capability for capability in routing.ProviderCapability
                                if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        weakened = {
            "other_capability": {"capability": other_capability},
            "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
            "direct_route": {"route": routing.CapabilityRoute.DIRECT_HA_REQUIRED},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "no_provider": {"preferred_provider": None},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        for label, change in weakened.items():
            decision = dataclasses.replace(allowed, **change)
            with self.subTest(label), patch.object(routing, "routing_for_tool", return_value=decision) as routed:
                self.assertFalse(routing.native_list_policy_allows_read("list_scenes"))
                routed.assert_called_once_with("list_scenes")

    def test_no_write_or_delegated_reachability(self):
        # Only CoreReadSession.inventory and scoped_inventory reach Home Assistant.
        forbidden = {"call_service", "command", "command_batch", "request", "batch", "execute", "dispatch",
                     "get_entries", "related"}
        paths = [*sorted((PACKAGE / "native_reads").glob("*.py")), PACKAGE / "tools/native_reads.py"]
        self.assertEqual({path.name for path in paths},
                         {"__init__.py", "contracts.py", "options_reader.py", "projections.py", "service.py",
                          "native_reads.py",
                          # HAMCP-711: the diagnostics block reads only through
                          # CoreReadSession.diagnostics (one GET).
                          "diagnostics.py"})
        for path in paths:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            called = {node.func.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
            imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                        for alias in node.names} | {node.module or "" for node in ast.walk(tree)
                                                     if isinstance(node, ast.ImportFrom)}
            with self.subTest(path=path.name):
                self.assertFalse(called & forbidden, called & forbidden)
                self.assertFalse({name for name in imported if "upstream" in name or "gateway" in name
                                  or "clients" in name})

    def test_projection_keys_are_closed(self):
        fields, invalid, truncated = projections.project_scene(
            state("scene.synthetic_a", friendly_name="A", **{ATTRIBUTE_NEEDLE: 1}))
        self.assertEqual(set(fields), {"name", "icon", "scene_id", "member_count", "entity_ids",
                                       "entity_ids_truncated"})
        self.assertEqual((invalid, truncated), ([], False))


if __name__ == "__main__":
    unittest.main()
