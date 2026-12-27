"""HAMCP-739: the approval panel never rebuilds the projection index.

The approval panel (inbox, review page and the inbox count after a decision)
and the startup notification reconcile run synchronously on the event loop.
Before HAMCP-739, ``pending_external_reviews`` and ``pending_external_review``
first called ``_ensure_projection_index_current()``. With a stale index that
call resolved every stored plan, a whole-store read, although neither view
reads the projection index. Each view now resolves only its candidates. Every
candidate still passes ``_load_for_projection``, so no plan reaches the panel
without that validation, and the output is the same as with a current index.
Readers that use the index still find it stale: ``list_plans`` refreshes it,
and since HAMCP-738 D1a (D56) the stuck-records page says it is stale instead
of scanning it on the loop.

Each guard has a mutant: the module source is rewritten in memory (the file
on disk is never changed) and the same scenario must then fail its check.
``test_tampered_candidate_is_excluded_with_stale_index`` has no mutant: it pins
existing exclusion of a really tampered record, which the injected failure in
``test_projection_failed_candidate_is_excluded_with_stale_index`` guards. All
plans are synthetic.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import logging
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from approval_identity_support import admin_verifier  # noqa: E402
from ha_mcp_engineering.approval_web import create_approval_application  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance import service as service_module  # noqa: E402
from ha_mcp_engineering.governance.service import ChangeGovernanceService  # noqa: E402
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from tests.test_beta26_plan_store_scaling import (  # noqa: E402
    _terminal_plan_payload,
    _write_terminal_history,
)

# The terminal history fixtures date from 2026-01-01; the clock stays inside
# the 90-day retention window so construction does not prune them.
START = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
HISTORY = 200
AUTOMATIONS = ("fx_a", "fx_b", "fx_c")
UNKNOWN_PLAN_ID = "f" * 32
ACCESS_SECRET = "hamcp739-test-access-secret"
CURRENT = {
    "alias": "Panel fixture",
    "description": "Before",
    "trigger": [{"platform": "event", "event_type": "hamcp739_fixture"}],
    "condition": [],
    "action": [{"service": "notify.fixture", "data": {"message": "No physical action"}}],
    "mode": "single",
}

INBOX_ANCHOR = (
    "        plan_metrics = self.repository.navigation_metrics()\n"
    "        reviews: list[dict[str, Any]] = []\n"
)
DETAIL_ANCHOR = (
    "        plan_metrics = self.repository.navigation_metrics()\n"
    "        try:\n"
    "            plans, _failures = self._resolved_plan_ids((plan_id,))\n"
)
INBOX_RESOLVE = "plans, _failures = self._resolved_plan_ids(candidate_ids, gaps=True)"
DETAIL_RESOLVE = "plans, _failures = self._resolved_plan_ids((plan_id,))"


def _after_metrics(anchor: str, line: str) -> tuple[str, str]:
    head = "        plan_metrics = self.repository.navigation_metrics()\n"
    return anchor, anchor.replace(head, head + f"        {line}\n", 1)


# The two calls HAMCP-739 removed, restored where they stood.
RESTORE_INBOX_ENSURE = _after_metrics(
    INBOX_ANCHOR, "self._ensure_projection_index_current()"
)
RESTORE_DETAIL_ENSURE = _after_metrics(
    DETAIL_ANCHOR, "self._ensure_projection_index_current()"
)
# The panel certifies the stale index as current without rebuilding it.
MARK_CURRENT_IN_INBOX = _after_metrics(
    INBOX_ANCHOR,
    "self._observed_plan_index_rebuild_count = self.repository.index_rebuild_count",
)


# HAMCP-738 D1a (D56): what GET /records says on the loop for a stale index.
RECORDS_STALE = (
    "<h2>Plans that could not be projected</h2><p>Index stale; the next plan "
    "list rebuilds it. These plans are not listed until then.</p>"
)


def _load_mutant(module, *replacements: tuple[str, str]):
    path = Path(module.__file__)
    source = path.read_text(encoding="utf-8")
    for old, new in replacements:
        if source.count(old) != 1:
            raise AssertionError(f"mutant anchor found {source.count(old)} times")
        source = source.replace(old, new)
    package = module.__name__.rsplit(".", 1)[0]
    name = f"{package}._hamcp739_mutant"
    spec = importlib.util.spec_from_loader(name, loader=None)
    mutant = importlib.util.module_from_spec(spec)
    mutant.__package__ = package
    mutant.__file__ = str(path)
    sys.modules[name] = mutant
    try:
        exec(compile(source, f"{path}<mutant>", "exec"), mutant.__dict__)
    finally:
        del sys.modules[name]
    return mutant.ChangeGovernanceService


class Clock:
    def __init__(self, value: datetime = START):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, **kwargs):
        self.value += timedelta(**kwargs)


class FakeGateway:
    def __init__(self):
        self.configs = {
            automation_id: {**copy.deepcopy(CURRENT), "id": automation_id}
            for automation_id in AUTOMATIONS
        }

    async def get(self, automation_id):
        return copy.deepcopy(self.configs.get(automation_id))

    async def write(self, automation_id, config):
        raise AssertionError("the panel tests never write")

    async def validate(self):
        return {"result": "valid", "errors": None}


class RuntimeShim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


async def _populate(root: Path) -> tuple[list[str], datetime]:
    """Terminal history plus one externally pending plan per automation."""

    clock = Clock()
    service = ChangeGovernanceService(
        ChangePlanRepository(root), FakeGateway(), now=clock
    )
    telemetry, context = begin_request("hamcp739-populate")
    telemetry.caller_id = "mcp-caller-a"
    plan_ids = []
    try:
        for automation_id in AUTOMATIONS:
            proposed = copy.deepcopy(CURRENT)
            proposed["description"] = f"After {automation_id}"
            created = await service.create_plan(
                title=f"Panel fixture {automation_id}",
                description="Governed description-only update",
                operation="update_automation",
                automation_id=automation_id,
                proposed_config=proposed,
            )
            service.approve(created["plan_id"], created["plan_hash"])
            plan_ids.append(created["plan_id"])
            clock.advance(seconds=1)
    finally:
        end_request(context)
    return plan_ids, clock.value


class _PanelStore:
    """A copied template store and services over it, as after a restart."""

    write_history = staticmethod(_write_terminal_history)
    history = HISTORY

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        logging.disable(logging.CRITICAL)
        cls._template_dir = tempfile.TemporaryDirectory()
        cls.template = Path(cls._template_dir.name) / "plans"
        cls.write_history(cls.template, cls.history)
        cls.plan_ids, cls.clock_value = asyncio.run(_populate(cls.template))
        # Approval candidates are listed newest first.
        cls.expected_order = list(reversed(cls.plan_ids))

    @classmethod
    def tearDownClass(cls):
        cls._template_dir.cleanup()
        logging.disable(logging.NOTSET)
        super().tearDownClass()

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = self.copy_store("plans")
        telemetry, context = begin_request("hamcp739-test")
        telemetry.caller_id = "mcp-caller-a"
        self.addCleanup(end_request, context)

    def copy_store(self, name: str) -> Path:
        root = Path(self._dir.name) / name
        shutil.copytree(self.template, root)
        return root

    def fresh(self, service_class=ChangeGovernanceService, *, root=None):
        root = self.root if root is None else root
        service = service_class(
            ChangePlanRepository(root),
            FakeGateway(),
            AuditLogger(str(root.parent / f"{root.name}-audit.jsonl"), ACCESS_SECRET),
            now=Clock(self.clock_value),
            sensitive_values=(ACCESS_SECRET,),
        )
        return service

    def projection_current(self, service) -> bool:
        return (
            service._observed_plan_index_rebuild_count
            == service.repository.index_rebuild_count
        )

    def make_current(self, service):
        service._ensure_projection_index_current()
        self.assertTrue(self.projection_current(service))

    def make_stale(self, service):
        # A navigation rebuild since the last projection pass (any of the
        # triggers in the HAMCP-739 map) leaves the projection index stale.
        service.repository.list()
        self.assertFalse(self.projection_current(service))

    @staticmethod
    def counters(service) -> dict[str, int]:
        repository = service.repository
        return {
            "records_deserialized": repository.records_deserialized,
            "full_history_scan_count": repository.full_history_scan_count,
            "index_rebuild_count": repository.index_rebuild_count,
            "projection_rebuilds": service._projection_index_rebuild_count,
        }

    def tamper_policy(self, plan_id: str, *, root=None) -> None:
        """Change the stored policy decision so projection fails."""

        path = (self.root if root is None else root) / f"{plan_id}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["policy_decision"]["reason_codes"] = ["hamcp739_tampered"]
        path.write_text(
            json.dumps(record, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

    def client(self, service):
        import httpx

        app = create_approval_application(
            RuntimeShim(service), administrator_verifier=admin_verifier()
        )
        transport = httpx.ASGITransport(app=app, client=("172.30.32.2", 12345))
        return httpx.AsyncClient(
            transport=transport,
            base_url="http://approval.local",
            headers={
                "X-Ingress-Path": "/api/hassio_ingress/testtoken123",
                "X-Remote-User-Id": "ha-user-1",
            },
        )


def _mask_nonce(text: str) -> str:
    return re.sub(r'name="csrf" value="[^"]+"', 'name="csrf" value="*"', text)


class PanelProjectionTests(_PanelStore, unittest.TestCase):
    # -- T1: the inbox reads only its candidates ------------------------------

    def check_inbox_with_stale_index(self, service_class=ChangeGovernanceService):
        reference = self.fresh(root=self.copy_store("reference"))
        self.make_current(reference)
        expected = reference.pending_external_reviews()

        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        before = self.counters(service)
        reviews = service.pending_external_reviews()
        after = self.counters(service)
        self.assertEqual(reviews, expected)
        self.assertEqual(after["projection_rebuilds"], before["projection_rebuilds"])
        self.assertEqual(
            after["records_deserialized"] - before["records_deserialized"],
            len(self.plan_ids),
        )

    def test_inbox_resolves_only_candidates_with_stale_index(self):
        self.check_inbox_with_stale_index()

    def test_mutant_inbox_rebuild_is_detected(self):
        mutant = _load_mutant(service_module, RESTORE_INBOX_ENSURE)
        with self.assertRaises(AssertionError):
            self.check_inbox_with_stale_index(mutant)

    # -- T2: the review page reads only the requested plan ---------------------

    def check_detail_with_stale_index(self, service_class=ChangeGovernanceService):
        target = self.plan_ids[1]
        reference = self.fresh(root=self.copy_store("reference"))
        self.make_current(reference)
        expected = reference.pending_external_review(target)
        self.assertIsNotNone(expected)

        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        before = self.counters(service)
        review = service.pending_external_review(target)
        middle = self.counters(service)
        unknown = service.pending_external_review(UNKNOWN_PLAN_ID)
        after = self.counters(service)
        self.assertEqual(review, expected)
        self.assertIsNone(unknown)
        self.assertEqual(after["projection_rebuilds"], before["projection_rebuilds"])
        self.assertEqual(
            middle["records_deserialized"] - before["records_deserialized"], 1
        )
        self.assertEqual(
            after["records_deserialized"], middle["records_deserialized"]
        )

    def test_review_resolves_only_requested_plan_with_stale_index(self):
        self.check_detail_with_stale_index()

    def test_mutant_review_rebuild_is_detected(self):
        mutant = _load_mutant(service_module, RESTORE_DETAIL_ENSURE)
        with self.assertRaises(AssertionError):
            self.check_detail_with_stale_index(mutant)

    # -- T3: projection validation still excludes a failing candidate ----------

    def check_projection_failure_excluded(self, service_class=ChangeGovernanceService):
        target = self.plan_ids[1]
        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        # The record is unchanged, so only projection validation can exclude
        # it: its challenge still matches.
        self.assertIsNotNone(service.pending_external_review(target))
        original = service._require_projection_policy_snapshot

        def fail_target(plan):
            if plan.plan_id == target:
                raise GovernanceError(
                    ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                    details={"resource_id": plan.plan_id},
                )
            return original(plan)

        before = self.counters(service)
        with patch.object(
            service, "_require_projection_policy_snapshot", side_effect=fail_target
        ):
            inbox = [review["plan_id"] for review in service.pending_external_reviews()]
            detail = service.pending_external_review(target)
        after = self.counters(service)
        self.assertEqual(inbox, [plan_id for plan_id in self.expected_order if plan_id != target])
        self.assertIsNone(detail)
        self.assertEqual(after["projection_rebuilds"], before["projection_rebuilds"])

    def test_projection_failed_candidate_is_excluded_with_stale_index(self):
        self.check_projection_failure_excluded()

    def test_mutant_unvalidated_inbox_is_detected(self):
        mutant = _load_mutant(
            service_module,
            (INBOX_RESOLVE, INBOX_RESOLVE.replace("gaps=True", "gaps=True, validate_policy=False")),
        )
        with self.assertRaises(AssertionError):
            self.check_projection_failure_excluded(mutant)

    def test_mutant_unvalidated_review_is_detected(self):
        mutant = _load_mutant(
            service_module,
            (DETAIL_RESOLVE, DETAIL_RESOLVE.replace("((plan_id,))", "((plan_id,), validate_policy=False)")),
        )
        with self.assertRaises(AssertionError):
            self.check_projection_failure_excluded(mutant)

    def test_tampered_candidate_is_excluded_with_stale_index(self):
        target = self.plan_ids[1]
        service = self.fresh()
        self.make_current(service)
        self.tamper_policy(target)
        self.make_stale(service)
        before = self.counters(service)
        inbox = [review["plan_id"] for review in service.pending_external_reviews()]
        detail = service.pending_external_review(target)
        after = self.counters(service)
        self.assertEqual(inbox, [plan_id for plan_id in self.expected_order if plan_id != target])
        self.assertIsNone(detail)
        self.assertEqual(after["projection_rebuilds"], before["projection_rebuilds"])

    # -- T5: index readers still refresh the stale index -----------------------

    def check_list_plans_refreshes(self, service_class=ChangeGovernanceService):
        target = self.plan_ids[1]
        service = self.fresh(service_class)
        self.make_current(service)
        # The failure appears after the last projection pass.
        self.tamper_policy(target)
        self.make_stale(service)
        service.pending_external_reviews()
        service.pending_external_review(self.plan_ids[0])
        before = self.counters(service)
        listed = service.list_plans(limit=100)
        after = self.counters(service)
        self.assertEqual(after["projection_rebuilds"] - before["projection_rebuilds"], 1)
        self.assertEqual(listed["projection_failure_count"], 1)

    def test_list_plans_still_refreshes_after_panel_use(self):
        self.check_list_plans_refreshes()

    def test_mutant_panel_marks_index_current_is_detected(self):
        mutant = _load_mutant(service_module, MARK_CURRENT_IN_INBOX)
        with self.assertRaises(AssertionError):
            self.check_list_plans_refreshes(mutant)

    # -- T6: the startup reconcile reads only candidates -----------------------

    def check_startup_reconcile(self, service_class=ChangeGovernanceService):
        # A restarted service whose index went stale before the reconcile
        # (application.py passes this list to reconcile_pending).
        service = self.fresh(service_class)
        self.make_stale(service)
        before = self.counters(service)
        pending = service.pending_external_reviews()
        after = self.counters(service)
        self.assertEqual([review["plan_id"] for review in pending], self.expected_order)
        self.assertEqual(after["projection_rebuilds"], before["projection_rebuilds"])
        self.assertEqual(after["full_history_scan_count"], before["full_history_scan_count"])

    def test_startup_reconcile_does_not_rebuild(self):
        self.check_startup_reconcile()

    def test_mutant_startup_rebuild_is_detected(self):
        mutant = _load_mutant(service_module, RESTORE_INBOX_ENSURE)
        with self.assertRaises(AssertionError):
            self.check_startup_reconcile(mutant)

    # -- (a): same reviews in the same order, stale or current -----------------

    def check_stale_matches_current(self, service_class=ChangeGovernanceService):
        stale = self.fresh(service_class)
        self.make_current(stale)
        self.make_stale(stale)
        current = self.fresh(service_class, root=self.copy_store("current"))
        self.make_current(current)
        stale_reviews = stale.pending_external_reviews()
        current_reviews = current.pending_external_reviews()
        self.assertEqual([review["plan_id"] for review in stale_reviews], self.expected_order)
        self.assertEqual(stale_reviews, current_reviews)
        for plan_id in self.plan_ids:
            self.assertEqual(
                stale.pending_external_review(plan_id),
                current.pending_external_review(plan_id),
            )
        self.assertFalse(self.projection_current(stale))

    def test_stale_and_current_outputs_are_identical(self):
        self.check_stale_matches_current()

    def test_mutant_reordered_inbox_is_detected(self):
        mutant = _load_mutant(
            service_module,
            (
                "        plans, _failures = self._resolved_plan_ids(candidate_ids, gaps=True)\n"
                "        for plan in plans:\n",
                "        plans, _failures = self._resolved_plan_ids(candidate_ids, gaps=True)\n"
                "        for plan in reversed(plans):\n",
            ),
        )
        with self.assertRaises(AssertionError):
            self.check_stale_matches_current(mutant)

    # -- (b): inbox and review leave every rebuild counter unchanged -----------

    def check_rebuild_counters(self, service_class=ChangeGovernanceService):
        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        before = self.counters(service)
        service.pending_external_reviews()
        service.pending_external_review(self.plan_ids[0])
        service.pending_external_review(UNKNOWN_PLAN_ID)
        after = self.counters(service)
        for key in ("projection_rebuilds", "index_rebuild_count", "full_history_scan_count"):
            self.assertEqual(after[key], before[key], key)
        # Nothing certified the stale index as current.
        self.assertFalse(self.projection_current(service))

    def test_inbox_and_review_leave_rebuild_counters_unchanged(self):
        self.check_rebuild_counters()

    def test_mutant_inbox_store_scan_is_detected(self):
        mutant = _load_mutant(
            service_module, _after_metrics(INBOX_ANCHOR, "self.repository.list()")
        )
        with self.assertRaises(AssertionError):
            self.check_rebuild_counters(mutant)

    # -- (c): every candidate passes _load_for_projection ----------------------

    def check_every_candidate_validated(self, service_class=ChangeGovernanceService):
        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        candidates = list(service.repository.approval_candidate_ids())
        self.assertEqual(sorted(candidates), sorted(self.plan_ids))
        with patch.object(
            service, "_load_for_projection", wraps=service._load_for_projection
        ) as spy:
            reviews = service.pending_external_reviews()
            inbox_loads = [call.args[0] for call in spy.call_args_list]
            spy.reset_mock()
            review = service.pending_external_review(self.plan_ids[0])
            detail_loads = [call.args[0] for call in spy.call_args_list]
        self.assertEqual(len(reviews), len(candidates))
        self.assertIsNotNone(review)
        self.assertEqual(inbox_loads, candidates)
        self.assertEqual(detail_loads, [self.plan_ids[0]])

    def test_every_candidate_passes_projection_validation(self):
        self.check_every_candidate_validated()

    def test_mutant_inbox_without_projection_load_is_detected(self):
        mutant = _load_mutant(
            service_module,
            (INBOX_RESOLVE, "plans = [self.repository.get(plan_id) for plan_id in candidate_ids]"),
        )
        with self.assertRaises(AssertionError):
            self.check_every_candidate_validated(mutant)

    def test_mutant_review_without_projection_load_is_detected(self):
        mutant = _load_mutant(
            service_module,
            (
                DETAIL_RESOLVE,
                "plans = [plan for plan in [self.repository.get(plan_id)] if plan is not None]",
            ),
        )
        with self.assertRaises(AssertionError):
            self.check_every_candidate_validated(mutant)


class PanelHttpTests(_PanelStore, unittest.IsolatedAsyncioTestCase):
    # -- T4: inbox, review and the post-decision inbox count -------------------

    async def panel_pages(self, service, target):
        async with self.client(service) as client:
            inbox = await client.get("/")
            review = await client.get(f"/plans/{target}")
            self.assertEqual(inbox.status_code, 200)
            self.assertEqual(review.status_code, 200)
            form = {
                field: re.search(rf'name="{field}" value="([^"]+)"', review.text).group(1)
                for field in ("csrf", "challenge_id", "plan_hash")
            }
            decided = await client.post(
                f"/plans/{target}/approve", data={**form, "approval_kind": "apply"}
            )
            self.assertEqual(decided.status_code, 200)
        return [inbox.text, _mask_nonce(review.text), decided.text]

    async def check_http_panel(self, service_class=ChangeGovernanceService):
        target = self.plan_ids[0]
        reference = self.fresh(root=self.copy_store("reference"))
        self.make_current(reference)
        expected = await self.panel_pages(reference, target)

        service = self.fresh(service_class)
        self.make_current(service)
        self.make_stale(service)
        before = self.counters(service)
        pages = await self.panel_pages(service, target)
        after = self.counters(service)
        self.assertEqual(pages, expected)
        self.assertIn(
            f"Review remaining approvals ({len(self.plan_ids) - 1})", pages[2]
        )
        for key in ("projection_rebuilds", "index_rebuild_count", "full_history_scan_count"):
            self.assertEqual(after[key], before[key], key)
        # Candidates only, never the history.
        self.assertLess(
            after["records_deserialized"] - before["records_deserialized"],
            self.history // 4,
        )

    async def test_panel_pages_do_not_rebuild_with_stale_index(self):
        await self.check_http_panel()

    async def test_mutant_panel_inbox_rebuild_is_detected(self):
        mutant = _load_mutant(service_module, RESTORE_INBOX_ENSURE)
        with self.assertRaises(AssertionError):
            await self.check_http_panel(mutant)

    async def test_mutant_panel_review_rebuild_is_detected(self):
        mutant = _load_mutant(service_module, RESTORE_DETAIL_ENSURE)
        with self.assertRaises(AssertionError):
            await self.check_http_panel(mutant)

    # -- T7 (recast): /records output is unchanged by HAMCP-739 ----------------
    #
    # HAMCP-738 D1a (J-D1a, D56): on the loop, GET /records no longer scans a
    # stale index; it says the index is stale. Before HAMCP-739 the panel pages
    # refreshed the index, so the page listed the plans. The stuck plans
    # themselves are unchanged: read off the loop, both services report the
    # same list, and the page never claims a stale index is current.

    async def records_after_panel(self, service_class, root):
        target = self.plan_ids[1]
        service = self.fresh(service_class, root=root)
        self.make_current(service)
        self.tamper_policy(target, root=root)
        self.make_stale(service)
        async with self.client(service) as client:
            self.assertEqual((await client.get("/")).status_code, 200)
            self.assertEqual(
                (await client.get(f"/plans/{self.plan_ids[0]}")).status_code, 200
            )
            records = await client.get("/records")
        self.assertEqual(records.status_code, 200)
        stuck = await asyncio.to_thread(service.stuck_governance_records)
        return records.text, stuck["projection_failed_plans"]

    async def check_records_unchanged(self, service_class=ChangeGovernanceService):
        before_p1 = _load_mutant(
            service_module, RESTORE_INBOX_ENSURE, RESTORE_DETAIL_ENSURE
        )
        expected, expected_stuck = await self.records_after_panel(
            before_p1, self.copy_store("before-p1")
        )
        self.assertIn(self.plan_ids[1], expected)
        page, stuck = await self.records_after_panel(service_class, self.root)
        self.assertIn(RECORDS_STALE, page)
        self.assertNotIn(self.plan_ids[1], page)
        self.assertEqual(stuck, expected_stuck)
        self.assertIn(self.plan_ids[1], json.dumps(stuck))

    async def test_records_output_is_unchanged_by_panel_change(self):
        await self.check_records_unchanged()

    async def test_mutant_records_after_marked_current_is_detected(self):
        mutant = _load_mutant(service_module, MARK_CURRENT_IN_INBOX)
        with self.assertRaises(AssertionError):
            await self.check_records_unchanged(mutant)


def _write_large_history(root: Path, count: int) -> None:
    """Terminal plans with large stored pre-images (about 80 KB each)."""

    root.mkdir(parents=True, exist_ok=True)
    pre_image = {
        "alias": "Synthetic pre-image",
        "trigger": [],
        "condition": [],
        "mode": "single",
        "action": [
            {"service": "notify.fixture", "data": {"message": f"step {index}", "n": index}}
            for index in range(600)
        ],
    }
    for index in range(1, count + 1):
        plan_id = f"{index:032x}"
        payload = _terminal_plan_payload(plan_id)
        payload["current_config"] = pre_image
        payload["normalized_current_config"] = pre_image
        (root / f"{plan_id}.json").write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )


class PanelLoopLagTests(_PanelStore, unittest.IsolatedAsyncioTestCase):
    """T8 (secondary): the inbox does not stall the event loop.

    The inbox route runs synchronously on the event loop, so the loop block it
    causes grows with the stored records it reads. Over a store of large
    pre-images the served inbox must read only its candidates, never a number
    that grows with the store. HAMCP-759 replaced the earlier wall-clock gap
    check with these record counts, which do not depend on runner speed; the
    loop-block timing belongs to the Evidence-only probe (HAMCP-738 D0).
    """

    write_history = staticmethod(_write_large_history)
    history = 400

    async def check_inbox_reads(self, service_class=ChangeGovernanceService):
        service = self.fresh(service_class)
        self.make_stale(service)
        before = self.counters(service)
        async with self.client(service) as client:
            response = await client.get("/")
        after = self.counters(service)
        self.assertEqual(response.status_code, 200)
        for plan_id in self.plan_ids:
            self.assertIn(plan_id, response.text)
        delta = {key: after[key] - before[key] for key in before}
        # Only the externally pending candidates are read, whatever the
        # history size; no rebuild or whole-history scan runs in the request.
        self.assertEqual(delta["records_deserialized"], len(self.plan_ids))
        self.assertLess(delta["records_deserialized"], self.history)
        self.assertEqual(delta["projection_rebuilds"], 0)
        self.assertEqual(delta["full_history_scan_count"], 0)
        self.assertEqual(delta["index_rebuild_count"], 0)

    async def test_inbox_does_not_stall_loop_with_stale_index(self):
        await self.check_inbox_reads()

    async def test_mutant_inbox_rebuild_stalls_loop(self):
        mutant = _load_mutant(service_module, RESTORE_INBOX_ENSURE)
        with self.assertRaises(AssertionError):
            await self.check_inbox_reads(mutant)

if __name__ == "__main__":
    unittest.main()
