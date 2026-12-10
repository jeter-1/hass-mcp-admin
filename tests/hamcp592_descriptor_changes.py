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
paging, filters and projections to ``list_services`` (HAMCP-674 adds the
``translations`` reply key and its description sentences to the same pin); A3
appends the reply
shape to ``render_template``'s description. B5 adds paging (``limit``,
``offset``, ``order``) to ``list_automation_traces`` and ``sections`` and
``deduplicate`` to ``get_automation_trace``, and rewrites both descriptions.
Historical descriptor pins remove exactly those inputs and that text (and
restore ``entity_id``, and B5's earlier descriptions whole), asserting each is
present once, so every other byte stays pinned. Undo this first: it is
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
                "has_more", "next_offset", "translations"),
            "title": "Fields"},
        "limit": {**INTEGER_OR_NULL, "title": "Limit"},
        "offset": {**INTEGER_OR_NULL, "title": "Offset"},
    },
    "render_template": {},
    "list_automation_traces": {
        "limit": {**INTEGER_OR_NULL, "title": "Limit"},
        "offset": {**INTEGER_OR_NULL, "title": "Offset"},
        "order": {**enum_or_null("newest", "oldest"), "title": "Order"},
    },
    "get_automation_trace": {
        "sections": {"default": "", "title": "Sections", "type": "string"},
        "deduplicate": {"default": False, "title": "Deduplicate", "type": "boolean"},
    },
}
# A2: entity_id was required with no default; a structured read may name
# entity_ids instead.
HAMCP592_OPTIONAL_INPUTS = {"get_history": {"entity_id": ""}}
HAMCP592_INSERTED_TEXT = {
    "list_entity_registry": (
        "    domain and platform filter exactly. Exact lookup, not with query:\n"
        "    entity_ids (1-100 ids) or unique_id (exact; domain and platform narrow\n"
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
        "    entity_ids (1-8 ids per call, instead of entity_id; for more, make\n"
        "    several calls); start_time and end_time (ISO 8601 with seconds and an\n"
        "    offset, or relative to now: 30min, 24h, 7d, 2w, or 1m = 30 days; a\n"
        "    window is at most 168 hours per call, so chain longer spans with\n"
        "    end_time; default the last hours); significant_changes_only (default\n"
        "    true); limit (1-1000, default 100) and offset page each entity's rows;\n"
        "    order (desc, the default, or asc); fields keeps only the named\n"
        "    top-level keys.\n"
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
        "    insensitive); name and description are Core's translations in its\n"
        "    configured language where it has them. translations reports that\n"
        "    language and whether the translations were applied (ok, partial or\n"
        '    unavailable). detail_level="summary" keeps only each service\'s name and\n'
        "    description; service_fields keeps the named keys of each service; fields\n"
        "    keeps the named top-level keys. limit (1-200, default 50) and offset\n"
        "    page the services in Core's order; has_more and next_offset say where to\n"
        "    continue. A page that would exceed the response size limit ends early,\n"
        "    with has_more set; a service too large for any page is left out and\n"
        "    named in omitted_services."
    ),
    "render_template": (
        " Returns success,\n"
        "    result (Core's rendered text, never parsed), template and listeners\n"
        "    (the entities, domains, all and time the template tracks; null with\n"
        "    listeners_unavailable when Core's subscription could not be read). A\n"
        "    template that carries a secret is rendered, and the reply redacts every\n"
        "    secret value and names its class under redaction."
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
# HAMCP-592 B5 rewrites the two automation trace descriptions (entity_id
# input, paging, sections); historical pins restore the whole earlier text.
HAMCP592_REPLACED_DESCRIPTIONS = {
    "list_automation_traces": {
        "before": (
            'List recent execution traces for an automation. automation_id is the\n'
            "    internal id (the 'id' attribute, not the entity_id) — get it from\n"
            '    list_automations. Returns run_ids, timestamps, and last_step, with each\n'
            "    run's trigger description (credential-screened, at most 200 characters)\n"
            '    and not_triggered.\n'
            '    Returns an object: traces, returned, source_truncated and retention. Core\n'
            "    keeps only each automation's newest traces (default 5), so older runs are\n"
            '    not listed.'
        ),
        "after": (
            'List recent execution traces for an automation, by internal id (the\n'
            "    'id' attribute) or by entity_id (automation.<object_id>, resolved through\n"
            '    the entity registry). Returns run_ids, timestamps, and last_step, with\n'
            "    each run's trigger description (credential-screened, at most 200\n"
            '    characters) and not_triggered.\n'
            "    Pages: limit (1-100, default 100), offset (default 0) and order ('newest',\n"
            "    the default, or 'oldest'); has_more says whether runs remain past this\n"
            '    page.\n'
            '    Returns an object: automation_id (the entity_id passed, when the\n'
            '    registry knows it, else null), traces, returned, total_available,\n'
            '    offset, order, has_more, source_truncated and retention. Core keeps only\n'
            "    each automation's newest traces (default 5), so older runs are not\n"
            '    listed.'
        ),
    },
    "get_automation_trace": {
        "before": (
            'Step-by-step trace of one automation run: which trigger fired, how each\n'
            '    condition evaluated, which branch each choose or if took, and where\n'
            "    execution stopped. The single best debugging tool here. For one run's\n"
            '    steps and branch path, use this tool; the delegated\n'
            '    ha_get_automation_traces returns no step detail.\n'
            '    view="summary" (the default) returns the trigger, the branches taken and\n'
            '    one bounded row per step, without variable values, service data or\n'
            '    config; a long summary pages, so pass integrity.next_cursor until it is\n'
            '    null. view="full" returns Core\'s whole trace as 2.11.0 did.\n'
            '    Engineering withholds credential-like and known-secret values and\n'
            '    shortens strings over 2,000 characters; such a trace is marked partial\n'
            '    and names the withheld categories. A value an automation resolved from\n'
            '    !secret is withheld only when it matches a credential pattern.'
        ),
        "after": (
            'Step-by-step trace of one automation run: which trigger fired, how each\n'
            '    condition evaluated, which branch each choose or if took, and where\n'
            '    execution stopped. The single best debugging tool here: it returns each\n'
            '    step\'s path and result, and with view="full" its variables.\n'
            '    automation_id is the internal id or the entity_id\n'
            '    (automation.<object_id>, resolved through the entity registry and echoed\n'
            '    as metadata.automation_id).\n'
            '    view="summary" (the default) returns the trigger, the branches taken and\n'
            '    one bounded row per step, without variable values, service data or\n'
            '    config; a long summary pages, so pass integrity.next_cursor until it is\n'
            '    null. view="full" returns Core\'s whole trace as 2.11.0 did.\n'
            '    With view="full" only: sections (comma-separated: trigger, conditions,\n'
            '    actions, config, error, logbook, context) keeps just those parts plus\n'
            "    the run's header, which always stays: run_id, state, script_execution,\n"
            "    timestamp, domain, item_id, last_step and the top-level trigger; config\n"
            "    also keeps blueprint_inputs. deduplicate=true leaves out an action\n"
            "    step's changed_variables when they equal the previous action step's.\n"
            '    Engineering withholds credential-like and known-secret values and\n'
            '    shortens strings over 2,000 characters; such a trace is marked partial\n'
            '    and names the withheld categories. A value an automation resolved from\n'
            '    !secret is withheld only when it matches a credential pattern.'
        ),
    },
}
HAMCP592_TOOLS = (*HAMCP592_INSERTED_TEXT, *HAMCP592_REPLACED_DESCRIPTIONS)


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
    if name in HAMCP592_REPLACED_DESCRIPTIONS:
        texts = HAMCP592_REPLACED_DESCRIPTIONS[name]
        case.assertEqual(descriptor["description"], texts["after"])
        descriptor["description"] = texts["before"]
        return descriptor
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
