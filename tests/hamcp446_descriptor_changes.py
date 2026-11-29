"""The reviewed HAMCP-446 public descriptor changes (2.12.0, PR A).

HAMCP-446 makes a bounded summary the default view of the three trace gets:
``get_automation_trace`` and ``get_script_trace`` gain optional ``view``
(``summary`` or ``full``, default ``summary``) and ``cursor`` (default empty,
at most 2048 characters) inputs; ``get_trace_snapshot`` gains ``view``;
``list_trace_snapshots`` gains ``include_path`` (default false). Their other
inputs are unchanged; the helper asserts that. The descriptions of those four
tools and of ``list_automation_traces`` (rows now carry the screened trigger
and not_triggered) are rewritten; ``get_automation_trace``'s names the
delegated list's missing step detail (C-9).
Historical descriptor pins replace each description, which must equal the
reviewed 2.12.0 text exactly, with the exact 2.11.0 text and remove exactly
the added inputs, so every other byte stays pinned. Undo this first: the
2.11.0 texts below still hold every earlier reviewed change.
"""

import json

VIEW_PROPERTY = {"default": "summary", "enum": ["summary", "full"], "title": "View", "type": "string"}
CURSOR_PROPERTY = {"default": "", "maxLength": 2048, "title": "Cursor", "type": "string"}
INCLUDE_PATH_PROPERTY = {"default": False, "title": "Include Path", "type": "boolean"}
HAMCP446_ADDED_INPUTS = {
    "get_automation_trace": {"view": VIEW_PROPERTY, "cursor": CURSOR_PROPERTY},
    "get_script_trace": {"view": VIEW_PROPERTY, "cursor": CURSOR_PROPERTY},
    "get_trace_snapshot": {"view": VIEW_PROPERTY},
    "list_trace_snapshots": {"include_path": INCLUDE_PATH_PROPERTY},
}
HAMCP446_DESCRIPTIONS = {
    'get_automation_trace': {
        "2.11.0": (
            'Full step-by-step trace of one automation run: which triggers fired,\n'
            '    how each condition evaluated, and where execution stopped. The single\n'
            '    best debugging tool here. Engineering withholds credential-like and\n'
            '    known-secret values and shortens strings over 2,000 characters; such a\n'
            '    trace is marked partial and names the withheld categories. A value an\n'
            '    automation resolved from !secret is withheld only when it matches a\n'
            '    credential pattern.'
        ),
        "2.12.0": (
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
    },
    'list_automation_traces': {
        "2.11.0": (
            'List recent execution traces for an automation. automation_id is the\n'
            "    internal id (the 'id' attribute, not the entity_id) — get it from\n"
            '    list_automations. Returns run_ids, timestamps, and last_step.\n'
            '    Returns an object: traces, returned, source_truncated and retention. Core\n'
            "    keeps only each automation's newest traces (default 5), so older runs are\n"
            '    not listed.'
        ),
        "2.12.0": (
            'List recent execution traces for an automation. automation_id is the\n'
            "    internal id (the 'id' attribute, not the entity_id) — get it from\n"
            '    list_automations. Returns run_ids, timestamps, and last_step, with each\n'
            "    run's trigger description (credential-screened, at most 200 characters)\n"
            '    and not_triggered.\n'
            '    Returns an object: traces, returned, source_truncated and retention. Core\n'
            "    keeps only each automation's newest traces (default 5), so older runs are\n"
            '    not listed.'
        ),
    },
    'get_script_trace': {
        "2.11.0": (
            "Return one script run's step-by-step trace, sanitized. Read-only.\n"
            '\n'
            "    ``script_id`` is the script's configuration key and ``run_id`` comes\n"
            '    from list_script_traces. Credential-like, known-secret and unverifiable\n'
            '    text is withheld whole and strings over 2,000 characters are shortened;\n'
            '    such a trace is marked partial and names the withheld categories. A trace Home Assistant no longer holds is reported as\n'
            '    not found; there is no fallback.\n'
            '    '
        ),
        "2.12.0": (
            "Return one script run's step-by-step trace, sanitized. Read-only.\n"
            '\n'
            "    ``script_id`` is the script's configuration key and ``run_id`` comes\n"
            '    from list_script_traces. ``view="summary"`` (the default) returns the\n'
            '    branches taken and one bounded row per step, without variable values,\n'
            '    service data or config; a long summary pages, so pass\n'
            '    ``integrity.next_cursor`` until it is null. ``view="full"`` returns the\n'
            '    whole sanitized trace as 2.11.0 did. Credential-like, known-secret and unverifiable\n'
            '    text is withheld whole and strings over 2,000 characters are shortened;\n'
            '    such a trace is marked partial and names the withheld categories. A trace Home Assistant no longer holds is reported as\n'
            '    not found; there is no fallback.\n'
            '    '
        ),
    },
    'get_trace_snapshot': {
        "2.11.0": (
            'Read one stored automation trace snapshot in pages; no Home Assistant call.\n'
            '\n'
            '    The first page carries the run summary, config, blueprint inputs and\n'
            "    context; later pages carry steps in Core's path order. Every page is\n"
            '    re-sanitized on read: a string partly redacted at capture is withheld\n'
            '    whole. The cursor is bound to this caller and ends at a server restart.\n'
            '    '
        ),
        "2.12.0": (
            'Read one stored automation trace snapshot in pages; no Home Assistant call.\n'
            '\n'
            '    view="summary" (the default) returns the trigger, the branches taken and\n'
            '    one bounded row per step, without variable values, service data or\n'
            '    config; pass integrity.next_cursor until it is null. view="full" returns\n'
            '    the stored trace: the first page carries the run summary, config,\n'
            "    blueprint inputs and context; later pages carry steps in Core's path\n"
            '    order; pass page.next_cursor. A cursor opens only the view that issued\n'
            '    it. Every page is re-sanitized on read: a string partly redacted at\n'
            '    capture is withheld whole. The cursor is bound to this caller and ends at\n'
            '    a server restart.\n'
            '    '
        ),
    },
    'list_trace_snapshots': {
        "2.11.0": (
            'List stored automation trace snapshots, newest first; no Home Assistant call.\n'
            '\n'
            "    Shows store usage and each snapshot's origin (manual or trace_watch),\n"
            '    completeness and expiry. The cursor is bound to this caller and ends at a\n'
            '    server restart.\n'
            '    '
        ),
        "2.12.0": (
            'List stored automation trace snapshots, newest first; no Home Assistant call.\n'
            '\n'
            "    Shows store usage and each snapshot's origin (manual or trace_watch),\n"
            "    completeness and expiry. include_path=true adds each row's path\n"
            '    (script_execution, last_step and up to 10 branch choices), read from the\n'
            '    stored record, to find one run among many; a page then holds at most 20\n'
            '    rows and 40,000 bytes. The cursor is bound to this caller and ends at a\n'
            '    server restart.\n'
            '    '
        ),
    },
}
HAMCP446_TOOLS = tuple(HAMCP446_DESCRIPTIONS)


def without_hamcp446_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-446 inputs."""

    schema = json.loads(json.dumps(schema))
    for key, expected in HAMCP446_ADDED_INPUTS.get(name, {}).items():
        case.assertEqual(schema["properties"].pop(key), expected)
        case.assertNotIn(key, schema.get("required", []))
    return schema


def without_hamcp446_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-446 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP446_ADDED_INPUTS:
        if name in schemas:
            schemas[name] = without_hamcp446_inputs(case, name, schemas[name])
    return schemas


def without_hamcp446_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-446 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp446_inputs(case, name, descriptor["inputSchema"])
    texts = HAMCP446_DESCRIPTIONS[name]
    case.assertEqual(descriptor["description"], texts["2.12.0"])
    descriptor["description"] = texts["2.11.0"]
    return descriptor


def without_hamcp446_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-446 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP446_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp446_descriptor_change(case, name, descriptors[name])
    return descriptors
