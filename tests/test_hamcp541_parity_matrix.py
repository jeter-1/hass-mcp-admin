"""HAMCP-541 pairs 1-2: the delegated/native field-parity matrix.

Pair 1 is ``ha_get_state`` (ha-mcp 9.2.0, delegated) against ``get_entity``
(native). Pair 2 is ``ha_config_get_automation`` against
``get_automation_config``. The matrix comes before any native change or
retirement: it records, on synthetic fixtures, what each delegated tool serves
and where the native tool serves the same thing.

Each output row is (delegated path under the reply's ``data``, native path from
the native reply's root, ``data...`` or ``metadata...``, or None, status):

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

HAMCP-541 Q19(a) b″ moved three gaps to parity: ``get_entity`` names Home
Assistant's zone (``metadata.home_assistant_timezone``) and serves each
per-record timestamp in local time as ``<key>_local`` next to Core's UTC value;
``get_automation_config`` accepts an automation entity_id and echoes it as
``metadata.automation_id``. The local copy has its own name: ha-mcp converts
``last_changed`` in place, native keeps Core's UTC ``last_changed`` and adds
``last_changed_local``, so the delegated field maps to the native copy.

HAMCP-541 Q27 b: by entity_id, native reads the loaded config over the
WebSocket and then the stored body under its id, and returns the stored body
(``metadata.config_source`` ``stored``), as ha-mcp does: a blueprint automation
keeps ``use_blueprint``. Where nothing is stored under the id (a YAML
automation), or the loaded config has no valid id, ha-mcp reports the
automation not found and native returns the loaded config (``config_source``
``loaded``): the remaining pair-2 behaviour gap, LOADED_WHEN_NOT_STORED.
"""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT / "tests")]

import test_hamcp319_parity_config as cfg  # noqa: E402
import test_hamcp319_parity_entities as ent  # noqa: E402

from ha_mcp_engineering.errors import (  # noqa: E402
    AutomationNotFoundError,
    EntityNotFoundError,
    HomeAssistantApiError,
)
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

PARITY, GAP, ACCEPTED = "parity", "gap", "accepted"
COUNTS = ("fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced")
OPEN = {"attributes", "data.attributes", "data.states", "config", "entity.categories"}

