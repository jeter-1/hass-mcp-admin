"""HAMCP-645: native reads ha-mcp serves today (RED until implemented).

Release 2.16.0 (build-reads block, Builder B; goal D2: remove ha-mcp with
nothing lost). Every tool name, schema id, read, row key and field below is a
PROPOSAL held in ``PROPOSED`` and ``FIXTURES`` (one place per tool, cheap to
change after a ruling). The tests encode the class rules that hold whatever
the final shapes are: each tool is registered read-only with a declared Core
requirement and capability entry, reads Core directly (no delegated route),
returns ALL rows (not a capped subset), never returns config-entry data or
options or any secret, and states its limits in a classified partial reason.

``get_system_health`` already keeps typed values (HAMCP-591 B4); the
orchestrator adds the pending-vs-complete fix, so no test here covers it.
Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    ATTRIBUTE_NEEDLE, BUDGET, CONTEXT_NEEDLE, ID_SECRET, SECRET, Base, registry_row, state,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.errors import AuthorizationError, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

# tool name -> (contract constant, schema, reads, row list key, identity, Core command or path)
# HAMCP-681: get_scene_config looks a YAML scene up on the mount; HAMCP-669:
# list_config_entries reads stored options from it.
MOUNTED = {"get_scene_config": ("mounted_configuration",),
           "list_config_entries": ("mounted_configuration",)}

PROPOSED = {
    "list_config_entries": ("CONFIG_ENTRIES", "config-entry-list-v2", ("config_entries", "log_levels", "config_entry_subentries"),
                            "config_entries", "entry_id", "config_entries/get"),
    "list_repairs": ("REPAIRS", "repair-list-v1", ("repair_issues",), "repairs", "repair_id",
                     "repairs/list_issues"),
    "list_dead_entities": ("DEAD_ENTITIES", "dead-entity-list-v1", ("state_rows", "entity_registry_rows"),
                           "dead_entities", "entity_id", "GET /states + config/entity_registry/list"),
    "get_calendar_events": ("CALENDAR_EVENTS", "calendar-event-list-v1", ("calendar_events",), "events",
                            "event_id", "GET /calendars/<id>?start&end"),
    "get_scene_config": ("SCENE_CONFIG", "scene-config-v2", ("scene_config",), "", "",
                         "GET /config/scene/config/<id>"),
    "get_todo_items": ("TODO_ITEMS", "todo-item-list-v1", ("todo_item_rows",), "items", "item_id",
                       "todo/item/list"),
    "list_config_flows": ("CONFIG_FLOWS", "config-flow-list-v1", ("config_flows",), "config_flows",
                          "flow_id", "config_entries/flow/progress"),
    "list_persons": ("PERSONS", "person-list-v1", ("persons",), "persons", "person_id", "person/list"),
}
# Row fields per tool; "withheld" names must never appear in any reply.
FIXTURES = {
    "list_config_entries": {
        "row": {"entry_id": "synthetic-entry-1", "domain": "synthetic_integration", "title": "Synthetic",
                "state": "setup_error", "reason": "synthetic failure reason", "disabled_by": None,
                "source": "user", "supports_unload": True, "pref_disable_new_entities": False,
                "pref_disable_polling": False, "num_subentries": 0, "error_reason_translation_key": None,
                "error_reason_translation_placeholders": None, "supports_options": False,
                "supports_reconfigure": False, "supports_remove_device": False, "created_at": 1.0,
                "modified_at": 1.0},
        "kept": ("entry_id", "domain", "title", "state", "reason", "disabled_by", "source"),
        "withheld": ("data", "options", "unique_id"),
    },
    "list_repairs": {
        "row": {"issue_id": "synthetic_issue", "domain": "synthetic_integration", "severity": "warning",
                "is_fixable": False, "ignored": False, "dismissed_version": None,
                "translation_key": "synthetic_key", "created": "2026-12-01T00:00:00+00:00",
                "learn_more_url": None, "breaks_in_ha_version": None, "is_persistent": False,
                "translation_placeholders": {"placeholder": "synthetic"}},
        "kept": ("issue_id", "domain", "severity", "is_fixable", "ignored"),
        "withheld": (),
    },
}
ENTRY_DATA_NEEDLE = "synthetic-645-entry-data-needle"
ENTRY_OPTIONS_NEEDLE = "synthetic-645-entry-options-needle"
ENTRY_UNIQUE_NEEDLE = "synthetic-645-unique-id-needle"
USER_ID_NEEDLE = "synthetic-645-user-id-needle"
PICTURE_NEEDLE = "/synthetic-645-picture-needle.png"
UID_NEEDLE = "synthetic-645-item-uid-needle"
FLOW_CONTEXT_NEEDLE = "synthetic-645-flow-context-needle"
EVENT_UID_NEEDLE = "synthetic-645-event-uid-needle"


class Registration(unittest.TestCase):
    """Class rules for every proposed tool."""

    def test_each_tool_is_registered_routed_cataloged_and_read_only(self):
        for name, (constant, schema, reads, _row_key, _identity, _command) in PROPOSED.items():
            with self.subTest(name):
                self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
                contract = getattr(contracts, constant)
                self.assertEqual((contract.name, contract.schema), (name, schema))
                self.assertEqual(contract.reads, reads)
                self.assertIn(name, routing.NATIVE_LIST_TOOLS)
                self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name],
                                 routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
                policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
                self.assertEqual((policy["access"], policy["writes_allowed"], policy["fallback_policy"]),
                                 ("read", "none", "none"))
                entry = capabilities.capability_for_tool(name)
                self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"],
                                  entry["direct_write_allowed"], entry["data_providers"]),
                                 ("read", "read", "none", False, ["direct_ha_api", *MOUNTED.get(name, ())]))
                self.assertEqual(set(STATIC_TOOL_CORE_REQUIREMENTS[name]), set(contract.requirements))

    def test_each_read_is_a_declared_core_read(self):
        for name, (_c, _s, reads, *_rest) in PROPOSED.items():
            for read in reads:
                with self.subTest(name=name, read=read):
                    self.assertIn(read, core.READS)


class ConfigEntries(Base):
    """ALL entries are returned (state, reason), never an entry's data or options."""

    def setUp(self):
        super().setUp()
        entries = []
        for index in range(7):
            row = dict(FIXTURES["list_config_entries"]["row"])
            row.update(entry_id=f"synthetic-entry-{index}", title=f"Synthetic {index}",
                       state="loaded" if index % 2 else "setup_error",
                       data={"token": ENTRY_DATA_NEEDLE}, options={"opt": ENTRY_OPTIONS_NEEDLE},
                       unique_id=ENTRY_UNIQUE_NEEDLE)
            entries.append(row)
        self.values["config_entries/get"] = entries
        self.values["logger/log_info"] = [{"domain": "synthetic_integration", "level": 10}]

    async def run_list(self, **arguments):
        contract = contracts.CONFIG_ENTRIES
        request = contracts.validate_list_arguments(arguments, contract)
        return await service.list_config_entries(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                 budget=BUDGET)

    async def test_every_entry_is_listed_with_state_and_reason(self):
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["returned"], reply["completeness"]), (7, 7, "complete"))
        rows = {row["entry_id"]: row for row in reply["config_entries"]}
        self.assertEqual(rows["synthetic-entry-0"]["state"], "setup_error")
        self.assertEqual(rows["synthetic-entry-0"]["reason"], "synthetic failure reason")
        self.assertEqual(rows["synthetic-entry-1"]["state"], "loaded")

    async def test_data_options_and_unique_id_never_reach_the_reply(self):
        text = repr(await self.run_list())
        for needle in (ENTRY_DATA_NEEDLE, ENTRY_OPTIONS_NEEDLE, ENTRY_UNIQUE_NEEDLE):
            self.assertNotIn(needle, text)

    async def test_a_domain_filter_narrows_and_dispatches_one_read(self):
        reply = await self.run_list(domain="synthetic_integration")
        self.assertEqual(reply["total"], 7)
        self.assertEqual(self.dispatched().count("config_entries/get"), 1)

    async def test_the_domain_and_state_filters_narrow_the_list(self):
        self.values["config_entries/get"][3]["domain"] = "synthetic_other"
        reply = await self.run_list(domain="synthetic_other")
        self.assertEqual([row["entry_id"] for row in reply["config_entries"]], ["synthetic-entry-3"])
        reply = await self.run_list(state="setup_error")
        self.assertEqual({row["state"] for row in reply["config_entries"]}, {"setup_error"})
        self.assertEqual(reply["total"], 4)
        reply = await self.run_list(domain="synthetic_integration", state="loaded")
        self.assertEqual(reply["total"], 2)

    async def test_a_filter_value_outside_its_grammar_is_refused_before_any_dispatch(self):
        for bad in ({"domain": "Not A Domain"}, {"domain": "x" * 65}, {"state": "synthetic_unknown"}):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                await self.run_list(**bad)
        self.assertEqual(self.calls, [])

    async def test_a_state_core_does_not_define_is_withheld_and_named(self):
        self.values["config_entries/get"][0]["state"] = "synthetic_unknown_state"
        reply = await self.run_list()
        rows = {row["entry_id"]: row for row in reply["config_entries"]}
        self.assertIsNone(rows["synthetic-entry-0"]["state"])
        self.assertEqual(reply["completeness"], "partial")

    async def test_an_unreadable_log_level_read_is_partial_and_names_the_reason(self):
        self.values["logger/log_info"] = HomeAssistantApiError("unavailable")
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["completeness"]), (7, "partial"))
        self.assertIn("log_levels_unavailable", reply["partial_reasons"])
        self.assertTrue(all(row["log_level"] is None for row in reply["config_entries"]))

    async def test_core_names_a_logger_row_by_the_bare_integration_domain(self):
        # Core 2026.12.0 ``logger/log_info`` replies ``{"domain": <integration>,
        # "level": ...}``; the ``homeassistant.components.`` prefix is only the
        # logger the level was read from, never the row's ``domain``.
        self.values["logger/log_info"] = [{"domain": "homeassistant.components.synthetic_integration",
                                           "level": 10}]
        reply = await self.run_list()
        self.assertEqual({row["log_level"] for row in reply["config_entries"]}, {None})

    async def test_a_listed_domain_carries_its_log_level(self):
        reply = await self.run_list()
        self.assertEqual({row["log_level"] for row in reply["config_entries"]}, {"debug"})


