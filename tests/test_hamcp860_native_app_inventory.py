"""HAMCP-860/858/460 (release 2.21.0, A1): the native ``ha_get_app`` is served.

The add-on list and stats come from Supervisor through the registered tool and
the gateway, with no ha-mcp call and no Core lease. Each row of the A2 design's
A2.4 (the A1 part), A2.5 and A2.9 has a test here:

- the registered tool, its catalog rows, its route and its manager role;
- options are not part of the tool: ``include_options`` is refused before any
  request, also with the role that could read them;
- an unknown identifier argument leaves nothing in the persisted audit row;
- a redacted name leaves one plain marker in the reply, and a second screen by
  the same request keeps it;
- a Supervisor 403 is ``permission_failure``, never an empty list;
- the Supervisor routes equal a literal list, and no other module uses the
  Supervisor address or token;
- a missing add-on names the provider that was asked, and says a request was
  made only when one was.

Every add-on, slug, token and value is synthetic.
"""

from __future__ import annotations

import ast
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

import httpx  # noqa: E402
import yaml  # noqa: E402

from ha_mcp_engineering import capabilities, secret_set  # noqa: E402
from ha_mcp_engineering.audit import AuditLogger  # noqa: E402
from ha_mcp_engineering.errors import GovernanceError  # noqa: E402
from ha_mcp_engineering.governance.operational_lifecycle import (  # noqa: E402
    LifecycleGatewayError,
)
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.native_operational import (  # noqa: E402
    NativeOperationalError,
)
from ha_mcp_engineering.providers.operational_lifecycle import (  # noqa: E402
    OperationalLifecycleProviderError,
)
from ha_mcp_engineering.request_context import (  # noqa: E402
    begin_request,
    current_telemetry,
    end_request,
)
from ha_mcp_engineering.routing import AuthenticatedMcpGateway  # noqa: E402
from ha_mcp_engineering.sanitization import (  # noqa: E402
    marker_collision_health,
    sanitize_untrusted_data,
)
from ha_mcp_engineering.tool_framework import run_structured  # noqa: E402
from ha_mcp_engineering.tools import addons  # noqa: E402
from ha_mcp_engineering.tools.registry import (  # noqa: E402
    ENGINEERING_STATIC_TOOL_NAMES,
    get_registered_server,
)

from tests.test_hamcp476_automation_run_counts import (  # noqa: E402
    settings as gateway_settings,
)
from tests.test_hamcp809_addon_lifecycle import (  # noqa: E402
    LEGACY_PROVIDER,
    SELF,
    FakeSupervisor,
    LegacyProvider,
    gateway,
    info,
)
from tests.test_hamcp809_addon_options_gateway import (  # noqa: E402
    CHANGE,
    SECRET as OPTION_SECRET,
    SLUG,
    OptionsSupervisor,
)
from tests.test_hamcp809_addon_restart_service import _ServiceHarness  # noqa: E402
from tests.test_hamcp809_get_app_native import Supervisor, addon, fleet  # noqa: E402
from tests.test_hamcp809_get_app_options import InventorySupervisor  # noqa: E402

PACKAGE = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"
NAME = "ha_get_app"
KNOWN = "synthetic-known-secret-hamcp860"
UNKNOWN_ID_KEY = "synthetic_unknown_key_id"
UNKNOWN_ID_VALUE = "synthetic_unknown_value_zzneedle"
NATIVE = "direct_supervisor_addon_lifecycle"


def registered():
    return get_registered_server()._tool_manager.get_tool(NAME)


def no_core_lease():
    """A Core runtime that cannot grant a lease, as while Core is down."""

    return SimpleNamespace(
        acquire=mock.Mock(return_value=None),
        consume=mock.Mock(return_value=None),
        revalidate=mock.Mock(return_value=False),
        finish=mock.Mock(),
        release=mock.Mock(),
    )


