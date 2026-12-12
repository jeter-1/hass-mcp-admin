"""Closed per-row projections of the native lists (HAMCP-591).

Each projection names every field it returns; any other Core key is
ignored, never passed through. A present value of the wrong kind is
withheld (``None``) and named in ``invalid_fields``; an absent optional
attribute is ``None`` and is not drift.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
from typing import Any

from ..sanitization import REDACTION_MARKER
from ..search.core_reads import INVALID
from . import contracts as c

_ABSENT = object()


def _optional_str(attributes: dict, key: str, field: str, invalid: list[str]) -> str | None:
    value = attributes.get(key)
    if value is None or type(value) is str:
        return value
    invalid.append(field)
    return None


def _optional_time(row: dict, key: str, invalid: list[str]) -> float | None:
    # A registry time is a float timestamp (``datetime.timestamp()``).
    value = row.get(key)
    if value is None or type(value) in (int, float):
        return value
    invalid.append(key)
    return None


def _members(attributes: dict, invalid: list[str], key: str = "entity_id",
             field: str = "entity_ids") -> tuple[int | None, list[str] | None, bool]:
    """A member id list (``entity_id`` by default): its count, its first
    MAX_MEMBERS ids and whether it was capped. Absent or null is ``None``,
    not drift; a wrong kind is withheld and ``field`` is named."""

    members = attributes.get(key, _ABSENT)
    if members is _ABSENT or members is None:
        return None, None, False
    if type(members) is list and all(type(item) is str for item in members):
        return len(members), list(members[: c.MAX_MEMBERS]), len(members) > c.MAX_MEMBERS
    invalid.append(field)
    return None, None, False


def project_label(row: dict) -> tuple[dict[str, Any], list[str]]:
    """A label registry row's allowlisted fields and sorted invalid names."""

    invalid: list[str] = []
    fields = {
        "name": _optional_str(row, "name", "name", invalid),
        "color": _optional_str(row, "color", "color", invalid),
        "icon": _optional_str(row, "icon", "icon", invalid),
        "description": _optional_str(row, "description", "description", invalid),
        "created_at": _optional_time(row, "created_at", invalid),
        "modified_at": _optional_time(row, "modified_at", invalid),
    }
    return fields, sorted(invalid)


def project_category(row: dict, scope: str) -> tuple[dict[str, Any], list[str]]:
    """A category registry row's allowlisted fields, with the read's scope."""

    invalid: list[str] = []
    fields = {
        "scope": scope,
        "name": _optional_str(row, "name", "name", invalid),
        "icon": _optional_str(row, "icon", "icon", invalid),
        "created_at": _optional_time(row, "created_at", invalid),
        "modified_at": _optional_time(row, "modified_at", invalid),
    }
    return fields, sorted(invalid)


def _context(row: dict, invalid: list[str]) -> dict[str, str | None] | None:
    value = row.get("context")
    if value is None:
        return None
    if type(value) is not dict:
        invalid.append("context")
        return None
    context = {}
    for key in ("id", "parent_id", "user_id"):
        item = value.get(key)
        if item is not None and type(item) is not str:
            invalid.append("context")
            return None
        context[key] = item
    return context


def project_group(entity_id: str, row: dict) -> tuple[dict[str, Any], list[str], bool]:
    """A ``group.*`` state row's allowlisted fields.

    Returns the fields, the sorted invalid field names and whether the
    member list was capped. ``auto`` is false when absent, as Core sets it
    only for groups a service created.
    """

    invalid: list[str] = []
    state = row.get("state")
    if state is INVALID or type(state) is not str:
        invalid.append("state")
        state = None
    times = {key: _optional_str(row, key, key, invalid)
             for key in ("last_changed", "last_updated", "last_reported")}
    context = _context(row, invalid)
    attributes = row.get("attributes")
    if attributes is INVALID or type(attributes) is not dict:
        invalid.append("attributes")
        attributes = None
    name = icon = order = count = entity_ids = auto = None
    truncated = False
    if attributes is not None:
        name = _optional_str(attributes, "friendly_name", "friendly_name", invalid)
        icon = _optional_str(attributes, "icon", "icon", invalid)
        count, entity_ids, truncated = _members(attributes, invalid)
        order = attributes.get("order")
        if order is not None and type(order) is not int:
            invalid.append("order")
            order = None
        auto = attributes.get("auto", False)
        if type(auto) is not bool:
            invalid.append("auto")
            auto = None
    return ({"object_id": entity_id.removeprefix("group."), "friendly_name": name, "icon": icon,
             "state": state, "member_count": count, "entity_ids": entity_ids,
             "entity_ids_truncated": truncated, "order": order, "auto": auto, **times,
             "context": context}, sorted(invalid), truncated)


