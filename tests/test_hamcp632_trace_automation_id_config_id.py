"""HAMCP-632: a trace-family read called with the config id names the automation.

Seen in the beta.19 installed acceptance (3d): ``list_automation_traces``
returned ``automation_id: null`` when called with the automation's config id
(the storage id), because only an entity_id argument was echoed. Contract
drafted here, for ``list_automation_traces`` (``data.automation_id``) and
``get_automation_trace`` (``metadata.automation_id``):

* an entity_id argument the registry knows is echoed as before, with no reason
  key; one it does not know is not echoed and carries no reason key either (the
  reason key is only for a config id that is not named);
* a config id the entity registry maps to an automation entity (its
  ``unique_id``) reports that entity_id;
* a config id the registry does not know reports null and says why in
  ``automation_id_unresolved_reason`` ("not_in_entity_registry");
* the registry read only names the entity: the trace store is still read
  under the config id as passed, and a registry read that fails, is malformed
  or is ambiguous never fails the trace read, it says so in the reason
  ("entity_registry_unavailable", "ambiguous_in_entity_registry").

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

from tests.support.trace_registry_lease import RegistryLease, trace_request  # noqa: E402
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
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            return json.loads(await compatibility.list_automation_traces(automation_id=argument))["data"]

    async def traced(self, argument, registry=REGISTRY):
        core = FakeCore(registry)
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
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

    async def test_an_unregistered_entity_id_is_not_echoed_and_has_no_reason_key(self):
        data = await self.listed("automation.synthetic_unregistered")
        self.assertIsNone(data["automation_id"])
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

    async def test_an_unregistered_entity_id_is_not_echoed_and_has_no_reason_key(self):
        metadata = await self.traced("automation.synthetic_unregistered")
        self.assertNotIn("automation_id", metadata)
        self.assertNotIn("automation_id_unresolved_reason", metadata)


class GetAutomationTraceFullView(Reads):
    async def full(self, argument, registry=REGISTRY):
        core = FakeCore(registry)
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            reply = json.loads(await compatibility.get_automation_trace(
                automation_id=argument, run_id="run1", view="full"))
        return reply["metadata"], core

    async def test_the_full_view_names_the_automation_for_a_config_id(self):
        metadata, core = await self.full(CONFIG_ID)
        self.assertEqual(metadata["automation_id"], ENTITY_ID)
        self.assertNotIn("automation_id_unresolved_reason", metadata)
        self.assertEqual([m["type"] for m in core.commands], ["config/entity_registry/list", "trace/get"])
        self.assertEqual(core.commands[1]["item_id"], CONFIG_ID)

    async def test_the_full_view_says_why_when_it_cannot(self):
        metadata, _ = await self.full(CONFIG_ID, registry=[])
        self.assertNotIn("automation_id", metadata)
        self.assertEqual(metadata["automation_id_unresolved_reason"], "not_in_entity_registry")

    async def test_the_full_view_echoes_an_entity_id_as_before(self):
        metadata, _ = await self.full(ENTITY_ID)
        self.assertEqual(metadata["automation_id"], ENTITY_ID)
        self.assertNotIn("automation_id_unresolved_reason", metadata)


class RegistryGuards(Reads):
    """Each guard of the lookup, one test: a mutant that drops it must fail."""

    async def both(self, registry):
        listed = await self.listed(CONFIG_ID, registry)
        traced = await self.traced(CONFIG_ID, registry)
        return listed, traced

    async def test_only_a_platform_automation_row_resolves(self):
        for row in ({"entity_id": ENTITY_ID, "unique_id": CONFIG_ID, "platform": "hue"},
                    {"entity_id": ENTITY_ID, "unique_id": CONFIG_ID},
                    {"entity_id": "light.synthetic_hall", "unique_id": CONFIG_ID, "platform": "automation"},
                    {"entity_id": "automation.Bad", "unique_id": CONFIG_ID, "platform": "automation"}):
            with self.subTest(row=row):
                listed, traced = await self.both([row])
                self.assertIsNone(listed["automation_id"])
                self.assertNotIn("automation_id", traced)
                self.assertEqual(listed["automation_id_unresolved_reason"], "not_in_entity_registry")
                self.assertEqual(traced["automation_id_unresolved_reason"], "not_in_entity_registry")

    async def test_only_the_exact_unique_id_resolves(self):
        registry = [{"entity_id": ENTITY_ID, "unique_id": CONFIG_ID + "0", "platform": "automation"},
                    {"entity_id": "automation.synthetic_x", "unique_id": CONFIG_ID[:-1], "platform": "automation"}]
        listed, _ = await self.both(registry)
        self.assertIsNone(listed["automation_id"])

    async def test_two_automation_entities_for_one_config_id_are_not_guessed(self):
        registry = [{"entity_id": ENTITY_ID, "unique_id": CONFIG_ID, "platform": "automation"},
                    {"entity_id": "automation.synthetic_copy", "unique_id": CONFIG_ID, "platform": "automation"}]
        listed, traced = await self.both(registry)
        for reply in (listed, traced):
            self.assertEqual(reply.get("automation_id"), None)
            self.assertEqual(reply["automation_id_unresolved_reason"], "ambiguous_in_entity_registry")

    async def test_a_registry_that_fails_or_is_malformed_never_fails_the_trace_read(self):
        class Broken(FakeCore):
            async def __call__(self, message):
                if message["type"] == "config/entity_registry/list":
                    self.commands.append(message)
                    raise RuntimeError("synthetic registry failure")
                return await super().__call__(message)

        for registry in ({}, "synthetic", [1], [{"entity_id": 7}]):
            with self.subTest(registry=registry):
                listed, traced = await self.both(registry)
                self.assertEqual(listed["returned"], 2)
                self.assertIsNone(listed["automation_id"])
                self.assertEqual(listed["automation_id_unresolved_reason"], "entity_registry_unavailable")
                self.assertEqual(traced["automation_id_unresolved_reason"], "entity_registry_unavailable")
        core = Broken()
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            data = json.loads(await compatibility.list_automation_traces(automation_id=CONFIG_ID))["data"]
        self.assertEqual(data["returned"], 2)
        self.assertEqual(data["automation_id_unresolved_reason"], "entity_registry_unavailable")

    async def test_the_trace_store_is_read_under_the_config_id_and_the_registry_first_and_once(self):
        for call in ("list", "get"):
            with self.subTest(call=call):
                core = FakeCore()
                with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                        patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
                    if call == "list":
                        await compatibility.list_automation_traces(automation_id=CONFIG_ID)
                    else:
                        await compatibility.get_automation_trace(automation_id=CONFIG_ID, run_id="run1")
                kinds = [message["type"] for message in core.commands]
                self.assertEqual(kinds, ["config/entity_registry/list", "trace/list" if call == "list" else "trace/get"])
                self.assertEqual(core.commands[1]["item_id"], CONFIG_ID)

    async def test_an_entity_id_argument_reads_the_entries_not_the_registry_list(self):
        core = FakeCore()
        with trace_request(), patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            await compatibility.list_automation_traces(automation_id=ENTITY_ID)
        self.assertNotIn("config/entity_registry/list", [message["type"] for message in core.commands])

    async def test_a_script_id_is_still_refused_before_any_read(self):
        core = FakeCore()
        with patch.object(compatibility, "ws_command", new=core):
            reply = json.loads(await compatibility.list_automation_traces(automation_id="script.synthetic"))
        self.assertFalse(reply["success"])
        self.assertEqual(core.commands, [])


class RegistryLeaseGuards(Reads):
    """The one registry list goes out only under its own Core lease (Cursor r1 R1-H1)."""

    async def run_list(self, lease=None, request=True):
        core = FakeCore()
        from contextlib import nullcontext
        context = trace_request(lease) if request else nullcontext()
        with context, patch.object(compatibility, "ws_command", new=core), \
                patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
            if not request:
                patcher = patch.object(compatibility, "CORE_READMISSION", new=lease)
                patcher.start()
                self.addCleanup(patcher.stop)
            data = json.loads(await compatibility.list_automation_traces(automation_id=CONFIG_ID))["data"]
        return data, [message["type"] for message in core.commands]

    async def test_the_list_is_admitted_under_the_registry_capability_only(self):
        lease = RegistryLease()
        data, kinds = await self.run_list(lease)
        self.assertEqual(kinds, ["config/entity_registry/list", "trace/list"])
        self.assertEqual(data["automation_id"], ENTITY_ID)
        self.assertEqual(lease.calls[0], ("acquire", ("core.non_device_registry_read",)))
        self.assertEqual(lease.steps(), ["acquire", "consume", "finish"])

    async def refused_without_a_list(self, lease, request=True):
        data, kinds = await self.run_list(lease, request)
        self.assertEqual(kinds, ["trace/list"])
        self.assertEqual(data["returned"], 2)
        self.assertIsNone(data["automation_id"])
        self.assertEqual(data["automation_id_unresolved_reason"], "entity_registry_unavailable")

    async def test_a_refused_acquire_sends_no_list_and_the_trace_read_still_runs(self):
        lease = RegistryLease(admit=False)
        await self.refused_without_a_list(lease)
        self.assertEqual(lease.steps(), ["acquire"])

    async def test_a_refused_consume_sends_no_list_and_the_trace_read_still_runs(self):
        lease = RegistryLease(consume=False)
        await self.refused_without_a_list(lease)
        self.assertEqual(lease.steps(), ["acquire", "consume", "release"])

    async def test_a_failed_revalidation_sends_no_list_and_the_trace_read_still_runs(self):
        lease = RegistryLease(revalidate=[False])
        await self.refused_without_a_list(lease)
        self.assertEqual(lease.steps(), ["acquire", "consume", "finish"])

    async def test_a_lease_lost_during_the_list_discards_its_reply(self):
        # Sent while admitted, then the lease no longer holds: the reply is not
        # used, so the automation is not named from it.
        lease = RegistryLease(revalidate=[True, False])
        data, kinds = await self.run_list(lease)
        self.assertEqual(kinds, ["config/entity_registry/list", "trace/list"])
        self.assertEqual(data["returned"], 2)
        self.assertIsNone(data["automation_id"])
        self.assertEqual(data["automation_id_unresolved_reason"], "entity_registry_unavailable")

    async def test_a_call_without_request_telemetry_sends_no_list(self):
        lease = RegistryLease()
        await self.refused_without_a_list(lease, request=False)
        self.assertEqual(lease.steps(), [])

    async def test_get_automation_trace_takes_the_same_lease(self):
        for lease, expected in ((RegistryLease(), ENTITY_ID), (RegistryLease(admit=False), None)):
            with self.subTest(admit=lease.admit):
                core = FakeCore()
                with trace_request(lease), patch.object(compatibility, "ws_command", new=core), \
                        patch.object(runtime_module, "TRACE_SNAPSHOTS", new=runtime_module.TraceSnapshotRuntime()):
                    metadata = json.loads(await compatibility.get_automation_trace(
                        automation_id=CONFIG_ID, run_id="run1"))["metadata"]
                self.assertEqual(metadata.get("automation_id"), expected)
                self.assertEqual("config/entity_registry/list" in [m["type"] for m in core.commands], expected is not None)
                self.assertEqual(core.commands[-1]["type"], "trace/get")
                self.assertEqual(lease.calls[0], ("acquire", ("core.non_device_registry_read",)))


if __name__ == "__main__":
    unittest.main()
