"""The reviewed HAMCP-425 (PC-1) and HAMCP-492 public descriptor changes.

HAMCP-425 adds an optional ``cursor`` input (default empty, meaning the first
page; at most 2048 characters) to ``search_entities``, ``list_automations``,
``list_devices``, ``list_entity_registry`` and ``list_execution_tasks``, and
appends four lines to each description naming the order and the walk. Their
other inputs are unchanged; the helper asserts that.
HAMCP-492 adds two lines to ``configuration_integrity_analysis``'s
description, after the HAMCP-473 lines, naming the compact page budget and the
limit-1 read; its inputs are unchanged.
Historical descriptor pins remove exactly these changes, asserting each added
part is present once and has the reviewed shape, so every other byte of the
old descriptor stays pinned. Undo this before HAMCP-508, whose lines these
follow.
HAMCP-528 adds the same optional ``cursor`` input to ``search_services``,
``get_unregistered_entities``, ``list_dashboards`` and ``list_change_plans``
and appends five lines to each description, before the trailing docstring
indent of the second and third. Their other inputs are unchanged. The two
helpers below undo it with HAMCP-425's.
HAMCP-738 (D1a, J-D1a) appends five lines to ``list_change_plans``'s
description, after the HAMCP-528 lines, saying when ``partial`` is true; its
inputs are unchanged. The HAMCP-528 helper undoes them first.
"""

import json

HAMCP425_CURSOR_PROPERTY = {"default": "", "maxLength": 2048, "title": "Cursor", "type": "string"}


def _walk_lines(order, binding):
    return (
        "\n"
        f"    Pages in {order} order: pass next_cursor back as cursor, with the same\n"
        f"    {binding}, while has_more is true. Each page reflects its own read; a changed\n"
        "    match set or a server restart refuses the cursor, so start again without\n"
        "    one. A row too large for any page is named in omitted_ids."
    )


HAMCP425_APPENDED_LINES = {
    "search_entities": (
        "\n"
        "    Pages in entity_id order: pass next_cursor back as cursor, with the same\n"
        "    query and domain, while has_more is true. Each page reflects its own read;\n"
        "    a changed match set or a server restart refuses the cursor, so start again\n"
        "    without one. A row too large for any page is named in omitted_ids."
    ),
    "list_automations": _walk_lines("entity_id", "query"),
    "list_devices": _walk_lines("device id", "query"),
    "list_entity_registry": _walk_lines("entity_id", "query"),
    "list_execution_tasks": (
        "\n"
        "    Pages newest first: pass next_cursor back as cursor, with the same\n"
        "    filters, while has_more is true. Each page reflects its own read; a\n"
        "    changed match set or a server restart refuses the cursor, so start again\n"
        "    without one. A row too large for any page is named in omitted_ids."
    ),
}
HAMCP425_UNCHANGED_INPUTS = {
    "search_entities": {"domain", "limit", "query"},
    "list_automations": {"limit", "query"},
    "list_devices": {"limit", "query"},
    "list_entity_registry": {"limit", "query"},
    "list_execution_tasks": {"limit", "plan_id", "state", "terminal_outcome"},
}
HAMCP425_TOOLS = tuple(HAMCP425_APPENDED_LINES)

