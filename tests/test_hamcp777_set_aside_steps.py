"""HAMCP-777: a damaged change is set aside; its step ends by the same rules.

Each test makes one real change through F3, damages its stored plan or task,
and opens the store again with the start's own survey, stores and lock proof.
Every one of the five timed operations is covered. The gateways are synthetic
and count what is sent; nothing here talks to a Home Assistant.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import dataclasses
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests import test_hamcp797_timed_hold_each_operation as timed

from ha_mcp_engineering.f3 import models
from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.f3.operational_adapter import (
    OperationalAdapterError,
    OperationalAdministrationAdapter,
)
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.f3_runtime.repository import (
    ChildExecutionRepository,
    ExecutionRecordCorrupt,
)
from ha_mcp_engineering.f3_runtime.runtime import (
    F3RuntimeIntegration,
    RuntimeLockStore,
    publish_set_aside_locks,
)
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.storage import move_to_quarantine
from ha_mcp_engineering.governance.task_storage import (
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

DAY = timedelta(hours=24)
MANUAL = "manual_review_required"


class _Stop(BaseException):
    """The process ends here."""


def _corrupt(path, _root):
    path.write_text("{", encoding="utf-8")


def _unreadable(path, _root):
    path.unlink()
    path.mkdir()


def _quarantined(path, _root):
    """Only the copy that an earlier version moved away is left."""

    path.write_text("{", encoding="utf-8")
    quarantine = path.parent / "quarantine"
    quarantine.mkdir(exist_ok=True)
    assert move_to_quarantine(path, quarantine) == "moved"


def _other_id(path):
    own = path.stem.rpartition(".")[2]
    return own, own[:-1] + ("0" if own[-1] != "0" else "1")


def _foreign(path, _root):
    """The file holds another valid record: its own, under another id."""

    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(*_other_id(path)), encoding="utf-8")


def _generation(state, rows):
    rows[-1]["generation"] = state["next_generation"]
    state["next_generation"] += 1


def _owner(_state, rows):
    rows[-1]["owner_id"] = "another-owner"


def _mode(_state, rows):
    rows[-1]["mode"] = "shared" if rows[-1]["mode"] == "exclusive" else "exclusive"


def _one_gone(state, rows):
    state["records"].remove(rows[-1])


def _all_gone(state, rows):
    state["records"] = [row for row in state["records"] if row not in rows]


CHANGED_ROWS = (_generation, _owner, _mode, _one_gone, _all_gone)

# What becomes of the locks of a step that is set aside, for the five timed
# operations: by the outcome it ended with, and by the state of its rows.
# Written by hand, so an outcome that is added has to be decided here.
#   none      nothing is owed or reserved
#   lease     the rows go when their lease has expired; no release entry
#   stay      the rows stay until the whole add-on backup is restored
#   24 hours  the rows go 24 hours after the send, with one release entry
# "hold": the hold is stored, the note of it in the child's record is not.
# "recorded hold": both are, as after a hold that was made as a whole.
ROW_STATES = ("no row", "exact", "changed", "hold", "recorded hold")
_ENDED_NEVER_SENT = _ENDED_SENT = ("none", "lease", "stay", "stay", "stay")
ENDED_NEVER_SENT = {
    "succeeded_verified": _ENDED_NEVER_SENT,
    "failed_pre_dispatch": _ENDED_NEVER_SENT,
    "preflight_rejected": _ENDED_NEVER_SENT,
    "provider_unavailable_pre_dispatch": _ENDED_NEVER_SENT,
    "cancelled_pre_dispatch": _ENDED_NEVER_SENT,
    "lock_conflict": _ENDED_NEVER_SENT,
}
ENDED_SENT = {
    "succeeded_verified": _ENDED_SENT,
    "verification_mismatch": _ENDED_SENT,
    "dispatch_failed_confirmed": _ENDED_SENT,
    "failed_post_dispatch": _ENDED_SENT,
    "manual_review_required": (
        "none", "24 hours", "stay", "24 hours", "24 hours"),
}
# Outcomes that are only ever stored while the step has not ended.
NOT_ENDED = {"dispatch_indeterminate", "observing"}


DAMAGES = {
    "corrupt": _corrupt,
    "unreadable": _unreadable,
    "quarantined": _quarantined,
    "wrong identity": _foreign,
}


class _SetAside:
    """One sent or ended step, and starts on copies of its store."""

    def gateways(self):
        return {"lifecycle_gateway": self.lifecycle}

    def sends(self):
        return self.lifecycle.dispatch_count

    def forget_sends(self, count):
        self.lifecycle.dispatch_count = count

    def never_confirmed(self):
        self.lifecycle.mode = "ambiguous"
        self.lifecycle.verification_status = "pending"

    async def make(self):
        """One sent step without a known result."""

        self.never_confirmed()
        plan = await self.granted(self.service)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("observing", result["task_state"])
        self.remember(plan["plan_id"], result["task_id"])
        return self

    def remember(self, plan_id, task_id):
        runtime = self.service.f3_runtime
        self.plan_id, self.task_id = plan_id, task_id
        (self.declaration,) = runtime.children.declarations_for_task(task_id)
        self.child_id = self.declaration["child_id"]
        self.source = Path(self.service.repository.root)
        record = runtime.children.get(self.child_id)
        self.sent_at = (
            None if record.dispatch_intent is None
            else datetime.fromisoformat(record.dispatch_intent["committed_at"]))
        self.sent = self.sends()

    def confirmed_failure(self, result):
        return dataclasses.replace(
            result, confirmed_failure=True, response_received=True,
            provider_operation_id=None)

    def answering(self, outcome):
        """The strategy of the operation, with the answer for this outcome."""

        harness, original = self, OperationalAdministrationAdapter._strategy
        status = {"verification_mismatch": "failed",
                  "succeeded_verified": "verified",
                  MANUAL: "manual_review"}.get(outcome)

        class Answering:
            def __init__(self, strategy):
                self.strategy = strategy

            def __getattr__(self, name):
                return getattr(self.strategy, name)

            async def preflight_evidence(self, operation):
                found = await self.strategy.preflight_evidence(operation)
                if outcome == "preflight_rejected":
                    return False, "stale_baseline", ("baseline",), found[3]
                if outcome == "provider_unavailable_pre_dispatch":
                    return False, "provider_unavailable", (), None
                return found

            async def observe(self, operation, **options):
                found = await self.strategy.observe(operation, **options)
                return found if status is None else dataclasses.replace(
                    found, status=status)

            async def dispatch(self, *args, **options):
                found = await self.strategy.dispatch(*args, **options)
                return (harness.confirmed_failure(found)
                        if outcome == "dispatch_failed_confirmed" else found)

        return lambda adapter, operation: Answering(original(adapter, operation))

    async def make_ended(self, outcome, *, stop_before_the_send=False):
        """One step that ended like this, and the process ended right there.

        Its locks are still in the store: that is what a later start finds.
        """

        plan = await self.granted(self.service)
        stops = [
            patch.object(RuntimeLockStore, "release", side_effect=_Stop()),
            patch.object(RuntimeLockStore, "promote_to_conflict_hold",
                         side_effect=_Stop()),
            patch.object(SharedOperationExecutor, "_release_safely",
                         side_effect=_Stop()),
            patch.object(OperationalAdministrationAdapter, "_strategy",
                         self.answering(outcome)),
        ]
        if outcome == "failed_pre_dispatch":
            stops.append(patch.object(
                OperationalAdministrationAdapter, "_read_authority",
                side_effect=OperationalAdapterError(
                    "prepared_operation_authority")))
        for stop in stops:
            stop.start()
            self.addCleanup(stop.stop)
        early = outcome == "cancelled_pre_dispatch" or stop_before_the_send
        with patch.object(
            OperationalAdministrationAdapter, "preflight",
            **({"side_effect": _Stop()} if early
               else {"new": OperationalAdministrationAdapter.preflight}),
        ):
            try:
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
            except _Stop:
                pass
        (task_id,) = (
            path.stem.rpartition(".")[2]
            for path in Path(self.service.repository.root).rglob(
                f"{plan['plan_id']}.*.json")
            if "manifest" not in path.name)
        self.remember(plan["plan_id"], task_id)
        if outcome == "cancelled_pre_dispatch":
            try:
                await self.service.cancel_execution_task(self.task_id)
            except _Stop:
                pass
        for attempt in range(6):
            if stop_before_the_send or self.step(self.service).terminal:
                break
            self.clock.advance(seconds=30 if attempt < 2 else 400)
            await self.observed_later(attempt)
        for stop in stops:
            stop.stop()
        self.sent = self.sends()
        step = self.step(self.service)
        self.assertEqual(not stop_before_the_send, step.terminal)
        if step.terminal:
            self.assertEqual(outcome, step.normalized_outcome)
        self.assertEqual(outcome in ENDED_SENT and (
            outcome != "succeeded_verified" or self.sent == 1),
            step.dispatch_intent is not None)
        self.assertTrue(self.rows(self.service))
        self.ended_at = self.clock()
        return self

    async def observed_later(self, attempt):
        try:
            await self.service.f3_runtime.recover_once(
                "periodic" if attempt else "startup")
        except _Stop:
            pass

    def held_as_the_product_does(self, _state, rows):
        """The hold keeps the declared keys only."""

        keys = set(self.declaration["selective_hold_keys"])
        for row in rows:
            row["conflict_hold"] = True
            row["evidence_references"] = sorted(
                {*row["evidence_references"], "manual_review_unresolved_dispatch"})
        _state["records"] = [
            row for row in _state["records"]
            if row["task_id"] != self.child_id or row["key"] in keys]

    def record_the_hold(self, root):
        """The second half of a hold: its tokens in the child's own record."""

        children = ChildExecutionRepository(root)
        path = next(root.rglob("f3-operation-locks-v1/state.json"))
        children.update_runtime(self.child_id, changes={
            "selective_hold_tokens": [
                {key: row[key] for key in ("key", "generation", "mode")}
                for row in sorted(
                    json.loads(path.read_text(encoding="utf-8"))["records"],
                    key=lambda row: row["key"])
                if row["task_id"] == self.child_id],
            "selective_hold_promoted_at": self.clock().isoformat(),
            "selective_hold_reason": "manual_review_unresolved_dispatch",
        })

    async def granted(self, service):
        # The fixture grants through its own service.
        with patch.object(self, "service", service):
            return await self._grant(await self.create(service))

    def stored(self, root, which):
        name = (f"{self.plan_id}.json" if which == "plan"
                else f"{self.plan_id}.{self.task_id}.json")
        (path,) = (item for item in Path(root).rglob(name))
        return path

    def damaged_copy(self, which, damage="corrupt", change=None, *,
                     recorded=False):
        """A copy of the store with one damaged record."""

        folder = Path(tempfile.mkdtemp(dir=self.temp.name))
        root = folder / "plans"
        shutil.copytree(self.source, root)
        self.addCleanup(publish_set_aside_locks, root, None)
        if change is not None:
            path = next(root.rglob("f3-operation-locks-v1/state.json"))
            state = json.loads(path.read_text(encoding="utf-8"))
            change(state, [row for row in state["records"]
                           if row["task_id"] == self.child_id])
            path.write_text(json.dumps(state), encoding="utf-8")
        if recorded:
            self.record_the_hold(root)
        if which is not None:
            DAMAGES[damage](self.stored(root, which), root)
        self.forget_sends(self.sent)
        return root

    def start(self, root, *, prove=True):
        """What ``GovernanceRuntime.configure`` does, with these gateways."""

        gateways = self.gateways()
        settings = SimpleNamespace(
            governance_path=str(root), governance_retention_days=90)
        plans, survey, _restored = GovernanceRuntime._surveyed_plans(settings, ())
        service = integration.ChangeGovernanceService(
            plans,
            integration.LegacyGateway(),
            integration.AuditLogger(str(root.parent / "audit.jsonl"),
                                    "f3-test-secret"),
            now=self.clock,
            task_repository=ExecutionTaskRepository(
                root, retention_days=90, set_aside=survey.records),
            **gateways,
        )
        service.f3_runtime = F3RuntimeIntegration(
            service=service,
            storage_root=str(root),
            configuration_gateway=integration._UnusedExactConfigurationGateway(),
            backup_gateway=gateways.get("operational_gateway"),
            lifecycle_gateway=gateways.get("lifecycle_gateway"),
            retention_days=90,
        )
        if prove:
            service.missing_records = service.f3_runtime.prove_set_aside(survey)
        return service

    def at(self, moment):
        self.clock.value = moment

    async def sweep(self, service, moment, trigger="periodic"):
        self.at(moment)
        await service.f3_runtime.recover_once(trigger)

    def rows(self, service):
        return sorted(
            (item.key, item.generation, item.mode, item.owner_id, item.conflict_hold)
            for item in service.f3_runtime.locks.records()
            if item.task_id == self.child_id)

    def reserved(self, service):
        return service.f3_runtime.locks.set_aside_locks().reservations

    def step(self, service):
        return service.f3_runtime.children.get(self.child_id)

    def release_entries(self, root):
        path = Path(root).parent / "audit.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        return sum(json.loads(line).get("event") == "f3_conflict_hold_released"
                   for line in lines)

    async def again(self, service):
        """The same change once more: how it ended and how often it was sent."""

        before = self.sends()
        plan = await self.granted(service)
        result = await service.apply(plan["plan_id"], plan["plan_hash"])
        return result, self.sends() - before

    def assert_done(self, service, root, *, outcome=MANUAL, entries=1):
        step = self.step(service)
        runtime = service.f3_runtime.children.runtime(self.child_id)
        self.assertTrue(step.terminal)
        self.assertEqual(outcome, step.normalized_outcome)
        self.assertEqual([], self.rows(service))
        self.assertEqual([], runtime["selective_hold_tokens"])
        self.assertIsNone(runtime["hold_release_authority"])
        self.assertEqual(len(step.events), runtime["audited_event_count"])
        self.assertEqual(
            [], list(service.f3_runtime.children.terminal_obligation_names()))
        self.assertEqual((), self.reserved(service))
        self.assertEqual(entries, self.release_entries(root))
        self.assertEqual(self.sent, self.sends())
        self.assertTrue(
            service.f3_runtime.readiness_state()["execution_ready"])


