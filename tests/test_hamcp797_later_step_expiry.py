"""HAMCP-797 (R814-C01): a later step never goes out after the approval ends.

The first step used the approval. Every later step, in the same run or after a
restart, checks the end of that approval once more right before its intent, so
a slow last read cannot carry the send past it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp797_claimed_later_step as claimed
from tests import test_hamcp797_restored_plans as restored

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.governance.models import PlanStatus

SECOND = timedelta(seconds=1)


class _EndsDuringARead:
    """The clock moves to the end of the approval inside one read."""

    def slow_read(self, target, nth, end):
        """The ``nth`` read of ``target`` from now on returns at ``end``."""

        # A second call replaces the first one, or each read would count twice.
        original = getattr(self.gateway.read, "original", self.gateway.read)
        self.reads = []

        async def read(kind, name):
            result = await original(kind, name)
            if (kind, name) == target:
                self.reads.append(self.clock[0])
                if len(self.reads) == nth:
                    self.clock[0] = end
            return result

        read.original = original
        self.gateway.read = read

    def reads_before_the_send(self, target):
        """A list that gets the number of those reads once it is sent."""

        self.slow_read(target, 0, None)
        reads, original = [], self.gateway.write

        async def write(action, kind, name, config):
            if (kind, name) == target:
                reads.append(len(self.reads))
            return await original(action, kind, name, config)

        self.gateway.write = write
        return reads

    def end(self, created):
        plan = self.plan(created)
        return datetime.fromisoformat(plan.approval.approval_expires_at)

    def assert_refused_as_expired(self, step):
        self.assertEqual(
            ("preflight_rejected", 0, None),
            (step.normalized_outcome, step.dispatch_count, step.dispatch_intent),
        )
        self.assertEqual(["plan_expired"], step.events[-1]["diagnostic_codes"])
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])


class ApprovalEndsInTheLastReadTests(_EndsDuringARead, restored._LaterSteps):
    async def last_read(self):
        """How many reads of the second target there are before its send."""

        created = await self.cut_off()
        self.clock[0] = self.end(created) - timedelta(minutes=1)
        reads = self.reads_before_the_send(self.SCRIPT)
        await self.sweep("startup")
        await self.sweeps()
        self.assertEqual(self.SCRIPT, self.sent()[1])
        return reads[0]

    async def test_every_read_before_the_send(self):
        last = await self.last_read()
        self.assertGreater(last, 1)
        for nth in range(1, last + 1):
            for late in (-1, 0, 1):
                with self.subTest(nth=nth, late=late):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    await self.one(nth, late)

    async def test_an_approval_that_ends_before_the_plan(self):
        last = await self.last_read()
        for late in (-1, 0):
            with self.subTest(late=late):
                await self.asyncTearDown()
                await self.asyncSetUp()
                await self.one(last, late, before_the_plan=600 * SECOND)

    async def one(self, nth, late, *, before_the_plan=None):
        created = await self.cut_off()
        plan = self.plan(created)
        end = datetime.fromisoformat(plan.expires_at)
        if before_the_plan is not None:
            end -= before_the_plan
            plan.approval.approval_expires_at = end.isoformat()
            self.service.repository.save(plan)
        self.assertEqual(end, self.end(created))
        self.clock[0] = end - 5 * SECOND
        self.slow_read(self.SCRIPT, nth, end + late * SECOND)
        await self.sweep("startup")
        first = self.child(created).to_dict()
        await self.sweeps()
        self.assertGreaterEqual(len(self.reads), nth)
        if late < 0:
            # Just in time: this step goes out, the one after it does not.
            self.assert_stopped(created, verified=2, sent=[self.HELPER, self.SCRIPT])
            return
        self.assert_stopped(created, verified=1, sent=[self.HELPER])
        self.assert_refused_as_expired(self.child(created, 1))
        self.assertEqual("succeeded_verified", first["normalized_outcome"])
        self.assertEqual(first, self.child(created).to_dict())
        # Another restart changes none of it.
        self.start_again()
        await self.recover()
        self.assert_stopped(created, verified=1, sent=[self.HELPER])

    async def test_without_a_restart(self):
        """The same run of apply keeps the same limit between its steps."""

        for late in (-1, 0, 1):
            with self.subTest(late=late):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.create_hvac_plan()
                await self.approve(created)
                end, original = self.end(created), self.runtime._consume_approval
                steps = []
                self.clock[0] = end - 5 * SECOND

                async def consume(plan, task, declaration):
                    steps.append(declaration["child_id"])
                    if len(steps) == 2:
                        self.clock[0] = end + late * SECOND
                    return await original(plan, task, declaration)

                with patch.object(self.runtime, "_consume_approval", consume):
                    apply = self.service.apply(
                        created["plan_id"], created["plan_hash"])
                    if late < 0:
                        await apply
                        self.assertEqual(
                            [("succeeded_verified", 1)] * 3, self.outcomes(created))
                        continue
                    # The run stops like at every refusal in this place. The
                    # next pass then ends the step.
                    with self.assertRaises(GovernanceError):
                        await apply
                self.assertEqual([self.HELPER], self.sent())
                self.assertIsNone(self.child(created, 1).dispatch_intent)
                await self.sweeps()
                self.assert_stopped(created, verified=1, sent=[self.HELPER])
                self.assert_refused_as_expired(self.child(created, 1))

    async def test_a_stop_between_the_approval_and_the_intent(self):
        """The approval of the first step is used, its intent is not stored."""

        for late in (-1, 0, 1):
            with self.subTest(late=late):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.create_hvac_plan()
                await self.killed(created, after="nothing")
                self.assertIsNotNone(self.plan(created).approval.consumed_at)
                self.assertIsNone(self.child(created).dispatch_intent)
                end, original = self.end(created), self.runtime._consume_approval
                self.clock[0] = end - 5 * SECOND
                write, sent_at = self.gateway.write, []

                async def timed(*args):
                    sent_at.append(self.clock[0])
                    return await write(*args)

                self.gateway.write = timed

                async def consume(*args):
                    self.clock[0] = max(self.clock[0], end + late * SECOND)
                    return await original(*args)

                with patch.object(self.runtime, "_consume_approval", consume):
                    await self.sweep("startup")
                    await self.sweeps()
                # The plan goes on after the restart (HAMCP-911): one step per
                # pass, two passes before the end, and none after it.
                self.assertEqual(
                    [self.HELPER, self.SCRIPT] if late < 0 else [], self.sent())
                self.assertEqual(len(self.sent()), len(sent_at))
                self.assertTrue(all(moment < end for moment in sent_at), sent_at)
                self.assertEqual((), tuple(self.runtime.locks.records()))
                self.assertTrue(self.runtime.readiness_state()["execution_ready"])
                self.assert_refused_as_expired(
                    self.child(created, 2 if late < 0 else 0))


class OrdinaryUndoTests(_EndsDuringARead, claimed._ClaimedStep):
    undo = True

    async def test_every_read_before_the_send(self):
        created = await self.approved(120)
        await self.killed(created, after="send")
        reads = self.reads_before_the_send(self.SCRIPT)
        await self.sweep("startup")
        await self.passes(6)
        self.assertGreater(reads[0], 1)
        for late in (-1, 0, 1):
            for nth in range(1, reads[0] + 1):
                with self.subTest(nth=nth, late=late):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    await self.one(nth, late)

    async def one(self, nth, late):
        created = await self.approved(120)
        await self.killed(created, after="send")
        self.assertEqual([self.AUTOMATION], self.sent())
        end = self.end(created)
        self.clock[0] = end - 5 * SECOND
        self.slow_read(self.SCRIPT, nth, end + late * SECOND)
        await self.sweep("startup")
        await self.passes(6)
        self.assertGreaterEqual(len(self.reads), nth)
        first, second = self.child(created), self.child(created, 1)
        self.assertEqual(
            ("succeeded_verified", 1), (first.normalized_outcome, first.dispatch_count)
        )
        if late < 0:
            self.assertEqual([self.AUTOMATION, self.SCRIPT], self.sent())
            self.assertEqual("succeeded_verified", self.task(created).state.value)
            return
        self.assertEqual([self.AUTOMATION], self.sent())
        self.assert_refused_as_expired(second)
        self.assertEqual("manual_review_required", self.task(created).state.value)
        self.assertEqual(PlanStatus.VERIFICATION_FAILED, self.plan(created).status)


if __name__ == "__main__":
    unittest.main()
