"""HAMCP-797 (R814-C01): no intent is stored at or after the end of the approval.

Between the last read of a target and its send there is storage work: finding
the approval that the first step used, writing it to this step and to the task,
and waiting for the lock of the intent's own write. The clock reaches the end of
the approval inside each of these. The step may only go out if the end is still
ahead when its intent is written, whichever kind of plan or run sends it. The
undo plans are in ``test_hamcp797_intent_expiry_undo``.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp797_claimed_later_step as claimed
from tests import test_hamcp797_later_step_expiry as expiry
from tests import test_hamcp797_parent_writers as writers
from tests import test_hamcp797_restored_plans as restored

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.executor import SharedOperationExecutor

SECOND = timedelta(seconds=1)
STAGE = "after_approval_consumption_before_durable_intent"
#: In the order in which one step meets them.
FIRST_STEP = ("reference", "projection", "stage", "intent lock")
LATER_STEP = ("siblings", *FIRST_STEP)
VERIFIED = ("succeeded_verified", 1)


class _EndsDuringStorage(expiry._EndsDuringARead):
    """The clock moves inside one named piece of storage work of one step."""

    keep = claimed.RetryBundleUndoTests.keep
    case = None

    def _formatMessage(self, msg, standardMsg):
        return f"{self.case}: {super()._formatMessage(msg, standardMsg)}"

    def move_to(self, moment):
        self.clock[0] = max(self.clock[0], moment)

    @contextmanager
    def reaches(self, moment, place, step):
        """``place`` of step number ``step`` ends at ``moment``, once."""

        runtime, children = self.runtime, self.runtime.children
        consume, commit = runtime._consume_approval, children.commit_dispatch_intent
        original_read, original_write = children.runtime, children.update_runtime
        inside, self.moved = [], []

        def move(at):
            if at == place and inside and not self.moved:
                self.moved.append(at)
                self.move_to(moment)

        async def consume_step(plan, task, declaration):
            inside.clear()
            if declaration["operation_ordinal"] == step:
                inside.append(declaration["child_id"])
            return await consume(plan, task, declaration)

        def read_step(child_id):
            result = original_read(child_id)
            if child_id not in inside:
                move("siblings")
            return result

        def write_step(*args, **kwargs):
            result = original_write(*args, **kwargs)
            move("reference")
            return result

        def transaction(name, original):
            @contextmanager
            def waited():
                move(name)
                with original():
                    yield

            return waited

        def commit_step(*args, **kwargs):
            # The executor has read its own clock before this call.
            waited = transaction("intent lock", children._exclusive_transaction)
            with patch.object(children, "_exclusive_transaction", waited):
                try:
                    return commit(*args, **kwargs)
                finally:
                    inside.clear()

        inject = SharedOperationExecutor._inject

        def stage(executor, name):
            inject(executor, name)
            if name == STAGE:
                move("stage")

        with ExitStack() as stack:
            for owner, name, new in (
                (runtime, "_consume_approval", consume_step),
                (children, "runtime", read_step),
                (children, "update_runtime", write_step),
                (children, "public_projection_transaction",
                 transaction("projection", children.public_projection_transaction)),
                (children, "commit_dispatch_intent", commit_step),
                (SharedOperationExecutor, "_inject", stage),
            ):
                stack.enter_context(patch.object(owner, name, new))
            yield
        self.assertEqual([place], self.moved)

    def end_early(self, created):
        """The approval ends ten minutes before its plan."""

        plan = self.plan(created)
        end = datetime.fromisoformat(plan.expires_at) - 600 * SECOND
        plan.approval.approval_expires_at = end.isoformat()
        self.service.repository.save(plan)

    def assert_intents(self, records, end):
        """One intent for each send, each stored before the end."""

        intents = [i.dispatch_intent for i in records if i is not None and i.dispatch_intent]
        self.assertEqual(len(self.sent()), len(intents))
        for intent in intents:
            self.assertLess(datetime.fromisoformat(intent["committed_at"]), end)


class _Configuration(_EndsDuringStorage):
    """Every place, just before, at and after both forms of the end."""

    places = LATER_STEP
    step = 1

    async def prepared(self):
        raise NotImplementedError

    async def before_the_run(self):
        pass

    async def sweeps(self):
        for _ in range(3):
            await self.sweep()
            self.clock[0] += 360 * SECOND

    async def run_it(self, created, late):
        # The start verifies the first step; the next pass sends the second.
        await self.sweep("startup")
        await self.sweep()

    def assert_sent(self, created):
        raise NotImplementedError

    def assert_refused(self, created):
        raise NotImplementedError

    def records(self, created):
        return [
            self.runtime.children.get(item["child_id"])
            for item in self.runtime.children.declarations_for_task(
                self.task(created).task_id
            )
        ]

    async def every_case(self, *, early):
        self.kept = []
        created = await self.prepared()
        if early:
            self.end_early(created)
        end, back = self.end(created), self.keep()
        self.assertEqual(
            early, end < datetime.fromisoformat(self.plan(created).expires_at)
        )
        for place in self.places:
            for late in (-1, 0, 1):
                self.case = (place, late)
                back()
                with self.subTest(place=place, late=late):
                    await self.one(created, end, place, late)

    async def one(self, created, end, place, late):
        self.clock[0] = end - 5 * SECOND
        await self.before_the_run()
        with self.reaches(end + late * SECOND, place, self.step):
            await self.run_it(created, late)
        # A step after this one meets the end in any case.
        self.move_to(end)
        earlier = [i.to_dict() for i in self.records(created)[: self.step]]
        await self.sweeps()
        if late < 0:
            self.assert_sent(created)
        else:
            self.assert_refused(created)
            self.assertEqual(self.step, len(self.sent()))
        records = self.records(created)
        self.assert_intents(records, end)
        self.assertEqual(earlier, [i.to_dict() for i in records[: len(earlier)]])
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        # Another restart sends nothing and changes no step.
        sent, stored = self.sent(), [i and i.to_dict() for i in records]
        self.start_again()
        await self.sweep("startup")
        await self.sweep()
        self.assertEqual(sent, self.sent())
        self.assertEqual(stored, [i and i.to_dict() for i in self.records(created)])
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])

    async def test_the_approval_ends_with_its_plan(self):
        await self.every_case(early=False)

    async def test_the_approval_ends_before_its_plan(self):
        await self.every_case(early=True)


class RecoveryTests(_Configuration, restored._LaterSteps):
    async def prepared(self):
        return await self.cut_off()

    def assert_sent(self, created):
        self.assert_stopped(created, verified=2, sent=[self.HELPER, self.SCRIPT])

    def assert_refused(self, created):
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assert_refused_as_expired(self.child(created, 1))


class PlainApplyTests(_Configuration, restored._LaterSteps):
    async def prepared(self):
        created = await self.create_hvac_plan()
        await self.approve(created)
        return created

    async def before_the_run(self):
        await self.sweep("startup")

    async def run_it(self, created, late):
        apply = self.service.apply(created["plan_id"], created["plan_hash"])
        if late < 0:
            await apply
            return
        # As at every refusal in this place; the next pass ends the step.
        with self.assertRaises(GovernanceError):
            await apply
        self.assertIsNone(self.child(created, self.step).dispatch_intent)

    def assert_sent(self, created):
        self.assertEqual([VERIFIED] * 3, self.outcomes(created))
        self.assertEqual([self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())
        self.assertEqual("succeeded_verified", self.task(created).state.value)

    assert_refused = RecoveryTests.assert_refused


class FirstStepTests(PlainApplyTests):
    """The step that uses the approval itself."""

    places = FIRST_STEP
    step = 0

    def assert_refused(self, created):
        self.assertEqual([], self.sent())
        first, *others = self.outcomes(created)
        self.assertEqual((0, [None, None]), (first[1], others))
        self.assertTrue(self.child(created).terminal)
        self.assertEqual("failed_pre_dispatch", self.task(created).state.value)


class FirstStepRecoveryTests(FirstStepTests):
    """The process died after the approval was used, before the intent."""

    places = ("siblings", "projection", "stage", "intent lock")

    async def before_the_run(self):
        pass

    async def prepared(self):
        created = await self.create_hvac_plan()
        await self.killed(created, after="nothing")
        self.assertIsNotNone(self.plan(created).approval.consumed_at)
        self.assertIsNone(self.child(created).dispatch_intent)
        return created

    async def run_it(self, created, late):
        await self.sweep("startup")

    def assert_sent(self, created):
        self.assertEqual([self.HELPER], self.sent())
        self.assertEqual(VERIFIED, self.outcomes(created)[0])


class ReloadTests(_EndsDuringStorage, writers._Parents):
    """A plan of another family, with its one step."""

    def move_to(self, moment):
        self.clock.advance(seconds=(moment - self.service.now()).total_seconds())

    async def test_every_place(self):
        for place in FIRST_STEP:
            for late in (-1, 0):
                self.case = (place, late)
                await self.asyncTearDown()
                await self.asyncSetUp()
                with self.subTest(place=place, late=late):
                    await self.one(place, late)

    async def one(self, place, late):
        granted = await self._grant(await self.reload())
        plan = self.service._load(granted["plan_id"])
        end = datetime.fromisoformat(plan.approval.approval_expires_at)
        self.move_to(end - 5 * SECOND)
        with self.reaches(end + late * SECOND, place, 0):
            apply = self.service.apply(granted["plan_id"], granted["plan_hash"])
            if late < 0:
                await apply
            else:
                with self.assertRaises(GovernanceError):
                    await apply
        for _ in range(4):
            await self.runtime.recover_once("periodic")
            self.clock.advance(seconds=360)
        task = self.service.task_repository.get_for_plan(granted["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        record = self.runtime.children.get(declaration["child_id"])
        self.assertTrue(record.terminal)
        self.assertEqual((), tuple(self.runtime.locks.records()))
        if late < 0:
            self.assertEqual((1, 1), (self.lifecycle.dispatch_count, record.dispatch_count))
            committed = datetime.fromisoformat(record.dispatch_intent["committed_at"])
            self.assertLess(committed, end)
            return
        self.assertEqual((0, 0), (self.lifecycle.dispatch_count, record.dispatch_count))
        self.assertIsNone(record.dispatch_intent)
        self.assertEqual("failed_pre_dispatch", task.state.value)


for _name in dir(writers._Parents):
    if _name.startswith("test_"):
        setattr(ReloadTests, _name, None)


if __name__ == "__main__":
    unittest.main()
