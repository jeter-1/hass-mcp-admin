"""HAMCP-797 (R220-02): which rows of a finished child become a hold.

Recovery finishes a lost promotion only from complete, expired rows that belong
to the child. A live lease waits, a hold whose tokens were not stored gets them,
a shared dependency row that is already gone changes nothing, and an incomplete
set is left exactly as it is and counted in health.
"""

from __future__ import annotations

from datetime import timedelta
import json
import shutil
import unittest

from ha_mcp_engineering.errors import GovernanceError
from tests import test_hamcp797_start_mismatch as mismatch
from tests import test_hamcp797_unpromoted_hold as unpromoted

KEY, PASSES = unpromoted.KEY, unpromoted.PASSES


class ReloadRowTests(mismatch._Facts, unpromoted._Unpromoted):
    def assert_held(self, declaration):
        self.assertEqual([(KEY, True)], self.rows())
        self.assertEqual(
            [(KEY, row.generation) for row in self.runtime.locks.records()],
            [(i["key"], i["generation"]) for i in self.tokens(declaration)],
        )

    async def test_a_renewed_lease_waits_until_it_expires(self):
        _task, declaration = await self.unpromoted("failed")
        until = self.clock() + timedelta(seconds=30 * (PASSES + 2))

        def renewed(row):
            row["last_renewed_at"] = self.clock().isoformat()
            row["lease_expires_at"] = until.isoformat()

        self.edit_rows(renewed)
        before = self.stored(declaration)
        await self.sweeps(PASSES)
        self.assertLess(self.clock(), until)
        self.assert_unchanged(before, declaration)
        self.assertEqual(0, self.runtime.health().get(mismatch.COUNT, 0))
        await self.sweeps(PASSES)
        self.assertGreater(self.clock(), until)
        self.assert_held(declaration)

    async def test_a_hold_whose_tokens_were_not_stored(self):
        """The process stopped between the promotion and the token write."""

        _task, declaration = await self.unpromoted("failed")

        def promoted(row):
            if row["key"] != KEY:
                return False
            row["conflict_hold"] = True

        self.edit_rows(promoted)
        path = self.runtime.locks.state_path
        rows = json.loads(path.read_text(encoding="utf-8"))
        await self.sweeps(PASSES)
        self.assert_held(declaration)
        # HAMCP-777: the state is written once more before the tokens are
        # stored, so the bytes may differ. The content may not.
        self.assertEqual(rows, json.loads(path.read_text(encoding="utf-8")))

    async def test_shared_rows_that_are_already_gone(self):
        _task, declaration = await self.unpromoted("failed")
        self.assertGreater(len(self.rows()), 1)
        self.edit_rows(lambda row: row["key"] == KEY)
        self.assertEqual([(KEY, False)], self.rows())
        await self.sweeps(PASSES)
        self.assert_held(declaration)
        self.assertEqual(0, self.runtime.health().get(mismatch.COUNT, 0))

    async def test_only_the_declared_row_is_of_another_generation(self):
        """Its ordinary shared rows end as usual; the row itself stays."""

        _task, declaration = await self.unpromoted("failed")

        def other(row):
            row["generation"] += 100 * (row["key"] == KEY)

        self.edit_rows(other)
        (kept,) = [r for r in self.runtime.locks.records() if r.key == KEY]
        self.clock.advance(seconds=300)
        await self.sweeps(PASSES)
        self.assertEqual((kept,), tuple(self.runtime.locks.records()))
        self.assertFalse(kept.conflict_hold)
        self.assertEqual([], self.tokens(declaration))
        self.assertEqual(1, self.runtime.health()[mismatch.COUNT])

    async def test_an_undeclared_row_that_does_not_match_changes_nothing(self):
        """R814-02: a hold on a key the record never declared is not a shared
        row. It is neither removed nor written as a token, only counted."""

        def held(row):
            row["conflict_hold"] = True

        def undeclared_held(row):
            row["conflict_hold"] = row["key"] != KEY

        def only_undeclared_held(row):
            row["conflict_hold"] = True
            return row["key"] != KEY

        def undeclared_other_generation(row):
            row["generation"] += 100 * (row["key"] != KEY)

        for name, change in (
            ("undeclared hold beside an ordinary row", undeclared_held),
            ("undeclared hold beside the real hold", held),
            ("only an undeclared hold", only_undeclared_held),
            ("undeclared row of another generation", undeclared_other_generation),
        ):
            with self.subTest(name):
                await self.asyncTearDown()
                self.tearDown()
                self.setUp()
                await self.asyncSetUp()
                _task, declaration = await self.unpromoted("failed")
                self.assertGreater(len(self.rows()), 1)
                self.edit_rows(change)
                before, sends = self.stored(declaration), self.lifecycle.dispatch_count
                self.assertEqual([], self.tokens(declaration))
                self.clock.advance(seconds=300)
                if name == "only an undeclared hold":
                    # As before this change: no start without the declared row.
                    with self.assertRaises(GovernanceError):
                        self.restart()
                else:
                    self.restart()
                    await self.runtime.recover_once("startup")
                await self.sweeps(PASSES)
                self.assert_unchanged(before, declaration)
                self.assertEqual(1, self.runtime.health()[mismatch.COUNT])
                self.assertEqual(sends, self.lifecycle.dispatch_count)

    async def test_no_row_and_no_tokens_owes_nothing(self):
        _task, declaration = await self.unpromoted("failed")
        self.edit_rows(lambda row: False)
        before = self.stored(declaration)
        await self.sweeps(PASSES)
        self.assert_unchanged(before, declaration)
        self.assertEqual(0, self.runtime.health().get(mismatch.COUNT, 0))


class SeveralKeyRowTests(mismatch._SeveralKeys):
    async def passes(self):
        for _ in range(2):
            self.clock[0] += timedelta(seconds=301)
            await self.runtime.recover_once("periodic")

    async def test_partial_and_mixed_rows(self):
        declaration = await self.held()
        child_id, declared = declaration["child_id"], set(
            declaration["selective_hold_keys"]
        )
        first = sorted(declared)[0]
        self.runtime.children.update_runtime(
            child_id,
            changes={
                "selective_hold_tokens": [],
                "selective_hold_promoted_at": None,
                "selective_hold_reason": None,
            },
        )
        self.edit_rows(self.ordinary)
        plans, copy = self.root / "plans", self.root / "copy"
        shutil.copytree(plans, copy)
        writes = len(self.writes())

        def partial(row):
            return row["key"] != first

        def mixed(row):
            row["conflict_hold"] = row["key"] == first

        for name, change, complete in (
            ("complete", lambda row: None, True),
            ("partial", partial, False),
            ("mixed", mixed, False),
        ):
            shutil.copytree(copy, plans, dirs_exist_ok=True)
            self.edit_rows(change)
            before = self.stored(declaration)
            await self.passes()
            with self.subTest(name):
                if complete:
                    rows = self.runtime.locks.records()
                    self.assertEqual(declared, {row.key for row in rows})
                    self.assertTrue(all(row.conflict_hold for row in rows))
                    self.assertEqual(
                        {(row.key, row.generation) for row in rows},
                        {
                            (item["key"], item["generation"])
                            for item in self.stored(declaration)[1][
                                "selective_hold_tokens"
                            ]
                        },
                    )
                else:
                    self.assert_unchanged(before, declaration)
                self.assertEqual(
                    0 if complete else 1,
                    self.runtime.health().get(mismatch.COUNT, 0),
                )
            self.assertEqual(writes, len(self.writes()))


if __name__ == "__main__":
    unittest.main()
