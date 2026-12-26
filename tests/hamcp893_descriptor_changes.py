"""The reviewed HAMCP-893 public descriptor change (2.21.0).

HAMCP-893 adds one value to ``get_server_health``'s ``detail`` input
(``"operational_administration"``) and three description lines after the
``detail="compact"`` text. No other tool, input, default or output schema
changes. The HAMCP-753 helper undoes this first: it is the newest change to
``get_server_health``.
"""

import json

HAMCP893_TOOLS = ("get_server_health",)
HAMCP893_VALUE = "operational_administration"
HAMCP893_ENUM = ["full", "compact", HAMCP893_VALUE]
HAMCP893_TEXT = (
    "    detail=\"operational_administration\" returns only that section of the full\n"
    "    answer's governance data. A full answer over the size limit can leave the\n"
    "    section out; response_completeness.retrieval then names this read.\n"
)


def without_hamcp893_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-893 value."""

    case.assertIn(name, HAMCP893_TOOLS)
    schema = json.loads(json.dumps(schema))
    detail = schema["properties"]["detail"]
    case.assertEqual(detail["enum"], HAMCP893_ENUM)
    detail["enum"] = [value for value in HAMCP893_ENUM if value != HAMCP893_VALUE]
    return schema


def without_hamcp893_text(case, name, description):
    """Tool ``name``'s description without the HAMCP-893 lines."""

    case.assertIn(name, HAMCP893_TOOLS)
    case.assertEqual(description.count(HAMCP893_TEXT), 1)
    return description.replace(HAMCP893_TEXT, "")
