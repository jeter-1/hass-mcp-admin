"""HAMCP-789/797 (R1): a full record waits for the audit log with its intent public.

The record holds 128 events and none of them may be dropped before the audit log
has them. While the log refuses, the child waits: nothing is added, sent or
unlocked. Its stored intent must be public during that wait, or the older task
reconciler ends the task as "never sent". It settles once the log accepts.
The store was written only by v2.4.2-beta.24 (see its provenance file).
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp789_beta24_full_records as full
from tests.test_hamcp797_intent_projection import assert_applied_means_done

from ha_mcp_engineering import application
from ha_mcp_engineering.f3.models import MAX_EXECUTION_EVENTS
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

FALSE_END = "failed_pre_dispatch"
WAITS = 10


class AuditWaitTests(unittest.IsolatedAsyncioTestCase):
    reopen = full.ShippedFullRecordTests.reopen
    child = full.ShippedFullRecordTests.child

    async def sweep(self, harness, trigger="periodic"):
        self.now += timedelta(seconds=125)
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=harness.service),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass(trigger, strict=True)
        assert_applied_means_done(self, harness.service)

    def refusing(self, harness):
        return patch.object(
            harness.service.audit, "write_batch", lambda entries, **_kwargs: 0
        )

    def parent(self, harness):
        return harness.service.task_repository.get(self.facts["task_id"])

    def locks(self, harness):
        return {
            (row.key, row.generation, row.conflict_hold)
            for row in harness.runtime.locks.records()
        }

    async def test_the_intent_is_public_while_the_record_waits(self):
        harness = await self.reopen("post_intent_full")
        self.assertEqual([], self.parent(harness).provider_attempts)
        before, keys = self.child(harness), {row[0] for row in self.locks(harness)}
        # Nothing of this record has reached the log yet.
        harness.runtime.children.update_runtime(
            self.facts["child_id"], changes={"audited_event_count": 0}
        )
        with self.refusing(harness):
            for number in range(WAITS):
                await self.sweep(harness, "startup" if not number else "periodic")
                task = self.parent(harness)
                self.assertNotIn(task.state, TERMINAL_TASK_STATES)
                self.assertEqual(1, len(task.provider_attempts))
                self.assertIs(False, task.provider_attempts[0]["response_received"])
                self.assertEqual(
                    before.dispatch_intent["committed_at"], task.dispatched_at
                )
                self.assertEqual(before.events, self.child(harness).events)
                self.assertEqual(keys, {row[0] for row in self.locks(harness)})
        for _ in range(WAITS):
            await self.sweep(harness)
        record, task = self.child(harness), self.parent(harness)
        self.assertTrue(record.terminal)
        self.assertEqual(full.sent(before), full.sent(record))
        self.assertEqual(1, record.dispatch_count)
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        self.assertIn(task.state, TERMINAL_TASK_STATES)
        self.assertNotEqual(FALSE_END, task.state.value)
        self.assertEqual(1, len(task.provider_attempts))
        self.assertEqual(
            [], [call for call in harness.gateway.calls if call[0] == "write"]
        )

    async def test_a_full_record_without_an_intent_is_not_published(self):
        """Control: the same wait never invents an attempt."""

        harness = await self.reopen("pre_intent_full")
        with self.refusing(harness):
            for number in range(3):
                try:
                    await self.sweep(harness, "startup" if not number else "periodic")
                except ValueError:
                    pass  # The untouched store refuses the next claim outright.
                self.assertEqual([], self.parent(harness).provider_attempts)
                self.assertIsNone(self.child(harness).dispatch_intent)
        self.assertEqual(
            [], [call for call in harness.gateway.calls if call[0] == "write"]
        )


if __name__ == "__main__":
    unittest.main()
