"""HAMCP-797 (F-A): input_select has an undo, so its child is held."""

from __future__ import annotations

from datetime import timedelta
import unittest

from tests import test_hamcp271_stranded_children as stranded


class _Select(stranded.InputSelectFamilyTests):
    """The input_select fixture without its tests."""


for _name in dir(_Select):
    if _name.startswith("test_"):
        setattr(_Select, _name, None)


class SelectWithoutPlanTests(_Select):
    async def test_it_settles_without_a_read_and_its_target_is_held(self):
        task_id = await self._dispatch_observing(failed_reads=50)
        child_id, parent = await self._strand(task_id)
        (path,) = (self.root / "plans").rglob(f"{parent.plan_id}.json")
        path.unlink()
        before = self.reads_after_send, len(self.sent())
        self.clock[0] += timedelta(seconds=301)
        await self.runtime.recover_once("periodic")
        self.assertEqual(before, (self.reads_after_send, len(self.sent())))
        child = self.runtime.children.get(child_id)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertIn("terminal_parent_unverified", str(child.to_dict()))
        held = [
            item
            for item in self.runtime.locks.records()
            if item.task_id == child_id
        ]
        declaration = self.runtime.children.declaration(child_id)
        self.assertEqual(
            set(declaration["selective_hold_keys"]), {item.key for item in held}
        )
        self.assertTrue(all(item.conflict_hold for item in held))


if __name__ == "__main__":
    unittest.main()
