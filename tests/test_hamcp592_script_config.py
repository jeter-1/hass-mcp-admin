"""HAMCP-592 PR-5 (2.14.0 B5): native ``get_script_config``.

The parity rows against ha-mcp 9.2.0's ``ha_config_get_script`` are pinned in
``test_hamcp592_parity_matrix`` (A4). This module pins each guard by class:

- the input: a script key or ``script.<key>``, refused before any read and
  never reflected;
- the storage key and category: read only under the tool's own Core lease
  (``compatibility._under_enrichment_lease``, as ``get_automation_config``);
  not admitted, the key passed is read and nothing leased is served;
- the stored body, then the loaded config when nothing is stored (a 404 only);
  a script in neither place is entity_not_found;
- ``config_hash``: over a stored body only, withheld with a closed reason for
  a loaded body or one the reply redacts (B6);
- routing: Engineering-native, no fallback, a closed policy, its own Core
  requirement; the provider is never the upstream gateway.

Synthetic values only.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from test_hamcp541_parity_matrix import FakeCore  # noqa: E402

from ha_mcp_engineering import capabilities, secret_paths  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.providers import routing as provider_routing  # noqa: E402
from ha_mcp_engineering.providers.models import ProviderCapability  # noqa: E402
from ha_mcp_engineering.providers.routing import CapabilityRoute  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools import script_config  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

KEY = "gateway_fixture"
ENTITY_ID = "script.gateway_fixture"
STORED = f"/config/script/config/{KEY}"
# The stored body of ha-mcp 9.2.0's row_6_script fixture, without the category
# ha-mcp injects; its config_hash is the fixture's.
BODY = {"alias": "Gateway Fixture Script", "description": "Synthetic read-only acceptance script.",
        "mode": "single", "sequence": []}
BODY_HASH = "69cdb2b38b8ec66a"
LOADED = {"alias": "Synthetic YAML Script", "sequence": [{"delay": {"seconds": 1}}]}
CATEGORY = "01SYNTHETIC"
SECRET = "Synthetic592ScriptPathQx7"


def entry(entity_id=ENTITY_ID, unique_id=KEY, platform="script", categories=None):
    """One synthetic ``config/entity_registry/get_entries`` value in Core's shape."""
    return {"entity_id": entity_id, "unique_id": unique_id, "platform": platform,
            "categories": {"script": CATEGORY} if categories is None else categories,
            "aliases": [], "labels": [], "options": {}}


def entries(value=None, entity_id=ENTITY_ID):
    return {entity_id: entry(entity_id) if value is None else value}


def not_found(method="GET", category="script_config"):
    return HomeAssistantApiError(details={"status": 404, "method": method, "endpoint_category": category,
                                          "provider_response_received": True})


class Lease(FakeCore):
    """A lease whose consume or revalidate can refuse."""

    def __init__(self, admit=True, consume=True, revalidate=None):
        super().__init__(admit)
        self.consume_ok, self.revalidations = consume, revalidate

    def consume(self, authority):
        super().consume(authority)
        return "synthetic-commits" if self.consume_ok else None

    def revalidate(self, authority, commits):
        if self.revalidations is None:
            return True
        return self.revalidations.pop(0) if self.revalidations else False


def steps(lease):
    return [call[0] for call in lease.calls]


async def run(script_id=ENTITY_ID, *, rest=None, frames=None, lease=None, call=None):
    """``get_script_config`` with Core faked; returns (reply, REST mock, WS mock, telemetry).

    ``rest`` maps a path to its body, or to an exception the REST client raises
    after marking the call's error the way the real client does. ``frames`` maps
    a WebSocket type to its reply, an exception, or a coroutine function of the
    frame. Anything else fails the test.
    """
    rest = {STORED: BODY} if rest is None else rest
    frames = {"config/entity_registry/get_entries": entries()} if frames is None else frames

    async def read(method, path, *args, **kwargs):
        if str(path) not in rest:
            raise AssertionError(f"unexpected REST read {path}")
        value = rest[str(path)]
        if isinstance(value, Exception):
            telemetry.error_code = value.code.value
            raise value
        return deepcopy(value)

    async def command(payload, *args, **kwargs):
        if payload["type"] not in frames:
            raise AssertionError(f"unexpected WebSocket read {payload}")
        value = frames[payload["type"]]
        if isinstance(value, Exception):
            telemetry.error_code = value.code.value
            raise value
        if callable(value):
            return await value(payload)
        return deepcopy(value)

    rest_mock, ws_mock = AsyncMock(side_effect=read), AsyncMock(side_effect=command)
    telemetry, token = begin_request("synthetic-hamcp592-pr5")
    try:
        with patch.object(compatibility, "rest", new=rest_mock), \
                patch.object(compatibility, "ws_command", new=ws_mock), \
                patch.object(compatibility, "CORE_READMISSION", new=lease or Lease()):
            rendered = await (call or (lambda: script_config.get_script_config(script_id)))()
        return json.loads(rendered), rest_mock, ws_mock, telemetry
    finally:
        end_request(token)


