"""The reviewed HAMCP-710 public descriptor change (2.17.0, B10).

HAMCP-710 adds five optional inputs to ``render_template``: ``variables``,
``timeout``, ``strict``, ``report_errors`` and ``condition`` (the admin-only
condition test). ``template`` stays a string but is no longer required, since
``condition`` is its alternative. The description gains one paragraph. No
other tool, input, default or output schema changes. Historical descriptor
pins undo this first (it is the newest change to ``render_template``): the
current inputs and text must equal the reviewed ones exactly, and are
removed, so every other byte stays pinned.
"""

import json

HAMCP710_TOOLS = ("render_template",)
HAMCP710_ADDED_INPUTS = {
    "render_template": {
        "variables": {"default": None, "title": "Variables", "type": "object"},
        "timeout": {"default": None, "maximum": 60, "minimum": 1, "title": "Timeout",
                    "type": "integer"},
        "strict": {"default": False, "title": "Strict", "type": "boolean"},
        "report_errors": {"default": False, "title": "Report Errors", "type": "boolean"},
        "condition": {"default": None, "title": "Condition", "type": ["object", "array"]},
    },
}
# ``template`` was required with no default; ``condition`` may replace it.
HAMCP710_OPTIONAL_TEMPLATE = {"default": None, "title": "Template", "type": "string"}
HAMCP710_ANCHOR = "    secret value and names its class under redaction."
HAMCP710_TEXT = (
    "\n"
    "    Optional, with template: variables (an object the template can use),\n"
    "    timeout (1-60 seconds for Core's render, default 3), strict (undefined\n"
    "    variables are errors) and report_errors (true adds warnings, Core's\n"
    "    warning text). Any of them renders once over Home Assistant's websocket;\n"
    "    a failed render is a ha_api_error with reason template_error or\n"
    "    template_execution_timeout, Core's message under provider_reason when\n"
    "    report_errors is true, and template_warnings.\n"
    "    condition (instead of template; ADMIN ONLY: Home Assistant runs it only\n"
    "    for an administrator token) tests one automation condition, or a list,\n"
    "    with optional variables, and returns condition_result (true or false)\n"
    "    and warnings (Core's template errors). A non-admin token is refused with\n"
    "    reason condition_test_admin_required; Core's refusals are\n"
    "    condition_invalid, condition_failed or condition_test_unavailable."
)


def without_hamcp710_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-710 inputs."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP710_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
    case.assertNotIn("required", schema)
    case.assertEqual(schema["properties"]["template"], HAMCP710_OPTIONAL_TEMPLATE)
    schema["properties"]["template"] = {"title": "Template", "type": "string"}
    # Pydantic places required after properties.
    return {key: value for key, value in (("properties", schema.pop("properties")),
                                          ("required", ["template"]), *schema.items())}


def without_hamcp710_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-710 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp710_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP710_TEXT), 1)
    case.assertTrue(description.endswith(HAMCP710_ANCHOR + HAMCP710_TEXT))
    descriptor["description"] = description[: -len(HAMCP710_TEXT)]
    return descriptor


def without_hamcp710_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-710 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP710_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp710_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp710_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-710 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP710_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp710_inputs(case, name, schemas[name])
    return schemas
