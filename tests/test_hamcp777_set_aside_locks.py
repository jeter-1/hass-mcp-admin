"""HAMCP-777: how the lock store treats the locks of a set-aside change."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import itertools
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.f3.contracts import LockMode  # noqa: E402
from ha_mcp_engineering.f3.locks import (  # noqa: E402
    DurableLockStore,
    LockConflict,
    LockOwnershipError,
    LockReservation,
    SetAsideBlocker,
    SetAsideLocks,
    SetAsideStep,
    publish_set_aside_locks,
)
from ha_mcp_engineering.fan.service import MAX_BLOCKING_TASKS  # noqa: E402
from tests import test_hamcp192_observing_fix as fan  # noqa: E402
from tests.test_f3_lock_manager import (  # noqa: E402
    TIMING,
    FakeClock,
    _owner,
    _request,
)


KEY = "dashboard:a"
MODES = {"shared": LockMode.SHARED, "exclusive": LockMode.EXCLUSIVE}
OWNER_FIELDS = ("task_id", "plan_id", "operation_id", "attempt_id")


def identity(owner) -> tuple[str, str, str, str]:
    return tuple(getattr(owner, name) for name in OWNER_FIELDS)


def aside(*reservations, proven=(), steps=None, ends=False) -> SetAsideLocks:
    if steps is None:
        steps = {item.task_id: SetAsideStep(item.plan_id, ends) for item in reservations}
    return SetAsideLocks(tuple(reservations), frozenset(proven), steps)


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        self.addCleanup(publish_set_aside_locks, self.root, None)
        self.clock = FakeClock()
        self.store = DurableLockStore(self.root)

    def acquire(self, owner, *requests, store=None):
        return (store or self.store).acquire_once(
            requests, owner=owner, timing=TIMING, now=self.clock.now()
        )

    def refused(self, owner, *requests, store=None) -> bool:
        """Whether a request is refused; a refusal leaves the file as it was."""
        store = store or self.store
        before = store.state_path.read_bytes() if store.state_path.exists() else None
        try:
            handle = self.acquire(owner, *requests, store=store)
        except LockConflict:
            after = store.state_path.read_bytes() if store.state_path.exists() else None
            self.assertEqual(before, after)
            return True
        store.release(handle)
        return False


class OneRuleTests(Fixture):
    def test_the_mode_alone_decides_for_a_reservation(self):
        for held, asked in itertools.product(MODES, MODES):
            with self.subTest(held=held, asked=asked):
                publish_set_aside_locks(
                    self.root, aside(LockReservation(KEY, held, "step", "change"))
                )
                self.assertIs(
                    self.refused(_owner("b"), _request(KEY, MODES[asked])),
                    "exclusive" in (held, asked),
                )

    def test_a_proven_row_blocks_as_a_running_lease_does(self):
        """All combinations of mode, lease, hold and how far the proof fits."""
        changes = [None, *OWNER_FIELDS, "unproven"]
        for held, asked, expired, hold, change in itertools.product(
            MODES, MODES, (False, True), (False, True), changes
        ):
            with self.subTest(held=held, asked=asked, expired=expired, hold=hold, change=change):
                owner = _owner("a")
                self.acquire(owner, _request(KEY, MODES[held]))
                row = replace(self.store.records()[0], conflict_hold=hold)
                proven = [] if change == "unproven" else [identity(
                    owner if change is None else replace(owner, **{change: "other"})
                )]
                now = self.clock.now() + timedelta(seconds=61 if expired else 1)
                publish_set_aside_locks(self.root, None)
                today = self.store.holder_blocks(row, asked, now)
                self.assertIs(today, hold or expired or "exclusive" in (held, asked))
                publish_set_aside_locks(self.root, aside(proven=proven))
                answer = self.store.holder_blocks(row, asked, now)
                if change is None and not hold:
                    self.assertIs(answer, "exclusive" in (held, asked))
                else:
                    self.assertIs(answer, today)
                publish_set_aside_locks(self.root, None)
                self.store.release(self.acquire(owner, _request(KEY, MODES[held])))

    def test_an_expired_proven_shared_row_lets_another_shared_owner_in(self):
        owner = _owner("a")
        self.acquire(owner, _request(KEY, LockMode.SHARED))
        self.clock.advance(61)
        self.assertTrue(self.refused(_owner("b"), _request(KEY, LockMode.SHARED)))
        publish_set_aside_locks(self.root, aside(proven=[identity(owner)]))
        self.assertFalse(self.refused(_owner("b"), _request(KEY, LockMode.SHARED)))
        self.assertTrue(self.refused(_owner("b"), _request(KEY)))
        self.assertEqual([item.task_id for item in self.store.records()], [owner.task_id])


class ReservationTests(Fixture):
    def test_only_the_reserved_key_is_refused(self):
        publish_set_aside_locks(
            self.root, aside(LockReservation(KEY, "exclusive", "step", "change"))
        )
        self.assertFalse(self.refused(_owner("b"), _request("dashboard:b")))
        with self.assertRaises(LockConflict) as caught:
            self.acquire(_owner("b"), _request("dashboard:b"), _request(KEY))
        self.assertEqual(caught.exception.keys, (KEY,))
        self.assertEqual(self.store.records(), ())

    def test_every_store_on_the_folder_sees_it_and_no_other_folder_does(self):
        second = DurableLockStore(Path(self.root) / "." )
        with tempfile.TemporaryDirectory() as other_root:
            link = Path(other_root) / "link"
            link.symlink_to(self.root)
            linked, other = DurableLockStore(link), DurableLockStore(other_root)
            publish_set_aside_locks(
                self.root, aside(LockReservation(KEY, "exclusive", "step", "change"))
            )
            for store, expected in ((self.store, True), (second, True), (linked, True), (other, False)):
                self.assertIs(self.refused(_owner("b"), _request(KEY), store=store), expected)

    def test_a_new_value_replaces_the_old_one_as_a_whole(self):
        publish_set_aside_locks(
            self.root, aside(LockReservation(KEY, "exclusive", "step", "change"))
        )
        publish_set_aside_locks(
            self.root, aside(LockReservation("dashboard:b", "exclusive", "next", "change"))
        )
        self.assertFalse(self.refused(_owner("b"), _request(KEY)))
        self.assertTrue(self.refused(_owner("b"), _request("dashboard:b")))
        publish_set_aside_locks(self.root, None)
        self.assertFalse(self.refused(_owner("b"), _request("dashboard:b")))

    def test_it_is_looked_up_inside_the_transaction(self):
        def publish(stage):
            if stage == "before_state_read":
                publish_set_aside_locks(
                    self.root, aside(LockReservation(KEY, "exclusive", "step", "change"))
                )

        self.store._fault_hook = publish
        with self.assertRaises(LockConflict):
            self.acquire(_owner("b"), _request(KEY))
        self.store._fault_hook = None
        self.assertEqual(self.store.records(), ())

    def test_an_owner_that_already_has_its_locks_keeps_them(self):
        handle = self.acquire(_owner("b"), _request(KEY))
        publish_set_aside_locks(
            self.root, aside(LockReservation(KEY, "exclusive", "step", "change"))
        )
        self.assertEqual(self.acquire(_owner("b"), _request(KEY)).tokens, handle.tokens)
        self.store.validate_handle(handle, now=self.clock.now())
        self.store.renew(handle, now=self.clock.now())

    def test_a_reservation_is_checked_when_it_is_made(self):
        for key, mode in (("", "shared"), (KEY, "other")):
            with self.assertRaises(ValueError):
                LockReservation(key, mode, "step", "change")
        with self.assertRaises(ValueError):
            aside(LockReservation(KEY, "shared", "step", "change"), steps={})


class TransferTests(Fixture):
    """The step after an undo step takes over its locks by the same rule."""

    def transfer(self, handle, mode):
        return self.store.transfer_complete(
            (_request(KEY, MODES[mode]),), predecessor=handle,
            expected_records=tuple(
                item for item in self.store.records() if item.task_id == handle.owner.task_id
            ),
            owner=replace(handle.owner, owner_id="next", task_id="next", attempt_id="next"),
            timing=TIMING, now=self.clock.now(),
        )

    def test_every_holder_beside_the_set(self):
        """A shared set beside: a reservation, or a row of a set-aside step."""
        for kind, held, own in itertools.product(
            ("reservation", "expired_proven", "expired_other_attempt", "expired_unproven"),
            MODES, MODES,
        ):
            with self.subTest(kind=kind, held=held, own=own):
                publish_set_aside_locks(self.root, None)
                self.store.state_path.unlink(missing_ok=True)
                foreign = _owner("aside")
                if kind != "reservation":
                    if "exclusive" in (held, own):
                        continue  # two such rows cannot stand side by side
                    self.acquire(foreign, _request(KEY, MODES[held]))
                    self.clock.advance(59)
                handle = self.acquire(_owner("a"), _request(KEY, MODES[own]))
                self.clock.advance(2)
                expected = "exclusive" in (held, own) or kind in (
                    "expired_other_attempt", "expired_unproven"
                )
                publish_set_aside_locks(self.root, {
                    "reservation": aside(LockReservation(KEY, held, "step", "change")),
                    "expired_proven": aside(proven=[identity(foreign)]),
                    "expired_other_attempt": aside(
                        proven=[identity(replace(foreign, attempt_id="other"))]
                    ),
                    "expired_unproven": aside(),
                }[kind])
                before = self.store.state_path.read_bytes()
                if expected:
                    with self.assertRaises(LockOwnershipError):
                        self.transfer(handle, own)
                    self.assertEqual(self.store.state_path.read_bytes(), before)
                else:
                    self.assertEqual(self.transfer(handle, own).owner.task_id, "next")


class BlockerTests(Fixture):
    def blockers(self, *requests):
        return self.store.set_aside_blockers(requests, now=self.clock.now())

    def test_nothing_set_aside_names_nobody_and_reads_nothing(self):
        self.acquire(_owner("a"), _request(KEY))
        reads = []
        self.store._fault_hook = reads.append
        self.assertEqual(self.blockers(_request(KEY)), ())
        self.assertEqual(reads, [])

    def test_a_reservation_and_a_row_are_named_once_per_step_and_key(self):
        owner = _owner("a")
        self.acquire(owner, _request(KEY), _request("dashboard:c"))
        ordinary = _owner("ordinary")
        self.acquire(ordinary, _request("dashboard:d"))
        self.clock.advance(61)
        publish_set_aside_locks(self.root, aside(
            LockReservation(KEY, "exclusive", owner.task_id, owner.plan_id),
            LockReservation("dashboard:b", "shared", "step", "change"),
            steps={
                owner.task_id: SetAsideStep(owner.plan_id, True),
                "step": SetAsideStep("change", False),
            },
        ))
        self.assertEqual(
            self.blockers(
                _request("dashboard:d"), _request("dashboard:c"),
                _request("dashboard:b"), _request(KEY),
            ),
            (
                SetAsideBlocker(KEY, owner.task_id, owner.plan_id, False, True),
                SetAsideBlocker("dashboard:b", "step", "change", False, False),
                SetAsideBlocker("dashboard:c", owner.task_id, owner.plan_id, False, True),
            ),
        )
        # A shared request beside a shared reservation is not refused, so not named.
        self.assertEqual(self.blockers(_request("dashboard:b", LockMode.SHARED)), ())
        self.assertEqual(self.blockers(_request("dashboard:e")), ())

    def test_a_hold_of_a_set_aside_step_says_that_it_is_a_hold(self):
        handle = self.acquire(_owner("a"), _request(KEY))
        self.store.promote_to_conflict_hold(handle, reason_code="unresolved")
        publish_set_aside_locks(self.root, aside(
            steps={handle.owner.task_id: SetAsideStep(handle.owner.plan_id, True)}
        ))
        (blocker,) = self.blockers(_request(KEY, LockMode.SHARED))
        self.assertTrue(blocker.conflict_hold)


class OtherFolderTests(Fixture):
    """Codex round 1, F1B-05: a proof counts only for its own folder.

    Two stores hold the same owner on the same key, both leases ran out. Only
    a proof of the folder that is asked may let another shared request in.
    """

    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.other = temporary.name
        self.addCleanup(publish_set_aside_locks, self.other, None)
        self.owner = _owner("a")
        self.shared = _request(KEY, LockMode.SHARED)
        self.acquire(self.owner, self.shared)

    def each_folder(self, check):
        for name, folder, refused in (
            ("nowhere", None, True), ("another", self.other, True),
            ("its own", self.root, False),
        ):
            with self.subTest(proof=name):
                publish_set_aside_locks(self.root, None)
                publish_set_aside_locks(self.other, None)
                if folder is not None:
                    publish_set_aside_locks(folder, aside(
                        proven=[identity(self.owner)],
                        steps={self.owner.task_id: SetAsideStep(self.owner.plan_id, False)},
                    ))
                check(refused)

    def test_a_new_request(self):
        self.clock.advance(61)
        self.each_folder(lambda refused: self.assertIs(
            refused, self.refused(_owner("b"), self.shared)))

    def test_a_transfer(self):
        self.clock.advance(59)
        handle = self.acquire(_owner("b"), self.shared)
        self.clock.advance(2)
        def move():
            return self.store.transfer_complete(
                (self.shared,), predecessor=handle,
                expected_records=tuple(
                    item for item in self.store.records()
                    if item.task_id == handle.owner.task_id),
                owner=replace(handle.owner, owner_id="next", task_id="next",
                              attempt_id="next"),
                timing=TIMING, now=self.clock.now())

        def check(refused):
            before = self.store.state_path.read_bytes()
            if refused:
                with self.assertRaises(LockOwnershipError):
                    move()
                self.assertEqual(before, self.store.state_path.read_bytes())
            else:
                self.assertEqual("next", move().owner.task_id)

        self.each_folder(check)

    def test_the_rule_and_the_named_blockers(self):
        self.clock.advance(61)
        (row,) = self.store.records()
        self.each_folder(lambda refused: self.assertIs(
            refused, self.store.holder_blocks(row, "shared", self.clock.now())))
        # The change is known here, its proof only in the other folder.
        publish_set_aside_locks(self.other, aside(proven=[identity(self.owner)]))
        publish_set_aside_locks(self.root, aside(
            steps={self.owner.task_id: SetAsideStep(self.owner.plan_id, False)}))
        self.assertEqual([self.owner.task_id], [
            item.task_id for item in
            self.store.set_aside_blockers((self.shared,), now=self.clock.now())])


class BlockingTasksOfADirectCommandTests(fan.ObservingFixture):
    """The refusal of a fan command names the set-aside change behind it."""

    FAN = "entity:fan.synthetic"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(publish_set_aside_locks, self.tmp.name, None)

    def entry(self, task_id, *, ends, hold=False):
        return {
            "task_id": task_id, "lock_key": self.FAN, "conflict_hold": hold,
            "state": "set_aside",
            "lease_status": "reserved_by_set_aside_change",
            "expected_release_at": None,
            "release": ("ends_24_hours_after_the_send" if ends
                        else "restore_the_whole_addon_backup"),
        }

    def reservation(self, task_id):
        return LockReservation(self.FAN, LockMode.EXCLUSIVE, task_id, "plan")

    async def refusal(self):
        writes = self.transport.writes
        receipt = await self.call(self.request())
        self.assertEqual("lock_conflict", receipt["terminal_outcome"], receipt)
        self.assertEqual(writes, self.transport.writes)
        return receipt["blocking_tasks"]

    async def test_a_reservation_is_named_with_its_way_out(self):
        for ends in (True, False):
            with self.subTest(ends=ends):
                publish_set_aside_locks(
                    self.tmp.name, aside(self.reservation("gone"), ends=ends))
                self.assertEqual(
                    [self.entry("gone", ends=ends)], await self.refusal())

    async def test_it_wins_over_the_text_of_its_own_row(self):
        held = (await self.held_task()).task_id
        self.assertEqual(["governed_hold_release_required"], [
            item["release"] for item in await self.refusal()])
        publish_set_aside_locks(self.tmp.name, aside(
            steps={held: SetAsideStep("plan", True)}))
        self.assertEqual(
            [self.entry(held, ends=True, hold=True)], await self.refusal())

    async def test_a_proof_of_another_folder_hides_no_blocker(self):
        """An expired shared row still blocks, and is still named."""

        first = self.request()
        await self.call(first)
        self.clock.advance(31)
        rows = self.owned(first.task_id)
        with tempfile.TemporaryDirectory() as other:
            self.addCleanup(publish_set_aside_locks, other, None)
            publish_set_aside_locks(other, aside(
                proven=[identity(row) for row in rows]))
            requested = {row.key: "shared" for row in rows}
            now = self.service.now()
            self.assertEqual({row.key for row in rows}, {
                row.key for row in rows
                if self.service.locks.holder_blocks(row, requested[row.key], now)})
            self.assertEqual(
                {first.task_id}, {item["task_id"] for item in await self.refusal()})

    async def test_it_comes_first_and_the_list_stays_bounded(self):
        await self.held_task()
        (ordinary,) = await self.refusal()
        names = [f"step-{number}" for number in range(MAX_BLOCKING_TASKS + 1)]
        for count in range(1, len(names) + 1):
            with self.subTest(count=count):
                publish_set_aside_locks(self.tmp.name, aside(
                    *(self.reservation(name) for name in names[:count])))
                expected = [
                    self.entry(name, ends=False) for name in names[:count]
                ] + [ordinary]
                self.assertEqual(
                    expected[:MAX_BLOCKING_TASKS], await self.refusal())


if __name__ == "__main__":
    unittest.main()
