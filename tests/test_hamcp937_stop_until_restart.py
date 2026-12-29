"""HAMCP-937: nothing more is changed after a plan is damaged while running.

Two changes are under way and a third is approved when the stored plan of the
first is damaged. Until the next start nothing more is sent. One restart sets
the first change aside and governed changes work again.

A plan that cannot be read for a while is another case: nothing is damaged,
and approved changes go through again without a restart.

The restart here uses the same parts as the start of the server: the survey
of the stored records, a task repository that leaves the set aside records
out, the proof of what was set aside, and the strict first recovery pass.
Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
import errno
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
from tests import test_hamcp937_passing_read_error as reading  # noqa: E402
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


class _RunningServer(restored._LaterSteps):
    """Changes, recovery passes and starts, as the server makes them."""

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


class StopUntilTheRestartTests(_RunningServer):
    """A second healthy plan is in the store, with one of three steps sent."""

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


class WhileAPlanCannotBeReadTests(_RunningServer):
    """HAMCP-937: a disk error on one stored plan, for some recovery passes.

    A change that has not started, or has ended, stops nobody. While the plan
    of a change that started and has not ended cannot be read, no other
    approved change goes through, once a pass has met the error. After the
    error the next pass is enough. Only a change that stopped before its send
    keeps the others waiting until its own next try, at most RETRY later.
    No new plan is created while a plan that is still open cannot be read.
    There is no restart after the error in these tests.
    """

    RETRY = timedelta(seconds=300)

    async def each(self, make, check):
        for error in reading.PASSING:
            for healthy in (False, True):
                await self.asyncTearDown()
                await self.asyncSetUp()
                with self.subTest(error=errno.errorcode[error],
                                  beside_a_healthy_plan=healthy):
                    if healthy:
                        await self.finished()
                    self.during = await self.approved("synthetic_during")
                    self.after = await self.approved("synthetic_after")
                    change = await make()
                    before = self.sent()
                    await check(change, OSError(error, "made up"))
                    self.assertEqual(before, self.sent()[:len(before)])
                    self.assertLessEqual(
                        set(Counter(self.sent()).values()), {1})

    async def assert_applied(self, change):
        self.assertEqual(
            "succeeded_verified", (await self.apply(change))["task_state"])

    async def assert_named(self, change):
        """Health answers and names the plan that cannot be read."""

        health = await self.service.async_health_summary()
        self.assertEqual("degraded", health["status"])
        self.assertEqual(
            [("change_plan", change["plan_id"])],
            [(row["kind"], row["id"]) for row in health["damaged_records"]])

    def execution_ready(self):
        return self.runtime.readiness_state()["execution_ready"]

    async def stops_nobody(self, change, error):
        with reading.unreadable(change["plan_id"], error):
            for _ in range(3):
                await self.look()
                self.assertTrue(self.execution_ready())
            await self.assert_named(change)
            await self.assert_applied(self.during)
            await self.look()
        await self.assert_named(change)
        await self.assert_applied(self.after)
        self.start_again()
        await self.look("startup", timedelta(seconds=1))
        self.assertNotIn(
            "damaged_records", await self.service.async_health_summary())

    async def stops_the_others(self, change, error, wait=timedelta(0)):
        with reading.unreadable(change["plan_id"], error):
            before = self.sent()
            for _ in range(3):
                await self.look(after=timedelta(seconds=30))
                self.assertFalse(self.execution_ready())
                with self.assertRaises(GovernanceError) as refused:
                    await self.apply(self.during)
                self.assertEqual(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                    refused.exception.code)
                self.assertIsNone(self.plan(self.during).approval.consumed_at)
            await self.assert_named(change)
            self.assertEqual(before, self.sent())
        end = self.clock[0] + wait
        await self.look(after=timedelta(seconds=30))
        while not self.execution_ready() and self.clock[0] <= end:
            await self.look(after=timedelta(seconds=30))
        self.assertTrue(self.execution_ready())
        await self.assert_applied(self.during)
        await self.assert_applied(self.after)
        for _ in range(6):
            await self.look()
        self.assertEqual(
            "succeeded_verified", self.task(change).state.value)
        await self.assert_named(change)
        self.start_again()
        self.assertNotIn(
            "damaged_records", await self.service.async_health_summary())

    async def test_a_change_that_waits_for_its_approval(self):
        await self.each(
            lambda: self.change("synthetic_unread"), self.stops_nobody)

    async def test_an_approved_change(self):
        async def check(change, error):
            with reading.unreadable(change["plan_id"], error):
                with self.assertRaises(GovernanceError) as refused:
                    await self.apply(change)
                self.assertEqual(ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                                 refused.exception.code)
            await self.stops_nobody(change, error)
            await self.assert_applied(change)

        await self.each(lambda: self.approved("synthetic_unread"), check)

    async def test_the_only_stored_plan(self):
        """Nothing else is in the store. It is applied after the error."""

        for error in reading.PASSING:
            await self.asyncTearDown()
            await self.asyncSetUp()
            with self.subTest(error=errno.errorcode[error]):
                change = await self.approved("synthetic_unread")
                with reading.unreadable(
                    change["plan_id"], OSError(error, "made up")
                ):
                    for _ in range(3):
                        await self.look()
                    await self.assert_named(change)
                await self.assert_applied(change)
                self.assertEqual({1}, set(Counter(self.sent()).values()))

    async def test_a_change_that_ended(self):
        async def make():
            change = await self.approved("synthetic_unread")
            await self.assert_applied(change)
            return change

        await self.each(make, self.stops_nobody)

    async def stopped_before_its_send(self):
        change = await self.approved("synthetic_unread")
        with (
            patch.object(self.runtime.children, "commit_dispatch_intent",
                         side_effect=SystemExit("synthetic kill")),
            self.assertRaises(SystemExit),
        ):
            await self.apply(change)
        self.start_again()
        await self.look("startup", timedelta(seconds=1))
        return change

    async def test_a_change_that_stopped_before_its_send(self):
        await self.each(
            self.stopped_before_its_send,
            lambda change, error: self.stops_the_others(
                change, error, wait=self.RETRY))

    async def test_the_wait_after_a_long_error_has_a_bound(self):
        """More than one pass, and at most RETRY, however long the error was."""

        async def check(change, error):
            with reading.unreadable(change["plan_id"], error):
                for _ in range(75):
                    await self.look(after=timedelta(seconds=30))
            self.assertFalse(self.execution_ready())
            start = self.clock[0]
            await self.look(after=timedelta(seconds=30))
            self.assertFalse(self.execution_ready())
            while not self.execution_ready() and self.clock[0] < start + self.RETRY:
                await self.look(after=timedelta(seconds=30))
            self.assertTrue(self.execution_ready())
            await self.assert_applied(self.during)

        await self.each(self.stopped_before_its_send, check)

    async def refuses_a_new_plan(self, change, error):
        with reading.unreadable(change["plan_id"], error):
            for number in range(2):
                with self.assertRaises(GovernanceError) as refused:
                    await self.change(f"synthetic_new_{number}")
                self.assertEqual(ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                                 refused.exception.code)
                await self.look(after=timedelta(seconds=30))
            await self.assert_named(change)
        await self.assert_new_plan("synthetic_later")

    async def assert_new_plan(self, name):
        created = await self.change(name)
        self.assertEqual(
            "awaiting_approval", self.plan(created).status.value)

    async def test_no_new_plan_while_a_waiting_plan_cannot_be_read(self):
        await self.each(
            lambda: self.change("synthetic_unread"), self.refuses_a_new_plan)

    async def test_no_new_plan_while_an_approved_plan_cannot_be_read(self):
        await self.each(
            lambda: self.approved("synthetic_unread"), self.refuses_a_new_plan)

    async def test_no_new_plan_while_a_sent_change_cannot_be_read(self):
        async def make():
            change = await self.change("synthetic_unread")
            await self.cut_off_after_the_send(change)
            return change

        await self.each(make, self.refuses_a_new_plan)

    async def test_a_new_plan_while_an_ended_plan_cannot_be_read(self):
        async def make():
            change = await self.approved("synthetic_unread")
            await self.assert_applied(change)
            return change

        await self.each(make, self.takes_a_new_plan)

    async def takes_a_new_plan(self, change, error):
        with reading.unreadable(change["plan_id"], error):
            await self.assert_new_plan("synthetic_new_0")
            await self.look(after=timedelta(seconds=30))
            await self.assert_new_plan("synthetic_new_1")
            await self.assert_named(change)
        await self.assert_new_plan("synthetic_later")

    async def test_a_new_plan_while_a_stopped_change_cannot_be_read(self):
        """After a restart its plan is stored as failed; its task goes on."""

        await self.each(self.stopped_before_its_send, self.takes_a_new_plan)

    async def test_a_change_that_was_sent_and_not_confirmed(self):
        async def make():
            change = await self.change("synthetic_unread")
            await self.cut_off_after_the_send(change)
            return change

        await self.each(make, self.stops_the_others)

    async def test_a_change_with_one_of_three_steps_sent(self):
        async def make():
            change = await self.create_hvac_plan()
            await self.cut_off_after_the_send(change)
            return change

        await self.each(make, self.stops_the_others)


class WhileAHeldChangeCannotBeReadTests(steps._Reload):
    """A reload that ended for a manual check and still holds its lock."""

    async def another(self):
        with patch.object(
            self, "create",
            lambda service: service.create_reload_plan(reload_target="script"),
        ):
            return await self.again(self.service)

    async def test_the_hold_stops_nobody(self):
        await self.make_ended(steps.MANUAL)
        for _ in range(4):
            await self.sweep(self.service, self.clock() + timedelta(minutes=10))
        held = self.rows(self.service)
        self.assertEqual([True], [row[-1] for row in held])
        for error in reading.PASSING:
            with self.subTest(error=errno.errorcode[error]):
                with reading.unreadable(self.plan_id, OSError(error, "made up")):
                    for _ in range(3):
                        await self.sweep(
                            self.service, self.clock() + timedelta(seconds=30))
                    self.lifecycle.mode = "success"
                    self.lifecycle.verification_status = "verified"
                    result, sends = await self.another()
                    self.assertEqual(
                        ("succeeded_verified", 1), (result["task_state"], sends))
                    self.assertEqual(held, self.rows(self.service))
                result, sends = await self.another()
                self.assertEqual(
                    ("succeeded_verified", 1), (result["task_state"], sends))
                self.assertEqual(held, self.rows(self.service))


if __name__ == "__main__":
    unittest.main()
