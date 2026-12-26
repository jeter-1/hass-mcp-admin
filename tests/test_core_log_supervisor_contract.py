"""Exact Supervisor security/HTTP-handler slices, with synthetic host boundaries.

This is offline integration of source fragments, not a booted Supervisor or HAOS.
The journal decoder, installed-app inventory, and process objects are stubs.
"""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import logging
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.parse import unquote
import unittest

from aiohttp import ClientPayloadError, web
from aiohttp.client_exceptions import ClientConnectionResetError
from aiohttp.test_utils import make_mocked_request
import yaml

from tests import test_core_log_history as reader_tests


FIXTURE = Path(__file__).parent / "fixtures/supervisor_core_logs_2026_09_1"


def exact_contract():
    ns = dict(
        re=re, dataclass=dataclass, web=web, partial=partial,
        middleware=lambda fn: fn, _LOGGER=logging.getLogger("synthetic-supervisor"),
        RE_SLUG=r"[a-z0-9_]+", REQUEST_FROM="synthetic_request_from",
        HTTPForbidden=web.HTTPForbidden, HTTPUnauthorized=web.HTTPUnauthorized,
        HEADER_TOKEN="X-Supervisor-Token", HEADER_TOKEN_OLD="X-Hassio-Key",
        AUTHORIZATION="Authorization", ACCEPT="Accept", RANGE="Range",
        CONTENT_TYPE_TEXT="text/plain", CONTENT_TYPE_X_LOG="text/x-log",
        PARAM_SYSLOG_IDENTIFIER="SYSLOG_IDENTIFIER", PARAM_BOOT_ID="_BOOT_ID",
        PARAM_FOLLOW="follow", BOOTID="bootid", IDENTIFIER="identifier",
        DEFAULT_LINES=100, SYSTEMD_JOURNAL_GATEWAYD_LINES_MAX=10000,
        LogFormatter=SimpleNamespace(PLAIN="plain", VERBOSE="verbose"),
        LogFormat=SimpleNamespace(JOURNAL="journal"), APIError=RuntimeError,
        ClientConnectionResetError=ClientConnectionResetError,
        ClientPayloadError=ClientPayloadError,
    )
    for role in ("DEFAULT", "HOMEASSISTANT", "BACKUP", "MANAGER", "ADMIN"):
        ns["ROLE_" + role] = role.lower()
    provenance = json.loads((FIXTURE / "provenance.json").read_text())
    for fragment in provenance["fragments"]:
        data = (FIXTURE / fragment["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != fragment["sha256"]:
            raise AssertionError("Supervisor contract fragment changed")
        exec(compile("from __future__ import annotations\n" + data.decode(),
                     fragment["path"], "exec"), ns)
    ns["_get_app_security_patterns"] = lambda request: ns["_V1_PATTERNS"]
    return ns


class SupervisorCoreLogContractTests(unittest.IsolatedAsyncioTestCase):
    result = reader_tests.CoreLogHistoryTests.result

    async def asyncSetUp(self):
        await reader_tests.CoreLogHistoryTests.asyncSetUp(self)
        self.ns = exact_contract()
        self.app_identity = SimpleNamespace(
            slug="synthetic_engineering", access_hassio_api=True,
            hassio_role="homeassistant",
        )
        self.security = SimpleNamespace(
            sys_homeassistant=SimpleNamespace(supervisor_token="synthetic-core-only"),
            sys_plugins=SimpleNamespace(
                cli=SimpleNamespace(supervisor_token="synthetic-cli-only"),
                observer=SimpleNamespace(supervisor_token="synthetic-observer-only"),
            ),
            sys_apps=SimpleNamespace(from_token=lambda value: self.app_identity
                if value == "synthetic-supervisor-token" else None),
        )
        self.journal_calls = []
        self.lines = [("synthetic-cursor", "2026-08-01 retained Core error"),
                      (None, "  retained traceback line")]
        self.stream_fault = False

        @asynccontextmanager
        async def journal(**kwargs):
            self.journal_calls.append(kwargs)
            yield object()

        async def decode(response, formatter, no_colors):
            for cursor, line in self.lines:
                yield cursor, line
            if self.stream_fault:
                raise ClientPayloadError("synthetic journal ended unexpectedly")

        self.ns["journal_logs_reader"] = decode
        host = SimpleNamespace(sys_host=SimpleNamespace(logs=SimpleNamespace(
            journald_logs=journal)))
        self.log_handler = partial(self.ns["advanced_logs_handler"], host,
                                   identifier="homeassistant")

        async def secured(request):
            return await self.ns["token_validation"](
                self.security, request, self.log_handler)
        self.handler = secured

    async def asyncTearDown(self):
        await reader_tests.CoreLogHistoryTests.asyncTearDown(self)

    async def test_authorized_reader_crosses_actual_security_and_http_handler(self):
        result = await self.result(limit=20, offset=100)
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["log"],
            "2026-08-01 retained Core error\n  retained traceback line\n")
        self.assertEqual(self.journal_calls, [{
            "params": {"SYSLOG_IDENTIFIER": "homeassistant"},
            "range_header": "entries=:-119:20", "accept": "journal",
        }])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["metadata"]["provider"], "supervisor_core_logs")

    async def test_permission_and_role_denials_do_not_reach_journal(self):
        for enabled, role in ((False, "homeassistant"), (True, "default")):
            with self.subTest(enabled=enabled, role=role):
                self.app_identity.access_hassio_api = enabled
                self.app_identity.hassio_role = role
                result = await self.result()
                self.assertEqual(result["error_code"], "authorization_failure")
                self.assertEqual(self.journal_calls, [])

    async def test_late_supervisor_stream_failure_cannot_be_claimed_complete(self):
        self.stream_fault = True
        result = await self.result()
        self.assertTrue(result["success"])
        self.assertTrue(result["data"]["download_complete"])
        self.assertEqual(result["data"]["window_completeness"], "unknown")
        self.assertEqual(result["data"]["completeness"], "partial")
        self.assertIsNone(result["data"]["has_more"])

    async def test_empty_supervisor_stream_does_not_establish_history_exhaustion(self):
        self.lines = []
        result = await self.result()
        self.assertTrue(result["success"])
        self.assertEqual(result["data"]["log"], "")
        self.assertIsNone(result["data"]["has_more"])

    async def test_source_route_registration_selects_only_homeassistant_journal(self):
        app = web.Application()
        owner = SimpleNamespace(_api_host=SimpleNamespace(advanced_logs=self.log_handler))
        self.ns["_register_advanced_logs"](owner, "/core", "homeassistant", app)
        matches = [r for r in app.router.routes()
                   if r.method == "GET" and r.resource.canonical == "/core/logs"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].handler.keywords,
                         {"identifier": "homeassistant", "default_verbose": False})

    async def secured_outcome(self, method, path):
        """Return True when the exact Supervisor middleware admits the path."""

        observed = []

        async def harmless(request):
            observed.append(request.path)
            return web.Response()

        request = make_mocked_request(method, path,
            headers={"Authorization": "Bearer synthetic-supervisor-token"})
        try:
            await self.ns["token_validation"](self.security, request, harmless)
        except web.HTTPForbidden:
            self.assertEqual(observed, [])
            return False
        self.assertEqual(observed, [path])
        return True

    async def test_permission_expansion_is_visible_and_not_misrepresented_as_read_only(self):
        # HAMCP-860 (A1, D173b): 2.21 ships hassio_role manager. The exact
        # Supervisor role patterns, not a summary, decide what the token reaches.
        root = Path(__file__).resolve().parents[1]
        manifest = yaml.safe_load((root / "hass_mcp_engineering_beta/config.yaml").read_text())
        self.assertIs(manifest["hassio_api"], True)
        self.assertEqual(manifest["hassio_role"], "manager")
        self.app_identity.hassio_role = manifest["hassio_role"]
        for path in ("/core/restart", "/core/stop", "/core/update"):
            self.assertTrue(await self.secured_outcome("POST", path), path)
        # The manager role reaches far more than the add-on actions Engineering
        # uses; that wider reach is disclosed, never described as read-only.
        for path in ("/host/reboot", "/addons/other/restart", "/backups/new/full",
                     "/os/update", "/store/addons/other/update"):
            self.assertTrue(await self.secured_outcome("POST", path), path)
        # Still refused under manager: the blacklist, Core-only routes, and the
        # manager exclusions.
        for path in ("/core/api/hassio/core/logs", "/addons/other/sys_options",
                     "/addons/other/security", "/os/datadisk/wipe",
                     "/os/ssh/authorized_keys"):
            self.assertFalse(await self.secured_outcome("POST", path), path)

    async def test_the_previous_role_could_not_reach_the_addon_actions(self):
        # HAMCP-860 (A1, D173b): the role change is what admits per-add-on reads
        # (stats) and the add-on actions; homeassistant reaches Core only.
        self.app_identity.hassio_role = "homeassistant"
        for path in ("/addons/other/restart", "/addons/other/options",
                     "/store/addons/other/update", "/host/reboot", "/backups/new/full"):
            self.assertFalse(await self.secured_outcome("POST", path), path)
        self.assertTrue(await self.secured_outcome("POST", "/core/restart"))

    async def test_every_engineering_addon_route_is_admitted_by_the_manager_role(self):
        # HAMCP-809 (A2, e4): each entry of the closed Supervisor add-on route
        # table crosses the exact middleware under manager, and the table names
        # no host, OS, backup or security route. In A1 only the list and stats
        # reads are served; the other routes have no public caller.
        from ha_mcp_engineering.providers import supervisor_addons as sa

        self.app_identity.hassio_role = "manager"
        self.assertEqual(len(sa.ROUTES), 12)
        for key, spec in sa.ROUTES.items():
            path = spec.template.format("local_synthetic_target") if spec.slug_bound else spec.template
            with self.subTest(route=key):
                self.assertRegex(path, r"^/(?:addons|store/addons|supervisor/info)(?:/|$)")
                self.assertNotIn("security", path)
                self.assertTrue(await self.secured_outcome(spec.method, path), path)
        self.app_identity.hassio_role = "homeassistant"
        for key in ("start", "stop", "restart", "update", "options", "options_validate"):
            spec = sa.ROUTES[key]
            with self.subTest(previous_role=key):
                self.assertFalse(await self.secured_outcome(
                    spec.method, spec.template.format("local_synthetic_target")))


