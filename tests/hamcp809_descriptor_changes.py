"""The reviewed HAMCP-809 (A2) public descriptor change (2.19.0).

HAMCP-809 widens ``create_addon_restart_plan`` from restart only to a closed
action selector: it adds three optional inputs (``action``, default
``restart``; ``acknowledge_version_relation`` and ``changes``, default null)
with their two closed item definitions, and replaces the description with one
that names each action first. No other tool, input, default or output schema
changes. Historical descriptor pins undo this first (it is the only change to
``create_addon_restart_plan``): the current inputs, definitions and text must
equal the reviewed ones exactly, and are removed or restored, so every other
byte stays pinned.
"""

import json

HAMCP809_TOOLS = ("create_addon_restart_plan",)
HAMCP809_ADDED_INPUTS = {
    "create_addon_restart_plan": {
        "acknowledge_version_relation": {
            "anyOf": [
                {
                    "$ref": "#/$defs/AddonVersionAcknowledgement"
                },
                {
                    "type": "null"
                }
            ],
            "default": None
        },
        "action": {
            "default": "restart",
            "enum": [
                "restart",
                "start",
                "stop",
                "update",
                "set_addon_options"
            ],
            "title": "Action",
            "type": "string"
        },
        "changes": {
            "anyOf": [
                {
                    "items": {
                        "$ref": "#/$defs/AddonOptionsChange"
                    },
                    "maxItems": 32,
                    "minItems": 1,
                    "type": "array"
                },
                {
                    "type": "null"
                }
            ],
            "default": None,
            "title": "Changes"
        }
    },
}
HAMCP809_ADDED_DEFS = {
    "create_addon_restart_plan": {
        "AddonOptionsChange": {
            "additionalProperties": False,
            "description": "One option path (keys and list indexes) and its new value.",
            "properties": {
                "path": {
                    "items": {
                        "anyOf": [
                            {
                                "type": "string"
                            },
                            {
                                "type": "integer"
                            }
                        ]
                    },
                    "maxItems": 8,
                    "minItems": 1,
                    "title": "Path",
                    "type": "array"
                },
                "value": {
                    "anyOf": [
                        {
                            "type": "string"
                        },
                        {
                            "type": "boolean"
                        },
                        {
                            "type": "integer"
                        },
                        {
                            "type": "number"
                        }
                    ],
                    "title": "Value"
                }
            },
            "required": [
                "path",
                "value"
            ],
            "title": "AddonOptionsChange",
            "type": "object"
        },
        "AddonVersionAcknowledgement": {
            "additionalProperties": False,
            "description": "The installed_version, latest_version and version_relation read.",
            "properties": {
                "installed_version": {
                    "maxLength": 64,
                    "minLength": 1,
                    "title": "Installed Version",
                    "type": "string"
                },
                "latest_version": {
                    "maxLength": 64,
                    "minLength": 1,
                    "title": "Latest Version",
                    "type": "string"
                },
                "version_relation": {
                    "maxLength": 64,
                    "minLength": 1,
                    "title": "Version Relation",
                    "type": "string"
                }
            },
            "required": [
                "installed_version",
                "latest_version",
                "version_relation"
            ],
            "title": "AddonVersionAcknowledgement",
            "type": "object"
        }
    },
}
HAMCP809_DESCRIPTION = (
    "Propose one action on one exact installed add-on without dispatching it.\n"
    "\n"
    "    action is restart (the default), start, stop, update or set_addon_options.\n"
    "    Each plan needs external administrator approval and apply_change_plan;\n"
    "    dispatch re-reads the add-on, refuses if it changed since planning,\n"
    "    sends once with no fallback, and verifies by read-back. Install,\n"
    "    uninstall, store reloads, proxy requests and arbitrary arguments are\n"
    "    unreachable.\n"
    "\n"
    "    Restart add-on (restart): restarts the add-on. Engineering's own add-on\n"
    "    (\"self\" or its slug) is restarted only through its own self-restart\n"
    "    operation.\n"
    "\n"
    "    Start add-on (start) and stop add-on (stop): start or stop another\n"
    "    add-on. Engineering's own add-on is never started or stopped.\n"
    "\n"
    "    Update add-on (update): updates another add-on. It requires\n"
    "    acknowledge_version_relation, exactly the installed_version,\n"
    "    latest_version and version_relation that ha_get_app reported, and\n"
    "    refuses if Supervisor now reports anything else. The latest version is\n"
    "    as of Supervisor's last store refresh; Engineering never reloads the\n"
    "    store. Engineering first creates its own Home Assistant backup as a\n"
    "    separate step and refuses when Home Assistant cannot make one. Rollback\n"
    "    is by hand from that backup.\n"
    "\n"
    "    Set add-on options (set_addon_options): writes new values for options of\n"
    "    another add-on that ha_get_app include_options shows as writable. It\n"
    "    requires changes, one {path, value} entry per option (at most 32).\n"
    "    Values that may be credentials are never shown or written, and other\n"
    "    options are kept exactly. The add-on is not restarted; the change takes\n"
    "    effect at its next start. Planning runs Supervisor's options validation,\n"
    "    which can send a five-character SHA-1 prefix of each password-typed\n"
    "    value to api.pwnedpasswords.com when Supervisor's password check is on;\n"
    "    Engineering makes no outbound call itself. rollback_change plans a\n"
    "    separately approved restore of the changed values.\n"
    "\n"
    "    Only update takes acknowledge_version_relation and only set_addon_options\n"
    "    takes changes; any other combination is refused before any request.\n"
    "    "
)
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
    case.assertEqual(schema.pop("$defs"), HAMCP809_ADDED_DEFS[name])
    return schema


def without_hamcp809_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-809 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp809_inputs(case, name, descriptor["inputSchema"])
    case.assertEqual(descriptor["description"], HAMCP809_DESCRIPTION)
    descriptor["description"] = HAMCP809_PRIOR_DESCRIPTION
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
