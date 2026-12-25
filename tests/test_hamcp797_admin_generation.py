"""HAMCP-789/797 (R220-07): an administrator's release is bound to what they saw.

The release reads the target first and then stores a summary of that read. The
store itself raises the record's generation by one, so the number the
administrator sent never matches afterwards. The number is therefore checked
right before the summary is stored, and the release is bound to the number that
store returns. Whatever changed the record in between wins; nothing is written
over it.
"""

from __future__ import annotations

import asyncio
import contextvars
import unittest
from unittest.mock import patch

from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.locks import DurableLockError

HELD = [(unpromoted.KEY, True)]


async def apart(coroutine):
    """Run as another request would: without this request's context."""

    return await asyncio.create_task(coroutine, context=contextvars.Context())


class AdminGenerationTests(releases._Releases):
    def stored(self, declaration):
        return self.runtime.children.runtime(declaration["child_id"])

    def touch(self, declaration):
        """Another write to the record that leaves the hold as it was."""

        self.runtime.children.update_runtime(
            declaration["child_id"], changes={"reconciliation_result": "hold_retained"}
        )

    def during_the_read(self, action, *, status="verified"):
        """``action`` runs while the administrator's read is in progress."""

        async def verified(_target):
            await action()
            return {
                "status": status,
                "mismatch_fields": [],
                "evidence": {"reload_effect_observed": status == "verified"},
            }

        self.lifecycle.verify_reload = verified

    def after_the_summary(self, action):
        read = self.runtime._read_only_reconciliation

        async def then(**kwargs):
            summary = await read(**kwargs)
            await action()
            return summary

        return patch.object(self.runtime, "_read_only_reconciliation", then)

    async def refused(self, declaration):
        with self.assertRaises(GovernanceError) as caught:
            await self.release(self.runtime, declaration)
        self.assertEqual(ErrorCode.EXECUTION_TASK_INVALID_STATE, caught.exception.code)

    async def test_an_uncontended_release_succeeds(self):
        declaration = await self.held()
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())
        self.assertIs(True, self.stored(declaration)["last_readback_summary"]["verified"])

    async def test_a_second_try_after_a_read_that_did_not_verify(self):
        declaration = await self.held()

        async def nothing():
            pass

        self.during_the_read(nothing, status="pending")
        await self.refused(declaration)
        self.assertEqual(HELD, self.rows())
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())

    async def test_the_record_changed_during_the_read(self):
        declaration = await self.held()

        async def change():
            self.touch(declaration)

        self.during_the_read(change)
        before = self.stored(declaration)
        await self.refused(declaration)
        after = self.stored(declaration)
        self.assertEqual(HELD, self.rows())
        self.assertIsNone(after["hold_release_authority"])
        # The refused administrator stored nothing at all.
        self.assertEqual(before["last_readback_summary"], after["last_readback_summary"])
        self.assertEqual(before["record_generation"] + 1, after["record_generation"])
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())

    async def test_the_record_changed_after_the_summary(self):
        declaration = await self.held()
        self.readback_verifies()

        async def change():
            self.touch(declaration)

        before = self.stored(declaration)
        with self.after_the_summary(change):
            await self.refused(declaration)
        after = self.stored(declaration)
        self.assertEqual(HELD, self.rows())
        self.assertIsNone(after["hold_release_authority"])
        self.assertEqual(before["selective_hold_tokens"], after["selective_hold_tokens"])
        self.assertEqual(before["record_generation"] + 2, after["record_generation"])

    async def timed(self):
        await apart(self.runtime.recover_once("periodic"))

    async def timed_then_stopped(self):
        """The timed release is decided, but its lock is still there."""

        with patch.object(
            self.runtime.locks,
            "release_conflict_hold",
            side_effect=DurableLockError("synthetic"),
        ):
            with self.assertRaises(DurableLockError):
                await self.timed()

    async def overtaken(self, action, *, after_summary):
        declaration = await self.held()
        self.clock.advance(hours=25)
        winner = []

        async def overtake():
            await action()
            winner.append(self.stored(declaration)["hold_release_authority"])

        before = self.stored(declaration)["last_readback_summary"]
        if after_summary:
            self.readback_verifies()
            with self.after_the_summary(overtake):
                await self.refused(declaration)
        else:
            self.during_the_read(overtake)
            await self.refused(declaration)
            self.assertEqual(before, self.stored(declaration)["last_readback_summary"])
        self.assertEqual(winner, [self.stored(declaration)["hold_release_authority"]])
        if action == self.timed_then_stopped:
            self.assertEqual(releases.TIMED, winner[0]["reason_code"])
        await self.sweeps(2)
        self.assert_finished(declaration, releases.TIMED)

    async def test_a_timed_release_finished_during_the_read(self):
        await self.overtaken(self.timed, after_summary=False)

    async def test_a_timed_release_finished_after_the_summary(self):
        await self.overtaken(self.timed, after_summary=True)

    async def test_a_timed_release_decided_during_the_read(self):
        await self.overtaken(self.timed_then_stopped, after_summary=False)

    async def test_a_timed_release_decided_after_the_summary(self):
        await self.overtaken(self.timed_then_stopped, after_summary=True)

    async def test_a_plain_recheck_stays_as_it_is(self):
        """Rule 5: only the release is bound; a recheck still stores its read."""

        declaration = await self.held()

        async def change():
            self.touch(declaration)

        self.during_the_read(change)
        state = self.stored(declaration)
        await self.runtime.reconcile_child(
            child_id=declaration["child_id"],
            action="rerun_observation",
            record_generation=state["record_generation"],
            prepared_hash=declaration["prepared_operation_hash"],
            hold_generation_binding=",".join(
                f"{item['key']}:{item['generation']}"
                for item in state["selective_hold_tokens"]
            ),
            authorized_principal=releases.holds.PRINCIPAL,
        )
        self.assertIs(True, self.stored(declaration)["last_readback_summary"]["verified"])
        self.assertEqual(HELD, self.rows())


if __name__ == "__main__":
    unittest.main()
