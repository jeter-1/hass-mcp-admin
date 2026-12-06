"""The reviewed HAMCP-615 public descriptor change.

HAMCP-615 adds ``get_audit_log``'s optional ``export`` input (default
``false``, meaning a page) and appends three lines to the description naming
it. ``lines``, ``event``, ``cursor`` and ``summary`` are unchanged; the helper
asserts that. The HAMCP-518 helpers remove this change first, asserting the
added input and lines are present once and have the reviewed shape, so every
other byte of the older descriptor stays pinned.
"""

import json

HAMCP615_TOOL = "get_audit_log"
HAMCP615_EXPORT_PROPERTY = {"default": False, "title": "Export", "type": "boolean"}
HAMCP615_UNCHANGED_PROPERTIES = {
    "event": {"default": "", "title": "Event", "type": "string"},
    "lines": {"default": 50, "title": "Lines", "type": "integer"},
    "cursor": {"default": "", "title": "Cursor", "type": "string"},
    "summary": {"default": False, "title": "Summary", "type": "boolean"},
}
HAMCP615_DESCRIPTION_LINES = (
    "\n"
    "    export=true reads the whole log as one checksummed export: each page's\n"
    "    trailer carries the export id and the sha256 of its rows, and the last\n"
    "    page the record count and the sha256 of all pages in order."
)


def without_hamcp615_inputs(case, schema):
    """``schema`` (``get_audit_log`` parameters) without the HAMCP-615 input."""

    schema = json.loads(json.dumps(schema))
    case.assertEqual(schema["properties"].pop("export"), HAMCP615_EXPORT_PROPERTY)
    case.assertNotIn("export", schema.get("required", []))
    for name, expected in HAMCP615_UNCHANGED_PROPERTIES.items():
        case.assertEqual(schema["properties"][name], expected)
    return schema


def without_hamcp615_descriptor_change(case, descriptor):
    """The ``get_audit_log`` descriptor with the reviewed HAMCP-615 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp615_inputs(case, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP615_DESCRIPTION_LINES), 1)
    case.assertTrue(description.endswith(HAMCP615_DESCRIPTION_LINES))
    descriptor["description"] = description[: -len(HAMCP615_DESCRIPTION_LINES)]
    return descriptor
