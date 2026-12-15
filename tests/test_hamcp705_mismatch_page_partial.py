"""HAMCP-705 (3): a list page over policy-snapshot mismatches says partial.

The beta.20 read sweep met a ``list_change_plans`` page whose store held 27
plans that fail projection with ``policy_snapshot_mismatch``. The ruled
disclosure is in the result data: ``partial`` is true and
``projection_failure_count`` gives the failure count, on every page of the
walk, and the first page lists the failures up to their cap.

Fixtures: the exact-writer beta.33 fixture of
``tests/test_beta34_historical_policy_projection.py`` (its provenance is
pinned there), rewritten here into synthetic nonterminal plans with fresh
identifiers whose snapshot hashes are rebound, as that file's
``test_nonterminal_old_snapshot_remains_a_policy_mismatch`` makes one.
Offline; no Home Assistant entry point is reached.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.models import (  # noqa: E402
    ApprovalState,
    PlanStatus,
)
from ha_mcp_engineering.governance.service import (  # noqa: E402
    MAX_PLAN_PROJECTION_FAILURES,
    ChangeGovernanceService,
)
from ha_mcp_engineering.governance.storage import ChangePlanRepository  # noqa: E402
from tests import test_beta34_historical_policy_projection as historical_tests  # noqa: E402

FIXTURE_PATHS = historical_tests.FIXTURE_PATHS

# The beta.20 sweep's count, above the listed-failure cap.
MISMATCHES = 27


def mismatched_plan(index: int) -> dict:
    value = json.loads(FIXTURE_PATHS[1].read_text(encoding="utf-8"))
    value["plan_id"] = f"b705{index:028d}"
    value["target"]["target_id"] = value["plan_id"]
    value["status"] = PlanStatus.AWAITING_APPROVAL.value
    value["approval"]["state"] = ApprovalState.REQUIRED.value
    value["approval"]["bundle_state"] = "pending_plan_approval"
    value["approval"]["elevated_risk_acknowledgement"]["state"] = (
        ApprovalState.REQUIRED.value
    )
    value["events"] = [
        event for event in value["events"]
        if event["event"] != "change_plan_superseded"
    ]
    # Self-consistent hashes over an obsolete policy: a mismatch, not tamper.
    historical_tests.HistoricalPolicyProjectionTests._rebind_snapshot_hashes(value)
    return value


class MismatchPagePartialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "plans"
        self.root.mkdir(parents=True)
        # The two exact-writer terminal plans project cleanly beside them.
        for fixture in FIXTURE_PATHS:
            raw = fixture.read_bytes()
            (self.root / f"{json.loads(raw)['plan_id']}.json").write_bytes(raw)
        self.mismatched = []
        for index in range(MISMATCHES):
            value = mismatched_plan(index)
            (self.root / f"{value['plan_id']}.json").write_text(
                json.dumps(copy.deepcopy(value), sort_keys=True,
                           separators=(",", ":")),
                encoding="utf-8",
            )
            self.mismatched.append(value["plan_id"])
        self.gateway = historical_tests._NoWriteGateway()
        self.service = ChangeGovernanceService(
            ChangePlanRepository(self.root), self.gateway,
            now=lambda: datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc),
        )

    def stored(self) -> dict:
        return {path.name: path.read_bytes() for path in self.root.glob("*.json")}

    def test_every_page_over_mismatches_says_partial_with_the_count(self):
        with self.assertRaises(GovernanceError) as raised:
            self.service.get_plan(self.mismatched[0])
        self.assertEqual(raised.exception.code, ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        before = self.stored()
        first = self.service.list_plans(limit=1)
        self.assertIs(first["partial"], True)
        self.assertEqual(first["projection_failure_count"], MISMATCHES)
        self.assertIs(first["projection_failures_listed_on_this_page"], True)
        self.assertIs(first["projection_failures_truncated"], True)
        listed = first["projection_failures"]
        self.assertEqual(len(listed), MAX_PLAN_PROJECTION_FAILURES)
        self.assertEqual(
            {row["error_code"] for row in listed},
            {ErrorCode.POLICY_SNAPSHOT_MISMATCH.value},
        )
        self.assertEqual(first["count"], 1)
        self.assertTrue(first.get("next_cursor"))
        # The next page still says partial and gives the whole count.
        second = self.service.list_plans(limit=1, cursor=first["next_cursor"])
        self.assertIs(second["partial"], True)
        self.assertEqual(second["projection_failure_count"], MISMATCHES)
        self.assertIs(second["projection_failures_listed_on_this_page"], False)
        self.assertEqual(second["projection_failures"], [])
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.gateway.writes, 0)

    def test_a_store_without_mismatches_is_not_partial(self):
        # The control's negative: the same two clean plans alone.
        for plan_id in self.mismatched:
            (self.root / f"{plan_id}.json").unlink()
        page = self.service.list_plans(limit=100)
        self.assertIs(page["partial"], False)
        self.assertEqual(page["projection_failure_count"], 0)
        self.assertEqual(page["projection_failures"], [])


if __name__ == "__main__":
    unittest.main()