HAMCP528_APPENDED_LINES = {
    "search_services": (
        "\n"
        "    Pages in service order: pass next_cursor back as cursor, with the same\n"
        "    query, while has_more is true. Each page reflects its own read; a changed\n"
        "    match set or a server restart refuses the cursor, so start again without\n"
        "    one. A row too large for any page is named in omitted_ids.\n"
        "    truncated is true when more pages remain or a row was omitted."
    ),
    "get_unregistered_entities": (
        "\n"
        "    Pages in entity_id order: pass next_cursor back as cursor, with the same\n"
        "    domains, while has_more is true. Each page reflects its own read; a\n"
        "    changed match set or a server restart refuses the cursor, so start again\n"
        "    without one. On a later page, truncated and the not-listed omissions\n"
        "    describe the rows after that page."
    ),
    "list_dashboards": (
        "\n"
        "    Pages in url_path order: pass next_cursor back as cursor while has_more\n"
        "    is true. Each page reflects its own read; a changed dashboard set or a\n"
        "    server restart refuses the cursor, so start again without one. A row too\n"
        "    large for any page is named in omitted_ids. truncated is true when more\n"
        "    pages remain or a row was omitted."
    ),
    "list_change_plans": (
        "\n"
        "    Pages newest first: pass next_cursor back as cursor, with the same\n"
        "    status, while has_more is true. total counts the plans the store's index\n"
        "    holds for the filter; a page can hold fewer rows than limit when a plan\n"
        "    no longer matches. A changed plan set or a server restart refuses the\n"
        "    cursor, so start again without one."
    ),
}
HAMCP738_TOOL = "list_change_plans"
HAMCP738_APPENDED_LINES = (
    "\n"
    "    partial is true when the page may be incomplete: a plan failed its\n"
    "    projection check, projection_index.status is \"rebuilding\" (the page comes\n"
    "    from the last published index while it is rebuilt), or moved_candidates\n"
    "    counts plans that changed while the page was built (a row dropped, or a\n"
    "    plan that joined or left the list). Call again for a fresh page."
)
# The docstring text each description had after the lines, at the base.
HAMCP528_DESCRIPTION_TAILS = {
    "search_services": "", "get_unregistered_entities": "\n    ", "list_dashboards": "\n    ",
    "list_change_plans": "",
}
HAMCP528_UNCHANGED_INPUTS = {
    "search_services": {"limit", "query"},
    "get_unregistered_entities": {"domains", "limit"},
    "list_dashboards": {"limit"},
    "list_change_plans": {"limit", "status"},
}
HAMCP528_TOOLS = tuple(HAMCP528_APPENDED_LINES)

HAMCP492_TOOL = "configuration_integrity_analysis"
HAMCP492_DESCRIPTION_LINES = (
    "    A compact page holds at most 24000 characters. For the whole-analysis\n"
    "    counts and coverage with one finding, use detail_level compact with limit 1.\n"
)


def without_hamcp425_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-425 or HAMCP-528 ``cursor`` input."""

    schema = json.loads(json.dumps(schema))
    case.assertEqual(schema["properties"].pop("cursor"), HAMCP425_CURSOR_PROPERTY)
    case.assertNotIn("cursor", schema.get("required", []))
    unchanged = HAMCP425_UNCHANGED_INPUTS.get(name) or HAMCP528_UNCHANGED_INPUTS[name]
    case.assertEqual(set(schema["properties"]), unchanged)
    return schema


def without_hamcp528_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-528 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp425_inputs(case, name, descriptor["inputSchema"])
    lines, tail = HAMCP528_APPENDED_LINES[name], HAMCP528_DESCRIPTION_TAILS[name]
    description = descriptor["description"]
    if name == HAMCP738_TOOL:
        case.assertEqual(description.count(HAMCP738_APPENDED_LINES), 1)
        case.assertTrue(description.endswith(HAMCP738_APPENDED_LINES))
        description = description[: -len(HAMCP738_APPENDED_LINES)]
    case.assertEqual(description.count(lines), 1)
    case.assertTrue(description.endswith(lines + tail))
    descriptor["description"] = description[: -len(lines + tail)] + tail
    return descriptor


def without_hamcp425_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-425 input undone where present."""

    schemas = dict(schemas)
    for name in HAMCP425_TOOLS + HAMCP528_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp425_inputs(case, name, schemas[name])
    return schemas


def without_hamcp425_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-425 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp425_inputs(case, name, descriptor["inputSchema"])
    lines = HAMCP425_APPENDED_LINES[name]
    description = descriptor["description"]
    case.assertEqual(description.count(lines), 1)
    case.assertTrue(description.endswith(lines))
    descriptor["description"] = description[: -len(lines)]
    return descriptor


def without_hamcp492_descriptor_change(case, descriptor):
    """The integrity descriptor with the reviewed HAMCP-492 lines undone."""

    descriptor = json.loads(json.dumps(descriptor))
    case.assertEqual(descriptor["description"].count(HAMCP492_DESCRIPTION_LINES), 1)
    descriptor["description"] = descriptor["description"].replace(HAMCP492_DESCRIPTION_LINES, "")
    return descriptor


def without_hamcp425_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-425, HAMCP-492 and HAMCP-528 changes undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP425_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp425_descriptor_change(case, name, descriptors[name])
    for name in HAMCP528_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp528_descriptor_change(case, name, descriptors[name])
    if HAMCP492_TOOL in descriptors:
        descriptors[HAMCP492_TOOL] = without_hamcp492_descriptor_change(case, descriptors[HAMCP492_TOOL])
    return descriptors
