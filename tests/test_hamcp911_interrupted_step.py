"""HAMCP-911, HAMCP-912: a stop in the middle of a change with several steps.

The next start marks an interrupted plan as failed. The recovery then sent the
steps that were left while the stored plan still said "failed". Now the plan
says "applying" again right before a step goes out, and a plan that failed for
any other reason sends nothing. A step must not wait for a lock that its own
plan's last step left behind either. An apply whose approval ends before the
send names that reason to its caller.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests import test_beta37_exact_helper_state as helper_state
from tests import test_hamcp797_later_step_expiry as expiry
from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp797_timed_hold_each_operation as timed
from tests.test_hamcp883_corrected_plan import OTHER, REALLY_FAILED, result_of

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.governance.models import PlanStatus, StepExecutionStatus
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

SECOND = timedelta(seconds=1)
MAY_SEND = {PlanStatus.APPLYING, PlanStatus.VERIFICATION_REQUIRED}
# What a plan says that has no other reason of its own.
ALREADY_FAILED = {
    "error_code": "configuration_apply_failed",
    "reason": (
        "The plan was already stored as failed. Its sent steps are still "
        "checked, and no further step is sent."
    ),
}


def kept_folder(case):
    """Where the files of the moment of the stop wait for the next start."""

    folder = Path(tempfile.mkdtemp())
    case.addCleanup(shutil.rmtree, folder, ignore_errors=True)
    return folder / "kept"


class _Interrupted(restored._LaterSteps):
    """Each send also notes what the stored plan says at that moment."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.said, self.created = [], None
        write = self.gateway.write

        async def noted(*args, **kwargs):
            self.said.append(self.plan(self.created).status)
            return await write(*args, **kwargs)

        self.gateway.write = noted

    async def fresh(self):
        await self.asyncTearDown()
        await self.asyncSetUp()

    async def stopped_before(self, step, kind="create_hvac_plan"):
        """The approval is used and the step is claimed, but not allowed yet."""

        self.created = await getattr(self, kind)()
        await self.killed(self.created, after="nothing", step=step)
        self.assertEqual(step, len(self.sent()))
        return self.created

    async def passes(self, order, first=600 * SECOND, gap=600 * SECOND, count=8):
        """A start and seven passes, F3 or the older reconciler first."""

        for number in range(count):
            self.clock[0] += gap if number else first
            trigger = "periodic" if number else "startup"
            for name in order:
                if name == "recovery":
                    await self.runtime.recover_once(trigger)
                else:
                    await self.service.reconcile_execution_tasks(trigger=trigger)

    def assert_never_sent_as_failed(self):
        self.assertLessEqual(set(self.said), MAY_SEND)

    def assert_nothing_left(self):
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    def assert_complete(self, created, steps=3):
        self.assertEqual(steps, len(self.sent()))
        self.assertEqual(steps, len(set(self.sent())))
        self.assert_never_sent_as_failed()
        self.assertEqual("succeeded_verified", self.task(created).state.value)
        self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
        self.assertIsNone(self.plan(created).failure_information)
        self.assert_nothing_left()


ORDERS = (("recovery", "reconciler"), ("reconciler", "recovery"))


