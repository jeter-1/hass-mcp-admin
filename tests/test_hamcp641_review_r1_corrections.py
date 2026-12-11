"""HAMCP-641 Codex r1 corrections (R1, R2, R4, R5) on PR #684.

R3 (the exact-image lane counts native saves) is covered in
``tests/test_hamcp319_91_governed_runner.py``.

- R1: the bound Core authority is checked again after authentication, right
  before the ``lovelace/config/save`` frame, and only for that command. A
  generation retired at ``auth_ok`` sends no save frame, is reported as
  ``setter_not_sent`` and falls back to nothing. Every other command keeps
  its frame sequence and its authorizer-call count.
- R2: the governed raw read reports ``storage`` only when Core's own dashboard
  list states ``storage`` for that dashboard; an absent, malformed or unknown
  mode is ``unknown`` and the governed path refuses it before any save.
- R4: Core's declared save errors keep their bounded code through the real
  websocket client, never a provider message, and only for the save command.
- R5: the profile declares read-back-only recovery with rollback unavailable.

Every dashboard is a disposable synthetic dict. No network, no live Home Assistant.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering.clients.websocket import HomeAssistantWebSocketClient  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    DashboardProviderError,
    HomeAssistantApiError,
)
from ha_mcp_engineering.f3_dashboard.errors import RawEvidenceError  # noqa: E402
from ha_mcp_engineering.f3_dashboard.gateway import DashboardExecutionGateway  # noqa: E402
from ha_mcp_engineering.providers.core_dashboard import (  # noqa: E402
    SAVE_ERROR_CODES,
    CoreDashboardProvider,
    CoreDashboardSaver,
    DashboardSaveError,
    GovernedDashboardProvider,
    _governed_mode,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search.core_reads import ReadResult  # noqa: E402
from f3_dashboard_support import FakeCoreDashboards  # noqa: E402

SAVE = "lovelace/config/save"
URL_PATH = "operations"
CONFIG = {"title": "Synthetic", "views": [{"title": "One", "cards": []}]}
PROVIDER_TEXT = "provider-message-that-must-never-surface"
NEW_PROFILE = "core.dashboard_configuration_operation"


def settings() -> Settings:
    return Settings(
        ha_url="http://supervisor/core",
        ha_token="transport-test-token",
        access_secret="transport-test-access-secret",
        port=8100,
        audit_path="audit.jsonl",
        rate_limit_per_minute=120,
        rate_limit_burst=25,
        destructive_services=frozenset(),
        ha_timeout_seconds=1,
    )


class ScriptedWebSocket:
    """Replays Core's frames; ``on_auth_ok`` runs as ``auth_ok`` is delivered."""

    def __init__(self, messages, *, on_auth_ok=None) -> None:
        self.messages = list(messages)
        self.sent: list[dict] = []
        self.on_auth_ok = on_auth_ok

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def receive_json(self):
        value = self.messages.pop(0)
        if value.get("type") == "auth_ok" and self.on_auth_ok is not None:
            self.on_auth_ok()
        return value

    async def send_json(self, value):
        self.sent.append(value)

    def save_frames(self) -> list[dict]:
        return [frame for frame in self.sent if frame.get("type") == SAVE]


class ScriptedSession:
    def __init__(self, websocket) -> None:
        self.websocket = websocket

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def ws_connect(self, _url, *, timeout=None):
        return self.websocket


def success(result=None) -> list[dict]:
    return [
        {"type": "auth_required"},
        {"type": "auth_ok"},
        {"id": 1, "type": "result", "success": True, "result": result},
    ]


def failure(code: str, message: str = PROVIDER_TEXT) -> list[dict]:
    return [
        {"type": "auth_required"},
        {"type": "auth_ok"},
        {"id": 1, "type": "result", "success": False,
         "error": {"code": code, "message": message}},
    ]


