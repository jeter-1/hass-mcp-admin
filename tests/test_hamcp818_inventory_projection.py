"""HAMCP-818: project and slice the incident and handoff inventory reads.

``incident_correlation`` and ``handoff_generation`` read the whole /states
list (and incident the whole entity registry) and sanitized every attribute
of every row in one call, on the event loop, before keeping a few keys. 818
projects each row to the keys read afterwards and sanitizes in slices of 250
rows that end with the cooperative hop (the E3 / HAMCP-805 pattern), through
one leaf helper, ``inventory_slices.sanitized_slices`` (818-1 A). Every row is
kept (818-2 A).

Keys read afterwards:
- incident states: ``entity_id``, ``state``, ``last_changed``,
  ``last_updated`` (timeline, integrity rules and fingerprint);
- incident registry: ``entity_id``, ``platform``, ``disabled_by``;
- handoff states: ``entity_id`` and ``attributes.id``.

The base algorithms are copied below from 32d1ad43 so the differentials hold
on any later tip. Disclosed behaviour changes, pinned here old vs new:
(a) a fail-closed value in a key that is never read no longer fails the
    inventory;
(b) a HAMCP-790 redaction collision among keys that are never read no longer
    withholds the row (incident, handoff) or the ``attributes`` mapping
    (handoff).
A fail-closed value, or a collision, in a value that IS read is still
withheld exactly as before, and a secret in a key that is never read does not
appear in any output.

Synthetic fixtures only; offline. No Home Assistant entry point is reached.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
import importlib
import itertools
import json
import math
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))
sys.path.insert(0, str(ROOT))

from ha_mcp_engineering.dependency.index import DependencyIndex  # noqa: E402
from ha_mcp_engineering.dependency.provider import DirectHaDependencyProvider  # noqa: E402
from ha_mcp_engineering.errors import HomeAssistantApiError  # noqa: E402
from ha_mcp_engineering.handoff import provider as handoff_module  # noqa: E402
from ha_mcp_engineering.handoff import service as handoff_service_module  # noqa: E402
from ha_mcp_engineering.handoff.provider import EngineeringHandoffProvider  # noqa: E402
from ha_mcp_engineering.handoff.service import HandoffGenerationService  # noqa: E402
from ha_mcp_engineering.incident import provider as incident_module  # noqa: E402
from ha_mcp_engineering.incident import service as incident_service_module  # noqa: E402
from ha_mcp_engineering.incident.provider import DirectHaIncidentProvider  # noqa: E402
from ha_mcp_engineering.incident.service import IncidentCorrelationService  # noqa: E402
from ha_mcp_engineering.reliability.provider import DirectHaReliabilityProvider  # noqa: E402
from ha_mcp_engineering.sanitization import sanitize_untrusted_data  # noqa: E402

from tests.hamcp209_fixtures import (  # noqa: E402
    SyntheticHomeAssistant,
    SyntheticRest,
    SyntheticWebSocket,
    record,
)

SECRET = "synthetic-engineering-secret-0818"
TOKEN = "synthetic-ha-token-0818-not-a-credential"
UNREAD_MARKER = "UNREAD-MARKER-0818"
SLICE_ROWS = 250
STATE_KEYS = ("entity_id", "state", "last_changed", "last_updated")
REGISTRY_KEYS = ("entity_id", "platform", "disabled_by")


def slices_module():
    return importlib.import_module("ha_mcp_engineering.inventory_slices")


class RaisingRepr:
    """A value the sanitizer cannot render: it fails closed on it."""

    def __repr__(self):
        raise RuntimeError("synthetic unrenderable value")


class ReadOnlyRow(Mapping):
    """A mapping row that is not a dict (the sanitizer accepts any Mapping)."""

    def __init__(self, data):
        self._data = dict(data)

    def __getitem__(self, key):
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __repr__(self):
        return f"ReadOnlyRow({self._data!r})"


class RaisingKey:
    """A mapping key whose text cannot be produced."""

    def __hash__(self):
        return 818

    def __eq__(self, other):
        return self is other

    def __str__(self):
        raise RuntimeError("synthetic unrenderable key")


# ---------------------------------------------------------------- base copies (32d1ad43)


async def base_states(self):
    """``DirectHaIncidentProvider._states`` at 32d1ad43."""

    m = incident_module
    started = time.perf_counter()
    try:
        value = await self.rest_client.request("GET", m.rest_path("/states"))
        if not isinstance(value, list):
            raise TypeError("states inventory is invalid")
        safe = sanitize_untrusted_data(value, known_secrets=(self.secret, self.ha_token), max_string=500)
        if safe.failed_closed or not isinstance(safe.value, list):
            raise TypeError("states inventory sanitation failed")
        output = {}
        for item in safe.value:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entity_id") or "").lower()
            if m.valid_entity_id(entity_id):
                output[entity_id] = item
        return output, m.IncidentSourceCoverage("current_state", "direct_ha_api", "current_entity_state", "complete", True, True,
            len(output), 0, [], (time.perf_counter() - started) * 1000, False, None, True)
    except Exception:
        return {}, m._failed_coverage("current_state", "current_entity_state", True, started)


async def base_registry(self):
    """``DirectHaIncidentProvider._registry`` at 32d1ad43."""

    m = incident_module
    started = time.perf_counter()
    try:
        value = await self.websocket_client.command({"type": "config/entity_registry/list"})
        if not isinstance(value, list):
            raise TypeError("entity registry is invalid")
        safe = sanitize_untrusted_data(value, known_secrets=(self.secret, self.ha_token), max_string=500)
        if safe.failed_closed or not isinstance(safe.value, list):
            raise TypeError("entity registry sanitation failed")
        output = {}
        for item in safe.value:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("entity_id") or "").lower()
            if m.valid_entity_id(entity_id):
                output[entity_id] = item
        return output, m.IncidentSourceCoverage("entity_registry", "direct_ha_api", "entity_registry_read", "complete", True, True,
            len(output), 0, [], (time.perf_counter() - started) * 1000, False, None, True)
    except Exception:
        return {}, m._failed_coverage("entity_registry", "entity_registry_read", True, started)


async def base_automation_configs(self, automation_ids):
    """``EngineeringHandoffProvider._automation_configs`` at 32d1ad43."""

    m = handoff_module
    semaphore = asyncio.Semaphore(m.MAX_CONCURRENT_HA_REQUESTS)
    async def one(automation_id):
        try:
            async with semaphore:
                value = await self.rest_client.request(
                    "GET", m.rest_path("/config/automation/config/{}", automation_id)
                )
            safe = sanitize_untrusted_data(value, known_secrets=(self.secret, self.ha_token), max_string=500)
            if safe.failed_closed or not isinstance(safe.value, dict):
                raise TypeError("invalid automation response")
            return automation_id, safe.value, False
        except Exception:
            return automation_id, None, True
    values = await asyncio.gather(*(one(automation_id) for automation_id in automation_ids))
    configs = {key: dict(value) for key, value, failed in values if not failed and value is not None}
    failures = sum(failed for _, _, failed in values)

    state_inventory_failed = False
    state_by_internal_id = {}
    try:
        raw_states = await self.rest_client.request("GET", m.rest_path("/states"))
        if not isinstance(raw_states, list):
            raise TypeError("invalid state inventory response")
        safe_states = sanitize_untrusted_data(
            raw_states, known_secrets=(self.secret, self.ha_token), max_string=500
        )
        if safe_states.failed_closed or not isinstance(safe_states.value, list):
            raise TypeError("invalid sanitized state inventory")
        for state in safe_states.value:
            if not isinstance(state, dict):
                continue
            entity_id = str(state.get("entity_id") or "")
            attributes = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
            internal_id = str(attributes.get("id") or "")
            if internal_id and m.valid_entity_id(entity_id) and entity_id.startswith("automation."):
                state_by_internal_id.setdefault(internal_id, entity_id)
    except Exception:
        state_inventory_failed = True

    unresolved = []
    for automation_id, config in configs.items():
        entity_id = str(config.get("entity_id") or state_by_internal_id.get(automation_id) or "")
        if m.valid_entity_id(entity_id) and entity_id.startswith("automation."):
            config["entity_id"] = entity_id
        else:
            config.pop("entity_id", None)
            unresolved.append(automation_id)

    actual_failures = failures + int(state_inventory_failed)
    completeness = "failed" if not configs and failures else "partial" if actual_failures or unresolved else "complete"
    warnings = []
    limitations = []
    if failures:
        warnings.append(f"{failures} bounded automation configuration read(s) failed.")
    if state_inventory_failed:
        warnings.append("Automation entity-ID resolution could not read the bounded state inventory.")
    elif unresolved:
        warnings.append(f"{len(unresolved)} automation entity ID(s) could not be resolved from current state evidence.")
        limitations.append("automation_entity_resolution_incomplete")
    failure_category = (
        "provider_upstream_error" if not configs and failures
        else "item_read_failure" if actual_failures
        else None
    )
    return configs, m.IncidentSourceCoverage(
        "automation_config", "direct_ha_api", "automation_config", completeness,
        True, True, len(configs), actual_failures, warnings, 0.0, False,
        failure_category, True, limitations,
    )


def project(row, keys):
    return {key: row[key] for key in keys if key in row}


def coverage_bytes(coverage):
    value = asdict(coverage)
    for key in list(value):
        if "duration" in key or key.endswith("_ms"):
            value[key] = 0.0
    return value


def sanitized(value):
    from ha_mcp_engineering.sanitization import sanitize_untrusted_data

    safe = sanitize_untrusted_data(value, known_secrets=(SECRET, TOKEN), max_string=500)
    assert not safe.failed_closed
    return safe.value


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=repr)


# ---------------------------------------------------------------- fixtures


def _attributes(i):
    return {
        "friendly_name": f"Synthetic sensor {i}",
        "password": f"synthetic-password-{i}",
        "api_key": f"synthetic-api-key-{i}",
        "access_token": TOKEN if i % 7 == 0 else f"synthetic-access-{i}",
        "note": f"see {SECRET} for row {i}" if i % 5 == 0 else "plain",
        "unread": f"{UNREAD_MARKER} {i}",
        "nested": {"token": f"synthetic-nested-{i}", "items": [{"k": k} for k in range(3)]},
        "marker_like": "[REDACTED:synthetic]" if i % 11 == 0 else "ok",
        "long": "y" * 900,
    }


def state_rows(count):
    """/states rows crossing slice boundaries, with a hazard near each one.

    No hazard here makes the base read fail or withhold a row, so the base and
    projected reads must agree on every value that is read."""

    rows = []
    for i in range(count):
        entity_id = f"sensor.synthetic_{i:05d}"
        state = "21.5"
        last_changed = "2026-12-20T12:00:00+00:00"
        last_updated = "2026-12-20T12:00:01+00:00"
        hazard = i % 50
        if hazard == 1:
            state = f"value {SECRET}"
        elif hazard == 2:
            state = "z" * 700
        elif hazard == 3:
            state = "[REDACTED:sanitization_failure]"
        elif hazard == 4:
            state = None
        elif hazard == 5:
            state = 7
        elif hazard == 6:
            last_changed = TOKEN
        elif hazard == 7:
            entity_id = f"sensor.{SECRET}"
        elif hazard == 8:
            entity_id = f"Sensor.Synthetic_Upper_{i:05d}"
        elif hazard == 9:
            entity_id = "not an entity id"
        elif hazard == 10:
            entity_id = f"sensor.synthetic_{i - 1:05d}"
        elif hazard == 11:
            last_changed = None
        elif hazard == 12:
            state = {"nested": SECRET, "password": "synthetic"}
        elif hazard == 13:
            last_updated = "u" * 600
        row = {
            "entity_id": entity_id,
            "state": state,
            "last_changed": last_changed,
            "last_updated": last_updated,
            "attributes": _attributes(i),
            "context": {"id": f"01SYNTHETIC{i:014d}", "parent_id": None, "user_id": None},
        }
        if hazard == 14:
            del row["last_updated"]
        if hazard == 15:
            del row["state"]
        rows.append(row)
    if count > 2 * SLICE_ROWS:
        rows[SLICE_ROWS - 1]["state"] = f"edge {SECRET}"
        rows[SLICE_ROWS]["state"] = f"edge {TOKEN}"
        rows.insert(SLICE_ROWS + 1, None)
        rows.insert(2 * SLICE_ROWS, "not a row")
    rows.insert(min(3, len(rows)), {"state": "no entity id"})
    rows.insert(min(4, len(rows)), 12)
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
        elif hazard == 7:
            disabled_by = TOKEN
        elif hazard == 8:
            entity_id = f"LIGHT.Synthetic_Upper_{i:05d}"
        rows.append({
            "entity_id": entity_id, "platform": platform, "disabled_by": disabled_by,
            "unique_id": f"unique_{i}", "device_id": f"synthetic_device_{i % 30:03d}",
            "original_name": f"Synthetic {SECRET}" if i % 9 == 0 else f"Synthetic {UNREAD_MARKER} {i}",
            "options": {"conversation": {"should_expose": False}, "password": "synthetic"},
            "config_entry_id": f"synthetic_entry_{i % 4}", "labels": [], "categories": {},
        })
    if count > SLICE_ROWS:
        rows.insert(SLICE_ROWS, 12)
        rows.insert(SLICE_ROWS + 2, None)
    rows.insert(min(2, len(rows)), {"platform": "no entity id"})
    return rows


def automation_state_rows(count):
    """/states rows for the handoff: automation rows carry ``attributes.id``."""

    rows = []
    for i in range(count):
        hazard = i % 30
        entity_id = f"automation.synthetic_{i:05d}"
        attributes = {
            "id": f"synthetic_auto_{i:05d}",
            "friendly_name": f"Synthetic automation {i}",
            "last_triggered": None,
            "unread": f"{UNREAD_MARKER} {i}",
            "password": "synthetic",
            "note": f"see {SECRET}" if i % 4 == 0 else "plain",
            "long": "q" * 900,
        }
        if hazard == 1:
            entity_id = f"sensor.synthetic_{i:05d}"          # not an automation
        elif hazard == 2:
            attributes = f"not a mapping {UNREAD_MARKER}"
        elif hazard == 3:
            attributes = None
        elif hazard == 4:
            del attributes["id"]
        elif hazard == 5:
            attributes["id"] = i                             # numeric id
        elif hazard == 6:
            attributes["id"] = f"synthetic_auto_{i - 1:05d}"  # duplicate: the first row wins
        elif hazard == 7:
            attributes["id"] = SECRET                        # id redacted
        elif hazard == 8:
            entity_id = f"automation.{TOKEN}"
        elif hazard == 9:
            entity_id = f"Automation.Synthetic_Upper_{i:05d}"
        elif hazard == 10:
            attributes["id"] = "i" * 700
        elif hazard == 11:
            attributes["id"] = ""
        elif hazard == 12:
            attributes = [("id", "synthetic_list"), ("unread", UNREAD_MARKER)]
        rows.append({
            "entity_id": entity_id, "state": "on", "attributes": attributes,
            "last_changed": "2026-12-20T12:00:00+00:00",
            "context": {"id": f"01SYNTHETIC{i:014d}"},
        })
    if count > SLICE_ROWS:
        rows.insert(SLICE_ROWS, None)
        rows.insert(SLICE_ROWS + 3, "not a row")
    rows.insert(min(1, len(rows)), {"attributes": {"id": "synthetic_auto_00000"}})
    return rows


def automation_ids(count):
    ids = [f"synthetic_auto_{i:05d}" for i in range(count)]
    return ids[:40] + ["synthetic_auto_00010", "synthetic_auto_00500", "synthetic_missing", str(5), "i" * 700]


class Rest:
    def __init__(self, states=(), configs=None):
        self.states = states
        self.configs = configs or {}

    async def request(self, method, path, *args, **kwargs):
        text = str(path)
        if text == "/states":
            return deepcopy(self.states)
        prefix = "/config/automation/config/"
        if text.startswith(prefix):
            automation_id = text[len(prefix):]
            if automation_id in self.configs:
                return deepcopy(self.configs[automation_id])
            raise HomeAssistantApiError(details={"status": 404})
        raise AssertionError(f"unexpected route {text}")


class WebSocket:
    def __init__(self, rows):
        self.rows = rows

    async def command(self, payload):
        return deepcopy(self.rows)


MISSING = object()


def incident(states=MISSING, registry=MISSING):
    return DirectHaIncidentProvider(
        None, Rest([] if states is MISSING else states), WebSocket([] if registry is MISSING else registry), None,
        secret=SECRET, ha_token=TOKEN,
    )


def handoff(states=MISSING, configs=None):
    return EngineeringHandoffProvider(
        governance=SimpleNamespace(), incident=None, dependency_index=None,
        rest_client=Rest([] if states is MISSING else states, configs), health=SimpleNamespace(),
        secret=SECRET, ha_token=TOKEN,
    )


def configs_for(ids):
    configs = {}
    for index, automation_id in enumerate(ids):
        config = {"id": automation_id, "alias": f"Synthetic {index}", "triggers": [], "actions": []}
        if automation_id.endswith("4"):
            config["entity_id"] = f"automation.explicit_{automation_id[-5:]}"
        configs[automation_id] = config
    return configs


async def read_states(rows, base=False):
    provider = incident(states=rows)
    if base:
        return await base_states(provider)
    return await provider._states()


async def read_registry(rows, base=False):
    provider = incident(registry=rows)
    if base:
        return await base_registry(provider)
    return await provider._registry()


async def read_configs(rows, ids, base=False):
    provider = handoff(states=rows, configs=configs_for(ids))
    if base:
        return await base_automation_configs(provider, ids)
    return await provider._automation_configs(ids)


class HopCounter:
    def __init__(self):
        self.count = 0

    async def __call__(self):
        self.count += 1
        await asyncio.sleep(0)


# ---------------------------------------------------------------- helper


class HelperTests(unittest.IsolatedAsyncioTestCase):
    """818-1 A: one leaf helper, unit-tested on its own."""

    async def test_slices_project_sanitize_and_hop(self):
        module = slices_module()
        self.assertEqual(module.INVENTORY_SLICE_ROWS, SLICE_ROWS)
        sizes, keys = [], set()
        real = module.sanitize_untrusted_data

        def spy(value, **kwargs):
            sizes.append(len(value))
            for item in value:
                if isinstance(item, dict):
                    keys.update(item)
            self.assertEqual(kwargs, {"known_secrets": (SECRET, TOKEN), "max_string": 500})
            return real(value, **kwargs)

        for count in (0, 1, SLICE_ROWS - 1, SLICE_ROWS, SLICE_ROWS + 1, 2 * SLICE_ROWS + 1):
            with self.subTest(count=count):
                sizes.clear()
                keys.clear()
                rows = [{"a": f"{SECRET} {i}", "b": RaisingRepr()} for i in range(count)]
                if count:
                    rows[-1] = "not a row"
                hops = HopCounter()
                with patch.object(module, "sanitize_untrusted_data", spy), \
                        patch.object(module, "yield_to_due_work", hops):
                    output = await module.sanitized_slices(
                        rows, lambda row: {"a": row["a"]},
                        known_secrets=(SECRET, TOKEN), max_string=500, label="synthetic",
                    )
                self.assertEqual(len(output), count)
                self.assertEqual(sizes, [min(SLICE_ROWS, count - start) for start in range(0, count, SLICE_ROWS)])
                self.assertEqual(hops.count, max(0, math.ceil(count / SLICE_ROWS) - 1))
                self.assertLessEqual(keys, {"a"})
                if count:
                    self.assertEqual(output[-1], "not a row")
                    self.assertNotIn(SECRET, dumps(output))
                if count > 1:
                    self.assertEqual(output[0]["a"].endswith(" 0"), True)

    async def test_a_read_only_mapping_row_is_projected(self):
        # PR789-R1-02: any Mapping row is projected, not only a dict.
        module = slices_module()
        rows = [ReadOnlyRow({"a": "kept", "b": UNREAD_MARKER}), {"a": "kept", "b": UNREAD_MARKER}]
        seen = []
        real = module.sanitize_untrusted_data

        def spy(value, **kwargs):
            seen.append(dumps(value))
            return real(value, **kwargs)

        with patch.object(module, "sanitize_untrusted_data", spy):
            output = await module.sanitized_slices(
                rows, module.keep_keys(("a",)), known_secrets=(SECRET,), max_string=500, label="synthetic",
            )
        self.assertEqual(output, [{"a": "kept"}, {"a": "kept"}])
        self.assertNotIn(UNREAD_MARKER, "".join(seen))

    async def test_a_fail_closed_slice_raises_with_the_label(self):
        module = slices_module()
        for position in (0, SLICE_ROWS - 1, SLICE_ROWS, 2 * SLICE_ROWS + 5):
            with self.subTest(position=position):
                rows = [{"a": "x"} for _ in range(2 * SLICE_ROWS + 10)]
                rows[position] = {"a": RaisingRepr()}
                with self.assertRaisesRegex(TypeError, "^synthetic inventory sanitation failed$"):
                    await module.sanitized_slices(
                        rows, lambda row: dict(row), known_secrets=(SECRET,), max_string=500, label="synthetic",
                    )
        # A non-mapping row that fails closed still fails: it is not projected away.
        with self.assertRaises(TypeError):
            await module.sanitized_slices(
                [{"a": "x"}, RaisingRepr()], lambda row: dict(row), known_secrets=(), max_string=500, label="synthetic",
            )

    async def test_a_slice_that_is_not_a_list_raises_with_the_label(self):
        # A sanitizer result that is not a list fails the read even when it did
        # not report failing closed, in the first slice or a later one.
        module = slices_module()
        real = module.sanitize_untrusted_data
        for bad_call in (1, 2):
            with self.subTest(bad_call=bad_call):
                calls = []

                def odd(value, **kwargs):
                    calls.append(len(value))
                    result = real(value, **kwargs)
                    if len(calls) == bad_call:
                        return SimpleNamespace(value=tuple(result.value), failed_closed=False,
                                               redaction_applied=False)
                    return result

                rows = [{"a": "x"} for _ in range(SLICE_ROWS + 1)]
                with patch.object(module, "sanitize_untrusted_data", odd), \
                        self.assertRaisesRegex(TypeError, "^synthetic inventory sanitation failed$"):
                    await module.sanitized_slices(
                        rows, lambda row: dict(row), known_secrets=(SECRET,), max_string=500, label="synthetic",
                    )
                self.assertEqual(len(calls), bad_call)


# ---------------------------------------------------------------- differentials


class IncidentDifferentialTests(unittest.IsolatedAsyncioTestCase):
    """Every value read afterwards equals the base read's value.

    Mutants: a projection that drops ``last_updated``, ``state``, ``platform``
    or ``disabled_by``; ``known_secrets`` dropped or narrowed; ``max_string``
    removed; each changes a map value and fails here."""

    async def check(self, reader, rows, keys):
        base_map, base_coverage = await reader(deepcopy(rows), base=True)
        new_map, new_coverage = await reader(rows)
        self.assertEqual(base_coverage.completeness, "complete")
        self.assertEqual(dumps({key: project(value, keys) for key, value in base_map.items()}), dumps(new_map))
        self.assertEqual(list(base_map), list(new_map))
        self.assertEqual(coverage_bytes(base_coverage), coverage_bytes(new_coverage))
        for value in new_map.values():
            self.assertLessEqual(set(value), set(keys))
        return new_map

    async def test_states_are_identical_across_slices(self):
        output = await self.check(read_states, state_rows(1201), STATE_KEYS)
        dumped = dumps(output)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn(TOKEN, dumped)
        self.assertNotIn(UNREAD_MARKER, dumped)
        self.assertIn("sensor.synthetic_upper_00008", output)
        # The fixture exercises the keys: a row with only last_updated, a
        # truncated last_updated, and a row without state.
        self.assertIsNone(output["sensor.synthetic_00011"]["last_changed"])
        self.assertLess(len(output["sensor.synthetic_00013"]["last_updated"]), 600)
        self.assertNotIn("state", output["sensor.synthetic_00015"])
        self.assertNotIn("last_updated", output["sensor.synthetic_00014"])

    async def test_registry_is_identical_across_slices(self):
        output = await self.check(read_registry, registry_rows(1001), REGISTRY_KEYS)
        dumped = dumps(output)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn(TOKEN, dumped)
        self.assertNotIn(UNREAD_MARKER, dumped)
        self.assertEqual(output["light.synthetic_00002"]["disabled_by"], "user")
        self.assertIn("light.synthetic_upper_00008", output)

    async def test_small_and_exact_slice_sizes_are_identical(self):
        for count in (0, 1, SLICE_ROWS - 1, SLICE_ROWS, SLICE_ROWS + 1, 2 * SLICE_ROWS + 1):
            with self.subTest(count=count):
                await self.check(read_states, state_rows(count), STATE_KEYS)
                await self.check(read_registry, registry_rows(count), REGISTRY_KEYS)

    async def test_an_invalid_response_still_fails_as_before(self):
        for value in ({"not": "a list"}, None, "x"):
            with self.subTest(value=value):
                for reader in (read_states, read_registry):
                    base_map, base_coverage = await reader(value, base=True)
                    new_map, new_coverage = await reader(value)
                    self.assertEqual((base_map, new_map), ({}, {}))
                    self.assertEqual(new_coverage.completeness, "failed")
                    self.assertEqual(coverage_bytes(base_coverage), coverage_bytes(new_coverage))


class HandoffDifferentialTests(unittest.IsolatedAsyncioTestCase):
    """The handoff's configs and coverage equal the base read.

    Mutants: a projection that drops ``attributes.id`` or ``entity_id``
    fails here. One that keeps a non-mapping ``attributes`` value does not
    change these outputs (they carry only matched ids); it fails SliceTests,
    UnreadSecretTests and FailClosedTests instead (PR789-R1-01)."""

    async def check(self, rows, ids):
        base = await read_configs(deepcopy(rows), ids, base=True)
        new = await read_configs(rows, ids)
        self.assertEqual(dumps(base[0]), dumps(new[0]))
        self.assertEqual(asdict(base[1]), asdict(new[1]))
        return new

    async def test_configs_and_coverage_are_identical_across_slices(self):
        rows = automation_state_rows(1201)
        configs, coverage = await self.check(rows, automation_ids(1201))
        # The fixture resolves ids from the state inventory and leaves some unresolved.
        self.assertEqual(configs["synthetic_auto_00000"]["entity_id"], "automation.synthetic_00000")
        self.assertEqual(configs["synthetic_auto_00500"]["entity_id"], "automation.synthetic_00500")
        self.assertEqual(configs["synthetic_auto_00004"]["entity_id"], "automation.explicit_00004")
        self.assertNotIn("entity_id", configs["synthetic_auto_00009"])  # uppercase entity id
        self.assertNotIn("entity_id", configs["synthetic_auto_00007"])  # id redacted
        self.assertEqual(configs["5"]["entity_id"], "automation.synthetic_00005")
        self.assertNotIn("entity_id", configs["synthetic_auto_00001"])  # not an automation
        self.assertNotIn("entity_id", configs["synthetic_auto_00002"])  # attributes not a mapping
        self.assertEqual(coverage.completeness, "partial")
        self.assertIn("automation_entity_resolution_incomplete", coverage.coverage_limitations)
        dumped = dumps(configs)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn(TOKEN, dumped)

    async def test_small_and_exact_slice_sizes_are_identical(self):
        for count in (0, 1, SLICE_ROWS - 1, SLICE_ROWS, SLICE_ROWS + 1, 2 * SLICE_ROWS + 1):
            with self.subTest(count=count):
                await self.check(automation_state_rows(count), automation_ids(count))

    async def test_a_read_only_mapping_row_resolves_as_before(self):
        # PR789-R1-02: the sanitizer accepts any Mapping, so the base resolved
        # a read-only mapping row (and attributes); the projection must too,
        # and must strip its unread keys like a dict's.
        module = slices_module()
        ids = automation_ids(SLICE_ROWS + 10)
        clean = automation_state_rows(SLICE_ROWS + 10)

        def make(label):
            rows = deepcopy(clean)
            position = next(i for i, row in enumerate(rows)
                            if isinstance(row, dict) and isinstance(row.get("attributes"), dict)
                            and row["attributes"].get("id") == ids[13])
            row = rows[position]
            if label in ("attributes", "both"):
                row["attributes"] = ReadOnlyRow(row["attributes"])
            if label in ("row", "both"):
                rows[position] = ReadOnlyRow(row)
            return rows

        for label in ("row", "attributes", "both"):
            with self.subTest(read_only=label):
                seen = []
                real = module.sanitize_untrusted_data

                def spy(value, **kwargs):
                    seen.append(dumps(value))
                    return real(value, **kwargs)

                base = await read_configs(make(label), ids, base=True)
                with patch.object(module, "sanitize_untrusted_data", spy):
                    new = await read_configs(make(label), ids)
                self.assertEqual(dumps(base[0]), dumps(new[0]))
                self.assertEqual(asdict(base[1]), asdict(new[1]))
                self.assertEqual(new[0][ids[13]]["entity_id"], "automation.synthetic_00013")
                self.assertTrue(seen)
                for text in seen:
                    self.assertNotIn(UNREAD_MARKER, text)

    async def test_an_invalid_state_inventory_still_marks_the_read_partial(self):
        ids = automation_ids(10)
        for value in ({"not": "a list"}, None):
            with self.subTest(value=value):
                configs, coverage = await self.check(value, ids)
                self.assertIn("Automation entity-ID resolution could not read the bounded state inventory.",
                              coverage.warnings)


# ---------------------------------------------------------------- fail-closed (disclosed change a)


class FailClosedTests(unittest.IsolatedAsyncioTestCase):
    """A fail-closed READ value still fails the inventory, in any slice; one in
    an UNREAD key no longer does (disclosed change (a), pinned old vs new).

    Mutants: the ``failed_closed`` check skipped in a slice (read cases
    fail); the whole row passed through unprojected (unread cases fail)."""

    async def test_a_fail_closed_read_value_still_fails_the_incident_inventory(self):
        cases = [(read_states, state_rows, key) for key in STATE_KEYS] + [
            (read_registry, registry_rows, key) for key in REGISTRY_KEYS
        ]
        for reader, rows_for, key in cases:
            for position in (0, SLICE_ROWS + 5, 2 * SLICE_ROWS + 100):
                with self.subTest(reader=reader.__name__, key=key, position=position):
                    rows = [row for row in rows_for(3 * SLICE_ROWS) if isinstance(row, dict) and "entity_id" in row]
                    rows[position][key] = RaisingRepr()
                    base_map, base_coverage = await reader(rows, base=True)
                    new_map, new_coverage = await reader(rows)
                    self.assertEqual((base_map, new_map), ({}, {}))
                    self.assertEqual(new_coverage.completeness, "failed")
                    self.assertEqual(coverage_bytes(base_coverage), coverage_bytes(new_coverage))

    async def test_a_fail_closed_non_mapping_row_still_fails(self):
        for reader, rows_for in ((read_states, state_rows), (read_registry, registry_rows)):
            with self.subTest(reader=reader.__name__):
                rows = rows_for(SLICE_ROWS + 10)
                rows.insert(SLICE_ROWS + 2, RaisingRepr())
                new_map, new_coverage = await reader(rows)
                self.assertEqual(new_map, {})
                self.assertEqual(new_coverage.completeness, "failed")
        rows = automation_state_rows(SLICE_ROWS + 10)
        rows.insert(SLICE_ROWS + 2, RaisingRepr())
        _, coverage = await read_configs(rows, automation_ids(20))
        self.assertIn("Automation entity-ID resolution could not read the bounded state inventory.", coverage.warnings)

    async def test_a_fail_closed_read_value_still_fails_the_handoff_inventory(self):
        ids = automation_ids(3 * SLICE_ROWS)
        for mutate in ("entity_id", "attributes.id"):
            for position in (0, SLICE_ROWS + 5, 2 * SLICE_ROWS + 100):
                with self.subTest(key=mutate, position=position):
                    rows = automation_state_rows(3 * SLICE_ROWS)
                    rows = [row for row in rows if isinstance(row, dict) and isinstance(row.get("attributes"), dict)]
                    if mutate == "entity_id":
                        rows[position]["entity_id"] = RaisingRepr()
                    else:
                        rows[position]["attributes"]["id"] = RaisingRepr()
                    base = await read_configs(rows, ids, base=True)
                    new = await read_configs(rows, ids)
                    self.assertEqual(asdict(base[1]), asdict(new[1]))
                    self.assertEqual(dumps(base[0]), dumps(new[0]))
                    self.assertIn("Automation entity-ID resolution could not read the bounded state inventory.",
                                  new[1].warnings)

    async def test_a_fail_closed_unread_value_no_longer_fails_incident(self):
        hazards = {
            "attribute value": lambda row: row["attributes"].__setitem__("bad", RaisingRepr()),
            "attribute key": lambda row: row["attributes"].__setitem__(RaisingKey(), "x"),
            "top-level value": lambda row: row.__setitem__("context", RaisingRepr()),
            "top-level key": lambda row: row.__setitem__(RaisingKey(), "x"),
        }
        for label, plant in hazards.items():
            for position in (0, SLICE_ROWS + 5):
                with self.subTest(hazard=label, position=position):
                    clean = [row for row in state_rows(2 * SLICE_ROWS) if isinstance(row, dict) and "entity_id" in row]
                    rows = deepcopy(clean)
                    plant(rows[position])
                    base_map, base_coverage = await read_states(rows, base=True)
                    self.assertEqual((base_map, base_coverage.completeness), ({}, "failed"))   # old
                    new_map, new_coverage = await read_states(rows)
                    expected_map, expected_coverage = await read_states(clean)
                    self.assertEqual(dumps(new_map), dumps(expected_map))                  # new
                    self.assertEqual(new_coverage.completeness, "complete")
                    self.assertGreater(len(new_map), SLICE_ROWS)
        for label in ("value", "key"):
            with self.subTest(registry=label):
                clean = [row for row in registry_rows(SLICE_ROWS + 10) if isinstance(row, dict) and "entity_id" in row]
                rows = deepcopy(clean)
                if label == "value":
                    rows[SLICE_ROWS + 1]["options"] = RaisingRepr()
                else:
                    rows[SLICE_ROWS + 1][RaisingKey()] = "x"
                base_map, base_coverage = await read_registry(rows, base=True)
                self.assertEqual(base_coverage.completeness, "failed")
                new_map, new_coverage = await read_registry(rows)
                self.assertEqual(dumps(new_map), dumps((await read_registry(clean))[0]))
                self.assertEqual(new_coverage.completeness, "complete")

    async def test_a_fail_closed_unread_value_no_longer_fails_handoff(self):
        ids = automation_ids(SLICE_ROWS + 10)
        clean = automation_state_rows(SLICE_ROWS + 10)
        for label in ("attribute value", "attribute key", "top-level value", "non-mapping attributes"):
            with self.subTest(hazard=label):
                rows = deepcopy(clean)
                row = rows[SLICE_ROWS + 6]
                self.assertIsInstance(row["attributes"], dict)
                if label == "non-mapping attributes":
                    # PR789-R1-01: no attributes.id to read, so nothing is kept.
                    self.assertNotIn(row["attributes"]["id"], ids)
                if label == "attribute value":
                    row["attributes"]["bad"] = RaisingRepr()
                elif label == "attribute key":
                    row["attributes"][RaisingKey()] = "x"
                elif label == "top-level value":
                    row["context"] = RaisingRepr()
                else:
                    row["attributes"] = RaisingRepr()
                base_configs, base_coverage = await read_configs(rows, ids, base=True)
                self.assertIn("Automation entity-ID resolution could not read the bounded state inventory.",
                              base_coverage.warnings)                                  # old
                new = await read_configs(rows, ids)
                expected = await read_configs(clean, ids)
                self.assertEqual(dumps(new[0]), dumps(expected[0]))                    # new
                self.assertEqual(asdict(new[1]), asdict(expected[1]))
                self.assertNotIn("Automation entity-ID resolution could not read the bounded state inventory.",
                                 new[1].warnings)


# ---------------------------------------------------------------- collisions (disclosed change b)


class CollisionTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-790: keys that redact to the same text withhold their mapping.

    Among UNREAD keys that no longer withholds the row (disclosed change (b),
    pinned old vs new); in a READ value it is withheld exactly as before; and
    the colliding secret appears in no output either way."""

    UNREAD_COLLISIONS = {
        "secret keys": {SECRET: 1, TOKEN: 2},
        "secret-bearing keys": {f"k {SECRET}": 1, f"k {TOKEN}": 2},
        "marker keys": {"[REDACTED:token]": 1, "[REDACTED:password]": 2},
    }

    async def test_an_unread_key_collision_no_longer_withholds_the_incident_row(self):
        for label, keys in self.UNREAD_COLLISIONS.items():
            for where in ("top level", "attributes"):
                with self.subTest(collision=label, where=where):
                    rows = [row for row in state_rows(SLICE_ROWS + 10) if isinstance(row, dict) and "entity_id" in row]
                    target = rows[SLICE_ROWS + 1]
                    (target if where == "top level" else target["attributes"]).update(deepcopy(keys))
                    entity_id = target["entity_id"]
                    base_map, _ = await read_states(rows, base=True)
                    new_map, coverage = await read_states(rows)
                    if where == "top level":
                        self.assertNotIn(entity_id, base_map)                         # old: withheld
                    else:
                        self.assertIn(entity_id, base_map)                            # attributes collapse only
                    self.assertEqual(new_map[entity_id], sanitized(project(target, STATE_KEYS)))  # new: kept
                    self.assertEqual(coverage.completeness, "complete")
                    self.assertNotIn(SECRET, dumps(new_map))
                    self.assertNotIn(TOKEN, dumps(new_map))
        for label, keys in self.UNREAD_COLLISIONS.items():
            with self.subTest(registry=label):
                rows = [row for row in registry_rows(20) if isinstance(row, dict) and "entity_id" in row]
                rows[10].update(deepcopy(keys))
                base_map, _ = await read_registry(rows, base=True)
                new_map, _ = await read_registry(rows)
                self.assertNotIn(rows[10]["entity_id"], base_map)
                self.assertEqual(new_map[rows[10]["entity_id"]], sanitized(project(rows[10], REGISTRY_KEYS)))

    async def test_an_unread_key_collision_no_longer_hides_the_automation_id(self):
        ids = ["synthetic_auto_00020"]
        for label, keys in self.UNREAD_COLLISIONS.items():
            for where in ("top level", "attributes"):
                with self.subTest(collision=label, where=where):
                    rows = automation_state_rows(30)
                    target = next(row for row in rows if isinstance(row, dict)
                                  and row.get("entity_id") == "automation.synthetic_00020")
                    (target if where == "top level" else target["attributes"]).update(deepcopy(keys))
                    base_configs, base_coverage = await read_configs(rows, ids, base=True)
                    self.assertNotIn("entity_id", base_configs["synthetic_auto_00020"])   # old: unresolved
                    self.assertEqual(base_coverage.completeness, "partial")
                    configs, coverage = await read_configs(rows, ids)
                    self.assertEqual(configs["synthetic_auto_00020"]["entity_id"], "automation.synthetic_00020")
                    self.assertEqual(coverage.completeness, "complete")                  # new: resolved

    async def test_the_integrity_inventory_collisions_are_as_its_docstring_says(self):
        # HAMCP-850.
        from ha_mcp_engineering.integrity.provider import DirectHaIntegrityProvider

        provider = DirectHaIntegrityProvider(None, None, None, secret=SECRET, ha_token=TOKEN)

        async def inventory(rows):
            return await provider._sanitized_inventory(rows, ("name",), "synthetic")

        row = {"entity_id": "automation.synthetic_850", "name": "Synthetic"}
        for label, keys in self.UNREAD_COLLISIONS.items():
            with self.subTest(label):
                self.assertEqual(
                    await inventory([{**row, **deepcopy(keys)}]), ([row], 0, 0))
                output, _, _ = await inventory(
                    [{**row, "name": {"value": 0, **deepcopy(keys)}}])
                self.assertIsInstance(output[0]["name"], str)
                self.assertNotIn(SECRET, dumps(output))
                self.assertNotIn(TOKEN, dumps(output))

    async def test_a_collision_in_a_read_value_is_withheld_exactly_as_before(self):
        read_collisions = [{"value": 0, **deepcopy(keys)} for keys in self.UNREAD_COLLISIONS.values()]
        for index, collision in enumerate(read_collisions):
            for key in ("state", "last_changed", "last_updated"):
                with self.subTest(case=index, key=key):
                    rows = [row for row in state_rows(SLICE_ROWS + 10) if isinstance(row, dict) and "entity_id" in row]
                    rows[SLICE_ROWS + 1][key] = deepcopy(collision)
                    base_map, _ = await read_states(rows, base=True)
                    new_map, _ = await read_states(rows)
                    entity_id = rows[SLICE_ROWS + 1]["entity_id"]
                    self.assertEqual(new_map[entity_id][key], base_map[entity_id][key])
                    self.assertIsInstance(new_map[entity_id][key], str)                 # the mapping is withheld
                    self.assertNotIn(SECRET, dumps(new_map))
            for key in ("platform", "disabled_by"):
                with self.subTest(case=index, key=key):
                    rows = [row for row in registry_rows(20) if isinstance(row, dict) and "entity_id" in row]
                    rows[10][key] = deepcopy(collision)
                    base_map, _ = await read_registry(rows, base=True)
                    new_map, _ = await read_registry(rows)
                    entity_id = rows[10]["entity_id"]
                    self.assertEqual(new_map[entity_id][key], base_map[entity_id][key])
                    self.assertIsInstance(new_map[entity_id][key], str)
            with self.subTest(case=index, key="attributes.id"):
                rows = automation_state_rows(30)
                target = next(row for row in rows if isinstance(row, dict)
                              and row.get("entity_id") == "automation.synthetic_00020")
                target["attributes"]["id"] = deepcopy(collision)
                ids = ["synthetic_auto_00020"]
                base = await read_configs(rows, ids, base=True)
                new = await read_configs(rows, ids)
                self.assertEqual(dumps(base[0]), dumps(new[0]))
                self.assertEqual(asdict(base[1]), asdict(new[1]))
                self.assertNotIn("entity_id", new[0]["synthetic_auto_00020"])


