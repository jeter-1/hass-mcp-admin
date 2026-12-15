"""HAMCP-710 (B10): render_template's evaluation arguments and the admin-only condition test.

``variables``, ``timeout``, ``strict`` and ``report_errors`` render once over
Core's websocket ``render_template`` (Core 2026.12.2
``websocket_api/commands.py`` ``handle_render_template``); ``condition`` runs
Core's admin-only ``test_condition`` (``handle_test_condition``,
``require_admin``). A plain template keeps the REST render and the listener
read unchanged. Every new input and every new text (variables echoed in the
result, warnings, Core's error message, template_errors) is screened for the
known secret classes (HAMCP-646/538). The call's lease names every Core
command the tool sends for that argument shape. Loopback peer and mocks,
synthetic values only; nothing is contacted.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from aiohttp import web  # noqa: E402

from ha_mcp_engineering.clients.rest import PROVIDER_REASON_MAX_TEXT_CHARS  # noqa: E402
from ha_mcp_engineering.clients.websocket import (  # noqa: E402
    CONDITION_REFUSAL_MESSAGE, TEMPLATE_EVALUATE_FRAMES, TEMPLATE_REPORT_MESSAGES, TEMPLATE_REPORT_TEXT_CHARS,
    HomeAssistantWebSocketClient,
)
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError, ErrorCode, HomeAssistantApiError, HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission import profiles, routes, source  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.probe_profiles import CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.sanitization import REDACTION_MARKER  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from tests.test_hamcp591_system_health_transport import TOKEN, Peer  # noqa: E402

TEMPLATE = "{{ states('sensor.synthetic') }}"
VARIABLES = {"synthetic_value": 7}
LISTENERS = {"all": False, "entities": ["sensor.synthetic"], "domains": [], "time": False}
COMMAND = {"id": 1, "type": "render_template", "template": TEMPLATE, "timeout": 1.0, "report_errors": True}
UNSUBSCRIBE = {"id": 2, "type": "unsubscribe_events", "subscription": 1}
RESULT = {"id": 1, "type": "result", "success": True, "result": None}
VERDICT = {"id": 1, "type": "event", "event": {"result": "42", "listeners": LISTENERS}}


def warning(text="synthetic warning"):
    return {"id": 1, "type": "event", "event": {"error": text, "level": "WARNING"}}


def error_event(text="synthetic template error"):
    return {"id": 1, "type": "event", "event": {"error": text, "level": "ERROR"}}


def refused(code, message="synthetic refusal"):
    return {"id": 1, "type": "result", "success": False, "error": {"code": code, "message": message}}


PROFILE = "core.template_condition"
PINNED_FINGERPRINT = "sha256:3077216b78353946b38a48a7107b40a6292706244be43dcfc0440bc212dc3150"
CONDITION = {"condition": "template", "value_template": "{{ synthetic_value > 1 }}"}


def condition_reply(result):
    return {"id": 1, "type": "result", "success": True, "result": result}


def assert_whole_markers(case, message):
    """HAMCP-727: a cut reason keeps only whole markers; one that would cross the cut is dropped.

    R746-04: no "[" survives outside a whole marker (these messages hold none
    of their own), and a whole marker always survives the cut (R746-03).
    """
    case.assertNotIn("[", REDACTION_MARKER.sub("", message), message)
    case.assertIsNotNone(REDACTION_MARKER.search(message), message)
    case.assertLessEqual(len(message), PROVIDER_REASON_MAX_TEXT_CHARS)


def assert_flagged(case, payload):
    # A dropped flag fails this assertion, not a KeyError at the lookup.
    case.assertIn("report_truncated", payload)
    case.assertIs(payload["report_truncated"], True)


class Loopback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.peer = Peer()
        self.peer.frames = [RESULT, VERDICT]
        app = web.Application()

        async def route(request):
            return await self.peer.handler(request)
        app.router.add_get("/{path:.*}", route)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.client = HomeAssistantWebSocketClient(SimpleNamespace(
            websocket_url=f"ws://127.0.0.1:{port}/api/websocket", ha_token=TOKEN,
            ha_timeout_seconds=2.0))
        self.telemetry, self.token = begin_request()
        self.telemetry.core_dispatch_authorizer = lambda: True

    async def asyncTearDown(self):
        end_request(self.token)
        await self.runner.cleanup()

    async def evaluate(self, *, seconds=1.0, **kwargs):
        return await self.client.read_template_render(TEMPLATE, seconds=seconds, report=True, **kwargs)

    async def closed(self):
        await asyncio.wait_for(self.peer.done.wait(), 3)


class EvaluationRead(Loopback):

    async def test_variables_and_strict_are_sent_and_the_subscription_released(self):
        value = await self.evaluate(variables=VARIABLES, strict=True)
        self.assertEqual(value, {"outcome": "rendered", "result": "42", "listeners": LISTENERS,
                                 "warnings": []})
        await self.closed()
        self.assertEqual(self.peer.received,
                         [{**COMMAND, "variables": VARIABLES, "strict": True}, UNSUBSCRIBE])

    async def test_an_evaluation_without_arguments_sends_only_the_plain_fields(self):
        await self.evaluate()
        await self.closed()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE])

    async def test_the_plain_read_is_unchanged_and_refuses_the_evaluation_arguments(self):
        self.assertEqual(await self.client.read_template_render(TEMPLATE, seconds=1.0),
                         {"result": "42", "listeners": LISTENERS})
        await self.closed()
        self.assertEqual(self.peer.received, [COMMAND, UNSUBSCRIBE])
        self.peer.connections = 0
        for kwargs in ({"variables": VARIABLES}, {"strict": True}, {"seconds": 10.5}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    await self.client.read_template_render(TEMPLATE, **{"seconds": 1.0, **kwargs})
        self.assertEqual(self.peer.connections, 0)

    async def test_bad_evaluation_arguments_open_no_connection(self):
        cases = ({"seconds": 60.5}, {"seconds": 0}, {"variables": [1]}, {"strict": "true"},
                 {"report": 1})
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    await self.client.read_template_render(
                        TEMPLATE, **{"seconds": 1.0, "report": True, **kwargs})
        self.assertEqual(self.peer.connections, 0)

    async def test_warnings_before_and_after_the_result_are_carried_in_order(self):
        self.peer.frames = [warning("first"), RESULT, warning("second"), VERDICT]
        value = await self.evaluate()
        self.assertEqual(value["warnings"], ["first", "second"])
        self.assertNotIn("report_truncated", value)
        await self.closed()
        self.assertEqual(self.peer.received[-1], UNSUBSCRIBE)

    async def test_warnings_are_capped_in_count_and_carried_whole(self):
        self.peer.frames = [RESULT, *[warning(f"w{index}") for index in range(TEMPLATE_REPORT_MESSAGES + 3)],
                            VERDICT]
        value = await self.evaluate()
        self.assertEqual(value["warnings"], [f"w{index}" for index in range(TEMPLATE_REPORT_MESSAGES)])
        assert_flagged(self, value)
        self.peer.done.clear()
        # R714-01: the tool cuts each message, after screening it whole.
        self.peer.frames = [RESULT, warning("x" * (TEMPLATE_REPORT_TEXT_CHARS + 5)), VERDICT]
        value = await self.evaluate()
        self.assertEqual(value["warnings"], ["x" * (TEMPLATE_REPORT_TEXT_CHARS + 5)])
        self.assertNotIn("report_truncated", value)
        self.peer.done.clear()
        self.peer.frames = [RESULT, warning("x" * (TEMPLATE_REPORT_TEXT_CHARS + 5)),
                            error_event("y" * (TEMPLATE_REPORT_TEXT_CHARS + 5))]
        value = await self.evaluate()
        self.assertEqual(value["error"], "y" * (TEMPLATE_REPORT_TEXT_CHARS + 5))
        self.assertNotIn("report_truncated", value)

    async def test_an_error_after_the_result_is_a_template_error_and_still_released(self):
        self.peer.frames = [RESULT, warning(), error_event("synthetic undefined")]
        value = await self.evaluate()
        self.assertEqual(value, {"outcome": "template_error", "error": "synthetic undefined",
                                 "warnings": ["synthetic warning"]})
        await self.closed()
        self.assertEqual(self.peer.received[-1], UNSUBSCRIBE)

    async def test_an_error_before_the_result_is_a_template_error_and_the_late_result_released(self):
        # Core's tracker logs a setup render failure before it sends the result.
        self.peer.frames = [error_event("synthetic setup error"), RESULT, VERDICT]
        value = await self.evaluate()
        self.assertEqual(value["outcome"], "template_error")
        self.assertEqual(value["error"], "synthetic setup error")
        await self.closed()
        self.assertEqual(self.peer.received[-1], UNSUBSCRIBE)

    async def test_a_refused_render_is_classified_and_sends_no_unsubscribe(self):
        cases = {
            "template_error": ("synthetic syntax error", "template_error"),
            "timeout": ("Exceeded maximum execution time of 1.0s", "execution_timeout"),
        }
        for name, (message, outcome) in cases.items():
            with self.subTest(name):
                self.peer.done.clear()
                self.peer.received.clear()
                self.peer.frames = [refused("template_error", message)]
                value = await self.evaluate()
                self.assertEqual(value, {"outcome": outcome, "error": message, "warnings": []})
                await self.closed()
                self.assertEqual(self.peer.received, [COMMAND])

    async def test_other_refusals_stay_errors(self):
        self.peer.frames = [refused("unauthorized")]
        with self.assertRaises(AuthorizationError):
            await self.evaluate()
        await self.closed()
        self.peer.done.clear()
        self.peer.frames = [refused("unknown_error")]
        with self.assertRaises(HomeAssistantApiError):
            await self.evaluate()

    async def test_the_plain_read_still_refuses_core_error_text(self):
        for frames in ([RESULT, error_event()], [refused("template_error")], [error_event(), RESULT]):
            with self.subTest(frames=frames):
                self.peer.done.clear()
                self.peer.frames = frames
                with self.assertRaises(HomeAssistantApiError):
                    await self.client.read_template_render(TEMPLATE, seconds=1.0)

    async def test_the_evaluation_frame_cap_holds(self):
        self.peer.frames = [RESULT, *([warning()] * (TEMPLATE_EVALUATE_FRAMES * 2))]
        with self.assertRaises(HomeAssistantApiError):
            await self.evaluate()


class ConditionRead(Loopback):

    async def test_the_command_carries_exactly_the_condition_and_variables(self):
        self.peer.frames = [condition_reply({"result": True})]
        value = await self.client.read_condition_test(CONDITION, variables=VARIABLES)
        self.assertEqual(value, {"result": True, "template_errors": []})
        await self.closed()
        self.assertEqual(self.peer.received, [
            {"id": 1, "type": "test_condition", "condition": CONDITION, "variables": VARIABLES}])
        self.peer.done.clear()
        self.peer.received.clear()
        await self.client.read_condition_test([CONDITION])
        await self.closed()
        self.assertEqual(self.peer.received, [{"id": 1, "type": "test_condition", "condition": [CONDITION]}])

    async def test_template_errors_are_capped_in_count_and_carried_whole(self):
        # R714-01: the tool cuts each message, after screening it whole.
        errors = ["e" * (TEMPLATE_REPORT_TEXT_CHARS + 1), *[f"e{index}" for index in range(TEMPLATE_REPORT_MESSAGES)]]
        self.peer.frames = [condition_reply({"result": False, "template_errors": errors})]
        value = await self.client.read_condition_test(CONDITION)
        self.assertIs(value["result"], False)
        self.assertEqual(value["template_errors"], errors[:TEMPLATE_REPORT_MESSAGES])
        assert_flagged(self, value)
        self.peer.done.clear()
        self.peer.frames = [condition_reply({"result": False, "template_errors": errors[:1]})]
        value = await self.client.read_condition_test(CONDITION)
        self.assertEqual(value, {"result": False, "template_errors": errors[:1]})

    async def test_a_reply_outside_the_contract_is_refused(self):
        for result in ({"result": "true"}, {"result": True, "extra": 1}, {"result": True, "template_errors": "x"},
                       {"result": True, "template_errors": [1]}, ["result"], None, {}):
            with self.subTest(result=result):
                self.peer.done.clear()
                self.peer.frames = [condition_reply(result)]
                with self.assertRaises(HomeAssistantApiError):
                    await self.client.read_condition_test(CONDITION)

    async def test_a_non_admin_token_is_an_authorization_error_after_the_call(self):
        self.peer.frames = [refused("unauthorized", "Unauthorized")]
        with self.assertRaises(AuthorizationError) as caught:
            await self.client.read_condition_test(CONDITION)
        self.assertIs(caught.exception.call_not_sent, False)
        self.assertIs(caught.exception.details["provider_response_received"], True)

    async def test_core_refusals_carry_the_code_and_hold_the_message_outside_the_details(self):
        # R714-01: the message is held whole for the tool to screen, never cut here.
        for code in ("invalid_format", "home_assistant_error", "unknown_command"):
            with self.subTest(code=code):
                self.peer.done.clear()
                message = f"synthetic {code} near {TOKEN} " + "m" * 400
                self.peer.frames = [refused(code, message)]
                with self.assertRaises(HomeAssistantApiError) as caught:
                    await self.client.read_condition_test(CONDITION)
                details = caught.exception.details
                self.assertEqual(details["provider_error_code"], code)
                self.assertNotIn("provider_reason", details)
                self.assertNotIn(TOKEN, json.dumps(details))
                self.assertEqual(getattr(caught.exception, CONDITION_REFUSAL_MESSAGE), message)

    async def test_another_code_carries_neither_code_nor_message(self):
        self.peer.frames = [refused("unknown_error", "synthetic secret text")]
        with self.assertRaises(HomeAssistantApiError) as caught:
            await self.client.read_condition_test(CONDITION)
        self.assertNotIn("provider_error_code", caught.exception.details)
        self.assertNotIn("provider_reason", caught.exception.details)

    async def test_the_reason_is_carried_only_for_the_condition_command(self):
        self.peer.frames = [refused("invalid_format", "synthetic message")]
        with self.assertRaises(HomeAssistantApiError) as caught:
            await self.client.command({"type": "config/entity_registry/list"})
        self.assertNotIn("provider_reason", caught.exception.details)
        self.assertNotIn("provider_error_code", caught.exception.details)

    async def test_an_unauthorized_dispatch_opens_no_connection(self):
        self.telemetry.core_dispatch_authorizer = lambda: False
        with self.assertRaises(HomeAssistantUnavailableError):
            await self.client.read_condition_test(CONDITION)
        self.assertEqual(self.peer.connections, 0)


PLANTED_ACCESS = "synthetic-710-access-secret-value"
PLANTED_TOKEN = "synthetic-710-ha-token-value"
PLANTED_ENDPOINT = "synthetic710endpointsecretsegment"
ENDPOINT_URL = f"https://synthetic-ha.invalid/{PLANTED_ENDPOINT}/mcp"
CLASSES = (("access_secret", PLANTED_ACCESS), ("ha_token", PLANTED_TOKEN),
           ("endpoint_secret", PLANTED_ENDPOINT))


class Tool(unittest.IsolatedAsyncioTestCase):
    """The registered tool, with the transport mocked at the client methods."""

    async def call(self, *, render=None, tested=None, rest_text="ok", **arguments):
        rest = AsyncMock(return_value=rest_text)
        read = AsyncMock(side_effect=render if isinstance(render, BaseException) else None,
                         return_value=render or {"result": rest_text, "listeners": LISTENERS})
        test = AsyncMock(side_effect=tested if isinstance(tested, BaseException) else None,
                         return_value=tested or {"result": True, "template_errors": []})
        client = type("Ws", (), {"read_template_render": read, "read_condition_test": test})()
        telemetry, token = begin_request("synthetic-hamcp710")
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch.object(compatibility, "rest", new=rest), \
                    patch.object(compatibility, "WEBSOCKET_CLIENT", new=client), \
                    patch.object(compatibility, "ACCESS_SECRET", PLANTED_ACCESS), \
                    patch.object(compatibility, "HA_TOKEN", PLANTED_TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=ENDPOINT_URL)):
                text = await compatibility.render_template(**arguments)
        finally:
            end_request(token)
        return json.loads(text), text, rest, read, test

    @staticmethod
    def rendered(result="42", warnings=(), **extra):
        return {"outcome": "rendered", "result": result, "listeners": LISTENERS,
                "warnings": list(warnings), **extra}

    async def test_a_plain_template_keeps_the_rest_render_and_the_listener_read(self):
        reply, _, rest, read, test = await self.call(template=TEMPLATE, rest_text="2")
        self.assertEqual(reply["data"], {"success": True, "result": "2", "template": TEMPLATE,
                                         "listeners": LISTENERS})
        rest.assert_awaited_once()
        self.assertEqual(rest.await_args.args[2], {"template": TEMPLATE})
        self.assertEqual(read.await_args.args, (TEMPLATE,))
        self.assertEqual(read.await_args.kwargs, {})
        test.assert_not_awaited()
        for falsy in ({"strict": False}, {"report_errors": False}, {"strict": False, "report_errors": False}):
            with self.subTest(falsy=falsy):
                _reply, _, rest, read, _test = await self.call(template=TEMPLATE, **falsy)
                rest.assert_awaited_once()
                self.assertEqual(read.await_args.kwargs, {})

    async def test_an_evaluation_renders_once_over_the_websocket_with_the_arguments(self):
        reply, _, rest, read, _test = await self.call(
            template=TEMPLATE, variables=VARIABLES, timeout=30, strict=True, render=self.rendered())
        rest.assert_not_awaited()
        self.assertEqual(read.await_args.args, (TEMPLATE,))
        self.assertEqual(read.await_args.kwargs, {"seconds": 30.0, "variables": VARIABLES,
                                                  "strict": True, "report": True})
        self.assertEqual(reply["data"], {"success": True, "result": "42", "template": TEMPLATE,
                                         "listeners": LISTENERS})

    async def test_any_one_evaluation_argument_takes_the_websocket_render(self):
        for arguments in ({"variables": {}}, {"timeout": 5}, {"strict": True}, {"report_errors": True}):
            with self.subTest(arguments=arguments):
                _reply, _, rest, read, _test = await self.call(template=TEMPLATE, render=self.rendered(),
                                                               **arguments)
                rest.assert_not_awaited()
                self.assertIs(read.await_args.kwargs["report"], True)

    async def test_the_timeout_defaults_to_three_seconds(self):
        _reply, _, _rest, read, _test = await self.call(template=TEMPLATE, variables=VARIABLES,
                                                        render=self.rendered())
        self.assertEqual(read.await_args.kwargs["seconds"], 3.0)
        self.assertIs(read.await_args.kwargs["strict"], False)

    async def test_report_errors_adds_the_warnings(self):
        reply, *_ = await self.call(template=TEMPLATE, report_errors=True,
                                    render=self.rendered(warnings=["synthetic warning"], report_truncated=True))
        self.assertEqual(reply["data"]["warnings"], ["synthetic warning"])
        assert_flagged(self, reply["data"])
        reply, *_ = await self.call(template=TEMPLATE, strict=True,
                                    render=self.rendered(warnings=["synthetic warning"]))
        self.assertNotIn("warnings", reply["data"])

    async def test_a_failed_render_is_a_classified_api_error(self):
        for outcome, reason in (("template_error", "template_error"),
                                ("execution_timeout", "template_execution_timeout")):
            failed = {"outcome": outcome, "error": "synthetic failure", "warnings": ["synthetic warning"]}
            with self.subTest(outcome=outcome, report_errors=True):
                reply, *_ = await self.call(template=TEMPLATE, report_errors=True, render=failed)
                self.assertIs(reply["success"], False)
                self.assertEqual(reply["error_code"], ErrorCode.HA_API_ERROR.value)
                self.assertEqual(reply["details"]["reason"], reason)
                self.assertEqual(reply["details"]["provider_reason"], {"message": "synthetic failure"})
                self.assertEqual(reply["details"]["template_warnings"], ["synthetic warning"])
                self.assertEqual(reply["details"]["endpoint_category"], "render_template")
            with self.subTest(outcome=outcome, report_errors=False):
                reply, *_ = await self.call(template=TEMPLATE, strict=True, render=failed)
                self.assertEqual(reply["details"]["reason"], reason)
                self.assertNotIn("provider_reason", reply["details"])
                self.assertNotIn("template_warnings", reply["details"])

    async def test_secrets_in_variables_results_warnings_and_errors_are_redacted_and_named(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls, path="rendered"):
                reply, text, _rest, read, _test = await self.call(
                    template="{{ synthetic }}", variables={"synthetic": value}, report_errors=True,
                    render=self.rendered(result=f"prefix {value}", warnings=[f"warn {value}"]))
                # The variables reach Core as given.
                self.assertEqual(read.await_args.kwargs["variables"], {"synthetic": value})
                self.assertNotIn(value, text)
                self.assertEqual(reply["data"]["redaction"]["classes"], [cls])
                self.assertIn("prefix", reply["data"]["result"])
            with self.subTest(cls=cls, path="failed"):
                reply, text, *_ = await self.call(
                    template="{{ synthetic }}", variables={"synthetic": value}, report_errors=True,
                    render={"outcome": "template_error", "error": f"near {value}",
                            "warnings": [f"warn {value}"]})
                self.assertNotIn(value, text)
                self.assertIn("near", reply["details"]["provider_reason"]["message"])
                self.assertIn(cls, reply["details"]["redaction"]["classes"])

    async def test_a_secret_across_the_reason_cut_is_screened_before_the_cut(self):
        # Core's message is cut to the reason limit; a secret that crosses the
        # cut must be screened first, or its prefix leaves where no later
        # pass can match the whole value.
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                lead = "x" * (256 - len(value) // 2)
                reply, text, *_ = await self.call(
                    template="{{ synthetic }}", report_errors=True,
                    render={"outcome": "template_error", "error": f"{lead}{value} tail"})
                # What a cut before screening would keep: the secret's first
                # half, less the cut marker.
                self.assertNotIn(value[:len(value) // 2 - 3], text)
                message = reply["details"]["provider_reason"]["message"]
                assert_whole_markers(self, message)
                # The marker crosses the cut, so it ends the reply whole (R746-04).
                marker = "[REDACTED:token]"
                self.assertEqual(message, lead[:256 - 3 - len(marker)] + marker + "...")

    async def test_the_condition_test_returns_its_result_and_warnings(self):
        reply, _, rest, read, test = await self.call(condition=CONDITION, variables=VARIABLES)
        rest.assert_not_awaited()
        read.assert_not_awaited()
        self.assertEqual(test.await_args.args, (CONDITION,))
        self.assertEqual(test.await_args.kwargs, {"variables": VARIABLES})
        self.assertEqual(reply["data"], {"success": True, "condition_result": True, "warnings": []})

    async def test_condition_template_errors_are_screened(self):
        for cls, value in CLASSES:
            with self.subTest(cls=cls):
                reply, text, *_ = await self.call_condition(
                    {"result": False, "template_errors": [f"undefined near {value}"]})
                self.assertNotIn(value, text)
                self.assertIs(reply["data"]["condition_result"], False)
                self.assertEqual(reply["data"]["redaction"]["classes"], [cls])

    async def call_condition(self, result):
        rest = AsyncMock()
        test = AsyncMock(return_value=result)
        client = type("Ws", (), {"read_template_render": AsyncMock(), "read_condition_test": test})()
        telemetry, token = begin_request("synthetic-hamcp710")
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch.object(compatibility, "rest", new=rest), \
                    patch.object(compatibility, "WEBSOCKET_CLIENT", new=client), \
                    patch.object(compatibility, "ACCESS_SECRET", PLANTED_ACCESS), \
                    patch.object(compatibility, "HA_TOKEN", PLANTED_TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=ENDPOINT_URL)):
                text = await compatibility.render_template(condition=CONDITION)
        finally:
            end_request(token)
        return json.loads(text), text

    async def test_a_non_admin_token_is_refused_with_a_classified_reason(self):
        refusal = AuthorizationError(details={"method": "WEBSOCKET", "endpoint_category": "test_condition",
                                              "provider_response_received": True})
        reply, *_ = await self._condition_failure(refusal)
        self.assertEqual(reply["error_code"], ErrorCode.AUTHORIZATION_FAILURE.value)
        self.assertEqual(reply["details"]["reason"], "condition_test_admin_required")
        self.assertEqual(reply["details"]["endpoint_category"], "test_condition")

    async def test_an_authorization_failure_before_the_call_is_not_called_admin_required(self):
        refusal = AuthorizationError(details={"method": "WEBSOCKET", "endpoint_category": "test_condition"},
                                     call_not_sent=True)
        reply, *_ = await self._condition_failure(refusal)
        self.assertEqual(reply["error_code"], ErrorCode.AUTHORIZATION_FAILURE.value)
        self.assertNotIn("reason", reply["details"])

    async def test_core_refusals_are_classified_and_screened(self):
        for code, reason in (("invalid_format", "condition_invalid"), ("home_assistant_error", "condition_failed"),
                             ("unknown_command", "condition_test_unavailable")):
            for cls, value in CLASSES:
                with self.subTest(code=code, cls=cls):
                    refusal = HomeAssistantApiError(details={
                        "method": "WEBSOCKET", "endpoint_category": "test_condition",
                        "provider_response_received": True, "provider_error_code": code})
                    setattr(refusal, CONDITION_REFUSAL_MESSAGE, f"synthetic near {value}")
                    reply, text = await self._condition_failure(refusal)
                    self.assertEqual(reply["details"]["reason"], reason)
                    self.assertEqual(reply["details"]["provider_error_code"], code)
                    self.assertNotIn(value, text)
                    self.assertIn("synthetic near", reply["details"]["provider_reason"]["message"])
                    self.assertEqual(reply["details"]["redaction"]["classes"], [cls])

    async def test_another_api_error_passes_unclassified(self):
        reply, _ = await self._condition_failure(HomeAssistantApiError(details={"method": "WEBSOCKET"}))
        self.assertEqual(reply["error_code"], ErrorCode.HA_API_ERROR.value)
        self.assertNotIn("reason", reply["details"])

    async def _condition_failure(self, error):
        client = type("Ws", (), {"read_template_render": AsyncMock(),
                                 "read_condition_test": AsyncMock(side_effect=error)})()
        telemetry, token = begin_request("synthetic-hamcp710")
        telemetry.core_dispatch_authorizer = lambda: True
        try:
            with patch.object(compatibility, "rest", new=AsyncMock()), \
                    patch.object(compatibility, "WEBSOCKET_CLIENT", new=client), \
                    patch.object(compatibility, "ACCESS_SECRET", PLANTED_ACCESS), \
                    patch.object(compatibility, "HA_TOKEN", PLANTED_TOKEN), \
                    patch.object(compatibility, "SETTINGS", dataclasses.replace(
                        compatibility.SETTINGS, upstream_dashboard_mcp_url=ENDPOINT_URL)):
                text = await compatibility.render_template(condition=CONDITION)
        finally:
            end_request(token)
        return json.loads(text), text

    async def test_invalid_argument_shapes_are_refused_and_send_nothing(self):
        cases = (
            {},
            {"template": TEMPLATE, "condition": CONDITION},
            {"condition": CONDITION, "timeout": 5},
            {"condition": CONDITION, "strict": True},
            {"condition": CONDITION, "report_errors": True},
            {"condition": "condition: state"},
            {"condition": CONDITION, "variables": ["x"]},
            {"template": 1},
            {"template": TEMPLATE, "timeout": "5"},
            {"template": TEMPLATE, "timeout": 0},
            {"template": TEMPLATE, "timeout": 61},
            {"template": TEMPLATE, "timeout": True},
            {"template": TEMPLATE, "timeout": 5.5},
            {"template": TEMPLATE, "strict": "true"},
            {"template": TEMPLATE, "report_errors": 1},
            {"template": TEMPLATE, "variables": "x=1"},
            {"template": TEMPLATE, "variables": {"x": float("nan")}},
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):
                reply, _, rest, read, test = await self.call(**arguments)
                self.assertIs(reply["success"], False, reply)
                self.assertEqual(reply["error_code"], ErrorCode.INVALID_REQUEST.value)
                rest.assert_not_awaited()
                read.assert_not_awaited()
                test.assert_not_awaited()

    async def test_oversized_variables_or_condition_are_refused_by_size(self):
        large = {"x": "y" * compatibility.TEMPLATE_ARGUMENT_MAX_CHARS}
        for arguments in ({"template": TEMPLATE, "variables": large},
                          {"condition": {"condition": "template", "value_template": large["x"]}}):
            with self.subTest(arguments=list(arguments)):
                reply, _, rest, read, test = await self.call(**arguments)
                self.assertEqual(reply["details"]["reason"], "argument_too_large")
                read.assert_not_awaited()
                test.assert_not_awaited()

    def test_the_description_says_the_condition_test_is_admin_only(self):
        tool = compatibility.mcp._tool_manager.get_tool("render_template")
        self.assertIn("ADMIN ONLY", tool.description)
        self.assertIn("condition_test_admin_required", tool.description)
        self.assertEqual(tool.parameters["properties"]["strict"],
                         {"default": False, "title": "Strict", "type": "boolean"})
        self.assertNotIn("required", tool.parameters)


# Every Core command or REST path render_template sends, and the attested
# profile that covers it (profiles.py). A command missing here fails the lease test.
COMMAND_PROFILES = {
    ("POST", "/template"): "core.template_semantics",
    ("WEBSOCKET", "render_template"): "core.template_semantics",
    ("WEBSOCKET", "unsubscribe_events"): "core.template_semantics",
    ("WEBSOCKET", "test_condition"): "core.template_condition",
}


class Lease(Loopback):
    """Each argument shape sends only commands its lease (static_tool_requirements) covers."""

    SHAPES = {
        "plain": ({"template": TEMPLATE}, [RESULT, VERDICT]),
        "evaluation": ({"template": TEMPLATE, "variables": VARIABLES, "strict": True, "timeout": 1,
                        "report_errors": True}, [RESULT, VERDICT]),
        "condition": ({"condition": CONDITION, "variables": VARIABLES}, [condition_reply({"result": True})]),
    }

    async def sent(self, arguments, frames):
        self.peer.frames = frames
        self.peer.received.clear()
        self.peer.done.clear()
        paths = []

        async def rest(method, path, body=None, raw=False):
            paths.append((method, str(path)))
            return "42"
        with patch.object(compatibility, "rest", new=rest), \
                patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.client):
            reply = json.loads(await compatibility.render_template(**arguments))
        self.assertIs(reply["success"], True, reply)
        return [*paths, *(("WEBSOCKET", frame["type"]) for frame in self.peer.received)]

    async def test_every_sent_command_is_inside_the_calls_lease(self):
        for name, (arguments, frames) in self.SHAPES.items():
            with self.subTest(name):
                lease = set(static_tool_requirements("render_template", dict(arguments)))
                sent = await self.sent(arguments, frames)
                self.assertTrue(sent)
                for command in sent:
                    self.assertIn(command, COMMAND_PROFILES)
                    self.assertIn(COMMAND_PROFILES[command], lease, command)

    async def test_only_the_condition_shape_leases_the_condition_profile(self):
        for name, (arguments, _frames) in self.SHAPES.items():
            with self.subTest(name):
                lease = set(static_tool_requirements("render_template", dict(arguments)))
                self.assertIn("core.template_semantics", lease)
                self.assertEqual("core.template_condition" in lease, name == "condition")
        self.assertEqual(set(static_tool_requirements("render_template", {"template": TEMPLATE,
                                                                          "condition": None})),
                         {"core.template_semantics"})


# R714-01: secrets placed so Core's text crosses a cut. Distinct prefixes, so
# a leaked leading slice is never confused with other synthetic text.
CUT_ACCESS = "kq3v-access-710-secret-straddle"
CUT_TOKEN = "mw8p-token-710-secret-straddle"
CUT_ENDPOINT = "zr5tendpoint710secretstraddle"
CUT_CLASSES = (("access_secret", CUT_ACCESS), ("ha_token", CUT_TOKEN), ("endpoint_secret", CUT_ENDPOINT))
PATTERN_ONLY = "uq9zpatternonly710value"  # known to no class; the shared rules withhold it


class SecretAcrossTheCut(Loopback):
    """R714-01: the real websocket client and the registered tool together.

    Core's warning, error, template_errors and refusal text is screened for
    every known secret class whole, and only then cut, so a secret that
    crosses ``TEMPLATE_REPORT_TEXT_CHARS`` or ``PROVIDER_REASON_MAX_TEXT_CHARS``
    leaves no leading slice. A secret inside the window is still redacted.
    """

    async def tool(self, frames, **arguments):
        self.peer.frames = frames
        self.peer.received.clear()
        self.peer.done.clear()
        endpoint = f"https://synthetic-ha.invalid/{CUT_ENDPOINT}/mcp"
        with patch.object(compatibility, "rest", new=AsyncMock(return_value="unused")), \
                patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.client), \
                patch.object(compatibility, "ACCESS_SECRET", CUT_ACCESS), \
                patch.object(compatibility, "HA_TOKEN", CUT_TOKEN), \
                patch.object(compatibility, "SETTINGS", dataclasses.replace(
                    compatibility.SETTINGS, upstream_dashboard_mcp_url=endpoint)):
            text = await compatibility.render_template(**arguments)
        return json.loads(text), text

    @staticmethod
    def across(value, cut, lead="w"):
        # The secret starts 16 characters before the cut.
        return lead * (cut - 16) + value + " tail"

    def assert_screened(self, text, value, redaction, cls):
        self.assertNotIn(value[:8], text)
        self.assertIn(cls, redaction["classes"])

    async def test_a_warning_across_the_cut_leaves_no_slice(self):
        for cls, value in CUT_CLASSES:
            for placed in (self.across(value, TEMPLATE_REPORT_TEXT_CHARS), f"near {value} tail"):
                with self.subTest(cls=cls, placed=len(placed)):
                    reply, text = await self.tool([RESULT, warning(placed), VERDICT],
                                                  template=TEMPLATE, report_errors=True)
                    self.assertIs(reply["data"]["success"], True, reply)
                    self.assertIn("[REDACTED", reply["data"]["warnings"][0])
                    self.assert_screened(text, value, reply["data"]["redaction"], cls)

    async def test_a_warning_beside_a_failed_render_leaves_no_slice(self):
        for cls, value in CUT_CLASSES:
            for placed in (self.across(value, TEMPLATE_REPORT_TEXT_CHARS), f"near {value} tail"):
                with self.subTest(cls=cls, placed=len(placed)):
                    reply, text = await self.tool([RESULT, warning(placed), error_event("synthetic undefined")],
                                                  template=TEMPLATE, report_errors=True)
                    self.assertEqual(reply["details"]["reason"], "template_error")
                    self.assertIn("[REDACTED", reply["details"]["template_warnings"][0])
                    self.assert_screened(text, value, reply["details"]["redaction"], cls)

    async def test_a_render_error_across_the_cut_leaves_no_slice(self):
        # Whitespace runs collapse in the reason line, so text past 1024
        # characters can reach the 256-character reason.
        for cls, value in CUT_CLASSES:
            for placed in ("lead" + self.across(value, TEMPLATE_REPORT_TEXT_CHARS - 4, " "), f"near {value} tail"):
                with self.subTest(cls=cls, placed=len(placed)):
                    reply, text = await self.tool([RESULT, error_event(placed)],
                                                  template=TEMPLATE, report_errors=True)
                    self.assertEqual(reply["details"]["reason"], "template_error")
                    self.assertIn("[REDACTED", reply["details"]["provider_reason"]["message"])
                    self.assert_screened(text, value, reply["details"]["redaction"], cls)

    async def test_a_template_error_across_the_cut_leaves_no_slice(self):
        for cls, value in CUT_CLASSES:
            for placed in (self.across(value, TEMPLATE_REPORT_TEXT_CHARS), f"near {value} tail"):
                with self.subTest(cls=cls, placed=len(placed)):
                    reply, text = await self.tool(
                        [condition_reply({"result": False, "template_errors": [placed]})], condition=CONDITION)
                    self.assertIs(reply["data"]["condition_result"], False, reply)
                    self.assertIn("[REDACTED", reply["data"]["warnings"][0])
                    self.assert_screened(text, value, reply["data"]["redaction"], cls)

    async def test_a_condition_refusal_across_the_cut_leaves_no_slice(self):
        for cls, value in CUT_CLASSES:
            for placed in (self.across(value, PROVIDER_REASON_MAX_TEXT_CHARS), f"near {value} tail"):
                with self.subTest(cls=cls, placed=len(placed)):
                    reply, text = await self.tool([refused("invalid_format", placed)], condition=CONDITION)
                    self.assertEqual(reply["details"]["reason"], "condition_invalid")
                    assert_whole_markers(self, reply["details"]["provider_reason"]["message"])
                    self.assert_screened(text, value, reply["details"]["redaction"], cls)

    async def test_long_report_text_is_still_cut_and_flagged(self):
        long = "x" * (TEMPLATE_REPORT_TEXT_CHARS + 5)
        reply, _ = await self.tool([RESULT, warning(long), VERDICT], template=TEMPLATE, report_errors=True)
        self.assertEqual(reply["data"]["warnings"], ["x" * TEMPLATE_REPORT_TEXT_CHARS])
        assert_flagged(self, reply["data"])
        reply, _ = await self.tool([RESULT, warning(long), error_event("synthetic undefined")],
                                   template=TEMPLATE, report_errors=True)
        self.assertEqual(reply["details"]["template_warnings"], ["x" * TEMPLATE_REPORT_TEXT_CHARS])
        assert_flagged(self, reply["details"])
        reply, _ = await self.tool([condition_reply({"result": True, "template_errors": [long]})],
                                   condition=CONDITION)
        self.assertEqual(reply["data"]["warnings"], ["x" * TEMPLATE_REPORT_TEXT_CHARS])
        assert_flagged(self, reply["data"])
        reply, _ = await self.tool([refused("invalid_format", long)], condition=CONDITION)
        self.assertLessEqual(len(reply["details"]["provider_reason"]["message"]), PROVIDER_REASON_MAX_TEXT_CHARS)

    async def test_a_cut_never_splits_a_redaction_marker(self):
        # The marker for a secret 4 characters before the cut would cross it.
        for offset in range(TEMPLATE_REPORT_TEXT_CHARS - 12, TEMPLATE_REPORT_TEXT_CHARS):
            placed = "w" * offset + CUT_TOKEN + " tail"
            with self.subTest(offset=offset):
                for frames, key in (([RESULT, warning(placed), VERDICT], "data"),
                                    ([RESULT, warning(placed), error_event("synthetic undefined")], "details")):
                    reply, text = await self.tool(frames, template=TEMPLATE, report_errors=True)
                    kept = reply[key]["warnings" if key == "data" else "template_warnings"][0]
                    self.assertLessEqual(len(kept), TEMPLATE_REPORT_TEXT_CHARS)
                    self.assertNotIn(CUT_TOKEN[:4], text)
                    tail = kept[kept.rfind("["):] if "[" in kept else ""
                    self.assertTrue(tail == "" or tail.endswith("]"), tail)

    async def test_a_warning_on_either_path_gets_the_shared_rules(self):
        placed = f"see http://synthetic.invalid/cam?token={PATTERN_ONLY} now"
        reply, text = await self.tool([RESULT, warning(placed), VERDICT], template=TEMPLATE, report_errors=True)
        self.assertNotIn(PATTERN_ONLY, text)
        self.assertIn("redaction", reply["data"])
        reply, text = await self.tool([RESULT, warning(placed), error_event("synthetic undefined")],
                                      template=TEMPLATE, report_errors=True)
        self.assertNotIn(PATTERN_ONLY, text)
        self.assertIn("redaction", reply["details"])

    async def test_a_reason_gets_the_shared_rules(self):
        # The render error and the condition refusal reach provider_reason
        # through _reason_text, not through a known-secret replace.
        placed = f"see http://synthetic.invalid/cam?token={PATTERN_ONLY} now"
        for frames, arguments in (([RESULT, error_event(placed)], {"template": TEMPLATE, "report_errors": True}),
                                  ([refused("invalid_format", placed)], {"condition": CONDITION})):
            with self.subTest(arguments=sorted(arguments)):
                reply, text = await self.tool(frames, **arguments)
                self.assertNotIn(PATTERN_ONLY, text)
                self.assertIn("[REDACTED", reply["details"]["provider_reason"]["message"])
                self.assertIn("redaction", reply["details"])

    async def test_an_encoded_token_parameter_gets_the_url_rule(self):
        # "token%3D" has no ":" or "=" after the key, so only the URL
        # credential-parameter rule withholds the value.
        placed = f"see http://synthetic.invalid/cam?token%3D{PATTERN_ONLY} now"
        for frames, arguments, key in (
                ([RESULT, warning(placed), VERDICT], {"template": TEMPLATE, "report_errors": True}, "data"),
                ([RESULT, warning(placed), error_event("synthetic undefined")],
                 {"template": TEMPLATE, "report_errors": True}, "details"),
                ([condition_reply({"result": False, "template_errors": [placed]})], {"condition": CONDITION}, "data"),
                ([RESULT, error_event(placed)], {"template": TEMPLATE, "report_errors": True}, "details"),
                ([refused("invalid_format", placed)], {"condition": CONDITION}, "details")):
            with self.subTest(arguments=sorted(arguments), frames=len(frames), key=key):
                reply, text = await self.tool(frames, **arguments)
                self.assertNotIn(PATTERN_ONLY, text)
                self.assertIn("redaction", reply[key])


class Profile(unittest.TestCase):
    """J4/D20: its own runtime profile, admitted on the template-semantics check."""

    def evidence(self, websocket_config):
        version = "2026.12.2"
        return source.capability_evidence_for_probes(
            version=version, probe_profile=CHILD_DEVICE_NAME_PARTS_PROBE_PROFILE,
            include_entity_metadata=True, rest_config={"version": version},
            websocket_config=websocket_config,
            states=[{"entity_id": "sensor.synthetic", "state": "ready", "attributes": {}}],
            services=[{"domain": "input_boolean", "services": {}}],
            websocket_results={})

    def test_the_profile_is_pinned_and_read_only(self):
        (profile,) = profiles.CORE_TEMPLATE_CONDITION_PROFILES
        self.assertIn(profile, profiles.CORE_RUNTIME_CAPABILITY_PROFILES)
        self.assertEqual(profile.capability_id, PROFILE)
        self.assertEqual(profile.capability_class.value, "template_semantics")
        self.assertEqual(profile.adapter_id, "compiled-core-template-condition-v1")
        self.assertEqual(profile.profile_id, "core_template_condition_v1")
        self.assertEqual(profile.contract_fingerprint, PINNED_FINGERPRINT)
        self.assertFalse(profile.capability_class.mutation_capable)
        others = [p for p in profiles.CORE_RUNTIME_CAPABILITY_PROFILES if p.capability_id != PROFILE]
        self.assertNotIn(PINNED_FINGERPRINT, {p.contract_fingerprint for p in others})

    def test_the_profile_is_never_compiled_or_signed_authority(self):
        self.assertNotIn(PROFILE, {p.capability_id for p in profiles.CORE_CAPABILITY_PROFILES})
        # Listed in the F3 entry set only so it stays "compiled minus shipped";
        # no F3 identity requires it.
        self.assertIn(PROFILE, routes.F3_ENTRY_ADMISSION_PROFILES)
        self.assertEqual(routes.TEMPLATE_CONDITION_PROFILE, PROFILE)
        for version, _commit, _digest in profiles.SUPPORTED_CORE_RELEASES:
            with self.subTest(version=version):
                self.assertNotIn(PROFILE, {item.capability_ids[0]
                                           for item in profiles.compiled_exact_authority(version)})

    def test_evidence_follows_the_matching_websocket_config(self):
        (profile,) = profiles.CORE_TEMPLATE_CONDITION_PROFILES
        evidence = [item for item in self.evidence({"version": "2026.12.2"})
                    if item["capability_id"] == PROFILE]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["passed_checks"], list(profile.required_checks))
        self.assertEqual(evidence[0]["semantic_fingerprint"], profile.contract_fingerprint)

    def test_no_evidence_without_a_matching_websocket_config(self):
        for websocket_config in (None, {}, {"version": "2026.12.1"}, "2026.12.2"):
            with self.subTest(websocket_config=websocket_config):
                ids = {item["capability_id"] for item in self.evidence(websocket_config)}
                self.assertNotIn(PROFILE, ids)
                self.assertNotIn("core.template_semantics", ids)


if __name__ == "__main__":
    unittest.main()
