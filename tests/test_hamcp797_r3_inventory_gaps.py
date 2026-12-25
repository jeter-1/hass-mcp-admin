"""HAMCP-797 (R220-04, R220-05): cases the two main files do not reach.

The inventory must give no answer when a manifest or the lock store cannot be
read, or when an obligation file is rewritten under the walk. A hold without
stored tokens and a left-over obligation file are duties too. A file that waits
for its next try must not use one of the four places of a sweep.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests import test_hamcp271_stranded_children as stranded
from tests import test_hamcp797_downgrade_inventory as inventory
from tests import test_hamcp797_obligation_scan as scan
from tests import test_hamcp797_unpromoted_hold as unpromoted


class InventoryGapTests(inventory._Inventory, scan._Scan):
    done = inventory.DowngradeInventoryTests.done
    during_the_walk = inventory.DowngradeInventoryTests.during_the_walk

    async def assert_drained(self):
        self.assertEqual("drained", (await self.inventory())["status"])

    async def test_a_manifest_nobody_can_read(self):
        await self.done()
        await self.assert_drained()
        (manifest,) = self.runtime.children.root.glob("*.manifest.json")
        manifest.write_bytes(b"not json")
        await self.assert_no_inventory()

    async def test_a_lock_store_nobody_can_read(self):
        await self.done()
        await self.assert_drained()
        self.runtime.locks.state_path.write_bytes(b"not json")
        with self.assertRaises(inventory.runtime_module.DurableLockError):
            await self.health()

    async def test_an_obligation_file_rewritten_during_the_walk(self):
        """In place: the directory itself does not change."""

        await self.done()
        (path,) = self.unreadable_files(1)
        await self.assert_pending("obligation_file")
        children = self.runtime.children
        read, names = children.terminal_obligation, []

        def then_rewritten(name):
            names.append(name)
            try:
                return read(name)
            finally:
                path.write_bytes(b"still not json, and longer")

        with patch.object(children, "terminal_obligation", then_rewritten):
            with self.assertRaises(inventory.GovernanceError):
                await self.health()
        self.assertEqual([path.name], names)

    async def test_a_hold_whose_tokens_were_never_stored(self):
        """The process stopped between the promotion and the token write."""

        declaration = await self.held()
        self.runtime.children.update_runtime(
            declaration["child_id"], changes={"selective_hold_tokens": []}
        )
        await self.assert_pending("hold_not_made")

    async def test_a_left_over_obligation_file(self):
        (declaration,) = await self.tails(1)
        path = self.directory / scan.name_of(declaration)
        with self.refusing():
            await self.sweeps(2)
        self.assertTrue(path.exists(), "the open duty has no file")
        content = path.read_bytes()
        self.clock.advance(hours=2)
        await self.sweeps(3)
        self.assertEqual(0, self.undelivered(declaration))
        self.assertFalse(path.exists())
        await self.assert_drained()
        path.write_bytes(content)
        await self.assert_pending("obligation_file")

    async def test_a_lock_left_by_a_verified_child(self):
        """The process stopped between the result and the lock release."""

        self.lifecycle.mode = "success"
        plan = await self._grant(await self.reload())
        with patch.object(
            self.runtime.locks, "release", side_effect=stranded._Crash()
        ), self.assertRaises(stranded._Crash):
            await self.service.apply(plan["plan_id"], plan["plan_hash"])
        (record,) = self.runtime.children.list()
        self.assertEqual("succeeded_verified", record.normalized_outcome)
        self.assertEqual({False}, {held for _key, held in self.rows()})
        await self.assert_pending("finished_lock_cleanup")

    async def test_a_lock_row_of_a_child_that_is_not_here(self):
        """Codex R3-C05: every view counts it, once for each such child."""

        await self.unpromoted("failed")
        path = self.runtime.locks.state_path
        state = json.loads(path.read_text(encoding="utf-8"))
        for row in state["records"]:
            row["task_id"] = "f3child_" + "0" * 32
        state["records"].append(
            {
                **state["records"][-1],
                "key": "reload:script",
                "generation": state["next_generation"],
            }
        )
        state["next_generation"] += 1
        path.write_text(json.dumps(state), encoding="utf-8")
        before = path.read_bytes()
        await self.assert_pending("lock_undetermined")
        count = "undetermined_lock_count"
        self.assertEqual(1, self.runtime.health()[count])
        self.assertEqual(1, (await self.runtime.async_health())[count])
        await self.sweeps(unpromoted.PASSES)
        self.assertEqual(1, self.runtime.health()[count])
        self.assertEqual(before, path.read_bytes())


class BackedOffPlaceTests(scan._Scan):
    async def arranged(self):
        """A hold whose file sorts behind at least four others, 16 at most."""

        for _attempt in range(20):
            _plan, _task, hold = await self.started(self.reload)
            sent = self.clock()
            self.clock.advance(seconds=1900)
            await self.sweeps(2)
            self.assertEqual([(unpromoted.KEY, True)], self.rows())
            failing = []
            while len(failing) < 15:
                failing += await self.tails(1)
                lower = sum(scan.name_of(i) < scan.name_of(hold) for i in failing)
                if lower == 4:
                    return hold, sent, failing
            await self.asyncTearDown()
            await self.asyncSetUp()
        self.fail("no arrangement with four names before the hold")

    async def test_a_backed_off_file_takes_none_of_the_four_places(self):
        _hold, sent, failing = await self.arranged()
        age = (self.clock() - sent).total_seconds()
        self.clock.advance(seconds=24 * 3600 - 5 - age)
        with self.refusing_only(failing) as attempts:
            # Five seconds before the release: each failing file is tried once
            # and then waits at least 30 seconds.
            for _ in range(len(failing)):
                await self.runtime.recover_once("periodic")
            self.assertEqual({i["child_id"] for i in failing}, set(attempts))
            self.assertEqual([(unpromoted.KEY, True)], self.rows())
            (self.directory / scan.CURSOR).unlink(missing_ok=True)
            attempts.clear()
            self.clock.advance(seconds=10)
            await self.runtime.recover_once("periodic")
            self.assertEqual([], attempts)
            self.assertEqual([], self.rows())


if __name__ == "__main__":
    unittest.main()
