"""HAMCP-809 (2.19.0 A2): native Supervisor add-on client guards.

Synthetic Supervisor fixtures only. The fake transport records every request
and never touches a network.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
BETA_DIR = ROOT / "hass_mcp_engineering_beta"
sys.path.insert(0, str(BETA_DIR))

from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.request_context import observe_provider_send  # noqa: E402


SELF_SLUG = "abcd1234_engineering_synthetic"
SECRET = "synthetic-hamcp809-option-secret"


def ok(data) -> bytes:
    return json.dumps({"result": "ok", "data": data}).encode()


def error_envelope() -> bytes:
    return json.dumps({"result": "error", "message": "synthetic"}).encode()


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


class FakeTransport:
    """Records each request; answers from ``handler(request)``."""

    def __init__(self, handler=None):
        self.requests: list[sa.AddonRequest] = []
        self.handler = handler or (lambda request: (200, ok({})))
        self.events: list[str] = []
        self.precheck_failure: Exception | None = None

    def precheck(self, request: sa.AddonRequest) -> None:
        self.events.append(f"precheck:{request.method}:{request.template}")
        if self.precheck_failure is not None:
            raise self.precheck_failure

    async def __call__(self, request: sa.AddonRequest):
        self.requests.append(request)
        self.events.append(f"request:{request.method}:{request.template}")
        result = self.handler(request)
        if asyncio.iscoroutine(result):
            result = await result
        return result


def run(coro):
    return asyncio.run(coro)


def client(transport, **kwargs) -> sa.SupervisorAddonClient:
    return sa.SupervisorAddonClient(transport=transport, **kwargs)


class RouteTableTests(unittest.TestCase):
    def test_route_table_is_exactly_the_reviewed_set(self):
        self.assertEqual(
            {key: (spec.method, spec.template) for key, spec in sa.ROUTES.items()},
            {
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
            },
        )

    def test_every_request_comes_from_the_table(self):
        listing = ok({"addons": [addon("alpha"), addon("beta", state="stopped")]})

        def handler(request):
            if request.route_key == "list":
                return 200, listing
            if request.route_key == "info":
                return 200, ok(addon(request.values[0]))
            if request.route_key == "stats":
                return 200, ok({"cpu_percent": 1.5})
            if request.route_key == "self_info":
                return 200, ok(addon(SELF_SLUG))
            return 200, ok({"version": "2026.12.0"})

        fake = FakeTransport(handler)
        c = client(fake)

        async def body():
            await c.list_addons()
            await c.addon_info("alpha")
            await c.collect_stats(["alpha"])
            await c.self_info()
            await c.supervisor_version()
            for action in ("start", "stop", "restart", "update"):
                await c.dispatch(action, "alpha", self_slug=SELF_SLUG)
            await c.restart_self(expected_slug=SELF_SLUG)

        run(body())
        table = {(spec.method, spec.template) for spec in sa.ROUTES.values()}
        for request in fake.requests:
            self.assertIn((request.method, request.template), table)
            self.assertEqual(sa.ROUTES[request.route_key].template, request.template)
            for value in request.values:
                self.assertRegex(value, r"\A[a-z0-9][a-z0-9_-]*\Z")
        self.assertEqual(len(fake.requests), 10)

    def test_unknown_action_is_refused_before_any_request(self):
        fake = FakeTransport()
        for action in ("reload", "uninstall", "rebuild", "options", "self_restart", "", None):
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).dispatch(action, "alpha", self_slug=SELF_SLUG))
            self.assertEqual(caught.exception.code, "invalid_request")
        self.assertEqual(fake.requests, [])

    def test_unsafe_slug_is_refused_before_any_request(self):
        fake = FakeTransport()
        for slug in ("../core", "a/b", "alpha%2fbeta", "Alpha", "", "a" * 200, 7, None, "a.b"):
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).dispatch("restart", slug, self_slug=SELF_SLUG))
            self.assertEqual(caught.exception.code, "invalid_request")
            with self.assertRaises(sa.SupervisorAddonError):
                run(client(fake).addon_info(slug))
        self.assertEqual(fake.requests, [])

    def test_update_body_is_exact(self):
        fake = FakeTransport(lambda request: (200, ok({})))
        run(client(fake).dispatch("update", "alpha", self_slug=SELF_SLUG))
        self.assertEqual(fake.requests[0].body, {"backup": False, "background": False})
        self.assertEqual(fake.requests[0].timeout_seconds, sa.UPDATE_TIMEOUT_SECONDS)
        for action in ("start", "stop", "restart"):
            fake = FakeTransport(lambda request: (200, ok({})))
            run(client(fake).dispatch(action, "alpha", self_slug=SELF_SLUG))
            self.assertIsNone(fake.requests[0].body)
            self.assertEqual(fake.requests[0].timeout_seconds, sa.ACTION_TIMEOUT_SECONDS)


class ProjectionTests(unittest.TestCase):
    def test_options_never_pass_and_are_named_as_withheld(self):
        info = addon("alpha", options={"password": SECRET}, schema=[{"name": "password"}],
                     network={"80/tcp": 8080})
        fake = FakeTransport(lambda request: (200, ok(info)))
        result = run(client(fake).addon_info("alpha"))
        rendered = json.dumps({**result.record.as_dict(), **result.withheld.as_dict()})
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("8080", rendered)
        self.assertIn("options", result.withheld.names)
        self.assertIn("schema", result.withheld.names)
        self.assertIn("network", result.withheld.names)
        self.assertEqual(
            set(result.record.as_dict()),
            {"slug", "name", "description", "repository", "state", "installed",
             "installed_version", "latest_version", "version_relation", "update_available"},
        )

    def test_withheld_names_are_bounded_with_an_overflow_count(self):
        extra = {f"field_{index:03d}": index for index in range(40)}
        extra["Bad Key!"] = 1
        fake = FakeTransport(lambda request: (200, ok({"addons": [addon("alpha", **extra)]})))
        listing = run(client(fake).list_addons())
        self.assertEqual(len(listing.withheld.names), sa.MAX_WITHHELD_NAMES)
        self.assertEqual(listing.withheld.names, tuple(sorted(extra)[1:33]))
        # 40 named + "update_available"-free extras: 8 names past the cap and
        # one key that is not a safe name.
        self.assertEqual(listing.withheld.overflow, 8 + 1)
        self.assertNotIn("Bad Key!", json.dumps(listing.withheld.as_dict()))

    def test_version_relation_table(self):
        cases = [
            ("1.0.0", "1.0.1", "newer_available"),
            ("1.0.1", "1.0.1", "equal"),
            ("1.0", "1.0.0", "equal"),
            ("v2.0.0", "2.0.0", "equal"),
            ("1.10.0", "1.9.0", "store_older"),
            ("2024.12.1", "2025.1.0", "newer_available"),
            ("1.0.0-beta", "1.0.0", "not_comparable"),
            ("dev", "1.0.0", "not_comparable"),
            ("1.0.0", "latest", "not_comparable"),
            ("1.0.0", None, "unknown"),
            (None, "1.0.0", "unknown"),
            (None, None, "unknown"),
            ("dev", "dev", "equal"),
        ]
        for installed, latest, expected in cases:
            with self.subTest(installed=installed, latest=latest):
                self.assertEqual(sa.version_relation(installed, latest), expected)
                self.assertIn(expected, sa.VERSION_RELATIONS)

    def test_update_available_only_with_both_versions_and_the_relation(self):
        items = [
            addon("alpha", version="1.0.0", latest="1.1.0"),
            addon("beta", version="1.0.0", latest=None, update_available=True),
            {**addon("gamma"), "version": None, "update_available": True},
        ]
        fake = FakeTransport(lambda request: (200, ok({"addons": items})))
        listing = run(client(fake).list_addons())
        by_slug = {record.slug: record.as_dict() for record in listing.addons}
        self.assertEqual(by_slug["alpha"]["update_available"], True)
        self.assertEqual(by_slug["alpha"]["version_relation"], "newer_available")
        self.assertEqual(by_slug["alpha"]["installed_version"], "1.0.0")
        self.assertEqual(by_slug["alpha"]["latest_version"], "1.1.0")
        self.assertNotIn("update_available", by_slug["beta"])
        self.assertEqual(by_slug["beta"]["version_relation"], "unknown")
        self.assertNotIn("update_available", by_slug["gamma"])

    def test_unknown_state_is_unknown_and_bad_text_is_withheld(self):
        item = addon("alpha", state="rebooting")
        item["name"] = "bad\x00name"
        fake = FakeTransport(lambda request: (200, ok(item)))
        result = run(client(fake).addon_info("alpha"))
        self.assertEqual(result.record.state, "unknown")
        self.assertIsNone(result.record.name)
        self.assertIn("name", result.withheld.names)

    def test_info_for_another_slug_is_invalid(self):
        fake = FakeTransport(lambda request: (200, ok(addon("beta"))))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).addon_info("alpha"))
        self.assertEqual(caught.exception.code, "invalid_response")

    def test_strict_json(self):
        bodies = [
            b'{"result":"ok","result":"ok","data":{}}',
            b'{"result":"ok","data":{"addons":[{"slug":"a","version":NaN}]}}',
            b'{"result":"ok","data":{"addons":[{"slug":"a","x":1e999}]}}',
            b"\xff",
            b'{"result":"ok","data":[]}',
            b'{"result":"error","data":{}}',
        ]
        for body in bodies:
            fake = FakeTransport(lambda request, body=body: (200, body))
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).list_addons())
            self.assertEqual(caught.exception.code, "invalid_response")

    def test_duplicate_slugs_and_too_many_addons_are_refused(self):
        fake = FakeTransport(lambda request: (200, ok({"addons": [addon("a"), addon("a")]})))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).list_addons())
        self.assertEqual(caught.exception.code, "invalid_response")
        many = [addon(f"a{index}") for index in range(sa.MAX_ADDONS + 1)]
        fake = FakeTransport(lambda request: (200, ok({"addons": many})))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).list_addons())
        self.assertEqual(caught.exception.code, "bounded_output_exceeded")

    def test_stats_allowlist_and_number_rules(self):
        stats = {"cpu_percent": 2.5, "memory_usage": 10, "memory_limit": True,
                 "memory_percent": -1, "network_rx": 99, "blk_read": 5}
        fake = FakeTransport(lambda request: (200, ok(stats)))
        result = run(client(fake).addon_stats("alpha"))
        self.assertEqual(result, {"cpu_percent": 2.5, "memory_usage": 10.0,
                                  "memory_limit": None, "memory_percent": None})


class BoundTests(unittest.TestCase):
    def test_byte_cap(self):
        cap = sa.ROUTES["list"].max_bytes
        body = ok({"addons": [addon("alpha", description="x" * 100)]})
        padded = body[:-2] + b" " * (cap + 1 - len(body)) + body[-2:]
        self.assertGreater(len(padded), cap)
        fake = FakeTransport(lambda request: (200, padded))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).list_addons())
        self.assertEqual(caught.exception.code, "bounded_output_exceeded")
        exact = body[:-2] + b" " * (cap - len(body)) + body[-2:]
        self.assertEqual(len(exact), cap)
        fake = FakeTransport(lambda request: (200, exact))
        self.assertEqual(len(run(client(fake).list_addons()).addons), 1)

    def test_stats_fan_out_is_capped_and_bounded(self):
        started = [f"addon{index:02d}" for index in range(40)]
        state = {"in_flight": 0, "peak": 0}

        async def handler(request):
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            state["in_flight"] -= 1
            return 200, ok({"cpu_percent": 1.0})

        fake = FakeTransport(handler)
        result = run(client(fake).collect_stats(started))
        self.assertEqual(len(fake.requests), sa.STATS_STARTED_CAP)
        self.assertLessEqual(state["peak"], sa.STATS_CONCURRENCY)
        self.assertEqual(state["peak"], sa.STATS_CONCURRENCY)
        self.assertEqual(result.withheld, tuple(started[32:]))
        self.assertEqual(set(result.stats), set(started[:32]))
        self.assertEqual(result.unavailable, ())

    def test_stats_do_not_block_the_event_loop(self):
        release = None

        async def handler(request):
            await release.wait()
            return 200, ok({"cpu_percent": 1.0})

        async def body():
            nonlocal release
            release = asyncio.Event()
            fake = FakeTransport(handler)
            stats = asyncio.ensure_future(client(fake).collect_stats(["alpha", "beta"]))
            # Another coroutine completes while every stats request is held.
            other = await asyncio.wait_for(asyncio.sleep(0, result="served"), timeout=5)
            self.assertFalse(stats.done())
            release.set()
            return other, await stats

        other, result = run(body())
        self.assertEqual(other, "served")
        self.assertEqual(set(result.stats), {"alpha", "beta"})

    def test_stats_failures_and_budget_name_the_unavailable_slugs(self):
        async def handler(request):
            slug = request.values[0]
            if slug == "broken":
                return 500, b"{}"
            if slug == "slow":
                await asyncio.Event().wait()
            return 200, ok({"cpu_percent": 1.0})

        fake = FakeTransport(handler)
        result = run(client(fake, stats_call_budget_seconds=1.0).collect_stats(
            ["good", "broken", "slow"]))
        self.assertEqual(set(result.stats), {"good"})
        self.assertEqual(set(result.unavailable), {"broken", "slow"})


class StatusMappingTests(unittest.TestCase):
    def read_code(self, status, body=b"404: Not Found", slug="alpha"):
        fake = FakeTransport(lambda request: (status, body))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).addon_info(slug))
        return caught.exception

    def post_error(self, status, body=b"404: Not Found"):
        fake = FakeTransport(lambda request: (status, body))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).dispatch("restart", "alpha", self_slug=SELF_SLUG))
        self.assertEqual(len(fake.requests), 1)
        return caught.exception

    def test_read_statuses(self):
        self.assertEqual(self.read_code(404).code, "capability_unavailable")
        self.assertEqual(self.read_code(405).code, "capability_unavailable")
        self.assertEqual(self.read_code(404, error_envelope()).code, "addon_not_found")
        self.assertEqual(self.read_code(401).code, "permission_failure")
        self.assertEqual(self.read_code(403).code, "permission_failure")
        self.assertEqual(self.read_code(400, error_envelope()).code, "operation_rejected")
        self.assertEqual(self.read_code(500).code, "supervisor_unavailable")
        self.assertEqual(self.read_code(502).code, "supervisor_unavailable")

    def test_route_404_on_unslugged_read_is_capability_unavailable(self):
        fake = FakeTransport(lambda request: (404, error_envelope()))
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).list_addons())
        self.assertEqual(caught.exception.code, "capability_unavailable")
        self.assertEqual(len(fake.requests), 1)

    def test_post_statuses(self):
        self.assertEqual(self.post_error(404).code, "capability_unavailable")
        self.assertEqual(self.post_error(405).code, "capability_unavailable")
        self.assertEqual(self.post_error(404, error_envelope()).code, "addon_not_found")
        self.assertEqual(self.post_error(401).code, "permission_failure")
        self.assertEqual(self.post_error(400, error_envelope()).code, "operation_rejected")
        self.assertEqual(self.post_error(500).code, "indeterminate_dispatch")
        self.assertEqual(self.post_error(200, b"not json").code, "indeterminate_dispatch")
        self.assertEqual(self.post_error(200, error_envelope()).code, "indeterminate_dispatch")
        for error in (self.post_error(500), self.post_error(400)):
            self.assertTrue(error.dispatched)
            self.assertTrue(error.response_received)

    def test_read_transport_failure_is_supervisor_unavailable(self):
        def handler(request):
            raise sa.TransportFailure(sent=True, timeout=True)

        fake = FakeTransport(handler)
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(client(fake).list_addons())
        self.assertEqual(caught.exception.code, "supervisor_unavailable")
        self.assertEqual(len(fake.requests), 1)


class DispatchTests(unittest.TestCase):
    def test_one_dispatch_never_retried(self):
        for failure in (sa.TransportFailure(sent=True), sa.TransportFailure(sent=True, timeout=True),
                        asyncio.TimeoutError(), OSError("synthetic")):
            def handler(request, failure=failure):
                raise failure

            fake = FakeTransport(handler)
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).dispatch("restart", "alpha", self_slug=SELF_SLUG))
            self.assertEqual(caught.exception.code, "indeterminate_dispatch")
            self.assertTrue(caught.exception.dispatched)
            self.assertEqual(len(fake.requests), 1)

    def test_a_failure_past_the_boundary_is_never_reported_unsent(self):
        # A1-02: once before_dispatch and mark_provider_send have run, an
        # unconnected failure or a late transport refusal is indeterminate.
        for failure in (
            sa.TransportFailure(sent=False),
            sa.SupervisorAddonError("permission_failure"),
            sa.SupervisorAddonError("capability_unavailable"),
        ):
            with self.subTest(failure=repr(failure)):
                def handler(request, failure=failure):
                    raise failure

                fake = FakeTransport(handler)
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    run(client(fake).dispatch("stop", "alpha", self_slug=SELF_SLUG))
                self.assertEqual(caught.exception.code, "indeterminate_dispatch")
                self.assertTrue(caught.exception.dispatched)
                self.assertEqual(len(fake.requests), 1)

    def test_a_precheck_refusal_runs_before_intent_and_the_send_marker(self):
        # A1-02: every transport refusal that needs no connection happens
        # before the caller records a dispatch.
        for code in ("permission_failure", "capability_unavailable", "invalid_request",
                     "self_target_refused"):
            for post in ("dispatch", "restart_self", "set_addon_options"):
                with self.subTest(code=code, post=post):
                    fake = FakeTransport(lambda request: (200, ok({})))
                    fake.precheck_failure = sa.SupervisorAddonError(code)

                    def hook(fake=fake):
                        fake.events.append("before_dispatch")

                    async def body(fake=fake, hook=hook, post=post):
                        c = client(fake)
                        with observe_provider_send(
                            lambda: fake.events.append("mark_provider_send")
                        ):
                            if post == "dispatch":
                                await c.dispatch("restart", "alpha", self_slug=SELF_SLUG,
                                                 before_dispatch=hook)
                            elif post == "restart_self":
                                await c.restart_self(expected_slug=SELF_SLUG,
                                                     before_dispatch=hook)
                            else:
                                await c.set_addon_options("alpha", {"verbose": True},
                                                          self_slug=SELF_SLUG,
                                                          before_dispatch=hook)

                    with self.assertRaises(sa.SupervisorAddonError) as caught:
                        run(body())
                    self.assertEqual(caught.exception.code, code)
                    self.assertFalse(caught.exception.dispatched)
                    self.assertEqual(len(fake.events), 1)
                    self.assertTrue(fake.events[0].startswith("precheck:POST:"))
                    self.assertEqual(fake.requests, [])

    def test_a_transport_without_precheck_cannot_post(self):
        class Bare:
            def __init__(self):
                self.requests = []

            async def __call__(self, request):
                self.requests.append(request)
                return 200, ok({})

        bare = Bare()
        intents, marks = [], []

        async def body():
            with observe_provider_send(lambda: marks.append(1)):
                await client(bare).dispatch("start", "alpha", self_slug=SELF_SLUG,
                                            before_dispatch=lambda: intents.append(1))

        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(body())
        self.assertEqual(caught.exception.code, "capability_unavailable")
        self.assertFalse(caught.exception.dispatched)
        self.assertEqual((bare.requests, intents, marks), ([], [], []))

    def test_send_marker_precedes_the_post(self):
        fake = FakeTransport(lambda request: (200, ok({})))

        async def body():
            with observe_provider_send(lambda: fake.events.append("mark_provider_send")):
                await client(fake).dispatch("start", "alpha", self_slug=SELF_SLUG)

        run(body())
        self.assertEqual(
            fake.events,
            [
                "precheck:POST:/addons/{}/start",
                "mark_provider_send",
                "request:POST:/addons/{}/start",
            ],
        )

    def test_before_dispatch_runs_after_every_check_and_before_the_send(self):
        for is_async in (False, True):
            fake = FakeTransport(lambda request: (200, ok({})))

            def sync_hook(fake=fake):
                fake.events.append("before_dispatch")

            async def async_hook(fake=fake):
                fake.events.append("before_dispatch")

            hook = async_hook if is_async else sync_hook

            async def body(fake=fake, hook=hook):
                with observe_provider_send(lambda: fake.events.append("mark_provider_send")):
                    await client(fake).dispatch(
                        "stop", "alpha", self_slug=SELF_SLUG, before_dispatch=hook
                    )
                    await client(fake).restart_self(
                        expected_slug=SELF_SLUG, before_dispatch=hook
                    )

            run(body())
            self.assertEqual(
                fake.events,
                [
                    "precheck:POST:/addons/{}/stop",
                    "before_dispatch",
                    "mark_provider_send",
                    "request:POST:/addons/{}/stop",
                    "precheck:POST:/addons/self/restart",
                    "before_dispatch",
                    "mark_provider_send",
                    "request:POST:/addons/self/restart",
                ],
            )

    def test_before_dispatch_failure_sends_nothing(self):
        fake = FakeTransport(lambda request: (200, ok({})))
        marks = []

        def hook():
            raise RuntimeError("synthetic intent write failed")

        async def body():
            with observe_provider_send(lambda: marks.append(1)):
                await client(fake).dispatch(
                    "restart", "alpha", self_slug=SELF_SLUG, before_dispatch=hook
                )

        with self.assertRaises(RuntimeError):
            run(body())
        self.assertEqual((fake.requests, marks), ([], []))

    def test_refused_dispatch_never_calls_before_dispatch(self):
        fake = FakeTransport()
        calls = []
        with self.assertRaises(sa.SupervisorAddonError):
            run(client(fake).dispatch(
                "start", SELF_SLUG, self_slug=SELF_SLUG,
                before_dispatch=lambda: calls.append(1),
            ))
        self.assertEqual((fake.requests, calls), ([], []))

    def test_reads_do_not_mark_a_send(self):
        fake = FakeTransport(lambda request: (200, ok(addon("alpha"))))
        marks = []

        async def body():
            with observe_provider_send(lambda: marks.append(1)):
                await client(fake).addon_info("alpha")

        run(body())
        self.assertEqual(marks, [])

    def test_accepted_dispatch_carries_code_owned_evidence(self):
        fake = FakeTransport(lambda request: (200, ok({})))
        result = run(client(fake).dispatch("update", "alpha", self_slug=SELF_SLUG))
        self.assertEqual(result.slug, "alpha")
        self.assertEqual(result.action, "update")
        self.assertEqual(len(result.response_evidence_hash), 64)
        self.assertEqual(result.evidence["provider"], sa.PROVIDER_ID)
        self.assertEqual(result.evidence["provider_operation"], "supervisor_rest_addon_update")
        self.assertEqual(result.evidence["fallback"], "none")
        self.assertIs(result.evidence["fallback_occurred"], False)


class SelfGuardTests(unittest.TestCase):
    def test_self_slug_is_refused_for_every_slug_action(self):
        fake = FakeTransport()
        for action in ("start", "stop", "update", "restart"):
            for slug in (SELF_SLUG, "self", "SELF", "Self"):
                with self.subTest(action=action, slug=slug):
                    with self.assertRaises(sa.SupervisorAddonError) as caught:
                        run(client(fake).dispatch(action, slug, self_slug=SELF_SLUG))
                    self.assertEqual(caught.exception.code, "self_target_refused")
        self.assertEqual(fake.requests, [])

    def test_literal_self_is_refused_on_slug_reads(self):
        fake = FakeTransport()
        for slug in ("self", "SELF"):
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).addon_info(slug))
            self.assertEqual(caught.exception.code, "self_target_refused")
        self.assertEqual(fake.requests, [])

    def test_unknown_self_identity_fails_closed(self):
        fake = FakeTransport()
        for self_slug in (None, "", "../x", 5):
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).dispatch("start", "alpha", self_slug=self_slug))
            self.assertEqual(caught.exception.code, "self_identity_unavailable")
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).restart_self(expected_slug=self_slug))
            self.assertEqual(caught.exception.code, "self_identity_unavailable")
        self.assertEqual(fake.requests, [])

    def test_self_restart_uses_only_the_caller_relative_route(self):
        fake = FakeTransport(lambda request: (200, ok({})))
        result = run(client(fake).restart_self(expected_slug=SELF_SLUG))
        self.assertEqual(
            [(r.method, r.template, r.values) for r in fake.requests],
            [("POST", "/addons/self/restart", ())],
        )
        self.assertEqual(result.slug, SELF_SLUG)
        self.assertEqual(result.evidence["provider_operation"], "supervisor_rest_addon_self_restart")

    def test_self_info_failure_is_self_identity_unavailable(self):
        for status, body in ((500, b""), (200, b"{}"), (404, b"")):
            fake = FakeTransport(lambda request, s=status, b=body: (s, b))
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(client(fake).self_info())
            self.assertEqual(caught.exception.code, "self_identity_unavailable")


class RealTransportTests(unittest.TestCase):
    def test_request_not_in_the_table_is_refused_before_the_token_is_read(self):
        reads = []
        transport = sa.SupervisorRestTransport(token_source=lambda: reads.append(1) or "synthetic")
        forged = sa.AddonRequest("restart", "POST", "/addons/{}/uninstall", ("alpha",), None, 1.0, 10)
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(transport(forged))
        self.assertEqual(caught.exception.code, "invalid_request")
        method_swap = sa.AddonRequest("restart", "GET", "/addons/{}/restart", ("alpha",), None, 1.0, 10)
        with self.assertRaises(sa.SupervisorAddonError):
            run(transport(method_swap))
        unknown = sa.AddonRequest("rebuild", "POST", "/addons/{}/rebuild", ("alpha",), None, 1.0, 10)
        with self.assertRaises(sa.SupervisorAddonError):
            run(transport(unknown))
        self.assertEqual(reads, [])

    def test_route_the_path_registry_refuses_is_capability_unavailable_and_unsent(self):
        from unittest import mock
        from ha_mcp_engineering.clients.paths import UnsafeRequestPathError

        reads = []
        transport = sa.SupervisorRestTransport(token_source=lambda: reads.append(1) or "synthetic")
        request = sa.AddonRequest("list", "GET", "/addons", (), None, 1.0, sa.ROUTES["list"].max_bytes)

        def refuse(*_args, **_kwargs):
            raise UnsafeRequestPathError("unregistered_route")

        with mock.patch.object(sa, "rest_path", refuse):
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(transport(request))
        self.assertEqual(caught.exception.code, "capability_unavailable")
        self.assertFalse(caught.exception.dispatched)
        self.assertEqual(reads, [])

    def test_precheck_refuses_what_the_call_would_before_a_connection(self):
        # A1-02: the real transport's precheck is the same check as the call.
        from unittest import mock
        from ha_mcp_engineering.clients.paths import UnsafeRequestPathError

        restart = sa.AddonRequest(
            "restart", "POST", "/addons/{}/restart", ("alpha",), None, 1.0,
            sa.ROUTES["restart"].max_bytes)
        cases = (
            ("forged", lambda: "synthetic",
             sa.AddonRequest("restart", "POST", "/addons/{}/uninstall", ("alpha",), None, 1.0, 10),
             None, "invalid_request"),
            ("self", lambda: "synthetic",
             sa.AddonRequest("restart", "POST", "/addons/{}/restart", ("SELF",), None, 1.0, 10),
             None, "self_target_refused"),
            ("registry", lambda: "synthetic", restart, UnsafeRequestPathError, "capability_unavailable"),
            ("token", lambda: "", restart, None, "permission_failure"),
        )
        for name, token, request, path_error, code in cases:
            with self.subTest(case=name):
                transport = sa.SupervisorRestTransport(token_source=token)

                def refuse(*_args, path_error=path_error, **_kwargs):
                    raise path_error("unregistered_route")

                with mock.patch.object(sa.aiohttp, "ClientSession") as session:
                    if path_error is None:
                        with self.assertRaises(sa.SupervisorAddonError) as caught:
                            transport.precheck(request)
                    else:
                        with mock.patch.object(sa, "rest_path", refuse):
                            with self.assertRaises(sa.SupervisorAddonError) as caught:
                                transport.precheck(request)
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(caught.exception.dispatched)
                session.assert_not_called()
        sa.SupervisorRestTransport(token_source=lambda: "synthetic").precheck(restart)

    def test_missing_token_is_refused_before_a_session(self):
        transport = sa.SupervisorRestTransport(token_source=lambda: "")
        request = sa.AddonRequest(
            "self_info", "GET", "/addons/self/info", (), None, 1.0, sa.ROUTES["self_info"].max_bytes)
        with self.assertRaises(sa.SupervisorAddonError) as caught:
            run(transport(request))
        self.assertEqual(caught.exception.code, "permission_failure")

    def test_provider_evidence_vocabulary_is_closed(self):
        with self.assertRaises(ValueError):
            sa.provider_evidence("uninstall")


if __name__ == "__main__":
    unittest.main()
