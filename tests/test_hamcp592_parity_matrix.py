"""HAMCP-592 Class A pairs A1-A9: the delegated/native field-parity matrices.

Each pair is one ha-mcp 9.2.0 delegated read and the native read that covers
the same Core record:

- A1 ``ha_get_entity`` against ``list_entity_registry(entity_ids=...)``;
- A2 ``ha_get_history`` against ``get_history``;
- A3 ``ha_eval_template`` against ``render_template``;
- A4 ``ha_config_get_script`` against ``get_script_config`` (HAMCP-592 PR-5);
- A5 ``ha_get_automation_traces`` against ``list_automation_traces`` (list
  mode) and ``get_automation_trace(view="full")`` (detail mode);
- A6 ``ha_get_blueprint`` against ``list_blueprints`` and ``get_blueprint``;
- A7 ``ha_list_floors_areas`` against ``list_areas(view="floors")``;
- A8 ``ha_get_device`` against ``list_devices``;
- A9 ``ha_list_services`` against ``list_services``.

The matrices come before any native change or retirement (the same shape as
HAMCP-541's pairs 1-2). They record, on synthetic fixtures, what each delegated
tool serves and where the native tool serves the same thing, and every
assertion is in the form that documents the gap: a later native PR that closes
a gap flips its row to parity and these tests make it prove the value.

An output row is (delegated path under the reply's ``data``) -> (native path
from the native reply's root, ``parity``) or (None, gap name). An input row is
(delegated property, form) -> (native property, ``parity``) or (None, gap
name). Gap names are per pair; ``engineering_envelope`` names the Engineering
reply fields with no Core value behind them (the projection counts,
``success``, notes). HAMCP-541 Q19(c) accepted those for pairs 1-2 only; for
these pairs the acceptance is Josh's decision and they stay gaps here.

Path segments: ``x[]`` every item of a list, ``x{}`` every value of a map,
``x{*}`` every key of a map. Open containers count as one field; a map
named as a map has its key set as one more field. Parity
compares the distinct values at both paths: order and duplicate counts are not
compared (ordering and paging are their own rows). The native tests also prove
the native reply holds the parity targets and the named native-only fields,
nothing else, and that no native-only field serves a gap row's values under
the same key. Synthetic values only; no endpoint is contacted.
"""

from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hass_mcp_engineering_beta"), str(ROOT), str(ROOT / "tests")]

import test_hamcp319_device_projection as dp  # noqa: E402
import test_hamcp319_parity_config as cfg  # noqa: E402
import test_hamcp319_parity_entities as ent  # noqa: E402
import test_hamcp371_blueprint_9_2 as bp  # noqa: E402
import test_hamcp547_statistics_read as s547  # noqa: E402
from test_hamcp541_parity_matrix import FakeCore  # noqa: E402
from tests.support.trace_registry_lease import admitting_lease  # noqa: E402

from ha_mcp_engineering.ha_core_readmission.routes import static_tool_requirements  # noqa: E402
from ha_mcp_engineering.request_context import begin_request, end_request  # noqa: E402
from ha_mcp_engineering.tools import compatibility, registered_tools  # noqa: E402
from ha_mcp_engineering.tools import script_config  # noqa: E402
from ha_mcp_engineering.tools import statistics_read as stats_tool  # noqa: E402
from ha_mcp_engineering.tools.registry import get_registered_server  # noqa: E402

PARITY = "parity"
ENVELOPE = "engineering_envelope"
COUNTS = ("fields_withheld", "fields_dropped_by_policy", "upstream_warnings_replaced")
HISTORY = json.loads(
    (ROOT / "tests/fixtures/ha_mcp_9_2_0/history/responses.json").read_text("utf-8")
)["scenarios"]


def envelope(*paths):
    return {path: (None, ENVELOPE) for path in (*paths, *COUNTS)}


def rows(gap, *paths):
    return {path: (None, gap) for path in paths}


# ----- A1 ha_get_entity / list_entity_registry --------------------------------

ENTITY = "light.synthetic_lamp"
ENTITY_OPEN = {"entity_entry.categories", "entity_entry.options"}
ENTITY_NATIVE_OPEN = {"data.entities[].categories", "data.entities[].options"}
# The registry fields both serve under the same key. B5 (approved sheet):
# native options are a closed allowlist, the rest counted in options_withheld.
ENTITY_FIELDS = (
    "entity_id", "platform", "device_id", "area_id", "disabled_by", "hidden_by", "aliases",
    "categories", "device_class", "icon", "labels", "options", "original_device_class",
    "original_name", "enabled", "hidden", "uses_device_name")
ENTITY_SINGLE = {
    **{f"entity_entry.{key}": (f"data.entities[].{key}", PARITY) for key in ENTITY_FIELDS},
    # Both serve Core's raw name; native's ``name`` falls back to original_name.
    "entity_entry.name": ("data.entities[].registry_name", PARITY),
    "entity_id": ("data.entities[].entity_id", PARITY),
    **envelope("success"),
}
ENTITY_BULK = {
    **{f"entity_entries[].{key}": (f"data.entities[].{key}", PARITY) for key in ENTITY_FIELDS},
    "entity_entries[].name": ("data.entities[].registry_name", PARITY),
    "errors[].entity_id": ("data.errors[].entity_id", PARITY),
    **envelope("success"),
}
ENTITY_BULK_OPEN = {"entity_entries[].categories", "entity_entries[].options"}
ENTITY_NATIVE_ONLY = {
    *(f"data.entities[].{key}" for key in (
        "name", "entity_category", "unique_id", "config_entry_id", "options_withheld", "area",
        "floor", "label_names")),
    "data.count", "data.returned", "data.total", "data.truncated", "data.has_more",
    "data.next_cursor", "data.page_limit_reason",
}
ENTITY_INPUTS = {
    ("entity_id", "string"): ("entity_ids", PARITY),
    ("entity_id", "array"): ("entity_ids", PARITY),
    ("unique_id", "any"): ("unique_id", PARITY),
    ("domain", "any"): ("domain", PARITY),
    ("platform", "any"): ("platform", PARITY),
}

# ----- A2 ha_get_history / get_history ----------------------------------------

HISTORY_OPEN = {"data.entities[].states[].attributes"}
HISTORY_NATIVE_OPEN = HISTORY_OPEN
HISTORY_PAGE = ("count", "has_more", "limit", "next_offset", "offset", "total_count")
# HAMCP-592 A2 (sheet B5: "extend get_history incl. statistics"). ha-mcp's
# metadata note and timestamp_format describe the reply in prose: no Core
# value is behind them, so they are not a data gap.
HISTORY_STATES = {
    **{path: (path, PARITY) for path in (
        "data.entities[].entity_id", "data.entities[].states[].state",
        "data.entities[].states[].attributes", "data.entities[].period.start",
        "data.entities[].period.end", "data.period.start", "data.period.end", "data.source",
        "metadata.home_assistant_timezone",
        *(f"data.entities[].{key}" for key in HISTORY_PAGE),
        *(f"data.query_params.{key}" for key in (
            "limit", "minimal_response", "offset", "order", "significant_changes_only")))},
    # ha-mcp converts each record's times in place; native serves the local
    # value next to Core's UTC one.
    **{f"data.entities[].states[].{key}": (f"data.entities[].states[].{key}_local", PARITY)
       for key in ("last_changed", "last_updated")},
    **rows("guidance_text", "metadata.note", "metadata.timestamp_format"),
    **envelope("data.success"),
}
HISTORY_STATISTICS = {
    **{path: (path, PARITY) for path in (
        *(f"data.entities[].{key}" for key in (
            *HISTORY_PAGE, "entity_id", "period", "statistics[].max", "statistics[].mean",
            "statistics[].min", "statistics[].start", "unit_of_measurement")),
        "data.period_type", "data.query_params.limit", "data.query_params.offset",
        "data.query_params.statistic_types", "data.source", "data.statistic_types",
        "data.time_range.end", "data.time_range.start", "metadata.home_assistant_timezone")},
    **rows("guidance_text", "metadata.note", "metadata.timestamp_format"),
    **envelope("data.success"),
}
# Core's UTC per-record times, which ha-mcp replaces with the local ones.
HISTORY_NATIVE_ONLY = {"data.entities[].states[].last_changed",
                       "data.entities[].states[].last_updated"}
HISTORY_INPUTS = {
    ("entity_ids", "string"): ("entity_id", PARITY),
    ("entity_ids", "array"): ("entity_ids", PARITY),
    ("minimal_response", "any"): ("minimal", PARITY),
    **{(name, "any"): (name, PARITY) for name in (
        "start_time", "end_time", "significant_changes_only", "limit", "offset", "order",
        "fields", "source", "period", "statistic_types")},
}

# ----- A3 ha_eval_template / render_template ----------------------------------

# HAMCP-592 A3 (sheet B5: "REST + envelope, listeners and timeout as accepted
# differences"). HAMCP-646 serves the listeners (Core's WebSocket render), so
# that row is parity; the timeout and the error report stay named gaps.
TEMPLATE = {
    "result": ("data.result", PARITY),
    "template": ("data.template", PARITY),
    "success": ("data.success", PARITY),
    "listeners": ("data.listeners", PARITY),
    **envelope("unavailable_fields"),
}
TEMPLATE_NATIVE_ONLY = set()
TEMPLATE_INPUTS = {
    ("template", "any"): ("template", PARITY),
    # Native fails with Core's error instead of serving it in a success reply.
    ("report_errors", "any"): (None, "error_report"),
    ("timeout", "any"): (None, "timeout"),
}

# ----- A4 ha_config_get_script / get_script_config ----------------------------

