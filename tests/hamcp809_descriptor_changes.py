"""The public descriptor change of ``create_addon_restart_plan`` since beta.23.

HAMCP-860 A2 (release 2.21.0) adds exactly ``additionalProperties: false``: an
argument the tool does not offer is refused, not dropped.  The description,
inputs and defaults are those of beta.23 (D124b), so the reviewed added inputs
below are empty.  The helpers check that difference and undo it, so the
historical descriptor pins still compare everything else.
"""

import json

HAMCP809_TOOLS = ("create_addon_restart_plan",)
HAMCP809_ADDED_INPUTS: dict[str, dict] = {"create_addon_restart_plan": {}}
HAMCP809_PRIOR_DESCRIPTION = (
    "Propose restarting one exact installed add-on without dispatching it.\n"
    "\n"
    "    The provider argument is fixed to action=restart for the exact planned\n"
    "    slug. Start, stop, install, uninstall, update, options mutation, proxy\n"
    "    requests, and arbitrary arguments are unreachable.\n"
    "    "
)


def without_hamcp809_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-809 inputs."""

    schema = json.loads(json.dumps(schema))
    case.assertIs(schema.pop("additionalProperties"), False)
    for field, expected in HAMCP809_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    case.assertNotIn("$defs", schema)
    return schema


def without_hamcp809_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-809 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp809_inputs(case, name, descriptor["inputSchema"])
    case.assertEqual(descriptor["description"], HAMCP809_PRIOR_DESCRIPTION)
    return descriptor


def without_hamcp809_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-809 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP809_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp809_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp809_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-809 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP809_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp809_inputs(case, name, schemas[name])
    return schemas
