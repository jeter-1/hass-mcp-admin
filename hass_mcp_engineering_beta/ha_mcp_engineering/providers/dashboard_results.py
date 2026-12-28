"""Dashboard result, selection, hash and size helpers of the native reads.

HAMCP-898: moved unchanged from the deleted ha-mcp dashboard provider. The
error categories keep the public codes a stored or returned result can carry.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Any

from ..errors import ErrorCode
from ..incident_logs.cursor import CursorCodec
from ..models.responses import SuccessResponse, _compact_json
from ..request_context import current_request_id
from ..sanitization import RedactionTally
from ..tool_framework import timing_since


FAILURE_CATEGORIES = (
    "not_configured",
    "authentication_failed",
    "endpoint_rejected",
    "upstream_redirect_refused",
    "upstream_endpoint_rejected",
    "upstream_catalog_mode_unadmitted",
    "upstream_catalog_selector_invalid",
    "connection_failed",
    "timeout",
    "protocol_error",
    "invalid_response",
    "required_tool_missing",
    "schema_incompatible",
    "server_identity_mismatch",
    "upstream_version_mismatch",
    "upstream_attestation_missing",
    "upstream_attestation_revoked",
    "upstream_registry_unavailable",
    "upstream_registry_invalid_signature",
    "upstream_registry_expired",
    "upstream_registry_rollback",
    "upstream_registry_replay_conflict",
    "upstream_contract_family_unknown",
    "upstream_input_contract_mismatch",
    "upstream_security_contract_mismatch",
    "upstream_output_contract_mismatch",
    "upstream_runtime_contract_mismatch",
    "unsupported_protocol_version",
    "reviewed_contract_mismatch",
    "reviewed_annotation_mismatch",
    "input_schema_mismatch",
    "security_contract_mismatch",
    "runtime_descriptor_semantic_drift",
    "annotation_mismatch",
    "output_contract_mismatch",
    "unsupported_trust_profile",
    "prohibited_argument",
    "hash_contract_mismatch",
    "upstream_error",
    "response_too_large",
    "dashboard_not_found",
    "internal_error",
)
CANONICAL_DASHBOARD_PATH = re.compile(r"^[a-z0-9_-]{1,256}$")
# HAMCP-594: the get_dashboard_config selection. ``view`` is a position in
# ``views`` or an exact view path; ``card_path`` is an RFC 6901 pointer inside
# that view. Both are cut from the sanitized whole configuration.
SELECTION_VIEW_MAX_POSITION = 9999
SELECTION_TEXT_MAX_CHARS = 256
SELECTION_CARD_PATH_MAX_PARTS = 16
_SELECTION_LIST_POSITION = re.compile(r"0|[1-9][0-9]{0,3}")
_SELECTION_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SELECTION_BAD_ESCAPE = re.compile(r"~(?![01])")
RESPONSE_ENVELOPE_RESERVE = 16_000
# HAMCP-528: the PC-1 cursor of the list_dashboards tool. Its key is per
# process, so a restart ends a walk.
DASHBOARD_LIST_CURSORS = CursorCodec("list_dashboards")
# HAMCP-306: the members tools/dashboard.py get_dashboard_config wraps the
# provider result in. The size estimate serializes this exact wrapper.
CONFIGURATION_TOOL_OPERATION = "get_dashboard_config"
CONFIGURATION_TOOL_SUMMARY = (
    "Returned exact read-only dashboard configuration evidence."
)
# Timing members still growing when the size is checked: the elapsed times,
# and the upstream attempt, which _execute closes after the normalizer runs.
# Every other timing member, and the request ID, is final at the check.
CONFIGURATION_TOOL_GROWING_TIMING = (
    "total_ms",
    "tool_ms",
    "upstream_ms",
    "upstream_wall_clock_span_ms",
)
# The widest JSON a float renders as (sign, 17 significant digits, point,
# three-digit negative exponent): 24 characters.
WIDEST_JSON_FLOAT = -2.2250738585072014e-308
_ERROR_CODES = {
    "not_configured": ErrorCode.UPSTREAM_DASHBOARD_NOT_CONFIGURED,
    "authentication_failed": ErrorCode.UPSTREAM_DASHBOARD_AUTHENTICATION_FAILED,
    "endpoint_rejected": ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED,
    # HAMCP-319 section 3.3: the closed ha-mcp endpoint refusal codes keep the
    # existing public error code; the category and fixed operator remediation
    # travel in the bounded details.
    "upstream_redirect_refused": ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED,
    "upstream_endpoint_rejected": ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED,
    "upstream_catalog_mode_unadmitted": (
        ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED
    ),
    "upstream_catalog_selector_invalid": (
        ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED
    ),
    "connection_failed": ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED,
    "timeout": ErrorCode.UPSTREAM_DASHBOARD_TIMEOUT,
    "protocol_error": ErrorCode.UPSTREAM_DASHBOARD_PROTOCOL_ERROR,
    "invalid_response": ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE,
    "required_tool_missing": ErrorCode.UPSTREAM_DASHBOARD_REQUIRED_TOOL_MISSING,
    "schema_incompatible": ErrorCode.UPSTREAM_DASHBOARD_SCHEMA_INCOMPATIBLE,
    "server_identity_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_SERVER_IDENTITY_MISMATCH
    ),
    "upstream_version_mismatch": ErrorCode.UPSTREAM_DASHBOARD_VERSION_MISMATCH,
    "upstream_attestation_missing": ErrorCode.UPSTREAM_DASHBOARD_VERSION_MISMATCH,
    "upstream_attestation_revoked": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_registry_unavailable": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_registry_invalid_signature": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_registry_expired": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_registry_rollback": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_registry_replay_conflict": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_contract_family_unknown": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "upstream_input_contract_mismatch": ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH,
    "upstream_security_contract_mismatch": ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_ANNOTATION_MISMATCH,
    "upstream_output_contract_mismatch": ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH,
    "upstream_runtime_contract_mismatch": ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH,
    "unsupported_protocol_version": ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE,
    "reviewed_contract_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH
    ),
    "reviewed_annotation_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_ANNOTATION_MISMATCH
    ),
    "input_schema_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH
    ),
    "security_contract_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH
    ),
    "runtime_descriptor_semantic_drift": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH
    ),
    "annotation_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_ANNOTATION_MISMATCH
    ),
    "output_contract_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH
    ),
    "unsupported_trust_profile": (
        ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE
    ),
    "prohibited_argument": ErrorCode.UPSTREAM_DASHBOARD_PROHIBITED_ARGUMENT,
    "hash_contract_mismatch": (
        ErrorCode.UPSTREAM_DASHBOARD_HASH_CONTRACT_MISMATCH
    ),
    "upstream_error": ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR,
    "response_too_large": ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE,
    "dashboard_not_found": ErrorCode.DASHBOARD_NOT_FOUND,
    "internal_error": ErrorCode.UPSTREAM_DASHBOARD_INTERNAL_ERROR,
}


@dataclass(frozen=True)
class DashboardProviderResult:
    data: dict[str, Any]
    warnings: list[str]
    metadata: dict[str, Any]
    completeness: str
    provider_authority: dict[str, Any] | None


@dataclass(frozen=True)
class _SelectionRefusal:
    """HAMCP-594: a selection that names nothing in the configuration.

    A returned value, not an exception: every package exception class is a
    closed client error name (HAMCP-570).
    """

    reason: str
    part: int | None = None


def _selection_text_ok(text: str) -> bool:
    return 1 <= len(text) <= SELECTION_TEXT_MAX_CHARS and not _SELECTION_CONTROL.search(text)


def _validate_dashboard_url_path(url_path: Any) -> None:
    """The canonical ``url_path`` check; HAMCP-594's refusal audit row reuses it."""

    if (
        not isinstance(url_path, str)
        or url_path != url_path.strip()
        or not CANONICAL_DASHBOARD_PATH.fullmatch(url_path)
    ):
        raise ValueError(
            "url_path must be an exact non-empty canonical dashboard URL path"
        )