# Pair 1, single entity: delegated ``data`` path -> native path from the root.
STATE_SINGLE = {
    "data.attributes": ("data.attributes", PARITY),
    "data.context.id": ("data.context.id", PARITY),
    "data.context.parent_id": ("data.context.parent_id", PARITY),
    "data.context.user_id": ("data.context.user_id", PARITY),
    "data.entity_id": ("data.entity_id", PARITY),
    "data.state": ("data.state", PARITY),
    # ha-mcp's in-place local time is native's local copy, in every zone.
    "data.last_changed": ("data.last_changed_local", PARITY),
    "data.last_reported": ("data.last_reported_local", PARITY),
    "data.last_updated": ("data.last_updated_local", PARITY),
    "metadata.home_assistant_timezone": ("metadata.home_assistant_timezone", PARITY),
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
# Native ``data`` fields no delegated field maps to: Core's UTC strings, kept.
NATIVE_ONLY_SINGLE = {"data.last_changed", "data.last_reported", "data.last_updated"}
# Native reply fields no delegated field maps to: which body was returned (Q27 b).
NATIVE_ONLY_AUTOMATION = {"metadata.config_source"}
# Pair 2: the native reply's ``data`` is the Core document itself. The
# automation_id echo is parity on entity_id input; see STORAGE_ID_ECHO.
AUTOMATION = {
    "config": ("data", PARITY),
    "automation_id": ("metadata.automation_id", PARITY),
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
    ("identifier", "entity_id"): PARITY,
}

# Behaviour gaps the reply shape alone does not show. Each is pinned below.
CATEGORY_IN_CONFIG = "registry_category_injected_into_config"
STORAGE_ID_ECHO = "automation_id_resolved_from_a_storage_id"
LOADED_WHEN_NOT_STORED = "loaded_config_served_when_nothing_is_stored"

VERDICT = "GAPS"
PAIR_1_GAPS = sorted({
    "bulk_read", "fields_filter", "attribute_keys_filter", "timezone_metadata",
})
PAIR_2_GAPS = sorted({
    "config_hash", "entity_row", "validation", "references", CATEGORY_IN_CONFIG, STORAGE_ID_ECHO,
    LOADED_WHEN_NOT_STORED,
})
# Which matrix rows each named gap covers, so the list and the rows agree.
GAP_ROWS = {
    "bulk_read": [("out", "bulk", path) for path, (_, s) in STATE_BULK.items() if s == GAP]
    + [("in", "state", ("entity_id", "array"))],
    "fields_filter": [("in", "state", ("fields", "any"))],
    "attribute_keys_filter": [("in", "state", ("attribute_keys", "any"))],
    "timezone_metadata": [("out", "single", f"metadata.{key}")
                          for key in ("note", "timestamp_format")],
    "config_hash": [("out", "automation", "config_hash")],
    "entity_row": [("out", "automation", f"entity.{key}")
                   for key in ("entity_id", "unique_id", "platform", "categories")],
    "validation": [("out", "automation", "validation")],
    "references": [("out", "automation", f"references.{key}")
                   for key in ("entities", "devices", "areas")],
    CATEGORY_IN_CONFIG: [],
    STORAGE_ID_ECHO: [],
    LOADED_WHEN_NOT_STORED: [],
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


def datetime_local(value, zone):
    """ha-mcp 9.2.0's in-place conversion, restated (fixtures here are aware)."""
    return datetime.fromisoformat(value).astimezone(ZoneInfo(zone)).isoformat()


def native_parameters(name):
    tools = {tool.name: tool for tool in registered_tools(get_registered_server()).values()}
    return tools[name].parameters


async def native(call, *, core=None, error=None, time_zone="UTC", ws=None, ws_error=None):
    """A native read with Core faked; returns the reply and the REST mock.

    REST serves ``core`` (or raises ``error``) on the read route and
    ``{"time_zone": time_zone}`` on ``/config``. The WebSocket serves
    ``{"config": ws}`` (or raises ``ws_error``) and is ``rest.ws``.
    """
    async def read(method, path, *args, **kwargs):
        if str(path) == "/config":
            return {"time_zone": time_zone}
        if error is not None:
            raise error
        return deepcopy(core)

    rest = AsyncMock(side_effect=read)
    if ws_error is not None:
        rest.ws = AsyncMock(side_effect=ws_error)
    elif ws is not None:
        rest.ws = AsyncMock(return_value={"config": deepcopy(ws)})
    else:
        rest.ws = AsyncMock(side_effect=AssertionError("no WebSocket read expected"))
    _, token = begin_request("synthetic-hamcp541")
    try:
        with patch.object(compatibility, "rest", new=rest), \
                patch.object(compatibility, "ws_command", new=rest.ws):
            return json.loads(await call()), rest
    finally:
        end_request(token)


def rest_paths(rest):
    return [str(call.args[1]) for call in rest.await_args_list]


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
        # The bulk reply's metadata rows are part of bulk_read.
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
            "attribute_keys_filter", "bulk_read", "fields_filter", "timezone_metadata",
        ])
        self.assertEqual(PAIR_2_GAPS, [
            STORAGE_ID_ECHO, "config_hash", "entity_row", LOADED_WHEN_NOT_STORED, "references",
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
        zone = delegated["data"]["metadata"]["home_assistant_timezone"]
        reply, rest = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                   core=self.SINGLE["data"], time_zone=zone)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(rest_paths(rest), ["/states/light.synthetic_lamp", "/config"])
        for path, (native_path, status) in STATE_SINGLE.items():
            with self.subTest(path=path):
                if status == PARITY:
                    self.assertEqual(at(reply, native_path), at(delegated["data"], path))
        # Native data serves the parity rows and the named native-only fields, nothing else.
        parity_data = {native_path for native_path, status in STATE_SINGLE.values()
                       if status == PARITY and native_path.startswith("data.")}
        self.assertEqual(leaves(reply["data"], "data"), parity_data | NATIVE_ONLY_SINGLE)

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

    async def test_per_record_local_time_is_served_as_a_copy_in_any_zone(self):
        # ha-mcp 9.2.0 converts per-record timestamps to Home Assistant's local
        # time in place (response_helpers._wrap_with_timezone) and says so in
        # the note. Native keeps Core's UTC value and serves the same local
        # value as ``<key>_local``, off a non-UTC zone too.
        delegated = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        self.assertIn("converted to", delegated["data"]["metadata"]["note"])
        self.assertIn("last_changed", delegated["data"]["metadata"]["note"])
        core = deepcopy(self.SINGLE["data"])
        core["last_changed"] = "2026-11-01T12:00:00.123456+00:00"
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                core=core, time_zone="Etc/GMT-3")
        self.assertEqual(reply["data"]["last_changed"], core["last_changed"])
        self.assertEqual(reply["data"]["last_changed_local"], "2026-11-01T15:00:00.123456+03:00")
        self.assertEqual(reply["data"]["last_changed_local"],
                         datetime_local(core["last_changed"], "Etc/GMT-3"))
        self.assertEqual(reply["metadata"]["home_assistant_timezone"], "Etc/GMT-3")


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
        # The same input the delegated fixture was captured with: the entity_id.
        arguments, structured = self.fixture("row_1_automation")
        delegated, _ = await self.delegated()
        reply, rest = await native(lambda: compatibility.get_automation_config(arguments["identifier"]),
                                   ws=structured["config"], core=structured["config"])
        self.assertTrue(reply["success"], reply)
        rest.ws.assert_awaited_once_with({"type": "automation/config", "entity_id": arguments["identifier"]})
        self.assertEqual(rest_paths(rest), ["/config/automation/config/" + structured["config"]["id"]])
        for path, (native_path, status) in AUTOMATION.items():
            with self.subTest(path=path):
                if status == PARITY:
                    self.assertEqual(at(reply, native_path), at(delegated["data"], path))
        # The native-only fields: no delegated field carries them.
        for path in NATIVE_ONLY_AUTOMATION:
            self.assertFalse(has(delegated["data"], path.rsplit(".", 1)[-1]), path)
        self.assertEqual(reply["metadata"]["config_source"], "stored")
        # By storage id the body is the same stored document.
        stored, rest = await native(lambda: compatibility.get_automation_config(structured["config"]["id"]),
                                    core=structured["config"])
        rest.assert_awaited_once()
        self.assertEqual(stored["data"], delegated["data"]["config"])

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

    async def test_both_identifier_forms_are_parity(self):
        _, structured = await self.delegated()
        by_storage_id, rest = await native(lambda: compatibility.get_automation_config("synthetic_matrix"),
                                           core=structured["config"])
        self.assertTrue(by_storage_id["success"], by_storage_id)
        self.assertEqual(rest_paths(rest), ["/config/automation/config/synthetic_matrix"])
        rest.ws.assert_not_awaited()
        by_entity_id, rest = await native(lambda: compatibility.get_automation_config("automation.synthetic_matrix"),
                                          ws=structured["config"], core=structured["config"])
        self.assertTrue(by_entity_id["success"], by_entity_id)
        rest.ws.assert_awaited_once_with({"type": "automation/config", "entity_id": "automation.synthetic_matrix"})
        # Then the stored body under the id the loaded config carries.
        self.assertEqual(rest_paths(rest), ["/config/automation/config/" + structured["config"]["id"]])
        self.assertEqual(by_entity_id["data"], by_storage_id["data"])
        self.assertEqual(AUTOMATION_INPUTS[("identifier", "storage_id")], PARITY)
        self.assertEqual(AUTOMATION_INPUTS[("identifier", "entity_id")], PARITY)

    async def test_storage_id_echo_gap(self):
        # ha-mcp 9.2.0 resolves a storage id to its entity_id for automation_id
        # (tools_config_automations: ``target.entity_id or entity_id``). Native
        # echoes the identifier passed; the storage id to entity_id lookup is
        # out of scope.
        self.assertIn(STORAGE_ID_ECHO, PAIR_2_GAPS)
        _, structured = await self.delegated()
        reply, _ = await native(lambda: compatibility.get_automation_config("synthetic_matrix"),
                                core=structured["config"])
        self.assertEqual(reply["metadata"]["automation_id"], "synthetic_matrix")

    async def test_a_blueprint_automation_by_entity_id_is_parity(self):
        # ha-mcp 9.2.0 always returns the REST stored body, which keeps
        # use_blueprint. Core 2026.11.3's automation/config WebSocket reply is
        # the loaded raw_config: for a blueprint automation, the substituted
        # blueprint without use_blueprint (automation/config.py,
        # blueprint/models.py async_substitute). Native by entity_id then
        # reads the stored body under the loaded id and returns it (Q27 b).
        stored = {"id": "synthetic_blueprint", "alias": "Synthetic blueprint instance",
                  "use_blueprint": {"path": "synthetic/motion.yaml", "input": {"target": "light.synthetic"}}}
        expanded = {"id": "synthetic_blueprint", "alias": "Synthetic blueprint instance", "mode": "single",
                    "triggers": [], "conditions": [],
                    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.synthetic"}}]}
        by_entity_id, rest = await native(
            lambda: compatibility.get_automation_config("automation.synthetic_blueprint"), ws=expanded, core=stored)
        by_storage_id, _ = await native(
            lambda: compatibility.get_automation_config("synthetic_blueprint"), core=stored)
        self.assertEqual(rest_paths(rest), ["/config/automation/config/synthetic_blueprint"])
        self.assertEqual(by_entity_id["data"], stored)
        self.assertEqual(by_entity_id["data"], by_storage_id["data"])
        self.assertEqual(by_entity_id["metadata"]["config_source"], "stored")

    async def test_loaded_config_when_nothing_is_stored_gap(self):
        # ha-mcp 9.2.0 resolves the entity_id to its config id and raises
        # automation not found when nothing is stored there
        # (_get_automation_config_internal, _read_stored returns None on 404).
        # Native returns the config Home Assistant loaded instead: a YAML
        # automation is served, and a blueprint automation comes back expanded.
        self.assertIn(LOADED_WHEN_NOT_STORED, PAIR_2_GAPS)
        expanded = {"id": "synthetic_blueprint", "alias": "Synthetic blueprint instance", "mode": "single",
                    "triggers": [], "conditions": [], "actions": []}
        reply, rest = await native(
            lambda: compatibility.get_automation_config("automation.synthetic_blueprint"),
            ws=expanded, error=AutomationNotFoundError())
        self.assertTrue(reply["success"], reply)
        self.assertEqual(rest_paths(rest), ["/config/automation/config/synthetic_blueprint"])
        self.assertEqual(reply["data"], expanded)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        yaml = {"alias": "Synthetic YAML automation", "triggers": [], "conditions": [], "actions": []}
        reply, rest = await native(lambda: compatibility.get_automation_config("automation.synthetic_yaml"), ws=yaml)
        self.assertTrue(reply["success"], reply)
        rest.assert_not_awaited()
        self.assertEqual(reply["data"], yaml)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")

    async def test_missing_automation_error_is_parity(self):
        entry = self.fixtures["errors"]["row_1_missing_automation"]
        delegated = await self.call(entry["tool"], entry["arguments"], cfg.error(entry["error"]))
        self.assertEqual(delegated["error_code"], "automation_not_found")
        # The same entity_id input, through Core's WebSocket not-found.
        reply, _ = await native(
            lambda: compatibility.get_automation_config(entry["arguments"]["identifier"]),
            ws_error=HomeAssistantApiError(details={"method": "WEBSOCKET", "status": 404}))
        self.assertEqual(reply["error_code"], delegated["error_code"])
        self.assertFalse(reply["success"])
        reply, _ = await native(lambda: compatibility.get_automation_config("synthetic_absent"),
                                error=AutomationNotFoundError())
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
