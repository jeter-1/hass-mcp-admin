"""HAMCP-736: the handoff governance section reads a bounded plan set.

The handoff provider runs on the event loop. Before HAMCP-736 it listed and
resolved every persisted plan on each fetch. It now loads requested ids
directly, takes the newest plans from the navigation index only while that
index is current, and reads the projection index through a public accessor
that never rebuilds it. An unknown or unreadable plan is omitted and disclosed
on the coverage row (F1) instead of failing the section. A stored plan that
fails the safety re-scan is withheld and counted under its own reason,
``withheld_unsafe_record``, never as an I/O error (Addendum 3 C1). The
signal is an attribute the safety path sets on the detector's own
GovernanceError, so the type, code, details, message, client error name and
logs are unchanged (Addendum 4). Requested ids replace the newest set, and
either set resolves under a 2 MiB stored-byte budget read by stat before any
load (Addendum 5 H1b): a record that would cross it stops the read, a record
larger than the whole budget is skipped, and both are counted under
``governance_byte_budget``.

Review r1: the detector raising for one stored plan withholds that plan
while a sibling still reads, and the ``requested_plan_not_found`` item names
only ids the read found absent. Withheld, unreadable and over-budget ids stay
coverage counts.

Each guard has a mutant: the module source is rewritten in memory (the file
on disk is never changed) and the same scenario must then fail its check.
``test_unknown_requested_id_keeps_the_not_found_metric`` and
``test_safety_detector_and_caller_error_are_unchanged`` and
``test_marker_is_never_serialized`` have no mutant: they pin existing
behaviour and are not guards. All plans are synthetic.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance import storage as storage_module  # noqa: E402
from ha_mcp_engineering.governance.service import ChangeGovernanceService  # noqa: E402
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.handoff import provider as provider_module  # noqa: E402
from ha_mcp_engineering.handoff.provider import EngineeringHandoffProvider  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    GovernanceError,
    client_error_name,
    error_definition,
    map_exception,
)
from ha_mcp_engineering.logging_config import JsonFormatter  # noqa: E402
from ha_mcp_engineering.observability import capture_classified_outcomes  # noqa: E402
from ha_mcp_engineering.tool_framework import run_structured  # noqa: E402

from tests.test_dev14_configuration_plans import ConfigurationPlanTestCase  # noqa: E402
from tests.test_governance import Clock, FakeGateway  # noqa: E402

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


def _collect_query(change_plan_ids):
    return {
        "include_runtime_health": False,
        "include_governance_context": True,
        "include_dependency_context": False,
        "include_integrity_context": False,
        "include_reliability_context": False,
        "include_incident_context": False,
        "include_recommendations": False,
        "focus_entity_ids": [],
        "automation_ids": [],
        "change_plan_ids": list(change_plan_ids),
        "lookback_hours": 168,
        "refresh_index": False,
    }


def _handoff_provider(service, module):
    return module.EngineeringHandoffProvider(
        governance=RuntimeShim(service),
        incident=None,
        dependency_index=SimpleNamespace(),
        rest_client=None,
        health=None,
    )


def _collect(service, change_plan_ids, *, module):
    provider = _handoff_provider(service, module)
    return asyncio.run(provider._collect(_collect_query(change_plan_ids)))


def _not_found_ids(bundle):
    return [
        plan_id
        for item in bundle.items
        if "requested_plan_not_found" in item.coverage_limitations
        for plan_id in item.change_plan_ids
    ]


def _named_anywhere(bundle, plan_id):
    return any(
        plan_id in item.change_plan_ids
        or plan_id in item.title
        or plan_id in item.summary
        for item in bundle.items
    )


def _governance_row(bundle):
    return next(
        row for row in bundle.coverage if row.source_type == "governance_plans"
    )


# r1 (HAMCP736-R1-NOT-FOUND-ITEM): the guards on the not-found item.
NOT_FOUND_EMIT = "                if plan_id in found_ids or plan_id in read_ids:\n"
NOT_FOUND_MUTANTS = {
    "emit_for_every_missing_id": (
        NOT_FOUND_EMIT, "                if plan_id in found_ids:\n"
    ),
    "never_emit": (NOT_FOUND_EMIT, "                if True:\n"),
}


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

    def reset_store(self):
        shutil.rmtree(self.root)
        shutil.copytree(self.template, self.root)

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

    def check_requested_matches_old_path(self, module=provider_module):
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
        plans, coverage = self.run_section(service, requested, module=module)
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

    def test_requested_matches_old_path_including_old_plan(self):
        self.check_requested_matches_old_path()

    def test_mutant_requested_limited_to_navigation_set_is_detected(self):
        # C2 (gap 2): requested ids must not be filtered by the newest set.
        mutant = _load_mutant(
            provider_module,
            '            requested_ids = list(dict.fromkeys(query["change_plan_ids"]))\n',
            '            requested_ids = list(dict.fromkeys(query["change_plan_ids"]))\n'
            "            navigation = set(\n"
            "                service.repository.current_navigation_plan_ids(\n"
            "                    limit=_NEWEST_PLAN_LIMIT\n"
            "                ) or ()\n"
            "            )\n"
            "            requested_ids = [\n"
            "                plan_id for plan_id in requested_ids if plan_id in navigation\n"
            "            ]\n",
        )
        with self.assertRaises(AssertionError):
            self.check_requested_matches_old_path(module=mutant)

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
            "                        read_ids.add(plan_id)\n"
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
            "                        read_ids.add(plan_id)\n"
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

    def quarantine_after_start(self, repository):
        # A record found corrupt after start is quarantined by a read.
        self.corrupt(self.plan_ids[30])
        try:
            repository.get(self.plan_ids[30])
        except Exception as exc:  # the real or the mutant module's class
            self.assertEqual(type(exc).__name__, "ChangePlanStorageError")
        else:
            self.fail("corrupt record was read")
        self.assertFalse((self.root / f"{self.plan_ids[30]}.json").exists())

    def test_quarantine_after_start_keeps_navigation_current(self):
        # HAMCP-738 D1a (G7): the quarantine is the store's own edit. It
        # removes the plan from the index and re-marks the index current, so
        # the handoff lists the newest plans without the quarantined one and
        # without a rebuild. (Before D1a this was a stale state.)
        repository, service = self.fresh()
        self.quarantine_after_start(repository)
        self.assertFalse(repository._navigation_stale())
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service)
        after = self.counters(repository, service)
        self.assertNotIn(self.plan_ids[30], [plan.plan_id for plan in plans])
        self.assertEqual(len(plans), NEWEST)
        self.assertNotIn(
            "governance_navigation_not_current", coverage.coverage_limitations
        )
        for key in ("full_history_scan_count", "index_rebuild_count"):
            self.assertEqual(after[key], before[key], key)

    def damage_index(self, repository):
        repository._ordered_keys.pop()
        self.assertTrue(repository._navigation_stale())

    def stale_states(self):
        return {
            "external_directory_change": self.stale_navigation,
            "index_damage": self.damage_index,
        }

    def check_stale_navigation(self, repository_class=ChangePlanRepository,
                               make_stale=None):
        repository, service = self.fresh(repository_class=repository_class)
        (make_stale or self.stale_navigation)(repository)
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
        for name, make_stale in self.stale_states().items():
            with self.subTest(name):
                self.reset_store()
                self.check_stale_navigation(make_stale=make_stale)

    def test_restart_navigation_is_current_and_lists_newest(self):
        # The constructor rebuilds the index, so after a restart the handoff
        # lists the newest plans; it never discloses not-current here.
        repository, service = self.fresh()
        self.assertFalse(repository._navigation_stale())
        plans, coverage = self.run_section(service)
        self.assertEqual(len(plans), NEWEST)
        self.assertNotIn(
            "governance_navigation_not_current", coverage.coverage_limitations
        )

    def test_mutant_rebuilding_navigation_read_is_detected(self):
        mutant = _load_mutant(
            storage_module,
            "            if self._navigation_stale():\n"
            "                return None\n"
            "            keys = self._ordered_keys",
            "            self._ensure_navigation_index()\n"
            "            keys = self._ordered_keys",
        )
        for name, make_stale in self.stale_states().items():
            with self.subTest(name):
                self.reset_store()
                with self.assertRaises(AssertionError):
                    self.check_stale_navigation(
                        repository_class=mutant.ChangePlanRepository,
                        make_stale=make_stale,
                    )

    def check_requested_without_current_navigation(self, module=provider_module):
        repository, service = self.fresh()
        self.stale_navigation(repository)
        before = self.counters(repository, service)
        plans, coverage = self.run_section(
            service, [self.plan_ids[3]], module=module
        )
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

    def test_requested_ids_do_not_need_a_current_navigation_index(self):
        self.check_requested_without_current_navigation()

    def test_mutant_requested_skipped_without_navigation_is_detected(self):
        # C2 (gap 2): requested loading must not depend on the index.
        mutant = _load_mutant(
            provider_module,
            "            if requested_ids:\n",
            "            if requested_ids and (\n"
            "                service.repository.current_navigation_plan_ids(limit=1)\n"
            "                is not None\n"
            "            ):\n",
        )
        with self.assertRaises(AssertionError):
            self.check_requested_without_current_navigation(module=mutant)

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

    # -- H1b: stored-byte budget ----------------------------------------------

    def pad(self, plan_id, size):
        # Trailing whitespace: the same record, a larger file.
        path = self.root / f"{plan_id}.json"
        data = path.read_bytes()
        self.assertLess(len(data), size)
        path.write_bytes(data + b" " * (size - len(data)))

    def check_budget_crossed_newest(self, module=provider_module):
        for index in (44, 42, 41, 39):
            self.pad(self.plan_ids[index], 700 * 1024)
        repository, service = self.fresh()
        before = self.counters(repository, service)
        plans, coverage = self.run_section(service, module=module)
        after = self.counters(repository, service)
        # 44 and 42 fit (43 is a known failure, never charged); 41 would
        # cross the budget, so it and the rest of the newest slots are counted.
        self.assertEqual(
            [plan.plan_id for plan in plans],
            [self.plan_ids[44], self.plan_ids[42]],
        )
        self.assertEqual(
            after["records_deserialized"] - before["records_deserialized"], 2
        )
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("governance_byte_budget", coverage.coverage_limitations)
        self.assertIn(
            "18 newest governance plan(s) were not read: the governance "
            "section reached its stored-byte budget.",
            coverage.warnings,
        )
        self.assertFalse(
            any(plan_id in warning for plan_id in self.plan_ids
                for warning in coverage.warnings)
        )
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES))

    def test_budget_keeps_newest_and_counts_the_rest(self):
        self.check_budget_crossed_newest()

    def test_mutant_no_budget_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "_GOVERNANCE_BYTE_BUDGET = 2 * 1024 * 1024\n",
            "_GOVERNANCE_BYTE_BUDGET = 2 ** 62\n",
        )
        with self.assertRaises(AssertionError):
            self.check_budget_crossed_newest(module=mutant)

    def test_mutant_budget_checked_after_resolve_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                    verdict = admit(plan_id, origin)\n",
            "                    resolve(plan_id, origin)\n"
            "                    verdict = admit(plan_id, origin)\n",
        )
        with self.assertRaises(AssertionError):
            self.check_budget_crossed_newest(module=mutant)

    def check_oversized_record(self, module=provider_module):
        oversized = self.plan_ids[42]
        self.pad(oversized, 2 * 1024 * 1024 + 1)
        repository, service = self.fresh()
        loaded = []
        get = repository.get

        def tracking_get(plan_id):
            loaded.append(plan_id)
            return get(plan_id)

        repository.get = tracking_get
        plans, coverage = self.run_section(service, module=module)
        ids = [plan.plan_id for plan in plans]
        self.assertNotIn(oversized, loaded)
        self.assertNotIn(oversized, ids)
        # Skipped alone: the smaller plans after it are still listed.
        self.assertEqual(len(ids), NEWEST - 1)
        self.assertIn(self.plan_ids[41], ids)
        self.assertIn("governance_byte_budget", coverage.coverage_limitations)
        self.assertIn(
            "1 newest governance plan(s) were not read: the governance "
            "section reached its stored-byte budget.",
            coverage.warnings,
        )

    def test_oversized_record_is_skipped_and_counted(self):
        self.check_oversized_record()

    def test_mutant_oversized_record_resolved_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                if size > _GOVERNANCE_BYTE_BUDGET:\n"
            '                    return "oversized"\n',
            "                if size > _GOVERNANCE_BYTE_BUDGET:\n"
            '                    return "admit"\n',
        )
        with self.assertRaises(AssertionError):
            self.check_oversized_record(module=mutant)

    def check_requested_over_budget(self, module=provider_module):
        for index in (44, 42, 41, 39):
            self.pad(self.plan_ids[index], 700 * 1024)
        repository, service = self.fresh()
        before = self.counters(repository, service)
        requested = [
            self.plan_ids[41], self.plan_ids[44], self.plan_ids[42],
            self.plan_ids[39], self.plan_ids[5],
        ]
        plans, coverage = self.run_section(service, requested, module=module)
        after = self.counters(repository, service)
        # Caller order: 41 and 44 fit; 42 would cross, so 42, 39 and 5 are
        # counted and never loaded. Output stays newest first.
        self.assertEqual(
            [plan.plan_id for plan in plans],
            [self.plan_ids[44], self.plan_ids[41]],
        )
        self.assertEqual(
            after["records_deserialized"] - before["records_deserialized"], 2
        )
        self.assertIn("governance_byte_budget", coverage.coverage_limitations)
        self.assertIn(
            "3 requested governance plan(s) were not read: the governance "
            "section reached its stored-byte budget.",
            coverage.warnings,
        )

    def test_requested_ids_are_under_the_same_budget(self):
        self.check_requested_over_budget()

    def test_mutant_budget_not_applied_to_requested_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            '                plans = budgeted(requested_ids, "requested", len(requested_ids))\n',
            "                plans = [\n"
            '                    plan for plan in (resolve(i, "requested") for i in requested_ids)\n'
            "                    if plan is not None\n"
            "                ]\n",
        )
        with self.assertRaises(AssertionError):
            self.check_requested_over_budget(module=mutant)

    def check_known_failure_costs_nothing(self, module=provider_module):
        # A known projection failure is skipped without a stat or reload,
        # so even a large one consumes no budget.
        self.pad(self.plan_ids[43], 2047 * 1024)
        _repository, service = self.fresh()
        plans, coverage = self.run_section(service, module=module)
        self.assertEqual(len(plans), NEWEST)
        self.assertNotIn("governance_byte_budget", coverage.coverage_limitations)

    def test_known_projection_failure_consumes_no_budget(self):
        self.check_known_failure_costs_nothing()

    def test_mutant_known_failure_charged_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                if known_failures is not None and plan_id in known_failures:\n"
            '                    return "admit"\n',
            "",
        )
        with self.assertRaises(AssertionError):
            self.check_known_failure_costs_nothing(module=mutant)

    def test_not_found_consumes_no_budget(self):
        for index in (44, 41, 39):
            self.pad(self.plan_ids[index], 1000 * 1024)
        _repository, service = self.fresh()
        plans, coverage = self.run_section(
            service,
            ["0" * 32, self.plan_ids[44], "1" * 32, self.plan_ids[41]],
        )
        self.assertEqual(
            [plan.plan_id for plan in plans],
            [self.plan_ids[44], self.plan_ids[41]],
        )
        self.assertIn("requested_plan_not_found", coverage.coverage_limitations)
        self.assertNotIn("governance_byte_budget", coverage.coverage_limitations)

    def check_stat_failure(self, module=provider_module):
        repository, service = self.fresh()
        broken = self.plan_ids[7]
        stat = repository.stored_record_size

        def failing_stat(plan_id):
            if plan_id == broken:
                raise storage_module.ChangePlanStorageError("synthetic")
            return stat(plan_id)

        repository.stored_record_size = failing_stat
        before = self.counters(repository, service)
        plans, coverage = self.run_section(
            service, [broken, self.plan_ids[5]], module=module
        )
        after = self.counters(repository, service)
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[5]])
        self.assertEqual(
            after["records_deserialized"] - before["records_deserialized"], 1
        )
        self.assertIn("requested_plan_unreadable", coverage.coverage_limitations)
        self.assertNotIn("governance_byte_budget", coverage.coverage_limitations)
        self.assertEqual(coverage.failed_items, len(FAILED_INDEXES) + 1)

    def test_stat_failure_is_unreadable_per_id(self):
        self.check_stat_failure()

    def test_mutant_stat_failure_fails_section_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                    unreadable[origin] += 1\n"
            "                    read_ids.add(plan_id)\n"
            '                    return "skip"\n',
            "                    raise\n",
        )
        with self.assertRaises(AssertionError):
            self.check_stat_failure(module=mutant)

    def test_size_accessor_never_loads_or_indexes(self):
        repository, _service = self.fresh()
        before = self.counters(repository, _service)
        failing = Exception("the size accessor must not read a record")
        with patch.object(repository, "_load", side_effect=failing), \
                patch.object(Path, "read_text", side_effect=failing), \
                patch.object(Path, "read_bytes", side_effect=failing), \
                patch.object(Path, "open", side_effect=failing):
            sizes = {
                plan_id: repository.stored_record_size(plan_id)
                for plan_id in self.plan_ids
            }
            absent = repository.stored_record_size("0" * 32)
            invalid = repository.stored_record_size("../not-a-plan")
        self.assertEqual(self.counters(repository, _service), before)
        for plan_id, size in sizes.items():
            self.assertEqual(
                size, (self.root / f"{plan_id}.json").stat().st_size
            )
        self.assertIsNone(absent)
        self.assertIsNone(invalid)
        # Both namespaces hold the id: ambiguous, as for a load.
        repository.operational_root.mkdir(parents=True, exist_ok=True)
        shutil.copy(
            self.root / f"{self.plan_ids[3]}.json",
            repository.operational_root / f"{self.plan_ids[3]}.json",
        )
        with self.assertRaises(storage_module.ChangePlanStorageError):
            repository.stored_record_size(self.plan_ids[3])

    # -- requested ids replace the newest set ---------------------------------

    def check_requested_replaces_newest(self, module=provider_module):
        repository, service = self.fresh()
        calls = []
        read = repository.current_navigation_plan_ids

        def counting(*, limit):
            calls.append(limit)
            return read(limit=limit)

        repository.current_navigation_plan_ids = counting
        before = self.counters(repository, service)
        plans, coverage = self.run_section(
            service, [self.plan_ids[5]], module=module
        )
        after = self.counters(repository, service)
        self.assertEqual([plan.plan_id for plan in plans], [self.plan_ids[5]])
        self.assertEqual(calls, [])
        self.assertEqual(
            after["records_deserialized"] - before["records_deserialized"], 1
        )

    def test_requested_ids_never_also_resolve_the_newest_set(self):
        self.check_requested_replaces_newest()

    def test_mutant_requested_and_newest_mixed_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "            else:\n"
            "                extra = (\n",
            "            if True:\n"
            "                extra = (\n",
        )
        with self.assertRaises(AssertionError):
            self.check_requested_replaces_newest(module=mutant)

    # -- r1: the not-found item names only absent ids --------------------------

    def check_not_found_items(self, module=provider_module):
        absent = "0" * 32
        valid = self.plan_ids[5]
        corrupt = self.plan_ids[7]
        broken_stat = self.plan_ids[9]
        oversized = self.plan_ids[39]
        first, crossing, after = (
            self.plan_ids[44], self.plan_ids[41], self.plan_ids[42]
        )
        self.pad(oversized, 2 * 1024 * 1024 + 1024)
        self.pad(first, 1536 * 1024)
        self.pad(crossing, 1536 * 1024)
        repository, service = self.fresh()
        self.corrupt(corrupt)
        stat = repository.stored_record_size

        def failing_stat(plan_id):
            if plan_id == broken_stat:
                raise storage_module.ChangePlanStorageError("synthetic")
            return stat(plan_id)

        repository.stored_record_size = failing_stat
        # valid and first fit; crossing would cross the budget, so it and
        # after are counted.
        bundle = _collect(
            service,
            [absent, valid, corrupt, broken_stat, oversized, first, crossing,
             after],
            module=module,
        )
        row = _governance_row(bundle)
        self.assertEqual(
            set(row.coverage_limitations),
            {
                "requested_plan_not_found",
                "requested_plan_unreadable",
                "governance_byte_budget",
                # The fixture's two stored projection failures.
                "governance_projection_failure",
            },
        )
        self.assertIn(
            "2 requested governance plan(s) could not be read.", row.warnings
        )
        self.assertIn(
            "3 requested governance plan(s) were not read: the governance "
            "section reached its stored-byte budget.",
            row.warnings,
        )
        # Only the absent id is called not found.
        self.assertEqual(_not_found_ids(bundle), [absent])
        # Unreadable and over-budget ids stay counts: never named.
        for plan_id in (corrupt, broken_stat, oversized, crossing, after):
            with self.subTest(plan_id=plan_id):
                self.assertFalse(_named_anywhere(bundle, plan_id))
        for plan_id in (valid, first):
            self.assertTrue(_named_anywhere(bundle, plan_id))

    def test_not_found_item_names_only_absent_requested_ids(self):
        self.check_not_found_items()

    def test_mutants_of_the_not_found_item_are_detected(self):
        mutants = dict(NOT_FOUND_MUTANTS)
        mutants.update({
            "unreadable_not_excluded": (
                "                        unreadable[origin] += 1\n"
                "                        read_ids.add(plan_id)\n",
                "                        unreadable[origin] += 1\n",
            ),
            "stat_failure_not_excluded": (
                "                    unreadable[origin] += 1\n"
                "                    read_ids.add(plan_id)\n",
                "                    unreadable[origin] += 1\n",
            ),
            "oversized_not_excluded": (
                "                        over_budget[origin] += 1\n"
                "                        read_ids.add(plan_id)\n",
                "                        over_budget[origin] += 1\n",
            ),
            "remainder_not_excluded": (
                "                        read_ids.update(rest)\n", "",
            ),
        })
        for name, (old, new) in mutants.items():
            mutant = _load_mutant(provider_module, old, new)
            with self.subTest(name):
                self.reset_store()
                with self.assertRaises(AssertionError):
                    self.check_not_found_items(module=mutant)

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


# -- Addendum 3 C1: an unsafe stored plan is withheld and counted --------------

# Same length (19 bytes) as the synthetic sensitive value the fixture
# service is configured with (the HAMCP-171 tamper pattern).
BENIGN = b"Exercise exact post"
SECRET = "dev14-test-ha-token"
UNSAFE_REASON = {"reason": "unsafe_persisted_configuration_plan"}


class UnsafeStoredPlanTests(ConfigurationPlanTestCase):
    """Real contract-v2 records; one comes to carry a known secret on disk.

    Service construction already fails closed on an unsafe stored v2 plan
    (the start-up health build re-scans every record), so the handoff meets
    one only when a record turns unsafe after start. The tamper is applied
    after the service is built, which is that reachable case.
    """

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.plan_ids = [
            (await self.create_automation_plan())["plan_id"] for _ in range(3)
        ]
        # All three share created_at, so navigation orders the tie by id.
        self.unsafe_id = self.plan_ids[1]
        self.unsafe_path = self.repository._path(self.unsafe_id)
        self.clean_bytes = self.unsafe_path.read_bytes()
        self.assertEqual(self.clean_bytes.count(BENIGN), 1)
        self.safe_ids = sorted(set(self.plan_ids) - {self.unsafe_id})
        self.scanned = []
        original = service_module._require_safe_persisted_plan

        def counting(plan, sensitive_values, **kwargs):
            self.scanned.append(plan.plan_id)
            return original(plan, sensitive_values, **kwargs)

        patcher = patch.object(
            service_module, "_require_safe_persisted_plan", side_effect=counting
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def fresh_service(self, service_class=ChangeGovernanceService):
        """A new repository and service over the files, as after a restart."""

        return service_class(
            ChangePlanRepository(self.root / "plans"),
            self.gateway,
            AuditLogger(str(self.audit_path), "dev14-test-access-secret"),
            now=lambda: datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc),
            sensitive_values=("dev14-test-access-secret", SECRET),
        )

    def tamper(self):
        self.unsafe_path.write_bytes(
            self.clean_bytes.replace(BENIGN, SECRET.encode("ascii"))
        )

    def started_service(self, service_class, after_start):
        self.unsafe_path.write_bytes(self.clean_bytes)
        service = self.fresh_service(service_class)
        (after_start or self.tamper)()
        return service

    def section(self, change_plan_ids=(), *, module=provider_module,
                service_class=ChangeGovernanceService, after_start=None):
        service = self.started_service(service_class, after_start)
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

    def check_withheld(self, origin, *, module=provider_module,
                       service_class=ChangeGovernanceService):
        self.scanned.clear()
        requested = (
            [self.unsafe_id, self.safe_ids[0]] if origin == "requested" else []
        )
        plans, coverage = self.section(
            requested, module=module, service_class=service_class
        )
        expected = (
            [self.safe_ids[0]] if origin == "requested" else self.safe_ids
        )
        self.assertEqual([plan.plan_id for plan in plans], expected)
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(
            coverage.coverage_limitations, ["withheld_unsafe_record"]
        )
        self.assertIn(
            f"1 {origin} governance plan(s) were withheld: "
            "they failed the stored-plan safety re-scan.",
            coverage.warnings,
        )
        # An integrity signal, never an I/O failure.
        self.assertIsNone(coverage.failure_category)
        self.assertEqual(coverage.failed_items, 0)
        # The re-scan ran for the unsafe record.
        self.assertGreaterEqual(self.scanned.count(self.unsafe_id), 1)
        # Nothing of the record, and no unrequested raw id, in the reply.
        reply = json.dumps(
            {
                "plans": [plan.to_dict() for plan in plans],
                "coverage": coverage.public(),
            },
            sort_keys=True,
            default=str,
        )
        self.assertNotIn(SECRET, reply)
        self.assertNotIn(self.unsafe_id, reply)
        self.assertNotIn("persisted-plan-safety", reply)

    async def test_unsafe_newest_plan_is_withheld_and_counted(self):
        self.check_withheld("newest")

    async def test_unsafe_requested_plan_is_withheld_and_counted(self):
        self.check_withheld("requested")

    def mutants(self):
        withheld = (
            "                        withheld[origin] += 1\n"
            "                        read_ids.add(plan_id)\n"
            "                        return None\n"
        )
        return {
            "plan_kept_on_error": (provider_module, withheld, (
                "                        withheld[origin] += 1\n"
                "                        read_ids.add(plan_id)\n"
                "                        return service.repository.get(plan_id)\n"
            )),
            "reported_as_unreadable": (provider_module, withheld, (
                "                        unreadable[origin] += 1\n"
                "                        read_ids.add(plan_id)\n"
                "                        return None\n"
            )),
            "marker_never_set": (service_module, (
                "            setattr(exc, UNSAFE_PERSISTED_PLAN_MARKER, True)\n"
            ), ""),
        }

    async def test_mutants_of_the_withheld_disclosure_are_detected(self):
        for name, (module, old, new) in self.mutants().items():
            mutant = _load_mutant(module, old, new)
            kwargs = (
                {"service_class": mutant.ChangeGovernanceService}
                if module is service_module else {"module": mutant}
            )
            for origin in ("newest", "requested"):
                with self.subTest(name, origin=origin):
                    with self.assertRaises(AssertionError):
                        self.check_withheld(origin, **kwargs)

    async def test_mutant_skipping_the_safety_call_is_detected(self):
        mutant = _load_mutant(
            service_module,
            "        self._require_v2_persisted_plan_safe(plan)\n"
            "        if plan.policy_decision is not None:\n"
            "            self._require_projection_policy_snapshot(plan)\n"
            "        return plan\n",
            "        if plan.policy_decision is not None:\n"
            "            self._require_projection_policy_snapshot(plan)\n"
            "        return plan\n",
        )
        for origin in ("newest", "requested"):
            with self.subTest(origin=origin):
                with self.assertRaises(AssertionError):
                    self.check_withheld(
                        origin, service_class=mutant.ChangeGovernanceService
                    )

    async def check_withheld_not_named(self, module=provider_module):
        # r1 (HAMCP736-R1-NOT-FOUND-ITEM): a withheld requested plan is a
        # count under its own reason, never a not-found item.
        absent = "0" * 32
        service = self.started_service(ChangeGovernanceService, None)
        bundle = await _handoff_provider(service, module)._collect(
            _collect_query([self.unsafe_id, absent, self.safe_ids[0]])
        )
        row = _governance_row(bundle)
        self.assertEqual(
            set(row.coverage_limitations),
            {"withheld_unsafe_record", "requested_plan_not_found"},
        )
        self.assertEqual(_not_found_ids(bundle), [absent])
        self.assertFalse(_named_anywhere(bundle, self.unsafe_id))
        self.assertTrue(_named_anywhere(bundle, self.safe_ids[0]))
        reply = json.dumps(
            [item.public() for item in bundle.items], default=str
        )
        self.assertNotIn(self.unsafe_id, reply)
        self.assertNotIn(SECRET, reply)

    async def test_withheld_requested_plan_gets_no_not_found_item(self):
        await self.check_withheld_not_named()

    async def test_mutants_of_the_withheld_not_found_item_are_detected(self):
        mutants = dict(NOT_FOUND_MUTANTS)
        mutants["withheld_not_excluded"] = (
            "                        withheld[origin] += 1\n"
            "                        read_ids.add(plan_id)\n",
            "                        withheld[origin] += 1\n",
        )
        for name, (old, new) in mutants.items():
            mutant = _load_mutant(provider_module, old, new)
            with self.subTest(name):
                with self.assertRaises(AssertionError):
                    await self.check_withheld_not_named(module=mutant)

    def check_detector_crash(self, origin, *,
                             service_class=ChangeGovernanceService):
        # r1 (HAMCP736-R1-CRASH-TEST): the detector raising for one stored
        # plan withholds that plan; a sibling still reads. The crash is
        # installed after start, since start-up scans every record.
        detector_globals = (
            service_class._require_v2_persisted_plan_safe.__globals__
        )
        original = detector_globals["persistence_safety_errors"]

        def crashing(value, *args, **kwargs):
            if value.get("plan_id") == self.unsafe_id:
                raise RuntimeError("synthetic detector crash")
            return original(value, *args, **kwargs)

        requested = (
            [self.unsafe_id, self.safe_ids[0]] if origin == "requested" else []
        )
        with ExitStack() as stack:
            plans, coverage = self.section(
                requested,
                service_class=service_class,
                after_start=lambda: stack.enter_context(patch.dict(
                    detector_globals, {"persistence_safety_errors": crashing}
                )),
            )
        expected = (
            [self.safe_ids[0]] if origin == "requested" else self.safe_ids
        )
        self.assertEqual([plan.plan_id for plan in plans], expected)
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(
            coverage.coverage_limitations, ["withheld_unsafe_record"]
        )
        self.assertIn(
            f"1 {origin} governance plan(s) were withheld: "
            "they failed the stored-plan safety re-scan.",
            coverage.warnings,
        )
        # Not an I/O or upstream failure.
        self.assertIsNone(coverage.failure_category)
        self.assertEqual(coverage.failed_items, 0)
        self.assertFalse(coverage.actual_failure)

    async def test_detector_crash_withholds_only_that_plan(self):
        for origin in ("newest", "requested"):
            with self.subTest(origin=origin):
                self.check_detector_crash(origin)

    async def test_mutant_detector_crash_escapes_is_detected(self):
        mutant = _load_mutant(
            service_module,
            "        ))\n"
            "    except Exception:\n"
            "        unsafe = True\n",
            "        ))\n"
            "    except GovernanceError:\n"
            "        unsafe = True\n",
        )
        for origin in ("newest", "requested"):
            with self.subTest(origin=origin):
                with self.assertRaises(AssertionError):
                    self.check_detector_crash(
                        origin, service_class=mutant.ChangeGovernanceService
                    )

    def check_storage_error_is_unreadable(self, module=provider_module):
        corrupt_id = self.safe_ids[1]

        def corrupt():
            self.repository._path(corrupt_id).write_text("{", encoding="utf-8")

        plans, coverage = self.section(
            [corrupt_id, self.safe_ids[0]], module=module, after_start=corrupt
        )
        self.assertEqual([plan.plan_id for plan in plans], [self.safe_ids[0]])
        self.assertEqual(
            coverage.coverage_limitations, ["requested_plan_unreadable"]
        )
        self.assertEqual(coverage.failure_category, "item_read_failure")
        self.assertEqual(coverage.failed_items, 1)

    async def test_storage_error_is_unreadable_not_withheld(self):
        self.check_storage_error_is_unreadable()

    async def test_mutant_storage_error_labelled_unsafe_is_detected(self):
        mutant = _load_mutant(
            provider_module,
            "                    if getattr(exc, UNSAFE_PERSISTED_PLAN_MARKER, False)"
            " is True:\n",
            "                    if exc.code == ErrorCode.CHANGE_PLAN_STORAGE_ERROR:\n",
        )
        with self.assertRaises(AssertionError):
            self.check_storage_error_is_unreadable(module=mutant)

    async def test_mutant_marker_on_every_governance_error_is_detected(self):
        # Over-wide marking: every GovernanceError carries the marker, so the
        # I/O error must no longer read as unreadable.
        original = GovernanceError.__init__

        def marking(error, *args, **kwargs):
            original(error, *args, **kwargs)
            setattr(error, service_module.UNSAFE_PERSISTED_PLAN_MARKER, True)

        with patch.object(GovernanceError, "__init__", marking):
            with self.assertRaises(AssertionError):
                self.check_storage_error_is_unreadable()

    async def test_safety_detector_and_caller_error_are_unchanged(self):
        # No mutant: pins today's detector and caller-visible error. The
        # detector records no metric or log and raises a plain, unmarked
        # GovernanceError; the loads re-raise that same type, marked.
        service = self.fresh_service()
        self.tamper()
        plan = service.repository.get(self.unsafe_id)
        with self.assertRaises(GovernanceError) as detector:
            service_module._require_safe_persisted_plan(
                plan, service.sensitive_values
            )
        self.assertIs(type(detector.exception), GovernanceError)
        self.assertFalse(
            hasattr(
                detector.exception, service_module.UNSAFE_PERSISTED_PLAN_MARKER
            )
        )
        self.assertEqual(
            detector.exception.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR
        )
        self.assertEqual(detector.exception.details, UNSAFE_REASON)
        for load in (service._load, service._load_for_projection):
            with self.assertRaises(GovernanceError) as loaded:
                load(self.unsafe_id)
            self.assertEqual(
                loaded.exception.code, ErrorCode.CHANGE_PLAN_STORAGE_ERROR
            )
            self.assertEqual(loaded.exception.details, UNSAFE_REASON)
            self.assertIs(type(loaded.exception), GovernanceError)
            self.assertIs(
                getattr(
                    loaded.exception,
                    service_module.UNSAFE_PERSISTED_PLAN_MARKER,
                ),
                True,
            )
            self.assertEqual(
                loaded.exception.safe_message, detector.exception.safe_message
            )
            self.assertEqual(
                str(loaded.exception), str(detector.exception)
            )
            self.assertIsNone(loaded.exception.__cause__)

    async def test_marker_is_never_serialized(self):
        # No mutant: the marker reaches no client reply, mapped error or log.
        # The reconciliation logs and request_failed name type(exc), which
        # stays GovernanceError.
        marker = service_module.UNSAFE_PERSISTED_PLAN_MARKER
        service = self.fresh_service()
        self.tamper()
        with self.assertRaises(GovernanceError) as loaded:
            service._load_for_projection(self.unsafe_id)
        error = loaded.exception
        self.assertEqual(type(error).__name__, "GovernanceError")
        self.assertEqual(client_error_name(error), "GovernanceError")
        message = error_definition(ErrorCode.CHANGE_PLAN_STORAGE_ERROR).message
        mapped = map_exception(error)
        self.assertEqual(
            mapped,
            (
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                message,
                mapped[2],
                UNSAFE_REASON,
            ),
        )
        self.assertNotIn(marker, repr(mapped))

        def load():
            service._load_for_projection(self.unsafe_id)

        reply = json.loads(
            await run_structured("hamcp736_probe", "Probe", load)
        )
        self.assertEqual(reply["error"], "GovernanceError")
        self.assertEqual(reply["error_code"], "change_plan_storage_error")
        self.assertEqual(reply["message"], message)
        self.assertEqual(reply["details"], UNSAFE_REASON)
        self.assertNotIn(marker, json.dumps(reply))
        self.assertNotIn(SECRET, json.dumps(reply))

        record = logging.LogRecord(
            "ha_mcp_engineering.probe", logging.ERROR, __file__, 0,
            "MCP request failed.", None, (type(error), error, None),
        )
        line = JsonFormatter().format(record)
        self.assertEqual(json.loads(line)["exception_type"], "GovernanceError")
        self.assertNotIn(marker, line)


if __name__ == "__main__":
    unittest.main()