class StoppedBeforeAStepTests(_Interrupted):
    async def uninterrupted(self, kind):
        self.created = await getattr(self, kind)()
        await self.approve(self.created)
        await self.service.apply(self.created["plan_id"], self.created["plan_hash"])
        result = result_of(self.plan(self.created).to_dict())
        await self.fresh()
        return result

    async def every_stop(self, kind, steps):
        expected = await self.uninterrupted(kind)
        for step in range(steps):
            for order in ORDERS:
                for first in (SECOND, 600 * SECOND):
                    with self.subTest(step=step, order=order, first=first):
                        await self.fresh()
                        created = await self.stopped_before(step, kind)
                        await self.passes(order, first)
                        self.assert_complete(created, steps)
                        self.assertEqual(
                            expected, result_of(self.plan(created).to_dict())
                        )

    async def test_each_step_goes_out_once(self):
        await self.every_stop("create_hvac_plan", 3)

    async def test_the_one_step_of_a_first_contract_plan(self):
        await self.every_stop("first_contract", 1)

    async def test_another_stop_after_the_plan_was_opened_again(self):
        """The next start marks it failed once more, and the step still goes."""

        for step in (0, 1):
            with self.subTest(step=step):
                await self.fresh()
                created = await self.stopped_before(step)
                self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
                self.clock[0] += 600 * SECOND
                with patch.object(
                    self.runtime.children,
                    "commit_dispatch_intent",
                    side_effect=SystemExit("synthetic kill"),
                ):
                    with self.assertRaises(SystemExit):
                        await self.runtime.recover_once("startup")
                self.assertIn(self.plan(created).status, MAY_SEND)
                self.start_again()
                if step == 0:
                    self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
                await self.passes(ORDERS[0])
                self.assert_complete(created)

    async def test_another_stop_after_the_next_step_was_verified(self):
        """Both stops are right before a step; steps went out in between."""

        for step, again in ((0, 1), (0, 2), (1, 2)):
            for order in ORDERS:
                with self.subTest(step=step, again=again, order=order):
                    await self.fresh()
                    created = await self.stopped_before(step)
                    commit, kept = (
                        self.runtime.children.commit_dispatch_intent, kept_folder(self)
                    )

                    def stop(*args, **kwargs):
                        if len(self.sent()) < again:
                            return commit(*args, **kwargs)
                        shutil.copytree(self.root, kept)
                        raise SystemExit("synthetic kill")

                    with patch.object(
                        self.runtime.children, "commit_dispatch_intent", stop
                    ), self.assertRaises(SystemExit):
                        await self.passes(order)
                    shutil.rmtree(self.root)
                    shutil.copytree(kept, self.root)
                    self.start_again()
                    self.assertEqual(again, len(self.sent()))
                    self.assertEqual(
                        "succeeded_verified",
                        self.child(created, again - 1).normalized_outcome,
                    )
                    await self.passes(order)
                    self.assert_complete(created)

    async def test_another_stop_right_after_a_step_was_verified(self):
        """The plan still says "applying": the start marks it failed again.

        Its verified step says that nothing failed, and the rest goes out. The
        F3 recovery goes first, as in the application: the older reconciler
        would end the task of a plan that says "failed".
        """

        created = await self.stopped_before(0)
        self.clock[0] += 600 * SECOND
        await self.runtime.recover_once("startup")
        self.assertEqual(1, len(self.sent()))
        self.assertEqual(PlanStatus.APPLYING, self.plan(created).status)
        self.start_again()
        plan = self.plan(created)
        self.assertEqual(PlanStatus.FAILED, plan.status)
        self.assertEqual("not_applied", plan.execution_outcome)
        self.assertEqual(
            StepExecutionStatus.APPLIED_VERIFIED, plan.operations[0].execution_status
        )
        await self.passes(ORDERS[0])
        self.assert_complete(created)

    async def test_another_apply_does_not_send_it_twice(self):
        created = await self.stopped_before(1)
        for number in range(3):
            self.clock[0] += 600 * SECOND
            await self.runtime.recover_once("periodic" if number else "startup")
            try:
                await self.service.apply(created["plan_id"], created["plan_hash"])
            except GovernanceError:
                pass
        await self.passes(ORDERS[0])
        self.assert_complete(created)


class OpenedAgainTests(_Interrupted):
    """What the plan says when the runtime opens it right before a step.

    The intent refuses a wrong step too, so each condition is asked by itself.
    """

    async def opened(self, change=None):
        created = await self.stopped_before(0)
        plan = self.plan(created)
        self.assertEqual(PlanStatus.FAILED, plan.status)
        if change is not None:
            change(plan)
            self.repository.save(plan)
        before = self.plan(created).to_dict()
        self.runtime._reopen_interrupted_plan(created["plan_id"])
        return before, self.plan(created)

    async def test_it_says_that_it_is_being_applied(self):
        before, plan = await self.opened()
        self.assertNotEqual("dispatching", before["execution_outcome"])
        self.assertEqual(PlanStatus.APPLYING, plan.status)
        self.assertEqual("dispatching", plan.execution_outcome)
        self.assertIsNone(plan.failure_information)

    async def test_a_plan_with_another_status_stays(self):
        for status in (
            PlanStatus.REJECTED,
            PlanStatus.EXPIRED,
            PlanStatus.VERIFICATION_FAILED,
            PlanStatus.VERIFICATION_REQUIRED,
        ):
            with self.subTest(status=status):
                await self.fresh()
                before, plan = await self.opened(
                    lambda plan: setattr(plan, "status", status)
                )
                self.assertEqual(status, plan.status)
                self.assertEqual(before, plan.to_dict())

    async def test_a_plan_whose_approval_ended_stays(self):
        def end(plan):
            self.clock[0] = datetime.fromisoformat(plan.approval.approval_expires_at)

        before, plan = await self.opened(end)
        self.assertEqual(PlanStatus.FAILED, plan.status)
        self.assertEqual(before, plan.to_dict())


