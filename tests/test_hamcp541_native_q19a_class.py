"""HAMCP-541 Q19(a) b″: the native get_entity and get_automation_config gains.

get_entity keeps Core's UTC ``last_changed``, ``last_updated`` and
``last_reported`` unchanged and puts a Home Assistant local-time copy next to
each (``<key>_local``), in ha-mcp 9.2.0's format: ``datetime.fromisoformat``, a
naive value read as UTC, ``astimezone(zone).isoformat()``, an unparseable value
left without a copy. The zone comes from Core's ``GET /config`` ``time_zone``
and is named in ``metadata.home_assistant_timezone``. Without a usable zone the
reply is the plain state with the zone ``None``: never a guessed UTC, never a
failed read.

get_automation_config accepts ``automation.<object_id>`` as well as a storage
ID. The entity form uses Core's ``automation/config`` WebSocket read; the
storage form keeps the REST config endpoint. The reply's metadata echoes the
identifier the caller passed as ``automation_id``.

Fixed-offset synthetic zones only; every value is synthetic.
"""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.errors import (  # noqa: E402
    AutomationNotFoundError,
    EntityNotFoundError,
    HomeAssistantApiError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.providers.routing import direct_ha_policy_for_tool  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, current_telemetry, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

ZONE_PLUS_3 = "Etc/GMT-3"  # POSIX sign: three hours ahead of UTC
ZONE_MINUS_5 = "Etc/GMT+5"
KEYS = ("last_changed", "last_updated", "last_reported")


def state(**overrides):
    value = {
        "entity_id": "sensor.synthetic_q19a",
        "state": "1",
        "attributes": {"friendly_name": "Synthetic Q19a", "last_triggered": "2026-11-01T09:00:00+00:00"},
        "last_changed": "2026-11-01T12:00:00.123456+00:00",
        "last_reported": "2026-11-01T12:05:00+00:00",
        "last_updated": "2026-11-01T12:01:00+00:00",
        "context": {"id": "synthetic-context", "parent_id": None, "user_id": None},
    }
    value.update(overrides)
    return value


def ha_mcp_local(value, zone):
    """ha-mcp 9.2.0 response_helpers' conversion, restated for the oracle."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo(zone)).isoformat()


class Core:
    """Fakes Core's REST: the state route and ``/config``, recorded in order."""

    def __init__(self, entity=None, *, config=None, entity_error=None, config_error=None):
        self.entity = entity
        self.config = config
        self.entity_error = entity_error
        self.config_error = config_error
        self.paths = []

    async def __call__(self, method, path, body=None, raw=False):
        assert method == "GET" and body is None and raw is False
        self.paths.append(str(path))
        if str(path) == "/config":
            if self.config_error is not None:
                # As clients/rest.py does, a Home Assistant error is recorded
                # on the request telemetry before it is raised.
                code = getattr(self.config_error, "code", None)
                if code is not None:
                    current_telemetry().error_code = code.value
                raise self.config_error
            return deepcopy(self.config)
        if self.entity_error is not None:
            raise self.entity_error
        return deepcopy(self.entity)


async def call(tool, core=None, ws=None):
    _, token = begin_request("synthetic-hamcp541-q19a")
    try:
        with patch.object(compatibility, "rest", new=core or AsyncMock(side_effect=AssertionError("no REST"))), \
                patch.object(compatibility, "ws_command", new=ws or AsyncMock(side_effect=AssertionError("no WS"))):
            reply = json.loads(await tool())
        return reply, current_telemetry()
    finally:
        end_request(token)


def get_entity(core, entity_id="sensor.synthetic_q19a"):
    return call(lambda: compatibility.get_entity(entity_id), core)


class GetEntityLocalTimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_utc_key_keeps_its_value_and_gains_a_local_copy_next_to_it(self):
        for zone in (ZONE_PLUS_3, ZONE_MINUS_5, "UTC"):
            with self.subTest(zone=zone):
                core = Core(state(), config={"time_zone": zone})
                reply, _ = await get_entity(core)
                self.assertTrue(reply["success"], reply)
                data = reply["data"]
                for key in KEYS:
                    self.assertEqual(data[key], state()[key])
                    self.assertEqual(data[f"{key}_local"], ha_mcp_local(state()[key], zone))
                order = list(data)
                for key in KEYS:
                    self.assertEqual(order.index(f"{key}_local"), order.index(key) + 1)
                self.assertEqual(reply["metadata"]["home_assistant_timezone"], zone)
                self.assertEqual(core.paths, ["/states/sensor.synthetic_q19a", "/config"])

    async def test_the_copy_is_the_zone_local_time(self):
        reply, _ = await get_entity(Core(state(), config={"time_zone": ZONE_PLUS_3}))
        self.assertEqual(reply["data"]["last_changed_local"], "2026-11-01T15:00:00.123456+03:00")
        reply, _ = await get_entity(Core(state(), config={"time_zone": ZONE_MINUS_5}))
        self.assertEqual(reply["data"]["last_changed_local"], "2026-11-01T07:00:00.123456-05:00")

    async def test_nothing_else_is_converted_or_copied(self):
        reply, _ = await get_entity(Core(state(), config={"time_zone": ZONE_PLUS_3}))
        expected = state()
        for key in KEYS:
            expected[f"{key}_local"] = reply["data"][f"{key}_local"]
        self.assertEqual(reply["data"], expected)
        self.assertEqual(reply["data"]["attributes"], state()["attributes"])

    async def test_a_naive_value_is_read_as_utc(self):
        core = Core(state(last_updated="2026-11-01T12:00:00"), config={"time_zone": ZONE_PLUS_3})
        reply, _ = await get_entity(core)
        self.assertEqual(reply["data"]["last_updated"], "2026-11-01T12:00:00")
        self.assertEqual(reply["data"]["last_updated_local"], "2026-11-01T15:00:00+03:00")

    async def test_a_value_that_is_not_a_timestamp_gets_no_copy(self):
        for bad in ("not-a-time", "", None, 1762000000, ["2026-11-01T12:00:00+00:00"], {"t": 1}):
            with self.subTest(bad=bad):
                reply, _ = await get_entity(Core(state(last_changed=bad), config={"time_zone": ZONE_PLUS_3}))
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"]["last_changed"], bad)
                self.assertNotIn("last_changed_local", reply["data"])
                self.assertIn("last_updated_local", reply["data"])
                self.assertEqual(reply["metadata"]["home_assistant_timezone"], ZONE_PLUS_3)

    async def test_an_absent_key_gets_no_copy(self):
        entity = state()
        del entity["last_reported"]
        reply, _ = await get_entity(Core(entity, config={"time_zone": ZONE_PLUS_3}))
        self.assertNotIn("last_reported_local", reply["data"])
        self.assertIn("last_changed_local", reply["data"])

    async def test_cores_own_local_key_wins(self):
        entity = state(last_changed_local="synthetic-core-value")
        reply, _ = await get_entity(Core(entity, config={"time_zone": ZONE_PLUS_3}))
        self.assertEqual(reply["data"]["last_changed_local"], "synthetic-core-value")
        self.assertEqual(list(reply["data"]).count("last_changed_local"), 1)
        self.assertEqual(reply["data"]["last_updated_local"], ha_mcp_local(state()["last_updated"], ZONE_PLUS_3))
        self.assertEqual(list(reply["data"])[-1], "last_changed_local")

    async def test_cores_own_local_key_wins_wherever_core_places_it(self):
        base = state()
        entity = {"last_changed_local": "synthetic-core-value", **base}
        reply, _ = await get_entity(Core(entity, config={"time_zone": ZONE_PLUS_3}))
        self.assertEqual(reply["data"]["last_changed_local"], "synthetic-core-value")
        expected = ["last_changed_local"]
        for key in base:
            expected.append(key)
            if key in ("last_updated", "last_reported"):
                expected.append(f"{key}_local")
        self.assertEqual(list(reply["data"]), expected)

    async def test_without_a_usable_zone_the_reply_is_the_plain_state(self):
        cases = {
            "config read fails": Core(state(), config_error=HomeAssistantUnavailableError()),
            "config read errors": Core(state(), config_error=HomeAssistantApiError(details={"status": 500})),
            "config read raises anything": Core(state(), config_error=RuntimeError("synthetic")),
            "config not a mapping": Core(state(), config=["UTC"]),
            "no time_zone": Core(state(), config={"version": "2026.11.3"}),
            "time_zone null": Core(state(), config={"time_zone": None}),
            "time_zone not a string": Core(state(), config={"time_zone": 3}),
            "time_zone empty": Core(state(), config={"time_zone": ""}),
            "time_zone unknown": Core(state(), config={"time_zone": "Synthetic/Nowhere"}),
            "time_zone traversal": Core(state(), config={"time_zone": "../../etc/passwd"}),
        }
        for name, core in cases.items():
            with self.subTest(name):
                reply, telemetry = await get_entity(core)
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], state())
                self.assertIsNone(reply["metadata"]["home_assistant_timezone"])
                self.assertEqual(reply["metadata"]["source_coverage"][0]["completeness"], "complete")
                self.assertEqual(reply["warnings"], [])
                # A soft /config failure is not recorded as the call's error.
                self.assertIsNone(telemetry.error_code)

    async def test_a_failed_state_read_never_reads_config_and_keeps_its_error(self):
        cases = (
            (EntityNotFoundError(), "entity_not_found"),
            (HomeAssistantUnavailableError(), "home_assistant_unavailable"),
        )
        for error, code in cases:
            with self.subTest(code=code):
                core = Core(entity_error=error, config={"time_zone": ZONE_PLUS_3})
                reply, telemetry = await get_entity(core)
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code)
                self.assertEqual(core.paths, ["/states/sensor.synthetic_q19a"])
                self.assertEqual(telemetry.error_code, code)

    async def test_a_state_that_is_not_a_mapping_is_returned_as_is_without_config(self):
        core = Core(["synthetic"], config={"time_zone": ZONE_PLUS_3})
        reply, _ = await get_entity(core)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"], ["synthetic"])
        self.assertIsNone(reply["metadata"]["home_assistant_timezone"])
        self.assertEqual(core.paths, ["/states/sensor.synthetic_q19a"])

    async def test_an_invalid_entity_id_reads_nothing(self):
        core = Core(state(), config={"time_zone": ZONE_PLUS_3})
        reply, _ = await get_entity(core, "sensor.synthetic/../config")
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "invalid_request")
        self.assertEqual(core.paths, [])


