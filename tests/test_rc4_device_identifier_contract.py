"""RC4-DR-1: integration identifier text is not a registry ID.

The 4/149 string lengths and pair shape come from the sanitized 2026-09-09
probe (receipt SHA256 f061c2343a66438135eeae33ee119480202e37ef061f0dd66f1a00c2abc9a086).
All values and surrounding records here are synthetic, using the existing
Core 2026.9 fixture; this is not a captured household registry.
Core authority: home-assistant/core@fc034572d0216a04ed40a07154394908a594dfed,
homeassistant/helpers/device_registry.py (string pairs and identifier collision
checks), and components/config/device_registry.py (complete list serialization).
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from tests import test_ha_core_2026_9_integration as core_tests
from tests import test_rc3_postcore_regressions as postcore
from tests import test_dependency_build_authority as dependency_tests
from tests.support import ha_mcp_920_receipts
from tests.support import internal_search_page
from tests.support.core_gate import reconcile_through_gate
from ha_mcp_engineering.ha_core_readmission.device_registry import (
    MAX_DEVICE_ID_CHARS, MAX_DEVICE_RECORD_BYTES, MAX_DEVICE_RECORDS,
    assess_device_registry,
)
from ha_mcp_engineering.ha_core_readmission.models import canonical_json
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime
from ha_mcp_engineering.errors import HomeAssistantUnavailableError
from ha_mcp_engineering.routing import AuthenticatedMcpGateway
from ha_mcp_engineering.tools import compatibility
from tests.support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()


def registry():
    return core_tests._fixture(core_tests.DEVICE_FIXTURE)["devices"]


class IdentifierContractTests(unittest.TestCase):
    def test_observed_identifier_shape_is_accepted_without_modification(self):
        records = registry()
        records[0]["identifiers"] = [["test", "I" * 149]]
        original = deepcopy(records)
        result = assess_device_registry(records)
        self.assertTrue(result.complete, result.reason_code)
        self.assertEqual(result.record_count, len(records))
        self.assertEqual(result.child_count, 2)
        self.assertEqual(records, original)

    def test_valid_identifier_text_and_sequence_controls(self):
        for text in ("", "I" * 128, "I" * 129, "I" * 149, "I" * 10_000,
                     "界" * 149, " one\nline\t\x00\x7f "):
            for record in (0, 1):
                for part in (0, 1):
                    with self.subTest(length=len(text), record=record, part=part):
                        values = registry()
                        values[record]["identifiers"][0][part] = text
                        before = deepcopy(values)
                        result = assess_device_registry(values)
                        self.assertTrue(result.complete, result.reason_code)
                        self.assertEqual(result.record_count, len(values))
                        self.assertEqual(values, before)
        values = registry()
        values[0]["identifiers"] = (("test", "I" * 149),)
        self.assertTrue(assess_device_registry(values).complete)

    def test_invalid_pair_types_and_arity_are_refused(self):
        bad = (None, False, 12, "pair", b"pair", {}, [None], [False], [1],
               ["ab"], [[]], [["one"]], [["a", "b", "c"]], [[{}, "x"]],
               [[[], "x"]], [[None, "x"]], [[False, "x"]], [["x", 1]],
               [["x", b"bytes"]])
        for value in bad:
            with self.subTest(value=value):
                values = registry()
                values[0]["identifiers"] = value
                self.assertFalse(assess_device_registry(values).complete)

    def test_identifier_collection_bound_is_unchanged(self):
        for count, complete in ((0, True), (256, True), (257, False)):
            values = registry()
            values[0]["identifiers"] = [["test", str(i)] for i in range(count)]
            self.assertEqual(assess_device_registry(values).complete, complete)

    def test_registry_id_and_reference_bounds_remain_128(self):
        self.assertEqual(MAX_DEVICE_ID_CHARS, 128)
        for field in ("id", "config_entry_id", "config_subentry_id", "area_id",
                      "disabled_by", "primary_config_entry"):
            for value in ("", "X" * 129, "with\ncontrol", 1, False):
                with self.subTest(field=field, value=value):
                    values = registry()
                    values[0]["identifiers"] = [["test", "I" * 149]]
                    values[0][field] = value
                    self.assertFalse(assess_device_registry(values).complete)
        values = registry()
        values[0]["id"] = "R" * 128
        for child in values[1:]:
            child["parent_device_id"] = values[0]["id"]
        self.assertTrue(assess_device_registry(values).complete)
        values[1]["parent_device_id"] = "R" * 129
        self.assertEqual(assess_device_registry(values).reason_code,
                         "child_parent_identity_malformed")

    def test_connections_keep_their_original_validation(self):
        for value, complete in (([], True), ([["mac", "C" * 128]], True),
                                ([["mac", "C" * 129]], False),
                                ([["", "value"]], False),
                                ([["mac", "line\nvalue"]], False),
                                ([["mac", 12]], False), ([["mac"]], False),
                                ([["mac", "value"]] * 257, False)):
            with self.subTest(complete=complete):
                values = registry()
                values[0]["identifiers"] = [["test", "I" * 149]]
                values[0]["connections"] = value
                self.assertEqual(assess_device_registry(values).complete, complete)

    def test_whole_registry_duplicate_and_parent_checks_remain(self):
        for case, reason in (("duplicate", "device_identity_duplicate"),
                             ("missing", "child_parent_missing"),
                             ("self", "device_parent_cycle"),
                             ("cycle", "device_parent_cycle"),
                             ("chain", "child_parent_not_regular")):
            with self.subTest(case=case):
                values = registry()
                values[0]["identifiers"] = [["test", "I" * 149]]
                if case == "duplicate":
                    values[2]["id"] = values[1]["id"]
                elif case == "missing":
                    values[2]["parent_device_id"] = "synthetic-missing"
                elif case == "self":
                    values[2]["parent_device_id"] = values[2]["id"]
                elif case == "cycle":
                    values[1]["parent_device_id"] = values[2]["id"]
                    values[2]["parent_device_id"] = values[1]["id"]
                else:
                    values[2]["parent_device_id"] = values[1]["id"]
                result = assess_device_registry(values)
                self.assertFalse(result.complete)
                self.assertEqual(result.reason_code, reason)

    def test_later_malformed_record_is_not_omitted(self):
        values = registry()
        values[0]["identifiers"] = [["test", "I" * 149]]
        values[2]["identifiers"] = [["test", False]]
        result = assess_device_registry(values)
        self.assertFalse(result.complete)
        self.assertEqual(result.reason_code, "device_record_malformed")
        self.assertEqual(result.record_count, 2)

    def test_record_count_bound_still_precedes_field_validation(self):
        self.assertEqual(MAX_DEVICE_RECORDS, 4096)
        self.assertEqual(assess_device_registry([{}] * 4096).reason_code,
                         "device_identity_malformed")
        self.assertEqual(assess_device_registry([{}] * 4097).reason_code,
                         "device_registry_oversized_or_invalid")

    def test_exact_byte_limit_bounds_identifier_text_without_a_second_cap(self):
        self.assertEqual(MAX_DEVICE_RECORD_BYTES, 1_000_000)
        values = registry()
        values[0]["identifiers"] = [["test", ""]]
        space = MAX_DEVICE_RECORD_BYTES - len(canonical_json(
            values, maximum=MAX_DEVICE_RECORD_BYTES))
        values[0]["identifiers"][0][1] = "I" * space
        self.assertEqual(len(canonical_json(values, maximum=MAX_DEVICE_RECORD_BYTES)),
                         MAX_DEVICE_RECORD_BYTES)
        before = deepcopy(values)
        self.assertTrue(assess_device_registry(values).complete)
        self.assertEqual(values, before)
        values[0]["identifiers"][0][1] += "I"
        self.assertEqual(assess_device_registry(values).reason_code,
                         "device_registry_oversized_or_invalid")


class IdentifierAuthorityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await postcore.PostCoreRegressions.asyncSetUp(self)
        self.network.records[0]["identifiers"] = [["test", "I" * 149]]

    async def asyncTearDown(self):
        await postcore.PostCoreRegressions.asyncTearDown(self)

    assert_settled = postcore.PostCoreRegressions.assert_settled
    assert_authority_round_trip = postcore.PostCoreRegressions.assert_authority_round_trip

    async def test_complete_probes_admit_all_three_profiles_on_reviewed_core(self):
        for version in ("2026.9.0", "2026.9.1"):
            with self.subTest(version=version):
                self.network.version = version
                before = deepcopy(self.network.records)
                health = await reconcile_through_gate(self.core)
                self.assertEqual(health["compatible_count"], 17)
                self.assertEqual(self.network.records, before)
                for capability in postcore.DEVICE_CAPABILITIES:
                    self.assert_authority_round_trip(capability)
                self.assert_authority_round_trip()

    async def test_invalid_evidence_withholds_only_device_profiles(self):
        for field, value in (("identifiers", [["test", False]]),
                             ("connections", [["mac", "C" * 129]]),
                             ("id", "D" * 129)):
            with self.subTest(field=field):
                self.network.records = registry()
                self.network.records[0]["identifiers"] = [["test", "I" * 149]]
                self.network.records[0][field] = value
                health = await reconcile_through_gate(self.core)
                self.assertEqual(health["compatible_count"], 14)
                missing = {p["capability_id"] for p in health["authority_profiles"]
                           if p["reason_code"] == "capability_evidence_missing"}
                self.assertEqual(missing, postcore.DEVICE_CAPABILITIES)
                for capability in missing:
                    self.assertIsNone(self.core.acquire((capability,)))
                self.assert_authority_round_trip()

    async def test_useful_delegated_reads_and_exact_catalog_recover(self):
        await reconcile_through_gate(self.core)
        reviewed = core_tests.load_reviewed_upstream_release_registry()
        release = reviewed.by_version["9.2.0"]
        capture = core_tests._capture_for_release(release)
        review = core_tests._fixture(core_tests.ROOT / release.artifact_evidence_resource)
        by_name = {item["name"]: item for item in capture["tools"]}
        transport = core_tests.FakeTransport(
            [by_name[name] for name in review["runtime_catalog"]["runtime_tool_order"]],
            version="9.2.0")
        gateway = core_tests.UpstreamReadGateway()
        # HAMCP-501 W6: an endpoint no sub-call page collides with (W4 D2).
        gateway.configure(internal_search_page.page_settings(self.settings),
                          transport=transport, release_registry=reviewed,
                          core_runtime=self.core)
        server = postcore.FastMCP("synthetic-rc4-identifiers")
        static = postcore.registered_tools(postcore.get_registered_server())
        postcore.McpSdkToolRegistry(server).replace(
            {name: static[name] for name in postcore.ENGINEERING_STATIC_TOOL_NAMES})
        await gateway.initialize(server)
        baseline = {tool.name: tool.model_dump(mode="json")
                    for tool in await server.list_tools()}
        self.assertEqual(len(baseline), 118)  # HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-134: +1 security metadata read; HAMCP-253: +1 inspect_governance_record; HAMCP-165 + HAMCP-155: +2 inactive planners; HAMCP-225: +4 trace snapshot tools; HAMCP-228: +1 baseline compare tool; HAMCP-232/145: +2 script trace reads, +2 inactive option planners; HAMCP-106: +1 inactive dashboard metadata planner; HAMCP-071: +1 inactive scene configuration planner; HAMCP-311: +1 control_helper; HAMCP-229: +1 reliability batch read; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: +1 automation run counts; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-652: retired delegated reads (D74); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes; HAMCP-730: - 11 retired delegated reads (D10, 2.17) - ha_eval_template (eval gate) - ha_get_overview (HAMCP-684) - ha_get_integration (HAMCP-685/669)
        self.assertNotIn("ha_get_operation_status", baseline)
        # 9.2.0 reads answer with their committed HAMCP-371 receipts; the
        # device and entity receipts carry the child-door projection.
        cases = postcore.DEVICE_READ_CASES
        with patch.object(self.core, "finish", wraps=self.core.finish) as finish:
            for name, (args, _receipt, _change) in cases.items():
                transport.result = postcore.device_read_result(name)
                if internal_search_page.is_internal_only(name):
                    # HAMCP-501 W6 (G1): the delegated ha_search is a
                    # sub-call route only; it still takes its own Core
                    # lease (G2), so finish() counts it.
                    result = await internal_search_page.execute_page(gateway, name)
                else:
                    result = json.loads(
                        await postcore.registered_tools(server)[name].run(dict(args)))
                self.assertTrue(result["success"], result)
                self.assertEqual(transport.calls[-1][0], name)
                self.assert_settled()
            self.assertEqual(finish.call_count, len(cases))
        calls = len(transport.calls)
        self.network.records[2]["identifiers"] = [["test", 1]]
        await reconcile_through_gate(self.core)
        await gateway.initialize(server)
        self.assertEqual(len(postcore.registered_tools(server)), 118)  # HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search (static, stays registered; the internal route is withheld); HAMCP-134: +1; HAMCP-253: +1; HAMCP-165 + HAMCP-155: +2 static; HAMCP-225: +4; HAMCP-228: +1 baseline compare tool; HAMCP-232/145: +4; HAMCP-106: +1; HAMCP-071: +1; HAMCP-311: +1; HAMCP-229: +1; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-476: +1; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes; HAMCP-730: - 11 retired delegated reads (D10, 2.17) - ha_eval_template (eval gate) - ha_get_overview (HAMCP-684) - ha_get_integration (HAMCP-685/669), so no published read is withdrawn (only the internal ha_search route)
        self.assertEqual(len(transport.calls), calls)
        transport.result = ha_mcp_920_receipts.result(postcore.NON_DEVICE_RECEIPT)
        result = json.loads(await postcore.registered_tools(server)[postcore.NON_DEVICE_TOOL].run(
            dict(postcore.NON_DEVICE_ARGUMENTS)))
        self.assertTrue(result["success"], result)
        self.network.records[2]["identifiers"] = [["test", "I" * 149]]
        await reconcile_through_gate(self.core)
        await gateway.initialize(server)
        self.assertEqual({tool.name: tool.model_dump(mode="json")
                          for tool in await server.list_tools()}, baseline)
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)

    async def test_native_device_read_retains_dispatch_authority(self):
        await reconcile_through_gate(self.core)
        network = dependency_tests._Network()
        network.payloads["config/device_registry/list"] = self.network.records
        client = HomeAssistantWebSocketClient(self.settings)

        async def app(_scope, receive, send):
            await receive()
            value = await compatibility.list_devices(limit=3)
            body = json.dumps({"jsonrpc": "2.0", "id": "core-route-test",
                               "result": {"content": [{"type": "text", "text": value}],
                                          "isError": False}}).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        gateway = AuthenticatedMcpGateway(app, self.settings,
            AuditLogger("unused", self.settings.access_secret, enabled=False),
            core_runtime=self.core)
        with patch.object(compatibility, "WEBSOCKET_CLIENT", client), patch(
                "ha_mcp_engineering.clients.websocket.aiohttp.ClientSession",
                side_effect=network.session), patch.object(
                self.core, "finish", wraps=self.core.finish) as finish:
            body = await core_tests.Core20269StaticRouteTests._call(gateway, "list_devices")
            value = json.loads(json.loads(body)["result"]["content"][0]["text"])
            self.assertIn("parent-garage", json.dumps(value))
            self.assertEqual(network.calls, ["config/device_registry/list"])
            self.assertEqual(finish.call_count, 1)
        for context in network.telemetry:
            self.assertFalse(context.authorize_core_dispatch())
        self.assert_settled()

    async def test_dependency_prewarm_and_refresh_use_owned_authority(self):
        await reconcile_through_gate(self.core)
        network = dependency_tests._Network()
        network.payloads["/config"] = {"version": "2026.9.1"}
        runtime = DependencyAnalysisRuntime()
        runtime.configure(HomeAssistantRestClient(self.settings),
                          HomeAssistantWebSocketClient(self.settings), core_runtime=self.core)
        self.addAsyncCleanup(runtime.shutdown)
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                   side_effect=network.session), patch.object(
                   self.core, "finish", wraps=self.core.finish) as finish, patch.object(
                   self.core, "revalidate", wraps=self.core.revalidate) as revalidate:
            task = runtime.start_prewarm(startup_delay_seconds=0)
            self.assertTrue(await asyncio.wait_for(task, 3))
            index = runtime.require().index
            self.assertEqual(runtime.health()["prewarm_state"], "complete")
            first, _, _ = await index.get()
            second, _, _ = await index.get(refresh=True)
            self.assertGreater(second.generation, first.generation)
            self.assertTrue(index.active_identity()["current"])
            # Prewarm connectivity, the initial shared build, and the forced
            # refresh each own a distinct scope; every consumed lease finishes once.
            finished = [tuple(commit.lease for commit in call.args[0])
                        for call in finish.call_args_list]
            self.assertEqual(len(finished), 3)
            for leases in finished:
                self.assertEqual(finished.count(leases), 1)
            self.assertGreaterEqual(revalidate.call_count, len(network.calls))
            self.assertTrue(all(t.tool_name == "dependency_index_build" for t in network.telemetry))
            for context in network.telemetry:
                self.assertFalse(context.authorize_core_dispatch())
        self.assert_settled()
        self.network.records[2]["identifiers"] = [["test", False]]
        await reconcile_through_gate(self.core)
        calls = len(network.calls)
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                   side_effect=network.session):
            with self.assertRaises(HomeAssistantUnavailableError):
                await runtime.require().index.get()
        self.assertEqual(len(network.calls), calls)
        self.assert_authority_round_trip()

    async def test_identifier_correction_does_not_admit_unreviewed_core(self):
        self.network.version = "2026.9.2"
        await reconcile_through_gate(self.core)
        for capability in postcore.DEVICE_CAPABILITIES:
            self.assertIsNone(self.core.acquire((capability,)))
