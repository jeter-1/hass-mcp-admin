"""HAMCP-483: a saved default dashboard's custom-card references reach the dependency index.

End to end over the real chain: Core's dashboard list and read through
``CoreDashboardProvider`` on a synthetic socket, ``DashboardDependencyReader``,
the walker and ``collect_dashboard_sources``; then the dependency analysis
over the same walk. The default dashboard (``lovelace``) holds only Mushroom
and ApexCharts cards. All values are synthetic; no live Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dashboard_analysis.dependency_reader import DashboardDependencyReader  # noqa: E402
from ha_mcp_engineering.dependency import authority as build_authority  # noqa: E402
from ha_mcp_engineering.dependency import global_sources as g  # noqa: E402
from ha_mcp_engineering.dependency.service import EntityDependencyAnalysisService  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import CoreDashboardProvider  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from tests.hamcp640_support import NOW, SECRET, TOKEN, Socket  # noqa: E402
from tests.test_hamcp227_global_sources import (  # noqa: E402
    BLUEPRINT_READER, FakeReader, Home, build, coverage_row, read_blueprint,
)
from tests.test_hamcp703_prewarm_system_identity import Audit, Runtime  # noqa: E402

DEFAULT = {"views": [{"cards": [
    {"type": "custom:mushroom-light-card", "entity": "light.synthetic_only_dashboard",
     "tap_action": {"action": "toggle"}},
    {"type": "custom:mushroom-chips-card", "chips": [
        {"type": "entity", "entity": "sensor.synthetic_chip"}]},
    {"type": "custom:apexcharts-card", "series": [{"entity": "sensor.synthetic_series"}]},
]}]}


class RealReaderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = Socket()
        self.socket.listing = []
        self.socket.bodies = {None: DEFAULT}
        self.runtime = Runtime()
        provider = CoreDashboardProvider()
        provider.configure(
            SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
            lambda reads: CoreReadSession(None, self.socket, self.runtime, reads, clock=lambda: NOW),
        )
        self.reader = DashboardDependencyReader(self.runtime, provider, audit=Audit(), known_secrets=(SECRET,))

    async def collect(self):
        with build_authority.dependency_build_authority(self.runtime, time.monotonic() + 60):
            return await g.collect_dashboard_sources(self.reader, secret=SECRET)

    async def test_default_dashboard_custom_card_references_are_found(self):
        result = await self.collect()
        self.assertEqual(result["outcomes"], {"lovelace": "read"})
        found = {(x.source_type, x.source_id, x.target_entity_id, x.relation, x.config_path)
                 for x in result["findings"]}
        self.assertEqual(found, {
            ("dashboard", "lovelace", "light.synthetic_only_dashboard", "dashboard_custom_card_entity",
             "$.views[0].cards[0].entity"),
            ("dashboard", "lovelace", "sensor.synthetic_chip", "dashboard_custom_card_entity",
             "$.views[0].cards[1].chips[0].entity"),
            ("dashboard", "lovelace", "sensor.synthetic_series", "dashboard_custom_card_entity",
             "$.views[0].cards[2].series[0].entity"),
        })
        coverage = result["coverage"]
        # Read only in part: partial, never complete, and each type is named.
        self.assertEqual(coverage.completeness, "partial")
        self.assertEqual(coverage.failed_item_count, 0)
        self.assertEqual(coverage.warnings[0], "Dashboards read: 1 of 1 listed")
        self.assertIn(
            "Custom cards: references were read only from their entity keys, explicit actions and "
            "reviewed shapes; unparsed parts by card type: custom:apexcharts-card 1, "
            "custom:mushroom-chips-card 1, custom:mushroom-light-card 1", coverage.warnings)
        self.assertIn("dashboard_custom_card_unparsed: 3", coverage.warnings)

    async def test_nothing_saved_default_is_unchanged_in_the_index(self):
        self.socket.bodies.pop(None)
        result = await self.collect()
        self.assertEqual(result["outcomes"], {"lovelace": "no_saved_configuration"})
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["coverage"].completeness, "complete")


class ConsumerTests(unittest.IsolatedAsyncioTestCase):
    async def test_dependency_analysis_shows_the_custom_card_reference(self):
        index, _, _, _ = await build(Home(), FakeReader({"lovelace": DEFAULT}))
        with patch(BLUEPRINT_READER, side_effect=read_blueprint):
            output = await EntityDependencyAnalysisService(index).analyze(
                entity_id="light.synthetic_only_dashboard", detail_level="evidence")
        data = output.data
        self.assertEqual(data["overview"]["dependency_status"], "referenced")
        self.assertEqual([(x["source_type"], x["source_id"]) for x in data["findings"]],
                         [("dashboard", "lovelace")])
        row = coverage_row(data["source_coverage"], "dashboard")
        self.assertEqual(row["completeness"], "partial")
        self.assertFalse(data["overview"]["coverage_complete"])


if __name__ == "__main__":
    unittest.main()
