"""Built-image import closure and repository-wide F3 import boundaries."""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
RUNTIME = BETA_DIR / "ha_mcp_engineering"
sys.path.insert(0, str(BETA_DIR))

ALLOWED_EXPLICIT_F3_IMPORTS = {
    "f3_contracts/operation_adapter.py",
    "tests/f3_synthetic_adapter.py",
    "tests/test_beta34_automation_verification.py",
    "tests/test_beta39_execution_authority.py",
    "tests/test_beta39_obligation_governance.py",
    "tests/test_beta49_helper_obligation_target_scope.py",
    "tests/test_beta50_helper_production_target_scope.py",
    "tests/test_beta52_helper_label_target_scope.py",
    "tests/support/replay_hamcp089_beta52_production_path.py",
    "tests/test_beta53_helper_registry_deduplication.py",
    "tests/test_beta54_owner_authoritative_execution.py",
    "tests/test_f3_adapter_core.py",
    "tests/test_f3_contract.py",
    "tests/test_f3_dashboard_executor_conformance.py",
    "tests/test_f3_execution_persistence.py",
    "tests/test_f3_fault_injection.py",
    "tests/test_ha_core_2026_9_integration.py",
    "tests/test_f3_lock_manager.py",
    "tests/test_hamcp135_governed_rollback.py",
    "tests/test_hamcp069a_entity_metadata_adapter.py",
    # HAMCP-181 PR2: shared-executor no-send declaration and T2 outcomes.
    "tests/test_hamcp181_proven_no_call_producers.py",
    "tests/test_hamcp181_terminal_outcome_t2.py",
    "tests/test_hamcp183_entity_registry_error_truth.py",
    "tests/test_hamcp189_authority_cancel.py",
    "tests/test_hamcp189_expired_pre_intent_deadline.py",
    "tests/test_hamcp189_expired_unclaimed_declaration.py",
    "tests/test_hamcp192_observing_fix.py",
    # HAMCP-249: pre-dispatch refusal reasons (executor faults, lock errors,
    # and the restated execution-record bounds pinned to f3/models.py).
    "tests/test_hamcp249_pre_dispatch_reasons.py",
    # HAMCP-252: sun condition steps through the durable executor (exact
    # readback, mismatch, and pre-approval refusal with its location).
    "tests/test_hamcp252_sun_condition_verification.py",
    # HAMCP-145: input_select option lock-mode coverage.
    "tests/test_hamcp145_input_select_option.py",
    # HAMCP-274: input_select relevance lock modes and the coarse fence.
    "tests/test_hamcp274_input_select_relevance.py",
    # HAMCP-274: records the exact beta.58 lock graph beside its v1 fixtures.
    "scripts/generate_hamcp274_beta58_input_select_v1_fixture.py",
    # HAMCP-285: input_boolean v14 lock modes, the coarse fence, the medium
    # helper policy family, and the F3 service harness.
    "tests/hamcp285_fixtures.py",
    "tests/test_hamcp285_evidence_labels.py",
    # HAMCP-285 R1-H1: group-member hold lock modes and the coarse fence.
    "tests/test_hamcp285_group_membership_hold.py",
    # HAMCP-285: records the exact beta.59 lock graph beside its v13 fixtures.
    "scripts/generate_hamcp285_beta59_input_boolean_v13_fixture.py",
    # HAMCP-271: configuration final-read outcomes (NormalizedOperationOutcome).
    "tests/test_hamcp271_stranded_children.py",
    # HAMCP-276: Core dispatch authority refusals across every F3 identity.
    "tests/test_hamcp276_dispatch_authority.py",
    "tests/test_f3_tokenless_lock_recovery.py",
    # HAMCP-319: 9.1.0 typed power/fan/helper rows through the shared
    # executor (verified readback and rollback-record non-redispatch).
    "tests/test_hamcp319_typed_writes.py",
    # HAMCP-379: recovery containment for the four typed write families
    # (claim bound, bookkeeping limits and pure-read checks on f3 records).
    "tests/test_hamcp379_recovery_containment.py",
    "tests/fixtures/f3_lock_recovery/generate.py",
    "tests/f3_configuration_fixtures.py",
    "tests/test_f3_configuration_identity.py",
    "tests/test_f3_configuration_lifecycle.py",
    "tests/test_f3_configuration_resources.py",
    "tests/test_f3_configuration_sequence.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/adapter.py",
    # HAMCP-329/298: the created-object (scene create, created delete) adapter.
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/created_objects.py",
    # HAMCP-155: the configuration delete strategy and adapter.
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/delete.py",
    # HAMCP-232: the config-entry helper-options strategy.
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/helper_options.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/locks.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/models.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/outcomes.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/sequence.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3_configuration/strategies.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3/operational_adapter.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3/operational_locks.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3/operational_models.py",
    "hass_mcp_engineering_beta/ha_mcp_engineering/f3/operational_strategies.py",
    "tests/f3_operational_fixtures.py",
    "tests/test_f3_operational_adapter.py",
    "tests/test_f3_orphan_child_recovery.py",
    "tests/test_f3_operational_invariants.py",
    "tests/test_f3_operational_recovery.py",
    "tests/test_f3_packaging_boundaries.py",
    "tests/test_typed_fan.py",
    "tests/test_typed_fan_review.py",
    "tests/test_typed_power.py",
    "tests/test_typed_helper_value.py",  # HAMCP-311: mirrors test_typed_power
    "tests/test_hamcp297_device_configuration.py",  # HAMCP-297: f3 lock contracts and models
    "tests/test_hamcp346_storage_helper_edits.py",  # HAMCP-346: f3 lock contracts and models
    "tests/test_hamcp603_input_text_state_readback.py",  # HAMCP-603 PR4: f3 runtime audited gateway
    "tests/test_trigger_condition_verification.py",
    "tests/test_configuration_reverification.py",
    "tests/test_f3_runtime_integration.py",
    "tests/test_hamcp644_backup_rejection.py",  # HAMCP-644: f3 operational models and strategies
    "tests/test_hamcp644_catalog_gate.py",  # HAMCP-644: f3 operational strategies
    "tests/test_hamcp644_pre_upgrade_plans.py",  # HAMCP-644: f3 operational adapter
    "tests/test_hamcp644_restart_start_evidence.py",  # HAMCP-644: f3 operational strategies
    "tests/test_hamcp641_native_dashboard_save.py",  # HAMCP-641: f3 identifier validation of the save operation
    "tests/test_hamcp713_backup_predispatch_reads.py",  # HAMCP-713: f3 contracts and operational models
    "tests/test_hamcp712_reload_lock_key_case.py",  # HAMCP-712: f3 lock keys and operational models
    "tests/test_hamcp752_prompt_verification.py",  # HAMCP-752: f3 event bound and operational adapter id
    "tests/test_hamcp809_addon_state_f3.py",  # HAMCP-809: f3 operational models for add-on start/stop/self-restart
    "tests/test_hamcp809_addon_update_f3.py",  # HAMCP-809: f3 locks and operational models for add-on update
    "tests/test_hamcp809_addon_options_f3.py",  # HAMCP-809: f3 locks, strategy and operational models for add-on options
    "scripts/generate_hamcp789_beta24_full_record_fixture.py",  # HAMCP-789: runs the shipped beta.24 f3 writer
    "tests/test_hamcp789_audit_wait.py",  # HAMCP-789: f3 record models and store
    "tests/test_hamcp789_beta24_full_records.py",  # HAMCP-789: f3 event bound
    "tests/test_hamcp789_event_bound_settle.py",  # HAMCP-789: f3 record models and store
    "tests/test_hamcp789_trim.py",  # HAMCP-789: f3 record models and trim
    "tests/test_hamcp789_unrecorded_row.py",  # HAMCP-789: f3 record models, lock store and event bound
    "scripts/generate_hamcp797_beta24_hold_fixture.py",  # HAMCP-797: runs the shipped beta.24 f3 writer
    "tests/test_hamcp797_admin_generation.py",  # HAMCP-797: f3 lock error
    "tests/test_hamcp797_audit_wait_intent.py",  # HAMCP-797: f3 event bound
    "tests/test_hamcp797_claimed_later_step.py",  # HAMCP-797: f3 record and lock stores
    "tests/test_hamcp797_cut_off_publication.py",  # HAMCP-797: f3 executor and lock error
    "tests/test_hamcp797_damaged_sibling.py",  # HAMCP-797: f3 record store error
    "tests/test_hamcp797_ended_parent_rules.py",  # HAMCP-797: f3 lock error
    "tests/test_hamcp797_intent_expiry.py",  # HAMCP-797: f3 executor
    "tests/test_hamcp797_lost_record_readiness.py",  # HAMCP-797: f3 record store errors
    "tests/test_hamcp797_downgrade_inventory.py",  # HAMCP-797: f3 executor timing
    "tests/test_hamcp797_missing_plan_passes.py",  # HAMCP-797: f3 record times
    "tests/test_hamcp797_never_sent.py",  # HAMCP-797: f3 executor timing
    "tests/test_hamcp797_obligation_scan.py",  # HAMCP-797: f3 lock and record store errors
    "tests/test_hamcp797_release_audit.py",  # HAMCP-797: f3 lock error
    "tests/test_hamcp797_terminal_event_delivery.py",  # HAMCP-789: event bound
    "tests/test_hamcp797_terminal_parent_holds.py",  # HAMCP-797: f3 lock error
    "tests/test_hamcp797_two_duties.py",  # HAMCP-797: f3 lock error
    "tests/test_hamcp797_unpromoted_hold.py",  # HAMCP-797: f3 record store
    "tests/test_hamcp797_unrecorded_release.py",  # HAMCP-797: f3 record and lock stores
    "tests/test_hamcp797_version_change.py",  # HAMCP-888: f3 record store error
    "tests/test_hamcp797_window_guards.py",  # HAMCP-797: f3 store errors and models
    "tests/test_hamcp797_window_limits.py",  # HAMCP-797: f3 record store and models
    "tests/test_hamcp797_window_recovery.py",  # HAMCP-797: f3 executor and record store
    "tests/test_hamcp848_lock_store_unreadable.py",  # HAMCP-848: f3 executor
    "tests/test_hamcp878_exact_hold_release.py",  # HAMCP-878: f3 lock store and records
    "tests/test_hamcp878_records_a_lock_needs.py",  # HAMCP-878: f3 lock and record store errors
    "tests/test_hamcp878_release_without_plan.py",  # HAMCP-878: f3 lock store errors
    "tests/test_hamcp860_native_addon_restart.py",  # HAMCP-860: f3 event bound and recovery claims
    "tests/test_hamcp879_damaged_record_start.py",  # HAMCP-879: f3 lock and record store errors
    "tests/test_hamcp880_unsent_lock_of_an_operation.py",  # HAMCP-880: f3 executor and locks
    "tests/test_hamcp777_release_is_stored.py",  # HAMCP-777: f3 lock store and its write errors
    "tests/test_hamcp777_server_starts.py",  # HAMCP-777: f3 operational adapter only
    "tests/test_hamcp777_set_aside_locks.py",  # HAMCP-777: locks of a set-aside change
    "tests/test_hamcp777_set_aside_steps.py",  # HAMCP-777: steps of a set-aside change
    "tests/test_hamcp892_owed_release_entry.py",  # HAMCP-892: f3 lock and record store errors
    "tests/test_hamcp695_config_entry_read_lease.py",  # HAMCP-695: f3.contracts.OperationTarget for the 40 reviewed F3 identities
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def _source_module_names() -> set[str]:
    names = {"ha_mcp_engineering"}
    for path in RUNTIME.rglob("*.py"):
        relative = path.relative_to(RUNTIME)
        if relative.name == "__init__.py":
            if relative.parent != Path("."):
                names.add(
                    "ha_mcp_engineering."
                    + ".".join(relative.parent.parts)
                )
        else:
            names.add(
                "ha_mcp_engineering."
                + ".".join(relative.with_suffix("").parts)
            )
    return names


_IMPORT_CLOSURE_SCRIPT = textwrap.dedent(
    """
    import importlib
    import json
    from pathlib import Path
    import pkgutil
    import sys

    forbidden_root = Path(sys.argv[1]).resolve()
    # The isolated image tree and the interpreter's own prefix may
    # sit inside the checkout when scratch lives in .artifacts/;
    # they are not repository source. The checkout root itself, or
    # any ancestor of it, is never exempt. In-checkout exemptions must
    # stay under .artifacts; an interpreter prefix overlapping BETA_DIR or
    # other source must not hide repository imports (R318-01).
    scratch_root = forbidden_root / ".artifacts"
    exempt = [
        root
        for root in {
            Path(sys.argv[2]).resolve(),
            Path(sys.prefix).resolve(),
            Path(sys.exec_prefix).resolve(),
        }
        if root != forbidden_root and root not in forbidden_root.parents
        and (forbidden_root not in root.parents
             or root == scratch_root or scratch_root in root.parents)
    ]
    for entry in sys.path:
        resolved = Path(entry or Path.cwd()).resolve()
        if any(
            resolved == root or root in resolved.parents
            for root in exempt
        ):
            continue
        if resolved == forbidden_root or forbidden_root in resolved.parents:
            raise AssertionError(f"repository path leaked into sys.path: {resolved}")

    import ha_mcp_engineering
    names = {"ha_mcp_engineering"}
    names.update(
        item.name
        for item in pkgutil.walk_packages(
            ha_mcp_engineering.__path__,
            ha_mcp_engineering.__name__ + ".",
        )
    )
    for name in sorted(names):
        importlib.import_module(name)
    importlib.import_module("ha_mcp_engineering.f3.contracts")

    forbidden_modules = sorted(
        name
        for name in sys.modules
        if name == "f3_contracts"
        or name.startswith("f3_contracts.")
        or name == "tests"
        or name.startswith("tests.")
        or name == "f3_dashboard"
        or name.startswith("f3_dashboard.")
    )
    if forbidden_modules:
        raise AssertionError(
            f"repository-only modules imported: {forbidden_modules}"
        )
    print(json.dumps(sorted(names)))
    """
)


def _run_import_closure(isolated, python_path, working):
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONHOME", "PYTHONPATH"}
    }
    environment["PYTHONPATH"] = os.pathsep.join(str(path) for path in python_path)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-P", "-c", _IMPORT_CLOSURE_SCRIPT, str(ROOT), str(isolated)],
        cwd=working,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )


class BuiltImageImportClosureTests(unittest.TestCase):
    def test_every_shipped_module_imports_without_repository_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            image_app = isolated / "app"
            working = isolated / "working"
            shutil.copytree(RUNTIME, image_app / "ha_mcp_engineering")
            working.mkdir()

            completed = _run_import_closure(isolated, [image_app], working)
            self.assertEqual(
                completed.returncode,
                0,
                msg=f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
            )
            imported = set(json.loads(completed.stdout))
            self.assertEqual(imported, _source_module_names())
            self.assertIn("ha_mcp_engineering.f3.contracts", imported)
            self.assertIn(
                "ha_mcp_engineering.f3_configuration.adapter", imported
            )
            self.assertIn(
                "ha_mcp_engineering.f3.operational_adapter", imported
            )
            self.assertFalse((image_app / "f3_contracts").exists())
            self.assertFalse((image_app / "f3_dashboard").exists())

    def test_repository_paths_on_sys_path_are_still_refused(self):
        # The isolated-tree and interpreter-prefix exemptions must not hide a
        # leaked checkout root or repository source directory.
        with tempfile.TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            image_app = isolated / "app"
            working = isolated / "working"
            shutil.copytree(RUNTIME, image_app / "ha_mcp_engineering")
            working.mkdir()
            for leaked in (ROOT, BETA_DIR):
                with self.subTest(leaked=leaked.relative_to(ROOT).as_posix()):
                    completed = _run_import_closure(
                        isolated, [image_app, leaked], working
                    )
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn(
                        f"repository path leaked into sys.path: {leaked.resolve()}",
                        completed.stderr,
                    )

    def test_every_declared_architecture_uses_the_same_package_copy(self):
        config = yaml.safe_load(
            (BETA_DIR / "config.yaml").read_text(encoding="utf-8")
        )
        self.assertEqual(config["arch"], ["amd64", "aarch64"])
        dockerfile = (BETA_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(
            dockerfile.count(
                "COPY ha_mcp_engineering ./ha_mcp_engineering"
            ),
            1,
        )
        self.assertNotIn("TARGETARCH", dockerfile)
        with tempfile.TemporaryDirectory() as temporary:
            copies = {}
            for architecture in config["arch"]:
                target = Path(temporary) / architecture / "ha_mcp_engineering"
                shutil.copytree(
                    RUNTIME,
                    target,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
                digest = hashlib.sha256()
                for path in sorted(target.rglob("*.py")):
                    digest.update(path.relative_to(target).as_posix().encode())
                    digest.update(path.read_bytes())
                copies[architecture] = digest.hexdigest()
            self.assertEqual(len(set(copies.values())), 1, copies)

    def test_c1_shipped_sources_use_only_the_canonical_contract(self):
        c1 = RUNTIME / "f3_configuration"
        importers = set()
        for path in sorted(c1.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("f3_contracts", source)
            imported = _imports(path)
            if any(name.endswith("f3.contracts") for name in imported):
                importers.add(path.name)
        self.assertEqual(
            importers,
            {
                "adapter.py",
                "created_objects.py",  # HAMCP-329/298
                "delete.py",  # HAMCP-155
                "helper_options.py",  # HAMCP-232
                "locks.py",
                "models.py",
                "outcomes.py",
                "sequence.py",
                "strategies.py",
            },
        )

    def test_c2_shipped_sources_use_canonical_objects_by_identity(self):
        from ha_mcp_engineering.f3 import contracts
        from ha_mcp_engineering.f3 import operational_models

        canonical_names = (
            "F3_ADAPTER_CONTRACT_MODEL",
            "AdapterCapabilityDescriptor",
            "DispatchResult",
            "LockMode",
            "LockRequest",
            "LockScope",
            "NormalizedOperationOutcome",
            "ObservationResult",
            "OperationTarget",
            "PreflightResult",
            "PreparedOperation",
            "RecoveryContext",
            "VerificationResult",
        )
        for name in canonical_names:
            with self.subTest(name=name):
                self.assertIs(
                    getattr(operational_models, name),
                    getattr(contracts, name),
                )

        c2_files = {
            "operational_adapter.py",
            "operational_locks.py",
            "operational_models.py",
            "operational_strategies.py",
        }
        importers = set()
        duplicate_names = set(canonical_names) - {"F3_ADAPTER_CONTRACT_MODEL"}
        for name in c2_files:
            path = RUNTIME / "f3" / name
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("f3_contracts", source)
            self.assertNotIn("f3_dashboard", source)
            tree = ast.parse(source)
            declared = {
                node.name
                for node in tree.body
                if isinstance(node, (ast.ClassDef, ast.FunctionDef))
            }
            self.assertFalse(declared & duplicate_names)
            if any(
                value == "ha_mcp_engineering.f3.contracts"
                for value in _imports(path)
            ):
                importers.add(name)
        self.assertEqual(importers, c2_files)


class F3ImportBoundaryTests(unittest.TestCase):
    def test_shipped_modules_use_no_repository_only_packages(self):
        forbidden = {"f3_contracts", "tests"}
        for path in sorted(RUNTIME.rglob("*.py")):
            imported = _imports(path)
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertFalse(
                    any(
                        name.split(".", 1)[0] in forbidden
                        for name in imported
                    ),
                    msg=f"forbidden shipped imports: {sorted(imported)}",
                )

    def test_explicit_f3_imports_match_the_reviewed_allowlist(self):
        actual: set[str] = set()
        for path in sorted(ROOT.rglob("*.py")):
            # Dot-prefixed parts (.git, .artifacts scratch, nested worktrees)
            # hold no repository source.
            if any(part.startswith(".") for part in path.relative_to(ROOT).parts):
                continue
            imported = _imports(path)
            if any(
                name == "ha_mcp_engineering.f3"
                or name.startswith("ha_mcp_engineering.f3.")
                for name in imported
            ):
                actual.add(path.relative_to(ROOT).as_posix())
        self.assertEqual(actual, ALLOWED_EXPLICIT_F3_IMPORTS)

    def test_runtime_routes_use_only_the_reviewed_f3_integration_boundary(self):
        sensitive = {
            "application.py",
            "capabilities.py",
            "governance/runtime.py",
            "governance/service.py",
            "governance/task_recovery.py",
            "providers/routing.py",
            "routing.py",
            "tools/registry.py",
        }
        for relative in sorted(sensitive):
            path = RUNTIME / relative
            if not path.exists():
                continue
            source = path.read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertNotIn("from ..f3 import", source)
                self.assertNotIn("from ..f3.", source)
                self.assertNotIn("ha_mcp_engineering.f3.", source)
                if relative not in {
                    "governance/runtime.py",
                    "governance/service.py",
                }:
                    self.assertNotIn("f3_dashboard", source)
                self.assertNotIn("f3_contracts", source)

    def test_only_the_closed_integration_package_imports_f3_runtime_internals(self):
        approved = {
            "fan/adapter.py",
            "fan/audit.py",
            "fan/locks.py",
            "fan/service.py",
            "power/adapter.py",
            "helper_value/adapter.py",  # HAMCP-311: f3.contracts only, as power
            "device_configuration/adapter.py",  # HAMCP-297: f3.contracts, as power/helper_value
            "device_configuration/service.py",  # HAMCP-297: f3.models validators, as fan/service
            "models/responses.py",  # HAMCP-859: the pattern of a hold key only, to mask a shown key
            "governance/configuration_reverification.py",
            "governance/reverification_storage.py",
            "governance/set_aside.py",  # HAMCP-777: f3.locks values, lock hash
            "f3_runtime/registry.py",
            "f3_runtime/repository.py",
            "f3_runtime/runtime.py",
        }
        actual = set()
        for path in sorted(RUNTIME.rglob("*.py")):
            relative = path.relative_to(RUNTIME).as_posix()
            if relative.startswith(("f3/", "f3_configuration/", "f3_dashboard/")):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                direct_relative = (
                    isinstance(node, ast.ImportFrom)
                    and node.level == 2
                    and node.module is not None
                    and (node.module == "f3" or node.module.startswith("f3."))
                )
                direct_absolute = (
                    isinstance(node, (ast.Import, ast.ImportFrom))
                    and any(
                        name == "ha_mcp_engineering.f3"
                        or name.startswith("ha_mcp_engineering.f3.")
                        for name in (
                            [alias.name for alias in node.names]
                            if isinstance(node, ast.Import)
                            else [node.module or ""]
                        )
                    )
                )
                if direct_relative or direct_absolute:
                    actual.add(relative)
        self.assertEqual(actual, approved)


if __name__ == "__main__":
    unittest.main()
