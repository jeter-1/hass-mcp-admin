"""The HAMCP-809 public descriptor change (2.19.0): none (D123b, D124b).

2.19 ships the beta.23 add-on surface (D124b).  ``create_addon_restart_plan``
keeps its beta.23 description, inputs and defaults exactly, with no ``action``
input, so the reviewed added inputs below are empty.  The helpers stay so the
historical descriptor pins still check the beta.23 description and the absence
of item definitions.  The wider action selector returns with HAMCP-860.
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
