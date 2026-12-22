"""HAMCP-745/856/740/574/870: plan states and counts read truthfully.

Stored records are never rewritten by any of these reads. Synthetic only.
"""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.handoff.provider import (  # noqa: E402
    EngineeringHandoffProvider,
)
from ha_mcp_engineering.incident.models import (  # noqa: E402
    IncidentSourceCoverage,
)
from tests import test_hamcp183_entity_registry_error_truth as h183  # noqa: E402
from tests.test_f2_policy_approval import F2ApprovalTestCase  # noqa: E402


class _Shim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


def handoff_item(service, plan_id):
    """The handoff row for one stored plan, built the way _collect does."""

    provider = EngineeringHandoffProvider(
        governance=_Shim(service), incident=None, dependency_index=None,
        rest_client=None, health=None,
    )
    plan = service.repository.get(plan_id)
    return provider._plan_item(
        plan, {}, effective_status=service._effective_plan_status(plan),
        governance_service=service,
    )


def shown_dispatch(service, plan_id):
    """``dispatch_may_have_occurred`` in every read that shows a status."""

    listed = next(
        item for item in service.list_plans(limit=50)["plans"]
        if item["plan_id"] == plan_id
    )
    return {
        service.get_plan(plan_id)["dispatch_may_have_occurred"],
        service.get_plan_observability(plan_id)["dispatch_may_have_occurred"],
        listed["dispatch_may_have_occurred"],
    }


def rewrite(repository, plan_id, change):
    plan = repository.get(plan_id)
    change(plan)
    repository.save(plan)


class SentThenExpiredTests(h183.LoopbackRegistryTestCase):
    """HAMCP-870: how a sent plan reaches "expired", on a made-up plan."""

    async def sent_and_observing(self):
        created = await self.approved()
        self.assign_then_fail("unknown_error")
        self.peer.readback_fault = "unknown_error"
        result = await self.apply(created)
        self.assertEqual(result["task_state"], "observing")
        self.assertEqual(len(self.ws.updates()), 1)
        plan = self.repository.get(created["plan_id"])
        self.assertEqual(plan.status, PlanStatus.VERIFICATION_REQUIRED)
        self.assertEqual(plan.execution_outcome, "observing")
        return created["plan_id"]

    async def test_a_read_after_the_expiry_time_stores_expired(self):
        # The path: nothing settles the observing task, and the next read
        # past expires_at expires the plan, sent or not.
        plan_id = await self.sent_and_observing()
        self.clock[0] += timedelta(days=30)
        self.assertEqual(self.service.get_plan(plan_id)["status"], "expired")
        stored = self.repository.get(plan_id)
        self.assertEqual(stored.status, PlanStatus.EXPIRED)
        self.assertEqual(stored.execution_outcome, "observing")
        self.assertEqual(shown_dispatch(self.service, plan_id), {True})

    async def test_handoff_keeps_it_as_work_to_check(self):
        plan_id = await self.sent_and_observing()
        self.clock[0] += timedelta(days=30)
        self.service.get_plan(plan_id)
        item = handoff_item(self.service, plan_id)
        self.assertEqual(item.section, "outstanding_work")
        self.assertEqual(item.status, "pending")
        self.assertIs(item.manual_review_required, True)
        self.assertIn("may have been sent", item.summary)
        self.assertIn("by hand", item.summary)

    async def test_an_approved_plan_that_expired_unsent_is_history(self):
        created = await self.approved()
        plan_id = created["plan_id"]
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})
        self.clock[0] += timedelta(days=30)
        self.assertEqual(self.service.get_plan(plan_id)["status"], "expired")
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})
        item = handoff_item(self.service, plan_id)
        self.assertEqual(
            (item.section, item.status),
            ("confirmed_findings", "not_applicable"),
        )
        self.assertIn("Nothing was sent", item.summary)

    async def test_a_verified_f3_plan_reads_as_completed_work(self):
        # HAMCP-745: F3 stores verification "verified", not "passed".
        created = await self.approved()
        await self.apply(created)
        plan = self.repository.get(created["plan_id"])
        self.assertEqual(plan.verification.status, "verified")
        item = handoff_item(self.service, created["plan_id"])
        self.assertEqual(
            (item.section, item.status), ("completed_work", "verified")
        )
        self.assertEqual(
            shown_dispatch(self.service, created["plan_id"]), {True}
        )


