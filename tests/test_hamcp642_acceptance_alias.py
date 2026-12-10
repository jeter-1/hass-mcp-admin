"""HAMCP-642: the exact-image acceptance expects an aliased optional reader
only where a native Engineering tool owns the public name."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

SPEC = importlib.util.spec_from_file_location(
    "hamcp642_acceptance_alias_module",
    ROOT / "scripts" / "exact_image_read_gateway_acceptance.py",
)
acceptance = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(acceptance)


class OptionalWireNameTests(unittest.TestCase):
    def test_a_reader_with_a_native_twin_is_advertised_under_the_alias(self):
        self.assertEqual(
            acceptance.optional_wire_names(
                frozenset({"ha_config_get_yaml"}), {"ha_config_get_yaml", "get_server_health"}
            ),
            frozenset({"ha_mcp__ha_config_get_yaml"}),
        )

    def test_a_reader_with_no_native_twin_keeps_its_own_name(self):
        self.assertEqual(
            acceptance.optional_wire_names(
                frozenset({"ha_config_get_yaml"}), {"get_server_health"}
            ),
            frozenset({"ha_config_get_yaml"}),
        )

    def test_nothing_exposed_expects_nothing(self):
        self.assertEqual(acceptance.optional_wire_names(frozenset(), {"x"}), frozenset())


if __name__ == "__main__":
    unittest.main()