AUTOMATION_DOC = {
    "id": "1700000000001", "alias": "Synthetic Q19a", "description": "",
    "mode": "single", "triggers": [], "conditions": [], "actions": [],
}
# The stored document under AUTOMATION_DOC's id, distinguishable from the loaded one.
STORED_DOC = dict(AUTOMATION_DOC, description="Synthetic stored")
STORED_PATH = "/config/automation/config/1700000000001"


def ws_reply(config=AUTOMATION_DOC):
    return AsyncMock(return_value={"config": deepcopy(config)})


def stored_reply(body=STORED_DOC):
    return AsyncMock(return_value=deepcopy(body))


def automation(automation_id, core=None, ws=None):
    return call(lambda: compatibility.get_automation_config(automation_id), core, ws)


class GetAutomationConfigEntityIdTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_entity_id_with_an_id_returns_the_stored_config(self):
        ws, rest = ws_reply(), stored_reply()
        reply, telemetry = await automation("automation.synthetic_q19a", core=rest, ws=ws)
        self.assertTrue(reply["success"], reply)
        ws.assert_awaited_once_with({"type": "automation/config", "entity_id": "automation.synthetic_q19a"})
        rest.assert_awaited_once_with("GET", STORED_PATH)
        self.assertEqual(reply["data"], STORED_DOC)
        self.assertEqual(reply["metadata"]["automation_id"], "automation.synthetic_q19a")
        self.assertEqual(reply["metadata"]["config_source"], "stored")
        self.assertIsNone(telemetry.error_code)

    async def test_a_storage_id_keeps_the_rest_read(self):
        rest = stored_reply(AUTOMATION_DOC)
        reply, _ = await automation("1700000000001", core=rest)
        self.assertTrue(reply["success"], reply)
        rest.assert_awaited_once_with("GET", STORED_PATH)
        self.assertEqual(reply["data"], AUTOMATION_DOC)
        # The echo is the identifier passed; a storage ID is not resolved.
        self.assertEqual(reply["metadata"]["automation_id"], "1700000000001")
        self.assertEqual(reply["metadata"]["config_source"], "stored")

    async def test_a_yaml_automation_without_an_id_is_served_as_loaded(self):
        doc = {key: value for key, value in AUTOMATION_DOC.items() if key != "id"}
        reply, _ = await automation("automation.synthetic_yaml", ws=ws_reply(doc))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"], doc)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")

    async def test_an_id_that_is_not_a_valid_internal_id_is_served_as_loaded_without_a_stored_read(self):
        # The default REST fake fails any call: no stored read is attempted.
        for config_id in (1700000000001, None, "", "synthetic/../x", "synthetic id", "a" * 257, ["synthetic"], {"id": "x"}):
            with self.subTest(config_id=config_id):
                doc = dict(AUTOMATION_DOC, id=config_id)
                reply, _ = await automation("automation.synthetic_q19a", ws=ws_reply(doc))
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], doc)
                self.assertEqual(reply["metadata"]["config_source"], "loaded")

    async def test_the_longest_valid_id_reads_the_stored_config(self):
        config_id = "aZ09_:-" + "a" * 249
        rest = stored_reply()
        reply, _ = await automation("automation.synthetic_q19a", core=rest, ws=ws_reply(dict(AUTOMATION_DOC, id=config_id)))
        self.assertTrue(reply["success"], reply)
        # rest_path percent-encodes the id, as on the storage-id path.
        rest.assert_awaited_once_with("GET", "/config/automation/config/aZ09_%3A-" + "a" * 249)
        self.assertEqual(reply["metadata"]["config_source"], "stored")

    async def test_no_stored_config_under_the_id_serves_the_loaded_config(self):
        # The REST client reports a 404 on an automation route as
        # AutomationNotFoundError and records automation_not_found on the
        # request telemetry; the fallback serves the loaded config and puts
        # the telemetry error code back.
        async def not_found(method, path):
            current_telemetry().error_code = "automation_not_found"
            raise AutomationNotFoundError()

        rest = AsyncMock(side_effect=not_found)
        reply, telemetry = await automation("automation.synthetic_q19a", core=rest, ws=ws_reply())
        self.assertTrue(reply["success"], reply)
        rest.assert_awaited_once_with("GET", STORED_PATH)
        self.assertEqual(reply["data"], AUTOMATION_DOC)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        self.assertIsNone(telemetry.error_code)

    async def test_any_other_stored_read_failure_fails_the_call(self):
        cases = (
            (HomeAssistantApiError(details={"method": "GET", "status": 500}), "home_assistant_api_error"),
            (HomeAssistantApiError(details={"method": "GET", "status": 404}), "home_assistant_api_error"),
            (HomeAssistantUnavailableError(), "home_assistant_unavailable"),
            (EntityNotFoundError(), "entity_not_found"),
        )
        for error, code in cases:
            with self.subTest(code=code, details=error.details):
                rest = AsyncMock(side_effect=error)
                reply, telemetry = await automation("automation.synthetic_q19a", core=rest, ws=ws_reply())
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code)
                self.assertNotIn("data", reply)
                self.assertEqual(telemetry.error_code, code)

    async def test_cores_not_found_is_automation_not_found(self):
        ws = AsyncMock(side_effect=HomeAssistantApiError(details={
            "method": "WEBSOCKET", "endpoint_category": "automation/config", "status": 404,
            "provider_response_received": True,
        }))
        reply, telemetry = await automation("automation.synthetic_absent", ws=ws)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "automation_not_found")
        self.assertEqual(telemetry.error_code, "automation_not_found")

    async def test_other_websocket_failures_keep_their_error(self):
        cases = (
            (HomeAssistantApiError(details={"method": "WEBSOCKET", "status": 500}), "home_assistant_api_error"),
            (HomeAssistantApiError(details={"method": "WEBSOCKET"}), "home_assistant_api_error"),
            (HomeAssistantUnavailableError(), "home_assistant_unavailable"),
        )
        for error, code in cases:
            with self.subTest(code=code, details=error.details):
                reply, _ = await automation("automation.synthetic_q19a", ws=AsyncMock(side_effect=error))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code)

    async def test_a_malformed_websocket_result_is_an_api_error(self):
        for result in (None, [], "synthetic", {}, {"config": None}, {"config": ["synthetic"]}, {"other": {}}):
            with self.subTest(result=result):
                reply, _ = await automation("automation.synthetic_q19a", ws=AsyncMock(return_value=result))
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "home_assistant_api_error")

    async def test_a_blueprint_automation_by_entity_id_keeps_use_blueprint(self):
        # Core 2026.11.3 automation/config.py: a blueprint automation's
        # raw_config is the substituted blueprint (blueprint/models.py
        # async_substitute pops use_blueprint). The stored document under the
        # same id still names the blueprint, and that is what is returned.
        expanded = {
            "id": "1700000000002", "alias": "Synthetic blueprint instance", "mode": "single",
            "triggers": [{"trigger": "state", "entity_id": "binary_sensor.synthetic_q19a"}],
            "conditions": [], "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.synthetic"}}],
        }
        stored = {
            "id": "1700000000002", "alias": "Synthetic blueprint instance",
            "use_blueprint": {"path": "synthetic/motion_light.yaml",
                              "input": {"motion_entity": "binary_sensor.synthetic_q19a"}},
        }
        ws, rest = ws_reply(expanded), stored_reply(stored)
        reply, _ = await automation("automation.synthetic_blueprint", core=rest, ws=ws)
        self.assertTrue(reply["success"], reply)
        rest.assert_awaited_once_with("GET", "/config/automation/config/1700000000002")
        self.assertEqual(reply["data"], stored)
        self.assertIn("use_blueprint", reply["data"])
        self.assertEqual(reply["metadata"]["config_source"], "stored")

    async def test_a_blueprint_automation_without_a_stored_config_comes_back_expanded(self):
        expanded = {"id": "1700000000002", "alias": "Synthetic blueprint instance", "mode": "single",
                    "triggers": [], "conditions": [], "actions": []}
        rest = AsyncMock(side_effect=AutomationNotFoundError())
        reply, _ = await automation("automation.synthetic_blueprint", core=rest, ws=ws_reply(expanded))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"], expanded)
        self.assertNotIn("use_blueprint", reply["data"])
        self.assertEqual(reply["metadata"]["config_source"], "loaded")

    async def test_a_config_core_could_not_keep_is_an_api_error_not_an_empty_success(self):
        # Core replies {"config": None} when raw_config stayed None.
        ws = AsyncMock(return_value={"config": None})
        reply, telemetry = await automation("automation.synthetic_q19a", ws=ws)
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "home_assistant_api_error")
        self.assertEqual(reply["details"]["status"], "malformed_response")
        self.assertEqual(telemetry.error_code, "home_assistant_api_error")

    async def test_a_rest_not_found_is_unchanged(self):
        reply, _ = await automation("1700000000009", core=AsyncMock(side_effect=AutomationNotFoundError()))
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "automation_not_found")

    async def test_malformed_identifiers_are_refused_before_any_read(self):
        for value in (
            "automation.", "automation.Synthetic", "automation.synthetic.extra", "automation.synthetic/../x",
            "automation.synthetic\n", " automation.synthetic", "light.synthetic", "script.synthetic",
            "automation." + "a" * 246, "", None, ["automation.synthetic"],
        ):
            with self.subTest(value=value):
                reply, _ = await automation(value)
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], "invalid_request")
                self.assertEqual(reply["details"]["reason"], "invalid_identifier")

    async def test_the_longest_entity_id_is_accepted(self):
        value = "automation." + "a" * 245
        ws = ws_reply()
        reply, _ = await automation(value, core=stored_reply(), ws=ws)
        self.assertTrue(reply["success"], reply)
        ws.assert_awaited_once_with({"type": "automation/config", "entity_id": value})


class DescriptionAndPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tools = {tool.name: " ".join(tool.description.split())
                      for tool in await get_registered_server().list_tools()}

    async def test_get_entity_describes_the_local_copies(self):
        description = self.tools["get_entity"]
        self.assertTrue(description.startswith("Get full current state and all attributes for one entity."))
        self.assertIn("The state has no entity_category; list_entity_registry returns it.", description)
        self.assertIn("last_changed_local", description)
        self.assertIn("home_assistant_timezone", description)

    async def test_get_automation_config_describes_both_identifiers(self):
        description = self.tools["get_automation_config"]
        self.assertIn("automation.<object_id>", description)
        self.assertIn("use_blueprint", description)
        self.assertIn("metadata.config_source", description)
        self.assertIn("'stored' or 'loaded'", description)
        self.assertIn("a blueprint automation keeps its 'use_blueprint'", description)

    def test_the_direct_policies_name_the_extra_reads(self):
        self.assertIn("GET /config", direct_ha_policy_for_tool("get_entity")["justification"])
        self.assertIn("automation/config", direct_ha_policy_for_tool("get_automation_config")["justification"])
        self.assertEqual(direct_ha_policy_for_tool("get_entity")["access"], "read")
        self.assertEqual(direct_ha_policy_for_tool("get_automation_config")["access"], "read")

    def test_the_core_requirements_name_the_extra_reads(self):
        # Q26 a: GET /config is a basic REST read; Q27 b's stored read is the
        # automation config endpoint the storage-id path already used.
        self.assertEqual(static_tool_requirements("get_entity"),
                         ("core.basic_rest_read", "core.direct_entity_state_read"))
        self.assertEqual(static_tool_requirements("get_automation_config"),
                         ("core.automation_configuration_read",))


