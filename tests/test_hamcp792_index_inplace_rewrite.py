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

from contextlib import contextmanager
import dataclasses
import os
import stat
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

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

    @contextmanager
    def rewrite_after_read(self, path: Path, data: bytes):
        """Rewrite ``path`` in place once, right after the store reads it.

        A writer landing between the read and anything the reader does next.
        """

        load = self.tasks._load
        fired: list[bool] = []

        def read_then_rewrite(target, *args, **kwargs):
            task = load(target, *args, **kwargs)
            if Path(target) == path and not fired:
                fired.append(True)
                rewrite_in_place(path, data)
            return task

        with patch.object(
            self.tasks, "_load", side_effect=read_then_rewrite
        ):
            yield fired
        self.assertEqual(fired, [True])

    def nonterminal_ids(self) -> list[str]:
        return [
            item.task_id
            for item in self.tasks.indexed_tasks(nonterminal=True)
        ]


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
            time.sleep(0.005)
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


class RecordStampTests(LegacyTaskHarness):
    """agy r1 R774-03/04: what the stamp holds, when it is taken, and
    what a re-read row updates. (R774-06, the ``save`` stamp, is
    ``SaveStampTests``.)"""

    async def test_the_stamp_is_inode_size_mtime_and_ctime(self):
        task, _ = await self.legacy_task(terminal=True)
        path = self.task_path(task)

        self.assertEqual(self.tasks._record_stamp(path), stamp(path))
        self.assertEqual(self.tasks._entries[task.task_id].stamp, stamp(path))

    async def test_an_inode_only_change_is_read_again(self):
        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)
        rewrite_in_place(path, preflight)
        current = stamp(path)
        entry = self.tasks._entries[task.task_id]
        # Size, mtime and ctime match the file; only the inode differs.
        self.tasks._entries[task.task_id] = dataclasses.replace(
            entry, stamp=(current[0] + 1,) + current[1:]
        )

        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_no_stamp_means_read_again_never_trust(self):
        """Ruling (a): a None stamp is re-read on the next call."""

        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)
        rewrite_in_place(path, preflight)
        entry = self.tasks._entries[task.task_id]
        self.tasks._entries[task.task_id] = dataclasses.replace(
            entry, stamp=None
        )

        with patch.object(self.tasks, "_record_stamp", return_value=None):
            returned = self.nonterminal_ids()

        self.assertEqual(returned, [task.task_id])

    async def test_indexed_tasks_stamps_before_it_reads(self):
        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)
        terminal = path.read_bytes()
        self.assertNotEqual(len(preflight), len(terminal) + 1)
        # Still terminal, but the stamp moved, so the row is read again.
        rewrite_in_place(path, terminal + b" ")

        with self.rewrite_after_read(path, preflight):
            self.assertEqual(self.nonterminal_ids(), [])

        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_rebuild_stamps_before_it_reads(self):
        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)

        with self.rewrite_after_read(path, preflight):
            self.tasks.rebuild_navigation_index()

        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_an_unpublished_health_collection_stamps_before_it_reads(
        self,
    ):
        """The collection does not publish; the next call reads again."""

        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)

        with self.rewrite_after_read(path, preflight):
            await self.tasks.collect_health(
                checkpoint=lambda: None, watch=lambda _path: None
            )

        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_published_health_collection_stamps_before_it_reads(self):
        """The stamp is not compared, so force the collection to publish."""

        task, preflight = await self.legacy_task(terminal=True)
        path = self.task_path(task)
        entry = self.tasks._entries[task.task_id]
        self.tasks._entries[task.task_id] = dataclasses.replace(
            entry, event_count=entry.event_count + 1
        )
        rebuilds = self.tasks.index_rebuild_count

        with self.rewrite_after_read(path, preflight):
            await self.tasks.collect_health(
                checkpoint=lambda: None, watch=lambda _path: None
            )

        self.assertEqual(self.tasks.index_rebuild_count, rebuilds + 1)
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_revived_row_updates_the_whole_index(self):
        """R774-04: not only the row; the active sets and counters too."""

        task, preflight = await self.legacy_task(terminal=True)
        rewrite_in_place(self.task_path(task), preflight)
        tasks = self.tasks
        generation = tasks.generation
        invalidations = tasks.index_invalidation_count
        active = tasks._legacy_active_task_count

        self.assertEqual(self.nonterminal_ids(), [task.task_id])

        self.assertEqual(tasks.generation, generation + 1)
        self.assertEqual(tasks.index_invalidation_count, invalidations + 1)
        self.assertEqual(tasks._legacy_active_task_count, active + 1)
        self.assertFalse(tasks._navigation_index_stale())
        self.assertIn(task.task_id, tasks.nonterminal_task_ids())


