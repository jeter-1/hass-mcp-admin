"""The reviewed HAMCP-677 public descriptor change (2.17.0, unit B2).

HAMCP-677 adds two row fields, ``ieee_address`` and ``node_id``, to
``list_devices`` and names them in its description. No input, default or other
tool changes. Historical descriptor pins undo this first (it is the newest
change to ``list_devices``): the current text must equal the reviewed one
exactly, and is replaced by the text before it, so every other byte stays
pinned.
"""

import json

HAMCP677_TOOLS = ("list_devices",)
HAMCP677_BEFORE = (
    "    effective_area_id (the device's area, else its main-device parent's).\n"
)
HAMCP677_AFTER = (
    "    effective_area_id (the device's area, else its main-device parent's),\n"
    "    ieee_address (a zha identifier, else a zigbee2mqtt identifier's EUI-64,\n"
    "    else the first ieee connection) and node_id (a zwave_js device's node,\n"
    "    as a string); each is null when there is none or the value is not in\n"
    "    a reviewed format.\n"
)


def without_hamcp677_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-677 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP677_AFTER), 1)
    case.assertEqual(description.count(HAMCP677_BEFORE), 0)
    descriptor["description"] = description.replace(HAMCP677_AFTER, HAMCP677_BEFORE)
    return descriptor


def without_hamcp677_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-677 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP677_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp677_descriptor_change(case, name, descriptors[name])
    return descriptors
