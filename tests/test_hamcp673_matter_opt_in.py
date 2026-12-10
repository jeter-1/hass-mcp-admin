"""HAMCP-673 (D32/D74): the Matter diagnostics opt-in on ``list_devices``.

Josh's D32 admits one Matter node's diagnostics only when a caller asks for
them, one device per call. The reviewed read is
``CoreReadSession.matter_node_diagnostics`` (HAMCP-601, #675). The architect's
ruling for this row puts the opt-in on ``list_devices`` as
``include_matter_diagnostics`` (no new tool): honoured only on an exact
single-device lookup (``device_id`` or ``entity_id``); with a query, a filter, a
cursor or no lookup it is a typed refusal before any Core read.

Pinned here: never by default, one ``matter/node_diagnostics`` per call and
never in a loop, only for a device whose identifiers name the ``matter``
domain, a typed outcome (never "complete") when Core cannot serve the node, and
no command beyond the two registry reads and the one diagnostics read. The
reply key and its closed status words are this PR's choice for review.

Synthetic Core fakes only; nothing is contacted.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

from test_hamcp481_core_reads import SyntheticCore  # noqa: E402
from test_hamcp592_device_reads import core_device, core_entity  # noqa: E402

from ha_mcp_engineering.errors import (  # noqa: E402
    AuthorizationError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.search.core_reads import CoreReadSession  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402
from ha_mcp_engineering.tools.search import SEARCH  # noqa: E402

DEVICE_LIST = "config/device_registry/list"
ENTITY_LIST = "config/entity_registry/list"
MATTER = "matter/node_diagnostics"
MATTER_ID = "0123456789abcdef0123456789abcdef"
OTHER_MATTER_ID = "fedcba9876543210fedcba9876543210"
MATTER_ENTITY = "light.synthetic_matter"
ZHA_ENTITY = "light.synthetic_zha"

MATTER_DEVICE = core_device(MATTER_ID, identifiers=[("matter", "deviceid_SYNTHETIC-1")],
                            manufacturer="SyntheticCo")
OTHER_MATTER_DEVICE = core_device(OTHER_MATTER_ID, identifiers=[("matter", "deviceid_SYNTHETIC-2")])
ZHA_DEVICE = core_device("synthetic-zha", identifiers=[("zha", "00:11:22:33:44:55:66:77")])
ENTITIES = [core_entity(MATTER_ENTITY, MATTER_ID, platform="matter"),
            core_entity(ZHA_ENTITY, "synthetic-zha", platform="zha")]
DIAGNOSTICS = {
    "node_id": 12, "network_type": "wifi", "node_type": "end_device",
    "network_name": "SyntheticNet", "ip_adresses": ["192.0.2.10"],
    "mac_address": "00:11:22:33:44:55", "available": True,
    "active_fabrics": [{"fabric_index": 1, "fabric_id": 4660, "vendor_id": 4874,
                        "vendor_name": "SyntheticCo", "fabric_label": "Home"}],
    "active_fabric_index": 1,
}
STATUSES = {"complete", "partial", "unavailable", "not_applicable"}
ALLOWED_COMMANDS = {DEVICE_LIST, ENTITY_LIST, MATTER}


class SyntheticSocket:
    """The one WebSocket client ``list_devices`` and the Core read session share."""

    def __init__(self, matter):
        self.matter = matter
        self.sent: list[dict] = []

    async def command(self, payload):
        self.sent.append(deepcopy(payload))
        kind = payload["type"]
        if kind == DEVICE_LIST:
            return deepcopy([MATTER_DEVICE, OTHER_MATTER_DEVICE, ZHA_DEVICE])
        if kind == ENTITY_LIST:
            return deepcopy(ENTITIES)
        if kind == MATTER:
            value = self.matter(payload) if callable(self.matter) else self.matter
            if isinstance(value, BaseException):
                raise value
            return deepcopy(value)
        raise AssertionError(f"unexpected WebSocket command {payload}")

    async def command_batch(self, payloads):
        raise AssertionError(f"unexpected batch {payloads}")

    @property
    def matter_calls(self):
        return [item for item in self.sent if item["type"] == MATTER]


class _NoRest:
    """The REST client the diagnostics read never uses."""

    async def request(self, *args, **kwargs):
        raise AssertionError("the Matter read must not use REST")


class OptInCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = SyntheticSocket(DIAGNOSTICS)
        self.core = SyntheticCore()
        self.authorized = True
        telemetry, token = begin_request("synthetic-hamcp673")
        telemetry.caller_id = "synthetic_authenticated_caller"
        telemetry.core_dispatch_authorizer = lambda: self.authorized
        self.addCleanup(end_request, token)

    def session_factory(self, reads):
        """The factory ``application.py`` configures, over the synthetic clients."""
        return CoreReadSession(_NoRest(), self.socket, self.core, reads)

    def session_factory_patch(self):
        return patch.object(SEARCH, "session_factory", new=self.session_factory)

    async def call(self, **arguments):
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket), \
                self.session_factory_patch():
            return json.loads(await compatibility.list_devices(**arguments))

    async def call_registered(self, **arguments):
        """The registered tool on the SDK's own argument validation."""
        tool = compatibility.mcp._tool_manager.get_tool("list_devices")
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket), \
                self.session_factory_patch():
            return json.loads(await tool.fn_metadata.call_fn_with_arg_validation(
                tool.fn, tool.is_async, arguments, None))

    async def refused(self, field, reason, **arguments):
        reply = await self.call(**arguments)
        self.assertIs(reply["success"], False, reply)
        self.assertEqual((reply["error"], reply["error_code"]),
                         (GovernanceError.__name__, ErrorCode.VALIDATION_FAILURE.value))
        self.assertEqual(reply["details"], {"field": field, "reason": reason})
        self.assertEqual(self.socket.sent, [], "a refusal happens before any Core read")

    def assertOnlyReviewedCommands(self):
        self.assertLessEqual({item["type"] for item in self.socket.sent}, ALLOWED_COMMANDS)


