"""The reviewed HAMCP-632 public descriptor change (2.16.0).

HAMCP-632 names the automation when a trace read is called with the internal
(config) id: ``list_automation_traces`` reports it as ``automation_id`` and
``get_automation_trace`` as ``metadata.automation_id``, and when it cannot,
both say why in ``automation_id_unresolved_reason``. Only two description
sentences change; no input or output schema does. Historical descriptor pins
swap exactly those sentences back, asserting each new one is present once, so
every other byte stays pinned. Undo this first: it is the newest change to
these two tools.
"""

import json

HAMCP632_LIST_TOOL = "list_automation_traces"
HAMCP632_GET_TOOL = "get_automation_trace"
HAMCP632_LIST_OLD = (
    "    Returns an object: automation_id (the entity_id passed, when the\n"
    "    registry knows it, else null), traces, returned, total_available,\n"
)
HAMCP632_LIST_NEW = (
    "    Returns an object: automation_id (the automation's entity_id: the one\n"
    "    passed when the entity registry knows it, or for an internal id the one\n"
    "    the registry maps it to; else null; for an internal id that is not\n"
    "    named, automation_id_unresolved_reason says why: not_in_entity_registry,\n"
    "    ambiguous_in_entity_registry or entity_registry_unavailable), traces,\n"
    "    returned, total_available,\n"
)
HAMCP632_GET_OLD = (
    "    automation_id is the internal id or the entity_id\n"
    "    (automation.<object_id>, resolved through the entity registry and echoed\n"
    "    as metadata.automation_id).\n"
)
HAMCP632_GET_NEW = (
    "    automation_id is the internal id or the entity_id\n"
    "    (automation.<object_id>, resolved through the entity registry).\n"
    "    metadata.automation_id is the automation's entity_id: the one passed when\n"
    "    the entity registry knows it, or for an internal id the one the registry\n"
    "    maps it to; else it is omitted. For an internal id that is not named,\n"
    "    metadata.automation_id_unresolved_reason says why (not_in_entity_registry,\n"
    "    ambiguous_in_entity_registry or entity_registry_unavailable).\n"
)


def _swap(case, descriptor, new, old):
    descriptor = json.loads(json.dumps(descriptor))
    description = descriptor["description"]
    case.assertEqual(description.count(new), 1)
    case.assertEqual(description.count(old), 0)
    descriptor["description"] = description.replace(new, old)
    return descriptor


def without_hamcp632_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-632 change undone where present."""

    descriptors = dict(descriptors)
    if HAMCP632_LIST_TOOL in descriptors:
        descriptors[HAMCP632_LIST_TOOL] = _swap(
            case, descriptors[HAMCP632_LIST_TOOL], HAMCP632_LIST_NEW, HAMCP632_LIST_OLD
        )
    if HAMCP632_GET_TOOL in descriptors:
        descriptors[HAMCP632_GET_TOOL] = _swap(
            case, descriptors[HAMCP632_GET_TOOL], HAMCP632_GET_NEW, HAMCP632_GET_OLD
        )
    return descriptors
