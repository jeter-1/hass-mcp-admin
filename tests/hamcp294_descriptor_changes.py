"""The reviewed HAMCP-294 public descriptor change (and HAMCP-577's, HAMCP-707's and HAMCP-751's edits to it).

HAMCP-294 adds ``get_logbook``'s optional ``start_time``, ``end_time``,
``entity_ids`` and ``name`` inputs and appends one paragraph to the
description. ``hours`` (default ``12``, v1.1.2 parity) and ``entity_id`` are
unchanged; the helper asserts that.
Historical descriptor pins remove exactly that change, asserting each added
part is present once and has the reviewed shape, so every other byte of the
old descriptor stays pinned. HAMCP-707 later appends one sentence naming
where completeness is stated; HAMCP-751 then adds the optional strict
``name_only`` input and one paragraph. The pins remove those first.
"""

import json

HAMCP294_TOOL = "get_logbook"
HAMCP294_HOURS = {"default": 12, "title": "Hours", "type": "number"}


def _optional(title, kind):
    return {"anyOf": [kind, {"type": "null"}], "default": None, "title": title}


HAMCP294_ADDED_PROPERTIES = {
    "start_time": _optional("Start Time", {"type": "string"}),
    "end_time": _optional("End Time", {"type": "string"}),
    "entity_ids": _optional("Entity Ids", {"items": {"type": "string"}, "type": "array"}),
    "name": _optional("Name", {"type": "string"}),
}
HAMCP294_DESCRIPTION_PARAGRAPH = (
    "\n\n"
    "    Bounded window (HAMCP-294): start_time/end_time are ISO-8601 times with an\n"
    "    explicit offset; the window is at most 168 hours and start_time must be in\n"
    "    the past. Without start_time the window is hours back from end_time; with\n"
    "    start_time, hours must stay at its default 12 and is ignored. A future\n"
    "    end_time is clamped to now. Filter with at most one of entity_id,\n"
    "    entity_ids (1-10 IDs) or name (1-100 characters, case-insensitive substring\n"
    "    of a current entity_id or friendly_name resolving to 1-10 entities; 0 or\n"
    "    more than 10 matches is refused with no logbook read). Any of these returns\n"
    "    one object with effective_interval, filter, completeness_notes and, when\n"
    "    truncated, a continuation window that may overlap returned rows."
)


# HAMCP-577 (Josh, Q18 a) rewrote the paragraph's name clause and tail; the
# historical pins undo that first, then the HAMCP-294 paragraph.
HAMCP577_REPLACED = (
    "    entity_ids (1-10 IDs) or name (1-100 characters, case-insensitive substring\n"
    "    of a current entity_id or friendly_name resolving to 1-10 entities; 0 or\n"
    "    more than 10 matches is refused with no logbook read). Any of these returns\n"
    "    one object with effective_interval, filter, completeness_notes and, when\n"
    "    truncated, a continuation window that may overlap returned rows."
)
HAMCP577_TEXT = (
    "    entity_ids (1-10 IDs) or name (1-100 characters, a case-insensitive\n"
    "    substring). A name keeps a row whose entity_id is a current entity whose\n"
    "    entity_id or friendly_name contains it, or whose own name contains it, so\n"
    "    rows with no entity match too (HAMCP-577). Core is read without an entity\n"
    "    filter, so the size caps apply to the whole window before the name filter;\n"
    "    more than 10 entity matches is refused with no logbook read. Any of these\n"
    "    returns one object with effective_interval, filter, completeness_notes and,\n"
    "    when truncated, a continuation window that may overlap returned rows."
)


# HAMCP-707 appended one sentence after the HAMCP-577 tail.
HAMCP707_TEXT = (
    "\n    Whether the reply is complete is in metadata.source_coverage[].completeness."
)


# HAMCP-751 appended one paragraph after the HAMCP-707 sentence and added one
# optional strict boolean input.
HAMCP751_PROPERTY = ("name_only", {"default": False, "title": "Name Only", "type": "boolean"})
HAMCP751_TEXT = (
    "\n\n"
    "    HAMCP-751: name_only=true keeps only lines with no entity_id (with name,\n"
    "    those whose own name contains it); alone it selects this windowed mode, it\n"
    "    cannot be combined with entity_id or entity_ids, and it reads no states. A\n"
    "    window over the 1 MiB, record or structure-item caps is read as smaller\n"
    "    sub-windows, earliest first: quarters, then halves, never under 60 seconds\n"
    "    (at most 8 logbook reads and 30 seconds). A partial reply has truncated\n"
    "    true, a window_split object and a continuation from just before the first\n"
    "    unread time. If a 60-second sub-window is still over a cap and nothing was\n"
    "    read, the limit error's details.continuation starts after it and names it\n"
    "    in skipped_start_time and skipped_end_time."
)


def without_hamcp751_description_change(case, description):
    """``description`` with the reviewed HAMCP-751 paragraph removed."""

    case.assertEqual(description.count(HAMCP751_TEXT), 1)
    case.assertTrue(description.endswith(HAMCP751_TEXT))
    return description[: -len(HAMCP751_TEXT)]


def without_hamcp751_input(case, schema):
    """``schema`` (``get_logbook`` parameters) without the HAMCP-751 input."""

    schema = json.loads(json.dumps(schema))
    name, expected = HAMCP751_PROPERTY
    case.assertEqual(schema["properties"].pop(name), expected)
    case.assertNotIn(name, schema.get("required", []))
    return schema


def without_hamcp707_description_change(case, description):
    """``description`` with the reviewed HAMCP-707 sentence (and later HAMCP-751 paragraph) removed."""

    description = without_hamcp751_description_change(case, description)
    case.assertEqual(description.count(HAMCP707_TEXT), 1)
    case.assertTrue(description.endswith(HAMCP707_TEXT))
    return description[: -len(HAMCP707_TEXT)]


def without_hamcp577_description_change(case, description):
    """``description`` with the reviewed HAMCP-577 rewrite undone."""

    case.assertEqual(description.count(HAMCP577_TEXT), 1)
    case.assertTrue(description.endswith(HAMCP577_TEXT))
    return description[: -len(HAMCP577_TEXT)] + HAMCP577_REPLACED


def without_hamcp294_inputs(case, schema):
    """``schema`` (``get_logbook`` parameters) without the HAMCP-294 (and HAMCP-751) inputs."""

    schema = without_hamcp751_input(case, schema)
    for name, expected in HAMCP294_ADDED_PROPERTIES.items():
        case.assertEqual(schema["properties"].pop(name), expected)
        case.assertNotIn(name, schema.get("required", []))
    case.assertEqual(schema["properties"]["hours"], HAMCP294_HOURS)
    return schema


def without_hamcp294_descriptor_change(case, descriptor):
    """The ``get_logbook`` descriptor with the reviewed HAMCP-294 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    key = "inputSchema"
    descriptor[key] = without_hamcp294_inputs(case, descriptor[key])
    description = without_hamcp707_description_change(case, descriptor["description"])
    description = without_hamcp577_description_change(case, description)
    case.assertEqual(description.count(HAMCP294_DESCRIPTION_PARAGRAPH), 1)
    case.assertTrue(description.endswith(HAMCP294_DESCRIPTION_PARAGRAPH))
    descriptor["description"] = description[: -len(HAMCP294_DESCRIPTION_PARAGRAPH)]
    return descriptor


def without_hamcp294_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-294 change undone where present."""

    descriptors = dict(descriptors)
    if HAMCP294_TOOL in descriptors:
        descriptors[HAMCP294_TOOL] = without_hamcp294_descriptor_change(case, descriptors[HAMCP294_TOOL])
    return descriptors
