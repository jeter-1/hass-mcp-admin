"""HAMCP-836 (D110b): the scene update gateway treats a blank class as none.

``SceneConfigurationGateway.device_class`` classifies cover and binary_sensor
members for the update path from the registry entry, then the state.  An
empty or whitespace-only class from either read used to pass through as a
class: a cover with class ``"   "`` matched neither a protected class nor
"unresolved", so it carried no protection reason.  It now raises
``scene_device_class_unresolved``, as the create gateway does since
PR777-R1-02, so the member is ``device_class_unresolved`` (protected).  A
resolved class and the no-class result are unchanged.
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


BLANKS = ("", " ", "   ", "\t", "\n ")


def update_gateway(*, registry_get=None, states=None):
    return gateway(
        scene.SceneConfigurationGateway, registry_get=registry_get, states=states
    )


def blank_cases(entity_id):
    """Every read the update gateway takes a class from, made blank."""

    cases = []
    for blank in BLANKS:
        if blank:
            # An empty override alone is no override (effective_device_class);
            # see test_an_empty_override_alone_is_no_class.
            cases.append((
                f"registry device_class {blank!r}",
                {entity_id: {"entity_id": entity_id, "device_class": blank}},
                {},
            ))
        cases.append((
            f"registry original_device_class {blank!r}",
            {entity_id: {"entity_id": entity_id, "original_device_class": blank}},
            {},
        ))
        cases.append((
            f"both registry fields {blank!r}",
            {entity_id: {
                "entity_id": entity_id,
                "device_class": blank,
                "original_device_class": blank,
            }},
            {},
        ))
        cases.append((
            f"classless registry, state class {blank!r}",
            {},
            {entity_id: state(entity_id, blank)},
        ))
    return cases


class UpdateGatewayBlankClassTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_blank_class_raises_unresolved(self):
        for entity_id in (COVER, SENSOR):
            for name, registry_get, states in blank_cases(entity_id):
                with self.subTest(entity_id=entity_id, case=name):
                    built, _rest, _websocket = update_gateway(
                        registry_get=registry_get, states=states
                    )
                    with self.assertRaises(scene.EntityMetadataProviderError) as caught:
                        await built.device_class(entity_id)
                    self.assertEqual(
                        caught.exception.category, "scene_device_class_unresolved"
                    )

    async def test_a_blank_class_is_protected_for_both_domains(self):
        for entity_id in (COVER, SENSOR):
            for name, registry_get, states in blank_cases(entity_id):
                with self.subTest(entity_id=entity_id, case=name):
                    built, _rest, _websocket = update_gateway(
                        registry_get=registry_get, states=states
                    )
                    reasons = await protection_reasons(built, [entity_id])
                    self.assertIn("device_class_unresolved", reasons)

    async def test_a_blank_registry_class_does_not_fall_back_to_the_state(self):
        # Fail closed: a blank registry class is unresolved even when the
        # state carries a harmless-looking class.
        for blank in BLANKS[1:]:
            with self.subTest(blank=blank):
                built, rest, _websocket = update_gateway(
                    registry_get={COVER: {"entity_id": COVER, "device_class": blank}},
                    states={COVER: state(COVER, "curtain")},
                )
                with self.assertRaises(scene.EntityMetadataProviderError):
                    await built.device_class(COVER)
                self.assertEqual(rest.sent, [])


class UpdateGatewayResolvedClassTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_registry_class_is_returned_without_a_state_read(self):
        built, rest, websocket = update_gateway(
            registry_get={COVER: {"entity_id": COVER, "device_class": "garage"}},
            states={COVER: state(COVER, "")},
        )
        self.assertEqual(await built.device_class(COVER), "garage")
        self.assertEqual(websocket.sent, [scene.REGISTRY_GET_COMMAND])
        self.assertEqual(rest.sent, [])

    async def test_an_empty_override_still_uses_the_original_class(self):
        # effective_device_class: an empty user override yields to the
        # integration's original class, which is a real class.
        built, _rest, _websocket = update_gateway(
            registry_get={COVER: {
                "entity_id": COVER,
                "device_class": "",
                "original_device_class": "door",
            }},
        )
        self.assertEqual(await built.device_class(COVER), "door")
        self.assertIn("cover_device_class_door", await protection_reasons(built, [COVER]))

    async def test_an_empty_override_alone_is_no_class(self):
        # Unchanged shared meaning: an empty override with no original class
        # is no registry class, so the state read decides, and no class at
        # all keeps a cover protected.
        registry_get = {COVER: {"entity_id": COVER, "device_class": ""}}
        built, rest, _websocket = update_gateway(
            registry_get=registry_get, states={COVER: state(COVER, "door")}
        )
        self.assertEqual(await built.device_class(COVER), "door")
        self.assertEqual(rest.sent, [("GET", f"/states/{COVER}")])
        built, _rest, _websocket = update_gateway(registry_get=registry_get)
        self.assertIsNone(await built.device_class(COVER))
        self.assertIn(
            "cover_device_class_unresolved", await protection_reasons(built, [COVER])
        )

    async def test_a_state_class_is_used_when_the_registry_has_none(self):
        built, rest, _websocket = update_gateway(
            states={SENSOR: state(SENSOR, "smoke")}
        )
        self.assertEqual(await built.device_class(SENSOR), "smoke")
        self.assertEqual(rest.sent, [("GET", f"/states/{SENSOR}")])
        self.assertIn("safety_sensor_smoke", await protection_reasons(built, [SENSOR]))

    async def test_a_padded_class_is_returned_unchanged(self):
        # Only a blank class is refused; a non-blank value is not rewritten.
        built, _rest, _websocket = update_gateway(
            registry_get={COVER: {"entity_id": COVER, "device_class": " garage"}},
        )
        self.assertEqual(await built.device_class(COVER), " garage")

    async def test_no_class_anywhere_is_still_none(self):
        # Unchanged: no class at all is None, and a classless cover stays
        # protected through object_protection.
        for states in ({}, {COVER: state(COVER)}):
            with self.subTest(states=states):
                built, _rest, _websocket = update_gateway(states=states)
                self.assertIsNone(await built.device_class(COVER))
                self.assertIn(
                    "cover_device_class_unresolved",
                    await protection_reasons(built, [COVER]),
                )

    async def test_a_non_string_state_class_is_still_none(self):
        built, _rest, _websocket = update_gateway(
            states={SENSOR: state(SENSOR, 7)}
        )
        self.assertIsNone(await built.device_class(SENSOR))


if __name__ == "__main__":
    unittest.main()