def project_scene(row: dict) -> tuple[dict[str, Any], list[str], bool]:
    """A scene state row's allowlisted attributes.

    Returns the fields, the sorted invalid field names and whether the
    member list was capped. The state (the last activation time), the
    context and every other attribute are never read.
    """

    attributes = row.get("attributes")
    if attributes is INVALID or type(attributes) is not dict:
        return ({"name": None, "icon": None, "scene_id": None, "member_count": None,
                 "entity_ids": None, "entity_ids_truncated": False}, ["attributes"], False)
    invalid: list[str] = []
    name = _optional_str(attributes, "friendly_name", "name", invalid)
    icon = _optional_str(attributes, "icon", "icon", invalid)
    scene_id = _optional_str(attributes, "id", "scene_id", invalid)
    count, entity_ids, truncated = _members(attributes, invalid)
    return ({"name": name, "icon": icon, "scene_id": scene_id, "member_count": count,
             "entity_ids": entity_ids, "entity_ids_truncated": truncated}, sorted(invalid), truncated)


def project_helper(row: Any) -> tuple[str | None, list[str]]:
    """A stored helper's name and its invalid field names.

    Core reduces a wrong-kind or missing required ``name`` to ``INVALID``;
    a tag's name may be absent or null (``tag_list`` requires no field).
    """

    if type(row) is not dict:
        return None, ["name"]
    name = row.get("name")
    if name is None or type(name) is str:
        return name, []
    return None, ["name"]


# HAMCP-676: of a configuration read's notes, only the package merge's shape
# note leaves a domain's items whole; any other limitation, or a file or
# include outside the mount or unreadable, may hide an item.
_YAML_WHOLE_LIMITATIONS = frozenset({"package_merge_shape_inferred"})
_YAML_INCOMPLETE = frozenset({"outside_mount", "unreadable"})


def _yaml_name(conf: Any) -> tuple[str | None, str]:
    """A YAML helper's name and its state: ``ok``, ``withheld`` (the
    configuration read redacted it, or it is a ``!secret``, ``!env_var`` or
    ``!input`` reference, never resolved) or ``invalid``."""

    if type(conf) is str and REDACTION_MARKER.fullmatch(conf):
        return None, "withheld"
    if conf is None:
        return None, "ok"
    name = conf.get("name")
    if name is None:
        return None, "ok"
    if type(name) is dict or (type(name) is str and REDACTION_MARKER.fullmatch(name)):
        return None, "withheld"
    if type(name) is not str:
        return None, "invalid"
    return name, "ok"


def _yaml_outcome_value(outcome: Any) -> tuple[Any, set[str]]:
    """The value of a ``search.config_files.read_native_yaml_path`` outcome
    (None when nothing was found) and its reasons.

    Any outcome but ``success`` with a well-typed sealed envelope (the
    reader fails closed on a failed or unsanitized read) is
    ``configuration_files_unavailable``; a file, include or package not
    read is ``configuration_files_partial`` (it may hide an item).
    """

    data = outcome.get("data") if type(outcome) is dict and outcome.get("success") is True else None
    if (type(data) is not dict or type(data.get("not_read")) is not list
            or type(data.get("limitations")) is not list
            or not all(type(name) is str for name in (*data["not_read"], *data["limitations"]))):
        return None, {"configuration_files_unavailable"}
    reasons: set[str] = set()
    if (set(data["not_read"]) & _YAML_INCOMPLETE
            or any(limitation not in _YAML_WHOLE_LIMITATIONS for limitation in data["limitations"])):
        reasons.add("configuration_files_partial")
    return (data.get("value") if data.get("found") is True else None), reasons


