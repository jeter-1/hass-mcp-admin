"""HAMCP-738 D1a: ``list_change_plans`` never rebuilds a stale index in-call
on the event loop.

On the house-scale fixture a cold ``list_change_plans`` held the loop for
13.8 s: the projection index rebuild read and rescanned every plan in-call
(about 29 ms per plan). On a running loop the call now serves the page at
once from the last published index, says so (``partial: true`` and
``projection_index.status == "rebuilding"``), and starts or joins one
service-owned cooperative rebuild job. Every returned row is still loaded and
rescanned per row, as before. A caller with no running loop keeps the in-call
rebuild. Synthetic fixtures only; no test sleeps on the list clock.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
    GovernanceError,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.tool_framework import run_structured  # noqa: E402
from tests.test_beta26_plan_store_scaling import (  # noqa: E402
    _terminal_plan_payload,
    _write_terminal_history,
)
from tests.test_governance import CURRENT, Clock, FakeGateway  # noqa: E402
from tests.test_hamcp253_record_acknowledgement import no_home_assistant  # noqa: E402
from tests.test_hamcp253_record_acknowledgement_web import (  # noqa: E402
    Hamcp253IngressCase,
    ingress_client,
)
from tests.test_hamcp253_round1_corrections import tree  # noqa: E402
from tests.test_hamcp626_list_plans_budget import _freeze_clock  # noqa: E402

MISMATCH = ErrorCode.APPROVAL_AUTHORITY_MISMATCH


def _plan_id(index: int) -> str:
    return f"{index:032x}"


def _bump_directory(root: Path) -> None:
    """Move the directory token past any timestamp granularity."""

    state = root.stat()
    later = state.st_mtime_ns + 1_000_000_000
    os.utime(root, ns=(later, later))


def _write_record(root: Path, plan_id: str, **changes) -> None:
    payload = _terminal_plan_payload(plan_id)
    payload.update(changes)
    (root / f"{plan_id}.json").write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


CURSOR_INSTANT = 1_800_000_000.0


class _Store(unittest.IsolatedAsyncioTestCase):
    PLANS = 30

    async def asyncSetUp(self) -> None:
        self.clock = _freeze_clock(self)
        # HAMCP-845: a page's cursor carries an expiry from the cursor codec's
        # wall clock, so two pages built across a second boundary differ.
        # Every page here is issued at one instant.
        cursors = patch.object(service_module.PLAN_LIST_CURSORS, "_clock", lambda: CURSOR_INSTANT)
        cursors.start()
        self.addCleanup(cursors.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "plans"
        _write_terminal_history(self.root, self.PLANS)
        self.service = self.make_service()

    def make_service(self) -> ChangeGovernanceService:
        service = ChangeGovernanceService(
            ChangePlanRepository(self.root),
            FakeGateway({"synthetic_automation": CURRENT}),
            now=Clock(),
        )
        self.addAsyncCleanup(service.aclose_projection_rebuild)
        # HAMCP-388: the start's check has ended; it published the index.
        service.health_summary()
        return service

    def stale_projection(self) -> None:
        """A navigation rebuild outside list_plans leaves projection stale."""

        self.service.repository.rebuild_navigation_index()
        self.assertFalse(self.service.projection_index_status()["current"])

    def drop_external(self, plan_id: str, **changes) -> None:
        _write_record(self.root, plan_id, **changes)
        _bump_directory(self.root)

    def counters(self) -> dict[str, int]:
        repository = self.service.repository
        return {
            "full_scans": repository.full_history_scan_count,
            "deserialized": repository.records_deserialized,
            "rebuilds": repository.index_rebuild_count,
        }

    async def finish_rebuild(self) -> None:
        job = self.service.projection_rebuild_job()
        if job is not None:
            await job

    def page(self, status: str = "", limit: int = 5, cursor: str = "") -> dict:
        return self.service.list_plans(status, limit, cursor=cursor)


class OnLoopNeverRebuildsInCallTests(_Store):
    """G1, G9: a stale index is served now and rebuilt in the background."""

    async def test_a_stale_projection_is_served_without_a_scan(self) -> None:
        self.stale_projection()
        before = self.counters()
        page = self.page(limit=5)
        after = self.counters()
        self.assertEqual(after["full_scans"], before["full_scans"])
        self.assertEqual(after["rebuilds"], before["rebuilds"])
        # The five rows, plus at most one more candidate examined.
        self.assertLessEqual(after["deserialized"] - before["deserialized"], 6)
        self.assertEqual(page["returned"], 5)
        self.assertIs(page["partial"], True)
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        await self.finish_rebuild()
        current = self.page(limit=5)
        self.assertEqual(current["projection_index"]["status"], "current")
        self.assertIs(current["partial"], False)
        self.assertEqual(current["plans"], page["plans"])

    async def test_stale_navigation_serves_the_published_candidates(self) -> None:
        new_id = _plan_id(self.PLANS + 1)
        self.drop_external(new_id, created_at="2026-02-01T00:00:00+00:00")
        before = self.counters()
        page = self.page(limit=100)
        after = self.counters()
        self.assertEqual(after["full_scans"], before["full_scans"])
        self.assertEqual(after["rebuilds"], before["rebuilds"])
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        self.assertNotIn(new_id, [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["total"], self.PLANS)
        await self.finish_rebuild()
        current = self.page(limit=100)
        self.assertEqual(current["projection_index"]["status"], "current")
        self.assertEqual(current["plans"][0]["plan_id"], new_id)
        self.assertEqual(current["total"], self.PLANS + 1)

    async def test_a_current_index_says_current_and_starts_no_job(self) -> None:
        page = self.page()
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertIs(page["partial"], False)
        self.assertIsNone(self.service.projection_rebuild_job())

    async def test_a_stale_page_keeps_the_published_failures_and_says_partial(self) -> None:
        self.service._projection_failure_index = {"synthetic_old": MISMATCH}
        self.stale_projection()
        page = self.page()
        self.assertIs(page["partial"], True)
        self.assertEqual(page["projection_failure_count"], 1)
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        await self.finish_rebuild()
        page = self.page()
        self.assertEqual(page["projection_failure_count"], 0)
        self.assertIs(page["partial"], False)

    async def test_an_empty_published_index_returns_an_empty_rebuilding_page(self) -> None:
        empty = Path(tempfile.mkdtemp(dir=self.root.parent)) / "plans"
        empty.mkdir()
        service = ChangeGovernanceService(
            ChangePlanRepository(empty),
            FakeGateway({"synthetic_automation": CURRENT}),
            now=Clock(),
        )
        self.addAsyncCleanup(service.aclose_projection_rebuild)
        service.health_summary()
        _write_record(empty, _plan_id(1))
        _bump_directory(empty)
        page = service.list_plans("", 5)
        self.assertEqual((page["returned"], page["total"]), (0, 0))
        self.assertIs(page["has_more"], False)
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        await service.projection_rebuild_job()
        self.assertEqual(service.list_plans("", 5)["returned"], 1)


class OffLoopKeepsTheInCallRebuildTests(unittest.TestCase):
    """No running loop: today's in-call rebuild, then ``current``."""

    def test_a_sync_caller_rebuilds_in_call(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "plans"
            _write_terminal_history(root, 6)
            service = ChangeGovernanceService(
                ChangePlanRepository(root),
                FakeGateway({"synthetic_automation": CURRENT}),
                now=Clock(),
            )
            service.repository.rebuild_navigation_index()
            scans = service.repository.full_history_scan_count
            page = service.list_plans("", 3)
            self.assertEqual(service.repository.full_history_scan_count, scans + 1)
            self.assertEqual(page["projection_index"]["status"], "current")
            self.assertIs(page["partial"], False)
            self.assertIsNone(service.projection_rebuild_job())


class DeadlineTests(_Store):
    """G2, G3: the deadline covers skipped candidates, and a page moves on."""

    PLANS = 300

    def skip_everything(self, seconds_per_candidate: float):
        real = ChangeGovernanceService._resolved_plan_ids
        clock = self.clock

        def timed(service, plan_ids, **kwargs):
            clock.now += seconds_per_candidate
            return real(service, plan_ids, **kwargs)

        return (
            patch.object(ChangeGovernanceService, "_resolved_plan_ids", timed),
            patch.object(
                ChangeGovernanceService,
                "_effective_plan_status",
                lambda service, plan: "synthetic_other",
            ),
        )

    async def test_skipped_candidates_stop_on_time_with_a_cursor(self) -> None:
        resolved, status = self.skip_everything(0.01)
        with resolved, status:
            page = self.page("applied", limit=20)
        self.assertEqual(page["returned"], 0)
        self.assertEqual(page["page_limit_reason"], "time_limit")
        self.assertIs(page["has_more"], True)
        self.assertTrue(page["next_cursor"])

    async def test_a_zero_budget_examines_one_candidate_and_moves_on(self) -> None:
        self.service._plan_list_time_budget = 0
        resolved, status = self.skip_everything(0.0)
        examined = []
        real = ChangeGovernanceService._resolved_plan_ids

        def counting(service, plan_ids, **kwargs):
            examined.extend(plan_ids)
            return real(service, plan_ids, **kwargs)

        with resolved, status, patch.object(
            ChangeGovernanceService, "_resolved_plan_ids", counting
        ):
            first = self.page("applied", limit=20)
            self.assertEqual(len(examined), 1)
            second = self.page("applied", limit=20, cursor=first["next_cursor"])
        self.assertEqual(len(examined), 2)
        self.assertEqual(examined[0], _plan_id(1))
        self.assertNotEqual(examined[1], examined[0])
        self.assertEqual(second["returned"], 0)

    async def test_a_zero_budget_still_returns_the_first_kept_row(self) -> None:
        self.service._plan_list_time_budget = 0
        page = self.page("applied", limit=20)
        self.assertEqual(page["returned"], 1)
        self.assertEqual(page["page_limit_reason"], "time_limit")


class RebuildJobTests(_Store):
    """G4, G5, G6, M3, G13: the job yields, publishes whole, and is fenced."""

    def wrap_projection(self, hook):
        real = ChangeGovernanceService._projection_failure_for_plan
        calls = []

        def wrapped(service, plan, *values, **kwargs):
            calls.append(plan.plan_id)
            hook(len(calls), plan)
            return real(service, plan, *values, **kwargs)

        return patch.object(
            ChangeGovernanceService, "_projection_failure_for_plan", wrapped
        ), calls

    async def test_the_job_yields_after_every_plan(self) -> None:
        ticks = 0
        seen = []

        async def sampler() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0)

        projection, calls = self.wrap_projection(lambda n, plan: seen.append(ticks))
        task = asyncio.create_task(sampler())
        try:
            with projection:
                self.stale_projection()
                self.page()
                await self.finish_rebuild()
        finally:
            task.cancel()
        self.assertEqual(len(calls), self.PLANS)
        self.assertTrue(
            all(later > earlier for earlier, later in zip(seen, seen[1:])),
            "the loop did not run between two plans",
        )

    async def test_a_timer_due_during_a_slice_runs_before_the_next_slice(self) -> None:
        loop = asyncio.get_running_loop()
        order = []

        def slice_(n, plan) -> None:
            order.append(f"slice {n}")
            if n == 1:
                loop.call_later(0.001, order.append, "timer")
                time.sleep(0.005)  # the timer comes due inside this slice

        projection, calls = self.wrap_projection(slice_)
        with projection:
            self.stale_projection()
            self.page()
            await self.finish_rebuild()
        self.assertEqual(order[:3], ["slice 1", "timer", "slice 2"])

    async def test_readers_see_the_old_index_until_the_publish(self) -> None:
        old = {"synthetic_old": MISMATCH}
        self.service._projection_failure_index = old
        failing = {_plan_id(2), _plan_id(3)}
        middle = []

        def hook(count, plan):
            if count == self.PLANS // 2:
                middle.append(
                    (
                        self.service._projection_failure_index,
                        self.page()["projection_failure_count"],
                        self.page()["projection_index"]["status"],
                    )
                )

        real = ChangeGovernanceService._projection_failure_for_plan

        def failing_projection(service, plan, *values, **kwargs):
            hook(len(seen) + 1, plan)
            seen.append(plan.plan_id)
            if plan.plan_id in failing:
                return MISMATCH
            return real(service, plan, *values, **kwargs)

        seen = []
        with patch.object(
            ChangeGovernanceService,
            "_projection_failure_for_plan",
            failing_projection,
        ):
            self.stale_projection()
            self.page()
            await self.finish_rebuild()
            index, count, status = middle[0]
            self.assertIs(index, old)
            self.assertEqual(dict(index), {"synthetic_old": MISMATCH})
            self.assertEqual((count, status), (1, "rebuilding"))
            self.assertEqual(set(self.service._projection_failure_index), failing)
            page = self.page()
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertEqual(page["projection_failure_count"], 2)

    async def _discarded_by(self, mutate) -> None:
        projection, _calls = self.wrap_projection(
            lambda count, plan: mutate() if count == 3 and not done else None
        )
        done = []
        original = mutate

        def once():
            done.append(True)
            original()

        mutate = once
        with projection:
            self.stale_projection()
            self.page()
            await self.finish_rebuild()
        self.assertEqual(self.service._projection_rebuild_passes, 2)
        self.assertEqual(self.page()["projection_index"]["status"], "current")

    async def test_a_save_mid_pass_discards_the_pass(self) -> None:
        def save():
            plan = self.service.repository.get(_plan_id(5))
            self.service.repository.save(plan)

        await self._discarded_by(save)

    async def test_a_generation_move_mid_pass_discards_the_pass(self) -> None:
        def bump():
            self.service.repository.generation += 1

        await self._discarded_by(bump)

    async def test_an_index_rebuild_mid_pass_discards_the_pass(self) -> None:
        def bump():
            self.service.repository.index_rebuild_count += 1

        await self._discarded_by(bump)

    async def test_a_sensitive_values_change_mid_pass_discards_the_pass(self) -> None:
        def change():
            self.service.sensitive_values = (
                *self.service.sensitive_values,
                "synthetic-sensitive-value",
            )

        await self._discarded_by(change)

    def test_sensitive_values_is_a_tuple_bound_only_in_init(self) -> None:
        # The rebuild's values check is identity alone; that is complete
        # only while the attribute is an immutable tuple of str that the
        # service binds in ``__init__`` and never reassigns.
        self.assertIsInstance(self.service.sensitive_values, tuple)
        self.assertTrue(
            all(isinstance(value, str) for value in self.service.sensitive_values)
        )
        tree = ast.parse(inspect.getsource(service_module))
        binders = []
        for cls in ast.walk(tree):
            if not (
                isinstance(cls, ast.ClassDef)
                and cls.name == "ChangeGovernanceService"
            ):
                continue
            for function in ast.walk(cls):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(function):
                    targets = []
                    if isinstance(node, ast.Assign):
                        targets = node.targets
                    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                        targets = [node.target]
                    for target in targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and target.attr == "sensitive_values"
                        ):
                            binders.append(function.name)
        self.assertEqual(binders, ["__init__"])

    async def test_rebuild_rejects_in_place_change_after_record_scan(self) -> None:
        """M3: an equal-length rewrite with mtime restored is still seen."""

        path = self.root / f"{_plan_id(1)}.json"

        def rewrite():
            before = path.stat()
            text = path.read_text(encoding="utf-8")
            changed = text.replace("Beta 26 scale fixture", "Beta 26 scale fixturf")
            self.assertEqual(len(changed), len(text))
            self.assertNotEqual(changed, text)
            time.sleep(0.05)  # past the filesystem's ctime granularity
            with open(path, "r+", encoding="utf-8") as handle:
                handle.write(changed)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = path.stat()
            self.assertEqual(
                (after.st_ino, after.st_size, after.st_mtime_ns),
                (before.st_ino, before.st_size, before.st_mtime_ns),
            )
            self.assertNotEqual(after.st_ctime_ns, before.st_ctime_ns)

        await self._discarded_by(rewrite)

    async def test_two_stale_reads_share_one_job(self) -> None:
        self.stale_projection()
        self.page()
        job = self.service.projection_rebuild_job()
        self.page()
        self.assertIs(self.service.projection_rebuild_job(), job)
        await job

    async def test_close_cancels_and_awaits_the_job(self) -> None:
        self.stale_projection()
        self.page()
        job = self.service.projection_rebuild_job()
        await self.service.aclose_projection_rebuild()
        self.assertTrue(job.done())
        self.assertTrue(job.cancelled())
        self.assertIsNone(self.service.projection_rebuild_job())

    async def test_a_job_failure_keeps_the_old_index_and_backs_off(self) -> None:
        old = {"synthetic_old": MISMATCH}
        self.service._projection_failure_index = old
        rebuild_clock = [100.0]
        self.service._projection_rebuild_clock = lambda: rebuild_clock[0]

        def broken(service, plan, *values, **kwargs):
            raise RuntimeError("synthetic projection failure")

        with patch.object(
            ChangeGovernanceService, "_projection_failure_for_plan", broken
        ):
            self.stale_projection()
            page = self.page()
            await self.finish_rebuild()
            self.assertIs(self.service._projection_failure_index, old)
            page = self.page()  # raises nothing into the reader
            self.assertEqual(page["projection_index"]["status"], "rebuilding")
            self.assertIsNone(self.service.projection_rebuild_job())
            rebuild_clock[0] += 29
            self.page()
            self.assertIsNone(self.service.projection_rebuild_job())
        rebuild_clock[0] += 2
        self.page()
        self.assertIsNotNone(self.service.projection_rebuild_job())
        await self.finish_rebuild()
        self.assertEqual(self.page()["projection_index"]["status"], "current")

    async def test_the_published_index_equals_the_in_call_rebuild(self) -> None:
        """Positive: the job's result is byte-equal to the sync rebuild's."""

        failing = {_plan_id(4)}
        real = ChangeGovernanceService._projection_failure_for_plan

        def projection(service, plan, *values, **kwargs):
            if plan.plan_id in failing:
                return MISMATCH
            return real(service, plan, *values, **kwargs)

        with patch.object(
            ChangeGovernanceService, "_projection_failure_for_plan", projection
        ):
            self.stale_projection()
            self.page()
            await self.finish_rebuild()
            on_loop = self.page(limit=100)
            other = self.make_service()
            other.repository.rebuild_navigation_index()
            off_loop = await asyncio.to_thread(other.list_plans, "", 100)
        for page in (on_loop, off_loop):
            self.assertEqual(page["projection_index"]["status"], "current")
            page.pop("projection_index")
            page.pop("next_cursor", None)
        self.assertEqual(
            json.dumps(on_loop, sort_keys=True), json.dumps(off_loop, sort_keys=True)
        )
        self.assertEqual(
            self.service._historical_policy_projection_index,
            other._historical_policy_projection_index,
        )


