"""HAMCP-540 / HAMCP-861: an audit record holds argument names and bounded ids.

A tool with no reviewed audit shape records the advertised names of the
arguments it was sent, never a value. A name the tool does not advertise is
never recorded, only the fact that one was sent. An identifier is recorded
whole or not at all. Every value here is synthetic; nothing touches Home
Assistant.
"""

from __future__ import annotations

from pathlib import Path
import json
import random
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering import routing  # noqa: E402
from ha_mcp_engineering.capabilities import capability_for_tool  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registry  # noqa: E402
from support.advertised_tool import advertised_tool  # noqa: E402
from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities  # noqa: E402
from test_hamcp528_list_cursor import AUDIT_SECRET, gateway_call  # noqa: E402

# Ordinary words, so no secret-shape rule can be what removes them.
VALUE = "plainvalue540marker"
UNKNOWN_KEY = "plainkey540marker"
UNKNOWN_ID_KEY = "plainkey540marker_id"
CASES = {
    "create_addon_restart_plan": {"addon_slug": "synthetic_addon", "reason": VALUE},
    "render_template": {"template": VALUE},
    "control_helper": {"entity_id": "input_text.synthetic", "value": VALUE},
    "create_change_plan": {"automation_id": "synthetic_automation",
                           "proposed_config": {"alias": VALUE, VALUE: 1}},
}
# Allowlisted settings a reviewed shape copies as sent (not identifiers).
REVIEWED_VALUES = {"operation", "expiration_minutes", "limit", "source_types", "finding_types",
                   "include_orphan_candidates", "detail_level", "refresh_index", "include_indirect",
                   "max_depth", "lines", "event", "url_path"}
UNMAPPED = "synthetic_unmapped_tool"
OPERATION = "1650000000-0123456789abcdef0123456789abcdef"
# Calls the gateway accepts and forwards, for each tool it validates itself.
ACCEPTED = {
    "control_helper": {"entity_id": "input_text.synthetic", "action": "set_value",
                       "operation_id": OPERATION, "value": VALUE},
    "control_device_configuration": {"entity_id": "select.synthetic", "action": "select_option",
                                     "operation_id": OPERATION, "value": VALUE},
    "control_fan": {"entity_id": "fan.synthetic", "action": "set_percentage",
                    "operation_id": OPERATION, "percentage": 37},
    "control_power": {"entity_id": "light.synthetic", "action": "turn_on", "operation_id": OPERATION},
}


# One or more legitimate values of every advertised identifier argument.
HEX32 = "0123456789abcdef0123456789abcdef"
LEGITIMATE = {
    "addon_slug": ("synthetic_addon", "a0b1c2d3_synthetic-addon", "a" * 128),
    "alarm_entity_id": ("alarm_control_panel.synthetic",),
    "area_id": ("synthetic_area", "2nd_floor", HEX32),
    "automation_id": ("1650000000000", "synthetic_automation", "Synthetic-Automation:1", "a" * 256),
    "category_id": ("01J8ZQ4X5N6P7R8S9T0V1W2X3Y",),
    "config_id": ("1650000000001", "synthetic-scene"),
    "device_id": (HEX32,),
    "earlier_capture_id": (HEX32,),
    "entity_id": ("light.synthetic", "sensor." + "a" * 248),
    "entry_id": ("01J8ZQ4X5N6P7R8S9T0V1W2X3Y", HEX32),
    "focus_entity_id": ("light.synthetic",),
    "label_id": ("synthetic_label",),
    "later_capture_id": (HEX32,),
    "operation_id": ("1650000000-" + HEX32,),
    "plan_id": (HEX32,),
    "record_id": (HEX32,),
    "replacement_entity_id": ("light.synthetic_2",),
    "request_id": ("01234567-89ab-cdef-0123-456789abcdef",),
    "resume_capture_id": (HEX32,),
    "run_id": (HEX32, "01J8ZQ4X5N6P7R8S9T0V1W2X3Y"),
    "script_id": ("synthetic_script", "a" * 128),
    "snapshot_id": (HEX32,),
    "task_id": (HEX32,),
    "undo_task_id": (HEX32,),
    "unique_id": ("00:11:22:33:44:55-1-6", "synthetic.unique-id", "synthetic/port_1", "synthetic+port_1",
                  "synthetic unit #1 (a|b)", "synth\u00e9tique", "a/" * 127),
}
# A statistic id has a colon where an entity id has a dot.
STATISTIC_STYLE = "synthetic:energy_total"


