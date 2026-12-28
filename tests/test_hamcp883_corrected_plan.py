"""HAMCP-883: a finished change whose plan the start marked as failed.

F3 stores the finished task first and its plan second. A stop in between left
the plan "failed" for good, although every step was sent and verified. The next
start corrects such a plan from its own task and step records, writes one audit
event before that, reads no provider and sends nothing. Any doubt leaves the
plan as stored, byte for byte.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import re
import unittest
from unittest.mock import patch

from tests import test_beta37_exact_helper_state as helper_state
from tests import test_hamcp797_restored_plans as restored

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.f3_runtime.repository import ExecutionRecordCorrupt
from ha_mcp_engineering.governance.models import (
    ApprovalState,
    PlanStatus,
    StepExecutionStatus,
)
from ha_mcp_engineering.governance.task_models import ExecutionTaskState

EVENT = "f3_plan_result_corrected"
# Names of one run and its moments: no result of the change.
RUN_ONLY = (
    "_hash", "challenge_id", "target_id", "updated_at", "requested_at",
    "expires_at", "created_at", "consumed_at", "decided_at", "applied_at",
    "approved_at", "started_at", "completed_at", "plan_id", "task_id", "events",
)
MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S*")
# What the start may find for such a plan: contract 2 with three steps, and 1.
KINDS = ("create_hvac_plan", "first_contract")
OTHER = {"error_code": "configuration_conflict", "reason": "synthetic"}


def _last_step(**values):
    def change(plan):
        for name, value in values.items():
            setattr(plan.operations[-1], name, value)

    return change


def _as_f3_ends_it(plan):
    """A failed step, and no text on the plan itself."""

    plan.failure_information = None
    plan.execution_outcome = "failed_post_dispatch"
    for operation in plan.operations:
        operation.execution_status = StepExecutionStatus.PENDING
        operation.execution_receipt = None
    plan.operations[0].execution_status = StepExecutionStatus.FAILED


# Each of these says that the plan failed, and that it was not the start.
REALLY_FAILED = {
    "another text": lambda plan: setattr(plan, "failure_information", dict(OTHER)),
    "one more detail": lambda plan: plan.failure_information.update(detail="x"),
    "no text": lambda plan: setattr(plan, "failure_information", None),
    "another outcome": lambda plan: setattr(
        plan, "execution_outcome", "partial_failure"
    ),
    "as F3 ends it": _as_f3_ends_it,
    "a step with a text": _last_step(failure_information=dict(OTHER)),
    "a step with another receipt": _last_step(
        execution_receipt={"write_attempted": True, "reason": "synthetic"}
    ),
    "a waiting step with a receipt": _last_step(
        execution_status=StepExecutionStatus.PENDING,
        execution_receipt={"write_attempted": True, "reason": "synthetic"},
    ),
    "a failed step": _last_step(
        execution_status=StepExecutionStatus.FAILED, execution_receipt=None
    ),
}


def result_of(value):
    """A stored plan without the names and moments of its own run."""

    if isinstance(value, dict):
        return {
            key: result_of(item)
            for key, item in value.items()
            if not key.endswith(RUN_ONLY)
        }
    if isinstance(value, list):
        return [result_of(item) for item in value]
    if isinstance(value, str) and MOMENT.fullmatch(value):
        return "a moment"
    return value


def killed_at_the_applied_plan(repository):
    """The process dies right before it stores the plan as applied."""

    save, dead = repository.save, []

    def die(plan, *args, **kwargs):
        if dead or plan.status is PlanStatus.APPLIED:
            dead.append(plan.plan_id)
            raise SystemExit("synthetic kill")
        return save(plan, *args, **kwargs)

    return patch.object(repository, "save", die)


def corrections(path):
    if not path.exists():
        return []
    events = [json.loads(line) for line in path.read_text().splitlines() if EVENT in line]
    return [(item["plan_status_before"], item["plan_status_after"]) for item in events]


class _WouldCorrect(Exception):
    pass


def would_correct(runtime, task_id) -> bool:
    """Whether the correction gets as far as writing the task's result."""

    with patch.object(runtime, "_project_locked", side_effect=_WouldCorrect):
        try:
            runtime._correct_verified_plan(task_id)
        except _WouldCorrect:
            return True
    return False


