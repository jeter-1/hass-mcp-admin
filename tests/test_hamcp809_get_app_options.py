"""HAMCP-809 (A2, A1 O2): ``include_options`` on the native ``ha_get_app``.

The opt-in options read of one installed add-on (design section 7, O2):

- T19: ``include_options`` is a strict bool, needs ``slug`` and is refused
  with a continuation offset, so a bulk options read is impossible; omitting
  it returns no options; the response stays within ``response_size_limit``;
- O9 and e9: Engineering's own add-on (``self`` in any case, its own slug, or
  an add-on that cannot be told apart from it) and every add-on whose logs
  Engineering withholds are refused before any options read; an unconfirmed
  self identity reads no options;
- T21: a role that cannot read options in full gives ``capability_unavailable``
  with no options read;
- O1 and O0b: only classified values are shown, a password-format value is
  withheld by path with its state and reason, and an over-bound value refuses
  the read; ``secret_set.redact_tree`` runs over the whole response.

Every add-on, slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.providers import supervisor_addons as sa  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import addons  # noqa: E402

from tests.test_hamcp809_addon_lifecycle import SELF  # noqa: E402
from tests.test_hamcp809_addon_options_gateway import (  # noqa: E402
    SECRET,
    SLUG,
    OptionsSupervisor,
    options_record,
)
from tests.test_hamcp809_get_app_native import ok  # noqa: E402


def setUpModule():
    # D124b: the native route's policy is out of 2.19; publish it again for
    # these pins of the dormant code (HAMCP-860).
    from tests.support.dormant_native_get_app import enable_dormant_native_get_app_for_module

    enable_dormant_native_get_app_for_module()


class InventorySupervisor(OptionsSupervisor):
    """Adds the add-on list read to the options fixture."""

    async def __call__(self, request):
        if request.route_key == "list":
            self.requests.append(request)
            self.events.append(f"{request.method}:{request.template}")
            return 200, ok({"addons": [copy.deepcopy(item) for item in self.addons.values()]})
        return await super().__call__(request)

    @property
    def routes(self) -> list[str]:
        return [request.route_key for request in self.requests]


class SwappedInfoSupervisor(InventorySupervisor):
    """Answers the options ``info`` read with another add-on's slug."""

    async def __call__(self, request):
        if request.route_key == "info":
            self.requests.append(request)
            return 200, ok({**self.addons[request.values[0]], "slug": "local_synthetic_other"})
        return await super().__call__(request)


def call(arguments, supervisor):
    telemetry, token = begin_request()
    try:
        factory = lambda: sa.SupervisorAddonClient(transport=supervisor)  # noqa: E731
        with mock.patch.object(addons, "_client_factory", factory):
            reply = asyncio.run(addons.ha_get_app(arguments))
    finally:
        end_request(token)
    return reply, json.loads(reply), telemetry


def read(supervisor=None, **arguments):
    supervisor = supervisor or InventorySupervisor()
    return call({"slug": SLUG, "include_options": True, **arguments}, supervisor)


class IncludeOptionsArgumentTests(unittest.TestCase):
    def assertRefused(self, arguments):
        supervisor = InventorySupervisor()
        reply, data, telemetry = call(arguments, supervisor)
        self.assertFalse(data["success"])
        self.assertEqual(data["error_code"], "invalid_request")
        self.assertEqual(telemetry.error_code, "invalid_request")
        self.assertEqual(supervisor.requests, [], "a refusal sends nothing")
        self.assertNotIn(SECRET, reply)

    def test_include_options_needs_one_slug_and_no_continuation(self):
        for arguments in (
            {"include_options": True},
            {"include_options": True, "slug": None},
            {"include_options": True, "limit": 1},
            {"include_options": True, "slug": SLUG, "offset": 1},
            {"include_options": True, "slug": SLUG, "offset": addons.MAX_OFFSET},
        ):
            with self.subTest(arguments=arguments):
                self.assertRefused(arguments)

    def test_include_options_is_a_strict_bool(self):
        for value in ("true", 1, 0, None, [], {}):
            with self.subTest(value=value):
                self.assertRefused({"slug": SLUG, "include_options": value})

    def test_omitting_or_declining_options_reads_no_options(self):
        for arguments in ({"slug": SLUG}, {"slug": SLUG, "include_options": False},
                          {"include_options": False}):
            with self.subTest(arguments=arguments):
                supervisor = InventorySupervisor()
                reply, data, _ = call(arguments, supervisor)
                self.assertTrue(data["success"], data)
                self.assertEqual(supervisor.routes, ["list"])
                self.assertNotIn("options", data["data"]["apps"][0])
                self.assertIn("options", data["data"]["fields_withheld"])
                self.assertNotIn(SECRET, reply)

    def test_the_schema_offers_include_options_and_the_audit_names_it(self):
        prop = addons.PUBLIC_SCHEMA["properties"]["include_options"]
        self.assertEqual(prop["type"], "boolean")
        self.assertFalse(prop["default"])
        self.assertIn("include_options", addons.DESCRIPTION)
        self.assertTrue(
            addons.audit_parameters({"slug": SLUG, "include_options": True})["include_options"]
        )


