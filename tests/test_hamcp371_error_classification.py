"""HAMCP-371 step SE: what Engineering's upstream error classifiers do today.

Offline and synthetic.  Every body, code and exception here is made up in this
file; nothing is read from an upstream image, a capture or a network peer.

The test pins current behaviour.  It does not justify a classifier change: if
one of these assertions fails, the classifier is not edited to match; the
difference is reported.

The classifiers take no upstream version.  HAMCP-652: the compiled
error-contract entry of each release left with the read gateway, so its check
is gone; the pinned categories are the N31 shapes the releases reproduced.
"""

import json
from pathlib import Path
import sys
import unittest

from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

ROOT = Path(__file__).resolve().parents[1]
BETA = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA))

from ha_mcp_engineering.clients.mcp import (  # noqa: E402
    DashboardTransportError,
    _classified_transport_error,
    _classify_transport_exception,
)
from ha_mcp_engineering.errors import ErrorCode  # noqa: E402
from ha_mcp_engineering.providers import operational_lifecycle  # noqa: E402
from ha_mcp_engineering.providers import upstream_dashboard  # noqa: E402

# JSON-RPC numbers an upstream client exception may carry.
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

VALIDATION_BODY = {"success": False, "error": {"code": "VALIDATION_FAILED"}}


def error_result(body):
    """An ``isError`` tool result carrying one synthetic structured body."""

    return {
        "isError": True,
        "content": [{"type": "text", "text": json.dumps(body, sort_keys=True)}],
    }


def client_exception(code):
    return McpError(ErrorData(code=code, message="synthetic upstream error"))


class TransportExceptionClassifierTests(unittest.TestCase):
    def test_invalid_params_and_internal_error_are_both_protocol_error(self):
        for code in (INVALID_PARAMS, INTERNAL_ERROR):
            with self.subTest(code=code):
                self.assertEqual(
                    _classify_transport_exception(client_exception(code)),
                    "protocol_error",
                )

    def test_the_number_alone_does_not_decide_the_category(self):
        # The category comes from the exception type; an unrelated exception
        # that happens to carry the same number stays on the generic path.
        for code in (INVALID_PARAMS, INTERNAL_ERROR):
            with self.subTest(code=code):
                unrelated = RuntimeError("synthetic")
                unrelated.error = ErrorData(code=code, message="synthetic")
                self.assertEqual(
                    _classify_transport_exception(unrelated), "internal_error"
                )

    def test_grouped_client_exceptions_stay_protocol_error(self):
        grouped = ExceptionGroup(
            "synthetic",
            [client_exception(INVALID_PARAMS), client_exception(INTERNAL_ERROR)],
        )
        self.assertEqual(_classify_transport_exception(grouped), "protocol_error")


class DashboardDecoderTests(unittest.TestCase):
    def test_validation_body_is_the_dashboard_upstream_error(self):
        provider = upstream_dashboard.UpstreamDashboardProvider()
        with self.assertRaises(upstream_dashboard.DashboardProviderError) as raised:
            provider._decode_call_result(error_result(VALIDATION_BODY))
        error = raised.exception
        self.assertIs(error.code, ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR)
        self.assertEqual(error.details["failure_category"], "upstream_error")
        self.assertEqual(error.details["upstream_error_code"], "VALIDATION_FAILED")
        self.assertIs(error.details["upstream_dispatch_occurred"], True)

    def test_client_exceptions_are_the_dashboard_protocol_error(self):
        for code in (INVALID_PARAMS, INTERNAL_ERROR):
            with self.subTest(code=code):
                classified = _classified_transport_error(client_exception(code))
                self.assertIsInstance(classified, DashboardTransportError)
                self.assertEqual(classified.category, "protocol_error")
                self.assertEqual(
                    classified.failure_kind, "protocol_or_transport_failure"
                )
                category = upstream_dashboard._normalized_category(
                    classified.category
                )
                self.assertEqual(category, "protocol_error")
                self.assertIs(
                    upstream_dashboard._ERROR_CODES[category],
                    ErrorCode.UPSTREAM_DASHBOARD_PROTOCOL_ERROR,
                )


class OperationalDecoderTests(unittest.TestCase):
    def test_validation_body_is_operation_rejected(self):
        provider = operational_lifecycle.ReviewedOperationalLifecycleProvider()
        with self.assertRaises(
            operational_lifecycle.OperationalLifecycleProviderError
        ) as raised:
            provider._decode(error_result(VALIDATION_BODY), dispatched=True)
        self.assertEqual(raised.exception.category, "operation_rejected")
        self.assertIs(raised.exception.dispatched, True)
        self.assertEqual(
            operational_lifecycle._addon_error_category("VALIDATION_FAILED"),
            "operation_rejected",
        )

    def test_client_exceptions_are_the_operational_protocol_error(self):
        for code in (INVALID_PARAMS, INTERNAL_ERROR):
            with self.subTest(code=code):
                category = _classified_transport_error(client_exception(code)).category
                self.assertEqual(
                    operational_lifecycle._transport_category(category),
                    "protocol_error",
                )

    def test_an_unreviewed_code_is_the_generic_provider_error(self):
        for code in ("SYNTHETIC_UNREVIEWED", INVALID_PARAMS, None):
            with self.subTest(code=code):
                self.assertEqual(
                    operational_lifecycle._upstream_error_category(code),
                    "provider_error",
                )


if __name__ == "__main__":
    unittest.main()
