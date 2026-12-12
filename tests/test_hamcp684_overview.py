"""HAMCP-684: ``get_overview`` returns the area name, Core's state, a repair's
``learn_more_url`` and, opt-in, the entities of each domain.

Release 2.17.0 plan row B7 (D2, nothing lost): the fields ha-mcp 9.2.0
``ha_get_overview`` returns that the cautious native overview withheld. The
entity rows follow ``_overview.py`` 357-368 ``entity_data`` (``friendly_name``,
falling back there to the entity_id, and ``state``) without the registry
``name`` the twin adds when it differs, which stays withheld. They are opt-in
(``include_entities``), one page at a time in entity_id order, with the
overview repeated above each page; ``domains`` keeps only those domains'
entities and requires ``include_entities``.

Fixtures model Home Assistant Core 2026.12.2 (``get_config`` ``state``,
``repairs/list_issues`` ``learn_more_url``). Everything is synthetic; no live
Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import ID_SECRET, SECRET, registry_row, state  # noqa: E402
from tests.test_hamcp591_native_overview import (  # noqa: E402
    AREAS, CONFIG, ENTITIES, ISSUE_A, ISSUES, NEEDLES, OverviewBase, area, issue, overview_states,
)
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.tools.native_reads import OVERVIEW_CURSORS, REPAIR_CURSORS  # noqa: E402

OVERVIEW = contracts.OVERVIEW
ALL_IDS = sorted(row["entity_id"] for row in overview_states())
ENTITY_KEYS = {"entity_id", "friendly_name", "state", "invalid_fields"}
PAGE_KEYS = {"count", "entities", "has_more", "next_cursor", "returned", "total", "truncated"}


def needle_names():
    """Each area's own name, so the order is checked too."""

    return {"synthetic_office": "Synthetic Office Name", "synthetic_kitchen": "Synthetic Kitchen Name",
            "synthetic_empty": "Synthetic Empty Name"}


class Base(OverviewBase):
    async def page(self, **arguments):
        return await self.read(arguments={"include_entities": True, **arguments})

    async def pages(self, **arguments):
        replies = [await self.page(**arguments)]
        while replies[-1]["has_more"]:
            replies.append(await self.page(cursor=replies[-1]["next_cursor"], **arguments))
        return replies

    async def page_refused(self, code, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.page(**arguments)
        self.assertEqual((error.exception.code, error.exception.details.get("reason")), (code, reason))


class AreaNameTests(Base):
    async def test_each_area_has_its_own_name_in_area_id_order(self):
        self.values[AREAS] = [dict(area(area_id), name=name) for area_id, name in needle_names().items()]
        reply = await self.read()
        self.assertEqual([(row["area_id"], row["name"]) for row in reply["area_analysis"]],
                         sorted(needle_names().items()))
        self.assertEqual(reply["invalid_fields"], [])
        self.assertPartial(reply, set())

    async def test_an_unreadable_name_is_null_and_named_and_the_area_is_kept(self):
        for name in (None, 7, ["synthetic"]):
            with self.subTest(name=name):
                self.values[AREAS] = [area("synthetic_office"), dict(area("synthetic_kitchen"), name=name),
                                      area("synthetic_empty")]
                reply = await self.read()
                rows = {row["area_id"]: row for row in reply["area_analysis"]}
                self.assertEqual(set(rows), {"synthetic_office", "synthetic_kitchen", "synthetic_empty"})
                self.assertIsNone(rows["synthetic_kitchen"]["name"])
                self.assertEqual(rows["synthetic_kitchen"]["count"], 3)
                self.assertEqual(rows["synthetic_office"]["name"], NEEDLES["area_name"])
                self.assertIn("area_registry.name", reply["invalid_fields"])
                self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_secret_in_a_name_is_redacted(self):
        self.values[AREAS] = [dict(area("synthetic_office"), name=f"Synthetic {SECRET} office")]
        reply = await self.read()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])