def project_yaml_helpers(helper_type: str, outcome: Any) -> tuple[list[tuple[str, str | None, str]], set[str]]:
    """HAMCP-676: one YAML helper domain's ``(id, name, name_state)`` items
    from a ``search.config_files.read_native_yaml_path`` outcome, and its
    reasons.

    Only the ids and names leave; every setting stays in the outcome. Any
    outcome but ``success`` with a well-typed sealed envelope (the reader
    fails closed on a failed or unsanitized read) is
    ``configuration_files_unavailable``; a file, include or package not read
    is ``configuration_files_partial``. A key that is not a slug, or an item
    that is not a mapping (or null, for a keyed domain), is dropped
    (``malformed_rows``). A zone list item is named by its 1-based position
    (``position-00001``), as Core gives a YAML zone no id.
    """

    value, reasons = _yaml_outcome_value(outcome)
    if value is None:
        return [], reasons
    if helper_type == "zone":
        listed = value if type(value) is list else [value]
        entries = [(f"position-{at:05d}", conf) for at, conf in enumerate(listed, 1)]
    elif type(value) is dict:
        entries = []
        for key, conf in value.items():
            if type(key) is not str or c.YAML_HELPER_ID.fullmatch(key) is None:
                reasons.add("malformed_rows")
                continue
            entries.append((key, conf))
    else:
        return [], reasons | {"malformed_rows"}
    items = []
    for item_id, conf in entries:
        withheld = type(conf) is str and REDACTION_MARKER.fullmatch(conf) is not None
        if not (withheld or type(conf) is dict or (conf is None and helper_type != "zone")):
            reasons.add("malformed_rows")
            continue
        items.append((item_id, *_yaml_name(conf)))
    return items, reasons


def _yaml_scene_id(value: Any) -> str | None:
    # Core's ``cv.string`` on a scene's ``id``: a scalar becomes its text.
    if value is None or type(value) not in (str, int, float, bool):
        return None
    return str(value)


def project_yaml_scenes(outcome: Any, config_id: str) -> tuple[list[dict], set[str]]:
    """HAMCP-681: the ``scene:`` items whose ``id`` is ``config_id``, from a
    ``search.config_files.read_native_yaml_path`` outcome, and its reasons.

    Core 2026.11.3 ``scene/__init__.py`` ``_hass_domain_validator``: an item
    with no ``platform`` is one scene, an item of the ``homeassistant``
    platform lists its scenes under ``states``, and any other platform's
    item is not a YAML scene. The outcome's reasons are
    ``_yaml_outcome_value``'s.
    """

    value, reasons = _yaml_outcome_value(outcome)
    if value is None:
        return [], reasons
    matches = []
    for item in value if type(value) is list else [value]:
        if type(item) is not dict:
            continue
        platform = item.get("platform")
        if platform is None:
            scenes = [item]
        elif platform == "homeassistant":
            states = item.get("states")
            scenes = states if type(states) is list else [states]
        else:
            continue
        matches.extend(scene for scene in scenes
                       if type(scene) is dict and _yaml_scene_id(scene.get("id")) == config_id)
    return matches, reasons


_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")
_SLASHES = "/\\"
# WHATWG URL parsing drops tabs and newlines anywhere and C0 controls and
# spaces at either end, so a browser reads past them.
_DROPPED = str.maketrans("", "", "\t\n\r")
_EDGES = "".join(chr(code) for code in range(0x21))


