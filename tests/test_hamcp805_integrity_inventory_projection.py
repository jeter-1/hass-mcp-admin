"""HAMCP-805 (E3): keep configuration_integrity_analysis off the event loop.

At house scale the integrity read held the event loop for one contiguous
block of several seconds: it sanitized every attribute of every /states row
and every entity-registry row, then kept three keys of each, and it admitted
every finding with no yield (HAMCP-805 diagnosis in the 2.19.0 Builder B
handoff). E3 projects each row to the keys read afterwards before it screens
and sanitizes, sanitizes in slices that end with the cooperative hop, and
yields in the admit loop and in the dependency scan.

Architect conditions (2026-12-17 ruling on E3):

(i) a DIFFERENTIAL test: with known secrets, credential-like keys and a
    fail-closed attribute in the fixture, every output value of the projected
    and sliced read is byte-identical to the base read. ``base_inventory``
    below is the base algorithm, copied from ``integrity/provider.py`` at
    14469502 (``_current_states`` / ``_entity_registry`` /
    ``_screen_inventory``), so the comparison holds on any later tip;
(ii) the one behaviour change is stated: a fail-closed sanitizer result on an
    attribute that is never read no longer withholds the whole inventory.
    Every value that is output is still screened and sanitized, and a
    fail-closed result on a value that is output still fails the inventory.

Synthetic fixtures only; offline. No Home Assistant entry point is reached.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import math
import random
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.integrity import provider as integrity_module  # noqa: E402
from ha_mcp_engineering.integrity.provider import (  # noqa: E402
    REGISTRY_TEXT_KEYS,
    STATE_TEXT_KEYS,
    DirectHaIntegrityProvider,
)
from ha_mcp_engineering.sanitization import (  # noqa: E402
    MARKER_COLLISION,
    SANITIZATION_FAILURE_MARKER,
    sanitize_untrusted_data,
)
from ha_mcp_engineering.untrusted_text import screen_fields  # noqa: E402

SECRET = "synthetic-engineering-secret-0805"
TOKEN = "synthetic-ha-token-0805-not-a-credential"
SLICE_ROWS = 250
HOP = "yield_to_due_work"


class RaisingRepr:
    """A value the sanitizer cannot render: it fails closed on it."""

    def __repr__(self):
        raise RuntimeError("synthetic unrenderable value")


class RaisingKey:
    """A mapping key whose text cannot be produced."""

    def __hash__(self):
        return 805

    def __eq__(self, other):
        return self is other

    def __str__(self):
        raise RuntimeError("synthetic unrenderable key")


# ---------------------------------------------------------------- base copy


def _canonical_entity_id(value):
    return integrity_module._canonical_entity_id(value)


def base_screen(rows, text_keys):
    """``_screen_inventory`` at 14469502."""

    output, withheld_rows, withheld_text = [], 0, 0
    for item in rows:
        if not isinstance(item, dict):
            output.append(item)
            continue
        screened, withheld_ids, withheld_fields = screen_fields(
            item, identifier_keys=("entity_id",), text_keys=text_keys,
            known_secrets=(SECRET, TOKEN),
        )
        if withheld_ids:
            withheld_rows += 1
            continue
        withheld_text += len(withheld_fields)
        output.append(screened)
    return output, withheld_rows, withheld_text


def base_inventory(rows, kind):
    """``_current_states`` / ``_entity_registry`` at 14469502, after the read."""

    text_keys = STATE_TEXT_KEYS if kind == "states" else REGISTRY_TEXT_KEYS
    value, withheld_rows, withheld_text = base_screen(rows, text_keys)
    safe = sanitize_untrusted_data(value, known_secrets=(SECRET, TOKEN), max_string=500)
    if safe.failed_closed or not isinstance(safe.value, list):
        raise TypeError(f"{kind} inventory sanitation failed")
    output = {}
    for item in safe.value:
        if not isinstance(item, dict):
            continue
        entity_id = str(item.get("entity_id") or "").strip().lower()
        if not _canonical_entity_id(entity_id):
            continue
        if kind == "states":
            output[entity_id] = {
                "entity_id": entity_id,
                "state": str(item.get("state") or "")[:128],
                "last_changed": str(item.get("last_changed") or "")[:64],
            }
        else:
            output[entity_id] = {
                "entity_id": entity_id,
                "platform": str(item.get("platform") or "")[:128] or None,
                "disabled_by": str(item.get("disabled_by") or "")[:64] or None,
            }
    return output, withheld_rows, withheld_text


def as_bytes(result):
    output, withheld_rows, withheld_text = result
    return json.dumps([output, withheld_rows, withheld_text], ensure_ascii=False).encode()


# ---------------------------------------------------------------- fixtures


def _attributes(i):
    return {
        "friendly_name": f"Synthetic sensor {i}",
        "unit_of_measurement": "°C",
        # Credential-like keys: the sanitizer redacts them by key.
        "password": f"synthetic-password-{i}",
        "api_key": f"synthetic-api-key-{i}",
        "access_token": TOKEN if i % 7 == 0 else f"synthetic-access-{i}",
        # Known secrets inside unused values.
        "note": f"see {SECRET} for row {i}" if i % 5 == 0 else "plain",
        "nested": {"token": f"synthetic-nested-{i}", "items": [{"k": k, "v": "x" * 20} for k in range(3)]},
        "marker_like": "[REDACTED:synthetic]" if i % 11 == 0 else "ok",
        "long": "y" * 900,
    }


def state_rows(count):
    """Rows crossing several slice boundaries, with a hazard near each one."""

    rows = []
    for i in range(count):
        entity_id = f"sensor.synthetic_{i:05d}"
        state = "21.5"
        last_changed = "2026-12-17T12:00:00+00:00"
        hazard = i % 50
        if hazard == 1:
            state = f"value {SECRET}"                 # secret in a kept text key
        elif hazard == 2:
            state = "z" * 700                         # truncation, then the 128 cut
        elif hazard == 3:
            state = "[REDACTED:sanitization_failure]"  # marker collision
        elif hazard == 4:
            state = None
        elif hazard == 5:
            state = 7
        elif hazard == 6:
            last_changed = f"{TOKEN}"                 # token in last_changed
        elif hazard == 7:
            entity_id = f"sensor.{SECRET}"            # identity carries a secret
        elif hazard == 8:
            entity_id = f"Sensor.Synthetic_Upper_{i:05d}"
        elif hazard == 9:
            entity_id = "not an entity id"
        elif hazard == 10:
            entity_id = f"sensor.synthetic_{i - 1:05d}"  # duplicate: the later row wins
        rows.append({
            "entity_id": entity_id,
            "state": state,
            "last_changed": last_changed,
            "last_updated": last_changed,
            "attributes": _attributes(i),
            "context": {"id": f"01SYNTHETIC{i:014d}", "parent_id": None, "user_id": None},
        })
    if count > 2 * SLICE_ROWS:
        rows[SLICE_ROWS - 1]["state"] = f"edge {SECRET}"
        rows[SLICE_ROWS]["state"] = f"edge {TOKEN}"
        rows.insert(SLICE_ROWS + 1, None)
        rows.insert(2 * SLICE_ROWS, "not a row")
    rows.insert(min(3, len(rows)), {"state": "no entity id"})
    return rows


def registry_rows(count):
    rows = []
    for i in range(count):
        entity_id = f"light.synthetic_{i:05d}"
        platform, disabled_by = "synthetic", None
        hazard = i % 40
        if hazard == 1:
            platform = f"synthetic {SECRET}"
        elif hazard == 2:
            disabled_by = "user"
        elif hazard == 3:
            platform = "p" * 700
        elif hazard == 4:
            entity_id = f"light.{SECRET}"
        elif hazard == 5:
            platform = None
        elif hazard == 6:
            disabled_by = "[REDACTED:redaction_marker_collision]"
        rows.append({
            "entity_id": entity_id, "platform": platform, "disabled_by": disabled_by,
            "unique_id": f"unique_{i}", "device_id": f"synthetic_device_{i % 30:03d}",
            "original_name": f"Synthetic {SECRET}" if i % 9 == 0 else f"Synthetic {i}",
            "options": {"conversation": {"should_expose": False}, "password": "synthetic"},
            "config_entry_id": f"synthetic_entry_{i % 4}", "labels": [], "categories": {},
        })
    if count > SLICE_ROWS:
        rows.insert(SLICE_ROWS, 12)
    return rows


class Rest:
    def __init__(self, rows):
        self.rows = rows

    async def request(self, method, path):
        return deepcopy(self.rows)


class WebSocket:
    def __init__(self, rows):
        self.rows = rows

    async def command(self, payload):
        return deepcopy(self.rows)


def provider(states=(), registry=()):
    return DirectHaIntegrityProvider(
        None, Rest(list(states)), WebSocket(list(registry)), secret=SECRET, ha_token=TOKEN,
    )


async def read(kind, rows):
    if kind == "states":
        return await provider(states=rows)._current_states()
    return await provider(registry=rows)._entity_registry()


class HopCounter:
    def __init__(self):
        self.count = 0

    async def __call__(self):
        self.count += 1
        await asyncio.sleep(0)


# ---------------------------------------------------------------- tests


class DifferentialTests(unittest.IsolatedAsyncioTestCase):
    """Condition (i): every output value is byte-identical to the base read.

    Mutant: a projection that drops ``last_changed`` (or keeps a different
    key set) changes the bytes; fails."""

    async def check(self, kind, rows):
        expected = as_bytes(base_inventory(deepcopy(rows), kind))
        actual = as_bytes(await read(kind, rows))
        self.assertEqual(actual, expected)
        return json.loads(actual)

    async def test_states_are_byte_identical_across_slices(self):
        output, withheld_rows, withheld_text = await self.check("states", state_rows(1201))
        # The fixture exercises what the comparison is for.
        self.assertGreater(withheld_rows, 0)
        self.assertGreater(withheld_text, 0)
        dumped = json.dumps(output)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn(TOKEN, dumped)
        self.assertIn(MARKER_COLLISION, dumped)
        self.assertIn("sensor.synthetic_upper_00008", output)

    async def test_registry_is_byte_identical_across_slices(self):
        output, withheld_rows, withheld_text = await self.check("registry", registry_rows(1001))
        self.assertGreater(withheld_rows, 0)
        self.assertGreater(withheld_text, 0)
        dumped = json.dumps(output)
        self.assertNotIn(SECRET, dumped)
        self.assertIn(MARKER_COLLISION, dumped)

    async def test_small_and_exact_slice_sizes_are_identical(self):
        for count in (0, 1, SLICE_ROWS - 1, SLICE_ROWS, SLICE_ROWS + 1, 2 * SLICE_ROWS):
            with self.subTest(count=count):
                rows = [row for row in state_rows(max(count, SLICE_ROWS + 2))
                        if isinstance(row, dict)][:count]
                await self.check("states", rows)
                await self.check("registry", [row for row in registry_rows(max(count, SLICE_ROWS + 1))
                                              if isinstance(row, dict)][:count])

    async def test_secrets_inside_mappings_in_kept_keys_are_redacted(self):
        # PR783-R1-03: the screen walks only text, lists and tuples, so a
        # secret inside a mapping in a kept key reaches the sanitizer, and
        # only its known secrets redact it. PR783-R1-07: an identity padded
        # past the 500-character bound is cut before the strip, as in base.
        # Mutants: known_secrets=(), either secret dropped, max_string
        # removed; each fails.
        for kind, rows_for, keys in (("states", state_rows, ("state", "last_changed")),
                                     ("registry", registry_rows, ("platform", "disabled_by"))):
            with self.subTest(kind=kind):
                rows = [row for row in rows_for(SLICE_ROWS + 20) if isinstance(row, dict)]
                planted = (0, 12, SLICE_ROWS + 3, SLICE_ROWS + 13)
                for index, secret in zip(planted, (SECRET, TOKEN, TOKEN, SECRET)):
                    for key in keys:
                        rows[index][key] = {"raw": secret, "items": [f"see {secret}"]}
                prefix = "sensor" if kind == "states" else "light"
                rows[20]["entity_id"] = " " * 495 + f"{prefix}.synthetic_padded"
                output, _rows, _text = await self.check(kind, rows)
                dumped = json.dumps(output)
                self.assertNotIn(SECRET, dumped)
                self.assertNotIn(TOKEN, dumped)
                self.assertNotIn(f"{prefix}.synthetic_padded", output)
                for index in planted:
                    entity_id = rows[index]["entity_id"]
                    for key in keys:
                        self.assertIn("[REDACTED", output[entity_id][key])


class FailClosedTests(unittest.IsolatedAsyncioTestCase):
    """Condition (ii): the one disclosed behaviour change, and what stays."""

    async def test_an_unread_attribute_that_fails_closed_no_longer_withholds_the_inventory(self):
        # Base: the whole state inventory is withheld (TypeError). E3: the
        # attribute is never read, so it is never sanitized, and every value
        # that is output is identical to the base read of the same rows
        # without the hazard. Mutant: projection removed; fails.
        rows = state_rows(300)
        clean = deepcopy(rows)
        rows[0]["attributes"]["unrenderable"] = RaisingRepr()
        rows[1]["attributes"][RaisingKey()] = "synthetic"
        rows[2][RaisingKey()] = "synthetic"
        with self.assertRaises(TypeError):
            base_inventory(deepcopy(rows), "states")
        self.assertEqual(as_bytes(await read("states", rows)),
                         as_bytes(base_inventory(clean, "states")))

    async def test_the_same_for_the_registry(self):
        rows = registry_rows(300)
        clean = deepcopy(rows)
        rows[0]["options"]["unrenderable"] = RaisingRepr()
        self.assertEqual(as_bytes(await read("registry", rows)),
                         as_bytes(base_inventory(clean, "registry")))

    async def test_a_read_value_that_fails_closed_still_withholds_the_inventory(self):
        # Unchanged from base: an output value is still sanitized, and its
        # fail-closed result still fails the whole inventory, in any slice.
        for kind, rows_for, key in (("states", state_rows, "state"),
                                    ("states", state_rows, "last_changed"),
                                    ("registry", registry_rows, "platform"),
                                    ("registry", registry_rows, "disabled_by")):
            for index in (0, SLICE_ROWS + 5, 600):
                with self.subTest(kind=kind, key=key, index=index):
                    rows = [row for row in rows_for(700) if isinstance(row, dict)]
                    rows[index][key] = RaisingRepr()
                    with self.assertRaises(TypeError):
                        base_inventory(deepcopy(rows), kind)
                    with self.assertRaises(TypeError):
                        await read(kind, rows)

    async def test_a_non_mapping_row_that_fails_closed_still_withholds_the_inventory(self):
        # PR783-R1-04: a row that is not a mapping passes through unprojected
        # and is sanitized as it is, so a row the sanitizer cannot render
        # still fails the inventory, as in base. Mutant: non-mapping rows
        # dropped before the sanitizer; fails.
        for kind, rows_for in (("states", state_rows), ("registry", registry_rows)):
            for index in (0, SLICE_ROWS + 5):
                with self.subTest(kind=kind, index=index):
                    rows = [row for row in rows_for(700) if isinstance(row, dict)]
                    rows.insert(index, RaisingRepr())
                    with self.assertRaises(TypeError):
                        base_inventory(deepcopy(rows), kind)
                    with self.assertRaises(TypeError):
                        await read(kind, rows)

    async def test_an_unreadable_entity_id_still_withholds_the_inventory(self):
        rows = [row for row in state_rows(400) if isinstance(row, dict)]
        rows[300]["entity_id"] = RaisingRepr()
        with self.assertRaises(TypeError):
            await read("states", rows)


class SliceTests(unittest.IsolatedAsyncioTestCase):
    """Each sanitize call holds at most one slice, and each slice ends with
    the cooperative hop. Mutants: whole-list sanitize; hop removed; fail."""

    async def sanitized_sizes(self, kind, rows):
        sizes = []
        real = integrity_module.sanitize_untrusted_data

        def spy(value, **kwargs):
            if isinstance(value, list):
                sizes.append(len(value))
            return real(value, **kwargs)

        hop = HopCounter()
        with patch.object(integrity_module, "sanitize_untrusted_data", spy), \
                patch.object(integrity_module, HOP, hop, create=True):
            await read(kind, rows)
        return sizes, hop.count

    async def test_states_sanitize_in_bounded_slices_with_a_hop(self):
        rows = state_rows(1201)
        sizes, hops = await self.sanitized_sizes("states", rows)
        self.assertTrue(sizes)
        self.assertLessEqual(max(sizes), SLICE_ROWS)
        self.assertGreaterEqual(hops, math.ceil(len(rows) / SLICE_ROWS) - 1)

    async def test_registry_sanitizes_in_bounded_slices_with_a_hop(self):
        rows = registry_rows(1001)
        sizes, hops = await self.sanitized_sizes("registry", rows)
        self.assertLessEqual(max(sizes), SLICE_ROWS)
        self.assertGreaterEqual(hops, math.ceil(len(rows) / SLICE_ROWS) - 1)

    async def test_each_sanitized_row_is_projected(self):
        seen = []
        real = integrity_module.sanitize_untrusted_data

        def spy(value, **kwargs):
            if isinstance(value, list):
                seen.extend(item for item in value if isinstance(item, dict))
            return real(value, **kwargs)

        with patch.object(integrity_module, "sanitize_untrusted_data", spy):
            await read("states", state_rows(300))
            await read("registry", registry_rows(300))
        self.assertTrue(seen)
        allowed = {"entity_id", *STATE_TEXT_KEYS} | {"entity_id", *REGISTRY_TEXT_KEYS}
        for row in seen:
            self.assertLessEqual(set(row), allowed)
            self.assertNotIn("attributes", row)



# ------------------------------------------------- admit loop and scan hops

ADMIT_RUN = 64
AUTOMATIONS = 120
DEDUPE_SLICE_ROWS = 250
SLICED_DEDUPE = "_deduplicate_identical_entity_registry_records_sliced"


def longest_run(events, kind):
    """The most ``kind`` events with no hop between them."""

    longest = current = 0
    for event in events:
        current = current + 1 if event == kind else 0
        longest = max(longest, current)
    return longest


class Recorder:
    def __init__(self, events):
        self.events = events

    async def __call__(self):
        self.events.append("hop")
        await asyncio.sleep(0)


async def synthetic_index(count=AUTOMATIONS):
    from tests.hamcp209_fixtures import (
        SyntheticHomeAssistant,
        SyntheticRest,
        SyntheticWebSocket,
        generated_automations,
    )
    from ha_mcp_engineering.dependency.index import DependencyIndex
    from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider

    ha = SyntheticHomeAssistant(generated_automations(count))
    index = DependencyIndex(DirectHaDependencyProvider(
        SyntheticRest(ha), SyntheticWebSocket(ha), secret=SECRET))
    return ha, index


class AdmitLoopHopTests(unittest.IsolatedAsyncioTestCase):
    """The admit loop ends a slice with the hop at least every 64 findings.

    Mutant: the admit-loop hop removed; the run equals every admitted
    finding (480 here) and fails."""

    async def test_no_more_than_64_findings_are_admitted_without_a_hop(self):
        from tests.hamcp209_fixtures import SyntheticRest, SyntheticWebSocket, read_blueprint
        from ha_mcp_engineering.integrity.service import ConfigurationIntegrityAnalysisService

        with patch("ha_mcp_engineering.dependency.provider._read_blueprint_with_status",
                   side_effect=read_blueprint):
            ha, index = await synthetic_index()
            await index.get(refresh=True)
            events = []
            real = integrity_module.screen_fields

            def spy(*args, **kwargs):
                # The inventory screen names only the entity ID; every other
                # call is one admitted record.
                if kwargs.get("identifier_keys") != ("entity_id",):
                    events.append("admit")
                return real(*args, **kwargs)

            service = ConfigurationIntegrityAnalysisService(DirectHaIntegrityProvider(
                index, SyntheticRest(ha), SyntheticWebSocket(ha), secret=SECRET, ha_token=TOKEN))
            with patch.object(integrity_module, "screen_fields", spy), \
                    patch.object(integrity_module, HOP, Recorder(events), create=True):
                result = await service.analyze(source_types=["automation", "script"],
                                               detail_level="summary")
        self.assertGreater(events.count("admit"), 3 * ADMIT_RUN)
        self.assertLessEqual(longest_run(events, "admit"), ADMIT_RUN)
        self.assertTrue(result.data)


class DependencyScanHopTests(unittest.IsolatedAsyncioTestCase):
    """The dependency scan hops between automations, and the registry
    deduplication runs in slices with the same result.

    Mutants: the per-automation hop removed (run 120); the dedupe hop
    removed; the scan calling the whole-list dedupe; the byte-slice clause
    removed; the twin skipping the size bound; each fails."""

    async def test_each_automation_is_extracted_in_its_own_slice(self):
        from tests.hamcp209_fixtures import read_blueprint
        from ha_mcp_engineering.dependency import provider as dependency_module

        events = []
        real = dependency_module.extract_document_with_obligations

        def spy(*args, **kwargs):
            if kwargs.get("source_type") == "automation":
                events.append("automation")
            return real(*args, **kwargs)

        with patch("ha_mcp_engineering.dependency.provider._read_blueprint_with_status",
                   side_effect=read_blueprint), \
                patch.object(dependency_module, "extract_document_with_obligations", spy), \
                patch.object(dependency_module, HOP, Recorder(events), create=True):
            _ha, index = await synthetic_index()
            snapshot, *_ = await index.get(refresh=True)
        self.assertEqual(events.count("automation"), AUTOMATIONS)
        self.assertLessEqual(longest_run(events, "automation"), 1)
        self.assertTrue(snapshot.findings)

    async def test_the_scan_deduplicates_the_registry_in_slices(self):
        from tests.hamcp209_fixtures import read_blueprint
        from ha_mcp_engineering.dependency import provider as dependency_module

        sliced = getattr(dependency_module, SLICED_DEDUPE)
        calls = []

        async def spy(registry):
            calls.append(len(registry))
            return await sliced(registry)

        def whole(registry):
            raise AssertionError("the scan used the whole-list deduplication")

        with patch("ha_mcp_engineering.dependency.provider._read_blueprint_with_status",
                   side_effect=read_blueprint), \
                patch.object(dependency_module, SLICED_DEDUPE, spy), \
                patch.object(dependency_module,
                             "_deduplicate_identical_entity_registry_records", whole):
            _ha, index = await synthetic_index(10)
            await index.get(refresh=True)
        self.assertEqual(len(calls), 1)

    async def test_sliced_deduplication_equals_the_whole_list_result(self):
        from ha_mcp_engineering.dependency import provider as dependency_module

        sliced = getattr(dependency_module, SLICED_DEDUPE)
        whole = dependency_module._deduplicate_identical_entity_registry_records

        def row(i, **extra):
            return {"entity_id": f"sensor.synthetic_dedupe_{i:05d}", "platform": "synthetic",
                    "unique_id": f"unique_{i}", "disabled_by": None, **extra}

        mixed = []
        for i in range(3 * DEDUPE_SLICE_ROWS + 17):
            mixed.append(row(i))
            if i % 7 == 0:
                mixed.append(row(i))                      # identical duplicate
            if i % 11 == 0:
                mixed.append(row(i, platform="other"))    # conflicting duplicate
            if i % 13 == 0:
                mixed.append({"entity_id": "Not Valid"})  # invalid identity
            if i % 17 == 0:
                mixed.append(None)
        # Duplicates across a slice edge.
        mixed.insert(DEDUPE_SLICE_ROWS, row(DEDUPE_SLICE_ROWS - 1))
        # A total canonical-byte budget that runs out mid-list: the carried
        # budget, not a per-slice one, decides which later pairs stay.
        wide = "x" * (dependency_module.MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES - 200)
        budget = [row(i, note=wide) for i in range(300) for _ in (0, 1)]
        def seeded(seed):
            # A property over random mixes: identical and conflicting
            # duplicates (near and across slice edges), invalid identities,
            # non-dict rows, and record sizes that vary.
            rng = random.Random(seed)
            rows = []
            for _ in range(rng.randrange(1, 4 * DEDUPE_SLICE_ROWS)):
                pick = rng.random()
                i = rng.randrange(0, 300)
                if pick < 0.6:
                    rows.append(row(i, size="y" * rng.randrange(0, 400)))
                elif pick < 0.8:
                    rows.append(row(i))
                elif pick < 0.88:
                    rows.append(row(i, platform=rng.choice(["a", "b"])))
                elif pick < 0.94:
                    rows.append({"entity_id": rng.choice(["Not Valid", None, 7, "x"])})
                else:
                    rows.append(rng.choice([None, "not a row", 12, []]))
            return rows

        expected = {}
        fixtures = [("empty", []), ("one", [row(0)]), ("mixed", mixed), ("budget", budget),
                    *((f"seed {seed}", seeded(seed)) for seed in range(6))]
        for name, registry in fixtures:
            with self.subTest(name=name):
                events = []
                with patch.object(dependency_module, HOP, Recorder(events), create=True):
                    result = await sliced(deepcopy(registry))
                expected[name] = whole(deepcopy(registry))
                self.assertEqual(result, expected[name])
                self.assertGreaterEqual(
                    events.count("hop"), math.ceil(len(registry) / DEDUPE_SLICE_ROWS) - 1)
        # The fixtures exercise what the comparison is for: duplicates are
        # collapsed, and the byte budget runs out part way (600 -> 472).
        # Most seeds collapse something (5 of 6 at the time of writing).
        self.assertGreaterEqual(sum(len(expected[name]) < len(registry)
                                    for name, registry in fixtures[4:]), 4)
        self.assertLess(len(expected["mixed"]), len(mixed))
        self.assertLess(len(expected["budget"]), len(budget))
        self.assertGreater(len(expected["budget"]), len(budget) // 2)

    async def test_a_group_with_an_unretained_record_is_never_collapsed(self):
        # PR783-R1-02: when any record of a group is not retained (too
        # large, too deep, or past the total budget), the twin keeps every
        # record of the group, as the whole-list helper does, so the record
        # still fails closed downstream. Mutant: the None guard weakened to
        # "one retained value"; fails.
        from ha_mcp_engineering.dependency import provider as dependency_module

        sliced = getattr(dependency_module, SLICED_DEDUPE)
        whole = dependency_module._deduplicate_identical_entity_registry_records
        record_bound = dependency_module.MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES

        def row(name, **extra):
            return {"entity_id": f"sensor.synthetic_peer_{name}", "platform": "synthetic",
                    "labels": ["synthetic_safe"], **extra}

        deep = current = {}
        for _ in range(dependency_module.MAX_ENTITY_REGISTRY_CANONICAL_RECORD_DEPTH + 2):
            current["n"] = {}
            current = current["n"]
        filler = [row(f"filler_{i:04d}") for i in range(SLICE_ROWS + 7)]
        peers = [
            row("large"), row("large", labels=["synthetic_critical"], note="x" * (record_bound + 1)),
            row("deep"), row("deep", nested=deep),
            row("triple"), row("triple"), row("triple", note="x" * (record_bound + 1)),
        ]

        # The total budget runs out on the second record of a pair: with one
        # prefix record or none, one of the two offsets straddles.
        wide = "x" * (record_bound - 200)
        for prefix in (0, 1):
            budget = ([row(f"single_{i}", note=wide) for i in range(prefix)]
                      + [row(f"pair_{i:03d}", note=wide) for i in range(300) for _ in (0, 1)])
            retained, first_unretained = 0, None
            for index, item in enumerate(budget):
                canonical, retained, _exceeded = (
                    dependency_module._bounded_registry_canonical_bytes(
                        item, retained_bytes=retained))
                if canonical is None:
                    first_unretained = index
                    break
            if first_unretained is not None and (first_unretained - prefix) % 2 == 1:
                break
        else:
            self.fail("no budget offset straddles a pair")
        straddling = budget[first_unretained]["entity_id"]

        for name, registry, groups in (
                ("peers", filler + peers, ("large", "deep", "triple")),
                ("budget", budget, (straddling.removeprefix("sensor.synthetic_peer_"),))):
            with self.subTest(name=name):
                with patch.object(dependency_module, HOP, Recorder([]), create=True):
                    result = await sliced(deepcopy(registry))
                self.assertEqual(result, whole(deepcopy(registry)))
                for group in groups:
                    entity_id = f"sensor.synthetic_peer_{group}"
                    self.assertEqual(
                        sum(item.get("entity_id") == entity_id for item in result),
                        sum(item.get("entity_id") == entity_id for item in registry))
        # The fixtures still collapse what can be collapsed.
        self.assertLess(len(whole(deepcopy(budget))), len(budget))


    async def test_large_records_hop_on_bytes_before_the_row_count(self):
        # 200 records near the 64 KiB record bound: fewer rows than one row
        # slice, so only the byte clause can hop (about every 32 records).
        from ha_mcp_engineering.dependency import provider as dependency_module

        sliced = getattr(dependency_module, SLICED_DEDUPE)
        whole = dependency_module._deduplicate_identical_entity_registry_records
        wide = "x" * (dependency_module.MAX_ENTITY_REGISTRY_CANONICAL_RECORD_BYTES - 200)
        registry = [{"entity_id": f"sensor.synthetic_wide_{i:05d}", "platform": "synthetic",
                     "note": wide} for i in range(200)]
        self.assertLess(len(registry), DEDUPE_SLICE_ROWS)
        events = []
        with patch.object(dependency_module, HOP, Recorder(events), create=True):
            result = await sliced(deepcopy(registry))
        self.assertEqual(result, whole(deepcopy(registry)))
        per_slice = dependency_module.DEDUPE_SLICE_BYTES // len(wide) + 1
        self.assertGreaterEqual(events.count("hop"), len(registry) // per_slice - 1)

    async def test_an_oversized_registry_is_returned_unchanged_like_the_whole_list(self):
        # Over the snapshot bound the whole-list helper keeps every record
        # (the bound fails closed downstream); the twin must do the same.
        from ha_mcp_engineering.dependency import provider as dependency_module

        sliced = getattr(dependency_module, SLICED_DEDUPE)
        whole = dependency_module._deduplicate_identical_entity_registry_records
        row = {"entity_id": "sensor.synthetic_bound_00001", "platform": "synthetic"}
        registry = [dict(row) for _ in range(6)]
        with patch.object(dependency_module, "MAX_EXPAND_SNAPSHOT_ENTITIES", 5), \
                patch.object(dependency_module, HOP, Recorder([]), create=True):
            result = await sliced(registry)
            expected = whole(list(registry))
        self.assertIs(result, registry)
        self.assertEqual(result, expected)
        self.assertEqual(len(result), 6)


class ProbeModelTests(unittest.TestCase):
    """The Evidence probe's dependency model keeps the diagnosed house size,
    and the probe measures both E3 paths as bounded paths (k = 0)."""

    def test_the_model_has_the_house_composition(self):
        from tests.hamcp805_dependency_house import DEPENDENCY_HOUSE, DependencyHouse

        model = DependencyHouse()
        self.assertEqual(
            (len(model.states()), len(model.registry()), len(model.automations)),
            (DEPENDENCY_HOUSE.states, DEPENDENCY_HOUSE.registry, DEPENDENCY_HOUSE.automations),
        )
        self.assertEqual((DEPENDENCY_HOUSE.states, DEPENDENCY_HOUSE.registry,
                          DEPENDENCY_HOUSE.automations), (1_956, 3_003, 127))

    def test_both_paths_are_measured_and_bounded(self):
        from tests.test_hamcp738_load_counts import BOUNDS, DEPENDENCY_PATHS, MEASURED

        # HAMCP-818 adds the incident and handoff inventories to the same probe.
        self.assertEqual(DEPENDENCY_PATHS, (
            "index_build", "configuration_integrity_analysis",
            "incident_inventories", "handoff_state_inventory",
            "yaml_collection", "yaml_collection_file_bound",
        ))
        for name in DEPENDENCY_PATHS:
            self.assertIn(name, MEASURED)
            self.assertEqual(BOUNDS[name], 0)


if __name__ == "__main__":
    unittest.main()