# ---------------------------------------------------------------- unread secret (architect's added test)


class UnreadSecretTests(unittest.IsolatedAsyncioTestCase):
    """A secret in a key that is never read appears in no output.

    The marker is not a known secret, so only the projection keeps it out:
    the base incident map carried the whole sanitized row, marker included."""

    async def test_an_unread_marker_reaches_no_incident_map(self):
        rows = state_rows(SLICE_ROWS + 20)
        registry = registry_rows(SLICE_ROWS + 20)
        base_states_map, _ = await read_states(rows, base=True)
        base_registry_map, _ = await read_registry(registry, base=True)
        self.assertIn(UNREAD_MARKER, dumps(base_states_map))     # old: carried
        self.assertIn(UNREAD_MARKER, dumps(base_registry_map))
        new_states_map, _ = await read_states(rows)
        new_registry_map, _ = await read_registry(registry)
        self.assertNotIn(UNREAD_MARKER, dumps(new_states_map))   # new: not carried
        self.assertNotIn(UNREAD_MARKER, dumps(new_registry_map))

    async def test_an_unread_marker_reaches_no_sanitizer_input(self):
        module = slices_module()
        seen = []
        real = module.sanitize_untrusted_data

        def spy(value, **kwargs):
            seen.append(dumps(value))
            return real(value, **kwargs)

        with patch.object(module, "sanitize_untrusted_data", spy):
            await read_states(state_rows(SLICE_ROWS + 20))
            await read_registry(registry_rows(SLICE_ROWS + 20))
            await read_configs(automation_state_rows(SLICE_ROWS + 20), automation_ids(20))
        self.assertEqual(len(seen), 6)
        for text in seen:
            self.assertNotIn(UNREAD_MARKER, text)
            # Unread attribute and top-level keys; a READ value may itself
            # hold a "password" key (the state-dict hazard), so match values.
            self.assertNotIn("synthetic-password-", text)
            self.assertNotIn("synthetic-api-key-", text)
            self.assertNotIn('"context"', text)

    async def test_every_site_screens_both_secrets_at_the_500_bound(self):
        # The handoff output carries only matched automation ids, so a dropped
        # secret or bound there is invisible in it; pin each call's arguments.
        module = slices_module()
        calls = []
        real = module.sanitize_untrusted_data

        def spy(value, **kwargs):
            calls.append(kwargs)
            return real(value, **kwargs)

        sites = (
            ("states", lambda: read_states(state_rows(SLICE_ROWS + 20))),
            ("registry", lambda: read_registry(registry_rows(SLICE_ROWS + 20))),
            ("handoff", lambda: read_configs(automation_state_rows(SLICE_ROWS + 20), automation_ids(20))),
        )
        for name, read in sites:
            with self.subTest(site=name):
                calls.clear()
                with patch.object(module, "sanitize_untrusted_data", spy):
                    await read()
                self.assertEqual(len(calls), 2)
                for kwargs in calls:
                    self.assertEqual(kwargs, {"known_secrets": (SECRET, TOKEN), "max_string": 500})


