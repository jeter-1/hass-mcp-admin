"""HAMCP-809 (2.19.0 A2): governed add-on restart end to end.

A plan is created, externally approved and applied through the governance
service over the real lifecycle gateway.  The Supervisor is an in-process
fake; nothing reaches a network or a live system.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleProviderError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402

from tests.test_2_1a_beta2_operational_lifecycle import (  # noqa: E402
    Clock,
    LegacyGateway,
)
from tests.test_f3_runtime_integration import (  # noqa: E402
    F3RuntimeIntegration,
    _provider_identity,
    _UnusedExactConfigurationGateway,
)
from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    RUNTIME,
    SELF,
    UPSTREAM_SLUG,
    FakeSupervisor,
    LegacyProvider,
    gateway,
    info,
    self_record,
)


SECRET = "hamcp809-service-test-access-secret"


class RecordingLegacyProvider(LegacyProvider):
    """Refuses the send after recording it: the route is under test."""

    async def restart_addon(self, slug: str, *, before_dispatch):
        self.calls.append(("restart_addon", slug))
        await before_dispatch()
        raise OperationalLifecycleProviderError(
            "operation_rejected", dispatched=True
        )


def _with_f3(case, service, lifecycle) -> ChangeGovernanceService:
    service.f3_runtime = F3RuntimeIntegration(
        service=service,
        storage_root=str(Path(case.temp.name) / "plans"),
        configuration_gateway=_UnusedExactConfigurationGateway(),
        backup_gateway=None,
        lifecycle_gateway=lifecycle,
        provider_identity_reader=_provider_identity,
        retention_days=90,
    )
    return service


class _ServiceHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.repository = ChangePlanRepository(Path(self.temp.name) / "plans")
        self.audit = AuditLogger(
            str(Path(self.temp.name) / "audit.jsonl"), SECRET
        )
        self.supervisor = FakeSupervisor({"core_vlc": info("core_vlc")})
        self.legacy = RecordingLegacyProvider()
        self.telemetry, self.context = begin_request("hamcp809-request")
        self.telemetry.caller_id = "mcp-requester"

    async def asyncTearDown(self):
        end_request(self.context)
        self.temp.cleanup()

    def service(self, lifecycle) -> ChangeGovernanceService:
        return ChangeGovernanceService(
            self.repository,
            LegacyGateway(),
            self.audit,
            now=self.clock,
            sensitive_values=(SECRET,),
            lifecycle_gateway=lifecycle,
        )

    async def started(self, lifecycle) -> ChangeGovernanceService:
        service = self.service(lifecycle)
        runtime = getattr(service, "f3_runtime", None)
        if runtime is not None:
            await runtime.recover_once("startup")
        return service

    async def grant(self, service, created):
        plan = created["plan"]
        pending = service.approve(plan["plan_id"], plan["plan_hash"])
        _, csrf = await service.issue_external_csrf(
            plan["plan_id"], pending["challenge_id"]
        )
        result = await service.decide_external_approval(
            plan_id=plan["plan_id"],
            challenge_id=pending["challenge_id"],
            expected_plan_hash=plan["plan_hash"],
            approval_kind="apply",
            approval_action=pending["approval_action"],
            csrf_nonce=csrf,
            decision="approve",
            approver_principal="home_assistant_admin_ingress:fixture",
        )
        if result.get("status") == "approval_pending":
            _, csrf = await service.issue_external_csrf(
                plan["plan_id"], result["challenge_id"]
            )
            await service.decide_external_approval(
                plan_id=plan["plan_id"],
                challenge_id=result["challenge_id"],
                expected_plan_hash=plan["plan_hash"],
                approval_kind="apply",
                approval_action=result["approval_action"],
                csrf_nonce=csrf,
                decision="approve",
                approver_principal="home_assistant_admin_ingress:fixture",
            )
        return plan


class GovernedNativeAddonRestartTests(_ServiceHarness):
    async def test_native_plan_applies_with_one_supervisor_post(self):
        service = await self.started(gateway(self.supervisor, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operational.provider, sa.PROVIDER_ID)
        self.assertEqual(self.supervisor.posts, [])
        plan = await self.grant(service, created)

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["status"], "applied")
        self.assertEqual(
            self.supervisor.posts, [("/addons/{}/restart", ("core_vlc",))]
        )
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)
        self.assertEqual(persisted.operational.verification.status, "verified")
        self.assertEqual(self.legacy.calls, [])

        # A second apply never sends again.
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(len(self.supervisor.posts), 1)

    async def test_native_plan_refuses_a_changed_addon_with_zero_posts(self):
        service = await self.started(gateway(self.supervisor, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        plan = await self.grant(service, created)
        self.supervisor.addons["core_vlc"] = info("core_vlc", version="1.0.1")

        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(raised.exception.code, ErrorCode.STALE_TARGET_STATE)
        self.assertEqual(self.supervisor.posts, [])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)
        self.assertIs(persisted.operational.dispatch["dispatched"], False)

    async def test_plan_from_before_the_upgrade_applies_through_ha_mcp(self):
        # Made by a runtime with no native client (beta.23 shape) ...
        old = await self.started(gateway(None, legacy=self.legacy))
        created = await old.create_addon_restart_plan(addon_slug="core_vlc")
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        plan = await self.grant(old, created)

        # ... and applied after the upgrade, with the native client present.
        new = await self.started(gateway(self.supervisor, legacy=self.legacy))
        await new.apply(plan["plan_id"], plan["plan_hash"])

        self.assertIn(("restart_addon", "core_vlc"), self.legacy.calls)
        self.assertEqual(self.supervisor.posts, [])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)


class F3NativeAddonRestartTests(GovernedNativeAddonRestartTests):
    """The same plans applied through the F3 runtime, as in production."""

    def service(self, lifecycle) -> ChangeGovernanceService:
        return _with_f3(self, super().service(lifecycle), lifecycle)

    async def test_native_plan_applies_with_one_supervisor_post(self):
        service = await self.started(gateway(self.supervisor, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        plan = await self.grant(service, created)

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "succeeded_verified", result)
        self.assertEqual(
            self.supervisor.posts, [("/addons/{}/restart", ("core_vlc",))]
        )
        declaration = service.f3_runtime.children.declarations_for_task(
            result["task_id"]
        )[0]
        record = service.f3_runtime.children.get(declaration["child_id"])
        self.assertEqual(record.dispatch_count, 1)
        self.assertEqual(self.legacy.calls, [])

    async def test_native_plan_refuses_a_changed_addon_with_zero_posts(self):
        service = await self.started(gateway(self.supervisor, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        plan = await self.grant(service, created)
        self.supervisor.addons["core_vlc"] = info("core_vlc", version="1.0.1")

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.supervisor.posts, [])

    async def test_plan_from_before_the_upgrade_applies_through_ha_mcp(self):
        old = await self.started(gateway(None, legacy=self.legacy))
        created = await old.create_addon_restart_plan(addon_slug="core_vlc")
        self.assertEqual(
            self.repository.get(created["plan"]["plan_id"]).operational.provider,
            LEGACY_PROVIDER,
        )
        plan = await self.grant(old, created)

        new = await self.started(gateway(self.supervisor, legacy=self.legacy))
        result = await new.apply(plan["plan_id"], plan["plan_hash"])

        # The fake ha-mcp provider refuses after the send: the route is the
        # point, not the outcome.
        self.assertEqual(result["task_state"], "failed_post_dispatch")
        self.assertEqual(
            [call for call in self.legacy.calls if call[0] == "restart_addon"],
            [("restart_addon", "core_vlc")],
        )
        self.assertEqual(self.supervisor.posts, [])


class AddonHealthAttributionTests(_ServiceHarness):
    """A1-04: health names the provider that serves each add-on operation."""

    NATIVE_ONLY = (
        "restart_self_addon",
        "start_addon",
        "stop_addon",
        "update_addon",
        "set_addon_options",
    )

    def operations(self, lifecycle):
        return self.service(lifecycle).health_summary()[
            "operational_administration"
        ]["operations"]

    async def test_native_operations_are_attributed_without_ha_mcp(self):
        operations = self.operations(gateway(self.supervisor, legacy=None))
        for operation in ("restart_addon", *self.NATIVE_ONLY):
            with self.subTest(operation=operation):
                health = operations[operation]
                self.assertEqual(health["provider_identity"], sa.PROVIDER_ID)
                self.assertEqual(health["provider_availability"], "available")
                self.assertEqual(
                    health["provider_contract"], sa.PROVIDER_CONTRACT_MODEL
                )
                self.assertEqual(health["provider_contract_status"], "exact")
                self.assertEqual(health["fallback"], "none")

    async def test_without_the_supervisor_client_nothing_claims_it(self):
        operations = self.operations(gateway(None, legacy=self.legacy))
        for operation in self.NATIVE_ONLY:
            with self.subTest(operation=operation):
                health = operations[operation]
                self.assertEqual(health["provider_identity"], sa.PROVIDER_ID)
                self.assertEqual(
                    health["provider_availability"], "unavailable"
                )
                self.assertEqual(
                    health["provider_contract_status"],
                    "unavailable_or_unverified",
                )
        # An add-on restart without the native client stays on ha-mcp.
        self.assertNotEqual(
            operations["restart_addon"]["provider_identity"], sa.PROVIDER_ID
        )


class UpstreamAddonPlanTests(_ServiceHarness):
    """The add-on that serves ha-mcp: native now, an old plan as it was."""

    async def test_a_plan_from_before_keeps_its_class_and_goes_to_ha_mcp(self):
        old = await self.started(gateway(None, legacy=self.legacy))
        created = await old.create_addon_restart_plan(addon_slug=UPSTREAM_SLUG)
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operational.provider, LEGACY_PROVIDER)
        self.assertEqual(
            persisted.operational.baseline["target_class"], "upstream_ha_mcp_addon"
        )
        plan = await self.grant(old, created)

        self.supervisor.addons[UPSTREAM_SLUG] = info(UPSTREAM_SLUG)
        new = await self.started(gateway(self.supervisor, legacy=self.legacy))
        await new.apply(plan["plan_id"], plan["plan_hash"])

        # The fake ha-mcp provider refuses after the send; the route is the
        # point.  The Supervisor saw no request at all, not even a read.
        self.assertEqual(
            [call for call in self.legacy.calls if call[0] == "restart_addon"],
            [("restart_addon", UPSTREAM_SLUG)],
        )
        self.assertEqual(self.supervisor.requests, [])


class SupervisorEvidenceNormalizationTests(_ServiceHarness):
    """A native plan must carry the code-owned evidence exactly."""

    async def native_plan(self):
        service = await self.started(gateway(self.supervisor, legacy=self.legacy))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        self.plan_hash = created["plan"]["plan_hash"]
        return service, self.repository.get(created["plan"]["plan_id"])

    def with_constraints(self, plan, constraints):
        evidence = dict(plan.operational.provider_capability_evidence)
        evidence["argument_constraints"] = constraints
        return replace(
            plan,
            operational=replace(
                plan.operational, provider_capability_evidence=evidence
            ),
        )

    async def test_exact_evidence_is_accepted(self):
        service, plan = await self.native_plan()
        service._require_current_normalization(plan)

    async def test_argument_constraints_differing_in_any_key_are_refused(self):
        service, plan = await self.native_plan()
        exact = dict(sa.provider_evidence("restart")["argument_constraints"])
        self.assertEqual(
            set(exact),
            {"action", "other_actions_allowed", "arbitrary_arguments_allowed"},
        )
        variants = {"extra_key": exact | {"slug_pattern": "*"}, "empty": {}}
        for key in exact:
            variants[f"{key}:missing"] = {
                k: v for k, v in exact.items() if k != key
            }
            variants[f"{key}:changed"] = exact | {
                key: "start" if key == "action" else True
            }
            variants[f"{key}:none"] = exact | {key: None}
        for name, constraints in variants.items():
            with self.subTest(variant=name):
                with self.assertRaises(GovernanceError) as raised:
                    service._require_current_normalization(
                        self.with_constraints(plan, constraints)
                    )
                self.assertEqual(
                    raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH
                )
                self.assertEqual(
                    raised.exception.details["reason"],
                    "operational_plan_contract_mismatch",
                )

    async def test_a_tampered_persisted_plan_is_never_dispatched(self):
        service, plan = await self.native_plan()
        exact = sa.provider_evidence("restart")["argument_constraints"]
        self.repository.save(
            self.with_constraints(plan, exact | {"action": "stop"})
        )

        with self.assertRaises(GovernanceError):
            service.approve(plan.plan_id, self.plan_hash)
        with self.assertRaises(GovernanceError):
            await service.apply(plan.plan_id, self.plan_hash)
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.legacy.calls, [])


SELF_POST = ("/addons/self/restart", ())
RUNTIME_BINDING_FIELDS = (
    "server_version",
    "build_sha",
    "registered_tool_count",
    "engineering_tool_count",
    "delegated_tool_count",
)


class GovernedSelfAddonRestartTests(_ServiceHarness):
    """D54: Engineering restarts itself only over ``/addons/self/restart``.

    The restart ends the process that sent it, so the apply leaves the plan
    pending; a later process settles it from the persisted baseline.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor.self_record = self_record()

    def lifecycle(self, process: str = "synthetic-process-one", runtime=None):
        return gateway(
            self.supervisor,
            legacy=self.legacy,
            process_instance_id=process,
            runtime=RUNTIME if runtime is None else runtime,
        )

    async def settle_on_new_process(self, plan):
        """Reconcile once on a fresh process, as startup does."""

        service = await self.started(self.lifecycle("synthetic-process-two"))
        await service.reconcile_operational_plans(trigger="startup")
        return service

    def assert_settled(self, plan_id):
        persisted = self.repository.get(plan_id)
        self.assertEqual(persisted.status.value, "applied")
        self.assertEqual(persisted.operational.verification.status, "verified")
        self.assertEqual(
            persisted.operational.verification.evidence.get("restart_proof"),
            "process_identity",
        )

    async def test_self_names_plan_the_self_restart_operation(self):
        service = await self.started(self.lifecycle())
        for requested in ("self", "SELF", "Self", SELF.slug):
            with self.subTest(requested=requested):
                created = await service.create_addon_restart_plan(
                    addon_slug=requested
                )
                persisted = self.repository.get(created["plan"]["plan_id"])
                self.assertEqual(
                    persisted.operation.value, "restart_self_addon"
                )
                self.assertEqual(persisted.target_id, SELF.slug)
                self.assertEqual(persisted.operational.provider, sa.PROVIDER_ID)
                self.assertEqual(
                    persisted.operational.provider_capability_evidence,
                    sa.provider_evidence("self_restart"),
                )
                self.assertEqual(
                    persisted.operational.baseline["target_class"],
                    "engineering_addon",
                )
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.legacy.calls, [])

    async def test_unknown_self_identity_refuses_every_restart_plan(self):
        lifecycle = gateway(self.supervisor, legacy=self.legacy, self_identity=None)
        service = await self.started(lifecycle)
        for requested in ("self", "SELF", "core_vlc"):
            with self.subTest(requested=requested):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(addon_slug=requested)
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.SELF_ADDON_IDENTITY_UNAVAILABLE,
                )
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.legacy.calls, [])

    async def test_apply_sends_once_and_settles_on_the_new_process(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        await service.apply(plan["plan_id"], plan["plan_hash"])

        # The restart has not happened yet in this process: pending, never
        # failed, and exactly the caller-relative route was sent.
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 1)
        self.assertNotEqual(persisted.status.value, "failed")
        self.assertNotEqual(
            persisted.operational.verification.status, "failed"
        )

        await self.settle_on_new_process(plan)

        self.assert_settled(plan["plan_id"])
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        self.assertEqual(self.legacy.calls, [])

    async def test_the_same_process_never_settles_or_resends(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        await service.apply(plan["plan_id"], plan["plan_hash"])

        await service.reconcile_operational_plans(trigger="periodic")

        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(
            persisted.operational.verification.status, "verified"
        )
        self.assertNotIn(
            "restart_proof", persisted.operational.verification.evidence
        )
        self.assertEqual(self.supervisor.posts, [SELF_POST])

    async def test_changed_own_addon_is_refused_with_zero_posts(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        self.supervisor.self_record = self_record(version="2.19.1")

        with self.assertRaises(GovernanceError):
            await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(self.supervisor.posts, [])
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)

    async def apply_from_another_process(self, plan):
        """Apply a plan made on process one from process two (A2-R1-02)."""

        other = await self.started(self.lifecycle("synthetic-process-two"))
        with self.assertRaises(GovernanceError):
            await other.apply(plan["plan_id"], plan["plan_hash"])
        return other

    async def test_a_process_change_before_dispatch_is_refused(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        other = await self.apply_from_another_process(plan)

        # Nothing was sent, and the new process never reads the earlier
        # process change as the plan's restart.
        self.assertEqual(self.supervisor.posts, [])
        await other.reconcile_operational_plans(trigger="startup")
        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(persisted.status.value, "applied")
        self.assertNotEqual(
            persisted.operational.verification.status, "verified"
        )
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)

    async def apply_after_runtime_drift(self, service, plan):
        """Apply a plan whose runtime snapshot changed (A1-01, D54)."""

        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.STALE_TARGET_STATE)
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)

    async def assert_refused_before_the_boundary(self, service, plan):
        """A transport refusal before ``before_dispatch`` (A1-02)."""

        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.AUTHORIZATION_FAILURE)
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.status, PlanStatus.APPROVED)
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)

    async def test_a_transport_refusal_before_the_boundary_records_no_dispatch(self):
        # A1-02: a missing token is refused by the transport's precheck,
        # before the caller records intent or marks a provider send.
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        self.supervisor.precheck_failure = sa.SupervisorAddonError(
            "permission_failure"
        )

        await self.assert_refused_before_the_boundary(service, plan)

        self.assertEqual(self.supervisor.prechecks, ["self_restart"])
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(self.legacy.calls, [])

    async def test_a_runtime_change_before_dispatch_is_refused(self):
        # The same process, but the server it runs is not the one the plan
        # was approved on: each D54 runtime field alone refuses the send.
        for field in RUNTIME_BINDING_FIELDS:
            with self.subTest(field=field):
                runtime = dict(RUNTIME)
                service = await self.started(self.lifecycle(runtime=runtime))
                created = await service.create_addon_restart_plan(
                    addon_slug="self"
                )
                plan = await self.grant(service, created)
                runtime[field] = (
                    runtime[field] + 1
                    if isinstance(runtime[field], int)
                    else f"{runtime[field]}-changed"
                )

                await self.apply_after_runtime_drift(service, plan)

                self.assertEqual(self.supervisor.posts, [])
                self.assertEqual(self.legacy.calls, [])

    async def test_a_lost_response_without_a_restart_never_verifies(self):
        await self.lost_response_never_verifies(sa.TransportFailure(sent=True))

    async def test_an_unconnected_send_past_the_boundary_never_verifies(self):
        # A1-02: after before_dispatch and the send marker, even a failure
        # that never connected is read back, never reported unsent.
        await self.lost_response_never_verifies(sa.TransportFailure(sent=False))

    async def lost_response_never_verifies(self, failure):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        self.supervisor.post_failure = failure

        try:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        except GovernanceError:
            pass
        await service.reconcile_operational_plans(trigger="periodic")

        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(
            persisted.operational.verification.status, "verified"
        )
        self.assertEqual(self.supervisor.posts, [SELF_POST])

        # A genuine restart after the send then settles it, from one send,
        # once the read-back is due again.
        self.supervisor.post_failure = None
        self.clock.advance(seconds=3600)
        await self.settle_on_new_process(plan)
        self.assert_settled(plan["plan_id"])
        self.assertEqual(self.supervisor.posts, [SELF_POST])

    async def test_self_restart_plan_without_the_native_client_is_refused(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        other = await self.started(gateway(None, legacy=self.legacy))
        with self.assertRaises(GovernanceError):
            await other.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(
            [call for call in self.legacy.calls if call[0] == "restart_addon"],
            [],
        )

    async def self_plan(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        return service, self.repository.get(created["plan"]["plan_id"])

    def with_operational(self, plan, **changes):
        return replace(plan, operational=replace(plan.operational, **changes))

    def assert_contract_mismatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            service._require_current_normalization(plan)
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(
            raised.exception.details["reason"],
            "operational_plan_contract_mismatch",
        )

    async def test_self_plan_normalization_holds_the_self_evidence(self):
        service, plan = await self.self_plan()
        self.assertEqual(
            plan.operational.provider_capability_evidence,
            sa.provider_evidence("self_restart"),
        )
        service._require_current_normalization(plan)

        # The slug-path restart evidence on a self plan, or the self
        # evidence on any other provider, is not the self-restart contract.
        self.assert_contract_mismatch(
            service,
            self.with_operational(
                plan,
                provider_capability_evidence=sa.provider_evidence("restart"),
            ),
        )
        self.assert_contract_mismatch(
            service, self.with_operational(plan, provider=LEGACY_PROVIDER)
        )


class F3SelfAddonRestartTests(GovernedSelfAddonRestartTests):
    """The same self-restart plans through the F3 runtime, as in production."""

    def service(self, lifecycle) -> ChangeGovernanceService:
        return _with_f3(self, super().service(lifecycle), lifecycle)

    async def settle_on_new_process(self, plan):
        # Startup recovery on the new process is the only settle path. The
        # old process's lock lease outlives it; inside the prompt window the
        # child is read once that lease lapses (HAMCP-752).
        service = self.service(self.lifecycle("synthetic-process-two"))
        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)
        await service.f3_runtime.recover_once("startup")
        return service

    def dispatch_count(self, service, result):
        declaration = service.f3_runtime.children.declarations_for_task(
            result["task_id"]
        )[0]
        return service.f3_runtime.children.get(
            declaration["child_id"]
        ).dispatch_count

    @staticmethod
    def child_outcome(result):
        (child,) = result["execution_task"]["verification_summary"]["children"]
        return child["normalized_outcome"]

    async def test_apply_sends_once_and_settles_on_the_new_process(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "observing", result)
        self.assertIs(result["provider_dispatch_occurred"], True)
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        self.assertEqual(self.dispatch_count(service, result), 1)

        # The new process before the old lease lapses: it waits, never fails.
        early = await self.started(self.lifecycle("synthetic-process-two"))
        waiting = early.get_execution_task(result["task_id"])
        self.assertEqual(waiting["state"], "observing", waiting)
        self.assertNotEqual(self.repository.get(plan["plan_id"]).status.value, "failed")
        self.assertEqual(self.supervisor.posts, [SELF_POST])

        settled = await self.settle_on_new_process(plan)

        task = settled.get_execution_task(result["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)
        self.assertEqual(task["verification_summary"]["status"], "verified")
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        self.assertEqual(self.dispatch_count(settled, result), 1)
        self.assertEqual(self.legacy.calls, [])

    async def test_the_same_process_never_settles_or_resends(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)
        reads = len(self.supervisor.events)

        await service.f3_runtime.recover_once("periodic")

        # The child was read again and the old process is still the one
        # running: still observing, one send.
        self.assertGreater(len(self.supervisor.events), reads)
        task = service.get_execution_task(result["task_id"])
        self.assertEqual(task["state"], "observing", task)
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        self.assertEqual(self.dispatch_count(service, result), 1)

    async def test_changed_own_addon_is_refused_with_zero_posts(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        self.supervisor.self_record = self_record(version="2.19.1")

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.supervisor.posts, [])

    async def apply_from_another_process(self, plan):
        other = await self.started(self.lifecycle("synthetic-process-two"))
        result = await other.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.f3_result = result
        return other

    async def assert_refused_before_the_boundary(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.dispatch_count(service, result), 0)

    async def apply_after_runtime_drift(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.dispatch_count(service, result), 0)
        self.assertEqual(self.child_outcome(result), "preflight_rejected")

    async def test_a_process_change_before_dispatch_is_refused(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        other = await self.apply_from_another_process(plan)

        self.assertEqual(self.supervisor.posts, [])
        # A1-01: the refusal is the preflight's, before any dispatch step.
        self.assertEqual(
            self.child_outcome(self.f3_result), "preflight_rejected"
        )
        await other.f3_runtime.recover_once("periodic")
        task = other.get_execution_task(self.f3_result["task_id"])
        self.assertNotEqual(task["state"], "succeeded_verified", task)
        self.assertEqual(self.dispatch_count(other, self.f3_result), 0)

    async def test_a_lost_response_without_a_restart_never_verifies(self):
        await self.lost_response_never_verifies(sa.TransportFailure(sent=True))

    async def test_an_unconnected_send_past_the_boundary_never_verifies(self):
        # A1-02: after before_dispatch and the send marker, even a failure
        # that never connected is read back, never reported unsent.
        await self.lost_response_never_verifies(sa.TransportFailure(sent=False))

    async def lost_response_never_verifies(self, failure):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        self.supervisor.post_failure = failure

        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIs(result["provider_dispatch_occurred"], True, result)
        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)
        await service.f3_runtime.recover_once("periodic")

        task = service.get_execution_task(result["task_id"])
        self.assertNotEqual(task["state"], "succeeded_verified", task)
        self.assertEqual(self.supervisor.posts, [SELF_POST])

        # A genuine restart after the send then settles it, from one send.
        self.supervisor.post_failure = None
        settled = await self.settle_on_new_process(plan)
        task = settled.get_execution_task(result["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)
        self.assertEqual(self.supervisor.posts, [SELF_POST])
        self.assertEqual(self.dispatch_count(settled, result), 1)

    async def test_self_restart_plan_without_the_native_client_is_refused(self):
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)

        other = await self.started(gateway(None, legacy=self.legacy))
        result = await other.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertEqual(self.supervisor.posts, [])
        self.assertEqual(
            [call for call in self.legacy.calls if call[0] == "restart_addon"],
            [],
        )


if __name__ == "__main__":
    unittest.main()