def paths(rest):
    return [str(call.args[1]) for call in rest.await_args_list]


def types(ws):
    return [call.args[0]["type"] for call in ws.await_args_list]


def tool():
    return {item.name: item for item in registered_tools(get_registered_server()).values()}[
        "get_script_config"]


class StoredReadTests(unittest.IsolatedAsyncioTestCase):

    async def test_the_stored_body_with_its_key_category_and_hash(self):
        reply, rest, ws, telemetry = await run()
        self.assertTrue(reply["success"], reply)
        self.assertEqual(types(ws), ["config/entity_registry/get_entries"])
        ws.assert_awaited_once_with({"type": "config/entity_registry/get_entries", "entity_ids": [ENTITY_ID]})
        self.assertEqual(paths(rest), [STORED])
        # data is Core's document: the category is not injected.
        self.assertEqual(reply["data"], BODY)
        metadata = reply["metadata"]
        self.assertEqual(metadata["script_id"], KEY)
        self.assertEqual(metadata["entity_id"], ENTITY_ID)
        self.assertEqual(metadata["config_source"], "stored")
        self.assertEqual(metadata["config_hash"], BODY_HASH)
        self.assertIsNone(metadata["config_hash_unavailable_reason"])
        self.assertEqual(metadata["category"], CATEGORY)
        self.assertEqual(metadata["enrichment_notes"], [])
        self.assertEqual(metadata["provider"], "engineering")
        self.assertEqual(metadata["data_providers"], ["direct_ha_api"])
        self.assertIs(metadata["fallback_occurred"], False)
        self.assertIsNone(telemetry.error_code)

    async def test_the_key_and_the_entity_id_read_the_same(self):
        by_entity_id, _, _, _ = await run(ENTITY_ID)
        by_key, rest, ws, _ = await run(KEY)
        for reply in (by_key, by_entity_id):
            reply.pop("timing")
        self.assertEqual(by_key, by_entity_id)
        ws.assert_awaited_once_with({"type": "config/entity_registry/get_entries", "entity_ids": [ENTITY_ID]})
        self.assertEqual(paths(rest), [STORED])

    async def test_a_renamed_entity_reads_its_storage_key(self):
        renamed = "script.synthetic_renamed"
        reply, rest, _, _ = await run(
            renamed, frames={"config/entity_registry/get_entries": entries(entry(renamed), renamed)})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])
        self.assertEqual(reply["metadata"]["script_id"], KEY)
        self.assertEqual(reply["metadata"]["entity_id"], renamed)

    async def test_a_category_that_is_not_a_string_or_absent_is_null(self):
        for categories in ({}, {"automation": CATEGORY}):
            with self.subTest(categories=categories):
                reply, _, _, _ = await run(frames={"config/entity_registry/get_entries": entries(
                    entry(categories=categories))})
                self.assertIsNone(reply["metadata"]["category"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], [])
        for value in (7, None, ["synthetic"]):
            with self.subTest(category=value):
                reply, _, _, _ = await run(frames={"config/entity_registry/get_entries": entries(
                    entry(categories={"script": value}))})
                self.assertIsNone(reply["metadata"]["category"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])

    async def test_a_hash_golden_over_another_body(self):
        body = {"alias": "Café ☕", "fields": {"level": {"selector": {"number": {"min": 0.5}}}},
                "sequence": [{"delay": {"seconds": 0.1}}], "mode": "queued", "max": 3}
        reply, _, _, _ = await run(rest={STORED: body})
        # sha256 over the sorted compact JSON, first 16 hex characters.
        self.assertEqual(reply["metadata"]["config_hash"], "7f8a0632c02f8c1a")

    async def test_a_body_that_is_not_a_mapping_fails_malformed(self):
        for body in ([], "synthetic", None, 3):
            with self.subTest(body=body):
                reply, _, ws, _ = await run(rest={STORED: body})
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["error_code"], "home_assistant_api_error")
                self.assertEqual(reply["details"]["status"], "malformed_response")
                self.assertNotIn("script/config", types(ws))

    async def test_a_stored_read_failure_other_than_404_fails_without_the_loaded_read(self):
        failing = HomeAssistantApiError(details={"status": 500, "method": "GET",
                                                 "endpoint_category": "script_config"})
        reply, _, ws, _ = await run(rest={STORED: failing})
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error_code"], "home_assistant_api_error")
        self.assertNotIn("script/config", types(ws))


