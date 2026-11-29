"""Strict construction of complete internal dashboard preread evidence."""

from __future__ import annotations

from datetime import datetime
import hmac
from typing import Any, Final

from .constants import (
    CANONICAL_URL_PATH,
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    MAX_RAW_CONFIG_BYTES,
    PROTOCOL_VERSION,
    RAW_EVIDENCE_MODEL,
    SUPPORTED_UPSTREAM_VERSIONS,
    UPSTREAM_CONFIG_HASH,
)
from .errors import RawEvidenceError, json_bound_of
from .identity import validate_operational_identity
from .json_codec import clone_json, engineering_sha256, serialized_size, upstream_config_hash
from .models import DashboardPreread, RawDashboardEvidence


EXPECTED_RELEASES: Final = {
    "9.2.0": ("ha-mcp-v9.2.0-9de5bf6c", "ha_mcp_dashboard_read_v3"),
    "9.1.2": ("ha-mcp-v9.1.2-381b1e01", "ha_mcp_dashboard_read_v3"),
    "9.1.0": ("ha-mcp-v9.1.0-4259f247", "ha_mcp_dashboard_read_v3"),
    "8.6.0": ("ha-mcp-v8.6.0-7426fb16", "ha_mcp_dashboard_read_v3"),
    "8.5.0": ("ha-mcp-v8.5.0-e1538bcd", "ha_mcp_dashboard_read_v3"),
    "7.14.2": (
        "ha-mcp-v7.14.2-7917b2d3",
        "ha_mcp_dashboard_read_v2",
    ),
    "8.0.0": (
        "ha-mcp-v8.0.0-d65630f6",
        "ha_mcp_dashboard_read_v3",
    ),
    "8.1.1": (
        "ha-mcp-v8.1.1-e1d76a6e",
        "ha_mcp_dashboard_read_v3",
    ),
    "8.2.0": (
        "ha-mcp-v8.2.0-dbcfc0ee",
        "ha_mcp_dashboard_read_v3",
    ),
    "8.4.1": (
        "ha-mcp-v8.4.1-7823b365",
        "ha_mcp_dashboard_read_v3",
    ),
    "8.4.3": (
        "ha-mcp-v8.4.3-d5cea47a",
        "ha_mcp_dashboard_read_v3",
    ),
}


# HAMCP-548: the three pre-read bounds a dashboard configuration can exceed,
# each refused by name with the observed size and the limit.
PREREAD_STAGE: Final = "preread"
PREREAD_BOUND_CONSTRAINTS: Final = frozenset(
    {"raw_config_bytes", "raw_json_nodes", "raw_json_depth"}
)


def is_preread_bound_refusal(exc: BaseException) -> bool:
    """Return whether ``exc`` is a named pre-read bound refusal."""

    return (
        isinstance(exc, RawEvidenceError)
        and exc.stage == PREREAD_STAGE
        and exc.constraint in PREREAD_BOUND_CONSTRAINTS
        and exc.observed is not None
        and exc.limit is not None
    )


def _json_shape(value: Any) -> tuple[int, int] | None:
    """``(nodes, deepest)`` counted as the shared JSON codec counts.

    ``None`` when a container is reached twice (shared or cyclic): such a
    value is not exact JSON data and stays an unnamed refusal.
    """

    seen: set[int] = set()
    nodes = deepest = 0
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        nodes += 1
        deepest = max(deepest, depth)
        if isinstance(current, (list, dict)):
            if id(current) in seen:
                return None
            seen.add(id(current))
            items = current.values() if isinstance(current, dict) else current
            stack.extend((item, depth + 1) for item in items)
    return nodes, deepest


def _json_bound_refusal(configuration: Any) -> RawEvidenceError | None:
    """The node or depth bound ``configuration`` exceeds, named; nodes first."""

    shape = _json_shape(configuration)
    if shape is None:
        return None
    nodes, deepest = shape
    if nodes > MAX_JSON_NODES:
        return RawEvidenceError(
            "Raw dashboard configuration exceeds the reviewed node bound",
            constraint="raw_json_nodes",
            observed=nodes,
            limit=MAX_JSON_NODES,
            stage=PREREAD_STAGE,
        )
    if deepest > MAX_JSON_DEPTH:
        return RawEvidenceError(
            "Raw dashboard configuration exceeds the reviewed depth bound",
            constraint="raw_json_depth",
            observed=deepest,
            limit=MAX_JSON_DEPTH,
            stage=PREREAD_STAGE,
        )
    return None


