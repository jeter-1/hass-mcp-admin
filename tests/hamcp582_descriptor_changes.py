"""The reviewed HAMCP-582 public descriptor changes (2.14.0).

HAMCP-582 (Josh, sheet B6) widens ``get_entity`` to a list of up to 50
entity_ids with ``fields`` and ``attribute_keys`` projections: ``entity_id``
becomes a string or a list of strings, two optional inputs are added, the
first sentence names the list form and paragraphs on the list reply and the
projections follow the timezone text. ``get_automation_config`` keeps its one
input; its metadata.automation_id sentence is replaced by the resolved
entity_id, config hash, entity row, category, references, related and
enrichment-notes text, and the blueprint sentence after it is reflowed.
Historical descriptor pins put back exactly the earlier text and inputs,
asserting each change is present once, so every other byte stays pinned.
Undo this first: it is newer than every other pinned change to these two
descriptors, HAMCP-541 included.
"""

import json

STRING_OR_STRING_LIST = [{"type": "string"}, {"items": {"type": "string"}, "type": "array"}]

HAMCP582_ADDED_INPUTS = {
    "get_entity": {
        "fields": {"anyOf": [*STRING_OR_STRING_LIST, {"type": "null"}], "default": None,
                   "title": "Fields"},
        "attribute_keys": {"anyOf": [*STRING_OR_STRING_LIST, {"type": "null"}],
                           "default": None, "title": "Attribute Keys"},
    },
    "get_automation_config": {},
}
# entity_id was a plain string; a list of entity_ids is now accepted.
HAMCP582_CHANGED_INPUTS = {
    "get_entity": {
        "entity_id": ({"anyOf": STRING_OR_STRING_LIST, "title": "Entity Id"},
                      {"title": "Entity Id", "type": "string"}),
    },
}
# (anchor, new text, earlier text); the anchor stays in place.
HAMCP582_REPLACED_TEXT = {
    "get_entity": (
        (
            "Get full current state and all attributes for one entity",
            ", or for a\n    list of up to 50 entity_ids (duplicates read once).\n",
            ".\n",
        ),
        (
            "    home_assistant_timezone is null.",
            " metadata.timestamp_format and\n"
            "    metadata.note say which of the two applies.\n"
            "    A list returns data {success, count, states: {entity_id: state}}; ids\n"
            "    that do not exist are listed in errors as {entity_id} with partial\n"
            "    true. When none exists the call fails with entity_not_found, naming the\n"
            "    missing ids in details.entity_ids.\n"
            "    fields keeps only those top-level keys of each state (a list, a JSON\n"
            "    array string or a comma-separated string; a timestamp keeps its _local\n"
            "    copy). attribute_keys keeps only those keys of attributes, and applies\n"
            "    only when fields is unset or includes 'attributes'; a warning says when\n"
            "    it had no effect.",
            "",
        ),
    ),
    "get_automation_config": (
        (
            "    metadata.automation_id ",
            "is the automation's entity_id: the one passed,\n"
            "    or the one the entity registry holds for an internal id (the internal id\n"
            "    itself when that cannot be resolved). metadata.config_hash is the\n"
            "    16-character config hash of the stored config (null, with\n"
            "    config_hash_unavailable_reason 'loaded_config', 'redacted' or\n"
            "    'unhashable', when the loaded config was returned, when the reply\n"
            "    redacts a value in it, or when it cannot be hashed). metadata.entity is\n"
            "    the entity registry row (entity_id, unique_id, platform, categories)\n"
            "    and metadata.category its automation category id. metadata.references\n"
            "    lists the entities, devices and areas the config names (up to 50 each),\n"
            "    and metadata.related the items Home Assistant's search/related links to\n"
            "    the automation (up to 50 per type). metadata.enrichment_notes names\n"
            "    anything left out; when the registry reads are not admitted, entity,\n"
            "    category and related are null with 'enrichment_not_admitted', and the\n"
            "    config is still returned. If the result contains 'use_blueprint', the\n"
            "    actual logic lives in the blueprint — read it with get_blueprint before\n"
            "    reasoning about behavior.",
            "echoes the identifier passed. If the result\n"
            "    contains 'use_blueprint', the actual logic lives in the blueprint — read\n"
            "    it with get_blueprint before reasoning about behavior.",
        ),
    ),
}
HAMCP582_TOOLS = tuple(HAMCP582_REPLACED_TEXT)


def without_hamcp582_inputs(case, name, schema):
    """Tool ``name``'s parameters schema without the HAMCP-582 input changes."""

    schema = json.loads(json.dumps(schema))
    for field, expected in HAMCP582_ADDED_INPUTS[name].items():
        case.assertEqual(schema["properties"].pop(field), expected)
        case.assertNotIn(field, schema.get("required", []))
    for field, (new, old) in HAMCP582_CHANGED_INPUTS.get(name, {}).items():
        case.assertEqual(schema["properties"][field], new)
        schema["properties"][field] = old
    return schema


def without_hamcp582_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-582 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    descriptor["inputSchema"] = without_hamcp582_inputs(case, name, descriptor["inputSchema"])
    description = descriptor["description"]
    for anchor, new, old in HAMCP582_REPLACED_TEXT[name]:
        case.assertEqual(description.count(new), 1)
        case.assertEqual(description.count(anchor + new), 1)
        description = description.replace(anchor + new, anchor + old)
    descriptor["description"] = description
    return descriptor


def without_hamcp582_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-582 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP582_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp582_descriptor_change(case, name, descriptors[name])
    return descriptors


def without_hamcp582_schema_changes(case, schemas):
    """``schemas`` (name -> parameters) with the HAMCP-582 inputs undone where present."""

    schemas = dict(schemas)
    for name in HAMCP582_TOOLS:
        if name in schemas:
            schemas[name] = without_hamcp582_inputs(case, name, schemas[name])
    return schemas
