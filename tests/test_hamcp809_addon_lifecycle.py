"""HAMCP-809 (2.19.0 A2): native add-on lifecycle through the gateway.

Synthetic Supervisor fixtures only: the client runs over an in-process fake
transport that records every request and never touches a network.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
    OperationalLifecycleGateway,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.supervisor_self import (  # noqa: E402
    SelfAddonIdentityError,
    SupervisorSelfAddonIdentity,
)
from tests.f3_operational_fixtures import product_runtime_values  # noqa: E402


SELF = SupervisorSelfAddonIdentity(
    slug="abcd1234_engineering_synthetic",
    name="Synthetic Engineering",
    version="2.19.0",
    repository="abcd1234",
)
UPSTREAM_SLUG = "abcd1234_ha_mcp_synthetic"
UPSTREAM_HOST = "abcd1234-ha-mcp-synthetic"
LEGACY_PROVIDER = "upstream_operational_lifecycle"


def ok(data) -> bytes:
    return json.dumps({"result": "ok", "data": data}).encode()


def info(slug: str, *, state: str = "started", version: str = "1.0.0",
         name: str | None = None, repository: str = "local") -> dict:
    return {
        "slug": slug,
        "name": name or f"Synthetic {slug}",
        "description": "Synthetic add-on",
        "repository": repository,
        "state": state,
        "version": version,
        "version_latest": version,
        "update_available": False,
        "options": {"password": "synthetic-hamcp809-lifecycle-secret"},
    }


class FakeSupervisor:
    """Answers info reads from ``addons``; POSTs answer ``post_status``."""

    def __init__(self, addons: dict[str, dict] | None = None) -> None:
        self.addons = dict(addons or {})
        self.requests: list[sa.AddonRequest] = []
        self.post_status = 200
        self.post_failure: Exception | None = None
        self.events: list[str] = []
        # ``GET /addons/self/info``: the Engineering add-on's own record.
        self.self_record: dict | None = None
        # A1-02: the real transport's pre-connection refusal, if any.
        self.precheck_failure: Exception | None = None
        self.prechecks: list[str] = []

    def precheck(self, request: sa.AddonRequest) -> None:
        self.prechecks.append(request.route_key)
        if self.precheck_failure is not None:
            raise self.precheck_failure

    async def __call__(self, request: sa.AddonRequest):
        self.requests.append(request)
        self.events.append(f"{request.method}:{request.template}")
        if request.method == "POST":
            if self.post_failure is not None:
                raise self.post_failure
            return self.post_status, ok({})
        if request.route_key in {"info", "self_info"}:
            item = (
                self.self_record
                if request.route_key == "self_info"
                else self.addons.get(request.values[0])
            )
            if item is None:
                return 404, json.dumps(
                    {"result": "error", "message": "synthetic"}
                ).encode()
            return 200, ok(item)
        raise AssertionError(f"unexpected read {request.route_key}")

    @property
    def posts(self) -> list[tuple[str, tuple[str, ...]]]:
        return [(r.template, r.values) for r in self.requests if r.method == "POST"]


def run(coro):
    return asyncio.run(coro)


def gateway(
    supervisor: FakeSupervisor | None,
    *,
    self_identity: SupervisorSelfAddonIdentity | None = SELF,
    process_instance_id: str = "synthetic-hamcp809-process",
    runtime: dict | None = None,
) -> OperationalLifecycleGateway:
    async def resolve():
        if self_identity is None:
            raise SelfAddonIdentityError("synthetic")
        return self_identity

    async def no_validation():
        raise AssertionError("add-on planning never validates configuration")

    return OperationalLifecycleGateway(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        configuration_validator=no_validation,
        runtime_snapshot=lambda: dict(runtime or {}),
        process_instance_id=process_instance_id,
        self_addon_identity_resolver=resolve,
        addons=(
            sa.SupervisorAddonClient(transport=supervisor)
            if supervisor is not None
            else None
        ),
    )


class NativeRestartPlanningTests(unittest.TestCase):
    def test_new_plan_for_another_addon_binds_the_native_provider(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        evidence = run(
            gateway(supervisor).planning_evidence(
                "restart_addon", "core_vlc"
            )
        )
        self.assertEqual(evidence["provider"], sa.provider_evidence("restart"))
        baseline = evidence["baseline"]
        self.assertEqual(
            baseline["addon"],
            {"slug": "core_vlc", "name": "Synthetic core_vlc",
             "version": "1.0.0", "state": "started"},
        )
        self.assertEqual(baseline["target_class"], "other_addon")
        self.assertEqual(
            baseline["target_identity"],
            {
                "requested_slug": "core_vlc",
                "resolved_slug": "core_vlc",
                "resolved_name": "Synthetic core_vlc",
                "resolved_version": "1.0.0",
                "resolved_repository": "local",
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
        )
        self.assertNotIn("upstream_addon_identity", baseline)
        self.assertEqual(supervisor.posts, [])
        self.assertNotIn("synthetic-hamcp809-lifecycle-secret", json.dumps(evidence))

    def test_native_hint_plans_natively(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        evidence = run(
            gateway(supervisor).planning_evidence(
                "restart_addon", "core_vlc", provider=sa.PROVIDER_ID
            )
        )
        self.assertEqual(evidence["provider"]["provider"], sa.PROVIDER_ID)

    def test_another_provider_hint_is_refused_without_a_read(self):
        """HAMCP-898: the provider of an old ha-mcp plan is refused by name."""

        for hint in (LEGACY_PROVIDER, "other_provider"):
            with self.subTest(hint=hint):
                supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).planning_evidence(
                            "restart_addon", "core_vlc", provider=hint
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "provider_identity_mismatch"
                )
                self.assertFalse(caught.exception.dispatched)
                self.assertEqual(supervisor.requests, [])

    def test_without_a_native_client_a_restart_is_unavailable(self):
        for slug in ("core_vlc", UPSTREAM_SLUG):
            with self.subTest(slug=slug):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(gateway(None).planning_evidence("restart_addon", slug))
                self.assertEqual(caught.exception.category, "provider_unavailable")

    def test_native_hint_without_a_native_client_is_unavailable(self):
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(None).planning_evidence(
                    "restart_addon", "core_vlc", provider=sa.PROVIDER_ID
                )
            )
        self.assertEqual(caught.exception.category, "provider_unavailable")


class UpstreamAddonIsAnOrdinaryTargetTests(unittest.TestCase):
    """HAMCP-860: the add-on that serves ha-mcp has no route of its own."""

    def test_a_new_plan_for_the_upstream_addon_is_native(self):
        supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
        evidence = run(
            gateway(supervisor).planning_evidence(
                "restart_addon", UPSTREAM_SLUG
            )
        )
        self.assertEqual(evidence["provider"], sa.provider_evidence("restart"))
        self.assertEqual(evidence["baseline"]["target_class"], "other_addon")


class NativeRestartRefusalTests(unittest.TestCase):
    def test_self_identity_unavailable_fails_closed_before_any_read(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, self_identity=None).planning_evidence(
                    "restart_addon", "core_vlc"
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.requests, [])

    def test_no_supervisor_client_is_refused_before_the_self_identity_is_asked(self):
        for hint in (None, sa.PROVIDER_ID):
            with self.subTest(hint=hint):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(None, self_identity=None).planning_evidence(
                            "restart_addon", "core_vlc", provider=hint
                        )
                    )
                self.assertEqual(caught.exception.category, "provider_unavailable")

    def test_self_targets_are_refused_on_the_slug_path(self):
        supervisor = FakeSupervisor({SELF.slug: info(SELF.slug)})
        for target in (SELF.slug, "self", "SELF", "Self"):
            for hint in (None, sa.PROVIDER_ID):
                with self.subTest(target=target, hint=hint):
                    with self.assertRaises(LifecycleGatewayError) as caught:
                        run(
                            gateway(supervisor).planning_evidence(
                                "restart_addon", target, provider=hint
                            )
                        )
                    self.assertEqual(caught.exception.category, "self_target_refused")
        self.assertEqual(supervisor.requests, [])

    def test_self_lookalike_is_refused(self):
        lookalike = info(
            "other_engineering", name=SELF.name, version=SELF.version,
            repository="abcd1234",
        )
        supervisor = FakeSupervisor({"other_engineering": lookalike})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).planning_evidence(
                    "restart_addon", "other_engineering"
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.posts, [])

    def test_supervisor_read_failures_are_bounded_categories(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(gateway(supervisor).planning_evidence("restart_addon", "core_vlc"))
        self.assertEqual(caught.exception.category, "addon_not_found")
        self.assertFalse(caught.exception.dispatched)

    def test_unsafe_slug_is_refused_before_any_request(self):
        supervisor = FakeSupervisor({})
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(gateway(supervisor).planning_evidence("restart_addon", "../x"))
        self.assertEqual(caught.exception.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])


class NativeRestartDispatchTests(unittest.TestCase):
    def test_native_dispatch_sends_one_post_after_the_intent(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})

        def before():
            supervisor.events.append("before_dispatch")

        result = run(
            gateway(supervisor).dispatch_addon_restart(
                "core_vlc", before_dispatch=before, provider=sa.PROVIDER_ID
            )
        )
        self.assertEqual(supervisor.posts, [("/addons/{}/restart", ("core_vlc",))])
        self.assertEqual(supervisor.events, ["before_dispatch", "POST:/addons/{}/restart"])
        self.assertTrue(result.provider_response_received)
        self.assertEqual(result.response["provider"], sa.PROVIDER_ID)
        self.assertEqual(len(result.response["response_evidence_hash"]), 64)

    def test_dispatch_without_a_hint_is_refused(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        for hint in (None, LEGACY_PROVIDER, "other_provider"):
            with self.subTest(hint=hint):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).dispatch_addon_restart(
                            "core_vlc", before_dispatch=lambda: None, provider=hint
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "provider_identity_mismatch"
                )
                self.assertFalse(caught.exception.dispatched)
        self.assertEqual(supervisor.requests, [])

    def test_self_slug_dispatch_is_refused_with_zero_posts(self):
        supervisor = FakeSupervisor({})
        for target in (SELF.slug, "self", "SELF"):
            with self.assertRaises(LifecycleGatewayError) as caught:
                run(
                    gateway(supervisor).dispatch_addon_restart(
                        target, before_dispatch=lambda: None,
                        provider=sa.PROVIDER_ID,
                    )
                )
            self.assertEqual(caught.exception.category, "self_target_refused")
        self.assertEqual(supervisor.requests, [])

    def test_indeterminate_send_is_dispatched_and_never_retried(self):
        supervisor = FakeSupervisor({})
        supervisor.post_failure = sa.TransportFailure(sent=True, timeout=True)
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).dispatch_addon_restart(
                    "core_vlc", before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                )
            )
        self.assertEqual(caught.exception.category, "indeterminate_dispatch")
        self.assertTrue(caught.exception.dispatched)
        self.assertEqual(len(supervisor.posts), 1)

    def test_supervisor_refusal_is_a_confirmed_dispatched_failure(self):
        for status, category in ((400, "operation_rejected"), (403, "permission_failure")):
            with self.subTest(status=status):
                supervisor = FakeSupervisor({})
                supervisor.post_status = status
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).dispatch_addon_restart(
                            "core_vlc", before_dispatch=lambda: None,
                            provider=sa.PROVIDER_ID,
                        )
                    )
                self.assertEqual(caught.exception.category, category)
                self.assertTrue(caught.exception.dispatched)
                self.assertEqual(len(supervisor.posts), 1)

    def test_the_upstream_addon_is_sent_natively_once(self):
        supervisor = FakeSupervisor({UPSTREAM_SLUG: info(UPSTREAM_SLUG)})
        run(
            gateway(supervisor).dispatch_addon_restart(
                UPSTREAM_SLUG, before_dispatch=lambda: None,
                provider=sa.PROVIDER_ID,
            )
        )
        self.assertEqual(
            supervisor.posts, [("/addons/{}/restart", (UPSTREAM_SLUG,))]
        )


class NativeRestartVerificationTests(unittest.TestCase):
    def baseline(self, supervisor) -> dict:
        return run(
            gateway(supervisor).planning_evidence("restart_addon", "core_vlc")
        )["baseline"]

    def verify(self, supervisor, baseline, *, received=True, runtime=None):
        runtime = RUNTIME if runtime is None else runtime
        return run(
            gateway(supervisor, runtime=runtime).verify_addon_restart(
                "core_vlc",
                baseline=baseline,
                provider_response_received=received,
                provider_evidence=sa.provider_evidence("restart"),
            )
        )

    def test_acknowledged_restart_of_the_same_addon_is_verified(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["evidence"]["restart_proof"], "provider_acknowledgement")
        self.assertIs(result["evidence"]["redispatch_performed"], False)
        self.assertEqual(supervisor.posts, [])

    def test_a_damaged_plan_store_is_named_and_does_not_hold_the_proof(self):
        """HAMCP-959: the store's health is no part of this proof."""

        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        for status in ("healthy", "degraded"):
            with self.subTest(status=status):
                result = self.verify(
                    supervisor,
                    baseline,
                    runtime={**RUNTIME, "governance_storage_status": status},
                )
                self.assertEqual("verified", result["status"])
                self.assertEqual([], result["mismatch_fields"])
                evidence = result["evidence"]
                self.assertEqual(status, evidence["governance_storage_status"])
                self.assertEqual(
                    "provider_acknowledgement", evidence["restart_proof"]
                )
                self.assertIs(evidence["redispatch_performed"], False)
        self.assertEqual([], supervisor.posts)

    def test_a_plan_store_without_a_usable_status_holds_the_proof(self):
        """HAMCP-959: an error, no status and an unknown one all wait."""

        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        missing = dict(RUNTIME)
        del missing["governance_storage_status"]
        for runtime in (
            {**RUNTIME, "governance_storage_status": "error"},
            {**RUNTIME, "governance_storage_status": "rebuilding"},
            {**RUNTIME, "governance_storage_status": None},
            missing,
            {},
        ):
            with self.subTest(status=runtime.get("governance_storage_status", "-")):
                result = self.verify(supervisor, baseline, runtime=runtime)
                self.assertEqual("pending", result["status"])
                self.assertEqual(["governance_storage"], result["mismatch_fields"])
                self.assertIs(result["evidence"]["redispatch_performed"], False)
        self.assertEqual([], supervisor.posts)

    def test_the_earlier_refusals_come_before_the_plan_store(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        broken = {**RUNTIME, "governance_storage_status": "error"}
        for change, received, expected in (
            ({"version": "1.0.1", "state": "stopped"}, True, ("failed", "addon_identity")),
            ({"state": "stopped"}, True, ("pending", "addon_running_state")),
            ({}, False, ("pending", "restart_evidence")),
        ):
            with self.subTest(expected):
                supervisor.addons["core_vlc"] = info("core_vlc", **change)
                result = self.verify(
                    supervisor, baseline, received=received, runtime=broken
                )
                self.assertEqual(
                    expected, (result["status"], *result["mismatch_fields"])
                )

    def test_audit_is_no_condition_for_another_addon(self):
        """As before 2.21.1; Engineering's own restart keeps both conditions."""

        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        for change in (
            {"audit_storage_status": "unavailable"},
            {"audit_write_failures": 1},
        ):
            with self.subTest(change):
                result = self.verify(
                    supervisor, baseline, runtime={**RUNTIME, **change}
                )
                self.assertEqual("verified", result["status"])

    def test_unacknowledged_restart_is_pending(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        result = self.verify(supervisor, self.baseline(supervisor), received=False)
        self.assertEqual(result["status"], "pending")

    def test_not_started_is_pending_and_changed_identity_is_failed(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        supervisor.addons["core_vlc"] = info("core_vlc", state="stopped")
        self.assertEqual(self.verify(supervisor, baseline)["status"], "pending")
        supervisor.addons["core_vlc"] = info("core_vlc", version="1.0.1")
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["mismatch_fields"], ["addon_identity"])

    def test_evidence_of_another_provider_is_refused_without_a_read(self):
        # A plan stored with ha-mcp has no read-back through Supervisor.
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        supervisor.requests.clear()
        for evidence in (
            {**sa.provider_evidence("restart"), "provider": LEGACY_PROVIDER},
            {},
            None,
        ):
            with self.subTest(evidence=evidence):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(gateway(supervisor).verify_addon_restart(
                        "core_vlc",
                        baseline=baseline,
                        provider_response_received=True,
                        provider_evidence=evidence,
                    ))
                self.assertEqual(
                    caught.exception.category, "provider_identity_mismatch")
                self.assertTrue(caught.exception.dispatched)
        self.assertEqual(supervisor.requests, [])

    def test_unreachable_supervisor_is_pending_without_a_resend(self):
        supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        baseline = self.baseline(supervisor)
        supervisor.addons.clear()
        result = self.verify(supervisor, baseline)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["mismatch_fields"], ["addon_unavailable"])
        self.assertEqual(supervisor.posts, [])


RUNTIME = product_runtime_values()


def self_record(**changes) -> dict:
    record = info(
        SELF.slug, name=SELF.name, version=SELF.version,
        repository=SELF.repository,
    )
    record.update(changes)
    return record


def self_supervisor() -> FakeSupervisor:
    supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
    supervisor.self_record = self_record()
    return supervisor


class LifecycleErrorCodeTests(unittest.TestCase):
    def test_known_response_mismatch_maps_to_contract_error(self):
        self.assertEqual(
            ChangeGovernanceService._lifecycle_error_code(
                "addon_response_contract_mismatch", dispatched=False),
            ErrorCode.OPERATIONAL_CONTRACT_MISMATCH,
        )


class SelfRestartTargetTests(unittest.TestCase):
    """D54: ``self`` or the bound own slug is the self-restart, nothing else."""

    def test_self_names_resolve_to_the_bound_own_slug(self):
        supervisor = self_supervisor()
        for target in ("self", "SELF", "Self", SELF.slug):
            with self.subTest(target=target):
                self.assertEqual(
                    run(gateway(supervisor).self_addon_restart_target(target)),
                    SELF.slug,
                )
        self.assertIsNone(
            run(gateway(supervisor).self_addon_restart_target("core_vlc"))
        )
        self.assertEqual(supervisor.requests, [])

    def test_without_a_native_client_self_has_no_restart_target(self):
        for target in ("self", SELF.slug):
            self.assertIsNone(
                run(gateway(None).self_addon_restart_target(target))
            )

    def test_unknown_self_identity_fails_closed_before_any_request(self):
        supervisor = self_supervisor()
        for target in ("self", "SELF", "core_vlc"):
            with self.subTest(target=target):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(
                            supervisor, self_identity=None
                        ).self_addon_restart_target(target)
                    )
                self.assertEqual(
                    caught.exception.category, "self_addon_identity_unavailable"
                )
        self.assertEqual(supervisor.requests, [])


