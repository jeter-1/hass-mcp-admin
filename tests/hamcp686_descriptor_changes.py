"""The reviewed HAMCP-686 public descriptor change (2.17.0).

HAMCP-686 adds one optional boolean input, ``include_used_by`` (default
false), to ``list_blueprints`` and appends its paragraph to the description.
No other tool, input, default or output schema changes. Historical descriptor
pins undo this first (it is the newest change to ``list_blueprints``): the
current input and text must equal the reviewed ones exactly, and are removed,
so every other byte stays pinned.
"""

import json

HAMCP686_TOOLS = ("list_blueprints",)
HAMCP686_ADDED_INPUTS = {
    "list_blueprints": {
        "include_used_by": {
            "default": False,
            "title": "Include Used By",
            "type": "boolean",
        },
    },
}
HAMCP686_ANCHOR = "    use_blueprint.path), name, and input definitions."
HAMCP686_TEXT = (
    "\n    include_used_by=true (opt-in) adds used_by to each blueprint: the sorted\n"
    "    entity ids of the automations (or scripts) that use it, from one Home\n"
    "    Assistant search/related read per blueprint (at most 100; later ones get\n"
    "    used_by null with used_by_unavailable_reason 'read_limit_exceeded'). When\n"
    "    a read is not answered, used_by is null and used_by_unavailable_reason\n"
    "    names why ('command_failed', 'permission_failure', 'timeout',\n"
    "    'home_assistant_unavailable', 'invalid_response', 'invalid_path', or\n"
    "    'not_attempted' after Home Assistant stopped answering); an empty list\n"
    "    means Home Assistant answered and nothing uses it."
)


def without_hamcp686_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-686 input."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP686_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    return schema


def without_hamcp686_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-686 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp686_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP686_TEXT), 1)
    case.assertEqual(description.count(HAMCP686_ANCHOR + HAMCP686_TEXT), 1)
    descriptor["description"] = description.replace(
        HAMCP686_ANCHOR + HAMCP686_TEXT, HAMCP686_ANCHOR
    )
    return descriptor


def without_hamcp686_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-686 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP686_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp686_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp686_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-686 input undone where present."""

    schemas = dict(schemas)
    for name in HAMCP686_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp686_inputs(case, name, schemas[name])
    return schemas
