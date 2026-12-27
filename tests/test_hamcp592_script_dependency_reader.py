"""HAMCP-592 PR-5 (2.14.0 B5, Q-I): the dependency analysis reads stored scripts natively.

B5 moves the dependency analysis's stored script read from the delegated
``ha_config_get_script`` to the native ``get_script_config`` read. Josh's Q-I
approval: ``read_stored`` accepts provider ``direct_ha_api`` instead of
``upstream_read_gateway``; the two stored labels become ``stored_native`` and
``direct_ha_api``; the identity, completeness, fallback and success checks are
unchanged. This module pins each guard by class:

- the reader: the stored body only, under ``get_script_config``'s storage-key
  resolution; nothing stored is ``resource_not_found``, never a loaded read;
- authority: each read is a child request that inherits the dependency
  build's authorizer and also holds ``get_script_config``'s own Core lease;
  authority lost before or after the read serves nothing, and a 404 under
  lost authority is not ``resource_not_found``;
- ``current``: bound to the route policy and the Core generation the reader
  was built under;
- the audit: one value-free event per read;
- ``read_stored``: the native provider is accepted, the delegated one refused,
  and the identity check still binds;
- the application wires the native reader with the shared audit sink.

Synthetic values only.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.dependency import script_sources  # noqa: E402
from ha_mcp_engineering.search import config_files  # noqa: E402
from ha_mcp_engineering import secret_paths as _hamcp288_secret_paths  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError, HomeAssistantUnavailableError  # noqa: E402
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, current_telemetry, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility, script_config  # noqa: E402

KEY = "dependency_fixture"
ENTITY_ID = "script.dependency_fixture"
STORED = f"/config/script/config/{KEY}"
BODY = {"alias": "Synthetic Dependency Script", "mode": "single",
        "sequence": [{"action": "light.turn_on", "target": {"entity_id": "light.synthetic_lamp"}}]}
OWN = ("core.basic_rest_read", "core.basic_websocket_read")
MARKER = "hamcp592-dependency-reader-value-must-not-enter-audit"


def entries(entity_id=ENTITY_ID, unique_id=KEY, platform="script"):
    return {entity_id: {"entity_id": entity_id, "unique_id": unique_id, "platform": platform,
                        "categories": {}, "aliases": [], "labels": [], "options": {}}}


def status(code, category="script_config"):
    return HomeAssistantApiError(details={"status": code, "method": "GET", "endpoint_category": category,
                                          "provider_response_received": True})


class Core:
    """Core readmission faked: one route status, per-capability admission, and a lease log."""

    def __init__(self, *, available=True, generation=7, refuse=(), consume=True, revalidate=None):
        self.available, self.generation, self.refuse = available, generation, set(refuse)
        self.consume_ok, self.revalidations, self.calls = consume, revalidate, []

    def route_status(self, capabilities, **kwargs):
        self.calls.append(("route_status", tuple(capabilities)))
        return {"available": self.available, "generation": self.generation}

    def acquire(self, capabilities, **kwargs):
        self.calls.append(("acquire", tuple(capabilities)))
        return None if tuple(capabilities) in self.refuse else f"authority-{len(self.calls)}"

    def consume(self, authority):
        self.calls.append(("consume", authority))
        return f"commits-{authority}" if self.consume_ok else None

    def revalidate(self, authority, commits):
        if self.revalidations is None:
            return True
        return self.revalidations(authority) if callable(self.revalidations) else False

    def release(self, authority):
        self.calls.append(("release", authority))

    def finish(self, commits):
        self.calls.append(("finish", commits))

    def leases(self, capabilities=OWN):
        """The acquire, then finish or release, of each lease on ``capabilities``."""
        owned, log = set(), []
        for call in self.calls:
            if call[0] == "acquire" and call[1] == capabilities:
                owned.add(f"authority-{self.calls.index(call) + 1}")
                log.append("acquire")
            elif call[0] in ("release", "consume") and call[1] in owned:
                log.append(call[0])
            elif call[0] == "finish" and call[1].removeprefix("commits-") in owned:
                log.append("finish")
        return log


class Audit:
    def __init__(self):
        self.records = []

    def write(self, record):
        self.records.append(deepcopy(record))


class Harness:
    """A reader built and read with Core faked, under a parent request."""

    def __init__(self, *, rest=None, frames=None, core=None, parent=True, authorizer=None):
        self.rest_map = {STORED: BODY} if rest is None else rest
        self.frames = {"config/entity_registry/get_entries": entries()} if frames is None else frames
        self.core = core or Core()
        self.parent, self.authorizer = parent, authorizer or (lambda: True)
        self.audit = Audit()
        self.children = []

        async def read(method, path, *args, **kwargs):
            self.children.append(current_telemetry())
            if str(path) not in self.rest_map:
                raise AssertionError(f"unexpected REST read {path}")
            value = self.rest_map[str(path)]
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                return await value()
            return deepcopy(value)

        async def command(payload, *args, **kwargs):
            if payload["type"] not in self.frames:
                raise AssertionError(f"unexpected WebSocket read {payload}")
            value = self.frames[payload["type"]]
            if isinstance(value, BaseException):
                raise value
            return deepcopy(value)

        self.rest, self.ws = AsyncMock(side_effect=read), AsyncMock(side_effect=command)

    def patches(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch.object(compatibility, "rest", new=self.rest))
        stack.enter_context(patch.object(compatibility, "ws_command", new=self.ws))
        stack.enter_context(patch.object(compatibility, "CORE_READMISSION", new=self.core))
        return stack

    def reader(self):
        with self.patches():
            return script_config.script_dependency_reader(audit=self.audit)

    async def read(self, entity_id=ENTITY_ID, reader=None):
        with self.patches():
            reader = reader or script_config.script_dependency_reader(audit=self.audit)
            if not self.parent:
                return await reader.read(entity_id)
            parent, token = begin_request("synthetic-hamcp592-dependency-parent")
            if self.parent != "no_authorizer":
                parent.core_dispatch_authorizer = self.authorizer
            try:
                result = await reader.read(entity_id)
                self.after = current_telemetry()
                self.parent_telemetry = parent
                return result
            finally:
                end_request(token)

    def paths(self):
        return [str(call.args[1]) for call in self.rest.await_args_list]

    def types(self):
        return [call.args[0]["type"] for call in self.ws.await_args_list]


def category(result):
    return result.get("details", {}).get("failure_category")


class StoredReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_stored_body_in_the_shape_read_stored_checks(self):
        harness = Harness()
        result = await harness.read()
        self.assertEqual(result, {
            "success": True,
            "metadata": {"provider": "direct_ha_api", "completeness": "complete", "fallback_occurred": False},
            "data": {"success": True, "script_id": KEY, "config": BODY},
        })
        self.assertEqual(harness.paths(), [STORED])
        self.assertEqual(harness.types(), ["config/entity_registry/get_entries"])

    async def test_a_renamed_entity_reads_its_storage_key(self):
        renamed = "script.synthetic_renamed"
        harness = Harness(frames={"config/entity_registry/get_entries": entries(renamed, KEY)})
        result = await harness.read(renamed)
        self.assertEqual(result["data"]["script_id"], KEY)
        self.assertEqual(harness.paths(), [STORED])

    async def test_without_the_registry_row_the_entity_key_is_read(self):
        harness = Harness(frames={"config/entity_registry/get_entries": {}})
        result = await harness.read()
        self.assertEqual(result["data"]["script_id"], KEY)
        self.assertEqual(harness.paths(), [STORED])

    async def test_nothing_stored_is_resource_not_found_without_a_loaded_read(self):
        harness = Harness(rest={STORED: status(404)})
        result = await harness.read()
        self.assertFalse(result["success"])
        self.assertEqual(category(result), "resource_not_found")
        self.assertNotIn("script/config", harness.types())
        self.assertNotIn("data", result)

    async def test_another_stored_failure_is_not_resource_not_found(self):
        for value in (status(500), status(401), HomeAssistantUnavailableError(), RuntimeError("synthetic")):
            with self.subTest(value=type(value).__name__):
                harness = Harness(rest={STORED: value})
                result = await harness.read()
                self.assertFalse(result["success"])
                self.assertNotEqual(category(result), "resource_not_found")
                self.assertNotIn("script/config", harness.types())

    async def test_a_body_that_is_not_a_mapping_is_invalid_response(self):
        for body in ([BODY], "synthetic", None):
            with self.subTest(body=body):
                result = await Harness(rest={STORED: body}).read()
                self.assertFalse(result["success"])
                self.assertEqual(category(result), "invalid_response")

    async def test_cancellation_propagates(self):
        harness = Harness(rest={STORED: asyncio.CancelledError()})
        with self.assertRaises(asyncio.CancelledError):
            await harness.read()


class ArgumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_entity_outside_the_script_pattern_reads_nothing(self):
        for entity in ("dependency_fixture", "automation.dependency_fixture", "script.", "script.Bad",
                       "script.bad-key", "script.a/b", "script." + "a" * 122, 7, None):
            with self.subTest(entity=entity):
                harness = Harness()
                result = await harness.read(entity)
                self.assertFalse(result["success"])
                self.assertEqual(category(result), "argument_validation")
                self.assertEqual(harness.paths(), [])
                self.assertEqual(harness.types(), [])
                self.assertNotIn(("acquire", OWN), harness.core.calls)

    async def test_the_longest_entity_is_read(self):
        entity = "script." + "a" * 121
        harness = Harness(rest={"/config/script/config/" + "a" * 121: BODY},
                          frames={"config/entity_registry/get_entries": entries(entity, "a" * 121)})
        self.assertTrue((await harness.read(entity))["success"])


class AuthorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_parent_request_reads_nothing(self):
        for parent in (False, "no_authorizer"):
            with self.subTest(parent=parent):
                harness = Harness(parent=parent)
                result = await harness.read()
                self.assertEqual(category(result), "provider_authority_changed")
                self.assertEqual(harness.paths(), [])
                self.assertEqual(harness.types(), [])
                self.assertNotIn(("acquire", OWN), harness.core.calls)

    async def test_a_parent_that_refuses_reads_nothing(self):
        harness = Harness(authorizer=lambda: False)
        result = await harness.read()
        self.assertEqual(category(result), "provider_authority_changed")
        self.assertEqual(harness.paths(), [])
        self.assertEqual(harness.types(), [])

    async def test_the_own_lease_is_acquired_consumed_and_finished(self):
        harness = Harness()
        self.assertTrue((await harness.read())["success"])
        self.assertEqual(harness.core.leases(), ["acquire", "consume", "finish"])

    async def test_an_own_lease_refused_reads_nothing(self):
        harness = Harness(core=Core(refuse={OWN}))
        result = await harness.read()
        self.assertEqual(category(result), "provider_authority_changed")
        self.assertEqual(harness.paths(), [])
        self.assertEqual(harness.types(), [])

    async def test_an_own_lease_never_consumed_is_released(self):
        harness = Harness(core=Core(consume=False))
        result = await harness.read()
        self.assertEqual(category(result), "provider_authority_changed")
        self.assertEqual(harness.paths(), [])
        self.assertEqual(harness.core.leases(), ["acquire", "consume", "release"])

    async def test_authority_lost_after_the_read_serves_nothing(self):
        state = {"open": True}

        async def body():
            state["open"] = False
            return deepcopy(BODY)

        for lost in ("parent", "lease", "generation"):
            with self.subTest(lost=lost):
                state["open"] = True
                core = Core(revalidate=(lambda _a: state["open"]) if lost == "lease" else None)
                harness = Harness(rest={STORED: body}, core=core,
                                  authorizer=(lambda: state["open"]) if lost == "parent" else None)
                reader = harness.reader()
                if lost == "generation":
                    async def moved():
                        core.generation = 8
                        return deepcopy(BODY)
                    harness.rest_map[STORED] = moved
                result = await harness.read(reader=reader)
                self.assertFalse(result["success"])
                self.assertEqual(category(result), "provider_authority_changed")
                self.assertNotIn("data", result)
                self.assertNotIn(MARKER, json.dumps(result))

    async def test_a_404_under_lost_authority_is_not_resource_not_found(self):
        state = {"open": True}

        async def gone():
            state["open"] = False
            raise status(404)

        harness = Harness(rest={STORED: gone}, authorizer=lambda: state["open"])
        result = await harness.read()
        self.assertEqual(category(result), "provider_authority_changed")

    async def test_the_read_runs_in_a_child_request_that_is_closed_after(self):
        harness = Harness()
        await harness.read()
        child = harness.children[0]
        parent = harness.parent_telemetry
        self.assertIsNot(child, parent)
        self.assertEqual(child.tool_name, "dependency_script_read")
        self.assertEqual(child.audit_context["parent_request_id"], parent.request_id)
        self.assertEqual(child.caller_id, parent.caller_id)
        self.assertIs(harness.after, parent)
        self.assertFalse(child.authorize_core_dispatch())

    async def test_the_child_dispatch_needs_the_parent_and_the_own_lease(self):
        seen = []

        async def body():
            seen.append(current_telemetry().authorize_core_dispatch())
            return deepcopy(BODY)

        for parent_ok, lease_ok in ((True, True), (False, True), (True, False)):
            with self.subTest(parent=parent_ok, lease=lease_ok):
                seen.clear()
                gate = {"parent": True, "lease": True}

                async def flip():
                    gate["parent"], gate["lease"] = parent_ok, lease_ok
                    return await body()

                harness = Harness(rest={STORED: flip}, authorizer=lambda: gate["parent"],
                                  core=Core(revalidate=lambda _a: gate["lease"]))
                await harness.read()
                self.assertEqual(seen, [parent_ok and lease_ok])

    async def test_the_registry_read_is_under_the_enrichment_lease_inside_the_own_lease(self):
        harness = Harness()
        await harness.read()
        acquired = [call[1] for call in harness.core.calls if call[0] == "acquire"]
        self.assertEqual(acquired, [OWN, compatibility._ENRICHMENT_CAPABILITIES])


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    """The registry read both readers share, under the enrichment lease.

    A refused frame returns ``compatibility._NOT_ADMITTED`` (HAMCP-582); the
    read returns on it, so the result is the key passed with no category and
    the note says the read was not admitted.
    """

    async def resolve(self, harness):
        notes = []
        with harness.patches():
            _telemetry, token = begin_request("synthetic-hamcp592-resolve")
            try:
                result = await script_config._resolve(ENTITY_ID, KEY, notes)
            finally:
                end_request(token)
        return result, notes

    async def test_a_frame_refused_before_it_is_sent_is_not_admitted(self):
        harness = Harness(core=Core(revalidate=False))
        self.assertEqual(await self.resolve(harness), ((KEY, None), ["enrichment_not_admitted"]))
        self.assertEqual(harness.types(), [])

    async def test_a_reply_refused_after_the_read_is_not_admitted(self):
        answers = iter([True, False])
        harness = Harness(frames={"config/entity_registry/get_entries": entries(ENTITY_ID, "synthetic_other_key")},
                          core=Core(revalidate=lambda _a: next(answers)))
        self.assertEqual(await self.resolve(harness), ((KEY, None), ["enrichment_not_admitted"]))
        self.assertEqual(harness.types(), ["config/entity_registry/get_entries"])

    async def test_an_admitted_malformed_reply_is_entity_row_unavailable(self):
        harness = Harness(frames={"config/entity_registry/get_entries": ["not", "a", "mapping"]})
        self.assertEqual(await self.resolve(harness), ((KEY, None), ["entity_row_unavailable"]))


class CurrentTests(unittest.IsolatedAsyncioTestCase):
    def test_no_reader_without_the_route_or_the_policy(self):
        self.assertIsNone(Harness(core=Core(available=False)).reader())
        with patch.object(script_config, "script_config_policy_allows_read", return_value=False):
            self.assertIsNone(Harness().reader())

    def test_no_reader_when_the_tool_has_no_core_requirements(self):
        with patch.object(script_config, "static_tool_requirements", return_value=()):
            self.assertIsNone(Harness().reader())

    def test_the_reader_names_the_native_read(self):
        reader = Harness().reader()
        self.assertIn("get_script_config", reader.provenance)
        self.assertIn("direct_ha_api", reader.provenance)
        self.assertIn("no fallback", reader.provenance)
        self.assertNotIn("ha-mcp", reader.provenance)

    def test_current_is_bound_to_the_route_policy_and_generation(self):
        core = Core()
        harness = Harness(core=core)
        reader = harness.reader()
        with harness.patches():
            self.assertTrue(reader.current())
            core.generation = 8
            self.assertFalse(reader.current())
            core.generation = 7
            core.available = False
            self.assertFalse(reader.current())
            core.available = True
            with patch.object(script_config, "script_config_policy_allows_read", return_value=False):
                self.assertFalse(reader.current())
            self.assertTrue(reader.current())

    def test_current_is_false_when_the_status_cannot_be_read(self):
        core = Core()
        harness = Harness(core=core)
        reader = harness.reader()
        with harness.patches(), patch.object(core, "route_status", side_effect=RuntimeError("synthetic")):
            self.assertFalse(reader.current())

    async def test_a_reader_no_longer_current_reads_nothing(self):
        core = Core()
        harness = Harness(core=core)
        reader = harness.reader()
        core.generation = 8
        result = await harness.read(reader=reader)
        self.assertEqual(category(result), "provider_authority_changed")
        self.assertEqual(harness.paths(), [])

    def test_the_policy_route_is_checked(self):
        decision = provider_routing.routing_for_tool("get_script_config")
        moved = replace(decision, route=provider_routing.CapabilityRoute.STANDARD_MCP_PREFERRED)
        with patch.object(script_config.provider_routing, "routing_for_tool", return_value=moved):
            self.assertIsNone(Harness().reader())


class AuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_value_free_event_per_read(self):
        marked = dict(BODY, alias=MARKER)
        for rest, expected in (({STORED: marked}, "success"), ({STORED: status(404)}, "failed_or_cancelled"),
                               ({STORED: status(500)}, "failed_or_cancelled")):
            with self.subTest(expected=expected):
                harness = Harness(rest=rest)
                await harness.read()
                self.assertEqual(len(harness.audit.records), 1)
                record = harness.audit.records[0]
                self.assertEqual(record["event"], "dependency_script_read")
                self.assertEqual(record["provider"], "direct_ha_api")
                self.assertEqual(record["result_status"], expected)
                self.assertIs(record["fallback_occurred"], False)
                self.assertEqual(record["parent_request_id"], harness.parent_telemetry.request_id)
                self.assertEqual(record["request_id"], harness.children[0].request_id)
                text = json.dumps(record)
                for value in (MARKER, KEY, ENTITY_ID, "upstream_read_gateway"):
                    self.assertNotIn(value, text)

    async def test_a_refused_read_writes_no_event_before_a_child_starts(self):
        harness = Harness(parent=False)
        await harness.read()
        self.assertEqual(harness.audit.records, [])


class LaneCaptureTests(unittest.IsolatedAsyncioTestCase):
    """The reader through the Real HA lane's capture, patched in as its scenario patches it.

    The lane runs only in CI against a disposable Core. This proves offline that
    the native reader reaches Core only through the capture's REST and WebSocket
    clients, in the reviewed shapes, and never through an upstream read.
    """

    async def read_through_capture(self, entity_id=ENTITY_ID, frames=None):
        from types import SimpleNamespace
        from scripts.real_ha_contract_tests import _ScriptDependencyReadCapture

        harness = Harness(frames=frames)
        capture = _ScriptDependencyReadCapture(SimpleNamespace(request=harness.rest),
                                               SimpleNamespace(command=harness.ws))
        with patch.object(compatibility, "CORE_READMISSION", harness.core), \
                patch.object(compatibility, "REST_CLIENT", capture), \
                patch.object(compatibility, "WEBSOCKET_CLIENT", capture):
            reader = script_config.script_dependency_reader(audit=harness.audit)
            parent, token = begin_request("synthetic-hamcp592-lane-parent")
            parent.core_dispatch_authorizer = lambda: True
            try:
                result = await reader.read(entity_id)
            finally:
                end_request(token)
        return result, capture, harness

    async def test_the_stored_read_and_the_registry_row_go_through_the_capture(self):
        result, capture, harness = await self.read_through_capture()
        self.assertEqual(result["data"]["config"], BODY)
        self.assertEqual(capture.violations, [])
        self.assertEqual(sorted((call[0], call[1], str(call[2])) for call in capture.calls), [
            ("rest", "GET", STORED),
            ("websocket", "config/entity_registry/get_entries", ENTITY_ID),
        ])
        self.assertEqual([record["event"] for record in harness.audit.records], ["dependency_script_read"])

    async def test_a_renamed_entity_reads_the_key_its_row_names(self):
        renamed = "script.synthetic_renamed"
        result, capture, _ = await self.read_through_capture(
            renamed, frames={"config/entity_registry/get_entries": entries(renamed, KEY)})
        self.assertEqual(result["data"]["script_id"], KEY)
        self.assertEqual(capture.violations, [])
        self.assertEqual(sorted((call[0], call[1], str(call[2])) for call in capture.calls), [
            ("rest", "GET", STORED),
            ("websocket", "config/entity_registry/get_entries", renamed),
        ])


class ReadStoredTests(unittest.IsolatedAsyncioTestCase):
    """``collect_script_diagnostics``'s ``read_stored`` under Q-I."""

    class Reader:
        provenance = "synthetic reader"

        def __init__(self, provider="direct_ha_api", script_id=KEY, **metadata):
            self.provider, self.script_id, self.metadata = provider, script_id, metadata

        def current(self):
            return True

        async def read(self, entity_id):
            return {"success": True,
                    "metadata": {"provider": self.provider, "completeness": "complete",
                                 "fallback_occurred": False, **self.metadata},
                    "data": {"success": True, "script_id": self.script_id, "config": deepcopy(BODY)}}

    async def collect(self, reader):
        return await script_sources.collect_script_diagnostics(
            [{"entity_id": ENTITY_ID}], [{"entity_id": ENTITY_ID, "unique_id": KEY, "platform": "script"}],
            registry_complete=True, reader_factory=lambda: reader, secret="synthetic-secret", concurrency=1,
        )

    async def test_the_native_provider_is_read_with_the_native_labels(self):
        result = await self.collect(self.Reader())
        self.assertEqual(result.profile["successful_documents"], 1)
        self.assertEqual(result.profile["script_config_source"], "stored_native")
        self.assertEqual(result.profile["script_config_source_counts"],
                         {"loaded_websocket": 0, "stored_native": 1})
        self.assertEqual(result.coverage.provider, "direct_ha_api")
        self.assertEqual(result.provider_for(KEY), "direct_ha_api")
        self.assertEqual(result.source_providers, ((KEY, "direct_ha_api"),))

    async def test_the_delegated_provider_is_refused(self):
        for provider in ("upstream_read_gateway", "engineering", None):
            with self.subTest(provider=provider):
                result = await self.collect(self.Reader(provider=provider))
                self.assertEqual(result.profile["successful_documents"], 0)
                self.assertIn("script_response_incomplete_or_identity_mismatch: 1", result.coverage.warnings)

    async def test_the_identity_completeness_and_fallback_checks_still_bind(self):
        for reader in (self.Reader(script_id="synthetic_other"), self.Reader(completeness="partial"),
                       self.Reader(fallback_occurred=True)):
            with self.subTest(metadata=reader.metadata, script_id=reader.script_id):
                result = await self.collect(reader)
                self.assertEqual(result.profile["successful_documents"], 0)
                self.assertIn("script_response_incomplete_or_identity_mismatch: 1", result.coverage.warnings)

    async def test_the_native_reader_end_to_end(self):
        harness = Harness()
        with harness.patches():
            reader = script_config.script_dependency_reader(audit=harness.audit)
            parent, token = begin_request("synthetic-hamcp592-dependency-build")
            parent.core_dispatch_authorizer = lambda: True
            try:
                result = await self.collect(reader)
            finally:
                end_request(token)
        self.assertEqual(result.profile["successful_documents"], 1)
        self.assertEqual(result.provider_for(KEY), "direct_ha_api")
        self.assertIn("get_script_config", result.coverage.policy)
        self.assertEqual(harness.paths(), [STORED])

    def test_no_reader_keeps_the_stored_provider_label(self):
        empty = script_sources.ScriptDiagnostics((), (), None, "synthetic")
        self.assertEqual(empty.provider_for("synthetic_absent"), "direct_ha_api")
        self.assertEqual(script_sources.STORED_SCRIPT_SOURCE, "stored_native")
        self.assertEqual(script_sources.STORED_SCRIPT_PROVIDER, "direct_ha_api")


