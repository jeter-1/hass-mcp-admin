"""Synthetic script collection, admitted-route and execution-isolation regressions."""

import asyncio
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.dependency import script_sources as scripts
from ha_mcp_engineering.dependency.index import DependencyIndex
from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService
from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.governance.helper_dependency import build_helper_dependency_risk_binding
from tests import test_entity_dependency_analysis as dependency_fixtures
from tests.test_entity_dependency_analysis import FakeProvider, finding, scan


def registry(entity="script.renamed", key="original", **kwargs):
    return {"entity_id": entity, "unique_id": key, "platform": "script", **kwargs}


def config(target="light.fixture"):
    return {"sequence": [{"action": "light.turn_on", "target": {"entity_id": target}}]}


def response(key="original", body=None):
    return {"success": True, "data": {"success": True, "script_id": key, "config": config() if body is None else body},
            "metadata": {"provider": "direct_ha_api", "upstream_version": "9.2.0",  # HAMCP-592 PR-5 (Q-I): native stored read
                         "completeness": "complete", "fallback_occurred": False}}


class Reader:
    provenance = "ha-mcp 9.2.0; synthetic reviewed contract; identity inventory direct_ha_api; no fallback"

    def __init__(self, values=None):
        self.active = True
        self.values = values or {}
        self.calls = []
        self.active_calls = 0
        self.maximum_calls = 0

    def current(self):
        return self.active

    async def read(self, entity):
        self.calls.append(entity)
        self.active_calls += 1
        self.maximum_calls = max(self.maximum_calls, self.active_calls)
        try:
            await asyncio.sleep(0)
            result = self.values.get(entity, response())
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            self.active_calls -= 1


async def collect(reader=None, rows=None, states=None, **kwargs):
    reader = reader or Reader()
    return await scripts.collect_script_diagnostics(
        states or [], [registry()] if rows is None else rows,
        registry_complete=kwargs.get("registry_complete", True),
        reader_factory=kwargs.get("reader_factory", lambda: reader),
        secret="synthetic-secret", concurrency=kwargs.get("concurrency", 8),
    )


class ScriptCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_renamed_and_disabled_script_positive_path(self):
        reader = Reader()
        result = await collect(reader, rows=[registry(disabled_by="user")])
        self.assertEqual(reader.calls, ["script.renamed"])
        self.assertEqual(len(result.findings), 1)
        item = result.findings[0]
        self.assertEqual((item.source_id, item.source_entity_id, item.target_entity_id),
                         ("original", "script.renamed", "light.fixture"))
        self.assertEqual(item.config_path, "$.sequence[0].target.entity_id")
        self.assertEqual(result.coverage.provider, "direct_ha_api")  # HAMCP-592 PR-5 (Q-I): native stored read
        self.assertIn("9.2.0", result.coverage.policy)
        self.assertEqual(result.coverage.completeness, "partial")
        self.assertFalse(result.coverage.fallback_occurred)

    async def test_nested_and_missing_target_references(self):
        body = {"sequence": [{"choose": [{"conditions": [{"condition": "state", "entity_id": "sensor.missing"}],
                  "sequence": [{"parallel": [{"sequence": [{"repeat": {"while": [{"condition": "state", "entity_id": "sensor.repeat"}],
                  "sequence": [{"wait_for_trigger": [{"trigger": "state", "entity_id": "sensor.wait"}]}]}}]}]}]}]}]}
        result = await collect(Reader({"script.renamed": response(body=body)}))
        self.assertEqual({x.target_entity_id for x in result.findings}, {"sensor.missing", "sensor.repeat", "sensor.wait"})

    async def test_empty_inventory_is_not_complete_absence(self):
        result = await collect(rows=[])
        self.assertEqual(result.findings, ())
        self.assertEqual(result.coverage.completeness, "partial")
        self.assertIn("does not enumerate", result.coverage.warnings[0])

    async def test_retirement_stops_queued_reads_and_withholds_completed_evidence(self):
        reader = Reader()
        original = reader.read

        async def retire_after_read(entity):
            result = await original(entity)
            reader.active = False
            return result

        reader.read = retire_after_read
        result = await collect(reader, rows=[registry(), registry("script.z", "z")], concurrency=1)
        self.assertEqual(reader.calls, ["script.renamed"])
        self.assertFalse(result.findings)
        self.assertEqual(result.coverage.completeness, "unavailable")
        self.assertEqual(reader.active_calls, 0)

    async def test_prose_and_service_names_are_not_entity_references(self):
        body = {"alias": "light.fixture", "sequence": [{"action": "script.some_service"},
                {"action": "notify.fixture", "data": {"message": "sensor.fixture"}}]}
        result = await collect(Reader({"script.renamed": response(body=body)}))
        self.assertFalse(result.findings)
        self.assertIn("dynamic calls", result.coverage.warnings[1])
        self.assertIn("script_call_service_identity_unavailable: 1", result.call_gaps)

    async def test_templates_remain_parse_only_and_opaque(self):
        body = {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "{{ states('input_text.target') }}"}}]}
        result = await collect(Reader({"script.renamed": response(body=body)}))
        self.assertTrue(result.dynamic_references)
        self.assertEqual(result.coverage.completeness, "partial")

    async def test_blueprint_inputs_do_not_claim_expansion(self):
        body = {"use_blueprint": {"path": "synthetic/script.yaml", "input": {"target": "light.fixture"}}}
        result = await collect(Reader({"script.renamed": response(body=body)}))
        self.assertTrue(result.findings)
        self.assertIn("script_blueprint_body_unresolved: 1", result.coverage.warnings)

    async def test_no_guess_for_state_only_wrong_platform_or_conflicting_mapping(self):
        cases = [[], [registry(platform="other")], [registry(), registry(key="different")],
                 [registry(key="../../wrong")], [registry(), registry(entity="script.other")]]
        for rows in cases:
            with self.subTest(rows=rows):
                reader = Reader()
                result = await collect(reader, rows=rows, states=[{"entity_id": "script.renamed"}])
                self.assertFalse(reader.calls)
                self.assertFalse(result.findings)
                self.assertGreater(result.coverage.failed_item_count, 0)

    async def test_identical_registry_rows_deduplicate(self):
        reader = Reader()
        result = await collect(reader, rows=[registry(), registry()])
        self.assertEqual(len(reader.calls), 1)
        self.assertEqual(len(result.findings), 1)

    async def test_identity_collision_outside_candidate_limit_is_still_ambiguous(self):
        reader = Reader()
        with patch.object(scripts, "MAX_SCRIPT_SOURCES", 1):
            result = await collect(reader, rows=[registry(), registry("script.z", "original")])
        self.assertFalse(reader.calls)
        self.assertFalse(result.findings)
        self.assertIn("script_identity_unavailable_or_ambiguous: 1", result.coverage.warnings)

    async def test_entity_identity_bound_preserves_exact_findings_and_dynamics(self):
        for length in (127, 128, 129, 135):
            with self.subTest(length=length):
                entity = "script." + "a" * (length - 7)
                body = {"sequence": [
                    {"condition": "state", "entity_id": "light.fixture", "state": "on"},
                    {"condition": "template", "value_template": "{{ states(states('input_text.selector')) }}"},
                ]}
                reader = Reader({entity: response(body=body)})
                result = await collect(reader, rows=[registry(entity)])
                if length <= 128:
                    self.assertEqual(reader.calls, [entity])
                    self.assertTrue(result.findings)
                    self.assertTrue(result.dynamic_references)
                    for item in (*result.findings, *result.dynamic_references):
                        self.assertEqual(item.source_entity_id, entity)
                else:
                    self.assertFalse(reader.calls)
                    self.assertFalse(result.findings)
                    self.assertFalse(result.dynamic_references)
                    self.assertIn("invalid_script_identity: 1", result.coverage.warnings)

    async def test_registry_loss_does_not_dispatch(self):
        reader = Reader()
        result = await collect(reader, registry_complete=False)
        self.assertFalse(reader.calls)
        self.assertIn("script_registry_incomplete: 1", result.coverage.warnings)

    async def test_identity_and_partial_response_failures_preserve_neighbor(self):
        invalid = [response(key="wrong"), {"success": False}, response(body={}),
                   {**response(), "metadata": {"completeness": "partial"}},
                   response(body={"sequence": "malformed"})]
        for bad in invalid:
            with self.subTest(bad=bad):
                reader = Reader({"script.bad": bad})
                result = await collect(reader, rows=[registry(), registry("script.bad", "bad")])
                self.assertEqual(len(result.findings), 1)
                self.assertEqual(result.coverage.completeness, "partial")
                self.assertGreater(result.coverage.failed_item_count, 0)

    async def test_errors_are_bounded_categories_not_raw_provider_text(self):
        for category in ("resource_not_found", "authentication_failed", "timeout", "connection_failed", "invalid_response", "sanitization_failed", "secret payload"):
            with self.subTest(category=category):
                reader = Reader({"script.renamed": {"success": False, "details": {"failure_category": category}}})
                result = await collect(reader)
                self.assertFalse(result.findings)
                self.assertNotIn("secret payload", str(result))
                self.assertEqual(result.coverage.completeness, "unavailable")

    async def test_provider_not_ready_and_factory_failure_are_local_gaps(self):
        for factory in (lambda: None, Mock(side_effect=RuntimeError("synthetic-private-detail"))):
            result = await collect(reader_factory=factory)
            self.assertFalse(result.findings)
            self.assertEqual(result.coverage.completeness, "unavailable")
            self.assertNotIn("private-detail", str(result))

    async def test_count_and_evidence_bounds_are_script_local(self):
        rows = [registry(f"script.s{i}", f"s{i}") for i in range(6)]
        reader = Reader({f"script.s{i}": response(key=f"s{i}") for i in range(6)})
        with patch.object(scripts, "MAX_SCRIPT_SOURCES", 3), patch.object(scripts, "MAX_SCRIPT_FINDINGS", 2):
            result = await collect(reader, rows=list(reversed(rows)))
        self.assertEqual(sorted(reader.calls), ["script.s0", "script.s1", "script.s2"])
        self.assertEqual(len(result.findings), 2)
        self.assertIn("script_inventory_limit_exceeded: 1", result.coverage.warnings)
        self.assertIn("script_diagnostic_evidence_limit_exceeded: 1", result.coverage.warnings)
        self.assertNotIn("Automation", str(result.coverage))

    async def test_timeout_and_cancellation_settle_workers(self):
        for cancel in (False, True):
            active = set()
            started = asyncio.Event()
            reader = Reader()
            async def slow(entity):
                active.add(entity)
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    active.remove(entity)
            reader.read = slow
            # Keep the production scan budget. The module clock is frozen so
            # the elapsed-time checks cannot expire on a loaded host; the real
            # scan deadline is captured and expired only once a worker is
            # inside its read.
            deadlines = []
            real_asyncio = asyncio

            class DeadlineRecorder:
                def __getattr__(self, name):
                    return getattr(real_asyncio, name)

                def timeout(self, delay):
                    deadline = real_asyncio.timeout(delay)
                    deadlines.append((delay, deadline))
                    return deadline

            frozen_clock = SimpleNamespace(monotonic=lambda: 0.0)
            with patch.object(scripts, "asyncio", DeadlineRecorder()), \
                    patch.object(scripts, "time", frozen_clock):
                task = asyncio.create_task(collect(reader))
                try:
                    async with asyncio.timeout(10):  # hang guard only
                        await started.wait()
                        self.assertEqual(
                            [delay for delay, _ in deadlines], [scripts.SCRIPT_SCAN_SECONDS]
                        )
                        if cancel:
                            task.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                        else:
                            deadlines[0][1].reschedule(asyncio.get_running_loop().time())
                            result = await task
                            self.assertIn("script_scan_timeout: 1", result.coverage.warnings)
                finally:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(active)

    async def test_concurrency_is_capped_and_evidence_order_is_deterministic(self):
        rows = [registry(f"script.s{i}", f"s{i}") for i in range(20)]
        reader = Reader({f"script.s{i}": response(key=f"s{i}") for i in range(20)})
        first = await collect(reader, rows=rows, concurrency=3)
        second = await collect(reader, rows=list(reversed(rows)), concurrency=3)
        self.assertLessEqual(reader.maximum_calls, 3)
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(first.findings, second.findings)


class ScriptIndexTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_provider_outage_preserves_automation_and_settles_prewarm(self):
        rest = dependency_fixtures.DirectProviderTests.Rest()
        provider = DirectHaDependencyProvider(rest, dependency_fixtures.DirectProviderTests.WebSocket(),
                                               script_reader_factory=lambda: None)
        index = DependencyIndex(provider)
        self.assertTrue(await index.prewarm(AsyncMock(return_value=True)))
        self.assertTrue(index.snapshot.findings)
        self.assertEqual(index.snapshot.script_diagnostics.coverage.completeness, "unavailable")
        self.assertEqual(index.snapshot.build_profile["script_diagnostics"]["read_attempts"], 0)
        result = await EntityDependencyAnalysisService(index).analyze(entity_id="light.fixture", source_types=["script"])
        self.assertTrue(result.partial)
        self.assertFalse(result.data["findings"])
        self.assertEqual(index.generation, 1)

    async def test_malformed_script_registry_ids_preserve_shared_automation_scan(self):
        for malformed in ([], {}, None, 1, "light.wrong_domain"):
            for available in (True, False):
                with self.subTest(malformed=malformed, available=available):
                    class Registry(dependency_fixtures.DirectProviderTests.WebSocket):
                        async def command(self, payload):
                            rows = await super().command(payload)
                            if payload["type"] == "config/entity_registry/list":
                                rows += [registry(), registry(malformed, "bad")]
                            return rows
                    provider = DirectHaDependencyProvider(
                        dependency_fixtures.DirectProviderTests.Rest(), Registry(),
                        script_reader_factory=lambda: Reader() if available else None)
                    result = await provider.scan()
                    self.assertEqual(len(result.findings), 2)
                    self.assertIn("invalid_script_identity: 1", result.script_diagnostics.coverage.warnings)
                    self.assertEqual(len(result.script_diagnostics.findings), int(available))

    async def test_script_blueprint_coverage_has_only_delegated_attribution(self):
        diagnostic = await collect(Reader({"script.renamed": response(body={
            "use_blueprint": {"path": "synthetic.yaml", "input": {"target": "light.fixture"}}
        })}))
        for requested in (None, ["automation", "blueprint", "script"], ["script"], ["automation"]):
            index = await self.build(diagnostic)
            kwargs = {} if requested is None else {"source_types": requested}
            result = await EntityDependencyAnalysisService(index).analyze(entity_id="light.fixture", **kwargs)
            coverage = {row["source_type"]: row for row in result.data["source_coverage"]}
            self.assertEqual(coverage["blueprint"]["evidence_count"], 0)
            expected = int(requested is None or "script" in requested)
            self.assertEqual(coverage["script"]["evidence_count"], expected)
            if expected:
                self.assertEqual(coverage["script"]["provider"], "direct_ha_api")  # HAMCP-592 PR-5 (Q-I): native stored read

    async def build(self, diagnostic):
        original = scan([finding(target="light.fixture")])
        original.script_diagnostics = diagnostic
        index = DependencyIndex(FakeProvider(original))
        await index.get()
        return index

    async def test_diagnostic_partition_preserves_helper_binding_and_shared_consumers(self):
        diagnostic = await collect()
        plain = await self.build(None)
        augmented = await self.build(diagnostic)
        a, b = plain.snapshot, augmented.snapshot
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertEqual(a.findings, b.findings)
        self.assertEqual(a.obligations, b.obligations)
        self.assertEqual(a.coverage, b.coverage)
        metadata = {"freshness": "current", "evidence_stale": False, "invalidated": False}
        self.assertEqual(build_helper_dependency_risk_binding(a, entity_id="input_boolean.fixture", index_metadata=metadata),
                         build_helper_dependency_risk_binding(b, entity_id="input_boolean.fixture", index_metadata=metadata))
        result = await EntityDependencyAnalysisService(augmented).analyze(entity_id="light.fixture", source_types=["script"])
        self.assertEqual(result.data["overview"]["direct_reference_count"], 1)
        self.assertTrue(result.partial)
        self.assertFalse(result.data["overview"]["coverage_complete"])

    async def test_retirement_withholds_cached_findings_and_invalidates_cursor(self):
        reader = Reader({"script.other": response(key="other")})
        diagnostic = await collect(reader, rows=[registry(), registry("script.other", "other")])
        index = await self.build(diagnostic)
        service = EntityDependencyAnalysisService(index)
        first = await service.analyze(entity_id="light.fixture", source_types=["script"], limit=1)
        cursor = first.data["pagination"]["next_cursor"]
        self.assertTrue(cursor)
        second = await service.analyze(entity_id="light.fixture", source_types=["script"], limit=1, cursor=cursor)
        self.assertEqual(len(second.data["findings"]), 1)
        # FakeProvider deep-copies the reader's bound method; retire that captured reader.
        index.snapshot.script_diagnostics.authority_current.__self__.active = False
        with self.assertRaises(GovernanceError):
            await service.analyze(entity_id="light.fixture", source_types=["script"], limit=1, cursor=cursor)
        result = await service.analyze(entity_id="light.fixture", source_types=["script"])
        self.assertFalse(result.data["findings"])
        self.assertTrue(index.active_identity()["valid"])
        self.assertEqual(index.generation, 1)
        self.assertEqual(next(x for x in result.data["source_coverage"] if x["source_type"] == "script")["completeness"], "unavailable")

    async def test_blueprint_script_evidence_never_leaks_into_automation_query(self):
        diagnostic = await collect(Reader({"script.renamed": response(body={"use_blueprint": {"path": "synthetic.yaml", "input": {"target": "light.fixture"}}})}))
        index = await self.build(diagnostic)
        result = await EntityDependencyAnalysisService(index).analyze(entity_id="light.fixture", source_types=["automation"])
        self.assertEqual(result.data["overview"]["direct_reference_count"], 1)
        self.assertTrue(all(x["source_type"] == "automation" for x in result.data["findings"]))

    async def test_retirement_before_publication_cannot_publish_fresh_script_evidence(self):
        reader = Reader()
        diagnostic = await collect(reader)
        reader.active = False
        index = await self.build(diagnostic)
        self.assertFalse(index.snapshot.script_diagnostics.findings)
        self.assertEqual(index.snapshot.script_diagnostics.coverage.completeness, "unavailable")
        self.assertTrue(index.snapshot.findings)


class DisposableScriptFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_files_round_trip_and_existing_configuration_refusal(self):
        from scripts.real_ha_contract_tests import _script_dependency_files
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_file = root / "configuration.yaml"
            original = b"default_config:\nscript: !include scripts.yaml\n"
            config_file.write_bytes(original)
            digest = _script_dependency_files(root, "prepare")
            self.assertIn(b"packages:", config_file.read_bytes())
            with self.assertRaises(RuntimeError):
                _script_dependency_files(root, "prepare")
            self.assertEqual(_script_dependency_files(root, "restore"), digest)
            self.assertEqual(config_file.read_bytes(), original)
            self.assertFalse((root / ".script-dependency-contract-original.yaml").exists())
            self.assertFalse((root / "blueprints/script/dependency_contract/entities.yaml").exists())
            existing = b"homeassistant:\n  name: Existing\n"
            config_file.write_bytes(existing)
            with self.assertRaises(RuntimeError):
                _script_dependency_files(root, "prepare")
            self.assertEqual(config_file.read_bytes(), existing)

    async def test_cleanup_preserves_backup_on_unexpected_change(self):
        from scripts.real_ha_contract_tests import _script_dependency_files
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_file = root / "configuration.yaml"
            original = b"default_config:\n"
            config_file.write_bytes(original)
            _script_dependency_files(root, "prepare")
            config_file.write_bytes(b"unexpected: change\n")
            with self.assertRaises(RuntimeError):
                _script_dependency_files(root, "restore")
            self.assertEqual((root / ".script-dependency-contract-original.yaml").read_bytes(), original)
            self.assertEqual(config_file.read_bytes(), b"unexpected: change\n")

    async def test_read_capture_blocks_writes_and_unreviewed_reads(self):
        from scripts.real_ha_contract_tests import _ScriptDependencyReadCapture
        rest, websocket = Mock(), Mock()
        rest.request = AsyncMock(return_value=[])
        websocket.command = AsyncMock(return_value=[])
        capture = _ScriptDependencyReadCapture(rest, websocket)
        await capture.request("GET", "/states")
        await capture.command({"type": "config/entity_registry/list"})
        await capture.command({"type": "config/entity_registry/get_entries", "entity_ids": ["script.fixture"]})
        for operation in (
            capture.request("POST", "/services/script/reload", {}),
            capture.command({"type": "config/entity_registry/update"}),
            capture.command({"type": "config/entity_registry/get_entries",
                             "entity_ids": ["script.fixture", "script.other"]}),
            capture.command({"type": "config/entity_registry/get_entries", "entity_ids": ["script.fixture"],
                             "extra": True}),
        ):
            with self.assertRaises(AssertionError):
                await operation
        self.assertEqual(rest.request.await_count, 1)
        self.assertEqual(websocket.command.await_count, 2)
        self.assertEqual(len(capture.violations), 4)
        self.assertEqual(capture.calls, [
            ("rest", "GET", "/states"),
            ("websocket", "config/entity_registry/list"),
            ("websocket", "config/entity_registry/get_entries", "script.fixture"),
        ])

    async def test_disposable_package_cleanup_targets_only_absent_captured_entity(self):
        from scripts.real_ha_contract_tests import _remove_disposable_script_package_entry
        entry = registry("script.package", "package")
        neighbor = registry("script.neighbor", "neighbor")
        rest, websocket = Mock(), Mock()
        rest.request = AsyncMock(return_value=[])
        websocket.command = AsyncMock(side_effect=[None, [neighbor]])
        result = await _remove_disposable_script_package_entry(rest, websocket, [entry, neighbor], "package", "script.package")
        self.assertEqual(result, [neighbor])
        self.assertEqual(websocket.command.call_args_list[0].args[0],
                         {"type": "config/entity_registry/remove", "entity_id": "script.package"})
        for rows, entity, states in (
            ([entry], "script.other", []),
            ([entry], None, []),
            ([entry, entry], "script.package", []),
            ([entry], "script.package", [{"entity_id": "script.package"}]),
            ([entry], "script.package", [{"entity_id": "script.package", "state": "unavailable", "attributes": {}}]),
            ([entry], "script.package", [{"entity_id": "script.package", "state": "off", "attributes": {"restored": True}}]),
        ):
            rest.request = AsyncMock(return_value=states)
            websocket.command = AsyncMock()
            with self.assertRaises(AssertionError):
                await _remove_disposable_script_package_entry(rest, websocket, rows, "package", entity)
            websocket.command.assert_not_awaited()
    async def test_package_cleanup_accepts_core_restored_placeholder_then_verifies_absence(self):
        from scripts.real_ha_contract_tests import _remove_disposable_script_package_entry
        entry = registry("script.package", "package")
        rest, websocket = Mock(), Mock()
        rest.request = AsyncMock(side_effect=[
            [{"entity_id": "script.package", "state": "unavailable", "attributes": {"restored": True}}], []])
        websocket.command = AsyncMock(side_effect=[None, []])
        self.assertEqual(await _remove_disposable_script_package_entry(
            rest, websocket, [entry], "package", "script.package"), [])
        self.assertEqual(rest.request.await_count, 2)



if __name__ == "__main__":
    unittest.main()
