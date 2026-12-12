"""HAMCP-706: which read replies keep a challenge id, and which never carry CSRF.

docs/EXTERNAL_APPROVAL.md flags that challenge ids stay in clear in read
replies, including after consume, and that a read never returns
``csrf_digest``, ``csrf_issued_at`` or ``approver_principal``. This pins those
statements on the projections the paragraph names:

- ``get_plan_observability`` (``get_change_plan``) and ``get_plan``:
  ``approval.challenge_id`` and
  ``approval.elevated_risk_acknowledgement.challenge_id``;
- the governance execution task (``get_execution_task``,
  ``list_execution_tasks``): ``approval_reference.challenge_id``;
- ``list_plans`` (``list_change_plans``): ``approval_challenge_created`` only;
- the budget-compacted plan core: no ``approval`` object.

The persisted record is checked first, so each absence is proved against a
record that really holds the field. Synthetic fixtures only; no Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance.models import ApprovalState  # noqa: E402
from ha_mcp_engineering.governance.service import (  # noqa: E402
    ChangeGovernanceService,
)
from tests.test_f2_policy_approval import ADMIN_A, F2ApprovalTestCase  # noqa: E402

PRIVATE = ("csrf_digest", "csrf_issued_at", "approver_principal")


class ChallengeIdKeptCsrfAndPrincipalNeverRead(F2ApprovalTestCase):
    def _plan_reads(self, plan_id):
        return (
            self.service.get_plan(plan_id)["approval"],
            self.service.get_plan_observability(plan_id)["approval"],
        )

    def _assert_private_absent(self, approval):
        for key in PRIVATE:
            self.assertNotIn(key, approval)
        acknowledgement = approval.get("elevated_risk_acknowledgement")
        if acknowledgement is not None:
            for key in PRIVATE:
                self.assertNotIn(key, acknowledgement)

    async def test_pending_plan_read_keeps_the_id_and_omits_the_csrf_digest(self):
        created = await self.create_standard()
        pending = self.service.approve(created["plan_id"], created["plan_hash"])
        await self.service.issue_external_csrf(created["plan_id"], pending["challenge_id"])
        record = self.repository.get(created["plan_id"]).approval
        self.assertTrue(record.csrf_digest)
        self.assertTrue(record.csrf_issued_at)
        for approval in self._plan_reads(created["plan_id"]):
            self.assertEqual(approval["challenge_id"], pending["challenge_id"])
            self._assert_private_absent(approval)

    async def test_pending_acknowledgement_read_omits_its_csrf_digest(self):
        created = await self.create_elevated()
        pending = self.service.approve(created["plan_id"], created["plan_hash"])
        step = await self.decide(created, pending)
        self.assertEqual(step["status"], "approval_pending")
        await self.service.issue_external_csrf(created["plan_id"], step["challenge_id"])
        stored = self.repository.get(created["plan_id"]).approval
        self.assertTrue(stored.elevated_risk_acknowledgement.csrf_digest)
        self.assertTrue(stored.elevated_risk_acknowledgement.csrf_issued_at)
        for approval in self._plan_reads(created["plan_id"]):
            self.assertEqual(
                approval["elevated_risk_acknowledgement"]["challenge_id"],
                step["challenge_id"],
            )
            self._assert_private_absent(approval)

    async def test_consumed_plan_and_task_reads_keep_the_ids_and_omit_the_principal(self):
        created = await self.create_elevated()
        await self.fully_approve(created)
        await self.service.apply(created["plan_id"], created["plan_hash"])
        record = self.repository.get(created["plan_id"]).approval
        acknowledgement = record.elevated_risk_acknowledgement
        self.assertEqual(record.state, ApprovalState.CONSUMED)
        self.assertEqual(record.approver_principal, ADMIN_A)
        self.assertEqual(acknowledgement.approver_principal, ADMIN_A)
        self.assertTrue(record.challenge_id)
        self.assertTrue(acknowledgement.challenge_id)

        for approval in self._plan_reads(created["plan_id"]):
            self.assertEqual(approval["challenge_id"], record.challenge_id)
            self.assertEqual(
                approval["elevated_risk_acknowledgement"]["challenge_id"],
                acknowledgement.challenge_id,
            )
            self._assert_private_absent(approval)

        task = self.service.task_repository.get_for_plan(created["plan_id"])
        listed = self.service.list_execution_tasks(plan_id=created["plan_id"])["tasks"]
        self.assertEqual([row["task_id"] for row in listed], [task.task_id])
        for reference in (
            self.service.get_execution_task(task.task_id)["approval_reference"],
            listed[0]["approval_reference"],
        ):
            self.assertEqual(reference["approval_state"], "consumed")
            self.assertEqual(reference["challenge_id"], record.challenge_id)
            self.assertEqual(
                reference["elevated_risk_acknowledgement"]["challenge_id"],
                acknowledgement.challenge_id,
            )
            self._assert_private_absent(reference)

    async def test_the_plan_list_row_carries_only_the_boolean(self):
        created = await self.create_standard()
        await self.fully_approve(created)
        rows = [
            row for row in self.service.list_plans(limit=50)["plans"]
            if row["plan_id"] == created["plan_id"]
        ]
        self.assertEqual(len(rows), 1)
        self.assertIs(rows[0]["approval_challenge_created"], True)
        self.assertNotIn("approval", rows[0])
        self.assertNotIn("challenge_id", repr(rows[0]))

    async def test_the_compacted_plan_core_has_no_approval_object(self):
        created = await self.create_standard()
        await self.fully_approve(created)
        public = self.service.get_plan(created["plan_id"])
        self.assertIn("challenge_id", public["approval"])
        core = ChangeGovernanceService._compact_plan_observability_core(public)
        self.assertNotIn("approval", core)
        self.assertNotIn("challenge_id", repr(core))


if __name__ == "__main__":
    unittest.main()
