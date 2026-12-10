"""HAMCP-674 (D74, release 2.16.0): native ``list_services`` applies Core's service
translations, as ha-mcp 9.2.0's ``ha_list_services`` did.

The overlay reads Core's configured language (``get_config``) and then the
service translations of that language (``frontend/get_translations``, category
``services``; HAMCP-601): exactly two Core reads per call. Behavior follows
ha-mcp 9.2.0 ``tools_services.py`` (tag ``v9.2.0``): translated text, then the
service's own text, then the title-cased name; ``{placeholder}`` keys Core
supplies are replaced and others are left alone; sections and nested fields are
translated; a missing example is omitted. Beside it, the architect's rulings of
2026-12-10: no language argument, one additive reply key ``translations``
(``{"language", "status"}``), a read that cannot be made leaves the services as
Core returned them with status ``unavailable`` and no error text, and a query
matches the translated text and the native service key.

Synthetic Core fakes only; nothing is contacted.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from dataclasses import replace  # noqa: E402
import unittest  # noqa: E402

from ha_mcp_engineering.errors import ErrorCode, GovernanceError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission import routes  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search import core_reads as r  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.search import SEARCH  # noqa: E402
from ha_mcp_engineering.capabilities import replace_dynamic_upstream_capabilities  # noqa: E402
import tests.test_ha_core_2026_9_integration as core9  # noqa: E402
import tests.test_hamcp164_core_gate_fail_closed as hamcp164  # noqa: E402
from tests.test_hamcp481_core_reads import Base  # noqa: E402
from tests.test_hamcp601_no_loss_core_reads import translations  # noqa: E402

SECRET_TEXT = "synthetic-distinctive-error-text-674"


def core_services():
    """Core's ``GET /services`` as 2026.12.0 returns it: a list of domains."""
    return [
        {"domain": "light", "services": {
            "turn_on": {
                "name": "Turn on", "description": "Turn on one or more lights.",
                "fields": {
                    "brightness": {"name": "Brightness", "description": "Level",
                                   "example": 255, "selector": {"number": {"min": 0, "max": 255}}},
                    "color_name": {"name": "Color name", "description": "A color name.",
                                   "selector": {"text": None}},
                    "advanced": {"collapsed": True, "fields": {
                        "brightness_step": {"name": "Step", "description": "Relative change.",
                                            "selector": {"number": {}}}}},
                },
                "target": {"entity": [{"domain": ["light"]}]},
            },
            "turn_off": {
                "fields": {"transition": {"description": "Fade time"}},
            },
        }},
        {"domain": "switch", "services": {
            "toggle": {"name": "Toggle", "description": "Toggle a switch.", "fields": {}},
        }},
        {"domain": "hue", "services": {
            "restart": {
                "name": "Restart {integration}",
                "description": "Restart {integration} {foo} with { \"json\": 1 } and {count}.",
                "description_placeholders": {"integration": "Hue", "count": 3, "none": None},
                "fields": {},
            },
        }},
    ]


DE = {
    "component.light.services.turn_on.name": "Einschalten",
    "component.light.services.turn_on.description": "Schaltet Lichter ein.",
    "component.light.services.turn_on.fields.brightness.name": "Helligkeit",
    "component.light.services.turn_on.fields.brightness.description": "Helligkeitsstufe.",
    "component.light.services.turn_on.fields.brightness.example": "120",
    "component.light.services.turn_on.fields.brightness_step.name": "Schrittweite",
    "component.light.services.turn_on.sections.advanced.name": "Erweitert",
    "component.light.services.turn_on.sections.advanced.description": "Weitere Optionen.",
    "component.switch.services.toggle.name": "Umschalten",
}


def config(language="de"):
    return {"version": "2026.12.0", "location_name": "Synthetic", "time_zone": "UTC",
            "language": language}


class Case(Base):
    def setUp(self):
        super().setUp()
        self.values["get_config"] = config()
        self.values["frontend/get_translations"] = {"resources": dict(DE)}
        self.factory_reads: list = []
        self.services = AsyncMock(side_effect=lambda *a, **k: deepcopy(self.core_payload))
        self.core_payload = core_services()
        self.with_session()

    def with_session(self):
        def factory(reads):
            self.factory_reads.append(tuple(reads))
            return self.session(*reads)

        previous = SEARCH.session_factory
        SEARCH.session_factory = factory
        self.addCleanup(setattr, SEARCH, "session_factory", previous)

    def without_session(self):
        SEARCH.session_factory = None

    async def raw(self, **kwargs):
        with patch.object(compatibility, "rest", new=self.services):
            return await compatibility.list_services(**kwargs)

    async def data(self, **kwargs):
        reply = json.loads(await self.raw(**kwargs))
        return reply["data"] if "data" in reply else reply

    def entry(self, data, domain, service):
        for item in data["domains"]:
            if item["domain"] == domain:
                return item["services"][service]
        raise AssertionError(f"{domain}.{service} not in reply")

    def limited(self, limit):
        patcher = patch.object(compatibility, "SETTINGS",
                               replace(compatibility.SETTINGS, response_size_limit=limit))
        patcher.start()
        self.addCleanup(patcher.stop)


