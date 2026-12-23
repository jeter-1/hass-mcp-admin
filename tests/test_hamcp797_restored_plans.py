"""HAMCP-797 (R814-01, R814-03): every kind of plan the start marks "failed".

After a kill, the next start marks an unfinished plan ``failed`` before F3
recovery has read anything. A first-contract automation plan gets no
``execution_outcome`` then, only a fixed failure text. The older reconciler
ends the task of every ``failed`` plan as ``failed_post_dispatch``, so F3 must
put each of these plans back to "sent, result unknown" while its child is open.
A plan with several steps is checked the same way, also when a later child's
file is lost.
"""

from __future__ import annotations

import copy
from datetime import timedelta
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_f3_orphan_child_recovery as orphan
from tests.test_hamcp797_intent_projection import assert_applied_means_done

from ha_mcp_engineering import application
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime.repository import ExecutionRecordCorrupt
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

TARGET = "synthetic_first_contract"


class _Killed(orphan.ConfigurationPlanTestCase):
    """Stop an apply, restore the files of that moment and start again."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self._restart_runtime()
        await self.runtime.recover_once("startup")

        async def get(automation_id):
            return await self.gateway.read("automation", automation_id)

        self.gateway.get = get
        self.clock = [self.service.now()]
        self.service.now = lambda: self.clock[0]

    approve = orphan.OrphanChildRecoveryTests.approve
    _restart_runtime = orphan.OrphanChildRecoveryTests._restart_runtime

    async def first_contract(self):
        config = copy.deepcopy(orphan.PROPOSED_AUTOMATION)
        config.pop("id", None)
        return await self.service.create_plan(
            operation="create_automation",
            automation_id=TARGET,
            proposed_config=config,
            title="Synthetic first-contract plan",
            description="Synthetic restart fixture",
        )

    async def killed(self, created, *, after, step=0):
        """Apply and die after the intent or the send of one step."""

        await self.approve(created)
        children, kept = self.runtime.children, self.root.with_name(self.root.name + "-killed")
        self.addCleanup(shutil.rmtree, kept, ignore_errors=True)
        name = "record_dispatch_result" if after == "send" else "commit_dispatch_intent"
        original, calls = getattr(children, name), []

        def stop(*args, **kwargs):
            calls.append(1)
            if len(calls) <= step:
                return original(*args, **kwargs)
            if after == "intent":
                original(*args, **kwargs)
            shutil.copytree(self.root, kept)
            raise SystemExit("synthetic kill")

        with patch.object(children, name, stop), self.assertRaises(SystemExit):
            await self.service.apply(created["plan_id"], created["plan_hash"])
        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(kept, self.root, dirs_exist_ok=True)
        self.repository = ChangePlanRepository(self.root / "plans")
        self.assertEqual(PlanStatus.APPLYING, self.plan(created).status)
        self.start_again()
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertIsNotNone(self.plan(created).failure_information)

    def start_again(self):
        """A new process. The service itself marks the interrupted plans."""

        now = self.service.now
        self.repository = ChangePlanRepository(self.root / "plans")
        self.service = ChangeGovernanceService(
            self.repository,
            self.gateway,
            AuditLogger(str(self.audit_path), "hamcp797-synthetic-audit"),
            now=now,
        )
        self._restart_runtime()

    def plan(self, created):
        return self.repository.read_for_inspection(created["plan_id"])

    def task(self, created):
        return self.service.task_repository.get_for_plan(created["plan_id"])

    def child(self, created, step=0):
        declaration = self.runtime.children.declarations_for_task(
            self.task(created).task_id
        )[step]
        return self.runtime.children.get(declaration["child_id"])

    def writes(self):
        return [call for call in self.gateway.calls if call[0] == "write"]

    async def sweep(self, trigger="periodic"):
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass(trigger, strict=True)
        assert_applied_means_done(self, self.service)

    async def assert_stays_open(self, created, step=0):
        """The start: the claim is still live, so nothing may be decided."""

        marked_at = self.plan(created).updated_at
        self.clock[0] += timedelta(seconds=1)
        await self.sweep("startup")
        self.assertFalse(self.child(created, step).terminal)
        self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.assertEqual(step + 1, len(self.task(created).provider_attempts))
        plan = self.plan(created)
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
        # The start's failure text is no longer true.
        self.assertIsNone(plan.failure_information)
        self.assertGreater(plan.updated_at, marked_at)

    async def settle(self, created, step=0):
        self.clock[0] += timedelta(minutes=6)
        for _ in range(3):
            await self.sweep()
            self.clock[0] += timedelta(minutes=6)
        self.assertTrue(self.child(created, step).terminal)
        self.assertEqual(1, self.child(created, step).dispatch_count)
        return self.task(created).state.value, self.plan(created).status.value


class FirstContractPlanTests(_Killed):
    async def test_a_stop_after_the_send(self):
        created = await self.first_contract()
        await self.killed(created, after="send")
        self.assertEqual(1, self.plan(created).contract_version)
        self.assertEqual(1, len(self.writes()))
        await self.assert_stays_open(created)
        self.assertEqual(("succeeded_verified", "applied"), await self.settle(created))
        self.assertEqual(1, len(self.writes()))

    async def test_a_stop_after_the_intent(self):
        created = await self.first_contract()
        await self.killed(created, after="intent")
        await self.assert_stays_open(created)
        state, plan = await self.settle(created)
        self.assertEqual("verification_mismatch", self.child(created).normalized_outcome)
        self.assertEqual(("failed_post_dispatch", "failed"), (state, plan))
        self.assertEqual([], self.writes())

    async def test_a_second_restart_after_the_restore(self):
        created = await self.first_contract()
        await self.killed(created, after="send")
        await self.assert_stays_open(created)
        self.start_again()
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, self.plan(created).status)
        await self.sweep("startup")
        self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
        self.assertEqual(1, len(self.task(created).provider_attempts))
        self.assertEqual(("succeeded_verified", "applied"), await self.settle(created))
        self.assertEqual(1, len(self.writes()))

    async def test_without_a_stored_intent_it_stays_failed(self):
        created = await self.first_contract()
        await self.killed(created, after="nothing")
        marked = self.plan(created).to_dict()
        await self.runtime.recover_once("startup")
        self.assertEqual(marked, self.plan(created).to_dict())
        self.assertEqual([], self.task(created).provider_attempts)
        await self.sweep("startup")
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertEqual([], self.writes())

    async def test_another_failure_is_not_put_back(self):
        """Only the start's own mark; any other failure text stays as stored."""

        created = await self.first_contract()
        await self.killed(created, after="intent")
        plan = self.plan(created)
        plan.failure_information = {**plan.failure_information, "reason": "synthetic"}
        self.repository.save(plan)
        await self.runtime.recover_once("startup")
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        self.assertEqual("synthetic", self.plan(created).failure_information["reason"])


