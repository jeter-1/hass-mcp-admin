"""Sequential fixed Core reads with fail-closed projection (HAMCP-481 W2;
HAMCP-501 W6 S1: no automation, script or scene body read; HAMCP-447:
dashboard configurations are scored as they are read, then dropped).

A ``CoreReadSession`` is opened for a declared set of reads from
``core_contracts.READS``. Opening it checks the Core route authority of
exactly those reads' requirements; every read re-checks that the authority
(route generation and observed Core version) is unchanged before and after
it is dispatched. A change, or a read that was not declared, refuses the
whole session; nothing falls back.

Each reply is projected through its fixed shape. A wrong top-level shape is
an ``unavailable`` result. A malformed or duplicate row is dropped, and a
field that is absent or of the wrong kind becomes ``INVALID``; either makes
the result ``partial`` with a closed reason. Exception text and provider
values never enter a result or a source record.

A dashboard configuration is never projected or kept: ``dashboard_configs``
hands each body to the caller's scorer and keeps only the score. The caller
chooses which dashboards are read (``search/dashboards.py``); a YAML
dashboard is never one of them.

Replies are not sanitized here; the caller that builds a client-visible
envelope sanitizes it, as every Engineering tool does.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Mapping

from ..clients.paths import rest_path
from ..clients.rest import ExpectedHttpStatus
from ..entity_ids import STRICT_ENTITY_ID
from ..errors import (
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..observability import METRICS
from ..request_context import current_caller_id, current_telemetry
from . import core_contracts as c


_PERSON_SOURCES = ("storage", "config")
# The fields of Core's calendar event (``CalendarEvent``). HAMCP-678: Core
# 2026.12.2 ``api_event_dict_factory`` keeps None values, so ``status`` is on
# every event (``confirmed``, ``tentative`` or null).
_CALENDAR_EVENT_KEYS = frozenset({
    "start", "end", "summary", "description", "location", "uid", "recurrence_id", "rrule", "status"})
# The keys of a stored scene configuration Core's scene platform schema names;
# since HAMCP-681 any other key is returned too, in ``other_keys``.
_SCENE_CONFIG_KEYS = frozenset({"id", "name", "icon", "entities", "metadata"})


# Core 2026.12.0 ``zwave_js`` ``node_status``: the reply keys, the two ha-mcp
# keeps beside the seven it returns being ``ready`` and ``has_firmware_update_cc``.
_ZWAVE_STATUS_KEYS = frozenset({
    "node_id", "is_routing", "status", "is_secure", "ready", "zwave_plus_version",
    "highest_security_class", "is_controller_node", "has_firmware_update_cc"})


# HAMCP-601 (D32), HAMCP-319 field cuts for ``matter/node_diagnostics``.
MATTER_LABEL_CHARS = 64
MATTER_MAX_FABRICS = 32
MATTER_MAX_ADDRESSES = 16
# One line decides what is withheld beyond the Thread-address rule: HAMCP-319
# passes ``mac_address`` and a Wi-Fi ``network_name``; add either name here to
# withhold it.
MATTER_WITHHELD_FIELDS: frozenset[str] = frozenset()
_MATTER_KEYS = frozenset({"node_id", "network_type", "node_type", "network_name", "ip_adresses",
                          "ip_addresses", "mac_address", "available", "active_fabrics",
                          "active_fabric_index"})
_MATTER_FABRIC_KEYS = ("fabric_index", "fabric_id", "vendor_id", "vendor_name", "fabric_label")


class _Invalid:
    """A present field whose value does not match the fixed shape."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "INVALID"


INVALID = _Invalid()


@dataclass(frozen=True, slots=True)
class ReadResult:
    """One read's closed outcome and its projected value.

    ``observed`` is set only on ``inventory_bound_exceeded``: the length of
    the list Core returned, whose body is withheld (design section 6.3).
    """

    read: str
    status: str
    reason: str | None = None
    value: Any = None
    partial: tuple[str, ...] = ()
    dropped: int = 0
    items: MappingProxyType = field(default_factory=lambda: MappingProxyType({}))
    observed: int | None = None
    # HAMCP-599: ``todo_items`` only; each kept item's fields and the names of
    # its fields withheld as invalid, in Core's order.
    entries: tuple = ()
    # HAMCP-683: ``entity_exposure_entries`` only; the entry's ``area_id``,
    # ``device_id`` and ``labels``, each ``INVALID`` when absent or of the
    # wrong kind. Never part of ``value``.
    placement: Any = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def rest_route(name: str, *values: str):
    """The route of a fixed REST read, from a literal ``rest_path`` template.

    The HAMCP-200 path-safety scan allows a route template only as a literal
    ``rest_path`` argument, so the table's REST ``command`` is descriptive.
    """

    if name == "states" and not values:
        return rest_path("/states")
    if name == "state_rows" and not values:
        # HAMCP-591: the same route, kept whole for the native group list.
        return rest_path("/states")
    if name == "calendar_events" and len(values) == 3:
        # HAMCP-645: one calendar's events in one window, read only (GET).
        entity_id, start, end = c.calendar_events_arguments(*values)
        return rest_path("/calendars/{}", entity_id, kinds=("entity_id",),
                         query=(("start", start), ("end", end)))
    if name == "scene_config" and len(values) == 1:
        # HAMCP-645: one scene's stored configuration, read only (GET).
        return rest_path("/config/scene/config/{}", c.scene_config_argument(values[0]))
    raise c.CoreReadError("invalid_arguments")


def _unavailable(read: str, reason: str) -> ReadResult:
    return ReadResult(read, c.UNAVAILABLE,
                      reason if reason in c.UNAVAILABLE_REASONS else "source_unavailable")


def _finished(read: str, value: Any, partial: set[str], dropped: int = 0, items=None,
              entries: tuple = ()) -> ReadResult:
    if not partial <= c.PARTIAL_REASONS:
        # Only the closed vocabulary leaves this module.
        partial = (partial & c.PARTIAL_REASONS) | {"field_drift"}
    return ReadResult(read, c.PARTIAL if partial else c.COMPLETE, None, value,
                      tuple(sorted(partial)), dropped,
                      MappingProxyType(dict(items or {})), entries=entries)


def _kind_valid(kind: str, value: Any) -> bool:
    if kind == c.STR:
        return type(value) is str
    if kind == c.OPTIONAL_STR:
        return value is None or type(value) is str
    if kind == c.STR_LIST:
        return type(value) is list and all(type(item) is str for item in value)
    if kind == c.MAPPING:
        return type(value) is dict
    if kind == c.BOOL:
        return type(value) is bool
    if kind == c.OPTIONAL_INT:
        return value is None or type(value) is int
    if kind == c.OPTIONAL_BOOL:
        return value is None or type(value) is bool
    if kind == c.OPTIONAL_MAPPING:
        return value is None or type(value) is dict
    raise AssertionError(kind)


def _row_key_valid(read: c.CoreRead, value: Any) -> bool:
    pattern = STRICT_ENTITY_ID if read.key == "entity_id" else c.ROW_ID
    return type(value) is str and pattern.fullmatch(value) is not None


def project_rows(name: str, raw: Any) -> ReadResult:
    """A list read, keyed by row identity in Core's order."""

    read = c.READS[name]
    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > c.MAX_ITEMS:
        # The body is withheld; only its length is reported.
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    fields = c.ROW_FIELDS[name]
    optional = c.OPTIONAL_FIELDS.get(name, frozenset())
    rows: dict[str, dict] = {}
    partial: set[str] = set()
    dropped = 0
    for row in raw:
        identity = row.get(read.key) if type(row) is dict else None
        if not _row_key_valid(read, identity):
            partial.add("malformed_rows")
            dropped += 1
            continue
        if identity in rows:
            # Never a guess between two rows that claim one identity.
            partial.add("duplicate_rows")
            dropped += 1
            continue
        projected = dict(row) if name in c.WHOLE_ROWS else {read.key: identity}
        for field_name, kind in fields.items():
            if field_name not in row:
                if field_name not in optional:
                    projected[field_name] = INVALID
                    partial.add("field_drift")
                continue
            value = row[field_name]
            if not _kind_valid(kind, value):
                projected[field_name] = INVALID
                partial.add("field_drift")
            else:
                projected[field_name] = tuple(value) if kind == c.STR_LIST else value
        rows[identity] = projected
    if raw and not rows:
        # A populated reply with no usable row is a changed shape, not an
        # empty inventory.
        return _unavailable(name, "invalid_response")
    return _finished(name, MappingProxyType(rows), partial, dropped)


def project_related(outcome: Any) -> ReadResult:
    """One ``search/related`` batch outcome: the modelled buckets only."""

    name = "search_related"
    if type(outcome) is not tuple or len(outcome) != 2:
        return _unavailable(name, "invalid_response")
    ok, value = outcome
    if ok is not True:
        return _unavailable(name, "command_failed")
    if type(value) is not dict:
        return _unavailable(name, "invalid_response")
    buckets: dict[str, Any] = {}
    partial: set[str] = set()
    for item_type, items in value.items():
        if item_type not in c.CORE_RELATED_TYPES:
            partial.add("field_drift")
        elif item_type not in c.RELATED_TYPES:
            continue
        elif type(items) is list and all(type(item) is str and c.ROW_ID.fullmatch(item) for item in items):
            buckets[item_type] = tuple(items)
        else:
            buckets[item_type] = INVALID
            partial.add("field_drift")
    return _finished(name, MappingProxyType(buckets), partial)


def _aliases(entry: dict) -> Any:
    """String aliases only; ``None`` is Core's computed-name sentinel."""

    aliases = entry.get("aliases")
    if type(aliases) is not list or not all(item is None or type(item) is str for item in aliases):
        return INVALID
    return tuple(item for item in aliases if type(item) is str)