class RoutedCase(unittest.IsolatedAsyncioTestCase):
    """The registered tool behind ``AuthenticatedMcpGateway``."""

    async def post(self, arguments, supervisor):
        tool = registered()
        self.assertIsNotNone(tool, "ha_get_app is not a registered static tool")
        self.telemetry = None

        async def app(_scope, receive, send):
            rpc = json.loads((await receive())["body"])
            self.telemetry = current_telemetry()
            rendered = await tool.run(rpc["params"]["arguments"])
            result = {
                "jsonrpc": "2.0",
                "id": rpc["id"],
                "result": {
                    "content": [{"type": "text", "text": rendered}],
                    "isError": False,
                },
            }
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body",
                        "body": json.dumps(result).encode()})

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        audit_path = directory / "audit.jsonl"
        config = gateway_settings(audit_path=str(audit_path))
        self.core = no_core_lease()
        front = AuthenticatedMcpGateway(
            app, config, AuditLogger(str(audit_path), config.access_secret),
            core_runtime=self.core,
        )
        factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
        with mock.patch.object(addons, "_client_factory", factory):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=front),
                base_url=f"http://127.0.0.1:{config.port}",
            ) as http:
                response = await http.post(
                    f"/{config.access_secret}/mcp",
                    json={"jsonrpc": "2.0", "id": "synthetic-request",
                          "method": "tools/call",
                          "params": {"name": NAME, "arguments": arguments}},
                )
        text = audit_path.read_text(encoding="utf-8")
        (row,) = [
            record for record in map(json.loads, text.splitlines())
            if record.get("tool_name") == NAME
        ]
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(self.telemetry, "the call never reached the tool")
        reply = json.loads(response.json()["result"]["content"][0]["text"])
        return reply, row, text


class ServedTests(unittest.TestCase):
    def test_the_tool_is_static_and_native(self):
        self.assertIn(NAME, ENGINEERING_STATIC_TOOL_NAMES)
        self.assertIsInstance(registered(), addons.NativeAddonInventoryTool)
        self.assertIn(
            NAME, {row["tool"] for row in capabilities.BETA_NATIVE_CAPABILITIES}
        )
        (row,) = [
            row for row in capabilities.CAPABILITY_PROVIDER_MATRIX
            if row["tool"] == NAME
        ]
        self.assertEqual(row["selected_provider"], "engineering")
        self.assertEqual(row["fallback_policy"], "none")
        self.assertTrue(addons.addons_policy_allows_read())
        decision = provider_routing.routing_for_tool(NAME)
        self.assertEqual(
            decision.route, provider_routing.CapabilityRoute.ENGINEERING_NATIVE
        )
        self.assertFalse(decision.fallback_providers)

    def test_the_delegated_route_is_retired_and_needs_no_core(self):
        self.assertIn(NAME, routes.RETIRED_DELEGATED_READS)
        self.assertNotIn(NAME, routes.DELEGATED_CORE_REQUIREMENTS)
        self.assertEqual(
            routes.CORE_INDEPENDENT_STATIC_TOOLS[NAME].basis,
            routes.CORE_INDEPENDENT_SUPERVISOR_ONLY,
        )

    def test_the_addon_role_is_manager(self):
        config = yaml.safe_load(
            (ROOT / "hass_mcp_engineering_beta" / "config.yaml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(config["hassio_role"], "manager")


class RoutedReadTests(RoutedCase):
    async def test_the_list_is_read_with_core_down(self):
        supervisor = Supervisor(fleet(4, 2))
        reply, row, _ = await self.post({}, supervisor)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["total_count"], 4)
        self.assertEqual(supervisor.keys(), ["list"])
        self.core.acquire.assert_not_called()
        self.assertEqual(row["result_status"], "success")
        self.assertEqual(row["parameters"]["provider"], "engineering")
        self.assertEqual(row["parameters"]["fallback"], "none")

    async def test_stats_are_read_for_started_addons_only(self):
        supervisor = Supervisor(fleet(3, 2))
        reply, _, _ = await self.post({"include_stats": True}, supervisor)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(Counter(supervisor.keys()), {"list": 1, "stats": 2})
        self.assertEqual(
            [app["stats"] is not None for app in reply["data"]["apps"]],
            [True, True, False],
        )

    async def test_a_refused_list_is_a_permission_failure(self):
        body = json.dumps({"result": "error", "message": "synthetic"}).encode()
        for status in (401, 403):
            with self.subTest(status=status):
                supervisor = Supervisor([], list_response=(status, body))
                reply, row, _ = await self.post({}, supervisor)
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "permission_failure")
                self.assertNotIn("apps", json.dumps(reply))
                self.assertEqual(row["error_code"], "permission_failure")
                self.assertEqual(row["result_status"], "failure")
                self.assertEqual(supervisor.keys(), ["list"])