class SeveralStepsTests(_Killed):
    async def test_a_stop_in_the_second_step(self):
        for after, sent in (("intent", 1), ("send", 2)):
            with self.subTest(after=after):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.create_hvac_plan()
                await self.killed(created, after=after, step=1)
                self.assertEqual(sent, len(self.writes()))
                await self.assert_stays_open(created, step=1)
                state, _plan = await self.settle(created, step=1)
                if after == "intent":
                    # The second change is not there, so the third is not sent.
                    self.assertEqual("manual_review_required", state)
                    self.assertEqual(sent, len(self.writes()))
                    self.assertIsNone(self.child(created, 2))
                    continue
                # Recovery sends an approved, never-sent step, as it did before.
                # The task now stays open, so the third step still follows.
                self.assertEqual("succeeded_verified", state)
                self.assertEqual(
                    [1, 1, 1], [self.child(created, i).dispatch_count for i in range(3)]
                )
                self.assertEqual(3, len(self.writes()))
                self.assertEqual(3, len({call[1:3] for call in self.writes()}))

    async def test_a_lost_later_child_is_a_fault(self):
        created = await self.create_hvac_plan()
        await self.killed(created, after="send", step=0)
        await self.sweep("startup")
        await self.sweep()
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        other = await self.first_contract()
        await self.approve(other)
        task_id = self.task(created).task_id
        later = self.runtime.children.declarations_for_task(task_id)[1]["child_id"]
        path = self.runtime.children._path(later)
        content = path.read_bytes()
        for how in ("missing", "damaged"):
            with self.subTest(how=how):
                path.unlink() if how == "missing" else path.write_bytes(b"not json")
                with self.assertRaises(ExecutionRecordCorrupt):
                    self.runtime.owns_post_intent_reconciliation(task_id)
                self.assertIn("recovery_pass", self.runtime._readiness_faults)
                writes = len(self.writes())
                with self.assertRaises(GovernanceError) as refused:
                    await self.service.apply(other["plan_id"], other["plan_hash"])
                self.assertEqual(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code
                )
                self.assertIsNone(self.plan(other).approval.consumed_at)
                self.assertEqual(writes, len(self.writes()))
                path.write_bytes(content)
                self.runtime._readiness_faults.clear()
        self.assertTrue(self.runtime.owns_post_intent_reconciliation(task_id))


if __name__ == "__main__":
    unittest.main()
