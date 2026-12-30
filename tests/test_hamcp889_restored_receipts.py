"""HAMCP-889 (R814-11): a restored plan no longer says that nothing was written.

After a kill, the start marks each unfinished step "not attempted" and the
configuration check "not run after restart". When a stored intent shows that a
step was sent, F3 puts the plan back to "sent, result unknown". Exactly the
marks of that start go with it; a receipt that says anything else stays.
"""

from __future__ import annotations

import unittest

from tests import test_hamcp797_restored_plans as restored

from ha_mcp_engineering.governance.models import PlanStatus, StepExecutionStatus

MARK = {
    "write_attempted": False,
    "reason": "server_restart_after_incomplete_apply",
}
PENDING = StepExecutionStatus.PENDING
NOT_ATTEMPTED = StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE


class RestoredReceiptTests(restored._LaterSteps):
    def steps(self, created):
        return [
            (step.execution_status, step.execution_receipt)
            for step in self.plan(created).operations
        ]

    def check(self, created):
        return self.plan(created).configuration_check_status

    async def test_the_marks_of_the_start_go_with_the_restore(self):
        created = await self.cut_off()
        self.assertEqual([(NOT_ATTEMPTED, MARK)] * 3, self.steps(created))
        self.assertEqual("not_run_after_restart", self.check(created))
        await self.runtime.recover_once("startup")
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, self.plan(created).status)
        self.assertEqual([(PENDING, None)] * 3, self.steps(created))
        self.assertEqual("not_run", self.check(created))
        await self.recover()
        self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
        self.assertEqual(
            [(StepExecutionStatus.APPLIED_VERIFIED, None)] * 3, self.steps(created)
        )
        self.assertEqual("not_run", self.check(created))

    async def test_nothing_sent_keeps_the_marks(self):
        created = await self.create_hvac_plan()
        await self.killed(created, after="nothing")
        await self.runtime.recover_once("startup")
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertEqual([(NOT_ATTEMPTED, MARK)] * 3, self.steps(created))
        self.assertEqual("not_run_after_restart", self.check(created))

    async def test_only_the_exact_marks_go(self):
        created = await self.cut_off()
        plan = self.plan(created)
        first, second, third = plan.operations
        first.execution_receipt = {**MARK, "blocked_by_operation_id": "synthetic"}
        second.execution_receipt = {**MARK, "write_attempted": True}
        third.execution_status = StepExecutionStatus.FAILED
        plan.configuration_check_status = "valid"
        self.repository.save(plan)
        kept = self.steps(created)
        await self.runtime.recover_once("startup")
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, self.plan(created).status)
        self.assertEqual(kept, self.steps(created))
        self.assertEqual("valid", self.check(created))


if __name__ == "__main__":
    unittest.main()
