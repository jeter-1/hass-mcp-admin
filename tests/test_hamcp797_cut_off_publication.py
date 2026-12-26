"""HAMCP-797 (R220-01, Codex round 2): a cut-off apply that could not publish.

The application sweep runs F3 recovery, four typed recoveries, then the older
task reconciler. An apply can use its approval, store its intent and be cut
off while one of the typed recoveries waits. F3 recovery is already over in
that pass, and the publication on the way out can fail too. The older
reconciler then meets a task that names no attempt. It must not end it as
``failed_pre_dispatch``: the stored intent says that a send was allowed.

The next pass publishes the intent. The change settles from a readback, with
one attempt and no second send. An apply that stopped before its intent still
ends as ``failed_pre_dispatch``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_intent_projection as projection
from tests import test_hamcp797_parent_writers as writers

from ha_mcp_engineering import application
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.persistence import (
    ExecutionRecordCorrupt,
    ExecutionStorageError,
)
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.storage import ChangePlanStorageError
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES
from ha_mcp_engineering.governance.task_storage import ExecutionTaskStorageError

# A failed publication on the way out never replaces the cancellation.
STOPS = asyncio.CancelledError
PLANS = ("missing", "mismatched", "failed", "applied")


class _Outage:
    """Public storage refuses every write from the stop until the apply ends."""

    def __init__(self, service, store):
        self.service, self.store, self.on, self.refused = service, store, False, 0

    def __enter__(self):
        tasks, plans = self.service.task_repository, self.service.repository
        target, error = {
            "task": (tasks, ExecutionTaskStorageError),
            "plan": (plans, ChangePlanStorageError),
        }[self.store]
        save = target.save

        def refuse(*args, **kwargs):
            if self.on:
                self.refused += 1
                raise error("synthetic outage")
            return save(*args, **kwargs)

        self.patch = patch.object(target, "save", refuse)
        self.patch.start()
        return self

    def __exit__(self, *_exc):
        self.patch.stop()


class _CutOff(projection._ProductionSweep):
    async def cut_off(self, where, store="task"):
        created = await self.approved_rename(window.PORCH)
        children = self.runtime.children
        with _Outage(self.service, store) as outage:
            commit = children.commit_dispatch_intent

            def stop(*args, **kwargs):
                if where == "intent":
                    commit(*args, **kwargs)
                outage.on = True
                raise asyncio.CancelledError("synthetic stop")

            name = "record_dispatch_result" if where == "send" else "commit_dispatch_intent"
            with patch.object(children, name, stop):
                with self.assertRaises(STOPS):
                    await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = children.declarations_for_task(task.task_id)
        self.assertEqual("consumed", self.service._load(created["plan_id"]).approval.state.value)
        self.assertEqual(
            where != "before", self.record(declaration).dispatch_intent is not None
        )
        self.assertFalse(self.service._plan_locks[created["plan_id"]].locked())
        return declaration

    async def sweep_with(self, where, store="task", after=lambda: None):
        made = []

        async def typed_recovery():
            made.append(await self.cut_off(where, store))
            after()

        await self.sweep(fan=SimpleNamespace(recover_once=typed_recovery))
        (declaration,) = made
        return declaration

    def assert_open(self, declaration):
        task = self.parent(declaration)
        self.assertNotIn(task.state, TERMINAL_TASK_STATES, task.state.value)
        self.assertNotIn(
            self.service._load(task.plan_id).status.value, ("failed", "verification_failed")
        )

    async def case(self, where, store):
        sends = {"intent": 0, "send": 1}[where]
        declaration = await self.sweep_with(where, store)
        self.assert_open(declaration)
        await self.sweep()
        self.assert_published(declaration, response=False)
        task = await self.settles(
            declaration, "succeeded_verified" if sends else "verification_mismatch"
        )
        self.assertIn(task.state, TERMINAL_TASK_STATES)
        self.assertEqual(sends, len(self.ws.writes()))
        self.assertEqual((), self.runtime.locks.records())


for _name in dir(_CutOff):
    if _name.startswith("test_"):
        setattr(_CutOff, _name, None)


class CutOffPublicationTests(_CutOff):
    async def test_after_the_intent(self):
        await self.case("intent", "task")

    async def test_after_the_send(self):
        await self.case("send", "task")

    async def test_after_the_intent_with_a_failed_plan_write(self):
        await self.case("intent", "plan")

    async def test_after_the_send_with_a_failed_plan_write(self):
        await self.case("send", "plan")

    async def with_plan(self, where, plan):
        """The plan is gone, does not match or is marked failed by a start."""

        sends = {"intent": 0, "send": 1}[where]

        def damage():
            task = self.service.task_repository.list_nonterminal()[0]
            if plan == "missing":
                (path,) = (self.root / "plans").rglob(f"{task.plan_id}.json")
                path.unlink()
            elif plan == "mismatched":
                other = patch.object(self.service, "_task_target", return_value="other")
                other.start()
                self.addCleanup(other.stop)
            elif plan == "applied":
                self.applied_is_checked = False
                stored = self.service._load(task.plan_id)
                stored.status = PlanStatus.APPLIED
                self.service.repository.save(stored)
            else:
                stored = self.service._load(task.plan_id)
                stored.status = PlanStatus.FAILED
                stored.execution_outcome = "not_applied"
                self.service.repository.save(stored)

        declaration = await self.sweep_with(where, after=damage)
        task = self.parent(declaration)
        self.assertNotIn(task.state, TERMINAL_TASK_STATES, task.state.value)
        if plan == "applied":
            await self.forced_applied(declaration, sends)
            return
        if plan == "failed":
            await self.sweep()
            self.assert_published(declaration, response=False)
            await self.settles(
                declaration, "succeeded_verified" if sends else "verification_mismatch"
            )
        else:
            for _ in range(3):
                await self.sweep()
            task = self.parent(declaration)
            self.assertEqual("manual_review_required", task.state.value)
            self.assertEqual(1, len(task.provider_attempts))
            self.assertIs(False, task.provider_attempts[0]["response_received"])
        self.assertEqual(1, self.record(declaration).dispatch_count)
        self.assertEqual(sends, len(self.ws.writes()))

    async def forced_applied(self, declaration, sends):
        """HAMCP-881, HAMCP-886: a plan that says ``applied`` too early.

        F3's own order does not reach this state. The older reconciler leaves
        the task to F3, which ends it by what the child proves.
        """

        seen = []
        for _ in range(5):
            await self.sweep()
            task = self.parent(declaration)
            record = self.record(declaration)
            seen.append((task.state.value, record.normalized_outcome))
            if not record.terminal:
                self.assertNotIn(task.state, TERMINAL_TASK_STATES, seen)
            self.assertIs(
                True,
                self.runtime.dispatch_facts_for_task(task).provider_dispatch_occurred,
            )
            self.assertEqual(1, len(task.provider_attempts))
            self.assertEqual(1, record.dispatch_count)
            self.assertEqual(sends, len(self.ws.writes()))
            self.clock[0] += window.timedelta(minutes=6)
        self.assertEqual(
            ("succeeded_verified", "succeeded_verified")
            if sends
            else ("failed_post_dispatch", "verification_mismatch"),
            seen[-1],
        )
        self.assertEqual(
            "applied" if sends else "failed",
            self.service._load(task.plan_id).status.value,
        )

    async def test_an_early_applied_plan_still_ends_at_the_deadline(self):
        """F3 never settles the child here; the task's own limit still holds."""

        declaration = await self.sweep_with("send")
        await self.sweep()
        task = self.parent(declaration)
        stored = self.service._load(task.plan_id)
        stored.status = PlanStatus.APPLIED
        self.service.repository.save(stored)
        before = await self.service.reconcile_execution_tasks()
        self.assertEqual((1, 0), (before["pending"], before["completed"]))
        self.assertNotIn(self.parent(declaration).state, TERMINAL_TASK_STATES)
        self.clock[0] += window.timedelta(hours=25)
        after = await self.service.reconcile_execution_tasks()
        self.assertEqual((1, 0), (after["manual_review_required"], after["completed"]))
        ended = self.parent(declaration)
        self.assertEqual("manual_review_required", ended.state.value)
        self.assertEqual(
            "maximum_post_dispatch_deadline_exceeded", ended.manual_review_reason
        )
        self.assertEqual("applied", self.service._load(task.plan_id).status.value)
        # What a user sees: health and the task list both name it.
        health = self.service.task_repository.health()
        self.assertEqual(1, health["manual_review_count"])
        self.assertEqual(1, len(self.ws.writes()))

    async def test_an_early_applied_plan_with_an_unreadable_child_stays_open(self):
        declaration = await self.sweep_with("send")
        await self.sweep()
        stored = self.service._load(self.parent(declaration).plan_id)
        stored.status = PlanStatus.APPLIED
        self.service.repository.save(stored)
        for name in ("get", "declarations_for_task"):
            with patch.object(self.runtime.children, name, side_effect=OSError("x")):
                result = await self.service.reconcile_execution_tasks()
            self.assertEqual((1, 0), (result["pending"], result["completed"]))
            self.assertNotIn(self.parent(declaration).state, TERMINAL_TASK_STATES)

    async def unreadable(self, name, error):
        broken = patch.object(self.runtime.children, name, side_effect=error)
        self.addCleanup(broken.stop)
        declaration = await self.sweep_with("send", after=broken.start)
        broken.stop()
        self.assert_open(declaration)
        await self.sweep()
        self.assert_published(declaration, response=False)

    async def test_an_unreadable_child_is_not_called_unsent(self):
        await self.unreadable("get", GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR))

    async def test_an_unreadable_manifest_is_not_called_unsent(self):
        await self.unreadable("declarations_for_task", OSError("synthetic"))

    async def long_unreadable(self, where):
        """No time limit ends it: health and new changes are refused instead."""

        kept = []

        def damage():
            (path,) = (self.root / "plans").rglob("*.child.json")
            kept.append((path, path.read_bytes()))
            path.write_bytes(b"not json")

        declaration = await self.sweep_with(where, after=damage)
        for _ in range(4):
            self.clock[0] += window.timedelta(hours=8)
            with self.assertRaises(Exception):
                await self.sweep()
            task = self.parent(declaration)
            self.assertNotIn(task.state, TERMINAL_TASK_STATES, task.state.value)
            self.assertIsNone(task.maximum_post_dispatch_deadline)
        with self.assertRaises(Exception):
            await self.runtime.async_health()
        self.assertFalse(self.runtime.readiness_state()["execution_ready"])
        ((path, content),) = kept
        path.write_bytes(content)
        await self.sweep()
        task = self.parent(declaration)
        self.assertEqual(1, len(task.provider_attempts))
        return task

    async def test_an_unreadable_child_that_was_sent_is_confirmed_when_read(self):
        # The change did land, and one read of the current name shows it.
        task = await self.long_unreadable("send")
        self.assertEqual("succeeded_verified", task.state.value)
        self.assertEqual(1, len(self.ws.writes()))

    async def test_an_unreadable_child_that_never_landed_is_failed_when_read(self):
        task = await self.long_unreadable("intent")
        self.assertEqual("failed_post_dispatch", task.state.value)
        self.assertEqual([], self.ws.writes())

    async def lost_child(self, where, *, same_pass):
        """The task still names its child, but the child's file is gone."""

        def lose():
            (path,) = (self.root / "plans").rglob("*.child.json")
            path.unlink()

        declaration = await self.sweep_with(
            where, after=lose if same_pass else lambda: None
        )
        ends = [self.parent(declaration).state.value]
        if not same_pass:
            lose()
        for _ in range(3):
            try:
                await self.sweep()
                error = "none"
            except Exception as exc:
                error = type(exc).__name__
            ends.append(f"{self.parent(declaration).state.value} ({error})")
        task = self.parent(declaration)
        self.assertNotEqual(projection.FALSE_END, task.state.value, ends)
        self.assertNotIn(task.state, TERMINAL_TASK_STATES, ends)
        self.assertEqual({"intent": 0, "send": 1}[where], len(self.ws.writes()))

    async def test_a_child_file_lost_later_after_the_intent(self):
        await self.lost_child("intent", same_pass=False)

    async def test_a_child_file_lost_later_after_the_send(self):
        await self.lost_child("send", same_pass=False)

    async def test_a_child_file_lost_in_the_same_pass_after_the_intent(self):
        await self.lost_child("intent", same_pass=True)

    async def test_a_child_file_lost_in_the_same_pass_after_the_send(self):
        await self.lost_child("send", same_pass=True)

    async def test_a_stop_before_the_intent_still_ends_as_unsent(self):
        declaration = await self.sweep_with("before")
        self.assertEqual(projection.FALSE_END, self.parent(declaration).state.value)
        for _ in range(3):
            self.clock[0] += window.timedelta(minutes=6)
            await self.sweep()
        task = self.parent(declaration)
        self.assertEqual(projection.FALSE_END, task.state.value)
        self.assertEqual([], task.provider_attempts)
        self.assertIsNone(task.dispatched_at)
        self.assertEqual("cancelled_pre_dispatch", self.record(declaration).normalized_outcome)
        self.assertEqual([], self.ws.writes())
        self.assertEqual((), self.runtime.locks.records())