class TransportCase(unittest.IsolatedAsyncioTestCase):
    """A real ``HomeAssistantWebSocketClient`` over a scripted websocket."""

    async def asyncSetUp(self) -> None:
        self.telemetry, token = begin_request("synthetic-HAMCP-641-r1")
        self.addCleanup(end_request, token)
        self.authorized = True
        self.calls = 0
        self.telemetry.core_dispatch_authorizer = self._authorizer
        self.client = HomeAssistantWebSocketClient(settings())
        self.sessions = MagicMock()

    def _authorizer(self):
        self.calls += 1
        return self.authorized

    def retire(self) -> None:
        self.authorized = False

    def script(self, messages, *, retire_at_auth_ok: bool = False) -> ScriptedWebSocket:
        websocket = ScriptedWebSocket(
            messages, on_auth_ok=self.retire if retire_at_auth_ok else None
        )
        self.sessions.return_value = ScriptedSession(websocket)
        return websocket

    async def command(self, payload):
        with patch(
            "ha_mcp_engineering.clients.websocket.aiohttp.ClientSession", self.sessions
        ):
            return await self.client.command(payload)

    def save_payload(self) -> dict:
        return {"type": SAVE, "url_path": URL_PATH, "config": deepcopy(CONFIG)}

    def saver(self) -> CoreDashboardSaver:
        return CoreDashboardSaver(command=self.command)


class R1AuthorityRecheckedBeforeTheSaveFrame(TransportCase):
    async def test_control_an_authorized_save_sends_exactly_one_frame(self):
        websocket = self.script(success(None))
        self.assertIsNone(await self.command(self.save_payload()))
        self.assertEqual(websocket.save_frames(), [{"id": 1, **self.save_payload()}])
        self.assertEqual(self.calls, 2)  # before connecting, and again after auth

    async def test_authority_retired_at_auth_ok_sends_no_save_frame(self):
        websocket = self.script(success(None), retire_at_auth_ok=True)
        with self.assertRaises(AuthorizationError) as raised:
            await self.command(self.save_payload())
        self.assertIs(raised.exception.call_not_sent, True)
        self.assertEqual(websocket.save_frames(), [])
        self.assertEqual(
            websocket.sent, [{"type": "auth", "access_token": "transport-test-token"}]
        )
        self.assertNotIn("provider_response_received", raised.exception.details)
        self.assertEqual(self.telemetry.error_code, "provider_unavailable")

    async def test_the_saver_reports_the_retired_save_as_not_dispatched(self):
        websocket = self.script(success(None), retire_at_auth_ok=True)
        with self.assertRaises(DashboardSaveError) as raised:
            await self.saver().save(url_path=URL_PATH, config=deepcopy(CONFIG), mode="storage")
        self.assertEqual(raised.exception.code, "unauthorized")
        self.assertIs(raised.exception.dispatched, False)
        self.assertIs(raised.exception.response_received, False)
        self.assertEqual(websocket.save_frames(), [])

    async def test_the_gateway_reports_setter_not_sent_and_falls_back_to_nothing(self):
        core = FakeCoreDashboards(CONFIG, url_path=URL_PATH)
        provider = GovernedDashboardProvider(core.native, self.saver(), core.core_runtime)
        gateway = DashboardExecutionGateway(provider, response_limit=60_000)
        preread = await gateway.preread(url_path=URL_PATH)
        websocket = self.script(success(None), retire_at_auth_ok=True)
        with self.assertRaises(DashboardProviderError) as raised:
            await gateway.write(
                url_path=URL_PATH,
                configuration={"title": "After", "views": []},
                config_hash=preread.config_hash,
                expected_provider_authority_evidence_hash=(
                    preread.operational_identity.authority.evidence_hash
                ),
            )
        details = raised.exception.details
        self.assertEqual(details["provider_failure_kind"], "setter_not_sent")
        self.assertIs(details["upstream_dispatch_occurred"], False)
        self.assertIs(details["provider_response_received"], False)
        self.assertEqual(details["reason"], "unauthorized")
        self.assertEqual(websocket.save_frames(), [])
        # No retry and no second route: one connection, no save elsewhere.
        self.assertEqual(self.sessions.call_count, 1)
        self.assertEqual(core.save_count, 0)
        self.assertEqual(core.read_count, 2)  # the pre-read and the pre-send re-read only


