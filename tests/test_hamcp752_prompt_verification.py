"""HAMCP-752: a pending backup is read again as soon as its lock lease frees.

After dispatch, a backup child is observed by the recovery sweep. Each pass
holds the child's locks under a fresh owner with a 120 s lease. A later pass
that finds that lease live does not read: it records a claim and a yield and
waits (``recovery_waiting_for_lock_lease``). Before this change the sweep also
doubled the child's backoff after every pending pass, reading or not, so reads
fell at +0, +120, +240, +480, +780 s and then every 300 s: a backup finished
at 600 s was verified at 780 s. The measurement on the D0 fixture is in the
2.18.0 build log (2026-12-15 01:12 CST).

Now, inside W = 10 minutes from dispatch, a pending observation-only
operational child becomes eligible again when its held lease expires, so no
pass waits on a live lease (no bookkeeping events from waits) and the backup
is read every lease. After W the doubling to 300 s resumes, as today.

Configuration children keep today's cadence. The F3 event bound (128 events)
still ends observation of a very long backup; the number of reads before it
is not fewer than today's (the stall itself is a separate row).

Everything here runs the real service and F3 runtime over a synthetic
store on a fake clock (``tests/load_fixture.py``) with a fake backup gateway.
Nothing reaches a live system.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from tests import load_fixture
from tests.load_fixture import Composition, House, lifted_time_budgets
from tests.test_2_1a_operational_backup import FakeOperationalGateway

from ha_mcp_engineering.f3.models import MAX_EXECUTION_EVENTS
from ha_mcp_engineering.f3.operational_models import OPERATIONAL_ADAPTER_ID
from ha_mcp_engineering.f3_runtime.runtime import (
    F3RuntimeIntegration,
    RECOVERY_CADENCE_SECONDS,
)

#: The supervisor's sleep between periodic passes (application.py).
SWEEP = timedelta(seconds=RECOVERY_CADENCE_SECONDS)
#: The F3 lock lease (``PRODUCTION_LOCK_TIMING``).
LEASE_SECONDS = 120
#: The prompt-observation window after dispatch.
WINDOW_SECONDS = 600
#: The backoff cap that applies after the window.
CAP_SECONDS = 300

# Today's behaviour, measured on this fixture at release/2.18.0 0e41d81e
# (build log 2026-12-15): (verified at, reads, record events) per N, and the
# reads a never-finishing backup gets before its record fills (only a
# backup that never verifies reaches the 128-event bound: N=600 verifies at 27).
# TODAY_READS_BEFORE_EVENT_BOUND is that measured count, not a design constant.
TODAY = {600: (780, 5, 27), 1200: (1380, 7, 35)}
# 2.20.0 (HAMCP-789, D128b item 2): recovery stops earlier, so that the record
# keeps room to settle. A never-finishing backup then gets one read less.
READS_BEFORE_SETTLEMENT = 29

TERMINAL = ("succeeded", "failed", "manual", "cancel")

EMPTY = Composition(
    expired=0, applied_updates=0, applied_multi_updates=0,
    applied_large_deletes=0, failed_applies=0, interrupted_applies=0,
    pending_large_deletes=0, approved_unapplied=0, pending=0,
)
# Two configuration applies cancelled in flight: they recover through the
# same sweep as a configuration (not operational) child.
INTERRUPTED = Composition(
    expired=0, applied_updates=0, applied_multi_updates=0,
    applied_large_deletes=0, failed_applies=0, interrupted_applies=2,
    pending_large_deletes=0, approved_unapplied=0, pending=0,
)


class TimedBackup(FakeOperationalGateway):
    """A backup that the inventory shows as complete ``ready_after`` s after
    dispatch (``None``: never)."""

    def __init__(self, clock: list[datetime], ready_after: int | None):
        super().__init__()
        self.clock = clock
        self.ready_after = ready_after
        self.dispatched_at: datetime | None = None
        self.reads: list[float] = []

    async def create_full_backup(self, name, *, before_dispatch, inputs=None):
        result = await super().create_full_backup(
            name, before_dispatch=before_dispatch, inputs=inputs
        )
        self.dispatched_at = self.clock[0]
        return result

    async def verify_full_backup(self, **kwargs):
        assert self.dispatched_at is not None
        elapsed = (self.clock[0] - self.dispatched_at).total_seconds()
        self.reads.append(elapsed)
        ready = self.ready_after is not None and elapsed >= self.ready_after
        self.verification = "verified" if ready else "pending"
        return await super().verify_full_backup(**kwargs)


@dataclass
class Run:
    reads: list[float]
    dispatches: int
    state: str
    verified_at: float | None
    events: Counter
    event_count: int
    elapsed: float
    others: dict[str, list[tuple]] = field(default_factory=dict)


def _terminal(state: object) -> bool:
    return str(getattr(state, "value", state)).startswith(TERMINAL)


class PromptVerificationTests(unittest.TestCase):
    maxDiff = None
    templates: dict[Composition, load_fixture.HouseTemplate] = {}

    @classmethod
    def setUpClass(cls):
        with lifted_time_budgets():
            for composition in (EMPTY, INTERRUPTED):
                cls.templates[composition] = load_fixture.house_template(composition)

    @classmethod
    def tearDownClass(cls):
        while cls.templates:
            cls.templates.popitem()[1].cleanup()

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="hamcp752-")
        self.addCleanup(self.scratch.cleanup)

    def backup(
        self,
        ready_after: int | None,
        *,
        composition: Composition = EMPTY,
        until: int,
        stop_at_event_bound: bool = False,
    ) -> Run:
        with lifted_time_budgets():
            return asyncio.run(
                self._backup(ready_after, composition, until, stop_at_event_bound)
            )

    async def _backup(self, ready_after, composition, until, stop_at_event_bound) -> Run:
        template = self.templates[composition]
        house: House = await template.open_copy(
            Path(self.scratch.name) / f"house-{len(list(Path(self.scratch.name).iterdir()))}"
        )
        try:
            gateway = TimedBackup(house.clock, ready_after)
            house.service.operational_gateway = gateway
            house.runtime = F3RuntimeIntegration(
                service=house.service,
                storage_root=str(house.root / "plans"),
                configuration_gateway=house.gateway,
                backup_gateway=gateway,
                lifecycle_gateway=None,
                provider_identity_reader=load_fixture._provider_identity,
                retention_days=90,
                core_runtime=house.core,
            )
            house.service.f3_runtime = house.runtime
            await house.recovery_pass("startup")
            others = {
                declaration["child_id"]: []
                for declaration in house.runtime.children.all_declarations()
                if not house.runtime.children.get(declaration["child_id"]).terminal
            }
            created = await house.service.create_backup_plan(
                backup_name="Synthetic backup"
            )
            created = created.get("plan", created)
            await house.approve(created)
            start = house.clock[0]
            await house.apply(created)
            task = house.service.task_repository.get_for_plan(created["plan_id"])
            child_id = house.runtime.children.declarations_for_task(task.task_id)[0][
                "child_id"
            ]
            verified_at = None
            while (house.clock[0] - start).total_seconds() < until:
                task = house.service.task_repository.get_for_plan(created["plan_id"])
                if _terminal(task.state):
                    break
                record = house.runtime.children.get(child_id)
                if stop_at_event_bound and len(record.events) >= MAX_EXECUTION_EVENTS:
                    break
                house.clock[0] += SWEEP
                await house.recovery_pass("periodic")
                offset = (house.clock[0] - start).total_seconds()
                for other in others:
                    runtime = house.runtime.children.runtime(other)
                    eligible = runtime.get("next_eligible_at")
                    others[other].append(
                        (
                            offset,
                            runtime.get("reconciliation_result"),
                            runtime.get("backoff_seconds"),
                            None if eligible is None else (
                                datetime.fromisoformat(eligible) - start
                            ).total_seconds(),
                            house.runtime.children.get(other).terminal,
                        )
                    )
            task = house.service.task_repository.get_for_plan(created["plan_id"])
            elapsed = (house.clock[0] - start).total_seconds()
            if str(getattr(task.state, "value", task.state)) == "succeeded_verified":
                verified_at = elapsed
            record = house.runtime.children.get(child_id)
            return Run(
                reads=gateway.reads,
                dispatches=gateway.dispatch_count,
                state=str(getattr(task.state, "value", task.state)),
                verified_at=verified_at,
                events=Counter(event["event_type"] for event in record.events),
                event_count=len(record.events),
                elapsed=elapsed,
                others=others,
            )
        finally:
            await house.service.aclose_projection_rebuild()
            house.close()

    # -- the window ---------------------------------------------------------

    def test_a_ten_minute_backup_is_verified_within_one_lease_of_completion(self):
        run = self.backup(600, until=1800)
        self.assertEqual(run.state, "succeeded_verified", run)
        self.assertLessEqual(run.verified_at - 600, LEASE_SECONDS, run.reads)
        self.assertLess(run.verified_at, TODAY[600][0])
        self.assertEqual(run.dispatches, 1)

    def test_inside_the_window_the_backup_is_read_every_lease(self):
        run = self.backup(None, until=WINDOW_SECONDS)
        inside = [read for read in run.reads if read <= WINDOW_SECONDS]
        self.assertEqual(
            inside, [float(t) for t in range(0, WINDOW_SECONDS + 1, LEASE_SECONDS)]
        )
        # No pass waited on a live lease: every recovery claim read.
        self.assertEqual(run.events["recovery_claimed"], len(run.reads) - 1)
        self.assertEqual(run.dispatches, 1)

    def test_short_backups_are_verified_no_later_than_today(self):
        for ready_after, today in ((20, 120), (60, 120), (100, 120), (200, 240)):
            with self.subTest(ready_after=ready_after):
                run = self.backup(ready_after, until=900)
                self.assertEqual(run.state, "succeeded_verified", run)
                self.assertLessEqual(run.verified_at, today)
                self.assertEqual(run.dispatches, 1)

    # -- after the window ---------------------------------------------------

    def test_after_the_window_the_doubling_to_the_cap_resumes(self):
        run = self.backup(None, until=3600)
        after = [read for read in run.reads if read > WINDOW_SECONDS]
        gaps = [later - earlier for earlier, later in zip(run.reads, run.reads[1:])]
        late = gaps[-len(after):]
        self.assertTrue(after, run.reads)
        self.assertGreater(max(late), LEASE_SECONDS, run.reads)
        self.assertEqual(late[-1], CAP_SECONDS, run.reads)
        self.assertTrue(all(gap <= CAP_SECONDS for gap in gaps), run.reads)
        self.assertEqual(run.dispatches, 1)

    # -- costs not above today's --------------------------------------------

    def test_events_per_read_are_not_above_todays(self):
        for ready_after, (_at, reads, events) in TODAY.items():
            with self.subTest(ready_after=ready_after):
                run = self.backup(ready_after, until=ready_after + 900)
                self.assertEqual(run.state, "succeeded_verified", run)
                self.assertLessEqual(
                    run.event_count / len(run.reads), events / reads, run.events
                )

    def test_reads_before_the_record_settles_are_at_least_29(self):
        run = self.backup(None, until=24 * 3600, stop_at_event_bound=True)
        self.assertEqual(run.state, "manual_review_required", run)
        self.assertLess(run.event_count, MAX_EXECUTION_EVENTS, run.events)
        self.assertGreaterEqual(len(run.reads), READS_BEFORE_SETTLEMENT)
        self.assertEqual(run.dispatches, 1)

    # -- other children -----------------------------------------------------

    def test_configuration_children_keep_todays_cadence(self):
        run = self.backup(600, composition=INTERRUPTED, until=1800)
        self.assertEqual(run.state, "succeeded_verified", run)
        self.assertEqual(len(run.others), 2)
        for child_id, sequence in run.others.items():
            with self.subTest(child=child_id):
                settled = next(i for i, row in enumerate(sequence) if row[4])
                self.assertEqual(sequence[: settled + 1], CONFIGURATION_TODAY)


# Today's sweep-by-sweep runtime of each interrupted configuration child
# (seconds after the backup apply; result, backoff, next eligible, terminal),
# measured at release/2.18.0 0e41d81e: the doubling backoff from startup,
# eligible again at +90 and then +210, settled by the pass at +210 s.
CONFIGURATION_TODAY = [
    (30.0, "observation_pending", 60, 90.0, False),
    (60.0, "observation_pending", 60, 90.0, False),
    (90.0, "observation_pending", 120, 210.0, False),
    (120.0, "observation_pending", 120, 210.0, False),
    (150.0, "observation_pending", 120, 210.0, False),
    (180.0, "observation_pending", 120, 210.0, False),
    (210.0, "transition_processed", 0, None, True),
]


class PromptObservationRuleTests(unittest.TestCase):
    """The doubt rules of ``_prompt_observation_at``, one per guard.

    Each case changes one input of an otherwise eligible child; anything in
    doubt returns ``None`` (today's doubling backoff decides).
    """

    NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    CHILD = "child-synthetic-1"

    def setUp(self):
        self.locks = [
            self.lock("lock/a", 1, LEASE_SECONDS),
            self.lock("lock/b", 2, LEASE_SECONDS - 30),
        ]
        self.record = SimpleNamespace(
            terminal=False,
            adapter_id=OPERATIONAL_ADAPTER_ID,
            dispatch_intent={
                "committed_at": (self.NOW - timedelta(seconds=60)).isoformat()
            },
            lock_tokens=[
                {"key": "lock/a", "generation": 1},
                {"key": "lock/b", "generation": 2},
            ],
        )

    def lock(self, key, generation, expires_in, **changes):
        values = dict(
            task_id=self.CHILD,
            key=key,
            generation=generation,
            conflict_hold=None,
            lease_expires_at=(self.NOW + timedelta(seconds=expires_in)).isoformat(),
        )
        values.update(changes)
        return SimpleNamespace(**values)

    def at(self, record=None, now=None):
        runtime = SimpleNamespace(locks=SimpleNamespace(records=lambda: list(self.locks)))
        return F3RuntimeIntegration._prompt_observation_at(
            runtime, self.CHILD, record or self.record, now=now or self.NOW
        )

    def test_an_eligible_child_waits_for_its_earliest_lease(self):
        self.assertEqual(
            self.at(), self.NOW + timedelta(seconds=LEASE_SECONDS - 30)
        )

    def test_a_terminal_child_is_not_held(self):
        self.record.terminal = True
        self.assertIsNone(self.at())

    def test_a_configuration_child_is_not_held(self):
        self.record.adapter_id = "configuration_synthetic"
        self.assertIsNone(self.at())

    def test_a_child_without_a_dispatch_intent_is_not_held(self):
        self.record.dispatch_intent = None
        self.assertIsNone(self.at())

    def test_a_child_without_lock_tokens_is_not_held(self):
        self.record.lock_tokens = []
        self.assertIsNone(self.at())

    def test_the_window_ends_ten_minutes_after_dispatch(self):
        def committed(seconds_ago):
            self.record.dispatch_intent = {
                "committed_at": (self.NOW - timedelta(seconds=seconds_ago)).isoformat()
            }
        committed(WINDOW_SECONDS - 1)
        self.assertIsNotNone(self.at())
        committed(WINDOW_SECONDS)
        self.assertIsNone(self.at())

    def test_a_missing_lock_is_doubt(self):
        self.locks = self.locks[:1]
        self.assertIsNone(self.at())

    def test_a_lock_of_another_task_is_doubt(self):
        self.locks[1] = self.lock("lock/b", 2, 60, task_id="child-synthetic-2")
        self.assertIsNone(self.at())

    def test_a_lock_of_another_generation_is_doubt(self):
        self.locks[1] = self.lock("lock/b", 3, 60)
        self.assertIsNone(self.at())

    def test_a_conflict_hold_is_doubt(self):
        self.locks[1] = self.lock("lock/b", 2, 60, conflict_hold={"reason": "synthetic"})
        self.assertIsNone(self.at())

    def test_an_expired_lease_is_not_waited_for(self):
        self.locks[1] = self.lock("lock/b", 2, 0)
        self.assertIsNone(self.at())

    def test_a_lease_beyond_the_cap_is_doubt(self):
        self.locks = [self.lock("lock/a", 1, CAP_SECONDS + 1), self.lock("lock/b", 2, CAP_SECONDS + 1)]
        self.assertIsNone(self.at())
        self.locks = [self.lock("lock/a", 1, CAP_SECONDS), self.lock("lock/b", 2, CAP_SECONDS)]
        self.assertEqual(self.at(), self.NOW + timedelta(seconds=CAP_SECONDS))

    def test_an_unreadable_time_is_doubt(self):
        self.record.dispatch_intent = {"committed_at": "not-a-time"}
        self.assertIsNone(self.at())
        self.setUp()
        self.locks[0] = self.lock("lock/a", 1, 60, lease_expires_at="2026-01-01T12:01:00")
        self.assertIsNone(self.at())


if __name__ == "__main__":
    unittest.main()