class DefaultOffTests(OptInCase):
    async def test_a_matter_device_lookup_without_the_opt_in_sends_no_matter_command(self):
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY},
                       {"device_id": MATTER_ID, "include_matter_diagnostics": False},
                       {"device_id": MATTER_ID, "detail_level": "full"}):
            with self.subTest(lookup=lookup):
                self.socket.sent.clear()
                reply = await self.call(**lookup)
                self.assertIs(reply["success"], True, reply)
                self.assertNotIn("matter_diagnostics", reply["data"])
                self.assertEqual(self.socket.matter_calls, [])

    async def test_a_plain_list_never_reads_matter(self):
        reply = await self.call()
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(self.socket.matter_calls, [])
        self.assertNotIn("matter_diagnostics", reply["data"])


class OptInReadTests(OptInCase):
    async def test_a_device_id_lookup_reads_one_node_once_with_the_registry_id(self):
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(self.socket.matter_calls, [{"type": MATTER, "device_id": MATTER_ID}])
        block = reply["data"]["matter_diagnostics"]
        self.assertEqual(block["status"], "complete")
        self.assertEqual(block["value"]["network_type"], "wifi")
        self.assertEqual(block["value"]["ip_addresses"], ["192.0.2.10"])
        self.assertNotIn("node_id", block["value"])
        # The registry row still serves, with its own errors and lookup keys.
        self.assertEqual(reply["data"]["queried_by"], "device_id")
        self.assertEqual(reply["data"]["errors"], [])
        self.assertOnlyReviewedCommands()

    async def test_an_entity_id_lookup_reads_the_device_that_entity_belongs_to(self):
        reply = await self.call(entity_id=MATTER_ENTITY, include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(self.socket.matter_calls, [{"type": MATTER, "device_id": MATTER_ID}])
        self.assertEqual(reply["data"]["queried_by"], "entity_id")
        self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "complete")

    async def test_full_detail_with_the_opt_in_is_still_one_read_never_a_loop(self):
        reply = await self.call(device_id=MATTER_ID, detail_level="full",
                                include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(len(self.socket.matter_calls), 1)
        self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "complete")
        self.assertOnlyReviewedCommands()

    async def test_a_thread_node_keeps_the_withheld_reason_the_read_projects(self):
        self.socket.matter = dict(DIAGNOSTICS, network_type="thread", ip_adresses=["fd00::1"])
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        value = reply["data"]["matter_diagnostics"]["value"]
        self.assertIsNone(value["ip_addresses"])
        self.assertEqual(value["ip_addresses_withheld"], "thread_mesh_local_withheld")
        self.assertNotIn("fd00::1", json.dumps(reply))

    async def test_two_calls_are_two_reads_and_nothing_is_cached_across_them(self):
        for _ in range(2):
            await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        await self.call(device_id=OTHER_MATTER_ID, include_matter_diagnostics=True)
        self.assertEqual([item["device_id"] for item in self.socket.matter_calls],
                         [MATTER_ID, MATTER_ID, OTHER_MATTER_ID])


