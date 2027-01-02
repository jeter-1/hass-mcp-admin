"""HAMCP-809 (2.19.0 A2): governed add-on restart end to end.

A plan is created, externally approved and applied through the governance
service over the real lifecycle gateway.  The Supervisor is an in-process
fake; nothing reaches a network or a live system.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import (  # noqa: E402
    ChangePlanRepository,
    ChangePlanStorageError,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

from tests.f3_operational_fixtures import (  # noqa: E402
    ProductRuntimeSnapshot,
    StoreReads,
)
from tests.test_2_1a_beta2_operational_lifecycle import (  # noqa: E402
    Clock,
    LegacyGateway,
)
from tests.test_f3_runtime_integration import (  # noqa: E402
    F3RuntimeIntegration,
    _UnusedExactConfigurationGateway,
)
from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    RUNTIME,
    SELF,
    FakeSupervisor,
    gateway,
    info,
    self_record,
)


SECRET = "hamcp809-service-test-access-secret"


def _with_f3(case, service, lifecycle) -> ChangeGovernanceService:
    service.f3_runtime = F3RuntimeIntegration(
        service=service,
        storage_root=str(service.repository.root),
        configuration_gateway=_UnusedExactConfigurationGateway(),
        backup_gateway=None,
        lifecycle_gateway=lifecycle,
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
        service = await self.started(gateway(self.supervisor, runtime=RUNTIME))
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

        # A second apply never sends again.
        await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(len(self.supervisor.posts), 1)

    async def test_native_plan_refuses_a_changed_addon_with_zero_posts(self):
        service = await self.started(gateway(self.supervisor))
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


class F3NativeAddonRestartTests(GovernedNativeAddonRestartTests):
    """The same plans applied through the F3 runtime, as in production."""

    def service(self, lifecycle) -> ChangeGovernanceService:
        return _with_f3(self, super().service(lifecycle), lifecycle)

    async def test_native_plan_applies_with_one_supervisor_post(self):
        service = await self.started(gateway(self.supervisor, runtime=RUNTIME))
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

    async def test_native_plan_refuses_a_changed_addon_with_zero_posts(self):
        service = await self.started(gateway(self.supervisor))
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        plan = await self.grant(service, created)
        self.supervisor.addons["core_vlc"] = info("core_vlc", version="1.0.1")

        result = await service.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertIs(result["provider_dispatch_occurred"], False)
        self.assertEqual(self.supervisor.posts, [])


class _RestartReads:
    """2.21.1 test 1 (HAMCP-959): what a restart reads of the two stores."""

    async def ended_plans(self, service, count):
        for _ in range(count):
            plan = await self.grant(
                service,
                await service.create_addon_restart_plan(addon_slug="core_vlc"),
            )
            done = await service.apply(plan["plan_id"], plan["plan_hash"])
            self.assertEqual("succeeded_verified", done["task_state"])

    def assert_bounded(self, small, larger):
        for step, reads in larger.items():
            with self.subTest(step=step):
                self.assertEqual((0, 0), (reads.scans, reads.rebuilds))
                self.assertEqual(small[step].records, reads.records)
        self.assertEqual((0, 0), larger["planning"].records)
        self.assertEqual((0, 0), larger["snapshot"].records)


class F3NativeAddonRestartReadsTests(_RestartReads, _ServiceHarness):
    """The restart of another add-on; its check runs inside the apply."""

    async def steps(self, ended):
        self.repository = ChangePlanRepository(
            Path(self.temp.name) / f"store-{ended}" / "plans"
        )
        lifecycle = gateway(self.supervisor)
        service = _with_f3(self, self.service(lifecycle), lifecycle)
        lifecycle.runtime_snapshot = snapshot = ProductRuntimeSnapshot(
            Path(self.temp.name), service=service
        )
        await service.f3_runtime.recover_once("startup")
        await self.ended_plans(service, ended)
        steps = {name: StoreReads(service) for name in ("snapshot", "planning", "apply")}
        with steps["snapshot"]:
            self.assertEqual(ended, snapshot()["governance_plan_count"])
        with steps["planning"]:
            created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        plan = await self.grant(service, created)
        with steps["apply"]:
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        return steps

    async def test_a_restart_reads_the_same_records_in_any_store(self):
        self.assert_bounded(await self.steps(1), await self.steps(8))


class _SupervisorWithAnEffect(FakeSupervisor):
    """It acknowledges the restart; ``at_send`` is what happens meanwhile."""

    at_send = staticmethod(lambda: None)

    async def __call__(self, request):
        answer = await super().__call__(request)
        if request.method == "POST":
            self.at_send()
        return answer


class F3NativeAddonRestartStoreTests(_ServiceHarness):
    """HAMCP-959: an acknowledged restart while the plan store is not healthy.

    The send is acknowledged and the add-on runs unchanged in every test. A
    store with a damaged record does not hold the proof. One that cannot be
    read, or gives no status, holds it. The status comes from the product's own
    snapshot.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.supervisor = _SupervisorWithAnEffect(self.supervisor.addons)
        self.seen = lambda: self.snapshot()
        await self.start_engineering()

    async def start_engineering(self):
        """A start of Engineering: a new process opens the store from disk."""

        self.repository = ChangePlanRepository(self.repository.root)
        lifecycle = gateway(self.supervisor)
        self.current = _with_f3(self, self.service(lifecycle), lifecycle)
        self.snapshot = ProductRuntimeSnapshot(
            Path(self.temp.name), service=self.current
        )
        lifecycle.runtime_snapshot = lambda: self.seen()
        self.checks, verify = [], lifecycle.verify_addon_restart

        async def verified(*args, **kwargs):
            self.checks.append(await verify(*args, **kwargs))
            return self.checks[-1]

        lifecycle.verify_addon_restart = verified
        await self.current.f3_runtime.recover_once("startup")

    def store_status(self):
        return self.snapshot()["governance_storage_status"]

    async def planned(self):
        return await self.current.create_addon_restart_plan(addon_slug="core_vlc")

    async def sent(self, at_send=lambda: None, *, state="observing"):
        """One acknowledged restart; ``at_send`` ran meanwhile."""

        plan = await self.grant(self.current, await self.planned())
        self.supervisor.at_send = at_send
        self.result = await self.current.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIs(self.result["provider_dispatch_occurred"], True)
        self.assertEqual(state, self.result["task_state"], self.result)
        self.assert_one_send()

    def assert_one_send(self):
        self.assertEqual(
            [("/addons/{}/restart", ("core_vlc",))], self.supervisor.posts
        )
        (declaration,) = self.current.f3_runtime.children.declarations_for_task(
            self.result["task_id"]
        )
        self.assertEqual(
            1,
            self.current.f3_runtime.children.get(
                declaration["child_id"]
            ).dispatch_count,
        )

    async def checked(self, *, reads=1):
        """The task's state after the next check, once that is due."""

        self.clock.advance(seconds=121)
        before = len(self.supervisor.events)
        await self.current.f3_runtime.recover_once("periodic")
        self.assertEqual(reads, len(self.supervisor.events) - before)
        self.assert_one_send()
        return self.current.get_execution_task(self.result["task_id"])["state"]

    async def damaging(self):
        """What replaces another plan's file by a damaged one: ``degraded``."""

        (path,) = self.repository.root.rglob(
            f"{(await self.planned())['plan']['plan_id']}.json"
        )

        def damage():
            damaged = path.with_suffix(".new")
            damaged.write_text("{broken", encoding="utf-8")
            os.replace(damaged, path)
            # A change a coarse file clock cannot hide.
            directory = path.parent.stat()
            os.utime(
                path.parent,
                ns=(directory.st_atime_ns, directory.st_mtime_ns + 10**9),
            )

        self.assertEqual("healthy", self.store_status())
        return damage

    def assert_proven_with(self, status):
        """The gateway's last check verified and names the store's status."""

        self.assertEqual("verified", self.checks[-1]["status"])
        evidence = self.checks[-1]["evidence"]
        self.assertEqual("provider_acknowledgement", evidence["restart_proof"])
        self.assertEqual(status, evidence["governance_storage_status"])

    def without_the_directory(self):
        """The store itself raises: one of its directories is not there."""

        operational = self.repository.operational_root
        away = operational.with_name("away")
        operational.rename(away)
        try:
            with self.assertRaises(ChangePlanStorageError):
                self.repository.health()
            values = self.snapshot()
        finally:
            away.rename(operational)
        self.assertEqual("error", values["governance_storage_status"])
        return values

    async def test_a_record_damaged_during_the_send_does_not_hold_the_proof(self):
        await self.sent(await self.damaging(), state="succeeded_verified")
        self.assert_proven_with("degraded")
        self.assertEqual("degraded", self.store_status())
        self.assertEqual("succeeded_verified", await self.checked(reads=0))

    async def test_a_store_damaged_before_the_send_does_not_hold_the_proof(self):
        (await self.damaging())()
        self.assertEqual("degraded", self.store_status())
        await self.sent(state="succeeded_verified")
        self.assert_proven_with("degraded")

    async def server_health(self, detail):
        """The governance block of the tool's own reply.

        A health of its own: other tests can have configured the shared one.
        """

        health = type(compatibility.HEALTH)(governance=self.snapshot.governance)
        with patch.object(compatibility, "HEALTH", health):
            answer = json.loads(
                await compatibility.get_server_health(check_ha=False, detail=detail)
            )
        self.assertIs(True, answer["success"], answer)
        return answer["data"]["governance"]

    async def test_server_health_shows_the_damage_beside_a_proven_restart(self):
        """The restart's own replies do not name it (HAMCP-972)."""

        damage = await self.damaging()
        for detail in ("compact", "full"):
            self.assertEqual(
                "healthy", (await self.server_health(detail))["storage_status"]
            )
        await self.sent(damage, state="succeeded_verified")
        task = self.current.get_execution_task(self.result["task_id"])
        self.assertEqual("succeeded_verified", task["state"])
        for name, reply in (("apply", self.result), ("task", task)):
            with self.subTest(reply=name):
                self.assertNotIn("degraded", json.dumps(reply, default=str))
        for detail in ("compact", "full"):
            with self.subTest(detail=detail):
                self.assertEqual(
                    "degraded", (await self.server_health(detail))["storage_status"]
                )

    async def test_a_healthy_store_is_named_too(self):
        await self.sent(state="succeeded_verified")
        self.assert_proven_with("healthy")

    async def test_a_store_that_stays_unreadable_ends_in_manual_review(self):
        """The wait has the operation's own end, and that end is final."""

        self.seen = self.without_the_directory
        await self.sent()
        end = self.clock() + timedelta(minutes=30)
        state = "observing"
        while state == "observing" and self.clock() < end + timedelta(minutes=5):
            self.clock.advance(seconds=121)
            await self.current.f3_runtime.recover_once("periodic")
            state = self.current.get_execution_task(self.result["task_id"])["state"]
        self.assertEqual("manual_review_required", state)
        self.assertGreater(self.clock(), end)
        self.assert_one_send()
        (lock,) = self.current.f3_runtime.locks.records()
        self.assertEqual(("addon:core_vlc", True), (lock.key, lock.conflict_hold))
        self.seen = lambda: self.snapshot()
        await self.start_engineering()
        self.assertEqual("healthy", self.store_status())
        self.assertEqual("manual_review_required", await self.checked(reads=0))

    async def test_a_store_error_waits_until_the_store_answers_again(self):
        self.seen = self.without_the_directory
        await self.sent()
        self.assertEqual("observing", await self.checked())
        self.assertEqual(
            ("pending", ["governance_storage"]),
            (self.checks[-1]["status"], self.checks[-1]["mismatch_fields"]),
        )
        self.seen = lambda: self.snapshot()
        self.assertEqual("succeeded_verified", await self.checked())
        self.assert_proven_with("healthy")

    async def test_a_missing_status_waits(self):
        def without_a_status():
            values = self.snapshot()
            del values["governance_storage_status"]
            return values

        self.seen = without_a_status
        await self.sent()
        for name, seen in (
            ("no status", without_a_status),
            ("an empty snapshot", dict),
            ("no snapshot", lambda: None),
            ("an unknown status", lambda: {
                **self.snapshot(), "governance_storage_status": "rebuilding",
            }),
        ):
            with self.subTest(name):
                self.seen = seen
                self.assertEqual("observing", await self.checked())
        self.seen = lambda: self.snapshot()
        self.assertEqual("succeeded_verified", await self.checked())


