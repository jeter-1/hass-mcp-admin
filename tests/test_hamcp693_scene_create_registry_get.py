"""HAMCP-693: scene create sends only what its admitting profile declares.

``create_scene_configuration_plan`` with action=create classifies cover and
binary_sensor members through ``SceneCreateGateway.device_class``.  The
inherited implementation sent ``config/entity_registry/get``, which
core.scene_create_delete_operation (SCENE_CREATE_DELETE_REQUESTS) does not
declare.  The create gateway now refuses that command before any I/O and takes
the class from the declared ``GET /api/states/{entity_id}``.  A member whose
class cannot be resolved there (no state, or no class) is
``device_class_unresolved``, which is protected, never assumed harmless: that
is no less protective than the registry read it replaces (L-E4 C).  The update
gateway, whose profile declares the registry read, is unchanged.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.clients.rest import ExpectedHttpStatus  # noqa: E402
from ha_mcp_engineering.governance import scene_configuration as scene  # noqa: E402
from ha_mcp_engineering.governance.scene_configuration_planning import (  # noqa: E402
    protection_reasons,
)
from ha_mcp_engineering.ha_core_readmission.profiles import (  # noqa: E402
    SCENE_CONFIGURATION_REQUESTS,
    SCENE_CREATE_DELETE_REQUESTS,
)


COVER = "cover.synthetic_garage"
SENSOR = "binary_sensor.synthetic_smoke"
CONFIG_ID = "synthetic_evening"


class Core:
    def __init__(self, admitted):
        self.admitted = set(admitted)

    def route_status(self, capabilities, **kwargs):
        return {"available": set(capabilities) <= self.admitted}


class WebSocket:
    def __init__(self, registry_get=None):
        self.sent: list[str] = []
        self.registry_get = registry_get or {}

    async def command(self, payload):
        self.sent.append(payload["type"])
        if payload["type"] == scene.REGISTRY_LIST_COMMAND:
            return []
        if payload["type"] == scene.REGISTRY_GET_COMMAND:
            # An unlisted entity has a classless registry entry, so a base
            # create gateway fails these tests on what it sends, not here.
            entity_id = payload["entity_id"]
            return dict(self.registry_get.get(entity_id, {"entity_id": entity_id}))
        raise AssertionError(f"unexpected WebSocket command {payload['type']}")


class Rest:
    def __init__(self, states=None):
        self.sent: list[tuple[str, str]] = []
        self.states = states or {}

    async def request(self, method, path, *args, **kwargs):
        path = str(path)
        self.sent.append((method, path))
        if path.startswith("/states/"):
            entity_id = path[len("/states/"):]
            state = self.states.get(entity_id)
            return ExpectedHttpStatus(404) if state is None else dict(state)
        if path.startswith("/config/scene/config/"):
            return ExpectedHttpStatus(404)
        raise AssertionError(f"unexpected REST request {method} {path}")


class Configuration:
    def __init__(self, rest, websocket):
        self.rest_client, self.websocket_client = rest, websocket


def state(entity_id, device_class=None):
    attributes = {"friendly_name": "Synthetic"}
    if device_class is not None:
        attributes["device_class"] = device_class
    return {"entity_id": entity_id, "state": "off", "attributes": attributes}


def gateway(cls, *, states=None, registry_get=None):
    rest, websocket = Rest(states), WebSocket(registry_get)
    built = cls(Configuration(rest, websocket))
    built.core_runtime = Core({cls.profile})
    return built, rest, websocket


def declared(rest_sent, websocket_sent) -> set[str]:
    """Each sent request in the profile vocabulary's template form."""

    templates = set()
    for method, path in rest_sent:
        path = re.sub(r"^/states/[^/]+$", "/states/{entity_id}", path)
        path = re.sub(r"^/config/scene/config/[^/]+$", "/config/scene/config/{config_id}", path)
        templates.add(f"{method} /api{path}")
    templates.update(f"websocket {kind}" for kind in websocket_sent)
    return templates


class CreateGatewayRegistryGetTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_create_gateway_refuses_the_registry_get_before_any_io(self):
        built, rest, websocket = gateway(scene.SceneCreateGateway)
        with self.assertRaises(scene.SceneConfigurationContractError):
            await built.registry_detail(COVER)
        self.assertEqual(websocket.sent, [])
        self.assertEqual(rest.sent, [])

    async def test_the_create_gateway_still_lists_the_registry(self):
        built, _rest, websocket = gateway(scene.SceneCreateGateway)
        self.assertEqual(await built.registry_items(), [])
        self.assertEqual(websocket.sent, [scene.REGISTRY_LIST_COMMAND])

    async def test_the_class_comes_from_the_declared_state_read(self):
        built, rest, websocket = gateway(
            scene.SceneCreateGateway, states={COVER: state(COVER, "garage")}
        )
        self.assertEqual(await built.device_class(COVER), "garage")
        self.assertEqual(websocket.sent, [])
        self.assertEqual(rest.sent, [("GET", f"/states/{COVER}")])

    async def test_an_unresolved_class_is_protected_for_both_domains(self):
        cases = {
            "no state": {},
            "no class": {COVER: state(COVER), SENSOR: state(SENSOR)},
            # PR777-R1-02: an empty or whitespace-only class is no class.
            "empty class": {COVER: state(COVER, ""), SENSOR: state(SENSOR, "")},
            "blank class": {COVER: state(COVER, "   "), SENSOR: state(SENSOR, "   ")},
        }
        for name, states in cases.items():
            for entity_id in (COVER, SENSOR):
                with self.subTest(case=name, entity_id=entity_id):
                    built, _rest, websocket = gateway(
                        scene.SceneCreateGateway, states=states
                    )
                    reasons = await protection_reasons(built, [entity_id])
                    self.assertTrue(
                        {"device_class_unresolved", "cover_device_class_unresolved"}
                        & set(reasons),
                        reasons,
                    )
                    self.assertEqual(websocket.sent, [])

    async def test_an_unresolved_class_attempts_no_registry_command(self):
        # Unresolved on the state read alone: no registry get is even
        # attempted, so the vocabulary refusal is a second line only.
        cases = [({}, entity_id) for entity_id in (COVER, SENSOR)] + [
            ({entity_id: state(entity_id, *device_class)}, entity_id)
            for entity_id in (COVER, SENSOR)
            # PR777-R1-02: no class, an empty class and a blank class.
            for device_class in ((), ("",), ("   ",))
        ]
        for states, entity_id in cases:
            with self.subTest(states=states, entity_id=entity_id):
                built, _rest, _websocket = gateway(
                    scene.SceneCreateGateway, states=states
                )
                attempted = []
                original = built._command

                async def spy(command, original=original):
                    attempted.append(command.get("type"))
                    return await original(command)

                built._command = spy
                with self.assertRaises(scene.EntityMetadataProviderError) as caught:
                    await built.device_class(entity_id)
                self.assertEqual(caught.exception.category, "scene_device_class_unresolved")
                self.assertEqual(attempted, [])

    async def test_a_resolved_class_keeps_its_protection_outcome(self):
        built, _rest, _websocket = gateway(
            scene.SceneCreateGateway,
            states={COVER: state(COVER, "garage"), SENSOR: state(SENSOR, "smoke")},
        )
        self.assertIn("cover_device_class_garage", await protection_reasons(built, [COVER]))
        self.assertIn("safety_sensor_smoke", await protection_reasons(built, [SENSOR]))

    async def test_every_create_read_is_declared_by_the_create_profile(self):
        built, rest, websocket = gateway(
            scene.SceneCreateGateway,
            states={COVER: state(COVER, "garage"), SENSOR: state(SENSOR)},
        )
        await protection_reasons(built, [COVER, SENSOR, "light.synthetic_lamp"])
        await built.target_absent_reason(CONFIG_ID)
        await built.created_observation(CONFIG_ID)
        sent = declared(rest.sent, websocket.sent)
        self.assertTrue(sent)
        self.assertLessEqual(sent, set(SCENE_CREATE_DELETE_REQUESTS))


class UpdateGatewayUnchangedTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_update_gateway_still_reads_the_registry_class(self):
        built, rest, websocket = gateway(
            scene.SceneConfigurationGateway,
            registry_get={COVER: {"entity_id": COVER, "device_class": "garage"}},
        )
        self.assertEqual(await built.device_class(COVER), "garage")
        self.assertEqual(websocket.sent, [scene.REGISTRY_GET_COMMAND])
        self.assertEqual(rest.sent, [])
        self.assertIn(f"websocket {scene.REGISTRY_GET_COMMAND}", SCENE_CONFIGURATION_REQUESTS)


if __name__ == "__main__":
    unittest.main()
