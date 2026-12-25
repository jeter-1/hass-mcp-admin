"""HAMCP-797: a damaged recovery file never gives another task a false end.

While one task's recovery file is damaged or missing, each pass stops and new
changes stay refused. In beta.24 the pass that first met the damage could
still settle a healthy task that came before it; the step that makes stored
intents public now reads every open task first, so that pass stops too. The
healthy task then waits, as it already did in every later pass, and it settles
once the file is back.
"""

from __future__ import annotations

from ha_mcp_engineering.f3.persistence import ExecutionStorageError
from ha_mcp_engineering.errors import GovernanceError
from tests import test_f3_orphan_child_recovery as orphan

FALSE_ENDS = {"failed_pre_dispatch", "failed_post_dispatch"}
_BASE = next(
    value
    for value in vars(orphan).values()
    if isinstance(value, type)
    and "test_success_projection_failure_remains_checkpointed_for_retry"
    in vars(value)
)


class DamagedSiblingTests(_BASE):
    async def _two_children(self):
        """A healthy child under the active checkpoint, and a second one."""

        good_task, good = await self._post_intent_active_child("sibling_good")
        self._release_fixture_locks(good["child_id"])
        bad_task, bad = await self._post_intent_active_child("sibling_bad")
        children = self.runtime.children
        children.replace_active_recovery_checkpoint(
            expected=children.active_recovery_checkpoint(),
            next_checkpoint=children.active_recovery_checkpoint_for_candidates(
                (good,)
            ),
        )
        self._succeed_post_intent_child(good, diagnostic_code="sibling_evidence")
        return good_task, bad_task, bad

    async def _damaged(self, which, damage):
        good_task, bad_task, bad = await self._two_children()
        children = self.runtime.children
        path = {
            "child": children._path(bad["child_id"]),
            "manifest": children.root / f"{bad_task.task_id}.manifest.json",
        }[which]
        kept = path.read_bytes()
        if damage == "missing":
            path.unlink()
        else:
            path.write_text("{", encoding="utf-8")
        for _ in range(3):
            with self.assertRaises((ExecutionStorageError, GovernanceError)):
                await self.runtime.recover_once("periodic")
            self.assertFalse(self.runtime.readiness_state()["execution_ready"])
            for task in (good_task, bad_task):
                self.assertNotIn(self._state(task), FALSE_ENDS)
        path.write_bytes(kept)
        await self.runtime.recover_once("periodic")
        self.assertTrue(self.runtime.readiness_state()["execution_ready"])
        self.assertEqual("succeeded_verified", self._state(good_task))
        self.assertNotIn(self._state(bad_task), FALSE_ENDS)

    def _state(self, task):
        return self.service.task_repository.get(task.task_id).state.value

    async def test_damaged_child_record(self):
        await self._damaged("child", "damaged")

    async def test_missing_child_record(self):
        await self._damaged("child", "missing")

    async def test_damaged_manifest(self):
        await self._damaged("manifest", "damaged")

    async def test_missing_manifest(self):
        await self._damaged("manifest", "missing")


for _name in dir(_BASE):
    if _name.startswith("test_"):
        setattr(DamagedSiblingTests, _name, None)
del _BASE
