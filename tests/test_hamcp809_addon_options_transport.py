"""HAMCP-809 (A2 g, h): the Supervisor options transport (O4b, T13, T22).

Synthetic Supervisor fixtures only. The options read is one raw ``info``
GET; the planning validate call posts the bare candidate and is never a
provider send; the options write is exactly one POST of ``{"options": ...}``.
No Supervisor text, request body or refused value reaches an exception.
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

from ha_mcp_engineering.clients.paths import (  # noqa: E402
    UnsafeRequestPathError,
    request_url,
    rest_path,
)
from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.request_context import observe_provider_send  # noqa: E402


SELF_SLUG = "abcd1234_engineering_synthetic"
SLUG = "local_example"
SENTINEL = "synthetic-hamcp809-transport-sentinel"


def ok(data) -> bytes:
    return json.dumps({"result": "ok", "data": data}).encode()


def error_envelope() -> bytes:
    return json.dumps({"result": "error", "message": SENTINEL}).encode()


def info(slug=SLUG, **extra) -> dict:
    item = {
        "slug": slug,
        "name": "Synthetic add-on",
        "repository": "local",
        "state": "started",
        "version": "1.0.0",
        "version_latest": "1.0.0",
        "options": {"verbose": False, "token": SENTINEL},
        "schema": [{"name": "verbose", "type": "boolean"}],
    }
    item.update(extra)
    return item


class FakeTransport:
    def __init__(self, handler):
        self.requests: list[sa.AddonRequest] = []
        self.handler = handler

    def precheck(self, request):
        pass

    async def __call__(self, request):
        self.requests.append(request)
        result = self.handler(request)
        if isinstance(result, BaseException):
            raise result
        return result


def run(coro):
    return asyncio.run(coro)


def client(handler) -> tuple[sa.SupervisorAddonClient, FakeTransport]:
    fake = FakeTransport(handler)
    return sa.SupervisorAddonClient(transport=fake), fake


def assert_no_sentinel(test, error):
    test.assertNotIn(SENTINEL, str(error))
    test.assertNotIn(SENTINEL, repr(error))
    test.assertNotIn(SENTINEL, repr(vars(error)))


class OptionsRouteTests(unittest.TestCase):
    def test_options_routes_are_post_only_and_registered(self):
        for key, template in (
            ("options", "/addons/{}/options"),
            ("options_validate", "/addons/{}/options/validate"),
        ):
            with self.subTest(key=key):
                spec = sa.ROUTES[key]
                self.assertEqual((spec.method, spec.template, spec.slug_bound), ("POST", template, True))
                self.assertEqual(spec.max_bytes, 64 * 1024)
                route = rest_path(template, SLUG)
                request_url("http://supervisor", route, "POST")
                for method in ("GET", "DELETE", "PUT", None):
                    with self.assertRaises(UnsafeRequestPathError):
                        request_url("http://supervisor", route, method)

    def test_an_unregistered_options_neighbour_is_refused(self):
        for template in ("/addons/{}/security", "/addons/{}/options/config", "/addons/{}/rebuild"):
            with self.subTest(template=template):
                with self.assertRaises(UnsafeRequestPathError):
                    rest_path(template, SLUG)

    def test_the_real_transport_refuses_self_on_the_options_routes(self):
        for key in ("options", "options_validate"):
            spec = sa.ROUTES[key]
            reads = []
            transport = sa.SupervisorRestTransport(token_source=lambda: reads.append(1) or "synthetic")
            request = sa.AddonRequest(key, "POST", spec.template, ("self",), {}, 1.0, spec.max_bytes)
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(transport(request))
            self.assertEqual(caught.exception.code, "self_target_refused")
            self.assertEqual(reads, [])


class OptionsSnapshotTests(unittest.TestCase):
    def test_snapshot_carries_the_raw_options_and_schema_out_of_repr(self):
        c, fake = client(lambda request: (200, ok(info())))
        snapshot = run(c.options_snapshot(SLUG))
        self.assertEqual(snapshot.options, {"verbose": False, "token": SENTINEL})
        self.assertEqual(snapshot.schema, [{"name": "verbose", "type": "boolean"}])
        self.assertEqual(snapshot.version, "1.0.0")
        self.assertNotIn(SENTINEL, repr(snapshot))
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(fake.requests[0].route_key, "info")
        self.assertEqual(fake.requests[0].timeout_seconds, sa.OPTIONS_INFO_TIMEOUT_SECONDS)

    def test_a_missing_schema_is_none(self):
        c, _fake = client(lambda request: (200, ok(info(schema=None))))
        self.assertIsNone(run(c.options_snapshot(SLUG)).schema)

    def test_wrong_slug_or_shape_is_invalid(self):
        for name, data in (
            ("other_slug", info(slug="other_example")),
            ("options_list", info(options=[SENTINEL])),
            ("options_missing", {k: v for k, v in info().items() if k != "options"}),
            ("schema_dict", info(schema={"verbose": "bool"})),
            ("schema_false", info(schema=False)),
        ):
            with self.subTest(case=name):
                c, _fake = client(lambda request, data=data: (200, ok(data)))
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    run(c.options_snapshot(SLUG))
                self.assertEqual(caught.exception.code, "invalid_response")
                assert_no_sentinel(self, caught.exception)

    def test_role_probe_admits_only_manager_and_admin(self):
        for role, allowed in (
            ("manager", True), ("admin", True), ("homeassistant", False),
            ("default", False), ("backup", False), (None, False), (7, False),
        ):
            with self.subTest(role=role):
                c, fake = client(lambda request, role=role: (200, ok({"slug": SELF_SLUG, "hassio_role": role})))
                self.assertIs(run(c.options_role_allowed()), allowed)
                self.assertEqual([r.route_key for r in fake.requests], ["self_info"])


class ValidateTests(unittest.TestCase):
    def validate(self, answer, candidate=None):
        c, fake = client(lambda request: answer)
        sends = []
        with observe_provider_send(lambda: sends.append(1)):
            result = run(c.validate_options(SLUG, candidate or {"verbose": True}, self_slug=SELF_SLUG))
        self.assertEqual(sends, [])
        return result, fake

    def test_the_bare_candidate_is_posted_once_and_never_a_provider_send(self):
        candidate = {"verbose": True, "token": SENTINEL}
        result, fake = self.validate((200, ok({"valid": True, "pwned": False, "message": SENTINEL})), candidate)
        self.assertEqual(result, sa.OptionsValidation(True, False))
        self.assertEqual(len(fake.requests), 1)
        request = fake.requests[0]
        self.assertEqual((request.route_key, request.method), ("options_validate", "POST"))
        self.assertEqual(request.body, candidate)
        self.assertEqual(request.timeout_seconds, sa.VALIDATE_TIMEOUT_SECONDS)
        self.assertNotIn(SENTINEL, repr(result))

    def test_pwned_null_is_valid_input(self):
        result, _fake = self.validate((200, ok({"valid": False, "pwned": None})))
        self.assertEqual(result, sa.OptionsValidation(False, None))

    def test_a_malformed_answer_is_invalid(self):
        for name, data in (
            ("pwned_missing", {"valid": True}),
            ("pwned_string", {"valid": True, "pwned": "false"}),
            ("pwned_number", {"valid": True, "pwned": 0}),
            ("valid_missing", {"pwned": False}),
            ("valid_string", {"valid": "true", "pwned": False}),
        ):
            with self.subTest(case=name):
                c, _fake = client(lambda request, data=data: (200, ok(data)))
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    run(c.validate_options(SLUG, {"verbose": True}, self_slug=SELF_SLUG))
                self.assertEqual(caught.exception.code, "invalid_response")
        for raw in (b"{", b'{"result":"ok","data":{"valid":true,"pwned":NaN}}', error_envelope()):
            c, _fake = client(lambda request, raw=raw: (200, raw))
            with self.assertRaises(sa.SupervisorAddonError) as caught:
                run(c.validate_options(SLUG, {"verbose": True}, self_slug=SELF_SLUG))
            self.assertEqual(caught.exception.code, "invalid_response")
            assert_no_sentinel(self, caught.exception)

    def test_timeout_redirect_and_status_are_closed_codes(self):
        cases = (
            ("timeout", sa.TransportFailure(sent=True, timeout=True), "validate_timeout"),
            ("asyncio_timeout", asyncio.TimeoutError(), "validate_timeout"),
            ("transport", sa.TransportFailure(sent=True), "supervisor_unavailable"),
            ("redirect", (302, b""), "supervisor_unavailable"),
            ("forbidden", (403, error_envelope()), "permission_failure"),
            ("rejected", (400, error_envelope()), "operation_rejected"),
            ("server", (500, error_envelope()), "supervisor_unavailable"),
            ("oversize", (200, ok({"valid": True, "pwned": False, "x": "y" * 70000})), "bounded_output_exceeded"),
        )
        for name, answer, code in cases:
            with self.subTest(case=name):
                c, fake = client(lambda request, answer=answer: answer)
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    run(c.validate_options(SLUG, {"verbose": True}, self_slug=SELF_SLUG))
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(len(fake.requests), 1)
                assert_no_sentinel(self, caught.exception)

    def test_self_and_unknown_self_are_refused_before_a_request(self):
        for slug, self_slug, code in (
            (SELF_SLUG, SELF_SLUG, "self_target_refused"),
            (SLUG, None, "self_identity_unavailable"),
            ("self", SELF_SLUG, "self_target_refused"),
            ("Bad Slug", SELF_SLUG, "invalid_request"),
        ):
            with self.subTest(slug=slug, self_slug=self_slug):
                c, fake = client(lambda request: (200, ok({"valid": True, "pwned": False})))
                with self.assertRaises(sa.SupervisorAddonError) as caught:
                    run(c.validate_options(slug, {"verbose": True}, self_slug=self_slug))
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(fake.requests, [])


class SetOptionsTests(unittest.TestCase):
    def send(self, answer):
        c, fake = client(lambda request: answer)
        sends = []
        events = []
        with observe_provider_send(lambda: sends.append(1)):
            try:
                result = run(
                    c.set_addon_options(
                        SLUG,
                        {"verbose": True, "token": SENTINEL},
                        self_slug=SELF_SLUG,
                        before_dispatch=lambda: events.append("intent"),
                    )
                )
                error = None
            except sa.SupervisorAddonError as exc:
                result, error = None, exc
        return result, error, fake, sends, events

    def test_one_post_of_the_wrapped_body(self):
        result, error, fake, sends, events = self.send((200, ok({})))
        self.assertIsNone(error)
        self.assertEqual(len(fake.requests), 1)
        request = fake.requests[0]
        self.assertEqual((request.route_key, request.method), ("options", "POST"))
        self.assertEqual(request.body, {"options": {"verbose": True, "token": SENTINEL}})
        self.assertEqual(request.timeout_seconds, sa.OPTIONS_TIMEOUT_SECONDS)
        self.assertEqual((sends, events), ([1], ["intent"]))
        self.assertEqual(result.evidence["provider_operation"], "supervisor_rest_addon_set_addon_options")
        self.assertNotIn(SENTINEL, repr(result))

    def test_only_an_enveloped_4xx_is_a_definitive_refusal(self):
        cases = (
            ("rejected", (400, error_envelope()), "operation_rejected"),
            ("forbidden_envelope", (403, error_envelope()), "permission_failure"),
            ("rejected_bare", (400, b"bad"), "indeterminate_dispatch"),
            ("not_found_bare", (404, b"404: Not Found"), "indeterminate_dispatch"),
            ("redirect", (302, b""), "indeterminate_dispatch"),
            ("server", (500, error_envelope()), "indeterminate_dispatch"),
            ("not_ok", (200, error_envelope()), "indeterminate_dispatch"),
            ("malformed", (200, b"{"), "indeterminate_dispatch"),
            ("timeout", sa.TransportFailure(sent=True, timeout=True), "indeterminate_dispatch"),
        )
        for name, answer, code in cases:
            with self.subTest(case=name):
                _result, error, fake, sends, _events = self.send(answer)
                self.assertEqual(error.code, code)
                self.assertTrue(error.dispatched)
                self.assertEqual(len(fake.requests), 1)
                self.assertEqual(sends, [1])
                assert_no_sentinel(self, error)
        # A1-02: past the boundary an unconnected failure is not provable as unsent.
        _result, error, fake, sends, events = self.send(sa.TransportFailure(sent=False))
        self.assertEqual((error.code, error.dispatched), ("indeterminate_dispatch", True))
        self.assertEqual((len(fake.requests), sends, events), (1, [1], ["intent"]))

    def test_self_is_refused_before_intent_or_send(self):
        c, fake = client(lambda request: (200, ok({})))
        events = []
        for slug, self_slug in ((SELF_SLUG, SELF_SLUG), (SLUG, None), ("SELF", SELF_SLUG)):
            with self.assertRaises(sa.SupervisorAddonError):
                run(c.set_addon_options(slug, {"verbose": True}, self_slug=self_slug,
                                  before_dispatch=lambda: events.append("intent")))
        self.assertEqual((fake.requests, events), ([], []))


if __name__ == "__main__":
    unittest.main()
