"""Facilitator service for bounded global configuration-integrity analysis."""

from __future__ import annotations

import asyncio
import base64
from collections import Counter, OrderedDict
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Callable
import uuid

from ..dependency.models import SOURCE_TYPES
from ..errors import ErrorCode, GovernanceError, InvalidRequestError
from ..facilitation import DetailLevel
from ..observability import METRICS
from ..providers import (
    EvidenceRequest,
    ProviderCapability,
    ProviderFailureCategory,
)
from ..request_context import current_telemetry
from ..dependency.bounded_sources import EMPTY as EMPTY_BOUNDED_SOURCES
from ..dependency.bounded_sources import screening_warnings
from .models import (
    FINDING_TYPES,
    SEVERITIES,
    IntegrityAnalysisOutput,
    IntegrityEvidenceBundle,
)
from .rules import classify_integrity


MAX_PAGE_LIMIT = 100
MAX_ANALYSIS_FINDINGS = 2_000
DETAIL_RESULT_CAPS = {"summary": 50, "standard": 30, "evidence": 20, "compact": 100}
# HAMCP-492: a compact page is also bounded to this many characters, when that
# is below the response limit, so a client can keep a whole page inline.
COMPACT_PAGE_BUDGET_CHARS = 24_000


class _OverCompactPageBudget:
    """A ``page_fits`` verdict: the page fits the response limit but not the
    compact page budget. Falsy, so every rejection site treats it as a
    rejection; ``_snapshot_page`` reports it as ``compact_page_budget``. An
    internal marker, never a public value."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "OVER_COMPACT_PAGE_BUDGET"


OVER_COMPACT_PAGE_BUDGET = _OverCompactPageBudget()
# HAMCP-473: compact pages carry one short record per finding, no evidence
# records and no dynamic review items, so a full page fits the response limit.
COMPACT_DETAIL_LEVEL = "compact"
COMPACT_FINDING_KEYS = (
    "finding_id",
    "finding_type",
    "severity",
    "confidence",
    "target_entity_id",
    "target_service",
    "source_type",
    "source_id",
    "source_entity_id",
    "configuration_paths",
    "disabled_classification",
    "manual_review_required",
    "remediation_required",
)
COMPACT_CONFIGURATION_PATHS = 3
# HAMCP-748 (ruling E1c): a compact row omits a key whose value is the common
# one; every compact page declares these, so a client fills them back in.
COMPACT_ROW_DEFAULTS = {
    "confidence": "exact",
    "disabled_classification": "not_disabled",
    "manual_review_required": True,
    "remediation_required": True,
}
# HAMCP-648, narrowed by HAMCP-748 (ruling E1d): a page read with a cursor
# carries its rows, the cursor and the totals only; every analysis section is
# on the first page, and the reader is told where it went (``envelope``).
CONTINUATION_KEYS = (
    "envelope",
    "analysis_timestamp",
    "final_assessment",
    "result_status",
    "finding_count",
    "findings_by_severity",
    "findings_by_source_type",
    "unique_source_object_count",
    "unique_target_entity_count",
    "unique_orphan_candidate_count",
    "unresolved_dynamic_reference_count",
    "manual_review_required",
    # HAMCP-473 discloses a narrowed query on every page: these counts say
    # what this page's totals exclude.
    "severity_filter",
    "findings",
    "evidence_references",
    "compact_row_defaults",
    "pagination",
)
CONTINUATION_WARNING = (
    "Continuation page: it carries its findings, the cursor, the totals and "
    "any severity filter only. The coverage matrix, limitations, counter "
    "semantics, findings_by_type, service-name check, bounded sources, "
    "dynamic-reference summary, index provenance, timing details and every "
    "other analysis section are on the first page of this result set and are "
    "not repeated."
)
# HAMCP-748 (ruling E1a): counts_only groups, largest first.
GROUP_BY_VALUES = ("target_entity", "source_object")
MAX_COUNT_GROUPS = 100
COUNTS_ONLY_WALK = {
    "counts_only": False,
    "detail_level": COMPACT_DETAIL_LEVEL,
    "limit": MAX_PAGE_LIMIT,
    "follow": "next_cursor",
}
PAGINATION_SNAPSHOT_TTL_SECONDS = 300.0
MAX_PAGINATION_SNAPSHOTS = 16


def _walk_guidance(has_more: bool, detail_level: str) -> dict[str, Any] | None:
    """HAMCP-648: how to read the rest at the fewest calls, or None when done.

    The cursor is bound to this query's detail level, so the hint keeps it and
    names the full page that level allows.
    """
    if not has_more:
        return None
    return {
        "detail_level": detail_level,
        "limit": DETAIL_RESULT_CAPS[detail_level],
        "follow": "next_cursor",
    }


@dataclass
class _IntegritySnapshot:
    expires_at: float
    query_fingerprint: str
    evidence_fingerprint: str
    index_generation: int
    index_fingerprint: str
    analysis_timestamp: str
    detail_level: str
    data_base: dict[str, Any]
    findings: tuple[dict[str, Any], ...]
    evidence_by_id: dict[str, dict[str, Any]]
    warnings: tuple[str, ...]
    metadata: dict[str, Any]
    source_partial: bool
    # HAMCP-267: the visible diagnostic partition the page was built from.
    diagnostic_fingerprint: str = ""


class _IntegritySnapshotStore:
    def __init__(self):
        self._values: OrderedDict[str, _IntegritySnapshot] = OrderedDict()

    def put(self, value: _IntegritySnapshot) -> str:
        self._purge()
        snapshot_id = uuid.uuid4().hex
        self._values[snapshot_id] = value
        while len(self._values) > MAX_PAGINATION_SNAPSHOTS:
            self._values.popitem(last=False)
        return snapshot_id

    def get(self, snapshot_id: str) -> tuple[_IntegritySnapshot | None, str | None]:
        value = self._values.get(snapshot_id)
        if value is None:
            self._purge()
            return None, "snapshot_unavailable"
        if value.expires_at <= time.monotonic():
            self._values.pop(snapshot_id, None)
            self._purge()
            return None, "snapshot_expired"
        self._values.move_to_end(snapshot_id)
        self._purge()
        return value, None

    def remove(self, snapshot_id: str) -> None:
        self._values.pop(snapshot_id, None)

    def _purge(self) -> None:
        now = time.monotonic()
        for key in [
            key for key, value in self._values.items() if value.expires_at <= now
        ]:
            self._values.pop(key, None)


class ConfigurationIntegrityAnalysisService:
    def __init__(
        self,
        provider,
        *,
        timeout_seconds: float = 60.0,
        clock=None,
        cursor_key: bytes | None = None,
    ):
        self.provider = provider
        self.timeout_seconds = max(1.0, min(float(timeout_seconds), 120.0))
        self.clock = clock or _utc_now
        self.cursor_key = cursor_key or secrets.token_bytes(32)
        self.pagination_snapshots = _IntegritySnapshotStore()

    async def analyze(
        self,
        *,
        source_types: list[str] | None = None,
        finding_types: list[str] | None = None,
        include_orphan_candidates: bool = True,
        detail_level: str = "standard",
        limit: int = 20,
        cursor: str = "",
        refresh_index: bool = False,
        page_fits: Callable[[IntegrityAnalysisOutput], bool] | None = None,
        severities: list[str] | None = None,
        counts_only: bool = False,
        group_by: str = "",
        page_budget_chars: int | None = None,
    ) -> IntegrityAnalysisOutput:
        """``page_budget_chars`` is the compact size ``page_fits`` accepts
        once the wrapper's own fields are taken off (HAMCP-748). It only
        guides the page search; ``page_fits`` stays the authority."""
        started = time.perf_counter()
        METRICS.record_integrity_analysis_request()
        try:
            validated = _validate_inputs(
                source_types=source_types,
                finding_types=finding_types,
                include_orphan_candidates=include_orphan_candidates,
                detail_level=detail_level,
                limit=limit,
                cursor=cursor,
                refresh_index=refresh_index,
                severities=severities,
                counts_only=counts_only,
                group_by=group_by,
            )
        except InvalidRequestError:
            if cursor:
                METRICS.record_integrity_cursor_continuation()
                METRICS.record_integrity_cursor_event("invalid_cursor")
            else:
                METRICS.record_integrity_analysis_failure("request_validation")
            raise

        query_fingerprint = _query_fingerprint(
            validated["source_types"],
            validated["finding_types"],
            validated["include_orphan_candidates"],
            validated["detail_level"],
            validated["severities"],
        )
        if cursor:
            return self._continue_snapshot(
                cursor=cursor,
                query_fingerprint=query_fingerprint,
                limit=validated["limit"],
                started=started,
                page_fits=page_fits,
                page_budget_chars=page_budget_chars,
            )

        counts_only = validated.pop("counts_only")
        group_by = validated.pop("group_by")
        analysis_timestamp = _analysis_timestamp(self.clock)
        try:
            result = await asyncio.wait_for(
                self.provider.fetch(
                    EvidenceRequest(
                        capability=(
                            ProviderCapability.CONFIGURATION_INTEGRITY_ANALYSIS
                        ),
                        query={
                            **validated,
                            "analysis_timestamp": analysis_timestamp,
                        },
                        max_evidence=MAX_PAGE_LIMIT,
                        detail_level=_provider_detail_level(
                            validated["detail_level"]
                        ),
                    )
                ),
                timeout=self.timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            METRICS.record_provider_result("engineering", "failed", dispatched=True)
            METRICS.record_integrity_analysis_failure("provider_timeout")
            raise GovernanceError(ErrorCode.PROVIDER_TIMEOUT) from exc
        except GovernanceError as exc:
            METRICS.record_provider_result("engineering", "failed", dispatched=True)
            METRICS.record_integrity_analysis_failure(exc.code.value)
            raise

        if not result.succeeded or not isinstance(
            result.data, IntegrityEvidenceBundle
        ):
            METRICS.record_provider_result(
                result.provider_id, result.completeness.value, dispatched=True
            )
            category = (
                result.failure.category.value
                if result.failure
                else "provider_error"
            )
            METRICS.record_integrity_analysis_failure(category)
            code = (
                ErrorCode.PROVIDER_TIMEOUT
                if result.failure
                and result.failure.category == ProviderFailureCategory.TIMEOUT
                else ErrorCode.ANALYSIS_UNAVAILABLE
            )
            raise GovernanceError(code)

        bundle = result.data
        METRICS.record_provider_result(
            result.provider_id, result.completeness.value, dispatched=True
        )
        try:
            findings, evidence_by_model, rule_warnings = classify_integrity(
                bundle,
                finding_types=validated["finding_types"],
                include_orphan_candidates=validated[
                    "include_orphan_candidates"
                ],
            )
        except Exception as exc:
            METRICS.record_integrity_analysis_failure("internal_server_error")
            raise GovernanceError(ErrorCode.INTERNAL_SERVER_ERROR) from exc

        # HAMCP-473: filter before the whole-analysis cap, so a client can
        # walk every finding of one severity even when the total exceeds it.
        # Findings the filter hides still need review: the assessment is
        # taken before the filter and the exclusion is disclosed. The
        # disclosure reconciles: finding_count, excluded_finding_count and
        # truncated_selected_count add up to the classified total.
        severity_filter = None
        if set(validated["severities"]) != set(SEVERITIES):
            selected = [
                item for item in findings if item.severity in validated["severities"]
            ]
            excluded_counts = Counter(
                item.severity
                for item in findings
                if item.severity not in validated["severities"]
            )
            severity_filter = {
                "severities": list(validated["severities"]),
                "excluded_finding_count": len(findings) - len(selected),
                "excluded_by_severity": {
                    severity: excluded_counts.get(severity, 0)
                    for severity in SEVERITIES
                    if severity not in validated["severities"]
                },
                "truncated_selected_count": max(
                    0, len(selected) - MAX_ANALYSIS_FINDINGS
                ),
                "assessment_includes_excluded_findings": True,
            }
            excluded_findings = len(findings) > len(selected)
            findings = selected
        else:
            excluded_findings = False

        analysis_truncated = len(findings) > MAX_ANALYSIS_FINDINGS
        if analysis_truncated:
            findings = findings[:MAX_ANALYSIS_FINDINGS]

        severity_counts = Counter(item.severity for item in findings)
        type_counts = Counter(item.finding_type for item in findings)
        source_counts = Counter(
            item.source_type for item in findings if item.source_type
        )
        unique_sources = {
            (item.source_type, item.source_id)
            for item in findings
            if item.source_type and item.source_id
        }
        unique_targets = {
            item.target_entity_id for item in findings if item.target_entity_id
        }
        orphan_count = type_counts.get("orphan_registry_candidate", 0)
        in_scope_dynamic_count = len(bundle.dynamic_references)
        unresolved_count = type_counts.get("unresolved_dynamic_reference", 0)
        manual_review_required = (
            bool(findings) or excluded_findings or in_scope_dynamic_count > 0
        )
        coverage = [item.public() for item in bundle.coverage]
        source_failures = sum(
            item.failed_items
            for item in bundle.coverage
            if item.required_for_assessment and not item.assessment_complete
        )
        coverage_incomplete = bundle.source_partial or analysis_truncated
        assessment = (
            "review_required"
            if manual_review_required
            else "assessment_incomplete"
            if coverage_incomplete
            else "no_confirmed_integrity_findings"
        )
        effective_limit, clamp_reason = _effective_limit(
            validated["limit"], validated["detail_level"]
        )
        # HAMCP-748 (ruling E1a): counts_only answers with the whole-analysis
        # totals and no rows, so it never needs a cursor or a snapshot.
        page = [] if counts_only else findings[:effective_limit]
        has_more = not counts_only and len(page) < len(findings)
        if analysis_truncated:
            METRICS.record_integrity_truncation()
        source_partial = coverage_incomplete or analysis_truncated
        partial = source_partial or has_more
        compact = validated["detail_level"] == COMPACT_DETAIL_LEVEL
        include_evidence = validated["detail_level"] not in {
            "summary",
            COMPACT_DETAIL_LEVEL,
        }
        page_reference_ids = {
            reference for item in page for reference in item.evidence_references
        }
        public_evidence = [] if compact else [
            evidence_by_model[reference].public(
                detail_level=validated["detail_level"]
            )
            for reference in sorted(page_reference_ids)
            if reference in evidence_by_model
        ][:100]
        warnings = list(
            dict.fromkeys(
                [
                    *result.warnings,
                    *rule_warnings,
                    *[
                        warning
                        for item in bundle.coverage
                        for warning in item.warnings
                    ],
                ]
            )
        )[:20]
        if analysis_truncated:
            warnings.append(
                "The bounded whole-analysis finding cap was reached; assessment is incomplete."
            )
        bounded = bundle.bounded_sources or EMPTY_BOUNDED_SOURCES
        warnings.extend(screening_warnings(bounded, bundle.screened_text_count))
        snapshot_warnings = tuple(warnings)
        if has_more:
            warnings.append(
                "Findings were paginated; continue with the returned cursor."
            )
        if counts_only:
            pagination = {
                "mode": "counts_only",
                "returned": 0,
                "total": len(findings),
                "has_more": False,
                "next_cursor": None,
                "how_to_walk": dict(COUNTS_ONLY_WALK) if findings else None,
            }
        else:
            pagination = {
                "requested_limit": validated["limit"],
                "effective_limit": effective_limit,
                "maximum_limit": MAX_PAGE_LIMIT,
                "effective_payload_cap": DETAIL_RESULT_CAPS[
                    validated["detail_level"]
                ],
                "clamped": effective_limit != validated["limit"],
                "clamp_reason": clamp_reason,
                "returned": len(page),
                "total": len(findings),
                "has_more": has_more,
                "next_cursor": None,
                "how_to_walk": _walk_guidance(
                    has_more, validated["detail_level"]
                ),
            }

        data = {
            "analysis_timestamp": analysis_timestamp,
            "final_assessment": assessment,
            **({"severity_filter": severity_filter} if severity_filter else {}),
            "result_status": "partial" if partial else "success",
            "finding_count": len(findings),
            "findings_by_severity": {
                severity: severity_counts.get(severity, 0)
                for severity in SEVERITIES
            },
            "findings_by_type": {
                finding_type: type_counts.get(finding_type, 0)
                for finding_type in FINDING_TYPES
            },
            "findings_by_source_type": dict(sorted(source_counts.items())),
            "unique_source_object_count": len(unique_sources),
            "unique_target_entity_count": len(unique_targets),
            "unique_orphan_candidate_count": orphan_count,
            "unresolved_dynamic_reference_count": in_scope_dynamic_count,
            "manual_review_required": manual_review_required,
            "findings": [
                _public_finding(item, include_evidence, compact) for item in page
            ],
            "evidence_references": public_evidence,
            **({"compact_row_defaults": dict(COMPACT_ROW_DEFAULTS)} if compact else {}),
            "source_coverage_matrix": coverage,
            # HAMCP-579: what the service-name check did and did not cover.
            "service_name_check": bundle.service_check,
            **bounded.public(),
            "dynamic_reference_summary": {
                "unresolved_in_requested_scope_count": in_scope_dynamic_count,
                "reported_finding_count": unresolved_count,
                "outside_requested_scope_count": (
                    bundle.dynamic_outside_requested_scope_count
                ),
                "manual_review_required": in_scope_dynamic_count > 0,
                **(
                    {"review_items_omitted": True}
                    if compact
                    else {"review_items": _dynamic_review_items(bundle)}
                ),
                "target_entity_ids_inferred": False,
            },
            "counter_semantics": {
                "finding_count": (
                    "selected_severity_findings_within_whole_bounded_analysis"
                    if severity_filter
                    else "whole_bounded_analysis_findings"
                ),
                **(
                    {"findings_by_severity": "selected_severities_only"}
                    if severity_filter
                    else {}
                ),
                "unique_source_object_count": "unique_source_type_and_source_id_pairs_with_findings",
                "unique_target_entity_count": "unique_confirmed_target_ids_across_reference_and_candidate_findings",
                "unique_orphan_candidate_count": "registry_candidates_only",
                # HAMCP-491: the raw in-scope count, taken before any
                # severities filter and before equal references coalesce.
                "unresolved_dynamic_reference_count": "in_scope_dynamic_references_before_severity_filter",
                "pagination_changes_whole_analysis_totals": False,
            },
            "pagination": pagination,
            "index_and_cache_provenance": {
                "index_fingerprint": str(bundle.index.get("fingerprint") or ""),
                "index_generation": bundle.index.get("generation"),
                "index_built_at": bundle.index.get("built_at"),
                "index_cache_hit": bool(bundle.index.get("cache_hit")),
                "index_refreshed": bool(bundle.index.get("refreshed")),
                "dependency_index_lookup_duration_ms": bundle.index.get(
                    "lookup_duration_ms", 0.0
                ),
                "current_index_build_duration_ms": bundle.index.get(
                    "current_index_build_duration_ms", 0.0
                ),
                "original_index_build_duration_ms": bundle.index.get(
                    "original_build_duration_ms", 0.0
                ),
                "pagination_snapshot_ttl_seconds": int(
                    PAGINATION_SNAPSHOT_TTL_SECONDS
                ),
                "pagination_snapshot_is_result_cache": False,
                "general_result_cache_supported": False,
            },
            "timing_details": _timing_details(started, bundle=bundle),
            "explicit_limitations": _limitations(),
        }
        metadata = {
            "routing": {
                "lifecycle_status": "beta_native",
                "classification": "engineering_native",
                "provider": "engineering",
                "policy": "global_configuration_integrity_read",
                "access": "read",
                "fallback_occurred": False,
                "standard_ha_mcp_coverage": "unavailable",
            },
            "source_coverage": coverage,
        }

        all_findings_public = tuple(
            _public_finding(item, include_evidence, compact) for item in findings
        )
        all_evidence = {} if compact else {
            reference_id: item.public(detail_level=validated["detail_level"])
            for reference_id, item in evidence_by_model.items()
        }
        output = IntegrityAnalysisOutput(
            data=data, warnings=warnings, metadata=metadata, partial=partial
        )
        if counts_only:
            output = self._fit_counts(
                output,
                findings=findings,
                group_by=group_by,
                detail_level=validated["detail_level"],
                page_fits=page_fits,
                page_budget_chars=page_budget_chars,
            )
        # The public wrapper checks the actual serialized envelope. A page that
        # would otherwise be final also needs a snapshot if its output is too big.
        elif has_more or (page_fits is not None and not page_fits(output)):
            data_base = copy.deepcopy(data)
            for key in ("findings", "evidence_references", "pagination", "timing_details"):
                data_base.pop(key, None)
            evidence_fingerprint = bundle.evidence_fingerprint()
            index_generation = int(bundle.index.get("generation", 0))
            index_fingerprint = str(bundle.index.get("fingerprint") or "")
            active_index = _active_index_identity(self.provider)
            diagnostic_fingerprint = str(
                getattr(bundle, "diagnostic_fingerprint", "") or ""
            )
            if (
                not active_index
                or not active_index.get("valid")
                or int(active_index.get("generation", 0)) != index_generation
                or str(active_index.get("fingerprint") or "")
                != index_fingerprint
                or _active_diagnostic_identity(self.provider)
                != diagnostic_fingerprint
            ):
                METRICS.record_integrity_analysis_failure(
                    "index_changed_before_snapshot_commit"
                )
                raise GovernanceError(
                    ErrorCode.ANALYSIS_UNAVAILABLE,
                    details=_details(
                        "cursor", "index_changed_before_snapshot_commit"
                    ),
                )
            snapshot = _IntegritySnapshot(
                expires_at=time.monotonic()
                + PAGINATION_SNAPSHOT_TTL_SECONDS,
                query_fingerprint=query_fingerprint,
                evidence_fingerprint=evidence_fingerprint,
                index_generation=index_generation,
                index_fingerprint=index_fingerprint,
                analysis_timestamp=analysis_timestamp,
                detail_level=validated["detail_level"],
                data_base=data_base,
                findings=all_findings_public,
                evidence_by_id=all_evidence,
                warnings=snapshot_warnings,
                metadata=copy.deepcopy(metadata),
                source_partial=source_partial,
                diagnostic_fingerprint=diagnostic_fingerprint,
            )
            snapshot_id = self.pagination_snapshots.put(snapshot)
            data["pagination"]["next_cursor"] = self._encode_cursor(
                snapshot_id=snapshot_id,
                query_fingerprint=query_fingerprint,
                evidence_fingerprint=evidence_fingerprint,
                analysis_timestamp=analysis_timestamp,
                index_generation=index_generation,
                index_fingerprint=index_fingerprint,
                offset=len(page),
            )
            # HAMCP-748 (LOAD): a full page the estimate already puts over
            # the budget is not rendered; the page search starts instead.
            if page_fits is not None and (
                (
                    page_budget_chars is not None
                    and _output_chars(output) > page_budget_chars
                )
                or not page_fits(output)
            ):
                output = self._snapshot_page(
                    snapshot=snapshot,
                    snapshot_id=snapshot_id,
                    offset=0,
                    limit=validated["limit"],
                    started=started,
                    page_fits=page_fits,
                    timing_details=data["timing_details"],
                    page_budget_chars=page_budget_chars,
                )
                partial = output.partial

        METRICS.record_integrity_analysis_terminal(
            partial=partial,
            severity_counts=severity_counts,
            type_counts=type_counts,
            source_counts=source_counts,
            finding_count=len(findings),
            unique_source_object_count=len(unique_sources),
            unique_target_entity_count=len(unique_targets),
            orphan_candidate_count=orphan_count,
            unresolved_dynamic_reference_count=in_scope_dynamic_count,
            manual_review_required=manual_review_required,
            source_failures=source_failures,
            index_cache_hit=bool(bundle.index.get("cache_hit")),
            analysis_timestamp=analysis_timestamp,
        )
        _set_audit_summary(
            assessment=assessment,
            finding_count=len(findings),
            unique_source_object_count=len(unique_sources),
            unique_target_entity_count=len(unique_targets),
            orphan_candidate_count=orphan_count,
            unresolved_dynamic_reference_count=in_scope_dynamic_count,
            coverage_complete=bundle.required_coverage_complete,
        )
        return output

    def _continue_snapshot(
        self,
        *,
        cursor: str,
        query_fingerprint: str,
        limit: int,
        started: float,
        page_fits: Callable[[IntegrityAnalysisOutput], bool] | None = None,
        page_budget_chars: int | None = None,
    ) -> IntegrityAnalysisOutput:
        METRICS.record_integrity_cursor_continuation()
        try:
            payload = self._decode_cursor(cursor)
        except GovernanceError as exc:
            METRICS.record_integrity_cursor_event(exc.code.value)
            raise
        snapshot, snapshot_error = self.pagination_snapshots.get(
            str(payload["snapshot_id"])
        )
        if snapshot is None:
            METRICS.record_integrity_cursor_event("stale_cursor")
            raise GovernanceError(
                ErrorCode.STALE_CURSOR,
                details=_details(
                    "cursor", snapshot_error or "snapshot_unavailable"
                ),
            )
        if (
            payload.get("query_fingerprint") != query_fingerprint
            or snapshot.query_fingerprint != query_fingerprint
            or payload.get("evidence_fingerprint")
            != snapshot.evidence_fingerprint
            or payload.get("analysis_timestamp") != snapshot.analysis_timestamp
            or int(payload.get("index_generation", 0))
            != snapshot.index_generation
            or payload.get("index_fingerprint") != snapshot.index_fingerprint
        ):
            METRICS.record_integrity_cursor_event("stale_cursor")
            raise GovernanceError(
                ErrorCode.STALE_CURSOR,
                details=_details("cursor", "query_or_snapshot_binding_changed"),
            )
        active_index = _active_index_identity(self.provider)
        if (
            not active_index
            or not active_index.get("valid")
            or int(active_index.get("generation", 0))
            != snapshot.index_generation
            or str(active_index.get("fingerprint") or "")
            != snapshot.index_fingerprint
        ):
            METRICS.record_integrity_cursor_event("stale_cursor")
            raise GovernanceError(
                ErrorCode.STALE_CURSOR,
                details=_details(
                    "cursor", "active_index_replaced_or_invalidated"
                ),
            )
        # HAMCP-267: dashboard authority and scene/group membership can
        # change without an index rebuild.
        if _active_diagnostic_identity(self.provider) != snapshot.diagnostic_fingerprint:
            METRICS.record_integrity_cursor_event("stale_cursor")
            raise GovernanceError(
                ErrorCode.STALE_CURSOR,
                details=_details("cursor", "diagnostic_evidence_changed"),
            )
        offset = int(payload["offset"])
        if offset < 0 or offset > len(snapshot.findings):
            METRICS.record_integrity_cursor_event("invalid_cursor")
            raise GovernanceError(
                ErrorCode.INVALID_CURSOR,
                details=_details("cursor", "offset_out_of_range"),
            )
        return self._snapshot_page(
            snapshot=snapshot,
            snapshot_id=str(payload["snapshot_id"]),
            offset=offset,
            limit=limit,
            started=started,
            page_fits=page_fits,
            continuation=True,
            page_budget_chars=page_budget_chars,
        )

    def _snapshot_page(
        self,
        *,
        snapshot: _IntegritySnapshot,
        snapshot_id: str,
        offset: int,
        limit: int,
        started: float,
        page_fits: Callable[[IntegrityAnalysisOutput], bool] | None,
        timing_details: dict[str, Any] | None = None,
        continuation: bool = False,
        page_budget_chars: int | None = None,
    ) -> IntegrityAnalysisOutput:
        """Advance only by findings delivered in a complete bounded envelope.

        HAMCP-473: when the requested page does not fit the response limit,
        search for the largest page that does, so a page holds as many
        findings as the limit allows. HAMCP-492: ``clamp_reason`` names the
        bound that rejected the smallest failing size: ``compact_page_budget``
        for the ``OVER_COMPACT_PAGE_BUDGET`` verdict, else
        ``response_size_limit``. HAMCP-748: the search starts from an estimate
        taken from the rows' compact sizes (see ``_largest_fitting``).
        """
        effective_limit, clamp_reason = _effective_limit(
            limit, snapshot.detail_level
        )
        maximum = min(effective_limit, len(snapshot.findings) - offset)
        predicted = _predicted_rejection(snapshot.detail_level)

        def build(size: int, reason: str | None) -> IntegrityAnalysisOutput:
            # A page shorter than the full size was cut by a bound: it shows
            # its own size as the effective limit and that bound's reason.
            shown_limit = effective_limit if size >= maximum else size
            shown_reason = clamp_reason if size >= maximum else reason
            page = snapshot.findings[offset : offset + size]
            references = {
                reference
                for item in page
                for reference in item.get("evidence_references", ())
            }
            evidence = [
                snapshot.evidence_by_id[reference]
                for reference in sorted(references)
                if reference in snapshot.evidence_by_id
            ][:100]
            next_offset = offset + len(page)
            has_more = next_offset < len(snapshot.findings)
            next_cursor = (
                self._encode_cursor(
                    snapshot_id=snapshot_id,
                    query_fingerprint=snapshot.query_fingerprint,
                    evidence_fingerprint=snapshot.evidence_fingerprint,
                    analysis_timestamp=snapshot.analysis_timestamp,
                    index_generation=snapshot.index_generation,
                    index_fingerprint=snapshot.index_fingerprint,
                    offset=next_offset,
                )
                if has_more
                else None
            )
            partial = snapshot.source_partial or has_more
            warnings = list(snapshot.warnings)
            if has_more:
                warnings.append(
                    "Findings were paginated; continue with the returned cursor."
                )
            if continuation:
                # HAMCP-648, HAMCP-748 (E1d): rows, cursor and totals only.
                data = {
                    key: copy.deepcopy(snapshot.data_base[key])
                    for key in CONTINUATION_KEYS
                    if key in snapshot.data_base
                }
            else:
                data = copy.deepcopy(snapshot.data_base)
            data.update(
                {
                    "result_status": "partial" if partial else "success",
                    "findings": list(page),
                    "evidence_references": evidence,
                    "pagination": {
                        "requested_limit": limit,
                        "effective_limit": shown_limit,
                        "maximum_limit": MAX_PAGE_LIMIT,
                        "effective_payload_cap": DETAIL_RESULT_CAPS[
                            snapshot.detail_level
                        ],
                        "clamped": limit != shown_limit,
                        "clamp_reason": shown_reason,
                        "returned": len(page),
                        "total": len(snapshot.findings),
                        "has_more": has_more,
                        "next_cursor": next_cursor,
                        "how_to_walk": _walk_guidance(
                            has_more, snapshot.detail_level
                        ),
                        "source": "bounded_sanitized_pagination_snapshot",
                    },
                }
            )
            if continuation:
                data["envelope"] = "continuation"
                warnings.append(CONTINUATION_WARNING)
                page_metadata = {
                    "routing": copy.deepcopy(snapshot.metadata.get("routing", {}))
                }
            else:
                data["timing_details"] = timing_details or _timing_details(
                    started, bundle=None
                )
                page_metadata = copy.deepcopy(snapshot.metadata)
            return IntegrityAnalysisOutput(
                data=data,
                warnings=warnings,
                metadata=page_metadata,
                partial=partial,
            )

        def final(output: IntegrityAnalysisOutput) -> IntegrityAnalysisOutput:
            # Retire the snapshot only once its final page has been accepted.
            if not output.data["pagination"]["has_more"]:
                self.pagination_snapshots.remove(snapshot_id)
            return output

        if page_fits is None or maximum <= 0:
            output = build(max(maximum, 0), clamp_reason)
            if page_fits is not None and not page_fits(output):
                raise _no_complete_page()
            return final(output)

        rendered: dict[int, tuple[IntegrityAnalysisOutput, str | None]] = {}
        failure: list[str] = []

        def probe(size: int) -> Any:
            reason = failure[-1] if failure else predicted
            output = build(size, reason)
            # One probe per size; its verdict says which bound rejected it.
            verdict = page_fits(output)
            if verdict:
                rendered[size] = (output, reason)
            else:
                failure.append(_rejection_reason(verdict))
            return verdict

        estimate = None
        if page_budget_chars is not None:
            empty = build(0, predicted)
            costs, seen = [], set()
            for item in snapshot.findings[offset : offset + maximum]:
                cost = _compact_chars(item)
                for reference in item.get("evidence_references", ()):
                    if reference in snapshot.evidence_by_id and reference not in seen:
                        seen.add(reference)
                        cost += _compact_chars(snapshot.evidence_by_id[reference]) + 1
                costs.append(cost)
            estimate = _fit_estimate(page_budget_chars, _output_chars(empty), costs)
        size, verdict = _largest_fitting(maximum, estimate, probe)
        if size == 0:
            # Do not loop or recollect when even one complete finding and its
            # disclosures cannot fit a custom response budget.
            raise _no_complete_page()
        output, reason = rendered[size]
        expected = clamp_reason if verdict is None else _rejection_reason(verdict)
        if size < maximum and reason != expected:
            # Rendered before the cutting bound was known: render it once more
            # with the real reason, so the wrapper's last accepted rendering
            # is the page returned.
            output = build(size, expected)
            if not page_fits(output):
                raise _no_complete_page()
        return final(output)

    def _fit_counts(
        self,
        output: IntegrityAnalysisOutput,
        *,
        findings,
        group_by: str,
        detail_level: str,
        page_fits: Callable[[IntegrityAnalysisOutput], bool] | None,
        page_budget_chars: int | None,
    ) -> IntegrityAnalysisOutput:
        """HAMCP-748 (ruling E1a): totals, and at most 100 groups that fit."""

        if not group_by:
            return output
        groups, ungrouped = _count_groups(findings, group_by)
        maximum = min(len(groups), MAX_COUNT_GROUPS)
        predicted = _predicted_rejection(detail_level)

        def build(size: int, reason: str | None) -> IntegrityAnalysisOutput:
            data = dict(output.data)
            data["groups"] = {
                "group_by": group_by,
                f"by_{group_by}": groups[:size],
                "total_groups": len(groups),
                "returned_groups": size,
                "omitted_groups": len(groups) - size,
                "maximum_groups": MAX_COUNT_GROUPS,
                "clamped": size < len(groups),
                "clamp_reason": (
                    None
                    if size >= len(groups)
                    else "maximum_group_limit"
                    if size >= maximum
                    else reason
                ),
                "ungrouped_finding_count": ungrouped,
            }
            return IntegrityAnalysisOutput(
                data=data,
                warnings=output.warnings,
                metadata=output.metadata,
                partial=output.partial,
            )

        if page_fits is None:
            return build(maximum, None)
        rendered: dict[int, tuple[IntegrityAnalysisOutput, str]] = {}
        failure: list[str] = []

        def probe(size: int) -> Any:
            reason = failure[-1] if failure else predicted
            candidate = build(size, reason)
            verdict = page_fits(candidate)
            if verdict:
                rendered[size] = (candidate, reason)
            else:
                failure.append(_rejection_reason(verdict))
            return verdict

        estimate = None
        if page_budget_chars is not None:
            estimate = _fit_estimate(
                page_budget_chars,
                _output_chars(build(0, predicted)),
                [_compact_chars(group) for group in groups[:maximum]],
            )
        size, verdict = (
            _largest_fitting(maximum, estimate, probe) if maximum else (0, None)
        )
        if size == 0:
            # Totals alone must still fit; no group is better than no answer.
            candidate = build(
                0, predicted if verdict is None else _rejection_reason(verdict)
            )
            if not page_fits(candidate):
                raise _no_complete_page()
            return candidate
        candidate, reason = rendered[size]
        expected = None if verdict is None else _rejection_reason(verdict)
        if size < maximum and reason != expected:
            candidate = build(size, expected)
            if not page_fits(candidate):
                raise _no_complete_page()
        return candidate

    def _encode_cursor(self, **values) -> str:
        payload = json.dumps(
            {
                "snapshot_id": str(values["snapshot_id"]),
                "query_fingerprint": str(values["query_fingerprint"]),
                "evidence_fingerprint": str(values["evidence_fingerprint"]),
                "analysis_timestamp": str(values["analysis_timestamp"]),
                "index_generation": int(values["index_generation"]),
                "index_fingerprint": str(values["index_fingerprint"]),
                "offset": int(values["offset"]),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        signature = hmac.new(self.cursor_key, payload, hashlib.sha256).digest()
        return (
            base64.urlsafe_b64encode(payload).decode().rstrip("=")
            + "."
            + base64.urlsafe_b64encode(signature).decode().rstrip("=")
        )

    def _decode_cursor(self, cursor: str) -> dict[str, Any]:
        try:
            payload_part, signature_part = cursor.split(".", 1)
            payload = base64.urlsafe_b64decode(
                payload_part + "=" * (-len(payload_part) % 4)
            )
            signature = base64.urlsafe_b64decode(
                signature_part + "=" * (-len(signature_part) % 4)
            )
            if (
                base64.urlsafe_b64encode(payload).decode().rstrip("=") != payload_part
                or base64.urlsafe_b64encode(signature).decode().rstrip("=") != signature_part
            ):
                raise ValueError("cursor encoding is not canonical")
            expected = hmac.new(
                self.cursor_key, payload, hashlib.sha256
            ).digest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError("cursor signature mismatch")
            value = json.loads(payload.decode("utf-8"))
            required = {
                "snapshot_id",
                "query_fingerprint",
                "evidence_fingerprint",
                "analysis_timestamp",
                "index_generation",
                "index_fingerprint",
                "offset",
            }
            if not isinstance(value, dict) or not required.issubset(value):
                raise ValueError("cursor fields are missing")
            value["offset"] = int(value["offset"])
            return value
        except Exception as exc:
            raise GovernanceError(
                ErrorCode.INVALID_CURSOR,
                details=_details("cursor", "integrity_or_format_invalid"),
            ) from exc


def _validate_inputs(**values) -> dict[str, Any]:
    operation = "configuration_integrity_analysis"
    raw_sources = values.get("source_types")
    source_types = _validate_enum_array(
        "source_types", raw_sources, SOURCE_TYPES, operation
    )
    raw_findings = values.get("finding_types")
    finding_types = _validate_enum_array(
        "finding_types", raw_findings, FINDING_TYPES, operation
    )
    if not isinstance(values.get("include_orphan_candidates"), bool):
        raise InvalidRequestError(
            details=_details(
                "include_orphan_candidates", "boolean_required"
            )
        )
    detail_level = values.get("detail_level")
    if detail_level not in {item.value for item in DetailLevel} | {
        COMPACT_DETAIL_LEVEL
    }:
        raise InvalidRequestError(
            details={
                **_details("detail_level", "unsupported_value"),
                "value": str(detail_level)[:64],
            }
        )
    try:
        limit = int(values.get("limit"))
    except (TypeError, ValueError) as exc:
        raise InvalidRequestError(
            details=_details("limit", "integer_required")
        ) from exc
    if not 1 <= limit <= MAX_PAGE_LIMIT:
        raise InvalidRequestError(
            details={
                **_details("limit", "range_1_to_100"),
                "value": limit,
            }
        )
    cursor = values.get("cursor")
    if not isinstance(cursor, str):
        raise InvalidRequestError(
            details=_details("cursor", "opaque_string_required")
        )
    if cursor and bool(values.get("refresh_index")):
        raise InvalidRequestError(
            details=_details(
                "refresh_index", "first_page_only_when_cursor_absent"
            )
        )
    severities = _validate_enum_array(
        "severities", values.get("severities"), SEVERITIES, operation
    )
    # HAMCP-748: counts_only is a first-page question; group_by refines it.
    counts_only = values.get("counts_only", False)
    if not isinstance(counts_only, bool):
        raise InvalidRequestError(
            details=_details("counts_only", "boolean_required")
        )
    group_by = values.get("group_by", "")
    if group_by != "" and group_by not in GROUP_BY_VALUES:
        raise InvalidRequestError(
            details={
                **_details("group_by", "unsupported_value"),
                "value": str(group_by)[:64],
            }
        )
    if group_by and not counts_only:
        raise InvalidRequestError(
            details=_details("group_by", "counts_only_required")
        )
    if counts_only and cursor:
        raise InvalidRequestError(
            details=_details("counts_only", "first_page_only_when_cursor_absent")
        )
    return {
        "source_types": source_types,
        "finding_types": finding_types,
        "severities": severities,
        "include_orphan_candidates": values["include_orphan_candidates"],
        "detail_level": detail_level,
        "limit": limit,
        "cursor": cursor,
        "refresh_index": bool(values.get("refresh_index")),
        "counts_only": counts_only,
        "group_by": group_by,
    }


def _validate_enum_array(field, value, supported, operation):
    if value is None or value == []:
        return list(supported)
    if not isinstance(value, (list, tuple)):
        raise InvalidRequestError(
            details={"field": field, "reason": "array_required", "operation": operation}
        )
    if len(value) > len(supported):
        raise InvalidRequestError(
            details={
                "field": field,
                "reason": "too_many_values",
                "operation": operation,
            }
        )
    for item in value:
        if not isinstance(item, str) or item not in supported:
            raise InvalidRequestError(
                details={
                    "field": field,
                    "reason": "unsupported_value",
                    "value": str(item)[:64],
                    "operation": operation,
                }
            )
    return list(dict.fromkeys(value))


def _details(field: str, reason: str) -> dict[str, str]:
    return {
        "field": field,
        "reason": reason,
        "operation": "configuration_integrity_analysis",
    }


def _query_fingerprint(*parts) -> str:
    return hashlib.sha256(
        json.dumps(
            parts, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
    ).hexdigest()


def _provider_detail_level(detail_level: str) -> DetailLevel:
    """Compact pages need no more provider evidence than summary pages."""

    if detail_level == COMPACT_DETAIL_LEVEL:
        return DetailLevel.SUMMARY
    return DetailLevel(detail_level)


def _public_finding(item, include_evidence: bool, compact: bool) -> dict[str, Any]:
    value = item.public(include_evidence=include_evidence)
    if not compact:
        return value
    value = {
        key: value[key]
        for key in COMPACT_FINDING_KEYS
        if key in value
        and not (
            key in COMPACT_ROW_DEFAULTS and value[key] == COMPACT_ROW_DEFAULTS[key]
        )
    }
    paths = value.get("configuration_paths")
    if paths and len(paths) > COMPACT_CONFIGURATION_PATHS:
        # The count is taken before the compact slice, so a client can tell
        # when a standard read would return more paths. HAMCP-748: it is
        # present only when the slice cut paths.
        value["configuration_path_count"] = len(paths)
        value["configuration_paths"] = paths[:COMPACT_CONFIGURATION_PATHS]
    return value


def _no_complete_page() -> GovernanceError:
    return GovernanceError(
        ErrorCode.ANALYSIS_UNAVAILABLE,
        details=_details("response_limit", "complete_page_exceeds_response_budget"),
    )


def _compact_chars(value: Any) -> int:
    """The length of ``value`` in the compact form the wrapper's bound applies to."""

    return len(json.dumps(value, separators=(",", ":"), default=str))


