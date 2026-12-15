"""HAMCP-726 (E2): one process-wide known-secret set for every screen.

Each screen used to see only the secrets its caller passed; the audit sink,
structured log events and the dependency analysis passed the access secret
alone. Startup now configures one set (the access secret, the Core token and
the endpoint's credential parts, never a query key name or a credential key
word), and every primitive that compares text with known secrets reads it.
D68b: the endpoint's ``secret_values`` keeps query values and drops query key
names. Every value here is synthetic.
"""

from __future__ import annotations

import ast
import dataclasses
import io
import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import application  # noqa: E402
from ha_mcp_engineering import secret_paths as SP  # noqa: E402
from ha_mcp_engineering import secret_set as SS  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.audit_baseline import capture_contracts, storage_screen  # noqa: E402
from ha_mcp_engineering.backup_inventory.projection import Projector  # noqa: E402
from ha_mcp_engineering.clients.rest import bounded_provider_reason  # noqa: E402
from ha_mcp_engineering.clients.websocket import CONDITION_REFUSAL_MESSAGE  # noqa: E402
from ha_mcp_engineering.configuration import Settings, parse_upstream_dashboard_endpoint  # noqa: E402
from ha_mcp_engineering.configuration_definitions.credentials import (  # noqa: E402
    RULE_KNOWN_SECRET, credential_rules,
)
from ha_mcp_engineering.dependency.script_calls import extract_script_calls  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.governance.validation import (  # noqa: E402
    SENSITIVE_KEYS, sanitize_context, validate_automation,
)
from ha_mcp_engineering.logging_config import JsonFormatter, log_event, redact_data  # noqa: E402
from ha_mcp_engineering.models.responses import dump_json_with_truncation  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.sanitization import (  # noqa: E402
    SegmentMemo, rescan_stored_plan, sanitize_untrusted_data,
)
from ha_mcp_engineering.search import yaml_redaction  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
TABLE = ROOT / "tests" / "data" / "known_secret_primitives.json"

ACCESS = "synthetic-hamcp726-access-secret"
TOKEN = "synthetic-hamcp726-core-zq4"
HOST = "synthetic-mcp-726.invalid"
NETLOC = HOST + ":9583"
PATH_SEGMENT = "private_synthetic726path"
PASS_VALUE = "synthetic726passvalue"
TOKEN_VALUE = "synthetic726tokenvalue"
ENDPOINT = f"http://{NETLOC}/{PATH_SEGMENT}/mcp?password={PASS_VALUE}&token={TOKEN_VALUE}"
KEY_WORDS = ("password", "token", "api_key", "access_token")
KEYWORD_ENDPOINT = (f"https://{HOST}/mcp?password={PASS_VALUE}&token={TOKEN_VALUE}"
                    "&api_key=synthetic726apikeyvalue&access_token=synthetic726accessvalue")
# R-726-K: a value the endpoint does not hold, behind the ``password=`` rule.
RULE_VALUE = "synthetic726RuleValue"
RULE_REASON = f"bad password={RULE_VALUE} here"
MARKER = "[REDACTED:token]"


def settings(endpoint: str = ENDPOINT) -> Settings:
    return Settings(
        ha_url="http://supervisor/core", ha_token=TOKEN, access_secret=ACCESS, port=8100,
        audit_path="unused-synthetic-audit.jsonl", rate_limit_per_minute=120, rate_limit_burst=20,
        destructive_services=frozenset(), upstream_dashboard_mcp_url=endpoint,
    )


def configure(endpoint: str = ENDPOINT) -> None:
    """What both startup paths run, in their order."""
    SP.configure(endpoint)
    application.configure_secret_set(settings(endpoint))


class Configured(unittest.TestCase):
    endpoint = ENDPOINT

    def setUp(self):
        self.addCleanup(SS.reset)
        self.addCleanup(SP.reset)
        configure(self.endpoint)


async def serialized_reply(message: str, *, condition: bool, endpoint: str = ENDPOINT) -> tuple[dict, str]:
    """The template or condition refusal reply, through the registered tool (as in HAMCP-728)."""
    if condition:
        refusal = HomeAssistantApiError(details={
            "method": "WEBSOCKET", "endpoint_category": "test_condition",
            "provider_response_received": True, "provider_error_code": "invalid_format"})
        setattr(refusal, CONDITION_REFUSAL_MESSAGE, message)
        test, read = AsyncMock(side_effect=refusal), AsyncMock()
        arguments = {"condition": {"condition": "template", "value_template": "{{ synthetic_value > 1 }}"}}
    else:
        test, read = AsyncMock(), AsyncMock(return_value={"outcome": "template_error", "error": message})
        arguments = {"template": "{{ synthetic }}", "report_errors": True}
    client = type("Ws", (), {"read_template_render": read, "read_condition_test": test})()
    telemetry, token = begin_request("synthetic-hamcp726")
    telemetry.caller_id = "synthetic_authenticated_caller"
    telemetry.core_dispatch_authorizer = lambda: True
    try:
        with patch.object(compatibility, "rest", new=AsyncMock(return_value="ok")), \
                patch.object(compatibility, "WEBSOCKET_CLIENT", new=client), \
                patch.object(compatibility, "ACCESS_SECRET", ACCESS), \
                patch.object(compatibility, "HA_TOKEN", TOKEN), \
                patch.object(compatibility, "SETTINGS", dataclasses.replace(
                    compatibility.SETTINGS, upstream_dashboard_mcp_url=endpoint)):
            text = await compatibility.render_template(**arguments)
    finally:
        end_request(token)
    return json.loads(text), text


