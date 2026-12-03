"""The reviewed HAMCP-592 public descriptor changes (2.14.0).

HAMCP-592 A1 adds the exact lookup to ``list_entity_registry``: four inputs
(``entity_ids``, ``unique_id``, ``domain``, ``platform``) and one block of
description text after the HAMCP-578 sentence. A7 adds the floors view to
``list_areas``: three inputs (``view``, ``fields``, ``area_fields``) and the
description text after its first sentence. A8 extends ``list_devices``: six
inputs (``device_id``, ``entity_id``, ``area_id``, ``integration``,
``manufacturer``, ``detail_level``) and one block of description text after
its first paragraph. Historical descriptor pins remove exactly those inputs
and that text, asserting each is present once, so every other byte stays
pinned. Undo this first: it is newer than every other pinned change to these
three descriptors.
"""

import json

STRING_LIST_OR_NULL = {
    "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
    "default": None,
}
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
}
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
}
# The text each insertion follows; it stays in place.
HAMCP592_ANCHORS = {
    "list_entity_registry": "    diagnostic.\n",
    "list_areas": "The area registry: area_id and name for every area.",
    "list_devices": "    orphaned or stale devices.\n",
}
HAMCP592_TOOLS = tuple(HAMCP592_INSERTED_TEXT)


def without_hamcp592_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-592 inputs."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP592_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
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