class DriftTests(OptInCase):
    async def test_a_drifted_field_is_partial_with_field_drift_never_complete(self):
        # HAMCP673-R1-02: the projection's drift report must reach the reply.
        self.socket.matter = dict(DIAGNOSTICS, mac_address="not-a-mac")
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        block = reply["data"]["matter_diagnostics"]
        self.assertEqual(block["status"], "partial")
        self.assertNotEqual(block["status"], "complete")
        self.assertEqual(block["partial"], ["field_drift"])
        self.assertIn("dropped", block)
        self.assertNotIn("not-a-mac", json.dumps(block["value"]))
        self.assertEqual(len(self.socket.matter_calls), 1)


class NotApplicableTests(OptInCase):
    async def test_a_device_that_is_not_a_matter_node_sends_no_matter_command(self):
        reply = await self.call(device_id="synthetic-zha", include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(self.socket.matter_calls, [])
        self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "not_applicable")
        self.assertNotIn("value", reply["data"]["matter_diagnostics"])

    async def test_an_entity_of_a_non_matter_device_sends_no_matter_command(self):
        reply = await self.call(entity_id=ZHA_ENTITY, include_matter_diagnostics=True)
        self.assertEqual(self.socket.matter_calls, [])
        self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "not_applicable")

    async def test_an_unknown_device_names_its_miss_and_sends_no_matter_command(self):
        reply = await self.call(device_id="synthetic-absent", include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        self.assertTrue(reply["data"]["errors"])
        self.assertEqual(self.socket.matter_calls, [])
        self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "not_applicable")


class RefusalTests(OptInCase):
    async def test_the_opt_in_without_an_exact_lookup_is_refused_before_any_read(self):
        await self.refused("include_matter_diagnostics", "requires_exact_lookup",
                           include_matter_diagnostics=True)

    async def test_the_opt_in_with_a_query_or_a_filter_is_refused_before_any_read(self):
        for change in ({"query": "synthetic"}, {"area_id": "synthetic_kitchen"},
                       {"integration": "matter"}, {"manufacturer": "SyntheticCo"}):
            with self.subTest(change=change):
                self.socket.sent.clear()
                await self.refused("include_matter_diagnostics", "requires_exact_lookup",
                                   include_matter_diagnostics=True, **change)

    async def test_the_opt_in_with_an_exact_lookup_and_a_filter_is_refused_before_any_read(self):
        # HAMCP673-R1-03: the lookup-exclusivity refusal comes first; the opt-in
        # never turns a lookup plus a filter into a Matter read.
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY}):
            for change in ({"query": "synthetic"}, {"area_id": "synthetic_kitchen"},
                           {"integration": "matter"}, {"manufacturer": "SyntheticCo"}):
                with self.subTest(lookup=lookup, change=change):
                    self.socket.sent.clear()
                    (field,) = change
                    await self.refused(field, "not_allowed_with_lookup",
                                       include_matter_diagnostics=True, **lookup, **change)
                    self.assertEqual(self.socket.matter_calls, [])

    async def test_the_opt_in_with_a_cursor_is_refused_before_any_read(self):
        await self.refused("include_matter_diagnostics", "requires_exact_lookup",
                           include_matter_diagnostics=True, cursor="synthetic-cursor")
        self.socket.sent.clear()
        await self.refused("include_matter_diagnostics", "requires_exact_lookup",
                           device_id=MATTER_ID, include_matter_diagnostics=True,
                           cursor="synthetic-cursor")

    async def test_the_two_lookups_together_stay_refused_as_before(self):
        await self.refused("entity_id", "exclusive_with_device_id", device_id=MATTER_ID,
                           entity_id=MATTER_ENTITY, include_matter_diagnostics=True)

    async def test_only_a_real_boolean_opts_in(self):
        for value in ("true", "True", 1, 0, None, [], {}):
            with self.subTest(value=value):
                self.socket.sent.clear()
                await self.refused("include_matter_diagnostics", "invalid",
                                   device_id=MATTER_ID, include_matter_diagnostics=value)


