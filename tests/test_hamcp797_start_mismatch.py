"""HAMCP-797 (Q1, E5): a start with a finished child whose lock facts disagree.

Recovery leaves such a child alone while the server runs, so the next start must
not fail on it either. That holds only when every declared key is still blocked
by a row of this child: then nothing can use the target and nothing is changed.
Any weaker state still refuses the start. A release that was decided and half
done is not such a child; it completes.
"""

from __future__ import annotations

from datetime import timedelta
import json
import shutil
import unittest
from unittest.mock import patch

from tests import test_hamcp797_missing_plan_undo as undo
from tests import test_hamcp797_release_audit as releases
from tests import test_hamcp797_terminal_parent_holds as holds
from tests import test_hamcp797_unpromoted_hold as unpromoted

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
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
