"""HAMCP-694: the script dependency reader's reads are covered by its own lease.

The analysis rows do not name the script configuration profiles because the
reader (tools/script_config.py ``script_dependency_reader``) holds its own
all-or-none lease: exactly ``get_script_config``'s static Core requirements,
consumed and revalidated on every dispatch, besides the parent build's
authorizer.  This pin keeps the reader's lease bound to that row, so a change
to the row moves the reader with it.  Refusal and loss of that lease are
covered in tests/test_hamcp592_script_dependency_reader.py
(``test_an_own_lease_refused_reads_nothing``,
``test_the_child_dispatch_needs_the_parent_and_the_own_lease``).
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.ha_core_readmission.routes import (  # noqa: E402
    static_tool_requirements,
)
from ha_mcp_engineering.tools import script_config  # noqa: E402
# Imported as a module so unittest does not collect its test classes here.
import tests.test_hamcp592_script_dependency_reader as reader592  # noqa: E402


SYNTHETIC = ("core.basic_rest_read", "core.basic_websocket_read", "core.synthetic_hamcp694")


class DependencyReaderLeaseTests(unittest.IsolatedAsyncioTestCase):
    def test_the_reader_lease_is_the_get_script_config_row(self):
        self.assertEqual(static_tool_requirements("get_script_config"), reader592.OWN)
        self.assertEqual(script_config.NAME, "get_script_config")

    async def test_the_reader_acquires_exactly_the_rows_requirements(self):
        with patch.object(script_config, "static_tool_requirements", return_value=SYNTHETIC):
            harness = reader592.Harness()
            result = await harness.read()
        self.assertTrue(result["success"])
        acquired = [call[1] for call in harness.core.calls if call[0] == "acquire"]
        self.assertEqual(acquired.count(SYNTHETIC), 1)
        self.assertNotIn(reader592.OWN, acquired)

    async def test_a_refused_row_lease_reads_nothing(self):
        with patch.object(script_config, "static_tool_requirements", return_value=SYNTHETIC):
            harness = reader592.Harness(core=reader592.Core(refuse={SYNTHETIC}))
            result = await harness.read()
        self.assertEqual(reader592.category(result), "provider_authority_changed")
        self.assertEqual(harness.paths(), [])
        self.assertEqual(harness.types(), [])


if __name__ == "__main__":
    unittest.main()
