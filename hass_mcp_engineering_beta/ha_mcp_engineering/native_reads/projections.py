"""Closed per-row projections of the native lists (HAMCP-591).

Each projection names every field it returns; any other Core key is
ignored, never passed through. A present value of the wrong kind is
withheld (``None``) and named in ``invalid_fields``; an absent optional
attribute is ``None`` and is not drift.
"""

from __future__ import annotations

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
    members = attributes.get("entity_id", _ABSENT)
    count, entity_ids, truncated = None, None, False
    if members is not _ABSENT and members is not None:
        if type(members) is list and all(type(item) is str for item in members):
            count = len(members)
            truncated = count > c.MAX_MEMBERS
            entity_ids = list(members[: c.MAX_MEMBERS])
        else:
            invalid.append("entity_ids")
    return ({"name": name, "icon": icon, "scene_id": scene_id, "member_count": count,
             "entity_ids": entity_ids, "entity_ids_truncated": truncated}, sorted(invalid), truncated)
