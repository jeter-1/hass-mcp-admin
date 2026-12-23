"""HAMCP-849: a padded device class is never classed unprotected.

One rule, in ``governance.entity_metadata``: each registry class field is
trimmed before the override falls back to the integration's class, and a
blank or non-text field counts as absent. The scene gateways keep refusing a
padded class (HAMCP-836, HAMCP-847). All data here is made up.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance import entity_metadata_planning  # noqa: E402
from ha_mcp_engineering.governance import scene_configuration as scene  # noqa: E402
from ha_mcp_engineering.governance.entity_availability_exposure_planning import (  # noqa: E402
    object_protection,
)
from ha_mcp_engineering.governance.entity_metadata import (  # noqa: E402
    effective_device_class,
)
from ha_mcp_engineering.governance.helper_options_planning import (  # noqa: E402
    _proposed_protection,
)
from tests import test_hamcp297_device_configuration as device  # noqa: E402
from tests.test_hamcp693_scene_create_registry_get import (  # noqa: E402
    COVER,
    gateway,
    state,
)


def classes(override, original):
    return {"device_class": override, "original_device_class": original}


def cover(override, original=None):
    return {"entity_id": "cover.example", **classes(override, original)}


class SharedRuleTests(unittest.TestCase):
    def test_each_field_is_trimmed_before_the_fallback(self):
        cases = (
            (" garage ", None, "garage"),
            (None, "\tgate\n", "gate"),
            (" door ", "blind", "door"),
            ("   ", "garage", "garage"),
            ("", "garage", "garage"),
            (5, "garage", "garage"),
            (["door"], "garage", "garage"),
            ("garage door", None, "garage door"),
            ("   ", "  ", None),
            (None, None, None),
            (None, 7, None),
        )
        for override, original, expected in cases:
            with self.subTest(override=override, original=original):
                self.assertEqual(
                    effective_device_class(classes(override, original)), expected
                )

    def test_a_padded_cover_class_keeps_its_protection(self):
        self.assertEqual(
            object_protection(cover(" garage ")), ["cover_device_class_garage"]
        )
        # A blank override must not hide a protected integration class.
        self.assertEqual(
            object_protection(cover("  ", "garage")), ["cover_device_class_garage"]
        )
        self.assertEqual(
            object_protection(cover("  ", " ")), ["cover_device_class_unresolved"]
        )

    def test_a_padded_safety_sensor_class_keeps_its_protection(self):
        self.assertEqual(
            object_protection(
                {"entity_id": "binary_sensor.example", "device_class": " smoke "}
            ),
            ["safety_sensor_smoke"],
        )

    def test_a_padded_cover_class_keeps_the_alias_elevation(self):
        result = entity_metadata_planning.classify(
            cover(" garage "), ("aliases",), {}
        )
        self.assertIn("d4_safety_alias_change", result["basis"])
        self.assertEqual(result["device_class"], "garage")

    def test_a_padded_proposed_template_class_is_protected(self):
        self.assertEqual(
            _proposed_protection(
                "template", "cover", ["cover.example"], {"device_class": " door "}
            ),
            ["proposed_protected_object:cover.example:cover_device_class_door"],
        )


class SceneUpdateGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_non_text_override_falls_through_to_the_original(self):
        built, _rest, _websocket = gateway(
            scene.SceneConfigurationGateway,
            registry_get={COVER: {"entity_id": COVER, **classes(5, "garage")}},
            states={COVER: state(COVER, "blind")},
        )
        self.assertEqual(await built.device_class(COVER), "garage")

    async def test_a_padded_or_blank_override_is_still_refused(self):
        for override in (" garage ", "  "):
            with self.subTest(override=override):
                built, _rest, _websocket = gateway(
                    scene.SceneConfigurationGateway,
                    registry_get={
                        COVER: {"entity_id": COVER, **classes(override, "blind")}
                    },
                )
                with self.assertRaises(scene.EntityMetadataProviderError):
                    await built.device_class(COVER)


class DeviceNumberUnitConversionTests(unittest.IsolatedAsyncioTestCase):
    """A padded class must not read as one with no Core unit converter."""

    trigger = None
    asyncSetUp = device.DeviceConfigurationTests.asyncSetUp
    make_service = device.DeviceConfigurationTests.make_service
    request = device.DeviceConfigurationTests.request
    call = device.DeviceConfigurationTests.call
    refused = device.DeviceConfigurationTests.refused

    async def test_a_padded_converter_class_still_refuses(self):
        registry = self.ha.entities[device.NUMBER]["registry"]
        for device_class, options in (
            (" temperature ", {}),
            (" distance ", {"number": {"unit_of_measurement": "cm"}}),
        ):
            with self.subTest(device_class=device_class):
                registry["original_device_class"] = device_class
                registry["options"] = options
                await self.refused(
                    self.request(device.NUMBER, "set_value", "3"),
                    "device_configuration_number_unit_conversion",
                )
        self.assertEqual(self.ha.writes, [])

    async def test_the_receipt_does_not_claim_no_converter_for_a_padded_class(self):
        self.ha.entities[device.NUMBER]["registry"]["original_device_class"] = (
            " distance "
        )
        result = await self.call(self.request(device.NUMBER, "set_value", "1"))
        self.assertEqual(
            result["baseline"]["identity_conversion"], "no_registry_unit_option"
        )
        # The stored observation keeps what Home Assistant reported.
        self.assertEqual(result["baseline"]["original_device_class"], " distance ")


if __name__ == "__main__":
    unittest.main()
