"""HAMCP-707: a reply says why it holds less than was asked, in words that are true.

2.16 acceptance found replies that were short or empty with no reason, or with
a reason that was no longer true:

* entity_dependency_analysis returned pages of 91 and 89 rows at limit 100 with
  ``clamped: false`` and no ``clamp_reason``: the reply budget had cut the page.
  Every pager that fits a page to the budget (dependency and impact, first
  page and continuation) now says ``clamp_reason: response_size_limit``, which
  outranks the limit clamps;
* a dependency coverage row said configuration access "is not available in
  this beta", and search_entities' routing justification said Standard HA MCP
  delegation is unavailable;
* get_history refused nine ids without the bound;
* get_automation_trace answered an unknown run with a generic Home Assistant
  API error instead of a typed not-found;
* get_system_health did not say its radio sections are withheld until 2.18;
* get_server_health's gateway emptied its per-tool lists, core_withheld_tools
  among them, without saying why or where they are.

Synthetic fixtures only; no Home Assistant is contacted.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from ha_mcp_engineering.capabilities import GATEWAY_DETAIL_FIELDS, build_capability_catalog  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.impact import service as impact_module  # noqa: E402
from ha_mcp_engineering.native_reads import service as native_service  # noqa: E402
from ha_mcp_engineering.providers.routing import DIRECT_HA_READ_POLICIES  # noqa: E402
from ha_mcp_engineering.providers.upstream_read_gateway import UpstreamReadGateway  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.trace_snapshots import runtime as runtime_module  # noqa: E402
from tests.support.trace_registry_lease import trace_request  # noqa: E402
from tests.test_hamcp601_d43_lookup_caps_relative_time import FixedClock, options  # noqa: E402
from tests.test_hamcp632_trace_automation_id_config_id import CONFIG_ID, FakeCore  # noqa: E402
from tests import test_beta58_ha_mcp_8_4_3_continuity as b58  # noqa: E402
from tests import test_hamcp666_analysis_page_cursor as hamcp666  # noqa: E402
from tests.test_hamcp666_analysis_page_cursor import dependency_service, impact_service  # noqa: E402
from test_hamcp591_native_system_health import HealthBase  # noqa: E402
from support.retired_2_21 import lift_last_retirements_for_module  # noqa: E402

G = ROOT / "hass_mcp_engineering_beta" / "ha_mcp_engineering"


def setUpModule():
    # HAMCP-897: this module checks the gateway class itself, which stays until H2.
    lift_last_retirements_for_module()


class PageClampReason(unittest.IsolatedAsyncioTestCase):
    """Every page of a walk says whether the budget cut it, and only then."""

    # HAMCP-666's walk, at the real 60,000-character limit; its tests stay there.
    walk = hamcp666.PageCursorTests.walk

    def assert_clamps(self, kind, pages, *, limit, detail_level):
        if kind == "impact":
            effective, limit_reason = impact_module._effective_limit(limit, detail_level)
        else:
            effective = min(limit, 100)
            limit_reason = "maximum_limit" if effective != limit else None
        offset, cut_pages = 0, 0
        for number, page in enumerate(pages):
            pagination = page["pagination"]
            window = min(effective, pagination["total"] - offset)
            cut = pagination["returned"] < window
            cut_pages += cut
            expected = ("response_size_limit" if cut else limit_reason)
            self.assertEqual(pagination["clamp_reason"], expected, (kind, number, pagination))
            self.assertIs(pagination["clamped"], cut or effective != limit, (kind, number, pagination))
            offset += pagination["returned"]
        self.assertEqual(offset, pages[-1]["pagination"]["total"])
        return cut_pages

    async def test_dependency_cut_pages_say_response_size_limit(self):
        # 300 large rows: the first page and the continuations are cut.
        pages = await self.walk("dependency", dependency_service(rows=300),
                                detail_level="standard", limit=100)
        self.assertGreater(len(pages), 2)
        self.assertGreaterEqual(self.assert_clamps("dependency", pages, limit=100, detail_level="standard"), 2)
        self.assertEqual(pages[0]["pagination"]["clamp_reason"], "response_size_limit")
        self.assertEqual(pages[1]["pagination"]["clamp_reason"], "response_size_limit")

    async def test_dependency_page_that_fits_is_not_clamped(self):
        pages = await self.walk("dependency", dependency_service(rows=5, pad=1),
                                detail_level="standard", limit=100)
        self.assertEqual(len(pages), 1)
        pagination = pages[0]["pagination"]
        self.assertEqual((pagination["clamped"], pagination["clamp_reason"]), (False, None))

    async def test_impact_cut_pages_say_response_size_limit(self):
        # First page and the snapshot continuation pages are both cut.
        pages = await self.walk("impact", impact_service(rows=120, pad=400),
                                detail_level="evidence", limit=20)
        self.assertGreater(len(pages), 2)
        self.assertGreaterEqual(self.assert_clamps("impact", pages, limit=20, detail_level="evidence"), 2)
        self.assertEqual(pages[0]["pagination"]["clamp_reason"], "response_size_limit")
        self.assertEqual(pages[1]["pagination"]["clamp_reason"], "response_size_limit")

    async def test_impact_budget_cut_outranks_the_detail_level_cap(self):
        pages = await self.walk("impact", impact_service(rows=120, pad=400),
                                detail_level="evidence", limit=100)
        self.assertEqual(pages[0]["pagination"]["clamp_reason"], "response_size_limit")
        self.assert_clamps("impact", pages, limit=100, detail_level="evidence")

    async def test_impact_page_that_fits_keeps_its_limit_reason(self):
        # The tool caps limit at 100, so the reachable limit clamp is the detail cap.
        pages = await self.walk("impact", impact_service(rows=3, pad=1),
                                detail_level="standard", limit=100)
        pagination = pages[0]["pagination"]
        self.assertEqual((pagination["clamped"], pagination["clamp_reason"]), (True, "detail_level_payload_cap"))
        pages = await self.walk("impact", impact_service(rows=3, pad=1),
                                detail_level="standard", limit=10)
        pagination = pages[0]["pagination"]
        self.assertEqual((pagination["clamped"], pagination["clamp_reason"]), (False, None))


class StaleWording(unittest.TestCase):
    def test_the_dependency_coverage_row_names_no_beta_limit(self):
        source = (G / "dependency" / "provider.py").read_text(encoding="utf-8")
        self.assertNotIn("not available in this beta", source)
        self.assertIn("The dependency index itself does not read {source_type} configuration", source)

    def test_no_direct_read_justification_says_delegation_is_unavailable(self):
        for tool, policy in DIRECT_HA_READ_POLICIES.items():
            with self.subTest(tool=tool):
                self.assertNotIn("delegation is unavailable", policy["justification"])
        self.assertEqual(
            DIRECT_HA_READ_POLICIES["search_entities"]["justification"],
            "Bounded entity discovery reads one read-only Home Assistant state inventory; "
            "no reviewed delegated provider supplies this search.")


class HistoryRefusalStatesTheBound(unittest.TestCase):
    def refused(self, **arguments):
        with patch.object(compatibility, "datetime", FixedClock):
            with self.assertRaises(Exception) as caught:
                compatibility._history_request("", 24, True, options(**arguments))
        return caught.exception.details

    def test_nine_ids_are_refused_with_the_bound_and_the_split(self):
        ids = [f"light.synthetic_{n}" for n in range(9)]
        self.assertEqual(self.refused(entity_ids=ids), {
            "field": "entity_ids", "reason": "count_out_of_range", "minimum": 1, "maximum": 8,
            "hint": "Pass at most 8 per call; split a longer list across calls."})

    def test_an_empty_list_states_the_same_bound(self):
        # The split hint is only for a list that is too long.
        self.assertEqual(self.refused(entity_ids=[]), {
            "field": "entity_ids", "reason": "count_out_of_range", "minimum": 1, "maximum": 8})

    def test_other_refusals_are_unchanged(self):
        self.assertEqual(self.refused(entity_ids="light.synthetic_1"),
                         {"field": "entity_ids", "reason": "not_a_list"})


class EveryCountRefusalStatesItsBound(unittest.TestCase):
    """The class: every count_out_of_range in the native reads states its true bound."""

    @staticmethod
    def details(call):
        try:
            call()
        except Exception as error:  # noqa: BLE001 - the refusal is the result under test
            return error.details
        raise AssertionError("not refused")

    def test_every_count_refusal_goes_through_the_one_helper(self):
        source = (G / "tools" / "compatibility.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('"count_out_of_range"'), 1)
        self.assertEqual(source.count("raise _count_refusal("), 5)

    def test_each_site_states_its_bound_and_hints_only_when_too_long(self):
        split = "Pass at most {} per call; split a longer list across calls."
        ids = [f"light.synthetic_{n}" for n in range(101)]
        keys = [f"key_{n}" for n in range(65)]
        for name, call, expected in (
                ("string list over", lambda: compatibility._string_list(keys, "fields"),
                 {"field": "fields", "minimum": 0, "maximum": 64, "hint": split.format(64)}),
                ("entity_id list over", lambda: compatibility._requested_entity_ids(ids),
                 {"field": "entity_id", "minimum": 1, "maximum": 100, "hint": split.format(100)}),
                ("entity_id list empty", lambda: compatibility._requested_entity_ids([]),
                 {"field": "entity_id", "minimum": 1, "maximum": 100}),
                # A JSON-string list states the same bound as a real list.
                ("entity_id string over", lambda: compatibility._requested_entity_ids(json.dumps(ids)),
                 {"field": "entity_id", "minimum": 1, "maximum": 100, "hint": split.format(100)}),
                ("entity_id string empty", lambda: compatibility._requested_entity_ids("[]"),
                 {"field": "entity_id", "minimum": 1, "maximum": 100}),
                ("closed keys empty", lambda: compatibility._closed_keys([], "fields", ("name",)),
                 {"field": "fields", "minimum": 1}),
        ):
            with self.subTest(name):
                self.assertEqual(self.details(call), {"reason": "count_out_of_range", **expected})

    def test_a_list_inside_the_bound_is_not_refused(self):
        self.assertEqual(len(compatibility._string_list([f"key_{n}" for n in range(64)], "fields")), 64)
        self.assertEqual(compatibility._string_list([], "fields"), [])
        self.assertEqual(compatibility._requested_entity_ids('["light.synthetic_1"]'), ["light.synthetic_1"])
        self.assertEqual(compatibility._closed_keys(["name"], "fields", ("name",)), ["name"])


class TraceCore(FakeCore):
    def __init__(self, status, provider_response):
        super().__init__()
        self.status = status
        self.provider_response = provider_response

    async def __call__(self, message):
        if message["type"] == "trace/get":
            self.commands.append(message)
            details = {"status": self.status}
            if self.provider_response:
                details["provider_response_received"] = True
            raise HomeAssistantApiError(details=details)
        return await super().__call__(message)


class AutomationTraceNotFound(unittest.IsolatedAsyncioTestCase):
    async def trace(self, status, view, *, provider_response=True):
        core = TraceCore(status, provider_response)
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            raw = await compatibility.get_automation_trace(automation_id=CONFIG_ID, run_id="run-missing", view=view)
        return json.loads(raw), core

    async def test_core_not_found_is_a_typed_not_found_in_both_views(self):
        for view in ("summary", "full"):
            with self.subTest(view=view):
                reply, core = await self.trace(404, view)
                self.assertIs(reply["success"], False, reply)
                self.assertEqual(reply["error_code"], "resource_not_found", reply)
                self.assertEqual(reply["details"], {"reason": "trace_not_found", "fallback_occurred": False})
                # One trace read; no retry and no other source.
                self.assertEqual([m["type"] for m in core.commands].count("trace/get"), 1)

    async def test_any_other_core_error_is_unchanged(self):
        for view in ("summary", "full"):
            with self.subTest(view=view):
                reply, _ = await self.trace(500, view)
                self.assertIs(reply["success"], False, reply)
                self.assertEqual(reply["error_code"], "home_assistant_api_error", reply)

    async def test_a_handshake_404_is_not_a_missing_trace(self):
        # Cursor R1-2: the WebSocket client sets status 404 from an HTTP
        # handshake too, without provider_response_received (clients/websocket.py).
        for view in ("summary", "full"):
            with self.subTest(view=view):
                reply, core = await self.trace(404, view, provider_response=False)
                self.assertIs(reply["success"], False, reply)
                self.assertEqual(reply["error_code"], "home_assistant_api_error", reply)
                self.assertNotEqual(reply.get("details", {}).get("reason"), "trace_not_found")
                self.assertEqual([m["type"] for m in core.commands].count("trace/get"), 1)


class SystemHealthSaysWhatIsWithheld(HealthBase):
    async def test_radio_sections_are_named_as_withheld_until_asked_for(self):
        reply = await self.read()
        # HAMCP-747 (ruling E1): the radios are in this read, on request.
        self.assertEqual(reply["withheld_sections"], [{
            "section": "radio_networks",
            "domains": ["matter", "thread", "zha", "zwave_js"],
            "reason": "opt_in_include_radios",
            "detail": "Thread, Matter, Z-Wave and Zigbee health: include_radios=true",
        }])
        # The entry is a statement, not data: completeness is unchanged.
        self.assertEqual(reply["completeness"], "complete")

    async def test_the_reply_cannot_alter_the_shared_constant(self):
        reply = await self.read()
        reply["withheld_sections"][0]["domains"].append("synthetic")
        reply = await self.read()
        self.assertEqual(reply["withheld_sections"][0]["domains"], ["matter", "thread", "zha", "zwave_js"])
        self.assertEqual(native_service.SYSTEM_HEALTH_WITHHELD[0]["domains"],
                         ["matter", "thread", "zha", "zwave_js"])


class GatewayHealthStatesWhyListsAreEmpty(unittest.TestCase):
    def projection(self):
        snapshot = {"core_withheld_read_count": 2, "core_withheld_truncated": False,
                    "core_withheld_tools": [{"tool": "ha_synthetic_a"}, {"tool": "ha_synthetic_b"}],
                    "blocked_tools": ["ha_synthetic_c"], "last_failure_category": None}
        return UpstreamReadGateway.health_projection(SimpleNamespace(health_snapshot=lambda: dict(snapshot)))

    def test_the_reason_names_every_emptied_field_and_where_the_rows_are(self):
        public = self.projection()
        reason = public["catalog_name_projection_reason"]
        self.assertEqual(reason["reason"], "per_tool_rows_bounded_out_of_health")
        self.assertEqual(reason["full_lists"],
                         {"tool": "list_capabilities", "arguments": {"detail_section": "upstream_read_gateway"},
                          "fields": reason["emptied_fields"]})
        self.assertEqual(reason["withheld_from_public_catalog"], [])
        for field in reason["emptied_fields"]:
            with self.subTest(field=field):
                self.assertEqual(public[field], [])
                # The pointer is true: list_capabilities pages that field.
                self.assertIn(field, GATEWAY_DETAIL_FIELDS)
        self.assertIn("core_withheld_tools", reason["emptied_fields"])

    def test_the_counts_stay(self):
        public = self.projection()
        self.assertEqual(public["core_withheld_read_count"], 2)
        self.assertIs(public["catalog_name_projection_bounded"], True)


# One synthetic row in every per-tool field health empties.
ROWS = {field: [{"tool": f"ha_synthetic_{field}"}] for field in (
    "held_tools", "core_withheld_tools", "live_canary_required_tools", "quarantined_tools",
    "missing_tools", "unreviewed_tools", "exposed_tools", "collision_mappings", "blocked_tools")}


class TheReasonAgreesWithTheCatalogFieldByField(unittest.TestCase):
    """Cursor R1-1: the reason names list_capabilities only for rows that catalog still holds."""

    def catalog_and_reason(self, *, signed):
        snapshot = {**deepcopy(ROWS), "last_failure_category": None}
        if signed:
            # What health_snapshot does when a signed release registry is set.
            snapshot["automatic_readmission_registry"] = {"synthetic": True}
            UpstreamReadGateway._sanitize_registry_enabled_health(snapshot)
        public = UpstreamReadGateway.health_projection(
            SimpleNamespace(health_snapshot=lambda: deepcopy(snapshot)))
        return snapshot, public["catalog_name_projection_reason"]

    def assert_agrees(self, catalog, reason):
        listed = reason["full_lists"]["fields"]
        withheld = reason["withheld_from_public_catalog"]
        self.assertEqual(sorted(listed + withheld), sorted(reason["emptied_fields"]))
        for field in listed:
            with self.subTest(listed=field):
                self.assertEqual(catalog[field], ROWS[field])
        for field in withheld:
            with self.subTest(withheld=field):
                self.assertEqual(catalog[field], [])

    def test_registry_unset_every_field_is_listed_in_the_catalog(self):
        catalog, reason = self.catalog_and_reason(signed=False)
        self.assert_agrees(catalog, reason)
        self.assertEqual(reason["withheld_from_public_catalog"], [])

    def test_signed_registry_cleared_fields_are_named_as_withheld(self):
        catalog, reason = self.catalog_and_reason(signed=True)
        self.assert_agrees(catalog, reason)
        self.assertEqual(reason["full_lists"]["fields"], ["core_withheld_tools"])
        self.assertEqual(set(reason["withheld_from_public_catalog"]), set(ROWS) - {"core_withheld_tools"})


class TheReasonMatchesThePublishedGatewayCatalog(unittest.IsolatedAsyncioTestCase):
    """Cursor R1-1 on a configured gateway: the section list_capabilities publishes."""

    _registry = b58.Beta58HaMcp843ContinuityTests._registry
    _initialize = b58.Beta58HaMcp843ContinuityTests._initialize

    def setUp(self):
        b58.Beta58HaMcp843ContinuityTests.setUp(self)

    def published(self, gateway):
        reason = gateway.health_projection()["catalog_name_projection_reason"]
        return build_capability_catalog()["upstream_read_gateway"], reason

    async def test_signed_registry_rows_the_catalog_cleared_are_not_pointed_at(self):
        entry = b58._signed_entry_for(self.release, version=b58.FUTURE)
        gateway, _, _ = await self._initialize(version=b58.FUTURE, tools=self.capture["tools"], entry=entry)
        self.assertTrue(gateway._registered_tool_registry.snapshot())  # rows existed to clear
        catalog, reason = self.published(gateway)
        self.assertIn("exposed_tools", reason["withheld_from_public_catalog"])
        self.assertNotIn("exposed_tools", reason["full_lists"]["fields"])
        for field in reason["withheld_from_public_catalog"]:
            with self.subTest(field=field):
                self.assertEqual(catalog[field], [])

    async def test_registry_unset_rows_stay_in_the_catalog_the_reason_names(self):
        compiled = b58.load_reviewed_upstream_release_registry()
        transport = b58._GatewayTransport(b58.shipped_capture(b58.SHIPPED)["tools"], version=b58.SHIPPED)
        gateway = UpstreamReadGateway()
        gateway.configure(
            b58.replace(b58._settings(self.signer.public_key_base64), ha_mcp_release_registry_enabled=False),
            transport=transport, release_registry=compiled, signed_release_registry=None)
        await gateway.initialize(b58.FastMCP("hamcp707-unsigned-health"))
        catalog, reason = self.published(gateway)
        self.assertEqual(reason["withheld_from_public_catalog"], [])
        self.assertIn("blocked_tools", reason["full_lists"]["fields"])
        self.assertTrue(catalog["blocked_tools"])
        self.assertEqual(catalog["blocked_tools"], gateway.health_snapshot()["blocked_tools"])


if __name__ == "__main__":
    unittest.main()
