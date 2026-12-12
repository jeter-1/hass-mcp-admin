"""HAMCP-591: native dashboard resource list (``list_dashboard_resources``) and
one entity's assistant exposure (``get_assistant_exposure``).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by the
architect, 2026-12-02): dashboard resource URLs have their "query string
stripped (tokens can live there)" (B2); assistant exposure is "per-entity
reads only now; ha_get_entity_exposure stays" (B3). Q-A (Josh, "Q-A yes")
approved the additive ``dashboard_resources``, ``dashboard_resource_mode``
and ``entity_exposure_entries`` rows. B8 keeps both delegated twins
(``ha_config_list_dashboard_resources``, ``ha_get_entity_exposure``).

Fixtures model Home Assistant Core 2026.11.3 replies: ``lovelace/resources``
(``components/lovelace/resources.py``: a storage row has ``id``, ``type`` and
``url``; a YAML row has no ``id``), ``lovelace/info`` (``{"resource_mode":
...}``) and ``config/entity_registry/get_entries`` (``helpers/
entity_registry.py`` ``extended_dict``, ``None`` for an unknown entity).
Everything is synthetic; no live Home Assistant.
"""

from __future__ import annotations

import dataclasses
import itertools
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
from ha_mcp_engineering import capabilities, paging, security_metadata  # noqa: E402
from ha_mcp_engineering import routing as tool_routing  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import STATIC_TOOL_CORE_REQUIREMENTS  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.native_reads import contracts, projections, service  # noqa: E402
from ha_mcp_engineering.providers import routing  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_config as upstream_config  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_entities as upstream_entities  # noqa: E402
from ha_mcp_engineering.providers.upstream_reads_9_2_keys import ROWS as TWIN_ROWS  # noqa: E402
from ha_mcp_engineering.search import core_contracts as core  # noqa: E402
from ha_mcp_engineering.search import core_reads  # noqa: E402
from ha_mcp_engineering.search import configs, engine  # noqa: E402
from ha_mcp_engineering.helper_settings import contracts as helper_contracts  # noqa: E402
from ha_mcp_engineering.tools import native_reads as tool_module  # noqa: E402
from ha_mcp_engineering.tools import registry as tool_registry  # noqa: E402

RESOURCES = contracts.DASHBOARD_RESOURCES
EXPOSURE = contracts.ASSISTANT_EXPOSURE
RESOURCE_LIST = "lovelace/resources"
RESOURCE_INFO = "lovelace/info"
GET_ENTRIES = "config/entity_registry/get_entries"
TOKEN_NEEDLE = "synthetic-url-token-needle"
USER_NEEDLE = "synthetic-url-user-needle"
FRAGMENT_NEEDLE = "synthetic-url-fragment-needle"
ENTITY = "light.synthetic_lamp"
# Core 2026.11.3 stored resource ids are uuid4 hex.
ID_A = "0a1b2c3d4e5f40718293a4b5c6d7e8f9"
ID_B = "8f0c1d2e3a4b4c5d9e8f7a6b5c4d3e2f"
ID_C = "c1d2e3f405164a7b8c9d0e1f2a3b4c5d"
RESOURCE_KEYS = {"resource_id", "id_kind", "type", "url", "url_withheld", "invalid_fields"}
EXPOSE_LIST = "homeassistant/expose_entity/list"
# HAMCP-683 adds the name, state and place fields.
EXPOSURE_KEYS = {"schema", "completeness", "partial_reasons", "redaction", "sources", "entity_id",
                 "entity_status", "exposed_to", "is_exposed_anywhere", "invalid_fields",
                 "friendly_name", "state", "area", "floor", "labels"}


def resource(resource_id, url, resource_type="module", **extra):
    row = {"type": resource_type, "url": url, **extra}
    if resource_id is not None:
        row["id"] = resource_id
    return row


def entry(entity_id, options):
    # ``extended_dict``: the list row plus aliases, capabilities and the rest.
    return {**registry_row(entity_id, "synthetic_light", options=options, name=ATTRIBUTE_NEEDLE),
            "aliases": [ATTRIBUTE_NEEDLE], "capabilities": None, "device_class": None,
            "original_device_class": None, "original_icon": None}


