"""HAMCP-897: the exact-image acceptance fails when Engineering reaches ha-mcp.

``inspect_engineering`` runs here against a synthetic session, so that every
guard is seen to refuse and not only to pass. The image itself runs in the
strict-full lane.
"""

from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "scripts"), str(ROOT)]

import exact_image_read_gateway_acceptance as acceptance  # noqa: E402
from ha_mcp_engineering.version import SERVER_VERSION  # noqa: E402

runners = acceptance.runners
FORMER_READ = "ha_get_state"
WRITE = "ha_call_service"
POLICY = SimpleNamespace(tools=(
    SimpleNamespace(exposed_name=FORMER_READ, is_read_route=True),
    SimpleNamespace(exposed_name="ha_search", is_read_route=True),
    SimpleNamespace(exposed_name="ha_restart", is_read_route=False),
))


def _answer(value, *, error=False):
    return SimpleNamespace(
        isError=error, structuredContent=None,
        content=[SimpleNamespace(type="text", text=json.dumps(value))])


def _refusal(name):
    return {
        "success": False, "operation": name, "error": "UpstreamNotAdmitted",
        "details": {"reason": "upstream_not_admitted", **runners.NOTHING_SENT}}


def _health():
    routing = {name: {"home_assistant": 3} for name in acceptance.ROUTING_PROVIDER_METRICS}
    routing.update({name: 0 for name in acceptance.ROUTING_FALLBACK_METRICS})
    return {
        "success": True, "operation": "get_server_health",
        "data": {
            "server": {"version": SERVER_VERSION},
            **{name: dict(runners.RETIRED_HEALTH) for name in runners.RETIRED_HEALTH_BLOCKS},
            "provider_routing": routing,
            "fallback_count": 0,
        }}


class World:
    """One Engineering image, one peer log and one fake Home Assistant."""

    def __init__(self):
        self.peer_counts = [4, 4]
        self.stats = {"http_mutations": [], "websocket_mutations": [], "requests": 0}
        self.catalog = [
            tool.name for tool in acceptance.registered_tools(acceptance.get_registered_server()).values()]
        self.health = [_health(), _health()]
        self.refusals = {}
        self.audit = ["guide-request"]
        self.touches_home_assistant = None
        self.calls = []

    def peer_requests(self):
        return self.peer_counts.pop(0)

    async def initialize(self):
        return SimpleNamespace(serverInfo=SimpleNamespace(name="ha-engineering-beta"))

    async def call_tool(self, name, arguments):
        self.calls.append(name)
        if name == "get_server_health":
            return _answer(self.health.pop(0))
        if name == "get_audit_log":
            return _answer({"success": True, "data": self.audit})
        if name == self.touches_home_assistant:
            self.stats["requests"] += 1
        return self.refusals.get(name) or _answer(_refusal(name), error=True)


async def _inspect(world):
    real_tools = acceptance.registered_tools(acceptance.get_registered_server())
    search = real_tools.get("ha_search")

    @asynccontextmanager
    async def client(_endpoint):
        yield None, None, None

    @asynccontextmanager
    async def session(_read, _write):
        yield world

    async def catalog(_session):
        return [
            {"name": name, "inputSchema": search.parameters,
             "annotations": search.annotations.model_dump()}
            for name in world.catalog]

    async def guide(_session, _advertised):
        return {"request_id": "guide-request"}

    async def native_search(_session, _url):
        return {"partial": True}

    with (
        patch.object(acceptance, "streamablehttp_client", client),
        patch.object(acceptance, "ClientSession", session),
        patch.object(acceptance, "list_all_tools", catalog),
        patch.object(acceptance, "inspect_native_skill_guide", guide),
        patch.object(acceptance, "inspect_native_search", native_search),
        patch.object(acceptance, "engineering_readiness",
                     return_value={"http_status": 200, "ready": True}),
        patch.object(acceptance, "fixture_stats",
                     side_effect=lambda _url: copy.deepcopy(world.stats)),
    ):
        return await acceptance.inspect_engineering(
            "http://127.0.0.1:18100/mcp", "http://127.0.0.1:1/stats",
            policy=POLICY, peer_requests=world.peer_requests)


