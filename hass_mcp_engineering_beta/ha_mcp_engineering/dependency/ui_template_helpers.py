"""HAMCP-580 (release 2.18.0, B3): UI template helpers for the dependency index.

Josh's D54 (J-B2 "Yes"), architect ruling E3a: the dependency index reads a UI
template helper's configuration from the D29/D31 stored-file read
(:func:`..native_reads.options_reader.read_entry_options`), never from an
options flow. That read is already screened: a withheld value arrives as
``WITHHELD``, and ``data``, titles and every other entry field are never
copied out.

A UI template helper is an entity registry row with platform ``template`` and
a ``config_entry_id``. Core 2026.12.2 (9bb855bb) ``template/helpers.py``
``async_setup_template_entry`` (:264-289) builds the entity from the entry's
options: it drops ``template_type``, merges ``additional_options`` into the top
level and, for the types that pass ``replace_value_template`` (alarm control
panel, cover, event, light, switch), renames ``value_template`` to ``state``.
This module applies the same rule and hands the result to the extractor that
reads YAML template entities.

A helper is counted, never silently dropped, when it cannot be read: the
stored file failed, the entry is not in it (Core saves with a delay), its
options were omitted or cut by the reader's caps, a value was withheld, or its
type is not one Core's config flow offers. Each keeps the template row
``partial``. This module does no I/O.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

from ..native_reads.options_reader import CAUSES, WITHHELD

TEMPLATE_DOMAIN = "template"
SOURCE_PREFIX = "config_entry."
ADDITIONAL_OPTIONS = "additional_options"
# Core 2026.12.2 ``template/config_flow.py`` TEMPLATE_TYPES (:746-767), the menu
# a UI helper's ``template_type`` comes from.
CONFIG_FLOW_TEMPLATE_TYPES = frozenset({
    "alarm_control_panel", "binary_sensor", "button", "climate", "cover",
    "device_tracker", "event", "fan", "image", "light", "lock", "media_player",
    "number", "select", "sensor", "switch", "update", "vacuum", "water_heater",
    "weather",
})
# Core 2026.12.2 platforms whose async_setup_entry passes replace_value_template=True.
REPLACE_VALUE_TEMPLATE_TYPES = frozenset({"alarm_control_panel", "cover", "event", "light", "switch"})
# Failure causes named in a gap: the reader's closed causes and the two of the
# caller (a timed-out or raising read, or a result of another type).
READ_FAILURES = frozenset({*CAUSES, "timeout", "read_failed"})


@dataclass(frozen=True, slots=True)
class UiHelperDocument:
    """One helper's configuration as Core builds it, ready for extraction."""

    source_id: str
    config: dict
    entity_id: str | None
    name: str | None
    #: The helper's platform, whose script fields are walked (HAMCP-580 R1-01).
    template_type: str


def registry_helpers(registry: Iterable[Any]) -> tuple[dict[str, list[Any]], int]:
    """UI template helper config entries with one item per registry row (its
    entity id, or None), and the count of rows whose entry id is not a string.

    A row is a helper row exactly when ``yaml_sources._registry_maps`` counts it
    (platform ``template`` and a truthy ``config_entry_id``), so every counted
    row is either here or in the invalid count.
    """

    helpers: dict[str, list[Any]] = {}
    invalid = 0
    for row in registry:
        if not isinstance(row, dict) or row.get("platform") != TEMPLATE_DOMAIN:
            continue
        entry_id = row.get("config_entry_id")
        if not entry_id:
            continue
        if not isinstance(entry_id, str):
            invalid += 1
            continue
        entity = row.get("entity_id")
        helpers.setdefault(entry_id, []).append(entity if isinstance(entity, str) else None)
    return helpers, invalid


def _replace_withheld(value: Any, constant: str) -> Any:
    """A copy of the screened tree with every ``WITHHELD`` node as ``constant``."""

    if value is WITHHELD:
        return constant
    if isinstance(value, dict):
        return {key: _replace_withheld(item, constant) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_withheld(item, constant) for item in value]
    return value


def core_config(options: dict) -> tuple[str, dict]:
    """``(template_type, config)`` by Core's ``async_setup_template_entry`` rule."""

    config = dict(options)
    template_type = config.pop("template_type", None)
    additional = config.pop(ADDITIONAL_OPTIONS, None)
    if additional:
        if isinstance(additional, dict):
            config = {**config, **additional}
        else:
            config[ADDITIONAL_OPTIONS] = additional
    if template_type in REPLACE_VALUE_TEMPLATE_TYPES and "value_template" in config:
        config["state"] = config.pop("value_template")
    return template_type, config


def ui_helper_documents(
    options_read: Any,
    helpers: dict[str, list[Any]],
    *,
    registry_complete: bool,
    reference_withheld: str,
    gaps: Counter,
) -> list[UiHelperDocument]:
    """The readable helpers, in entry-id order; every unread one is counted in ``gaps``.

    ``options_read`` is None when no read was made: each helper registry row is
    then counted ``ui_template_helpers_not_read``. A failed read counts the
    same, plus one ``ui_template_helper_options_<cause>``. The per-entry gaps
    below count config entries.
    """

    if not helpers:
        return []
    if options_read is None or getattr(options_read, "status", None) != "read":
        gaps["ui_template_helpers_not_read"] += sum(len(rows) for rows in helpers.values())
        if options_read is not None:
            cause = getattr(options_read, "cause", None)
            gaps[f"ui_template_helper_options_{cause if cause in READ_FAILURES else 'read_failed'}"] += 1
        return []
    entries = options_read.entries
    documents: list[UiHelperDocument] = []
    for entry_id in sorted(helpers):
        stored = entries.get(entry_id)
        if stored is None:
            gaps["ui_template_helper_not_stored"] += 1
            continue
        if stored.domain != TEMPLATE_DOMAIN:
            gaps["ui_template_helper_domain_mismatch"] += 1
            continue
        if stored.omitted or not isinstance(stored.options, dict):
            gaps["ui_template_helper_options_omitted"] += 1
            continue
        template_type, config = core_config(stored.options)
        if not isinstance(template_type, str) or template_type not in CONFIG_FLOW_TEMPLATE_TYPES:
            gaps["ui_template_helper_type_unknown"] += 1
            continue
        if stored.truncated:
            gaps["ui_template_helper_options_truncated"] += 1
        if stored.redacted:
            gaps["ui_template_helper_values_withheld"] += stored.redacted
        rows = helpers[entry_id]
        entity = rows[0] if registry_complete and len(rows) == 1 else None
        name = config.get("name") if isinstance(config.get("name"), str) else None
        documents.append(UiHelperDocument(
            f"{SOURCE_PREFIX}{entry_id}", _replace_withheld(config, reference_withheld), entity, name,
            template_type,
        ))
    return documents
