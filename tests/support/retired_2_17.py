"""HAMCP-730: the delegated reads retired in 2.17 (D10), and a module-level lift.

Kept apart from test_hamcp730_retired_delegated_reads so that modules lifting
the retirement from setUpModule import nothing that changes sys.path.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from ha_mcp_engineering.providers import upstream_read_gateway as gateway_module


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


def lift_2_17_retirements_for_module(names=RETIRED_2_17):
    """Publish the 2.17 retired reads (or the named ones) again, for the calling test module only.

    Call it from setUpModule. The gateway's projection, key-set and guard code
    for these reads stays in source until a later cleanup (listed as dead
    special cases in the B12 PR body); the modules that pin that code lift the
    retirement the way lift_retirement in test_hamcp592_parity_matrix does,
    before any gateway initializes. test_hamcp730_retired_delegated_reads pins
    the real retirement.
    """
    names = frozenset(names)
    assert names <= RETIRED_2_17, names - RETIRED_2_17
    patcher = patch.object(
        gateway_module,
        "RETIRED_DELEGATED_READS",
        gateway_module.RETIRED_DELEGATED_READS - names,
    )
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