class UnknownIdentifierAuditTests(RoutedCase):
    @staticmethod
    def refused(fields, *, unknown):
        """The whole closed row of a refused call."""

        return {"validation": "rejected", "argument_fields": fields,
                "unknown_fields_present": unknown,
                "provider": "engineering", "fallback": "none"}

    async def test_a_refused_known_field_has_the_same_closed_row(self):
        cases = (
            ({"limit": 0}, ["limit"], False),
            ({"slug": UNKNOWN_ID_VALUE + "/"}, ["slug"], False),
            ({"slug": SLUG, "include_options": True}, ["slug"], True),
        )
        for arguments, fields, unknown in cases:
            with self.subTest(arguments=arguments):
                supervisor = Supervisor(fleet(2, 1))
                reply, row, text = await self.post(arguments, supervisor)
                self.assertEqual(reply["error_code"], "invalid_request")
                self.assertEqual(supervisor.requests, [])
                self.assertEqual(row["resource_ids"], {})
                self.assertEqual(
                    row["parameters"], self.refused(fields, unknown=unknown)
                )
                self.assertNotIn(UNKNOWN_ID_VALUE, text)

    async def test_an_unknown_identifier_leaves_nothing_in_the_row(self):
        supervisor = Supervisor(fleet(2, 1))
        reply, row, text = await self.post(
            {UNKNOWN_ID_KEY: UNKNOWN_ID_VALUE}, supervisor
        )
        self.assertEqual(reply["error_code"], "invalid_request")
        self.assertEqual(supervisor.requests, [])
        self.assertEqual(row["resource_ids"], {})
        self.assertEqual(row["parameters"], self.refused([], unknown=True))
        for needle in (UNKNOWN_ID_KEY, UNKNOWN_ID_VALUE):
            self.assertNotIn(needle, text)
            self.assertNotIn(needle, json.dumps(reply))

    async def test_a_known_slug_on_its_own_is_recorded(self):
        reply, row, _ = await self.post(
            {"slug": "synthetic_001"}, Supervisor(fleet(2, 1))
        )
        self.assertTrue(reply["success"], reply)
        self.assertEqual(row["parameters"]["slug"], "synthetic_001")
        self.assertEqual(row["resource_ids"], {})

    async def test_the_row_keeps_the_tools_own_summary(self):
        build = addons._page_data

        def noted(*args, **kwargs):
            current_telemetry().audit_context["synthetic_summary"] = "kept"
            return build(*args, **kwargs)

        with mock.patch.object(addons, "_page_data", noted):
            reply, row, _ = await self.post({}, Supervisor(fleet(2, 1)))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(row["analysis_summary"]["synthetic_summary"], "kept")


