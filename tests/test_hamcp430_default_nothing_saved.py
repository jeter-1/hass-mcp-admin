"""HAMCP-430(b): the auto-generated default dashboard reports complete with nothing saved.

Core keeps no document for the default dashboard (``lovelace``) until it is
edited. The integrity analysis reports that as a complete result with no cards,
no items and a fixed ``saved_configuration`` note, and without the saved
document's hashes. Any other dashboard Core reports as not found keeps its
``source_rejected`` refusal, and so does the default on any other failure.
The provider is the real Core dashboard reader over a synthetic socket; there is
no live Home Assistant and no network.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dashboard_analysis import contracts as c  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.provider import DashboardAnalysisProvider  # noqa: E402
from ha_mcp_engineering.dashboard_analysis.service import DashboardAnalysisService  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import CoreDashboardProvider  # noqa: E402
from ha_mcp_engineering.request_context import end_request  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from tests.hamcp640_support import NOW, SECRET, TOKEN, Socket, begin_core_request, row  # noqa: E402

STATES = [{"entity_id": "light.synthetic_lamp", "state": "on"}]
REGISTRY = [{"entity_id": "light.synthetic_lamp", "disabled_by": None}]


class Core:
    generation = 7
    current_observation = SimpleNamespace(version="2026.11.3", fingerprint="f" * 64)

    def route_status(self, requirements):
        return {"available": True, "disposition": "admitted", "reason_codes": [],
                "generation": self.generation}


class Client:
    """States and registry only; the dashboard is Core's own read."""

    def __init__(self):
        self.reads = []

    @asynccontextmanager
    async def collection(self, version, authorize, budget):
        client = self

        class Peer:
            async def read(self, kind):
                client.reads.append(kind)
                return list(STATES if kind == "states" else REGISTRY)

        yield Peer()


def yaml_result(value, **values):
    """The shape of the configuration-mount YAML reader's result."""
    base = dict(outcome="read", cause=None, basis="mount", found=True, value=value, partial=False,
                limitations=(), redacted_field_count=0, redaction_categories=(), sanitization_failed=False,
                files_read=("ui-lovelace.yaml",), includes_followed=False, packages_merged=(),
                not_read=(), audit=None)
    base.update(values)
    return SimpleNamespace(**base)


class NothingSavedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = Socket()
        self.socket.bodies.pop(None)
        self.core = Core()
        self.dashboards = CoreDashboardProvider()
        self.dashboards.configure(
            SimpleNamespace(access_secret=SECRET, ha_token=TOKEN),
            lambda reads: CoreReadSession(None, self.socket, self.core, reads, clock=lambda: NOW),
            yaml_reader=lambda **kwargs: self.yaml_result,
        )
        self.yaml_result = None
        self.client = Client()
        self.provider = DashboardAnalysisProvider(self.client, self.core, self.dashboards,
                                                  known_secrets=(SECRET,))
        self.service = DashboardAnalysisService(self.provider, response_limit=32768,
                                                known_secrets=(SECRET,))
        _, token = begin_core_request()
        self.addCleanup(end_request, token)

    async def test_the_default_with_nothing_saved_is_complete_with_no_items(self):
        page = await self.service.analyze(url_path="lovelace")
        header = page["header"]
        self.assertEqual(page["items"], [])
        self.assertEqual(page["pagination"]["retained_items"], 0)
        self.assertTrue(page["pagination"]["complete_export"])
        self.assertEqual(header["saved_configuration"], c.NOTHING_SAVED)
        self.assertEqual(header["coverage"], {"references": "complete", "availability": "complete",
                                              "controls": "complete"})
        self.assertEqual((header["counts"]["reference_occurrences"], header["counts"]["unique_references"]),
                         (0, 0))
        self.assertNotIn("config_hash", header)
        self.assertNotIn("engineering_config_hash", header)
        dashboard = header["sources"][0]
        self.assertEqual((dashboard["kind"], dashboard["complete"], dashboard["failure"],
                          dashboard["examined"], dashboard["retained"]),
                         ("dashboard", True, None, 1, 0))
        # States and registry are still read: three logical reads, as always.
        self.assertEqual(self.client.reads, ["states", "registry"])
        self.assertEqual(header["transport"]["logical_reads"], 3)

    async def test_a_saved_default_is_analyzed_as_before(self):
        self.socket.bodies[None] = {"views": [{"cards": [{"type": "tile", "entity": "light.synthetic_lamp"}]}]}
        page = await self.service.analyze(url_path="lovelace")
        header = page["header"]
        self.assertNotIn("saved_configuration", header)
        self.assertIn("config_hash", header)
        self.assertIn("engineering_config_hash", header)
        self.assertIn("light.synthetic_lamp", [x.get("entity_id") for x in page["items"]])
        self.assertEqual(header["sources"][0]["retained"], 1)

    async def test_any_other_dashboard_not_found_keeps_its_refusal(self):
        self.socket.bodies.pop("synthetic-wall")
        with self.assertRaises(c.AnalysisError) as caught:
            await self.service.analyze(url_path="synthetic-wall")
        self.assertEqual(caught.exception.reason, "source_rejected")
        self.assertEqual(self.client.reads, [])

    async def test_the_default_keeps_every_other_failure(self):
        from ha_mcp_engineering.errors import HomeAssistantUnavailableError

        self.socket.body_error = HomeAssistantUnavailableError()
        with self.assertRaises(c.AnalysisError) as caught:
            await self.service.analyze(url_path="lovelace")
        self.assertEqual(caught.exception.reason, "source_unavailable")
        self.assertEqual(self.client.reads, [])

    async def test_the_default_keeps_any_other_rejected_read(self):
        # Core's own refusal is source_rejected with another category: not nothing saved.
        self.socket.outcomes[None] = (False, "command_failed")
        with self.assertRaises(c.AnalysisError) as caught:
            await self.service.analyze(url_path="lovelace")
        self.assertEqual(caught.exception.reason, "source_rejected")
        self.assertEqual(self.client.reads, [])

    async def test_a_yaml_default_whose_file_is_not_read_keeps_its_refusal(self):
        # Core's YAML-mode default: an unreadable file and a missing filename
        # are source_rejected with category upstream_error, not nothing saved.
        for listed, result in ((row("lovelace", mode="yaml", filename="ui-lovelace.yaml"),
                                yaml_result(None, outcome="source_failed", found=False, cause="unreadable")),
                               (row("lovelace", mode="yaml"), None)):
            with self.subTest(listed=listed):
                self.socket.listing, self.yaml_result = [listed], result
                with self.assertRaises(c.AnalysisError) as caught:
                    await self.service.analyze(url_path="lovelace")
                self.assertEqual(caught.exception.reason, "source_rejected")
                self.assertEqual(self.client.reads, [])

    async def test_a_partial_saved_default_is_not_a_complete_source(self):
        # A YAML-mode default read only in part (a file not read).
        self.socket.listing = [row("lovelace", mode="yaml", filename="ui-lovelace.yaml")]
        self.yaml_result = yaml_result(
            {"views": [{"cards": [{"type": "tile", "entity": "light.synthetic_lamp"}]}]},
            not_read=("secrets_yaml_not_opened",))
        page = await self.service.analyze(url_path="lovelace")
        header = page["header"]
        self.assertNotIn("saved_configuration", header)
        self.assertEqual((header["sources"][0]["complete"], header["sources"][0]["retained"]), (False, 1))

    async def test_the_note_is_a_closed_header_value(self):
        from ha_mcp_engineering.dashboard_analysis.models import validate_projection

        base = {"model": c.MODEL, "requested_path": "lovelace", "canonical_path": "lovelace"}
        validate_projection({**base, "saved_configuration": c.NOTHING_SAVED}, [])
        for value in ("", "none", c.NOTHING_SAVED + " ", None, True):
            with self.subTest(value=value), self.assertRaises(c.AnalysisError):
                validate_projection({**base, "saved_configuration": value}, [])
        self.assertNotIn(c.NO_SAVED_CONFIGURATION, c.REASONS)
        # The note belongs to the default dashboard alone, without hashes or items.
        note = {**base, "saved_configuration": c.NOTHING_SAVED}
        item = {"kind": "coverage_gap", "pointer": "", "reason": "source_partial"}
        for header, items in (({**note, "requested_path": "synthetic-wall"}, []),
                              ({**note, "canonical_path": "synthetic-wall"}, []),
                              ({**note, "config_hash": "0" * 16}, []),
                              ({**note, "engineering_config_hash": "0" * 64}, []),
                              (note, [item])):
            with self.subTest(header=header, items=items), self.assertRaises(c.AnalysisError):
                validate_projection(header, items)


if __name__ == "__main__":
    unittest.main()
