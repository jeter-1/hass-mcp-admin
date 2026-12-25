"""HAMCP-789/797: a child under a terminal parent always settles, and is audited.

A backup, reload or restart child whose parent is already terminal is outside
the reviewed readback families, so nothing reads it. Today nothing settles it
either: it stays nonterminal, its expired lock stays, and unrelated work on
the same target is refused. It must settle for manual review without a read
or a send, release only its own lock (D128b rule 1), leave the parent alone,
and deliver its terminal audit event even when the process stops in between.
"""

from __future__ import annotations

from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests import test_hamcp271_stranded_children as stranded

from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES


class _OperationalChild(integration.F3OperationalActivationTests):
    """The F3 operational fixture without its tests."""

    async def stranded_reload(self):
        """A sent reload, never confirmed, whose parent already ended."""

        self.lifecycle.mode = "ambiguous"
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        with patch.object(
            self.service, "_f3_owns_post_dispatch_reconciliation", return_value=False
        ):
            self.clock.advance(seconds=1000)
            await self.service.reconcile_execution_tasks(trigger="periodic")
        parent = self.service.task_repository.get(result["task_id"])
        self.assertIn(parent.state, TERMINAL_TASK_STATES)
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        self.assertFalse(self.child(declaration).terminal)
        self.clock.advance(days=2)
        return result["task_id"], declaration

    def child(self, declaration):
        return self.runtime.children.get(declaration["child_id"])

    def parent_bytes(self, task_id):
        return self.service.task_repository._path(task_id).read_bytes()

    async def sweeps(self, count):
        for _ in range(count):
            self.clock.advance(seconds=30)
            await self.runtime.recover_once("periodic")


for _name in dir(_OperationalChild):
    if _name.startswith("test_"):
        setattr(_OperationalChild, _name, None)


class UnlistedFamilySettlementTests(_OperationalChild):
    async def test_it_settles_without_a_read_or_a_send(self):
        task_id, declaration = await self.stranded_reload()
        before, reads = self.parent_bytes(task_id), self.lifecycle.verification_count
        await self.sweeps(3)
        child = self.child(declaration)
        self.assertTrue(child.terminal, child.normalized_outcome)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertEqual(reads, self.lifecycle.verification_count)
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(before, self.parent_bytes(task_id))

    async def test_it_releases_its_own_lock(self):
        await self.stranded_reload()
        self.assertIn("reload:automation", {i.key for i in self.runtime.locks.records()})
        await self.sweeps(3)
        self.assertEqual((), self.runtime.locks.records())

    async def test_the_same_reload_can_run_again(self):
        await self.stranded_reload()
        await self.sweeps(3)
        self.lifecycle.mode = "success"
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        self.assertEqual(2, self.lifecycle.dispatch_count)


class TerminalAuditObligationTests(stranded._StrandedFamilyHarness):
    """The terminal event reaches the audit after a stop or a refused write."""

    async def stranded_script(self):
        task_id = await self._dispatch_script_observing(failed_reads=100)
        child_id, _parent = await self._strand(task_id)
        self.gateway.fail_reads_after_write = 0
        return child_id

    def undelivered(self, child_id):
        return (
            len(self.runtime.children.get(child_id).events)
            - self.runtime.children.runtime(child_id)["audited_event_count"]
        )

    async def settle_later(self):
        for _ in range(3):
            await self._pass(sweep=False)

    async def test_a_stop_after_the_terminal_write_is_audited_after_restart(self):
        child_id = await self.stranded_script()
        with patch.object(
            stranded.F3RuntimeIntegration, "_audit_record_events", side_effect=stranded._Crash()
        ):
            with self.assertRaises(stranded._Crash):
                await self.runtime.recover_once("periodic")
        self.assertTrue(self.runtime.children.get(child_id).terminal)
        self.assertGreater(self.undelivered(child_id), 0)
        self._compose()
        await self.runtime.recover_once("startup")
        await self.settle_later()
        self.assertEqual(0, self.undelivered(child_id))

    async def test_a_partly_accepted_final_batch_is_finished_later(self):
        child_id = await self.stranded_script()
        audit = self.service.audit
        with patch.object(audit, "write_batch", lambda entries, **_kwargs: 0):
            await self.runtime.recover_once("periodic")
        self.assertTrue(self.runtime.children.get(child_id).terminal)
        self.assertGreater(self.undelivered(child_id), 0)
        await self.settle_later()
        self.assertEqual(0, self.undelivered(child_id))


if __name__ == "__main__":
    unittest.main()