class NotSentTests(_Interrupted):
    """A step is left, but nothing may go out any more."""

    async def test_the_approval_ended_in_between(self):
        for step in (0, 1, 2):
            for order in ORDERS:
                with self.subTest(step=step, order=order):
                    await self.fresh()
                    created = await self.stopped_before(step)
                    self.clock[0] = datetime.fromisoformat(
                        self.plan(created).approval.approval_expires_at
                    )
                    await self.passes(order, 0 * SECOND)
                    self.assertEqual(step, len(self.sent()))
                    self.assertNotIn(
                        self.plan(created).status, MAY_SEND | {PlanStatus.APPLIED}
                    )
                    self.assert_nothing_left()

    async def refused(self, created, change, order, sent, **how):
        """Nothing more goes out, and the change ends without a leftover.

        A step that was sent is still checked. Its plan keeps its reason, or
        gets one if it has none but the text of the start.
        """

        plan = self.plan(created)
        start = dict(plan.failure_information)
        change(plan)
        self.repository.save(plan)
        before = self.plan(created)
        text = before.failure_information
        if sent and text in (None, start):
            text = how.get("text", ALREADY_FAILED)
        steps = [each.failure_information for each in before.operations]

        def assert_refused():
            plan = self.plan(created)
            self.assertEqual(sent, len(self.sent()))
            self.assertEqual(text, plan.failure_information)
            self.assertEqual(
                steps, [each.failure_information for each in plan.operations]
            )
            return plan

        gap = how.get("gap", 600 * SECOND)
        await self.passes(order, gap=gap, count=8 if how.get("held") else 4)
        plan = assert_refused()
        if sent and not how.get("held"):
            self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
            self.assertEqual("observing", plan.execution_outcome)
        elif not sent:
            self.assertEqual(before.to_dict(), plan.to_dict())
        for _ in range(how.get("starts", 0)):
            self.start_again()
            assert_refused()
            await self.passes(order, SECOND, 60 * SECOND, 4)
            assert_refused()
        # Also when the approval is over, and then the time of the task.
        for hours in how.get("later", (3, 28)):
            self.clock[0] += timedelta(hours=hours)
            await self.passes(order, count=3)
        plan, task = assert_refused(), self.task(created)
        if sent and "later" in how and order[0] == "reconciler":
            # The older reconciler ends the task alone, for any change.
            self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
            self.assertEqual("manual_review_required", task.state.value)
        elif sent:
            self.assertEqual(PlanStatus.VERIFICATION_FAILED, plan.status)
            self.assertEqual("manual_review_required", plan.execution_outcome)
            self.assertEqual("manual_review_required", task.state.value)
        else:
            self.assertEqual(PlanStatus.FAILED, plan.status)
            self.assertIn(task.state, TERMINAL_TASK_STATES)
            self.assertNotEqual("succeeded_verified", task.state.value)
        # Each step that went out is in the task, once.
        named = [each["child_execution_id"] for each in task.provider_attempts]
        self.assertEqual(sent, len(set(named)))
        self.assertEqual(sent, len(named))
        if not how.get("held"):
            self.assert_nothing_left()

    async def failed_for_another_reason(self, step):
        cases = [(name, 600 * SECOND) for name in REALLY_FAILED]
        cases += [(name, 60 * SECOND) for name in ("another text", "no text")]
        for name, gap in cases:
            for order in ORDERS:
                with self.subTest(name=name, order=order, gap=gap):
                    await self.fresh()
                    created = await self.stopped_before(step)
                    await self.refused(
                        created, REALLY_FAILED[name], order, step, gap=gap
                    )

    async def test_failed_for_another_reason_before_the_first_step(self):
        await self.failed_for_another_reason(0)

    async def test_failed_for_another_reason_before_the_second_step(self):
        await self.failed_for_another_reason(1)

    async def test_failed_for_another_reason_before_the_third_step(self):
        await self.failed_for_another_reason(2)

    async def after_a_send(self, step, kind="create_hvac_plan"):
        """The step went out, and the task does not name it yet."""

        created = self.created = await getattr(self, kind)()
        await self.killed(created, after="send", step=step)
        self.assertEqual((), tuple(self.task(created).provider_attempts))
        self.assertEqual(step + 1, len(self.sent()))
        return created

    async def failed_after_the_send(self, step):
        for name, change in REALLY_FAILED.items():
            for order in ORDERS:
                with self.subTest(name=name, order=order):
                    await self.fresh()
                    created = await self.after_a_send(step)
                    await self.refused(created, change, order, step + 1)

    async def test_failed_after_the_send_of_the_first_step(self):
        await self.failed_after_the_send(0)

    async def test_failed_after_the_send_of_the_second_step(self):
        await self.failed_after_the_send(1)

    async def test_what_the_plan_says_once_the_send_is_public(self):
        """Asked of the one step that makes a sent step public."""

        created = await self.after_a_send(0)
        task_id, stored = self.task(created).task_id, self.plan(created)
        start = dict(stored.failure_information)

        def applying(change):
            def edit(plan):
                plan.status, plan.failure_information = PlanStatus.APPLYING, None
                change(plan)

            return edit

        cases = {"only the start": (lambda plan: None, None)}
        for name, change in REALLY_FAILED.items():
            plan = deepcopy(stored)
            change(plan)
            text = plan.failure_information
            cases[name] = (change, ALREADY_FAILED if text in (None, start) else text)
        # Such a plan was not stored as failed.
        for name in ("no text", "a failed step"):
            cases[f"applying, {name}"] = (applying(REALLY_FAILED[name]), None)
        for name, (change, text) in cases.items():
            with self.subTest(name=name):
                plan = deepcopy(stored)
                change(plan)
                self.repository.save(plan)
                self.assertTrue(
                    self.runtime._publish_task_intents(task_id, skip_locked=False)
                )
                plan = self.plan(created)
                self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
                self.assertEqual("observing", plan.execution_outcome)
                self.assertEqual(text, plan.failure_information)

    async def test_which_plans_are_changed_once_the_send_is_public(self):
        """A plan that says anything else, "expired" for one, keeps it."""

        created = await self.after_a_send(0)
        task_id, stored = self.task(created).task_id, self.plan(created)
        for status in PlanStatus:
            with self.subTest(status=status):
                plan = deepcopy(stored)
                plan.status = status
                self.repository.save(plan)
                before = self.plan(created).to_dict()
                self.runtime._publish_task_intents(task_id, skip_locked=False)
                changed = self.plan(created).to_dict() != before
                self.assertEqual(
                    status in {PlanStatus.APPLYING, PlanStatus.FAILED}, changed
                )

    async def test_another_start_in_the_middle(self):
        for name in ("another text", "no text", "a step with a text"):
            for step in (0, 1):
                for order in ORDERS:
                    with self.subTest(name=name, step=step, order=order):
                        await self.fresh()
                        created = await self.after_a_send(step)
                        await self.refused(
                            created, REALLY_FAILED[name], order, step + 1, starts=2
                        )

    async def test_a_long_stop_over_the_approval_and_the_task(self):
        for step in (0, 1):
            for order in ORDERS:
                with self.subTest(step=step, order=order):
                    await self.fresh()
                    created = await self.after_a_send(step)
                    await self.refused(
                        created, REALLY_FAILED["another text"], order, step + 1,
                        later=(28,),
                    )

    async def test_a_result_that_can_never_be_read(self):
        """Its locks stay as a hold, and other changes are not stopped."""

        async def unreadable(*_args, **_kwargs):
            raise RuntimeError("synthetic unreachable")

        for name in ("another text", "no text"):
            for step in (0, 1):
                for order in ORDERS:
                    with self.subTest(name=name, step=step, order=order):
                        await self.fresh()
                        created = await self.after_a_send(step)
                        self.gateway.read = unreadable
                        await self.refused(
                            created, REALLY_FAILED[name], order, step + 1,
                            gap=300 * SECOND, held=True,
                        )
                        rows = self.runtime.locks.records()
                        self.assertTrue(rows)
                        self.assertTrue(all(each.conflict_hold for each in rows))
                        self.assertEqual({}, self.runtime._readiness_faults)
                        self.assertTrue(
                            self.runtime.readiness_state()["execution_ready"]
                        )

    async def test_only_a_step_says_that_it_failed(self):
        """2.20.0 took the text off such a plan and left the one of the step."""

        def change(number):
            def edit(plan):
                self.runtime_view(plan)
                plan.operations[number].failure_information = dict(OTHER)

            return edit

        for number in (0, 2):
            for step in (1, 2):
                for order in ORDERS:
                    with self.subTest(number=number, step=step, order=order):
                        await self.fresh()
                        created = await self.stopped_before(step)
                        await self.refused(
                            created, change(number), order, step, text=None
                        )

    @staticmethod
    def runtime_view(plan):
        """The plan as a recovery pass stores it after a step was sent."""

        plan.status = PlanStatus.VERIFICATION_REQUIRED
        plan.execution_outcome = "observing"
        plan.failure_information = None

    async def test_the_last_step_was_already_sent(self):
        """Nothing was left to send: the result counts, and the text stays."""

        cases = [("create_hvac_plan", 2, name) for name in REALLY_FAILED]
        cases += [("first_contract", 0, name) for name in ("another text", "no text")]
        for kind, step, name in cases:
            for order in ORDERS:
                with self.subTest(kind=kind, name=name, order=order):
                    await self.fresh()
                    created = await self.after_a_send(step, kind)
                    plan = self.plan(created)
                    start = dict(plan.failure_information)
                    REALLY_FAILED[name](plan)
                    self.repository.save(plan)
                    text = plan.failure_information
                    await self.passes(order)
                    self.assertEqual(step + 1, len(self.sent()))
                    plan = self.plan(created)
                    self.assertEqual(PlanStatus.APPLIED, plan.status)
                    self.assertEqual(
                        ALREADY_FAILED if text in (None, start) else text,
                        plan.failure_information,
                    )
                    self.assertEqual(
                        "succeeded_verified", self.task(created).state.value
                    )
                    self.assert_nothing_left()

    async def test_the_first_contract_has_a_text_of_its_own(self):
        for name in ("another text", "no text"):
            for order in ORDERS:
                with self.subTest(name=name, order=order):
                    await self.fresh()
                    created = await self.stopped_before(0, "first_contract")
                    await self.refused(created, REALLY_FAILED[name], order, 0)

    async def at_the_last_moment(self, step, change):
        """The stored plan is read once more in the same step as the intent."""

        await self.fresh()
        created = await self.stopped_before(step)
        start = dict(self.plan(created).failure_information)
        self.clock[0] += 600 * SECOND
        commit, seen = self.runtime.children.commit_dispatch_intent, []

        def then_change(*args, **kwargs):
            plan = self.plan(created)
            self.assertIn(plan.status, MAY_SEND)
            seen.append(change(plan, start))
            self.service.repository.save(plan)
            return commit(*args, **kwargs)

        with patch.object(self.runtime.children, "commit_dispatch_intent", then_change):
            await self.runtime.recover_once("startup")
        self.assertTrue(seen)
        return len(self.sent()) - step

    async def test_a_plan_that_fails_at_the_last_moment(self):
        changes = {
            "failed": lambda plan, _start: setattr(plan, "status", PlanStatus.FAILED),
            "a text": lambda plan, _start: REALLY_FAILED["another text"](plan),
            "a step with a text": (
                lambda plan, _start: REALLY_FAILED["a step with a text"](plan)
            ),
            "the text of the start and more": lambda plan, start: setattr(
                plan, "failure_information", {**start, "detail": "x"}
            ),
        }
        for name, change in changes.items():
            for step in (0, 1, 2):
                with self.subTest(name=name, step=step):
                    self.assertEqual(0, await self.at_the_last_moment(step, change))

    async def test_the_text_of_the_start_alone_does_not_stop_a_step(self):
        """2.20.0 left it on a plan that goes on."""

        for step in (0, 1, 2):
            with self.subTest(step=step):
                self.assertEqual(
                    1,
                    await self.at_the_last_moment(
                        step,
                        lambda plan, start: setattr(plan, "failure_information", start),
                    ),
                )