class LoadedFallbackTests(unittest.IsolatedAsyncioTestCase):

    async def test_nothing_stored_serves_the_loaded_config_without_a_hash(self):
        reply, rest, ws, telemetry = await run(
            rest={STORED: not_found()},
            frames={"config/entity_registry/get_entries": entries(), "script/config": {"config": LOADED}})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])
        self.assertEqual(types(ws), ["config/entity_registry/get_entries", "script/config"])
        self.assertEqual(ws.await_args_list[1].args[0], {"type": "script/config", "entity_id": ENTITY_ID})
        self.assertEqual(reply["data"], LOADED)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        self.assertIsNone(reply["metadata"]["config_hash"])
        self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "loaded_config")
        self.assertEqual(reply["metadata"]["category"], CATEGORY)
        # The stored read's 404 is not the call's error.
        self.assertIsNone(telemetry.error_code)

    async def test_a_script_in_neither_place_is_entity_not_found(self):
        reply, _, _, _ = await run(
            rest={STORED: not_found()},
            frames={"config/entity_registry/get_entries": entries(),
                    "script/config": not_found("WEBSOCKET", "script/config")})
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error_code"], "entity_not_found")

    async def test_a_loaded_read_failure_other_than_404_fails(self):
        reply, _, _, _ = await run(
            rest={STORED: not_found()},
            frames={"config/entity_registry/get_entries": entries(),
                    "script/config": HomeAssistantApiError(details={"status": None})})
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error_code"], "home_assistant_api_error")

    async def test_a_loaded_reply_without_a_config_mapping_fails_malformed(self):
        for result in ({}, {"config": []}, {"config": "synthetic"}, [], None):
            with self.subTest(result=result):
                reply, _, _, _ = await run(
                    rest={STORED: not_found()},
                    frames={"config/entity_registry/get_entries": entries(), "script/config": result})
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["details"]["status"], "malformed_response")