def full_endpoint_list(endpoint: str = ENDPOINT) -> tuple[str, ...]:
    return parse_upstream_dashboard_endpoint(endpoint).secret_values


class SecretSetPrimitiveTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(SS.reset)

    def test_only_values_of_the_floor_length_join_and_each_once(self):
        SS.configure(("short7x", "synthetic-eight", "synthetic-eight", "", None, 12345678))
        self.assertEqual(SS.values(), ("synthetic-eight",))
        self.assertEqual(SS.MIN_LENGTH, 8)
        SS.configure(("1234567",))
        self.assertEqual(SS.values(), ())
        self.assertFalse(SS.configured())

    def test_union_keeps_the_callers_tuple_and_adds_only_what_it_lacks(self):
        SS.configure((ACCESS, TOKEN))
        self.assertEqual(SS.union(("own-secret", "own-secret", TOKEN)), ("own-secret", "own-secret", TOKEN, ACCESS))
        self.assertEqual(SS.union(()), (ACCESS, TOKEN))
        SS.reset()
        self.assertEqual(SS.union(("own-secret",)), ("own-secret",))

    def test_private_drops_only_the_public_entries(self):
        SS.configure((ACCESS,), public=(HOST, ACCESS, ""))
        self.assertEqual(SS.public(), (HOST,))
        self.assertEqual(SS.private((ACCESS, HOST, TOKEN)), (ACCESS, TOKEN))

    def test_each_configure_is_a_new_generation(self):
        first = SS.generation()
        SS.configure((ACCESS,))
        SS.configure((ACCESS,))
        self.assertEqual(SS.generation(), first + 2)

    def test_the_marker_never_holds_a_value(self):
        SS.configure(("REDACTED",))
        self.assertEqual(SS.redact("a REDACTED b"), "a *** b")
        SS.configure((ACCESS,))
        self.assertEqual(SS.redact(f"a {ACCESS} b"), f"a {MARKER} b")

    def test_the_longest_value_wins(self):
        SS.configure(("synthetic-726", "synthetic-726-longer"))
        self.assertEqual(SS.redact("x synthetic-726-longer y"), f"x {MARKER} y")


