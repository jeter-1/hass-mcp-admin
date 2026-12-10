"""The reviewed HAMCP-673 public descriptor change (2.16.0).

HAMCP-673 (D32) adds one optional boolean input, ``include_matter_diagnostics``
(default false), to ``list_devices`` and one paragraph to its description. No
other tool, input, default or output schema changes. Historical descriptor pins
undo this first (it is the newest change to ``list_devices``): the current
input and text must equal the reviewed ones exactly, and are removed, so every
other byte stays pinned.
"""

import json

HAMCP673_TOOLS = ("list_devices",)
HAMCP673_ADDED_INPUTS = {
    "list_devices": {
        "include_matter_diagnostics": {
            "default": False,
            "title": "Include Matter Diagnostics",
            "type": "boolean",
        },
    },
}
HAMCP673_ANCHOR = (
    "    and lookup.\n"
)
HAMCP673_TEXT = (
    "    include_matter_diagnostics=true (an exact lookup only; never by default,\n"
    "    refused with query, filters or cursor) adds matter_diagnostics for that\n"
    "    one Matter node: status complete, partial, unavailable (with reason) or\n"
    "    not_applicable (not a Matter node or no such device), read once from\n"
    "    Home Assistant's matter/node_diagnostics; Thread addresses are withheld.\n"
)


def without_hamcp673_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-673 input."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP673_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    return schema


def without_hamcp673_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-673 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp673_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP673_TEXT), 1)
    case.assertEqual(description.count(HAMCP673_ANCHOR + HAMCP673_TEXT), 1)
    descriptor["description"] = description.replace(
        HAMCP673_ANCHOR + HAMCP673_TEXT, HAMCP673_ANCHOR
    )
    return descriptor


def without_hamcp673_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-673 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP673_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp673_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp673_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-673 input undone where present."""

    schemas = dict(schemas)
    for name in HAMCP673_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp673_inputs(case, name, schemas[name])
    return schemas