class LeaseTests(unittest.IsolatedAsyncioTestCase):
    """The registry read runs only under the tool's own Core lease."""

    async def test_admitted_the_lease_is_acquired_consumed_and_finished(self):
        lease = Lease()
        reply, _, _, _ = await run(lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(lease.calls[0], ("acquire", ("core.basic_websocket_read",
                                                      "core.non_device_registry_read")))
        self.assertEqual(steps(lease), ["acquire", "consume", "finish"])

    async def assert_not_admitted(self, reply, rest, note="enrichment_not_admitted"):
        self.assertTrue(reply["success"], reply)
        # The key passed is read; nothing leased is served.
        self.assertEqual(paths(rest), [STORED])
        self.assertEqual(reply["data"], BODY)
        self.assertEqual(reply["metadata"]["script_id"], KEY)
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["config_hash"], BODY_HASH)
        self.assertEqual(reply["metadata"]["enrichment_notes"], [note])

    async def test_a_refused_acquire_sends_no_frame(self):
        lease = Lease(admit=False)
        reply, rest, ws, _ = await run(lease=lease)
        await self.assert_not_admitted(reply, rest)
        ws.assert_not_awaited()
        self.assertEqual(steps(lease), ["acquire"])

    async def test_a_refused_consume_is_released_and_sends_no_frame(self):
        lease = Lease(consume=False)
        reply, rest, ws, _ = await run(lease=lease)
        await self.assert_not_admitted(reply, rest)
        ws.assert_not_awaited()
        self.assertEqual(steps(lease), ["acquire", "consume", "release"])

    async def test_no_telemetry_is_not_admitted(self):
        with patch.object(compatibility, "current_telemetry", return_value=None):
            reply, rest, ws, _ = await run()
        await self.assert_not_admitted(reply, rest)
        ws.assert_not_awaited()

    async def test_a_lease_revoked_before_or_after_the_frame_serves_nothing_leased(self):
        renamed = "script.synthetic_renamed"
        for revalidate, sent in (([False], 0), ([True, False], 1)):
            with self.subTest(revalidate=revalidate):
                lease = Lease(revalidate=list(revalidate))
                frames = {"config/entity_registry/get_entries": entries(entry(renamed), renamed)}
                reply, rest, ws, _ = await run(
                    renamed, rest={"/config/script/config/synthetic_renamed": BODY}, frames=frames, lease=lease)
                self.assertTrue(reply["success"], reply)
                self.assertEqual(ws.await_count, sent)
                # Not the storage key the revoked read named: the key passed.
                self.assertEqual(paths(rest), ["/config/script/config/synthetic_renamed"])
                self.assertIsNone(reply["metadata"]["category"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])
                self.assertEqual(steps(lease)[-1], "finish")

    async def test_a_read_that_completed_but_was_not_admitted_serves_nothing_leased(self):
        # Pins the contract, not the lease internals: whatever the read set is
        # dropped when the lease reports it was not admitted.
        renamed = "script.synthetic_renamed"

        async def completed_then_refused(read):
            await read(compatibility.ws_command)
            return False

        frames = {"config/entity_registry/get_entries": entries(entry(renamed), renamed)}
        with patch.object(compatibility, "_under_enrichment_lease", completed_then_refused):
            reply, rest, ws, _ = await run(
                renamed, rest={"/config/script/config/synthetic_renamed": BODY}, frames=frames)
        self.assertEqual(ws.await_count, 1)
        self.assertEqual(paths(rest), ["/config/script/config/synthetic_renamed"])
        self.assertEqual(reply["metadata"]["script_id"], "synthetic_renamed")
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])

    async def test_the_gateway_authorizer_must_also_admit_the_frame(self):
        lease = Lease()

        async def call():
            from ha_mcp_engineering.request_context import current_telemetry
            current_telemetry().core_dispatch_authorizer = lambda: False
            return await script_config.get_script_config(ENTITY_ID)

        reply, rest, ws, _ = await run(lease=lease, call=call)
        await self.assert_not_admitted(reply, rest)
        ws.assert_not_awaited()
        self.assertEqual(steps(lease)[-1], "finish")

    async def test_a_failing_registry_read_is_a_note_and_the_lease_is_finished(self):
        lease = Lease()
        failing = HomeAssistantApiError(details={"method": "WEBSOCKET", "status": 500})
        reply, rest, _, telemetry = await run(
            lease=lease, frames={"config/entity_registry/get_entries": failing})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])
        self.assertEqual(steps(lease)[-1], "finish")
        # The registry read's failure is not the call's error.
        self.assertIsNone(telemetry.error_code)

    async def test_an_unexpected_failure_is_enrichment_failed(self):
        with patch.object(script_config, "_storage_key", side_effect=RuntimeError("synthetic")):
            reply, rest, _, _ = await run()
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_failed"])


