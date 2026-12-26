"""HAMCP-789/797 (C7, C8): every way an F3 parent can end keeps the audit tail.

A child's terminal event is delivered to the audit after the terminal write.
If the process stops between the two, the parent can then be ended by F3 or by
one of the generic governance writers. Whichever it was, a later start must
deliver every remaining event exactly from the stored record. An expired plan
changes nothing for its sent child, and the child of a removed plan settles too.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_settlement as settlement

from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

PASSES = 4


class _Parents(settlement._OperationalChild):
    async def started(self, create):
        """A sent operation whose result is not known yet."""

        self.lifecycle.mode = "ambiguous"
        plan = await self._grant(await create())
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        (declaration,) = self.runtime.children.declarations_for_task(
            result["task_id"]
        )
        return plan["plan_id"], result["task_id"], declaration

    def reload(self):
        return self.service.create_reload_plan(reload_target="automation")

    def core_restart(self):
        return self.service.create_home_assistant_restart_plan()

    async def finished_child_active_parent(self, create, *, seconds=1900):
        """The process stops between the child's terminal write and its audit."""

        plan_id, task_id, declaration = await self.started(create)
        self.clock.advance(seconds=seconds)
        with patch.object(
            integration.F3RuntimeIntegration,
            "_audit_record_events",
            side_effect=stranded._Crash(),
        ):
            with self.assertRaises(stranded._Crash):
                await self.runtime.recover_once("periodic")
        self.assertTrue(self.child(declaration).terminal)
        self.assertNotIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        self.assertGreater(self.undelivered(declaration), 0)
        return plan_id, task_id, declaration

    def task(self, task_id):
        return self.service.task_repository.get(task_id)

    def plan_path(self, plan_id):
        (path,) = (Path(self.temp.name) / "plans").rglob(f"{plan_id}.json")
        return path

    def undelivered(self, declaration):
        child_id = declaration["child_id"]
        return (
            len(self.runtime.children.get(child_id).events)
            - self.runtime.children.runtime(child_id)["audited_event_count"]
        )

    def restart(self):
        self.runtime = integration.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(Path(self.temp.name) / "plans"),
            configuration_gateway=integration._UnusedExactConfigurationGateway(),
            backup_gateway=None,
            lifecycle_gateway=self.lifecycle,
            provider_identity_reader=integration._provider_identity,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime

    def file_name(self, declaration):
        return self.runtime.children.terminal_obligation_name(
            declaration["child_id"]
        )

    @contextmanager
    def files_as_the_parent_ends(self):
        """Yields the names stored just before each terminal parent event."""

        seen, record = [], self.service._record_task_event

        def recorded(task, event, **kwargs):
            if kwargs.get("new_state") in TERMINAL_TASK_STATES:
                seen.append(tuple(self.runtime.children.terminal_obligation_names()))
            return record(task, event, **kwargs)

        with patch.object(self.service, "_record_task_event", recorded):
            yield seen

    async def generic_sweep(self):
        await self.service.reconcile_execution_tasks(trigger="periodic")

    async def assert_delivered_after_restart(self, task_id, declaration):
        self.assertIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        self.assertGreater(self.undelivered(declaration), 0)
        parent, sends = self.parent_bytes(task_id), self.lifecycle.dispatch_count
        self.restart()
        await self.runtime.recover_once("startup")
        await self.sweeps(PASSES)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual(parent, self.parent_bytes(task_id))
        self.assertEqual(sends, self.lifecycle.dispatch_count)


