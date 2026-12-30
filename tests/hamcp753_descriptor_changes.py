"""The reviewed HAMCP-753 public descriptor change (2.18.0, D4).

HAMCP-753 adds one optional input to ``get_server_health``: ``detail``
(``"full"``, the default, or ``"compact"``). The full answer is unchanged.
The description gains six lines after the ``deep_storage_audit`` sentence.
No other tool, input, default or output schema changes. Historical
descriptor pins undo this first: the input and text must equal the reviewed
ones exactly and are removed, so every other byte stays pinned. The newer
HAMCP-893 change to the same input is undone here before that.
"""

import json

from hamcp893_descriptor_changes import without_hamcp893_inputs, without_hamcp893_text

HAMCP753_TOOLS = ("get_server_health",)
HAMCP753_ADDED_INPUTS = {
    "detail": {"default": "full", "enum": ["full", "compact"],
               "title": "Detail", "type": "string"},
}
HAMCP753_ANCHOR = (
    "    re-validate every persisted plan record (slower; read-only).\n"
)
HAMCP753_TEXT = (
    "    detail=\"compact\" returns only server identity, runtime, uptime, the Home\n"
    "    Assistant connection, configuration, Core authority state and recovery,\n"
    "    governance counts with F3 readiness and faults, delegation status, error\n"
    "    counts, and the tool call, retry and timeout counts, each equal to the\n"
    "    full answer's value, plus full_detail_available. The default \"full\" is\n"
    "    the whole answer.\n"
)


def without_hamcp753_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-753 input."""

    case.assertIn(name, HAMCP753_TOOLS)
    schema = without_hamcp893_inputs(case, name, schema)
    for field, expected in HAMCP753_ADDED_INPUTS.items():
        case.assertEqual(schema["properties"].pop(field), expected)
    return schema


def without_hamcp753_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-753 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp753_inputs(case, name, descriptor["inputSchema"])
    description = without_hamcp893_text(case, name, descriptor["description"])
    case.assertEqual(description.count(HAMCP753_TEXT), 1)
    case.assertIn(HAMCP753_ANCHOR + HAMCP753_TEXT, description)
    descriptor["description"] = description.replace(HAMCP753_TEXT, "")
    return descriptor


def without_hamcp753_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-753 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP753_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp753_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp753_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-753 input undone where present."""

    schemas = dict(schemas)
    for name in HAMCP753_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp753_inputs(case, name, schemas[name])
    return schemas
