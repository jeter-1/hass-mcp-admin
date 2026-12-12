"""The reviewed HAMCP-711 public descriptor change to ``list_devices`` (2.17.0).

HAMCP-711 (D21) adds four optional inputs to ``list_devices``:
``include_diagnostics`` (default false), ``diagnostics_path`` (default ""),
``diagnostics_offset`` (default 0) and ``diagnostics_limit`` (default null),
and one paragraph to its description. No other tool, input, default or output
schema changes here (``list_config_entries`` is outside the historical pins,
HAMCP-645). Historical descriptor pins undo this first (it is the newest
change to ``list_devices``, newer than HAMCP-673): the current inputs and text
must equal the reviewed ones exactly, and are removed, so every other byte
stays pinned.
"""

import json

HAMCP711_TOOLS = ("list_devices",)
HAMCP711_ADDED_INPUTS = {
    "list_devices": {
        "include_diagnostics": {
            "default": False,
            "title": "Include Diagnostics",
            "type": "boolean",
        },
        "diagnostics_path": {
            "default": "",
            "maxLength": 1024,
            "title": "Diagnostics Path",
            "type": "string",
        },
        "diagnostics_offset": {
            "default": 0,
            "maximum": 1000000,
            "minimum": 0,
            "title": "Diagnostics Offset",
            "type": "integer",
        },
        "diagnostics_limit": {
            "anyOf": [{"maximum": 1000000, "minimum": 1, "type": "integer"}, {"type": "null"}],
            "default": None,
            "title": "Diagnostics Limit",
        },
    },
}
HAMCP711_ANCHOR = (
    "    Home Assistant's matter/node_diagnostics; Thread addresses are withheld.\n"
)
HAMCP711_TEXT = (
    "    include_diagnostics=true (an exact lookup only, refused with query,\n"
    "    filters or cursor) adds diagnostics: that device's Home Assistant\n"
    "    diagnostics download, from its only config entry or else its primary\n"
    "    one, read once. It needs an admin token: a non-admin token gives status\n"
    "    unavailable, reason admin_required. It is paged like\n"
    "    list_config_entries' diagnostics (diagnostics_path, diagnostics_offset,\n"
    "    diagnostics_limit); not_applicable names no_config_entry,\n"
    "    config_entry_ambiguous or device_not_found.\n"
)


def without_hamcp711_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-711 inputs."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP711_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    return schema


def without_hamcp711_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-711 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp711_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP711_TEXT), 1)
    case.assertEqual(description.count(HAMCP711_ANCHOR + HAMCP711_TEXT), 1)
    descriptor["description"] = description.replace(
        HAMCP711_ANCHOR + HAMCP711_TEXT, HAMCP711_ANCHOR
    )
    return descriptor


def without_hamcp711_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-711 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP711_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp711_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp711_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-711 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP711_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp711_inputs(case, name, schemas[name])
    return schemas
