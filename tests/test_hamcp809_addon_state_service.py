"""HAMCP-809 (2.19.0 A2): governed add-on start and stop end to end.

``create_addon_restart_plan`` takes an opt-in ``action``; ``start`` and
``stop`` plan their own operations over the native Supervisor client. A plan
is created, externally approved and applied through the governance service,
with and without the F3 runtime. The Supervisor is an in-process fake.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sys
import unittest
import unittest.mock


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    SELF,
    UPSTREAM_SLUG,
    FakeSupervisor,
    gateway,
    info,
)
from tests.test_hamcp809_addon_restart_service import (  # noqa: E402
    _ServiceHarness,
    _with_f3,
)


ACTIONS = {
    "start": ("start_addon", "stopped", "started"),
    "stop": ("stop_addon", "started", "stopped"),
}


class StatefulSupervisor(FakeSupervisor):
    """A start or stop POST moves the add-on when ``moves`` is set."""

    def __init__(self, addons):
        super().__init__(addons)
        self.moves = True

    async def __call__(self, request: sa.AddonRequest):
        result = await super().__call__(request)
        if request.method == "POST" and self.moves:
            slug = request.values[0]
            state = {"start": "started", "stop": "stopped"}.get(
                request.route_key
            )
            if state is not None and slug in self.addons:
                self.addons[slug] = {**self.addons[slug], "state": state}
        return result


class GovernedAddonStateTests(_ServiceHarness):
    def supervisor_for(self, action: str) -> StatefulSupervisor:
        _, before, _ = ACTIONS[action]
        self.supervisor = StatefulSupervisor(
            {"core_vlc": info("core_vlc", state=before)}
        )
        return self.supervisor

    def lifecycle(self):
        return gateway(self.supervisor, legacy=self.legacy)

    def post(self, action):
        return (f"/addons/{{}}/{action}", ("core_vlc",))

    async def planned(self, action):
        self.supervisor_for(action)
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(
            addon_slug="core_vlc", action=action
        )
        return service, created

    async def test_action_plans_its_own_native_operation(self):
        for action, (operation, before, expected) in ACTIONS.items():
            with self.subTest(action=action):
                service, created = await self.planned(action)
                persisted = self.repository.get(created["plan"]["plan_id"])
                self.assertEqual(persisted.operation.value, operation)
                self.assertEqual(persisted.target_id, "core_vlc")
                self.assertEqual(persisted.operational.provider, sa.PROVIDER_ID)
                self.assertEqual(
                    persisted.operational.provider_capability_evidence,
                    sa.provider_evidence(action),
                )
                self.assertEqual(
                    persisted.operational.baseline["addon"]["state"], before
                )
                self.assertEqual(
                    persisted.operational.baseline["expected_state"], expected
                )
                self.assertEqual(persisted.risk.level.value, "high")
                # The plan names the action plainly (e1).
                self.assertIn(action.capitalize(), persisted.title)
                self.assertEqual(self.supervisor.posts, [])
                self.assertEqual(self.legacy.calls, [])

    async def test_default_action_is_still_restart(self):
        self.supervisor = StatefulSupervisor({"core_vlc": info("core_vlc")})
        service = await self.started(self.lifecycle())
        created = await service.create_addon_restart_plan(addon_slug="core_vlc")
        persisted = self.repository.get(created["plan"]["plan_id"])
        self.assertEqual(persisted.operation.value, "restart_addon")

    async def test_unknown_action_is_refused_before_any_request(self):
        self.supervisor = StatefulSupervisor({"core_vlc": info("core_vlc")})
        service = await self.started(self.lifecycle())
        for action in ("uninstall", "rebuild", "self_restart", "START", ""):
            with self.subTest(action=action):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug="core_vlc", action=action
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                )
        self.assertEqual(self.supervisor.requests, [])

    async def test_self_is_never_started_or_stopped(self):
        # D53: refused before any request; never routed to the self-restart.
        for action in ACTIONS:
            for target in ("self", "SELF", "Self", SELF.slug):
                with self.subTest(action=action, target=target):
                    self.supervisor = StatefulSupervisor(
                        {SELF.slug: info(SELF.slug)}
                    )
                    service = await self.started(self.lifecycle())
                    with self.assertRaises(GovernanceError) as raised:
                        await service.create_addon_restart_plan(
                            addon_slug=target, action=action
                        )
                    self.assertEqual(
                        raised.exception.code,
                        ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                    )
                    self.assertEqual(
                        raised.exception.details["failure_category"],
                        "self_target_refused",
                    )
                    self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.repository.list(), [])

    async def test_the_upstream_addon_is_never_started_or_stopped(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.supervisor = StatefulSupervisor(
                    {UPSTREAM_SLUG: info(UPSTREAM_SLUG)}
                )
                service = await self.started(self.lifecycle())
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug=UPSTREAM_SLUG, action=action
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_CONTRACT_MISMATCH,
                )
                self.assertEqual(self.supervisor.requests, [])
                self.assertEqual(self.legacy.calls, [])

    async def test_without_the_native_client_start_and_stop_are_refused(self):
        service = await self.started(gateway(None, legacy=self.legacy))
        for action in ACTIONS:
            with self.subTest(action=action):
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug="core_vlc", action=action
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                )
        self.assertEqual(self.legacy.calls, [])

    async def test_an_addon_already_in_the_state_is_refused(self):
        for action, (_, _, expected) in ACTIONS.items():
            with self.subTest(action=action):
                self.supervisor = StatefulSupervisor(
                    {"core_vlc": info("core_vlc", state=expected)}
                )
                service = await self.started(self.lifecycle())
                with self.assertRaises(GovernanceError) as raised:
                    await service.create_addon_restart_plan(
                        addon_slug="core_vlc", action=action
                    )
                self.assertEqual(
                    raised.exception.code,
                    ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                )
                self.assertEqual(
                    raised.exception.details["failure_category"],
                    "target_state_invalid",
                )

    async def test_apply_sends_once_and_verifies_the_state(self):
        for action, (_, _, expected) in ACTIONS.items():
            with self.subTest(action=action):
                service, created = await self.planned(action)
                plan = await self.grant(service, created)

                result = await service.apply(plan["plan_id"], plan["plan_hash"])

                self.assert_applied(result)
                self.assertEqual(self.supervisor.posts, [self.post(action)])
                self.assertEqual(
                    self.supervisor.addons["core_vlc"]["state"], expected
                )
                self.assertEqual(self.legacy.calls, [])
                await service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertEqual(len(self.supervisor.posts), 1)

    def assert_applied(self, result):
        self.assertEqual(result["status"], "applied", result)

    async def test_state_not_yet_reached_stays_pending_then_settles(self):
        for action, (_, _, expected) in ACTIONS.items():
            with self.subTest(action=action):
                service, created = await self.planned(action)
                plan = await self.grant(service, created)
                self.supervisor.moves = False

                applied = await service.apply(plan["plan_id"], plan["plan_hash"])

                self.assert_not_settled(service, plan)
                self.supervisor.addons["core_vlc"] = info(
                    "core_vlc", state=expected
                )
                await self.settle(service)
                self.assert_verified(service, plan, applied)
                self.assertEqual(self.supervisor.posts, [self.post(action)])

    def assert_not_settled(self, service, plan):
        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(persisted.status.value, "failed")
        self.assertEqual(persisted.operational.verification.status, "pending")

    async def settle(self, service):
        await service.reconcile_operational_plans(trigger="periodic")

    def assert_verified(self, service, plan, applied):
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.status.value, "applied")
        self.assertEqual(persisted.operational.verification.status, "verified")

    async def test_a_changed_state_or_addon_is_refused_with_zero_posts(self):
        for action, (_, _, expected) in ACTIONS.items():
            for change in (
                {"state": "error"},
                {"state": expected},
                {"version": "1.0.1"},
            ):
                with self.subTest(action=action, change=change):
                    service, created = await self.planned(action)
                    plan = await self.grant(service, created)
                    self.supervisor.addons["core_vlc"] = {
                        **self.supervisor.addons["core_vlc"], **change
                    }

                    await self.assert_refused_before_dispatch(service, plan)

                    self.assertEqual(self.supervisor.posts, [])

    async def assert_refused_before_dispatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertIn(
            raised.exception.code,
            {
                ErrorCode.STALE_TARGET_STATE,
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
            },
        )
        persisted = self.repository.get(plan["plan_id"])
        self.assertEqual(persisted.operational.dispatch["attempt_count"], 0)

    async def test_normalization_holds_the_action_evidence(self):
        # The other action's evidence, changed constraints, or another
        # provider on a start or stop plan is not that plan's contract.
        for action in ACTIONS:
            service, created = await self.planned(action)
            plan = self.repository.get(created["plan"]["plan_id"])
            service._require_current_normalization(plan)
            exact = sa.provider_evidence(action)
            other = "stop" if action == "start" else "start"
            constraints = exact["argument_constraints"]
            variants = {
                "other_action_evidence": sa.provider_evidence(other),
                "restart_evidence": sa.provider_evidence("restart"),
                "action_changed": exact
                | {"argument_constraints": constraints | {"action": other}},
                "other_actions_allowed": exact
                | {
                    "argument_constraints": constraints
                    | {"other_actions_allowed": True}
                },
                "extra_key": exact
                | {
                    "argument_constraints": constraints
                    | {"slug_pattern": "*"}
                },
            }
            for name, evidence in variants.items():
                with self.subTest(action=action, variant=name):
                    self.assert_contract_mismatch(
                        service,
                        replace(
                            plan,
                            operational=replace(
                                plan.operational,
                                provider_capability_evidence=evidence,
                            ),
                        ),
                    )
            with self.subTest(action=action, variant="legacy_provider"):
                self.assert_contract_mismatch(
                    service,
                    replace(
                        plan,
                        operational=replace(
                            plan.operational,
                            provider="upstream_operational_lifecycle",
                        ),
                    ),
                )

    def assert_contract_mismatch(self, service, plan):
        with self.assertRaises(GovernanceError) as raised:
            service._require_current_normalization(plan)
        self.assertEqual(raised.exception.code, ErrorCode.APPROVAL_HASH_MISMATCH)
        self.assertEqual(
            raised.exception.details["reason"],
            "operational_plan_contract_mismatch",
        )

    async def test_restart_start_and_stop_share_one_addon_lock(self):
        # A restart of the add-on in flight holds the lock a stop needs.
        self.supervisor = StatefulSupervisor({"core_vlc": info("core_vlc")})
        service = await self.started(self.lifecycle())
        restart = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug="core_vlc"),
        )
        stop = await self.grant(
            service,
            await service.create_addon_restart_plan(
                addon_slug="core_vlc", action="stop"
            ),
        )
        await self.assert_serialized(service, restart, stop)
        self.assertEqual(self.supervisor.posts, [])

    async def assert_serialized(self, service, holder, waiting):
        key = service_module._lifecycle_lock_key(
            self.repository.get(holder["plan_id"])
        )
        async with service._target_locks.setdefault(key, asyncio.Lock()):
            with self.assertRaises(GovernanceError) as raised:
                await service.apply(waiting["plan_id"], waiting["plan_hash"])
        self.assertEqual(raised.exception.code, ErrorCode.CHANGE_IN_PROGRESS)

    async def test_a_plan_without_the_native_client_is_never_dispatched(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                service, created = await self.planned(action)
                plan = await self.grant(service, created)
                other = await self.started(gateway(None, legacy=self.legacy))

                await self.assert_refused_without_client(other, plan)

                self.assertEqual(self.supervisor.posts, [])
                self.assertEqual(self.legacy.calls, [])

    async def assert_refused_without_client(self, service, plan):
        with self.assertRaises(GovernanceError):
            await service.apply(plan["plan_id"], plan["plan_hash"])


class F3AddonStateTests(GovernedAddonStateTests):
    """The same start and stop plans through the F3 runtime."""

    def service(self, lifecycle):
        return _with_f3(self, super().service(lifecycle), lifecycle)

    def assert_applied(self, result):
        self.assertEqual(result["task_state"], "succeeded_verified", result)

    def assert_not_settled(self, service, plan):
        persisted = self.repository.get(plan["plan_id"])
        self.assertNotEqual(persisted.status.value, "failed")
        self.assertNotEqual(persisted.status.value, "applied")

    async def settle(self, service):
        # Inside the prompt window the child is read again once the
        # dispatching lease lapses (HAMCP-752).
        expiry = max(
            datetime.fromisoformat(item.lease_expires_at)
            for item in service.f3_runtime.locks.records()
        )
        self.clock.advance(seconds=(expiry - self.clock()).total_seconds() + 1)
        await service.f3_runtime.recover_once("periodic")

    def assert_verified(self, service, plan, applied):
        task = service.get_execution_task(applied["task_id"])
        self.assertEqual(task["state"], "succeeded_verified", task)

    async def assert_refused_before_dispatch(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)
        self.assertIs(result["provider_dispatch_occurred"], False)

    async def assert_refused_without_client(self, service, plan):
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch", result)

    async def test_restart_start_and_stop_share_one_addon_lock(self):
        # A stop still observing holds ``addon:{slug}``: a restart of the same
        # add-on fails before dispatch, with one send in all.
        self.supervisor = StatefulSupervisor({"core_vlc": info("core_vlc")})
        self.supervisor.moves = False
        service = await self.started(self.lifecycle())
        stop = await self.grant(
            service,
            await service.create_addon_restart_plan(
                addon_slug="core_vlc", action="stop"
            ),
        )
        restart = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug="core_vlc"),
        )
        first = await service.apply(stop["plan_id"], stop["plan_hash"])
        self.assertEqual(first["task_state"], "observing", first)

        second = await service.apply(restart["plan_id"], restart["plan_hash"])

        self.assertEqual(second["task_state"], "failed_pre_dispatch", second)
        self.assertEqual(self.supervisor.posts, [self.post("stop")])


# HAMCP-809 (D123b): these native writes are not offered in 2.19.  The
# dormant code stays tested here, with the switch on, for HAMCP-860.
_WRITES_ON = unittest.mock.patch.object(
    service_module, "NATIVE_ADDON_WRITES_OFFERED", True
)


def setUpModule():
    _WRITES_ON.start()


def tearDownModule():
    _WRITES_ON.stop()


if __name__ == "__main__":
    unittest.main()
