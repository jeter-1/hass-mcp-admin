"""The reviewed HAMCP-592 public descriptor changes (2.14.0).

HAMCP-592 A1 adds the exact lookup to ``list_entity_registry``: four inputs
(``entity_ids``, ``unique_id``, ``domain``, ``platform``) and one block of
description text after the HAMCP-578 sentence. A7 adds the floors view to
``list_areas``: three inputs (``view``, ``fields``, ``area_fields``) and the
description text after its first sentence. A8 extends ``list_devices``: six
inputs (``device_id``, ``entity_id``, ``area_id``, ``integration``,
``manufacturer``, ``detail_level``) and one block of description text after
its first paragraph. A2 adds the structured history and statistics inputs to
``get_history`` and makes ``entity_id`` optional (default ""); A9 adds
paging, filters and projections to ``list_services``; A3 appends the reply
shape to ``render_template``'s description. Historical descriptor pins remove
exactly those inputs and that text (and restore ``entity_id``), asserting each
is present once, so every other byte stays pinned. Undo this first: it is
newer than every other pinned change to these descriptors.
"""

import json

STRING_LIST_OR_NULL = {
    "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
    "default": None,
}
STRING_OR_NULL = {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}
INTEGER_OR_NULL = {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None}


def enum_or_null(*values):
    return {"anyOf": [{"enum": list(values), "type": "string"}, {"type": "null"}],
            "default": None}


def enum_list_or_null(*values):
    return {"anyOf": [{"items": {"enum": list(values), "type": "string"}, "type": "array"},
                      {"type": "null"}], "default": None}