def project_entries(chunk: tuple[str, ...], raw: Any) -> tuple[dict[str, Any], set[str]] | None:
    """One ``get_entries`` chunk; ``None`` when the reply is not a mapping."""

    if type(raw) is not dict:
        return None
    entries: dict[str, Any] = {}
    partial: set[str] = set()
    if not set(raw) <= set(chunk):
        partial.add("field_drift")
    for entity_id in chunk:
        if entity_id not in raw:
            partial.add("field_drift")
            continue
        entry = raw[entity_id]
        if entry is None:
            # Core has no registry entry for this entity.
            entries[entity_id] = None
        elif type(entry) is not dict:
            entries[entity_id] = INVALID
            partial.add("field_drift")
        else:
            aliases = _aliases(entry)
            if aliases is INVALID:
                partial.add("field_drift")
            entries[entity_id] = MappingProxyType({"aliases": aliases})
    return entries, partial


def _reduced(name: str, row: dict, partial: set[str]) -> dict:
    """``row`` reduced to the read's ``ROW_FIELDS``; a required field that is
    absent, or any field of the wrong kind, is ``INVALID``."""

    optional = c.OPTIONAL_FIELDS.get(name, frozenset())
    projected: dict[str, Any] = {}
    for field_name, kind in c.ROW_FIELDS[name].items():
        if field_name not in row:
            if field_name not in optional:
                projected[field_name] = INVALID
                partial.add("field_drift")
            continue
        value = row[field_name]
        if _kind_valid(kind, value):
            projected[field_name] = value
        else:
            projected[field_name] = INVALID
            partial.add("field_drift")
    return projected


def project_listed(name: str, raw: Any) -> ReadResult:
    """HAMCP-591: a list read whose rows may have no identity (a YAML
    dashboard resource), kept in Core's order. A row that is not a mapping is
    dropped and leaves None in its place, so a row's index stays its
    position in Core's reply; the caller decides each row's identity."""

    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    rows: list[Any] = []
    partial: set[str] = set()
    dropped = 0
    for row in raw:
        if type(row) is not dict:
            partial.add("malformed_rows")
            dropped += 1
            rows.append(None)
            continue
        rows.append(MappingProxyType(_reduced(name, row, partial)))
    if raw and dropped == len(raw):
        return _unavailable(name, "invalid_response")
    return _finished(name, tuple(rows), partial, dropped)


def project_info(name: str, raw: Any) -> ReadResult:
    """HAMCP-591: one mapping reduced to its ``ROW_FIELDS``."""

    if type(raw) is not dict:
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    return _finished(name, MappingProxyType(_reduced(name, raw, partial)), partial)


def _should_expose(options: Any, assistant: str) -> Any:
    """One assistant's stored ``should_expose``: ``None`` when nothing is
    stored, ``INVALID`` when what is stored is not a bool."""

    settings = options.get(assistant)
    if settings is None:
        return None
    if type(settings) is not dict:
        return INVALID
    if "should_expose" not in settings:
        return None
    value = settings["should_expose"]
    return value if type(value) is bool else INVALID


def _exposure_result(name: str, entry: Any, partial: set[str]) -> ReadResult:
    """One entity's stored exposure from its ``get_entries`` entry."""

    if entry is None:
        return _finished(name, None, partial)
    if type(entry) is not dict:
        return _unavailable(name, "invalid_response")
    # Core 2026.11.3 always sends ``options`` (``helpers/entity_registry.py``
    # 420); an absent or wrong-kind value is drift, never "nothing stored".
    options = entry.get("options")
    if type(options) is not dict:
        partial.add("field_drift")
        settings = {assistant: INVALID for assistant in c.EXPOSURE_ASSISTANTS}
    else:
        settings = {assistant: _should_expose(options, assistant)
                    for assistant in c.EXPOSURE_ASSISTANTS}
        if any(value is INVALID for value in settings.values()):
            partial.add("field_drift")
    return replace(_finished(name, MappingProxyType(settings), partial), placement=_placement(entry))


def _placement(entry: dict) -> MappingProxyType:
    """HAMCP-683: where a registry entry sits. Core 2026.12.2 always sends
    the three keys (``helpers/entity_registry.py`` ``extended_dict``); the
    caller decides what an ``INVALID`` one withholds."""

    placement: dict[str, Any] = {}
    for key in ("area_id", "device_id"):
        value = entry.get(key, INVALID)
        placement[key] = value if value is None or type(value) is str else INVALID
    labels = entry.get("labels", INVALID)
    placement["labels"] = (tuple(labels) if type(labels) is list and all(type(item) is str for item in labels)
                           else INVALID)
    return MappingProxyType(placement)


def project_exposure(entity_id: str, raw: Any) -> ReadResult:
    """HAMCP-591: one ``get_entries`` reply reduced to each known assistant's
    stored ``should_expose``. The value is ``None`` when Core has no registry
    entry for the entity; nothing else of the entry is kept."""

    name = "entity_exposure_entries"
    if type(raw) is not dict or entity_id not in raw:
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    if set(raw) != {entity_id}:
        partial.add("field_drift")
    return _exposure_result(name, raw[entity_id], partial)


def project_exposure_chunk(chunk: tuple[str, ...], raw: Any) -> dict[str, ReadResult]:
    """HAMCP-634: one ``get_entries`` reply for ``chunk``, reduced per entity
    exactly as ``project_exposure`` reduces a one-entity reply. An id the reply
    lacks is unavailable alone; an id the chunk did not ask for is drift for
    every id in the chunk."""

    name = "entity_exposure_entries"
    if type(raw) is not dict:
        return {entity_id: _unavailable(name, "invalid_response") for entity_id in chunk}
    drift = not set(raw) <= set(chunk)
    return {entity_id: (_exposure_result(name, raw[entity_id], {"field_drift"} if drift else set())
                        if entity_id in raw else _unavailable(name, "invalid_response"))
            for entity_id in chunk}


def project_exposed_entities(raw: Any) -> ReadResult:
    """HAMCP-683: Core's ``homeassistant/expose_entity/list`` reply, keyed by
    strict entity id; each known assistant's value is ``True`` or ``False``
    as sent, ``None`` when absent and ``INVALID`` when not a bool. Core sends
    only true values (``ws_list_exposed_entities`` 586-611), so ``None`` is
    "not true", never "false". A key that is not a strict entity id is
    dropped and counted; an entity whose value is not a mapping has every
    assistant ``INVALID``."""

    name = "exposed_entities"
    if type(raw) is not dict or type(raw.get("exposed_entities")) is not dict:
        return _unavailable(name, "invalid_response")
    listed = raw["exposed_entities"]
    if len(listed) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(listed))
    partial: set[str] = set() if set(raw) == {"exposed_entities"} else {"field_drift"}
    entities: dict[str, MappingProxyType] = {}
    dropped = 0
    for entity_id, settings in listed.items():
        if type(entity_id) is not str or STRICT_ENTITY_ID.fullmatch(entity_id) is None:
            partial.add("field_drift")
            dropped += 1
            continue
        if type(settings) is not dict:
            partial.add("field_drift")
            entities[entity_id] = MappingProxyType(dict.fromkeys(c.EXPOSURE_ASSISTANTS, INVALID))
            continue
        if not set(settings) <= set(c.EXPOSURE_ASSISTANTS):
            partial.add("field_drift")
        values = {}
        for assistant in c.EXPOSURE_ASSISTANTS:
            value = settings.get(assistant)
            if value is not None and type(value) is not bool:
                partial.add("field_drift")
                value = INVALID
            values[assistant] = value
        entities[entity_id] = MappingProxyType(values)
    return _finished(name, MappingProxyType(entities), partial, dropped)


# HAMCP-599: the items one list keeps; the rest are counted, not returned.
TODO_ITEMS_KEPT = 15
# HAMCP-599 (Codex #641 r2 R641-02): the most JSON bytes one list's kept items
# may take. JSON escapes non-ASCII text (a CJK character is 6 bytes, a
# supplementary one 12), so the item cap alone cannot keep a list row under the
# reply limit; trailing items are dropped (counted, ``dropped``) until the
# rest fit. The size is measured as the reply measures it: ``json.dumps``
# characters with ``ensure_ascii``, each text field as the shared sanitizer
# returns it (``_TODO_TEXT_CHARS`` characters, then its ``...<truncated>``
# suffix; tests pin both to the sanitizer). 30 000 leaves one list row inside
# the default 60 000-byte reply with its envelope; a deployment that lowers
# ``response_size_limit`` below about 35 000 can still omit a maximal row by
# name (``omitted_ids``), as before.
TODO_ITEMS_MAX_BYTES = 30_000
_TODO_TEXT_CHARS = 1024
_TODO_TRUNCATION_SUFFIX = "...<truncated>"


def _json_text_bytes(text: str) -> int:
    """The characters ``json.dumps`` (``ensure_ascii``) writes for ``text``,
    quotes included: a printable ASCII character is 1, a quote, backslash or
    short-escaped control 2, any other BMP character 6, a supplementary one
    12. Counted here, not by importing ``json``, because this module's imports
    are pinned (``ReachabilityTests``); a test checks it against
    ``json.dumps``."""

    size = 2
    for character in text:
        code = ord(character)
        if code > 0xFFFF:
            size += 12
        elif character in '"\\\n\r\t\b\f':
            size += 2
        elif 0x20 <= code <= 0x7E:
            size += 1
        else:
            size += 6
    return size


def _todo_entry_bytes(fields: dict[str, Any]) -> int:
    """The compact JSON size of one kept item as the reply will carry it
    (plus its separating comma)."""

    size = 2 + len(fields) - 1 + 1
    for key, value in fields.items():
        size += len(key) + 3
        if type(value) is str:
            if len(value) > _TODO_TEXT_CHARS:
                value = value[:_TODO_TEXT_CHARS] + _TODO_TRUNCATION_SUFFIX
            size += _json_text_bytes(value)
        else:
            size += 4  # null
    return size


