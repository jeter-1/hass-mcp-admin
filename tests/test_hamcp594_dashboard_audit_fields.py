"""HAMCP-594: every get_dashboard_config input is in the tool_call audit. Offline.

``_dashboard_config_audit_parameters`` builds the audit row. HAMCP-594 added
the ``view`` and ``card_path`` inputs (Josh, Q-E: "QE yes"); a slice read must
be audited as the slice it asked for. Each is kept only when the provider's own
checks accept it (``card_path`` also needs a valid ``view``); anything else is
``None`` and never copied. The class: every input of the tool, as HAMCP-585
did for the trace snapshot tools. Synthetic arguments only.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.routing import _dashboard_config_audit_parameters  # noqa: E402
from ha_mcp_engineering.tools import dashboard as dashboard_tools  # noqa: E402

from tests.test_hamcp164_core_gate_fail_closed import (  # noqa: E402
    RecordingCore,
    call,
    gateway_for,
    settings,
)

URL_PATH = "synthetic-594-dashboard"


class AuditFieldClassTests(unittest.TestCase):
    def test_every_input_of_the_tool_is_recorded(self):
        inputs = set(inspect.signature(dashboard_tools.get_dashboard_config).parameters)
        self.assertEqual(inputs, {"url_path", "force_reload", "view", "card_path"})
        for arguments in ({}, {"url_path": URL_PATH, "view": 0, "card_path": "/cards/0"}):
            audit = _dashboard_config_audit_parameters(arguments)
            for name in sorted(inputs):
                with self.subTest(field=name, given=bool(arguments)):
                    self.assertIn(name, audit)

    def test_a_valid_selection_is_kept(self):
        cases = [
            ({"view": 0}, 0, None),
            ({"view": 9999}, 9999, None),
            ({"view": "overview"}, "overview", None),
            ({"view": 1, "card_path": "/cards/0"}, 1, "/cards/0"),
            ({"view": "overview", "card_path": "/sections/0/cards/1/odd~1key~0x"},
             "overview", "/sections/0/cards/1/odd~1key~0x"),
        ]
        for arguments, view, card_path in cases:
            with self.subTest(arguments=arguments):
                audit = _dashboard_config_audit_parameters({"url_path": URL_PATH, **arguments})
                self.assertEqual(audit["view"], view)
                self.assertIs(type(audit["view"]), type(view))
                self.assertEqual(audit["card_path"], card_path)

    def test_an_invalid_selection_is_recorded_as_none(self):
        views = [-1, 10000, True, False, 1.0, "", " overview", "over\nview", "x" * 257, [0], {"v": 0}]
        for view in views:
            with self.subTest(view=view):
                audit = _dashboard_config_audit_parameters(
                    {"url_path": URL_PATH, "view": view, "card_path": "/cards/0"})
                self.assertIsNone(audit["view"])
                # A card_path is never kept without a valid view.
                self.assertIsNone(audit["card_path"])
        card_paths = ["", "/", "cards/0", "/cards//0", "/cards/~2", "/cards/~", "/cards\t/0",
                      "/a" * 17, "/" + "a" * 256, 3, ["/cards/0"]]
        for card_path in card_paths:
            with self.subTest(card_path=card_path):
                audit = _dashboard_config_audit_parameters(
                    {"url_path": URL_PATH, "view": 0, "card_path": card_path})
                self.assertEqual(audit["view"], 0)
                self.assertIsNone(audit["card_path"])

    def test_a_card_path_without_a_view_is_recorded_as_none(self):
        audit = _dashboard_config_audit_parameters({"url_path": URL_PATH, "card_path": "/cards/0"})
        self.assertIsNone(audit["view"])
        self.assertIsNone(audit["card_path"])

    def test_the_rest_of_the_row_is_unchanged(self):
        self.assertEqual(
            _dashboard_config_audit_parameters({"url_path": URL_PATH}),
            {"url_path": URL_PATH, "force_reload": True, "view": None,
             "card_path": None, "provider": "upstream_dashboard"},
        )
        audit = _dashboard_config_audit_parameters({"url_path": "u" * 300, "force_reload": False})
        self.assertEqual(audit["url_path"], "u" * 256)
        self.assertIs(audit["force_reload"], False)


class GatewayAuditRowTests(unittest.IsolatedAsyncioTestCase):
    async def tool_call_parameters(self, arguments):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.jsonl"
            gateway, _app = gateway_for(RecordingCore(), AuditLogger(str(path), settings().access_secret))
            await call(gateway, "get_dashboard_config", arguments)
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                       if line.strip()]
        tool_calls = [record for record in records if record.get("event") == "tool_call"]
        self.assertEqual(len(tool_calls), 1, records)
        return tool_calls[0]["parameters"]

    async def test_the_gateway_records_the_slice(self):
        parameters = await self.tool_call_parameters(
            {"url_path": URL_PATH, "view": "overview", "card_path": "/cards/1"})
        self.assertEqual(parameters["view"], "overview")
        self.assertEqual(parameters["card_path"], "/cards/1")

    async def test_the_gateway_never_copies_an_invalid_selection(self):
        marker = "synthetic-594-rejected"
        parameters = await self.tool_call_parameters(
            {"url_path": URL_PATH, "view": f"{marker}\n", "card_path": f"/{marker}"})
        self.assertIsNone(parameters["view"])
        self.assertIsNone(parameters["card_path"])
        self.assertNotIn(marker, json.dumps(parameters))


if __name__ == "__main__":
    unittest.main()
