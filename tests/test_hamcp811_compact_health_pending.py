"""HAMCP-811 and HAMCP-813: what compact get_server_health keeps.

HAMCP-811: while the startup historical validation is still running,
governance health answers with ``status: "pending"``, the reason, the fields
it cannot fill yet and the validation's progress (HAMCP-097). Compact
(HAMCP-753) dropped all four, so a compact caller saw a governance block of
nulls with nothing saying why. Ruling (architect, V1 e1): compact keeps
``status``, ``pending_reason``, ``pending_fields`` and ``historical_validation``
whole; e2: the tool's docstring is unchanged.

HAMCP-813: two counts are both called ``manual_review_count``.
``governance.f3.manual_review_count`` counts materialized F3 children whose
outcome needs manual review; ``governance.execution_tasks.storage.
manual_review_count`` counts every execution-task record (F3 parent or
legacy) in that state. Ruling (V1 e3): F3 health labels its count with
``manual_review_count_basis`` in full and compact, and compact projects the
storage count too. No new counter.

The pending summary is a real one: a governance service whose startup
validation is held in its worker (the HAMCP-097 pattern), asked with a zero
wait budget so nothing here depends on the clock. It is replayed into the
shared health answer of the offline test application, as HAMCP-753 does.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTaskState,
    new_execution_task,
)
from ha_mcp_engineering.health import COMPACT_HEALTH_PATHS, compact_health  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

from tests import test_execution_tasks as task_fixtures  # noqa: E402
from tests import test_governance as fixtures  # noqa: E402
from tests import test_hamcp097_incremental_health as incremental  # noqa: E402
from tests import test_hamcp271_stranded_children as stranded  # noqa: E402
from test_beta_observability import (  # noqa: E402
    preserve_create_application_state,
    settings,
)
from test_hamcp753_compact_health import (  # noqa: E402
    COMPACT_LIMIT_BYTES,
    WORST_CASE_LIMIT_BYTES,
    at,
)

F3_BASIS = "f3_materialized_children"
GOVERNANCE_KEYS = (
    "enabled", "status", "pending_reason", "pending_fields",
    "historical_validation", "storage_status", "storage_corruption_count",
    "total_plans", "plans_awaiting_approval", "pending_plan_approvals",
    "active_apply_operations", "failed_apply_count", "rollback_pending_count",
    "projection_failure_count", "manual_review_warning",
    # HAMCP-829: which records cannot be used, and the way back.
    "damaged_records", "damaged_record_count", "damaged_records_next_step",
)
F3_KEYS = (
    "status", "execution_ready", "readiness", "nonterminal_execution_count",
    "manual_review_count", "manual_review_count_basis", "corrupt_record_count",
    "dispatch_outcome_count_basis",
    # HAMCP-797: read before a downgrade.
    "downgrade_inventory", "terminal_obligations_pending",
    "undetermined_lock_count",
)
CORE_AUTHORITY_KEYS = (
    "disposition", "configured", "initialized", "identity_agreement",
    "observed_core_version", "current_generation", "compatible_count",
    "held_count", "quarantined_count", "unavailable_count", "withheld_count",
    "projection_degraded", "projection_reason_code", "recovery",
)
# Every path compact keeps, written out. Changing COMPACT_HEALTH_PATHS in
# either direction (dropping a path or adding one) must change this list too.
EXPECTED_COMPACT_PATHS = frozenset({
    ("server",), ("runtime",), ("uptime_seconds",), ("home_assistant",),
    ("configuration",),
    *(("home_assistant_core_authority", key) for key in CORE_AUTHORITY_KEYS),
    ("provider_routing", "standard_ha_mcp_delegation"),
    ("recent_error_counts",), ("domain_outcome_counts",), ("tool_call_count",),
    ("retry_count",), ("timeout_count",),
    *(("governance", key) for key in GOVERNANCE_KEYS),
    *(("governance", "f3", key) for key in F3_KEYS),
    ("governance", "execution_tasks", "storage", "manual_review_count"),
})

_APPLICATION: dict = {}


class _ModuleScope:
    """Hands preserve_create_application_state's restore to the module."""

    addClassCleanup = staticmethod(unittest.addModuleCleanup)