class NoPeerContactTests(unittest.IsolatedAsyncioTestCase):
    async def refused(self, world, message):
        with self.assertRaises(acceptance.AcceptanceFailure) as caught:
            await _inspect(world)
        self.assertIn(message, str(caught.exception))

    async def test_a_silent_engineering_passes_with_its_counts(self):
        world = World()
        result = await _inspect(world)
        self.assertEqual(result["peer_request_control"], 4)
        self.assertEqual(result["peer_requests_during_engineering"], 0)
        self.assertEqual(result["dynamic_tool_count"], 0)
        self.assertEqual(result["optional_exposed_tools"], [])
        # A native tool owns ha_search: only ha-mcp's alias for it is asked for.
        self.assertEqual(
            result["refused_former_delegated_names"], [FORMER_READ, "ha_mcp__ha_search"])
        for name in (FORMER_READ, "ha_mcp__ha_search", WRITE):
            self.assertIn(name, world.calls)
        self.assertNotIn("ha_search", world.calls)

    async def test_one_request_to_the_peer_fails(self):
        world = World()
        world.peer_counts = [4, 5]
        await self.refused(world, "Engineering contacted the ha-mcp peer")

    async def test_a_log_without_the_harness_requests_is_not_silence(self):
        for control in (0, None, True, "4"):
            with self.subTest(control=control):
                world = World()
                world.peer_counts = [control, control]
                await self.refused(world, "does not show the harness's own requests")
                self.assertEqual(world.calls, [])

    async def test_the_catalog_must_be_exactly_the_static_tools(self):
        for change in ("extra", "missing", "twice"):
            with self.subTest(change=change):
                world = World()
                if change == "extra":
                    world.catalog.append(FORMER_READ)
                elif change == "missing":
                    world.catalog.remove("ha_search")
                else:
                    world.catalog.append("ha_search")
                await self.refused(world, "not exactly its own static tools")

    async def test_every_health_block_must_say_retired_before_and_after(self):
        for index in (0, 1):
            for block in runners.RETIRED_HEALTH_BLOCKS:
                for value in ({"status": "unavailable"}, {"status": "retired", "count": 0}, None):
                    with self.subTest(index=index, block=block, value=value):
                        world = World()
                        world.health[index]["data"][block] = value
                        with self.assertRaises(acceptance.AcceptanceFailure):
                            await _inspect(world)

    async def test_a_former_tool_that_still_answers_fails(self):
        dispatched = _refusal(FORMER_READ)
        dispatched["details"]["upstream_attempted"] = True
        weaker = {
            "answered": _answer({"success": True, "operation": FORMER_READ}),
            "not an MCP error": _answer(_refusal(FORMER_READ)),
            "sent something": _answer(dispatched, error=True),
        }
        for label, answer in weaker.items():
            with self.subTest(answer=label):
                world = World()
                world.refusals[FORMER_READ] = answer
                await self.refused(world, "still callable")
        world = World()
        world.refusals[WRITE] = _answer({"success": True, "operation": WRITE})
        await self.refused(world, "still callable")

    async def test_a_refusal_that_reaches_home_assistant_fails(self):
        world = World()
        world.touches_home_assistant = FORMER_READ
        await self.refused(world, "reached Home Assistant")

    async def test_a_moved_gateway_or_fallback_counter_fails(self):
        for metric in acceptance.ROUTING_PROVIDER_METRICS:
            for index in (0, 1):
                with self.subTest(metric=metric, index=index):
                    world = World()
                    world.health[index]["data"]["provider_routing"][metric][
                        "upstream_read_gateway"] = 1
                    await self.refused(world, "the read gateway counted a request")
        for metric in acceptance.ROUTING_FALLBACK_METRICS:
            with self.subTest(metric=metric):
                world = World()
                world.health[1]["data"]["provider_routing"][metric] = 1
                await self.refused(world, "fallback metric changed")
        world = World()
        world.health[1]["data"]["fallback_count"] = 1
        await self.refused(world, "fallback counters changed")

    async def test_the_audit_must_show_the_served_read_and_no_token(self):
        world = World()
        world.audit = ["another-request"]
        await self.refused(world, "audit missing the native skill guide request")
        world = World()
        world.audit.append(runners.SYNTHETIC_HA_TOKEN)
        await self.refused(world, "audit reflected the Home Assistant token")

    async def test_a_mutation_in_the_fixture_fails(self):
        for kind in ("http_mutations", "websocket_mutations"):
            with self.subTest(kind=kind):
                world = World()
                world.stats[kind] = ["one"]
                await self.refused(world, "mutation reached the HA fixture")


if __name__ == "__main__":
    unittest.main()
