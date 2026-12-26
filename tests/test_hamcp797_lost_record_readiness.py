"""HAMCP-797 (R220-01a, Codex round 3): a lost record keeps new changes refused.

The publication step and the owner check read the records of unfinished F3
tasks outside the part of the pass that used to report a failed read. A lost
or unreadable child or manifest must set the ``recovery_pass`` fault, wherever
it is found first. Until a complete pass has read everything again, a new,
approved, unrelated change is refused, its approval stays unused and nothing
is sent. A stopped apply still raises its own exception.

Every test starts from a healthy runtime, injects no fault and never calls
health before the check.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_cut_off_publication as cut
from tests import test_hamcp797_intent_projection as projection

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.persistence import (
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

LOSSES = ("child_missing", "child_unreadable", "manifest_missing", "manifest_unreadable")
SENDS = {"intent": 0, "send": 1}


class _Lost(cut._CutOff):
    def faults(self):
        return set(self.runtime._readiness_faults)

    def assert_ready(self):
        self.assertEqual(set(), self.faults())
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    async def healthy(self):
        """A complete pass, and a second change that is approved already."""

        await self.sweep(strict=False)
        self.assert_ready()
        self.other = await self.approved_rename(window.HALL)

    async def stopped(self, where, error=None, at_stop=lambda: None):
        """An apply that ends at its intent or right after its send."""

        created = await self.approved_rename(window.PORCH)
        children = self.runtime.children
        commit = children.commit_dispatch_intent
        error = error or asyncio.CancelledError("synthetic stop")

        def stop(*args, **kwargs):
            if where == "intent":
                commit(*args, **kwargs)
            at_stop()
            raise error

        inner, first = self.runtime._apply, []

        async def noted(*args):
            try:
                return await inner(*args)
            except BaseException as exc:
                first.append(exc)
                raise

        name = {"intent": "commit_dispatch_intent", "send": "record_dispatch_result"}[where]
        with (
            patch.object(children, name, stop),
            patch.object(self.runtime, "_apply", noted),
            self.assertRaises(BaseException) as raised,
        ):
            await self.apply(created)
        # The executor may answer an error with one of its own. Whatever the
        # apply raised first is what the caller gets.
        self.assertIs(first[0], raised.exception)
        if isinstance(error, asyncio.CancelledError):
            self.assertIs(error, raised.exception)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertNotIn(task.state, TERMINAL_TASK_STATES)
        return task

    def lose(self, loss):
        """Lose the only such file; the result puts it back."""

        kind, how = loss.split("_")
        (path,) = (self.root / "plans").rglob(f"*.{kind}.json")
        content = path.read_bytes()
        if how == "missing":
            path.unlink()
        else:
            path.write_bytes(b"not json")
        return lambda: path.write_bytes(content)

    async def assert_new_change_is_refused(self):
        writes, plan_id = len(self.ws.writes()), self.other["plan_id"]
        self.assertFalse(self.runtime.readiness_state()["execution_ready"])
        with self.assertRaises(GovernanceError) as refused:
            await self.apply(self.other)
        self.assertEqual(ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code)
        self.assertIsNone(self.repository.get(plan_id).approval.consumed_at)
        self.assertIsNone(self.service.task_repository.get_for_plan(plan_id))
        self.assertEqual(writes, len(self.ws.writes()))

    async def busy_pass(self, task):
        """A complete pass that never looks at this task.

        Its plan lock is held, and earlier work fills the whole batch, so the
        scheduler does not look for more unfinished tasks in this pass.
        """

        with (
            patch.object(f3_runtime_module, "RECOVERY_BATCH_SIZE", 0),
            patch.object(
                self.runtime,
                "_active_recovery_candidates",
                side_effect=AssertionError("the batch is full"),
            ),
        ):
            async with self.service._plan_locks[task.plan_id]:
                await self.runtime.recover_once("periodic")
        self.assertTrue(self.runtime._last_sweep_complete)

    async def recovers(self, restore, where, task):
        restore()
        await self.sweep(strict=False)
        self.assert_ready()
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        self.assert_published(declaration, response=False)
        result = await self.apply(self.other)
        self.assertEqual("succeeded_verified", result["task_state"])
        await self.settles(
            declaration, "succeeded_verified" if SENDS[where] else "verification_mismatch"
        )
        self.assertIn(self.parent(declaration).state, TERMINAL_TASK_STATES)
        self.assertEqual(SENDS[where] + 1, len(self.ws.writes()))
        self.assertEqual((), self.runtime.locks.records())
        self.assert_ready()


for _name in dir(_Lost):
    if _name.startswith("test_"):
        setattr(_Lost, _name, None)


class PassTests(_Lost):
    """The loss is there before the pass, or comes after its F3 step."""

    async def case(self, loss, where):
        await self.healthy()
        task = await self.stopped(where)
        self.assert_ready()
        restore = self.lose(loss)
        await self.sweep(strict=False)
        self.assertIn("recovery_pass", self.faults())
        await self.assert_new_change_is_refused()
        # It stays so for as long as the file is lost.
        await self.sweep(strict=False)
        await self.assert_new_change_is_refused()
        await self.recovers(restore, where, task)


class GapTests(_Lost):
    async def case(self, loss, where):
        """Only the owner check of the older reconciler can see it."""

        await self.healthy()
        made = []

        async def typed_recovery():
            made.append(await self.stopped(where))
            made.append(self.lose(loss))

        await self.sweep(
            fan=SimpleNamespace(recover_once=typed_recovery), strict=False
        )
        task, restore = made
        self.assertNotIn(
            self.service.task_repository.get(task.task_id).state, TERMINAL_TASK_STATES
        )
        self.assertEqual({"recovery_pass"}, self.faults())
        await self.assert_new_change_is_refused()
        await self.recovers(restore, where, task)


class StoppedApplyTests(_Lost):
    async def stopped_with(self, loss, where, error):
        await self.healthy()
        kept = []
        task = await self.stopped(
            where, error, lambda: kept.append(self.lose(loss))
        )
        return kept[0], task

    async def cancelled(self, loss, where):
        restore, task = await self.stopped_with(loss, where, None)
        self.assertEqual({"recovery_pass"}, self.faults())
        await self.assert_new_change_is_refused()
        await self.recovers(restore, where, task)

    async def failed(self, loss, where):
        restore, task = await self.stopped_with(loss, where, RuntimeError("synthetic"))
        faults = self.faults()
        self.assertIn("recovery_pass", faults)
        await self.assert_new_change_is_refused()
        if "execution_storage" in faults:
            await self.kept_until_a_restart(restore)
        elif loss == "child_missing":
            await self.keeps_its_locks(restore, where, task)
        else:
            await self.recovers(restore, where, task)
        if os.environ.get("HAMCP797_SHOW"):
            print("FAILED-APPLY", loss, where, sorted(faults))

    async def keeps_its_locks(self, restore, where, task):
        """HAMCP-882: the executor finds no record after the error.

        The change may have been sent, so its locks stay. Nothing settles while
        the record is gone; once it is back, the change settles at the normal
        time and only then gives up its locks.
        """

        rows = self.runtime.locks.records()
        self.assertTrue(rows)
        for _ in range(3):
            self.clock[0] += timedelta(seconds=30)
            await self.sweep(strict=False)
            self.assertEqual(rows, self.runtime.locks.records())
            self.assertIn("recovery_pass", self.faults())
            self.assertFalse(self.runtime.readiness_state()["execution_ready"])
        restore()
        await self.sweep(strict=False)
        self.assert_ready()
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        self.assert_published(declaration, response=False)
        hours = 0
        while self.parent(declaration).state not in TERMINAL_TASK_STATES:
            self.assertLess(hours, 1)
            self.clock[0] += timedelta(hours=1)
            hours += 1
            await self.sweep()
        for _ in range(2):
            self.clock[0] += timedelta(hours=1)
            await self.sweep()
        ended, record = self.parent(declaration), self.record(declaration)
        self.assertNotEqual(projection.FALSE_END, ended.state.value)
        facts = self.runtime.dispatch_facts_for_task(ended)
        self.assertIs(True, facts.provider_dispatch_occurred)
        self.assertEqual(1, len(ended.provider_attempts))
        self.assertEqual(1, record.dispatch_count)
        self.assertEqual(SENDS[where], len(self.ws.writes()))
        self.assertEqual((), self.runtime.locks.records())
        if os.environ.get("HAMCP797_SHOW"):
            print(
                "KEPT-LOCKS", where, "parent", ended.state.value, "child",
                record.normalized_outcome, "hours", hours,
                "locks", len(self.runtime.locks.records()),
            )

    async def write_failed(self, error):
        """Today's rule for a failed write stays: refused until a restart."""

        await self.healthy()
        execute, kept = self.runtime._execute_child, []

        async def fail(*args, **kwargs):
            try:
                await execute(*args, **kwargs)
            except asyncio.CancelledError:
                kept.append(self.lose("child_missing"))
                raise error from None

        with patch.object(self.runtime, "_execute_child", fail):
            stop = asyncio.CancelledError("synthetic stop")
            children, created = self.runtime.children, await self.approved_rename(
                window.PORCH
            )
            commit = children.commit_dispatch_intent

            def cut_off(*args, **kwargs):
                commit(*args, **kwargs)
                raise stop

            with patch.object(children, "commit_dispatch_intent", cut_off):
                with self.assertRaises(type(error)) as raised:
                    await self.apply(created)
        self.assertIs(error, raised.exception)
        self.assertEqual({"recovery_pass", "execution_storage"}, self.faults())
        await self.assert_new_change_is_refused()
        await self.kept_until_a_restart(kept[0])

    async def kept_until_a_restart(self, restore):
        restore()
        await self.sweep(strict=False)
        self.assertEqual({"execution_storage"}, self.faults())
        await self.assert_new_change_is_refused()

    async def test_a_failed_write_keeps_its_own_fault(self):
        await self.write_failed(ExecutionStorageError("synthetic"))

    async def test_a_failed_public_write_keeps_its_own_fault(self):
        await self.write_failed(
            GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        )


