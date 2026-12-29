"""HAMCP-777, HAMCP-911: a damaged change of three steps, then the way back.

The process stops before one of the steps, and then the plan or the task gets
damaged. Nothing of that change goes out while the damage is there. After the
whole store is put back, every step goes out once. The gateway is synthetic.
"""

from __future__ import annotations

import shutil
from types import SimpleNamespace
import unittest

from tests import test_hamcp777_set_aside_steps as steps
from tests import test_hamcp911_interrupted_step as interrupted
from tests.test_hamcp797_restored_plans import (
    AuditLogger,
    ChangeGovernanceService,
)

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3_runtime.runtime import publish_set_aside_locks
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.task_storage import ExecutionTaskRepository


class RestoredBackupTests(interrupted._Interrupted):
    def start_with_a_survey(self):
        """A new process that looks for damaged records first."""

        root, now = self.root / "plans", self.service.now
        self.addCleanup(publish_set_aside_locks, root, None)
        self.repository, survey, _ = GovernanceRuntime._surveyed_plans(
            SimpleNamespace(
                governance_path=str(root), governance_retention_days=90), ())
        self.service = ChangeGovernanceService(
            self.repository,
            self.gateway,
            AuditLogger(str(self.audit_path), "hamcp777-synthetic-audit"),
            now=now,
            task_repository=ExecutionTaskRepository(
                root, retention_days=90, set_aside=survey.records),
        )
        self._restart_runtime()
        self.service.missing_records = self.runtime.prove_set_aside(survey)

    def put_back(self, backup):
        shutil.rmtree(self.root / "plans")
        shutil.copytree(backup, self.root / "plans")

    async def each_way_back(self, which):
        for damage in ("corrupt", "quarantined"):
            for step in range(3):
                with self.subTest(damage=damage, step=step):
                    await self.fresh()
                    created = await self.stopped_before(step)
                    task_id = self.task(created).task_id
                    name = (f"{created['plan_id']}.json" if which == "plan"
                            else f"{created['plan_id']}.{task_id}.json")
                    backup = interrupted.kept_folder(self)
                    shutil.copytree(self.root / "plans", backup)
                    (path,) = (self.root / "plans").rglob(name)
                    steps.DAMAGES[damage](path, self.root / "plans")

                    self.start_with_a_survey()
                    self.assertEqual(
                        {created["plan_id"]},
                        {step.plan_id for step in
                         self.runtime.locks.set_aside_locks().steps.values()})
                    await self.passes(interrupted.ORDERS[0])
                    with self.assertRaises(GovernanceError):
                        await self.service.apply(
                            created["plan_id"], created["plan_hash"])
                    self.assertEqual(step, len(self.sent()))

                    self.put_back(backup)
                    self.clock[0] = self.stopped_at
                    self.start_with_a_survey()
                    self.assertEqual(
                        {}, self.runtime.locks.set_aside_locks().steps)
                    await self.passes(interrupted.ORDERS[0])
                    self.assert_complete(created)

    async def stopped_before(self, step, kind="create_hvac_plan"):
        created = await super().stopped_before(step, kind)
        self.stopped_at = self.clock[0]
        return created

    async def test_a_damaged_plan(self):
        await self.each_way_back("plan")

    async def test_a_damaged_task(self):
        await self.each_way_back("task")

    async def test_after_the_approval_ended_no_step_that_is_left_goes_out(self):
        """The rule for a backup: more than 24 hours after it finished."""

        for step in range(3):
            with self.subTest(step=step):
                await self.fresh()
                created = await self.stopped_before(step)
                backup = interrupted.kept_folder(self)
                shutil.copytree(self.root / "plans", backup)
                (path,) = (self.root / "plans").rglob(f"{created['plan_id']}.json")
                path.write_text("{", encoding="utf-8")
                self.start_with_a_survey()
                self.put_back(backup)
                self.clock[0] += 24 * 3600 * interrupted.SECOND
                self.start_with_a_survey()
                await self.passes(interrupted.ORDERS[0], interrupted.SECOND)
                self.assertEqual(step, len(self.sent()))
                self.assertEqual((), tuple(self.runtime.locks.records()))


if __name__ == "__main__":
    unittest.main()