def advertised(name):
    return set((registry._SDK_TOOLS.get(name).parameters or {}).get("properties", {}))


class AuditNamesTests(unittest.IsolatedAsyncioTestCase):
    async def one(self, name, arguments):
        text, records, _, _ = await gateway_call(name, arguments)
        self.assertEqual(len(records), 1, text)
        return text, records[0]

    async def test_the_named_tools_record_no_value_and_no_unknown_name(self):
        for name, arguments in CASES.items():
            with self.subTest(tool=name):
                text, record = await self.one(name, {**arguments, UNKNOWN_KEY: VALUE, UNKNOWN_ID_KEY: VALUE})
                self.assertNotIn(VALUE, text)
                self.assertNotIn(UNKNOWN_KEY, text)
                self.assertIs(record["parameters"]["unknown_fields_present"], True)

    async def test_every_registered_tool_records_no_value_and_no_unknown_name(self):
        for name in sorted(registry._SDK_TOOLS.snapshot()):
            with self.subTest(tool=name):
                # A reviewed shape may copy its own allowlisted settings.
                sent = {key: {"nested": VALUE} for key in advertised(name)
                        if key.endswith("_id") or key not in REVIEWED_VALUES}
                text, _ = await self.one(name, {**sent, UNKNOWN_KEY: VALUE, UNKNOWN_ID_KEY: VALUE})
                self.assertNotIn(VALUE, text)
                self.assertNotIn(UNKNOWN_KEY, text)

    async def test_an_accepted_control_call_records_no_value(self):
        for name, arguments in ACCEPTED.items():
            with self.subTest(tool=name):
                text, records, _, reached = await gateway_call(name, arguments)
                self.assertGreaterEqual(reached, 1)
                self.assertEqual(len(records), 1, text)
                self.assertNotIn(VALUE, text)
                self.assertEqual(records[0]["parameters"], {"argument_fields": sorted(arguments)})
                self.assertEqual(records[0]["resource_ids"], {
                    "entity_id": arguments["entity_id"], "operation_id": OPERATION})
                self.assertIsNone(records[0]["error_code"])

    async def test_the_default_record_is_the_sent_advertised_names(self):
        cases = (
            ("render_template", {"template": VALUE, "strict": True}, ["strict", "template"], {}),
            ("get_entity", {"fields": [VALUE], "entity_id": "input_text.synthetic"},
             ["entity_id", "fields"], {"entity_id": "input_text.synthetic"}),
            ("create_addon_restart_plan", {"addon_slug": "synthetic_addon", "expiration_minutes": 5},
             ["addon_slug", "expiration_minutes"], {"addon_slug": "synthetic_addon"}),
        )
        for name, arguments, fields, identifiers in cases:
            with self.subTest(tool=name):
                _, record = await self.one(name, arguments)
                self.assertEqual(record["parameters"], {"argument_fields": fields})
                self.assertEqual(record["resource_ids"], identifiers)

    async def test_a_rejected_call_records_only_advertised_names(self):
        _, record = await self.one("control_helper", {"value": VALUE, "entity_id": "input_text.synthetic",
                                                      UNKNOWN_KEY: VALUE})
        self.assertEqual(record["parameters"], {"validation": "rejected", "unknown_fields_present": True,
                                                "argument_fields": ["entity_id", "value"]})
        self.assertEqual(record["resource_ids"], {})

    async def test_an_unmapped_tool_records_no_argument_name(self):
        text, record = await self.one(UNMAPPED, {UNKNOWN_KEY: VALUE})
        self.assertNotIn(UNKNOWN_KEY, text)
        self.assertNotIn(VALUE, text)
        self.assertEqual(record["parameters"]["argument_fields"], [])
        self.assertIs(record["parameters"]["unknown_fields_present"], True)

    async def test_a_trace_tool_records_no_unknown_name_or_value(self):
        for name in ("get_automation_trace", "get_script_trace"):
            with self.subTest(tool=name):
                text, record = await self.one(name, {"run_id": "synthetic_run", "view": "summary",
                                                     UNKNOWN_KEY: VALUE})
                self.assertNotIn(UNKNOWN_KEY, text)
                self.assertNotIn(VALUE, text)
                self.assertIs(record["parameters"]["unknown_fields_present"], True)

    async def test_the_recorded_names_are_capped(self):
        names = [f"field_{index:02d}" for index in range(70)]
        self.assertEqual(routing._audit_argument_fields(dict.fromkeys(names, VALUE), frozenset(names)),
                         {"argument_fields": names[:64]})

    async def test_a_failed_schema_lookup_keeps_the_record_without_names(self):
        with patch.object(registry._SDK_TOOLS, "get", side_effect=RuntimeError("synthetic")):
            text, record = await self.one("render_template", {"template": VALUE})
        self.assertNotIn(VALUE, text)
        self.assertEqual(record["parameters"], {"argument_fields": [], "unknown_fields_present": True})
        self.assertEqual(record["resource_ids"], {})


