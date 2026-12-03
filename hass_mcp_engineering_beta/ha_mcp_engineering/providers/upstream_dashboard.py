"""Exact dashboard reads plus the fixed, governed dashboard-update gateway.

The ordinary public provider remains read-only.  The setter methods in this
module are reachable only from the F3 dashboard adapter after plan approval,
locking, exact preflight, and durable dispatch intent.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import statistics
import threading
import time
from typing import Any, Callable

from .. import paging
from ..clients.mcp import (
    DashboardTransportError,
    McpDashboardHandshake,
    McpDashboardRead,
    McpDashboardTransport,
    REQUIRED_DASHBOARD_TOOL,
    REQUIRED_DASHBOARD_WRITE_TOOL,
    REQUIRED_BEST_PRACTICES_TOOL,
    validate_dashboard_read_arguments,
    validate_dashboard_write_arguments,
)
from ..clients.ha_mcp_endpoint import (
    ENDPOINT_REFUSAL_CODES as HA_MCP_ENDPOINT_REFUSAL_CODES,
    OPERATOR_MESSAGES as HA_MCP_ENDPOINT_OPERATOR_MESSAGES,
)
from ..configuration import Settings, parse_upstream_dashboard_endpoint
from ..errors import (
    DashboardProviderError,
    ErrorCode,
    GovernanceError,
    InvalidRequestError,
)
from ..incident_logs.cursor import CursorCodec
from ..models.responses import SuccessResponse, _compact_json
from ..observability import METRICS
from ..request_context import (
    current_request_id,
    current_telemetry,
    mark_provider_send,
)
from ..sanitization import (
    RedactionTally,
    sanitize_untrusted_data,
)
from ..tool_framework import timing_since
from ..upstream_tool_policy import (
    RUNTIME_POLICY_STATE_FINGERPRINT_MODEL_V1,
    load_reviewed_upstream_release_registry,
    runtime_contract_fingerprint,
    runtime_contract_mismatch_fields,
    runtime_policy_state_fingerprint_projection,
    validate_reviewed_release_dependencies,
)
from .upstream_contracts import (
    COMPILED_CONTRACT_FAMILIES,
    CONTRACT_FAMILY,
    CONTRACT_FAMILY_V3,
    expected_contract_family,
    REQUIRED_SERVER_NAME,
    AdmissionDecision,
    ReleaseAttestation,
    decide_admission,
)
from .upstream_registry import UpstreamTrustRegistry
from . import upstream_reads_9_2_dashboard as _dashboard_9_2


PROVIDER_ID = "upstream_dashboard"
TRUST_MODE_CONTRACT_READ_ONLY = "contract_read_only"
TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED = "reviewed_argument_constrained"
REVIEWED_TRUST_PROFILE = CONTRACT_FAMILY
# Retained for the deprecated, non-routed RC3A profile helper and its public
# compatibility tests. Active RC2dev10 admission and health use exact selected
# ReleaseAttestation data instead of these 7.13.0 constants.
REVIEWED_SERVER_NAME = "ha-mcp"
REVIEWED_SERVER_VERSION = "7.13.0"
REVIEWED_PROTOCOL_VERSION = "2025-03-26"
REVIEWED_UPSTREAM_COMMIT = "f4eb53621ccb814cb7123d2811e06eda3577129c"
REVIEWED_SCHEMA_FINGERPRINT = (
    "7f2b6a086faec129c182fe6f791722beda9fffc659a507f55a3b20d72e2155a6"
)
REVIEWED_FIXTURE_RUNTIME_DESCRIPTOR_FINGERPRINT = (
    "170c2aac1d6437d5c42b7f1d48f5322fef4736c414654c4cc4f7830138e959ca"
)
REVIEWED_PUBLISHED_RUNTIME_DESCRIPTOR_FINGERPRINT = (
    "dd12cba02e59bf98e5b251ddf516c5a7fbea5fbd5f37d053cd8a9cc549827157"
)
REVIEWED_SECURITY_CONTRACT_FINGERPRINT = (
    "c4395cfa63e9de34a672cfdfe34f93541b407766c81b9dcbe82bf4f82c3e7b86"
)
REVIEWED_ANNOTATIONS = {
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
    "title": "Get Dashboard",
}
REVIEWED_SAFETY_ANNOTATIONS = {
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
ALLOWED_UPSTREAM_TOOLS = frozenset({REQUIRED_DASHBOARD_TOOL})
# The only upstream tools the governed write path ever names: the getter for
# preread and readback, the strict-BPS guide, and the fixed setter. Write
# authority is admitted against exactly these; other advertised tools are
# neither inspected for that admission nor reachable from it.
DASHBOARD_WRITE_DEPENDENCIES = (
    REQUIRED_DASHBOARD_TOOL,
    REQUIRED_BEST_PRACTICES_TOOL,
    REQUIRED_DASHBOARD_WRITE_TOOL,
)
# HAMCP-319: releases on which the getter read path also requires the getter's
# whole descriptor to equal its reviewed release runtime contract. Older
# releases keep their previously reviewed read-path admission.
EXACT_GETTER_RELEASES = frozenset({"8.5.0", "9.1.0", "9.1.2", "9.2.0"})
PROHIBITED_UPSTREAM_TOOLS = frozenset(
    {
        "ha_config_set_dashboard",
        "ha_config_delete_dashboard",
        "ha_manage_backup",
        "call_service",
        "reload_domain",
        "upsert_automation",
        "ha_set_entity",
        "ha_set_device",
        "ha_call_service",
        "ha_bulk_control",
    }
)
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
PROVIDER_AUTHORITY_EVIDENCE_HASH = re.compile(r"^[0-9a-f]{64}$")
HA_MCP_PROVIDER_LOCK_SLUG = "ha_mcp"
MAX_IDENTITY_CHARS = 128
MAX_WARNING_CHARS = 512
SAFE_UPSTREAM_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SAFE_UPSTREAM_ACTION = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
RESPONSE_ENVELOPE_RESERVE = 16_000
# HAMCP-528: the PC-1 cursor of the list_dashboards tool. Its key is per
# process, so a restart ends a walk.
DASHBOARD_LIST_CURSORS = CursorCodec("list_dashboards")
# HAMCP-319 section 6.3 (F4): exact releases whose get mode always reports
# whether Home Assistant holds a saved config (9.1.0 _finalize_get_result).
# On these releases anything but ``stored_config: true`` never yields a
# readable configuration, and no hash is derived first.
# HAMCP-351: tools_config_dashboards.py is unchanged at 9.1.2 (bab615df).
# HAMCP-371 SB: and unchanged at 9.2.0 (51e3aac7, S8 source file list).
STORED_CONFIG_REQUIRED_RELEASES = frozenset({"9.1.0", "9.1.2", "9.2.0"})
# HAMCP-319 section 6.3 (F4): exact releases whose list mode is decoded here
# and whose ``[]`` cannot prove absence (9.1.0 ``fetch_dashboards_list(...) or
# []``). An empty inventory from them is reported as not complete.
COLLAPSIBLE_EMPTY_LIST_RELEASES = frozenset({"9.1.0", "9.1.2", "9.2.0"})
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
REACHABILITY_FRESHNESS_SECONDS = 120.0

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
class DashboardTrustDecision:
    mode: str
    profile: str | None
    reviewed_contract_match: bool
    force_reload_supported: bool


@dataclass
class DashboardProviderState:
    configured: bool = False
    credential_present: bool = False
    reachable: bool = False
    capability_status: str = "unconfigured"
    upstream_server_name: str | None = None
    upstream_server_version: str | None = None
    mcp_protocol_version: str | None = None
    upstream_tool_count: int = 0
    required_tool_present: bool = False
    required_schema_compatible: bool = False
    required_schema_fingerprint: str | None = None
    required_contract_fingerprint: str | None = None
    reviewed_security_contract_fingerprint: str | None = None
    runtime_descriptor_fingerprint: str | None = None
    expected_input_schema_fingerprint: str | None = None
    expected_reviewed_security_contract_fingerprint: str | None = None
    expected_fixture_runtime_descriptor_fingerprint: str | None = None
    expected_published_runtime_descriptor_fingerprint: str | None = None
    catalog_fingerprint: str | None = None
    trust_mode: str | None = None
    trust_profile: str | None = None
    reviewed_contract_match: bool = False
    input_schema_match: bool = False
    reviewed_security_contract_match: bool = False
    runtime_descriptor_match: bool = False
    published_runtime_descriptor_match: bool = False
    runtime_descriptor_drift: str = "not_observed"
    validation_reason: str | None = None
    force_reload_supported: bool = False
    last_successful_handshake_timestamp: str | None = None
    last_successful_dashboard_call_timestamp: str | None = None
    reachability_checked_at: str | None = None
    reachability_source: str | None = None
    last_failed_call_at: str | None = None
    last_failure_category: str | None = None
    connection_latencies: deque[float] = field(
        default_factory=lambda: deque(maxlen=100)
    )
    tool_call_latencies: deque[float] = field(
        default_factory=lambda: deque(maxlen=100)
    )
    request_count: int = 0
    success_count: int = 0
    failure_counts: Counter = field(default_factory=Counter)
    timeout_count: int = 0
    reconnect_count: int = 0
    session_state: str = "unconfigured"
    connection_lost: bool = False
    admission_status: str = "not_evaluated"
    admission_source: str | None = None
    contract_family: str | None = None
    attestation_entry_id: str | None = None
    attested_upstream_version: str | None = None
    observed_upstream_version: str | None = None
    attested_source_commit: str | None = None
    attested_image_index_digest: str | None = None
    input_contract_fingerprint: str | None = None
    security_contract_fingerprint: str | None = None
    output_contract_fingerprint: str | None = None
    normalized_runtime_contract_fingerprint: str | None = None
    release_runtime_contract_fingerprint_model: str | None = None
    expected_release_runtime_contract_fingerprint: str | None = None
    observed_release_runtime_contract_fingerprint: str | None = None
    release_runtime_contract_match: bool = False
    runtime_contract_diff_fields: tuple[str, ...] = ()
    runtime_policy_fingerprint_model: str | None = None
    runtime_policy_state_normalized: bool | None = None
    input_contract_match: bool = False
    security_contract_match: bool = False
    output_contract_match: bool = False
    normalized_runtime_contract_match: bool = False
    revocation_status: str = "not_evaluated"


def ensure_dashboard_tool_allowed(tool_name: str) -> None:
    """Reject every upstream tool except the single RC3A read operation."""

    if tool_name not in ALLOWED_UPSTREAM_TOOLS:
        raise GovernanceError(
            ErrorCode.PROVIDER_PROHIBITED,
            details={
                "reason": "upstream_dashboard_allowlist",
                "provider": PROVIDER_ID,
                "upstream_dispatch_occurred": False,
            },
        )


class UpstreamDashboardProvider:
    """Typed dashboard adapter over fixed non-screenshot MCP invocations."""

    def __init__(self) -> None:
        self._transport: McpDashboardTransport | Any | None = None
        self._known_secrets: tuple[str, ...] = ()
        self._state = DashboardProviderState()
        self._lock = threading.Lock()
        self._registry = UpstreamTrustRegistry(enabled=False, public_key="")

    def configure(
        self,
        settings: Settings,
        *,
        transport: McpDashboardTransport | Any | None = None,
        registry: UpstreamTrustRegistry | None = None,
    ) -> None:
        endpoint = parse_upstream_dashboard_endpoint(
            settings.upstream_dashboard_mcp_url
        )
        self._known_secrets = tuple(
            dict.fromkeys(
                secret
                for secret in (
                    settings.access_secret,
                    settings.ha_token,
                    *(endpoint.secret_values if endpoint else ()),
                )
                if secret
            )
        )
        self._transport = (
            transport
            if endpoint and transport is not None
            else McpDashboardTransport(
                endpoint.url,
                timeout_seconds=settings.ha_timeout_seconds,
                client_version=_server_version(),
            )
            if endpoint
            else None
        )
        self._registry = registry or UpstreamTrustRegistry(
            enabled=settings.upstream_trust_registry_enabled,
            public_key=settings.upstream_trust_registry_public_key,
        )
        self._state = DashboardProviderState(
            configured=bool(endpoint),
            credential_present=bool(endpoint and endpoint.credential_present),
            capability_status="unknown" if endpoint else "unconfigured",
            session_state="idle" if endpoint else "unconfigured",
        )

    @property
    def configured(self) -> bool:
        return self._state.configured

    async def refresh_registry_at_startup(self) -> bool:
        """Perform one nonblocking startup refresh when the operator enabled it."""

        return await self._registry.refresh_if_due(force=True)

    async def refresh_capabilities(self) -> dict[str, Any]:
        """Perform a read-only initialize/tools-list probe."""

        if not self._transport:
            self._record_failure("not_configured", dispatched=False)
            self._raise("not_configured", dispatched=False)
        started = self._begin_request()
        try:
            registry_refresh_attempted = self._registry.refresh_due()
            if registry_refresh_attempted:
                await self._registry.refresh()
            handshake = await self._dispatch_discovery()
            try:
                self._validate_handshake(handshake)
            except DashboardTransportError as exc:
                if exc.category != "upstream_attestation_missing" or not self._registry.enabled:
                    raise
                if not registry_refresh_attempted and await self._registry.refresh_if_due(force=True):
                    self._validate_handshake(handshake)
                elif self._registry.last_failure_category:
                    raise DashboardTransportError(
                        self._record_registry_admission_rejection()
                    ) from None
                else:
                    raise
            self._record_success(
                tool_call_latency_ms=None,
                dashboard_call=False,
            )
            METRICS.record_provider_result(
                PROVIDER_ID, "complete", dispatched=True
            )
            return self.health_snapshot()
        except DashboardProviderError:
            raise
        except DashboardTransportError as exc:
            category = _normalized_category(exc.category)
            self._record_failure(category, dispatched=True)
            METRICS.record_provider_result(PROVIDER_ID, "failed", dispatched=True)
            self._raise(
                category,
                dispatched=True,
                details=exc.evidence_details(),
            )
        finally:
            self._finish_telemetry(started)

    async def list_dashboards(
        self, *, limit: int, response_limit: int
    ) -> DashboardProviderResult:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 through 200")

        def normalize(
            payload: dict[str, Any], exchange: McpDashboardRead
        ) -> DashboardProviderResult:
            dashboards = payload.get("dashboards")
            if not isinstance(dashboards, list):
                self._raise("invalid_response", dispatched=True)
            # HAMCP-191 Finding 11: one tally covers every emitted field,
            # warnings, hints and upstream identity included.
            redactions = RedactionTally()
            warnings = self._upstream_warnings(payload, redactions)
            normalized: list[dict[str, Any]] = []
            malformed = 0
            for item in dashboards:
                safe = self._dashboard_metadata(item, redactions)
                if safe is None:
                    malformed += 1
                    continue
                normalized.append(safe)
            normalized.sort(key=lambda item: item["url_path"])
            source_count = len(normalized)
            returned = normalized[:limit]
            truncated = source_count > len(returned)
            while returned and (
                len(
                    json.dumps(
                        {
                            "count": len(returned),
                            "dashboards": returned,
                            "truncated": truncated,
                        },
                        default=str,
                        indent=2,
                    )
                )
                + RESPONSE_ENVELOPE_RESERVE
                > response_limit
            ):
                returned.pop()
                truncated = True
            if malformed:
                warnings.append(
                    f"{malformed} malformed dashboard metadata item(s) were omitted."
                )
            if truncated:
                warnings.append(
                    "The dashboard inventory was bounded by the requested limit."
                )
            metadata = self._metadata(exchange.handshake, "complete", redactions)
            # HAMCP-191 Finding 11: redaction makes the inventory partial.
            if redactions.applied:
                warnings.append(
                    "Sensitive dashboard metadata was redacted; the inventory "
                    "is not complete."
                )
            # HAMCP-319 section 6.3 (F4): a collapsed registry read and an
            # empty registry are the same ``[]`` on these releases, so
            # absence is never decided from it.
            collapsed_empty = (
                not dashboards
                and exchange.handshake.server_version
                in COLLAPSIBLE_EMPTY_LIST_RELEASES
            )
            if collapsed_empty:
                warnings.append(
                    "The dashboard registry list is empty; this upstream "
                    "release reports a failed registry read as an empty list, "
                    "so dashboard absence is unavailable."
                )
            completeness = (
                "partial"
                if truncated or malformed or redactions.applied or collapsed_empty
                else "complete"
            )
            metadata["completeness"] = completeness
            if redactions.applied:
                metadata["redaction"] = redactions.summary()
            return DashboardProviderResult(
                data={
                    "count": len(returned),
                    "dashboards": returned,
                    "truncated": truncated,
                },
                warnings=warnings[:20],
                metadata=metadata,
                completeness=completeness,
                provider_authority=self._optional_dashboard_provider_authority(
                    exchange.handshake
                ),
            )

        return await self._execute(
            operation="list_dashboards",
            arguments={
                "list_only": True,
                "include_screenshot": False,
            },
            normalizer=normalize,
        )

    async def list_dashboards_page(
        self, *, limit: int, cursor: str, response_limit: int
    ) -> DashboardProviderResult:
        """One PC-1 page of the dashboard inventory (HAMCP-528).

        For the ``list_dashboards`` tool only. ``list_dashboards`` above is
        unchanged: the governed dashboard preread (``f3_dashboard/gateway.py``)
        still calls it, with the same request and the same result. This
        method sends that same upstream request. The cursor is checked before
        it and the set digest after it, outside ``_execute``, so a refusal
        keeps its own code.

        Rows page in ``url_path`` order. A page is partial for its own rows'
        redactions, for upstream warning redactions, for malformed items and
        a collapsed empty list (facts of the whole read, with no row to
        follow), and while rows remain or a row was omitted.
        """

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 through 200")
        codec = DASHBOARD_LIST_CURSORS
        fingerprint = codec.fingerprint({})
        # Refused before any upstream dispatch (PC-1).
        position = paging.open_cursor(codec, cursor, fingerprint)
        read: dict[str, Any] = {}

        def normalize(
            payload: dict[str, Any], exchange: McpDashboardRead
        ) -> DashboardProviderResult:
            dashboards = payload.get("dashboards")
            if not isinstance(dashboards, list):
                self._raise("invalid_response", dispatched=True)
            # Upstream warnings and dropped items are on every page; each
            # row's redactions count only on the page that holds it.
            shared = RedactionTally()
            warnings = self._upstream_warnings(payload, shared)
            rows: list[tuple[dict[str, Any], RedactionTally]] = []
            malformed = 0
            for item in dashboards:
                tally = RedactionTally()
                safe = self._dashboard_metadata(item, tally)
                if safe is None:
                    malformed += 1
                    _merge_tally(shared, tally)
                    continue
                rows.append((safe, tally))
            rows.sort(key=lambda entry: entry[0]["url_path"])
            collapsed_empty = (
                not dashboards
                and exchange.handshake.server_version
                in COLLAPSIBLE_EMPTY_LIST_RELEASES
            )
            # Built inside the read, as ``list_dashboards`` builds it; the
            # upstream identity's redactions are on every page.
            metadata = self._metadata(exchange.handshake, "complete", shared)
            read.update(
                rows=rows, shared=shared, warnings=warnings, malformed=malformed,
                collapsed_empty=collapsed_empty, metadata=metadata,
            )
            whole = RedactionTally()
            _merge_tally(whole, shared)
            for _row, tally in rows:
                _merge_tally(whole, tally)
            # The read's own outcome, for provider metrics; the page's
            # completeness is decided below.
            completeness = (
                "partial" if malformed or whole.applied or collapsed_empty else "complete"
            )
            return DashboardProviderResult(
                data={}, warnings=[], metadata={}, completeness=completeness,
                provider_authority=self._optional_dashboard_provider_authority(
                    exchange.handshake
                ),
            )

        base = await self._execute(
            operation="list_dashboards",
            arguments={
                "list_only": True,
                "include_screenshot": False,
            },
            normalizer=normalize,
        )
        rows = read["rows"]
        digest = paging.set_digest(codec, [row["url_path"] for row, _tally in rows])
        try:
            offset = position.require_set(codec, digest, len(rows))
        except GovernanceError as exc:
            # The read was dispatched; the refusal says so.
            raise GovernanceError(exc.code, details={
                **exc.details, "upstream_dispatch_occurred": True,
            }) from None
        window = rows[offset : offset + limit]
        page = paging.fill_page(
            [row for row, _tally in window],
            codec=codec,
            query=fingerprint,
            digest=digest,
            offset=offset,
            total=len(rows),
            row_key="dashboards",
            identity="url_path",
            budget=response_limit - RESPONSE_ENVELOPE_RESERVE,
        )
        omitted = page.get("omitted_ids", [])
        # True while rows remain or a row was omitted, as on search_services.
        page["truncated"] = page["has_more"] or bool(omitted)
        # Every row the page consumed: returned, or named in omitted_ids.
        redactions = RedactionTally()
        _merge_tally(redactions, read["shared"])
        for _row, tally in window[: len(page["dashboards"]) + len(omitted)]:
            _merge_tally(redactions, tally)
        warnings = list(read["warnings"])
        if read["malformed"]:
            warnings.append(
                f"{read['malformed']} malformed dashboard metadata item(s) were omitted."
            )
        # Each warning names why the page was cut (review R1-DASHBOARD-LIMIT-WARNING).
        if page["page_limit_reason"] == "limit":
            warnings.append(
                "The dashboard inventory was bounded by the requested limit."
            )
        elif page["page_limit_reason"] == "response_size_limit":
            warnings.append(
                "The dashboard inventory page was bounded by the response size "
                "limit; more dashboards remain."
            )
        if omitted:
            warnings.append(
                f"{len(omitted)} dashboard(s) too large for any page were omitted "
                "and are named in omitted_ids."
            )
        metadata = read["metadata"]
        if redactions.applied:
            warnings.append(
                "Sensitive dashboard metadata was redacted; the inventory "
                "is not complete."
            )
        if read["collapsed_empty"]:
            warnings.append(
                "The dashboard registry list is empty; this upstream "
                "release reports a failed registry read as an empty list, "
                "so dashboard absence is unavailable."
            )
        completeness = (
            "partial"
            if page["truncated"] or read["malformed"] or redactions.applied
            or read["collapsed_empty"]
            else "complete"
        )
        metadata["completeness"] = completeness
        if redactions.applied:
            metadata["redaction"] = redactions.summary()
        return DashboardProviderResult(
            data=page,
            warnings=warnings[:20],
            metadata=metadata,
            completeness=completeness,
            provider_authority=base.provider_authority,
        )

    async def get_dashboard_config(
        self,
        *,
        url_path: str,
        force_reload: bool,
        response_limit: int,
        view: int | str | None = None,
        card_path: str | None = None,
    ) -> DashboardProviderResult:
        _validate_dashboard_url_path(url_path)
        if not isinstance(force_reload, bool):
            raise ValueError("force_reload must be a boolean")
        # HAMCP-594: a malformed selection is refused before any dispatch.
        _validate_selection_view(view)
        card_path_parts = _parse_selection_card_path(card_path, view)
        # HAMCP-594: a selection that names nothing is the caller's request,
        # not a provider failure. The read itself succeeded, so the refusal
        # is raised after _execute has recorded it.
        selection_refusal: dict[str, Any] = {}

        def normalize(
            payload: dict[str, Any], exchange: McpDashboardRead
        ) -> DashboardProviderResult:
            # HAMCP-319 section 6.3 (F4): ``stored_config: false`` (no saved
            # config, missing YAML file or recovery mode) means the dashboard
            # exists and its saved config is unavailable. It is never an empty
            # config and never absence, and no hash is derived from it.
            stored_config_present = "stored_config" in payload
            stored_config = payload.get("stored_config")
            if stored_config is False:
                details: dict[str, Any] = {
                    "provider_response_received": True,
                    "provider_failure_kind": "saved_configuration_unavailable",
                    "upstream_action": "get",
                    "saved_configuration": "unavailable",
                }
                if (
                    payload.get("url_path") == url_path
                    and "resolved_from" not in payload
                ):
                    details["dashboard_identity"] = "exists"
                self._raise("upstream_error", dispatched=True, details=details)
            if (
                stored_config_present and stored_config is not True
            ) or (
                exchange.handshake.server_version in STORED_CONFIG_REQUIRED_RELEASES
                and stored_config is not True
            ):
                self._raise(
                    "invalid_response",
                    dispatched=True,
                    details={
                        "provider_response_received": True,
                        "saved_configuration": "unavailable",
                    },
                )
            config = payload.get("config")
            if not isinstance(config, dict):
                self._raise("invalid_response", dispatched=True)
            try:
                expected_config_hash = _upstream_config_hash(config)
                engineering_config_hash = _engineering_config_hash(config)
            except (TypeError, ValueError, OverflowError):
                self._raise(
                    "invalid_response",
                    dispatched=True,
                    details={"hash_validation": "configuration_not_json"},
                )
            supplied_config_hash = payload.get("config_hash")
            if (
                not isinstance(supplied_config_hash, str)
                or not re.fullmatch(r"[0-9a-f]{16}", supplied_config_hash)
            ):
                self._raise(
                    "hash_contract_mismatch",
                    dispatched=True,
                    details={"hash_validation": "missing_or_malformed"},
                )
            if not hmac.compare_digest(
                supplied_config_hash,
                expected_config_hash,
            ):
                self._raise(
                    "hash_contract_mismatch",
                    dispatched=True,
                    details={"hash_validation": "mismatch"},
                )
            canonical_path = payload.get("url_path")
            if not isinstance(canonical_path, str) or not CANONICAL_DASHBOARD_PATH.fullmatch(
                canonical_path
            ):
                canonical_path = None

            sanitation = sanitize_untrusted_data(
                config,
                known_secrets=self._known_secrets,
                max_string=max(2_000, min(response_limit // 2, 20_000)),
            )
            safe_config = sanitation.value

            # HAMCP-191 Finding 11: one tally covers the configuration, the
            # warnings and hints, and the upstream identity.
            redactions = RedactionTally()
            redactions.add(sanitation)
            warnings = self._upstream_warnings(payload, redactions)
            metadata = self._metadata(exchange.handshake, "complete", redactions)
            completeness = "complete"
            # HAMCP-191 Finding 11: redaction makes the configuration partial.
            if (
                sanitation.failed_closed
                or sanitation.truncated_field_count
                or redactions.applied
            ):
                completeness = "partial"
                warnings.append(
                    "Dashboard content was sanitized or bounded and is not complete."
                )
            data = {
                "url_path": canonical_path or url_path,
                "configuration": safe_config,
                "config_hash": supplied_config_hash,
                "engineering_config_hash": engineering_config_hash,
                "estimated_serialized_size": 0,
                "configuration_returned": True,
            }
            selection_details: dict[str, Any] = {}
            if view is not None:
                # HAMCP-594: the slice is cut from the sanitized whole, so
                # redaction keeps its key context and the hashes stay the
                # whole configuration's.
                selected = _select_configuration(
                    safe_config, view, card_path_parts
                )
                if isinstance(selected, _SelectionRefusal):
                    refused = selected
                    selection_refusal.update({
                        "provider": PROVIDER_ID,
                        "failure_category": "invalid_selection",
                        "completeness": "unavailable",
                        "upstream_dispatch_occurred": True,
                        "selection_failure": refused.reason,
                        "config_hash": supplied_config_hash,
                        "engineering_config_hash": engineering_config_hash,
                    })
                    if refused.part is not None:
                        selection_refusal["unresolved_part"] = refused.part
                    return DashboardProviderResult(
                        data={},
                        warnings=[],
                        metadata=metadata,
                        completeness=completeness,
                        provider_authority=None,
                    )
                subtree, selection, view_index = selected
                selection_details = {
                    "configuration_scope": (
                        "card_path" if card_path_parts else "view"
                    ),
                    "selection": selection,
                }
                data["configuration"] = subtree
                data.update(selection_details)
                data["view_index"] = view_index
            if (
                canonical_path
                and canonical_path != url_path
            ):
                data["requested_url_path"] = url_path
            metadata["completeness"] = completeness
            if redactions.applied:
                metadata["redaction"] = redactions.summary()
            # HAMCP-371 N30: on ha-mcp 9.2.0 only, the default-withhold counts
            # and the reviewed-warning rule (upstream_reads_9_2_dashboard).
            if exchange.handshake.server_version in _dashboard_9_2.RELEASES:
                warnings, completeness = _dashboard_9_2.apply(
                    payload, data, metadata, warnings, completeness
                )
            warnings = warnings[:20]
            # HAMCP-306: the check and the reported size are one measure, the
            # one the general response limit admits a response by.
            estimated_size = _estimated_configuration_response_size(
                data, warnings, metadata
            )
            if estimated_size > response_limit:
                self._raise(
                    "response_too_large",
                    dispatched=True,
                    details={
                        "config_hash": supplied_config_hash,
                        "engineering_config_hash": engineering_config_hash,
                        "estimated_serialized_size": estimated_size,
                        "response_limit": response_limit,
                        "configuration_returned": False,
                        **selection_details,
                    },
                )
            data["estimated_serialized_size"] = estimated_size
            return DashboardProviderResult(
                data=data,
                warnings=warnings,
                metadata=metadata,
                completeness=completeness,
                provider_authority=self._optional_dashboard_provider_authority(
                    exchange.handshake
                ),
            )

        arguments: dict[str, Any] = {
            "url_path": url_path,
            "list_only": False,
            "force_reload": force_reload,
            "include_screenshot": False,
        }

        result = await self._execute(
            operation="get_dashboard_config",
            arguments=arguments,
            normalizer=normalize,
        )
        if selection_refusal:
            raise InvalidRequestError(details=dict(selection_refusal))
        return result

    def analysis_authority(self) -> tuple:
        """Current admitted read identity; no discovery, refresh or retry."""
        from ..dashboard_analysis import contracts as c

        attestations = self._registry.effective_attestations()
        with self._lock:
            state = self._state
            if (self._transport is None or state.capability_status != "available"
                    or not state.reviewed_contract_match or not state.normalized_runtime_contract_fingerprint):
                raise c.AnalysisError("authority_unavailable")
            identity = (state.upstream_server_name, state.upstream_server_version,
                        state.mcp_protocol_version, state.contract_family,
                        state.attestation_entry_id, state.normalized_runtime_contract_fingerprint)
        matching = [(entry, source) for entry, source in attestations
                    if (entry.server_name, entry.upstream_version) == identity[:2]]
        if (len(matching) != 1 or matching[0][0].revoked
                or matching[0][1] == "remote_expired" or matching[0][0].entry_id != identity[4]):
            raise c.AnalysisError("authority_unavailable")
        return (id(self._transport), identity, attestations,
                self._registry.compatible_contract_fallback_rejection())

    async def get_analysis_configuration(self, *, url_path, authorize, budget):
        """One closed read, with pure admission/hash work in finite owned workers.

        Existing get_dashboard_config/_execute semantics are deliberately
        untouched. Analysis refuses missing admission instead of refreshing it.
        """
        from ..dashboard_analysis import contracts as c

        c.validate_arguments({"url_path": url_path})
        expected = self.analysis_authority()
        metadata = None

        def check():
            authorize()
            if self.analysis_authority() != expected:
                raise c.AnalysisError("authority_drift")

        async def admit(handshake):
            nonlocal metadata
            check()
            metadata = await c.worker(_analysis_handshake, handshake, expected)
            check()

        check()
        try:
            exchange = await self._transport.execute_analysis_read(
                {"url_path": url_path, "force_reload": True, "list_only": False,
                 "include_screenshot": False}, admit, authorize=check, budget=budget)
            check()
            # HAMCP-319 (Codex F3): decode with the admitted release, so the
            # admission must exist before any configuration or hash work.
            if metadata is None:
                raise c.AnalysisError("authority_unavailable")
            data = await c.worker(
                _analysis_configuration, exchange.call_result, url_path,
                upstream_version=metadata["upstream_version"])
            check()
            return data, metadata
        except DashboardTransportError as error:
            reason = {"authentication_failed": "access_denied", "response_too_large": "response_limit",
                      "timeout": "timeout", "invalid_response": "malformed_response",
                      "connection_failed": "source_unavailable", "upstream_error": "source_rejected",
                      "upstream_redirect_refused": "upstream_redirect_refused"}.get(
                          error.category, "authority_unavailable")
            # HAMCP-319 section 3.3: a refused redirect reports its own closed
            # reason. The transport raises that category only after the
            # binding latch was set by the fence's 3xx branch (the latch is
            # consulted first in _bounded_mcp_read). A catalog-mode refusal
            # keeps authority_unavailable. Both carry the fixed operator text
            # so the dashboard result names the fix.
            raise c.AnalysisError(
                reason,
                operator_remediation=HA_MCP_ENDPOINT_OPERATOR_MESSAGES.get(error.category),
            ) from None

    def _validate_write_handshake(
        self,
        handshake: McpDashboardHandshake,
        *,
        expected_provider_authority_evidence_hash: str | None = None,
    ) -> None:
        """Require exact read admission and every write-path dependency."""

        self._validate_handshake(handshake)
        authority = self._dashboard_provider_authority(handshake)
        if expected_provider_authority_evidence_hash is not None and not hmac.compare_digest(
            authority["evidence_hash"],
            expected_provider_authority_evidence_hash,
        ):
            raise DashboardTransportError("reviewed_contract_mismatch")

    def _dashboard_provider_authority(
        self, handshake: McpDashboardHandshake
    ) -> dict[str, Any]:
        """Return exact binary-owned provider authority for this catalog.

        Admission covers DASHBOARD_WRITE_DEPENDENCIES, each against every
        reviewed contract component of the exact release. The authority's
        catalog fingerprint names that reviewed release, not the observed
        catalog, so unrelated advertised tools neither grant nor change it.
        """

        release = load_reviewed_upstream_release_registry().by_version.get(
            handshake.server_version
        )
        if (
            release is None
            or release.provider_disposition("dashboard") != "admitted"
            or release.dashboard_attestation_status != "reviewed"
            or not release.dashboard_attestation_entry_id
            or not release.dashboard_attestation_fingerprint
            or not release.dashboard_compiled_constraints_fingerprint
        ):
            raise DashboardTransportError("upstream_version_mismatch")
        admitted = validate_reviewed_release_dependencies(
            release,
            observed_server_name=handshake.server_name,
            observed_upstream_version=handshake.server_version,
            observed_protocol_version=handshake.protocol_version,
            tools=handshake.tools,
            required_tools=DASHBOARD_WRITE_DEPENDENCIES,
        )
        contracts = release.tool_contracts_by_name
        getter = contracts.get(REQUIRED_DASHBOARD_TOOL)
        setter = contracts.get(REQUIRED_DASHBOARD_WRITE_TOOL)
        if (
            not admitted
            or getter is None
            or setter is None
            or setter.policy_classification != "persistent_write"
            or contracts.get(REQUIRED_BEST_PRACTICES_TOOL) is None
            or contracts[REQUIRED_BEST_PRACTICES_TOOL].policy_classification
            != "automatic_read"
        ):
            raise DashboardTransportError("reviewed_contract_mismatch")
        from ..f3_dashboard.identity import (
            build_provider_authority,
            reviewed_tool_contract_hash,
        )
        from ..f3_dashboard.provider import EXACT_CONTRACTS, admit_provider_contract

        exact_setter = EXACT_CONTRACTS.get(handshake.server_version)
        selected_attestation = _matching_release_attestation(
            self._registry.effective_attestations(),
            server_name=handshake.server_name,
            server_version=handshake.server_version,
        )
        if (
            exact_setter is None
            or selected_attestation is None
            or selected_attestation.entry_id
            != release.dashboard_attestation_entry_id
        ):
            raise DashboardTransportError("reviewed_contract_mismatch")
        expected_setter = {
            "input_schema_fingerprint": exact_setter.input_schema_fingerprint,
            "annotation_fingerprint": exact_setter.annotation_fingerprint,
            "description_fingerprint": exact_setter.description_fingerprint,
            "output_contract_fingerprint": exact_setter.output_contract_fingerprint,
            "runtime_contract_fingerprint": exact_setter.runtime_contract_fingerprint,
            "policy_classification": exact_setter.policy_classification,
        }
        if any(
            getattr(setter, field) != expected
            for field, expected in expected_setter.items()
        ):
            raise DashboardTransportError("reviewed_contract_mismatch")
        setter_admission = admit_provider_contract(exact_setter)
        authority = build_provider_authority(
            # This is the binary-owned logical provider identity used by the
            # shared F3 lock graph.  Endpoint hosts may be IP literals, local
            # test names, or Supervisor DNS aliases; none is authority for an
            # add-on identity and none may select a different lock domain.
            provider_slug=HA_MCP_PROVIDER_LOCK_SLUG,
            server_name=handshake.server_name,
            upstream_version=handshake.server_version,
            protocol_version=handshake.protocol_version,
            compatibility_entry=release.entry_id,
            source_commit=release.source_commit,
            image_index_digest=release.image_index_digest,
            contract_family=selected_attestation.contract_family,
            dashboard_attestation_fingerprint=(
                release.dashboard_attestation_fingerprint
            ),
            compiled_constraints_fingerprint=(
                release.dashboard_compiled_constraints_fingerprint
            ),
            getter_contract_hash=reviewed_tool_contract_hash(getter),
            setter_contract_hash=setter_admission.provider_contract_hash,
            catalog_fingerprint=release.catalog_fingerprint,
        )
        return asdict(authority)

    def _optional_dashboard_provider_authority(
        self, handshake: McpDashboardHandshake
    ) -> dict[str, Any] | None:
        """Return internal write authority without changing read availability."""

        try:
            return self._dashboard_provider_authority(handshake)
        except (DashboardTransportError, ValueError, TypeError):
            return None

    async def best_practices_acknowledgement_key(
        self,
        *,
        expected_provider_authority_evidence_hash: str | None = None,
    ) -> str:
        """Read the public rotating strict-BPS receipt before write intent."""

        if not self._transport:
            self._raise("not_configured", dispatched=False)
        if (
            expected_provider_authority_evidence_hash is not None
            and not PROVIDER_AUTHORITY_EVIDENCE_HASH.fullmatch(
                expected_provider_authority_evidence_hash
            )
        ):
            self._raise("reviewed_contract_mismatch", dispatched=False)
        started = self._begin_request()
        try:
            exchange = await self._transport.execute_best_practices_read(
                lambda handshake: self._validate_write_handshake(
                    handshake,
                    expected_provider_authority_evidence_hash=(
                        expected_provider_authority_evidence_hash
                    ),
                )
            )
            content = exchange.call_result.get("content")
            if (
                exchange.call_result.get("isError")
                or not isinstance(content, list)
            ):
                raise DashboardTransportError(
                    "upstream_error",
                    provider_response_received=True,
                    failure_kind="protocol_or_transport_failure",
                )
            guide_text = "\n".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict)
                and item.get("type") == "text"
                and isinstance(item.get("text"), str)
            )
            match = re.search(
                r"I-HAVE-READ-THE-BEST-PRACTICES-GUIDE-[0-9a-f]{8}",
                guide_text,
            )
            if match is None:
                raise DashboardTransportError(
                    "invalid_response",
                    provider_response_received=True,
                    failure_kind="protocol_or_transport_failure",
                )
            self._record_success(
                tool_call_latency_ms=exchange.tool_call_latency_ms,
                dashboard_call=True,
            )
            METRICS.record_provider_result(
                PROVIDER_ID, "complete", dispatched=True
            )
            return match.group(0)
        except DashboardProviderError as exc:
            category = _category_for_code(exc.code)
            self._record_failure(category, dispatched=True)
            METRICS.record_provider_result(
                PROVIDER_ID, "failed", dispatched=True
            )
            raise
        except DashboardTransportError as exc:
            category = _normalized_category(exc.category)
            self._record_failure(category, dispatched=True)
            METRICS.record_provider_result(
                PROVIDER_ID, "failed", dispatched=True
            )
            self._raise(
                category,
                dispatched=True,
                details=exc.evidence_details(),
            )
        finally:
            self._finish_telemetry(started)

    async def execute_governed_dashboard_update(
        self,
        *,
        url_path: str,
        configuration: dict[str, Any],
        config_hash: str,
        best_practice_key: str,
        expected_provider_authority_evidence_hash: str,
    ) -> dict[str, Any]:
        """Make one exact, non-retrying setter call for an approved result."""

        if not self._transport:
            self._raise("not_configured", dispatched=False)
        if not isinstance(
            expected_provider_authority_evidence_hash, str
        ) or not PROVIDER_AUTHORITY_EVIDENCE_HASH.fullmatch(
            expected_provider_authority_evidence_hash
        ):
            self._raise("reviewed_contract_mismatch", dispatched=False)
        arguments = {
            "url_path": url_path,
            "config": configuration,
            "config_hash": config_hash,
            "MandatoryBPS": False,
            "return_screenshot": False,
            "BestPracticeKey": best_practice_key,
        }
        try:
            validate_dashboard_write_arguments(arguments)
        except DashboardTransportError:
            self._raise("prohibited_argument", dispatched=False)
        started = self._begin_request()
        setter_admitted = False

        def validate_bound_write_handshake(
            handshake: McpDashboardHandshake,
        ) -> None:
            nonlocal setter_admitted
            self._validate_write_handshake(
                handshake,
                expected_provider_authority_evidence_hash=(
                    expected_provider_authority_evidence_hash
                ),
            )
            setter_admitted = True
            # OD-6(ii): the exact send boundary.  The transport runs only the
            # synchronous Core authority check between this validator and its
            # setter tools/call; a Core refusal there proves no send.
            mark_provider_send()

        try:
            exchange = await self._transport.execute_dashboard_write(
                arguments, validate_bound_write_handshake
            )
            payload = self._decode_call_result(
                exchange.call_result, expected_url_path=url_path
            )
            if (
                payload.get("success") is not True
                or payload.get("action") != "update"
                or payload.get("url_path") != url_path
                or payload.get("dashboard_created") is not False
                or payload.get("config_updated") is not True
                or payload.get("metadata_updated") is not False
            ):
                raise DashboardTransportError(
                    "invalid_response",
                    provider_response_received=True,
                    failure_kind="protocol_or_transport_failure",
                )
            self._record_success(
                tool_call_latency_ms=exchange.tool_call_latency_ms,
                dashboard_call=True,
            )
            METRICS.record_provider_result(
                PROVIDER_ID, "complete", dispatched=True
            )
            return {
                "provider": PROVIDER_ID,
                "provider_operation": REQUIRED_DASHBOARD_WRITE_TOOL,
                "provider_response_received": True,
                "success_claimed": True,
                "update_claimed": True,
                "target": url_path,
                "fallback_occurred": False,
                "non_atomic": True,
            }
        except DashboardProviderError as exc:
            category = _category_for_code(exc.code)
            self._record_failure(category, dispatched=setter_admitted)
            METRICS.record_provider_result(
                PROVIDER_ID, "failed", dispatched=setter_admitted
            )
            raise
        except DashboardTransportError as exc:
            category = _normalized_category(exc.category)
            # Core authority is committed after admission and immediately
            # before the setter call; its refusal proves the call was not sent.
            dispatched = setter_admitted and exc.tool_call_attempted
            self._record_failure(category, dispatched=dispatched)
            METRICS.record_provider_result(
                PROVIDER_ID, "failed", dispatched=dispatched
            )
            self._raise(
                category,
                dispatched=dispatched,
                details=exc.evidence_details(),
            )
        finally:
            self._finish_telemetry(started)

    async def _execute(
        self,
        *,
        operation: str,
        arguments: dict[str, Any],
        normalizer: Callable[
            [dict[str, Any], McpDashboardRead], DashboardProviderResult
        ],
    ) -> DashboardProviderResult:
        if not self._transport:
            self._record_failure("not_configured", dispatched=False)
            self._raise("not_configured", dispatched=False)
        ensure_dashboard_tool_allowed(REQUIRED_DASHBOARD_TOOL)
        try:
            validate_dashboard_read_arguments(arguments)
        except DashboardTransportError:
            self._raise("prohibited_argument", dispatched=False)
        started = self._begin_request()
        failure_recorded = False
        try:
            registry_refresh_attempted = self._registry.refresh_due()
            if registry_refresh_attempted:
                await self._registry.refresh()

            def validate(handshake: McpDashboardHandshake) -> None:
                self._validate_handshake(handshake)

            try:
                exchange = await self._transport.execute_dashboard_read(
                    arguments, validate
                )
            except DashboardTransportError as exc:
                if (
                    exc.category == "upstream_attestation_missing"
                    and self._registry.enabled
                    and not registry_refresh_attempted
                    and await self._registry.refresh_if_due(force=True)
                ):
                    exchange = await self._transport.execute_dashboard_read(
                        arguments, validate
                    )
                elif (
                    exc.category == "upstream_attestation_missing"
                    and self._registry.enabled
                    and self._registry.last_failure_category
                ):
                    raise DashboardTransportError(
                        self._record_registry_admission_rejection()
                    ) from None
                else:
                    raise
            payload = self._decode_call_result(
                exchange.call_result,
                expected_url_path=(
                    str(arguments.get("url_path"))
                    if isinstance(arguments.get("url_path"), str)
                    else None
                ),
            )
            result = normalizer(payload, exchange)
            self._record_success(
                tool_call_latency_ms=exchange.tool_call_latency_ms,
                dashboard_call=True,
            )
            METRICS.record_provider_result(
                PROVIDER_ID, result.completeness, dispatched=True
            )
            return result
        except DashboardProviderError as exc:
            category = _category_for_code(exc.code)
            if category == "dashboard_not_found":
                self._record_domain_outcome(category)
                METRICS.record_classified_outcome(category)
                METRICS.record_provider_result(PROVIDER_ID, "complete", dispatched=True)
            else:
                self._record_failure(category, dispatched=True)
                failure_recorded = True
                METRICS.record_provider_result(PROVIDER_ID, "failed", dispatched=True)
            raise
        except DashboardTransportError as exc:
            category = _normalized_category(exc.category)
            self._record_failure(category, dispatched=True)
            failure_recorded = True
            METRICS.record_provider_result(PROVIDER_ID, "failed", dispatched=True)
            self._raise(
                category,
                dispatched=True,
                details=exc.evidence_details(),
            )
        except Exception:
            self._record_failure("internal_error", dispatched=True)
            failure_recorded = True
            METRICS.record_provider_result(PROVIDER_ID, "failed", dispatched=True)
            self._raise("internal_error", dispatched=True)
        finally:
            if not failure_recorded and self._state.session_state == "connecting":
                with self._lock:
                    self._state.session_state = "idle"
            self._finish_telemetry(started)

    async def _dispatch_discovery(self) -> McpDashboardHandshake:
        if not self._transport:
            self._raise("not_configured", dispatched=False)
        return await self._transport.discover()

    def _validate_handshake(self, handshake: McpDashboardHandshake) -> None:
        tools = list(handshake.tools)
        required_tools = [
            item
            for item in tools
            if isinstance(item, dict)
            and item.get("name") == REQUIRED_DASHBOARD_TOOL
        ]
        tool = required_tools[0] if len(required_tools) == 1 else None
        catalog_fingerprint = _diagnostic_catalog_fingerprint(tools)
        server_name = self._safe_string(
            handshake.server_name, max_chars=MAX_IDENTITY_CHARS
        )
        server_version = self._safe_string(
            handshake.server_version, max_chars=MAX_IDENTITY_CHARS
        )
        with self._lock:
            state = self._state
            if state.connection_lost:
                state.reconnect_count += 1
                state.connection_lost = False
            state.reachable = True
            state.upstream_server_name = server_name
            state.upstream_server_version = server_version
            state.mcp_protocol_version = self._safe_string(
                handshake.protocol_version, max_chars=64
            )
            state.upstream_tool_count = len(tools)
            state.catalog_fingerprint = catalog_fingerprint
            state.required_tool_present = bool(required_tools)
            state.last_successful_handshake_timestamp = _utc_now()
            state.reachability_checked_at = _utc_now()
            state.reachability_source = "active_probe"
            state.connection_latencies.append(handshake.connection_latency_ms)

        if not required_tools:
            with self._lock:
                self._state.required_schema_compatible = False
                self._state.capability_status = "unavailable"
                self._state.validation_reason = "required_tool_missing"
            raise DashboardTransportError("required_tool_missing")
        if len(required_tools) != 1:
            with self._lock:
                self._state.required_schema_compatible = False
                self._state.capability_status = "unavailable"
                self._state.validation_reason = "invalid_response"
            raise DashboardTransportError("invalid_response")

        schema = tool.get("inputSchema")
        attestations = self._registry.effective_attestations()
        informational_attestation = _matching_release_attestation(
            attestations,
            server_name=handshake.server_name,
            server_version=handshake.server_version,
        )
        contract_family = (
            informational_attestation.contract_family
            if informational_attestation is not None
            else expected_contract_family(handshake.server_version)
        )
        runtime_policy_projection: dict[str, Any] | None = None
        if contract_family == CONTRACT_FAMILY_V3:
            meta = tool.get("_meta")
            ha_mcp = meta.get("ha_mcp") if isinstance(meta, dict) else None
            policy = (
                ha_mcp.get("policy")
                if isinstance(ha_mcp, dict)
                else None
            )
            runtime_policy_projection = (
                runtime_policy_state_fingerprint_projection(policy)
            )
        release_runtime_model: str | None = None
        expected_release_runtime: str | None = None
        observed_release_runtime: str | None = None
        release_runtime_diff_fields: tuple[str, ...] = ()
        try:
            schema_fingerprint = _stable_hash(schema)
            runtime_descriptor_fingerprint = _stable_hash(tool)
            security_contract_fingerprint = _stable_hash(
                _reviewed_security_contract_projection(
                    tool,
                    contract_family=contract_family,
                )
            )
            reviewed_release = (
                load_reviewed_upstream_release_registry()
                .by_version.get(handshake.server_version)
            )
            if reviewed_release is not None:
                if (
                    reviewed_release.provider_disposition("dashboard")
                    != "admitted"
                ):
                    raise ValueError("dashboard provider held")
                reviewed_tool = reviewed_release.tool_contracts_by_name.get(
                    REQUIRED_DASHBOARD_TOOL
                )
                if reviewed_tool is not None:
                    release_runtime_model = (
                        reviewed_release.runtime_contract_fingerprint_model
                    )
                    expected_release_runtime = (
                        reviewed_tool.runtime_contract_fingerprint
                    )
                    observed_release_runtime = runtime_contract_fingerprint(
                        tool,
                        model=release_runtime_model,
                    )
                    if observed_release_runtime != expected_release_runtime:
                        release_runtime_diff_fields = (
                            runtime_contract_mismatch_fields(
                                tool,
                                expected_field_fingerprints=dict(
                                    reviewed_tool.runtime_contract_field_fingerprints
                                ),
                                model=release_runtime_model,
                            )
                        )
        except (TypeError, ValueError, OverflowError):
            with self._lock:
                self._state.required_schema_compatible = False
                self._state.capability_status = "unavailable"
                self._state.validation_reason = "reviewed_contract_mismatch"
            raise DashboardTransportError("reviewed_contract_mismatch") from None
        with self._lock:
            self._state.release_runtime_contract_fingerprint_model = (
                release_runtime_model
            )
            self._state.expected_release_runtime_contract_fingerprint = (
                expected_release_runtime
            )
            self._state.observed_release_runtime_contract_fingerprint = (
                observed_release_runtime
            )
            self._state.release_runtime_contract_match = bool(
                expected_release_runtime
                and observed_release_runtime == expected_release_runtime
            )
            self._state.runtime_contract_diff_fields = (
                release_runtime_diff_fields[:16]
            )
            self._state.runtime_policy_fingerprint_model = (
                RUNTIME_POLICY_STATE_FINGERPRINT_MODEL_V1
                if runtime_policy_projection is not None
                else None
            )
            self._state.runtime_policy_state_normalized = (
                bool(runtime_policy_projection["valid"])
                if runtime_policy_projection is not None
                else None
            )
        expected_input_schema_fingerprint = (
            informational_attestation.raw_input_schema_fingerprint
            if informational_attestation
            else None
        )
        expected_security_fingerprint = (
            informational_attestation.reviewed_security_descriptor_fingerprint
            if informational_attestation
            else None
        )
        expected_fixture_runtime_fingerprint = (
            informational_attestation.fixture_runtime_descriptor_fingerprint
            if informational_attestation
            else None
        )
        expected_published_runtime_fingerprint = (
            informational_attestation.published_runtime_descriptor_fingerprint
            if informational_attestation
            else None
        )
        input_schema_match = bool(
            expected_input_schema_fingerprint
            and schema_fingerprint == expected_input_schema_fingerprint
        )
        security_contract_match = (
            bool(expected_security_fingerprint)
            and security_contract_fingerprint == expected_security_fingerprint
        )
        runtime_descriptor_match = (
            bool(expected_fixture_runtime_fingerprint)
            and runtime_descriptor_fingerprint == expected_fixture_runtime_fingerprint
        )
        published_runtime_descriptor_match = (
            bool(expected_published_runtime_fingerprint)
            and runtime_descriptor_fingerprint == expected_published_runtime_fingerprint
        )
        admission = decide_admission(
            server_name=handshake.server_name,
            server_version=handshake.server_version,
            protocol_version=handshake.protocol_version,
            tool=tool,
            attestations=attestations,
            compatible_fallback_rejection=(
                self._registry.compatible_contract_fallback_rejection()
            ),
        )
        runtime_descriptor_drift = (
            _runtime_descriptor_drift(
                runtime_descriptor_match=runtime_descriptor_match,
                published_runtime_descriptor_match=(
                    published_runtime_descriptor_match
                ),
                semantic_contract_match=all(
                    (
                        admission.input_match,
                        admission.security_match,
                        admission.output_match,
                        admission.runtime_match,
                    )
                ),
            )
            if informational_attestation is not None
            else "not_comparable"
        )
        try:
            if not admission.accepted:
                raise DashboardTransportError(
                    admission.failure_category or "internal_error"
                )
            # HAMCP-319: the getter is a used tool. On exact releases its whole
            # descriptor must also match the reviewed release contract (the
            # 8.5.0 profile has no title or annotation-hint rule) before any
            # read is dispatched. Specific admission categories above win.
            if handshake.server_version in EXACT_GETTER_RELEASES and (
                expected_release_runtime is None
                or observed_release_runtime != expected_release_runtime
            ):
                raise DashboardTransportError(
                    "upstream_runtime_contract_mismatch"
                )
            decision = DashboardTrustDecision(
                mode=TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED,
                profile=admission.contract_family,
                reviewed_contract_match=True,
                force_reload_supported=True,
            )
        except DashboardTransportError as exc:
            with self._lock:
                self._state.required_schema_fingerprint = schema_fingerprint
                self._state.required_contract_fingerprint = (
                    runtime_descriptor_fingerprint
                )
                self._state.reviewed_security_contract_fingerprint = (
                    security_contract_fingerprint
                )
                self._state.runtime_descriptor_fingerprint = (
                    runtime_descriptor_fingerprint
                )
                self._set_expected_legacy_fingerprints_locked(
                    expected_input_schema_fingerprint,
                    expected_security_fingerprint,
                    expected_fixture_runtime_fingerprint,
                    expected_published_runtime_fingerprint,
                )
                self._state.required_schema_compatible = False
                self._state.reviewed_contract_match = False
                self._state.input_schema_match = input_schema_match
                self._state.reviewed_security_contract_match = (
                    security_contract_match
                )
                self._state.runtime_descriptor_match = runtime_descriptor_match
                self._state.published_runtime_descriptor_match = (
                    published_runtime_descriptor_match
                )
                self._state.runtime_descriptor_drift = runtime_descriptor_drift
                self._state.validation_reason = exc.category
                self._state.capability_status = "unavailable"
                self._apply_admission_state_locked(admission)
            raise
        with self._lock:
            self._state.required_schema_fingerprint = schema_fingerprint
            self._state.required_contract_fingerprint = (
                runtime_descriptor_fingerprint
            )
            self._state.reviewed_security_contract_fingerprint = (
                security_contract_fingerprint
            )
            self._state.runtime_descriptor_fingerprint = (
                runtime_descriptor_fingerprint
            )
            self._set_expected_legacy_fingerprints_locked(
                expected_input_schema_fingerprint,
                expected_security_fingerprint,
                expected_fixture_runtime_fingerprint,
                expected_published_runtime_fingerprint,
            )
            self._state.required_schema_compatible = True
            self._state.force_reload_supported = decision.force_reload_supported
            self._state.trust_mode = decision.mode
            self._state.trust_profile = decision.profile
            self._state.reviewed_contract_match = (
                decision.reviewed_contract_match
            )
            self._state.input_schema_match = (
                input_schema_match
                if decision.mode == TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED
                else False
            )
            self._state.reviewed_security_contract_match = (
                security_contract_match
                if decision.mode == TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED
                else False
            )
            self._state.runtime_descriptor_match = (
                runtime_descriptor_match
                if decision.mode == TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED
                else False
            )
            self._state.published_runtime_descriptor_match = (
                published_runtime_descriptor_match
                if decision.mode == TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED
                else False
            )
            self._state.runtime_descriptor_drift = (
                runtime_descriptor_drift
                if decision.mode == TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED
                else "not_applicable"
            )
            self._state.validation_reason = None
            self._state.capability_status = "available"
            self._apply_admission_state_locked(admission)

    def _set_expected_legacy_fingerprints_locked(
        self,
        input_schema: str | None,
        reviewed_security: str | None,
        fixture_runtime: str | None,
        published_runtime: str | None,
    ) -> None:
        """Store diagnostic evidence selected by exact release attestation."""

        self._state.expected_input_schema_fingerprint = input_schema
        self._state.expected_reviewed_security_contract_fingerprint = (
            reviewed_security
        )
        self._state.expected_fixture_runtime_descriptor_fingerprint = (
            fixture_runtime
        )
        self._state.expected_published_runtime_descriptor_fingerprint = (
            published_runtime
        )

    def _apply_admission_state_locked(self, decision: AdmissionDecision) -> None:
        """Copy bounded admission evidence while the provider lock is held."""

        state = self._state
        attestation = decision.attestation
        contract = decision.contract
        state.admission_status = decision.status
        state.admission_source = decision.source
        state.contract_family = decision.contract_family
        state.attestation_entry_id = attestation.entry_id if attestation else None
        state.attested_upstream_version = (
            attestation.upstream_version if attestation else None
        )
        state.observed_upstream_version = state.upstream_server_version
        state.attested_source_commit = (
            attestation.source_commit if attestation else None
        )
        state.attested_image_index_digest = (
            attestation.image_index_digest if attestation else None
        )
        state.input_contract_fingerprint = (
            contract.input_fingerprint if contract else None
        )
        state.security_contract_fingerprint = (
            contract.security_fingerprint if contract else None
        )
        state.output_contract_fingerprint = (
            contract.output_fingerprint if contract else None
        )
        state.normalized_runtime_contract_fingerprint = (
            contract.runtime_fingerprint if contract else None
        )
        state.input_contract_match = decision.input_match
        state.security_contract_match = decision.security_match
        state.output_contract_match = decision.output_match
        state.normalized_runtime_contract_match = decision.runtime_match
        state.revocation_status = (
            "revoked"
            if attestation and attestation.revoked
            else "not_revoked"
            if attestation
            else "not_evaluated"
        )

    def _record_registry_admission_rejection(self) -> str:
        status, category = self._registry.admission_rejection()
        with self._lock:
            self._state.admission_status = status
            self._state.validation_reason = category
            self._state.capability_status = "unavailable"
        return category

    def _decode_call_result(
        self,
        result: dict[str, Any],
        *,
        expected_url_path: str | None = None,
    ) -> dict[str, Any]:
        content = result.get("content")
        if not isinstance(content, list):
            self._raise(
                "invalid_response",
                dispatched=True,
                details={
                    "provider_response_received": True,
                    "provider_failure_kind": "protocol_or_transport_failure",
                },
            )
        text_parts = [
            item.get("text")
            for item in content
            if isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ]
        if not text_parts:
            self._raise(
                "invalid_response",
                dispatched=True,
                details={
                    "provider_response_received": True,
                    "provider_failure_kind": "protocol_or_transport_failure",
                },
            )
        text = "\n".join(text_parts)
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            self._raise(
                "invalid_response",
                dispatched=True,
                details={
                    "provider_response_received": True,
                    "provider_failure_kind": "protocol_or_transport_failure",
                },
            )
        if not isinstance(payload, dict):
            self._raise(
                "invalid_response",
                dispatched=True,
                details={
                    "provider_response_received": True,
                    "provider_failure_kind": "protocol_or_transport_failure",
                },
            )
        if result.get("isError") or payload.get("success") is False:
            details = self._structured_rejection_details(payload)
            if _upstream_error_code(payload) in {
                "RESOURCE_NOT_FOUND",
                "DASHBOARD_NOT_FOUND",
            } or _is_reviewed_dashboard_not_found(
                payload,
                expected_url_path=expected_url_path,
            ):
                self._raise(
                    "dashboard_not_found",
                    dispatched=True,
                    details=details,
                )
            self._raise(
                "upstream_error",
                dispatched=True,
                details=details,
            )
        return payload

    def _structured_rejection_details(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Project one provider rejection without retaining its payload."""

        details: dict[str, Any] = {
            "provider_response_received": True,
            "provider_failure_kind": "structured_provider_rejection",
        }
        upstream_code = _upstream_error_code(payload)
        if upstream_code is not None:
            upstream_code = self._safe_string(upstream_code, max_chars=64)
            if SAFE_UPSTREAM_ERROR_CODE.fullmatch(upstream_code):
                details["upstream_error_code"] = upstream_code
        action = payload.get("action")
        if isinstance(action, str):
            action = self._safe_string(action, max_chars=32)
            if SAFE_UPSTREAM_ACTION.fullmatch(action):
                details["upstream_action"] = action
        return details

    def _dashboard_metadata(
        self, value: Any, redactions: RedactionTally | None = None
    ) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        path = value.get("url_path")
        if not isinstance(path, str) or not CANONICAL_DASHBOARD_PATH.fullmatch(path):
            return None
        safe_path = self._safe_string(path, max_chars=256)
        if safe_path != path:
            return None
        output: dict[str, Any] = {"url_path": safe_path}
        for key in (
            "id",
            "title",
            "icon",
            "show_in_sidebar",
            "require_admin",
            "mode",
            "storage_mode",
        ):
            if key not in value:
                continue
            sanitation = sanitize_untrusted_data(
                value[key],
                known_secrets=self._known_secrets,
                max_string=256,
            )
            if redactions is not None:
                redactions.add(sanitation)
            safe = sanitation.value
            if safe is None or isinstance(safe, (str, bool, int, float)):
                output[key] = safe
        return output

    def _upstream_warnings(
        self,
        payload: dict[str, Any],
        redactions: RedactionTally | None = None,
    ) -> list[str]:
        values: list[Any] = []
        warnings = payload.get("warnings")
        if isinstance(warnings, list):
            values.extend(warnings[:20])
        elif isinstance(warnings, str):
            values.append(warnings)
        if isinstance(payload.get("hint"), str):
            values.append(payload["hint"])
        safe: list[str] = []
        for value in values:
            sanitized = self._safe_string(
                value, max_chars=MAX_WARNING_CHARS, redactions=redactions
            )
            if sanitized:
                safe.append(sanitized)
        return safe

    def _safe_string(
        self,
        value: Any,
        *,
        max_chars: int,
        redactions: RedactionTally | None = None,
    ) -> str:
        result = sanitize_untrusted_data(
            str(value),
            known_secrets=self._known_secrets,
            max_string=max_chars,
        )
        if redactions is not None:
            redactions.add(result)
        return str(result.value)

    def _metadata(
        self,
        handshake: McpDashboardHandshake,
        completeness: str,
        redactions: RedactionTally | None = None,
    ) -> dict[str, Any]:
        return {
            "provider": PROVIDER_ID,
            "routing": PROVIDER_ID,
            "classification": PROVIDER_ID,
            "source_timestamp": _utc_now(),
            "upstream_server": {
                "name": self._safe_string(
                    handshake.server_name,
                    max_chars=MAX_IDENTITY_CHARS,
                    redactions=redactions,
                ),
                "version": self._safe_string(
                    handshake.server_version,
                    max_chars=MAX_IDENTITY_CHARS,
                    redactions=redactions,
                ),
            },
            "mcp_protocol_version": self._safe_string(
                handshake.protocol_version,
                max_chars=64,
                redactions=redactions,
            ),
            "schema_fingerprint": self._state.required_schema_fingerprint,
            "contract_fingerprint": self._state.required_contract_fingerprint,
            "reviewed_security_contract_fingerprint": (
                self._state.reviewed_security_contract_fingerprint
            ),
            "runtime_descriptor_fingerprint": (
                self._state.runtime_descriptor_fingerprint
            ),
            "catalog_fingerprint": self._state.catalog_fingerprint,
            "trust_mode": self._state.trust_mode,
            "trust_profile": self._state.trust_profile,
            "admission_status": self._state.admission_status,
            "admission_source": self._state.admission_source,
            "contract_family": self._state.contract_family,
            "attestation_entry_id": self._state.attestation_entry_id,
            "attested_upstream_version": self._state.attested_upstream_version,
            "observed_upstream_version": self._state.observed_upstream_version,
            "input_contract_fingerprint": self._state.input_contract_fingerprint,
            "security_contract_fingerprint": self._state.security_contract_fingerprint,
            "output_contract_fingerprint": self._state.output_contract_fingerprint,
            "normalized_runtime_contract_fingerprint": (
                self._state.normalized_runtime_contract_fingerprint
            ),
            "argument_constraints_active": True,
            "screenshots_allowed": False,
            "preference_writes_allowed": False,
            "completeness": completeness,
            "upstream_dispatch_occurred": True,
            "content_is_untrusted_data": True,
        }

    def _begin_request(self) -> float:
        started = time.perf_counter()
        with self._lock:
            self._state.request_count += 1
            self._state.session_state = "connecting"
        telemetry = current_telemetry()
        if telemetry:
            telemetry.begin_upstream_attempt(started)
        return started

    def _finish_telemetry(self, started: float) -> None:
        finished = time.perf_counter()
        telemetry = current_telemetry()
        if telemetry:
            telemetry.finish_upstream_attempt(
                finished, (finished - started) * 1000
            )

    def _record_success(
        self,
        *,
        tool_call_latency_ms: float | None,
        dashboard_call: bool,
    ) -> None:
        with self._lock:
            self._state.reachable = True
            self._state.capability_status = "available"
            self._state.success_count += 1
            if tool_call_latency_ms is not None:
                self._state.tool_call_latencies.append(tool_call_latency_ms)
            if dashboard_call:
                self._state.last_successful_dashboard_call_timestamp = _utc_now()
            self._state.reachability_checked_at = _utc_now()
            self._state.reachability_source = "tool_call" if dashboard_call else "active_probe"
            self._state.last_failure_category = None
            self._state.session_state = "idle"

    def _record_domain_outcome(self, category: str) -> None:
        """Record an upstream domain answer without degrading provider health."""
        with self._lock:
            self._state.failure_counts[category] += 1
            self._state.reachable = True
            self._state.reachability_checked_at = _utc_now()
            self._state.reachability_source = "tool_call"
            self._state.session_state = "idle"

    def _record_failure(self, category: str, *, dispatched: bool) -> None:
        category = _normalized_category(category)
        with self._lock:
            self._state.failure_counts[category] += 1
            self._state.last_failed_call_at = _utc_now()
            self._state.last_failure_category = category
            self._state.reachability_checked_at = _utc_now()
            self._state.reachability_source = "tool_call"
            self._state.session_state = "failed"
            if category == "timeout":
                self._state.timeout_count += 1
            if category in HA_MCP_ENDPOINT_REFUSAL_CODES or category in {
                "authentication_failed",
                "endpoint_rejected",
                "connection_failed",
                "timeout",
                "protocol_error",
                "invalid_response",
                "internal_error",
            }:
                self._state.reachable = False
            if category in {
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
                "reviewed_contract_mismatch",
                "reviewed_annotation_mismatch",
                "input_schema_mismatch",
                "security_contract_mismatch",
                "runtime_descriptor_semantic_drift",
                "annotation_mismatch",
                "output_contract_mismatch",
                "unsupported_trust_profile",
                "hash_contract_mismatch",
                "not_configured",
            }:
                self._state.validation_reason = category
                self._state.capability_status = (
                    "unconfigured" if category == "not_configured" else "unavailable"
                )
            if dispatched and category in {"connection_failed", "timeout"}:
                self._state.connection_lost = True
        telemetry = current_telemetry()
        if telemetry and category == "timeout":
            telemetry.timeout_occurred = True

    def _raise(
        self,
        category: str,
        *,
        dispatched: bool,
        details: dict[str, Any] | None = None,
    ) -> None:
        category = _normalized_category(category)
        safe_details = {
            "provider": PROVIDER_ID,
            "failure_category": category,
            "completeness": "unavailable",
            "upstream_dispatch_occurred": dispatched,
        }
        if details:
            safe_details.update(details)
        if category in HA_MCP_ENDPOINT_OPERATOR_MESSAGES:
            safe_details["operator_remediation"] = (
                HA_MCP_ENDPOINT_OPERATOR_MESSAGES[category]
            )
        raise DashboardProviderError(_ERROR_CODES[category], details=safe_details)

    def health_snapshot(self) -> dict[str, Any]:
        with self._lock:
            state = self._state
            reachability_age = _timestamp_age_seconds(state.reachability_checked_at)
            fresh = bool(
                reachability_age is not None
                and reachability_age <= REACHABILITY_FRESHNESS_SECONDS
            )
            operational_status = (
                "unavailable"
                if not state.configured or (fresh and state.reachable is False)
                else "available"
                if fresh and state.reachable
                else "unknown"
            )
            contract_status = (
                "valid"
                if state.required_schema_compatible
                else "invalid"
                if state.validation_reason and state.validation_reason != "not_configured"
                else "unknown"
            )
            return {
                "configured": state.configured,
                "credential_present": state.credential_present,
                "reachable": state.reachable if fresh else None,
                "operational_status": operational_status,
                "contract_status": contract_status,
                "reachability_source": state.reachability_source or "cached",
                "reachability_checked_at": state.reachability_checked_at,
                "reachability_age_seconds": reachability_age,
                "reachability_freshness_seconds": REACHABILITY_FRESHNESS_SECONDS,
                "last_successful_handshake_at": state.last_successful_handshake_timestamp,
                "last_successful_call_at": state.last_successful_dashboard_call_timestamp,
                "last_failed_call_at": state.last_failed_call_at,
                "last_failure_category": state.last_failure_category,
                "operator_remediation": HA_MCP_ENDPOINT_OPERATOR_MESSAGES.get(
                    state.last_failure_category
                ),
                "capability_status": state.capability_status,
                "upstream_server_name": state.upstream_server_name,
                "upstream_server_version": state.upstream_server_version,
                "mcp_protocol_version": state.mcp_protocol_version,
                "upstream_tool_count": state.upstream_tool_count,
                "required_tool_present": state.required_tool_present,
                "required_schema_compatible": state.required_schema_compatible,
                "required_schema_fingerprint": state.required_schema_fingerprint,
                "required_contract_fingerprint": (
                    state.required_contract_fingerprint
                ),
                "expected_input_schema_fingerprint": (
                    state.expected_input_schema_fingerprint
                ),
                "observed_input_schema_fingerprint": (
                    state.required_schema_fingerprint
                ),
                "input_schema_match": state.input_schema_match,
                "expected_reviewed_security_contract_fingerprint": (
                    state.expected_reviewed_security_contract_fingerprint
                ),
                "observed_reviewed_security_contract_fingerprint": (
                    state.reviewed_security_contract_fingerprint
                ),
                "reviewed_security_contract_match": (
                    state.reviewed_security_contract_match
                ),
                "expected_fixture_runtime_descriptor_fingerprint": (
                    state.expected_fixture_runtime_descriptor_fingerprint
                ),
                "expected_published_runtime_descriptor_fingerprint": (
                    state.expected_published_runtime_descriptor_fingerprint
                ),
                "observed_runtime_descriptor_fingerprint": (
                    state.runtime_descriptor_fingerprint
                ),
                "runtime_descriptor_match": state.runtime_descriptor_match,
                "published_runtime_descriptor_match": (
                    state.published_runtime_descriptor_match
                ),
                "runtime_descriptor_drift": state.runtime_descriptor_drift,
                "catalog_fingerprint": state.catalog_fingerprint,
                "trust_mode": state.trust_mode,
                "trust_profile": state.trust_profile,
                "pinned_server_name": REQUIRED_SERVER_NAME,
                "pinned_server_version": None,
                "reviewed_contract_match": state.reviewed_contract_match,
                "admission_status": state.admission_status,
                "admission_source": state.admission_source,
                "contract_family": state.contract_family,
                "compiled_contract_family_count": len(COMPILED_CONTRACT_FAMILIES),
                "enabled_upstream_capabilities": [
                    "list_dashboards",
                    "get_dashboard_config",
                ],
                "ordinary_dashboard_read_route": {
                    "route_class": "ordinary_read_provider",
                    "required_tool": REQUIRED_DASHBOARD_TOOL,
                    "enabled_capabilities": [
                        "list_dashboards",
                        "get_dashboard_config",
                    ],
                    "publicly_registered": True,
                    "writes_allowed": False,
                    "fallback": "none",
                },
                "governed_dashboard_write_route": {
                    "route_class": "f3_external_approval_only",
                    "required_tools": [
                        REQUIRED_BEST_PRACTICES_TOOL,
                        REQUIRED_DASHBOARD_WRITE_TOOL,
                    ],
                    "publicly_registered": False,
                    "admission_evaluated_per_operation": True,
                    "exactly_one_dispatch": True,
                    "blind_redispatch_allowed": False,
                    "direct_home_assistant_fallback": False,
                    "fallback": "none",
                },
                "attestation_entry_id": state.attestation_entry_id,
                "attested_upstream_version": state.attested_upstream_version,
                "observed_upstream_version": state.observed_upstream_version,
                "attested_source_commit": state.attested_source_commit,
                "attested_image_index_digest": state.attested_image_index_digest,
                "input_contract_fingerprint": state.input_contract_fingerprint,
                "security_contract_fingerprint": state.security_contract_fingerprint,
                "output_contract_fingerprint": state.output_contract_fingerprint,
                "normalized_runtime_contract_fingerprint": (
                    state.normalized_runtime_contract_fingerprint
                ),
                "release_runtime_contract_fingerprint_model": (
                    state.release_runtime_contract_fingerprint_model
                ),
                "expected_release_runtime_contract_fingerprint": (
                    state.expected_release_runtime_contract_fingerprint
                ),
                "observed_release_runtime_contract_fingerprint": (
                    state.observed_release_runtime_contract_fingerprint
                ),
                "release_runtime_contract_match": (
                    state.release_runtime_contract_match
                ),
                "runtime_contract_diff_fields": list(
                    state.runtime_contract_diff_fields
                ),
                "runtime_policy_fingerprint_model": (
                    state.runtime_policy_fingerprint_model
                ),
                "runtime_policy_state_normalized": (
                    state.runtime_policy_state_normalized
                ),
                "input_contract_match": state.input_contract_match,
                "security_contract_match": state.security_contract_match,
                "output_contract_match": state.output_contract_match,
                "runtime_contract_match": state.normalized_runtime_contract_match,
                "revocation_status": state.revocation_status,
                "validation_reason": state.validation_reason,
                "argument_constraints_active": True,
                "screenshots_allowed": False,
                "preference_writes_allowed": False,
                "last_successful_handshake_timestamp": (
                    state.last_successful_handshake_timestamp
                ),
                "last_successful_dashboard_call_timestamp": (
                    state.last_successful_dashboard_call_timestamp
                ),
                "connection_latency": _latency_summary(
                    state.connection_latencies
                ),
                "tool_call_latency": _latency_summary(
                    state.tool_call_latencies
                ),
                "request_count": state.request_count,
                "success_count": state.success_count,
                "failure_counts": {
                    category: state.failure_counts.get(category, 0)
                    for category in FAILURE_CATEGORIES
                },
                "timeout_count": state.timeout_count,
                "reconnect_count": state.reconnect_count,
                "session_state": state.session_state,
                "required_tool": REQUIRED_DASHBOARD_TOOL,
                "allowlisted_tool_count": len(ALLOWED_UPSTREAM_TOOLS),
                "writes_allowed": False,
                **self._registry.snapshot(),
            }