def _todo_entry(position: int, item: Any) -> tuple[dict[str, Any], tuple[str, ...]]:
    """One kept item's ``summary``, ``status``, ``due``, ``description``,
    ``uid`` and ``completed`` (HAMCP-679: Core's ``uid`` and completion time,
    as ha-mcp returns them). An absent or null value is ``None``. A
    text field of the wrong kind is withheld and named as
    ``items[position].<field>``. A status Core does not define, and an item
    that is not a mapping, are withheld unnamed: ``project_todo_items``
    already counts them as ``unrecognized``."""

    source = item if type(item) is dict else {}
    invalid: list[str] = []
    fields: dict[str, Any] = {}
    for key in ("summary", "status", "due", "description", "uid", "completed"):
        value = source.get(key)
        if key == "status":
            if value is not None and not (type(value) is str and value in c.TODO_STATUSES):
                value = None
        elif value is not None and type(value) is not str:
            invalid.append(f"items[{position}].{key}")
            value = None
        fields[key] = value
    return fields, tuple(invalid)


def project_todo_items(raw: Any) -> ReadResult:
    """HAMCP-591/599: one list's ``todo/item/list`` reply reduced to its item
    counts by status and its first ``TODO_ITEMS_KEPT`` items' ``summary``,
    ``status``, ``due`` and ``description`` (sheet B1, Codex subject: "your
    data to your own AI clients"), and since HAMCP-679 their ``uid`` and
    ``completed``. An item that is not a mapping, or whose
    status Core does not define, counts as ``unrecognized`` and is drift; an
    item without a status counts as ``no_status``. The items past the cap, and
    the trailing kept items whose JSON size would pass ``TODO_ITEMS_MAX_BYTES``,
    are counted in ``dropped``."""

    name = "todo_items"
    items = raw.get("items") if type(raw) is dict else None
    if type(items) is not list:
        return _unavailable(name, "invalid_response")
    if len(items) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(items))
    partial: set[str] = set()
    if set(raw) != {"items"}:
        partial.add("field_drift")
    counts = dict.fromkeys(("total", *c.TODO_STATUSES, "no_status", "unrecognized"), 0)
    for item in items:
        status = item.get("status") if type(item) is dict else INVALID
        if status is None:
            key = "no_status"
        elif type(status) is str and status in c.TODO_STATUSES:
            key = status
        else:
            key = "unrecognized"
            partial.add("field_drift")
        counts[key] += 1
        counts["total"] += 1
    entries: list[tuple[dict[str, Any], tuple[str, ...]]] = []
    room = TODO_ITEMS_MAX_BYTES
    for position, item in enumerate(items[:TODO_ITEMS_KEPT]):
        entry = _todo_entry(position, item)
        room -= _todo_entry_bytes(entry[0])
        if room < 0:
            break
        entries.append(entry)
    return _finished(name, MappingProxyType(counts), partial, len(items) - len(entries),
                     entries=tuple(entries))


def project_repair_issues(raw: Any) -> ReadResult:
    """HAMCP-591: the ``repairs/list_issues`` reply, each issue reduced to
    its ``ROW_FIELDS`` in Core's order. An issue whose ``domain`` and
    ``issue_id`` are not both row ids is dropped (``malformed_rows``); a
    second issue with the same pair is dropped (``duplicate_rows``)."""

    name = "repair_issues"
    issues = raw.get("issues") if type(raw) is dict else None
    if type(issues) is not list:
        return _unavailable(name, "invalid_response")
    if len(issues) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(issues))
    # Other reply keys are ignored, like a row's unread keys.
    partial: set[str] = set()
    kept: list[MappingProxyType] = []
    seen: set[tuple[str, str]] = set()
    dropped = 0
    for issue in issues:
        pair = (issue.get("domain"), issue.get("issue_id")) if type(issue) is dict else (None, None)
        if not all(type(part) is str and c.ROW_ID.fullmatch(part) for part in pair):
            partial.add("malformed_rows")
            dropped += 1
            continue
        if pair in seen:
            # Never a guess between two issues that claim one identity.
            partial.add("duplicate_rows")
            dropped += 1
            continue
        seen.add(pair)
        kept.append(MappingProxyType(_reduced(name, issue, partial)))
    if issues and not kept:
        return _unavailable(name, "invalid_response")
    return _finished(name, tuple(kept), partial, dropped)


def project_persons(raw: Any) -> ReadResult:
    """HAMCP-645: the ``person/list`` reply, its ``storage`` and ``config``
    people merged by ``id`` and tagged with their ``source``.

    Only ``name``, whether a login user is linked (``has_user``), the
    tracker entity ids and whether a picture is set (``has_picture``) are
    kept; the linked ``user_id`` and the picture path are never kept. A
    person without a usable ``id`` is dropped (``malformed_rows``); an id
    claimed twice, in one list or both, drops every claimant
    (``duplicate_rows``); a reply key other than the two lists is drift.
    """

    name = "persons"
    if type(raw) is not dict or any(type(raw.get(part)) is not list for part in _PERSON_SOURCES):
        return _unavailable(name, "invalid_response")
    total = sum(len(raw[part]) for part in _PERSON_SOURCES)
    if total > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=total)
    partial: set[str] = set()
    if set(raw) != set(_PERSON_SOURCES):
        partial.add("field_drift")
    claims: dict[str, list[tuple[str, dict]]] = {}
    dropped = 0
    for source in _PERSON_SOURCES:
        for person in raw[source]:
            identity = person.get("id") if type(person) is dict else None
            if type(identity) is not str or c.ROW_ID.fullmatch(identity) is None:
                partial.add("malformed_rows")
                dropped += 1
                continue
            claims.setdefault(identity, []).append((source, person))
    rows: dict[str, Any] = {}
    for identity, claimed in claims.items():
        if len(claimed) > 1:
            partial.add("duplicate_rows")
            dropped += len(claimed)
            continue
        source, person = claimed[0]
        user_id, picture = person.get("user_id"), person.get("picture")
        trackers = person.get("device_trackers")
        row = {
            "name": person["name"] if type(person.get("name")) is str else INVALID,
            "source": source,
            "has_user": (user_id is not None) if user_id is None or type(user_id) is str else INVALID,
            "has_picture": (picture is not None) if picture is None or type(picture) is str else INVALID,
            "device_trackers": (tuple(trackers) if type(trackers) is list
                                and all(type(item) is str for item in trackers) else INVALID),
        }
        if INVALID in row.values():
            partial.add("field_drift")
        rows[identity] = MappingProxyType(row)
    if total and not rows:
        return _unavailable(name, "invalid_response")
    return _finished(name, MappingProxyType(rows), partial, dropped)


def project_themes(raw: Any) -> ReadResult:
    """HAMCP-621: the ``frontend/get_themes`` reply reduced to the theme
    names and the two default names. A theme's CSS variables are never read
    into a result.

    ``value`` holds ``names`` (sorted), ``loaded`` and the two defaults. A
    reply that is not a mapping, or whose ``themes`` is not a mapping of
    mappings, is ``invalid_response``. Core replies ``{"themes": {},
    "default_theme": "default"}`` with no ``default_dark_theme`` key in recovery
    or safe mode, so that shape is ``loaded`` false; a real empty set still
    carries the key. A name that is not a row id is dropped
    (``malformed_rows``); a default of an unexpected kind, or a missing key
    outside that shape, is drift.
    """

    name = "themes"
    themes = raw.get("themes") if type(raw) is dict else None
    if type(themes) is not dict or any(type(body) is not dict for body in themes.values()):
        return _unavailable(name, "invalid_response")
    if len(themes) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(themes))
    partial: set[str] = set()
    names = []
    dropped = 0
    for theme in themes:
        if type(theme) is str and c.ROW_ID.fullmatch(theme):
            names.append(theme)
        else:
            partial.add("malformed_rows")
            dropped += 1
    if themes and not names:
        return _unavailable(name, "invalid_response")
    loaded = bool(themes) or "default_dark_theme" in raw
    default, dark = raw.get("default_theme"), raw.get("default_dark_theme")
    if type(default) is not str:
        default = None
        partial.add("field_drift")
    if "default_dark_theme" in raw:
        if dark is not None and type(dark) is not str:
            dark = None
            partial.add("field_drift")
    elif loaded:
        partial.add("field_drift")
    return _finished(name, MappingProxyType({"names": tuple(sorted(names)), "loaded": loaded,
                                            "default_theme": default, "default_dark_theme": dark}),
                     partial, dropped)


# HAMCP-681: the scene configuration GET's answers that are not a failure of
# the read itself.
_SCENE_CONFIG_STATUSES = frozenset({401, 404})


def project_scene_config(raw: Any, config_id: str) -> ReadResult:
    """HAMCP-645: one scene's stored configuration (``name``, ``icon``,
    ``entities`` and ``metadata``); since HAMCP-681 also every other key of
    the body (``other_keys``) and the body itself (``body``, for the
    configuration hash).

    The reply must carry the requested ``id``; another or no ``id`` is an
    ``invalid_response``. An entity key that is not an entity id is dropped
    (``malformed_rows``); a value of an unexpected kind is drift. The values
    are returned whole for the service's sanitizer. More than
    ``MAX_SCENE_ENTITIES`` entities is ``inventory_bound_exceeded``, never a
    silent cut.
    """

    name = "scene_config"
    if type(raw) is not dict or raw.get("id") != config_id:
        return _unavailable(name, "invalid_response")
    entities = raw.get("entities")
    if type(entities) is not dict:
        return _unavailable(name, "invalid_response")
    if len(entities) > c.MAX_SCENE_ENTITIES:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(entities))
    partial: set[str] = set()
    other: dict[str, Any] = {}
    for key, item in raw.items():
        if type(key) is not str:
            partial.add("field_drift")
        elif key not in _SCENE_CONFIG_KEYS:
            other[key] = item
    kept: dict[str, Any] = {}
    dropped = 0
    for entity_id, value in entities.items():
        if type(entity_id) is not str or STRICT_ENTITY_ID.fullmatch(entity_id) is None:
            partial.add("malformed_rows")
            dropped += 1
            continue
        kept[entity_id] = value
    config_name, icon, metadata = raw.get("name"), raw.get("icon"), raw.get("metadata")
    value = {
        "name": config_name if type(config_name) is str else INVALID,
        "icon": icon if icon is None or type(icon) is str else INVALID,
        "entities": kept,
        "metadata": metadata if metadata is None or type(metadata) is dict else INVALID,
        "other_keys": dict(sorted(other.items())),
        "body": raw,
    }
    if INVALID in (value["name"], value["icon"], value["metadata"]):
        partial.add("field_drift")
    return _finished(name, value, partial, dropped)