class WiringTests(unittest.TestCase):
    def test_the_application_wires_the_native_reader_with_the_shared_audit(self):
        import tempfile

        from ha_mcp_engineering import application
        from ha_mcp_engineering.providers.upstream_read_gateway import UpstreamReadGateway
        from test_beta_observability import settings

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        application.create_application(settings(str(Path(directory.name) / "audit.jsonl")))
        provider = application.DEPENDENCY_ANALYSIS.require().index.provider
        native, delegated, yaml = [], [], []
        with patch.object(script_config, "script_dependency_reader",
                          side_effect=lambda **kw: native.append(kw)), \
                patch.object(UpstreamReadGateway, "script_dependency_reader",
                             side_effect=lambda **kw: delegated.append(kw)), \
                patch.object(config_files, "native_yaml_config_reader",
                             side_effect=lambda **kw: yaml.append(kw)):
            provider.script_reader_factory()
            provider.yaml_reader_factory()
        self.assertEqual(len(native), 1)
        self.assertEqual(delegated, [])
        self.assertEqual(set(native[0]), {"audit"})
        self.assertIsNotNone(native[0]["audit"])
        self.assertIs(native[0]["audit"], yaml[0]["audit"])



def tearDownModule():
    # HAMCP-288: create_application installs the process-wide secret-path
    # redaction; reset it so this module's synthetic upstream URL does not
    # redact another module's data in the same test process.
    _hamcp288_secret_paths.reset()
    # HAMCP-726: and the process-wide known-secret set it installs.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