def _require_timestamp(value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 64:
        raise RawEvidenceError("Preread timestamp is invalid")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise RawEvidenceError("Preread timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise RawEvidenceError("Preread timestamp must include a timezone")


def build_raw_dashboard_evidence(
    preread: DashboardPreread,
    *,
    requested_url_path: str,
) -> RawDashboardEvidence:
    """Validate an exact, complete, storage-mode preread and bind its hashes."""

    if (
        not isinstance(requested_url_path, str)
        or requested_url_path != requested_url_path.strip()
        or not CANONICAL_URL_PATH.fullmatch(requested_url_path)
        or requested_url_path == "default"
    ):
        raise RawEvidenceError("Dashboard url_path is not exact and canonical")
    if preread.canonical_url_path != requested_url_path:
        raise RawEvidenceError("Preread target identity does not match the request")
    if preread.upstream_version not in SUPPORTED_UPSTREAM_VERSIONS:
        raise RawEvidenceError("Unsupported exact upstream release")
    if preread.protocol_version != PROTOCOL_VERSION:
        raise RawEvidenceError("Unsupported MCP protocol")
    expected_entry, expected_contract = EXPECTED_RELEASES[preread.upstream_version]
    if preread.compatibility_entry != expected_entry:
        raise RawEvidenceError("Compatibility entry does not match the exact release")
    if preread.dashboard_contract_model != expected_contract:
        raise RawEvidenceError("Dashboard read contract does not match the release")
    identity = validate_operational_identity(preread.operational_identity)
    if (
        identity.target_url_path != requested_url_path
        or identity.authority.upstream_version != preread.upstream_version
        or identity.authority.protocol_version != preread.protocol_version
        or identity.authority.compatibility_entry != preread.compatibility_entry
    ):
        raise RawEvidenceError("Dashboard operational identity does not match preread")
    if preread.completeness != "complete":
        raise RawEvidenceError("Partial dashboard prereads are prohibited")
    if not preread.configuration_returned:
        raise RawEvidenceError("Exact dashboard configuration is missing")
    if preread.sanitized or preread.truncated:
        raise RawEvidenceError("Sanitized or truncated dashboard data is prohibited")
    if not isinstance(preread.configuration, dict):
        raise RawEvidenceError("Dashboard configuration must be an object")
    _require_timestamp(preread.preread_at)

    exact_rows = [
        row for row in preread.inventory if row.url_path == requested_url_path
    ]
    if len(exact_rows) != 1:
        raise RawEvidenceError("Dashboard inventory identity is absent or ambiguous")
    if exact_rows[0].mode != "storage":
        raise RawEvidenceError("Only an explicit storage-mode dashboard is eligible")

    if not isinstance(preread.config_hash, str) or not UPSTREAM_CONFIG_HASH.fullmatch(
        preread.config_hash
    ):
        raise RawEvidenceError("Upstream config_hash is missing or malformed")
    try:
        expected_upstream_hash = upstream_config_hash(preread.configuration)
        evidence_hash = engineering_sha256(preread.configuration)
        size = serialized_size(preread.configuration, ensure_ascii=True)
    except (TypeError, ValueError, OverflowError) as exc:
        if json_bound_of(exc) is not None:
            named = _json_bound_refusal(preread.configuration)
            if named is not None:
                raise named from exc
        raise RawEvidenceError("Dashboard configuration is not exact JSON data") from exc
    if not hmac.compare_digest(preread.config_hash, expected_upstream_hash):
        raise RawEvidenceError("Upstream config_hash does not match the raw configuration")
    if (
        identity.storage_mode != exact_rows[0].mode
        or identity.baseline_upstream_config_hash != preread.config_hash
        or identity.baseline_engineering_sha256 != evidence_hash
    ):
        raise RawEvidenceError("Dashboard operational identity baseline drifted")
    if size > MAX_RAW_CONFIG_BYTES:
        raise RawEvidenceError(
            "Raw dashboard configuration exceeds the reviewed bound",
            constraint="raw_config_bytes",
            observed=size,
            limit=MAX_RAW_CONFIG_BYTES,
            stage=PREREAD_STAGE,
        )

    return RawDashboardEvidence(
        model=RAW_EVIDENCE_MODEL,
        canonical_url_path=requested_url_path,
        storage_mode_confirmed=True,
        configuration=clone_json(preread.configuration),
        upstream_config_hash=preread.config_hash,
        engineering_config_sha256=evidence_hash,
        serialized_size_bytes=size,
        preread_at=preread.preread_at,
        upstream_version=preread.upstream_version,
        protocol_version=preread.protocol_version,
        compatibility_entry=preread.compatibility_entry,
        dashboard_contract_model=preread.dashboard_contract_model,
        completeness=preread.completeness,
        operational_identity=identity,
    )
