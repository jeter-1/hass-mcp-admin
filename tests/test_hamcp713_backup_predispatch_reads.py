"""HAMCP-713: the governed backup's agent and password reads run in a Core window.

The native backup provider reads ``backup/agents/info`` and
``backup/config/info`` before it sends ``backup/generate``.  The F3 runtime's
dispatch window admits client calls only after ``before_dispatch`` has
consumed the dispatch authority (``f3_runtime/runtime.py``), and the real
WebSocket client refuses any call that window does not admit.  So on real
Core every governed backup apply failed pre-dispatch with nothing sent.  The
HAMCP-644 local lane called the provider directly with a no-op
``before_dispatch``, outside any window, and the unit fakes skipped the
check, so neither saw it.

These tests drive the shipped chain: the runtime's dispatch window and its
HAMCP-155 pre-intent read window, the operational adapter and backup
strategy, the runtime's evidence-capturing gateway, the governance gateway and
the native provider, over a synthetic WebSocket that refuses exactly as the
real client does (``tests/core_authority_fakes.py``).  Offline and synthetic.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.contracts import NormalizedOperationOutcome  # noqa: E402
from ha_mcp_engineering.f3.operational_models import CREATE_FULL_BACKUP  # noqa: E402
from ha_mcp_engineering.f3_configuration.adapter import (  # noqa: E402
    PREDISPATCH_AUTHORITY_UNAVAILABLE,
)
from ha_mcp_engineering.f3_runtime.runtime import (  # noqa: E402
    _CoreDispatchAuthorityGuard,
    _CoreVerificationAdapter,
    _EvidenceCapturingBackupGateway,
)
from ha_mcp_engineering.governance.operational import (  # noqa: E402
    BackupAdministrationGateway,
    OperationalGatewayError,
)
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    BACKUP_AGENT_SUPERVISED,
    NativeOperationalProvider,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    end_request,
)

from tests.core_authority_fakes import require_core_authority  # noqa: E402
from tests.f3_operational_fixtures import make_context, prepare_context  # noqa: E402


# A synthetic stand-in for the encryption key Core stores; never a real one.
SYNTHETIC_PASSWORD = "synthetic-backup-key-0000"
READS = ["backup/agents/info", "backup/config/info"]


class EnforcingBackupWebSocket:
    """Answers the three backup commands; refuses as the real client does."""

    def __init__(self, *, password: str | None = SYNTHETIC_PASSWORD):
        self.password = password
        self.admitted: list[str] = []
        self.generated: list[dict] = []
        self.dispatch_started_at_admission: list[bool] = []
        self.on_admit = None
        self.dispatch_started = False

    async def command(self, payload):
        require_core_authority(self, "WEBSOCKET", payload["type"])
        self.admitted.append(payload["type"])
        self.dispatch_started_at_admission.append(self.dispatch_started)
        if self.on_admit is not None:
            self.on_admit(payload["type"])
        if payload["type"] == "backup/agents/info":
            return {"agents": [{"agent_id": BACKUP_AGENT_SUPERVISED, "name": "local"}]}
        if payload["type"] == "backup/config/info":
            create = {} if self.password is None else {"password": self.password}
            return {"config": {"create_backup": create}}
        if payload["type"] == "backup/generate":
            self.generated.append(dict(payload))
            return {"backup_job_id": "synthetic-job-1"}
        raise AssertionError(f"unexpected command {payload['type']}")

    def refusals(self) -> list:
        return list(getattr(self, "authority_refusals", []))


class LeaseCore:
    """Lease double for the guard and the pre-intent read window."""

    def __init__(self):
        self.current = True
        self.grant = True
        self.calls: list[str] = []

    def acquire_f3(self, prepared, plan_created_at=None):
        self.calls.append("acquire_f3")
        return "read-lease" if self.grant else None

    def consume(self, authority):
        self.calls.append(f"consume:{authority}")
        return (f"{authority}-commit",)

    def revalidate(self, authority, commits):
        return self.current

    def release(self, authority):
        self.calls.append(f"release:{authority}")
        return True

    def finish(self, commits):
        self.calls.append(f"finish:{commits[0]}")
        return True


class RecordingProvider(NativeOperationalProvider):
    """Records the inputs the F3 chain hands the provider's send."""

    def __init__(self, websocket_client):
        super().__init__(websocket_client)
        self.send_inputs: list = []

    async def create_full_backup(self, name, **kwargs):
        self.send_inputs.append(kwargs.get("inputs"))
        return await super().create_full_backup(name, **kwargs)


class BackupDispatchWindowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.telemetry, token = begin_request()
        self.addCleanup(end_request, token)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.context = make_context(Path(tmp.name), CREATE_FULL_BACKUP)
        self.prepared = await prepare_context(self.context)
        # Preflight reads planning evidence through the fixture gateway; the
        # window under test is the dispatch's.
        self.preflight = await self.context.adapter.preflight(
            self.prepared,
            acquired_locks=self.context.adapter.lock_requests(self.prepared),
        )
        self.assertTrue(self.preflight.eligible, self.preflight)
        self.audits: list[str] = []
        self.sends: list[bool] = []
        self.recorded: list[dict] = []
        self.before_dispatch_calls = 0

    def compose(self, ws: EnforcingBackupWebSocket):
        """Wire the shipped gateway chain into the adapter's backup strategy."""

        self.provider = RecordingProvider(ws)
        gateway = BackupAdministrationGateway(self.provider, ws)
        captured = _EvidenceCapturingBackupGateway(
            gateway,
            lambda **kwargs: self.recorded.append(kwargs),
            self.audits.append,
            lambda: self.sends.append(True),
        )
        self.context.adapter.strategies[CREATE_FULL_BACKUP].gateway = captured
        self.core = LeaseCore()
        self.guard = _CoreDispatchAuthorityGuard(self.core, "plan-created")
        # The executor acquired this lease before dispatch began.
        self.guard.authority = "dispatch-lease"
        self.ws = ws
        return _CoreVerificationAdapter(self.context.adapter, self.core, self.guard)

    async def before_dispatch(self):
        # As the executor does: consume the guard's authority, then return.
        self.before_dispatch_calls += 1
        self.assertIsNotNone(self.guard.consume(self.guard.authority))
        self.ws.dispatch_started = True

    async def dispatch(self, adapter):
        return await adapter.dispatch(
            self.prepared, self.preflight, before_dispatch=self.before_dispatch
        )

    def assert_nothing_sent(self):
        self.assertEqual(self.ws.generated, [])
        self.assertNotIn("backup/generate", self.ws.admitted)
        self.assertEqual(self.before_dispatch_calls, 0)
        self.assertEqual(self.sends, [])
        self.assertNotIn("provider_invocation_started", self.audits)
        self.assertIsNone(self.guard.commits)

    async def test_backup_sends_once_through_the_real_dispatch_window(self):
        adapter = self.compose(EnforcingBackupWebSocket())
        result = await self.dispatch(adapter)
        self.assertEqual(self.ws.refusals(), [])
        self.assertEqual(self.ws.admitted, [*READS, "backup/generate"])
        self.assertEqual(len(self.ws.generated), 1)
        self.assertEqual(self.ws.generated[0]["agent_ids"], [BACKUP_AGENT_SUPERVISED])
        self.assertEqual(self.ws.generated[0]["password"], SYNTHETIC_PASSWORD)
        self.assertEqual(self.ws.generated[0]["name"], self.prepared.requested_name)
        self.assertEqual(self.before_dispatch_calls, 1)
        self.assertEqual(self.sends, [True])
        self.assertEqual(result.outcome, NormalizedOperationOutcome.OBSERVING)
        self.assertTrue(result.provider_response_received)
        self.assertEqual(result.mutating_invocation_count, 1)
        self.assertEqual(
            self.recorded,
            [{"provider_operation_id": "synthetic-job-1", "provider_backup_id": None}],
        )

    async def test_reads_share_one_read_window_and_the_send_follows_before_dispatch(self):
        adapter = self.compose(EnforcingBackupWebSocket())
        await self.dispatch(adapter)
        self.assertEqual(self.ws.dispatch_started_at_admission, [False, False, True])
        # One single-use read window for both reads, finished before the send.
        self.assertEqual(
            self.core.calls,
            [
                "acquire_f3",
                "consume:read-lease",
                "finish:read-lease-commit",
                "consume:dispatch-lease",
            ],
        )

    async def test_read_window_refused_sends_nothing(self):
        adapter = self.compose(EnforcingBackupWebSocket())
        self.core.grant = False
        with self.assertRaises(OperationalGatewayError) as raised:
            await self.dispatch(adapter)
        self.assertEqual(raised.exception.category, PREDISPATCH_AUTHORITY_UNAVAILABLE)
        self.assertFalse(raised.exception.dispatched)
        self.assertEqual(self.ws.admitted, [])
        # No provider call began: no boundary label, as for input_select.
        self.assertEqual(self.audits, [])
        self.assert_nothing_sent()

    async def test_authority_lost_during_the_reads_sends_nothing(self):
        adapter = self.compose(EnforcingBackupWebSocket())

        def lose_after_password(kind):
            if kind == "backup/config/info":
                self.core.current = False

        self.ws.on_admit = lose_after_password
        with self.assertRaises(OperationalGatewayError) as raised:
            await self.dispatch(adapter)
        self.assertEqual(raised.exception.category, PREDISPATCH_AUTHORITY_UNAVAILABLE)
        self.assertFalse(raised.exception.dispatched)
        self.assertEqual(self.ws.admitted, READS)
        self.assertEqual(self.core.calls[-1], "finish:read-lease-commit")
        self.assert_nothing_sent()

    async def test_missing_password_is_preserved_as_a_pre_dispatch_failure(self):
        adapter = self.compose(EnforcingBackupWebSocket(password=None))
        with self.assertRaises(OperationalGatewayError) as raised:
            await self.dispatch(adapter)
        self.assertEqual(raised.exception.category, "backup_password_unavailable")
        self.assertFalse(raised.exception.dispatched)
        # The label a read failure had inside the send call, kept.
        self.assertEqual(self.audits, ["provider_invocation_refused"])
        self.assertEqual(self.ws.refusals(), [])
        self.assertEqual(self.ws.admitted, READS)
        self.assertEqual(self.core.calls[-1], "finish:read-lease-commit")
        self.assert_nothing_sent()

    async def test_the_password_is_not_in_the_dispatch_evidence(self):
        adapter = self.compose(EnforcingBackupWebSocket())
        result = await self.dispatch(adapter)
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(result))
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(self.recorded))
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(self.audits))
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(self.provider.send_inputs))

    async def test_the_f3_path_never_sends_without_inputs_read_first(self):
        # Architect guard: the F3 strategy always passes the inputs it read
        # (inside the window when one is bound).  inputs=None, the provider's
        # own in-send reads, stays for non-F3 callers only.
        for bound in (True, False):
            with self.subTest(window_bound=bound):
                adapter = self.compose(EnforcingBackupWebSocket())
                if not bound:
                    adapter = self.context.adapter
                await self.dispatch(adapter)
                self.assertEqual(len(self.provider.send_inputs), 1)
                self.assertIsNotNone(self.provider.send_inputs[0])
                self.assertEqual(self.ws.admitted, [*READS, "backup/generate"])
                self.before_dispatch_calls = 0

    async def test_without_a_core_runtime_the_reads_run_as_before(self):
        # No dispatch window and no read window: the unbound path is unchanged.
        self.compose(EnforcingBackupWebSocket())
        result = await self.context.adapter.dispatch(
            self.prepared, self.preflight, before_dispatch=self.before_dispatch
        )
        self.assertEqual(self.ws.admitted, [*READS, "backup/generate"])
        self.assertEqual(result.outcome, NormalizedOperationOutcome.OBSERVING)


if __name__ == "__main__":
    unittest.main()