def _output_chars(output: IntegrityAnalysisOutput) -> int:
    return _compact_chars(
        {"data": output.data, "warnings": output.warnings, "metadata": output.metadata}
    )


def _largest_fitting(
    maximum: int,
    estimate: int | None,
    probe: Callable[[int], Any],
) -> tuple[int, Any]:
    """HAMCP-748: the largest size in ``1..maximum`` whose probe fits, else 0.

    ``probe(size)`` renders that size once and returns the wrapper's verdict.
    With an ``estimate`` of the largest fit, the first probe is just above
    it and the second settles the boundary, so a page usually costs two
    renders (LOAD rule); a step that doubles from there, then bisection, ends
    the search when the estimate is off. Without one, the full size is tried
    first, then bisection (the HAMCP-473 search). Every accepted probe is
    larger than the one before, so the wrapper's last accepted rendering is
    the returned size. Also returns the verdict at the smallest failing size
    (``None`` when ``maximum`` fit).
    """
    low, high, high_verdict = 0, maximum + 1, None

    def run(size: int) -> bool:
        nonlocal low, high, high_verdict
        verdict = probe(size)
        if verdict:
            low = size
        else:
            high, high_verdict = size, verdict
        return bool(verdict)

    if estimate is None:
        run(maximum)
    else:
        step = 1
        if run(min(max(estimate, 0) + 1, maximum)):
            while high - low > 1 and run(min(low + step, maximum)):
                step *= 2
        else:
            while high - low > 1 and not run(max(high - step, low + 1)):
                step *= 2
    while high - low > 1:
        run((low + high) // 2)
    return low, high_verdict


def _fit_estimate(
    budget: int | None,
    empty_chars: int,
    item_chars: list[int],
) -> int | None:
    """How many items fit ``budget`` after an envelope of ``empty_chars``."""

    if budget is None:
        return None
    used, count = empty_chars, 0
    for size in item_chars:
        used += size + (1 if count else 0)
        if used > budget:
            break
        count += 1
    return count


def _rejection_reason(verdict: Any) -> str:
    return (
        "compact_page_budget"
        if verdict is OVER_COMPACT_PAGE_BUDGET
        else "response_size_limit"
    )


def _predicted_rejection(detail_level: str) -> str:
    """The bound expected to cut a page, named before any probe has failed.

    The wrapper applies the compact budget to compact pages when it is below
    the response limit; a wrong guess costs one more render, never a wrong
    ``clamp_reason`` (the returned page is re-rendered with the real one).
    """
    return (
        "compact_page_budget"
        if detail_level == COMPACT_DETAIL_LEVEL
        else "response_size_limit"
    )


def _count_groups(findings, group_by: str) -> tuple[list[dict[str, Any]], int]:
    """Every group, largest first, and the findings no group can hold."""

    if group_by == "target_entity":
        counts: Counter = Counter()
        sources: dict[str, set] = {}
        for item in findings:
            if not item.target_entity_id:
                continue
            counts[item.target_entity_id] += 1
            if item.source_type and item.source_id:
                sources.setdefault(item.target_entity_id, set()).add(
                    (item.source_type, item.source_id)
                )
        groups = [
            {
                "target_entity_id": target,
                "finding_count": count,
                "source_object_count": len(sources.get(target, ())),
            }
            for target, count in counts.items()
        ]
        groups.sort(key=lambda group: (-group["finding_count"], group["target_entity_id"]))
    else:
        counts = Counter()
        targets: dict[tuple[str, str], set] = {}
        for item in findings:
            if not (item.source_type and item.source_id):
                continue
            key = (item.source_type, item.source_id)
            counts[key] += 1
            if item.target_entity_id:
                targets.setdefault(key, set()).add(item.target_entity_id)
        groups = [
            {
                "source_type": key[0],
                "source_id": key[1],
                "finding_count": count,
                "target_entity_count": len(targets.get(key, ())),
            }
            for key, count in counts.items()
        ]
        groups.sort(
            key=lambda group: (
                -group["finding_count"], group["source_type"], group["source_id"]
            )
        )
    grouped = sum(group["finding_count"] for group in groups)
    return groups, len(findings) - grouped


def _effective_limit(requested: int, detail_level: str) -> tuple[int, str | None]:
    maximum = DETAIL_RESULT_CAPS[detail_level]
    effective = min(max(1, int(requested)), MAX_PAGE_LIMIT, maximum)
    return effective, "detail_level_payload_cap" if requested > maximum else None


def _analysis_timestamp(clock) -> str:
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise GovernanceError(ErrorCode.INTERNAL_SERVER_ERROR)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _active_index_identity(provider) -> dict[str, object] | None:
    reader = getattr(provider, "active_index_identity", None)
    if not callable(reader):
        return None
    try:
        value = reader()
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _active_diagnostic_identity(provider) -> str | None:
    """``""`` for a provider without a diagnostic partition; ``None`` on failure."""

    reader = getattr(provider, "active_diagnostic_identity", None)
    if not callable(reader):
        return ""
    try:
        value = reader()
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _dynamic_review_items(bundle: IntegrityEvidenceBundle) -> list[dict[str, Any]]:
    return [
        {
            "source_type": str(item.get("source_type") or "unknown")[:64],
            "source_id": str(item.get("source_id") or "unknown")[:128],
            **(
                {"source_entity_id": str(item["source_entity_id"])[:128]}
                if item.get("source_entity_id")
                else {}
            ),
            **(
                {"source_name": str(item["source_name"])[:160]}
                if item.get("source_name")
                else {}
            ),
            "configuration_path": str(
                item.get("config_path") or "unknown"
            )[:256],
            "confidence": "limited",
            "manual_review_required": True,
        }
        for item in bundle.dynamic_references[:100]
    ]


def _timing_details(started: float, *, bundle: IntegrityEvidenceBundle | None):
    telemetry = current_telemetry()
    current_ms = round((time.perf_counter() - started) * 1000, 3)
    index = bundle.index if bundle else {}
    return {
        "current_request_wall_clock_ms": current_ms,
        "engineering_analysis_wall_clock_ms": current_ms,
        "dependency_index_cache_lookup_ms": round(
            float(index.get("lookup_duration_ms", 0.0)), 3
        ),
        "current_index_build_duration_ms": round(
            float(index.get("current_index_build_duration_ms", 0.0)), 3
        ),
        "original_index_build_duration_ms": round(
            float(index.get("original_build_duration_ms", 0.0)), 3
        ),
        "evidence_collection_wall_clock_ms": round(
            float(bundle.evidence_collection_duration_ms if bundle else 0.0),
            3,
        ),
        "home_assistant_cumulative_attempt_ms": (
            round(telemetry.ha_duration_ms, 3) if telemetry else 0.0
        ),
        "home_assistant_wall_clock_span_ms": (
            telemetry.ha_wall_clock_span_ms if telemetry else 0.0
        ),
        "home_assistant_request_count": (
            telemetry.ha_request_count if telemetry else 0
        ),
        "maximum_concurrent_home_assistant_requests": (
            telemetry.ha_max_concurrent_requests if telemetry else 0
        ),
        "upstream_attempted": bool(telemetry and telemetry.ha_request_count > 0),
    }


def _limitations() -> list[str]:
    return [
        "No registry candidate is automatically safe to delete.",
        "Registry absence from the state machine is not sufficient proof of obsolescence.",
        "Unsupported or unrequested configuration sources may still consume an entity.",
        "External systems and integrations may reference entity IDs outside inspected Home Assistant configuration.",
        "Entity IDs are checked; service names as service_name_check states; device IDs are not.",
        "Dynamic templates may conceal active use and never produce an invented target entity ID.",
        "User-disabled and integration-disabled entities may be intentionally retained.",
        "Home Assistant may recreate an entity after an integration reload.",
        "Static YAML, packages, and unsupported custom integration configuration are not claimed as inspected.",
        "This operation is read-only and never generates deletion commands or cleanup plans.",
    ]


def _set_audit_summary(**values) -> None:
    telemetry = current_telemetry()
    if telemetry is not None:
        telemetry.audit_context = {
            "assessment": str(values["assessment"])[:64],
            "finding_count": max(0, int(values["finding_count"])),
            "unique_source_object_count": max(
                0, int(values["unique_source_object_count"])
            ),
            "unique_target_entity_count": max(
                0, int(values["unique_target_entity_count"])
            ),
            "orphan_candidate_count": max(
                0, int(values["orphan_candidate_count"])
            ),
            "unresolved_dynamic_reference_count": max(
                0, int(values["unresolved_dynamic_reference_count"])
            ),
            "coverage_complete": bool(values["coverage_complete"]),
        }