class R1RecheckIsScopedToTheSaveCommand(TransportCase):
    """Every other command keeps its frame sequence and authorizer-call count."""

    COMMANDS = (
        {"type": "system_log/list"},
        {"type": "lovelace/config"},
        {"type": "lovelace/config", "url_path": URL_PATH},
        {"type": "lovelace/dashboards/list"},
    )

    async def test_other_commands_make_one_authorizer_call_and_the_same_frames(self):
        for payload in self.COMMANDS:
            with self.subTest(command=payload["type"]):
                self.calls = 0
                websocket = self.script(success([]))
                self.assertEqual(await self.command(dict(payload)), [])
                self.assertEqual(self.calls, 1)
                self.assertEqual(
                    websocket.sent,
                    [
                        {"type": "auth", "access_token": "transport-test-token"},
                        {"id": 1, **payload},
                    ],
                )

    async def test_authority_retired_at_auth_ok_does_not_stop_another_command(self):
        for payload in self.COMMANDS:
            with self.subTest(command=payload["type"]):
                self.authorized = True
                self.calls = 0
                websocket = self.script(success([]), retire_at_auth_ok=True)
                self.assertEqual(await self.command(dict(payload)), [])
                self.assertEqual(self.calls, 1)
                self.assertEqual(websocket.sent[-1], {"id": 1, **payload})

    async def test_other_commands_keep_their_error_details(self):
        for code, error_type in (("config_not_found", HomeAssistantApiError),
                                 ("invalid_format", HomeAssistantApiError),
                                 ("error", HomeAssistantApiError)):
            with self.subTest(code=code):
                self.script(failure(code))
                with self.assertRaises(error_type) as raised:
                    await self.command({"type": "lovelace/config", "url_path": URL_PATH})
                self.assertNotIn("provider_error_code", raised.exception.details)
                self.assertIs(raised.exception.details["provider_response_received"], True)
                self.assertNotIn(PROVIDER_TEXT, json.dumps(raised.exception.details))


