"""HAMCP-797 (Q1, E5): a start with a finished child whose lock facts disagree.

Recovery leaves such a child alone while the server runs, so the next start must
not fail on it either. That holds only when every declared key is still blocked
by a row of this child: then nothing can use the target and nothing is changed.
Any weaker state still refuses the start. A release that was decided and half
done is not such a child; it completes.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import json
import shutil
import unittest
from unittest.mock import patch

from tests import test_hamcp797_downgrade_inventory as downgrade
from tests import test_hamcp797_missing_plan_undo as undo
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.f3_runtime.runtime import (
    TERMINAL_PARENT_CLEANUP_PENDING,
)

COUNT = "undetermined_lock_count"
OTHER = "f" * 64


class _Facts:
    """Edit and compare the two stored sides of a hold."""

    def edit_rows(self, change):
        path = self.runtime.locks.state_path
        state = json.loads(path.read_text(encoding="utf-8"))
        state["records"] = [
            row for row in state["records"] if change(row) is not False
        ]
        state["records"].sort(key=lambda row: (row["key"].encode(), row["generation"]))
        state["next_generation"] = 1 + max(
            [state["next_generation"], *(r["generation"] for r in state["records"])]
        )
        path.write_text(json.dumps(state), encoding="utf-8")

    def newer(self, row):
        """The row was written again; the stored tokens still name the old one."""

        row["generation"] += 1

    def stored(self, declaration):
        """Everything a start could change about this child's locks."""

        state = self.runtime.children.runtime(declaration["child_id"])
        return (
            self.runtime.locks.state_path.read_bytes(),
            {
                name: state[name]
                for name in (
                    "selective_hold_tokens",
                    "selective_hold_promoted_at",
                    "selective_hold_reason",
                    "hold_release_authority",
                    "last_readback_summary",
                )
            },
        )

    def assert_unchanged(self, before, declaration):
        self.assertEqual(before, self.stored(declaration))


