"""Native dashboard setter admission and mandatory atomicity-gate tests (HAMCP-641)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.f3_dashboard.atomicity import (  # noqa: E402
    assess_atomicity,
    require_executable_atomicity,
    simulate_non_atomic_interleaving,
)
from ha_mcp_engineering.f3_dashboard.errors import (  # noqa: E402
    AtomicityGateError,
    ProviderAdmissionError,
)
from ha_mcp_engineering.f3_dashboard.models import AtomicityStatus  # noqa: E402
from ha_mcp_engineering.f3_dashboard.patch import compile_dashboard_patch  # noqa: E402
from ha_mcp_engineering.f3_dashboard.provider import (  # noqa: E402
    PROHIBITED_ARGUMENT_NAMES,
    admit_provider_contract,
    build_provider_projection,
    native_runtime_evidence,
    project_provider_response,
    require_executable_projection,
)
from f3_dashboard_support import load_dashboard  # noqa: E402


class DashboardProviderAdmissionTests(unittest.TestCase):
    RELEASE = "2026.12.0"

    def test_native_contract_is_admitted_for_any_observed_core_release(self):
        for release in (self.RELEASE, "2027.1.0"):
            with self.subTest(release=release):
                admission = admit_provider_contract(native_runtime_evidence(release))
                self.assertTrue(admission.admitted_for_planning)
                self.assertTrue(admission.executable)
                self.assertEqual(admission.exact_release, release)
        self.assertEqual(
            admit_provider_contract(native_runtime_evidence("2026.12.0")).provider_contract_hash,
            admit_provider_contract(native_runtime_evidence("2027.1.0")).provider_contract_hash,
        )

    def test_unknown_release_protocol_entry_tool_fingerprint_or_class_fail_closed(self):
        exact = native_runtime_evidence(self.RELEASE)
        mutations = (
            replace(exact, upstream_version=""),
            replace(exact, protocol_version="2026-01-01"),
            replace(exact, compatibility_entry="core.dashboard_configuration_read"),
            replace(exact, tool_name="ha_config_set_dashboard"),
            replace(exact, contract_fingerprint="0" * 64),
            replace(exact, policy_classification="read_only"),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation), self.assertRaises(ProviderAdmissionError):
                admit_provider_contract(mutation)
        with self.assertRaises(ProviderAdmissionError):
            native_runtime_evidence("")

    def test_projection_binds_result_and_carries_no_ephemeral_argument(self):
        config = load_dashboard()
        compilation = compile_dashboard_patch(
            config,
            [
                {
                    "operation_id": "rename",
                    "operation": "replace",
                    "path": "/title",
                    "value": "Projected",
                }
            ],
        )
        admission = admit_provider_contract(native_runtime_evidence(self.RELEASE))
        projection = build_provider_projection(
            admission=admission,
            compilation=compilation,
            url_path="synthetic-dashboard",
            current_config_hash=compilation.resulting_upstream_config_hash,
            atomicity=assess_atomicity(self.RELEASE),
        )
        self.assertEqual(projection.target_url_path, "synthetic-dashboard")
        self.assertEqual(
            projection.resulting_configuration_sha256, compilation.resulting_sha256
        )
        self.assertEqual(
            projection.resulting_upstream_config_hash,
            compilation.resulting_upstream_config_hash,
        )
        self.assertTrue(projection.executable)
        self.assertEqual(projection.blocked_reason, "")
        self.assertEqual(projection.potential_ephemeral_argument_names, ())
        self.assertNotIn("BestPracticeKey", projection.potential_ephemeral_argument_names)
        self.assertEqual(projection.prohibited_argument_names, PROHIBITED_ARGUMENT_NAMES)
        self.assertEqual(
            set(PROHIBITED_ARGUMENT_NAMES),
            {
                "python_transform",
                "title",
                "icon",
                "require_admin",
                "show_in_sidebar",
                "view_path",
                "return_screenshot",
                "resources",
                "preferences",
                "BestPracticeKey",
            },
        )
        require_executable_projection(projection)

    def test_arbitrary_arguments_creation_and_screenshot_routes_are_not_projected(self):
        source = Path(
            ROOT
            / "hass_mcp_engineering_beta"
            / "ha_mcp_engineering"
            / "f3_dashboard"
            / "provider.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("def dispatch", source)
        self.assertNotIn("def create_dashboard", source)
        self.assertNotIn("def delete_dashboard", source)
        self.assertNotIn("**kwargs", source)
        self.assertNotIn("return_screenshot\": True", source)

    def test_none_reply_is_bounded_evidence_not_verification(self):
        evidence = project_provider_response(None, expected_url_path="synthetic-dashboard")
        self.assertTrue(evidence.success_claimed)
        self.assertFalse(evidence.post_write_verified_claimed)
        self.assertIn("provider_response_is_not_verification", evidence.diagnostic_codes)
        self.assertIn("readback_required", evidence.diagnostic_codes)
        self.assertFalse(hasattr(evidence, "python_expression"))
        for malformed in (
            {},
            {"success": True},
            "ok",
            [],
            0,
            {"success": True, "action": "update", "url_path": "synthetic-dashboard"},
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ProviderAdmissionError):
                project_provider_response(malformed, expected_url_path="synthetic-dashboard")


class DashboardAtomicityGateTests(unittest.TestCase):
    def test_unknown_release_cannot_satisfy_atomicity(self):
        for release in ("", None, 8):
            with self.subTest(release=release), self.assertRaises(AtomicityGateError):
                assess_atomicity(release)

    def setUp(self) -> None:
        self.before = {"title": "approved preread"}
        self.approved = {"title": "approved result"}
        self.external = {"title": "external writer result"}

    def test_exact_reviewed_releases_use_explicit_operator_policy(self):
        for version in ("2026.12.0", "2027.1.0"):
            with self.subTest(version=version):
                decision = assess_atomicity(version)
                self.assertEqual(
                    decision.status,
                    AtomicityStatus.OPERATOR_ACCEPTED_NON_ATOMIC,
                )
                self.assertEqual(
                    decision.mechanism,
                    "explicit_home_operator_policy_with_immediate_conflict_check",
                )
                for code in (
                    "engineering_hash_check_and_save_are_separate_awaited_calls",
                    "home_assistant_lovelace_save_accepts_no_expected_hash",
                    "residual_concurrent_editor_risk_explicitly_accepted",
                ):
                    self.assertIn(code, decision.reason_codes)
                require_executable_atomicity(decision)

    def test_unchanged_dashboard_models_save_without_fixture_mutation(self):
        result = simulate_non_atomic_interleaving(
            approved_preread=self.before,
            approved_result=self.approved,
            external_result=self.external,
            phase="unchanged",
        )
        self.assertTrue(result.modeled_setter_saved)
        self.assertEqual(result.setter_invocation_count, 0)
        self.assertEqual(result.fixture_mutation_count, 0)
        self.assertFalse(result.external_write_overwritten)
        self.assertEqual(result.final_configuration, self.approved)

    def test_external_writer_before_preflight_or_hash_check_is_rejected(self):
        for phase in ("before_preflight", "after_preflight_before_hash_check"):
            with self.subTest(phase=phase):
                result = simulate_non_atomic_interleaving(
                    approved_preread=self.before,
                    approved_result=self.approved,
                    external_result=self.external,
                    phase=phase,
                )
                self.assertTrue(result.conflict_rejected_before_save)
                self.assertFalse(result.modeled_setter_saved)
                self.assertEqual(result.setter_invocation_count, 0)
                self.assertEqual(result.fixture_mutation_count, 0)

    def test_external_writer_in_hash_check_save_gap_is_overwritten_undetectably(self):
        fixture_snapshots = tuple(
            deepcopy(item) for item in (self.before, self.approved, self.external)
        )
        result = simulate_non_atomic_interleaving(
            approved_preread=self.before,
            approved_result=self.approved,
            external_result=self.external,
            phase="during_hash_check_save_gap",
        )
        self.assertTrue(result.modeled_setter_saved)
        self.assertEqual(result.setter_invocation_count, 0)
        self.assertEqual(result.fixture_mutation_count, 0)
        self.assertTrue(result.external_write_overwritten)
        self.assertFalse(result.readback_detects_overwrite)
        self.assertEqual(result.final_configuration, self.approved)
        self.assertEqual(
            (self.before, self.approved, self.external), fixture_snapshots
        )

    def test_external_writer_immediately_after_save_yields_a_mismatch_not_lost_update_proof(self):
        result = simulate_non_atomic_interleaving(
            approved_preread=self.before,
            approved_result=self.approved,
            external_result=self.external,
            phase="immediately_after_save",
        )
        self.assertTrue(result.modeled_setter_saved)
        self.assertEqual(result.setter_invocation_count, 0)
        self.assertEqual(result.fixture_mutation_count, 0)
        self.assertFalse(result.external_write_overwritten)
        self.assertTrue(result.readback_detects_overwrite)
        self.assertEqual(result.final_configuration, self.external)

    def test_ui_equivalent_writer_and_competing_non_engineering_client_are_same_hard_blocker(self):
        for writer in ("home-assistant-ui", "other-integration", "other-client"):
            with self.subTest(writer=writer):
                external = {"writer": writer, "title": "external"}
                result = simulate_non_atomic_interleaving(
                    approved_preread=self.before,
                    approved_result=self.approved,
                    external_result=external,
                    phase="during_hash_check_save_gap",
                )
                self.assertTrue(result.external_write_overwritten)
                self.assertFalse(result.conflict_rejected_before_save)
                self.assertEqual(result.setter_invocation_count, 0)
                self.assertEqual(result.fixture_mutation_count, 0)

    def test_strict_bps_receipts_are_not_modeled_as_cas_or_writer_exclusion(self):
        decision = assess_atomicity("2026.12.0")
        self.assertNotIn("strict_bps", decision.reason_codes)
        self.assertEqual(
            decision.status, AtomicityStatus.OPERATOR_ACCEPTED_NON_ATOMIC
        )
        self.assertNotIn("strict_bps", decision.mechanism)


if __name__ == "__main__":
    unittest.main()
