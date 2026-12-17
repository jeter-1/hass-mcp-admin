"""HAMCP-809 (2.19.0 A2): governed add-on restart end to end.

A plan is created, externally approved and applied through the governance
service over the real lifecycle gateway.  The Supervisor is an in-process
fake; nothing reaches a network or a live system.
"""

from __future__ import annotations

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
    FakeSupervisor,
    LegacyProvider,
    gateway,
    info,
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


class GovernedNativeAddonRestartTests(unittest.IsolatedAsyncioTestCase):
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
        service = super().service(lifecycle)
        service.f3_runtime = F3RuntimeIntegration(
            service=service,
            storage_root=str(Path(self.temp.name) / "plans"),
            configuration_gateway=_UnusedExactConfigurationGateway(),
            backup_gateway=None,
            lifecycle_gateway=lifecycle,
            provider_identity_reader=_provider_identity,
            retention_days=90,
        )
        return service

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


if __name__ == "__main__":
    unittest.main()