class ResourceBase(Base):
    def setUp(self):
        super().setUp()
        self.values[RESOURCE_LIST] = [
            resource(ID_B, "/local/synthetic-card.js"),
            resource(ID_A, f"/hacsfiles/synthetic/card.js?hacstag={TOKEN_NEEDLE}"),
            resource(ID_C, "/local/synthetic.css", "css"),
        ]
        self.values[RESOURCE_INFO] = {"resource_mode": "storage"}
        self.codec = CursorCodec(RESOURCES.name)

    def yaml(self, *urls):
        self.values[RESOURCE_LIST] = [resource(None, url) for url in urls]
        self.values[RESOURCE_INFO] = {"resource_mode": "yaml"}

    async def run_list(self, budget=BUDGET, **arguments):
        request = contracts.validate_list_arguments(arguments, RESOURCES)
        return await service.list_dashboard_resources(request, session_factory=self.factory,
                                                      known_secrets=(SECRET, ID_SECRET), codec=self.codec,
                                                      budget=budget)

    async def refused(self, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(**arguments)
        self.assertRefused(reason, error)

    def rows(self, reply):
        return {row["resource_id"]: row for row in reply["resources"]}


class ResourceProjectionTests(ResourceBase):
    async def test_storage_resources_keep_core_ids(self):
        reply = await self.run_list()
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"], reply["resource_mode"]),
                         ("dashboard-resource-list-v1", "complete", [], "storage"))
        self.assertEqual((reply["total"], reply["returned"], reply["has_more"], reply["next_cursor"]),
                         (3, 3, False, None))
        self.assertEqual([row["resource_id"] for row in reply["resources"]], [ID_A, ID_B, ID_C])
        self.assertEqual(self.rows(reply)[ID_A], {
            "resource_id": ID_A, "id_kind": "stored", "type": "module", "url": "/hacsfiles/synthetic/card.js",
            "url_withheld": ["query"], "invalid_fields": []})
        self.assertEqual(self.rows(reply)[ID_C], {
            "resource_id": ID_C, "id_kind": "stored", "type": "css", "url": "/local/synthetic.css",
            "url_withheld": [], "invalid_fields": []})
        self.assertEqual([source["source"] for source in reply["sources"]],
                         ["dashboard_resources", "dashboard_resource_mode"])
        self.assertEqual(list(reply)[0], "resource_mode")

    async def test_query_fragment_and_user_information_never_reach_the_reply(self):
        self.values[RESOURCE_LIST] = [
            resource(ID_A, f"https://{USER_NEEDLE}:{TOKEN_NEEDLE}@cdn.synthetic.invalid/card.js"),
            resource(ID_B, f"/local/card.js#{FRAGMENT_NEEDLE}"),
            resource(ID_C, f"//{USER_NEEDLE}@cdn.synthetic.invalid/a.js?t={TOKEN_NEEDLE}#{FRAGMENT_NEEDLE}"),
        ]
        reply = await self.run_list()
        rendered = json.dumps(reply)
        for needle in (USER_NEEDLE, TOKEN_NEEDLE, FRAGMENT_NEEDLE):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, rendered)
        rows = self.rows(reply)
        self.assertEqual((rows[ID_A]["url"], rows[ID_A]["url_withheld"]),
                         ("https://cdn.synthetic.invalid/card.js", ["userinfo"]))
        self.assertEqual((rows[ID_B]["url"], rows[ID_B]["url_withheld"]), ("/local/card.js", ["fragment"]))
        self.assertEqual((rows[ID_C]["url"], rows[ID_C]["url_withheld"]),
                         ("//cdn.synthetic.invalid/a.js", ["fragment", "query", "userinfo"]))
        self.assertEqual(reply["completeness"], "complete")

    async def test_yaml_resources_are_named_by_position(self):
        self.yaml("/local/a.js", "/local/b.js", "/local/c.js")
        reply = await self.run_list()
        self.assertEqual(reply["resource_mode"], "yaml")
        self.assertEqual([(row["resource_id"], row["id_kind"], row["url"]) for row in reply["resources"]],
                         [("position-00001", "position", "/local/a.js"),
                          ("position-00002", "position", "/local/b.js"),
                          ("position-00003", "position", "/local/c.js")])
        self.assertEqual(reply["completeness"], "complete")

    async def test_positions_count_every_row_core_sent(self):
        self.yaml("/local/a.js", "/local/b.js", "/local/c.js")
        self.values[RESOURCE_LIST][1] = "synthetic-not-a-row"
        reply = await self.run_list()
        self.assertEqual([row["resource_id"] for row in reply["resources"]], ["position-00001", "position-00003"])
        self.assertEqual(reply["partial_reasons"], ["malformed_rows"])

    async def test_an_id_less_row_outside_yaml_mode_is_malformed(self):
        self.values[RESOURCE_LIST].append(resource(None, "/local/orphan.js"))
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["partial_reasons"]), (3, ["malformed_rows"]))

    async def test_an_id_of_the_wrong_kind_or_shape_is_malformed(self):
        self.values[RESOURCE_LIST] += [resource(7, "/local/x.js"), resource("", "/local/y.js"),
                                       resource("synthetic\nid", "/local/z.js")]
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["partial_reasons"]), (3, ["malformed_rows"]))

    async def test_an_unknown_mode_is_partial_and_keeps_only_stored_ids(self):
        for info in ({"resource_mode": "synthetic"}, {"resource_mode": 5}, {}, ["storage"],
                     RuntimeError("synthetic")):
            with self.subTest(info=repr(info)):
                self.values[RESOURCE_INFO] = info
                self.values[RESOURCE_LIST] = [resource(ID_A, "/local/a.js"), resource(None, "/local/b.js")]
                reply = await self.run_list()
                self.assertIsNone(reply["resource_mode"])
                self.assertEqual([row["resource_id"] for row in reply["resources"]], [ID_A])
                self.assertEqual(reply["partial_reasons"], ["malformed_rows", "resource_mode_unavailable"])

    async def test_a_bad_type_or_url_is_withheld_as_drift(self):
        self.values[RESOURCE_LIST] = [
            resource(ID_A, "/local/a.js", "synthetic"),
            resource(ID_B, 7),
            {"id": ID_C, "url": "/local/c.js"},
        ]
        reply = await self.run_list()
        rows = self.rows(reply)
        self.assertEqual((rows[ID_A]["type"], rows[ID_A]["url"], rows[ID_A]["invalid_fields"]),
                         (None, "/local/a.js", ["type"]))
        self.assertEqual((rows[ID_B]["type"], rows[ID_B]["url"], rows[ID_B]["url_withheld"],
                          rows[ID_B]["invalid_fields"]), ("module", None, [], ["url"]))
        self.assertEqual((rows[ID_C]["type"], rows[ID_C]["invalid_fields"]), (None, ["type"]))
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("partial", ["field_drift"]))

    async def test_every_core_type_is_kept(self):
        self.values[RESOURCE_LIST] = [resource(f"synthetic-{kind}", f"/local/a.{kind}", kind)
                                      for kind in ("js", "css", "module", "html")]
        reply = await self.run_list()
        self.assertEqual(sorted(row["type"] for row in reply["resources"]), ["css", "html", "js", "module"])
        self.assertEqual(reply["completeness"], "complete")

    async def test_unlisted_row_keys_are_dropped(self):
        self.values[RESOURCE_LIST][0]["synthetic_extra"] = ATTRIBUTE_NEEDLE
        reply = await self.run_list()
        self.assertNotIn(ATTRIBUTE_NEEDLE, json.dumps(reply))
        self.assertEqual(reply["completeness"], "complete")
        for row in reply["resources"]:
            self.assertEqual(set(row), RESOURCE_KEYS)

    async def test_an_empty_list_is_complete(self):
        # Core lists no resources in safe mode; that reply is the same.
        self.values[RESOURCE_LIST] = []
        reply = await self.run_list()
        self.assertEqual((reply["total"], reply["resources"], reply["completeness"]), (0, [], "complete"))