class CoreStateTests(Base):
    async def test_the_state_is_returned(self):
        self.values[CONFIG]["state"] = "RUNNING"
        reply = await self.read()
        self.assertEqual(reply["system_info"]["state"], "RUNNING")

    async def test_an_unreadable_state_is_null_and_named_and_the_rest_is_kept(self):
        for value in (None, 1, {"synthetic": "running"}, "absent"):
            with self.subTest(value=value):
                if value == "absent":
                    self.values[CONFIG].pop("state", None)
                else:
                    self.values[CONFIG]["state"] = value
                reply = await self.read()
                self.assertIsNone(reply["system_info"]["state"])
                self.assertEqual(reply["system_info"]["version"], "2026.11.3")
                self.assertIn("core_config.state", reply["invalid_fields"])
                self.assertIn("field_drift", reply["partial_reasons"])

    def test_list_services_reads_only_the_language_so_a_bad_state_does_not_change_it(self):
        # compatibility.py list_services reads core_config for the language
        # alone; the state's drift is the overview's.
        raw = {"version": "2026.12.2", "location_name": "x", "time_zone": "UTC", "language": "en", "state": 1}
        result = core_reads.project_info("core_config", raw)
        self.assertEqual(result.value["language"], "en")
        self.assertIs(result.value["state"], core_reads.INVALID)


class LearnMoreUrlTests(Base):
    async def test_the_url_is_returned_with_its_repair(self):
        reply = await self.read()
        self.assertEqual([row.get("learn_more_url") for row in reply["repairs"]],
                         [NEEDLES["learn_more_url"], NEEDLES["learn_more_url"]])
        self.assertNotIn("repairs.learn_more_url", reply["withheld"])

    async def test_a_null_url_is_null_and_an_absent_one_is_not_drift(self):
        absent = dict(ISSUE_A)
        del absent["learn_more_url"]
        self.values[ISSUES] = {"issues": [absent, issue("synthetic", "synthetic_null", learn_more_url=None)]}
        reply = await self.read()
        self.assertNotIn("learn_more_url", reply["repairs"][0])
        self.assertIsNone(reply["repairs"][1]["learn_more_url"])
        self.assertEqual(reply["invalid_fields"], [])
        self.assertPartial(reply, set())

    async def test_an_unreadable_url_is_withheld_and_named(self):
        self.values[ISSUES] = {"issues": [issue("synthetic", "synthetic_bad", learn_more_url=7)]}
        reply = await self.read()
        self.assertNotIn("learn_more_url", reply["repairs"][0])
        self.assertEqual(reply["repairs"][0]["issue_id"], "synthetic_bad")
        self.assertIn("repairs[0].learn_more_url", reply["invalid_fields"])
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_secret_in_a_url_is_redacted(self):
        self.values[ISSUES] = {"issues": [issue("synthetic", "synthetic_secret",
                                                learn_more_url=f"https://synthetic.invalid/?token={SECRET}")]}
        reply = await self.read()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def list_repairs(self):
        request = contracts.validate_list_arguments({}, contracts.REPAIRS)
        return await service.list_repairs(request, session_factory=self.factory,
                                          known_secrets=(SECRET, ID_SECRET), codec=REPAIR_CURSORS,
                                          budget=100_000)

    async def test_list_repairs_never_returns_it_and_does_not_need_it(self):
        reply = await self.list_repairs()
        self.assertNotIn(NEEDLES["learn_more_url"], json.dumps(reply))
        absent = dict(ISSUE_A)
        del absent["learn_more_url"]
        self.values[ISSUES] = {"issues": [absent, issue("synthetic", "synthetic_bad", learn_more_url=7)]}
        reply = await self.list_repairs()
        self.assertEqual(len(reply["repairs"]), 2)
        self.assertNotIn("learn_more_url", json.dumps(reply))
        # A bad url is the projection's drift (the row field is declared), but
        # list_repairs never names a field it does not return.
        self.assertEqual([row["invalid_fields"] for row in reply["repairs"]], [[], []])


