"""HAMCP-797 (R814-07, 08, 10): how a stopped step's lock rows are released.

Rows that the step's record does not name go one way only: through the child
store's transaction, with every check of it, and with one audited event.
Nothing of a task that sent something ends while the step's claim is live.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import patch

from tests import test_hamcp797_claimed_later_step as claimed

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.locks import (
    LockHandle,
    LockOwner,
    LockOwnershipError,
    LockStorageError,
    LockToken,
)
from ha_mcp_engineering.f3.persistence import (
    MAX_EXECUTION_EVENTS,
    ExecutionStorageError,
)
from ha_mcp_engineering.f3_runtime import runtime as f3_runtime
from ha_mcp_engineering.f3_runtime.repository import (
    UNRECORDED_LOCKS_BOUND_CODE as SAME_CLAIM,
    UNRECORDED_LOCKS_OTHER_CLAIM_CODE as OTHER_CLAIM,
    UnrecordedLockAuthorityError,
)
from ha_mcp_engineering.governance.task_models import ExecutionTaskState

# Only by name: an imported test class would run here a second time.
MINUTE, STOPS = claimed.MINUTE, claimed.ClaimedStepTests.STOPS
UNRECORDED = {
    "rows": SAME_CLAIM,
    "rows again": SAME_CLAIM,
    "rows, claimed": OTHER_CLAIM,
    "rows again, claimed": OTHER_CLAIM,
}
RECORDED = ("record", "record, claimed")
HOLD = [{"key": "script:made_up", "generation": 1, "mode": "exclusive"}]


class _Release(claimed._ClaimedStep):
    async def stop(self, stop_after):
        """An hour later: the claim and the lease of every row are over."""

        self.created = await self.stopped(stop_after)
        self.clock[0] += timedelta(hours=1)
        self.step = self.declaration(self.created)
        self.child_id = self.step["child_id"]
        return self.rows(self.created)

    def record(self):
        return self.runtime.children.get(self.child_id)

    def edit(self, **fields):
        children = self.runtime.children
        with children._exclusive_transaction():
            record = children._read_unlocked(self.child_id)
            for name, value in fields.items():
                setattr(record, name, value)
            children._write_unlocked(record)

    def live_claim(self):
        self.edit(claim_expires_at=(self.clock[0] + MINUTE).isoformat())

    def cancel(self):
        self.assertTrue(
            self.runtime.children.cancel(
                self.child_id,
                now=self.clock[0],
                diagnostic_codes=("synthetic",),
                expected_claim_generation=self.record().claim_generation,
            )
        )

    def parent(self, state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED, **fields):
        parent = copy.deepcopy(self.task(self.created))
        parent.state = state
        for name, value in fields.items():
            if name in parent.legacy_projection:
                parent.legacy_projection[name] = value
            else:
                self.assertTrue(hasattr(parent, name))
                setattr(parent, name, value)
        return patch.object(self.service.task_repository, "get", return_value=parent)

    def release(self):
        return self.runtime._release_orphaned_child_locks(self.step, self.record())

    def assert_refused(self, rows, error=GovernanceError):
        before = self.record().to_dict()
        with self.assertRaises(error):
            self.release()
        self.assertEqual(rows, self.rows(self.created))
        self.assertEqual(before, self.record().to_dict())

    def released_events(self):
        return [
            event
            for event in self.record().events
            if {SAME_CLAIM, OTHER_CLAIM} & set(event.get("diagnostic_codes") or ())
        ]


class LiveClaimTests(_Release):
    async def test_nothing_ends_while_the_claim_is_live(self):
        async for stop_after in self.fresh(STOPS):
            rows = await self.stop(stop_after)
            self.live_claim()
            before = self.record().to_dict()
            settle = self.runtime._reconcile_orphaned_child
            self.assertEqual((False, False), settle(self.step, now=self.clock[0]))
            self.assertEqual(before, self.record().to_dict())
            self.assertEqual(rows, self.rows(self.created))
            diagnostics = self.diagnostics()
            self.assertEqual(
                stop_after in UNRECORDED, diagnostics["waiting_for_claim_expiry"]
            )

            # Its end is enough, and the cancel itself asks for that end.
            self.clock[0] += 2 * MINUTE
            cancel = self.runtime.children.cancel
            with (
                self.parent(),
                patch.object(self.runtime.children, "cancel", side_effect=cancel) as ends,
            ):
                settle(self.step, now=self.clock[0])
            self.assertIs(True, ends.call_args.kwargs["require_expired_claim"])
            self.assertTrue(self.record().terminal)
            self.assertEqual([], self.rows(self.created))

    async def test_a_first_step_does_not_wait_when_nothing_was_sent(self):
        """As before. The steps after it have no record yet."""

        self.created = await self.approved(120)
        await self.killed(self.created, after="nothing", step=0)
        self.step = self.declaration(self.created, 0)
        self.child_id = self.step["child_id"]
        self.assertIsNone(self.child(self.created, 1))
        self.assertGreater(
            datetime.fromisoformat(self.record().claim_expires_at), self.clock[0]
        )
        self.assertEqual(
            (True, True),
            self.runtime._reconcile_orphaned_child(self.step, now=self.clock[0]),
        )
        self.assertEqual("cancelled_pre_dispatch", self.record().normalized_outcome)
        self.assertEqual((), tuple(self.runtime.locks.records()))
        self.assertEqual([], self.sent())

    async def test_an_ended_step_keeps_unrecorded_rows_too(self):
        async for stop_after in self.fresh(UNRECORDED):
            rows = await self.stop(stop_after)
            self.cancel()
            self.live_claim()
            with self.parent():
                self.assertEqual(
                    (False, False),
                    self.runtime._reconcile_orphaned_child(
                        self.step, now=self.clock[0]
                    ),
                )
                self.assert_refused(rows, UnrecordedLockAuthorityError)

    def diagnostics(self):
        children = self.runtime.children
        return self.runtime._lock_recovery_diagnostics(
            self.step,
            self.record(),
            children.runtime(self.child_id),
            self.runtime.locks.records(),
        )


class UnrecordedRowsTests(_Release):
    async def test_each_check_is_kept(self):
        async for stop_after in self.fresh(UNRECORDED):
            rows = await self.stop(stop_after)
            self.assert_refused(rows)  # The step itself is still open.
            self.cancel()
            self.assertNotIn(self.task(self.created).state.value, ("failed", "cancelled"))
            self.assert_refused(rows)  # The task is still open.
            missing = patch.object(
                self.service.task_repository, "get", return_value=None
            )
            for wrong in (
                missing,
                self.parent(plan_id="made-up-plan"),
                self.parent(plan_hash="0" * 64),
                self.parent(execution_authority="made_up"),
                self.parent(child_execution_ids=["made-up-child"]),
            ):
                with wrong:
                    self.assert_refused(rows)
            children = self.runtime.children
            with self.parent():
                children.update_runtime(
                    self.child_id, changes={"selective_hold_tokens": HOLD}
                )
                self.assert_refused(rows, UnrecordedLockAuthorityError)
                children.update_runtime(
                    self.child_id, changes={"selective_hold_tokens": []}
                )
                original = children._raw_envelope

                def authority(child_id):
                    envelope = copy.deepcopy(original(child_id))
                    envelope["runtime"]["hold_release_authority"] = {"made": "up"}
                    return envelope

                with patch.object(children, "_raw_envelope", authority):
                    with self.assertRaises(UnrecordedLockAuthorityError):
                        self.settle(rows)
                self.assertEqual(rows, self.rows(self.created))
                self.assertEqual(len(rows), self.release())
            self.assertEqual([], self.rows(self.created))

    def settle(self, rows, **changes):
        def never(*_args):
            self.fail("a refused release reached the lock store")

        return self.runtime.children.settle_unrecorded_locks(
            self.child_id, now=self.clock[0], settle=never, rows=tuple(rows), **changes
        )

    async def test_tokens_and_a_preflight_are_only_those_of_other_rows(self):
        async for stop_after in self.fresh(("rows again", "rows")):
            rows = await self.stop(stop_after)
            self.cancel()
            token = {
                "key": rows[0].key,
                "generation": rows[0].generation,
                "mode": rows[0].mode,
                "owner_id": rows[0].owner_id,
            }
            cases = (
                # Tokens, but the caller names no rows at all.
                [((), self.record().lock_tokens)]
                if stop_after == "rows again"
                else []
            ) + [(rows, [token])]
            for given, tokens in cases:
                self.edit(lock_tokens=tokens)
                with self.assertRaises(UnrecordedLockAuthorityError):
                    self.settle(given)
            self.edit(lock_tokens=[], preflight_completed=True)
            with self.assertRaises(UnrecordedLockAuthorityError):
                self.settle(rows)
            self.assertEqual(rows, self.rows(self.created))

    async def test_the_event_is_only_for_this_attempt(self):
        rows = await self.stop("rows")
        self.cancel()
        before = self.record().to_dict()
        owner = LockOwner(
            **{
                name: getattr(rows[0], name)
                for name in (
                    "owner_id",
                    "task_id",
                    "plan_id",
                    "operation_id",
                    "attempt_id",
                )
            }
        )
        for field in ("task_id", "plan_id", "operation_id", "attempt_id"):
            handle = LockHandle(
                owner=replace(owner, **{field: "made-up"}),
                tokens=tuple(LockToken(i.key, i.generation, i.mode) for i in rows),
                acquired_at=rows[0].acquired_at,
                lease_expires_at=rows[0].lease_expires_at,
                timing=f3_runtime.PRODUCTION_LOCK_TIMING,
            )
            with self.assertRaises(ExecutionStorageError):
                self.runtime.children.settle_unrecorded_locks(
                    self.child_id,
                    now=self.clock[0],
                    settle=lambda _step, _record, persist: persist(handle),
                    rows=tuple(rows),
                )
            self.assertEqual(before, self.record().to_dict())

    async def test_one_event_names_who_held_them(self):
        async for stop_after, code in self.fresh_pairs():
            rows = await self.stop(stop_after)
            self.cancel()
            tokens = self.record().lock_tokens
            with self.parent():
                self.assertEqual(len(rows), self.release())
            (event,) = self.released_events()
            self.assertEqual(
                {"terminal_zero_dispatch_only", code}, set(event["diagnostic_codes"])
            )
            record = self.record()
            if code == SAME_CLAIM:
                self.assertEqual(
                    {(i.key, i.generation, i.owner_id) for i in rows},
                    {
                        (i["key"], i["generation"], i["owner_id"])
                        for i in record.lock_tokens
                    },
                )
            else:
                # Not the rows of the process that the record names.
                self.assertNotIn(
                    record.identity["owner_id"], {i.owner_id for i in rows}
                )
                self.assertEqual(tokens, record.lock_tokens)

    async def fresh_pairs(self):
        async for stop_after in self.fresh(UNRECORDED):
            yield stop_after, UNRECORDED[stop_after]

    def audited(self):
        """Exported release events of this step."""

        lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        ids = {
            f3_runtime._persisted_audit_event_id(self.child_id, event)
            for event in self.released_events()
        }
        return [
            entry
            for entry in map(json.loads, lines)
            if entry.get("child_execution_id") == self.child_id
            and entry.get("audit_event_id") in ids
        ]

    async def test_the_event_reaches_the_audit_log(self):
        """Also after a stop between the event and the release."""

        async for stop_after, dies in self.fresh(
            [(stop, dies) for stop in UNRECORDED for dies in (False, True)]
        ):
            await self.stop(stop_after)
            self.clock[0] += timedelta(hours=25)
            with self.other_policy():
                if dies:

                    def loss(stage):
                        if stage == "after_unrecorded_token_binding_before_release":
                            raise SystemExit("synthetic")

                    self.runtime.locks._fault_hook = loss
                    with self.assertRaises(SystemExit):
                        await self.sweep("startup")
                        await self.passes(3)
                    self.assertEqual(1, len(self.released_events()))
                    self.assertTrue(self.rows(self.created))
                    self.start_again()
                await self.sweep("startup")
                await self.passes()
            self.assertEqual([], self.rows(self.created))
            events = self.released_events()
            self.assertEqual(1, len(events))
            audited = self.audited()
            self.assertEqual(len(events), len(audited))
            self.assertEqual(
                {"terminal_zero_dispatch_only"},
                {i["evidence_references"].get("reason_code") for i in audited},
            )
            self.assert_ended(
                self.created, ("preflight_rejected", "cancelled_pre_dispatch")
            )

    async def test_failed_lock_writes_do_not_fill_the_record(self):
        """R814-12: more failed tries than a record has room for events."""

        async for stop_after in self.fresh(UNRECORDED):
            rows = await self.stop(stop_after)
            self.cancel()
            before = len(self.record().events)
            with self.parent():
                with patch.object(
                    self.runtime.locks,
                    "_write_state",
                    side_effect=LockStorageError("synthetic"),
                ):
                    for tried in range(1, MAX_EXECUTION_EVENTS + 3):
                        with self.assertRaises(LockStorageError):
                            self.release()
                        if tried == 2:
                            self.assertEqual(1, len(self.released_events()))
                self.assertEqual(rows, self.rows(self.created))
                self.assertEqual(1, len(self.released_events()))
                self.assertEqual(before + 1, len(self.record().events))
                self.assertEqual(len(rows), self.release())
            self.assertEqual([], self.rows(self.created))
            self.assertEqual(1, len(self.released_events()))

    async def test_a_lost_audit_entry_keeps_the_step_pending(self):
        async for stop_after in self.fresh(UNRECORDED):
            await self.stop(stop_after)
            self.clock[0] += timedelta(hours=25)
            with self.other_policy():
                with (
                    patch.object(self.service.audit, "write_batch", return_value=0),
                    patch.object(self.service.audit, "write", return_value=False),
                ):
                    await self.sweep("startup")
                    await self.passes()
                self.assertEqual([], self.rows(self.created))
                self.assertEqual([], self.audited())
                self.assertIn(
                    self.child_id,
                    [i["child_id"] for i in self.runtime.reconciliation_items()],
                )
                self.start_again()
                await self.sweep("startup")
                await self.passes()
            self.assertEqual(1, len(self.audited()))


class RecordedRowsTests(_Release):
    async def test_the_exact_match_needs_no_ended_task(self):
        """As before: the expiry rule uses it while the task is still open."""

        async for stop_after in self.fresh(RECORDED):
            rows = await self.stop(stop_after)
            self.cancel()
            self.assertEqual(len(rows), self.release())
            self.assertEqual([], self.rows(self.created))
            self.assertEqual([], self.released_events())

    async def test_an_ended_step_does_not_wait_for_its_claim(self):
        """As before: its record names the rows, so nothing is unknown."""

        async for stop_after in self.fresh(RECORDED):
            await self.stop(stop_after)
            self.cancel()
            self.live_claim()
            with self.parent():
                self.runtime._reconcile_orphaned_child(self.step, now=self.clock[0])
            self.assertEqual([], self.rows(self.created))


class DiagnosticsTests(_Release):
    async def test_both_diagnostics_use_the_rule_of_the_release(self):
        async for stop_after in self.fresh(STOPS):
            rows = await self.stop(stop_after)
            expected = stop_after in UNRECORDED
            read = LiveClaimTests.diagnostics(self)
            self.assertEqual(expected, read["token_persistence"] == "missing")
            self.assertEqual(len(rows), read["retained_lock_count"])
            self.assertFalse(read["waiting_for_claim_expiry"])
            if not rows:
                continue
            self.clock[0] += timedelta(hours=25)
            with (
                self.other_policy(),
                patch.object(
                    self.runtime,
                    "_release_orphaned_child_locks",
                    side_effect=LockOwnershipError("synthetic"),
                ),
            ):
                await self.sweep("startup")
                await self.passes()
            result = self.runtime.children.runtime(self.child_id)
            self.assertEqual(
                "unrecorded_locks_authority_unresolved" if expected else "bounded_retry",
                result["reconciliation_result"],
            )
            read = LiveClaimTests.diagnostics(self)
            self.assertEqual(expected, read["requires_manual_intervention"])


if __name__ == "__main__":
    unittest.main()
