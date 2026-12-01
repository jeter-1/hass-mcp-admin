"""HAMCP-541 pairs 1-2: the delegated/native field-parity matrix.

Pair 1 is ``ha_get_state`` (ha-mcp 9.2.0, delegated) against ``get_entity``
(native). Pair 2 is ``ha_config_get_automation`` against
``get_automation_config``. The matrix comes before any native change or
retirement: it records, on synthetic fixtures, what each delegated tool serves
and where the native tool serves the same thing.

Each output row is (delegated path under the reply's ``data``, native path under
the native reply's ``data`` or None, status):

- ``parity``: the native tool serves the same value from the same synthetic
  Core record;
- ``gap``: the native tool does not serve it, or refuses the input;
- ``accepted``: an Engineering reply field with no Core value behind it (the
  gateway projection counts, pair 2's ``success`` and ``action`` echoes). Josh
  accepted these as gaps on 2026-11-30 (2.13.0 Q19(c)): native does not carry
  them.

The completeness tests fail when a delegated reply or input schema grows a
field without a row, so the matrix cannot go stale silently. Open containers
(``attributes``, ``config``, ``categories``, list values) count as one field.
Synthetic values only.
"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

import test_hamcp319_parity_config as cfg  # noqa: E402
import test_hamcp319_parity_entities as ent  # noqa: E402

from ha_mcp_engineering.errors import AutomationNotFoundError, EntityNotFoundError  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

PARITY, GAP, ACCEPTED = "parity", "gap", "accepted"
COUNTS = ("fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced")
OPEN = {"attributes", "data.attributes", "data.states", "config", "entity.categories"}

# Pair 1, single entity: delegated ``data`` path -> native ``data`` path.
STATE_SINGLE = {
    "data.attributes": ("attributes", PARITY),
    "data.context.id": ("context.id", PARITY),
    "data.context.parent_id": ("context.parent_id", PARITY),
    "data.context.user_id": ("context.user_id", PARITY),
    "data.entity_id": ("entity_id", PARITY),
    "data.state": ("state", PARITY),
    # Equal on a UTC fixture only; see PER_RECORD_LOCAL_TIME.
    "data.last_changed": ("last_changed", PARITY),
    "data.last_reported": ("last_reported", PARITY),
    "data.last_updated": ("last_updated", PARITY),
    "metadata.home_assistant_timezone": (None, GAP),
    "metadata.note": (None, GAP),
    "metadata.timestamp_format": (None, GAP),
    **{count: (None, ACCEPTED) for count in COUNTS},
}
# Pair 1, a list of entities: native refuses the list, so every field is a gap.
STATE_BULK = {
    "data.count": (None, GAP),
    "data.errors": (None, GAP),
    "data.partial": (None, GAP),
    "data.states": (None, GAP),
    "data.success": (None, GAP),
    "metadata.home_assistant_timezone": (None, GAP),
    "metadata.note": (None, GAP),
    "metadata.timestamp_format": (None, GAP),
    **{count: (None, ACCEPTED) for count in COUNTS},
}
# Pair 2: the native reply's ``data`` is the Core document itself ("").
AUTOMATION = {
    "config": ("", PARITY),
    "automation_id": (None, GAP),
    "config_hash": (None, GAP),
    "entity.entity_id": (None, GAP),
    "entity.unique_id": (None, GAP),
    "entity.platform": (None, GAP),
    "entity.categories": (None, GAP),
    "validation": (None, GAP),
    "references.entities": (None, GAP),
    "references.devices": (None, GAP),
    "references.areas": (None, GAP),
    "success": (None, ACCEPTED),
    "action": (None, ACCEPTED),
    **{count: (None, ACCEPTED) for count in COUNTS},
}

# Inputs: (delegated property, form) -> status. A gap is a form native refuses
# or a property native does not have.
STATE_INPUTS = {
    ("entity_id", "string"): PARITY,
    ("entity_id", "array"): GAP,
    ("fields", "any"): GAP,
    ("attribute_keys", "any"): GAP,
}
AUTOMATION_INPUTS = {
    ("identifier", "storage_id"): PARITY,
    ("identifier", "entity_id"): GAP,
}

# Behaviour gaps the reply shape alone does not show. Each is pinned below.
PER_RECORD_LOCAL_TIME = "per_record_timestamps_in_ha_local_time"
CATEGORY_IN_CONFIG = "registry_category_injected_into_config"

VERDICT = "GAPS"
PAIR_1_GAPS = sorted({
    "bulk_read", "fields_filter", "attribute_keys_filter", "timezone_metadata", PER_RECORD_LOCAL_TIME,
})
PAIR_2_GAPS = sorted({
    "entity_id_resolution", "automation_id_echo", "config_hash", "entity_row", "validation",
    "references", CATEGORY_IN_CONFIG,
})
# Which matrix rows each named gap covers, so the list and the rows agree.
GAP_ROWS = {
    "bulk_read": [("out", "bulk", path) for path, (_, s) in STATE_BULK.items() if s == GAP]
    + [("in", "state", ("entity_id", "array"))],
    "fields_filter": [("in", "state", ("fields", "any"))],
    "attribute_keys_filter": [("in", "state", ("attribute_keys", "any"))],
    "timezone_metadata": [("out", "single", f"metadata.{key}")
                          for key in ("home_assistant_timezone", "note", "timestamp_format")],
    PER_RECORD_LOCAL_TIME: [],
    "entity_id_resolution": [("in", "automation", ("identifier", "entity_id"))],
    "automation_id_echo": [("out", "automation", "automation_id")],
    "config_hash": [("out", "automation", "config_hash")],
    "entity_row": [("out", "automation", f"entity.{key}")
                   for key in ("entity_id", "unique_id", "platform", "categories")],
    "validation": [("out", "automation", "validation")],
    "references": [("out", "automation", f"references.{key}")
                   for key in ("entities", "devices", "areas")],
    CATEGORY_IN_CONFIG: [],
}


def leaves(value, prefix=""):
    """Dotted paths of a reply's fields; open containers and lists count as one."""
    if not isinstance(value, dict) or prefix in OPEN:
        return {prefix}
    paths = set()
    for key, child in value.items():
        paths |= leaves(child, f"{prefix}.{key}" if prefix else key)
    return paths


