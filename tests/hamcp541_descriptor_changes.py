"""The reviewed HAMCP-541 public descriptor changes (2.13.0).

HAMCP-541 (Josh, Q19 a and Q27 b) serves two delegated reads natively.
``get_entity``'s description gains the lines naming the local-time copies and
metadata.home_assistant_timezone, after its HAMCP-578 line.
``get_automation_config``'s description replaces "by internal id." with the
entity_id form, its two-read path and metadata.config_source; the blueprint
sentence after it is reflowed. Neither tool's inputs change. Historical
descriptor pins put back exactly the earlier text, asserting the new text is
present once, so every other byte stays pinned. Undo this first: it is newer
than every other pinned change to these two descriptions, HAMCP-578 included.
"""

import json

HAMCP541_REPLACED_TEXT = {
    "get_entity": (
        "\n    last_changed, last_updated and last_reported stay in UTC as Core sends\n"
        "    them; next to each is a copy in Home Assistant's local time\n"
        "    (last_changed_local and so on), and metadata.home_assistant_timezone\n"
        "    names the zone. When the zone cannot be read, the copies are absent and\n"
        "    home_assistant_timezone is null.",
        "",
    ),
    "get_automation_config": (
        " or by entity_id (automation.<object_id>).\n"
        "    An internal id reads the stored config file. An entity_id takes two\n"
        "    reads: first the config Home Assistant has loaded, then, when that\n"
        "    carries an id, the stored config under that id, which is returned (a\n"
        "    blueprint automation keeps its 'use_blueprint'). When the loaded config\n"
        "    has no id (or one that is not a valid internal id), or no stored config\n"
        "    exists under it (a YAML automation), the loaded config is returned: a\n"
        "    blueprint automation then comes back expanded without 'use_blueprint',\n"
        "    and a just-saved edit can briefly lag until Home Assistant reloads.\n"
        "    metadata.config_source says which was returned: 'stored' or 'loaded'.\n"
        "    metadata.automation_id echoes the identifier passed. If the result\n"
        "    contains 'use_blueprint', the actual logic lives in the blueprint — read\n"
        "    it with get_blueprint before",
        ". If the result contains 'use_blueprint', the\n"
        "    actual logic lives in the blueprint — read it with get_blueprint before\n"
        "   ",
    ),
}
# The text each replacement follows; it stays in place.
HAMCP541_ANCHORS = {
    "get_entity": "    The state has no entity_category; list_entity_registry returns it.",
    "get_automation_config": "    automation, by internal id",
}
HAMCP541_TOOLS = tuple(HAMCP541_REPLACED_TEXT)


def without_hamcp541_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-541 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    new, old = HAMCP541_REPLACED_TEXT[name]
    anchor = HAMCP541_ANCHORS[name]
    description = descriptor["description"]
    case.assertEqual(description.count(new), 1)
    case.assertEqual(description.count(anchor + new), 1)
    descriptor["description"] = description.replace(anchor + new, anchor + old)
    return descriptor


def without_hamcp541_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-541 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP541_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp541_descriptor_change(case, name, descriptors[name])
    return descriptors