class UrlTests(unittest.TestCase):
    CASES = (
        ("/local/card.js", "/local/card.js", []),
        ("/local/card@2x.js", "/local/card@2x.js", []),
        ("card.js", "card.js", []),
        ("https://cdn.example/a@b.js", "https://cdn.example/a@b.js", []),
        ("https://u@cdn.example/a@b.js", "https://cdn.example/a@b.js", ["userinfo"]),
        ("https://u:p@x@cdn.example/a.js", "https://cdn.example/a.js", ["userinfo"]),
        ("HTTPS://U@CDN.EXAMPLE/A.JS", "HTTPS://CDN.EXAMPLE/A.JS", ["userinfo"]),
        ("http:u@cdn.example/a.js", "http:cdn.example/a.js", ["userinfo"]),
        ("https:\\\\u@cdn.example\\a.js", "https:\\\\cdn.example\\a.js", ["userinfo"]),
        ("//u@cdn.example/a.js", "//cdn.example/a.js", ["userinfo"]),
        ("\\\\u@cdn.example/a.js", "\\\\cdn.example/a.js", ["userinfo"]),
        ("/\\u@cdn.example/a.js", "/\\cdn.example/a.js", ["userinfo"]),
        ("\\/u@cdn.example/a.js", "\\/cdn.example/a.js", ["userinfo"]),
        ("/u@cdn.example/a.js", "/u@cdn.example/a.js", []),
        ("https://cdn.example\\a@b.js", "https://cdn.example\\a@b.js", []),
        ("https://cdn.example/a.js?t=1", "https://cdn.example/a.js", ["query"]),
        ("https://cdn.example/a.js#f?t=1", "https://cdn.example/a.js", ["fragment"]),
        ("https://cdn.example/a.js?t=1#f", "https://cdn.example/a.js", ["fragment", "query"]),
        ("https://cdn.example?u@x", "https://cdn.example", ["query"]),
        ("https://cdn.example#u@x", "https://cdn.example", ["fragment"]),
        (" \thttps://u@cdn.example/a.js\n ", "https://cdn.example/a.js", ["userinfo"]),
        ("ht\ttps://u@cdn.exa\nmple/a.js", "https://cdn.example/a.js", ["userinfo"]),
        ("\x00/local/a.js\x1f", "/local/a.js", []),
        ("https://u@", "https://", ["userinfo"]),
        ("", "", []),
    )

    def test_strip_url(self):
        for url, expected, withheld in self.CASES:
            with self.subTest(url=url):
                self.assertEqual(projections.strip_url(url), (expected, withheld))

    def test_project_resource(self):
        self.assertEqual(projections.project_resource({"type": "js", "url": "/local/a.js?t=1"}),
                         ({"type": "js", "url": "/local/a.js", "url_withheld": ["query"]}, []))
        self.assertEqual(projections.project_resource({"type": core_reads.INVALID, "url": core_reads.INVALID}),
                         ({"type": None, "url": None, "url_withheld": []}, ["type", "url"]))
        self.assertEqual(projections.project_resource(None),
                         ({"type": None, "url": None, "url_withheld": []}, ["type", "url"]))
        self.assertEqual(projections.project_resource({"type": ["js"], "url": "/a.js"}),
                         ({"type": None, "url": "/a.js", "url_withheld": []}, ["type"]))


class ResourceSourceTests(ResourceBase):
    async def test_an_unavailable_list_refuses_before_the_mode_read(self):
        for value in (RuntimeError("synthetic"), {"synthetic": "not a list"}, ["not a row"]):
            with self.subTest(value=type(value).__name__):
                self.calls.clear()
                self.values[RESOURCE_LIST] = value
                await self.refused("sources_unavailable")
                self.assertEqual(self.dispatched(), [RESOURCE_LIST])

    async def test_an_oversized_list_refuses(self):
        self.values[RESOURCE_LIST] = [resource(f"synthetic-{index}", "/a.js") for index in range(core.MAX_ITEMS + 1)]
        await self.refused("sources_unavailable")

    async def test_duplicate_ids_are_both_dropped(self):
        self.values[RESOURCE_LIST].append(resource(ID_A, "/local/duplicate.js"))
        reply = await self.run_list()
        self.assertEqual([row["resource_id"] for row in reply["resources"]], [ID_B, ID_C])
        self.assertEqual(reply["partial_reasons"], ["duplicate_rows"])

    async def test_only_the_two_reads_are_dispatched_in_order(self):
        await self.run_list()
        self.assertEqual(self.calls, [("command", {"type": RESOURCE_LIST}), ("command", {"type": RESOURCE_INFO})])

    def test_reads_are_declared_core_reads_with_the_routed_requirements(self):
        self.assertEqual(RESOURCES.reads, ("dashboard_resources", "dashboard_resource_mode"))
        self.assertEqual(RESOURCES.requirements, (core.BASIC_WEBSOCKET,))
        self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[RESOURCES.name], RESOURCES.requirements)


class ResourceAuthorityTests(ResourceBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        self.core.unavailable = {core.BASIC_WEBSOCKET}
        await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_during_either_read_is_refused(self):
        for command, sent in ((RESOURCE_LIST, [RESOURCE_LIST]), (RESOURCE_INFO, [RESOURCE_LIST, RESOURCE_INFO])):
            with self.subTest(command):
                self.calls.clear()

                def bump(sent_command, command=command):
                    if sent_command == command:
                        self.core.generation += 1
                self.socket.hook = bump
                await self.refused("authority_unavailable")
                self.assertEqual(self.dispatched(), sent)

    async def test_the_session_declares_only_the_two_reads(self):
        declared = []

        def factory(reads):
            declared.append(reads)
            return self.factory(reads)
        request = contracts.validate_list_arguments({}, RESOURCES)
        await service.list_dashboard_resources(request, session_factory=factory, known_secrets=(),
                                               codec=self.codec, budget=BUDGET)
        self.assertEqual(declared, [("dashboard_resources", "dashboard_resource_mode")])


class ResourceSanitizationTests(ResourceBase):
    async def test_a_known_secret_in_a_url_path_is_redacted(self):
        self.values[RESOURCE_LIST][0]["url"] = f"/local/{SECRET}/card.js"
        reply = await self.run_list()
        self.assertNotIn(SECRET, json.dumps(reply))
        self.assertEqual(reply["redaction"]["redacted_field_count"], 1)
        self.assertEqual(reply["partial_reasons"], ["redacted_by_policy"])

    async def test_a_secret_in_an_id_never_reaches_the_reply(self):
        self.values[RESOURCE_LIST].append(resource(ID_SECRET, "/local/x.js"))
        reply = await self.run_list()
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertEqual(reply["total"], 4)
        self.assertIn("redacted_by_policy", reply["partial_reasons"])

    async def test_a_long_url_is_truncated_and_counted(self):
        self.values[RESOURCE_LIST][0]["url"] = "/local/" + "a" * 5_000 + ".js"
        reply = await self.run_list()
        self.assertEqual(reply["redaction"]["truncated_field_count"], 1)
        self.assertIn("truncated_text", reply["partial_reasons"])


class ResourcePagingTests(ResourceBase):
    def setUp(self):
        super().setUp()
        self.values[RESOURCE_LIST] = [resource(f"synthetic-{index:02d}", f"/local/{index}.js") for index in range(25)]

    async def test_cursor_walk_returns_every_resource_once(self):
        ids, cursor, pages = [], "", 0
        while True:
            reply = await self.run_list(limit=10, cursor=cursor)
            pages += 1
            ids += [row["resource_id"] for row in reply["resources"]]
            self.assertEqual((reply["total"], reply["resource_mode"]), (25, "storage"))
            if not reply["has_more"]:
                break
            cursor = reply["next_cursor"]
        self.assertEqual((pages, ids), (3, [f"synthetic-{index:02d}" for index in range(25)]))

    async def test_yaml_positions_page_in_order(self):
        self.yaml(*(f"/local/{index}.js" for index in range(12)))
        first = await self.run_list(limit=10)
        second = await self.run_list(limit=10, cursor=first["next_cursor"])
        self.assertEqual([row["resource_id"] for row in second["resources"]], ["position-00011", "position-00012"])

    async def test_a_changed_resource_set_refuses_the_cursor(self):
        first = await self.run_list(limit=10)
        self.values[RESOURCE_LIST].append(resource("synthetic-new", "/local/new.js"))
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(limit=10, cursor=first["next_cursor"])
        self.assertEqual((error.exception.code, error.exception.details["reason"]),
                         (ErrorCode.STALE_CURSOR, "list_continuity_broken"))

    async def test_a_cursor_of_another_tool_is_refused_before_any_read(self):
        other = CursorCodec("list_labels")
        cursor = other.encode({"v": paging.CURSOR_VERSION, "q": other.fingerprint({}), "o": 10, "s": "x"})
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(cursor=cursor)
        self.assertEqual(error.exception.code, ErrorCode.INVALID_CURSOR)
        self.assertEqual(self.calls, [])

    async def test_small_budget_pages_by_size_and_counts_the_mode(self):
        reply = await self.run_list(limit=25, budget=2_000)
        self.assertTrue(reply["has_more"])
        self.assertEqual(reply["page_limit_reason"], "response_size_limit")
        self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), 2_000)
        with self.assertRaises(GovernanceError) as error:
            await self.run_list(budget=700)
        self.assertEqual(error.exception.details["reason"], "page_exceeds_response_limit")

    async def test_every_page_fits_its_budget_with_the_mode(self):
        # The page is packed against the budget less the resource_mode head,
        # so no budget lets the head push the reply over.
        for budget in range(1_500, 1_650):
            with self.subTest(budget=budget):
                reply = await self.run_list(limit=25, budget=budget)
                self.assertLessEqual(len(json.dumps(reply, separators=(",", ":"))), budget)

    async def test_a_row_reason_is_carried_only_by_the_page_that_holds_it(self):
        self.values[RESOURCE_LIST][24]["type"] = "synthetic"
        first = await self.run_list(limit=20)
        second = await self.run_list(limit=20, cursor=first["next_cursor"])
        self.assertEqual((first["partial_reasons"], second["partial_reasons"]), ([], ["field_drift"]))


