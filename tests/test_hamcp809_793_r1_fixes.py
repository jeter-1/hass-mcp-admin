"""HAMCP-809: the #793 integration r1 fixes to the native ``ha_get_app``.

H2 (beta.23 parity): Supervisor's add-on ``name``, ``description`` and
``repository`` are untrusted text. Every Supervisor-sourced field of the
response passes ``sanitize_untrusted_data`` with Engineering's known secrets,
with and without ``include_options``: a redaction makes the read partial,
names the redaction in ``metadata.redaction`` and adds the gateway's
redaction warning; a field the sanitizer cannot screen fails the read closed.

H1 (D122b): the gateway audits ``ha_get_app`` through
``tools.addons.audit_parameters``: a refused call records known field names
and ``unknown_fields_present`` only, never an unknown caller key; the
``addon_options_read`` counts and paths reach ``analysis_summary`` and no
option value does; ``addon_not_found`` keeps its ``domain_outcome`` class.

Every add-on, slug, token and value is synthetic.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import secret_paths, secret_set  # noqa: E402
from ha_mcp_engineering.application import create_application  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.governance import GOVERNANCE  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.runtime import CORE_READMISSION  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.sanitization import SanitizationResult  # noqa: E402
from ha_mcp_engineering.tools import addons  # noqa: E402

from tests.same_thread_asgi_client import SameThreadAsgiTestClient  # noqa: E402
from tests.support.process_isolation import restore_after_class  # noqa: E402
from tests.test_beta_observability import preserve_create_application_state  # noqa: E402
from tests.test_ha_core_capability_auto_readmission import (  # noqa: E402
    _evidence as core_capability_evidence,
    _snapshot as core_snapshot,
)
from tests.test_hamcp809_addon_options_gateway import SECRET, SLUG, options_record  # noqa: E402
from tests.test_hamcp809_get_app_native import Supervisor, addon  # noqa: E402
from tests.test_hamcp809_get_app_options import InventorySupervisor  # noqa: E402

# Built at run time so no token-shaped literal sits in the repository.
PAT = "ghp_" + "A" * 36
JWT = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJzeW50aGV0aWMifQ." + "c3ludGhldGljLXNpZw"
TOKEN_VALUE = "Z9" * 12
KNOWN = "synthetic-known-secret-hamcp809-793"
UNKNOWN_KEY = "synthetic_unknown_key_zzneedle"
# An option name from the Supervisor schema the shared sanitizer recognizes.
OPTION_NAME = JWT

CREDENTIAL_TEXT = {
    "name": f"Synthetic player token={TOKEN_VALUE}",
    "description": f"Synthetic media player. Bearer {JWT} keeps working",
    "repository": f"https://synthuser:{PAT}@example.invalid/synthetic/addons",
}
LEAKS = (PAT, JWT, TOKEN_VALUE, "synthuser")
BENIGN = ("Synthetic player", "Synthetic media player.", "keeps working",
          "example.invalid/synthetic/addons")


def run_call(arguments, supervisor):
    telemetry, token = begin_request()
    try:
        factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
        with mock.patch.object(addons, "_client_factory", factory):
            reply = asyncio.run(addons.ha_get_app(arguments))
    finally:
        end_request(token)
    return reply, json.loads(reply), telemetry


def listing_supervisor(**fields) -> Supervisor:
    return Supervisor([addon("local_synthetic_player", **fields), addon("local_synthetic_other")])


def credential_option_record() -> dict:
    record = options_record()
    record["schema"] = [*record["schema"], {"name": OPTION_NAME, "type": "boolean"}]
    record["options"] = {**record["options"], OPTION_NAME: False}
    return record


def options_supervisor(**fields) -> InventorySupervisor:
    record = options_record()
    record.update(fields)
    return InventorySupervisor({SLUG: record})


class KnownSecret:
    """Installs ``values`` in the process secret set and restores it."""

    def __init__(self, *values: str) -> None:
        self.values = values

    def __enter__(self):
        self.previous = (secret_set.values(), secret_set.public())
        secret_set.configure((*self.previous[0], *self.values), public=self.previous[1])
        return self

    def __exit__(self, *exc):
        secret_set.configure(self.previous[0], public=self.previous[1])


class SupervisorTextSanitizedTests(unittest.TestCase):
    """H2: name, description and repository, include_options False and True."""

    def assertRedacted(self, reply, data, telemetry):
        self.assertTrue(data["success"], data)
        for leak in LEAKS:
            with self.subTest(leak=leak):
                self.assertNotIn(leak, reply)
        for benign in BENIGN:
            with self.subTest(benign=benign):
                self.assertIn(benign, reply)
        self.assertEqual(data["data"]["completeness"], "partial")
        self.assertEqual(data["metadata"]["completeness"], "partial")
        self.assertEqual(telemetry.completeness, "partial")
        redaction = data["metadata"]["redaction"]
        self.assertGreaterEqual(redaction["redacted_field_count"], 3)
        self.assertIn(addons.REDACTION_WARNING, data["warnings"])

    def test_credentials_in_listed_text_are_redacted_without_options(self):
        for arguments in ({}, {"slug": "local_synthetic_player"},
                          {"slug": "local_synthetic_player", "include_options": False}):
            with self.subTest(arguments=arguments):
                self.assertRedacted(*run_call(arguments, listing_supervisor(**CREDENTIAL_TEXT)))

    def test_credentials_in_listed_text_are_redacted_with_options(self):
        supervisor = options_supervisor(**CREDENTIAL_TEXT)
        reply, data, telemetry = run_call({"slug": SLUG, "include_options": True}, supervisor)
        self.assertRedacted(reply, data, telemetry)
        self.assertNotIn(SECRET, reply)
        shown = {tuple(entry["path"]) for entry in data["data"]["apps"][0]["options"]["options_shown"]}
        self.assertIn(("log_level",), shown, "the classified options are still shown")

    def test_a_known_secret_in_each_text_field_is_redacted(self):
        for include_options in (False, True):
            for field in ("name", "description", "repository"):
                fields = {field: f"Synthetic {field} {KNOWN} tail"}
                with self.subTest(include_options=include_options, field=field), KnownSecret(KNOWN):
                    if include_options:
                        reply, data, _ = run_call({"slug": SLUG, "include_options": True},
                                                  options_supervisor(**fields))
                    else:
                        reply, data, _ = run_call({}, listing_supervisor(**fields))
                    self.assertTrue(data["success"], data)
                    self.assertNotIn(KNOWN, reply)
                    self.assertIn(f"Synthetic {field}", reply)
                    self.assertEqual(data["data"]["completeness"], "partial")
                    self.assertIn("redaction", data["metadata"])

    def test_a_credential_in_an_option_path_from_the_schema_is_redacted(self):
        supervisor = InventorySupervisor({SLUG: credential_option_record()})
        reply, data, telemetry = run_call({"slug": SLUG, "include_options": True}, supervisor)
        self.assertTrue(data["success"], data)
        self.assertNotIn(OPTION_NAME, reply)
        self.assertNotIn(SECRET, reply)
        self.assertEqual(data["data"]["completeness"], "partial")
        self.assertIn("redaction", data["metadata"])
        audit = json.dumps(telemetry.audit_context)
        self.assertNotIn(OPTION_NAME, audit)
        self.assertIn('["log_level"]', audit)

    def test_a_supervisor_token_option_path_never_reaches_the_audit_context(self):
        # The sanitizer adds the process secret set itself; the Supervisor
        # token is the known secret only the tool supplies. A neutral name:
        # one that reads as sensitive is withheld before screening.
        known = "synthetic_zq_value_hamcp809"
        record = options_record()
        record["schema"] = [*record["schema"], {"name": known, "type": "boolean"}]
        record["options"] = {**record["options"], known: False}
        with mock.patch.dict(addons.os.environ, {"SUPERVISOR_TOKEN": known}):
            reply, data, telemetry = run_call({"slug": SLUG, "include_options": True},
                                              InventorySupervisor({SLUG: record}))
        self.assertTrue(data["success"], data)
        self.assertNotIn(known, reply)
        audit = json.dumps(telemetry.audit_context)
        self.assertNotIn(known, audit)
        self.assertIn('["log_level"]', audit)

    def test_benign_text_is_unchanged_and_complete(self):
        reply, data, telemetry = run_call({}, listing_supervisor())
        self.assertTrue(data["success"], data)
        self.assertEqual(data["data"]["completeness"], "complete")
        self.assertNotIn("redaction", data["metadata"])
        self.assertNotIn(addons.REDACTION_WARNING, data["warnings"])
        names = {app["slug"]: app["name"] for app in data["data"]["apps"]}
        self.assertEqual(names["local_synthetic_other"], "Synthetic local_synthetic_other")
        self.assertEqual(telemetry.completeness, "complete")

    def test_an_unscreenable_field_fails_the_read_closed(self):
        def failed_closed(value, **kwargs):
            # The flag alone fails the read, even with a well-formed value.
            return SanitizationResult(value=value, redacted_field_count=0, redaction_categories=(),
                                      truncated_field_count=0, failed_closed=True,
                                      marker_collision_count=0)

        def not_a_mapping(value, **kwargs):
            return SanitizationResult(value=None, redacted_field_count=0, redaction_categories=(),
                                      truncated_field_count=0, failed_closed=False,
                                      marker_collision_count=0)

        cases = [(sanitizer, arguments, supervisor)
                 for sanitizer in (failed_closed, not_a_mapping)
                 for arguments, supervisor in (({}, listing_supervisor(**CREDENTIAL_TEXT)),
                                               ({"slug": SLUG, "include_options": True},
                                                options_supervisor(**CREDENTIAL_TEXT)))]
        for failed, arguments, supervisor in cases:
            with self.subTest(sanitizer=failed.__name__, arguments=arguments):
                with mock.patch.object(addons, "sanitize_untrusted_data", failed):
                    reply, data, telemetry = run_call(arguments, supervisor)
                self.assertFalse(data["success"])
                self.assertEqual(data["error_code"], addons.INVALID_RESPONSE)
                self.assertEqual(telemetry.error_code, addons.INVALID_RESPONSE)
                self.assertNotIn("data", data)
                for leak in LEAKS:
                    self.assertNotIn(leak, reply)

    def test_unscreenable_option_paths_fail_before_any_audit_record(self):
        real = addons.sanitize_untrusted_data

        def paths_fail(value, **kwargs):
            if type(value) is list:
                return SanitizationResult(value=None, redacted_field_count=0,
                                          redaction_categories=(), truncated_field_count=0,
                                          failed_closed=True, marker_collision_count=0)
            return real(value, **kwargs)

        with mock.patch.object(addons, "sanitize_untrusted_data", paths_fail):
            reply, data, telemetry = run_call({"slug": SLUG, "include_options": True},
                                              InventorySupervisor({SLUG: credential_option_record()}))
        self.assertEqual(data["error_code"], addons.INVALID_RESPONSE)
        self.assertNotIn("addon_options_read", telemetry.audit_context)
        self.assertNotIn(OPTION_NAME, reply)

    def test_an_unscreenable_shorter_page_fails_the_read_closed(self):
        real, calls = addons.sanitize_untrusted_data, []

        def second_page_fails(value, **kwargs):
            if type(value) is dict:
                calls.append(len(value["apps"]))
                if len(calls) == 2:
                    return SanitizationResult(value=value, redacted_field_count=0,
                                              redaction_categories=(), truncated_field_count=0,
                                              failed_closed=True, marker_collision_count=0)
            return real(value, **kwargs)

        items = [addon(f"synthetic_{i:03d}", description="d" * 200, name="n" * 200,
                       repository="r" * 200) for i in range(100)]
        with mock.patch.object(addons, "sanitize_untrusted_data", second_page_fails):
            reply, data, telemetry = run_call({"limit": 100}, Supervisor(items))
        self.assertEqual(calls[0], 100, "the whole page did not fit")
        self.assertEqual(len(calls), 2, "the search stops at the unscreenable page")
        self.assertEqual(data["error_code"], addons.INVALID_RESPONSE)
        self.assertNotIn("data", data)

    def test_a_page_where_no_add_on_fits_is_refused_as_oversize(self):
        for count in (1, 2):
            items = [addon(f"synthetic_{i:03d}", description="d" * 200, name="n" * 200,
                           repository="r" * 200) for i in range(count)]
            with self.subTest(count=count), \
                    mock.patch.object(addons, "_response_limit", lambda: addons._ENVELOPE_RESERVE + 300):
                reply, data, _ = run_call({"limit": 100}, Supervisor(items))
                self.assertEqual(data["error_code"], addons.BOUNDED_OUTPUT_EXCEEDED)
                self.assertNotIn("data", data)

    def test_the_supervisor_token_is_a_known_secret(self):
        token = "synthetic-supervisor-token-hamcp809-793"
        with mock.patch.dict(addons.os.environ, {"SUPERVISOR_TOKEN": token}):
            reply, data, _ = run_call({}, listing_supervisor(description=f"Synthetic {token} tail"))
        self.assertTrue(data["success"], data)
        self.assertNotIn(token, reply)
        self.assertIn("redaction", data["metadata"])

    def test_the_warning_is_the_gateway_redaction_warning(self):
        self.assertEqual(addons.REDACTION_WARNING, upstream_read_gateway.REDACTION_WARNING)


class NativeAuditSweepTests(unittest.TestCase):
    """Class sweep: every native tool with its own audit shape is wired in."""

    def test_every_native_audit_parameters_is_used_by_the_gateway(self):
        package = Path(addons.__file__).resolve().parent.parent
        routing = (package / "routing.py").read_text(encoding="utf-8")
        imported = {
            node.module for node in ast.walk(ast.parse(routing))
            if isinstance(node, ast.ImportFrom) and node.module
            and any(alias.name == "audit_parameters" for alias in node.names)
        }
        owners = {
            f"tools.{path.stem}" for path in (package / "tools").glob("*.py")
            if any(isinstance(node, ast.FunctionDef) and node.name == "audit_parameters"
                   for node in ast.parse(path.read_text(encoding="utf-8")).body)
        }
        self.assertIn("tools.addons", owners)
        self.assertEqual(owners - imported, set())


def app_settings(audit_path: str) -> Settings:
    return Settings(
        ha_url="http://supervisor/core",
        ha_token=KNOWN,
        access_secret="synthetic-hamcp809-793-access-secret",
        port=8100,
        audit_path=audit_path,
        rate_limit_per_minute=600,
        rate_limit_burst=200,
        destructive_services=frozenset(),
        governance_path=str(Path(audit_path).parent / "governance"),
    )


class GatewayAuditTests(unittest.TestCase):
    """H1 end to end: tools/call through the authenticated MCP gateway."""

    ACCESS = "synthetic-hamcp809-793-access-secret"

    @classmethod
    def setUpClass(cls):
        restore_after_class(cls)
        preserve_create_application_state(cls)

        class SyntheticCoreSource:
            async def capture_core_snapshot(self):
                return core_snapshot("2026.8.1", evidence=core_capability_evidence())

        cls.tempdir = tempfile.TemporaryDirectory()
        gateway = create_application(
            app_settings(str(Path(cls.tempdir.name) / "audit.jsonl")),
            core_snapshot_source=SyntheticCoreSource(),
        )
        asyncio.run(CORE_READMISSION.reconcile_once("startup"))
        asyncio.run(GOVERNANCE.require().f3_runtime.recover_once("synthetic-application-startup"))
        cls.client_context = SameThreadAsgiTestClient(gateway, lifespan_app=gateway.app,
                                                      follow_redirects=False)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.tempdir.cleanup()

    def call(self, arguments, supervisor, request_id):
        factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
        with mock.patch.object(addons, "_client_factory", factory):
            response = self.client.post(
                f"/{self.ACCESS}/mcp",
                json={"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                      "params": {"name": "ha_get_app", "arguments": arguments}},
                headers={"accept": "application/json, text/event-stream",
                         "content-type": "application/json", "x-request-id": request_id},
            )
        self.assertEqual(response.status_code, 200)
        line = next(item for item in response.text.replace("\r", "").splitlines()
                    if item.startswith("data: "))
        envelope = json.loads(line.removeprefix("data: "))
        return json.loads(envelope["result"]["content"][0]["text"])

    def audit_text(self) -> str:
        return (Path(self.tempdir.name) / "audit.jsonl").read_text(encoding="utf-8")

    def audit_record(self, request_id):
        records = [json.loads(line) for line in self.audit_text().splitlines()]
        return next(record for record in reversed(records)
                    if record.get("request_id") == request_id)

    def test_a_refused_call_never_writes_an_unknown_caller_key(self):
        request_id = "hamcp809-793-refused-unknown"
        payload = self.call({"slug": "local_synthetic_player", UNKNOWN_KEY: KNOWN},
                            listing_supervisor(), request_id)
        self.assertEqual(payload["error_code"], "invalid_request")
        record = self.audit_record(request_id)
        self.assertNotIn(UNKNOWN_KEY, self.audit_text())
        self.assertNotIn(KNOWN, self.audit_text())
        self.assertEqual(record["parameters"], addons.audit_parameters(
            {"slug": "local_synthetic_player", UNKNOWN_KEY: KNOWN}))
        self.assertIs(record["parameters"]["unknown_fields_present"], True)
        self.assertEqual(record["parameters"]["argument_fields"], ["slug"])
        self.assertEqual(record["resource_ids"], {})

    def test_an_invalid_value_is_never_written(self):
        request_id = "hamcp809-793-refused-value"
        self.call({"slug": "zz needle/../x"}, listing_supervisor(), request_id)
        record = self.audit_record(request_id)
        self.assertNotIn("zz needle", json.dumps(record))
        self.assertIs(record["parameters"]["unknown_fields_present"], False)

    def test_a_valid_call_writes_the_tool_audit_shape(self):
        request_id = "hamcp809-793-valid"
        arguments = {"slug": "local_synthetic_player", "include_stats": False, "limit": 5}
        payload = self.call(arguments, listing_supervisor(), request_id)
        self.assertTrue(payload["success"], payload)
        record = self.audit_record(request_id)
        self.assertEqual(record["parameters"], addons.audit_parameters(arguments))
        self.assertEqual((record["parameters"]["provider"], record["parameters"]["fallback"]),
                         ("engineering", "none"))
        self.assertEqual(record["resource_ids"], {})

    def test_an_options_read_writes_counts_and_paths_never_values(self):
        request_id = "hamcp809-793-options"
        payload = self.call({"slug": SLUG, "include_options": True},
                            InventorySupervisor({SLUG: credential_option_record()}), request_id)
        self.assertTrue(payload["success"], payload)
        record = self.audit_record(request_id)
        summary = record["analysis_summary"]["addon_options_read"]
        self.assertIn(["log_level"], summary["shown_paths"])
        self.assertEqual(set(summary), {"shown_paths", "shown_omitted", "withheld_named",
                                        "withheld_overflow", "withheld_unnamed"})
        self.assertGreaterEqual(summary["withheld_named"], 1)
        text = json.dumps(record)
        for value in (SECRET, OPTION_NAME, '"info"'):
            with self.subTest(value=value):
                self.assertNotIn(value, text)
                self.assertNotIn(value, json.dumps(payload["data"]["apps"][0]["options"]["options_shown"])
                                 if value == OPTION_NAME else "")
        self.assertNotIn(SECRET, self.audit_text())
        self.assertNotIn(OPTION_NAME, self.audit_text())

    def test_redacted_supervisor_text_never_reaches_the_reply_or_audit(self):
        request_id = "hamcp809-793-redacted"
        fields = {**CREDENTIAL_TEXT, "description": f"Synthetic {KNOWN} description"}
        payload = self.call({"slug": "local_synthetic_player"}, listing_supervisor(**fields),
                            request_id)
        self.assertTrue(payload["success"], payload)
        text = json.dumps(payload)
        record = json.dumps(self.audit_record(request_id))
        for leak in (*LEAKS, KNOWN):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, text)
                self.assertNotIn(leak, record)
        self.assertIn("redaction", payload["metadata"])

    def test_a_missing_addon_keeps_its_domain_outcome_class(self):
        request_id = "hamcp809-793-not-found"
        payload = self.call({"slug": "local_synthetic_absent"}, listing_supervisor(), request_id)
        self.assertEqual(payload["error_code"], addons.ADDON_NOT_FOUND)
        record = self.audit_record(request_id)
        self.assertEqual(record["analysis_summary"].get("outcome_class"), "domain_outcome")
        self.assertEqual(record["parameters"]["slug"], "local_synthetic_absent")


def tearDownModule():
    # HAMCP-288 and HAMCP-726: create_application installs the process-wide
    # secret-path redaction and known-secret set; reset both.
    secret_paths.reset()
    secret_set.reset()


if __name__ == "__main__":
    unittest.main()
