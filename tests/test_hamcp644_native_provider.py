"""HAMCP-644: the code-owned native reload, restart and backup provider.

Offline.  A fake WebSocket client records every command, so each test proves
exactly what was, and was not, sent to Core.
"""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.providers import native_operational as native  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalError,
    NativeOperationalProvider,
)
from ha_mcp_engineering.request_context import observe_provider_send  # noqa: E402

SECRET_PASSWORD = "synthetic-backup-password-0001"


class FakeWebSocket:
    def __init__(self, responses=None, fail_on=None):
        self.sent = []
        self.responses = responses or {}
        self.fail_on = fail_on or {}

    async def command(self, payload):
        self.sent.append(dict(payload))
        failure = self.fail_on.get(payload["type"])
        if failure is not None:
            raise failure
        return self.responses.get(payload["type"], {})

    def writes(self):
        return [p for p in self.sent if p["type"] in {"call_service", "backup/generate"}]


def backup_responses(agents=("hassio.local", "backup.local"), password=SECRET_PASSWORD):
    return {
        "backup/agents/info": {"agents": [{"agent_id": a} for a in agents]},
        "backup/config/info": {"config": {"create_backup": {"password": password}}},
        "backup/generate": {"backup_job_id": "job-0001"},
    }


class Harness:
    def __init__(self):
        self.order = []
        self.marks = 0

    def before(self):
        self.order.append("before")

    async def run(self, ws, call):
        def observer():
            self.marks += 1
            self.order.append("mark")

        with observe_provider_send(observer):
            return await call(NativeOperationalProvider(ws))


class ClosedPayloadTests(unittest.TestCase):
    def test_reload_payload_covers_exactly_the_reviewed_domains(self):
        self.assertEqual(
            set(native.NATIVE_RELOAD_DOMAINS),
            {"automation", "script", "input_boolean", "input_number"},
        )
        for domain in native.NATIVE_RELOAD_DOMAINS:
            with self.subTest(domain=domain):
                self.assertEqual(
                    native.reload_payload(domain),
                    {"type": "call_service", "domain": domain, "service": "reload"},
                )

    def test_reload_payload_refuses_everything_else(self):
        for target in (
            "", None, 7, "homeassistant", "automation.reload", "config_entry",
            "light", "Automation", " automation", "automation\n", "all",
            "input_select", "../automation", {"domain": "automation"},
        ):
            with self.subTest(target=target), self.assertRaises(NativeOperationalError) as raised:
                native.reload_payload(target)
            self.assertEqual(raised.exception.category, "invalid_request")
            self.assertFalse(raised.exception.dispatched)

    def test_restart_payload_is_the_one_homeassistant_restart(self):
        self.assertEqual(
            native.restart_payload(),
            {"type": "call_service", "domain": "homeassistant", "service": "restart"},
        )

    def test_backup_payload_is_closed(self):
        payload = native.backup_payload(
            "Nightly 1", agent_id="backup.local", password=SECRET_PASSWORD
        )
        self.assertEqual(
            set(payload),
            {"type", "name", "agent_ids", "include_homeassistant",
             "include_database", "include_all_addons", "password"},
        )
        self.assertEqual(payload["agent_ids"], ["backup.local"])
        self.assertIs(payload["include_all_addons"], False)
        supervised = native.backup_payload(
            "Nightly 1", agent_id="hassio.local", password=SECRET_PASSWORD
        )
        self.assertIs(supervised["include_all_addons"], True)

    def test_backup_payload_refuses_unsafe_input(self):
        for name in ("", " x", "x ", "../x", "a/b", "a\\b", "x" * 97, "-x", None, 5,
                     "a..b", "name\n", "name;rm"):
            with self.subTest(name=name), self.assertRaises(NativeOperationalError):
                native.backup_payload(name, agent_id="backup.local", password="p")
        for agent in ("", "cloud.nabucasa", "hassio.local ", None, "backup.local,hassio.local"):
            with self.subTest(agent=agent), self.assertRaises(NativeOperationalError):
                native.backup_payload("ok", agent_id=agent, password="p")
        for password in ("", None, 5):
            with self.subTest(password=password), self.assertRaises(NativeOperationalError):
                native.backup_payload("ok", agent_id="backup.local", password=password)


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_evidence_is_code_owned_and_probe_makes_no_call(self):
        ws = FakeWebSocket()
        provider = NativeOperationalProvider(ws)
        for operation in native.NATIVE_OPERATIONS:
            with self.subTest(operation=operation):
                evidence = (await provider.probe(operation)).as_dict()
                self.assertEqual(evidence, native.native_provider_evidence(operation))
                self.assertEqual(evidence["provider"], native.NATIVE_PROVIDER)
                self.assertEqual(evidence["fallback"], "none")
                self.assertIs(evidence["fallback_occurred"], False)
                self.assertNotIn("ha_", " ".join(map(str, evidence["argument_constraints"])))
        self.assertEqual(ws.sent, [])

    async def test_probe_and_evidence_refuse_unknown_operations(self):
        provider = NativeOperationalProvider(FakeWebSocket())
        for operation in ("restart_addon", "ha_restart", "", "create_backup"):
            with self.subTest(operation=operation):
                with self.assertRaises(NativeOperationalError):
                    await provider.probe(operation)
                with self.assertRaises(ValueError):
                    native.native_provider_evidence(operation)

    def test_evidence_names_no_ha_mcp_tool(self):
        for operation in native.NATIVE_OPERATIONS:
            text = repr(native.native_provider_evidence(operation))
            for tool in ("ha_reload_core", "ha_restart", "ha_manage_backup", "ha_get_app"):
                self.assertNotIn(tool, text)


