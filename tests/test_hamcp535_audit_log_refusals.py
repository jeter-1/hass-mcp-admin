"""HAMCP-535: every get_audit_log argument refusal is a structured failure.

A refusal used to be raised inside the tool. The SDK wrapped it as tool error
text, so the client saw ``isError: true`` with no closed code and the gateway
audited ``internal_server_error``. These tests walk every refusal through the
served path (the real FastMCP streamable app behind the authenticated
gateway) and prove the closed code and its field/reason details reach the
client body with ``isError: false``, the audit record carries the same code,
and the refusal stops before any work its arguments did not need. A refusal
of the cursor's own integrity stops before the log is touched; a cursor the
log no longer matches is detected by reading only what that check needs, and
no record content is returned or audited. Success through the same path is
unchanged byte for byte.
"""

from __future__ import annotations

import ast
import builtins
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP
from tests.same_thread_asgi_client import SameThreadAsgiTestClient
from tests.support.audit_pages import split_audit_page
from tests.support.process_isolation import restore_after_class

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.errors import ErrorCode, error_definition  # noqa: E402
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

SECRET = "hamcp535-synthetic-gateway-secret"
MARKER = "hamcp535-record-content-marker"
CURSOR_MARKER = "hamcp535-synthetic-cursor-marker"
_REAL_OPEN = builtins.open
_REAL_EXISTS = os.path.exists


def _settings(gateway_audit: Path) -> Settings:
    return Settings(
        ha_url="http://ha.example.invalid",
        ha_token="synthetic-token",
        access_secret=SECRET,
        port=8100,
        audit_path=str(gateway_audit),
        rate_limit_per_minute=10_000,
        rate_limit_burst=1_000,
        destructive_services=frozenset(),
        governance_path=str(gateway_audit.parent / "governance"),
        prewarm_enabled=False,
    )


def _record(index: int, fill: str = "a") -> dict:
    return {
        "event": "tool_call",
        "tool_name": "synthetic_tool",
        "result_status": "success",
        "timestamp": f"2026-01-01T00:00:{index:02d}Z",
        "parameters": {"marker": f"{MARKER}-{index:03d}", "fill": fill * 40},
    }


def _lines(records) -> list[str]:
    return [json.dumps(record, sort_keys=True) + "\n" for record in records]


class AuditLogRefusalServedPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        cls.directory = tempfile.TemporaryDirectory()
        cls.gateway_audit = Path(cls.directory.name) / "gateway-audit.jsonl"
        server = FastMCP(
            "hamcp535-served-path-test",
            host="127.0.0.1",
            port=8100,
            streamable_http_path="/mcp",
            stateless_http=True,
        )
        tool = registered_tools(get_registered_server())["get_audit_log"]
        server.tool(
            name=tool.name,
            description=tool.description,
            annotations=tool.annotations,
        )(tool.fn)
        gateway = AuthenticatedMcpGateway(
            server.streamable_http_app(),
            _settings(cls.gateway_audit),
            AuditLogger(str(cls.gateway_audit), SECRET),
        )
        cls.client_context = SameThreadAsgiTestClient(
            gateway,
            lifespan_app=gateway.app,
            base_url="http://127.0.0.1:8100",
        )
        cls.client = cls.client_context.__enter__()
        cls.sequence = 0

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.directory.cleanup()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # The log the tool reads is separate from the gateway's own audit, so
        # the gateway's records never move a cursor under test.
        self.log = Path(directory.name) / "audit.jsonl"
        environment = patch.dict(os.environ, {"AUDIT_PATH": str(self.log)})
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, records, mode: str = "w") -> list[str]:
        lines = _lines(records)
        with _REAL_OPEN(self.log, mode, encoding="utf-8") as stream:
            stream.writelines(lines)
        return lines

    def rpc(self, arguments: dict):
        type(self).sequence += 1
        request_id = f"hamcp535-request-{type(self).sequence:04d}"
        response = self.client.post(
            f"/{SECRET}/mcp",
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "get_audit_log", "arguments": arguments},
            },
            headers={
                "accept": "application/json, text/event-stream",
                "content-type": "application/json",
                "x-request-id": request_id,
            },
        )
        self.assertEqual(response.status_code, 200)
        line = next(
            row
            for row in response.text.replace("\r", "").splitlines()
            if row.startswith("data: ")
        )
        return request_id, response.text, json.loads(line.removeprefix("data: "))

    def audit_record(self, request_id: str) -> tuple[dict, str]:
        rows = self.gateway_audit.read_text(encoding="utf-8").splitlines()
        row = next(
            row for row in reversed(rows) if json.loads(row).get("request_id") == request_id
        )
        return json.loads(row), row

    def cursor(self, event: str = "") -> str:
        """A real next_cursor, taken from a served page of the current log."""

        _, _, mcp = self.rpc({"lines": 1, "event": event})
        page = split_audit_page(mcp["result"]["content"][0]["text"])[1]
        self.assertIsInstance(page["next_cursor"], str)
        return page["next_cursor"]

    def refused(self, arguments: dict, code: ErrorCode, details: dict, *, reads: dict):
        """Call through the served path and prove one structured refusal.

        ``reads`` names, for each observable kind of work, whether this
        refusal is allowed to reach it: ``exists`` (a stat of the log path),
        ``open`` (opening the log), ``parse`` (parsing a log row) and
        ``summary`` (computing a summary). Work outside that set must not run.
        """

        touched = {"exists": 0, "open": 0, "parse": 0, "summary": 0}
        real_parse = compatibility._parsed_audit_record

        def exists(path):
            if os.fspath(path) == str(self.log):
                touched["exists"] += 1
            return _REAL_EXISTS(path)

        def opened(path, *args, **kwargs):
            touched["open"] += 1
            return _REAL_OPEN(path, *args, **kwargs)

        def parse(row):
            touched["parse"] += 1
            return real_parse(row)

        def summary(event):
            touched["summary"] += 1
            raise AssertionError("a refused call computed a summary")

        with patch.object(compatibility.os.path, "exists", side_effect=exists), \
                patch.object(compatibility, "open", side_effect=opened, create=True), \
                patch.object(compatibility, "_parsed_audit_record", side_effect=parse), \
                patch.object(compatibility, "_audit_summary", side_effect=summary):
            request_id, text, mcp = self.rpc(arguments)

        # The client sees the closed code, not SDK error text.
        self.assertIs(mcp["result"]["isError"], False)
        self.assertNotIn("error executing tool", text.lower())
        self.assertNotIn("validation error", text.lower())
        content = mcp["result"]["content"]
        self.assertEqual(len(content), 1)
        body = json.loads(content[0]["text"])
        definition = error_definition(code)
        self.assertIs(body["success"], False)
        self.assertEqual(body["operation"], "get_audit_log")
        self.assertEqual(body["error"], "GovernanceError")
        self.assertEqual(body["error_code"], code.value)
        self.assertEqual(body["message"], definition.message)
        self.assertIs(body["retryable"], definition.retryable)
        self.assertEqual(body["details"], details)
        self.assertEqual(body["request_id"], request_id)
        self.assertEqual(body["timing"]["home_assistant_request_count"], 0)
        self.assertEqual(body["timing"]["upstream_request_count"], 0)

        # The audit record carries the same closed code.
        record, row = self.audit_record(request_id)
        self.assertEqual(record["tool_name"], "get_audit_log")
        self.assertEqual(record["result_status"], "failure")
        self.assertEqual(record["error_code"], code.value)
        self.assertNotEqual(record["error_code"], ErrorCode.INTERNAL_SERVER_ERROR.value)
        self.assertNotIn("cursor", record["parameters"])

        # Nothing beyond what the refusal needed was read, and no record
        # content left in the response or the audit.
        for kind, count in touched.items():
            with self.subTest(work=kind):
                if reads.get(kind):
                    self.assertGreater(count, 0, f"{kind} expected for this refusal")
                else:
                    self.assertEqual(count, 0, f"{kind} ran before the refusal")
        for surface in (text, row):
            self.assertNotIn(MARKER, surface)
            self.assertNotIn(CURSOR_MARKER, surface)
            if arguments.get("cursor"):
                self.assertNotIn(arguments["cursor"], surface)
        return body, record

    def test_every_refusal_is_a_structured_failure_on_the_served_path(self):
        self.write(_record(index) for index in range(6))
        summary_values = ("yes", "true", 1, 0, None, [True], {"value": True})
        cases = []
        # 1. A non-boolean summary flag, before any read.
        for value in summary_values:
            cases.append((
                f"summary={value!r}",
                lambda value=value: {"lines": 5, "summary": value},
                ErrorCode.VALIDATION_FAILURE,
                {"field": "summary", "reason": "not_a_boolean"},
                {},
            ))
        # 2. A summary with a cursor, real or not, before any read.
        for name, cursor in (("real", None), ("synthetic", CURSOR_MARKER)):
            cases.append((
                f"summary with a {name} cursor",
                lambda cursor=cursor: {
                    "summary": True,
                    "cursor": cursor if cursor is not None else self.cursor(),
                },
                ErrorCode.VALIDATION_FAILURE,
                {"field": "cursor", "reason": "not_allowed_with_summary"},
                {},
            ))
        # 3. A cursor that fails its own integrity check, before any read.
        for name, cursor in (
            ("garbage", f"{CURSOR_MARKER}.not-a-cursor"),
            ("overlong", CURSOR_MARKER + "A" * 600),
        ):
            cases.append((
                f"{name} cursor",
                lambda cursor=cursor: {"lines": 5, "cursor": cursor},
                ErrorCode.INVALID_CURSOR,
                {"field": "cursor", "reason": "integrity_or_format_invalid"},
                {},
            ))
        def tampered() -> str:
            payload, signature = self.cursor().split(".", 1)
            flipped = "A" if signature[0] != "A" else "B"
            return f"{payload}.{flipped}{signature[1:]}"

        cases.append((
            "tampered cursor",
            lambda: {"lines": 5, "cursor": tampered()},
            ErrorCode.INVALID_CURSOR,
            {"field": "cursor", "reason": "integrity_or_format_invalid"},
            {},
        ))
        # 4. A valid cursor whose event filter changed, before any read.
        cases.append((
            "changed event filter",
            lambda: {"lines": 5, "event": "auth_failure", "cursor": self.cursor()},
            ErrorCode.STALE_CURSOR,
            {"field": "cursor", "reason": "query_changed"},
            {},
        ))
        for name, make, code, details, reads in cases:
            with self.subTest(refusal=name):
                self.refused(make(), code, details, reads=reads)

    def test_a_cursor_the_log_no_longer_matches_is_a_structured_failure(self):
        stale = {"field": "cursor", "reason": "audit_log_rotated"}
        # 5. The log is gone: HAMCP-555 opens the two generations (both
        # missing) and reads no row.
        self.write(_record(index) for index in range(6))
        cursor = self.cursor()
        self.log.unlink()
        self.refused(
            {"lines": 5, "cursor": cursor}, ErrorCode.STALE_CURSOR, stale,
            reads={"open": True},
        )
        # 6. The log was replaced or truncated: opened and stat'd, no row read.
        self.write(_record(index) for index in range(6))
        cursor = self.cursor()
        replacement = self.log.with_name("audit.jsonl.new")
        with _REAL_OPEN(replacement, "w", encoding="utf-8") as stream:
            stream.writelines(_lines(_record(index) for index in range(6)))
        os.replace(replacement, self.log)
        self.refused(
            {"lines": 5, "cursor": cursor}, ErrorCode.STALE_CURSOR, stale,
            reads={"open": True},
        )
        cursor = self.cursor()
        with _REAL_OPEN(self.log, "r+", encoding="utf-8") as stream:
            stream.truncate(10)
        self.refused(
            {"lines": 5, "cursor": cursor}, ErrorCode.STALE_CURSOR, stale,
            reads={"open": True},
        )
        # 7. The same file rewritten in place with rows of the same length:
        # the rows before the offset are read for the integrity check, and
        # none of them is returned.
        self.write(_record(index) for index in range(6))
        cursor = self.cursor()
        with _REAL_OPEN(self.log, "r+", encoding="utf-8") as stream:
            stream.truncate(0)
            stream.writelines(_lines(_record(index, fill="b") for index in range(6)))
        self.refused(
            {"lines": 5, "cursor": cursor}, ErrorCode.STALE_CURSOR,
            {"field": "cursor", "reason": "audit_log_rewritten"},
            reads={"open": True, "parse": True},
        )

    def test_success_on_the_served_path_is_unchanged(self):
        def served(arguments: dict) -> tuple[str, dict]:
            request_id, _, mcp = self.rpc(arguments)
            self.assertIs(mcp["result"]["isError"], False)
            record, _ = self.audit_record(request_id)
            self.assertEqual(record["result_status"], "success")
            self.assertIsNone(record.get("error_code"))
            return mcp["result"]["content"][0]["text"], record

        with self.subTest(case="no log yet"):
            text, _ = served({"lines": 5})
            self.assertEqual(
                text,
                'No audit log yet.\n{"_page": {"returned": 0, "next_cursor": null, "complete": true}}\n',
            )
        lines = self.write(_record(index) for index in range(6))
        with self.subTest(case="whole log in one page"):
            text, record = served({"lines": 500})
            self.assertEqual(
                text,
                "".join(lines)
                + '{"_page": {"returned": 6, "next_cursor": null, "complete": true}}\n',
            )
            self.assertEqual(
                record["parameters"],
                {"lines": 500, "cursor_present": False, "summary": False},
            )
        with self.subTest(case="a cursor walk"):
            text, _ = served({"lines": 2})
            first, page = split_audit_page(text)
            self.assertEqual(first + "\n", "".join(lines[-2:]))
            text, record = served({"lines": 500, "cursor": page["next_cursor"]})
            self.assertEqual(
                text,
                "".join(lines[:-2])
                + '{"_page": {"returned": 4, "next_cursor": null, "complete": true}}\n',
            )
            self.assertIs(record["parameters"]["cursor_present"], True)
        with self.subTest(case="no matching entries"):
            text, _ = served({"lines": 5, "event": "rate_limited"})
            self.assertEqual(
                text,
                'No matching entries.\n{"_page": {"returned": 0, "next_cursor": null, "complete": true}}\n',
            )
        with self.subTest(case="summary"):
            text, record = served({"summary": True})
            self.assertEqual(text, compatibility._audit_summary(""))
            self.assertEqual(json.loads(text)["_summary"]["records"], 6)
            self.assertIs(record["parameters"]["summary"], True)


class AuditLogRefusalSourceTests(unittest.TestCase):
    def test_get_audit_log_raises_nothing_itself(self):
        # A new refusal written as ``raise`` would reach the client as SDK
        # error text again. Every refusal returns the structured failure.
        source = textwrap.dedent(inspect.getsource(compatibility.get_audit_log))
        function = ast.parse(source).body[0]
        raises = [node.lineno for node in ast.walk(function) if isinstance(node, ast.Raise)]
        self.assertEqual(raises, [])


if __name__ == "__main__":
    unittest.main()
