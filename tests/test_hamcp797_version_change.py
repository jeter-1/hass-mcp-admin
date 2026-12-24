"""HAMCP-797 (R814-09): recovery after a real change of the policy version.

The plan is made, approved and cut off under the older version f2-v2. Then the
add-on starts with the version of this source. Other tests of this feature only
change the version that the recovery itself compares.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_hamcp797_claimed_later_step as claimed

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.governance import policy, service
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

# Only by name: an imported test class would run here a second time.
MINUTE = claimed.MINUTE
OLDER = "f2-v2"


@contextmanager
def older_version():
    with ExitStack() as stack:
        for module in (policy, service, f3_runtime):
            stack.enter_context(patch.object(module, "POLICY_VERSION", OLDER))
        yield


async def never_claimed(case, created):
    """Die when the second step would be claimed: it has no record at all."""

    children, calls = case.runtime.children, []
    original = children.claim

    def claim(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return original(*args, **kwargs)
        return children.commit_dispatch_intent(*args, **kwargs)

    with patch.object(children, "claim", claim):
        await case.killed(created, after="nothing", step=1)
    case.assertIsNone(case.child(created, 1))


class OrdinaryPlanTests(claimed._ClaimedStep):
    async def test_the_task_ends_at_once_and_its_step_with_it(self):
        self.assertNotEqual(OLDER, policy.POLICY_VERSION)
        async for stop_after in self.fresh(
            ("never claimed", "claim", "rows", "record", "rows, claimed")
        ):
            with older_version():
                if stop_after == "never claimed":
                    self.first = self.HELPER
                    created = await self.approved(120)
                    await never_claimed(self, created)
                else:
                    created = await self.stopped(stop_after)
            self.start_again()
            self.clock[0] += 6 * MINUTE
            await self.sweep("startup")
            # The approval time of two hours is far from over.
            self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
            self.clock[0] += 6 * MINUTE
            await self.sweep()
            self.assertEqual((), tuple(self.runtime.locks.records()))
            self.assertEqual({}, self.runtime._readiness_faults)
            self.assertTrue(self.ready())
            step = self.child(created, 1)
            if stop_after == "never claimed":
                self.assertIsNone(step)
            else:
                self.assertEqual("cancelled_pre_dispatch", step.normalized_outcome)
                self.assertIsNone(step.dispatch_intent)
            self.assertEqual([self.first], self.sent())


class RetryBundleUndoVersionTests(claimed.RetryBundleUndoTests):
    test_it_ends_by_its_own_rule = None

    async def test_a_step_with_recorded_rows_ends(self):
        await self.claimed_step_ends("record")

    async def test_a_step_with_unrecorded_rows_ends(self):
        await self.claimed_step_ends("rows")

    async def claimed_step_ends(self, stop_after):
        with older_version():
            created = await self.approved(120)
            await self.die_at_the_second_step(created, stop_after)
        self.start_again()
        self.clock[0] += 6 * MINUTE
        await self.sweep("startup")
        await self.passes(4)
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertTrue(self.ready())
        self.assertEqual([self.first], self.sent())

    async def test_known_limit_a_step_never_claimed_keeps_the_rows(self):
        """KNOWN LIMIT (HAMCP-888), not the wanted behaviour.

        The rows of the first step stay for good, and with them every new
        change is refused. To be fixed before a release changes the policy
        version, the approval version or how a stored plan is judged. No
        update to this source's version from the release before it does.
        """

        with older_version():
            created = await self.approved(120)
            await never_claimed(self, created)
        self.start_again()
        self.clock[0] += 6 * MINUTE
        await self.sweep("startup")
        await self.passes(2)
        self.clock[0] += timedelta(hours=26)
        await self.sweep()
        self.start_again()
        await self.sweep("startup")
        self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.assertEqual([self.first], self.sent())
        self.assertEqual(11, len(self.runtime.locks.records()))
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertFalse(self.ready())
        other = await self.first_contract()
        await self.approve(other)
        with self.assertRaises(GovernanceError) as refused:
            await self.service.apply(other["plan_id"], other["plan_hash"])
        self.assertEqual(ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code)
        self.assertEqual([self.first], self.sent())


if __name__ == "__main__":
    unittest.main()
