"""HAMCP-860: the delegated read retired in 2.21 (A1), and a module-level lift.

Kept apart from the test modules so that modules lifting the retirement from
setUpModule import nothing that changes sys.path (the retired_2_17 pattern).
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from ha_mcp_engineering.ha_core_readmission import routes
from ha_mcp_engineering.providers import upstream_read_gateway as gateway_module


# A1: native ha_get_app reads Supervisor's add-on list directly.
RETIRED_2_21 = frozenset({"ha_get_app"})
# The retired read's former Core row (routes.py before HAMCP-860), as a
# fixture for a test class that drives the lifted route through Core gating.
FORMER_CORE_REQUIREMENTS = {"ha_get_app": ("core.basic_websocket_read",)}


def lift_2_21_retirements_for_module(names=RETIRED_2_21):
    """Publish the 2.21 retired read again, for the calling module only.

    Call it from setUpModule. The gateway's platform-apps projection, key-set
    and guard code stays in source (the legacy restart path still reads
    through its upstream contract, e8), so the modules that pin that code lift
    the retirement before any gateway initializes.
    test_hamcp860_native_app_inventory pins the real retirement.
    """
    names = frozenset(names)
    assert names <= RETIRED_2_21, names - RETIRED_2_21
    patcher = patch.object(
        gateway_module,
        "RETIRED_DELEGATED_READS",
        gateway_module.RETIRED_DELEGATED_READS - names,
    )
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


# HAMCP-897 (H1): the last delegated reads. The gateway class itself stays in
# source until HAMCP-652 removes it, and with it every module that lifts these.
RETIRED_2_21_LAST = frozenset({
    "ha_get_blueprint", "ha_get_system_health", "ha_manage_blueprints", "ha_search"})
FORMER_INTERNAL_ONLY = frozenset({"ha_search"})
FORMER_LAST_CORE_REQUIREMENTS = {
    "ha_get_blueprint": ("core.basic_websocket_read",),
    "ha_manage_blueprints": ("core.basic_websocket_read",),
    "ha_get_system_health": ("core.basic_websocket_read", "core.basic_rest_read"),
    "ha_search": ("core.delegated_device_effective_area",),
}


# The two sets as the gateway class had them before HAMCP-897, for a module that
# lifts the last retirements and compares against them (import these under the
# routes module's names; a plain import from routes binds the retired values).
RETIRED_BEFORE_LAST = routes.RETIRED_DELEGATED_READS - RETIRED_2_21_LAST


def lift_last_retirements_for_module():
    """Give the gateway class its last four reads back, for the calling module only.

    Call it from setUpModule, in a module that tests the gateway class itself.
    No started add-on does this: test_hamcp897_no_ha_mcp_call pins that a
    start, health and every tool make no ha-mcp call.
    """
    for patcher in (
        patch.object(gateway_module, "RETIRED_DELEGATED_READS",
                     gateway_module.RETIRED_DELEGATED_READS - RETIRED_2_21_LAST),
        patch.object(gateway_module, "INTERNAL_ONLY_DELEGATED_READS", FORMER_INTERNAL_ONLY),
        patch.dict(routes.DELEGATED_CORE_REQUIREMENTS, FORMER_LAST_CORE_REQUIREMENTS),
    ):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)
