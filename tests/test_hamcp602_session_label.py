"""HAMCP-602 (D8): a bounded, screened, non-authoritative session label.

A client may send ``X-Session-Label``. Engineering keeps it only when it is
at most 64 characters of ``[A-Za-z0-9._:-]`` and passes the strict credential
scan (the X-Request-ID screen), and records it in the audit log next to
``session_label_authoritative: false``. Any client can claim any label, so it
never feeds an authority, rate or approval decision; a rejected value is
dropped and never recorded. Per-client authentication is HAMCP-616, later.
No live Home Assistant; no secret is printed.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

import httpx  # noqa: E402

import hamcp162_synthetic as syn  # noqa: E402
from ha_mcp_engineering import request_context as RC  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger, AuditRecord  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from test_hamcp191_families import plain_settings  # noqa: E402

LABEL = "claude-desktop.session:7"


def refused_labels() -> dict[str, str]:
    return {
        "jwt": syn.jwt("hamcp602 label"),
        "matter_payload": syn.matter_payload(syn.needle("hamcp602 matter")),
        "token_assignment": syn.assign("token", syn.needle("hamcp602 assign"), ":"),
        "over_64": "a" * 65,
        "space": "two words",
        "slash": "a/b",
        "newline": "label\nsecond",
        "non_ascii": "café",
        "empty": "",
    }


class SessionLabelScreenTests(unittest.TestCase):
    def test_ordinary_labels_are_kept(self):
        for label in (LABEL, "a", "x" * 64, "Claude_Code-2.1", "0123456789"):
            with self.subTest(label=label):
                self.assertEqual(
                    RC.screened_session_label(label, known_secrets=(syn.needle("hamcp602 known"),)),
                    label,
                )

    def test_refused_labels_are_dropped(self):
        for kind, label in refused_labels().items():
            with self.subTest(kind=kind):
                self.assertIsNone(RC.screened_session_label(label))
        self.assertIsNone(RC.screened_session_label(None))

    def test_a_configured_secret_is_dropped_only_when_known(self):
        secret = syn.needle("hamcp602 configured")
        self.assertEqual(RC.screened_session_label(secret), secret)
        self.assertIsNone(RC.screened_session_label(secret, known_secrets=("", secret)))

    def test_the_label_is_not_the_request_id_and_starts_unset(self):
        telemetry, token = RC.begin_request(None)
        self.addCleanup(RC.end_request, token)
        self.assertIsNone(telemetry.session_label)


class AuditRecordLabelTests(unittest.TestCase):
    def record(self, **kwargs) -> dict:
        return AuditRecord(
            request_id="req", tool_name="get_health", capability_classification=None,
            operation_category=None, access="read", authenticated=True,
            caller_id="abc123abc123", **kwargs,
        ).as_dict()

    def test_a_label_is_recorded_as_non_authoritative(self):
        data = self.record(session_label=LABEL, session_label_authoritative=False)
        self.assertEqual(data["session_label"], LABEL)
        self.assertIs(data["session_label_authoritative"], False)

    def test_no_label_leaves_the_record_shape_unchanged(self):
        data = self.record()
        self.assertNotIn("session_label", data)
        self.assertNotIn("session_label_authoritative", data)

    def test_the_authoritative_marker_defaults_to_false(self):
        self.assertIs(self.record(session_label=LABEL)["session_label_authoritative"], False)


class GatewaySessionLabelTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, label, *, content=None):
        async def app(scope, receive, send):
            await receive()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b"{}"})

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = plain_settings()
        audit = Path(temp.name) / "audit.jsonl"
        gateway = AuthenticatedMcpGateway(
            app, settings, AuditLogger(str(audit), settings.access_secret),
            core_runtime=type("Core", (), {"acquire": Mock(return_value=None)})(),
        )
        headers = {} if label is None else {"x-session-label": label}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gateway), base_url="http://127.0.0.1:8100"
        ) as client:
            if content is None:
                request = client.post(
                    "/" + settings.access_secret + "/mcp", headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "get_health", "arguments": {}}},
                )
            else:
                request = client.post(
                    "/" + settings.access_secret + "/mcp", headers=headers, content=content)
            response = await request
        text = audit.read_text(encoding="utf-8") if audit.exists() else ""
        self.records = [json.loads(line) for line in text.splitlines() if line.strip()]
        event = "tool_call" if content is None else "mcp_request"
        calls = [r for r in self.records if r.get("event") == event]
        self.assertEqual(len(calls), 1, self.records)
        return response, calls[0], text

    async def test_an_ordinary_label_reaches_the_audit_record_as_non_authoritative(self):
        response, record, _ = await self.send(LABEL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(record["session_label"], LABEL)
        self.assertIs(record["session_label_authoritative"], False)

    async def test_a_refused_label_is_dropped_and_never_recorded(self):
        for kind, label in refused_labels().items():
            if kind in {"newline", "non_ascii"}:
                continue  # not representable as an HTTP header value in the client
            with self.subTest(kind=kind):
                response, record, text = await self.send(label)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("session_label", record)
                self.assertNotIn("session_label", text)
                if label:
                    self.assertNotIn(label, text)
                    self.assertNotIn(label, response.text)
                    self.assertNotIn(label, json.dumps(dict(response.headers)))

    async def test_a_label_on_an_authenticated_failed_request_is_non_authoritative(self):
        _, record, _ = await self.send(LABEL, content=b"{not json")
        self.assertEqual(record["session_label"], LABEL)
        self.assertIs(record["session_label_authoritative"], False)
        _, dropped, text = await self.send("two words", content=b"{not json")
        self.assertNotIn("session_label", dropped)
        self.assertNotIn("two words", text)
        _, bare, _ = await self.send(None, content=b"{not json")
        self.assertNotIn("session_label", bare)

    async def test_the_configured_secrets_as_a_label_are_dropped(self):
        settings = plain_settings()
        for secret in (settings.ha_token, settings.access_secret):
            _, record, text = await self.send(secret)
            self.assertNotIn("session_label", record)
            self.assertNotIn(secret, text)

    async def test_no_label_leaves_audit_records_without_the_fields(self):
        _, record, text = await self.send(None)
        self.assertNotIn("session_label", record)
        self.assertNotIn("session_label_authoritative", record)
        self.assertNotIn("session_label", text)

    async def test_the_label_never_changes_the_caller_id_or_the_outcome(self):
        _, with_label, _ = await self.send(LABEL)
        _, other_label, _ = await self.send("some-other-client")
        _, without, _ = await self.send(None)
        for record in (with_label, other_label):
            self.assertEqual(record["caller_id"], without["caller_id"])
            self.assertEqual(record["result_status"], without["result_status"])
            self.assertEqual(record["error_code"], without["error_code"])
            self.assertEqual(record["authenticated"], without["authenticated"])

    async def test_the_label_never_gives_a_client_a_new_rate_allowance(self):
        async def app(scope, receive, send):
            await receive()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b"{}"})

        for first, second in ((None, LABEL), (LABEL, "some-other-client"), (LABEL, LABEL)):
            with self.subTest(first=first, second=second):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                base = plain_settings()
                settings = dataclasses.replace(base, rate_limit_per_minute=1, rate_limit_burst=1)
                audit = Path(temp.name) / "audit.jsonl"
                gateway = AuthenticatedMcpGateway(
                    app, settings, AuditLogger(str(audit), settings.access_secret),
                    core_runtime=type("Core", (), {"acquire": Mock(return_value=None)})(),
                )
                statuses = []
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=gateway), base_url="http://127.0.0.1:8100"
                ) as client:
                    for label in (first, second):
                        headers = {} if label is None else {"x-session-label": label}
                        response = await client.post(
                            "/" + settings.access_secret + "/mcp", headers=headers,
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "get_health", "arguments": {}}},
                        )
                        statuses.append(response.status_code)
                self.assertEqual(statuses, [200, 429])
                records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line.strip()]
                calls = [r for r in records if r.get("event") == "tool_call"]
                self.assertEqual(len(calls), 1, records)
                if first is not None:
                    self.assertEqual(calls[0]["session_label"], first)
                    self.assertIs(calls[0]["session_label_authoritative"], False)
                limited = [r for r in records if r.get("event") == "rate_limited"]
                self.assertEqual(len(limited), 1, records)
                self.assertEqual(limited[0]["caller_id"], calls[0]["caller_id"])
                self.assertNotIn("session_label", limited[0])


if __name__ == "__main__":
    unittest.main()
