"""HAMCP-750 (J-C3, D60b): the three new watch arguments are in the tool_call audit. Offline.

HAMCP-585's class: every argument ``set_automation_trace_watch`` takes is
admitted by the routing allowlist (``_TRACE_SNAPSHOT_FIELDS``) and recorded by
``_trace_snapshot_audit_parameters`` as its validated value. HAMCP-750 adds
``path_filter``, ``filter_failures`` (add only) and ``older_than_hours``
(clear only). A filter path is screened like an identifier: one the shared
trace screen would change is withheld, never copied.
Synthetic arguments only.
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
from ha_mcp_engineering.tools import trace_snapshots as tool_module  # noqa: E402
from ha_mcp_engineering.trace_snapshots import contracts as c  # noqa: E402

WATCH = "set_automation_trace_watch"
NEW = ("path_filter", "filter_failures", "older_than_hours")


def audit(**arguments):
    return _trace_snapshot_audit_parameters(WATCH, {"automation_id": "synthetic_750", **arguments})


class AllowlistClassTests(unittest.TestCase):
    def test_every_public_argument_of_every_tool_is_admitted(self):
        tools = tool_module.registered_tools()
        for tool_name, fields in _TRACE_SNAPSHOT_FIELDS.items():
            with self.subTest(tool=tool_name):
                self.assertEqual(set(tools[tool_name].parameters["properties"]), set(fields))

    def test_the_new_fields_are_admitted_and_named(self):
        for field in NEW:
            with self.subTest(field=field):
                self.assertIn(field, _TRACE_SNAPSHOT_FIELDS[WATCH])
                value = {"path_filter": ["action/0"], "filter_failures": True,
                         "older_than_hours": 2}[field]
                row = audit(action="add", **{field: value})
                self.assertIn(field, row["argument_fields"])
                self.assertIs(row["unknown_fields_present"], False)


class ValueTests(unittest.TestCase):
    def test_path_filter_is_kept_only_when_valid(self):
        cases = {"one": (["action/0"], ["action/0"]),
                 "several": (["trigger", "action/1/then"], ["trigger", "action/1/then"]),
                 "absent": (None, None),
                 "string": ("action/0", None),
                 "empty": ([], None),
                 "condition": (["action/0/if/condition/0"], None),
                 "too_many": (["action/0", "action/1", "action/2", "action/3", "action/4"], None),
                 "duplicate": (["action/0", "action/0"], None),
                 "not_a_str": ([3], None),
                 "too_long": (["action/" + "a" * c.PATH_FILTER_CHARS], None)}
        for label, (value, expected) in cases.items():
            with self.subTest(label):
                given = {} if value is None else {"path_filter": value}
                self.assertEqual(audit(action="add", **given)["path_filter"], expected)

    def test_filter_failures_is_kept_only_as_a_bool(self):
        cases = {"true": (True, True), "false": (False, False), "absent": (..., False),
                 "string": ("true", None), "int": (1, None), "none": (None, None)}
        for label, (value, expected) in cases.items():
            with self.subTest(label):
                given = {} if value is ... else {"filter_failures": value}
                self.assertIs(audit(action="add", path_filter=["action/0"], **given)["filter_failures"],
                              expected)

    def test_older_than_hours_is_kept_only_in_range(self):
        cases = {"one": (1, 1), "max": (c.WATCH_MAX_HOURS, c.WATCH_MAX_HOURS), "absent": (..., None),
                 "zero": (0, None), "over": (c.WATCH_MAX_HOURS + 1, None), "float": (1.5, None),
                 "bool": (True, None), "string": ("2", None)}
        for label, (value, expected) in cases.items():
            with self.subTest(label):
                given = {} if value is ... else {"older_than_hours": value}
                self.assertEqual(audit(action="clear", **given)["older_than_hours"], expected)

    def test_a_filter_path_carrying_a_known_secret_is_withheld(self):
        secret = "synthetic_secret_750_value"
        row = _trace_snapshot_audit_parameters(
            WATCH, {"action": "add", "automation_id": "synthetic_750",
                    "path_filter": ["action/0", f"action/1/{secret}"]}, known_secrets=(secret,))
        self.assertIsNone(row["path_filter"])
        self.assertIs(row["identifiers_withheld"], True)
        self.assertNotIn(secret, repr(row))

    def test_a_clean_filter_does_not_set_withheld(self):
        self.assertIs(audit(action="add", path_filter=["action/0"])["identifiers_withheld"], False)

    def test_clear_is_a_known_action(self):
        self.assertEqual(audit(action="clear")["action"], "clear")


if __name__ == "__main__":
    unittest.main()