class AuditBranchTests(unittest.IsolatedAsyncioTestCase):
    """The shapes that already recorded names, and the allowlisted ones."""

    async def one(self, name, arguments):
        text, records, _, _ = await gateway_call(name, arguments)
        self.assertEqual(len(records), 1, text)
        return text, records[0]

    async def test_a_delegated_read_records_only_advertised_names(self):
        name = "synthetic_delegated_read"
        self.addCleanup(replace_dynamic_upstream_capabilities, (), {})
        replace_dynamic_upstream_capabilities(({
            "tool": name, "upstream_tool": name, "status": "delegated", "category": "upstream_read_gateway",
            "risk": "read", "operation_class": "automatic_read", "provider": "upstream_read_gateway",
            "fallback": "none"},), {})
        with advertised_tool(name, "query", "entity_id"), patch.object(
                routing, "static_tool_core_route",
                return_value=routing.StaticCoreRoute(routing.CORE_ROUTE_DELEGATED, ())):
            text, record = await self.one(name, {"query": VALUE, "entity_id": "light.synthetic",
                                                 UNKNOWN_KEY: VALUE})
        self.assertNotIn(UNKNOWN_KEY, text)
        self.assertNotIn(VALUE, text)
        self.assertEqual(record["parameters"]["argument_fields"], ["entity_id", "query"])
        self.assertIs(record["parameters"]["unknown_fields_present"], True)
        self.assertEqual(record["parameters"]["provider"], "upstream_read_gateway")

    async def test_a_governance_row_keeps_its_own_arguments_only(self):
        # get_change_plan advertises no operation; its value is caller text.
        text, record = await self.one("get_change_plan", {"plan_id": HEX32, "operation": VALUE})
        self.assertNotIn(VALUE, text)
        self.assertEqual({key: value for key, value in record["parameters"].items() if key != "cursor_present"},
                         {"plan_id": HEX32, "unknown_fields_present": True})
        self.assertEqual(record["resource_ids"], {"plan_id": HEX32})
        _, record = await self.one("get_change_plan", {"plan_id": HEX32})
        self.assertNotIn("unknown_fields_present", record["parameters"])

    async def test_an_impact_analysis_row_screens_its_identifiers(self):
        _, record = await self.one("change_impact_analysis",
                                   {"entity_id": "light.synthetic", "replacement_entity_id": "", "limit": 5})
        self.assertEqual(record["parameters"]["entity_id"], "light.synthetic")
        self.assertEqual(record["parameters"]["limit"], 5)
        text, record = await self.one("change_impact_analysis", {
            "entity_id": "light.synthetic", "replacement_entity_id": "plain words 540"})
        self.assertNotIn("plain words 540", text)
        self.assertNotIn("replacement_entity_id", record["parameters"])
        self.assertIs(record["parameters"]["identifiers_withheld"], True)

    async def test_a_refused_automation_write_names_only_a_screened_target(self):
        for name in ("upsert_automation", "delete_automation"):
            with self.subTest(tool=name):
                _, record = await self.one(name, {"automation_id": "synthetic_automation"})
                self.assertEqual(record["parameters"]["automation_id"], "synthetic_automation")
                text, record = await self.one(name, {"automation_id": "plain words 540"})
                self.assertNotIn("plain words 540", text)
                self.assertEqual(record["parameters"]["automation_id"], "")
                self.assertIs(record["parameters"]["identifiers_withheld"], True)

    async def test_the_documented_exceptions_hold(self):
        # docs/AUDIT_LOG.md: the trace view, and shapes without the unknown flag.
        for view, recorded in (("summary", "summary"), (VALUE, None)):
            text, record = await self.one("get_automation_trace", {
                "automation_id": "synthetic_automation", "run_id": "synthetic_run", "view": view})
            self.assertNotIn(VALUE, text)
            self.assertIn("view", record["parameters"])
            self.assertEqual(record["parameters"]["view"], recorded)
        for name in ("upsert_automation", "delete_automation", "call_service", "reload_domain",
                     "change_impact_analysis"):
            with self.subTest(tool=name):
                text, record = await self.one(name, {UNKNOWN_KEY: VALUE})
                self.assertNotIn(UNKNOWN_KEY, text)
                self.assertNotIn(VALUE, text)
                self.assertNotIn("unknown_fields_present", record["parameters"])

    async def test_a_row_without_identifiers_has_no_withheld_flag(self):
        _, record = await self.one("compare_automation_baselines", {"later_capture_id": "plain words 540"})
        self.assertNotIn("identifiers_withheld", record["parameters"])


