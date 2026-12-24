"""HAMCP-789: a record at the event bound still settles.

An execution record holds at most 128 events. Before a dispatch intent, every
retry adds events and nothing stops the growth, so expiry, cancellation and
the next claim all fail on the full record: the child is never settled and
never read again. These tests fill records through the shipped writers only.

Only the F3 child store settles there (D128b rule 6). The base store, which the
older typed families use, keeps refusing one more event and changes nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.models import (  # noqa: E402
    ExecutionIdentity,
    ExecutorTiming,
    MAX_EXECUTION_EVENTS,
)
from ha_mcp_engineering.f3.persistence import (  # noqa: E402
    DurableExecutionRepository,
)
from scripts import (  # noqa: E402
    generate_hamcp789_beta24_full_record_fixture as generator,
)
from tests import test_f3_orphan_child_recovery as orphan  # noqa: E402
from tests.f3_synthetic_adapter import (  # noqa: E402
    prepared_dashboard_operation,
)

TASK = "task-event-bound"
START = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)
TIMING = ExecutorTiming(120, 60, 3, 3)
LEASE = timedelta(seconds=61)
# Every length at which one more writer can meet the bound.
LENGTHS = (119, 120, 124, 125, 126, 127, MAX_EXECUTION_EVENTS)


class _OrphanFixture(orphan.OrphanChildRecoveryTests):
    """The F3 orphan fixture without its tests."""


for _name in dir(_OrphanFixture):
    if _name.startswith("test_"):
        setattr(_OrphanFixture, _name, None)


class _FullRecords(_OrphanFixture):
    """One F3 child, grown by the shipped stores, copied at each length."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        _task, self.declaration = await self._preintent_active_child("bound")
        self.child_id = self.declaration["child_id"]
        writer = generator._Writer(orphan, self, self.declaration)
        cycle = (writer.claim, writer.lock, writer.preflight, writer.retry)
        self.path = self.runtime.children._path(self.child_id)
        self.snapshots = {}
        # Such records were written before this rule, so it is off while they
        # grow. The beta.24 fixtures hold the same shape from beta.24 code.
        self.runtime.children.settles_at_event_bound = False
        for step in range(MAX_EXECUTION_EVENTS):
            cycle[step % len(cycle)]()
            length = len(self.runtime.children.get(self.child_id).events)
            self.assertEqual(step + 1, length)
            if length in LENGTHS:
                self.snapshots[length] = (
                    self.path.read_bytes(), writer.now, writer.generation,
                    writer.identity,
                )
        del self.runtime.children.settles_at_event_bound

    def claim(self):
        return self.runtime.children.claim(
            identity=self.identity,
            prepared=orphan._PreparedStub(self.declaration),
            timing=TIMING, now=self.now,
        )

    def at_lengths(self, exit_record, outcome):
        for length in LENGTHS:
            with self.subTest(length=length):
                stored, self.now, self.generation, self.identity = (
                    self.snapshots[length])
                self.path.write_bytes(stored)
                exit_record()
                self.assert_settled(outcome)

    def assert_settled(self, outcome):
        # Reopened, so the durable bytes and their validation are what count.
        store = type(self.runtime.children)(self.root / "plans")
        record = store.get(self.child_id)
        self.assertTrue(record.terminal)
        self.assertEqual(outcome, record.normalized_outcome)
        self.assertEqual(0, record.dispatch_count)
        self.assertLessEqual(len(record.events), MAX_EXECUTION_EVENTS)
        self.assertEqual("execution_started", record.events[0]["event_type"])
        self.assertEqual(
            list(range(1, len(record.events) + 1)),
            [item["sequence"] for item in record.events],
        )


