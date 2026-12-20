"""HAMCP-809 (A2): the widened ``create_addon_restart_plan`` tool surface.

The served tool takes a closed ``action`` selector (restart by default,
start, stop, update, set_addon_options), the update acknowledgement and the options
changes. This module checks the boundary only; the service and F3 behavior
of each action is covered by the ``test_hamcp809_addon_*_service`` modules:

- the served schema: the action enum and defaults, strict closed items;
- the description names each action first and discloses the password-check
  SHA-1 prefix (O14) and the by-hand update rollback;
- strict-type refusals (a bool path index, a null or object value, an extra
  key, an unknown action, an out-of-bound list) reach no service call;
- each action passes exactly through to the service with its response
  metadata operation.

Every slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import governance as governance_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

NAME = "create_addon_restart_plan"
SLUG = "local_synthetic_tool"
ACK = {
    "installed_version": "1.0.0",
    "latest_version": "1.1.0",
    "version_relation": "newer",
}
CHANGE = {"path": ["log_level"], "value": "debug"}


def served_tool():
    return get_registered_server()._tool_manager.get_tool(NAME)


def service():
    planned = Mock()
    planned.create_addon_restart_plan = Mock(return_value={"plan_id": "synthetic"})
    return planned


def run(arguments, planned):
    """Call the served tool as a client would; return (reply or error, calls)."""

    telemetry, token = begin_request()
    try:
        with patch.object(governance_tools.GOVERNANCE, "require", return_value=planned):
            try:
                return asyncio.run(served_tool().run(arguments)), planned.method_calls
            except Exception as error:  # the SDK's argument validation refusal
                return error, planned.method_calls
    finally:
        end_request(token)


class ServedSchemaTests(unittest.TestCase):
    def test_the_action_selector_is_closed_and_defaults_to_restart(self):
        schema = served_tool().parameters
        action = schema["properties"]["action"]
        self.assertEqual(action["enum"], ["restart", "start", "stop", "update", "set_addon_options"])
        self.assertEqual(action["default"], "restart")
        self.assertEqual(schema["required"], ["addon_slug"])
        self.assertIsNone(schema["properties"]["acknowledge_version_relation"]["default"])
        self.assertIsNone(schema["properties"]["changes"]["default"])

    def test_the_items_are_closed_and_bounded(self):
        defs = served_tool().parameters["$defs"]
        ack = defs["AddonVersionAcknowledgement"]
        self.assertFalse(ack["additionalProperties"])
        self.assertEqual(
            sorted(ack["required"]), ["installed_version", "latest_version", "version_relation"]
        )
        change = defs["AddonOptionsChange"]
        self.assertFalse(change["additionalProperties"])
        self.assertEqual(sorted(change["required"]), ["path", "value"])
        self.assertEqual(change["properties"]["path"]["maxItems"], 8)
        changes = served_tool().parameters["properties"]["changes"]["anyOf"][0]
        self.assertEqual((changes["minItems"], changes["maxItems"]), (1, 32))

    def test_the_description_names_each_action_and_its_disclosures(self):
        text = served_tool().description
        self.assertTrue(text.startswith("Propose one action on one exact installed add-on"))
        for heading in (
            "Restart add-on (restart)",
            "Start add-on (start) and stop add-on (stop)",
            "Update add-on (update)",
            "Set add-on options (set_addon_options)",
        ):
            self.assertIn(heading, text)
        self.assertIn("five-character SHA-1 prefix", text)
        self.assertIn("api.pwnedpasswords.com", text)
        self.assertIn("Rollback\n    is by hand from that backup", text)
        self.assertIn("never shown or written", text)
        self.assertIn("refused before any request", text)


class StrictInputRefusalTests(unittest.TestCase):
    def assertRefusedBeforeService(self, arguments):
        planned = service()
        result, calls = run({"addon_slug": SLUG, **arguments}, planned)
        if isinstance(result, Exception):
            self.assertNotIn("synthetic", str(result).replace(SLUG, ""))
        else:
            self.assertFalse(json.loads(result)["success"], result)
        self.assertEqual(calls, [], "a refused input reaches no service call")

    def test_unknown_or_non_string_actions_are_refused(self):
        for action in ("install", "uninstall", "rebuild", "RESTART", "", None, 1, True):
            with self.subTest(action=action):
                self.assertRefusedBeforeService({"action": action})

    def test_a_change_needs_a_strict_path_and_scalar_value(self):
        for change in (
            {"path": [True], "value": "x"},
            {"path": ["log_level"], "value": None},
            {"path": ["log_level"], "value": {"nested": "x"}},
            {"path": ["log_level"], "value": ["x"]},
            {"path": [], "value": "x"},
            {"path": ["a"] * 9, "value": "x"},
            {"path": [1.5], "value": "x"},
            {"path": ["log_level"]},
            {"value": "x"},
            {**CHANGE, "extra": "x"},
        ):
            with self.subTest(change=change):
                self.assertRefusedBeforeService({"action": "set_addon_options", "changes": [change]})

    def test_a_boolean_value_comes_only_from_a_real_boolean(self):
        # The arguments are validated in Python mode, where a lax bool would
        # coerce bytes such as b"true" or b"1" to True; the strict union
        # refuses them, so no stored option becomes a boolean by coercion.
        for value in (b"true", b"1", b"false", b"0"):
            with self.subTest(value=value):
                self.assertRefusedBeforeService(
                    {"action": "set_addon_options", "changes": [{"path": ["log_level"], "value": value}]}
                )

    def test_the_change_list_is_bounded(self):
        for changes in ([], [CHANGE] * 33, CHANGE, "log_level"):
            with self.subTest(size=len(changes)):
                self.assertRefusedBeforeService({"action": "set_addon_options", "changes": changes})

    def test_the_acknowledgement_is_exact_and_closed(self):
        for ack in (
            {**ACK, "extra": "x"},
            {key: value for key, value in ACK.items() if key != "version_relation"},
            {**ACK, "installed_version": ""},
            {**ACK, "latest_version": "9" * 65},
            {**ACK, "version_relation": 1},
            "newer",
        ):
            with self.subTest(ack=ack):
                self.assertRefusedBeforeService(
                    {"action": "update", "acknowledge_version_relation": ack}
                )


class PassThroughTests(unittest.TestCase):
    def call(self, arguments):
        planned = service()
        result, _ = run({"addon_slug": SLUG, **arguments}, planned)
        self.assertNotIsInstance(result, Exception)
        planned.create_addon_restart_plan.assert_called_once()
        return json.loads(result), planned.create_addon_restart_plan.call_args.kwargs

    def test_the_default_action_is_restart(self):
        reply, kwargs = self.call({})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(
            kwargs,
            {
                "addon_slug": SLUG,
                "action": "restart",
                "acknowledge_version_relation": None,
                "changes": None,
                "expiration_minutes": 120,
            },
        )
        self.assertEqual(reply["metadata"]["operation"], "restart_addon")

    def test_each_action_names_its_operation(self):
        for action, operation in governance_tools.ADDON_ACTION_OPERATIONS.items():
            with self.subTest(action=action):
                reply, kwargs = self.call({"action": action})
                self.assertEqual(kwargs["action"], action)
                self.assertEqual(reply["metadata"]["operation"], operation)
                self.assertEqual(reply["metadata"]["resource_type"], "addon")

    def test_update_passes_the_acknowledgement_exactly(self):
        _, kwargs = self.call({"action": "update", "acknowledge_version_relation": ACK})
        self.assertEqual(kwargs["acknowledge_version_relation"], ACK)
        self.assertIs(type(kwargs["acknowledge_version_relation"]), dict)
        self.assertIsNone(kwargs["changes"])

    def test_set_addon_options_passes_each_change_exactly(self):
        changes = [
            CHANGE,
            {"path": ["servers", 0, "port"], "value": 8080},
            {"path": ["verbose"], "value": False},
            {"path": ["ratio"], "value": 0.5},
        ]
        _, kwargs = self.call({"action": "set_addon_options", "changes": changes})
        self.assertEqual(kwargs["changes"], changes)
        for sent in kwargs["changes"]:
            self.assertEqual(set(sent), {"path", "value"})
            self.assertIs(type(sent["path"]), list)
        self.assertIs(type(kwargs["changes"][2]["value"]), bool)
        self.assertIs(type(kwargs["changes"][1]["path"][1]), int)
        self.assertIsNone(kwargs["acknowledge_version_relation"])

    def test_a_mismatched_combination_is_left_to_the_service(self):
        # The service refuses combinations before any request
        # (test_hamcp809_addon_*_service); the tool passes them unchanged.
        _, kwargs = self.call({"action": "restart", "changes": [CHANGE]})
        self.assertEqual(kwargs["changes"], [CHANGE])


if __name__ == "__main__":
    unittest.main()