def setUpModule():
    # create_application configures process-wide singletons, the published
    # gateway summary, the server's session manager and the root logger's
    # filter. Restore them when the module ends, or the module leaks them
    # to later modules in the shard (HAMCP-248, HAMCP-362).
    preserve_create_application_state(_ModuleScope)
    temporary = tempfile.TemporaryDirectory()
    _APPLICATION["temporary"] = temporary
    create_application(settings(str(Path(temporary.name) / "audit.jsonl")))
    _APPLICATION["full"] = asyncio.run(
        compatibility.HEALTH.async_snapshot(
            {"checked": False, "status": "not_checked"}
        )
    )


def tearDownModule():
    # create_application installs the process-wide secret-path redaction
    # and the known-secret set (HAMCP-726).
    secret_paths.reset()
    secret_set.reset()
    _APPLICATION.pop("temporary").cleanup()


def application_full() -> dict:
    return copy.deepcopy(_APPLICATION["full"])


def spec_paths(spec, path=()):
    for key, item in spec.items():
        if item is True:
            yield (*path, key)
        else:
            yield from spec_paths(item, (*path, key))


def kept_paths(value, spec, path=()):
    """Paths of ``value`` at the granularity of ``spec`` (a compact answer).

    A key ``spec`` does not list is yielded too, so a compact answer that
    keeps an unlisted path fails the comparison with the expected paths.
    """
    for key, item in value.items():
        if key not in spec:
            yield (*path, key)
            continue
        if spec[key] is True:
            yield (*path, key)
        elif isinstance(item, dict):
            yield from kept_paths(item, spec[key], (*path, key))
        elif item is not None:
            # A pending section is null (asserted where it matters).
            yield (*path, key)


def resolves(value, path) -> bool:
    try:
        at(value, path)
    except KeyError:
        return False
    return True


async def compact_answer(full: dict) -> tuple[str, dict]:
    async def replay(connection, **kwargs):
        answer = copy.deepcopy(full)
        answer["home_assistant"] = connection
        return answer

    with patch.object(compatibility.HEALTH, "async_snapshot", replay):
        raw = await compatibility.get_server_health(
            check_ha=False, detail="compact"
        )
    payload = json.loads(raw)
    assert payload["success"], payload
    return raw, payload["data"]


