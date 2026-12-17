"""HAMCP-822: the Core dispatch gate admits only an exact ``True``.

``RequestTelemetry.authorize_core_dispatch`` (``request_context.py``) is the
commit point every Core provider call passes through.  HAMCP-431's held-session
test already refuses one truthy string (``"yes"``) and one raising authorizer
(``1 / 0``).  These tests widen that to the identity rule: a result that is
truthy, or equal to ``True``, but not the ``True`` singleton is refused, on the
gate and at the REST client boundary.  At that boundary a refusal, including
one from each raising authorizer in ``RAISED``, must stop the call before any
HTTP session exists.  On the gate itself the raising path is pinned once, by
the exhausted iterator in ``test_refusal_is_per_call_and_does_not_latch``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.clients.paths import rest_path  # noqa: E402
from ha_mcp_engineering.clients.rest import HomeAssistantRestClient  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    RequestTelemetry,
    begin_request,
    end_request,
)


class _Truthy:
    def __bool__(self) -> bool:
        return True


class _EqualsTrue:
    """Compares equal to True and is truthy, but is not True."""

    def __eq__(self, other: object) -> bool:
        return other is True or other == 1

    # Hash like True, so a set or dict membership test finds it as True does.
    def __hash__(self) -> int:
        return hash(True)

    def __bool__(self) -> bool:
        return True


# Every value here is truthy and none is the ``True`` singleton.
TRUTHY_NOT_TRUE = (
    ("int_one", 1),
    ("float_one", 1.0),
    ("text", "yes"),
    ("text_true", "True"),
    ("list", [True]),
    ("tuple", (True,)),
    ("mapping", {"authorized": True}),
    ("object", object()),
    ("dunder_bool", _Truthy()),
    ("equals_true", _EqualsTrue()),
)


class _AuthorizerError(Exception):
    pass


RAISED = (
    ("runtime_error", RuntimeError("synthetic authorizer failure")),
    ("value_error", ValueError("synthetic")),
    ("lookup_error", KeyError("synthetic")),
    ("stop_iteration", StopIteration()),
    ("custom", _AuthorizerError("synthetic")),
)


def _settings() -> Settings:
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="synthetic-hamcp822-token",
        access_secret="synthetic-hamcp822-access-secret-0123456789",
        port=8100,
        audit_path="unused-audit.jsonl",
        governance_path="unused-governance",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        audit_enabled=False,
        audit_max_payload_chars=8192,
        log_level="INFO",
        ha_timeout_seconds=60,
        response_size_limit=60_000,
        redaction_enabled=True,
    )


class _SessionOpened(Exception):
    """Raised by the patched ClientSession: the gate let the call through."""


class GateValueTests(unittest.TestCase):
    def setUp(self):
        self.telemetry = RequestTelemetry(request_id="hamcp822")
        self.calls = 0

    def install(self, result):
        def authorizer():
            self.calls += 1
            return result

        self.telemetry.core_dispatch_authorizer = authorizer

    def test_exact_true_is_admitted(self):
        self.install(True)
        self.assertIs(self.telemetry.authorize_core_dispatch(), True)
        self.assertEqual(self.calls, 1)

    def test_false_and_none_results_are_refused(self):
        for result in (False, None, 0, ""):
            with self.subTest(result=result):
                self.install(result)
                self.assertIs(self.telemetry.authorize_core_dispatch(), False)

    def test_truthy_result_that_is_not_true_is_refused(self):
        for name, result in TRUTHY_NOT_TRUE:
            with self.subTest(result=name):
                self.assertTrue(bool(result))
                self.assertIsNot(result, True)
                self.calls = 0
                self.install(result)
                self.assertIs(self.telemetry.authorize_core_dispatch(), False)
                self.assertEqual(self.calls, 1)

    def test_refusal_is_per_call_and_does_not_latch(self):
        answers = iter((True, 1, True))
        self.telemetry.core_dispatch_authorizer = lambda: next(answers)
        results = [self.telemetry.authorize_core_dispatch() for _ in range(3)]
        for result, expected in zip(results, (True, False, True)):
            self.assertIs(result, expected)
        # The iterator is now exhausted: the fourth call raises StopIteration.
        # This is the gate-level pin of the exception path: it must return
        # exactly False, not raise and not return None.
        self.assertIs(self.telemetry.authorize_core_dispatch(), False)


class RestBoundaryTests(unittest.TestCase):
    """A refused gate stops the REST call before any HTTP session is built."""

    def request(self, authorizer):
        client = HomeAssistantRestClient(_settings())
        telemetry, token = begin_request()
        self.calls = 0

        def counted():
            self.calls += 1
            return authorizer()

        telemetry.core_dispatch_authorizer = counted
        try:
            with patch(
                "ha_mcp_engineering.clients.rest.aiohttp.ClientSession",
                side_effect=_SessionOpened(),
            ) as session:
                try:
                    asyncio.run(client.request("GET", rest_path("/config")))
                except HomeAssistantUnavailableError as error:
                    return "refused", error, session.call_count, telemetry
                except _SessionOpened:
                    return "dispatched", None, session.call_count, telemetry
        finally:
            end_request(token)
        raise AssertionError("request returned without a session")

    def assert_refused(self, authorizer):
        outcome, error, sessions, telemetry = self.request(authorizer)
        self.assertEqual(outcome, "refused")
        self.assertEqual(sessions, 0)
        # The pre-dispatch refusal: the gate's own error code and closed details.
        self.assertEqual(error.code, ErrorCode.HA_UNAVAILABLE)
        self.assertEqual(set(error.details), {"method", "endpoint_category"})
        self.assertEqual(error.details["method"], "GET")
        self.assertEqual(error.details["endpoint_category"], "config")
        self.assertIsNone(error.__cause__)
        self.assertEqual(self.calls, 1)
        self.assertEqual(telemetry.error_code, ErrorCode.PROVIDER_UNAVAILABLE.value)
        self.assertEqual(telemetry.ha_request_count, 0)

    def test_exact_true_reaches_the_session(self):
        outcome, _, sessions, _ = self.request(lambda: True)
        self.assertEqual((outcome, sessions), ("dispatched", 1))

    def test_truthy_result_that_is_not_true_never_opens_a_session(self):
        for name, result in TRUTHY_NOT_TRUE:
            with self.subTest(result=name):
                self.assert_refused(lambda result=result: result)

    def test_raising_authorizer_never_opens_a_session(self):
        for name, error in RAISED:
            with self.subTest(error=name):
                def authorizer(error=error):
                    raise error

                self.assert_refused(authorizer)


if __name__ == "__main__":
    unittest.main()