class FullPreIntentRecordTests(_FullRecords):
    """A02/A05/A06: each exit of a pre-intent record, at each length."""

    async def test_expired_dispatch_authority_settles(self):
        def expire():
            self.now += LEASE
            self.runtime.children.terminalize_expired_claim_pre_dispatch(
                self.child_id,
                expected_claim_generation=self.generation,
                diagnostic_codes=("dispatch_authority_expired",),
                now=self.now,
            )

        self.at_lengths(expire, "preflight_rejected")

    async def test_cancellation_settles(self):
        def cancel():
            self.now += LEASE
            self.assertTrue(
                self.runtime.children.cancel(
                    self.child_id, now=self.now,
                    diagnostic_codes=("terminal_zero_dispatch_parent",),
                    expected_claim_generation=self.generation,
                    require_expired_claim=True,
                )
            )

        self.at_lengths(cancel, "cancelled_pre_dispatch")

    async def test_next_claim_settles(self):
        """The recovery pass itself: today it raises on every sweep."""

        def claim():
            self.now += LEASE
            self.assertTrue(self.claim().record.terminal)

        self.at_lengths(claim, "failed_pre_dispatch")

    async def test_failed_lock_acquisition_settles_and_cleans_up(self):
        """Two terminal events are written around the cleanup."""

        def fail():
            cleaned = []
            self.runtime.children.fail_lock_acquisition(
                self.child_id, owner_id=self.identity.owner_id,
                claim_generation=self.generation,
                cleanup=lambda: cleaned.append(True), now=self.now,
            )
            self.assertEqual([True], cleaned)

        self.at_lengths(fail, "failed_pre_dispatch")


class BaseStoreControlTests(unittest.TestCase):
    """Rule 6: the base store of the typed families keeps today's refusal."""

    def test_a_full_base_record_refuses_and_is_unchanged(self):
        prepared = prepared_dashboard_operation()
        identity = ExecutionIdentity(
            task_id=TASK, plan_id="plan-event-bound",
            attempt_id="attempt-event-bound", request_id="request-event-bound",
            owner_id="owner-event-bound",
        )
        now = START
        with tempfile.TemporaryDirectory() as root:
            store = DurableExecutionRepository(root)

            def claim():
                return store.claim(
                    identity=identity, prepared=prepared, timing=TIMING, now=now)

            for length in range(1, MAX_EXECUTION_EVENTS + 1):
                generation = claim().claim_generation
                self.assertEqual(length, len(store.get(TASK).events))
                now += LEASE
            before = store._path(TASK).read_bytes()
            with self.assertRaises(ValueError):
                claim()
            with self.assertRaises(ValueError):
                store.cancel(
                    TASK, now=now, expected_claim_generation=generation,
                    require_expired_claim=True,
                )
            self.assertEqual(before, store._path(TASK).read_bytes())
            self.assertFalse(store.get(TASK).terminal)


class AuditCursorFenceTests(_OrphanFixture):
    """A08: progress never moves behind events already delivered."""

    async def test_stale_completion_does_not_rewind_the_cursor(self):
        _task, declaration = await self._post_intent_active_child()
        child_id = declaration["child_id"]
        self.runtime._audit_record_events(
            declaration, self.runtime.children.get(child_id))
        stale = self.runtime.children.get(child_id)
        self.runtime.children.update_runtime(
            child_id, changes={"audited_event_count": 0})
        audit = self.service.audit
        original = audit.write_batch
        entered: list[bool] = []

        def write_batch(entries, **kwargs):
            entries = tuple(entries)
            if not entered:
                # While this batch is written, the record settles and the
                # newer projection delivers all of it.
                entered.append(True)
                self._terminalize_post_intent_child(declaration)
                self.assertTrue(self.runtime._audit_record_events(
                    declaration, self.runtime.children.get(child_id)))
            return original(entries, **kwargs)

        audit.write_batch = write_batch
        try:
            self.runtime._audit_record_events(declaration, stale)
        finally:
            audit.write_batch = original
        record = self.runtime.children.get(child_id)
        self.assertEqual(len(stale.events) + 1, len(record.events))
        self.assertEqual(
            len(record.events),
            self.runtime.children.runtime(child_id)["audited_event_count"],
        )


if __name__ == "__main__":
    unittest.main()