def _case(name, *args):
    async def test(self):
        await getattr(self, name)(*args)

    return test


for _loss in LOSSES:
    for _where in SENDS:
        for _class, _name in (
            (PassTests, "case"),
            (GapTests, "case"),
            (StoppedApplyTests, "cancelled"),
            (StoppedApplyTests, "failed"),
        ):
            setattr(
                _class,
                f"test_{_loss}_after_the_{_where}_{_name}",
                _case(_name, _loss, _where),
            )
# A class left under a second module name is collected twice.
del _class


class SkippedTaskTests(_Lost):
    """A pass that did not look at a task cannot say that all is well."""

    async def after(self, found_by, loss="manifest_missing"):
        await self.healthy()
        task = await self.stopped("send")
        restore = self.lose(loss)
        if found_by == "step":
            await self.sweep(strict=False)
        else:
            with self.assertRaises(ExecutionRecordCorrupt):
                self.runtime.owns_post_intent_reconciliation(task.task_id)
        self.assertEqual({"recovery_pass"}, self.faults())
        await self.busy_pass(task)
        self.assertEqual({"recovery_pass"}, self.faults())
        await self.assert_new_change_is_refused()
        await self.recovers(restore, "send", task)

    async def test_a_fault_of_the_step_stays_when_the_plan_is_locked(self):
        await self.after("step")

    async def test_a_fault_of_the_owner_check_stays_when_the_plan_is_locked(self):
        await self.after("owner")


