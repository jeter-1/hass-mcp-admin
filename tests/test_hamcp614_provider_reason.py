"""HAMCP-614 (E063, P5): Core's reason for a 400 reaches the caller, bounded.

A template render and an automation or script configuration POST that Core
rejects with HTTP 400 carry a closed, bounded, sanitized copy of Core's reason
(``provider_reason``). Core 2026.11.3 sends ``{"message"}``; 2026.12.0 adds an
``errors`` array on the automation and script routes. Every other route and
status keeps the details it had. The fixtures are synthetic.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BETA_DIR))

from tests import test_beta_v2 as beta  # noqa: E402
from tests import test_dev14_configuration_plans as plans  # noqa: E402
from tests import test_dev14_resource_adapters as adapters  # noqa: E402

from ha_mcp_engineering.clients import rest as rest_module  # noqa: E402
from ha_mcp_engineering.clients.paths import rest_path  # noqa: E402
from ha_mcp_engineering.clients.rest import (  # noqa: E402
    HomeAssistantRestClient,
    bounded_provider_reason,
    carried_provider_reason,
    provider_reason_route,
)
from ha_mcp_engineering.sanitization import marker_like_text  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AutomationNotFoundError,
    HomeAssistantApiError,
)
from ha_mcp_engineering.governance.resources import (  # noqa: E402
    ConfigurationMutationNotDispatchedError,
)
from ha_mcp_engineering.governance.service import AutomationGateway  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

PLANTED_TOKEN = "test-token"
PLANTED_ACCESS = beta.SECRET
UNAVAILABLE = {"reason_detail": "unavailable"}

# Core 2026.11.3: config/view.py post() sends the message only.
CORE_11_3 = {"message": "Message malformed: required key not provided @ data['actions']"}
# Core 2026.12.0: the automation and script views add ``errors``
# (ValidationErrorDict: message, path, code, translation_*, placeholders).
CORE_12_0 = {
    "message": "Message malformed: required key not provided @ data['actions'][0]['action']",
    "errors": [
        {
            "message": "required key not provided",
            "path": ["actions", 0, "action"],
            "code": "required_key",
            "translation_key": "required_key",
            "translation_domain": "homeassistant",
            "translation_placeholders": {"key": "action"},
        },
    ],
}


def body(value) -> str:
    return json.dumps(value)


class ReasonShapeTests(unittest.TestCase):
    def test_core_2026_11_3_message_only_body(self):
        self.assertEqual(bounded_provider_reason(body(CORE_11_3)), {"message": CORE_11_3["message"]})

    def test_core_2026_12_0_errors_array_keeps_only_the_closed_fields(self):
        reason = bounded_provider_reason(body(CORE_12_0))
        self.assertEqual(reason, {
            "message": CORE_12_0["message"],
            "errors": [{"message": "required key not provided",
                        "path": ["actions", 0, "action"], "code": "required_key"}],
        })
        text = json.dumps(reason)
        for dropped in ("translation_key", "translation_domain", "translation_placeholders",
                        "homeassistant"):
            self.assertNotIn(dropped, text)

    def test_a_template_error_message(self):
        reason = bounded_provider_reason(
            body({"message": "Error rendering template: UndefinedError: 'x' is undefined"}))
        self.assertEqual(reason, {"message": "Error rendering template: UndefinedError: 'x' is undefined"})

    def test_a_body_that_is_not_a_reason_is_unavailable(self):
        for raw in ("", "not json", "[1]", "null", '"text"', "{}", '{"message": 5}',
                    '{"message": ""}', '{"message": "   "}', '{"errors": []}',
                    '{"message": ["a"]}', "[" * 5000, None, 7, b"{}"):
            with self.subTest(raw=raw if not isinstance(raw, str) else raw[:20]):
                self.assertEqual(bounded_provider_reason(raw), UNAVAILABLE)

    def test_an_oversize_body_is_unavailable(self):
        limit = rest_module.PROVIDER_REASON_MAX_BODY_CHARS
        within = body({"message": "m" * (limit - 20)})
        self.assertLessEqual(len(within), limit)
        self.assertNotEqual(bounded_provider_reason(within), UNAVAILABLE)
        over = body({"message": "m" * limit})
        self.assertGreater(len(over), limit)
        self.assertEqual(bounded_provider_reason(over), UNAVAILABLE)

    def test_a_long_message_is_cut_at_the_bound(self):
        limit = rest_module.PROVIDER_REASON_MAX_TEXT_CHARS
        exact = bounded_provider_reason(body({"message": "a" * limit}))["message"]
        self.assertEqual(exact, "a" * limit)
        over = bounded_provider_reason(body({"message": "a" * (limit + 1)}))["message"]
        self.assertEqual(len(over), limit)
        self.assertTrue(over.endswith("..."))
        # The cut is not marker-like, so the plan-content screen keeps the text.
        self.assertFalse(marker_like_text(over))

    def test_whitespace_runs_collapse_to_one_line(self):
        reason = bounded_provider_reason(body({"message": "line one\n\n  line\ttwo\r\n"}))
        self.assertEqual(reason["message"], "line one line two")

    def test_at_most_five_errors_and_the_rest_are_counted(self):
        entries = [{"message": f"problem {i}", "path": ["a", i], "code": "c"} for i in range(7)]
        reason = bounded_provider_reason(body({"message": "m", "errors": entries}))
        self.assertEqual([e["message"] for e in reason["errors"]], [f"problem {i}" for i in range(5)])
        self.assertEqual(reason["errors_omitted"], 2)

    def test_malformed_error_entries_are_skipped_and_counted(self):
        entries = ["junk", 5, None, {"message": 5}, {"message": "kept"}, {"path": ["a"]}]
        reason = bounded_provider_reason(body({"message": "m", "errors": entries}))
        self.assertEqual(reason["errors"], [{"message": "kept"}])
        self.assertEqual(reason["errors_omitted"], 5)

    def test_errors_that_are_not_a_list_are_ignored(self):
        for errors in ({"message": "x"}, "text", 5, None, []):
            with self.subTest(errors=errors):
                self.assertEqual(
                    bounded_provider_reason(body({"message": "m", "errors": errors})), {"message": "m"})

    def test_path_is_bounded_and_typed(self):
        long_path = [f"k{i}" for i in range(12)]
        cut = bounded_provider_reason(body({"message": "m", "errors": [
            {"message": "e", "path": long_path}]}))["errors"][0]["path"]
        self.assertEqual(cut, [f"k{i}" for i in range(8)] + ["..."])
        exact = bounded_provider_reason(body({"message": "m", "errors": [
            {"message": "e", "path": long_path[:8]}]}))["errors"][0]["path"]
        self.assertEqual(exact, long_path[:8])
        segments = bounded_provider_reason(body({"message": "m", "errors": [{
            "message": "e", "path": ["a" * 100, True, None, {"x": 1}, [1], 2 ** 70, -3, 1.5]}]}))
        path = segments["errors"][0]["path"]
        self.assertEqual(len(path[0]), rest_module.PROVIDER_REASON_MAX_SEGMENT_CHARS)
        self.assertEqual(path[1:5], ["?", "?", "?", "?"])
        self.assertEqual(path[5:], ["?", -3, "?"])

    def test_a_path_that_is_not_a_list_is_left_out(self):
        for path in ("a.b", 5, {"a": 1}, None):
            with self.subTest(path=path):
                entry = bounded_provider_reason(body({"message": "m", "errors": [
                    {"message": "e", "path": path}]}))["errors"][0]
                self.assertEqual(entry, {"message": "e"})

    def test_code_is_kept_only_in_its_closed_form(self):
        for code, kept in (("required_key", True), ("a.b:c-d", True), ("c" * 64, True),
                           ("c" * 65, False), ("has space", False), ("x\ny", False),
                           ("", False), (5, False), (None, False), ("<script>", False)):
            with self.subTest(code=code):
                entry = bounded_provider_reason(body({"message": "m", "errors": [
                    {"message": "e", "code": code}]}))["errors"][0]
                self.assertEqual("code" in entry, kept)

    def test_a_secret_or_credential_shaped_code_is_dropped_not_carried(self):
        short_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJ4In0.c2lnbmF0dXJl"
        for secret_code in (PLANTED_ACCESS, PLANTED_TOKEN, short_jwt):
            with self.subTest(code=secret_code):
                reason = bounded_provider_reason(body({"message": "m", "errors": [
                    {"message": "e", "code": secret_code},
                    {"message": "f", "code": "required_key"}]}),
                    (PLANTED_TOKEN, PLANTED_ACCESS))
                text = json.dumps(reason)
                self.assertNotIn(secret_code, text)
                self.assertNotIn("code", reason["errors"][0])
                self.assertEqual(reason["errors"][1]["code"], "required_key")


class ReasonBoundConstantTests(unittest.TestCase):
    """The bounds are pinned as numbers, so a change to one is a reviewed change."""

    def test_the_bounds_are_the_reviewed_values(self):
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_BODY_CHARS, 16_384)
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_TEXT_CHARS, 256)
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_ERRORS, 5)
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_PATH_SEGMENTS, 8)
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_SEGMENT_CHARS, 64)
        self.assertEqual(rest_module.PROVIDER_REASON_MAX_CODE_CHARS, 64)
        self.assertEqual(rest_module.PROVIDER_REASON_STATUS, 400)


class ReasonSanitizingTests(unittest.TestCase):
    def reason(self, value, secrets=(PLANTED_TOKEN, PLANTED_ACCESS)):
        return bounded_provider_reason(body(value), secrets)

    def test_known_secrets_are_removed_from_every_text_field(self):
        for secret in (PLANTED_TOKEN, PLANTED_ACCESS):
            with self.subTest(secret=secret):
                reason = self.reason({
                    "message": f"Error rendering template: bad {secret} here",
                    "errors": [{"message": f"value {secret}", "path": [f"key_{secret}", 0],
                                "code": "c"}],
                })
                self.assertNotIn(secret, json.dumps(reason))
                self.assertIn("message", reason)

    def test_credential_shapes_are_redacted(self):
        reason = self.reason({"message": "Error rendering template: Bearer abcdefghijklmnop0123456789"
                              " and password=hunter22 and token: abcdef0123456789abcdef"})
        text = reason["message"]
        for leaked in ("abcdefghijklmnop0123456789", "hunter22", "abcdef0123456789abcdef"):
            self.assertNotIn(leaked, text)

    def test_a_secret_that_the_cut_would_split_is_removed_before_the_cut(self):
        padding = "x" * (rest_module.PROVIDER_REASON_MAX_TEXT_CHARS - 5)
        reason = self.reason({"message": f"{padding} {PLANTED_ACCESS}"})
        self.assertNotIn(PLANTED_ACCESS, reason["message"])
        self.assertNotIn(PLANTED_ACCESS[:10], reason["message"])

    def test_the_raw_body_is_never_carried(self):
        reason = self.reason({"message": "m", "extra": "SENTINEL_FIELD", "config": {"a": "SENTINEL_CONFIG"},
                              "errors": [{"message": "e", "input": "SENTINEL_INPUT"}]})
        text = json.dumps(reason)
        for sentinel in ("SENTINEL_FIELD", "SENTINEL_CONFIG", "SENTINEL_INPUT"):
            self.assertNotIn(sentinel, text)

    def test_a_sanitizer_that_does_not_return_text_withholds_the_field(self):
        marker = rest_module.SANITIZATION_FAILURE_MARKER

        class Result:
            value = {"not": "text"}
            failed_closed = True

        with patch.object(rest_module, "sanitize_untrusted_data", return_value=Result()):
            self.assertEqual(self.reason({"message": "m"}), {"message": marker})

    def test_marker_lookalike_text_is_not_trusted(self):
        reason = self.reason({"message": "x [REDACTED:token] y"})
        self.assertNotEqual(reason["message"], "x [REDACTED:token] y")


class CarriedReasonTests(unittest.TestCase):
    def test_a_valid_reason_round_trips(self):
        for source in (CORE_11_3, CORE_12_0):
            with self.subTest(source=source["message"]):
                reason = bounded_provider_reason(body(source))
                self.assertEqual(carried_provider_reason({"provider_reason": reason}),
                                 {"provider_reason": reason})

    def test_unavailable_round_trips(self):
        self.assertEqual(carried_provider_reason({"provider_reason": dict(UNAVAILABLE)}),
                         {"provider_reason": UNAVAILABLE})

    def test_nothing_is_carried_without_a_reason(self):
        for details in ({}, {"status": 400}, None, "x", {"provider_reason": "text"},
                        {"provider_reason": {}}, {"provider_reason": {"message": 5}},
                        {"provider_reason": {"message": "m" * 300}}):
            with self.subTest(details=details):
                self.assertEqual(carried_provider_reason(details), {})

    def test_only_the_closed_fields_cross_over(self):
        details = {"status": 400, "secret": "S", "provider_reason": {
            "message": "m", "raw": "R", "translation_key": "T",
            "errors": [{"message": "e", "path": ["a", 1], "code": "c", "translation_key": "T"},
                       {"message": 5}, "junk"],
            "errors_omitted": 2}}
        self.assertEqual(carried_provider_reason(details), {"provider_reason": {
            "message": "m", "errors": [{"message": "e", "path": ["a", 1], "code": "c"}],
            "errors_omitted": 2}})

    def test_at_most_five_carried_errors(self):
        details = {"provider_reason": {"message": "m", "errors": [
            {"message": f"e{i}"} for i in range(8)]}}
        carried = carried_provider_reason(details)["provider_reason"]["errors"]
        self.assertEqual([e["message"] for e in carried], [f"e{i}" for i in range(5)])

    def test_oversize_parts_are_dropped(self):
        details = {"provider_reason": {"message": "m", "errors": [
            {"message": "e" * 300}, {"message": "e", "path": ["a"] * 10},
            {"message": "e", "path": ["a" * 65]}, {"message": "e", "code": "c" * 65},
            {"message": "e", "path": [None]}]}}
        reason = carried_provider_reason(details)["provider_reason"]
        self.assertEqual(reason["errors"], [{"message": "e"}] * 4)

    def test_a_code_outside_the_grammar_or_a_bare_jwt_is_not_carried(self):
        # The rebuild re-applies the code check itself: a length-only copy
        # would pass a short secret-shaped or free-text code on to the receipt.
        short_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJ4In0.c2lnbmF0dXJl"
        for bad in (short_jwt, "has space", "<script>", "a/b", ""):
            with self.subTest(code=bad):
                details = {"provider_reason": {"message": "m", "errors": [
                    {"message": "e", "code": bad}]}}
                carried = carried_provider_reason(details)["provider_reason"]["errors"]
                self.assertEqual(carried, [{"message": "e"}])
        kept = {"provider_reason": {"message": "m", "errors": [
            {"message": "e", "code": "required_key"}]}}
        self.assertEqual(carried_provider_reason(kept)["provider_reason"]["errors"],
                         [{"message": "e", "code": "required_key"}])


class FakeResponse:
    def __init__(self, status, text):
        self.status = status
        self._text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._text


class FakeSessions:
    """Stands in for ``aiohttp.ClientSession``; answers each request with one reply."""

    def __init__(self, status, text):
        self.status = status
        self.text = text
        self.requests = []

    def __call__(self, *args, **kwargs):
        factory = self

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def request(self, method, url, **kwargs):
                factory.requests.append((method, url))
                return FakeResponse(factory.status, factory.text)

        return Session()


def real_client() -> HomeAssistantRestClient:
    return HomeAssistantRestClient(
        beta.beta_settings(str(Path(tempfile.gettempdir()) / "hamcp614.jsonl")))


class RouteAllowListTests(unittest.IsolatedAsyncioTestCase):
    async def post(self, status, text, method, path, **kwargs):
        sessions = FakeSessions(status, text)
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession", new=sessions):
            with self.assertRaises(Exception) as caught:
                await real_client().request(method, path, body={"a": 1}, **kwargs)
        self.assertEqual(len(sessions.requests), 1)
        return caught.exception

    async def test_the_template_route_carries_the_reason(self):
        error = await self.post(400, body({"message": "Error rendering template: bad"}),
                                "POST", rest_path("/template"), raw=True)
        self.assertEqual(error.details["provider_reason"], {"message": "Error rendering template: bad"})
        self.assertEqual(error.details["status"], 400)
        self.assertIs(error.details["provider_response_received"], True)

    async def test_the_automation_and_script_config_routes_carry_the_reason(self):
        for kind in ("automation", "script"):
            for core in (CORE_11_3, CORE_12_0):
                with self.subTest(kind=kind, shape=len(core)):
                    error = await self.post(
                        400, body(core), "POST", rest_path(f"/config/{kind}/config/{{}}", "item_1"))
                    self.assertEqual(error.details["provider_reason"],
                                     bounded_provider_reason(body(core)))

    async def test_a_malformed_body_is_unavailable_on_an_allowed_route(self):
        for text in ("<html>Bad Request</html>", "", "[]", '{"message": 5}'):
            with self.subTest(text=text):
                error = await self.post(400, text, "POST", rest_path("/template"), raw=True)
                self.assertEqual(error.details["provider_reason"], UNAVAILABLE)

    async def test_other_statuses_on_an_allowed_route_carry_no_reason(self):
        for status in (401, 403, 404, 405, 422, 429, 500, 502, 503, 302):
            with self.subTest(status=status):
                error = await self.post(status, body({"message": "SENTINEL"}),
                                        "POST", rest_path("/template"), raw=True)
                self.assertNotIn("provider_reason", error.details)
                self.assertNotIn("SENTINEL", json.dumps(error.details))

    async def test_other_routes_carry_no_reason_even_on_400(self):
        for method, path in (
            ("POST", rest_path("/config/scene/config/{}", "scene_1")),
            ("DELETE", rest_path("/config/automation/config/{}", "item_1")),
            ("GET", rest_path("/config/automation/config/{}", "item_1")),
            ("GET", rest_path("/states")),
            ("GET", rest_path("/config")),
            ("POST", rest_path("/services/notify/{}", "synthetic_target")),
            ("POST", rest_path("/config/core/check_config")),
        ):
            with self.subTest(method=method, path=str(path)):
                error = await self.post(400, body({"message": "SENTINEL"}), method, path)
                self.assertNotIn("provider_reason", error.details)
                self.assertNotIn("SENTINEL", json.dumps(error.details))

    async def test_a_404_keeps_its_own_error(self):
        error = await self.post(404, body({"message": "SENTINEL"}), "POST",
                                rest_path("/config/automation/config/{}", "missing"))
        self.assertIsInstance(error, AutomationNotFoundError)
        self.assertNotIsInstance(error, HomeAssistantApiError)
        self.assertNotIn("provider_reason", getattr(error, "details", None) or {})

    async def test_a_secret_planted_in_the_template_error_is_removed(self):
        text = body({"message": f"Error rendering template: {PLANTED_TOKEN} and {PLANTED_ACCESS}"})
        error = await self.post(400, text, "POST", rest_path("/template"), raw=True)
        serialized = json.dumps(error.details)
        self.assertNotIn(PLANTED_TOKEN, serialized)
        self.assertNotIn(PLANTED_ACCESS, serialized)

    async def test_a_secret_planted_in_a_config_error_path_is_removed(self):
        text = body({"message": "m", "errors": [{"message": f"bad {PLANTED_ACCESS}",
                                                  "path": ["actions", PLANTED_TOKEN]}]})
        error = await self.post(400, text, "POST", rest_path("/config/script/config/{}", "s1"))
        serialized = json.dumps(error.details)
        self.assertNotIn(PLANTED_TOKEN, serialized)
        self.assertNotIn(PLANTED_ACCESS, serialized)

    async def test_a_successful_template_render_is_unchanged(self):
        sessions = FakeSessions(200, "21.5")
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession", new=sessions):
            self.assertEqual(await real_client().request(
                "POST", rest_path("/template"), body={"template": "{{ 21.5 }}"}, raw=True), "21.5")

    def test_the_allow_list_is_exactly_the_three_reviewed_routes(self):
        for template in ("/template", "/config/automation/config/{}", "/config/script/config/{}"):
            with self.subTest(template=template):
                self.assertTrue(provider_reason_route("POST", SimpleNamespace(template=template), 400))
        for method, template, status in (
            ("POST", "/template", 401), ("POST", "/template", 500), ("GET", "/template", 400),
            ("POST", "/config/scene/config/{}", 400), ("DELETE", "/config/script/config/{}", 400),
        ):
            with self.subTest(method=method, template=template, status=status):
                self.assertFalse(provider_reason_route(
                    method, SimpleNamespace(template=template), status))


class ClientSecretsTests(unittest.IsolatedAsyncioTestCase):
    """The client reads its secrets tolerantly: a lane has no access secret."""

    async def post_with(self, settings, text):
        sessions = FakeSessions(400, text)
        with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession", new=sessions):
            with self.assertRaises(HomeAssistantApiError) as caught:
                await HomeAssistantRestClient(settings).request(
                    "POST", rest_path("/template"), body={"template": "x"}, raw=True)
        return caught.exception.details["provider_reason"]

    async def test_the_access_secret_is_removed_when_the_settings_have_one(self):
        settings = SimpleNamespace(api_url="http://core/api", ha_timeout_seconds=10, ha_token=PLANTED_TOKEN,
                                   access_secret=PLANTED_ACCESS)
        reason = await self.post_with(settings, body({
            "message": f"Error rendering template: {PLANTED_ACCESS} and {PLANTED_TOKEN}",
            "errors": [{"message": "e", "code": PLANTED_ACCESS}]}))
        self.assertNotIn(PLANTED_ACCESS, json.dumps(reason))
        self.assertNotIn(PLANTED_TOKEN, json.dumps(reason))
        self.assertIn("message", reason)

    async def test_settings_without_an_access_secret_still_give_the_reason(self):
        settings = SimpleNamespace(api_url="http://core/api", ha_timeout_seconds=10, ha_token=PLANTED_TOKEN)
        reason = await self.post_with(settings, body({
            "message": f"Error rendering template: {PLANTED_TOKEN} bad"}))
        self.assertNotIn(PLANTED_TOKEN, json.dumps(reason))
        self.assertTrue(reason["message"].startswith("Error rendering template:"))


class RenderTemplateReplyTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, status, text):
        sessions = FakeSessions(status, text)
        telemetry, token = begin_request("synthetic-hamcp614")
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch("ha_mcp_engineering.clients.rest.aiohttp.ClientSession", new=sessions), \
                    patch.object(compatibility, "REST_CLIENT", new=real_client()):
                return json.loads(await compatibility.render_template("{{ undefined_thing }}"))
        finally:
            end_request(token)

    async def test_the_caller_is_told_why_the_template_failed(self):
        reply = await self.reply(400, body({"message": "Error rendering template: UndefinedError: "
                                                       "'undefined_thing' is undefined"}))
        self.assertFalse(reply["success"])
        self.assertEqual(reply["details"]["status"], 400)
        self.assertEqual(
            reply["details"]["provider_reason"]["message"],
            "Error rendering template: UndefinedError: 'undefined_thing' is undefined")

    async def test_a_malformed_body_says_so_and_nothing_else(self):
        reply = await self.reply(400, "<html>Bad Request</html>")
        self.assertFalse(reply["success"])
        self.assertEqual(reply["details"]["provider_reason"], UNAVAILABLE)
        self.assertNotIn("Bad Request", json.dumps(reply))

    async def test_a_secret_in_the_reason_does_not_reach_the_reply(self):
        reply = await self.reply(400, body({"message": f"Error rendering template: {PLANTED_ACCESS}"}))
        self.assertNotIn(PLANTED_ACCESS, json.dumps(reply))
        self.assertNotIn(PLANTED_TOKEN, json.dumps(reply))


AUTOMATION_PATH = "/config/automation/config/hvac_guard"


def rejection(core=CORE_12_0, status=400):
    return HomeAssistantApiError(details={
        "status": status, "endpoint_category": "config/automation",
        "provider_response_received": True,
        "provider_reason": bounded_provider_reason(body(core)),
    })


class WriteRejectionAdoptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rest = adapters.FakeRestClient()
        self.websocket = adapters.FakeWebSocketClient()
        self.gateway = adapters.ConfigurationResourceGateway(self.rest, self.websocket)

    async def rejected(self, call):
        with self.assertRaises(ConfigurationMutationNotDispatchedError) as caught:
            await call
        return caught.exception

    async def test_the_configuration_gateway_carries_the_reason(self):
        for kind in ("automation", "script"):
            for core in (CORE_11_3, CORE_12_0):
                with self.subTest(kind=kind, shape=len(core)):
                    self.rest.responses[("POST", f"/config/{kind}/config/item_1")] = rejection(core)
                    config = copy.deepcopy(adapters.AUTOMATION) if kind == "automation" \
                        else copy.deepcopy(adapters.SCRIPT)
                    error = await self.rejected(self.gateway.update(kind, "item_1", config))
                    self.assertEqual(error.details["reason"], "configuration_write_rejected")
                    self.assertEqual(error.details["provider_status"], 400)
                    self.assertEqual(error.details["provider_reason"],
                                     bounded_provider_reason(body(core)))

    async def test_the_legacy_automation_gateway_carries_the_reason(self):
        gateway = AutomationGateway(self.rest)
        self.rest.responses[("POST", AUTOMATION_PATH)] = rejection()
        error = await self.rejected(gateway.write("hvac_guard", copy.deepcopy(adapters.AUTOMATION)))
        self.assertEqual(error.details["provider_reason"], bounded_provider_reason(body(CORE_12_0)))

    async def test_a_rejection_without_a_reason_is_unchanged(self):
        self.rest.responses[("POST", AUTOMATION_PATH)] = HomeAssistantApiError(
            details={"status": 400, "provider_response_received": True})
        error = await self.rejected(
            self.gateway.update("automation", "hvac_guard", copy.deepcopy(adapters.AUTOMATION)))
        self.assertNotIn("provider_reason", error.details)
        self.assertEqual(set(error.details), {"operation", "resource_id", "reason",
                                              "provider_status", "provider_response_received"})

    async def test_only_the_closed_reason_crosses_over(self):
        self.rest.responses[("POST", AUTOMATION_PATH)] = HomeAssistantApiError(details={
            "status": 400, "provider_response_received": True, "leak": "SENTINEL",
            "provider_reason": {"message": "m", "raw_body": "SENTINEL"}})
        error = await self.rejected(
            self.gateway.update("automation", "hvac_guard", copy.deepcopy(adapters.AUTOMATION)))
        self.assertEqual(error.details["provider_reason"], {"message": "m"})
        self.assertNotIn("SENTINEL", json.dumps(error.details))

    async def test_a_non_4xx_is_not_converted(self):
        original = rejection(status=500)
        self.rest.responses[("POST", AUTOMATION_PATH)] = original
        with self.assertRaises(HomeAssistantApiError) as caught:
            await self.gateway.update("automation", "hvac_guard", copy.deepcopy(adapters.AUTOMATION))
        self.assertIs(caught.exception, original)


class ReceiptTests(plans.ConfigurationPlanTestCase):
    async def test_the_apply_receipt_and_failure_information_show_the_reason(self):
        created = await self.create_hvac_plan()
        await self.approve(created)
        reason = bounded_provider_reason(body(CORE_12_0))
        self.gateway.fail_write_target = ("input_number", "input_number.hvac_target")
        self.gateway.fail_write_exception = ConfigurationMutationNotDispatchedError(details={
            "operation": "automation_configuration_write", "resource_id": "hvac_guard",
            "reason": "configuration_write_rejected", "provider_status": 400,
            "provider_response_received": True, "provider_reason": reason,
        })
        with self.assertRaises(plans.GovernanceError) as raised:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        operation = next(op for op in raised.exception.details["operations"]
                         if op["execution_receipt"].get("reason") == "configuration_write_rejected")
        self.assertEqual(operation["execution_receipt"]["write_result"], "provider_rejected")
        self.assertEqual(operation["execution_receipt"]["provider_reason"], reason)
        self.assertEqual(operation["failure_information"]["provider_reason"], reason)
        self.assertIs(operation["failure_information"]["mutation_dispatched"], False)
        stored = self.repository.get(created["plan_id"])
        self.assertEqual(
            next(op for op in stored.operations
                 if op.failure_information and op.failure_information.get("provider_reason"))
            .failure_information["provider_reason"], reason)

    async def test_a_cut_message_survives_the_receipt_and_the_stored_plan(self):
        created = await self.create_hvac_plan()
        await self.approve(created)
        reason = bounded_provider_reason(body({"message": "w" * 400}))
        self.assertEqual(len(reason["message"]),
                         rest_module.PROVIDER_REASON_MAX_TEXT_CHARS)
        self.gateway.fail_write_target = ("input_number", "input_number.hvac_target")
        self.gateway.fail_write_exception = ConfigurationMutationNotDispatchedError(details={
            "operation": "automation_configuration_write", "resource_id": "hvac_guard",
            "reason": "configuration_write_rejected", "provider_status": 400,
            "provider_response_received": True, "provider_reason": reason,
        })
        with self.assertRaises(plans.GovernanceError) as raised:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        operation = next(op for op in raised.exception.details["operations"]
                         if op["execution_receipt"].get("reason") == "configuration_write_rejected")
        self.assertEqual(operation["execution_receipt"]["provider_reason"], reason)
        stored = self.repository.get(created["plan_id"])
        self.assertEqual(
            next(op for op in stored.operations
                 if op.failure_information and op.failure_information.get("provider_reason"))
            .failure_information["provider_reason"], reason)

    async def test_a_receipt_without_a_reason_has_none(self):
        created = await self.create_hvac_plan()
        await self.approve(created)
        self.gateway.fail_write_target = ("input_number", "input_number.hvac_target")
        self.gateway.fail_write_exception = ConfigurationMutationNotDispatchedError(details={
            "operation": "automation_configuration_write", "resource_id": "hvac_guard",
            "reason": "configuration_write_rejected", "provider_status": 400,
            "provider_response_received": True,
        })
        with self.assertRaises(plans.GovernanceError) as raised:
            await self.service.apply(created["plan_id"], created["plan_hash"])
        for operation in raised.exception.details["operations"]:
            self.assertNotIn("provider_reason", operation["execution_receipt"])
            self.assertNotIn("provider_reason", operation.get("failure_information") or {})


class SiteClassTests(unittest.TestCase):
    """The reason is read in one place; no other REST call site parses a body."""

    def test_only_the_rest_client_parses_provider_reasons(self):
        package = BETA_DIR / "ha_mcp_engineering"
        users = set()
        for path in package.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "bounded_provider_reason":
                    users.add(path.relative_to(package).as_posix())
                if isinstance(node, ast.Attribute) and node.attr == "bounded_provider_reason":
                    users.add(path.relative_to(package).as_posix())
        self.assertEqual(users, {"clients/rest.py"})

    def test_the_adopting_sites_are_the_governed_writes_and_the_template_read(self):
        # HAMCP-646 (Codex r1 R683-05): ``render_template`` adopts the reason to screen Core's rejection.
        package = BETA_DIR / "ha_mcp_engineering"
        adopters = {
            path.relative_to(package).as_posix()
            for path in package.rglob("*.py")
            if "carried_provider_reason(" in path.read_text(encoding="utf-8")
            and path.name != "rest.py"
        }
        self.assertEqual(adopters, {
            "governance/service.py", "governance/resources.py", "tools/compatibility.py"})


if __name__ == "__main__":
    unittest.main()