class StartMismatchTests(_Facts, releases._Releases):
    async def assert_starts(self, declaration):
        before, sends = self.stored(declaration), self.lifecycle.dispatch_count
        self.restart()
        self.assert_unchanged(before, declaration)
        await self.runtime.recover_once("startup")
        await self.sweeps(unpromoted.PASSES)
        self.assert_unchanged(before, declaration)
        self.assertEqual(sends, self.lifecycle.dispatch_count)

    async def assert_refuses(self, declaration):
        """The start stops with the storage error and writes no lock fact."""

        before = self.stored(declaration)
        with self.assertRaises(GovernanceError) as refused:
            self.restart()
            await self.runtime.recover_once("startup")
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code
        )
        self.assert_unchanged(before, declaration)

    async def test_tokens_of_another_generation(self):
        declaration = await self.held()
        self.edit_rows(self.newer)
        await self.assert_starts(declaration)
        again = await self.reload_again()
        self.assertEqual("failed_pre_dispatch", again["task_state"])

    async def test_stored_tokens_changed_and_the_row_did_not(self):
        declaration = await self.held()
        (token,) = self.tokens(declaration)
        self.runtime.children.update_runtime(
            declaration["child_id"],
            changes={
                "selective_hold_tokens": [
                    {**token, "generation": token["generation"] + 1}
                ]
            },
        )
        await self.assert_starts(declaration)

    async def test_one_hold_row_too_many(self):
        declaration = await self.held()
        extra = []
        self.edit_rows(lambda row: extra.append(dict(row)))
        path = self.runtime.locks.state_path
        state = json.loads(path.read_text(encoding="utf-8"))
        state["records"].append(
            {
                **extra[0],
                "key": "reload:script",
                "generation": state["next_generation"],
            }
        )
        state["next_generation"] += 1
        path.write_text(json.dumps(state), encoding="utf-8")
        await self.assert_starts(declaration)
        # The stored tokens still match their own row, so only the comparison
        # with every row of this child shows it to an administrator.
        self.assertEqual(1, self.runtime.health()[COUNT])
        # The same while a cleanup of the finished task is still marked.
        children, child_id = self.runtime.children, declaration["child_id"]
        marked = {
            **children.runtime(child_id),
            "reconciliation_result": TERMINAL_PARENT_CLEANUP_PENDING,
        }
        with patch.object(children, "runtime", lambda _child_id: marked):
            self.assertEqual(1, self.runtime._unsettled_counts()[COUNT])
        self.assertEqual(1, (await self.runtime.async_health())[COUNT])
        self.readback_verifies()
        before = self.stored(declaration)
        with self.assertRaises(GovernanceError) as refused:
            await self.release_with(
                declaration,
                [(i["key"], i["generation"]) for i in self.tokens(declaration)],
            )
        self.assertEqual(
            ErrorCode.EXECUTION_TASK_INVALID_STATE, refused.exception.code
        )
        self.assert_unchanged(before, declaration)

    async def test_health_lists_it_and_the_admin_release_refuses(self):
        declaration = await self.held()
        self.edit_rows(self.newer)
        self.restart()
        await self.runtime.recover_once("startup")
        self.readback_verifies()
        before = self.stored(declaration)
        rows = self.runtime.locks.records()
        tokens = self.tokens(declaration)
        for name, binding in (
            ("stored tokens", [(i["key"], i["generation"]) for i in tokens]),
            ("rows", [(i.key, i.generation) for i in rows]),
        ):
            with self.subTest(name), self.assertRaises(GovernanceError):
                await self.release_with(declaration, binding)
            self.assertEqual(before[0], self.stored(declaration)[0])
            self.assertIsNone(self.stored(declaration)[1]["hold_release_authority"])
            self.assertEqual(tokens, self.tokens(declaration))
        self.assertEqual([], self.reasons())
        self.assertEqual(1, self.runtime.health()[COUNT])
        self.assertEqual(1, (await self.runtime.async_health())[COUNT])

    async def release_with(self, declaration, binding):
        state = self.runtime.children.runtime(declaration["child_id"])
        return await self.runtime.reconcile_child(
            child_id=declaration["child_id"],
            action="release_hold_after_verified_resolution",
            record_generation=state["record_generation"],
            prepared_hash=declaration["prepared_operation_hash"],
            hold_generation_binding=",".join(f"{k}:{g}" for k, g in binding),
            authorized_principal=holds.PRINCIPAL,
        )

    async def test_a_matching_hold_is_not_listed(self):
        """Control: an ordinary hold starts, counts zero and can be released."""

        declaration = await self.held()
        await self.assert_starts(declaration)
        self.assertEqual(0, self.runtime.health().get(COUNT, 0))
        self.readback_verifies()
        await self.release(self.runtime, declaration)
        self.assertEqual([], self.rows())

    async def test_a_row_that_does_not_match_the_record(self):
        for field, value in (
            ("owner_id", "runtime-" + "0" * 32),
            ("plan_id", "0" * 32),
            ("attempt_id", "attempt-9-" + "0" * 24),
            ("operation_id", "another_operation"),
        ):
            with self.subTest(field):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.held()

                def foreign(row):
                    self.newer(row)
                    row[field] = value

                self.edit_rows(foreign)
                await self.assert_refuses(declaration)

    async def test_a_child_that_is_not_finished(self):
        _plan, _task, declaration = await self.started(self.reload)
        (row,) = [
            item for item in self.runtime.locks.records()
            if item.key == unpromoted.KEY
        ]
        self.runtime.children.update_runtime(
            declaration["child_id"],
            changes={
                "selective_hold_tokens": [
                    {"key": row.key, "generation": row.generation, "mode": row.mode}
                ]
            },
        )

        def held(item):
            if item["key"] != unpromoted.KEY:
                return False
            item["conflict_hold"] = True
            self.newer(item)

        self.edit_rows(held)
        self.assertFalse(self.child(declaration).terminal)
        await self.assert_refuses(declaration)

    async def test_a_child_that_finished_another_way(self):
        """Verified success, and a refusal that never had an intent."""

        for outcome in ("succeeded_verified", "failed_pre_dispatch"):
            with self.subTest(outcome):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.held()
                rows = []
                self.edit_rows(lambda row: rows.append(dict(row)))
                if outcome == "succeeded_verified":
                    self.edit_rows(lambda row: False)
                    self.runtime.children.update_runtime(
                        declaration["child_id"], changes={"selective_hold_tokens": []}
                    )
                result = await self.reload_again()
                self.assertEqual(outcome, result["task_state"])
                (other,) = self.runtime.children.declarations_for_task(
                    result["task_id"]
                )
                record = self.child(other)
                self.assertEqual(
                    outcome == "succeeded_verified", record.dispatch_intent is not None
                )
                # Make the first child clean and give its hold to the other.
                self.runtime.children.update_runtime(
                    declaration["child_id"], changes={"selective_hold_tokens": []}
                )
                identity = record.execution_identity()
                row = {
                    **rows[0],
                    "task_id": other["child_id"],
                    "owner_id": identity.owner_id,
                    "plan_id": identity.plan_id,
                    "attempt_id": identity.attempt_id,
                    "operation_id": record.operation,
                }
                path = self.runtime.locks.state_path
                state = json.loads(path.read_text(encoding="utf-8"))
                self.runtime.children.update_runtime(
                    other["child_id"],
                    changes={
                        "selective_hold_tokens": [
                            {
                                "key": row["key"],
                                "generation": row["generation"],
                                "mode": row["mode"],
                            }
                        ]
                    },
                )
                row["generation"] = state["next_generation"]
                state["next_generation"] += 1
                state["records"] = [row]
                path.write_text(json.dumps(state), encoding="utf-8")
                await self.assert_refuses(other)

    async def test_a_release_was_already_decided(self):
        """An authority for an older row is not accepted as undetermined."""

        declaration = await self.held()
        self.readback_verifies()
        await self.stopped(
            ("after", "authority"), lambda: self.release(self.runtime, declaration)
        )
        self.edit_rows(self.newer)
        await self.assert_refuses(declaration)

    async def test_stored_tokens_without_any_row(self):
        declaration = await self.held()
        self.edit_rows(lambda row: False)
        await self.assert_refuses(declaration)

    async def test_stored_tokens_with_only_an_ordinary_row(self):
        """The key is blocked, but there is no hold row: still case (b)."""

        declaration = await self.held()

        def ordinary(row):
            row["conflict_hold"] = False

        self.edit_rows(ordinary)
        await self.assert_refuses(declaration)

    async def test_an_unreadable_record(self):
        declaration = await self.held()
        self.edit_rows(self.newer)
        path = self.runtime.children._path(declaration["child_id"])
        path.write_text("{", encoding="utf-8")
        before = self.runtime.locks.state_path.read_bytes()
        with self.assertRaises(Exception):
            self.restart()
            await self.runtime.recover_once("startup")
        self.assertEqual(before, self.runtime.locks.state_path.read_bytes())
        self.assertEqual("{", path.read_text(encoding="utf-8"))