class KeyWordTests(Configured):
    """A-726-K: no entry of the set or of the full endpoint list is a query key name or a key word."""

    endpoint = KEYWORD_ENDPOINT

    def test_the_full_endpoint_list_holds_query_values_never_key_names(self):
        values = full_endpoint_list(KEYWORD_ENDPOINT)
        for key in KEY_WORDS:
            with self.subTest(key=key):
                self.assertNotIn(key, values)
        for value in (PASS_VALUE, TOKEN_VALUE, "synthetic726apikeyvalue", "synthetic726accessvalue"):
            self.assertIn(value, values)
        # Unchanged (D68b): the host, the netloc, the path and the whole query.
        self.assertIn(HOST, values)
        self.assertIn("/mcp", values)
        self.assertIn(KEYWORD_ENDPOINT.split("?", 1)[1], values)

    def test_the_set_holds_the_secrets_and_the_credential_values_only(self):
        self.assertEqual(set(SS.values()), {ACCESS, TOKEN, PASS_VALUE, TOKEN_VALUE,
                                            "synthetic726apikeyvalue", "synthetic726accessvalue"})
        for word in KEY_WORDS:
            self.assertNotIn(word, SS.values())
        self.assertIn(HOST, SS.public())

    def test_a_credential_that_is_a_key_word_never_joins_the_set(self):
        for endpoint in (f"https://synthetic726user:password@{HOST}/mcp",
                         f"https://synthetic726user:PASSWORD@{HOST}/mcp?q={PASS_VALUE}",
                         f"https://synthetic726user:Authorization@{HOST}/mcp"):
            with self.subTest(endpoint=endpoint.split("@")[0]):
                configure(endpoint)
                folded = {value.casefold() for value in SS.values()}
                self.assertNotIn("password", folded)
                self.assertNotIn("authorization", folded)
                self.assertIn("synthetic726user", SS.values())

    def test_a_query_key_equal_to_a_credential_part_drops_that_part(self):
        endpoint = f"https://synthetic726user:synthetic726keyname@{HOST}/mcp?synthetic726keyname={PASS_VALUE}"
        configure(endpoint)
        for values in (SS.values(), full_endpoint_list(endpoint)):
            self.assertNotIn("synthetic726keyname", values)
            self.assertIn(PASS_VALUE, values)

    def test_a_mixed_case_query_key_drops_a_credential_part_it_matches(self):
        # The key name and the credential part differ only in case, either way round.
        for user_part, key in (("Synthetic726KeyName", "Synthetic726KeyName"),
                               ("synthetic726keyname", "Synthetic726KeyName"),
                               ("SYNTHETIC726KEYNAME", "synthetic726KeyName")):
            endpoint = f"https://synthetic726user:{user_part}@{HOST}/mcp?{key}={PASS_VALUE}"
            with self.subTest(user_part=user_part, key=key):
                configure(endpoint)
                for name, values in (("set", SS.values()), ("full E", full_endpoint_list(endpoint))):
                    folded = {value.casefold() for value in values}
                    self.assertNotIn("synthetic726keyname", folded, name)
                    self.assertIn(PASS_VALUE, values, name)
                    self.assertIn("synthetic726user", values, name)

    def test_a_blank_valued_query_key_drops_its_name_elsewhere_in_the_url(self):
        # A key with an empty value, or with no ``=`` at all, is still a key name.
        for query in ("synthetic726blankkey=", f"synthetic726blankkey=&q={PASS_VALUE}",
                      f"q={PASS_VALUE}&synthetic726blankkey"):
            endpoint = f"https://synthetic726user:synthetic726blankkey@{HOST}/mcp?{query}"
            with self.subTest(query=query):
                configure(endpoint)
                for name, values in (("set", SS.values()), ("full E", full_endpoint_list(endpoint))):
                    self.assertNotIn("synthetic726blankkey", values, name)
                    self.assertIn("synthetic726user", values, name)
        # Control: the same name with no such key stays in both lists.
        endpoint = f"https://synthetic726user:synthetic726blankkey@{HOST}/mcp?q={PASS_VALUE}"
        configure(endpoint)
        for name, values in (("set", SS.values()), ("full E", full_endpoint_list(endpoint))):
            self.assertIn("synthetic726blankkey", values, name)

    def test_a_key_word_from_any_field_is_in_neither_list(self):
        # The 726 ruling: one rule for both lists, whatever field it came from.
        for endpoint in (f"https://password:{PASS_VALUE}@{HOST}/mcp",
                         f"https://PASSWORD:{PASS_VALUE}@{HOST}/mcp",
                         f"https://synthetic726user:Authorization@{HOST}/mcp",
                         f"https://access_token:{PASS_VALUE}@{HOST}/mcp?access_token={TOKEN_VALUE}"):
            with self.subTest(endpoint=endpoint.split("@")[0]):
                configure(endpoint)
                for name, values in (("set", SS.values()), ("full E", full_endpoint_list(endpoint))):
                    folded = {value.casefold() for value in values}
                    for word in ("password", "authorization", "access_token"):
                        self.assertNotIn(word, folded, name)

    def test_an_ordinary_userinfo_value_stays_in_both_lists(self):
        endpoint = f"https://synthetic726user:{PASS_VALUE}@{HOST}/mcp"
        configure(endpoint)
        for values in (SS.values(), full_endpoint_list(endpoint)):
            self.assertIn("synthetic726user", values)
            self.assertIn(PASS_VALUE, values)


class KeyWordSetTests(unittest.TestCase):
    """#756 moves the key words into ``secret_set``; every word still refuses everywhere."""

    WORDS = ("access_secret", "api_key", "authorization", "cookie", "password", "token", "webhook_id")

    def setUp(self):
        self.addCleanup(SS.reset)
        self.addCleanup(SP.reset)

    def test_the_key_words_are_the_seven_governance_words(self):
        self.assertEqual(SS.KEY_WORDS, frozenset(self.WORDS))
        self.assertEqual(SENSITIVE_KEYS, set(self.WORDS))

    def test_governance_refuses_each_word_as_a_plan_key_in_any_case(self):
        refusal = "secret-bearing or webhook fields cannot be persisted in a change plan"
        for word in self.WORDS:
            for key in (word, word.upper(), word.title()):
                with self.subTest(key=key):
                    proposed = {"alias": "synthetic", "actions": [{"data": {key: "synthetic726value"}}]}
                    _ok, errors, _warnings = validate_automation("synthetic_726", proposed)
                    self.assertIn(refusal, errors)
        _ok, errors, _warnings = validate_automation(
            "synthetic_726", {"alias": "synthetic", "actions": [{"data": {"synthetic726key": "v"}}]})
        self.assertNotIn(refusal, errors)

    def test_governance_context_drops_each_word_key_in_any_case(self):
        for word in self.WORDS:
            for key in (word, word.upper(), word.title()):
                with self.subTest(key=key):
                    safe = sanitize_context({key: "synthetic726value", "synthetic726key": "kept"})
                    self.assertEqual(safe, {"synthetic726key": "kept"})

    def test_each_word_as_a_credential_part_is_in_neither_list(self):
        for word in self.WORDS:
            for form in (word, word.upper()):
                endpoint = f"https://{form}:synthetic726partner@{HOST}/mcp"
                with self.subTest(form=form):
                    configure(endpoint)
                    for name, values in (("set", SS.values()), ("full E", full_endpoint_list(endpoint))):
                        self.assertNotIn(word, {value.casefold() for value in values}, name)
                        self.assertIn("synthetic726partner", values, name)


