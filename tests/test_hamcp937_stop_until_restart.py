"""HAMCP-937: nothing more is changed after a plan is damaged while running.

Two changes are under way and a third is approved when the stored plan of the
first is damaged. Until the next start nothing more is sent. One restart sets
the first change aside and governed changes work again.

The restart here uses the same parts as the start of the server: the survey
of the stored records, a task repository that leaves the set aside records
out, the proof of what was set aside, and the strict first recovery pass.
Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp777_set_aside_steps as steps  # noqa: E402
from tests import test_hamcp797_restored_plans as restored  # noqa: E402
from tests.test_hamcp797_intent_projection import stop_the_pass  # noqa: E402

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    publish_set_aside_locks,
)
from ha_mcp_engineering.governance.runtime import GovernanceRuntime  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    STORAGE_REFUSAL_NEXT_STEP,
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskRepository,
)

DONE = ("succeeded_verified", 1)


class StopUntilTheRestartTests(restored._LaterSteps):
    """A second healthy plan is in the store, with one of three steps sent."""

    def start_again(self):
        """What ``GovernanceRuntime.configure`` does, with these gateways."""

        root = str(self.root / "plans")
        self.addCleanup(publish_set_aside_locks, root, None)
        settings = SimpleNamespace(
            governance_path=root, governance_retention_days=90)
        self.repository, survey, _restored = GovernanceRuntime._surveyed_plans(
            settings, ())
        self.service = ChangeGovernanceService(
            self.repository,
            self.gateway,
            AuditLogger(str(self.audit_path), "hamcp937-synthetic-audit"),
            now=self.service.now,
            task_repository=ExecutionTaskRepository(
                self.root / "plans", retention_days=90,
                set_aside=survey.records),
        )
        self._restart_runtime()
        self.service.missing_records = self.runtime.prove_set_aside(survey)
        self.set_aside = set(survey.records.plan_ids)

    async def look(self, trigger="periodic", after=timedelta(minutes=1)):
        """One recovery pass, as the running server makes it."""

        self.clock[0] += after
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(
                service=self.service, restricted=False, restrict=stop_the_pass),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass(
                trigger, strict=trigger == "startup")

    async def change(self, name):
        """A change of one step: a new automation."""

        return await self.service.create_configuration_plan(
            title="Synthetic change",
            description="Synthetic damage fixture",
            operations=[{
                "operation_id": "u1",
                "resource_type": "automation",
                "action": "create",
                "target_id": name,
                "depends_on": [],
                "proposed_config": {
                    "id": name,
                    "alias": f"Synthetic {name}",
                    "description": "Synthetic",
                    "triggers": [{"trigger": "time", "at": "07:00:00"}],
                    "conditions": [],
                    "actions": [{"delay": "00:00:01"}],
                    "mode": "single",
                },
            }],
        )

    async def approved(self, name):
        created = await self.change(name)
        await self.approve(created)
        return created

    async def apply(self, created):
        return await self.service.apply(created["plan_id"], created["plan_hash"])

    async def cut_off_after_the_send(self, created):
        await self.killed(created, after="send")
        await self.look("startup", timedelta(seconds=1))
        restored.shutil.rmtree(self.root.with_name(self.root.name + "-killed"))

    async def finished(self):
        """A change that ended well: its plan file, whole."""

        created = await self.approved("synthetic_old")
        self.assertEqual(
            "succeeded_verified", (await self.apply(created))["task_state"])
        return created["plan_id"], self.file(created["plan_id"]).read_bytes()

    def file(self, plan_id):
        return self.root / "plans" / f"{plan_id}.json"

    async def under_way(self):
        """Two changes sent and not yet confirmed, one approved, none damaged."""

        self.first = await self.change("synthetic_first")
        await self.cut_off_after_the_send(self.first)
        self.second = await self.create_hvac_plan()
        await self.cut_off_after_the_send(self.second)
        self.new = await self.approved("synthetic_new")
        self.before = [("automation", "synthetic_first"), self.HELPER]
        self.assertEqual(self.before, self.sent()[-2:])
        self.assertEqual([(None, 1), None, None], self.outcomes(self.second))
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        self.sent_before = self.sent()

    async def assert_told(self, other_id, *, in_store):
        """Health names the damaged plan. Nothing answers under a wrong id."""

        first = self.first["plan_id"]
        health = await self.service.async_health_summary()
        self.assertEqual("degraded", health["status"])
        self.assertEqual("degraded", health["storage_status"])
        self.assertEqual(
            [{"kind": "change_plan", "id": first, "state": "unusable"}],
            [row for row in health["damaged_records"]
             if row["kind"] == "change_plan"])
        self.assertEqual(
            STORAGE_REFUSAL_NEXT_STEP, health["damaged_records_next_step"])
        listed = [
            plan["plan_id"] for plan in self.service.list_plans()["plans"]]
        self.assertNotIn(first, listed)
        self.assertIn(self.second["plan_id"], listed)
        with self.assertRaises(GovernanceError):
            self.service.get_plan(first)
        if other_id is None:
            return
        self.assertEqual(int(in_store), listed.count(other_id))
        self.assertNotIn(other_id, str(health))
        if in_store:
            self.assertEqual(
                other_id, self.service.get_plan(other_id)["plan_id"])
        else:
            with self.assertRaises(GovernanceError):
                self.service.get_plan(other_id)

    async def assert_no_change_until_the_restart(
        self, damage, second, *, other_id=None, other_file=None
    ):
        """``second``: the steps of the second change, before and after."""

        def other_plan_untouched():
            if other_id is None:
                return
            if other_file is None:
                self.assertEqual([], list(self.root.rglob(f"*{other_id}*")))
            else:
                self.assertEqual(other_file, self.file(other_id).read_bytes())

        while_running, after_the_restart, task_state = second
        told = {"in_store": other_file is not None}
        damage(self.file(self.first["plan_id"]), self.root)

        # The server runs on.
        for turn in range(12):
            await self.look()
            self.assertFalse(self.runtime.readiness_state()["execution_ready"])
            self.assertEqual(self.sent_before, self.sent())
            other_plan_untouched()
            if turn in (1, 11):
                with self.assertRaises(GovernanceError) as refused:
                    await self.apply(self.new)
                self.assertEqual(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                    refused.exception.code)
                self.assertIsNone(self.plan(self.new).approval.consumed_at)
                self.assertEqual(self.sent_before, self.sent())
                await self.assert_told(other_id, **told)
        self.assertEqual(while_running, self.outcomes(self.second))

        # One restart.
        self.start_again()
        self.assertEqual({self.first["plan_id"]}, self.set_aside)
        await self.look("startup", timedelta(seconds=1))
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        for _ in range(4):
            await self.look()
        self.assertEqual(after_the_restart, self.outcomes(self.second))
        self.assertEqual(task_state, self.task(self.second).state.value)
        self.assertEqual(
            "succeeded_verified", (await self.apply(self.new))["task_state"])
        await self.assert_told(other_id, **told)
        other_plan_untouched()

        # More than a day after the send.
        sent = self.sent()
        for hours in (25, 1):
            await self.look(after=timedelta(hours=hours))
        self.assertEqual(sent, self.sent())
        self.assertEqual({1}, set(Counter(sent).values()))
        self.assertIn(("automation", "synthetic_new"), sent)
        self.assertEqual(after_the_restart, self.outcomes(self.second))
        other_plan_untouched()

    # The pass ends before it reads the second change. That waits, and goes on
    # after the restart.
    WAITS = ([(None, 1), None, None], [DONE] * 3, "succeeded_verified")
    # The second change is read. Its first step is confirmed, and its next
    # step is refused before its send, so it ends.
    ENDS = (
        [DONE, ("lock_conflict", 0), None],
        [DONE, ("lock_conflict", 0), None],
        "manual_review_required",
    )

    async def test_the_file_holds_no_record_at_all(self):
        await self.under_way()
        await self.assert_no_change_until_the_restart(steps._corrupt, self.WAITS)

    async def test_the_file_names_another_id(self):
        await self.under_way()
        _own, other_id = steps._other_id(self.file(self.first["plan_id"]))
        await self.assert_no_change_until_the_restart(
            steps._foreign, self.ENDS, other_id=other_id)

    async def test_the_file_holds_a_finished_plan_of_the_store(self):
        other_id, record = await self.finished()
        await self.under_way()
        self.assertEqual(record, self.file(other_id).read_bytes())
        await self.assert_no_change_until_the_restart(
            lambda path, _root: path.write_bytes(record), self.ENDS,
            other_id=other_id, other_file=record)

    async def test_the_file_holds_a_plan_that_is_not_in_the_store(self):
        other_id, record = await self.finished()
        await self.asyncTearDown()
        await self.asyncSetUp()
        await self.under_way()
        self.assertFalse(self.file(other_id).exists())
        await self.assert_no_change_until_the_restart(
            lambda path, _root: path.write_bytes(record), self.ENDS,
            other_id=other_id)


if __name__ == "__main__":
    unittest.main()
