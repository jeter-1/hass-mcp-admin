"""HAMCP-754: impact analysis sanitizes only the registry entries it uses.

``DirectHaImpactProvider._entity_registry`` read ``config/entity_registry/list``
and ran ``sanitize_untrusted_data`` over the whole registry on every
analysis, synchronously, although only the target's and the rename
destination's entries are used afterwards. Measured on a synthetic 5,000-entry
registry (2026-12-15, release/2.18.0 0e41d81e): that walk was 97-99% of
``collect()``, about 4.3 s with the event loop blocked.

Ruling (architect, 754 addendum): keep only the entries whose lower-cased
``entity_id`` is a requested id, then sanitize those (at most 2). The Core
command is unchanged. ``items_examined`` keeps its meaning and value: the
registry entries read and compared, not the sanitized ones. Disclosed
difference: reference-marker numbers can differ when a non-target entry held
a secret. Disclosed and accepted (addendum point 1): a malformed non-target
entry no longer fails the whole analysis. Unchanged (point 2): a matched entry
whose sanitized id is not the requested id is not found, as today.
Disclosed (architect, 754, with the marker-number note): ``items_examined``
counts every well-formed registry id read, including one that holds a known
secret; today the sanitizer rewrote such an id and it was skipped as
malformed.

Everything here is synthetic and offline: the fakes from
``tests/test_change_impact_analysis.py`` and generated registry entries.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
import unittest
from unittest.mock import patch

from tests import test_change_impact_analysis as base

from ha_mcp_engineering.errors import ErrorCode, GovernanceError
import ha_mcp_engineering.impact.provider as provider_module
from ha_mcp_engineering.impact.provider import DirectHaImpactProvider
from ha_mcp_engineering.sanitization import SanitizationResult

TARGET = base.TARGET
REPLACEMENT = base.REPLACEMENT
SECRET = base.DirectProviderTests.SECRET
LARGE = 5_000


def synthetic(index: int, **fields) -> dict:
    # Registry-shaped like Core's list answer; ``unique_id`` marks a registry
    # entry wherever it shows up in a sanitizer input.
    return {
        "entity_id": f"sensor.synthetic_{index:05d}",
        "platform": "synthetic",
        "device_id": f"device-{index // 4}",
        "area_id": f"area-{index % 30}",
        "disabled_by": None,
        "hidden_by": None,
        "entity_category": None,
        "name": None,
        "original_name": f"Synthetic sensor {index}",
        "unique_id": f"synthetic-unique-{index}",
        "labels": [],
        "config_entry_id": f"entry-{index % 50}",
        **fields,
    }


def target_entry(entity_id: str = TARGET, **fields) -> dict:
    return {
        "entity_id": entity_id,
        "platform": "test",
        "device_id": "device-1",
        "area_id": "area-1",
        "disabled_by": None,
        "unique_id": f"unique-{entity_id}",
        **fields,
    }


def registry(size: int, *, middle: list[dict] = ()) -> list:
    entries: list = [synthetic(index) for index in range(size)]
    entries[size // 2 : size // 2] = list(middle)
    return entries


class Registry(base.DirectProviderTests.WebSocket):
    def __init__(self, answer):
        super().__init__()
        self.answer = answer

    async def command(self, payload):
        if payload["type"] == "config/entity_registry/list":
            self.calls.append(dict(payload))
            return self.answer
        return await super().command(payload)


def registry_entries_in(value) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        if "unique_id" in value:
            found.append(str(value.get("entity_id")))
        for item in value.values():
            found.extend(registry_entries_in(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(registry_entries_in(item))
    return found


def without_timings(value):
    if isinstance(value, dict):
        return {
            key: without_timings(item)
            for key, item in value.items()
            if not str(key).endswith("_ms")
        }
    if isinstance(value, list):
        return [without_timings(item) for item in value]
    return value


def without_counts(value):
    # The answer without timings or the registry's examined count.
    value = without_timings(value)
    for item in value["coverage"]:
        if item["source_type"] == "entity_registry":
            item["items_examined"] = None
    return value


class RegistryFilterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.harness = base.DirectProviderTests()
        self.sanitized: list[str] = []
        real = provider_module.sanitize_untrusted_data

        def counting(value, **kwargs):
            self.sanitized.extend(registry_entries_in(value))
            return real(value, **kwargs)

        patcher = patch.object(provider_module, "sanitize_untrusted_data", counting)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def collect(
        self, answer, *, replacement=None, destination_exists=False, secret=SECRET
    ):
        self.sanitized.clear()
        websocket = Registry(answer)
        provider = DirectHaImpactProvider(
            base.DirectProviderTests.Index(self.harness.snapshot(duplicate_count=2)),
            base.DirectProviderTests.Rest(destination_exists=destination_exists),
            websocket,
            secret=secret,
            ha_token=SECRET,
        )
        result = await provider.collect(
            {
                "entity_id": TARGET,
                "operation": "rename_entity" if replacement else "remove_entity",
                "replacement_entity_id": replacement,
                "include_indirect": True,
                "max_depth": 2,
                "source_types": ["automation", "blueprint", "script"],
                "detail_level": "evidence",
                "limit": 20,
                "refresh_index": False,
                "analysis_timestamp": "2026-07-14T12:00:00Z",
            }
        )
        registry_calls = [
            call for call in websocket.calls
            if call["type"] == "config/entity_registry/list"
        ]
        self.assertEqual(registry_calls, [{"type": "config/entity_registry/list"}])
        return result

    @staticmethod
    def registry_coverage(result):
        (item,) = [i for i in result.coverage if i.source_type == "entity_registry"]
        return item

    async def test_only_the_requested_entries_reach_the_sanitizer(self):
        result = await self.collect(registry(LARGE, middle=[target_entry()]))
        self.assertEqual(self.sanitized, [TARGET])
        self.assertTrue(result.target["registry_entry_exists"])

    async def test_a_rename_sanitizes_the_target_and_the_destination_only(self):
        result = await self.collect(
            registry(LARGE, middle=[target_entry(), target_entry(REPLACEMENT)]),
            replacement=REPLACEMENT,
        )
        self.assertEqual(sorted(self.sanitized), sorted([TARGET, REPLACEMENT]))
        # The destination's registry entry alone proves the conflict.
        self.assertTrue(result.replacement_conflict)

    async def test_items_examined_is_the_registry_length(self):
        answer = registry(LARGE, middle=[target_entry()])
        result = await self.collect(answer)
        coverage = self.registry_coverage(result)
        self.assertEqual(coverage.completeness, "complete")
        self.assertEqual(coverage.items_examined, len(answer))
        self.assertEqual(coverage.items_examined, LARGE + 1)

    async def test_items_examined_keeps_todays_counting_rule(self):
        # Today's count is the distinct lower-cased, well-formed entity ids:
        # case duplicates count once, malformed entries not at all.
        answer = registry(
            10,
            middle=[
                target_entry(),
                target_entry("SENSOR.SYNTHETIC_00001"),
                "not an entry",
                7,
                {"platform": "no id"},
                target_entry("not-an-entity-id"),
            ],
        )
        result = await self.collect(answer)
        self.assertEqual(self.registry_coverage(result).items_examined, 11)

    async def test_a_case_duplicate_resolves_as_today(self):
        # The later entry for the same lower-cased id wins, as the dict did.
        answer = registry(
            20,
            middle=[
                target_entry(platform="earlier"),
                target_entry(TARGET.upper(), platform="later"),
            ],
        )
        result = await self.collect(answer)
        self.assertEqual(result.target["platform"], "later")

    async def test_the_answer_is_unchanged_by_the_rest_of_the_registry(self):
        # No secret anywhere: a 5,000-entry registry gives the same answer as
        # one holding only the target, except the examined count.
        small = await self.collect([target_entry()])
        large = await self.collect(registry(LARGE, middle=[target_entry()]))
        self.assertEqual(self.registry_coverage(small).items_examined, 1)
        self.assertEqual(self.registry_coverage(large).items_examined, LARGE + 1)

        def public(result):
            value = without_timings(asdict(result))
            for item in value["coverage"]:
                if item["source_type"] == "entity_registry":
                    item["items_examined"] = None
            return value

        self.assertEqual(public(large), public(small))

    async def test_a_secret_in_the_target_entry_is_redacted(self):
        result = await self.collect(
            registry(
                LARGE,
                middle=[target_entry(area_id=f"area token={SECRET}")],
            )
        )
        encoded = json.dumps(without_timings(asdict(result)), default=str)
        self.assertNotIn(SECRET, encoded)
        self.assertIn("[REDACTED:token]", result.target["area_id"])

    async def test_a_secret_in_another_entry_never_reaches_the_answer(self):
        answer = registry(LARGE, middle=[target_entry()])
        answer[3] = synthetic(3, area_id=f"area token={SECRET}")
        result = await self.collect(answer)
        encoded = json.dumps(without_timings(asdict(result)), default=str)
        self.assertNotIn(SECRET, encoded)
        self.assertNotIn("synthetic_00003", encoded)

    async def test_an_absent_target_entry_is_reported_absent(self):
        result = await self.collect(registry(LARGE))
        self.assertEqual(self.sanitized, [])
        self.assertFalse(result.target["registry_entry_exists"])
        self.assertEqual(self.registry_coverage(result).items_examined, LARGE)

    async def test_a_registry_that_is_not_a_list_is_unavailable_as_today(self):
        result = await self.collect({"entity_id": TARGET})
        coverage = self.registry_coverage(result)
        self.assertEqual(coverage.completeness, "unavailable")
        self.assertEqual(coverage.items_examined, 0)
        self.assertEqual(coverage.failed_items, 1)
        self.assertEqual(
            coverage.warnings, ["Exact entity-registry evidence was unavailable."]
        )
        self.assertFalse(result.target["registry_entry_exists"])

    async def test_a_target_entry_that_fails_sanitization_fails_closed(self):
        real = provider_module.sanitize_untrusted_data

        def failing(value, **kwargs):
            if TARGET in registry_entries_in(value):
                return SanitizationResult(
                    value=None,
                    redacted_field_count=0,
                    redaction_categories=(),
                    failed_closed=True,
                )
            return real(value, **kwargs)

        with patch.object(provider_module, "sanitize_untrusted_data", failing):
            with self.assertRaises(GovernanceError) as refused:
                await self.collect(registry(LARGE, middle=[target_entry()]))
        self.assertEqual(refused.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)

    async def test_a_target_entry_whose_sanitization_fails_inside_the_list_fails_closed(self):
        # Added in the r1 correction (Cursor 759-R1-F2): a field-level
        # sanitizer failure sets failed_closed and still returns the list,
        # with the target entry in it. The flag alone must refuse.
        real = provider_module.sanitize_untrusted_data
        seen = []

        def failing(value, **kwargs):
            if TARGET in registry_entries_in(value):
                result = real(value, **kwargs)
                self.assertIsInstance(result.value, list)
                seen.append(registry_entries_in(result.value))
                return SanitizationResult(
                    value=result.value,
                    redacted_field_count=result.redacted_field_count,
                    redaction_categories=result.redaction_categories,
                    failed_closed=True,
                )
            return real(value, **kwargs)

        with patch.object(provider_module, "sanitize_untrusted_data", failing):
            with self.assertRaises(GovernanceError) as refused:
                await self.collect(registry(LARGE, middle=[target_entry()]))
        self.assertEqual(refused.exception.code, ErrorCode.ANALYSIS_UNAVAILABLE)
        self.assertEqual(seen, [[TARGET]])

    async def test_a_non_target_entry_that_fails_sanitization_no_longer_fails_the_analysis(self):
        # Ruling (754 addendum, point 1, accepted and disclosed): a malformed
        # non-target registry entry no longer fails the whole analysis. It is
        # never sanitized and never output. Today the whole-registry pass
        # failed closed on it with ANALYSIS_UNAVAILABLE.
        bad = "sensor.synthetic_00003"
        real = provider_module.sanitize_untrusted_data

        def failing(value, **kwargs):
            self.sanitized.extend(registry_entries_in(value))
            if bad in registry_entries_in(value):
                return SanitizationResult(
                    value=None,
                    redacted_field_count=0,
                    redaction_categories=(),
                    failed_closed=True,
                )
            return real(value, **kwargs)

        clean = await self.collect(registry(LARGE, middle=[target_entry()]))
        with patch.object(provider_module, "sanitize_untrusted_data", failing):
            result = await self.collect(registry(LARGE, middle=[target_entry()]))
        self.assertNotIn(bad, self.sanitized)
        self.assertEqual(self.registry_coverage(result).items_examined, LARGE + 1)
        self.assertNotIn(bad, json.dumps(without_timings(asdict(result)), default=str))
        self.assertEqual(
            without_timings(asdict(result)), without_timings(asdict(clean))
        )

    async def test_a_target_entry_whose_sanitized_id_differs_is_absent_as_today(self):
        # Ruling (754 addendum, point 2): matching moves to the raw lower-cased
        # id, but a matched entry whose sanitized id is not the requested id is
        # treated exactly as today. Today the sanitized registry was keyed by
        # the sanitized id, so such an entry was not found: the answer equals
        # one from a registry without that entry, except the examined count
        # (see the next test).
        # Here the provider's known secret is the target's object id, so the
        # sanitizer rewrites the entry's id (pinned on today's code,
        # release/2.18.0 0e41d81e).
        secret = TARGET.split(".", 1)[1]
        redacted = await self.collect(
            registry(10, middle=[target_entry(platform="redacted")]), secret=secret
        )
        without = await self.collect(registry(10), secret=secret)
        self.assertFalse(redacted.target["registry_entry_exists"])
        self.assertEqual(self.registry_coverage(redacted).items_examined, 11)
        self.assertEqual(self.registry_coverage(without).items_examined, 10)
        self.assertEqual(
            without_counts(asdict(redacted)), without_counts(asdict(without))
        )
        self.assertNotIn(
            "redacted", json.dumps(without_timings(asdict(redacted)), default=str)
        )

    async def test_an_entry_whose_id_holds_a_known_secret_is_counted(self):
        # Architect (754, disclosed in the same sentence as the marker-number
        # note): items_examined counts every well-formed id read, including a
        # non-target entry whose id holds a known secret. Today (release/2.18.0
        # 0e41d81e) the whole-registry sanitize rewrote that id, the rewritten
        # id was malformed and skipped, and the count was one less: 11 here,
        # where the build gives 12. The entry is still never sanitized or
        # output, and the target is found as before.
        secret = "synthetic_secret_object"
        answer = registry(
            10, middle=[target_entry(), synthetic(99, entity_id=f"sensor.{secret}")]
        )
        result = await self.collect(answer, secret=secret)
        self.assertEqual(self.registry_coverage(result).items_examined, len(answer))
        self.assertEqual(len(answer), 12)
        self.assertEqual(self.sanitized, [TARGET])
        self.assertTrue(result.target["registry_entry_exists"])
        self.assertNotIn(secret, json.dumps(without_timings(asdict(result)), default=str))


    async def test_the_filter_yields_to_the_event_loop(self):
        # Added with the implementation (Builder C, D4, LOAD RULE): on a
        # large registry the filter hands the loop back every 500 entries, so
        # other tasks run while it walks. A ticker task advances only when the
        # loop is free; the fakes answer without suspending.
        ticks = 0
        stop = asyncio.Event()

        async def ticker():
            nonlocal ticks
            while not stop.is_set():
                ticks += 1
                await asyncio.sleep(0)

        alone = await self.collect(registry(10, middle=[target_entry()]))
        task = asyncio.create_task(ticker())
        await asyncio.sleep(0)
        ticks = 0
        result = await self.collect(registry(LARGE, middle=[target_entry()]))
        stop.set()
        await task
        self.assertEqual(self.registry_coverage(result).items_examined, LARGE + 1)
        self.assertTrue(result.target["registry_entry_exists"])
        self.assertTrue(alone.target["registry_entry_exists"])
        self.assertGreaterEqual(ticks, (LARGE + 1) // 500)

if __name__ == "__main__":
    unittest.main()
