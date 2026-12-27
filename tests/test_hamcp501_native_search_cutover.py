"""HAMCP-501 W6: the native ``ha_search`` cutover, end to end.

The registered native tool runs over the synthetic Core and configuration files
of ``tests.test_hamcp481_native_search_engine``, directly and through the
authenticated gateway. The delegated ha-mcp search is gone (HAMCP-652); its old
alias is refused. That no tool calls ha-mcp is proved in
``tests.test_hamcp897_no_ha_mcp_call``. Everything is synthetic and offline.
"""

from __future__ import annotations

import ast
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

import httpx  # noqa: E402
from tests import test_hamcp481_native_search_engine as w3  # noqa: E402
from tests.test_hamcp481_native_search_engine import reasons_of  # noqa: E402
from tests.test_hamcp476_automation_run_counts import settings as gateway_settings  # noqa: E402
from ha_mcp_engineering import capabilities  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.native_reads.options_reader import OptionsRead  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_2 as reads_9_2  # noqa: E402
from ha_mcp_engineering.request_context import current_telemetry  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c, reply as reply_module, scoring  # noqa: E402
from ha_mcp_engineering.tools import search as search_module  # noqa: E402
from ha_mcp_engineering.upstream_tool_policy import schema_fingerprint  # noqa: E402


PACKAGE = ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering"
REPLY_BUCKETS = ("entities", "automations", "scripts", "scenes", "helpers", "dashboards")


def expected_data_providers(arguments):
    """HAMCP-700: Core for every search that ran; the configuration mount when
    automations, scripts or helpers were searched (both readers are given)."""

    config = search_module.engine.config_request(search_module.engine.parse_call(arguments))
    mounted = config is not None and bool({"automation", "script", "helper"} & set(config.search_types))
    return ["direct_ha_api"] + (["mounted_configuration"] if mounted else [])


def rpc_result(response):
    """The JSON-RPC result: the app's JSON reply, or the gateway's own SSE
    reply (a refusal the gateway renders before the SDK)."""

    if response.headers.get("content-type", "").startswith("text/event-stream"):
        (line,) = [row for row in response.text.replace("\r", "").splitlines()
                   if row.startswith("data: ")]
        return json.loads(line.removeprefix("data: "))["result"]
    return response.json()["result"]


def ranked(data):
    """Each bucket's (id or name, score, match fields) in reply order."""

    return {bucket: [(row.get("entity_id") or row.get("name"), row["score"], row.get("match_type"),
                      row.get("match_in_name"), row.get("match_in_config"), row.get("match_in_references"))
                     for row in data.get(bucket, ())]
            for bucket in REPLY_BUCKETS}


def native_dashboards(values, text="Kitchen synthview"):
    """HAMCP-447: Core lists one synthetic storage dashboard, whose
    configuration holds ``text``; the default dashboard's holds no view."""

    values["lovelace/dashboards/list"] = [
        {"id": "synthetic_board", "url_path": "synthetic-board", "mode": "storage", "title": "Synthetic",
         "icon": None, "require_admin": False, "show_in_sidebar": True}]
    values["lovelace/config"] = lambda payloads: [
        (True, {"views": [{"title": text}]} if payload.get("url_path") else {"views": []})
        for payload in payloads]