class VanishedCandidateTests(_Store):
    """G14: a candidate whose record has gone is skipped, not raised."""

    async def test_a_vanished_candidate_on_a_stale_page_is_skipped(self) -> None:
        gone = _plan_id(1)  # first in index order
        (self.root / f"{gone}.json").unlink()
        _bump_directory(self.root)
        page = self.page(limit=5)
        self.assertEqual(page["returned"], 5)
        self.assertNotIn(gone, [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        self.assertEqual(page["projection_index"]["vanished_candidates"], 1)

    async def test_a_corrupt_candidate_is_one_failure_row(self) -> None:
        victim = _plan_id(1)
        (self.root / f"{victim}.json").write_text("{", encoding="utf-8")
        _bump_directory(self.root)
        # HAMCP-830: the others are listed; the damaged one stays refused.
        page = self.page(limit=5)
        self.assertTrue(page["partial"])
        self.assertEqual(
            [(row["plan_id"], row["error_code"])
             for row in page["projection_failures"]],
            [(victim, ErrorCode.CHANGE_PLAN_STORAGE_ERROR.value)])
        self.assertNotIn(victim, [row["plan_id"] for row in page["plans"]])
        # Its file is in quarantine now, so no read finds it.
        with self.assertRaises(GovernanceError) as caught:
            self.service.get_plan(victim)
        self.assertEqual(caught.exception.code, ErrorCode.CHANGE_PLAN_NOT_FOUND)


class NavigationCurrencyTests(_Store):
    """G7, G11: a store's own edits keep navigation current; an external
    drop still makes it stale."""

    def assert_current_after(self, edit) -> None:
        repository = self.service.repository
        repository.navigation_plan_ids()
        edit()
        rebuilds = repository.index_rebuild_count
        repository.navigation_plan_ids()
        self.assertEqual(repository.index_rebuild_count, rebuilds)

    def assert_external_drop_still_stale(self, edit) -> None:
        repository = self.service.repository
        repository.navigation_plan_ids()
        new_id = _plan_id(self.PLANS + 7)
        self.drop_external(new_id)
        edit()
        self.assertIn(new_id, repository.navigation_plan_ids())

    def cleanup(self) -> None:
        removed = self.service.repository.cleanup(
            now=service_module.datetime(2030, 1, 1, tzinfo=service_module.timezone.utc)
        )
        self.assertGreater(removed, 0)

    def quarantine(self) -> None:
        victim = self.root / f"{_plan_id(2)}.json"
        victim.write_text("{", encoding="utf-8")
        with self.assertRaises(Exception):
            self.service.repository.get(_plan_id(2))
        self.assertFalse(victim.exists())

    def write_pre_fix(self) -> None:
        # A synthetic pre-fix effect profile (HAMCP-542) on one terminal
        # plan, rewritten in place before the index is read.
        _write_record(
            self.root,
            _plan_id(4),
            dry_run_results={
                "effect_profile": {
                    "effect_projection_model": "synthetic-pre-fix",
                    "effect_data": ["synthetic"],
                }
            },
        )

    def retire(self) -> None:
        counts = self.service.repository.retire_pre_fix_effect_records()
        self.assertEqual(counts["removed"], 1)

    def test_cleanup_keeps_navigation_current(self) -> None:
        self.assert_current_after(self.cleanup)

    def test_cleanup_does_not_hide_an_external_drop(self) -> None:
        self.assert_external_drop_still_stale(self.cleanup)

    def test_cleanup_keeping_a_plan_does_not_hide_an_external_drop(self) -> None:
        # R1-02: the test above empties the index, and an empty index finds
        # the drop by itself. Here one recent plan survives the cleanup, so
        # only the store's own refresh rule keeps the drop visible.
        kept = _plan_id(5)
        _write_record(self.root, kept, updated_at="2029-12-31T00:00:00+00:00")
        _bump_directory(self.root)

        def cleanup_keeping_one() -> None:
            removed = self.service.repository.cleanup(
                now=service_module.datetime(
                    2030, 1, 1, tzinfo=service_module.timezone.utc
                )
            )
            self.assertEqual(removed, self.PLANS - 1)

        self.assert_external_drop_still_stale(cleanup_keeping_one)
        self.assertIn(kept, self.service.repository.navigation_plan_ids())

    def test_quarantine_keeps_navigation_current(self) -> None:
        self.assert_current_after(self.quarantine)

    def test_quarantine_does_not_hide_an_external_drop(self) -> None:
        self.assert_external_drop_still_stale(self.quarantine)

    def test_retire_keeps_navigation_current(self) -> None:
        self.write_pre_fix()
        self.assert_current_after(self.retire)

    def test_retire_does_not_hide_an_external_drop(self) -> None:
        self.write_pre_fix()
        self.assert_external_drop_still_stale(self.retire)

    def test_get_of_a_changed_plan_does_not_hide_an_external_drop(self) -> None:
        """G11: today get() marked navigation current over the drop."""

        repository = self.service.repository
        repository.navigation_plan_ids()
        changed = _plan_id(3)
        _write_record(self.root, changed, updated_at="2026-01-05T00:00:00+00:00")
        new_id = _plan_id(self.PLANS + 9)
        self.drop_external(new_id)
        self.assertIsNotNone(repository.get(changed))
        self.assertIn(new_id, repository.navigation_plan_ids())

    def test_get_of_a_changed_plan_keeps_a_current_index_current(self) -> None:
        repository = self.service.repository
        repository.navigation_plan_ids()
        changed = _plan_id(3)
        token = repository._directory_token()
        # An in-place rewrite: the directory itself does not change.
        _write_record(self.root, changed, updated_at="2026-01-05T00:00:00+00:00")
        self.assertEqual(repository._directory_token(), token)
        self.assertIsNotNone(repository.get(changed))
        rebuilds = repository.index_rebuild_count
        repository.navigation_plan_ids()
        self.assertEqual(repository.index_rebuild_count, rebuilds)


class InRowYieldTests(_Store):
    """Option C: the async page yields inside and between rows; a record
    that moves across the in-row yield is dropped, never summarised from the
    copy loaded before the yield."""

    def watch(self, at_load=None):
        """Patch the row load and summary; ``at_load(plan_id)`` runs right
        after each row is loaded, before the in-row yield."""

        real_candidate = ChangeGovernanceService._plan_list_candidate
        real_summary = ChangeGovernanceService._plan_list_summary
        events = []

        def candidate(service, plan_id, *args, **kwargs):
            plan = real_candidate(service, plan_id, *args, **kwargs)
            events.append(("load", plan_id))
            if at_load is not None and plan is not None:
                at_load(plan_id)
            return plan

        def summary(service, plan, failures):
            events.append(("summary", plan.plan_id))
            return real_summary(service, plan, failures)

        patches = (
            patch.object(ChangeGovernanceService, "_plan_list_candidate", candidate),
            patch.object(ChangeGovernanceService, "_plan_list_summary", summary),
        )
        for active in patches:
            active.start()
            self.addCleanup(active.stop)
        return events

    def quarantine(self, plan_id: str) -> None:
        victim = self.root / f"{plan_id}.json"
        victim.write_text("{", encoding="utf-8")
        with self.assertRaises(Exception):
            self.service.repository.get(plan_id)
        self.assertFalse(victim.exists())

    def at_first_row(self, edit):
        """Run ``edit`` from the loop exactly at the first row's in-row
        yield: scheduled at load, it runs before the row's summary."""

        loop = asyncio.get_running_loop()
        first = _plan_id(1)  # first in index order

        def at_load(plan_id: str) -> None:
            if plan_id == first:
                loop.call_soon(edit)

        return first, self.watch(at_load)

    def assert_dropped(self, victim: str, events, page) -> None:
        self.assertIn(("load", victim), events)
        self.assertNotIn(("summary", victim), events)
        self.assertNotIn(victim, [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["moved_candidates"], 1)
        self.assertIs(page["partial"], True)
        self.assertEqual(page["returned"], 5)

    def at_first_summary_check(self, edit):
        """Run ``edit`` from the loop exactly at the first row's second
        in-row yield, the one after the summary's full record check."""

        loop = asyncio.get_running_loop()
        first = _plan_id(1)
        events = self.watch()
        real = ChangeGovernanceService._require_v2_persisted_plan_safe

        def check(service, plan, *args):
            # HAMCP-768 D1h: the lifecycle hook passes its captured values.
            real(service, plan, *args)
            if plan.plan_id == first and events[-1:] == [("summary", first)]:
                events.append(("summary check", first))
                loop.call_soon(edit)

        active = patch.object(
            ChangeGovernanceService, "_require_v2_persisted_plan_safe", check
        )
        active.start()
        self.addCleanup(active.stop)
        return first, events

    def assert_dropped_in_summary(self, victim: str, events, page) -> None:
        # The summary started and passed the record check; the row is still
        # dropped, not finished from the copy checked before the yield.
        self.assertIn(("summary check", victim), events)
        self.assertNotIn(victim, [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["moved_candidates"], 1)
        self.assertIs(page["partial"], True)
        self.assertEqual(page["returned"], 5)

    async def test_a_quarantine_at_the_summary_yield_drops_the_row(self) -> None:
        first, events = self.at_first_summary_check(
            lambda: self.quarantine(_plan_id(1))
        )
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped_in_summary(first, events, page)

    async def test_a_rewrite_at_the_summary_yield_drops_the_row(self) -> None:
        def rewrite() -> None:
            _write_record(self.root, _plan_id(1), title="synthetic rewritten")

        first, events = self.at_first_summary_check(rewrite)
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped_in_summary(first, events, page)
        self.assertNotIn(
            "synthetic rewritten", [row["title"] for row in page["plans"]]
        )

    async def test_a_save_of_another_plan_at_the_summary_yield_drops_the_row(
        self,
    ) -> None:
        repository = self.service.repository
        first, events = self.at_first_summary_check(
            lambda: repository.save(repository.get(_plan_id(20)))
        )
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped_in_summary(first, events, page)

    async def test_the_manual_walk_yields_after_the_summary_record_check(
        self,
    ) -> None:
        # By hand: the first yield follows the load, the second the
        # summary's record check; a quarantine there drops the row.
        first, events = self.at_first_summary_check(lambda: None)
        walk = self.service._plan_page_walk("", 5, cursor="", page_budget_chars=None)
        next(walk)
        self.assertEqual(events, [("load", first)])
        next(walk)
        self.assertEqual(
            events,
            [("load", first), ("summary", first), ("summary check", first)],
        )
        self.quarantine(first)
        while True:
            try:
                next(walk)
            except StopIteration as stop:
                page = stop.value
                break
        self.assert_dropped_in_summary(first, events, page)

    async def test_closing_the_walk_at_the_summary_yield_closes_the_row(
        self,
    ) -> None:
        rows = []
        real = ChangeGovernanceService._fenced_plan_list_row

        def fenced(service, *args):
            rows.append(real(service, *args))
            return (yield from rows[-1])

        with patch.object(
            ChangeGovernanceService, "_fenced_plan_list_row", fenced
        ):
            walk = self.service._plan_page_walk(
                "", 5, cursor="", page_budget_chars=None
            )
            next(walk)
            next(walk)
            self.assertIsNotNone(rows[0].gi_frame)
            walk.close()
        self.assertIsNone(rows[0].gi_frame)

    async def test_the_sync_view_is_the_same_code_in_one_call(self) -> None:
        plan = self.service._load(_plan_id(1))
        steps = self.service._public_steps(plan, include_configs=False)
        self.assertIsNone(next(steps))  # stops once, after the check
        with self.assertRaises(StopIteration) as done:
            next(steps)
        self.assertEqual(
            done.exception.value,
            self.service._public(plan, include_configs=False),
        )
        self.assertEqual(
            service_module._run_steps(self.service._summary_steps(plan)),
            self.service._summary(plan),
        )

    async def test_a_quarantine_at_the_in_row_yield_drops_the_row(self) -> None:
        first, events = self.at_first_row(lambda: self.quarantine(_plan_id(1)))
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped(first, events, page)
        self.assertEqual(page["projection_index"]["status"], "current")

    async def test_a_quarantine_at_the_manual_in_row_yield_drops_the_row(self) -> None:
        # The generator driven by hand: the first yield is the first row's
        # in-row yield, so the quarantine lands exactly there.
        events = self.watch()
        walk = self.service._plan_page_walk("", 5, cursor="", page_budget_chars=None)
        next(walk)
        self.assertEqual(events, [("load", _plan_id(1))])
        self.quarantine(_plan_id(1))
        while True:
            try:
                next(walk)
            except StopIteration as stop:
                page = stop.value
                break
        self.assert_dropped(_plan_id(1), events, page)

    async def test_a_record_gone_before_its_fence_drops_the_row(self) -> None:
        # Removed after the load but before the fence is taken: a missing
        # fence is never trusted, so the loaded copy is not summarised.
        def remove(plan_id: str) -> None:
            if plan_id == _plan_id(1):
                os.remove(self.root / f"{plan_id}.json")

        events = self.watch(remove)
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped(_plan_id(1), events, page)

    async def test_a_save_of_another_plan_at_the_yield_drops_the_row(self) -> None:
        # Only the store generation moves: the row's own stamp and the
        # quarantine generation are unchanged.
        repository = self.service.repository
        before = {}

        def save_other() -> None:
            before.update(
                generation=repository.generation,
                quarantine=repository.quarantine_generation,
                stamp=os.stat(self.root / f"{_plan_id(1)}.json").st_mtime_ns,
            )
            repository.save(repository.get(_plan_id(20)))

        first, events = self.at_first_row(save_other)
        page = await self.service.async_list_plans("", 5)
        self.assertGreater(repository.generation, before["generation"])
        self.assertEqual(repository.quarantine_generation, before["quarantine"])
        self.assertEqual(
            os.stat(self.root / f"{first}.json").st_mtime_ns, before["stamp"]
        )
        self.assert_dropped(first, events, page)

    async def test_a_quarantine_generation_move_alone_drops_the_row(self) -> None:
        # An empty restoration moves only the quarantine generation.
        repository = self.service.repository
        before = {}

        def restore() -> None:
            before.update(
                generation=repository.generation,
                quarantine=repository.quarantine_generation,
            )
            self.assertEqual(
                repository.restore_quarantined_records()["restored"], 0
            )

        first, events = self.at_first_row(restore)
        page = await self.service.async_list_plans("", 5)
        self.assertEqual(repository.generation, before["generation"])
        self.assertGreater(repository.quarantine_generation, before["quarantine"])
        self.assert_dropped(first, events, page)

    async def test_a_rewrite_at_the_in_row_yield_drops_the_row(self) -> None:
        def rewrite() -> None:
            _write_record(self.root, _plan_id(1), title="synthetic rewritten")

        first, events = self.at_first_row(rewrite)
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped(first, events, page)

    async def test_a_retire_at_the_in_row_yield_drops_the_row(self) -> None:
        _write_record(
            self.root,
            _plan_id(1),
            dry_run_results={
                "effect_profile": {
                    "effect_projection_model": "synthetic-pre-fix",
                    "effect_data": ["synthetic"],
                }
            },
        )

        def retire() -> None:
            counts = self.service.repository.retire_pre_fix_effect_records()
            self.assertEqual(counts["removed"], 1)

        first, events = self.at_first_row(retire)
        page = await self.service.async_list_plans("", 5)
        self.assert_dropped(first, events, page)

    async def test_a_quarantine_generation_change_at_the_yield_drops_the_row(self) -> None:
        # Another record quarantined: the store's quarantine generation
        # moves, so the row is not trusted either.
        first, events = self.at_first_row(lambda: self.quarantine(_plan_id(20)))
        page = await self.service.async_list_plans("", 5)
        self.assertNotIn(("summary", first), events)
        self.assertNotIn(first, [row["plan_id"] for row in page["plans"]])
        self.assertIn(_plan_id(2), [row["plan_id"] for row in page["plans"]])
        self.assertEqual(page["returned"], 5)
        self.assertIs(page["partial"], True)
        # R1-01: the quarantined plan also left the list during the walk, so
        # it is counted with the dropped row.
        self.assertEqual(page["moved_candidates"], 2)

    async def test_a_row_with_no_concurrent_change_is_unaffected(self) -> None:
        sync_page = self.page(limit=5)
        async_page = await self.service.async_list_plans("", 5)
        self.assertEqual(async_page, sync_page)
        self.assertNotIn("moved_candidates", async_page)
        self.assertIs(async_page["partial"], False)
        self.assertEqual(async_page["returned"], 5)

    async def test_a_stale_async_page_matches_the_stale_sync_page(self) -> None:
        self.stale_projection()
        sync_page = self.page(limit=5)
        async_page = await self.service.async_list_plans("", 5)
        self.assertNotIn("moved_candidates", async_page)
        self.assertEqual(async_page["plans"], sync_page["plans"])
        self.assertIs(async_page["partial"], True)
        self.assertEqual(async_page["projection_index"]["status"], "rebuilding")

    async def test_the_loop_runs_between_a_rows_load_and_its_summary(self) -> None:
        loop = asyncio.get_running_loop()
        events = None

        def at_load(plan_id: str) -> None:
            loop.call_soon(events.append, ("loop", plan_id))

        events = self.watch(at_load)
        await self.service.async_list_plans("", 2)
        first, second = _plan_id(1), _plan_id(2)
        self.assertEqual(
            events,
            [
                ("load", first), ("loop", first), ("summary", first),
                ("load", second), ("loop", second), ("summary", second),
            ],
        )

    async def test_the_loop_runs_between_skipped_candidates(self) -> None:
        # Every candidate is filtered out, so no row reaches the in-row
        # yield; only the yield after each candidate lets the loop run.
        loop = asyncio.get_running_loop()
        events = []
        real = ChangeGovernanceService._plan_list_candidate

        def candidate(service, plan_id, *args, **kwargs):
            events.append(("load", plan_id))
            loop.call_soon(events.append, ("loop", plan_id))
            return real(service, plan_id, *args, **kwargs)

        with patch.object(
            ChangeGovernanceService, "_plan_list_candidate", candidate
        ), patch.object(
            ChangeGovernanceService,
            "_effective_plan_status",
            lambda service, plan: "synthetic_other",
        ):
            page = await self.service.async_list_plans("applied", 5)
        self.assertEqual(page["returned"], 0)
        expected = []
        for index in range(1, self.PLANS + 1):
            expected += [("load", _plan_id(index)), ("loop", _plan_id(index))]
        self.assertEqual(events, expected)

    async def test_the_sync_page_never_counts_moved_rows(self) -> None:
        page = self.page(limit=5)
        self.assertNotIn("moved_candidates", page)

    async def test_cancelling_the_async_page_closes_the_walk(self) -> None:
        real = ChangeGovernanceService._plan_page_walk
        walks = []

        def walk(service, *args, **kwargs):
            walks.append(real(service, *args, **kwargs))
            return walks[-1]

        with patch.object(ChangeGovernanceService, "_plan_page_walk", walk):
            task = asyncio.create_task(self.service.async_list_plans("", 5))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertIsNotNone(walks[0].gi_frame)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNone(walks[0].gi_frame)


class EndOfWalkTests(_Store):
    """R1-01: the yields between rows let the loop save, add or remove
    plans after a row was appended. ``current`` with ``partial: false`` is
    returned only when nothing moved during the walk: after its last yield
    the walk re-checks every appended row's fence, the index currency and
    the candidate list."""

    def after_first_append(self, edit):
        """Run ``edit`` from the loop at the yield after the first row is
        appended (outside ``_fenced_plan_list_row``)."""

        loop = asyncio.get_running_loop()
        appended = []
        real = ChangeGovernanceService._fenced_plan_list_row

        def fenced(service, plan_id, *args):
            row = yield from real(service, plan_id, *args)
            if not appended:
                appended.append(plan_id)
                loop.call_soon(edit)
            return row

        active = patch.object(
            ChangeGovernanceService, "_fenced_plan_list_row", fenced
        )
        active.start()
        self.addCleanup(active.stop)
        return appended

    def assert_not_complete(self, page) -> None:
        self.assertFalse(
            page["projection_index"]["status"] == "current"
            and page["partial"] is False
        )
        self.assertIs(page["partial"], True)

    def retitle(self, plan_id: str) -> None:
        repository = self.service.repository
        plan = repository.get(plan_id)
        plan.title = "synthetic saved title"
        repository.save(plan)

    async def test_a_save_after_the_last_row_drops_the_row(self) -> None:
        first = _plan_id(1)
        appended = self.after_first_append(lambda: self.retitle(first))
        page = await self.service.async_list_plans("", 1)
        self.assertEqual(appended, [first])
        self.assertEqual(
            self.service.repository.get(first).title, "synthetic saved title"
        )
        self.assert_not_complete(page)
        self.assertEqual(page["plans"], [])
        self.assertEqual(page["moved_candidates"], 1)

    async def test_a_save_between_rows_drops_the_rows_appended_before_it(
        self,
    ) -> None:
        repository = self.service.repository
        first = _plan_id(1)
        appended = self.after_first_append(
            lambda: repository.save(repository.get(_plan_id(20)))
        )
        page = await self.service.async_list_plans("", 5)
        self.assertEqual(appended, [first])
        self.assert_not_complete(page)
        listed = [row["plan_id"] for row in page["plans"]]
        self.assertEqual(listed, [_plan_id(index) for index in range(2, 6)])
        self.assertEqual(page["moved_candidates"], 1)

    async def test_a_fence_move_with_no_store_save_after_the_last_row_drops_the_row(
        self,
    ) -> None:
        # The end-of-walk recheck compares the whole fence, not only the
        # store generation. Each change below, on its own walk, leaves the
        # store generation alone and still drops the row: an empty
        # restoration moves only the quarantine generation; an external
        # touch moves only the record file's stamp.
        repository = self.service.repository
        first = _plan_id(1)
        path = self.root / f"{first}.json"

        def restore() -> None:
            self.assertEqual(
                repository.restore_quarantined_records()["restored"], 0
            )

        def touch() -> None:
            state = os.stat(path)
            os.utime(
                path, ns=(state.st_atime_ns, state.st_mtime_ns + 1_000_000_000)
            )

        edit = []
        appended = self.after_first_append(lambda: edit[0]())
        for name, change in (("quarantine", restore), ("stamp", touch)):
            with self.subTest(change=name):
                edit[:] = [change]
                appended.clear()
                before = (
                    repository.generation,
                    repository.quarantine_generation,
                    os.stat(path).st_mtime_ns,
                )
                page = await self.service.async_list_plans("", 1)
                after = (
                    repository.generation,
                    repository.quarantine_generation,
                    os.stat(path).st_mtime_ns,
                )
                self.assertEqual(appended, [first])
                self.assertEqual(after[0], before[0])
                if name == "quarantine":
                    self.assertGreater(after[1], before[1])
                    self.assertEqual(after[2], before[2])
                else:
                    self.assertEqual(after[1], before[1])
                    self.assertNotEqual(after[2], before[2])
                self.assertEqual(page["projection_index"]["status"], "current")
                self.assert_not_complete(page)
                self.assertEqual(page["plans"], [])
                self.assertEqual(page["moved_candidates"], 1)

    async def test_a_new_plan_file_after_the_last_row_says_rebuilding(
        self,
    ) -> None:
        new_id = _plan_id(self.PLANS + 5)
        appended = self.after_first_append(lambda: self.drop_external(new_id))
        page = await self.service.async_list_plans("", 1)
        self.assertEqual(appended, [_plan_id(1)])
        self.assert_not_complete(page)
        self.assertEqual(page["projection_index"]["status"], "rebuilding")
        # The single-flight job publishes the new plan.
        self.assertIsNotNone(self.service.projection_rebuild_job())
        await self.finish_rebuild()
        self.assertIn(new_id, self.service.repository.navigation_plan_ids())

    async def test_a_candidate_leaving_mid_walk_marks_an_empty_page_partial(
        self,
    ) -> None:
        # Every candidate is filtered out, so no row is appended and no
        # fence is taken; only the candidate list changed. The candidate
        # removed is one the walk has already examined.
        loop = asyncio.get_running_loop()
        real = ChangeGovernanceService._plan_list_candidate
        seen = []
        victim = _plan_id(1)  # first in index order

        def quarantine() -> None:
            (self.root / f"{victim}.json").write_text("{", encoding="utf-8")
            with self.assertRaises(Exception):
                self.service.repository.get(victim)

        def candidate(service, plan_id, *args, **kwargs):
            if not seen:
                loop.call_soon(quarantine)
            seen.append(plan_id)
            return real(service, plan_id, *args, **kwargs)

        with patch.object(
            ChangeGovernanceService, "_plan_list_candidate", candidate
        ), patch.object(
            ChangeGovernanceService,
            "_effective_plan_status",
            lambda service, plan: "synthetic_other",
        ):
            page = await self.service.async_list_plans("applied", 1)
        self.assertEqual(seen[0], victim)
        self.assertTrue(self.service.repository.navigation_current())
        self.assertEqual(page["returned"], 0)
        self.assert_not_complete(page)
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertEqual(page["moved_candidates"], 1)

    async def test_the_manual_walk_rechecks_after_its_last_yield(self) -> None:
        # By hand: the third yield of a one-row page is the one after the
        # row is appended; a save there still drops the row.
        walk = self.service._plan_page_walk("", 1, cursor="", page_budget_chars=None)
        for _ in range(3):
            next(walk)
        self.retitle(_plan_id(1))
        with self.assertRaises(StopIteration) as done:
            next(walk)
        page = done.exception.value
        self.assert_not_complete(page)
        self.assertEqual(page["plans"], [])
        self.assertEqual(page["moved_candidates"], 1)

    async def test_a_quiet_walk_stays_current_and_complete(self) -> None:
        appended = self.after_first_append(lambda: None)
        page = await self.service.async_list_plans("", 5)
        self.assertEqual(appended, [_plan_id(1)])
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assertIs(page["partial"], False)
        self.assertEqual(page["returned"], 5)
        self.assertNotIn("moved_candidates", page)

    async def test_a_reordered_candidate_list_marks_the_page_partial(
        self,
    ) -> None:
        # The same plans in another order: no plan joined or left and no
        # appended row's record moved, yet the page was cut from a list that
        # is no longer the published one.
        repository = self.service.repository
        real = repository.published_navigation_plan_ids
        reordered = []

        def published(*args, **kwargs):
            ids = real(*args, **kwargs)
            return type(ids)(reversed(ids)) if reordered else ids

        active = patch.object(
            repository, "published_navigation_plan_ids", published
        )
        active.start()
        self.addCleanup(active.stop)
        appended = self.after_first_append(lambda: reordered.append(True))
        page = await self.service.async_list_plans("", 5)
        self.assertEqual(appended, [_plan_id(1)])
        self.assertEqual(reordered, [True])
        self.assertEqual(page["projection_index"]["status"], "current")
        self.assert_not_complete(page)
        self.assertEqual(page["returned"], 5)
        self.assertEqual(page["moved_candidates"], 1)


class DueWorkHopTests(_Store):
    """Ruling (ii)(a): the hop between two slices runs a whole loop
    iteration, so a task woken by a timer or by I/O that came due during a
    slice runs before the next slice, whatever the number of ``sleep(0)``
    steps such a wakeup takes."""

    async def timer_woken_task(self, order):
        """A task parked on a future that a timer resolves. Returns the
        trigger, which arms the timer from inside a slice."""

        loop = asyncio.get_running_loop()
        gate = loop.create_future()

        async def woken() -> None:
            await gate
            order.append("woken task")

        self.task(woken())
        await asyncio.sleep(0)  # parked on the gate

        def trigger() -> None:
            loop.call_later(0, gate.set_result, None)
            time.sleep(0.002)  # due before the slice ends, not tied with the hop

        return trigger

    async def io_woken_task(self, order):
        """A task parked in ``sock_recv`` on a socketpair. Returns the
        trigger, which writes the byte from inside a slice."""

        loop = asyncio.get_running_loop()
        reader, writer = socket.socketpair()
        self.addCleanup(reader.close)
        self.addCleanup(writer.close)
        reader.setblocking(False)

        async def woken() -> None:
            await loop.sock_recv(reader, 1)
            order.append("woken task")

        self.task(woken())
        await asyncio.sleep(0)  # parked on the reader

        def trigger() -> None:
            writer.send(b"x")
            time.sleep(0.002)

        return trigger

    def task(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)

        def stop() -> None:
            task.cancel()

        self.addCleanup(stop)

    def watch_list(self, order, trigger) -> None:
        real_candidate = ChangeGovernanceService._plan_list_candidate
        real_summary = ChangeGovernanceService._plan_list_summary

        def candidate(service, plan_id, *args, **kwargs):
            plan = real_candidate(service, plan_id, *args, **kwargs)
            order.append(f"load {plan_id}")
            if plan_id == _plan_id(1):
                trigger()
            return plan

        def summary(service, plan, failures):
            order.append(f"summary {plan.plan_id}")
            return real_summary(service, plan, failures)

        for active in (
            patch.object(ChangeGovernanceService, "_plan_list_candidate", candidate),
            patch.object(ChangeGovernanceService, "_plan_list_summary", summary),
        ):
            active.start()
            self.addCleanup(active.stop)

    async def run_list(self, make_trigger) -> list[str]:
        order = []
        self.watch_list(order, await make_trigger(order))
        await self.service.async_list_plans("", 2)
        return order

    async def run_job(self, make_trigger) -> list[str]:
        order = []
        trigger = await make_trigger(order)
        real = ChangeGovernanceService._projection_failure_for_plan
        slices = []

        def projection(service, plan, *args, **kwargs):
            slices.append(plan.plan_id)
            order.append(f"slice {len(slices)}")
            if len(slices) == 1:
                trigger()
            return real(service, plan, *args, **kwargs)

        with patch.object(
            ChangeGovernanceService, "_projection_failure_for_plan", projection
        ):
            self.stale_projection()
            self.page()
            await self.finish_rebuild()
        return order

    async def test_a_timer_woken_task_runs_between_two_list_slices(self) -> None:
        order = await self.run_list(self.timer_woken_task)
        first = _plan_id(1)
        self.assertEqual(
            order[:3], [f"load {first}", "woken task", f"summary {first}"]
        )

    async def test_an_io_woken_task_runs_between_two_list_slices(self) -> None:
        order = await self.run_list(self.io_woken_task)
        first = _plan_id(1)
        self.assertEqual(
            order[:3], [f"load {first}", "woken task", f"summary {first}"]
        )

    async def test_a_timer_woken_task_runs_between_two_job_slices(self) -> None:
        order = await self.run_job(self.timer_woken_task)
        self.assertEqual(order[:3], ["slice 1", "woken task", "slice 2"])

    async def test_an_io_woken_task_runs_between_two_job_slices(self) -> None:
        order = await self.run_job(self.io_woken_task)
        self.assertEqual(order[:3], ["slice 1", "woken task", "slice 2"])

    async def test_cancelling_the_hop_cancels_its_timer(self) -> None:
        loop = asyncio.get_running_loop()
        handles = []
        real = loop.call_later

        def call_later(*args, **kwargs):
            handles.append(real(*args, **kwargs))
            return handles[-1]

        with patch.object(loop, "call_later", call_later):
            task = asyncio.create_task(service_module._yield_to_due_work())
            await asyncio.sleep(0)  # the hop is armed and awaited
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].cancelled())

    async def test_the_hop_returns_after_one_loop_iteration(self) -> None:
        # Nothing else due: the hop costs one iteration, not a wait.
        loop = asyncio.get_running_loop()
        delays = []
        real = loop.call_later

        def call_later(delay, *args, **kwargs):
            delays.append(delay)
            return real(delay, *args, **kwargs)

        with patch.object(loop, "call_later", call_later):
            await service_module._yield_to_due_work()
        # HAMCP-827: the one timer is zero-delay. Read the delay rather than time the hop.
        self.assertEqual(delays, [0])


class ToolBoundaryTests(_Store):
    """G12: the tool path returns the page on the loop, without a scan."""

    async def test_the_tool_serves_a_stale_list_at_once(self) -> None:
        # J-D1a: the served tool awaits the page built in slices.
        from ha_mcp_engineering.tools import governance as tools

        self.stale_projection()
        scans = self.service.repository.full_history_scan_count
        sync_calls = []
        real_sync = self.service.list_plans

        def sync_page(*args, **kwargs):
            sync_calls.append(args)
            return real_sync(*args, **kwargs)

        # The page yields, so the rebuild job it starts would scan inside
        # the call; it is held until the call returns.
        release = asyncio.Event()
        run = self.service._run_projection_rebuild

        async def held() -> None:
            await release.wait()
            await run()

        with patch.object(tools.GOVERNANCE, "require", lambda: self.service), \
                patch.object(self.service, "list_plans", sync_page), \
                patch.object(self.service, "_run_projection_rebuild", held):
            try:
                text = await tools.list_change_plans(limit=5)
            finally:
                release.set()
        self.assertEqual(sync_calls, [])
        self.assertEqual(self.service.repository.full_history_scan_count, scans)
        data = json.loads(text)["data"]
        self.assertEqual(data["projection_index"]["status"], "rebuilding")
        self.assertEqual(data["returned"], 5)

    async def test_run_structured_awaits_an_awaitable_action(self) -> None:
        async def action():
            return {"synthetic": True}

        text = await run_structured("synthetic", "synthetic", action)
        self.assertEqual(json.loads(text)["data"], {"synthetic": True})


class ContractTextTests(unittest.TestCase):
    """The written contract says what ``projection_index`` and ``partial`` mean."""

    def test_the_contract_explains_projection_index_and_partial(self) -> None:
        text = (BETA_DIR / "OBSERVABILITY.md").read_text(encoding="utf-8")
        start = text.index("`list_change_plans` projection index (HAMCP-738)")
        section = text[start:text.index("\n## ", start + 1)]
        self.assertIn("`partial: true` also covers a stale failure set", section)
        for phrase in ('"rebuilding"', '"current"', "published_at_rebuild",
                       "vanished_candidates", "moved_candidates"):
            self.assertIn(phrase, section)

    def test_the_contract_explains_the_records_page(self) -> None:
        text = (BETA_DIR / "OBSERVABILITY.md").read_text(encoding="utf-8")
        start = text.index("`list_change_plans` projection index (HAMCP-738)")
        section = text[start:text.index("\n## ", start + 1)]
        for phrase in ("never starts the rebuild job", "never writes",
                       '"Rebuilding"', '"Index stale; the next plan list rebuilds it"',
                       "health reports the\ncause"):
            self.assertIn(phrase, section)


STALE_TEXT = ("Index stale; the next plan list rebuilds it. These plans are not "
              "listed until then.")
REBUILDING_TEXT = ("Rebuilding: the plan index is being rebuilt, so these plans "
                   "are not listed. Reload this page when it finishes.")
PLANS_HEADING = "<h2>Plans that could not be projected</h2>"


class RecordsInboxTests(Hamcp253IngressCase):
    """J-D1a (D56): GET /records never scans a stale plan index on the loop,
    never starts the rebuild job and stays write-free; it says why the plans
    are not listed. Off the loop the stored plans are read, as before."""

    async def stale(self):
        (plan_id,) = await self.projection_failed_plans()
        # A navigation rebuild after the projection pass: the index is stale.
        self.service.repository.rebuild_navigation_index()
        self.addAsyncCleanup(self.service.aclose_projection_rebuild)
        return plan_id

    async def get_records(self):
        repository = self.service.repository
        reads = []
        real = repository.read_all_for_inspection

        def read_all(*args, **kwargs):
            reads.append(args)
            return real(*args, **kwargs)

        before = tree(repository.root)
        app = self.mount()
        with patch.object(repository, "read_all_for_inspection", read_all):
            async with ingress_client(app) as client:
                with no_home_assistant(self):
                    response = await client.get("/records")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(tree(repository.root), before)
        return response.text, reads

    async def test_a_stale_index_is_reported_and_never_scanned(self) -> None:
        plan_id = await self.stale()
        scans = self.service.repository.full_history_scan_count
        html, reads = await self.get_records()
        self.assertIn(f"{PLANS_HEADING}<p>{STALE_TEXT}</p>", html)
        self.assertNotIn(plan_id, html)
        self.assertNotIn("<p>None.</p><h2>Execution", html)
        self.assertIn("<h2>Execution tasks requiring manual review</h2>", html)
        self.assertEqual(reads, [])
        self.assertEqual(self.service.repository.full_history_scan_count, scans)
        self.assertIsNone(self.service.projection_rebuild_job())

    async def test_a_running_rebuild_is_reported(self) -> None:
        plan_id = await self.stale()
        release = asyncio.Event()
        run = self.service._run_projection_rebuild

        async def held() -> None:
            await release.wait()
            await run()

        with patch.object(self.service, "_run_projection_rebuild", held):
            self.service._start_projection_rebuild()
            job = self.service.projection_rebuild_job()
            try:
                html, reads = await self.get_records()
            finally:
                release.set()
        self.assertIn(f"{PLANS_HEADING}<p>{REBUILDING_TEXT}</p>", html)
        self.assertNotIn(plan_id, html)
        self.assertEqual(reads, [])
        # The page neither started nor replaced the job.
        self.assertIs(self.service.projection_rebuild_job(), job)

    async def test_a_current_index_lists_the_plans(self) -> None:
        (plan_id,) = await self.projection_failed_plans()
        self.assertNotIn(
            "projection_failed_plans_status", self.service.stuck_governance_records()
        )
        html, reads = await self.get_records()
        self.assertIn(f"{plan_id}</a> — unacknowledged</li>", html)
        self.assertNotIn(STALE_TEXT, html)
        self.assertEqual(reads, [])

    async def test_off_the_loop_the_stored_plans_are_read(self) -> None:
        plan_id = await self.stale()
        stuck = await asyncio.to_thread(self.service.stuck_governance_records)
        self.assertNotIn("projection_failed_plans_status", stuck)
        self.assertEqual(stuck["projection_failed_plans"]["unacknowledged_ids"], [plan_id])
        on_loop = self.service.stuck_governance_records()
        self.assertEqual(on_loop["projection_failed_plans_status"], "stale")
        self.assertEqual(on_loop["projection_failed_plans"]["unacknowledged_ids"], [])
        self.assertEqual(on_loop["projection_failed_plans"]["unacknowledged_count"], 0)
        self.assertIsNone(self.service.projection_rebuild_job())

    async def test_an_unknown_status_never_lists_plans(self) -> None:
        plan_id = await self.stale()
        real = self.service.stuck_governance_records

        def unknown():
            records = real()
            records["projection_failed_plans_status"] = "synthetic-unknown"
            records["projection_failed_plans"]["unacknowledged_ids"] = [plan_id]
            return records

        with patch.object(self.service, "stuck_governance_records", unknown):
            html, _reads = await self.get_records()
        self.assertIn(f"{PLANS_HEADING}<p>{STALE_TEXT}</p>", html)
        self.assertNotIn(plan_id, html)

    async def test_the_unavailable_page_names_health(self) -> None:
        def broken():
            raise RuntimeError("synthetic")

        app = self.mount()
        with patch.object(self.service, "stuck_governance_records", broken):
            async with ingress_client(app) as client:
                with no_home_assistant(self):
                    response = await client.get("/records")
        self.assertEqual(response.status_code, 503)
        self.assertIn(
            "<p>The stuck-record list could not be built. Health reports the "
            "cause.</p>",
            response.text,
        )
        self.assertNotIn("could not be read", response.text)


if __name__ == "__main__":
    unittest.main()