class DecidedReleaseTests(_Facts, releases._Releases):
    async def test_the_release_completes_while_running_and_at_a_start(self):
        """[E5] The promotion step must not take over a half-done release."""

        for point in (("after", "authority"), ("after", "lock")):
            with self.subTest(point):
                await self.asyncTearDown()
                await self.asyncSetUp()
                declaration = await self.held()
                self.readback_verifies()
                await self.stopped(
                    point, lambda: self.release(self.runtime, declaration)
                )
                await self.sweeps(unpromoted.PASSES)
                self.assertEqual(0, self.runtime.health().get(COUNT, 0))
                self.assertFalse(
                    any(not hold for _key, hold in self.rows()), self.rows()
                )
                self.restart()
                await self.runtime.recover_once("startup")
                self.assertEqual([], self.rows())
                self.assertEqual([], self.tokens(declaration))
                self.assertEqual(0, self.runtime.health().get(COUNT, 0))
                self.assertEqual(
                    "succeeded_verified", (await self.reload_again())["task_state"]
                )


# A release was decided, then one fact of the row changed. The first group is
# the row's owner; its key and generation still are the decided ones.
CHANGED = {
    "owner_id": "runtime-" + "0" * 32,
    "task_id": OTHER,
    "plan_id": "0" * 32,
    "attempt_id": "attempt-9-" + "0" * 24,
    "operation_id": "another_operation",
    "mode": "shared",
    "conflict_hold": False,
}