class Repairs(Base):
    """Active issues by default; dismissed ones only on request."""

    def setUp(self):
        super().setUp()
        active = dict(FIXTURES["list_repairs"]["row"])
        dismissed = dict(active, issue_id="synthetic_dismissed", ignored=True,
                         dismissed_version="2026.11.3")
        self.values["repairs/list_issues"] = {"issues": [active, dismissed]}

    async def run_list(self, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.REPAIRS)
        return await service.list_repairs(request, session_factory=self.factory,
                                          known_secrets=(SECRET, ID_SECRET), codec=self.codec, budget=BUDGET)

    async def test_dismissed_issues_are_omitted_by_default(self):
        reply = await self.run_list()
        self.assertEqual([row["issue_id"] for row in reply["repairs"]], ["synthetic_issue"])

    async def test_dismissed_issues_are_returned_on_request(self):
        reply = await self.run_list(include_dismissed=True)
        self.assertEqual(sorted(row["issue_id"] for row in reply["repairs"]),
                         ["synthetic_dismissed", "synthetic_issue"])

    async def test_an_issue_whose_dismissed_flag_is_unreadable_is_kept_not_hidden(self):
        self.values["repairs/list_issues"]["issues"][1]["ignored"] = "synthetic_not_a_boolean"
        reply = await self.run_list()
        self.assertEqual(sorted(row["issue_id"] for row in reply["repairs"]),
                         ["synthetic_dismissed", "synthetic_issue"])

    async def test_one_issue_id_in_two_domains_stays_two_distinct_issues(self):
        other = dict(FIXTURES["list_repairs"]["row"], domain="synthetic_other")
        self.values["repairs/list_issues"]["issues"].append(other)
        reply = await self.run_list()
        self.assertEqual(sorted(row["repair_id"] for row in reply["repairs"]),
                         ["synthetic_integration/synthetic_issue", "synthetic_other/synthetic_issue"])

    async def test_include_dismissed_accepts_only_true_or_false(self):
        for bad in ("yes", "1", "TRUE", ""):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                await self.run_list(include_dismissed=bad)
        self.assertEqual(self.calls, [])