class AuditIdentifierTests(unittest.IsolatedAsyncioTestCase):
    async def ids(self, value):
        text, records, _, _ = await gateway_call(
            "get_entity", {"entity_id": value})
        self.assertEqual(len(records), 1, text)
        return text, records[0]

    async def test_a_bounded_identifier_is_kept_whole(self):
        for value in ("input_text.synthetic", "a" * 256, 7):
            with self.subTest(value=value):
                _, record = await self.ids(value)
                self.assertEqual(record["resource_ids"], {"entity_id": str(value)})
                self.assertNotIn("identifiers_withheld", record["parameters"])

    async def test_an_empty_identifier_names_nothing(self):
        for value in (None, ""):
            with self.subTest(value=value):
                _, record = await self.ids(value)
                self.assertEqual(record["resource_ids"], {})
                self.assertNotIn("identifiers_withheld", record["parameters"])

    async def test_every_advertised_identifier_keeps_its_legitimate_values(self):
        names = {key for tool in registry._SDK_TOOLS.snapshot() for key in advertised(tool)
                 if key.endswith("_id") or key == "addon_slug"}
        self.assertEqual(names, set(LEGITIMATE))
        for key, values in LEGITIMATE.items():
            for value in (*values, STATISTIC_STYLE):
                with self.subTest(key=key, value=value):
                    self.assertEqual(routing._audit_identifiers({key: value}, {key}, (AUDIT_SECRET,)),
                                     ({key: value}, False))

    async def test_a_registry_unique_id_follows_the_lookup_contract(self):
        self.assertEqual(routing._AUDIT_MAX_UNIQUE_ID, compatibility.MAX_UNIQUE_ID_CHARS)
        for value in (*LEGITIMATE["unique_id"], "a" * 255):
            with self.subTest(value=value):
                # The tool accepts the value, so its record must name it.
                self.assertIsNone(compatibility._entity_lookup_arguments("", None, value, "", ""))
                _, records, _, _ = await gateway_call("list_entity_registry", {"unique_id": value})
                self.assertEqual(records[0]["resource_ids"], {"unique_id": value})
                self.assertEqual(records[0]["parameters"].get("identifiers_withheld"), None)
        for value in ("a" * 256, "line\nbreak/540", "tab\t540", "x/" + AUDIT_SECRET, "password=synthetic540",
                      "unit/1 password: synthetic540", ["a/b"], True):
            with self.subTest(value=value):
                text, records, _, _ = await gateway_call("list_entity_registry", {"unique_id": value})
                self.assertEqual(records[0]["resource_ids"], {})
                self.assertIs(records[0]["parameters"]["identifiers_withheld"], True)
                self.assertNotIn("540", json.dumps(records[0]["parameters"]))
                self.assertNotIn("synthetic540", text)

    def test_a_delegated_repository_id_may_be_owner_and_name(self):
        def kept(key, value):
            return routing._audit_identifiers({key: value}, {key}, (AUDIT_SECRET,))
        for value in ("synthetic-owner/synthetic.repo_1", "123456789", 123456789):
            self.assertEqual(kept("repository_id", value), ({"repository_id": str(value)}, False))
        for value in ("a/b/c", "/b", "a/", "a b/c", "a/b\n", "a" * 101 + "/b", "a/" + "b" * 101,
                      "owner/" + AUDIT_SECRET):
            self.assertEqual(kept("repository_id", value), ({}, True), value)
        # The wider forms belong to their own argument only.
        self.assertEqual(kept("entity_id", "a/b"), ({}, True))

    def test_an_include_option_is_not_an_identifier(self):
        self.assertEqual(routing._audit_identifiers({"include_entity_id": True}, {"include_entity_id"}, ()),
                         ({}, False))

    async def test_random_identifiers_are_not_mistaken_for_secrets(self):
        source = random.Random(540)
        ulid = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        for _ in range(300):
            for value in (f"{source.getrandbits(128):032x}", "01" + "".join(source.choices(ulid, k=24)),
                          str(source.randrange(10**12, 10**13))):
                self.assertEqual(routing._audit_identifiers({"entry_id": value}, {"entry_id"}, (AUDIT_SECRET,)),
                                 ({"entry_id": value}, False), value)

    async def test_any_other_identifier_is_withheld_whole(self):
        for value in ("a" * 257, "plain words 540", "line\nbreak", "trailing\n", True, {"a": 1}, ["a"],
                      AUDIT_SECRET, "x" + AUDIT_SECRET, "password=synthetic540"):
            with self.subTest(value=value):
                text, record = await self.ids(value)
                self.assertEqual(record["resource_ids"], {})
                self.assertIs(record["parameters"]["identifiers_withheld"], True)
                self.assertNotIn("a" * 100, text)
                self.assertNotIn("synthetic540", text)

    async def test_an_allowlisted_string_is_screened_the_same_way(self):
        # S2-c: the governance shape copies these argument values.
        governed = [name for name in registry._SDK_TOOLS.snapshot()
                    if (capability_for_tool(name) or {}).get("category") == "governance"]
        self.assertTrue(governed)
        for name in sorted(governed):
            for key in sorted({"plan_id", "automation_id", "addon_slug"} & advertised(name)):
                with self.subTest(tool=name, key=key):
                    text, records, _, _ = await gateway_call(name, {key: "plain words 540"})
                    self.assertEqual(len(records), 1, text)
                    self.assertNotIn("plain words 540", text)

    def test_an_allowlisted_identifier_needs_the_identifier_screen(self):
        for key in ("plan_id", "addon_slug"):
            with self.subTest(key=key):
                sent = {key: VALUE, "limit": 5}
                self.assertEqual(routing._audit_allowlisted(sent, (key, "limit"), {key, "limit"}, {}), {"limit": 5})
                self.assertEqual(routing._audit_allowlisted(sent, (key, "limit"), {key, "limit"}, {key: VALUE}), sent)


if __name__ == "__main__":
    unittest.main()
