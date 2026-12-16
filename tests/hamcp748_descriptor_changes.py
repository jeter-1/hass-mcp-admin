"""The reviewed HAMCP-748 public descriptor change (2.18.0, B1).

HAMCP-748 adds two optional inputs to ``configuration_integrity_analysis``:
``counts_only`` (default false: existing calls behave as before) and
``group_by`` (default empty; only with ``counts_only``). The description gains
five lines at its end naming them and per-type paging. No other tool, input,
default or output schema changes. Historical descriptor pins undo this first
(it is the newest change to ``configuration_integrity_analysis``): the inputs
and text must equal the reviewed ones exactly and are removed, so every other
byte stays pinned.
"""

import json

HAMCP748_TOOLS = ("configuration_integrity_analysis",)
HAMCP748_ADDED_INPUTS = {
    "counts_only": {"default": False, "title": "Counts Only", "type": "boolean"},
    "group_by": {"default": "", "enum": ["", "target_entity", "source_object"],
                 "title": "Group By", "type": "string"},
}
HAMCP748_ANCHOR = (
    "    counts and coverage with one finding, use detail_level compact with limit 1.\n"
)
HAMCP748_TEXT = (
    "    counts_only true returns those counts and coverage with no findings;\n"
    "    group_by (target_entity or source_object, with counts_only) adds the 100\n"
    "    largest groups. To page one finding type or severity, pass finding_types or\n"
    "    severities. Pages read with next_cursor carry findings, cursor and totals.\n"
)


def without_hamcp748_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-748 inputs."""

    case.assertIn(name, HAMCP748_TOOLS)
    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP748_ADDED_INPUTS.items():
        case.assertEqual(schema["properties"].pop(field), expected)
    return schema


def without_hamcp748_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-748 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp748_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP748_TEXT), 1)
    case.assertIn(HAMCP748_ANCHOR + HAMCP748_TEXT, description)
    descriptor["description"] = description.replace(HAMCP748_TEXT, "")
    return descriptor


def without_hamcp748_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-748 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP748_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp748_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp748_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-748 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP748_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp748_inputs(case, name, schemas[name])
    return schemas
