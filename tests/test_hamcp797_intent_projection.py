"""HAMCP-797 (R220-01): a stored intent is public before anything can wait.

The production sweep runs F3 recovery, then the older task reconciler. When
an apply stops after the durable intent, the public task does not name the
attempt yet, so every pass that skips the child (a live claim, a retry time, a
Core restart window) must still publish the intent first.

* Apply cancelled, process still running: the plan is ``applying`` and the
  older reconciler ends the task as ``failed_pre_dispatch``, which is false.
* Process killed: the next start marks the plan ``failed`` / ``not_applied``.
  Publishing only the attempt would then end the task ``failed_post_dispatch``,
  so the plan must be put back to "sent, result unknown" as well.

Nothing is sent again, and work without an intent is never published.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_window_recovery as recovery

from ha_mcp_engineering import application
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime_module
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

FALSE_END = "failed_pre_dispatch"


def assert_applied_means_done(test, service):
    """HAMCP-797 (R220-01b): an F3 plan is ``applied`` only when all is proven.

    Checked after every full sweep of these tests. The older reconciler reads
    ``applied`` as success, so an open child under such a plan would be called
    successful too early.
    """

    for task_id in service.task_repository.f3_task_ids():
        task = service.task_repository.get(task_id)
        plan = service.repository.read_for_inspection(task.plan_id)
        if plan is None or plan.status is not PlanStatus.APPLIED:
            continue
        children = service.f3_runtime.children
        declarations = children.declarations_for_task(task_id)
        test.assertTrue(declarations)
        for declaration in declarations:
            record = children.get(declaration["child_id"])
            test.assertIsNotNone(record)
            test.assertTrue(record.terminal, record.state)
            test.assertEqual("succeeded_verified", record.normalized_outcome)


def stop_the_pass(_code, error):
    """HAMCP-879: a start turns governed changes off here. These tests want the
    error itself."""

    raise error


def raise_the_logged_error(*_args, **_kwargs):
    raise  # the error that the pass is handling


async def production_pass(trigger, *, strict, gap):
    """One real pass. ``gap`` says that a test does something between F3 and
    the older reconciler, in the place of a direct control. Since HAMCP-879 a
    start runs the controls first, so only the periodic pass has that gap. It
    logs an error where a strict pass raises it; here it is raised as well."""

    if not (strict and gap):
        await application._run_f3_recovery_pass(trigger, strict=strict)
        return
    with patch.object(application, "log_event", raise_the_logged_error):
        await application._run_f3_recovery_pass(trigger, strict=False)


class _ProductionSweep(recovery._WindowFixture):
    # Only the forced state of R220-01b turns this off.
    applied_is_checked = True

    async def sweep(self, *, fan=None, trigger="periodic", strict=True):
        try:
            await self._full_sweep(fan, trigger, strict)
        finally:
            if self.applied_is_checked:
                assert_applied_means_done(self, self.service)

    async def _full_sweep(self, fan, trigger, strict):
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service, restrict=stop_the_pass),
            FAN_OPERATIONS=SimpleNamespace(service=fan),
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await production_pass(trigger, strict=strict, gap=fan is not None)

    def kill_point(self):
        """Keep the files exactly as a killed process would leave them.

        The stop itself is an exception, so code after it still runs here. A
        real kill runs none of it: ``reopen`` puts these files back.
        """

        self.killed = self.root.with_name(self.root.name + "-killed")
        shutil.rmtree(self.killed, ignore_errors=True)
        shutil.copytree(self.root, self.killed)
        self.addCleanup(shutil.rmtree, self.killed, ignore_errors=True)

    async def stop_after_intent(self, entity_id=window.PORCH):
        children = self.runtime.children
        commit = children.commit_dispatch_intent

        def commit_and_keep(*args, **kwargs):
            commit(*args, **kwargs)
            self.kill_point()

        with patch.object(children, "commit_dispatch_intent", commit_and_keep):
            return await super().stop_after_intent(entity_id)

    def reopen(self):
        """A new process over the files of the killed one; nothing recovered yet."""

        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(self.killed, self.root, dirs_exist_ok=True)
        core = self.runtime.core_runtime
        self.repository = ChangePlanRepository(self.root / "plans")
        self.service = ChangeGovernanceService(
            self.repository,
            self.resource_gateway,
            AuditLogger(str(self.audit_path), "hamcp797-synthetic-audit"),
            now=lambda: self.clock[0],
            entity_metadata_gateway=self.resource_gateway.entity_metadata,
            entity_metadata_snapshot_reader=self.snapshot_reader,
        )
        self.runtime = f3_runtime_module.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=self.resource_gateway,
            backup_gateway=None,
            lifecycle_gateway=None,
            provider_identity_reader=window_identity,
            retention_days=90,
        )
        self.runtime.core_runtime = core
        self.service.f3_runtime = self.runtime

    async def stop_after_send(self):
        """The provider accepted the write; the process stops before the result."""

        created = await self.approved_rename(window.PORCH)

        def stop(*_args, **_kwargs):
            self.kill_point()
            raise asyncio.CancelledError("synthetic stop after the send")

        with patch.object(self.runtime.children, "record_dispatch_result", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        self.assertEqual(1, len(self.ws.writes()))
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        return created, declaration

    def parent(self, declaration):
        return self.service.task_repository.get(declaration["public_task_id"])

    def assert_published(self, declaration, *, response):
        task = self.parent(declaration)
        self.assertNotEqual(FALSE_END, task.state.value)
        if task.state not in TERMINAL_TASK_STATES:
            plan = self.service._load(task.plan_id)
            self.assertEqual("verification_required", plan.status.value)
            self.assertEqual("observing", plan.execution_outcome)
        self.assertEqual(1, len(task.provider_attempts))
        self.assertIs(task.provider_attempts[0]["response_received"], response)
        self.assertEqual(
            self.record(declaration).dispatch_intent["committed_at"], task.dispatched_at
        )

    async def settles(self, declaration, expected):
        self.clock[0] += timedelta(minutes=6)
        for _ in range(3):
            await self.sweep()
            self.clock[0] += timedelta(minutes=6)
        self.assertEqual(expected, self.record(declaration).normalized_outcome)
        task = self.parent(declaration)
        self.assertNotEqual(FALSE_END, task.state.value)
        self.assertEqual(1, len(task.provider_attempts))
        self.assertEqual(1, self.record(declaration).dispatch_count)
        return task


async def window_identity():
    return {"slug": "core_ha_mcp", "evidence_hash": "a" * 64}


for _name in dir(_ProductionSweep):
    if _name.startswith("test_"):
        setattr(_ProductionSweep, _name, None)


class DeferredIntentTests(_ProductionSweep):
    async def test_a_live_claim_after_a_stop_at_the_intent(self):
        _created, declaration = await self.stop_after_intent()
        self.reopen()
        await self.sweep(trigger="startup")
        self.assertNotIn(self.parent(declaration).state, TERMINAL_TASK_STATES)
        self.assert_published(declaration, response=False)
        task = await self.settles(declaration, "verification_mismatch")
        self.assertEqual("failed_post_dispatch", task.state.value)
        self.assertEqual([], self.ws.writes())

    async def test_a_live_claim_after_a_stop_at_the_send(self):
        _created, declaration = await self.stop_after_send()
        self.reopen()
        await self.sweep(trigger="startup")
        self.assertNotIn(self.parent(declaration).state, TERMINAL_TASK_STATES)
        self.assert_published(declaration, response=False)
        task = await self.settles(declaration, "succeeded_verified")
        self.assertEqual("succeeded_verified", task.state.value)
        self.assertEqual(1, len(self.ws.writes()))

    async def published_then_killed(self):
        """The attempt is public already; the process dies during the send."""

        created = await self.approved_rename(window.PORCH)

        async def stop(*_args, **_kwargs):
            self.kill_point()
            raise asyncio.CancelledError("synthetic stop during the send")

        send = self.ws.command

        async def command(payload, *args, **kwargs):
            if payload.get("type") == "config/entity_registry/update":
                return await stop()
            return await send(payload, *args, **kwargs)

        with patch.object(self.ws, "command", command):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        return declaration

    async def test_a_quick_restart_during_the_send(self):
        """The start marks an interrupted plan failed; F3 owns this one."""

        declaration = await self.published_then_killed()
        self.reopen()
        await self.sweep(trigger="startup")
        self.assertNotIn(self.parent(declaration).state, TERMINAL_TASK_STATES)
        self.assert_published(declaration, response=False)

    async def test_a_child_with_a_later_retry_time(self):
        _created, declaration = await self.stop_after_intent()
        self.runtime.children.update_runtime(
            declaration["child_id"],
            changes={"next_eligible_at": (self.clock[0] + timedelta(seconds=300)).isoformat()},
        )
        self.reopen()
        await self.sweep(trigger="startup")
        self.assert_published(declaration, response=False)

    async def test_a_pass_that_collides_with_a_running_one(self):
        _created, declaration = await self.stop_after_intent()
        self.runtime._recovery_running = True
        await self.sweep()
        self.runtime._recovery_running = False
        self.assert_published(declaration, response=False)

    async def test_an_exhausted_time_budget(self):
        _created, declaration = await self.stop_after_intent()
        ticks = iter(range(0, 10_000_000, 1000))
        self.runtime._recovery_monotonic = lambda: float(next(ticks))
        await self.sweep()
        self.assert_published(declaration, response=False)

    async def test_an_apply_cancelled_while_the_sweep_is_running(self):
        """The intent arrives after F3 recovery, before the older reconciler."""

        made = []

        async def fan_pass():
            made.append(await self.stop_after_intent())

        await self.sweep(fan=SimpleNamespace(recover_once=fan_pass))
        ((_created, declaration),) = made
        self.assert_published(declaration, response=False)

    async def test_a_send_in_progress_is_not_given_a_false_response(self):
        created = await self.approved_rename(window.PORCH)
        children = self.runtime.children
        send, swept = self.ws.command, []

        async def during_the_send(*args, **kwargs):
            task = self.service.task_repository.get_for_plan(created["plan_id"])
            if not swept and task is not None:
                (declaration,) = children.declarations_for_task(task.task_id)
                record = children.get(declaration["child_id"])
                if record is not None and record.dispatch_intent is not None:
                    swept.append(declaration)
                    await self.sweep()
            return await send(*args, **kwargs)

        with patch.object(self.ws, "command", during_the_send):
            result = await self.apply(created)
        self.assertEqual(1, len(swept))
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assert_published(swept[0], response=True)

    async def test_a_live_claim_after_a_cancelled_apply(self):
        _created, declaration = await self.stop_after_intent()
        await self.sweep()
        self.assert_published(declaration, response=False)
        await self.settles(declaration, "verification_mismatch")
        self.assertEqual([], self.ws.writes())

    async def stop_before_intent(self):
        created = await self.approved_rename(window.PORCH)

        def stop(*_args, **_kwargs):
            self.kill_point()
            raise asyncio.CancelledError("synthetic stop before the intent")

        with patch.object(self.runtime.children, "commit_dispatch_intent", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        return created

    async def assert_never_published(self, created):
        await self.sweep(trigger="startup")
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertEqual([], task.provider_attempts)
        self.assertIsNone(task.dispatched_at)
        self.assertEqual([], self.ws.writes())
        self.assertNotEqual(
            "verification_required", self.service._load(created["plan_id"]).status.value
        )

    async def test_a_killed_apply_without_an_intent_is_not_published(self):
        created = await self.stop_before_intent()
        self.reopen()
        await self.assert_never_published(created)

    async def test_a_cancelled_apply_without_an_intent_is_not_published(self):
        await self.assert_never_published(await self.stop_before_intent())


if __name__ == "__main__":
    unittest.main()
