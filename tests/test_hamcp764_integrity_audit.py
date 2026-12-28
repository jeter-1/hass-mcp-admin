"""HAMCP-764: the configuration_integrity_analysis audit row records the
HAMCP-748 inputs ``counts_only``, ``group_by`` and ``severities``. Offline.

Before HAMCP-764 the row kept six inputs and ``cursor_present``; a
``counts_only`` or ``severities`` read was audited as if it were a plain
findings page. Each new key is present only when the caller passed it, and only
in a validated form (C4-2 CAUTIOUS): ``counts_only`` as a bool, ``group_by``
when it is a supported value (or ``""``), ``severities`` filtered to the
supported severities, without duplicates, in their declared order. Anything
else is recorded as ``"unsupported"`` and never copied. The raw cursor never
reaches the row. Synthetic arguments only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import (  # noqa: E402
    HomeAssistantUnavailableError,
    InvalidRequestError,
)
from ha_mcp_engineering.integrity import CONFIGURATION_INTEGRITY_ANALYSIS  # noqa: E402
from ha_mcp_engineering.integrity.models import SEVERITIES  # noqa: E402
from ha_mcp_engineering.integrity.service import GROUP_BY_VALUES  # noqa: E402
from ha_mcp_engineering.routing import _integrity_audit_parameters  # noqa: E402

# A module import, so its test classes are not collected again here.
from tests import test_beta_v2 as beta  # noqa: E402

RAW_CURSOR = "synthetic-764-raw-cursor-value"
BASE = {
    "source_types": ["automation"],
    "finding_types": ["missing_entity_reference"],
    "include_orphan_candidates": False,
    "detail_level": "standard",
    "limit": 20,
}
NEW_KEYS = ("counts_only", "group_by", "severities")


class AuditParameterTests(unittest.TestCase):
    def test_the_pre_764_row_is_unchanged_when_no_new_key_is_passed(self):
        audit = _integrity_audit_parameters({**BASE, "refresh_index": True})
        self.assertEqual(
            {**BASE, "refresh_index": True, "cursor_present": False}, audit
        )
        for key in NEW_KEYS:
            self.assertNotIn(key, audit)

    def test_each_new_key_is_present_only_when_passed(self):
        given = {"counts_only": True, "group_by": "target_entity", "severities": ["high"]}
        for key, value in given.items():
            with self.subTest(key=key):
                audit = _integrity_audit_parameters({**BASE, key: value})
                self.assertEqual(value, audit[key])
                for other in NEW_KEYS:
                    if other != key:
                        self.assertNotIn(other, audit)

    def test_counts_only_is_recorded_as_a_bool(self):
        for value in (True, False):
            with self.subTest(value=value):
                audit = _integrity_audit_parameters({"counts_only": value})
                self.assertIs(value, audit["counts_only"])
        for value in (1, 0, "true", None, [True], {"x": 1}):
            with self.subTest(value=value):
                audit = _integrity_audit_parameters({"counts_only": value})
                self.assertEqual("unsupported", audit["counts_only"])

    def test_group_by_is_recorded_only_as_a_supported_value(self):
        for value in (*GROUP_BY_VALUES, ""):
            with self.subTest(value=value):
                self.assertEqual(value, _integrity_audit_parameters({"group_by": value})["group_by"])
        for value in ("light.kitchen", "target_entity ", "x" * 300, None, 1, ["target_entity"]):
            with self.subTest(value=value):
                audit = _integrity_audit_parameters({"group_by": value})
                self.assertEqual("unsupported", audit["group_by"])
                if isinstance(value, str) and value:
                    self.assertNotIn(value, json.dumps(audit))

    def test_severities_are_filtered_deduplicated_and_in_declared_order(self):
        cases = [
            (["info", "high"], ["high", "info"]),
            (("low", "low", "medium"), ["medium", "low"]),
            (["high", "sensor.secret_name", 3, None, ["high"]], ["high"]),
            (["sensor.secret_name"], []),
            ([], []),
            (list(reversed(SEVERITIES)), list(SEVERITIES)),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                audit = _integrity_audit_parameters({"severities": value})
                self.assertEqual(expected, audit["severities"])
                self.assertNotIn("secret_name", json.dumps(audit))

    def test_severities_that_are_not_an_array_are_unsupported(self):
        for value in ("high", None, 1, {"high": True}):
            with self.subTest(value=value):
                audit = _integrity_audit_parameters({"severities": value})
                self.assertEqual("unsupported", audit["severities"])

    def test_the_raw_cursor_never_reaches_the_row(self):
        audit = _integrity_audit_parameters(
            {**BASE, "cursor": RAW_CURSOR, "counts_only": True,
             "group_by": "source_object", "severities": ["high"]}
        )
        self.assertTrue(audit["cursor_present"])
        self.assertNotIn("cursor", audit)
        self.assertNotIn(RAW_CURSOR, json.dumps(audit))

    def test_an_unknown_key_is_never_copied(self):
        audit = _integrity_audit_parameters({**BASE, "evidence": "synthetic-764-evidence"})
        self.assertNotIn("evidence", audit)


class RealToolAuditTests(unittest.TestCase):
    """The audit row a real MCP call writes, through the beta application."""

    setUpClass = classmethod(beta.BetaApplicationTests.setUpClass.__func__)
    tearDownClass = classmethod(beta.BetaApplicationTests.tearDownClass.__func__)
    rpc = beta.BetaApplicationTests.rpc
    audit_record = beta.BetaApplicationTests.audit_record

    def call(self, arguments, request_id, *, service=None, success=True):
        previous = CONFIGURATION_INTEGRITY_ANALYSIS.service
        CONFIGURATION_INTEGRITY_ANALYSIS.service = service or beta.FakeIntegrityService()
        try:
            response, call = self.rpc(
                "tools/call",
                {"name": "configuration_integrity_analysis", "arguments": arguments},
                request_id=request_id,
            )
        finally:
            CONFIGURATION_INTEGRITY_ANALYSIS.service = previous
        self.assertEqual(200, response.status_code)
        payload = json.loads(call["result"]["content"][0]["text"])
        self.assertIs(success, payload["success"])
        return self.audit_record(request_id)

    def test_a_counts_only_read_is_audited_as_one(self):
        audit = self.call(
            {**BASE, "counts_only": True, "group_by": "target_entity",
             "severities": ["info", "high", "high"]},
            "hamcp764-counts-only",
        )
        parameters = audit["parameters"]
        self.assertIs(True, parameters["counts_only"])
        self.assertEqual("target_entity", parameters["group_by"])
        self.assertEqual(["high", "info"], parameters["severities"])
        self.assertFalse(parameters["cursor_present"])

    def test_a_findings_page_has_no_new_key_and_no_raw_cursor(self):
        audit = self.call({**BASE, "cursor": RAW_CURSOR}, "hamcp764-findings-page")
        parameters = audit["parameters"]
        for key in NEW_KEYS:
            self.assertNotIn(key, parameters)
        self.assertTrue(parameters["cursor_present"])
        self.assertNotIn(RAW_CURSOR, json.dumps(audit))

    def test_a_failed_read_is_audited_with_the_new_keys(self):
        audit = self.call(
            {**BASE, "counts_only": True, "group_by": "source_object",
             "severities": ["medium", "high"], "cursor": RAW_CURSOR},
            "hamcp764-failed",
            service=FailingIntegrityService(HomeAssistantUnavailableError()),
            success=False,
        )
        self.assertEqual("failure", audit["result_status"])
        self.assertEqual("home_assistant_unavailable", audit["error_code"])
        parameters = audit["parameters"]
        self.assertIs(True, parameters["counts_only"])
        self.assertEqual("source_object", parameters["group_by"])
        self.assertEqual(["high", "medium"], parameters["severities"])
        self.assertTrue(parameters["cursor_present"])
        self.assertNotIn(RAW_CURSOR, json.dumps(audit))

    def test_an_invalid_request_keeps_the_value_free_row(self):
        # An invalid request is audited by field name only, as before
        # HAMCP-764; the new keys appear there as names, never as values.
        audit = self.call(
            {**BASE, "counts_only": True, "group_by": "target_entity",
             "severities": ["low"], "cursor": RAW_CURSOR},
            "hamcp764-invalid",
            service=FailingIntegrityService(InvalidRequestError(
                details={"field": "cursor", "reason": "invalid_cursor"})),
            success=False,
        )
        self.assertEqual("invalid_request", audit["error_code"])
        parameters = audit["parameters"]
        self.assertEqual({"validation", "argument_fields"}, set(parameters))
        self.assertEqual("rejected", parameters["validation"])
        for key in NEW_KEYS:
            self.assertIn(key, parameters["argument_fields"])
        self.assertNotIn("target_entity", json.dumps(parameters))
        self.assertNotIn(RAW_CURSOR, json.dumps(audit))


class FailingIntegrityService:
    """Raises the given error from ``analyze``, as the real service can."""

    def __init__(self, error):
        self.error = error

    async def analyze(self, **kwargs):
        raise self.error


def tearDownModule():
    # HAMCP-726: create_application installs the process-wide known-secret set;
    # reset it so it does not reach another module in the same test process.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