# ---------------------------------------------------------------- slicing


class SliceTests(unittest.IsolatedAsyncioTestCase):
    """Each inventory is sanitized in slices of at most 250 projected rows,
    with one cooperative hop between slices.

    Mutants: the hop dropped (counts fail); an off-by-one slice (sizes fail);
    projection skipped, or a non-mapping ``attributes`` kept (key sets fail)."""

    async def run_site(self, site, count):
        module = slices_module()
        sizes, keys = [], []
        real = module.sanitize_untrusted_data

        def spy(value, **kwargs):
            sizes.append(len(value))
            for item in value:
                if isinstance(item, dict):
                    keys.append(set(item))
                    if isinstance(item.get("attributes"), dict):
                        keys.append({f"attributes.{key}" for key in item["attributes"]})
                    elif "attributes" in item:
                        # PR789-R1-01: projected attributes are a mapping or absent.
                        keys.append({"attributes (not a mapping)"})
            return real(value, **kwargs)

        hops = HopCounter()
        with patch.object(module, "sanitize_untrusted_data", spy), patch.object(module, "yield_to_due_work", hops):
            if site == "states":
                rows = [row for row in state_rows(count + 3) if isinstance(row, dict)][:count]
                await read_states(rows)
            elif site == "registry":
                rows = [row for row in registry_rows(count + 3) if isinstance(row, dict)][:count]
                await read_registry(rows)
            else:
                rows = [row for row in automation_state_rows(count + 3) if isinstance(row, dict)][:count]
                await read_configs(rows, [])
        self.assertEqual(len(rows), count)
        return sizes, keys, hops.count

    async def test_every_site_slices_and_hops(self):
        allowed = {
            "states": set(STATE_KEYS),
            "registry": set(REGISTRY_KEYS),
            "handoff": {"entity_id", "attributes", "attributes.id"},
        }
        for site in allowed:
            for count in (0, 1, SLICE_ROWS - 1, SLICE_ROWS, SLICE_ROWS + 1, 2 * SLICE_ROWS + 1):
                with self.subTest(site=site, count=count):
                    sizes, keys, hops = await self.run_site(site, count)
                    expected = [min(SLICE_ROWS, count - start) for start in range(0, count, SLICE_ROWS)]
                    self.assertEqual(sizes, expected)
                    self.assertEqual(hops, max(0, math.ceil(count / SLICE_ROWS) - 1))
                    for item in keys:
                        self.assertLessEqual(item, allowed[site])

    async def test_the_reads_run_once_each(self):
        provider = incident(states=state_rows(10), registry=registry_rows(10))
        calls = []
        original_request, original_command = provider.rest_client.request, provider.websocket_client.command

        async def request(method, path, *args, **kwargs):
            calls.append(str(path))
            return await original_request(method, path, *args, **kwargs)

        async def command(payload):
            calls.append(payload["type"])
            return await original_command(payload)

        provider.rest_client.request, provider.websocket_client.command = request, command
        await provider._states()
        await provider._registry()
        self.assertEqual(calls, ["/states", "config/entity_registry/list"])


