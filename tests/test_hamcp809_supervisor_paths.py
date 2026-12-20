"""HAMCP-809 (D103b): the Supervisor add-on routes in the path registry.

The native add-on client's closed route table is registered in
``clients/paths.py`` exactly once each, with its one reviewed method. A
``self`` value never fills a slug-bound route, so ``/addons/{}/restart`` can
never become the caller-relative ``/addons/self/restart``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.clients import paths  # noqa: E402
from ha_mcp_engineering.clients.paths import (  # noqa: E402
    UnsafeRequestPathError,
    request_url,
    rest_path,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402


BASE = "http://supervisor"
SUPERVISOR_TEMPLATES = {
    "/addons": "GET",
    "/addons/{}/info": "GET",
    "/addons/{}/stats": "GET",
    "/addons/{}/start": "POST",
    "/addons/{}/stop": "POST",
    "/addons/{}/restart": "POST",
    "/store/addons/{}/update": "POST",
    "/addons/self/restart": "POST",
    "/supervisor/info": "GET",
    "/addons/{}/options": "POST",
    "/addons/{}/options/validate": "POST",
}


def run(awaitable):
    return asyncio.run(awaitable)


def values_for(template: str) -> tuple[str, ...]:
    return ("alpha_addon",) if "{}" in template else ()


class SupervisorRouteRegistryTests(unittest.TestCase):
    def test_every_client_route_is_registered_with_its_one_method(self):
        table = {spec.template: spec.method for spec in sa.ROUTES.values()}
        self.assertEqual(
            {t: m for t, m in table.items() if t != "/addons/self/info"},
            SUPERVISOR_TEMPLATES,
        )
        self.assertLessEqual(set(table), paths.ROUTE_TEMPLATES)

    def test_each_route_admits_only_its_reviewed_method(self):
        for template, method in SUPERVISOR_TEMPLATES.items():
            with self.subTest(template=template):
                route = rest_path(template, *values_for(template))
                url = request_url(BASE, route, method)
                self.assertEqual(
                    url.path, template.replace("{}", "alpha_addon")
                )
                for other in ({"GET", "POST", "DELETE", None} - {method}):
                    with self.assertRaises(UnsafeRequestPathError):
                        request_url(BASE, route, other)

    def test_a_slug_never_changes_the_route(self):
        for value in ("../self", "alpha/restart", "%2e%2e", "alpha?x=1"):
            with self.subTest(value=value):
                with self.assertRaises(UnsafeRequestPathError):
                    rest_path("/addons/{}/restart", value)

    def test_client_builds_each_route_from_its_registered_literal(self):
        for key, spec in sa.ROUTES.items():
            with self.subTest(key=key):
                route = sa.route_for(key, values_for(spec.template))
                self.assertTrue(paths.is_route(route))
                self.assertEqual(route.template, spec.template)

    def test_unknown_route_key_has_no_builder(self):
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            sa.route_for("uninstall", ("alpha_addon",))
        self.assertEqual(caught.exception.code, "invalid_request")

    def test_a_route_takes_exactly_its_own_value_count(self):
        for key, values in (
            ("list", ("alpha_addon",)),
            ("self_restart", ("alpha_addon",)),
            ("restart", ()),
            ("update", ("alpha_addon", "beta_addon")),
        ):
            with self.subTest(key=key):
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    sa.route_for(key, values)
                self.assertEqual(caught.exception.code, "invalid_request")


class SelfNeverFillsASlugRouteTests(unittest.TestCase):
    def test_self_in_any_case_is_refused_before_the_token_is_read(self):
        for key in ("info", "stats", "start", "stop", "restart", "update"):
            spec = sa.ROUTES[key]
            for value in ("self", "SELF", "Self"):
                with self.subTest(key=key, value=value):
                    reads = []
                    transport = sa.SupervisorRestTransport(
                        token_source=lambda: reads.append(1) or "synthetic"
                    )
                    request = sa.AddonRequest(
                        key, spec.method, spec.template, (value,), None, 1.0,
                        spec.max_bytes,
                    )
                    with self.assertRaises(sa.SupervisorAddonError) as caught:
                        run(transport(request))
                    self.assertEqual(caught.exception.code, "self_target_refused")
                    self.assertFalse(caught.exception.dispatched)
                    self.assertEqual(reads, [])


if __name__ == "__main__":
    unittest.main()
