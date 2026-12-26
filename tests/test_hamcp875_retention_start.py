"""HAMCP-875: a start whose retention removes an aged task must succeed.

Retention ran while the governance service was built; since HAMCP-879 it is the
last step of the start, before the server opens. Removing a finished task moved
the task store's directory token, the store never refreshed it, and the health
build of the same start then saw a new generation and stopped with a storage
error. Only the next start worked. The store may certify its own removal, but
never a change that another writer made and it did not read.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import test_f3_runtime_integration as integration
from tests.test_execution_tasks import BASE_TIME, make_task, timestamp
from tests.test_readonly_upstream_gateway import settings

from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient
from ha_mcp_engineering.governance.runtime import GovernanceRuntime
from ha_mcp_engineering.governance.task_models import ExecutionTaskState
from ha_mcp_engineering.governance.task_storage import (
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)

LATER = BASE_TIME + timedelta(days=91)


class RetentionStartTests(integration._OperationalActivationBase):
    asyncSetUp = integration.F3OperationalActivationTests.asyncSetUp

    async def finished_task(self):
        plan = await self._grant(
            await self.service.create_reload_plan(reload_target="automation")
        )
        result = await self.service.apply(plan["plan_id"], plan["plan_hash"])
        self.assertEqual("succeeded_verified", result["task_state"])
        return result["task_id"]

    def start(self, retention_days):
        root = Path(self.temp.name)
        configured = dataclasses.replace(
            settings(),
            audit_path=str(root / "audit.jsonl"),
            governance_path=str(root / "plans"),
            governance_retention_days=retention_days,
        )
        runtime = GovernanceRuntime()
        runtime.configure(
            configured,
            AuditLogger(configured.audit_path, "synthetic-audit"),
            HomeAssistantRestClient(configured),
            object(),
            core_runtime=None,
        )
        self.assertIsNone(runtime.storage_error)
        return runtime.service

    # The fixture clock is fixed in the past; ``configure`` uses the real one.

    async def test_the_start_that_removes_a_task_succeeds(self):
        removed = [await self.finished_task(), await self.finished_task()]
        service = self.start(retention_days=1)
        service.run_retention_cleanup()
        # The full build, as in the constructor: no other read comes first.
        health = service._build_health_summary(include_provider_health=False)
        self.assertEqual(0, health["execution_tasks"]["record_count"])
        for task_id in removed:
            self.assertIsNone(service.task_repository.get(task_id))

    async def test_a_start_with_nothing_to_remove_succeeds(self):
        """Control: the same store starts when retention removes nothing."""

        self.clock.value = datetime.now(timezone.utc)
        task_id = await self.finished_task()
        service = self.start(retention_days=90)
        service.run_retention_cleanup()
        service.health_summary()
        self.assertIsNotNone(service.task_repository.get(task_id))


class CountingLock:
    """The store's lock, telling one uninterrupted hold from two."""

    def __init__(self, lock):
        self.lock, self.depth, self.holds = lock, 0, 0

    def __enter__(self):
        self.lock.acquire()
        self.holds += self.depth == 0
        self.depth += 1
        return self

    def __exit__(self, *_error):
        self.depth -= 1
        self.lock.release()

    def hold(self):
        return self.holds if self.depth else None


