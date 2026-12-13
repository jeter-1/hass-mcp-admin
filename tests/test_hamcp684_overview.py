"""HAMCP-684: ``get_overview`` returns the area name, Core's state, a repair's
``learn_more_url`` and ``translation_placeholders`` and, opt-in, the
entities of each domain.

Release 2.17.0 plan row B7 (D2, nothing lost): the fields ha-mcp 9.2.0
``ha_get_overview`` returns that the cautious native overview withheld. The
entity rows follow ``_overview.py`` 357-368 ``entity_data`` (``friendly_name``,
falling back there to the entity_id, and ``state``) without the registry
``name`` the twin adds when it differs, which stays withheld. They are opt-in
(``include_entities``), one page at a time in entity_id order, with the
overview repeated above each page; ``domains`` keeps only those domains'
entities and requires ``include_entities``.

Fixtures model Home Assistant Core 2026.12.2 (``get_config`` ``state``,
``repairs/list_issues`` ``learn_more_url`` and ``translation_placeholders``). Everything is synthetic; no live
Home Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import BUDGET, ID_SECRET, SECRET, registry_row, state  # noqa: E402
from tests.test_hamcp591_native_overview import (  # noqa: E402
    AREAS, CONFIG, ENTITIES, ISSUE_A, ISSUES, NEEDLES, OverviewBase, area, issue, overview_states,
)
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.native_reads.service import _compact  # noqa: E402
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


def sized(chars):
    """One placeholder mapping of exactly ``chars`` characters of compact JSON."""

    value = {"k": "x" * (chars - len('{"k":""}'))}
    assert len(_compact(value)) == chars
    return value


class PlaceholderTests(Base):
    async def test_the_placeholders_are_returned_with_their_repair(self):
        reply = await self.read()
        self.assertEqual([row["translation_placeholders"] for row in reply["repairs"]],
                         [{"name": NEEDLES["placeholder"]}] * 2)
        self.assertNotIn("repairs.translation_placeholders", reply["withheld"])
        self.assertPartial(reply, set())

    async def test_null_is_null_and_absent_is_not_drift(self):
        absent = dict(ISSUE_A)
        del absent["translation_placeholders"]
        self.values[ISSUES] = {"issues": [absent, issue("synthetic", "synthetic_null", translation_placeholders=None),
                                          issue("synthetic", "synthetic_empty", translation_placeholders={})]}
        reply = await self.read()
        self.assertNotIn("translation_placeholders", reply["repairs"][0])
        self.assertIsNone(reply["repairs"][1]["translation_placeholders"])
        self.assertEqual(reply["repairs"][2]["translation_placeholders"], {})
        self.assertEqual(reply["invalid_fields"], [])
        self.assertPartial(reply, set())

    async def test_a_mapping_outside_the_bound_is_withheld_and_named_and_the_issue_kept(self):
        many = {f"k{index:02d}": "v" for index in range(contracts.MAX_REPAIR_PLACEHOLDERS + 1)}
        for value in ([], "synthetic", 7, True, {"k": 1}, {"k": None}, {"k": {"n": "v"}}, {"k": ["v"]}, {1: "v"},
                      many, sized(contracts.MAX_REPAIR_PLACEHOLDER_CHARS + 1)):
            with self.subTest(value=str(value)[:40]):
                self.values[ISSUES] = {"issues": [issue("synthetic", "synthetic_bad", translation_placeholders=value),
                                                  ISSUE_A]}
                reply = await self.read()
                self.assertNotIn("translation_placeholders", reply["repairs"][0])
                self.assertEqual(reply["repairs"][0]["issue_id"], "synthetic_bad")
                self.assertEqual(reply["repairs"][1]["translation_placeholders"], {"name": NEEDLES["placeholder"]})
                self.assertEqual(reply["invalid_fields"], ["repairs[0].translation_placeholders"])
                self.assertIn("field_drift", reply["partial_reasons"])

    async def test_a_mapping_at_the_bound_is_returned(self):
        most = {f"k{index:02d}": "v" for index in range(contracts.MAX_REPAIR_PLACEHOLDERS)}
        for value in (most, sized(contracts.MAX_REPAIR_PLACEHOLDER_CHARS)):
            with self.subTest(size=len(_compact(value))):
                self.values[ISSUES] = {"issues": [issue("synthetic", "synthetic_most", translation_placeholders=value)]}
                reply = await self.read()
                self.assertEqual(reply["repairs"][0]["translation_placeholders"], value)
                self.assertEqual(reply["invalid_fields"], [])
                self.assertPartial(reply, set())

    async def test_a_secret_in_a_key_or_value_is_redacted(self):
        for value in ({"host": f"synthetic-{SECRET}"}, {f"synthetic_{SECRET}": "v"}):
            with self.subTest(key=next(iter(value))[:9]):
                self.values[ISSUES] = {"issues": [
                    issue("synthetic", "synthetic_secret", translation_placeholders=value)]}
                reply = await self.read()
                self.assertNotIn(SECRET, json.dumps(reply))
                self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_the_returned_mappings_share_the_total_in_core_order(self):
        # Eight mappings at the per-repair bound fill the total exactly; from
        # the first past it on, each is omitted and counted, a null is kept.
        per = contracts.MAX_REPAIR_PLACEHOLDER_CHARS
        fill = contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS // per
        self.assertEqual(fill * per, contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS)
        values = [sized(per)] * fill + [{"k": "v"}, None, {}]
        self.values[ISSUES] = {"issues": [issue("synthetic", f"synthetic_{index:02d}", translation_placeholders=value)
                                          for index, value in enumerate(values)]}
        reply = await self.read()
        self.assertEqual([row.get("translation_placeholders", "omitted") for row in reply["repairs"]],
                         [sized(per)] * fill + ["omitted", None, "omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 2)
        self.assertEqual(reply["invalid_fields"], [])
        self.assertPartial(reply, {"truncated_text"})

    async def test_an_omitted_mapping_frees_no_room_for_a_later_one(self):
        # 16 characters short of the total, a full mapping goes past it; a
        # 9-character mapping after it would fit the room left before it, but
        # from the first past the total on, each is omitted.
        per = contracts.MAX_REPAIR_PLACEHOLDER_CHARS
        fill = contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS // per
        values = [sized(per)] * (fill - 1) + [sized(per - 16), sized(per), sized(9)]
        self.values[ISSUES] = {"issues": [issue("synthetic", f"synthetic_{index:02d}", translation_placeholders=value)
                                          for index, value in enumerate(values)]}
        reply = await self.read()
        self.assertEqual([row.get("translation_placeholders", "omitted") for row in reply["repairs"]],
                         [sized(per)] * (fill - 1) + [sized(per - 16), "omitted", "omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 2)

    async def test_a_reply_at_every_cap_with_the_largest_mappings_fits(self):
        # The CapTests house, each repair at the per-repair bound: the total
        # keeps the reply under the budget instead of refusing it.
        rows = [state(f"synthetic_integration_domain_{index:03d}.synthetic", "unknown") for index in range(101)]
        rows += [state(f"update.synthetic_long_update_entity_object_id_{index:03d}", "on") for index in range(65)]
        self.values["/states"] = rows
        self.values[ENTITIES] = []
        self.values[AREAS] = [{**area(f"synthetic_long_area_identifier_{index:03d}"),
                               "name": f"Synthetic Long Area Display Name {index:03d}"} for index in range(101)]
        largest = {f"k{index:02d}": "v" * 20 for index in range(contracts.MAX_REPAIR_PLACEHOLDERS)}
        self.assertLessEqual(len(_compact(largest)), contracts.MAX_REPAIR_PLACEHOLDER_CHARS)
        self.values[ISSUES] = {"issues": [
            issue("synthetic_integration_domain", f"synthetic_long_repair_issue_identifier_{index:03d}",
                  translation_key="synthetic_long_translation_key_for_a_repair", breaks_in_ha_version="2027.12.0",
                  issue_domain="synthetic_integration_domain", is_fixable=True,
                  learn_more_url="https://synthetic.invalid/integrations/synthetic_integration_domain/"
                                 "#synthetic-long-repair-anchor",
                  translation_placeholders=largest)
            for index in range(51)]}
        reply = await self.read()
        kept = contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS // len(_compact(largest))
        self.assertEqual(sum("translation_placeholders" in row for row in reply["repairs"]), kept)
        self.assertEqual(reply["redaction"]["truncated_field_count"], contracts.MAX_REPAIRS - kept)
        self.assertIn("truncated_text", reply["partial_reasons"])
        page = await self.read_entities()
        # 53,090 of 55,904 measured, and an entity page still holds 20 rows.
        self.assertGreaterEqual(len(page["entities"]), 10)
        self.assertLess(len(service._compact(reply)), BUDGET)

    async def list_repairs(self):
        request = contracts.validate_list_arguments({}, contracts.REPAIRS)
        return await service.list_repairs(request, session_factory=self.factory,
                                          known_secrets=(SECRET, ID_SECRET), codec=REPAIR_CURSORS,
                                          budget=100_000)

    async def test_list_repairs_never_returns_them_and_does_not_need_them(self):
        reply = await self.list_repairs()
        self.assertNotIn(NEEDLES["placeholder"], json.dumps(reply))
        absent = dict(ISSUE_A)
        del absent["translation_placeholders"]
        self.values[ISSUES] = {"issues": [absent, issue("synthetic", "synthetic_bad", translation_placeholders=7)]}
        reply = await self.list_repairs()
        self.assertEqual(len(reply["repairs"]), 2)
        self.assertNotIn("translation_placeholders", json.dumps(reply))
        self.assertEqual([row["invalid_fields"] for row in reply["repairs"]], [[], []])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))


def named(chars):
    """An area name of exactly ``chars`` characters of compact JSON."""

    value = "n" * (chars - 2)
    assert len(_compact(value)) == chars
    return value


def url(chars):
    """A ``learn_more_url`` of exactly ``chars`` characters of compact JSON."""

    value = "https://synthetic.invalid/" + "z" * (chars - 28)
    assert len(_compact(value)) == chars
    return value


class HeadroomTests(Base):
    """B7-HEADROOM-01: the area names and the ``learn_more_url`` values each
    share a total, so a reply at every cap leaves room for an entity page; a
    head too large for a page refuses as the overview alone does."""

    def cap_house(self, name_chars, url_chars, placeholders=None):
        # The CapTests house: 101 domains, 65 update ids, 101 areas, 51 repairs.
        rows = [state(f"synthetic_integration_domain_{index:03d}.synthetic", "unknown") for index in range(101)]
        rows += [state(f"update.synthetic_long_update_entity_object_id_{index:03d}", "on") for index in range(65)]
        self.values["/states"] = rows
        self.values[ENTITIES] = []
        self.values[AREAS] = [{**area(f"synthetic_long_area_identifier_{index:03d}"), "name": named(name_chars)}
                              for index in range(101)]
        extra = {} if placeholders is None else {"translation_placeholders": placeholders}
        self.values[ISSUES] = {"issues": [
            issue("synthetic_integration_domain", f"synthetic_long_repair_issue_identifier_{index:03d}",
                  translation_key="synthetic_long_translation_key_for_a_repair", breaks_in_ha_version="2027.12.0",
                  issue_domain="synthetic_integration_domain", is_fixable=True,
                  learn_more_url=url(url_chars), **extra)
            for index in range(51)]}

    def kept(self, rows, field_name):
        return [field_name in row for row in rows]

    async def assertOmittedPastTheTotals(self, name_chars, url_chars):
        self.cap_house(name_chars, url_chars)
        names = contracts.MAX_OVERVIEW_AREA_NAME_TOTAL_CHARS // name_chars
        urls = contracts.MAX_REPAIR_LEARN_MORE_URL_TOTAL_CHARS // url_chars
        omitted = contracts.MAX_OVERVIEW_AREAS - names + contracts.MAX_REPAIRS - urls
        plain = await self.read()
        page = await self.read_entities()
        for reply in (plain, page):
            self.assertEqual(self.kept(reply["area_analysis"], "name"),
                             [True] * names + [False] * (contracts.MAX_OVERVIEW_AREAS - names))
            self.assertEqual(self.kept(reply["repairs"], "learn_more_url"),
                             [True] * urls + [False] * (contracts.MAX_REPAIRS - urls))
            self.assertEqual(reply["redaction"]["truncated_field_count"], omitted)
            self.assertIn("truncated_text", reply["partial_reasons"])
        self.assertEqual((page["area_analysis"], page["repairs"]), (plain["area_analysis"], plain["repairs"]))
        self.assertGreaterEqual(len(page["entities"]), 1)
        return plain

    async def test_63_character_names_and_151_character_urls_are_omitted_past_the_totals(self):
        # Compact 65 and 153: 61 names and 32 URLs are kept, 39 and 18 counted.
        await self.assertOmittedPastTheTotals(65, 153)

    async def test_70_character_names_and_160_character_urls_are_omitted_past_the_totals(self):
        await self.assertOmittedPastTheTotals(72, 162)

    async def test_with_every_total_exactly_full_nothing_is_omitted_and_a_page_holds_rows(self):
        # Names 100 x 40, URLs 50 x 100, placeholders 48 x 82 + 2 x 80: each
        # total exactly full, nothing omitted.
        placeholders = [sized(82)] * 48 + [sized(80)] * 3
        self.assertEqual(sum(len(_compact(value)) for value in placeholders[:contracts.MAX_REPAIRS]),
                         contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS)
        self.cap_house(contracts.MAX_OVERVIEW_AREA_NAME_TOTAL_CHARS // contracts.MAX_OVERVIEW_AREAS,
                       contracts.MAX_REPAIR_LEARN_MORE_URL_TOTAL_CHARS // contracts.MAX_REPAIRS)
        for index, row in enumerate(self.values[ISSUES]["issues"]):
            row["translation_placeholders"] = placeholders[index]
        plain = await self.read()
        self.assertEqual(plain["redaction"]["truncated_field_count"], 0)
        self.assertNotIn("truncated_text", plain["partial_reasons"])
        self.assertTrue(all(self.kept(plain["area_analysis"], "name")))
        self.assertTrue(all(self.kept(plain["repairs"], "learn_more_url")))
        # 54,874 of 55,904 measured (SECURITY.md); a default page holds 5 rows.
        self.assertLess(len(_compact(plain)), BUDGET)
        page = await self.read_entities()
        self.assertGreaterEqual(len(page["entities"]), 1)
        self.assertEqual(page["redaction"]["truncated_field_count"], 0)

    async def test_names_share_the_total_in_area_id_order_and_a_null_is_not_counted(self):
        # 40 x 99 + 40 fill the total exactly past a null; the 10 after it is omitted.
        values = [named(99)] * 40 + [None, named(40), named(10)]
        self.values[AREAS] = [{**area(f"synthetic_area_{index:03d}"), "name": value}
                              for index, value in enumerate(values)]
        reply = await self.read()
        self.assertEqual([row.get("name", "omitted") for row in reply["area_analysis"]], values[:-1] + ["omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)
        self.assertIn("truncated_text", reply["partial_reasons"])

    async def test_an_omitted_name_frees_no_room_for_a_later_one(self):
        # One character past the total; the 10 after it would fit the room
        # left before it, but from the first past the total on, each is omitted.
        values = [named(99)] * 40 + [named(41), named(10)]
        self.values[AREAS] = [{**area(f"synthetic_area_{index:03d}"), "name": value}
                              for index, value in enumerate(values)]
        reply = await self.read()
        self.assertEqual([row.get("name", "omitted") for row in reply["area_analysis"]],
                         values[:40] + ["omitted", "omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 2)

    async def test_urls_share_the_total_in_core_order_and_a_null_is_not_counted(self):
        # 31 x 160 + 40 fill the total exactly past a null; the 30 after it is omitted.
        values = [url(160)] * 31 + [None, url(40), url(30)]
        self.values[ISSUES] = {"issues": [issue("synthetic", f"synthetic_{index:02d}", learn_more_url=value)
                                          for index, value in enumerate(values)]}
        reply = await self.read()
        self.assertEqual([row.get("learn_more_url", "omitted") for row in reply["repairs"]],
                         values[:-1] + ["omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)
        self.assertIn("truncated_text", reply["partial_reasons"])

    async def test_an_omitted_url_frees_no_room_for_a_later_one(self):
        values = [url(160)] * 31 + [url(41), url(30)]
        self.values[ISSUES] = {"issues": [issue("synthetic", f"synthetic_{index:02d}", learn_more_url=value)
                                          for index, value in enumerate(values)]}
        reply = await self.read()
        self.assertEqual([row.get("learn_more_url", "omitted") for row in reply["repairs"]],
                         values[:31] + ["omitted", "omitted"])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 2)

    async def test_only_the_returned_areas_share_the_name_total(self):
        # The 101st area is cut by the cap before the names are bounded.
        values = [named(40)] * 100 + [named(500)]
        self.values[AREAS] = [{**area(f"synthetic_area_{index:03d}"), "name": value}
                              for index, value in enumerate(values)]
        reply = await self.read()
        self.assertEqual([row["name"] for row in reply["area_analysis"]], values[:100])
        self.assertEqual(reply["redaction"]["truncated_field_count"], 0)

    async def unavailable(self, **kwargs):
        # The closed refusal's code, not only its reason (B7-ERR-01): the
        # page-size error is an internal_server_error.
        with self.assertRaises(GovernanceError) as error:
            await self.read(**kwargs)
        self.assertRefused("sources_unavailable", error)
        self.assertEqual(error.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)

    async def test_a_head_too_large_for_a_page_refuses_on_both_paths(self):
        self.cap_house(72, 162)
        size = len(_compact(await self.read()))
        for budget in (size, size + 1):
            with self.subTest(budget=budget):
                await self.read(budget=budget)
                await self.unavailable(budget=budget, arguments={"include_entities": True})
        for budget in (size - 1, 1000):
            with self.subTest(budget=budget):
                await self.unavailable(budget=budget)
                await self.unavailable(budget=budget, arguments={"include_entities": True})

    async def test_only_the_page_size_error_becomes_the_refusal(self):
        # Today the lister raises no other GovernanceError once the cursor is
        # checked; one it might raise later passes through unchanged.
        other = GovernanceError(ErrorCode.INVALID_CURSOR, details={"reason": "synthetic_other_reason"})
        with mock.patch.object(service, "_list", side_effect=other):
            with self.assertRaises(GovernanceError) as error:
                await self.read_entities()
        self.assertIs(error.exception, other)
        size = GovernanceError(ErrorCode.INTERNAL_SERVER_ERROR, details={"reason": "page_exceeds_response_limit"})
        with mock.patch.object(service, "_list", side_effect=size):
            await self.unavailable(arguments={"include_entities": True})


class SecurityDocTests(unittest.TestCase):
    """The bounded-reply totals (B7-HEADROOM-01) and the hidden entity rows
    (B7-VIS-01) are documented."""

    text = " ".join((ROOT / "docs" / "SECURITY.md").read_text(encoding="utf-8").split())

    def test_the_totals_are_documented(self):
        for phrase in (f"the returned area names share {contracts.MAX_OVERVIEW_AREA_NAME_TOTAL_CHARS:,} characters",
                       f"`learn_more_url` values share {contracts.MAX_REPAIR_LEARN_MORE_URL_TOTAL_CHARS:,}",
                       f"placeholders' {contracts.MAX_REPAIR_PLACEHOLDER_TOTAL_CHARS:,}",
                       "refuses as `sources_unavailable` on both paths, never as an internal error"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.text)

    def test_the_pre_2_17_0_size_is_labelled(self):
        # B7-DOC-01: 38,671 is the size before the 2.17.0 fields.
        self.assertIn("Before 2.17.0, a reply at these caps with realistic id lengths used 38,671", self.text)
        self.assertNotIn("uses 38,671", self.text)

    def test_hidden_entity_rows_are_documented(self):
        self.assertIn("with `include_entities`, a hidden entity's row, with its `friendly_name` and `state`, "
                      "is also returned", self.text)


class KindTests(unittest.TestCase):
    """D12 J3 limit: one new ``_kind_valid`` kind, at one field."""

    def test_the_kind_is_used_at_exactly_one_field(self):
        self.assertEqual([(row, field) for row, fields in core.ROW_FIELDS.items()
                          for field, kind in fields.items() if kind == core.OPTIONAL_MAPPING],
                         [("repair_issues", "translation_placeholders")])

    def test_the_runtime_names_the_kind_only_where_it_is_defined_used_and_checked(self):
        package = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
        found = {}
        for path in sorted(package.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            count = text.count("OPTIONAL_MAPPING") + text.count('"mapping|None"')
            if count:
                found[path.relative_to(package).as_posix()] = count
        # The definition (name and literal), the one row field, and the check.
        self.assertEqual(found, {"search/core_contracts.py": 3, "search/core_reads.py": 1})

    def test_the_kind_accepts_null_or_a_dict_only(self):
        for value in (None, {}, {"k": "v"}):
            self.assertTrue(core_reads._kind_valid(core.OPTIONAL_MAPPING, value))
        for value in ([], (), "", "k", 0, False, ["k", "v"]):
            with self.subTest(value=value):
                self.assertFalse(core_reads._kind_valid(core.OPTIONAL_MAPPING, value))

    def test_the_projection_checks_it(self):
        raw = {"issues": [dict(ISSUE_A, translation_placeholders=[])]}
        result = core_reads.project_repair_issues(raw)
        self.assertIs(result.value[0]["translation_placeholders"], core_reads.INVALID)
        self.assertIn("field_drift", result.partial)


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

    async def test_a_domain_matches_whole_domains_never_a_prefix(self):
        # "light_synthetic" starts with "light" but is another domain.
        self.values["/states"] = [*overview_states(), state("light_synthetic.lamp", "on")]
        reply = await self.page(domains="light")
        self.assertEqual([row["entity_id"] for row in reply["entities"]],
                         [entity_id for entity_id in ALL_IDS if entity_id.split(".")[0] == "light"])
        self.assertNotIn("light_synthetic.lamp", json.dumps(reply["entities"]))
        other = await self.page(domains="light_synthetic")
        self.assertEqual([row["entity_id"] for row in other["entities"]], ["light_synthetic.lamp"])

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
            "ha_mcp_update", "pagination", "system_info.base_url",
            "system_summary.filtered_domains", "system_summary.total_services"))

    def test_the_new_row_fields(self):
        self.assertEqual(core.ROW_FIELDS["core_config"]["state"], core.STR)
        self.assertEqual(core.ROW_FIELDS["repair_issues"]["learn_more_url"], core.OPTIONAL_STR)
        self.assertIn("learn_more_url", core.OPTIONAL_FIELDS["repair_issues"])
        self.assertEqual(core.ROW_FIELDS["repair_issues"]["translation_placeholders"], core.OPTIONAL_MAPPING)
        self.assertIn("translation_placeholders", core.OPTIONAL_FIELDS["repair_issues"])
        self.assertNotIn("state", core.OPTIONAL_FIELDS.get("core_config", frozenset()))

    def test_the_overview_contract(self):
        self.assertEqual((OVERVIEW.row_key, OVERVIEW.identity), ("entities", "entity_id"))
        self.assertEqual([item.name for item in OVERVIEW.filters], ["include_entities", "domains"])
        self.assertFalse(any(item.required for item in OVERVIEW.filters))


if __name__ == "__main__":
    unittest.main()
