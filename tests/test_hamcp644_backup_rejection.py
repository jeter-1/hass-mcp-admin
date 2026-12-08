"""HAMCP-644 R5: an explicit native backup rejection is a confirmed failure.

Core answered the one ``backup/generate`` with an error.  The native provider
classifies that ``operation_rejected``.  Before this fix the backup strategy
did not know the name, so a rejection was reported as ``provider_response_lost``
(an uncertain dispatch).  It must be a confirmed provider rejection: one send,
no redispatch, the response counted as received, and the error code
``backup_creation_rejected``.  A response-less failure stays uncertain.
"""
import asyncio
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    ErrorCode,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
)
from ha_mcp_engineering.f3.operational_observability import (  # noqa: E402
    OperationalMetrics,
)
from ha_mcp_engineering.f3.operational_strategies import (  # noqa: E402
    FullBackupOperationStrategy,
)
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    _EvidenceCapturingBackupGateway,
    _operational_failure_audit,
)
from ha_mcp_engineering.governance.operational import (  # noqa: E402
    BackupAdministrationGateway,
    OperationalGatewayError,
)
from ha_mcp_engineering.governance.service import ChangeGovernanceService  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalProvider,
)

RESPONSES = {
    "backup/agents/info": {"agents": [{"agent_id": "backup.local"}]},
    "backup/config/info": {"config": {"create_backup": {"password": "synthetic-pw-0001"}}},
}


class Ws:
    def __init__(self, failure):
        self.failure = failure
        self.sent = []

    async def command(self, payload):
        self.sent.append(payload["type"])
        if payload["type"] == "backup/generate":
            raise self.failure
        return RESPONSES[payload["type"]]

    def writes(self):
        return [kind for kind in self.sent if kind == "backup/generate"]


def rejection():
    return HomeAssistantApiError(
        details={"endpoint_category": "backup", "provider_response_received": True}
    )


def build(failure):
    ws = Ws(failure)
    return ws, BackupAdministrationGateway(NativeOperationalProvider(ws), ws)


async def nothing():
    return None


def prepared():
    class Plan:
        requested_name = "Nightly"

    return Plan()


class BackupRejectionTests(unittest.TestCase):
    def dispatch(self, failure, *, wrap=False):
        ws, gateway = build(failure)
        audits = []
        if wrap:
            gateway = _EvidenceCapturingBackupGateway(
                gateway, lambda **_: None, audits.append, lambda: None
            )
        strategy = FullBackupOperationStrategy(gateway, metrics=OperationalMetrics())
        result = asyncio.run(strategy.dispatch(prepared(), before_dispatch=nothing))
        return ws, result, audits

    def test_explicit_core_rejection_is_a_confirmed_failure(self):
        ws, result, _ = self.dispatch(rejection())
        self.assertEqual(ws.writes(), ["backup/generate"])  # one send, no redispatch
        self.assertTrue(result.confirmed_failure)
        self.assertTrue(result.response_received)
        self.assertEqual(result.diagnostic_code, "provider_rejection_confirmed")

    def test_a_response_less_failure_stays_uncertain(self):
        for failure in (HomeAssistantTimeoutError("t"), HomeAssistantApiError("e"), TypeError("closed")):
            with self.subTest(failure=type(failure).__name__):
                ws, result, _ = self.dispatch(failure)
                self.assertEqual(ws.writes(), ["backup/generate"])
                self.assertFalse(result.confirmed_failure)
                self.assertFalse(result.response_received)
                self.assertEqual(result.diagnostic_code, "provider_response_lost")

    def test_the_audit_records_a_received_response_for_a_rejection(self):
        _ws, _result, audits = self.dispatch(rejection(), wrap=True)
        self.assertEqual(audits[-1], "provider_response_received")
        _ws, _result, audits = self.dispatch(HomeAssistantTimeoutError("t"), wrap=True)
        self.assertEqual(audits[-1], "provider_response_lost")

    def test_audit_label_follows_dispatch_and_category(self):
        self.assertEqual(
            _operational_failure_audit(OperationalGatewayError("operation_rejected", dispatched=True)),
            "provider_response_received",
        )
        self.assertEqual(
            _operational_failure_audit(OperationalGatewayError("indeterminate_dispatch", dispatched=True)),
            "provider_response_lost",
        )
        self.assertEqual(
            _operational_failure_audit(OperationalGatewayError("operation_rejected", dispatched=False)),
            "provider_invocation_refused",
        )

    def test_the_error_code_names_the_rejection(self):
        code = ChangeGovernanceService._operational_error_code
        self.assertEqual(code("operation_rejected", dispatched=True), ErrorCode.BACKUP_CREATION_REJECTED)
        self.assertEqual(code("backup_rejected", dispatched=True), ErrorCode.BACKUP_CREATION_REJECTED)
        self.assertEqual(code("indeterminate_dispatch", dispatched=True), ErrorCode.BACKUP_DISPATCH_INDETERMINATE)


if __name__ == "__main__":
    unittest.main()
