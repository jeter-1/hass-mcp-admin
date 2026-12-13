"""HAMCP-591: the native overview (``get_overview``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): C8, the cautious overview, "version, counts, repairs,
update_available only", with ``ha_get_overview`` kept until 2.15; B1, no
personal field is returned; B8, the delegated twin stays. Q-A approved the
additive ``core_config`` and ``repair_issues`` rows.

Fixtures model Home Assistant Core 2026.11.3: ``get_config`` replies with
``core_config.py`` ``as_dict``; ``repairs/list_issues`` replies
``{"issues": [...]}`` (``components/repairs/websocket_api.py``); the
registries are the ``config/*_registry/list`` rows. Everything is
synthetic; no live Home Assistant.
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
    BUDGET, ID_SECRET, SECRET, Base, registry_row, state,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_entities as twin_projection  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2_keys as twin_keys  # noqa: E402
from ha_mcp_engineering.search import configs, engine  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools.native_reads import OVERVIEW_CURSORS  # noqa: E402
from ha_mcp_engineering.helper_settings import contracts as helper_contracts  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

OVERVIEW = contracts.OVERVIEW
CONFIG = "get_config"
AREAS = "config/area_registry/list"
DEVICES = "config/device_registry/list"
ENTITIES = "config/entity_registry/list"
ISSUES = "repairs/list_issues"
REPLY_KEYS = {
    "schema", "completeness", "partial_reasons", "redaction", "sources", "system_info", "system_summary",
    "domain_stats", "domains_truncated", "area_analysis", "areas_truncated", "unassigned_entity_count",
    "repair_count", "dismissed_repair_count", "repairs", "repairs_truncated", "updates", "withheld",
    "invalid_fields",
}
# Values in Core's config. HAMCP-599 (D19): the first three are returned in
# ``system_info`` (the owner's own data to the owner's own AI client); every
# other needle is never returned natively.
NEEDLES = {
    "location_name": "Synthetic-Location-Needle",
    "time_zone": "Synthetic/Time_Zone_Needle",
    "language": "synthetic-language-needle",
    "internal_url": "http://synthetic-internal-url-needle.invalid:8123",
    "external_url": "https://synthetic-external-url-needle.invalid",
    "config_dir": "/synthetic/config-dir-needle",
    "component": "synthetic_component_needle",
    "core_state": "SYNTHETIC_RUNNING_NEEDLE",
    "state_text": "Synthetic-State-Text-Needle",
    "friendly_name": "Synthetic-Friendly-Name-Needle",
    "area_name": "Synthetic-Area-Name-Needle",
    "device_name": "Synthetic-Device-Name-Needle",
    "learn_more_url": "https://synthetic-learn-more-needle.invalid",
    "placeholder": "Synthetic-Placeholder-Needle",
    "error": "Synthetic-Error-Needle",
}
# HAMCP-684: Core's state, the area name and a repair's learn_more_url and
# translation_placeholders are returned too.
RETURNED_NEEDLES = ("location_name", "time_zone", "language", "core_state", "area_name", "learn_more_url",
                    "placeholder")
# The ``get_config`` keys ``system_info`` returns beside the version.
CONFIG_KEYS = ("location_name", "time_zone", "language", "state")
LATITUDE = 12.3456789


def config():
    # Core 2026.11.3 ``core_config.py`` ``as_dict`` keys.
    return {
        "allowlist_external_dirs": [NEEDLES["config_dir"]], "allowlist_external_urls": [],
        "components": [NEEDLES["component"], "synthetic_light"], "config_dir": NEEDLES["config_dir"],
        "config_source": "storage", "country": "XX", "currency": "XXX", "debug": False,
        "elevation": 1, "external_url": NEEDLES["external_url"], "internal_url": NEEDLES["internal_url"],
        "language": NEEDLES["language"], "latitude": LATITUDE, "location_name": NEEDLES["location_name"],
        "longitude": LATITUDE, "radius": 100, "recovery_mode": False, "safe_mode": False,
        "state": NEEDLES["core_state"], "time_zone": NEEDLES["time_zone"],
        "unit_system": {"length": "km"}, "version": "2026.11.3",
        "whitelist_external_dirs": [NEEDLES["config_dir"]],
    }


def area(area_id):
    return {"aliases": [], "area_id": area_id, "floor_id": None, "humidity_entity_id": None, "icon": None,
            "labels": [], "name": NEEDLES["area_name"], "picture": None, "temperature_entity_id": None,
            "created_at": 1.0, "modified_at": 1.0}


def device(device_id, area_id=None, parent=None):
    return {"area_id": area_id, "id": device_id, "labels": [], "name": NEEDLES["device_name"],
            "name_by_user": None, "parent_device_id": parent, "disabled_by": None,
            "manufacturer": "Synthetic", "model": "Synthetic model", "next_name_part": None}


def issue(domain, issue_id, **values):
    # Core 2026.11.3 ``repairs/websocket_api.py`` ``ws_list_issues`` keys.
    return {"breaks_in_ha_version": None, "created": "2026-11-30T20:00:00+00:00", "dismissed_version": None,
            "domain": domain, "ignored": False, "is_fixable": False, "issue_domain": None,
            "issue_id": issue_id, "learn_more_url": NEEDLES["learn_more_url"], "severity": "warning",
            "translation_key": "synthetic_key",
            "translation_placeholders": {"name": NEEDLES["placeholder"]}, **values}


def projected(raw):
    return {name: raw[name] for name in core.ROW_FIELDS["repair_issues"]}


def overview_states():
    return [
        state("light.synthetic_lamp", "on", friendly_name=NEEDLES["friendly_name"]),
        state("light.synthetic_strip", "unavailable"),
        state("sensor.synthetic_probe", NEEDLES["state_text"]),
        state("sensor.synthetic_unknown", "unknown"),
        state("switch.synthetic_plug", "off"),
        state("update.synthetic_core", "on"),
        state("update.synthetic_addon", "off"),
        state("update.synthetic_os", "on"),
    ]


def overview_registry():
    return [
        registry_row("light.synthetic_lamp", "synthetic_light", area_id="synthetic_kitchen"),
        registry_row("light.synthetic_strip", "synthetic_light", device_id="synthetic_device_a"),
        # Through its device's main-device parent.
        registry_row("sensor.synthetic_probe", "synthetic_sensor", device_id="synthetic_device_child"),
        registry_row("switch.synthetic_plug", "synthetic_switch", area_id="synthetic_office"),
        registry_row("update.synthetic_core", "hassio", area_id="synthetic_office"),
        registry_row("update.synthetic_addon", "hassio"),
        registry_row("update.synthetic_os", "hassio", device_id="synthetic_device_none"),
        # A registry entity without a state is not counted.
        registry_row("light.synthetic_stateless", "synthetic_light", area_id="synthetic_kitchen"),
    ]


ISSUE_A = issue("synthetic_integration", "synthetic_issue_a")
ISSUE_IGNORED = issue("synthetic_integration", "synthetic_issue_b", ignored=True, dismissed_version="2026.10.0")
ISSUE_C = issue("homeassistant", "synthetic_issue_c", severity=None, is_fixable=None,
                breaks_in_ha_version="2027.1.0", issue_domain="synthetic_other", translation_key=None)
EXPECTED = {
    "system_info": {"version": "2026.11.3", "location_name": NEEDLES["location_name"],
                    "time_zone": NEEDLES["time_zone"], "language": NEEDLES["language"],
                    "state": NEEDLES["core_state"]},
    "system_summary": {"total_entities": 8, "total_domains": 4, "total_areas": 3},
    "domain_stats": [
        {"domain": "update", "count": 3, "unavailable_count": 0, "unknown_count": 0},
        {"domain": "light", "count": 2, "unavailable_count": 1, "unknown_count": 0},
        {"domain": "sensor", "count": 2, "unavailable_count": 0, "unknown_count": 1},
        {"domain": "switch", "count": 1, "unavailable_count": 0, "unknown_count": 0},
    ],
    "domains_truncated": False,
    "area_analysis": [{"area_id": "synthetic_empty", "name": NEEDLES["area_name"], "count": 0},
                      {"area_id": "synthetic_kitchen", "name": NEEDLES["area_name"], "count": 3},
                      {"area_id": "synthetic_office", "name": NEEDLES["area_name"], "count": 2}],
    "areas_truncated": False,
    "unassigned_entity_count": 3,
    "repair_count": 2,
    "dismissed_repair_count": 1,
    "repairs": [projected(ISSUE_A), projected(ISSUE_C)],
    "repairs_truncated": False,
    "updates": {"count": 2, "entity_ids": ["update.synthetic_core", "update.synthetic_os"],
                "entity_ids_truncated": False, "basis": "state_on_only", "entity_ids_cap": 64},
    "withheld": list(contracts.OVERVIEW_WITHHELD),
    "invalid_fields": [],
}


class OverviewBase(Base):
    def setUp(self):
        super().setUp()
        self.values.update({
            "/states": overview_states(),
            ENTITIES: overview_registry(),
            CONFIG: config(),
            AREAS: [area("synthetic_office"), area("synthetic_kitchen"), area("synthetic_empty")],
            DEVICES: [device("synthetic_device_a", "synthetic_kitchen"),
                      device("synthetic_device_child", parent="synthetic_device_a"),
                      device("synthetic_device_none")],
            ISSUES: {"issues": [ISSUE_A, ISSUE_IGNORED, ISSUE_C]},
        })

    async def read(self, budget=BUDGET, factory=None, known_secrets=(SECRET, ID_SECRET), arguments=None):
        request = contracts.validate_list_arguments(arguments or {}, OVERVIEW)
        return await service.get_overview(request, session_factory=factory or self.factory,
                                          known_secrets=known_secrets, codec=OVERVIEW_CURSORS, budget=budget)

    async def read_entities(self, **kwargs):
        return await self.read(arguments={"include_entities": True}, **kwargs)

    async def refused(self, reason, **kwargs):
        with self.assertRaises(GovernanceError) as error:
            await self.read(**kwargs)
        self.assertRefused(reason, error)

    def assertPartial(self, reply, reasons):
        self.assertEqual((reply["completeness"], reply["partial_reasons"]),
                         ("partial" if reasons else "complete", sorted(reasons)))

    def body(self, reply):
        return {key: reply[key] for key in EXPECTED}


class ReplyTests(OverviewBase):
    async def test_the_overview(self):
        reply = await self.read()
        self.assertEqual(set(reply), REPLY_KEYS)
        self.assertEqual(reply["schema"], "overview-v1")
        self.assertPartial(reply, set())
        self.assertEqual(self.body(reply), EXPECTED)
        self.assertEqual(reply["redaction"], {"redacted_field_count": 0, "categories": [],
                                              "truncated_field_count": 0})
        self.assertEqual([source["source"] for source in reply["sources"]],
                         ["states", "core_config", "area_registry", "entity_registry", "device_registry",
                          "repair_issues"])
        # Each repair keeps the twin's fields in the twin's order.
        self.assertEqual(list(reply["repairs"][0]), list(core.ROW_FIELDS["repair_issues"]))

    async def test_the_location_time_zone_and_language_are_returned(self):
        reply = await self.read()
        self.assertEqual(reply["system_info"], {"version": "2026.11.3", "location_name": NEEDLES["location_name"],
                                                "time_zone": NEEDLES["time_zone"],
                                                "language": NEEDLES["language"], "state": NEEDLES["core_state"]})
        self.assertPartial(reply, set())
        self.assertEqual(reply["invalid_fields"], [])
        self.assertNotIn("system_info.location_name", reply["withheld"])
        self.assertNotIn("system_info.time_zone", reply["withheld"])
        self.assertNotIn("system_info.language", reply["withheld"])
        self.assertNotIn("system_info.state", reply["withheld"])

    async def test_no_other_personal_or_free_text_value_is_returned(self):
        rendered = json.dumps(await self.read())
        for label, needle in {**NEEDLES, "latitude": str(LATITUDE)}.items():
            if label in RETURNED_NEEDLES:
                continue
            with self.subTest(needle=label):
                self.assertNotIn(needle, rendered)
        for key in ("latitude", "longitude", "internal_url", "external_url",
                    "components", "friendly_name", "states_summary",
                    "base_url", "config_dir", "country", "currency", "elevation", "unit_system"):
            with self.subTest(key=key):
                self.assertNotIn(f'"{key}"', rendered)

    async def test_a_secret_in_the_location_name_is_redacted(self):
        self.values[CONFIG] = {**config(), "location_name": f"Home {SECRET}"}
        reply = await self.read()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)

    async def test_a_long_location_name_is_shortened(self):
        self.values[CONFIG] = {**config(), "location_name": "L" * 5000}
        reply = await self.read()
        self.assertLessEqual(len(reply["system_info"]["location_name"]), 1024 + len("...<truncated>"))
        self.assertTrue(reply["system_info"]["location_name"].endswith("...<truncated>"))
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)

    async def test_an_unreadable_config_leaves_system_info_null(self):
        self.values[CONFIG] = HomeAssistantApiError(NEEDLES["error"])
        reply = await self.read()
        self.assertPartial(reply, {"system_info_unavailable"})
        self.assertIsNone(reply["system_info"])
        self.assertEqual({key: reply[key] for key in EXPECTED if key != "system_info"},
                         {key: value for key, value in EXPECTED.items() if key != "system_info"})
        self.assertNotIn(NEEDLES["error"], json.dumps(reply))

    async def test_an_unreadable_registry_leaves_the_area_counts_null(self):
        for path in (AREAS, ENTITIES, DEVICES):
            with self.subTest(path=path):
                self.setUp()
                self.values[path] = HomeAssistantApiError(NEEDLES["error"])
                reply = await self.read()
                self.assertPartial(reply, {"areas_unavailable"})
                self.assertEqual((reply["area_analysis"], reply["unassigned_entity_count"]), (None, None))
                # Only the area registry gives total_areas.
                self.assertEqual(reply["system_summary"]["total_areas"], None if path == AREAS else 3)
                self.assertEqual((reply["domain_stats"], reply["repairs"], reply["system_info"]),
                                 (EXPECTED["domain_stats"], EXPECTED["repairs"], EXPECTED["system_info"]))

    async def test_dropped_registry_rows_are_reported(self):
        # Each registry alone, so the service's own reason is what is tested.
        for path in (AREAS, ENTITIES, DEVICES):
            with self.subTest(path=path):
                self.setUp()
                rows = self.values[path]
                rows.extend([dict(rows[0]), {"synthetic": "row"}])
                reply = await self.read()
                self.assertPartial(reply, {"malformed_rows", "duplicate_rows"})
                self.assertEqual((reply["area_analysis"], reply["unassigned_entity_count"]),
                                 (EXPECTED["area_analysis"], EXPECTED["unassigned_entity_count"]))

    async def test_dropped_state_rows_are_reported(self):
        # The states read alone; the counts take only the kept rows.
        rows = self.values["/states"]
        rows.extend([dict(rows[0]), state("not a valid id", "on")])
        reply = await self.read()
        self.assertPartial(reply, {"malformed_rows", "duplicate_rows"})
        self.assertEqual(reply["system_summary"]["total_entities"], 8)
        self.assertEqual((reply["system_summary"], reply["domain_stats"], reply["updates"]),
                         (EXPECTED["system_summary"], EXPECTED["domain_stats"], EXPECTED["updates"]))

    async def test_an_unreadable_repair_list_leaves_the_repairs_null(self):
        for value in (HomeAssistantApiError(NEEDLES["error"]), [ISSUE_A], {"issues": "synthetic"},
                      {"issues": None}, "synthetic", {"issues": [ISSUE_A] * 0 + ["synthetic"]}):
            with self.subTest(value=type(value).__name__):
                self.values[ISSUES] = value
                reply = await self.read()
                self.assertPartial(reply, {"repairs_unavailable"})
                self.assertEqual((reply["repair_count"], reply["dismissed_repair_count"], reply["repairs"],
                                  reply["repairs_truncated"]), (None, None, None, False))
                self.assertEqual(reply["area_analysis"], EXPECTED["area_analysis"])

    async def test_an_empty_repair_list_is_complete(self):
        self.values[ISSUES] = {"issues": []}
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertEqual((reply["repair_count"], reply["dismissed_repair_count"], reply["repairs"]), (0, 0, []))

    async def test_other_repair_reply_keys_are_ignored(self):
        self.values[ISSUES] = {"issues": [ISSUE_A], "synthetic_extra": NEEDLES["placeholder"]}
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertEqual(reply["repairs"], [projected(ISSUE_A)])

    async def test_unreadable_states_refuse(self):
        for value in (HomeAssistantApiError(NEEDLES["error"]), {"synthetic": []}):
            with self.subTest(value=type(value).__name__):
                self.values["/states"] = value
                await self.refused("sources_unavailable")

    async def test_a_reply_over_budget_refuses(self):
        await self.refused("sources_unavailable", budget=500)

    async def test_malformed_and_duplicate_issues_are_dropped(self):
        self.values[ISSUES] = {"issues": [ISSUE_A, issue("", "synthetic_x"), {"domain": "synthetic"}, "synthetic",
                                          issue("synthetic_integration", "synthetic_issue_a", severity="error"),
                                          ISSUE_C]}
        reply = await self.read()
        self.assertPartial(reply, {"malformed_rows", "duplicate_rows"})
        self.assertEqual(reply["repairs"], [projected(ISSUE_A), projected(ISSUE_C)])
        self.assertEqual(reply["repair_count"], 2)

    async def test_repair_field_drift_is_withheld_and_named(self):
        self.values[ISSUES] = {"issues": [
            issue("synthetic_integration", "synthetic_issue_a", severity="synthetic_severity"),
            issue("synthetic_integration", "synthetic_issue_b", is_fixable="yes", created=None),
            # An issue whose ignored flag drifts is neither listed nor counted.
            issue("synthetic_integration", "synthetic_issue_c", ignored="no"),
        ]}
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertEqual(reply["invalid_fields"], ["repair_issues.ignored", "repairs[0].severity",
                                                   "repairs[1].created", "repairs[1].is_fixable"])
        first, second = reply["repairs"]
        self.assertNotIn("severity", first)
        self.assertNotIn("is_fixable", second)
        self.assertNotIn("created", second)
        self.assertEqual((reply["repair_count"], reply["dismissed_repair_count"]), (2, 0))

    async def test_each_severity_core_sends_is_kept(self):
        self.values[ISSUES] = {"issues": [issue("synthetic", f"synthetic_{index}", severity=severity)
                                          for index, severity in enumerate(("critical", "error", "warning", None))]}
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertEqual([row["severity"] for row in reply["repairs"]], ["critical", "error", "warning", None])

    async def test_version_drift_is_named(self):
        for value in (20261103, None, ["2026.11.3"]):
            with self.subTest(value=value):
                self.values[CONFIG] = {**config(), "version": value}
                reply = await self.read()
                self.assertPartial(reply, {"field_drift"})
                self.assertEqual(reply["system_info"], {**EXPECTED["system_info"], "version": None})
                self.assertEqual(reply["invalid_fields"], ["core_config.version"])
        self.values[CONFIG] = {key: value for key, value in config().items() if key != "version"}
        reply = await self.read()
        self.assertEqual((reply["system_info"], reply["invalid_fields"]),
                         ({**EXPECTED["system_info"], "version": None}, ["core_config.version"]))

    async def test_location_time_zone_and_language_drift_is_named(self):
        for key in CONFIG_KEYS:
            for value in (123, None, ["synthetic"], {"synthetic": 1}, True):
                with self.subTest(key=key, value=value):
                    self.values[CONFIG] = {**config(), key: value}
                    reply = await self.read()
                    self.assertPartial(reply, {"field_drift"})
                    self.assertEqual(reply["system_info"], {**EXPECTED["system_info"], key: None})
                    self.assertEqual(reply["invalid_fields"], [f"core_config.{key}"])
            with self.subTest(key=key, value="absent"):
                self.values[CONFIG] = {name: value for name, value in config().items() if name != key}
                reply = await self.read()
                self.assertPartial(reply, {"field_drift"})
                self.assertEqual(reply["system_info"], {**EXPECTED["system_info"], key: None})
                self.assertEqual(reply["invalid_fields"], [f"core_config.{key}"])

    async def test_every_system_info_field_can_drift_together(self):
        self.values[CONFIG] = {**config(), "version": 1, "location_name": 2, "time_zone": 3, "language": 4,
                               "state": 5}
        reply = await self.read()
        self.assertEqual(reply["system_info"], {"version": None, "location_name": None, "time_zone": None,
                                                "language": None, "state": None})
        self.assertEqual(reply["invalid_fields"], ["core_config.language", "core_config.location_name",
                                                   "core_config.state", "core_config.time_zone",
                                                   "core_config.version"])

    async def test_state_drift_is_counted_and_named(self):
        rows = overview_states()
        rows[0]["state"] = 1
        self.values["/states"] = rows
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertEqual(reply["invalid_fields"], ["states.state"])
        self.assertEqual(reply["domain_stats"][1], {"domain": "light", "count": 2, "unavailable_count": 1,
                                                    "unknown_count": 0})

    async def test_an_update_entity_must_be_exactly_on(self):
        self.values["/states"] = [state("update.synthetic_a", "On"), state("update.synthetic_b", "on "),
                                  state("update.synthetic_c", "unavailable"), state("binary_sensor.synthetic_on", "on")]
        reply = await self.read()
        self.assertEqual(reply["updates"], {"count": 0, "entity_ids": [], "entity_ids_truncated": False,
                                           "basis": "state_on_only", "entity_ids_cap": 64})

    async def test_invalid_area_fields_count_as_absent_and_are_named(self):
        registry = overview_registry()
        registry[0]["area_id"] = 7          # light.synthetic_lamp
        registry[1]["device_id"] = ["x"]    # light.synthetic_strip
        self.values[ENTITIES] = registry
        devices = self.values[DEVICES]
        devices[1]["parent_device_id"] = 3  # sensor.synthetic_probe's device
        reply = await self.read()
        self.assertPartial(reply, {"field_drift"})
        self.assertEqual(reply["invalid_fields"], ["device_registry.parent_device_id", "entity_registry.area_id",
                                                   "entity_registry.device_id"])
        name = NEEDLES["area_name"]
        self.assertEqual(reply["area_analysis"], [{"area_id": "synthetic_empty", "name": name, "count": 0},
                                                  {"area_id": "synthetic_kitchen", "name": name, "count": 0},
                                                  {"area_id": "synthetic_office", "name": name, "count": 2}])
        self.assertEqual(reply["unassigned_entity_count"], 6)

    async def test_an_area_outside_the_registry_is_unassigned(self):
        registry = overview_registry()
        registry[3]["area_id"] = "synthetic_deleted"
        self.values[ENTITIES] = registry
        reply = await self.read()
        self.assertPartial(reply, set())
        self.assertEqual(reply["area_analysis"][2], {"area_id": "synthetic_office", "name": NEEDLES["area_name"],
                                                     "count": 1})
        self.assertEqual(reply["unassigned_entity_count"], 4)

    async def test_a_grandchild_device_takes_no_area(self):
        # The twin's main-device rule: only a parent without its own parent gives its area.
        self.values[DEVICES].append(device("synthetic_device_grandchild", parent="synthetic_device_child"))
        registry = overview_registry()
        registry[2]["device_id"] = "synthetic_device_grandchild"
        self.values[ENTITIES] = registry
        reply = await self.read()
        self.assertEqual(reply["area_analysis"][1], {"area_id": "synthetic_kitchen", "name": NEEDLES["area_name"],
                                                     "count": 2})

    async def test_a_known_secret_is_redacted(self):
        self.values[ISSUES] = {"issues": [issue("synthetic_integration", "synthetic_issue_a",
                                                translation_key=f"synthetic {SECRET}")]}
        rendered = json.dumps(reply := await self.read())
        self.assertNotIn(SECRET, rendered)
        self.assertPartial(reply, {"redacted_by_policy"})
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)

    async def test_an_area_id_that_is_a_known_secret_is_redacted(self):
        self.values[AREAS] = [area("synthetic_office"), area(ID_SECRET)]
        rendered = json.dumps(reply := await self.read())
        self.assertNotIn(ID_SECRET, rendered)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_plain_known_secret_is_redacted_by_known_secret_matching(self):
        # A value with no credential shape: only the known-secret match can
        # remove it, so the run without it proves the plant reaches the reply.
        plain = "synthetic plain value 591"
        plants = {
            "issue_id": lambda: {"issues": [issue("synthetic_integration", plain)]},
            "translation_key": lambda: {"issues": [issue("synthetic_integration", "synthetic_issue_a",
                                                         translation_key=plain)]},
            "area_id": lambda: [area("synthetic_office"), area(plain)],
        }
        for field, plant in plants.items():
            with self.subTest(field=field):
                self.setUp()
                self.values[AREAS if field == "area_id" else ISSUES] = plant()
                self.assertIn(plain, json.dumps(await self.read(known_secrets=())))
                rendered = json.dumps(reply := await self.read(known_secrets=(plain,)))
                self.assertNotIn(plain, rendered)
                self.assertIn("redacted_by_policy", reply["partial_reasons"])


class CapTests(OverviewBase):
    async def test_domains_are_capped_after_ordering(self):
        rows = [state(f"synthetic_domain_{index:03d}.synthetic_a", "off") for index in range(101)]
        rows += [state("zz_synthetic_most.synthetic_a", "off"), state("zz_synthetic_most.synthetic_b", "off")]
        self.values["/states"] = rows
        reply = await self.read()
        self.assertIn("domains_truncated", reply["partial_reasons"])
        self.assertTrue(reply["domains_truncated"])
        self.assertEqual(len(reply["domain_stats"]), contracts.MAX_OVERVIEW_DOMAINS)
        self.assertEqual(reply["system_summary"]["total_domains"], 102)
        self.assertEqual(reply["domain_stats"][0]["domain"], "zz_synthetic_most")
        self.assertEqual(reply["domain_stats"][-1]["domain"], "synthetic_domain_098")

    async def test_areas_are_capped_by_id(self):
        self.values[AREAS] = [area(f"synthetic_area_{index:03d}") for index in reversed(range(101))]
        reply = await self.read()
        self.assertIn("areas_truncated", reply["partial_reasons"])
        self.assertTrue(reply["areas_truncated"])
        self.assertEqual([row["area_id"] for row in reply["area_analysis"]],
                         [f"synthetic_area_{index:03d}" for index in range(100)])
        self.assertEqual(reply["system_summary"]["total_areas"], 101)

    async def test_repairs_are_capped_and_only_returned_issues_are_named(self):
        issues = [issue("synthetic", f"synthetic_{index:02d}") for index in range(51)]
        issues[50]["severity"] = "synthetic_severity"
        self.values[ISSUES] = {"issues": issues}
        reply = await self.read()
        self.assertPartial(reply, {"repairs_truncated"})
        self.assertEqual((reply["repair_count"], len(reply["repairs"]), reply["repairs_truncated"]), (51, 50, True))
        self.assertEqual(reply["repairs"][-1]["issue_id"], "synthetic_49")
        self.assertEqual(reply["invalid_fields"], [])

    async def test_update_ids_are_capped_after_sorting(self):
        self.values["/states"] = [state(f"update.synthetic_{index:02d}", "on") for index in reversed(range(65))]
        reply = await self.read()
        self.assertPartial(reply, {"updates_truncated"})
        self.assertEqual(reply["updates"]["count"], 65)
        self.assertEqual(reply["updates"]["entity_ids"], [f"update.synthetic_{index:02d}" for index in range(64)])
        self.assertTrue(reply["updates"]["entity_ids_truncated"])

    async def test_a_reply_at_every_cap_fits_one_reply(self):
        # Realistic lengths at every cap: 100 domains, 100 areas, 50 repairs
        # with long fields and 64 update ids.
        rows = [state(f"synthetic_integration_domain_{index:03d}.synthetic", "unknown") for index in range(101)]
        rows += [state(f"update.synthetic_long_update_entity_object_id_{index:03d}", "on") for index in range(65)]
        self.values["/states"] = rows
        self.values[ENTITIES] = []
        self.values[AREAS] = [{**area(f"synthetic_long_area_identifier_{index:03d}"),
                               "name": f"Synthetic Long Area Display Name {index:03d}"} for index in range(101)]
        self.values[ISSUES] = {"issues": [
            issue("synthetic_integration_domain", f"synthetic_long_repair_issue_identifier_{index:03d}",
                  translation_key="synthetic_long_translation_key_for_a_repair", breaks_in_ha_version="2027.12.0",
                  dismissed_version=None, issue_domain="synthetic_integration_domain", is_fixable=True,
                  learn_more_url="https://synthetic.invalid/integrations/synthetic_integration_domain/"
                                 "#synthetic-long-repair-anchor",
                  translation_placeholders={"name": "Synthetic Integration Display Name"})
            for index in range(51)]}
        reply = await self.read()
        self.assertEqual(set(reply["partial_reasons"]), {"domains_truncated", "areas_truncated",
                                                         "repairs_truncated", "updates_truncated"})
        page = await self.read_entities()
        # HAMCP-684: the overview is repeated above each entity page, and a
        # page at every cap still holds rows (54 measured, 23 with a
        # placeholder on each repair).
        self.assertGreaterEqual(len(page["entities"]), 20)
        self.assertTrue(page["has_more"])
        size = len(service._compact(reply))
        self.assertLess(size, BUDGET)
        # HAMCP-684 added area names, learn_more_url and a placeholder on
        # each repair (38,671 of 55,904 measured before, 52,778 after). The
        # placeholders' shared total bounds the rest (test_hamcp684_overview).
        self.assertLess(size, BUDGET * 0.95, size)


class ParityTests(unittest.TestCase):
    """Every key the twin admits maps to a native place (design 14.4)."""

    # twin key -> ("field", native reply key or row field) | ("withheld", name) | ("envelope", key)
    # | ("entities", the include_entities reply key or entity row field), or
    # a list of these for a key the twin uses in two places (HAMCP-684).
    PLACES = {
        "ai_insights": ("withheld", "ai_insights"),
        "area_analysis": ("field", "area_analysis"),
        "automation_ready": ("withheld", "ai_insights"),
        "base_url": ("withheld", "system_info.base_url"),
        "breaks_in_ha_version": ("field", "repairs.breaks_in_ha_version"),
        "controllable_devices": ("withheld", "ai_insights"),
        "count": ("field", "domain_stats.count"),
        "created": ("field", "repairs.created"),
        "current": ("withheld", "ha_mcp_update"),
        "dismissed_version": ("field", "repairs.dismissed_version"),
        "domain": ("field", "repairs.domain"),
        "domain_stats": ("field", "domain_stats"),
        "domains": ("withheld", "area_analysis.domains"),
        "entities": ("entities", "entities"),
        "entities_returned": ("withheld", "pagination"),
        "entity_id": ("entities", "entities.entity_id"),
        "filtered_domains": ("withheld", "system_summary.filtered_domains"),
        "friendly_name": ("entities", "entities.friendly_name"),
        "ha_mcp_update": ("withheld", "ha_mcp_update"),
        "has_more": ("withheld", "pagination"),
        "ignored": ("field", "repairs.ignored"),
        "is_fixable": ("field", "repairs.is_fixable"),
        "issue_domain": ("field", "repairs.issue_domain"),
        "issue_id": ("field", "repairs.issue_id"),
        "language": ("field", "system_info.language"),
        # The twin's update_available is ha-mcp's own (ha_mcp_update); the
        # sheet's "update_available" is read as ``updates`` (design 14.5).
        "latest": ("withheld", "ha_mcp_update"),
        "update_available": ("withheld", "ha_mcp_update"),
        "limit": ("withheld", "pagination"),
        "location_name": ("field", "system_info.location_name"),
        "monitoring_sensors": ("withheld", "ai_insights"),
        "most_common_domains": ("withheld", "ai_insights"),
        "name": [("field", "area_analysis.name"), ("withheld", "domain_stats.entities.name")],
        "next_offset": ("withheld", "pagination"),
        "offset": ("withheld", "pagination"),
        "pagination": ("withheld", "pagination"),
        "partial": ("field", "completeness"),
        "repair_count": ("field", "repair_count"),
        "repairs": ("field", "repairs"),
        "severity": ("field", "repairs.severity"),
        "state": [("field", "system_info.state"), ("entities", "entities.state")],
        "states_summary": ("withheld", "domain_stats.states_summary"),
        "success": ("envelope", "success"),
        "system_info": ("field", "system_info"),
        "system_summary": ("field", "system_summary"),
        "time_zone": ("field", "system_info.time_zone"),
        "total_areas": ("field", "system_summary.total_areas"),
        "total_domains": ("field", "system_summary.total_domains"),
        "total_entities": ("field", "system_summary.total_entities"),
        "total_entity_results": ("withheld", "pagination"),
        "total_services": ("withheld", "system_summary.total_services"),
        "translation_key": ("field", "repairs.translation_key"),
        # A domain's entity list is never cut; the pages say whether more follow.
        "truncated": ("entities", "has_more"),
        "version": ("field", "system_info.version"),
        "warnings": ("envelope", "warnings"),
    }

    def test_every_admitted_key_has_a_place(self):
        self.assertEqual(set(self.PLACES), twin_keys.ROWS["ha_get_overview"].admitted)

    @classmethod
    def places(cls):
        for key, places in cls.PLACES.items():
            for kind, place in places if isinstance(places, list) else [places]:
                yield key, kind, place

    def test_each_place_exists(self):
        replies = {"field": OverviewBaseRunner.reply(), "entities": OverviewBaseRunner.entities_reply()}
        envelope = OverviewBaseRunner.envelope()
        for key, kind, place in self.places():
            with self.subTest(key=key, place=place):
                if kind == "withheld":
                    self.assertIn(place, contracts.OVERVIEW_WITHHELD)
                elif kind == "envelope":
                    self.assertIn(place, envelope)
                else:
                    reply = replies[kind]
                    head, _, tail = place.partition(".")
                    self.assertIn(head, reply)
                    if tail:
                        value = reply[head]
                        row = value[0] if isinstance(value, list) else value
                        self.assertIn(tail, row)

    def test_every_withheld_name_is_used(self):
        used = {place for _key, kind, place in self.places() if kind == "withheld"}
        # HAMCP-684 returns translation_placeholders, the one name that was
        # not the twin's.
        self.assertEqual(used, set(contracts.OVERVIEW_WITHHELD))


class OverviewBaseRunner(OverviewBase):
    """Builds one reply and one tool envelope for ``ParityTests``."""

    @classmethod
    def _run(cls, coroutine_name):
        import asyncio
        case = cls()
        case.setUp()
        try:
            return asyncio.run(getattr(case, coroutine_name)())
        finally:
            case.doCleanups()

    async def _envelope(self):
        with patch.multiple(tool_module.SEARCH, session_factory=self.factory, known_secrets=(SECRET, ID_SECRET)):
            return json.loads(await tool_module.registered_overview_tool().run({}))

    @classmethod
    def reply(cls):
        return cls._run("read")

    @classmethod
    def entities_reply(cls):
        return cls._run("read_entities")

    @classmethod
    def envelope(cls):
        return cls._run("_envelope")



class AuthorityTests(OverviewBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in OVERVIEW.requirements:
            with self.subTest(requirement=requirement):
                self.calls.clear()
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        for command in (CONFIG, AREAS, DEVICES, ISSUES):
            with self.subTest(command=command):
                generation = self.core.generation

                def bump(seen, command=command):
                    if seen == command:
                        self.core.generation += 1
                self.socket.hook = bump
                await self.refused("authority_unavailable")
                self.assertGreater(self.core.generation, generation)

    async def test_the_session_declares_only_the_contract_reads(self):
        declared = []

        def factory(reads):
            declared.append(reads)
            return self.factory(reads)
        await self.read(factory=factory)
        self.assertEqual(declared, [("states", "core_config", "area_registry", "entity_registry",
                                     "device_registry", "repair_issues")])
        self.assertEqual(sorted(self.dispatched()), sorted(["/states", CONFIG, AREAS, ENTITIES, DEVICES, ISSUES]))

    async def test_an_undeclared_read_refuses_before_dispatch(self):
        for reads in (("states",), ("core_config",), ()):
            with self.subTest(reads=reads), self.assertRaises(core.CoreReadError) as error:
                await self.factory(reads).repair_issues()
            self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])


class ArgumentTests(unittest.TestCase):
    def test_only_the_entity_page_arguments_are_accepted(self):
        # HAMCP-684: include_entities, domains, limit and cursor; nothing else.
        self.assertEqual(contracts.validate_list_arguments({}, OVERVIEW).filters, ())
        for arguments in ({"detail_level": "full"}, {"domains": ["light"]}, {"include_entities": "true"},
                          {"domains": "Light"}, {"include_notifications": True}, None, []):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                contracts.validate_list_arguments(arguments, OVERVIEW)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_the_contract_is_closed(self):
        self.assertEqual((OVERVIEW.reads, [rule.name for rule in OVERVIEW.filters], OVERVIEW.paged),
                         (("states", "core_config", "area_registry", "entity_registry", "device_registry",
                           "repair_issues"), ["include_entities", "domains"], True))
        self.assertEqual(set(OVERVIEW.requirements), {core.BASIC_REST, core.BASIC_WEBSOCKET,
                                                      core.NON_DEVICE_REGISTRY, core.DEVICE_REGISTRY})
        self.assertEqual(OVERVIEW.partial_reasons, {
            "malformed_rows", "duplicate_rows", "field_drift", "system_info_unavailable", "areas_unavailable",
            "repairs_unavailable", "domains_truncated", "areas_truncated", "repairs_truncated",
            "updates_truncated", "redacted_by_policy", "truncated_text"})
        self.assertEqual((contracts.MAX_OVERVIEW_DOMAINS, contracts.MAX_OVERVIEW_AREAS, contracts.MAX_REPAIRS,
                          contracts.MAX_UPDATE_IDS), (100, 100, 50, 64))
        self.assertEqual(contracts.REPAIR_SEVERITIES, {"critical", "error", "warning"})


class ToolTests(OverviewBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def overview(self, **arguments):
        return json.loads(await tool_module.registered_overview_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.overview()
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"],
                          "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
        self.assertTrue(response["success"])
        self.assertEqual(response["warnings"], [])
        self.assertEqual({key: response["data"][key] for key in EXPECTED}, EXPECTED)
        self.assertEqual(self.telemetry.result_status, "success")

    def test_the_description_states_the_caps(self):
        description = " ".join(tool_module.registered_overview_tool().description.split())
        for phrase in (f"most entities first, first {contracts.MAX_OVERVIEW_DOMAINS})",
                       f"(first {contracts.MAX_OVERVIEW_AREAS} by area_id)",
                       f"ignored (first {contracts.MAX_REPAIRS})",
                       f"entity_ids (first {contracts.MAX_UPDATE_IDS})",
                       "Read-only", "Changes nothing"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, description)

    async def test_partial_results_warn(self):
        self.values[ISSUES] = HomeAssistantApiError(NEEDLES["error"])
        response = await self.overview()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._OVERVIEW_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        # HAMCP-684: limit and cursor are the entity page's; a cursor or
        # domains without include_entities still dispatches nothing.
        for arguments in ({needle: 1}, {"detail_level": needle}, {"include_entities": needle},
                          {"include_entities": "true"}, {"domains": needle}, {"domains": "light"},
                          {"include_entities": False, "domains": "light"}, {"cursor": needle}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_overview_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "native_list_policy_allows_read", return_value=False) as allowed:
            response = await self.overview()
        allowed.assert_called_once_with(OVERVIEW.name)
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.overview()
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])

    async def test_unreadable_states_are_a_closed_refusal(self):
        self.values["/states"] = HomeAssistantApiError(NEEDLES["error"])
        rendered = await tool_module.registered_overview_tool().run({})
        self.assertEqual(json.loads(rendered)["details"], {"reason": "sources_unavailable"})
        self.assertNotIn(NEEDLES["error"], rendered)


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_overview_tool()
        self.assertEqual(tool.name, OVERVIEW.name)
        # HAMCP-684: the opt-in entity page arguments, none required.
        properties = tool.parameters["properties"]
        self.assertEqual(list(properties), ["include_entities", "domains", "limit", "cursor"])
        self.assertEqual(properties["include_entities"]["anyOf"], [{"type": "boolean"}, {"type": "null"}])
        self.assertEqual(properties["domains"]["anyOf"][0]["pattern"], "^[a-z0-9_]+(,[a-z0-9_]+)*$")
        self.assertEqual((properties["limit"]["minimum"], properties["limit"]["maximum"]), (1, contracts.MAX_LIMIT))
        self.assertNotIn("required", tool.parameters)
        self.assertFalse(tool.parameters["additionalProperties"])
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        description = " ".join(tool.description.split())
        self.assertIn("Read-only", description)
        self.assertIn("Changes nothing", description)
        self.assertIn("location_name, time_zone, language and state", description)
        self.assertIn("No base URL and no attribute other than friendly_name", description)
        self.assertIn("requires include_entities", description)
        self.assertNotIn("No location, time zone, language, URL", description)

    def test_registered_routed_and_cataloged(self):
        name = OVERVIEW.name
        self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertIn(name, routing.NATIVE_LIST_TOOLS)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name], routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.native_list_policy_allows_read(name))
        policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("overview_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool(name)
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "overview_read_v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                         ("none", OVERVIEW.profile, "engineering"))
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[name], OVERVIEW.requirements)

    def test_the_disclosed_semantics_change_bumps_the_trust_profile(self):
        # HAMCP-599 (D19): the capability text and the profile id change with
        # what the read returns; the schema and policy ids do not.
        self.assertEqual((OVERVIEW.profile, OVERVIEW.schema), ("overview-read-v2", "overview-v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == OVERVIEW.name]
        self.assertEqual(matrix["trust_profile"], "overview-read-v2")
        self.assertEqual(routing.ANALYTICAL_PROVIDER_POLICIES[OVERVIEW.name]["policy_id"], "overview_read_v1")
        text = matrix["required_semantics"] + " " + matrix["security_justification"]
        for phrase in ("location name, time zone and language", "without the base URL, entity names",
                       "version, location name, time zone and language"):
            self.assertIn(phrase, text)
        for phrase in ("without the location", "no location", "No location", "version only"):
            self.assertNotIn(phrase, text)
        # Integration review R-INT-01 (D32): the policy scope says the same.
        scope = routing.ANALYTICAL_PROVIDER_POLICIES[OVERVIEW.name]["scope"]
        for phrase in ("location name, time zone and language", "no coordinate, base URL, entity name"):
            self.assertIn(phrase, scope)
        for phrase in ("no location", "update entity ids only"):
            self.assertNotIn(phrase, scope)

    def test_the_entity_page_cursor_is_audited_and_capped(self):
        # HAMCP-684: the entity page's cursor is audited by presence and capped
        # like every list cursor.
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[OVERVIEW.name], ("cursor",))
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[OVERVIEW.name], 2048)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool(OVERVIEW.name)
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
            with self.subTest(change=label), patch.object(routing, "routing_for_tool", return_value=decision):
                self.assertFalse(routing.native_list_policy_allows_read(OVERVIEW.name))

    def test_the_delegated_twin_stays(self):
        # C8 and B8: the twin's projection and key set stay in source; HAMCP-730 retires the read in 2.17 (HAMCP-684).
        self.assertIn("ha_get_overview", twin_projection.PROJECTIONS)
        self.assertIn("ha_get_overview", twin_keys.ROWS)


class CoreRowTests(unittest.TestCase):
    """Q-A: the rows are additive and native search never issues them."""

    def test_the_new_rows(self):
        expected = {"core_config": ("websocket", "get_config", core.BASIC_WEBSOCKET, False, "info"),
                    "repair_issues": ("websocket", "repairs/list_issues", core.BASIC_WEBSOCKET, False, "issues")}
        for name, row in expected.items():
            read = core.READS[name]
            self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape), row)
            self.assertNotIn(name, core.WHOLE_ROWS)
        self.assertEqual(dict(core.ROW_FIELDS["core_config"]), {
            "version": core.STR, "location_name": core.STR, "time_zone": core.STR, "language": core.STR,
            "state": core.STR})
        self.assertEqual(dict(core.ROW_FIELDS["repair_issues"]), {
            "issue_id": core.STR, "domain": core.STR, "severity": core.OPTIONAL_STR,
            "translation_key": core.OPTIONAL_STR, "ignored": core.BOOL, "dismissed_version": core.OPTIONAL_STR,
            "is_fixable": core.OPTIONAL_BOOL, "breaks_in_ha_version": core.OPTIONAL_STR, "created": core.STR,
            "issue_domain": core.OPTIONAL_STR, "learn_more_url": core.OPTIONAL_STR,
            "translation_placeholders": core.OPTIONAL_MAPPING})
        self.assertEqual(core.OPTIONAL_FIELDS["repair_issues"],
                         frozenset({"learn_more_url", "translation_placeholders"}))
        self.assertEqual([name for name, row in core.READS.items() if row.shape == "issues"], ["repair_issues"])

    def test_native_search_and_helper_settings_never_declare_the_rows(self):
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("synthetic", "light.synthetic_a"):
                    request = configs.ConfigRequest(query, False, types, 10, 0)
                    reads |= set(configs.reads_for(request)) | set(engine.reads_for(None, request))
        reads |= set(helper_contracts.reads_for(helper_contracts.validate_arguments({})))
        self.assertTrue(reads)
        self.assertFalse(reads & {"core_config", "repair_issues"})
        package = Path(core.__file__).resolve().parent.parent
        for path in sorted([*(package / "search").glob("*.py"), *(package / "helper_settings").glob("*.py")]):
            if path.name in ("core_contracts.py", "core_reads.py"):
                continue
            for name in ('"core_config"', '"repair_issues"'):
                with self.subTest(path=path.name, name=name):
                    self.assertNotIn(name, path.read_text(encoding="utf-8"))

    def test_the_config_is_reduced_to_the_version_location_time_zone_language_and_state(self):
        result = core_reads.project_info("core_config", config())
        self.assertEqual((result.status, dict(result.value)), (core.COMPLETE, {
            "version": "2026.11.3", "location_name": NEEDLES["location_name"],
            "time_zone": NEEDLES["time_zone"], "language": NEEDLES["language"], "state": NEEDLES["core_state"]}))

    def test_the_repair_projection(self):
        result = core_reads.project_repair_issues({"issues": [ISSUE_A, ISSUE_IGNORED]})
        self.assertEqual(result.status, core.COMPLETE)
        self.assertEqual([dict(row) for row in result.value], [projected(ISSUE_A), projected(ISSUE_IGNORED)])
        for row in result.value:
            self.assertEqual(row["learn_more_url"], NEEDLES["learn_more_url"])
            self.assertEqual(row["translation_placeholders"], {"name": NEEDLES["placeholder"]})
            with self.assertRaises(TypeError):
                row["issue_id"] = "synthetic"

    def test_the_repair_projection_fails_closed(self):
        for raw in (None, [], "synthetic", {"issues": None}, {"issues": {}}, {"synthetic": []},
                    {"issues": ["synthetic"]}, {"issues": [{"domain": "synthetic"}]}):
            with self.subTest(raw=raw):
                self.assertEqual(core_reads.project_repair_issues(raw).status, core.UNAVAILABLE)
        bound = core_reads.project_repair_issues({"issues": [ISSUE_A] * (core.MAX_ITEMS + 1)})
        self.assertEqual((bound.status, bound.reason), (core.UNAVAILABLE, "inventory_bound_exceeded"))

    def test_the_repair_projection_drops_and_names(self):
        result = core_reads.project_repair_issues({"issues": [
            ISSUE_A, issue("synthetic\n", "synthetic_x"), issue("synthetic", "x" * 256), ISSUE_A,
            issue("synthetic", "synthetic_drift", ignored=None)]})
        self.assertEqual(result.status, core.PARTIAL)
        self.assertEqual(set(result.partial), {"malformed_rows", "duplicate_rows", "field_drift"})
        self.assertEqual(len(result.value), 2)
        self.assertIs(result.value[1]["ignored"], core_reads.INVALID)

    def test_optional_bool(self):
        for value, valid in ((None, True), (True, True), (False, True), (0, False), ("true", False)):
            with self.subTest(value=value):
                self.assertIs(core_reads._kind_valid(core.OPTIONAL_BOOL, value), valid)


if __name__ == "__main__":
    unittest.main()
