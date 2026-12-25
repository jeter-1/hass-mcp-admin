"""HAMCP-797 (R814-C01): no intent of an undo is stored after its approval ended.

The same cases as in ``test_hamcp797_intent_expiry``, in a file of their own so
that CI can run the two side by side.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp797_claimed_later_step as claimed
from tests import test_hamcp797_exact_undo_restart as exact_undo
from tests import test_hamcp797_intent_expiry as intent_expiry


class OrdinaryUndoTests(intent_expiry._Configuration, claimed._ClaimedStep):
    undo = True

    async def prepared(self):
        created = await self.approved(120)
        await self.killed(created, after="send")
        self.assertEqual([self.AUTOMATION], self.sent())
        return created

    def assert_sent(self, created):
        self.assertEqual([self.AUTOMATION, self.SCRIPT], self.sent())
        self.assertEqual("succeeded_verified", self.task(created).state.value)

    def assert_refused(self, created):
        self.assertEqual([self.AUTOMATION], self.sent())
        self.assert_refused_as_expired(self.child(created, 1))
        self.assertEqual("manual_review_required", self.task(created).state.value)


class ExactUndoTests(intent_expiry._EndsDuringStorage, exact_undo.ExactUndoRestartTests):
    """Its own wrapper around the store must keep the check."""

    test_the_time_of_the_restart_decides = None
    test_the_undo_expires_during_the_last_read = None

    async def test_the_check_is_kept(self):
        created, back = await self.cut_off(before_the_end=60 * intent_expiry.SECOND)
        end = self.end(created)
        for place, late in (("reference", 0), ("intent lock", 0), ("intent lock", -1)):
            self.case = (place, late)
            back()
            with self.subTest(place=place, late=late):
                await self.one(created, end, place, late)

    async def one(self, created, end, place, late):
        self.clock[0] = end - 5 * intent_expiry.SECOND
        with self.reaches(end + late * intent_expiry.SECOND, place, 1):
            await self.sweep("startup")
        await self.passes(3, pause=exact_undo.PASS)
        self.assert_intents(self.steps(created), end)
        if late < 0:
            self.assertEqual(self.second_target(created), self.sent()[1])
            self.assert_no_row_and_ready()
            return
        self.assert_stopped_after_one(created)
        self.assertEqual("inverse_interrupted_acquisition", self.last_code(created))


if __name__ == "__main__":
    unittest.main()
