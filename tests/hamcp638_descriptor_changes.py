"""The reviewed HAMCP-638 public descriptor change.

HAMCP-638 moves ``control_power`` and ``control_helper`` from the internal
ha-mcp to Home Assistant Core, so the first line of each description no longer
says the call goes through Engineering's internal ha-mcp.  Input schemas and
annotations are unchanged.  Historical descriptor pins restore exactly that
phrase, asserting the new text is present once, so every other byte of the old
descriptor stays pinned.
"""

import json

HAMCP638_NEW = "through Home Assistant Core."
HAMCP638_OLD = "through Engineering's internal ha-mcp."
HAMCP638_TOOLS = ("control_power", "control_helper")


def without_hamcp638_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-638 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP638_TOOLS:
        if name in descriptors:
            descriptor = json.loads(json.dumps(descriptors[name]))
            case.assertEqual(descriptor["description"].count(HAMCP638_NEW), 1)
            case.assertEqual(descriptor["description"].count(HAMCP638_OLD), 0)
            descriptor["description"] = descriptor["description"].replace(HAMCP638_NEW, HAMCP638_OLD)
            descriptors[name] = descriptor
    return descriptors
