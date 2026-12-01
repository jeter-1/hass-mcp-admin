"""The reviewed HAMCP-578 public descriptor changes (2.13.0).

HAMCP-578 (Josh, Q18 b, option 1) adds ``entity_category`` to each
``list_entity_registry`` row. Its description gains one sentence naming the
field, after the filter sentence; ``get_entity``'s description gains one line
pointing callers to ``list_entity_registry`` for it. Neither tool's inputs
change. Historical descriptor pins remove exactly that text, asserting it is
present once, so every other byte stays pinned. Undo this first: it is newer
than every other pinned change to these two descriptions.
"""

import json

HAMCP578_INSERTED_TEXT = {
    "get_entity": "\n    The state has no entity_category; list_entity_registry returns it.",
    "list_entity_registry": (
        "    Each row also has entity_category as Core sends it: null, config or\n"
        "    diagnostic.\n"
    ),
}
# The text each insertion follows; it stays in place.
HAMCP578_ANCHORS = {
    "get_entity": "Get full current state and all attributes for one entity.",
    "list_entity_registry": "    show up. Optional substring filter on entity_id/name.\n",
}
HAMCP578_TOOLS = tuple(HAMCP578_INSERTED_TEXT)


def without_hamcp578_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-578 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    text, anchor = HAMCP578_INSERTED_TEXT[name], HAMCP578_ANCHORS[name]
    description = descriptor["description"]
    case.assertEqual(description.count(text), 1)
    case.assertEqual(description.count(anchor + text), 1)
    descriptor["description"] = description.replace(anchor + text, anchor)
    return descriptor


def without_hamcp578_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-578 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP578_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp578_descriptor_change(case, name, descriptors[name])
    return descriptors