def strip_url(url: str) -> tuple[str, list[str]]:
    """``url`` without its fragment, query and user information, and the
    sorted names of the parts withheld.

    Sheet B2 names the query ("tokens can live there"); a fragment or user
    information can carry a credential too. The URL is first normalized as
    a browser reads it (tabs and newlines removed, C0 controls and spaces
    trimmed). It is cut at the first ``#``, then the first ``?``. The
    authority follows a scheme (after any slashes, as a browser reads
    ``http:user@host``) or a leading ``//``, and runs to the next ``/`` or
    ``\\``; everything up to its last ``@`` is withheld. Nothing is decoded
    or resolved.
    """

    withheld = []
    head = url.translate(_DROPPED).strip(_EDGES)
    head, separator, _ = head.partition("#")
    if separator:
        withheld.append("fragment")
    head, separator, _ = head.partition("?")
    if separator:
        withheld.append("query")
    scheme = _SCHEME.match(head)
    start = scheme.end() if scheme else 0
    if scheme or head[:2] in ("//", "\\\\", "/\\", "\\/"):
        while start < len(head) and head[start] in _SLASHES:
            start += 1
        end = min((position for position in (head.find("/", start), head.find("\\", start))
                   if position >= 0), default=len(head))
        at = head.rfind("@", start, end)
        if at >= 0:
            withheld.append("userinfo")
            head = head[:start] + head[at + 1:]
    return head, sorted(withheld)


def project_resource(row: Any) -> tuple[dict[str, Any], list[str]]:
    """A dashboard resource's type and stripped URL; ``url_withheld`` names
    the URL parts removed. A type outside Core's set is withheld."""

    invalid: list[str] = []
    resource_type = row.get("type") if type(row) is dict else None
    if type(resource_type) is not str or resource_type not in c.RESOURCE_TYPES:
        invalid.append("type")
        resource_type = None
    url = row.get("url") if type(row) is dict else None
    withheld: list[str] = []
    if type(url) is str:
        url, withheld = strip_url(url)
    else:
        invalid.append("url")
        url = None
    return {"type": resource_type, "url": url, "url_withheld": withheld}, sorted(invalid)


def _coordinate(attributes: dict, key: str, limit: float, invalid: list[str]) -> float | None:
    """A zone's latitude or longitude, unrounded. Absent or null is ``None``;
    a non-number, a boolean or a number outside +-``limit`` degrees (NaN and
    the infinities compare outside it) is withheld and named."""

    value = attributes.get(key)
    if value is None:
        return None
    if type(value) in (int, float) and -limit <= value <= limit:
        return value
    invalid.append(key)
    return None


def project_zone(row: dict) -> tuple[dict[str, Any], list[str], set[str]]:
    """A ``zone.*`` state row's allowlisted attributes, its sorted invalid
    names and its own reasons.

    HAMCP-599 (sheet B1, Codex subject: "your data to your own AI clients"):
    ``latitude`` and ``longitude`` are returned unrounded, and the
    ``persons`` and ``device_trackers`` ids with the same projection and cap
    as a group's members (``_members``); ``person_count`` and
    ``device_tracker_count`` are the full lengths. ``personal_data`` names
    the personal fields this row returns with a value (an empty id list is
    not one). The state is never read.
    ``zone.home``'s name is returned like every other zone's (Q-F).
    """

    attributes = row.get("attributes")
    if attributes is INVALID or type(attributes) is not dict:
        return ({"name": None, "icon": None, "radius": None, "passive": None, "editable": None,
                 "latitude": None, "longitude": None, "person_count": None, "person_ids": None,
                 "person_ids_truncated": False, "device_tracker_count": None, "device_tracker_ids": None,
                 "device_tracker_ids_truncated": False, "personal_data": []}, ["attributes"], set())
    invalid: list[str] = []
    name = _optional_str(attributes, "friendly_name", "name", invalid)
    icon = _optional_str(attributes, "icon", "icon", invalid)
    radius = attributes.get("radius")
    if radius is not None and type(radius) not in (int, float):
        invalid.append("radius")
        radius = None
    flags = {}
    for key in ("passive", "editable"):
        value = attributes.get(key)
        if value is not None and type(value) is not bool:
            invalid.append(key)
            value = None
        flags[key] = value
    latitude = _coordinate(attributes, "latitude", 90, invalid)
    longitude = _coordinate(attributes, "longitude", 180, invalid)
    person_count, person_ids, persons_capped = _members(attributes, invalid, "persons", "person_count")
    tracker_count, tracker_ids, trackers_capped = _members(
        attributes, invalid, "device_trackers", "device_tracker_count")
    personal = {"latitude": latitude, "longitude": longitude, "person_ids": person_ids,
                "device_tracker_ids": tracker_ids}
    return ({"name": name, "icon": icon, "radius": radius, **flags, "latitude": latitude,
             "longitude": longitude, "person_count": person_count, "person_ids": person_ids,
             "person_ids_truncated": persons_capped, "device_tracker_count": tracker_count,
             "device_tracker_ids": tracker_ids, "device_tracker_ids_truncated": trackers_capped,
             "personal_data": sorted(key for key, value in personal.items() if value not in (None, []))},
            sorted(invalid), {"member_list_truncated"} if persons_capped or trackers_capped else set())


