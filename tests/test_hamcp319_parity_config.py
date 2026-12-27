"""HAMCP-319 section 7 ledger rows 1-11: the config reads of ha-mcp 9.2.0.

The class S fixtures were transcribed from the pinned 9.2.0 source
(tests/fixtures/ha_mcp_9_2_0/config/provenance.json). The parity matrices of
HAMCP-541 and HAMCP-592 compare the native reads with them.

2.21.0 deleted the gateway that carried these reads (HAMCP-652). What stays
here is the pin on the reviewed projection table, until the table goes too.
"""
from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from ha_mcp_engineering.providers import upstream_reads_9_1  # noqa: E402
from ha_mcp_engineering.providers import upstream_reads_9_1_config as config  # noqa: E402

FIXTURES_92 = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/config/responses.json").read_text("utf-8")
)
CANARY = "SYNTHETIC-CANARY-319-CFG"

AUTOMATION = "ha_config_get_automation"
CALENDAR = "ha_config_get_calendar_events"
CATEGORY = "ha_config_get_category"
LABEL = "ha_config_get_label"
SCENE = "ha_config_get_scene"
SCRIPT = "ha_config_get_script"
RESOURCES = "ha_config_list_dashboard_resources"
GROUPS = "ha_config_list_groups"
HELPERS = "ha_config_list_helpers"
TEMPLATE = "ha_eval_template"
TRACES = "ha_get_automation_traces"
ROW_TOOLS = (
    AUTOMATION, CALENDAR, CATEGORY, LABEL, SCENE, SCRIPT, RESOURCES, GROUPS,
    HELPERS, TEMPLATE, TRACES,
)


def ok(payload):
    return {
        "isError": False,
        "structuredContent": deepcopy(payload),
        "content": [{"type": "text", "text": json.dumps(payload)}],
    }


def error(payload):
    return {"isError": True, "content": [{"type": "text", "text": json.dumps(payload)}]}


def success(key):
    """The arguments and the upstream answer of one recorded success."""
    entry = FIXTURES_92["success"][key]
    return deepcopy(entry["arguments"]), deepcopy(entry["structuredContent"])


class ProjectionTableTests(unittest.TestCase):
    def test_91_parity_rows_1_11_projection_table_is_exact(self):
        self.assertEqual(set(config.PROJECTIONS), set(ROW_TOOLS))
        self.assertTrue(set(ROW_TOOLS) <= set(upstream_reads_9_1.INPUT_FINGERPRINTS))
        for name, (project, completeness) in config.PROJECTIONS.items():
            with self.subTest(name=name):
                for payload in (None, [], "x", {"success": False}, {}):
                    with self.assertRaises(ValueError):
                        project(payload, {})
                partial, warnings = completeness({})
                self.assertIsInstance(partial, bool)
                self.assertTrue(all(isinstance(item, str) for item in warnings))
        # Completeness never echoes upstream text.
        self.assertEqual(config.PROJECTIONS[GROUPS][1]({"groups": [{"unavailable_fields": [CANARY]}]}),
                         (True, [config.GROUP_FIELDS_UNAVAILABLE_WARNING]))
        self.assertEqual(config.PROJECTIONS[TEMPLATE][1]({"warnings": [CANARY]}),
                         (False, [config.TEMPLATE_FIELDS_UNAVAILABLE_WARNING]))


if __name__ == "__main__":
    unittest.main()
