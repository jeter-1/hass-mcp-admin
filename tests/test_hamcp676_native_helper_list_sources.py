"""HAMCP-676 (release 2.17.0, Builder C B1): ``list_helpers`` lists every helper.

Plan D2 ("nothing lost") moves what the delegated ``ha_config_list_helpers``
listed into the native list: people from ``person/list``, config-flow
helpers from ``config_entries/get`` with the fixed ``type_filter`` helper
(their stored options only with ``include_options``, through the D29
stored-options reader), and YAML helpers from configuration.yaml, its
includes and packages, through the reviewed native reader
``search.config_files.read_native_yaml_path`` on the existing read-only
mount. No new ``.storage`` file is read.

Home Assistant Core 2026.12.0 facts the fixtures model:
``config_entries/get`` with ``type_filter: ["helper"]`` returns only entries
of helper-type integrations (``config_entries.py`` ``config_entries_get``);
a YAML collection item and a storage item may share an id, and Core keeps
both; a helper's or person's entity registry row has ``platform`` = the
domain and ``unique_id`` = the item id; a config-flow helper's entities carry
its ``config_entry_id``; a YAML zone has no id. Everything is synthetic; no
live Home Assistant.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
import sys
import tempfile
import threading
from unittest import mock
from types import MappingProxyType
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_helper_list import (  # noqa: E402
    FLOW_TYPES, HELPER_TYPES, REGISTRY, HelperBase, yaml_result,
)
from tests.test_hamcp591_native_lists import ID_SECRET, SECRET, registry_row  # noqa: E402
from tests.test_hamcp676_core_lease_sends import LeaseGuard  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.native_reads.options_reader import WITHHELD, OptionsRead, StoredOptions  # noqa: E402
from ha_mcp_engineering.search import config_files, flow_helpers  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402

ENTRIES = "config_entries/get"
USER_ID_NEEDLE = "synthetic-user-id-needle"
PICTURE_NEEDLE = "/api/image/serve/synthetic-picture-needle/512x512"
OPTION_NEEDLE = "synthetic-option-needle"
SETTING_NEEDLE = "synthetic-setting-needle"
MTIME = 1765500000.0


def entry(entry_id, domain, title):
    # A config entry as ``config_entries/get`` returns it (``json_fragment``), trimmed.
    return {"entry_id": entry_id, "domain": domain, "title": title, "source": "user", "state": "loaded",
            "supports_options": True, "disabled_by": None, "pref_disable_polling": False}


def flow_registry():
    return [
        registry_row("sensor.synthetic_template", "template", config_entry_id="01SYNTHFLOWB",
                     name="Renamed template", original_name="Synthetic template"),
        registry_row("sensor.synthetic_meter_peak", "utility_meter", config_entry_id="01SYNTHFLOWA",
                     original_name="Synthetic meter peak"),
        registry_row("sensor.synthetic_meter_offpeak", "utility_meter", config_entry_id="01SYNTHFLOWA",
                     original_name="Synthetic meter offpeak"),
        registry_row("person.synthetic_a", "person", unique_id="person_a"),
    ]


def stored_options(*entries, status="read", cause=None, mtime=MTIME):
    return OptionsRead(status, cause, 1 if status == "read" else None, mtime if status == "read" else None,
                       "mount_homeassistant" if status == "read" else None,
                       MappingProxyType({item.entry_id: item for item in entries}), 0)


def options_entry(entry_id, domain, options, *, omitted=False, truncated=False, redacted=0):
    return StoredOptions(entry_id, domain, False, False, None if omitted else options, omitted, truncated,
                         redacted)


class SourceBase(LeaseGuard, HelperBase):
    TOOL = "list_helpers"

    def setUp(self):
        super().setUp()
        self.values["person/list"] = {
            "storage": [{"id": "person_a", "name": "Synthetic A", "user_id": USER_ID_NEEDLE,
                         "picture": PICTURE_NEEDLE, "device_trackers": ["device_tracker.synthetic_a"]}],
            "config": [{"id": "person_b", "name": "Synthetic B", "device_trackers": []}],
        }
        self.values[ENTRIES] = [
            entry("01SYNTHFLOWA", "utility_meter", "Synthetic meter"),
            entry("01SYNTHFLOWB", "template", "Synthetic template"),
            entry("01SYNTHFLOWC", "template", "Synthetic orphan template"),
            entry("01SYNTHFLOWD", "synthetic_custom", "Synthetic custom helper"),
        ]
        self.values[REGISTRY] = self.base_registry + flow_registry()

    def keyed(self, reply):
        return {row["helper_key"]: row for row in reply["helpers"]}

    def source(self, reply, name):
        [record] = [record for record in reply["sources"] if record["source"] == name]
        return record


class PersonTests(SourceBase):
    async def test_people_of_both_lists_are_listed_with_their_source(self):
        reply = await self.run_list(helper_type="person")
        self.assertEqual(self.dispatched(), ["person/list", REGISTRY])
        self.assertEqual(self.yaml_reads, [])
        rows = self.keyed(reply)
        self.assertEqual(list(rows), ["storage:person:person_a", "yaml:person:person_b"])
        self.assertEqual(rows["storage:person:person_a"], {
            "helper_key": "storage:person:person_a", "id": "person_a", "helper_type": "person",
            "source": "storage", "entry_id": None, "entity_id": "person.synthetic_a",
            "entity_ids": ["person.synthetic_a"], "entity_ids_truncated": False,
            "name": "Synthetic A", "original_name": "Synthetic A",
            "entity_status": "resolved", "invalid_fields": []})
        self.assertEqual((rows["yaml:person:person_b"]["source"], rows["yaml:person:person_b"]["entity_status"]),
                         ("yaml", "not_registered"))
        rendered = json.dumps(reply)
        for needle in (USER_ID_NEEDLE, PICTURE_NEEDLE, "device_tracker.synthetic_a"):
            self.assertNotIn(needle, rendered)

    async def test_an_unreadable_person_list_refuses_before_the_registry(self):
        self.values["person/list"] = RuntimeError("synthetic")
        await self.refused("sources_unavailable", helper_type="person")
        self.assertEqual(self.dispatched(), ["person/list"])


class FlowTests(SourceBase):
    async def test_one_flow_domain_lists_its_entries_joined_by_config_entry(self):
        reply = await self.run_list(helper_type="template")
        self.assertEqual(self.calls[0], ("command", {"type": ENTRIES, "type_filter": ["helper"]}))
        self.assertEqual(self.dispatched(), [ENTRIES, REGISTRY])
        self.assertEqual(self.yaml_reads, [])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        rows = self.keyed(reply)
        self.assertEqual(list(rows), ["config_entry:template:01SYNTHFLOWB", "config_entry:template:01SYNTHFLOWC"])
        self.assertEqual(rows["config_entry:template:01SYNTHFLOWB"], {
            "helper_key": "config_entry:template:01SYNTHFLOWB", "id": "01SYNTHFLOWB", "helper_type": "template",
            "source": "config_entry", "entry_id": "01SYNTHFLOWB", "entity_id": "sensor.synthetic_template",
            "entity_ids": ["sensor.synthetic_template"], "entity_ids_truncated": False,
            "name": "Renamed template", "original_name": "Synthetic template", "entity_status": "resolved",
            "invalid_fields": []})
        orphan = rows["config_entry:template:01SYNTHFLOWC"]
        self.assertEqual((orphan["entity_id"], orphan["entity_ids"], orphan["name"], orphan["entity_status"]),
                         (None, [], "Synthetic orphan template", "not_registered"))

    async def test_an_entry_with_several_entities_lists_them_all_and_keeps_its_title(self):
        [row] = (await self.run_list(helper_type="utility_meter"))["helpers"]
        self.assertEqual((row["entity_id"], row["entity_ids"], row["name"], row["original_name"],
                          row["entity_status"]),
                         (None, ["sensor.synthetic_meter_offpeak", "sensor.synthetic_meter_peak"],
                          "Synthetic meter", None, "resolved"))

    async def test_an_entity_list_over_the_cap_is_cut_and_named(self):
        self.values[REGISTRY] += [registry_row(f"sensor.synthetic_extra_{at:04d}", "utility_meter",
                                               config_entry_id="01SYNTHFLOWA")
                                  for at in range(contracts.MAX_MEMBERS)]
        reply = await self.run_list(helper_type="utility_meter")
        [row] = reply["helpers"]
        self.assertEqual((len(row["entity_ids"]), row["entity_ids_truncated"]), (contracts.MAX_MEMBERS, True))
        self.assertIn("member_list_truncated", reply["partial_reasons"])

    async def test_a_custom_helper_domain_is_listed_only_under_all(self):
        self.assertNotIn("synthetic_custom", contracts.HELPER_TYPES)
        rows = self.keyed(await self.run_list(helper_type="all"))
        self.assertEqual(rows["config_entry:synthetic_custom:01SYNTHFLOWD"]["name"], "Synthetic custom helper")
        rows = self.keyed(await self.run_list(helper_type="template"))
        self.assertNotIn("config_entry:synthetic_custom:01SYNTHFLOWD", rows)

    async def test_a_non_text_config_entry_id_makes_every_flow_helper_unresolved(self):
        self.values[REGISTRY].append(registry_row("sensor.synthetic_drift", "template", config_entry_id=5))
        reply = await self.run_list(helper_type="template")
        for row in reply["helpers"]:
            self.assertEqual((row["entity_id"], row["entity_ids"], row["entity_status"], row["invalid_fields"]),
                             (None, None, "unresolved", ["entity_id"]))
        self.assertEqual(reply["completeness"], "partial")

    async def test_a_malformed_domain_drops_the_entry(self):
        self.values[ENTRIES] += [entry("01SYNTHBADA", 5, "Synthetic drifted"),
                                 entry("01SYNTHBADB", "Not A Domain", "Synthetic drifted")]
        reply = await self.run_list(helper_type="all")
        self.assertIn("malformed_rows", reply["partial_reasons"])
        self.assertFalse([key for key in self.keyed(reply) if "01SYNTHBAD" in key])

    async def test_a_non_text_title_is_named(self):
        self.values[ENTRIES][2]["title"] = ["synthetic"]
        row = self.keyed(await self.run_list(helper_type="template"))["config_entry:template:01SYNTHFLOWC"]
        self.assertEqual((row["name"], row["invalid_fields"]), (None, ["name"]))

    async def test_an_unreadable_registry_leaves_flow_helpers_unresolved(self):
        self.values[REGISTRY] = RuntimeError("synthetic")
        reply = await self.run_list(helper_type="template")
        self.assertEqual({row["entity_status"] for row in reply["helpers"]}, {"unresolved"})
        self.assertEqual(reply["partial_reasons"], ["entity_registry_unavailable"])

    async def test_a_dropped_registry_row_leaves_an_unjoined_flow_helper_unresolved(self):
        self.values[REGISTRY].append("synthetic-not-a-row")
        row = self.keyed(await self.run_list(helper_type="template"))["config_entry:template:01SYNTHFLOWC"]
        self.assertEqual((row["entity_ids"], row["entity_status"]), (None, "unresolved"))

    async def test_unreadable_entries_refuse_before_the_registry(self):
        self.values[ENTRIES] = RuntimeError("synthetic")
        await self.refused("sources_unavailable", helper_type="template")
        self.assertEqual(self.dispatched(), [ENTRIES])

    def test_the_flow_types_are_native_search_s_flow_helper_domains(self):
        self.assertEqual(contracts.FLOW_HELPER_TYPES, FLOW_TYPES)
        self.assertEqual(list(contracts.FLOW_HELPER_TYPES), sorted(flow_helpers.FLOW_HELPER_DOMAINS))

    def test_only_the_helper_entries_read_sends_a_type_filter(self):
        self.assertEqual(core.inventory_payload("helper_config_entries"),
                         {"type": "config_entries/get", "type_filter": ["helper"]})
        for name, read in core.READS.items():
            if read.transport == "websocket" and name != "helper_config_entries":
                with self.subTest(name):
                    self.assertEqual(core.inventory_payload(name), {"type": read.command})
        read = core.READS["helper_config_entries"]
        self.assertEqual((read.command, read.requirement, read.attested, read.key),
                         ("config_entries/get", core.BASIC_WEBSOCKET, False, "entry_id"))


class OptionsTests(SourceBase):
    def setUp(self):
        super().setUp()
        self.options_calls = 0
        self.options_result = stored_options(
            options_entry("01SYNTHFLOWB", "template",
                          {"state": "{{ 1 }}", "nested": {"synthetic_withheld": WITHHELD, "list": [OPTION_NEEDLE, WITHHELD]}},
                          redacted=2),
            options_entry("01SYNTHFLOWA", "utility_meter", None, omitted=True))
        self.options_reader = self.read_options

    def read_options(self):
        self.options_calls += 1
        if isinstance(self.options_result, Exception):
            raise self.options_result
        return self.options_result

    async def test_options_are_read_only_when_asked(self):
        reply = await self.run_list(helper_type="template")
        self.assertEqual(self.options_calls, 0)
        self.assertNotIn("options", reply["helpers"][0])
        self.assertNotIn("stored_options", [record["source"] for record in reply["sources"]])

    async def test_a_flow_helper_s_options_are_shown_with_withheld_nodes_null(self):
        reply = await self.run_list(helper_type="all", include_options=True)
        self.assertEqual(self.options_calls, 1)
        rows = self.keyed(reply)
        template = rows["config_entry:template:01SYNTHFLOWB"]
        self.assertEqual({key: template[key] for key in
                          ("options", "options_redacted", "options_truncated", "options_status")},
                         {"options": {"state": "{{ 1 }}", "nested": {"synthetic_withheld": None, "list": [OPTION_NEEDLE, None]}},
                          "options_redacted": 2, "options_truncated": False, "options_status": "read"})
        self.assertEqual(rows["config_entry:utility_meter:01SYNTHFLOWA"]["options_status"], "omitted")
        self.assertEqual(rows["config_entry:template:01SYNTHFLOWC"]["options_status"], "not_stored")
        self.assertEqual(rows["storage:input_boolean:synthetic_flag"]["options_status"], "not_applicable")
        self.assertEqual(rows["storage:input_boolean:synthetic_flag"]["options"], None)
        self.assertTrue({"redacted_by_policy", "truncated_text"} <= set(reply["partial_reasons"]))
        self.assertEqual(self.source(reply, "stored_options"),
                         {"source": "stored_options", "status": "complete", "reason": None, "partial": [],
                          "observed": 2, "observed_at": "2025-12-12T00:40:00Z"})

    async def test_a_failed_or_raising_options_read_is_named(self):
        for result in (stored_options(status="failed", cause="storage_unreadable"), RuntimeError("synthetic"),
                       {"status": "read"}):
            with self.subTest(result=type(result).__name__):
                self.options_result = result
                reply = await self.run_list(helper_type="template", include_options=True)
                self.assertEqual({row["options_status"] for row in reply["helpers"]}, {"not_read"})
                self.assertIn("options_unavailable", reply["partial_reasons"])
                self.assertEqual(self.source(reply, "stored_options")["status"], "unavailable")

    async def test_a_reader_outside_its_contract_shows_nothing(self):
        # The reader never pairs "failed" with a time and entries, or an
        # omitted entry with options; the service does not rely on that.
        failed = OptionsRead("failed", "storage_unreadable", 1, MTIME, "mount_homeassistant",
                             MappingProxyType({"01SYNTHFLOWB": options_entry(
                                 "01SYNTHFLOWB", "template", {"state": OPTION_NEEDLE})}), 0)
        omitted = stored_options(StoredOptions("01SYNTHFLOWB", "template", False, False,
                                               {"state": OPTION_NEEDLE}, True, False, 0))
        for result, status in ((failed, "not_read"), (omitted, "omitted")):
            with self.subTest(status=status):
                self.options_result = result
                reply = await self.run_list(helper_type="template", include_options=True)
                row = self.keyed(reply)["config_entry:template:01SYNTHFLOWB"]
                self.assertEqual((row["options"], row["options_status"]), (None, status))
                self.assertNotIn(OPTION_NEEDLE, json.dumps(reply))

    async def test_no_options_read_without_a_flow_helper_in_scope(self):
        reply = await self.run_list(helper_type="input_boolean", include_options=True)
        self.assertEqual(self.options_calls, 0)
        self.assertEqual({row["options_status"] for row in reply["helpers"]}, {"not_applicable"})
        self.assertNotIn("options_unavailable", reply["partial_reasons"])

    async def test_a_cursor_is_bound_to_the_options_choice(self):
        first = await self.run_list(helper_type="all", include_options=True, limit=1)
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(helper_type="all", limit=1, cursor=first["next_cursor"])
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])


class YamlTests(SourceBase):
    async def test_yaml_helpers_are_listed_by_their_key_and_joined_by_unique_id(self):
        self.yaml["input_boolean"] = yaml_result({
            "synthetic_yaml_flag": {"name": "Synthetic YAML flag", "initial": SETTING_NEEDLE},
            "synthetic_bare": None})
        self.values[REGISTRY].append(registry_row("input_boolean.synthetic_yaml_flag", "input_boolean",
                                                  unique_id="synthetic_yaml_flag"))
        reply = await self.run_list()
        self.assertEqual(self.yaml_reads, [("input_boolean", (SECRET, ID_SECRET))])
        rows = self.keyed(reply)
        self.assertEqual(rows["yaml:input_boolean:synthetic_yaml_flag"], {
            "helper_key": "yaml:input_boolean:synthetic_yaml_flag", "id": "synthetic_yaml_flag",
            "helper_type": "input_boolean", "source": "yaml", "entry_id": None,
            "entity_id": "input_boolean.synthetic_yaml_flag", "entity_ids": ["input_boolean.synthetic_yaml_flag"],
            "entity_ids_truncated": False, "name": "Synthetic YAML flag", "original_name": "Synthetic YAML flag",
            "entity_status": "resolved", "invalid_fields": []})
        bare = rows["yaml:input_boolean:synthetic_bare"]
        self.assertEqual((bare["name"], bare["entity_status"]), (None, "not_registered"))
        self.assertNotIn(SETTING_NEEDLE, json.dumps(reply))
        record = self.source(reply, "configuration_files")
        self.assertEqual({key: record[key] for key in ("status", "reason", "partial", "observed")},
                         {"status": "complete", "reason": None, "partial": [], "observed": 2})

    async def test_a_withheld_name_is_null_and_named(self):
        self.yaml["input_boolean"] = yaml_result({
            "synthetic_marked": {"name": "[REDACTED:credential_key]"},
            "synthetic_whole": "[REDACTED:credential_key]",
            "synthetic_secret": {"name": {"secret_ref": "synthetic_name"}}})
        reply = await self.run_list()
        rows = self.keyed(reply)
        for key in ("synthetic_marked", "synthetic_whole", "synthetic_secret"):
            row = rows[f"yaml:input_boolean:{key}"]
            self.assertEqual((row["name"], row["invalid_fields"]), (None, []))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertNotIn("REDACTED", json.dumps(reply["helpers"]))

    async def test_a_name_of_the_wrong_kind_is_named(self):
        self.yaml["input_boolean"] = yaml_result({"synthetic_numbered": {"name": 5}})
        row = self.keyed(await self.run_list())["yaml:input_boolean:synthetic_numbered"]
        self.assertEqual((row["name"], row["invalid_fields"]), (None, ["name"]))

    async def test_a_malformed_key_item_or_domain_is_dropped(self):
        for value, kept in (({"Not A Slug": {}, "synthetic_ok": {}}, 1), ({"synthetic_list": [1]}, 0),
                            (["synthetic"], 0), ("synthetic", 0)):
            with self.subTest(value=value):
                self.yaml["input_boolean"] = yaml_result(value)
                reply = await self.run_list()
                self.assertEqual(len([key for key in self.keyed(reply) if key.startswith("yaml:")]), kept)
                self.assertIn("malformed_rows", reply["partial_reasons"])

    async def test_a_yaml_zone_is_named_by_its_position(self):
        self.yaml["zone"] = yaml_result([{"name": "Synthetic office", "latitude": 52.987654},
                                         {"name": "Synthetic gym"}])
        reply = await self.run_list(helper_type="zone")
        rows = self.keyed(reply)
        self.assertEqual((rows["yaml:zone:position-00001"]["name"], rows["yaml:zone:position-00002"]["name"]),
                         ("Synthetic office", "Synthetic gym"))
        self.assertNotIn("52.987654", json.dumps(reply))
        self.yaml["zone"] = yaml_result({"name": "Synthetic single"})
        self.assertIn("yaml:zone:position-00001", self.keyed(await self.run_list(helper_type="zone")))
        self.yaml["zone"] = yaml_result([None])
        self.assertIn("malformed_rows", (await self.run_list(helper_type="zone"))["partial_reasons"])

    async def test_an_unread_configuration_keeps_the_storage_helpers(self):
        baseline = [row["helper_key"] for row in (await self.run_list())["helpers"]]
        for result, reason in ((yaml_result(outcome="source_failed", cause="mount_unavailable", found=False),
                                "yaml_file_not_found"),
                               (yaml_result(outcome="source_failed", cause="parse_error", found=False),
                                "yaml_parse_error"),
                               (yaml_result(outcome="source_failed", cause="deadline", found=False),
                                "yaml_read_failed"),
                               (yaml_result({"synthetic_x": {}}, sanitization_failed=True), "yaml_read_failed"),
                               (RuntimeError("synthetic"), "read_failed"), ({"outcome": "read"}, "read_failed")):
            with self.subTest(result=type(result).__name__, reason=reason):
                self.yaml["input_boolean"] = result
                reply = await self.run_list()
                self.assertEqual([row["helper_key"] for row in reply["helpers"]], baseline)
                self.assertEqual(reply["partial_reasons"], ["configuration_files_unavailable"])
                record = self.source(reply, "configuration_files")
                self.assertEqual((record["status"], record["reason"]), ("unavailable", reason))

    async def test_a_malformed_reader_outcome_is_unavailable(self):
        envelope = {"found": True, "value": {"synthetic_x": {}}, "not_read": [], "limitations": []}
        for reply in ((({"success": False, "error_code": "synthetic_unknown_code"}), "failed_or_cancelled", 0),
                      ({"success": "true", "data": envelope}, "success", 1),
                      ({"success": True, "data": [envelope]}, "success", 1),
                      ({"success": True, "data": {**envelope, "not_read": None}}, "success", 1),
                      ({"success": True, "data": {**envelope, "limitations": ("x",)}}, "success", 1),
                      ({"success": True, "data": {**envelope, "not_read": [["outside_mount"]]}}, "success", 1),
                      ({"success": True, "data": envelope}, "success"), [], None):
            with self.subTest(reply=reply):
                async def reader(yaml_path, known_secrets):
                    return reply
                self.yaml_reader = reader
                reply_ = await self.run_list()
                self.assertEqual(reply_["partial_reasons"], ["configuration_files_unavailable"])
                record = self.source(reply_, "configuration_files")
                self.assertEqual((record["status"], record["reason"]), ("unavailable", "read_failed"))

    async def test_a_well_formed_reader_outcome_is_listed(self):
        envelope = {"found": True, "value": {"synthetic_x": {}}, "not_read": [], "limitations": []}

        async def reader(yaml_path, known_secrets):
            return {"success": True, "data": envelope}, "success", 1
        self.yaml_reader = reader
        reply = await self.run_list()
        self.assertIn("yaml:input_boolean:synthetic_x", self.keyed(reply))
        self.assertEqual(reply["partial_reasons"], [])

    async def test_no_domain_read_starts_after_the_phase_deadline(self):
        # Each read takes ``step`` seconds on the phase clock: reads start
        # while less than YAML_PHASE_SECONDS has passed, and every later
        # domain is the failure ``yaml_phase_deadline``.
        for step, started in ((4.0, 3), (5.0, 2), (contracts.YAML_PHASE_SECONDS, 1), (0.0, 10)):
            with self.subTest(step=step):
                now = [100.0]
                self.yaml_clock = lambda: now[0]
                self.yaml_reads.clear()
                self.yaml["counter"] = yaml_result({"synthetic_yaml_counter": {"name": "Synthetic YAML counter"}})
                read = self.yaml_reader

                async def slow(yaml_path, known_secrets, read=read, step=step):
                    now[0] += step
                    return await read(yaml_path, known_secrets)
                self.yaml_reader = slow
                try:
                    reply = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
                finally:
                    self.yaml_reader = read
                self.assertEqual([path for path, _ in self.yaml_reads], list(contracts.YAML_HELPER_TYPES[:started]))
                record = self.source(reply, "configuration_files")
                if started == len(contracts.YAML_HELPER_TYPES):
                    self.assertEqual((record["status"], record["reason"]), ("complete", None))
                    continue
                self.assertEqual((record["status"], record["reason"]), ("partial", "yaml_phase_deadline"))
                self.assertIn("configuration_files_unavailable", reply["partial_reasons"])

    async def test_active_read_has_a_reply_deadline(self):
        # Codex R1-01: a read still running when YAML_PHASE_SECONDS ends is
        # abandoned. Its late result, carrying a canary, never reaches the
        # reply; no later domain is read; the fast domain's helper is kept.
        fast, blocked = contracts.YAML_HELPER_TYPES[:2]
        canary = "synthetic-late-yaml-canary"
        release, finished = threading.Event(), threading.Event()
        self.yaml[fast] = yaml_result({"synthetic_fast": {"name": "Synthetic fast"}})
        raw = self.raw_yaml

        def stalled(*, yaml_path, known_secrets, **reader):
            result = raw(yaml_path=yaml_path, known_secrets=known_secrets, **reader)
            if yaml_path != blocked:
                return result
            try:
                release.wait(5.0)
                return yaml_result({"synthetic_late": {"name": canary}})
            finally:
                finished.set()
        self.raw_yaml = stalled
        # HAMCP-784c: no elapsed bound. The phase clock is stopped, so each
        # domain's wait is armed with the whole phase, exactly; and the reply
        # arrives while the stalled reader is still blocked (it is released
        # only afterwards), so the reply did not wait for it.
        self.yaml_clock = lambda: 100.0
        waits = []

        class Recorded:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            async def wait(self, tasks, *, timeout=None, **options):
                waits.append(timeout)
                return await asyncio.wait(tasks, timeout=timeout, **options)
        try:
            with mock.patch.object(contracts, "YAML_PHASE_SECONDS", 0.3), \
                    mock.patch.object(service, "asyncio", Recorded()):
                reply = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
                replied_while_blocked = not finished.is_set()
        finally:
            release.set()
        self.assertTrue(replied_while_blocked)
        self.assertEqual(waits, [0.3, 0.3])
        self.assertEqual([path for path, _ in self.yaml_reads], [fast, blocked])
        record = self.source(reply, "configuration_files")
        self.assertEqual((record["status"], record["reason"]), ("partial", "yaml_phase_deadline"))
        self.assertIn(f"yaml:{fast}:synthetic_fast", self.keyed(reply))
        self.assertNotIn(canary, json.dumps(reply))
        # The abandoned read completes late; its result is still discarded.
        self.assertTrue(await asyncio.to_thread(finished.wait, 5.0))
        await asyncio.sleep(0)
        self.assertNotIn(canary, json.dumps(reply))
        self.raw_yaml = raw
        self.yaml_reads.clear()
        again = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
        self.assertEqual([path for path, _ in self.yaml_reads], list(contracts.YAML_HELPER_TYPES))
        self.assertIn(f"yaml:{fast}:synthetic_fast", self.keyed(again))
        self.assertNotIn(canary, json.dumps(again))

    async def test_one_raising_domain_keeps_the_other_domains_under_all(self):
        self.yaml["timer"] = RuntimeError("synthetic")
        self.yaml["counter"] = yaml_result({"synthetic_yaml_counter": {"name": "Synthetic YAML counter"}})
        reply = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
        self.assertIn("yaml:counter:synthetic_yaml_counter", self.keyed(reply))
        self.assertIn("configuration_files_unavailable", reply["partial_reasons"])
        record = self.source(reply, "configuration_files")
        self.assertEqual((record["status"], record["reason"], record["observed"]), ("partial", "read_failed", 1))

    async def test_a_file_not_read_is_partial_and_a_package_merge_is_not(self):
        for limitations, not_read, reasons in ((("include_not_read:1",), ("unreadable",), ["configuration_files_partial"]),
                                               ((), ("outside_mount",), ["configuration_files_partial"]),
                                               (("package_merge_shape_inferred",), (), []),
                                               ((), ("secrets_yaml_not_opened",), [])):
            with self.subTest(limitations=limitations, not_read=not_read):
                self.yaml["input_boolean"] = yaml_result({"synthetic_y": {}}, limitations=limitations,
                                                         not_read=not_read)
                self.assertEqual((await self.run_list())["partial_reasons"], reasons)

    async def test_types_without_yaml_read_no_configuration(self):
        for helper_type in ("tag", "person", "template"):
            with self.subTest(helper_type):
                self.yaml_reads.clear()
                reply = await self.run_list(helper_type=helper_type)
                self.assertEqual(self.yaml_reads, [])
                self.assertNotIn("configuration_files", [record["source"] for record in reply["sources"]])

    async def test_one_id_in_storage_and_yaml_joins_neither(self):
        self.yaml["input_boolean"] = yaml_result({"synthetic_flag": {"name": "Synthetic YAML twin"}})
        reply = await self.run_list()
        rows = self.keyed(reply)
        for key in ("storage:input_boolean:synthetic_flag", "yaml:input_boolean:synthetic_flag"):
            row = rows[key]
            self.assertEqual((row["entity_id"], row["entity_ids"], row["entity_status"], row["invalid_fields"]),
                             (None, None, "unresolved", ["entity_id"]))

    async def test_a_real_mount_read_follows_includes_and_packages(self):
        with tempfile.TemporaryDirectory() as mount:
            root = Path(mount)
            (root / "packages").mkdir()
            (root / "configuration.yaml").write_text(
                "homeassistant:\n  packages: !include_dir_named packages\n"
                "input_boolean: !include input_boolean.yaml\n", encoding="utf-8")
            (root / "input_boolean.yaml").write_text(
                "synthetic_included:\n  name: Synthetic included\n"
                "synthetic_secret_name:\n  name: !secret synthetic_name\n", encoding="utf-8")
            (root / "packages" / "synthetic.yaml").write_text(
                "input_boolean:\n  synthetic_packaged:\n    name: Synthetic packaged\n"
                f"    initial: {SETTING_NEEDLE}\n", encoding="utf-8")
            (root / "secrets.yaml").write_text("synthetic_name: synthetic-secret-name-needle\n", encoding="utf-8")

            async def reader(yaml_path, known_secrets):
                self.yaml_reads.append((yaml_path, known_secrets))
                return await config_files.read_native_yaml_path(
                    yaml_path, known_secrets, ((str(root), "mount_homeassistant"),), time.monotonic)
            self.yaml_reader = reader
            reply = await self.run_list()
        rows = self.keyed(reply)
        self.assertEqual(rows["yaml:input_boolean:synthetic_included"]["name"], "Synthetic included")
        self.assertEqual(rows["yaml:input_boolean:synthetic_packaged"]["name"], "Synthetic packaged")
        self.assertIsNone(rows["yaml:input_boolean:synthetic_secret_name"]["name"])
        rendered = json.dumps(reply)
        self.assertNotIn("synthetic-secret-name-needle", rendered)
        self.assertNotIn(SETTING_NEEDLE, rendered)
        self.assertNotIn("configuration_files_unavailable", reply["partial_reasons"])


class AllTests(SourceBase):
    async def test_all_reads_every_source_once(self):
        self.yaml["counter"] = yaml_result({"synthetic_yaml_counter": {"name": "Synthetic YAML counter"}})
        reply = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
        self.assertEqual(sorted(self.dispatched()),
                         sorted([*(f"{t}/list" for t in HELPER_TYPES), "person/list", ENTRIES, REGISTRY]))
        self.assertEqual([path for path, _ in self.yaml_reads], list(contracts.YAML_HELPER_TYPES))
        keys = [row["helper_key"] for row in reply["helpers"]]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual({key.split(":", 1)[0] for key in keys}, {"storage", "yaml", "config_entry"})
        self.assertIn("yaml:counter:synthetic_yaml_counter", keys)
        self.assertIn("config_entry:utility_meter:01SYNTHFLOWA", keys)
        self.assertIn("storage:person:person_a", keys)
        # The storage join still works on the whole-row registry read.
        self.assertEqual(self.keyed(reply)["storage:input_boolean:synthetic_flag"]["entity_id"],
                         "input_boolean.synthetic_renamed")

    async def test_an_unreadable_list_is_a_partial_reason_under_all(self):
        self.values["timer/list"] = RuntimeError("synthetic")
        self.values[ENTRIES] = RuntimeError("synthetic")
        reply = await self.run_list(helper_type="all", limit=contracts.MAX_LIMIT)
        self.assertIn("helper_source_unavailable", reply["partial_reasons"])
        keys = [row["helper_key"] for row in reply["helpers"]]
        self.assertFalse([key for key in keys if key.startswith(("storage:timer:", "config_entry:"))])
        self.assertIn("storage:counter:synthetic_counter_a", keys)

    async def test_every_list_unreadable_refuses(self):
        for name in (*(f"{t}/list" for t in HELPER_TYPES), "person/list", ENTRIES):
            self.values[name] = RuntimeError("synthetic")
        await self.refused("sources_unavailable", helper_type="all")
        self.assertNotIn(REGISTRY, self.dispatched())
        self.assertEqual(self.yaml_reads, [])

    def test_each_type_declares_only_its_reads(self):
        for helper_type in HELPER_TYPES:
            self.assertEqual(contracts.helper_reads(helper_type), (f"{helper_type}_list", "entity_registry"))
        self.assertEqual(contracts.helper_reads("person"), ("persons", "entity_registry"))
        for helper_type in FLOW_TYPES:
            self.assertEqual(contracts.helper_reads(helper_type), ("helper_config_entries", "entity_registry_rows"))
        self.assertEqual(contracts.helper_reads("all"), (*(f"{t}_list" for t in HELPER_TYPES), "persons",
                                                         "helper_config_entries", "entity_registry_rows"))
        with self.assertRaises(ValueError):
            contracts.helper_reads("synthetic_custom")


SECRET_FILE_NEEDLES = ("secret-file-needle", "secret-file-include-needle", "Synthetic Resolved Plain Name")
INLINE_NEEDLES = ("inline-url-password-needle", "synthetic-url-user", "c3ludGhldGljLXNpZ25hdHVyZS1uZWVkbGU",
                  "inline-password-needle", SECRET)


class SecretLeakTests(SourceBase):
    """A ``!secret`` value, an inline secret-shaped value and an ``!include``
    that resolves to ``secrets.yaml`` never leave ``list_helpers`` (2.17.0
    architect, B1). Every read is a real ``config_files.read_native_yaml_path``
    of a temporary mount, never a fake result. The synthetic ``secrets.yaml`` also
    holds a helper-shaped mapping, so a reader that opened it would list a
    row the projection keeps."""

    SECRETS = ("synthetic_name: secret-file-needle\n"
               "synthetic_plain_name: Synthetic Resolved Plain Name\n"
               "secret_helper:\n  name: secret-file-include-needle\n")

    async def list_mount(self, files, links=()):
        opened = []
        real_open = os.open

        def tracking(path, *args, **kwargs):
            opened.append(os.path.realpath(os.fsdecode(path)))
            return real_open(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as mount:
            root = Path(mount)
            for name, text in {**files, "secrets.yaml": self.SECRETS}.items():
                (root / name).write_text(text, encoding="utf-8")
            for link, target in links:
                (root / link).symlink_to(target)

            async def reader(yaml_path, known_secrets):
                self.yaml_reads.append((yaml_path, known_secrets))
                return await config_files.read_native_yaml_path(
                    yaml_path, known_secrets, ((str(root), "mount_homeassistant"),), time.monotonic)
            self.yaml_reader = reader
            with mock.patch.object(os, "open", tracking):
                reply = await self.run_list(helper_type="all")
            secrets_path = os.path.realpath(root / "secrets.yaml")
        self.assertTrue(self.yaml_reads)
        self.assertNotIn(secrets_path, opened)
        rendered = json.dumps(reply)
        for needle in SECRET_FILE_NEEDLES + INLINE_NEEDLES:
            self.assertNotIn(needle, rendered)
        return reply

    async def test_a_secret_reference_is_named_never_resolved(self):
        reply = await self.list_mount({
            "configuration.yaml": "input_boolean:\n  synthetic_ref:\n    name: !secret synthetic_name\n"})
        row = self.keyed(reply)["yaml:input_boolean:synthetic_ref"]
        self.assertIsNone(row["name"])
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_plain_secret_value_is_never_resolved(self):
        """The secret's value is plain text the value sanitizer lets through,
        so only the reader's non-resolution of ``!secret`` keeps it out."""
        reply = await self.list_mount({
            "configuration.yaml": "input_boolean:\n  synthetic_plain_ref:\n    name: !secret synthetic_plain_name\n"})
        self.assertIsNone(self.keyed(reply)["yaml:input_boolean:synthetic_plain_ref"]["name"])
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_inline_secret_shaped_values_never_leave(self):
        reply = await self.list_mount({
            "configuration.yaml": "input_boolean: !include input_boolean.yaml\n",
            "input_boolean.yaml": (
                f"synthetic_known:\n  name: Synthetic {SECRET} name\n"
                "synthetic_url:\n  name: https://synthetic-url-user:inline-url-password-needle@example.invalid/x\n"
                "synthetic_jwt:\n  name: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ."
                "c3ludGhldGljLXNpZ25hdHVyZS1uZWVkbGU\n"
                "synthetic_setting:\n  name: Synthetic setting\n  password: inline-password-needle\n")})
        rows = self.keyed(reply)
        for key in ("synthetic_known", "synthetic_url", "synthetic_jwt"):
            self.assertIsNone(rows[f"yaml:input_boolean:{key}"]["name"], key)
        self.assertEqual(rows["yaml:input_boolean:synthetic_setting"]["name"], "Synthetic setting")
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_an_include_of_secrets_yaml_is_never_opened(self):
        reply = await self.list_mount({
            "configuration.yaml": ("input_text: !include secrets.yaml\n"
                                   "input_number: !include synthetic_link.yaml\n"
                                   "input_select:\n  synthetic_included_name:\n    name: !include secrets.yaml\n")},
            links=(("synthetic_link.yaml", "secrets.yaml"),))
        rows = self.keyed(reply)
        self.assertFalse([key for key in rows if key.endswith(":secret_helper")])
        self.assertIsNone(rows["yaml:input_select:synthetic_included_name"]["name"])
        self.assertIn("configuration_files_partial", reply["partial_reasons"])


class ReaderBoundaryTests(unittest.TestCase):
    """The native reads reach YAML only through the reviewed native reader
    (2.17.0 architect ruling): no native-read module names the raw path
    reader or the search body reader, even in text."""

    RAW_READERS = re.compile(r"\b(?:read_yaml_path|read_bodies)\b")
    ENGINE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"

    def test_no_native_read_module_names_a_raw_reader(self):
        files = sorted((self.ENGINE / "native_reads").rglob("*.py")) + [self.ENGINE / "tools" / "native_reads.py"]
        self.assertGreater(len(files), 5)
        for path in files:
            with self.subTest(path=path.relative_to(self.ENGINE).as_posix()):
                self.assertIsNone(self.RAW_READERS.search(path.read_text(encoding="utf-8")))

    def test_the_helper_list_reads_through_the_native_reader(self):
        self.assertIs(tool_module.config_files.read_native_yaml_path, config_files.read_native_yaml_path)
        source = (self.ENGINE / "tools" / "native_reads.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("config_files.read_native_yaml_path("), 1)


if __name__ == "__main__":
    unittest.main()
