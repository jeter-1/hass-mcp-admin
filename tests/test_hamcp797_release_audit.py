"""HAMCP-789/797 (R220-03): every hold release is audited with its own reason.

A hold ends through an administrator's verified release or, for the five rule 1
operations, 24 hours after the send. The process can stop, or the audit can
refuse, at any point in between. A later start must record the release that
really happened, once per crash at most twice, and must never record a timed
release because one was only scheduled.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3.locks import DurableLockError
from ha_mcp_engineering.f3.persistence import ExecutionClaimLost
from ha_mcp_engineering.f3_runtime.runtime import (
    TERMINAL_PARENT_CLEANUP_PENDING,
    F3RuntimeIntegration,
)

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


class ReleaseStepTests(_Releases):
    """Each guard of a release by itself, where no other one stands behind it."""

    def facts(self, declaration):
        return self.runtime.children.runtime(declaration["child_id"])

    async def due(self):
        declaration = await self.held()
        self.clock.advance(hours=25)
        return declaration

    async def decided(self):
        """The timed release is decided and its lock is still there."""

        declaration = await self.due()
        await self.stopped(("before", "lock"), self.timed)
        authority = self.facts(declaration)["hold_release_authority"]
        self.assertIsNotNone(authority)
        self.assertEqual([(unpromoted.KEY, True)], self.rows())
        return declaration, authority

    def release_timed(self, declaration, facts):
        self.runtime._release_timed_hold(
            declaration, self.child(declaration), facts
        )

    async def test_a_lock_without_its_owner_decides_no_release(self):
        declaration = await self.due()
        facts = self.facts(declaration)
        with patch.object(self.runtime.locks, "records", return_value=()):
            with self.assertRaises(GovernanceError):
                self.release_timed(declaration, facts)
        self.assertEqual(facts, self.facts(declaration))

    async def test_a_record_that_has_changed_decides_no_release(self):
        declaration = await self.due()
        facts = self.facts(declaration)
        changed = self.runtime.children.update_runtime(
            declaration["child_id"], changes={"reconciliation_result": "hold_retained"}
        )
        with self.assertRaises(ExecutionClaimLost):
            self.release_timed(declaration, facts)
        self.assertEqual(changed, self.facts(declaration))
        self.assertEqual([(unpromoted.KEY, True)], self.rows())

    async def test_the_timed_release_is_owed_only_for_an_unresolved_hold(self):
        declaration = await self.due()
        child, facts = self.child(declaration), self.facts(declaration)
        held = self.runtime.locks.records()

        def step(record=child, rows=held, **changes):
            return self.runtime._terminal_duties(
                declaration, record, {**facts, **changes}, rows,
                now=self.service.now(),
            ).lock_step

        self.assertEqual("timed_release", step())
        self.assertIsNone(step(rows=(), selective_hold_tokens=[]))
        verified = replace(child, normalized_outcome="succeeded_verified")
        self.assertNotEqual("timed_release", step(verified))
        self.assertNotEqual(
            "timed_release",
            step(reconciliation_result=TERMINAL_PARENT_CLEANUP_PENDING),
        )

    async def test_a_release_is_not_concluded_while_its_lock_is_held(self):
        declaration, authority = await self.decided()
        self.assertFalse(
            self.runtime._conclude_hold_release(declaration, self.child(declaration))
        )
        self.assertEqual([], self.reasons())
        self.assertEqual(authority, self.facts(declaration)["hold_release_authority"])

    async def test_only_the_named_lock_generation_is_released(self):
        declaration, authority = await self.decided()
        rows = self.runtime.locks.records()
        named = F3RuntimeIntegration._authorized_rows
        self.assertEqual(authority["tokens"], named(authority, rows))
        later = [replace(item, generation=item.generation + 1) for item in rows]
        self.assertEqual([], named(authority, later))

    async def test_a_release_with_a_lock_missing_releases_none(self):
        declaration, authority = await self.decided()
        gone = {**authority["tokens"][0], "key": "home_assistant:gone"}
        with patch.object(
            self.runtime.locks, "release_conflict_hold"
        ) as release, self.assertRaises(GovernanceError) as caught:
            self.runtime._release_decided_hold(
                declaration,
                self.child(declaration),
                {**authority, "tokens": [*authority["tokens"], gone]},
            )
        release.assert_not_called()
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_STORAGE_ERROR, caught.exception.code
        )

    async def test_a_decided_release_refuses_every_admin_action_unread(self):
        declaration, _authority = await self.decided()
        facts = self.facts(declaration)
        for action in ("retain_hold", "release_hold_after_verified_resolution"):
            with self.subTest(action), patch.object(
                self.runtime, "_read_only_reconciliation"
            ) as read, self.assertRaises(GovernanceError) as caught:
                await self.runtime.reconcile_child(
                    child_id=declaration["child_id"],
                    action=action,
                    record_generation=facts["record_generation"],
                    prepared_hash=declaration["prepared_operation_hash"],
                    hold_generation_binding=",".join(
                        f"{item['key']}:{item['generation']}"
                        for item in facts["selective_hold_tokens"]
                    ),
                    authorized_principal=holds.PRINCIPAL,
                )
            read.assert_not_called()
            self.assertEqual(
                ErrorCode.EXECUTION_TASK_INVALID_STATE, caught.exception.code
            )
            self.assertEqual(facts, self.facts(declaration))

    async def test_an_unproven_owner_is_a_storage_error(self):
        declaration = await self.held()
        self.readback_verifies()
        error = GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        with patch.object(
            self.runtime, "_hold_owner", side_effect=error
        ), self.assertRaises(GovernanceError) as caught:
            await self.release(self.runtime, declaration)
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_STORAGE_ERROR, caught.exception.code
        )
        self.assertIsNone(self.facts(declaration)["hold_release_authority"])

    async def test_the_store_compares_the_hold_and_the_authority(self):
        declaration, _authority = await self.decided()
        children, child_id = self.runtime.children, declaration["child_id"]
        facts = self.facts(declaration)

        def write(**changes):
            children.update_runtime(
                child_id,
                changes={"reconciliation_result": "hold_retained"},
                expected={**facts, **changes},
            )

        with self.assertRaises(ExecutionClaimLost):
            write()
        children.update_runtime(child_id, changes={"hold_release_authority": None})
        facts = self.facts(declaration)
        with self.assertRaises(ExecutionClaimLost):
            write(selective_hold_tokens=[])
        self.assertEqual(facts, self.facts(declaration))
        write()
        self.assertNotEqual(facts, self.facts(declaration))


def _add(kind, point):
    async def test(self):
        await getattr(self, f"{kind}_case")(point)

    setattr(ReleaseAuditTests, f"test_{kind}_stopped_{'_'.join(point)}", test)


for _kind in ("admin", "timed"):
    for _point in POINTS:
        _add(_kind, _point)


if __name__ == "__main__":
    unittest.main()