class ControlTests(Case):
    async def test_the_harness_serves_core_services_unchanged_with_no_session(self):
        # Passes before and after the change: the harness itself is sound.
        self.without_session()
        data = await self.data(domain="switch")
        self.assertEqual(self.entry(data, "switch", "toggle"),
                         core_services()[1]["services"]["toggle"])


class OverlayTests(Case):
    async def test_service_and_field_texts_are_translated(self):
        data = await self.data(domain="light")
        turn_on = self.entry(data, "light", "turn_on")
        self.assertEqual((turn_on["name"], turn_on["description"]),
                         ("Einschalten", "Schaltet Lichter ein."))
        brightness = turn_on["fields"]["brightness"]
        self.assertEqual((brightness["name"], brightness["description"], brightness["example"]),
                         ("Helligkeit", "Helligkeitsstufe.", "120"))
        # What Core alone supplies stays as Core sent it.
        self.assertEqual(brightness["selector"], {"number": {"min": 0, "max": 255}})
        self.assertEqual(turn_on["target"], {"entity": [{"domain": ["light"]}]})

    async def test_a_field_with_no_translation_keeps_core_text_and_no_example_is_added(self):
        color = self.entry(await self.data(domain="light"), "light", "turn_on")["fields"]["color_name"]
        self.assertEqual((color["name"], color["description"]), ("Color name", "A color name."))
        self.assertNotIn("example", color)

    async def test_a_section_and_its_nested_fields_are_translated_in_the_flat_namespace(self):
        advanced = self.entry(await self.data(domain="light"), "light", "turn_on")["fields"]["advanced"]
        self.assertEqual((advanced["name"], advanced["description"]),
                         ("Erweitert", "Weitere Optionen."))
        self.assertIs(advanced["collapsed"], True)
        step = advanced["fields"]["brightness_step"]
        self.assertEqual((step["name"], step["description"]), ("Schrittweite", "Relative change."))

    async def test_text_falls_back_to_the_service_then_the_title_cased_name(self):
        turn_off = self.entry(await self.data(domain="light"), "light", "turn_off")
        self.assertEqual((turn_off["name"], turn_off["description"]), ("Turn Off", ""))
        transition = turn_off["fields"]["transition"]
        self.assertEqual((transition["name"], transition["description"]), ("Transition", "Fade time"))
        self.assertNotIn("example", transition)
        # A section with no translation or Core text gets the same chain.
        self.values["frontend/get_translations"] = {"resources": {}}
        advanced = self.entry(await self.data(domain="light"), "light", "turn_on")["fields"]["advanced"]
        self.assertEqual((advanced["name"], advanced["description"]), ("Advanced", ""))

    async def test_a_core_example_is_kept_when_there_is_no_translated_one(self):
        self.values["frontend/get_translations"] = {"resources": {
            k: v for k, v in DE.items() if not k.endswith("brightness.example")}}
        brightness = self.entry(await self.data(domain="light"), "light", "turn_on")["fields"]["brightness"]
        self.assertEqual(brightness["example"], 255)

    async def test_placeholders_Core_supplies_are_replaced_and_others_left_alone(self):
        self.values["frontend/get_translations"] = {"resources": {
            "component.hue.services.restart.name": "Neustart {integration}"}}
        restart = self.entry(await self.data(domain="hue"), "hue", "restart")
        # A translated name is substituted; an untranslated description keeps
        # its text, with only the keys Core supplied replaced (a ``None`` value
        # leaves its placeholder; non-text values are stringified).
        self.assertEqual(restart["name"], "Neustart Hue")
        self.assertEqual(restart["description"],
                         "Restart Hue {foo} with { \"json\": 1 } and 3.")

    async def test_summary_detail_carries_the_translated_name_and_description(self):
        data = await self.data(domain="light", detail_level="summary")
        self.assertEqual(self.entry(data, "light", "turn_on"),
                         {"name": "Einschalten", "description": "Schaltet Lichter ein."})

    async def test_an_empty_complete_map_still_applies_the_fallback_chain(self):
        self.values["frontend/get_translations"] = {"resources": {}}
        data = await self.data(domain="light")
        self.assertEqual(data["translations"], {"language": "de", "status": "ok"})
        # Architect ruling 2026-12-10 (as ha-mcp 9.2.0): a service with no
        # description gains ``description: ""``; it only adds a key.
        turn_off = self.entry(data, "light", "turn_off")
        self.assertEqual((turn_off["name"], turn_off["description"]), ("Turn Off", ""))
        self.assertEqual(turn_off["fields"]["transition"]["description"], "Fade time")
        # Services that already had a name and description are unchanged.
        self.assertEqual(self.entry(data, "light", "turn_on")["description"],
                         "Turn on one or more lights.")