# HAMCP-679: a to-do list's state is Core's count of its ``needs_action``
# items as decimal text, or Core's ``unknown`` / ``unavailable``.
_TODO_OPEN_COUNT = re.compile(r"[0-9]{1,9}\Z")
_TODO_STATE_REASONS = {"unknown": "state_unknown", "unavailable": "state_unavailable"}


def _todo_state(row: dict, invalid: list[str]) -> tuple[int | None, str | None]:
    """``(state, state_reason)``: the open count as an int; ``unknown`` and
    ``unavailable`` are null with their own reason (architect, 2026-12-11);
    any other value is withheld and named ``state``."""

    value = row.get("state")
    if type(value) is str:
        if _TODO_OPEN_COUNT.match(value):
            return int(value), None
        if value in _TODO_STATE_REASONS:
            return None, _TODO_STATE_REASONS[value]
    invalid.append("state")
    return None, None


def project_todo_list(row: dict) -> tuple[dict[str, Any], list[str]]:
    """A ``todo.*`` state row's allowlisted attributes, its state (the open
    item count, HAMCP-679) with its ``state_reason``, and sorted invalid
    names."""

    invalid: list[str] = []
    state, state_reason = _todo_state(row, invalid)
    attributes = row.get("attributes")
    if attributes is INVALID or type(attributes) is not dict:
        return ({"name": None, "icon": None, "supported_features": None, "state": state,
                 "state_reason": state_reason}, sorted({*invalid, "attributes"}))
    name = _optional_str(attributes, "friendly_name", "name", invalid)
    icon = _optional_str(attributes, "icon", "icon", invalid)
    features = attributes.get("supported_features")
    if features is not None and type(features) is not int:
        invalid.append("supported_features")
        features = None
    return ({"name": name, "icon": icon, "supported_features": features, "state": state,
             "state_reason": state_reason}, sorted(invalid))


def _optional_bool(row: dict, key: str, invalid: list[str]) -> bool | None:
    value = row.get(key)
    if value is None or type(value) is bool:
        return value
    invalid.append(key)
    return None


def _optional_int(row: dict, key: str, invalid: list[str]) -> int | None:
    value = row.get(key)
    if value is None or type(value) is int:
        return value
    invalid.append(key)
    return None