class ExposureBase(Base):
    def setUp(self):
        super().setUp()
        self.values[GET_ENTRIES] = {ENTITY: entry(ENTITY, {
            "conversation": {"should_expose": True},
            "cloud.alexa": {"should_expose": False},
            "sensor": {"display_precision": 2, "synthetic": ATTRIBUTE_NEEDLE},
        })}
        # HAMCP-683: Core's exposure list, read only for an unregistered entity.
        self.values[EXPOSE_LIST] = {"exposed_entities": {}}

    def options(self, options):
        self.values[GET_ENTRIES] = {ENTITY: entry(ENTITY, options)}

    async def read(self, budget=BUDGET, entity_id=ENTITY):
        request = contracts.validate_list_arguments({"entity_id": entity_id}, EXPOSURE)
        return await service.get_assistant_exposure(request, session_factory=self.factory,
                                                    known_secrets=(SECRET, ID_SECRET), budget=budget)

    async def refused(self, reason, **arguments):
        with self.assertRaises(GovernanceError) as error:
            await self.read(**arguments)
        self.assertRefused(reason, error)


class ExposureTests(ExposureBase):
    async def test_stored_values_are_returned(self):
        reply = await self.read()
        self.assertEqual(set(reply), EXPOSURE_KEYS)
        self.assertEqual((reply["schema"], reply["completeness"], reply["partial_reasons"], reply["entity_id"],
                          reply["entity_status"], reply["invalid_fields"]),
                         ("assistant-exposure-v2", "complete", [], ENTITY, "registered", []))
        self.assertEqual(reply["exposed_to"], {"cloud.alexa": False, "cloud.google_assistant": None,
                                               "conversation": True})
        self.assertIs(reply["is_exposed_anywhere"], True)
        # HAMCP-683: the entity's state is read once; it has no area, device or label.
        self.assertEqual([source["source"] for source in reply["sources"]], ["entity_exposure_entries", "states"])

    async def test_exposed_anywhere_is_false_only_when_every_value_is_false(self):
        for options, expected in (
            ({assistant: {"should_expose": False} for assistant in core.EXPOSURE_ASSISTANTS}, False),
            ({"cloud.alexa": {"should_expose": False}, "conversation": {"should_expose": False}}, None),
            ({}, None),
            ({"cloud.google_assistant": {"should_expose": True}}, True),
        ):
            with self.subTest(options=options):
                self.options(options)
                self.assertIs((await self.read())["is_exposed_anywhere"], expected)

    async def test_an_assistant_setting_without_should_expose_is_nothing_stored(self):
        self.options({"conversation": {"synthetic": True}, "cloud.alexa": None})
        reply = await self.read()
        self.assertEqual(reply["exposed_to"], {"cloud.alexa": None, "cloud.google_assistant": None,
                                               "conversation": None})
        self.assertEqual(reply["completeness"], "complete")

    async def test_only_the_one_entity_read_is_sent(self):
        # HAMCP-683: plus one state read; a registered entity never sends the exposure list.
        await self.read()
        self.assertEqual(self.calls, [("command", {"type": GET_ENTRIES, "entity_ids": [ENTITY]}),
                                      ("rest", "GET", "/states")])

    async def test_nothing_else_of_the_entry_is_returned(self):
        rendered = json.dumps(await self.read())
        for needle in (ATTRIBUTE_NEEDLE, "display_precision", "01JSYNTHETIC", "synthetic-light.synthetic_lamp",
                       "aliases", "options", "platform"):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, rendered)

    async def test_an_unregistered_entity_is_partial_with_every_value_null(self):
        self.values[GET_ENTRIES] = {ENTITY: None}
        reply = await self.read()
        self.assertEqual((reply["entity_status"], reply["completeness"], reply["partial_reasons"]),
                         ("not_registered", "partial", ["not_in_entity_registry"]))
        self.assertEqual(reply["exposed_to"], dict.fromkeys(core.EXPOSURE_ASSISTANTS))
        self.assertIsNone(reply["is_exposed_anywhere"])

    async def test_a_drifted_setting_is_withheld_and_named(self):
        for options, invalid in (
            ({"conversation": {"should_expose": "yes"}, "cloud.alexa": {"should_expose": True}}, ["conversation"]),
            ({"conversation": {"should_expose": 1}}, ["conversation"]),
            ({"cloud.alexa": ["synthetic"], "conversation": {"should_expose": None}},
             ["cloud.alexa", "conversation"]),
        ):
            with self.subTest(options=options):
                self.options(options)
                reply = await self.read()
                self.assertEqual((reply["invalid_fields"], reply["partial_reasons"]), (invalid, ["field_drift"]))
                for assistant in invalid:
                    self.assertIsNone(reply["exposed_to"][assistant])

    async def test_drift_never_counts_as_exposed_or_not(self):
        self.options({assistant: {"should_expose": False} for assistant in core.EXPOSURE_ASSISTANTS[:2]}
                     | {"conversation": {"should_expose": "false"}})
        self.assertIsNone((await self.read())["is_exposed_anywhere"])

    async def test_options_absent_or_not_a_mapping_is_drift_for_every_assistant(self):
        for value in ("absent", None, ["synthetic"]):
            with self.subTest(value=value):
                row = entry(ENTITY, {})
                if value == "absent":
                    del row["options"]
                else:
                    row["options"] = value
                self.values[GET_ENTRIES] = {ENTITY: row}
                reply = await self.read()
                self.assertEqual((reply["invalid_fields"], reply["partial_reasons"], reply["entity_status"]),
                                 (sorted(core.EXPOSURE_ASSISTANTS), ["field_drift"], "registered"))
                self.assertIsNone(reply["is_exposed_anywhere"])

    async def test_another_entity_in_the_reply_is_drift_and_never_returned(self):
        self.values[GET_ENTRIES]["light.synthetic_other"] = entry("light.synthetic_other", {
            "conversation": {"should_expose": ATTRIBUTE_NEEDLE}})
        reply = await self.read()
        self.assertEqual((reply["partial_reasons"], reply["invalid_fields"]), (["field_drift"], []))
        self.assertNotIn("synthetic_other", json.dumps(reply))
        self.assertIs(reply["exposed_to"]["conversation"], True)

    async def test_an_unreadable_reply_refuses(self):
        for value in (RuntimeError("synthetic"), [ENTITY], {}, {"light.synthetic_other": None},
                      {ENTITY: "synthetic"}, {ENTITY: ["synthetic"]}):
            with self.subTest(value=repr(value)):
                self.values[GET_ENTRIES] = value
                await self.refused("sources_unavailable")

    async def test_a_secret_shaped_entity_id_is_redacted(self):
        entity_id = f"light.{ID_SECRET}"
        self.values[GET_ENTRIES] = {entity_id: entry(entity_id, {"conversation": {"should_expose": True}})}
        reply = await self.read(entity_id=entity_id)
        self.assertNotIn(ID_SECRET, json.dumps(reply))
        self.assertEqual((reply["partial_reasons"], reply["redaction"]["redacted_field_count"]),
                         (["redacted_by_policy"], 1))
        self.assertIs(reply["exposed_to"]["conversation"], True)

    async def test_too_small_a_budget_refuses(self):
        await self.refused("sources_unavailable", budget=100)