class StoredEvidenceTests(F2ApprovalTestCase):
    """The closed table over stored plan evidence (no F3 task)."""

    async def approved(self):
        created = await self.create_standard()
        await self.fully_approve(created)
        return created["plan_id"], created["plan_hash"]

    def evidence(self, plan_id):
        return self.service._dispatch_may_have_occurred(
            self.repository.get(plan_id)
        )

    async def test_never_approved_and_never_applied_are_not_sent(self):
        created = await self.create_standard()
        self.assertIs(self.evidence(created["plan_id"]), False)
        plan_id, _ = await self.approved()
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})

    async def test_an_applied_plan_was_sent(self):
        plan_id, plan_hash = await self.approved()
        await self.service.apply(plan_id, plan_hash)
        self.assertEqual(shown_dispatch(self.service, plan_id), {True})

    async def test_consumed_approval_with_no_other_evidence_is_unknown(self):
        plan_id, _ = await self.approved()

        def change(plan):
            plan.approval.consumed_at = self.clock().isoformat()
            plan.status = PlanStatus.EXPIRED

        rewrite(self.repository, plan_id, change)
        self.assertIsNone(self.evidence(plan_id))
        item = handoff_item(self.service, plan_id)
        self.assertEqual(item.section, "outstanding_work")
        self.assertIn("may have been sent", item.summary)

    def synthetic(self, **over):
        plan = SimpleNamespace(
            plan_id="plan_" + "0" * 32, contract_version=1, operational=None,
            operations=[], events=[], applied_at=None,
            status=PlanStatus.EXPIRED,
            approval=SimpleNamespace(
                consumed_at="2026-01-01T00:00:00+00:00",
                elevated_risk_acknowledgement=None,
            ),
            rollback=SimpleNamespace(status="unavailable", rolled_back_at=None),
        )
        for key, value in over.items():
            setattr(plan, key, value)
        return self.service._dispatch_may_have_occurred(plan)

    def test_operational_attempt_count(self):
        def operational(count):
            return SimpleNamespace(dispatch={"attempt_count": count})

        self.assertIsNone(
            self.synthetic(contract_version=3, operational=operational(None))
        )

        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        self.assertIs(self.synthetic(operational=operational(1)), True)
        self.assertIsNone(self.synthetic(operational=operational(0)))
        self.assertIsNone(self.synthetic(operational=operational("1")))
        self.assertIs(
            self.synthetic(operational=operational(0), approval=unconsumed),
            False,
        )
        self.assertIs(
            self.synthetic(operational=operational(1), approval=unconsumed),
            True,
        )

    def test_configuration_write_receipts(self):
        def plan(*receipts):
            return self.synthetic(
                contract_version=2,
                operations=[
                    SimpleNamespace(execution_receipt=item)
                    for item in receipts
                ],
                events=[SimpleNamespace(event="configuration_operation_started")],
            )

        sent, unsent = {"write_attempted": True}, {"write_attempted": False}
        self.assertIs(plan(unsent, sent), True)
        self.assertIs(plan(unsent, unsent), False)
        # A started operation whose receipt says nothing is not "unsent".
        self.assertIs(plan(unsent, {}), True)
        self.assertIsNone(
            self.synthetic(
                contract_version=2,
                operations=[SimpleNamespace(execution_receipt={})],
            )
        )

    def test_receipts_count_only_on_configuration_plans(self):
        unsent = SimpleNamespace(execution_receipt={"write_attempted": False})
        self.assertIs(
            self.synthetic(
                contract_version=3,
                operations=[unsent],
                events=[SimpleNamespace(event="change_apply_started")],
            ),
            True,
        )

    def test_a_compacted_plan_view_keeps_the_field(self):
        core = ChangeGovernanceService._compact_plan_observability_core(
            {"plan_id": "plan_x", "dispatch_may_have_occurred": None}
        )
        self.assertIn("dispatch_may_have_occurred", core)

    def test_each_kind_of_positive_marker(self):
        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        for name, over in {
            "applied_at": {"applied_at": "2026-01-01T00:00:00+00:00"},
            "status": {"status": PlanStatus.VERIFICATION_REQUIRED},
            "legacy_event": {
                "events": [SimpleNamespace(event="change_apply_started")]
            },
            "operational_event": {
                "events": [
                    SimpleNamespace(event="controlled_reload_dispatch_recorded")
                ]
            },
            "rollback": {
                "rollback": SimpleNamespace(
                    status="applying", rolled_back_at=None
                )
            },
        }.items():
            with self.subTest(marker=name):
                self.assertIs(
                    self.synthetic(approval=unconsumed, **over), True
                )

    def test_consumption_is_read_from_every_place_it_is_recorded(self):
        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        acknowledged = SimpleNamespace(
            consumed_at=None,
            elevated_risk_acknowledgement=SimpleNamespace(
                consumed_at="2026-01-01T00:00:00+00:00"
            ),
        )
        self.assertIs(self.synthetic(approval=unconsumed), False)
        self.assertIsNone(self.synthetic(approval=acknowledged))
        self.assertIsNone(
            self.synthetic(
                approval=unconsumed,
                events=[
                    SimpleNamespace(event="external_approval_consumed")
                ],
            )
        )

    def test_each_f3_phase(self):
        # Every phase the shared facts can report, and one that does not
        # exist yet: only a proven non-send is False.
        for phase, expected in {
            "not_dispatched_pre_intent": False,
            "not_dispatched_already_present": False,
            "intent_recorded_not_sent": False,
            "intent_recorded_send_uncertain": True,
            "sent_failed_mutation_unproven": True,
            "sent_response_received": True,
            "sent_rejected_no_mutation": True,
            "synthetic_new_phase": None,
        }.items():
            with self.subTest(phase=phase):
                with patch.object(
                    self.service, "_f3_plan_dispatch_facts",
                    return_value=SimpleNamespace(dispatch_phase=phase),
                ):
                    self.assertIs(self.synthetic(), expected)

    async def test_dead_plan_names_its_status_before_and_after_expiry(self):
        # HAMCP-740.
        plan_id, _ = await self.approved()
        rewrite(
            self.repository, plan_id,
            lambda plan: setattr(plan, "status", PlanStatus.FAILED),
        )
        for label in ("unexpired", "approval_expired"):
            with self.subTest(label):
                effect = self.service.get_plan(plan_id)["approval_effect"]
                self.assertEqual(effect["reason"], "plan_status_failed")
                self.assertEqual(effect["effect"], "approved_not_dispatchable")
            rewrite(
                self.repository, plan_id,
                lambda plan: setattr(
                    plan.approval, "approval_expires_at",
                    (self.clock() - timedelta(minutes=1)).isoformat(),
                ),
            )

    async def test_handoff_approved_plan_says_whether_it_can_run(self):
        # HAMCP-574.
        plan_id, plan_hash = await self.approved()
        normal = handoff_item(self.service, plan_id)
        self.assertIn("has external approval but remains unapplied",
                      normal.summary)
        self.assertNotIn("refused", normal.summary)
        self.gateway.configs["fixture"]["description"] = "Changed elsewhere"
        with self.assertRaises(Exception):
            await self.service.apply(plan_id, plan_hash)
        refused = handoff_item(self.service, plan_id)
        self.assertEqual(refused.section, "outstanding_work")
        self.assertIn("refused before dispatch (stale_target_state)",
                      refused.summary)
        rewrite(
            self.repository, plan_id,
            lambda plan: setattr(
                plan.approval, "approval_expires_at",
                (self.clock() - timedelta(minutes=1)).isoformat(),
            ),
        )
        lapsed = handoff_item(self.service, plan_id)
        self.assertIn("no longer authorizes dispatch", lapsed.summary)
        self.assertNotIn("has external approval but", lapsed.summary)

    async def test_handoff_verification_states(self):
        # HAMCP-745: verified, per plan kind; anything else is not.
        plan_id, plan_hash = await self.approved()
        await self.service.apply(plan_id, plan_hash)
        plan = self.repository.get(plan_id)
        self.assertEqual(plan.verification.status, "passed")
        provider = EngineeringHandoffProvider(
            governance=_Shim(self.service), incident=None,
            dependency_index=None, rest_client=None, health=None,
        )

        def section(stored, operational=None):
            plan.verification.status = stored
            plan.operational = (
                None if operational is None else SimpleNamespace(
                    verification=SimpleNamespace(status=operational),
                    dispatch={"attempt_count": 1},
                )
            )
            return provider._plan_item(plan, {}).section

        for stored, operational, expected in (
            ("passed", None, "completed_work"),
            ("verified", None, "completed_work"),
            ("not_run", "verified", "completed_work"),
            ("failed", None, "outstanding_work"),
            ("not_run", None, "outstanding_work"),
            ("not_run", "indeterminate", "outstanding_work"),
            ("failed", "verified", "outstanding_work"),
        ):
            with self.subTest(stored=stored, operational=operational):
                self.assertEqual(section(stored, operational), expected)


class CarriedOmittedCountTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-856: a handoff coverage row keeps the upstream cut counts."""

    async def test_omitted_counts_are_added_to_the_handoff_row(self):
        upstream = IncidentSourceCoverage(
            "logbook", "direct_ha_api", "logbook_read", "partial", True, False,
            warnings=[f"warning_{index}" for index in range(14)],
            coverage_limitations=[f"limit_{index:02}" for index in range(13)],
        ).public()

        async def analyze(**kwargs):
            return SimpleNamespace(
                data={"source_coverage_matrix": [upstream]},
                partial=True, warnings=[],
            )

        provider = EngineeringHandoffProvider(
            governance=None, incident=SimpleNamespace(analyze=analyze),
            dependency_index=None, rest_client=None, health=None,
        )
        _, _, coverage, _ = await provider._incident_context({
            "focus_entity_ids": [], "automation_ids": [],
            "lookback_hours": 24, "include_dependency_context": False,
            "include_integrity_context": False,
            "include_reliability_context": False,
            "handoff_type": "incident",
        })
        row = next(
            item.public() for item in coverage
            if item.source_type == "logbook"
        )
        self.assertEqual(row["warnings_omitted"], 4)
        self.assertEqual(row["coverage_limitations_omitted"], 3)


if __name__ == "__main__":
    unittest.main()
