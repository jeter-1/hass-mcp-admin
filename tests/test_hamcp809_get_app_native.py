"""HAMCP-809 (2.19.0 A2 (a)): the public native ``ha_get_app``.

The same-named delegated read becomes an Engineering-native read of the
Supervisor add-on list. Each guard of the design note's (d) table for (a) has
a test here:

- the argument boundary is closed (slug, include_stats, offset, limit 1-100),
  checked on raw arguments, and a refused value is never reflected;
- one GET ``/addons`` per call and no per-add-on info call; options never pass
  and are named in ``fields_withheld``;
- ``version_relation`` with both versions; ``update_available`` never alone;
- paging bounds and an exact ``next_offset`` over a 250-add-on fixture;
- stats for at most 32 started add-ons, at most 4 in flight, the rest named in
  ``stats_withheld``; the fan-out never blocks the event loop;
- an oversize page is shortened to fit, never cut mid-item;
- Supervisor failures keep the closed vocabulary and carry no Supervisor text;
- the route is Engineering-native with no fallback, the lease is
  ``supervisor_api_only`` and the delegated route is retired.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.providers.models import ProviderCapability  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import addons  # noqa: E402
from ha_mcp_engineering.tools.registry import ENGINEERING_STATIC_TOOL_NAMES, get_registered_server  # noqa: E402

SECRET = "synthetic-hamcp809-option-secret"


def ok(data) -> bytes:
    return json.dumps({"result": "ok", "data": data}).encode()


def addon(slug: str, *, state: str = "started", version: str = "1.0.0",
          latest: str | None = "1.0.0", **extra) -> dict:
    item = {
        "slug": slug,
        "name": f"Synthetic {slug}",
        "description": "Synthetic add-on",
        "repository": "local",
        "state": state,
        "version": version,
        "update_available": latest is not None and latest != version,
    }
    if latest is not None:
        item["version_latest"] = latest
    item.update(extra)
    return item


def stats_body(cpu: float = 1.5) -> bytes:
    return ok({"cpu_percent": cpu, "memory_usage": 1024, "memory_limit": 4096,
               "memory_percent": 25.0, "network_rx": 9, "blk_read": 3})


class Supervisor:
    """A fake transport over a synthetic add-on list."""

    def __init__(self, items, *, stats=None, list_response=None):
        self.items = items
        self.stats = stats or (lambda request: (200, stats_body()))
        self.list_response = list_response
        self.requests: list[sa.AddonRequest] = []

    async def __call__(self, request: sa.AddonRequest):
        self.requests.append(request)
        if request.route_key == "list":
            if self.list_response is not None:
                return self.list_response
            return 200, ok({"addons": self.items})
        if request.route_key == "stats":
            result = self.stats(request)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        raise AssertionError(f"unexpected route {request.route_key}")

    def keys(self):
        return [request.route_key for request in self.requests]


def call(arguments, supervisor: Supervisor):
    telemetry, token = begin_request()
    try:
        factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
        with mock.patch.object(addons, "_client_factory", factory):
            reply = asyncio.run(addons.ha_get_app(arguments))
    finally:
        end_request(token)
    return json.loads(reply), telemetry


def fleet(count: int, started: int) -> list[dict]:
    return [
        addon(f"synthetic_{index:03d}", state="started" if index < started else "stopped")
        for index in range(count)
    ]


class ArgumentBoundaryTests(unittest.TestCase):
    def assertRefused(self, arguments):
        supervisor = Supervisor(fleet(3, 1))
        reply, telemetry = call(arguments, supervisor)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "invalid_request")
        self.assertEqual(telemetry.error_code, "invalid_request")
        self.assertEqual(supervisor.requests, [], "a refusal sends nothing")
        return reply

    def test_a_closed_set_of_keys_and_types(self):
        for arguments in (
            None, [], "x", {"extra": 1}, {"slug": 3}, {"slug": ["a"]},
            {"include_stats": "true"}, {"include_stats": 1},
            {"offset": "0"}, {"offset": 1.0}, {"offset": True},
            {"limit": "10"}, {"limit": 10.0}, {"limit": False},
        ):
            with self.subTest(arguments=arguments):
                self.assertRefused(arguments)

    def test_limit_is_one_to_one_hundred_and_offset_is_not_negative(self):
        for value in (0, -1, 101, 10_000):
            with self.subTest(limit=value):
                self.assertRefused({"limit": value})
        for value in (-1, -100, addons.MAX_OFFSET + 1):
            with self.subTest(offset=value):
                self.assertRefused({"offset": value})
        for value in (1, 100):
            with self.subTest(accepted_limit=value):
                reply, _ = call({"limit": value}, Supervisor(fleet(3, 1)))
                self.assertTrue(reply["success"])

    def test_the_slug_shape_is_the_delegated_contract(self):
        for slug in ("", "a b", "../x", "x" * 65, ".hidden", "a/b"):
            with self.subTest(slug=slug):
                self.assertRefused({"slug": slug})

    def test_a_refused_value_is_never_reflected(self):
        reply = self.assertRefused({"slug": SECRET + " /"})
        self.assertNotIn(SECRET, json.dumps(reply))

    def test_audit_records_validated_values_or_names_only(self):
        self.assertEqual(
            addons.audit_parameters({"slug": "synthetic_001", "include_stats": True, "limit": 5}),
            {"slug": "synthetic_001", "include_stats": True, "include_options": False,
             "offset": 0, "limit": 5, "provider": "engineering", "fallback": "none"},
        )
        refused = addons.audit_parameters({"slug": SECRET + " /", SECRET: 1})
        self.assertEqual(refused["validation"], "rejected")
        self.assertEqual(refused["argument_fields"], ["slug"])
        self.assertTrue(refused["unknown_fields_present"])
        self.assertNotIn(SECRET, json.dumps(refused))


class InventoryTests(unittest.TestCase):
    def test_one_list_request_and_no_per_addon_info(self):
        supervisor = Supervisor(fleet(40, 25))
        reply, _ = call({}, supervisor)
        self.assertTrue(reply["success"])
        self.assertEqual(supervisor.keys(), ["list"])
        data = reply["data"]
        self.assertEqual(data["total_count"], 40)
        self.assertEqual(data["count"], 40)
        self.assertEqual(data["summary"], {"total_installed": 40, "running": 25,
                                           "stopped": 15, "updates_available": 0})
        self.assertEqual(data["store_freshness"], "unknown")
        self.assertIsNone(data["next_offset"])
        self.assertFalse(data["truncated"])
        self.assertEqual(reply["metadata"]["provider"], "engineering")
        self.assertEqual(reply["metadata"]["fallback"], "none")
        self.assertEqual(reply["metadata"]["upstream_calls"], 0)

    def test_options_never_pass_and_are_named(self):
        item = addon("synthetic_secret", options={"password": SECRET}, network={"80/tcp": 8080},
                     ingress_url="/api/hassio_ingress/" + SECRET)
        reply, _ = call({}, Supervisor([item]))
        rendered = json.dumps(reply)
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("8080", rendered)
        data = reply["data"]
        for name in ("options", "network", "ingress_url"):
            self.assertIn(name, data["fields_withheld"])
        self.assertEqual(data["fields_withheld_overflow"], 0)
        self.assertEqual(set(data["apps"][0]), {
            "slug", "name", "description", "repository", "state", "installed", "version",
            "installed_version", "latest_version", "version_relation", "update_available",
        })

    def test_withheld_names_are_bounded_with_an_overflow_count(self):
        extra = {f"synthetic_field_{index:02d}": index for index in range(40)}
        reply, _ = call({}, Supervisor([addon("synthetic_a", **extra)]))
        data = reply["data"]
        self.assertEqual(len(data["fields_withheld"]), sa.MAX_WITHHELD_NAMES)
        self.assertEqual(data["fields_withheld_overflow"], 40 - sa.MAX_WITHHELD_NAMES)

    def test_version_relation_and_update_available_only_with_both_versions(self):
        items = [
            addon("synthetic_newer", version="1.0.0", latest="1.2.0"),
            addon("synthetic_equal", version="2.0.0", latest="2.0.0"),
            addon("synthetic_older", version="3.1.0", latest="3.0.0"),
            addon("synthetic_text", version="dev", latest="nightly"),
            addon("synthetic_missing", version="1.0.0", latest=None, update_available=True),
        ]
        reply, _ = call({}, Supervisor(items))
        apps = {app["slug"]: app for app in reply["data"]["apps"]}
        self.assertEqual(
            {slug: app["version_relation"] for slug, app in apps.items()},
            {"synthetic_newer": "newer_available", "synthetic_equal": "equal",
             "synthetic_older": "store_older", "synthetic_text": "not_comparable",
             "synthetic_missing": "unknown"},
        )
        self.assertNotIn("update_available", apps["synthetic_missing"])
        self.assertIsNone(apps["synthetic_missing"]["latest_version"])
        self.assertIs(apps["synthetic_newer"]["update_available"], True)
        self.assertEqual(apps["synthetic_newer"]["installed_version"], "1.0.0")
        self.assertEqual(apps["synthetic_newer"]["version"], "1.0.0")
        self.assertEqual(apps["synthetic_newer"]["latest_version"], "1.2.0")
        # Supervisor's own flag is counted where both versions are known:
        # newer, older and text here (the fixture flags any difference).
        self.assertEqual(reply["data"]["summary"]["updates_available"], 3)

    def test_slug_filter_is_local_and_a_missing_slug_is_not_found(self):
        supervisor = Supervisor(fleet(5, 2))
        reply, _ = call({"slug": "synthetic_003"}, supervisor)
        self.assertEqual([app["slug"] for app in reply["data"]["apps"]], ["synthetic_003"])
        self.assertEqual(reply["data"]["summary"]["total_installed"], 5)
        self.assertEqual(supervisor.keys(), ["list"])
        reply, _ = call({"slug": "synthetic_404"}, Supervisor(fleet(5, 2)))
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "addon_not_found")
        self.assertNotIn("synthetic_404", json.dumps(reply))
        reply, _ = call({"slug": "self"}, Supervisor(fleet(5, 2)))
        self.assertEqual(reply["error_code"], "addon_not_found")


class PagingTests(unittest.TestCase):
    def test_pages_over_a_250_addon_fixture(self):
        items = fleet(250, 120)
        seen = []
        offset = 0
        pages = 0
        while offset is not None:
            reply, _ = call({"offset": offset, "limit": 100}, Supervisor(items))
            data = reply["data"]
            self.assertEqual(data["total_count"], 250)
            self.assertEqual(data["offset"], offset)
            self.assertEqual(data["limit"], 100)
            seen.extend(app["slug"] for app in data["apps"])
            self.assertEqual(data["count"], len(data["apps"]))
            self.assertEqual(data["truncated"], data["next_offset"] is not None)
            offset = data["next_offset"]
            pages += 1
        self.assertEqual(pages, 3)
        self.assertEqual(seen, [item["slug"] for item in items])

    def test_next_offset_is_exact_and_default_limit_is_fifty(self):
        reply, _ = call({}, Supervisor(fleet(120, 0)))
        self.assertEqual((reply["data"]["count"], reply["data"]["next_offset"]), (50, 50))
        reply, _ = call({"offset": 100, "limit": 50}, Supervisor(fleet(120, 0)))
        self.assertEqual((reply["data"]["count"], reply["data"]["next_offset"]), (20, None))
        reply, _ = call({"offset": 120}, Supervisor(fleet(120, 0)))
        self.assertEqual((reply["data"]["count"], reply["data"]["next_offset"]), (0, None))
        reply, _ = call({"offset": 99, "limit": 1}, Supervisor(fleet(100, 0)))
        self.assertEqual((reply["data"]["count"], reply["data"]["next_offset"]), (1, None))

    def test_an_oversize_page_is_shortened_whole_items_only(self):
        long = "d" * 200
        items = [addon(f"synthetic_{i:03d}", description=long, name="n" * 200, repository="r" * 200)
                 for i in range(100)]
        reply, _ = call({"limit": 100}, Supervisor(items))
        self.assertTrue(reply["success"])
        data = reply["data"]
        self.assertLess(data["count"], 100)
        self.assertEqual(data["next_offset"], data["count"])
        self.assertTrue(data["truncated"])
        self.assertIn(addons.PAGE_SHORTENED_WARNING, reply["warnings"])
        # A1-06: a shortened page never claims to be complete.
        self.assertEqual(data["completeness"], "partial")
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        self.assertEqual([app["slug"] for app in data["apps"]],
                         [f"synthetic_{i:03d}" for i in range(data["count"])])


class StatsTests(unittest.TestCase):
    def test_no_stats_requests_without_include_stats(self):
        supervisor = Supervisor(fleet(10, 10))
        reply, _ = call({}, supervisor)
        self.assertEqual(supervisor.keys(), ["list"])
        self.assertNotIn("stats", reply["data"]["apps"][0])
        self.assertNotIn("stats_withheld", reply["data"])

    def test_stats_cap_and_concurrency_over_forty_started(self):
        peak = 0
        active = 0

        async def slow(request):
            nonlocal peak, active
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            active -= 1
            return 200, stats_body()

        supervisor = Supervisor(fleet(40, 40), stats=slow)
        reply, _ = call({"include_stats": True, "limit": 100}, supervisor)
        data = reply["data"]
        self.assertEqual(supervisor.keys().count("stats"), sa.STATS_STARTED_CAP)
        self.assertLessEqual(peak, sa.STATS_CONCURRENCY)
        self.assertEqual(data["stats_withheld"], [f"synthetic_{i:03d}" for i in range(32, 40)])
        self.assertEqual(reply["metadata"]["completeness"], "partial")
        with_stats = [app for app in data["apps"] if app["stats"] is not None]
        self.assertEqual(len(with_stats), 32)
        self.assertEqual(set(with_stats[0]["stats"]),
                         {"cpu_percent", "memory_usage", "memory_limit", "memory_percent"})

    def test_stats_only_for_started_addons_on_the_page(self):
        supervisor = Supervisor(fleet(10, 4))
        reply, _ = call({"include_stats": True, "offset": 2, "limit": 4}, supervisor)
        requested = [request.values[0] for request in supervisor.requests if request.route_key == "stats"]
        self.assertEqual(requested, ["synthetic_002", "synthetic_003"])
        apps = reply["data"]["apps"]
        self.assertIsNone(apps[2]["stats"])
        self.assertEqual(reply["data"]["stats_withheld"], [])
        self.assertEqual(reply["metadata"]["completeness"], "complete")

    def test_a_failed_stats_read_is_named_and_partial(self):
        def flaky(request):
            return (500, b"{}") if request.values[0] == "synthetic_001" else (200, stats_body())

        reply, _ = call({"include_stats": True}, Supervisor(fleet(3, 3), stats=flaky))
        self.assertTrue(reply["success"])
        self.assertIn("stats_unavailable:synthetic_001", reply["data"]["warnings"])
        self.assertEqual(reply["metadata"]["completeness"], "partial")

    def test_the_fan_out_does_not_block_the_event_loop(self):
        release = asyncio.Event()
        progressed = []

        async def held(request):
            await release.wait()
            return 200, stats_body()

        async def scenario():
            supervisor = Supervisor(fleet(8, 8), stats=held)
            factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
            with mock.patch.object(addons, "_client_factory", factory):
                read = asyncio.ensure_future(addons.ha_get_app({"include_stats": True}))
                for _ in range(5):
                    await asyncio.sleep(0)
                progressed.append(read.done())
                release.set()
                return json.loads(await read)

        telemetry, token = begin_request()
        try:
            reply = asyncio.run(scenario())
        finally:
            end_request(token)
        del telemetry
        self.assertEqual(progressed, [False])
        self.assertTrue(reply["success"])


class ListedSlugGrammarTests(unittest.TestCase):
    """A2-R1-04: a listed slug uses Supervisor's grammar; writes keep theirs.

    Supervisor permits uppercase letters and periods in a slug (RE_SLUG,
    ``[-_.A-Za-z0-9]+``). The inventory lists such an add-on; stats, options,
    info and every write still use the narrower governed grammar, so a wide
    slug never enters a request.
    """

    WIDE = ("local_sensor.v2", "local_Sensor")

    def mixed(self):
        return [addon("core_vlc"), *(addon(slug) for slug in self.WIDE)]

    def test_a_mixed_inventory_lists_every_addon(self):
        reply, _ = call({}, Supervisor(self.mixed()))
        self.assertTrue(reply["success"], reply)
        self.assertEqual([app["slug"] for app in reply["data"]["apps"]],
                         ["core_vlc", *self.WIDE])
        self.assertEqual(reply["data"]["summary"]["total_installed"], 3)

    def test_the_filter_finds_a_narrow_or_a_wide_slug(self):
        for slug in ("core_vlc", *self.WIDE):
            with self.subTest(slug=slug):
                supervisor = Supervisor(self.mixed())
                reply, _ = call({"slug": slug}, supervisor)
                self.assertTrue(reply["success"], reply)
                self.assertEqual([app["slug"] for app in reply["data"]["apps"]], [slug])
                self.assertEqual(supervisor.keys(), ["list"])

    def test_paging_over_a_mixed_inventory(self):
        reply, _ = call({"offset": 1, "limit": 1}, Supervisor(self.mixed()))
        self.assertEqual([app["slug"] for app in reply["data"]["apps"]], [self.WIDE[0]])
        self.assertEqual(reply["data"]["next_offset"], 2)

    def test_stats_for_a_wide_slug_are_unavailable_and_never_requested(self):
        supervisor = Supervisor(self.mixed())
        reply, _ = call({"include_stats": True}, supervisor)
        self.assertTrue(reply["success"], reply)
        requested = [r.values[0] for r in supervisor.requests if r.route_key == "stats"]
        self.assertEqual(requested, ["core_vlc"])
        for slug in self.WIDE:
            self.assertIn(f"stats_unavailable:{slug}", reply["data"]["warnings"])
        self.assertEqual(reply["metadata"]["completeness"], "partial")

    def test_writes_and_reads_by_slug_keep_the_governed_grammar(self):
        for slug in self.WIDE:
            with self.subTest(slug=slug):
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    sa.validate_slug(slug)
                self.assertEqual(caught.exception.code, "invalid_request")

    def test_a_slug_outside_the_supervisor_grammar_is_still_invalid(self):
        for slug in ("", "a b", "a/b", "a" * 129, "caf\u00e9", 7, None):
            with self.subTest(slug=slug):
                reply, _ = call({}, Supervisor([addon("core_vlc"), {**addon("x"), "slug": slug}]))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "invalid_response")


class FailureTests(unittest.TestCase):
    def test_supervisor_failures_keep_the_closed_vocabulary(self):
        cases = {
            (404, b"404: Not Found"): "capability_unavailable",
            (405, b""): "capability_unavailable",
            (401, b""): "permission_failure",
            (403, b""): "permission_failure",
            (500, b"synthetic text " + SECRET.encode()): "supervisor_unavailable",
            (200, b"not json " + SECRET.encode()): "invalid_response",
            (200, ok({"addons": "x"})): "invalid_response",
        }
        for response, code in cases.items():
            with self.subTest(status=response[0], code=code):
                reply, telemetry = call({}, Supervisor([], list_response=response))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code)
                self.assertEqual(telemetry.error_code, code)
                self.assertNotIn(SECRET, json.dumps(reply))
                self.assertEqual(reply["metadata"]["fallback"], "none")
                self.assertEqual(set(reply["details"]), {"failure_category"})

    def test_an_oversize_list_is_bounded_output_exceeded(self):
        body = b"x" * (sa.ROUTES["list"].max_bytes + 1)
        reply, _ = call({}, Supervisor([], list_response=(200, body)))
        self.assertEqual(reply["error_code"], "bounded_output_exceeded")
        reply, _ = call({}, Supervisor(fleet(sa.MAX_ADDONS + 1, 0)))
        self.assertEqual(reply["error_code"], "bounded_output_exceeded")

    def test_transport_and_unexpected_failures_are_fixed(self):
        async def down(_request):
            raise sa.TransportFailure(sent=False)

        reply, _ = call({}, down)
        self.assertEqual(reply["error_code"], "supervisor_unavailable")
        self.assertTrue(reply["retryable"])

        async def broken(_request):
            raise RuntimeError(SECRET)

        reply, _ = call({}, broken)
        self.assertEqual(reply["error_code"], "supervisor_unavailable")
        self.assertNotIn(SECRET, json.dumps(reply))

    def test_every_failure_code_is_the_public_contract(self):
        self.assertEqual(set(addons.FAILURES), {
            "invalid_request", "addon_not_found", "capability_unavailable",
            "supervisor_unavailable", "bounded_output_exceeded", "permission_failure",
            "invalid_response", "target_refused", "self_identity_unavailable",
            "options_bounds_exceeded",
        })


def sa_operations():
    from ha_mcp_engineering.tools import governance

    return governance.ADDON_ACTION_OPERATIONS


class PolicyAndRouteTests(unittest.TestCase):
    def test_the_route_is_native_with_no_fallback(self):
        self.assertTrue(addons.addons_policy_allows_read())
        decision = provider_routing.routing_for_tool("ha_get_app")
        self.assertEqual(decision.capability, ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertEqual(decision.preferred_provider, "engineering")
        self.assertEqual(decision.fallback_providers, ())
        policy = provider_routing.ANALYTICAL_PROVIDER_POLICIES["ha_get_app"]
        self.assertEqual((policy["policy_id"], policy["access"], policy["writes_allowed"],
                          policy["fallback_policy"]),
                         ("installed_app_inventory_read_v1", "read", "none", "none"))

    def test_every_description_names_the_opt_in_options_read(self):
        # A2-R1-09: the policy scope, capability justification and coverage
        # matrix describe the include_options read and its limits; none says
        # options are never read or the slug is never sent, unqualified.
        from ha_mcp_engineering import capabilities

        scope = provider_routing.ANALYTICAL_PROVIDER_POLICIES["ha_get_app"]["scope"]
        self.assertNotIn("options never read", scope)
        for part in ("include_options", "GET /addons/<slug>/info",
                     "password-format and unclassified values are withheld"):
            self.assertIn(part, scope)
        (row,) = [c for c in capabilities.CAPABILITY_PROVIDER_MATRIX if c["tool"] == "ha_get_app"]
        justification = row["security_justification"]
        self.assertNotIn("the slug is compared locally and never sent.", justification)
        self.assertIn("without include_options the slug is compared locally and never sent",
                      justification)
        root = Path(__file__).resolve().parents[1]
        matrix = json.loads((root / "docs/read_coverage_matrix.json").read_text())
        (source,) = [s for s in matrix["sources"] if s["id"] == "addons" and any(
            p.get("tool") == "ha_get_app" for p in s.get("read_paths", []))]
        (read,) = [p for p in source["read_paths"] if p["tool"] == "ha_get_app"]
        self.assertIn("include_options", read["purpose_binding"])
        self.assertIn("GET /addons/<slug>/info", read["detail"])
        self.assertNotIn("only restart is writable", source["completeness_reason"])
        native = [p for p in source["write_paths"] if p["admission"].startswith("native")]
        self.assertEqual(len(native), 1)
        self.assertEqual(native[0]["operations"],
                         ["restart", "start", "stop", "update", "set_addon_options"])
        self.assertEqual(set(native[0]["operations"]), set(sa_operations()))
        self.assertFalse({g["id"] for g in source["gaps"]} & {"RCG-083", "RCG-084"})

    def test_each_policy_condition_is_checked(self):
        from dataclasses import replace

        real = provider_routing.routing_for_tool("ha_get_app")
        for change in (
            {"preferred_provider": "ha_mcp_delegated"},
            {"fallback_providers": ("ha_mcp_delegated",)},
            {"explicit_direct_fallback_allowed": True},
            {"route": provider_routing.CapabilityRoute.UPSTREAM_DASHBOARD},
            {"capability": ProviderCapability.DASHBOARD_INVENTORY},
        ):
            with self.subTest(change=change):
                with mock.patch.object(provider_routing, "routing_for_tool", return_value=replace(real, **change)):
                    self.assertFalse(addons.addons_policy_allows_read())

    def test_a_changed_policy_refuses_before_any_request(self):
        supervisor = Supervisor(fleet(3, 1))
        with mock.patch.object(addons, "addons_policy_allows_read", return_value=False):
            reply, _ = call({}, supervisor)
        self.assertEqual(reply["error_code"], "provider_prohibited")
        self.assertEqual(supervisor.requests, [])

    def test_the_default_client_uses_the_supervisor_token_and_rest_transport(self):
        client = addons._client_factory()
        self.assertIsInstance(client._transport, sa.SupervisorRestTransport)
        with mock.patch.dict("os.environ", {"SUPERVISOR_TOKEN": "synthetic-token"}):
            self.assertEqual(client._transport.token_source(), "synthetic-token")

    def test_the_lease_is_supervisor_only_and_the_delegated_route_retired(self):
        from ha_mcp_engineering.ha_core_readmission import routes

        self.assertIn("ha_get_app", routes.RETIRED_DELEGATED_READS)
        self.assertNotIn("ha_get_app", routes.DELEGATED_CORE_REQUIREMENTS)
        entry = routes.CORE_INDEPENDENT_STATIC_TOOLS["ha_get_app"]
        self.assertEqual(entry.basis, routes.CORE_INDEPENDENT_SUPERVISOR_ONLY)


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_tool_is_registered_with_the_reviewed_schema(self):
        self.assertIn("ha_get_app", ENGINEERING_STATIC_TOOL_NAMES)
        tools = {tool.name: tool for tool in await get_registered_server().list_tools()}
        tool = tools["ha_get_app"]
        self.assertEqual(tool.inputSchema, addons.PUBLIC_SCHEMA)
        digest = hashlib.sha256(
            json.dumps(tool.inputSchema, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(digest, addons.PUBLIC_SCHEMA_SHA256)
        self.assertEqual(tool.annotations.readOnlyHint, True)
        self.assertEqual(tool.annotations.destructiveHint, False)
        self.assertEqual(tool.annotations.idempotentHint, True)
        self.assertEqual(tool.description, addons.DESCRIPTION)

    async def test_the_registered_tool_runs_on_raw_arguments(self):
        tool = get_registered_server()._tool_manager.get_tool("ha_get_app")
        rendered = await tool.run({"limit": "5"})
        self.assertEqual(json.loads(rendered)["error_code"], "invalid_request")

    def test_the_capability_catalog_names_the_native_route(self):
        from ha_mcp_engineering import capabilities

        entry = capabilities.capability_for_tool("ha_get_app")
        self.assertEqual((entry["status"], entry["routing"], entry["provider"], entry["policy"]),
                         ("beta_native", "engineering_native", "engineering",
                          "installed_app_inventory_read_v1"))
        [row] = [r for r in capabilities.CAPABILITY_PROVIDER_MATRIX if r["tool"] == "ha_get_app"]
        self.assertEqual(row["selected_provider"], "engineering")
        self.assertEqual(row["fallback_policy"], "none")
        self.assertEqual(row["trust_mode"], "reviewed_native_read")


if __name__ == "__main__":
    unittest.main()