def _plan_case(where, plan):
    async def test(self):
        await self.with_plan(where, plan)

    return test


for _where in ("intent", "send"):
    for _plan in PLANS:
        setattr(
            CutOffPublicationTests,
            f"test_after_the_{_where}_with_the_plan_{_plan}",
            _plan_case(_where, _plan),
        )


class LostRecordTests(_CutOff):
    """The child's file or the task's manifest is gone; it may come back.

    Both are written before anything can be sent, so a missing one proves
    nothing. The task waits for the file. It is never called unsent, and it is
    never given up for a missing reader.
    """

    FILES = {"child": "*.child.json", "manifest": "*.manifest.json"}

    def lose(self, lost):
        (path,) = (self.root / "plans").rglob(self.FILES[lost])
        content = path.read_bytes()
        path.unlink()
        return lambda: path.write_bytes(content)

    async def short_sweep(self):
        """A pass whose F3 step has no time left before it reaches the task."""

        ticks = iter([0.0])
        with patch.object(
            self.runtime, "_recovery_monotonic", lambda: next(ticks, 3600.0)
        ):
            await self.sweep()

    async def comes_back(self, declaration, restore, where):
        self.assert_open(declaration)
        restore()
        await self.sweep()
        self.assert_published(declaration, response=False)
        sends = {"intent": 0, "send": 1}[where]
        await self.settles(
            declaration, "succeeded_verified" if sends else "verification_mismatch"
        )
        self.assertEqual(sends, len(self.ws.writes()))
        self.assertEqual((), self.runtime.locks.records())

    async def in_the_gap(self, lost, where):
        kept = []
        declaration = await self.sweep_with(
            where, after=lambda: kept.append(self.lose(lost))
        )
        await self.comes_back(declaration, kept[0], where)

    async def not_reached(self, lost, where):
        await self.sweep()  # The first pass checks every file by itself.
        declaration = await self.sweep_with(where)
        self.assert_open(declaration)
        restore = self.lose(lost)
        # The publication step reads the task first, so even this pass stops.
        with self.assertRaises(ExecutionRecordCorrupt):
            await self.short_sweep()
        self.assert_open(declaration)
        # Reached without that step, the older reconciler still waits.
        await self.service.reconcile_execution_tasks(trigger="periodic")
        await self.comes_back(declaration, restore, where)

    async def published(self, lost):
        """A task that names its attempt has no reader without the file."""

        declaration = await self.sweep_with("send")
        await self.sweep()
        self.assert_published(declaration, response=False)
        self.assert_open(declaration)
        kept = []

        async def typed_recovery():
            kept.append(self.lose(lost))

        await self.sweep(fan=SimpleNamespace(recover_once=typed_recovery))
        await self.comes_back(declaration, kept[0], "send")

    async def ends_as_unsent(self, task_id):
        """The approval was not used, so the task ends when that runs out."""

        self.clock[0] += window.timedelta(hours=25)
        await self.sweep()
        task = self.service.task_repository.get(task_id)
        self.assertEqual(projection.FALSE_END, task.state.value)
        self.assertEqual([], task.provider_attempts)
        self.assertEqual([], self.ws.writes())

    async def never_claimed(self, *, hours):
        made = []

        async def typed_recovery():
            created = await self.approved_rename(window.PORCH)
            stop = asyncio.CancelledError("synthetic stop")
            with patch.object(self.runtime.children, "claim", side_effect=stop):
                with self.assertRaises(STOPS):
                    await self.apply(created)
            task = self.service.task_repository.get_for_plan(created["plan_id"])
            made.extend(self.runtime.children.declarations_for_task(task.task_id))
            self.assertIsNone(self.record(made[0]))
            self.assertTrue(self.runtime.children._path(made[0]["child_id"]).exists())
            self.assertNotIn(task.state, TERMINAL_TASK_STATES)
            self.clock[0] += window.timedelta(hours=hours)

        await self.sweep(fan=SimpleNamespace(recover_once=typed_recovery))
        return made[0]

    async def test_a_child_that_was_never_claimed_still_ends_as_unsent(self):
        declaration = await self.never_claimed(hours=0)
        await self.ends_as_unsent(declaration["public_task_id"])

    async def test_a_child_that_was_never_claimed_ends_in_the_same_pass(self):
        """Its file is there and holds no record: that is not a lost file."""

        declaration = await self.never_claimed(hours=25)
        self.assertIsNone(self.record(declaration))
        self.assertFalse(
            self.runtime.owns_post_intent_reconciliation(declaration["public_task_id"])
        )
        task = self.parent(declaration)
        self.assertEqual(projection.FALSE_END, task.state.value)
        self.assertEqual([], task.provider_attempts)
        self.assertEqual([], self.ws.writes())

    async def test_a_setup_that_was_cut_off_ends_as_unsent_after_a_start(self):
        """No manifest yet: the start finishes the setup, then it is unsent."""

        made, children = [], self.runtime.children
        write = children._atomic_write

        def refuse(path, value):
            if path.name.endswith(".manifest.json"):
                raise ExecutionStorageError("synthetic outage")
            return write(path, value)

        async def typed_recovery():
            created = await self.approved_rename(window.PORCH)
            with patch.object(children, "_atomic_write", refuse):
                with self.assertRaises((GovernanceError, ExecutionStorageError)):
                    await self.apply(created)
            made.append(self.service.task_repository.get_for_plan(created["plan_id"]))

        await self.sweep(fan=SimpleNamespace(recover_once=typed_recovery))
        self.assertTrue(children.recover_initialization(self.service.task_repository))
        await self.ends_as_unsent(made[0].task_id)