class ChangedReleaseTests(_Facts, downgrade._Inventory, releases._Releases):
    """Codex R3-C01: only the exact owner of the exact rows is released.

    The rows are compared with the record before every release. A row that was
    changed after the decision stays, with the decision, and is counted.
    """

    async def decided(self, kind):
        declaration = await self.held()
        if kind == "admin":
            self.readback_verifies()
            await self.stopped(
                ("after", "authority"), lambda: self.release(self.runtime, declaration)
            )
        else:
            self.clock.advance(hours=25)
            await self.stopped(("after", "authority"), self.timed)
        self.assertIsNotNone(self.stored(declaration)[1]["hold_release_authority"])
        self.assertEqual([(unpromoted.KEY, True)], self.rows())
        return declaration

    def change(self, field):
        def changed(row):
            self.assertNotEqual(CHANGED[field], row[field])
            row[field] = CHANGED[field]

        self.edit_rows(changed)

    async def assert_kept_and_counted(self, before, declaration, field):
        self.assert_unchanged(before, declaration)
        self.assertEqual([], self.reasons())
        # A row of an unknown child is also that child's own open question.
        count = 2 if field == "task_id" else 1
        self.assertEqual(count, self.runtime.health()[COUNT])
        self.assertEqual(count, (await self.runtime.async_health())[COUNT])
        found = await self.inventory()
        self.assertEqual("pending", found["status"])
        self.assertEqual(count, found["pending"]["lock_undetermined"], found)
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    async def test_a_sweep_releases_nothing(self):
        """Every case starts from the same decided release, which must last."""

        for kind, reason in (("admin", releases.ADMIN), ("timed", releases.TIMED)):
            await self.asyncTearDown()
            await self.asyncSetUp()
            declaration = await self.decided(kind)
            good = self.runtime.locks.state_path.read_bytes()
            for field in CHANGED:
                with self.subTest(kind=kind, field=field):
                    self.change(field)
                    before = self.stored(declaration)
                    # An hour is the longest wait after a refused attempt.
                    self.clock.advance(hours=1)
                    await self.sweeps(2)
                    await self.assert_kept_and_counted(before, declaration, field)
                self.runtime.locks.state_path.write_bytes(good)
            with self.subTest(kind=kind, field="nothing"):
                self.assertEqual([], self.reasons())
                self.assertEqual(0, self.runtime.health()[COUNT])
                self.clock.advance(hours=1)
                await self.sweeps(2)
                self.assert_finished(declaration, reason)
                self.assertEqual(1, len(self.recorded()))
                self.assertEqual(0, self.runtime.health()[COUNT])

    async def test_a_start_releases_nothing(self):
        """No difference starts to fail a start; another mode always did."""

        declaration = await self.decided("timed")
        good = self.runtime.locks.state_path.read_bytes()
        for field in sorted(CHANGED, key="mode".__eq__):
            with self.subTest(field):
                self.change(field)
                before = self.stored(declaration)
                if field == "mode":
                    with self.assertRaises(GovernanceError):
                        self.restart()
                    self.assert_unchanged(before, declaration)
                    continue
                try:
                    self.restart()
                except GovernanceError as error:
                    self.fail(f"the start failed: {error}")
                self.assert_unchanged(before, declaration)
                await self.runtime.recover_once("startup")
                self.clock.advance(hours=1)
                await self.sweeps(2)
                await self.assert_kept_and_counted(before, declaration, field)
            self.runtime.locks.state_path.write_bytes(good)

    async def test_the_row_changes_during_the_administrators_read(self):
        declaration = await self.held()
        self.readback_verifies()
        read, changed = self.runtime._read_only_reconciliation, []
        good = self.runtime.locks.state_path.read_bytes()
        for field in CHANGED:

            async def then_changed(**kwargs):
                summary = await read(**kwargs)
                self.change(field)
                changed.append(self.runtime.locks.state_path.read_bytes())
                return summary

            with self.subTest(field):
                with patch.object(
                    self.runtime, "_read_only_reconciliation", then_changed
                ), self.assertRaises(GovernanceError) as refused:
                    await self.release(self.runtime, declaration)
                self.assertEqual(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR, refused.exception.code
                )
                rows, state = self.stored(declaration)
                self.assertEqual(changed[-1], rows)
                self.assertIsNone(state["hold_release_authority"])
                self.assertEqual(1, len(state["selective_hold_tokens"]))
                self.assertEqual([], self.reasons())
            self.runtime.locks.state_path.write_bytes(good)
        # Control: the same request with the unchanged row is granted.
        await self.release(self.runtime, declaration)
        self.assert_finished(declaration, releases.ADMIN)