class OptionsReadTests(unittest.TestCase):
    def test_one_slug_read_shows_classified_options_only(self):
        supervisor = InventorySupervisor()
        reply, data, telemetry = read(supervisor)
        self.assertTrue(data["success"], data)
        self.assertEqual(supervisor.routes, ["list", "self_info", "info"])
        options = data["data"]["apps"][0]["options"]
        self.assertEqual(
            options["options_shown"],
            [{"path": ["log_level"], "value": "info"}, {"path": ["verbose"], "value": False}],
        )
        self.assertEqual(
            options["options_withheld"],
            [{"path": ["password"], "state": "set", "reason": "password_type"}],
        )
        self.assertTrue(options["schema_available"])
        self.assertTrue(options["effective_values"])
        self.assertEqual(options["classifier_version"], "addon-options-classifier-v1")
        self.assertFalse(options["truncated"])
        self.assertEqual(data["data"]["completeness"], "complete")
        self.assertEqual(data["metadata"]["completeness"], "complete")
        self.assertNotIn(SECRET, reply)
        self.assertEqual(telemetry.result_status, "success")
        self.assertFalse(any(request.method == "POST" for request in supervisor.requests))

    def test_a_schemaless_app_withholds_every_value(self):
        record = options_record()
        record["schema"] = None
        supervisor = InventorySupervisor({SLUG: record})
        reply, data, _ = read(supervisor)
        self.assertTrue(data["success"], data)
        options = data["data"]["apps"][0]["options"]
        self.assertEqual(options["options_shown"], [])
        self.assertFalse(options["schema_available"])
        self.assertNotIn(SECRET, reply)

    def test_redact_tree_runs_over_the_whole_options_response(self):
        seen = []

        def recording(value):
            seen.append(copy.deepcopy(value))
            return value

        with mock.patch.object(addons.secret_set, "redact_tree", side_effect=recording):
            _, data, _ = read()
        self.assertTrue(data["success"], data)
        self.assertEqual(len(seen), 1)
        self.assertIn("options", seen[0]["apps"][0])

    def test_a_redacted_value_does_not_reach_the_reply(self):
        marker = "[synthetic-redacted]"

        def redacting(value):
            return json.loads(json.dumps(value).replace('"info"', json.dumps(marker)))

        with mock.patch.object(addons.secret_set, "redact_tree", side_effect=redacting):
            reply, data, _ = read()
        self.assertIn(marker, reply)
        self.assertNotIn('"info"', reply)

    def test_the_response_stays_within_the_response_bound(self):
        schema = [{"name": f"field_{index:03d}", "type": "select",
                   "options": [f"choice_{index:03d}_" + "x" * 200]}
                  for index in range(190)]
        values = {f"field_{index:03d}": f"choice_{index:03d}_" + "x" * 200 for index in range(190)}
        record = options_record()
        record["schema"] = schema + [{"name": "password", "type": "string", "format": "password"}]
        record["options"] = {**values, "password": SECRET}
        supervisor = InventorySupervisor({SLUG: record})
        reply, data, telemetry = read(supervisor)
        self.assertTrue(data["success"], data)
        options = data["data"]["apps"][0]["options"]
        self.assertTrue(options["truncated"])
        self.assertGreater(options["options_shown_omitted"], 0)
        # A1-06: truncated options never claim a complete read.
        self.assertEqual(data["data"]["completeness"], "partial")
        self.assertEqual(data["metadata"]["completeness"], "partial")
        self.assertEqual(telemetry.result_status, "partial")
        self.assertLessEqual(len(reply.encode()), addons._response_limit())
        self.assertNotIn(SECRET, reply)

    def test_options_past_the_bounds_refuse_the_read(self):
        record = options_record()
        record["options"] = {**record["options"],
                             **{f"extra_{index:03d}": index for index in range(250)}}
        supervisor = InventorySupervisor({SLUG: record})
        reply, data, _ = read(supervisor)
        self.assertFalse(data["success"])
        self.assertEqual(data["error_code"], "options_bounds_exceeded")
        self.assertNotIn(SECRET, reply)

    def test_an_unknown_slug_reads_no_options(self):
        supervisor = InventorySupervisor()
        _, data, _ = read(supervisor, slug="local_synthetic_absent")
        self.assertEqual(data["error_code"], "addon_not_found")
        self.assertEqual(supervisor.routes, ["list"])


