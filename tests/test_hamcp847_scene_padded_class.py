"""HAMCP-847 (D112b): a padded device class on a scene gateway is unresolved.

Both scene gateways classify cover and binary_sensor members by exact match
against the protected class sets.  A non-blank class with leading or trailing
whitespace (``" garage"``) matched neither a protected class nor "unresolved",
so a padded garage door carried no protection reason.  A class that differs
from its stripped form now raises ``scene_device_class_unresolved`` on the
create gateway (state read) and the update gateway (registry entry, then
state), so the member is ``device_class_unresolved`` (protected).  The value is
refused, never trimmed, so a padded unprotected class is protected too.  An
exact class and the no-class result are unchanged.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.governance import scene_configuration as scene  # noqa: E402
from ha_mcp_engineering.governance.scene_configuration_planning import (  # noqa: E402
    protection_reasons,
)
from tests.test_hamcp693_scene_create_registry_get import (  # noqa: E402
    COVER,
    SENSOR,
    gateway,
    state,
)


PADS = (
    " {}",
    "{} ",
    " {} ",
    "\t{}",
    "{}\n",
    "\u00a0{}",
    "{}\u2003",
)
# One protected and one unprotected class per domain.
CLASSES = {COVER: ("garage", "curtain"), SENSOR: ("smoke", "motion")}
EXACT_REASONS = {
    (COVER, "garage"): ["cover_device_class_garage"],
    (COVER, "curtain"): [],
    (SENSOR, "smoke"): ["safety_sensor_smoke"],
    (SENSOR, "motion"): [],
}


CLASS_REASON_PREFIXES = ("cover_device_class_", "safety_sensor_", "device_class_")


async def class_reasons(built, entity_id):
    """The device-class reasons only; the synthetic cover id adds a name rule."""

    reasons = await protection_reasons(built, [entity_id])
    return [reason for reason in reasons if reason.startswith(CLASS_REASON_PREFIXES)]


def padded_values(entity_id):
    for device_class in CLASSES[entity_id]:
        for pad in PADS:
            yield pad.format(device_class)


def update_cases(entity_id):
    """Each read the update gateway takes a class from, padded."""

    for value in padded_values(entity_id):
        yield (
            f"registry device_class {value!r}",
            {entity_id: {"entity_id": entity_id, "device_class": value}},
            {},
        )
        yield (
            f"registry original_device_class {value!r}",
            {entity_id: {"entity_id": entity_id, "original_device_class": value}},
            {},
        )
        yield (
            f"classless registry, state class {value!r}",
            {},
            {entity_id: state(entity_id, value)},
        )


def create_cases(entity_id):
    for value in padded_values(entity_id):
        yield f"state class {value!r}", {}, {entity_id: state(entity_id, value)}


GATEWAYS = (
    ("update", scene.SceneConfigurationGateway, update_cases),
    ("create", scene.SceneCreateGateway, create_cases),
)


class PaddedClassTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_padded_class_raises_unresolved(self):
        for label, cls, cases in GATEWAYS:
            for entity_id in (COVER, SENSOR):
                for name, registry_get, states in cases(entity_id):
                    with self.subTest(gateway=label, entity_id=entity_id, case=name):
                        built, _rest, _websocket = gateway(
                            cls, registry_get=registry_get, states=states
                        )
                        with self.assertRaises(
                            scene.EntityMetadataProviderError
                        ) as caught:
                            await built.device_class(entity_id)
                        self.assertEqual(
                            caught.exception.category, "scene_device_class_unresolved"
                        )

    async def test_a_padded_class_is_protected(self):
        # Refused, not trimmed: a padded unprotected class is protected too.
        for label, cls, cases in GATEWAYS:
            for entity_id in (COVER, SENSOR):
                for name, registry_get, states in cases(entity_id):
                    with self.subTest(gateway=label, entity_id=entity_id, case=name):
                        built, _rest, _websocket = gateway(
                            cls, registry_get=registry_get, states=states
                        )
                        reasons = await protection_reasons(built, [entity_id])
                        self.assertIn("device_class_unresolved", reasons)

    async def test_a_padded_registry_class_does_not_fall_back_to_the_state(self):
        # Update gateway, fail closed: the exact state class is not used.
        for value in padded_values(COVER):
            with self.subTest(value=value):
                built, rest, _websocket = gateway(
                    scene.SceneConfigurationGateway,
                    registry_get={COVER: {"entity_id": COVER, "device_class": value}},
                    states={COVER: state(COVER, value.strip())},
                )
                with self.assertRaises(scene.EntityMetadataProviderError):
                    await built.device_class(COVER)
                self.assertEqual(rest.sent, [])


class ExactClassTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_exact_state_class_is_unchanged_on_both_gateways(self):
        for label, cls, _cases in GATEWAYS:
            for (entity_id, device_class), expected in EXACT_REASONS.items():
                with self.subTest(gateway=label, entity_id=entity_id, value=device_class):
                    built, _rest, _websocket = gateway(
                        cls, states={entity_id: state(entity_id, device_class)}
                    )
                    self.assertEqual(await built.device_class(entity_id), device_class)
                    self.assertEqual(await class_reasons(built, entity_id), expected)

    async def test_an_exact_registry_class_is_unchanged_on_update(self):
        for (entity_id, device_class), expected in EXACT_REASONS.items():
            for field in ("device_class", "original_device_class"):
                with self.subTest(entity_id=entity_id, value=device_class, field=field):
                    built, rest, _websocket = gateway(
                        scene.SceneConfigurationGateway,
                        registry_get={entity_id: {"entity_id": entity_id, field: device_class}},
                    )
                    self.assertEqual(await built.device_class(entity_id), device_class)
                    self.assertEqual(rest.sent, [])
                    self.assertEqual(await class_reasons(built, entity_id), expected)

    async def test_interior_whitespace_is_not_padding(self):
        # Only a class that differs from its stripped form is refused.
        for label, cls, _cases in GATEWAYS:
            with self.subTest(gateway=label):
                built, _rest, _websocket = gateway(
                    cls, states={COVER: state(COVER, "garage door")}
                )
                self.assertEqual(await built.device_class(COVER), "garage door")

    async def test_no_class_is_unchanged(self):
        # Update: no class is None, and a classless cover stays protected.
        built, _rest, _websocket = gateway(scene.SceneConfigurationGateway)
        self.assertIsNone(await built.device_class(COVER))
        self.assertIn(
            "cover_device_class_unresolved", await protection_reasons(built, [COVER])
        )
        # Create: no class raises, so the member is protected.
        built, _rest, _websocket = gateway(
            scene.SceneCreateGateway, states={COVER: state(COVER)}
        )
        with self.assertRaises(scene.EntityMetadataProviderError):
            await built.device_class(COVER)


    async def test_a_non_string_state_class_is_unresolved_on_create(self):
        # PR785-R1-02: a truthy non-string class is refused by the string
        # check with its own category, not by the strip call failing.
        for value in (7, ["smoke"]):
            with self.subTest(value=value):
                built, _rest, _websocket = gateway(
                    scene.SceneCreateGateway, states={SENSOR: state(SENSOR, value)}
                )
                with self.assertRaises(scene.EntityMetadataProviderError) as caught:
                    await built.device_class(SENSOR)
                self.assertEqual(
                    caught.exception.category, "scene_device_class_unresolved"
                )
                self.assertIn(
                    "device_class_unresolved", await protection_reasons(built, [SENSOR])
                )

if __name__ == "__main__":
    unittest.main()
