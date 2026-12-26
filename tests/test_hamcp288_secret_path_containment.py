"""HAMCP-288: Engineering never returns the configured ha-mcp secret path.

Every surface that can carry the ``upstream_dashboard_mcp_url`` secret path
out of Engineering is driven with a canary generated at run time (an
unmistakably synthetic ``private_SYNTH...`` segment of random URL-safe text,
the shape ha-mcp's own ``"/private_" + secrets.token_urlsafe(16)`` takes):
the shared sanitizer (strict, Core log window, stored plan, plan content),
response rendering, upstream error envelopes, audit records, structured and
foreign logs and tracebacks written to the process streams, both HTTP
listeners, ``get_error_log``, ``get_core_log_history`` evidence and
``get_incident_logs``. Each test proves the positive (redacted, or the source
withheld with its reason) and the negative (no raw or encoded canary, and no
eight-character run of it, in any decoded view of the serialized output),
and ordinary text, including the endpoint selectors, host and the word
``private_``, is kept. No live Home Assistant; nothing here prints a canary.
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
from urllib.parse import parse_qsl, quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests"), str(ROOT)]

from ha_mcp_engineering import sanitization as S  # noqa: E402
from ha_mcp_engineering import secret_paths as SP  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.configuration import Settings, parse_upstream_dashboard_endpoint  # noqa: E402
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
WINDOW = SP.MIN_BOUNDARY
HOST = "http://local-ha-mcp:9583"
SUFFIXES = ("/mcp", "/catalog/full", "/catalog/search", "/readonly", "/sse", "")
ORDINARY = (
    "readonly", "catalog/full", "/catalog/search", "local-ha-mcp:9583", "http://local-ha-mcp:9583/mcp",
    "private_", "the private_ prefix is public", "mcp", "Started MCP server on port 9583",
    "a1b2c3d4_ha_mcp", "secret_path option is set",
)


def canary() -> str:
    return "private_SYNTH" + secrets.token_urlsafe(12)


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
        SP.configure(url(self.secret))
        self.addCleanup(SP.reset)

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
    def test_fragments_are_the_secret_parts_never_the_host_or_selectors(self):
        for suffix in SUFFIXES:
            with self.subTest(suffix=suffix):
                self.assertEqual(SP.derive_fragments(url(self.secret, suffix)), (self.secret,))
        self.assertEqual(SP.derive_fragments(f"{HOST}/mcp"), ())
        # A selector is an endpoint suffix only after a secret path: alone,
        # ``/catalog/full`` is itself a valid ha-mcp 8.5 ``secret_path``
        # (``/`` plus at least seven characters), so it is not dropped.
        self.assertEqual(SP.derive_fragments(f"{HOST}/catalog/full"), ("catalog/full",))
        self.assertEqual(SP.derive_fragments(""), ())
        self.assertEqual(SP.derive_fragments(None), ())
        custom = "team-x/" + self.secret + "/vault"
        self.assertEqual(SP.derive_fragments(f"{HOST}/{custom}/mcp"), (custom, self.secret))
        self.assertEqual(SP.derive_fragments(f"{HOST}/{quote(self.secret)}%2Fmore/mcp"),
                         (self.secret + "/more", self.secret))
        # The parser Engineering already uses derives the same credential.
        self.assertIn(self.secret, parse_upstream_dashboard_endpoint(url(self.secret, "/catalog/full")).secret_values)
        SP.configure(f"{HOST}/{custom}/mcp")
        self.assertEqual(SP.fragment_count(), 2)
        self.assertEqual(SP.redact("x " + custom + " y"), "x " + TOKEN + " y")

    def test_every_encoding_is_redacted_in_every_endpoint_shape(self):
        cases = encodings(self.secret)
        self.assertEqual(len(cases), 25)
        for name, text in cases.items():
            with self.subTest(form=name):
                self.assertTrue(SP.contains(text))
                safe = SP.redact(text)
                self.assertIn(TOKEN, safe)
                self.assert_no_leak(safe)
                self.assert_no_leak(SP.mask_bytes(text.encode()).decode())

    def test_a_cut_fragment_at_any_edge_is_redacted_and_the_visible_part_is_bounded(self):
        line = "INFO Starting MCP server on " + url(self.secret)
        cut = line.index(self.secret)
        for position in range(cut + 1, cut + len(self.secret)):
            first, second = line[:position], line[position:]
            for decoration in ("", "...", "\u2026", "...<truncated>", '"', ")", "  "):
                with self.subTest(position=position - cut, decoration=decoration):
                    left = SP.redact(first + decoration)
                    right = SP.redact(decoration.strip(".\u2026<truncated>") + second)
                    self.assert_no_leak(left)
                    self.assert_no_leak(right)
                    # The justified bound: at most MIN_BOUNDARY - 1 characters
                    # of a fragment remain visible on either side of a cut.
                    visible = len(first) - cut
                    if visible >= WINDOW and first[cut:] != "private_":
                        self.assertIn(TOKEN, left)
                    if len(self.secret) - visible >= WINDOW:
                        self.assertIn(TOKEN, right)
        lines = SP.redact_lines(first_line := "a " + self.secret[:12] + "\r\n" + self.secret[12:] + "/mcp b\nplain")
        self.assertEqual(lines.split("\n")[2], "plain")
        self.assertTrue(lines.split("\n")[0].endswith("\r"))
        self.assertEqual(lines.count(TOKEN), 2)
        self.assert_no_leak(lines)
        self.assertNotEqual(first_line, lines)

    def test_the_boundary_short_segments_and_mapping_keys_are_pinned(self):
        # The documented bound is eight characters, not whatever the module says.
        self.assertEqual(SP.MIN_BOUNDARY, 8)
        self.assertEqual(SP.redact(self.secret[-8:] + " tail"), TOKEN + " tail")
        self.assertEqual(SP.redact("head " + self.secret[:9]), "head " + TOKEN)
        self.assertEqual(SP.redact(self.secret[-7:] + " tail"), self.secret[-7:] + " tail")
        # A custom path of short segments is secret only as a whole, so its
        # JSON-escaped ``\/`` form (nested any depth) must still match.
        short = "/".join(secrets.token_hex(3) for _ in range(4))
        SP.configure(f"{HOST}/{short}/mcp")
        self.assertEqual(SP.derive_fragments(f"{HOST}/{short}/mcp"), (short,))
        for depth in (1, 2, 3):
            with self.subTest(depth=depth):
                escaped = short.replace("/", "\\" * depth + "/")
                self.assertEqual(SP.redact("u=" + escaped + " end"), "u=" + TOKEN + " end")
        SP.configure(url(self.secret))
        # Mapping keys are redacted by the tree pass itself.
        tree = SP.redact_tree({url(self.secret): [{"k": self.secret}], 7: "seven", "plain": "kept"})
        self.assertEqual(sorted(map(str, tree)), sorted([f"{HOST}/{TOKEN}/mcp", "7", "plain"]))
        self.assertEqual(tree[7], "seven")
        self.assert_no_leak(json.dumps({str(key): value for key, value in tree.items()}))

    def test_a_cut_needs_evidence_and_a_bare_run_of_fragment_characters_is_ordinary(self):
        head, tail = self.secret[:16], self.secret[-9:]
        # A value that is only a run of fragment characters is not a cut one.
        for bare in (head, tail, f'"{head}"', f"({tail})", f"  {head}  "):
            with self.subTest(bare=bare):
                self.assertEqual(SP.redact(bare), bare)
        # The whole fragment is always matched, with or without other text.
        self.assertEqual(SP.redact(self.secret), TOKEN)
        # Evidence of a cut on either side: other text, a cut mark, an
        # adjacent line.
        self.assertEqual(SP.redact("x " + head), "x " + TOKEN)
        self.assertEqual(SP.redact(tail + " y"), TOKEN + " y")
        self.assertEqual(SP.redact(head + "..."), TOKEN + "...")
        self.assertEqual(SP.redact(head + "<truncated>"), TOKEN + "<truncated>")
        self.assertEqual(SP.redact("…" + tail), "…" + TOKEN)
        self.assertEqual(SP.redact_lines(head + "\n" + tail), TOKEN + "\n" + TOKEN)
        self.assertEqual(SP.redact_lines("plain\n" + tail), "plain\n" + TOKEN)
        self.assertEqual(SP.redact_lines(head + "\nplain"), TOKEN + "\nplain")

    def test_a_low_entropy_configured_path_keeps_ordinary_upstream_values_complete(self):
        # The exact-image acceptance configures this synthetic path; its fixture
        # returns a trace whose trigger is the bare word ``synthetic`` (a cut
        # prefix of the path). That value is ordinary text, so the delegated
        # read stays complete, while the path itself is still redacted.
        configured = "http://abcdef12-ha-mcp:18086/synthetic-upstream-secret/mcp"
        SP.configure(configured)
        trace = [{"run_id": "fixture-trace", "state": "stopped", "trigger": "synthetic"}]
        result = S.sanitize_untrusted_data(trace, max_string=4096)
        self.assertEqual(result.value, trace)
        self.assertFalse(result.redaction_applied)
        leaked = S.sanitize_untrusted_data({"error": "failed for url " + configured}, max_string=4096)
        self.assertNotIn("synthetic-upstream-secret", json.dumps(leaked.value))
        self.assertTrue(leaked.redaction_applied)

    def test_ordinary_text_is_kept_and_nothing_changes_unconfigured(self):
        for text in ORDINARY:
            with self.subTest(text=text):
                self.assertFalse(SP.contains(text))
                self.assertEqual(SP.redact(text), text)
        # A run shorter than the boundary at an edge is ordinary text.
        self.assertEqual(SP.redact("x " + self.secret[:WINDOW - 1]), "x " + self.secret[:WINDOW - 1])
        self.assertEqual(SP.redact(self.secret[-(WINDOW - 1):] + " y"), self.secret[-(WINDOW - 1):] + " y")
        # Inside a line (not at an edge) a short run is ordinary text too.
        middle = "a " + self.secret[3:14] + " b"
        self.assertEqual(SP.redact(middle), middle)
        SP.reset()
        # Outgoing text is screened for the generated shape even so
        # (HAMCP-859); this canary is one character short of it.
        self.assertTrue(SP.configured())
        self.assertEqual((SP.fragments(), SP.fragment_count()), ((), 0))
        for text in encodings(self.secret).values():
            self.assertEqual(SP.redact(text), text)
        self.assertEqual(SP.mask_bytes(self.secret.encode()), self.secret.encode())

    def test_fragments_are_never_reported_only_counted(self):
        self.assertEqual(SP.fragment_count(), 1)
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

    def test_truncation_runs_after_redaction(self):
        text = "x" * 40 + url(self.secret)
        for bound in range(30, len(text) + 2):
            with self.subTest(bound=bound):
                self.assert_no_leak(S.sanitize_untrusted_data(text, max_string=bound).value)

    def test_identity_record_and_memo_never_skip_the_secret_path(self):
        SP.reset()
        registry = S.ReferenceMarkerRegistry()
        held = registry.register_output("own " + url(self.secret))
        memo = S.SegmentMemo(())
        text = "memo " + url(self.secret)
        self.assertEqual(S.sanitize_untrusted_data(text, segment_memo=memo).value, text)
        SP.configure(url(self.secret))
        self.assertFalse(registry.output(held))
        self.assert_no_leak(S.sanitize_untrusted_data([held], registry=registry).value)
        self.assert_no_leak(S.sanitize_untrusted_data(text, segment_memo=memo).value)
        # Engineering's own redacted output is still kept by identity.
        own = S.sanitize_untrusted_data("own " + url(self.secret), registry=registry).value
        self.assertTrue(registry.output(own))

    def test_core_log_window_redacts_each_line_edge_and_keeps_line_count(self):
        first, second = url(self.secret)[:-20], url(self.secret)[-20:]
        lines = ["INFO ordinary", "WARN rich wrap " + first, second + " continues", "INFO " + quote(url(self.secret)),
                 "INFO crlf " + self.secret[:10] + "\r", "INFO plain " + ORDINARY[4]]
        result = S.sanitize_log_lines(lines)
        self.assertEqual(len(result.value), len(lines))
        self.assertEqual(result.value[0], "INFO ordinary")
        self.assertEqual(result.value[-1], lines[-1])
        self.assertTrue(result.value[4].endswith(TOKEN + "\r"))
        self.assert_no_leak(result.value)
        self.assertFalse(result.failed_closed)

    def test_stored_plan_rescan_and_new_plan_content(self):
        stored = {"note": "[REDACTED:token] then " + url(self.secret, "/readonly") + " [REDACTED:token]"}
        self.assert_no_leak(S.rescan_stored_plan(stored).value)
        screen = S.screen_plan_content({"note": "see " + quote(url(self.secret))}, baseline=None)
        self.assertTrue(screen.refused)
        self.assertIn("token", screen.categories)
        allowed = S.screen_plan_content({"note": "see " + url(self.secret)}, baseline=None,
                                        refuse=lambda pattern: False)
        self.assertFalse(allowed.refused)
        self.assert_no_leak(allowed.value)
        kept = S.screen_plan_content({"note": "ordinary readonly catalog note"}, baseline=None)
        self.assertEqual((kept.refused, kept.findings), (False, ()))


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
        SP.reset()
        before = dump_json_with_truncation(data, 200)
        SP.configure(url(self.secret))
        self.assertEqual(dump_json_with_truncation(data, 200), before)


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
        stream.write("held " + self.secret[:11])
        stream.flush()
        self.assertNotIn("held", sink.getvalue())
        stream.drain()
        output = sink.getvalue()
        self.assertIn(TOKEN, output)
        self.assertIn("held " + TOKEN, output)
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

    def test_application_wiring(self):
        tree = ast.parse((PACKAGE / "application.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

        def calls(function):
            return [ast.unparse(node.func) for node in ast.walk(functions[function]) if isinstance(node, ast.Call)]

        main = functions["main"]
        self.assertEqual(ast.unparse(main.body[0]), "secret_paths.install_stream_guard()")
        self.assertIn("secret_paths.configure", calls("main"))
        self.assertLess(calls("main").index("secret_paths.configure"), calls("main").index("configure_logging"))
        first = [ast.unparse(statement) for statement in functions["create_application"].body[:2]]
        self.assertEqual(first[1], "secret_paths.configure(settings.upstream_dashboard_mcp_url)")
        self.assertEqual(calls("_serve").count("secret_paths.ResponseGuard"), 2)

    def test_every_test_module_that_builds_the_application_resets_the_redaction(self):
        # Test isolation: the redaction is process-wide, and the shard runner
        # runs many modules in one process, so a module whose tests (or the
        # test-module helpers they call) build the application must reset it.
        targets = {"create_application", "_serve"}
        trees = {path.stem: ast.parse(path.read_text(encoding="utf-8")) for path in (ROOT / "tests").glob("test_*.py")}

        def builds(node, names):
            for item in ast.walk(node):
                if isinstance(item, ast.Call):
                    func = item.func
                    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                    if name in names or (name == "main" and ast.unparse(func) == "application.main"):
                        return True
            return False

        helpers: set[str] = set()
        building: set[str] = set()
        grew = True
        while grew:
            grew = False
            for module, tree in trees.items():
                for node in tree.body:
                    if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                            and node.name not in helpers | {"tearDownModule"}
                            and builds(node, targets | helpers)):
                        helpers.add(node.name)
                        building.add(module)
                        grew = True
        building.discard(Path(__file__).stem)
        self.assertGreaterEqual(len(building), 14)
        for module in sorted(building):
            with self.subTest(module=module):
                teardown = [node for node in trees[module].body
                            if isinstance(node, ast.FunctionDef) and node.name == "tearDownModule"]
                self.assertEqual(len(teardown), 1)
                self.assertIn("secret_paths.reset()", ast.unparse(teardown[0]))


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

    def test_other_scopes_and_unconfigured_pass_through(self):
        seen = []

        async def app(scope, receive, send):
            seen.append(scope["type"])
            await send({"type": "http.response.body", "body": self.secret.encode()})

        self.run_app(app, {"type": "lifespan"})
        SP.reset()
        [message] = self.run_app(app)
        self.assertEqual(message["body"], self.secret.encode())
        self.assertEqual(seen, ["lifespan", "http"])
        guard = SP.ResponseGuard(app)
        self.assertIs(guard.app, app)


class LogToolTests(Canary, unittest.IsolatedAsyncioTestCase):
    def settings(self) -> Settings:
        return Settings(
            ha_url="http://supervisor/core", ha_token="synthetic-hamcp288-token",
            access_secret="synthetic-hamcp288-access-secret", port=8100,
            audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
            destructive_services=frozenset(), upstream_dashboard_mcp_url=url(self.secret),
        )

    async def test_core_log_history_evidence(self):
        lines = ["2026-11-07 01:00:00 INFO ordinary " + ORDINARY[3],
                 "2026-11-07 01:00:01 ERROR upstream " + url(self.secret, "/catalog/full"),
                 "2026-11-07 01:00:02 ERROR wrapped " + url(self.secret)[:-14],
                 url(self.secret)[-14:] + " end",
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
        for slug in ("core_mosquitto", "sha_mcpx", "ha_mcpx", "hamcp", "self", "", None):
            self.assertFalse(SP.is_withheld_addon_slug(slug), slug)
        # The slug the configured endpoint's Supervisor DNS name names.
        SP.configure(url(self.secret, host="http://5c53de3b-mcp-bridge:9583"))
        self.assertTrue(SP.is_withheld_addon_slug("5c53de3b_mcp_bridge"))
        SP.reset()
        self.assertTrue(SP.is_withheld_addon_slug("a0d7b954_ha_mcp"))
        self.assertFalse(SP.is_withheld_addon_slug("5c53de3b_mcp_bridge"))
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
        page = await self.read(self.service(journal_reader), sources=[self.OTHER])
        messages = [entry["message"] for entry in page["entries"]]
        # Raw and percent-encoded alike, the planted entry is withheld whole
        # (the fragment is a known secret of the journal screen), the rest kept.
        self.assertIn(hj.WITHHELD_MARKER, messages)
        self.assertFalse([message for message in messages if "connecting to" in message or "retry " in message])
        self.assertIn("Error: Connection refused", messages)
        self.assert_no_leak(page)
        for text in (self.secret[:12], self.secret[-12:]):
            filtered = await self.read(self.service(journal_reader), sources=[self.OTHER], text=text)
            self.assertEqual(filtered["returned"], 0)

    async def test_unconfigured_reads_are_unchanged_for_other_sources(self):
        journal_reader, _planned = self.recording()
        configured = await self.read(self.service(journal_reader), sources=[self.OTHER])
        SP.reset()
        journal_reader, _planned = self.recording()
        plain = await self.read(self.service(journal_reader), sources=[self.OTHER])
        self.assertEqual([entry["message"] for entry in configured["entries"]],
                         [entry["message"] for entry in plain["entries"]])


# ---------------------------------------------------------------------------
# Delta corrections of the independent review of 7d8f2158 (F1-F3).
# ---------------------------------------------------------------------------

# ha-mcp 8.5.0 ``start.py`` at 311d6dc273fb4e9a5b8cde0de15f69472a64fe44:
# ``_SECRET_PATH_RE = re.compile(r"^/(?!.*://)\\S{7,}$")`` (``config.yaml``
# ``secret_path: str?``; the path is served as given, no reserved words).
SECRET_PATH_85 = re.compile(r"^/(?!.*://)\S{7,}$")
# Endpoint shapes appended after a secret path: Engineering's ``/mcp`` (the
# parser compares ``mcp``/``sse`` without case) and the exact-case ha-mcp
# 9.1 ``EndpointSelectors`` suffixes, plus none (8.5 serves the path itself).
ENDPOINTS = ("", "/mcp", "/sse", "/MCP", "/readonly", "/catalog/full", "/catalog/search",
             "/readonly/catalog/full", "/readonly/catalog/search")


def secret_path_bodies() -> dict[str, str]:
    """Accepted-grammar ``secret_path`` values, ordinary and edge (synthetic)."""

    token = canary()
    hexed = secrets.token_hex(4)
    unicode_body = "ключ-секрет-" + hexed
    letters = synthetic_letters(3)
    return {
        "default_shape": "/" + token,
        "selector_word_readonly": "/readonly",
        "selector_word_upper": "/READONLY",
        "selector_word_mixed": "/ReadOnly",
        "selector_route_as_path": "/readonly/mcp",
        "selector_catalog_as_path": "/catalog/full",
        "selector_catalog_search_as_path": "/catalog/search",
        "selector_full_chain_as_path": "/readonly/catalog/full",
        "selector_before_secret": "/catalog/" + token,
        "encoded_short_decoding": "/%41%42%43",
        "encoded_short_decoding_4": "/%41%42%43%44",
        # Round 3: decodings of one to six characters, each a complete path.
        "encoded_short_random": "/" + "".join(f"%{ord(char):02X}" for char in letters),
        "encoded_one_character": "/" + quote(chr(0x4E00 + secrets.randbelow(0x5000))),
        "encoded_slashes_short": "/%2F%2F" + letters[:2],
        "encoded_seven_as_written": "/%7E" + hexed[:4],
        "encoded_tilde_7": "/%7E" + hexed[:6],
        "seven_character_body": "/" + hexed[:7],
        "short_segments_only": "/" + "/".join(hexed),
        "custom_multi_segment": "/team-x/" + token + "/vault",
        "encoded_slash": "/" + quote(token) + "%2Fmore",
        "trailing_slash": "/" + token + "/",
        "double_slash": "//" + token,
        "unicode_raw": "/" + unicode_body,
        "unicode_encoded": "/" + quote(unicode_body),
        "selector_suffix_in_body": "/" + token + "-readonly",
    }


CREDENTIAL_FORMS = {
    "path_only": ("", ""),
    "userinfo": ("synthuser:" + "pw-" + "SYNTH" + "%s" + "@", ""),
    "short_userinfo": ("u@", ""),
    "query": ("", "?token=SYNTH%s"),
    "short_query": ("", "?k=v"),
}


def synthetic_letters(count: int) -> str:
    """Random upper-case letters (an unmistakably synthetic short path body)."""

    return "".join(chr(ord("A") + secrets.randbelow(26)) for _ in range(count))


def accepted(value: str) -> bool:
    try:
        return parse_upstream_dashboard_endpoint(value) is not None
    except ValueError:
        return False


def grammar_cases() -> list[tuple[str, str, dict[str, str]]]:
    """``(label, url, secrets)``: every combination the parser accepts."""

    cases = []
    for body_name, body in secret_path_bodies().items():
        assert SECRET_PATH_85.match(body), body_name
        for endpoint in ENDPOINTS:
            for form, (userinfo, query) in CREDENTIAL_FORMS.items():
                nonce = secrets.token_hex(5)
                userinfo = userinfo.replace("%s", nonce)
                query = query.replace("%s", nonce)
                value = f"http://{userinfo}local-ha-mcp:9583{body}{endpoint}{query}"
                if not accepted(value):
                    continue
                parsed = urlsplit(value)
                forbidden = {"url": value, "path": parsed.path, "decoded_path": unquote(parsed.path),
                             "secret_path": body, "decoded_secret_path": unquote(body)}
                if parsed.password:
                    forbidden["password"] = parsed.password
                for _key, item in parse_qsl(parsed.query):
                    forbidden["query_value"] = item
                # A percent-encoded secret path's complete decoding stays
                # forbidden however short it is (round 3); other values below
                # the credential bound are not secrets.
                encoded = unquote(body) != body
                forbidden = {name: text for name, text in forbidden.items()
                             if len(text) >= SP.MIN_FRAGMENT
                             or (encoded and name in ("decoded_path", "decoded_secret_path"))}
                cases.append((f"{body_name}{endpoint or '/'}[{form}]", value, forbidden))
    return cases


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


class GrammarContainmentTests(unittest.TestCase):
    """F1: no accepted ``upstream_dashboard_mcp_url`` disables the guard."""

    def setUp(self) -> None:
        self.addCleanup(SP.reset)

    def assert_contained(self, text: str, forbidden: dict[str, str], surface: str) -> None:
        seen = all_views(text)
        for name, secret in forbidden.items():
            if any(secret in view for view in seen):
                # The message names the surface and the field, never the value.
                self.fail(f"{name} leaked through {surface}")

    def test_every_accepted_custom_path_is_configured_and_contained_on_every_surface(self):
        cases = grammar_cases()
        # Not vacuous: the sweep reaches every body and the edge values the
        # review named (``/readonly/mcp``, ``/%41%42%43/mcp``). Unencoded
        # route-word paths stay accepted (Josh decision 2026-11-07 limits the
        # route-word refusal to percent-encoded spans).
        self.assertGreaterEqual(len(cases), 400)
        labels = {label for label, _value, _forbidden in cases}
        for required in ("selector_word_readonly/mcp[path_only]", "encoded_short_decoding/mcp[path_only]",
                         "encoded_short_decoding/[path_only]", "encoded_one_character/mcp[path_only]",
                         "encoded_slashes_short/[path_only]", "encoded_seven_as_written/mcp[query]",
                         "selector_route_as_path/[path_only]", "seven_character_body/[query]",
                         "seven_character_body/mcp[short_userinfo]", "short_segments_only/[short_query]",
                         "selector_word_upper/mcp[path_only]", "selector_catalog_as_path/mcp[query]",
                         "selector_full_chain_as_path/sse[userinfo]"):
            self.assertIn(required, labels)
        for label, value, forbidden in cases:
            with self.subTest(case=label):
                SP.configure(value)
                self.assertTrue(SP.fragments())
                self.assertGreaterEqual(SP.fragment_count(), 1)
                line = f"connect failed: All connection attempts failed for url '{value}' (retry 2)"
                sentences = [line, quote(value, safe=""), json.dumps({"url": value}),
                             "secret_path " + forbidden.get("secret_path", value) + " in use",
                             "decoded " + forbidden.get("decoded_secret_path", value) + " in use"]
                for text in sentences:
                    self.assertTrue(SP.contains(text) or SP.redact(text) != text)
                    self.assert_contained(SP.redact(text), forbidden, "redact")
                self.assert_contained(
                    json.dumps(S.sanitize_untrusted_data({"error": line, value: sentences},
                                                         max_string=4096).value), forbidden, "sanitizer")
                self.assert_contained(dump_json({"url": value, "error": line, "nested": sentences}),
                                      forbidden, "response renderer")
                sink = io.StringIO()
                stream = SP.RedactingStream(sink)
                for text in sentences:
                    stream.write(text + "\n")
                stream.write("held " + value)
                stream.drain()
                self.assert_contained(sink.getvalue(), forbidden, "stream guard")
                header, body = guard_response(value.encode(), json.dumps({"text": line}).encode())
                self.assert_contained(header.decode() + body.decode(), forbidden, "listener guard")
                if "@" not in value:
                    # The host stays readable, so the error stays useful.
                    self.assertIn("local-ha-mcp:9583", SP.redact(line))

    def test_the_process_streams_contain_each_edge_value(self):
        for name in ("selector_word_readonly", "selector_route_as_path", "encoded_short_decoding",
                     "default_shape", "unicode_encoded"):
            body = secret_path_bodies()[name]
            value = f"http://local-ha-mcp:9583{body}" + ("" if body.endswith("/mcp") else "/mcp")
            self.assertTrue(accepted(value), name)
            with self.subTest(body=name):
                SP.configure(value)
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                        patch("atexit.register"):
                    SP.install_stream_guard()
                    print("retry " + value)
                    print("retry " + quote(value, safe=""), file=sys.stderr)
                    sys.stdout.drain()
                    sys.stderr.drain()
                self.assert_contained(out.getvalue() + err.getvalue(),
                                      {"url": value, "path": urlsplit(value).path}, "process streams")
                self.assertIn("retry http://local-ha-mcp:9583", out.getvalue())

    def test_selector_words_are_credentials_only_in_credential_position(self):
        # The review's two accepted values: each keeps a fragment. The
        # unencoded route-word path stays accepted (Josh decision 2026-11-07
        # limits the route-word refusal to percent-encoded spans), and so
        # does its exact-case variant.
        self.assertEqual(SP.derive_fragments("http://synthetic.invalid/readonly/mcp"), ("readonly",))
        self.assertEqual(SP.derive_fragments("http://synthetic.invalid/%41%42%43/mcp"),
                         ("%41%42%43", "/ABC/mcp"))
        self.assertTrue(accepted("http://synthetic.invalid/readonly/mcp"))
        self.assertEqual(SP.derive_fragments("http://synthetic.invalid/READONLY/mcp"), ("READONLY",))
        token = canary()
        # After a secret path, every supported endpoint suffix is not secret.
        for endpoint in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(SP.derive_fragments(url(token, endpoint)), (token,))
                SP.configure(url(token, endpoint))
                for text in ORDINARY:
                    self.assertEqual(SP.redact(text), text)
        # Selector matching is exact-case, as in 9.1: ``ReadOnly`` is text.
        SP.configure(url(token, "/ReadOnly"))
        self.assertIn("ReadOnly", SP.fragments())
        self.assertEqual(SP.redact("readonly"), "readonly")
        # A selector word that IS the configured credential is redacted
        # wherever it appears (a disclosed over-redaction of that one word,
        # never a disabled guard), while other selector text stays.
        SP.configure("http://synthetic.invalid/readonly/mcp")
        self.assertEqual(SP.redact("mode readonly"), "mode " + TOKEN)
        self.assertEqual(SP.redact("catalog/full and /mcp"), "catalog/full and /mcp")
        self.assertEqual(SP.redact("http://synthetic.invalid/readonly/mcp"),
                         "http://synthetic.invalid/" + TOKEN + "/mcp")
        SP.configure("http://synthetic.invalid/READONLY/mcp")
        self.assertEqual(SP.redact("mode READONLY"), "mode " + TOKEN)
        self.assertEqual(SP.redact("mode readonly"), "mode readonly")
        self.assertEqual(SP.redact("http://synthetic.invalid/READONLY/mcp"),
                         "http://synthetic.invalid/" + TOKEN + "/mcp")
        # The complete decoded path of a percent-encoded secret path is
        # matched whole with its ``/`` even when shorter than the bound (an
        # 8.5 secret path is ``/`` plus at least seven characters as
        # written), with and without the endpoint suffix; the bare three
        # letters are text.
        SP.configure("http://synthetic.invalid/%41%42%43/mcp")
        self.assertEqual(SP.redact("GET /%41%42%43/mcp"), "GET " + TOKEN)
        self.assertEqual(SP.redact("GET %41%42%43 only"), "GET " + TOKEN + " only")
        self.assertEqual(SP.redact("GET /ABC/mcp"), "GET " + TOKEN)
        self.assertEqual(SP.redact("secret_path /ABC in use"), "secret_path " + TOKEN + " in use")
        self.assertEqual(SP.redact("ABC"), "ABC")

    def test_refused_values_never_reach_an_output_and_unparseable_ones_fail_closed(self):
        settings = Settings(
            ha_url="http://supervisor/core", ha_token="synthetic-hamcp288-token",
            access_secret="synthetic-hamcp288-access-secret", port=8100,
            audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
            destructive_services=frozenset(),
        )
        from ha_mcp_engineering.application import validate_settings
        from ha_mcp_engineering.errors import ConfigurationError

        hexed = secrets.token_hex(4)
        refused = [f"{HOST}/mcp", f"{HOST}/catalog/full", f"{HOST}/{hexed[:7]}/mcp",
                   f"{HOST}/" + "/".join(hexed) + "/mcp", f"ftp://local-ha-mcp/{canary()}",
                   f"{HOST}/{canary()}#fragment"]
        for value in refused:
            with self.subTest(value=refused.index(value)):
                self.assertFalse(accepted(value))
                with self.assertRaises(ConfigurationError) as raised:
                    validate_settings(dataclasses.replace(settings, upstream_dashboard_mcp_url=value))
                message = json.dumps([str(raised.exception), raised.exception.details], default=str)
                self.assertIn("upstream_dashboard_mcp_url is malformed or lacks a secret-bearing credential",
                              message)
                self.assertNotIn(value, message)
                self.assertNotIn(urlsplit(value).path, message.replace("/mcp", ""))
        # A value urlsplit itself rejects is redacted whole (fail closed).
        broken = "http://[synthetic-" + secrets.token_hex(6) + "/" + canary()
        self.assertFalse(accepted(broken))
        SP.configure(broken)
        self.assertTrue(SP.fragments())
        self.assertEqual(SP.redact("x " + broken + " y"), "x " + TOKEN + " y")
        # And an accepted value always configures: the guard is never off.
        for _label, value, _forbidden in grammar_cases():
            self.assertTrue(SP.derive_fragments(value))


class DecodedShortPathTests(unittest.TestCase):
    """Round 3 (F1 residual): a percent-encoded secret path whose complete
    decoding is shorter than the credential bound is contained whole, with
    its ``/`` and without the endpoint suffix, on every surface."""

    ENDPOINT_SHAPES = ("/mcp", "", "/readonly/catalog/full", "/sse")

    def setUp(self) -> None:
        self.addCleanup(SP.reset)

    def configurations(self) -> list[tuple[str, str, str, str]]:
        """``(label, url, raw_path, decoded_path)``: accepted encoded-short values."""

        letters = synthetic_letters(3)
        bodies = {
            # The value the earlier review cited, and random decodings of
            # three, two and one characters.
            "abc": ("/%41%42%43", ""),
            "random_three": ("/" + "".join(f"%{ord(char):02X}" for char in letters), ""),
            "slashes_two": ("/%2F%2F" + letters[:2], ""),
            "one_character": ("/" + quote(chr(0x4E00 + secrets.randbelow(0x5000))), ""),
            # Seven characters as written: accepted with a query credential.
            "seven_as_written": ("/%7E" + secrets.token_hex(2), "?token=SYNTH" + secrets.token_hex(5)),
        }
        found = []
        for name, (body, query) in bodies.items():
            for endpoint in self.ENDPOINT_SHAPES:
                value = f"{HOST}{body}{endpoint}{query}"
                self.assertTrue(accepted(value), (name, endpoint))
                decoded = "/" + "/".join(part for part in unquote(body).split("/") if part)
                self.assertLess(len(decoded), SP.MIN_FRAGMENT)
                found.append((f"{name}{endpoint or '/'}", value, body, decoded))
        return found

    def texts(self, raw: str, decoded: str) -> list[str]:
        return [
            f"secret_path {decoded} in use",
            f"secret_path {raw} in use",
            f"path '{decoded}'",
            f"GET {decoded}?x=1",
            f"see {decoded}.",
            f"ends with {decoded}",
            decoded,
            json.dumps({"path": decoded, "raw": raw}),
            json.dumps(json.dumps({"path": decoded})),
            "retry " + quote(decoded, safe=""),
            f"connect to {HOST}{decoded}",
        ]

    def assert_contained(self, text: str, forbidden: dict[str, str], surface: str) -> None:
        seen = all_views(text)
        for name, secret in forbidden.items():
            if any(secret in view for view in seen):
                self.fail(f"{name} leaked through {surface}")

    def test_the_complete_decoded_path_is_contained_on_every_surface(self):
        for label, value, raw, decoded in self.configurations():
            with self.subTest(case=label):
                SP.configure(value)
                forbidden = {"raw_path": raw, "decoded_path": decoded}
                texts = self.texts(raw, decoded)
                for text in texts:
                    self.assertNotEqual(SP.redact(text), text)
                    self.assert_contained(SP.redact(text), forbidden, "redact")
                self.assert_contained(
                    json.dumps(S.sanitize_untrusted_data({"texts": texts, decoded: raw},
                                                         max_string=4096).value),
                    forbidden, "sanitizer")
                self.assert_contained(dump_json({"texts": texts, "path": decoded}), forbidden,
                                      "response renderer")
                sink = io.StringIO()
                stream = SP.RedactingStream(sink)
                for text in texts:
                    stream.write(text + "\n")
                stream.write("held " + decoded)
                stream.drain()
                self.assert_contained(sink.getvalue(), forbidden, "stream guard")
                header, body = guard_response(f"{HOST}{decoded}".encode(),
                                              json.dumps({"path": decoded, "raw": raw}).encode())
                self.assert_contained(header.decode() + body.decode(), forbidden, "listener guard")
                self.assertTrue(header.startswith(HOST.encode()))

    def test_split_writes_never_reassemble_the_decoded_path(self):
        for label, value, raw, decoded in self.configurations():
            with self.subTest(case=label):
                SP.configure(value)
                forbidden = {"raw_path": raw, "decoded_path": decoded}
                line = f"secret_path {decoded} in use; raw {raw}; GET {HOST}{decoded}/mcp\n"
                for size in (1, 2, 3, 5):
                    sink = io.StringIO()
                    stream = SP.RedactingStream(sink)
                    for start in range(0, len(line), size):
                        stream.write(line[start:start + size])
                    self.assert_contained(sink.getvalue(), forbidden, f"stream guard split {size}")
                    self.assertIn("local-ha-mcp:9583", sink.getvalue())
                # A path written last, with no line end, is drained whole.
                sink = io.StringIO()
                stream = SP.RedactingStream(sink)
                for char in "held " + decoded:
                    stream.write(char)
                stream.drain()
                self.assert_contained(sink.getvalue(), forbidden, "stream guard drain")

    def test_the_process_streams_contain_the_decoded_path(self):
        for label, value, raw, decoded in self.configurations():
            with self.subTest(case=label):
                SP.configure(value)
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, "stdout", out), patch.object(sys, "stderr", err), \
                        patch("atexit.register"):
                    SP.install_stream_guard()
                    print("secret_path " + decoded + " in use")
                    print("retry " + HOST + decoded, file=sys.stderr)
                    sys.stdout.drain()
                    sys.stderr.drain()
                self.assert_contained(out.getvalue() + err.getvalue(),
                                      {"raw_path": raw, "decoded_path": decoded}, "process streams")
                self.assertIn("retry " + HOST, err.getvalue())

    def test_ordinary_text_hosts_and_bare_words_are_kept(self):
        letters = synthetic_letters(3)
        value = HOST + "/" + "".join(f"%{ord(char):02X}" for char in letters) + "/mcp"
        SP.configure(value)
        decoded = "/" + letters
        kept = [
            *ORDINARY,
            letters, f"x {letters} y", f"{decoded}D", f"{decoded}-x", f"{decoded}_x", f"{decoded}9",
            f"/x{letters}", decoded[:-1] + "...", f"cut {decoded[:-1]}", f"connect to {HOST}/mcp",
        ]
        for text in kept:
            self.assertEqual(SP.redact(text), text)
        self.assertEqual(SP.redact(f"connect to {HOST}{decoded}/mcp"), f"connect to {HOST}{TOKEN}")
        self.assertEqual(SP.redact(f"GET {decoded}/other"), f"GET {TOKEN}/other")
        # The short path is matched whole only: it is never a cut piece, and
        # never one of the literal known secrets the journal screen withholds
        # a whole entry for, so it cannot widen that screen.
        self.assertNotIn(decoded, SP.fragments())
        self.assertTrue(all(len(fragment) >= SP.MIN_FRAGMENT for fragment in SP.fragments()))
        # Bytes: the same-length mask; an ASCII continuation is not masked.
        header, body = guard_response(f"{HOST}{decoded}D".encode(), f"{decoded}".encode())
        self.assertEqual(header, f"{HOST}{decoded}D".encode())
        self.assertEqual(body, SP.MASK_BYTE * len(decoded))

    def test_a_path_shorter_than_the_secret_path_grammar_is_not_a_whole_path(self):
        # ``/`` plus fewer than seven characters as written is not an 8.5
        # ``secret_path``; with a query credential the URL is accepted, the
        # query is the credential and the short path stays readable text.
        query = "SYNTH" + secrets.token_hex(6)
        value = f"{HOST}/%41/mcp?token={query}"
        self.assertTrue(accepted(value))
        SP.configure(value)
        self.assertEqual(SP.redact("GET /A/b"), "GET /A/b")
        self.assertEqual(SP.redact("token " + query), "token " + TOKEN)
        # And a path that is not encoded adds no whole path: unchanged.
        token = canary()
        SP.configure(url(token))
        self.assertEqual(SP.derive_fragments(url(token)), (token,))


def endpoint_words() -> list[str]:
    """The words of the code's own endpoint suffix set: the selector words
    (exact case) and the route segments. Read at test time so that the
    module still imports on reviewed heads that predate the names."""

    selectors = getattr(SP, "SELECTOR_SUFFIXES", ())
    return sorted({word for suffix in selectors for word in suffix} | set(getattr(SP, "ROUTE_SEGMENTS", ())))


class SeparatorOnlySecretPathTests(unittest.TestCase):
    """Round 4 (Codex round-3 Low; architect ruling 2026-11-07): a secret path
    span that percent-decodes to nothing but ``/`` is refused at configuration
    validation with a reason that names ``upstream_dashboard_mcp_url`` and
    carries no part of the value; if the redaction is configured with one
    anyway, the endpoint suffix left after decoding is never an anchor.

    ``/`` is the only separator: ``secret_paths._derive`` decodes the path
    once and splits it on ``/`` alone (``\\`` and a doubly encoded ``%252F``
    are ordinary characters there). An empty decoding is the same case: a
    non-empty span never decodes to the empty string, so "empty" means
    nothing remains once the separators are removed."""

    ROUTE_TEXTS = ("GET /mcp", "POST /sse 200", "GET /MCP", "/readonly/catalog/full", "/readonly/catalog/search",
                   "/catalog/full", "mode readonly", "catalog/search", f"connect to {HOST}/mcp",
                   f"connect to {HOST}/readonly/catalog/full", "/readonly", "/mcp")
    # Derived from the code's endpoint suffix set, never hard-coded; the
    # pinned set is the 9.1 selectors plus Engineering's routes.
    ROUTE_WORDS = frozenset(word.lower() for word in endpoint_words())
    REASON = "SEPARATOR_ONLY_SECRET_PATH_REASON"
    ERROR = "SeparatorOnlySecretPathError"
    PREDICATE = "separator_only_secret_path"
    STARTUP_BODY = "/%2F%2F%2F"
    MINIMUM_CASES = 200

    def setUp(self) -> None:
        self.addCleanup(SP.reset)
        # HAMCP-726: main() also installs the process-wide known-secret set.
        from ha_mcp_engineering import secret_set

        self.addCleanup(secret_set.reset)
        self.assertGreaterEqual(self.ROUTE_WORDS, {"mcp", "sse", "readonly", "catalog", "full", "search"})

    def bodies(self) -> dict[str, str]:
        many = "/" + "".join(secrets.choice(("%2F", "%2f")) for _ in range(3 + secrets.randbelow(6)))
        return {
            "upper_three": "/%2F%2F%2F",
            "lower_three": "/%2f%2f%2f",
            "mixed_case": "/%2F%2f%2F%2f",
            "raw_then_encoded": "/%2F/%2F%2F%2F",
            "encoded_then_raw": "/%2F%2F%2F//%2F",
            "double_raw_slash": "//%2F%2F%2F",
            "random_count_and_case": many,
            # Below the credential bound as written: refused by the specific
            # reason too, with or without another credential.
            "two_escapes": "/%2F%2F",
            "one_escape": "/%2F",
        }

    def values(self) -> list[tuple[str, str, str]]:
        """``(label, url, body)`` for every body, endpoint and credential form."""

        found = []
        for name, body in self.bodies().items():
            for endpoint in ENDPOINTS:
                for form, (userinfo, query) in (("path_only", ("", "")),
                                                ("query", ("", "?token=SYNTH%s")),
                                                ("userinfo", ("synthuser:pw-SYNTH%s@", ""))):
                    nonce = secrets.token_hex(5)
                    value = (f"http://{userinfo.replace('%s', nonce)}local-ha-mcp:9583{body}{endpoint}"
                             f"{query.replace('%s', nonce)}")
                    found.append((f"{name}{endpoint or '/'}[{form}]", value, body))
        return found

    def settings(self, value: str) -> Settings:
        return Settings(
            ha_url="http://supervisor/core", ha_token="synthetic-hamcp288-token",
            access_secret="synthetic-hamcp288-access-secret", port=8100,
            audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
            destructive_services=frozenset(), upstream_dashboard_mcp_url=value,
        )

    def assert_no_value_text(self, message: str, value: str, body: str) -> None:
        # Messages name the case, never a value: no part of the URL, no
        # escape and no decoded word (the option name aside, which holds
        # ``mcp``).
        message = message.lower().replace("upstream_dashboard_mcp_url", "")
        for name, text in (("url", value), ("body", body), ("decoded_body", unquote(body)),
                           ("path", urlsplit(value).path), ("escape", "%")):
            self.assertNotIn(text.lower(), message, name)
        for word in unquote(body).split("/"):
            if word:
                self.assertNotIn(word.lower(), message, "decoded word")

    def test_the_secret_path_is_refused_with_a_reason_naming_the_option(self):
        from ha_mcp_engineering import configuration as C
        from ha_mcp_engineering.application import validate_settings
        from ha_mcp_engineering.errors import ConfigurationError

        reason = getattr(C, self.REASON, None)
        cases = self.values()
        self.assertGreaterEqual(len(cases), self.MINIMUM_CASES)
        for label, value, body in cases:
            with self.subTest(case=label):
                self.assertFalse(accepted(value))
                with self.assertRaises(ValueError) as parsed:
                    parse_upstream_dashboard_endpoint(value)
                self.assertEqual(type(parsed.exception).__name__, self.ERROR)
                self.assertEqual(str(parsed.exception), reason)
                with self.assertRaises(ConfigurationError) as raised:
                    validate_settings(self.settings(value))
                self.assertIn(reason, raised.exception.details["issues"])
                message = json.dumps([str(raised.exception), raised.exception.details], default=str)
                self.assertIn("upstream_dashboard_mcp_url", message)
                self.assertNotIn("lacks a secret-bearing credential", message)
                self.assert_no_value_text(message, value, body)
        # The reason names the option to fix and holds no path text at all;
        # the redaction module recognizes every refused value the same way.
        self.assertIsInstance(reason, str)
        self.assertTrue(reason.startswith("upstream_dashboard_mcp_url: "))
        self.assertNotIn("/", reason)
        self.assertNotIn("%", reason)
        predicate = getattr(SP, self.PREDICATE, None)
        self.assertTrue(callable(predicate))
        self.assertTrue(all(predicate(value) for _label, value, _body in cases))

    def test_the_operator_sees_the_reason_at_startup_and_nothing_starts(self):
        from ha_mcp_engineering import application, configuration as C

        reason = getattr(C, self.REASON, None)

        value = f"{HOST}{self.STARTUP_BODY}/mcp"
        logged = []
        with patch.object(application, "load_settings", return_value=self.settings(value)), \
                patch.object(SP, "install_stream_guard"), patch.object(application, "configure_logging"), \
                patch.object(application, "log_event", side_effect=lambda *a, **k: logged.append((a, k))), \
                patch.object(application, "_serve") as serve, patch.object(application, "create_application") as built:
            with self.assertRaises(SystemExit) as stopped:
                application.main()
        self.assertEqual(str(stopped.exception), "FATAL: beta configuration validation failed; review structured logs")
        serve.assert_not_called()
        built.assert_not_called()
        events = [(args[2], kwargs.get("context")) for args, kwargs in logged]
        self.assertEqual(events[-1][0], "startup_validation_failed")
        self.assertIn(reason, events[-1][1]["issues"])
        self.assert_no_value_text(json.dumps(events, default=str), value, self.STARTUP_BODY)

    def test_configured_anyway_the_endpoint_suffix_is_never_an_anchor(self):
        for label, value, body in self.values():
            with self.subTest(case=label):
                SP.configure(value)
                # The guard stays on: an encoded spelling as written is still
                # redacted (a body with no encoded segment at the bound and no
                # other credential has no fragment; the parser refuses it).
                encoded = [segment for segment in body.split("/")
                           if len(segment) >= SP.MIN_FRAGMENT and unquote(segment) != segment]
                if encoded or not label.endswith("[path_only]"):
                    self.assertTrue(SP.fragments())
                    self.assertNotEqual(SP.redact("retry " + value), "retry " + value)
                for segment in encoded:
                    self.assertNotIn(segment, SP.redact("retry " + value))
                # Nothing decoded is derived: no whole path, and no fragment
                # or credential is a route word, a route or a bare run of
                # ``/`` (the escapes as written are the raw spelling).
                fragments, credentials, whole_paths = SP._derive(value)
                self.assertEqual(whole_paths, ())
                for item in fragments + credentials:
                    self.assertNotIn(item.strip("/").lower(), self.ROUTE_WORDS)
                    self.assertFalse(set(item.lower().split("/")) <= self.ROUTE_WORDS | {""})
                # Ordinary route text is kept on every surface.
                for text in self.ROUTE_TEXTS:
                    self.assertEqual(SP.redact(text), text)
                self.assertEqual(json.loads(dump_json({"route": "GET /mcp"}))["route"], "GET /mcp")
                sink = io.StringIO()
                stream = SP.RedactingStream(sink)
                stream.write("GET /mcp\nmode readonly\n")
                stream.drain()
                self.assertEqual(sink.getvalue(), "GET /mcp\nmode readonly\n")
                header, response = guard_response(f"{HOST}/mcp".encode(), b"GET /mcp readonly")
                self.assertEqual((header, response), (f"{HOST}/mcp".encode(), b"GET /mcp readonly"))

    def test_paths_with_other_content_are_accepted_and_unchanged(self):
        # Positive controls: only a span of separators is refused. ``\\`` and
        # a doubly encoded slash are not separators in one decoding; a URL
        # whose path has no span before the endpoint suffix has no secret
        # path to refuse; the round-3 encoded short paths keep their anchors.
        letters = synthetic_letters(2)
        token = canary()
        nonce = secrets.token_hex(5)
        kept = {
            "default_shape": (url(token), None),
            "encoded_default": (url(quote(token, safe="")), None),
            "abc": (f"{HOST}/%41%42%43/mcp", "/ABC"),
            "slashes_then_letters": (f"{HOST}/%2F%2F{letters}/mcp", "/" + letters),
            "letters_then_slashes": (f"{HOST}/{letters}%2F%2F%2F/mcp", "/" + letters),
            "backslashes": (f"{HOST}/%5C%5C%5C/mcp", "/\\\\\\"),
            "double_encoded_slashes": (f"{HOST}/%252F%252F/mcp", "/%2F%2F"),
            "no_span_query": (f"{HOST}/mcp?token=SYNTH{nonce}", None),
            "raw_slashes_no_span_query": (f"{HOST}//mcp?token=SYNTH{nonce}", None),
        }
        for name, (value, whole) in kept.items():
            with self.subTest(case=name):
                self.assertTrue(accepted(value))
                SP.configure(value)
                self.assertEqual(SP._derive(value)[2], (whole,) if whole else ())
                if whole:
                    self.assertEqual(SP.redact(f"secret_path {whole} in use"), f"secret_path {TOKEN} in use")
                self.assertNotEqual(SP.redact("retry " + value), "retry " + value)
                for text in self.ROUTE_TEXTS:
                    self.assertEqual(SP.redact(text), text)
        # The original three-letter value still configures its whole path.
        self.assertEqual(SP.derive_fragments(f"{HOST}/%41%42%43/mcp"), ("%41%42%43", "/ABC/mcp"))


class RouteOnlySecretPathTests(SeparatorOnlySecretPathTests):
    """Round 4 follow-up (Josh decisions 2026-11-07, the second limiting the
    first to percent-encoded spans): a percent-encoded secret path span that,
    after percent-decoding once and dropping ``/`` separators, holds nothing
    but endpoint route words (``/%2F%2Fmcp`` or ``/%2F%2F%2F/%6Dcp`` before
    ``/mcp``) is refused the same way, and configured anyway it never makes
    an endpoint route an anchor. A route word is a word of the code's own
    endpoint suffix set (``SP.SELECTOR_SUFFIXES`` in exact case,
    ``SP.ROUTE_SEGMENTS`` without case). An unencoded route-word span
    (``/readonly/mcp``) is accepted and behaves exactly as before round 4.
    Runs every inherited test with the encoded bodies; the positive controls
    are its own."""

    REASON = "ROUTE_ONLY_SECRET_PATH_REASON"
    ERROR = "RouteOnlySecretPathError"
    PREDICATE = "route_only_secret_path"
    STARTUP_BODY = "/%2F%2Fmcp"
    MINIMUM_CASES = 600
    ROUTE_ENDPOINTS = ("/mcp", "/sse", "/MCP")
    # Behavior pinned from d4e37618 (identical on 2524b2f7): acceptance,
    # ``_derive`` and the route text each configuration redacts. ``GET /mcp``
    # and ``POST /sse 200`` are never redacted by any of them.
    UNENCODED = {
        "/readonly/mcp": (True, (("readonly",), ("readonly",), ()),
                          {"mode readonly": "mode " + TOKEN, "/readonly/catalog/full": f"/{TOKEN}/catalog/full"}),
        "/readonly/sse": (True, (("readonly",), ("readonly",), ()),
                          {"mode readonly": "mode " + TOKEN, "/readonly/catalog/full": f"/{TOKEN}/catalog/full"}),
        "/readonly/MCP": (True, (("readonly",), ("readonly",), ()),
                          {"mode readonly": "mode " + TOKEN, "/readonly/catalog/full": f"/{TOKEN}/catalog/full"}),
        "/readonly/readonly": (True, (("readonly",), ("readonly",), ()),
                               {"mode readonly": "mode " + TOKEN,
                                "/readonly/catalog/full": f"/{TOKEN}/catalog/full"}),
        "/readonly/catalog/mcp": (True, (("readonly/catalog", "readonly"), ("readonly/catalog", "readonly"), ()),
                                  {"mode readonly": "mode " + TOKEN, "/readonly/catalog/full": f"/{TOKEN}/full"}),
        "/mcp/mcp?token=SYNTHtok12345678": (True, (("SYNTHtok12345678", "/mcp/mcp"), ("SYNTHtok12345678",), ()),
                                            {}),
        "/catalog/catalog/full": (False, (("/catalog",), (), ()),
                                  {"GET /catalog/full": f"GET {TOKEN}/full",
                                   "/readonly/catalog/full": f"/readonly{TOKEN}/full"}),
        "/catalog/catalog/full?token=SYNTHtok12345678": (
            True, (("SYNTHtok12345678", "/catalog"), ("SYNTHtok12345678",), ()),
            {"GET /catalog/full": f"GET {TOKEN}/full", "/readonly/catalog/full": f"/readonly{TOKEN}/full"}),
        "/catalog/mcp?token=SYNTHtok12345678": (
            True, (("SYNTHtok12345678", "catalog/mcp", "/catalog"), ("SYNTHtok12345678",), ()),
            {"GET /catalog/full": f"GET {TOKEN}/full", "/readonly/catalog/full": f"/readonly{TOKEN}/full"}),
        "/full/readonly/catalog/full": (True, (("full/readonly/catalog/full",), (), ()), {}),
        "/sse/mcp": (False, (("/sse/mcp",), (), ()), {}),
        "/search/sse?token=SYNTHtok12345678": (True, (("SYNTHtok12345678", "search/sse"), ("SYNTHtok12345678",), ()),
                                               {}),
        "/mcp/sse": (False, (("/mcp/sse",), (), ()), {}),
    }
    PINNED_TEXTS = ("GET /mcp", "POST /sse 200", "mode readonly", "GET /catalog/full", "/readonly/catalog/full")

    def bodies(self) -> dict[str, str]:
        found = {}
        for word in endpoint_words():
            found[f"slashes_{word}"] = f"/%2F%2F{word}"
            found[f"encoded_upper_{word}"] = f"/%2F%2F%2F/%{ord(word[0]):02X}{word[1:]}"
            found[f"encoded_lower_{word}"] = f"/%2F%2F%2F/%{ord(word[0]):02x}{word[1:]}"
        for word in sorted(getattr(SP, "ROUTE_SEGMENTS", ())):
            # Route segments compare without case, as the parser does.
            found[f"upper_{word}"] = "/%2F%2F" + word.upper()
            found[f"escaped_upper_{word}"] = f"/%2F%2F%{ord(word[0].upper()):02X}{word[1:]}"
        found["selector_chain"] = "/%2Freadonly%2Fcatalog%2Ffull"
        found["encoded_words_raw_slash"] = "/%63atalog/%73earch"
        found["repeated_route"] = "/%2Fmcp%2Fmcp%2Fsse"
        return found

    def unencoded(self) -> dict[str, str]:
        return {f"plain_{word}": f"/{word}" for word in endpoint_words()}

    def unencoded_values(self) -> list[tuple[str, str]]:
        # An unencoded body is a span only with an endpoint after it; a route
        # segment endpoint is never part of a selector suffix.
        found = []
        for name, body in self.unencoded().items():
            for endpoint in self.ROUTE_ENDPOINTS:
                for form, (userinfo, query) in (("path_only", ("", "")),
                                                ("query", ("", "?token=SYNTH%s")),
                                                ("userinfo", ("synthuser:pw-SYNTH%s@", ""))):
                    nonce = secrets.token_hex(5)
                    value = (f"http://{userinfo.replace('%s', nonce)}local-ha-mcp:9583{body}{endpoint}"
                             f"{query.replace('%s', nonce)}")
                    found.append((f"{name}{endpoint}[{form}]", value))
        return found

    def test_unencoded_route_word_paths_are_accepted_as_before(self):
        # Josh decision 2026-11-07: the route-word refusal applies only to a
        # percent-encoded span. An unencoded one is never route-only, is
        # never refused for it, and keeps the pre-round-4 behavior.
        from ha_mcp_engineering.application import validate_settings
        from ha_mcp_engineering.errors import ConfigurationError

        def issues(value: str) -> list[str]:
            try:
                validate_settings(self.settings(value))
            except ConfigurationError as exc:
                return [str(issue) for issue in exc.details.get("issues", [])]
            return []

        cases = self.unencoded_values()
        self.assertGreaterEqual(len(cases), 50)
        for label, value in cases:
            with self.subTest(case=label):
                self.assertFalse(getattr(SP, self.PREDICATE, lambda _value: False)(value))
                try:
                    parse_upstream_dashboard_endpoint(value)
                except ValueError as exc:
                    # Only the existing generic rule (no credential of the
                    # bound) refuses some of them, as on d4e37618.
                    self.assertNotIn(type(exc).__name__, (self.ERROR, "SeparatorOnlySecretPathError"))
                    self.assertTrue(label.endswith("[path_only]"))
                    self.assertTrue(issues(value))
                    self.assertFalse(any("route words" in issue for issue in issues(value)))
                    continue
                self.assertFalse(any("route words" in issue for issue in issues(value)))
                SP.configure(value)
                self.assertTrue(SP.fragments())
                self.assertNotEqual(SP.redact("retry " + value), "retry " + value)
                for text in ("GET /mcp", "POST /sse 200", "GET /MCP", f"connect to {HOST}/mcp"):
                    self.assertEqual(SP.redact(text), text)
        for path, (is_accepted, derived, redacted) in self.UNENCODED.items():
            value = HOST + path
            with self.subTest(pinned=path):
                self.assertEqual(accepted(value), is_accepted)
                self.assertEqual(SP._derive(value), derived)
                SP.configure(value)
                for text in self.PINNED_TEXTS:
                    self.assertEqual(SP.redact(text), redacted.get(text, text))

    def test_paths_with_other_content_are_accepted_and_unchanged(self):
        # Positive controls: a route word with other content, a word in a
        # case the grammar does not route, and a path that is only an
        # endpoint suffix (no span) are accepted as before.
        token = canary()
        nonce = secrets.token_hex(5)
        kept = {
            "default_shape": (url(token), None),
            "route_word_then_letter": (f"{HOST}/%2F%2FmcpX/mcp", "/mcpX"),
            "letter_then_route_word": (f"{HOST}/%2F%2Fxmcp/mcp", "/xmcp"),
            "route_word_split": (f"{HOST}/%2F%2Fmc%2Fp/mcp", "/mc/p"),
            "route_word_with_digit": (f"{HOST}/%2F%2F%2F/%6Dcp2/mcp", "/mcp2"),
            "route_word_hyphenated": (f"{HOST}/mcp%2Dx%2F/mcp", "/mcp-x"),
            "route_word_and_other": (f"{HOST}/%2F%2Fmcp%2Fx/mcp", "/mcp/x"),
            "selector_word_other_case": (f"{HOST}/%2F%2FReadOnly/mcp", None),
            "selector_word_upper_plain": (f"{HOST}/READONLY/mcp", None),
            "long_route_prefixed": (f"{HOST}/%6Dcp-{token}/mcp", None),
            "no_span_query": (f"{HOST}/mcp?token=SYNTH{nonce}", None),
        }
        for name, (value, whole) in kept.items():
            with self.subTest(case=name):
                self.assertTrue(accepted(value))
                # Unchanged by the fix: these hold on the reviewed head too.
                self.assertFalse(getattr(SP, "route_only_secret_path", lambda _value: False)(value))
                SP.configure(value)
                self.assertEqual(SP._derive(value)[2], (whole,) if whole else ())
                if whole:
                    self.assertEqual(SP.redact(f"secret_path {whole} in use"), f"secret_path {TOKEN} in use")
                self.assertNotEqual(SP.redact("retry " + value), "retry " + value)
                for text in self.ROUTE_TEXTS:
                    self.assertEqual(SP.redact(text), text)
        # A path that is only an endpoint suffix has no secret path span to
        # refuse; its whole path stays the fail-safe credential, as before.
        for value in (f"{HOST}/readonly?token=SYNTH{nonce}", f"{HOST}/readonly/catalog/full?token=SYNTH{nonce}",
                      f"{HOST}/readonly"):
            with self.subTest(no_span=value):
                self.assertTrue(accepted(value))
                SP.configure(value)
                self.assertTrue(SP.fragments())
                self.assertNotEqual(SP.redact("retry " + value), "retry " + value)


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
                self.assertTrue(SP.contains(text))
                self.assert_never_decodes_to_the_path(SP.redact(text))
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

    def test_the_renderer_screens_values_before_serialization(self):
        # A scalar holding only a cut piece of the path is redacted by its
        # own edge rule; the serialized text alone carries no whole match.
        data = {"error": "failed for " + HOST + "/" + self.secret[:14], "tail": self.secret[-10:] + " end"}
        self.assertFalse(SP.contains(json.dumps(data, indent=2)))
        rendered = json.loads(dump_json(data))
        self.assertEqual(rendered["error"], "failed for " + HOST + "/" + TOKEN)
        self.assertEqual(rendered["tail"], TOKEN + " end")

    def test_ordinary_escapes_and_backslashes_are_kept(self):
        ordinary = {"name": "caf\u00e9 \u2603", "escaped": "caf\\u00e9", "path": "C:\\Users\\readonly",
                    "json": json.dumps({"a": "\u00e9\\u0041"}), "items": list(ORDINARY)}
        SP.reset()
        before = dump_json(ordinary)
        SP.configure(url(self.secret))
        self.assertEqual(dump_json(ordinary), before)
        for text in ordinary.values():
            if isinstance(text, str):
                self.assertEqual(SP.redact(json.dumps(text)), json.dumps(text))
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

        hold = SP._STATE.tail_window
        self.assertLess(hold, Small.MAX_PENDING // 2)
        bound = Small.MAX_PENDING
        for form, target in (("url", url(self.secret)), ("quoted", quote(url(self.secret), safe="")),
                             ("unicode", HOST + "/" + "".join(f"\\u{ord(c):04x}" for c in self.secret))):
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

    def test_a_held_tail_after_a_bounded_write_keeps_its_cut_evidence(self):
        # The stream's own cut is evidence of a cut: a fragment piece at the
        # start of the held text is redacted by the edge rule even when the
        # line then ends with nothing else beside it.
        sink = io.StringIO()
        stream = SP.RedactingStream(sink)
        stream.write("x" * (self.MAX + 1))
        self.assertTrue(stream._cut)
        stream._pending = self.secret[-12:]
        stream.write("\n")
        self.assertEqual(sink.getvalue().split("\n")[0][-len(TOKEN):], TOKEN)
        self.assertFalse(stream._cut)
        self.assertEqual(SP.redact_lines(self.secret[-12:]), self.secret[-12:])
        self.assertEqual(SP.redact_lines(self.secret[-12:], cut_before=True), TOKEN)
        self.assertEqual(SP.redact_lines(self.secret[:12], cut_after=True), TOKEN)


if __name__ == "__main__":
    unittest.main()
