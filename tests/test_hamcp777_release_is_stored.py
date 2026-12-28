"""HAMCP-777: a release is recorded only after its lock write is on the disk.

Codex round 1, F1B-01. The lock file can be replaced and the write still fail,
at the sync of its folder. The rows are then gone on the next read, but a
restart after a power loss can bring them back. So a row that is merely absent
is no proof: the release event, and the note that the release is finished, come
after one more lock write that succeeded while the rows were gone.

Every lasting failure here is synthetic, and the old lock file is put back by
hand: that is what a disk may show after the power was lost.
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp192_observing_fix as fan
from tests import test_hamcp797_release_audit as audit
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.f3 import locks as locks_module
from ha_mcp_engineering.f3.locks import (
    DurableLockError,
    DurableLockStore,
    LockStorageError,
)

KEY = unpromoted.KEY
FAILURES = ("before the replace", "after the replace", "at the folder sync")


@contextmanager
def writes_fail(store, how):
    """Every write of this lock store fails at one point; reads go on."""

    error = OSError(errno.EIO, "synthetic")
    if how == "at the folder sync":
        opened = os.open

        def refuse(path, *args, **options):
            if path == store.root:
                raise error
            return opened(path, *args, **options)

        with patch.object(locks_module.os, "open", refuse):
            yield
        return
    stage = {"before the replace": "before_state_replace",
             "after the replace": "after_state_replace"}[how]

    def hook(reached):
        if reached == stage:
            raise error

    with patch.object(store, "_fault_hook", hook):
        yield


class _Stored(audit._Releases):
    def lock_file(self):
        return self.runtime.locks.state_path

    async def failing_sweeps(self, how, count=3):
        with writes_fail(self.runtime.locks, how):
            for _ in range(count):
                self.clock.advance(minutes=20)
                try:
                    await self.runtime.recover_once("periodic")
                except DurableLockError:
                    pass

    async def later_start(self):
        self.restart()
        await self.runtime.recover_once("startup")
        for _ in range(3):
            self.clock.advance(hours=1)
            await self.runtime.recover_once("periodic")


class ReleaseTests(_Stored):
    async def failed_release(self, action, how):
        """The release was decided; its lock write never succeeded."""

        declaration = await self.held()
        before = self.lock_file().read_bytes()
        if action == audit.ADMIN:
            self.readback_verifies()
            with writes_fail(self.runtime.locks, how):
                answer = await self.release(self.runtime, declaration)
            self.assertEqual("hold_release_decided", answer["status"])
        else:
            self.clock.advance(hours=25)
        await self.failing_sweeps(how)
        self.assertEqual(
            before != self.lock_file().read_bytes(), how != FAILURES[0])
        return declaration, before

    async def test_no_event_before_a_write_succeeded(self):
        for action in (audit.TIMED, audit.ADMIN):
            for how in FAILURES:
                for file in ("as it is", "the old one"):
                    with self.subTest(action=action, how=how, file=file):
                        await self.asyncTearDown()
                        await self.asyncSetUp()
                        declaration, old = await self.failed_release(action, how)
                        runtime = self.runtime.children.runtime(
                            declaration["child_id"])
                        self.assertEqual([], self.reasons())
                        self.assertTrue(runtime["selective_hold_tokens"])
                        self.assertEqual(
                            action, runtime["hold_release_authority"]["reason_code"])
                        self.assertNotEqual(
                            "hold_release_finalized", runtime["reconciliation_result"])
                        if file == "the old one":
                            self.lock_file().write_bytes(old)
                        await self.later_start()
                        self.assert_finished(declaration, action)
                        self.assertEqual([action], self.reasons())

    async def test_the_same_process_finishes_once_the_disk_writes_again(self):
        for action in (audit.TIMED, audit.ADMIN):
            for how in FAILURES:
                with self.subTest(action=action, how=how):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    declaration, _old = await self.failed_release(action, how)
                    self.clock.advance(hours=1)
                    await self.sweeps(2)
                    self.assert_finished(declaration, action)
                    self.assertEqual([action], self.reasons())

    async def test_rows_seen_before_the_write_do_not_count_as_gone(self):
        """The write itself looks at the rows, not a read some time before it."""

        declaration = await self.held()
        self.clock.advance(hours=25)
        await self.stopped(("before", "lock"), self.timed)
        runtime = self.runtime
        with patch.object(runtime.locks, "records", return_value=()):
            self.assertFalse(runtime._conclude_hold_release(
                declaration, self.child(declaration)))
        self.assertEqual([], self.reasons())
        self.assertEqual([(KEY, True)], self.rows())


class PromotionTests(_Stored):
    """The tokens of a hold are stored after the hold itself is on the disk."""

    async def test_a_hold_that_the_disk_lost_is_made_again(self):
        for how in FAILURES:
            for file in ("as it is", "the old one"):
                with self.subTest(how=how, file=file):
                    await self.asyncTearDown()
                    await self.asyncSetUp()
                    _task, declaration = await self.unpromoted("stopped")
                    old = self.lock_file().read_bytes()
                    await self.failing_sweeps(how)
                    self.assertIn((KEY, how != FAILURES[0]), self.rows())
                    self.assertEqual([], self.tokens(declaration))
                    if file == "the old one":
                        self.lock_file().write_bytes(old)
                    await self.later_start()
                    self.assertEqual([(KEY, True)], self.rows())
                    self.assertEqual(
                        [KEY], [item["key"] for item in self.tokens(declaration)])
                    self.assertEqual([], self.reasons())
                    self.clock.advance(hours=25)
                    await self.sweeps(3)
                    self.assert_finished(declaration, audit.TIMED)

    async def test_a_start_that_cannot_write_leaves_the_tokens_to_a_later_pass(self):
        for how in FAILURES[1:]:
            with self.subTest(how=how):
                await self.asyncTearDown()
                await self.asyncSetUp()
                _task, declaration = await self.unpromoted("stopped")
                old = self.lock_file().read_bytes()
                await self.failing_sweeps(how, 1)
                self.assertEqual([(KEY, True)], self.rows())
                make = locks_module.DurableLockStore.__init__

                def refusing(store, *args, **options):
                    make(store, *args, **options)
                    store._fault_hook = self.refused

                with patch.object(DurableLockStore, "__init__", refusing):
                    self.restart()
                self.assertEqual([], self.tokens(declaration))
                self.lock_file().write_bytes(old)
                await self.later_start()
                self.assertEqual([(KEY, True)], self.rows())
                self.assertTrue(self.tokens(declaration))

    @staticmethod
    def refused(stage):
        if stage == "after_state_replace":
            raise OSError(errno.EIO, "synthetic")


class FanReleaseTests(fan.HoldReleaseExactlyOnceTests):
    async def test_the_release_time_follows_a_write_that_succeeded(self):
        for how in FAILURES:
            for file in ("as it is", "the old one"):
                with self.subTest(how=how, file=file):
                    writes = self.transport.writes
                    request = await self.held_task()
                    store = self.service.locks
                    old = store.state_path.read_bytes()
                    with writes_fail(store, how):
                        with self.assertRaises(LockStorageError):
                            await self.decide(request)
                        for _ in range(3):
                            self.clock.advance(30)
                            await self.service.recover_once()
                    release = self.service._load_release(request.task_id)
                    self.assertIsNone(release["released_at"])
                    self.assertFalse(release["audit_recorded"])
                    self.assertEqual([], [
                        item for item in self.release_entries()
                        if item["task_id"] == request.task_id])
                    if file == "the old one":
                        store.state_path.write_bytes(old)
                    self.service = self.build()
                    await self.assert_settled_once(
                        request, self.service, dispatches=writes + 1)


for _name in dir(fan.HoldReleaseExactlyOnceTests):
    if _name.startswith("test_"):
        setattr(FanReleaseTests, _name, None)


class ConfirmTests(unittest.TestCase):
    """The one write by itself."""

    def setUp(self):
        from tests import test_hamcp777_set_aside_locks as fixture

        self.fixture = fixture.Fixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        self.request, self.owner = fixture._request, fixture._owner

    def stages(self, act):
        seen = []
        with patch.object(self.store, "_fault_hook", seen.append):
            result = act()
        return result, seen

    def test_it_writes_what_is_there_and_nothing_else(self):
        self.fixture.acquire(self.owner("a"), self.request(KEY))
        before = self.store.state_path.read_bytes()
        rows = self.store.records()
        answer, seen = self.stages(lambda: self.store.confirm_written(
            lambda found: found == rows))
        self.assertIs(True, answer)
        self.assertIn("after_state_replace", seen)
        self.assertEqual(before, self.store.state_path.read_bytes())

    def test_other_rows_are_answered_without_a_write(self):
        self.fixture.acquire(self.owner("a"), self.request(KEY))
        answer, seen = self.stages(
            lambda: self.store.confirm_written(lambda found: not found))
        self.assertIs(False, answer)
        self.assertEqual(["before_state_read"], seen)

    def test_a_missing_file_proves_nothing_and_is_not_made(self):
        self.fixture.acquire(self.owner("a"), self.request(KEY))
        self.store.state_path.unlink()
        with self.assertRaises(LockStorageError):
            self.store.confirm_written(lambda found: not found)
        self.assertFalse(Path(self.store.state_path).exists())


if __name__ == "__main__":
    unittest.main()