HAMCP592_ADDED_INPUTS = {
    "list_entity_registry": {
        "entity_ids": {**STRING_LIST_OR_NULL, "title": "Entity Ids"},
        "unique_id": {"default": "", "title": "Unique Id", "type": "string"},
        "domain": {"default": "", "title": "Domain", "type": "string"},
        "platform": {"default": "", "title": "Platform", "type": "string"},
    },
    "list_areas": {
        "view": {"default": "areas", "enum": ["areas", "floors"], "title": "View",
                 "type": "string"},
        "fields": {**STRING_LIST_OR_NULL, "title": "Fields"},
        "area_fields": {**STRING_LIST_OR_NULL, "title": "Area Fields"},
    },
    "list_devices": {
        "device_id": {"default": "", "title": "Device Id", "type": "string"},
        "entity_id": {"default": "", "title": "Entity Id", "type": "string"},
        "area_id": {"default": "", "title": "Area Id", "type": "string"},
        "integration": {"default": "", "title": "Integration", "type": "string"},
        "manufacturer": {"default": "", "title": "Manufacturer", "type": "string"},
        "detail_level": {"default": "summary", "enum": ["summary", "full"],
                         "title": "Detail Level", "type": "string"},
    },
    "get_history": {
        "entity_ids": {**STRING_LIST_OR_NULL, "title": "Entity Ids"},
        "start_time": {**STRING_OR_NULL, "title": "Start Time"},
        "end_time": {**STRING_OR_NULL, "title": "End Time"},
        "significant_changes_only": {
            "anyOf": [{"type": "boolean"}, {"type": "null"}], "default": None,
            "title": "Significant Changes Only"},
        "limit": {**INTEGER_OR_NULL, "title": "Limit"},
        "offset": {**INTEGER_OR_NULL, "title": "Offset"},
        "order": {**enum_or_null("asc", "desc"), "title": "Order"},
        "fields": {**STRING_LIST_OR_NULL, "title": "Fields"},
        "source": {**enum_or_null("history", "statistics"), "title": "Source"},
        "period": {**enum_or_null("5minute", "hour", "day", "week", "month", "year"),
                   "title": "Period"},
        "statistic_types": {
            **enum_list_or_null("mean", "min", "max", "sum", "state", "change"),
            "title": "Statistic Types"},
    },
    "list_services": {
        "query": {**STRING_OR_NULL, "title": "Query"},
        "detail_level": {**enum_or_null("summary", "full"), "title": "Detail Level"},
        "service_fields": {
            **enum_list_or_null("name", "description", "fields", "target", "response"),
            "title": "Service Fields"},
        "fields": {
            **enum_list_or_null(
                "domains", "domain_filter", "query", "detail_level", "returned_service_count",
                "total_service_count", "maximum_service_count", "truncated", "limit", "offset",
                "has_more", "next_offset"),
            "title": "Fields"},
        "limit": {**INTEGER_OR_NULL, "title": "Limit"},
        "offset": {**INTEGER_OR_NULL, "title": "Offset"},
    },
    "render_template": {},
}
# A2: entity_id was required with no default; a structured read may name
# entity_ids instead.
HAMCP592_OPTIONAL_INPUTS = {"get_history": {"entity_id": ""}}
HAMCP592_INSERTED_TEXT = {
    "list_entity_registry": (
        "    domain and platform filter exactly. Exact lookup, not with query:\n"
        "    entity_ids (1-50 ids) or unique_id (exact; domain and platform narrow\n"
        "    it). A lookup row adds registry_name (Core's raw name), original_name,\n"
        "    aliases, categories, device_class, original_device_class, icon, labels,\n"
        "    unique_id, config_entry_id, enabled, hidden, uses_device_name, the\n"
        "    effective area and floor names, label_names, and options limited to\n"
        "    display, unit and assistant-exposure keys (options_withheld counts the\n"
        "    rest); errors names the ids with no entry. A cursor needs the same\n"
        "    lookup arguments.\n"
    ),
    "list_areas": (
        "\n"
        '    view="floors": floors by level (no level counts as 0), each with its\n'
        "    areas nested; areas with no floor in unassigned_areas, areas whose\n"
        "    floor_id names no floor in orphaned_areas; floor_count, area_count,\n"
        '    unassigned_count and orphaned_count. With view="floors", fields keeps\n'
        "    those reply keys and area_fields these area keys: aliases, area_id,\n"
        "    floor_id, humidity_entity_id, icon, labels, name, picture,\n"
        "    temperature_entity_id, created_at, modified_at. Unknown keys are\n"
        "    refused."
    ),
    "list_devices": (
        "    Each row also has sw_version, via_device_id, integration_type (zha,\n"
        "    zigbee2mqtt, zwave_js, mqtt, else the first identifier domain or\n"
        "    unknown), integration_sources (the identifier domains) and\n"
        "    effective_area_id (the device's area, else its main-device parent's).\n"
        "    Filters: area_id (the effective area), integration (zigbee2mqtt, zha or\n"
        "    zwave_js match that type; any other value matches an identifier domain,\n"
        "    so mqtt includes zigbee2mqtt devices and unknown matches none) and\n"
        "    manufacturer (substring); the reply echoes them\n"
        "    and adds total_devices and detail_level. detail_level=\"full\" adds\n"
        "    name_by_user, default_name, hw_version, serial_number, labels,\n"
        "    config_entries, connections and identifiers (reviewed formats only;\n"
        "    registry_pairs_withheld counts the rest), entities and entity_count.\n"
        "    Exact lookup, not with query or the filters: device_id, or entity_id\n"
        "    (its device). It serves the full row, errors naming a miss, queried_by\n"
        "    and queried_entity_id. A cursor needs the same filters, detail_level\n"
        "    and lookup.\n"
    ),
    "get_history": (
        "\n"
        "    Any of the arguments below returns the structured reply instead:\n"
        "    entity_ids (1-8 ids, instead of entity_id); start_time and end_time\n"
        "    (ISO 8601 with seconds and an offset; at most 168 hours, default the\n"
        "    last hours); significant_changes_only (default true); limit (1-1000,\n"
        "    default 100) and offset page each entity's rows; order (desc, the\n"
        "    default, or asc); fields keeps only the named top-level keys.\n"
        "    The reply has source, entities (entity_id, period, states, total_count,\n"
        "    offset, limit, count, has_more, next_offset), period and query_params.\n"
        "    Each state keeps Core's UTC last_changed, last_updated and\n"
        "    last_reported, with a copy in Home Assistant's local time next to each\n"
        "    (last_changed_local and so on); metadata.home_assistant_timezone names\n"
        "    the zone, or is null when it cannot be read.\n"
        '    source="statistics" reads the recorder\'s long-term statistics instead:\n'
        "    period (5minute, hour, day (default), week, month or year) and\n"
        "    statistic_types (mean, min, max, sum, state, change; default all six).\n"
        "    Each entity has statistics rows (start in epoch milliseconds, with the\n"
        "    types that id has) and unit_of_measurement; the reply has period_type,\n"
        "    time_range and statistic_types. A window planning over 10,000 rows is\n"
        "    refused. A row too large for any page is left out and its offset named\n"
        "    in the entity's omitted_offsets."
    ),
    "list_services": (
        "\n"
        "    query keeps services whose id, name or description contains it (case\n"
        '    insensitive). detail_level="summary" keeps only each service\'s name and\n'
        "    description; service_fields keeps the named keys of each service; fields\n"
        "    keeps the named top-level keys. limit (1-200, default 50) and offset\n"
        "    page the services in Core's order; has_more and next_offset say where to\n"
        "    continue. A page that would exceed the response size limit ends early,\n"
        "    with has_more set; a service too large for any page is left out and\n"
        "    named in omitted_services."
    ),
    "render_template": (
        " Returns success,\n"
        "    result (Core's rendered text, never parsed) and template."
    ),
}
# The text each insertion follows; it stays in place.
HAMCP592_ANCHORS = {
    "list_entity_registry": "    diagnostic.\n",
    "list_areas": "The area registry: area_id and name for every area.",
    "list_devices": "    orphaned or stale devices.\n",
    "get_history": "    include attribute changes (much larger output).",
    "list_services": "    filter) when you need complete field metadata.",
    "render_template": "    template logic before putting it in an automation.",
}
HAMCP592_TOOLS = tuple(HAMCP592_INSERTED_TEXT)


def without_hamcp592_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-592 inputs."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP592_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    for field, default in HAMCP592_OPTIONAL_INPUTS.get(name, {}).items():
        case.assertNotIn("required", schema)
        case.assertEqual(schema["properties"][field].pop("default"), default)
        # Pydantic places required after properties.
        schema = {key: value for key, value in (("properties", schema.pop("properties")),
                                                ("required", [field]), *schema.items())}
    return schema


def without_hamcp592_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-592 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp592_inputs(case, name, descriptor["inputSchema"])
    text, anchor = HAMCP592_INSERTED_TEXT[name], HAMCP592_ANCHORS[name]
    description = descriptor["description"]
    case.assertEqual(description.count(text), 1)
    case.assertEqual(description.count(anchor + text), 1)
    descriptor["description"] = description.replace(anchor + text, anchor)
    return descriptor


def without_hamcp592_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-592 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP592_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp592_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp592_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-592 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP592_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp592_inputs(case, name, schemas[name])
    return schemas
