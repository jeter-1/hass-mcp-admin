"""HAMCP-601 (D30): the bounded Core reads the no-loss `get_device` fields need.

Builder B, release 2.16.0 (goal D2: remove ha-mcp with nothing lost).
``zha/devices`` and ``zwave_js/node_status`` are read-only Core WebSocket
commands whose fields ha-mcp's ``ha_get_device`` returns today (ZHA ``lqi``
and ``rssi``; Z-Wave node status). Fixtures model Home Assistant Core
2026.12.0 (tag commit 7574142344f5): ``zha/devices`` is ``require_admin``
and takes no argument; ``zwave_js/node_status`` takes one ``device_id`` and
is not admin only (``zwave_js/api.py`` ``node_status``).
Synthetic values only; nothing is contacted.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.errors import AuthorizationError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.search import core_contracts as c  # noqa: E402
from ha_mcp_engineering.search import core_reads as r  # noqa: E402
from tests.test_hamcp481_core_reads import Base  # noqa: E402

IEEE_A, IEEE_B = "00:11:22:33:44:55:66:77", "aa:bb:cc:dd:ee:ff:00:11"
DEVICE_ID = "0123456789abcdef0123456789abcdef"


def zha_row(ieee=IEEE_A, **values):
    # Core 2026.12.0 ``ZHADevice.zha_device_info``: the fields beside lqi and
    # rssi are never kept.
    return {"ieee": ieee, "nwk": 4660, "manufacturer": "SyntheticCo", "model": "Synthetic",
            "name": "Synthetic ZHA", "lqi": 120, "rssi": -60, "available": True,
            "neighbors": [{"ieee": IEEE_B, "lqi": "200"}], "routes": [], "entities": [],
            **values}


def node_status(**values):
    return {"node_id": 7, "is_routing": True, "status": 4, "is_secure": False, "ready": True,
            "zwave_plus_version": 2, "highest_security_class": 1, "is_controller_node": False,
            "has_firmware_update_cc": True, **values}


class ZhaDevicesTests(Base):
    async def read(self, raw):
        self.values["zha/devices"] = raw
        return await self.session("zha_devices").zha_device_rows()

    async def test_lqi_and_rssi_are_kept_per_lowercase_ieee_and_nothing_else(self):
        result = await self.read([zha_row(), zha_row(IEEE_B.upper(), lqi=None, rssi=None)])
        self.assertEqual(result.status, c.COMPLETE)
        self.assertEqual(dict(result.value), {IEEE_A: {"lqi": 120, "rssi": -60},
                                              IEEE_B: {"lqi": None, "rssi": None}})
        self.assertEqual(self.calls, [("command", {"type": "zha/devices"})])
        for row in result.value.values():
            self.assertEqual(set(row), {"lqi", "rssi"})

    async def test_a_row_without_a_valid_ieee_is_dropped_and_counted(self):
        for bad in (None, 7, "", "00:11:22:33:44:55:66", "00:11:22:33:44:55:66:7g",
                    IEEE_A + "\n", "0011223344556677"):
            result = await self.read([zha_row(), zha_row(bad)])
            self.assertEqual((result.status, result.partial, result.dropped),
                             (c.PARTIAL, ("malformed_rows",), 1), bad)
            self.assertEqual(set(result.value), {IEEE_A})
        result = await self.read([zha_row(), "not a row"])
        self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 1))

    async def test_an_ieee_claimed_twice_drops_every_claimant_even_across_case(self):
        result = await self.read([zha_row(IEEE_B), zha_row(IEEE_A), zha_row(IEEE_A.upper(), lqi=1)])
        self.assertEqual((result.status, result.partial, result.dropped),
                         (c.PARTIAL, ("duplicate_rows",), 2))
        self.assertEqual(set(result.value), {IEEE_B})

    async def test_an_absent_or_wrong_kind_lqi_or_rssi_is_invalid_drift_never_coerced(self):
        for field in ("lqi", "rssi"):
            for bad in ("120", 1.5, True, [1], {}):
                result = await self.read([zha_row(**{field: bad})])
                self.assertEqual((result.status, result.partial), (c.PARTIAL, ("field_drift",)), bad)
                self.assertIs(result.value[IEEE_A][field], r.INVALID, bad)
            row = zha_row()
            del row[field]
            result = await self.read([row])
            self.assertEqual(result.partial, ("field_drift",))
            self.assertIs(result.value[IEEE_A][field], r.INVALID)

    async def test_a_reply_that_is_not_a_list_is_unavailable(self):
        for raw in (None, {}, {"devices": []}, "x", 7):
            result = await self.read(raw)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), raw)

    async def test_a_list_with_no_usable_row_is_unavailable_but_an_empty_list_is_complete(self):
        result = await self.read([zha_row(None), zha_row("x")])
        self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"))
        result = await self.read([])
        self.assertEqual((result.status, dict(result.value)), (c.COMPLETE, {}))

    async def test_an_over_long_list_is_refused_with_its_length_never_cut(self):
        result = await self.read([zha_row()] * (c.MAX_ITEMS + 1))
        self.assertEqual((result.status, result.reason, result.observed),
                         (c.UNAVAILABLE, "inventory_bound_exceeded", c.MAX_ITEMS + 1))
        self.assertIsNone(result.value)

    async def test_a_non_admin_token_and_a_command_error_are_classified_never_raised(self):
        for error, reason in ((AuthorizationError(), "permission_failure"),
                               (HomeAssistantApiError(), "command_failed")):
            result = await self.read(error)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, reason))
        self.assertEqual(self.session("zha_devices").sources, [])

    async def test_the_source_record_carries_the_closed_outcome_only(self):
        session = self.session("zha_devices")
        self.values["zha/devices"] = [zha_row(), zha_row(None)]
        await session.zha_device_rows()
        self.assertEqual(session.sources[0]["source"], "zha_devices")
        self.assertEqual(session.sources[0]["partial"], ["malformed_rows"])

    async def test_an_undeclared_session_refuses_the_read(self):
        with self.assertRaises(c.CoreReadError) as error:
            await self.session("persons").zha_device_rows()
        self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])


class ZwaveNodeStatusTests(Base):
    async def read(self, raw, device_id=DEVICE_ID):
        self.values["zwave_js/node_status"] = raw
        return await self.session("zwave_node_status").zwave_node_status(device_id)

    async def test_the_seven_fields_are_kept_and_the_two_others_are_not(self):
        result = await self.read(node_status())
        self.assertEqual(result.status, c.COMPLETE)
        self.assertEqual(dict(result.value), {
            "node_id": 7, "status": 4, "is_routing": True, "is_secure": False,
            "highest_security_class": 1, "zwave_plus_version": 2, "is_controller_node": False})
        self.assertEqual(self.calls, [("command", {"type": "zwave_js/node_status", "device_id": DEVICE_ID})])

    async def test_nullable_fields_may_be_null_and_stay_null(self):
        result = await self.read(node_status(is_routing=None, is_secure=None,
                                             highest_security_class=None, zwave_plus_version=None))
        self.assertEqual(result.status, c.COMPLETE)
        for field in ("is_routing", "is_secure", "highest_security_class", "zwave_plus_version"):
            self.assertIsNone(result.value[field])

    async def test_a_required_field_of_the_wrong_kind_or_absent_is_not_a_status(self):
        for field in ("node_id", "status"):
            for bad in (None, "7", 7.5, True, [7]):
                result = await self.read(node_status(**{field: bad}))
                self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), (field, bad))
            raw = node_status()
            del raw[field]
            result = await self.read(raw)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), field)

    async def test_an_optional_field_of_the_wrong_kind_is_invalid_drift_never_coerced(self):
        cases = {"is_routing": ("yes", 1, [True]), "is_secure": ("no", 0),
                 "highest_security_class": ("1", True, 1.5), "zwave_plus_version": ("2", False, 2.0),
                 "is_controller_node": ("x", None, 1)}
        for field, values in cases.items():
            for bad in values:
                result = await self.read(node_status(**{field: bad}))
                self.assertEqual((result.status, result.partial), (c.PARTIAL, ("field_drift",)), (field, bad))
                self.assertIs(result.value[field], r.INVALID, (field, bad))
                self.assertEqual(result.value["node_id"], 7)
            raw = node_status()
            del raw[field]
            result = await self.read(raw)
            self.assertEqual(result.partial, ("field_drift",), field)
            self.assertIs(result.value[field], r.INVALID, field)

    async def test_a_key_outside_core_node_status_is_drift_and_never_kept(self):
        result = await self.read(node_status(secret_key="synthetic-value"))
        self.assertEqual((result.status, result.partial), (c.PARTIAL, ("field_drift",)))
        self.assertNotIn("secret_key", result.value)

    async def test_a_reply_that_is_not_a_mapping_is_unavailable(self):
        for raw in (None, [], [node_status()], "x", 7):
            result = await self.read(raw)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), raw)

    async def test_only_a_device_registry_id_shape_is_sent(self):
        for good in (DEVICE_ID, "01JSYNTHETICULID0000000000", "a" * 255):
            await self.read(node_status(), good)
        for bad in ("", "a" * 256, "dev\n1", "dev\x007", "dev\x7f", None, 7, True, b"x", ["x"]):
            with self.assertRaises(c.CoreReadError) as error:
                await self.read(node_status(), bad)
            self.assertRefused("invalid_arguments", error)
        # Three good reads only: a refusal never reaches Core.
        self.assertEqual(len(self.calls), 3)

    async def test_a_refusal_and_a_command_error_are_classified(self):
        for error, reason in ((AuthorizationError(), "permission_failure"),
                              (HomeAssistantApiError(), "command_failed")):
            result = await self.read(error)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, reason))

    async def test_an_undeclared_session_refuses_the_read(self):
        with self.assertRaises(c.CoreReadError) as error:
            await self.session("persons").zwave_node_status(DEVICE_ID)
        self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])


def translations(**extra):
    # Core 2026.12.0 ``websocket_get_translations``: ``{"resources": {...}}`` with flat
    # ``component.<domain>.services.<service>.<leaf>`` keys (the architect read 9.2.0
    # ``tools_services.py`` :537-:590; neither it nor Core's live reply was run).
    return {"resources": {
        "component.light.services.turn_on.name": "Turn on",
        "component.light.services.turn_on.description": "Turn on one or more lights.",
        "component.light.services.turn_on.fields.brightness.name": "Brightness",
        "component.light.services.turn_on.fields.brightness.description": "Brightness level.",
        "component.light.services.turn_on.fields.brightness.example": "120",
        **extra}}


class ServiceTranslationsTests(Base):
    async def read(self, raw, language="en"):
        self.values["frontend/get_translations"] = raw
        return await self.session("service_translations").service_translations(language)

    async def test_the_flat_name_description_and_field_texts_are_kept_whole(self):
        result = await self.read(translations())
        self.assertEqual(result.status, c.COMPLETE)
        self.assertEqual(dict(result.value), translations()["resources"])
        self.assertEqual(self.calls, [("command", {
            "type": "frontend/get_translations", "language": "en", "category": "services"})])

    async def test_the_language_is_the_one_asked_and_the_category_is_fixed(self):
        for language in ("de", "pt-BR", "zh-Hans", "en-GB", "fil", "sr-Latn-RS"):
            await self.read(translations(), language)
            self.assertEqual(self.calls[-1][1], {
                "type": "frontend/get_translations", "language": language, "category": "services"})

    async def test_a_language_outside_the_grammar_is_refused_before_any_read(self):
        for bad in ("", "e", "english1", "en_US", "en-", "en-x", "en\n", "en US", "../x", None, 7, True,
                    b"en", ["en"], "en-" + "a" * 9, "a" * 40):
            with self.assertRaises(c.CoreReadError) as error:
                await self.read(translations(), bad)
            self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])

    async def test_a_key_outside_the_services_grammar_is_dropped_and_counted_never_kept(self):
        for key in ("component.light.entity.state.on", "component.Light.services.turn_on.name",
                    "component.light.services.turn_on", "component.light.services.turn_on.title",
                    "component.light.services.turn_on.fields.x", "component.light.services.turn_on.fields..name",
                    "component.light.services..name", "light.services.turn_on.name",
                    "component.light.services.turn_on.name\n", "component.light.services.turn_on.fields.a.b.name",
                    "", "component.light.services.turn_on.fields.brightness.title"):
            result = await self.read(translations(**{key: "x"}))
            self.assertEqual((result.status, result.partial, result.dropped), (c.PARTIAL, ("malformed_rows",), 1), key)
            self.assertNotIn(key, result.value)
            self.assertEqual(dict(result.value), translations()["resources"])

    async def test_a_sections_key_is_kept_on_the_same_terms(self):
        # HAMCP-674: list_services reads the section name and description.
        for field in ("name", "description"):
            key = f"component.light.services.turn_on.sections.advanced.{field}"
            result = await self.read(translations(**{key: "Advanced"}))
            self.assertEqual((result.status, result.dropped, result.value[key]),
                             (c.COMPLETE, 0, "Advanced"), field)
            for value in (None, 7, ["x"], "x" * (c.MAX_TRANSLATION_TEXT + 1)):
                result = await self.read(translations(**{key: value}))
                self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 1), field)
                self.assertNotIn(key, result.value)
        for key in ("component.light.services.turn_on.sections..name",
                    "component.light.services.turn_on.sections.advanced.title",
                    "component.light.services.turn_on.sections.a.b.name"):
            result = await self.read(translations(**{key: "x"}))
            self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 1), key)
            self.assertNotIn(key, result.value)

    async def test_a_value_that_is_not_text_or_is_over_long_is_dropped_and_counted(self):
        for value in (None, 7, True, ["x"], {"a": 1}, "x" * (c.MAX_TRANSLATION_TEXT + 1)):
            key = "component.light.services.turn_on.fields.color.description"
            result = await self.read(translations(**{key: value}))
            self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 1), repr(value)[:20])
            self.assertNotIn(key, result.value)
        key = "component.light.services.turn_on.fields.color.description"
        result = await self.read(translations(**{key: "x" * c.MAX_TRANSLATION_TEXT}))
        self.assertEqual((result.status, len(result.value[key])), (c.COMPLETE, c.MAX_TRANSLATION_TEXT))

    async def test_a_reply_key_beside_resources_is_drift(self):
        raw = translations()
        raw["extra"] = {}
        result = await self.read(raw)
        self.assertEqual((result.status, result.partial), (c.PARTIAL, ("field_drift",)))
        self.assertEqual(dict(result.value), translations()["resources"])

    async def test_a_reply_that_is_not_resources_is_unavailable_and_an_empty_map_is_complete(self):
        for raw in (None, [], {}, {"resources": []}, {"resources": None}, {"resources": "x"}, "x", 7):
            result = await self.read(raw)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"), raw)
        result = await self.read({"resources": {}})
        self.assertEqual((result.status, dict(result.value)), (c.COMPLETE, {}))

    async def test_an_over_large_map_is_refused_with_its_size_never_cut(self):
        big = {f"component.d.services.s{index}.name": "x" for index in range(c.MAX_TRANSLATION_KEYS + 1)}
        result = await self.read({"resources": big})
        self.assertEqual((result.status, result.reason, result.observed),
                         (c.UNAVAILABLE, "inventory_bound_exceeded", c.MAX_TRANSLATION_KEYS + 1))
        self.assertIsNone(result.value)

    async def test_a_refusal_and_a_command_error_are_classified(self):
        for error, reason in ((AuthorizationError(), "permission_failure"),
                              (HomeAssistantApiError(), "command_failed")):
            result = await self.read(error)
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, reason))

    async def test_an_undeclared_session_refuses_the_read(self):
        with self.assertRaises(c.CoreReadError) as error:
            await self.session("persons").service_translations("en")
        self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])


class LooksLikeText(str):
    """A ``str`` subclass: ``type(value) is str`` refuses it though ``str(value)`` matches."""


class StringifiesToMatch:
    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


class GuardTests(Base):
    async def test_a_value_that_only_prints_like_a_valid_one_is_refused(self):
        # The guard is the value's own type, never its text.
        session = self.session("service_translations", "zwave_node_status")
        for bad in (LooksLikeText("en"), StringifiesToMatch("en")):
            with self.assertRaises(c.CoreReadError) as error:
                await session.service_translations(bad)
            self.assertRefused("invalid_arguments", error)
        for bad in (LooksLikeText("node-1"), StringifiesToMatch("node-1")):
            with self.assertRaises(c.CoreReadError) as error:
                await session.zwave_node_status(bad)
            self.assertRefused("invalid_arguments", error)
        self.assertEqual(self.calls, [])

    def test_a_language_with_more_than_three_subtags_or_a_key_outside_the_grammar_is_refused(self):
        for tag in ("en-aa-bb-cc-dd", "de-aa-bb-cc-dd-ee"):
            self.assertIsNone(c.LANGUAGE_TAG.fullmatch(tag), tag)
        for tag in ("en-aa-bb-cc", "sr-Latn-RS"):
            self.assertIsNotNone(c.LANGUAGE_TAG.fullmatch(tag), tag)
        # A service's own ``example`` is not a Core translation leaf; a field's is.
        self.assertIsNone(c.SERVICE_TRANSLATION_KEY.fullmatch("component.light.services.turn_on.example"))
        self.assertIsNotNone(
            c.SERVICE_TRANSLATION_KEY.fullmatch("component.light.services.turn_on.fields.x.example"))

    def test_the_bounds_are_the_stated_numbers(self):
        self.assertEqual((c.MAX_TRANSLATION_KEYS, c.MAX_TRANSLATION_TEXT), (100_000, 8_192))

    def test_a_row_key_that_only_prints_like_one_is_dropped(self):
        key = StringifiesToMatch("component.light.services.turn_on.name")
        raw = {"resources": {key: "x"}}
        result = r.project_service_translations(raw)
        self.assertEqual((result.partial, result.dropped, dict(result.value)), (("malformed_rows",), 1, {}))
        result = r.project_service_translations(
            {"resources": {LooksLikeText("component.light.services.turn_on.name"): "x"}})
        self.assertEqual((result.partial, result.dropped), (("malformed_rows",), 1))

    def test_a_zha_ieee_that_only_prints_like_one_is_dropped(self):
        for ieee in (LooksLikeText(IEEE_A), StringifiesToMatch(IEEE_A)):
            result = r.project_zha_devices([zha_row(ieee)])
            self.assertEqual((result.status, result.reason), (c.UNAVAILABLE, "invalid_response"))

    async def test_each_read_leaves_one_record_with_its_status(self):
        self.values["zha/devices"] = [zha_row()]
        self.values["zwave_js/node_status"] = node_status()
        self.values["frontend/get_translations"] = translations()
        session = self.session("zha_devices", "zwave_node_status", "service_translations")
        await session.zha_device_rows()
        await session.zwave_node_status("node-1")
        await session.service_translations("en")
        self.assertEqual([(entry["source"], entry["status"]) for entry in session.sources],
                         [("zha_devices", c.COMPLETE), ("zwave_node_status", c.COMPLETE),
                          ("service_translations", c.COMPLETE)])


class TableTests(unittest.TestCase):
    def test_the_rows_are_read_only_non_attested_basic_websocket_reads(self):
        for name, command, shape in (("zha_devices", "zha/devices", "zha_devices"),
                                     ("zwave_node_status", "zwave_js/node_status", "zwave_node_status")):
            read = c.READS[name]
            self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape),
                             ("websocket", command, c.BASIC_WEBSOCKET, False, shape))

    def test_the_translations_row_is_read_only_and_takes_a_language_only(self):
        read = c.READS["service_translations"]
        self.assertEqual((read.transport, read.command, read.requirement, read.attested, read.shape),
                         ("websocket", "frontend/get_translations", c.BASIC_WEBSOCKET, False,
                          "service_translations"))
        self.assertEqual(c.service_translations_payload("en"), {
            "type": "frontend/get_translations", "language": "en", "category": "services"})


if __name__ == "__main__":
    unittest.main()
