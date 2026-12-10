"""HAMCP-591 Q-A: native search output is byte-identical after the additive
``search/core_contracts.py`` and ``search/core_reads.py`` rows.

The digests below were taken at release/2.14.0 a1d317cb, before the rows
were added. Each covers a fixed set of native searches over the synthetic
world of ``tests.test_hamcp481_native_search_engine``: the serialized
replies, the reads each search declared and every Core call it sent. A
second digest covers ``project_rows`` of every read native search uses.
Any change to a reply, a declared read or a Core call changes a digest.
Everything is synthetic and offline.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT)]

from tests.test_hamcp481_native_search_engine import World, world  # noqa: E402
from ha_mcp_engineering.search import core_reads as r  # noqa: E402

# The searches, one per native search mode the World fixture reaches.
SEARCHES = (
    {"query": "light.kitchen"},
    {"query": "kitchen", "limit": 100, "search_types": None},
    {"query": "temp"},
    {"query": "Sensor", "exact_match": False},
    {"domain_filter": " LIGHT "},
    {"domain_filter": "light", "include_hidden": False},
    {"state_filter": "OFF", "include_hidden": False},
    {"area_filter": "Kitchen", "query": "light"},
    {"area_filter": "Garden"},
    {"query": "temperature", "result_fields": ["entity_id", "area", "floor", "labels", "aliases"]},
    {"query": "light.kitchen", "result_fields": "entity_id,labels"},
    {"query": "light", "limit": 2, "offset": 1},
)
# The reads native search declares (``search/engine.py``), each projected
# from the World fixture.
SEARCH_ROWS = (
    "states", "area_registry", "floor_registry", "label_registry", "entity_registry",
    "device_registry", *(f"input_{domain}_list" for domain in (
        "boolean", "number", "select", "text", "datetime", "button")),
)
# Taken at a1d317cb (before the HAMCP-591 Q-A rows) and re-recorded for HAMCP-643.
# Two intended differences, both for a search that includes the helper type:
# (a) it declares and sends one more read, ``config_entries``
#     (``config_entries/get``), for its native flow-helper rows;
# (b) its reply carries the fixed disclosure that flow helpers outside the 17
#     searched domains are not searched: one ``not_searched`` / ``helper`` /
#     ``helper_domain_scope`` entry with a null count, so ``partial`` is true.
# The searches that never reach helpers (the domain, state and area filters) and
# every reply field other than ``partial`` and ``partial_reasons`` are unchanged.
# Previous values: 5276ac03899ff82c0d3575fedf88e6f7656c69017435cafcf1654c44f19ef6c7
# (the original) and 41ff314354f44a658c299d1fcd186e0558c69978d911c370afe72696d03e2e25
# (after (a) alone) and f303a8e64f59dec01482232eb322524a0037dc233f9cc706d33b22ee6f7ad428
# (the scope entry coded ``upstream_partial``, before the D66 code ``helper_domain_scope``).
SEARCH_DIGEST = "0579ce963a481944546b40b2280468351b70b6bf844a7c683735e5fa9a0cc7ae"
ROWS_DIGEST = "f4b123614426cde1c5a6e10ba8849de480b97252b75d94cf2946ac10826d10a2"


def _plain(value):
    if isinstance(value, MappingProxyType):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is r.INVALID:
        return "INVALID"
    return value


def digest(value) -> str:
    text = json.dumps(_plain(value), sort_keys=False, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


class NativeSearchUnchangedTests(World):
    async def record(self):
        records = []
        for arguments in SEARCHES:
            self.calls.clear()
            self.reads.clear()
            result = await self.search(dict(arguments))
            self.check_calls()
            records.append({"arguments": arguments, "result": result, "reads": list(self.reads),
                            "calls": list(self.calls)})
        return records

    async def test_native_search_replies_reads_and_calls_are_unchanged(self):
        self.assertEqual(digest(await self.record()), SEARCH_DIGEST)

    def test_search_rows_project_unchanged(self):
        values = world()
        rows = {}
        for name in SEARCH_ROWS:
            source = "states" if name == "states" else (
                f"{name[:-5]}/list" if name.endswith("_list")
                else f"config/{name}/list")
            result = r.project_rows(name, values[source])
            rows[name] = [result.status, result.reason, result.value, result.partial, result.dropped]
        self.assertEqual(digest(rows), ROWS_DIGEST)


if __name__ == "__main__":
    import unittest

    unittest.main()
