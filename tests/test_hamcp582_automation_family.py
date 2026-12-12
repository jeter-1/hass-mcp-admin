"""HAMCP-582 (2.14.0 B6): get_entity bulk reads and get_automation_config enrichment.

The parity rows themselves are pinned in ``test_hamcp541_parity_matrix``. This
module pins each guard by class:

- the enrichment lease: the entity row, category, related items and storage-id
  resolution are read only under the tool's own Core lease and the gateway's
  authorizer (the pattern of ``incident_logs/zone.py`` and the dashboard
  dependency reader); not admitted, the config is still served, nothing leased
  is served and ``enrichment_notes`` says why; the lease is finished, or
  released when it was never consumed, on every path;
- ``config_hash``: ha-mcp 9.2.0's ``compute_config_hash`` over a stored body,
  withheld with a closed reason for a loaded body or one the reply redacts;
- references and related items: bounded, validated, and size-capped;
- ``get_entity`` with a list: every refusal before any read, missing ids
  reported, projection by ``fields`` and ``attribute_keys``.

Synthetic values only.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

from test_hamcp541_parity_matrix import (  # noqa: E402
    ENTITY_ROW,
    FakeCore,
    enrichment,
    frame_types,
    native,
    rest_paths,
)

from ha_mcp_engineering import secret_paths  # noqa: E402
from ha_mcp_engineering.errors import AutomationNotFoundError, HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, current_telemetry, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility  # noqa: E402

ENTITY_ID = "automation.gateway_fixture"
BODY = {"id": "gateway_fixture", "alias": "Gateway Fixture",
        "description": "Synthetic read-only acceptance automation.", "mode": "single",
        "triggers": [], "conditions": [], "actions": []}
REGISTRY = [{"entity_id": ENTITY_ID, "platform": "automation", "unique_id": "gateway_fixture"}]
# HAMCP-680: the issue read is an enrichment frame too (Cursor r1, R705-01).
ENRICHMENT_FRAMES = {"config/entity_registry/get_entries", "search/related", "config/entity_registry/list",
                     "repairs/list_issues"}
# ha-mcp 9.2.0 ``compute_config_hash`` over each body, computed by the upstream
# function itself (dev checkout e9fbd011, the same function as 9.2.0's).
GOLDENS = {
    "fixture_row_1": (BODY, "da82af80ccf890c5"),
    "unicode": ({"id": "synthetic_unicode", "alias": "Café ☕ — ü",
                 "description": "naïve \"quotes\" \\ back\nline", "triggers": [], "actions": []},
                "15c7b62f9ddb8272"),
    "numbers": ({"id": "synthetic_numbers", "alias": "Synthetic numbers",
                 "triggers": [{"trigger": "numeric_state", "entity_id": "sensor.synthetic_level",
                               "above": 1.5, "below": 1e21}],
                 "actions": [{"delay": {"seconds": 0.1}}],
                 "variables": {"big": 12345678901234567890, "negative_zero": -0.0, "flag": True,
                               "none": None}},
                "845756abd9ae0303"),
    "nested": ({"z": [[1, [2, {"b": 1, "a": 2}]], []], "a": {"y": [{"q": None}]},
                "id": "synthetic_nested"},
               "f1be3056b399f4e8"),
}
SECRET = "Synthetic582PathValueQx7"


class CountingCore(FakeCore):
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


def by_entity_id(**kwargs):
    kwargs.setdefault("frames", enrichment())
    kwargs.setdefault("lease", CountingCore())
    return native(lambda: compatibility.get_automation_config(ENTITY_ID), ws=BODY, core=BODY, **kwargs)


def by_storage_id(**kwargs):
    kwargs.setdefault("frames", enrichment(registry=REGISTRY))
    kwargs.setdefault("lease", CountingCore())
    return native(lambda: compatibility.get_automation_config("gateway_fixture"), core=BODY, **kwargs)


def lease_steps(lease):
    return [call[0] for call in lease.calls]


class EnrichmentLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_admitted_serves_the_enrichment_and_finishes_the_lease(self):
        lease = CountingCore()
        reply, rest = await by_entity_id(lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(lease.calls[0], ("acquire", ("core.basic_websocket_read",
                                                      "core.non_device_registry_read")))
        self.assertEqual(lease_steps(lease), ["acquire", "consume", "finish"])
        # HAMCP-680: the whole registry entry, options through the HAMCP-592 filter.
        self.assertEqual(reply["metadata"]["entity"], {"entity_id": ENTITY_ID, "unique_id": "gateway_fixture",
                                                       "platform": "automation", "categories": {},
                                                       "aliases": [], "labels": [], "options": {},
                                                       "options_withheld": 0})
        self.assertIsNotNone(reply["metadata"]["related"])
        self.assertEqual(reply["metadata"]["validation"], [])
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])
        self.assertEqual(frame_types(rest), ["automation/config", "config/entity_registry/get_entries",
                                             "search/related", "repairs/list_issues"])

    async def test_not_admitted_sends_no_enrichment_frame_in_either_form(self):
        for name, call in (("entity_id", by_entity_id), ("storage_id", by_storage_id)):
            with self.subTest(form=name):
                lease = CountingCore(admit=False)
                reply, rest = await call(lease=lease)
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], BODY)
                self.assertFalse(set(frame_types(rest)) & ENRICHMENT_FRAMES)
                self.assertIn("enrichment_not_admitted", reply["metadata"]["enrichment_notes"])
                for key in ("entity", "category", "related", "validation"):
                    self.assertIsNone(reply["metadata"][key], key)
                self.assertEqual(lease_steps(lease), ["acquire"])

    async def test_a_lease_that_cannot_be_consumed_is_released(self):
        lease = CountingCore(consume=False)
        reply, rest = await by_entity_id(lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(lease_steps(lease), ["acquire", "consume", "release"])
        self.assertFalse(set(frame_types(rest)) & ENRICHMENT_FRAMES)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])

    async def test_no_request_telemetry_takes_no_lease(self):
        lease = CountingCore()
        with patch.object(compatibility, "current_telemetry", return_value=None):
            reply, rest = await by_entity_id(lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(lease.calls, [])
        self.assertFalse(set(frame_types(rest)) & ENRICHMENT_FRAMES)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])

    async def test_a_lease_revoked_after_a_read_discards_everything_leased(self):
        # The first frame's reply arrives, then the lease no longer holds.
        for name, call, revalidations in (
            ("before_the_first_frame", by_entity_id, [False]),
            ("after_the_entity_row", by_entity_id, [True, False]),
            ("after_related", by_entity_id, [True, True, True, False]),
            ("after_the_issue_read", by_entity_id, [True, True, True, True, True, False]),
            ("after_resolution", by_storage_id, [True, False]),
        ):
            with self.subTest(case=name):
                lease = CountingCore(revalidate=list(revalidations))
                reply, _ = await call(lease=lease)
                self.assertTrue(reply["success"], reply)
                self.assertIn("enrichment_not_admitted", reply["metadata"]["enrichment_notes"])
                for key in ("entity", "category", "related", "validation"):
                    self.assertIsNone(reply["metadata"][key], key)
                if call is by_storage_id:
                    self.assertEqual(reply["metadata"]["automation_id"], "gateway_fixture")
                self.assertEqual(lease_steps(lease)[-1], "finish")

    async def test_a_refused_frame_ends_the_read_with_no_later_frame_or_note(self):
        # Each frame revalidates before it is sent and after its reply. A
        # refusal stops the read there: no later frame is sent, and no note
        # but the lease's own is added.
        entries, related, listing, issues = ("config/entity_registry/get_entries", "search/related",
                                             "config/entity_registry/list", "repairs/list_issues")
        for name, call, revalidations, sent, notes in (
            ("before_the_first_frame", by_entity_id, [False], [], ["enrichment_not_admitted"]),
            ("after_the_entity_row", by_entity_id, [True, False], [entries], ["enrichment_not_admitted"]),
            ("before_related", by_entity_id, [True, True, False], [entries], ["enrichment_not_admitted"]),
            ("after_related", by_entity_id, [True, True, True, False], [entries, related],
             ["enrichment_not_admitted"]),
            ("before_the_issue_read", by_entity_id, [True, True, True, True, False], [entries, related],
             ["enrichment_not_admitted"]),
            ("after_the_issue_read", by_entity_id, [True, True, True, True, True, False],
             [entries, related, issues], ["enrichment_not_admitted"]),
            ("after_resolution", by_storage_id, [True, False], [listing],
             ["enrichment_not_admitted", "entity_not_resolved"]),
        ):
            with self.subTest(case=name):
                lease = CountingCore(revalidate=list(revalidations))
                reply, rest = await call(lease=lease)
                self.assertTrue(reply["success"], reply)
                self.assertEqual([kind for kind in frame_types(rest) if kind in ENRICHMENT_FRAMES], sent)
                self.assertEqual(reply["metadata"]["enrichment_notes"], notes)
                self.assertEqual(lease_steps(lease)[-1], "finish")

    async def test_after_one_refusal_every_frame_is_refused_and_unsent(self):
        # The refusal is a sentinel, not an exception: a read that went on
        # after it still sends nothing, and the read is not admitted.
        frame_payload = {"type": "search/related", "item_type": "automation", "item_id": ENTITY_ID}
        lease = CountingCore(revalidate=[True, False, True, True, True, True])
        ws = AsyncMock(return_value={"automation": [ENTITY_ID]})
        seen = []

        async def read(frame):
            seen.append(await frame(frame_payload))
            seen.append(await frame(frame_payload))

        _, token = begin_request("synthetic-hamcp582")
        try:
            with patch.object(compatibility, "ws_command", new=ws), \
                    patch.object(compatibility, "CORE_READMISSION", new=lease):
                admitted = await compatibility._under_enrichment_lease(read)
        finally:
            end_request(token)
        self.assertFalse(admitted)
        self.assertEqual(seen, [compatibility._NOT_ADMITTED, compatibility._NOT_ADMITTED])
        self.assertEqual(ws.await_count, 1)
        self.assertEqual(lease_steps(lease), ["acquire", "consume", "finish"])

    async def test_a_read_with_no_refusal_is_admitted(self):
        lease = CountingCore()
        ws = AsyncMock(return_value={"automation": [ENTITY_ID]})
        seen = []

        async def read(frame):
            seen.append(await frame({"type": "search/related", "item_type": "automation", "item_id": ENTITY_ID}))

        _, token = begin_request("synthetic-hamcp582")
        try:
            with patch.object(compatibility, "ws_command", new=ws), \
                    patch.object(compatibility, "CORE_READMISSION", new=lease):
                admitted = await compatibility._under_enrichment_lease(read)
        finally:
            end_request(token)
        self.assertTrue(admitted)
        self.assertEqual(seen, [{"automation": [ENTITY_ID]}])

    async def test_the_gateway_authorizer_still_has_to_agree(self):
        seen = []

        async def call():
            telemetry = current_telemetry()
            telemetry.core_dispatch_authorizer = lambda: False
            seen.append(telemetry)
            return await compatibility.get_automation_config(ENTITY_ID)

        lease = CountingCore()
        reply, rest = await native(call, ws=BODY, core=BODY, frames=enrichment(), lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertFalse(set(frame_types(rest)) & ENRICHMENT_FRAMES)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])
        self.assertEqual(lease_steps(lease), ["acquire", "consume", "finish"])
        # The prior authorizer is put back.
        self.assertFalse(seen[0].core_dispatch_authorizer())

    async def test_a_failing_read_is_a_note_and_the_lease_is_finished(self):
        failing = HomeAssistantApiError(details={"method": "WEBSOCKET", "status": 500})
        seen = {}

        def failing_frame():
            async def frame(payload):
                telemetry = current_telemetry()
                seen["telemetry"] = telemetry
                seen["authorizer_during"] = telemetry.core_dispatch_authorizer
                # The WebSocket client marks the call's error before raising.
                telemetry.error_code = "provider_unavailable"
                raise failing
            return frame

        cases = {
            "config/entity_registry/get_entries": (by_entity_id, "entity_row_unavailable"),
            "search/related": (by_entity_id, "related_unavailable"),
            "config/entity_registry/list": (by_storage_id, "entity_not_resolved"),
        }
        for kind, (call, note) in cases.items():
            with self.subTest(frame=kind):
                lease = CountingCore()
                frames = enrichment(registry=REGISTRY)
                frames[kind] = failing_frame()
                reply, _ = await call(lease=lease, frames=frames)
                self.assertTrue(reply["success"], reply)
                self.assertIn(note, reply["metadata"]["enrichment_notes"])
                self.assertEqual(lease_steps(lease)[-1], "finish")
                # The failed enrichment read is not the call's error, and the
                # authorizer is the gateway's again.
                self.assertIsNone(seen["telemetry"].error_code)
                self.assertIsNone(seen["telemetry"].core_dispatch_authorizer)
                self.assertIsNotNone(seen["authorizer_during"])

    async def test_an_unexpected_failure_is_enrichment_failed_and_finishes(self):
        lease = CountingCore()
        with patch.object(compatibility, "_entity_projection", side_effect=RuntimeError("synthetic")):
            reply, _ = await by_entity_id(lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_failed"])
        for key in ("entity", "category", "related"):
            self.assertIsNone(reply["metadata"][key], key)
        self.assertEqual(lease_steps(lease), ["acquire", "consume", "finish"])

    async def test_every_note_is_a_named_note(self):
        cases = [
            await by_entity_id(lease=CountingCore(admit=False)),
            await by_storage_id(lease=CountingCore(admit=False)),
            await by_entity_id(frames=enrichment(related="not a mapping")),
        ]
        for reply, _ in cases:
            self.assertLessEqual(set(reply["metadata"]["enrichment_notes"]), set(compatibility.ENRICHMENT_NOTES))


class StorageIdResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_exactly_one_automation_row_resolves(self):
        reply, rest = await by_storage_id()
        self.assertEqual(reply["metadata"]["automation_id"], ENTITY_ID)
        self.assertEqual(frame_types(rest), ["config/entity_registry/list",
                                             "config/entity_registry/get_entries", "search/related",
                                             "repairs/list_issues"])  # + HAMCP-680

    async def test_anything_but_one_match_is_not_resolved_and_reads_no_further(self):
        other = {"entity_id": "automation.synthetic_twin", "platform": "automation",
                 "unique_id": "gateway_fixture"}
        registries = {
            "none": [],
            "two": REGISTRY + [other],
            "other_platform": [dict(REGISTRY[0], platform="script")],
            "other_domain": [dict(REGISTRY[0], entity_id="script.gateway_fixture")],
            "malformed": {"not": "a list"},
            "row_without_entity_id": [{"platform": "automation", "unique_id": "gateway_fixture"}],
        }
        for name, registry in registries.items():
            with self.subTest(registry=name):
                reply, rest = await by_storage_id(frames=enrichment(registry=registry))
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["metadata"]["automation_id"], "gateway_fixture")
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_not_resolved"])
                self.assertEqual(frame_types(rest), ["config/entity_registry/list"])
                self.assertIsNone(reply["metadata"]["entity"])
                self.assertIsNone(reply["metadata"]["related"])


class EntityRowTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unusable_row_is_withheld_with_a_note(self):
        replies = {
            "absent": {ENTITY_ID: None},
            "other_id": {"automation.synthetic_other": ENTITY_ROW},
            "extra_id": {ENTITY_ID: ENTITY_ROW, "automation.synthetic_other": ENTITY_ROW},
            "not_a_mapping": [ENTITY_ROW],
            "bad_categories": {ENTITY_ID: dict(ENTITY_ROW, categories={"automation": 7})},
            "mismatched_entity_id": {ENTITY_ID: dict(ENTITY_ROW, entity_id="automation.synthetic_other")},
        }
        for name, entries in replies.items():
            with self.subTest(reply=name):
                frames = enrichment()
                frames["config/entity_registry/get_entries"] = entries
                reply, _ = await by_entity_id(frames=frames)
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["entity"])
                self.assertIsNone(reply["metadata"]["category"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["entity_row_unavailable"])
                # Related items are still read.
                self.assertIsNotNone(reply["metadata"]["related"])

    async def test_the_row_is_served_whole_with_the_unique_id_and_platform_guards(self):
        # HAMCP-680: the whole entry, no longer four fields; the unique_id and
        # platform guards stay.
        entry = dict(ENTITY_ROW, unique_id="u" * 300, platform="Not A Slug", name="Synthetic name",
                     labels=["synthetic_label"], categories={"automation": "synthetic_category",
                                                              "script": "synthetic_other"})
        reply, _ = await by_entity_id(frames=enrichment(entry=entry))
        self.assertEqual(reply["metadata"]["entity"], {
            "entity_id": ENTITY_ID, "unique_id": None, "platform": None,
            "categories": {"automation": "synthetic_category", "script": "synthetic_other"},
            "name": "Synthetic name", "labels": ["synthetic_label"], "aliases": [], "options": {},
            "options_withheld": 0})
        self.assertEqual(reply["metadata"]["category"], "synthetic_category")
        self.assertNotIn("category", reply["data"])

    async def test_no_automation_category_is_null(self):
        entry = dict(ENTITY_ROW, categories={"script": "synthetic_other"})
        reply, _ = await by_entity_id(frames=enrichment(entry=entry))
        self.assertIsNone(reply["metadata"]["category"])


class ConfigHashTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        secret_paths.reset()

    def test_goldens_match_ha_mcp(self):
        for name, (body, expected) in GOLDENS.items():
            with self.subTest(body=name):
                self.assertEqual(compatibility._automation_config_hash(body, "stored"), (expected, None))

    def test_a_loaded_or_unhashable_body_has_no_hash(self):
        self.assertEqual(compatibility._automation_config_hash(BODY, "loaded"), (None, "loaded_config"))
        self.assertEqual(compatibility._automation_config_hash(BODY, None), (None, "loaded_config"))
        self.assertEqual(compatibility._automation_config_hash({"x": object()}, "stored"), (None, "unhashable"))

    async def test_the_served_hash_is_the_golden(self):
        reply, _ = await by_entity_id()
        self.assertEqual(reply["metadata"]["config_hash"], "da82af80ccf890c5")
        self.assertIsNone(reply["metadata"]["config_hash_unavailable_reason"])
        reply, _ = await by_entity_id(lease=CountingCore(admit=False))
        self.assertEqual(reply["metadata"]["config_hash"], "da82af80ccf890c5")

    async def test_a_body_the_reply_redacts_has_no_hash(self):
        secret_paths.configure(f"http://127.0.0.1:9583/{SECRET}/mcp")
        self.assertTrue(secret_paths.configured())
        bodies = {
            "value": dict(BODY, description=f"calls /{SECRET}/mcp"),
            "nested_value": dict(BODY, actions=[{"action": "rest_command.synthetic",
                                                 "data": {"path": f"/{SECRET}/mcp"}}]),
            "key": dict(BODY, variables={f"/{SECRET}/mcp": 1}),
        }
        for name, body in bodies.items():
            with self.subTest(body=name):
                reply, _ = await native(lambda: compatibility.get_automation_config("gateway_fixture"),
                                        core=body, frames=enrichment(registry=REGISTRY), lease=CountingCore())
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["config_hash"])
                self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "redacted")
                self.assertNotIn(SECRET, json.dumps(reply))
        # A body without the secret is still hashed while redaction is on.
        reply, _ = await by_entity_id()
        self.assertEqual(reply["metadata"]["config_hash"], "da82af80ccf890c5")

    def test_each_redaction_check_alone_withholds_the_hash(self):
        # A cut piece of the path is recognized only at an edge of the text
        # searched, so each body below is caught by exactly one check.
        secret_paths.configure(f"http://127.0.0.1:9583/{SECRET}/mcp")
        piece = SECRET[:12]
        bodies = {
            # Edge of its own string only: the per-value check.
            "value": {"a": f"see {piece}...", "b": "plain"},
            # Last in insertion order: the indented rendering.
            "rendered": {"b": "plain", "a": piece},
            # Last in sorted order: the canonical text that is hashed.
            "canonical": {"b": piece, "a": "plain"},
        }
        for name, body in bodies.items():
            with self.subTest(body=name):
                self.assertEqual(compatibility._automation_config_hash(body, "stored"), (None, "redacted"))
        self.assertIsNotNone(compatibility._automation_config_hash({"a": "plain", "b": "plain"}, "stored")[0])


class ReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_entities_devices_and_areas_are_extracted(self):
        body = dict(BODY, triggers=[{"trigger": "state", "entity_id": ["light.synthetic_b", "light.synthetic_a"]},
                                    {"trigger": "device", "device_id": "abc123", "domain": "light"}],
                    actions=[{"action": "light.turn_on", "target": {"area_id": ["synthetic_area"],
                                                                    "device_id": "abc123",
                                                                    "entity_id": "light.synthetic_c"}},
                             {"action": "light.turn_on", "target": {"area_id": "bad id!"}}])
        reply, _ = await native(lambda: compatibility.get_automation_config(ENTITY_ID), ws=body, core=body,
                                frames=enrichment(), lease=CountingCore())
        references = reply["metadata"]["references"]
        self.assertEqual(references["entities"], ["light.synthetic_a", "light.synthetic_b", "light.synthetic_c"])
        self.assertEqual(references["devices"], ["abc123"])
        self.assertEqual(references["areas"], ["synthetic_area"])

    async def test_references_are_capped_at_50_each(self):
        body = dict(BODY, actions=[{"action": "light.turn_on", "target": {
            "entity_id": [f"light.synthetic_{n:03}" for n in range(60)],
            "area_id": [f"synthetic_area_{n:03}" for n in range(60)]}}])
        reply, _ = await native(lambda: compatibility.get_automation_config(ENTITY_ID), ws=body, core=body,
                                frames=enrichment(), lease=CountingCore())
        references = reply["metadata"]["references"]
        self.assertEqual(references["entities"], [f"light.synthetic_{n:03}" for n in range(50)])
        self.assertEqual(len(references["areas"]), 50)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["references_truncated"])

    async def test_an_extraction_failure_is_a_note(self):
        with patch.object(compatibility, "extract_document", side_effect=RuntimeError("synthetic")):
            reply, _ = await by_entity_id()
        self.assertTrue(reply["success"], reply)
        self.assertIsNone(reply["metadata"]["references"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["references_unavailable"])


class RelatedTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_modelled_types_with_string_ids_are_served(self):
        reply, rest = await by_entity_id(frames=enrichment(related={
            "entity": ["light.synthetic_b", "light.synthetic_a", "light.synthetic_a"],
            "scene": [], "not_modelled": ["x"]}))
        self.assertEqual(reply["metadata"]["related"], {"entity": ["light.synthetic_a", "light.synthetic_b"],
                                                        "scene": []})
        # HAMCP-680: repairs/list_issues follows search/related.
        self.assertEqual(rest.ws.await_args_list[-2].args[0],
                         {"type": "search/related", "item_type": "automation", "item_id": ENTITY_ID})

    async def test_a_malformed_reply_is_withheld_with_a_note(self):
        for name, related in {"not_a_mapping": ["entity"], "not_a_list": {"entity": "light.synthetic"},
                              "not_a_string": {"entity": [7]}, "control_character": {"entity": ["a\x00b"]},
                              "too_long": {"entity": ["x" * 256]}}.items():
            with self.subTest(reply=name):
                reply, _ = await by_entity_id(frames=enrichment(related=related))
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["related"])
                self.assertEqual(reply["metadata"]["enrichment_notes"], ["related_unavailable"])
                self.assertIsNotNone(reply["metadata"]["entity"])

    async def test_related_is_capped_at_50_per_type(self):
        reply, _ = await by_entity_id(frames=enrichment(related={
            "entity": [f"light.synthetic_{n:03}" for n in range(51)], "area": ["synthetic_area"]}))
        self.assertEqual(len(reply["metadata"]["related"]["entity"]), 50)
        self.assertEqual(reply["metadata"]["related"]["area"], ["synthetic_area"])
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["related_truncated"])


class EnrichmentBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_over_budget_drops_related_then_references_then_the_entity(self):
        wide = {kind: [f"{kind}_{'x' * 200}_{n:02}" for n in range(50)] for kind in ("entity", "device", "area")}
        long_refs = dict(BODY, actions=[{"action": "light.turn_on", "target": {
            "entity_id": [f"light.synthetic_{'y' * 230}_{n:02}" for n in range(50)]}}])
        long_entity = dict(ENTITY_ROW, categories={f"c{n:03}{'z' * 200}": "synthetic" for n in range(60)})
        cases = {
            "related": (BODY, ENTITY_ROW, wide, ["related_over_budget"]),
            "related_and_references": (long_refs, ENTITY_ROW, wide,
                                       ["related_over_budget", "references_over_budget"]),
            "all": (long_refs, long_entity, wide,
                    ["related_over_budget", "references_over_budget", "entity_over_budget"]),
        }
        for name, (body, entry, related, notes) in cases.items():
            with self.subTest(case=name):
                reply, _ = await native(lambda: compatibility.get_automation_config(ENTITY_ID), ws=body,
                                        core=body, frames=enrichment(entry=entry, related=related),
                                        lease=CountingCore())
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], body)
                self.assertEqual(reply["metadata"]["enrichment_notes"], notes)
                served = {key: reply["metadata"][key] for key in ("entity", "references", "related")}
                self.assertLessEqual(len(json.dumps(served)), compatibility.MAX_ENRICHMENT_CHARS)
                self.assertIsNone(reply["metadata"]["related"])
                if "entity_over_budget" in notes:
                    self.assertIsNone(reply["metadata"]["category"])

    async def test_within_budget_nothing_is_dropped(self):
        reply, _ = await by_entity_id()
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])
        for key in ("entity", "references", "related"):
            self.assertIsNotNone(reply["metadata"][key], key)


STATE = {"entity_id": "light.synthetic_lamp", "state": "on",
         "attributes": {"friendly_name": "Synthetic lamp", "brightness": 128},
         "last_changed": "2026-11-01T12:00:00+00:00", "last_reported": "2026-11-01T12:00:00+00:00",
         "last_updated": "2026-11-01T12:00:00+00:00", "context": {"id": "synthetic"}}


def states(*ids):
    return {one: dict(STATE, entity_id=one) for one in ids}


class BulkEntityTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_refusal_comes_before_any_read(self):
        cases = {
            "invalid_id": ["light.synthetic_lamp", "not an entity"],
            "non_string_id": ["light.synthetic_lamp", None],
            "nested_list": [["light.synthetic_lamp"]],
            "empty_list": [],
            "empty_json_list": "[]",
            "over_100": [f"light.synthetic_{n}" for n in range(101)],
            "over_100_with_duplicates": ["light.synthetic_lamp"] * 101,
            "invalid_json": '["light.synthetic_lamp"',
            "json_not_strings": "[1, 2]",
            "bad_fields": None,
        }
        for name, ids in cases.items():
            with self.subTest(case=name):
                kwargs = {"fields": [1]} if name == "bad_fields" else {}
                ids = ["light.synthetic_lamp"] if ids is None else ids
                reply, rest = await native(lambda: compatibility.get_entity(ids, **kwargs),
                                           states=states("light.synthetic_lamp"))
                self.assertFalse(reply["success"], reply)
                rest.assert_not_awaited()

    async def test_duplicates_are_read_once_and_case_is_folded(self):
        reply, rest = await native(
            lambda: compatibility.get_entity(["light.synthetic_lamp", " LIGHT.Synthetic_Lamp ", "light.synthetic_b"]),
            states=states("light.synthetic_lamp", "light.synthetic_b"))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(rest_paths(rest), ["/states/light.synthetic_lamp", "/states/light.synthetic_b", "/config"])
        self.assertEqual(reply["data"]["count"], 2)
        self.assertEqual(reply["metadata"]["resource_ids"], ["light.synthetic_lamp", "light.synthetic_b"])

    async def test_a_json_array_string_is_a_list(self):
        reply, _ = await native(lambda: compatibility.get_entity('["light.synthetic_lamp"]'),
                                states=states("light.synthetic_lamp"))
        self.assertEqual(set(reply["data"]["states"]), {"light.synthetic_lamp"})
        self.assertTrue(reply["data"]["success"])

    async def test_missing_ids_are_errors_and_partial(self):
        reply, _ = await native(
            lambda: compatibility.get_entity(["light.synthetic_lamp", "light.synthetic_absent"]),
            states=states("light.synthetic_lamp"))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["errors"], [{"entity_id": "light.synthetic_absent"}])
        self.assertIs(reply["data"]["partial"], True)
        self.assertEqual(reply["data"]["count"], 1)
        self.assertNotIn("error_code", reply)

    async def test_every_id_missing_fails_and_names_them(self):
        reply, rest = await native(
            lambda: compatibility.get_entity(["light.synthetic_absent", "light.synthetic_gone"]), states={})
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "entity_not_found")
        self.assertEqual(reply["details"]["entity_ids"], ["light.synthetic_absent", "light.synthetic_gone"])
        self.assertNotIn("/config", rest_paths(rest))

    async def test_another_failure_fails_the_list(self):
        reply, _ = await native(lambda: compatibility.get_entity(["light.synthetic_lamp"]),
                                error=HomeAssistantApiError(details={"status": 500}))
        self.assertFalse(reply["success"])
        self.assertNotEqual(reply["error_code"], "entity_not_found")

    async def test_fields_keep_top_level_keys_and_their_local_copies(self):
        reply, _ = await native(
            lambda: compatibility.get_entity("light.synthetic_lamp", fields="state,last_changed"),
            states=states("light.synthetic_lamp"), time_zone="Etc/GMT-3")
        self.assertEqual(set(reply["data"]), {"state", "last_changed", "last_changed_local"})
        reply, _ = await native(
            lambda: compatibility.get_entity(["light.synthetic_lamp"], fields=["state"]),
            states=states("light.synthetic_lamp"))
        self.assertEqual(reply["data"]["states"]["light.synthetic_lamp"], {"state": "on"})

    async def test_attribute_keys_filter_and_warn(self):
        reply, _ = await native(
            lambda: compatibility.get_entity("light.synthetic_lamp", attribute_keys=["brightness"]),
            states=states("light.synthetic_lamp"))
        self.assertEqual(reply["data"]["attributes"], {"brightness": 128})
        self.assertFalse(reply.get("warnings"))
        reply, _ = await native(
            lambda: compatibility.get_entity("light.synthetic_lamp", attribute_keys=["absent"]),
            states=states("light.synthetic_lamp"))
        self.assertEqual(reply["data"]["attributes"], {})
        self.assertEqual(len(reply["warnings"]), 1)
        reply, _ = await native(
            lambda: compatibility.get_entity("light.synthetic_lamp", fields=["state"], attribute_keys=["brightness"]),
            states=states("light.synthetic_lamp"))
        self.assertEqual(reply["data"], {"state": "on"})
        self.assertEqual(len(reply["warnings"]), 1)

    async def test_attribute_keys_on_a_non_mapping_is_skipped_with_a_warning(self):
        odd = {"light.synthetic_lamp": dict(STATE, attributes=["not", "a", "mapping"])}
        reply, _ = await native(
            lambda: compatibility.get_entity("light.synthetic_lamp", attribute_keys=["brightness"]), states=odd)
        self.assertEqual(reply["data"]["attributes"], ["not", "a", "mapping"])
        self.assertIn("list", reply["warnings"][0])


class LoadedAndMissingTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_loaded_config_is_still_enriched_but_not_hashed(self):
        reply, rest = await native(lambda: compatibility.get_automation_config(ENTITY_ID), ws=BODY,
                                   error=AutomationNotFoundError(), frames=enrichment(), lease=CountingCore())
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        self.assertIsNone(reply["metadata"]["config_hash"])
        self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "loaded_config")
        self.assertIsNotNone(reply["metadata"]["entity"])

    async def test_a_missing_automation_takes_no_lease(self):
        lease = CountingCore()
        reply, rest = await native(lambda: compatibility.get_automation_config("synthetic_absent"),
                                   error=AutomationNotFoundError(), frames=enrichment(), lease=lease)
        self.assertEqual(reply["error_code"], "automation_not_found")
        self.assertEqual(lease.calls, [])
        rest.ws.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
