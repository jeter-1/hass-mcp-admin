"""HAMCP-797 (R814-01, R814-03): every kind of plan the start marks "failed".

After a kill, the next start marks an unfinished plan ``failed`` before F3
recovery has read anything. A first-contract automation plan gets no
``execution_outcome`` then, only a fixed failure text. The older reconciler
ends the task of every ``failed`` plan as ``failed_post_dispatch``, so F3 must
put each of these plans back to "sent, result unknown" while its child is open.
A plan with several steps is checked the same way, also when a later child's
file is lost.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_f3_orphan_child_recovery as orphan
from tests.test_hamcp797_intent_projection import (
    assert_applied_means_done,
    stop_the_pass,
)

from ha_mcp_engineering import application
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.f3_runtime.repository import ExecutionRecordCorrupt
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.governance.task_models import (
    TERMINAL_TASK_STATES,
    ExecutionTaskState,
)

TARGET = "synthetic_first_contract"


class _Killed(orphan.ConfigurationPlanTestCase):
    """Stop an apply, restore the files of that moment and start again."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self._restart_runtime()
        await self.runtime.recover_once("startup")

        async def get(automation_id):
            return await self.gateway.read("automation", automation_id)

        self.gateway.get = get
        self.clock = [self.service.now()]
        self.service.now = lambda: self.clock[0]

    approve = orphan.OrphanChildRecoveryTests.approve
    _restart_runtime = orphan.OrphanChildRecoveryTests._restart_runtime

    async def first_contract(self):
        config = copy.deepcopy(orphan.PROPOSED_AUTOMATION)
        config.pop("id", None)
        return await self.service.create_plan(
            operation="create_automation",
            automation_id=TARGET,
            proposed_config=config,
            title="Synthetic first-contract plan",
            description="Synthetic restart fixture",
        )

    async def killed(self, created, *, after, step=0):
        """Apply and die after the intent or the send of one step."""

        await self.approve(created)
        children, kept = self.runtime.children, self.root.with_name(self.root.name + "-killed")
        self.addCleanup(shutil.rmtree, kept, ignore_errors=True)
        name = "record_dispatch_result" if after == "send" else "commit_dispatch_intent"
        original, calls = getattr(children, name), []

        def stop(*args, **kwargs):
            calls.append(1)
            if len(calls) <= step:
                return original(*args, **kwargs)
            if after == "intent":
                original(*args, **kwargs)
            shutil.copytree(self.root, kept)
            raise SystemExit("synthetic kill")

        with patch.object(children, name, stop), self.assertRaises(SystemExit):
            await self.service.apply(created["plan_id"], created["plan_hash"])
        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(kept, self.root, dirs_exist_ok=True)
        self.repository = ChangePlanRepository(self.root / "plans")
        self.assertEqual(PlanStatus.APPLYING, self.plan(created).status)
        self.start_again()
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertIsNotNone(self.plan(created).failure_information)

    def start_again(self):
        """A new process. The service itself marks the interrupted plans."""

        now = self.service.now
        self.repository = ChangePlanRepository(self.root / "plans")
        self.service = ChangeGovernanceService(
            self.repository,
            self.gateway,
            AuditLogger(str(self.audit_path), "hamcp797-synthetic-audit"),
            now=now,
        )
        self._restart_runtime()

    def plan(self, created):
        return self.repository.read_for_inspection(created["plan_id"])

    def task(self, created):
        return self.service.task_repository.get_for_plan(created["plan_id"])

    def child(self, created, step=0):
        declaration = self.runtime.children.declarations_for_task(
            self.task(created).task_id
        )[step]
        return self.runtime.children.get(declaration["child_id"])

    def writes(self):
        return [call for call in self.gateway.calls if call[0] == "write"]

    async def sweep(self, trigger="periodic"):
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service, restrict=stop_the_pass),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass(trigger, strict=True)
        assert_applied_means_done(self, self.service)

    async def assert_stays_open(self, created, step=0):
        """The start: the claim is still live, so nothing may be decided."""

        marked_at = self.plan(created).updated_at
        self.clock[0] += timedelta(seconds=1)
        await self.sweep("startup")
        self.assertFalse(self.child(created, step).terminal)
        self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.assertEqual(step + 1, len(self.task(created).provider_attempts))
        plan = self.plan(created)
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
        # The start's failure text is no longer true.
        self.assertIsNone(plan.failure_information)
        self.assertGreater(plan.updated_at, marked_at)

    async def settle(self, created, step=0):
        self.clock[0] += timedelta(minutes=6)
        for _ in range(3):
            await self.sweep()
            self.clock[0] += timedelta(minutes=6)
        self.assertTrue(self.child(created, step).terminal)
        self.assertEqual(1, self.child(created, step).dispatch_count)
        return self.task(created).state.value, self.plan(created).status.value


