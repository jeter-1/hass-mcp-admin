"""HAMCP-652: retired delegated reads (D74).

Class tests for the retirement: the exact retired set, no Core requirement row
for a retired name, the add-on tools kept, and the native twins unaffected.  HAMCP-690 (D77) retired
ha_get_operation_status with the held read canary;
tests/test_hamcp690_held_canary_retired.py covers it.

HAMCP-730 (D10, 2.17) retired 11 of the kept-until-2.17 reads, the script read
among them; test_hamcp730_retired_delegated_reads.py covers that set. This
module keeps the 2.16 set (and the HAMCP-690 name) retired.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))
sys.path.insert(0, str(ROOT / "tests"))

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    DELEGATED_CORE_REQUIREMENTS,
    RETIRED_DELEGATED_READS,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    APP_ACTION_TOOL,
    APP_READ_TOOL,
)
from ha_mcp_engineering.tools import ENGINEERING_STATIC_TOOL_NAMES  # noqa: E402
RETIRED = frozenset({
    "ha_get_hacs_info",
    "ha_config_get_category",
    "ha_config_get_label",
    "ha_config_get_yaml",
    "ha_config_list_groups",
    "ha_get_automation_traces",
    "ha_get_entity",
    "ha_get_history",
    # HAMCP-690 (D77, 2.17): leaves with the held read canary.
    "ha_get_operation_status",
    "ha_get_skill_guide",
    "ha_get_zone",
    "ha_list_floors_areas",
})
# Delegated reads whose native twin was not yet equal in 2.16: kept until 2.17.
# HAMCP-730 retires the ones whose gap row merged (RETIRED_DELEGATED_READS).
KEPT_UNTIL_2_17 = frozenset({
    "ha_get_system_health",
    "ha_config_list_helpers",
    "ha_get_device",
    "ha_config_get_calendar_events",
    "ha_get_todo",
    "ha_config_get_automation",
    "ha_config_get_scene",
    "ha_config_list_dashboard_resources",
    "ha_get_entity_exposure",
    "ha_get_overview",
    "ha_get_integration",
    "ha_get_blueprint",
    "ha_config_get_script",
})


class RetiredSet(unittest.TestCase):
    def test_the_twelve_names_stay_retired(self):
        # HAMCP-730: the 2.17 retirements join them; that module pins the union.
        self.assertLessEqual(RETIRED, RETIRED_DELEGATED_READS)
        self.assertEqual(len(RETIRED), 12)

    def test_no_retired_name_has_a_core_requirement_row(self):
        self.assertEqual(RETIRED & set(DELEGATED_CORE_REQUIREMENTS), set())

    def test_the_kept_reads_are_not_retired(self):
        self.assertEqual(RETIRED & KEPT_UNTIL_2_17, set())
        self.assertEqual(len(KEPT_UNTIL_2_17), 13)

    def test_the_operation_status_and_script_reads_have_no_core_requirement_row(self):
        # HAMCP-690 (D77): ha_get_operation_status left with the canary.
        # HAMCP-730 (D10): ha_config_get_script is retired in 2.17.
        for name in ("ha_get_operation_status", "ha_config_get_script"):
            with self.subTest(tool=name):
                self.assertIn(name, RETIRED_DELEGATED_READS)
                self.assertNotIn(name, DELEGATED_CORE_REQUIREMENTS)

    def test_the_addon_tools_are_not_retired(self):
        self.assertEqual({APP_ACTION_TOOL, APP_READ_TOOL}, {"ha_manage_app", "ha_get_app"})
        self.assertEqual({APP_ACTION_TOOL, APP_READ_TOOL} & RETIRED, set())


class NativeTwinsAreUnaffected(unittest.TestCase):
    def test_native_yaml_and_skill_guide_stay_registered(self):
        for name in ("ha_config_get_yaml", "ha_get_skill_guide"):
            with self.subTest(tool=name):
                self.assertIn(name, ENGINEERING_STATIC_TOOL_NAMES)
                self.assertIn(name, RETIRED)  # the delegated route, not the native tool


if __name__ == "__main__":
    unittest.main()
