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
import os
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
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError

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

    async def test_health_names_changes_as_the_reason_while_they_go_on(self):
        """Each check is overtaken: health says so, and names no damage."""

        gate = asyncio.Event()

        async def overtaken(number):
            if number <= 3:
                raise governance._validation_context_refusal()
            await gate.wait()

        async def probe():
            service = application.GOVERNANCE.service
            service.historical_validation_wait_seconds = 0.05
            await until(lambda: len(seen) >= 4)
            summary = (await self.health())["governance"]
            self.assertEqual("pending", summary["status"])
            check = summary["historical_validation"]
            self.assertEqual(("in_progress", "superseded"),
                             (check["state"], check["failure_category"]))
            self.assertEqual(
                {"storage_status": NOT_CHECKED, "total_plans": 4},
                application.GOVERNANCE.plan_storage_summary())
            self.assertFalse(service.store_checked)
            gate.set()
            await until(lambda: service.store_checked)
            check = (await self.health())["governance"]["historical_validation"]
            self.assertEqual(("complete", None),
                             (check["state"], check["failure_category"]))

        with scans(overtaken) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS", SOON
        ):
            await self.served(probe)

    async def test_health_between_two_overtaken_checks_names_the_same_reason(self):
        """Its own read is overtaken too: a refusal that can be tried again."""

        async def overtaken(_number):
            raise governance._validation_context_refusal()

        async def probe():
            service = application.GOVERNANCE.service
            await until(lambda: service._store_check_retry is not None)
            answer = await self.tool("get_server_health")
            self.assertIs(False, answer["success"])
            self.assertEqual({"reason": "health_snapshot_superseded"},
                             answer["details"])
            self.assertIs(True, answer["retryable"])
            self.assertEqual(
                {"storage_status": NOT_CHECKED, "total_plans": 4},
                application.GOVERNANCE.plan_storage_summary())

        with scans(overtaken), patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS",
            {"moved": (300, 300), "failed": (300, 300)},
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


    async def test_a_start_that_ends_before_the_ports_starts_no_check(self):
        """What starts the check also ends it, so none is left behind."""

        async def nothing(_number):
            pass

        async def probe():
            self.fail("the start was to end")

        with scans(nothing) as seen, patch.object(
            application, "create_mcp_listener", side_effect=OSError("made up")
        ), self.assertRaises(OSError):
            await self.served(probe)
        await asyncio.sleep(0.05)
        self.assertEqual([], seen)
        self.assertFalse(application.GOVERNANCE.service.store_check_was_started)


class _Window(writers._Parents):
    """The shipped service, with its check started as the server does."""

    @property
    def root(self):
        return Path(self.temp.name) / "plans"

    def begin(self, on_checked=None):
        self.addAsyncCleanup(self.service.aclose_store_check)
        return self.service.start_historical_validation(on_checked)

    async def applied(self):
        plan = await self._grant(await self.reload())
        return await self.service.apply(plan["plan_id"], plan["plan_hash"])

    def other_folder(self, path):
        plans = self.service.repository
        roots = {plans.root, plans.operational_root}
        (other,) = roots - {path.parent}
        return other / path.name

    @contextmanager
    def unlisted(self, root):
        """One folder that no reader can list."""

        real = os.scandir

        def scandir(path="."):
            if Path(path) == root:
                raise OSError("made up")
            return real(path)

        with patch.object(os, "scandir", scandir):
            yield