class EntityRowTests(unittest.IsolatedAsyncioTestCase):
    """What a registry row may decide: only a script row's own unique_id and category."""

    async def run_row(self, value, entity_id=ENTITY_ID):
        return await run(entity_id, frames={"config/entity_registry/get_entries": {entity_id: value}})

    async def test_no_row_reads_the_key_passed(self):
        reply, rest, _, _ = await self.run_row(None)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])

    async def test_a_row_of_another_platform_is_not_used(self):
        reply, rest, _, _ = await self.run_row(entry(unique_id="synthetic_other", platform="template"))
        self.assertEqual(paths(rest), [STORED])
        self.assertIsNone(reply["metadata"]["category"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])

    async def test_a_malformed_reply_is_not_used(self):
        cases = {
            "other key": {"script.synthetic_other": entry("script.synthetic_other", "synthetic_other")},
            "extra key": {ENTITY_ID: entry(unique_id="synthetic_other"),
                          "script.synthetic_other": None},
            "not a map": [entry(unique_id="synthetic_other")],
            "row for another entity": {ENTITY_ID: entry("script.synthetic_other", "synthetic_other")},
            "bad categories": {ENTITY_ID: entry(unique_id="synthetic_other", categories={"script": 1})},
        }
        for name, value in cases.items():
            with self.subTest(case=name):
                reply, rest, _, _ = await run(frames={"config/entity_registry/get_entries": value})
                self.assertTrue(reply["success"], reply)
                self.assertEqual(paths(rest), [STORED])
                self.assertIsNone(reply["metadata"]["category"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])

    async def test_a_unique_id_that_is_not_a_storage_key_reads_the_key_passed(self):
        for unique_id in (None, 7, "", "Synthetic-Key", "a/b", "a" * 256, "synthetic key"):
            with self.subTest(unique_id=unique_id):
                reply, rest, _, _ = await self.run_row(entry(unique_id=unique_id))
                self.assertTrue(reply["success"], reply)
                self.assertEqual(paths(rest), [STORED])
                self.assertEqual(reply["metadata"]["script_id"], KEY)
                # The row is still the script's: its category is served.
                self.assertEqual(reply["metadata"]["category"], CATEGORY)
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["storage_key_not_resolved"])

    async def test_a_long_storage_key_is_read(self):
        long_key = "k" * 255
        reply, rest, _, _ = await self.run_row(entry(unique_id=long_key))
        self.assertEqual(paths(rest), [f"/config/script/config/{long_key}"])
        self.assertEqual(reply["metadata"]["script_id"], long_key)


class RefusalTests(unittest.IsolatedAsyncioTestCase):
    """Every refusal comes before any read, and never echoes the value refused."""

    BAD = ("", "script.", "Script.synthetic", "SYNTHETIC", "light.synthetic", "script.script.synthetic",
           "a" * 122, "script." + "a" * 122, "synthetic/../x", "synthetic%2Fx", " synthetic",
           "synthetic\n", "synthétic", "synthetic-key", "script.synthetic.x",
           # Each has one character outside [a-z0-9_] and nothing else to refuse.
           "synthetic/x", "script.synthetic/x", "synthetic x", "synthetic:x")

    async def test_a_bad_identifier_is_refused_before_any_read(self):
        for value in (*self.BAD, None, 7, ["synthetic"], {"script_id": "synthetic"}):
            with self.subTest(value=value):
                lease = Lease()
                reply, rest, ws, _ = await run(value, lease=lease)
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["error_code"], "invalid_request")
                self.assertEqual(reply["details"]["reason"], "invalid_identifier")
                rest.assert_not_awaited()
                ws.assert_not_awaited()
                self.assertEqual(lease.calls, [])

    async def test_the_longest_key_is_read(self):
        longest = "a" * 121
        reply, rest, _, _ = await run(
            longest, rest={f"/config/script/config/{longest}": BODY},
            frames={"config/entity_registry/get_entries": {"script." + longest: None}})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["entity_id"], "script." + longest)

    async def test_the_tool_boundary_refuses_raw_arguments_without_reflecting_them(self):
        marker = "Synthetic592Reflect"
        cases = ({"script_id": marker + "!"}, {"script_id": 7}, {}, {"script_id": KEY, "extra": marker},
                 {"script_id": [marker]}, {"script_id": None})
        for arguments in cases:
            with self.subTest(arguments=arguments):
                reply, rest, ws, _ = await run(call=lambda: tool().run(arguments))
                self.assertFalse(reply["success"], reply)
                self.assertNotIn(marker, json.dumps(reply))
                rest.assert_not_awaited()
                ws.assert_not_awaited()

    async def test_the_tool_boundary_runs_a_valid_read(self):
        reply, rest, _, _ = await run(call=lambda: tool().run({"script_id": ENTITY_ID}))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(paths(rest), [STORED])

    async def test_a_refused_policy_reads_nothing(self):
        lease = Lease()
        with patch.object(script_config, "script_config_policy_allows_read", return_value=False):
            reply, rest, ws, _ = await run(lease=lease)
        self.assertFalse(reply["success"], reply)
        self.assertEqual(reply["error_code"], "provider_prohibited")
        rest.assert_not_awaited()
        ws.assert_not_awaited()
        self.assertEqual(lease.calls, [])