# ha-mcp injects the category into the config; native serves Core's document as
# data and the category in metadata (B5, as B6 for automations).
SCRIPT = {
    **{f"config.{key}": (f"data.{key}", PARITY)
       for key in ("alias", "description", "mode", "sequence")},
    "config.category": ("metadata.category", PARITY),
    "config_hash": ("metadata.config_hash", PARITY),
    "script_id": ("metadata.script_id", PARITY),
    **rows("request_echoes", "action"),
    **envelope("success"),
}
SCRIPT_NATIVE_ONLY = set()
SCRIPT_INPUTS = {("script_id", "any"): ("script_id", PARITY)}

# ----- A5 ha_get_automation_traces / the native trace reads -------------------

TRACE_START, TRACE_FINISH = "2026-07-21T12:00:00+00:00", "2026-07-21T12:00:01+00:00"
TRACES_LIST = {
    "traces[].run_id": ("data.traces[].run_id", PARITY),
    "traces[].state": ("data.traces[].state", PARITY),
    # ha-mcp serves the start as one offset string; native rewrites Core's
    # times as UTC "Z" at microsecond precision.
    "traces[].timestamp": (None, "normalized_timestamps"),
    "trace_count": ("data.returned", PARITY),
    # HAMCP-592 B5: native resolves the entity_id through the registry and
    # echoes it; the page fields are native's own.
    "automation_id": ("data.automation_id", PARITY),
    **{key: (f"data.{key}", PARITY) for key in ("total_available", "has_more", "offset", "order")},
    "hint": (None, "guidance_text"),
    **envelope("success"),
}
TRACES_LIST_NATIVE_ONLY = {
    *(f"data.traces[].{key}" for key in (
        "timestamp", "started_at", "finished_at", "script_execution", "last_step", "error",
        "trigger", "not_triggered")),
    "data.source_truncated",
    *(f"data.retention.{key}" for key in (
        "source", "default_stored_traces", "stored_traces_read", "runs_ring_returned",
        "not_triggered_ring_returned", "ring_full", "ring_size_basis", "note")),
}
TRACES_DETAIL = {
    "run_id": ("data.run_id", PARITY),
    "state": ("data.state", PARITY),
    "timestamp.start": ("data.timestamp.start", PARITY),
    "timestamp.finish": ("data.timestamp.finish", PARITY),
    "automation_id": ("metadata.automation_id", PARITY),
    **envelope("success"),
}
TRACES_DETAIL_NATIVE_OPEN = {"data.trace", "data.config", "data.context"}
TRACES_DETAIL_NATIVE_ONLY = {
    *(f"data.{key}" for key in ("script_execution", "last_step", "domain", "item_id")),
    *TRACES_DETAIL_NATIVE_OPEN,
}
# HAMCP-592 B5: ha-mcp also takes a script entity_id here; native serves
# script traces only through list_script_traces and get_script_trace, which
# do not page or select sections, so the automation_id input stays a gap.
TRACES_INPUTS = {
    ("automation_id", "any"): (None, "script_ids"),
    ("run_id", "any"): ("run_id", PARITY),
    ("limit", "any"): ("limit", PARITY),
    ("offset", "any"): ("offset", PARITY),
    ("order", "any"): ("order", PARITY),
    # ha-mcp's detailed adds the trace context (and logbook entries Core's
    # trace/get does not carry): native's full view serves the context.
    ("detailed", "any"): ("view", PARITY),
    ("deduplicate", "any"): ("deduplicate", PARITY),
    ("sections", "any"): ("sections", PARITY),
}

# ----- A6 ha_get_blueprint / list_blueprints and get_blueprint ----------------

BLUEPRINT_LIST = {
    "data.blueprints[].path": ("data{*}", PARITY),
    **{f"data.blueprints[].{key}": (f"data{{}}.metadata.{key}", PARITY)
       for key in ("author", "description", "domain", "source_url")},
    # ha-mcp names a listed blueprint by its file stem; Core's name is metadata.name.
    "data.blueprints[].name": (None, "file_stem_name"),
    "data.count": (None, "list_count"),
    "data.domain": (None, "request_echoes"),
    "success": (None, ENVELOPE),
}
BLUEPRINT_LIST_NATIVE_MAPS = {"data"}
BLUEPRINT_LIST_NATIVE_OPEN = {"data{}.metadata.input"}
BLUEPRINT_LIST_NATIVE_ONLY = {"data{}.metadata.name", "data{}.metadata.input"}
BLUEPRINT_GET_OPEN = {"data.config", "data.inputs"}
# get_blueprint serves the parsed fields under metadata (HAMCP-592, #623).
BLUEPRINT_GET = {
    "data.yaml": ("data", PARITY),
    "data.path": ("metadata.path", PARITY),
    "data.domain": ("metadata.domain", PARITY),
    **{f"data.metadata.{key}": (f"metadata.blueprint_metadata.{key}", PARITY) for key in (
        "author", "description", "domain", "homeassistant", "name", "source_url")},
    "data.inputs": ("metadata.inputs", PARITY),
    "data.config": ("metadata.config", PARITY),
    # ha-mcp's top-level name is the file stem (8.5.0 receipt); native's is blueprint name.
    "data.name": (None, "file_stem_name"),
    "data.used_by": (None, "used_by"),
    "data.yaml_source": (None, "yaml_source"),
    "success": (None, ENVELOPE),
}
BLUEPRINT_GET_NATIVE_ONLY = set()
BLUEPRINT_INPUTS = {
    ("domain", "any"): ("domain", PARITY),
    ("path", "any"): ("path", PARITY),
}

# ----- A7 ha_list_floors_areas / list_areas -----------------------------------

AREAS = {
    **{key: (f"data.{key}", PARITY) for key in (
        "floors[].floor_id", "floors[].level", "floors[].name", "floors[].areas[].area_id",
        "floors[].areas[].name", "floor_count", "area_count", "orphaned_areas",
        "orphaned_count", "unassigned_areas", "unassigned_count")},
    "message": (None, "guidance_text"),
    **envelope("success"),
}
AREAS_NATIVE_ONLY = {
    *(f"data.floors[].{key}" for key in ("aliases", "icon", "created_at", "modified_at")),
    *(f"data.floors[].areas[].{key}" for key in (
        "aliases", "floor_id", "humidity_entity_id", "icon", "labels", "picture",
        "temperature_entity_id", "created_at", "modified_at")),
}
AREAS_INPUTS = {
    ("fields", "any"): ("fields", PARITY),
    ("area_fields", "any"): ("area_fields", PARITY),
}

# ----- A8 ha_get_device / list_devices ----------------------------------------

# HAMCP-592 A8: list_devices serves the device fields, entities, lookup and
# filters (detail_level="full", device_id or entity_id lookups). The delegated
# area_id is the effective area (ha-mcp 9.2.0 ``_get_device_info``), so it
# maps to effective_area_id; the native area_id is Core's direct area.
DEVICE_SINGLE = {
    "device.device_id": ("data.devices[].id", PARITY),
    "device.area_id": ("data.devices[].effective_area_id", PARITY),
    # Both serve name_by_user or else Core's name.
    **{f"device.{key}": (f"data.devices[].{key}", PARITY)
       for key in ("name", "manufacturer", "model", "disabled_by", "config_entries",
                   "connections", "default_name", "hw_version", "identifiers",
                   "integration_sources", "integration_type", "labels", "name_by_user",
                   "serial_number", "sw_version", "via_device_id")},
    "entity_count": ("data.devices[].entity_count", PARITY),
    **{f"{prefix}entities[].{key}": (f"data.devices[].entities[].{key}", PARITY)
       for prefix in ("", "device.") for key in ("entity_id", "name", "platform")},
    **rows("integration_diagnostics", *(f"device.node_diagnostics.{key}" for key in (
        "active_fabric_index", "available", "ip_addresses", "mac_address", "network_name",
        "network_type", "node_type", *(f"active_fabrics[].{field}" for field in (
            "fabric_id", "fabric_index", "fabric_label", "vendor_id", "vendor_name"))))),
    **{key: (f"data.{key}", PARITY) for key in ("queried_by", "queried_entity_id")},
    "success": (None, ENVELOPE),
}
DEVICE_SINGLE_NATIVE_ONLY = {f"data.{key}" for key in (
    "count", "returned", "total", "truncated", "has_more", "next_cursor", "page_limit_reason",
    "errors")} | {"data.devices[].area_id"}
DEVICE_LIST = {
    "devices[].device_id": ("data.devices[].id", PARITY),
    "devices[].area_id": ("data.devices[].effective_area_id", PARITY),
    **{f"devices[].{key}": (f"data.devices[].{key}", PARITY)
       for key in ("name", "manufacturer", "model", "sw_version", "integration_sources",
                   "integration_type", "via_device_id")},
    "count": ("data.count", PARITY),
    "has_more": ("data.has_more", PARITY),
    "total_count": ("data.total", PARITY),
    **rows("integration_diagnostics", "devices[].ieee_address", "devices[].friendly_name",
           "devices[].mqtt_topic_hint", "bridge.device_id", "bridge.ieee_address", "bridge.name"),
    **{key: (f"data.{key}", PARITY)
       for key in ("total_devices", "integration_filter", "filters", "detail_level")},
    **rows("offset_paging", "limit", "offset", "next_offset"),
    "usage_hint": (None, "guidance_text"),
    "success": (None, ENVELOPE),
}
DEVICE_LIST_NATIVE_ONLY = {f"data.{key}" for key in (
    "returned", "truncated", "next_cursor", "page_limit_reason")} | {
    "data.devices[].disabled_by", "data.devices[].area_id"}
DEVICE_INPUTS = {
    **{(key, "any"): (key, PARITY) for key in (
        "device_id", "entity_id", "area_id", "integration", "manufacturer", "detail_level")},
    ("limit", "any"): ("limit", PARITY),
    ("offset", "any"): (None, "offset_paging"),
}

