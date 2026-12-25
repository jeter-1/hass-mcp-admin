"""HAMCP-797 (R814-A2): a claimed later step that can never be sent has an end.

The first step of an approved plan was sent. The process died after it claimed
the next step and before that step's dispatch intent. The add-on then starts
with another policy version, so recovery may not send the step. Whichever
limit comes first, the plan's or the task's, the step is ended without a send,
its lock rows are released by exact match, and its fault stays up until then.
"""

from __future__ import annotations

from contextlib import nullcontext
import copy
from dataclasses import replace
from datetime import datetime, timedelta
import shutil
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_hamcp135_configuration_eligibility as retry_plans
from tests import test_hamcp797_restored_plans as restored
from tests.test_dev14_configuration_plans import hvac_operations

from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

MINUTE = timedelta(minutes=1)
RETRY = timedelta(seconds=f3_runtime.EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS)


class _ClaimedStep(restored._LaterSteps):
    """Where the second step stopped: see ``stop_after``."""

    SHARED = restored.LaterStepThatCannotBeSentTests
    other_policy = SHARED.other_policy
    ready = SHARED.ready
    declaration = SHARED.declaration
    fault = SHARED.fault
    undo = False
    case = None

    async def approved(self, minutes):
        created = await self.service.create_configuration_plan(
            title="Synthetic later step",
            description="Synthetic restart fixture",
            operations=hvac_operations(),
            expiration_minutes=1440 if self.undo else minutes,
        )
        if not self.undo:
            return created
        await self.approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        undo = await self.service.rollback_change(
            created["plan_id"], created["plan_hash"]
        )
        self.gateway.calls.clear()
        return {"plan_id": undo["rollback_plan_id"], "plan_hash": undo["plan_hash"]}

    async def stopped(self, stop_after, *, minutes=120):
        """``claim``, ``rows`` (not recorded), ``record`` or ``rows again``.

        ``rows again``: a second process recovered the recorded step, took new
        rows and died before it recorded them. ``..., claimed``: one more
        process claimed the step and died before it touched those rows, so the
        record names another owner than the rows. ``..., released``: that
        process had released them and died before it took new ones.
        """

        stop_after, _, second = stop_after.partition(", ")

        created = await self.approved(minutes)
        self.first = self.AUTOMATION if self.undo else self.HELPER
        if stop_after in ("record", "rows again"):
            await self.killed(created, after="nothing", step=1)
        else:
            children, calls = self.runtime.children, []
            owner, name = (
                (children, "record_locks")
                if stop_after == "rows"
                else (self.runtime.locks, "acquire_once")
            )
            original = getattr(owner, name)

            def second_dies(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    return original(*args, **kwargs)
                # ``killed`` stops the process here.
                return children.commit_dispatch_intent(*args, **kwargs)

            with patch.object(owner, name, second_dies):
                await self.killed(created, after="nothing", step=1)
        if stop_after == "rows again":
            await self.second_process_dies(self.runtime.children, "record_locks")
        if second == "claimed":
            await self.second_process_dies(
                SharedOperationExecutor, "_release_expired_pre_dispatch_locks"
            )
        elif second == "released":
            await self.second_process_dies(self.runtime.locks, "acquire_once")
        step = self.child(created, 1)
        self.assertEqual(
            not second and stop_after != "claim",
            step.identity["owner_id"] in {i.owner_id for i in self.rows(created)},
        )
        self.assertFalse(step.terminal)
        self.assertIsNone(step.dispatch_intent)
        named = {(item["key"], item["generation"]) for item in step.lock_tokens}
        rows = {(item.key, item.generation) for item in self.rows(created)}
        self.assertEqual(stop_after != "claim" and second != "released", bool(rows))
        self.assertEqual(stop_after in ("record", "rows again"), bool(named))
        if stop_after == "record" and rows:
            self.assertEqual(named, rows)
        else:
            self.assertFalse(named & rows)
        self.assertEqual([self.first], self.sent())
        return created

    async def second_process_dies(self, owner, name):
        kept = self.root.with_name(f"{self.root.name}-{name}")
        self.addCleanup(shutil.rmtree, kept, ignore_errors=True)

        def stop(*_args, **_kwargs):
            shutil.copytree(self.root, kept)
            raise SystemExit("synthetic second kill")

        self.clock[0] += 6 * MINUTE
        with (
            patch.object(owner, name, stop),
            self.assertRaises(SystemExit),
        ):
            await self.runtime.recover_once("startup")
        for path in list(self.root.iterdir()):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        shutil.copytree(kept, self.root, dirs_exist_ok=True)
        self.start_again()

    def rows(self, created):
        child_id = self.declaration(created)["child_id"]
        return [i for i in self.runtime.locks.records() if i.task_id == child_id]

    def expiry(self, created):
        return datetime.fromisoformat(self.plan(created).expires_at)

    async def fresh(self, cases):
        for case in cases:
            await self.asyncTearDown()
            await self.asyncSetUp()
            self.case = case
            yield case

    def _formatMessage(self, msg, standardMsg):
        return f"{self.case}: {super()._formatMessage(msg, standardMsg)}"

    async def passes(self, count=4, pause=6 * MINUTE):
        for _ in range(count):
            await self.sweep()
            self.clock[0] += pause

    def assert_waiting(self, created):
        """Open and visible: never a step without an end behind "ready"."""

        self.assertFalse(self.child(created, 1).terminal)
        self.assertIn(self.fault(created), self.runtime._readiness_faults)
        self.assertFalse(self.ready())

    def assert_ended(self, created, outcomes=("preflight_rejected",)):
        step = self.child(created, 1)
        self.assertTrue(step.terminal)
        self.assertIn(step.normalized_outcome, outcomes)
        self.assertEqual((0, None), (step.dispatch_count, step.dispatch_intent))
        self.assertEqual([], self.rows(created))
        self.assertEqual([self.first], self.sent())
        self.assertEqual("manual_review_required", self.task(created).state.value)
        self.assertEqual({}, self.runtime._readiness_faults)
        self.assertTrue(self.ready())
        self.assertNotIn(
            step.identity["task_id"],
            [item["child_id"] for item in self.runtime.reconciliation_items()],
        )
        self.assert_all_audited(created)

    def assert_all_audited(self, created):
        step = self.child(created, 1)
        runtime = self.runtime.children.runtime(step.identity["task_id"])
        self.assertEqual(len(step.events), runtime["audited_event_count"])

    async def assert_ended_for_good(self, created, *outcomes):
        """Also after a restart; then the same script takes a new change."""

        outcomes = outcomes or ("preflight_rejected",)
        self.assert_ended(created, outcomes)
        ended = self.child(created, 1).to_dict()
        with self.other_policy():
            self.start_again()
            await self.sweep("startup")
            await self.passes(2)
        self.assert_ended(created, outcomes)
        self.assertEqual(ended, self.child(created, 1).to_dict())
        self.start_again()
        await self.sweep("startup")
        config = copy.deepcopy(hvac_operations()[1]["proposed_config"])
        config["description"] = "Synthetic new change"
        change = await self.service.create_configuration_plan(
            title="Synthetic new change",
            description="Synthetic restart fixture",
            operations=[
                {
                    "operation_id": "same_script",
                    "resource_type": "script",
                    "action": "update",
                    "target_id": self.SCRIPT[1],
                    "depends_on": [],
                    "proposed_config": config,
                }
            ],
        )
        await self.approve(change)
        result = await self.service.apply(change["plan_id"], change["plan_hash"])
        self.assertEqual("applied", result["status"])
        self.assertEqual([self.first, self.SCRIPT], self.sent())


class ClaimedStepTests(_ClaimedStep):
    STOPS = (
        "claim",
        "rows",
        "record",
        "rows again",
        "rows, claimed",
        "record, claimed",
        "rows again, claimed",
        "record, released",
    )

    async def test_the_plan_expires_first(self):
        async for stop_after in self.fresh(self.STOPS):
            created = await self.stopped(stop_after)
            end = self.expiry(created) + RETRY
            with self.other_policy():
                self.clock[0] = end - 11 * MINUTE
                await self.sweep("startup")
                self.assert_waiting(created)
                self.clock[0] = end - MINUTE
                await self.sweep()
                self.assert_waiting(created)
                self.assertNotIn(self.task(created).state, TERMINAL_TASK_STATES)
                # At most one retry pause of five minutes after the end.
                self.clock[0] = end + 5 * MINUTE
                await self.sweep()
                self.assertTrue(self.child(created, 1).terminal)
                self.assertEqual([], self.rows(created))
                self.assertTrue(self.ready())
                # The last audit entry follows within two passes: the scan of
                # ended tasks starts at another place each time.
                await self.sweep()
                await self.sweep()
            await self.assert_ended_for_good(created)

    async def test_the_add_on_was_off_past_every_limit(self):
        async for stop_after, same in self.fresh(
            [(stop, same) for stop in self.STOPS for same in (False, True)]
        ):
            created = await self.stopped(stop_after)
            self.clock[0] += timedelta(hours=26)
            if same:
                await self.sweep("startup")
                await self.passes()
            else:
                with self.other_policy():
                    await self.sweep("startup")
                    await self.passes()
            await self.assert_ended_for_good(created)

    async def test_the_same_version_sends_the_rest(self):
        async for stop_after in self.fresh(self.STOPS):
            created = await self.stopped(stop_after)
            self.clock[0] += 6 * MINUTE
            await self.sweep("startup")
            await self.passes()
            rest = [self.SCRIPT] if self.undo else [self.SCRIPT, self.AUTOMATION]
            self.assertEqual([self.first, *rest], self.sent())
            self.assertEqual("succeeded_verified", self.task(created).state.value)
            self.assertEqual((), tuple(self.runtime.locks.records()))
            self.assertTrue(self.ready())


class ClaimedUndoStepTests(ClaimedStepTests):
    """An undo: the second step took over the rows of the first."""

    undo = True

    async def test_the_undo_task_ends_first(self):
        """An undo lives two hours, so only a failing expiry rule gets here."""

        async for stop_after in self.fresh(self.STOPS):
            created = await self.stopped(stop_after)
            self.clock[0] += timedelta(hours=26)
            with (
                self.other_policy(),
                patch.object(
                    self.runtime, "_terminate_expired_pre_intent", return_value=False
                ),
            ):
                await self.sweep("startup")
                await self.passes()
            await self.assert_ended_for_good(created, "cancelled_pre_dispatch")


class TaskLimitFirstTests(_ClaimedStep):
    """A plan of 24 hours: the task's own limit ends the task first."""

    async def to_the_limit(self, stop_after):
        created = await self.stopped(stop_after, minutes=1440)
        start = self.clock[0]
        with self.other_policy():
            for hours in (0.1, 12, 23.8):
                self.clock[0] = start + timedelta(hours=hours)
                await self.sweep("startup" if hours == 0.1 else "periodic")
                self.assert_waiting(created)
        self.clock[0] = start + timedelta(hours=24, minutes=2)
        return created

    async def test_the_step_ends_after_its_task(self):
        async for stop_after in self.fresh(ClaimedStepTests.STOPS):
            created = await self.to_the_limit(stop_after)
            with self.other_policy():
                await self.passes(3, 2 * MINUTE)
            await self.assert_ended_for_good(created, "cancelled_pre_dispatch")

    async def test_the_fault_is_kept_while_the_step_is_open(self):
        """The pass that ends the task, or a live owner, clears nothing."""

        created = await self.to_the_limit("rows")
        original = self.runtime._reconcile_orphaned_child
        with self.other_policy():
            with patch.object(
                self.runtime, "_reconcile_orphaned_child", return_value=(False, False)
            ) as waits:
                await self.passes(3, 2 * MINUTE)
                self.assertGreater(waits.call_count, 0)
                self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
                self.assert_waiting(created)
            self.assertEqual(original, self.runtime._reconcile_orphaned_child)
            await self.passes(2)
            self.assert_ended(created, ("cancelled_pre_dispatch",))

    async def test_rows_with_a_live_lease_are_not_released(self):
        """Nor is the step ended: its claim is live too."""

        async for stop_after in self.fresh(("rows", "rows again")):
            created = await self.to_the_limit(stop_after)
            rows = self.rows(created)
            before = datetime.fromisoformat(rows[0].lease_expires_at) - MINUTE
            step = self.declaration(created)
            settle = self.runtime._reconcile_orphaned_child
            with patch.object(self.service, "now", return_value=before):
                self.assertEqual((False, False), settle(step, now=before))
                self.assertFalse(self.child(created, 1).terminal)
            self.assertEqual(rows, self.rows(created))
            with self.other_policy():
                await self.passes(3, 2 * MINUTE)
                self.assert_ended(created, ("cancelled_pre_dispatch",))

    async def test_other_rows_stay_and_are_reported(self):
        """Not exactly this attempt's complete set: never released."""

        def renamed(item):
            return replace(item, owner_id="made-up-owner")

        def newer(item):
            return replace(item, generation=item.generation + 1000)

        changes = {
            "one row missing": lambda rows: rows[1:],
            "another owner": lambda rows: [renamed(rows[0]), *rows[1:]],
            "another generation": lambda rows: [newer(rows[0]), *rows[1:]],
        }
        async for stop_after, change in self.fresh(
            [(s, c) for s in ("rows", "rows again") for c in changes]
        ):
            created = await self.to_the_limit(stop_after)
            child_id = self.declaration(created)["child_id"]

            def edit(state):
                own = [i for i in state["records"] if i.task_id == child_id]
                rest = [i for i in state["records"] if i.task_id != child_id]
                state["records"] = sorted(
                    rest + changes[change](own), key=lambda i: i.key.encode()
                )
                if change == "another generation":
                    state["next_generation"] += 2000
                return None, True

            self.runtime.locks._transact(edit)
            rows = self.rows(created)
            with self.other_policy():
                await self.passes(4)
                self.assertEqual(rows, self.rows(created))
                self.assertIn(self.task(created).state, TERMINAL_TASK_STATES)
                self.assertIn(self.fault(created), self.runtime._readiness_faults)
                self.start_again()
                await self.sweep("startup")
                await self.passes(2)
            self.assertEqual(rows, self.rows(created))
            self.assertFalse(self.ready())
            self.assertEqual([self.first], self.sent())


class PartlyRecordedRowsTests(_ClaimedStep):
    async def test_partly_recorded_rows_stay_and_are_reported(self):
        """A row of an unknown acquisition is never released with the rest."""

        async for by_task in self.fresh((False, True)):
            created = await self.stopped("record", minutes=1440 if by_task else 120)
            child_id = self.declaration(created)["child_id"]
            newest = max(i.generation for i in self.rows(created))

            def edit(state):
                state["records"] = [
                    replace(i, generation=state["next_generation"])
                    if i.task_id == child_id and i.generation == newest
                    else i
                    for i in state["records"]
                ]
                state["next_generation"] += 1
                return None, True

            self.runtime.locks._transact(edit)
            rows = self.rows(created)
            unknown = [i for i in rows if i.generation > newest]
            self.assertEqual((True, 1), (len(rows) > 1, len(unknown)))
            self.clock[0] += timedelta(hours=26 if by_task else 2.2)
            with self.other_policy():
                await self.sweep("startup")
                await self.passes()
            # An ended task releases the rows its step did record.
            self.assertEqual(unknown if by_task else rows, self.rows(created))
            self.assertIn(self.fault(created), self.runtime._readiness_faults)
            self.assertFalse(self.ready())
            self.assertEqual([self.first], self.sent())


class RetryBundleUndoTests(_ClaimedStep):
    """The undo that hands its rows from step to step, with its own rule.

    A stopped step is never claimed again, whatever the policy version, so
    "rows again" cannot happen here.
    """

    first = ("automation", "fixture_bedtime")

    async def approved(self, minutes):
        source = await retry_plans.EligibilityTests.create_retry_plan(self)
        await self.approve(source)
        await self.service.apply(source["plan_id"], source["plan_hash"])
        undo = await self.service.rollback_change(
            source["plan_id"], source["plan_hash"]
        )
        self.gateway.calls.clear()
        plan = self.service._load(undo["rollback_plan_id"])
        return {"plan_id": plan.plan_id, "plan_hash": self.service.plan_hash(plan)}

    def keep(self):
        """One slow preparation serves every case below."""

        kept = self.root.with_name(f"{self.root.name}-{len(self.kept)}")
        self.addCleanup(shutil.rmtree, kept, ignore_errors=True)
        shutil.copytree(self.root, kept)
        self.kept.append(kept)
        gateway = copy.deepcopy((self.gateway.configs, self.gateway.calls))
        now = self.clock[0]

        def back():
            for path in list(self.root.iterdir()):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            shutil.copytree(kept, self.root, dirs_exist_ok=True)
            self.gateway.configs, self.gateway.calls = copy.deepcopy(gateway)
            self.clock[0] = now
            shutil.rmtree(self.root.with_name(f"{self.root.name}-killed"), True)
            self.repository = ChangePlanRepository(self.root / "plans")
            self.start_again()

        return back

    async def die_at_the_second_step(self, created, stop_after):
        if stop_after == "record":
            return await self.killed(created, after="nothing", step=1)
        owner, calls = f3_runtime._InverseAcquisitionRepository, []
        original, children = owner.record_locks, self.runtime.children

        def second_dies(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return original(*args, **kwargs)
            return children.commit_dispatch_intent(*args[1:], **kwargs)

        with patch.object(owner, "record_locks", second_dies):
            await self.killed(created, after="nothing", step=1)

    async def test_it_ends_by_its_own_rule(self):
        self.kept = []
        created = await self.approved(120)
        before = self.keep()
        for stop_after in ("rows", "record"):
            before()
            await self.sweep("startup")
            await self.die_at_the_second_step(created, stop_after)
            step = self.child(created, 1)
            self.assertFalse(step.terminal)
            self.assertEqual(stop_after == "record", bool(step.lock_tokens))
            self.assertGreater(len(self.rows(created)), 1)
            stopped = self.keep()
            for end in ("same version", "plan expired", "task ended"):
                self.case = (stop_after, end)
                stopped()
                await self.ends(created, end)

    async def ends(self, created, end):
        quick = end == "same version"
        self.clock[0] += 6 * MINUTE if quick else timedelta(hours=2.2)
        policy = nullcontext() if quick else self.other_policy()
        expiry = (
            patch.object(
                self.runtime, "_terminate_expired_pre_intent", return_value=False
            )
            if end == "task ended"
            else nullcontext()
        )
        if end == "task ended":
            self.clock[0] += timedelta(hours=24)
        with policy, expiry:
            await self.sweep("startup")
            await self.passes()
        outcome = (
            "preflight_rejected" if end == "plan expired" else "cancelled_pre_dispatch"
        )
        self.assert_ended(created, (outcome,))
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.start_again()
        await self.sweep("startup")
        await self.passes(2)
        self.assert_ended(created, (outcome,))


class StopWhileEndingTests(_ClaimedStep):
    """The process dies again while the step is being ended."""

    async def ends_after(self, stop_after, name, *, by_task):
        """Die in ``name``, start again and expect the same end."""

        created = await self.stopped(stop_after, minutes=1440 if by_task else 120)
        self.clock[0] += timedelta(hours=26 if by_task else 2.2)
        with self.other_policy():
            if by_task:
                expiry = patch.object(
                    self.runtime, "_terminate_expired_pre_intent", return_value=False
                )
            else:
                expiry = patch.object(self.runtime, "made_up", None, create=True)
            original = getattr(self.runtime, name)

            def dies(declaration, *args, **kwargs):
                # The finished first step may deliver its own events first.
                if declaration["operation_ordinal"] == 0:
                    return original(declaration, *args, **kwargs)
                raise SystemExit("synthetic")

            with (
                expiry,
                patch.object(self.runtime, name, side_effect=dies),
                self.assertRaises(SystemExit),
            ):
                await self.sweep("startup")
                await self.passes(3)
            self.assertTrue(self.child(created, 1).terminal)
            self.start_again()
            await self.sweep("startup")
            await self.passes(4)
        return created

    async def test_before_the_rows_are_released(self):
        async for undo, stop_after, by_task in self.fresh(
            [
                (undo, stop, by_task)
                for undo in (False, True)
                for stop in ("rows", "record", "rows again", "rows, claimed")
                for by_task in (False, True)
            ]
        ):
            self.undo = undo
            created = await self.ends_after(
                stop_after, "_release_orphaned_child_locks", by_task=by_task
            )
            await self.assert_ended_for_good(
                created, "preflight_rejected", "cancelled_pre_dispatch"
            )

    async def test_before_the_end_is_audited(self):
        async for stop_after in self.fresh(("claim", "record", "rows again")):
            created = await self.ends_after(
                stop_after, "_audit_record_events", by_task=True
            )
            await self.assert_ended_for_good(created, "cancelled_pre_dispatch")


class RowLeaseTests(_ClaimedStep):
    def test_no_rows_are_not_unrecorded_rows(self):
        unrecorded = f3_runtime.F3RuntimeIntegration._rows_unrecorded
        row = SimpleNamespace(key="script:made_up", generation=2)
        older = {"key": row.key, "generation": 1}
        for tokens, rows, expected in (
            ([], (), False),
            ([older], (), False),
            ([], (row,), True),
            ([older], (row,), True),
            ([{**older, "generation": 2}], (row,), False),
        ):
            record = SimpleNamespace(lock_tokens=tokens)
            self.assertIs(expected, unrecorded(record, rows))

    async def test_unrecorded_rows_wait_for_their_lease(self):
        """The claim is over first; the rows were taken a moment later."""

        async for stop_after in self.fresh(("rows", "rows again")):
            created = await self.stopped(stop_after)
            now = self.expiry(created) + RETRY
            rows = self.rows(created)
            live = [
                replace(i, lease_expires_at=(now + MINUTE).isoformat()) for i in rows
            ]
            end = self.runtime._terminate_expired_pre_intent
            step = self.declaration(created)
            with patch.object(self.runtime.locks, "records", return_value=live):
                self.assertFalse(end(step, now=now))
            held = [replace(rows[0], conflict_hold=True), *rows[1:]]
            with patch.object(self.runtime.locks, "records", return_value=held):
                self.assertFalse(end(step, now=now))
            self.assertFalse(self.child(created, 1).terminal)
            self.clock[0] = now
            self.assertTrue(end(step, now=now))
            self.assertEqual([], self.rows(created))


if __name__ == "__main__":
    unittest.main()
