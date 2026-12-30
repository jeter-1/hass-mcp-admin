"""HAMCP-594: every get_dashboard_config input is in the tool_call audit. Offline.

``_dashboard_config_audit_parameters`` builds the audit row. HAMCP-594 added
the ``view`` and ``card_path`` inputs (Josh, Q-E: "QE yes"); a slice read must
be audited as the slice it asked for. Each is kept only when the provider's own
checks accept it (``card_path`` also needs a valid ``view``); anything else is
``None`` and never copied. The class: every input of the tool, as HAMCP-585
did for the trace snapshot tools. A refused read's row also records
``url_path`` (Josh, Q-E2: "QE2 a") only when the provider's canonical check
accepts it, else ``None``. Synthetic arguments only.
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
from ha_mcp_engineering.routing import (  # noqa: E402
    _dashboard_config_audit_parameters,
    _dashboard_refusal_url_path,
)
from ha_mcp_engineering.tools import dashboard as dashboard_tools  # noqa: E402

# A module import, so its test classes are not collected again here.
from tests import test_beta_v2 as beta  # noqa: E402
from tests.hamcp640_support import native_dashboard  # noqa: E402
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
             "card_path": None, "provider": "direct_ha_api"},
        )
        audit = _dashboard_config_audit_parameters({"url_path": "u" * 300, "force_reload": False})
        self.assertEqual(audit["url_path"], "u" * 256)
        self.assertIs(audit["force_reload"], False)


class RefusalUrlPathTests(unittest.TestCase):
    """Q-E2: the refusal row's url_path goes through the provider's own check."""

    def test_an_accepted_url_path_is_kept(self):
        for url_path in ("a", "fixture-dashboard", "synthetic_594-dash", "0", "x" * 256):
            with self.subTest(url_path=url_path):
                self.assertEqual(_dashboard_refusal_url_path(url_path), url_path)

    def test_a_rejected_url_path_is_none(self):
        for url_path in (None, "", " a", "a ", "a\n", "A", "Fixture", "a/b", "a.b", "x" * 257,
                         "synthetic 594", 3, True, ["a"], {"a": 1}):
            with self.subTest(url_path=url_path):
                self.assertIsNone(_dashboard_refusal_url_path(url_path))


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


class RealToolGatewayAuditTests(unittest.TestCase):
    """The real tool behind the real gateway: a refused read is still audited.

    #609 review r1 (594-R1-01): a selection the provider refuses returns
    ``invalid_request``, and the gateway's value-free refusal row dropped the
    slice. Josh's Q-E limits the ``routing.py`` change to ``view`` and
    ``card_path``; ``url_path`` on that row is not changed here.
    """

    setUpClass = classmethod(beta.BetaApplicationTests.setUpClass.__func__)
    tearDownClass = classmethod(beta.BetaApplicationTests.tearDownClass.__func__)
    initialize = beta.BetaApplicationTests.initialize
    rpc = beta.BetaApplicationTests.rpc

    def read(self, arguments, request_id):
        self.assertEqual(self.initialize(f"/{beta.SECRET}/mcp").status_code, 200)
        audit_path = Path(self.tempdir.name) / "audit.jsonl"
        configured = beta.beta_settings(str(audit_path))
        with native_dashboard() as socket:
            _response, body = self.rpc(
                "tools/call",
                {"name": "get_dashboard_config", "arguments": arguments},
                request_id=request_id,
            )
        dispatched = [call for call in socket.calls if call[0] == "batch"]
        text = audit_path.read_text(encoding="utf-8")
        tool_calls = [
            record for record in map(json.loads, filter(str.strip, text.splitlines()))
            if record.get("request_id") == request_id and record.get("event") == "tool_call"
        ]
        self.assertEqual(len(tool_calls), 1, tool_calls)
        payload = json.loads(body["result"]["content"][0]["text"])
        return payload, len(dispatched), tool_calls[0], text

    def test_a_valid_slice_is_recorded(self):
        payload, dispatched, record, _text = self.read(
            {"url_path": "fixture-dashboard", "view": 0, "card_path": "/cards/0"},
            "hamcp594-real-valid")
        self.assertTrue(payload["success"], payload)
        self.assertEqual(dispatched, 1)
        self.assertEqual(record["parameters"]["view"], 0)
        self.assertEqual(record["parameters"]["card_path"], "/cards/0")

    def test_an_unresolved_selection_is_still_recorded(self):
        payload, dispatched, record, _text = self.read(
            {"url_path": "fixture-dashboard", "view": 7, "card_path": "/cards/0"},
            "hamcp594-real-unresolved")
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(payload["details"]["failure_category"], "invalid_selection")
        self.assertEqual(dispatched, 1)
        parameters = record["parameters"]
        self.assertEqual(parameters["validation"], "rejected")
        self.assertEqual(parameters["url_path"], "fixture-dashboard")
        self.assertEqual(parameters["view"], 7)
        self.assertIs(type(parameters["view"]), int)
        self.assertEqual(parameters["card_path"], "/cards/0")

    def test_a_malformed_selection_is_recorded_as_none_and_never_copied(self):
        marker = "synthetic-594-real-rejected"
        payload, dispatched, record, text = self.read(
            {"url_path": "fixture-dashboard", "view": f"{marker}\n", "card_path": f"/{marker}"},
            "hamcp594-real-malformed")
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(dispatched, 0)
        parameters = record["parameters"]
        self.assertEqual(parameters["validation"], "rejected")
        self.assertIn("view", parameters)
        self.assertIn("card_path", parameters)
        self.assertEqual(parameters["url_path"], "fixture-dashboard")
        self.assertIsNone(parameters["view"])
        self.assertIsNone(parameters["card_path"])
        self.assertNotIn(marker, text)

    def test_an_accepted_url_path_is_recorded_on_the_refusal_row(self):
        # Q-E2 a: the provider's canonical check accepts it, so it is kept.
        payload, dispatched, record, _text = self.read(
            {"url_path": "synthetic-594-refused", "view": "bad\nview"},
            "hamcp594-real-accepted-url")
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(dispatched, 0)
        parameters = record["parameters"]
        self.assertEqual(parameters["validation"], "rejected")
        self.assertEqual(parameters["url_path"], "synthetic-594-refused")
        self.assertIsNone(parameters["view"])

    def test_a_rejected_url_path_is_none_and_never_copied(self):
        # #609 review r2 (594-R2-01) and Q-E2 a: a url_path the provider's
        # canonical check rejects is recorded as None; its text appears
        # nowhere in the audit record.
        marker = "Synthetic-594 URL-Marker"
        payload, dispatched, record, text = self.read(
            {"url_path": marker, "view": 0, "card_path": "/cards/0"},
            "hamcp594-real-noncanonical-url")
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertEqual(dispatched, 0)
        parameters = record["parameters"]
        self.assertEqual(parameters["validation"], "rejected")
        self.assertIn("url_path", parameters["argument_fields"])
        self.assertIn("url_path", parameters)
        self.assertIsNone(parameters["url_path"])
        self.assertEqual(parameters["view"], 0)
        self.assertEqual(parameters["card_path"], "/cards/0")
        self.assertNotIn(marker, text)


def tearDownModule():
    # HAMCP-726: create_application installs the process-wide known-secret set;
    # reset it so it does not reach another module in the same test process.
    from ha_mcp_engineering import secret_set as _hamcp726_secret_set

    _hamcp726_secret_set.reset()


if __name__ == "__main__":
    unittest.main()