# ----- A9 ha_list_services / list_services ------------------------------------

SERVICES_MAPS = {"services"}
# Delegated rows that are a list of scalars, compared element by element.
ELEMENTS = {"domains"}
# HAMCP-592 A9 (sheet B5: "paging, filters, detail_level; translations as an
# accepted difference").
SERVICES = {
    "domains": ("data.domains[].domain", PARITY),
    # ha-mcp keys a service by "domain.service"; native keys it by the service
    # name under its domain. The same two names either way.
    "services{*}": (None, "qualified_service_keys"),
    "services{}.name": ("data.domains[].services{}.name", PARITY),
    "services{}.description": ("data.domains[].services{}.description", PARITY),
    "count": ("data.returned_service_count", PARITY),
    "total_count": ("data.total_service_count", PARITY),
    "has_more": ("data.has_more", PARITY),
    "filters_applied.domain": ("data.domain_filter", PARITY),
    "filters_applied.query": ("data.query", PARITY),
    **{key: (f"data.{key}", PARITY) for key in ("detail_level", "limit", "offset", "next_offset")},
    **envelope("success", "engineering_notes"),
}
SERVICES_NATIVE_MAPS = {"data.domains[].services"}
# HAMCP-674: translations are applied and reported in ``translations``.
SERVICES_NATIVE_ONLY = {"data.domains[].services{*}", "data.maximum_service_count",
                        "data.truncated", "data.translations.language",
                        "data.translations.status"}
SERVICES_INPUTS = {
    (name, "any"): (name, PARITY)
    for name in ("domain", "query", "detail_level", "fields", "service_fields", "limit", "offset")
}

# ----- The matrix -------------------------------------------------------------

OUTPUTS = {
    "A1": {"single": ENTITY_SINGLE, "bulk": ENTITY_BULK},
    "A2": {"states": HISTORY_STATES, "statistics": HISTORY_STATISTICS},
    "A3": {"template": TEMPLATE},
    "A4": {"script": SCRIPT},
    "A5": {"list": TRACES_LIST, "detail": TRACES_DETAIL},
    "A6": {"list": BLUEPRINT_LIST, "get": BLUEPRINT_GET},
    "A7": {"areas": AREAS},
    "A8": {"single": DEVICE_SINGLE, "list": DEVICE_LIST},
    "A9": {"services": SERVICES},
}
INPUTS = {
    "A1": ENTITY_INPUTS, "A2": HISTORY_INPUTS, "A3": TEMPLATE_INPUTS, "A4": SCRIPT_INPUTS,
    "A5": TRACES_INPUTS, "A6": BLUEPRINT_INPUTS, "A7": AREAS_INPUTS, "A8": DEVICE_INPUTS,
    "A9": SERVICES_INPUTS,
}
DELEGATED = {
    "A1": "ha_get_entity", "A2": "ha_get_history", "A3": "ha_eval_template",
    "A4": "ha_config_get_script", "A5": "ha_get_automation_traces", "A6": "ha_get_blueprint",
    "A7": "ha_list_floors_areas", "A8": "ha_get_device", "A9": "ha_list_services",
}
NATIVE = {
    "A1": ("list_entity_registry",), "A2": ("get_history",), "A3": ("render_template",),
    "A4": ("get_script_config",), "A5": ("list_automation_traces", "get_automation_trace"),
    "A6": ("list_blueprints", "get_blueprint"), "A7": ("list_areas",), "A8": ("list_devices",),
    "A9": ("list_services",),
}

VERDICT = "GAPS"
GAPS = {
    "A1": sorted({ENVELOPE}),
    "A2": sorted({"guidance_text", ENVELOPE}),
    "A3": sorted({"error_report", "timeout", ENVELOPE}),
    "A4": sorted({"request_echoes", ENVELOPE}),
    "A5": sorted({"script_ids", "normalized_timestamps", "guidance_text", ENVELOPE}),
    "A6": sorted({"file_stem_name", "list_count", "request_echoes", "used_by", "yaml_source",
                  ENVELOPE}),
    "A7": sorted({"guidance_text", ENVELOPE}),
    "A8": sorted({"integration_diagnostics", "offset_paging", "guidance_text", ENVELOPE}),
    "A9": sorted({"qualified_service_keys", ENVELOPE}),
}


# ----- Helpers ----------------------------------------------------------------

def leaves(value, prefix="", open_=frozenset(), maps=frozenset()):
    """Paths of a reply's fields; open containers and scalar lists count as one."""
    if prefix in open_:
        return {prefix}
    if isinstance(value, dict) and value:
        if prefix in maps:
            return {prefix + "{*}"}.union(
                *(leaves(child, prefix + "{}", open_, maps) for child in value.values()))
        return set().union(*(leaves(child, f"{prefix}.{key}" if prefix else key, open_, maps)
                             for key, child in value.items()))
    if isinstance(value, list) and value and (
            all(isinstance(item, dict) for item in value)
            or all(isinstance(item, list) and item and all(isinstance(row, dict) for row in item)
                   for item in value)):
        return set().union(*(leaves(item, prefix + "[]", open_, maps) for item in value))
    return {prefix}


SEGMENT = re.compile(r"([^\[\{]*)((?:\[\]|\{\}|\{\*\})*)")


def values(value, path):
    """Every value at a path (see the module docstring for the segments)."""
    current = [value]
    for segment in path.split(".") if path else ():
        key, suffixes = SEGMENT.fullmatch(segment).groups()
        current = [item[key] for item in current] if key else current
        for suffix in re.findall(r"\[\]|\{\}|\{\*\}", suffixes):
            if suffix == "[]":
                current = [child for item in current for child in item]
            elif suffix == "{}":
                current = [child for item in current for child in item.values()]
            else:
                current = [child for item in current for child in item]
    return current


def distinct(items):
    return sorted({json.dumps(item, sort_keys=True) for item in items})


def last_key(path):
    return SEGMENT.fullmatch(path.rsplit(".", 1)[-1]).group(1)


def native_tools():
    return {tool.name: tool for tool in registered_tools(get_registered_server()).values()}


def schema_types(schema):
    if "anyOf" in schema:
        return {entry.get("type") for entry in schema["anyOf"]}
    return {schema.get("type")}


async def native(call, *, rest_map=None, ws_map=None, reader=None):
    """A native read with Core faked; returns the reply and the REST and WS mocks.

    REST serves the first ``rest_map`` value whose key prefixes the path; the
    WebSocket serves ``ws_map[message["type"]]``. Anything else fails the test.
    ``reader`` is the statistics reader get_statistics' service reads through.
    """
    async def read(method, path, *args, **kwargs):
        for prefix, value in (rest_map or {}).items():
            if str(path).startswith(prefix):
                return deepcopy(value)
        raise AssertionError(f"unexpected REST read {path}")

    async def command(message, *args, **kwargs):
        if message["type"] not in (ws_map or {}):
            raise AssertionError(f"unexpected WebSocket read {message}")
        return deepcopy(ws_map[message["type"]])

    rest, ws = AsyncMock(side_effect=read), AsyncMock(side_effect=command)
    telemetry, token = begin_request("synthetic-hamcp592")
    telemetry.caller_id = "synthetic_authenticated_caller"
    telemetry.core_dispatch_authorizer = lambda: True
    make_reader = patch.object(
        stats_tool, "make_reader", side_effect=lambda: reader if reader is not None else
        AssertionError("unexpected statistics read"))
    try:
        with patch.object(compatibility, "rest", new=rest), \
                patch.object(compatibility, "ws_command", new=ws), admitting_lease(), make_reader:
            reply = json.loads(await call())
    finally:
        end_request(token)
    return reply, rest, ws


class Checks:
    """The per-table assertions every pair runs."""

    def assert_rows(self, data, table, open_=frozenset(), maps=frozenset()):
        self.assertEqual(leaves(data, "", open_, maps), set(table))

    def assert_parity(self, data, reply, table, native_only, open_=frozenset(), maps=frozenset()):
        self.assertTrue(reply["success"], reply)
        for path, (native_path, status) in table.items():
            if status == PARITY:
                with self.subTest(path=path):
                    own = f"{path}[]" if path in ELEMENTS else path
                    self.assertEqual(distinct(values(reply, native_path)), distinct(values(data, own)))
        # Native data holds the parity targets and the named native-only fields,
        # nothing else (targets outside data, such as metadata, are compared above).
        targets = {native_path for native_path, status in table.values()
                   if status == PARITY and re.match(r"data(?:$|[.\[{])", native_path)}
        self.assertEqual(leaves(reply["data"], "data", open_, maps), targets | native_only)

    def assert_gaps_not_served(self, data, reply, table, native_only):
        # No native-only field serves a gap row's values under the same key.
        for path, (_, status) in table.items():
            if status == PARITY:
                continue
            for native_path in native_only:
                if last_key(native_path) == last_key(path):
                    with self.subTest(path=path, native=native_path):
                        self.assertNotEqual(distinct(values(reply, native_path)),
                                            distinct(values(data, path)))

    def assert_inputs(self, pair, properties):
        table = INPUTS[pair]
        self.assertEqual(set(properties), {name for name, _ in table})
        own = {}
        for name in NATIVE[pair]:
            own.update(native_tools()[name].parameters["properties"])
        for (name, form), (native_name, status) in table.items():
            with self.subTest(name=name, form=form):
                if form != "any":
                    self.assertIn(form, schema_types(properties[name]))
                if status == PARITY:
                    self.assertIn(native_name, own)


