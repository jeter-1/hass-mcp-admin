"""HAMCP-371 D6: the recorded ha-mcp 9.2.0 ``ha_search`` descriptor pair.

Architect rulings 2026-11-15 22:26 CST (R-D6-1 to R-D6-3). ha-mcp 9.2.0
(``51e3aac7``, ``src/ha_mcp/transforms/component_search.py``) advertised a
trimmed ``unified`` ha_search when the component reported unified search, and
the reviewed ``legacy`` one otherwise. The pair stays as a record; HAMCP-652
removed the reader that admitted it and the generator's inputs in the runtime.

The three arguments that only ``legacy`` had are public arguments of the
native ha_search, which refuses a wrong value before any read.

Offline: committed captures only, no Home Assistant.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.search.public_schema import HA_SEARCH_SCHEMA  # noqa: E402
from ha_mcp_engineering.tools import search as search_tool  # noqa: E402


SR = ROOT / "docs/evidence/hamcp371/sr"
PAIR_FILE = SR / "d6-search-pair-9.2.0.json"
PAIR = json.loads(PAIR_FILE.read_text(encoding="utf-8"))
LEGACY_ARGUMENTS = {"config_time_budget", "include_config", "search_types"}
FULL = {"query": "HAMCP371", "config_time_budget": 5, "search_types": ["automation"],
        "include_config": True}


def descriptor(variant):
    return deepcopy(PAIR["variants"][variant]["descriptor"])


class PairBindingTests(unittest.TestCase):
    def test_unified_differs_from_legacy_only_by_the_three_arguments_and_descriptions(self):
        legacy, unified = descriptor("legacy"), descriptor("unified")
        self.assertEqual(set(legacy["inputSchema"]["properties"])
                         - set(unified["inputSchema"]["properties"]), LEGACY_ARGUMENTS)
        self.assertTrue(set(unified["inputSchema"]["properties"])
                        <= set(legacy["inputSchema"]["properties"]))
        for key in set(legacy) - {"inputSchema", "description"}:
            self.assertEqual(legacy[key], unified[key], key)

    def test_the_public_schema_keeps_the_three_arguments(self):
        self.assertTrue(LEGACY_ARGUMENTS <= set(HA_SEARCH_SCHEMA["properties"]))


class CallTests(unittest.TestCase):
    # HAMCP-501 W6: the public native ha_search refuses invalid arguments
    # before any read.
    INVALID = ({"query": "x", "config_time_budget": 0},
               {"query": "x", "config_time_budget": 301},
               {"query": "x", "include_config": "false"},
               {"query": "x", "search_types": 2},
               {"query": "x", "limit": 0},
               {"query": "x", "offset": -1},
               {"query": "x", "unknown": True})

    def test_native_search_refuses_invalid_legacy_arguments_before_any_read(self):
        for arguments in self.INVALID:
            with self.subTest(arguments=arguments):
                rendered = asyncio.run(search_tool.refusal(deepcopy(arguments)))
                self.assertIsNotNone(rendered)
                result = json.loads(rendered)
                self.assertIs(result["success"], False, result)
                self.assertEqual(result["metadata"]["provider"], "none")
        self.assertIsNone(asyncio.run(search_tool.refusal(dict(FULL))))


if __name__ == "__main__":
    unittest.main()