class R4DeclaredSaveErrorsKeepTheirCode(TransportCase):
    async def save(self):
        return await self.saver().save(url_path=URL_PATH, config=deepcopy(CONFIG), mode="storage")

    async def test_each_declared_core_error_reaches_the_saver_as_itself(self):
        self.assertEqual(
            SAVE_ERROR_CODES,
            {"config_not_found", "invalid_format", "error", "unauthorized"},
        )
        for code in sorted(SAVE_ERROR_CODES):
            with self.subTest(code=code):
                websocket = self.script(failure(code))
                with self.assertRaises(DashboardSaveError) as raised:
                    await self.save()
                self.assertEqual(raised.exception.code, code)
                self.assertIs(raised.exception.dispatched, True)
                self.assertIs(raised.exception.response_received, True)
                self.assertEqual(len(websocket.save_frames()), 1)
                self.assertNotIn(PROVIDER_TEXT, str(raised.exception))
                self.assertNotIn(PROVIDER_TEXT, repr(raised.exception.__cause__.details))

    async def test_the_gateway_names_each_code_and_never_the_provider_message(self):
        for code in sorted(SAVE_ERROR_CODES):
            with self.subTest(code=code):
                core = FakeCoreDashboards(CONFIG, url_path=URL_PATH)
                provider = GovernedDashboardProvider(core.native, self.saver(), core.core_runtime)
                gateway = DashboardExecutionGateway(provider, response_limit=60_000)
                preread = await gateway.preread(url_path=URL_PATH)
                self.script(failure(code))
                with self.assertRaises(DashboardProviderError) as raised:
                    await gateway.write(
                        url_path=URL_PATH,
                        configuration={"title": "After", "views": []},
                        config_hash=preread.config_hash,
                        expected_provider_authority_evidence_hash=(
                            preread.operational_identity.authority.evidence_hash
                        ),
                    )
                details = raised.exception.details
                self.assertEqual(details["upstream_error_code"], code.upper())
                self.assertIs(details["upstream_dispatch_occurred"], True)
                self.assertIs(details["provider_response_received"], True)
                self.assertNotIn(PROVIDER_TEXT, json.dumps(details))
                self.assertNotIn(PROVIDER_TEXT, str(raised.exception))

    async def test_an_undeclared_core_code_is_the_generic_error(self):
        for code in ("home_assistant_error", "not_found", "something_else", ""):
            with self.subTest(code=code):
                self.script(failure(code))
                with self.assertRaises(DashboardSaveError) as raised:
                    await self.save()
                self.assertIn(
                    raised.exception.code,
                    {"error", "config_not_found"} if code == "not_found" else {"error"},
                )
                self.assertNotIn(PROVIDER_TEXT, str(raised.exception))

    async def test_the_carried_code_is_bounded_to_the_declared_save_errors(self):
        self.script(failure("home_assistant_error"))
        with self.assertRaises(HomeAssistantApiError) as raised:
            await self.command(self.save_payload())
        self.assertNotIn("provider_error_code", raised.exception.details)
        self.script(failure("invalid_format"))
        with self.assertRaises(HomeAssistantApiError) as raised:
            await self.command(self.save_payload())
        self.assertEqual(raised.exception.details["provider_error_code"], "invalid_format")

    async def test_unauthorized_from_core_is_dispatched_and_answered(self):
        self.script(failure("unauthorized"))
        with self.assertRaises(AuthorizationError) as raised:
            await self.command(self.save_payload())
        self.assertIsNot(raised.exception.call_not_sent, True)
        self.assertIs(raised.exception.details["provider_response_received"], True)


class FakeSession:
    """Core's dashboard list and body, as ``CoreReadSession`` projects them."""

    def __init__(self, rows, config=None) -> None:
        self.rows = rows
        self.config = deepcopy(CONFIG if config is None else config)
        self.body_targets: list = []

    async def dashboard_rows(self):
        return ReadResult("dashboards", "complete", value=tuple(self.rows))

    async def dashboard_body(self, target):
        self.body_targets.append(target)
        return ReadResult(
            "dashboard_config", "complete", value=deepcopy(self.config),
            items=MappingProxyType({target: "read"}),
        )


def yaml_reader(**_kwargs):
    return SimpleNamespace(
        outcome="read", found=True, value=deepcopy(CONFIG), cause=None, limitations=(),
        not_read=(), redacted_field_count=0, redaction_categories=(), partial=False,
        sanitization_failed=False,
    )


def row(**fields) -> dict:
    return {"id": URL_PATH, "url_path": URL_PATH, **fields}