class MatrixShapeTests(unittest.TestCase):
    """The matrix itself: statuses closed, gap lists and rows in agreement."""

    def test_rows_are_parity_with_a_target_or_a_named_gap(self):
        for pair, tables in OUTPUTS.items():
            for name, table in [*tables.items(), ("inputs", INPUTS[pair])]:
                for key, (native_path, status) in table.items():
                    with self.subTest(pair=pair, table=name, key=key):
                        if status == PARITY:
                            self.assertIsInstance(native_path, str)
                        else:
                            self.assertIsNone(native_path)
                            self.assertIn(status, GAPS[pair])

    def test_every_named_gap_has_rows(self):
        for pair, names in GAPS.items():
            used = {status for table in [*OUTPUTS[pair].values(), INPUTS[pair]]
                    for _, status in table.values()}
            self.assertEqual(set(names), used - {PARITY}, pair)

    def test_the_envelope_rows_are_exactly_the_engineering_fields(self):
        expected = {
            "A1": {"success"}, "A2": {"data.success"}, "A3": {"unavailable_fields"},
            "A4": {"success"}, "A5": {"success"}, "A6": {"success"}, "A7": {"success"},
            "A8": {"success"}, "A9": {"success", "engineering_notes"},
        }
        for pair, tables in OUTPUTS.items():
            for name, table in tables.items():
                with self.subTest(pair=pair, table=name):
                    found = {path for path, (_, status) in table.items() if status == ENVELOPE}
                    counted = set(COUNTS) if set(COUNTS) <= set(table) else set()
                    self.assertEqual(found, expected[pair] | counted)

    def test_verdict_is_gaps_with_the_exact_lists(self):
        self.assertEqual(VERDICT, "GAPS")
        self.assertEqual({pair: len(names) for pair, names in GAPS.items()},
                         {"A1": 1, "A2": 2, "A3": 3, "A4": 2, "A5": 4, "A6": 6, "A7": 2,
                          "A8": 4, "A9": 2})
        self.assertEqual(sorted(DELEGATED), sorted(OUTPUTS))
        self.assertEqual(NATIVE["A4"], ("get_script_config",))


# A synthetic get answer whose yaml parses to its own fields. bp._get_answer's
# yaml does not (other modules share it), so the get parity rows use this one.
# Its name is the file stem, as in ha-mcp 8.5.0's get receipt; there is no 9.2.0
# get receipt. The yaml holds no tags: how ha-mcp writes !input in config is
# not verified.
BLUEPRINT_GET_YAML = """blueprint:
  name: Motion-activated Light
  description: hamcp371 synthetic
  domain: automation
  input:
    motion_entity:
      name: Motion Sensor
      selector:
        entity: {}
triggers:
  - trigger: state
    entity_id: binary_sensor.synthetic_motion
"""


def blueprint_get_answer():
    answer = bp._get_answer(True)
    data = answer["data"]
    data.update(name=Path(bp.PATH).stem, yaml=BLUEPRINT_GET_YAML, config={
        "blueprint": {
            "name": "Motion-activated Light", "description": "hamcp371 synthetic",
            "domain": "automation", "input": data["inputs"],
        },
        "triggers": [{"trigger": "state", "entity_id": "binary_sensor.synthetic_motion"}],
    })
    return answer


class DelegatedBase(cfg._Base, Checks):

    async def delegated(self, name, arguments, payload):
        result = await self.call(name, deepcopy(arguments), cfg.ok(payload))
        self.assertTrue(result["success"], result)
        return result["data"]

    def properties(self, name):
        return self.gateway._registered_tool_registry.snapshot()[name].parameters["properties"]


# ----- A1 ---------------------------------------------------------------------

def registry_entry(entity_id, name, original_name):
    """One synthetic config/entity_registry/list row in Core's shape."""
    return {
        "area_id": "synthetic_office", "categories": {}, "config_entry_id": "01SYNTHETICENTRY",
        "created_at": 0.0, "device_id": "synthetic-device-1", "disabled_by": None,
        "entity_category": None, "entity_id": entity_id, "has_entity_name": False,
        "hidden_by": None, "icon": None, "id": f"synthetic-{entity_id}", "labels": [],
        "modified_at": 0.0, "name": name, "options": {}, "original_name": original_name,
        "platform": "synthetic", "translation_key": None, "unique_id": f"unique-{entity_id}",
    }


LAMP = registry_entry(ENTITY, None, "Synthetic Lamp")
# Core's config/entity_registry/get_entries value for the lamp.
LAMP_ENTRY = {**deepcopy(LAMP), "aliases": [], "capabilities": None, "device_class": None,
              "original_device_class": None, "original_icon": None}
ABSENT = "light.synthetic_absent"
# A second entity whose entity_id the first one's is a substring of.
LAMP_2 = registry_entry("light.synthetic_lamp_2", None, "Synthetic Lamp 2")


