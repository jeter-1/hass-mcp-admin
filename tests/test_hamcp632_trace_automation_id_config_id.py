"""HAMCP-632: a trace-family read called with the config id names the automation.

Seen in the beta.19 installed acceptance (3d): ``list_automation_traces``
returned ``automation_id: null`` when called with the automation's config id
(the storage id), because only an entity_id argument was echoed. Contract
drafted here, for ``list_automation_traces`` (``data.automation_id``) and
``get_automation_trace`` (``metadata.automation_id``):

* an entity_id argument is echoed as before, with no reason key;
* a config id the entity registry maps to an automation entity (its
  ``unique_id``) reports that entity_id;
* a config id the registry does not know reports null and says why in
  ``automation_id_unresolved_reason`` ("not_in_entity_registry").

Synthetic ids and a fake Core only.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hass_mcp_engineering_beta"))

from tests.test_hamcp508_incomplete_results import _trace_rows  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.trace_snapshots import runtime as runtime_module  # noqa: E402

CONFIG_ID = "1700000000001"
ENTITY_ID = "automation.synthetic_hall_light"
REGISTRY = [
    {"entity_id": ENTITY_ID, "unique_id": CONFIG_ID, "platform": "automation"},
    {"entity_id": "automation.synthetic_other", "unique_id": "1700000000002", "platform": "automation"},
    {"entity_id": "light.synthetic_hall", "unique_id": "zz-light", "platform": "hue"},
]
DETAIL = {
    "domain": "automation", "item_id": CONFIG_ID, "run_id": "run1", "state": "stopped",
    "script_execution": "finished", "last_step": "action/0",
    "timestamp": {"start": "2026-12-01T10:00:00+00:00", "finish": "2026-12-01T10:00:01+00:00"},
    "trace": {"trigger/0": [{"path": "trigger/0", "timestamp": "2026-12-01T10:00:00+00:00"}]},
}


class FakeCore:
    def __init__(self, registry=REGISTRY):
        self.registry = registry
        self.commands = []

    async def __call__(self, message):
        self.commands.append(message)
        kind = message["type"]
        if kind == "trace/list":
            return _trace_rows(2)
        if kind == "trace/get":
            return DETAIL
        if kind == "config/entity_registry/list":
            return self.registry
        if kind == "config/entity_registry/get_entries":
            by_id = {row["entity_id"]: row for row in self.registry}
            return {entity_id: by_id.get(entity_id) for entity_id in message["entity_ids"]}
        raise AssertionError(f"unexpected read {kind}")


class Reads(unittest.IsolatedAsyncioTestCase):
    async def listed(self, argument, registry=REGISTRY):
        core = FakeCore(registry)
        with patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            return json.loads(await compatibility.list_automation_traces(automation_id=argument))["data"]

    async def traced(self, argument, registry=REGISTRY):
        core = FakeCore(registry)
        with patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            return json.loads(await compatibility.get_automation_trace(
                automation_id=argument, run_id="run1"))["metadata"]


class ListAutomationTraces(Reads):
    async def test_a_config_id_the_registry_knows_reports_the_entity_id(self):
        data = await self.listed(CONFIG_ID)
        self.assertEqual(data["automation_id"], ENTITY_ID)
        self.assertNotIn("automation_id_unresolved_reason", data)

    async def test_a_config_id_the_registry_does_not_know_says_why(self):
        data = await self.listed("1700000000999")
        self.assertIsNone(data["automation_id"])
        self.assertEqual(data["automation_id_unresolved_reason"], "not_in_entity_registry")

    async def test_an_entity_id_is_echoed_as_before(self):
        data = await self.listed(ENTITY_ID)
        self.assertEqual(data["automation_id"], ENTITY_ID)
        self.assertNotIn("automation_id_unresolved_reason", data)

    async def test_the_config_id_never_resolves_to_a_non_automation_entity(self):
        registry = [{"entity_id": "light.synthetic_hall", "unique_id": CONFIG_ID, "platform": "hue"}]
        data = await self.listed(CONFIG_ID, registry)
        self.assertIsNone(data["automation_id"])
        self.assertEqual(data["automation_id_unresolved_reason"], "not_in_entity_registry")


class GetAutomationTrace(Reads):
    async def test_a_config_id_the_registry_knows_reports_the_entity_id(self):
        metadata = await self.traced(CONFIG_ID)
        self.assertEqual(metadata["automation_id"], ENTITY_ID)

    async def test_a_config_id_the_registry_does_not_know_says_why(self):
        metadata = await self.traced(CONFIG_ID, registry=[])
        self.assertNotIn("automation_id", metadata)
        self.assertEqual(metadata["automation_id_unresolved_reason"], "not_in_entity_registry")

    async def test_an_entity_id_is_echoed_as_before(self):
        metadata = await self.traced(ENTITY_ID)
        self.assertEqual(metadata["automation_id"], ENTITY_ID)
        self.assertNotIn("automation_id_unresolved_reason", metadata)


if __name__ == "__main__":
    unittest.main()
