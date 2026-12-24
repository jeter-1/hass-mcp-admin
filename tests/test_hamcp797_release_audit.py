"""HAMCP-789/797 (R220-03): every hold release is audited with its own reason.

A hold ends through an administrator's verified release or, for the five rule 1
operations, 24 hours after the send. The process can stop, or the audit can
refuse, at any point in between. A later start must record the release that
really happened, once per crash at most twice, and must never record a timed
release because one was only scheduled.
"""

from __future__ import annotations

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import GovernanceError
from ha_mcp_engineering.f3.locks import DurableLockError

ADMIN = "verified_resolution"
TIMED = "unconfirmed_24h_release"
EVENT = "f3_conflict_hold_release_recorded"


class _Releases(unpromoted._Unpromoted):
    release = holds._Holds.release

    async def held(self):
        """A reload in manual review with its real hold, before 24 hours."""

        _plan, _task, declaration = await self.started(self.reload)
        self.clock.advance(seconds=1900)
        await self.sweeps(2)
        self.assertEqual([(unpromoted.KEY, True)], self.rows())
        return declaration

    def readback_verifies(self):
        """The administrator's own read finds the reload took effect."""

        async def verified(_target):
            return {
                "status": "verified",
                "mismatch_fields": [],
                "evidence": {"reload_effect_observed": True},
            }

        self.lifecycle.verify_reload = verified

    def recorded(self):
        path = Path(self.service.audit.path)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [
            (item["evidence_references"]["reason_code"], item["audit_event_id"])
            for item in map(json.loads, lines)
            if item.get("event") == EVENT
        ]

    def reasons(self):
        return [reason for reason, _identity in self.recorded()]

    def refusing(self):
        return patch.object(
            self.service.audit, "write_batch", lambda entries, **_kwargs: 0
        )

    async def restart_with_a_refusing_audit(self):
        with self.refusing():
            self.restart()
            await self.runtime.recover_once("startup")
            await self.sweeps(2)
        return self.reasons()

    def stop_at(self, point):
        """Stop the process before or after one durable step of a release."""

        children, locks = self.runtime.children, self.runtime.locks
        write, drop = children.update_runtime, locks.release_conflict_hold

        def update(child_id, *, changes, **options):
            authority = changes.get("hold_release_authority", self)
            step = (
                None if authority is self
                else "clear" if authority is None else "authority"
            )
            if step and point == ("before", step):
                raise stranded._Crash()
            result = write(child_id, changes=changes, **options)
            if step and point == ("after", step):
                raise stranded._Crash()
            return result

        def released(**kwargs):
            if point == ("before", "lock"):
                raise stranded._Crash()
            result = drop(**kwargs)
            if point == ("after", "lock"):
                raise stranded._Crash()
            return result

        return (
            patch.object(children, "update_runtime", update),
            patch.object(locks, "release_conflict_hold", released),
        )

    async def stopped(self, point, action):
        first, second = self.stop_at(point)
        with first, second, self.assertRaises(stranded._Crash):
            await action()

    async def timed(self):
        await self.sweeps(1)

    def assert_finished(self, declaration, reason):
        self.assertEqual([], self.rows())
        self.assertEqual([], self.tokens(declaration))
        self.assertEqual({reason}, set(self.reasons()))
        self.assertEqual(1, len({identity for _r, identity in self.recorded()}))
        self.assertEqual("manual_review_required", self.child(declaration).normalized_outcome)


POINTS = [
    (when, step) for step in ("authority", "lock", "clear") for when in ("before", "after")
]


