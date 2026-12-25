"""HAMCP-814: ``indexed_tasks`` refuses a record whose identity changed.

``load_listed`` already raises when the record at an index row's path is no
longer the task the row named. ``indexed_tasks`` used the record as read. It
now raises the same ``ExecutionTaskStorageError``, both for a row the filter
keeps and for an excluded row re-read after an in-place rewrite (HAMCP-792).

Ruling e2: the apply side fails closed: the F3 preflight is rejected with the
diagnostic ``execution_task_storage_error`` and nothing is written. The count
side degrades: F3 health reports ``dispatch_outcome_counts`` as null (not
zero) with ``dispatch_outcome_count_basis`` "unavailable_task_storage_error",
and readiness does not fault. Also pinned here (test-only): ``list_execution_tasks``
fails closed after ``size + 1`` selections when every listed row keeps
failing to read, with no partial page.

Synthetic fixtures only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.f3_runtime.dispatch_facts import (  # noqa: E402
    OUTCOME_COUNT_KEYS,
    legacy_dispatch_facts,
    outcome_counts,
)
from ha_mcp_engineering.health import compact_health  # noqa: E402
from ha_mcp_engineering.governance.entity_metadata import (  # noqa: E402
    ENTITY_METADATA_NOT_DISPATCHED_OUTCOME,
)
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTask,
    ExecutionTaskState,
)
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

    def record_with(self, task, field: str, replacement: str) -> bytes:
        """The task's record with one identity value changed throughout.

        The record re-materializes from its events, so the value is replaced
        wherever it occurs, not only at the top level. The result must still
        deserialize: the refusal is for identity, not for corruption.
        """

        original = getattr(task, field)

        def swap(value):
            if isinstance(value, dict):
                return {key: swap(item) for key, item in value.items()}
            if isinstance(value, list):
                return [swap(item) for item in value]
            return replacement if value == original else value

        value = swap(json.loads(self.task_path(task).read_bytes()))
        loaded = ExecutionTask.from_dict(value)
        self.assertEqual(getattr(loaded, field), replacement)
        return json.dumps(
            value, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

    def assert_identity_refused(self, task, data: bytes) -> None:
        path = self.task_path(task)
        rewrite_in_place(path, data)

        with self.assertRaisesRegex(
            ExecutionTaskStorageError, IDENTITY_CHANGED
        ):
            self.tasks.indexed_tasks(nonterminal=True)
        # Refused, not quarantined: the record stays as found.
        self.assertEqual(path.read_bytes(), data)

    async def test_same_task_id_with_another_plan_id_raises(self):
        named, _ = await self.legacy_task(terminal=False)
        other, _ = await self.legacy_task(terminal=False)

        self.assert_identity_refused(
            named, self.record_with(named, "plan_id", other.plan_id)
        )

    async def test_another_task_id_with_the_same_plan_id_raises(self):
        named, _ = await self.legacy_task(terminal=False)
        other, _ = await self.legacy_task(terminal=False)

        self.assert_identity_refused(
            named, self.record_with(named, "task_id", other.task_id)
        )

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
            "execution_task_storage_error" in event["diagnostic_codes"]
            for event in child.events
        ))
        # HAMCP-832: the refusal names the storage error, not "unclassified".
        refusal = result["pre_dispatch_refusal"]
        self.assertEqual(
            (refusal["error_code"], refusal["check"]),
            ("execution_task_storage_error", "preflight_exception"),
        )
        stored = self.tasks.get(result["task_id"])
        self.assertEqual(
            (stored.last_error["error_code"], stored.last_error["failure_category"]),
            ("execution_task_storage_error", "preflight_exception"),
        )
        self.assertEqual(
            sum(call[0] == "write" for call in self.gateway.calls), 0
        )


class IndexedIdentityCountTests(LegacyTaskHarness):
    """Ruling e2, count side: F3 health discloses, it does not fault."""

    async def f3_parent(self):
        plan = await self.create_automation_plan()
        await self.approve(plan)
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual(result["task_state"], "succeeded_verified")
        return self.tasks.get(result["task_id"])

    async def test_changed_identity_reports_null_counts_without_a_fault(self):
        parent = await self.f3_parent()
        legacy, _ = await self.legacy_task(terminal=True)
        readiness = self.runtime.readiness_state()
        rewrite_in_place(
            self.task_path(parent), self.task_path(legacy).read_bytes()
        )

        health = self.runtime.health()

        self.assertIsNone(health["dispatch_outcome_counts"])
        self.assertEqual(
            health["dispatch_outcome_count_basis"],
            "unavailable_task_storage_error",
        )
        self.assertEqual(self.runtime.readiness_state(), readiness)
        self.assertNotEqual(health["readiness"]["status"], "faulted")
        compact = compact_health({"governance": {"f3": health}})
        self.assertEqual(
            compact["governance"]["f3"]["dispatch_outcome_count_basis"],
            "unavailable_task_storage_error",
        )

    async def test_summary_basis_is_legacy_only_when_f3_counts_are_unavailable(
        self,
    ):
        """The governance summary does not claim F3 parents it could not read.

        Only the F3 read fails here: a changed identity under an F3 parent also
        breaks plan ownership, which the summary reads first (a separate,
        disclosed limitation), so the storage error is raised directly.
        """

        await self.f3_parent()
        indexed = self.tasks.indexed_tasks

        def f3_unreadable(*args, **kwargs):
            if kwargs.get("f3"):
                raise ExecutionTaskStorageError(IDENTITY_CHANGED)
            return indexed(*args, **kwargs)

        with patch.object(
            self.tasks, "indexed_tasks", side_effect=f3_unreadable
        ):
            summary = self.service.health_summary()

        self.assertEqual(
            summary["execution_tasks"]["dispatch_outcome_count_basis"],
            "legacy_tasks_only_f3_unavailable",
        )

    async def test_f3_task_ids_rebuilds_a_stale_index_first(self):
        """R774-02: a parent written behind the index is still listed."""

        parent = await self.f3_parent()
        path = self.task_path(parent)
        aside = path.with_name(path.name + ".aside")
        os.replace(path, aside)
        self.tasks.rebuild_navigation_index()
        self.assertNotIn(parent.task_id, self.tasks._entries)
        os.replace(aside, path)

        self.assertEqual(self.tasks.f3_task_ids(), (parent.task_id,))

    async def test_summary_basis_is_legacy_only_without_f3(self):
        """R774-09: with no F3 runtime the basis says legacy tasks only."""

        await self.legacy_task(terminal=True)
        runtime = self.service.f3_runtime
        self.service.f3_runtime = None
        self.addCleanup(setattr, self.service, "f3_runtime", runtime)

        summary = self.service.health_summary()

        self.assertEqual(
            summary["execution_tasks"]["dispatch_outcome_count_basis"],
            "legacy_tasks_only",
        )

    async def test_unavailable_f3_counts_leave_the_legacy_counts(self):
        """R774-09, agy r2 R774-14: the legacy counts are still reported.

        A real in-place rewrite of the F3 parent (no ``indexed_tasks``
        patch) makes the F3 read fail; the summary is warmed first so plan
        ownership is already read. The legacy task is already-present, so
        its count is 1, not 0: the legacy counts are reported as read, not
        zeroed (``M25``).
        """

        parent = await self.f3_parent()
        legacy, _ = await self.legacy_task(terminal=False)
        self.service._record_task_event(
            legacy,
            "preflight_failed",
            new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
            changes={
                "completed_at": self.service._timestamp(),
                "terminal_outcome": ENTITY_METADATA_NOT_DISPATCHED_OUTCOME,
            },
            result_status="failure",
        )
        expected = outcome_counts([
            legacy_dispatch_facts(self.tasks.get(legacy.task_id))
        ])
        self.assertEqual(expected["already_present_not_dispatched"], 1)
        self.service.health_summary()
        rewrite_in_place(
            self.task_path(parent), self.task_path(legacy).read_bytes()
        )

        summary = self.service.health_summary()

        execution = summary["execution_tasks"]
        self.assertEqual(
            execution["dispatch_outcome_count_basis"],
            "legacy_tasks_only_f3_unavailable",
        )
        self.assertEqual(
            summary["f3"]["dispatch_outcome_count_basis"],
            "unavailable_task_storage_error",
        )
        self.assertEqual(execution["dispatch_outcome_counts"], expected)
        self.assertEqual(
            execution["dispatch_outcome_counts"][
                "already_present_not_dispatched"
            ],
            1,
        )
        self.assertEqual(
            set(expected), set(OUTCOME_COUNT_KEYS.values())
        )

    async def test_matching_identity_reports_the_counts(self):
        """The normal half: the F3 parent is counted, basis unchanged."""

        await self.f3_parent()

        health = self.runtime.health()

        # A verified success sits under none of the outcome keys; the parent
        # was read and every key is reported.
        self.assertEqual(
            health["dispatch_outcome_counts"],
            {key: 0 for key in OUTCOME_COUNT_KEYS.values()},
        )
        self.assertEqual(
            health["dispatch_outcome_count_basis"], "f3_parent_aggregate_phase"
        )
        compact = compact_health({"governance": {"f3": health}})
        self.assertEqual(
            compact["governance"]["f3"]["dispatch_outcome_count_basis"],
            "f3_parent_aggregate_phase",
        )
        summary = self.service.health_summary()
        self.assertEqual(
            summary["execution_tasks"]["dispatch_outcome_count_basis"],
            "parent_aggregate_phase",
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
