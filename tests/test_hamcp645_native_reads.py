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
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    BUDGET, ID_SECRET, SECRET, Base, registry_row, state,
)
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

# tool name -> (contract constant, schema, reads, row list key, identity, Core command or path)
PROPOSED = {
    "list_config_entries": ("CONFIG_ENTRIES", "config-entry-list-v1", ("config_entries", "log_levels"),
                            "config_entries", "entry_id", "config_entries/get"),
    "list_repairs": ("REPAIRS", "repair-list-v1", ("repair_issues",), "repairs", "repair_id",
                     "repairs/list_issues"),
    "list_dead_entities": ("DEAD_ENTITIES", "dead-entity-list-v1", ("state_rows", "entity_registry_rows"),
                           "dead_entities", "entity_id", "GET /states + config/entity_registry/list"),
    "get_calendar_events": ("CALENDAR_EVENTS", "calendar-events-v1", ("calendar_events",), "events",
                            "uid", "GET /calendars/<entity_id>"),
    "get_scene_config": ("SCENE_CONFIG", "scene-config-v1", ("scene_config",), "", "", "scene config"),
    "get_todo_items": ("TODO_ITEMS", "todo-items-v1", ("todo_items",), "items", "uid", "todo/item/list"),
    "list_config_flows": ("CONFIG_FLOWS", "config-flow-list-v1", ("config_flows",), "flows", "flow_id",
                          "config_entries/flow/progress"),
    "list_persons": ("PERSONS", "person-list-v1", ("person_list",), "persons", "id", "person/list"),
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
                                 ("read", "read", "none", False, ["direct_ha_api"]))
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

    async def test_a_disabled_entity_is_not_dead(self):
        reply = await self.run_list()
        self.assertNotIn("sensor.synthetic_disabled", {row["entity_id"] for row in reply["dead_entities"]})


if __name__ == "__main__":
    unittest.main()