class MarkerTests(RoutedCase):
    def setUp(self):
        patcher = mock.patch.object(
            secret_set, "union", lambda extra=(): (KNOWN, *extra)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.item = addon("synthetic_marked", name=f"Synthetic {KNOWN} player")

    async def test_one_plain_marker_and_no_collision(self):
        before = marker_collision_health()
        reply, row, text = await self.post({}, Supervisor([self.item]))
        self.assertTrue(reply["success"], reply)
        (app,) = reply["data"]["apps"]
        self.assertEqual(app["name"].count("[REDACTED:"), 1, app)
        self.assertEqual(reply["data"]["completeness"], "partial")
        self.assertEqual(row["result_status"], "partial")
        for rendered in (json.dumps(reply), text):
            self.assertNotIn(KNOWN, rendered)
            self.assertNotIn("redaction_marker_collision", rendered)
        self.assertEqual(marker_collision_health(), before)

    async def test_the_page_screen_uses_the_request_registry(self):
        # The page's own strings, screened again by the same request, stay as
        # they are. Without the registry the marker reads as Supervisor text.
        pages = []
        build = addons._page_data

        def keep(*args, **kwargs):
            built = build(*args, **kwargs)
            pages.append(built[0])
            return built

        with mock.patch.object(addons, "_page_data", keep):
            await self.post({}, Supervisor([self.item]))
        (page,) = pages
        before = marker_collision_health()
        again = sanitize_untrusted_data(
            page, known_secrets=(KNOWN,),
            registry=self.telemetry.sanitizer_registry,
        )
        self.assertEqual(again.value["apps"][0]["name"], page["apps"][0]["name"])
        self.assertEqual(again.marker_collision_count, 0)
        self.assertEqual(marker_collision_health(), before)


class OptionsNotOfferedTests(RoutedCase):
    def test_no_description_or_schema_names_the_options_read(self):
        self.assertEqual(
            set(addons.PUBLIC_SCHEMA["properties"]),
            {"slug", "include_stats", "offset", "limit"},
        )
        surfaces = {
            "description": addons.DESCRIPTION,
            "schema": json.dumps(addons.PUBLIC_SCHEMA),
            "refusal": addons.FAILURES[addons.INVALID_REQUEST][1],
            "policy": json.dumps(
                provider_routing.ANALYTICAL_PROVIDER_POLICIES.get(NAME, {}),
                default=str,
            ),
            "catalog": json.dumps(
                [row for table in (capabilities.BETA_NATIVE_CAPABILITIES,
                                   capabilities.CAPABILITY_PROVIDER_MATRIX)
                 for row in table if row["tool"] == NAME],
                default=str,
            ),
        }
        for name, text in surfaces.items():
            with self.subTest(surface=name):
                self.assertNotIn("include_options", text)

    async def test_an_options_read_is_refused_before_any_request(self):
        # The role is manager and the add-on has options: only the tool's own
        # boundary refuses the read.
        # Engineering's own slug is asked for too: Supervisor lets an add-on
        # read its own options with any role.
        cases = [(slug, value) for slug in (SLUG, SELF.slug, "self")
                 for value in (True, False, "true")]
        for slug, value in cases:
            with self.subTest(slug=slug, include_options=value):
                supervisor = InventorySupervisor(role="manager")
                reply, row, text = await self.post(
                    {"slug": slug, "include_options": value}, supervisor
                )
                self.assertEqual(reply["error_code"], "invalid_request")
                self.assertEqual(supervisor.requests, [])
                self.assertEqual(row["parameters"]["validation"], "rejected")
                self.assertNotIn("addon_options_read", text)
                self.assertNotIn(OPTION_SECRET, text + json.dumps(reply))

    async def test_a_plain_read_of_that_addon_shows_no_option(self):
        supervisor = InventorySupervisor(role="manager")
        reply, _, _ = await self.post({"slug": SLUG}, supervisor)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(supervisor.routes, ["list"])
        (app,) = reply["data"]["apps"]
        self.assertNotIn("options", app)
        self.assertNotIn(OPTION_SECRET, json.dumps(reply))


REVIEWED_ROUTES = {
    "list": ("GET", "/addons"),
    "info": ("GET", "/addons/{}/info"),
    "stats": ("GET", "/addons/{}/stats"),
    "self_info": ("GET", "/addons/self/info"),
    "supervisor_info": ("GET", "/supervisor/info"),
    "start": ("POST", "/addons/{}/start"),
    "stop": ("POST", "/addons/{}/stop"),
    "restart": ("POST", "/addons/{}/restart"),
    "update": ("POST", "/store/addons/{}/update"),
    "self_restart": ("POST", "/addons/self/restart"),
    "options": ("POST", "/addons/{}/options"),
    "options_validate": ("POST", "/addons/{}/options/validate"),
}

# Every module that names the Supervisor address or reads its token, and how
# often. A new user of either one needs a review and a new row here.
REVIEWED_SUPERVISOR_USES = {
    "application.py": {"token": 1},
    "configuration.py": {"address": 1, "token": 2},
    "governance/runtime.py": {"token": 1},
    "health.py": {"address": 1},
    "incident_logs/service.py": {"token": 1},
    "incident_logs/transport.py": {"address": 1},
    "providers/core_logs.py": {"address": 1, "token": 1},
    "providers/supervisor_addons.py": {"address": 1},
    "providers/supervisor_self.py": {"token": 1},
    "tools/addons.py": {"token": 1},
    "tools/compatibility.py": {"token": 1},
}


def supervisor_uses(source: str) -> dict[str, int]:
    """Count the Supervisor address and token name in code, not in prose."""

    tree = ast.parse(source)
    prose = {
        id(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        if (not isinstance(node, ast.Constant) or type(node.value) is not str
                or id(node) in prose):
            continue
        if "://supervisor" in node.value.casefold():
            found["address"] += 1
        if "SUPERVISOR_TOKEN" in node.value:
            found["token"] += 1
    return dict(found)


class RoleLimitTests(unittest.TestCase):
    """What keeps the manager token to the reviewed routes (A2.5)."""

    def assertReviewedRoutes(self, table):
        self.assertEqual(
            {key: (spec.method, spec.template) for key, spec in table.items()},
            REVIEWED_ROUTES,
        )

    def test_the_routes_equal_the_reviewed_list(self):
        self.assertReviewedRoutes(sa.ROUTES)

    def test_a_planted_route_fails(self):
        planted = {**sa.ROUTES, "uninstall": sa.RouteSpec(
            "POST", "/addons/{}/uninstall", True, 1024)}
        with self.assertRaises(AssertionError):
            self.assertReviewedRoutes(planted)

    def test_no_other_module_uses_the_supervisor_address_or_token(self):
        found = {}
        for path in sorted(PACKAGE.rglob("*.py")):
            uses = supervisor_uses(path.read_text(encoding="utf-8"))
            if uses:
                found[path.relative_to(PACKAGE).as_posix()] = uses
        self.assertEqual(found, REVIEWED_SUPERVISOR_USES)

    def test_the_scan_sees_a_planted_use(self):
        self.assertEqual(
            supervisor_uses(
                '"""Talks to http://supervisor with SUPERVISOR_TOKEN."""\n'
                'import os\n'
                'URL = "http://supervisor/host/reboot"\n'
                'T = os.environ["SUPERVISOR_TOKEN"]\n'
                'F = f"http://supervisor/{T}"\n'
            ),
            {"address": 2, "token": 1},
        )


class ProviderLabelTests(_ServiceHarness):
    """A2.9: a missing add-on names the provider that was asked (858)."""

    async def missing(self, lifecycle, slug="synthetic_absent"):
        service = await self.started(lifecycle)
        reply = json.loads(await run_structured(
            "create_addon_restart_plan", "synthetic summary",
            lambda: service.create_addon_restart_plan(addon_slug=slug),
        ))
        self.assertFalse(reply["success"], reply)
        self.assertEqual(self.repository.list(), [])
        return reply

    def assertCoverage(self, reply, provider, attempted):
        self.assertEqual(reply["error_code"], "addon_not_found")
        (coverage,) = reply["metadata"]["source_coverage"]
        self.assertEqual(coverage["provider"], provider)
        self.assertIs(coverage["upstream_attempted"], attempted)
        self.assertIs(coverage["fallback_occurred"], False)
        self.assertEqual(coverage["completeness"], "not_found")
        self.assertEqual(
            coverage["failure_category"], "domain_outcome_addon_not_found"
        )

    async def test_a_native_miss_names_supervisor(self):
        reply = await self.missing(gateway(self.supervisor, legacy=self.legacy))
        self.assertCoverage(reply, NATIVE, True)
        self.assertEqual(NATIVE, sa.PROVIDER_ID)
        self.assertEqual(
            [request.route_key for request in self.supervisor.requests], ["info"]
        )
        self.assertEqual(self.legacy.calls, [])

    async def test_a_ha_mcp_miss_keeps_its_name(self):
        # The provider's own failure type, so the gateway supplies the label.
        for sent in (0, 1):
            with self.subTest(requests=sent):
                async def absent(slug, sent=sent):
                    self.telemetry.upstream_request_count += sent
                    raise OperationalLifecycleProviderError(
                        "addon_not_found", dispatched=False
                    )

                self.legacy.get_addon = absent
                reply = await self.missing(gateway(None, legacy=self.legacy))
                self.assertCoverage(reply, LEGACY_PROVIDER, bool(sent))
                self.assertEqual(self.supervisor.requests, [])

    async def failed_apply(self, change):
        """The reply of an approved native restart after ``change``."""

        lifecycle = gateway(self.supervisor, legacy=self.legacy)
        service = await self.started(lifecycle)
        plan = await self.grant(
            service,
            await service.create_addon_restart_plan(addon_slug="core_vlc"),
        )
        change(lifecycle)
        return json.loads(await run_structured(
            "apply_change_plan", "synthetic summary",
            lambda: service.apply(plan["plan_id"], plan["plan_hash"]),
        ))

    async def test_an_addon_gone_before_apply_names_supervisor(self):
        reply = await self.failed_apply(
            lambda _: self.supervisor.addons.pop("core_vlc")
        )
        self.assertCoverage(reply, NATIVE, True)
        self.assertEqual(self.supervisor.posts, [])

    async def test_an_addon_gone_at_dispatch_names_supervisor(self):
        def refuse(lifecycle):
            lifecycle.dispatch_addon_restart = mock.AsyncMock(
                side_effect=LifecycleGatewayError(
                    "addon_not_found", provider=NATIVE, request_made=True
                )
            )

        reply = await self.failed_apply(refuse)
        self.assertCoverage(reply, NATIVE, True)

    async def test_a_miss_before_any_request_says_so(self):
        for provider in (NATIVE, LEGACY_PROVIDER):
            with self.subTest(provider=provider):
                lifecycle = gateway(self.supervisor, legacy=self.legacy)
                lifecycle.planning_evidence = mock.AsyncMock(
                    side_effect=LifecycleGatewayError(
                        "addon_not_found", provider=provider, request_made=False
                    )
                )
                self.assertCoverage(await self.missing(lifecycle), provider, False)

    async def test_a_native_miss_before_any_request_says_so(self):
        # The client's own failure, converted by the gateway.
        with mock.patch.object(
            sa.SupervisorAddonClient, "addon_info",
            mock.AsyncMock(side_effect=sa.SupervisorAddonError("addon_not_found")),
        ):
            reply = await self.missing(
                gateway(self.supervisor, legacy=self.legacy)
            )
        self.assertCoverage(reply, NATIVE, False)

    async def test_a_native_refusal_makes_no_request_and_blames_no_provider(self):
        reply = await self.missing(
            gateway(self.supervisor, legacy=self.legacy, self_identity=None)
        )
        self.assertEqual(reply["error_code"], "self_addon_identity_unavailable")
        self.assertNotIn(LEGACY_PROVIDER, json.dumps(reply))
        self.assertEqual(self.supervisor.requests, [])
        self.assertEqual(self.legacy.calls, [])

    async def test_a_failure_without_a_provider_is_unknown(self):
        lifecycle = gateway(self.supervisor, legacy=self.legacy)
        lifecycle.planning_evidence = mock.AsyncMock(
            side_effect=LifecycleGatewayError("addon_not_found")
        )
        self.assertCoverage(await self.missing(lifecycle), "unknown", False)

    async def test_the_framework_never_guesses_a_provider(self):
        def fail():
            raise GovernanceError(addons.ErrorCode.ADDON_NOT_FOUND)

        self.assertCoverage(
            json.loads(await run_structured("synthetic", "synthetic", fail)),
            "unknown", False,
        )

    async def test_the_label_is_never_stored(self):
        await self.missing(gateway(self.supervisor, legacy=self.legacy))
        for path in Path(self.temp.name).rglob("*"):
            if path.is_file():
                self.assertNotIn("request_made", path.read_text(encoding="utf-8"))


class FailureConversionTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-858: every converted provider failure carries its own label.

    Each place that turns a provider's failure into a gateway failure is
    driven with that provider's own error, so the label is the gateway's.
    """

    async def assertConverted(self, call, *, provider, made, dispatched):
        with self.assertRaises(LifecycleGatewayError) as caught:
            await call
        self.assertEqual(caught.exception.category, "addon_not_found")
        self.assertEqual(caught.exception.provider, provider)
        self.assertIs(caught.exception.request_made, made)
        self.assertIs(caught.exception.dispatched, dispatched)

    async def test_every_supervisor_failure(self):
        other = lambda: FakeSupervisor({"core_vlc": info("core_vlc")})  # noqa: E731
        baseline = (await gateway(OptionsSupervisor()).planning_evidence(
            "set_addon_options", SLUG, changes=CHANGE
        ))["baseline"]

        def plan_options(lifecycle):
            return lifecycle.planning_evidence(
                "set_addon_options", SLUG, changes=CHANGE
            )

        hook = mock.Mock()
        sites = {
            "addon_info": (other, lambda g: g.planning_evidence(
                "restart_addon", "core_vlc")),
            "dispatch": (other, lambda g: g.dispatch_addon_restart(
                "core_vlc", before_dispatch=hook, provider=NATIVE)),
            "restart_self": (other, lambda g: g.dispatch_self_addon_restart(
                SELF.slug, before_dispatch=hook, provider=NATIVE,
                planned_process_instance_id=g.process_instance_id)),
            "options_role_allowed": (OptionsSupervisor, plan_options),
            "options_snapshot": (OptionsSupervisor, plan_options),
            "validate_options": (OptionsSupervisor, plan_options),
            "set_addon_options": (OptionsSupervisor, lambda g: (
                g.dispatch_addon_options(SLUG, baseline=baseline,
                                         before_dispatch=hook, provider=NATIVE))),
        }
        # (an answer came, the request was sent) -> a request was made
        states = {(False, False): False, (True, False): True, (False, True): True}
        for method, (supervisor, call) in sites.items():
            for (answered, sent), made in states.items():
                if method == "set_addon_options" and sent:
                    continue  # A sent options write is an outcome, not a failure.
                with self.subTest(method=method, answered=answered, sent=sent):
                    failure = sa.SupervisorAddonError(
                        "addon_not_found", dispatched=sent,
                        response_received=answered,
                    )
                    client = mock.AsyncMock(side_effect=failure)
                    with mock.patch.object(sa.SupervisorAddonClient, method, client):
                        await self.assertConverted(
                            call(gateway(supervisor())),
                            provider=NATIVE, made=made, dispatched=sent,
                        )
                    client.assert_awaited_once()

    async def test_every_ha_mcp_or_core_failure(self):
        hook = mock.Mock()
        sites = {
            "get_addon": lambda g: g.planning_evidence("restart_addon", "core_vlc"),
            "restart_addon": lambda g: g.dispatch_addon_restart(
                "core_vlc", before_dispatch=hook, provider=LEGACY_PROVIDER),
            "reload": lambda g: g.dispatch_reload("automation", before_dispatch=hook),
            "restart_home_assistant": lambda g: g.dispatch_home_assistant_restart(
                before_dispatch=hook),
        }
        for method, call in sites.items():
            for sent in (0, 1):
                for error, provider in ((OperationalLifecycleProviderError,
                                         LEGACY_PROVIDER),
                                        (NativeOperationalError, None)):
                    if method == "restart_addon" and provider is None:
                        continue  # Core never restarts an add-on.
                    with self.subTest(method=method, requests=sent,
                                      error=error.__name__):
                        telemetry, token = begin_request()
                        telemetry.upstream_request_count = sent
                        legacy = LegacyProvider()
                        asked = mock.AsyncMock(
                            side_effect=error("addon_not_found", dispatched=bool(sent))
                        )
                        setattr(legacy, method, asked)
                        try:
                            await self.assertConverted(
                                call(gateway(None, legacy=legacy)),
                                provider=provider,
                                made=bool(sent) and provider is not None,
                                dispatched=bool(sent),
                            )
                        finally:
                            end_request(token)
                        asked.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