class CoercedFormTests(OptInCase):
    """HAMCP673-R1-01: the SDK coerces a declared bool, so the flag arrives raw."""

    COERCED = ("true", "True", "TRUE", "yes", "on", "1", 1)

    async def test_the_schema_type_stays_boolean(self):
        tool = compatibility.mcp._tool_manager.get_tool("list_devices")
        self.assertEqual(tool.parameters["properties"]["include_matter_diagnostics"],
                         {"default": False, "title": "Include Matter Diagnostics",
                          "type": "boolean"})

    async def test_a_coerced_form_is_refused_as_invalid_and_sends_no_command(self):
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY}):
            for value in self.COERCED:
                with self.subTest(lookup=lookup, value=value):
                    self.socket.sent.clear()
                    reply = await self.call_registered(include_matter_diagnostics=value, **lookup)
                    self.assertIs(reply["success"], False, reply)
                    self.assertEqual(reply["details"],
                                     {"field": "include_matter_diagnostics", "reason": "invalid"})
                    self.assertEqual(self.socket.sent, [])

    async def test_the_lease_predicate_stays_raw_so_a_coerced_form_leases_nothing_extra(self):
        from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY}):
            plain = set(static_tool_requirements("list_devices", dict(lookup)))
            for value in self.COERCED:
                with self.subTest(lookup=lookup, value=value):
                    self.assertEqual(
                        set(static_tool_requirements(
                            "list_devices", {**lookup, "include_matter_diagnostics": value})),
                        plain)
            self.assertIn("core.basic_websocket_read", set(static_tool_requirements(
                "list_devices", {**lookup, "include_matter_diagnostics": True})))

    async def test_json_true_on_the_registered_tool_still_reads_once(self):
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY}):
            with self.subTest(lookup=lookup):
                self.socket.sent.clear()
                reply = await self.call_registered(include_matter_diagnostics=True, **lookup)
                self.assertIs(reply["success"], True, reply)
                self.assertEqual(reply["data"]["matter_diagnostics"]["status"], "complete")
                self.assertEqual(len(self.socket.matter_calls), 1)


class TypedOutcomeTests(OptInCase):
    """A Matter node Core cannot serve is never reported as complete."""

    async def assertTyped(self, failure, reason):
        self.socket.matter = failure
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        # The device row still serves: the diagnostics outcome is its own block.
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(reply["data"]["errors"], [])
        block = reply["data"]["matter_diagnostics"]
        self.assertEqual((block["status"], block.get("reason")), ("unavailable", reason))
        self.assertNotIn("value", block)
        self.assertEqual(len(self.socket.matter_calls), 1, "no retry")

    async def test_a_node_core_cannot_serve_is_unavailable_with_a_typed_reason(self):
        for failure, reason in (
            (HomeAssistantTimeoutError("synthetic"), "timeout"),
            (HomeAssistantUnavailableError("synthetic"), "home_assistant_unavailable"),
            (HomeAssistantApiError("synthetic node not found"), "command_failed"),
            (AuthorizationError("synthetic"), "permission_failure"),
            (RuntimeError("synthetic internals must not leak"), "source_unavailable"),
        ):
            with self.subTest(reason=reason):
                self.socket.sent.clear()
                await self.assertTyped(failure, reason)

    async def test_a_reply_that_is_not_a_node_is_unavailable_never_complete(self):
        for raw in (None, [], "wifi", {"node_type": "end_device"}):
            with self.subTest(raw=raw):
                self.socket.sent.clear()
                await self.assertTyped(raw, "invalid_response")

    async def test_failure_text_never_reaches_the_reply(self):
        self.socket.matter = RuntimeError("synthetic-secret-token internals")
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertNotIn("synthetic-secret-token", json.dumps(reply))

    async def test_the_status_is_always_one_of_the_closed_words(self):
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertIn(reply["data"]["matter_diagnostics"]["status"], STATUSES)


