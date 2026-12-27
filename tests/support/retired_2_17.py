"""HAMCP-730: the delegated reads retired in 2.17 (D10)."""

from __future__ import annotations

# D10 (Josh, Q6 a): each delegated read whose gap row has merged, retired in 2.17.
RETIRED_2_17 = frozenset({
    "ha_config_get_automation",  # HAMCP-680
    "ha_config_get_calendar_events",  # HAMCP-678
    "ha_config_get_scene",  # HAMCP-681
    "ha_config_list_helpers",  # HAMCP-676
    "ha_get_device",  # HAMCP-677
    "ha_get_entity_exposure",  # HAMCP-683
    "ha_get_todo",  # HAMCP-679
    "ha_config_get_script",  # HAMCP-687
    "ha_get_state",  # D81
    "ha_list_services",  # D81
    "ha_config_list_dashboard_resources",  # HAMCP-682 closed; Q5
    "ha_eval_template",  # eval gate met (CI Core 2026.12.2)
    "ha_get_overview",  # HAMCP-684 (#720)
    "ha_get_integration",  # HAMCP-685 and HAMCP-669 (#718)
})