class DeadEntities(Base):
    """ALL stale-restored states and orphaned registry rows, each with since-when."""

    def setUp(self):
        super().setUp()
        self.values["/states"] = [
            state("sensor.synthetic_restored", "unavailable", restored=True, supported_features=0,
                  friendly_name="Synthetic restored"),
            state("sensor.synthetic_live", "1", friendly_name="Synthetic live"),
        ]
        self.values["config/entity_registry/list"] = [
            registry_row("sensor.synthetic_restored", "synthetic_platform"),
            registry_row("sensor.synthetic_live", "synthetic_platform"),
            # Registered with no state and not disabled: an orphan.
            registry_row("sensor.synthetic_orphan", "synthetic_platform"),
            registry_row("sensor.synthetic_disabled", "synthetic_platform", disabled_by="user"),
        ]

    async def run_list(self, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.DEAD_ENTITIES)
        return await service.list_dead_entities(request, session_factory=self.factory,
                                                known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                budget=BUDGET)

    async def test_stale_restored_and_orphans_are_listed_with_their_kind_and_since(self):
        reply = await self.run_list()
        rows = {row["entity_id"]: row for row in reply["dead_entities"]}
        self.assertEqual(set(rows), {"sensor.synthetic_restored", "sensor.synthetic_orphan"})
        self.assertEqual(rows["sensor.synthetic_restored"]["kind"], "stale_restored")
        self.assertEqual(rows["sensor.synthetic_orphan"]["kind"], "orphan")
        for row in rows.values():
            self.assertIn("since", row)

    async def test_a_row_carries_only_the_allowlisted_fields(self):
        # HAMCP645-2: the state value, a non-name attribute, the state context
        # user id and the registry unique id never reach a row.
        self.values["/states"] = [
            state("sensor.synthetic_restored", "unavailable", restored=True, supported_features=0,
                  friendly_name="Synthetic restored", secret_attribute=ATTRIBUTE_NEEDLE),
            state("sensor.synthetic_live", "1", friendly_name="Synthetic live")]
        reply = await self.run_list()
        rows = reply["dead_entities"]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(set(row) - {"invalid_fields"},
                             {"entity_id", "kind", "name", "platform", "config_entry_id",
                              "since", "since_basis"})
        text = repr(reply)
        for needle in (ATTRIBUTE_NEEDLE, CONTEXT_NEEDLE, "synthetic-sensor.synthetic_restored",
                       "synthetic-sensor.synthetic_orphan"):
            self.assertNotIn(needle, text)

    async def test_a_disabled_entity_is_not_dead(self):
        reply = await self.run_list()
        self.assertNotIn("sensor.synthetic_disabled", {row["entity_id"] for row in reply["dead_entities"]})

    async def test_an_unavailable_state_that_was_not_restored_is_not_dead(self):
        self.values["/states"] = [
            state("sensor.synthetic_down", "unavailable", friendly_name="Synthetic down"),
            state("sensor.synthetic_not_restored", "unavailable", restored=False),
        ]
        self.values["config/entity_registry/list"] = [
            registry_row("sensor.synthetic_down", "synthetic_platform"),
            registry_row("sensor.synthetic_not_restored", "synthetic_platform"),
        ]
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["dead_entities"]), (0, []))

    async def test_a_restored_flag_on_a_live_state_is_not_dead(self):
        self.values["/states"] = [state("sensor.synthetic_live", "5", restored=True)]
        self.values["config/entity_registry/list"] = [registry_row("sensor.synthetic_live", "synthetic_platform")]
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["dead_entities"]), (0, []))

    async def test_a_registered_entity_with_a_state_is_not_an_orphan(self):
        reply = await self.run_list()
        self.assertNotIn("sensor.synthetic_live", {row["entity_id"] for row in reply["dead_entities"]})

    async def test_an_unreadable_registry_lists_the_stale_states_only_and_is_partial(self):
        self.values["config/entity_registry/list"] = HomeAssistantApiError("unavailable")
        reply = await self.run_list()
        self.assertEqual([row["entity_id"] for row in reply["dead_entities"]], ["sensor.synthetic_restored"])
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("entity_registry_unavailable", reply["partial_reasons"])


