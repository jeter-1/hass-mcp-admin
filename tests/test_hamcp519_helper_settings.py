"""HAMCP-519: read-only storage helper settings (``get_helper_settings``).

Release 2.11.0 Lane C GO, 2026-11-27 (Josh's decisions, as relayed by the
architect): an ``input_text`` initial value is reported as presence and
length only; the other initial values are returned; the reply pages with the
PC-1 cursor. Fixtures model the Home Assistant Core 2026.11.3 storage
collection rows (``input_*/list``, ``timer/list`` and ``counter/list``) and
``config/entity_registry/list``. Everything is synthetic; no live Home
Assistant.

HAMCP-551 (2.12.0 decision sheet item B3, approved by Josh as relayed by the
architect, 2026-11-28): ``timer`` and ``counter`` helpers are read too, and the
default selection includes them (option A). ``schedule`` stays out.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import capabilities, paging  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.helper_settings import contracts, service  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search import configs, engine, subcalls  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from ha_mcp_engineering.tools import helper_settings as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
SECRET = "synthetic-known-secret-519-token"
TEXT_INITIAL = "synthetic-initial-text-needle"
INPUT_DOMAINS = ("input_boolean", "input_number", "input_select", "input_text", "input_datetime",
                 "input_button")
# HAMCP-551: written out, not derived, so a narrowed table fails here.
ALL_DOMAINS = (*INPUT_DOMAINS, "timer", "counter")
BUDGET = 60_000 - paging.ENVELOPE_RESERVE_CHARS


def registry_row(entity_id, platform, unique_id, **values):
    return {"area_id": None, "categories": {}, "config_entry_id": None, "config_subentry_id": None,
            "created_at": 1.0, "device_id": None, "disabled_by": None, "entity_category": None,
            "entity_id": entity_id, "hidden_by": None, "icon": None, "id": "01JSYNTHETIC" + entity_id,
            "labels": [], "modified_at": 1.0, "name": None, "next_name_part": None, "options": {},
            "original_name": None, "platform": platform, "translation_key": None,
            "unique_id": unique_id, **values}


# Core 2026.11.3 storage fields of each collection (the CREATE/STORAGE_FIELDS
# of components/<domain>/__init__.py), with ``id`` added by the collection. A
# websocket-created timer stores ``duration`` as ``H:MM:SS`` (HAMCP-551).
def helpers():
    return {
        "input_boolean": [{"id": "synthetic_guest", "name": "Synthetic guest", "icon": "mdi:account",
                           "initial": True}],
        "input_number": [{"id": "synthetic_level", "name": "Synthetic level", "icon": None, "initial": 20.5,
                          "min": 0, "max": 100.0, "step": 0.5, "mode": "slider",
                          "unit_of_measurement": "%", "device_class": None}],
        "input_select": [{"id": "synthetic_mode", "name": "Synthetic mode", "icon": None, "initial": "b",
                          "options": ["a", "b", "c"]}],
        "input_text": [{"id": "synthetic_note", "name": "Synthetic note", "icon": None,
                        "initial": TEXT_INITIAL, "min": 0, "max": 100, "mode": "text", "pattern": None,
                        "unit_of_measurement": None}],
        "input_datetime": [{"id": "synthetic_alarm", "name": "Synthetic alarm", "icon": None,
                            "has_date": False, "has_time": True, "initial": "07:30:00"}],
        "input_button": [{"id": "synthetic_press", "name": "Synthetic press", "icon": "mdi:gesture-tap"}],
        "timer": [{"id": "synthetic_timer_a", "name": "Synthetic timer", "icon": "mdi:timer",
                   "duration": "0:05:00", "restore": False}],
        "counter": [{"id": "synthetic_count_a", "name": "Synthetic counter", "icon": None, "initial": 0,
                     "minimum": None, "maximum": 10, "step": 1, "restore": True}],
    }


def values_for(collections):
    registry = [registry_row(f"{domain}.{row['id']}", domain, row["id"])
                for domain, rows in collections.items() for row in rows if type(row) is dict and "id" in row]
    return {"config/entity_registry/list": registry,
            **{f"{domain}/list": rows for domain, rows in collections.items()}}


class SyntheticCore:
    def __init__(self):
        self.unavailable: set[str] = set()
        self.generation = 7
        self.current_observation = SimpleNamespace(version="2026.11.3")
        self.route_calls: list[tuple[str, ...]] = []

    def route_status(self, requirements):
        self.route_calls.append(requirements)
        return {"available": bool(requirements) and not set(requirements) & self.unavailable,
                "disposition": "admitted", "reason_codes": [], "generation": self.generation}


class SyntheticRest:
    def __init__(self, calls):
        self.calls = calls

    async def request(self, method, path, **kwargs):
        self.calls.append(("rest", method, str(path)))
        raise AssertionError("helper settings dispatch no REST read")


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
        raise AssertionError("helper settings dispatch no batch read")


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.collections = helpers()
        self.values = values_for(self.collections)
        self.calls: list = []
        self.rest = SyntheticRest(self.calls)
        self.socket = SyntheticWebSocket(self.values, self.calls)
        self.core = SyntheticCore()
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        self.telemetry.caller_id = "synthetic_authenticated_caller"
        self.authorized = True
        self.telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.codec = CursorCodec(contracts.NAME)

    def factory(self, reads):
        return CoreReadSession(self.rest, self.socket, self.core, reads, clock=lambda: NOW)

    def set_rows(self, domain, rows):
        self.values[f"{domain}/list"] = rows

    async def report(self, budget=BUDGET, **arguments):
        request = contracts.validate_arguments(arguments)
        return await service.report(request, session_factory=self.factory, known_secrets=(SECRET,),
                                    codec=self.codec, budget=budget)

    def commands(self):
        return [call[1]["type"] for call in self.calls if call[0] == "command"]

    def by_key(self, reply):
        return {row["helper_key"]: row for row in reply["helpers"]}

    def assertRefused(self, reason, error):
        self.assertIsInstance(error.exception, contracts.HelperSettingsError)
        self.assertEqual(error.exception.details, {"reason": reason})


class ProjectionTests(Base):
    async def test_every_domain_is_projected_with_its_entity_id(self):
        reply = await self.report()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("helper-settings-v1", "complete", []))
        self.assertEqual(reply["domains"], list(ALL_DOMAINS))
        self.assertEqual((reply["unavailable_domains"], reply["coverage"]), ([], "storage_collections_only"))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (8, 8, False, None))
        rows = self.by_key(reply)
        self.assertEqual(list(rows), sorted(rows))
        for domain, [stored] in self.collections.items():
            row = rows[f"{domain}/{stored['id']}"]
            self.assertEqual((row["domain"], row["id"], row["entity_id"], row["entity_id_status"],
                              row["name"], row["icon"], row["invalid_fields"]),
                             (domain, stored["id"], f"{domain}.{stored['id']}", "resolved",
                              stored["name"], stored["icon"], []))
        self.assertEqual(rows["input_boolean/synthetic_guest"]["initial"], {"present": True, "value": True})
        self.assertEqual(rows["input_boolean/synthetic_guest"]["settings"], {})
        self.assertEqual(rows["input_number/synthetic_level"]["initial"], {"present": True, "value": 20.5})
        self.assertEqual(rows["input_number/synthetic_level"]["settings"], {
            "min": 0, "max": 100.0, "step": 0.5, "mode": "slider", "unit_of_measurement": "%",
            "device_class": None})
        self.assertEqual(rows["input_select/synthetic_mode"]["initial"], {"present": True, "value": "b"})
        self.assertEqual(rows["input_select/synthetic_mode"]["settings"], {
            "options_total": 3, "options_truncated": False, "options": ["a", "b", "c"]})
        self.assertEqual(rows["input_text/synthetic_note"]["settings"], {
            "min": 0, "max": 100, "mode": "text", "pattern": None, "unit_of_measurement": None})
        self.assertEqual(rows["input_datetime/synthetic_alarm"]["initial"],
                         {"present": True, "value": "07:30:00"})
        self.assertEqual(rows["input_datetime/synthetic_alarm"]["settings"],
                         {"has_date": False, "has_time": True})
        self.assertIsNone(rows["input_button/synthetic_press"]["initial"])
        self.assertEqual(rows["input_button/synthetic_press"]["settings"], {})
        self.assertIsNone(rows["timer/synthetic_timer_a"]["initial"])
        self.assertEqual(rows["timer/synthetic_timer_a"]["settings"], {"duration": "0:05:00", "restore": False})
        self.assertEqual(rows["counter/synthetic_count_a"]["initial"], {"present": True, "value": 0})
        self.assertEqual(rows["counter/synthetic_count_a"]["settings"],
                         {"minimum": None, "maximum": 10, "step": 1, "restore": True})
        self.assertEqual([source["source"] for source in reply["sources"]],
                         ["entity_registry", *(f"{domain}_list" for domain in ALL_DOMAINS)])
        self.assertTrue(all(source["status"] == "complete" for source in reply["sources"]))

    async def test_text_initial_is_presence_and_length_only(self):
        reply = await self.report()
        row = self.by_key(reply)["input_text/synthetic_note"]
        self.assertEqual(row["initial"], {"present": True, "length": len(TEXT_INITIAL)})
        self.assertNotIn(TEXT_INITIAL, json.dumps(reply))

    async def test_absent_or_null_initial_is_not_present_and_not_drift(self):
        self.collections["input_text"][0].pop("initial")
        self.collections["input_select"][0]["initial"] = None
        self.set_rows("input_text", self.collections["input_text"])
        self.set_rows("input_select", self.collections["input_select"])
        rows = self.by_key(await self.report())
        self.assertEqual(rows["input_text/synthetic_note"]["initial"], {"present": False, "length": None})
        self.assertEqual(rows["input_select/synthetic_mode"]["initial"], {"present": False, "value": None})
        self.assertEqual(rows["input_text/synthetic_note"]["invalid_fields"], [])

    async def test_unknown_stored_keys_are_never_returned(self):
        self.collections["input_boolean"][0]["synthetic_extra_key"] = "synthetic-extra-needle"
        self.set_rows("input_boolean", self.collections["input_boolean"])
        reply = await self.report()
        self.assertNotIn("synthetic-extra-needle", json.dumps(reply))
        self.assertEqual(reply["completeness"], "complete")

    async def test_field_drift_is_partial_and_withholds_the_value(self):
        number = self.collections["input_number"][0]
        number.update(min="0", step=float("inf"))
        self.collections["input_select"][0]["options"] = ["a", 1]
        self.collections["input_text"][0]["initial"] = 12
        self.collections["input_boolean"][0]["initial"] = "on"
        self.collections["input_datetime"][0]["has_time"] = "yes"
        self.collections["input_button"][0]["icon"] = 5
        for domain, rows in self.collections.items():
            self.set_rows(domain, rows)
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
        rows = self.by_key(reply)
        level = rows["input_number/synthetic_level"]
        self.assertEqual(level["invalid_fields"], ["min", "step"])
        self.assertEqual((level["settings"]["min"], level["settings"]["step"], level["settings"]["max"]),
                         (None, None, 100.0))
        self.assertEqual(rows["input_select/synthetic_mode"]["settings"]["options"], None)
        self.assertEqual(rows["input_select/synthetic_mode"]["invalid_fields"], ["options"])
        self.assertEqual(rows["input_text/synthetic_note"]["initial"], {"present": True, "length": None})
        self.assertEqual(rows["input_text/synthetic_note"]["invalid_fields"], ["initial"])
        self.assertEqual(rows["input_boolean/synthetic_guest"]["initial"], {"present": True, "value": None})
        self.assertEqual(rows["input_datetime/synthetic_alarm"]["invalid_fields"], ["has_time"])
        self.assertEqual((rows["input_button/synthetic_press"]["icon"],
                          rows["input_button/synthetic_press"]["invalid_fields"]), (None, ["icon"]))

    async def test_bool_is_not_a_number_and_name_drift_is_reported(self):
        self.collections["input_number"][0]["max"] = True
        self.collections["input_boolean"][0]["name"] = 7
        for domain in ("input_number", "input_boolean"):
            self.set_rows(domain, self.collections[domain])
        reply = await self.report()
        rows = self.by_key(reply)
        self.assertEqual(rows["input_number/synthetic_level"]["invalid_fields"], ["max"])
        self.assertEqual((rows["input_boolean/synthetic_guest"]["name"],
                          rows["input_boolean/synthetic_guest"]["invalid_fields"]), (None, ["name"]))
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_options_are_capped_with_their_total(self):
        options = [f"option_{index:03d}" for index in range(150)]
        self.collections["input_select"][0]["options"] = options
        self.set_rows("input_select", self.collections["input_select"])
        reply = await self.report()
        settings = self.by_key(reply)["input_select/synthetic_mode"]["settings"]
        self.assertEqual(settings["options"], options[:contracts.MAX_OPTIONS])
        self.assertEqual((settings["options_total"], settings["options_truncated"]), (150, True))
        self.assertEqual(reply["partial_reasons"], ["options_truncated"])

    async def test_malformed_and_duplicate_rows_are_reported(self):
        # The shared Core read keeps the first row of a duplicated id and
        # drops the rest; the result is partial with duplicate_rows.
        good = self.collections["input_boolean"][0]
        self.set_rows("input_boolean", [good, {"name": "no id"}, "not a row",
                                        {"id": "synthetic_twin", "name": "One"},
                                        {"id": "synthetic_twin", "name": "Two"}])
        reply = await self.report(domains=["input_boolean"])
        self.assertEqual([(row["helper_key"], row["name"]) for row in reply["helpers"]],
                         [("input_boolean/synthetic_guest", "Synthetic guest"),
                          ("input_boolean/synthetic_twin", "One")])
        self.assertEqual(set(reply["partial_reasons"]), {"malformed_rows", "duplicate_rows"})
        self.assertNotIn("Two", json.dumps(reply["helpers"]))
        self.assertEqual(reply["completeness"], "partial")


class EntityIdTests(Base):
    async def test_not_registered_when_the_registry_is_complete(self):
        self.values["config/entity_registry/list"] = []
        reply = await self.report(domains=["input_boolean"])
        self.assertEqual((reply["helpers"][0]["entity_id"], reply["helpers"][0]["entity_id_status"]),
                         (None, "not_registered"))
        self.assertEqual(reply["completeness"], "complete")

    async def test_unresolved_when_the_registry_is_partial(self):
        self.values["config/entity_registry/list"] = [
            {"platform": "input_boolean"},
            registry_row("input_number.synthetic_level", "input_number", "synthetic_level")]
        reply = await self.report(domains=["input_boolean"])
        self.assertEqual(reply["helpers"][0]["entity_id_status"], "unresolved")
        self.assertIn("malformed_rows", reply["partial_reasons"])

    async def test_unresolved_when_the_registry_is_unavailable(self):
        self.values["config/entity_registry/list"] = RuntimeError("synthetic-registry-needle")
        reply = await self.report()
        self.assertEqual({row["entity_id_status"] for row in reply["helpers"]}, {"unresolved"})
        self.assertEqual({row["entity_id"] for row in reply["helpers"]}, {None})
        self.assertEqual(reply["partial_reasons"], ["entity_registry_unavailable"])
        self.assertNotIn("synthetic-registry-needle", json.dumps(reply))

    async def test_two_registry_entries_for_one_helper_are_ambiguous(self):
        self.values["config/entity_registry/list"] = [
            registry_row("input_boolean.synthetic_guest", "input_boolean", "synthetic_guest"),
            registry_row("input_boolean.synthetic_guest_2", "input_boolean", "synthetic_guest")]
        reply = await self.report(domains=["input_boolean"])
        self.assertEqual((reply["helpers"][0]["entity_id"], reply["helpers"][0]["entity_id_status"]),
                         (None, "ambiguous"))

    async def test_other_platforms_and_mismatched_domains_never_match(self):
        self.values["config/entity_registry/list"] = [
            registry_row("switch.synthetic_guest", "input_boolean", "synthetic_guest"),
            registry_row("input_boolean.synthetic_other", "template", "synthetic_guest")]
        reply = await self.report(domains=["input_boolean"])
        self.assertEqual(reply["helpers"][0]["entity_id_status"], "not_registered")


class SourceTests(Base):
    async def test_some_collections_unavailable_is_partial(self):
        self.values["input_select/list"] = RuntimeError("synthetic-source-needle")
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["partial_reasons"], reply["unavailable_domains"]),
                         ("partial", ["source_unavailable"], ["input_select"]))
        self.assertNotIn("input_select/synthetic_mode", self.by_key(reply))
        self.assertEqual(reply["total"], 7)
        self.assertNotIn("synthetic-source-needle", json.dumps(reply))

    async def test_every_selected_collection_unavailable_refuses(self):
        for domain in ("input_text", "input_number"):
            self.values[f"{domain}/list"] = RuntimeError("synthetic")
        with self.assertRaises(contracts.HelperSettingsError) as error:
            await self.report(domains=["input_text", "input_number"])
        self.assertRefused("sources_unavailable", error)

    async def test_oversized_collection_is_unavailable(self):
        self.set_rows("input_button", [{"id": f"b{index}", "name": "B"} for index in range(core.MAX_ITEMS + 1)])
        reply = await self.report()
        self.assertEqual(reply["unavailable_domains"], ["input_button"])
        source = next(item for item in reply["sources"] if item["source"] == "input_button_list")
        self.assertEqual((source["status"], source["reason"]), ("unavailable", "inventory_bound_exceeded"))

    async def test_only_the_declared_reads_are_dispatched(self):
        await self.report()
        self.assertEqual(self.commands(), ["config/entity_registry/list",
                                           *(f"{domain}/list" for domain in ALL_DOMAINS)])
        self.assertTrue(all(call[0] == "command" for call in self.calls))
        self.assertTrue(all(set(call[1]) == {"type"} for call in self.calls))
        self.calls.clear()
        await self.report(domains=["input_datetime", "input_boolean"])
        self.assertEqual(self.commands(), ["config/entity_registry/list", "input_boolean/list",
                                           "input_datetime/list"])
        self.assertEqual(self.core.route_calls[-1], ("core.basic_websocket_read", "core.non_device_registry_read"))

    def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        request = contracts.validate_arguments({})
        reads = contracts.reads_for(request)
        self.assertEqual(reads, ("entity_registry", *(f"{domain}_list" for domain in ALL_DOMAINS)))
        self.assertTrue(all(name in core.READS and core.READS[name].shape == "rows" for name in reads))
        self.assertEqual(core.requirements_for(reads), contracts.CORE_REQUIREMENTS)
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["get_helper_settings"], contracts.CORE_REQUIREMENTS)


class AuthorityTests(Base):
    async def assertRefusedBeforeDispatch(self, reason="authority_unavailable", **arguments):
        with self.assertRaises(contracts.HelperSettingsError) as error:
            await self.report(**arguments)
        self.assertRefused(reason, error)
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        self.core.unavailable = {"core.non_device_registry_read"}
        await self.assertRefusedBeforeDispatch()
        self.core.unavailable = {"core.basic_websocket_read"}
        await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(command):
            if command == "input_number/list":
                self.core.generation += 1
        self.socket.hook = bump
        with self.assertRaises(contracts.HelperSettingsError) as error:
            await self.report()
        self.assertRefused("authority_unavailable", error)
        self.assertNotIn("input_select/list", self.commands())


class SanitizationTests(Base):
    async def test_known_secret_is_redacted_and_counted(self):
        self.collections["input_boolean"][0]["name"] = f"Guest {SECRET}"
        self.set_rows("input_boolean", self.collections["input_boolean"])
        reply = await self.report()
        rendered = json.dumps(reply)
        self.assertNotIn(SECRET, rendered)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)

    async def test_secret_in_an_id_never_reaches_the_identity(self):
        self.set_rows("input_button", [{"id": SECRET, "name": "Synthetic"}])
        reply = await self.report(domains=["input_button"])
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["helpers"][0]["helper_key"], f"input_button/{reply['helpers'][0]['id']}")

    async def test_two_ids_the_sanitizer_makes_equal_are_dropped(self):
        self.set_rows("input_button", [{"id": f"{SECRET}a", "name": "A"}, {"id": f"{SECRET}b", "name": "B"},
                                       {"id": "plain", "name": "C"}])
        original = service.sanitize_untrusted_data

        # The id pass maps both secret-bearing ids to one sanitized id.
        def collapsing(value, **kwargs):
            if type(value) is str and SECRET in value:
                value = "same"
            return original(value, **kwargs)
        with patch.object(service, "sanitize_untrusted_data", collapsing):
            reply = await self.report(domains=["input_button"])
        self.assertEqual([row["helper_key"] for row in reply["helpers"]], ["input_button/plain"])
        self.assertIn("duplicate_rows", reply["partial_reasons"])

    async def test_an_id_redaction_counts_only_on_the_page_that_returns_it(self):
        rows = [{"id": f"synthetic_{index:02d}", "name": f"B{index}"} for index in range(12)]
        self.set_rows("input_button", [*rows, {"id": f"zz_{SECRET}", "name": "Last"}])
        pages, cursor = [], ""
        while True:
            reply = await self.report(domains=["input_button"], limit=5, cursor=cursor)
            pages.append(reply)
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual([len(page["helpers"]) for page in pages], [5, 5, 3])
        for page in pages[:2]:
            self.assertEqual(page["completeness"], "complete")
            self.assertEqual(page["partial_reasons"], [])
            self.assertEqual(page["redaction"], {"redacted_field_count": 0, "categories": [],
                                                 "truncated_field_count": 0})
        last = pages[-1]
        self.assertNotIn(SECRET, json.dumps(last))
        self.assertTrue(last["helpers"][-1]["helper_key"].startswith("input_button/zz_"))
        self.assertIn("redacted_by_policy", last["partial_reasons"])
        self.assertEqual(last["redaction"]["redacted_field_count"], 1)

    async def test_a_row_the_size_budget_leaves_for_the_next_page_is_not_counted(self):
        rows = [{"id": f"synthetic_{index:02d}", "name": "N" * 200} for index in range(4)]
        rows.append({"id": "synthetic_04", "name": f"Last {SECRET}"})
        self.set_rows("input_button", rows)
        first = await self.report(domains=["input_button"], limit=5, budget=2_500)
        self.assertEqual(first["page_limit_reason"], "response_size_limit")
        self.assertNotIn("input_button/synthetic_04", [row["helper_key"] for row in first["helpers"]])
        self.assertEqual(first["redaction"]["redacted_field_count"], 0)
        self.assertNotIn("redacted_by_policy", first["partial_reasons"])

    async def test_an_omitted_oversized_row_counts_only_its_id(self):
        options = [f"{index:03d}" + "o" * 900 for index in range(contracts.MAX_OPTIONS)]
        self.set_rows("input_select", [
            {"id": "aa_plain", "name": "Plain", "options": ["a"]},
            {"id": f"bb_{SECRET}", "name": f"Big {SECRET}", "options": options},
        ])
        reply = await self.report(domains=["input_select"])
        self.assertEqual([row["helper_key"] for row in reply["helpers"]], ["input_select/aa_plain"])
        self.assertEqual(len(reply["omitted_ids"]), 1)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_long_text_is_truncated_and_counted(self):
        self.collections["input_text"][0]["pattern"] = "p" * 2000
        self.set_rows("input_text", self.collections["input_text"])
        reply = await self.report()
        pattern = self.by_key(reply)["input_text/synthetic_note"]["settings"]["pattern"]
        self.assertLess(len(pattern), 2000)
        self.assertIn("truncated_text", reply["partial_reasons"])
        self.assertGreaterEqual(reply["redaction"]["truncated_field_count"], 1)

    async def test_failed_sanitization_refuses(self):
        failed = SimpleNamespace(failed_closed=True, value=None, redacted_field_count=0,
                                 truncated_field_count=0, redaction_categories=())
        with patch.object(service, "sanitize_untrusted_data", return_value=failed), \
                self.assertRaises(contracts.HelperSettingsError) as error:
            await self.report()
        self.assertRefused("sanitization_failed", error)


class PagingTests(Base):
    def setUp(self):
        super().setUp()
        self.set_rows("input_button", [{"id": f"synthetic_{index:02d}", "name": f"B{index}"}
                                       for index in range(25)])

    async def test_cursor_walk_returns_every_helper_once(self):
        keys, cursor, pages = [], "", 0
        while True:
            reply = await self.report(domains=["input_button"], limit=10, cursor=cursor)
            pages += 1
            keys += [row["helper_key"] for row in reply["helpers"]]
            self.assertEqual(reply["total"], 25)
            if not reply["has_more"]:
                self.assertIsNone(reply["next_cursor"])
                break
            self.assertEqual(reply["page_limit_reason"], "limit")
            cursor = reply["next_cursor"]
        self.assertEqual(pages, 3)
        self.assertEqual(keys, sorted(f"input_button/synthetic_{index:02d}" for index in range(25)))

    async def test_changed_helper_set_refuses_the_cursor(self):
        first = await self.report(domains=["input_button"], limit=10)
        self.values["input_button/list"].append({"id": "synthetic_new", "name": "New"})
        with self.assertRaises(GovernanceError) as error:
            await self.report(domains=["input_button"], limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_cursor_for_other_domains_is_refused_before_any_read(self):
        first = await self.report(domains=["input_button"], limit=10)
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.report(limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.INVALID_CURSOR, "query_mismatch"))
        self.assertEqual(self.calls, [])

    async def test_tampered_cursor_is_refused_before_any_read(self):
        first = await self.report(domains=["input_button"], limit=10)
        self.calls.clear()
        cursor = first["next_cursor"]
        # HAMCP-591: change one signature character (``+ "AA"`` was a no-op
        # about once in 1024 runs); the last stays canonical.
        tampered = cursor[:-2] + ("B" if cursor[-2] != "B" else "C") + cursor[-1]
        with self.assertRaises(GovernanceError) as error:
            await self.report(domains=["input_button"], cursor=tampered)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_small_budget_pages_by_size_and_too_small_refuses(self):
        reply = await self.report(domains=["input_button"], limit=25, budget=3_000)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 3_000)
        with self.assertRaises(GovernanceError) as error:
            await self.report(domains=["input_button"], budget=800)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")


class RowReasonPagingTests(Base):
    """HAMCP-543: ``field_drift`` and ``options_truncated`` belong to a row.

    A page carries them only for a row it returns or names in
    ``omitted_ids``; a row the size budget leaves for a later page reports
    them there, and no page loses them.
    """

    ROW_REASONS = ("field_drift", "options_truncated")

    def fillers(self, count):
        # ``synthetic_mode_f..`` sorts after ``_aa`` and before ``_zz``.
        return [{"id": f"synthetic_mode_f{index:02d}", "name": "N" * 200, "options": ["a"]}
                for index in range(count)]

    async def walk(self, **arguments):
        pages, cursor = [], ""
        while True:
            reply = await self.report(domains=["input_select"], cursor=cursor, **arguments)
            self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), arguments.get("budget", BUDGET))
            pages.append(reply)
            if not reply["has_more"]:
                return pages
            cursor = reply["next_cursor"]

    def shown(self, page):
        return {row["helper_key"] for row in page["helpers"]} | set(page.get("omitted_ids", ()))

    def assertReasonsFollowRows(self, pages, flagged):
        # ``flagged``: helper_key -> the row reasons it must raise.
        seen = set()
        for number, page in enumerate(pages):
            expected = set().union(*(flagged[key] for key in self.shown(page) if key in flagged))
            with self.subTest(page=number):
                self.assertEqual(set(page["partial_reasons"]), expected)
                self.assertEqual(page["completeness"], "partial" if expected else "complete")
            seen |= self.shown(page) & set(flagged)
        self.assertEqual(seen, set(flagged))

    async def assertDeferredRowKeepsItsReason(self, flagged_row, reason):
        self.set_rows("input_select", [*self.fillers(5), flagged_row])
        key = f"input_select/{flagged_row['id']}"
        pages = await self.walk(limit=10, budget=2_500)
        first = pages[0]
        # Page 1's window held the flagged row; the size budget deferred it.
        self.assertEqual(first["total"], 6)
        self.assertEqual(first["page_limit_reason"], "response_size_limit")
        self.assertNotIn(key, self.shown(first))
        self.assertNotIn(reason, first["partial_reasons"])
        self.assertEqual(first["completeness"], "complete")
        holding = [page for page in pages if key in self.shown(page)]
        self.assertEqual(len(holding), 1)
        self.assertIn(reason, holding[0]["partial_reasons"])
        self.assertReasonsFollowRows(pages, {key: {reason}})

    async def test_deferred_field_drift_row_reports_on_the_page_that_holds_it(self):
        await self.assertDeferredRowKeepsItsReason(
            {"id": "synthetic_mode_zz", "name": "Drift", "options": ["a", 1]}, "field_drift")

    async def test_deferred_options_truncated_row_reports_on_the_page_that_holds_it(self):
        options = [f"o{index:03d}" for index in range(contracts.MAX_OPTIONS + 20)]
        await self.assertDeferredRowKeepsItsReason(
            {"id": "synthetic_mode_zz", "name": "Long", "options": options}, "options_truncated")

    async def test_the_page_holding_a_flagged_row_carries_its_reason_and_later_pages_do_not(self):
        options = [f"o{index:03d}" for index in range(contracts.MAX_OPTIONS + 20)]
        self.set_rows("input_select", [
            {"id": "synthetic_mode_aa", "name": "Drift", "icon": 5, "options": options},
            *self.fillers(5)])
        pages = await self.walk(limit=10, budget=2_500)
        self.assertGreater(len(pages), 1)
        first = self.by_key(pages[0])
        self.assertEqual(first["input_select/synthetic_mode_aa"]["invalid_fields"], ["icon"])
        self.assertEqual(pages[0]["partial_reasons"], ["field_drift", "options_truncated"])
        self.assertReasonsFollowRows(pages, {"input_select/synthetic_mode_aa": set(self.ROW_REASONS)})

    async def test_an_omitted_oversized_row_keeps_its_reasons_on_the_page_that_names_it(self):
        big = [f"{index:03d}" + "o" * 900 for index in range(contracts.MAX_OPTIONS + 20)]
        self.set_rows("input_select", [
            {"id": "synthetic_mode_aa", "name": "Plain", "options": ["a"]},
            {"id": "synthetic_mode_bb", "name": "Big", "icon": 5, "options": big},
            {"id": "synthetic_mode_cc", "name": "Plain", "options": ["a"]}])
        pages = await self.walk(limit=2)
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0]["omitted_ids"], ["input_select/synthetic_mode_bb"])
        self.assertEqual(pages[0]["partial_reasons"], ["field_drift", "options_truncated"])
        self.assertEqual([row["helper_key"] for row in pages[1]["helpers"]], ["input_select/synthetic_mode_cc"])
        self.assertReasonsFollowRows(pages, {"input_select/synthetic_mode_bb": set(self.ROW_REASONS)})

    async def test_deferred_name_drift_row_reports_on_the_page_that_holds_it(self):
        # The list read flags a non-string ``name`` too; that flag is the row's.
        await self.assertDeferredRowKeepsItsReason(
            {"id": "synthetic_mode_zz", "name": 7, "options": ["a"]}, "field_drift")
        pages = await self.walk(limit=10, budget=2_500)
        holding = [self.by_key(page) for page in pages if "input_select/synthetic_mode_zz" in self.shown(page)]
        self.assertIn("name", holding[0]["input_select/synthetic_mode_zz"]["invalid_fields"])

    async def test_name_drift_stays_on_its_own_page_in_either_order(self):
        for drift_id, plain_id in (("synthetic_mode_bb", "synthetic_mode_aa"),
                                   ("synthetic_mode_aa", "synthetic_mode_bb")):
            with self.subTest(drift=drift_id):
                self.set_rows("input_select", [{"id": plain_id, "name": "Plain", "options": ["a"]},
                                               {"id": drift_id, "name": 7, "options": ["a"]}])
                pages = await self.walk(limit=1)
                self.assertEqual(len(pages), 2)
                key = f"input_select/{drift_id}"
                for page in pages:
                    rows = self.by_key(page)
                    if key in rows:
                        self.assertEqual(rows[key]["invalid_fields"], ["name"])
                        self.assertEqual(page["partial_reasons"], ["field_drift"])
                    else:
                        self.assertEqual((page["completeness"], page["partial_reasons"]), ("complete", []))
                self.assertReasonsFollowRows(pages, {key: {"field_drift"}})

    async def test_entity_registry_field_drift_is_still_request_wide(self):
        # HAMCP-543 R1-F2: left request-wide; a registry row is not a helper row.
        self.values["config/entity_registry/list"] = [
            registry_row("input_select.synthetic_drift", "input_select", "synthetic_other", labels=5)]
        self.set_rows("input_select", [{"id": "synthetic_mode_aa", "name": "Plain", "options": ["a"]},
                                       {"id": "synthetic_mode_bb", "name": "Plain", "options": ["a"]}])
        pages = await self.walk(limit=1)
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertIn("field_drift", page["partial_reasons"])

    async def test_rows_without_drift_or_truncation_raise_no_row_reason_on_any_page(self):
        self.set_rows("input_select", [*self.fillers(5),
                                       {"id": "synthetic_mode_zz", "name": "Plain", "options": ["a", "b"]}])
        for arguments in ({"limit": 10, "budget": 2_500}, {"limit": 2}, {}):
            with self.subTest(arguments=arguments):
                pages = await self.walk(**arguments)
                self.assertEqual(sum(len(page["helpers"]) for page in pages), 6)
                self.assertReasonsFollowRows(pages, {})


class HelperDomainTableTests(unittest.TestCase):
    """HAMCP-551: every selectable domain is one closed, declared read."""

    def test_every_domain_has_every_table_entry(self):
        self.assertEqual(contracts.DOMAINS, ALL_DOMAINS)
        self.assertEqual(core.HELPER_SETTINGS_DOMAINS, ALL_DOMAINS)
        self.assertEqual(set(contracts.LIST_READS), set(ALL_DOMAINS))
        self.assertEqual(set(contracts.SETTINGS_FIELDS), set(ALL_DOMAINS))
        self.assertEqual(set(contracts.INITIAL_KINDS), set(ALL_DOMAINS))
        # HAMCP-591: the native list tools' rows are the only other whole rows
        # (schedule_list, zone_list and tag_list: list_helpers only, Q-A).
        self.assertEqual(core.WHOLE_ROWS, frozenset({*(f"{domain}_list" for domain in ALL_DOMAINS),
                                                     "label_rows", "state_rows", "category_rows",
                                                     "schedule_list", "zone_list", "tag_list",
                                                     # HAMCP-645: the config-entry, log-level,
                                                     # flow-progress and registry-row reads.
                                                     "config_entries", "log_levels", "config_flows",
                                                     "entity_registry_rows",
                                                     # HAMCP-676: list_helpers' config-flow helpers.
                                                     "helper_config_entries"}))
        for domain in ALL_DOMAINS:
            name = contracts.LIST_READS[domain]
            with self.subTest(domain=domain):
                self.assertEqual(name, f"{domain}_list")
                read = core.READS[name]
                self.assertEqual((read.name, read.transport, read.command, read.requirement, read.attested,
                                  read.shape, read.key, read.argument),
                                 (name, "websocket", f"{domain}/list", core.BASIC_WEBSOCKET, False, "rows",
                                  "id", None))
                self.assertEqual(dict(core.ROW_FIELDS[name]), {"name": core.STR})
                self.assertIn(name, core.WHOLE_ROWS)
                self.assertNotIn(name, core.BATCH_READS)
                self.assertNotIn(name, core.OPTIONAL_FIELDS)
        self.assertEqual(contracts.INITIAL_KINDS["timer"], None)
        self.assertEqual(contracts.INITIAL_KINDS["counter"], contracts.INT)
        self.assertEqual(dict(contracts.SETTINGS_FIELDS["timer"]),
                         {"duration": contracts.STR, "restore": contracts.BOOL})
        self.assertEqual(dict(contracts.SETTINGS_FIELDS["counter"]),
                         {"minimum": contracts.OPTIONAL_INT, "maximum": contracts.OPTIONAL_INT,
                          "step": contracts.INT, "restore": contracts.BOOL})

    def test_schedule_has_no_settings_read(self):
        # HAMCP-591 (Q-A) added schedule_list, zone_list and tag_list for
        # list_helpers only; this report never declares them.
        self.assertEqual({read.command for name, read in core.READS.items() if name.endswith("_list")},
                         {f"{domain}/list" for domain in (*ALL_DOMAINS, "schedule", "zone", "tag")})
        for domain in ("schedule", "zone", "tag", "input_schedule"):
            with self.subTest(domain=domain):
                self.assertNotIn(domain, contracts.DOMAINS)
                self.assertNotIn(domain, contracts.LIST_READS)
                self.assertNotIn(f"{domain}_list", set(contracts.LIST_READS.values()))
        self.assertNotIn("input_schedule_list", core.READS)
        self.assertNotIn("input_schedule/list", {read.command for read in core.READS.values()})

    def test_every_field_kind_is_one_the_projection_checks(self):
        kinds = {kind for fields in contracts.SETTINGS_FIELDS.values() for kind in fields.values()}
        kinds |= {kind for kind in contracts.INITIAL_KINDS.values() if kind is not None}
        self.assertIn(contracts.OPTIONAL_INT, kinds)
        for kind in sorted(kinds):
            for value in (None, True, 0, 1.5, "s", ["s"], {}):
                with self.subTest(kind=kind, value=value):
                    self.assertIs(type(service._kind_valid(kind, value)), bool)
        # An int or null; never a bool, a float or a string.
        self.assertEqual([service._kind_valid(contracts.OPTIONAL_INT, value)
                          for value in (None, 0, -3, 7, True, False, 1.0, "1")],
                         [True, True, True, True, False, False, False, False])
        with self.assertRaises(AssertionError):
            service._kind_valid("synthetic-kind", 1)

    def test_public_enum_and_description_follow_the_domains(self):
        tool = tool_module.registered_tool()
        [array] = [item for item in tool.parameters["properties"]["domains"]["anyOf"]
                   if item.get("type") == "array"]
        self.assertEqual(array["items"]["enum"], list(ALL_DOMAINS))
        self.assertEqual((array["minItems"], array["maxItems"]), (1, len(ALL_DOMAINS)))
        description = " ".join(tool.description.split())
        for text in ("input_button, timer and counter helpers", "timer duration and restore",
                     "counter minimum, maximum, step and restore", "not its current count",
                     "A timer's duration is its configured length, not the time remaining",
                     "presence and length only", "YAML"):
            with self.subTest(text=text):
                self.assertIn(text, description)
        self.assertNotIn("schedule", description)

    def test_every_read_is_declared_non_admin_and_write_free(self):
        reads = contracts.reads_for(contracts.validate_arguments({}))
        self.assertEqual(reads, ("entity_registry", *(f"{domain}_list" for domain in ALL_DOMAINS)))
        for name in reads:
            read = core.READS[name]
            with self.subTest(read=name):
                # The non-admin Core profiles; the helper lists are not attested.
                self.assertIn(read.requirement, (core.BASIC_WEBSOCKET, core.NON_DEVICE_REGISTRY))
                self.assertEqual((read.transport, read.shape, read.argument), ("websocket", "rows", None))
                self.assertRegex(read.command, r"\A[a-z_/]+/list\Z")
        self.assertEqual(core.requirements_for(reads), contracts.CORE_REQUIREMENTS)
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS["get_helper_settings"], contracts.CORE_REQUIREMENTS)


class NativeSearchUnchangedTests(unittest.TestCase):
    """HAMCP-551: native search still reads only the six ``input_*`` lists."""

    def test_native_search_never_reads_timer_or_counter(self):
        self.assertEqual(core.INPUT_DOMAINS, INPUT_DOMAINS)
        self.assertEqual(configs._HELPER_LISTS, tuple(f"{domain}_list" for domain in INPUT_DOMAINS))
        self.assertEqual(subcalls.STORAGE_HELPER_TYPES, frozenset(INPUT_DOMAINS))
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("synthetic", "timer.synthetic_timer_a"):
                    request = configs.ConfigRequest(query, False, types, 10, 0)
                    reads |= set(configs.reads_for(request)) | set(engine.reads_for(None, request))
        self.assertEqual({name for name in reads if name.endswith("_list")},
                         {f"{domain}_list" for domain in INPUT_DOMAINS})
        self.assertFalse(reads & {"timer_list", "counter_list"})


ABSENT = object()


class TimerCounterTests(Base):
    """HAMCP-551: stored timer and counter settings."""

    def row(self, domain, **changes):
        row = {**helpers()[domain][0], **changes}
        return {key: value for key, value in row.items() if value is not ABSENT}

    async def test_timer_and_counter_rows_project_their_stored_settings(self):
        reply = await self.report(domains=["counter", "timer"])
        self.assertEqual(reply["domains"], ["timer", "counter"])
        self.assertEqual((reply["completeness"], reply["partial_reasons"], reply["total"]), ("complete", [], 2))
        self.assertEqual(reply["helpers"], [
            {"helper_key": "counter/synthetic_count_a", "domain": "counter", "id": "synthetic_count_a",
             "entity_id": "counter.synthetic_count_a", "entity_id_status": "resolved",
             "name": "Synthetic counter", "icon": None, "initial": {"present": True, "value": 0},
             "settings": {"minimum": None, "maximum": 10, "step": 1, "restore": True}, "invalid_fields": []},
            {"helper_key": "timer/synthetic_timer_a", "domain": "timer", "id": "synthetic_timer_a",
             "entity_id": "timer.synthetic_timer_a", "entity_id_status": "resolved",
             "name": "Synthetic timer", "icon": "mdi:timer", "initial": None,
             "settings": {"duration": "0:05:00", "restore": False}, "invalid_fields": []},
        ])

    async def test_counter_bounds_and_step_accept_every_core_value(self):
        # ``cv.positive_int`` allows 0; bounds and the reset value may be negative.
        for changes in ({"minimum": -5, "maximum": 5, "step": 0, "initial": -2},
                        {"minimum": 0, "maximum": None, "restore": False}):
            row = self.row("counter", **changes)
            self.set_rows("counter", [row])
            reply = await self.report(domains=["counter"])
            [helper] = reply["helpers"]
            with self.subTest(changes=changes):
                self.assertEqual((reply["completeness"], helper["invalid_fields"]), ("complete", []))
                self.assertEqual(helper["settings"],
                                 {key: row[key] for key in ("minimum", "maximum", "step", "restore")})
                self.assertEqual(helper["initial"], {"present": True, "value": row["initial"]})

    async def test_null_or_absent_fields_are_not_drift(self):
        self.set_rows("counter", [self.row("counter", minimum=None, maximum=ABSENT, step=ABSENT, initial=None)])
        self.set_rows("timer", [self.row("timer", duration=ABSENT)])
        reply = await self.report(domains=["timer", "counter"])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))
        rows = self.by_key(reply)
        counter, timer = rows["counter/synthetic_count_a"], rows["timer/synthetic_timer_a"]
        self.assertEqual(counter["settings"], {"minimum": None, "maximum": None, "step": None, "restore": True})
        self.assertEqual(counter["initial"], {"present": False, "value": None})
        self.assertEqual(timer["settings"], {"duration": None, "restore": False})
        self.assertEqual((counter["invalid_fields"], timer["invalid_fields"]), ([], []))

    async def test_field_drift_withholds_the_value(self):
        cases = (
            ("timer", "duration", 300), ("timer", "duration", None), ("timer", "duration", {"minutes": 5}),
            ("timer", "restore", "yes"),
            ("counter", "minimum", True), ("counter", "maximum", False), ("counter", "maximum", 1.5),
            ("counter", "minimum", "1"), ("counter", "step", True), ("counter", "step", None),
            ("counter", "step", 1.0), ("counter", "restore", 1), ("counter", "initial", True),
            ("counter", "initial", 2.0),
        )
        for domain, field, value in cases:
            row = self.row(domain, **{field: value})
            self.set_rows(domain, [row])
            reply = await self.report(domains=[domain])
            [helper] = reply["helpers"]
            with self.subTest(domain=domain, field=field, value=value):
                self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
                self.assertEqual(helper["invalid_fields"], [field])
                if field == "initial":
                    self.assertEqual(helper["initial"], {"present": True, "value": None})
                else:
                    self.assertIsNone(helper["settings"][field])
                kept = {key: row[key] for key in contracts.SETTINGS_FIELDS[domain] if key != field}
                self.assertEqual({key: helper["settings"][key] for key in kept}, kept)
                self.assertNotIn("minutes", json.dumps(reply))

    async def test_unknown_stored_keys_are_ignored(self):
        for domain in ("timer", "counter"):
            self.set_rows(domain, [self.row(domain, synthetic_extra_key="synthetic-extra-needle",
                                            finishes_at="synthetic-extra-needle")])
        reply = await self.report(domains=["timer", "counter"])
        self.assertNotIn("synthetic-extra-needle", json.dumps(reply))
        self.assertEqual(reply["completeness"], "complete")
        for helper in reply["helpers"]:
            with self.subTest(domain=helper["domain"]):
                self.assertEqual(set(helper["settings"]), set(contracts.SETTINGS_FIELDS[helper["domain"]]))

    async def test_entity_ids_resolve_only_from_their_own_platform(self):
        self.values["config/entity_registry/list"] = [
            registry_row("timer.synthetic_timer_a", "timer", "synthetic_timer_a"),
            # A row whose entity_id is not in its platform's domain never matches.
            registry_row("timer.synthetic_count_a", "counter", "synthetic_count_a"),
            registry_row("counter.synthetic_timer_a", "timer", "synthetic_timer_a"),
            registry_row("schedule.synthetic_count_a", "schedule", "synthetic_count_a"),
        ]
        rows = self.by_key(await self.report(domains=["timer", "counter"]))
        self.assertEqual((rows["timer/synthetic_timer_a"]["entity_id"],
                          rows["timer/synthetic_timer_a"]["entity_id_status"]),
                         ("timer.synthetic_timer_a", "resolved"))
        self.assertEqual((rows["counter/synthetic_count_a"]["entity_id"],
                          rows["counter/synthetic_count_a"]["entity_id_status"]), (None, "not_registered"))
        self.values["config/entity_registry/list"] = [
            registry_row("counter.synthetic_count_a", "counter", "synthetic_count_a"),
            registry_row("counter.synthetic_count_a_2", "counter", "synthetic_count_a")]
        rows = self.by_key(await self.report(domains=["counter"]))
        self.assertEqual(rows["counter/synthetic_count_a"]["entity_id_status"], "ambiguous")

    async def test_mixed_domain_paging_and_cursor(self):
        self.set_rows("timer", [{"id": f"synthetic_timer_{index}", "name": "T", "duration": "0:01:00",
                                 "restore": False} for index in range(3)])
        self.set_rows("counter", [{"id": f"synthetic_count_{index}", "name": "C", "initial": index, "step": 1,
                                   "restore": True} for index in range(3)])
        self.set_rows("input_button", [{"id": f"synthetic_press_{index}", "name": "B"} for index in range(2)])
        domains = ["timer", "input_button", "counter"]
        keys, sizes, cursor = [], [], ""
        while True:
            reply = await self.report(domains=domains, limit=3, cursor=cursor)
            self.assertEqual(reply["domains"], ["input_button", "timer", "counter"])
            self.assertEqual((reply["total"], reply["completeness"]), (8, "complete"))
            sizes.append(len(reply["helpers"]))
            keys += [row["helper_key"] for row in reply["helpers"]]
            if not reply["has_more"]:
                self.assertIsNone(reply["next_cursor"])
                break
            cursor = reply["next_cursor"]
        self.assertEqual(sizes, [3, 3, 2])
        self.assertEqual(keys, sorted([*(f"timer/synthetic_timer_{index}" for index in range(3)),
                                       *(f"counter/synthetic_count_{index}" for index in range(3)),
                                       *(f"input_button/synthetic_press_{index}" for index in range(2))]))
        # The same set in another caller order is the same query.
        first = await self.report(domains=["counter", "input_button", "timer"], limit=3)
        second = await self.report(domains=domains, limit=3, cursor=first["next_cursor"])
        self.assertEqual([row["helper_key"] for row in second["helpers"]], keys[3:6])
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.report(domains=["timer"], limit=3, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.INVALID_CURSOR, "query_mismatch"))
        self.assertEqual(self.calls, [])
        self.values["counter/list"].append({"id": "synthetic_count_new", "name": "New"})
        with self.assertRaises(GovernanceError) as error:
            await self.report(domains=domains, limit=3, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_selected_domains_dispatch_only_their_lists(self):
        for domains, lists in ((["timer"], ["timer/list"]), (["counter"], ["counter/list"]),
                               (["counter", "input_text"], ["input_text/list", "counter/list"])):
            self.calls.clear()
            await self.report(domains=domains)
            with self.subTest(domains=domains):
                self.assertEqual(self.commands(), ["config/entity_registry/list", *lists])
                self.assertEqual(self.core.route_calls[-1], (core.BASIC_WEBSOCKET, core.NON_DEVICE_REGISTRY))
                # The session declares only the selected lists, never the rest.
                self.assertEqual(contracts.reads_for(contracts.validate_arguments({"domains": domains})),
                                 ("entity_registry", *(command.replace("/", "_") for command in lists)))

    async def test_default_selection_dispatches_all_eight_lists(self):
        reply = await self.report()
        self.assertEqual(reply["domains"], list(ALL_DOMAINS))
        self.assertEqual(self.commands(), [
            "config/entity_registry/list", "input_boolean/list", "input_number/list", "input_select/list",
            "input_text/list", "input_datetime/list", "input_button/list", "timer/list", "counter/list"])

    async def test_an_unavailable_timer_list_is_partial_and_the_others_are_returned(self):
        self.values["timer/list"] = RuntimeError("synthetic-timer-needle")
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["partial_reasons"], reply["unavailable_domains"]),
                         ("partial", ["source_unavailable"], ["timer"]))
        self.assertEqual(reply["total"], 7)
        rows = self.by_key(reply)
        self.assertNotIn("timer/synthetic_timer_a", rows)
        self.assertEqual(rows["counter/synthetic_count_a"]["settings"]["maximum"], 10)
        source = next(item for item in reply["sources"] if item["source"] == "timer_list")
        self.assertEqual(source["status"], "unavailable")
        self.assertNotIn("synthetic-timer-needle", json.dumps(reply))
        self.values["counter/list"] = RuntimeError("synthetic")
        with self.assertRaises(contracts.HelperSettingsError) as error:
            await self.report(domains=["timer", "counter"])
        self.assertRefused("sources_unavailable", error)

    async def test_malformed_and_duplicate_rows_are_reported(self):
        self.set_rows("counter", [self.row("counter"), {"name": "no id"}, ["not", "a", "row"],
                                  {"id": "synthetic_count_twin", "name": "One", "step": 1},
                                  {"id": "synthetic_count_twin", "name": "Two", "step": 2}])
        self.set_rows("timer", [{"id": "synthetic_timer_b", "duration": "0:01:00", "restore": False}])
        reply = await self.report(domains=["timer", "counter"])
        self.assertEqual([(row["helper_key"], row["name"]) for row in reply["helpers"]],
                         [("counter/synthetic_count_a", "Synthetic counter"),
                          ("counter/synthetic_count_twin", "One"), ("timer/synthetic_timer_b", None)])
        self.assertEqual(self.by_key(reply)["timer/synthetic_timer_b"]["invalid_fields"], ["name"])
        self.assertEqual(set(reply["partial_reasons"]), {"malformed_rows", "duplicate_rows", "field_drift"})
        self.assertNotIn("Two", json.dumps(reply["helpers"]))

    async def test_undeclared_reads_are_refused_by_the_session(self):
        session = self.factory(("entity_registry", "input_boolean_list"))
        for name in ("timer_list", "counter_list", "schedule_list"):
            with self.subTest(name=name), self.assertRaises(core.CoreReadError) as error:
                await session.inventory(name)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})
        self.assertEqual(self.calls, [])
        # ``person_list`` is not a Core read (a never-sent command).
        for reads in (("entity_registry", "person_list"), ("timer_list", "timer_list")):
            with self.subTest(reads=reads), self.assertRaises(core.CoreReadError) as error:
                self.factory(reads)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})
        self.assertEqual(self.calls, [])


class ArgumentTests(unittest.TestCase):
    def test_defaults_and_canonical_domain_order(self):
        request = contracts.validate_arguments({})
        self.assertEqual((request.domains, request.limit, request.cursor), (ALL_DOMAINS, 100, ""))
        request = contracts.validate_arguments({"domains": ["input_text", "input_boolean"]})
        self.assertEqual(request.domains, ("input_boolean", "input_text"))

    def test_invalid_arguments_are_refused(self):
        for arguments in (
            [], {"entity_id": "x"}, {"domains": []}, {"domains": ["input_text", "input_text"]},
            {"domains": ["switch"]}, {"domains": "input_text"}, {"domains": list(ALL_DOMAINS) + ["x"]},
            # HAMCP-551: schedule stays out; names are exact; no repeats.
            {"domains": ["schedule"]}, {"domains": ["timer", "schedule"]}, {"domains": ["Timer"]},
            {"domains": ["counter "]}, {"domains": ["timer", "counter", "timer"]},
            {"domains": [*ALL_DOMAINS, "timer"]},
            {"limit": 0}, {"limit": 201}, {"limit": True}, {"limit": "10"}, {"limit": 1.0},
            {"cursor": 5}, {"cursor": "c" * (paging.MAX_CURSOR_CHARS + 1)},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(contracts.HelperSettingsError) as error:
                contracts.validate_arguments(arguments)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})
            self.assertEqual(error.exception.code, ErrorCode.INVALID_REQUEST)

    def test_closed_error_reasons(self):
        self.assertEqual(contracts.HelperSettingsError("not a reason").details,
                         {"reason": "sources_unavailable"})
        self.assertEqual(contracts.HelperSettingsError("authority_unavailable").code,
                         ErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(contracts.HelperSettingsError("sources_unavailable").code,
                         ErrorCode.ANALYSIS_UNAVAILABLE)


class ToolTests(Base):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory, known_secrets=(SECRET,))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def call(self, **arguments):
        return json.loads(await tool_module.registered_tool().run(arguments))

    async def test_success_envelope(self):
        response = await self.call(domains=["input_text"])
        data = response["data"]
        self.assertEqual(data["helpers"][0]["initial"], {"present": True, "length": len(TEXT_INITIAL)})
        self.assertEqual({key: response["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"], "fallback": "none",
                          "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual(response["warnings"], [])
        self.assertEqual(self.telemetry.result_status, "success")

    async def test_partial_result_warns(self):
        self.values["input_select/list"] = RuntimeError("synthetic")
        response = await self.call()
        self.assertEqual(response["metadata"]["completeness"], "partial")
        self.assertEqual(response["warnings"], [tool_module._PARTIAL])
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "synthetic-argument-needle"
        for arguments in ({"domains": [needle]}, {needle: 1}, {"limit": 0}, {"cursor": needle * 200},
                          {"limit": True}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value)
                self.assertEqual(response["details"], {"reason": "invalid_arguments"})
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_schedule_is_refused_and_not_reflected(self):
        for arguments in ({"domains": ["schedule"]}, {"domains": ["timer", "schedule"]},
                          {"domains": [*ALL_DOMAINS, "schedule"]}):
            with self.subTest(arguments=arguments):
                rendered = await tool_module.registered_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual((response["error_code"], response["details"]),
                                 (ErrorCode.INVALID_REQUEST.value, {"reason": "invalid_arguments"}))
                self.assertNotIn("schedule", rendered)
        self.assertEqual(self.calls, [])

    async def test_default_tool_call_reads_all_eight_lists(self):
        response = await self.call()
        self.assertEqual(response["data"]["domains"], list(ALL_DOMAINS))
        self.assertEqual(response["data"]["total"], 8)
        self.assertEqual(self.commands(), ["config/entity_registry/list",
                                           *(f"{domain}/list" for domain in ALL_DOMAINS)])

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "helper_settings_policy_allows_read", return_value=False):
            response = await self.call()
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.call()
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])

    async def test_cursor_walk_through_the_tool(self):
        self.set_rows("input_button", [{"id": f"synthetic_{index:02d}", "name": "B"} for index in range(5)])
        first = (await self.call(domains=["input_button"], limit=3))["data"]
        second = (await self.call(domains=["input_button"], limit=3, cursor=first["next_cursor"]))["data"]
        self.assertEqual(len(first["helpers"]) + len(second["helpers"]), 5)
        self.assertFalse(second["has_more"])


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_tool()
        self.assertEqual(tool.name, "get_helper_settings")
        self.assertFalse(tool.parameters["additionalProperties"])
        self.assertEqual(set(tool.parameters["properties"]), {"domains", "limit", "cursor"})
        self.assertEqual(tool.parameters.get("required", []), [])
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.openWorldHint),
                         (True, False, False))
        self.assertIn("presence and length only", tool.description)
        self.assertIn("YAML", tool.description)

    def test_registered_routed_and_cataloged(self):
        self.assertIn("get_helper_settings", tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY["get_helper_settings"],
                         routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.helper_settings_policy_allows_read())
        policy = routing.ANALYTICAL_PROVIDER_POLICIES["get_helper_settings"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                         ("helper_settings_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool("get_helper_settings")
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"], entry["direct_write_allowed"],
                          entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "helper_settings_read_v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "get_helper_settings"]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"]),
                         ("none", "helper-settings-read-v1"))

    def test_published_prose_names_every_settings_only_collection(self):
        # HAMCP-551: the matrix row and route scope name each collection read
        # only get_helper_settings makes; the ha_search scope names none.
        self.assertTrue(core.SETTINGS_ONLY_DOMAINS)
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "get_helper_settings"]
        scope = routing.ANALYTICAL_PROVIDER_POLICIES["get_helper_settings"]["scope"]
        search_scope = routing.ANALYTICAL_PROVIDER_POLICIES["ha_search"]["scope"]
        for domain in core.SETTINGS_ONLY_DOMAINS:
            with self.subTest(domain):
                self.assertIn(domain, matrix["required_semantics"])
                self.assertIn(f"{domain}/list", matrix["security_justification"])
                self.assertIn(f"{domain}/list", scope)
                self.assertNotIn(domain, search_scope)

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool("get_helper_settings")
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
                self.assertFalse(routing.helper_settings_policy_allows_read())
                routed.assert_called_once_with("get_helper_settings")
        with patch.object(routing, "routing_for_tool", return_value=allowed) as routed:
            self.assertTrue(routing.helper_settings_policy_allows_read())
            routed.assert_called_once_with("get_helper_settings")

    def test_no_write_or_delegated_reachability(self):
        # Only CoreReadSession.inventory reaches Home Assistant.
        forbidden = {"call_service", "command", "command_batch", "request", "batch", "execute", "dispatch"}
        for path in (PACKAGE / "helper_settings/service.py", PACKAGE / "helper_settings/contracts.py",
                     PACKAGE / "tools/helper_settings.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            called = {node.func.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
            imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                        for alias in node.names} | {node.module or "" for node in ast.walk(tree)
                                                     if isinstance(node, ast.ImportFrom)}
            with self.subTest(path=path.name):
                self.assertFalse(called & forbidden, called & forbidden)
                self.assertFalse({name for name in imported if "upstream" in name or "gateway" in name})


if __name__ == "__main__":
    unittest.main()