class EntityPageTests(Base):
    async def test_without_the_opt_in_there_are_no_entity_rows(self):
        reply = await self.read()
        self.assertFalse(PAGE_KEYS & set(reply))
        self.assertNotIn(NEEDLES["friendly_name"], json.dumps(reply))

    async def test_every_entity_in_entity_id_order_with_the_overview_above(self):
        plain = await self.read()
        reply = await self.page()
        self.assertEqual([row["entity_id"] for row in reply["entities"]], ALL_IDS)
        for row in reply["entities"]:
            self.assertEqual(set(row), ENTITY_KEYS)
        rows = {row["entity_id"]: row for row in reply["entities"]}
        self.assertEqual(rows["light.synthetic_lamp"],
                         {"entity_id": "light.synthetic_lamp", "friendly_name": NEEDLES["friendly_name"],
                          "state": "on", "invalid_fields": []})
        # No friendly_name: null (the twin falls back to the entity_id).
        self.assertIsNone(rows["switch.synthetic_plug"]["friendly_name"])
        for key in set(plain) - {"schema", "completeness", "partial_reasons", "redaction", "sources"}:
            with self.subTest(key=key):
                self.assertEqual(reply[key], plain[key])
        self.assertEqual((reply["total"], reply["has_more"]), (len(ALL_IDS), False))

    async def test_only_the_friendly_name_attribute_is_returned(self):
        self.values["/states"] = [state("light.synthetic_lamp", "on", friendly_name="Synthetic lamp",
                                        icon="mdi:synthetic-icon-needle", synthetic="Synthetic-Attribute-Needle")]
        rendered = json.dumps(await self.page())
        self.assertNotIn("Synthetic-Attribute-Needle", rendered)
        self.assertNotIn("mdi:synthetic-icon-needle", rendered)

    async def test_the_registry_name_stays_withheld(self):
        self.values[ENTITIES] = [registry_row("light.synthetic_lamp", "synthetic_light",
                                              name="Synthetic-Registry-Name-Needle")]
        reply = await self.page()
        self.assertNotIn("Synthetic-Registry-Name-Needle", json.dumps(reply))
        self.assertIn("domain_stats.entities.name", reply["withheld"])

    async def test_the_domains_select_entity_rows_only(self):
        plain = await self.read()
        reply = await self.page(domains="update,light")
        self.assertEqual([row["entity_id"] for row in reply["entities"]],
                         [entity_id for entity_id in ALL_IDS if entity_id.split(".")[0] in ("light", "update")])
        # The counts still cover every domain (filtered_domains stays withheld).
        self.assertEqual(reply["domain_stats"], plain["domain_stats"])
        self.assertEqual(reply["system_summary"], plain["system_summary"])
        none = await self.page(domains="synthetic_absent")
        self.assertEqual((none["entities"], none["total"], none["has_more"]), ([], 0, False))

    async def test_pages_follow_the_cursor_and_repeat_the_overview(self):
        for domains in (None, "light,sensor,update"):
            with self.subTest(domains=domains):
                arguments = {"limit": 2} if domains is None else {"limit": 2, "domains": domains}
                replies = await self.pages(**arguments)
                expected = [entity_id for entity_id in ALL_IDS
                            if domains is None or entity_id.split(".")[0] in domains.split(",")]
                self.assertEqual([row["entity_id"] for reply in replies for row in reply["entities"]], expected)
                self.assertEqual(len(replies), (len(expected) + 1) // 2)
                for reply in replies:
                    self.assertEqual(reply["area_analysis"], replies[0]["area_analysis"])
                    self.assertEqual(reply["repairs"], replies[0]["repairs"])

    async def test_a_cursor_is_bound_to_its_domains(self):
        first = await self.page(limit=1, domains="light")
        for domains in ("sensor", "light,sensor", None):
            with self.subTest(domains=domains):
                arguments = {"limit": 1, "cursor": first["next_cursor"]}
                if domains is not None:
                    arguments["domains"] = domains
                await self.page_refused(ErrorCode.INVALID_CURSOR, "query_mismatch", **arguments)

    async def test_a_changed_entity_set_refuses_the_cursor(self):
        first = await self.page(limit=2)
        self.values["/states"] = [*overview_states(), state("light.synthetic_added", "on")]
        await self.page_refused(ErrorCode.STALE_CURSOR, "list_continuity_broken",
                                limit=2, cursor=first["next_cursor"])

    async def test_a_cursor_of_another_list_is_refused(self):
        await self.page_refused(ErrorCode.INVALID_CURSOR, "integrity_or_format_invalid", cursor="synthetic")

    async def test_unreadable_entity_fields_are_null_and_named(self):
        self.values["/states"] = [
            state("light.synthetic_bad_name", "on", friendly_name=7),
            dict(state("light.synthetic_bad_state", "on"), state=None),
            dict(state("light.synthetic_bad_attributes", "on"), attributes="synthetic"),
            state("light.synthetic_good", "off", friendly_name="Synthetic good"),
        ]
        reply = await self.page()
        rows = {row["entity_id"]: row for row in reply["entities"]}
        self.assertEqual(rows["light.synthetic_bad_name"]["invalid_fields"], ["friendly_name"])
        self.assertIsNone(rows["light.synthetic_bad_name"]["friendly_name"])
        self.assertEqual(rows["light.synthetic_bad_name"]["state"], "on")
        bad_state = rows["light.synthetic_bad_state"]
        self.assertEqual((bad_state["state"], bad_state["invalid_fields"]), (None, ["state"]))
        self.assertEqual(rows["light.synthetic_bad_attributes"]["invalid_fields"], ["attributes"])
        self.assertEqual(rows["light.synthetic_good"]["invalid_fields"], [])
        self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_secret_in_a_friendly_name_or_state_is_redacted(self):
        self.values["/states"] = [state("light.synthetic_lamp", f"on {SECRET}", friendly_name=f"Lamp {SECRET}")]
        reply = await self.page()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertIn("redacted_by_policy", reply["partial_reasons"])
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 2)


