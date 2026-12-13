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
  them;
- ``derived`` (HAMCP-680): the native path carries the whole Core record the
  delegated value is cut from, and DERIVATIONS names the function that cuts
  it, pinned below.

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
``loaded``).

HAMCP-582 (2.14.0 B6) closes the gaps HAMCP-541 named, except ``validation``
(the repairs read stayed a named gap until HAMCP-680, 2.17.0, closed it as
``derived``: native serves the automation's whole validation repair issues at
``metadata.validation``, ``[]`` when there is none, where ha-mcp serves the
first issue's status and error, null when there is none). ``get_entity`` takes a list of up to 100
ids and the ``fields`` and ``attribute_keys`` filters. ``get_automation_config``
serves ``config_hash`` (only over a stored body the reply does not redact),
the entity registry row, the category in metadata (not in Core's document),
the references from Engineering's dependency extraction and Core's
search/related items, and resolves a storage id to its entity_id. The entity
row, category, related items and that resolution are read under the tool's own
Core lease; when it is not admitted the config is still served and
``metadata.enrichment_notes`` says ``enrichment_not_admitted``. CLOSED says how
each named gap closed.

A fourth status, ``equivalent``, is defined in EQUIVALENT_MEANS: the timestamp
``note`` and ``timestamp_format`` say the same thing in other words, because
native keeps Core's UTC values and adds local copies where ha-mcp converts in
place. An equivalent row must carry the field on both sides.

ALL_MISSING is an error-path difference, not an accepted field: a list where
every id is missing succeeds empty in ha-mcp and fails ``entity_not_found`` in
native, naming the ids.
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

PARITY, GAP, ACCEPTED, EQUIVALENT, DERIVED = "parity", "gap", "accepted", "equivalent", "derived"
# HAMCP-582: the one-sentence meaning of ``equivalent``; the PR body carries
# the same sentence.
EQUIVALENT_MEANS = (
    "equivalent: the native reply carries the same field at the same path with "
    "the same information, and only the wording differs."
)
COUNTS = ("fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced")
OPEN = {"attributes", "data.attributes", "data.states", "config", "entity.categories"}
TIMESTAMP_KEYS = ("last_changed", "last_reported", "last_updated")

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
    # HAMCP-582: native says what it serves (UTC plus a local copy), ha-mcp
    # what it serves (converted in place).
    "metadata.note": ("metadata.note", EQUIVALENT),
    "metadata.timestamp_format": ("metadata.timestamp_format", EQUIVALENT),
    **{count: (None, ACCEPTED) for count in COUNTS},
}
# Pair 1, a list of entities (HAMCP-582: up to 50 ids, D43: up to 100). ``data.states`` is
# compared per record, the way the single rows map the timestamps.
STATE_BULK = {
    "data.count": ("data.count", PARITY),
    "data.errors": ("data.errors", PARITY),
    "data.partial": ("data.partial", PARITY),
    "data.states": ("data.states", PARITY),
    "data.success": ("data.success", PARITY),
    "metadata.home_assistant_timezone": ("metadata.home_assistant_timezone", PARITY),
    "metadata.note": ("metadata.note", EQUIVALENT),
    "metadata.timestamp_format": ("metadata.timestamp_format", EQUIVALENT),
    **{count: (None, ACCEPTED) for count in COUNTS},
}
# Native ``data`` fields no delegated field maps to: Core's UTC strings, kept.
NATIVE_ONLY_SINGLE = {"data.last_changed", "data.last_reported", "data.last_updated"}
# Native reply fields no delegated field maps to: which body was returned
# (Q27 b), why a hash is withheld, where the category is served, Core's
# search/related items and what the enrichment left out (HAMCP-582).
NATIVE_ONLY_AUTOMATION = {
    "metadata.config_source", "metadata.config_hash_unavailable_reason", "metadata.category",
    "metadata.related", "metadata.enrichment_notes",
}
# Pair 2: the native reply's ``data`` is the Core document itself.
AUTOMATION = {
    "config": ("data", PARITY),
    "automation_id": ("metadata.automation_id", PARITY),
    "config_hash": ("metadata.config_hash", PARITY),
    "entity.entity_id": ("metadata.entity.entity_id", PARITY),
    "entity.unique_id": ("metadata.entity.unique_id", PARITY),
    "entity.platform": ("metadata.entity.platform", PARITY),
    "entity.categories": ("metadata.entity.categories", PARITY),
    "validation": ("metadata.validation", DERIVED),
    "references.entities": ("metadata.references.entities", PARITY),
    "references.devices": ("metadata.references.devices", PARITY),
    "references.areas": ("metadata.references.areas", PARITY),
    "success": (None, ACCEPTED),
    "action": (None, ACCEPTED),
    **{count: (None, ACCEPTED) for count in COUNTS},
}

# Inputs: (delegated property, form) -> status. A gap is a form native refuses
# or a property native does not have.
STATE_INPUTS = {
    ("entity_id", "string"): PARITY,
    ("entity_id", "array"): PARITY,
    ("fields", "any"): PARITY,
    ("attribute_keys", "any"): PARITY,
}
AUTOMATION_INPUTS = {
    ("identifier", "storage_id"): PARITY,
    ("identifier", "entity_id"): PARITY,
}

# Behaviour differences the reply shape alone does not show. Each is pinned below.
CATEGORY_IN_CONFIG = "registry_category_injected_into_config"
STORAGE_ID_ECHO = "automation_id_resolved_from_a_storage_id"
LOADED_WHEN_NOT_STORED = "loaded_config_served_when_nothing_is_stored"

VERDICT = "NO_GAPS"  # HAMCP-680 closed the last named gap, validation.
PAIR_1_GAPS: list[str] = []
PAIR_2_GAPS: list[str] = []
# Which matrix rows each named gap covers, so the list and the rows agree.
GAP_ROWS: dict[str, list] = {}


def ha_mcp_validation(issues, entity_id):
    """ha-mcp 9.2.0's ``validation`` cut from native's ``metadata.validation``.

    ``repair_validation`` (automation_registry_details.py) serves the first
    ``<entity_id>_validation_failed_*`` issue as ``{status, error}``, the error
    from its translation placeholders, and None when there is none.
    """
    prefix = f"{entity_id}_validation_"
    for issue in issues:
        status = issue["issue_id"].removeprefix(prefix)
        if status.startswith("failed_") and "_validation_" not in status:
            return {"status": status, "error": (issue["translation_placeholders"] or {}).get("error")}
    return None


# HAMCP-680: each derived row and the function that cuts the delegated value
# from the native one, given the automation's entity_id.
DERIVATIONS = {
    ("automation", "validation"): ha_mcp_validation,
}
# HAMCP-582 (2.14.0 B6): how each gap HAMCP-541 named was closed. Each is
# pinned below. Where native differs by Josh's B6 decision the entry says so.
CLOSED = {
    "bulk_read": "parity for a list of up to 100 ids (ha-mcp takes 100; D43: up to 100)",
    "fields_filter": "parity",
    "attribute_keys_filter": "parity",
    "timezone_metadata": "equivalent",
    "config_hash": "parity over a stored body the reply does not redact; otherwise null with "
                   "config_hash_unavailable_reason (B6)",
    "entity_row": "parity at metadata.entity, from config/entity_registry/get_entries",
    "references": "parity at metadata.references, from Engineering's dependency extraction",
    CATEGORY_IN_CONFIG: "served at metadata.category; data stays Core's document (B6)",
    STORAGE_ID_ECHO: "parity: the storage id resolves to its entity_id through the entity registry",
    LOADED_WHEN_NOT_STORED: "native still serves the loaded config with config_source loaded "
                            "where ha-mcp reports not found (B6 features-first)",
    "validation": "derived at metadata.validation: the automation's whole validation repair issues from "
                  "repairs/list_issues, from which ha-mcp's {status, error} is cut (HAMCP-680)",
}
# HAMCP-582: get_entity with a list where every id is missing. This is an
# error-path difference, not an accepted field: ha-mcp succeeds with an empty
# result, native fails entity_not_found and names the ids. It goes to Josh
# with the retirement item.
ALL_MISSING = {
    "delegated": {"success": True, "data": {"count": 0, "errors": [{"entity_id": "light.synthetic_absent"}],
                                             "states": {}, "success": False}},
    "native": {"success": False, "error_code": "entity_not_found",
               "details": {"entity_ids": ["light.synthetic_absent"]}},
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



def setUpModule():
    # HAMCP-730: these reads are retired in 2.17 (D10); their projection code
    # is still in source and stays pinned here (the B12 PR lists it).
    from test_hamcp730_retired_delegated_reads import lift_2_17_retirements_for_module
    lift_2_17_retirements_for_module()

class FakeCore:
    """The Core lease ``get_automation_config``'s enrichment takes (HAMCP-582)."""

    def __init__(self, admit=False):
        self.admit, self.calls = admit, []

    def acquire(self, capabilities):
        self.calls.append(("acquire", capabilities))
        return "synthetic-authority" if self.admit else None

    def consume(self, authority):
        self.calls.append(("consume", authority))
        return "synthetic-commits"

    def revalidate(self, authority, commits):
        return True

    def release(self, authority):
        self.calls.append(("release", authority))

    def finish(self, commits):
        self.calls.append(("finish", commits))


async def native(call, *, core=None, error=None, time_zone="UTC", ws=None, ws_error=None,
                 states=None, frames=None, lease=None):
    """A native read with Core faked; returns the reply and the REST mock.

    REST serves ``core`` (or raises ``error``) on the read route, each record
    of ``states`` on ``/states/<id>`` (a missing id is entity_not_found), and
    ``{"time_zone": time_zone}`` on ``/config``. The WebSocket is ``rest.ws``:
    ``automation/config`` serves ``{"config": ws}`` (or raises ``ws_error``),
    and any other frame its entry in ``frames`` (a coroutine function is awaited
    with the frame). ``lease`` stands in for the
    enrichment's Core lease (by default one that is never admitted).
    """
    async def read(method, path, *args, **kwargs):
        if str(path) == "/config":
            return {"time_zone": time_zone}
        if states is not None and str(path).startswith("/states/"):
            entity_id = str(path)[len("/states/"):]
            if entity_id not in states:
                raise EntityNotFoundError()
            return deepcopy(states[entity_id])
        if error is not None:
            raise error
        return deepcopy(core)

    async def command(payload):
        if payload["type"] == "automation/config" and (ws is not None or ws_error is not None):
            if ws_error is not None:
                raise ws_error
            return {"config": deepcopy(ws)}
        if frames is not None and payload["type"] in frames:
            if callable(frames[payload["type"]]):
                return await frames[payload["type"]](payload)
            return deepcopy(frames[payload["type"]])
        raise AssertionError(f"no WebSocket read expected: {payload}")

    rest = AsyncMock(side_effect=read)
    rest.ws = AsyncMock(side_effect=command)
    _, token = begin_request("synthetic-hamcp541")
    try:
        with patch.object(compatibility, "rest", new=rest), \
                patch.object(compatibility, "ws_command", new=rest.ws), \
                patch.object(compatibility, "CORE_READMISSION", new=lease or FakeCore()):
            return json.loads(await call()), rest
    finally:
        end_request(token)


def local_record(record):
    """A native record as ha-mcp serves it: each timestamp is the local copy."""
    served = {key: value for key, value in record.items() if not key.endswith("_local")}
    served.update({key: record[f"{key}_local"] for key in TIMESTAMP_KEYS if f"{key}_local" in record})
    return served


def rest_paths(rest):
    return [str(call.args[1]) for call in rest.await_args_list]


class MatrixShapeTests(unittest.TestCase):
    """The matrix itself: statuses closed, gap list and rows in agreement."""

    def test_statuses_are_closed(self):
        for table in (STATE_SINGLE, STATE_BULK, AUTOMATION):
            for path, (native_path, status) in table.items():
                self.assertIn(status, (PARITY, EQUIVALENT, DERIVED, GAP, ACCEPTED), path)
                self.assertEqual(native_path is not None, status in (PARITY, EQUIVALENT, DERIVED), path)
                if status == EQUIVALENT:
                    # Same field, same path: only the wording may differ.
                    self.assertEqual(native_path, path, path)
        for table in (STATE_INPUTS, AUTOMATION_INPUTS):
            self.assertLessEqual(set(table.values()), {PARITY, GAP})

    def test_equivalent_is_defined_in_one_sentence(self):
        self.assertTrue(EQUIVALENT_MEANS.startswith(f"{EQUIVALENT}: "))
        self.assertEqual(EQUIVALENT_MEANS.count(". "), 0)
        self.assertTrue(EQUIVALENT_MEANS.endswith("."))
        equivalent = {(name, path) for name, table in (("single", STATE_SINGLE), ("bulk", STATE_BULK))
                      for path, (_, status) in table.items() if status == EQUIVALENT}
        self.assertEqual(equivalent, {(name, f"metadata.{key}") for name in ("single", "bulk")
                                      for key in ("note", "timestamp_format")})
        self.assertNotIn(EQUIVALENT, {status for _, status in AUTOMATION.values()})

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
        self.assertEqual(set(named), gap_rows)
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
        self.assertEqual(VERDICT, "NO_GAPS")
        self.assertEqual(PAIR_1_GAPS, [])
        self.assertEqual(PAIR_2_GAPS, [])

    def test_every_derived_row_has_its_derivation(self):
        derived = {(name, path) for name, table in (("single", STATE_SINGLE), ("bulk", STATE_BULK),
                                                     ("automation", AUTOMATION))
                   for path, (_, status) in table.items() if status == DERIVED}
        self.assertEqual(derived, set(DERIVATIONS))

    def test_every_gap_hamcp541_named_is_closed_or_still_named(self):
        hamcp541 = {
            "bulk_read", "fields_filter", "attribute_keys_filter", "timezone_metadata",
            "config_hash", "entity_row", "validation", "references", CATEGORY_IN_CONFIG,
            STORAGE_ID_ECHO, LOADED_WHEN_NOT_STORED,
        }
        self.assertEqual(set(CLOSED) | set(PAIR_1_GAPS + PAIR_2_GAPS), hamcp541)
        self.assertFalse(set(CLOSED) & set(PAIR_1_GAPS + PAIR_2_GAPS))

    def test_the_all_missing_difference_is_an_error_path_not_an_accepted_field(self):
        self.assertTrue(ALL_MISSING["delegated"]["success"])
        self.assertFalse(ALL_MISSING["delegated"]["data"]["success"])
        self.assertFalse(ALL_MISSING["native"]["success"])
        self.assertEqual(ALL_MISSING["native"]["error_code"], "entity_not_found")


def equivalent_misses(delegated, reply, table):
    """EQUIVALENT rows either side does not carry as a non-empty string."""
    misses = []
    for path, (native_path, status) in table.items():
        if status != EQUIVALENT:
            continue
        for side, value, where in (("delegated", delegated, path), ("native", reply, native_path)):
            if not has(value, where) or type(at(value, where)) is not str or not at(value, where):
                misses.append((side, path))
    return misses


class Pair1StateTests(ent.ParityBase):
    """``ha_get_state`` (9.2.0) against ``get_entity``."""

    version = "9.2.0"
    SINGLE = ent.V92["ha_get_state"]["single"]
    BULK = ent.V92["ha_get_state"]["bulk_partial"]
    BULK_IDS = ["light.synthetic_lamp", "light.synthetic_absent"]

    async def delegated(self, arguments, template):
        result = await self.call("ha_get_state", arguments, ent.wrap(template))
        self.assertTrue(result["success"], result)
        return result

    async def native_bulk(self, ids=None, time_zone="UTC", **kwargs):
        states = {"light.synthetic_lamp": self.BULK["data"]["states"]["light.synthetic_lamp"]}
        return await native(lambda: compatibility.get_entity(ids or self.BULK_IDS, **kwargs),
                            states=states, time_zone=time_zone)

    async def test_single_reply_fields_all_have_a_row(self):
        result = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        self.assertEqual(leaves(result["data"]), set(STATE_SINGLE))

    async def test_bulk_reply_fields_all_have_a_row(self):
        result = await self.delegated({"entity_id": self.BULK_IDS}, self.BULK)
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
        self.assertEqual(equivalent_misses(delegated["data"], reply, STATE_SINGLE), [])
        # Native data serves the parity rows and the named native-only fields, nothing else.
        parity_data = {native_path for native_path, status in STATE_SINGLE.values()
                       if status == PARITY and native_path.startswith("data.")}
        self.assertEqual(leaves(reply["data"], "data"), parity_data | NATIVE_ONLY_SINGLE)

    async def test_bulk_parity_rows_serve_equal_values(self):
        delegated = await self.delegated({"entity_id": self.BULK_IDS}, self.BULK)
        reply, rest = await self.native_bulk(time_zone=delegated["data"]["metadata"]["home_assistant_timezone"])
        self.assertTrue(reply["success"], reply)
        self.assertEqual(rest_paths(rest), [f"/states/{one}" for one in self.BULK_IDS] + ["/config"])
        for path, (native_path, status) in STATE_BULK.items():
            with self.subTest(path=path):
                if status == PARITY and path == "data.states":
                    native_states = {one: local_record(record) for one, record in at(reply, native_path).items()}
                    self.assertEqual(native_states, at(delegated["data"], path))
                elif status == PARITY:
                    self.assertEqual(at(reply, native_path), at(delegated["data"], path))
        self.assertEqual(equivalent_misses(delegated["data"], reply, STATE_BULK), [])
        self.assertEqual(set(reply["data"]), {path.split(".")[1] for path, (_, status) in STATE_BULK.items()
                                              if status == PARITY and path.startswith("data.")})

    async def test_an_equivalent_row_needs_the_field_on_both_sides(self):
        delegated = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                core=self.SINGLE["data"])
        self.assertEqual(equivalent_misses(delegated["data"], reply, STATE_SINGLE), [])
        for key in ("note", "timestamp_format"):
            without = deepcopy(reply)
            del without["metadata"][key]
            self.assertEqual(equivalent_misses(delegated["data"], without, STATE_SINGLE),
                             [("native", f"metadata.{key}")])
            without = deepcopy(delegated["data"])
            del without["metadata"][key]
            self.assertEqual(equivalent_misses(without, reply, STATE_SINGLE),
                             [("delegated", f"metadata.{key}")])

    async def test_input_rows_cover_the_delegated_schema(self):
        tool = self.gateway._registered_tool_registry.snapshot()["ha_get_state"]
        properties = tool.parameters["properties"]
        self.assertEqual(set(properties), {name for name, _ in STATE_INPUTS})
        self.assertEqual(sorted(entry["type"] for entry in properties["entity_id"]["anyOf"]), ["array", "string"])
        own = native_parameters("get_entity")["properties"]
        self.assertEqual(set(own), {"entity_id", "fields", "attribute_keys"})
        self.assertEqual(sorted(entry["type"] for entry in own["entity_id"]["anyOf"]), ["array", "string"])
        for (name, form), status in STATE_INPUTS.items():
            with self.subTest(name=name, form=form):
                forms = {entry.get("type") for entry in own[name].get("anyOf", [own[name]])} if name in own else set()
                self.assertEqual(name in own and (form == "any" or form in forms), status == PARITY)

    async def test_native_refuses_before_any_core_call(self):
        # HAMCP-582: invalid ids, non-string ids, an empty list and more than
        # 100 ids are refused before any read.
        cases = {
            "invalid_id": (["light.synthetic_lamp", "not an entity"], "invalid_request", "invalid_identifier"),
            "non_string_id": (["light.synthetic_lamp", 7], "validation_failure", "not_a_string_list"),
            "empty_list": ([], "validation_failure", "count_out_of_range"),
            "over_100": ([f"light.synthetic_{n}" for n in range(101)], "validation_failure", "count_out_of_range"),
            "invalid_json": ('["light.synthetic_lamp"', "validation_failure", "invalid_json"),
        }
        for name, (entity_ids, code, reason) in cases.items():
            with self.subTest(case=name):
                reply, rest = await native(lambda: compatibility.get_entity(entity_ids),
                                           core=self.SINGLE["data"])
                self.assertFalse(reply["success"])
                self.assertEqual(reply["error_code"], code)
                self.assertEqual(reply["details"]["reason"], reason)
                rest.assert_not_awaited()
        # One hundred ids are read.
        reply, rest = await native(
            lambda: compatibility.get_entity([f"light.synthetic_{n}" for n in range(100)]),
            states={f"light.synthetic_{n}": self.SINGLE["data"] for n in range(100)})
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["data"]["count"], 100)

    async def test_missing_entity_error_is_parity(self):
        delegated = await self.call("ha_get_state", {"entity_id": "light.synthetic_absent"},
                                    ent.error_result("ENTITY_NOT_FOUND"))
        reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_absent"),
                                error=EntityNotFoundError())
        self.assertEqual(delegated["error_code"], "entity_not_found")
        self.assertEqual(reply["error_code"], delegated["error_code"])
        self.assertFalse(reply["success"])

    async def test_every_id_missing_is_the_named_error_path_difference(self):
        # ha-mcp 9.2.0 (_build_bulk_response) succeeds with success false in
        # data and no partial; native fails entity_not_found and names the ids.
        template = deepcopy(self.BULK)
        template["data"].update(success=False, count=0, states={},
                                errors=[{"entity_id": "light.synthetic_absent", "error": "Entity not found"}],
                                error_count=1)
        del template["data"]["partial"]
        delegated = await self.delegated({"entity_id": ["light.synthetic_absent"]}, template)
        self.assertEqual({key: delegated[key] for key in ALL_MISSING["delegated"]} | {
            "data": {key: delegated["data"]["data"][key] for key in ALL_MISSING["delegated"]["data"]}},
            ALL_MISSING["delegated"])
        self.assertNotIn("partial", delegated["data"]["data"])
        reply, rest = await self.native_bulk(["light.synthetic_absent"])
        self.assertEqual({key: reply[key] for key in ("success", "error_code")} | {
            "details": {"entity_ids": reply["details"]["entity_ids"]}}, ALL_MISSING["native"])
        self.assertEqual(rest_paths(rest), ["/states/light.synthetic_absent"])

    async def test_per_record_local_time_is_served_as_a_copy_in_any_zone(self):
        # ha-mcp 9.2.0 converts per-record timestamps to Home Assistant's local
        # time in place (response_helpers._wrap_with_timezone) and says so in
        # the note. Native keeps Core's UTC value and serves the same local
        # value as ``<key>_local``, off a non-UTC zone too, and never says
        # "converted".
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
        for key in TIMESTAMP_KEYS:
            self.assertIn(f"{key}_local", reply["data"])
            self.assertIn(key, reply["metadata"]["note"])
        self.assertIn("Etc/GMT-3", reply["metadata"]["timestamp_format"])
        self.assertIn("Etc/GMT-3", reply["metadata"]["note"])
        self.assertNotIn("convert", reply["metadata"]["note"].lower())

    async def test_an_unreadable_zone_serves_utc_and_says_so(self):
        for time_zone in (None, "Not/AZone"):
            with self.subTest(time_zone=time_zone):
                reply, _ = await native(lambda: compatibility.get_entity("light.synthetic_lamp"),
                                        core=self.SINGLE["data"], time_zone=time_zone)
                self.assertTrue(reply["success"], reply)
                self.assertIsNone(reply["metadata"]["home_assistant_timezone"])
                self.assertFalse([key for key in reply["data"] if key.endswith("_local")])
                self.assertEqual(reply["metadata"]["timestamp_format"], "ISO 8601 (UTC)")
                self.assertIn("could not be read", reply["metadata"]["note"])
                self.assertNotIn("convert", reply["metadata"]["note"].lower())
                delegated = await self.delegated({"entity_id": "light.synthetic_lamp"}, self.SINGLE)
                self.assertEqual(equivalent_misses(delegated["data"], reply, STATE_SINGLE), [])