class AuditTailPerWriterTests(_Parents):
    async def test_f3_projection_with_a_refused_batch(self):
        _plan, task_id, declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        with self.files_as_the_parent_ends() as seen, patch.object(
            self.service.audit, "write_batch", lambda entries, **_kwargs: 0
        ):
            await self.runtime.recover_once("periodic")
        self.assertEqual([(self.file_name(declaration),)], seen)
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_no_file_without_an_audit_log(self):
        _plan, task_id, _declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        with self.files_as_the_parent_ends() as seen, patch.object(
            self.service, "audit", None
        ):
            await self.runtime.recover_once("periodic")
        self.assertEqual([()], seen)
        self.assertIn(self.task(task_id).state, TERMINAL_TASK_STATES)

    async def test_no_file_while_the_parent_is_still_active(self):
        _plan, _task, declaration = await self.finished_child_active_parent(
            self.reload
        )
        self.runtime._reconcile_orphaned_children(
            declarations=(declaration,),
            now=self.clock(),
            sweep_started=0.0,
            transition_limit=8,
            monotonic=lambda: 0.0,
        )
        self.assertEqual(
            [], list(self.runtime.children.terminal_obligation_names())
        )

    async def test_missing_plan(self):
        plan_id, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        self.plan_path(plan_id).unlink()
        await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_plan_and_task_mismatch(self):
        _plan, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        with patch.object(self.service, "_task_target", return_value={"other": 1}):
            await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_24_hour_limit(self):
        _plan, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        self.clock.advance(hours=25)
        await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_24_hour_limit_of_a_restart(self):
        _plan, task_id, declaration = await self.finished_child_active_parent(
            self.core_restart
        )
        self.clock.advance(hours=25)
        await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_plan_already_final(self):
        plan_id, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        plan = self.service._load(plan_id)
        plan.status = PlanStatus.VERIFICATION_FAILED
        with patch.object(self.service, "_load", return_value=plan):
            await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_plan_applied_before_its_task_ended(self):
        """HAMCP-881, HAMCP-886: F3, not the older sweep, ends this task."""

        plan_id, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        plan = self.service._load(plan_id)
        plan.status = PlanStatus.APPLIED
        self.service.repository.save(plan)
        await self.generic_sweep()
        self.assertNotIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        sends = self.lifecycle.dispatch_count
        self.restart()
        with self.files_as_the_parent_ends() as seen:
            await self.runtime.recover_once("startup")
            await self.sweeps(PASSES)
        self.assertEqual(1, len(seen))
        self.assertEqual("manual_review_required", self.task(task_id).state.value)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual(sends, self.lifecycle.dispatch_count)

    async def test_generic_projection_after_the_send(self):
        _plan, task_id, declaration = await self.finished_child_active_parent(
            self.reload
        )
        with patch.object(
            self.service,
            "_f3_owns_post_dispatch_reconciliation",
            return_value=False,
        ):
            await self.generic_sweep()
        await self.assert_delivered_after_restart(task_id, declaration)

    async def test_f3_cancel_before_the_send(self):
        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        with patch.object(
            self.runtime.children,
            "commit_dispatch_intent",
            side_effect=stranded._Crash(),
        ):
            with self.assertRaises(stranded._Crash):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (task,) = self.service.task_repository.list()
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        self.assertFalse(self.child(declaration).terminal)
        with self.files_as_the_parent_ends() as seen:
            await self.service.cancel_execution_task(task.task_id)
        self.assertEqual([(self.file_name(declaration),)], seen)
        self.assertEqual(
            "cancelled_pre_dispatch", self.child(declaration).normalized_outcome
        )
        self.assertEqual(0, self.lifecycle.dispatch_count)
        await self.assert_delivered_after_restart(task.task_id, declaration)


class RemovedOrExpiredPlanTests(_Parents):
    async def stranded(self):
        task_id, declaration = await self.stranded_reload()
        return self.task(task_id).plan_id, task_id, declaration

    async def test_child_of_an_expired_plan_settles_like_any_other(self):
        plan_id, task_id, declaration = await self.stranded()
        view = self.service.get_plan(plan_id)
        self.assertEqual("expired", view["status"])
        path = self.plan_path(plan_id)
        plan, parent = path.read_bytes(), self.parent_bytes(task_id)
        await self.sweeps(PASSES)
        self.assertTrue(self.child(declaration).terminal)
        self.assertEqual(plan, path.read_bytes())
        self.assertEqual(parent, self.parent_bytes(task_id))
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_child_of_a_removed_plan_settles_without_a_read(self):
        # When the lock is released is a separate, still open owner decision.
        plan_id, task_id, declaration = await self.stranded()
        self.plan_path(plan_id).unlink()
        parent, reads = self.parent_bytes(task_id), self.lifecycle.verification_count
        await self.sweeps(PASSES)
        self.assertEqual(
            "manual_review_required", self.child(declaration).normalized_outcome
        )
        self.assertEqual(0, self.undelivered(declaration))
        self.assertEqual(reads, self.lifecycle.verification_count)
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(parent, self.parent_bytes(task_id))


if __name__ == "__main__":
    unittest.main()