class PartDoneTests(_Interrupted):
    """After a stop the change ends part way: the records say how far it got."""

    IDS = ("create_target_helper", "update_comfort_script", "update_comfort_automation")

    async def steps(self, sent):
        """One pass every 30 seconds until so many steps went out."""

        started = self.clock[0]
        for number in range(12):
            await self.sweep("periodic" if number else "startup")
            if len(self.sent()) == sent:
                return (self.clock[0] - started).total_seconds()
            self.clock[0] += 30 * SECOND
        self.fail("the steps did not go out")

    async def assert_part_done(self, done, sent=None):
        for _ in range(4):
            self.clock[0] += 30 * SECOND
            await self.sweep()
        self.assertEqual(done if sent is None else sent, len(self.sent()))
        said = ["applied_verified"] * done + ["failed", "pending"]
        plan, task = self.plan(self.created), self.task(self.created)
        self.assertEqual(said[:3], [each.execution_status for each in plan.operations])
        self.assertEqual("verification_failed", plan.status.value)
        self.assertEqual("manual_review_required", plan.execution_outcome)
        self.assertIsNone(plan.failure_information)
        self.assertEqual("manual_review_required", task.state.value)
        shown = self.service.get_plan(self.created["plan_id"])
        self.assertTrue(shown["dispatch_may_have_occurred"])
        for summary in (
            task.verification_summary,
            shown["execution_task"]["verification_summary"],
        ):
            self.assertEqual(
                list(self.IDS[:done]), summary["completed_operation_ids"]
            )
            outcomes = [each["normalized_outcome"] for each in summary["children"]]
            self.assertEqual(["succeeded_verified"] * done, outcomes[:done])
            self.assertNotIn("succeeded_verified", outcomes[done:])
        for text in (str(plan.to_dict()), str(task.to_dict()), str(shown)):
            self.assertNotIn("not_applied", text)
            self.assertNotIn("not resumed", text)
        self.assert_nothing_left()

    async def test_the_approval_ends_or_a_step_is_refused(self):
        for done in (1, 2):
            for late in (False, True):
                for refused in (False, True):
                    with self.subTest(done=done, late=late, refused=refused):
                        await self.fresh()
                        # Late: these steps were done before the stop.
                        await self.stopped_before(done if late else 0)
                        if not late:
                            await self.steps(done)
                        if refused:
                            self.edit(self.SCRIPT if done == 1 else self.AUTOMATION)
                        else:
                            end = self.plan(self.created).approval.approval_expires_at
                            self.clock[0] = datetime.fromisoformat(end)
                        await self.assert_part_done(done)

    async def test_the_middle_step_fails(self):
        for sent in (1, 2):
            with self.subTest(sent=sent):
                await self.fresh()
                await self.stopped_before(0)
                write = self.gateway.write

                async def failing(area, key, name, config):
                    if (key, name) != self.SCRIPT:
                        return await write(area, key, name, config)
                    if sent == 1:
                        raise RuntimeError("synthetic")
                    answer = await write(area, key, name, config)
                    self.edit(self.SCRIPT)
                    return answer

                self.gateway.write = failing
                await self.steps(sent)
                await self.assert_part_done(1, sent)

    async def test_how_long_the_rest_takes(self):
        """The old locks have to run out first, then one step goes in each pass."""

        for step, seconds in ((0, 270), (1, 240), (2, 210)):
            with self.subTest(step=step):
                await self.fresh()
                await self.stopped_before(step)
                self.assertEqual(seconds, await self.steps(3))
                self.assert_complete(self.created)


