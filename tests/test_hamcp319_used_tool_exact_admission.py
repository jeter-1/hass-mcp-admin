"""HAMCP-319, HAMCP-638: the typed controls use no ha-mcp tool.

The typed power, fan and helper providers dispatch natively to Core and name no
upstream tool.  The exact-admission cases for ha-mcp tools went with their
users: the typed providers (HAMCP-638), the read gateway (HAMCP-652) and the
dashboard provider (HAMCP-652).
"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'hass_mcp_engineering_beta'), str(ROOT / 'tests')]

from test_hamcp319_typed_writes import FAMILIES


class NativeControlsUseNoUpstreamTool(unittest.TestCase):
    """The three controls no longer use ha_list_services, ha_get_state or ha_call_service.

    Removed with the mechanism (HAMCP-638): the exact-catalog admission cases
    for the three typed providers (exact catalog admits, each field class
    change of each used tool fails closed, missing or duplicate used tool
    fails closed, extra or changed unused tool tolerated, extra tool never
    dispatched). The providers no longer read a catalog or name an upstream
    tool, so there is no used descriptor to compare.
    """

    def test_providers_declare_no_upstream_tool_catalog_or_authority(self):
        for kind, family in FAMILIES.items():
            for attribute in ('REQUIRED_TOOLS', 'validate_catalog', '_call', 'releases'):
                with self.subTest(kind=kind, attribute=attribute):
                    self.assertFalse(hasattr(family.provider, attribute), attribute)
            self.assertFalse(hasattr(family.provider, 'authority_token'))
            self.assertNotIn('ha-mcp', family.native)


if __name__ == '__main__':
    unittest.main()