class KeyWordRegressionTests(Configured):
    """R-726-K: query key ``password``; "bad password=<value> here" never publishes the value."""

    endpoint = f"https://{HOST}/mcp?password={PASS_VALUE}"

    def known(self) -> tuple[str, ...]:
        # What the full-endpoint sites pass, with the access secret and token.
        return (ACCESS, TOKEN, *full_endpoint_list(self.endpoint))

    def test_the_rest_provider_reason(self):
        for known in ((), (ACCESS, TOKEN), self.known()):
            with self.subTest(known=len(known)):
                reply = bounded_provider_reason(json.dumps({"message": RULE_REASON}), known)
                self.assertEqual(reply, {"message": "bad password=[REDACTED:password] here"})

    def test_the_template_and_condition_refusal_paths(self):
        async def run():
            for condition in (False, True):
                with self.subTest(condition=condition):
                    reply, text = await serialized_reply(RULE_REASON, condition=condition, endpoint=self.endpoint)
                    self.assertNotIn(RULE_VALUE, text)
                    self.assertEqual(reply["details"]["provider_reason"]["message"],
                                     "bad password=[REDACTED:password] here")
        import asyncio
        asyncio.run(run())

    def test_every_primitive(self):
        for known in ((), self.known()):
            with self.subTest(primitive="P1 sanitizer", known=len(known)):
                self.assertNotIn(RULE_VALUE, json.dumps(sanitize_untrusted_data(RULE_REASON, known_secrets=known).value))
            with self.subTest(primitive="P2 stored plan", known=len(known)):
                self.assertNotIn(RULE_VALUE, json.dumps(rescan_stored_plan(RULE_REASON, known_secrets=known).value))
            with self.subTest(primitive="P4 memo", known=len(known)):
                memo = SegmentMemo(known)
                for _ in range(2):
                    value = sanitize_untrusted_data([RULE_REASON], known_secrets=known, segment_memo=memo).value
                    self.assertNotIn(RULE_VALUE, json.dumps(value))
            with self.subTest(primitive="P5 credential rules", known=len(known)):
                self.assertNotEqual(credential_rules(RULE_REASON, known), ())
            with self.subTest(primitive="P6 backup projection", known=len(known)):
                self.assertNotIn(RULE_VALUE, str(Projector(known_secrets=known, key_known=True).text(RULE_REASON, 500, "/n")))
            with self.subTest(primitive="P7 yaml screen", known=len(known)):
                self.assertFalse(yaml_redaction.screen(RULE_REASON, known, position="value").kept)
                self.assertIsNotNone(yaml_redaction.scanner_category(RULE_REASON, known))
            with self.subTest(primitive="P8 governance context", known=len(known)):
                # It drops a value holding a known secret and has no rules: the
                # key word must not make it drop this one.
                self.assertEqual(sanitize_context({"note": RULE_REASON}, known), {"note": RULE_REASON})
            with self.subTest(primitive="P9 REST reason", known=len(known)):
                self.assertNotIn(RULE_VALUE, json.dumps(bounded_provider_reason(json.dumps({"message": RULE_REASON}), known)))
            with self.subTest(primitive="P11 audit baseline store", known=len(known)):
                with self.assertRaises(capture_contracts.CaptureError):
                    storage_screen.screen_report({"baseline": {"records": [], "note": RULE_REASON},
                                                  "diagnostics": []}, known)