class DecidedReleaseRuleTests(_Facts, releases._Releases):
    """Which children and which rows the check of a decided release looks at."""

    async def decided(self):
        declaration = await self.held()
        self.clock.advance(hours=25)
        await self.stopped(("after", "authority"), self.timed)
        return declaration

    async def test_the_count_looks_at_settled_children_with_a_row(self):
        declaration = await self.decided()
        child_id = declaration["child_id"]
        record = replace(
            self.child(declaration), normalized_outcome="succeeded_verified"
        )
        rows = self.runtime.locks.records()
        runtime = {
            **self.runtime.children.runtime(child_id),
            # Only an unsettled child waits for the audit log.
            "reconciliation_result": runtime_module.RECORD_AUDIT_PENDING_REASON,
            "audited_event_count": 0,
        }

        def counts(record, rows):
            return self.runtime._unsettled_counts(
                {
                    "materialized": [record],
                    "lock_records": rows,
                    "envelopes": {
                        child_id: {"declaration": declaration, "runtime": runtime}
                    },
                }
            )

        self.assertEqual({"audit_blocked_count": 0, COUNT: 0}, counts(record, rows))
        # An older version may have stored a hold without its owner.
        unnamed = replace(record, lock_tokens=type(record.lock_tokens)())
        self.assertEqual({"audit_blocked_count": 0, COUNT: 1}, counts(unnamed, rows))
        self.assertEqual({"audit_blocked_count": 0, COUNT: 0}, counts(unnamed, ()))
        # The row names another child: its own question, and this child's too.
        moved = tuple(replace(row, task_id=OTHER) for row in rows)
        self.assertEqual({"audit_blocked_count": 0, COUNT: 2}, counts(record, moved))

    async def test_a_row_that_differs_is_no_release_that_is_due(self):
        """The sweep leaves it alone; it is no attempt that failed."""

        declaration = await self.decided()
        record, rows = self.child(declaration), self.runtime.locks.records()
        state = self.runtime.children.runtime(declaration["child_id"])
        for field in (None, *CHANGED):
            with self.subTest(field):
                changes = {} if field is None else {field: CHANGED[field]}
                duties = self.runtime._terminal_duties(
                    declaration,
                    record,
                    state,
                    tuple(replace(row, **changes) for row in rows),
                    now=self.clock(),
                )
                self.assertEqual(
                    ("finish_release", "release")
                    if field is None
                    else ("undetermined", "undetermined"),
                    (duties.lock_step, duties.disposition),
                )

    async def test_a_row_that_is_no_hold_any_more_was_not_released(self):
        declaration = await self.decided()
        record, state = self.child(declaration), self.stored(declaration)[1]
        authority = state["hold_release_authority"]
        self.edit_rows(lambda row: row.update(conflict_hold=False))
        self.assertEqual(
            authority["tokens"],
            self.runtime._authorized_rows(authority, self.runtime.locks.records()),
        )
        before = self.stored(declaration)
        with self.assertRaises(GovernanceError):
            self.runtime._release_decided_hold(declaration, record, authority)
        self.assertEqual(before, self.stored(declaration))

    async def test_the_mode_of_the_token_is_the_mode_of_the_row(self):
        declaration = await self.decided()
        record, rows = self.child(declaration), self.runtime.locks.records()
        (token,) = self.stored(declaration)[1]["hold_release_authority"]["tokens"]
        for changes, differs in (({}, False), ({"mode": "shared"}, True)):
            with self.subTest(differs=differs):
                self.assertIs(
                    differs,
                    self.runtime._release_rows_differ(
                        declaration, record, [{**token, **changes}], rows
                    ),
                )