class ServiceWindowTests(_Window):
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
        self.assertEqual(
            ("complete", None),
            tuple(summary["historical_validation"][name]
                  for name in ("state", "failure_category")))
        self.assertTrue(self.service.store_checked)
        self.assertIsNone(self.service._store_check_retry)
        self.assertEqual([True], done)

    async def test_the_health_call_that_ends_it_counts_its_own_quarantine(self):
        """The failed attempt's count is not kept as the final one."""

        path = self.plan_path((await self.reload())["plan"]["plan_id"])

        async def first_fails(number):
            if number == 1:
                raise OSError("made up")

        with scans(first_fails), patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS",
            {"moved": (300, 300), "failed": (300, 300)},
        ):
            self.begin()
            await until(lambda: self.service._store_check_retry is not None)
            check = self.service._historical_validation_health()
            self.assertEqual(0, check["quarantined_records"]["plans"])
            path.write_text("{", encoding="utf-8")
            summary = await self.service.async_health_summary()
        self.assertTrue(self.service.store_checked)
        check = summary["historical_validation"]
        self.assertEqual(
            ("complete", 1, "corrupt_record_quarantine"),
            (check["state"], check["quarantined_records"]["plans"],
             check["writes"]))

    async def assert_completed_result_stays(self, error):
        """A health call completes the check while an attempt still runs."""

        gate = asyncio.Event()

        async def first_waits(number):
            if number == 1:
                await gate.wait()
                raise error

        with scans(first_waits) as seen:
            job = self.begin()
            await until(lambda: seen)
            # Past the wait for the running attempt, as a deep call is.
            await self.service._async_health_scan(requested_at=0.0)
            self.assertTrue(self.service.store_checked)
            gate.set()
            await job
        self.assertIsNone(self.service._store_check_retry)
        check = self.service._historical_validation_health()
        self.assertEqual(("complete", None),
                         (check["state"], check["failure_category"]))

    async def test_a_late_failure_does_not_hide_a_completed_check(self):
        await self.assert_completed_result_stays(OSError("made up"))

    async def test_a_late_overtaken_attempt_does_not_hide_it_either(self):
        await self.assert_completed_result_stays(
            governance._validation_context_refusal())

    async def test_no_list_is_complete_between_two_attempts(self):
        """No rebuild runs there either: it has not read the task files."""

        done = await self.applied()
        open_plan = (await self.core_restart())["plan"]
        (path,) = self.root.rglob(f"*.{done['task_id']}.json")
        path.write_text("{", encoding="utf-8")
        service = self.service

        for number, error in enumerate((
            OSError("made up"), governance._validation_context_refusal())):
            async def loses(_number):
                raise error

            with self.subTest(number), scans(loses), patch.object(
                governance, "_STORE_CHECK_RETRY_SECONDS",
                {"moved": (300, 300), "failed": (300, 300)},
            ):
                if number:
                    service._store_check_retry.cancel()
                    service._launch_store_check()
                else:
                    self.begin()
                await until(lambda: service._historical_validation_job.done())
                self.assertIsNotNone(service._store_check_retry)
                for _round in range(2):
                    for status in ("", "awaiting_approval"):
                        answer = await service.async_list_plans(status, 20)
                        self.assertIs(True, answer["partial"])
                        self.assertEqual(
                            "rebuilding", answer["projection_index"]["status"])
                    stuck = service.stuck_governance_records()
                    self.assertEqual(
                        "rebuilding", stuck["projection_failed_plans_status"])
                    self.assertIs(
                        False, service.projection_index_status()["current"])
                    self.assertIsNone(service.projection_rebuild_job())
                    await asyncio.sleep(0.02)
        service._store_check_retry.cancel()
        service._launch_store_check()
        await until(lambda: service.store_checked)
        answer = await service.async_list_plans("", 20)
        self.assertEqual("current", answer["projection_index"]["status"])
        self.assertIn(open_plan["plan_id"],
                      [plan["plan_id"] for plan in answer["plans"]])
        self.assertIs(True, service.projection_index_status()["current"])
        self.assertEqual(1, answer["projection_failure_count"])

    async def test_an_index_a_lost_health_call_left_is_not_complete(self):
        """It published the index, then failed: nothing proved the store."""

        open_plan = (await self.core_restart())["plan"]
        service = self.service

        async def first_fails(number):
            if number == 1:
                raise OSError("made up")

        async def overtaken(*_args, **_kwargs):
            raise governance._validation_context_refusal()

        with scans(first_fails), patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS",
            {"moved": (300, 300), "failed": (300, 300)},
        ):
            self.begin()
            await until(lambda: service._store_check_retry is not None)
            with patch.object(service.f3_runtime, "async_health", overtaken), \
                    self.assertRaises(GovernanceError):
                await service.async_health_summary()
            self.assertIs(True, service._projection_index_current())
            self.assertIs(True, service.store_check_pending)
            self.assertEqual(
                {"current": False, "failure_plan_ids": None},
                service.projection_index_status())
            self.assertEqual(
                "rebuilding",
                service.stuck_governance_records()["projection_failed_plans_status"])
            answer = await service.async_list_plans("awaiting_approval", 20)
            self.assertEqual([open_plan["plan_id"]],
                             [plan["plan_id"] for plan in answer["plans"]])
            self.assertIs(True, answer["partial"])
            self.assertEqual("rebuilding", answer["projection_index"]["status"])

    async def test_a_list_under_way_when_the_check_starts_is_not_complete(self):
        for _number in range(3):
            await self.reload()
        service = self.service
        await service.async_health_summary()
        # The same process before its start: nothing is checked yet.
        service._store_checked = False
        before = await service.async_list_plans("", 20)
        self.assertEqual((False, "current"),
                         (before["partial"], before["projection_index"]["status"]))
        real, started = governance._yield_to_due_work, []

        async def launched():
            if not started:
                started.append(True)
                self.begin()
            await real()

        with held(), patch.object(governance, "_yield_to_due_work", launched):
            answer = await service.async_list_plans("", 20)
            self.assertEqual([True], started)
            self.assertIs(True, service._projection_index_current())
            self.assertEqual(3, answer["count"])
            self.assertIs(True, answer["partial"])
            self.assertEqual("rebuilding", answer["projection_index"]["status"])

    async def test_a_rebuild_under_way_publishes_nothing_in_the_window(self):
        for _number in range(3):
            await self.reload()
        service = self.service
        service._start_projection_rebuild()
        job = service.projection_rebuild_job()
        self.assertIsNotNone(job)
        real, started = governance._yield_to_due_work, []

        async def launched():
            if not started:
                started.append(True)
                self.begin()
            await real()

        with held() as gate, patch.object(
            governance, "_yield_to_due_work", launched
        ):
            await job
            self.assertEqual([True], started)
            self.assertIsNone(service._projection_index_context)
            self.assertIsNone(service._projection_rebuild_retry_at)
            gate.set()
            await until(lambda: service.store_checked)
        self.assertIs(True, service.projection_index_status()["current"])

    async def test_an_expiry_that_cannot_be_judged_ends_the_check(self):
        """The check leaves the save to a health call, but not the question."""

        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        self.clock.advance(minutes=125)
        stored, asked = path.read_bytes(), []

        def refused(_plan, **_kwargs):
            asked.append(True)
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)

        with patch.object(
            self.service, "_require_projection_policy_snapshot", refused
        ):
            await self.begin()
        self.assertTrue(asked)
        self.assertFalse(self.service.store_checked)
        self.assertEqual(NOT_CHECKED, storage_status(self.service))
        self.assertEqual(stored, path.read_bytes())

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


