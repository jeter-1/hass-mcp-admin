"""HAMCP-809 (D124b): the native ha_get_app route, dormant in 2.19.

2.19 serves ha_get_app as the beta.23 delegated read, so the native tool in
tools/addons.py is built but not registered, and its provider policy is out of
providers/routing.py: called directly, it refuses as provider_prohibited
(test_hamcp809_d124b_beta23_addons pins that).  The modules that pin the
dormant native code for HAMCP-860 publish its reviewed policy again, for the
calling module only.  Nothing here registers the tool.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from ha_mcp_engineering.providers import routing as provider_routing
from ha_mcp_engineering.providers.routing import ProviderCapability

NAME = "ha_get_app"
# The reviewed policy as it stood at fc8b0fa2 (#782, #770, #795).
DORMANT_CAPABILITY = ProviderCapability.CONFIGURATION_DEFINITIONS
DORMANT_POLICY = {
    "policy_id": "installed_app_inventory_read_v1", "access": "read", "orchestrator": "engineering",
    "scope": "GET /addons only, with the add-on's Supervisor token; GET /addons/<slug>/stats for at most 32 started add-ons on the returned page, at most 4 in flight; positive field allowlist; options are read only with include_options for one named slug at offset 0 (GET /addons/self/info and GET /addons/<slug>/info once each; Engineering's own add-on and add-ons whose logs are withheld are refused first; only classified values are shown, password-format and unclassified values are withheld by path); no store reload, no Core call and no upstream dispatch (HAMCP-809)",
    "writes_allowed": "none", "fallback_policy": "none",
}


def enable_dormant_native_get_app_for_module():
    """Publish the native route's policy again; call it from setUpModule."""

    assert NAME not in provider_routing.TOOL_CAPABILITY_POLICY
    assert NAME not in provider_routing.ANALYTICAL_PROVIDER_POLICIES
    for target, value in (
        (provider_routing.TOOL_CAPABILITY_POLICY, DORMANT_CAPABILITY),
        (provider_routing.ANALYTICAL_PROVIDER_POLICIES, DORMANT_POLICY),
    ):
        patcher = patch.dict(target, {NAME: value})
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)