class R2OnlyAnExplicitStorageRowIsStorage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.telemetry, token = begin_request("synthetic-HAMCP-641-r2")
        self.addCleanup(end_request, token)

    def provider(self, rows) -> tuple[CoreDashboardProvider, FakeSession]:
        session = FakeSession(rows)
        provider = CoreDashboardProvider()
        provider.configure(settings(), lambda _reads: session, yaml_reader=yaml_reader)
        return provider, session

    async def test_control_a_row_that_states_storage_is_storage(self):
        provider, _session = self.provider([row(mode="storage")])
        raw = await provider.read_raw(url_path=URL_PATH)
        self.assertEqual(raw.mode, "storage")
        self.assertEqual(raw.config, CONFIG)

    async def test_a_row_that_states_yaml_is_yaml(self):
        provider, session = self.provider([row(mode="yaml", filename="ui-lovelace.yaml")])
        raw = await provider.read_raw(url_path=URL_PATH)
        self.assertEqual(raw.mode, "yaml")
        self.assertEqual(session.body_targets, [])  # read from its file, never from Core

    async def test_an_absent_malformed_or_unknown_mode_is_unknown(self):
        cases = {
            "absent": row(),
            "none": row(mode=None),
            "empty": row(mode=""),
            "number": row(mode=1),
            "list": row(mode=["storage"]),
            "mapping": row(mode={"mode": "storage"}),
            "unknown": row(mode="auto-generated"),
            "case": row(mode="Storage"),
            "padded": row(mode="storage "),
        }
        for name, listed in cases.items():
            with self.subTest(mode=name):
                provider, _session = self.provider([listed])
                raw = await provider.read_raw(url_path=URL_PATH)
                self.assertEqual(raw.mode, "unknown")

    async def test_the_default_dashboard_without_a_listed_row_is_not_storage(self):
        provider, _session = self.provider([])
        raw = await provider.read_raw(url_path="default")
        self.assertEqual(raw.mode, "unknown")

    async def test_the_default_dashboard_with_a_listed_storage_row_is_storage(self):
        provider, _session = self.provider(
            [{"id": "lovelace", "url_path": "lovelace", "mode": "storage"}]
        )
        raw = await provider.read_raw(url_path="default")
        self.assertEqual(raw.mode, "storage")

    def test_governed_mode_needs_stated_evidence(self):
        self.assertEqual(_governed_mode({"mode": "yaml"}), "yaml")
        self.assertEqual(_governed_mode({"mode": "storage", "row_mode": "storage"}), "storage")
        for body in (
            {"mode": "storage"},
            {"mode": "storage", "row_mode": None},
            {"mode": "storage", "row_mode": "yaml"},
            {"mode": "storage", "row_mode": "auto"},
            {},
        ):
            with self.subTest(body=body):
                self.assertEqual(_governed_mode(body), "unknown")

    async def test_the_public_read_is_unchanged(self):
        provider, _session = self.provider([row()])
        body = await provider._body(URL_PATH)
        self.assertEqual(body["mode"], "storage")  # the public tools' reported mode
        self.assertIsNone(body["row_mode"])


