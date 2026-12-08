"""HAMCP-648: a configuration bounded to nothing says so explicitly.

``_bound_config`` is shared by ``get_automation_config`` and
``get_script_config``. HAMCP541-R1-H1 stays: when no key of the configuration
fits, ``metadata.config_source`` is still removed, because nothing is left to
have a source. The reply must then say the omission outright: additive
``metadata.configuration_omitted`` true, with the closed
``metadata.configuration_omitted_reason`` "bound". A configuration cut only in
part keeps its source and carries no omission marker. LOCAL ONLY:
tools/compatibility.py overlaps Builder B. Synthetic fixtures only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from tests import test_hamcp592_script_config as scripts  # noqa: E402
from tests import test_hamcp582_automation_family as automations  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

ALL_KEYS_TOO_LARGE = {"alias": "a" * 70_000, "description": "d" * 70_000}


def assert_omitted_explicitly(test, reply):
    test.assertTrue(reply["success"], reply)
    test.assertEqual(list(reply["data"]), ["response_completeness"])
    test.assertIs(reply["data"]["response_completeness"]["truncated"], True)
    # HAMCP541-R1-H1 kept: no source is named for a configuration with no content.
    test.assertNotIn("config_source", reply["metadata"])
    test.assertIs(reply["metadata"].get("configuration_omitted"), True)
    test.assertEqual(reply["metadata"].get("configuration_omitted_reason"), "bound")


class ScriptConfigOmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_stored_config_bounded_to_nothing_is_marked_omitted(self):
        reply, _, _, _ = await scripts.run(rest={scripts.STORED: ALL_KEYS_TOO_LARGE})
        assert_omitted_explicitly(self, reply)

    async def test_a_loaded_config_bounded_to_nothing_is_marked_omitted(self):
        reply, _, _, _ = await scripts.run(
            rest={scripts.STORED: scripts.not_found()},
            frames={"config/entity_registry/get_entries": scripts.entries(),
                    "script/config": {"config": ALL_KEYS_TOO_LARGE}})
        assert_omitted_explicitly(self, reply)

    async def test_a_config_cut_in_part_keeps_its_source_and_has_no_marker(self):
        # Guard (existing behaviour): the source stays while any key is kept.
        reply, _, _, _ = await scripts.run(rest={scripts.STORED: scripts.BIG})
        self.assertEqual(reply["metadata"]["config_source"], "stored")
        self.assertNotIn("configuration_omitted", reply["metadata"])
        self.assertNotIn("configuration_omitted_reason", reply["metadata"])

    async def test_a_whole_config_has_no_marker(self):
        reply, _, _, _ = await scripts.run()
        self.assertNotIn("configuration_omitted", reply["metadata"])

    async def test_a_failed_read_carries_neither_source_nor_marker(self):
        # Guard (existing behaviour): a reply that cannot carry the cut
        # configuration fails; it names no source and claims no omission.
        with patch.object(compatibility, "_DISPATCH_METADATA_RESERVE", 60_000):
            reply, _, _, _ = await scripts.run(rest={scripts.STORED: ALL_KEYS_TOO_LARGE})
        self.assertFalse(reply["success"], reply)
        self.assertNotIn("config_source", reply["metadata"])
        self.assertNotIn("configuration_omitted", reply["metadata"])


class AutomationConfigOmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_automation_config_bounded_to_nothing_is_marked_omitted(self):
        body = dict(ALL_KEYS_TOO_LARGE)
        reply, _ = await automations.native(
            lambda: compatibility.get_automation_config(automations.ENTITY_ID),
            ws=body, core=body, frames=automations.enrichment(), lease=automations.CountingCore())
        self.assertTrue(reply["success"], reply)
        self.assertNotIn("config_source", reply["metadata"])
        self.assertIs(reply["metadata"].get("configuration_omitted"), True)
        self.assertEqual(reply["metadata"].get("configuration_omitted_reason"), "bound")


if __name__ == "__main__":
    unittest.main()
