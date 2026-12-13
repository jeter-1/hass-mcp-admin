"""HAMCP-736: the handoff governance section reads a bounded plan set.

The handoff provider runs on the event loop. Before HAMCP-736 it listed and
resolved every persisted plan on each fetch. It now loads requested ids
directly, takes the newest plans from the navigation index only while that
index is current, and reads the projection index through a public accessor
that never rebuilds it. An unknown or unreadable plan is omitted and disclosed
on the coverage row (F1) instead of failing the section.

Each guard has a mutant: the module source is rewritten in memory (the file
on disk is never changed) and the same scenario must then fail its check.
All plans are synthetic.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from ha_mcp_engineering.governance import service as service_module
from ha_mcp_engineering.governance import storage as storage_module
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.handoff import provider as provider_module
from ha_mcp_engineering.handoff.provider import EngineeringHandoffProvider
from ha_mcp_engineering.observability import capture_classified_outcomes

from tests.test_governance import Clock, FakeGateway

PLAN_COUNT = 45
# Projection failures inside the newest 20, so the newest read must skip them.
FAILED_INDEXES = (43, 40)
NEWEST = 20


def automation(index: int) -> dict:
    return {
        "alias": f"Synthetic automation {index}",
        "trigger": [
            {
                "platform": "state",
                "entity_id": f"binary_sensor.synthetic_motion_{index}",
                "to": "on",
            }
        ],
        "action": [
            {
                "service": "light.turn_on",
                "target": {"entity_id": f"light.synthetic_{index}"},
            }
        ],
    }


async def _populate(root: Path) -> tuple[list[str], dict]:
    clock = Clock()
    gateway = FakeGateway(
        {f"synthetic_{index}": automation(index) for index in range(PLAN_COUNT)}
    )
    service = ChangeGovernanceService(
        ChangePlanRepository(root), gateway, now=clock
    )
    plan_ids = []
    for index in range(PLAN_COUNT):
        proposed = automation(index)
        proposed["alias"] = f"Synthetic proposed {index}"
        created = await service.create_plan(
            title=f"Synthetic plan {index}",
            description="HAMCP-736 synthetic fixture",
            operation="update_automation",
            automation_id=f"synthetic_{index}",
            proposed_config=proposed,
        )
        plan_ids.append(created["plan_id"])
        clock.advance(seconds=30)
    for index in FAILED_INDEXES:
        # An approval-sequence failure, as in the beta 9 compatibility test.
        path = root / f"{plan_ids[index]}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["approval"]["state"] = "consumed"
        record["approval"]["bundle_state"] = "consumed"
        record["approval"]["consumed_at"] = record["updated_at"]
        path.write_text(
            json.dumps(record, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
    return plan_ids, {"clock": clock.value}


def _load_mutant(module, old: str, new: str):
    path = Path(module.__file__)
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise AssertionError(f"mutant anchor found {source.count(old)} times")
    package = module.__name__.rsplit(".", 1)[0]
    name = f"{package}._hamcp736_mutant"
    spec = importlib.util.spec_from_loader(name, loader=None)
    mutant = importlib.util.module_from_spec(spec)
    mutant.__package__ = package
    mutant.__file__ = str(path)
    sys.modules[name] = mutant
    try:
        exec(
            compile(source.replace(old, new), f"{path}<mutant>", "exec"),
            mutant.__dict__,
        )
    finally:
        del sys.modules[name]
    return mutant


class RuntimeShim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


class BoundedGovernanceReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._template_dir = tempfile.TemporaryDirectory()
        cls.template = Path(cls._template_dir.name) / "plans"
        cls.plan_ids, meta = asyncio.run(_populate(cls.template))
        cls.clock_value = meta["clock"]
        cls.failed_ids = frozenset(cls.plan_ids[i] for i in FAILED_INDEXES)

    @classmethod
    def tearDownClass(cls):
        cls._template_dir.cleanup()

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name) / "plans"
        shutil.copytree(self.template, self.root)

    # -- helpers -----------------------------------------------------------

    def fresh(self, *, repository_class=ChangePlanRepository,
              service_class=ChangeGovernanceService):
        """A repository and service over the files, as after a restart."""

        clock = Clock()
        clock.value = self.clock_value
        repository = repository_class(self.root)
        service = service_class(repository, FakeGateway({}), now=clock)
        return repository, service

    @staticmethod
    def counters(repository, service):
        return {
            "records_deserialized": repository.records_deserialized,
            "full_history_scan_count": repository.full_history_scan_count,
            "index_rebuild_count": repository.index_rebuild_count,
            "index_invalidation_count": repository.index_invalidation_count,
            "projection_rebuilds": service._projection_index_rebuild_count,
        }

    def run_section(self, service, change_plan_ids=(), *, module=provider_module):
        provider = module.EngineeringHandoffProvider(
            governance=RuntimeShim(service),
            incident=None,
            dependency_index=None,
            rest_client=None,
            health=None,
        )
        return provider._governance_plans(
            {"change_plan_ids": list(change_plan_ids)}
        )

    def old_path(self):
        """The pre-HAMCP-736 result: every plan resolved, then filtered."""

        repository, service = self.fresh()
        plans, failures = service._resolved_plans_with_projection_failures()
        return plans, failures

    def stale_navigation(self, repository):
        # An external writer changed the store directory.
        state = self.root.stat()
        os.utime(
            self.root,
            ns=(state.st_atime_ns, state.st_mtime_ns + 1_000_000_000),
        )
        self.assertTrue(repository._navigation_stale())

    def corrupt(self, plan_id):
        (self.root / f"{plan_id}.json").write_text("{", encoding="utf-8")

    # -- bounded newest read (C1) -------------------------------------------

    def check_bounded_newest(self, module=provider_module, **classes):
        repository, service = self.fresh(**classes)
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service, module=module)
        after = self.counters(repository, service)
        self.assertEqual(len(plans), NEWEST)
        self.assertLessEqual(
            after["records_deserialized"] - before["records_deserialized"],
            NEWEST + len(FAILED_INDEXES),
        )
        for key in (
            "full_history_scan_count",
            "index_rebuild_count",
            "index_invalidation_count",
            "projection_rebuilds",
        ):
            self.assertEqual(after[key], before[key], key)
        return plans, coverage

    def test_newest_read_is_bounded_and_never_scans(self):
        self.check_bounded_newest()

    def test_mutant_full_scan_newest_read_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "candidates = service.repository.current_navigation_plan_ids(\n"
            "                    limit=_NEWEST_PLAN_LIMIT + extra\n"
            "                )",
            # The pre-HAMCP-736 read: resolve every plan, then take the head.
            "candidates = [plan.plan_id for plan in"
            " service._resolved_plans_with_projection_failures()[0]]",
        )
        with self.assertRaises(AssertionError):
            self.check_bounded_newest(module=mutant)

    # -- same plans and order as the old path --------------------------------

    def test_newest_matches_old_path_with_projection_failures(self):
        old_plans, old_failures = self.old_path()
        _repository, service = self.fresh()
        plans, coverage = self.run_section(service)
        self.assertEqual(
            [plan.plan_id for plan in plans],
            [plan.plan_id for plan in old_plans[:NEWEST]],
        )
        self.assertTrue(self.failed_ids.isdisjoint(p.plan_id for p in plans))
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(coverage.failed_items, len(old_failures))
        self.assertEqual(
            coverage.failure_category, "governance_projection_failure"
        )
        self.assertEqual(
            coverage.coverage_limitations, ["governance_projection_failure"]
        )

    def test_mutant_without_failure_headroom_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "limit=_NEWEST_PLAN_LIMIT + extra",
            "limit=_NEWEST_PLAN_LIMIT",
        )
        _repository, service = self.fresh()
        plans, _coverage = self.run_section(service, module=mutant)
        self.assertLess(len(plans), NEWEST)

    def test_requested_matches_old_path_including_old_plan(self):
        # C3: a requested plan older than the newest 20 is still returned.
        requested = [
            self.plan_ids[2],
            self.plan_ids[44],
            self.plan_ids[FAILED_INDEXES[0]],
            self.plan_ids[10],
            self.plan_ids[2],
        ]
        old_plans, old_failures = self.old_path()
        expected = [p.plan_id for p in old_plans if p.plan_id in set(requested)]
        repository, service = self.fresh()
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service, requested)
        after = self.counters(repository, service)
        self.assertEqual([plan.plan_id for plan in plans], expected)
        self.assertEqual(
            [plan.plan_id for plan in plans],
            [self.plan_ids[44], self.plan_ids[10], self.plan_ids[2]],
        )
        self.assertEqual(coverage.failed_items, len(old_failures))
        self.assertLessEqual(
            after["records_deserialized"] - before["records_deserialized"],
            len(set(requested)),
        )
        self.assertEqual(
            after["full_history_scan_count"], before["full_history_scan_count"]
        )

    def test_mutant_unsorted_requested_plans_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                plans.sort(key=lambda plan: plan.plan_id)\n"
            "                plans.sort(key=lambda plan: plan.created_at, reverse=True)\n",
            "",
        )
        _repository, service = self.fresh()
        plans, _coverage = self.run_section(
            service,
            [self.plan_ids[2], self.plan_ids[44], self.plan_ids[10]],
            module=mutant,
        )
        self.assertNotEqual(
            [plan.plan_id for plan in plans],
            [self.plan_ids[44], self.plan_ids[10], self.plan_ids[2]],
        )

    # -- F1: unknown and unreadable plans are per id --------------------------

    def check_unknown_requested(self, module=provider_module):
        unknown = "0" * 32
        _repository, service = self.fresh()
        plans, coverage = self.run_section(
            service, [unknown, self.plan_ids[5]], module=module
        )
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[5]])
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("requested_plan_not_found", coverage.coverage_limitations)
        self.assertIn(
            "1 requested governance plan(s) were not found.", coverage.warnings
        )
        self.assertFalse(any(unknown in warning for warning in coverage.warnings))
        # Not found is a disclosed omission, not a read failure.
        self.assertEqual(coverage.failure_category, "governance_projection_failure")
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES))

    def test_unknown_requested_id_keeps_valid_row_and_section_partial(self):
        self.check_unknown_requested()

    def test_mutant_unknown_requested_fails_section_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                        missing[origin] += 1\n"
            "                        return None\n",
            "                        raise\n",
        )
        with self.assertRaises(AssertionError):
            self.check_unknown_requested(module=mutant)

    def test_mutant_unknown_requested_reported_complete_is_detected(self):
        mutant = _load_mutant(
            provider_module, "        if missing[origin]:\n", "        if False:\n"
        )
        with self.assertRaises(AssertionError):
            self.check_unknown_requested(module=mutant)

    def test_unknown_requested_id_keeps_the_not_found_metric(self):
        # Architect ruling A2: keep the metric; no repository pre-check.
        _repository, service = self.fresh()
        with capture_classified_outcomes() as captured:
            self.run_section(service, ["0" * 32, self.plan_ids[5]])
        self.assertEqual(captured, ["change_plan_not_found"])

    def test_unknown_requested_alone_is_partial_without_failure(self):
        # A store with no projection failures, so only F1 disclosure remains.
        for index in FAILED_INDEXES:
            (self.root / f"{self.plan_ids[index]}.json").unlink()
        _repository, service = self.fresh()
        plans, coverage = self.run_section(
            service, ["0" * 32, self.plan_ids[5]]
        )
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[5]])
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(
            coverage.coverage_limitations, ["requested_plan_not_found"]
        )
        self.assertIsNone(coverage.failure_category)
        self.assertEqual(coverage.failed_items, 0)
        self.assertFalse(coverage.actual_failure)

    def check_unreadable_requested(self, module=provider_module):
        repository, service = self.fresh()
        self.corrupt(self.plan_ids[7])
        plans, coverage = self.run_section(
            service, [self.plan_ids[7], self.plan_ids[5]], module=module
        )
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[5]])
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("requested_plan_unreadable", coverage.coverage_limitations)
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES) + 1)
        self.assertFalse((self.root / f"{self.plan_ids[7]}.json").exists())

    def test_unreadable_requested_id_is_omitted_and_counted(self):
        self.check_unreadable_requested()

    def test_mutant_unreadable_requested_fails_section_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                        unreadable[origin] += 1\n"
            "                        return None\n",
            "                        raise\n",
        )
        with self.assertRaises(AssertionError):
            self.check_unreadable_requested(module=mutant)

    def check_quarantined_after_navigation(self, module=provider_module):
        repository, service = self.fresh()
        newest = self.plan_ids[44]
        read = repository.current_navigation_plan_ids

        def read_then_corrupt(*, limit):
            ids = read(limit=limit)
            self.corrupt(newest)
            return ids

        repository.current_navigation_plan_ids = read_then_corrupt
        plans, coverage = self.run_section(service, module=module)
        ids = [plan.plan_id for plan in plans]
        self.assertNotIn(newest, ids)
        self.assertEqual(len(ids), NEWEST - 1)
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("newest_plan_unreadable", coverage.coverage_limitations)
        self.assertIn(
            "1 newest governance plan(s) could not be read.", coverage.warnings
        )
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES) + 1)
        self.assertTrue(
            any(repository.quarantine.glob(f"{newest}*")),
            "the corrupt record is quarantined as before",
        )

    def test_record_quarantined_after_navigation_read_is_skipped(self):
        self.check_quarantined_after_navigation()

    def test_mutant_quarantined_newest_fails_section_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                        unreadable[origin] += 1\n"
            "                        return None\n",
            "                        raise\n",
        )
        with self.assertRaises(AssertionError):
            self.check_quarantined_after_navigation(module=mutant)

    def test_record_removed_after_navigation_read_is_skipped(self):
        repository, service = self.fresh()
        newest = self.plan_ids[44]
        read = repository.current_navigation_plan_ids

        def read_then_remove(*, limit):
            ids = read(limit=limit)
            (self.root / f"{newest}.json").unlink()
            return ids

        repository.current_navigation_plan_ids = read_then_remove
        plans, coverage = self.run_section(service)
        self.assertNotIn(newest, [plan.plan_id for plan in plans])
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("newest_plan_not_found", coverage.coverage_limitations)

    # -- stale navigation index ----------------------------------------------

    def check_stale_navigation(self, repository_class=ChangePlanRepository):
        repository, service = self.fresh(repository_class=repository_class)
        self.stale_navigation(repository)
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service)
        after = self.counters(repository, service)
        self.assertEqual(plans, [])
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn(
            "governance_navigation_not_current", coverage.coverage_limitations
        )
        self.assertEqual(after, before)

    def test_stale_navigation_is_disclosed_never_rebuilt(self):
        self.check_stale_navigation()

    def test_mutant_rebuilding_navigation_read_is_detected(self):
        mutant = _load_mutant(
            storage_module,
            "            if self._navigation_stale():\n"
            "                return None\n"
            "            keys = self._ordered_keys",
            "            self._ensure_navigation_index()\n"
            "            keys = self._ordered_keys",
        )
        with self.assertRaises(AssertionError):
            self.check_stale_navigation(
                repository_class=mutant.ChangePlanRepository
            )

    def test_requested_ids_do_not_need_a_current_navigation_index(self):
        repository, service = self.fresh()
        self.stale_navigation(repository)
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service, [self.plan_ids[3]])
        after = self.counters(repository, service)
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[3]])
        self.assertNotIn(
            "governance_navigation_not_current", coverage.coverage_limitations
        )
        self.assertEqual(
            after["index_rebuild_count"], before["index_rebuild_count"]
        )
        self.assertEqual(
            after["full_history_scan_count"], before["full_history_scan_count"]
        )

    # -- projection index accessor -------------------------------------------

    def make_projection_stale(self, repository, service):
        # Another rebuild of the plan index the projection has not observed.
        repository.index_rebuild_count += 1
        self.assertNotEqual(
            service._observed_plan_index_rebuild_count,
            repository.index_rebuild_count,
        )

    def check_accessor(self, service_class=ChangeGovernanceService):
        repository, service = self.fresh(service_class=service_class)
        current = service.projection_index_status()
        self.assertEqual(
            current, {"current": True, "failure_plan_ids": self.failed_ids}
        )
        self.make_projection_stale(repository, service)
        before = self.counters(repository, service)
        stale = service.projection_index_status()
        after = self.counters(repository, service)
        self.assertEqual(stale, {"current": False, "failure_plan_ids": None})
        self.assertEqual(after, before)

    def test_projection_accessor_never_rebuilds(self):
        self.check_accessor()

    def test_mutant_rebuilding_projection_accessor_is_detected(self):
        mutant = _load_mutant(
            service_module,
            "        current = (\n"
            "            self._observed_plan_index_rebuild_count\n"
            "            == self.repository.index_rebuild_count\n"
            "        )\n"
            "        return {",
            "        self._ensure_projection_index_current()\n"
            "        current = (\n"
            "            self._observed_plan_index_rebuild_count\n"
            "            == self.repository.index_rebuild_count\n"
            "        )\n"
            "        return {",
        )
        with self.assertRaises(AssertionError):
            self.check_accessor(service_class=mutant.ChangeGovernanceService)

    def check_projection_not_current(self, module=provider_module):
        repository, service = self.fresh()
        self.make_projection_stale(repository, service)
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service, module=module)
        after = self.counters(repository, service)
        self.assertEqual(len(plans), NEWEST)
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn(
            "governance_projection_not_current", coverage.coverage_limitations
        )
        # Only the failures met among the plans read are counted.
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES))
        self.assertEqual(
            after["projection_rebuilds"], before["projection_rebuilds"]
        )
        self.assertEqual(
            after["full_history_scan_count"], before["full_history_scan_count"]
        )

    def test_projection_not_current_is_a_count_disclosure_only(self):
        self.check_projection_not_current()

    def test_mutant_projection_not_current_undisclosed_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            '                limitations.append("governance_projection_not_current")\n',
            "",
        )
        with self.assertRaises(AssertionError):
            self.check_projection_not_current(module=mutant)

    # -- the section still fails closed on other errors -----------------------

    def test_other_governance_errors_still_fail_the_section(self):
        _repository, service = self.fresh()

        def broken(_plan_ids, **_kwargs):
            raise service_module.GovernanceError(
                service_module.ErrorCode.CHANGE_PLAN_REJECTED
            )

        service._resolved_plan_ids = broken
        plans, coverage = self.run_section(service)
        self.assertEqual(plans, [])
        self.assertEqual(coverage.completeness, "failed")


if __name__ == "__main__":
    unittest.main()