class ExposureAuthorityTests(ExposureBase):
    async def assertRefusedBeforeDispatch(self):
        await self.refused("authority_unavailable")
        self.assertEqual(self.calls, [])

    async def test_anonymous_caller_is_refused(self):
        self.telemetry.caller_id = "anonymous"
        await self.assertRefusedBeforeDispatch()

    async def test_degraded_core_gate_is_refused(self):
        self.core.unavailable = {core.BASIC_WEBSOCKET}
        await self.assertRefusedBeforeDispatch()

    async def test_denied_dispatch_authorizer_is_refused(self):
        self.authorized = False
        await self.assertRefusedBeforeDispatch()

    async def test_lease_change_mid_read_is_refused(self):
        def bump(command):
            self.core.generation += 1
        self.socket.hook = bump
        await self.refused("authority_unavailable")

    async def test_the_session_declares_only_the_one_read(self):
        declared = []

        def factory(reads):
            declared.append(reads)
            return self.factory(reads)
        request = contracts.validate_list_arguments({"entity_id": ENTITY}, EXPOSURE)
        await service.get_assistant_exposure(request, session_factory=factory, known_secrets=(), budget=BUDGET)
        # HAMCP-683: the exposure list and the enrichment sources.
        self.assertEqual(declared, [("entity_exposure_entries", "exposed_entities", "states", "area_registry",
                                     "floor_registry", "label_registry", "device_registry")])

    async def test_only_the_contracts_reasons_reach_the_reply(self):
        def factory(reads):
            session = self.factory(reads)
            read = session.exposure_entry

            async def drifted(entity_id):
                result = await read(entity_id)
                return dataclasses.replace(result, partial=(*result.partial, "malformed_rows"))
            session.exposure_entry = drifted
            return session
        request = contracts.validate_list_arguments({"entity_id": ENTITY}, EXPOSURE)
        reply = await service.get_assistant_exposure(request, session_factory=factory, known_secrets=(),
                                                     budget=BUDGET)
        self.assertEqual((reply["completeness"], reply["partial_reasons"]), ("complete", []))

    async def test_a_malformed_entity_id_is_never_sent(self):
        session = self.factory(("entity_exposure_entries",))
        for entity_id in ("light", "Light.synthetic", "light.synthetic lamp", 7, None, "light." + "a" * 300):
            with self.subTest(entity_id=entity_id), self.assertRaises(core.CoreReadError):
                await session.exposure_entry(entity_id)
        self.assertEqual(self.calls, [])


class ArgumentTests(unittest.TestCase):
    def test_accepted(self):
        self.assertEqual(contracts.validate_list_arguments({}, RESOURCES).cursor, "")
        self.assertEqual(contracts.validate_list_arguments({"limit": 5, "cursor": ""}, RESOURCES).limit, 5)
        self.assertEqual(contracts.validate_list_arguments({"entity_id": ENTITY}, EXPOSURE).get("entity_id"),
                         ENTITY)

    def test_refused(self):
        for contract, arguments in (
            (RESOURCES, {"entity_id": ENTITY}), (RESOURCES, {"limit": 0}), (RESOURCES, {"synthetic": 1}),
            (EXPOSURE, {}), (EXPOSURE, {"entity_id": None}), (EXPOSURE, {"entity_id": "light"}),
            (EXPOSURE, {"entity_id": "Light.Synthetic"}), (EXPOSURE, {"entity_id": ENTITY, "limit": 5}),
            (EXPOSURE, {"entity_id": ENTITY, "cursor": ""}), (EXPOSURE, {"entity_id": [ENTITY]}),
        ):
            with self.subTest(tool=contract.name, arguments=arguments), self.assertRaises(GovernanceError) as error:
                contracts.validate_list_arguments(arguments, contract)
            self.assertEqual(error.exception.details, {"reason": "invalid_arguments"})

    def test_the_contracts_are_closed(self):
        self.assertEqual(RESOURCES.filters, ())
        self.assertTrue(RESOURCES.paged)
        self.assertFalse(EXPOSURE.paged)
        self.assertEqual(contracts.RESOURCE_TYPES, {"js", "css", "module", "html"})
        self.assertEqual(contracts.RESOURCE_MODES, {"storage", "yaml"})


