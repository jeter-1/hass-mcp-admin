"""HAMCP-797 (R220-02): a finished child never keeps a lock without a hold.

The executor stores "manual review" first and turns the lock into a real hold
second. If the second step is lost (the process stops, the promotion fails or
no lock handle was available), the finished child owns an ordinary expired row.
That row still refuses every later change of the same target, no hold is
listed and nothing looks at it again. Recovery must finish the step from the
stored records, also when the audit is complete and after a restart.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_parent_writers as writers
from tests import test_hamcp797_terminal_parent_holds as holds

from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.f3.locks import DurableLockError

KEY = "reload:automation"
PASSES = 4


class _Unpromoted(writers._Parents):
    async def unpromoted(self, how):
        """A child finished as manual review whose hold was never made."""

        _plan, task_id, declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        if how == "no_handle":
            review = SharedOperationExecutor._manual_review

            def without_handle(self, claim, identity, _handle, **kwargs):
                return review(self, claim, identity, None, **kwargs)

            with patch.object(
                SharedOperationExecutor, "_manual_review", without_handle
            ):
                await self.runtime.recover_once("periodic")
        else:
            error = stranded._Crash() if how == "stopped" else DurableLockError("synthetic")
            with patch.object(
                self.runtime.locks, "promote_to_conflict_hold", side_effect=error
            ):
                try:
                    await self.runtime.recover_once("periodic")
                except stranded._Crash:
                    pass
        child = self.child(declaration)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertIn((KEY, False), self.rows())
        self.assertEqual([], self.tokens(declaration))
        return task_id, declaration

    def rows(self):
        return [(i.key, i.conflict_hold) for i in self.runtime.locks.records()]

    def tokens(self, declaration):
        return self.runtime.children.runtime(declaration["child_id"])[
            "selective_hold_tokens"
        ]

    async def reload_again(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        return await self.service.apply(plan["plan_id"], plan["plan_hash"])

    async def case(self, how, *, restart):
        task_id, declaration = await self.unpromoted(how)
        sends = self.lifecycle.dispatch_count
        await self.sweeps(PASSES)
        # Nothing is left for the audit: only the lock is unfinished.
        self.assertEqual(0, self.undelivered(declaration))
        self.assertIn(self.task(task_id).state, writers.TERMINAL_TASK_STATES)
        if restart:
            self.restart()
            await self.runtime.recover_once("startup")
        await self.sweeps(PASSES)
        with self.subTest("a real hold before 24 hours"):
            self.assertEqual([(KEY, True)], self.rows())
            self.assertEqual([KEY], [i["key"] for i in self.tokens(declaration)])
        self.assertEqual(sends, self.lifecycle.dispatch_count)
        return declaration

    async def still_held_before_24_hours(self, declaration):
        """The timed release has its own file, test_hamcp797_timed_hold_release."""

        self.clock.advance(hours=22)
        await self.sweeps(PASSES)
        self.assertEqual([(KEY, True)], self.rows())
        self.assertEqual([KEY], [i["key"] for i in self.tokens(declaration)])
        sends = self.lifecycle.dispatch_count
        again = await self.reload_again()
        self.assertEqual("failed_pre_dispatch", again["task_state"])
        self.assertEqual(
            "lock_conflict",
            again["execution_task"]["verification_summary"]["pre_dispatch_refusal"][
                "error_code"
            ],
        )
        self.assertEqual(sends, self.lifecycle.dispatch_count)


class UnpromotedHoldTests(_Unpromoted):
    async def test_the_process_stopped_first(self):
        declaration = await self.case("stopped", restart=False)
        await self.still_held_before_24_hours(declaration)

    async def test_the_process_stopped_first_then_restarted(self):
        declaration = await self.case("stopped", restart=True)
        await self.still_held_before_24_hours(declaration)

    async def test_the_promotion_failed(self):
        declaration = await self.case("failed", restart=True)
        await self.still_held_before_24_hours(declaration)

    async def test_there_was_no_handle(self):
        declaration = await self.case("no_handle", restart=True)
        await self.still_held_before_24_hours(declaration)

    async def test_a_row_of_another_generation_is_left_alone(self):
        _task, _declaration = await self.unpromoted("failed")
        path = self.runtime.locks.state_path
        state = json.loads(path.read_text(encoding="utf-8"))
        for row in state["records"]:
            row["generation"] += 1
        state["next_generation"] += 1
        path.write_text(json.dumps(state), encoding="utf-8")
        before = self.runtime.locks.records()
        await self.sweeps(PASSES)
        self.clock.advance(hours=25)
        await self.sweeps(PASSES)
        self.assertEqual(before, self.runtime.locks.records())

    async def test_a_failed_retry_is_counted_and_tried_again(self):
        _task, declaration = await self.unpromoted("failed")
        before = self.runtime.health()["recovery_failures"]
        with patch.object(
            self.runtime.locks, "promote_selective_conflict_hold",
            side_effect=DurableLockError("synthetic"),
        ) as promote:
            await self.sweeps(PASSES)
        self.assertGreaterEqual(promote.call_count, 2)
        self.assertEqual(
            promote.call_count, self.runtime.health()["recovery_failures"] - before)
        self.assertEqual([(KEY, False)], self.rows())
        self.assertEqual([], self.tokens(declaration))
        await self.sweeps(1)
        self.assertEqual([(KEY, True)], self.rows())
        self.assertEqual([KEY], [i["key"] for i in self.tokens(declaration)])

    async def test_an_administrator_still_ends_the_finished_hold(self):
        declaration = await self.case("failed", restart=False)

        async def verified(_target):
            return {
                "status": "verified", "mismatch_fields": [],
                "evidence": {"reload_effect_observed": True},
            }

        self.lifecycle.verify_reload = verified
        await holds._Holds.release(self, self.runtime, declaration)
        self.assertEqual([], self.rows())
        self.assertEqual([], self.tokens(declaration))
        await self.sweeps(PASSES)
        self.assertEqual([], self.rows())


if __name__ == "__main__":
    unittest.main()
