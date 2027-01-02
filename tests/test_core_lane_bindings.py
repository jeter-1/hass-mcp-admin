"""Executable controls for the one reviewed Core binding list (HAMCP-159).

Contract amendment (Josh, 2026-10-11): rotation among Cores already in the
support window edits only ``ci/support-window.yaml``; a brand-new Core first
needs its exact binding in ``scripts/core_lane_bindings.py``; a window Core
without a reviewed binding is refused at window validation, before any matrix;
and no matrix row may advertise Alarmo or baseline coverage that the executable
path would not run. These tests drive synthetic windows through window
validation, matrix derivation, the disposable lane helpers, the Alarmo and
automation-baseline acceptance entry points (up to their first Core contact)
and the real-HA device-contract dispatcher. Offline; no Core is started.
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
import dataclasses
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
import core_lane_bindings  # noqa: E402
import support_window  # noqa: E402
if str(ROOT / "tests") not in sys.path:
    sys.path.append(str(ROOT / "tests"))
from support import core_bindings  # noqa: E402
import core_registry_contract_lane as lane  # noqa: E402
import alarmo_inspection_contract_acceptance as alarmo  # noqa: E402
import automation_baseline_contract_acceptance as baseline  # noqa: E402
import entity_metadata_contract_acceptance as entity_metadata  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.probe_profiles import (  # noqa: E402
    CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE, CHILD_DEVICE_PROBE_PROFILE,
)

CONTRACT_PATH = ROOT / "scripts" / "real_ha_contract_tests.py"
_spec = importlib.util.spec_from_file_location("_core_lane_bindings_contract_subject", CONTRACT_PATH)
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)

COMMITTED = support_window.load(ROOT)
# A synthetic brand-new Core: the next patch release after the newest reviewed
# binding, so a later real binding never turns this control into a reviewed
# Core (HAMCP-159 R2) or leaves it in a gap below the newest one (HAMCP-222).
NEW_VERSION = core_bindings.unreviewed_versions()[0]
NEW_DIGEST = "sha256:" + "c" * 64
# Synthetic, offline, same exact shape as a committed lane provenance fixture.
NEW_PROVENANCE = {"entry_id": "disposable-core-" + NEW_VERSION + "-cccccccc", "server_name": "home-assistant-core",
                  "version": NEW_VERSION, "source_commit": "d" * 40, "source_tree": "f" * 40,
                  "source_archive_sha256": "e" * 64, "image_index_digest": NEW_DIGEST,
                  "architecture_manifests": {"linux/amd64": "sha256:" + "1" * 64,
                                             "linux/arm64": "sha256:" + "2" * 64}}
NEW_BINDING = core_lane_bindings.CoreBinding(NEW_DIGEST, core_lane_bindings.CHILD_DEVICE_NAME_PARTS, True, "8.5.0")


class Boundary(Exception):
    """Raised at the first Core contact: every binding check before it passed."""


def pin(version):
    return {"version": version,
            "image_index_digest": core_lane_bindings.reviewed_lane_binding(version).image_index_digest}


# (a) Rotation among reviewed Cores: a roll back to 2026.10.3, with 2026.11.0 as
# the rollback slot and no candidate under evaluation. Only the window changes.
ROTATED = {"current": pin("2026.10.3"), "candidate": None, "rollback": pin("2026.11.0")}
# Finding 1: the committed current with no Core candidate. HAMCP-406 empties the
# committed rollback, so this case pins a reviewed one to keep a two-slot window.
NULL_CANDIDATE = {"current": COMMITTED["core"]["current"], "candidate": None, "rollback": pin("2026.10.3")}
# (b)/(c): a brand-new Core as candidate.
WITH_NEW = {"current": pin("2026.11.0"), "candidate": {"version": NEW_VERSION, "image_index_digest": NEW_DIGEST},
            "rollback": pin("2026.10.3")}


@contextmanager
def window(core):
    """Point every consumer at a disposable root holding ``core`` as the window."""

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "ci").mkdir()
        (root / "tests" / "fixtures").mkdir(parents=True)
        value = yaml.safe_load((ROOT / "ci" / "support-window.yaml").read_text(encoding="utf-8"))
        value["core"] = core
        (root / "ci" / "support-window.yaml").write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")
        for fixture in (ROOT / "tests" / "fixtures").glob("core_*_lane_provenance.json"):
            shutil.copy2(fixture, root / "tests" / "fixtures" / fixture.name)
        (root / "tests" / "fixtures" / core_lane_bindings.provenance_name(NEW_VERSION)).write_text(
            json.dumps(NEW_PROVENANCE), encoding="utf-8")
        with patch.object(support_window, "ROOT", root), patch.object(lane, "ROOT", root):
            yield root


def dispatcher_statements():
    """The exact device-contract dispatch statements inside ``run_contracts``."""

    tree = ast.parse(CONTRACT_PATH.read_text(encoding="utf-8"))
    runner = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_contracts")
    found = []
    for node in ast.walk(runner):
        for field in ("body", "orelse", "finalbody"):
            statements = getattr(node, field, None)
            if not isinstance(statements, list):
                continue
            for index, statement in enumerate(statements):
                if (isinstance(statement, ast.Assign)
                        and ast.unparse(statement.value) == "_device_contract_phase(EXPECTED_HA_VERSION)"):
                    found.append(statements[index:index + 2])
    if len(found) != 1:
        raise AssertionError("expected exactly one device-contract dispatch")
    return found[0]


async def dispatch(version):
    """Execute the runner's own dispatch statements for ``version``."""

    statements = dispatcher_statements()
    function = ast.AsyncFunctionDef(
        name="dispatch", args=ast.arguments(posonlyargs=[], args=[ast.arg("rest"), ast.arg("websocket"),
                                                                  ast.arg("token")],
                                            kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=[*statements, ast.Return(ast.Name("phase", ast.Load()))], decorator_list=[], returns=None,
        type_params=[])
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    child, migration = AsyncMock(), AsyncMock()
    namespace = {"EXPECTED_HA_VERSION": version, "_device_contract_phase": contract._device_contract_phase,
                 "CHILD_CONTRACT_PHASE": contract.CHILD_CONTRACT_PHASE,
                 "_run_core_2026_9_child_contract": child, "_run_device_migration_contract": migration}
    exec(compile(module, str(CONTRACT_PATH), "exec"), namespace)
    try:
        phase = await namespace["dispatch"](object(), object(), "synthetic-token")
    finally:
        dispatch.calls = (child.await_count, migration.await_count)
    return phase


class ConsolidatedListTests(unittest.TestCase):
    def test_consumers_hold_no_local_core_version_list(self):
        for name in ("support_window.py", "real_ha_contract_tests.py", "core_registry_contract_lane.py",
                     "alarmo_inspection_contract_acceptance.py", "automation_baseline_contract_acceptance.py",
                     "entity_metadata_contract_acceptance.py"):
            source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
            literals = [node.value for node in ast.walk(ast.parse(source))
                        if isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and node.value in core_lane_bindings.REVIEWED_CORE_BINDINGS]
            with self.subTest(script=name):
                self.assertEqual(literals, [])
        for retired in ("CORE_2026_9_VERSIONS", "CORE_2026_10_VERSIONS", "CORE_CHILD_CONTRACT_VERSIONS",
                        "CORE_TEST_AUTHORITY_VERSIONS", "CORE_UPSTREAM_850_VERSIONS"):
            self.assertFalse(hasattr(contract, retired), retired)
        for retired in ("CORE_FIXTURES", "CORE_NAME_PARTS_VERSIONS", "CORE_TYPED_VERSIONS"):
            self.assertFalse(hasattr(lane, retired), retired)
        self.assertIs(support_window.core_lane_bindings, core_lane_bindings)
        self.assertIs(contract._core_lane_bindings(), core_lane_bindings)

    def test_every_lane_binding_matches_its_committed_provenance(self):
        # Read where the lane helper reads (``lane.ROOT``), so a reviewed binding
        # and its provenance record qualify together.
        for version, binding in core_lane_bindings.REVIEWED_CORE_BINDINGS.items():
            fixture = lane.ROOT / "tests" / "fixtures" / core_lane_bindings.provenance_name(version)
            with self.subTest(version=version):
                self.assertIs(core_lane_bindings.reviewed_core_binding(version), binding)
                if not binding.lane:
                    self.assertIsNone(core_lane_bindings.reviewed_lane_binding(version))
                    self.assertFalse(fixture.exists())
                    continue
                entry = json.loads(fixture.read_text(encoding="utf-8"))
                self.assertEqual((entry["version"], entry["image_index_digest"]),
                                 (version, binding.image_index_digest))
                self.assertEqual(lane.lane_entry(version), entry)

    def test_lookup_is_exact_and_malformed_bindings_fail_closed(self):
        for value in ("2026.10", "2026.10.*", "2026.10.1 ", " 2026.10.1", "v2026.10.1", "2026.10.01", "",
                      None, 2026.10, b"2026.10.1", ["2026.10.1"]):
            with self.subTest(value=value):
                self.assertIsNone(core_lane_bindings.reviewed_core_binding(value))
                self.assertIsNone(core_lane_bindings.reviewed_lane_binding(value))
        # HAMCP-437 (I2b): the child consumers are exactly ha-mcp 8.5.0 and 9.2.0. 8.4.3
        # was retired with the 2026.9.0-9.2 bindings and must stay refused.
        self.assertEqual(core_lane_bindings.CHILD_CONSUMERS, frozenset({"8.5.0", "9.2.0"}))
        for field, value in (("device_registry", "child_devices_v3"), ("child_consumer", "8.6.0"),
                             ("child_consumer", "8.4.3"), ("typed_operations", 1)):
            malformed = dataclasses.replace(NEW_BINDING, **{field: value})
            with self.subTest(field=field, value=value), patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS,
                                                                    {NEW_VERSION: malformed}):
                with self.assertRaisesRegex(ValueError, "^malformed reviewed Core binding$"):
                    core_lane_bindings.reviewed_core_binding(NEW_VERSION)
                with self.assertRaisesRegex(ValueError, "^malformed reviewed Core binding$"):
                    contract._device_contract_phase(NEW_VERSION)


