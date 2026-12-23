"""HAMCP-797 (R814-C02, D148b): the exact undo after a restart in the middle.

The undo of a five-item configuration transfer hands its lock rows from step to
step. The process dies after the first step is verified and before the next one
is claimed. Only recovery passes follow, never a new apply. While the leases of
those rows live, the approved undo is finished; after that it stops for manual
review, and in both cases no row is left. Each recovery pass sends one step.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import unittest

from tests import test_hamcp797_claimed_later_step as claimed
from tests import test_hamcp797_later_step_expiry as expiry
from tests import test_hamcp797_version_change as changed

SECOND = timedelta(seconds=1)
LEASE = 120 * SECOND
PASS = 30 * SECOND
VERIFIED = ("succeeded_verified", 1)


class ExactUndoRestartTests(expiry._EndsDuringARead, claimed.RetryBundleUndoTests):
    test_it_ends_by_its_own_rule = None

    async def cut_off(self, *, before_the_end=None):
        """One verified step; returns the undo and the way back to that state."""

        self.kept = []
        created = await self.approved(120)
        if before_the_end is not None:
            end = datetime.fromisoformat(self.plan(created).expires_at)
            self.clock[0] = end - before_the_end
        await changed.never_claimed(self, created)
        self.assertEqual([self.first], self.sent())
        rows = self.runtime.locks.records()
        self.assertGreater(len(rows), 1)
        self.assertEqual(
            {(self.clock[0] + LEASE).isoformat()}, {i.lease_expires_at for i in rows}
        )
        return created, self.keep()

    def steps(self, created):
        task = self.task(created)
        return [
            self.runtime.children.get(item["child_id"])
            for item in self.runtime.children.declarations_for_task(task.task_id)
        ]

    def assert_no_row_and_ready(self):
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertTrue(self.ready())

    def assert_finished(self, created):
        self.assertEqual(
            [VERIFIED] * 5,
            [(i.normalized_outcome, i.dispatch_count) for i in self.steps(created)],
        )
        self.assertEqual(5, len(self.sent()))
        self.assertEqual(5, len(set(self.sent())))
        self.assertEqual("succeeded_verified", self.task(created).state.value)
        self.assert_no_row_and_ready()

    def assert_stopped_after_one(self, created):
        first, *others = self.steps(created)
        self.assertEqual(VERIFIED, (first.normalized_outcome, first.dispatch_count))
        for step in others:
            if step is not None:
                self.assertEqual((0, None), (step.dispatch_count, step.dispatch_intent))
        self.assertEqual([self.first], self.sent())
        self.assertEqual("manual_review_required", self.task(created).state.value)
        self.assert_no_row_and_ready()

    async def test_the_time_of_the_restart_decides(self):
        created, back = await self.cut_off()
        for later in (20, 119, 120, 150):
            self.case = later
            back()
            self.clock[0] += later * SECOND
            await self.sweep("startup")
            await self.passes(5, pause=PASS)
            if later < 120:
                self.assert_finished(created)
            else:
                self.assert_stopped_after_one(created)
        # One more restart changes nothing.
        self.start_again()
        await self.sweep("startup")
        await self.passes(2, pause=PASS)
        self.assert_stopped_after_one(created)

    async def test_the_undo_expires_during_the_last_read(self):
        created, back = await self.cut_off(before_the_end=60 * SECOND)
        end, second = self.end(created), self.second_target(created)
        reads = self.reads_before_the_send(second)
        self.clock[0] += 20 * SECOND
        await self.sweep("startup")
        self.assertGreater(reads[0], 1)
        for nth in range(1, reads[0] + 1):
            self.case = nth
            back()
            self.clock[0] = end - 5 * SECOND
            self.slow_read(second, nth, end)
            await self.sweep("startup")
            await self.passes(5, pause=PASS)
            self.assertGreaterEqual(len(self.reads), nth)
            self.assert_stopped_after_one(created)
            # At the last read the step has its rows, so the undo's own rule for
            # an attempt that stopped with rows names the reason.
            self.assertEqual(
                "plan_expired" if nth < reads[0] else "inverse_interrupted_acquisition",
                self.last_code(created),
            )

    def last_code(self, created):
        return self.steps(created)[1].events[-1]["diagnostic_codes"][0]

    def second_target(self, created):
        target = self.plan(created).operations[1]
        return target.resource_type, target.target_id


if __name__ == "__main__":
    unittest.main()
