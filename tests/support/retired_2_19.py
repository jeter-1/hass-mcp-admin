"""HAMCP-809: the delegated read retired in 2.19 (A2), and a module-level lift.

Kept apart from the test modules so that modules lifting the retirement from
setUpModule import nothing that changes sys.path (the retired_2_17 pattern).
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from ha_mcp_engineering.providers import upstream_read_gateway as gateway_module


# A2 (J-A2, D98b): native ha_get_app reads Supervisor's add-on list directly.
RETIRED_2_19 = frozenset({"ha_get_app"})
# The retired read's former Core row (routes.py before HAMCP-809), as a
# fixture for a test class that drives the lifted route through Core gating.
FORMER_CORE_REQUIREMENTS = {"ha_get_app": ("core.basic_websocket_read",)}


def lift_2_19_retirements_for_module(names=RETIRED_2_19):
    """Publish the 2.19 retired read again, for the calling module only.

    Call it from setUpModule. The gateway's platform-apps projection, key-set
    and guard code stays in source (the legacy restart path still reads
    through its upstream contract, e8), so the modules that pin that code lift
    the retirement before any gateway initializes.
    test_hamcp809_get_app_native pins the real retirement.
    """
    names = frozenset(names)
    assert names <= RETIRED_2_19, names - RETIRED_2_19
    patcher = patch.object(
        gateway_module,
        "RETIRED_DELEGATED_READS",
        gateway_module.RETIRED_DELEGATED_READS - names,
    )
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
