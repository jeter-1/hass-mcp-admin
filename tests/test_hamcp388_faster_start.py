"""HAMCP-388: the full read of the stored records runs after the port opens.

Until that check has succeeded once, health says so, no restart is proven or
sent, and no old record is removed. HAMCP-793: the sweep budget follows the
store size. HAMCP-919: health shows how much of the step-list limit is used.
Every record here is made up and written by the shipped writers.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_hamcp797_parent_writers as writers
from tests import test_hamcp809_addon_restart_service as addon_restarts
from tests import test_hamcp879_damaged_record_start as starts
from tests import test_hamcp920_plan_folder_listing as listing

from ha_mcp_engineering import application
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as f3
from ha_mcp_engineering.governance import service as governance
from ha_mcp_engineering.governance.models import ApprovalState, PlanStatus
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import (
    ChangePlanRepository,
    ChangePlanStorageError,
)

NOT_CHECKED = "not_checked"
SOON = {"moved": (0.01, 0.02), "failed": (0.01, 0.02)}


@contextmanager
def scans(before):
    """``before(number)`` runs at the start of each full check."""

    real, seen = ChangeGovernanceService._async_health_scan, []

    async def scan(service, **kwargs):
        seen.append(kwargs.get("warmup", False))
        await before(len(seen))
        return await real(service, **kwargs)

    with patch.object(ChangeGovernanceService, "_async_health_scan", scan):
        yield seen


@contextmanager
def held():
    """Every full check waits until the yielded event is set."""

    gate = asyncio.Event()

    async def wait(_number):
        await gate.wait()

    with scans(wait):
        yield gate


async def until(reached, what="the awaited state"):
    for _attempt in range(500):
        if reached():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{what} was not reached")


def storage_status(service):
    runtime = GovernanceRuntime()
    runtime.service = service
    return runtime.plan_storage_summary()["storage_status"]


class WindowTests(starts._Served):
    """A real start, with the check held back after both ports opened."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.old_records()
        await self.finished_and_sent()

    async def assert_window(self):
        service = application.GOVERNANCE.service
        service.historical_validation_wait_seconds = 0.05
        status, ready = await self.ready()
        self.assertEqual((200, "ready"), (status, ready["status"]))
        self.assertEqual(
            {"storage_status": NOT_CHECKED, "total_plans": 4},
            application.GOVERNANCE.plan_storage_summary())
        for summary in ((await self.health())["governance"], service.health_summary()):
            self.assertEqual("pending", summary["status"])
            self.assertIsNone(summary["total_plans"])
            self.assertIn("total_plans", summary["pending_fields"])
        plans = (await self.tool("list_change_plans"))["data"]
        self.assertEqual(4, plans["count"])
        self.assertIs(True, plans["partial"])
        self.assertEqual("rebuilding", plans["projection_index"]["status"])
        tasks = (await self.tool("list_execution_tasks"))["data"]
        self.assertEqual(4, tasks["count"])
        stuck = service.stuck_governance_records()
        self.assertEqual("rebuilding", stuck["projection_failed_plans_status"])

    async def test_health_and_the_lists_do_not_claim_a_complete_answer(self):
        """C6: no list is complete, and none says that no plan failed."""

        async def probe():
            await self.assert_window()
            gate.set()
            service = application.GOVERNANCE.service
            await until(lambda: service.store_checked)
            await until(lambda: not any(path.exists() for path in self.old))
            self.assertEqual(
                {"storage_status": "healthy", "total_plans": 2},
                application.GOVERNANCE.plan_storage_summary())
            governance_health = (await self.health())["governance"]
            self.assertEqual(2, governance_health["total_plans"])
            self.assertEqual("complete",
                             governance_health["historical_validation"]["state"])

        with held() as gate:
            await self.served(probe)

    async def test_a_held_check_removes_nothing_and_a_finished_one_once(self):
        """C1."""

        removed = []
        real = ChangeGovernanceService.run_retention_cleanup

        def cleanup(service):
            removed.append(service.store_checked)
            return real(service)

        async def probe():
            await asyncio.sleep(0.2)
            self.assertEqual([], removed)
            self.assert_old_records_kept()
            gate.set()
            await until(lambda: removed)
            service = application.GOVERNANCE.service
            await service.async_health_summary()
            await asyncio.sleep(0.05)
            self.assertEqual([True], removed)
            self.assertFalse(any(path.exists() for path in self.old))

        with held() as gate, patch.object(
            ChangeGovernanceService, "run_retention_cleanup", cleanup
        ):
            await self.served(probe)

    async def test_a_failed_check_removes_nothing(self):
        """C1: and it is repeated until one check succeeds."""

        working = []

        async def fails(_number):
            if not working:
                raise OSError("made up")

        async def probe():
            service = application.GOVERNANCE.service
            await until(lambda: len(seen) >= 3)
            self.assertFalse(service.store_checked)
            self.assertEqual(NOT_CHECKED, storage_status(service))
            self.assert_old_records_kept()
            working.append(True)
            await until(lambda: not any(path.exists() for path in self.old))
            self.assertTrue(service.store_checked)

        with scans(fails) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS", SOON
        ):
            await self.served(probe)

    async def test_an_end_in_the_window_starts_no_further_check(self):
        async def fails(_number):
            raise OSError("made up")

        async def probe():
            await until(lambda: seen)
            return application.GOVERNANCE.service

        with scans(fails) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS",
            {"moved": (0.3, 0.3), "failed": (0.3, 0.3)},
        ):
            service = await self.served(probe)
            count = len(seen)
            await asyncio.sleep(0.5)
            self.assertEqual(count, len(seen))
        self.assertFalse(service.store_checked)
        self.assert_old_records_kept()