class ToolTests(Base):
    def setUp(self):
        super().setUp()
        self.values[RESOURCE_LIST] = [resource(ID_A, "/local/a.js?t=1"), resource(ID_B, "/local/b.js")]
        self.values[RESOURCE_INFO] = {"resource_mode": "storage"}
        self.values[GET_ENTRIES] = {ENTITY: entry(ENTITY, {"conversation": {"should_expose": True}})}

    async def asyncSetUp(self):
        runtime = patch.multiple(tool_module.SEARCH, session_factory=self.factory,
                                 known_secrets=(SECRET, ID_SECRET))
        runtime.start()
        self.addCleanup(runtime.stop)

    async def resources(self, **arguments):
        return json.loads(await tool_module.registered_dashboard_resources_tool().run(arguments))

    async def exposure(self, **arguments):
        return json.loads(await tool_module.registered_assistant_exposure_tool().run(arguments))

    async def test_success_envelopes(self):
        for response, total in ((await self.resources(), 2), (await self.exposure(entity_id=ENTITY), None)):
            self.assertEqual({key: response["metadata"][key] for key in
                              ("provider", "data_providers", "fallback", "fallback_occurred", "completeness")},
                             {"provider": "engineering", "data_providers": ["direct_ha_api"],
                              "fallback": "none", "fallback_occurred": False, "completeness": "complete"})
            self.assertEqual(response["warnings"], [])
            if total:
                self.assertEqual(response["data"]["total"], total)
        self.assertIs(response["data"]["exposed_to"]["conversation"], True)

    async def test_partial_results_warn(self):
        self.values[RESOURCE_INFO] = RuntimeError("synthetic")
        response = await self.resources()
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._RESOURCES_PARTIAL]))
        self.values[GET_ENTRIES] = {ENTITY: None}
        response = await self.exposure(entity_id=ENTITY)
        self.assertEqual((response["metadata"]["completeness"], response["warnings"]),
                         ("partial", [tool_module._EXPOSURE_PARTIAL]))
        self.assertEqual(self.telemetry.result_status, "partial")

    async def test_invalid_arguments_are_not_reflected_and_dispatch_nothing(self):
        needle = "Synthetic-Argument-Needle"
        for tool, arguments in (
            (tool_module.registered_dashboard_resources_tool, {needle: 1}),
            (tool_module.registered_dashboard_resources_tool, {"limit": needle}),
            (tool_module.registered_dashboard_resources_tool, {"cursor": needle}),
            (tool_module.registered_assistant_exposure_tool, {}),
            (tool_module.registered_assistant_exposure_tool, {"entity_id": needle}),
            (tool_module.registered_assistant_exposure_tool, {"entity_id": f"light.{needle.lower()}"}),
            (tool_module.registered_assistant_exposure_tool, {"entity_id": ENTITY, "limit": 1}),
            (tool_module.registered_assistant_exposure_tool, {"entity_id": ENTITY, needle: 1}),
        ):
            with self.subTest(tool=tool.__name__, arguments=list(arguments)):
                rendered = await tool().run(arguments)
                response = json.loads(rendered)
                self.assertEqual(response["error_code"], ErrorCode.INVALID_REQUEST.value
                                 if "cursor" not in arguments else ErrorCode.INVALID_CURSOR.value)
                self.assertNotIn(needle, rendered)
                self.assertNotIn(needle.lower(), rendered)
        self.assertEqual(self.calls, [])

    async def test_a_resource_cursor_is_bound_to_this_tool(self):
        first = await self.resources(limit=1)
        cursor = first["data"]["next_cursor"]
        self.assertEqual(tool_module.RESOURCE_CURSORS.decode(cursor)["o"], 1)
        for other in (tool_module.LABEL_CURSORS, tool_module.CATEGORY_CURSORS, tool_module.GROUP_CURSORS,
                      tool_module.SCENE_CURSORS, tool_module.HELPER_CURSORS):
            with self.subTest(other=other.feature), self.assertRaises(GovernanceError):
                other.decode(cursor)
        second = await self.resources(limit=1, cursor=cursor)
        self.assertEqual(second["data"]["resources"][0]["resource_id"], ID_B)

    async def test_policy_refusal_dispatches_nothing(self):
        for tool, arguments, name in (
            (tool_module.registered_dashboard_resources_tool, {}, RESOURCES.name),
            (tool_module.registered_assistant_exposure_tool, {"entity_id": ENTITY}, EXPOSURE.name),
        ):
            with self.subTest(name), patch.object(tool_module, "native_list_policy_allows_read",
                                                  return_value=False) as allowed:
                response = json.loads(await tool().run(arguments))
                allowed.assert_called_once_with(name)
                self.assertEqual(response["error_code"], ErrorCode.PROVIDER_PROHIBITED.value)
        self.assertEqual(self.calls, [])

    async def test_unconfigured_runtime_is_unavailable(self):
        with patch.object(tool_module.SEARCH, "session_factory", None):
            for response in (await self.resources(), await self.exposure(entity_id=ENTITY)):
                self.assertEqual(response["details"], {"reason": "authority_unavailable"})
        self.assertEqual(self.calls, [])