class DispatchOrderingTests(unittest.IsolatedAsyncioTestCase):
    async def test_reload_sends_once_after_before_dispatch_and_mark(self):
        ws = FakeWebSocket()
        harness = Harness()
        result = await harness.run(
            ws, lambda p: p.reload("script", before_dispatch=harness.before)
        )
        self.assertEqual(harness.order, ["before", "mark"])
        self.assertEqual(
            ws.sent, [{"type": "call_service", "domain": "script", "service": "reload"}]
        )
        self.assertTrue(result.provider_response_received)
        self.assertEqual(result.response["service"], "script.reload")

    async def test_restart_sends_once_after_before_dispatch_and_mark(self):
        ws = FakeWebSocket()
        harness = Harness()
        await harness.run(ws, lambda p: p.restart_home_assistant(before_dispatch=harness.before))
        self.assertEqual(harness.order, ["before", "mark"])
        self.assertEqual(
            ws.sent,
            [{"type": "call_service", "domain": "homeassistant", "service": "restart"}],
        )

    async def test_invalid_target_sends_nothing_and_never_marks(self):
        ws = FakeWebSocket()
        harness = Harness()
        with self.assertRaises(NativeOperationalError) as raised:
            await harness.run(ws, lambda p: p.reload("light", before_dispatch=harness.before))
        self.assertEqual((ws.sent, harness.order, harness.marks), ([], [], 0))
        self.assertFalse(raised.exception.dispatched)

    async def test_before_dispatch_failure_propagates_and_nothing_is_sent(self):
        class Refused(RuntimeError):
            pass

        def refuse():
            raise Refused()

        for call in (
            lambda p: p.reload("automation", before_dispatch=refuse),
            lambda p: p.restart_home_assistant(before_dispatch=refuse),
            lambda p: p.create_full_backup("Nightly", before_dispatch=refuse),
        ):
            ws = FakeWebSocket(backup_responses())
            harness = Harness()
            with self.assertRaises(Refused):
                await harness.run(ws, call)
            self.assertEqual(ws.writes(), [])
            self.assertEqual(harness.marks, 0)

    async def test_async_before_dispatch_is_awaited_before_the_send(self):
        order = []

        async def before():
            order.append("before")

        class Ws(FakeWebSocket):
            async def command(self, payload):
                order.append("send")
                return await super().command(payload)

        await NativeOperationalProvider(Ws()).restart_home_assistant(before_dispatch=before)
        self.assertEqual(order, ["before", "send"])


class FailureClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def dispatch(self, failure):
        ws = FakeWebSocket(fail_on={"call_service": failure})
        harness = Harness()
        with self.assertRaises(NativeOperationalError) as raised:
            await harness.run(
                ws, lambda p: p.reload("automation", before_dispatch=harness.before)
            )
        # One send, never retried, whatever the failure.
        self.assertEqual(len(ws.writes()), 1)
        self.assertEqual(harness.marks, 1)
        self.assertTrue(raised.exception.dispatched)
        return raised.exception

    async def test_transport_failures_after_the_send_are_indeterminate(self):
        for failure in (
            HomeAssistantTimeoutError("t"),
            HomeAssistantUnavailableError("u"),
            AuthorizationError("a"),
            HomeAssistantApiError("e"),
        ):
            with self.subTest(failure=type(failure).__name__):
                error = await self.dispatch(failure)
                self.assertEqual(error.category, "indeterminate_dispatch")

    async def test_a_closed_socket_after_the_send_is_indeterminate(self):
        # aiohttp raises TypeError (WSMessageTypeError) for a non-text frame;
        # the real lane showed the client lets it out unclassified.
        for failure in (TypeError("closed"), ValueError("bad frame")):
            with self.subTest(failure=type(failure).__name__):
                error = await self.dispatch(failure)
                self.assertEqual(error.category, "indeterminate_dispatch")

    async def test_a_closed_socket_on_a_read_sends_nothing(self):
        ws = FakeWebSocket(
            responses=backup_responses(),
            fail_on={"backup/agents/info": TypeError("closed")},
        )
        with self.assertRaises(NativeOperationalError) as raised:
            await NativeOperationalProvider(ws).create_full_backup(
                "lane-backup", before_dispatch=lambda: None
            )
        self.assertEqual(raised.exception.category, "provider_unavailable")
        self.assertFalse(raised.exception.dispatched)
        self.assertEqual(ws.writes(), [])

    async def test_a_proven_unwritten_frame_is_not_dispatched(self):
        ws = FakeWebSocket(
            fail_on={"call_service": AuthorizationError("a", call_not_sent=True)}
        )
        with self.assertRaises(NativeOperationalError) as raised:
            await NativeOperationalProvider(ws).restart_home_assistant(
                before_dispatch=lambda: None
            )
        self.assertEqual(raised.exception.category, "permission_failure")
        self.assertFalse(raised.exception.dispatched)
        self.assertEqual(len(ws.writes()), 1)

    async def test_call_not_sent_must_be_literally_true(self):
        error = HomeAssistantApiError("e")
        error.call_not_sent = "yes"
        ws = FakeWebSocket(fail_on={"call_service": error})
        with self.assertRaises(NativeOperationalError) as raised:
            await NativeOperationalProvider(ws).restart_home_assistant(
                before_dispatch=lambda: None
            )
        self.assertEqual(raised.exception.category, "indeterminate_dispatch")
        self.assertTrue(raised.exception.dispatched)

    async def test_a_confirmed_provider_response_is_a_rejection(self):
        error = await self.dispatch(
            HomeAssistantApiError("e", details={"provider_response_received": True})
        )
        self.assertEqual(error.category, "operation_rejected")

    async def test_unconfirmed_details_never_prove_a_rejection(self):
        for details in ({"provider_response_received": "true"}, {"provider_response_received": 1},
                        {"provider_response_received": False}, {}, None):
            with self.subTest(details=details):
                error = await self.dispatch(HomeAssistantApiError("e", details=details))
                self.assertEqual(error.category, "indeterminate_dispatch")

    async def test_error_text_carries_no_provider_content(self):
        error = await self.dispatch(
            HomeAssistantApiError("secret-token-text", details={"provider_response_received": True})
        )
        self.assertNotIn("secret-token-text", str(error))
        self.assertNotIn("secret-token-text", repr(error))


