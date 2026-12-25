"""HAMCP-797 (R3, rule 1): the finished hold of a reload ends after 24 hours.

``test_hamcp797_unpromoted_hold`` proves that recovery makes the hold. These
tests start from the same stops and show that the timed release then ends it,
sends nothing, and lets the same reload run again.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp797_unpromoted_hold as unpromoted


class TimedHoldReleaseTests(unpromoted._Unpromoted):
    async def released(self, how, *, restart):
        declaration = await self.case(how, restart=restart)
        sends = self.lifecycle.dispatch_count
        self.clock.advance(hours=25)
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual([], self.rows())
        self.assertEqual([], self.tokens(declaration))
        self.assertEqual(sends, self.lifecycle.dispatch_count)
        self.assertEqual("succeeded_verified", (await self.reload_again())["task_state"])

    async def test_the_process_stopped_first(self):
        await self.released("stopped", restart=False)

    async def test_the_process_stopped_first_then_restarted(self):
        await self.released("stopped", restart=True)

    async def test_the_promotion_failed(self):
        await self.released("failed", restart=True)

    async def test_there_was_no_handle(self):
        await self.released("no_handle", restart=True)


if __name__ == "__main__":
    unittest.main()
