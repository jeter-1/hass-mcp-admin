"""The reviewed HAMCP-680 public descriptor change (2.17.0).

HAMCP-680 widens ``get_automation_config``'s metadata: metadata.entity becomes
Core's whole entity registry entry (options filtered, unknown keys named),
metadata.validation adds the automation's validation repair issues, and the
enrichment-notes text names each over-budget note in its drop order and
validation among the fields that are null when not admitted. No input or
output schema changes. Historical descriptor pins undo this first (it is the
newest change to ``get_automation_config``): the current text must equal the
reviewed one exactly and is replaced by the earlier text, so every other byte
stays pinned.
"""

import json

HAMCP680_TOOLS = ("get_automation_config",)
HAMCP680_ANCHOR = (
    "    redacts a value in it, or when it cannot be hashed). metadata.entity is\n"
)
HAMCP680_TEXT = (
    "    the automation's whole entity registry entry as Home Assistant sends it\n"
    "    (options only for the namespaces list_entity_registry serves, with\n"
    "    options_withheld counting the rest; a key this version does not know is\n"
    "    left out with entity_unknown_fields), and metadata.category its\n"
    "    automation category id. metadata.validation lists the automation's\n"
    "    validation issues from Home Assistant's repairs (each issue's id,\n"
    "    severity, translation key and placeholders with the error text, fix and\n"
    "    ignore state, dates and learn_more_url; [] when there is none; null with\n"
    "    validation_unavailable when it cannot be read). metadata.references\n"
    "    lists the entities, devices and areas the config names (up to 50 each),\n"
    "    and metadata.related the items Home Assistant's search/related links to\n"
    "    the automation (up to 50 per type). metadata.enrichment_notes names\n"
    "    anything left out (related_over_budget, references_over_budget,\n"
    "    entity_over_budget, then validation_over_budget: each is dropped in that\n"
    "    order while together they pass 12,000 characters); when the registry\n"
    "    reads are not admitted, entity, category, related and validation are\n"
    "    null with 'enrichment_not_admitted', and the config is still returned.\n"
    "    If the result contains 'use_blueprint', the actual logic lives in the\n"
    "    blueprint — read it with get_blueprint before reasoning about behavior."
)
HAMCP680_EARLIER_TEXT = (
    "    the entity registry row (entity_id, unique_id, platform, categories)\n"
    "    and metadata.category its automation category id. metadata.references\n"
    "    lists the entities, devices and areas the config names (up to 50 each),\n"
    "    and metadata.related the items Home Assistant's search/related links to\n"
    "    the automation (up to 50 per type). metadata.enrichment_notes names\n"
    "    anything left out; when the registry reads are not admitted, entity,\n"
    "    category and related are null with 'enrichment_not_admitted', and the\n"
    "    config is still returned. If the result contains 'use_blueprint', the\n"
    "    actual logic lives in the blueprint — read it with get_blueprint before\n"
    "    reasoning about behavior."
)


def without_hamcp680_descriptor_change(case, name, descriptor):
    """Tool ``name``'s descriptor with the reviewed HAMCP-680 change undone."""

    descriptor = json.loads(json.dumps(descriptor))
    description = descriptor["description"]
    case.assertEqual(description.count(HAMCP680_TEXT), 1)
    case.assertEqual(description.count(HAMCP680_ANCHOR + HAMCP680_TEXT), 1)
    case.assertEqual(description.count(HAMCP680_EARLIER_TEXT), 0)
    descriptor["description"] = description.replace(
        HAMCP680_ANCHOR + HAMCP680_TEXT, HAMCP680_ANCHOR + HAMCP680_EARLIER_TEXT
    )
    return descriptor


def without_hamcp680_descriptor_changes(case, descriptors):
    """``descriptors`` (name -> descriptor) with the HAMCP-680 change undone where present."""

    descriptors = dict(descriptors)
    for name in HAMCP680_TOOLS:
        if name in descriptors:
            descriptors[name] = without_hamcp680_descriptor_change(case, name, descriptors[name])
    return descriptors