def _select_trust_profile(
    handshake: McpDashboardHandshake,
    tool: dict[str, Any],
) -> DashboardTrustDecision:
    strict_compatible, force_reload_supported = (
        _strict_contract_read_only_schema(tool)
    )
    annotations = tool.get("annotations")
    declares_contract_read_only = bool(
        isinstance(annotations, dict)
        and annotations.get("readOnlyHint") is True
    )
    if strict_compatible:
        return DashboardTrustDecision(
            mode=TRUST_MODE_CONTRACT_READ_ONLY,
            profile=None,
            reviewed_contract_match=False,
            force_reload_supported=force_reload_supported,
        )
    if declares_contract_read_only:
        raise DashboardTransportError("schema_incompatible")
    return _reviewed_argument_constrained_profile(handshake, tool)


def _reviewed_argument_constrained_profile(
    handshake: McpDashboardHandshake,
    tool: dict[str, Any],
) -> DashboardTrustDecision:
    if handshake.server_name != REVIEWED_SERVER_NAME:
        raise DashboardTransportError("server_identity_mismatch")
    if handshake.server_version != REVIEWED_SERVER_VERSION:
        raise DashboardTransportError("upstream_version_mismatch")
    if handshake.protocol_version != REVIEWED_PROTOCOL_VERSION:
        raise DashboardTransportError("unsupported_trust_profile")
    if tool.get("name") != REQUIRED_DASHBOARD_TOOL:
        raise DashboardTransportError("required_tool_missing")
    annotations = tool.get("annotations")
    if not isinstance(annotations, dict):
        raise DashboardTransportError("annotation_mismatch")
    if any(
        key not in annotations or annotations.get(key) is not expected
        for key, expected in REVIEWED_SAFETY_ANNOTATIONS.items()
    ):
        raise DashboardTransportError("annotation_mismatch")
    if "readOnlyHint" in annotations:
        # The reviewed exception is specifically for the mixed-operation
        # descriptor. A future pure-read declaration must re-enter the strict
        # contract validator rather than silently matching this profile.
        raise DashboardTransportError("annotation_mismatch")
    if set(annotations) - {*REVIEWED_SAFETY_ANNOTATIONS, "title"}:
        raise DashboardTransportError("annotation_mismatch")
    try:
        schema_fingerprint = _stable_hash(tool.get("inputSchema"))
        security_contract_fingerprint = _stable_hash(
            _reviewed_security_contract_projection(tool)
        )
    except (TypeError, ValueError, OverflowError):
        raise DashboardTransportError("security_contract_mismatch") from None
    if schema_fingerprint != REVIEWED_SCHEMA_FINGERPRINT:
        raise DashboardTransportError("input_schema_mismatch")
    if "outputSchema" in tool:
        # The reviewed 7.13.0 runtime omits an output schema. Adding one can
        # change the structured-result contract Engineering relies on, so it
        # requires a new review even if it appears additive.
        raise DashboardTransportError("output_contract_mismatch")
    if (
        security_contract_fingerprint
        != REVIEWED_SECURITY_CONTRACT_FINGERPRINT
    ):
        raise DashboardTransportError("security_contract_mismatch")
    return DashboardTrustDecision(
        mode=TRUST_MODE_REVIEWED_ARGUMENT_CONSTRAINED,
        profile=REVIEWED_TRUST_PROFILE,
        reviewed_contract_match=True,
        force_reload_supported=True,
    )


