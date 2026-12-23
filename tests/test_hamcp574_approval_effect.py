"""HAMCP-574: an approval that no longer authorizes dispatch says so.

``approval_bundle_state`` keeps the stored ``fully_approved`` value; records are
never rewritten. The additive ``approval_effect`` field is computed at read
time from the approval check for the stored approval kind (apply or
rollback), and names the last refusal of an apply
that stopped before dispatch. Synthetic fixtures only.
"""

from datetime import timedelta
from pathlib import Path
import sys
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(Path(__file__).parent))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import PlanStatus  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    LEGACY_ANONYMOUS_APPROVER_PRINCIPAL,
)
from tests.test_f2_policy_approval import F2ApprovalTestCase  # noqa: E402
from tests.test_beta25_external_approval import (  # noqa: E402
    ExternalApprovalTestCase,
)


AUTHORIZED = {
    "effect": "dispatch_authorized",
    "reason": None,
    "last_apply_refusal": None,
}


class ApprovalEffectTests(F2ApprovalTestCase):
    def views(self, plan_id):
        """Every client projection that carries approval_bundle_state."""

        detail = self.service.get_plan(plan_id)
        observed = self.service.get_plan_observability(plan_id)
        # Force the compact fallback: the full result reads as too large,
        # the compact core as fitting.
        with mock.patch.object(
            self.service,
            "_plan_observability_encoded_chars",
            side_effect=[10**9, 0],
        ):
            compacted = self.service.get_plan_observability(plan_id)
        self.assertTrue(
            compacted["canonical_summary"].get("base_plan_projection_compacted")
        )
        listed = self.service.list_plans(limit=50)
        summary = next(
            item for item in listed["plans"] if item["plan_id"] == plan_id
        )
        return {
            "get_plan": detail,
            "get_change_plan": observed,
            "get_change_plan_compacted": compacted,
            "list_change_plans": summary,
        }

    def assert_effect(self, plan_id, expected, *, bundle_state):
        for name, view in self.views(plan_id).items():
            with self.subTest(view=name):
                self.assertEqual(view["approval_bundle_state"], bundle_state)
                self.assertEqual(view["approval_effect"], expected)

    def stored_bytes(self, plan_id):
        return (self.repository.root / f"{plan_id}.json").read_bytes()

    def rewrite(self, plan_id, change):
        plan = self.repository.get(plan_id)
        change(plan)
        self.repository.save(plan)

    async def approved(self):
        created = await self.create_standard()
        await self.fully_approve(created)
        return created

    async def test_normal_approved_plan_authorizes_dispatch(self):
        created = await self.approved()
        self.assert_effect(
            created["plan_id"], AUTHORIZED, bundle_state="fully_approved"
        )
        self.assertTrue(self.service.get_plan(created["plan_id"])["apply_allowed"])

    async def test_reading_the_effect_never_rewrites_the_record(self):
        created = await self.approved()
        before = self.stored_bytes(created["plan_id"])
        self.views(created["plan_id"])
        self.assertEqual(self.stored_bytes(created["plan_id"]), before)

    async def test_stored_approval_that_apply_refuses_is_not_dispatchable(self):
        # Class: every readable stored record whose bundle state is
        # fully_approved but which apply refuses. The bundle state keeps the
        # stored value; the effect names the error apply would return. Each
        # plan status other than approved is one case (older records kept
        # fully_approved on dead plans; E045).
        def status(value):
            return lambda plan: setattr(plan, "status", value)

        def reason(name):
            # HAMCP-740: a plan status that rules out dispatch is the reason.
            return (
                name.replace("status_", "plan_status_", 1)
                if name.startswith("status_")
                else "external_approval_required"
            )

        cases = {
            "legacy_anonymous_principal": lambda plan: setattr(
                plan.approval,
                "approver_principal",
                LEGACY_ANONYMOUS_APPROVER_PRINCIPAL,
            ),
            "principal_separation_not_enforced": lambda plan: setattr(
                plan.approval, "principal_separation_enforced", False
            ),
            "approval_window_past": lambda plan: setattr(
                plan.approval,
                "approval_expires_at",
                (self.clock() - timedelta(minutes=1)).isoformat(),
            ),
            **{
                f"status_{value.value}": status(value)
                for value in PlanStatus
                if value is not PlanStatus.APPROVED
            },
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                created = await self.approved()
                self.rewrite(created["plan_id"], change)
                self.assert_effect(
                    created["plan_id"],
                    {
                        "effect": "approved_not_dispatchable",
                        "reason": reason(name),
                        "last_apply_refusal": None,
                    },
                    bundle_state="fully_approved",
                )
                self.assertFalse(
                    self.service.get_plan(created["plan_id"])["apply_allowed"]
                )

    async def test_refused_before_dispatch_names_the_refusal(self):
        created = await self.approved()
        self.rewrite(
            created["plan_id"],
            lambda plan: setattr(
                plan.approval,
                "approver_principal",
                LEGACY_ANONYMOUS_APPROVER_PRINCIPAL,
            ),
        )
        with self.assertRaises(GovernanceError) as refused:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(
            refused.exception.code, ErrorCode.EXTERNAL_APPROVAL_REQUIRED
        )
        self.assertEqual(self.gateway.writes, 0)
        self.assert_effect(
            created["plan_id"],
            {
                "effect": "approved_not_dispatchable",
                "reason": "external_approval_required",
                "last_apply_refusal": "external_approval_required",
            },
            bundle_state="fully_approved",
        )

    async def test_stale_target_refusal_keeps_the_approval_and_says_so(self):
        # The approval itself still authorizes; the last apply stopped before
        # dispatch because the target changed. Both facts are shown.
        created = await self.approved()
        self.gateway.configs["fixture"]["description"] = "Changed elsewhere"
        with self.assertRaises(GovernanceError) as refused:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertEqual(refused.exception.code, ErrorCode.STALE_TARGET_STATE)
        self.assertEqual(self.gateway.writes, 0)
        self.assert_effect(
            created["plan_id"],
            dict(AUTHORIZED, last_apply_refusal="stale_target_state"),
            bundle_state="fully_approved",
        )

    async def test_refusal_before_a_later_approval_is_not_reported(self):
        created = await self.approved()
        self.rewrite(
            created["plan_id"],
            lambda plan: plan.events.insert(
                0,
                type(plan.events[0])(
                    event="change_apply_rejected",
                    timestamp=plan.events[0].timestamp,
                    request_id="synthetic-request",
                    caller_id="synthetic-caller",
                    result_status="rejected",
                    error_code="stale_target_state",
                ),
            ),
        )
        self.assert_effect(
            created["plan_id"], AUTHORIZED, bundle_state="fully_approved"
        )

    async def test_unknown_stored_refusal_code_is_reported_closed(self):
        created = await self.approved()
        self.gateway.configs["fixture"]["description"] = "Changed elsewhere"
        with self.assertRaises(GovernanceError):
            await self.service.apply(created["plan_id"], created["plan_hash"])
        self.rewrite(
            created["plan_id"],
            lambda plan: setattr(
                plan.events[-1], "error_code", "SYNTHETIC not a code"
            ),
        )
        self.assert_effect(
            created["plan_id"],
            dict(AUTHORIZED, last_apply_refusal="unrecognized"),
            bundle_state="fully_approved",
        )

    async def test_states_other_than_fully_approved_carry_no_effect(self):
        awaiting = await self.create_standard()
        self.assert_effect(
            awaiting["plan_id"], None, bundle_state="pending_plan_approval"
        )

        rejected = await self.create_standard()
        pending = self.service.approve(
            rejected["plan_id"], rejected["plan_hash"]
        )
        await self.decide(rejected, pending, decision="reject")
        self.assert_effect(rejected["plan_id"], None, bundle_state="rejected")

        prohibited = await self.create_prohibited()
        self.assert_effect(
            prohibited["plan_id"], None, bundle_state="prohibited"
        )

        applied = await self.approved()
        await self.service.apply(applied["plan_id"], applied["plan_hash"])
        self.assert_effect(applied["plan_id"], None, bundle_state="consumed")

    async def test_expired_approved_plan_carries_no_effect(self):
        expired = await self.approved()
        self.clock.advance(days=30)
        self.assert_effect(expired["plan_id"], None, bundle_state="invalidated")


class RollbackApprovalEffectTests(ExternalApprovalTestCase):
    """R1-574-01: the effect follows the stored approval kind.

    A fully approved rollback authorizes rollback, not apply: the field says
    dispatch_authorized, the apply-kind check and apply_allowed refuse, and
    apply is still refused without a write.
    """

    async def test_a_fully_approved_rollback_follows_the_rollback_check(self):
        created = await self.create()
        await self.grant(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        rollback = await self.service.rollback_change(created["plan_id"])
        rollback_created = {
            "plan_id": created["plan_id"],
            "plan_hash": rollback["plan_hash"],
        }
        await self.grant(rollback_created, kind="rollback")
        writes = self.gateway.writes

        detail = self.service.get_plan(created["plan_id"])
        self.assertEqual(
            self.repository.get(created["plan_id"]).approval.approval_kind,
            "rollback",
        )
        self.assertEqual(detail["approval_bundle_state"], "fully_approved")
        self.assertEqual(detail["approval_effect"], AUTHORIZED)
        self.assertIs(detail["apply_allowed"], False)
        self.assertEqual(
            self.service._approval_requirement_error(
                self.repository.get(created["plan_id"]), "apply"
            ),
            ErrorCode.EXTERNAL_APPROVAL_REQUIRED,
        )
        # apply refuses this plan (here at the execution-task authority
        # check, before the approval check) and writes nothing.
        with self.assertRaises(GovernanceError):
            await self.service.apply(created["plan_id"], rollback["plan_hash"])
        self.assertEqual(self.gateway.writes, writes)

        result = await self.service.rollback_change(
            created["plan_id"], rollback["plan_hash"]
        )
        self.assertEqual(result["status"], "rolled_back")
        self.assertEqual(self.gateway.writes, writes + 1)


if __name__ == "__main__":
    unittest.main()
