"""HAMCP-648: a configuration cut to nothing still says which source it came from.

``_bound_config`` is shared by ``get_automation_config`` and
``get_script_config``. When every key of the configuration is cut, the reply
holds only ``response_completeness``, and ``metadata.config_source`` must
still say whether the stored or loaded configuration was read. The script
reader exercises the shared path. LOCAL ONLY: tools/compatibility.py overlaps
Builder B. Synthetic fixtures only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from tests import test_hamcp592_script_config as scripts  # noqa: E402

ALL_KEYS_TOO_LARGE = {"alias": "a" * 70_000, "description": "d" * 70_000}


class ConfigSourceWhenCutTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_stored_config_cut_to_nothing_keeps_its_source(self):
        reply, _, _, _ = await scripts.run(rest={scripts.STORED: ALL_KEYS_TOO_LARGE})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(list(reply["data"]), ["response_completeness"])
        self.assertIs(reply["data"]["response_completeness"]["truncated"], True)
        self.assertEqual(reply["metadata"].get("config_source"), "stored")

    async def test_a_loaded_config_cut_to_nothing_keeps_its_source(self):
        reply, _, _, _ = await scripts.run(
            rest={scripts.STORED: scripts.not_found()},
            frames={"config/entity_registry/get_entries": scripts.entries(),
                    "script/config": {"config": ALL_KEYS_TOO_LARGE}})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(list(reply["data"]), ["response_completeness"])
        self.assertEqual(reply["metadata"].get("config_source"), "loaded")

    async def test_a_failed_read_still_carries_no_source(self):
        # Green guard (existing behaviour): a reply that cannot carry the cut
        # configuration fails and names no source.
        from unittest.mock import patch
        from ha_mcp_engineering.tools import compatibility
        with patch.object(compatibility, "_DISPATCH_METADATA_RESERVE", 60_000):
            reply, _, _, _ = await scripts.run(rest={scripts.STORED: ALL_KEYS_TOO_LARGE})
        self.assertFalse(reply["success"], reply)
        self.assertNotIn("config_source", reply["metadata"])


if __name__ == "__main__":
    unittest.main()