class ConfigFlows(Base):
    """In-progress flows: handler, source and step only (admin only in Core)."""

    def setUp(self):
        super().setUp()
        self.values["config_entries/flow/progress"] = [
            {"flow_id": "flow-a", "handler": "synthetic_integration", "step_id": "user",
             "context": {"source": "discovery", "unique_id": FLOW_CONTEXT_NEEDLE,
                         "title_placeholders": {"name": FLOW_CONTEXT_NEEDLE}}},
            {"flow_id": "flow-b", "handler": "synthetic_other", "step_id": "confirm",
             "context": {"source": "user"}},
        ]

    async def run_list(self, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.CONFIG_FLOWS)
        return await service.list_config_flows(request, session_factory=self.factory,
                                               known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                               budget=BUDGET)

    async def test_every_flow_is_listed_with_handler_source_and_step(self):
        reply = await self.run_list()
        rows = {row["flow_id"]: row for row in reply["config_flows"]}
        self.assertEqual((reply["total"], reply["completeness"]), (2, "complete"))
        self.assertEqual((rows["flow-a"]["handler"], rows["flow-a"]["source"], rows["flow-a"]["step_id"]),
                         ("synthetic_integration", "discovery", "user"))
        self.assertEqual(self.dispatched(), ["config_entries/flow/progress"])

    async def test_flow_context_details_never_reach_the_reply(self):
        self.assertNotIn(FLOW_CONTEXT_NEEDLE, repr(await self.run_list()))

    async def test_a_non_admin_refusal_is_a_closed_refusal_not_an_empty_list(self):
        self.values["config_entries/flow/progress"] = AuthorizationError("forbidden")
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        self.assertRefused("sources_unavailable", error)

    async def test_a_malformed_flow_is_dropped_and_named(self):
        self.values["config_entries/flow/progress"].append({"handler": "synthetic_integration"})
        reply = await self.run_list()
        self.assertEqual(reply["total"], 2)
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("malformed_rows", reply["partial_reasons"])