class NativeBase(w3.World):
    """The registered native tool over W3's synthetic Core sessions, composed
    as ``application.py`` composes them."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        runtime = patch.multiple(search_module.SEARCH, session_factory=self.factory,
                                 known_secrets=self.secrets)
        runtime.start()
        self.addCleanup(runtime.stop)
        # HAMCP-537: the tool reads the synthetic configuration files of
        # ``self.bodies``, never the host's mount paths.
        files = patch.object(search_module.SEARCH, "config_reader", self.tool_config_reader)
        files.start()
        self.addCleanup(files.stop)
        # HAMCP-643: the tool reads synthetic stored options, never the host's
        # ``.storage`` (an empty, successful read: no helper entry has options).
        options = patch.object(search_module.SEARCH, "options_reader", self.tool_options_reader)
        options.start()
        self.addCleanup(options.stop)
        self.metadata = None

    def tool_options_reader(self):
        return lambda: OptionsRead("read", None, 5, 0.0, "synthetic", MappingProxyType({}), 0)

    def tool_config_reader(self):
        tree = w3.config_tree(self.bodies)
        return partial(tree.read, search_module.SEARCH.known_secrets)

    async def call(self, **arguments):
        return json.loads(await search_module.registered_tool().run(arguments))

    def check_metadata(self, metadata, data_providers):
        # HAMCP-700: a reply names only the providers its call reached.
        self.assertEqual({key: metadata[key] for key in
                          ("provider", "data_providers", "fallback", "fallback_occurred")},
                         {"provider": "engineering", "data_providers": data_providers,
                          "fallback": "none", "fallback_occurred": False})
        self.assertNotIn("untrusted_upstream_content", metadata)

    async def ok(self, **arguments):
        result = await self.call(**arguments)
        self.assertIs(result["success"], True, result)
        data = result["data"]
        self.check_calls()
        self.check_reply(data)
        self.metadata = result["metadata"]
        self.check_metadata(self.metadata, expected_data_providers(arguments))
        self.assertEqual(self.metadata["completeness"], "partial" if data["partial"] else "complete")
        # HAMCP-523: every reply names its warnings' closed codes, in order.
        self.assertEqual(self.metadata["warning_codes"],
                         [reply_module.WARNING_CODES[text] for text in data.get("warnings", [])])
        self.assertNotIn("visibility_filter_active", json.dumps(result))
        return data

    async def refused_call(self, code, **arguments):
        result = await self.call(**arguments)
        self.assertIs(result["success"], False, result)
        self.assertEqual(result["error_code"], code.value)
        self.assertEqual(result["metadata"]["fallback"], "none")
        self.assertIs(result["metadata"]["fallback_occurred"], False)
        return result

    def registry_row(self, entity_id):
        (row,) = [row for row in self.values["config/entity_registry/list"] if row["entity_id"] == entity_id]
        return row

    def state_row(self, entity_id):
        (row,) = [row for row in self.values["states"] if row["entity_id"] == entity_id]
        return row


class NativeTests(NativeBase):
    """Through the registered tool."""

    async def test_dashboards_are_searched_natively_through_the_tool(self):
        # HAMCP-447: the registered tool searches dashboards from Core; a record
        # is its url_path, title, score and flags.
        native_dashboards(self.values)
        data = await self.ok(query="kitchen", search_types=["dashboard"])
        self.assertEqual(data["dashboards"], [{"url_path": "synthetic-board", "title": "Synthetic", "score": 100,
                                               "match_in_config": True, "match_in_references": False}])
        self.assertEqual((data["config_total_matches"], data["fields_withheld"]), (1, 0))
        self.assertNotIn("synthview", json.dumps(data))

    async def test_each_warning_carries_its_closed_code(self):
        # HAMCP-523: the texts stay in data.warnings; the codes are in
        # metadata.warning_codes, and a warning does not change partial. A search
        # that asks for helpers is partial on its own: HAMCP-643 adds the fixed
        # helper-scope disclosure (flow helpers outside the 17 searched domains
        # are not searched), so it is partial with that one entry (null count).
        data = await self.ok(query="kitchen", search_types=["helper"])
        self.assertEqual(data["warnings"], [reply_module.WARNING_ENTITY_SKIPPED])
        self.assertEqual(self.metadata["warning_codes"], ["entity_search_skipped"])
        self.assertEqual((data["partial"], data["partial_reasons"]),
                         (True, [{"reason": "not_searched", "search_type": "helper",
                                  "count": None, "code": "helper_domain_scope"}]))
        data = await self.ok(query="kitchen", domain_filter="light")
        self.assertEqual(data["warnings"], [reply_module.WARNING_CONFIG_SKIPPED])
        self.assertEqual(self.metadata["warning_codes"], ["config_search_skipped"])
        self.assertEqual((data["partial"], data["partial_reasons"]), (False, []))
        # Both searches run: no warning, and an empty list of codes.
        data = await self.ok(query="kitchen")
        self.assertNotIn("warnings", data)
        self.assertEqual(self.metadata["warning_codes"], [])

    async def test_a_refusal_carries_no_warning_codes(self):
        result = await self.refused_call(ErrorCode.VALIDATION_FAILURE, query="kitchen", limit=0)
        self.assertNotIn("warning_codes", result["metadata"])

    async def test_an_unconfigured_runtime_refuses_before_any_read(self):
        with patch.multiple(search_module.SEARCH, session_factory=None):
            result = await self.refused_call(ErrorCode.PROVIDER_UNAVAILABLE, query="kitchen")
        self.assertEqual(result["details"]["source"], "core_authority")
        self.assertEqual((self.calls, self.reads), ([], []))

    async def test_the_policy_gate_refuses_before_any_read(self):
        with patch.object(search_module, "native_search_policy_allows_read", return_value=False):
            await self.refused_call(ErrorCode.PROVIDER_PROHIBITED, query="kitchen")
        self.assertEqual((self.calls, self.reads), ([], []))

    async def test_invalid_arguments_refuse_before_any_read(self):
        for arguments in ({"query": "kitchen", "synthetic_unreviewed": True}, {"query": "kitchen", "limit": 0},
                          {"query": "kitchen", "include_config": "false"}, {}, {"query": "   "}):
            with self.subTest(arguments=sorted(arguments)):
                await self.refused_call(ErrorCode.VALIDATION_FAILURE, **arguments)
        self.assertEqual((self.calls, self.reads), ([], []))

    async def test_a_core_failure_refuses_with_no_delegated_fallback(self):
        # Design section 8.13: a Core source that cannot be read refuses the
        # call; nothing falls back to the delegated search.
        self.values["states"] = HomeAssistantApiError("synthetic states failure")
        result = await self.refused_call(ErrorCode.PROVIDER_UNAVAILABLE, query="kitchen")
        # The session was opened, then its states read failed.
        self.check_metadata(result["metadata"], ["direct_ha_api"])

    async def test_only_the_fixed_read_only_core_commands_are_sent(self):
        # HAMCP-447: the native dashboard reads are pinned too.
        native_dashboards(self.values)
        await self.ok(query="kitchen", search_types=["automation", "script", "scene", "helper", "dashboard"])
        self.assertEqual(len(self.batches("lovelace/config")), 1)
        await self.ok(query="light.kitchen")
        await self.ok(query="kitchen", exact_match=False,
                      result_fields=["entity_id", "area", "floor", "labels", "aliases"])
        # ``check_calls`` pinned each Core command.


class ScorerTests(NativeBase):
    """Design section 3.5 (W1) and Cursor 506 notes, through the registered tool."""

    async def same(self, padded, plain, **arguments):
        first = await self.ok(query=padded, **arguments)
        second = await self.ok(query=plain, **arguments)
        self.assertEqual(ranked(first), ranked(second))
        self.assertEqual(reasons_of(first), reasons_of(second))
        return second

    async def test_case_and_padding_score_as_the_lowered_stripped_query(self):
        data = await self.same("  HaLL LiGHT  ", "hall light")
        self.assertEqual([(row["entity_id"], row["score"]) for row in data["entities"]], [("light.hall", 80)])
        data = await self.same("  VeRanda ", "veranda", exact_match=False)
        self.assertIn("light.porch", [row["entity_id"] for row in data["entities"]])
        # HAMCP-537: automation rows are native, scored from the configuration
        # files over the lowered, stripped query.
        data = await self.same("  MORNING Routine ", "morning routine", search_types=["automation"])
        self.assertEqual([(row["entity_id"], row["match_in_name"]) for row in data["automations"]],
                         [("automation.morning", True)])
        # The deep path: an entity-id-shaped query reads Core's search graph
        # once, lowered and stripped (design section 8 step 5); the graph
        # marks the automation's references.
        self.calls.clear()
        data = await self.same("  LIGHT.KITCHEN ", "light.kitchen")
        related = self.batches("search/related")
        self.assertEqual(len(related), 2)
        self.assertEqual([[payload["item_id"] for payload in batch] for batch in related],
                         [["light.kitchen"], ["light.kitchen"]])
        self.assertIs({row["entity_id"]: row for row in data["automations"]}
                      ["automation.morning"]["match_in_references"], True)

    async def test_an_empty_hidden_by_is_hidden_and_penalized(self):
        visible = await self.ok(query="porch light")
        (open_score,) = [row["score"] for row in visible["entities"] if row["entity_id"] == "light.porch"]
        self.registry_row("light.porch")["hidden_by"] = ""
        hidden = await self.ok(query="porch light")
        (empty_score,) = [row["score"] for row in hidden["entities"] if row["entity_id"] == "light.porch"]
        self.registry_row("light.porch")["hidden_by"] = "user"
        user = await self.ok(query="porch light")
        (user_score,) = [row["score"] for row in user["entities"] if row["entity_id"] == "light.porch"]
        self.assertLess(empty_score, open_score)
        self.assertEqual(empty_score, user_score)

    async def test_include_hidden_false_excludes_before_scoring(self):
        self.registry_row("light.porch")["hidden_by"] = ""
        data = await self.ok(query="porch", exact_match=False, include_hidden=False)
        self.assertNotIn("light.porch", [row["entity_id"] for row in data["entities"]])
        # A hidden entity is not even a fuzzy candidate: its aliases are not read.
        for batch in self.batches("config/entity_registry/get_entries"):
            for payload in batch:
                self.assertNotIn("light.porch", payload["entity_ids"])
        self.assertNotIn("light.hall", json.dumps(data["entities"]))

    async def test_domain_filter_narrows_before_scoring(self):
        data = await self.ok(query="kitchen", exact_match=False, domain_filter="light")
        self.assertTrue(data["entities"])
        self.assertEqual({row["domain"] for row in data["entities"]}, {"light"})
        for batch in self.batches("config/entity_registry/get_entries"):
            for payload in batch:
                self.assertTrue(all(entity_id.startswith("light.") for entity_id in payload["entity_ids"]))
        # X1: a domain intent skips configuration search unless search_types is explicit.
        self.assertEqual(data["config_total_matches"], 0)

    async def test_a_null_alias_is_dropped_and_a_non_string_alias_is_disclosed(self):
        with patch.dict(w3.ALIASES, {"light.porch": [None, "Veranda"]}):
            data = await self.ok(query="veranda", exact_match=False)
        self.assertIn("light.porch", [row["entity_id"] for row in data["entities"]])
        with patch.dict(w3.ALIASES, {"light.porch": [7, "Veranda"]}):
            data = await self.ok(query="veranda", exact_match=False)
        self.assertNotIn("light.porch", [row["entity_id"] for row in data["entities"]])
        self.assertEqual(reasons_of(data).get(("source_unavailable", "entity", "entity_aliases")), 1)

    async def test_the_friendly_name_falls_back_to_the_entity_id(self):
        del self.state_row("switch.fan")["attributes"]["friendly_name"]
        data = await self.ok(query="fan")
        self.assertEqual({row["entity_id"]: row["friendly_name"] for row in data["entities"]}["switch.fan"],
                         "switch.fan")

    async def test_an_empty_query_with_a_domain_lists_the_domain(self):
        for query in ("", "   "):
            with self.subTest(query=query):
                data = await self.ok(query=query, domain_filter="light")
                self.assertEqual(data["search_type"], "domain_listing")
                self.assertEqual({row["domain"] for row in data["entities"]}, {"light"})
        self.calls.clear()
        self.reads.clear()
        await self.refused_call(ErrorCode.VALIDATION_FAILURE, query="")
        self.assertEqual((self.calls, self.reads), ([], []))

    def test_the_callers_use_the_scoring_constants(self):
        uses = {}
        for name in ("entities.py", "configs.py"):
            tree = ast.parse((PACKAGE / "search" / name).read_text(encoding="utf-8"))
            uses[name] = {node.attr for node in ast.walk(tree)
                          if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                          and node.value.id == "scoring"}
        self.assertIn("AREA_QUERY_FUZZY_THRESHOLD", uses["entities.py"])
        self.assertIn("GRAPH_HIT_SCORE", uses["configs.py"])
        self.assertEqual((scoring.AREA_QUERY_FUZZY_THRESHOLD, scoring.GRAPH_HIT_SCORE), (80, 100))

    async def test_no_visibility_filter_is_read_or_reported(self):
        # HAMCP-499 is not ported: no ha-mcp settings or visibility read, and
        # no visibility caveat in the reply.
        result = await self.call(query="kitchen")
        encoded = json.dumps(result)
        for absent in ("visibility_filter_active", "Coverage is limited to entities visible",
                       "VISIBLE_SCOPE"):
            self.assertNotIn(absent, encoded)


class RoutedTests(NativeBase):
    """Through ``AuthenticatedMcpGateway``: the static-tool Core lease is the
    native request's ``core_dispatch_authorizer`` (D5)."""

    def lease(self, **changes):
        values = {"acquire": Mock(return_value=object()), "consume": Mock(return_value=("synthetic-commit",)),
                  "revalidate": Mock(return_value=True), "finish": Mock(return_value=True),
                  "release": Mock(return_value=True), **changes}
        return SimpleNamespace(**values)

    async def post(self, arguments, *, core=None, name="ha_search"):
        self.parents = []
        core = core or self.lease()

        async def app(scope, receive, send):
            rpc = json.loads((await receive())["body"])
            telemetry = current_telemetry()
            self.parents.append((telemetry, telemetry.core_dispatch_authorizer))
            rendered = await search_module.registered_tool().run(rpc["params"]["arguments"])
            result = {"jsonrpc": "2.0", "id": rpc["id"],
                      "result": {"content": [{"type": "text", "text": rendered}], "isError": False}}
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": json.dumps(result).encode()})

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        audit_path = directory / "audit.jsonl"
        config = gateway_settings(audit_path=str(audit_path))
        front = AuthenticatedMcpGateway(app, config, AuditLogger(str(audit_path), config.access_secret),
                                        core_runtime=core)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=front), base_url=f"http://127.0.0.1:{config.port}") as http:
            response = await http.post(f"/{config.access_secret}/mcp", json={
                "jsonrpc": "2.0", "id": "synthetic-request", "method": "tools/call",
                "params": {"name": name, "arguments": arguments}})
        audit = audit_path.read_text() if audit_path.exists() else ""
        records = [json.loads(row) for row in audit.splitlines()]
        (record,) = [record for record in records if record.get("tool_name") == name]
        return json.loads(rpc_result(response)["content"][0]["text"]), core, record, audit

    async def test_the_audit_is_bounded_and_carries_no_text(self):
        arguments = {"query": "synthetic-needle-query", "area_filter": "synthetic-needle-area",
                     "exact_match": False, "limit": 25, "offset": 0, "result_fields": ["entity_id", "area"]}
        result, _, record, audit = await self.post(arguments)
        self.assertIs(result["success"], True, result)
        self.assertEqual(record["parameters"], search_module.audit_parameters(arguments))
        self.assertEqual(set(record["parameters"]), set(search_module.audit_parameters({})))
        self.assertEqual((record["parameters"]["provider"], record["parameters"]["fallback"]),
                         ("engineering", "none"))
        self.assertEqual(record["resource_ids"], {})
        for needle in ("synthetic-needle-query", "synthetic-needle-area"):
            self.assertNotIn(needle, audit)

    async def test_a_flow_helper_search_is_audited_by_its_completeness(self):
        # HAMCP-643 (architect ruling, relayed): the native helper path keeps the
        # delegated route's audit rule: complete is "success", a reply with partial
        # reasons is "partial". Every reply that asks for helpers carries the fixed
        # helper-scope disclosure, so it is never complete and audits "partial", with
        # or without a failed options read (a ruling accepted for the release notes).
        # (A failure keeps the existing failure rule, pinned by the refusal tests below.)
        scope = {"reason": "not_searched", "search_type": "helper", "count": None,
                 "code": "helper_domain_scope"}
        ok = OptionsRead("read", None, 5, 0.0, "synthetic", MappingProxyType({}), 0)
        failed = OptionsRead("failed", "storage_unreadable", None, None, None, MappingProxyType({}), 0)
        arguments = {"query": "kitchen", "search_types": ["helper"]}
        with patch.object(search_module.SEARCH, "options_reader", lambda: (lambda: ok)):
            result, _, record, _ = await self.post(arguments)
        self.assertIs(result["success"], True, result)
        self.assertEqual(result["data"]["partial_reasons"], [scope])
        self.assertIs(result["data"]["partial"], True)
        self.assertEqual(result["metadata"]["completeness"], "partial")
        self.assertEqual(record["result_status"], "partial")
        with patch.object(search_module.SEARCH, "options_reader", lambda: (lambda: failed)):
            result, _, record, _ = await self.post(arguments)
        self.assertIs(result["success"], True, result)
        self.assertIn("body_source_failed", json.dumps(result["data"]["partial_reasons"]))
        self.assertIn(scope, result["data"]["partial_reasons"])
        self.assertIs(result["data"]["partial"], True)
        self.assertEqual(result["metadata"]["completeness"], "partial")
        self.assertEqual(record["result_status"], "partial")

    async def test_invalid_arguments_are_refused_before_the_lease(self):
        for arguments in ({"query": "synthetic-needle-query", "synthetic_unreviewed": True},
                          {"query": "synthetic-needle-query", "limit": 0}, {}):
            with self.subTest(arguments=sorted(arguments)):
                result, core, record, audit = await self.post(arguments)
                self.assertIs(result["success"], False)
                self.assertEqual(result["error_code"], ErrorCode.VALIDATION_FAILURE.value)
                core.acquire.assert_not_called()
                self.assertEqual(self.parents, [])
                self.assertEqual(record["parameters"]["validation"], "rejected")
                self.assertEqual((record["result_status"], record.get("error_code")),
                                 ("failure", ErrorCode.VALIDATION_FAILURE.value))
                self.assertNotIn("synthetic-needle-query", audit)
                self.assertNotIn("synthetic-needle-query", json.dumps(result))
        self.assertEqual((self.calls, self.reads), ([], []))

    async def test_an_unavailable_lease_refuses_before_the_tool(self):
        result, core, _, _ = await self.post({"query": "kitchen"}, core=self.lease(acquire=Mock(return_value=None)))
        self.assertIs(result["success"], False)
        self.assertEqual(result["error_code"], ErrorCode.PROVIDER_UNAVAILABLE.value)
        self.assertEqual(result["error"], "CoreCapabilityUnavailable")
        self.assertEqual(self.parents, [])
        core.consume.assert_not_called()
        self.assertEqual((self.calls, self.reads), ([], []))

    async def test_the_delegated_alias_is_refused_truthfully(self):
        # HAMCP-408: native ha_search has a native capability and is served;
        # the delegated alias is never published and is refused unreached.
        self.assertTrue(capabilities.capability_for_tool("ha_search"))
        self.assertIn("ha_mcp__ha_search", capabilities.reviewed_delegated_read_names())
        result, core, _, _ = await self.post({"query": "kitchen"}, name="ha_mcp__ha_search")
        self.assertIs(result["success"], False)
        self.assertEqual(result["error_code"], ErrorCode.PROVIDER_UNAVAILABLE.value)
        self.assertEqual(result["error"], "UpstreamNotAdmitted")
        core.acquire.assert_not_called()
        self.assertEqual(self.parents, [])
        self.assertEqual(self.calls, [])