class PendingSummaryCompactTests(
    incremental._DifferentialMixin,
    incremental._DistinctPlans,
    fixtures.GovernanceTestCase,
):
    fresh_service = incremental.LegacyDifferentialTests.fresh_service

    async def asyncTearDown(self):
        job = self.service._historical_validation_job
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        await super().asyncTearDown()

    async def pending_summary(self) -> dict:
        """A real pending governance summary, validation held in its worker."""
        await incremental.HistoricalValidationTests.history(self)
        # No wait at all: the call answers pending as soon as it sees the job.
        self.service.historical_validation_wait_seconds = 0
        controlled = incremental._ControlledValidation()
        self.addCleanup(controlled.release.set)
        with patch.object(
            service_module, "_validate_health_records", side_effect=controlled
        ):
            self.service.start_historical_validation()
            await controlled.wait_entered()
            pending = await self.service.async_health_summary()
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["historical_validation"]["state"], "in_progress")
        return pending

    async def test_compact_keeps_why_governance_is_pending(self):
        pending = await self.pending_summary()
        full = application_full()
        full["governance"] = pending
        raw, compact = await compact_answer(full)
        governance = compact["governance"]
        self.assertEqual(governance["status"], "pending")
        self.assertEqual(
            governance["pending_reason"], "historical_validation_in_progress"
        )
        self.assertEqual(governance["pending_fields"], pending["pending_fields"])
        self.assertIn("execution_tasks", governance["pending_fields"])
        self.assertIn("total_plans", governance["pending_fields"])
        # Ruling e1: kept whole, with how long the call waited.
        self.assertEqual(
            governance["historical_validation"], pending["historical_validation"]
        )
        self.assertIn("waited_ms", governance["historical_validation"])
        # A pending history field is reported as pending, not dropped.
        self.assertIsNone(governance["total_plans"])
        self.assertIsNone(governance["execution_tasks"])
        # The tool adds the build and connection fields; governance is replayed.
        for path in kept_paths(compact["governance"], COMPACT_HEALTH_PATHS["governance"]):
            with self.subTest(path=path):
                self.assertEqual(at(governance, path), at(pending, path))
        self.assertLessEqual(len(raw.encode()), COMPACT_LIMIT_BYTES)

    async def test_compact_paths_are_pinned_both_ways(self):
        # Every listed path is a real path of a full answer (complete or
        # pending), and compact delivers it; nothing unlisted is kept.
        complete_full = application_full()
        pending_full = application_full()
        pending_full["governance"] = await self.pending_summary()
        # Core authority adds these two only when it refuses an inconsistent
        # projection (ha_core_readmission/coordinator.py, PROJECTION_INCONSISTENT).
        degraded_full = application_full()
        degraded_full["home_assistant_core_authority"].update(
            projection_degraded=True,
            projection_reason_code="core_authority_projection_inconsistent",
        )
        # HAMCP-829: only an answer about a damaged record has these. The most
        # rows health ever names still fit in the usual size.
        damaged_full = application_full()
        limit = service_module.MAX_HEALTH_DAMAGED_RECORDS
        damaged_full["governance"].update(
            status="degraded",
            damaged_records=[
                {"kind": "execution_task", "id": f"{number:032x}",
                 "state": "unusable"}
                for number in range(limit)
            ],
            damaged_record_count=limit + 1,
            damaged_records_next_step=service_module.STORAGE_REFUSAL_NEXT_STEP,
        )
        raw, damaged = await compact_answer(damaged_full)
        for key in (
            "status", "damaged_records", "damaged_record_count",
            "damaged_records_next_step",
        ):
            self.assertEqual(
                damaged["governance"][key], damaged_full["governance"][key])
        self.assertLessEqual(len(raw.encode()), COMPACT_LIMIT_BYTES)
        variants = (complete_full, pending_full, degraded_full, damaged_full)
        self.assertEqual(set(spec_paths(COMPACT_HEALTH_PATHS)), EXPECTED_COMPACT_PATHS)
        for path in EXPECTED_COMPACT_PATHS:
            with self.subTest(path=path):
                self.assertTrue(any(resolves(full, path) for full in variants), path)
        delivered = set()
        for full in variants:
            _raw, compact = await compact_answer(full)
            self.assertIs(compact.pop("full_detail_available"), True)
            delivered |= set(kept_paths(compact, COMPACT_HEALTH_PATHS))
        self.assertEqual(delivered, EXPECTED_COMPACT_PATHS)

    async def test_largest_pending_summary_stays_within_the_worst_case(self):
        # Every history-derived field pending at once, F3 included (with an
        # F3 runtime composed, a pending summary reports governance.f3 as
        # null); the pending list is the largest it can be for this service.
        # The rest of the answer is HAMCP-753's large house: every count
        # keyed by a closed set is filled, with large values.
        pending = await self.pending_summary()
        pending["pending_fields"] = sorted(
            set(self.service._health_summary_fields)
            - service_module._HEALTH_PENDING_LIVE_FIELDS
        )
        self.assertIn("f3", pending["pending_fields"])
        pending["f3"] = None
        full = application_full()
        full["governance"] = pending
        big = 10**15
        full["recent_error_counts"] = {code.value: big for code in ErrorCode}
        full["domain_outcome_counts"] = {
            key: big for key in (
                "entity_not_found", "automation_not_found", "dashboard_not_found",
                "change_plan_not_found", "execution_task_not_found",
                "resource_not_found", "addon_not_found", "unsupported_operation",
            )
        }
        authority = full["home_assistant_core_authority"]
        for key, value in list(authority.items()):
            if key != "recovery" and not isinstance(value, (bool, dict)):
                authority[key] = big if key.endswith("_count") else "v" * 64
        authority["recovery"] = {key: "r" * 64 for key in authority["recovery"]}
        full["uptime_seconds"] = float(big)
        raw, compact = await compact_answer(full)
        self.assertEqual(compact["governance"]["pending_fields"], pending["pending_fields"])
        self.assertIsNone(compact["governance"]["f3"])
        self.assertEqual(len(compact["recent_error_counts"]), len(ErrorCode))
        self.assertLessEqual(len(raw.encode()), WORST_CASE_LIMIT_BYTES)


class CompleteSummaryCompactTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_manual_review_counts_reach_compact_labelled(self):
        full = application_full()
        f3 = full["governance"]["f3"]
        self.assertEqual(f3["manual_review_count_basis"], F3_BASIS)
        self.assertNotIn("status", full["governance"])
        _raw, compact = await compact_answer(full)
        governance = compact["governance"]
        self.assertEqual(governance["f3"]["manual_review_count_basis"], F3_BASIS)
        self.assertEqual(
            governance["f3"]["manual_review_count"], f3["manual_review_count"]
        )
        self.assertEqual(
            governance["execution_tasks"],
            {
                "storage": {
                    "manual_review_count": full["governance"]["execution_tasks"][
                        "storage"
                    ]["manual_review_count"]
                }
            },
        )
        # A complete summary has no pending markers to keep.
        for key in ("status", "pending_reason", "pending_fields"):
            self.assertNotIn(key, governance)
        self.assertIn("historical_validation", governance)


def legacy_manual_review_task():
    """A synthetic legacy (non-F3) task left in manual review."""
    stamp = task_fixtures.timestamp
    # As make_task, but each task needs its own idempotency key.
    task = new_execution_task(
        task_id=uuid.uuid4().hex,
        plan_id=uuid.uuid4().hex,
        plan_hash="a" * 64,
        operation="controlled_reload",
        target={"target_type": "reload_domain", "target_id": "automation"},
        timestamp=stamp(),
        execution_request_id=uuid.uuid4().hex,
        idempotency_key=uuid.uuid4().hex * 2,
        approval_reference={
            "approval_kind": "apply",
            "authority_version": 2,
            "bound_plan_hash": "a" * 64,
        },
        legacy_projection={
            "plan_status": "approved", "execution_outcome": "not_applied",
        },
    )
    task_fixtures.consume_task_approval(task, stamp(1))
    task.append_event(
        "preflight_started", stamp(1), new_state=ExecutionTaskState.PREFLIGHT
    )
    task.append_event(
        "dispatch_attempted",
        stamp(2),
        new_state=ExecutionTaskState.DISPATCHING,
        changes={
            "dispatched_at": stamp(2),
            "maximum_post_dispatch_deadline": stamp(2 + 24 * 3600),
            "provider_attempts": [
                {
                    "attempt": 1,
                    "attempted_at": stamp(2),
                    "provider": "synthetic_provider",
                    "response_received": False,
                }
            ],
        },
    )
    task.append_event(
        "manual_review_required",
        stamp(3),
        new_state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
    )
    return task


class ManualReviewCountBasisTests(stranded._StrandedFamilyHarness):
    """One F3 child and its parent in manual review, plus two legacy tasks."""

    _dispatch_observing = stranded.ConfigurationScriptFamilyTests._dispatch_observing
    _reads_unavailable = stranded.ConfigurationScriptFamilyTests._reads_unavailable
    _live_shape = stranded._StrandedFamilyMatrix._live_shape

    async def test_f3_children_and_all_task_records_are_counted_apart(self):
        task_id, child_id, _parent = await self._live_shape()
        self._reads_unavailable(100)
        await self.runtime.recover_once("periodic")
        child = self.runtime.children.get(child_id)
        self.assertEqual("manual_review_required", child.normalized_outcome)
        self.assertEqual(
            "manual_review_required",
            self.service.task_repository.get(task_id).state.value,
        )
        for _ in range(2):
            self.service.task_repository.save(legacy_manual_review_task())

        full = await self.service.async_health_summary()
        f3 = full["f3"]
        storage = full["execution_tasks"]["storage"]
        self.assertEqual(f3["manual_review_count"], 1)
        self.assertEqual(f3["manual_review_count_basis"], F3_BASIS)
        # The F3 parent and both legacy tasks.
        self.assertEqual(storage["manual_review_count"], 3)
        governance = compact_health({"governance": full})["governance"]
        self.assertEqual(governance["f3"]["manual_review_count"], 1)
        self.assertEqual(governance["f3"]["manual_review_count_basis"], F3_BASIS)
        self.assertEqual(
            governance["execution_tasks"], {"storage": {"manual_review_count": 3}}
        )


if __name__ == "__main__":
    unittest.main()