def _validate_selection_view(view: Any) -> None:
    if view is None:
        return
    if type(view) is int:
        if not 0 <= view <= SELECTION_VIEW_MAX_POSITION:
            raise ValueError("view position must be between 0 and 9999")
        return
    if type(view) is str and view == view.strip() and _selection_text_ok(view):
        return
    raise ValueError("view must be a view position or an exact view path")


def _parse_selection_card_path(card_path: Any, view: Any) -> tuple[str, ...]:
    """The unescaped parts of an RFC 6901 pointer; () when none is given."""

    if card_path is None:
        return ()
    if view is None:
        raise ValueError("card_path needs view")
    if (
        type(card_path) is not str
        or not _selection_text_ok(card_path)
        or not card_path.startswith("/")
    ):
        raise ValueError("card_path must be a JSON pointer starting with /")
    parts = card_path[1:].split("/")
    if len(parts) > SELECTION_CARD_PATH_MAX_PARTS:
        raise ValueError("card_path has more than 16 parts")
    if any(not part or _SELECTION_BAD_ESCAPE.search(part) for part in parts):
        raise ValueError("card_path has an empty part or a bad ~ escape")
    return tuple(part.replace("~1", "/").replace("~0", "~") for part in parts)


def _view_card_count(view: Any) -> int:
    """Cards directly in the view plus cards directly in its sections."""

    if not isinstance(view, dict):
        return 0
    cards = view.get("cards")
    count = len(cards) if isinstance(cards, list) else 0
    sections = view.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict) and isinstance(section.get("cards"), list):
                count += len(section["cards"])
    return count


