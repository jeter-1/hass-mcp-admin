"""HAMCP-779: a failed configuration check that names a secret.

Home Assistant writes the text of a check. The verdict must not depend on what
is hidden in it, and what the server keeps and returns must not hold the
secret: after a whole run, after a partial run, and saved and loaded again.
Evidence that release beta.25 stored is in ``test_hamcp779_stored_identifiers``.
Every value here is made up.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from hamcp779_finder_corpus import KNOWN
from hamcp779_stored_support import FINDS, UNDONE, holds
from test_dev14_configuration_plans import (
    ConfigurationPlanTestCase, FakeConfigurationGateway,
)

from ha_mcp_engineering import secret_set
from ha_mcp_engineering.audit import AuditLogger
from ha_mcp_engineering.errors import ErrorCode, GovernanceError
from ha_mcp_engineering.governance.config_validation import (
    normalize_configuration_validation,
)
from ha_mcp_engineering.governance.service import ChangeGovernanceService
from ha_mcp_engineering.governance.storage import ChangePlanRepository
from ha_mcp_engineering.sanitization import MARKER_COLLISION

LEAD = "Invalid config for made up: "
CLEAN = "an ordinary word"
# What Home Assistant could answer, with the text that may hold a secret.
ANSWERS = {
    "an error list": lambda text: {"result": "invalid", "errors": [text]},
    "one error text": lambda text: {"result": "invalid", "errors": text},
    "errors beside a valid result": lambda text: {"result": "valid", "errors": text},
    "the result itself": lambda text: {"result": text, "errors": None},
    "a result without errors": lambda text: {"result": text},
    "a nested value": lambda text: {
        "result": "invalid", "errors": {"made_up": [{"message": text}]}},
    "a mapping key": lambda text: {"result": "invalid", "errors": {text: "made up"}},
    "no object": lambda text: text,
    "a list": lambda text: [text],
}


class VerdictTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(secret_set.reset)
        secret_set.configure(KNOWN)

    def test_the_verdict_does_not_depend_on_what_is_hidden(self):
        for shape, answer in ANSWERS.items():
            status, clean = normalize_configuration_validation(
                answer(LEAD + CLEAN), known_secrets=KNOWN)
            self.assertEqual(status, "failed")
            self.assertIn(CLEAN, json.dumps(clean), shape)
            for name, find in FINDS.items():
                with self.subTest(shape=shape, find=name):
                    given = answer(LEAD + find)
                    before = copy.deepcopy(given)
                    status, details = normalize_configuration_validation(
                        given, known_secrets=KNOWN)
                    self.assertEqual(given, before)
                    self.assertEqual(status, "failed")
                    for field in ("reason", "response_type", "result_present", "errors_present"):
                        self.assertEqual(details[field], clean[field], field)
                    self.assertFalse(holds(json.dumps(details), name))

    def test_a_valid_answer_stays_valid(self):
        status, details = normalize_configuration_validation(
            {"result": "valid", "errors": None}, known_secrets=KNOWN)
        self.assertEqual((status, details["result"], details["errors"]), ("valid", "valid", None))

    def test_a_secret_that_is_the_word_valid_changes_no_verdict(self):
        # The verdict is read from the answer, not from its masked copy.
        for answer, expected in (
            ({"result": "valid", "errors": None}, "valid"),
            ({"result": "invalid", "errors": None}, "failed"),
        ):
            status, details = normalize_configuration_validation(
                answer, known_secrets=(*KNOWN, "valid"))
            self.assertEqual(status, expected)
            self.assertNotIn("valid", str(details["result"]))


class ApplyTests(ConfigurationPlanTestCase):
    """A governed change whose check fails after the writes."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.addCleanup(secret_set.reset)
        secret_set.configure(KNOWN)
        self.base = self.root

    def fresh(self, name: str) -> None:
        """A house and a store of their own, as the base class makes them."""

        self.root = self.base / name
        self.root.mkdir()
        self.gateway = FakeConfigurationGateway()
        self.audit_path = self.root / "audit.jsonl"
        self.load()

    def load(self) -> None:
        self.repository = ChangePlanRepository(self.root / "plans")
        self.service = ChangeGovernanceService(
            self.repository, self.gateway,
            AuditLogger(str(self.audit_path), "dev14-test-access-secret"),
            now=lambda: datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc),
            sensitive_values=KNOWN,
        )

    async def run_plan(self, name: str, text: str, partial: str | None):
        self.fresh(name)
        created = await self.create_hvac_plan()
        await self.approve(created)
        if partial:
            setattr(self.gateway, partial, ("script", "set_hvac_comfort"))
        self.gateway.validation_result = {"result": "invalid", "errors": [LEAD + text]}
        self.gateway.calls.clear()
        with self.assertRaises(GovernanceError) as raised:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        self.assertIn(("validate_all",), self.gateway.calls)
        return created, raised.exception

    @staticmethod
    def verdict(plan, error) -> tuple:
        return (
            error.code, error.details.get("configuration_check_status"),
            plan.status, plan.execution_outcome, plan.configuration_check_status,
            [(step.operation_id, step.execution_status) for step in plan.operations],
            plan.failure_information["configuration_check"]["reason"],
            plan.rollback.available,
        )

    async def check(self, code: ErrorCode, finds, partial: str | None = None) -> None:
        created, error = await self.run_plan("control", CLEAN, partial)
        self.assertEqual(error.code, code)
        plan = self.repository.get(created["plan_id"])
        control = self.verdict(plan, error)
        # The text of a check is kept: an empty answer would pass every test.
        self.assertEqual(
            plan.failure_information["configuration_check"]["errors"], [LEAD + CLEAN])
        for name in finds:
            find = FINDS[name]
            with self.subTest(find=name):
                created, error = await self.run_plan(name, find, partial)
                plan = self.repository.get(created["plan_id"])
                self.assertEqual(self.verdict(plan, error), control)
                stored = plan.failure_information["configuration_check"]
                # The plan masks its evidence once more when it is saved, and a text
                # with a marker is then withheld whole, as the release does for the
                # secrets it knew. The error the caller gets keeps the words around.
                self.assertEqual(stored["errors"], [MARKER_COLLISION])
                [text] = error.details["configuration_check"]["errors"]
                self.assertRegex(text, "^" + re.escape(LEAD) + r"/?\[REDACTED:token\]$")
                self.assert_hidden(created, error, name)
                on_disk = self.persisted_artifact_text()
                # Loaded by a new process, and saved again as a later event does.
                self.load()
                again = self.repository.get(created["plan_id"])
                self.assertEqual(again.to_dict(), plan.to_dict())
                self.assertEqual(self.service.plan_hash(again), created["plan_hash"])
                self.repository.save(again)
                self.assertEqual(self.persisted_artifact_text(), on_disk)
                self.assert_hidden(created, error, name)

    def assert_hidden(self, created: dict, error: GovernanceError, name: str) -> None:
        reply = self.service.get_plan(created["plan_id"])
        self.assertIn(MARKER_COLLISION, json.dumps(reply))
        for where, output in (
            ("reply", json.dumps(reply)),
            ("error", json.dumps(error.details) + str(error)),
            ("disk", self.persisted_artifact_text()),
        ):
            self.assertFalse(holds(output, name), where)

    async def test_a_check_that_fails_after_every_write(self):
        await self.check(ErrorCode.CONFIGURATION_VERIFICATION_FAILED, FINDS)

    async def test_a_check_that_fails_after_a_failed_write(self):
        await self.check(ErrorCode.CONFIGURATION_PARTIAL_FAILURE, UNDONE, "fail_write_target")

    async def test_a_check_that_fails_after_a_write_that_did_not_hold(self):
        await self.check(
            ErrorCode.CONFIGURATION_PARTIAL_FAILURE, UNDONE, "mismatch_after_write_target")


if __name__ == "__main__":
    unittest.main()
