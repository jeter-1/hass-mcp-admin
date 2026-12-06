"""The reviewed HAMCP-579 public descriptor change.

HAMCP-579 adds the ``missing_service_reference`` value to the
``configuration_integrity_analysis`` ``finding_types`` enum (additive) and one
sentence to its description naming the service-name check. Historical
descriptor pins remove exactly these additions, asserting each is present
once, so every other byte of the old descriptor stays pinned.
"""

import json

HAMCP579_FINDING_TYPE = "missing_service_reference"
HAMCP579_DESCRIPTION_LINES = (
    "    It also reports literal service calls to a service Home Assistant does not\n"
    "    register (missing_service_reference); a templated name is never guessed.\n"
)


def without_hamcp579_finding_type(case, schema):
    """``schema`` (``configuration_integrity_analysis`` parameters) without the HAMCP-579 value."""

    schema = json.loads(json.dumps(schema))
    values = schema["properties"]["finding_types"]["items"]["enum"]
    case.assertEqual(values.count(HAMCP579_FINDING_TYPE), 1)
    values.remove(HAMCP579_FINDING_TYPE)
    return schema


def without_hamcp579_descriptor_change(case, descriptor):
    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp579_finding_type(case, descriptor["inputSchema"])
    case.assertEqual(descriptor["description"].count(HAMCP579_DESCRIPTION_LINES), 1)
    descriptor["description"] = descriptor["description"].replace(HAMCP579_DESCRIPTION_LINES, "")
    return descriptor