class _TimedSteps(_SetAside):
    """What becomes of a step of one of the five timed operations."""

    # The Core restart, which has the most rows, runs every change of a row.
    changed_rows = (_one_gone,)

    # -- the timed release ------------------------------------------------

    async def assert_ends_24_hours_after_the_send(self, damages=DAMAGES):
        await self.make()
        for which in ("plan", "task"):
            for damage in damages:
                with self.subTest(record=which, damage=damage):
                    root = self.damaged_copy(which, damage)
                    stored = self.stored(root, which) if damage != "quarantined" \
                        else None
                    seen = stored.read_bytes() if damage in (
                        "corrupt", "wrong identity") else None
                    self.at(self.sent_at + timedelta(seconds=60))
                    service = self.start(root)
                    await self.sweep(service, self.clock(), "startup")
                    held = self.rows(service)
                    self.assertTrue(held)
                    self.assertTrue(self.reserved(service))
                    await self.sweep(
                        service, self.sent_at + DAY - timedelta(seconds=1))
                    self.assertFalse(self.step(service).terminal)
                    self.assertEqual(held, self.rows(service))
                    self.assertTrue(self.reserved(service))
                    self.assertEqual(0, self.release_entries(root))

                    await self.sweep(service, self.sent_at + DAY)
                    self.assert_done(service, root)
                    health = await service.f3_runtime.async_health()
                    found = health["downgrade_inventory"]
                    self.assertEqual("pending", found["status"])
                    self.assertEqual(1, found["pending"]["parent_not_finished"])
                    if seen is not None:
                        self.assertEqual(seen, stored.read_bytes())
                        # Nor is a record made for the change named inside.
                        self.assertEqual(
                            [], list(root.rglob(f"*{_other_id(stored)[1]}*")))

                    # A later start with the same damage, and the same change.
                    self.clock.advance(seconds=30)
                    service = self.start(root)
                    await self.sweep(service, self.clock(), "startup")
                    self.assert_done(service, root)
                    _result, sent = await self.again(service)
                    self.assertEqual(1, sent)

    async def assert_another_change_in_the_file_stays(self):
        """The file holds the record of a second change of the same store."""

        await self.make()
        second, sent = await self.again(self.service)
        self.assertEqual(0, sent)
        task = self.service.task_repository.get(second["task_id"])
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(None)
                theirs = {path: path.read_bytes() for path in root.rglob(
                    f"{task.plan_id}*.json")}
                self.assertEqual(2, len(theirs))
                (source,) = (path for path in theirs if path.name == (
                    f"{task.plan_id}.json" if which == "plan" else
                    f"{task.plan_id}.{task.task_id}.json"))
                stored = self.stored(root, which)
                stored.write_bytes(theirs[source])

                self.at(self.sent_at + timedelta(seconds=60))
                service = self.start(root)
                await self.sweep(service, self.clock(), "startup")
                held = self.rows(service)
                self.assertTrue(held)
                await self.sweep(service, self.sent_at + DAY - timedelta(seconds=1))
                self.assertEqual(held, self.rows(service))
                self.assertEqual(self.sent, self.sends())
                await self.sweep(service, self.sent_at + DAY)
                self.assert_done(service, root)
                self.assertEqual(
                    task.plan_id,
                    service.repository.get(task.plan_id).plan_id)
                with self.assertRaises(ExecutionTaskStorageError):
                    service.task_repository.get_for_plan(self.plan_id)
                found = (await service.f3_runtime.async_health())[
                    "downgrade_inventory"]
                self.assertEqual("pending", found["status"])
                self.assertEqual(theirs[source], stored.read_bytes())
                self.assertEqual(
                    theirs, {path: path.read_bytes() for path in theirs})
                _result, sent = await self.again(service)
                self.assertEqual(1, sent)

    async def assert_each_stop_is_finished_by_the_next_start(self):
        await self.make()
        for name in ("_finish_hold", "_release_timed_hold",
                     "_release_decided_hold", "_conclude_hold_release"):
            for which in ("plan", "task"):
                with self.subTest(stop=name, record=which):
                    root = self.damaged_copy(which)
                    self.at(self.sent_at + timedelta(seconds=60))
                    service = self.start(root)
                    await self.sweep(service, self.clock(), "startup")
                    due = self.sent_at + DAY
                    with patch.object(F3RuntimeIntegration, name,
                                      side_effect=_Stop()):
                        with self.assertRaises(_Stop):
                            await self.sweep(service, due)
                    self.assertTrue(self.step(service).terminal)
                    service = self.start(root)
                    await self.sweep(service, due + timedelta(seconds=1), "startup")
                    self.assert_done(service, root)

    async def assert_rows_that_differ_stay(self):
        await self.make()

        for change in CHANGED_ROWS:
            for which in ("plan", "task"):
                with self.subTest(change=change.__name__, record=which):
                    root = self.damaged_copy(which, change=change)
                    self.at(self.sent_at + timedelta(seconds=60))
                    try:
                        service = self.start(root)
                    except ExecutionTaskStorageError:
                        # No governed change runs at all then.
                        continue
                    await self.sweep(service, self.clock(), "startup")
                    held = self.rows(service)
                    for hours in (24.1, 24.2, 30):
                        await self.sweep(
                            service, self.sent_at + timedelta(hours=hours))
                    self.assertFalse(self.step(service).terminal)
                    self.assertEqual(held, self.rows(service))
                    self.assertEqual(0, self.release_entries(root))
                    result, sent = await self.again(service)
                    self.assertEqual(0, sent)
                    self.assertEqual("failed_pre_dispatch", result["task_state"])

    # -- a step that had ended before the damage -------------------------

    async def assert_ended_like_the_table(self, outcome):
        await self.make_ended(outcome)
        table = ENDED_SENT if self.sent_at else ENDED_NEVER_SENT
        expected = dict(zip(ROW_STATES, table[outcome], strict=True))
        cases = [("exact", None), ("hold", self.held_as_the_product_does),
                 ("recorded hold", self.held_as_the_product_does)]
        cases += [("no row" if change is _all_gone else "changed", change)
                  for change in self.changed_rows]
        for rows, change in cases:
            for which in ("plan", "task"):
                name = getattr(change, "__name__", None)
                with self.subTest(rows=rows, change=name, record=which):
                    root = self.damaged_copy(
                        which, change=change, recorded=rows == "recorded hold")
                    self.at(self.ended_at + timedelta(seconds=5))
                    service = self.start(root)
                    stored = self.rows(service)
                    await self.sweep(service, self.clock(), "startup")
                    self.assertEqual(stored, self.rows(service))
                    await self.assert_cell(expected[rows], service, root, stored)

    async def assert_cell(self, cell, service, root, stored):
        outcome = self.step(service).normalized_outcome
        begin = self.sent_at or self.ended_at
        await self.sweep(service, begin + timedelta(minutes=15))
        self.assertEqual([] if cell in ("none", "lease") else stored,
                         self.rows(service))
        await self.sweep(service, begin + DAY - timedelta(seconds=1))
        self.assertEqual([] if cell in ("none", "lease") else stored,
                         self.rows(service))
        for hours in (24.1, 30, 200):
            await self.sweep(service, begin + timedelta(hours=hours))
            self.assertEqual(stored if cell == "stay" else [], self.rows(service))
        self.assertEqual(outcome, self.step(service).normalized_outcome)
        self.assertEqual(int(cell == "24 hours"), self.release_entries(root))
        self.assertEqual(self.sent, self.sends())
        self.assertTrue(service.f3_runtime.readiness_state()["execution_ready"])
        # An ended step holds with its rows alone. A row that stays stops the
        # same change, a shared one too: an expired lease is never shared.
        blocked = cell == "stay"
        result, sent = await self.again(service)
        self.assertEqual(int(not blocked), sent)
        if blocked:
            self.assertEqual("failed_pre_dispatch", result["task_state"])

    async def assert_the_latest_time_decides(self, state):
        """Send + 24 hours, the evidence deadline and the claim: the last one.

        The two later times are put into the record that the store answers.
        """

        # What is later, and the hours after the send at which the step ends.
        for latest, intent, claim, due in (
            ("send", 1, 2, 24), ("evidence deadline", 27, 25, 27),
            ("claim", 26, 28, 28),
        ):
            for which in ("plan", "task"):
                with self.subTest(state=state, latest=latest, record=which):
                    root = self.damaged_copy(
                        which, recorded=state == "recorded hold",
                        change=None if state == "not ended"
                        else self.held_as_the_product_does)
                    get = ChildExecutionRepository.get

                    def later(children, child_id):
                        record = get(children, child_id)
                        if child_id != self.child_id:
                            return record
                        return dataclasses.replace(
                            record,
                            claim_expires_at=(
                                self.sent_at + timedelta(hours=claim)).isoformat(),
                            dispatch_intent={
                                **record.dispatch_intent, "evidence_deadline": (
                                    self.sent_at + timedelta(hours=intent)
                                ).isoformat()})

                    with patch.object(ChildExecutionRepository, "get", later):
                        self.at(self.sent_at + timedelta(minutes=30))
                        service = self.start(root)
                        await self.sweep(service, self.clock(), "startup")
                        held = self.rows(service)
                        self.assertTrue(held)
                        end = self.sent_at + timedelta(hours=due)
                        for before in (timedelta(hours=1), timedelta(seconds=1)):
                            await self.sweep(service, end - before)
                            self.assertEqual(held, self.rows(service))
                            self.assertEqual(0, self.release_entries(root))
                        await self.sweep(service, end)
                        self.assert_done(service, root)

    async def test_the_latest_time_decides_for_a_step_that_has_not_ended(self):
        await self.make()
        await self.assert_the_latest_time_decides("not ended")

    async def test_the_latest_time_decides_for_a_hold(self):
        await self.make_ended(MANUAL)
        for state in ("hold", "recorded hold"):
            await self.assert_the_latest_time_decides(state)

    async def test_never_sent_and_not_ended_stays(self):
        await self.make_ended("not ended", stop_before_the_send=True)
        for change in (None, *self.changed_rows):
            for which in ("plan", "task"):
                with self.subTest(change=getattr(change, "__name__", None),
                                  record=which):
                    root = self.damaged_copy(which, change=change)
                    self.at(self.ended_at + timedelta(seconds=5))
                    try:
                        service = self.start(root)
                    except ExecutionTaskStorageError:
                        self.assertIsNotNone(change)
                        continue
                    stored = self.rows(service)
                    await self.sweep(service, self.clock(), "startup")
                    for hours in (0.25, 24.1, 30, 200):
                        await self.sweep(
                            service, self.ended_at + timedelta(hours=hours))
                    self.assertFalse(self.step(service).terminal)
                    self.assertEqual(stored, self.rows(service))
                    self.assertEqual(0, self.release_entries(root))
                    _result, sent = await self.again(service)
                    self.assertEqual((0, 0), (sent, self.sends()))

    async def test_failed_pre_dispatch(self):
        await self.assert_ended_like_the_table("failed_pre_dispatch")

    async def test_preflight_rejected(self):
        await self.assert_ended_like_the_table("preflight_rejected")

    async def test_provider_unavailable_pre_dispatch(self):
        await self.assert_ended_like_the_table("provider_unavailable_pre_dispatch")

    async def test_cancelled_pre_dispatch(self):
        await self.assert_ended_like_the_table("cancelled_pre_dispatch")

    async def test_succeeded_verified(self):
        await self.assert_ended_like_the_table("succeeded_verified")

    async def test_verification_mismatch(self):
        await self.assert_ended_like_the_table("verification_mismatch")

    async def test_dispatch_failed_confirmed(self):
        await self.assert_ended_like_the_table("dispatch_failed_confirmed")

    async def test_manual_review_required(self):
        await self.assert_ended_like_the_table("manual_review_required")

    async def test_it_ends_24_hours_after_the_send(self):
        await self.assert_ends_24_hours_after_the_send()

    async def test_another_change_in_the_file_stays(self):
        await self.assert_another_change_in_the_file_stays()

    async def test_each_stop_is_finished_by_the_next_start(self):
        await self.assert_each_stop_is_finished_by_the_next_start()

    async def test_a_release_that_fails_keeps_every_reservation(self):
        """The step has ended, but its rows are still there: nothing is free."""

        await self.make()
        for which in ("plan", "task"):
            with self.subTest(record=which):
                root = self.damaged_copy(which)
                self.at(self.sent_at + timedelta(seconds=60))
                service = self.start(root)
                await self.sweep(service, self.clock(), "startup")
                reserved = self.reserved(service)
                self.assertTrue(reserved)
                due = self.sent_at + DAY
                with patch.object(
                    F3RuntimeIntegration, "_release_timed_hold",
                    side_effect=OSError("synthetic"),
                ) as failing:
                    await self.sweep(service, due)
                failing.assert_called()
                self.assertTrue(self.step(service).terminal)
                self.assertTrue(self.rows(service))
                self.assertEqual(reserved, self.reserved(service))
                result, sent = await self.again(service)
                self.assertEqual(0, sent)
                self.assertEqual("failed_pre_dispatch", result["task_state"])
                await self.sweep(service, due + timedelta(hours=1))
                self.assert_done(service, root)

    async def test_rows_that_differ_stay(self):
        await self.assert_rows_that_differ_stay()