class SelfRestartPlanningTests(unittest.TestCase):
    def test_plan_binds_the_engineering_baseline_and_self_route(self):
        supervisor = self_supervisor()
        evidence = run(
            gateway(supervisor, runtime=RUNTIME).planning_evidence(
                "restart_self_addon", SELF.slug
            )
        )
        self.assertEqual(evidence["provider"], sa.provider_evidence("self_restart"))
        baseline = evidence["baseline"]
        self.assertEqual(baseline["target_class"], "engineering_addon")
        self.assertEqual(baseline["addon"]["slug"], SELF.slug)
        self.assertEqual(baseline["addon"]["version"], SELF.version)
        self.assertIs(baseline["target_identity"]["authoritative_self_match"], True)
        self.assertEqual(
            baseline["target_identity"]["identity_source"],
            SELF.as_dict()["identity_source"],
        )
        self.assertEqual(baseline["process_instance_id"], "synthetic-hamcp809-process")
        self.assertEqual(baseline["runtime"], RUNTIME)
        self.assertEqual(
            [r.route_key for r in supervisor.requests], ["self_info"]
        )

    def test_any_target_other_than_the_bound_slug_is_refused(self):
        supervisor = self_supervisor()
        for target in ("core_vlc", "self", UPSTREAM_SLUG):
            with self.subTest(target=target):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).planning_evidence(
                            "restart_self_addon", target
                        )
                    )
                self.assertEqual(caught.exception.category, "invalid_request")
        self.assertEqual(supervisor.requests, [])

    def test_self_identity_unavailable_fails_closed(self):
        supervisor = self_supervisor()
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, self_identity=None).planning_evidence(
                    "restart_self_addon", SELF.slug
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.requests, [])
        supervisor.self_record = None
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).planning_evidence(
                    "restart_self_addon", SELF.slug
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        self.assertEqual(supervisor.posts, [])

    def test_self_info_that_disagrees_with_the_bound_identity_is_refused(self):
        for changes in (
            {"slug": "abcd1234_other_synthetic"},
            {"version": "2.18.0"},
            {"name": "Another Synthetic"},
        ):
            with self.subTest(changes=changes):
                supervisor = self_supervisor()
                supervisor.self_record = self_record(**changes)
                with self.assertRaises(LifecycleGatewayError) as caught:
                    run(
                        gateway(supervisor).planning_evidence(
                            "restart_self_addon", SELF.slug
                        )
                    )
                self.assertEqual(
                    caught.exception.category, "self_addon_identity_unavailable"
                )
                self.assertEqual(supervisor.posts, [])

    def test_self_restart_has_only_the_native_provider(self):
        supervisor = self_supervisor()
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor).planning_evidence(
                    "restart_self_addon", SELF.slug, provider=LEGACY_PROVIDER
                )
            )
        self.assertEqual(caught.exception.category, "provider_identity_mismatch")
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(None).planning_evidence(
                    "restart_self_addon", SELF.slug, provider=sa.PROVIDER_ID
                )
            )
        self.assertEqual(caught.exception.category, "provider_unavailable")
        self.assertEqual(supervisor.requests, [])