class _SeveralKeys(_Facts, undo._Undo):
    """A marked undo declares many keys, so one of them can differ."""

    async def held(self):
        source = await self.fresh()
        _result, request = await self.rollback(source)
        await self.approve(request)
        sent, read = len(self.writes()), self.gateway.read

        async def until_the_write(*target):
            if len(self.writes()) > sent:
                raise RuntimeError("synthetic readback unavailable")
            return await read(*target)

        self.gateway.read = until_the_write
        result = await self.apply_request(request)
        self.assertEqual(sent + 1, len(self.writes()))
        declaration = self.runtime.children.declarations_for_task(
            result["task_id"]
        )[0]
        now = [self.service.now()]
        self.clock, self.service.now = now, lambda: now[0]
        for _ in range(4):
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")
        self.gateway.read = read
        child = self.runtime.children.get(declaration["child_id"])
        self.assertEqual("manual_review_required", child.normalized_outcome)
        rows = self.runtime.locks.records()
        self.assertEqual(
            set(declaration["selective_hold_keys"]), {row.key for row in rows}
        )
        self.assertGreater(len(rows), 1)
        self.assertTrue(all(row.conflict_hold for row in rows))
        return declaration

    def ordinary(self, row):
        row["conflict_hold"] = False

    def free(self, _row):
        return False

    def foreign(self, row):
        row["task_id"] = OTHER


class SeveralKeysTests(_SeveralKeys):
    async def test_one_key_differs(self):
        """Preparing the undo is slow: every case starts from a copy of one store."""

        declaration = await self.held()
        key = sorted(declaration["selective_hold_keys"])[0]
        plans, copy = self.root / "plans", self.root / "copy"
        shutil.copytree(plans, copy)
        writes = len(self.writes())
        for name, change, starts, count in (
            ("no difference", None, True, 0),
            ("an ordinary row of this child", self.ordinary, True, 1),
            ("free", self.free, False, None),
            ("somebody else's row", self.foreign, False, None),
        ):
            shutil.copytree(copy, plans, dirs_exist_ok=True)
            if change is not None:
                self.edit_rows(lambda row: change(row) if row["key"] == key else None)
            before = self.stored(declaration)
            with self.subTest(name):
                if starts:
                    await self.restart_runtime()
                    self.assertEqual(count, self.runtime.health().get(COUNT, 0))
                else:
                    with self.assertRaises(GovernanceError) as refused:
                        await self.restart_runtime()
                    self.assertEqual(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                        refused.exception.code,
                    )
            self.assert_unchanged(before, declaration)
            self.assertEqual(writes, len(self.writes()))


if __name__ == "__main__":
    unittest.main()