class ConfiguredValueRegressionTests(Configured):
    """R-726-K as written: query key ``password``; "bad password=<that value> here"."""

    endpoint = f"https://{HOST}/mcp?password={PASS_VALUE}"
    REASON = f"bad password={PASS_VALUE} here"

    def known(self) -> tuple[str, ...]:
        return (ACCESS, TOKEN, *full_endpoint_list(self.endpoint))

    def test_the_rest_provider_reason(self):
        for known in ((), (ACCESS, TOKEN), self.known()):
            with self.subTest(known=len(known)):
                reply = json.dumps(bounded_provider_reason(json.dumps({"message": self.REASON}), known))
                self.assertNotIn(PASS_VALUE, reply)
                self.assertIn(MARKER, reply)

    def test_the_template_and_condition_refusal_paths(self):
        async def run():
            for condition in (False, True):
                with self.subTest(condition=condition):
                    reply, text = await serialized_reply(self.REASON, condition=condition, endpoint=self.endpoint)
                    self.assertNotIn(PASS_VALUE, text)
                    self.assertIn(MARKER, reply["details"]["provider_reason"]["message"])
        import asyncio
        asyncio.run(run())

    def test_every_primitive(self):
        reason = self.REASON
        for known in ((), self.known()):
            with self.subTest(primitive="P1 sanitizer", known=len(known)):
                self.assertNotIn(PASS_VALUE, json.dumps(sanitize_untrusted_data(reason, known_secrets=known).value))
            with self.subTest(primitive="P2 stored plan", known=len(known)):
                self.assertNotIn(PASS_VALUE, json.dumps(rescan_stored_plan(reason, known_secrets=known).value))
            with self.subTest(primitive="P4 memo", known=len(known)):
                memo = SegmentMemo(known)
                for _ in range(2):
                    value = sanitize_untrusted_data([reason], known_secrets=known, segment_memo=memo).value
                    self.assertNotIn(PASS_VALUE, json.dumps(value))
            with self.subTest(primitive="P5 credential rules", known=len(known)):
                self.assertIn(RULE_KNOWN_SECRET, credential_rules(reason, known))
            with self.subTest(primitive="P6 backup projection", known=len(known)):
                self.assertNotIn(PASS_VALUE, str(Projector(known_secrets=known, key_known=True).text(reason, 500, "/n")))
            with self.subTest(primitive="P7 yaml screen", known=len(known)):
                self.assertFalse(yaml_redaction.screen(reason, known, position="value").kept)
                self.assertIsNotNone(yaml_redaction.scanner_category(reason, known))
            with self.subTest(primitive="P8 governance context", known=len(known)):
                # The configured value is dropped; the unrelated value of the
                # control beside it is kept (it has no rules).
                self.assertEqual(sanitize_context({"note": reason, "other": RULE_REASON}, known),
                                 {"other": RULE_REASON})
            with self.subTest(primitive="P9 REST reason", known=len(known)):
                self.assertNotIn(PASS_VALUE, json.dumps(bounded_provider_reason(json.dumps({"message": reason}), known)))
            with self.subTest(primitive="P11 audit baseline store", known=len(known)):
                with self.assertRaises(capture_contracts.CaptureError):
                    storage_screen.screen_report({"baseline": {"records": [], "note": reason},
                                                  "diagnostics": []}, known)


class UserinfoKeyWordRegressionTests(ConfiguredValueRegressionTests):
    """The 726 ruling: userinfo user name ``password``; "bad password=<the password> here"."""

    endpoint = f"https://password:{PASS_VALUE}@{HOST}/mcp"


class PrimitiveGuardTests(Configured):
    """G1: each primitive sees the set with no secret from its caller."""

    # The Core token, the access secret and each endpoint credential part.
    VALUES = (TOKEN, ACCESS, PASS_VALUE, TOKEN_VALUE, PATH_SEGMENT)

    def detections(self, value: str = TOKEN) -> dict[str, bool]:
        text = f"seen {value} here"
        memo = SegmentMemo(())
        return {
            "P1": value not in json.dumps(sanitize_untrusted_data(text).value),
            "P2": value not in json.dumps(rescan_stored_plan(text).value),
            "P4": value not in json.dumps(sanitize_untrusted_data([text], segment_memo=memo).value),
            "P5": RULE_KNOWN_SECRET in credential_rules(text),
            "P6": value not in str(Projector(key_known=True).text(text, 500, "/n")),
            "P7": not yaml_redaction.screen(text, (), position="value").kept,
            "P7 scanner": yaml_redaction.scanner_category(text, ()) is not None,
            "P8": value not in json.dumps(sanitize_context({"note": text})),
            "P9": value not in json.dumps(bounded_provider_reason(json.dumps({"message": text}))),
            "P11": self.p11(text),
        }

    @staticmethod
    def p11(text: str) -> bool:
        try:
            storage_screen.screen_report({"baseline": {"records": [], "note": text},
                                          "diagnostics": []})
        except capture_contracts.CaptureError as error:
            return error.reason == "redacted_identity"
        except Exception:
            return False
        return False

    def test_every_primitive_detects_each_value_of_the_set_alone(self):
        for value in self.VALUES:
            for row, detected in self.detections(value).items():
                with self.subTest(value=value[:12], row=row):
                    self.assertTrue(detected)

    def test_without_the_set_no_primitive_does(self):
        # The control: each value is caught by the set, not by a rule or by
        # the secret-path screen (which also holds the endpoint parts).
        SS.reset()
        SP.reset()
        # These synthetic names hit the yaml screen's connection_string rule
        # on their own; its scanner row still shows the set's part.
        named = (ACCESS, TOKEN_VALUE, PATH_SEGMENT)
        for value in self.VALUES:
            for row, detected in self.detections(value).items():
                with self.subTest(value=value[:12], row=row):
                    if row == "P7" and value in named:
                        continue
                    self.assertFalse(detected)

    def test_each_endpoint_credential_part_is_caught_alone(self):
        for value in (PASS_VALUE, TOKEN_VALUE, PATH_SEGMENT, ACCESS):
            with self.subTest(value=value[:12]):
                self.assertIn(RULE_KNOWN_SECRET, credential_rules(f"seen {value} here"))
                self.assertTrue(SS.contains(value))


def _function(tree: ast.Module, dotted: str) -> ast.AST | None:
    nodes: list[ast.AST] = [tree]
    for part in dotted.split("."):
        found = None
        for node in nodes:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and child.name == part:
                    found = child
        if found is None:
            return None
        nodes = [found]
    return nodes[0]