class OnePieceTests(_Window):
    """After five overtaken checks the next one runs without an await."""

    def builds(self):
        """Each one-piece run of this service, with its result."""

        real, seen = self.service._check_store_in_one_piece, []

        def run():
            seen.append("started")
            outcome = real()
            seen[-1] = "finished"
            return outcome

        patched = patch.object(self.service, "_check_store_in_one_piece", run)
        patched.start()
        self.addCleanup(patched.stop)
        return seen

    @contextmanager
    def overtaken(self, other=()):
        """Each normal check is overtaken; those numbered in ``other`` fail."""

        async def before(number):
            if number in other:
                raise OSError("made up")
            raise governance._validation_context_refusal()

        with scans(before) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS", SOON
        ):
            yield seen

    async def assert_refused(self, builds, code, status=NOT_CHECKED):
        """The run ends as a failed attempt, and normal attempts follow."""

        state = self.service._historical_validation
        with self.overtaken() as seen:
            self.begin()
            await until(lambda: builds == ["started"])
            self.assertEqual(("failed", code.value),
                             (state["state"], state["failure_category"]))
            self.assertEqual({"moved": 5, "failed": 1},
                             self.service._store_check_failures)
            self.assertEqual(0, self.service._store_check_overtaken)
            self.assertEqual(status, storage_status(self.service))
            self.assertTrue(self.service._projection_index_rebuilding())
            self.assertFalse(self.service._projection_index_current())
            self.assertIsNone(self.service._health_cache_key)
            await until(lambda: len(seen) >= 8)
            self.assertEqual(["started"], builds)
            self.assertFalse(self.service.store_checked)
            await self.service.aclose_store_check()

    async def test_saves_without_an_end_do_not_hold_the_check_back(self):
        """Each check meets a real save; the sixth attempt ends the wait."""

        for _number in range(2):
            await self.reload()
        real = self.service._require_health_generations
        plans = self.service.repository

        def fence(*args):
            plans.save(plans.get(plans.navigation_plan_ids()[0]))
            return real(*args)

        async def nothing(_number):
            pass

        builds, done = self.builds(), []
        with patch.object(self.service, "_require_health_generations", fence), \
                patch.object(governance, "_STORE_CHECK_RETRY_SECONDS", SOON), \
                scans(nothing) as seen:
            self.begin(lambda: done.append(self.service.store_checked))
            await until(lambda: self.service.store_checked)
            await asyncio.sleep(0.1)
        self.assertEqual([True] * 5, seen)
        self.assertEqual(["finished"], builds)
        self.assertEqual([True], done)
        self.assertEqual("healthy", storage_status(self.service))
        check = self.service.health_summary()["historical_validation"]
        self.assertEqual(
            ("complete", None, 2, 0, 0, "none"),
            tuple(check[name] for name in (
                "state", "failure_category", "plans_validated",
                "tasks_collected", "deferred_lifecycle_plans",
                "lifecycle_writes")))

    async def test_four_overtaken_checks_are_not_enough(self):
        async def before(number):
            if number <= 4:
                raise governance._validation_context_refusal()

        builds = self.builds()
        with scans(before) as seen, patch.object(
            governance, "_STORE_CHECK_RETRY_SECONDS", SOON
        ):
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual(([True] * 5, []), (seen, builds))

    async def test_a_failed_check_neither_counts_nor_sets_the_count_back(self):
        builds = self.builds()
        with self.overtaken(other=(2, 5)) as seen:
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual(7, len(seen))
        self.assertEqual(["finished"], builds)
        self.assertEqual({"moved": 5, "failed": 2},
                         self.service._store_check_failures)

    async def test_failed_checks_alone_bring_no_such_run(self):
        builds = self.builds()
        with self.overtaken(other=range(1, 1000)) as seen:
            self.begin()
            await until(lambda: len(seen) >= 12)
            self.assertEqual([], builds)
            self.assertFalse(self.service.store_checked)
            await self.service.aclose_store_check()

    async def test_after_a_failed_run_five_more_overtaken_checks_bring_the_next(self):
        real, runs = self.service._build_health_summary, []

        def build(**kwargs):
            runs.append(True)
            if len(runs) == 1:
                raise OSError("made up")
            return real(**kwargs)

        with self.overtaken() as seen, patch.object(
            self.service, "_build_health_summary", build
        ):
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual((2, 10), (len(runs), len(seen)))
        self.assertEqual({"moved": 10, "failed": 1},
                         self.service._store_check_failures)

    async def test_an_overtaken_run_waits_as_an_overtaken_check(self):
        """It cannot lose to a save, but the secrets can be set anew."""

        runs = []

        def build(**_kwargs):
            runs.append(True)
            raise governance._validation_context_refusal()

        with self.overtaken() as seen, patch.object(
            self.service, "_build_health_summary", build
        ):
            self.begin()
            await until(lambda: len(seen) >= 8)
            self.assertEqual(1, len(runs))
            self.assertEqual(0, self.service._store_check_failures["failed"])
            self.assertFalse(self.service.store_checked)
            await self.service.aclose_store_check()

    async def test_a_health_call_does_not_start_it(self):
        builds = self.builds()
        with held() as gate:
            self.begin()
            await asyncio.sleep(0)
            self.service._store_check_overtaken = 5
            self.assertEqual("pending", self.service.health_summary()["status"])
            self.assertEqual([], builds)
            gate.set()
            await until(lambda: self.service.store_checked)
        self.assertEqual([], builds)

    async def test_a_damaged_plan_is_named_as_in_the_normal_check(self):
        await self.core_restart()
        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        path.write_text("{", encoding="utf-8")
        with self.overtaken():
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual("degraded", storage_status(self.service))
        in_one_piece = self.service.health_summary()["damaged_records"]
        self.assertEqual(1, len(in_one_piece))
        normal = await self.service.async_health_summary()
        self.assertEqual(normal["damaged_records"], in_one_piece)

    async def test_a_damaged_task_is_never_called_healthy(self):
        done = await self.applied()
        (path,) = self.root.rglob(f"*.{done['task_id']}.json")
        path.write_text("{", encoding="utf-8")
        with self.overtaken():
            self.begin()
            await until(lambda: self.service.store_checked)
        summary = self.service.health_summary()
        self.assertEqual(
            "degraded", summary["execution_tasks"]["storage_status"])
        self.assertEqual(1, summary["plans_by_policy_class"]["projection_failed"])

    async def test_a_wrong_type_is_a_failed_attempt(self):
        """As in the normal check, which names the same kind of error."""

        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        await self.core_restart()
        stored = json.loads(path.read_bytes())
        stored["created_at"] = 7
        path.write_text(json.dumps(stored), encoding="utf-8")
        builds = self.builds()
        with self.overtaken() as seen:
            self.begin()
            await until(lambda: len(seen) >= 8)
            self.assertEqual(["started"], builds)
            self.assertEqual(1, self.service._store_check_failures["failed"])
            self.assertEqual(NOT_CHECKED, storage_status(self.service))
            await self.service.aclose_store_check()

    async def test_a_folder_that_cannot_be_listed_is_a_failed_attempt(self):
        await self.applied()
        plans, tasks = self.service.repository, self.service.task_repository
        for root, code in (
            (plans.root, ErrorCode.CHANGE_PLAN_STORAGE_ERROR),
            (plans.operational_root, ErrorCode.CHANGE_PLAN_STORAGE_ERROR),
            (tasks.root, ErrorCode.EXECUTION_TASK_STORAGE_ERROR),
        ):
            with self.subTest(root.name), self.unlisted(root), \
                    self.assertRaises(GovernanceError) as raised:
                self.service._check_store_in_one_piece()
            self.assertIs(code, raised.exception.code)
            self.assertIsNone(self.service._health_cache_key)

    async def test_a_plan_in_the_wrong_folder_is_a_failed_attempt(self):
        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        await self.core_restart()
        path.rename(self.other_folder(path))
        await self.assert_refused(
            self.builds(), ErrorCode.CHANGE_PLAN_STORAGE_ERROR)

    async def test_a_plan_in_both_folders_is_a_failed_attempt(self):
        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        self.other_folder(path).write_bytes(path.read_bytes())
        await self.assert_refused(
            self.builds(), ErrorCode.CHANGE_PLAN_STORAGE_ERROR, "error")

    async def test_a_task_store_in_error_is_a_failed_attempt(self):
        """The build answers it with a status and raises nothing."""

        with patch.object(
            self.service.task_repository, "health",
            side_effect=ExecutionTaskStorageError("made up"),
        ), patch.object(self.runtime, "_readiness_fault") as fault:
            await self.assert_refused(
                self.builds(), ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        fault.assert_called_once_with("health")

    async def test_an_expiry_that_is_due_is_saved_and_named(self):
        path = self.plan_path((await self.reload())["plan"]["plan_id"])
        self.clock.advance(minutes=125)
        order, real = [], ChangePlanRepository.save
        guard = self.service._before_lifecycle_write

        def save(repository, plan, *args, **kwargs):
            order.append("save")
            return real(repository, plan, *args, **kwargs)

        def guarded(*args):
            order.append("guard")
            return guard(*args)

        with self.overtaken(), patch.object(
            ChangePlanRepository, "save", save
        ), patch.object(self.service, "_before_lifecycle_write", guarded):
            self.begin()
            await until(lambda: self.service.store_checked)
        self.assertEqual("guard", order[0])
        self.assertIn("save", order)
        self.assertEqual(PlanStatus.EXPIRED.value,
                         json.loads(path.read_bytes())["status"])
        check = self.service._historical_validation_health()
        self.assertEqual("due_expiry", check["lifecycle_writes"])

    async def test_a_health_call_under_way_is_overtaken_by_it(self):
        """It never answers with a mix of its own read and the other's."""

        await self.applied()
        real = self.service._safety_verdict_lookup
        answers = []

        def lookup(*args, **kwargs):
            # The call has read every record and now waits for its worker.
            asyncio.get_running_loop().call_soon(
                lambda: answers.append(self.service._check_store_in_one_piece()))
            return real(*args, **kwargs)

        with patch.object(self.service, "_safety_verdict_lookup", lookup), \
                self.assertRaises(GovernanceError) as raised:
            await self.service.async_health_summary()
        self.assertEqual({"reason": "health_snapshot_superseded"},
                         raised.exception.details)
        self.assertEqual(1, len(answers))
        self.assertEqual(
            1, (await self.service.async_health_summary())["total_plans"])

    async def test_a_health_call_at_its_last_step_is_overtaken_by_it(self):
        await self.applied()
        real, answers = self.runtime.async_health, []

        async def health(**kwargs):
            answers.append(self.service._check_store_in_one_piece())
            return await real(**kwargs)

        with patch.object(self.runtime, "async_health", health), \
                self.assertRaises(GovernanceError) as raised:
            await self.service.async_health_summary()
        self.assertEqual({"reason": "health_snapshot_superseded"},
                         raised.exception.details)
        self.assertEqual(1, len(answers))


class SameRefusalTests(_Window):
    """What ``collect_health`` of a store refuses, the one-piece run refuses.

    Each case is one place where one of the two functions ends with an error,
    or a neighbour that both pass over and name.
    """

    PLANS = ErrorCode.CHANGE_PLAN_STORAGE_ERROR.value
    TASKS = ErrorCode.EXECUTION_TASK_STORAGE_ERROR.value

    async def two_plans(self):
        """An ordinary one and an operational one."""

        made = await self.service.create_plan(
            title="Made up", description="Made up", operation="create_automation",
            automation_id="synthetic_one", proposed_config={
                "alias": "Made up", "mode": "single", "conditions": [],
                "triggers": [{"trigger": "time", "at": "12:00:00"}],
                "actions": [{"delay": 1}]})
        other = (await self.core_restart())["plan"]
        paths = [self.plan_path(plan["plan_id"]) for plan in (made, other)]
        plans = self.service.repository
        self.assertEqual([plans.root, plans.operational_root],
                         [path.parent for path in paths])
        return paths

    async def two_tasks(self):
        paths = []
        for _number in range(2):
            done = await self.applied()
            (path,) = self.root.rglob(f"*.{done['task_id']}.json")
            paths.append(path)
        return paths

    @staticmethod
    def changed(path, **changes):
        path.write_text(json.dumps({**json.loads(path.read_bytes()), **changes}),
                        encoding="utf-8")

    async def assert_same(self, normal, one_piece=None):
        """Both answer so, whichever comes first; ``None`` is a passed check."""

        async def scan():
            await self.service._async_health_scan(requested_at=0.0, warmup=True)

        async def build():
            self.service._check_store_in_one_piece()

        for run, expected in ((build, one_piece or normal), (scan, normal),
                              (build, one_piece or normal)):
            code = None
            try:
                await run()
            except Exception as exc:
                code = governance.client_error_category(exc)
            self.assertEqual(expected, code, run.__name__)

    async def assert_named(self):
        """Both pass over the file, and neither calls the store healthy."""

        await self.assert_same(None)
        summary = self.service._health_cache
        self.assertEqual(1, summary["plans_by_policy_class"]["projection_failed"])
        self.assertIn("degraded", (summary["storage"]["status"],
                                   summary["execution_tasks"]["storage_status"]))

    async def test_an_undamaged_store_passes_both(self):
        await self.two_plans()
        await self.two_tasks()
        await self.assert_same(None)
        self.assertEqual("healthy", self.service._health_cache["storage"]["status"])

    async def test_a_contract_without_a_folder(self):
        """Each with and without the policy part, in the ordinary folder."""

        _ordinary, path = await self.two_plans()
        stored = json.loads(path.read_bytes())
        path.unlink()
        path = self.other_folder(path)
        for number, other in ((4, {}), (3, {"operational": None})):
            for policy in (stored["policy_decision"], None):
                with self.subTest(contract=number, policy=policy is not None):
                    self.assertTrue(stored["policy_decision"])
                    path.write_text(json.dumps({
                        **stored, "contract_version": number,
                        "policy_decision": policy, **other}), encoding="utf-8")
                    await self.assert_same(self.PLANS)

    async def test_a_plan_in_the_wrong_folder(self):
        for path in await self.two_plans():
            with self.subTest(path.parent.name):
                other = path.rename(self.other_folder(path))
                await self.assert_same(self.PLANS)
                other.rename(path)
        await self.assert_same(None)

    async def test_a_plan_in_both_folders(self):
        path, _operational = await self.two_plans()
        self.other_folder(path).write_bytes(path.read_bytes())
        await self.assert_same(self.PLANS)

    async def test_a_plan_in_the_wrong_folder_with_a_damaged_task(self):
        """Health counts it by its task, and its folder is looked at too."""

        task, _other = await self.two_tasks()
        path = self.plan_path(task.name.split(".")[0])
        path.rename(self.other_folder(path))
        task.write_text("{", encoding="utf-8")
        with self.assertRaises(GovernanceError):
            self.service._check_store_in_one_piece()
        await self.assert_same(self.PLANS)

    async def test_a_plan_file_that_leads_nowhere(self):
        path, _operational = await self.two_plans()
        path.with_name(f"{'0' * len(path.stem)}.json").symlink_to(
            path.with_name("gone"))
        await self.assert_same(self.PLANS)

    async def test_a_plan_file_that_cannot_be_looked_at(self):
        path, _operational = await self.two_plans()
        path.unlink()
        path.symlink_to(path.name)
        await self.assert_same(self.PLANS)

    async def test_a_plan_whose_id_is_none(self):
        path, _operational = await self.two_plans()
        self.changed(path, plan_id="strange")
        path.rename(path.with_name("strange.json"))
        await self.assert_same(self.PLANS, "invalid_request")

    async def test_a_plan_file_with_another_plans_id(self):
        path, operational = await self.two_plans()
        path.write_bytes(operational.read_bytes())
        await self.assert_named()

    async def test_two_unsafe_plans_with_the_same_text(self):
        """The shared scan of equal text names the second one as well."""

        for _number in range(2):
            plan_id = (await self.reload())["plan"]["plan_id"]
        stored = json.loads(self.plan_path(plan_id).read_bytes())
        self.service.sensitive_values = (stored["title"],)
        await self.assert_same(None)
        self.assertEqual(2, self.service._health_cache[
            "plans_by_policy_class"]["projection_failed"])

    async def test_a_task_file_that_leads_nowhere(self):
        path, _other = await self.two_tasks()
        path.with_name(f"{path.name[:-9]}0000.json").symlink_to(
            path.with_name("gone"))
        await self.assert_same(self.TASKS)

    async def test_a_task_file_that_cannot_be_looked_at(self):
        path, _other = await self.two_tasks()
        path.unlink()
        path.symlink_to(path.name)
        await self.assert_same(self.TASKS)

    async def test_a_task_file_name_without_ids(self):
        path, _other = await self.two_tasks()
        copy = path.with_name("strange.json")
        copy.write_bytes(path.read_bytes())
        await self.assert_same(self.TASKS)
        path.unlink()
        await self.assert_same(self.TASKS)

    async def test_a_second_owner_of_a_plan(self):
        """As a file of its own, and inside the file of another task."""

        path, other = await self.two_tasks()
        plan_id, task_id, _suffix = path.name.split(".")
        second = task_id[:-4] + ("1111" if task_id.endswith("0000") else "0000")
        text = path.read_text(encoding="utf-8").replace(task_id, second)
        copy = path.with_name(f"{plan_id}.{second}.json")
        copy.write_text(text, encoding="utf-8")
        await self.assert_same(self.TASKS)
        copy.unlink()
        other.write_text(text, encoding="utf-8")
        await self.assert_same(self.TASKS)

    async def test_one_task_id_for_two_plans(self):
        path, other = await self.two_tasks()
        task_id, second = (item.name.split(".")[1] for item in (path, other))
        other.with_name(other.name.replace(second, task_id)).write_text(
            other.read_text(encoding="utf-8").replace(second, task_id),
            encoding="utf-8")
        other.unlink()
        await self.assert_same(self.TASKS)

    async def test_a_copy_inside_the_file_of_another_task(self):
        path, other = await self.two_tasks()
        path.write_bytes(other.read_bytes())
        await self.assert_named()

    async def test_a_listing_that_fails_half_way(self):
        await self.two_plans()
        await self.two_tasks()
        real = os.scandir

        class Half:
            """The first entry, then an error."""

            def __init__(self, entries):
                self.entries = entries

            def __enter__(self):
                return self

            def __exit__(self, *_error):
                self.entries.close()

            def __iter__(self):
                yield next(self.entries)
                raise OSError("made up")

        plans, tasks = self.service.repository, self.service.task_repository
        for root, code in ((plans.root, self.PLANS),
                           (plans.operational_root, self.PLANS),
                           (tasks.root, self.TASKS)):
            def scandir(path=".", root=root):
                entries = real(path)
                return Half(entries) if Path(path) == root else entries

            with self.subTest(root.name), patch.object(os, "scandir", scandir):
                await self.assert_same(code)

    async def test_a_folder_that_cannot_be_looked_at(self):
        """The folders of the steps and of the locks too, as in the scan."""

        await self.two_tasks()
        real = Path.stat
        plans, tasks = self.service.repository, self.service.task_repository
        for root, code in (
            (plans.root, self.PLANS),
            (plans.operational_root, self.PLANS),
            (tasks.root, self.TASKS),
            (self.runtime.children.root, self.TASKS),
            (self.runtime.locks.root, self.TASKS),
        ):
            def stat(path, *args, root=root, **kwargs):
                if path == root:
                    raise PermissionError("made up")
                return real(path, *args, **kwargs)

            with self.subTest(root.name), patch.object(Path, "stat", stat):
                await self.assert_same(code)

    async def test_a_task_store_that_cannot_be_read_keeps_changes_off(self):
        """The one-piece run alone closes the gate, as the normal scan does."""

        await self.two_tasks()
        real = Path.stat
        tasks = self.service.task_repository

        def unseen(root):
            def stat(path, *args, **kwargs):
                if path == root:
                    raise PermissionError("made up")
                return real(path, *args, **kwargs)

            return patch.object(Path, "stat", stat)

        for name, broken in (
            ("tasks", unseen(tasks.root)),
            ("steps", unseen(self.runtime.children.root)),
            ("locks", unseen(self.runtime.locks.root)),
            ("index", patch.object(
                tasks, "navigation_metrics",
                side_effect=ExecutionTaskStorageError("made up"))),
        ):
            await self.runtime.recover_once("periodic")
            self.runtime._clear_readiness_fault(
                "health", self.runtime._readiness_faults.get("health"))
            self.assertNotIn("health", self.runtime.readiness_state()["faults"])
            with self.subTest(name), broken:
                with self.assertRaises(GovernanceError) as raised:
                    self.service._check_store_in_one_piece()
                self.assertEqual(self.TASKS, raised.exception.code.value)
                state = self.runtime.readiness_state()
                self.assertIs(False, state["execution_ready"])
                self.assertIn("health", state["faults"])

    async def test_a_service_without_the_step_runtime_names_it_too(self):
        await self.two_tasks()
        real, root = Path.stat, self.service.task_repository.root

        def stat(path, *args, **kwargs):
            if path == root:
                raise PermissionError("made up")
            return real(path, *args, **kwargs)

        with patch.object(self.service, "f3_runtime", None), \
                patch.object(Path, "stat", stat), \
                self.assertRaises(GovernanceError) as raised:
            self.service._check_store_in_one_piece()
        self.assertEqual(self.TASKS, raised.exception.code.value)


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

    async def test_a_cursor_that_breaks_during_the_pass_keeps_changes_off(self):
        """The stamps leave the cursors out, so each is read again."""

        plan = await self._grant(await self.reload())
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        for name in ("active_recovery_checkpoint", "active_recovery_cursor",
                     "recovery_cursor"):
            broken = []

            def during():
                fails = patch.object(
                    self.runtime.children, name, side_effect=OSError("made up"))
                fails.start()
                broken.append(fails)

            with self.subTest(name):
                with self.assertRaises(Exception):
                    await self.reads(during)
                self.assertEqual(1, len(broken))
                self.assertIs(
                    False, self.runtime.readiness_state()["execution_ready"])
            for fails in broken:
                fails.stop()

    async def test_a_fault_during_the_pass_is_read_again(self):
        plan = await self._grant(await self.reload())
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(
            2, await self.reads(lambda: self.runtime._readiness_fault("health")))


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