class ExecutablePathTests(unittest.IsolatedAsyncioTestCase):
    """Every advertised slot runs the executable binding helpers and dispatcher."""

    async def assert_slot_executes(self, row):
        version, slot = row["ha_version"], row["support_slot"]
        binding = core_lane_bindings.reviewed_lane_binding(version)
        self.assertIs(row["alarmo"], True)
        # Disposable lane helpers.
        entry = lane.lane_entry(version)
        self.assertEqual(entry["image_index_digest"], binding.image_index_digest)
        self.assertEqual(entry["source_commit"], row["core_source_commit"])
        self.assertIs(lane.probe_profile_for(version),
                      CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE
                      if binding.device_registry == core_lane_bindings.CHILD_DEVICE_NAME_PARTS
                      else CHILD_DEVICE_PROBE_PROFILE)
        # Alarmo slot binding is exactly the advertised row.
        bound = alarmo.slot_binding(version)
        self.assertEqual((bound["slot"], bound["version"], bound["image"], bound["lane"]),
                         (slot, version, row["ha_image"], row["lane"]))
        # Contract runner: the advertising slot takes the only route that runs
        # Alarmo and baseline acceptance.
        self.assertIs(contract._alarmo_slot_required(version), True)
        self.assertEqual(contract._device_contract_phase(version), contract.CHILD_CONTRACT_PHASE)
        self.assertIs(contract._core_test_authority(version), True)
        self.assertIs(contract._expected_device_registry_schema(version),
                      contract.DeviceRegistrySchema.CHILD_DEVICE_NAME_PARTS
                      if binding.device_registry == core_lane_bindings.CHILD_DEVICE_NAME_PARTS
                      else contract.DeviceRegistrySchema.CHILD_DEVICES)
        self.assertEqual(await dispatch(version), contract.CHILD_CONTRACT_PHASE)
        self.assertEqual(dispatch.calls, (1, 0))
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            local = SimpleNamespace(ha_url="http://127.0.0.1:8123")
            # CI-only test authority signs the exact lane entry before runtime use.
            runtime = SimpleNamespace(configure=Mock(side_effect=Boundary))
            with self.assertRaises(Boundary):
                await lane.configure_with_test_authority(runtime, local, cache_path=directory / "core.json",
                                                         expected_image=row["ha_image"], core_version=version)
            # Alarmo acceptance reaches the disposable Core only after every binding check.
            profile = json.loads((alarmo.FIXTURES / "alarmo_profile.json").read_text(encoding="utf-8"))
            receipt = directory / "fixture.json"
            receipt.write_text(json.dumps({"fixture": "synthetic-alarmo-inspection-v1",
                                           "alarmo_source": alarmo.COMMIT,
                                           "archive_sha256": profile["archive_sha256"]}), encoding="utf-8")
            existing = SimpleNamespace(current_observation=SimpleNamespace(version=version),
                                       acquire=Mock(side_effect=Boundary))
            with self.assertRaises(Boundary):
                await alarmo.run_disposable(local, existing, fixture_receipt=receipt,
                                            expected_image=row["ha_image"], core_version=version)
            existing.acquire.assert_called_once()
            # Automation-baseline acceptance stops at its first Core client.
            image = directory / "image.json"
            image.write_text(json.dumps({"result": "PASS", "index": binding.image_index_digest,
                                         "core_version": version, "support_slot": slot}), encoding="utf-8")
            environ = {**os.environ, "HA_CONTRACT_LANE": row["lane"], "REAL_HA_ALARMO_IMAGE_RESULT": str(image)}
            with patch.dict(os.environ, environ, clear=True), \
                    patch("ha_mcp_engineering.clients.HomeAssistantWebSocketClient", side_effect=Boundary) as client:
                with self.assertRaises(Boundary):
                    await baseline.run_disposable(local, expected_image=row["ha_image"], core_version=version)
                client.assert_called_once_with(local)
                other = next(s for s in support_window.SLOTS if s != slot)
                image.write_text(json.dumps({"result": "PASS", "index": binding.image_index_digest,
                                             "core_version": version, "support_slot": other}), encoding="utf-8")
                with self.assertRaises(AssertionError):
                    await baseline.run_disposable(local, expected_image=row["ha_image"], core_version=version)
                client.assert_called_once()
            # HAMCP-179 entity metadata acceptance also stops at its first Core client.
            image.write_text(json.dumps({"result": "PASS", "index": binding.image_index_digest,
                                         "core_version": version, "support_slot": slot}), encoding="utf-8")
            environ["REAL_HA_ENTITY_METADATA_RESULT"] = str(directory / "entity-metadata.json")
            with patch.dict(os.environ, environ, clear=True), \
                    patch("ha_mcp_engineering.clients.HomeAssistantWebSocketClient", side_effect=Boundary) as client:
                with self.assertRaises(Boundary):
                    await entity_metadata.run_disposable(local, expected_image=row["ha_image"], core_version=version)
                client.assert_called_once_with(local)
                image.write_text(json.dumps({"result": "PASS", "index": binding.image_index_digest,
                                             "core_version": version, "support_slot": other}), encoding="utf-8")
                with self.assertRaises(AssertionError):
                    await entity_metadata.run_disposable(local, expected_image=row["ha_image"], core_version=version)
                client.assert_called_once()
            self.assertFalse((directory / "entity-metadata.json").exists())

    async def assert_window_executes(self, slots):
        loaded = support_window.load()
        self.assertEqual(support_window.core_slots(loaded, support_window.SLOTS), slots)
        for tier in ("pr", "full"):
            rows = support_window.real_ha_matrix(loaded, tier)["include"]
            self.assertEqual([r["support_slot"] for r in rows],
                             [s for s in slots if s in support_window.TIERS[tier]])
            for row in rows:
                with self.subTest(tier=tier, slot=row["support_slot"]):
                    await self.assert_slot_executes(row)

    async def test_committed_window_executes_every_advertised_slot(self):
        with window(COMMITTED["core"]):
            await self.assert_window_executes(support_window.core_slots(COMMITTED, support_window.SLOTS))

    async def test_null_candidate_executes_current_and_rollback_only(self):
        with window(NULL_CANDIDATE):
            await self.assert_window_executes(("current", "rollback"))
            rows = support_window.real_ha_matrix(support_window.load(), "pr")["include"]
            self.assertEqual([r["support_slot"] for r in rows], ["current"])
            former = COMMITTED["core"]["candidate"]
            if former is not None:
                with self.assertRaisesRegex(ValueError, "exact support-window Core slot"):
                    alarmo.slot_binding(former["version"])
                self.assertIs(contract._alarmo_slot_required(former["version"]), False)

    def test_null_candidate_command_line_advertises_no_candidate_core_job(self):
        with window(NULL_CANDIDATE) as root:
            # The add-on matrix reuses the acceptance scripts' own pairing authority.
            shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            for event, slots in (("pull_request", ["current"]), ("schedule", ["current", "rollback"])):
                output = root / ("github-output-" + event)
                with self.subTest(event=event):
                    result = subprocess.run([sys.executable, str(root / "scripts" / "support_window.py"),
                                             "--event", event, "--github-output", str(output)],
                                            cwd=root, capture_output=True, text=True, timeout=120)
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                    outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
                    rows = json.loads(outputs["real_ha"])["include"]
                    self.assertEqual([r["support_slot"] for r in rows], slots)
                    self.assertTrue(all(r["alarmo"] is True for r in rows))
                    if COMMITTED["core"]["candidate"] is not None:
                        self.assertNotIn(COMMITTED["core"]["candidate"]["version"], {r["ha_version"] for r in rows})
                    self.assertEqual(json.loads(result.stdout)["real_ha"]["include"], rows)

    async def test_a_rotation_among_reviewed_cores_executes_without_code_edits(self):
        before = dict(core_lane_bindings.REVIEWED_CORE_BINDINGS)
        with window(ROTATED):
            await self.assert_window_executes(("current", "rollback"))
            self.assertEqual(alarmo.slot_binding("2026.10.3")["slot"], "current")
            self.assertEqual(alarmo.slot_binding("2026.11.0")["slot"], "rollback")
            # A reviewed Core outside the window (synthetic, as a dropped rollback
            # would be): no Alarmo binding or requirement remains.
            with patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS, {NEW_VERSION: NEW_BINDING}):
                with self.assertRaisesRegex(ValueError, "exact support-window Core slot"):
                    alarmo.slot_binding(NEW_VERSION)
                self.assertIs(contract._alarmo_slot_required(NEW_VERSION), False)
        self.assertEqual(core_lane_bindings.REVIEWED_CORE_BINDINGS, before)

    async def test_b_unreviewed_core_is_refused_and_never_dispatched(self):
        self.assertIsNone(core_lane_bindings.reviewed_core_binding(NEW_VERSION))
        with window(WITH_NEW):
            with self.assertRaisesRegex(support_window.Refusal, "^core_candidate_binding_unreviewed$"):
                support_window.load()
            for version in (NEW_VERSION, "2026.11.0", "2026.10.3"):
                with self.subTest(version=version):
                    with self.assertRaisesRegex(ValueError, "exact support-window Core slot"):
                        alarmo.slot_binding(version)
                    with self.assertRaisesRegex(support_window.Refusal, "^core_candidate_binding_unreviewed$"):
                        contract._device_contract_phase(version)
                    with self.assertRaisesRegex(support_window.Refusal, "^core_candidate_binding_unreviewed$"):
                        await dispatch(version)
                    self.assertEqual(dispatch.calls, (0, 0))
            with self.assertRaisesRegex(ValueError, "^unknown disposable Core release$"):
                lane.lane_entry(NEW_VERSION)

    async def test_c_new_core_executes_once_its_binding_is_in_the_reviewed_list(self):
        with window(WITH_NEW), patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS, {NEW_VERSION: NEW_BINDING}):
            await self.assert_window_executes(support_window.SLOTS)
            row = support_window.real_ha_matrix(support_window.load(), "pr")["include"][1]
            self.assertEqual((row["support_slot"], row["ha_version"], row["core_source_commit"]),
                             ("candidate", NEW_VERSION, "d" * 40))
        # The fixture binding was added for the test only.
        self.assertIsNone(core_lane_bindings.reviewed_core_binding(NEW_VERSION))