def at(value, path):
    for key in path.split(".") if path else ():
        value = value[key]
    return value


def has(value, path):
    try:
        at(value, path)
    except (KeyError, TypeError):
        return False
    return True


def native_parameters(name):
    tools = {tool.name: tool for tool in registered_tools(get_registered_server()).values()}
    return tools[name].parameters


async def native(call, *, core=None, error=None):
    """A native read with Core's REST reply (or failure) faked; returns the reply."""
    mock = AsyncMock(return_value=deepcopy(core)) if error is None else AsyncMock(side_effect=error)
    _, token = begin_request("synthetic-hamcp541")
    try:
        with patch.object(compatibility, "rest", new=mock):
            return json.loads(await call()), mock
    finally:
        end_request(token)


class MatrixShapeTests(unittest.TestCase):
    """The matrix itself: statuses closed, gap list and rows in agreement."""

    def test_statuses_are_closed(self):
        for table in (STATE_SINGLE, STATE_BULK, AUTOMATION):
            for path, (native_path, status) in table.items():
                self.assertIn(status, (PARITY, GAP, ACCEPTED), path)
                self.assertEqual(native_path is not None, status == PARITY, path)
        for table in (STATE_INPUTS, AUTOMATION_INPUTS):
            self.assertLessEqual(set(table.values()), {PARITY, GAP})

    def test_every_gap_row_is_named_and_every_name_has_its_rows(self):
        tables = {
            ("out", "single"): STATE_SINGLE, ("out", "bulk"): STATE_BULK,
            ("out", "automation"): AUTOMATION,
            ("in", "state"): STATE_INPUTS, ("in", "automation"): AUTOMATION_INPUTS,
        }
        named = [row for rows in GAP_ROWS.values() for row in rows]
        self.assertEqual(len(named), len(set(named)))
        gap_rows = set()
        for (side, table_name), table in tables.items():
            for key, value in table.items():
                status = value[1] if side == "out" else value
                if status == GAP:
                    gap_rows.add((side, table_name, key))
        # The bulk reply's timezone rows are the same gap as the single reply's.
        bulk_metadata = {row for row in gap_rows if row[:2] == ("out", "bulk") and row[2].startswith("metadata.")}
        self.assertEqual(set(named) | bulk_metadata, gap_rows)
        self.assertEqual(sorted(GAP_ROWS), sorted(PAIR_1_GAPS + PAIR_2_GAPS))

    def test_accepted_rows_are_exactly_the_q19c_set(self):
        # Q19(c): the projection counts on every reply, and pair 2's success and
        # action echoes. Nothing else may be accepted without a new ruling.
        accepted = {
            (name, path)
            for name, table in (("single", STATE_SINGLE), ("bulk", STATE_BULK), ("automation", AUTOMATION))
            for path, (_, status) in table.items() if status == ACCEPTED
        }
        expected = {(name, count) for name in ("single", "bulk", "automation") for count in COUNTS}
        expected |= {("automation", "success"), ("automation", "action")}
        self.assertEqual(accepted, expected)

    def test_verdict_is_gaps_with_the_exact_list(self):
        self.assertEqual(VERDICT, "GAPS")
        self.assertEqual(PAIR_1_GAPS, [
            "attribute_keys_filter", "bulk_read", "fields_filter", PER_RECORD_LOCAL_TIME, "timezone_metadata",
        ])
        self.assertEqual(PAIR_2_GAPS, [
            "automation_id_echo", "config_hash", "entity_id_resolution", "entity_row", "references",
            CATEGORY_IN_CONFIG, "validation",
        ])