class ContractTests(unittest.TestCase):
    """C1, R1 and the native registration."""

    def test_the_native_schema_differs_only_in_the_search_types_sentence(self):
        upstream = reads_9_2.PUBLIC_SCHEMAS["ha_search"]
        expected = deepcopy(upstream)
        description = expected["properties"]["search_types"]["description"]
        expected["properties"]["search_types"]["description"] = (
            f"{description} {search_module.SEARCH_TYPES_SENTENCE}")
        self.assertEqual(search_module.NATIVE_SCHEMA, expected)
        self.assertNotEqual(search_module.NATIVE_SCHEMA, upstream)
        self.assertEqual(schema_fingerprint(search_module.NATIVE_SCHEMA),
                         search_module.NATIVE_SEARCH_SCHEMA_FINGERPRINT)
        self.assertEqual(search_module.NATIVE_SEARCH_SCHEMA_FINGERPRINT,
                         "47b15a3ef3bbf63bb3485362ea00dfe43c8093b07698a26fb6bf15606286ec4c")
        # The 9.2.0 schema and its fingerprint are unchanged (the policy names
        # them until HAMCP-652's last step).
        self.assertEqual(schema_fingerprint(upstream), reads_9_2.SEARCH_PUBLIC_SCHEMA_FINGERPRINT)
        self.assertEqual(reads_9_2.SEARCH_PUBLIC_SCHEMA_FINGERPRINT,
                         "c6bd01c71eea48b7fbe75c8d86f762b2336ab685e99b3e16acd91bed73e3d5bf")

    def test_the_warning_codes_are_closed_and_one_per_text(self):
        codes = reply_module.WARNING_CODES
        self.assertEqual(tuple(codes), reply_module.WARNINGS)
        self.assertEqual(len(set(codes.values())), len(codes))
        for code in codes.values():
            self.assertRegex(code, r"^[a-z]+(_[a-z]+)*$")
        self.assertEqual(reply_module.warning_codes({"warnings": [reply_module.WARNING_AMBIGUOUS_FLOOR]}),
                         ["ambiguous_floor_match"])
        self.assertEqual(reply_module.warning_codes({}), [])
        with self.assertRaises(KeyError):
            reply_module.warning_codes({"warnings": ["synthetic unlisted text"]})

    def test_the_registered_tool_is_the_native_contract(self):
        tool = search_module.registered_tool()
        self.assertEqual((tool.name, tool.description, tool.parameters),
                         ("ha_search", search_module.DESCRIPTION, search_module.NATIVE_SCHEMA))
        self.assertIsNot(tool.parameters, search_module.NATIVE_SCHEMA)
        annotations = tool.annotations
        self.assertEqual((annotations.readOnlyHint, annotations.destructiveHint, annotations.idempotentHint,
                          annotations.openWorldHint), (True, False, True, False))
        with patch.object(search_module, "NATIVE_SEARCH_SCHEMA_FINGERPRINT", "0" * 64), \
                self.assertRaisesRegex(RuntimeError, "native_search_schema_fingerprint_mismatch"):
            search_module.registered_tool()

    def test_the_routes_bind_the_native_reads_and_no_delegated_route(self):
        self.assertEqual(routes.STATIC_TOOL_CORE_REQUIREMENTS["ha_search"], c.CORE_REQUIREMENTS)
        # HAMCP-501 W6 S1 b+: search reads no configuration body, so it needs
        # no automation configuration authority.
        self.assertEqual(len(c.CORE_REQUIREMENTS), 4)
        self.assertNotIn("core.automation_configuration_read", c.CORE_REQUIREMENTS)
        # HAMCP-897: the internal ha-mcp search route is retired.
        self.assertEqual(routes.INTERNAL_ONLY_DELEGATED_READS, frozenset())
        self.assertIn("ha_search", routes.RETIRED_DELEGATED_READS)
        self.assertIn("ha_search", routes.DEVICE_DEPENDENT_DELEGATED_TOOLS)
        self.assertIsNone(routes.static_tool_target("ha_search", {"query": "kitchen"}))


class ReachabilityTests(unittest.TestCase):
    """The native search never reaches a delegated reader."""

    def test_the_tool_and_engine_never_reach_the_gateway_directly(self):
        paths = [PACKAGE / "tools/search.py", *sorted((PACKAGE / "search").glob("*.py"))]
        for path in paths:
            with self.subTest(path=path.relative_to(PACKAGE).as_posix()):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                modules = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
                modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                            for alias in node.names}
                imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                            for alias in node.names}
                self.assertEqual([module for module in modules if "upstream_read_gateway" in module], [])
                self.assertEqual([name for name in imported
                                  if name in {"upstream_read_gateway", "_SearchPageCapture", "UpstreamReadGateway"}],
                                 [])
                attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
                self.assertNotIn("execute", attributes)
                self.assertNotIn("_SearchPageCapture", attributes)
                names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
                self.assertNotIn("_SearchPageCapture", names)


if __name__ == "__main__":
    unittest.main()