def _iso_time(value: Any) -> str | None:
    """A registry timestamp (``datetime.timestamp()``) as UTC ISO text, or
    ``None`` for a value that is not a plausible time."""

    if type(value) not in (int, float) or type(value) is bool:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def project_config_entry(row: dict, log_levels) -> tuple[dict[str, Any], list[str]]:
    """HAMCP-645: a config entry's allowlisted fields and sorted invalid names.

    ``data``, ``options``, ``unique_id`` and the translation placeholders
    are never returned. ``log_levels`` is the ``logger/log_info`` rows by
    domain, or ``None`` when that read was unavailable; a domain Core does
    not list has a null level, which is not drift.
    """

    invalid: list[str] = []
    fields: dict[str, Any] = {}
    for key in ("domain", "title", "state"):
        value = row.get(key)
        if value is INVALID or type(value) is not str:
            invalid.append(key)
            value = None
        fields[key] = value
    if fields["state"] is not None and fields["state"] not in c.CONFIG_ENTRY_STATES:
        fields["state"] = None
        invalid.append("state")
    fields["reason"] = _optional_str(row, "reason", "reason", invalid)
    fields["error_reason_translation_key"] = _optional_str(
        row, "error_reason_translation_key", "error_reason_translation_key", invalid)
    fields["source"] = _optional_str(row, "source", "source", invalid)
    fields["disabled_by"] = _optional_str(row, "disabled_by", "disabled_by", invalid)
    for key in ("supports_options", "supports_unload", "supports_reconfigure", "supports_remove_device",
                "pref_disable_new_entities", "pref_disable_polling"):
        fields[key] = _optional_bool(row, key, invalid)
    fields["num_subentries"] = _optional_int(row, "num_subentries", invalid)
    fields["created_at"] = _optional_time(row, "created_at", invalid)
    fields["modified_at"] = _optional_time(row, "modified_at", invalid)
    level = name = None
    domain = fields["domain"]
    if log_levels is not None and domain is not None:
        logged = log_levels.get(domain)
        if logged is not None:
            level = logged.get("level")
            if level is INVALID or level is None:
                invalid.append("log_level")
                level = None
            else:
                name = c.LOG_LEVEL_NAMES.get(level)
                if name is None:
                    invalid.append("log_level")
    fields["log_level"] = name
    fields["log_level_value"] = level
    return fields, sorted(set(invalid))


def project_subentries(rows) -> tuple[dict[str, Any], list[str], set[str]]:
    """HAMCP-601: one entry's ``subentries`` fields: ``subentry_count`` (what
    Core listed), up to ``MAX_SUBENTRIES`` rows of ``subentry_id``,
    ``subentry_type`` and ``title``, and ``subentries_truncated``. A subentry's
    ``unique_id`` and data are never returned. A row that is not a mapping, or
    whose ``subentry_id`` is missing, not a string or over its bound, is left
    out; a ``subentry_type`` or ``title`` that is not a string within its bound
    becomes null and the row stays. Each case names ``subentries`` as an
    invalid field."""

    invalid: list[str] = []
    own: set[str] = set()
    kept: list[dict[str, Any]] = []
    for row in rows:
        if row is INVALID:
            invalid.append("subentries")
            continue
        fields = {}
        for key, bound in (("subentry_id", c.MAX_SUBENTRY_ID), ("subentry_type", c.MAX_SUBENTRY_ID),
                           ("title", c.MAX_SUBENTRY_TEXT)):
            value = row.get(key)
            if value is not None and (type(value) is not str or len(value) > bound):
                invalid.append("subentries")
                value = None
            fields[key] = value
        if type(fields["subentry_id"]) is not str or not fields["subentry_id"]:
            invalid.append("subentries")
            continue
        kept.append(fields)
    truncated = len(kept) > c.MAX_SUBENTRIES
    if truncated:
        own.add("member_list_truncated")
    return ({"subentry_count": len(rows), "subentries": kept[:c.MAX_SUBENTRIES],
             "subentries_truncated": truncated}, sorted(set(invalid)), own)


def project_repair(issue: dict) -> tuple[dict[str, Any], list[str]]:
    """HAMCP-645: one ``repair_issues`` row (already reduced to ha-mcp's
    projection fields) with a withheld field named. ``ignored`` is a
    dismissed issue."""

    invalid: list[str] = []
    fields: dict[str, Any] = {}
    for key in ("issue_id", "domain", "severity", "translation_key", "ignored", "dismissed_version",
                "is_fixable", "breaks_in_ha_version", "created", "issue_domain"):
        value = issue.get(key)
        if value is INVALID or (key == "severity" and value is not None and value not in c.REPAIR_SEVERITIES):
            invalid.append(key)
            value = None
        fields[key] = value
    return fields, sorted(invalid)


