"""HAMCP-809 (D123b, D124b), after HAMCP-860 A2: ``create_addon_restart_plan``.

The served tool keeps the beta.23 description, inputs and defaults:

- the served schema: exactly ``addon_slug`` and ``expiration_minutes``, no
  ``action`` and no item definitions, the beta.23 description, and nothing
  else accepted (``additionalProperties: false``);
- an ``action`` or write input the schema does not offer is refused before the
  service, so no other plan is made in its place;
- the dormant item types stay strict.

Every slug and value is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from pydantic import TypeAdapter, ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import governance as governance_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402
from tests.hamcp809_descriptor_changes import HAMCP809_PRIOR_DESCRIPTION  # noqa: E402

NAME = "create_addon_restart_plan"
SLUG = "local_synthetic_tool"
ACK = {
    "installed_version": "1.0.0",
    "latest_version": "1.1.0",
    "version_relation": "newer",
}
CHANGE = {"path": ["log_level"], "value": "debug"}
WRITE_ACTIONS = ("start", "stop", "update", "set_addon_options")


def served_tool():
    return get_registered_server()._tool_manager.get_tool(NAME)


def service():
    planned = Mock()
    planned.create_addon_restart_plan = AsyncMock(return_value={"plan_id": "synthetic"})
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
    def test_the_schema_is_the_beta23_schema_closed(self):
        schema = served_tool().parameters
        self.assertEqual(set(schema["properties"]), {"addon_slug", "expiration_minutes"})
        self.assertEqual(schema["required"], ["addon_slug"])
        self.assertNotIn("$defs", schema)
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(
            governance_tools.IDENTIFIER_INPUTS[NAME], ("addon_slug",)
        )

    def test_the_description_is_the_beta23_restart_text(self):
        self.assertEqual(served_tool().description, HAMCP809_PRIOR_DESCRIPTION)


class PassThroughTests(unittest.TestCase):
    def call(self, arguments):
        planned = service()
        result, _ = run({"addon_slug": SLUG, **arguments}, planned)
        self.assertNotIsInstance(result, Exception)
        planned.create_addon_restart_plan.assert_called_once()
        return json.loads(result), planned.create_addon_restart_plan.call_args.kwargs

    def test_a_restart_passes_exactly_through(self):
        reply, kwargs = self.call({})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(kwargs, {"addon_slug": SLUG, "expiration_minutes": 120})
        self.assertEqual(reply["metadata"]["operation"], "restart_addon")
        self.assertEqual(reply["metadata"]["resource_type"], "addon")

    def test_noting_the_plan_id_never_fails_a_plan_that_was_made(self):
        for created, noted in (
            ({"plan": {"plan_id": "synthetic"}}, {"addon_restart_plan_id": "synthetic"}),
            ({"plan": {"plan_id": 7}}, {}),
            ({"plan": ["plan_id"]}, {}),
            (["plan"], {}),
        ):
            with self.subTest(created=created):
                planned = service()
                planned.create_addon_restart_plan.return_value = created
                telemetry, token = begin_request()
                try:
                    with patch.object(
                        governance_tools.GOVERNANCE, "require", return_value=planned
                    ):
                        reply = asyncio.run(served_tool().run({"addon_slug": SLUG}))
                        self.assertEqual(telemetry.audit_context, noted)
                        with patch.object(
                            governance_tools, "current_telemetry", return_value=None
                        ):
                            unnoted = asyncio.run(served_tool().run({"addon_slug": SLUG}))
                finally:
                    end_request(token)
                for text in (reply, unnoted):
                    self.assertTrue(json.loads(text)["success"], text)

    def test_an_action_or_write_input_is_refused_before_the_service(self):
        for arguments in (
            *({"action": action} for action in WRITE_ACTIONS),
            {"action": "restart"},
            {"action": "update", "acknowledge_version_relation": ACK},
            {"action": "set_addon_options", "changes": [CHANGE]},
        ):
            with self.subTest(arguments=arguments):
                planned = service()
                result, calls = run({"addon_slug": SLUG, **arguments}, planned)
                self.assertEqual(calls, [])
                reply = json.loads(result)
                self.assertIs(reply["success"], False)
                self.assertEqual(reply["error_code"], "invalid_request")


class DormantItemTypeTests(unittest.TestCase):
    """The HAMCP-860 item types stay strict while they are not served."""

    def test_a_change_needs_a_strict_path_and_scalar_value(self):
        adapter = TypeAdapter(governance_tools.AddonOptionsChange)
        self.assertEqual(adapter.validate_python(CHANGE), CHANGE)
        for change in (
            {"path": [True], "value": "x"},
            {"path": ["log_level"], "value": None},
            {"path": ["log_level"], "value": b"true"},
            {"path": [], "value": "x"},
            {"path": ["a"] * 9, "value": "x"},
            {**CHANGE, "extra": "x"},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                adapter.validate_python(change)

    def test_the_acknowledgement_is_exact_and_closed(self):
        adapter = TypeAdapter(governance_tools.AddonVersionAcknowledgement)
        self.assertEqual(adapter.validate_python(ACK), ACK)
        for ack in ({**ACK, "extra": "x"}, {**ACK, "installed_version": ""},
                    {**ACK, "version_relation": 1}):
            with self.subTest(ack=ack), self.assertRaises(ValidationError):
                adapter.validate_python(ack)


if __name__ == "__main__":
    unittest.main()