class RetentionTokenTests(unittest.TestCase):
    """What the store may call current after its own removal."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = scratch.name
        self.writer = ExecutionTaskRepository(self.root)
        self.keys = 0
        self.aged = self.saved(finished=True)
        self.open = self.saved(finished=False)
        # Directory times are coarse: a fast write could share the time the
        # index was built at. An older time makes every later change show.
        directory = Path(self.writer.root)
        earlier = directory.stat().st_mtime_ns - 1_000_000_000
        os.utime(directory, ns=(earlier, earlier))
        self.store = ExecutionTaskRepository(self.root, retention_days=90)
        self.assertEqual(
            (self.open.task_id,), self.store.nonterminal_task_ids()
        )

    def task(self):
        self.keys += 1
        key = f"{self.keys:064x}"
        task = make_task()
        task.idempotency_key = key
        task.events[0].changes["idempotency_key"] = key
        return task

    @staticmethod
    def finish(task):
        task.append_event(
            "task_cancelled_pre_dispatch",
            timestamp(1),
            new_state=ExecutionTaskState.CANCELLED_PRE_DISPATCH,
            changes={
                "completed_at": timestamp(1),
                "terminal_outcome": "cancelled_pre_dispatch",
            },
        )

    def saved(self, *, finished):
        task = self.task()
        self.writer.save(task)
        if finished:
            self.finish(task)
            self.writer.save(task)
        return task

    def clean(self):
        self.assertEqual(1, self.store.cleanup(now=LATER))
        self.assertEqual([], list(Path(self.store.root).glob(
            f"*.{self.aged.task_id}.json"
        )))

    def test_an_own_removal_leaves_the_index_current(self):
        rebuilds = self.store.index_rebuild_count
        self.clean()
        self.assertFalse(self.store._navigation_index_stale())
        self.assertEqual((self.open.task_id,), self.store.nonterminal_task_ids())
        self.assertEqual(rebuilds, self.store.index_rebuild_count)

    def assert_rebuilds_to(self, *task_ids):
        rebuilds = self.store.index_rebuild_count
        self.assertEqual(
            set(task_ids), set(self.store.nonterminal_task_ids())
        )
        self.assertEqual(rebuilds + 1, self.store.index_rebuild_count)

    def test_a_record_added_before_the_removal_is_read(self):
        added = self.saved(finished=False)
        self.clean()
        self.assert_rebuilds_to(self.open.task_id, added.task_id)

    def test_a_record_added_during_the_removal_is_read(self):
        """Between the token check and the refresh: the names still tell."""

        added, remove = [], self.store._remove_entry

        def another_writer(task_id):
            added.append(self.saved(finished=False).task_id)
            remove(task_id)

        with patch.object(self.store, "_remove_entry", another_writer):
            self.clean()
        self.assertEqual(1, len(added))
        self.assert_rebuilds_to(self.open.task_id, *added)

    def test_a_record_replaced_before_the_removal_is_read(self):
        """The names are the same, so only the token check can tell."""

        self.finish(self.open)
        self.writer.save(self.open)
        self.clean()
        self.assert_rebuilds_to()

    def test_the_token_is_not_refreshed_when_it_cannot_be_read(self):
        """Retention still completes; the next read rebuilds the index."""

        for failing in (1, 2):
            with self.subTest(failing=failing):
                self.setUp()
                calls, token = [0], self.store._directory_token

                def unreadable():
                    calls[0] += 1
                    if calls[0] == failing:
                        raise ExecutionTaskStorageError("synthetic")
                    return token()

                with patch.object(self.store, "_directory_token", unreadable):
                    self.clean()
                self.assert_rebuilds_to(self.open.task_id)

    def test_an_unreadable_token_is_stale_even_when_the_times_did_not_move(self):
        """Directory times are coarse: a removal need not change the token."""

        for failing in (1, 2):
            with self.subTest(failing=failing):
                self.setUp()
                same, calls = self.store._observed_directory_token, [0]

                def coarse():
                    calls[0] += 1
                    if calls[0] == failing:
                        raise ExecutionTaskStorageError("synthetic")
                    return same

                with patch.object(self.store, "_directory_token", coarse):
                    self.clean()
                    self.assertEqual(failing, calls[0])
                    self.assertTrue(self.store._navigation_index_stale())
                    self.assert_rebuilds_to(self.open.task_id)

    def test_a_removal_that_fails_keeps_the_record_listed(self):
        """The index is untouched, so the same start does not see it change."""

        def index():
            return (
                self.store.generation,
                self.store.index_update_count,
                self.store.index_rebuild_count,
                set(self.store._entries),
            )

        before = index()
        self.assertIn(self.aged.task_id, before[-1])
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertEqual(0, self.store.cleanup(now=LATER))
        self.assertEqual(1, self.store.write_failures)
        self.assertFalse(self.store._navigation_index_stale())
        self.assertEqual(before, index())
        self.assertIsNotNone(self.store.get(self.aged.task_id))
        self.assertEqual(before, index())
        self.assertEqual(2, len(self.store.list()))

    def test_the_removal_is_one_hold_of_the_store_lock(self):
        """Another thread cannot write between the check and the refresh."""

        lock, seen = CountingLock(self.store._lock), []

        def watched(name, wrapped):
            def step(*args, **kwargs):
                seen.append((name, lock.hold()))
                return wrapped(*args, **kwargs)

            return step

        store = self.store
        with (
            patch.object(store, "_lock", lock),
            patch.object(
                store,
                "_directory_token",
                watched("token", store._directory_token),
            ),
            patch.object(Path, "unlink", watched("unlink", Path.unlink)),
            patch.object(
                store, "_remove_entry", watched("entry", store._remove_entry)
            ),
        ):
            self.clean()
        self.assertEqual(
            ["token", "unlink", "entry", "token"], [name for name, _ in seen]
        )
        holds = {hold for _, hold in seen}
        self.assertEqual(1, len(holds), seen)
        self.assertNotIn(None, holds)


if __name__ == "__main__":
    unittest.main()