class SelfRestartDispatchTests(unittest.TestCase):
    def dispatch(self, supervisor, target, *, provider=sa.PROVIDER_ID, before=None,
                 planned="synthetic-hamcp809-process"):
        return run(
            gateway(supervisor).dispatch_self_addon_restart(
                target,
                before_dispatch=before or (lambda: None),
                provider=provider,
                planned_process_instance_id=planned,
            )
        )

    def test_a_process_other_than_the_planned_one_sends_nothing(self):
        # A2-R1-02: a plan made on process A is never sent from process B;
        # a later read on B would otherwise prove a restart that preceded
        # the send.
        supervisor = self_supervisor()
        events = []
        for planned in ("synthetic-process-one", "", None, 7):
            with self.subTest(planned=planned):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    self.dispatch(
                        supervisor, SELF.slug, planned=planned,
                        before=lambda: events.append("before_dispatch"),
                    )
                self.assertEqual(caught.exception.category, "stale_baseline")
                self.assertFalse(caught.exception.dispatched)
        self.assertEqual(events, [])
        self.assertEqual(supervisor.posts, [])

    def test_only_the_caller_relative_route_is_posted(self):
        supervisor = self_supervisor()

        def before():
            supervisor.events.append("before_dispatch")

        result = self.dispatch(supervisor, SELF.slug, before=before)
        self.assertEqual(supervisor.posts, [("/addons/self/restart", ())])
        self.assertNotIn(
            "/addons/{}/restart", [r.template for r in supervisor.requests]
        )
        self.assertEqual(
            supervisor.events, ["before_dispatch", "POST:/addons/self/restart"]
        )
        self.assertEqual(
            result.provider_evidence, sa.provider_evidence("self_restart")
        )
        self.assertEqual(
            result.response["provider_operation"],
            "supervisor_rest_addon_self_restart",
        )

    def test_another_target_or_provider_is_refused_with_zero_posts(self):
        supervisor = self_supervisor()
        for target, provider, category in (
            ("core_vlc", sa.PROVIDER_ID, "invalid_request"),
            ("self", sa.PROVIDER_ID, "invalid_request"),
            (SELF.slug, LEGACY_PROVIDER, "provider_identity_mismatch"),
            (SELF.slug, None, "provider_identity_mismatch"),
        ):
            with self.subTest(target=target, provider=provider):
                with self.assertRaises(LifecycleGatewayError) as caught:
                    self.dispatch(supervisor, target, provider=provider)
                self.assertEqual(caught.exception.category, category)
                self.assertFalse(caught.exception.dispatched)
        self.assertEqual(supervisor.posts, [])

    def test_unknown_or_changed_self_identity_sends_nothing(self):
        supervisor = self_supervisor()
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, self_identity=None).dispatch_self_addon_restart(
                    SELF.slug, before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                    planned_process_instance_id="synthetic-hamcp809-process",
                )
            )
        self.assertEqual(caught.exception.category, "self_addon_identity_unavailable")
        other = SupervisorSelfAddonIdentity(
            slug="abcd1234_other_synthetic", name=SELF.name,
            version=SELF.version, repository=SELF.repository,
        )
        with self.assertRaises(LifecycleGatewayError) as caught:
            run(
                gateway(supervisor, self_identity=other).dispatch_self_addon_restart(
                    SELF.slug, before_dispatch=lambda: None,
                    provider=sa.PROVIDER_ID,
                    planned_process_instance_id="synthetic-hamcp809-process",
                )
            )
        self.assertEqual(caught.exception.category, "invalid_request")
        self.assertEqual(supervisor.posts, [])

    def test_lost_response_is_dispatched_and_never_retried(self):
        supervisor = self_supervisor()
        supervisor.post_failure = sa.TransportFailure(sent=True)
        with self.assertRaises(LifecycleGatewayError) as caught:
            self.dispatch(supervisor, SELF.slug)
        self.assertEqual(caught.exception.category, "indeterminate_dispatch")
        self.assertTrue(caught.exception.dispatched)
        self.assertEqual(supervisor.posts, [("/addons/self/restart", ())])