def project_calendar_events(raw: Any) -> ReadResult:
    """HAMCP-645: one ``/calendars/<entity>`` reply as a tuple of events in
    Core's order. An event that is not a mapping is kept as ``INVALID`` (a
    withheld, positioned row) and is drift; a key outside Core's event
    fields is drift. The projection layer checks each field it returns."""

    name = "calendar_events"
    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    partial: set[str] = set()
    kept = []
    for event in raw:
        if type(event) is not dict:
            kept.append(INVALID)
            partial.add("field_drift")
            continue
        if not set(event) <= _CALENDAR_EVENT_KEYS:
            partial.add("field_drift")
        kept.append(MappingProxyType(dict(event)))
    return _finished(name, tuple(kept), partial)


def project_todo_item_rows(raw: Any) -> ReadResult:
    """HAMCP-645: one list's whole ``todo/item/list`` reply as a tuple of its
    items in Core's order, for ``get_todo_items``. A reply key other than
    ``items`` is drift; an item that is not a mapping is kept as ``INVALID``
    (a withheld, positioned row) and is drift. The projection layer checks
    each field it returns."""

    name = "todo_item_rows"
    items = raw.get("items") if type(raw) is dict else None
    if type(items) is not list:
        return _unavailable(name, "invalid_response")
    if len(items) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(items))
    partial: set[str] = set()
    if set(raw) != {"items"}:
        partial.add("field_drift")
    kept = []
    for item in items:
        if type(item) is dict:
            kept.append(MappingProxyType(dict(item)))
        else:
            kept.append(INVALID)
            partial.add("field_drift")
    return _finished(name, tuple(kept), partial)


_SUBENTRY_KEYS = frozenset({"subentry_id", "subentry_type", "title", "unique_id"})


def project_config_entry_subentries(raw: Any) -> ReadResult:
    """HAMCP-601: one entry's ``config_entries/subentries/list`` reply as a
    tuple of rows in Core's order, for ``list_config_entries``. A reply that
    is not a list is invalid; a key outside Core's four is drift; a row that
    is not a mapping is kept as ``INVALID`` (a withheld, positioned row) and
    is drift. The projection layer checks each field it returns."""

    name = "config_entry_subentries"
    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    partial: set[str] = set()
    kept = []
    for row in raw:
        if type(row) is not dict:
            kept.append(INVALID)
            partial.add("field_drift")
            continue
        if not set(row) <= _SUBENTRY_KEYS:
            partial.add("field_drift")
        kept.append(MappingProxyType(dict(row)))
    return _finished(name, tuple(kept), partial)


def _plain_int(value: Any) -> bool:
    return type(value) is int


def project_zha_devices(raw: Any) -> ReadResult:
    """HAMCP-601: the ``zha/devices`` reply as ``{ieee: {lqi, rssi}}``.

    Only the link quality indicator and signal strength of each device are
    kept, each an integer or ``None``; the ``ieee`` is lower-cased. A row
    without a valid ``ieee`` is dropped (``malformed_rows``); an ``ieee``
    claimed twice, in any case, drops every claimant (``duplicate_rows``); an
    absent or wrong-kind ``lqi`` or ``rssi`` is ``INVALID`` (drift), never
    coerced.
    """

    name = "zha_devices"
    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > c.MAX_ITEMS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    partial: set[str] = set()
    claims: dict[str, list[dict]] = {}
    dropped = 0
    for device in raw:
        ieee = device.get("ieee") if type(device) is dict else None
        if type(ieee) is not str or c.ZHA_IEEE.fullmatch(ieee) is None:
            partial.add("malformed_rows")
            dropped += 1
            continue
        claims.setdefault(ieee.lower(), []).append(device)
    rows: dict[str, Any] = {}
    for ieee, claimed in claims.items():
        if len(claimed) > 1:
            partial.add("duplicate_rows")
            dropped += len(claimed)
            continue
        device = claimed[0]
        row = {}
        for key in ("lqi", "rssi"):
            value = device.get(key, INVALID)
            row[key] = value if value is None or _plain_int(value) else INVALID
        if INVALID in row.values():
            partial.add("field_drift")
        rows[ieee] = MappingProxyType(row)
    if raw and not rows:
        return _unavailable(name, "invalid_response")
    return _finished(name, MappingProxyType(rows), partial, dropped)


def project_zwave_node_status(raw: Any) -> ReadResult:
    """HAMCP-601: one ``zwave_js/node_status`` reply, the seven fields
    ha-mcp keeps: ``node_id`` and ``status`` (integers, required: without them
    there is no status), ``is_routing``, ``is_secure`` and
    ``highest_security_class`` and ``zwave_plus_version`` (``None`` where
    Core sends none) and ``is_controller_node``. A field of another kind or
    absent is ``INVALID`` (drift); a key outside Core's reply is drift and is
    never kept.
    """

    name = "zwave_node_status"
    if type(raw) is not dict or not all(_plain_int(raw.get(key)) for key in ("node_id", "status")):
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    if not set(raw) <= _ZWAVE_STATUS_KEYS:
        partial.add("field_drift")
    value = {"node_id": raw["node_id"], "status": raw["status"]}
    for key, kind in (("is_routing", bool), ("is_secure", bool), ("highest_security_class", int),
                      ("zwave_plus_version", int), ("is_controller_node", bool)):
        item = raw.get(key, INVALID)
        nullable = key != "is_controller_node"
        value[key] = item if type(item) is kind or (nullable and item is None) else INVALID
    if INVALID in value.values():
        partial.add("field_drift")
    return _finished(name, MappingProxyType(value), partial)


# HAMCP-747: a radio read's Core code (``clients/websocket.py``
# ``RADIO_ERROR_CODES``) as a closed reason. ``unknown_command`` means the
# integration is not loaded, so its commands are not registered.
_RADIO_CODES = MappingProxyType({
    "unknown_command": "integration_not_loaded",
    "not_loaded": "integration_not_loaded",
    "otbr_info_failed": "provider_failure",
})
# ``thread/list_datasets``: at most this many datasets are read; more withholds
# the body (``radio_health`` returns at most ``MAX_DATASETS``).
THREAD_MAX_DATASETS = 256
# ``otbr/info``: one entry per OpenThread border router config entry.
OTBR_MAX_ENTRIES = 16
# Core 2026.12.2 ``otbr/websocket_api.py`` ``websocket_info``: each entry's
# keys. ``active_dataset_tlvs`` holds the network key and ``url`` the router's
# address; neither is ever copied.
_OTBR_KEYS = frozenset({"active_dataset_tlvs", "border_agent_id", "channel", "extended_address",
                        "extended_pan_id", "url"})
_OTBR_KEPT = ("border_agent_id", "channel", "extended_address", "extended_pan_id")
# Core 2026.12.2 ``thread/discovery.py`` ``ThreadRouterDiscoveryData``. The
# service instance name, its addresses and its host name are never copied.
_ROUTER_KEYS = frozenset({"instance_name", "addresses", "border_agent_id", "brand", "extended_address",
                          "extended_pan_id", "model_name", "network_name", "server", "thread_version",
                          "unconfigured", "vendor_name"})
_ROUTER_KEPT = ("border_agent_id", "brand", "extended_address", "extended_pan_id", "model_name",
                "network_name", "thread_version", "unconfigured", "vendor_name")


def project_thread_datasets(raw: Any) -> ReadResult:
    """HAMCP-747: the ``thread/list_datasets`` reply, ``{"datasets": [...]}``.

    Only the shape and the bound are checked here; ``native_reads/radio_health``
    projects each dataset with the HAMCP-231 dataset projection, which refuses
    any credential-shaped key.
    """

    name = "thread_datasets"
    if type(raw) is not dict or type(raw.get("datasets")) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw["datasets"]) > THREAD_MAX_DATASETS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw["datasets"]))
    return _finished(name, raw, set())


def project_otbr_info(raw: Any) -> ReadResult:
    """HAMCP-747: the ``otbr/info`` reply, one row per entry with the four
    kept keys, in Core's order.

    ``active_dataset_tlvs`` and ``url`` are dropped here, before anything else
    reads the reply. A key Core does not define is drift and is never kept.
    Values are typed by ``native_reads/radio_health``.
    """

    name = "otbr_info"
    if type(raw) is not dict:
        return _unavailable(name, "invalid_response")
    if len(raw) > OTBR_MAX_ENTRIES:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    partial: set[str] = set()
    rows = []
    for entry in raw.values():
        if type(entry) is not dict:
            return _unavailable(name, "invalid_response")
        if not set(entry) <= _OTBR_KEYS:
            partial.add("field_drift")
        rows.append({key: entry.get(key) for key in _OTBR_KEPT})
    return _finished(name, tuple(rows), partial)


# HAMCP-747 (A2): ``matter/network_topology``'s kept Core codes.
_MATTER_TOPOLOGY_CODES = {"unknown_command": "integration_not_loaded", "not_supported": "schema_below_13"}
# The graph bound before projection (``thread_matter_topology.py``
# MAX_UPSTREAM_NODES and MAX_UPSTREAM_CONNECTIONS, restated; a test pins them).
MATTER_MAX_NODES = 4096
MATTER_MAX_CONNECTIONS = 16384


def project_matter_topology(raw: Any) -> ReadResult:
    """HAMCP-747 (A2): the graph's bound only; ``value`` is Core's ``result``
    as read, projected by ``native_reads/radio_health`` with the HAMCP-231
    allowlist. Longer lists than the bound are ``inventory_bound_exceeded``
    with ``observed``, the longer length."""

    name = "matter_topology"
    if type(raw) is not dict or type(raw.get("nodes")) is not list or type(raw.get("connections")) is not list:
        return _unavailable(name, "invalid_response")
    for key, bound in (("nodes", MATTER_MAX_NODES), ("connections", MATTER_MAX_CONNECTIONS)):
        if len(raw[key]) > bound:
            return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw[key]))
    return _finished(name, raw, set())