if __name__ == "__main__":
    unittest.main()


SECURITY_2026_12_0 = Path(__file__).parent / "fixtures/supervisor_security_2026_12_0"


class SyntheticApp:
    """Stands in for Supervisor's App class: the exact code checks isinstance."""

    def __init__(self, **values):
        self.__dict__.update(values)


def exact_security_2026_12_0():
    """Load the exact Supervisor 2026.12.0 security fragments (A2-R1-10)."""

    ns = dict(
        re=re, dataclass=dataclass, unquote=unquote, middleware=lambda fn: fn,
        _LOGGER=logging.getLogger("synthetic-supervisor"),
        REQUEST_FROM="synthetic_request_from",
        HTTPForbidden=web.HTTPForbidden, HTTPUnauthorized=web.HTTPUnauthorized,
        HEADER_TOKEN="X-Supervisor-Token", HEADER_TOKEN_OLD="X-Hassio-Key",
        AUTHORIZATION="Authorization", App=SyntheticApp,
        is_unix_socket_request=lambda request: False,
    )
    for role in ("DEFAULT", "HOMEASSISTANT", "BACKUP", "MANAGER", "ADMIN"):
        ns["ROLE_" + role] = role.lower()
    provenance = json.loads((SECURITY_2026_12_0 / "provenance.json").read_text())
    for fragment in provenance["fragments"]:
        data = (SECURITY_2026_12_0 / fragment["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != fragment["sha256"]:
            raise AssertionError("Supervisor contract fragment changed")
        exec(compile("from __future__ import annotations\n" + data.decode(),
                     fragment["path"], "exec"), ns)
    ns["_get_app_security_patterns"] = lambda request: ns["_V1_PATTERNS"]
    return provenance, ns


class SupervisorRoleContract2026120Tests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-809 (A2-R1-10): the role tests on the exact 2026.12.0 middleware.

    2026.12.0 moved the role decision from token_validation into
    check_principal_access and _principal_for_token; the role patterns are
    unchanged. The same role tests run here on that exact code.
    """

    secured_outcome = SupervisorCoreLogContractTests.secured_outcome
    test_permission_expansion_is_visible_and_not_misrepresented_as_read_only = (
        SupervisorCoreLogContractTests
        .test_permission_expansion_is_visible_and_not_misrepresented_as_read_only)
    test_the_previous_role_could_not_reach_the_addon_actions = (
        SupervisorCoreLogContractTests
        .test_the_previous_role_could_not_reach_the_addon_actions)
    test_every_engineering_addon_route_is_admitted_by_the_manager_role = (
        SupervisorCoreLogContractTests
        .test_every_engineering_addon_route_is_admitted_by_the_manager_role)

    async def asyncSetUp(self):
        self.provenance, self.ns = exact_security_2026_12_0()
        self.app_identity = SyntheticApp(
            slug="synthetic_engineering", access_hassio_api=True,
            hassio_role="homeassistant",
        )
        ns = self.ns

        class SyntheticSecurity:
            check_principal_access = ns["check_principal_access"]
            _principal_for_token = ns["_principal_for_token"]

            def _report_tcp_api_request(self, request):
                pass

            def _report_app_tcp_api_request(self, app):
                pass

        self.security = SyntheticSecurity()
        self.security.sys_homeassistant = SimpleNamespace(
            supervisor_token="synthetic-core-only")
        self.security.sys_host = SimpleNamespace()
        self.security.sys_plugins = SimpleNamespace(
            cli=SimpleNamespace(supervisor_token="synthetic-cli-only"),
            observer=SimpleNamespace(supervisor_token="synthetic-observer-only"),
        )
        self.security.sys_apps = SimpleNamespace(from_token=lambda value: (
            self.app_identity if value == "synthetic-supervisor-token" else None))

    def test_the_fragments_are_the_2026_12_0_release(self):
        self.assertEqual(self.provenance["release"], "2026.12.0")
        self.assertEqual(self.provenance["commit"],
                         "8ee64eb99ba042c58a0321e11d3af9f88bce7599")
        names = {item["name"] for item in self.provenance["fragments"]}
        self.assertLessEqual(
            {"token_validation", "check_principal_access", "_principal_for_token",
             "_V1_PATTERNS", "_AppSecurityPatterns"}, names)

    def test_the_slug_grammar_is_the_pinned_upstream_constant(self):
        # A2-R1-10: RE_SLUG comes from the exact apps/const.py line, not the loader.
        self.assertEqual(self.provenance["fragments"][0]["path"], "supervisor/apps/const.py")
        self.assertEqual(self.ns["RE_SLUG"], r"[-_.A-Za-z0-9]+")

    async def test_mixed_case_dotted_and_hyphenated_slugs_follow_the_roles(self):
        # A2-R1-10: the upstream slug grammar admits these slugs; the manager
        # role reaches every slug-bound add-on route but not that add-on's
        # security route, and homeassistant reaches none of them.
        from ha_mcp_engineering.providers import supervisor_addons as sa

        slugs = ("local_Sensor.v2", "Synthetic-Mixed.Case_1", "a-b")
        self.app_identity.hassio_role = "manager"
        for slug in slugs:
            for key, spec in sa.ROUTES.items():
                if not spec.slug_bound:
                    continue
                with self.subTest(slug=slug, route=key):
                    self.assertTrue(await self.secured_outcome(
                        spec.method, spec.template.format(slug)))
            with self.subTest(slug=slug, route="security"):
                self.assertFalse(await self.secured_outcome(
                    "POST", "/addons/{}/security".format(slug)))
        self.assertFalse(await self.secured_outcome("POST", "/os/datadisk/wipe"))
        self.app_identity.hassio_role = "homeassistant"
        for slug in slugs:
            for key in ("restart", "update", "options"):
                spec = sa.ROUTES[key]
                with self.subTest(previous_role=key, slug=slug):
                    self.assertFalse(await self.secured_outcome(
                        spec.method, spec.template.format(slug)))

    async def test_an_unknown_token_or_disabled_api_is_refused(self):
        self.app_identity.hassio_role = "manager"
        request = make_mocked_request("POST", "/addons/other/restart",
            headers={"Authorization": "Bearer synthetic-unknown-token"})
        with self.assertRaises(web.HTTPForbidden):
            await self.ns["token_validation"](self.security, request, None)
        self.app_identity.access_hassio_api = False
        self.assertFalse(await self.secured_outcome("POST", "/addons/other/restart"))
