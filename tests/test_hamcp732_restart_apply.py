"""HAMCP-732: a governed Core restart reaches ``succeeded_verified``.

The restart itself takes Core authority away. Losing it after the durable
intent is "still waiting" up to the evidence deadline: nothing is read without
authority, the restart is never sent again, and the task settles only from a
read made once authority is back, or at the deadline.

The Core runtime is the real one over synthetic transports; the lifecycle
provider is synthetic and closes the Core connection when it is sent the
restart, which is what Home Assistant does.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime
from ha_mcp_engineering.errors import (
    ErrorCode,
    GovernanceError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.governance import operational_lifecycle
from ha_mcp_engineering.ha_core_readmission import CoreRuntime
from ha_mcp_engineering.ha_core_readmission.runtime import (
    CORE_ADMITTED_RETIREMENT_CAPACITY,
)
from ha_mcp_engineering.request_context import mark_provider_frame_written
from tests import test_f3_runtime_integration as integration
from tests.f3_operational_fixtures import ProductRuntimeSnapshot, StoreReads
from tests.hamcp209_fixtures import SyntheticRest, SyntheticWebSocket
from tests.hamcp805_dependency_house import DependencyHouse, DependencyHouseSize
from tests.support.core_gate import reconcile_through_gate
from tests.support.core_signed_reference_required import signed_reference_required
from tests import test_hamcp644_restart_start_evidence as start_evidence
from tests import test_hamcp798_core_authority_retired_audit as retired_audit
from tests import test_ha_core_2026_9_integration as core_tests
from tests import test_hamcp797_window_recovery as window_recovery
from tests.test_hamcp276_dispatch_authority import signed_core
from tests.test_hamcp797_window_recovery import ADMIN

EVIDENCE_SECONDS = 1800


class _RestartFixture(integration.F3OperationalActivationTests):
    """The F3 operational fixture, without its tests, on a real Core runtime."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.authority = await signed_core(self)
        self.clock.value = datetime.now(timezone.utc)
        self.runtime.core_runtime = self.authority.core
        self.sent_at = []
        send = self.lifecycle.dispatch_home_assistant_restart

        async def restart(*, before_dispatch):
            result = await send(before_dispatch=before_dispatch)
            self.sent_at.append(self.clock.value)
            self.lose_core()
            return result

        self.lifecycle.dispatch_home_assistant_restart = restart

    def lose_core(self, close_cause="server_closed"):
        self.authority.core.request_reconciliation(
            connection_changed=True, close_cause=close_cause
        )

    async def restore_core(self):
        restored = await reconcile_through_gate(self.authority.core, "failure_retry")
        self.assertEqual("restored", restored["recovery"]["recovery_state"])

    async def apply_restart(self):
        plan = await self._grant(
            await self.service.create_home_assistant_restart_plan()
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        return plan, result, declaration

    def child(self, declaration):
        return self.runtime.children.get(declaration["child_id"])

    def state(self, result):
        return self.service.get_execution_task(result["task_id"])["state"]

    async def sweep(self, *, seconds=30):
        self.clock.advance(seconds=seconds)
        await self.runtime.recover_once("periodic")


for _name in dir(_RestartFixture):
    if _name.startswith("test_"):
        setattr(_RestartFixture, _name, None)


class AdmittedRetirementRecordTests(unittest.IsolatedAsyncioTestCase):
    """The Core runtime's own bounded record of admitted authority it retired."""

    async def asyncTearDown(self):
        task = self.core._connection_monitor_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def admit(self, *, evidence=True):
        snapshot = core_tests._core_2026_9_snapshot()
        if not evidence:
            snapshot["capability_evidence"] = []
        self.source = retired_audit._WatchedSource(snapshot)
        self.core = CoreRuntime()
        self.core.configure(object(), source=self.source)
        await self.core.reconcile_once("startup")
        self.assertIs(self.core.acquire(retired_audit.CAPABILITY) is not None, evidence)

    async def lose(self, cause):
        self.source.cause = cause
        self.source.lost.set()
        await retired_audit._settle()
        self.assertFalse(self.core.initialized)

    async def test_a_retirement_is_recorded_with_its_cause_and_full_time(self):
        for cause in sorted(retired_audit.CLOSE_CAUSES):
            with self.subTest(cause=cause):
                await self.admit()
                self.assertEqual((), self.core.admitted_retirements())
                before = datetime.now(timezone.utc)
                await self.lose(cause)
                after = datetime.now(timezone.utc)
                ((at, recorded),) = self.core.admitted_retirements()
                self.assertEqual(cause, recorded)
                self.assertEqual(timedelta(0), at.utcoffset())
                # Not cut to the whole seconds health shows.
                self.assertTrue(before <= at <= after, (before, at, after))
                self.assertEqual(self.core._last_retirement_at, at)

    async def test_a_generation_that_was_never_admitted_is_not_recorded(self):
        await self.admit(evidence=False)
        self.core.request_reconciliation(
            connection_changed=True, close_cause="server_closed"
        )
        # Health still names this retirement; the record does not.
        recovery = self.core.health_projection()["recovery"]
        self.assertEqual("server_closed", recovery["last_retirement_close_cause"])
        self.assertEqual((), self.core.admitted_retirements())

    async def test_a_version_change_is_recorded_as_other(self):
        await self.admit()
        self.assertTrue(self.core._retire_observed_version_change("2026.9.9"))
        ((_at, cause),) = self.core.admitted_retirements()
        self.assertEqual("other", cause)

    async def test_a_later_retirement_keeps_the_earlier_one(self):
        await self.admit()
        await self.lose("server_closed")
        (first,) = self.core.admitted_retirements()
        await reconcile_through_gate(self.core, "failure_retry")
        self.assertIsNotNone(self.core.acquire(retired_audit.CAPABILITY))
        await self.lose("auth_failed")
        records = self.core.admitted_retirements()
        self.assertEqual(2, len(records))
        kept, last = records
        self.assertEqual(first, kept)
        self.assertEqual("auth_failed", last[1])
        self.assertLess(kept[0], last[0])

    async def test_only_the_last_sixteen_are_kept(self):
        await self.admit()
        self.assertEqual(16, CORE_ADMITTED_RETIREMENT_CAPACITY)
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        times = [start + timedelta(seconds=n) for n in range(18)]
        for number, at in enumerate(times, 1):
            with self.core._lock:
                self.core._retirement_record_locked(
                    "core_connection_changed", 1, at, admitted=True,
                    close_cause="server_closed",
                )
            self.assertEqual(min(number, 16), len(self.core.admitted_retirements()))
        self.assertEqual(times[2:], [at for at, _ in self.core.admitted_retirements()])

    async def test_the_record_survives_a_reconfiguration_but_not_a_new_runtime(self):
        await self.admit()
        await self.lose("transport_error")
        record = self.core.admitted_retirements()
        self.assertEqual(1, len(record))
        self.core.configure(object(), source=self.source)
        self.assertEqual(record, self.core.admitted_retirements())
        self.assertEqual((), CoreRuntime().admitted_retirements())

    async def test_the_record_is_read_only_and_not_in_health(self):
        await self.admit()
        fields = set(self.core.health_projection()["recovery"])
        await self.lose("server_closed")
        record = self.core.admitted_retirements()
        self.assertIsInstance(record, tuple)
        self.assertIsInstance(record[0], tuple)
        self.assertEqual(fields, set(self.core.health_projection()["recovery"]))
        self.assertNotIn("admitted_retirements", str(self.core.health_snapshot()))


@signed_reference_required
class RestartApplyTests(_RestartFixture):
    async def test_losing_core_authority_after_the_send_is_pending(self):
        _plan, result, declaration = await self.apply_restart()
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual("observing", result["task_state"], self.child(declaration).events[-1])
        self.assertFalse(self.child(declaration).terminal)
        # Nothing was read without authority.
        self.assertEqual(0, self.lifecycle.verification_count)

    async def test_the_restart_verifies_once_core_is_back(self):
        _plan, result, declaration = await self.apply_restart()
        for _ in range(3):
            await self.sweep()
            self.assertFalse(self.child(declaration).terminal, self.child(declaration).events[-1])
        await self.restore_core()
        for _ in range(12):
            if self.child(declaration).terminal:
                break
            await self.sweep(seconds=60)
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(1, self.child(declaration).dispatch_count)
        self.assertEqual("succeeded_verified", self.child(declaration).normalized_outcome)
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertEqual((), self.runtime.locks.records())

    async def test_reapplying_while_core_is_away_never_sends_again(self):
        plan, _result, declaration = await self.apply_restart()
        try:
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        except integration.GovernanceError:
            pass
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertFalse(self.child(declaration).terminal)

    async def test_core_never_returning_settles_at_the_deadline(self):
        _plan, result, declaration = await self.apply_restart()
        waited = timedelta()
        while waited < timedelta(seconds=EVIDENCE_SECONDS - 120):
            await self.sweep(seconds=60)
            waited += timedelta(seconds=60)
            self.assertFalse(self.child(declaration).terminal, waited)
        for _ in range(12):
            await self.sweep(seconds=60)
        self.assertEqual("manual_review_required", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(0, self.lifecycle.verification_count)


@signed_reference_required
class FullSweepOwnershipTests(_RestartFixture):
    """The production sweep runs two older reconcilers after F3 recovery.

    F3 never writes the plan-level dispatch facts the older restart reconciler
    reads, so without an owner check that one ends the parent of every pending
    F3 restart on its first pass. The control for restarts from before F3 is
    ``tests/test_beta11_restart_reconciliation.py``.
    """

    def lose_core(self, close_cause="server_closed"):
        """These cases keep Core authority; only the evidence is pending."""

    async def full_sweep(self, *, seconds=30):
        from ha_mcp_engineering import application

        self.clock.advance(seconds=seconds)
        absent = SimpleNamespace(service=None)
        with patch.multiple(
            application,
            GOVERNANCE=SimpleNamespace(service=self.service),
            FAN_OPERATIONS=absent,
            POWER_OPERATIONS=absent,
            HELPER_VALUE_OPERATIONS=absent,
            DEVICE_CONFIGURATION_OPERATIONS=absent,
        ):
            await application._run_f3_recovery_pass("periodic", strict=True)

    async def assert_verifies(self, plan, result, declaration):
        for _ in range(12):
            if self.child(declaration).terminal:
                break
            await self.full_sweep()
            self.assertIn(self.state(result), ("observing", "succeeded_verified"))
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertEqual("applied", self.service._load(plan["plan_id"]).status.value)
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual((), self.runtime.locks.records())

    async def test_a_pending_core_restart_is_left_to_f3(self):
        plan, result, declaration = await self.apply_restart()
        self.assertEqual("observing", self.state(result))
        await self.assert_verifies(plan, result, declaration)

    async def test_a_pending_addon_restart_is_left_to_f3(self):
        self.lifecycle.verification_status = "pending"
        plan = await self._grant(
            await self.service.create_addon_restart_plan(addon_slug="local_test_addon")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        self.assertEqual("observing", self.state(result))
        for _ in range(3):
            await self.full_sweep()
            self.assertEqual("observing", self.state(result))
        self.lifecycle.verification_status = "verified"
        await self.assert_verifies(plan, result, declaration)

    async def test_a_crash_between_approval_use_and_send_never_claims_a_send(self):
        plan = await self._grant(
            await self.service.create_home_assistant_restart_plan()
        )

        def stop(*_args, **_kwargs):
            raise asyncio.CancelledError("synthetic stop before the intent")

        with patch.object(self.runtime.children, "commit_dispatch_intent", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
        stored = self.service._load(plan["plan_id"])
        self.assertEqual("consumed", stored.approval.state.value)
        task = self.service.task_repository.get_for_plan(plan["plan_id"])
        (declaration,) = self.runtime.children.declarations_for_task(task.task_id)
        # On its own, the older reconciler must not end what F3 still owns.
        await self.service.reconcile_operational_plans(trigger="periodic")
        for sweep in range(4):
            failure = self.service._load(plan["plan_id"]).failure_information or {}
            self.assertIsNot(failure.get("provider_dispatch_occurred"), True, sweep)
            await self.full_sweep()
        self.assertEqual(
            "failed_pre_dispatch",
            self.service.task_repository.get(task.task_id).state.value,
        )
        self.assertEqual("cancelled_pre_dispatch", self.child(declaration).normalized_outcome)
        self.assertEqual(0, self.lifecycle.dispatch_count)
        self.assertEqual((), self.runtime.locks.records())

    async def test_the_24_hour_limit_still_ends_an_f3_restart(self):
        _plan, result, _declaration = await self.apply_restart()
        # F3 recovery is unable to settle it; only the older passes run.
        for hours, expected in ((23, "observing"), (2, "manual_review_required")):
            self.clock.advance(hours=hours)
            await self.service.reconcile_execution_tasks(trigger="periodic")
            await self.service.reconcile_operational_plans(trigger="periodic")
            self.assertEqual(expected, self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)


class _SentRestartFixture(_RestartFixture):
    """The restart also reports its written frame, which records the send time."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        # Mid-second, so a comparison cut to whole seconds shows.  Waited for
        # rather than set: a plan dated before the real Core admission is
        # refused, and the real retirement must fall after the send.
        while not 250_000 <= datetime.now(timezone.utc).microsecond < 750_000:
            await asyncio.sleep(0.02)
        self.clock.value = datetime.now(timezone.utc)
        send = self.lifecycle.dispatch_home_assistant_restart

        async def restart(*, before_dispatch):
            async def boundary():
                await before_dispatch()
                if self.frame_written:
                    mark_provider_frame_written()

            return await send(before_dispatch=boundary)

        self.frame_written = True
        self.lifecycle.dispatch_home_assistant_restart = restart

    async def apply_restart(self):
        applied = await super().apply_restart()
        self.assertEqual(1, len(self.sent_at), self.child(applied[2]).events[-1])
        return applied

    def evidence(self, declaration):
        return self.runtime.children.runtime(declaration["child_id"])["operation_evidence"]


@signed_reference_required
class RetirementEvidenceTests(_SentRestartFixture):
    """Which Core retirements are evidence of the outage, and what waiting costs."""

    def record(self, *retirements):
        self.authority.core.admitted_retirements = lambda: tuple(retirements)

    async def observed(self, offset, cause="server_closed"):
        """The outage evidence one retirement ``offset`` from the send gives."""

        self.record()
        _plan, _result, declaration = await self.apply_restart()
        self.assertFalse(self.child(declaration).terminal)
        self.record((self.sent_at[-1] + offset, cause))
        await self.sweep()
        self.assertFalse(self.child(declaration).terminal)
        self.assertEqual(0, self.lifecycle.verification_count)
        return self.evidence(declaration)["outage_observed"]

    async def test_a_retirement_just_after_the_send_counts(self):
        self.assertTrue(await self.observed(timedelta(milliseconds=200)))

    async def test_a_retirement_just_before_the_send_does_not_count(self):
        self.assertFalse(await self.observed(timedelta(milliseconds=-200)))

    async def test_a_retirement_at_the_send_does_not_count(self):
        self.assertFalse(await self.observed(timedelta(0)))

    async def test_a_retirement_at_the_deadline_counts(self):
        self.assertTrue(await self.observed(timedelta(seconds=EVIDENCE_SECONDS)))

    async def test_a_retirement_after_the_deadline_does_not_count(self):
        self.assertFalse(await self.observed(
            timedelta(seconds=EVIDENCE_SECONDS, microseconds=1)))

    async def test_a_transport_error_counts(self):
        self.assertTrue(await self.observed(timedelta(seconds=1), "transport_error"))

    async def test_a_heartbeat_timeout_counts(self):
        self.assertTrue(await self.observed(timedelta(seconds=1), "heartbeat_timeout"))

    async def test_a_refused_login_never_counts(self):
        self.assertFalse(await self.observed(timedelta(seconds=1), "auth_failed"))

    async def test_an_unnamed_cause_never_counts(self):
        self.assertFalse(await self.observed(timedelta(seconds=1), "other"))

    async def test_no_recorded_send_time_means_no_evidence(self):
        self.frame_written = False
        self.assertFalse(await self.observed(timedelta(seconds=1)))

    async def test_the_real_record_of_the_restart_itself_counts(self):
        _plan, _result, declaration = await self.apply_restart()
        ((at, cause),) = self.authority.core.admitted_retirements()
        self.assertEqual("server_closed", cause)
        self.assertGreater(at, self.sent_at[-1])
        await self.sweep()
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        self.assertEqual(0, self.lifecycle.verification_count)

    async def test_evidence_once_written_outlives_the_record(self):
        self.assertTrue(await self.observed(timedelta(seconds=1)))
        (declaration,) = self.runtime.children.all_declarations()
        self.record((self.sent_at[-1] + timedelta(seconds=2), "auth_failed"))
        await self.sweep()
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        self.record()
        await self.sweep()
        self.assertTrue(self.evidence(declaration)["outage_observed"])

    async def test_waiting_to_the_deadline_costs_no_claim_event_or_read(self):
        _plan, result, declaration = await self.apply_restart()

        def cost():
            child = self.child(declaration)
            return (child.claim_generation, len(child.events),
                    child.observation_attempts, child.verification_attempts)

        waiting = cost()
        waited = 30
        # Every production sweep of the whole wait, thirty seconds apart.
        while waited < EVIDENCE_SECONDS:
            await self.sweep()
            self.assertFalse(self.child(declaration).terminal, waited)
            self.assertEqual(waiting, cost(), waited)
            waited += 30
        for _ in range(12):
            await self.sweep(seconds=60)
        self.assertEqual("manual_review_required", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(0, self.lifecycle.verification_count)

    async def test_an_earlier_look_at_a_pending_restart_does_not_hide_it(self):
        """The evidence is kept also while the next read is not due yet."""

        with patch.object(self, "lose_core", lambda *_args: None):
            self.lifecycle.verification_status = "pending"
            _plan, _result, declaration = await self.apply_restart()
            await self.sweep(seconds=130)
        due = self.runtime.children.runtime(declaration["child_id"])["next_eligible_at"]
        self.assertGreater(datetime.fromisoformat(due), self.clock.value)
        self.assertFalse(self.evidence(declaration)["outage_observed"])
        reads = self.lifecycle.verification_count
        self.record((self.sent_at[-1] + timedelta(milliseconds=1), "server_closed"))
        await self.sweep(seconds=0)
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        self.assertEqual(reads, self.lifecycle.verification_count)

    async def test_an_outage_counts_also_beside_other_retirements(self):
        """Every kept retirement is looked at, not only the first or the last."""

        self.record()
        _plan, _result, declaration = await self.apply_restart()
        sent_at = self.sent_at[-1]
        self.record(
            (sent_at - timedelta(seconds=9), "server_closed"),
            (sent_at + timedelta(seconds=1), "server_closed"),
            (sent_at + timedelta(seconds=2), "auth_failed"),
        )
        await self.sweep()
        self.assertTrue(self.evidence(declaration)["outage_observed"])

    async def test_it_is_written_only_once(self):
        self.assertTrue(await self.observed(timedelta(seconds=1)))
        (declaration,) = self.runtime.children.all_declarations()
        with patch.object(self.runtime, "_record_operation_evidence") as write:
            await self.sweep()
        write.assert_not_called()
        self.assertTrue(self.evidence(declaration)["outage_observed"])

    async def test_an_unreadable_send_time_gives_no_evidence_and_stops_nothing(self):
        for stored in ("not a time", "2026-12-01T10:00:00"):
            with self.subTest(stored):
                await self.asyncTearDown()
                await self.asyncSetUp()
                self.record()
                _plan, result, declaration = await self.apply_restart()
                child_id = declaration["child_id"]
                self.runtime._provider_call_started_at[child_id] = stored
                self.record((self.sent_at[-1] + timedelta(seconds=1), "server_closed"))
                try:
                    await self.sweep()
                except ValueError as error:
                    self.fail(f"the sweep stopped: {error}")
                self.assertFalse(self.evidence(declaration)["outage_observed"])
                self.assertEqual("observing", self.state(result))

    async def test_only_a_sent_unsettled_core_restart_gets_it(self):
        self.record()
        _plan, _result, declaration = await self.apply_restart()
        child = self.child(declaration)
        self.record((self.sent_at[-1] + timedelta(seconds=1), "server_closed"))
        core = self.authority.core
        with patch.object(self.runtime, "_record_operation_evidence") as write:
            for name, core_runtime, other, record in (
                ("another operation", core,
                 {**declaration, "capability_id": "restart_addon"}, child),
                ("no child record", core, declaration, None),
                ("not sent", core, declaration, replace(child, dispatch_intent=None)),
                ("settled", core, declaration, replace(child, terminal=True)),
                ("no Core runtime", None, declaration, child),
            ):
                with self.subTest(name), patch.object(
                    self.runtime, "core_runtime", core_runtime
                ):
                    try:
                        self.runtime._record_core_outage(other, record)
                    except Exception as error:  # noqa: BLE001 - it stops the sweep
                        self.fail(f"{type(error).__name__}: {error}")
                    write.assert_not_called()
            self.runtime._record_core_outage(declaration, child)
            write.assert_called_once_with(outage_observed=True)

    async def test_the_write_names_its_child_only_while_it_runs(self):
        self.record()
        _plan, _result, declaration = await self.apply_restart()
        self.record((self.sent_at[-1] + timedelta(seconds=1), "server_closed"))
        named = []

        def fails(**_values):
            named.append(runtime_module._ACTIVE_F3_CHILD.get())
            raise OSError("synthetic storage failure")

        with patch.object(self.runtime, "_record_operation_evidence", fails):
            with self.assertRaises(OSError):
                self.runtime._record_core_outage(declaration, self.child(declaration))
        self.assertEqual([declaration["child_id"]], named)
        self.assertIsNone(runtime_module._ACTIVE_F3_CHILD.get())


@signed_reference_required
class NotAdmittedTests(_SentRestartFixture):
    """Core authority is away and no restart window is open.

    That is Core answering again while it is still starting: it is connected,
    but what it reports is not complete enough to be admitted.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.hidden = patch.object(
            self.authority.core, "_authority_provider", return_value=()
        )
        for name in ("dispatch_home_assistant_restart", "dispatch_reload"):
            self.not_admitted_after(name)

    def not_admitted_after(self, name):
        send = getattr(self.lifecycle, name)

        async def sent(*args, **kwargs):
            result = await send(*args, **kwargs)
            await self.not_admitted()
            return result

        setattr(self.lifecycle, name, sent)

    async def not_admitted(self):
        self.hidden.start()
        self.addCleanup(self.hidden.stop)
        await self.authority.core.reconcile_once("periodic")
        self.assert_not_admitted()

    def assert_not_admitted(self):
        core = self.authority.core
        self.assertEqual({}, runtime_module._open_core_recovery_window(core))
        self.assertFalse(
            core.route_status(runtime_module._CORE_RESTART_REQUIREMENTS)["available"]
        )

    def cost(self, declaration):
        child = self.child(declaration)
        return (child.claim_generation, len(child.events),
                child.observation_attempts, child.verification_attempts)

    async def test_it_waits_without_a_claim_up_to_the_deadline(self):
        _plan, result, declaration = await self.apply_restart()
        self.assertEqual("observing", self.state(result))
        waiting, waited = self.cost(declaration), 30
        while waited < EVIDENCE_SECONDS:
            await self.sweep()
            self.assertEqual(waiting, self.cost(declaration), waited)
            waited += 30
        self.assert_not_admitted()
        for _ in range(12):
            await self.sweep(seconds=60)
        self.assertEqual("manual_review_required", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(0, self.lifecycle.verification_count)
        # A real hold, as before: nothing shows that the restart is over.
        self.assertTrue(all(row.conflict_hold for row in self.runtime.locks.records()))
        self.assertEqual(1, len(self.runtime.locks.records()))

    async def test_it_verifies_once_core_is_admitted(self):
        _plan, result, declaration = await self.apply_restart()
        for _ in range(6):
            await self.sweep(seconds=60)
        self.hidden.stop()
        await self.restore_core()
        for _ in range(12):
            if self.child(declaration).terminal:
                break
            await self.sweep(seconds=60)
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual((), self.runtime.locks.records())

    async def test_no_other_operation_waits(self):
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assert_not_admitted()
        self.assertEqual("manual_review_required", result["task_state"])
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(0, self.lifecycle.verification_count)

    def assert_refused(self, error):
        self.assertEqual(ErrorCode.PROVIDER_UNAVAILABLE, error.code)
        self.assertIs(error.retryable, True)
        # The same two keys as a refusal inside a restart window.
        for key in ("reason", "reason_code"):
            self.assertEqual("core_authority_recovering", error.details.get(key), key)
        self.assertIs(error.details["execution_state_persisted"], True)
        self.assertIs(error.details["provider_dispatch_occurred"], True)

    async def test_a_reapply_is_refused_as_waiting(self):
        plan, result, declaration = await self.apply_restart()
        waiting = self.cost(declaration)
        for _ in range(2):
            self.clock.advance(minutes=5)
            with self.assertRaises(GovernanceError) as refused:
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
            self.assert_refused(refused.exception)
        self.assertEqual(waiting, self.cost(declaration))
        self.assertEqual("observing", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_an_administrators_recheck_is_refused_as_waiting(self):
        _plan, _result, declaration = await self.apply_restart()
        self.clock.advance(minutes=5)
        waiting = self.cost(declaration)
        for action in ("rerun_observation", "rerun_verification"):
            state = self.runtime.children.runtime(declaration["child_id"])
            with self.subTest(action):
                with self.assertRaises(GovernanceError) as refused:
                    await self.runtime.reconcile_child(
                        child_id=declaration["child_id"],
                        action=action,
                        record_generation=state["record_generation"],
                        prepared_hash=declaration["prepared_operation_hash"],
                        hold_generation_binding="",
                        authorized_principal=ADMIN,
                    )
                self.assert_refused(refused.exception)
        self.assertEqual(waiting, self.cost(declaration))
        self.assertEqual(0, self.lifecycle.verification_count)

    async def test_authority_lost_after_the_check_gives_the_claim_back(self):
        """The check still saw Core; the read itself then finds it away."""

        _plan, result, declaration = await self.apply_restart()
        before = self.child(declaration)
        with patch.object(self.runtime, "_core_is_away", return_value=False):
            await self.sweep(seconds=150)
        child = self.child(declaration)
        self.assertEqual("observing", self.state(result))
        self.assertGreater(child.claim_generation, before.claim_generation)
        self.assertIn("execution_claim_yielded",
                      [event["event_type"] for event in child.events])
        self.assertEqual(before.observation_attempts, child.observation_attempts)
        self.assertEqual(0, self.lifecycle.verification_count)

    async def test_doubt_about_core_adds_no_wait(self):
        _plan, _result, declaration = await self.apply_restart()
        away = self.runtime._core_is_away
        self.assertTrue(away(declaration))
        self.assertFalse(away({**declaration, "capability_id": "reload_automations"}))
        core = self.authority.core
        with patch.object(core, "route_status", side_effect=RuntimeError("unreadable")):
            self.assertFalse(away(declaration))
        with patch.object(core, "route_status", return_value={"available": None}):
            self.assertFalse(away(declaration))
        with patch.object(self.runtime, "core_runtime", None):
            self.assertFalse(away(declaration))


@signed_reference_required
class NothingWaitsTests(window_recovery._WindowFixture):
    """Another operation, with Core admitted and no restart window open."""

    async def test_a_reapply_goes_on_with_a_step_that_was_never_sent(self):
        await self.use_signed_core()
        entities = (window_recovery.window.PORCH, window_recovery.window.HALL)
        for entity_id in entities:
            self.add_entity(entity_id)
        created = await self.service.create_entity_availability_exposure_plan(
            {"operation": "disable", "entity_ids": list(entities)}
        )
        await self.approve(created)
        children = self.runtime.children
        commit, commits = children.commit_dispatch_intent, []

        def stop_at_the_second(*args, **kwargs):
            commits.append(args)
            if len(commits) == 2:
                raise asyncio.CancelledError("synthetic stop before the intent")
            return commit(*args, **kwargs)

        with patch.object(children, "commit_dispatch_intent", stop_at_the_second):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(created)
        task = self.service.task_repository.get_for_plan(created["plan_id"])
        first, second = children.declarations_for_task(task.task_id)
        self.assertEqual(1, self.record(first).dispatch_count)
        self.assertIsNone(self.record(second).dispatch_intent)
        self.clock[0] += timedelta(minutes=5)
        try:
            await self.apply(created)
        except GovernanceError as error:
            self.fail(f"the reapply was refused: {error.details}")
        self.assertEqual(
            [("succeeded_verified", 1)] * 2,
            [
                (record.normalized_outcome, record.dispatch_count)
                for record in (self.record(first), self.record(second))
            ],
        )


class _RealGatewayFixture(_SentRestartFixture):
    """The shipped lifecycle gateway verifies; only its transport is synthetic.

    The fixture gateway of the other cases reports the outage by itself, so it
    cannot show that an outage alone is not success.

    The plan's baseline and the check take their runtime values from the
    product's own function, over this fixture's plan store and over a dependency
    index that is built before the restart and hears of a lost Core connection.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.identity = {"location_name": "Test Home", "version": "2026.7.4"}
        self.validation = {"status": "valid"}
        self.entries = []
        self.unavailable_reads = 0
        self.config_reads = 0
        test = self

        class Rest(start_evidence.FakeRest):
            async def request(self, method, path, *args, **kwargs):
                if str(path).startswith("/logbook/"):
                    self.logbook = list(test.entries)
                    return await super().request(method, path, *args, **kwargs)
                test.config_reads += 1
                if test.unavailable_reads:
                    test.unavailable_reads -= 1
                    raise HomeAssistantUnavailableError()
                return dict(test.identity)

        async def validation():
            return dict(self.validation)

        self.rest = Rest()
        real = start_evidence.gateway(self.rest)
        await self.build_index()
        real.runtime_snapshot = self.snapshot = ProductRuntimeSnapshot(
            Path(self.temp.name), service=self.service, dependency=self.dependency
        )
        planning = self.lifecycle.planning_evidence

        async def planned(operation, target, **kwargs):
            self.lifecycle.runtime = self.snapshot()
            return await planning(operation, target, **kwargs)

        self.lifecycle.planning_evidence = planned
        real.configuration_validation = validation
        self.checks = []

        async def verify(**kwargs):
            self.checked_baseline = kwargs["baseline"]
            self.checks.append(await real.verify_home_assistant_restart(**kwargs))
            return self.checks[-1]

        self.lifecycle.verify_home_assistant_restart = verify
        interval = patch.object(
            operational_lifecycle, "RESTART_DISRUPTION_PROBE_INTERVAL_SECONDS", 0
        )
        interval.start()
        self.addCleanup(interval.stop)

    async def build_index(self):
        """A complete index, dropped by the listener the product registers."""

        house = DependencyHouse(
            DependencyHouseSize(states=60, registry=80, automations=5)
        )
        self.dependency = DependencyAnalysisRuntime()
        self.dependency.configure(
            SyntheticRest(house),
            SyntheticWebSocket(house),
            secret="synthetic",
            core_runtime=self.authority.core,
        )
        self.addAsyncCleanup(self.dependency.shutdown)
        index = self.dependency.require().index
        # Reads of the synthetic house need no Core lease.
        index.build_scope = None

        async def reachable():
            return None

        index.configure_prewarm(enabled=True)
        self.assertTrue(await index.prewarm(reachable))

    def index_states(self):
        values = self.snapshot()
        return values["dependency_index_state"], values["dependency_prewarm_state"]

    def started(self, seconds):
        """Core's own start entry, ``seconds`` from the send."""

        when = self.sent_at[-1] + timedelta(seconds=seconds)
        return start_evidence.started(0, when=when.isoformat())

    async def restart_with_outage(self):
        raise NotImplementedError

    async def assert_waits(self, result, declaration):
        for _ in range(6):
            await self.sweep(seconds=60)
            self.assertFalse(self.child(declaration).terminal,
                             self.child(declaration).events[-1])
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        self.assertEqual("observing", self.state(result))
        self.assertGreater(self.config_reads, 0)

    async def assert_verifies(self, result, declaration):
        for _ in range(12):
            if self.child(declaration).terminal:
                break
            await self.sweep(seconds=60)
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)
        self.assertEqual(1, self.child(declaration).dispatch_count)
        self.assertEqual((), self.runtime.locks.records())


class _OutageCases:
    """The same rules for each source of the outage evidence."""

    async def test_an_outage_and_a_later_start_entry_verify(self):
        result, declaration = await self.restart_with_outage()
        self.entries = [self.started(20)]
        await self.assert_verifies(result, declaration)

    async def test_an_outage_without_a_start_entry_never_verifies(self):
        result, declaration = await self.restart_with_outage()
        await self.assert_waits(result, declaration)
        self.assertGreater(len(self.rest.logbook_reads), 0)
        for _ in range(40):
            await self.sweep(seconds=60)
        self.assertEqual("manual_review_required", self.state(result))
        self.assertEqual(1, self.lifecycle.dispatch_count)

    async def test_a_start_entry_from_before_the_send_does_not_verify(self):
        result, declaration = await self.restart_with_outage()
        self.entries = [self.started(-0.2), self.started(0)]
        await self.assert_waits(result, declaration)
        # The entry was all that was missing.
        self.entries.append(self.started(0.2))
        await self.assert_verifies(result, declaration)

    async def test_another_identity_does_not_verify(self):
        result, declaration = await self.restart_with_outage()
        self.entries = [self.started(20)]
        self.identity["location_name"] = "Other Home"
        await self.assert_waits(result, declaration)
        self.identity["location_name"] = "Test Home"
        await self.assert_verifies(result, declaration)

    async def test_an_invalid_configuration_does_not_verify(self):
        result, declaration = await self.restart_with_outage()
        self.entries = [self.started(20)]
        self.validation["status"] = "invalid"
        await self.assert_waits(result, declaration)
        self.validation["status"] = "valid"
        await self.assert_verifies(result, declaration)


@signed_reference_required
class ProbedOutageTests(_OutageCases, _RealGatewayFixture):
    """Control: Core authority is kept and the gateway's own probe sees the outage."""

    def lose_core(self, close_cause="server_closed"):
        """The probe is the only source here."""

    async def restart_with_outage(self):
        self.unavailable_reads = 1
        _plan, result, declaration = await self.apply_restart()
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        return result, declaration

    async def test_no_outage_never_verifies_despite_a_start_entry(self):
        _plan, result, declaration = await self.apply_restart()
        self.entries = [self.started(20)]
        for _ in range(6):
            await self.sweep(seconds=60)
        self.assertFalse(self.evidence(declaration)["outage_observed"])
        self.assertEqual("observing", self.state(result))
        self.assertEqual([], self.rest.logbook_reads)


@signed_reference_required
class RetiredOutageTests(_OutageCases, _RealGatewayFixture):
    """The outage is known only from the Core runtime's record.

    Every REST read answers, so the gateway's probe never sees an outage.
    """

    close_cause = "server_closed"

    def lose_core(self, close_cause=None):
        super().lose_core(close_cause or self.close_cause)

    async def restart_with_outage(self):
        _plan, result, declaration = await self.apply_restart()
        await self.sweep()
        self.assertFalse(self.child(declaration).terminal)
        self.assertEqual(0, self.config_reads)
        await self.restore_core()
        return result, declaration

    async def test_the_outage_drops_the_index_and_the_restart_still_verifies(self):
        """2.21.1 test 3 (HAMCP-961): nobody has to read the index first."""

        self.assertEqual(("valid", "complete"), self.index_states())
        result, declaration = await self.restart_with_outage()
        self.assertEqual("invalidated", self.index_states()[0])
        self.entries = [self.started(20)]
        await self.assert_verifies(result, declaration)
        # The proof reports the state it saw; it did not wait for a new index.
        self.assertEqual(
            "invalidated",
            self.checks[-1]["evidence"]["runtime_checks"]["dependency_index_state"],
        )
        self.assertEqual("invalidated", self.index_states()[0])

    async def ended_plan(self):
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        done = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", done["task_state"])
        self.lifecycle.dispatch_count = 0

    async def test_one_plan_fewer_at_the_check_still_verifies(self):
        """2.21.1 test 2b (HAMCP-960): ended plans are removed by their age."""

        # The restart plan records the count before it is itself stored, so two
        # ended plans have to go for the check to see one fewer.
        await self.ended_plan()
        await self.ended_plan()
        planned = self.snapshot()["governance_plan_count"]
        result, declaration = await self.restart_with_outage()
        # Core's retirements are in real time, so only the cleanup is late.
        late = self.clock.value + timedelta(days=91)
        with patch.object(self.service, "now", lambda: late):
            self.service.run_retention_cleanup()
        self.assertEqual(planned - 1, self.snapshot()["governance_plan_count"])
        # The index is back, so the count is the only thing that differs.
        await self.dependency.require().index.get()
        self.entries = [self.started(20)]
        await self.assert_verifies(result, declaration)
        baseline = self.checked_baseline["runtime"]["governance_plan_count"]
        checks = self.checks[-1]["evidence"]["runtime_checks"]
        self.assertEqual(
            (planned, planned - 1), (baseline, checks["governance_plan_count"])
        )

    async def restart_steps(self, ended):
        """What each step of one restart reads, after ``ended`` ended plans."""

        for _ in range(ended):
            await self.ended_plan()
        steps = {
            name: StoreReads(self.service)
            for name in ("snapshot", "planning", "apply", "check")
        }
        with steps["snapshot"]:
            self.snapshot()
        with steps["planning"]:
            created = await self.service.create_home_assistant_restart_plan()
        plan = await self._grant(created)
        with steps["apply"]:
            result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        await self.sweep()
        await self.restore_core()
        self.entries = [self.started(20)]
        (declaration,) = self.runtime.children.declarations_for_task(result["task_id"])
        with steps["check"]:
            for _ in range(12):
                if self.child(declaration).terminal:
                    break
                await self.sweep(seconds=60)
        self.assertEqual("succeeded_verified", self.state(result))
        self.assertGreater(steps["check"].plans, 0)
        return steps

    async def test_a_restart_reads_the_same_records_in_any_store(self):
        """2.21.1 test 1 (HAMCP-959); the first store has no ended plan."""

        small = await self.restart_steps(0)
        await self.asyncTearDown()
        await self.asyncSetUp()
        larger = await self.restart_steps(6)
        for step, reads in larger.items():
            with self.subTest(step=step, small=small[step].records):
                self.assertEqual((0, 0), (reads.scans, reads.rebuilds))
                self.assertEqual(small[step].plans, reads.plans)
                # The sweep's walk over earlier children meets the waiting one
                # once more or not, by the order of their random ids.
                self.assertIn(
                    reads.tasks - small[step].tasks,
                    {0, 1} if step == "check" else {0},
                )
        self.assertEqual((0, 0), larger["snapshot"].records)
        self.assertEqual((0, 0), larger["planning"].records)

    async def test_a_damaged_store_or_a_failed_audit_write_never_verifies(self):
        """2.21.1 test 4: what the proof still compares."""

        result, declaration = await self.restart_with_outage()
        await self.dependency.require().index.get()
        self.entries = [self.started(20)]
        real = self.service.repository.health
        with patch.object(
            self.service.repository, "health",
            lambda **kwargs: {**real(**kwargs), "status": "degraded"},
        ):
            await self.assert_waits(result, declaration)
        self.assertEqual(["governance_storage"], self.checks[-1]["mismatch_fields"])
        with patch.object(self.snapshot.audit, "write_failures", 1):
            await self.assert_waits(result, declaration)
        self.assertIn("audit_continuity", self.checks[-1]["mismatch_fields"])
        # They were all that was missing.
        await self.assert_verifies(result, declaration)

    async def test_a_refused_login_is_no_outage_even_with_a_start_entry(self):
        self.close_cause = "auth_failed"
        result, declaration = await self.restart_with_outage()
        self.entries = [self.started(20)]
        for _ in range(6):
            await self.sweep(seconds=60)
        self.assertFalse(self.evidence(declaration)["outage_observed"])
        self.assertEqual("observing", self.state(result))
        self.assertEqual([], self.rest.logbook_reads)

    async def restart_without_a_sweep(self):
        """Core is back and shows its start entry; no sweep ran since the send."""
        plan, result, declaration = await self.apply_restart()
        await self.restore_core()
        self.entries = [self.started(20)]
        self.clock.advance(seconds=130)
        self.assertFalse(self.evidence(declaration)["outage_observed"])
        self.assertEqual(0, self.config_reads)
        return plan, result, declaration

    async def assert_first_read_counts(self, result, declaration):
        """The first read already knew the outage, so it read the logbook."""
        self.assertEqual(1, self.child(declaration).observation_attempts)
        self.assertEqual(1, len(self.rest.logbook_reads))
        self.assertTrue(self.evidence(declaration)["outage_observed"])
        await self.assert_verifies(result, declaration)

    async def test_an_administrators_recheck_before_any_sweep_knows_the_outage(self):
        _plan, result, declaration = await self.restart_without_a_sweep()
        state = self.runtime.children.runtime(declaration["child_id"])
        await self.runtime.reconcile_child(
            child_id=declaration["child_id"],
            action="rerun_observation",
            record_generation=state["record_generation"],
            prepared_hash=declaration["prepared_operation_hash"],
            hold_generation_binding="",
            authorized_principal=ADMIN,
        )
        await self.assert_first_read_counts(result, declaration)

    async def test_a_second_apply_before_any_sweep_knows_the_outage(self):
        plan, result, declaration = await self.restart_without_a_sweep()
        await self.service.apply(plan["plan_id"], plan["plan_hash"])
        await self.assert_first_read_counts(result, declaration)

    async def test_a_checkpointed_child_knows_the_outage_without_discovery(self):
        """An interrupted sweep left it listed; the next reads it before discovery."""
        _plan, result, declaration = await self.restart_without_a_sweep()
        children = self.runtime.children
        children.replace_active_recovery_checkpoint(
            expected=children.active_recovery_checkpoint(),
            next_checkpoint=children.active_recovery_checkpoint_for_candidates(
                (declaration,)
            ),
        )
        await self.sweep()
        await self.assert_first_read_counts(result, declaration)

    async def test_a_refused_readback_stores_no_outage(self):
        plan, _result, declaration = await self.restart_without_a_sweep()
        plan = self.service._load(plan["plan_id"])
        task = self.service.task_repository.get_for_plan(plan.plan_id)
        child_id, children = declaration["child_id"], self.runtime.children
        (operation,), requests = await self.runtime._load_prepared(
            plan, task, readback_child_id=child_id
        )
        before, record = children.runtime(child_id), self.child(declaration)
        for name, claimed, locks, stored in (
            ("other locks", declaration, (), record),
            ("another request", {**declaration, "request_id": "another-request"},
             requests, record),
            ("sent twice", declaration, requests, replace(record, dispatch_count=2)),
            ("not sent", declaration, requests, replace(record, dispatch_intent=None)),
        ):
            with self.subTest(name), patch.object(children, "get", return_value=stored):
                with self.assertRaises(GovernanceError) as refused:
                    await self.runtime._execute_child(
                        plan, task, claimed, operation, locks, readback_only=True
                    )
                self.assertEqual(ErrorCode.POLICY_SNAPSHOT_MISMATCH, refused.exception.code)
                self.assertEqual(before, children.runtime(child_id))
        self.assertEqual(0, self.config_reads)
        # Control: the same call with the stored binding keeps it.
        await self.runtime._execute_child(
            plan, task, declaration, operation, requests, readback_only=True
        )
        self.assertTrue(self.evidence(declaration)["outage_observed"])

    async def test_the_first_send_stores_no_outage(self):
        try:
            _plan, result, declaration = await self.apply_restart()
        except Exception as error:  # noqa: BLE001 - there is no record yet
            self.fail(f"the first apply stopped: {type(error).__name__}: {error}")
        ((lost_at, cause),) = self.authority.core.admitted_retirements()
        self.assertEqual("server_closed", cause)
        self.assertLess(self.sent_at[-1], lost_at)
        self.assertFalse(self.evidence(declaration)["outage_observed"])
        self.assertEqual("observing", self.state(result))


if __name__ == "__main__":
    unittest.main()