class _Lifecycle(_TimedSteps, timed.settlement._OperationalChild):
    pass


class _Reload(_SetAside, timed.settlement._OperationalChild):
    """One automation reload, for the tests of other modules."""

    def create(self, service):
        return service.create_reload_plan(reload_target="automation")


class ReloadTests(_TimedSteps, _Reload):
    async def test_locks_that_would_need_the_provider_are_not_proven(self):
        """The start asks nobody: a plan that cannot say it alone is unproven."""

        await self.make()
        root = self.damaged_copy("task")

        async def asks(*_args, **_kwargs):
            await asyncio.sleep(0)

        with (
            patch.object(F3RuntimeIntegration, "_prepare", asks),
            self.assertRaisesRegex(
                ExecutionTaskStorageError,
                "^the locks of a plan cannot be rebuilt now$"),
        ):
            self.start(root)


class AddonRestartTests(_Lifecycle):
    def create(self, service):
        return service.create_addon_restart_plan(addon_slug="local_test_addon")


class CoreRestartTests(_Lifecycle):
    changed_rows = CHANGED_ROWS

    async def clean_up_is_whole(self, spoil=None, change=None):
        """The clean-up is cut once: nothing goes. A later pass takes all."""

        for outcome in ("cancelled_pre_dispatch", "verification_mismatch"):
            if outcome != "cancelled_pre_dispatch":
                await self.asyncTearDown()
                await self.asyncSetUp()
            await self.make_ended(outcome)
            for which in ("plan", "task"):
                with self.subTest(outcome=outcome, record=which):
                    root = self.damaged_copy(which, change=change)
                    self.at(self.ended_at + timedelta(seconds=5))
                    service = self.start(root)
                    stored = self.rows(service)
                    self.assertLess(1, len(stored))
                    expired = self.ended_at + timedelta(minutes=15)
                    if spoil is None:
                        await self.sweep(service, expired, "startup")
                    else:
                        with spoil(service.f3_runtime) as reached:
                            await self.sweep(service, expired, "startup")
                        self.assertTrue(reached)
                    self.assertEqual(stored, self.rows(service))
                    for minutes in (30, 60):
                        await self.sweep(
                            service, expired + timedelta(minutes=minutes))
                    self.assertEqual([], self.rows(service))
                    self.assertEqual(outcome, self.step(service).normalized_outcome)
                    self.assertEqual(0, self.release_entries(root))
                    _result, sent = await self.again(service)
                    self.assertEqual(1, sent)

    @contextmanager
    def second_row(self, act):
        """``act`` is the answer for the second row that the clean-up judges."""

        name = "_lock_record_matches_execution_authority"
        reached, listed = [], []
        expired, judge = (RuntimeLockStore.expired_records,
                          getattr(F3RuntimeIntegration, name))

        def listing(store, **options):
            found = expired(store, **options)
            listed.append(True)
            return found

        def judging(*args):
            if listed:
                listed.append(True)
                if len(listed) == 3:
                    reached.append(True)
                    return act()
            return judge(*args)

        with patch.object(RuntimeLockStore, "expired_records", listing), \
                patch.object(F3RuntimeIntegration, name, staticmethod(judging)):
            yield reached

    async def test_no_time_left_between_two_rows(self):
        @contextmanager
        def no_time_left(_runtime):
            with patch.object(
                    runtime_module, "RECOVERY_SWEEP_TIME_BUDGET_SECONDS",
                    runtime_module.RECOVERY_SWEEP_TIME_BUDGET_SECONDS):
                def spend():
                    runtime_module.RECOVERY_SWEEP_TIME_BUDGET_SECONDS = -1
                    return True
                with self.second_row(spend) as reached:
                    yield reached

        await self.clean_up_is_whole(no_time_left)

    async def test_one_row_cannot_be_judged(self):
        await self.clean_up_is_whole(
            lambda _runtime: self.second_row(lambda: False))

    async def test_one_row_has_not_expired(self):
        def one_later(_state, rows):
            moment = datetime.fromisoformat(rows[-1]["lease_expires_at"])
            rows[-1]["lease_expires_at"] = (
                moment + timedelta(minutes=20)).isoformat()

        await self.clean_up_is_whole(change=one_later)

    async def test_no_row_counts_as_expired_before_all_of_them_have(self):
        """The lock store itself names all rows of the step, or none."""

        def one_later(_state, rows):
            moment = datetime.fromisoformat(rows[-1]["lease_expires_at"])
            rows[-1]["lease_expires_at"] = (
                moment + timedelta(minutes=20)).isoformat()

        await self.make_ended("verification_mismatch")
        for which in ("plan", "task"):
            with self.subTest(record=which):
                service = self.start(self.damaged_copy(which, change=one_later))
                locks = service.f3_runtime.locks
                keys = [row[0] for row in self.rows(service)]
                self.assertLess(1, len(keys))
                first = self.ended_at + timedelta(minutes=15)
                self.assertEqual((), locks.expired_records(now=first))
                self.assertEqual(keys, sorted(
                    row.key for row in locks.expired_records(
                        now=first + timedelta(minutes=30))))

    async def assert_does_not_end(self, *, change=None, tokens=None):
        """A sent step stays open and keeps its rows, long after 24 hours."""

        get = ChildExecutionRepository.get

        def recorded(children, child_id):
            record = get(children, child_id)
            if tokens is None or child_id != self.child_id:
                return record
            named = tokens(record.lock_tokens)
            return dataclasses.replace(
                record, lock_tokens=named,
                dispatch_intent={**record.dispatch_intent, "lock_tokens": named})

        for which in ("plan", "task"):
            with self.subTest(record=which), \
                    patch.object(ChildExecutionRepository, "get", recorded):
                root = self.damaged_copy(which, change=change)
                self.at(self.sent_at + timedelta(seconds=60))
                service = self.start(root)
                await self.sweep(service, self.clock(), "startup")
                held = self.rows(service)
                self.assertTrue(held)
                for hours in (24.1, 24.2, 30):
                    await self.sweep(
                        service, self.sent_at + timedelta(hours=hours))
                    self.assertFalse(self.step(service).terminal)
                    self.assertEqual(held, self.rows(service))
                self.assertEqual(0, self.release_entries(root))
                self.assertEqual(self.sent, self.sends())

    async def test_a_hold_on_every_row_does_not_end_by_time(self):
        """Every row is the recorded one, but none is an ordinary row."""

        def held(_state, rows):
            for row in rows:
                row["conflict_hold"] = True

        await self.make()
        await self.assert_does_not_end(change=held)

    async def test_a_recorded_lock_without_its_row_does_not_end_by_time(self):
        """Every row is recorded and declared; the record names one more."""

        def one_more(tokens):
            last = tokens[-1]
            return [*tokens, {**last, "key": last["key"] + "x"}]

        await self.make()
        await self.assert_does_not_end(tokens=one_more)

    async def test_a_declared_lock_that_is_nowhere_does_not_end_by_time(self):
        """Rows and record agree, but one declared lock is in neither."""

        await self.make()
        self.assertLess(1, len(self.rows(self.service)))
        gone = self.rows(self.service)[-1][0]

        def without(state, rows):
            state["records"].remove(
                next(row for row in rows if row["key"] == gone))

        await self.assert_does_not_end(
            change=without,
            tokens=lambda tokens: [
                item for item in tokens if item["key"] != gone])

    async def test_only_a_decided_end_counts_its_rows_as_expired(self):
        """The lock store names no row of a step that needs a manual check."""

        for outcome, decided in (("verification_mismatch", True), (MANUAL, False)):
            if not decided:
                await self.asyncTearDown()
                await self.asyncSetUp()
            await self.make_ended(outcome)
            for which in ("plan", "task"):
                with self.subTest(outcome=outcome, record=which):
                    service = self.start(self.damaged_copy(which))
                    keys = [row[0] for row in self.rows(service)]
                    self.assertTrue(keys)
                    self.assertEqual(
                        keys if decided else [],
                        sorted(row.key for row in
                               service.f3_runtime.locks.expired_records(
                                   now=self.ended_at + timedelta(minutes=30))))

    async def test_a_file_that_an_ended_step_no_longer_needs_stops_no_check(self):
        """Its rows are gone, so its file is not read again to end it."""

        await self.make_ended("succeeded_verified")
        self.source = self.damaged_copy(None)
        service = self.start(self.source)
        for minutes in (0, 20, 40):
            await self.sweep(service, self.ended_at + timedelta(minutes=minutes))
        self.assertEqual([], self.rows(service))

        service = self.start(self.damaged_copy("plan"))
        runtime = service.f3_runtime
        aside = runtime.locks.set_aside_locks()
        self.assertTrue(aside.steps[self.child_id].ends_after_send)
        self.assertEqual(frozenset(), aside.proven_owners)
        self.assertTrue(self.step(service).terminal)

        _corrupt(runtime.children._path(self.child_id), None)
        with self.assertRaises(ExecutionRecordCorrupt):
            self.step(service)
        with patch.object(
                runtime, "_end_timed_set_aside_steps",
                wraps=runtime._end_timed_set_aside_steps) as ending:
            for hours in (1, 25, 30):
                await self.sweep(service, self.sent_at + timedelta(hours=hours))
        self.assertEqual(3, ending.call_count)
        self.assertEqual([], self.rows(service))
        self.assertEqual(self.sent, self.sends())
        self.assertTrue(runtime.readiness_state()["execution_ready"])

    def create(self, service):
        return service.create_home_assistant_restart_plan()


