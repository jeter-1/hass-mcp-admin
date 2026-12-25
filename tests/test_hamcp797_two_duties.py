"""HAMCP-789/797 (R220-08): the audit and the lock each keep their own time.

A finished child can owe two things: its last audit events, and the end of its
lock 24 hours after the send. Each has its own retry time and its own backoff.
An audit that refuses must never move the end of the lock, and a lock that
waits a day must never hold back the audit.
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import patch

from tests import test_hamcp797_obligation_scan as scan
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.f3.locks import DurableLockError

HELD = [(unpromoted.KEY, True)]
LONGEST_WAIT = timedelta(hours=1)


class TwoDutiesTests(scan._Scan):
    async def settled(self):
        """A sent reload, just past its evidence deadline, not yet settled."""

        _plan, _task, declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        return declaration

    def file(self, declaration):
        return self.directory / scan.name_of(declaration)

    def until(self, declaration, **after):
        """Move the clock to the send plus 24 hours plus ``after``."""

        sent = datetime.fromisoformat(
            self.child(declaration).dispatch_intent["committed_at"]
        )
        wait = sent + timedelta(hours=24, **after) - self.service.now()
        self.assertGreater(wait, timedelta(0))
        self.clock.advance(seconds=wait.total_seconds())

    async def once(self):
        """One sweep at the present time."""

        await self.runtime.recover_once("periodic")

    async def hourly(self, hours):
        for _ in range(hours):
            self.clock.advance(hours=1)
            await self.once()

    def assert_done(self, declaration, reason=releases.TIMED):
        self.assert_finished(declaration, reason)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertFalse(self.file(declaration).exists())

    @contextmanager
    def no_audit(self):
        audit, self.service.audit = self.service.audit, None
        try:
            yield
        finally:
            self.service.audit = audit

    async def test_an_early_refusal_does_not_wait_for_the_lock(self):
        declaration = await self.settled()
        with self.refusing_only([declaration]) as attempts:
            await self.sweeps(4)
            self.assertEqual(HELD, self.rows())
            self.assertGreater(self.undelivered(declaration), 0)
            self.assertTrue(attempts)
        self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        await self.once()
        self.assertEqual(0, self.undelivered(declaration))
        # The lock is still owed, so its file stays.
        self.assertEqual(HELD, self.rows())
        self.assertTrue(self.file(declaration).exists())
        self.until(declaration, seconds=-1)
        await self.once()
        self.assertEqual(HELD, self.rows())
        self.clock.advance(seconds=2)
        await self.once()
        self.assertEqual([], self.rows())
        await self.sweeps(2)
        self.assert_done(declaration)

    async def test_a_refusal_across_the_24_hours_does_not_move_the_release(self):
        declaration = await self.settled()
        with self.refusing_only([declaration]) as attempts:
            await self.sweeps(4)
            await self.hourly(22)
            self.until(declaration, seconds=-1)
            await self.once()
            self.assertEqual(HELD, self.rows())
            # The audit was refused one second ago and now waits up to an hour.
            self.clock.advance(seconds=2)
            tried = len(attempts)
            await self.once()
            self.assertEqual([], self.rows())
            self.assertLessEqual(len(attempts), tried + 1)
            self.assertEqual([], self.reasons())
            await self.hourly(3)
            self.assertTrue(self.file(declaration).exists())
            self.assertGreater(len(attempts), tried)
        await self.hourly(2)
        self.assert_done(declaration)

    async def test_a_refused_audit_backs_off(self):
        declaration = await self.settled()
        with self.refusing_only([declaration]) as attempts:
            await self.sweeps(4)
            attempts.clear()
            await self.sweeps(40)
            self.assertIn(len(attempts), range(1, 20))

    async def test_an_admin_release_ends_the_lock_duty(self):
        declaration = await self.settled()
        await self.sweeps(3)
        self.assertTrue(self.file(declaration).exists())
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())
        # Hours before the lock's own time, its duty is already done.
        self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        await self.sweeps(2)
        self.assert_done(declaration, releases.ADMIN)
        await self.hourly(25)
        self.assert_done(declaration, releases.ADMIN)

    async def test_an_admin_release_while_the_audit_backs_off(self):
        declaration = await self.settled()
        with self.refusing_only([declaration]):
            await self.sweeps(4)
            await self.hourly(3)
            self.readback_verifies()
            await self.release(self.runtime, declaration)
            self.assertEqual([], self.rows())
            await self.hourly(24)
            self.assertEqual([], self.reasons())
            self.assertTrue(self.file(declaration).exists())
        await self.hourly(2)
        self.assert_done(declaration, releases.ADMIN)

    async def timed_release_backs_off(self, spoil):
        """The lock cannot be proven ours when the 24 hours end."""

        declaration = await self.settled()
        await self.sweeps(3)
        self.until(declaration, seconds=-1)
        await self.once()
        path = self.runtime.locks.state_path
        good = path.read_bytes()
        path.write_bytes(spoil(good))
        self.clock.advance(seconds=2)
        # Today a sweep fails as a whole when the lock store is unreadable.
        with suppress(DurableLockError):
            await self.once()
        self.assertIsNone(
            self.runtime.children.runtime(declaration["child_id"])[
                "hold_release_authority"
            ]
        )
        path.write_bytes(good)
        self.assertEqual(HELD, self.rows())
        self.assertTrue(self.file(declaration).exists())
        # The timer waits for its next try; the administrator need not.
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())
        await self.hourly(3)
        self.assert_done(declaration, releases.ADMIN)

    async def test_an_admin_release_after_an_unreadable_lock_store(self):
        await self.timed_release_backs_off(lambda _good: b"not json")

    async def test_an_admin_release_after_a_lock_of_another_generation(self):
        def other(good):
            state = json.loads(good)
            for row in state["records"]:
                row["generation"] += 1
            state["next_generation"] += 1
            return json.dumps(state).encode()

        await self.timed_release_backs_off(other)

    def one_file(self, declaration):
        """This child's duties alone, now; what its file says afterwards."""

        children = self.runtime.children
        self.runtime._settle_terminal_obligation(
            children.terminal_obligation_name(declaration["child_id"]),
            now=self.service.now(),
        )
        path = self.file(declaration)
        return json.loads(path.read_text("utf-8"))["lock"] if path.exists() else None

    async def test_a_lock_step_that_fails_or_does_nothing_backs_off(self):
        declaration = await self.settled()
        await self.sweeps(3)
        self.until(declaration, seconds=1)
        for number, effect in enumerate((DurableLockError("synthetic"), None), 1):
            with self.subTest(effect), patch.object(
                self.runtime, "_run_terminal_lock_step", side_effect=effect
            ) as step:
                entry = self.one_file(declaration)
                self.assertEqual(number, entry["attempts"])
                self.assertGreater(
                    datetime.fromisoformat(entry["next_eligible_at"]),
                    self.service.now(),
                )
                self.assertEqual(entry, self.one_file(declaration))
                step.assert_called_once()
            self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        self.assertEqual(HELD, self.rows())
        await self.sweeps(2)
        self.assert_done(declaration)

    async def test_a_lock_error_is_counted_and_only_a_release_reports_it(self):
        declaration = await self.settled()
        error = DurableLockError("synthetic")

        def refused():
            before = self.runtime._sweep_failures
            with patch.object(
                self.runtime, "_run_terminal_lock_step", side_effect=error
            ) as step:
                result = self.runtime._settle_terminal_obligation(
                    scan.name_of(declaration), now=self.service.now()
                )
            step.assert_called_once()
            return result["error"], self.runtime._sweep_failures - before

        with patch.object(
            self.runtime.locks, "promote_to_conflict_hold", side_effect=error
        ):
            await self.sweeps(2)
        self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        self.assertNotIn(HELD[0], self.rows())
        self.assertEqual((None, 1), refused())
        self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        await self.sweeps(1)
        self.assertEqual(HELD, self.rows())
        self.until(declaration, seconds=1)
        self.assertEqual((error, 1), refused())

    async def test_a_retry_time_only_moves_a_duty_back_and_an_hour_at_most(self):
        now = self.service.now()
        due = now + timedelta(minutes=30)
        for attempts, minutes, expected in (
            (0, 45, 30), (1, 10, 30), (1, 45, 45), (1, 60, 60), (1, 61, 30)
        ):
            with self.subTest(attempts=attempts, minutes=minutes):
                retry = (now + timedelta(minutes=minutes)).isoformat()
                self.assertEqual(
                    now + timedelta(minutes=expected),
                    self.runtime._duty_time(
                        {"attempts": attempts, "next_eligible_at": retry}, due, now=now
                    ),
                )
        self.assertEqual(due, self.runtime._duty_time(None, due, now=now))

    async def test_a_hold_made_at_last_starts_the_count_again(self):
        declaration = await self.settled()
        with patch.object(
            self.runtime.locks,
            "promote_to_conflict_hold",
            side_effect=DurableLockError("synthetic"),
        ):
            await self.sweeps(2)
            self.assertNotIn(HELD[0], self.rows())
            self.assertLess(0, self.one_file(declaration)["attempts"])
        self.clock.advance(seconds=LONGEST_WAIT.total_seconds())
        entry = self.one_file(declaration)
        self.assertEqual(HELD, self.rows())
        self.assertEqual(0, entry["attempts"])
        sent = self.child(declaration).dispatch_intent["committed_at"]
        self.assertEqual(
            datetime.fromisoformat(sent) + timedelta(hours=24),
            datetime.fromisoformat(entry["next_eligible_at"]),
        )

    async def test_steps_that_follow_each_other_run_in_one_go(self):
        with self.no_audit():
            declaration = await self.settled()
            await self.sweeps(3)
            self.until(declaration, seconds=1)
            self.assertIsNone(self.one_file(declaration))
            self.assertEqual([], self.rows())
            self.assertEqual([], self.tokens(declaration))

    async def test_no_audit_log_skips_only_the_audit(self):
        with self.no_audit():
            declaration = await self.settled()
            await self.sweeps(3)
            self.assertEqual(HELD, self.rows())
            self.assertTrue(self.file(declaration).exists())
            self.until(declaration, seconds=-1)
            await self.once()
            self.assertEqual(HELD, self.rows())
            self.clock.advance(seconds=2)
            await self.once()
            await self.sweeps(2)
            self.assertEqual([], self.rows())
            self.assertEqual([], self.tokens(declaration))
            stored = self.runtime.children.runtime(declaration["child_id"])
            self.assertIsNone(stored["hold_release_authority"])
            self.assertFalse(self.file(declaration).exists())

    async def reopened(self, *, lose_the_file):
        """A restart at every stage; the file may be gone each time."""

        async def restart():
            if lose_the_file:
                self.file(declaration).unlink(missing_ok=True)
            self.restart()
            await self.runtime.recover_once("startup")

        declaration = await self.settled()
        with self.refusing_only([declaration]):
            await self.sweeps(4)
            await restart()
            await self.sweeps(1)
            self.assertEqual(HELD, self.rows())
            self.assertTrue(self.file(declaration).exists())
        await self.hourly(2)
        self.assertEqual(0, self.undelivered(declaration))
        await restart()
        self.until(declaration, seconds=-1)
        await self.once()
        self.assertEqual(HELD, self.rows())
        self.clock.advance(seconds=2)
        with self.refusing_only([declaration]):
            await self.once()
            self.assertEqual([], self.rows())
            await restart()
            await self.sweeps(1)
            self.assertEqual([], self.reasons())
        await restart()
        await self.hourly(2)
        self.assert_done(declaration)

    async def test_a_restart_between_all_stages(self):
        await self.reopened(lose_the_file=False)

    async def test_a_restart_with_the_file_lost_each_time(self):
        await self.reopened(lose_the_file=True)


if __name__ == "__main__":
    unittest.main()