class Pair1StateTests(ent.ParityBase):
    """``ha_get_state`` (9.2.0) against ``get_entity``."""

    version = "9.2.0"
    SINGLE = ent.V92["ha_get_state"]["single"]
    BULK = ent.V92["ha_get_state"]["bulk_partial"]

    async def delegated(self, arguments, template):
        result = await self.call("ha_get_state", arguments, ent.wrap(template))
        self.assertTrue(result["success"], result)
        return result

    async def test_single_reply_fields_all_have_a_row(self):
        result = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        self.assertEqual(leaves(result["data"]), set(STATE_SINGLE))

    async def test_bulk_reply_fields_all_have_a_row(self):
        arguments = {"entity_id": ["light.synthetic_lamp", "light.synthetic_absent"]}
        result = await self.delegated(arguments, self.BULK)
        self.assertEqual(leaves(result["data"]), set(STATE_BULK))

    async def test_parity_rows_serve_equal_values(self):
        delegated = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        reply, rest = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                   core=self.SINGLE["data"])
        self.assertTrue(reply["success"], reply)
        rest.assert_awaited_once()
        for path, (native_path, status) in STATE_SINGLE.items():
            with self.subTest(path=path):
                if status == PARITY:
                    self.assertEqual(at(reply["data"], native_path), at(delegated["data"], path))
        # Native serves nothing beyond the parity rows: no native-only field.
        parity_paths = {native_path for native_path, status in STATE_SINGLE.values() if status == PARITY}
        self.assertEqual(leaves(reply["data"]), parity_paths)

    async def test_gap_rows_are_absent_from_native(self):
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                core=self.SINGLE["data"])
        for path, (_, status) in STATE_SINGLE.items():
            if status != PARITY:
                leaf = path.rsplit(".", 1)[-1]
                self.assertFalse(has(reply["data"], leaf), path)
                self.assertNotIn(leaf, reply["metadata"], path)

    async def test_input_rows_cover_the_delegated_schema(self):
        tool = self.gateway._registered_tool_registry.snapshot()["ha_get_state"]
        properties = tool.parameters["properties"]
        self.assertEqual(set(properties), {name for name, _ in STATE_INPUTS})
        self.assertEqual(sorted(entry["type"] for entry in properties["entity_id"]["anyOf"]), ["array", "string"])
        own = native_parameters("get_entity")
        self.assertEqual(set(own["properties"]), {"entity_id"})
        self.assertEqual(own["properties"]["entity_id"]["type"], "string")
        for (name, form), status in STATE_INPUTS.items():
            with self.subTest(name=name, form=form):
                served = name in own["properties"] and (form == "any" or own["properties"][name]["type"] == form)
                self.assertEqual(served, status == PARITY)

    async def test_native_refuses_a_list_before_any_core_call(self):
        reply, rest = await native(lambda: compatibility.get_entity(["light.synthetic_lamp"]),
                                   core=self.SINGLE["data"])
        self.assertFalse(reply["success"])
        self.assertEqual(reply["error_code"], "invalid_request")
        self.assertEqual(reply["details"]["reason"], "invalid_identifier")
        rest.assert_not_awaited()

    async def test_missing_entity_error_is_parity(self):
        delegated = await self.call("ha_get_state", {"entity_id": "light.synthetic_absent"},
                                    ent.error_result("ENTITY_NOT_FOUND"))
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_absent"),
                                error=EntityNotFoundError())
        self.assertEqual(delegated["error_code"], "entity_not_found")
        self.assertEqual(reply["error_code"], delegated["error_code"])
        self.assertFalse(reply["success"])

    async def test_per_record_timestamps_gap(self):
        # ha-mcp 9.2.0 converts per-record timestamps to Home Assistant's local
        # time (response_helpers._wrap_with_timezone) and says so in the note.
        # Native returns Core's UTC strings unchanged, with no timezone field.
        self.assertIn(PER_RECORD_LOCAL_TIME, PAIR_1_GAPS)
        delegated = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        self.assertIn("converted to", delegated["data"]["metadata"]["note"])
        self.assertIn("last_changed", delegated["data"]["metadata"]["note"])
        core = deepcopy(self.SINGLE["data"])
        core["last_changed"] = "2026-11-01T12:00:00.123456+00:00"
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_lamp"), core=core)
        self.assertEqual(reply["data"]["last_changed"], core["last_changed"])
        self.assertNotIn("timezone", json.dumps(reply["metadata"]))


