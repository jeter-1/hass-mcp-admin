"""HAMCP-646 (folds HAMCP-538): render_template passes through and redacts (RED until implemented).

Architect ruling under D26 (``~/handoffs/architect/HANDOFF.md:335``, which
reverses his earlier ruling 7; not Josh's words): a template that carries one
of the secret classes (access secret, HA token, and the upstream ha-mcp URL's
secret path segment, until 652 removes the upstream) is NOT refused. It
reaches Core as ``ha_eval_template`` sent it, and the reply is redacted: the
rendered text, the echoed template and any error text carry no raw value, and
the reply names the class that was redacted, never the value. A benign
template keeps the 2.13 envelope and gains the listeners. The values below are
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

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, HomeAssistantApiError, HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

PLANTED_ACCESS = "synthetic-646-access-secret-value"
PLANTED_TOKEN = "synthetic-646-ha-token-value"
PLANTED_ENDPOINT = "synthetic646endpointsecretsegment"
ENDPOINT_URL = f"https://synthetic-ha.invalid/{PLANTED_ENDPOINT}/mcp"
LISTENERS = {"all": False, "entities": ["sensor.synthetic"], "domains": [], "time": False}
# One table: class name -> planted value. The class names are proposals.
CLASSES = (("access_secret", PLANTED_ACCESS), ("ha_token", PLANTED_TOKEN),
           ("endpoint_secret", PLANTED_ENDPOINT))
ALL_VALUES = tuple(value for _cls, value in CLASSES)


def rejection(message):
    return HomeAssistantApiError(details={
        "status": 400, "method": "POST", "endpoint_category": "template",
        "provider_response_received": True,
        "provider_reason": {"message": message}})


class Screening(unittest.IsolatedAsyncioTestCase):
    async def render(self, template, core_text="ok", *, rest_error=None, listeners_error=None,
                     prior_error=None):
        rest = AsyncMock(return_value=core_text, side_effect=rest_error)
        read = AsyncMock(return_value={"result": core_text, "listeners": LISTENERS},
                         side_effect=listeners_error)
        telemetry, token = begin_request("synthetic-hamcp646")
        self.telemetry = telemetry
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        telemetry.error_code = prior_error
        try:
            with patch.object(compatibility, "rest", new=rest), \
                    patch.object(compatibility, "WEBSOCKET_CLIENT",
                                 new=type("Ws", (), {"read_template_render": read})()), \
                    patch.object(compatibility, "ACCESS_SECRET", PLANTED_ACCESS), \
                    patch.object(compatibility, "HA_TOKEN", PLANTED_TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=ENDPOINT_URL)):
                text = await compatibility.render_template(template)
        finally:
            end_request(token)
        return json.loads(text), text, rest, read

    async def test_a_benign_template_keeps_the_envelope_and_gains_listeners(self):
        reply, _, rest, read = await self.render("{{ 1 + 1 }}", core_text="2")
        self.assertEqual(reply["data"], {
            "success": True, "result": "2", "template": "{{ 1 + 1 }}", "listeners": LISTENERS})
        rest.assert_awaited_once()
        read.assert_awaited_once()

    async def test_an_input_carrying_a_secret_still_reaches_core_and_the_reply_names_the_class(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                template = f"{{{{ '{value}' }}}}"
                reply, text, rest, read = await self.render(template, core_text=value)
                # Passed through as ha_eval_template sent it: Core sees the template.
                rest.assert_awaited_once()
                self.assertEqual(rest.await_args.args[2], {"template": template})
                read.assert_awaited_once()
                self.assertNotIn(value, text)
                self.assertIs(reply["data"]["success"], True)
                self.assertEqual(reply["data"]["redaction"]["classes"], [cls])
                self.assertIs(reply["data"]["redaction"]["applied"], True)

    async def test_an_output_carrying_a_secret_is_redacted_and_the_class_named(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                reply, text, _rest, _read = await self.render(
                    "{{ states('sensor.synthetic') }}", core_text=f"prefix {value} suffix")
                self.assertNotIn(value, text)
                self.assertIn("prefix", reply["data"]["result"])
                self.assertIn("suffix", reply["data"]["result"])
                self.assertEqual(reply["data"]["redaction"]["classes"], [cls])

    async def test_every_class_in_one_reply_is_named_once_in_a_stable_order(self):
        reply, text, _rest, _read = await self.render(
            "{{ x }}", core_text=" ".join(ALL_VALUES * 2))
        for value in ALL_VALUES:
            self.assertNotIn(value, text)
        self.assertEqual(reply["data"]["redaction"]["classes"],
                         ["access_secret", "ha_token", "endpoint_secret"])

    async def test_the_endpoint_url_form_is_redacted_whole(self):
        reply, text, _rest, _read = await self.render("{{ x }}", core_text=ENDPOINT_URL)
        self.assertNotIn(PLANTED_ENDPOINT, text)
        self.assertEqual(reply["data"]["redaction"]["classes"], ["endpoint_secret"])

    async def test_a_rejection_that_echoes_a_secret_carries_no_raw_value(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                reply, text, _rest, read = await self.render(
                    f"{{{{ '{value}' }}}}", rest_error=rejection(f"TemplateSyntaxError near {value}"))
                self.assertIs(reply["success"], False)
                self.assertNotIn(value, text)
                self.assertEqual(reply["details"]["status"], 400)
                self.assertIn("TemplateSyntaxError near", reply["details"]["provider_reason"]["message"])
                read.assert_not_awaited()

    async def test_a_listener_failure_keeps_the_text_and_discloses_the_gap(self):
        reply, text, rest, _read = await self.render(
            "{{ 1 + 1 }}", core_text="2",
            listeners_error=HomeAssistantApiError(f"subscription failed near {PLANTED_TOKEN}"))
        rest.assert_awaited_once()
        self.assertEqual(reply["data"]["result"], "2")
        self.assertIsNone(reply["data"]["listeners"])
        self.assertEqual(reply["data"]["listeners_unavailable"], "home_assistant_api_error")
        for value in ALL_VALUES:
            self.assertNotIn(value, text)

    async def test_a_rejected_template_makes_no_listener_subscription(self):
        reply, _text, _rest, read = await self.render("{{ ", rest_error=rejection("TemplateSyntaxError"))
        self.assertIs(reply["success"], False)
        read.assert_not_awaited()

    async def test_every_listener_failure_class_keeps_the_text_and_names_its_code(self):
        for error, code in ((HomeAssistantApiError(), ErrorCode.HA_API_ERROR.value),
                            (HomeAssistantTimeoutError(), ErrorCode.HA_TIMEOUT.value),
                            (HomeAssistantUnavailableError(), ErrorCode.HA_UNAVAILABLE.value)):
            with self.subTest(code=code):
                reply, _text, _rest, _read = await self.render(
                    "{{ 1 + 1 }}", core_text="2", listeners_error=error)
                self.assertEqual(reply["data"]["result"], "2")
                self.assertIsNone(reply["data"]["listeners"])
                self.assertEqual(reply["data"]["listeners_unavailable"], code)

    async def test_a_listener_failure_leaves_the_request_error_code_as_it_was(self):
        async def failing(*_args, **_kwargs):
            # The real client records its own failure on the request; the text read succeeded.
            self.telemetry.error_code = ErrorCode.HA_TIMEOUT.value
            raise HomeAssistantTimeoutError()

        reply, _text, _rest, _read = await self.render(
            "{{ 1 + 1 }}", core_text="2", listeners_error=failing)
        self.assertIs(reply["data"]["success"], True)
        self.assertIsNone(self.telemetry.error_code)

    async def test_an_authorization_failure_on_the_listener_read_is_not_swallowed(self):
        reply, text, _rest, _read = await self.render(
            "{{ 1 + 1 }}", core_text="2", listeners_error=AuthorizationError())
        self.assertIs(reply["success"], False)
        self.assertEqual(reply["error_code"], ErrorCode.AUTHORIZATION_FAILURE.value)
        self.assertNotIn("listeners_unavailable", text)

    async def test_the_listeners_read_gets_the_template_exactly_as_the_text_read_did(self):
        template = "{{ states('sensor.synthetic') }} "
        _reply, _text, rest, read = await self.render(template)
        self.assertEqual(read.await_args.args, (template,))
        self.assertEqual(rest.await_args.args[2], {"template": template})

    async def test_a_listener_failure_restores_the_error_code_the_request_already_had(self):
        async def failing(*_args, **_kwargs):
            self.telemetry.error_code = ErrorCode.HA_TIMEOUT.value
            raise HomeAssistantTimeoutError()

        _reply, _text, _rest, _read = await self.render(
            "{{ 1 + 1 }}", core_text="2", listeners_error=failing, prior_error="synthetic_prior_code")
        self.assertEqual(self.telemetry.error_code, "synthetic_prior_code")


class RedactionHelper(unittest.TestCase):
    """``_redact_template_reply`` named directly: where a value hides and what the notice carries."""

    CLASSES = (("access_secret", (PLANTED_ACCESS,)), ("ha_token", (PLANTED_TOKEN,)),
               ("endpoint_secret", (PLANTED_ENDPOINT,)))

    def redact(self, value):
        return compatibility._redact_template_reply(value, self.CLASSES)

    def test_a_secret_hiding_in_a_key_a_list_a_tuple_or_a_nested_value_is_named(self):
        for name, value in {
            "mapping key": {PLANTED_TOKEN: "x"},
            "list item": {"listeners": {"entities": [PLANTED_TOKEN]}},
            "tuple item": {"listeners": (PLANTED_TOKEN,)},
            "nested key": {"outer": {"inner": [{PLANTED_TOKEN: 1}]}},
        }.items():
            with self.subTest(name):
                safe, notice = self.redact(value)
                self.assertNotIn(PLANTED_TOKEN, json.dumps(safe))
                self.assertEqual(notice["classes"], ["ha_token"])

    def test_secret_shaped_text_is_redacted_and_noticed_with_no_class_and_its_categories(self):
        safe, notice = self.redact({"result": "password: hunter2hunter2"})
        self.assertNotIn("hunter2hunter2", json.dumps(safe))
        self.assertEqual(notice["applied"], True)
        self.assertEqual(notice["classes"], [])
        self.assertEqual(notice["categories"], ["password"])

    def test_a_clean_reply_carries_no_notice(self):
        self.assertEqual(self.redact({"result": "ok", "listeners": None}),
                         ({"result": "ok", "listeners": None}, None))


if __name__ == "__main__":
    unittest.main()