class SelfRestartVerificationTests(unittest.TestCase):
    """The plan settles from durable evidence on the new process."""

    def baseline(self, supervisor) -> dict:
        return run(
            gateway(supervisor, runtime=RUNTIME).planning_evidence(
                "restart_self_addon", SELF.slug
            )
        )["baseline"]

    def verify(self, supervisor, baseline, *, process, runtime=RUNTIME,
               received=True):
        return run(
            gateway(
                supervisor, process_instance_id=process, runtime=runtime
            ).verify_self_addon_restart(
                SELF.slug,
                baseline=baseline,
                provider_response_received=received,
                provider_evidence=sa.provider_evidence("self_restart"),
            )
        )

    def test_same_process_is_pending_even_when_acknowledged(self):
        supervisor = self_supervisor()
        baseline = self.baseline(supervisor)
        result = self.verify(
            supervisor, baseline, process="synthetic-hamcp809-process"
        )
        self.assertEqual(result["status"], "pending")
        self.assertNotIn("restart_proof", result["evidence"])

    def test_new_process_with_restored_runtime_is_verified(self):
        supervisor = self_supervisor()
        baseline = self.baseline(supervisor)
        for received in (True, False):
            with self.subTest(received=received):
                result = self.verify(
                    supervisor, baseline, process="synthetic-process-two",
                    received=received,
                )
                self.assertEqual(result["status"], "verified")
                self.assertEqual(
                    result["evidence"]["restart_proof"], "process_identity"
                )
        self.assertEqual(supervisor.posts, [])

    def test_new_process_without_restored_runtime_is_pending(self):
        supervisor = self_supervisor()
        baseline = self.baseline(supervisor)
        result = self.verify(
            supervisor, baseline, process="synthetic-process-two",
            runtime={**RUNTIME, "governance_storage_status": "degraded"},
        )
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["mismatch_fields"], ["engineering_runtime"])

    def test_changed_identity_fails_and_unreadable_self_is_pending(self):
        supervisor = self_supervisor()
        baseline = self.baseline(supervisor)
        supervisor.self_record = self_record(version="2.19.1")
        result = self.verify(supervisor, baseline, process="synthetic-process-two")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["mismatch_fields"], ["addon_identity"])
        supervisor.self_record = self_record(slug="abcd1234_other_synthetic")
        result = self.verify(supervisor, baseline, process="synthetic-process-two")
        self.assertEqual(result["status"], "failed")
        supervisor.self_record = None
        result = self.verify(supervisor, baseline, process="synthetic-process-two")
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["mismatch_fields"], ["addon_unavailable"])
        self.assertEqual(supervisor.posts, [])

    def test_a_baseline_for_another_class_is_never_verified(self):
        supervisor = self_supervisor()
        baseline = dict(self.baseline(supervisor), target_class="other_addon")
        result = self.verify(supervisor, baseline, process="synthetic-process-two")
        self.assertEqual(result["status"], "failed")


if __name__ == "__main__":
    unittest.main()