ENTITY_ROW = {"entity_id": "automation.gateway_fixture", "unique_id": "gateway_fixture",
              "platform": "automation", "categories": {}, "aliases": [], "labels": [], "options": {}}
RELATED = {"entity": ["light.synthetic_lamp"], "area": ["synthetic_area"], "not_modelled": ["x"]}


def enrichment(entry=ENTITY_ROW, related=RELATED, registry=None, issues=()):
    """Core's replies to the enrichment frames, for an admitted lease."""
    frames = {
        "config/entity_registry/get_entries": {entry["entity_id"]: entry},
        "search/related": related,
        "repairs/list_issues": {"issues": list(issues)},  # + HAMCP-680
    }
    if registry is not None:
        frames["config/entity_registry/list"] = registry
    return frames


def frame_types(rest):
    return [call.args[0]["type"] for call in rest.ws.await_args_list]


ENRICHMENT_FRAMES = {"config/entity_registry/get_entries", "search/related", "config/entity_registry/list",
                     "repairs/list_issues"}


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
                                   ws=structured["config"], core=structured["config"],
                                   frames=enrichment(), lease=FakeCore(admit=True))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(frame_types(rest), ["automation/config", "config/entity_registry/get_entries",
                                             "search/related", "repairs/list_issues"])
        self.assertEqual(rest_paths(rest), ["/config/automation/config/" + structured["config"]["id"]])
        for path, (native_path, status) in AUTOMATION.items():
            with self.subTest(path=path):
                if status == PARITY:
                    self.assertEqual(at(reply, native_path), at(delegated["data"], path))
                if status == DERIVED:
                    self.assertEqual(DERIVATIONS[("automation", path)](at(reply, native_path),
                                                                       arguments["identifier"]),
                                     at(delegated["data"], path))
        # The native-only fields: no delegated field carries them.
        for path in NATIVE_ONLY_AUTOMATION:
            self.assertTrue(has(reply, path), path)
            self.assertFalse(has(delegated["data"], path.rsplit(".", 1)[-1]), path)
        self.assertEqual(reply["metadata"]["config_source"], "stored")
        self.assertIsNone(reply["metadata"]["config_hash_unavailable_reason"])
        self.assertEqual(reply["metadata"]["related"], {"area": ["synthetic_area"],
                                                         "entity": ["light.synthetic_lamp"]})
        self.assertEqual(reply["metadata"]["enrichment_notes"], [])
        # By storage id the body and every parity row are the same.
        by_storage_id, rest = await native(
            lambda: compatibility.get_automation_config(structured["config"]["id"]),
            core=structured["config"], lease=FakeCore(admit=True),
            frames=enrichment(registry=[{"entity_id": "automation.gateway_fixture", "platform": "automation",
                                         "unique_id": "gateway_fixture"}]))
        for path, (native_path, status) in AUTOMATION.items():
            with self.subTest(path=path, form="storage_id"):
                if status == PARITY:
                    self.assertEqual(at(by_storage_id, native_path), at(delegated["data"], path))

    async def test_validation_is_derived_from_the_whole_issues(self):
        # HAMCP-680: ha-mcp 9.2.0 serves the first validation issue's status
        # and error (null when none); native serves every validation issue
        # whole, [] when none, and the delegated value is cut from it.
        self.assertIn("validation", CLOSED)
        self.assertEqual([path for path, (_, status) in AUTOMATION.items() if status == GAP], [])
        _, structured = await self.delegated()
        error = "Synthetic validation error: unknown action 'synthetic.missing'"
        issue = {"breaks_in_ha_version": None, "created": "2026-12-09T10:15:00+00:00", "dismissed_version": None,
                 "domain": "automation", "ignored": False, "is_fixable": False, "issue_domain": None,
                 "issue_id": "automation.gateway_fixture_validation_failed_actions", "learn_more_url": None,
                 "severity": "error", "translation_key": "validation_failed_actions",
                 "translation_placeholders": {"entity_id": "automation.gateway_fixture", "error": error,
                                              "name": "Gateway Fixture"}}
        payload = deepcopy(structured)
        payload["validation"] = {"status": "failed_actions", "error": error}
        delegated, _ = await self.delegated(payload)
        # The delegated gateway projection withholds both of its fields.
        self.assertEqual(delegated["data"]["validation"], {})
        self.assertEqual(delegated["data"]["fields_withheld"], 2)
        reply, _ = await native(lambda: compatibility.get_automation_config("automation.gateway_fixture"),
                                ws=structured["config"], core=structured["config"],
                                frames=enrichment(issues=[issue]), lease=FakeCore(admit=True))
        self.assertTrue(reply["success"], reply)
        self.assertEqual(reply["metadata"]["validation"], [issue])
        self.assertEqual(ha_mcp_validation(reply["metadata"]["validation"], "automation.gateway_fixture"),
                         payload["validation"])
        # None: [] natively, null delegated.
        reply, _ = await native(lambda: compatibility.get_automation_config("automation.gateway_fixture"),
                                ws=structured["config"], core=structured["config"],
                                frames=enrichment(), lease=FakeCore(admit=True))
        self.assertEqual(reply["metadata"]["validation"], [])
        self.assertIsNone(structured["validation"])
        # Native data is the Core document: none of the envelope keys appear.
        self.assertEqual(reply["data"], structured["config"])
        self.assertNotIn("validation", reply["data"])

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

    async def test_a_storage_id_resolves_to_its_entity_id(self):
        # ha-mcp 9.2.0 resolves a storage id to its entity_id for automation_id
        # (tools_config_automations: ``target.entity_id or entity_id``). Native
        # finds the one automation registry row whose unique_id is the storage
        # id (HAMCP-582).
        self.assertIn(STORAGE_ID_ECHO, CLOSED)
        _, structured = await self.delegated()
        registry = [
            {"entity_id": "automation.synthetic_matrix", "platform": "automation", "unique_id": "synthetic_matrix"},
            {"entity_id": "automation.synthetic_other", "platform": "automation", "unique_id": "synthetic_other"},
            {"entity_id": "script.synthetic_matrix", "platform": "script", "unique_id": "synthetic_matrix"},
        ]
        entry = dict(ENTITY_ROW, entity_id="automation.synthetic_matrix", unique_id="synthetic_matrix")
        reply, rest = await native(lambda: compatibility.get_automation_config("synthetic_matrix"),
                                   core=structured["config"], lease=FakeCore(admit=True),
                                   frames=enrichment(entry=entry, registry=registry))
        self.assertEqual(reply["metadata"]["automation_id"], "automation.synthetic_matrix")
        self.assertEqual(reply["metadata"]["entity"]["entity_id"], "automation.synthetic_matrix")
        self.assertEqual(frame_types(rest), ["config/entity_registry/list", "config/entity_registry/get_entries",
                                             "search/related", "repairs/list_issues"])
        # Not admitted: the storage id is echoed and the note says why.
        reply, rest = await native(lambda: compatibility.get_automation_config("synthetic_matrix"),
                                   core=structured["config"], frames=enrichment(entry=entry, registry=registry))
        self.assertEqual(reply["metadata"]["automation_id"], "synthetic_matrix")
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted", "entity_not_resolved"])
        rest.ws.assert_not_awaited()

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

    async def test_loaded_config_when_nothing_is_stored_is_served_and_says_so(self):
        # ha-mcp 9.2.0 resolves the entity_id to its config id and raises
        # automation not found when nothing is stored there
        # (_get_automation_config_internal, _read_stored returns None on 404).
        # Native returns the config Home Assistant loaded instead, with
        # config_source loaded and no hash (B6: the loaded fallback is kept and
        # closed as a named difference).
        self.assertIn(LOADED_WHEN_NOT_STORED, CLOSED)
        expanded = {"id": "synthetic_blueprint", "alias": "Synthetic blueprint instance", "mode": "single",
                    "triggers": [], "conditions": [], "actions": []}
        reply, rest = await native(
            lambda: compatibility.get_automation_config("automation.synthetic_blueprint"),
            ws=expanded, error=AutomationNotFoundError())
        self.assertTrue(reply["success"], reply)
        self.assertEqual(rest_paths(rest), ["/config/automation/config/synthetic_blueprint"])
        self.assertEqual(reply["data"], expanded)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        self.assertIsNone(reply["metadata"]["config_hash"])
        self.assertEqual(reply["metadata"]["config_hash_unavailable_reason"], "loaded_config")
        yaml = {"alias": "Synthetic YAML automation", "triggers": [], "conditions": [], "actions": []}
        reply, rest = await native(lambda: compatibility.get_automation_config("automation.synthetic_yaml"), ws=yaml)
        self.assertTrue(reply["success"], reply)
        rest.assert_not_awaited()
        self.assertEqual(reply["data"], yaml)
        self.assertEqual(reply["metadata"]["config_source"], "loaded")
        self.assertIsNone(reply["metadata"]["config_hash"])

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

    async def test_the_category_is_in_metadata_not_in_the_config(self):
        # ha-mcp 9.2.0 adds the registry category to ``config`` after hashing
        # (tools_config_automations: ``config["category"] = cat_id``). B6:
        # native serves it at metadata.category and leaves Core's document as is.
        self.assertIn(CATEGORY_IN_CONFIG, CLOSED)
        _, structured = await self.delegated()
        payload = deepcopy(structured)
        payload["config"]["category"] = "synthetic_category"
        payload["entity"]["categories"] = {"automation": "synthetic_category"}
        delegated, _ = await self.delegated(payload)
        self.assertEqual(delegated["data"]["config"]["category"], "synthetic_category")
        entry = dict(ENTITY_ROW, categories={"automation": "synthetic_category"})
        reply, _ = await native(lambda: compatibility.get_automation_config("automation.gateway_fixture"),
                                ws=structured["config"], core=structured["config"],
                                frames=enrichment(entry=entry), lease=FakeCore(admit=True))
        self.assertEqual(reply["metadata"]["category"], delegated["data"]["config"]["category"])
        self.assertEqual(reply["metadata"]["entity"]["categories"], delegated["data"]["entity"]["categories"])
        self.assertNotIn("category", reply["data"])
        # The hash is over Core's document, which is what ha-mcp hashed before
        # adding the category.
        self.assertEqual(reply["metadata"]["config_hash"], structured["config_hash"])

    async def test_not_admitted_sends_no_enrichment_frame_and_still_succeeds(self):
        _, structured = await self.delegated()
        lease = FakeCore(admit=False)
        reply, rest = await native(lambda: compatibility.get_automation_config("automation.gateway_fixture"),
                                   ws=structured["config"], core=structured["config"],
                                   frames=enrichment(), lease=lease)
        self.assertTrue(reply["success"], reply)
        self.assertFalse(set(frame_types(rest)) & ENRICHMENT_FRAMES)
        self.assertEqual(reply["metadata"]["enrichment_notes"], ["enrichment_not_admitted"])
        for key in ("entity", "category", "related", "validation"):
            self.assertIsNone(reply["metadata"][key], key)
        # Hash and references need no Core read and are still served.
        self.assertEqual(reply["metadata"]["config_hash"], structured["config_hash"])
        self.assertEqual(reply["metadata"]["references"], structured["references"])
        self.assertEqual([call[0] for call in lease.calls], ["acquire"])


if __name__ == "__main__":
    unittest.main()