class BackupTests(unittest.IsolatedAsyncioTestCase):
    async def create(self, responses=None, fail_on=None, name="Nightly 1"):
        ws = FakeWebSocket(responses if responses is not None else backup_responses(), fail_on)
        harness = Harness()
        try:
            result = await harness.run(
                ws, lambda p: p.create_full_backup(name, before_dispatch=harness.before)
            )
        except NativeOperationalError as exc:
            return ws, harness, exc
        return ws, harness, result

    async def test_reads_first_then_one_closed_generate(self):
        ws, harness, result = await self.create()
        self.assertEqual(
            [p["type"] for p in ws.sent],
            ["backup/agents/info", "backup/config/info", "backup/generate"],
        )
        self.assertEqual(harness.order, ["before", "mark"])
        generate = ws.sent[-1]
        self.assertEqual(generate["agent_ids"], ["hassio.local"])
        self.assertIs(generate["include_all_addons"], True)
        self.assertEqual(result.operation_id, "job-0001")
        self.assertEqual(result.name, "Nightly 1")
        self.assertIsNone(result.backup_id)

    async def test_core_only_install_uses_the_local_agent_without_addons(self):
        ws, _, _ = await self.create(backup_responses(agents=("backup.local",)))
        generate = ws.sent[-1]
        self.assertEqual(generate["agent_ids"], ["backup.local"])
        self.assertIs(generate["include_all_addons"], False)
        self.assertIs(generate["include_database"], False)

    async def test_no_known_agent_means_unavailable_and_no_send(self):
        for agents in ((), ("cloud.nabucasa",), ("hassio.local.x",)):
            with self.subTest(agents=agents):
                ws, harness, error = await self.create(backup_responses(agents=agents))
                self.assertEqual(error.category, "provider_unavailable")
                self.assertFalse(error.dispatched)
                self.assertEqual((ws.writes(), harness.order), ([], []))

    async def test_missing_default_password_refuses_before_any_send(self):
        for password in (None, "", 5):
            with self.subTest(password=password):
                ws, harness, error = await self.create(backup_responses(password=password))
                self.assertEqual(error.category, "backup_password_unavailable")
                self.assertFalse(error.dispatched)
                self.assertEqual((ws.writes(), harness.order), ([], []))

    async def test_malformed_reads_refuse_before_any_send(self):
        for responses in (
            {**backup_responses(), "backup/agents/info": {"agents": "x"}},
            {**backup_responses(), "backup/agents/info": []},
            {**backup_responses(), "backup/config/info": {"config": []}},
        ):
            ws, harness, error = await self.create(responses)
            self.assertFalse(error.dispatched)
            self.assertEqual((ws.writes(), harness.order), ([], []))

    async def test_read_failures_are_categorised_and_never_dispatched(self):
        for failure, category in (
            (AuthorizationError("a"), "permission_failure"),
            (HomeAssistantTimeoutError("t"), "provider_timeout"),
            (HomeAssistantUnavailableError("u"), "provider_unavailable"),
            (HomeAssistantApiError("e"), "provider_error"),
        ):
            with self.subTest(category=category):
                ws, harness, error = await self.create(fail_on={"backup/agents/info": failure})
                self.assertEqual(error.category, category)
                self.assertFalse(error.dispatched)
                self.assertEqual((ws.writes(), harness.order), ([], []))

    async def test_unsafe_name_is_refused_before_any_read_result_is_used_to_send(self):
        ws, harness, error = await self.create(name="../escape")
        self.assertEqual(error.category, "invalid_request")
        self.assertEqual((ws.writes(), harness.order), ([], []))

    async def test_a_bad_job_id_after_the_send_is_invalid_response_dispatched(self):
        for job in (None, "", 7, "a b", "x" * 161, "job;rm"):
            with self.subTest(job=job):
                responses = backup_responses()
                responses["backup/generate"] = {"backup_job_id": job}
                ws, _, error = await self.create(responses)
                self.assertEqual(error.category, "invalid_response")
                self.assertTrue(error.dispatched)
                self.assertEqual(len(ws.writes()), 1)

    async def test_generate_failure_is_indeterminate_and_sent_once(self):
        ws, _, error = await self.create(fail_on={"backup/generate": HomeAssistantTimeoutError("t")})
        self.assertEqual(error.category, "indeterminate_dispatch")
        self.assertTrue(error.dispatched)
        self.assertEqual(len(ws.writes()), 1)

    async def test_the_password_never_appears_in_results_or_errors(self):
        ws, _, result = await self.create()
        self.assertNotIn(SECRET_PASSWORD, repr(result))
        ws, _, error = await self.create(fail_on={"backup/generate": HomeAssistantApiError("e")})
        self.assertNotIn(SECRET_PASSWORD, repr(error))
        self.assertNotIn(SECRET_PASSWORD, str(error))
        self.assertNotIn(SECRET_PASSWORD, repr(native.native_provider_evidence("create_full_backup")))


class ClosedSurfaceTests(unittest.TestCase):
    def test_module_has_no_generic_service_or_forwarding_entry_point(self):
        provider = NativeOperationalProvider(FakeWebSocket())
        public = {n for n in dir(provider) if not n.startswith("_")}
        self.assertEqual(
            public,
            {"websocket_client", "health_snapshot", "probe", "reload",
             "restart_home_assistant", "create_full_backup",
             # HAMCP-713: the backup's two reads, split out for the F3 window.
             "read_backup_inputs",
             # HAMCP-809: the add-on-only backup before an add-on update; one
             # closed backup/generate payload naming the exact slug.
             "create_addon_backup",
             # HAMCP-809 R1-01: the read-only backup/details check that the
             # backup holds the add-on before its update is sent.
             "read_addon_backup_contents"},
        )

    def test_source_names_no_ha_mcp_machinery(self):
        source = (ROOT / "hass_mcp_engineering_beta/ha_mcp_engineering/providers/native_operational.py").read_text()
        for needle in ("McpReadGatewayTransport", "upstream_tool_policy", "ha_manage_backup",
                       "ha_reload_core", "ha_get_app", "parse_upstream_dashboard_endpoint"):
            self.assertNotIn(needle, source)

    def test_health_snapshot_is_truthful_and_fallback_free(self):
        snapshot = NativeOperationalProvider(FakeWebSocket()).health_snapshot()
        self.assertEqual(snapshot["provider"], native.NATIVE_PROVIDER)
        self.assertEqual(snapshot["fallback"], "none")
        self.assertEqual(snapshot["fallback_count"], 0)


if __name__ == "__main__":
    unittest.main()