# HAMCP541-R1-H1: a configuration larger than the reply bound (60,000).
BIG_DOC = dict(
    AUTOMATION_DOC, description="d" * 40_000,
    triggers=[{"trigger": "event", "event_type": "synthetic_q19a"}],
    actions=[{"action": "synthetic.notify", "data": {"message": "m" * 40_000}}],
)
# Many small actions: the bound keeps the leading ones, in order.
LIST_DOC = dict(
    AUTOMATION_DOC,
    actions=[{"action": "synthetic.noop", "data": {"message": "m" * 900, "n": n}} for n in range(200)],
)


class GetAutomationConfigOverLimitTests(unittest.IsolatedAsyncioTestCase):
    """The public reply is never a complete read of a configuration it cut."""

    def assert_cut(self, reply, source, doc):
        self.assertTrue(reply["success"], reply)
        self.assertNotIn("response_completeness", reply)
        coverage = reply["metadata"]["source_coverage"][0]
        self.assertEqual(coverage["completeness"], "partial")
        self.assertIn("The provider response was safely bounded; inspect truncation metadata.",
                      reply["warnings"])
        data = reply["data"]
        self.assertIsInstance(data, dict)
        self.assertIs(data["response_completeness"]["truncated"], True)
        self.assertEqual(data["response_completeness"]["reason"], "response_size_limit")
        # What is kept is the configuration's own, unchanged.
        kept = {key: value for key, value in data.items() if key != "response_completeness"}
        self.assertTrue(kept)
        for key, value in kept.items():
            if key == "actions" and value != doc["actions"]:
                self.assertEqual(value, doc["actions"][:len(value)])
            else:
                self.assertEqual(value, doc[key], key)
        self.assertEqual(reply["metadata"]["config_source"], source)
        self.assertLessEqual(len(json.dumps(reply)), 60_000)
        return data

    async def test_a_storage_id_read_over_the_limit_is_cut_and_partial(self):
        reply, _ = await automation("1700000000001", core=stored_reply(BIG_DOC))
        data = self.assert_cut(reply, "stored", BIG_DOC)
        self.assertEqual(data["id"], "1700000000001")
        self.assertEqual(data["response_completeness"]["omitted_paths"], ["/actions"])

    async def test_an_entity_id_read_over_the_limit_is_cut_and_partial(self):
        ws, rest = ws_reply(BIG_DOC), stored_reply(BIG_DOC)
        reply, _ = await automation("automation.synthetic_q19a", core=rest, ws=ws)
        rest.assert_awaited_once_with("GET", STORED_PATH)
        self.assert_cut(reply, "stored", BIG_DOC)
        self.assertEqual(reply["metadata"]["automation_id"], "automation.synthetic_q19a")

    async def test_a_loaded_config_over_the_limit_is_cut_and_partial(self):
        doc = {key: value for key, value in BIG_DOC.items() if key != "id"}
        reply, _ = await automation("automation.synthetic_yaml", ws=ws_reply(doc))
        self.assert_cut(reply, "loaded", doc)

    async def test_a_long_action_list_keeps_its_leading_actions_marked(self):
        for automation_id, ws in (("1700000000001", None), ("automation.synthetic_q19a", ws_reply(LIST_DOC))):
            with self.subTest(automation_id=automation_id):
                reply, _ = await automation(automation_id, core=stored_reply(LIST_DOC), ws=ws)
                data = self.assert_cut(reply, "stored", LIST_DOC)
                marker = data["response_completeness"]
                self.assertEqual(marker["projection"], "list_first_page")
                self.assertEqual(marker["list_path"], "/actions")
                self.assertGreater(len(data["actions"]), 0)
                self.assertLess(len(data["actions"]), 200)
                self.assertEqual(marker["returned_count"], len(data["actions"]))

    async def test_nothing_of_the_configuration_left_names_no_source(self):
        doc = {"description": "d" * 80_000}
        reply, _ = await automation("1700000000001", core=stored_reply(doc))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["source_coverage"][0]["completeness"], "partial")
        self.assertEqual(set(reply["data"]), {"response_completeness"})
        self.assertNotIn("config_source", reply["metadata"])

    async def test_a_configuration_within_the_limit_is_returned_whole_and_complete(self):
        doc = dict(AUTOMATION_DOC, description="d" * 50_000)
        reply, _ = await automation("1700000000001", core=stored_reply(doc))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"], doc)
        self.assertEqual(reply["metadata"]["source_coverage"][0]["completeness"], "complete")
        self.assertEqual(reply["metadata"]["config_source"], "stored")

    def test_only_a_cut_of_the_configuration_is_rebounded(self):
        accepted = (
            {"omitted_paths": ["/data"], "omitted_paths_complete": True},
            {"omitted_paths": ["/data/actions", "/data/description"], "omitted_paths_complete": True},
            {"projection": "list_first_page", "list_path": "/data/actions"},
            {"projection": "list_first_page", "list_path": "/data"},
        )
        refused = (
            {"omitted_paths": ["/data", "/metadata"], "omitted_paths_complete": True},
            {"omitted_paths": ["/data"], "omitted_paths_complete": False},
            {"omitted_paths": [], "omitted_paths_complete": True},
            {"omitted_paths": ["/database"], "omitted_paths_complete": True},
            {"omitted_paths": [["data"]], "omitted_paths_complete": True},
            {"projection": "list_first_page", "list_path": "/metadata/source_coverage"},
            {"projection": "list_first_page"},
        )
        for cut in accepted:
            with self.subTest(cut=cut):
                self.assertTrue(compatibility._cut_only_data(dict(cut, truncated=True)))
        for cut in refused:
            with self.subTest(cut=cut):
                self.assertFalse(compatibility._cut_only_data(dict(cut, truncated=True)))

    async def test_a_reply_that_cannot_carry_the_cut_configuration_fails(self):
        # No room once the dispatcher's metadata is reserved, and a reserve
        # so small the cut configuration no longer fits: both fail the call
        # rather than return a success without the configuration.
        for reserve in (60_000, -40_000):
            with self.subTest(reserve=reserve), \
                    patch.object(compatibility, "_DISPATCH_METADATA_RESERVE", reserve):
                reply, _ = await automation("1700000000001", core=stored_reply(BIG_DOC))
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["error_code"], "internal_invariant_violation")
                self.assertNotIn("config_source", reply["metadata"])
                self.assertIsNone(reply.get("data"))


if __name__ == "__main__":
    unittest.main()