class SaveStampTests(LegacyTaskHarness):
    """agy r1 R774-06: ``save`` stamps the file it wrote, not a later one."""

    def fail_pre_dispatch(self, task):
        self.service._record_task_event(
            task,
            "preflight_failed",
            new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
            changes={"completed_at": self.service._timestamp()},
            result_status="failure",
        )

    def after_replace(self, action):
        def hook(stage: str) -> None:
            if stage == "after_task_replace":
                action()

        self.tasks._fault_hook = hook
        self.addCleanup(setattr, self.tasks, "_fault_hook", None)

    async def test_an_in_place_rewrite_after_the_replace_is_seen(self):
        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        self.after_replace(lambda: rewrite_in_place(path, preflight))

        self.fail_pre_dispatch(task)

        self.assertTrue(self.tasks._entries[task.task_id].terminal)
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_same_name_replace_after_the_replace_is_seen(self):
        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        other = path.with_name(path.name + ".other")

        def replace() -> None:
            other.write_bytes(preflight)
            os.replace(other, path)

        self.after_replace(replace)

        self.fail_pre_dispatch(task)

        self.assertFalse(self.tasks._navigation_index_stale())
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_write_before_the_stamp_leaves_no_stamp(self):
        """The file at the path is not the one written: no stamp is kept."""

        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        replace = os.replace

        def replace_then_rewrite(source, target, *args, **kwargs):
            replace(source, target, *args, **kwargs)
            if Path(target) == path:
                rewrite_in_place(path, preflight)

        with patch(
            "ha_mcp_engineering.governance.task_storage.os.replace",
            side_effect=replace_then_rewrite,
        ):
            self.fail_pre_dispatch(task)

        self.assertIsNone(self.tasks._entries[task.task_id].stamp)
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    @contextmanager
    def after_the_replace(self, action):
        """Run ``action`` once, between ``save``'s replace and its stamp."""

        path_of = {}
        replace = os.replace
        fired: list[bool] = []

        def replace_then_act(source, target, *args, **kwargs):
            replace(source, target, *args, **kwargs)
            if Path(target) == path_of.get("path") and not fired:
                fired.append(True)
                action(Path(target), os.stat(target))

        with patch(
            "ha_mcp_engineering.governance.task_storage.os.replace",
            side_effect=replace_then_act,
        ):
            yield path_of
        self.assertEqual(fired, [True])

    async def assert_unstamped_and_seen(self, action, *, fstat_fails=False):
        """agy r2 R774-11: each field of the written file's stat is checked.

        ``action`` changes the file at the path after ``os.replace`` and
        before the stamp; the stamp must then be ``None`` and the next call
        must read the record again.
        """

        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        fstat = os.fstat
        armed: list[bool] = []

        def hook(stage: str) -> None:
            if stage == "before_task_write" and fstat_fails:
                armed.append(True)

        def fstat_once(fd):
            if armed:
                armed.clear()
                raise OSError("synthetic fstat failure")
            return fstat(fd)

        self.tasks._fault_hook = hook
        self.addCleanup(setattr, self.tasks, "_fault_hook", None)
        failures = self.tasks.write_failures
        with self.after_the_replace(
            lambda target, written: action(target, written, preflight)
        ) as path_of, patch(
            "ha_mcp_engineering.governance.task_storage.os.fstat",
            side_effect=fstat_once,
        ):
            path_of["path"] = path
            self.fail_pre_dispatch(task)

        self.assertEqual(self.tasks.write_failures, failures)
        self.assertTrue(self.tasks._entries[task.task_id].terminal)
        self.assertIsNone(self.tasks._entries[task.task_id].stamp)
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    def padded(self, preflight: bytes, written: os.stat_result) -> bytes:
        self.assertLessEqual(len(preflight), written.st_size)
        return preflight.ljust(written.st_size)

    async def test_a_same_size_same_mtime_replace_is_not_stamped(self):
        """Only the inode differs (``S3``)."""

        def replace(target, written, preflight):
            other = target.with_name(target.name + ".other")
            other.write_bytes(self.padded(preflight, written))
            os.utime(other, ns=(written.st_atime_ns, written.st_mtime_ns))
            os.replace(other, target)
            after = os.stat(target)
            self.assertNotEqual(after.st_ino, written.st_ino)
            self.assertEqual(
                (after.st_size, after.st_mtime_ns),
                (written.st_size, written.st_mtime_ns),
            )

        await self.assert_unstamped_and_seen(replace)

    async def test_a_resized_rewrite_with_the_old_mtime_is_not_stamped(self):
        """Only the size differs (``S4``)."""

        def rewrite(target, written, preflight):
            self.assertNotEqual(len(preflight), written.st_size)
            rewrite_in_place(target, preflight)
            os.utime(target, ns=(written.st_atime_ns, written.st_mtime_ns))
            after = os.stat(target)
            self.assertEqual(
                (after.st_ino, after.st_mtime_ns),
                (written.st_ino, written.st_mtime_ns),
            )

        await self.assert_unstamped_and_seen(rewrite)

    async def test_a_same_size_rewrite_with_a_new_mtime_is_not_stamped(self):
        """Only the mtime differs (``S5``)."""

        def rewrite(target, written, preflight):
            rewrite_in_place(target, self.padded(preflight, written))
            later = written.st_mtime_ns + 1_000_000_000
            os.utime(target, ns=(later, later))
            after = os.stat(target)
            self.assertEqual(
                (after.st_ino, after.st_size),
                (written.st_ino, written.st_size),
            )
            self.assertNotEqual(after.st_mtime_ns, written.st_mtime_ns)

        await self.assert_unstamped_and_seen(rewrite)

    async def test_no_written_stat_means_no_stamp(self):
        """``fstat`` fails: the save succeeds unstamped (``S6``, ``S12``)."""

        def rewrite(target, written, preflight):
            rewrite_in_place(target, preflight)

        await self.assert_unstamped_and_seen(rewrite, fstat_fails=True)

    async def test_a_failed_stat_after_the_replace_leaves_no_stamp(self):
        """agy r2 R774-13 (``S10``): the write stands; only the stamp is lost.
        """

        task, _ = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        stat = os.stat
        armed: list[bool] = []

        def stat_fails_once(target, *args, **kwargs):
            if armed and Path(target) == path:
                armed.clear()
                raise OSError("synthetic stat failure")
            return stat(target, *args, **kwargs)

        failures = self.tasks.write_failures
        with self.after_the_replace(
            lambda target, written: armed.append(True)
        ) as path_of, patch(
            "ha_mcp_engineering.governance.task_storage.os.stat",
            side_effect=stat_fails_once,
        ):
            path_of["path"] = path
            self.fail_pre_dispatch(task)

        self.assertEqual(armed, [])
        self.assertEqual(self.tasks.write_failures, failures)
        entry = self.tasks._entries[task.task_id]
        self.assertTrue(entry.terminal)
        self.assertIsNone(entry.stamp)
        self.assertEqual(
            self.tasks.get(task.task_id).state,
            ExecutionTaskState.FAILED_PRE_DISPATCH,
        )

    def same_size_same_mtime_rewrite(self, path: Path, data: bytes) -> None:
        """Rewrite ``path`` keeping inode, size and mtime; only ctime moves.

        Waiting for the filesystem clock to move is a precondition, not a
        timing assertion.
        """

        before = os.stat(path)
        self.assertLessEqual(len(data), before.st_size)
        rewrite_in_place(path, data.ljust(before.st_size))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        for _ in range(200):
            if os.stat(path).st_ctime_ns != before.st_ctime_ns:
                break
            time.sleep(0.005)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = os.stat(path)
        self.assertEqual(
            (after.st_ino, after.st_size, after.st_mtime_ns),
            (before.st_ino, before.st_size, before.st_mtime_ns),
        )
        self.assertNotEqual(after.st_ctime_ns, before.st_ctime_ns)

    async def test_a_ctime_only_rewrite_after_the_hook_is_seen(self):
        """agy r2 R774-12 (``S2b``): the stamp is taken before the hook."""

        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        self.after_replace(
            lambda: self.same_size_same_mtime_rewrite(path, preflight)
        )

        self.fail_pre_dispatch(task)

        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_a_ctime_only_rewrite_during_the_directory_sync_is_seen(
        self,
    ):
        """agy r2 R774-12 (``S2a``): the stamp is taken before the sync."""

        task, preflight = await self.legacy_task(terminal=False)
        path = self.task_path(task)
        fsync = os.fsync
        armed: list[bool] = []
        fired: list[bool] = []

        def fsync_after_rewrite(fd):
            if armed and stat.S_ISDIR(os.fstat(fd).st_mode):
                armed.clear()
                fired.append(True)
                self.same_size_same_mtime_rewrite(path, preflight)
            return fsync(fd)

        with self.after_the_replace(
            lambda target, written: armed.append(True)
        ) as path_of, patch(
            "ha_mcp_engineering.governance.task_storage.os.fsync",
            side_effect=fsync_after_rewrite,
        ):
            path_of["path"] = path
            self.fail_pre_dispatch(task)

        self.assertEqual(fired, [True])
        self.assertEqual(self.nonterminal_ids(), [task.task_id])

    async def test_an_undisturbed_save_keeps_its_stamp(self):
        """The normal half: the stamp is the written file's, no re-read."""

        task, _ = await self.legacy_task(terminal=False)
        path = self.task_path(task)

        self.fail_pre_dispatch(task)

        self.assertEqual(self.tasks._entries[task.task_id].stamp, stamp(path))
        reads = self.tasks.records_deserialized
        self.assertEqual(self.nonterminal_ids(), [])
        self.assertEqual(self.tasks.records_deserialized, reads)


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