class FirstContractPlanTests(_Killed):
    async def test_a_stop_after_the_send(self):
        created = await self.first_contract()
        await self.killed(created, after="send")
        self.assertEqual(1, self.plan(created).contract_version)
        self.assertEqual(1, len(self.writes()))
        await self.assert_stays_open(created)
        self.assertEqual(("succeeded_verified", "applied"), await self.settle(created))
        self.assertEqual(1, len(self.writes()))

    async def test_a_stop_after_the_intent(self):
        created = await self.first_contract()
        await self.killed(created, after="intent")
        await self.assert_stays_open(created)
        state, plan = await self.settle(created)
        self.assertEqual("verification_mismatch", self.child(created).normalized_outcome)
        self.assertEqual(("failed_post_dispatch", "failed"), (state, plan))
        self.assertEqual([], self.writes())

    async def test_a_second_restart_after_the_restore(self):
        created = await self.first_contract()
        await self.killed(created, after="send")
        await self.assert_stays_open(created)
        self.start_again()
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, self.plan(created).status)
        await self.sweep("startup")
        self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.assertEqual(1, len(self.task(created).provider_attempts))
        self.assertEqual(("succeeded_verified", "applied"), await self.settle(created))
        self.assertEqual(1, len(self.writes()))

    async def test_without_a_stored_intent_it_stays_failed(self):
        created = await self.first_contract()
        await self.killed(created, after="nothing")
        marked = self.plan(created).to_dict()
        await self.runtime.recover_once("startup")
        self.assertEqual(marked, self.plan(created).to_dict())
        self.assertEqual([], self.task(created).provider_attempts)
        await self.sweep("startup")
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertEqual([], self.writes())

    async def test_another_failure_is_not_put_back(self):
        """Only the start's own mark; any other failure text stays as stored.

        HAMCP-911: while the result of the step is open, the plan says so.
        """

        created = await self.first_contract()
        await self.killed(created, after="intent")
        plan = self.plan(created)
        plan.failure_information = {**plan.failure_information, "reason": "synthetic"}
        self.repository.save(plan)
        text = self.plan(created).failure_information
        for status in (PlanStatus.VERIFICATION_REQUIRED, PlanStatus.FAILED):
            await self.runtime.recover_once("startup")
            self.assertEqual(status, self.plan(created).status)
            self.assertEqual(text, self.plan(created).failure_information)
            self.clock[0] += timedelta(minutes=10)
        self.assertEqual("failed_post_dispatch", self.task(created).state.value)
        self.assertEqual([], self.writes())


