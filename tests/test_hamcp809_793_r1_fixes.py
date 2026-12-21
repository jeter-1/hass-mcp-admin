"""HAMCP-809: the #793 integration r1 fixes to the native ``ha_get_app``.

H2 (beta.23 parity): Supervisor's add-on ``name``, ``description`` and
``repository`` are untrusted text. Every Supervisor-sourced field of the
response passes ``sanitize_untrusted_data`` with Engineering's known secrets,
with and without ``include_options``: a redaction makes the read partial,
names the redaction in ``metadata.redaction`` and adds the gateway's
redaction warning; a field the sanitizer cannot screen fails the read closed.

H1 (D122b) is out of 2.19 (D124b): the native read is not served, so the
gateway keeps the beta.23 delegated audit and does not import
``tools.addons.audit_parameters``. The wiring returns with the native tool in
2.20 (HAMCP-860).

Every add-on, slug, token and value is synthetic.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering import secret_set  # noqa: E402
from ha_mcp_engineering.configuration import Settings  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers import upstream_read_gateway  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.sanitization import SanitizationResult  # noqa: E402
from ha_mcp_engineering.tools import addons  # noqa: E402

from tests.test_hamcp809_addon_options_gateway import SECRET, SLUG, options_record  # noqa: E402
from tests.test_hamcp809_get_app_native import Supervisor, addon  # noqa: E402
from tests.test_hamcp809_get_app_options import InventorySupervisor  # noqa: E402


def setUpModule():
    # D124b: the native route's policy is out of 2.19; publish it again for
    # these pins of the dormant code (HAMCP-860).
    from tests.support.dormant_native_get_app import enable_dormant_native_get_app_for_module

    enable_dormant_native_get_app_for_module()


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
        # D124b: the native ha_get_app is not served in 2.19, so the gateway
        # does not wire its audit shape (HAMCP-860 re-adds it).
        self.assertNotIn("tools.addons", imported)
        self.assertEqual(owners - imported, {"tools.addons"})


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


if __name__ == "__main__":
    unittest.main()
