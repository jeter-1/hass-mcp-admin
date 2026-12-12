"""HAMCP-600: the paged assistant exposure list (``list_assistant_exposure``).

Release 2.15.0 decision sheet, approved by Josh as recommended (D10): F1
adds a paged native tool. It pages the entity registry and reads each
entity's stored exposure with one ``config/entity_registry/get_entries`` per
entity on the page, and it discloses that an exposure Core keeps outside the
registry (legacy YAML-only exposure) is not listed. The ``homeassistant/
expose_entity/list`` command stays never-sent (591 B3). Everything is
synthetic; no live Home Assistant.

HAMCP-683 (release 2.17.0, D5, ADR-022) supersedes B3 here: the list sends
Core's admin-only exposure list once per call, lists the entities without
a registry entry that it shows exposed, and names, states and places each
row. Its own tests are ``test_hamcp683_exposure_legacy_enrichment``; the
pins below move with it.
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
    ATTRIBUTE_NEEDLE, BUDGET, ID_SECRET, SECRET, Base, registry_row,
)
from ha_mcp_engineering import capabilities, security_metadata  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes as core_routes  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

LISTING = contracts.ASSISTANT_EXPOSURE_LIST
GET_ENTRIES = "config/entity_registry/get_entries"
EXPOSE_LIST = "homeassistant/expose_entity/list"
LAMP, STRIP, GROUP = "light.synthetic_lamp", "light.synthetic_strip", "group.synthetic_lights"
# HAMCP-683 adds entity_status and the name, state and place fields.
ROW_KEYS = {"entity_id", "exposed_to", "is_exposed_anywhere", "invalid_fields", "entity_status",
            "friendly_name", "state", "area", "floor", "labels"}
ALL_NONE = {"cloud.alexa": None, "cloud.google_assistant": None, "conversation": None}


def options_for(entity_id):
    return {
        LAMP: {"conversation": {"should_expose": True}, "cloud.alexa": {"should_expose": False},
               "sensor": {"display_precision": 2, "synthetic": ATTRIBUTE_NEEDLE}},
        STRIP: {"conversation": {"should_expose": False}, "cloud.alexa": {"should_expose": False},
                "cloud.google_assistant": {"should_expose": False}},
    }.get(entity_id, {})


class ListBase(Base):
    """``get_entries`` answers per requested entity, as Core does."""

    def setUp(self):
        super().setUp()
        self.entries = {}
        # HAMCP-683: Core's exposure list, here with nothing outside the registry.
        self.values[EXPOSE_LIST] = {"exposed_entities": {}}
        self.socket.values = self.values
        self.codec = CursorCodec(LISTING.name)
        real = self.socket.command

        async def command(payload):
            if payload["type"] != GET_ENTRIES:
                return await real(payload)
            self.calls.append(("command", copy.deepcopy(payload)))
            answer = {}
            for entity_id in payload["entity_ids"]:
                reply = self.entries.get(entity_id, self.default(entity_id))
                if isinstance(reply, BaseException):
                    raise reply
                answer[entity_id] = copy.deepcopy(reply)
            return answer

        self.socket.command = command

    def default(self, entity_id):
        return {**registry_row(entity_id, "synthetic_light", options=options_for(entity_id),
                               name=ATTRIBUTE_NEEDLE), "aliases": [ATTRIBUTE_NEEDLE]}

    async def report(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, LISTING)
        return await service.list_assistant_exposure(
            request, session_factory=self.factory, known_secrets=(SECRET, ID_SECRET),
            codec=self.codec, budget=budget)

    def rows(self, reply):
        return {row["entity_id"]: row for row in reply["entities"]}

    def sent(self):
        return [entity_id for call in self.calls
                if call[0] == "command" and call[1]["type"] == GET_ENTRIES
                for entity_id in call[1]["entity_ids"]]


class ProjectionTests(ListBase):
    async def test_every_registered_entity_is_listed_with_its_stored_values(self):
        reply = await self.report()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"]),
                         ("assistant-exposure-list-v2", "complete", []))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (6, 6, False, None))
        rows = self.rows(reply)
        self.assertEqual(set(rows[LAMP]), ROW_KEYS)
        self.assertEqual(rows[LAMP]["exposed_to"], {"cloud.alexa": False, "cloud.google_assistant": None,
                                                    "conversation": True})
        self.assertIs(rows[LAMP]["is_exposed_anywhere"], True)
        self.assertEqual(rows[STRIP]["exposed_to"], {"cloud.alexa": False, "cloud.google_assistant": False,
                                                     "conversation": False})
        self.assertIs(rows[STRIP]["is_exposed_anywhere"], False)
        self.assertEqual(rows[GROUP]["exposed_to"], ALL_NONE)
        self.assertIsNone(rows[GROUP]["is_exposed_anywhere"])
        self.assertEqual(rows[GROUP]["invalid_fields"], [])

    async def test_coverage_discloses_what_is_not_read(self):
        reply = await self.report()
        # HAMCP-683: the legacy list is read; only a stored false outside the registry is not.
        self.assertEqual(reply["coverage"], {"source": "entity_registry", "legacy_yaml_exposure": "read",
                                             "entities_without_registry_entry": "listed_when_exposed",
                                             "should_expose_false_outside_registry": "not_read"})
        reply["coverage"]["source"] = "changed"
        self.assertEqual(contracts.EXPOSURE_COVERAGE["source"], "entity_registry")

    async def test_nothing_else_of_an_entry_is_returned(self):
        rendered = json.dumps(await self.report())
        for needle in (ATTRIBUTE_NEEDLE, "display_precision", "synthetic-light", "01JSYNTHETIC",
                       "synthetic-lamp", "platform"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, rendered)

    async def test_each_listed_entity_is_read_once_and_the_list_command_once_per_call(self):
        await self.report()
        self.assertEqual(sorted(self.sent()), sorted(self.rows(await self.report())))
        commands = [call[1]["type"] for call in self.calls if call[0] == "command"]
        # HAMCP-683: Core's exposure list once per call, never per row.
        self.assertEqual(commands.count(EXPOSE_LIST), 2)
        self.assertEqual(set(commands) - {GET_ENTRIES, "config/entity_registry/list", EXPOSE_LIST}, set())

    async def test_the_per_entity_reads_are_one_merged_source(self):
        reply = await self.report()
        sources = [source for source in reply["sources"] if source["source"] == "entity_exposure_entries"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["observed"], 6)
        self.assertEqual([source["source"] for source in reply["sources"]],
                         ["entity_registry", "exposed_entities", "entity_exposure_entries", "states"])

    async def test_an_unreadable_entity_has_null_values_and_the_page_is_partial(self):
        self.entries[LAMP] = ["not", "a", "mapping"]
        reply = await self.report()
        rows = self.rows(reply)
        self.assertEqual(rows[LAMP]["exposed_to"], ALL_NONE)
        self.assertIsNone(rows[LAMP]["is_exposed_anywhere"])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["exposure_unavailable"]))
        self.assertIs(rows[STRIP]["is_exposed_anywhere"], False)
        [source] = [source for source in reply["sources"] if source["source"] == "entity_exposure_entries"]
        self.assertEqual((source["status"], source["observed"]), (core.UNAVAILABLE, 6))

    async def test_every_entity_unreadable_still_answers_and_is_partial(self):
        for entity_id in ("scene.synthetic_evening", "scene.synthetic_morning", "scene.synthetic_vendor",
                          LAMP, STRIP, GROUP):
            self.entries[entity_id] = RuntimeError("synthetic")
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["partial_reasons"], reply["returned"]),
                         ("partial", ["exposure_unavailable"], 6))
        self.assertTrue(all(row["exposed_to"] == ALL_NONE for row in reply["entities"]))

    async def test_a_drifted_setting_is_withheld_and_named(self):
        self.entries[LAMP] = self.default(LAMP) | {"options": {"conversation": {"should_expose": "yes"},
                                                              "cloud.alexa": {"should_expose": False}}}
        reply = await self.report()
        row = self.rows(reply)[LAMP]
        self.assertEqual(row["invalid_fields"], ["conversation"])
        self.assertIsNone(row["exposed_to"]["conversation"])
        self.assertIsNone(row["is_exposed_anywhere"])
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))

    async def test_options_that_are_not_a_mapping_are_drift_for_every_assistant(self):
        self.entries[LAMP] = self.default(LAMP) | {"options": "synthetic"}
        row = self.rows(await self.report())[LAMP]
        self.assertEqual(row["invalid_fields"], sorted(core.EXPOSURE_ASSISTANTS))
        self.assertEqual(row["exposed_to"], ALL_NONE)

    async def test_another_entity_in_the_reply_is_drift_and_never_returned(self):
        async def command(payload):
            self.calls.append(("command", copy.deepcopy(payload)))
            if payload["type"] != GET_ENTRIES:
                return self.values[payload["type"]]
            return {**{entity_id: self.default(entity_id) for entity_id in payload["entity_ids"]},
                    "light.synthetic_other": self.default(LAMP)}
        self.socket.command = command
        reply = await self.report()
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))
        self.assertNotIn("light.synthetic_other", json.dumps(reply))

    async def test_a_secret_shaped_entity_id_is_redacted(self):
        self.set_states([*self.values["/states"],
                         {"entity_id": f"sensor.{ID_SECRET}", "state": "1", "attributes": {}}])
        reply = await self.report()
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertGreaterEqual(reply["redaction"]["redacted_field_count"], 1)

    async def test_a_malformed_registry_entity_id_is_never_sent(self):
        registry = self.values["config/entity_registry/list"]
        registry.append(registry_row("Bad Entity", "synthetic_light"))
        await self.report()
        self.assertNotIn("Bad Entity", self.sent())
        self.assertNotIn("Bad Entity", json.dumps(self.calls))
        # HAMCP-683: the exposure list takes no argument.
        self.assertIn(["command", {"type": EXPOSE_LIST}], json.loads(json.dumps(self.calls)))


class PagingTests(ListBase):
    async def walk(self, limit):
        seen, cursor, pages = [], "", []
        while True:
            reply = await self.report(limit=limit, **({"cursor": cursor} if cursor else {}))
            pages.append(reply)
            seen += [row["entity_id"] for row in reply["entities"]]
            cursor = reply["next_cursor"]
            if not reply["has_more"]:
                return seen, pages

    async def test_a_walk_returns_every_entity_once_in_order(self):
        seen, pages = await self.walk(2)
        self.assertEqual(seen, sorted(set(seen)))
        self.assertEqual(len(seen), 6)
        self.assertEqual([page["returned"] for page in pages], [2, 2, 2])

    async def test_only_the_pages_window_is_read(self):
        reply = await self.report(limit=2)
        self.assertEqual(len(self.sent()), 2)
        self.assertEqual(sorted(self.sent()), sorted(self.rows(reply)))
        self.calls.clear()
        await self.report(limit=2, cursor=reply["next_cursor"])
        self.assertEqual(len(self.sent()), 2)

    async def test_a_changed_entity_set_refuses_the_cursor(self):
        reply = await self.report(limit=2)
        self.set_states([*self.values["/states"],
                         {"entity_id": "light.synthetic_new", "state": "on", "attributes": {}}])
        self.calls.clear()
        with self.assertRaises(GovernanceError):
            await self.report(limit=2, cursor=reply["next_cursor"])
        self.assertEqual(self.sent(), [])

    async def test_a_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec(contracts.SCENES.name)
        foreign = other.encode({"o": 1, "q": other.fingerprint({})})
        with self.assertRaises(GovernanceError):
            await self.report(cursor=foreign)
        self.assertEqual(self.calls, [])

    async def test_every_page_fits_a_small_budget_with_the_coverage(self):
        reply = await self.report(budget=1800)
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 1800)
        self.assertEqual(reply["coverage"]["should_expose_false_outside_registry"], "not_read")

    async def test_too_small_a_budget_refuses(self):
        with self.assertRaises(GovernanceError):
            await self.report(budget=10)


class AuthorityTests(ListBase):
    async def assertRefusedBeforeDispatch(self):
        with self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("authority_unavailable", error)
        self.assertEqual(self.sent(), [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        self.core.unavailable = {core.BASIC_WEBSOCKET, core.NON_DEVICE_REGISTRY}
        await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(command):
            self.core.generation += 1
        self.socket.hook = bump
        with self.assertRaises(GovernanceError) as error:
            await self.report()
        self.assertRefused("authority_unavailable", error)

    async def test_the_session_declares_only_the_two_reads(self):
        declared = []

        def factory(reads):
            declared.append(tuple(reads))
            return self.factory(reads)
        request = contracts.validate_list_arguments({}, LISTING)
        await service.list_assistant_exposure(request, session_factory=factory, known_secrets=(),
                                              codec=self.codec, budget=BUDGET)
        self.assertEqual(declared, [("entity_registry", "exposed_entities", "entity_exposure_entries", "states",
                                     "area_registry", "floor_registry", "label_registry", "device_registry")])


class ToolTests(ListBase):
    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def run_tool(self, **arguments):
        return json.loads(await tool_module.registered_assistant_exposure_list_tool().run(arguments))

    async def test_success_envelope_and_paging_through_the_tool(self):
        first = await self.run_tool(limit=4)
        self.assertEqual({key: first["metadata"][key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                         {"provider": "engineering", "data_providers": ["direct_ha_api"],
                          "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
        self.assertEqual((first["warnings"], first["data"]["has_more"]), ([], True))
        second = await self.run_tool(limit=4, cursor=first["data"]["next_cursor"])
        self.assertEqual((second["data"]["returned"], second["data"]["has_more"]), (2, False))

    async def test_a_partial_result_warns(self):
        self.entries[LAMP] = RuntimeError("synthetic")
        response = await self.run_tool()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._EXPOSURE_LIST_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for arguments in ({needle: 1}, {"limit": needle}, {"limit": 0}, {"limit": 201}, {"entity_id": LAMP},
                          {"cursor": needle}):
            with self.subTest(arguments=list(arguments)):
                rendered = await tool_module.registered_assistant_exposure_list_tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_CURSOR.value
                                 if "cursor" in arguments else ErrorCode.INVALID_REQUEST.value)
                self.assertNotIn(needle, rendered)
        self.assertEqual(self.calls, [])

    async def test_the_cursor_is_bound_to_this_tool(self):
        first = await self.run_tool(limit=2)
        cursor = first["data"]["next_cursor"]
        self.assertEqual(tool_module.EXPOSURE_LIST_CURSORS.decode(cursor)["o"], 2)
        for other in (tool_module.SCENE_CURSORS, tool_module.ZONE_CURSORS, tool_module.RESOURCE_CURSORS,
                      tool_module.GROUP_CURSORS):
            with self.subTest(other=other.feature), self.assertRaises(GovernanceError):
                other.decode(cursor)

    async def test_policy_refusal_dispatches_nothing(self):
        with patch.object(tool_module, "native_list_policy_allows_read", return_value=False) as allowed:
            response = await self.run_tool()
        allowed.assert_called_once_with(LISTING.name)
        self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            response = await self.run_tool()
        self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])


class RegistrationTests(unittest.TestCase):
    def test_schema_and_annotations(self):
        tool = tool_module.registered_assistant_exposure_list_tool()
        self.assertEqual(tool.name, LISTING.name)
        self.assertEqual(set(tool.parameters["properties"]), {"limit", "cursor"})
        self.assertNotIn("required", tool.parameters)
        self.assertFalse(tool.parameters["additionalProperties"])
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint,
                          annotations.idempotentHint, annotations.openWorldHint), (True, False, True, False))
        description = " ".join(tool.description.split())
        self.assertIn("Read-only", tool.description)
        # HAMCP-683: the accepted loss replaces the 2.15 not-listed disclosure.
        self.assertIn("a false stored outside the registry is not read", description)
        self.assertIn("Never changes exposure", description)

    def test_registered_routed_and_cataloged(self):
        name = LISTING.name
        self.assertIn(name, tool_registry.ENGINEERING_STATIC_TOOL_NAMES)
        self.assertIn(name, routing.NATIVE_LIST_TOOLS)
        self.assertEqual(routing.TOOL_CAPABILITY_POLICY[name],
                         routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertTrue(routing.native_list_policy_allows_read(name))
        policy = routing.ANALYTICAL_PROVIDER_POLICIES[name]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"],
                          policy["fallback_policy"]), ("assistant_exposure_list_read_v1", "read", "none", "none"))
        entry = capabilities.capability_for_tool(name)
        self.assertEqual((entry["risk"], entry["operation_class"], entry["fallback"],
                          entry["direct_write_allowed"], entry["data_providers"], entry["policy"]),
                         ("read", "read", "none", False, ["direct_ha_api"], "assistant_exposure_list_read_v1"))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == name]
        self.assertEqual((matrix["fallback_policy"], matrix["trust_profile"], matrix["selected_provider"]),
                         ("none", LISTING.profile, "engineering"))

    def test_policy_gate_refuses_every_weakened_decision(self):
        allowed = routing.routing_for_tool(LISTING.name)
        other = next(capability for capability in routing.ProviderCapability
                     if capability != routing.ProviderCapability.CONFIGURATION_DEFINITIONS)
        weakened = {
            "other_capability": {"capability": other},
            "delegated_route": {"route": routing.CapabilityRoute.STANDARD_MCP_PREFERRED},
            "other_provider": {"preferred_provider": "ha_mcp"},
            "fallback_provider": {"fallback_providers": ("ha_mcp",)},
            "direct_fallback": {"explicit_direct_fallback_allowed": True},
        }
        for label, change in weakened.items():
            decision = dataclasses.replace(allowed, **change)
            with self.subTest(change=label), patch.object(routing, "routing_for_tool", return_value=decision):
                self.assertFalse(routing.native_list_policy_allows_read(LISTING.name))

    def test_the_contract_reads_only_the_registry_and_the_per_entity_row(self):
        self.assertEqual(LISTING.reads, ("entity_registry", "exposed_entities", "entity_exposure_entries", "states",
                                         "area_registry", "floor_registry", "label_registry", "device_registry"))
        self.assertIs(contracts.CONTRACTS[LISTING.name], LISTING)
        self.assertEqual((LISTING.schema, LISTING.row_key, LISTING.identity),
                         ("assistant-exposure-list-v2", "entities", "entity_id"))
        self.assertIn("exposure_unavailable", LISTING.partial_reasons)

    def test_the_gateway_admission_tuple_is_the_read_contract(self):
        # HAMCP600-R1-1: the routes entry is what the gateway acquires, so it
        # must be exactly the contract's requirements and the pair the read
        # needs (HAMCP-683: the state read, the websocket read and both
        # registry reads).
        routed = core_routes.STATIC_TOOL_CORE_REQUIREMENTS[LISTING.name]
        pair = ("core.basic_rest_read", "core.basic_websocket_read", "core.non_device_registry_read",
                "core.direct_device_registry_read")
        self.assertEqual(tuple(routed), pair)
        self.assertEqual(tuple(LISTING.requirements), pair)
        self.assertEqual(tuple(routed), tuple(LISTING.requirements))
        self.assertEqual(tuple(LISTING.requirements), tuple(core.requirements_for(LISTING.reads)))

    def test_the_exposure_list_command_is_only_its_one_admin_only_read(self):
        # HAMCP-683 supersedes B3: the command is the ``exposed_entities``
        # read, admin-only in Core. The security metadata reader's never-sent
        # list keeps it; that list is scoped to that reader.
        self.assertIn(EXPOSE_LIST, security_metadata.NEVER_SENT_COMMANDS)
        self.assertEqual([name for name, read in core.READS.items() if read.command == EXPOSE_LIST],
                         ["exposed_entities"])
        commands = {read.command for read in core.READS.values()}
        # HAMCP-645: ``person/list`` is the dedicated ``persons`` read (a
        # projection that withholds ``user_id`` and ``picture``); it stays in
        # the governed-payload never-sent list, which this read does not use.
        self.assertFalse(commands & set(security_metadata.NEVER_SENT_COMMANDS) - {"person/list", EXPOSE_LIST})
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == LISTING.name]
        self.assertIn(f"{EXPOSE_LIST}, admin-only, once per call", matrix["security_justification"])


if __name__ == "__main__":
    unittest.main()