class _Finished(restored._LaterSteps):
    async def fresh(self):
        await self.asyncTearDown()
        await self.asyncSetUp()

    async def each_kind(self):
        for kind in KINDS:
            await self.fresh()
            yield kind

    async def finished(self, kind, *, restart=True):
        """Every step is verified and the task has ended; the plan says failed."""

        created = await getattr(self, kind)()
        await self.approve(created)
        with killed_at_the_applied_plan(self.repository):
            with self.assertRaises(SystemExit):
                await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual("succeeded_verified", self.task(created).state.value)
        if restart:
            self.start_again()
            self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
        return created

    async def uninterrupted(self, kind):
        created = await getattr(self, kind)()
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        return result_of(self.plan(created).to_dict())

    def file(self, created):
        paths = self.repository._read_paths(created["plan_id"])
        return next(path for path in paths if path.exists())

    def events(self):
        return corrections(self.audit_path)

    async def assert_left_alone(self, created, *, start_refused=False):
        """One start: the plan keeps every byte and nothing was sent."""

        stored, calls = self.file(created).read_bytes(), len(self.gateway.calls)
        if start_refused:
            with self.assertRaises(ExecutionRecordCorrupt):
                await self.runtime.recover_once("startup")
            # Also when a later start gets past that record.
            await self.runtime._correct_verified_plans()
        else:
            await self.runtime.recover_once("startup")
        self.assertEqual(stored, self.file(created).read_bytes())
        self.assertEqual([], self.events())
        self.assertEqual(calls, len(self.gateway.calls))