def compare_sites() -> list[dict]:
    """Every ``secret in ...`` and ``re.escape(secret)`` in the package, by function."""
    counts: dict[tuple[str, str, str], int] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[str] = []

        class Visitor(ast.NodeVisitor):
            def scope(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()

            visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = scope

            def add(self, kind):
                key = (path.relative_to(PACKAGE).as_posix(), ".".join(stack), kind)
                counts[key] = counts.get(key, 0) + 1

            def visit_Compare(self, node):
                base = node.left
                while isinstance(base, ast.Call) and isinstance(base.func, ast.Attribute):
                    base = base.func.value
                if (isinstance(base, ast.Name) and base.id == "secret"
                        and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)):
                    self.add("in")
                self.generic_visit(node)

            def visit_Call(self, node):
                func = node.func
                if (isinstance(func, ast.Attribute) and func.attr == "escape" and node.args
                        and isinstance(node.args[0], ast.Name) and node.args[0].id == "secret"):
                    self.add("escape")
                self.generic_visit(node)

        Visitor().visit(tree)
    return [{"file": file, "function": function, "kind": kind, "count": count}
            for (file, function, kind), count in sorted(counts.items())]


class PrimitiveTableTests(unittest.TestCase):
    """G1 static: the committed P-table is every place a known secret is matched."""

    def setUp(self):
        self.table = json.loads(TABLE.read_text(encoding="utf-8"))

    def test_every_compare_site_is_in_the_table_and_no_other(self):
        listed = [{key: row[key] for key in ("file", "function", "kind", "count")} for row in self.table["compare_sites"]]
        self.assertEqual(compare_sites(), listed)

    def test_every_compare_site_names_how_it_sees_the_set(self):
        entries = {(row["file"], row["function"]) for row in self.table["entry_points"]}
        for row in self.table["compare_sites"]:
            with self.subTest(site=row["function"]):
                self.assertIn(row["covered_by"], {"entry_point", "caller", "secret_set"})
                self.assertTrue(row["note"])
                if row["covered_by"] == "entry_point":
                    self.assertIn((row["file"], row["entry_point"]), entries)

    def test_every_entry_point_reads_the_set(self):
        for row in self.table["entry_points"]:
            with self.subTest(entry=row["function"]):
                tree = ast.parse((PACKAGE / row["file"]).read_text(encoding="utf-8"))
                node = _function(tree, row["function"])
                self.assertIsNotNone(node)
                calls = [ast.unparse(item.func) for item in ast.walk(node) if isinstance(item, ast.Call)]
                self.assertIn("secret_set.union", calls)


