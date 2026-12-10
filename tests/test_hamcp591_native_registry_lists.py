"""HAMCP-591: native read-only label, category and group lists.

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): ``list_labels``, ``list_categories`` and
``list_groups`` replace the delegated ``ha_config_get_label``,
``ha_config_get_category`` and ``ha_config_list_groups`` reads; no personal
fields (B1); a group's ``context`` is kept with its ``user_id`` (B2). The
category read goes through the additive Q-A ``scoped_rows`` row.

Fixtures model Home Assistant Core 2026.11.3 rows: label and category
registry ``_entry_dict`` (``components/config/label_registry.py`` and
``category_registry.py``) and a group state object
(``components/group/entity.py``: ``entity_id`` members, ``order``, ``auto``).
Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp591_native_lists import (  # noqa: E402
    ATTRIBUTE_NEEDLE, BUDGET, CONTEXT_NEEDLE, ID_SECRET, SECRET, Base, SyntheticWebSocket, state,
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
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

LABELS, CATEGORIES, GROUPS = contracts.LABELS, contracts.CATEGORIES, contracts.GROUPS
LABEL_READ = "config/label_registry/list"
CATEGORY_READ = "config/category_registry/list"
# Category ids are ULIDs in Core.
CATEGORY_1 = "01JQSYNTHETIC0000000000001"
CATEGORY_2 = "01JQSYNTHETIC0000000000002"
CATEGORY_3 = "01JQSYNTHETIC0000000000003"
SERVICES = {
    LABELS.name: service.list_labels, CATEGORIES.name: service.list_categories, GROUPS.name: service.list_groups,
}
TOOLS = {
    LABELS.name: tool_module.registered_labels_tool, CATEGORIES.name: tool_module.registered_categories_tool,
    GROUPS.name: tool_module.registered_groups_tool,
}


def label(label_id, **values):
    # Core 2026.11.3 label registry ``_entry_dict`` keys.
    return {"color": None, "created_at": 1700000000.5, "description": None, "icon": None,
            "label_id": label_id, "name": f"Synthetic {label_id}", "modified_at": 1700000100.25, **values}


def category(category_id, **values):
    # Core 2026.11.3 category registry ``_entry_dict`` keys.
    return {"category_id": category_id, "created_at": 1700000000.0, "icon": None,
            "modified_at": 1700000000.0, "name": f"Synthetic {category_id[-1]}", **values}


def group(object_id, value="on", /, **attributes):
    return state(f"group.{object_id}", value, **attributes)


class ScopedWebSocket(SyntheticWebSocket):
    """A scoped command answers from ``"<type>#<scope>"``."""

    async def command(self, payload):
        self.calls.append(("command", copy.deepcopy(payload)))
        key = f"{payload['type']}#{payload['scope']}" if "scope" in payload else payload["type"]
        value = self.values[key]
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)


class RegistryBase(Base):
    def setUp(self):
        super().setUp()
        self.socket = ScopedWebSocket(self.values, self.calls)
        self.values[LABEL_READ] = [
            label("synthetic_kitchen", color="indigo", icon="mdi:tag", description="Synthetic description"),
            label("synthetic_away"),
            label("synthetic_zone", synthetic_future_key=ATTRIBUTE_NEEDLE),
        ]
        self.values[f"{CATEGORY_READ}#automation"] = [
            category(CATEGORY_2, synthetic_future_key=ATTRIBUTE_NEEDLE),
            category(CATEGORY_1, icon="mdi:broom", name="Synthetic upkeep"),
        ]
        self.values[f"{CATEGORY_READ}#script"] = [category(CATEGORY_3)]
        # The codec key is per process; one codec per tool, as at runtime.
        self.codecs = {name: CursorCodec(name) for name in SERVICES}

    async def run_list(self, contract, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, contract)
        return await SERVICES[contract.name](request, session_factory=self.factory,
                                             known_secrets=(SECRET, ID_SECRET),
                                             codec=self.codecs[contract.name], budget=budget)

    async def refused(self, contract, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(contract, **arguments)
        self.assertRefused(reason, error)

    def rows(self, contract, reply):
        return {row[contract.identity]: row for row in reply[contract.row_key]}


class LabelTests(RegistryBase):
    async def test_every_label_is_projected_in_id_order(self):
        reply = await self.run_list(LABELS)
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"], reply["total"]),
                         ("label-list-v1", "complete", [], 3))
        rows = self.rows(LABELS, reply)
        self.assertEqual(list(rows), ["synthetic_away", "synthetic_kitchen", "synthetic_zone"])
        self.assertEqual(rows["synthetic_kitchen"], {
            "label_id": "synthetic_kitchen", "name": "Synthetic synthetic_kitchen", "color": "indigo",
            "icon": "mdi:tag", "description": "Synthetic description", "created_at": 1700000000.5,
            "modified_at": 1700000100.25, "invalid_fields": []})
        self.assertEqual([source["source"] for source in reply["sources"]], ["label_rows"])

    async def test_unknown_core_keys_are_never_returned(self):
        self.assertNotIn(ATTRIBUTE_NEEDLE, json.dumps(await self.run_list(LABELS)))
        self.assertNotIn("synthetic_future_key", json.dumps(await self.run_list(LABELS)))

    async def test_drift_withholds_each_value_and_is_partial(self):
        self.values[LABEL_READ] = [
            label("synthetic_a", color=5, created_at="2026", modified_at=True, icon=["mdi:x"], description=3,
                  name=7),
            label("synthetic_b", created_at=1700000000),
        ]
        reply = await self.run_list(LABELS)
        rows = self.rows(LABELS, reply)
        self.assertEqual(rows["synthetic_a"]["invalid_fields"],
                         ["color", "created_at", "description", "icon", "modified_at", "name"])
        self.assertEqual({key: rows["synthetic_a"][key] for key in
                          ("name", "color", "icon", "description", "created_at", "modified_at")},
                         dict.fromkeys(("name", "color", "icon", "description", "created_at", "modified_at")))
        self.assertEqual((rows["synthetic_b"]["created_at"], rows["synthetic_b"]["invalid_fields"]),
                         (1700000000, []))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))

    async def test_absent_optional_fields_are_not_drift(self):
        row = label("synthetic_a")
        for key in ("color", "icon", "description", "created_at", "modified_at"):
            del row[key]
        self.values[LABEL_READ] = [row]
        reply = await self.run_list(LABELS)
        self.assertEqual((reply["completeness"], reply[LABELS.row_key][0]["invalid_fields"]), ("complete", []))

    async def test_malformed_and_duplicate_rows_are_reported(self):
        self.values[LABEL_READ] += [{"name": "no id"}, {"label_id": 5}, "synthetic-not-a-row",
                                    label("synthetic_away", name="synthetic-duplicate-needle")]
        reply = await self.run_list(LABELS)
        self.assertEqual(reply["partial_reasons"], ["duplicate_rows", "malformed_rows"])
        self.assertEqual(self.rows(LABELS, reply)["synthetic_away"]["name"], "Synthetic synthetic_away")
        self.assertNotIn("synthetic-duplicate-needle", json.dumps(reply))

    async def test_label_id_filter(self):
        reply = await self.run_list(LABELS, label_id="synthetic_kitchen")
        self.assertEqual(list(self.rows(LABELS, reply)), ["synthetic_kitchen"])
        self.assertEqual((reply["total"], reply["completeness"]), (1, "complete"))
        empty = await self.run_list(LABELS, label_id="synthetic_unknown")
        self.assertEqual((empty["total"], empty["labels"], empty["completeness"]), (0, [], "complete"))
        self.assertEqual((await self.run_list(LABELS, label_id=None))["total"], 3)

    async def test_unavailable_labels_refuse(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}, [{"name": "no id"}],
                      [label(f"synthetic_{index}") for index in range(core.MAX_ITEMS + 1)]):
            with self.subTest(value=type(value).__name__):
                self.values[LABEL_READ] = value
                await self.refused(LABELS, "sources_unavailable")

    async def test_an_empty_registry_is_a_complete_empty_list(self):
        self.values[LABEL_READ] = []
        reply = await self.run_list(LABELS)
        self.assertEqual((reply["completeness"], reply["total"], reply["labels"]), ("complete", 0, []))

    async def test_only_the_label_registry_is_read(self):
        await self.run_list(LABELS)
        self.assertEqual(self.calls, [("command", {"type": LABEL_READ})])

    async def test_secret_text_is_redacted(self):
        self.values[LABEL_READ][0]["description"] = f"Synthetic {SECRET}"
        reply = await self.run_list(LABELS)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual((reply["redaction"]["redacted_field_count"], reply["partial_reasons"]),
                         (1, ["redacted_by_policy"]))


class CategoryTests(RegistryBase):
    async def test_one_scope_is_read_and_projected(self):
        reply = await self.run_list(CATEGORIES, scope="automation")
        self.assertEqual((reply["schema"], reply["completeness"], reply["total"]),
                         ("category-list-v1", "complete", 2))
        rows = self.rows(CATEGORIES, reply)
        self.assertEqual(list(rows), [CATEGORY_1, CATEGORY_2])
        self.assertEqual(rows[CATEGORY_1], {
            "category_id": CATEGORY_1, "scope": "automation", "name": "Synthetic upkeep", "icon": "mdi:broom",
            "created_at": 1700000000.0, "modified_at": 1700000000.0, "invalid_fields": []})
        self.assertEqual(self.calls, [("command", {"type": CATEGORY_READ, "scope": "automation"})])
        self.assertNotIn(ATTRIBUTE_NEEDLE, json.dumps(reply))
        script = await self.run_list(CATEGORIES, scope="script")
        self.assertEqual([(row["category_id"], row["scope"]) for row in script["categories"]],
                         [(CATEGORY_3, "script")])
        self.assertEqual([source["source"] for source in script["sources"]], ["category_rows"])

    async def test_category_id_filter(self):
        reply = await self.run_list(CATEGORIES, scope="automation", category_id=CATEGORY_2)
        self.assertEqual(list(self.rows(CATEGORIES, reply)), [CATEGORY_2])
        empty = await self.run_list(CATEGORIES, scope="automation", category_id=CATEGORY_3)
        self.assertEqual((empty["total"], empty["completeness"]), (0, "complete"))

    async def test_drift_is_per_row(self):
        self.values[f"{CATEGORY_READ}#automation"] = [
            category(CATEGORY_1, icon=5, modified_at="2026"), category(CATEGORY_2, name=None)]
        reply = await self.run_list(CATEGORIES, scope="automation")
        rows = self.rows(CATEGORIES, reply)
        self.assertEqual((rows[CATEGORY_1]["icon"], rows[CATEGORY_1]["modified_at"],
                          rows[CATEGORY_1]["invalid_fields"]), (None, None, ["icon", "modified_at"]))
        # Core's name is a required string; null is drift of the row read.
        self.assertEqual((rows[CATEGORY_2]["name"], rows[CATEGORY_2]["invalid_fields"]), (None, ["name"]))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_unavailable_categories_refuse(self):
        for value in (RuntimeError("synthetic"), "synthetic", [{"category_id": ""}]):
            with self.subTest(value=type(value).__name__):
                self.values[f"{CATEGORY_READ}#automation"] = value
                await self.refused(CATEGORIES, "sources_unavailable", scope="automation")

    async def test_a_cursor_is_bound_to_its_scope_and_filter(self):
        first = await self.run_list(CATEGORIES, scope="automation", limit=1)
        self.assertTrue(first["has_more"])
        for arguments in ({"scope": "script"}, {"scope": "automation", "category_id": CATEGORY_1}):
            with self.subTest(arguments=arguments):
                self.calls.clear()
                with self.assertRaises(GovernanceError) as error:
                    await self.run_list(CATEGORIES, cursor=first["next_cursor"], **arguments)
                self.assertEqual((error.exception.code, error.exception.details["reason"]),
                                 (ErrorCode.INVALID_CURSOR, "query_mismatch"))
                self.assertEqual(self.calls, [])
        second = await self.run_list(CATEGORIES, scope="automation", limit=1, cursor=first["next_cursor"])
        self.assertEqual(second["categories"][0]["category_id"], CATEGORY_2)


class ScopedReadTests(RegistryBase):
    async def assertSessionRefuses(self, reads, call):
        session = self.factory(reads)
        with self.assertRaises(core.CoreReadError) as error:
            await call(session)
        self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])

    def test_category_rows_is_the_only_scoped_read(self):
        read = core.READS["category_rows"]
        self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape, read.key),
                         ("websocket", CATEGORY_READ, core.BASIC_WEBSOCKET, False, "scoped_rows", "category_id"))
        self.assertEqual([name for name, read in core.READS.items() if read.shape == "scoped_rows"],
                         ["category_rows"])
        self.assertEqual(core.scoped_payload("category_rows", "helpers"),
                         {"type": CATEGORY_READ, "scope": "helpers"})

    def test_scoped_payload_refuses_another_read_or_a_bad_scope(self):
        for name, scope in (("label_rows", "automation"), ("states", "automation"), ("category_rows", None),
                            ("category_rows", 5), ("category_rows", ""), ("category_rows", "Automation"),
                            ("category_rows", "auto mation"), ("category_rows", "automation\n"),
                            ("category_rows", "a" * 33), (None, "automation")):
            with self.subTest(name=name, scope=scope), self.assertRaises(core.CoreReadError):
                core.scoped_payload(name, scope)

    async def test_an_unscoped_inventory_refuses_the_category_read(self):
        await self.assertSessionRefuses(("category_rows",), lambda session: session.inventory("category_rows"))

    async def test_a_scoped_read_of_a_rows_read_refuses(self):
        await self.assertSessionRefuses(("label_rows",),
                                        lambda session: session.scoped_inventory("label_rows", "automation"))

    async def test_an_undeclared_scoped_read_refuses(self):
        await self.assertSessionRefuses(("label_rows",),
                                        lambda session: session.scoped_inventory("category_rows", "automation"))

    async def test_a_bad_scope_refuses_before_dispatch(self):
        for scope in ("Automation", "", 5, "a" * 33):
            with self.subTest(scope=scope):
                await self.assertSessionRefuses(
                    ("category_rows",), lambda session: session.scoped_inventory("category_rows", scope))

    def test_the_whole_row_reads_repeat_the_existing_commands(self):
        self.assertEqual((core.READS["label_rows"].command, core.READS["label_rows"].requirement),
                         (core.READS["label_registry"].command, core.READS["label_registry"].requirement))
        self.assertEqual((core.READS["state_rows"].command, core.READS["state_rows"].requirement),
                         (core.READS["states"].command, core.READS["states"].requirement))
        self.assertLessEqual({"label_rows", "state_rows", "category_rows"}, core.WHOLE_ROWS)


class GroupTests(RegistryBase):
    async def test_only_groups_are_listed_with_their_context(self):
        reply = await self.run_list(GROUPS)
        self.assertEqual((reply["schema"], reply["completeness"], reply["total"]), ("group-list-v1", "complete", 1))
        self.assertEqual(reply["groups"], [{
            "entity_id": "group.synthetic_lights", "object_id": "synthetic_lights", "friendly_name": None,
            "icon": None, "state": "on", "member_count": 1, "entity_ids": ["light.synthetic_lamp"],
            "entity_ids_truncated": False, "order": 0, "auto": False,
            "last_changed": "2026-11-30T20:00:00+00:00", "last_updated": "2026-11-30T20:00:00+00:00",
            "last_reported": "2026-11-30T20:00:00+00:00",
            # Sheet B2: the context is kept, with its user_id.
            "context": {"id": "01JSYNTHETICCONTEXT", "parent_id": None, "user_id": CONTEXT_NEEDLE},
            "invalid_fields": []}])
        self.assertEqual(self.dispatched(), ["/states"])
        self.assertEqual(self.calls[0][:2], ("rest", "GET"))
        self.assertEqual([source["source"] for source in reply["sources"]], ["state_rows"])

    async def test_unlisted_attributes_are_never_returned(self):
        self.set_states([group("synthetic_a", entity_id=[], **{ATTRIBUTE_NEEDLE: 1}, group_name=ATTRIBUTE_NEEDLE)])
        self.assertNotIn(ATTRIBUTE_NEEDLE, json.dumps(await self.run_list(GROUPS)))

    async def test_auto_is_false_when_absent(self):
        self.set_states([group("synthetic_a", entity_id=["light.synthetic_lamp"]),
                         group("synthetic_b", entity_id=[], auto=True)])
        rows = self.rows(GROUPS, await self.run_list(GROUPS))
        self.assertEqual((rows["group.synthetic_a"]["auto"], rows["group.synthetic_b"]["auto"]), (False, True))
        self.assertEqual(rows["group.synthetic_a"]["invalid_fields"], [])

    async def test_absent_members_order_and_context_are_not_drift(self):
        row = group("synthetic_a")
        del row["context"]
        self.set_states([row])
        reply = await self.run_list(GROUPS)
        [result] = reply["groups"]
        self.assertEqual((result["member_count"], result["entity_ids"], result["order"], result["context"],
                          result["invalid_fields"]), (None, None, None, None, []))
        self.assertEqual(reply["completeness"], "complete")

    async def test_drift_withholds_each_value(self):
        bad_context = group("synthetic_c", entity_id=[])
        bad_context["context"]["user_id"] = 5
        not_context = group("synthetic_d", entity_id=[])
        not_context["context"] = "synthetic"
        bad_time = group("synthetic_e", entity_id=[])
        bad_time["last_changed"] = 5
        no_attributes = group("synthetic_g")
        no_attributes["attributes"] = ["synthetic"]
        self.set_states([
            group("synthetic_a", entity_id=[], order="1", auto="yes"),
            group("synthetic_b", entity_id=["light.synthetic_lamp", 5], friendly_name=7, icon=False),
            bad_context, not_context, bad_time,
            group("synthetic_f", 5, entity_id=[]),
            no_attributes,
        ])
        reply = await self.run_list(GROUPS)
        rows = self.rows(GROUPS, reply)
        self.assertEqual({key: (row["invalid_fields"]) for key, row in rows.items()}, {
            "group.synthetic_a": ["auto", "order"],
            "group.synthetic_b": ["entity_ids", "friendly_name", "icon"],
            "group.synthetic_c": ["context"],
            "group.synthetic_d": ["context"],
            "group.synthetic_e": ["last_changed"],
            "group.synthetic_f": ["state"],
            "group.synthetic_g": ["attributes"],
        })
        self.assertEqual((rows["group.synthetic_a"]["order"], rows["group.synthetic_a"]["auto"]), (None, None))
        self.assertEqual((rows["group.synthetic_b"]["entity_ids"], rows["group.synthetic_b"]["member_count"],
                          rows["group.synthetic_b"]["friendly_name"]), (None, None, None))
        self.assertIsNone(rows["group.synthetic_c"]["context"])
        self.assertIsNone(rows["group.synthetic_e"]["last_changed"])
        self.assertIsNone(rows["group.synthetic_f"]["state"])
        self.assertEqual((rows["group.synthetic_g"]["friendly_name"], rows["group.synthetic_g"]["auto"]),
                         (None, None))
        self.assertEqual(reply["partial_reasons"], ["field_drift"])

    async def test_drift_outside_groups_does_not_make_the_list_partial(self):
        rows = [group("synthetic_a", entity_id=[]), state("light.synthetic_lamp", 5),
                {**state("light.synthetic_strip"), "attributes": "synthetic"}]
        self.set_states(rows)
        self.assertEqual((await self.run_list(GROUPS))["completeness"], "complete")

    async def test_member_list_is_capped(self):
        members = [f"light.synthetic_{index:03d}" for index in range(contracts.MAX_MEMBERS + 1)]
        self.set_states([group("synthetic_big", entity_id=members), group("synthetic_full",
                                                                          entity_id=members[:-1])])
        reply = await self.run_list(GROUPS)
        rows = self.rows(GROUPS, reply)
        self.assertEqual((rows["group.synthetic_big"]["member_count"], len(rows["group.synthetic_big"]["entity_ids"]),
                          rows["group.synthetic_big"]["entity_ids_truncated"]),
                         (contracts.MAX_MEMBERS + 1, contracts.MAX_MEMBERS, True))
        self.assertFalse(rows["group.synthetic_full"]["entity_ids_truncated"])
        self.assertEqual(reply["partial_reasons"], ["member_list_truncated"])
        first = await self.run_list(GROUPS, limit=1)
        second = await self.run_list(GROUPS, limit=1, cursor=first["next_cursor"])
        self.assertEqual((first["partial_reasons"], second["partial_reasons"]), (["member_list_truncated"], []))

    async def test_unavailable_states_refuse(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}):
            with self.subTest(value=type(value).__name__):
                self.values["/states"] = value
                await self.refused(GROUPS, "sources_unavailable")

    async def test_secret_text_and_context_are_redacted(self):
        row = group("synthetic_a", entity_id=[f"light.{SECRET}"], friendly_name=f"Synthetic {SECRET}")
        row["context"]["user_id"] = SECRET
        self.set_states([row])
        reply = await self.run_list(GROUPS)
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 3)
        self.assertEqual(reply["partial_reasons"], ["redacted_by_policy"])

    async def test_a_changed_group_set_refuses_the_cursor_and_other_states_do_not(self):
        self.set_states([group(f"synthetic_{index:02d}", entity_id=[]) for index in range(5)])
        first = await self.run_list(GROUPS, limit=2)
        self.values["/states"].append(state("light.synthetic_new"))
        second = await self.run_list(GROUPS, limit=2, cursor=first["next_cursor"])
        self.assertEqual(second["groups"][0]["entity_id"], "group.synthetic_02")
        self.values["/states"].append(group("synthetic_new", entity_id=[]))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(GROUPS, limit=2, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    def test_a_state_or_attributes_of_the_wrong_kind_is_drift(self):
        # The core projection already types both; the projection does not
        # rely on it.
        for key, value in (("state", 5), ("state", ["on"]), ("attributes", ["synthetic"]),
                           ("attributes", "synthetic")):
            with self.subTest(key=key, value=value):
                row = group("synthetic_a", entity_id=["light.synthetic_lamp"])
                row[key] = value
                fields, invalid, _ = projections.project_group("group.synthetic_a", row)
                self.assertIn(key, invalid)
                self.assertIsNone(fields["state" if key == "state" else "entity_ids"])


class PagingTests(RegistryBase):
    async def test_cursor_walk_returns_every_label_once(self):
        self.values[LABEL_READ] = [label(f"synthetic_{index:02d}") for index in reversed(range(25))]
        ids, cursor = [], ""
        while True:
            reply = await self.run_list(LABELS, limit=10, cursor=cursor)
            ids += [row["label_id"] for row in reply["labels"]]
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual(ids, [f"synthetic_{index:02d}" for index in range(25)])

    async def test_a_rename_keeps_the_cursor_and_a_new_label_refuses_it(self):
        first = await self.run_list(LABELS, limit=1)
        self.values[LABEL_READ][1]["name"] = "Synthetic renamed"
        await self.run_list(LABELS, limit=1, cursor=first["next_cursor"])
        self.values[LABEL_READ].append(label("synthetic_new"))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(LABELS, limit=1, cursor=first["next_cursor"])
        self.assertEqual(error.exception.code, ErrorCode.STALE_CURSOR)

    async def test_a_label_cursor_is_bound_to_its_filter_and_tool(self):
        first = await self.run_list(LABELS, limit=1)
        self.calls.clear()
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(LABELS, label_id="synthetic_away", cursor=first["next_cursor"])
        self.assertEqual(error.exception.details["reason"], "query_mismatch")
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(GROUPS, cursor=first["next_cursor"])
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])


class AuthorityTests(RegistryBase):
    ARGUMENTS = {LABELS.name: {}, CATEGORIES.name: {"scope": "automation"}, GROUPS.name: {}}

    async def assertRefusedBeforeDispatch(self, contract):
        await self.refused(contract, "authority_unavailable", **self.ARGUMENTS[contract.name])
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        for contract in (LABELS, CATEGORIES, GROUPS):
            with self.subTest(contract.name):
                await self.assertRefusedBeforeDispatch(contract)

    async def test_degraded_core_gate_is_refused(self):
        for contract in (LABELS, CATEGORIES, GROUPS):
            for requirement in contract.requirements:
                with self.subTest(contract.name, requirement=requirement):
                    self.core.unavailable = {requirement}
                    await self.assertRefusedBeforeDispatch(contract)

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        for contract in (LABELS, CATEGORIES, GROUPS):
            with self.subTest(contract.name):
                await self.assertRefusedBeforeDispatch(contract)

    def test_requirements_are_the_routed_ones(self):
        expected = {LABELS.name: (core.NON_DEVICE_REGISTRY,), CATEGORIES.name: (core.BASIC_WEBSOCKET,),
                    GROUPS.name: (core.BASIC_REST,)}
        for contract in (LABELS, CATEGORIES, GROUPS):
            with self.subTest(contract.name):
                self.assertEqual(contract.requirements, expected[contract.name])
                self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[contract.name], contract.requirements)
                self.assertEqual(core.requirements_for(contract.reads), contract.requirements)


class ArgumentTests(unittest.TestCase):
    def test_accepted_filters(self):
        self.assertEqual(contracts.validate_list_arguments({"label_id": "synthetic_a"}, LABELS).filters,
                         (("label_id", "synthetic_a"),))
        self.assertEqual(contracts.validate_list_arguments({"label_id": None}, LABELS).filters, ())
        request = contracts.validate_list_arguments({"category_id": CATEGORY_1, "scope": "automation"},
                                                    CATEGORIES)
        self.assertEqual(request.filters, (("scope", "automation"), ("category_id", CATEGORY_1)))
        self.assertEqual((request.get("scope"), request.get("category_id"), request.get("label_id")),
                         ("automation", CATEGORY_1, None))
        self.assertEqual(contracts.validate_list_arguments({"scope": "helpers", "category_id": None},
                                                           CATEGORIES).filters, (("scope", "helpers"),))
        self.assertEqual(contracts.validate_list_arguments({}, GROUPS), contracts.ListRequest(100, ""))

    def test_refused_arguments(self):
        cases = {
            LABELS: ({"label_id": "Synthetic"}, {"label_id": "a-b"}, {"label_id": ""}, {"label_id": 5},
                     {"label_id": "a" * 256}, {"label_id": "a\n"}, {"scope": "automation"},
                     {"category_id": CATEGORY_1}, {"limit": 0}),
            CATEGORIES: ({}, {"scope": None}, {"scope": "Automation"}, {"scope": "a b"}, {"scope": ""},
                         {"scope": "a" * 33}, {"scope": 5}, {"scope": "automation\n"},
                         {"scope": "automation", "category_id": "01J-x"},
                         {"scope": "automation", "category_id": "a" * 65},
                         {"scope": "automation", "category_id": 5},
                         {"scope": "automation", "label_id": "synthetic"}),
            GROUPS: ({"label_id": "synthetic"}, {"scope": "automation"}, {"cursor": None}),
        }
        for contract, refused in cases.items():
            for arguments in refused:
                with self.subTest(contract.name, arguments=arguments), \
                        self.assertRaises(GovernanceError) as error:
                    contracts.validate_list_arguments(arguments, contract)
                self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_contracts_are_closed(self):
        # HAMCP-591: the resource list and the assistant exposure read are
        # pinned in tests/test_hamcp591_native_resources_exposure.py, the zone
        # and to-do lists in tests/test_hamcp591_native_zones_todo.py, system
        # health in tests/test_hamcp591_native_system_health.py, the overview
        # in tests/test_hamcp591_native_overview.py.
        self.assertEqual(set(contracts.CONTRACTS),
                         {"list_scenes", "list_labels", "list_categories", "list_groups", "list_helpers",
                          "list_dashboard_resources", "get_assistant_exposure", "list_assistant_exposure", "list_zones",
                          "list_todo_lists", "get_system_health", "get_overview",
                          # HAMCP-645
                          "list_config_entries", "list_repairs", "list_dead_entities", "list_config_flows",
                          "list_persons", "list_themes", "get_todo_items", "get_calendar_events", "get_scene_config"})
        self.assertEqual(set(contracts.CONTRACTS), set(routing.NATIVE_LIST_TOOLS))
        self.assertEqual(CATEGORIES.filters[0], contracts.Filter("scope", core.CATEGORY_SCOPE, True))
        for contract in (LABELS, CATEGORIES):
            self.assertLessEqual(contract.partial_reasons, set(SERVICE_REASONS))
        self.assertEqual(GROUPS.partial_reasons - LABELS.partial_reasons, {"member_list_truncated"})


SERVICE_REASONS = ("malformed_rows", "duplicate_rows", "field_drift", "redacted_by_policy", "truncated_text",
                   "member_list_truncated")


class ToolTests(RegistryBase):
    ARGUMENTS = AuthorityTests.ARGUMENTS

    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def call(self, name, **arguments):
        return json.loads(await TOOLS[name]().run(arguments))

    async def test_success_envelopes(self):
        for name, total in ((LABELS.name, 3), (CATEGORIES.name, 2), (GROUPS.name, 1)):
            with self.subTest(name):
                response = await self.call(name, **self.ARGUMENTS[name])
                self.assertEqual(response["data"]["total"], total)
                self.assertEqual({key: response["metadata"][key] for key in
                                  ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                                 {"provider": "engineering", "data_providers": ["direct_ha_api"],
                                  "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
                self.assertEqual(response["warnings"], [])

    async def test_filters_pass_through_the_tool(self):
        response = await self.call(LABELS.name, label_id="synthetic_away")
        self.assertEqual([row["label_id"] for row in response["data"]["labels"]], ["synthetic_away"])
        response = await self.call(LABELS.name, label_id=None)
        self.assertEqual(response["data"]["total"], 3)
        response = await self.call(CATEGORIES.name, scope="script")
        self.assertEqual([row["scope"] for row in response["data"]["categories"]], ["script"])

    async def test_partial_results_warn(self):
        self.values[LABEL_READ][0]["color"] = 5
        self.values["/states"].append(group("synthetic_bad", entity_id=[], order="x"))
        self.values[f"{CATEGORY_READ}#automation"][0]["icon"] = 5
        warnings = {LABELS.name: tool_module._ROWS_PARTIAL, CATEGORIES.name: tool_module._ROWS_PARTIAL,
                    GROUPS.name: tool_module._GROUPS_PARTIAL}
        for name, warning in warnings.items():
            with self.subTest(name):
                response = await self.call(name, **self.ARGUMENTS[name])
                self.assertEqual((response["metadata"]["completeness"], response["warnings"]), ("partial", [warning]))
                self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        cases = ((LABELS.name, {"label_id": needle}), (LABELS.name, {needle: 1}),
                 (CATEGORIES.name, {}), (CATEGORIES.name, {"scope": needle}),
                 (CATEGORIES.name, {"scope": "automation", "category_id": needle}),
                 (GROUPS.name, {"label_id": needle}), (GROUPS.name, {"limit": needle}))
        for name, arguments in cases:
            with self.subTest(name, arguments=list(arguments)):
                rendered = await TOOLS[name]().run(arguments)
                response = json.loads(rendered)
                self.assertEqual((response["error_code"], response["details"]),
                                 (ErrorCode.INVALID_REQUEST.value, {"reason": "invalid_arguments"}))
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_policy_refusal_dispatches_nothing(self):
        for name in (LABELS.name, CATEGORIES.name, GROUPS.name):
            with self.subTest(name), patch.object(tool_module, "native_list_policy_allows_read",
                                                  return_value=False) as allowed:
                response = await self.call(name, **self.ARGUMENTS[name])
                allowed.assert_called_once_with(name)
            self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            for name in (LABELS.name, CATEGORIES.name, GROUPS.name):
                with self.subTest(name):
                    response = await self.call(name, **self.ARGUMENTS[name])
                    self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])


class RegistrationTests(unittest.TestCase):
    SCHEMAS = {
        LABELS.name: ({"label_id", "limit", "cursor"}, []),
        CATEGORIES.name: ({"scope", "category_id", "limit", "cursor"}, ["scope"]),
        GROUPS.name: ({"limit", "cursor"}, []),
    }
    POLICIES = {LABELS.name: "label_list_read_v1", CATEGORIES.name: "category_list_read_v1",
                GROUPS.name: "group_list_read_v1"}

    def test_schemas_and_annotations(self):
        for name, (properties, required) in self.SCHEMAS.items():
            tool = TOOLS[name]()
            with self.subTest(name):
                self.assertEqual(tool.name, name)
                self.assertFalse(tool.parameters["additionalProperties"])
                self.assertEqual(set(tool.parameters["properties"]), properties)
                self.assertEqual(tool.parameters.get("required", []), required)
                annotations = tool.annotations
                self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                                  annotations.openWorldHint), (True, False, True, False))
                self.assertIn("Read-only", tool.description)
                self.assertIn("Never creates, changes", tool.description)
        scope = TOOLS[CATEGORIES.name]().parameters["properties"]["scope"]
        self.assertEqual((scope["type"], scope["maxLength"], scope["pattern"]), ("string", 32, "^[a-z_]+$"))
        self.assertIn("reloads", TOOLS[GROUPS.name]().description)

    def test_registered_routed_and_cataloged(self):
        for name, policy_id in self.POLICIES.items():
            profile = policy_id.removesuffix("_v1").replace("_", "-") + "-v1"
            with self.subTest(name):
                self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
                self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name],
                                 routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
                self.assertTrue(routing.native_list_policy_allows_read(name))
                policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
                self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"],
                                  policy["fallback_policy"]), (policy_id, "read", "none", "none"))
                entry = capabilities.capability_for_tool(name)
                self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"],
                                  entry["direct_write_allowed"], entry["data_providers"], entry["policy"]),
                                 ("read", "read", "none", False, ["direct_ha_api"], policy_id))
                [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
                self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                                 ("none", profile, "engineering"))
                self.assertEqual(contracts.CONTRACTS[name].profile, profile)

    def test_cursor_audit_entries(self):
        for name in self.POLICIES:
            with self.subTest(name):
                self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[name], ("cursor",))
                self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[name], paging.MAX_CURSOR_CHARS)
                self.assertNotIn(name, tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)

    def test_policy_gate_refuses_a_tool_outside_the_native_lists(self):
        allowed = routing.routing_for_tool("list_labels")
        for name in ("ha_config_get_label", "ha_config_list_groups", "get_helper_settings", "", "list_scene"):
            with self.subTest(name), patch.object(routing, "routing_for_tool", return_value=allowed):
                self.assertFalse(routing.native_list_policy_allows_read(name))
        self.assertEqual(routing.NATIVE_LIST_TOOLS,
                         frozenset({"list_scenes", "list_labels", "list_categories", "list_groups",
                                    "list_helpers", "list_dashboard_resources", "get_assistant_exposure",
                                    "list_assistant_exposure", "list_zones", "list_todo_lists", "get_system_health", "get_overview",
                                    # HAMCP-645
                                    "list_config_entries", "list_repairs", "list_dead_entities", "list_config_flows",
                                    "list_persons", "list_themes", "get_todo_items", "get_calendar_events", "get_scene_config"}))

    def test_policy_gate_refuses_every_weakened_decision(self):
        other_capability = next(capability for capability in routing.ProviderCapability
                                if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        weakened = {
            "other_capability": {"capability": other_capability},
            "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        for name in self.POLICIES:
            allowed = routing.routing_for_tool(name)
            for label_, change in weakened.items():
                decision = dataclasses.replace(allowed, **change)
                with self.subTest(name, change=label_), \
                        patch.object(routing, "routing_for_tool", return_value=decision) as routed:
                    self.assertFalse(routing.native_list_policy_allows_read(name))
                    routed.assert_called_once_with(name)

    def test_the_delegated_twins_stay_routed(self):
        # Retirement is a later PR (sheet B8).
        for twin in ("ha_config_get_label", "ha_config_get_category", "ha_config_list_groups"):
            self.assertIn(twin, upstream_config.PROJECTIONS)
            self.assertIn(twin, TWIN_ROWS)

    def test_projection_keys_are_closed(self):
        fields, invalid = projections.project_label(label("synthetic_a", **{ATTRIBUTE_NEEDLE: 1}))
        self.assertEqual(set(fields), {"name", "color", "icon", "description", "created_at", "modified_at"})
        self.assertEqual(invalid, [])
        fields, invalid = projections.project_category(category(CATEGORY_1, **{ATTRIBUTE_NEEDLE: 1}), "script")
        self.assertEqual(set(fields), {"scope", "name", "icon", "created_at", "modified_at"})
        fields, invalid, truncated = projections.project_group(
            "group.synthetic_a", group("synthetic_a", entity_id=[], **{ATTRIBUTE_NEEDLE: 1}))
        self.assertEqual(set(fields), {"object_id", "friendly_name", "icon", "state", "member_count", "entity_ids",
                                       "entity_ids_truncated", "order", "auto", "last_changed", "last_updated",
                                       "last_reported", "context"})
        self.assertEqual((invalid, truncated), ([], False))


# Every key the delegated twin admits (``upstream_reads_9_2_keys.py``) maps
# to a native row field, a native reply key, or a named exclusion.
_ENVELOPE = ("excluded", "the Engineering envelope reports success and errors")
_SINGLE = ("excluded", "the single-item mode is the id filter")
PARITY = {
    "ha_config_get_label": (LABELS, {
        "color": ("field", "color"), "created_at": ("field", "created_at"),
        "description": ("field", "description"), "icon": ("field", "icon"), "label_id": ("field", "label_id"),
        "modified_at": ("field", "modified_at"), "name": ("field", "name"), "labels": ("reply", "labels"),
        "count": ("reply", "returned"), "label": _SINGLE, "message": _ENVELOPE, "success": _ENVELOPE,
    }),
    "ha_config_get_category": (CATEGORIES, {
        "category_id": ("field", "category_id"), "created_at": ("field", "created_at"),
        "icon": ("field", "icon"), "modified_at": ("field", "modified_at"), "name": ("field", "name"),
        "scope": ("field", "scope"), "categories": ("reply", "categories"), "count": ("reply", "returned"),
        "category": _SINGLE, "message": _ENVELOPE, "success": _ENVELOPE,
    }),
    "ha_config_list_groups": (GROUPS, {
        "auto": ("field", "auto"), "context": ("field", "context"), "id": ("context", "id"),
        "parent_id": ("context", "parent_id"), "user_id": ("context", "user_id"),
        "entity_id": ("field", "entity_id"), "entity_ids": ("field", "entity_ids"),
        "friendly_name": ("field", "friendly_name"), "icon": ("field", "icon"),
        "last_changed": ("field", "last_changed"), "last_reported": ("field", "last_reported"),
        "last_updated": ("field", "last_updated"), "object_id": ("field", "object_id"),
        "order": ("field", "order"), "state": ("field", "state"), "groups": ("reply", "groups"),
        "count": ("reply", "returned"), "total_count": ("reply", "total"), "has_more": ("reply", "has_more"),
        "limit": ("excluded", "cursor paging: limit is an argument"),
        "offset": ("excluded", "cursor paging replaces offsets"),
        "next_offset": ("excluded", "cursor paging: next_cursor"),
        "message": _ENVELOPE, "success": _ENVELOPE,
    }),
}


class ParityTests(RegistryBase):
    async def test_every_twin_key_maps_to_a_native_field_or_a_named_exclusion(self):
        arguments = AuthorityTests.ARGUMENTS
        for twin, (contract, mapping) in PARITY.items():
            with self.subTest(twin):
                self.assertEqual(set(mapping), set(TWIN_ROWS[twin].admitted))
                reply = await self.run_list(contract, **arguments[contract.name])
                row = reply[contract.row_key][0]
                for key, (kind, target) in mapping.items():
                    if kind == "field":
                        self.assertIn(target, row, key)
                    elif kind == "reply":
                        self.assertIn(target, reply, key)
                    elif kind == "context":
                        self.assertIn(target, row["context"], key)
                    else:
                        self.assertEqual(kind, "excluded")


if __name__ == "__main__":
    unittest.main()
