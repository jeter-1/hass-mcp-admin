"""HAMCP-814: ``indexed_tasks`` refuses a record whose identity changed.

``load_listed`` already raises when the record at an index row's path is no
longer the task the row named. ``indexed_tasks`` used the record as read. It
now raises the same ``ExecutionTaskStorageError``, both for a row the filter
keeps and for an excluded row re-read after an in-place rewrite (HAMCP-792).

Ruling e2: the apply side fails closed with EXECUTION_TASK_STORAGE_ERROR and
nothing is written. Also pinned here (test-only): ``list_execution_tasks``
fails closed after ``size + 1`` selections when every listed row keeps
failing to read, with no partial page.

Synthetic fixtures only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from tests.test_hamcp792_index_inplace_rewrite import (  # noqa: E402
    LegacyTaskHarness,
    rewrite_in_place,
)

IDENTITY_CHANGED = "Execution-task record identity changed"


class IndexedIdentityTests(LegacyTaskHarness):
    async def test_kept_row_with_another_tasks_record_raises(self):
        named, _ = await self.legacy_task(terminal=False)
        other, _ = await self.legacy_task(terminal=False)
        rewrite_in_place(
            self.task_path(named), self.task_path(other).read_bytes()
        )
        self.assertFalse(self.tasks._navigation_index_stale())

        with self.assertRaisesRegex(
            ExecutionTaskStorageError, IDENTITY_CHANGED
        ):
            self.tasks.indexed_tasks(nonterminal=True)
        with self.assertRaisesRegex(
            ExecutionTaskStorageError, IDENTITY_CHANGED
        ):
            self.tasks.indexed_tasks()

    async def test_excluded_row_with_another_tasks_record_raises(self):
        named, _ = await self.legacy_task(terminal=True)
        other, _ = await self.legacy_task(terminal=False)
        rewrite_in_place(
            self.task_path(named), self.task_path(other).read_bytes()
        )

        with self.assertRaisesRegex(
            ExecutionTaskStorageError, IDENTITY_CHANGED
        ):
            self.tasks.indexed_tasks(nonterminal=True)

    async def test_matching_identity_is_returned(self):
        """The success half: rows whose records still match are read."""

        first, _ = await self.legacy_task(terminal=False)
        second, _ = await self.legacy_task(terminal=False)

        returned = self.tasks.indexed_tasks(nonterminal=True)

        self.assertEqual(
            sorted(item.task_id for item in returned),
            sorted((first.task_id, second.task_id)),
        )

    async def test_apply_fails_closed_on_a_changed_identity(self):
        named, _ = await self.legacy_task(terminal=False)
        other, _ = await self.legacy_task(terminal=True)
        current = await self.create_automation_plan()
        await self.approve(current)
        rewrite_in_place(
            self.task_path(named), self.task_path(other).read_bytes()
        )

        with self.assertRaises(GovernanceError) as raised:
            await self.service.apply(current["plan_id"], current["plan_hash"])

        self.assertEqual(
            raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        )
        self.assertEqual(
            sum(call[0] == "write" for call in self.gateway.calls), 0
        )


class ListRetryExhaustionTests(LegacyTaskHarness):
    """service.py list_execution_tasks: the ``for .. else`` refusal."""

    async def test_rows_that_never_read_fail_closed_after_size_plus_one(self):
        for _ in range(3):
            await self.legacy_task(terminal=False)
        limit = 2
        select = self.tasks.select_listed
        with patch.object(
            self.tasks, "select_listed", wraps=select
        ) as selected, patch.object(
            self.tasks, "load_listed", return_value=None
        ) as loaded:
            with self.assertRaises(GovernanceError) as raised:
                self.service.list_execution_tasks(limit=limit)

        self.assertEqual(
            raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        )
        self.assertEqual(selected.call_count, limit + 1)
        self.assertEqual(loaded.call_count, (limit + 1) * limit)

    async def test_a_row_that_reads_on_retry_returns_the_page(self):
        """The success half: one miss, then the selection is made again."""

        for _ in range(3):
            await self.legacy_task(terminal=False)
        load = self.tasks.load_listed
        misses = [None]

        def flaky(entry):
            return misses.pop() if misses else load(entry)

        with patch.object(self.tasks, "load_listed", side_effect=flaky):
            page = self.service.list_execution_tasks(limit=2)

        self.assertEqual(len(page["tasks"]), 2)


if __name__ == "__main__":
    unittest.main()