# ---------------------------------------------------------------- full outputs


class _HazardHouse(SyntheticHomeAssistant):
    """The 209 house plus inventory hazards that change no read value."""

    _clean = False

    def states(self):
        rows = super().states()
        if self._clean:
            return rows
        for index, row in enumerate(rows):
            row["attributes"] = {**row.get("attributes", {}), **{
                key: value for key, value in _attributes(index).items() if key != "friendly_name"
            }}
            row["last_changed"] = "2026-12-19T10:00:00+00:00"
            row["context"] = {"id": f"01SYNTHETIC{index:014d}"}
            if row["entity_id"] == "light.synthetic_hall":
                row["state"] = "unavailable"
                row["last_changed"] = None
                row["last_updated"] = "2026-12-19T11:00:00+00:00"
            if row["entity_id"] == "light.synthetic_kitchen":
                row["state"] = f"on {SECRET}"
        extra = [dict(row, entity_id=f"sensor.synthetic_pad_{i:04d}") for i, row in
                 enumerate(itertools.islice(itertools.cycle(rows), 600))]
        return rows + extra + [None, "not a row", {"state": "no entity id"}]

    def registry(self):
        # The base registry derives from the clean states, not the hazards.
        self._clean = True
        try:
            rows = super().registry()
        finally:
            self._clean = False
        for index, row in enumerate(rows):
            row["original_name"] = f"Synthetic {UNREAD_MARKER} {index}"
            row["options"] = {"password": "synthetic", "note": f"see {SECRET}"}
            if row["entity_id"] == "light.synthetic_downstairs_one":
                row["disabled_by"] = "user"
        return [row for row in rows if row["entity_id"] != "binary_sensor.synthetic_motion"] + [12, None]