class Pair2AutomationTests(cfg._Base):
    """``ha_config_get_automation`` (9.2.0) against ``get_automation_config``."""

    async def delegated(self, payload=None):
        arguments, structured = self.fixture("row_1_automation")
        result = await self.call(cfg.AUTOMATION, arguments, cfg.ok(payload or structured))
        self.assertTrue(result["success"], result)
        return result, structured

    async def test_reply_fields_all_have_a_row(self):
        result, _ = await self.delegated()
        self.assertEqual(leaves(result["data"]), set(AUTOMATION))

    async def test_parity_rows_serve_equal_values(self):
        delegated, structured = await self.delegated()
        storage_id = structured["config"]["id"]
        reply, rest = await native(lambda: compatibility.get_automation_config(storage_id),
                                   core=structured["config"])
        self.assertTrue(reply["success"], reply)
        rest.assert_awaited_once()
        for path, (native_path, status) in AUTOMATION.items():
            with self.subTest(path=path):
                if status == PARITY:
                    self.assertEqual(at(reply["data"], native_path), at(delegated["data"], path))

    async def test_gap_rows_are_absent_from_native(self):
        _, structured = await self.delegated()
        reply, _ = await native(lambda: compatibility.get_automation_config(structured["config"]["id"]),
                                core=structured["config"])
        # Native data is the Core document: none of the envelope keys appear.
        for path, (_, status) in AUTOMATION.items():
            if status != PARITY:
                self.assertNotIn(path.split(".", 1)[0], reply["data"], path)
                self.assertNotIn(path.split(".", 1)[0], reply["metadata"], path)

    async def test_input_rows_cover_the_delegated_schema(self):
        tool = self.gateway._registered_tool_registry.snapshot()[cfg.AUTOMATION]
        self.assertEqual(set(tool.parameters["properties"]), {name for name, _ in AUTOMATION_INPUTS})
        self.assertIn("entity_id", tool.parameters["properties"]["identifier"]["description"])
        self.assertIn("unique_id", tool.parameters["properties"]["identifier"]["description"])
        self.assertEqual(set(native_parameters("get_automation_config")["properties"]), {"automation_id"})

    async def test_storage_id_is_parity_and_entity_id_is_a_gap(self):
        _, structured = await self.delegated()
        accepted, rest = await native(lambda: compatibility.get_automation_config("synthetic_matrix"),
                                      core=structured["config"])
        self.assertTrue(accepted["success"], accepted)
        rest.assert_awaited_once()
        refused, rest = await native(lambda: compatibility.get_automation_config("automation.synthetic_matrix"),
                                     core=structured["config"])
        self.assertFalse(refused["success"])
        self.assertEqual(refused["error_code"], "invalid_request")
        self.assertEqual(refused["details"]["reason"], "invalid_identifier")
        rest.assert_not_awaited()
        self.assertEqual(AUTOMATION_INPUTS[("identifier", "storage_id")], PARITY)
        self.assertEqual(AUTOMATION_INPUTS[("identifier", "entity_id")], GAP)

    async def test_missing_automation_error_is_parity(self):
        entry = self.fixtures["errors"]["row_1_missing_automation"]
        delegated = await self.call(entry["tool"], entry["arguments"], cfg.error(entry["error"]))
        reply, _ = await native(lambda: compatibility.get_automation_config("synthetic_absent"),
                                error=AutomationNotFoundError())
        self.assertEqual(delegated["error_code"], "automation_not_found")
        self.assertEqual(reply["error_code"], delegated["error_code"])
        self.assertFalse(reply["success"])

    async def test_category_in_config_gap(self):
        # ha-mcp 9.2.0 adds the registry category to ``config`` after hashing
        # (tools_config_automations: ``config["category"] = cat_id``). ``config``
        # is open, so the gateway serves it; Core's document has no such key.
        self.assertIn(CATEGORY_IN_CONFIG, PAIR_2_GAPS)
        _, structured = await self.delegated()
        payload = deepcopy(structured)
        payload["config"]["category"] = "synthetic_category"
        delegated, _ = await self.delegated(payload)
        self.assertEqual(delegated["data"]["config"]["category"], "synthetic_category")
        reply, _ = await native(lambda: compatibility.get_automation_config(structured["config"]["id"]),
                                core=structured["config"])
        self.assertNotIn("category", reply["data"])


if __name__ == "__main__":
    unittest.main()