class Persons(Base):
    """People from both lists, tagged by source; user id and picture withheld."""

    def setUp(self):
        super().setUp()
        self.values["person/list"] = {
            "storage": [{"id": "person_a", "name": "Synthetic A", "user_id": USER_ID_NEEDLE,
                         "picture": PICTURE_NEEDLE, "device_trackers": ["device_tracker.synthetic_a"]}],
            "config": [{"id": "person_b", "name": "Synthetic B", "device_trackers": []}],
        }

    async def run_list(self, **arguments):
        request = contracts.validate_list_arguments(arguments, contracts.PERSONS)
        return await service.list_persons(request, session_factory=self.factory,
                                          known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                          budget=BUDGET)

    async def test_both_lists_are_merged_and_tagged_with_their_source(self):
        reply = await self.run_list()
        rows = {row["person_id"]: row for row in reply["persons"]}
        self.assertEqual((reply["total"], reply["completeness"]), (2, "complete"))
        self.assertEqual((rows["person_a"]["source"], rows["person_b"]["source"]), ("storage", "config"))
        self.assertEqual((rows["person_a"]["has_user"], rows["person_a"]["has_picture"]), (True, True))
        self.assertEqual((rows["person_b"]["has_user"], rows["person_b"]["has_picture"]), (False, False))
        self.assertEqual(rows["person_a"]["device_trackers"], ["device_tracker.synthetic_a"])
        self.assertEqual((rows["person_a"]["device_trackers_truncated"], rows["person_b"]["device_trackers_truncated"]),
                         (False, False))

    async def test_user_id_and_picture_path_never_reach_the_reply(self):
        text = repr(await self.run_list())
        self.assertNotIn(USER_ID_NEEDLE, text)
        self.assertNotIn(PICTURE_NEEDLE, text)

    async def test_an_id_claimed_twice_is_dropped_and_named(self):
        self.values["person/list"]["config"].append({"id": "person_a", "name": "Synthetic dup"})
        reply = await self.run_list()
        self.assertEqual([row["person_id"] for row in reply["persons"]], ["person_b"])
        self.assertIn("duplicate_rows", reply["partial_reasons"])

    async def test_a_reply_without_both_lists_is_refused(self):
        self.values["person/list"] = {"storage": []}
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        self.assertRefused("sources_unavailable", error)

    async def test_more_trackers_than_the_bound_are_cut_and_named(self):
        trackers = [f"device_tracker.synthetic_{index}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.values["person/list"]["storage"][0]["device_trackers"] = trackers
        reply = await self.run_list()
        row = {row["person_id"]: row for row in reply["persons"]}["person_a"]
        self.assertEqual(len(row["device_trackers"]), contracts.MAX_MEMBERS)
        self.assertTrue(row["device_trackers_truncated"])
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("member_list_truncated", reply["partial_reasons"])

    def tracker_ids(self, count, length, longer=0):
        """``count`` distinct tracker ids of ``length`` characters, the first
        ``longer`` of them one character longer (a row size in 1-character steps)."""

        return [f"device_tracker.{index:04d}".ljust(length + (1 if index < longer else 0), "x")
                for index in range(count)]

    async def person_reply(self, name, trackers):
        self.values["person/list"] = {"storage": [{"id": "person_big", "name": name,
                                                   "device_trackers": trackers}], "config": []}
        return await self.run_list()

    def assert_person_kept(self, reply, redacted=False):
        self.assertEqual(reply.get("omitted_ids", []), [])
        [row] = reply["persons"]
        self.assertEqual(row["person_id"], "person_big")
        self.assertEqual(row["device_trackers_truncated"], len(row["device_trackers"]) < 1000)
        self.assertEqual(reply["completeness"],
                         "partial" if row["device_trackers_truncated"] or redacted else "complete")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 60_000)
        return row

    async def test_a_person_with_1000_long_trackers_is_cut_not_dropped(self):
        """HAMCP601-R3: a person row over the page is cut to a prefix, named
        truncated, and never dropped and reported complete."""

        reply = await self.person_reply("Synthetic Big", self.tracker_ids(1000, 80))
        row = self.assert_person_kept(reply)
        self.assertTrue(row["device_trackers_truncated"] and 0 < len(row["device_trackers"]) < 1000)
        self.assertIn("member_list_truncated", reply["partial_reasons"])

    async def test_no_person_row_size_around_the_page_edge_is_dropped(self):
        """1000 trackers of 52 characters, 0 to 999 of them one character
        longer: the row size walks in 10-character steps through the window where
        the row fits an empty page head but not the real one."""

        for secret in (False, True):
            for longer in range(0, 1000, 10):
                with self.subTest(secret=secret, longer=longer):
                    name = f"Kitchen {SECRET}" if secret else "Synthetic Big"
                    reply = await self.person_reply(name, self.tracker_ids(1000, 52, longer))
                    row = self.assert_person_kept(reply, redacted=secret)
                    self.assertGreater(len(row["device_trackers"]), 950)
                    if secret:
                        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
                        self.assertIn("redacted_by_policy", reply["partial_reasons"])
                        self.assertNotIn(SECRET, json.dumps(reply))

    async def test_a_person_whose_name_is_redacted_beside_an_over_long_tracker_list_is_cut_and_counted(self):
        reply = await self.person_reply(f"Kitchen {SECRET}", self.tracker_ids(1000, 80))
        row = self.assert_person_kept(reply, redacted=True)
        self.assertTrue(row["device_trackers_truncated"] and 0 < len(row["device_trackers"]) < 1000)
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("member_list_truncated", reply["partial_reasons"])