class ReleaseAuditTests(_Releases):
    async def admin_case(self, point):
        declaration = await self.held()
        self.readback_verifies()
        await self.stopped(point, lambda: self.release(self.runtime, declaration))
        before = self.reasons()
        self.assertEqual(before, await self.restart_with_a_refusing_audit())
        await self.sweeps(3)
        if point == ("before", "authority"):
            self.assertEqual([], self.reasons())
            self.assertEqual([(unpromoted.KEY, True)], self.rows())
            return
        self.assert_finished(declaration, ADMIN)
        # The 24 hours pass later: the lock is gone, no timed release happened.
        self.clock.advance(hours=25)
        await self.sweeps(3)
        self.assertEqual({ADMIN}, set(self.reasons()))

    async def timed_case(self, point):
        declaration = await self.held()
        self.clock.advance(hours=25)
        await self.stopped(point, self.timed)
        before = self.reasons()
        after = await self.restart_with_a_refusing_audit()
        self.assertEqual(before, after)
        await self.sweeps(3)
        self.assert_finished(declaration, TIMED)

    async def test_an_audit_that_refuses_in_the_same_process(self):
        for action, reason in (("admin", ADMIN), ("timed", TIMED)):
            with self.subTest(action):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.held()
                with self.refusing():
                    if action == "admin":
                        self.readback_verifies()
                        await self.release(self.runtime, declaration)
                    else:
                        self.clock.advance(hours=25)
                        await self.sweeps(3)
                self.assertEqual([], self.rows())
                self.assertEqual([], self.reasons())
                await self.sweeps(2)
                self.assert_finished(declaration, reason)

    async def test_health_while_a_release_waits_for_its_audit(self):
        """The key is free and usable; health names the child and never fails."""

        declaration = await self.held()
        self.clock.advance(hours=25)
        with self.refusing():
            await self.sweeps(3)
            self.assertEqual([], self.rows())
            self.assertTrue(self.tokens(declaration))
            for restarted in (False, True):
                with self.subTest(restarted=restarted):
                    if restarted:
                        self.restart()
                        await self.runtime.recover_once("startup")
                    self.assertEqual(
                        [declaration["child_id"]],
                        [
                            item["child_id"]
                            for item in self.runtime._reconciliation_items()
                        ],
                    )
                    self.runtime.health()
                    await self.runtime.async_health()
                    self.assertEqual({}, dict(self.runtime._readiness_faults))
            again = await self.reload_again()
            self.assertEqual("succeeded_verified", again["task_state"])
        # The refused audit has backed off by now; an hour is its longest wait.
        self.clock.advance(hours=1)
        await self.sweeps(2)
        self.assert_finished(declaration, TIMED)

    async def test_a_schedule_is_not_a_release(self):
        await self.held()
        self.restart()
        await self.runtime.recover_once("startup")
        await self.sweeps(3)
        self.assertEqual([], self.reasons())
        self.assertEqual([(unpromoted.KEY, True)], self.rows())

    async def test_an_admin_reading_while_the_timed_release_happens(self):
        declaration = await self.held()
        self.readback_verifies()
        self.clock.advance(hours=25)
        read, runtime = self.runtime._read_only_reconciliation, self.runtime

        async def overtaken(**kwargs):
            summary = await read(**kwargs)
            await runtime.recover_once("periodic")
            return summary

        with patch.object(runtime, "_read_only_reconciliation", overtaken):
            with self.assertRaises(GovernanceError):
                await self.release(runtime, declaration)
        self.assert_finished(declaration, TIMED)

    async def test_an_admin_never_replaces_a_timed_release_already_decided(self):
        declaration = await self.held()
        self.readback_verifies()
        self.clock.advance(hours=25)
        read, runtime = self.runtime._read_only_reconciliation, self.runtime

        async def overtaken(**kwargs):
            summary = await read(**kwargs)
            with patch.object(
                runtime.locks,
                "release_conflict_hold",
                side_effect=DurableLockError("synthetic"),
            ):
                with self.assertRaises(DurableLockError):
                    await runtime.recover_once("periodic")
            return summary

        with patch.object(runtime, "_read_only_reconciliation", overtaken):
            with self.assertRaises(GovernanceError):
                await self.release(runtime, declaration)
        await self.sweeps(2)
        self.assert_finished(declaration, TIMED)

    async def test_a_second_admin_release_while_the_audit_is_owed(self):
        declaration = await self.held()
        self.readback_verifies()
        with self.refusing():
            await self.release(self.runtime, declaration)
            with self.assertRaises(GovernanceError):
                await self.release(self.runtime, declaration)
        await self.sweeps(2)
        self.assert_finished(declaration, ADMIN)


def _add(kind, point):
    async def test(self):
        await getattr(self, f"{kind}_case")(point)

    setattr(ReleaseAuditTests, f"test_{kind}_stopped_{'_'.join(point)}", test)


for _kind in ("admin", "timed"):
    for _point in POINTS:
        _add(_kind, _point)


if __name__ == "__main__":
    unittest.main()