def required_qualification_suite():
    """Every required test module that held a Core version list or fixed
    unknown-version control before HAMCP-159 R2, now derived from the reviewed list."""

    import test_core_update_continuity
    import test_real_ha_contract_gate
    import test_support_window

    loader = unittest.TestLoader()
    return unittest.TestSuite([loader.loadTestsFromModule(test_real_ha_contract_gate),
                               loader.loadTestsFromModule(test_support_window),
                               loader.loadTestsFromModule(test_core_update_continuity),
                               loader.loadTestsFromTestCase(ConsolidatedListTests)])


def with_reviewed_entry(source, version, binding):
    """``core_lane_bindings.py`` source with exactly one more reviewed entry."""

    anchor = "REVIEWED_CORE_BINDINGS = {\n"
    assert source.count(anchor) == 1
    entry = (f'    "{version}": CoreBinding("{binding.image_index_digest}",\n'
             f'                             {binding.device_registry.upper()}, {binding.typed_operations},'
             f' "{binding.child_consumer}"),\n')
    return source.replace(anchor, anchor + entry)


class ReviewedBindingAdditionTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-159 R2: one reviewed binding is the only edit a brand-new Core needs.

    Its lane provenance record (the data ``lane_entry`` reads by name, written by
    the lane provenance process) accompanies it; no test, script or other list
    changes. Removing the entry again refuses before any coverage or dispatch.
    """

    def run_required_suite(self):
        result = unittest.TestResult()
        suite = required_qualification_suite()
        expected = suite.countTestCases()
        suite.run(result)
        failures = [(str(test), trace.splitlines()[-1]) for test, trace in result.failures + result.errors]
        self.assertEqual(failures, [])
        self.assertEqual((result.testsRun, len(result.skipped)), (expected, 0))
        self.assertGreater(expected, 0)

    def test_required_gate_tests_pass_with_one_added_binding_and_refuse_once_removed(self):
        self.assertNotIn(NEW_VERSION, core_bindings.reviewed_versions())
        # Added: the committed window is unchanged; the binding is only reviewed.
        with window(COMMITTED["core"]), patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS,
                                                   {NEW_VERSION: NEW_BINDING}):
            self.assertIn(NEW_VERSION, core_bindings.reviewed_versions())
            self.assertIn(NEW_VERSION, core_bindings.lane_versions())
            self.assertNotIn(NEW_VERSION, core_bindings.unreviewed_versions())
            self.run_required_suite()
            self.assertEqual(lane.lane_entry(NEW_VERSION)["image_index_digest"], NEW_DIGEST)
            self.assertEqual(contract._device_contract_phase(NEW_VERSION), contract.CHILD_CONTRACT_PHASE)
        # Removed: the version is back to an unknown-version control (the same
        # suite runs unpatched in the ordinary discovery).
        self.assertIsNone(core_lane_bindings.reviewed_core_binding(NEW_VERSION))
        self.assertNotIn(NEW_VERSION, core_bindings.reviewed_versions())
        self.assertIn(NEW_VERSION, core_bindings.unreviewed_versions())
        self.assertEqual(contract._device_contract_phase(NEW_VERSION), contract.MIGRATION_CONTRACT_PHASE)

    async def test_added_binding_qualifies_and_dispatches_then_removal_refuses_first(self):
        with window(WITH_NEW):
            with patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS, {NEW_VERSION: NEW_BINDING}):
                loaded = support_window.load()
                rows = support_window.real_ha_matrix(loaded, "pr")["include"]
                self.assertEqual([(r["support_slot"], r["ha_version"], r["alarmo"]) for r in rows],
                                 [("current", "2026.11.0", True), ("candidate", NEW_VERSION, True)])
                self.assertEqual(alarmo.slot_binding(NEW_VERSION)["slot"], "candidate")
                self.assertEqual(await dispatch(NEW_VERSION), contract.CHILD_CONTRACT_PHASE)
                self.assertEqual(dispatch.calls, (1, 0))
            # The same window after the entry is removed: refused at window
            # validation, so no matrix (coverage) and no dispatch exist.
            self.assertIsNone(core_lane_bindings.reviewed_core_binding(NEW_VERSION))
            for refused in (support_window.load, lambda: contract._device_contract_phase(NEW_VERSION),
                            lambda: alarmo.slot_binding(NEW_VERSION)):
                with self.subTest(refused=refused), self.assertRaises((support_window.Refusal, ValueError)) as caught:
                    refused()
                if isinstance(caught.exception, support_window.Refusal):
                    self.assertEqual(str(caught.exception), "core_candidate_binding_unreviewed")
            with self.assertRaisesRegex(support_window.Refusal, "^core_candidate_binding_unreviewed$"):
                await dispatch(NEW_VERSION)
            self.assertEqual(dispatch.calls, (0, 0))
            with self.assertRaisesRegex(ValueError, "^unknown disposable Core release$"):
                lane.lane_entry(NEW_VERSION)

    def test_ci_matrix_command_follows_one_file_entry_both_ways(self):
        source = (ROOT / "scripts" / "core_lane_bindings.py").read_text(encoding="utf-8")
        with window(WITH_NEW) as root:
            shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
            bindings = root / "scripts" / "core_lane_bindings.py"

            def command(name):
                output = root / ("github-output-" + name)
                result = subprocess.run([sys.executable, str(root / "scripts" / "support_window.py"),
                                         "--event", "pull_request", "--github-output", str(output)],
                                        cwd=root, capture_output=True, text=True, timeout=120)
                return result, output

            # Added: one reviewed entry is the only source change.
            bindings.write_text(with_reviewed_entry(source, NEW_VERSION, NEW_BINDING), encoding="utf-8")
            result, output = command("added")
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
            rows = json.loads(outputs["real_ha"])["include"]
            self.assertEqual([(r["support_slot"], r["ha_version"], r["alarmo"]) for r in rows],
                             [("current", "2026.11.0", True), ("candidate", NEW_VERSION, True)])
            self.assertEqual(rows[1]["ha_image"], "ghcr.io/home-assistant/home-assistant:" + NEW_VERSION + "@" + NEW_DIGEST)
            # Removed: the committed list again; refused before any output.
            bindings.write_text(source, encoding="utf-8")
            result, output = command("removed")
            self.assertEqual((result.returncode, result.stdout),
                             (1, ""))
            self.assertEqual(result.stderr, "Support window refused: core_candidate_binding_unreviewed\n")
            self.assertFalse(output.exists())


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    """The dispatcher cannot route an Alarmo-advertising slot around Alarmo."""

    def test_dispatch_is_the_only_route_to_either_device_contract(self):
        statements = dispatcher_statements()
        self.assertEqual(ast.unparse(statements[0]), "phase = _device_contract_phase(EXPECTED_HA_VERSION)")
        branch = statements[1]
        self.assertIsInstance(branch, ast.If)
        self.assertEqual(ast.unparse(branch.test), "phase == CHILD_CONTRACT_PHASE")
        self.assertEqual([ast.unparse(s) for s in branch.body],
                         ["await _run_core_2026_9_child_contract(websocket, token)"])
        self.assertEqual([ast.unparse(s) for s in branch.orelse],
                         ["await _run_device_migration_contract(rest, websocket, token)"])
        tree = ast.parse(CONTRACT_PATH.read_text(encoding="utf-8"))
        calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
        for name in ("_run_core_2026_9_child_contract", "_run_device_migration_contract", "_device_contract_phase"):
            self.assertEqual(calls.count(name), 1, name)
        # Alarmo and baseline acceptance run only inside the child contract.
        functions = {node.name: node for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for name, function in functions.items():
            invoked = {ast.unparse(node.func) for node in ast.walk(function) if isinstance(node, ast.Call)}
            if invoked & {"run_disposable", "run_baseline"}:
                self.assertEqual(name, "_run_core_2026_9_child_contract")

    def test_alarmo_advertisement_takes_precedence_over_every_other_route(self):
        # Even a version with no binding is routed to the child contract (which
        # then fails closed) if any slot advertises Alarmo for it.
        with patch.object(contract, "_alarmo_slot_required", return_value=True), \
                patch.object(contract, "_core_binding", return_value=None):
            self.assertEqual(contract._device_contract_phase("2099.1.0"), contract.CHILD_CONTRACT_PHASE)
        with patch.object(contract, "_alarmo_slot_required", return_value=False), \
                patch.object(contract, "_core_binding", return_value=None):
            self.assertEqual(contract._device_contract_phase("2099.1.0"), contract.MIGRATION_CONTRACT_PHASE)
        # Versions outside the window and the list (e.g. the latest-stable early
        # warning) keep the pre-existing migration route.
        for version in ("2026.7.2", "2026.8.1", *core_bindings.unreviewed_versions(), NEW_VERSION):
            with self.subTest(version=version):
                self.assertEqual(contract._device_contract_phase(version), contract.MIGRATION_CONTRACT_PHASE)

    async def test_every_advertised_row_dispatches_to_the_child_contract(self):
        for core in (COMMITTED["core"], NULL_CANDIDATE, ROTATED):
            with window(core):
                for row in support_window.real_ha_matrix(support_window.load(), "full")["include"]:
                    with self.subTest(core=core, slot=row["support_slot"]):
                        self.assertIs(row["alarmo"], True)
                        self.assertEqual(await dispatch(row["ha_version"]), contract.CHILD_CONTRACT_PHASE)
                        self.assertEqual(dispatch.calls, (1, 0))

    async def test_binding_removed_after_validation_fails_closed(self):
        version = COMMITTED["core"]["current"]["version"]
        with patch.dict(core_lane_bindings.REVIEWED_CORE_BINDINGS):
            del core_lane_bindings.REVIEWED_CORE_BINDINGS[version]
            with self.assertRaisesRegex(support_window.Refusal, "^core_current_binding_unreviewed$"):
                await dispatch(version)
            self.assertEqual(dispatch.calls, (0, 0))
        # The child contract itself refuses a version with no reviewed binding
        # before any Core read.
        websocket = SimpleNamespace(command=AsyncMock())
        with patch.object(contract, "EXPECTED_HA_VERSION", "2099.1.0"), self.assertRaises(Exception) as caught:
            await contract._run_core_2026_9_child_contract(websocket, "synthetic-token")
        self.assertNotIsInstance(caught.exception, AttributeError)
        websocket.command.assert_not_awaited()


class HttpStorageBindingTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the actual projection assertions without Docker or Core."""

    async def check_store(self, version, projection):
        with patch.dict(os.environ, {"CORE_EVIDENCE_CONTEXT": ""}), \
                patch.object(contract, "EXPECTED_HA_VERSION", version), \
                patch.object(contract, "_docker_command", AsyncMock(return_value=json.dumps(projection))):
            await contract._assert_http_configuration_contract()

    async def test_exact_http_storage_versions_and_cross_version_refusal(self):
        versions = {**{v: 2 for v in core_lane_bindings.REVIEWED_CORE_BINDINGS}, "2026.11.0": 3, "2026.11.3": 3, "2026.12.0": 3, "2026.12.1": 3, "2026.12.2": 3, "2026.12.3": 3, "2026.12.4": 3}
        for version, expected in versions.items():
            projection = {"version": expected, "has_yaml_migration_done": True,
                          "yaml_migration_done": True, "has_pending": True, "pending": None,
                          "has_stable": True, "stable_server_port": 8123, "stable_error": None}
            with self.subTest(version=version):
                await self.check_store(version, projection)
                with self.assertRaises(AssertionError):
                    await self.check_store(version, {**projection, "version": 2 if expected == 3 else 3})
        # HAMCP-437 (I2b): the retired 2026.8.x Cores have no binding and are now
        # refused for every storage version, as is any other unbound Core.
        for version in ("2026.8.0", "2026.8.1", "2099.1.0"):
            for stored_version in (1, 2, 3):
                projection = {"version": stored_version, "has_yaml_migration_done": True,
                              "yaml_migration_done": True, "has_pending": True, "pending": None,
                              "has_stable": True, "stable_server_port": 8123, "stable_error": None}
                with self.subTest(version=version, stored=stored_version), \
                        self.assertRaises(AssertionError):
                    await self.check_store(version, projection)

    async def test_new_version_preserves_every_other_migration_assertion(self):
        projection = {"version": 3, "has_yaml_migration_done": True,
                      "yaml_migration_done": True, "has_pending": True, "pending": None,
                      "has_stable": True, "stable_server_port": 8123, "stable_error": None}
        changes = {"has_yaml_migration_done": False, "yaml_migration_done": False,
                   "has_pending": False, "pending": {}, "has_stable": False,
                   "stable_server_port": 8124, "stable_error": "synthetic_error"}
        for key, wrong in changes.items():
            with self.subTest(field=key), self.assertRaises(AssertionError):
                await self.check_store("2026.11.0", {**projection, key: wrong})

    async def test_unreviewed_release_has_no_http_storage_authority(self):
        with self.assertRaises(AssertionError):
            await self.check_store(NEW_VERSION, {"version": 3})


if __name__ == "__main__":
    unittest.main()