class TodoItems(Base):
    """One list's whole item list; since HAMCP-679 the item uid is its own field,
    never the page identity."""

    def setUp(self):
        super().setUp()
        self.values["todo/item/list"] = {"items": [
            {"uid": UID_NEEDLE + "-1", "summary": "Synthetic one", "status": "needs_action",
             "due": "2026-12-09", "description": "synthetic note"},
            {"uid": UID_NEEDLE + "-2", "summary": "Synthetic two", "status": "completed"},
            {"uid": UID_NEEDLE + "-3", "summary": "Synthetic three", "status": "needs_action"},
        ]}

    async def run_list(self, **arguments):
        arguments.setdefault("entity_id", "todo.synthetic")
        request = contracts.validate_list_arguments(arguments, contracts.TODO_ITEMS)
        return await service.get_todo_items(request, session_factory=self.factory,
                                            known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                            budget=BUDGET)

    async def test_every_item_is_returned_in_core_order_with_its_fields(self):
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["completeness"]), (3, "complete"))
        self.assertEqual([row["summary"] for row in reply["items"]],
                         ["Synthetic one", "Synthetic two", "Synthetic three"])
        self.assertEqual((reply["items"][0]["due"], reply["items"][0]["description"]),
                         ("2026-12-09", "synthetic note"))
        self.assertEqual(self.calls, [("command", {"type": "todo/item/list", "entity_id": "todo.synthetic"})])

    async def test_the_item_uid_is_its_own_field_not_the_item_id(self):
        # HAMCP-679 (release 2.17.0 B3) supersedes "never returned": Core's
        # uid is returned as ``uid``; ``item_id`` stays position and hash.
        rows = (await self.run_list())["items"]
        self.assertEqual([row["uid"] for row in rows], [UID_NEEDLE + suffix for suffix in ("-1", "-2", "-3")])
        self.assertFalse([row for row in rows if UID_NEEDLE in row["item_id"]])

    async def test_a_status_filter_narrows_the_items(self):
        reply = await self.run_list(status="completed")
        self.assertEqual([row["summary"] for row in reply["items"]], ["Synthetic two"])

    async def test_a_status_core_does_not_define_is_withheld_and_named(self):
        self.values["todo/item/list"]["items"][0]["status"] = "synthetic_unknown"
        reply = await self.run_list()
        self.assertIsNone(reply["items"][0]["status"])
        self.assertIn("unrecognized_item_status", reply["partial_reasons"])

    async def test_a_non_todo_entity_is_refused_before_any_dispatch(self):
        with self.assertRaises(GovernanceError):
            await self.run_list(entity_id="light.synthetic")
        self.assertEqual(self.calls, [])

    async def test_paging_walks_every_item_without_a_gap(self):
        seen, cursor = [], None
        for _ in range(5):
            reply = await self.run_list(limit=2, **({"cursor": cursor} if cursor else {}))
            seen += [row["summary"] for row in reply["items"]]
            cursor = reply.get("next_cursor")
            if not cursor:
                break
        self.assertEqual(seen, ["Synthetic one", "Synthetic two", "Synthetic three"])

    async def test_the_entity_is_required_and_must_be_a_todo_entity(self):
        for bad in ({"entity_id": "calendar.synthetic"}, {"entity_id": "todo."}, {"entity_id": "todo.A/b"}):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                await self.run_list(**bad)
        with self.assertRaises(GovernanceError):
            contracts.validate_list_arguments({}, contracts.TODO_ITEMS)
        self.assertEqual(self.calls, [])


