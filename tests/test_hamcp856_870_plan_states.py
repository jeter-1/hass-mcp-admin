"""HAMCP-745/856/740/574/870: plan states and counts read truthfully.

Stored records are never rewritten by any of these reads. Synthetic only.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    F3RuntimeIntegration,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.task_storage import (  # noqa: E402
    ExecutionTaskStorageError,
)
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.task_models import (  # noqa: E402
    ExecutionTaskState,
)
from ha_mcp_engineering.governance.models import (  # noqa: E402
    ApprovalState,
    StepExecutionStatus,
)
from ha_mcp_engineering.governance.resources import (  # noqa: E402
    ConfigurationMutationNotDispatchedError,
)
from ha_mcp_engineering.handoff.provider import (  # noqa: E402
    EngineeringHandoffProvider,
    _merge_coverage_rows,
)
from ha_mcp_engineering.handoff.service import (  # noqa: E402
    HandoffGenerationService,
)
from ha_mcp_engineering.incident.models import (  # noqa: E402
    IncidentSourceCoverage,
)
from tests import load_fixture  # noqa: E402
from tests import test_dev14_configuration_plans as dev14  # noqa: E402
from tests import test_hamcp181_dispatch_facts as df181  # noqa: E402
from tests import test_hamcp183_entity_registry_error_truth as h183  # noqa: E402
from tests import test_hamcp752_prompt_verification as h752  # noqa: E402
from tests.load_fixture import lifted_time_budgets  # noqa: E402
from tests.test_handoff_generation import request as handoff_request  # noqa: E402
from tests.test_f2_policy_approval import F2ApprovalTestCase  # noqa: E402


class _Shim:
    def __init__(self, service):
        self.service = service

    def require(self):
        return self.service


def handoff_provider(service):
    return EngineeringHandoffProvider(
        governance=_Shim(service), incident=None,
        dependency_index=SimpleNamespace(
            active_identity=lambda: {
                "valid": False, "generation": 0, "fingerprint": "",
            }
        ),
        rest_client=None, health=None,
    )


def governance_only(plan_id, **over):
    return handoff_request(
        handoff_type="change", change_plan_ids=[plan_id],
        include_runtime_health=False, include_dependency_context=False,
        include_integrity_context=False, include_reliability_context=False,
        include_incident_context=False, include_recommendations=False,
        **over,
    )


async def handoff_item(service, plan_id):
    """The handoff row for one stored plan, as a real handoff collects it."""

    bundle = await handoff_provider(service)._collect(governance_only(plan_id))
    (item,) = [
        item for item in bundle.items
        if item.title.startswith("Change plan:")
        and plan_id in item.change_plan_ids
    ]
    return item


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
        item = await handoff_item(self.service, plan_id)
        self.assertEqual(item.section, "outstanding_work")
        self.assertEqual(item.status, "pending")
        self.assertEqual(item.severity, "high")
        self.assertIs(item.manual_review_required, True)
        output = await HandoffGenerationService(
            handoff_provider(self.service)
        ).generate(**governance_only(plan_id))
        self.assertEqual(output.data["handoff_status"], "blocked")
        self.assertIn("may have been sent", item.summary)
        self.assertIn("by hand", item.summary)

    async def test_an_approved_plan_that_expired_unsent_is_history(self):
        created = await self.approved()
        plan_id = created["plan_id"]
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})
        self.clock[0] += timedelta(days=30)
        self.assertEqual(self.service.get_plan(plan_id)["status"], "expired")
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})
        item = await handoff_item(self.service, plan_id)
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
        item = await handoff_item(self.service, created["plan_id"])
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
        item = await handoff_item(self.service, plan_id)
        self.assertEqual(item.section, "outstanding_work")
        self.assertIn("may have been sent", item.summary)

    def synthetic(self, f3_facts=None, **over):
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
        return self.service._dispatch_may_have_occurred(
            plan, f3_facts=f3_facts
        )

    def test_operational_attempt_count(self):
        def operational(count):
            return SimpleNamespace(
                dispatch={"attempt_count": count},
                verification=SimpleNamespace(attempt_count=0),
            )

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
        # Either mark of an answer says it went, whatever "attempted" says.
        self.assertIs(
            plan({**unsent, "provider_response_received": True}), True
        )
        self.assertIs(
            plan({**unsent, "write_result": "provider_rejected"}), True
        )
        self.assertIs(
            plan({**unsent, "write_result": "not_dispatched",
                  "provider_response_received": False}),
            False,
        )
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
            **{
                f"rollback_{state}": {
                    "rollback": SimpleNamespace(
                        status=state, rolled_back_at=None
                    )
                }
                for state in (
                    "applying", "rolled_back", "failed",
                    "verification_failed",
                )
            },
        }.items():
            with self.subTest(marker=name):
                self.assertIs(
                    self.synthetic(approval=unconsumed, **over), True
                )

    def test_a_rollback_that_never_started_is_not_a_send(self):
        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        for state in ("unavailable", "available", "awaiting_approval"):
            with self.subTest(state):
                self.assertIs(
                    self.synthetic(
                        approval=unconsumed,
                        rollback=SimpleNamespace(
                            status=state, rolled_back_at=None
                        ),
                    ),
                    False,
                )

    def test_operational_dispatch_intent_markers(self):
        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        for name, dispatch, attempts, expected in (
            ("dispatched", {"dispatched": True}, 0, True),
            ("readback", {}, 1, True),
            ("neither", {"dispatched": False}, 0, False),
            ("unreadable", None, 0, False),
        ):
            with self.subTest(name):
                self.assertIs(
                    self.synthetic(
                        approval=unconsumed,
                        operational=SimpleNamespace(
                            dispatch=dispatch,
                            verification=SimpleNamespace(
                                attempt_count=attempts
                            ),
                        ),
                    ),
                    expected,
                )

    def test_a_consumed_approval_state_counts_as_consumption(self):
        for name, over in (
            ("state", {"state": ApprovalState.CONSUMED}),
            ("bundle", {"bundle_state": "consumed"}),
        ):
            with self.subTest(name):
                self.assertIsNone(
                    self.synthetic(
                        approval=SimpleNamespace(
                            consumed_at=None,
                            elevated_risk_acknowledgement=None,
                            **over,
                        )
                    )
                )

    def test_loaded_task_facts_outrank_an_unmarked_record(self):
        unconsumed = SimpleNamespace(
            consumed_at=None, elevated_risk_acknowledgement=None
        )
        for phase, expected in (
            ("sent_response_received", True),
            ("intent_recorded_send_uncertain", True),
            ("not_dispatched_pre_intent", False),
        ):
            with self.subTest(phase):
                with patch.object(
                    self.service, "_f3_plan_dispatch_facts",
                    return_value=SimpleNamespace(dispatch_phase=phase),
                ):
                    plan_facts = self.service._f3_plan_dispatch_facts
                    self.assertIs(
                        self.synthetic(
                            approval=unconsumed,
                            f3_facts=lambda: plan_facts(None),
                        ),
                        expected,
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
        normal = await handoff_item(self.service, plan_id)
        self.assertIn("has external approval but remains unapplied",
                      normal.summary)
        self.assertNotIn("refused", normal.summary)
        self.gateway.configs["fixture"]["description"] = "Changed elsewhere"
        with self.assertRaises(Exception):
            await self.service.apply(plan_id, plan_hash)
        refused = await handoff_item(self.service, plan_id)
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
        lapsed = await handoff_item(self.service, plan_id)
        self.assertIn("no longer authorizes dispatch", lapsed.summary)
        self.assertNotIn("has external approval but", lapsed.summary)

    async def test_handoff_verification_states(self):
        # HAMCP-745: verified on the plan record; anything else is not.
        plan_id, plan_hash = await self.approved()
        await self.service.apply(plan_id, plan_hash)
        self.assertEqual(
            self.repository.get(plan_id).verification.status, "passed"
        )
        for stored, expected in (
            ("passed", "completed_work"),
            ("verified", "completed_work"),
            ("failed", "outstanding_work"),
            ("not_run", "outstanding_work"),
        ):
            with self.subTest(stored=stored):
                rewrite(
                    self.repository, plan_id,
                    lambda plan: setattr(plan.verification, "status", stored),
                )
                item = await handoff_item(self.service, plan_id)
                self.assertEqual(item.section, expected)

    def test_verification_stored_outside_the_plan_record(self):
        verified = ChangeGovernanceService._verified_outside_plan_record

        def task(state, status, authority="f3_child_sequence"):
            return SimpleNamespace(
                state=state, verification_summary={"status": status},
                legacy_projection={"execution_authority": authority},
            )

        def operational(status):
            return SimpleNamespace(
                operational=SimpleNamespace(
                    verification=SimpleNamespace(status=status)
                ),
                contract_version=3, operations=[],
                configuration_check_status=None,
            )

        def configuration(check="valid", version=2, *steps):
            return SimpleNamespace(
                operational=None, contract_version=version,
                configuration_check_status=check,
                operations=[
                    SimpleNamespace(
                        execution_status=execution,
                        verification=SimpleNamespace(status=status),
                    )
                    for execution, status in steps
                ],
            )

        good = ExecutionTaskState.SUCCEEDED_VERIFIED
        done = (StepExecutionStatus.APPLIED_VERIFIED, "passed")
        f3 = operational("verified")
        for name, plan, found, unreadable, expected in (
            ("f3 task", f3, task(good, "verified"), False, True),
            ("f3 other state", f3,
             task(ExecutionTaskState.DISPATCHING, "verified"), False, False),
            ("f3 other status", f3, task(good, "pending"), False, False),
            ("unreadable", f3, None, True, False),
            ("operational", operational("verified"), None, False, True),
            ("legacy task", operational("verified"),
             task(good, "pending", "legacy"), False, True),
            ("operational pending", operational("pending"), None, False,
             False),
            ("steps", configuration("valid", 2, done, done), None, False,
             True),
            ("check invalid", configuration("invalid", 2, done), None, False,
             False),
            ("no steps", configuration("valid", 2), None, False, False),
            ("not configuration", configuration("valid", 1, done), None,
             False, False),
            ("step not applied", configuration(
                "valid", 2, done, (StepExecutionStatus.FAILED, "passed")),
             None, False, False),
            ("step not verified", configuration(
                "valid", 2, done,
                (StepExecutionStatus.APPLIED_VERIFIED, "failed")),
             None, False, False),
        ):
            with self.subTest(name):
                self.assertIs(verified(plan, found, unreadable), expected)

    async def test_an_unreadable_task_is_not_proof(self):
        plan_id, plan_hash = await self.approved()
        await self.service.apply(plan_id, plan_hash)
        rewrite(
            self.repository, plan_id,
            lambda plan: setattr(plan.verification, "status", "not_run"),
        )
        plan = self.repository.get(plan_id)
        with patch.object(
            self.service.task_repository, "get_for_plan",
            side_effect=ExecutionTaskStorageError("synthetic"),
        ) as read:
            verified, sent = self.service._handoff_plan_evidence(
                plan, applied=True
            )
        self.assertIs(verified, False)
        # A recorded send stays a send although the task is unreadable.
        self.assertIs(sent, True)
        self.assertEqual(read.call_count, 1)

    async def test_an_unreadable_task_is_not_proof_of_no_send(self):
        plan_id, _ = await self.approved()
        rewrite(
            self.repository, plan_id,
            lambda plan: setattr(plan, "status", PlanStatus.EXPIRED),
        )
        plan = self.repository.get(plan_id)
        repository = self.service.task_repository
        for name, behaviour, expected in (
            ("unreadable",
             {"side_effect": ExecutionTaskStorageError("synthetic")}, None),
            ("no task", {"return_value": None}, False),
            ("readable task", {"wraps": repository.get_for_plan}, False),
        ):
            with self.subTest(name), patch.object(
                repository, "get_for_plan", **behaviour
            ) as read:
                _, sent = self.service._handoff_plan_evidence(
                    plan, applied=False
                )
                self.assertIs(sent, expected)
                self.assertEqual(read.call_count, 1)

    async def test_task_facts_count_only_for_an_f3_task(self):
        # A legacy task's own facts never decide "not sent".
        plan_id, plan_hash = await self.approved()
        await self.service.apply(plan_id, plan_hash)
        task = self.service.task_repository.get_for_plan(plan_id)

        def change(plan):
            plan.approval.consumed_at = self.clock().isoformat()
            plan.status = PlanStatus.EXPIRED
            plan.applied_at = None
            plan.events = [
                item for item in plan.events
                if item.event == "change_plan_created"
            ]

        rewrite(self.repository, plan_id, change)
        self.assertNotEqual(
            task.legacy_projection.get("execution_authority"),
            "f3_child_sequence",
        )
        self.assertEqual(shown_dispatch(self.service, plan_id), {None})


class ConfigurationReceiptTests(dev14.ConfigurationPlanTestCase):
    """Legacy (non-F3) configuration plans keep their evidence per step."""

    async def applied(self, fail=None):
        created = await self.create_automation_plan()
        await self.approve(created)
        if fail is not None:
            self.gateway.fail_write_target = (
                "automation", "apply_hvac_comfort",
            )
            self.gateway.fail_write_exception = fail
            with self.assertRaises(GovernanceError):
                await self.service.apply(
                    created["plan_id"], created["plan_hash"]
                )
        else:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        return created["plan_id"]

    async def test_an_applied_and_verified_plan_is_completed_work(self):
        plan_id = await self.applied()
        plan = self.repository.get(plan_id)
        self.assertEqual(plan.verification.status, "not_run")
        item = await handoff_item(self.service, plan_id)
        self.assertEqual(
            (item.section, item.status), ("completed_work", "verified")
        )

    async def test_step_proof_needs_an_applied_plan_with_no_verdict(self):
        plan_id = await self.applied()

        def verdict(plan):
            plan.verification.status = "failed"

        def state(plan):
            plan.verification.status = "not_run"
            plan.status = PlanStatus.FAILED

        for name, change in (("own verdict", verdict), ("state", state)):
            with self.subTest(name):
                rewrite(self.repository, plan_id, change)
                item = await handoff_item(self.service, plan_id)
                self.assertNotEqual(item.section, "completed_work")

    async def test_an_answered_rejection_was_sent(self):
        plan_id = await self.applied(
            ConfigurationMutationNotDispatchedError(
                details={
                    "reason": "configuration_write_rejected",
                    "provider_response_received": True,
                }
            )
        )
        receipt = self.repository.get(plan_id).operations[0].execution_receipt
        self.assertIs(receipt["write_attempted"], False)
        self.assertEqual(shown_dispatch(self.service, plan_id), {True})
        item = await handoff_item(self.service, plan_id)
        self.assertNotIn("Nothing was sent", item.summary)

    async def test_a_refusal_before_the_send_was_not_sent(self):
        plan_id = await self.applied(
            ConfigurationMutationNotDispatchedError(
                details={"reason": "target_already_exists"},
                call_not_sent=True,
            )
        )
        self.assertEqual(shown_dispatch(self.service, plan_id), {False})
        item = await handoff_item(self.service, plan_id)
        self.assertIn("Nothing was sent", item.summary)


class Beta8RecordHandoffTests(unittest.IsolatedAsyncioTestCase):
    """F3 records written before HAMCP-214 keep verification on the task."""

    open = df181.Beta8HistoricalRecordTests.open

    async def test_verified_records_read_as_completed_work(self):
        for shape in (
            "a_helper_already_present", "sent_verified_configuration",
            "c_response_lost_verified",
        ):
            with self.subTest(shape):
                service, _, stored, unchanged = await self.open(shape)
                plan_id = stored["plan_id"]
                self.assertEqual(
                    service.repository.get(plan_id).verification.status,
                    "not_run",
                )
                item = await handoff_item(service, plan_id)
                self.assertEqual(
                    (item.section, item.status),
                    ("completed_work", "verified"),
                )
                unchanged()


class F3BackupHandoffTests(unittest.TestCase):
    """An F3 operational plan verifies on its task, not on the plan."""

    def test_a_verified_backup_is_completed_work(self):
        with lifted_time_budgets():
            template = load_fixture.house_template(h752.EMPTY)
            self.addCleanup(template.cleanup)
            asyncio.run(self.verified_backup(template))

    async def verified_backup(self, template):
        scratch = tempfile.TemporaryDirectory(prefix="hamcp745-")
        self.addCleanup(scratch.cleanup)
        house = await template.open_copy(Path(scratch.name) / "house")
        try:
            await self.back_up(house)
        finally:
            # In the coroutine: the house's request context belongs to it.
            house.close()

    async def back_up(self, house):
        gateway = h752.TimedBackup(house.clock, 0)
        house.service.operational_gateway = gateway
        house.runtime = F3RuntimeIntegration(
            service=house.service,
            storage_root=str(house.root / "plans"),
            configuration_gateway=house.gateway,
            backup_gateway=gateway,
            lifecycle_gateway=None,
            provider_identity_reader=load_fixture._provider_identity,
            retention_days=90,
            core_runtime=house.core,
        )
        house.service.f3_runtime = house.runtime
        await house.recovery_pass("startup")
        created = await house.service.create_backup_plan(
            backup_name="Synthetic backup"
        )
        created = created.get("plan", created)
        await house.approve(created)
        await house.apply(created)
        house.clock[0] += h752.SWEEP
        await house.recovery_pass("periodic")
        plan = house.service.repository.get(created["plan_id"])
        self.assertEqual(plan.status, PlanStatus.APPLIED)
        self.assertEqual(plan.verification.status, "not_run")
        item = await handoff_item(house.service, created["plan_id"])
        await house.service.aclose_projection_rebuild()
        self.assertEqual(
            (item.section, item.status), ("completed_work", "verified")
        )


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

    @staticmethod
    def row(capability, prefix, *, completeness="partial", count=8, **over):
        return IncidentSourceCoverage(
            "logbook", "direct_ha_api", capability, completeness, True, False,
            warnings=[f"{prefix}_warning_{n}" for n in range(count)],
            coverage_limitations=[f"{prefix}_limit_{n}" for n in range(count)],
            **over,
        )

    def test_merged_rows_keep_every_cut(self):
        def omitted(left, right):
            row = _merge_coverage_rows(left, right).public()
            return (
                row["warnings_omitted"], row["coverage_limitations_omitted"],
            )

        cut = {
            "warnings_omitted_upstream": 4,
            "coverage_limitations_omitted_upstream": 3,
        }
        smaller = {
            "warnings_omitted_upstream": 2,
            "coverage_limitations_omitted_upstream": 1,
        }
        # Two sources: earlier cuts add, plus the six the merge cuts.
        self.assertEqual(
            omitted(
                self.row("first", "a", **cut),
                self.row("second", "b", **smaller),
            ),
            (12, 10),
        )
        # One operation reported twice: the larger earlier cut.
        self.assertEqual(
            omitted(
                self.row("same", "a", **cut),
                self.row("same", "b", **smaller),
            ),
            (10, 9),
        )
        # A usable row kept over its failed repeat keeps its own cuts.
        self.assertEqual(
            omitted(
                self.row("same", "a", count=12, **cut),
                self.row("same", "b", completeness="failed", count=0),
            ),
            (6, 5),
        )

    def test_a_negative_upstream_count_reads_as_zero(self):
        row = self.row(
            "first", "a", count=1, warnings_omitted_upstream=-3,
            coverage_limitations_omitted_upstream=-3,
        ).public()
        self.assertEqual(
            (row["warnings_omitted"], row["coverage_limitations_omitted"]),
            (0, 0),
        )


if __name__ == "__main__":
    unittest.main()