class OwnRestartTests(_TimedSteps, timed._Own):
    processes = 1
    forgotten = 0

    def gateways(self):
        type(self).processes += 1
        return {"lifecycle_gateway":
                self.lifecycle(f"synthetic-process-{self.processes}")}

    def sends(self):
        return len(self.supervisor.posts) - self.forgotten

    def forget_sends(self, count):
        self.forgotten = len(self.supervisor.posts) - count

    def never_confirmed(self):
        pass

    async def make(self):
        self.service = await self.started(self.lifecycle())
        return await super().make()

    def create(self, service):
        return service.create_addon_restart_plan(addon_slug="self")

    async def make_ended(self, outcome, **options):
        self.service = await self.started(self.lifecycle())
        return await super().make_ended(outcome, **options)

    async def observed_later(self, attempt):
        # Only another process can tell that the add-on restarted.
        self.service = self.start(self.source)
        await super().observed_later(attempt)

    async def granted(self, service):
        return await self.grant(service, await self.create(service))


class BackupTests(_TimedSteps, timed._Backup):
    def gateways(self):
        return {"operational_gateway": self.gateway}

    def sends(self):
        return self.gateway.dispatch_count

    def forget_sends(self, count):
        self.gateway.dispatch_count = count

    def never_confirmed(self):
        self.gateway.mode = "ambiguous"
        self.gateway.verification = "pending"

    def confirmed_failure(self, result):
        return dataclasses.replace(
            super().confirmed_failure(result), provider_backup_id=None)

    async def make_ended(self, outcome, **options):
        if outcome == "dispatch_failed_confirmed":
            self.gateway.mode = "rejected"
        await super().make_ended(outcome, **options)
        self.gateway.mode = "success"
        return self

    def create(self, service):
        return service.create_backup_plan(backup_name="F3 disposable")


del _Lifecycle


class OutcomeTableTests(unittest.TestCase):
    def test_every_outcome_is_decided_in_the_table(self):
        decided = {*ENDED_NEVER_SENT, *ENDED_SENT, *NOT_ENDED}
        self.assertEqual(set(models.NORMALIZED_OUTCOME_TO_TASK_STATE), decided)
        self.assertEqual(models.TERMINAL_OUTCOMES, decided - NOT_ENDED)
        self.assertEqual(
            models.PRE_DISPATCH_TERMINAL_OUTCOMES,
            {*ENDED_NEVER_SENT} - {"succeeded_verified"})
        self.assertEqual(models.POST_INTENT_TERMINAL_OUTCOMES, set(ENDED_SENT))


if __name__ == "__main__":
    unittest.main()