class R2TheGovernedPathRefusesAnUnknownModeBeforeAnySave(TransportCase):
    def gateway(self, session):
        provider = CoreDashboardProvider()
        provider.configure(settings(), lambda _reads: session, yaml_reader=yaml_reader)
        core = FakeCoreDashboards(CONFIG, url_path=URL_PATH)
        governed = GovernedDashboardProvider(provider, self.saver(), core.core_runtime)
        return DashboardExecutionGateway(governed, response_limit=60_000)

    async def write(self, gateway, preread):
        return await gateway.write(
            url_path=URL_PATH,
            configuration={"title": "After", "views": []},
            config_hash=preread.config_hash,
            expected_provider_authority_evidence_hash=(
                preread.operational_identity.authority.evidence_hash
            ),
        )

    async def test_control_an_explicit_storage_row_is_read_and_saved(self):
        gateway = self.gateway(FakeSession([row(mode="storage")]))
        preread = await gateway.preread(url_path=URL_PATH)
        self.assertEqual(preread.inventory[0].mode, "storage")
        websocket = self.script(success(None))
        await self.write(gateway, preread)
        self.assertEqual(len(websocket.save_frames()), 1)

    async def test_an_unstated_or_unknown_mode_is_refused_at_the_pre_read(self):
        cases = {
            "absent": row(),
            "none": row(mode=None),
            "malformed": row(mode=["storage"]),
            "unknown": row(mode="auto-generated"),
            "yaml": row(mode="yaml", filename="ui-lovelace.yaml"),
        }
        for name, listed in cases.items():
            with self.subTest(mode=name):
                self.sessions.reset_mock()
                gateway = self.gateway(FakeSession([listed]))
                with self.assertRaises(RawEvidenceError):
                    await gateway.preread(url_path=URL_PATH)
                self.assertEqual(self.sessions.call_count, 0)  # no connection, no frame

    async def test_a_listing_that_stops_stating_storage_sends_no_save(self):
        # The write re-reads Core just before the send; a row that no longer
        # states "storage" there is refused by name, whatever the pre-read saw.
        cases = {
            "absent": row(),
            "malformed": row(mode=7),
            "unknown": row(mode="auto-generated"),
            "yaml": row(mode="yaml", filename="ui-lovelace.yaml"),
        }
        for name, listed in cases.items():
            with self.subTest(mode=name):
                self.sessions.reset_mock()
                session = FakeSession([row(mode="storage")])
                gateway = self.gateway(session)
                preread = await gateway.preread(url_path=URL_PATH)
                session.rows = [listed]
                websocket = self.script(success(None))
                with self.assertRaises(DashboardProviderError) as raised:
                    await self.write(gateway, preread)
                # A YAML dashboard's file differs from the stored copy, so the
                # change check may fire first; either way nothing is sent.
                self.assertIn(
                    raised.exception.details["reason"],
                    {"dashboard_not_storage_mode", "dashboard_changed_before_save"},
                )
                self.assertEqual(
                    raised.exception.details["provider_failure_kind"], "setter_not_sent"
                )
                self.assertIs(raised.exception.details["upstream_dispatch_occurred"], False)
                self.assertEqual(websocket.sent, [])
                self.assertEqual(self.sessions.call_count, 0)
        self.sessions.reset_mock()
        session = FakeSession([row(mode="storage")])
        gateway = self.gateway(session)
        preread = await gateway.preread(url_path=URL_PATH)
        session.rows = [row(mode="auto-generated")]
        self.script(success(None))
        with self.assertRaises(DashboardProviderError) as raised:
            await self.write(gateway, preread)
        self.assertEqual(raised.exception.details["reason"], "dashboard_not_storage_mode")

    async def test_the_default_dashboard_is_refused_by_name_when_unlisted(self):
        gateway = self.gateway(FakeSession([]))
        with self.assertRaises(RawEvidenceError):
            await gateway.preread(url_path="default")
        with self.assertRaises(DashboardProviderError) as raised:
            await gateway.write(
                url_path="default", configuration={"title": "x", "views": []},
                config_hash="0" * 64, expected_provider_authority_evidence_hash="0" * 64,
            )
        self.assertEqual(raised.exception.details["reason"], "dashboard_default_not_updatable")
        self.assertEqual(self.sessions.call_count, 0)


class R5RecoveryIsReadBackOnly(unittest.TestCase):
    def test_the_profile_declares_read_back_only_recovery(self):
        from ha_mcp_engineering.ha_core_readmission import profiles

        text = Path(profiles.__file__).read_text(encoding="utf-8")
        block = text[text.index(f'"{NEW_PROFILE}"'):]
        block = block[: block.index("predispatch")]
        self.assertIn(
            '"recovery": "exact_readback_only_rollback_unavailable_never_retried"', block
        )
        self.assertNotRegex(block, r"pre_image|rollback_plan")
        self.assertEqual(len(re.findall(r"pre_image_rollback_plan_never_automatic", text)), 0)

    def test_the_adapter_declares_no_rollback_and_prepares_none(self):
        from ha_mcp_engineering.f3_dashboard.adapter import DashboardUpdateAdapter

        capabilities = DashboardUpdateAdapter.capabilities
        self.assertIs(capabilities.rollback_supported, False)
        self.assertIs(capabilities.readback_recovery_supported, True)
        adapter = DashboardUpdateAdapter(gateway=None, artifacts=None)
        prepared = asyncio.run(
            adapter.prepare_rollback(object(), expected_current_fingerprint="0" * 64)
        )
        self.assertIsNone(prepared)


if __name__ == "__main__":
    unittest.main()