class LeftoverLockTests(_Interrupted):
    """The process dies after a step was verified, before it gave up its locks."""

    async def killed_at_the_release(self, step):
        created = self.created = await self.create_hvac_plan()
        await self.approve(created)
        store, kept = type(self.runtime.locks), kept_folder(self)
        release, calls = store.release, []

        def stop(*args, **kwargs):
            calls.append(1)
            if len(calls) <= step:
                return release(*args, **kwargs)
            shutil.copytree(self.root, kept)
            raise SystemExit("synthetic kill")

        with patch.object(store, "release", stop), self.assertRaises(SystemExit):
            await self.service.apply(created["plan_id"], created["plan_hash"])
        shutil.rmtree(self.root)
        shutil.copytree(kept, self.root)
        self.start_again()
        self.assertEqual("succeeded_verified", self.child(created, step).normalized_outcome)
        self.assertTrue(self.runtime.locks.records())
        return created

    async def test_the_next_step_still_goes_out(self):
        for step in (0, 1, 2):
            for order in ORDERS:
                with self.subTest(step=step, order=order):
                    await self.fresh()
                    created = await self.killed_at_the_release(step)
                    self.assertEqual(step + 1, len(self.sent()))
                    await self.passes(order)
                    self.assert_complete(created)

    async def test_a_held_or_foreign_lock_stays(self):
        """Not exactly the rows of that step: nothing is released for it."""

        def held(record):
            object.__setattr__(record, "conflict_hold", True)

        def newer(record):
            object.__setattr__(record, "generation", record.generation + 1)

        for change in (held, newer):
            with self.subTest(change=change.__name__):
                await self.fresh()
                created = await self.killed_at_the_release(0)
                records = self.runtime.locks.records

                def changed():
                    found = records()
                    for record in found:
                        change(record)
                    return found

                task = self.task(created)
                _, second, _ = self.runtime.children.declarations_for_task(task.task_id)
                before = len(records())
                with patch.object(self.runtime.locks, "records", changed):
                    self.runtime._release_earlier_verified_steps(
                        self.plan(created), task, second
                    )
                self.assertEqual(before, len(records()))

    async def test_only_an_earlier_verified_step_gives_up_its_locks(self):
        created = await self.killed_at_the_release(0)
        task = self.task(created)
        first, second, _ = self.runtime.children.declarations_for_task(task.task_id)
        before = len(self.runtime.locks.records())
        get = self.runtime.children.get

        def unproven(child_id):
            record = get(child_id)
            if record is not None:
                record.normalized_outcome = "manual_review_required"
            return record

        self.runtime._release_earlier_verified_steps(self.plan(created), task, first)
        with patch.object(self.runtime.children, "get", unproven):
            self.runtime._release_earlier_verified_steps(
                self.plan(created), task, second
            )
        self.assertEqual(before, len(self.runtime.locks.records()))
        self.runtime._release_earlier_verified_steps(self.plan(created), task, second)
        self.assertEqual((), tuple(self.runtime.locks.records()))

    def look(self, plan, task, declaration):
        try:
            self.runtime._release_earlier_verified_steps(plan, task, declaration)
        except Exception as exc:
            self.fail(f"The look only gives up: {exc!r}")

    async def rows_after(self, stopped, asked, **patches):
        """Lock rows before and after the look, and the records it read."""

        created = await self.killed_at_the_release(stopped)
        task, read = self.task(created), []
        declarations = self.runtime.children.declarations_for_task(task.task_id)
        get, before = self.runtime.children.get, self.runtime.locks.records()

        def noted(child_id):
            read.append(child_id)
            return patches["get"](child_id) if "get" in patches else get(child_id)

        markers = runtime_module.inverse_eligibility.markers
        if patches.get("undo"):
            markers = lambda _operation: ("synthetic",)  # noqa: E731
        with patch.object(self.runtime.children, "get", noted), patch.object(
            runtime_module.inverse_eligibility, "markers", markers
        ):
            self.look(self.plan(created), task, declarations[asked])
        names = [declarations.index(each) for each in declarations
                 if each["child_id"] in read]
        return tuple(before), tuple(self.runtime.locks.records()), names

    async def test_only_an_earlier_step_that_holds_a_lock_is_read(self):
        before, after, read = await self.rows_after(1, 2)
        self.assertTrue(before)
        self.assertEqual((), after)
        self.assertEqual([1], read)

    async def test_the_step_itself_keeps_its_locks(self):
        before, after, read = await self.rows_after(1, 1)
        self.assertTrue(before)
        self.assertEqual(before, after)
        self.assertEqual([], read)

    async def test_the_first_step_does_not_look_at_the_locks(self):
        created = await self.killed_at_the_release(0)
        task = self.task(created)
        first = self.runtime.children.declarations_for_task(task.task_id)[0]
        with patch.object(self.runtime.locks, "records") as records:
            self.look(self.plan(created), task, first)
        records.assert_not_called()

    async def test_a_missing_record_leaves_the_locks(self):
        before, after, read = await self.rows_after(0, 1, get=lambda _child_id: None)
        self.assertEqual([0], read)
        self.assertEqual(before, after)

    async def test_an_undo_leaves_the_locks(self):
        """The undo hands its rows from step to step itself."""

        before, after, read = await self.rows_after(0, 1, undo=True)
        self.assertTrue(before)
        self.assertEqual(before, after)
        self.assertEqual([], read)

    async def test_a_lock_store_error_is_no_new_failure(self):
        """The step's own acquire reports it; the look only gives up."""

        created = await self.killed_at_the_release(0)
        task = self.task(created)
        second = self.runtime.children.declarations_for_task(task.task_id)[1]
        before = tuple(self.runtime.locks.records())
        with patch.object(
            self.runtime.locks, "records", side_effect=runtime_module.LockStorageError("x")
        ):
            self.look(self.plan(created), task, second)
        self.assertEqual(before, tuple(self.runtime.locks.records()))


