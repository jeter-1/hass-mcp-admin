"""RC3-PC-1/2: useful admission and paced recovery through production boundaries.

Registry inputs are synthetic variations of the existing Core 2026.9 fixture,
not newly captured household or historical persisted records. Core's reviewed
2026.9.0/2026.9.1 serializer preserves name/name_by_user as string-or-null display
values; the retained source diagnostic demonstrates the original failures.
Only network responses and the supervisor's retry clock are replaced here.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from mcp.server.fastmcp import FastMCP

from tests import test_ha_core_2026_9_integration as core_tests
from tests import test_dependency_build_authority as dependency_tests
from tests.support import ha_mcp_920_receipts
from tests.support import internal_search_page
from tests.support.core_gate import reconcile_through_gate
from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient
from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient
from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime
from ha_mcp_engineering.errors import HomeAssistantUnavailableError
from ha_mcp_engineering.ha_core_readmission import CoreRuntime
from ha_mcp_engineering.ha_core_readmission.runtime import (
    CORE_RECOVERY_RETRY_BASE_SECONDS,
    CORE_RECOVERY_RETRY_CAP_SECONDS,
)
from ha_mcp_engineering.ha_core_readmission.device_registry import MAX_DEVICE_RECORD_BYTES
from ha_mcp_engineering.ha_core_readmission.source import AiohttpCoreSnapshotSource
from ha_mcp_engineering.mcp_sdk_compatibility import McpSdkToolRegistry
from ha_mcp_engineering.tools import (
    ENGINEERING_STATIC_TOOL_NAMES,
    get_registered_server,
    registered_tools,
)
from tests.support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()


DEVICE_CAPABILITIES = {
    "core.direct_device_registry_read",
    "core.delegated_device_effective_area",
    "core.dependency_helper_planning",
}

# ha-mcp 9.2.0 rebuilds reads from its reviewed output-key contract, so each
# delegated read answers with its committed HAMCP-371 receipt (HAMCP-437).
# HAMCP-730 (D10, 2.17): ha_get_state is a retired delegated read, so the
# delegated read that does not depend on devices is ha_get_blueprint, which
# stays listed into 2.18.
NON_DEVICE_TOOL = "ha_get_blueprint"
NON_DEVICE_RECEIPT = "r12-blueprints"
NON_DEVICE_ARGUMENTS = ha_mcp_920_receipts.receipt(NON_DEVICE_RECEIPT)[0]


# HAMCP-652: ha_get_entity is a retired delegated read (native get_entity).
# HAMCP-730: ha_get_device and ha_get_entity_exposure are retired delegated
# reads too (native list_devices and get_entity_exposure), so no delegated
# device read projects the child-door device any more. ha_get_overview is
# retired as well (native get_overview, HAMCP-684), so the internal ha_search
# route is the one delegated device-dependent read left.
DEVICE_READ_CASES = {
    "ha_search": ({"query": "synthetic"}, "r25-search", None),
}


def device_read_result(name):
    """The 9.2.0 receipt result for one delegated device-dependent read."""

    _args, receipt_id, change = DEVICE_READ_CASES[name]
    result = ha_mcp_920_receipts.result(receipt_id)
    if change is None:
        return result
    content = result["structuredContent"]
    change(content)
    return ha_mcp_920_receipts.with_content(result, content)


class _CoreNetwork:
    """Synthetic sessions below the real REST/WS probes and lifecycle watcher."""

    def __init__(self, version="2026.9.1"):
        self.version = version
        self.records = core_tests._fixture(core_tests.DEVICE_FIXTURE)["devices"]
        self.mode = "ok"
        self.sessions = []
        self.sockets = []
        self.monitors = []
        self.blocked = asyncio.Event()
        self.resume = asyncio.Event()

    def session(self, *, timeout, **_kwargs):
        network = self
        is_monitor = timeout.total is None

        class Response(core_tests._RawJsonResponse):
            async def __aenter__(self):
                if network.mode == "http":
                    self.status = 503
                elif network.mode == "connection":
                    raise aiohttp.ClientConnectionError("synthetic connection loss")
                elif network.mode == "timeout":
                    raise asyncio.TimeoutError
                elif network.mode == "blocked":
                    network.blocked.set()
                    await network.resume.wait()
                return self

        class LifecycleSocket:
            def __init__(self):
                self.sent = []
                self.receives = 0
                self.exits = 0
                self.disconnect = asyncio.Event()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                self.exits += 1

            async def send_json(self, value):
                self.sent.append(value)

            async def receive_json(self):
                self.receives += 1
                if self.receives == 1:
                    return {"type": "auth_required"}
                if network.mode == "monitor_auth":
                    return {"type": "auth_invalid"}
                if network.mode == "monitor_timeout":
                    raise asyncio.TimeoutError
                if network.mode == "monitor_blocked":
                    network.blocked.set()
                    await network.resume.wait()
                return {"type": "auth_ok", "ha_version": network.version}

            async def receive(self):
                if network.mode != "monitor_close":
                    await self.disconnect.wait()
                return {"type": "synthetic_connection_closed"}

        class Session:
            def __init__(self):
                self.exits = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                self.exits += 1

            def get(self, url, **_kwargs):
                url = str(url)  # HAMCP-200: the transport passes a verified yarl URL.
                if url.endswith("/config"):
                    return Response(json.dumps({"version": network.version}).encode())
                if url.endswith(("/states", "/services")):
                    return core_tests._RawJsonResponse(b"[]")
                raise AssertionError("unexpected synthetic REST probe")

            def post(self, url, **_kwargs):
                assert str(url).endswith("/config/core/check_config")
                return core_tests._RawJsonResponse(
                    b'{"result":"valid","errors":null,"warnings":null}'
                )

            def ws_connect(self, *_args, **_kwargs):
                if is_monitor:
                    socket = LifecycleSocket()
                    network.monitors.append(socket)
                else:
                    responses = core_tests._complete_probe_websocket(network.version).responses
                    if network.mode == "auth":
                        responses[1] = {"type": "auth_invalid"}
                    for response in responses:
                        if response.get("id") == 6:
                            response["result"] = network.records
                    # Preserve the raw JSON value boundary, including display text.
                    responses = json.loads(json.dumps(responses, allow_nan=False))
                    socket = core_tests._TrackingSequenceWebSocket(responses)
                network.sockets.append(socket)
                return socket

        session = Session()
        self.sessions.append(session)
        return session


class _RetryClock:
    """Advance a requested delay explicitly without real-time sleeps."""

    def __init__(self):
        self.waits = asyncio.Queue()
        self.delays = []

    async def sleep(self, delay):
        self.delays.append(delay)
        ready = asyncio.get_running_loop().create_future()
        self.waits.put_nowait(ready)
        await ready

    async def next_delay(self):
        return await asyncio.wait_for(self.waits.get(), 2)


class PostCoreRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.network = _CoreNetwork()
        self.settings = core_tests.settings()
        self.core = CoreRuntime()
        self.core.configure(self.settings, source=AiohttpCoreSnapshotSource(self.settings))
        self.session_patch = patch(
            "ha_mcp_engineering.ha_core_readmission.source.aiohttp.ClientSession",
            side_effect=self.network.session,
        )
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.supervisor = None
        self.clock = _RetryClock()
        self.notifications = []
        self.core.register_reconciliation_listener(
            lambda: self.notifications.append(self.core.health_snapshot()["current_generation"])
        )

    async def asyncTearDown(self):
        if self.supervisor is not None and not self.supervisor.done():
            self.supervisor.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await self.supervisor
        monitor = self.core._connection_monitor_task
        if monitor is not None:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        for session in self.network.sessions:
            self.assertEqual(session.exits, 1)
        for socket in self.network.sockets:
            count = socket.exits if hasattr(socket, "exits") else socket.exit_calls
            self.assertEqual(count, 1)
        self.assert_settled()
        replace_dynamic_upstream_capabilities((), {})

    def assert_settled(self):
        health = self.core.health_snapshot()
        for field in ("issued_lease_count", "active_commit_count",
                      "capacity_exhaustion_count", "fallback_count"):
            self.assertEqual(health[field], 0, field)

    def assert_authority_round_trip(self, capability="core.basic_rest_read"):
        authority = self.core.acquire((capability,))
        self.assertIsNotNone(authority)
        commits = self.core.consume(authority)
        self.assertIsNotNone(commits)
        self.assertTrue(self.core.revalidate(authority, commits))
        self.assertTrue(self.core.finish(commits))
        self.assertFalse(self.core.finish(commits))
        self.assertFalse(self.core.revalidate(authority, commits))
        self.assertIsNone(self.core.consume(authority))
        self.assert_settled()

    async def until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0)

    def start_supervisor(self):
        self.core.request_reconciliation()
        # Midpoint jitter keeps HAMCP-215 backoff delays exact in assertions.
        self.supervisor = asyncio.create_task(
            self.core.supervise(
                interval_seconds=300, sleep=self.clock.sleep, jitter=lambda: 0.5
            )
        )

    async def settle_recovery(self, limit=6):
        """Release bounded retry/confirmation delays until authority returns."""
        for _ in range(limit):
            await self.until(
                lambda: self.core.initialized or not self.clock.waits.empty()
            )
            if self.core.initialized:
                return
            (await self.clock.next_delay()).set_result(None)
        self.fail("Core authority did not recover within the bounded delays")

    def capture_failure_audit(self):
        events = []
        def sink(event):
            # RLock recursion would conceal an in-lock sink; check ownership.
            self.assertFalse(self.core._lock._is_owned())
            events.append(deepcopy(event))
            return True
        self.core._audit_sink = sink
        return events

    def assert_failed_attempt(self, events, reason, observation_reason):
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["event"], "home_assistant_core_authority_reconciliation_failed")
        self.assertEqual(event["result_status"], "withheld")
        summary = event["analysis_summary"]
        self.assertEqual(summary["reason_code"], reason)
        self.assertEqual(summary["observation_reason_code"], observation_reason)
        self.assertIsNone(summary["generation"])
        self.assertLess(len(json.dumps(event)), 1024)
        self.assertEqual(self.core.health_snapshot()["counters"]["verification_failures"], 1)
        self.assertIsNone(self.core.acquire(("core.basic_rest_read",)))

    async def test_failed_attempt_audit_and_explicit_failure_retry_preserve_backoff(self):
        events = self.capture_failure_audit()
        self.network.mode = "http"
        self.start_supervisor()
        delay = await self.clock.next_delay()
        self.assert_failed_attempt(events, "core_lifecycle_monitor_unavailable",
                                   "core_observation_unavailable")
        self.assertIsNone(events[0]["analysis_summary"]["observed_core_version"])
        before = len(self.network.sessions)
        self.network.mode = "ok"
        for _ in range(20):
            self.core.request_reconciliation()
            await asyncio.sleep(0)
        self.assertEqual(len(events), 1)
        self.assertEqual(len(self.network.sessions), before)
        # HAMCP-215: the first retry uses the bounded backoff base, not 300 s.
        self.assertEqual(self.clock.delays, [CORE_RECOVERY_RETRY_BASE_SECONDS])
        delay.set_result(None)
        # HAMCP-215 H1: the failed boot attempt closed the boot window, so a
        # Core that never initialized passes the restoration gate. The retry is
        # the first background confirmation (no audit while confirming); the
        # next bounded retry confirms and admits.
        self.assertFalse(self.core.initialized)
        await self.settle_recovery()
        self.assertEqual(len(self.clock.delays), 2)
        self.assertEqual(self.core.health_snapshot()["counters"]["recovery_confirmations"], 2)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1]["analysis_summary"]["trigger"], "failure_retry")
        self.assertEqual(events[-1]["result_status"], "success")
        self.assert_authority_round_trip()

    async def test_connection_fence_failure_is_audited_without_publication(self):
        events = self.capture_failure_audit()
        original = self.core._authority_provider
        def change_epoch(version):
            result = original(version)
            self.core.request_reconciliation(connection_changed=True)
            return result
        with patch.object(self.core, "_authority_provider", side_effect=change_epoch):
            await self.core.reconcile_once("periodic")
        self.assert_failed_attempt(events, "core_connection_generation_stale", "observation_complete")
        self.assertEqual(events[0]["analysis_summary"]["phase"], "connection_fence")

    async def test_successful_idempotent_retry_is_explicit_without_generation_churn(self):
        events = self.capture_failure_audit()
        await self.core.reconcile_once("startup")
        generation = self.core.health_snapshot()["current_generation"]
        await self.core.reconcile_once("periodic")
        self.assertEqual(len(events), 1)
        await self.core.reconcile_once("failure_retry")
        self.assertEqual(len(events), 2)
        self.assertEqual(events[-1]["analysis_summary"]["trigger"], "failure_retry")
        self.assertEqual(events[-1]["result_status"], "success")
        self.assertEqual(self.core.health_snapshot()["current_generation"], generation)
        self.assert_authority_round_trip()

    async def test_monitor_fence_failure_is_audited_without_publication(self):
        events = self.capture_failure_audit()
        original = self.core._authority_provider
        def change_monitor(version):
            result = original(version)
            self.core._connection_monitor_epoch = -1
            return result
        with patch.object(self.core, "_authority_provider", side_effect=change_monitor):
            await self.core.reconcile_once("periodic")
        self.assert_failed_attempt(events, "core_lifecycle_monitor_stale", "observation_complete")
        self.assertEqual(events[0]["analysis_summary"]["phase"], "monitor_fence")

    async def test_registry_collection_and_selection_failures_are_audited_once(self):
        from ha_mcp_engineering.ha_core_readmission.observation import stable_observation
        from types import SimpleNamespace
        snapshot = core_tests._core_2026_9_snapshot()
        observation = stable_observation(snapshot, snapshot)
        for selection in (False, True):
            with self.subTest(selection=selection):
                events = self.capture_failure_audit()
                before = self.core._counters["verification_failures"]
                registry = SimpleNamespace(
                    enabled=True, refresh_if_due=AsyncMock(),
                    collection_token=iter(["a", "a" if selection else "b"]).__next__,
                    selection_token=lambda version: "unused", snapshot=lambda: {},
                )
                tokens = iter(["a", "b"])
                registry.selection_token = lambda version: next(tokens)
                with patch.object(self.core, "_release_registry", registry), patch.object(
                    self.core._collector, "collect", AsyncMock(return_value=observation)
                ), patch.object(self.core, "_ensure_connection_monitor", AsyncMock(return_value=(False, True, False))):
                    await self.core.reconcile_once("startup_retry")
                self.assertEqual(len(events), 1)
                expected = "core_registry_changed_during_selection" if selection else "core_registry_changed_during_probe"
                self.assertEqual(events[0]["analysis_summary"]["reason_code"], expected)
                self.assertEqual(events[0]["analysis_summary"]["observed_core_version"], "2026.9.0")
                self.assertEqual(self.core._counters["verification_failures"], before + 1)
                self.assertFalse(self.core.initialized)

    async def test_audit_sink_refusal_exception_and_sanitization_preserve_failure(self):
        sentinel = "https://synthetic.invalid/private?token=SYNTHETIC_SECRET"
        for raises in (False, True):
            with self.subTest(raises=raises):
                events = []
                def sink(event):
                    self.assertFalse(self.core._lock._is_owned())
                    events.append(deepcopy(event))
                    if raises:
                        raise RuntimeError(sentinel)
                    return False
                self.core._audit_sink = sink
                before = self.core._counters["audit_write_failures"]
                with patch.object(self.core._source, "capture_core_snapshot", AsyncMock(side_effect=RuntimeError(sentinel))) as capture:
                    await self.core.reconcile_once(sentinel)
                    self.assertEqual(capture.await_count, 1)
                self.assertEqual(len(events), 1)
                self.assertNotIn(sentinel, json.dumps(events))
                self.assertEqual(events[0]["analysis_summary"]["trigger"], "other")
                self.assertEqual(events[0]["analysis_summary"]["observation_reason_code"], "core_observation_unavailable")
                self.assertEqual(self.core._counters["audit_write_failures"], before + 1)
                self.assertIsNone(self.core.acquire(("core.basic_rest_read",)))

    async def test_unknown_observation_reason_is_not_exported(self):
        from dataclasses import replace
        from ha_mcp_engineering.ha_core_readmission.observation import _failure_observation
        observation = replace(_failure_observation("core_observation_unavailable"),
                              reason_code="synthetic_secret_reason")
        events = self.capture_failure_audit()
        with patch.object(self.core._collector, "collect", AsyncMock(return_value=observation)):
            await self.core.reconcile_once("mutation_verification")
        self.assert_failed_attempt(events, "core_lifecycle_monitor_unavailable", "other")
        self.assertNotIn("synthetic_secret_reason", json.dumps(events))

    async def test_display_values_preserve_authority_on_both_reviewed_versions(self):
        original = deepcopy(self.network.records)
        for version in ("2026.9.0", "2026.9.1"):
            for field in ("name", "name_by_user"):
                for value in (None, "Synthetic display", "", "N" * 129,
                              "界" * 200, "line one\nline two\t\u007f"):
                    with self.subTest(version=version, field=field, value=value):
                        self.network.version = version
                        self.network.records = deepcopy(original)
                        for record in self.network.records:
                            record[field] = value
                        before = deepcopy(self.network.records)
                        health = await reconcile_through_gate(self.core)
                        self.assertEqual(health["compatible_count"], 17)
                        self.assertEqual(self.network.records, before)
                        for capability in DEVICE_CAPABILITIES:
                            self.assert_authority_round_trip(capability)

    async def test_wrong_display_types_still_withhold_only_dependent_capabilities(self):
        original = deepcopy(self.network.records)
        for field in ("name", "name_by_user"):
            for value in (False, 0, 1.5, [], {}):
                with self.subTest(field=field, value=value):
                    self.network.records = deepcopy(original)
                    self.network.records[1][field] = value
                    health = await reconcile_through_gate(self.core)
                    self.assertEqual(health["compatible_count"], 14)
                    missing = {
                        p["capability_id"] for p in health["authority_profiles"]
                        if p["reason_code"] == "capability_evidence_missing"
                    }
                    self.assertEqual(missing, DEVICE_CAPABILITIES)
                    self.assert_authority_round_trip()

    async def test_display_correction_preserves_identity_parent_and_size_refusals(self):
        original = deepcopy(self.network.records)
        for field, value in (("id", ""), ("id", "I" * 129),
                             ("parent_device_id", "missing-parent"),
                             ("created_at", -1), ("modified_at", False),
                             ("name", "N" * MAX_DEVICE_RECORD_BYTES)):
            with self.subTest(field=field):
                self.network.records = deepcopy(original)
                self.network.records[1]["name_by_user"] = ""
                self.network.records[1][field] = value
                health = await reconcile_through_gate(self.core)
                self.assertEqual(health["compatible_count"], 14)
                for capability in DEVICE_CAPABILITIES:
                    self.assertIsNone(self.core.acquire((capability,)))
                self.assert_authority_round_trip()

    async def test_display_text_does_not_admit_unreviewed_core_version(self):
        self.network.version = "2026.9.2"
        for record in self.network.records:
            record["name"] = ""
        await reconcile_through_gate(self.core)
        for capability in DEVICE_CAPABILITIES:
            self.assertIsNone(self.core.acquire((capability,)))

    async def test_real_catalog_withdrawal_and_restoration_keep_exact_descriptors(self):
        await self.core.reconcile_once("startup")
        registry = core_tests.load_reviewed_upstream_release_registry()
        release = registry.by_version["9.2.0"]
        capture = core_tests._capture_for_release(release)
        review = core_tests._fixture(core_tests.ROOT / release.artifact_evidence_resource)
        by_name = {item["name"]: item for item in capture["tools"]}
        transport = core_tests.FakeTransport(
            [by_name[name] for name in review["runtime_catalog"]["runtime_tool_order"]],
            version="9.2.0",
        )
        gateway = core_tests.UpstreamReadGateway()
        # HAMCP-501 W6: an endpoint no sub-call page collides with (W4 D2).
        gateway.configure(internal_search_page.page_settings(self.settings),
                          transport=transport, release_registry=registry,
                          core_runtime=self.core)
        server = FastMCP("synthetic-rc3-postcore-catalog")
        static = registered_tools(get_registered_server())
        McpSdkToolRegistry(server).replace({name: static[name]
                                            for name in ENGINEERING_STATIC_TOOL_NAMES})
        self.assertEqual(len(registered_tools(server)), 116)  # HAMCP-860: + native ha_get_app; HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search; HAMCP-476: +1 automation run counts; HAMCP-290: +1 get_marketplace_inventory; HAMCP-253: +1 inspection read; HAMCP-165 + HAMCP-155: +2 inactive planners; HAMCP-225: +4 trace snapshot tools; HAMCP-228: +1 baseline compare tool; HAMCP-232/145: +2 script trace reads, +2 inactive option planners; HAMCP-106: +1 inactive dashboard metadata planner; HAMCP-071: +1 inactive scene configuration planner; HAMCP-311: +1 control_helper; HAMCP-229: +1 reliability batch read; HAMCP-134: + security metadata; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads (config entries, repairs, dead entities, config flows, persons, to-do items, scene config, calendar events); HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-621: + list_themes
        await gateway.initialize(server)
        baseline = {tool.name: tool.model_dump(mode="json") for tool in await server.list_tools()}
        self.assertEqual(len(baseline), 118)  # HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-547: +1 statistics, +1 state runs; HAMCP-519: +1 helper settings; HAMCP-476: +1 automation run counts; HAMCP-134: +1 security metadata read; HAMCP-253: +1 inspection read; HAMCP-165 + HAMCP-155: +2 inactive planners; HAMCP-225: +4 trace snapshot tools; HAMCP-228: +1 baseline compare tool; HAMCP-232/145: +2 script trace reads, +2 inactive option planners; HAMCP-106: +1 inactive dashboard metadata planner; HAMCP-071: +1 inactive scene configuration planner; HAMCP-311: +1 control_helper; HAMCP-229: +1 reliability batch read; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-652: retired delegated reads (D74); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes; HAMCP-730: - 11 retired delegated reads (D10, 2.17) - ha_eval_template (eval gate) - ha_get_overview (HAMCP-684) - ha_get_integration (HAMCP-685/669)

        self.network.records[0]["name"] = False
        await reconcile_through_gate(self.core)
        await gateway.initialize(server)
        self.assertEqual(len(registered_tools(server)), 118)  # HAMCP-690: - run_held_read_canary; HAMCP-644: + create_config_entry_reload_plan; HAMCP-501 W6: + native ha_search (static, stays registered); HAMCP-476: +1; HAMCP-134: +1; HAMCP-253: +1; HAMCP-165 + HAMCP-155: +2 static; HAMCP-225: +4; HAMCP-228: +1 baseline compare tool; HAMCP-232/145: +4; HAMCP-106: +1; HAMCP-071: +1; HAMCP-311: +1; HAMCP-229: +1; HAMCP-297: + device configuration; HAMCP-231: + thread/matter topology; HAMCP-519: + helper settings; HAMCP-547: + statistics, state runs; HAMCP-445 + HAMCP-591: + scenes, labels, categories, groups, helpers, dashboard resources, assistant exposure; HAMCP-591: + zone list, to-do list list, system health, overview; HAMCP-592 PR-5: + script config; HAMCP-600: + list_assistant_exposure; HAMCP-645: + 8 native reads; HAMCP-640: + ha_get_skill_guide (native skill library); HAMCP-642: + native ha_config_get_yaml (its delegated route stays aliased until HAMCP-652); HAMCP-652 ruling A: ha_config_get_script stayed delegated in 2.16 (HAMCP-730 retired it in 2.17); HAMCP-621: + list_themes; HAMCP-730: - 11 retired delegated reads (D10, 2.17) - ha_eval_template (eval gate) - ha_get_overview (HAMCP-684) - ha_get_integration (HAMCP-685/669), so no published read is withdrawn (only the internal ha_search route)
        # HAMCP-290: ha_get_hacs_info stays retired; the 9.2.0 policy marks it
        # unsupported, so it is never exposed and only the device-dependent
        # reads are Core-withheld (87 + 28 - 6 = 109; HAMCP-297, HAMCP-231, HAMCP-476).
        # HAMCP-501 W6: the delegated ha_search is internal-only, so its
        # withdrawal removes only the sub-call route; the native ha_search
        # (98 static + 22 = 120; HAMCP-519, HAMCP-547 x2, HAMCP-445, HAMCP-591 x6) stays registered and the route returns on
        # restoration.
        self.assertIn("ha_search", registered_tools(server))
        self.assertNotIn("ha_search", gateway._internal)
        # HAMCP-652: matched retired reads are recorded as withheld with their
        # own disposition; only the device-dependent reads are Core-withheld.
        self.assertEqual({x["tool"] for x in gateway.health_snapshot()["core_withheld_tools"]
                          if x.get("disposition") != "retired_delegated_read"},
                         set(core_tests.DEVICE_DEPENDENT_DELEGATED_TOOLS) - set(core_tests.RETIRED_DELEGATED_READS))
        self.assertNotIn("ha_get_hacs_info", registered_tools(server))
        transport.result = ha_mcp_920_receipts.result(NON_DEVICE_RECEIPT)
        result = json.loads(await registered_tools(server)[NON_DEVICE_TOOL].run(
            dict(NON_DEVICE_ARGUMENTS)))
        self.assertTrue(result["success"], result)

        self.network.records[0]["name"] = ""
        self.network.records[1]["name_by_user"] = "N" * 129
        await reconcile_through_gate(self.core)
        await gateway.initialize(server)
        restored = {tool.name: tool.model_dump(mode="json") for tool in await server.list_tools()}
        self.assertEqual(restored, baseline)
        self.assertNotIn("ha_get_operation_status", restored)
        self.assertIn("ha_search", gateway._internal)
        for name, (args, _receipt, _change) in DEVICE_READ_CASES.items():
            transport.result = device_read_result(name)
            if internal_search_page.is_internal_only(name):
                # HAMCP-501 W6 (G1): the restored sub-call route, never a
                # published read.
                result = await internal_search_page.execute_page(gateway, name)
            else:
                result = json.loads(await registered_tools(server)[name].run(dict(args)))
            self.assertTrue(result["success"], result)
            self.assertEqual(transport.calls[-1][0], name)
        self.assertEqual(gateway.health_snapshot()["fallback_count"], 0)
        self.assert_authority_round_trip("core.dependency_helper_planning")

    async def test_fast_failures_are_paced_and_recover_with_fresh_monitor(self):
        for mode in ("http", "connection", "timeout", "auth", "monitor_auth",
                     "monitor_timeout", "monitor_close"):
            with self.subTest(mode=mode):
                try:
                    self.network.mode = mode
                    self.clock = _RetryClock()
                    self.start_supervisor()
                    first = await self.clock.next_delay()
                    before = self.core.health_snapshot()["counters"]["verification_attempts"]
                    notifications = len(self.notifications)
                    for _ in range(20):
                        self.core.request_reconciliation(connection_changed=True)
                        await asyncio.sleep(0)
                    self.assertEqual(self.core.health_snapshot()["counters"]["verification_attempts"], before)
                    self.assertEqual(len(self.notifications), notifications)
                    self.assertIsNone(self.core.acquire(("core.basic_rest_read",)))
                    self.assert_settled()
                    first.set_result(None)
                    second = await self.clock.next_delay()
                    self.assertEqual(self.core.health_snapshot()["counters"]["verification_attempts"], before + 1)
                    first_delay, second_delay = self.clock.delays[-2:]
                    # HAMCP-215: bounded exponential backoff, never the fixed 300 s.
                    self.assertEqual(
                        second_delay,
                        min(CORE_RECOVERY_RETRY_CAP_SECONDS, 2 * first_delay),
                    )
                    self.assertLessEqual(second_delay, CORE_RECOVERY_RETRY_CAP_SECONDS)
                    self.network.mode = "ok"
                    old_monitors = len(self.network.monitors)
                    second.set_result(None)
                    await self.settle_recovery()
                    self.assertEqual(self.core.current_observation.version, "2026.9.1")
                    self.assertGreater(len(self.network.monitors), old_monitors)
                    self.assertEqual(self.network.monitors[-1].sent[0]["type"], "auth")
                    self.assertEqual(self.core.health_snapshot()["compatible_count"], 17)
                    self.assert_authority_round_trip()
                finally:
                    if self.supervisor is not None:
                        self.supervisor.cancel()
                        await asyncio.gather(self.supervisor, return_exceptions=True)

    async def test_retirement_notifies_once_and_dependency_evidence_recovers(self):
        await self.core.reconcile_once("startup")
        dep_network = dependency_tests._Network()
        dep_network.payloads["/config"] = {"version": "2026.9.1"}
        dependency = DependencyAnalysisRuntime()
        dependency.configure(HomeAssistantRestClient(self.settings),
                             HomeAssistantWebSocketClient(self.settings),
                             core_runtime=self.core)
        self.addAsyncCleanup(dependency.shutdown)
        index = dependency.require().index

        async def dependency_read():
            with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                       side_effect=dep_network.session):
                return await index.get()

        original, _, _ = await dependency_read()
        self.assertTrue(index.active_identity()["current"])
        active = self.core.acquire(("core.basic_rest_read",))
        commits = self.core.consume(active)
        unused = self.core.acquire(("core.basic_rest_read",))
        self.assertIsNotNone(commits)
        self.assertIsNotNone(unused)
        notifications = len(self.notifications)
        self.network.mode = "http"
        self.start_supervisor()
        first = await self.clock.next_delay()
        self.assertEqual(len(self.notifications), notifications + 1)
        self.assertTrue(index.invalidated)
        epoch = index._source_epoch
        self.assertFalse(self.core.revalidate(active, commits))
        self.assertIsNone(self.core.consume(unused))
        self.assertTrue(self.core.finish(commits))
        self.assertFalse(self.core.finish(commits))
        self.assert_settled()
        calls = len(dep_network.calls)
        with self.assertRaises(HomeAssistantUnavailableError):
            await dependency_read()
        self.assertEqual(len(dep_network.calls), calls)
        self.assertFalse(index.active_identity()["current"])
        first.set_result(None)
        second = await self.clock.next_delay()
        self.assertEqual(index._source_epoch, epoch)
        self.assertEqual(len(self.notifications), notifications + 1)
        self.network.mode = "ok"
        second.set_result(None)
        # HAMCP-215 hysteresis: one more spaced confirmation precedes restore.
        await self.settle_recovery()
        replacement, _, _ = await dependency_read()
        self.assertGreater(replacement.generation, original.generation)
        self.assertGreaterEqual(replacement.source_epoch, index._invalidation_epoch)
        self.assertTrue(index.active_identity()["current"])

        # Ordinary soft refresh still returns before its retained build finishes.
        index.snapshot.built_at_monotonic -= 601
        dep_network.hold("/states")
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                   side_effect=dep_network.session):
            stale, _, _ = await index.get()
            await asyncio.wait_for(dep_network.entered["/states"].wait(), 2)
            self.assertFalse(index._build_task.done())
            dep_network.gates["/states"].set()
            fresh = await asyncio.wait_for(asyncio.shield(index._build_task), 2)
        self.assertGreater(fresh.generation, stale.generation)
        self.assertTrue(index.active_identity()["current"])
        self.assertEqual(index.soft_ttl_seconds, 600)
        self.assertEqual(index.hard_ttl_seconds, 3600)
        for telemetry in dep_network.telemetry:
            self.assertFalse(telemetry.authorize_core_dispatch())
        self.assert_authority_round_trip()

    async def test_cancellation_during_retry_delay_stops_future_attempts(self):
        self.network.mode = "http"
        self.start_supervisor()
        delay = await self.clock.next_delay()
        before = len(self.network.sessions)
        self.supervisor.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.supervisor
        self.assertTrue(delay.cancelled())
        self.core.request_reconciliation(connection_changed=True)
        await asyncio.sleep(0)
        self.assertEqual(len(self.network.sessions), before)
        self.assertIsNone(self.core.acquire(("core.basic_rest_read",)))

    async def test_cancellation_during_probe_or_monitor_attachment_closes_sessions(self):
        for mode in ("blocked", "monitor_blocked"):
            with self.subTest(mode=mode):
                self.network.mode = mode
                self.network.blocked.clear()
                self.start_supervisor()
                if self.core._boot_exception_spent:
                    # HAMCP-215 H1: a supervisor restarted after the first
                    # (cancelled) attempt spent the boot exception starts on
                    # recovery pacing; release that one bounded delay.
                    self.assertEqual(mode, "monitor_blocked")
                    (await self.clock.next_delay()).set_result(None)
                await asyncio.wait_for(self.network.blocked.wait(), 2)
                self.supervisor.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await self.supervisor
                self.assertIsNone(self.core.acquire(("core.basic_rest_read",)))
                self.assert_settled()


if __name__ == "__main__":
    unittest.main()