class SeveralStepsTests(_Killed):
    async def test_a_stop_in_the_second_step(self):
        for after, sent in (("intent", 1), ("send", 2)):
            with self.subTest(after=after):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.create_hvac_plan()
                await self.killed(created, after=after, step=1)
                self.assertEqual(sent, len(self.writes()))
                await self.assert_stays_open(created, step=1)
                state, _plan = await self.settle(created, step=1)
                if after == "intent":
                    # The second change is not there, so the third is not sent.
                    self.assertEqual("manual_review_required", state)
                    self.assertEqual(sent, len(self.writes()))
                    self.assertIsNone(self.child(created, 2))
                    continue
                # Recovery sends an approved, never-sent step, as it did before.
                # The task now stays open, so the third step still follows.
                self.assertEqual("succeeded_verified", state)
                self.assertEqual(
                    [1, 1, 1], [self.child(created, i).dispatch_count for i in range(3)]
                )
                self.assertEqual(3, len(self.writes()))
                self.assertEqual(3, len({call[1:3] for call in self.writes()}))

    async def test_a_lost_later_child_is_a_fault(self):
        created = await self.create_hvac_plan()
        await self.killed(created, after="send", step=0)
        await self.sweep("startup")
        await self.sweep()
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        other = await self.first_contract()
        await self.approve(other)
        task_id = self.task(created).task_id
        later = self.runtime.children.declarations_for_task(task_id)[1]["child_id"]
        path = self.runtime.children._path(later)
        content = path.read_bytes()
        for how in ("missing", "damaged"):
            with self.subTest(how=how):
                path.unlink() if how == "missing" else path.write_bytes(b"not json")
                with self.assertRaises(ExecutionRecordCorrupt):
                    self.runtime.owns_post_intent_reconciliation(task_id)
                self.assertIn("recovery_pass", self.runtime._readiness_faults)
                writes = len(self.writes())
                with self.assertRaises(GovernanceError) as refused:
                    await self.service.apply(other["plan_id"], other["plan_hash"])
                self.assertEqual(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code
                )
                self.assertIsNone(self.plan(other).approval.consumed_at)
                self.assertEqual(writes, len(self.writes()))
                path.write_bytes(content)
                self.runtime._readiness_faults.clear()
        self.assertTrue(self.runtime.owns_post_intent_reconciliation(task_id))


class _LaterSteps(_Killed):
    """A plan of three steps: the first was sent, then the process died."""

    HELPER = ("input_number", "input_number.hvac_target")
    SCRIPT = ("script", "set_hvac_comfort")
    AUTOMATION = ("automation", "apply_hvac_comfort")

    async def cut_off(self):
        created = await self.create_hvac_plan()
        await self.killed(created, after="send")
        self.assertEqual([self.HELPER], self.sent())
        return created

    def sent(self):
        return [call[2:] for call in self.writes()]

    async def sweeps(self):
        for _ in range(6):
            await self.sweep()
            self.clock[0] += timedelta(minutes=6)

    async def recover(self):
        self.clock[0] += timedelta(seconds=1)
        await self.sweep("startup")
        self.clock[0] += timedelta(minutes=6)
        await self.sweeps()

    def edit(self, target):
        """Someone else changes the target after the approval."""

        self.gateway.configs[target]["description"] = "Synthetic other edit"

    def outcomes(self, created):
        return [
            (record.normalized_outcome, record.dispatch_count)
            if (record := self.child(created, step)) is not None
            else None
            for step in range(3)
        ]

    async def each(self, cases):
        for case in cases:
            with self.subTest(case=case):
                await self.asyncTearDown()
                await self.asyncSetUp()
                yield case, await self.cut_off()

    def assert_stopped(self, created, *, verified, sent):
        """The next step was refused before its send, the rest never began."""

        self.assertEqual(
            [("succeeded_verified", 1)] * verified
            + [("preflight_rejected", 0)]
            + [None] * (2 - verified),
            self.outcomes(created),
        )
        self.assertEqual(sent, self.sent())
        self.assertEqual("manual_review_required", self.task(created).state.value)
        self.assertEqual(PlanStatus.VERIFICATION_FAILED, self.plan(created).status)


