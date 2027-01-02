"""Cooperative deep health using real writers and disposable synthetic history."""
from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from tests import test_f3_orphan_child_recovery as fixtures
from tests import test_hamcp135_governed_rollback as inverse_fixtures
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.f3_runtime.health_scan import HealthScanFence
from ha_mcp_engineering.f3_runtime import repository as child_storage
from ha_mcp_engineering.f3_runtime import runtime as runtime_module
from ha_mcp_engineering.governance import task_storage as task_storage_module
from ha_mcp_engineering.governance.task_storage import (
    ExecutionTaskStorageError,
    _TASK_NAVIGATION_FIELDS,
)
from support import loop_turns


def without_inventory(test, actual, expected, status):
    """Both answers without the HAMCP-797 inventory, after checking it.

    Only the complete asynchronous walk can say what a downgrade would lose;
    the synchronous answer always says ``not_checked``.
    """
    expected, actual = dict(expected), dict(actual)
    test.assertEqual({"status": "not_checked"}, expected.pop("downgrade_inventory"))
    test.assertEqual(status, actual.pop("downgrade_inventory")["status"])
    return actual, expected


class ChildCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.OrphanChildRecoveryTests()
        await self.fixture.asyncSetUp()
        self.runtime = self.fixture.runtime
        self.children = self.runtime.children

    async def asyncTearDown(self):
        await self.fixture.asyncTearDown()
        self.fixture.doCleanups()

    def fence(self):
        return HealthScanFence(((ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                                lambda: HealthScanFence.stamp(self.children.root)),))

    async def test_reads_each_parent_envelope_and_manifest_once_and_yields_throughout(self):
        # HAMCP-784: loop-turn numbers replace the former heartbeat ticks and
        # its wall, thread-CPU and GC measurement. Every asyncio callback is a
        # new turn, so each record read landing in a strictly later turn than
        # the one before proves the scan gives up the loop between reads, on
        # any host. SleepGuard records any time.sleep on the loop thread.
        self.fixture._populate_terminal_history(task_count=200, declarations_per_task=3)
        parents = self.fixture.service.task_repository
        before_parents = parents.records_deserialized
        counts = Counter()
        boundary_turns = []
        turns = loop_turns.LoopTurns()
        original = Path.read_text
        def read(path, *args, **kwargs):
            if path.parent in {self.children.root, parents.root} and path.suffix == '.json':
                counts[path.name] += 1
                boundary_turns.append(turns.turns)
            return original(path, *args, **kwargs)
        # HAMCP-097: parent envelopes are read through the fstat-bound reader
        # so their bytes carry a proof; count those reads at the same boundary.
        original_bound = task_storage_module._read_record_text
        def read_bound(path):
            if path.parent == parents.root and path.suffix == '.json':
                counts[path.name] += 1
                boundary_turns.append(turns.turns)
            return original_bound(path)
        with loop_turns.SleepGuard() as guard, turns, \
                patch.object(Path, 'read_text', read), \
                patch.object(task_storage_module, '_read_record_text', read_bound):
            summary = await self.fixture.service.async_health_summary()
            data = summary["f3"]
        self.assertEqual(data['nonterminal_execution_count'], 0)
        self.assertEqual(parents.records_deserialized - before_parents, 200)
        self.assertEqual(set(counts.values()), {1})
        self.assertEqual(sum(counts.values()), 1000)
        self.assertTrue(all(right > left for left, right in zip(boundary_turns, boundary_turns[1:])))
        self.assertEqual(guard.calls, [])
        self.assertFalse(any(call[0] == 'write' for call in self.fixture.gateway.calls))

    async def test_manifest_authority_check_yields_between_manifests(self):
        # HAMCP-784: this loop reads no file, so the read-turn test above does
        # not see it. One manifest's declarations run in any one loop turn.
        self.fixture._populate_terminal_history(task_count=12, declarations_per_task=3)
        source = Path(child_storage.__file__).read_text().split("\n")
        lines = [number for number, text in enumerate(source, 1)
                 if 'envelope["declaration"] != declaration:' in text]
        self.assertEqual(len(lines), 1)
        with loop_turns.LoopTurns(child_storage) as turns:
            await self.children.collect_health(self.fence())
        hits = turns.counts(child_storage, "ChildExecutionRepository.collect_health", lines[0])
        per_turn = Counter()
        for (turn, _), count in hits.items():
            per_turn[turn] += count
        self.assertEqual(sum(per_turn.values()), 36)
        self.assertEqual(max(per_turn.values()), 3)

    async def test_every_history_health_loop_yields_once_per_item(self):
        # HAMCP-784: counted, not timed. A loop that stops yielding changes
        # its function's count.
        tasks, declarations = 3, 2
        self.fixture._populate_terminal_history(
            task_count=tasks, declarations_per_task=declarations)
        service = self.fixture.service
        records = len(os.listdir(service.task_repository.root))
        yields = Counter()
        real_sleep, real_hop = asyncio.sleep, runtime_module.yield_to_due_work

        def caller():
            code = sys._getframe(2).f_code
            return Path(code.co_filename).name, code.co_name

        async def sleep(delay, *args, **kwargs):
            yields[caller()] += 1
            return await real_sleep(delay, *args, **kwargs)

        async def hop():
            yields[caller()] += 1
            await real_hop()

        with patch.object(asyncio, "sleep", lambda *a, **k: sleep(*a, **k)), \
                patch.object(runtime_module, "yield_to_due_work", lambda: hop()):
            await service.async_health_summary()

        self.assertEqual(
            yields["task_storage.py", "collect_health"],
            records + len(_TASK_NAVIGATION_FIELDS))
        # One per parent, one per declaration, and one for the step that ends.
        self.assertEqual(
            yields["runtime.py", "_async_health"],
            tasks + tasks * declarations + 1)

    async def test_complete_f3_projection_matches_sync_and_reads_parents_once(self):
        self.fixture._populate_terminal_history(task_count=12, declarations_per_task=4)
        self.fixture._populate_legacy_nonterminal_prefix(task_count=3)
        expected = self.runtime.health()
        parents = self.fixture.service.task_repository
        before = parents.records_deserialized
        with patch.object(parents, "get", wraps=parents.get) as get:
            actual = await self.runtime.async_health()
        self.assertEqual(*without_inventory(self, actual, expected, "drained"))
        self.assertEqual(parents.records_deserialized - before, 15)
        self.assertEqual(get.call_count, 0)
        self.assertEqual(actual["legacy_task_count"], 3)
        self.assertEqual(actual["legacy_active_task_count"], 3)

    async def test_damaged_task_navigation_is_rebuilt_from_one_collection(self):
        self.fixture._populate_terminal_history(task_count=12, declarations_per_task=2)
        parents = self.fixture.service.task_repository
        parents._ordered_keys.clear()
        before = parents.records_deserialized
        await self.runtime.async_health()
        self.assertEqual(parents.records_deserialized - before, 12)
        self.assertEqual(parents.navigation_metrics()["record_count"], 12)
        self.assertEqual(len(parents._ordered_keys), 12)

    async def test_current_child_corruption_faults_but_concurrent_update_does_not(self):
        self.fixture._populate_terminal_history(task_count=3, declarations_per_task=2)
        entered = asyncio.Event()
        original = self.children.collect_health
        async def paused(fence):
            entered.set()
            await asyncio.sleep(0)
            return await original(fence)
        readiness = self.runtime.readiness_state()
        with patch.object(self.children, "collect_health", side_effect=paused):
            scan = asyncio.create_task(self.runtime.async_health())
            await entered.wait()
            task = self.fixture.service.task_repository.list()[0]
            self.fixture.service.task_repository.save(task)
            with self.assertRaises(GovernanceError) as error:
                await scan
        self.assertEqual(error.exception.details, {"reason": "health_snapshot_superseded"})
        self.assertEqual(self.runtime.readiness_state(), readiness)
        await self.runtime.async_health()
        next(self.children.root.glob("*.child.json")).write_text("{")
        with self.assertRaises(child_storage.ExecutionRecordCorrupt):
            await self.runtime.async_health()
        self.assertFalse(self.runtime.readiness_state()["execution_ready"])

    async def test_public_lock_race_refuses_without_fault_and_fresh_scan_sees_hold(self):
        task, declarations = await self.fixture._build_live_orphan()
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.children.collect_health
        async def paused(fence):
            entered.set()
            await release.wait()
            return await original(fence)
        before = self.runtime.readiness_state()
        with patch.object(self.children, "collect_health", side_effect=paused):
            pending = asyncio.create_task(self.fixture.service.async_health_summary())
            await entered.wait()
            self.fixture._hold_child_lock(declarations[0], conflict_hold=True)
            release.set()
            with self.assertRaises(GovernanceError) as error:
                await pending
        self.assertEqual(error.exception.details, {"reason": "health_snapshot_superseded"})
        self.assertEqual(self.runtime.readiness_state(), before)
        fresh = await self.fixture.service.async_health_summary()
        self.assertGreater(fresh["f3"]["active_conflict_hold_count"], 0)

    async def test_unavailable_fence_does_not_mask_original_storage_failure(self):
        self.fixture._populate_terminal_history(task_count=1, declarations_per_task=1)
        parents = self.fixture.service.task_repository
        original = HealthScanFence.check
        failed = False
        def unavailable_after_failure(fence):
            if failed:
                raise OSError("synthetic unavailable snapshot namespace")
            return original(fence)
        def parent_failure(*args, **kwargs):
            nonlocal failed
            failed = True
            raise ExecutionTaskStorageError("synthetic parent read failure")
        with patch.object(HealthScanFence, "check", unavailable_after_failure), patch.object(
            parents, "_load", side_effect=parent_failure
        ):
            with self.assertRaises(GovernanceError) as error:
                await self.fixture.service.async_health_summary()
        self.assertEqual(error.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self.assertNotEqual(error.exception.details.get("reason"), "health_snapshot_superseded")
        self.assertIn("health", self.runtime.readiness_state()["faults"])
        self.assertIsNone(self.fixture.service._health_cache_key)

    async def test_child_read_failure_with_unavailable_fence_faults_readiness(self):
        fence = self.runtime._health_fence()
        with patch.object(self.children, "collect_health", side_effect=fixtures.ExecutionStorageError("synthetic read failure")), patch.object(
            fence, "check", side_effect=OSError("synthetic fence failure")
        ):
            with self.assertRaises(fixtures.ExecutionStorageError):
                await self.runtime.async_health(tasks=[], fence=fence)
        self.assertIn("health", self.runtime.readiness_state()["faults"])

    async def test_child_update_after_file_check_with_coalesced_directory_is_refused(self):
        self.fixture._populate_terminal_history(task_count=2, declarations_per_task=2)
        root = self.children.root
        stamp = HealthScanFence.stamp
        directory_stamp = stamp(root)
        observations, chosen = {}, []
        checked = asyncio.Event()
        def coalesced(path):
            if path == root:
                return directory_stamp
            value = stamp(path)
            if path.name.endswith(".child.json"):
                observations[path] = observations.get(path, 0) + 1
                if observations[path] == 2 and not chosen:
                    chosen.append(path)
                    checked.set()
            return value
        async def writer():
            await checked.wait()
            child_id = json.loads(chosen[0].read_text())["declaration"]["child_id"]
            self.children.update_runtime(child_id, changes={"backoff_seconds": 1})
        before = self.runtime.readiness_state()
        mutation = asyncio.create_task(writer())
        try:
            with patch.object(HealthScanFence, "stamp", staticmethod(coalesced)):
                with self.assertRaises(GovernanceError) as error:
                    await self.fixture.service.async_health_summary()
            await mutation
        finally:
            mutation.cancel()
            await asyncio.gather(mutation, return_exceptions=True)
        self.assertEqual(error.exception.details, {"reason": "health_snapshot_superseded"})
        self.assertEqual(self.runtime.readiness_state(), before)
        await self.fixture.service.async_health_summary()

    async def test_public_parent_directory_failure_keeps_task_storage_attribution(self):
        import os
        parents = self.fixture.service.task_repository
        original = os.scandir
        def unreadable(path):
            if Path(path) == parents.root:
                raise PermissionError("synthetic task-directory failure")
            return original(path)
        with patch.object(os, "scandir", side_effect=unreadable):
            with self.assertRaises(GovernanceError) as error:
                await self.fixture.service.async_health_summary()
        self.assertEqual(error.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self.assertNotEqual(error.exception.details.get("reason"), "health_snapshot_superseded")
        self.assertIn("health", self.runtime.readiness_state()["faults"])
        self.assertIsNone(self.fixture.service._health_cache_key)

    async def test_initial_lock_namespace_failure_latches_health_fault(self):
        service = self.fixture.service
        cached = service._health_cache
        root = self.runtime.locks.root
        retained = root.with_name(root.name + "-retained")
        root.rename(retained)
        root.write_text("synthetic non-directory")
        try:
            with self.assertRaises(GovernanceError) as error:
                await service.async_health_summary()
        finally:
            root.unlink()
            retained.rename(root)
        self.assertEqual(error.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self.assertNotEqual(error.exception.details.get("reason"), "health_snapshot_superseded")
        state = self.runtime.readiness_state()
        self.assertTrue(state["request_ready"])
        self.assertFalse(state["execution_ready"])
        self.assertIn("health", state["faults"])
        self.assertIs(service._health_cache, cached)
        self.assertIsNone(service._health_cache_key)
        self.assertIsNone(service._health_validation_job)
        self.assertFalse(any(call[0] == "write" for call in self.fixture.gateway.calls))

    async def test_initial_and_later_namespace_stat_failures_keep_source_category(self):
        for namespace in ("plan", "task", "child", "lock", "lock_state"):
            for fail_on in (1, 2):
                with self.subTest(namespace=namespace, fail_on=fail_on):
                    fixture = fixtures.OrphanChildRecoveryTests()
                    await fixture.asyncSetUp()
                    try:
                        service, runtime = fixture.service, fixture.runtime
                        cached = service._health_cache
                        target = {
                            "plan": service.repository.root,
                            "task": service.task_repository.root,
                            "child": runtime.children.root,
                            "lock": runtime.locks.root,
                            "lock_state": runtime.locks.state_path,
                        }[namespace]
                        original, reads = Path.stat, []
                        def unavailable(path, *args, **kwargs):
                            if path == target:
                                reads.append(path)
                                if len(reads) >= fail_on:
                                    raise PermissionError("synthetic namespace refusal")
                            return original(path, *args, **kwargs)
                        with patch.object(Path, "stat", unavailable):
                            with self.assertRaises(GovernanceError) as error:
                                await service.async_health_summary()
                        code = (ErrorCode.CHANGE_PLAN_STORAGE_ERROR if namespace == "plan"
                                else ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                        self.assertEqual(error.exception.code, code)
                        self.assertNotEqual(error.exception.details.get("reason"), "health_snapshot_superseded")
                        self.assertIs(service._health_cache, cached)
                        self.assertIsNone(service._health_cache_key)
                        self.assertIsNone(service._health_validation_job)
                        state = runtime.readiness_state()
                        self.assertTrue(state["request_ready"])
                        self.assertEqual(state["execution_ready"], namespace == "plan")
                        self.assertEqual("health" in state["faults"], namespace != "plan")
                        self.assertFalse(any(call[0] == "write" for call in fixture.gateway.calls))
                    finally:
                        await fixture.asyncTearDown()
                        fixture.doCleanups()

    async def test_initial_fence_cancellation_preserves_readiness_and_ownership(self):
        service = self.fixture.service
        cached = service._health_cache
        original, before = Path.stat, self.runtime.readiness_state()
        def cancelled(path, *args, **kwargs):
            if path == self.runtime.locks.state_path:
                raise asyncio.CancelledError()
            return original(path, *args, **kwargs)
        with patch.object(Path, "stat", cancelled):
            with self.assertRaises(asyncio.CancelledError):
                await service.async_health_summary()
        self.assertEqual(self.runtime.readiness_state(), before)
        self.assertIs(service._health_cache, cached)
        self.assertIsNone(service._health_cache_key)
        self.assertIsNone(service._health_validation_job)
        self.assertFalse(service._health_read_lock.locked())

    async def test_noncanonical_parent_paths_refuse_without_navigation_or_cache_publication(self):
        for variant in ("misplaced", "duplicate"):
            for public in (False, True):
                with self.subTest(variant=variant, public=public):
                    fixture = fixtures.OrphanChildRecoveryTests()
                    await fixture.asyncSetUp()
                    try:
                        fixture._populate_terminal_history(task_count=3, declarations_per_task=2)
                        service, runtime = fixture.service, fixture.runtime
                        cached, cache_key = service._health_cache, service._health_cache_key
                        parents = service.task_repository
                        task = parents.list()[0]
                        canonical = parents._path(task.task_id, plan_id=task.plan_id)
                        name = {
                            "misplaced": "misplaced-parent.json",
                            "duplicate": "duplicate-parent.json",
                        }[variant]
                        misplaced = canonical.with_name(name)
                        if variant == "duplicate":
                            misplaced.write_bytes(canonical.read_bytes())
                        else:
                            canonical.rename(misplaced)
                        # A failed staged rebuild must not repair even this
                        # deliberately damaged navigation, or any stored bytes.
                        parents._ordered_keys.clear()
                        navigation = {name: deepcopy(getattr(parents, name))
                                      for name in _TASK_NAVIGATION_FIELDS}
                        generation, rebuilds = parents.generation, parents.index_rebuild_count
                        bodies = {path.name: path.read_bytes() for path in parents.root.glob("*.json")}
                        error_type = GovernanceError if public else ExecutionTaskStorageError
                        with self.assertRaises(error_type) as error:
                            await (service.async_health_summary() if public else runtime.async_health())
                        if public:
                            self.assertEqual(error.exception.code, ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                        self.assertEqual(parents.generation, generation)
                        self.assertEqual(parents.index_rebuild_count, rebuilds)
                        self.assertEqual({name: getattr(parents, name) for name in navigation}, navigation)
                        self.assertEqual({path.name: path.read_bytes() for path in parents.root.glob("*.json")}, bodies)
                        self.assertIs(service._health_cache, cached)
                        self.assertEqual(service._health_cache_key, None if public else cache_key)
                        self.assertFalse(runtime.readiness_state()["execution_ready"])
                        self.assertIn("health", runtime.readiness_state()["faults"])
                        self.assertFalse(any(call[0] == "write" for call in fixture.gateway.calls))
                    finally:
                        await fixture.asyncTearDown()
                        fixture.doCleanups()

    async def test_empty_collection_matches_sync_counts(self):
        fence = self.fence()
        data = await self.children.collect_health(fence)
        await fence.verify_files()
        self.assertEqual(data, {'envelopes': {}, 'records': {}, 'manifests': {},
                                'manifest_count': 0})
        self.assertEqual(self.children.health()['record_count'], 0)

    async def test_orphan_with_materialized_child_and_conflict_hold_matches_sync(self):
        task, declarations = await self.fixture._build_live_orphan()
        declaration = declarations[0]
        self.fixture._hold_child_lock(declaration, conflict_hold=True)
        expected = self.runtime.health()
        before_calls = list(self.fixture.gateway.calls)
        actual = await self.runtime.async_health()
        self.assertEqual(*without_inventory(self, actual, expected, 'pending'))
        self.assertGreater(actual['nonterminal_execution_count'], 0)
        self.assertGreater(actual['active_conflict_hold_count'], 0)
        self.assertGreater(actual['recovery_backlog']['returned_count'], 0)
        self.assertEqual(list(self.fixture.gateway.calls), before_calls)

    async def test_missing_manifest_child_and_noncanonical_duplicate_are_corrupt(self):
        self.fixture._populate_terminal_history(task_count=2, declarations_per_task=2)
        path = next(self.children.root.glob('*.child.json'))
        body = path.read_bytes()
        path.unlink()
        with self.assertRaises(child_storage.ExecutionRecordCorrupt):
            await self.children.collect_health(self.fence())
        path.write_bytes(body)
        duplicate = path.with_name('duplicate.child.json')
        duplicate.write_bytes(body)
        with self.assertRaises(child_storage.ExecutionRecordCorrupt):
            await self.children.collect_health(self.fence())

    async def test_a_parent_under_another_name_is_one_gap(self):
        """HAMCP-829: health answers; the change stays refused and as stored."""

        for variant in ("wrong_plan", "wrong_task"):
            for public in (False, True):
                with self.subTest(variant=variant, public=public):
                    fixture = fixtures.OrphanChildRecoveryTests()
                    await fixture.asyncSetUp()
                    try:
                        fixture._populate_terminal_history(task_count=3, declarations_per_task=2)
                        service, runtime = fixture.service, fixture.runtime
                        parents = service.task_repository
                        task = parents.list()[0]
                        canonical = parents._path(task.task_id, plan_id=task.plan_id)
                        flip = lambda value: value[:-1] + ("0" if value[-1] != "0" else "1")
                        name = {
                            "wrong_plan": f"{flip(task.plan_id)}.{task.task_id}.json",
                            "wrong_task": f"{task.plan_id}.{flip(task.task_id)}.json",
                        }[variant]
                        canonical.rename(canonical.with_name(name))
                        bodies = {path.name: path.read_bytes() for path in parents.root.glob("*.json")}
                        rebuilds = parents.index_rebuild_count
                        for _ in range(2):
                            if public:
                                health = await service.async_health_summary()
                                self.assertEqual(health["status"], "degraded")
                            else:
                                await runtime.async_health()
                            with self.assertRaises(ExecutionTaskStorageError):
                                parents.get_for_plan(task.plan_id)
                        # One rebuild for the renamed file, not one per read.
                        self.assertLessEqual(parents.index_rebuild_count, rebuilds + 1)
                        self.assertIn(task.plan_id, parents.unlisted_plan_ids())
                        self.assertEqual({path.name: path.read_bytes() for path in parents.root.glob("*.json")}, bodies)
                        self.assertNotIn("health", runtime.readiness_state()["faults"])
                        self.assertFalse(any(call[0] == "write" for call in fixture.gateway.calls))
                    finally:
                        await fixture.asyncTearDown()

    async def test_a_corrupt_parent_is_counted_once_and_answered(self):
        self.fixture._populate_terminal_history(task_count=2, declarations_per_task=2)
        parents = self.fixture.service.task_repository
        next(parents.root.glob('*.json')).write_text('{')
        before = parents.corruption_count
        for _ in range(2):
            await self.runtime.async_health()
        self.assertEqual(parents.corruption_count, before + 1)
        self.assertNotIn('health', self.runtime.readiness_state()['faults'])

    async def test_in_place_child_movement_is_detected_by_final_file_fence(self):
        self.fixture._populate_terminal_history(task_count=2, declarations_per_task=2)
        fence = self.fence()
        await self.children.collect_health(fence)
        path = next(self.children.root.glob('*.child.json'))
        path.write_text(path.read_text() + ' ')
        # Directory identity is unchanged by an in-place file edit.
        fence.check()
        with self.assertRaises(GovernanceError) as error:
            await fence.verify_files()
        self.assertEqual(error.exception.details, {'reason': 'health_snapshot_superseded'})

    async def test_current_corruption_and_namespace_limits_refuse(self):
        self.fixture._populate_terminal_history(task_count=2, declarations_per_task=2)
        with patch.object(child_storage, 'MAX_F3_PUBLIC_TASKS', 1):
            with self.assertRaises(fixtures.ExecutionStorageError):
                await self.children.collect_health(self.fence())
        path = next(self.children.root.glob('*.child.json'))
        path.write_text('{')
        with self.assertRaises(child_storage.ExecutionRecordCorrupt):
            await self.children.collect_health(self.fence())

    async def test_atomic_update_during_collection_is_superseded(self):
        self.fixture._populate_terminal_history(task_count=4, declarations_per_task=2)
        original = self.children._envelope_at
        observed = asyncio.Event()
        child = []
        def read(*args, **kwargs):
            envelope = original(*args, **kwargs)
            if not child:
                child.append(envelope['declaration']['child_id'])
                observed.set()
            return envelope
        async def update():
            await observed.wait()
            self.children.update_runtime(child[0], changes={'backoff_seconds': 1})
        writer = asyncio.create_task(update())
        readiness = self.runtime.readiness_state()
        fence = self.fence()
        with patch.object(self.children, '_envelope_at', side_effect=read):
            with self.assertRaises(GovernanceError) as error:
                await self.children.collect_health(fence)
                await fence.verify_files()
        await writer
        self.assertEqual(error.exception.details, {'reason': 'health_snapshot_superseded'})
        self.assertEqual(self.runtime.readiness_state(), readiness)
        await self.children.collect_health(self.fence())

    async def test_repeated_cancellation_leaves_no_worker_or_partial_publication(self):
        self.fixture._populate_terminal_history(task_count=12, declarations_per_task=2)
        for _ in range(3):
            read_count = 0
            original = self.children._envelope_at
            def read(*args, **kwargs):
                nonlocal read_count
                read_count += 1
                return original(*args, **kwargs)
            with patch.object(self.children, '_envelope_at', side_effect=read):
                scan = asyncio.create_task(self.children.collect_health(self.fence()))
                while read_count == 0:
                    await asyncio.sleep(0)
                scan.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await scan
                stopped = read_count
                for _ in range(3):
                    await asyncio.sleep(0)
                self.assertEqual(read_count, stopped)
        data = await self.children.collect_health(self.fence())
        self.assertEqual(len(data['envelopes']), 24)


class InverseCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_inverse_retained_union_is_visible_without_reads_per_child_or_dispatch(self):
        fixture = inverse_fixtures.RollbackTests()
        await fixture.asyncSetUp()
        try:
            source = await fixture.fresh()
            _, request = await fixture.rollback(source)
            await fixture.approve(request)
            runtime = fixture.runtime
            execute = runtime._execute_child
            paused, resume = asyncio.Event(), asyncio.Event()
            async def boundary(plan, task, declaration, *args, **kwargs):
                if declaration['operation_ordinal'] == 1:
                    paused.set()
                    await resume.wait()
                return await execute(plan, task, declaration, *args, **kwargs)
            with patch.object(runtime, '_execute_child', side_effect=boundary):
                applying = asyncio.create_task(fixture.apply_request(request))
                try:
                    await asyncio.wait_for(paused.wait(), 30)
                    expected = runtime.health()
                    calls = list(fixture.gateway.calls)
                    parents = fixture.service.task_repository
                    with patch.object(parents, 'get', wraps=parents.get) as read:
                        actual = (await fixture.service.async_health_summary())["f3"]
                    self.assertEqual(*without_inventory(self, actual, expected, 'pending'))
                    self.assertEqual(read.call_count, 0)
                    self.assertEqual(calls, fixture.gateway.calls)
                    self.assertGreater(actual['recovery_backlog']['retained_lock_count'], 0)
                    self.assertGreater(actual['recovery_backlog']['returned_count'], 0)
                finally:
                    resume.set()
                    result = await applying
            self.assertEqual(result['task_state'], 'succeeded_verified')
            self.assertEqual(len(fixture.writes()), 5)
        finally:
            await fixture.asyncTearDown()
            fixture.doCleanups()