def _strict_contract_read_only_schema(
    tool: dict[str, Any],
) -> tuple[bool, bool]:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        return False, False
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return False, False
    url_path = properties.get("url_path")
    list_only = properties.get("list_only")
    if not isinstance(url_path, dict) or "string" not in _schema_types(url_path):
        return False, False
    if not isinstance(list_only, dict) or "boolean" not in _schema_types(list_only):
        return False, False
    required = schema.get("required", [])
    if not isinstance(required, list) or any(
        name
        not in {
            "url_path",
            "list_only",
            "force_reload",
            "include_screenshot",
        }
        for name in required
    ):
        return False, False
    annotations = tool.get("annotations")
    if not isinstance(annotations, dict):
        return False, False
    if annotations.get("readOnlyHint") is not True:
        return False, False
    if annotations.get("destructiveHint") is True:
        return False, False
    force_reload = properties.get("force_reload")
    force_reload_supported = bool(
        isinstance(force_reload, dict)
        and "boolean" in _schema_types(force_reload)
    )
    include_screenshot = properties.get("include_screenshot")
    screenshot_false_supported = bool(
        isinstance(include_screenshot, dict)
        and "boolean" in _schema_types(include_screenshot)
    )
    compatible = force_reload_supported and screenshot_false_supported
    return compatible, force_reload_supported


