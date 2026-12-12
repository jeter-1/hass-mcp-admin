"""HAMCP-591: native read-only storage helper list (``list_helpers``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): native reads replace delegated ha-mcp reads; no
personal fields (B1); tag ids are kept (B2). Q-A (Josh, "Q-A yes") approved
the additive ``schedule_list``, ``zone_list`` and ``tag_list`` rows. The
delegated ``ha_config_list_helpers`` stays routed: ``person/list`` is a
never-sent command and flow helpers are read through ``ha_mcp_tools``
(named-OKs record), so ``list_helpers`` covers the storage collections
other than ``person``.

A helper is listed from its ``<type>/list`` storage collection and joined to
``config/entity_registry/list`` as ha-mcp 9.2.0 does
(``tools/config_helpers/registry.py`` ``_enrich_helpers_with_current_registry``):
a registry row matches when its ``platform`` is the helper type and its
``unique_id`` is the stored id. Every stored setting is withheld.

Fixtures model Home Assistant Core 2026.11.3 rows: the stored item dicts of
the storage collections (``helpers/collection.py`` ``DictStorageCollection
Websocket``), ``tag/list`` (``components/tag/__init__.py`` 214-232: no
``migrated``; ``name`` from the entity registry when the tag has an entity)
and entity registry rows. Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    ATTRIBUTE_NEEDLE, BUDGET, ID_SECRET, SECRET, Base, registry_row,
)
from ha_mcp_engineering import capabilities, paging  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_config as upstream_config  # noqa: E402
from ha_mcp_engineering.providers.upstream_reads_9_2_keys import ROWS as TWIN_ROWS  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

HELPERS = contracts.HELPERS
REGISTRY = "config/entity_registry/list"
# ha-mcp 9.2.0 ``StorageHelperType`` minus ``person`` (read by ``person/list``).
HELPER_TYPES = ("input_boolean", "input_number", "input_select", "input_text", "input_datetime",
                "input_button", "timer", "counter", "schedule", "zone", "tag")
# HAMCP-676: Core 2026.12.0's helper-type config-flow integrations
# (``generated/integrations.json`` ``integration_type: helper`` with a config flow).
FLOW_TYPES = ("derivative", "filter", "generic_hygrostat", "generic_thermostat", "group", "history_stats",
              "integration", "min_max", "mold_indicator", "random", "statistics", "switch_as_x", "template",
              "threshold", "tod", "trend", "utility_meter")
TOOL_TYPES = (*HELPER_TYPES, "person", *FLOW_TYPES, "all")
LATITUDE_NEEDLE = 52.123456
TIME_NEEDLE = "07:15:00"
DEVICE_NEEDLE = "synthetic-device-needle"
SCAN_NEEDLE = "2026-11-30T21:00:00.000000+00:00"
ROW_KEYS = {"helper_key", "id", "helper_type", "source", "entry_id", "entity_id", "entity_ids",
            "entity_ids_truncated", "name", "original_name", "entity_status", "invalid_fields"}


def yaml_result(value=None, *, found=None, outcome="read", cause=None, limitations=(), not_read=(),
                sanitization_failed=False):
    """A synthetic ``read_yaml_path`` result (HAMCP-676); by default the
    domain is absent from configuration.yaml."""

    return config_files.YamlPathResult(
        outcome=outcome, cause=cause, basis="mount_homeassistant" if outcome == "read" else None,
        found=value is not None if found is None else found, value=value, partial=bool(limitations),
        limitations=tuple(limitations), redacted_field_count=0, redaction_categories=(),
        sanitization_failed=sanitization_failed, files_read=("configuration.yaml",),
        includes_followed=False, packages_merged=(), not_read=tuple(not_read), audit=None)


def item(item_id, name=None, **values):
    # A stored item dict: its id, name and the type's settings.
    row = {"id": item_id, **values}
    if name is not None:
        row["name"] = name
    return row


def stored(helper_type):
    """Synthetic stored items of one collection, settings included."""

    settings = {
        "input_boolean": {"icon": "mdi:flag", "initial": True},
        "input_number": {"min": 0.0, "max": 10.0, "step": 0.5, "mode": "slider", "initial": None},
        "input_select": {"options": [ATTRIBUTE_NEEDLE, "synthetic_b"], "initial": None},
        "input_text": {"min": 0, "max": 100, "mode": "text", "pattern": ATTRIBUTE_NEEDLE},
        "input_datetime": {"has_date": False, "has_time": True, "initial": TIME_NEEDLE},
        "input_button": {"icon": "mdi:gesture-tap"},
        "timer": {"duration": "0:05:00", "restore": False},
        "counter": {"initial": 3, "step": 1, "minimum": None, "maximum": None, "restore": True},
        "schedule": {"monday": [{"from": TIME_NEEDLE, "to": "09:00:00"}], "icon": None},
        "zone": {"latitude": LATITUDE_NEEDLE, "longitude": 4.3, "radius": 100.0, "passive": False},
        "tag": {"description": ATTRIBUTE_NEEDLE, "last_scanned": SCAN_NEEDLE, "device_id": DEVICE_NEEDLE},
    }[helper_type]
    return [item(f"synthetic_{helper_type}_a", f"Synthetic {helper_type} A", **settings),
            item(f"synthetic_{helper_type}_b", f"Synthetic {helper_type} B", **settings)]


def helper_registry(helper_type, *item_ids, **values):
    # Core names a storage helper's entity after its stored id at creation.
    return [registry_row(f"{helper_type}.{item_id}", helper_type, unique_id=item_id,
                         original_name=f"Original {item_id}", **values) for item_id in item_ids]


class HelperBase(Base):
    def setUp(self):
        super().setUp()
        self.values["input_boolean/list"] = [
            item("synthetic_flag", "Synthetic flag", icon="mdi:flag", initial=None),
            item("synthetic_plain", "Synthetic plain", initial=True),
            item("synthetic_orphan", "Synthetic orphan"),
        ]
        self.values[REGISTRY] = [
            # A renamed helper: the registry holds its current id and name.
            registry_row("input_boolean.synthetic_renamed", "input_boolean", unique_id="synthetic_flag",
                         name="Synthetic renamed flag", original_name="Synthetic flag"),
            registry_row("input_boolean.synthetic_plain", "input_boolean", unique_id="synthetic_plain",
                         original_name="Synthetic plain original"),
            # Same unique_id, another platform: never a match.
            registry_row("input_number.synthetic_orphan", "input_number", unique_id="synthetic_orphan"),
            registry_row("light.synthetic_lamp", "synthetic_light"),
        ]
        self.base_registry = list(self.values[REGISTRY])
        for helper_type in HELPER_TYPES[1:]:
            self.values[f"{helper_type}/list"] = stored(helper_type)
        self.codec = CursorCodec(HELPERS.name)
        # HAMCP-676: YAML helpers by domain (absent unless a test sets one),
        # and the stored options reader (unset unless a test sets one).
        self.yaml: dict = {}
        self.yaml_reads: list = []
        self.yaml_bases: list = []
        self.yaml_clock = time.monotonic
        self.options_reader = None

    def raw_yaml(self, *, yaml_path, known_secrets, **_reader):
        # The mount's raw path read, under the real native reader.
        self.yaml_reads.append((yaml_path, known_secrets))
        self.yaml_bases.append(_reader.get("bases"))
        result = self.yaml.get(yaml_path, yaml_result())
        if isinstance(result, Exception):
            raise result
        return result

    async def yaml_reader(self, yaml_path, known_secrets):
        # HAMCP-676: the real ``read_native_yaml_path`` over ``raw_yaml``.
        with patch.object(config_files, "read_yaml_path", self.raw_yaml):
            return await config_files.read_native_yaml_path(yaml_path, known_secrets, config_files.DEFAULT_BASES,
                                                            time.monotonic)

    async def run_list(self, budget=BUDGET, **arguments):
        arguments.setdefault("helper_type", "input_boolean")
        request = contracts.validate_list_arguments(arguments, HELPERS)
        return await service.list_helpers(request, session_factory=self.factory,
                                          known_secrets=(SECRET, ID_SECRET), codec=self.codec, budget=budget,
                                          yaml_reader=self.yaml_reader, options_reader=self.options_reader,
                                          yaml_clock=self.yaml_clock)

    async def refused(self, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(**arguments)
        self.assertRefused(reason, error)

    def rows(self, reply):
        return {row["id"]: row for row in reply["helpers"]}


class ProjectionTests(HelperBase):
    async def test_rows_join_the_registry_as_the_twin_does(self):
        reply = await self.run_list()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("helper-list-v2", "complete", []))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (3, 3, False, None))
        rows = self.rows(reply)
        self.assertEqual(list(rows), ["synthetic_flag", "synthetic_orphan", "synthetic_plain"])
        self.assertEqual(rows["synthetic_flag"], {
            "helper_key": "storage:input_boolean:synthetic_flag", "id": "synthetic_flag",
            "helper_type": "input_boolean", "source": "storage", "entry_id": None,
            "entity_id": "input_boolean.synthetic_renamed", "entity_ids": ["input_boolean.synthetic_renamed"],
            "entity_ids_truncated": False, "name": "Synthetic renamed flag",
            "original_name": "Synthetic flag", "entity_status": "resolved", "invalid_fields": []})
        # No registry name: the registry's original name, as the twin.
        self.assertEqual((rows["synthetic_plain"]["name"], rows["synthetic_plain"]["original_name"]),
                         ("Synthetic plain original", "Synthetic plain"))
        # A platform mismatch is not a match.
        self.assertEqual(rows["synthetic_orphan"], {
            "helper_key": "storage:input_boolean:synthetic_orphan", "id": "synthetic_orphan",
            "helper_type": "input_boolean", "source": "storage", "entry_id": None, "entity_id": None,
            "entity_ids": [], "entity_ids_truncated": False, "name": "Synthetic orphan", "original_name": None,
            "entity_status": "not_registered", "invalid_fields": []})
        self.assertEqual(reply["redaction"], {"redacted_field_count": 0, "categories": [],
                                              "truncated_field_count": 0})
        self.assertEqual([source["source"] for source in reply["sources"]], ["input_boolean_list", "entity_registry",
                                                                     "configuration_files"])

    async def test_a_registry_row_without_any_name_falls_back_to_the_stored_name(self):
        self.values[REGISTRY][1]["original_name"] = None
        row = self.rows(await self.run_list())["synthetic_plain"]
        self.assertEqual((row["name"], row["original_name"]), ("Synthetic plain", "Synthetic plain"))

    async def test_every_helper_type_reads_only_its_own_collection_and_the_registry(self):
        for helper_type in HELPER_TYPES:
            with self.subTest(helper_type):
                self.calls.clear()
                reply = await self.run_list(helper_type=helper_type)
                self.assertEqual(self.dispatched(), [f"{helper_type}/list", REGISTRY])
                self.assertEqual({row["helper_type"] for row in reply["helpers"]}, {helper_type})
                self.assertEqual(reply["total"], 3 if helper_type == "input_boolean" else 2)

    async def test_every_stored_setting_is_withheld(self):
        for helper_type in HELPER_TYPES[1:]:
            with self.subTest(helper_type):
                self.values[REGISTRY] = helper_registry(helper_type, f"synthetic_{helper_type}_a")
                reply = await self.run_list(helper_type=helper_type)
                rendered = json.dumps(reply)
                for needle in (ATTRIBUTE_NEEDLE, str(LATITUDE_NEEDLE), TIME_NEEDLE, DEVICE_NEEDLE, SCAN_NEEDLE,
                               "0:05:00", "slider", "mdi:"):
                    self.assertNotIn(needle, rendered)
                for row in reply["helpers"]:
                    self.assertEqual(set(row), ROW_KEYS)
                resolved = self.rows(reply)[f"synthetic_{helper_type}_a"]
                self.assertEqual((resolved["entity_id"], resolved["entity_status"]),
                                 (f"{helper_type}.synthetic_{helper_type}_a", "resolved"))

    async def test_a_tag_without_a_name_is_not_drift(self):
        # Core lists a tag's name only from its entity (``tag/__init__.py`` 214-232).
        self.values["tag/list"] = [item("synthetic-tag-0001"), {"id": "synthetic-tag-0002", "name": None},
                                   item("synthetic-tag-0003", "Synthetic tag")]
        reply = await self.run_list(helper_type="tag")
        self.assertEqual((reply["completeness"], reply["total"]), ("complete", 3))
        self.assertEqual([row["name"] for row in reply["helpers"]], [None, None, "Synthetic tag"])
        self.assertEqual({row["entity_status"] for row in reply["helpers"]}, {"not_registered"})

    async def test_a_stored_name_of_the_wrong_kind_is_drift(self):
        self.values["input_boolean/list"][2]["name"] = 5
        self.values["tag/list"] = [{"id": "synthetic-tag-0001", "name": ["x"]}]
        for helper_type, helper_id in (("input_boolean", "synthetic_orphan"), ("tag", "synthetic-tag-0001")):
            with self.subTest(helper_type):
                reply = await self.run_list(helper_type=helper_type)
                row = self.rows(reply)[helper_id]
                self.assertEqual((row["name"], row["invalid_fields"]), (None, ["name"]))
                self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))

    async def test_a_missing_stored_name_is_drift_for_a_named_collection(self):
        del self.values["input_boolean/list"][2]["name"]
        reply = await self.run_list()
        self.assertEqual(self.rows(reply)["synthetic_orphan"]["invalid_fields"], ["name"])
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_a_registry_name_of_the_wrong_kind_is_drift(self):
        for field in ("name", "original_name"):
            with self.subTest(field):
                self.values[REGISTRY][1].update({"name": None, "original_name": "x", field: 7})
                reply = await self.run_list()
                row = self.rows(reply)["synthetic_plain"]
                self.assertEqual((row["name"], row["entity_status"], row["invalid_fields"]),
                                 (None, "resolved", ["name"]))
                self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_an_empty_collection_is_complete(self):
        self.values["input_boolean/list"] = []
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], reply["total"], reply["helpers"]), ("complete", 0, []))


class EntityStatusTests(HelperBase):
    async def test_unresolved_when_the_registry_dropped_rows(self):
        self.values[REGISTRY].append({"entity_id": "not an id"})
        reply = await self.run_list()
        rows = self.rows(reply)
        self.assertEqual((rows["synthetic_orphan"]["entity_status"], rows["synthetic_orphan"]["invalid_fields"]),
                         ("unresolved", []))
        self.assertEqual(rows["synthetic_flag"]["entity_status"], "resolved")
        self.assertEqual(reply["partial_reasons"], ["malformed_rows"])

    async def test_unresolved_when_the_registry_is_unavailable(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}):
            with self.subTest(value=type(value).__name__):
                self.values[REGISTRY] = value
                reply = await self.run_list()
                self.assertEqual(reply["partial_reasons"], ["entity_registry_unavailable"])
                self.assertEqual({(row["entity_id"], row["original_name"], row["entity_status"])
                                  for row in reply["helpers"]}, {(None, None, "unresolved")})
                # The stored name, as the twin returns it with its stale-name warning.
                self.assertEqual(self.rows(reply)["synthetic_flag"]["name"], "Synthetic flag")

    async def test_a_registry_row_with_an_unknown_platform_unresolves_only_its_unique_id(self):
        self.values[REGISTRY].append(registry_row("input_boolean.synthetic_x", 9, unique_id="synthetic_orphan"))
        reply = await self.run_list()
        rows = self.rows(reply)
        self.assertEqual((rows["synthetic_orphan"]["entity_status"], rows["synthetic_orphan"]["invalid_fields"]),
                         ("unresolved", ["entity_id"]))
        self.assertEqual((rows["synthetic_flag"]["entity_status"], rows["synthetic_flag"]["invalid_fields"]),
                         ("resolved", []))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_a_claim_beside_a_row_of_unknown_platform_is_never_resolved(self):
        self.values[REGISTRY].append(registry_row("input_boolean.synthetic_x", 9, unique_id="synthetic_flag"))
        row = self.rows(await self.run_list())["synthetic_flag"]
        self.assertEqual((row["entity_id"], row["name"], row["original_name"], row["entity_status"],
                          row["invalid_fields"]),
                         (None, "Synthetic flag", None, "unresolved", ["entity_id"]))

    async def test_a_registry_row_with_an_unknown_unique_id_unresolves_every_unmatched_helper(self):
        for platform in ("input_boolean", 9):
            with self.subTest(platform=platform):
                self.values[REGISTRY] = [*self.base_registry,
                                         registry_row("input_boolean.synthetic_x", platform, unique_id=5)]
                reply = await self.run_list()
                rows = self.rows(reply)
                self.assertEqual((rows["synthetic_orphan"]["entity_status"],
                                  rows["synthetic_orphan"]["invalid_fields"]), ("unresolved", ["entity_id"]))
                self.assertEqual(rows["synthetic_plain"]["entity_status"], "resolved")

    async def test_drift_in_a_row_of_another_platform_leaves_the_list_complete(self):
        self.values[REGISTRY].append(registry_row("light.synthetic_x", "synthetic_light", unique_id=5))
        self.values[REGISTRY].append(registry_row("light.synthetic_y", "synthetic_light", name=5))
        reply = await self.run_list()
        self.assertEqual((reply["completeness"], self.rows(reply)["synthetic_orphan"]["entity_status"]),
                         ("complete", "not_registered"))

    async def test_two_registry_rows_claiming_one_helper_are_never_guessed_between(self):
        self.values[REGISTRY].append(registry_row("input_boolean.synthetic_copy", "input_boolean",
                                                  unique_id="synthetic_flag", name="Synthetic copy"))
        reply = await self.run_list()
        row = self.rows(reply)["synthetic_flag"]
        self.assertEqual((row["entity_id"], row["name"], row["original_name"], row["entity_status"],
                          row["invalid_fields"]),
                         (None, "Synthetic flag", None, "unresolved", ["entity_id"]))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])


class SourceTests(HelperBase):
    async def test_an_unavailable_collection_refuses_before_the_registry_read(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}, [{"name": "no id"}]):
            with self.subTest(value=type(value).__name__):
                self.calls.clear()
                self.values["input_boolean/list"] = value
                await self.refused("sources_unavailable")
                self.assertEqual(self.dispatched(), ["input_boolean/list"])

    async def test_an_oversized_collection_refuses(self):
        self.values["input_boolean/list"] = [item(f"synthetic_{index}", "x") for index in range(core.MAX_ITEMS + 1)]
        await self.refused("sources_unavailable")

    async def test_dropped_stored_rows_are_reported(self):
        self.values["input_boolean/list"] += ["synthetic-not-a-row", item("synthetic_flag", "Duplicate")]
        reply = await self.run_list()
        self.assertEqual(reply["partial_reasons"], ["duplicate_rows", "malformed_rows"])
        self.assertEqual(reply["total"], 3)

    async def test_only_the_selected_reads_are_dispatched(self):
        await self.run_list(helper_type="zone")
        self.assertEqual(self.calls, [("command", {"type": "zone/list"}), ("command", {"type": REGISTRY})])

    def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        self.assertEqual(HELPERS.reads, (*(f"{helper_type}_list" for helper_type in HELPER_TYPES),
                                         "persons", "helper_config_entries", "entity_registry",
                                         "entity_registry_rows"))
        for helper_type in HELPER_TYPES:
            read = core.READS[f"{helper_type}_list"]
            self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape, read.key),
                             ("websocket", f"{helper_type}/list", core.BASIC_WEBSOCKET, False, "rows", "id"))
            self.assertEqual(contracts.helper_reads(helper_type), (f"{helper_type}_list", "entity_registry"))
        self.assertEqual(HELPERS.requirements, (core.BASIC_WEBSOCKET, core.NON_DEVICE_REGISTRY))
        self.assertEqual(core.requirements_for(HELPERS.reads), HELPERS.requirements)
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["list_helpers"], HELPERS.requirements)


class CoreRowTests(unittest.TestCase):
    """Q-A: the three rows are additive and native search never issues them."""

    NEW = ("schedule_list", "zone_list", "tag_list")

    def test_the_new_rows(self):
        self.assertEqual(core.LIST_ONLY_DOMAINS, ("schedule", "zone", "tag"))
        self.assertEqual(core.HELPER_LIST_DOMAINS, (*core.HELPER_SETTINGS_DOMAINS, *core.LIST_ONLY_DOMAINS))
        self.assertEqual(set(core.HELPER_LIST_DOMAINS), set(HELPER_TYPES))
        for name in self.NEW:
            self.assertIn(name, core.WHOLE_ROWS)
        self.assertEqual(dict(core.ROW_FIELDS["schedule_list"]), {"name": core.STR})
        self.assertEqual(dict(core.ROW_FIELDS["zone_list"]), {"name": core.STR})
        # A tag's name may be absent or null; the projection checks it.
        self.assertEqual(dict(core.ROW_FIELDS["tag_list"]), {})
        self.assertNotIn("tag_list", core.OPTIONAL_FIELDS)

    def test_the_existing_domain_tuples_are_unchanged(self):
        self.assertEqual(core.INPUT_DOMAINS, HELPER_TYPES[:6])
        self.assertEqual(core.SETTINGS_ONLY_DOMAINS, ("timer", "counter"))
        self.assertEqual(core.HELPER_SETTINGS_DOMAINS, HELPER_TYPES[:8])

    def test_a_tag_row_is_kept_whole(self):
        result = core_reads.project_rows("tag_list", [item("synthetic-tag-0001"),
                                                      item("synthetic-tag-0002", "Synthetic", device_id=None)])
        self.assertEqual((result.status, result.partial), (core.COMPLETE, ()))
        self.assertEqual(dict(result.value["synthetic-tag-0002"]),
                         {"id": "synthetic-tag-0002", "name": "Synthetic", "device_id": None})


class AuthorityTests(HelperBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        for requirement in HELPERS.requirements:
            with self.subTest(requirement):
                self.core.unavailable = {requirement}
                await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(command):
            self.core.generation += 1
        self.socket.hook = bump
        await self.refused("authority_unavailable")
        self.assertNotIn(REGISTRY, self.dispatched())

    async def test_lease_change_during_the_registry_read_is_refused(self):
        def bump(command):
            if command == REGISTRY:
                self.core.generation += 1
        self.socket.hook = bump
        await self.refused("authority_unavailable")
        self.assertEqual(self.dispatched(), ["input_boolean/list", REGISTRY])

    async def test_the_session_declares_only_the_selected_reads(self):
        declared = []

        def factory(reads):
            declared.append(reads)
            return self.factory(reads)
        request = contracts.validate_list_arguments({"helper_type": "counter"}, HELPERS)
        await service.list_helpers(request, session_factory=factory, known_secrets=(), codec=self.codec,
                                   budget=BUDGET, yaml_reader=self.yaml_reader, options_reader=None)
        self.assertEqual(declared, [("counter_list", "entity_registry")])


class SanitizationTests(HelperBase):
    async def test_known_secrets_are_redacted_and_counted(self):
        self.values["input_boolean/list"][2]["name"] = f"Synthetic {SECRET}"
        self.values[REGISTRY][0]["name"] = f"Renamed {SECRET}"
        reply = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 2)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["redacted_by_policy"]))

    async def test_a_secret_in_an_id_or_a_registry_entity_id_never_reaches_the_reply(self):
        self.values["input_boolean/list"].append(item(ID_SECRET, "Synthetic secret id"))
        self.values[REGISTRY].append(registry_row(f"input_boolean.{ID_SECRET}_x", "input_boolean",
                                                  unique_id="synthetic_orphan"))
        reply = await self.run_list()
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertEqual(reply["total"], 4)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_two_ids_the_sanitizer_makes_equal_are_dropped(self):
        self.values["input_boolean/list"] = [item(f"{ID_SECRET}_a", "a"), item(f"{ID_SECRET}_b", "b"),
                                             item("synthetic_c", "c")]
        original = service.sanitize_untrusted_data

        def collapsing(value, **kwargs):
            if type(value) is str and ID_SECRET in value:
                value = "same"
            return original(value, **kwargs)
        with patch.object(service, "sanitize_untrusted_data", collapsing):
            reply = await self.run_list()
        self.assertEqual(list(self.rows(reply)), ["synthetic_c"])
        self.assertIn("duplicate_rows", reply["partial_reasons"])

    async def test_long_text_is_truncated_and_counted(self):
        self.values["input_boolean/list"][2]["name"] = "n" * (contracts.MAX_TEXT + 10)
        reply = await self.run_list()
        self.assertLessEqual(len(self.rows(reply)["synthetic_orphan"]["name"]), contracts.MAX_TEXT + 64)
        self.assertEqual((reply["redaction"]["truncated_field_count"], reply["partial_reasons"]),
                         (1, ["truncated_text"]))

    async def test_failed_sanitization_refuses(self):
        def failed(value, **kwargs):
            return SimpleNamespace(failed_closed=True, value=value, redacted_field_count=0,
                                   truncated_field_count=0, redaction_categories=())
        with patch.object(service, "sanitize_untrusted_data", failed):
            await self.refused("sanitization_failed")


class PagingTests(HelperBase):
    def setUp(self):
        super().setUp()
        self.values["counter/list"] = [item(f"synthetic_{index:02d}", f"Counter {index}") for index in range(25)]
        self.values[REGISTRY] = helper_registry("counter", *(f"synthetic_{index:02d}" for index in range(25)))

    async def test_cursor_walk_returns_every_helper_once(self):
        ids, cursor, pages = [], "", 0
        while True:
            reply = await self.run_list(helper_type="counter", limit=10, cursor=cursor)
            pages += 1
            ids += [row["id"] for row in reply["helpers"]]
            self.assertEqual(reply["total"], 25)
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual((pages, ids), (3, [f"synthetic_{index:02d}" for index in range(25)]))

    async def test_a_changed_helper_set_refuses_the_cursor(self):
        first = await self.run_list(helper_type="counter", limit=10)
        self.values["counter/list"].append(item("synthetic_new", "New"))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(helper_type="counter", limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_a_changed_registry_keeps_the_cursor(self):
        first = await self.run_list(helper_type="counter", limit=10)
        self.values[REGISTRY][10]["name"] = "Renamed"
        second = await self.run_list(helper_type="counter", limit=10, cursor=first["next_cursor"])
        self.assertEqual((second["helpers"][0]["id"], second["helpers"][0]["name"]), ("synthetic_10", "Renamed"))

    async def test_a_cursor_of_another_helper_type_is_refused_before_any_read(self):
        first = await self.run_list(helper_type="counter", limit=10)
        self.values["timer/list"] = list(self.values["counter/list"])
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(helper_type="timer", limit=10, cursor=first["next_cursor"])
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_a_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec("list_labels")
        cursor = other.encode({"v": paging.CURSOR_VERSION, "q": other.fingerprint({}), "o": 10, "s": "x"})
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(helper_type="counter", cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_small_budget_pages_by_size_and_too_small_refuses(self):
        reply = await self.run_list(helper_type="counter", limit=25, budget=3_000)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 3_000)
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(helper_type="counter", budget=800)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")

    async def test_a_row_reason_is_carried_only_by_the_page_that_holds_it(self):
        self.values["counter/list"][24]["name"] = 5
        first = await self.run_list(helper_type="counter", limit=20)
        second = await self.run_list(helper_type="counter", limit=20, cursor=first["next_cursor"])
        self.assertEqual((first["partial_reasons"], second["partial_reasons"]), ([], ["field_drift"]))


class GuardTests(HelperBase):
    """Guards the service does not leave to the core projection."""

    def test_a_registry_platform_or_unique_id_that_is_not_text_is_uncertain(self):
        registry = SimpleNamespace(status="complete", dropped=0, value={
            "input_boolean.a": {"platform": "input_boolean", "unique_id": "synthetic_a"},
            "input_boolean.b": {"platform": core_reads.INVALID, "unique_id": "synthetic_b"},
            "input_boolean.c": {"platform": "input_boolean", "unique_id": ["synthetic_c"]},
        })
        index = service._helper_index(registry, "input_boolean")
        self.assertEqual(index.matches, {"synthetic_a": [("input_boolean.a", registry.value["input_boolean.a"])]})
        self.assertEqual((index.uncertain_ids, index.uncertain_all), ({"synthetic_b"}, True))

    def test_a_stored_name_that_is_not_text_is_drift_and_an_absent_one_is_not(self):
        for row, expected in ((None, (None, ["name"])), ({"name": core_reads.INVALID}, (None, ["name"])),
                              ({"name": 5}, (None, ["name"])), ({}, (None, [])), ({"name": None}, (None, [])),
                              ({"name": "Synthetic"}, ("Synthetic", []))):
            with self.subTest(row=row):
                self.assertEqual(projections.project_helper(row), expected)


class ArgumentTests(unittest.TestCase):
    def test_accepted(self):
        for helper_type in HELPER_TYPES:
            with self.subTest(helper_type):
                request = contracts.validate_list_arguments({"helper_type": helper_type}, HELPERS)
                self.assertEqual(request, contracts.ListRequest(100, "", (("helper_type", helper_type),)))

    def test_refused(self):
        for arguments in ({}, {"helper_type": None}, {"helper_type": "persons"}, {"helper_type": "All"},
                          {"helper_type": "synthetic_custom"}, {"helper_type": "light"},
                          {"helper_type": "Input_boolean"}, {"helper_type": "zone", "include_options": "true"},
                          {"helper_type": "zone", "include_options": 1},
                          {"helper_type": "zone\n"}, {"helper_type": " zone"}, {"helper_type": 5},
                          {"helper_type": ["zone"]}, {"helper_type": "zone", "limit": 0},
                          {"helper_type": "zone", "limit": 201}, {"helper_type": "zone", "offset": 1},
                          {"helper_type": "zone", "label_id": "x"}):
            with self.subTest(arguments=arguments), self.assertRaises(GovernanceError) as error:
                contracts.validate_list_arguments(arguments, HELPERS)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_the_contract_is_closed(self):
        self.assertEqual(HELPERS.filters, (contracts.Filter("helper_type", contracts.HELPER_TYPE, True),
                                           contracts.Filter("include_options", contracts.BOOLEAN, False, boolean=True)))
        self.assertEqual(contracts.HELPER_TYPES, TOOL_TYPES)
        self.assertEqual(HELPERS.partial_reasons, {
            "malformed_rows", "duplicate_rows", "field_drift", "redacted_by_policy", "truncated_text",
            "entity_registry_unavailable", "helper_source_unavailable", "configuration_files_unavailable",
            "configuration_files_partial", "options_unavailable", "member_list_truncated"})
        self.assertIn(HELPERS.name, contracts.CONTRACTS)
        self.assertEqual(set(contracts.CONTRACTS), set(routing.NATIVE_LIST_TOOLS))
        self.assertEqual(contracts.PLATFORM_STATUSES, {"resolved", "not_registered", "unresolved"})


class ToolTests(HelperBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)
        # HAMCP-676: the mounted configuration is synthetic too.
        mount = patch.object(tool_module.config_files, "read_yaml_path", self.raw_yaml)
        mount.start()
        self.addCleanup(mount.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_helpers_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.call(helper_type="input_boolean")
        self.assertEqual(response["data"]["total"], 3)
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api", "mounted_configuration"],
                          "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(self.yaml_reads, [("input_boolean", (SECRET, ID_SECRET))])
        self.assertEqual(self.yaml_bases, [config_files.DEFAULT_BASES])

    async def test_partial_results_warn(self):
        self.values[REGISTRY] = RuntimeError("synthetic")
        response = await self.call(helper_type="input_boolean")
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._HELPERS_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for arguments in ({}, {"helper_type": needle}, {"helper_type": "zone", needle: 1},
                          {"helper_type": "persons"}, {"helper_type": "zone", "limit": needle},
                          {"helper_type": "template", "include_options": needle}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_helpers_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual((response["error_code"], response["details"]),
                                 (ErrorCode.INVALID_REQUEST.value, {"reason": "invalid_arguments"}))
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_a_helper_cursor_is_bound_to_this_tool(self):
        first = await self.call(helper_type="input_boolean", limit=1)
        cursor = first["data"]["next_cursor"]
        self.assertEqual(tool_module.HELPER_CURSORS.decode(cursor)["o"], 1)
        for other in (tool_module.LABEL_CURSORS, tool_module.CATEGORY_CURSORS, tool_module.GROUP_CURSORS,
                      tool_module.SCENE_CURSORS):
            with self.subTest(other=other.feature), self.assertRaises(GovernanceError):
                other.decode(cursor)
        self.calls.clear()
        response = json.loads(await tool_module.registered_groups_tool().run({"cursor": cursor}))
        self.assertEqual(response["error_code"], ErrorCode.INVALID_CURSOR.value)
        self.assertEqual(self.calls, [])
        second = await self.call(helper_type="input_boolean", limit=1, cursor=cursor)
        self.assertEqual(second["data"]["helpers"][0]["id"], "synthetic_orphan")

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "native_list_policy_allows_read", return_value=False) as allowed:
            response = await self.call(helper_type="zone")
            allowed.assert_called_once_with(HELPERS.name)
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.call(helper_type="zone")
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_helpers_tool()
        self.assertEqual(tool.name, "list_helpers")
        self.assertFalse(tool.parameters["additionalProperties"])
        self.assertEqual(set(tool.parameters["properties"]), {"helper_type", "include_options", "limit", "cursor"})
        self.assertEqual(tool.parameters["required"], ["helper_type"])
        self.assertEqual(tool.parameters["properties"]["helper_type"]["enum"], list(TOOL_TYPES))
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        self.assertIn("Read-only", tool.description)
        self.assertIn("Never creates, changes", tool.description)
        # HAMCP-591 #613 r1: the description says where settings can and cannot be read,
        # and that original_name is set only when resolved.
        description = " ".join(tool.description.split())
        self.assertIn("original_name (the helper's own name, only when resolved; otherwise null)", description)
        # HAMCP-676: person and config-flow helpers are listed here now.
        self.assertNotIn("are not listed here", description)
        self.assertIn("get_helper_settings reads the settings of the input_* types, timer and counter", description)
        self.assertIn("not those of schedule, zone or tag", description)
        # A zone's state attributes carry its coordinates, so "no native read" overclaimed.
        self.assertNotIn("have no native read", description)
        self.assertNotIn("get_helper_settings reads them", description)

    def test_registered_routed_and_cataloged(self):
        name = HELPERS.name
        self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name], routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.native_list_policy_allows_read(name))
        policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("helper_list_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool(name)
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api", "mounted_configuration"],
                          "helper_list_read_v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                         ("none", "helper-list-read-v1", "engineering"))
        self.assertEqual(HELPERS.profile, "helper-list-read-v1")

    def test_cursor_audit_entries(self):
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[HELPERS.name], ("cursor",))
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[HELPERS.name], paging.MAX_CURSOR_CHARS)
        self.assertNotIn(HELPERS.name, tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool(HELPERS.name)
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
            with self.subTest(label), patch.object(routing, "routing_for_tool", return_value=decision):
                self.assertFalse(routing.native_list_policy_allows_read(HELPERS.name))

    def test_the_delegated_twin_stays_routed(self):
        # Named-OKs record: ha_config_list_helpers stays (person and flow helpers).
        self.assertIn("ha_config_list_helpers", upstream_config.PROJECTIONS)
        self.assertIn("ha_config_list_helpers", TWIN_ROWS)

    def test_person_list_is_never_reachable(self):
        # list_helpers never declares ``person`` (HAMCP-645 adds the dedicated
        # ``persons`` read of ``person/list``; no helper-list read is named
        # ``person_list`` and the only ``person/list`` read is ``persons``).
        self.assertNotIn("person_list", core.READS)
        self.assertEqual({read.name for read in core.READS.values() if read.command == "person/list"},
                         {"persons"})


_ENVELOPE = ("excluded", "the Engineering envelope reports success and errors")
# Every key the delegated twin admits (``upstream_reads_9_2_keys.py``) maps
# to a native row field, a native reply key, or a named exclusion.
PARITY = {
    "id": ("field", "id"), "entity_id": ("field", "entity_id"), "name": ("field", "name"),
    "original_name": ("field", "original_name"), "helper_type": ("field", "helper_type"),
    "helpers": ("reply", "helpers"), "count": ("reply", "returned"), "total_count": ("reply", "total"),
    "has_more": ("reply", "has_more"), "limit": ("excluded", "cursor paging: limit is an argument"),
    "offset": ("excluded", "cursor paging replaces offsets"),
    "next_offset": ("excluded", "cursor paging: next_cursor"),
    "warnings": ("reply", "partial_reasons"), "message": _ENVELOPE, "success": _ENVELOPE,
}


class ParityTests(HelperBase):
    async def test_every_twin_key_maps_to_a_native_field_or_a_named_exclusion(self):
        self.assertEqual(set(PARITY), set(TWIN_ROWS["ha_config_list_helpers"].admitted))
        reply = await self.run_list()
        row = reply["helpers"][0]
        for key, (kind, target) in PARITY.items():
            with self.subTest(key):
                if kind == "field":
                    self.assertIn(target, row)
                elif kind == "reply":
                    self.assertIn(target, reply)
                else:
                    self.assertEqual(kind, "excluded")


if __name__ == "__main__":
    unittest.main()