def _view_text(view: Any, name: str) -> str | None:
    value = view.get(name) if isinstance(view, dict) else None
    return value if type(value) is str else None


def _select_configuration(
    configuration: Any, view: int | str, card_path_parts: tuple[str, ...]
) -> tuple[Any, dict[str, Any], list[dict[str, Any]]] | _SelectionRefusal:
    """The selected subtree, its selection record and the view index, or the
    refusal when the selection names nothing.

    ``configuration`` is the sanitized whole configuration; nothing here
    reads the raw upstream value.
    """

    views = configuration.get("views") if isinstance(configuration, dict) else None
    if not isinstance(views, list):
        return _SelectionRefusal("dashboard_has_no_views")
    if type(view) is int:
        if view >= len(views):
            return _SelectionRefusal("view_not_found")
        position = view
    else:
        matches = [
            index for index, item in enumerate(views)
            if _view_text(item, "path") == view
        ]
        if not matches:
            return _SelectionRefusal("view_not_found")
        if len(matches) > 1:
            return _SelectionRefusal("view_ambiguous")
        position = matches[0]
    node = views[position]
    for index, part in enumerate(card_path_parts):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif (
            isinstance(node, list)
            and _SELECTION_LIST_POSITION.fullmatch(part)
            and int(part) < len(node)
        ):
            node = node[int(part)]
        else:
            return _SelectionRefusal("card_path_not_found", index)
    selection = {
        "view": position,
        "view_path": _view_text(views[position], "path"),
        "card_path": (
            "/" + "/".join(
                part.replace("~", "~0").replace("/", "~1")
                for part in card_path_parts
            )
            if card_path_parts
            else None
        ),
    }
    view_index = [
        {
            "view": index,
            "path": _view_text(item, "path"),
            "title": _view_text(item, "title"),
            "card_count": _view_card_count(item),
            "serialized_size": len(_compact_json(item)),
        }
        for index, item in enumerate(views)
    ]
    return node, selection, view_index


def _estimated_configuration_response_size(
    data: dict[str, Any], warnings: list[str], metadata: dict[str, Any]
) -> int:
    """Size the get_dashboard_config response in the limit's own measure.

    HAMCP-306: the general response limit (``dump_json_with_truncation``)
    returns a response untruncated whenever its compact, ASCII-escaped JSON
    fits, whatever the indented form would need. This is the length of that
    compact JSON for the whole tool response: the tool's real wrapper, this
    request's ID and its final timing members, with each timing member still
    growing at the check rendered at the widest a float can be. It is never
    below the compact response and exceeds it by at most 4 x (24 - 3) = 84
    characters. The count includes its own ``estimated_serialized_size``
    value; widening digits only grow it, so the loop reaches a fixed point.
    """

    timing = timing_since(time.perf_counter())
    for name in CONFIGURATION_TOOL_GROWING_TIMING:
        setattr(timing, name, WIDEST_JSON_FLOAT)
    response = SuccessResponse(
        operation=CONFIGURATION_TOOL_OPERATION,
        summary=CONFIGURATION_TOOL_SUMMARY,
        warnings=list(warnings),
        metadata=metadata,
        timing=timing,
        request_id=current_request_id(),
    ).as_dict()
    sized = dict(data)
    response["data"] = sized
    size = 0
    while True:
        sized["estimated_serialized_size"] = size
        measured = len(_compact_json(response))
        if measured == size:
            return size
        size = measured


def _canonical_json(value: Any, *, ensure_ascii: bool) -> str:
    """Serialize JSON data canonically without coercing unsupported values."""

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    )


def _upstream_config_hash(value: Any) -> str:
    """Match reviewed homeassistant-ai/ha-mcp 7.13.0 optimistic-lock hashing."""

    encoded = _canonical_json(value, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _merge_tally(into: RedactionTally, other: RedactionTally) -> None:
    """Add ``other``'s redaction counts to ``into`` (HAMCP-528)."""

    into.redacted_field_count += other.redacted_field_count
    into.categories.update(other.categories)
    into.marker_collision_count += other.marker_collision_count


def _engineering_config_hash(value: Any) -> str:
    """Return the full Engineering evidence hash for complete raw JSON data."""

    encoded = _canonical_json(value, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalized_category(category: str) -> str:
    return category if category in FAILURE_CATEGORIES else "internal_error"