class _HazardRest(SyntheticRest):
    async def request(self, method, path, body=None, raw=False, expected_statuses=frozenset(), *, logbook_read=False):
        text = str(path)
        if method == "GET" and text.startswith("/states/"):
            entity_id = text[len("/states/"):]
            for row in self.ha.states():
                if isinstance(row, dict) and row.get("entity_id") == entity_id:
                    return deepcopy(row)
            raise HomeAssistantApiError(details={"status": 404})
        if method == "GET" and text.startswith(("/history", "/logbook", "/error")):
            return []
        return await super().request(method, path, body, raw, expected_statuses, logbook_read=logbook_read)


class _HazardWebSocket(SyntheticWebSocket):
    async def command(self, payload):
        if payload.get("type") in {"trace/list", "system_log/list"}:
            return []
        return await super().command(payload)


def _automation(alias, entity_id):
    return {
        "id": alias, "alias": alias,
        "triggers": [{"trigger": "state", "entity_id": "binary_sensor.synthetic_motion"}],
        "actions": [
            {"action": "light.turn_on", "target": {"entity_id": entity_id}},
            {"action": "light.turn_on", "target": {"entity_id": "light.synthetic_hall"}},
            {"action": "light.turn_on", "target": {"entity_id": "light.synthetic_downstairs_one"}},
        ],
    }