class StartupTests(unittest.TestCase):
    """G2: both startup paths configure the set, right after the secret-path redaction."""

    def test_both_startup_paths_configure_the_set_after_the_secret_paths(self):
        tree = ast.parse((PACKAGE / "application.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name in ("create_application", "main"):
            with self.subTest(path=name):
                body = [ast.unparse(statement) for statement in functions[name].body]
                at = body.index("secret_paths.configure(settings.upstream_dashboard_mcp_url)")
                self.assertEqual(body[at + 1], "configure_secret_set(settings)")
        main = [ast.unparse(statement) for statement in functions["main"].body]
        self.assertLess(main.index("configure_secret_set(settings)"), main.index("configure_logging(settings.log_level)"))

    def test_the_configured_set_holds_the_access_secret_and_the_token(self):
        self.addCleanup(SS.reset)
        self.addCleanup(SP.reset)
        configure()
        self.assertEqual(SS.values()[:2], (ACCESS, TOKEN))
        self.assertEqual(set(SS.values()), {ACCESS, TOKEN, PASS_VALUE, TOKEN_VALUE, PATH_SEGMENT})
        self.assertEqual(SS.public(), (NETLOC, HOST))

    def test_no_endpoint_and_an_unparsable_endpoint_still_configure_the_secrets(self):
        self.addCleanup(SS.reset)
        self.addCleanup(SP.reset)
        for endpoint in ("", "   ", "http://[synthetic-bad"):
            with self.subTest(endpoint=endpoint):
                SP.reset()
                application.configure_secret_set(settings(endpoint))
                self.assertEqual(SS.values(), (ACCESS, TOKEN))
                self.assertEqual(SS.public(), ())

    def test_every_test_module_that_builds_the_application_resets_the_set(self):
        # The set is process-wide like the secret-path redaction (HAMCP-288):
        # a module that builds the application must reset it.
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

        # A helper is found per module: two modules may define the same name.
        helpers: set[str] = set()
        found: set[tuple[str, str]] = set()
        building: set[str] = set()
        grew = True
        while grew:
            grew = False
            for module, tree in trees.items():
                for node in tree.body:
                    if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                            and node.name != "tearDownModule"
                            and (module, node.name) not in found
                            and builds(node, targets | helpers)):
                        found.add((module, node.name))
                        helpers.add(node.name)
                        building.add(module)
                        grew = True
        direct = {module for module, tree in trees.items() for node in tree.body
                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and node.name != "tearDownModule" and builds(node, targets)}
        self.assertLessEqual(direct, building)
        building.discard(Path(__file__).stem)
        self.assertGreaterEqual(len(building), 14)
        for module in sorted(building):
            with self.subTest(module=module):
                source = ast.unparse(trees[module])
                if module == "test_hamcp288_secret_path_containment":
                    # Its main() tests run in one class; that class resets it.
                    self.assertIn("self.addCleanup(secret_set.reset)", source)
                    continue
                teardown = [node for node in trees[module].body
                            if isinstance(node, ast.FunctionDef) and node.name == "tearDownModule"]
                self.assertEqual(len(teardown), 1)
                self.assertIn("secret_set.reset()", ast.unparse(teardown[0]))


class GapClassTests(Configured):
    """G3: the Core token is removed where the caller passed the access secret alone."""

    def test_an_audit_entry(self):
        scratch = ROOT / ".artifacts" / "tmp"
        with tempfile.TemporaryDirectory(dir=str(scratch) if scratch.is_dir() else None) as root:
            path = str(Path(root) / "audit.jsonl")
            AuditLogger(path, ACCESS).write({"event": "tool_call", "error": f"upstream {TOKEN}",
                                             "arguments": {f"k {TOKEN}": "x"}})
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn("tool_call", text)
        self.assertNotIn(TOKEN, text)

    def test_a_log_event(self):
        sink = io.StringIO()
        handler = logging.StreamHandler(sink)
        handler.setFormatter(JsonFormatter())
        logger = logging.getLogger("ha_mcp_engineering.hamcp726_test")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, handler)
        log_event(logger, logging.ERROR, "synthetic_event", f"failed {TOKEN}",
                  context={"detail": f"x {TOKEN}"}, secret=ACCESS)
        self.assertIn("synthetic_event", sink.getvalue())
        self.assertNotIn(TOKEN, sink.getvalue())

    def test_a_dependency_analysis_entity(self):
        value = redact_data({"friendly_name": f"lamp {TOKEN}", "state": TOKEN}, secret=ACCESS)
        self.assertNotIn(TOKEN, json.dumps(value))

    def test_a_script_call_refusal(self):
        calls, gaps = extract_script_calls({}, source_type="script", source_id=f"script.{TOKEN}",
                                           source_entity_id=None, identities={}, secret=ACCESS)
        self.assertEqual((calls, dict(gaps)), ([], {"script_call_source_identity_redacted": 1}))
        calls, gaps = extract_script_calls({}, source_type="script", source_id="script.ordinary_lamp",
                                           source_entity_id=None, identities={}, secret=ACCESS)
        self.assertNotIn("script_call_source_identity_redacted", gaps)


class MemoTests(Configured):
    """G4 / Mx7: memo results hold for one secret-set configuration only."""

    def test_a_new_configuration_clears_the_memo(self):
        memo = SegmentMemo(())
        text = ["ordinary synthetic words"]
        sanitize_untrusted_data(text, segment_memo=memo)
        sanitize_untrusted_data(text, segment_memo=memo)
        hits = memo.hits
        self.assertGreater(hits, 0)
        # The same values again: a new generation, so nothing is reused.
        SS.configure(SS.values(), public=SS.public())
        sanitize_untrusted_data(text, segment_memo=memo)
        self.assertEqual(memo.hits, hits)

    def test_a_memo_built_before_the_set_changed_is_refused(self):
        memo = SegmentMemo(())
        SS.configure((*SS.values(), "synthetic-hamcp726-added"))
        with self.assertRaises(TypeError):
            sanitize_untrusted_data("text", segment_memo=memo)

    def test_the_memo_key_is_the_sanitizers_set(self):
        memo = SegmentMemo(("own-synthetic-secret",))
        self.assertEqual(memo.known_secrets, SS.union(("own-synthetic-secret",)))
        value = sanitize_untrusted_data(f"a {TOKEN} b", known_secrets=("own-synthetic-secret",), segment_memo=memo).value
        self.assertNotIn(TOKEN, value)


class PublicEntryTests(Configured):
    """G5 / G6: the host and a query key are words, not secrets."""

    def test_the_host_and_the_word_token_are_not_redacted(self):
        text = f"open {HOST} on {NETLOC}; the token count and the password field"
        self.assertEqual(sanitize_untrusted_data(text).value, text)
        self.assertNotIn(RULE_KNOWN_SECRET, credential_rules(text))
        self.assertTrue(yaml_redaction.screen(f"open {HOST} on {NETLOC}", (), position="value").kept)
        data = {"host": HOST, "word": "token", "text": text}
        self.assertEqual(dump_json_with_truncation(data)[0], json.dumps(data, indent=2))

    def test_a_wrapped_host_on_the_refusal_paths_is_not_redacted(self):
        message = f"bad {HOST[:9]} {HOST[9:]} here"

        async def run():
            for condition in (False, True):
                with self.subTest(condition=condition):
                    reply, _text = await serialized_reply(message, condition=condition)
                    self.assertEqual(reply["details"]["provider_reason"]["message"], message)
        import asyncio
        asyncio.run(run())

    def test_a_wrapped_credential_on_the_refusal_paths_is_still_redacted(self):
        message = f"bad {PASS_VALUE[:9]}\n{PASS_VALUE[9:]} here"

        async def run():
            for condition in (False, True):
                with self.subTest(condition=condition):
                    reply, text = await serialized_reply(message, condition=condition)
                    self.assertEqual(reply["details"]["provider_reason"]["message"], f"bad {MARKER} here")
                    self.assertNotIn(PASS_VALUE[9:], text)
        import asyncio
        asyncio.run(run())


