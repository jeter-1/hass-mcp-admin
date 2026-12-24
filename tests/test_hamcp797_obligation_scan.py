"""HAMCP-789/797 (R220-05): the clean-up scan reaches every open duty.

A duty that stays open under an ended parent has one small file. Each sweep
reads at most 16 of them, acts on at most 4 that are due and remembers where
it stopped, also across a restart. A duty that keeps failing, or a file that
cannot be read, must never stop a later one from being reached.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import sys
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_release_audit as releases

from ha_mcp_engineering.f3.locks import DurableLockError
from ha_mcp_engineering.f3.persistence import ExecutionStorageError
from ha_mcp_engineering.f3_runtime.repository import ChildExecutionRepository
from ha_mcp_engineering.governance.task_models import TERMINAL_TASK_STATES

DIRECTORY = "terminal-obligations"
CURSOR = "cursor.json"
READS, ACTIONS = 16, 4
HOLD_TARGETS = ("automation", "input_boolean", "input_number")
TAIL_TARGET = "script"
ADDONS = ("local_test_addon", "local_other_addon")

_listeners: list = []


def _on_event(event, args):
    for listener in tuple(_listeners):
        listener(event, args)


# An audit hook cannot be removed, so one is installed and stays idle.
sys.addaudithook(_on_event)


def name_of(declaration):
    return hashlib.sha256(declaration["child_id"].encode()).hexdigest() + ".json"


class _Scan(releases._Releases):
    @property
    def directory(self):
        return self.runtime.children.root / DIRECTORY

    async def tails(self, count):
        """Finished reloads whose last audit events were refused."""

        self.lifecycle.mode = "success"
        found = []
        with self.refusing():
            for _ in range(count):
                plan = await self._grant(
                    await self.service.create_reload_plan(reload_target=TAIL_TARGET)
                )
                result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
                self.assertIn(
                    self.task(result["task_id"]).state, TERMINAL_TASK_STATES
                )
                (declaration,) = self.runtime.children.declarations_for_task(
                    result["task_id"]
                )
                self.assertTrue(self.child(declaration).terminal)
                self.assertGreater(self.undelivered(declaration), 0)
                found.append(declaration)
        return found

    def adopt(self, limit):
        """One slice of the historical scan that may make ``limit`` changes."""

        return self.runtime._reconcile_orphaned_children(
            declarations=self.runtime.children.all_declarations(),
            now=self.clock(),
            sweep_started=0.0,
            transition_limit=limit,
            monotonic=lambda: 0.0,
        )

    def unreadable_files(self, count):
        """Files nobody can read, all sorted before any real one."""

        self.directory.mkdir(exist_ok=True)
        paths = [self.directory / f"{'0' * 60}{n:04x}.json" for n in range(count)]
        for path in paths:
            path.write_bytes(b"not json")
        return paths

    def spoil(self, declaration, content=b"not json"):
        self.directory.mkdir(exist_ok=True)
        path = self.directory / name_of(declaration)
        path.write_bytes(content)
        return path

    @contextmanager
    def refusing_only(self, declarations):
        """The audit refuses these children; yields the refused attempts."""

        wanted = [item["child_id"] for item in declarations]
        write, attempts = self.service.audit.write_batch, []

        def batch(entries, **kwargs):
            entries = list(entries)
            text = json.dumps(entries, default=str)
            for child_id in wanted:
                if child_id in text:
                    attempts.append(child_id)
                    return 0
            return write(entries, **kwargs)

        with patch.object(self.service.audit, "write_batch", batch):
            yield attempts

    @contextmanager
    def disk(self):
        """Counts file reads and listings of the obligation directory."""

        directory, seen = str(self.directory), {"reads": 0, "listings": 0}

        def listener(event, args):
            if event in ("os.listdir", "os.scandir"):
                seen["listings"] += str(args[0]) == directory
            elif event == "open" and isinstance(args[0], (str, os.PathLike)):
                parent, name = os.path.split(os.fspath(args[0]))
                seen["reads"] += (
                    parent == directory
                    and name != CURSOR
                    and args[2] & os.O_ACCMODE == os.O_RDONLY
                )

        _listeners.append(listener)
        try:
            yield seen
        finally:
            _listeners.remove(listener)


class ObligationScanTests(_Scan):
    async def test_a_later_due_release_behind_four_that_keep_failing(self):
        holds = []
        for target in HOLD_TARGETS:
            _plan, _task, declaration = await self.started(
                lambda: self.service.create_reload_plan(reload_target=target)
            )
            holds.append(declaration)
        self.clock.advance(seconds=1900)
        await self.sweeps(2)
        self.assertEqual(
            {(f"reload:{target}", True) for target in HOLD_TARGETS}, set(self.rows())
        )
        last, failing = max(holds, key=name_of), []
        while sum(name_of(item) < name_of(last) for item in failing) < 4:
            self.assertLess(len(failing), 400)
            failing += await self.tails(1)
        self.clock.advance(hours=25)
        limit = len(failing) + len(holds) + 4
        with self.refusing_only(failing) as attempts:
            await self.sweeps(limit)
            with self.subTest("every due release happened"):
                self.assertEqual([], self.rows())
            with self.subTest("each failing duty was tried, and backed off"):
                for item in failing:
                    self.assertIn(attempts.count(item["child_id"]), range(1, limit))
            # They never succeed: an hour is the longest wait between tries.
            attempts.clear()
            for _ in range(12 + len(failing)):
                self.clock.advance(hours=2)
                await self.runtime.recover_once("periodic")
            with self.subTest("a failure is retried without an end"):
                for item in failing:
                    self.assertGreaterEqual(attempts.count(item["child_id"]), 2)
                    self.assertTrue((self.directory / name_of(item)).exists())
        for _ in range(4 + len(failing)):
            self.clock.advance(hours=2)
            await self.runtime.recover_once("periodic")
        self.assertEqual([0] * len(failing), [self.undelivered(i) for i in failing])
        self.assertFalse([p for p in self.directory.glob("*.json") if p.name != CURSOR])

    async def reached(self, *, restart, count=5, unreadable=20):
        failing = await self.tails(count)
        paths = self.unreadable_files(unreadable)
        with self.refusing_only(failing) as attempts:
            for _ in range(8):
                if restart:
                    self.restart()
                await self.sweeps(1)
        self.assertEqual({i["child_id"] for i in failing}, set(attempts))
        self.assertEqual({b"not json"}, {path.read_bytes() for path in paths})

    async def test_lost_files_come_back_within_the_limit_of_a_sweep(self):
        await self.tails(3)
        for path in self.directory.glob("*.json"):
            if path.name != CURSOR:
                path.unlink()
        names = self.runtime.children.terminal_obligation_names
        for left, limit in ((1, 1), (3, 2)):
            with self.subTest(limit=limit):
                self.assertEqual(limit, self.adopt(limit)["processed"])
                self.assertEqual(left, len(names()))

    async def test_more_unreadable_files_than_one_sweep_reads(self):
        await self.reached(restart=False)

    async def test_a_restart_in_the_middle_of_every_scan(self):
        await self.reached(restart=True)

    async def test_an_unusable_cursor_starts_at_the_first_name(self):
        failing = await self.tails(2)
        self.directory.mkdir(exist_ok=True)
        (self.directory / CURSOR).write_bytes(b"not json")
        await self.sweeps(3)
        self.assertEqual([0, 0], [self.undelivered(item) for item in failing])

    async def test_at_most_four_are_acted_on_in_one_sweep(self):
        failing = await self.tails(9)
        reached = set()
        with self.refusing_only(failing) as attempts:
            for _ in range(6):
                attempts.clear()
                await self.sweeps(1)
                self.assertLessEqual(len(attempts), ACTIONS)
                reached |= set(attempts)
        self.assertEqual({item["child_id"] for item in failing}, reached)

    async def test_reads_stay_bounded_with_350_files(self):
        failing = await self.tails(5)
        self.unreadable_files(345)
        with self.refusing_only(failing) as attempts:
            for _ in range(350 // READS + 6):
                with self.disk() as seen:
                    await self.sweeps(1)
                self.assertLessEqual(seen["reads"], READS)
                self.assertLessEqual(seen["listings"], 1)
        self.assertEqual({item["child_id"] for item in failing}, set(attempts))

    # -- a file whose content is wrong --------------------------------------

    async def test_a_spoiled_file_is_rebuilt_from_its_child(self):
        """Wrong content is the same as a lost file: the child record decides."""

        for content in (b"not json", b"", b"[]", b"{}", b"\xff\xfe"):
            with self.subTest(content):
                await self.asyncTearDown()
                await self.asyncSetUp()
                (declaration,) = await self.tails(1)
                path = self.spoil(declaration, content)
                with self.refusing():
                    await self.sweeps(3)
                self.assertTrue(path.exists())
                self.assertNotEqual(content, path.read_bytes())
                self.assertTrue(json.loads(path.read_text(encoding="utf-8")))
                self.assertGreater(self.undelivered(declaration), 0)
                self.clock.advance(hours=2)
                await self.sweeps(3)
                self.assertEqual(0, self.undelivered(declaration))
                self.assertFalse(path.exists())

    async def test_a_spoiled_file_of_a_child_that_owes_nothing_is_removed(self):
        (declaration,) = await self.tails(1)
        await self.sweeps(3)
        self.assertEqual(0, self.undelivered(declaration))
        path = self.spoil(declaration)
        await self.sweeps(3)
        self.assertFalse(path.exists())

    async def test_a_file_the_storage_refuses_to_read_stays(self):
        """A read error says nothing about the content; it may pass."""

        failing = await self.tails(3)
        with self.refusing():
            await self.sweeps(2)
        blocked = self.directory / name_of(min(failing, key=name_of))
        content = blocked.read_bytes()
        aside = blocked.with_suffix(".aside")
        blocked.rename(aside)
        # A link to itself: opening fails, replacing or removing would work.
        blocked.symlink_to(blocked.name)
        with self.assertRaises(OSError):
            blocked.read_bytes()
        self.clock.advance(hours=2)
        await self.sweeps(3)
        self.assertTrue(blocked.is_symlink())
        others = [item for item in failing if name_of(item) != blocked.name]
        self.assertEqual([0, 0], [self.undelivered(item) for item in others])
        blocked.unlink()
        aside.rename(blocked)
        self.assertEqual(content, blocked.read_bytes())
        self.clock.advance(hours=2)
        await self.sweeps(3)
        self.assertEqual([0] * 3, [self.undelivered(item) for item in failing])
        self.assertFalse(blocked.exists())

    async def drain(self, *, late=False):
        """One scan over the files alone; nothing else puts a file back."""

        return await self.runtime._drain_terminal_obligations(
            self.runtime.children.terminal_obligation_names(),
            now=self.service.now(),
            stop=lambda: late,
        )

    async def test_a_late_sweep_still_reads_one_file_and_no_more(self):
        failing = sorted(await self.tails(3), key=name_of)
        for done in (1, 2):
            result = await self.drain(late=True)
            self.assertEqual(1, result["acted"])
            self.assertEqual(done, [self.undelivered(i) for i in failing].count(0))

    async def test_a_file_that_cannot_be_read_does_not_end_the_scan(self):
        failing = sorted(await self.tails(3), key=name_of)
        blocked = self.directory / name_of(failing[0])
        blocked.unlink()
        blocked.symlink_to(blocked.name)
        self.assertEqual(2, (await self.drain())["acted"])
        self.assertEqual([0, 0], [self.undelivered(i) for i in failing[1:]])

    async def test_a_spoiled_file_is_written_again_in_the_same_step(self):
        (declaration,) = await self.tails(1)
        path = self.spoil(declaration)
        result = await self.drain()
        self.assertEqual((0, True), (result["acted"], result["changed"]))
        self.assertEqual("adopted", json.loads(path.read_bytes())["reason"])

    # -- one decision for both scan positions -------------------------------

    def positions(self):
        paths = self.runtime.children.recovery_cursor_path, self.directory / CURSOR
        return [path.read_bytes() if path.exists() else None for path in paths]

    async def moved(self):
        """Which of the two scan positions one sweep saved."""

        before = self.positions()
        await self.sweeps(1)
        return tuple(a != b for a, b in zip(before, self.positions()))

    async def two_scans_that_always_move(self):
        await self.tails(3)
        await self.sweeps(3)
        self.unreadable_files(20)
        self.assertEqual([(True, True)] * 3, [await self.moved() for _ in range(3)])

    @contextmanager
    def walking(self):
        self.runtime._health_fence_holders += 1
        try:
            yield
        finally:
            self.runtime._health_fence_holders -= 1

    async def test_both_positions_wait_together_and_are_saved_together(self):
        await self.two_scans_that_always_move()
        with self.walking():
            moved = [await self.moved() for _ in range(8)]
        wait, save = (False, False), (True, True)
        self.assertEqual([wait, wait, wait, save] * 2, moved)
        self.assertEqual(save, await self.moved())

    async def test_an_obligation_that_was_worked_on_saves_both(self):
        await self.two_scans_that_always_move()
        failing = await self.tails(1)
        with self.refusing_only(failing) as attempts, self.walking():
            for _ in range(12):
                attempts.clear()
                self.clock.advance(hours=2)
                moved = await self.moved()
                self.assertEqual(moved[0], moved[1])
                if attempts:
                    self.assertEqual((True, True), moved)
                    return
        self.fail("the obligation was never reached")

    async def test_an_orphan_that_was_worked_on_saves_both(self):
        await self.two_scans_that_always_move()
        scan = self.runtime._reconcile_orphaned_children

        def worked(*args, **kwargs):
            found = scan(*args, **kwargs)
            return {**found, "processed": found["processed"] + 1}

        with self.walking(), patch.object(
            self.runtime, "_reconcile_orphaned_children", worked
        ):
            self.assertEqual((True, True), await self.moved())


class SweepBudgetTests(_Scan):
    """Codex R3-C02: 16 reads and 4 actions for a whole sweep, errors included.

    An action counts before its effects, so a storage error after it neither
    gives its place away nor hides that something may have changed. A child
    that ends in this sweep settles its own file from the same two numbers.
    """

    async def sweep(self):
        """One sweep: what its scan reported, and the files it read."""

        drain, found = self.runtime._drain_terminal_obligations, []

        async def reported(*args, **kwargs):
            found.append(await drain(*args, **kwargs))
            return found[-1]

        with self.disk() as seen, patch.object(
            self.runtime, "_drain_terminal_obligations", reported
        ):
            await self.sweeps(1)
        (result,) = found
        return result, seen["reads"]

    def failing(self, kind):
        """One storage step after the action's own effect fails."""

        children = self.runtime.children
        error = ExecutionStorageError("synthetic")
        if kind == "the retry write":
            return patch.object(
                children, "write_terminal_obligation", side_effect=error
            )
        if kind == "the removal":
            return patch.object(
                children, "remove_terminal_obligation", side_effect=error
            )
        audit, read, broken = self.runtime._audit_record_events, children.get, []

        def tried(*args, **kwargs):
            try:
                return audit(*args, **kwargs)
            finally:
                broken.append(True)

        def get(child_id):
            if broken:
                broken.clear()
                raise error
            return read(child_id)

        @contextmanager
        def reload_fails():
            with patch.object(
                self.runtime, "_audit_record_events", tried
            ), patch.object(children, "get", get):
                yield

        return reload_fails()

    async def test_a_storage_error_after_an_action_keeps_the_limits(self):
        due = await self.tails(6)
        for kind in ("the retry write", "the reload"):
            with self.subTest(kind), self.failing(kind):
                with self.refusing_only(due) as attempts:
                    reached = set()
                    for _ in range(2):
                        attempts.clear()
                        result, reads = await self.sweep()
                        self.assertEqual(ACTIONS, len(attempts))
                        self.assertEqual(ACTIONS, len(set(attempts)))
                        self.assertEqual(
                            (ACTIONS, True), (result["acted"], result["changed"])
                        )
                        self.assertLessEqual(reads, READS)
                        reached |= set(attempts)
                    self.assertEqual({item["child_id"] for item in due}, reached)
        with self.subTest("the removal"), self.failing("the removal"):
            for delivered in (4, 6):
                result, reads = await self.sweep()
                self.assertEqual(
                    delivered, [self.undelivered(i) for i in due].count(0)
                )
                self.assertIs(True, result["changed"])
                self.assertLessEqual(result["acted"], ACTIONS)
                self.assertLessEqual(reads, READS)
            self.assertEqual(
                {name_of(item) for item in due},
                {p.name for p in self.directory.glob("*.json")} - {CURSOR},
            )
            # Nothing is due any more; a removal that fails may have happened.
            result, _reads = await self.sweep()
            self.assertEqual((0, True), (result["acted"], result["changed"]))
        await self.sweep()
        self.assertEqual(
            set(), {p.name for p in self.directory.glob("*.json")} - {CURSOR}
        )

    async def test_a_spoiled_file_that_cannot_be_written_again(self):
        (declaration,) = await self.tails(1)
        self.spoil(declaration)
        with self.failing("the retry write"):
            result, _reads = await self.sweep()
        self.assertEqual((0, True), (result["acted"], result["changed"]))

    async def test_a_failed_release_is_reported_although_the_write_fails(self):
        await self.held()
        self.clock.advance(hours=25)
        with patch.object(
            self.runtime.locks,
            "release_conflict_hold",
            side_effect=DurableLockError("synthetic"),
        ), self.failing("the retry write"), self.assertRaises(DurableLockError):
            await self.sweep()
        self.assertEqual([(releases.unpromoted.KEY, True)], self.rows())

    async def test_the_first_failed_release_of_a_sweep_is_reported(self):
        for target in HOLD_TARGETS:
            await self.started(
                lambda: self.service.create_reload_plan(reload_target=target)
            )
        self.clock.advance(seconds=1900)
        await self.sweeps(2)
        self.clock.advance(hours=25)
        errors = [DurableLockError(f"synthetic {n}") for n in range(3)]
        with patch.object(
            self.runtime.locks, "release_conflict_hold", side_effect=errors
        ) as tried, self.assertRaises(DurableLockError) as reported:
            await self.sweep()
        self.assertEqual(3, tried.call_count)
        self.assertIs(errors[0], reported.exception)
        self.assertEqual(3, len(self.rows()))

    async def never_sent(self, targets):
        """Changes stopped just before the send, then plan and task are lost."""

        found, service = [], self.service
        for target in targets:
            plan = await self._grant(
                await service.create_addon_restart_plan(addon_slug=target)
                if target in ADDONS
                else await service.create_reload_plan(reload_target=target)
            )
            with patch.object(
                ChildExecutionRepository,
                "commit_dispatch_intent",
                side_effect=stranded._Crash(),
            ), self.assertRaises(stranded._Crash):
                await self.service.apply(plan["plan_id"], plan["plan_hash"])
            tasks = self.service.task_repository
            task_id = tasks.get_for_plan(plan["plan_id"]).task_id
            found += self.runtime.children.declarations_for_task(task_id)
            self.plan_path(plan["plan_id"]).unlink()
            tasks._path(task_id).unlink()
        self.assertLessEqual(
            {
                (f"{'addon' if target in ADDONS else 'reload'}:{target}", False)
                for target in targets
            },
            set(self.rows()),
        )
        self.clock.advance(seconds=230)
        return found

    def assert_ended(self, declarations):
        for item in declarations:
            self.assertEqual(
                "cancelled_pre_dispatch", self.child(item).normalized_outcome
            )

    async def test_children_that_end_now_share_the_actions(self):
        due = await self.tails(2)
        ended = await self.never_sent((*HOLD_TARGETS, TAIL_TARGET))
        everyone, reached = [*due, *ended], set()
        deliver, attempts = self.runtime._audit_record_events, []

        def tried(declaration, record):
            attempts.append(declaration["child_id"])
            return deliver(declaration, record)

        # The refused lock events of a release are no action of their own.
        with self.refusing_only(everyone), patch.object(
            self.runtime, "_audit_record_events", tried
        ):
            for _ in range(3):
                attempts.clear()
                result, reads = await self.sweep()
                self.assert_ended(ended)
                self.assertLessEqual(len(attempts), ACTIONS)
                self.assertEqual(len(attempts), len(set(attempts)))
                self.assertLessEqual(reads, READS)
                reached |= set(attempts)
        self.assertEqual({item["child_id"] for item in everyone}, reached)
        self.assertEqual([], self.rows())
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    async def test_children_that_end_now_share_the_reads(self):
        ended = await self.never_sent(HOLD_TARGETS[:2])
        self.unreadable_files(20)
        result, reads = await self.sweep()
        self.assert_ended(ended)
        self.assertEqual([], self.rows())
        self.assertEqual(READS, reads)
        self.assertEqual(2, result["acted"])

    async def test_a_file_that_was_settled_is_not_read_again(self):
        ended = await self.never_sent(HOLD_TARGETS[:2])
        with self.refusing_only(ended):
            result, reads = await self.sweep()
        self.assert_ended(ended)
        self.assertEqual((2, 2), (reads, result["acted"]))
        self.assertEqual(
            {name_of(item) for item in ended},
            {p.name for p in self.directory.glob("*.json")} - {CURSOR},
        )

    async def test_a_child_that_ends_after_the_limit_waits_with_its_file(self):
        ended = await self.never_sent(HOLD_TARGETS[:2])
        rows = self.rows()
        used = {"read": set(), "acted": ACTIONS, "changed": False, "error": None}
        self.runtime._reconcile_orphaned_children(
            declarations=self.runtime.children.all_declarations(),
            now=self.clock(),
            sweep_started=0.0,
            transition_limit=READS,
            monotonic=lambda: 0.0,
            progress=used,
        )
        self.assert_ended(ended)
        self.assertEqual((set(), ACTIONS), (used["read"], used["acted"]))
        self.assertEqual(rows, self.rows())
        self.assertEqual(
            {name_of(item) for item in ended},
            {p.name for p in self.directory.glob("*.json")} - {CURSOR},
        )
        result, _reads = await self.sweep()
        self.assertEqual(2, result["acted"])
        self.assertEqual([], self.rows())

    def lock_rows(self):
        return {
            (row.task_id, row.key, row.generation, row.conflict_hold)
            for row in self.runtime.locks.records()
        }

    @contextmanager
    def lock_changes(self):
        """Every change of the lock store in a sweep: the step, and its rows."""

        locks, seen = self.runtime.locks, []

        def recorded(name, change):
            def run(*args, **kwargs):
                before = self.lock_rows()
                try:
                    return change(*args, **kwargs)
                finally:
                    after = self.lock_rows()
                    if after != before:
                        self.assertLess(after, before)
                        seen.append((name, before - after))

            return patch.object(locks, name, run)

        with recorded("release", locks.release), recorded(
            "recover_expired", locks.recover_expired
        ), recorded("release_conflict_hold", locks.release_conflict_hold):
            yield seen

    async def test_a_full_sweep_also_releases_the_expired_locks(self):
        """Codex R3-C02: the limit of four covers the obligation files only.

        Six children end in one sweep. Four are finished with their file. The
        expired locks of the other two go in the separate, older step of the
        same sweep; their files wait for the next one.
        """

        ended = await self.never_sent((*HOLD_TARGETS, TAIL_TARGET, *ADDONS))
        held = self.lock_rows()
        self.assertEqual({i["child_id"] for i in ended}, {row[0] for row in held})
        deliver, attempts = self.runtime._audit_record_events, []

        def tried(declaration, record):
            attempts.append(declaration["child_id"])
            return deliver(declaration, record)

        with patch.object(
            self.runtime, "_audit_record_events", tried
        ), self.lock_changes() as changes:
            result, reads = await self.sweep()
            self.assert_ended(ended)
            self.assertEqual((ACTIONS, ACTIONS), (result["acted"], reads))
            self.assertEqual((ACTIONS, ACTIONS), (len(attempts), len(set(attempts))))
            waiting = [i for i in ended if i["child_id"] not in attempts]
            self.assertEqual(
                {name_of(item) for item in waiting},
                {p.name for p in self.directory.glob("*.json")} - {CURSOR},
            )
            self.assertEqual(
                [item in waiting for item in ended],
                [self.undelivered(item) > 0 for item in ended],
            )
            # One change for each finished file, then one for all that is left.
            self.assertEqual(
                ["release"] * ACTIONS + ["recover_expired"],
                [step for step, _rows in changes],
            )
            self.assertEqual(
                [{child_id} for child_id in attempts],
                [{row[0] for row in rows} for _step, rows in changes[:ACTIONS]],
            )
            self.assertEqual(
                {item["child_id"] for item in waiting},
                {row[0] for row in changes[-1][1]},
            )
            self.assertEqual(held, set().union(*(rows for _step, rows in changes)))
            self.assertEqual([], self.rows())
            changes.clear()
            attempts.clear()
            result, reads = await self.sweep()
            self.assertEqual((2, 2), (result["acted"], reads))
            self.assertEqual({i["child_id"] for i in waiting}, set(attempts))
            self.assertEqual([], changes)
        self.assertEqual([0] * len(ended), [self.undelivered(i) for i in ended])
        self.assertEqual(
            set(), {p.name for p in self.directory.glob("*.json")} - {CURSOR}
        )
        self.assertEqual({}, dict(self.runtime._readiness_faults))
        self.assertEqual(0, self.lifecycle.dispatch_count)

    async def test_a_read_that_fails_uses_its_place(self):
        self.unreadable_files(20)
        with patch.object(
            self.runtime.children,
            "terminal_obligation",
            side_effect=ExecutionStorageError("synthetic"),
        ) as reads:
            await self.sweep()
        self.assertEqual(READS, reads.call_count)


if __name__ == "__main__":
    unittest.main()
