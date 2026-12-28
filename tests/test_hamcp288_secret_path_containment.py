"""HAMCP-288: Engineering never returns the secret path of the ha-mcp app.

The app can still be installed and can still print its path, so every surface
that could carry it out of Engineering is driven with a canary generated at
run time (an unmistakably synthetic ``private_SYNTH...`` segment of the shape
ha-mcp's own ``"/private_" + secrets.token_urlsafe(16)`` takes): the shared
sanitizer (strict, Core log window, plan content), response rendering,
upstream error envelopes, audit records, structured and foreign logs and
tracebacks written to the process streams, both HTTP listeners,
``get_error_log``, ``get_core_log_history`` evidence and
``get_incident_logs``. Each test proves the positive (redacted, or the source
withheld with its reason) and the negative (no raw or encoded canary, and no
eight-character run of it, in any decoded view of the serialized output),
and ordinary text, including the endpoint selectors, host and the word
``private_``, is kept. The path of an ``upstream_dashboard_mcp_url`` option
was hidden by its value until that option went (2.21.0, HAMCP-899); the shape
itself is tested in test_hamcp779_default_path_shape. No live Home Assistant;
nothing here prints a canary.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import io
import json
import logging
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import traceback
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering import sanitization as S  # noqa: E402
from ha_mcp_engineering import secret_paths as SP  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.incident_logs import host_journal as hj  # noqa: E402
from ha_mcp_engineering.incident_logs.cursor import CursorCodec  # noqa: E402
from ha_mcp_engineering.incident_logs.service import IncidentLogService  # noqa: E402
from ha_mcp_engineering.incident_logs.transport import JournalTransport  # noqa: E402
from ha_mcp_engineering.logging_config import JsonFormatter, log_event  # noqa: E402
from ha_mcp_engineering.models.responses import (  # noqa: E402
    FailureResponse,
    SuccessResponse,
    dump_json,
    dump_json_with_truncation,
)
from ha_mcp_engineering.providers.core_logs import CoreLogReader, CoreLogWindow  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from host_journal_support import T0_MS, journal_root, reader  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
TOKEN = SP.MARKER
WINDOW = 8
HOST = "http://local-ha-mcp:9583"
ORDINARY = (
    "readonly", "catalog/full", "/catalog/search", "local-ha-mcp:9583", "http://local-ha-mcp:9583/mcp",
    "private_", "the private_ prefix is public", "mcp", "Started MCP server on port 9583",
    "a1b2c3d4_ha_mcp", "secret_path option is set",
)


def canary() -> str:
    # 22 token characters, the last one a possible end of 16 encoded bytes.
    return "private_SYNTH" + secrets.token_urlsafe(12) + "A"


def url(secret: str, suffix: str = "/mcp", host: str = HOST) -> str:
    return f"{host}/{secret}{suffix}"


def _json_unescape(text: str) -> str:
    # Any number of backslashes: each JSON serialization doubles them (F2).
    text = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), text)
    return re.sub(r"\\+([\"/\\])", r"\1", text)


def views(text: str) -> set[str]:
    """``text`` and every decoding of it an attacker could apply."""

    found = set()
    for start in (text, _json_unescape(text)):
        value = start
        for _ in range(4):
            found.add(value)
            found.add(_json_unescape(value))
            value = unquote(value)
    return found


class Canary(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = canary()

    def leaked(self, value, secret: str | None = None) -> bool:
        secret = secret or self.secret
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        # The public ``private_`` prefix alone is not a run of the secret.
        runs = {secret[index:index + WINDOW] for index in range(len(secret) - WINDOW + 1)} - {"private_"}
        return any(run in view for view in views(text) for run in runs)

    def assert_no_leak(self, value, secret: str | None = None) -> None:
        # The message never carries the canary or the output.
        self.assertFalse(self.leaked(value, secret), "secret path canary leaked")


def encodings(secret: str) -> dict[str, str]:
    """Every form the path can plausibly take on its way to an output."""

    path = "/" + secret
    full = url(secret, "/catalog/full")
    upper = "".join(f"%{byte:02X}" for byte in secret.encode())
    lower = "".join(f"%{byte:02x}" for byte in secret.encode())
    mixed = "".join(
        f"%{byte:02X}" if index % 2 else f"%{byte:02x}" for index, byte in enumerate(secret.encode())
    )
    return {
        "raw": secret,
        "path": path,
        "url_85": url(secret, "/mcp"),
        "url_91_catalog_full": full,
        "url_91_catalog_search": url(secret, "/catalog/search"),
        "url_91_readonly": url(secret, "/readonly"),
        "quote_path_upper": quote(path, safe=""),
        "quote_path_lower_slash": quote(path, safe="").replace("%2F", "%2f"),
        "quote_url": quote(full, safe=""),
        "quote_url_lower": re.sub(r"%[0-9A-F]{2}", lambda match: match.group(0).lower(), quote(full, safe="")),
        "every_char_upper": upper,
        "every_char_lower": lower,
        "every_char_mixed_case": mixed,
        "double_encoded": quote(quote(path, safe=""), safe=""),
        "double_every_char": "".join(f"%25{byte:02x}" for byte in secret.encode()),
        "triple_encoded": quote(quote(quote(full, safe=""), safe=""), safe=""),
        "json_string": json.dumps(full),
        "json_slash_escaped": json.dumps(full).replace("/", "\\/"),
        "json_nested": json.dumps(json.dumps({"url": full})),
        "json_unicode_upper": "".join(f"\\u{ord(char):04X}" for char in secret),
        "json_unicode_lower": "".join(f"\\u{ord(char):04x}" for char in secret),
        "partial_unicode": secret[:5] + "".join(f"\\u{ord(char):04x}" for char in secret[5:12]) + secret[12:],
        "query_value": f"{HOST}/mcp?path={quote(path, safe='')}",
        "sentence": f"connect failed: All connection attempts failed for url '{full}' (retry 2)",
        "repr_bytes": repr(full.encode()),
    }


class MatcherTests(Canary):
    def test_every_encoding_is_redacted_in_every_endpoint_shape(self):
        cases = encodings(self.secret)
        self.assertEqual(len(cases), 25)
        for name, text in cases.items():
            with self.subTest(form=name):
                safe = SP.redact_tree(text)
                self.assertIn(TOKEN, safe)
                self.assert_no_leak(safe)
                self.assert_no_leak(SP.mask_bytes(text.encode()).decode())

    def test_mapping_keys_are_redacted(self):
        # Mapping keys are redacted by the tree pass itself.
        tree = SP.redact_tree({url(self.secret): [{"k": self.secret}], 7: "seven", "plain": "kept"})
        self.assertEqual(sorted(map(str, tree)), sorted([f"{HOST}/{TOKEN}/mcp", "7", "plain"]))
        self.assertEqual(tree[7], "seven")
        self.assert_no_leak(json.dumps({str(key): value for key, value in tree.items()}))

    def test_a_tree_that_json_cannot_write_is_redacted(self):
        # A tuple as a key: the cheap look at the whole tree fails.
        tree = SP.redact_tree({("a", 1): url(self.secret), "plain": "kept"})
        self.assertEqual(tree, {("a", 1): f"{HOST}/{TOKEN}/mcp", "plain": "kept"})

    def test_a_tree_too_deep_to_walk_is_replaced(self):
        tree = url(self.secret)
        for _ in range(250):
            tree = [tree]
        safe = SP.redact_tree(tree)
        self.assert_no_leak(json.dumps(safe))
        depth = 0
        while isinstance(safe, list):
            safe, depth = safe[0], depth + 1
        self.assertEqual((safe, depth), (TOKEN, 201))

    def test_ordinary_text_is_kept(self):
        for text in ORDINARY:
            with self.subTest(text=text):
                self.assertEqual(SP.redact_tree(text), text)
                self.assertEqual(SP.redact_lines(text), text)
                self.assertEqual(SP.mask_bytes(text.encode()), text.encode())

    def test_a_value_that_is_no_text_is_kept(self):
        for value in (None, 7, b"private_", ["private_"]):
            with self.subTest(value=value):
                self.assertIs(SP.redact_lines(value), value)

    def test_the_module_reaches_no_sink(self):
        source = (PACKAGE / "secret_paths.py").read_text(encoding="utf-8")
        self.assertNotIn("LOGGER", source)
        self.assertNotIn("print(", source)
        # The module has no Engineering import, so no sink can be reached.
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, ast.dump(node))


class SanitizerSurfaceTests(Canary):
    def test_strict_pass_redacts_every_form_in_values_keys_and_repr(self):
        cases = encodings(self.secret)
        data = {
            "values": dict(cases),
            "keys": {text: "kept" for text in cases.values()},
            "nested": [{"error": cases["sentence"]}, (cases["url_85"],)],
            "object": ValueError(cases["url_91_catalog_full"]),
            "ordinary": list(ORDINARY),
        }
        result = S.sanitize_untrusted_data(data, max_string=4096)
        self.assert_no_leak(result.value)
        self.assertIn("token", result.redaction_categories)
        self.assertEqual(result.value["ordinary"], list(ORDINARY))
        self.assertFalse(result.failed_closed)

    def test_the_former_address_option_is_hidden_by_its_name(self):
        # HAMCP-899: no option holds the address any more, but a stored text
        # still can. A custom path has no shape, so only the key name hides it.
        address = HOST + "/made-up-custom-path/mcp"
        self.assertEqual(S.sanitize_untrusted_data({"note": address}).value, {"note": address})
        for form, data in (
            ("mapping", {"upstream_dashboard_mcp_url": address}),
            ("key=value", f"upstream_dashboard_mcp_url={address}"),
            ("yaml", f"options:\n  upstream_dashboard_mcp_url: {address}\n  log_level: info\n"),
        ):
            with self.subTest(form=form):
                result = S.sanitize_untrusted_data(data, max_string=4096)
                self.assertNotIn("made-up-custom-path", json.dumps(result.value))
                self.assertIn(TOKEN, json.dumps(result.value))
                self.assertIs(result.redaction_applied, True)
                self.assertIn("token", result.redaction_categories)

    def test_truncation_runs_after_redaction(self):
        text = "x" * 40 + url(self.secret)
        for bound in range(30, len(text) + 2):
            with self.subTest(bound=bound):
                self.assert_no_leak(S.sanitize_untrusted_data(text, max_string=bound).value)

    def test_core_log_window_redacts_each_line_edge_and_keeps_line_count(self):
        # Fourteen characters of the token are left before each line's end.
        lines = ["INFO ordinary", "WARN rich wrap " + url(self.secret)[:-12], "INFO " + quote(url(self.secret)),
                 "INFO crlf /" + self.secret[:22] + "\r", "INFO plain " + ORDINARY[4]]
        result = S.sanitize_log_lines(lines)
        self.assertEqual(len(result.value), len(lines))
        self.assertEqual(result.value[0], "INFO ordinary")
        self.assertEqual(result.value[-1], lines[-1])
        self.assertTrue(result.value[3].endswith(TOKEN + "\r"))
        self.assert_no_leak(result.value)
        self.assertFalse(result.failed_closed)


class Value:
    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


class Text(str):
    pass


class ResponseTests(Canary):
    def test_rendered_responses_never_carry_the_path(self):
        cases = encodings(self.secret)
        data = {"url": cases["url_91_catalog_full"], cases["path"]: 1, "objects": [Value(cases["url_85"]),
                Text(cases["quote_url"])], "tuple": (cases["json_nested"],), "ok": ORDINARY[0]}
        for limit in (60_000, 400, 120):
            with self.subTest(limit=limit):
                output, _truncated = dump_json_with_truncation(data, limit)
                self.assertLessEqual(len(output), limit)
                self.assert_no_leak(output)
        rendered = json.loads(dump_json(data))
        self.assertEqual(rendered["ok"], ORDINARY[0])
        self.assertEqual(rendered["url"], HOST + "/" + TOKEN + "/catalog/full")

    def test_upstream_error_envelopes(self):
        failure = FailureResponse(
            operation="list_dashboards", error="upstream_unavailable", error_code="UPSTREAM_UNAVAILABLE",
            message="Client error '404 Not Found' for url '" + url(self.secret, "/catalog/full") + "'",
            details={"endpoint": url(self.secret), "status": 404, "cause": ConnectionError(url(self.secret))},
        )
        self.assert_no_leak(failure.to_json())
        success = SuccessResponse(operation="server_info", summary="ok",
                                  data={"upstream": quote(url(self.secret), safe="")})
        self.assert_no_leak(success.to_json())

    def test_ordinary_responses_render_unchanged(self):
        data = {"items": list(ORDINARY), "n": 3, "nested": {"readonly": True}}
        self.assertEqual(json.loads(dump_json(data)), data)


class AuditAndLoggingTests(Canary):
    def test_audit_records_and_their_reads(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT / ".artifacts" / "tmp") if (ROOT / ".artifacts" / "tmp").is_dir() else None) as root:
            path = str(Path(root) / "audit.jsonl")
            audit = AuditLogger(path, "synthetic-hamcp288-access-secret")
            audit.write({"event": "tool_call", "error": "upstream " + url(self.secret, "/catalog/full"),
                         "arguments": {quote(url(self.secret)): "x"}})
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn(TOKEN, text)
        self.assert_no_leak(text)

    def test_structured_foreign_and_traceback_output_through_the_stream_guard(self):
        sink = io.StringIO()
        stream = SP.RedactingStream(sink)
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        own = logging.getLogger("ha_mcp_engineering.hamcp288_test")
        foreign = logging.getLogger("httpx.hamcp288_test")
        for logger in (own, foreign):
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
            self.addCleanup(logger.removeHandler, handler)
        log_event(own, logging.ERROR, "upstream_failed", "upstream failed",
                  context={"url": url(self.secret, "/catalog/full")})
        own.error("plain " + url(self.secret))
        foreign_handler = logging.StreamHandler(stream)
        foreign.addHandler(foreign_handler)
        self.addCleanup(foreign.removeHandler, foreign_handler)
        foreign.info('HTTP Request: POST %s "HTTP/1.1 200 OK"', url(self.secret, "/readonly"))
        try:
            raise ConnectionError("All connection attempts failed: " + url(self.secret))
        except ConnectionError as error:
            traceback.print_exception(error, file=stream)
        # Written in pieces, and split mid-path: still seen whole.
        stream.write("piece " + HOST + "/" + self.secret[:9])
        stream.write(self.secret[9:] + "/mcp\n")
        print("print " + quote(url(self.secret), safe=""), file=stream)
        stream.write("held /" + self.secret[:22])
        stream.flush()
        self.assertNotIn("held", sink.getvalue())
        stream.drain()
        output = sink.getvalue()
        self.assertIn(TOKEN, output)
        self.assertIn("held /" + TOKEN, output)
        self.assert_no_leak(output)
        self.assertIn("Traceback", output)

    def test_a_line_over_the_pending_bound_is_written_redacted(self):
        sink = io.StringIO()
        stream = SP.RedactingStream(sink)
        stream.write("x" * SP.RedactingStream.MAX_PENDING + " " + url(self.secret))
        self.assertTrue(sink.getvalue())
        self.assert_no_leak(sink.getvalue())

    def test_install_guards_both_process_streams_once(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                patch("atexit.register") as register:
            SP.install_stream_guard()
            SP.install_stream_guard()
            self.assertIsInstance(sys.stdout, SP.RedactingStream)
            self.assertIs(sys.stdout.target, out)
            self.assertIs(sys.stderr.target, err)
            print("stdout " + url(self.secret))
            print("stderr " + url(self.secret), file=sys.stderr)
            self.assertEqual(register.call_count, 2)
        self.assert_no_leak(out.getvalue() + err.getvalue())
        self.assertIn("stdout " + HOST + "/" + TOKEN + "/mcp", out.getvalue())

    def test_a_process_stream_that_is_missing_stays_missing(self):
        err = io.StringIO()
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", err), \
                patch("atexit.register") as register:
            SP.install_stream_guard()
            self.assertIsNone(sys.stdout)
            self.assertIsInstance(sys.stderr, SP.RedactingStream)
            self.assertEqual(register.call_count, 1)

    def test_application_wiring(self):
        tree = ast.parse((PACKAGE / "application.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

        def calls(function):
            return [ast.unparse(node.func) for node in ast.walk(functions[function]) if isinstance(node, ast.Call)]

        main = functions["main"]
        self.assertEqual(ast.unparse(main.body[0]), "secret_paths.install_stream_guard()")
        self.assertEqual(calls("_serve").count("secret_paths.ResponseGuard"), 2)


class ListenerGuardTests(Canary):
    def run_app(self, app, scope=None):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(SP.ResponseGuard(app)(scope or {"type": "http"}, receive, send))
        return sent

    def test_headers_and_bodies_are_masked_to_the_same_length(self):
        body = json.dumps({"result": {"content": [{"text": "see " + url(self.secret, "/catalog/full")}]}}).encode()
        plain = b"ordinary readonly chunk"

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 302, "headers": [
                (b"content-length", str(len(body) + len(plain)).encode()),
                (b"location", url(self.secret).encode())]})
            await send({"type": "http.response.body", "body": body, "more_body": True})
            await send({"type": "http.response.body", "body": plain})

        start, first, second = self.run_app(app)
        self.assertEqual(len(first["body"]), len(body))
        self.assertEqual(start["headers"][0], (b"content-length", str(len(body) + len(plain)).encode()))
        self.assertEqual(len(start["headers"][1][1]), len(url(self.secret)))
        self.assert_no_leak(start["headers"][1][1].decode() + first["body"].decode())
        self.assertIs(second["body"], plain)
        self.assertEqual(first["more_body"], True)

    def test_only_http_responses_are_masked(self):
        seen = []

        async def app(scope, receive, send):
            seen.append(scope["type"])
            await send({"type": "http.response.body", "body": self.secret.encode()})

        [message] = self.run_app(app, {"type": "lifespan"})
        self.assertEqual(message["body"], self.secret.encode())
        [message] = self.run_app(app)
        self.assertEqual(message["body"], SP.MASK_BYTE * len(self.secret))
        self.assertEqual(seen, ["lifespan", "http"])
        guard = SP.ResponseGuard(app)
        self.assertIs(guard.app, app)


class LogToolTests(Canary, unittest.IsolatedAsyncioTestCase):
    def settings(self) -> Settings:
        return Settings(
            ha_url="http://supervisor/core", ha_token="synthetic-hamcp288-token",
            access_secret="synthetic-hamcp288-access-secret", port=8100,
            audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
            destructive_services=frozenset(),
        )

    async def test_core_log_history_evidence(self):
        lines = ["2026-11-07 01:00:00 INFO ordinary " + ORDINARY[3],
                 "2026-11-07 01:00:01 ERROR upstream " + url(self.secret, "/catalog/full"),
                 "2026-11-07 01:00:02 ERROR wrapped " + url(self.secret)[:-12],
                 "2026-11-07 01:00:03 ERROR encoded " + quote(url(self.secret), safe="")]
        window = CoreLogWindow(content=("\n".join(lines) + "\n").encode(), download_capped=False,
                               received_at="2026-11-07T01:00:09Z")
        out = CoreLogReader(self.settings()).evidence(window, limit=20, offset=0)
        self.assert_no_leak(out)
        self.assertEqual(out["log"].split("\n")[0], lines[0])

    async def test_get_error_log(self):
        from ha_mcp_engineering.tools import compatibility

        entry = {"timestamp": 1_789_000_000.0, "name": "homeassistant.components.synthetic", "level": "ERROR",
                 "message": ["upstream " + url(self.secret, "/catalog/full"), quote(url(self.secret))],
                 "exception": "Traceback ... " + url(self.secret), "code": "ordinary", "source": ["x.py", 1]}
        with patch.object(compatibility, "ws_command", new=AsyncMock(return_value=[entry])):
            text = await compatibility.get_error_log(tail_lines=1)
        payload = json.loads(text)
        self.assertTrue(payload["success"])
        self.assert_no_leak(text)


class IncidentLogTests(Canary, unittest.IsolatedAsyncioTestCase):
    HA_MCP = "addon:a0d7b954_ha_mcp"
    OTHER = "addon:core_mosquitto"

    def journal(self):
        path = journal_root("uncompressed")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def service(self, journal_reader) -> IncidentLogService:
        transport = JournalTransport(token_source=lambda: "synthetic-hamcp288-supervisor", timeout_seconds=1.0,
                                     base_url="http://127.0.0.1:9")
        codec = CursorCodec("incident_logs", key=b"h" * 32, clock=lambda: T0_MS / 1000 + 7200)
        return IncidentLogService(transport, codec=codec, clock=lambda: T0_MS + 7_200_000,
                                  zone_source=lambda: "UTC", addon_zone_source=lambda: "UTC",
                                  journal_reader=journal_reader)

    async def read(self, service, **arguments) -> dict:
        from ha_mcp_engineering.incident_logs import contracts as c

        arguments.setdefault("start", c.format_ms(T0_MS))
        arguments.setdefault("end", c.format_ms(T0_MS + 7_000_000))
        telemetry, token = begin_request()
        telemetry.caller_id = "synthetic_authenticated_caller"
        try:
            return await service.read(arguments)
        finally:
            end_request(token)

    def recording(self, planted: dict[bytes, bytes] | None = None):
        real = reader(self.journal())
        planned: list[str] = []

        class Recording:
            def read(self, plans, digest, deadline):
                planned.extend(plan.key for plan in plans)
                result = real.read(plans, digest, deadline)
                for scan in result.scans.values():
                    for index, record in enumerate(scan.records):
                        for old, new in (planted or {}).items():
                            if record.message and old in record.message:
                                scan.records[index] = dataclasses.replace(record, message=new)
                return result
        return Recording(), planned

    def row(self, page, key):
        return next(row for row in page["sources"] if row["source"] == key)

    async def test_the_ha_mcp_app_log_is_withheld_on_every_page(self):
        journal_reader, planned = self.recording()
        service = self.service(journal_reader)
        page = await self.read(service, sources=[self.OTHER, self.HA_MCP], limit=1)
        pages = [page]
        while pages[-1]["next_cursor"]:
            self.assertLess(len(pages), 50)
            pages.append(await self.read(service, sources=[self.OTHER, self.HA_MCP], limit=1,
                                         cursor=pages[-1]["next_cursor"]))
        self.assertGreater(len(pages), 1)
        for page in pages:
            row = self.row(page, self.HA_MCP)
            self.assertEqual((row["status"], row["reason"], row["detail"], row["entries_consumed"]),
                             ("unavailable", SP.WITHHELD_SOURCE_REASON, SP.WITHHELD_SOURCE_DETAIL, 0))
            self.assertFalse(page["complete"])
            self.assertFalse([entry for entry in page["entries"] if entry["source"] == self.HA_MCP])
        # The other source is read as before; the withheld one is never planned.
        self.assertTrue(any(entry["source"] == self.OTHER for page in pages for entry in page["entries"]))
        self.assertNotIn(self.HA_MCP, planned)
        self.assertIn(self.OTHER, planned)
        self.assert_no_leak(pages)

    async def test_withheld_slugs(self):
        for slug in ("ha_mcp", "a0d7b954_ha_mcp", "local_ha_mcp", "ha_mcp_dev", "local-ha-mcp"):
            self.assertTrue(SP.is_withheld_addon_slug(slug), slug)
        for slug in ("core_mosquitto", "sha_mcpx", "ha_mcpx", "hamcp", "self", "", None,
                     7, b"ha_mcp", ["ha_mcp"]):
            self.assertFalse(SP.is_withheld_addon_slug(slug), slug)
        journal_reader, planned = self.recording()
        page = await self.read(self.service(journal_reader), sources=["addon:ha_mcp"])
        self.assertEqual(self.row(page, "addon:ha_mcp")["reason"], SP.WITHHELD_SOURCE_REASON)
        self.assertEqual(planned, [])

    async def test_a_path_in_any_other_source_is_withheld_or_redacted(self):
        raw = ("connecting to " + url(self.secret, "/catalog/full")).encode()
        encoded = ("retry " + quote(url(self.secret), safe="")).encode()
        journal_reader, _planned = self.recording({
            b"after reboot": raw,
            b"clock recovered": encoded,
        })
        plain_reader, _planned = self.recording()

        async def masked(source):
            page = await self.read(self.service(source), sources=[self.OTHER])
            messages = [entry["message"] for entry in page["entries"]]
            return page, messages, sum(
                message == hj.WITHHELD_MARKER or SP.MARKER in message for message in messages)

        page, messages, count = await masked(journal_reader)
        _page, plain, before = await masked(plain_reader)
        # Raw and percent-encoded alike, the planted entry is withheld whole or
        # its path is redacted; the rest is kept.
        self.assertEqual((len(messages), count - before), (len(plain), 2))
        self.assertIn("Error: Connection refused", messages)
        self.assert_no_leak(page)
        for text in (self.secret[:12], self.secret[-12:]):
            filtered = await self.read(self.service(journal_reader), sources=[self.OTHER], text=text)
            self.assertEqual(filtered["returned"], 0)


def all_views(text: str) -> set[str]:
    found = set(views(text))
    for value in list(found):
        try:
            found.add(json.loads(value))
        except (ValueError, TypeError):
            pass
    return {view for view in found if isinstance(view, str)}


def guard_response(header: bytes, body: bytes) -> tuple[bytes, bytes]:
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 302, "headers": [(b"location", header)]})
        await send({"type": "http.response.body", "body": body})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(SP.ResponseGuard(app)({"type": "http"}, receive, send))
    start, message = sent
    if len(start["headers"][0][1]) != len(header) or len(message["body"]) != len(body):
        raise AssertionError("listener mask changed a length")
    return start["headers"][0][1], message["body"]


class SerializedEscapeTests(Canary):
    """F2: a ``\\uXXXX``-escaped path survives no JSON wrapping."""

    def escaped(self) -> str:
        return "".join(f"\\u{ord(char):04x}" for char in self.secret)

    def wrapped(self) -> dict[str, str]:
        encoded = self.escaped()
        upper = "".join(f"\\u{ord(char):04X}" for char in self.secret)
        return {
            "scalar": encoded,
            "json_once": json.dumps({"error": encoded}),
            "json_twice": json.dumps(json.dumps({"error": encoded})),
            "json_three": json.dumps(json.dumps(json.dumps({"error": "url " + HOST + "/" + upper + "/mcp"}))),
            "json_partial": json.dumps({"e": self.secret[:6] + encoded[6 * 6:]}),
            "json_log_line": json.dumps({"level": "ERROR", "message": "upstream " + HOST + "/" + encoded}),
        }

    def assert_never_decodes_to_the_path(self, text: str) -> None:
        self.assert_no_leak(text)
        value = text
        for _ in range(5):
            # Decode one JSON layer at a time, as a consumer would.
            try:
                value = json.loads(value if value.startswith(("{", '"', "[")) else '"' + value + '"')
            except ValueError:
                break
            value = value if isinstance(value, str) else json.dumps(value)
            self.assert_no_leak(value)
            self.assertNotIn(self.secret, value)

    def test_every_serialization_depth_is_recognized(self):
        for name, text in self.wrapped().items():
            with self.subTest(form=name):
                self.assertIn(TOKEN, SP.redact_tree(text))
                self.assert_never_decodes_to_the_path(SP.redact_tree(text))
                self.assertTrue(SP.contains_bytes(text.encode()))
                self.assert_never_decodes_to_the_path(SP.mask_bytes(text.encode()).decode())

    def test_responses_streams_and_listeners_never_reconstruct_the_path(self):
        for name, text in self.wrapped().items():
            with self.subTest(form=name):
                rendered = dump_json({"error": text, "nested": {"value": [text]}})
                self.assert_never_decodes_to_the_path(rendered)
                self.assert_never_decodes_to_the_path(json.loads(rendered)["error"])
                sink = io.StringIO()
                SP.RedactingStream(sink).write(json.dumps({"error": text}) + "\n")
                self.assert_never_decodes_to_the_path(sink.getvalue().strip())
                header, body = guard_response(text.encode(), json.dumps({"text": text}).encode())
                self.assert_never_decodes_to_the_path(header.decode())
                self.assert_never_decodes_to_the_path(body.decode())

    def test_the_renderer_screens_each_value_with_its_own_edges(self):
        # A path cut at the end of a value, or of a key.
        cut = "failed for " + HOST + "/" + self.secret[:22]
        rendered = json.loads(dump_json({"error": cut, cut: 1}))
        safe = "failed for " + HOST + "/" + TOKEN
        self.assertEqual(rendered, {"error": safe, safe: 1})

    def test_ordinary_escapes_and_backslashes_are_kept(self):
        ordinary = {"name": "caf\u00e9 \u2603", "escaped": "caf\\u00e9", "path": "C:\\Users\\readonly",
                    "json": json.dumps({"a": "\u00e9\\u0041"}), "items": list(ORDINARY)}
        before = dump_json(ordinary)
        self.assertEqual(json.loads(before), ordinary)
        for text in ordinary.values():
            if isinstance(text, str):
                self.assertEqual(SP.redact_tree(json.dumps(text)), json.dumps(text))
                self.assertEqual(SP.mask_bytes(json.dumps(text).encode()), json.dumps(text).encode())
        sink = io.StringIO()
        SP.RedactingStream(sink).write(before + "\n")
        self.assertEqual(sink.getvalue(), before + "\n")


class StreamOverflowTests(Canary):
    """F3: bounding a long line never reconstructs the path across the cut."""

    MAX = SP.RedactingStream.MAX_PENDING

    def written(self, pieces, drain: bool = False) -> tuple[str, list[int]]:
        sink = io.StringIO()
        stream = SP.RedactingStream(sink)
        held = []
        for piece in pieces:
            stream.write(piece)
            held.append(len(stream._pending))
        if drain:
            stream.drain()
        return sink.getvalue(), held

    def test_the_reviewed_alignment_is_redacted(self):
        output, held = self.written(["x" * (self.MAX - 5) + self.secret[:6], self.secret[6:] + "\n"])
        self.assertNotIn(self.secret, output)
        self.assert_no_leak(output)
        self.assertEqual(output, "x" * (self.MAX - 5) + TOKEN + "\n")

    def test_every_split_across_the_bound_in_every_write_pattern(self):
        # A smaller bound (the same code) keeps the exhaustive sweep fast.
        class Small(SP.RedactingStream):
            MAX_PENDING = 4096

        def written(pieces, drain):
            sink = io.StringIO()
            stream = Small(sink)
            held = []
            for piece in pieces:
                stream.write(piece)
                held.append(len(stream._pending))
            if drain:
                stream.drain()
            return sink.getvalue(), held

        hold = SP._SHAPE_WINDOW
        self.assertLess(hold, Small.MAX_PENDING // 2)
        bound = Small.MAX_PENDING
        for form, target in (("url", url(self.secret)), ("quoted", quote(url(self.secret), safe="")),
                             ("unicode", HOST + "/" + "".join(f"\\u{ord(c):04x}" for c in self.secret) + "/mcp")):
            line = "x" * (bound - 3) + " " + target + " end"
            start = line.index(target)
            for offset in range(-2, len(target) + 3):
                cut = start + offset
                patterns = {
                    # The bound falls at every index of the path.
                    "two_writes": [line[:cut], line[cut:] + "\n"],
                    "three_writes": [line[:cut], line[cut:cut + 3], line[cut + 3:] + "\n"],
                    "drained": [line[:cut], line[cut:]],
                    # The held window's start falls at every index of a path
                    # already written whole: the split moves before it.
                    "split_inside_whole": ["x" * bound + " " + target + "y" * (hold - offset)],
                }
                for name, pieces in patterns.items():
                    with self.subTest(form=form, offset=offset, pattern=name):
                        output, held = written(pieces, drain=name in ("drained", "split_inside_whole"))
                        for view in all_views(output):
                            self.assertNotIn(self.secret, view)
                        self.assert_no_leak(output)
                        self.assertLessEqual(max(held), bound)
                        self.assertTrue(output.startswith("x" * 1000))
                        self.assertIn(TOKEN, output)
                        self.assertEqual(output.count(TOKEN), 1)

    def test_long_ordinary_output_still_progresses_and_is_unchanged(self):
        chunk = "ordinary readonly catalog/full log text 0123456789 " * 20
        pieces = [chunk] * (3 * self.MAX // len(chunk) + 2)
        sink = io.StringIO()
        stream = SP.RedactingStream(sink)
        for piece in pieces:
            stream.write(piece)
            self.assertLessEqual(len(stream._pending), self.MAX)
        # Bounded memory: most of a line with no break is already written.
        self.assertGreater(len(sink.getvalue()), 2 * self.MAX)
        stream.write("\n")
        self.assertEqual(sink.getvalue(), "".join(pieces) + "\n")
        # A huge single write is bounded in one pass too.
        output, held = self.written(["z" * (5 * self.MAX)], drain=True)
        self.assertEqual(output, "z" * (5 * self.MAX))
        self.assertLessEqual(held[0], self.MAX)


if __name__ == "__main__":
    unittest.main()