class QueryTests(Case):
    async def test_a_query_matches_the_translated_text_and_the_service_key(self):
        data = await self.data(query="einschalten")
        self.assertEqual([(i["domain"], list(i["services"])) for i in data["domains"]],
                         [("light", ["turn_on"])])
        self.assertEqual(data["total_service_count"], 1)
        by_key = await self.data(query="light.turn_on")
        self.assertEqual(by_key["total_service_count"], 1)
        by_description = await self.data(query="SCHALTET LICHTER")
        self.assertEqual(by_description["total_service_count"], 1)

    async def test_the_untranslated_core_text_no_longer_matches_under_a_translation(self):
        data = await self.data(query="turn on one or more")
        self.assertEqual(data["total_service_count"], 0)


class ReadTests(Case):
    async def test_a_call_makes_exactly_the_two_core_reads_in_order(self):
        data = await self.data()
        self.assertEqual(len(self.factory_reads), 1)
        self.assertEqual(set(self.factory_reads[0]), {"core_config", "service_translations"})
        self.assertEqual(self.calls, [
            ("command", {"type": "get_config"}),
            ("command", {"type": "frontend/get_translations", "language": "de",
                         "category": "services"}),
        ])
        self.assertEqual(self.services.await_count, 1)
        self.assertEqual(data["translations"], {"language": "de", "status": "ok"})

    async def test_domain_filter_and_paging_make_the_same_two_reads(self):
        for kwargs in ({"domain": "light"}, {"limit": 1, "offset": 1}, {"query": "toggle"},
                       {"detail_level": "summary"}):
            self.calls.clear()
            self.factory_reads.clear()
            await self.data(**kwargs)
            self.assertEqual([call[1]["type"] for call in self.calls],
                             ["get_config", "frontend/get_translations"], kwargs)
            self.assertEqual(len(self.factory_reads), 1, kwargs)

    async def test_no_rest_write_or_service_call_is_made_through_the_session(self):
        await self.data()
        self.assertEqual({call[0] for call in self.calls}, {"command"})

    async def test_invalid_arguments_refuse_before_any_core_read(self):
        for kwargs in ({"domain": 5}, {"query": "  "}, {"detail_level": "x"}, {"limit": 0},
                       {"offset": -1}, {"fields": ["nope"]}):
            reply = json.loads(await self.raw(**kwargs))
            self.assertIs(reply.get("success"), False, kwargs)
            self.assertEqual((reply["error"], reply["error_code"]),
                             (GovernanceError.__name__, ErrorCode.VALIDATION_FAILURE.value), kwargs)
        self.assertEqual((self.calls, self.factory_reads), ([], []))
        self.assertEqual(self.services.await_count, 0)


