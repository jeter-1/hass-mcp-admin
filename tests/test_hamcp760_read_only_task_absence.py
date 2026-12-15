"""HAMCP-760 (Codex M4 on the HAMCP-738 D1b design): read-only reads never
rebuild task navigation or quarantine a task record.

A terminal non-execution plan profile is valid only while its plan owns no
execution task. Checking that absence through ``get_for_plan`` rebuilds a
stale task navigation index, and the rebuild quarantines any corrupt task
file it meets. The stuck-record list and the record inspection view are
read-only, so they must establish absence without either side effect, and
must never report absence when the evidence is unreadable.

Fixtures: the exact-writer terminal plans of
``tests/test_terminal_history_projection.py`` (their provenance is pinned
there), plus synthetic damaged task files written here, each named where it
is made. Offline; no Home Assistant entry point is reached.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.historical_policy import (  # noqa: E402
    terminal_nonexecution_projection_match,
)
from ha_mcp_engineering.governance.models import ChangePlan  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from tests import test_beta34_historical_policy_projection as historical_tests  # noqa: E402
from tests.test_hamcp253_round1_corrections import (  # noqa: E402
    make_cold,
    plan_navigation,
    task_navigation,
    tree,
)
from tests.test_terminal_history_projection import NAMES, raw, value  # noqa: E402

UNRELATED_PLAN = "c" * 32
UNRELATED_TASK = "d" * 32
OWN_TASK = "e" * 32


class ReadOnlyTaskAbsenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "plans"
        self.plan_ids = []
        for name in NAMES:
            data = value(name)
            directory = (
                self.root / "operational-administration-v3"
                if name == "expired_helper" else self.root
            )
            directory.mkdir(parents=True, exist_ok=True)
            (directory / (data["plan_id"] + ".json")).write_bytes(raw(name))
            self.plan_ids.append(data["plan_id"])
        self.gateway = historical_tests._NoWriteGateway()
        self.service = ChangeGovernanceService(
            ChangePlanRepository(self.root), self.gateway,
            now=lambda: datetime(2026, 9, 22, tzinfo=timezone.utc),
        )
        self.tasks = self.service.task_repository
        self.tasks.root.mkdir(parents=True, exist_ok=True)
        # Warm: one ordinary list builds the projection and task indexes.
        self.assertEqual(self.service.list_plans(limit=10)["count"], 3)
        self.tasks.rebuild_navigation_index()
        # The profile this defect needs: the absence check runs for it.
        self.profiled = [
            plan_id for plan_id in self.plan_ids
            if terminal_nonexecution_projection_match(
                ChangePlan.from_dict(json.loads(self.stored(plan_id))),
                sensitive_values=self.service.sensitive_values,
            ) is not None
        ]
        self.assertTrue(self.profiled)

    def stored(self, plan_id: str) -> bytes:
        (path,) = [
            path for path in self.root.rglob(f"{plan_id}.json")
            if path.is_file()
        ]
        return path.read_bytes()

    def corrupt(self, plan_id: str, task_id: str) -> Path:
        # Provenance: a task file in canonical form whose payload no longer
        # decodes as JSON, written after the index was built.
        path = self.tasks.root / f"{plan_id}.{task_id}.json"
        path.write_text("{not json", encoding="utf-8")
        return path

    def invalidate_context(self) -> None:
        # A plan navigation rebuild since the projection pass: the stuck
        # list then reads every stored plan instead of the index.
        self.service.repository.rebuild_navigation_index()

    async def read_everything(self) -> tuple[dict, list]:
        """Every read-only read that reaches the absence check, on and off
        the loop. Returns the inspection views by plan identifier and the
        error codes the stuck-record lists raised."""

        views = {}
        for plan_id in self.plan_ids:
            views[plan_id] = self.service.inspect_governance_record(
                record_kind="change_plan", record_id=plan_id
            )
            off_loop = await asyncio.to_thread(
                self.service.inspect_governance_record,
                record_kind="change_plan", record_id=plan_id,
            )
            self.assertEqual(off_loop, views[plan_id])
        stuck_errors = []
        for read in (
            self.service.stuck_governance_records,
            lambda: asyncio.to_thread(self.service.stuck_governance_records),
        ):
            try:
                result = read()
                if asyncio.iscoroutine(result):
                    await result
            except GovernanceError as exc:
                stuck_errors.append(exc.code)
        return views, stuck_errors

    async def assert_read_only(self, *, expect_storage_error: str = "") -> dict:
        before = tree(self.root)
        tasks_before = task_navigation(self.tasks)
        plans_before = plan_navigation(self.service.repository)
        counters = (
            self.tasks.corruption_count, self.tasks.quarantine_generation,
            dict(self.tasks.quarantine_outcomes),
        )
        for _ in range(2):
            views, stuck_errors = await self.read_everything()
            # Today's failure behaviour is kept: a stuck list that meets
            # unreadable ownership evidence fails as a storage error.
            self.assertTrue(set(stuck_errors) <= (
                {ErrorCode.EXECUTION_TASK_STORAGE_ERROR}
                if expect_storage_error else set()
            ), stuck_errors)
        self.assertEqual(tree(self.root), before)
        self.assertEqual(list(self.tasks.quarantine.glob("*")), [])
        self.assertEqual(task_navigation(self.tasks), tasks_before)
        self.assertEqual(plan_navigation(self.service.repository), plans_before)
        self.assertEqual(
            (self.tasks.corruption_count, self.tasks.quarantine_generation,
             dict(self.tasks.quarantine_outcomes)),
            counters,
        )
        self.assertEqual(self.gateway.calls, [])
        for plan_id, view in views.items():
            self.assertIs(view["readable"], True, plan_id)
            failure = json.dumps(view, sort_keys=True, default=str)
            if plan_id == expect_storage_error:
                # Unreadable ownership evidence is never read as absence.
                self.assertIn(ErrorCode.EXECUTION_TASK_STORAGE_ERROR.value, failure)
            else:
                self.assertNotIn(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR.value, failure, plan_id
                )
        return views

    async def test_records_terminal_profile_never_rebuilds_task_navigation(self):
        self.corrupt(UNRELATED_PLAN, UNRELATED_TASK)
        self.assertTrue(self.tasks._navigation_index_stale())
        await self.assert_read_only()

    async def test_cold_task_index(self):
        self.corrupt(UNRELATED_PLAN, UNRELATED_TASK)
        make_cold(self.tasks)
        await self.assert_read_only()

    async def test_context_invalidated_plan_index(self):
        self.corrupt(UNRELATED_PLAN, UNRELATED_TASK)
        self.invalidate_context()
        await self.assert_read_only()

    async def test_corrupt_own_task_is_a_storage_error_not_absence(self):
        plan_id = self.profiled[0]
        path = self.corrupt(plan_id, OWN_TASK)
        for name, prepare in (
            ("warm", lambda: None),
            ("cold", lambda: make_cold(self.tasks)),
            ("context invalidated", self.invalidate_context),
        ):
            with self.subTest(index=name):
                prepare()
                await self.assert_read_only(expect_storage_error=plan_id)
                self.assertTrue(path.exists())

    def assert_plan_read_is_a_storage_error(self, plan_id: str) -> None:
        before = tree(self.root)
        tasks_before = task_navigation(self.tasks)
        with self.assertRaises(GovernanceError) as raised:
            self.service.get_plan(plan_id)
        self.assertEqual(raised.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self.assertEqual(tree(self.root), before)
        self.assertEqual(task_navigation(self.tasks), tasks_before)

    async def test_plan_read_of_a_corrupt_own_task_is_a_storage_error(self):
        # The plan read takes the absence check's default: inspection.
        plan_id = self.profiled[0]
        path = self.corrupt(plan_id, OWN_TASK)
        self.assertTrue(self.tasks._navigation_index_stale())
        self.assert_plan_read_is_a_storage_error(plan_id)
        self.assertTrue(path.exists())
        self.assertEqual(list(self.tasks.quarantine.glob("*")), [])

    def test_a_quarantined_own_task_is_never_absence_on_inspection(self):
        plan_id = self.profiled[0]
        # Provenance: the quarantine name ``_quarantine`` gives a damaged
        # task file, ``{plan}.{task}.{epoch}.corrupt``; no stored task file
        # names the plan, so only the quarantine glob sees the ownership.
        self.tasks.quarantine.mkdir(parents=True, exist_ok=True)
        held = self.tasks.quarantine / f"{plan_id}.{OWN_TASK}.1785585600.corrupt"
        held.write_text("{not json", encoding="utf-8")
        self.assertEqual(list(self.tasks.root.glob(f"{plan_id}.*.json")), [])
        before = tree(self.root)
        tasks_before = task_navigation(self.tasks)
        with self.assertRaises(ExecutionTaskStorageError):
            self.tasks.plan_task_for_inspection(plan_id)
        self.assertEqual(tree(self.root), before)
        self.assertEqual(task_navigation(self.tasks), tasks_before)

    async def test_ordinary_list_still_repairs_navigation(self):
        # Negative reachability of the change: the ordinary (non-inspection)
        # read path keeps its repair, and quarantine, of a corrupt record.
        path = self.corrupt(UNRELATED_PLAN, UNRELATED_TASK)
        self.tasks.get_for_plan(self.profiled[0])
        self.assertFalse(path.exists())
        self.assertEqual(len(list(self.tasks.quarantine.glob("*.corrupt"))), 1)

    def assert_the_writer_repairs(self, write) -> None:
        # Negative reachability of HAMCP-760: only read-only callers take the
        # inspection read. A projection-index writer keeps today's
        # navigating lookup, which rebuilds a stale task index and
        # quarantines the corrupt record it meets.
        path = self.corrupt(UNRELATED_PLAN, UNRELATED_TASK)
        self.assertTrue(self.tasks._navigation_index_stale())
        quarantined = len(list(self.tasks.quarantine.glob("*.corrupt")))
        write()
        self.assertFalse(path.exists())
        self.assertEqual(
            len(list(self.tasks.quarantine.glob("*.corrupt"))), quarantined + 1
        )
        self.assertFalse(self.tasks._navigation_index_stale())

    def test_the_per_plan_projection_writer_keeps_the_repairing_read(self):
        plan = ChangePlan.from_dict(json.loads(self.stored(self.profiled[0])))
        self.assert_the_writer_repairs(
            lambda: self.service._update_projection_failure_index(plan)
        )
        self.assertNotIn(plan.plan_id, self.service._projection_failure_index)

    def test_the_projection_index_rebuild_keeps_the_repairing_read(self):
        self.assert_the_writer_repairs(
            self.service._rebuild_projection_failure_index
        )
        for plan_id in self.profiled:
            self.assertNotIn(plan_id, self.service._projection_failure_index)


if __name__ == "__main__":
    unittest.main()