def _public(value):
    def default(item):
        public = getattr(item, "public", None)
        if callable(public):
            try:
                return public()
            except TypeError:
                pass
        if hasattr(item, "__dataclass_fields__"):
            return asdict(item)
        if hasattr(item, "__dict__"):
            return vars(item)
        return str(item)

    text = json.dumps(value, default=default, sort_keys=True, ensure_ascii=False)
    # The dependency index stamps its build with the wall clock; it is not a 818 read.
    text = re.sub(
        r'"(built_at|hard_expires_at|last_refresh_completed_at|soft_expires_at)": "[^"]*"',
        r'"\1": "<index clock>"', text,
    )
    return re.sub(r'"evidence_age_seconds": [0-9.]+', '"evidence_age_seconds": "<index clock>"', text)


class FullOutputTests(unittest.IsolatedAsyncioTestCase):
    """``incident_correlation`` and ``handoff_generation`` outputs are
    byte-identical to the base reads (timing values pinned)."""

    async def outputs(self, base):
        records = [
            record("automation.synthetic_one", _automation("synthetic_one", "light.synthetic_kitchen")),
            record("automation.synthetic_two", _automation("synthetic_two", "light.synthetic_missing")),
        ]
        ha = _HazardHouse(records)
        rest, websocket = _HazardRest(ha), _HazardWebSocket(ha)
        # The index reads a clean house: the dependency scan is not a 818 site,
        # and a non-mapping state row fails it.
        clean = SyntheticHomeAssistant(records)
        index = DependencyIndex(DirectHaDependencyProvider(
            SyntheticRest(clean), SyntheticWebSocket(clean), secret=SECRET))
        counter = itertools.count()
        fixed = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        uuid4 = lambda: SimpleNamespace(hex=f"{next(counter):032x}")  # noqa: E731
        patches = [
            patch.object(time, "perf_counter", lambda: 1000.0),
            patch.object(incident_service_module.uuid, "uuid4", uuid4),
            patch.object(handoff_service_module.uuid, "uuid4", uuid4),
        ]
        if base:
            patches += [
                patch.object(DirectHaIncidentProvider, "_states", base_states),
                patch.object(DirectHaIncidentProvider, "_registry", base_registry),
                patch.object(EngineeringHandoffProvider, "_automation_configs", base_automation_configs),
            ]
        for item in patches:
            item.start()
        try:
            reliability = DirectHaReliabilityProvider(rest, websocket, secret=SECRET, ha_token=TOKEN)
            incident_service = IncidentCorrelationService(
                DirectHaIncidentProvider(index, rest, websocket, reliability, secret=SECRET, ha_token=TOKEN),
                clock=lambda: fixed, cursor_key=b"k" * 32,
            )
            outputs = {}
            values = {
                "related_entity_ids": ["light.synthetic_hall", "light.synthetic_downstairs_one",
                                       "binary_sensor.synthetic_motion", "light.synthetic_missing"],
                "lookback_hours": 24, "correlation_window_minutes": 30,
                "trace_limit": 10, "include_dependency_context": True,
                "include_integrity_context": True, "include_reliability_context": True,
                "detail_level": "evidence", "limit": 50, "cursor": "", "refresh_index": False,
            }
            outputs["incident focus"] = await incident_service.analyze(
                focus_entity_id="light.synthetic_kitchen", automation_id="", **values)
            outputs["incident automation"] = await incident_service.analyze(
                focus_entity_id="", automation_id="synthetic_two", **values)
            handoff_service = HandoffGenerationService(
                EngineeringHandoffProvider(
                    governance=SimpleNamespace(), incident=incident_service, dependency_index=index,
                    rest_client=rest, health=SimpleNamespace(), secret=SECRET, ha_token=TOKEN,
                ),
                clock=lambda: fixed, cursor_key=b"k" * 32,
            )
            for output_format in ("structured", "markdown"):
                outputs[f"handoff {output_format}"] = await handoff_service.generate(
                    handoff_type="focused_review", title="",
                    focus_entity_ids=["light.synthetic_kitchen", "light.synthetic_hall"],
                    automation_ids=["synthetic_one", "synthetic_two"], change_plan_ids=[],
                    lookback_hours=168, include_runtime_health=False, include_governance_context=False,
                    include_dependency_context=True, include_integrity_context=True,
                    include_reliability_context=False, include_incident_context=True,
                    include_recommendations=True, detail_level="evidence", limit=50, cursor="",
                    refresh_index=False, output_format=output_format,
                )
        finally:
            for item in reversed(patches):
                item.stop()
        return {label: _public(value) for label, value in outputs.items()}

    async def test_outputs_are_byte_identical_to_the_base_reads(self):
        base = await self.outputs(base=True)
        new = await self.outputs(base=False)
        self.assertEqual(list(base), list(new))
        for label in base:
            with self.subTest(output=label):
                self.assertEqual(new[label], base[label])
        # Not vacuous: the reads feed the timeline, integrity and handoff.
        focus = new["incident focus"]
        counts = json.loads(focus)["data"]["events_by_type"]
        self.assertGreater(counts["state_changed"], 0)
        self.assertGreater(counts["integrity_finding"], 0)
        self.assertIn("2026-12-19T11:00:00.000000Z", focus)          # hall: last_updated fallback
        self.assertIn("registry entity classified as disabled", new["incident automation"])
        self.assertIn("absent from the state machine and entity registry", new["incident automation"])
        self.assertIn("light.synthetic_kitchen currently reports state on [REDACTED:token].",
                      new["handoff structured"])
        self.assertIn("automation.synthetic_two", new["handoff structured"])
        for label, text in new.items():
            with self.subTest(secret=label):
                self.assertNotIn(SECRET, text)
                self.assertNotIn(TOKEN, text)
                self.assertNotIn(UNREAD_MARKER, text)


if __name__ == "__main__":
    unittest.main()