class StatusTests(Case):
    async def test_the_status_key_has_the_closed_shape(self):
        data = await self.data()
        self.assertEqual(set(data["translations"]), {"language", "status"})
        self.assertIn("translations", compatibility.SERVICES_REPLY_FIELDS)

    async def test_an_unusable_language_falls_back_to_en_and_is_partial(self):
        for language in ("de_DE", "", None, 7, "x" * 60):
            self.values["get_config"] = config(language)
            self.calls.clear()
            data = await self.data(domain="switch")
            self.assertEqual(data["translations"], {"language": "en", "status": "partial"}, language)
            self.assertEqual(self.calls[-1][1]["language"], "en", language)

    async def test_a_failed_config_read_falls_back_to_en_and_is_partial(self):
        self.values["get_config"] = HomeAssistantApiError(SECRET_TEXT)
        raw = await self.raw(domain="switch")
        data = json.loads(raw)["data"]
        self.assertEqual(data["translations"], {"language": "en", "status": "partial"})
        self.assertNotIn(SECRET_TEXT, raw)

    async def test_a_partial_translation_read_is_partial_and_its_kept_rows_apply(self):
        self.values["frontend/get_translations"] = {"resources": {
            **DE, "component.light.services.turn_on.fields.brightness.name": 7}}
        data = await self.data(domain="light")
        self.assertEqual(data["translations"], {"language": "de", "status": "partial"})
        self.assertEqual(self.entry(data, "light", "turn_on")["name"], "Einschalten")

    async def test_an_unavailable_translation_leaves_core_services_with_status_unavailable(self):
        baseline = [item for item in core_services() if item["domain"] == "light"]
        for translation in (HomeAssistantApiError(SECRET_TEXT), {"resources": []}, None):
            self.values["frontend/get_translations"] = translation
            raw = await self.raw(domain="light")
            data = json.loads(raw)["data"]
            self.assertEqual(data["translations"], {"language": "de", "status": "unavailable"})
            self.assertEqual(data["domains"], [{"domain": "light", "services": baseline[0]["services"]}])
            self.assertNotIn(SECRET_TEXT, raw)

    async def test_no_session_a_refused_route_or_no_authority_is_unavailable_with_null_language(self):
        light = core_services()[0]["services"]
        self.without_session()
        data = await self.data(domain="light")
        self.assertEqual(data["translations"], {"language": None, "status": "unavailable"})
        self.assertEqual(data["domains"][0]["services"], light)
        self.with_session()
        self.core.unavailable = {"core.basic_websocket_read"}
        data = await self.data(domain="light")
        self.assertEqual(data["translations"], {"language": None, "status": "unavailable"})
        self.assertEqual(data["domains"][0]["services"], light)
        self.core.unavailable = set()
        self.authorized = False
        data = await self.data(domain="light")
        self.assertEqual(data["translations"], {"language": None, "status": "unavailable"})
        self.assertEqual(data["domains"][0]["services"], light)

    async def test_the_status_key_is_a_selectable_reply_field(self):
        data = await self.data(fields=["translations"])
        self.assertEqual(set(data), {"translations"})
        data = await self.data(fields=["returned_service_count"])
        self.assertNotIn("translations", data)


class PagingTests(Case):
    async def test_paging_keeps_core_order_and_counts(self):
        data = await self.data(limit=2)
        self.assertEqual([(i["domain"], list(i["services"])) for i in data["domains"]],
                         [("light", ["turn_on", "turn_off"])])
        self.assertEqual((data["total_service_count"], data["has_more"], data["next_offset"]),
                         (4, True, 2))
        self.assertEqual(data["translations"]["status"], "ok")

    async def test_the_size_budget_is_measured_on_the_translated_text(self):
        # Small in Core's English, too large once translated: it is skipped and
        # named, and the service after it stays reachable.
        self.core_payload = [{"domain": "light", "services": {
            "turn_on": {"name": "A", "description": "short", "fields": {}},
            "turn_off": {"name": "B", "description": "short", "fields": {}}}}]
        self.values["frontend/get_translations"] = {"resources": {
            "component.light.services.turn_on.description": "x" * 8_000}}
        self.limited(12_000)
        data = await self.data()
        self.assertEqual(list(data["domains"][0]["services"]), ["turn_off"])
        self.assertEqual((data["returned_service_count"], data["total_service_count"],
                          data["omitted_services"]), (1, 2, ["light.turn_on"]))


def _walk(node):
    """Yield every ``read_paths`` list found anywhere in the matrix document."""
    if isinstance(node, dict):
        if isinstance(node.get("read_paths"), list):
            yield node["read_paths"]
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


class RouteAndProjectionTests(Case):
    def test_list_services_needs_the_websocket_read_profile_and_search_services_is_unchanged(self):
        table = routes.STATIC_TOOL_CORE_REQUIREMENTS
        self.assertEqual(set(table["list_services"]),
                         {"core.state_service_discovery", "core.basic_websocket_read"})
        self.assertEqual(table["search_services"], ("core.state_service_discovery",))

    def test_the_matrix_admission_text_names_both_profiles_and_the_refusal(self):
        # HAMCP674-R1-01: the documented admission must match the route table above.
        matrix = json.loads((ROOT / "docs" / "read_coverage_matrix.json").read_text(encoding="utf-8"))
        rows = [path for section in _walk(matrix) for path in section
                if path.get("tool") == "list_services"]
        self.assertEqual(len(rows), 1)
        markdown = next(line for line in (ROOT / "docs" / "READ_COVERAGE_MATRIX.md").read_text(
            encoding="utf-8").splitlines() if line.startswith("| `list_services` |"))
        for text in (rows[0]["admission"], markdown):
            for capability in routes.STATIC_TOOL_CORE_REQUIREMENTS["list_services"]:
                self.assertIn(capability, text)
            self.assertIn("PROVIDER_UNAVAILABLE", text)
            self.assertIn("not admitted", text)

    async def test_the_translation_projection_keeps_section_keys(self):
        key = "component.light.services.turn_on.sections.advanced.name"
        self.values["frontend/get_translations"] = translations(**{key: "Advanced"})
        result = await self.session("service_translations").service_translations("en")
        self.assertEqual((result.status, result.dropped, result.value[key]),
                         (c.COMPLETE, 0, "Advanced"))
        self.assertIn(key, result.value)
        self.assertTrue(hasattr(r, "project_service_translations"))