class A1EntityTests(DelegatedBase):
    """``ha_get_entity`` against ``list_entity_registry(entity_ids=...)``."""

    SINGLE = ent.V92["ha_get_entity"]["single"]
    BULK = ent.V92["ha_get_entity"]["bulk_partial"]

    async def lookup(self, entity_ids, entries):
        return await native(
            lambda: compatibility.list_entity_registry(entity_ids=entity_ids),
            ws_map={"config/entity_registry/get_entries": entries,
                    "config/device_registry/list": [], "config/area_registry/list": AREA_CORE,
                    "config/floor_registry/list": [], "config/label_registry/list": []})

    async def test_single_and_bulk_replies_have_a_row_per_field(self):
        data = await self.delegated("ha_get_entity", {"entity_id": ENTITY}, self.SINGLE)
        self.assert_rows(data, ENTITY_SINGLE, ENTITY_OPEN)
        data = await self.delegated("ha_get_entity", {"entity_id": [ENTITY, ABSENT]}, self.BULK)
        self.assert_rows(data, ENTITY_BULK, ENTITY_BULK_OPEN)

    async def test_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_get_entity", {"entity_id": ENTITY}, self.SINGLE)
        reply, _, ws = await self.lookup([ENTITY], {ENTITY: LAMP_ENTRY})
        self.assertEqual(ws.await_args_list[0].args[0],
                         {"type": "config/entity_registry/get_entries", "entity_ids": [ENTITY]})
        self.assert_parity(data, reply, ENTITY_SINGLE, ENTITY_NATIVE_ONLY | {"data.errors"},
                           ENTITY_NATIVE_OPEN)
        self.assert_gaps_not_served(data, reply, ENTITY_SINGLE, ENTITY_NATIVE_ONLY)

    async def test_bulk_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_get_entity", {"entity_id": [ENTITY, ABSENT]}, self.BULK)
        reply, _, _ = await self.lookup([ENTITY, ABSENT], {ENTITY: LAMP_ENTRY, ABSENT: None})
        self.assert_parity(data, reply, ENTITY_BULK, ENTITY_NATIVE_ONLY | {"data.errors[].reason"},
                           ENTITY_NATIVE_OPEN)
        self.assert_gaps_not_served(data, reply, ENTITY_BULK, ENTITY_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A1", self.properties("ha_get_entity"))


# ----- A2 ---------------------------------------------------------------------

# Core's /history/period answer for the history_attributes scenario, in UTC.
HISTORY_CORE = [[
    {"entity_id": "sensor.synthetic_temperature", "state": "20.0",
     "attributes": {"unit_of_measurement": "°C", "friendly_name": "Synthetic temperature",
                    "device_class": "temperature"},
     "last_changed": "2026-10-19T00:00:00+00:00", "last_updated": "2026-10-19T06:00:00+00:00"},
    {"entity_id": "sensor.synthetic_temperature", "state": "21.5",
     "attributes": {"unit_of_measurement": "°C", "friendly_name": "Synthetic temperature"},
     "last_changed": "2026-10-19T10:30:00+00:00", "last_updated": "2026-10-19T10:30:00+00:00"},
]]


class A2HistoryTests(DelegatedBase):
    """``ha_get_history`` against ``get_history``'s structured reply."""

    async def history(self, scenario):
        entry = HISTORY[scenario]
        return await self.delegated("ha_get_history", entry["arguments"], entry["ha_mcp_9_2_0"])

    async def read(self, **kwargs):
        arguments = {"entity_ids": ["sensor.synthetic_temperature"],
                     "start_time": "2026-10-19T00:00:00Z", "end_time": "2026-10-19T12:00:00Z",
                     **kwargs}
        return await native(lambda: compatibility.get_history(**arguments),
                            rest_map={"/history/period/": HISTORY_CORE,
                                      "/config": {"time_zone": "America/Chicago"}},
                            reader=STATISTICS_READER())

    async def test_state_and_statistics_replies_have_a_row_per_field(self):
        self.assert_rows(await self.history("history_attributes"), HISTORY_STATES, HISTORY_OPEN)
        self.assert_rows(await self.history("statistics_default_types"), HISTORY_STATISTICS)

    async def test_parity_rows_serve_equal_values(self):
        data = await self.history("history_attributes")
        reply, rest, _ = await self.read(minimal=False)
        path = str(rest.await_args_list[0].args[1])
        self.assertIn("filter_entity_id=sensor.synthetic_temperature", path)
        self.assertIn("significant_changes_only=1", path)
        self.assert_parity(data, reply, HISTORY_STATES, HISTORY_NATIVE_ONLY, HISTORY_NATIVE_OPEN)
        self.assert_gaps_not_served(data, reply, HISTORY_STATES, HISTORY_NATIVE_ONLY)

    async def test_statistics_parity_rows_serve_equal_values(self):
        data = await self.history("statistics_default_types")
        reply, rest, _ = await self.read(source="statistics", period="hour")
        self.assertEqual([str(call.args[1]) for call in rest.await_args_list], ["/config"])
        self.assert_parity(data, reply, HISTORY_STATISTICS, set())
        self.assert_gaps_not_served(data, reply, HISTORY_STATISTICS, set())

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A2", self.properties("ha_get_history"))

    async def test_local_times_are_core_instants(self):
        # Native keeps Core's UTC value next to the local one: the same instant.
        reply, _, _ = await self.read(minimal=False)
        for row in values(reply, "data.entities[].states[]"):
            for key in ("last_changed", "last_updated"):
                self.assertEqual(datetime.fromisoformat(row[f"{key}_local"]),
                                 datetime.fromisoformat(row[key]))
                self.assertTrue(row[key].endswith("+00:00"))

    async def test_guidance_text_gap(self):
        # ha-mcp describes its timestamps in prose; native serves the zone alone.
        data = await self.history("history_attributes")
        reply, _, _ = await self.read()
        self.assertEqual(data["metadata"]["timestamp_format"], "ISO 8601 (America/Chicago)")
        self.assertNotIn("timestamp_format", reply["metadata"])
        self.assertNotIn("note", reply["metadata"])


def STATISTICS_READER():
    """The 547 reader over a recorder serving the statistics_default_types rows."""
    recorder = s547.SyntheticRecorder()
    statistic_id = "sensor.synthetic_temperature"
    recorder.metadata = {statistic_id: s547.meta(statistic_id)}
    scenario = HISTORY["statistics_default_types"]["ha_mcp_9_2_0"]["data"]["entities"][0]
    recorder.override[s547.c.ROWS_COMMAND] = {statistic_id: [
        {"start": int(row["start"]), "end": int(row["end"]),
         **{name: row[name] for name in ("mean", "min", "max")}}
        for row in scenario["statistics"]]}
    return s547.native.StatisticsReader(recorder, s547.SyntheticCore(),
                                        known_secrets=(s547.SECRET,))


# ----- A3 ---------------------------------------------------------------------

class A3TemplateTests(DelegatedBase):
    """``ha_eval_template`` against ``render_template``."""

    async def delegated_template(self):
        arguments, structured = self.fixture("row_10_template")
        return arguments, await self.delegated(cfg.TEMPLATE, arguments, structured)

    async def read(self, arguments, rendered, listeners=None):
        # The WebSocket render serves Core's listeners; the fake passes through
        # whatever the delegated reply carried so the two are compared on data.
        ws = type("Ws", (), {"read_template_render": AsyncMock(
            return_value={"result": rendered, "listeners": listeners or {}})})()
        with patch.object(compatibility, "WEBSOCKET_CLIENT", new=ws):
            return await native(lambda: compatibility.render_template(arguments["template"]),
                                rest_map={"/template": rendered})

    async def test_reply_has_a_row_per_field(self):
        _, data = await self.delegated_template()
        self.assert_rows(data, TEMPLATE)

    async def test_parity_rows_serve_equal_values(self):
        arguments, data = await self.delegated_template()
        reply, rest, _ = await self.read(arguments, data["result"], data["listeners"])
        rest.assert_awaited_once()
        self.assertEqual(rest.await_args.args[2], {"template": arguments["template"]})
        self.assert_parity(data, reply, TEMPLATE, TEMPLATE_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, TEMPLATE, TEMPLATE_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A3", self.properties(cfg.TEMPLATE))

    async def test_the_result_is_the_rendered_text(self):
        # Core renders the text "2"; both serve the text, neither parses it.
        arguments, data = await self.delegated_template()
        reply, _, _ = await self.read(arguments, data["result"])
        self.assertEqual((data["result"], reply["data"]["result"]), ("2", "2"))

    async def test_listeners_are_served_from_the_websocket_render(self):
        # HAMCP-646: Core's REST render reports no listeners; its WebSocket
        # render does, and the native read serves them beside the REST text.
        arguments, data = await self.delegated_template()
        self.assertIn("listeners", data)
        reply, _, _ = await self.read(arguments, data["result"], data["listeners"])
        self.assertEqual(reply["data"]["listeners"], data["listeners"])


# ----- A4 ---------------------------------------------------------------------

class A4ScriptTests(DelegatedBase):
    """``ha_config_get_script`` against ``get_script_config`` (HAMCP-592 PR-5)."""

    async def delegated_script(self):
        arguments, structured = self.fixture("row_6_script")
        return arguments, await self.delegated(cfg.SCRIPT, arguments, structured)

    async def read(self, arguments, data):
        # Core's stored body is ha-mcp's config without the category it injects;
        # the category is the script's entity registry row's.
        body = {key: value for key, value in data["config"].items() if key != "category"}
        entity_id = f"script.{arguments['script_id']}"
        row = {"entity_id": entity_id, "unique_id": arguments["script_id"], "platform": "script",
               "categories": {"script": data["config"]["category"]}}
        with patch.object(compatibility, "CORE_READMISSION", new=FakeCore(admit=True)):
            return await native(
                lambda: script_config.get_script_config(arguments["script_id"]),
                rest_map={f"/config/script/config/{arguments['script_id']}": body},
                ws_map={"config/entity_registry/get_entries": {entity_id: row}})

    async def test_reply_has_a_row_per_field(self):
        _, data = await self.delegated_script()
        self.assert_rows(data, SCRIPT)

    async def test_parity_rows_serve_equal_values(self):
        arguments, data = await self.delegated_script()
        reply, rest, ws = await self.read(arguments, data)
        rest.assert_awaited_once()
        ws.assert_awaited_once()
        self.assertEqual(reply["metadata"]["config_source"], "stored")
        self.assert_parity(data, reply, SCRIPT, SCRIPT_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, SCRIPT, SCRIPT_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A4", self.properties(cfg.SCRIPT))

    async def test_the_native_twin_is_registered_read_only(self):
        tool = native_tools()["get_script_config"]
        self.assertIs(tool.annotations.readOnlyHint, True)
        self.assertEqual(set(tool.parameters["properties"]), {"script_id"})

    async def test_request_echoes_gap(self):
        # ha-mcp echoes the action it ran; native has no action input to echo.
        arguments, data = await self.delegated_script()
        self.assertEqual(data["action"], "get")
        reply, _, _ = await self.read(arguments, data)
        self.assertNotIn("action", json.dumps(sorted(reply["metadata"])))
        self.assertNotIn("action", reply["data"])

    async def test_the_gateway_script_reader_still_needs_the_delegated_route(self):
        # HAMCP-592 PR-5 (Q-I): the dependency build now reads stored scripts
        # through get_script_config (test_hamcp592_script_dependency_reader).
        # The gateway's own script reader, no longer wired, still needs the
        # ha_config_get_script route; retiring that route retires the reader.
        self.assertIsNotNone(self.gateway.script_dependency_reader())
        kept = {name: route for name, route in self.gateway._exposed.items()
                if route.entry.upstream_name != cfg.SCRIPT}
        self.assertLess(len(kept), len(self.gateway._exposed))
        with patch.object(self.gateway, "_exposed", kept):
            self.assertIsNone(self.gateway.script_dependency_reader())


# ----- A5 ---------------------------------------------------------------------

STORAGE_ID = "gateway_fixture"
TRACE_CORE_ROW = {
    "run_id": "fixture-trace", "state": "stopped", "script_execution": "finished",
    "timestamp": {"start": TRACE_START, "finish": TRACE_FINISH}, "domain": "automation",
    "item_id": STORAGE_ID, "last_step": "action/0", "error": None, "trigger": "synthetic",
}
TRACE_CORE_DETAIL = {
    **{key: TRACE_CORE_ROW[key] for key in (
        "run_id", "state", "script_execution", "timestamp", "domain", "item_id", "last_step")},
    "trace": {"trigger/0": [{"path": "trigger/0", "timestamp": TRACE_START}]},
    "config": {"id": STORAGE_ID, "alias": "Gateway Fixture"},
    "context": {"id": "01SYNTHETICCONTEXT", "parent_id": None, "user_id": None},
}


class A5TraceTests(DelegatedBase):
    """``ha_get_automation_traces`` against the native trace list and full view."""

    async def traces(self, key):
        arguments, structured = self.fixture(key)
        return arguments, await self.delegated(cfg.TRACES, arguments, structured)

    async def test_list_and_detail_replies_have_a_row_per_field(self):
        self.assert_rows((await self.traces("row_11_traces_list"))[1], TRACES_LIST)
        self.assert_rows((await self.traces("row_11_traces_detail"))[1], TRACES_DETAIL)

    async def test_list_parity_rows_serve_equal_values(self):
        arguments, data = await self.traces("row_11_traces_list")
        reply, _, ws = await native(
            lambda: compatibility.list_automation_traces(arguments["automation_id"], limit=arguments["limit"]),
            ws_map={"config/entity_registry/get_entries": TRACE_REGISTRY, "trace/list": [TRACE_CORE_ROW]})
        self.assertEqual([call.args[0] for call in ws.await_args_list], [
            {"type": "config/entity_registry/get_entries", "entity_ids": [TRACE_ENTITY_ID]},
            {"type": "trace/list", "domain": "automation", "item_id": STORAGE_ID},
        ])
        self.assert_parity(data, reply, TRACES_LIST, TRACES_LIST_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, TRACES_LIST, TRACES_LIST_NATIVE_ONLY)

    async def test_detail_parity_rows_serve_equal_values(self):
        arguments, data = await self.traces("row_11_traces_detail")
        reply, _, ws = await native(
            lambda: compatibility.get_automation_trace(arguments["automation_id"], arguments["run_id"],
                                                       view="full"),
            ws_map={"config/entity_registry/get_entries": TRACE_REGISTRY, "trace/get": TRACE_CORE_DETAIL})
        self.assertEqual(ws.await_args.args[0], {
            "type": "trace/get", "domain": "automation", "item_id": STORAGE_ID,
            "run_id": arguments["run_id"]})
        self.assert_parity(data, reply, TRACES_DETAIL, TRACES_DETAIL_NATIVE_ONLY,
                           TRACES_DETAIL_NATIVE_OPEN)
        self.assert_gaps_not_served(data, reply, TRACES_DETAIL, TRACES_DETAIL_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A5", self.properties(cfg.TRACES))

    async def test_normalized_timestamps_gap(self):
        # The same instants, written differently: ha-mcp passes Core's text through.
        _, data = await self.traces("row_11_traces_list")
        reply, _, _ = await native(lambda: compatibility.list_automation_traces(STORAGE_ID),
                                   ws_map={"trace/list": [TRACE_CORE_ROW]})
        # The list reply carries the start only, as one string.
        delegated = values(data, "traces[].timestamp")
        self.assertEqual(delegated, [TRACE_START])
        for theirs in ("timestamp", "started_at"):
            served = values(reply, f"data.traces[].{theirs}")
            self.assertNotEqual(distinct(served), distinct(delegated))
            self.assertEqual([datetime.fromisoformat(value) for value in served],
                             [datetime.fromisoformat(value) for value in delegated])

    async def test_script_ids_gap(self):
        # ha-mcp takes a script entity_id here too. Native refuses it before
        # any read, and its script trace reads do not page or select sections.
        self.assertIn("script_ids", GAPS["A5"])
        self.assertIn("script", self.properties(cfg.TRACES)["automation_id"]["description"])
        for call in (lambda: compatibility.list_automation_traces("script.gateway_fixture"),
                     lambda: compatibility.get_automation_trace("script.gateway_fixture", "fixture-trace",
                                                                view="full")):
            reply, rest, ws = await native(call)
            self.assertEqual((reply["error_code"], reply["details"]["reason"]),
                             ("invalid_request", "invalid_identifier"))
            rest.assert_not_awaited()
            ws.assert_not_awaited()
        tools = native_tools()
        self.assertEqual(set(tools["list_script_traces"].parameters["properties"]), {"script_id"})
        self.assertNotIn("sections", tools["get_script_trace"].parameters["properties"])


TRACE_ENTITY_ID = "automation.gateway_fixture"
TRACE_REGISTRY = {TRACE_ENTITY_ID: {
    "entity_id": TRACE_ENTITY_ID, "unique_id": STORAGE_ID, "platform": "automation",
    "aliases": [], "labels": [], "categories": {}, "options": {},
}}


def trace_rows(count):
    """``count`` synthetic headers, newest first, a second apart."""
    return [{**TRACE_CORE_ROW, "run_id": f"fixture-{index}",
             "timestamp": {"start": f"2026-07-21T12:00:{59 - index:02d}+00:00",
                           "finish": f"2026-07-21T12:00:{59 - index:02d}+00:00"}}
            for index in range(count)]


class A5TraceClassTests(unittest.IsolatedAsyncioTestCase):
    """HAMCP-592 B5: the trace list pages, the entity_id resolves, the full
    view selects sections and deduplicates; every refusal comes first."""

    async def listed(self, *args, rows=None, registry=None, **kwargs):
        ws_map = {"trace/list": trace_rows(7) if rows is None else rows,
                  "config/entity_registry/list": []}
        if registry is not None:
            ws_map["config/entity_registry/get_entries"] = registry
        reply, _, ws = await native(lambda: compatibility.list_automation_traces(*args, **kwargs),
                                    ws_map=ws_map)
        return reply, ws

    def run_ids(self, reply):
        return [row["run_id"] for row in reply["data"]["traces"]]

    async def test_the_default_page_is_every_stored_run_newest_first(self):
        reply, _ = await self.listed(STORAGE_ID)
        self.assertEqual(self.run_ids(reply), [f"fixture-{index}" for index in range(7)])
        self.assertEqual({key: reply["data"][key] for key in (
            "automation_id", "returned", "total_available", "offset", "order", "has_more")},
            {"automation_id": None, "returned": 7, "total_available": 7, "offset": 0,
             "order": "newest", "has_more": False})

    async def test_limit_offset_and_order_window_the_runs(self):
        reply, _ = await self.listed(STORAGE_ID, limit=3, offset=2)
        self.assertEqual(self.run_ids(reply), ["fixture-2", "fixture-3", "fixture-4"])
        self.assertEqual((reply["data"]["returned"], reply["data"]["total_available"],
                          reply["data"]["has_more"]), (3, 7, True))
        self.assertEqual((reply["data"]["retention"]["runs_ring_returned"],
                          reply["data"]["retention"]["not_triggered_ring_returned"]), (7, 0))
        reply, _ = await self.listed(STORAGE_ID, limit=3, offset=5, order="oldest")
        self.assertEqual(self.run_ids(reply), ["fixture-1", "fixture-0"])
        self.assertEqual((reply["data"]["order"], reply["data"]["has_more"]), ("oldest", False))
        reply, _ = await self.listed(STORAGE_ID, limit=2, offset=0, order="oldest")
        self.assertEqual(self.run_ids(reply), ["fixture-6", "fixture-5"])
        self.assertTrue(reply["data"]["has_more"])
        reply, _ = await self.listed(STORAGE_ID, offset=9)
        self.assertEqual((self.run_ids(reply), reply["data"]["has_more"]), ([], False))
        # The retention counts stay those of every stored run, not the page.
        self.assertEqual(reply["data"]["retention"]["runs_ring_returned"], 7)

    async def test_paging_arguments_are_refused_before_any_read(self):
        for kwargs, field in (({"limit": 0}, "limit"), ({"limit": 101}, "limit"), ({"limit": True}, "limit"),
                              ({"limit": "5"}, "limit"), ({"offset": -1}, "offset"),
                              ({"offset": 1.0}, "offset"), ({"order": "desc"}, "order")):
            with self.subTest(kwargs=kwargs):
                reply, ws = await self.listed(STORAGE_ID, **kwargs)
                self.assertFalse(reply["success"], reply)
                self.assertEqual(reply["details"]["field"], field)
                ws.assert_not_awaited()
        reply, _ = await self.listed(STORAGE_ID, limit=100)
        self.assertTrue(reply["success"], reply)

    async def test_an_entity_id_resolves_through_the_registry(self):
        registry = {TRACE_ENTITY_ID: {**TRACE_REGISTRY[TRACE_ENTITY_ID], "unique_id": "1700000000001"}}
        reply, ws = await self.listed(TRACE_ENTITY_ID, registry=registry)
        self.assertEqual(ws.await_args.args[0]["item_id"], "1700000000001")
        self.assertEqual(reply["data"]["automation_id"], TRACE_ENTITY_ID)
        # Unregistered: the object id, and nothing is echoed.
        reply, ws = await self.listed(TRACE_ENTITY_ID, registry={TRACE_ENTITY_ID: None})
        self.assertEqual(ws.await_args.args[0]["item_id"], STORAGE_ID)
        self.assertIsNone(reply["data"]["automation_id"])
        # A registered entity whose unique_id is not a storage id: the object id.
        bad = {TRACE_ENTITY_ID: {**TRACE_REGISTRY[TRACE_ENTITY_ID], "unique_id": "not/an id"}}
        reply, ws = await self.listed(TRACE_ENTITY_ID, registry=bad)
        self.assertEqual(ws.await_args.args[0]["item_id"], STORAGE_ID)
        self.assertEqual(reply["data"]["automation_id"], TRACE_ENTITY_ID)

    async def test_a_malformed_registry_reply_fails_closed(self):
        for registry in ({}, {TRACE_ENTITY_ID: {"entity_id": "automation.other"}}, ["synthetic"]):
            with self.subTest(registry=registry):
                reply, ws = await self.listed(TRACE_ENTITY_ID, registry=registry)
                self.assertFalse(reply["success"], reply)
                self.assertNotIn("trace/list", [call.args[0]["type"] for call in ws.await_args_list])

    async def test_a_storage_id_is_named_by_one_registry_list_and_nothing_else(self):
        # HAMCP-632: the id is still passed through unchanged (it is the trace
        # store's key); the one extra read only names its automation entity.
        reply, ws = await self.listed(STORAGE_ID)
        self.assertEqual([call.args[0]["type"] for call in ws.await_args_list],
                         ["config/entity_registry/list", "trace/list"])
        self.assertEqual(ws.await_args_list[1].args[0]["item_id"], STORAGE_ID)
        self.assertEqual(reply["data"]["automation_id_unresolved_reason"], "not_in_entity_registry")

    async def test_other_dotted_ids_are_refused_before_any_read(self):
        for value in ("script.gateway_fixture", "automation.Bad", "automation.", "light.x"):
            with self.subTest(value=value):
                reply, ws = await self.listed(value)
                self.assertEqual(reply["details"]["reason"], "invalid_identifier")
                ws.assert_not_awaited()
                reply, rest, ws = await native(
                    lambda: compatibility.get_automation_trace(value, "fixture-trace"))
                self.assertEqual(reply["details"]["reason"], "invalid_identifier")
                ws.assert_not_awaited()

    async def detail(self, automation_id=STORAGE_ID, core=None, **kwargs):
        ws_map = {"trace/get": TRACE_SECTIONED if core is None else core,
                  "config/entity_registry/get_entries": TRACE_REGISTRY}
        reply, _, ws = await native(
            lambda: compatibility.get_automation_trace(automation_id, "fixture-trace", **kwargs),
            ws_map=ws_map)
        return reply, ws

    async def test_the_summary_view_resolves_an_entity_id(self):
        reply, ws = await self.detail(TRACE_ENTITY_ID)
        self.assertTrue(reply["success"], reply)
        self.assertEqual(ws.await_args.args[0]["item_id"], STORAGE_ID)
        self.assertEqual(reply["metadata"]["automation_id"], TRACE_ENTITY_ID)
        reply, _ = await self.detail(STORAGE_ID)
        self.assertNotIn("automation_id", reply["metadata"])

    async def test_sections_keep_the_header_and_the_named_parts(self):
        header = {key: TRACE_SECTIONED[key] for key in (
            "run_id", "state", "script_execution", "timestamp", "domain", "item_id", "last_step",
            "trigger")}
        cases = {
            "trigger": {"trace": {"trigger/0": TRACE_SECTIONED["trace"]["trigger/0"]}},
            "conditions": {"trace": {"condition/0": TRACE_SECTIONED["trace"]["condition/0"]}},
            "actions": {"trace": {path: TRACE_SECTIONED["trace"][path]
                                  for path in ("action/0", "action/1", "sequence/0")}},
            "config": {"config": TRACE_SECTIONED["config"],
                       "blueprint_inputs": TRACE_SECTIONED["blueprint_inputs"]},
            "error": {"error": TRACE_SECTIONED["error"]},
            "context": {"context": TRACE_SECTIONED["context"]},
            "logbook": {},
            " Trigger , CONTEXT": {"trace": {"trigger/0": TRACE_SECTIONED["trace"]["trigger/0"]},
                                   "context": TRACE_SECTIONED["context"]},
        }
        for sections, parts in cases.items():
            with self.subTest(sections=sections):
                reply, _ = await self.detail(view="full", sections=sections)
                self.assertTrue(reply["success"], reply)
                self.assertEqual(reply["data"], {**header, **parts})
                self.assertEqual(reply["metadata"]["sections"],
                                 sorted(part.strip().lower() for part in sections.split(",")))

    async def test_no_sections_and_no_deduplicate_keep_the_whole_trace(self):
        reply, _ = await self.detail(view="full")
        self.assertEqual(reply["data"], TRACE_SECTIONED)
        self.assertFalse({"sections", "deduplicated", "automation_id"} & set(reply["metadata"]))

    async def test_a_value_outside_the_sections_never_reaches_the_reply(self):
        core = deepcopy(TRACE_SECTIONED)
        core["config"]["alias"] = "synthetic-outside-marker"
        reply, _ = await self.detail(core=core, view="full", sections="actions")
        self.assertNotIn("synthetic-outside-marker", json.dumps(reply))

    async def test_deduplicate_drops_repeated_action_variables(self):
        reply, _ = await self.detail(view="full", deduplicate=True)
        trace = reply["data"]["trace"]
        self.assertEqual(trace["action/0"][0]["changed_variables"], {"synthetic": 1})
        self.assertNotIn("changed_variables", trace["action/1"][0])
        self.assertEqual(trace["sequence/0"][0]["changed_variables"], {"synthetic": 2})
        # Trigger and condition steps are not action steps: kept as Core sent them.
        self.assertEqual(trace["trigger/0"], TRACE_SECTIONED["trace"]["trigger/0"])
        self.assertTrue(reply["metadata"]["deduplicated"])
        reply, _ = await self.detail(view="full", deduplicate=True, sections="actions")
        self.assertNotIn("changed_variables", reply["data"]["trace"]["action/1"][0])

    async def test_kept_sections_and_deduplicated_steps_still_pass_the_trace_sanitizer(self):
        # Cursor #618 R1-H1: the cut runs before sanitize_trace_detail, never
        # instead of it. A known secret in a kept part is withheld and marks
        # the read partial; one only in a part left out never arrives. The
        # second plant uses a plain key and value, which the credential screen
        # does not catch, so only the known-secret match can withhold it.
        for key, secret in (("synthetic_token", "synthetic-known-secret-618-r1"),
                            ("synthetic_note", "lanternorchid618")):
            planted_actions = deepcopy(TRACE_SECTIONED)
            planted_actions["trace"]["action/0"][0]["changed_variables"] = {key: secret}
            planted_both = deepcopy(TRACE_SECTIONED)
            for path in ("action/0", "action/1"):
                planted_both["trace"][path][0]["changed_variables"] = {key: secret}
            planted_config = deepcopy(TRACE_SECTIONED)
            planted_config["config"]["description"] = secret
            cases = (
                (planted_actions, {"sections": "actions"}, "partial"),
                (planted_both, {"deduplicate": True}, "partial"),
                (planted_both, {"deduplicate": True, "sections": "actions"}, "partial"),
                (planted_config, {"sections": "actions"}, "complete"),
            )
            for core, kwargs, completeness in cases:
                with self.subTest(key=key, kwargs=kwargs, completeness=completeness):
                    with patch.object(compatibility, "ACCESS_SECRET", secret):
                        reply, _ = await self.detail(core=core, view="full", **kwargs)
                    self.assertTrue(reply["success"], reply)
                    self.assertNotIn(secret, json.dumps(reply))
                    self.assertEqual(reply["metadata"]["completeness"], completeness)
                    if kwargs.get("deduplicate"):
                        # The kept copy is withheld; the repeat is left out.
                        trace = reply["data"]["trace"]
                        self.assertIn("changed_variables", trace["action/0"][0])
                        self.assertNotIn("changed_variables", trace["action/1"][0])

    async def test_section_and_deduplicate_arguments_are_refused_before_any_read(self):
        for kwargs, field, reason in (
                ({"view": "full", "sections": "steps"}, "sections", "not_a_section"),
                ({"view": "full", "sections": "trigger,"}, "sections", "not_a_section"),
                ({"view": "full", "sections": "x" * 257}, "sections", "not_a_section_list"),
                ({"view": "full", "sections": ["trigger"]}, "sections", "not_a_section_list"),
                ({"view": "full", "deduplicate": "yes"}, "deduplicate", "not_a_boolean"),
                ({"sections": "trigger"}, "sections", "not_allowed_with_summary_view"),
                ({"deduplicate": True}, "deduplicate", "not_allowed_with_summary_view")):
            with self.subTest(kwargs=kwargs):
                reply, ws = await self.detail(TRACE_ENTITY_ID, **kwargs)
                self.assertFalse(reply["success"], reply)
                self.assertEqual((reply["details"]["field"], reply["details"]["reason"]), (field, reason))
                ws.assert_not_awaited()

    def test_the_entity_form_holds_the_websocket_read(self):
        for tool in ("list_automation_traces", "get_automation_trace"):
            with self.subTest(tool=tool):
                by_entity = static_tool_requirements(tool, {"automation_id": TRACE_ENTITY_ID})
                by_storage = static_tool_requirements(tool, {"automation_id": STORAGE_ID})
                self.assertEqual(by_storage, ("core.automation_trace_read",))
                self.assertEqual(by_entity, ("core.automation_trace_read", "core.basic_websocket_read"))
                self.assertEqual(static_tool_requirements(tool, {"automation_id": "script.x"}), by_entity)
                self.assertEqual(static_tool_requirements(tool, None), by_storage)


TRACE_SECTIONED = {
    **{key: TRACE_CORE_ROW[key] for key in (
        "run_id", "state", "script_execution", "timestamp", "domain", "item_id", "last_step",
        "trigger")},
    "error": "synthetic failure",
    "trace": {
        "trigger/0": [{"path": "trigger/0", "timestamp": TRACE_START, "changed_variables": {"synthetic": 1}}],
        "condition/0": [{"path": "condition/0", "timestamp": TRACE_START, "result": {"result": True}}],
        "action/0": [{"path": "action/0", "timestamp": TRACE_START, "changed_variables": {"synthetic": 1}}],
        "action/1": [{"path": "action/1", "timestamp": TRACE_START, "changed_variables": {"synthetic": 1}}],
        "sequence/0": [{"path": "sequence/0", "timestamp": TRACE_START, "changed_variables": {"synthetic": 2}}],
    },
    "config": {"id": STORAGE_ID, "alias": "Gateway Fixture"},
    "blueprint_inputs": None,
    "context": {"id": "01SYNTHETICCONTEXT", "parent_id": None, "user_id": None},
}


# ----- A6 ---------------------------------------------------------------------

def blueprint_core(listed):
    """Core's blueprint/list answer behind the 9.2.0 receipt: metadata carries the name."""
    names = {"motion_light": "Motion-activated Light", "notify_leaving_zone": "Zone Notification"}
    return {row["path"]: {"metadata": {
        "name": names[row["name"]], "description": row["description"], "domain": row["domain"],
        "author": row["author"], "source_url": row["source_url"], "input": {"synthetic": {}},
    }} for row in listed}


class A6BlueprintTests(DelegatedBase):
    """``ha_get_blueprint`` against ``list_blueprints`` and ``get_blueprint``."""

    LISTED = bp._receipts()["B"][1]

    async def test_list_and_get_replies_have_a_row_per_field(self):
        self.assert_rows(await self.delegated("ha_get_blueprint", bp.LIST_ARGS, self.LISTED),
                         BLUEPRINT_LIST)
        self.assert_rows(await self.delegated("ha_get_blueprint", bp.GET_ARGS, bp._get_answer(True)),
                         BLUEPRINT_GET, BLUEPRINT_GET_OPEN)

    async def test_list_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_get_blueprint", bp.LIST_ARGS, self.LISTED)
        core = blueprint_core(data["data"]["blueprints"])
        reply, _, ws = await native(lambda: compatibility.list_blueprints("automation"),
                                    ws_map={"blueprint/list": core})
        ws.assert_awaited_once_with({"type": "blueprint/list", "domain": "automation"})
        self.assert_parity(data, reply, BLUEPRINT_LIST, BLUEPRINT_LIST_NATIVE_ONLY,
                           BLUEPRINT_LIST_NATIVE_OPEN, BLUEPRINT_LIST_NATIVE_MAPS)
        self.assert_gaps_not_served(data, reply, BLUEPRINT_LIST, BLUEPRINT_LIST_NATIVE_ONLY)

    async def test_get_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_get_blueprint", bp.GET_ARGS, blueprint_get_answer())
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as base:
            target = Path(base, "automation", bp.PATH)
            target.parent.mkdir(parents=True)
            target.write_text(data["data"]["yaml"], encoding="utf-8")
            with patch.object(compatibility, "BLUEPRINT_BASES", [base]):
                reply, rest, ws = await native(lambda: compatibility.get_blueprint(bp.PATH, "automation"))
        rest.assert_not_awaited()
        ws.assert_not_awaited()
        self.assert_parity(data, reply, BLUEPRINT_GET, BLUEPRINT_GET_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, BLUEPRINT_GET, BLUEPRINT_GET_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A6", self.properties("ha_get_blueprint"))

    async def test_file_stem_name_gap(self):
        # ha-mcp lists a blueprint under its file stem: Core's blueprint
        # metadata has the name, and ha-mcp reads a top-level name instead.
        data = await self.delegated("ha_get_blueprint", bp.LIST_ARGS, self.LISTED)
        core = blueprint_core(data["data"]["blueprints"])
        for row in data["data"]["blueprints"]:
            self.assertEqual(row["name"], Path(row["path"]).stem)
            self.assertNotEqual(core[row["path"]]["metadata"]["name"], row["name"])


# ----- A7 ---------------------------------------------------------------------

AREA_CORE = [{
    "aliases": [], "area_id": "synthetic_office", "floor_id": "synthetic_ground",
    "humidity_entity_id": None, "icon": None, "labels": [], "name": "Synthetic Office",
    "picture": None, "temperature_entity_id": None, "created_at": 0.0, "modified_at": 0.0,
}]


FLOOR_CORE = [{
    "aliases": [], "created_at": 0.0, "floor_id": "synthetic_ground", "icon": None, "level": 0,
    "modified_at": 0.0, "name": "Synthetic Ground",
}]


def types_of(ws):
    return [call.args[0]["type"] for call in ws.await_args_list]


class A7AreaTests(DelegatedBase):
    """``ha_list_floors_areas`` against ``list_areas``."""

    ALL = ent.V92["ha_list_floors_areas"]["all"]

    async def test_reply_has_a_row_per_field(self):
        self.assert_rows(await self.delegated("ha_list_floors_areas", {}, self.ALL), AREAS)

    async def test_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_list_floors_areas", {}, self.ALL)
        reply, _, ws = await native(lambda: compatibility.list_areas(view="floors"),
                                    ws_map={"config/area_registry/list": AREA_CORE,
                                            "config/floor_registry/list": FLOOR_CORE})
        self.assertEqual(types_of(ws), ["config/area_registry/list", "config/floor_registry/list"])
        self.assert_parity(data, reply, AREAS, AREAS_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, AREAS, AREAS_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A7", self.properties("ha_list_floors_areas"))

    async def test_guidance_text_gap(self):
        # ha-mcp adds a sentence restating the counts; native serves the counts.
        data = await self.delegated("ha_list_floors_areas", {}, self.ALL)
        reply, _, _ = await native(lambda: compatibility.list_areas(view="floors"),
                                   ws_map={"config/area_registry/list": AREA_CORE,
                                           "config/floor_registry/list": FLOOR_CORE})
        self.assertIn("Found 1 floor(s)", data["message"])
        self.assertNotIn("message", reply["data"])


# ----- A8 ---------------------------------------------------------------------

def device_core(row, name_by_user=None, identifiers=()):
    """One synthetic config/device_registry/list row in Core's shape."""
    return {
        "area_id": row["area_id"],
        "config_entries": row.get("config_entries", ["01SYNTHETICENTRY"]),
        "configuration_url": None, "connections": row.get("connections", []),
        "created_at": 0.0, "disabled_by": None, "entry_type": None,
        "hw_version": row.get("hw_version"), "id": row["device_id"],
        "identifiers": row.get("identifiers", [list(pair) for pair in identifiers]),
        "labels": row.get("labels", []),
        "manufacturer": row["manufacturer"], "model": row["model"], "model_id": None,
        "modified_at": 0.0, "name": row["name"], "name_by_user": name_by_user,
        "primary_config_entry": "01SYNTHETICENTRY", "serial_number": row.get("serial_number"),
        "sw_version": row.get("sw_version"), "via_device_id": row.get("via_device_id"),
    }


class A8DeviceTests(unittest.IsolatedAsyncioTestCase, Checks):
    """``ha_get_device`` against ``list_devices``."""

    async def asyncSetUp(self):
        self.harness = await dp.Harness(None, "9.2.0").start()

    async def delegated(self, arguments, key):
        result, _ = await self.harness.call(arguments, dp.ok(dp.FIXTURE[key]))
        self.assertTrue(result["success"], result)
        return result["data"]

    async def single(self):
        return await self.delegated({"device_id": "synthetic-matter-wifi"}, "single_matter_wifi")

    async def test_single_and_list_replies_have_a_row_per_field(self):
        self.assert_rows(await self.single(), DEVICE_SINGLE)
        self.assert_rows(await self.delegated({"integration": "zigbee2mqtt"}, "list_z2m"), DEVICE_LIST)

    async def test_single_parity_rows_serve_equal_values(self):
        data = await self.single()
        other = {"device_id": "synthetic-other", "name": "Synthetic hallway sensor",
                 "manufacturer": "Other", "model": "H1", "area_id": None}
        core = [device_core(data["device"]), device_core(other)]
        entities = [
            {"entity_id": entity["entity_id"], "device_id": data["device"]["device_id"],
             "name": None, "original_name": entity["name"], "platform": entity["platform"]}
            for entity in data["entities"]
        ] + [{"entity_id": "sensor.synthetic_hallway", "device_id": "synthetic-other",
              "name": None, "original_name": "Hallway", "platform": "synthetic"}]
        reply, _, _ = await native(
            lambda: compatibility.list_devices(device_id=data["device"]["device_id"]),
            ws_map={"config/device_registry/list": core,
                    "config/entity_registry/list": entities})
        self.assert_parity(data, reply, DEVICE_SINGLE, DEVICE_SINGLE_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, DEVICE_SINGLE, DEVICE_SINGLE_NATIVE_ONLY)

    async def test_list_parity_rows_serve_equal_values(self):
        data = await self.delegated({"integration": "zigbee2mqtt"}, "list_z2m")
        core = [device_core(row, identifiers=[("mqtt", f"zigbee2mqtt_{row['ieee_address']}")])
                for row in data["devices"]]
        # Core devices the integration filter leaves out; total_devices counts them.
        core += [device_core({"device_id": f"synthetic-filler-{index}", "name": "Filler",
                              "manufacturer": "Synthetic", "model": "F1", "area_id": None},
                             identifiers=identifiers)
                 for index, identifiers in enumerate((
                     [("zha", "00:11:22:33:44:55:66:77")], [("mqtt", "synthetic_node")],
                     [("zwave_js", "1234-5")], [("hue", "synthetic")], []))]
        reply, _, _ = await native(lambda: compatibility.list_devices(integration="zigbee2mqtt"),
                                   ws_map={"config/device_registry/list": core})
        self.assert_parity(data, reply, DEVICE_LIST, DEVICE_LIST_NATIVE_ONLY)
        self.assert_gaps_not_served(data, reply, DEVICE_LIST, DEVICE_LIST_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A8", self.harness.snapshot()[dp.DEVICE].parameters["properties"])

    async def test_a_user_name_wins_in_both(self):
        data = await self.single()
        core = [device_core(data["device"], name_by_user="Synthetic renamed lamp")]
        reply, _, _ = await native(compatibility.list_devices,
                                   ws_map={"config/device_registry/list": core})
        self.assertEqual(reply["data"]["devices"][0]["name"], "Synthetic renamed lamp")


# ----- A9 ---------------------------------------------------------------------

SERVICES_CORE = [
    {"domain": "light", "services": {"turn_on": {"name": "Turn on", "description": "Synthetic",
                                                 "fields": {}}}},
    {"domain": "switch", "services": {"turn_on": {"name": "Turn on", "description": "Other",
                                                  "fields": {}}}},
]


class A9ServiceTests(DelegatedBase):
    """``ha_list_services`` against ``list_services``."""

    LIGHT = ent.V92["ha_list_services"]["light"]

    async def read(self):
        return await native(
            lambda: compatibility.list_services("light", detail_level="summary"),
            rest_map={"/services": SERVICES_CORE})

    async def test_reply_has_a_row_per_field(self):
        data = await self.delegated("ha_list_services", {"domain": "light"}, self.LIGHT)
        self.assert_rows(data, SERVICES, maps=SERVICES_MAPS)

    async def test_parity_rows_serve_equal_values(self):
        data = await self.delegated("ha_list_services", {"domain": "light"}, self.LIGHT)
        reply, rest, _ = await self.read()
        rest.assert_awaited_once()
        self.assert_parity(data, reply, SERVICES, SERVICES_NATIVE_ONLY, maps=SERVICES_NATIVE_MAPS)
        self.assert_gaps_not_served(data, reply, SERVICES, SERVICES_NATIVE_ONLY)

    async def test_input_rows_cover_the_delegated_schema(self):
        self.assert_inputs("A9", self.properties("ha_list_services"))

    async def test_qualified_service_keys_gap(self):
        # The same service under two keys: native drops the domain prefix.
        data = await self.delegated("ha_list_services", {"domain": "light"}, self.LIGHT)
        reply, _, _ = await self.read()
        self.assertEqual(values(data, "services{*}"), ["light.turn_on"])
        self.assertEqual(values(reply, "data.domains[].services{*}"), ["turn_on"])

    async def test_query_with_domain_is_native(self):
        # Both filter by a text query within a domain.
        for name in ("query", "detail_level", "limit", "offset"):
            self.assertIn(name, native_tools()["list_services"].parameters["properties"])


if __name__ == "__main__":
    unittest.main()
