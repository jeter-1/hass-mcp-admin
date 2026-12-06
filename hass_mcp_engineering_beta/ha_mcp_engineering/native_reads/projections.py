"""Closed per-row projections of the native lists (HAMCP-591).

Each projection names every field it returns; any other Core key is
ignored, never passed through. A present value of the wrong kind is
withheld (``None``) and named in ``invalid_fields``; an absent optional
attribute is ``None`` and is not drift.
"""

from __future__ import annotations

import re
from typing import Any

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


def project_todo_list(row: dict) -> tuple[dict[str, Any], list[str]]:
    """A ``todo.*`` state row's allowlisted attributes and sorted invalid
    names. The state (the open item count) is never read."""

    attributes = row.get("attributes")
    if attributes is INVALID or type(attributes) is not dict:
        return {"name": None, "icon": None, "supported_features": None}, ["attributes"]
    invalid: list[str] = []
    name = _optional_str(attributes, "friendly_name", "name", invalid)
    icon = _optional_str(attributes, "icon", "icon", invalid)
    features = attributes.get("supported_features")
    if features is not None and type(features) is not int:
        invalid.append("supported_features")
        features = None
    return {"name": name, "icon": icon, "supported_features": features}, sorted(invalid)
