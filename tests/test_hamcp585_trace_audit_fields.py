"""HAMCP-585: every allowlisted trace snapshot argument is in the tool_call audit. Offline.

``_trace_snapshot_audit_parameters`` records each argument the routing
allowlist (``_TRACE_SNAPSHOT_FIELDS``) admits, as its validated value or as
``<field>_present``. ``set_automation_trace_watch`` admitted
``drop_snapshots`` (HAMCP-389) but never recorded it, so a remove that
dropped snapshots was audited like one that kept them. The class: every
admitted field of every trace snapshot tool. Synthetic arguments only.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.routing import (  # noqa: E402
    _TRACE_SNAPSHOT_FIELDS, _trace_snapshot_audit_parameters,
)

WATCH = "set_automation_trace_watch"


class AuditFieldClassTests(unittest.TestCase):
    def test_every_admitted_field_of_every_tool_is_recorded(self):
        for tool_name, fields in _TRACE_SNAPSHOT_FIELDS.items():
            for arguments in ({}, {field: True for field in fields}):
                audit = _trace_snapshot_audit_parameters(tool_name, arguments)
                for field in sorted(fields):
                    with self.subTest(tool=tool_name, field=field, given=bool(arguments)):
                        self.assertTrue(field in audit or f"{field}_present" in audit)

    def test_drop_snapshots_is_kept_only_as_a_bool(self):
        cases = {"true": (True, True), "false": (False, False), "string": ("true", None), "int": (1, None),
                 "none": (None, None), "list": ([True], None)}
        for label, (value, expected) in cases.items():
            with self.subTest(label):
                audit = _trace_snapshot_audit_parameters(
                    WATCH, {"action": "remove", "automation_id": "synthetic_585", "drop_snapshots": value})
                self.assertIs(audit["drop_snapshots"], expected)
                self.assertIn("drop_snapshots", audit["argument_fields"])
                self.assertIs(audit["unknown_fields_present"], False)

    def test_an_absent_flag_is_recorded_as_its_default(self):
        # Like displace: the tool's default, false.
        audit = _trace_snapshot_audit_parameters(WATCH, {"action": "remove", "automation_id": "synthetic_585"})
        self.assertIs(audit["drop_snapshots"], False)
        self.assertNotIn("drop_snapshots", audit["argument_fields"])


if __name__ == "__main__":
    unittest.main()