class PlanStorageSummaryTests(_ServiceHarness):
    """2.21.1 test 5: the small read beside the full one it replaces here.

    Both answer the storage status and the plan count; the small one is taken
    as a restart takes it.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.current = self.service(gateway(self.supervisor))
        self.plans = [
            (await self.current.create_addon_restart_plan(addon_slug="core_vlc"))
            ["plan"]["plan_id"]
            for _ in range(3)
        ]

    def path(self, plan_id):
        (path,) = self.repository.root.rglob(f"{plan_id}.json")
        return path

    def reopen(self):
        """What a new start sees."""

        self.repository = ChangePlanRepository(self.repository.root)
        self.current = self.service(gateway(self.supervisor))

    def small(self):
        values = ProductRuntimeSnapshot(
            Path(self.temp.name), service=self.current
        )()
        return values["governance_storage_status"], values["governance_plan_count"]

    def full(self):
        summary = self.current.health_summary()
        return summary["storage_status"], summary["total_plans"]

    async def test_a_healthy_store_answers_the_same(self):
        self.assertEqual(("healthy", 3), self.small())
        self.assertEqual(("healthy", 3), self.full())

    async def test_a_record_damaged_before_the_start_is_seen(self):
        self.path(self.plans[0]).write_text("{broken", encoding="utf-8")
        self.reopen()
        small = self.small()
        self.assertEqual("degraded", small[0])
        self.assertEqual(small, self.full())

    async def test_a_record_replaced_by_a_damaged_one_is_seen(self):
        self.assertEqual("healthy", self.small()[0])
        path = self.path(self.plans[0])
        directory = path.parent.stat()
        damaged = path.with_suffix(".new")
        damaged.write_text("{broken", encoding="utf-8")
        os.replace(damaged, path)
        # A change a coarse file clock cannot hide.
        os.utime(path.parent, ns=(directory.st_atime_ns, directory.st_mtime_ns + 10**9))
        small = self.small()
        self.assertEqual("degraded", small[0])
        self.assertEqual(small, self.full())

    async def test_a_record_damaged_in_place_is_seen_once_it_is_read(self):
        """An accepted loss: damage from outside is found at the next read.

        The full read before every check of a restart would have found it. Now
        the next read of that record does, or the next start of Engineering. A
        file that is written over, as here, leaves its folder as it was; the
        test above replaces the file, and that the folder shows. A precise
        check is planned (HAMCP-971).
        """

        self.assertEqual("healthy", self.small()[0])
        self.path(self.plans[0]).write_text("{broken", encoding="utf-8")
        self.assertEqual("healthy", self.small()[0])
        with self.assertRaises(ChangePlanStorageError):
            self.repository.get(self.plans[0])
        self.assertEqual("degraded", self.small()[0])

    async def test_without_a_service_the_answer_is_an_error(self):
        snapshot = ProductRuntimeSnapshot(Path(self.temp.name))
        snapshot.governance.service = None
        values = snapshot()
        self.assertEqual("error", values["governance_storage_status"])
        self.assertEqual(0, values["governance_plan_count"])

    async def test_an_unreadable_store_is_an_error_not_a_crash(self):
        self.current.health_summary()  # The start's check, before the fault.
        failure = ChangePlanStorageError("synthetic")
        with patch.object(self.repository, "health", side_effect=failure):
            self.assertEqual(("error", 0), self.small())


class AddonHealthAttributionTests(_ServiceHarness):
    """A1-04: health names the provider that serves each add-on operation."""

    OPERATIONS = (
        "restart_addon",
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
        operations = self.operations(gateway(self.supervisor))
        for operation in self.OPERATIONS:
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
        operations = self.operations(gateway(None))
        for operation in self.OPERATIONS:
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


class SupervisorEvidenceNormalizationTests(_ServiceHarness):
    """A native plan must carry the code-owned evidence exactly."""

    async def native_plan(self):
        service = await self.started(gateway(self.supervisor))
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
        lifecycle = gateway(
            self.supervisor, process_instance_id=process, runtime=runtime
        )
        if runtime is None:
            # The product's own values over the store of the running service.
            lifecycle.runtime_snapshot = lambda: self.snapshot()
        return lifecycle

    def service(self, lifecycle) -> ChangeGovernanceService:
        service = super().service(lifecycle)
        self.snapshot = ProductRuntimeSnapshot(
            Path(self.temp.name), service=service
        )
        return service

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

    async def test_unknown_self_identity_refuses_every_restart_plan(self):
        lifecycle = gateway(self.supervisor, self_identity=None)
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

        other = await self.started(gateway(None))
        with self.assertRaises(GovernanceError):
            await other.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(self.supervisor.posts, [])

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


class F3SelfAddonRestartTests(_RestartReads, GovernedSelfAddonRestartTests):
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

    def new_process(self, name="synthetic-process-two"):
        """A new process: it opens the store from disk."""

        self.repository = ChangePlanRepository(self.repository.root)
        return self.service(self.lifecycle(name))

    async def product_pass(self, service, trigger):
        """The product's own recovery pass.

        A start also checks the stored records, and then removes old plans.
        """

        with (
            patch.object(
                application,
                "GOVERNANCE",
                SimpleNamespace(service=service, restricted=False),
            ),
            patch.object(
                application, "_recover_each_direct_control", AsyncMock()
            ),
        ):
            await application._run_f3_recovery_pass(
                trigger, strict=trigger == "startup"
            )
            if trigger == "startup":
                service.health_summary()
                application._run_start_retention()

    def lapse(self, service):
        """The old process's lock lease outlives it (HAMCP-752)."""

        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)

    async def restarted(self, ended=0, *, aged=False):
        """Engineering after its own restart, with nothing checked yet."""

        service = await self.started(self.lifecycle())
        await self.ended_plans(service, ended)
        if aged:
            self.clock.advance(days=91)
        created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        return self.new_process(), result

    def task_state(self, service, result):
        return service.get_execution_task(result["task_id"])["state"]

    async def test_a_start_that_removes_ended_plans_still_verifies(self):
        """2.21.1 test 2 (HAMCP-960): the start removes them by their age."""

        service, result = await self.restarted(2, aged=True)
        self.assertEqual(3, self.snapshot()["governance_plan_count"])
        await self.product_pass(service, "startup")
        self.assertEqual(1, self.snapshot()["governance_plan_count"])
        self.assertEqual("observing", self.task_state(service, result))
        self.lapse(service)
        await self.product_pass(service, "periodic")
        self.assertEqual("succeeded_verified", self.task_state(service, result))
        self.assertEqual(1, self.supervisor.posts.count(SELF_POST))
        self.assertEqual(1, self.dispatch_count(service, result))

    async def checked(self, service):
        """The next check, once it is due again."""

        self.clock.advance(seconds=120)
        await self.product_pass(service, "periodic")

    async def test_a_wrong_new_process_never_verifies(self):
        """2.21.1 test 4: what the proof still compares."""

        service, result = await self.restarted()
        await self.product_pass(service, "startup")
        self.lapse(service)
        real, values = self.snapshot, self.snapshot()
        for change in (
            {"governance_storage_status": "degraded"},
            {"build_sha": "another-build"},
            {"audit_write_failures": 1},
        ):
            with self.subTest(change):
                self.snapshot = lambda: {**values, **change}
                reads = len(self.supervisor.events)
                await self.checked(service)
                self.assertGreater(len(self.supervisor.events), reads)
                self.assertEqual("observing", self.task_state(service, result))
        self.snapshot = real
        # They were all that was missing.
        await self.checked(service)
        self.assertEqual("succeeded_verified", self.task_state(service, result))
        self.assertEqual([SELF_POST], self.supervisor.posts)

    async def test_an_unhealthy_audit_storage_never_verifies(self):
        """2.21.1 test 4: also with no failed write, as without an audit target."""

        service, result = await self.restarted()
        await self.product_pass(service, "startup")
        self.lapse(service)
        real, values = self.snapshot, self.snapshot()
        self.assertEqual(0, values["audit_write_failures"])
        self.snapshot = lambda: {**values, "audit_storage_status": "unavailable"}
        reads = len(self.supervisor.events)
        await self.checked(service)
        self.assertGreater(len(self.supervisor.events), reads)
        self.assertEqual("observing", self.task_state(service, result))
        self.snapshot = real
        # It was all that was missing.
        await self.checked(service)
        self.assertEqual("succeeded_verified", self.task_state(service, result))
        self.assertEqual([SELF_POST], self.supervisor.posts)

    async def steps(self, ended):
        self.repository = ChangePlanRepository(
            Path(self.temp.name) / f"store-{ended}" / "plans"
        )
        service = await self.started(self.lifecycle())
        await self.ended_plans(service, ended)
        steps = {name: StoreReads(service) for name in ("snapshot", "planning", "apply")}
        with steps["snapshot"]:
            self.assertEqual(ended, self.snapshot()["governance_plan_count"])
        with steps["planning"]:
            created = await service.create_addon_restart_plan(addon_slug="self")
        plan = await self.grant(service, created)
        with steps["apply"]:
            result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        service = self.new_process()
        await self.product_pass(service, "startup")
        self.lapse(service)
        with StoreReads(service) as steps["check"]:
            await service.f3_runtime.recover_once("periodic")
        self.assertEqual("succeeded_verified", self.task_state(service, result))
        return steps

    async def test_a_restart_reads_the_same_records_in_any_store(self):
        self.assert_bounded(await self.steps(1), await self.steps(8))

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

        other = await self.started(gateway(None))
        result = await other.apply(plan["plan_id"], plan["plan_hash"])

        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertEqual(self.supervisor.posts, [])


if __name__ == "__main__":
    unittest.main()