# HAMCP-675 (A3): ``zwave_js/network_status``'s and ``zha/devices``' kept Core
# codes (``clients/websocket.py`` ``ZWAVE_NETWORK_ERROR_CODES`` and
# ``ZHA_DEVICES_ERROR_CODES``). ``not_found``: the entry was removed after
# ``config_entries/get`` listed it (J-A4, D66b).
_ZWAVE_NETWORK_CODES = {"unknown_command": "command_unavailable", "not_found": "entry_not_found",
                        "not_loaded": "integration_not_loaded", "unknown_error": "provider_failure"}
_ZHA_DEVICES_CODES = {"unknown_command": "command_unavailable", "unknown_error": "provider_failure"}
# The node and device bounds before projection.
ZWAVE_MAX_NODES = 4096
ZHA_MAX_DEVICES = 4096


def project_zwave_network_status(raw: Any) -> ReadResult:
    """HAMCP-675 (A3): the shape and the node bound only; ``value`` is Core's
    ``result`` as read, projected by ``native_reads/radio_health``
    ``prepare_zwave`` with its allowlist."""

    name = "zwave_network_status"
    controller = raw.get("controller") if type(raw) is dict else None
    if (type(raw) is not dict or type(raw.get("client")) is not dict or type(controller) is not dict
            or type(controller.get("nodes")) is not list):
        return _unavailable(name, "invalid_response")
    if len(controller["nodes"]) > ZWAVE_MAX_NODES:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(controller["nodes"]))
    return _finished(name, raw, set())


def project_zha_network(raw: Any) -> ReadResult:
    """HAMCP-675 (A3): the shape and the device bound only; ``value`` is
    Core's ``result`` as read, projected by ``native_reads/radio_health``
    ``prepare_zigbee`` with its allowlist."""

    name = "zha_devices"
    if type(raw) is not list:
        return _unavailable(name, "invalid_response")
    if len(raw) > ZHA_MAX_DEVICES:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(raw))
    return _finished(name, raw, set())


def project_thread_routers(raw: Any) -> ReadResult:
    """HAMCP-747: the routers left after folding one discovery window's events
    in order (``router_discovered`` sets a router, ``router_removed`` drops
    it), each with the kept keys only.

    ``value`` is ``{"routers", "end", "truncated", "removed"}``. A key Core
    does not define is drift and is never kept; values are typed by
    ``native_reads/radio_health``.
    """

    name = "thread_routers"
    if (type(raw) is not dict or type(raw.get("events")) is not list or raw.get("end") not in ("quiet", "window", "cap")
            or type(raw.get("truncated")) is not bool):
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    routers: dict[str, dict] = {}
    removed = 0
    for event in raw["events"]:
        key = event.get("key") if type(event) is dict else None
        if type(key) is not str:
            return _unavailable(name, "invalid_response")
        if event.get("type") == "router_removed":
            removed += int(routers.pop(key, None) is not None)
            continue
        data = event.get("data")
        if event.get("type") != "router_discovered" or type(data) is not dict:
            return _unavailable(name, "invalid_response")
        if not set(data) <= _ROUTER_KEYS:
            partial.add("field_drift")
        routers[key] = {field_name: data.get(field_name) for field_name in _ROUTER_KEPT}
    value = {"routers": tuple(routers.values()), "end": raw["end"], "truncated": raw["truncated"],
             "removed": removed}
    return _finished(name, MappingProxyType(value), partial)


def _matter_text(value: Any):
    if value is None:
        return None
    if type(value) is not str:
        return INVALID
    return c.CONTROL_TEXT.sub("", value)[:MATTER_LABEL_CHARS]


def project_matter_node_diagnostics(raw: Any) -> ReadResult:
    """HAMCP-601 (D32): one ``matter/node_diagnostics`` reply with the
    HAMCP-319 cuts.

    Kept: ``network_type``, ``node_type``, ``network_name``, ``mac_address``,
    ``available``, ``active_fabric_index`` and ``active_fabrics`` (rows of the
    five fabric keys; ``vendor_name`` and ``fabric_label`` are stripped of
    control characters and capped). ``ip_addresses`` pass only for
    ``network_type`` exactly ``wifi`` or ``ethernet``; any other node has
    ``None`` and ``ip_addresses_withheld`` ``thread_mesh_local_withheld``
    (Thread addresses embed the mesh-local prefix). A field of another kind is
    ``None`` and drift, never coerced. Any other key, at the top level or in a
    fabric row, is dropped and only counted in ``dropped_fields``, never by
    name or value. ``MATTER_WITHHELD_FIELDS`` withholds named fields.
    """

    name = "matter_node_diagnostics"
    if type(raw) is not dict or type(raw.get("network_type")) is not str:
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    dropped = 0
    unknown = sum(1 for key in raw if key not in _MATTER_KEYS)
    network_type = raw["network_type"]
    value: dict[str, Any] = {"network_type": network_type[:MATTER_LABEL_CHARS]}
    for key in ("node_type", "network_name"):
        value[key] = _matter_text(raw.get(key))
    mac = raw.get("mac_address")
    value["mac_address"] = (mac if mac is None or (type(mac) is str and c.MATTER_MAC.fullmatch(mac))
                            else INVALID)
    available = raw.get("available")
    value["available"] = available if available is None or type(available) is bool else INVALID
    index = raw.get("active_fabric_index")
    value["active_fabric_index"] = index if index is None or _plain_int(index) else INVALID

    addresses = raw.get("ip_adresses", raw.get("ip_addresses"))
    if network_type in ("wifi", "ethernet"):
        kept: list[str] = []
        if type(addresses) is list:
            for address in addresses[:MATTER_MAX_ADDRESSES]:
                if type(address) is str and c.MATTER_ADDRESS.fullmatch(address):
                    kept.append(address)
                else:
                    partial.add("malformed_rows")
                    dropped += 1
            overflow = len(addresses) - MATTER_MAX_ADDRESSES
            if overflow > 0:
                partial.add("malformed_rows")
                dropped += overflow
        elif addresses is not None:
            value["ip_addresses"] = INVALID
        value.setdefault("ip_addresses", tuple(kept))
        value["ip_addresses_withheld"] = None
    else:
        value["ip_addresses"] = None
        value["ip_addresses_withheld"] = "thread_mesh_local_withheld"

    fabrics = raw.get("active_fabrics")
    rows: list[dict] = []
    if type(fabrics) is list:
        for item in fabrics:
            if type(item) is not dict or len(rows) >= MATTER_MAX_FABRICS:
                partial.add("malformed_rows")
                dropped += 1
                continue
            row: dict[str, Any] = {}
            for key in ("fabric_index", "fabric_id", "vendor_id"):
                number = item.get(key)
                row[key] = number if number is None or _plain_int(number) else INVALID
            for key in ("vendor_name", "fabric_label"):
                row[key] = _matter_text(item.get(key))
            unknown += sum(1 for key in item if key not in _MATTER_FABRIC_KEYS)
            if INVALID in row.values():
                partial.add("field_drift")
            rows.append({key: (None if item_value is INVALID else item_value)
                         for key, item_value in row.items()})
    elif fabrics is not None:
        partial.add("field_drift")
    value["active_fabrics"] = tuple(rows)

    withheld = tuple(sorted(MATTER_WITHHELD_FIELDS & {"mac_address", "network_name"}))
    for key in withheld:
        value[key] = None
    if withheld:
        value["withheld_fields"] = withheld
    for key, item_value in tuple(value.items()):
        if item_value is INVALID:
            partial.add("field_drift")
            value[key] = None
    value["dropped_fields"] = unknown
    return _finished(name, MappingProxyType(value), partial, dropped)


def matter_diagnostics_identifiers(raw: Any) -> tuple[str, ...]:
    """HAMCP-747 (A2, #750/HAMCP750-R1-01): the raw ``matter/node_diagnostics``
    values a caller observes so that kept text carrying one is withheld: the
    MAC, every address (a Thread node's too, which the projection clears),
    the network name and each fabric's decimal ``fabric_id``. Only strings
    and plain ints are taken; nothing here is returned."""

    if type(raw) is not dict:
        return ()
    found: list[str] = []
    for key in ("mac_address", "network_name"):
        if type(raw.get(key)) is str:
            found.append(raw[key])
    for key in ("ip_adresses", "ip_addresses"):
        if type(raw.get(key)) is list:
            found.extend(address for address in raw[key] if type(address) is str)
    if type(raw.get("active_fabrics")) is list:
        for item in raw["active_fabrics"]:
            number = item.get("fabric_id") if type(item) is dict else None
            if _plain_int(number):
                found.append(str(number))
            elif type(number) is str:
                found.append(number)
    return tuple(found)


def project_service_translations(raw: Any) -> ReadResult:
    """HAMCP-601: the ``frontend/get_translations`` reply for category
    ``services`` as its flat ``{key: text}`` map.

    Only a key of the services grammar with a text value of at most
    ``MAX_TRANSLATION_TEXT`` characters is kept; any other key or value is
    dropped and counted (``malformed_rows``). A ``sections`` name or
    description key is a services key of the same kind (HAMCP-674) and is kept
    on the same terms. A map over ``MAX_TRANSLATION_KEYS`` is withheld whole with its
    size. A reply key beside ``resources`` is drift.
    """

    name = "service_translations"
    if type(raw) is not dict or type(raw.get("resources")) is not dict:
        return _unavailable(name, "invalid_response")
    resources = raw["resources"]
    if len(resources) > c.MAX_TRANSLATION_KEYS:
        return ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded", observed=len(resources))
    partial: set[str] = set()
    if set(raw) != {"resources"}:
        partial.add("field_drift")
    kept: dict[str, str] = {}
    dropped = 0
    for key, text in resources.items():
        if (type(key) is not str or (c.SERVICE_TRANSLATION_KEY.fullmatch(key) is None
                                     and c.SERVICE_SECTION_KEY.fullmatch(key) is None)
                or type(text) is not str or len(text) > c.MAX_TRANSLATION_TEXT):
            partial.add("malformed_rows")
            dropped += 1
            continue
        kept[key] = text
    return _finished(name, MappingProxyType(kept), partial, dropped)