def project_dead_entity(entity_id: str, kind: str, state: dict | None,
                        registry: dict | None) -> tuple[dict[str, Any], list[str]]:
    """HAMCP-645: a dead entity's allowlisted fields.

    ``since`` is the state's ``last_changed`` for a restored state, else the
    registry row's ``modified_at`` (a registered entity with no state has no
    other time); ``since_basis`` names which. Neither the state's value nor
    its attributes beyond the friendly name are returned.
    """

    invalid: list[str] = []
    name = since = basis = platform = config_entry_id = None
    if state is not None:
        attributes = state.get("attributes")
        if type(attributes) is dict:
            name = _optional_str(attributes, "friendly_name", "name", invalid)
        last_changed = state.get("last_changed")
        if type(last_changed) is str:
            since, basis = last_changed, "state_last_changed"
        elif last_changed is not None:
            invalid.append("since")
    if registry is not None:
        platform_value = registry.get("platform")
        if platform_value is INVALID or type(platform_value) is not str:
            invalid.append("platform")
        else:
            platform = platform_value
        if name is None:
            name = (_optional_str(registry, "name", "name", invalid)
                    or _optional_str(registry, "original_name", "name", invalid))
        config_entry_id = _optional_str(registry, "config_entry_id", "config_entry_id", invalid)
        if since is None:
            modified = registry.get("modified_at")
            since = _iso_time(modified)
            if since is not None:
                basis = "registry_modified_at"
            elif modified is not None:
                invalid.append("since")
    fields = {"kind": kind, "name": name, "platform": platform, "config_entry_id": config_entry_id,
              "since": since, "since_basis": basis}
    return fields, sorted(set(invalid))


def project_config_flow(row: dict) -> tuple[dict[str, Any], list[str]]:
    """HAMCP-645: an in-progress config flow's ``handler`` (the integration
    domain), ``source`` (``context.source``) and ``step_id``. The rest of
    its context (title placeholders, unique id, discovery details) is not
    returned."""

    invalid: list[str] = []
    handler = row.get("handler")
    if handler is INVALID or type(handler) is not str:
        invalid.append("handler")
        handler = None
    context = row.get("context")
    source = None
    if context is INVALID or type(context) is not dict:
        invalid.append("source")
    else:
        source = _optional_str(context, "source", "source", invalid)
    step_id = _optional_str(row, "step_id", "step_id", invalid)
    return {"handler": handler, "source": source, "step_id": step_id}, sorted(set(invalid))


def project_person(row: dict) -> tuple[dict[str, Any], list[str], set[str]]:
    """HAMCP-645: a person's ``name``, ``source`` (``storage`` or ``config``),
    ``has_user``, ``has_picture`` and up to ``MAX_MEMBERS`` tracker entity ids
    (``device_trackers_truncated`` says whether the list was capped).
    The linked ``user_id`` and the picture path are never returned."""

    invalid: list[str] = []
    own: set[str] = set()
    fields: dict[str, Any] = {"name": row.get("name"), "source": row.get("source")}
    if fields["name"] is INVALID:
        invalid.append("name")
        fields["name"] = None
    for key in ("has_user", "has_picture"):
        value = row.get(key)
        if value is INVALID:
            invalid.append(key)
            value = None
        fields[key] = value
    trackers = row.get("device_trackers")
    capped = False
    if trackers is INVALID:
        invalid.append("device_trackers")
        trackers = None
    else:
        trackers = list(trackers)
        if len(trackers) > c.MAX_MEMBERS:
            trackers = trackers[:c.MAX_MEMBERS]
            capped = True
            own.add("member_list_truncated")
    fields["device_trackers"] = trackers
    fields["device_trackers_truncated"] = capped
    return fields, sorted(invalid), own


def todo_item_identity(position: int, item: Any) -> str:
    """HAMCP-645: an item's page identity: its zero-padded Core position,
    then the first 8 hex characters of a SHA-256 of its ``uid`` (its
    summary when it has none), so Core's order is kept and an item added,
    removed or replaced changes the set the cursor binds. The ``uid`` is
    also returned as its own field (HAMCP-679)."""

    basis = ""
    if item is not INVALID:
        uid = item.get("uid")
        summary = item.get("summary")
        basis = uid if type(uid) is str else (summary if type(summary) is str else "")
    return f"{position:05d}-{hashlib.sha256(basis.encode('utf-8', 'replace')).hexdigest()[:8]}"