class RegistrationTests(unittest.TestCase):
    def test_schemas_and_annotations(self):
        resources = tool_module.registered_dashboard_resources_tool()
        exposure = tool_module.registered_assistant_exposure_tool()
        self.assertEqual((resources.name, exposure.name), (RESOURCES.name, EXPOSURE.name))
        self.assertEqual(set(resources.parameters["properties"]), {"limit", "cursor"})
        self.assertNotIn("required", resources.parameters)
        self.assertEqual(set(exposure.parameters["properties"]), {"entity_id"})
        self.assertEqual(exposure.parameters["required"], ["entity_id"])
        self.assertEqual(exposure.parameters["properties"]["entity_id"]["maxLength"], 255)
        for tool in (resources, exposure):
            with self.subTest(tool.name):
                self.assertFalse(tool.parameters["additionalProperties"])
                annotations = tool.annotations
                self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint,
                                  annotations.idempotentHint, annotations.openWorldHint), (True, False, True, False))
                self.assertIn("Read-only", tool.description)
        self.assertIn("query string, fragment and user", resources.description)
        self.assertIn("Never changes exposure", " ".join(exposure.description.split()))

    def test_registered_routed_and_cataloged(self):
        for contract, policy_id in ((RESOURCES, "dashboard_resource_list_read_v1"),
                                    (EXPOSURE, "assistant_exposure_read_v1")):
            name = contract.name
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
                                 ("none", contract.profile, "engineering"))
                # HAMCP-683: the exposure read adds states and the registries.
                self.assertEqual(STATIC_TOOL_CORE_REQUIREMENTS[name], (core.BASIC_WEBSOCKET,) if contract is RESOURCES
                                 else ("core.basic_rest_read", core.BASIC_WEBSOCKET, "core.non_device_registry_read",
                                       "core.direct_device_registry_read"))

    def test_cursor_audit_entries(self):
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_ARGUMENTS[RESOURCES.name], ("cursor",))
        self.assertEqual(tool_routing.CONTINUATION_CURSOR_MAX_CHARS[RESOURCES.name], paging.MAX_CURSOR_CHARS)
        self.assertNotIn(RESOURCES.name, tool_routing.NULLABLE_CONTINUATION_CURSOR_TOOLS)
        # One reply, no cursor.
        self.assertNotIn(EXPOSURE.name, tool_routing.CONTINUATION_CURSOR_ARGUMENTS)
        self.assertNotIn(EXPOSURE.name, tool_routing.CONTINUATION_CURSOR_MAX_CHARS)

    def test_policy_gate_refuses_every_weakened_decision(self):
        for name in (RESOURCES.name, EXPOSURE.name):
            allowed = routing.routing_for_tool(name)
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
                with self.subTest(name=name, change=label), patch.object(routing, "routing_for_tool",
                                                                          return_value=decision):
                    self.assertFalse(routing.native_list_policy_allows_read(name))

    def test_the_delegated_twins_stay_routed(self):
        # B8: both twins are kept until their gaps close.
        for twin, projections_ in (("ha_config_list_dashboard_resources", upstream_config.PROJECTIONS),
                                   ("ha_get_entity_exposure", upstream_entities.PROJECTIONS)):
            with self.subTest(twin):
                self.assertIn(twin, projections_)
                self.assertIn(twin, TWIN_ROWS)

    def test_the_exposure_list_is_reachable_only_as_its_one_read(self):
        # B3 kept the list command never-sent; HAMCP-683 (D5, ADR-022)
        # supersedes that: it is the one ``exposed_entities`` read, admin-only
        # in Core. It stays in the security metadata reader's never-sent list,
        # which is scoped to that reader.
        self.assertIn(EXPOSE_LIST, security_metadata.NEVER_SENT_COMMANDS)
        self.assertEqual([name for name, read in core.READS.items() if read.command == EXPOSE_LIST],
                         ["exposed_entities"])
        commands = {read.command for read in core.READS.values()}
        # HAMCP-645: ``person/list`` is the dedicated ``persons`` read (a
        # projection that withholds ``user_id`` and ``picture``); it stays in
        # the governed-payload never-sent list, which this read does not use.
        self.assertFalse(commands & set(security_metadata.NEVER_SENT_COMMANDS) - {"person/list", EXPOSE_LIST})


class CoreRowTests(unittest.TestCase):
    """Q-A: the three rows are additive and native search never issues them."""

    def test_the_new_rows(self):
        expected = {
            "dashboard_resources": ("websocket", RESOURCE_LIST, core.BASIC_WEBSOCKET, False, "listed", "id"),
            "dashboard_resource_mode": ("websocket", RESOURCE_INFO, core.BASIC_WEBSOCKET, False, "info", None),
            "entity_exposure_entries": ("websocket", GET_ENTRIES, core.BASIC_WEBSOCKET, False,
                                        "exposure_entries", None),
        }
        for name, row in expected.items():
            read = core.READS[name]
            with self.subTest(name):
                self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape,
                                  read.key), row)
                self.assertNotIn(name, core.WHOLE_ROWS)
        self.assertIs(core.READS["entity_exposure_entries"].argument, core.STRICT_ENTITY_ID)
        self.assertEqual(dict(core.ROW_FIELDS["dashboard_resources"]),
                         {"id": core.STR, "type": core.STR, "url": core.STR})
        self.assertEqual(core.OPTIONAL_FIELDS["dashboard_resources"], {"id"})
        self.assertEqual(dict(core.ROW_FIELDS["dashboard_resource_mode"]), {"resource_mode": core.STR})
        self.assertNotIn("entity_exposure_entries", core.ROW_FIELDS)

    def test_native_search_and_helper_settings_never_declare_the_new_rows(self):
        new = {"dashboard_resources", "dashboard_resource_mode", "entity_exposure_entries"}
        reads = set()
        for size in range(1, len(configs.CONFIG_TYPES) + 1):
            for types in itertools.combinations(configs.CONFIG_TYPES, size):
                for query in ("synthetic", "light.synthetic_a"):
                    request = configs.ConfigRequest(query, False, types, 10, 0)
                    reads |= set(configs.reads_for(request)) | set(engine.reads_for(None, request))
        reads |= set(helper_contracts.reads_for(helper_contracts.validate_arguments({})))
        self.assertTrue(reads)
        self.assertFalse(reads & new)
        # No other search or helper-settings module names a new row.
        package = Path(core.__file__).resolve().parent.parent
        for path in sorted([*(package / "search").glob("*.py"), *(package / "helper_settings").glob("*.py")]):
            if path.name in ("core_contracts.py", "core_reads.py"):
                continue
            with self.subTest(path=path.name):
                source = path.read_text(encoding="utf-8")
                self.assertFalse({name for name in new if f'"{name}"' in source})

    def test_the_assistants_are_cores_known_assistants(self):
        self.assertEqual(core.EXPOSURE_ASSISTANTS, security_metadata.KNOWN_ASSISTANTS)

    def test_the_payload_is_one_strict_entity(self):
        self.assertEqual(core.exposure_payload(ENTITY), {"type": GET_ENTRIES, "entity_ids": [ENTITY]})
        for entity_id in ("light", "light.", "Light.x", "light.x y", 7, None, ["light.x"]):
            with self.subTest(entity_id=entity_id), self.assertRaises(core.CoreReadError):
                core.exposure_payload(entity_id)

    def test_the_existing_entity_entries_row_is_unchanged(self):
        read = core.READS["entity_registry_entries"]
        self.assertEqual(read.command, GET_ENTRIES)
        self.assertNotEqual(read.shape, core.READS["entity_exposure_entries"].shape)

    def test_listed_rows_keep_cores_positions_and_drop_non_mappings(self):
        result = core_reads.project_listed("dashboard_resources", [
            resource(ID_B, "/b.js"), "synthetic", resource(None, "/a.js", synthetic=ATTRIBUTE_NEEDLE)])
        self.assertEqual((result.status, result.dropped, result.partial), (core.PARTIAL, 1, ("malformed_rows",)))
        self.assertEqual([None if row is None else dict(row) for row in result.value],
                         [{"id": ID_B, "type": "module", "url": "/b.js"}, None, {"type": "module", "url": "/a.js"}])
        self.assertEqual(core_reads.project_listed("dashboard_resources", ["a", 1]).status, core.UNAVAILABLE)

    def test_listed_rows_mark_a_wrong_kind_invalid(self):
        result = core_reads.project_listed("dashboard_resources", [{"id": 7, "url": "/a.js"}])
        [row] = result.value
        self.assertEqual(dict(row), {"id": core_reads.INVALID, "type": core_reads.INVALID, "url": "/a.js"})
        self.assertEqual(result.partial, ("field_drift",))

    def test_should_expose_values(self):
        for options, expected in (({}, None), ({"conversation": None}, None), ({"conversation": {}}, None),
                                  ({"conversation": {"should_expose": True}}, True),
                                  ({"conversation": {"should_expose": False}}, False),
                                  ({"conversation": {"should_expose": 0}}, core_reads.INVALID),
                                  ({"conversation": {"should_expose": None}}, core_reads.INVALID),
                                  ({"conversation": "synthetic"}, core_reads.INVALID)):
            with self.subTest(options=options):
                self.assertIs(core_reads._should_expose(options, "conversation"), expected)

    def test_a_listed_reply_that_is_not_a_list_is_unavailable(self):
        for raw in (None, {}, {"id": ID_B}, "", "/a.js", 5):
            with self.subTest(raw=raw):
                result = core_reads.project_listed("dashboard_resources", raw)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))

    def test_an_info_reply_that_is_not_a_mapping_is_unavailable(self):
        for raw in (None, [], ["storage"], "storage", 5):
            with self.subTest(raw=raw):
                result = core_reads.project_info("dashboard_resource_mode", raw)
                self.assertEqual((result.status, result.reason), (core.UNAVAILABLE, "invalid_response"))

    def test_the_exposure_projection_reports_its_own_drift(self):
        unknown = {assistant: core_reads.INVALID for assistant in core.EXPOSURE_ASSISTANTS}
        for row, settings in (
                ({"options": None}, unknown), ({}, unknown), ({"options": ["conversation"]}, unknown),
                ({"options": {"conversation": {"should_expose": 0}}},
                 {"cloud.alexa": None, "cloud.google_assistant": None, "conversation": core_reads.INVALID})):
            with self.subTest(row=row):
                result = core_reads.project_exposure(ENTITY, {ENTITY: row})
                self.assertEqual((result.status, result.partial), (core.PARTIAL, ("field_drift",)))
                self.assertEqual(dict(result.value), settings)
        result = core_reads.project_exposure(ENTITY, {ENTITY: {"options": {"conversation": {"should_expose": True}}}})
        self.assertEqual((result.status, result.partial), (core.COMPLETE, ()))