class LaterStepsAfterARestartTests(_LaterSteps):
    """Recovery sends the later approved steps of a plan that was cut off.

    Each case checks one limit on the steps that were never sent.
    """

    async def test_each_later_step_is_sent_once_and_in_order(self):
        created = await self.cut_off()
        await self.recover()
        self.assertEqual([self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())
        self.assertEqual([("succeeded_verified", 1)] * 3, self.outcomes(created))
        self.assertEqual("succeeded_verified", self.task(created).state.value)
        self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
        # Another restart and more passes send nothing again.
        self.start_again()
        await self.recover()
        self.assertEqual(3, len(self.sent()))

    async def test_a_changed_target_is_refused(self):
        """Someone else changed the next target while nothing was running."""

        created = await self.cut_off()
        self.edit(self.SCRIPT)
        edited = copy.deepcopy(self.gateway.configs[self.SCRIPT])
        await self.recover()
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assertEqual(edited, self.gateway.configs[self.SCRIPT])

    async def test_the_target_is_read_again_right_before_the_send(self):
        """A change after the first new read is still seen by the last one."""

        created = await self.cut_off()
        seen = self.gateway.read_counts.get(self.SCRIPT, 0)
        edited = {
            **self.gateway.configs[self.SCRIPT],
            "description": "Synthetic other edit",
        }
        self.gateway.replace_on_read_count = {(self.SCRIPT, seen + 2): edited}
        await self.recover()
        self.assertGreaterEqual(self.gateway.read_counts[self.SCRIPT], seen + 2)
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assertEqual(edited, self.gateway.configs[self.SCRIPT])

    async def test_the_third_target_changed_during_the_second_step(self):
        created = await self.cut_off()
        original = self.gateway.write

        async def write(action, kind, target, config):
            result = await original(action, kind, target, config)
            if (kind, target) == self.SCRIPT:
                self.edit(self.AUTOMATION)
            return result

        self.gateway.write = write
        await self.recover()
        self.assert_stopped(created, verified=2, sent=[self.HELPER, self.SCRIPT])
        self.assertEqual(
            "Synthetic other edit",
            self.gateway.configs[self.AUTOMATION]["description"],
        )

    async def test_nothing_is_sent_after_the_approval_time(self):
        """At the last second one step still goes out; from the end on, none."""

        async for early, created in self.each((1, 0)):
            plan = self.plan(created)
            self.assertEqual(plan.expires_at, plan.approval.approval_expires_at)
            self.clock[0] = datetime.fromisoformat(plan.expires_at) - timedelta(
                seconds=early
            )
            await self.sweep("startup")
            await self.sweeps()
            self.assert_stopped(
                created,
                verified=1 + early,
                sent=[self.HELPER, self.SCRIPT][: 1 + early],
            )

    async def test_no_later_step_when_the_one_before_is_not_verified(self):
        ended = {
            "different": ("verification_mismatch", "failed_post_dispatch"),
            "gone": ("verification_mismatch", "failed_post_dispatch"),
            "unreadable": ("manual_review_required", "manual_review_required"),
        }
        async for how, created in self.each(ended):
            if how == "different":
                self.gateway.configs[self.HELPER]["max"] = 31
            elif how == "gone":
                del self.gateway.configs[self.HELPER]
            else:
                original = self.gateway.read

                async def read(kind, target):
                    if (kind, target) == self.HELPER:
                        raise RuntimeError("synthetic unreachable")
                    return await original(kind, target)

                self.gateway.read = read
            await self.recover()
            outcome, state = ended[how]
            self.assertEqual([(outcome, 1), None, None], self.outcomes(created))
            self.assertEqual([self.HELPER], self.sent())
            self.assertEqual(state, self.task(created).state.value)

    async def test_a_stop_before_a_failed_step_reached_the_task(self):
        """The step's own record alone must keep the next step from starting."""

        created = await self.cut_off()
        self.gateway.configs[self.HELPER]["max"] = 31
        self.clock[0] += timedelta(minutes=6)
        with patch.object(
            self.runtime, "_project", side_effect=RuntimeError("synthetic stop")
        ):
            for _ in range(3):
                await self.sweep()
                self.clock[0] += timedelta(minutes=6)
        self.assertEqual("verification_mismatch", self.child(created).normalized_outcome)
        self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.start_again()
        await self.recover()
        self.assertEqual(
            [("verification_mismatch", 1), None, None], self.outcomes(created)
        )
        self.assertEqual([self.HELPER], self.sent())
        self.assertEqual("failed_post_dispatch", self.task(created).state.value)

    async def test_a_restart_between_all_passes(self):
        created = await self.cut_off()
        for _ in range(6):
            self.start_again()
            await self.sweep("startup")
            self.clock[0] += timedelta(minutes=6)
            await self.sweep()
            self.clock[0] += timedelta(minutes=6)
        self.assertEqual([self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())
        self.assertEqual([("succeeded_verified", 1)] * 3, self.outcomes(created))

    async def test_the_remaining_steps_cannot_be_cancelled(self):
        """The first step was sent, so a cancel is refused, as without a restart."""

        created = await self.cut_off()
        self.clock[0] += timedelta(seconds=1)
        await self.sweep("startup")
        before = self.task(created).to_dict()
        with self.assertRaises(GovernanceError) as refused:
            await self.service.cancel_execution_task(self.task(created).task_id)
        self.assertEqual(
            ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH, refused.exception.code
        )
        self.assertEqual(before, self.task(created).to_dict())
        self.clock[0] += timedelta(minutes=6)
        await self.sweeps()
        self.assertEqual(3, len(self.sent()))
        self.assertEqual("succeeded_verified", self.task(created).state.value)


class LaterStepThatCannotBeSentTests(_LaterSteps):
    """R814-A1: the add-on was updated, so the next step may never be sent.

    Its plan was approved under another policy version. Each pass refuses the
    step and new governed changes are refused with it, but not without an end.
    """

    def other_policy(self):
        return patch.object(f3_runtime, "POLICY_VERSION", "synthetic-next")

    def ready(self):
        return self.runtime.readiness_state()["execution_ready"]

    async def pass_under_other_policy(self, trigger="periodic"):
        with self.other_policy():
            await self.sweep(trigger)

    async def refused_step(self):
        """Step 1 is verified, step 2 is refused and its fault is up."""

        created = await self.cut_off()
        self.clock[0] += timedelta(minutes=6)
        for trigger in ("startup", "periodic"):
            await self.pass_under_other_policy(trigger)
            self.clock[0] += timedelta(minutes=6)
        self.assertEqual([("succeeded_verified", 1), None, None], self.outcomes(created))
        self.assertEqual([self.fault(created)], list(self.runtime._readiness_faults))
        return created

    def declaration(self, created, step=1):
        return self.runtime.children.declarations_for_task(
            self.task(created).task_id
        )[step]

    def fault(self, created, step=1):
        return "recovery_child:" + self.declaration(created, step)["child_id"]

    async def new_change(self):
        other = await self.first_contract()
        await self.approve(other)
        return other

    async def assert_refused(self, other):
        with self.assertRaises(GovernanceError) as refused:
            await self.service.apply(other["plan_id"], other["plan_hash"])
        self.assertEqual(ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code)
        self.assertIsNone(self.plan(other).approval.consumed_at)

    async def test_it_ends_after_the_approval_time(self):
        created = await self.refused_step()
        expiry = datetime.fromisoformat(self.plan(created).expires_at)
        self.clock[0] = expiry - timedelta(minutes=2)
        other = await self.new_change()
        ended = None
        for minute in range(-2, 17):
            self.clock[0] = expiry + timedelta(minutes=minute)
            await self.pass_under_other_policy()
            if self.child(created, 1) is not None:
                ended = minute
                break
            self.assertFalse(self.ready(), minute)
            self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
            await self.assert_refused(other)
        # Ten minutes after the end, and at most one retry pause of five more.
        self.assertIsNotNone(ended)
        self.assertGreaterEqual(ended, 10)
        self.assertLessEqual(ended, 15)
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assertEqual(
            ["plan_expired"], self.child(created, 1).events[-1]["diagnostic_codes"]
        )
        self.assertTrue(self.ready())
        result = await self.service.apply(other["plan_id"], other["plan_hash"])
        self.assertEqual("applied", result["status"])
        self.start_again()
        await self.pass_under_other_policy("startup")
        self.assertTrue(self.ready())
        self.assertEqual(2, len(self.sent()))

    async def test_the_fault_ends_with_the_task(self):
        """The task's own time limit came first: the step is never revisited."""

        created = await self.refused_step()
        self.clock[0] += timedelta(hours=26)
        with patch.object(
            self.runtime, "_terminate_expired_unclaimed", return_value=False
        ):
            await self.pass_under_other_policy()
            self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
            ended = self.task(created).to_dict()
            self.clock[0] += timedelta(minutes=6)
            await self.pass_under_other_policy()
        self.assertTrue(self.ready())
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertEqual(ended, self.task(created).to_dict())
        self.assertEqual([self.HELPER], self.sent())

    async def test_a_fault_with_work_left_is_kept(self):
        created = await self.refused_step()
        step = self.declaration(created)["child_id"]
        ended = self.runtime._never_sent_step_ended_with_task
        self.assertFalse(ended(step))
        task = replace(self.task(created), state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED)
        with patch.object(self.service.task_repository, "get", return_value=task):
            self.assertTrue(ended(step))
            for terminal, intent in ((False, None), (False, {}), (True, None)):
                record = SimpleNamespace(terminal=terminal, dispatch_intent=intent)
                with (
                    self.subTest(record=record),
                    patch.object(self.runtime.children, "get", return_value=record),
                ):
                    self.assertFalse(ended(step))
            row = SimpleNamespace(task_id=step)
            with patch.object(self.runtime.locks, "records", return_value=(row,)):
                self.assertFalse(ended(step))

    async def test_a_fault_raised_again_in_the_pass_is_kept(self):
        created = await self.refused_step()
        self.clock[0] += timedelta(hours=26)
        key = self.fault(created)
        original = self.runtime._recover_once

        async def again(trigger):
            result = await original(trigger)
            self.runtime._readiness_fault(key)
            return result

        with patch.object(self.runtime, "_terminate_expired_unclaimed", return_value=False):
            with patch.object(self.runtime, "_recover_once", again):
                for _ in range(2):
                    await self.pass_under_other_policy()
                    self.clock[0] += timedelta(minutes=6)
            self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
            self.assertIn(key, self.runtime._readiness_faults)
            await self.pass_under_other_policy()
        self.assertTrue(self.ready())

    async def test_only_a_proven_next_step_is_ended(self):
        created = await self.refused_step()
        now = datetime.fromisoformat(self.plan(created).expires_at) + timedelta(
            seconds=f3_runtime.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS
        )
        end = self.runtime._terminate_expired_unclaimed
        step, last = self.declaration(created), self.declaration(created, 2)
        self.assertFalse(end(step, now=now - timedelta(seconds=1)))
        # The step before the last one was never claimed.
        self.assertFalse(end(last, now=now))
        with patch.object(self.runtime, "_cancel_recorded", return_value=True):
            self.assertFalse(end(step, now=now))
        task = self.task(created)
        for state in TERMINAL_TASK_STATES:
            with patch.object(
                self.service, "_load_task", return_value=replace(task, state=state)
            ):
                self.assertFalse(end(step, now=now), state)
        self.assertEqual([("succeeded_verified", 1), None, None], self.outcomes(created))
        self.assertTrue(end(step, now=now))
        self.assert_stopped(created, verified=1, sent=[self.HELPER])

    async def test_a_step_before_it_that_is_open_keeps_it(self):
        created = await self.cut_off()
        now = datetime.fromisoformat(self.plan(created).expires_at) + timedelta(hours=1)
        self.assertFalse(self.child(created).terminal)
        self.assertFalse(
            self.runtime._terminate_expired_unclaimed(
                self.declaration(created), now=now
            )
        )
        self.assertIsNone(self.child(created, 1))

    async def test_a_first_step_ends_only_before_its_task_went_on(self):
        """The rule for a first step is unchanged."""

        created = await self.refused_step()
        now = datetime.fromisoformat(self.plan(created).expires_at) + timedelta(hours=1)
        self.assertEqual("observing", self.task(created).state.value)
        children = self.runtime.children
        with (
            patch.object(children, "get", return_value=None),
            patch.object(
                children, "materialize_expired_pre_dispatch", return_value=None
            ) as write,
        ):
            self.assertFalse(
                self.runtime._terminate_expired_unclaimed(
                    self.declaration(created, 0), now=now
                )
            )
        write.assert_not_called()

    async def test_a_claimed_step_without_an_intent_ends_too(self):
        """The process died after step 2 was claimed, before its intent."""

        created = await self.create_hvac_plan()
        await self.killed(created, after="nothing", step=1)
        self.assertFalse(self.child(created, 1).terminal)
        self.assertIsNone(self.child(created, 1).dispatch_intent)
        expiry = datetime.fromisoformat(self.plan(created).expires_at)
        self.clock[0] = expiry - timedelta(minutes=2)
        await self.pass_under_other_policy("startup")
        self.assertFalse(self.ready())
        self.clock[0] = expiry + timedelta(minutes=9)
        await self.pass_under_other_policy()
        self.assertFalse(self.child(created, 1).terminal)
        self.clock[0] = expiry + timedelta(minutes=15)
        await self.pass_under_other_policy()
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assertTrue(self.ready())


class SeveralStepsUndoTests(_LaterSteps):
    """An undo plan of several steps is finished after a restart in the same way.

    The undo of the synthetic plan restores the automation, then the script.
    """

    async def cut_off_undo(self):
        created = await self.create_hvac_plan()
        self.before = copy.deepcopy(self.gateway.configs)
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
        self.applied = copy.deepcopy(self.gateway.configs)
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"]
        )
        # The created helper stays; the undo plan says so and restores two.
        self.assertEqual(
            ["create_target_helper"],
            [item["operation_id"] for item in undo["operations_excluded"]],
        )
        self.gateway.calls.clear()
        undo = {"plan_id": undo["rollback_plan_id"], "plan_hash": undo["plan_hash"]}
        await self.killed(undo, after="send")
        self.assertEqual([self.AUTOMATION], self.sent())
        return undo

    def records(self, undo):
        return [self.child(undo, step) for step in range(2)]

    async def test_the_remaining_undo_step_is_sent_once(self):
        undo = await self.cut_off_undo()
        await self.recover()
        self.assertEqual([self.AUTOMATION, self.SCRIPT], self.sent())
        self.assertEqual(
            [("succeeded_verified", 1)] * 2,
            [(item.normalized_outcome, item.dispatch_count) for item in self.records(undo)],
        )
        self.assertEqual("succeeded_verified", self.task(undo).state.value)
        for target in (self.SCRIPT, self.AUTOMATION):
            self.assertEqual(self.before[target], self.gateway.configs[target])
        self.assertEqual(self.applied[self.HELPER], self.gateway.configs[self.HELPER])
        self.start_again()
        await self.recover()
        self.assertEqual(2, len(self.sent()))

    async def test_a_changed_target_is_not_restored(self):
        undo = await self.cut_off_undo()
        self.edit(self.SCRIPT)
        edited = copy.deepcopy(self.gateway.configs[self.SCRIPT])
        await self.recover()
        self.assertEqual([self.AUTOMATION], self.sent())
        self.assertEqual(edited, self.gateway.configs[self.SCRIPT])
        self.assertEqual(0, self.child(undo, 1).dispatch_count)
        self.assertEqual("manual_review_required", self.task(undo).state.value)

    async def test_nothing_is_restored_after_the_approval_time(self):
        undo = await self.cut_off_undo()
        self.clock[0] = datetime.fromisoformat(self.plan(undo).expires_at)
        await self.sweep("startup")
        await self.sweeps()
        self.assertEqual([self.AUTOMATION], self.sent())
        self.assertEqual("manual_review_required", self.task(undo).state.value)


if __name__ == "__main__":
    unittest.main()
