"""HAMCP-646 (folds HAMCP-538): render_template screens secrets (RED until implemented).

Architect ruling (peer, 2026-12-08): refuse a template that carries one of the
secret classes (access secret, HA token, and the upstream ha-mcp URL's secret
path segment, until 652 removes the upstream) on input, naming the class and never
the value, with no Core request made; redact the same classes from the rendered
output. A benign template keeps the 2.13 envelope. The values below are
synthetic and unmistakable. Nothing is contacted.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

PLANTED_ACCESS = "synthetic-646-access-secret-value"
PLANTED_TOKEN = "synthetic-646-ha-token-value"
PLANTED_ENDPOINT = "synthetic646endpointsecretsegment"
ENDPOINT_URL = f"https://synthetic-ha.invalid/{PLANTED_ENDPOINT}/mcp"
# One table: class name -> planted value. The class names are proposals.
CLASSES = (("access_secret", PLANTED_ACCESS), ("ha_token", PLANTED_TOKEN),
           ("endpoint_secret", PLANTED_ENDPOINT))


class Screening(unittest.IsolatedAsyncioTestCase):
    async def render(self, template, core_text="ok"):
        rest = AsyncMock(return_value=core_text)
        telemetry, token = begin_request("synthetic-hamcp646")
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch.object(compatibility, "rest", new=rest), \
                    patch.object(compatibility, "ACCESS_SECRET", PLANTED_ACCESS), \
                    patch.object(compatibility, "HA_TOKEN", PLANTED_TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=ENDPOINT_URL)):
                text = await compatibility.render_template(template)
        finally:
            end_request(token)
        return json.loads(text), text, rest

    async def test_a_benign_template_keeps_the_envelope(self):
        reply, _, rest = await self.render("{{ 1 + 1 }}", core_text="2")
        self.assertEqual(reply["data"], {"success": True, "result": "2", "template": "{{ 1 + 1 }}"})
        rest.assert_awaited_once()

    async def test_an_input_carrying_a_secret_is_refused_by_class_before_any_request(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                reply, text, rest = await self.render(f"{{{{ '{value}' }}}}")
                rest.assert_not_awaited()
                self.assertIs(reply.get("success", reply.get("data", {}).get("success")), False)
                self.assertIn(cls, text)
                self.assertNotIn(value, text)

    async def test_an_output_carrying_a_secret_is_redacted(self):
        for _cls, value in CLASSES:
            with self.subTest(value=value):
                reply, text, rest = await self.render("{{ states('sensor.synthetic') }}",
                                                      core_text=f"prefix {value} suffix")
                rest.assert_awaited_once()
                self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
