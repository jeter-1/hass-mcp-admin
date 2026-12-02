"""Fixed read contracts for the native lists (HAMCP-591, release 2.14.0).

Release 2.14.0 decision sheet, approved by Josh as recommended (relayed by
the architect, 2026-12-02): native reads replace delegated ha-mcp reads, and
no personal field is returned (B1). Each list reads only fixed rows of
``search.core_contracts.READS`` under the request's Core lease, projects a
closed field set and pages with the PC-1 cursor (``paging``). No write,
service call, reload, subscription or delegated read is reachable.

``list_scenes`` (HAMCP-445) lists ``scene.*`` rows of ``GET /api/states``
with each scene's platform from ``config/entity_registry/list``. Home
Assistant Core 2026.11.3 scene attributes (``components/homeassistant/scene.py``
375-382): ``entity_id`` (the member entity ids) and ``id`` (the stored id of
a UI scene), beside ``friendly_name`` and ``icon``. An integration's scene
may have neither ``entity_id`` nor ``id``. A scene's state is the time it was
last activated; it, the context and every other attribute are withheld.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ErrorCode, GovernanceError
from ..paging import MAX_CURSOR_CHARS
from ..search import core_contracts as core


DEFAULT_LIMIT = 100
MAX_LIMIT = 200
# Untrusted text longer than this is shortened by the shared sanitizer.
MAX_TEXT = 1024
# A member list keeps its first entity ids; the rest are counted.
MAX_MEMBERS = 200

ALLOWED_LIST_ARGUMENTS = frozenset({"limit", "cursor"})


@dataclass(frozen=True, slots=True)
class ListContract:
    name: str
    schema: str
    profile: str
    reads: tuple[str, ...]  # dispatch order
    requirements: tuple[str, ...]  # canonical order (core.requirements_for)
    row_key: str  # the reply's row list
    identity: str  # each row's identity field
    partial_reasons: frozenset[str]


SCENES = ListContract(
    name="list_scenes",
    schema="scene-list-v1",
    profile="scene-list-read-v1",
    reads=("states", "entity_registry"),
    requirements=core.requirements_for(("states", "entity_registry")),
    row_key="scenes",
    identity="entity_id",
    partial_reasons=frozenset({
        "malformed_rows",            # Core state or registry rows without a usable id were dropped
        "duplicate_rows",            # rows claiming one identity were dropped
        "field_drift",               # a returned field had an unexpected kind
        "entity_registry_unavailable",  # platforms could not be resolved
        "member_list_truncated",     # a scene listed more than MAX_MEMBERS entities
        "redacted_by_policy",        # the shared sanitizer withheld text
        "truncated_text",            # the shared sanitizer shortened text
    }),
)
# ``unresolved``: the registry was unreadable, dropped rows or drifted, so
# no answer is given; ``not_registered``: a complete registry has no entry.
PLATFORM_STATUSES = frozenset({"resolved", "not_registered", "unresolved"})


class NativeReadError(GovernanceError):
    """Only a closed reason reaches error and audit serialization."""

    REASONS = frozenset({
        "authority_unavailable", "sources_unavailable", "invalid_arguments", "sanitization_failed",
    })

    def __init__(self, reason: str):
        if reason not in self.REASONS:
            reason = "sources_unavailable"
        code = {
            "authority_unavailable": ErrorCode.PROVIDER_UNAVAILABLE,
            "invalid_arguments": ErrorCode.INVALID_REQUEST,
        }.get(reason, ErrorCode.ANALYSIS_UNAVAILABLE)
        super().__init__(code, details={"reason": reason})
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ListRequest:
    limit: int
    cursor: str


def validate_list_arguments(arguments: Any) -> ListRequest:
    """Validate raw caller arguments before the SDK can coerce them.

    A refused value is never reflected: every refusal is the one closed
    ``invalid_arguments`` reason.
    """

    if type(arguments) is not dict or not set(arguments) <= ALLOWED_LIST_ARGUMENTS:
        raise NativeReadError("invalid_arguments")
    limit = arguments.get("limit", DEFAULT_LIMIT)
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise NativeReadError("invalid_arguments")
    cursor = arguments.get("cursor", "")
    if type(cursor) is not str or len(cursor) > MAX_CURSOR_CHARS:
        raise NativeReadError("invalid_arguments")
    return ListRequest(limit, cursor)
