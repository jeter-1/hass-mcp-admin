"""HAMCP-829: the list of unfinished steps answers with a bad record in it.

One task or plan record that cannot be used used to take the whole list away,
and with it the health answer and the administrator's review page. The step now
stays in the list, with its own stored state, and nothing of it is released.

Synthetic plans, tasks and adapters only; offline.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests.test_hamcp797_missing_plan_passes import _MissingPlan  # noqa: E402
from tests.test_hamcp797_missing_plan_undo import _Undo  # noqa: E402


def corrupt(path: Path) -> None:
    path.write_text("{", encoding="utf-8")


def other_identity(path: Path) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    key = "task_id" if "task_id" in value else "plan_id"
    value[key] = uuid.uuid4().hex
    path.write_text(json.dumps(value), encoding="utf-8")


DAMAGE = {"corrupt": corrupt, "other identity": other_identity}


class UnreadableRecordListTests(_MissingPlan):
    def items(self) -> dict[str, dict]:
        return {
            item["child_id"]: item
            for item in self.runtime.reconciliation_items()
        }

    def paths(self, child_id: str) -> dict[str, Path]:
        declaration = self.runtime.children.declaration(child_id)
        return {
            "task": self.task_path(declaration["public_task_id"]),
            "plan": self.plan_path(declaration["plan_id"]),
        }

    async def sent(self) -> str:
        return (await self.sent_script())[0]

    async def finished(self) -> str:
        return (await self.finished_script())[0]

    async def check(self, make, which: str, damage: str) -> None:
        child_id = await make()
        record, rows = self.runtime.children.get(child_id), self.rows(child_id)
        DAMAGE[damage](self.paths(child_id)[which])

        item = self.items()[child_id]

        self.assertEqual(
            (record.state, record.normalized_outcome, 1),
            (item["state"], item["normalized_outcome"], item["dispatch_count"]),
        )
        self.assertEqual(rows, self.rows(child_id))
        self.assertTrue(rows)
        self.assertEqual({}, dict(self.runtime._readiness_faults))

    async def test_an_ended_step_that_no_undo_needs_is_not_listed(self):
        child_id = await self.finished()
        self.assertTrue(self.rows(child_id))
        self.assertNotIn(child_id, self.items())

    async def test_a_sent_step_with_a_corrupt_task(self):
        await self.check(self.sent, "task", "corrupt")

    async def test_a_sent_step_whose_task_file_holds_another_task(self):
        await self.check(self.sent, "task", "other identity")

    async def test_a_sent_step_with_a_corrupt_plan(self):
        await self.check(self.sent, "plan", "corrupt")

    async def test_a_damaged_task_does_not_list_a_step_that_no_undo_needs(self):
        """Its readable plan says so; the list answers and the lock stays."""

        for damage in DAMAGE:
            with self.subTest(damage=damage):
                child_id = await self.finished()
                rows = self.rows(child_id)
                DAMAGE[damage](self.paths(child_id)["task"])
                self.assertNotIn(child_id, self.items())
                self.assertEqual(rows, self.rows(child_id))
                self.assertTrue(rows)
                await self.asyncTearDown()
                await self.asyncSetUp()

    async def test_an_ended_step_with_a_lock_and_a_corrupt_plan(self):
        await self.check(self.finished, "plan", "corrupt")

    async def test_an_ended_step_with_a_lock_and_another_plan_in_the_file(self):
        await self.check(self.finished, "plan", "other identity")


class UndoStepListTests(_Undo):
    """An ended step of a marked undo may keep its locks for the undo."""

    async def ended_with_locks(self) -> str:
        source = await self.fresh()
        _result, undo = await self.rollback(source)
        await self.approve(undo)
        with patch.object(
            self.runtime.locks, "release", side_effect=lambda *_a, **_k: None
        ):
            result = await self.apply_request(undo)
        self.task_id = result["task_id"]
        (child_id,) = {item.task_id for item in self.runtime.locks.records()}
        self.assertTrue(self.runtime.children.get(child_id).terminal)
        return child_id

    async def test_it_stays_listed_with_a_damaged_task(self):
        for name, damage in DAMAGE.items():
            with self.subTest(damage=name):
                child_id = await self.ended_with_locks()
                record = self.runtime.children.get(child_id)
                rows = self.runtime.locks.records()
                damage(self.service.task_repository._path(self.task_id))

                items = {
                    item["child_id"]: item
                    for item in self.runtime.reconciliation_items()
                }

                self.assertEqual(
                    (record.state, record.normalized_outcome),
                    (
                        items[child_id]["state"],
                        items[child_id]["normalized_outcome"],
                    ),
                )
                self.assertEqual(rows, self.runtime.locks.records())
                self.assertEqual({}, dict(self.runtime._readiness_faults))


if __name__ == "__main__":
    import unittest

    unittest.main()