def _lost_case(name, *args):
    async def test(self):
        await getattr(self, name)(*args)

    return test


for _lost in LostRecordTests.FILES:
    setattr(
        LostRecordTests,
        f"test_a_published_task_with_its_{_lost}_lost",
        _lost_case("published", _lost),
    )
    for _where in ("intent", "send"):
        for _name in ("in_the_gap", "not_reached"):
            setattr(
                LostRecordTests,
                f"test_{_lost}_lost_{_name}_after_the_{_where}",
                _lost_case(_name, _lost, _where),
            )


class CutOffOperationTests(writers._Parents):
    """The same gap for a reload and for the three restart-type plans.

    ``reconcile_operational_plans`` runs last in the pass and has its own exit
    for restarts, so those cases also need the owner check there.
    """

    async def cut_off_operation(self, create):
        self.lifecycle.mode = "ambiguous"
        plan = await self._grant(await create())
        children = self.runtime.children
        commit = children.commit_dispatch_intent
        with _Outage(self.service, "task") as outage:

            def stop(*args, **kwargs):
                commit(*args, **kwargs)
                outage.on = True
                raise asyncio.CancelledError("synthetic stop")

            with patch.object(children, "commit_dispatch_intent", stop):
                with self.assertRaises(STOPS):
                    await self.service.apply(plan["plan_id"], plan["plan_hash"])
        return self.service.task_repository.get_for_plan(plan["plan_id"]).task_id

    async def sweep(self, fan=None):
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service),
            FAN_OPERATIONS=SimpleNamespace(service=fan),
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await projection.production_pass(
                "periodic", strict=True, gap=fan is not None)
        projection.assert_applied_means_done(self, self.service)

    async def case(self, create):
        made = []

        async def typed_recovery():
            made.append(await self.cut_off_operation(create))

        await self.sweep(SimpleNamespace(recover_once=typed_recovery))
        (task_id,) = made
        self.assertNotIn(self.task(task_id).state, TERMINAL_TASK_STATES)
        self.clock.advance(seconds=30)
        await self.sweep()
        task = self.task(task_id)
        self.assertNotIn(task.state, TERMINAL_TASK_STATES)
        self.assertEqual(1, len(task.provider_attempts))
        self.assertIs(False, task.provider_attempts[0]["response_received"])
        self.assertEqual(0, self.lifecycle.dispatch_count)

    async def test_a_reload(self):
        await self.case(self.reload)

    async def test_a_core_restart(self):
        await self.case(self.core_restart)

    async def test_an_addon_restart(self):
        await self.case(
            lambda: self.service.create_addon_restart_plan(addon_slug="local_test_addon")
        )


for _name in dir(writers._Parents):
    if _name.startswith("test_"):
        setattr(CutOffOperationTests, _name, None)


if __name__ == "__main__":
    unittest.main()
