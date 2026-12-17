"""HAMCP-792: an in-place rewrite cannot hide a nonterminal task from the index.

The task navigation index is refreshed when the store directory changes or
its file names change. A record rewritten in place (same inode, same name, no
rename) changes neither, so an index row read as terminal stayed terminal and
``indexed_tasks(nonterminal=True)`` left the task out, and with it the F3
apply's active-legacy-task conflict check. Each index row now carries the
stamp of the file it was read from; a row the filter would exclude is
stat-ed and, when its stamp moved, read again before filtering.

Synthetic fixtures only.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTaskState,
)
from tests import test_f3_runtime_integration as integration  # noqa: E402
from tests.test_dev14_configuration_plans import (  # noqa: E402
    ConfigurationPlanTestCase,
)


def rewrite_in_place(path: Path, data: bytes) -> None:
    """Overwrite ``path``'s bytes with no rename: same inode, same entry."""

    with open(path, "r+b") as handle:
        handle.write(data)
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())


def stamp(path: Path) -> tuple[int, int, int, int]:
    status = os.stat(path)
    return (
        status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns
    )


class LegacyTaskHarness(ConfigurationPlanTestCase):
    """The F3 configuration harness, plus legacy tasks with on-disk history."""

    async def asyncSetUp(self):
        # As integration.F3ConfigurationActivationTests.asyncSetUp.
        await super().asyncSetUp()
        self.runtime = integration.F3RuntimeIntegration(
            service=self.service,
            storage_root=str(self.root / "plans"),
            configuration_gateway=integration._ExactFakeConfigurationGateway(
                self.gateway
            ),
            backup_gateway=None,
            lifecycle_gateway=None,
            provider_identity_reader=integration._provider_identity,
            retention_days=90,
        )
        self.service.f3_runtime = self.runtime
        await self.runtime.recover_once("startup")

    @property
    def tasks(self):
        return self.service.task_repository

    def task_path(self, task) -> Path:
        return self.tasks._path(task.task_id, plan_id=task.plan_id)

    async def legacy_task(self, *, terminal: bool):
        """A legacy task in PREFLIGHT, and its record's bytes at that point.

        With ``terminal`` it then fails pre-dispatch, so the index row is
        terminal while the returned bytes still say PREFLIGHT.
        """

        historical = await self.create_automation_plan()
        await self.approve(historical)
        plan = self.service._load(historical["plan_id"])
        task = self.service._create_task_for_plan(
            plan, historical["plan_hash"]
        )
        self.service._record_task_event(
            task,
            "preflight_started",
            new_state=ExecutionTaskState.PREFLIGHT,
            changes={"started_at": self.service._timestamp()},
        )
        preflight = self.task_path(task).read_bytes()
        if terminal:
            self.service._record_task_event(
                task,
                "preflight_failed",
                new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
                changes={"completed_at": self.service._timestamp()},
                result_status="failure",
            )
        return task, preflight

    def directory_token(self):
        return self.tasks._directory_token()


class InPlaceRewriteIndexTests(LegacyTaskHarness):
    async def test_rewritten_nonterminal_task_is_returned(self):
        task, preflight = await self.legacy_task(terminal=True)
        self.assertEqual(
            [item.task_id for item in self.tasks.indexed_tasks(
                nonterminal=True
            )],
            [],
        )
        path = self.task_path(task)
        before, token = stamp(path), self.directory_token()

        rewrite_in_place(path, preflight)

        # The precondition the old index relied on: nothing it watched moved.
        self.assertEqual(self.directory_token(), token)
        self.assertEqual(stamp(path)[0], before[0])
        self.assertNotEqual(stamp(path), before)
        self.assertFalse(self.tasks._navigation_index_stale())
        returned = self.tasks.indexed_tasks(nonterminal=True)
        self.assertEqual([item.task_id for item in returned], [task.task_id])
        self.assertEqual(returned[0].state, ExecutionTaskState.PREFLIGHT)
        # The row follows the record, so the next call needs no re-read.
        self.assertFalse(self.tasks._entries[task.task_id].terminal)

    async def test_same_size_rewrite_with_the_old_mtime_is_still_seen(self):
        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)
        terminal = path.read_bytes()
        width = max(len(preflight), len(terminal))
        # JSON ignores trailing blanks: both versions padded to one size.
        rewrite_in_place(path, terminal.ljust(width))
        self.assertEqual(
            self.tasks.indexed_tasks(nonterminal=True), []
        )
        before = stamp(path)

        rewrite_in_place(path, preflight.ljust(width))
        os.utime(path, ns=(before[2], before[2]))
        # Only ctime is left to tell the two writes apart; wait for the
        # filesystem clock to move if it has not yet (a precondition, not a
        # timing assertion).
        for _ in range(200):
            if stamp(path)[3] != before[3]:
                break
            os.utime(path, ns=(before[2], before[2]))
        after = stamp(path)
        self.assertEqual(after[:3], before[:3])
        self.assertNotEqual(after[3], before[3])

        self.assertEqual(
            [item.task_id for item in self.tasks.indexed_tasks(
                nonterminal=True
            )],
            [task.task_id],
        )

    async def test_unchanged_terminal_rows_are_not_read(self):
        """Load: an excluded row costs one stat and no read when unchanged."""

        for _ in range(3):
            await self.legacy_task(terminal=True)
        active, _ = await self.legacy_task(terminal=False)
        self.tasks.indexed_tasks(nonterminal=True)
        reads = self.tasks.records_deserialized

        returned = self.tasks.indexed_tasks(nonterminal=True)

        self.assertEqual([item.task_id for item in returned], [active.task_id])
        self.assertEqual(self.tasks.records_deserialized - reads, 1)


class InPlaceRewriteApplyTests(LegacyTaskHarness):
    async def test_rewritten_legacy_task_blocks_the_conflicting_f3_apply(self):
        task, preflight = await self.legacy_task(terminal=True)
        current = await self.create_automation_plan()
        await self.approve(current)
        rewrite_in_place(self.task_path(task), preflight)

        result = await self.service.apply(
            current["plan_id"], current["plan_hash"]
        )

        declaration = self.runtime.children.declarations_for_task(
            result["task_id"]
        )[0]
        child = self.runtime.children.get(declaration["child_id"])
        self.assertEqual(result["task_state"], "failed_pre_dispatch")
        self.assertEqual(child.normalized_outcome, "preflight_rejected")
        self.assertTrue(any(
            "legacy_active_task_conflict" in event["diagnostic_codes"]
            for event in child.events
        ))
        self.assertEqual(
            sum(call[0] == "write" for call in self.gateway.calls), 0
        )

    async def test_terminal_legacy_task_left_alone_does_not_block(self):
        """The success half: an unchanged terminal task is no conflict."""

        await self.legacy_task(terminal=True)
        current = await self.create_automation_plan()
        await self.approve(current)

        result = await self.service.apply(
            current["plan_id"], current["plan_hash"]
        )

        self.assertEqual(result["task_state"], "succeeded_verified")
        self.assertEqual(
            sum(call[0] == "write" for call in self.gateway.calls), 1
        )


if __name__ == "__main__":
    unittest.main()