WEBSOCKET_READ = "core.basic_websocket_read"
SERVICE_DISCOVERY = "core.state_service_discovery"


class GatewayRequirementTests(unittest.IsolatedAsyncioTestCase):
    """The gateway-path pins (architect ruling, 2026-12-10): ``list_services``
    needs the websocket read profile besides service discovery, and when it is
    not admitted the call is refused rather than answered untranslated.

    The harness is the one test_hamcp164 uses: the real
    ``AuthenticatedMcpGateway`` with a recording MCP app, so the tool body does
    not run here (the session-level tests above cover the degrade). The
    partial-admission runtime wraps a real ``CoreRuntime``; it refuses the
    lease when a requested capability is in its unadmitted set."""

    async def asyncTearDown(self):
        replace_dynamic_upstream_capabilities((), {})

    async def test_the_requirement_that_reaches_acquire_is_both_profiles(self):
        core = hamcp164.RecordingCore()
        gateway, app = hamcp164.gateway_for(core)
        body = await hamcp164.call(gateway, "list_services", {})
        self.assertEqual(core.acquired, [((routes.static_tool_requirements("list_services", {}),), {})])
        self.assertEqual(set(core.acquired[0][0][0]), {SERVICE_DISCOVERY, WEBSOCKET_READ})
        self.assertIn(b"CoreCapabilityUnavailable", body)
        self.assertEqual(app.calls, [])

    async def test_a_partial_admission_refuses_rather_than_answering_untranslated(self):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(core9._core_2026_9_snapshot())
        partial = PartialAdmission(runtime, {WEBSOCKET_READ})
        gateway, app = hamcp164.gateway_for(partial)
        body = await hamcp164.call(gateway, "list_services", {})
        payload = hamcp164.failure_payload(body)
        self.assertEqual(payload["error"], "CoreCapabilityUnavailable")
        self.assertEqual(payload["error_code"], ErrorCode.PROVIDER_UNAVAILABLE.value)
        self.assertEqual(set(payload["details"]["core_capabilities"]), {SERVICE_DISCOVERY, WEBSOCKET_READ})
        self.assertEqual(app.calls, [])
        self.assertEqual(len(partial.requests), 1)

    async def test_with_both_profiles_admitted_the_call_dispatches(self):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(core9._core_2026_9_snapshot())
        partial = PartialAdmission(runtime, set())
        gateway, app = hamcp164.gateway_for(partial)
        body = await hamcp164.call(gateway, "list_services", {})
        self.assertNotIn(b"CoreCapabilityUnavailable", body)
        self.assertEqual(len(app.calls), 1)

    async def test_the_real_runtime_leases_all_or_nothing(self):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(core9._core_2026_9_snapshot())
        self.assertIsNotNone(runtime.acquire((SERVICE_DISCOVERY, WEBSOCKET_READ)))
        self.assertIsNone(runtime.acquire((SERVICE_DISCOVERY, "core.not_a_reviewed_capability")))

    async def test_search_services_still_needs_only_service_discovery(self):
        runtime, _source = await core9.Core20269RuntimeTests()._runtime(core9._core_2026_9_snapshot())
        partial = PartialAdmission(runtime, {WEBSOCKET_READ})
        gateway, app = hamcp164.gateway_for(partial)
        body = await hamcp164.call(gateway, "search_services", {})
        self.assertNotIn(b"CoreCapabilityUnavailable", body)
        self.assertEqual(len(app.calls), 1)


class PartialAdmission:
    """A real ``CoreRuntime`` that refuses any lease naming an unadmitted
    capability; everything else is the real runtime's behavior."""

    def __init__(self, runtime, unadmitted):
        self._runtime = runtime
        self._unadmitted = frozenset(unadmitted)
        self.requests: list[tuple] = []

    def acquire(self, capability_ids, *args, **kwargs):
        self.requests.append(tuple(capability_ids))
        if self._unadmitted.intersection(capability_ids):
            return None
        return self._runtime.acquire(capability_ids, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._runtime, name)
