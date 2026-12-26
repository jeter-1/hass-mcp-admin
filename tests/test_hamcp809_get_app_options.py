"""HAMCP-809 (A2, A1 O2): the dormant add-on options read.

HAMCP-860 A1 serves ``ha_get_app`` without ``include_options`` (the refusal is
pinned in test_hamcp860_native_app_inventory), so the options code has no
caller. It stays for the release that serves options, and these tests drive it
directly:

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
from dataclasses import replace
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


def dormant_read(supervisor, slug=SLUG, *, listed_as=None):
    """Drive the options code, which no tool calls (HAMCP-860 A1).

    Lists the add-ons, then runs ``_read_options`` and the ``options`` branch
    of ``_page_data`` for one of them, as the released caller would. Only the
    requests of the options read stay in ``supervisor.requests``. ``listed_as``
    renames the listed record, for a slug Supervisor never lists.
    """

    async def scenario():
        client = sa.SupervisorAddonClient(transport=supervisor)
        listing = await client.list_addons()
        supervisor.requests.clear()
        (record,) = [item for item in listing.addons if item.slug == slug]
        if listed_as is not None:
            record = replace(record, slug=listed_as)
        options = await addons._read_options(client, record)
        if type(options) is str:
            return {"success": False, "error_code": options}
        values = {"slug": slug, "include_stats": False, "offset": 0, "limit": 1}
        built = addons._page_data(
            [record], listing, values, 1, {}, sa.StatsCollection({}, (), ()),
            lambda _on_page: [], options,
        )
        if built is None:
            return {"success": False, "error_code": addons.INVALID_RESPONSE}
        data, redaction = built
        return {"success": True, "data": data, "redaction": redaction}

    telemetry, token = begin_request()
    try:
        result = asyncio.run(scenario())
    finally:
        end_request(token)
    return json.dumps(result), result, telemetry


def read(supervisor=None, slug=SLUG, **kwargs):
    return dormant_read(supervisor or InventorySupervisor(), slug, **kwargs)


class OptionsReadTests(unittest.TestCase):
    def test_one_slug_read_shows_classified_options_only(self):
        supervisor = InventorySupervisor()
        reply, data, _ = read(supervisor)
        self.assertTrue(data["success"], data)
        self.assertEqual(supervisor.routes, ["self_info", "info"])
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
        self.assertNotIn(SECRET, reply)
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
        reply, data, _ = read(supervisor)
        self.assertTrue(data["success"], data)
        options = data["data"]["apps"][0]["options"]
        self.assertTrue(options["truncated"])
        self.assertGreater(options["options_shown_omitted"], 0)
        # A1-06: truncated options never claim a complete read.
        self.assertEqual(data["data"]["completeness"], "partial")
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


class OptionsTargetRefusalTests(unittest.TestCase):
    def assertTargetRefused(self, supervisor, slug, *, routes, listed_as=None):
        reply, data, _ = read(supervisor, slug, listed_as=listed_as)
        self.assertFalse(data["success"])
        self.assertEqual(data["error_code"], "target_refused")
        self.assertEqual(supervisor.routes, routes)
        self.assertNotIn(SECRET, reply)

    def test_self_in_any_case_is_refused_before_any_request(self):
        for slug in ("self", "SELF", "Self"):
            with self.subTest(slug=slug):
                self.assertTargetRefused(
                    InventorySupervisor(), SLUG, routes=[], listed_as=slug
                )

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
        self.assertTargetRefused(supervisor, SELF.slug, routes=["self_info"])

    def test_an_add_on_indistinguishable_from_engineering_is_refused(self):
        lookalike = options_record("local_synthetic_lookalike", version=SELF.version)
        lookalike.update(name=SELF.name, repository=SELF.repository)
        supervisor = InventorySupervisor({"local_synthetic_lookalike": lookalike})
        self.assertTargetRefused(
            supervisor, "local_synthetic_lookalike", routes=["self_info"]
        )

    def test_an_unconfirmed_self_identity_reads_no_options(self):
        supervisor = InventorySupervisor()
        supervisor.self_record = None
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "self_identity_unavailable")
        self.assertEqual(supervisor.routes, ["self_info"])
        self.assertNotIn(SECRET, reply)

    def test_a_role_without_full_options_access_is_capability_unavailable(self):
        # T21: role homeassistant would read ``options: {}``; never shown as empty.
        supervisor = InventorySupervisor(role="homeassistant")
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "capability_unavailable")
        self.assertEqual(supervisor.routes, ["self_info"])
        self.assertNotIn("options_shown", reply)

    def test_an_info_answer_for_another_slug_is_refused(self):
        supervisor = SwappedInfoSupervisor()
        reply, data, _ = read(supervisor)
        self.assertEqual(data["error_code"], "invalid_response")
        self.assertEqual(supervisor.routes, ["self_info", "info"])
        self.assertNotIn(SECRET, reply)


if __name__ == "__main__":
    unittest.main()