class ServiceWindowTests(writers._Parents):
    """The shipped service, with its check started as the server does."""

    @property
    def root(self):
        return Path(self.temp.name) / "plans"

    def begin(self, on_checked=None):
        self.addAsyncCleanup(self.service.aclose_store_check)
        return self.service.start_historical_validation(on_checked)

    async def test_a_restart_is_refused_before_anything_is_stored(self):
        """C2: the same approved plan is applied after the check."""

        plan = await self._grant(await self.core_restart())
        with held() as gate:
            self.begin()
            before = starts._files(self.root)
            for _attempt in range(2):
                with self.assertRaises(GovernanceError) as raised:
                    await self.service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertIs(
                    ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE, raised.exception.code)
                self.assertIs(True, raised.exception.retryable)
                self.assertEqual({
                    "reason": "stored_records_not_checked",
                    "required_action": "retry_same_plan",
                    "provider_dispatch_occurred": False,
                }, raised.exception.details)
                self.assertEqual(before, starts._files(self.root))
            self.assertEqual(0, self.lifecycle.dispatch_count)
            gate.set()
            await until(lambda: self.service.store_checked)
        self.lifecycle.mode = "ambiguous"
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_only_the_restart_of_home_assistant_is_refused(self):
        reload = await self._grant(await self.reload())
        with held():
            self.begin()
            result = await self.service.apply(reload["plan_id"], reload["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])

    async def test_a_sent_restart_is_answered_and_an_unapproved_one_is_named(self):
        """The refusal covers neither; each keeps the answer it has today."""

        unapproved = (await self.core_restart())["plan"]
        with self.assertRaises(GovernanceError) as today:
            await self.service.apply(unapproved["plan_id"], unapproved["plan_hash"])
        self.lifecycle.mode = "ambiguous"
        sent = await self._grant(await self.core_restart())
        plan_id, plan_hash = sent["plan_id"], sent["plan_hash"]
        await self.service.apply(plan_id, plan_hash)
        with held():
            self.begin()
            result = await self.service.apply(plan_id, plan_hash)
            self.assertEqual("observing", result["task_state"])
            with self.assertRaises(GovernanceError) as raised:
                await self.service.apply(
                    unapproved["plan_id"], unapproved["plan_hash"])
        self.assertIs(today.exception.code, raised.exception.code)
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_a_check_that_a_change_overtakes_is_repeated(self):
        """C4: a change applied in the window does not hold the check back."""

        async def change(number):
            if number <= 3:
                raise governance._validation_context_refusal()

        done = []
        with scans(change) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS",
            {"moved": (0.01, 0.02), "failed": (300, 300)},
        ):
            self.begin(lambda: done.append(True))
            await until(lambda: self.service.store_checked)
            await asyncio.sleep(0.05)
        self.assertEqual([True] * 4, seen)
        self.assertEqual([True], done)
        self.assertEqual("complete", self.service._historical_validation["state"])
        self.assertIsNone(self.service._historical_validation["failure_category"])

    async def test_a_real_change_during_the_check_does_not_hold_it_back(self):
        """C4, with a stored change between the snapshot and its fence."""

        for _number in range(3):
            await self.reload()
        real = self.service._require_health_generations
        written = []

        def fence(*args):
            if len(written) < 2:
                written.append(self.service.repository.save(
                    self.service.repository.get(
                        self.service.repository.navigation_plan_ids()[0])))
            return real(*args)

        with patch.object(self.service, "_require_health_generations", fence), \
                patch.object(governance, "_STORE_CHECK_RETRY_SECONDS", SOON):
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual(2, len(written))
        self.assertEqual("healthy", storage_status(self.service))

    async def test_a_health_call_can_end_the_wait_too(self):
        """A full read for health is the same check."""

        async def first_fails(number):
            if number == 1:
                raise OSError("made up")

        done = []
        with scans(first_fails):
            self.begin(lambda: done.append(True))
            await until(lambda: self.service._store_check_retry is not None)
            self.assertEqual(NOT_CHECKED, storage_status(self.service))
            summary = await self.service.async_health_summary()
            await asyncio.sleep(0)
        self.assertEqual("healthy", summary["storage_status"])
        self.assertTrue(self.service.store_checked)
        self.assertIsNone(self.service._store_check_retry)
        self.assertEqual([True], done)

    async def test_a_health_call_before_the_check_is_launched(self):
        """The clean-up still follows, and the job still reports."""

        self.service.health_summary()
        done = []
        await self.begin(lambda: done.append(self.service.store_checked))
        await asyncio.sleep(0)
        self.assertEqual([True], done)
        state = self.service._historical_validation
        self.assertEqual("complete", state["state"])

    async def test_the_wait_between_checks_grows_to_its_limit(self):
        waits = []

        def later(wait, _callback):
            waits.append(wait)
            return SimpleNamespace(cancel=lambda: None)

        loop = SimpleNamespace(call_later=later)
        with patch.object(governance.asyncio, "get_running_loop", lambda: loop):
            for kind, count in (("failed", 6), ("moved", 6)):
                for _number in range(count):
                    self.service._repeat_store_check(kind)
        self.assertEqual(
            [30, 60, 120, 240, 300, 300, 2, 4, 8, 16, 30, 30], waits)
        self.service._store_check_retry = None

    async def test_checked_stays_checked(self):
        """C5: a later failure shows as today's state, not as unchecked."""

        self.begin()
        await until(lambda: self.service.store_checked)

        async def fails(_number):
            raise OSError("made up")

        with scans(fails), self.assertRaises(OSError):
            await self.service.async_health_summary()
        self.assertEqual("healthy", storage_status(self.service))
        plan = await self._grant(await self.core_restart())
        self.lifecycle.mode = "ambiguous"
        with scans(fails), self.assertRaises(OSError):
            await self.service.async_health_summary()
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        self.assertTrue(self.service.store_checked)

    async def test_a_store_error_is_named_in_the_window(self):
        with held():
            self.begin()
            with patch.object(
                self.service.repository, "health",
                side_effect=ChangePlanStorageError("made up"),
            ):
                self.assertEqual("error", storage_status(self.service))
            with patch.object(
                self.service.repository, "health",
                return_value={"status": "degraded", "total_plans": 1},
            ):
                self.assertEqual("degraded", storage_status(self.service))
            self.assertEqual(NOT_CHECKED, storage_status(self.service))

    async def test_a_wrong_type_in_one_field_keeps_the_store_unchecked(self):
        """Today's interim answer. HAMCP-965 in the same release cures it."""

        await self.core_restart()
        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        stored = json.loads(path.read_bytes())
        stored["created_at"] = 7
        path.write_text(json.dumps(stored), encoding="utf-8")
        with patch.object(governance, "_STORE_CHECK_RETRY_SECONDS", SOON):
            self.begin()
            await until(
                lambda: self.service._store_check_failures["failed"] >= 2)
            state = self.service._historical_validation
            await until(lambda: state["state"] == "failed")
            self.assertTrue(state["failure_category"])
            self.assertEqual(NOT_CHECKED, storage_status(self.service))
            self.assertFalse(self.service.store_checked)
            await self.service.aclose_store_check()


class ExpiryAtTheStartTests(writers._Parents):
    """What came due while the server was off is saved before the port opens."""

    def again(self, **changes):
        service = self.service
        return ChangeGovernanceService(
            ChangePlanRepository(Path(self.temp.name) / "plans"),
            service.gateway, service.audit, now=self.clock,
            lifecycle_gateway=self.lifecycle, **changes)

    async def three(self):
        """One plan of each kind: overdue, expired challenge, ended."""

        # A plan lives two hours and a challenge one.
        overdue = (await self.reload())["plan"]["plan_id"]
        self.clock.advance(minutes=50)
        challenged = (await self.core_restart())["plan"]
        self.service.approve(challenged["plan_id"], challenged["plan_hash"])
        self.clock.advance(minutes=65)
        ended = (await self.service.create_reload_plan(
            reload_target="script"))["plan"]
        self.service.approve(ended["plan_id"], ended["plan_hash"])
        plans = self.service.repository
        plan = plans.get(ended["plan_id"])
        plan.status = PlanStatus.APPLIED
        plans.save(plan)
        self.clock.advance(minutes=6)
        return overdue, challenged["plan_id"], ended["plan_id"]

    def stored(self, plan_id):
        return json.loads(self.plan_path(plan_id).read_bytes())

    async def test_each_of_the_three_kinds_is_saved(self):
        """Answer 2."""

        overdue, challenged, ended = await self.three()
        pending = ApprovalState.EXTERNAL_PENDING.value
        for plan_id in (challenged, ended):
            self.assertEqual(pending, self.stored(plan_id)["approval"]["state"])
        self.again()
        self.assertEqual(PlanStatus.EXPIRED.value, self.stored(overdue)["status"])
        self.assertNotEqual(PlanStatus.EXPIRED.value,
                            self.stored(challenged)["status"])
        self.assertNotEqual(pending, self.stored(challenged)["approval"]["state"])
        self.assertEqual(ApprovalState.INVALIDATED.value,
                         self.stored(ended)["approval"]["state"])
        self.assertEqual(PlanStatus.APPLIED.value, self.stored(ended)["status"])

    async def test_each_is_scanned_and_checked_before_it_is_saved(self):
        """Answer 2: the safety scan, the policy snapshot check, the save."""

        await self.three()
        order = []

        def noted(step, owner, name):
            real = getattr(owner, name)

            def call(instance, plan, *args, **kwargs):
                order.append((step, plan.plan_id))
                return real(instance, plan, *args, **kwargs)

            return patch.object(owner, name, call)

        with noted("scan", ChangeGovernanceService,
                   "_require_v2_persisted_plan_safe"), \
                noted("policy", ChangeGovernanceService,
                      "_require_projection_policy_snapshot"), \
                noted("save", ChangePlanRepository, "save"):
            self.again()
        saved = [plan_id for step, plan_id in order if step == "save"]
        self.assertEqual(3, len(set(saved)), order)
        for plan_id in saved:
            steps = [step for step, other in order if other == plan_id]
            self.assertEqual(["scan", "policy"], steps[:2])
            self.assertEqual("scan", steps[steps.index("save") - 1])

    async def test_a_save_that_fails_ends_the_start_for_each_kind(self):
        plans = await self.three()
        stored = {plan_id: self.plan_path(plan_id).read_bytes()
                  for plan_id in plans}
        real = ChangePlanRepository.save
        for failing in plans:
            def save(repository, plan, *args, **kwargs):
                if plan.plan_id == failing:
                    raise ChangePlanStorageError("made up")
                return real(repository, plan, *args, **kwargs)

            for plan_id, text in stored.items():
                self.plan_path(plan_id).write_bytes(text)
            with self.subTest(plans.index(failing)), patch.object(
                ChangePlanRepository, "save", save
            ), self.assertRaises((ChangePlanStorageError, GovernanceError)) as raised:
                self.again()
            self.assertEqual(starts.PLAN,
                             starts.storage_refusal_code(raised.exception))
            self.assertEqual(stored[failing], self.plan_path(failing).read_bytes())

    async def test_an_ended_plan_without_the_mark_is_not_read(self):
        plan = await self._grant(await self.reload())
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        read = []
        real = ChangeGovernanceService._load_for_projection

        def load(service, plan_id):
            read.append(plan_id)
            return real(service, plan_id)

        with patch.object(ChangeGovernanceService, "_load_for_projection", load):
            self.again()
        self.assertEqual([], read)


class OwnRestartTests(listing._OwnRestart):
    """Answer 1: Engineering's own restart waits for the check."""

    def new_process(self, name="synthetic-process-two"):
        """One that has not checked its store; the fixture's own has."""

        with patch.object(ChangeGovernanceService, "health_summary"):
            return super().new_process(name)

    async def test_it_is_proven_only_after_the_check(self):
        service, result = await self.restarted()
        self.addAsyncCleanup(service.aclose_store_check)
        with held() as gate:
            service.start_historical_validation()
            # Not "startup": there the helper also runs the check.
            await self.product_pass(service, "periodic")
            self.lapse(service)
            self.assertEqual(NOT_CHECKED,
                             self.snapshot()["governance_storage_status"])
            for _pass in range(3):
                await self.checked(service)
                self.assertEqual("observing", self.task_state(service, result))
            gate.set()
            await until(lambda: service.store_checked)
        self.assertEqual("observing", self.task_state(service, result))
        await self.checked(service)
        self.assertEqual("succeeded_verified", self.task_state(service, result))
        self.assertEqual([addon_restarts.SELF_POST], self.supervisor.posts)
        self.assertEqual(1, self.dispatch_count(service, result))


class OtherAddonRestartTests(starts.AddonRestartTests):
    """Another add-on's restart in the window is sent, and waits for its proof."""

    SLUGS = ("core_vlc",)
    test_no_restart_is_sent_until_the_store_is_repaired = None

    async def test_it_is_sent_once_and_proven_only_after_the_check(self):
        async def probe():
            ((plan_id, plan_hash),) = await self.approved(self.SLUGS)
            service = application.GOVERNANCE.require()
            self.assertIs(False, service.store_checked)
            answer = await self.tool(
                "apply_change_plan",
                {"plan_id": plan_id, "expected_plan_hash": plan_hash})
            self.assertEqual("observing", answer["data"]["task_state"])

            async def state():
                await application._run_f3_recovery_pass("periodic")
                task = service.task_repository.get_for_plan(plan_id)
                return task.state.value

            self.assertEqual("observing", await state())
            gate.set()
            await until(lambda: service.store_checked)
            later = service.now() + timedelta(seconds=180)
            with patch.object(service, "now", lambda: later):
                self.assertEqual("succeeded_verified", await state())

        with held() as gate:
            await self.served(probe)
        self.assertEqual(
            [("/addons/{}/restart", ("core_vlc",))], self.supervisor.posts)


class SweepBudgetTests(writers._Parents):
    """HAMCP-793: governed changes come on also with a large store."""

    def budget(self, tasks):
        with patch.object(
            self.service.task_repository, "navigation_metrics",
            return_value={"record_count": tasks},
        ):
            self.runtime._measure_sweep_budget()
        return self.runtime._sweep_time_budget()

    async def test_the_budget_of_a_whole_store_sweep_follows_the_store(self):
        self.runtime._startup_complete = False
        self.assertEqual(
            [5.0, 5.0, 5.0, 10.0, 30.0, 30.0],
            [self.budget(tasks) for tasks in (0, 1, 150, 300, 900, 9000)])
        self.runtime._startup_complete = True
        self.assertEqual(5.0, self.budget(9000))
        self.runtime._readiness_fault("recovery_pass")
        self.assertEqual(30.0, self.budget(9000))

    async def first_pass(self, record_count):
        """A start on a host where each look at the clock takes a second."""

        for _number in range(8):
            plan = await self._grant(await self.reload())
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.restart()
        ticks = iter(range(10_000))
        self.runtime._recovery_monotonic = lambda: float(next(ticks))
        real = self.service.task_repository.navigation_metrics
        with patch.object(
            self.service.task_repository, "navigation_metrics",
            lambda: {**real(), "record_count": record_count},
        ):
            await self.runtime.recover_once("startup")
        return self.runtime.readiness_state()["execution_ready"]

    async def test_a_slow_host_opens_with_the_larger_budget(self):
        self.assertIs(True, await self.first_pass(900))

    async def test_the_same_host_did_not_with_the_plain_budget(self):
        self.assertIs(False, await self.first_pass(1))


class ReadinessReadTests(writers._Parents):
    """One full readiness read for each start pass, unless something moved."""

    async def reads(self, during=None):
        self.restart()
        real, seen = self.runtime._validate_readiness_storage, []
        stamps = self.runtime._revalidate_readiness_storage

        def read():
            seen.append(True)
            return real()

        def again(proven):
            if during is not None:
                during()
            return stamps(proven)

        with patch.object(self.runtime, "_validate_readiness_storage", read), \
                patch.object(self.runtime, "_revalidate_readiness_storage", again):
            await self.runtime.recover_once("startup")
        return len(seen)

    async def test_an_unmoved_store_is_read_once(self):
        plan = await self._grant(await self.reload())
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(1, await self.reads())
        self.assertIs(True, self.runtime.readiness_state()["execution_ready"])

    async def test_a_moved_file_of_each_store_is_read_again(self):
        plan = await self._grant(await self.reload())
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        root = Path(self.temp.name) / "plans"
        for name in (f"{plan['plan_id']}.json", f".{done['task_id']}.json",
                     f"{done['task_id']}.manifest.json", ".child.json",
                     "state.json"):
            path = starts._one(root, name)

            def rewrite():
                new = path.with_suffix(".new")
                new.write_bytes(path.read_bytes())
                new.replace(path)

            with self.subTest(name):
                self.assertEqual(2, await self.reads(rewrite))
                self.assertIs(
                    True, self.runtime.readiness_state()["execution_ready"])

    async def test_damage_during_the_pass_keeps_changes_off(self):
        plan = await self._grant(await self.reload())
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (path,) = (Path(self.temp.name) / "plans").rglob(
            f"{done['task_id']}.manifest.json")
        with self.assertRaises(Exception):
            await self.reads(lambda: path.write_bytes(b"{"))
        self.assertIs(False, self.runtime.readiness_state()["execution_ready"])


class StepListLimitTests(writers._Parents):
    """HAMCP-919: the count is of the step lists, one for each applied plan."""

    def test_the_warning_starts_at_eighty_percent(self):
        for count, warning in ((0, None), (819, None),
                               (820, "step_list_limit_near"),
                               (1024, "step_list_limit_near")):
            with self.subTest(count):
                self.assertEqual(
                    {"count": count, "limit": 1024, "warning": warning},
                    f3._step_list_usage(count))

    async def test_health_counts_the_step_lists_and_not_the_tasks(self):
        for _number in range(2):
            plan = await self._grant(await self.reload())
            done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        children = self.runtime.children
        summary = await self.service.async_health_summary()
        self.assertEqual({"count": 2, "limit": 1024, "warning": None},
                         summary["f3"]["readiness"]["stored_step_lists"])
        # One that is set aside is not listed, and still counts.
        children._unlisted = frozenset({f"{done['task_id']}.manifest.json"})
        self.assertEqual(2, children.health()["step_list_count"])
        fence = SimpleNamespace(check=lambda: None, stamp=lambda *_args: None,
                                watch=lambda *_args, **_kwargs: None)
        collected = await children.collect_health(fence)
        self.assertEqual(
            (2, 1), (collected["manifest_count"], len(collected["manifests"])))


def tearDownModule():
    starts.tearDownModule()


if __name__ == "__main__":
    unittest.main()