class SessionDeclarationTests(Base):
    """Each new session method refuses a read the session did not declare,
    or a declared read of another shape, before anything is sent."""

    async def assertSessionRefuses(self, reads, call):
        session = self.factory(reads)
        with self.assertRaises(core.CoreReadError) as error:
            await call(session)
        self.assertEqual(error.exception.reason, "invalid_arguments")
        self.assertEqual(self.calls, [])

    async def test_an_undeclared_listed_read_refuses(self):
        await self.assertSessionRefuses(("dashboard_resource_mode",),
                                        lambda session: session.listed("dashboard_resources"))

    async def test_a_listed_read_of_another_shape_refuses(self):
        await self.assertSessionRefuses(("dashboard_resource_mode",),
                                        lambda session: session.listed("dashboard_resource_mode"))

    async def test_an_undeclared_info_read_refuses(self):
        await self.assertSessionRefuses(("dashboard_resources",),
                                        lambda session: session.info("dashboard_resource_mode"))

    async def test_an_info_read_of_another_shape_refuses(self):
        await self.assertSessionRefuses(("dashboard_resources",),
                                        lambda session: session.info("dashboard_resources"))

    async def test_an_undeclared_exposure_read_refuses(self):
        await self.assertSessionRefuses(("entity_registry_entries",),
                                        lambda session: session.exposure_entry(ENTITY))


class ParityTests(unittest.TestCase):
    """Every key the delegated twins admit maps to a native field, a native
    reply key, or a named exclusion. The twins stay (B8)."""

    RESOURCES = {
        "id": ("field", "resource_id"), "type": ("field", "type"), "url": ("field", "url"),
        "resource_mode": ("reply", "resource_mode"), "resources": ("reply", "resources"),
        "count": ("reply", "returned"), "total_count": ("reply", "total"), "has_more": ("reply", "has_more"),
        "limit": ("excluded", "cursor paging: limit is an argument"),
        "offset": ("excluded", "cursor paging replaces offsets"),
        "next_offset": ("excluded", "cursor paging: next_cursor"),
        "by_type": ("excluded", "count of rows per type; derivable from the rows"),
        "inline_count": ("excluded", "ha-mcp's inline-code resource count; the native URL is stripped, not decoded"),
        "content_truncated": ("excluded", "ha-mcp's inline-code preview; never returned natively"),
        "content_truncation_note": ("excluded", "ha-mcp's inline-code preview; never returned natively"),
        "migration_hint": ("excluded", "ha-mcp's own advice text"),
        "note": ("excluded", "ha-mcp's own advice text"),
        "action": ("excluded", "the Engineering envelope reports the operation"),
        "success": ("excluded", "the Engineering envelope reports success and errors"),
    }
    EXPOSURE = {
        "entity_id": ("reply", "entity_id"), "exposed_to": ("reply", "exposed_to"),
        "is_exposed_anywhere": ("reply", "is_exposed_anywhere"),
        "has_custom_settings": ("excluded", "derivable: any exposed_to value that is not null"),
        "exposed_entities": ("excluded", "B3: the exposure list stays with the twin"),
        "area": ("excluded", "read by get_entity"), "floor": ("excluded", "read by get_entity"),
        "labels": ("excluded", "read by get_entity"), "domain": ("excluded", "part of entity_id"),
        "friendly_name": ("excluded", "read by get_entity"), "state": ("excluded", "read by get_entity"),
        "note": ("excluded", "ha-mcp's own advice text"),
        "success": ("excluded", "the Engineering envelope reports success and errors"),
    }

    def test_every_twin_key_is_mapped(self):
        self.assertEqual(set(self.RESOURCES), set(TWIN_ROWS["ha_config_list_dashboard_resources"].admitted))
        self.assertEqual(set(self.EXPOSURE), set(TWIN_ROWS["ha_get_entity_exposure"].admitted))
        for table in (self.RESOURCES, self.EXPOSURE):
            for key, (kind, target) in table.items():
                with self.subTest(key=key):
                    self.assertIn(kind, ("field", "reply", "excluded"))
                    if kind == "field":
                        self.assertIn(target, RESOURCE_KEYS)
                    elif kind == "reply" and table is self.EXPOSURE:
                        self.assertIn(target, EXPOSURE_KEYS)


if __name__ == "__main__":
    unittest.main()