_HEALTH_STATUSES = frozenset({"pending", "failed"})
_HEALTH_RAW = frozenset({"initial", "updates", "finished"})
_HEALTH_BLOCK = frozenset({"info", "manage_url"})
_UPDATE_KEYS = {
    True: frozenset({"type", "domain", "key", "success", "data"}),
    False: frozenset({"type", "domain", "key", "success", "error"}),
}


def _health_value(value: Any) -> Any:
    """One kept system health value. A typed value (a mapping with a
    ``type``) is reduced to ``pending``, ``failed`` or ``ok``, so its text,
    URL or date is never kept; a scalar is kept; anything else is
    ``INVALID``."""

    if type(value) is dict:
        kind = value.get("type")
        if type(kind) is not str:
            return INVALID
        return kind if kind in _HEALTH_STATUSES else "ok"
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and value == value and value not in (float("inf"), float("-inf")):
        return value
    return INVALID


def project_system_health(raw: Any) -> ReadResult:
    """HAMCP-591: one ``read_system_health`` result reduced to the
    ``SYSTEM_HEALTH_KEYS`` values, each kept domain's status and the other
    domains' names.

    ``platform`` holds each kept domain present in ``initial``: its kept
    keys present, in ``SYSTEM_HEALTH_KEYS`` order, after the ``update``
    events. ``domains`` is each kept domain's status: ``ok``, ``failed``
    (Core's info callback failed or timed out) or ``invalid``. A pending
    value an update resolves becomes the update's value (``failed`` for a
    failed update). ``other`` holds the other domains' names, sorted. A
    domain name outside ``SYSTEM_HEALTH_DOMAIN`` is dropped
    (``malformed_rows``); any other unexpected shape is ``field_drift``.
    """

    name = "system_health"
    if (type(raw) is not dict or frozenset(raw) != _HEALTH_RAW or type(raw["initial"]) is not dict
            or type(raw["updates"]) is not list or type(raw["finished"]) is not bool):
        return _unavailable(name, "invalid_response")
    data = raw["initial"].get("data")
    if type(data) is not dict:
        return _unavailable(name, "invalid_response")
    partial: set[str] = set()
    if frozenset(raw["initial"]) != {"type", "data"}:
        partial.add("field_drift")
    platform: dict[str, dict] = {}
    statuses: dict[str, str] = {}
    other: list[str] = []
    for domain in sorted(data):
        if type(domain) is not str or c.SYSTEM_HEALTH_DOMAIN.fullmatch(domain) is None:
            partial.add("malformed_rows")
            continue
        keys = c.SYSTEM_HEALTH_KEYS.get(domain)
        if keys is None:
            other.append(domain)
            continue
        block = data[domain]
        info = block.get("info") if type(block) is dict else None
        platform[domain] = {}
        if type(info) is not dict:
            statuses[domain] = "invalid"
            partial.add("field_drift")
            continue
        if not frozenset(block) <= _HEALTH_BLOCK:
            partial.add("field_drift")
        if "error" in info:
            statuses[domain] = "failed"
            continue
        statuses[domain] = "ok"
        for key in keys:
            if key in info:
                value = _health_value(info[key])
                platform[domain][key] = value
                if value is INVALID:
                    partial.add("field_drift")
    for update in raw["updates"]:
        success = update.get("success") if type(update) is dict else None
        if (type(success) is not bool or frozenset(update) != _UPDATE_KEYS[success]
                or update["type"] != "update" or type(update["domain"]) is not str
                or type(update["key"]) is not str):
            partial.add("field_drift")
            continue
        domain, key = update["domain"], update["key"]
        if key not in c.SYSTEM_HEALTH_KEYS.get(domain, ()):
            continue  # a value that is not kept
        values = platform.get(domain) if statuses.get(domain) == "ok" else None
        if values is None or values.get(key) != "pending":
            # Core sends an update only for a value its initial event marked pending.
            partial.add("field_drift")
            continue
        value = _health_value(update["data"]) if success else "failed"
        values[key] = value
        if value is INVALID:
            partial.add("field_drift")
    value = MappingProxyType({
        "platform": MappingProxyType({domain: MappingProxyType(values) for domain, values in platform.items()}),
        "domains": MappingProxyType(statuses),
        "other": tuple(other),
        "finished": raw["finished"],
    })
    return _finished(name, value, partial)


# HAMCP-703: a named system caller opens only the reads its purpose needs. The
# dependency index's startup build has no parent request and reads dashboards
# under the dashboard reader's own lease; an anonymous caller opens nothing.
SYSTEM_CALLER_READS = MappingProxyType({
    "dependency_index": frozenset({"dashboards", "dashboard_config"}),
})