class RefusalTests(Base):
    """A cursor or ``domains`` without ``include_entities`` is refused before
    any read."""

    async def test_paging_arguments_without_the_opt_in_send_nothing(self):
        for arguments in ({"domains": "light"}, {"include_entities": False, "domains": "light"},
                          {"cursor": "synthetic"}, {"include_entities": False, "cursor": "synthetic"}):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                request = contracts.validate_list_arguments(arguments, OVERVIEW)
                with self.assertRaises(GovernanceError) as error:
                    await service.get_overview(request, session_factory=self.factory,
                                               known_secrets=(SECRET,), codec=OVERVIEW_CURSORS, budget=100_000)
                self.assertEqual(error.exception.details.get("reason"), "invalid_arguments")
                self.assertEqual(self.calls, [])

    async def test_a_bad_cursor_is_refused_before_any_read(self):
        with self.assertRaises(GovernanceError):
            await self.page(cursor="synthetic")
        self.assertEqual(self.calls, [])

    def test_the_domains_are_validated(self):
        for value in ("", "Light", "light,", ",light", "light,,sensor", "light sensor", "light;sensor",
                      "x" * 65, ",".join(f"d{index}" for index in range(contracts.MAX_OVERVIEW_DOMAINS + 1))):
            with self.subTest(value=value[:40]):
                with self.assertRaises(GovernanceError):
                    contracts.validate_list_arguments({"include_entities": True, "domains": value}, OVERVIEW)
        upper = ",".join(f"d{index}" for index in range(contracts.MAX_OVERVIEW_DOMAINS))
        request = contracts.validate_list_arguments({"include_entities": True, "domains": upper}, OVERVIEW)
        self.assertEqual(request.get("domains"), upper)

    def test_include_entities_is_a_boolean(self):
        for value in ("true", 1, "yes"):
            with self.subTest(value=value):
                with self.assertRaises(GovernanceError):
                    contracts.validate_list_arguments({"include_entities": value}, OVERVIEW)


class ContractTests(unittest.TestCase):
    def test_the_withheld_names(self):
        self.assertEqual(contracts.OVERVIEW_WITHHELD, (
            "ai_insights", "area_analysis.domains", "domain_stats.entities.name", "domain_stats.states_summary",
            "ha_mcp_update", "pagination", "repairs.translation_placeholders", "system_info.base_url",
            "system_summary.filtered_domains", "system_summary.total_services"))

    def test_the_new_row_fields(self):
        self.assertEqual(core.ROW_FIELDS["core_config"]["state"], core.STR)
        self.assertEqual(core.ROW_FIELDS["repair_issues"]["learn_more_url"], core.OPTIONAL_STR)
        self.assertIn("learn_more_url", core.OPTIONAL_FIELDS["repair_issues"])
        self.assertNotIn("state", core.OPTIONAL_FIELDS.get("core_config", frozenset()))

    def test_the_overview_contract(self):
        self.assertEqual((OVERVIEW.row_key, OVERVIEW.identity), ("entities", "entity_id"))
        self.assertEqual([item.name for item in OVERVIEW.filters], ["include_entities", "domains"])
        self.assertFalse(any(item.required for item in OVERVIEW.filters))


if __name__ == "__main__":
    unittest.main()
