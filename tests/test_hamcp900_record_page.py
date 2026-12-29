"""HAMCP-900: the page of one stored record never says that a record does not
exist when the server could not look."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import ErrorCode, GovernanceError  # noqa: E402
from tests.test_hamcp253_record_acknowledgement_web import (  # noqa: E402
    Hamcp253IngressCase,
    ingress_client,
)


ABSENT = "No governance record of this kind has this identifier."
MARKER = "synthetic-private-detail"


class RecordPageTests(Hamcp253IngressCase):
    async def test_an_absent_record_is_still_not_found(self):
        app = self.mount_with_runtime()
        async with ingress_client(app) as client:
            for kind in ("change_plan", "execution_task"):
                with self.subTest(kind=kind):
                    response = await client.get(self.review_path("0" * 32, kind))
                    self.assertEqual(404, response.status_code)
                    self.assertIn(ABSENT, response.text)

    async def test_a_lookup_that_failed_does_not_say_absent(self):
        (plan_id,) = await self.projection_failed_plans()
        app = self.mount_with_runtime()
        failures = (
            OSError(MARKER),
            RuntimeError(MARKER),
            GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR, MARKER),
            GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR, MARKER),
            GovernanceError(ErrorCode.INVALID_REQUEST, MARKER),
        )
        async with ingress_client(app) as client:
            for failure in failures:
                with self.subTest(failure=repr(failure)), patch.object(
                    self.service, "inspect_governance_record", side_effect=failure
                ):
                    response = await client.get(self.review_path(plan_id))
                    self.assertEqual(503, response.status_code)
                    self.assertIn("<h1>Record could not be read</h1>", response.text)
                    self.assertIn("not known whether it exists", response.text)
                    self.assertNotIn(ABSENT, response.text)
                    self.assertNotIn(MARKER, response.text)
                    self.assertNotIn("<form", response.text)
            # The same record can be shown again once the read works.
            self.assertEqual(
                200, (await client.get(self.review_path(plan_id))).status_code)
        self.assertEqual([], self.ledger_events())


if __name__ == "__main__":
    unittest.main()