class EndedApprovalTests(expiry._EndsDuringARead, _Interrupted):
    """HAMCP-912: the approval ends between the last read and the send."""

    async def refused(self, *, step, early):
        target = (self.HELPER, self.SCRIPT)[step]
        self.created = await self.create_hvac_plan()
        await self.approve(self.created)
        reads = self.reads_before_the_send(target)
        await self.service.apply(self.created["plan_id"], self.created["plan_hash"])
        last = reads[0]
        await self.fresh()
        created = self.created = await self.create_hvac_plan()
        await self.approve(created)
        plan = self.plan(created)
        if early:
            end = datetime.fromisoformat(plan.expires_at) - 600 * SECOND
            plan.approval.approval_expires_at = end.isoformat()
            self.service.repository.save(plan)
        end = self.end(created)
        self.clock[0] = end - 5 * SECOND
        self.slow_read(target, last, end)
        with self.assertRaises(GovernanceError) as raised:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(step, len(self.sent()))
        # The step itself is ended by the next pass, as before.
        self.assertFalse(self.runtime.readiness_state()["execution_ready"])
        for _ in range(3):
            await self.sweep()
            self.clock[0] += 600 * SECOND
        self.assertEqual(step, len(self.sent()))
        self.assert_nothing_left()
        self.assertEqual(
            {
                "reason": raised.exception.details["reason"],
                "provider_dispatch_occurred": bool(step),
            },
            raised.exception.details,
        )
        self.assertIsInstance(raised.exception.details["reason"], str)
        return raised.exception.code

    async def test_the_caller_gets_the_reason(self):
        for step in (0, 1):
            for early, code in (
                (False, ErrorCode.CHANGE_PLAN_EXPIRED),
                (True, ErrorCode.EXTERNAL_APPROVAL_EXPIRED),
            ):
                with self.subTest(step=step, early=early):
                    await self.fresh()
                    self.assertEqual(code, await self.refused(step=step, early=early))

    async def test_another_refusal_keeps_its_code(self):
        """The plan is gone at the last moment: no word about the approval."""

        created = self.created = await self.create_hvac_plan()
        await self.approve(created)
        child, stopped = self.runtime._execute_child, []

        async def noted(*args, **kwargs):
            try:
                return await child(*args, **kwargs)
            except runtime_module.PreIntentRetryRequired as exc:
                stopped.append(exc)
                raise

        with patch.object(self.runtime, "_execute_child", noted), patch.object(
            self.service.repository, "read_for_inspection", lambda *_args: None
        ):
            with self.assertRaises(GovernanceError) as raised:
                await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(ErrorCode.EXECUTION_TASK_STORAGE_ERROR, raised.exception.code)
        self.assertEqual([], self.sent())
        # It goes on as it was: no other cause, and its own is not hidden.
        (exc,) = stopped
        self.assertIsNone(exc.__cause__)
        self.assertFalse(exc.__suppress_context__)