class CoreReadSession:
    """The fixed reads of one search, under one unchanged Core authority."""

    def __init__(self, rest_client, websocket_client, core_runtime, reads, *,
                 clock: Callable[[], datetime] = utc_now):
        names = tuple(reads) if type(reads) in (tuple, list, frozenset, set) else None
        if (not names or not all(type(name) is str and name in c.READS for name in names)
                or len(set(names)) != len(names)):
            raise c.CoreReadError("invalid_arguments")
        caller = current_caller_id()
        allowed = SYSTEM_CALLER_READS.get(caller)
        if caller == "anonymous" or (allowed is not None and not allowed.issuperset(names)):
            raise c.CoreReadError("authority_unavailable")
        self.rest_client = rest_client
        self.client = websocket_client
        self.core_runtime = core_runtime
        self.clock = clock
        self.reads = frozenset(names)
        self.requirements = c.requirements_for(self.reads)
        self.sources: list[dict] = []
        self._authority = self.authority()

    def authority(self):
        status = self.core_runtime.route_status(self.requirements)
        observation = self.core_runtime.current_observation
        telemetry = current_telemetry()
        if (type(status) is not dict or status.get("available") is not True
                or status.get("generation") is None or observation is None
                or telemetry is None or telemetry.core_dispatch_authorizer is None
                or not telemetry.authorize_core_dispatch()):
            raise c.CoreReadError("authority_unavailable")
        return status["generation"], observation.version

    def _declared(self, name: str, shape: str) -> c.CoreRead:
        read = c.READS.get(name) if type(name) is str else None
        if read is None or read.shape != shape or name not in self.reads:
            raise c.CoreReadError("invalid_arguments")
        return read

    async def _dispatch(self, call: Callable[[], Awaitable[Any]],
                        codes: Mapping[str, str] | None = None) -> tuple[Any, str | None]:
        if self.authority() != self._authority:
            raise c.CoreReadError("authority_unavailable")
        telemetry = current_telemetry()
        attempts_before = telemetry.ha_request_count if telemetry else 0
        raw, reason, outcome = None, None, "failed"
        try:
            raw = await call()
            outcome = "complete"
        except asyncio.CancelledError:
            raise
        except AuthorizationError:
            reason = "permission_failure"
        except HomeAssistantTimeoutError:
            reason = "timeout"
        except HomeAssistantUnavailableError:
            reason = "home_assistant_unavailable"
        except HomeAssistantApiError as exc:
            details = getattr(exc, "details", None)
            reason = (
                "response_too_large"
                if isinstance(details, dict) and details.get("reason") == "response_too_large"
                else "command_failed"
            )
            if codes and isinstance(details, dict) and details.get("provider_error_code") in codes:
                # HAMCP-747: a radio read's bounded Core code, by the caller's map.
                reason = codes[details["provider_error_code"]]
        except Exception:
            # Exception text and provider values never enter a result.
            reason = "source_unavailable"
        finally:
            # A cancelled read is a failure, never a completed one.
            METRICS.record_provider_result(
                "direct_ha_api", outcome,
                dispatched=bool(telemetry and telemetry.ha_request_count > attempts_before),
            )
        if self.authority() != self._authority:
            raise c.CoreReadError("authority_unavailable")
        return raw, reason

    def _record(self, result: ReadResult) -> ReadResult:
        self.sources.append({
            "source": result.read, "status": result.status, "reason": result.reason,
            "partial": list(result.partial), "observed": result.observed,
            "observed_at": iso(self.clock()),
        })
        return result

    async def inventory(self, name: str) -> ReadResult:
        """A whole list: the states, a registry or a helper collection."""

        read = self._declared(name, "rows")
        if read.transport == "rest":
            call = lambda: self.rest_client.request("GET", rest_route(name))  # noqa: E731
        else:
            payload = c.inventory_payload(name)
            call = lambda: self.client.command(payload)  # noqa: E731
        raw, reason = await self._dispatch(call)
        return self._record(_unavailable(name, reason) if reason else project_rows(name, raw))

    async def scoped_inventory(self, name: str, scope: str) -> ReadResult:
        """HAMCP-591: a whole list read for one ``scope`` (the category
        registry)."""

        self._declared(name, "scoped_rows")
        payload = c.scoped_payload(name, scope)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason else project_rows(name, raw))

    async def batch(self, name: str, items) -> ReadResult:
        """``search/related``, one pipelined payload per item; each item keeps
        its own outcome."""

        self._declared(name, "related")
        items = tuple(items) if type(items) in (tuple, list) else None
        if (items is None or len(items) > c.MAX_BATCH_ITEMS
                or not all(type(item) is str for item in items) or len(set(items)) != len(items)):
            raise c.CoreReadError("invalid_arguments")
        payloads = [c.batch_payload(name, item) for item in items]
        if not items:
            # Nothing is dispatched, so no source is recorded.
            return _finished(name, None, set())
        raw, reason = await self._dispatch(lambda: self.client.command_batch(payloads))
        if reason:
            return self._record(_unavailable(name, reason))
        if type(raw) is not list or len(raw) != len(items):
            return self._record(_unavailable(name, "invalid_response"))
        outcomes = {item: project_related(outcome) for item, outcome in zip(items, raw)}
        failed = sum(1 for outcome in outcomes.values() if outcome.status == c.UNAVAILABLE)
        if failed == len(items):
            return self._record(_unavailable(name, "command_failed"))
        partial = {"item_failures"} if failed else set()
        if any(outcome.status == c.PARTIAL for outcome in outcomes.values()):
            partial.add("field_drift")
        return self._record(_finished(name, None, partial, items=outcomes))

    async def entity_entries(self, entity_ids) -> ReadResult:
        """Registry aliases by entity, in chunks of ``GET_ENTRIES_CHUNK``.

        A failed chunk leaves its entities out and makes the result partial,
        as ha-mcp 9.2.0's alias enrichment does; every chunk failing makes it
        unavailable.
        """

        name = "entity_registry_entries"
        self._declared(name, "entries")
        entity_ids = tuple(entity_ids) if type(entity_ids) in (tuple, list) else None
        if (entity_ids is None or len(entity_ids) > c.MAX_ITEMS
                or not all(type(item) is str for item in entity_ids)
                or len(set(entity_ids)) != len(entity_ids)):
            raise c.CoreReadError("invalid_arguments")
        chunks = [entity_ids[start:start + c.GET_ENTRIES_CHUNK]
                  for start in range(0, len(entity_ids), c.GET_ENTRIES_CHUNK)]
        payloads = [c.entries_payload(chunk) for chunk in chunks]
        if not chunks:
            return _finished(name, MappingProxyType({}), set())
        entries: dict[str, Any] = {}
        partial: set[str] = set()
        reasons: list[str] = []
        for chunk, payload in zip(chunks, payloads):
            raw, reason = await self._dispatch(lambda payload=payload: self.client.command(payload))
            projected = None if reason else project_entries(chunk, raw)
            if projected is None:
                reasons.append(reason or "invalid_response")
                continue
            chunk_entries, chunk_partial = projected
            entries.update(chunk_entries)
            partial |= chunk_partial
        if len(reasons) == len(chunks):
            return self._record(_unavailable(name, reasons[0]))
        if reasons:
            partial.add("item_failures")
        return self._record(_finished(name, MappingProxyType(entries), partial))

    async def listed(self, name: str) -> ReadResult:
        """HAMCP-591: a whole list kept in Core's order (dashboard
        resources)."""

        read = self._declared(name, "listed")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(name, reason) if reason else project_listed(name, raw))

    async def info(self, name: str) -> ReadResult:
        """HAMCP-591: one mapping (the dashboard resource mode)."""

        read = self._declared(name, "info")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(name, reason) if reason else project_info(name, raw))

    async def exposure_entry(self, entity_id) -> ReadResult:
        """HAMCP-591: one entity's stored assistant exposure settings."""

        name = "entity_exposure_entries"
        self._declared(name, "exposure_entries")
        payload = c.exposure_payload(entity_id)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason
                            else project_exposure(entity_id, raw))

    async def exposure_entries(self, entity_ids) -> dict[str, ReadResult]:
        """HAMCP-634: the stored assistant exposure of many entities, one
        ``get_entries`` request per ``EXPOSURE_CHUNK`` ids rather than one per
        entity.

        Each entity keeps its own outcome and source record, as one
        ``exposure_entry`` read per entity left it. A failed request makes
        only its own chunk's entities unavailable.
        """

        name = "entity_exposure_entries"
        self._declared(name, "exposure_entries")
        entity_ids = tuple(entity_ids) if type(entity_ids) in (tuple, list) else None
        if (entity_ids is None or len(entity_ids) > c.MAX_ITEMS
                or len(set(entity_ids)) != len(entity_ids)):
            raise c.CoreReadError("invalid_arguments")
        outcomes: dict[str, ReadResult] = {}
        for start in range(0, len(entity_ids), c.EXPOSURE_CHUNK):
            chunk = entity_ids[start:start + c.EXPOSURE_CHUNK]
            payload = c.exposure_entries_payload(chunk)
            raw, reason = await self._dispatch(lambda payload=payload: self.client.command(payload))
            projected = ({entity_id: _unavailable(name, reason) for entity_id in chunk} if reason
                         else project_exposure_chunk(chunk, raw))
            for entity_id in chunk:
                outcomes[entity_id] = self._record(projected[entity_id])
        return outcomes

    async def exposed_entities(self) -> ReadResult:
        """HAMCP-683: Core's whole exposure list, legacy store included; one
        read, admin only in Core (a non-admin token is ``permission_failure``)."""

        read = self._declared("exposed_entities", "exposed_entities")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(read.name, reason) if reason else project_exposed_entities(raw))

    async def todo_item_counts(self, entity_ids) -> ReadResult:
        """HAMCP-591/599: the item counts and first items of up to
        ``TODO_LISTS_PER_READ`` ``todo.*`` lists, one ``todo/item/list`` read
        each, in order.

        Each list keeps its own outcome in ``items``. A failed list makes the
        result partial (``item_failures``); every list failing makes it
        unavailable. No list is a read without a source record.
        """

        name = "todo_items"
        self._declared(name, "todo_items")
        entity_ids = tuple(entity_ids) if type(entity_ids) in (tuple, list) else None
        if entity_ids is None or len(entity_ids) > c.TODO_LISTS_PER_READ:
            raise c.CoreReadError("invalid_arguments")
        requests = [c.todo_items_payload(entity_id) for entity_id in entity_ids]
        if len(set(entity_ids)) != len(entity_ids):
            raise c.CoreReadError("invalid_arguments")
        if not entity_ids:
            # Nothing is dispatched, so no source is recorded.
            return _finished(name, None, set())
        outcomes: dict[str, ReadResult] = {}
        for entity_id, request in zip(entity_ids, requests):
            raw, reason = await self._dispatch(lambda request=request: self.client.command(request))
            outcomes[entity_id] = _unavailable(name, reason) if reason else project_todo_items(raw)
        failed = [outcome for outcome in outcomes.values() if outcome.status == c.UNAVAILABLE]
        if len(failed) == len(outcomes):
            return self._record(_unavailable(name, failed[0].reason))
        partial = {"item_failures"} if failed else set()
        if any(outcome.status == c.PARTIAL for outcome in outcomes.values()):
            partial.add("field_drift")
        return self._record(_finished(name, None, partial, items=outcomes))

    async def todo_item_rows(self, entity_id) -> ReadResult:
        """HAMCP-645: one ``todo.*`` list's whole item list, one
        ``todo/item/list`` read."""

        name = "todo_item_rows"
        self._declared(name, "todo_item_rows")
        payload = c.todo_item_rows_payload(entity_id)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason else project_todo_item_rows(raw))

    async def config_entry_subentries(self, entry_id) -> ReadResult:
        """HAMCP-601: one config entry's subentry list, one
        ``config_entries/subentries/list`` read with only its ``entry_id``."""

        name = "config_entry_subentries"
        self._declared(name, "subentry_rows")
        payload = c.config_entry_subentries_payload(entry_id)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason else project_config_entry_subentries(raw))

    async def calendar_events(self, entity_id, start, end) -> ReadResult:
        """HAMCP-645: one calendar's events in one window, one GET of the
        calendar events route."""

        name = "calendar_events"
        self._declared(name, "calendar_events")
        route = rest_route(name, entity_id, start, end)
        raw, reason = await self._dispatch(lambda: self.rest_client.request("GET", route))
        return self._record(_unavailable(name, reason) if reason else project_calendar_events(raw))

    async def scene_config(self, config_id) -> ReadResult:
        """HAMCP-645: one scene's stored configuration, one GET of the
        scene configuration route.

        HAMCP-681: Core's 401 (the route is admin only, Core 2026.12.0
        ``config/view.py`` ``require_admin``) is ``permission_failure``, and
        its 404 (the id is not in ``scenes.yaml``) is ``not_found``.
        """

        name = "scene_config"
        self._declared(name, "scene_config")
        route = rest_route(name, config_id)
        raw, reason = await self._dispatch(
            lambda: self.rest_client.request("GET", route, expected_statuses=_SCENE_CONFIG_STATUSES))
        if reason is None and type(raw) is ExpectedHttpStatus:
            if raw.status == 404:
                # Not a failed read: Core has no stored scene of this id. The
                # one ``not_found`` source, so set here, not in the shared table.
                return self._record(ReadResult(name, c.UNAVAILABLE, "not_found"))
            reason = {401: "permission_failure"}.get(raw.status, "command_failed")
        return self._record(_unavailable(name, reason) if reason else project_scene_config(raw, config_id))

    async def zha_device_rows(self) -> ReadResult:
        """HAMCP-601: every ZHA device's ``lqi`` and ``rssi``, from
        ``zha/devices`` (admin only in Core; a refusal is
        ``permission_failure``)."""

        read = self._declared("zha_devices", "zha_devices")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(read.name, reason) if reason else project_zha_devices(raw))

    async def zwave_node_status(self, device_id) -> ReadResult:
        """HAMCP-601: one Z-Wave JS node's status, one ``zwave_js/node_status``
        read for one device registry id."""

        name = "zwave_node_status"
        self._declared(name, "zwave_node_status")
        payload = c.zwave_node_status_payload(device_id)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason else project_zwave_node_status(raw))

    async def matter_node_diagnostics(self, device_id, observe: Callable[[str], None] | None = None) -> ReadResult:
        """HAMCP-601 (D32): one Matter node's diagnostics, one
        ``matter/node_diagnostics`` read for one device registry id. The one
        production callers: ``list_devices`` with ``include_matter_diagnostics=true``
        on an exact device lookup (HAMCP-673), once per device, never in a
        loop; and HAMCP-747's ``get_system_health`` with ``radio="matter"`` and
        ``detail="nodes"``, one device at a time for the nodes of one page (at
        most ``radio_health.MATTER_PAGE_NODES``, under a deadline). Never by
        default. ``observe`` (that caller only) is given
        ``matter_diagnostics_identifiers`` of the raw reply before projection;
        the result is the same with or without it."""

        name = "matter_node_diagnostics"
        self._declared(name, "matter_node_diagnostics")
        payload = c.matter_node_diagnostics_payload(device_id)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        if observe is not None and not reason:
            for value in matter_diagnostics_identifiers(raw):
                observe(value)
        return self._record(_unavailable(name, reason) if reason
                            else project_matter_node_diagnostics(raw))

    async def service_translations(self, language) -> ReadResult:
        """HAMCP-601: every service's name, description and field texts in
        one language, one ``frontend/get_translations`` read (category
        ``services``)."""

        name = "service_translations"
        self._declared(name, "service_translations")
        payload = c.service_translations_payload(language)
        raw, reason = await self._dispatch(lambda: self.client.command(payload))
        return self._record(_unavailable(name, reason) if reason else project_service_translations(raw))

    async def repair_issues(self) -> ReadResult:
        """HAMCP-591: the active, not hidden repair issues."""

        read = self._declared("repair_issues", "issues")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(read.name, reason) if reason else project_repair_issues(raw))

    async def theme_names(self) -> ReadResult:
        """HAMCP-621: the theme names and the two default names, one
        ``frontend/get_themes`` read."""

        read = self._declared("themes", "themes")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(read.name, reason) if reason else project_themes(raw))

    async def person_rows(self) -> ReadResult:
        """HAMCP-645: every person, from ``person/list``."""

        read = self._declared("persons", "persons")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        return self._record(_unavailable(read.name, reason) if reason else project_persons(raw))

    async def system_health(self) -> ReadResult:
        """HAMCP-591 B4: the one bounded ``system_health/info``
        subscription (``clients/websocket.py`` ``read_system_health``)."""

        name = "system_health"
        self._declared(name, "subscription")
        raw, reason = await self._dispatch(self.client.read_system_health)
        return self._record(_unavailable(name, reason) if reason else project_system_health(raw))

    async def thread_datasets(self) -> ReadResult:
        """HAMCP-747: Core's Thread dataset list, one ``thread/list_datasets``
        read (admin only in Core)."""

        read = self._declared("thread_datasets", "thread_datasets")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}), _RADIO_CODES)
        return self._record(_unavailable(read.name, reason) if reason else project_thread_datasets(raw))

    async def otbr_info(self) -> ReadResult:
        """HAMCP-747: each OpenThread border router entry, one ``otbr/info``
        read (admin only in Core)."""

        read = self._declared("otbr_info", "otbr_info")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}), _RADIO_CODES)
        return self._record(_unavailable(read.name, reason) if reason else project_otbr_info(raw))

    async def thread_routers(self) -> ReadResult:
        """HAMCP-747 (ruling E2): the border routers seen in one bounded
        ``thread/discover_routers`` window (``clients/websocket.py``
        ``read_thread_routers``; admin only in Core)."""

        name = "thread_routers"
        self._declared(name, "thread_routers")
        raw, reason = await self._dispatch(self.client.read_thread_routers, _RADIO_CODES)
        return self._record(_unavailable(name, reason) if reason else project_thread_routers(raw))

    async def matter_topology(self) -> ReadResult:
        """HAMCP-747 (2.18 A2): Matter Server's cached graph, one
        ``matter/network_topology`` read with ``refresh`` false
        (``clients/websocket.py`` ``read_matter_topology``; admin only in
        Core)."""

        name = "matter_topology"
        self._declared(name, "matter_topology")
        raw, reason = await self._dispatch(self.client.read_matter_topology, _MATTER_TOPOLOGY_CODES)
        return self._record(_unavailable(name, reason) if reason else project_matter_topology(raw))

    async def zwave_network_status(self, entry_id) -> ReadResult:
        """HAMCP-675 (2.18 A3): one Z-Wave JS network's client and controller
        state, one ``zwave_js/network_status`` read for one config entry
        (``clients/websocket.py`` ``read_zwave_network_status``; admin only in
        Core)."""

        name = "zwave_network_status"
        self._declared(name, "zwave_network_status")
        payload = c.zwave_network_status_payload(entry_id)
        raw, reason = await self._dispatch(lambda: self.client.read_zwave_network_status(payload["entry_id"]),
                                           _ZWAVE_NETWORK_CODES)
        return self._record(_unavailable(name, reason) if reason else project_zwave_network_status(raw))

    async def zha_network_devices(self) -> ReadResult:
        """HAMCP-675 (2.18 A3): every ZHA device for the radio health, one
        ``zha/devices`` read on its own bounded connection
        (``clients/websocket.py`` ``read_zha_devices``; admin only in Core).
        ``zha_device_rows`` keeps ``get_device``'s read."""

        name = "zha_devices"
        self._declared(name, "zha_devices")
        raw, reason = await self._dispatch(self.client.read_zha_devices, _ZHA_DEVICES_CODES)
        return self._record(_unavailable(name, reason) if reason else project_zha_network(raw))

    async def dashboard_configs(self, targets, measure: Callable[[dict], int], *,
                                deadline: float | None = None,
                                monotonic: Callable[[], float] | None = None) -> ReadResult:
        """``lovelace/config`` for each target in order (``None`` is the
        default dashboard), pipelined in chunks of ``CONFIG_CHUNK``.

        Each configuration goes to ``measure`` and is then dropped; ``value``
        maps each target read to its score. ``items`` maps each target to
        "read", "not_found" (Core's ``config_not_found``: an unknown
        dashboard or one with no saved configuration) or "failed". A
        failed chunk fails its targets, and once ``monotonic()`` (the
        caller's clock, required with a deadline) reaches ``deadline`` no
        further chunk is sent and the rest fail; either
        makes the result partial, and every target failing makes it
        unavailable.
        """

        name = "dashboard_config"
        self._declared(name, "config")
        targets = tuple(targets) if type(targets) in (tuple, list) else None
        if (targets is None or len(targets) > c.MAX_DASHBOARDS + 1
                or not all(target is None or type(target) is str for target in targets)
                or len(set(targets)) != len(targets) or not callable(measure)
                or not (deadline is None
                        or (type(deadline) in (int, float) and callable(monotonic)))):
            raise c.CoreReadError("invalid_arguments")
        payloads = [c.config_payload(target) for target in targets]
        if not targets:
            return _finished(name, MappingProxyType({}), set())
        items: dict[Any, str] = {}
        scores: dict[Any, int] = {}
        reasons: list[str] = []
        for start in range(0, len(targets), c.CONFIG_CHUNK):
            chunk = targets[start:start + c.CONFIG_CHUNK]
            batch = payloads[start:start + c.CONFIG_CHUNK]
            if deadline is not None and monotonic() >= deadline:
                reasons.append("timeout")
                items.update(dict.fromkeys(targets[start:], "failed"))
                break
            raw, reason = await self._dispatch(lambda batch=batch: self.client.command_batch(batch))
            if reason is None and (type(raw) is not list or len(raw) != len(chunk)):
                reason = "invalid_response"
            if reason:
                reasons.append(reason)
                items.update(dict.fromkeys(chunk, "failed"))
                continue
            for target, outcome in zip(chunk, raw):
                items[target], score = _config_outcome(outcome, measure)
                if score is not None:
                    scores[target] = score
        failed = sum(1 for outcome in items.values() if outcome == "failed")
        if failed == len(targets):
            return self._record(_unavailable(name, reasons[0] if reasons else "command_failed"))
        partial = {"item_failures"} if failed else set()
        return self._record(_finished(name, MappingProxyType(scores), partial, items=items))

    async def dashboard_rows(self) -> ReadResult:
        """HAMCP-640: Core's whole dashboard list, each row as Core sent it.

        ``value`` is the tuple of the mapping rows in Core's order. The
        default dashboard Core always holds is not listed. A row that is not
        a mapping is dropped and makes the result partial (``malformed_rows``);
        the provider decides which fields of a row it reports.
        """

        name = "dashboards"
        read = self._declared(name, "rows")
        raw, reason = await self._dispatch(lambda: self.client.command({"type": read.command}))
        if reason:
            return self._record(_unavailable(name, reason))
        if type(raw) is not list:
            return self._record(_unavailable(name, "invalid_response"))
        if len(raw) > c.MAX_ITEMS:
            # The body is withheld; only its length is reported.
            return self._record(ReadResult(name, c.UNAVAILABLE, "inventory_bound_exceeded",
                                           observed=len(raw)))
        rows = tuple(row for row in raw if type(row) is dict)
        partial = {"malformed_rows"} if len(rows) != len(raw) else set()
        return self._record(_finished(name, rows, partial, len(raw) - len(rows)))

    async def dashboard_body(self, target) -> ReadResult:
        """HAMCP-640: one ``lovelace/config`` body (``None`` is the default
        dashboard), kept whole.

        ``items[target]`` is ``read`` with the mapping in ``value``, or
        ``not_found`` (Core's ``config_not_found``: an unknown dashboard or
        one with no saved configuration) with no value. Any other outcome is
        unavailable. No ``force`` is sent.
        """

        name = "dashboard_config"
        self._declared(name, "config")
        payload = c.config_payload(target)
        raw, reason = await self._dispatch(lambda: self.client.command_batch([payload]))
        if reason is None and (type(raw) is not list or len(raw) != 1):
            reason = "invalid_response"
        if reason:
            return self._record(_unavailable(name, reason))
        outcome = raw[0]
        if type(outcome) is not tuple or len(outcome) != 2:
            return self._record(_unavailable(name, "invalid_response"))
        ok, value = outcome
        if ok is True:
            if type(value) is not dict:
                return self._record(_unavailable(name, "invalid_response"))
            return self._record(_finished(name, value, set(), items={target: "read"}))
        if ok is False and value == "config_not_found":
            return self._record(_finished(name, None, set(), items={target: "not_found"}))
        return self._record(_unavailable(name, "command_failed"))


def _config_outcome(outcome: Any, measure: Callable[[dict], int]) -> tuple[str, int | None]:
    """One ``lovelace/config`` batch outcome and its score; the body is not
    kept."""

    if type(outcome) is not tuple or len(outcome) != 2:
        return "failed", None
    ok, value = outcome
    if ok is True:
        if type(value) is not dict:
            return "failed", None
        score = measure(value)
        return ("read", score) if type(score) is int else ("failed", None)
    return ("not_found" if ok is False and value == "config_not_found" else "failed"), None
