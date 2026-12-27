"""HAMCP-168 characterization: Engineering does not serialize delegated reads.

Live 2.4.1-beta.3 evidence showed bursts of concurrent delegated `ha_search`
calls finishing together (~56 s for five, ~40 s for three) with
`completeness=partial`. These offline tests pin the Engineering side of that
path with synthetic peers: concurrent delegated reads are all in flight at
once, each completes as soon as its own upstream exchange does, and
`partial` is ha-mcp's own flag passed through, not something Engineering
derives from latency or concurrency. The lockstep itself is therefore not
reproducible here; it is attributed to the upstream ha-mcp provider.

HAMCP-501 W6 (G1, as relayed by the architect): ``ha_search`` is native, and
the delegated route is internal-only, reached only as one native search
sub-call page. The burst is pinned on a synthetic held delegated read, which
carries no reviewed completeness flag, so every call is complete however it
is held or released. ha-mcp's own ``partial`` flag on the internal search
route is pinned call by call in ``test_hamcp437_920_read_guards``
(``SearchCompleteness920Tests``).
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import inspect
import json
import unittest
from unittest.mock import patch

from tests.test_readonly_upstream_gateway import (
    FakeTransport,
    McpReadResult,
    catalog_tool,
    initialize,
    policy_entry,
    registered_tools,
)
from tests.support.retired_2_21 import lift_last_retirements_for_module


def setUpModule():
    # These tests cover the gateway class, which stays until HAMCP-652 deletes it.
    lift_last_retirements_for_module()

_BURST = 5
# Safety bound only; every assertion is event-driven. Matches the hold
# allowance of tests/test_hamcp168_health_supersession.py.
_WAIT_TIMEOUT_SECONDS = 30
# HAMCP-501 W6: a synthetic published delegated read; ha_search is internal-only.
_HELD = "ha_hamcp168_held_read"
# HAMCP-730: the unrelated read is synthetic too; ha_get_state is retired (D10).
_UNRELATED = "ha_hamcp168_unrelated_read"


class _HeldSearchTransport(FakeTransport):
    """Holds each held-read exchange until the test releases it by key."""

    def __init__(self, tools, *, partial_by_key):
        super().__init__(tools)
        self.partial_by_key = partial_by_key
        self.in_flight = 0
        self.max_in_flight = 0
        self.entered = {key: asyncio.Event() for key in partial_by_key}
        self.release = {key: asyncio.Event() for key in partial_by_key}

    async def execute_read(
        self,
        tool_name,
        arguments,
        *,
        timeout_seconds,
        catalog_validator,
        before_dispatch=None,
    ):
        self.attempts.append((tool_name, dict(arguments), timeout_seconds))
        catalog = self.catalog
        catalog_validator(catalog)
        if before_dispatch is not None:
            prepared = before_dispatch()
            if inspect.isawaitable(prepared):
                await prepared
        result = self.result
        if tool_name == _HELD:
            key = arguments["entity_id"]
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.entered[key].set()
            try:
                await self.release[key].wait()
            finally:
                self.in_flight -= 1
            result = {
                "structuredContent": {
                    "results": [{"entity_id": key}],
                    "partial": self.partial_by_key[key],
                },
                "isError": False,
            }
        self.calls.append((tool_name, dict(arguments), timeout_seconds))
        return McpReadResult(
            protocol_version=catalog.protocol_version,
            server_name=catalog.server_name,
            server_version=catalog.server_version,
            call_result=result,
            connection_latency_ms=1.0,
            tool_call_latency_ms=2.0,
        )


class ConcurrentDelegatedReadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Gateway initialization publishes its catalog into module globals;
        # restore them so later tests see the catalog they started with.
        from ha_mcp_engineering import capabilities
        for name in ("_DYNAMIC_UPSTREAM_CAPABILITIES", "_UPSTREAM_READ_GATEWAY_SUMMARY"):
            self.enterContext(patch.object(
                capabilities, name, deepcopy(getattr(capabilities, name))))
        self.keys = [f"sensor.hamcp168_{index}" for index in range(_BURST)]
        # Mixed upstream flags: Engineering reads no partial flag on this
        # read and derives none from latency, concurrency or release order.
        self.partial_by_key = {
            key: index % 2 == 0 for index, key in enumerate(self.keys)
        }
        entries = [policy_entry(_HELD), policy_entry(_UNRELATED), policy_entry("ha_search")]
        tools = [catalog_tool(entry.upstream_name) for entry in entries]
        self.transport = _HeldSearchTransport(
            tools, partial_by_key=self.partial_by_key
        )
        self.gateway, server, _ = await initialize(
            entries, tools, transport=self.transport
        )
        self.tools = registered_tools(server)
        self.search = self.tools.get(_HELD)
        self.unrelated = self.tools.get(_UNRELATED)

    async def test_burst_is_fully_concurrent_and_completes_individually(self):
        tasks = {
            key: asyncio.create_task(self.search.run({"entity_id": key}))
            for key in self.keys
        }
        # All five reach the upstream exchange together: no Engineering lock,
        # queue or semaphore admits them one at a time.
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in self.transport.entered.values())),
            timeout=_WAIT_TIMEOUT_SECONDS,
        )
        self.assertEqual(_BURST, self.transport.max_in_flight)

        # An unrelated delegated read is not queued behind the held burst.
        state = json.loads(
            await asyncio.wait_for(
                self.unrelated.run({"entity_id": "sun.sun"}),
                timeout=_WAIT_TIMEOUT_SECONDS,
            )
        )
        self.assertTrue(state["success"])
        self.assertTrue(all(not task.done() for task in tasks.values()))

        # Release in reverse order: each call returns when its own upstream
        # exchange does. Engineering does not batch or release them together.
        for key in reversed(self.keys):
            self.transport.release[key].set()
            value = json.loads(await asyncio.wait_for(
                tasks[key], timeout=_WAIT_TIMEOUT_SECONDS))
            self.assertTrue(value["success"])
            self.assertEqual("complete", value["metadata"]["completeness"])
            pending = [k for k in self.keys if not tasks[k].done()]
            self.assertEqual(self.keys[: self.keys.index(key)], pending)
        self.assertEqual(0, self.transport.in_flight)

    async def test_delegated_search_is_internal_only_and_never_published(self):
        # HAMCP-501 W6 (G1): admitted internal-only, so no public burst of
        # delegated ha_search reads exists; a direct read is refused before
        # dispatch.
        from ha_mcp_engineering.providers import upstream_read_gateway as gateway_module
        self.assertNotIn("ha_search", self.tools)
        self.assertNotIn("ha_mcp__ha_search", self.tools)
        with self.gateway._lock:
            route = self.gateway._internal["ha_search"]
        before = len(self.transport.attempts)
        reply = json.loads(await self.gateway.execute(
            exposed_name="ha_search", arguments={"entity_id": self.keys[0]},
            reviewed_schema=gateway_module._public_read_schema(
                route.entry, route.observed_tool["inputSchema"]),
            policy_entry=route.entry, admission_generation=route.generation,
            contract_fingerprint=route.contract_fingerprint,
        ))
        self.assertIs(reply["success"], False)
        self.assertEqual("prohibited_delegation", reply["details"]["failure_category"])
        self.assertEqual(before, len(self.transport.attempts))
        self.assertEqual(0, self.transport.in_flight)


class PublishedCatalogIsolationTests(unittest.TestCase):
    def test_burst_leaves_the_published_dynamic_catalog_unchanged(self):
        from ha_mcp_engineering import capabilities
        before = (capabilities.dynamic_upstream_capabilities(),
                  dict(capabilities._UPSTREAM_READ_GATEWAY_SUMMARY))
        result = unittest.TestResult()
        ConcurrentDelegatedReadTests(
            "test_burst_is_fully_concurrent_and_completes_individually").run(result)
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertEqual(before, (capabilities.dynamic_upstream_capabilities(),
                                  dict(capabilities._UPSTREAM_READ_GATEWAY_SUMMARY)))


if __name__ == "__main__":
    unittest.main()