class SceneConfig(Base):
    """One stored scene configuration by one GET; admin only in Core."""

    ROUTE = "/config/scene/config/synthetic_scene"

    def setUp(self):
        super().setUp()
        self.values[self.ROUTE] = {
            "id": "synthetic_scene", "name": "Synthetic scene", "icon": "mdi:sofa",
            "entities": {"light.synthetic_b": {"state": "on", "brightness": 120},
                         "light.synthetic_a": {"state": "off"}},
            "metadata": {"light.synthetic_a": {"entity_only": True}},
        }

    async def run_read(self, config_id="synthetic_scene", budget=BUDGET):
        request = contracts.validate_list_arguments({"config_id": config_id}, contracts.SCENE_CONFIG)
        return await service.get_scene_config(request, session_factory=self.factory,
                                              known_secrets=(SECRET, ID_SECRET), budget=budget)

    async def test_the_stored_configuration_is_returned_with_its_entities_sorted(self):
        reply = await self.run_read()
        self.assertEqual((reply["schema"], reply["completeness"]), ("scene-config-v2", "complete"))
        self.assertEqual((reply["config_id"], reply["name"], reply["icon"]),
                         ("synthetic_scene", "Synthetic scene", "mdi:sofa"))
        self.assertEqual(list(reply["entities"]), ["light.synthetic_a", "light.synthetic_b"])
        self.assertEqual(reply["entities"]["light.synthetic_b"]["brightness"], 120)
        self.assertEqual((reply["entity_count"], reply["invalid_fields"]), (2, []))
        self.assertEqual(reply["metadata"], {"light.synthetic_a": {"entity_only": True}})

    async def test_exactly_one_get_is_dispatched_and_never_a_write(self):
        await self.run_read()
        self.assertEqual(self.calls, [("rest", "GET", self.ROUTE)])

    async def test_a_non_admin_refusal_is_a_closed_refusal(self):
        self.values[self.ROUTE] = AuthorizationError("forbidden")
        with self.assertRaises(GovernanceError) as error:
            await self.run_read()
        self.assertRefused("sources_unavailable", error)

    async def test_an_unknown_scene_is_a_closed_refusal(self):
        self.values[self.ROUTE] = HomeAssistantApiError("not found")
        with self.assertRaises(GovernanceError) as error:
            await self.run_read()
        self.assertRefused("sources_unavailable", error)

    async def test_a_reply_for_another_id_is_refused(self):
        self.values[self.ROUTE]["id"] = "other_scene"
        with self.assertRaises(GovernanceError) as error:
            await self.run_read()
        self.assertRefused("sources_unavailable", error)

    async def test_an_id_outside_the_grammar_is_refused_before_any_dispatch(self):
        for bad in ("../states", "a/b", "x" * 65, ""):
            with self.subTest(config_id=bad), self.assertRaises(GovernanceError):
                await self.run_read(bad)
        self.assertEqual(self.calls, [])

    async def test_more_than_the_entity_bound_is_refused_not_cut(self):
        self.values[self.ROUTE]["entities"] = {f"light.synthetic_{i}": {} for i in range(core.MAX_SCENE_ENTITIES + 1)}
        with self.assertRaises(GovernanceError) as error:
            await self.run_read()
        self.assertRefused("sources_unavailable", error)

    async def test_a_value_of_an_unexpected_kind_is_omitted_and_named(self):
        self.values[self.ROUTE]["icon"] = 5
        self.values[self.ROUTE]["unexpected"] = True
        reply = await self.run_read()
        self.assertEqual((reply["completeness"], reply["invalid_fields"]), ("partial", ["icon"]))
        self.assertIn("field_drift", reply["partial_reasons"])
        self.assertIsNone(reply["icon"])

    async def test_a_malformed_entity_key_is_dropped_and_named(self):
        self.values[self.ROUTE]["entities"]["not an entity"] = {}
        reply = await self.run_read()
        self.assertEqual(reply["entity_count"], 2)
        self.assertIn("malformed_rows", reply["partial_reasons"])

    async def test_a_secret_in_the_configuration_is_redacted(self):
        self.values[self.ROUTE]["entities"]["light.synthetic_a"] = {"state": "on", "note": SECRET}
        reply = await self.run_read()
        self.assertNotIn(SECRET, repr(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_reply_over_budget_is_refused(self):
        with self.assertRaises(GovernanceError) as error:
            await self.run_read(budget=200)
        self.assertRefused("sources_unavailable", error)


class CalendarEvents(Base):
    """One calendar's events in one window by one GET; since HAMCP-678 the uid is
    its own field, never the page identity."""

    ROUTE = ("/calendars/calendar.synthetic?start=2026-12-09T00%3A00%3A00Z"
             "&end=2026-12-10T00%3A00%3A00Z")
    START, END = "2026-12-09T00:00:00Z", "2026-12-10T00:00:00Z"

    def setUp(self):
        super().setUp()
        self.values[self.ROUTE] = [
            {"start": {"dateTime": "2026-12-09T09:00:00-06:00"}, "end": {"dateTime": "2026-12-09T10:00:00-06:00"},
             "summary": "Synthetic meeting", "description": "synthetic note", "location": "Synthetic room",
             "uid": EVENT_UID_NEEDLE + "-1", "recurrence_id": None, "rrule": "FREQ=WEEKLY"},
            {"start": {"date": "2026-12-09"}, "end": {"date": "2026-12-10"}, "summary": "Synthetic all day",
             "description": None, "location": None, "uid": EVENT_UID_NEEDLE + "-2",
             "recurrence_id": None, "rrule": None},
        ]

    async def run_list(self, **arguments):
        arguments.setdefault("entity_id", "calendar.synthetic")
        arguments.setdefault("start", self.START)
        arguments.setdefault("end", self.END)
        request = contracts.validate_list_arguments(arguments, contracts.CALENDAR_EVENTS)
        return await service.get_calendar_events(request, session_factory=self.factory,
                                                 known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                 budget=BUDGET)

    async def test_every_event_is_listed_with_its_fields_and_one_get(self):
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["completeness"]), (2, "complete"))
        first, second = reply["events"]
        self.assertEqual((first["summary"], first["start"], first["all_day"], first["recurring"]),
                         ("Synthetic meeting", "2026-12-09T09:00:00-06:00", False, True))
        self.assertEqual((first["description"], first["location"]), ("synthetic note", "Synthetic room"))
        self.assertEqual((second["start"], second["end"], second["all_day"], second["recurring"]),
                         ("2026-12-09", "2026-12-10", True, False))
        self.assertEqual(self.calls, [("rest", "GET", self.ROUTE)])

    async def test_the_event_uid_is_its_own_field_not_the_event_id(self):
        # HAMCP-678 (release 2.17.0 B3) supersedes "never returned": Core's
        # uid is returned as ``uid``; ``event_id`` stays position and hash.
        rows = (await self.run_list())["events"]
        self.assertEqual([row["uid"] for row in rows], [EVENT_UID_NEEDLE + "-1", EVENT_UID_NEEDLE + "-2"])
        self.assertFalse([row for row in rows if EVENT_UID_NEEDLE in row["event_id"]])

    async def test_a_window_that_is_not_ordered_or_not_a_timestamp_is_refused_before_any_dispatch(self):
        for bad in ({"start": self.END, "end": self.START}, {"end": self.START},
                    {"start": "2026-12-09"}, {"start": "2026-13-09T00:00:00Z"},
                    {"entity_id": "todo.synthetic"}, {"entity_id": "calendar.A/b"}):
            with self.subTest(bad=bad), self.assertRaises(GovernanceError):
                await self.run_list(**bad)
        self.assertEqual(self.calls, [])

    async def test_a_core_refusal_is_a_closed_refusal(self):
        self.values[self.ROUTE] = HomeAssistantApiError("bad request")
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        self.assertRefused("sources_unavailable", error)

    async def test_a_reply_that_is_not_a_list_is_refused(self):
        self.values[self.ROUTE] = {"events": []}
        with self.assertRaises(GovernanceError) as error:
            await self.run_list()
        self.assertRefused("sources_unavailable", error)

    async def test_a_malformed_start_is_withheld_and_named(self):
        self.values[self.ROUTE][0]["start"] = "2026-12-09"
        reply = await self.run_list()
        self.assertIsNone(reply["events"][0]["start"])
        self.assertEqual(reply["completeness"], "partial")
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_recurrence_id_marks_the_event_recurring(self):
        self.values[self.ROUTE][1]["recurrence_id"] = "2026-12-09"
        reply = await self.run_list()
        self.assertEqual([row["recurring"] for row in reply["events"]], [True, True])

    async def test_the_service_rechecks_the_window_before_any_read(self):
        # A request that bypassed the contract (end before start) is still refused.
        request = contracts.ListRequest(
            limit=10, cursor="",
            filters=(("entity_id", "calendar.synthetic"), ("start", self.END), ("end", self.START)))
        with self.assertRaises(GovernanceError) as error:
            await service.get_calendar_events(request, session_factory=self.factory,
                                              known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                              budget=BUDGET)
        self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