def _compatible_dashboard_schema(tool: dict[str, Any]) -> tuple[bool, bool]:
    """Backward-compatible alias for strict contract-level validation."""

    return _strict_contract_read_only_schema(tool)


def _schema_types(schema: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    declared = schema.get("type")
    if isinstance(declared, str):
        values.add(declared)
    elif isinstance(declared, list):
        values.update(item for item in declared if isinstance(item, str))
    if schema.get("nullable") is True:
        values.add("null")
    for key in ("anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, dict):
                    values.update(_schema_types(branch))
    return values


def _analysis_handshake(handshake, expected):
    """Detached, pure use of the existing binary-owned admission functions."""
    from ..dashboard_analysis import contracts as c

    _transport, identity, attestations, fallback_rejection = expected
    if (handshake.server_name, handshake.server_version, handshake.protocol_version) != identity[:3]:
        raise c.AnalysisError("identity_mismatch")
    selected = [tool for tool in handshake.tools if type(tool) is dict
                and tool.get("name") == REQUIRED_DASHBOARD_TOOL]
    if len(selected) != 1:
        raise c.AnalysisError("authority_unavailable")
    tool = selected[0]
    release = load_reviewed_upstream_release_registry().by_version.get(handshake.server_version)
    if release is not None:
        reviewed = release.tool_contracts_by_name.get(REQUIRED_DASHBOARD_TOOL)
        if (release.provider_disposition("dashboard") != "admitted" or reviewed is None
                or runtime_contract_fingerprint(tool, model=release.runtime_contract_fingerprint_model)
                    != reviewed.runtime_contract_fingerprint):
            raise c.AnalysisError("authority_drift")
    decision = decide_admission(server_name=handshake.server_name,
        server_version=handshake.server_version, protocol_version=handshake.protocol_version,
        tool=tool, attestations=attestations, compatible_fallback_rejection=fallback_rejection)
    if (not decision.accepted or decision.attestation is None or decision.contract is None
            or (decision.contract_family, decision.attestation.entry_id, decision.contract.runtime_fingerprint)
                != identity[3:]):
        raise c.AnalysisError("authority_drift")
    return {"upstream_version": handshake.server_version, "upstream_protocol": handshake.protocol_version,
            "upstream_contract": decision.contract.runtime_fingerprint,
            "upstream_source_commit": decision.attestation.source_commit,
            "upstream_image_digest": decision.attestation.image_index_digest,
            "upstream_authority_hash": c.digest([identity, asdict(decision.attestation), decision.source])}


def _analysis_configuration(result, url_path, *, upstream_version):
    """Decode strict inner JSON and verify raw source hashes before projection.

    ``upstream_version`` is the admitted release (``_analysis_handshake``).
    """
    from ..dashboard_analysis import contracts as c

    if type(result) is not dict or ("isError" in result and result["isError"] is not False):
        raise c.AnalysisError("source_rejected")
    content = result.get("content")
    if (type(content) is not list or len(content) != 1 or type(content[0]) is not dict
            or content[0].get("type") != "text" or type(content[0].get("text")) is not str):
        raise c.AnalysisError("malformed_response")
    text = content[0]["text"]
    if len(text) > c.DASHBOARD_BYTES:
        raise c.AnalysisError("response_limit")
    try:
        raw = text.encode("utf-8")
    except UnicodeError:
        raise c.AnalysisError("malformed_response") from None
    payload = c.parse(raw, maximum=c.DASHBOARD_BYTES, depth=128, nodes=200_000)
    if type(payload) is not dict or payload.get("success") is not True:
        raise c.AnalysisError("source_rejected")
    if payload.get("url_path") != url_path:
        raise c.AnalysisError("identity_mismatch")
    # HAMCP-319 section 6.3 (F4): no saved config is not an analyzable source.
    # Codex F3 on PR #406: as in the governed getter, a release that always
    # reports the flag must report literal ``true``; absence is not consent.
    if ("stored_config" in payload and payload["stored_config"] is not True) or (
            upstream_version in STORED_CONFIG_REQUIRED_RELEASES
            and payload.get("stored_config") is not True):
        raise c.AnalysisError("source_rejected")
    configuration = payload.get("config")
    if (type(configuration) is not dict or not (
            type(configuration.get("views")) is list or type(configuration.get("strategy")) is dict)):
        raise c.AnalysisError("malformed_response")
    if "structuredContent" in result and c.canonical(result["structuredContent"]) != c.canonical(payload):
        raise c.AnalysisError("identity_mismatch")
    supplied = payload.get("config_hash")
    if (type(supplied) is not str or not re.fullmatch(r"[0-9a-f]{16}", supplied)
            or not hmac.compare_digest(supplied, _upstream_config_hash(configuration))):
        raise c.AnalysisError("hash_mismatch")
    try:
        engineering_hash = _engineering_config_hash(configuration)
    except (UnicodeError, ValueError, RecursionError):
        raise c.AnalysisError("malformed_response") from None
    return {"configuration": configuration, "config_hash": supplied,
            "engineering_config_hash": engineering_hash}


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


def _stable_hash(value: Any) -> str:
    """Canonical full fingerprint used for schemas and bounded catalogs."""

    return _engineering_config_hash(value)


def _diagnostic_catalog_fingerprint(tools: list[Any]) -> str | None:
    """Return best-effort whole-catalog evidence without gating one tool.

    Dashboard admission depends only on the exact required-tool descriptor.
    Unrelated descriptor drift or a value that cannot be represented as JSON
    may make this diagnostic unavailable, but cannot disable an otherwise
    compatible dashboard-read contract.
    """

    try:
        projection = []
        for item in tools:
            if not isinstance(item, dict):
                return None
            projection.append(
                {
                    "name": item.get("name"),
                    "inputSchema": item.get("inputSchema"),
                    "annotations": item.get("annotations"),
                }
            )
        return _stable_hash(
            sorted(projection, key=lambda item: str(item["name"]))
        )
    except (TypeError, ValueError, OverflowError):
        return None


def _reviewed_security_contract_projection(
    tool: dict[str, Any],
    *,
    contract_family: str | None = None,
) -> dict[str, Any]:
    """Project only fields that can change reviewed dispatch safety.

    The complete input schema remains in the projection, so argument names,
    required status, types, defaults, ``additionalProperties``, and even
    schema-local descriptions remain exact. Output-schema presence is explicit
    because omitted and null are different runtime contracts. Safety
    annotations record both presence and value; unknown annotations and
    unknown top-level metadata fail closed.

    Legacy-family exclusions are intentionally narrow:

    * top-level ``title`` and ``description`` are display/documentation text;
    * ``annotations.title`` is a display label, not a safety hint;
    * ``_meta.fastmcp.tags`` is tool grouping/search presentation metadata;
    * ``_meta.ha_mcp.llm_api_exposed`` and ``pinned`` control how the upstream
      exposes tools to its own conversation-agent integration. Engineering
      neither selects nor dispatches from those values.

    Dashboard v3 instead retains description, annotation title, FastMCP tags,
    ``pinned``, and ``llm_api_exposed`` while replacing only a structurally
    valid four-key policy object with the shared bounded v2 policy marker.
    Every unexpected or malformed field remains in the projection and changes
    the blocking security fingerprint.
    """

    if not isinstance(tool, dict):
        raise TypeError("tool descriptor must be an object")
    annotations = tool.get("annotations")
    if not isinstance(annotations, dict):
        annotations = {"__malformed__": annotations}

    safety_keys = (
        "readOnlyHint",
        "destructiveHint",
        "idempotentHint",
        "openWorldHint",
    )
    normalized_policy = contract_family == CONTRACT_FAMILY_V3
    annotation_projection = {
        "safety": {
            key: {
                "present": key in annotations,
                "value": annotations.get(key),
            }
            for key in safety_keys
        },
        "unreviewed": {
            key: value
            for key, value in annotations.items()
            if key
            not in (
                set(safety_keys)
                if normalized_policy
                else {*safety_keys, "title"}
            )
        },
    }

    meta = tool.get("_meta")
    unreviewed_meta: dict[str, Any] = {}
    if meta is not None:
        if not isinstance(meta, dict):
            unreviewed_meta["__malformed__"] = meta
        else:
            for namespace, value in meta.items():
                if not isinstance(value, dict):
                    unreviewed_meta[namespace] = value
                    continue
                normalized_value = dict(value)
                if normalized_policy and namespace == "ha_mcp":
                    normalized_value["policy"] = (
                        runtime_policy_state_fingerprint_projection(
                            value.get("policy")
                        )
                    )
                excluded = (
                    set()
                    if normalized_policy
                    else {"tags"}
                    if namespace == "fastmcp"
                    else {"llm_api_exposed", "pinned"}
                    if namespace == "ha_mcp"
                    else set()
                )
                remaining = {
                    key: item
                    for key, item in normalized_value.items()
                    if key not in excluded
                }
                if remaining:
                    unreviewed_meta[namespace] = remaining

    known_top_level = {
        "name",
        "title",
        "description",
        "inputSchema",
        "outputSchema",
        "annotations",
        "_meta",
    }
    projection = {
        "name": tool.get("name"),
        "inputSchema": tool.get("inputSchema"),
        "outputSchema": {
            "present": "outputSchema" in tool,
            "value": tool.get("outputSchema"),
        },
        "annotations": annotation_projection,
        "unreviewedTopLevel": {
            key: value
            for key, value in tool.items()
            if key not in known_top_level
        },
        "unreviewedMetadata": unreviewed_meta,
    }
    if normalized_policy:
        projection["description"] = tool.get("description")
        projection["runtime_policy_fingerprint_model"] = (
            RUNTIME_POLICY_STATE_FINGERPRINT_MODEL_V1
        )
    return projection


def _runtime_descriptor_drift(
    *,
    runtime_descriptor_match: bool,
    published_runtime_descriptor_match: bool,
    semantic_contract_match: bool,
) -> str:
    if runtime_descriptor_match or published_runtime_descriptor_match:
        return "none"
    if semantic_contract_match:
        return "descriptive_metadata_only"
    return "runtime_descriptor_semantic_drift"


def _matching_release_attestation(
    attestations: tuple[tuple[ReleaseAttestation, str], ...],
    *,
    server_name: str,
    server_version: str,
) -> ReleaseAttestation | None:
    """Select informational evidence without participating in admission."""

    matches = tuple(
        entry
        for entry, _source in attestations
        if entry.server_name == server_name
        and entry.upstream_version == server_version
    )
    return matches[0] if len(matches) == 1 else None


def _latency_summary(values: deque[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "average_ms": None, "maximum_ms": None}
    return {
        "count": len(values),
        "average_ms": round(statistics.fmean(values), 3),
        "maximum_ms": round(max(values), 3),
    }


def _normalized_category(category: str) -> str:
    return category if category in FAILURE_CATEGORIES else "internal_error"


def _category_for_code(code: ErrorCode) -> str:
    for category, candidate in _ERROR_CODES.items():
        if candidate == code:
            return category
    return "internal_error"


def _upstream_error_code(payload: dict[str, Any]) -> str | None:
    """Extract only bounded structured domain codes; never inspect messages."""
    candidates: list[Any] = [payload.get("error_code"), payload.get("code")]
    error = payload.get("error")
    if isinstance(error, dict):
        candidates.extend((error.get("code"), error.get("error_code")))
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        candidates.append(data["error"].get("code"))
    for value in candidates:
        if isinstance(value, str):
            return value.strip().upper()[:64]
    return None


def _is_reviewed_dashboard_not_found(
    payload: dict[str, Any], *, expected_url_path: str | None
) -> bool:
    """Recognize only the reviewed ha-mcp 7.13 exact-dashboard miss envelope."""

    if not expected_url_path or not CANONICAL_DASHBOARD_PATH.fullmatch(expected_url_path):
        return False
    if _upstream_error_code(payload) != "SERVICE_CALL_FAILED":
        return False
    if payload.get("action") != "get" or payload.get("url_path") != expected_url_path:
        return False
    error = payload.get("error")
    if not isinstance(error, dict):
        return False
    message = error.get("message")
    if not isinstance(message, str):
        return False
    accepted = {
        f"Unknown config specified: {expected_url_path}",
        f"Command failed: Unknown config specified: {expected_url_path}",
    }
    return message in accepted


def _timestamp_age_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return round(max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds()), 3)
    except (TypeError, ValueError):
        return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _server_version() -> str:
    from ..version import SERVER_VERSION

    return SERVER_VERSION


UPSTREAM_DASHBOARD = UpstreamDashboardProvider()