class AuthorityTests(OptInCase):
    """The read runs under the call's own Core authority, and fails closed."""

    async def assertAuthorityRefused(self):
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertEqual(self.socket.matter_calls, [])
        # The registry row is still served; the diagnostics outcome is its own block.
        self.assertIs(reply["success"], True, reply)
        self.assertEqual([row["id"] for row in reply["data"]["devices"]], [MATTER_ID])
        self.assertEqual(reply["data"]["matter_diagnostics"],
                         {"status": "unavailable", "reason": "authority_unavailable"})

    async def test_an_unavailable_websocket_capability_gives_a_typed_outcome_and_no_read(self):
        self.core.unavailable = {"core.basic_websocket_read"}
        await self.assertAuthorityRefused()

    async def test_a_retired_dispatch_lease_gives_a_typed_outcome_never_complete(self):
        self.authorized = False
        await self.assertAuthorityRefused()

    async def test_no_authority_context_gives_a_typed_outcome_and_no_read(self):
        telemetry, token = begin_request("synthetic-hamcp673-anonymous")
        telemetry.caller_id = None
        try:
            await self.assertAuthorityRefused()
        finally:
            end_request(token)

    async def test_an_unconfigured_session_factory_gives_a_typed_outcome_and_no_read(self):
        with patch.object(SEARCH, "session_factory", new=None), \
                patch.object(compatibility, "WEBSOCKET_CLIENT", new=self.socket):
            reply = json.loads(await compatibility.list_devices(
                device_id=MATTER_ID, include_matter_diagnostics=True))
        self.assertEqual(self.socket.matter_calls, [])
        self.assertIs(reply["success"], True, reply)
        self.assertEqual(reply["data"]["matter_diagnostics"],
                         {"status": "unavailable", "reason": "authority_unavailable"})

    async def test_the_session_declares_only_the_one_diagnostics_read(self):
        reply = await self.call(device_id=MATTER_ID, include_matter_diagnostics=True)
        self.assertIs(reply["success"], True, reply)
        for requirements in self.core.route_calls:
            self.assertEqual(requirements, ("core.basic_websocket_read",))


class NoOtherReachTests(OptInCase):
    async def test_no_command_beyond_the_reviewed_three_is_ever_sent(self):
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY},
                       {"device_id": "synthetic-zha"}, {"device_id": "synthetic-absent"}):
            await self.call(include_matter_diagnostics=True, **lookup)
        self.assertOnlyReviewedCommands()
        forbidden = {"matter/ping_node", "matter/interview_node", "matter/commission",
                     "matter/set_thread", "matter/remove_matter_fabric",
                     "matter/open_commissioning_window", "matter/network_topology"}
        self.assertFalse(forbidden & {item["type"] for item in self.socket.sent})

    async def test_the_public_signature_adds_only_the_one_boolean(self):
        import inspect
        parameters = inspect.signature(compatibility.list_devices).parameters
        self.assertIn("include_matter_diagnostics", parameters)
        parameter = parameters["include_matter_diagnostics"]
        self.assertIs(parameter.default, False)
        self.assertEqual(list(parameters)[:9], [
            "query", "limit", "cursor", "device_id", "entity_id", "area_id", "integration",
            "manufacturer", "detail_level"])


class LeaseRequirementTests(unittest.TestCase):
    """The call's Core lease names every capability the opt-in read uses.

    ``authorize_core_dispatch`` (routing.py) consumes and revalidates the leases
    acquired for the call's static requirements; it does not look at which
    command is dispatched. So a lease without ``core.basic_websocket_read``
    would still pass the call-level check for ``matter/node_diagnostics``, and
    only the session's own route-status check would stand between the read and a
    capability the call never leased. The opt-in call therefore holds it, as the
    HAMCP-592 B5 automation-entity form does.
    """

    def requirements(self, **arguments):
        from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements
        return set(static_tool_requirements("list_devices", arguments))

    def test_the_opt_in_lookup_leases_the_websocket_read_with_the_registry_reads(self):
        for lookup in ({"device_id": MATTER_ID}, {"entity_id": MATTER_ENTITY}):
            with self.subTest(lookup=lookup):
                self.assertEqual(
                    self.requirements(include_matter_diagnostics=True, **lookup),
                    {"core.direct_device_registry_read", "core.non_device_registry_read",
                     "core.basic_websocket_read"})

    def test_a_lookup_without_the_opt_in_keeps_its_two_registry_requirements(self):
        for extra in ({}, {"include_matter_diagnostics": False}):
            with self.subTest(extra=extra):
                self.assertEqual(self.requirements(device_id=MATTER_ID, **extra),
                                 {"core.direct_device_registry_read", "core.non_device_registry_read"})

    def test_a_plain_list_never_leases_the_websocket_read(self):
        self.assertEqual(self.requirements(), {"core.direct_device_registry_read"})
        # A refused call (no exact lookup) reads nothing, so it leases nothing extra.
        self.assertEqual(self.requirements(include_matter_diagnostics=True),
                         {"core.direct_device_registry_read"})


if __name__ == "__main__":
    unittest.main()