class ControlTests(_Lost):
    async def test_a_pass_over_a_locked_plan_sets_no_fault(self):
        await self.healthy()
        task = await self.stopped("send")
        restore = self.lose("manifest_missing")
        await self.busy_pass(task)
        self.assert_ready()
        restore()

    async def test_a_pass_during_a_send_sets_no_fault(self):
        await self.healthy()
        created = await self.approved_rename(window.PORCH)
        send, swept = self.ws.command, []

        async def during_the_send(payload, *args, **kwargs):
            if payload.get("type") == "config/entity_registry/update":
                self.assertTrue(self.service._plan_locks[created["plan_id"]].locked())
                await self.runtime.recover_once("periodic")
                swept.append(self.faults())
            return await send(payload, *args, **kwargs)

        with patch.object(self.ws, "command", during_the_send):
            result = await self.apply(created)
        self.assertEqual([set()], swept)
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assert_ready()

    async def test_a_child_that_was_never_claimed_sets_no_fault(self):
        await self.healthy()
        created = await self.approved_rename(window.PORCH)
        stop = asyncio.CancelledError("synthetic stop")
        with patch.object(self.runtime.children, "claim", side_effect=stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        self.assert_ready()
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        self.assertIsNone(self.record(declaration))
        self.assertFalse(self.runtime.owns_post_intent_reconciliation(task.task_id))
        self.assert_ready()
        await self.sweep(strict=False)
        self.assert_ready()

    async def test_an_unknown_task_is_not_owned_and_sets_no_fault(self):
        await self.healthy()
        self.assertFalse(self.runtime.owns_post_intent_reconciliation("0" * 32))
        self.assert_ready()


class AppliedPlanTests(_Lost):
    async def test_a_stop_between_the_finished_task_and_its_plan(self):
        """F3 stores the finished task first; the plan write is then lost."""

        await self.healthy()
        created = await self.approved_rename(window.PORCH)
        save = self.repository.save
        killed = []

        def die(plan, *args, **kwargs):
            if plan.plan_id == created["plan_id"] and plan.status.value == "applied":
                if not killed:
                    self.kill_point()
                killed.append(plan.plan_id)
                raise asyncio.CancelledError("synthetic kill")
            return save(plan, *args, **kwargs)

        with patch.object(self.repository, "save", die):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        self.assertTrue(killed)
        self.reopen()
        for trigger in ("startup", "periodic", "periodic"):
            await self.sweep(trigger=trigger)
            task = self.service.task_repository.get_for_plan(created["plan_id"])
            self.assertEqual("succeeded_verified", task.state.value)
            self.assertEqual(1, len(task.provider_attempts))
        facts = self.runtime.dispatch_facts_for_task(task)
        self.assertIs(True, facts.provider_dispatch_occurred)
        plan = self.service._load(created["plan_id"])
        # HAMCP-883: the next start corrects the plan the stop left behind.
        self.assertEqual("applied", plan.status.value)
        self.assertIsNone(plan.failure_information)
        self.assertEqual(1, len(self.ws.writes()))
        self.assertEqual((), self.runtime.locks.records())


if __name__ == "__main__":
    unittest.main()