class _OneStep:
    """A contract 3 plan has one step and its own text of the start."""

    async def test_its_step_goes_out_once(self):
        for reconciler_first in (False, True):
            with self.subTest(reconciler_first=reconciler_first):
                await self.asyncTearDown()
                await self.asyncSetUp()
                await self.one(reconciler_first)

    async def one(self, reconciler_first):
        plan, repository = await self.create_and_grant(), self.service.repository
        provider = getattr(self, self.PROVIDER)
        said, send = [], getattr(provider, self.SEND)

        async def noted(*args, before_dispatch, **kwargs):
            async def allowed():
                await before_dispatch()
                said.append(repository.read_for_inspection(plan["plan_id"]).status)

            return await send(*args, before_dispatch=allowed, **kwargs)

        setattr(provider, self.SEND, noted)
        kept = kept_folder(self)

        def stop(*args, **kwargs):
            shutil.copytree(repository.root, kept)
            raise SystemExit("synthetic kill")

        with patch.object(self.runtime.children, "commit_dispatch_intent", stop):
            with self.assertRaises(SystemExit):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
        shutil.rmtree(repository.root)
        shutil.copytree(kept, repository.root)
        repository.recover_incomplete(self.service._timestamp())
        stopped = repository.read_for_inspection(plan["plan_id"])
        self.assertEqual(PlanStatus.FAILED, stopped.status)
        self.assertEqual(self.CODE, stopped.failure_information["error_code"])
        self.runtime._startup_complete = False
        for trigger in ("startup", "periodic", "periodic"):
            self.clock.advance(seconds=600)
            if reconciler_first:
                await self.service.reconcile_execution_tasks(trigger=trigger)
            await self.runtime.recover_once(trigger)
        self.assertEqual(1, provider.dispatch_count)
        self.assertEqual([PlanStatus.APPLYING], said)
        self.assertEqual(
            PlanStatus.APPLIED, repository.read_for_inspection(plan["plan_id"]).status
        )
        task = self.service.task_repository.get_for_plan(plan["plan_id"])
        self.assertEqual("succeeded_verified", task.state.value)


class OperationalPlanTests(_OneStep, helper_state.ExactHelperStateRuntimeTests):
    PROVIDER, SEND = "helper", "set_state"
    CODE = "operational_provider_unavailable"


for _name in dir(OperationalPlanTests):
    if _name.startswith("test_") and _name != "test_its_step_goes_out_once":
        setattr(OperationalPlanTests, _name, None)


class BackupPlanTests(_OneStep, timed._Backup):
    """The start names another error for a stopped backup."""

    PROVIDER, SEND = "gateway", "create_full_backup"
    CODE = "backup_creation_failed"

    async def create_and_grant(self):
        return await self._grant(
            await self.service.create_backup_plan(backup_name="F3 disposable")
        )


if __name__ == "__main__":
    unittest.main()