def project_todo_item(item: Any) -> tuple[dict[str, Any], list[str], set[str]]:
    """HAMCP-645: one item's ``summary``, ``status``, ``due`` and
    ``description``, and (HAMCP-679) Core's ``uid`` and ``completed`` time;
    a field of the wrong kind is withheld and named, and a status Core does
    not define is withheld with ``unrecognized_item_status``."""

    if item is INVALID:
        return ({"summary": None, "status": None, "due": None, "description": None, "uid": None,
                 "completed": None}, ["item"], set())
    invalid: list[str] = []
    own: set[str] = set()
    fields = {key: _optional_str(item, key, key, invalid)
              for key in ("summary", "due", "description", "uid", "completed")}
    status = item.get("status")
    if status is not None and not (type(status) is str and status in c.core.TODO_STATUSES):
        own.add("unrecognized_item_status")
        status = None
    fields["status"] = status
    return {"summary": fields["summary"], "status": fields["status"], "due": fields["due"],
            "description": fields["description"], "uid": fields["uid"],
            "completed": fields["completed"]}, sorted(invalid), own


def calendar_event_identity(position: int, event: Any) -> str:
    """HAMCP-645: an event's page identity: its zero-padded Core position,
    then the first 8 hex characters of a SHA-256 of its ``uid`` (its summary
    and start when it has none), so Core's order is kept and an event added,
    removed or replaced changes the set the cursor binds. The ``uid`` is
    also returned as its own field (HAMCP-678)."""

    basis = ""
    if event is not INVALID:
        uid = event.get("uid")
        if type(uid) is str:
            basis = uid
        else:
            basis = f"{event.get('summary')!s}|{event.get('start')!s}"
    return f"{position:05d}-{hashlib.sha256(basis.encode('utf-8', 'replace')).hexdigest()[:8]}"


def _calendar_time(event: dict, key: str, invalid: list[str]) -> tuple[str | None, bool | None]:
    """One event bound (Core's ``{"dateTime": ...}`` or ``{"date": ...}``) as
    its text and whether it is a date (all day)."""

    value = event.get(key)
    if type(value) is dict and len(value) == 1:
        (kind, text), = value.items()
        if kind in ("dateTime", "date") and type(text) is str:
            return text, kind == "date"
    invalid.append(key)
    return None, None


def project_calendar_event(event: Any) -> tuple[dict[str, Any], list[str], set[str]]:
    """HAMCP-645: one event's ``summary``, ``start``, ``end``, ``all_day``,
    ``description``, ``location`` and whether it ``recurring`` (a recurrence
    rule or a recurrence id is set). HAMCP-678: also Core's ``uid``,
    ``rrule``, ``recurrence_id`` and ``status`` as Core sent them (``status``
    is not filtered to Core's current values). A field of the wrong kind is
    withheld and named."""

    if event is INVALID:
        return {"summary": None, "start": None, "end": None, "all_day": None, "description": None,
                "location": None, "recurring": None, "uid": None, "rrule": None, "recurrence_id": None,
                "status": None}, ["event"], set()
    invalid: list[str] = []
    start, all_day = _calendar_time(event, "start", invalid)
    end, _ = _calendar_time(event, "end", invalid)
    fields = {key: _optional_str(event, key, key, invalid)
              for key in ("summary", "description", "location", "uid", "rrule", "recurrence_id", "status")}
    recurring = bool(event.get("rrule")) or bool(event.get("recurrence_id"))
    return {"summary": fields["summary"], "start": start, "end": end, "all_day": all_day,
            "description": fields["description"], "location": fields["location"],
            "recurring": recurring, "uid": fields["uid"], "rrule": fields["rrule"],
            "recurrence_id": fields["recurrence_id"], "status": fields["status"]}, sorted(set(invalid)), set()