class RedactionTests(unittest.IsolatedAsyncioTestCase):

    def tearDown(self):
        secret_paths.reset()

    async def test_a_body_the_reply_redacts_has_no_hash(self):
        secret_paths.configure(f"http://127.0.0.1:9592/{SECRET}/mcp")
        for body in ({**BODY, "description": f"see {SECRET}"},
                     {**BODY, "sequence": [{"data": {"url": f"/{SECRET}/x"}}]},
                     {**BODY, "fields": {SECRET: {"name": "synthetic"}}}):
            with self.subTest(body=body):
                reply, _, _, _ = await run(rest={STORED: body})
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["config_hash"])
                self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "redacted")
                self.assertNotIn(SECRET, json.dumps(reply))

    async def test_with_a_secret_configured_an_unredacted_body_keeps_its_hash(self):
        secret_paths.configure(f"http://127.0.0.1:9592/{SECRET}/mcp")
        reply, _, _, _ = await run()
        self.assertEqual(reply["metadata"]["config_hash"], BODY_HASH)

    async def test_an_unhashable_body_has_no_hash(self):
        with patch.object(compatibility.json, "dumps", side_effect=[TypeError("synthetic")]):
            config_hash, reason = compatibility._automation_config_hash(BODY, "stored")
        self.assertEqual((config_hash, reason), (None, "unhashable"))


# A configuration larger than the reply bound (60,000).
BIG = {**BODY, "description": "d" * 40_000, "sequence": [{"delay": {"seconds": 1}, "alias": "m" * 40_000}]}


class OverLimitTests(unittest.IsolatedAsyncioTestCase):
    """The public reply is never a complete read of a configuration it cut."""

    async def test_a_body_over_the_limit_is_cut_and_partial(self):
        for source, rest, frames in (
            ("stored", {STORED: BIG}, None),
            ("loaded", {STORED: not_found()},
             {"config/entity_registry/get_entries": entries(), "script/config": {"config": BIG}}),
        ):
            with self.subTest(source=source):
                reply, _, _, _ = await run(rest=rest, frames=frames)
                self.assertTrue(reply["success"], reply)
                # A native read: no dispatcher coverage, the cut configuration's own marker.
                self.assertNotIn("response_completeness", reply)
                self.assertNotIn("source_coverage", reply["metadata"])
                data = reply["data"]
                self.assertIs(data["response_completeness"]["truncated"], True)
                self.assertEqual(data["response_completeness"]["reason"], "response_size_limit")
                kept = {key: value for key, value in data.items() if key != "response_completeness"}
                self.assertTrue(kept)
                for key, value in kept.items():
                    self.assertEqual(value, BIG[key], key)
                self.assertEqual(reply["metadata"]["config_source"], source)
                self.assertEqual(reply["metadata"]["script_id"], KEY)
                self.assertLessEqual(len(json.dumps(reply)), 60_000)

    async def test_a_reply_that_cannot_carry_the_cut_configuration_fails(self):
        # As get_automation_config (test_hamcp541_native_q19a_class): no room
        # once the dispatcher's metadata is reserved, or a reserve so small the
        # cut configuration no longer fits, fails the call.
        for reserve in (60_000, -40_000):
            with self.subTest(reserve=reserve), \
                    patch.object(compatibility, "_DISPATCH_METADATA_RESERVE", reserve):
                reply, _, _, _ = await run(rest={STORED: BIG})
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["error_code"], "internal_invariant_violation")
                self.assertEqual(reply["metadata"]["script_id"], KEY)
                self.assertNotIn("config_source", reply["metadata"])
                self.assertIsNone(reply.get("data"))

    async def test_a_body_within_the_limit_is_whole_and_complete(self):
        body = {**BODY, "description": "d" * 50_000}
        reply, _, _, _ = await run(rest={STORED: body})
        self.assertEqual(reply["data"], body)
        self.assertNotIn("response_completeness", reply)
        self.assertNotIn("source_coverage", reply["metadata"])