class CorrectedPlanTests(_Finished):
    async def test_it_equals_the_plan_of_an_uninterrupted_change(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                expected = await self.uninterrupted(kind)
                await self.fresh()
                created = await self.finished(kind)
                calls, task = len(self.gateway.calls), self.task(created).to_dict()
                await self.runtime.recover_once("startup")
                plan = self.plan(created)
                self.assertEqual(PlanStatus.APPLIED, plan.status)
                self.assertEqual(expected, result_of(plan.to_dict()))
                self.assertEqual([("failed", "applied")], self.events())
                # No provider is read, nothing is sent, the task stays as it is.
                self.assertEqual(calls, len(self.gateway.calls))
                self.assertEqual(task, self.task(created).to_dict())
                self.assertEqual({}, self.runtime._readiness_faults)
                # The next start has nothing left to do.
                stored = self.file(created).read_bytes()
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual(stored, self.file(created).read_bytes())
                self.assertEqual(1, len(self.events()))

    async def test_only_the_start_looks(self):
        created = await self.finished("first_contract")
        self.runtime._startup_complete = True
        await self.assert_left_alone(created)
        self.runtime._startup_complete = False
        stored = self.file(created).read_bytes()
        await self.runtime.recover_once("periodic")
        self.assertEqual(stored, self.file(created).read_bytes())

    async def test_another_apply_sends_nothing(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                created = await self.finished(kind)
                await self.runtime.recover_once("startup")
                sent = self.sent()
                try:
                    await self.service.apply(created["plan_id"], created["plan_hash"])
                except GovernanceError:
                    pass
                self.assertEqual(sent, self.sent())
                self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)

    async def test_its_undo_needs_its_own_approval(self):
        created = await self.finished("create_hvac_plan")
        await self.runtime.recover_once("startup")
        sent = len(self.sent())
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"]
        )
        undo = {"plan_id": undo["rollback_plan_id"], "plan_hash": undo["plan_hash"]}
        with self.assertRaises(GovernanceError):
            await self.service.apply(undo["plan_id"], undo["plan_hash"])
        self.assertEqual(sent, len(self.sent()))
        await self.approve(undo)
        await self.service.apply(undo["plan_id"], undo["plan_hash"])
        self.assertEqual("succeeded_verified", self.task(undo).state.value)
        self.assertEqual(sent + 2, len(self.sent()))

    async def test_a_plan_read_after_its_expiry_is_corrected_too(self):
        """The audit was refused at first; a read then marks the old plan."""

        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                expected = await self.uninterrupted(kind)
                await self.fresh()
                created = await self.finished(kind)
                calls = len(self.gateway.calls)
                with self.audit_refuses():
                    await self.runtime.recover_once("startup")
                self.clock[0] += timedelta(hours=30)
                self.service.get_plan(created["plan_id"])
                self.service.health_summary()
                before = self.plan(created).status.value
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual([(before, "applied")], self.events())
                self.assertEqual(expected, result_of(self.plan(created).to_dict()))
                public = self.service.get_plan(created["plan_id"])
                self.assertEqual("applied", public["status"])
                self.assertEqual(calls, len(self.gateway.calls))

    async def test_a_used_approval_that_a_read_marked_as_expired(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                expected = await self.uninterrupted(kind)
                await self.fresh()
                created = await self.finished(kind)
                plan = self.plan(created)
                self.assertIsNotNone(plan.approval.consumed_at)
                # What ``_expire_if_needed`` writes.
                plan.status = PlanStatus.EXPIRED
                plan.approval.state = ApprovalState.EXPIRED
                if plan.approval.elevated_risk_acknowledgement is not None:
                    plan.approval.elevated_risk_acknowledgement.state = (
                        ApprovalState.EXPIRED
                    )
                plan.approval.bundle_state = "expired"
                self.repository.save(plan)
                await self.runtime.recover_once("startup")
                plan = self.plan(created)
                self.assertEqual([("expired", "applied")], self.events())
                self.assertEqual(ApprovalState.CONSUMED, plan.approval.state)
                self.assertEqual("consumed", plan.approval.bundle_state)
                self.assertEqual(expected, result_of(plan.to_dict()))

    def audit_refuses(self):
        write = self.service.audit.write_batch

        def refuse(events, *args, **kwargs):
            if any(item.get("event") == EVENT for item in events):
                return 0
            return write(events, *args, **kwargs)

        return patch.object(self.service.audit, "write_batch", refuse)

    async def test_without_its_audit_event_nothing_changes(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                created = await self.finished(kind)
                with self.audit_refuses():
                    await self.assert_left_alone(created)
                self.start_again()
                self.service.audit.enabled = False
                await self.assert_left_alone(created)
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
                self.assertEqual(1, len(self.events()))

    async def test_without_the_events_of_its_steps_nothing_changes(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                created = await self.finished(kind)
                with patch.object(
                    self.runtime, "_audit_record_events", return_value=False
                ) as audited:
                    await self.assert_left_alone(created)
                audited.assert_called()
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)

    async def test_a_plan_the_start_did_not_mark(self):
        """It still says what it said when the process died."""

        async for kind in self.each_kind():
            for status, outcome in (
                (PlanStatus.APPLYING, "dispatching"),
                (PlanStatus.VERIFICATION_REQUIRED, "observing"),
                (PlanStatus.APPROVED, None),
            ):
                with self.subTest(kind=kind, status=status):
                    await self.fresh()
                    expected = await self.uninterrupted(kind)
                    await self.fresh()
                    created = await self.finished(kind, restart=False)
                    plan = self.plan(created)
                    plan.status, plan.execution_outcome = status, outcome
                    self.repository.save(plan)
                    calls = len(self.gateway.calls)
                    await self.runtime._correct_verified_plans()
                    self.assertEqual([(status.value, "applied")], self.events())
                    self.assertEqual(
                        expected, result_of(self.plan(created).to_dict())
                    )
                    self.assertEqual(calls, len(self.gateway.calls))

    async def checked_later(self):
        """The last step cannot be read at first. A later pass verifies it.

        Then the process dies before the plan says so. Every state here is
        written by the runtime: it stores a step that is still checked as failed.
        """

        created = await self.create_hvac_plan()
        await self.approve(created)
        read, unreadable = self.gateway.read, []

        async def failing_read(*args, **kwargs):
            if len(self.sent()) == 3 and unreadable:
                raise RuntimeError("synthetic unreachable")
            return await read(*args, **kwargs)

        self.gateway.read = failing_read
        unreadable.append(True)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        unreadable.clear()
        self.assertEqual("observing", self.task(created).state.value)
        self.clock[0] += timedelta(minutes=10)
        with killed_at_the_applied_plan(self.repository):
            with self.assertRaises(SystemExit):
                await self.runtime.recover_once("periodic")
        self.assertEqual("succeeded_verified", self.task(created).state.value)
        plan = self.plan(created)
        self.assertEqual(PlanStatus.VERIFICATION_REQUIRED, plan.status)
        self.assertEqual("observing", plan.execution_outcome)
        self.assertEqual(
            StepExecutionStatus.FAILED, plan.operations[-1].execution_status
        )
        self.assertEqual(3, len(self.sent()))
        return created

    async def test_a_last_step_that_was_verified_later(self):
        expected = await self.uninterrupted("create_hvac_plan")
        for before in ("verification_required", "expired"):
            with self.subTest(before=before):
                await self.fresh()
                created = await self.checked_later()
                calls = len(self.gateway.calls)
                if before == "expired":
                    self.clock[0] += timedelta(hours=30)
                    self.service.get_plan(created["plan_id"])
                self.assertEqual(before, self.plan(created).status.value)
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual([(before, "applied")], self.events())
                self.assertEqual(expected, result_of(self.plan(created).to_dict()))
                self.assertEqual(calls, len(self.gateway.calls))

    async def test_a_stop_between_the_event_and_the_plan(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                created = await self.finished(kind)
                with killed_at_the_applied_plan(self.repository):
                    with self.assertRaises(SystemExit):
                        await self.runtime.recover_once("startup")
                self.assertEqual(PlanStatus.FAILED, self.plan(created).status)
                self.assertEqual(1, len(self.events()))
                self.start_again()
                await self.runtime.recover_once("startup")
                self.assertEqual(PlanStatus.APPLIED, self.plan(created).status)
                # The audit log knows the event already.
                self.assertEqual(1, len(self.events()))


class LeftAsStoredTests(_Finished):
    """No proof that the change is complete: every byte of the plan stays."""

    def step(self, created):
        children = self.runtime.children
        return children, children.declarations_for_task(self.task(created).task_id)[0]

    async def test_a_missing_or_damaged_record(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                for case in ("missing step", "damaged step", "missing manifest"):
                    with self.subTest(case=case):
                        await self.fresh()
                        created = await self.finished(kind)
                        children, declaration = self.step(created)
                        if case == "missing step":
                            children._path(declaration["child_id"]).unlink()
                        elif case == "damaged step":
                            children._path(declaration["child_id"]).write_bytes(b"x")
                        else:
                            task_id = self.task(created).task_id
                            next(
                                path
                                for path in children.root.rglob("*.manifest.json")
                                if task_id in path.name
                            ).unlink()
                        await self.assert_left_alone(
                            created, start_refused=case != "missing manifest"
                        )

    async def test_a_plan_that_really_failed(self):
        """Anything the start did not write itself."""

        cases = [("create_hvac_plan", name) for name in REALLY_FAILED]
        # The first contract has no steps and no outcome of the start.
        cases += [("first_contract", name) for name in ("another text", "no text")]
        for kind, name in cases:
            with self.subTest(kind=kind, name=name):
                await self.fresh()
                created = await self.finished(kind)
                plan = self.plan(created)
                REALLY_FAILED[name](plan)
                self.repository.save(plan)
                await self.assert_left_alone(created)

    async def test_a_plan_that_expired_after_a_step_failed(self):
        """A read may mark such a plan as expired: the step still says it."""

        created = await self.finished("create_hvac_plan")
        plan = self.plan(created)
        REALLY_FAILED["as F3 ends it"](plan)
        plan.status = PlanStatus.EXPIRED
        self.repository.save(plan)
        await self.assert_left_alone(created)

    async def test_a_plan_with_another_text_that_does_not_say_failed(self):
        """The text alone says that something else went wrong."""

        for status in (
            PlanStatus.APPLYING,
            PlanStatus.APPROVED,
            PlanStatus.EXPIRED,
            PlanStatus.VERIFICATION_REQUIRED,
        ):
            with self.subTest(status=status):
                await self.fresh()
                created = await self.finished("create_hvac_plan")
                plan = self.plan(created)
                plan.status, plan.failure_information = status, dict(OTHER)
                self.repository.save(plan)
                await self.assert_left_alone(created)

    async def test_the_look_changes_nothing(self):
        """A refusal hands back the same plan, whatever the caller does next."""

        created = await self.finished("create_hvac_plan")
        for name, change in REALLY_FAILED.items():
            with self.subTest(name=name):
                plan = self.plan(created)
                change(plan)
                before = plan.to_dict()
                self.assertFalse(runtime_module._undo_restart_failure(plan))
                self.assertEqual(before, plan.to_dict())

    async def test_a_plan_that_is_not_the_approved_one(self):
        created = await self.finished("create_hvac_plan")
        plan = self.plan(created)
        plan.operations[0].current_state_fingerprint = "0" * 64
        self.repository.save(plan)
        await self.assert_left_alone(created)

    async def test_a_plan_with_another_ending(self):
        for status in (
            PlanStatus.REJECTED, PlanStatus.ROLLED_BACK, PlanStatus.VERIFICATION_FAILED,
        ):
            with self.subTest(status=status):
                await self.fresh()
                created = await self.finished("create_hvac_plan")
                plan = self.plan(created)
                plan.status = status
                self.repository.save(plan)
                await self.assert_left_alone(created)

    async def test_a_task_that_did_not_end_verified(self):
        """Its state alone decides, before the steps are looked at."""

        created = await self.finished("create_hvac_plan")
        task_id = self.task(created).task_id
        get, stored = self.service.task_repository.get, self.file(created).read_bytes()
        self.assertTrue(would_correct(self.runtime, task_id))
        for state in ExecutionTaskState:
            if state is ExecutionTaskState.SUCCEEDED_VERIFIED:
                continue

            def other(*args, **kwargs):
                found = get(*args, **kwargs)
                found.state = state
                return found

            with self.subTest(state=state), patch.object(
                self.service.task_repository, "get", other
            ):
                self.assertIsNone(self.runtime._verified_task_with_other_plan(task_id))
                self.assertFalse(would_correct(self.runtime, task_id))
        self.assertEqual(stored, self.file(created).read_bytes())
        self.assertEqual([], self.events())

    async def test_a_step_that_did_not_end_verified(self):
        created = await self.finished("create_hvac_plan")
        task_id = self.task(created).task_id
        validate = self.runtime._validate_sequence_state

        def other(task):
            declarations, records = validate(task)
            records[-1].normalized_outcome = "manual_review_required"
            return declarations, records

        with patch.object(self.runtime, "_validate_sequence_state", other):
            self.runtime._correct_verified_plan(task_id)
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)

    async def test_a_send_the_task_does_not_name(self):
        created = await self.finished("create_hvac_plan")
        task_id = self.task(created).task_id
        get = self.service.task_repository.get

        def other(*args, **kwargs):
            found = get(*args, **kwargs)
            if found is not None:
                found.provider_attempts = found.provider_attempts[:-1]
            return found

        with patch.object(self.service.task_repository, "get", other):
            try:
                self.runtime._correct_verified_plan(task_id)
            except GovernanceError:
                pass
        self.assertEqual(PlanStatus.FAILED, self.plan(created).status)

    async def test_a_send_that_only_the_step_knows(self):
        """Asked without the check of the sequence, which refuses it as well."""

        created = await self.finished("create_hvac_plan")
        validate = self.runtime._validate_sequence_state

        def other(task):
            found = validate(task)
            task.provider_attempts = task.provider_attempts[:-1]
            return found

        stored, task_id = self.file(created).read_bytes(), self.task(created).task_id
        self.assertTrue(would_correct(self.runtime, task_id))
        with patch.object(self.runtime, "_validate_sequence_state", other):
            self.assertFalse(would_correct(self.runtime, task_id))
        self.assertEqual(stored, self.file(created).read_bytes())
        self.assertEqual([], self.events())

    async def test_a_plan_that_names_when_it_was_applied(self):
        async for kind in self.each_kind():
            with self.subTest(kind=kind):
                created = await self.finished(kind)
                plan = self.plan(created)
                plan.applied_at = self.clock[0].isoformat()
                self.repository.save(plan)
                await self.assert_left_alone(created)

    async def test_a_plan_that_changes_before_the_lock(self):
        """The second look, inside the lock, decides."""

        created = await self.finished("create_hvac_plan")
        look, answers = self.runtime._verified_task_with_other_plan, []

        def once(task_id):
            answers.append(None if answers else look(task_id))
            return answers[-1]

        stored = self.file(created).read_bytes()
        task_id = self.task(created).task_id
        with patch.object(self.runtime, "_verified_task_with_other_plan", once):
            try:
                self.runtime._correct_verified_plan(task_id)
            except Exception as exc:
                self.fail(f"The start would stop here: {exc!r}")
        self.assertEqual(2, len(answers))
        self.assertIsNotNone(answers[0])
        self.assertEqual(stored, self.file(created).read_bytes())

    async def test_a_plan_that_is_being_changed(self):
        created = await self.finished("create_hvac_plan")
        lock = self.service._plan_locks.setdefault(created["plan_id"], asyncio.Lock())
        async with lock:
            await self.assert_left_alone(created)

    async def test_a_plan_that_only_expired(self):
        created = await self.create_hvac_plan()
        await self.approve(created)
        self.clock[0] += timedelta(hours=30)
        self.service.get_plan(created["plan_id"])
        self.start_again()
        await self.assert_left_alone(created)
        self.assertEqual(PlanStatus.EXPIRED, self.plan(created).status)


class OtherPlansGoOnTests(_Finished):
    async def test_one_bad_record_does_not_stop_the_next_plan(self):
        bad = await self.finished("first_contract", restart=False)
        good = await self.finished("create_hvac_plan")
        children = self.runtime.children
        (declaration,) = children.declarations_for_task(self.task(bad).task_id)
        children._path(declaration["child_id"]).write_bytes(b"x")
        await self.runtime._correct_verified_plans()
        self.assertEqual(PlanStatus.FAILED, self.plan(bad).status)
        self.assertEqual(PlanStatus.APPLIED, self.plan(good).status)

    async def test_the_loop_gives_way_before_each_task(self):
        await self.finished("first_contract", restart=False)
        await self.finished("create_hvac_plan")
        order, look = [], self.runtime._correct_verified_plan

        def noted(task_id):
            order.append("task")
            return look(task_id)

        async def other_work():
            while order.count("task") < 2:
                order.append("other")
                await asyncio.sleep(0)

        with patch.object(self.runtime, "_correct_verified_plan", noted):
            await asyncio.gather(self.runtime._correct_verified_plans(), other_work())
        first = order.index("task")
        self.assertIn("other", order[first + 1 : order.index("task", first + 1)])


class NothingToDoTests(helper_state.ExactHelperStateRuntimeTests):
    """The target already had the wanted state: verified, and nothing sent."""

    async def test_it_keeps_its_own_outcome(self):
        for hours in (0, 30):
            with self.subTest(hours=hours):
                await self.asyncTearDown()
                await self.asyncSetUp()
                plan = await self.create_and_grant()
                self.helper.set_observed_state("on", self.clock)
                repository = self.service.repository
                with killed_at_the_applied_plan(repository):
                    with self.assertRaises(SystemExit):
                        await self.service.apply(plan["plan_id"], plan["plan_hash"])
                if hours:
                    self.clock.advance(seconds=hours * 3600)
                    self.service.get_plan(plan["plan_id"])
                before = repository.get(plan["plan_id"])
                self.assertNotEqual(PlanStatus.APPLIED, before.status)
                # No step was allowed, so the approval was never used.
                self.assertIsNone(before.approval.consumed_at)
                self.runtime._startup_complete = False
                await self.runtime.recover_once("startup")
                stored = repository.get(plan["plan_id"])
                self.assertEqual(PlanStatus.APPLIED, stored.status)
                task = self.service.task_repository.get_for_plan(plan["plan_id"])
                self.assertEqual(task.terminal_outcome, stored.execution_outcome)
                self.assertEqual(0, self.helper.dispatch_count)
                self.assertEqual(before.approval.state, stored.approval.state)
                self.assertEqual(
                    before.approval.bundle_state, stored.approval.bundle_state
                )

    async def test_a_plan_the_older_executor_worked_on(self):
        """It counted a try of its own: its record is not this task's."""

        plan = await self.create_and_grant()
        self.helper.set_observed_state("on", self.clock)
        repository = self.service.repository
        with killed_at_the_applied_plan(repository):
            with self.assertRaises(SystemExit):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
        stored = repository.get(plan["plan_id"])
        self.assertEqual(0, stored.operational.dispatch["attempt_count"])
        task = self.service.task_repository.get_for_plan(plan["plan_id"])
        self.assertTrue(would_correct(self.runtime, task.task_id))
        stored.operational.dispatch["attempt_count"] = 1
        repository.save(stored)
        before = repository.get(plan["plan_id"]).to_dict()
        self.assertFalse(would_correct(self.runtime, task.task_id))
        self.assertEqual(before, repository.get(plan["plan_id"]).to_dict())


_OWN = {"test_it_keeps_its_own_outcome", "test_a_plan_the_older_executor_worked_on"}
for _name in dir(NothingToDoTests):
    if _name.startswith("test_") and _name not in _OWN:
        setattr(NothingToDoTests, _name, None)

if __name__ == "__main__":
    unittest.main()