class ResponseBackstopTests(Configured):
    """E2-3: a response never carries a value of the set, whatever produced it."""

    def test_a_value_in_text_and_in_a_key_is_replaced(self):
        data = {"note": f"see {TOKEN} and {ACCESS}", f"key {TOKEN}": [f"{PASS_VALUE}"], "n": 3}
        output, truncated = dump_json_with_truncation(data)
        self.assertFalse(truncated)
        for value in (TOKEN, ACCESS, PASS_VALUE):
            self.assertNotIn(value, output)
        self.assertEqual(json.loads(output)["n"], 3)
        self.assertIn(MARKER, output)

    def test_a_value_json_would_escape_is_found_escaped(self):
        value = 'synthetic"726\\quoted'
        SS.configure((value,))
        output, _ = dump_json_with_truncation({"note": f"x {value} y"})
        self.assertNotIn(value, output)
        self.assertNotIn(json.dumps(value)[1:-1], output)
        self.assertEqual(json.loads(output), {"note": f"x {MARKER} y"})

    def test_a_value_left_in_a_number_withholds_the_response(self):
        SS.configure(("1234567890123",))
        output, _ = dump_json_with_truncation({"n": 1234567890123, "note": "ordinary"})
        self.assertEqual(json.loads(output), MARKER)

    def test_a_withheld_response_uses_the_chosen_marker(self):
        # A value inside the usual marker: the tree pass and the whole-response
        # fallback both use the other one, so neither publishes the value.
        SS.configure(("REDACTED", "1234567890123"))
        output, _ = dump_json_with_truncation({"n": 1234567890123, "note": "ordinary"})
        self.assertEqual(json.loads(output), "***")
        self.assertNotIn("REDACTED", output)
        output, _ = dump_json_with_truncation({"note": "a REDACTED b"})
        self.assertEqual(json.loads(output), {"note": "a *** b"})
        self.assertEqual(json.loads(dump_json_with_truncation({"note": "ordinary"})[0]), {"note": "ordinary"})

    def test_keys_that_redact_alike_withhold_their_mapping(self):
        for keys in ((f"a {TOKEN}", f"a {ACCESS}"), (f"a {TOKEN}", f"a {MARKER}")):
            with self.subTest(keys=len(keys[1])):
                nested = {"outer": {keys[0]: 1, keys[1]: 2, "plain": "x"}, "keep": "ordinary"}
                self.assertEqual(json.loads(dump_json_with_truncation(nested)[0]),
                                 {"outer": MARKER, "keep": "ordinary"})
                top = {keys[0]: 1, keys[1]: 2}
                self.assertEqual(json.loads(dump_json_with_truncation(top)[0]), MARKER)
        # Distinct after the rewrite: both entries stay.
        distinct = {f"a {TOKEN}": 1, f"b {ACCESS}": 2}
        self.assertEqual(json.loads(dump_json_with_truncation(distinct)[0]), {f"a {MARKER}": 1, f"b {MARKER}": 2})

    def test_each_colliding_mapping_is_the_marker_and_nothing_else_is(self):
        # The 726 r2 ruling: no data is dropped silently; each collision is the visible marker.
        two = {"first": {f"a {TOKEN}": 1, f"a {ACCESS}": 2},
               "list": [{f"b {TOKEN}": 3, f"b {ACCESS}": 4}, {"plain": "x"}],
               "keep": {"ordinary": "synthetic", "n": 5}}
        self.assertEqual(json.loads(dump_json_with_truncation(two)[0]),
                         {"first": MARKER, "list": [MARKER, {"plain": "x"}],
                          "keep": {"ordinary": "synthetic", "n": 5}})
        top = {f"c {ACCESS}": {"inner": "x"}, f"c {TOKEN}": [1, 2], "keep": "ordinary"}
        self.assertEqual(json.loads(dump_json_with_truncation(top)[0]), MARKER)
        distinct = {"first": {"a": 1, "b": 2}, "list": [{"c": 3}], "keep": "ordinary"}
        self.assertEqual(json.loads(dump_json_with_truncation(distinct)[0]), distinct)

    def test_a_response_without_a_value_is_unchanged(self):
        data = {"note": "ordinary synthetic text", "host": HOST, "items": [1, 2.5, None, True], "k": {"v": "token"}}
        configured = dump_json_with_truncation(data)
        SS.reset()
        self.assertEqual(configured, dump_json_with_truncation(data))
        self.assertEqual(configured[0], json.dumps(data, indent=2))


def tearDownModule():
    SS.reset()
    SP.reset()


if __name__ == "__main__":
    unittest.main()
