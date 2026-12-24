"""HAMCP-797 (R2): the limits of waiting for Core.

``test_hamcp797_window_recovery`` shows the waits themselves. Here is what
they may not cost and where they stop: waiting work leaves room for all other
work and is itself reached, however much of it there is; a claim given back
stays uncounted after a full restart; a family without the final read waits
only up to its own evidence deadline; and a window that outlasts the approval
sends nothing afterwards.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests import test_hamcp742_apply_during_recovery as window
from tests import test_hamcp797_intent_projection as projection
from tests import test_hamcp797_later_step_expiry as expiry
from tests import test_hamcp797_restored_plans as restored
from tests import test_hamcp797_window_recovery as recovery
from tests.support.core_signed_reference_required import signed_reference_required

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.models import parse_timestamp
from ha_mcp_engineering.f3.persistence import (
    CORE_WINDOW_CLAIM_RETURNED,
    ExecutionStorageError,
    RECOVERY_CLAIM_BOUND,
    consecutive_recovery_claims,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.governance.models import PlanStatus
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

HALF_MINUTE = timedelta(seconds=30)
MANY = 8


def limit(count):
    return patch.object(f3_runtime, "CORE_WAITER_LIMIT", count)


def without_the_final_read():
    """The configuration family as one that gets no read after its deadline."""

    families = {
        adapter: value
        for adapter, value in f3_runtime._terminal_parent_readback_operations().items()
        if adapter != f3_runtime.CONFIGURATION_ADAPTER_ID
    }
    return patch.object(
        f3_runtime, "_terminal_parent_readback_operations", lambda: families
    )


@contextmanager
def forced_window():
    details = {"reason": window.RECOVERING, "reason_code": window.RECOVERING}
    with patch.object(
        f3_runtime, "_open_core_recovery_window", lambda _core: dict(details)
    ):
        yield


class _Limits(projection._ProductionSweep):
    # A copy of the files after every stop is only needed where it is reopened.
    stop_after_intent = recovery._WindowFixture.stop_after_intent

    async def sent(self, count, prefix="sent"):
        return [
            (await self.stop_after_intent(f"light.{prefix}_{index:02d}"))[1]
            for index in range(count)
        ]

    async def claim(self, created):
        """The child of a plan whose apply stopped just before its intent."""

        def stop(*_args, **_kwargs):
            raise asyncio.CancelledError("synthetic stop before the intent")

        with patch.object(self.runtime.children, "commit_dispatch_intent", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        return declaration

    def checkpoint(self, declarations):
        """An earlier sweep stopped after it had stored this choice."""

        children = self.runtime.children
        children.replace_active_recovery_checkpoint(
            expected=children.active_recovery_checkpoint(),
            next_checkpoint=children.active_recovery_checkpoint_for_candidates(
                declarations
            ),
        )

    async def end_parents(self, only=None):
        """The generic sweep ends the parents, as older versions did.

        With ``only``, it ends just those, and the clock then goes back.
        """

        tasks, started = self.service.task_repository, self.clock[0]
        listed = tasks.list_nonterminal
        wanted = None if only is None else {d["public_task_id"] for d in only}
        with (
            patch.object(
                self.service, "_f3_owns_post_dispatch_reconciliation", return_value=False
            ),
            patch.object(
                tasks,
                "list_nonterminal",
                lambda: [t for t in listed() if wanted is None or t.task_id in wanted],
            ),
        ):
            self.clock[0] += timedelta(days=2)
            await self.service.reconcile_execution_tasks(trigger="periodic")
        if only is not None:
            self.clock[0] = started
            for task_id in wanted:
                self.assertIn(tasks.get(task_id).state, TERMINAL_TASK_STATES)

    @contextmanager
    def examined(self):
        """Per sweep and phase: the children that were found waiting."""

        seen = []
        aside = self.runtime._set_waiters_aside
        active = self.runtime._recover_active_candidates

        def spy_aside(*args, **kwargs):
            ready, waiting = aside(*args, **kwargs)
            seen.append(waiting)
            return ready, waiting

        async def spy_active(*args, **kwargs):
            page = await active(*args, **kwargs)
            seen.append(page["waiting_child_ids"])
            return page

        with (
            patch.object(self.runtime, "_set_waiters_aside", spy_aside),
            patch.object(self.runtime, "_recover_active_candidates", spy_active),
        ):
            yield seen

    def no_time_limit(self):
        self.runtime._recovery_monotonic = lambda: 0.0

    def locks_of(self, declaration):
        return [
            item
            for item in self.runtime.locks.records()
            if item.task_id == declaration["child_id"]
        ]

    def ids(self, declarations):
        return {item["child_id"] for item in declarations}

    def records_of(self, declarations):
        return {item["child_id"]: self.record(item).to_dict() for item in declarations}

    async def recover(self):
        result = await self.runtime.recover_once("periodic")
        self.clock[0] += HALF_MINUTE
        return result

    def cursor(self):
        return self.runtime.children.active_recovery_cursor()


@signed_reference_required
class ManyWaitersTests(_Limits):
    def test_the_limit(self):
        self.assertEqual(64, f3_runtime.CORE_WAITER_LIMIT)

    async def all_are_reached(self, waiting):
        """Three at a time; the cursor moves once every one was looked at."""

        self.no_time_limit()
        found = set()
        with limit(3), self.examined() as seen:
            for sweep in range(1, 4):
                seen.clear()
                await self.recover()
                self.assertLessEqual(max(len(part) for part in seen), 3)
                new = {child for part in seen for child in part}
                self.assertTrue(new - found, sweep)
                found |= new
                if sweep < 3:
                    self.assertIsNone(self.cursor(), sweep)
            self.assertEqual(self.ids(waiting), found)
            self.assertIsNotNone(self.cursor())

    async def test_sent_children(self):
        authority = await self.use_signed_core()
        waiting = await self.sent(MANY)
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before = self.records_of(waiting)
        await self.all_are_reached(waiting)
        self.assertEqual(before, self.records_of(waiting))

    async def test_a_sweep_out_of_time_goes_on_where_it_stopped(self):
        """A22: the time limit cuts a sweep short; the next ones still get on."""

        authority = await self.use_signed_core()
        waiting = await self.sent(MANY)
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        before, seconds, found, shorter = self.records_of(waiting), [0.0], set(), 0

        def slow_clock():
            seconds[0] += 0.4
            return seconds[0]

        self.runtime._recovery_monotonic = slow_clock
        with self.examined() as seen:
            for _ in range(12):
                seen.clear()
                await self.recover()
                now_seen = {child for part in seen for child in part}
                shorter += len(now_seen) < MANY
                found |= now_seen
        self.assertTrue(shorter)
        self.assertEqual(self.ids(waiting), found)
        self.assertEqual(before, self.records_of(waiting))
        self.assertEqual({}, self.runtime._readiness_faults)

    async def test_children_that_were_never_sent(self):
        authority = await self.use_signed_core()
        waiting = [await self.retained(f"light.unsent_{i:02d}") for i in range(MANY)]
        self.open_window(authority)
        await self.all_are_reached(waiting)

    async def test_children_under_a_finished_parent(self):
        """Older waiting children do not keep this scan from newer work."""

        authority = await self.use_signed_core()
        waiting = await self.sent(MANY)
        await self.end_parents()
        self.open_window(authority)
        before = self.records_of(waiting)
        self.no_time_limit()
        examined, scan = [], self.runtime._reconcile_orphaned_children

        def spy(**kwargs):
            result = scan(**kwargs)
            examined.append(result["examined"])
            return result

        reached = set()
        with limit(3), patch.object(self.runtime, "_reconcile_orphaned_children", spy):
            for _ in range(4):
                await self.recover()
                reached.add(str(self.runtime.children.recovery_cursor()))
        self.assertEqual(3, max(examined))
        self.assertGreaterEqual(len(reached), 3)
        self.assertEqual(before, self.records_of(waiting))
        self.assertEqual([], self.ws.writes())

    async def test_other_unfinished_work_still_holds_the_cursor(self):
        authority = await self.use_signed_core()
        await self.sent(2)
        held = await self.retained("light.held")
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        self.no_time_limit()
        plan_id = held["plan_id"]
        admitted = self.runtime._entry_admitted
        with patch.object(
            self.runtime,
            "_entry_admitted",
            lambda plan: plan.plan_id != plan_id and admitted(plan),
        ):
            for _ in range(3):
                await self.recover()
                self.assertIsNone(self.cursor())
        await self.recover()
        self.assertIsNotNone(self.cursor())

    async def test_a_child_that_stopped_waiting_holds_the_cursor_again(self):
        authority = await self.use_signed_core()
        with without_the_final_read():
            await self.sent(3)
            held = await self.retained("light.held")
            self.open_window(authority)
            self.no_time_limit()
            with patch.object(self.runtime, "_entry_admitted", lambda _plan: False):
                await self.recover()
            self.assertIsNone(self.cursor())
            # Now all three are past their deadline; one sweep settles one.
            self.clock[0] += timedelta(minutes=5)
            listed = self.service.task_repository.f3_nonterminal_task_ids
            with (
                patch.object(f3_runtime, "RECOVERY_BATCH_SIZE", 1),
                patch.object(
                    self.service.task_repository,
                    "f3_nonterminal_task_ids",
                    lambda **kwargs: tuple(
                        item for item in listed(**kwargs)
                        if item != held["public_task_id"]
                    ),
                ),
            ):
                await self.recover()
            self.assertIsNone(self.cursor())


@signed_reference_required
class RoomForOtherWorkTests(_Limits):
    """A21: as many waiting children as a full batch, and all other work."""

    async def unprojected(self, entity_id):
        """A verified step whose task was not finished before a stop."""

        created = await self.approved_rename(entity_id)

        def stop(*_args, **_kwargs):
            raise asyncio.CancelledError("synthetic stop before the projection")

        with patch.object(self.runtime, "_project", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        self.assertNotIn(task.state, TERMINAL_TASK_STATES)
        return task.task_id

    async def everything_else_proceeds(self, batch):
        authority = await self.use_signed_core()
        old = await self.sent(2, "old")
        orphan = await self.claim(await self.approved_rename("light.orphan"))
        expiring = await self.retained("light.expiring")
        plan = self.service._load(
            self.service.task_repository.get(expiring["public_task_id"]).plan_id
        )
        waiting = await self.sent(16)
        projected = await self.unprojected("light.projected")
        await self.end_parents((*old, orphan))
        writes = len(self.ws.writes())
        self.clock[0] = f3_runtime._dispatch_authority_expiry(plan) + timedelta(
            seconds=f3_runtime.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS + 1
        )
        self.assertFalse(self.record(orphan).terminal)
        self.checkpoint(waiting[:batch])
        self.open_window(authority)
        before = self.records_of((*old, *waiting))
        self.no_time_limit()
        orphans_ended = 0
        with patch.object(f3_runtime, "RECOVERY_BATCH_SIZE", batch):
            for sweep in range(6):
                if sweep == 2:
                    self.kill_point()
                    self.reopen()
                    self.no_time_limit()
                result = await self.recover()
                self.assertLessEqual(result["recovery_transitions"], batch)
                orphans_ended += result["orphaned_children_terminalized"]
                self.assertIsNone(self.runtime.children.active_recovery_checkpoint())
        self.assertEqual(before, self.records_of((*old, *waiting)))
        self.assertEqual(
            "succeeded_verified",
            self.service.task_repository.get(projected).state.value,
        )
        self.assertTrue(self.record(expiring).terminal)
        # The finished parent's child that was never sent, and only that one.
        self.assertEqual(1, orphans_ended)
        self.assertTrue(self.record(orphan).terminal)
        self.assertEqual([], self.locks_of(orphan))
        self.assertEqual(writes, len(self.ws.writes()))
        self.assertEqual({}, self.runtime._readiness_faults)
        # Once Core is back, every one of them gets its one read.
        await self.restore(authority)
        for _ in range(4):
            self.clock[0] += timedelta(minutes=6)
            await self.recover()
        for declaration in (*old, *waiting):
            self.assertEqual(
                ("verification_mismatch", 1),
                (
                    self.record(declaration).normalized_outcome,
                    self.record(declaration).dispatch_count,
                ),
            )
        self.assertEqual(writes, len(self.ws.writes()))

    async def test_with_a_full_batch(self):
        await self.everything_else_proceeds(16)

    async def test_with_a_batch_of_two(self):
        await self.everything_else_proceeds(2)

    async def test_waiting_costs_no_transition(self):
        authority = await self.use_signed_core()
        old = await self.sent(2, "old")
        await self.end_parents(old)
        await self.sent(3)
        await self.retained("light.unsent")
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        self.no_time_limit()
        result = await self.recover()
        self.assertEqual(
            {
                "processed": 0,
                "recovery_transitions": 0,
                "orphaned_children_processed": 0,
                "orphaned_children_terminalized": 0,
            },
            {
                name: result[name]
                for name in (
                    "processed",
                    "recovery_transitions",
                    "orphaned_children_processed",
                    "orphaned_children_terminalized",
                )
            },
        )

    async def test_a_child_that_starts_to_wait_leaves_the_checkpoint(self):
        authority = await self.use_signed_core()
        waiting = await self.sent(2)
        self.no_time_limit()
        self.checkpoint(waiting)
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        await self.recover()
        self.assertIsNone(self.runtime.children.active_recovery_checkpoint())


@signed_reference_required
class OtherFamilyTests(_Limits):
    async def test_it_waits_only_up_to_its_deadline(self):
        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        deadline = parse_timestamp(
            self.record(declaration).dispatch_intent["evidence_deadline"],
            field_name="evidence_deadline",
        )
        claim = parse_timestamp(
            self.record(declaration).claim_expires_at, field_name="claim_expires_at"
        )
        self.open_window(authority)
        with without_the_final_read():
            self.clock[0] = min(deadline, claim) - timedelta(seconds=1)
            before, calls = self.record(declaration).to_dict(), self.ha_calls()
            await self.runtime.recover_once("periodic")
            self.assertEqual(before, self.record(declaration).to_dict())
            self.clock[0] = max(deadline, claim) + timedelta(seconds=1)
            await self.runtime.recover_once("periodic")
        record = self.record(declaration)
        self.assertTrue(record.terminal, record.state)
        self.assertEqual("manual_review_required", record.normalized_outcome)
        self.assertEqual(1, record.dispatch_count)
        self.assertEqual([], self.ws.writes())
        self.assertGreaterEqual(self.ha_calls(), calls)


@signed_reference_required
class CollisionWinnerTests(_Limits):
    async def test_the_winner_of_a_collision_waits_too(self):
        """Another run stored and sent the task first; this one finds it."""

        authority = await self.use_signed_core()
        created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        self.open_window(authority)
        tasks = self.service.task_repository
        find, looks = tasks.get_for_plan, []

        def not_yet_stored(plan_id):
            looks.append(plan_id)
            return None if len(looks) == 1 else find(plan_id)

        async def collide(*_args, **_kwargs):
            raise ExecutionStorageError("synthetic collision")

        before, calls = self.record(declaration).to_dict(), self.ha_calls()
        plan = self.service._load(created["plan_id"])
        with (
            patch.object(tasks, "get_for_plan", not_yet_stored),
            patch.object(self.runtime, "_initialize", collide),
            patch.object(self.runtime, "_refuse_unadmitted_entry", lambda _plan: None),
            # The window opens only after this run has passed its own check.
            patch.object(self.runtime, "_refuse_core_recovery_window", lambda: None),
            self.no_preparation(),
            self.assertRaises(GovernanceError) as refused,
        ):
            await self.runtime._apply(plan, created["plan_hash"])
        self.assertEqual(2, len(looks))
        self.assertEqual(window.RECOVERING, refused.exception.details["reason_code"])
        self.assertIs(refused.exception.retryable, True)
        self.assert_waited(declaration, before, calls)


@signed_reference_required
class GivenBackClaimTests(projection._ProductionSweep):
    async def race(self, authority):
        """The window opens after the wait check, before the read."""

        acquire, opened = authority.core.acquire_f3, []

        def window_opens_first(prepared, *args, **kwargs):
            if not opened:
                opened.append(self.open_window(authority))
            return acquire(prepared, *args, **kwargs)

        with patch.object(authority.core, "acquire_f3", window_opens_first):
            await self.sweep()
        self.assertEqual(1, len(opened))

    async def test_it_stays_uncounted_after_full_restarts(self):
        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        self.reopen()
        await self.sweep(trigger="startup")
        for number in range(RECOVERY_CLAIM_BOUND + 2):
            self.clock[0] += timedelta(minutes=5)
            await self.race(authority)
            self.kill_point()
            self.reopen()
            record = self.record(declaration)
            self.assertFalse(record.terminal, (number, record.normalized_outcome))
            self.assertEqual(0, record.observation_attempts)
            self.assertEqual(0, consecutive_recovery_claims(record.events), number)
            # Startup inside the same window waits as well.
            before = record.to_dict()
            await self.sweep(trigger="startup")
            self.assertEqual(before, self.record(declaration).to_dict())
            await self.restore(authority)
        await self.settles(declaration, "verification_mismatch")
        self.assertEqual(1, self.record(declaration).observation_attempts)
        self.assertEqual([], self.ws.writes())

    async def test_no_mark_without_a_claim_of_this_pass(self):
        """Five seconds after a counted claim, a pass records none of its own."""

        authority = await self.use_signed_core()
        _created, declaration = await self.stop_after_intent()
        self.clock[0] += timedelta(minutes=5)
        children = self.runtime.children
        claim, passes = children.claim, []

        def second_pass(**kwargs):
            if not passes:
                earlier = {**kwargs, "now": kwargs["now"] - timedelta(seconds=5)}
                first = claim(**earlier)
                children.yield_claim(
                    kwargs["identity"].task_id,
                    owner_id=kwargs["identity"].owner_id,
                    claim_generation=first.claim_generation,
                    now=earlier["now"],
                    recovery_containment=True,
                )
                passes.append(first)
            passes.append(claim(**kwargs))
            return passes[-1]

        with patch.object(children, "claim", second_pass):
            await self.race(authority)
        self.assertEqual([True, False], [item.recovery_event for item in passes])
        record = self.record(declaration)
        self.assertFalse(record.terminal, record.normalized_outcome)
        self.assertFalse(
            [
                item
                for item in record.events
                if CORE_WINDOW_CLAIM_RETURNED in item["diagnostic_codes"]
            ]
        )
        self.assertEqual(1, consecutive_recovery_claims(record.events))


class ExpiredWhileWaitingTests(expiry._EndsDuringARead, restored._LaterSteps):
    """A wait can outlast the approval of the steps that follow it."""

    async def waited(self, closes):
        """The first step was sent; Core comes back at ``closes``."""

        created = await self.cut_off()
        end = self.end(created)
        with forced_window():
            await self.sweep("startup")
            for _ in range(3):
                self.clock[0] += timedelta(minutes=6)
                await self.sweep()
                self.assertEqual([self.HELPER], self.sent())
                self.assertFalse(self.child(created).terminal)
            self.clock[0] = max(self.clock[0], end + closes)
        await self.sweeps()
        return created

    async def test_nothing_unsent_goes_out_after_the_end(self):
        for closes in (timedelta(0), timedelta(seconds=1), timedelta(minutes=30)):
            with self.subTest(closes=closes):
                await self.asyncTearDown()
                await self.asyncSetUp()
                created = await self.waited(closes)
                self.assertEqual([self.HELPER], self.sent())
                self.assertEqual(
                    ("succeeded_verified", 1),
                    (
                        self.child(created).normalized_outcome,
                        self.child(created).dispatch_count,
                    ),
                )
                for step in (1, 2):
                    later = self.child(created, step)
                    self.assertTrue(
                        later is None
                        or (later.dispatch_intent is None and later.dispatch_count == 0)
                    )
                self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
                self.assertNotEqual(PlanStatus.APPLIED, self.plan(created).status)

    async def test_before_the_end_the_next_steps_still_go_out(self):
        created = await self.cut_off()
        with forced_window():
            await self.sweep("startup")
            self.clock[0] += timedelta(minutes=6)
            await self.sweep()
            self.assertEqual([self.HELPER], self.sent())
        self.assertLess(self.clock[0], self.end(created))
        await self.sweeps()
        self.assertEqual([self.HELPER, self.SCRIPT, self.AUTOMATION], self.sent())


class FinishedWorkInAWindowTests(integration._OperationalActivationBase):
    """A16: what an administrator does with finished work does not wait."""

    asyncSetUp = integration.F3OperationalActivationTests.asyncSetUp

    async def test_rerun_and_verified_release_of_a_finished_child(self):
        created = await self.service.create_home_assistant_restart_plan()
        plan = await self._grant(created)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.clock.advance(seconds=1900)
        await self.runtime.recover_once("test")
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        record = self.runtime.children.get(declaration["child_id"])
        self.assertTrue(record.terminal)

        async def act(action):
            state = self.runtime.children.runtime(declaration["child_id"])
            return await self.runtime.reconcile_child(
                child_id=declaration["child_id"],
                action=action,
                record_generation=state["record_generation"],
                prepared_hash=declaration["prepared_operation_hash"],
                hold_generation_binding=",".join(
                    f"{item['key']}:{item['generation']}"
                    for item in state["selective_hold_tokens"]
                ),
                authorized_principal=recovery.ADMIN,
            )

        with forced_window():
            await act("rerun_verification")
            released = await act("release_hold_after_verified_resolution")
        self.assertEqual("hold_released_after_verified_resolution", released["status"])
        self.assertEqual((), self.runtime.locks.records())
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(
            record.to_dict(),
            self.runtime.children.get(declaration["child_id"]).to_dict(),
        )


if __name__ == "__main__":
    unittest.main()
