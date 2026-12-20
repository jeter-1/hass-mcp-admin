"""HAMCP-809 (2.19.0 A2): native add-on start and stop through the gateway.

Start and stop are Supervisor-only (no ha-mcp binding). The Engineering
add-on is never a start or stop target (D53): ``self`` in any case and the
bound own slug are refused before any request. Read-back proves the state
the plan asked for: reached is verified, not yet reached is pending, a
changed add-on is failed. Synthetic Supervisor fixtures only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    SELF,
    UPSTREAM_SLUG,
    FakeSupervisor,
    LegacyProvider,
    gateway,
    info,
    run,
)


OPERATIONS = {
    "start_addon": ("start", "stopped", "started"),
    "stop_addon": ("stop", "started", "stopped"),
}


def supervisor_for(operation: str) -> FakeSupervisor:
    _, before, _ = OPERATIONS[operation]
    return FakeSupervisor({"core_vlc": info("core_vlc", state=before)})


class AddonStatePlanningTests(unittest.TestCase):
    def test_plan_binds_the_action_evidence_and_the_current_state(self):
        for operation, (action, before, expected) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)
                legacy = LegacyProvider()
                evidence = run(
                    gateway(supervisor, legacy=legacy).planning_evidence(
                        operation, "core_vlc"
                    )
                )
                self.assertEqual(
                    evidence["provider"], sa.provider_evidence(action)
                )
                baseline = evidence["baseline"]
                self.assertEqual(
                    baseline["addon"],
                    {"slug": "core_vlc", "name": "Synthetic core_vlc",
                     "version": "1.0.0", "state": before},
                )
                self.assertEqual(baseline["expected_state"], expected)
                self.assertEqual(baseline["target_class"], "other_addon")
                self.assertEqual(
                    baseline["target_identity"]["identity_source"],
                    "supervisor_addon_info",
                )
                self.assertEqual(legacy.calls, [])
                self.assertEqual(supervisor.posts, [])

    def test_an_addon_already_in_the_requested_state_is_refused(self):
        for operation, (_, _, expected) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = FakeSupervisor(
                    {"core_vlc": info("core_vlc", state=expected)}
                )
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(gateway(supervisor).planning_evidence(operation, "core_vlc"))
                self.assertEqual(caught.exception.category, "target_state_invalid")
                self.assertEqual(supervisor.posts, [])

    def test_self_is_refused_before_any_request(self):
        # D53: the Engineering add-on is never started or stopped, by
        # ``self`` in any case or by its own slug.
        for operation in OPERATIONS:
            for target in ("self", "SELF", "Self", SELF.slug):
                with self.subTest(operation=operation, target=target):
                    supervisor = FakeSupervisor({SELF.slug: info(SELF.slug)})
                    with self.assertRaises(LifecycleGatewayError) as caught:
                        run(gateway(supervisor).planning_evidence(operation, target))
                    self.assertEqual(
                        caught.exception.category, "self_target_refused"
                    )
                    self.assertEqual(supervisor.requests, [])

    def test_unknown_self_identity_fails_closed_before_any_request(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor, self_identity=None).planning_evidence(
                            operation, "core_vlc"
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "self_addon_identity_unavailable"
                )
                self.assertEqual(supervisor.requests, [])

    def test_the_upstream_addon_is_never_started_or_stopped(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(gateway(supervisor).planning_evidence(operation, UPSTREAM_SLUG))
                self.assertEqual(
                    caught.exception.category,
                    "upstream_addon_identity_unavailable",
                )
                self.assertEqual(supervisor.requests, [])

    def test_only_the_supervisor_provider_plans_start_and_stop(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation, case="no native client"):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(None, legacy=LegacyProvider()).planning_evidence(
                            operation, "core_vlc"
                        )
                    )
                self.assertEqual(caught.exception.category, "provider_unavailable")
            for hint in (LEGACY_PROVIDER, "other_provider"):
                with self.subTest(operation=operation, hint=hint):
                    supervisor = supervisor_for(operation)
                    with self.assertRaises(LifecycleGatewayError) as caught:
                        run(
                            gateway(supervisor).planning_evidence(
                                operation, "core_vlc", provider=hint
                            )
                        )
                    self.assertEqual(
                        caught.exception.category, "provider_identity_mismatch"
                    )
                    self.assertEqual(supervisor.requests, [])

    def test_a_lookalike_or_renamed_record_is_refused(self):
        for operation, (_, before, _) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = FakeSupervisor(
                    {"core_vlc": info("other_slug", state=before)}
                )
                with self.assertRaises(LifecycleGatewayError):
                    run(gateway(supervisor).planning_evidence(operation, "core_vlc"))
                self.assertEqual(supervisor.posts, [])

    def test_a_record_indistinguishable_from_engineering_is_refused(self):
        # Another slug with Engineering's name, version and repository could
        # be Engineering itself: fail closed rather than start or stop it.
        for operation, (_, before, _) in OPERATIONS.items():
            with self.subTest(operation=operation):
                lookalike = info(
                    "other_engineering", state=before, name=SELF.name,
                    version=SELF.version, repository="abcd1234",
                )
                supervisor = FakeSupervisor({"other_engineering": lookalike})
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).planning_evidence(
                            operation, "other_engineering"
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "self_addon_identity_unavailable"
                )
                self.assertEqual(supervisor.posts, [])


class AddonStateDispatchTests(unittest.TestCase):
    def test_one_post_after_the_intent(self):
        for operation, (action, _, _) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)

                def before():
                    supervisor.events.append("before_dispatch")

                result = run(
                    gateway(supervisor).dispatch_addon_state(
                        "core_vlc", action=action, before_dispatch=before,
                        provider=sa.PROVIDER_ID,
                    )
                )
                template = f"/addons/{{}}/{action}"
                self.assertEqual(supervisor.posts, [(template, ("core_vlc",))])
                self.assertEqual(
                    supervisor.events, ["before_dispatch", f"POST:{template}"]
                )
                self.assertTrue(result.provider_response_received)
                self.assertEqual(
                    result.provider_evidence, sa.provider_evidence(action)
                )
                self.assertEqual(
                    result.response["provider_operation"],
                    f"supervisor_rest_addon_{action}",
                )

    def test_self_is_refused_with_zero_posts(self):
        for action in ("start", "stop"):
            for target in ("self", "SELF", SELF.slug):
                with self.subTest(action=action, target=target):
                    supervisor = FakeSupervisor({})
                    with self.assertRaises(LifecycleGatewayError) as caught:
                        run(
                            gateway(supervisor).dispatch_addon_state(
                                target, action=action,
                                before_dispatch=lambda: None,
                                provider=sa.PROVIDER_ID,
                            )
                        )
                    self.assertEqual(
                        caught.exception.category, "self_target_refused"
                    )
                    self.assertFalse(caught.exception.dispatched)
                    self.assertEqual(supervisor.requests, [])

    def test_another_action_or_provider_is_refused_with_zero_posts(self):
        cases = (
            ("restart", sa.PROVIDER_ID, "invalid_request"),
            ("update", sa.PROVIDER_ID, "invalid_request"),
            ("self_restart", sa.PROVIDER_ID, "invalid_request"),
            ("start", None, "provider_identity_mismatch"),
            ("start", LEGACY_PROVIDER, "provider_identity_mismatch"),
        )
        for action, provider, category in cases:
            with self.subTest(action=action, provider=provider):
                supervisor = FakeSupervisor({})
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).dispatch_addon_state(
                            "core_vlc", action=action,
                            before_dispatch=lambda: None, provider=provider,
                        )
                    )
                self.assertEqual(caught.exception.category, category)
                self.assertFalse(caught.exception.dispatched)
                self.assertEqual(supervisor.requests, [])

    def test_lost_response_is_dispatched_and_never_retried(self):
        supervisor = FakeSupervisor({})
        supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).dispatch_addon_state(
                    "core_vlc", action="stop", before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                )
            )
        self.assertEqual(caught.exception.category, "indeterminate_dispatch")
        self.assertTrue(caught.exception.dispatched)
        self.assertEqual(len(supervisor.posts), 1)

    def test_the_upstream_addon_is_never_dispatched(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).dispatch_addon_state(
                    UPSTREAM_SLUG, action="stop", before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                )
            )
        self.assertEqual(
            caught.exception.category, "upstream_addon_identity_unavailable"
        )
        self.assertEqual(supervisor.requests, [])


class AddonStateVerificationTests(unittest.TestCase):
    def baseline(self, supervisor, operation) -> dict:
        return run(
            gateway(supervisor).planning_evidence(operation, "core_vlc")
        )["baseline"]

    def verify(self, supervisor, operation, baseline, *, received=True):
        action = OPERATIONS[operation][0]
        return run(
            gateway(supervisor).verify_addon_state(
                "core_vlc",
                action=action,
                baseline=baseline,
                provider_response_received=received,
                provider_evidence=sa.provider_evidence(action),
            )
        )

    def test_the_requested_state_reached_is_verified(self):
        for operation, (_, _, expected) in OPERATIONS.items():
            for received in (True, False):
                with self.subTest(operation=operation, received=received):
                    supervisor = supervisor_for(operation)
                    baseline = self.baseline(supervisor, operation)
                    supervisor.addons["core_vlc"] = info(
                        "core_vlc", state=expected
                    )
                    result = self.verify(
                        supervisor, operation, baseline, received=received
                    )
                    self.assertEqual(result["status"], "verified")
                    self.assertEqual(
                        result["evidence"]["addon"]["state"], expected
                    )
                    self.assertIs(
                        result["evidence"]["redispatch_performed"], False
                    )
                    self.assertEqual(supervisor.posts, [])

    def test_the_state_not_yet_reached_is_pending(self):
        for operation, (_, before, _) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)
                baseline = self.baseline(supervisor, operation)
                for state in (before, "startup", "unknown", "error"):
                    supervisor.addons["core_vlc"] = info("core_vlc", state=state)
                    result = self.verify(supervisor, operation, baseline)
                    self.assertEqual(result["status"], "pending", state)
                    self.assertEqual(
                        result["mismatch_fields"], ["addon_state"], state
                    )
                self.assertEqual(supervisor.posts, [])

    def test_a_changed_addon_is_failed(self):
        for operation, (_, _, expected) in OPERATIONS.items():
            for change in ({"version": "1.0.1"}, {"name": "Renamed"}):
                with self.subTest(operation=operation, change=change):
                    supervisor = supervisor_for(operation)
                    baseline = self.baseline(supervisor, operation)
                    supervisor.addons["core_vlc"] = info(
                        "core_vlc", state=expected, **change
                    )
                    result = self.verify(supervisor, operation, baseline)
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(
                        result["mismatch_fields"], ["addon_identity"]
                    )

    def test_a_baseline_for_another_class_or_state_is_never_verified(self):
        for operation, (_, _, expected) in OPERATIONS.items():
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)
                baseline = self.baseline(supervisor, operation)
                supervisor.addons["core_vlc"] = info("core_vlc", state=expected)
                for tampered in (
                    {**baseline, "target_class": "engineering_addon"},
                    {**baseline, "expected_state": "unknown"},
                    {k: v for k, v in baseline.items() if k != "expected_state"},
                ):
                    result = self.verify(supervisor, operation, tampered)
                    self.assertEqual(result["status"], "failed")

    def test_an_unreadable_addon_is_pending_without_a_resend(self):
        for operation in OPERATIONS:
            with self.subTest(operation=operation):
                supervisor = supervisor_for(operation)
                baseline = self.baseline(supervisor, operation)
                supervisor.addons.clear()
                result = self.verify(supervisor, operation, baseline)
                self.assertEqual(result["status"], "pending")
                self.assertEqual(result["mismatch_fields"], ["addon_unavailable"])
                self.assertEqual(supervisor.posts, [])


if __name__ == "__main__":
    unittest.main()