class OptionsTargetRefusalTests(unittest.TestCase):
    def assertTargetRefused(self, supervisor, slug, *, routes):
        reply, data, _ = read(supervisor, slug=slug)
        self.assertFalse(data["success"])
        self.assertEqual(data["error_code"], "target_refused")
        self.assertEqual(supervisor.routes, routes)
        self.assertNotIn(SECRET, reply)

    def test_self_in_any_case_is_refused_before_any_request(self):
        for slug in ("self", "SELF", "Self"):
            with self.subTest(slug=slug):
                self.assertTargetRefused(InventorySupervisor(), slug, routes=[])

    def test_withheld_log_slugs_are_refused_before_any_request(self):
        # e9: the ha-mcp app (any repository prefix or variant suffix).
        for slug in ("0a1b2c3d_ha_mcp", "0a1b2c3d_ha_mcp_webhook_proxy", "ha-mcp"):
            with self.subTest(slug=slug):
                supervisor = InventorySupervisor({slug: options_record(slug)})
                self.assertTargetRefused(supervisor, slug, routes=[])

    def test_engineering_own_slug_is_refused_before_its_options_are_read(self):
        supervisor = InventorySupervisor(
            {SLUG: options_record(), SELF.slug: options_record(SELF.slug)}
        )
        self.assertTargetRefused(supervisor, SELF.slug, routes=["list", "self_info"])

    def test_an_add_on_indistinguishable_from_engineering_is_refused(self):
        lookalike = options_record("local_synthetic_lookalike", version=SELF.version)
        lookalike.update(name=SELF.name, repository=SELF.repository)
        supervisor = InventorySupervisor({"local_synthetic_lookalike": lookalike})
        self.assertTargetRefused(
            supervisor, "local_synthetic_lookalike", routes=["list", "self_info"]
        )

    def test_an_unconfirmed_self_identity_reads_no_options(self):
        supervisor = InventorySupervisor()
        supervisor.self_record = None
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "self_identity_unavailable")
        self.assertEqual(supervisor.routes, ["list", "self_info"])
        self.assertNotIn(SECRET, reply)

    def test_a_role_without_full_options_access_is_capability_unavailable(self):
        # T21: role homeassistant would read ``options: {}``; never shown as empty.
        supervisor = InventorySupervisor(role="homeassistant")
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "capability_unavailable")
        self.assertEqual(supervisor.routes, ["list", "self_info"])
        self.assertNotIn("options_shown", reply)

    def test_an_info_answer_for_another_slug_is_refused(self):
        supervisor = SwappedInfoSupervisor()
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "invalid_response")
        self.assertEqual(supervisor.routes, ["list", "self_info", "info"])
        self.assertNotIn(SECRET, reply)


if __name__ == "__main__":
    unittest.main()
