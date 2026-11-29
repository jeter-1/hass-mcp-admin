"""The reviewed HAMCP-346 public descriptor change.

HAMCP-346 widens ``create_configuration_plan``'s ``helper_type`` enum with
six storage-collection helper types, appended after ``input_boolean`` and
``input_number``, and adds the optional ``keep_current_fields`` input (J-5:
at most one item, the constant ``initial``). The description, the other
operation inputs and the required list are unchanged. Historical descriptor
pins remove exactly that change, asserting each added part has the reviewed
shape, so every other byte of the old descriptor stays pinned.
"""

import json

HAMCP346_TOOL = "create_configuration_plan"
HAMCP346_PRIOR_HELPER_TYPES = ["input_boolean", "input_number"]
HAMCP346_ADDED_HELPER_TYPES = [
    "counter",
    "input_button",
    "input_datetime",
    "input_select",
    "input_text",
    "timer",
]
HAMCP346_KEEP_CURRENT_FIELDS_PROPERTY = {
    "items": {"const": "initial", "type": "string"},
    "maxItems": 1,
    "title": "Keep Current Fields",
    "type": "array",
}


def without_hamcp346_descriptor_change(case, descriptor):
    """The ``create_configuration_plan`` descriptor with HAMCP-346 undone."""

    descriptor = json.loads(json.dumps(descriptor))
    operation = descriptor["inputSchema"]["$defs"]["ConfigurationOperation"]
    properties = operation["properties"]
    helper_type = properties["helper_type"]
    case.assertEqual(
        helper_type["enum"],
        HAMCP346_PRIOR_HELPER_TYPES + HAMCP346_ADDED_HELPER_TYPES,
    )
    helper_type["enum"] = list(HAMCP346_PRIOR_HELPER_TYPES)
    case.assertEqual(
        properties.pop("keep_current_fields"), HAMCP346_KEEP_CURRENT_FIELDS_PROPERTY
    )
    case.assertNotIn("keep_current_fields", operation.get("required", []))
    return descriptor


def without_hamcp346_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-346 change undone where present."""

    descriptors = dict(descriptors)
    if HAMCP346_TOOL in descriptors:
        descriptors[HAMCP346_TOOL] = without_hamcp346_descriptor_change(
            case, descriptors[HAMCP346_TOOL]
        )
    return descriptors