class RoutingTests(unittest.TestCase):

    def test_the_tool_is_registered_read_only_with_one_input(self):
        registered = tool()
        self.assertEqual(set(registered.parameters["properties"]), {"script_id"})
        self.assertEqual(registered.parameters["required"], ["script_id"])
        self.assertIs(registered.parameters["additionalProperties"], False)
        self.assertEqual(registered.parameters["properties"]["script_id"]["maxLength"], 128)
        annotations = registered.annotations
        self.assertIs(annotations.readOnlyHint, True)
        self.assertIs(annotations.destructiveHint, False)

    def test_the_route_is_engineering_native_without_fallback(self):
        decision = provider_routing.routing_for_tool("get_script_config")
        self.assertEqual(decision.capability, ProviderCapability.CONFIGURATION_DEFINITIONS)
        self.assertEqual(decision.route, CapabilityRoute.ENGINEERING_NATIVE)
        self.assertEqual(decision.preferred_provider, "engineering")
        self.assertFalse(decision.fallback_providers)
        self.assertFalse(decision.explicit_direct_fallback_allowed)
        self.assertTrue(provider_routing.script_config_policy_allows_read())

    def test_the_policy_refuses_any_other_route(self):
        decision = provider_routing.routing_for_tool("get_script_config")
        for change in ({"capability": ProviderCapability.AUTOMATION_CONFIG},
                       {"route": CapabilityRoute.STANDARD_MCP_PREFERRED}, {"preferred_provider": "ha_mcp"},
                       {"fallback_providers": ("ha_mcp",)}, {"explicit_direct_fallback_allowed": True}):
            with self.subTest(change=change):
                drifted = replace(decision, **change)
                with patch.object(provider_routing, "routing_for_tool", return_value=drifted):
                    self.assertFalse(provider_routing.script_config_policy_allows_read())

    def test_the_policy_is_read_only_with_no_fallback(self):
        policy = provider_routing.ANALYTICAL_PROVIDER_POLICIES["get_script_config"]
        self.assertEqual(policy["policy_id"], "script_config_read_v1")
        self.assertEqual((policy["access"], policy["orchestrator"], policy["writes_allowed"],
                          policy["fallback_policy"]), ("read", "engineering", "none", "none"))

    def test_the_capability_entries_are_native_reads_without_fallback(self):
        entry = capabilities.capability_for_tool("get_script_config")
        self.assertEqual((entry["status"], entry["risk"], entry["operation_class"], entry["routing"],
                          entry["provider"], entry["data_providers"], entry["fallback"], entry["policy"],
                          entry["direct_write_allowed"]),
                         ("beta_native", "read", "read", "engineering_native", "engineering",
                          ["direct_ha_api"], "none", "script_config_read_v1", False))
        [matrix] = [row for row in capabilities.CAPABILITY_PROVIDER_MATRIX if row["tool"] == "get_script_config"]
        self.assertEqual((matrix["capability"], matrix["selected_provider"], matrix["fallback_policy"],
                          matrix["trust_mode"], matrix["trust_profile"]),
                         ("configuration_definitions", "engineering", "none", "reviewed_native_read",
                          "script-config-read-v1"))

    def test_the_core_requirement_is_the_basic_read_pair(self):
        self.assertEqual(static_tool_requirements("get_script_config"),
                         ("core.basic_rest_read", "core.basic_websocket_read"))

    def test_the_provider_is_never_the_upstream_gateway(self):
        source = Path(script_config.__file__).read_text("utf-8")
        self.assertNotIn("upstream_read_gateway", source)
        self.assertNotIn("ha_config_get_script", source)

    def test_only_the_fixed_reads_are_sent(self):
        # The module sends nothing itself: every read goes through
        # compatibility's REST and WebSocket helpers and the enrichment lease.
        source = Path(script_config.__file__).read_text("utf-8")
        self.assertEqual(source.count("compatibility.rest("), 1)
        self.assertEqual(source.count("compatibility.ws_command("), 1)
        self.assertEqual(source.count("await frame("), 1)
        for frame in ('"config/entity_registry/get_entries"', '"script/config"'):
            self.assertEqual(source.count(frame), 1, frame)


if __name__ == "__main__":
    unittest.main()
