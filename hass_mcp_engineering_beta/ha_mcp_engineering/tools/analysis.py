"""Beta-native entity dependency analysis MCP tool."""

import json
import time
from typing import Annotated, Literal

from mcp.server.fastmcp.tools.base import Tool
from pydantic import Field

from ..dependency import DEPENDENCY_ANALYSIS
from ..impact import CHANGE_IMPACT_ANALYSIS
from ..integrity import CONFIGURATION_INTEGRITY_ANALYSIS
from ..integrity.service import (
    COMPACT_DETAIL_LEVEL,
    COMPACT_PAGE_BUDGET_CHARS,
    OVER_COMPACT_PAGE_BUDGET,
)
from ..incident import INCIDENT_CORRELATION
from ..handoff import HANDOFF_GENERATION
from ..reliability import RELIABILITY_ANALYSIS
from ..reliability.batch import (
    DEFAULT_BATCH_LOOKBACK_HOURS,
    DEFAULT_BATCH_TRACE_LIMIT,
    MAX_BATCH_ITEMS,
    MAX_BATCH_RESPONSE_CHARS,
    MAX_BATCH_TRACE_LIMIT,
    POLICY_ID as BATCH_POLICY_ID,
    RELIABILITY_BATCH,
    validate_raw_batch_arguments,
)
from ..errors import (
    ErrorCode,
    GovernanceError,
    InvalidRequestError,
    client_error_name,
    map_exception,
)
from ..models import FailureResponse, SuccessResponse
from ..models.responses import dump_json_with_truncation
from ..observability import METRICS
from ..request_context import current_request_id, current_telemetry
from ..tool_framework import timing_since
from ..untrusted_text import EnvelopeKeyWithheld, envelope_warning, screen_envelope
from .compatibility import SETTINGS


def _known_secrets(*values) -> tuple[str, ...]:
    """The configured secrets plus a provider's own, for the final screen."""

    found = [getattr(SETTINGS, "access_secret", ""), getattr(SETTINGS, "ha_token", "")]
    for value in values:
        found.extend(getattr(value, name, "") for name in ("secret", "ha_token"))
    return tuple(dict.fromkeys(item for item in found if isinstance(item, str) and item))


def _final_screen(output, *providers):
    """``(data, warnings, metadata, newly withheld)`` through the final-envelope screen.

    HAMCP-226/228 review 1 (H1): the backstop behind the source screens, so a
    field added later cannot return Home Assistant text unscreened. A
    withheld value keeps its record with the marker (the caller reports the
    result partial); a withheld mapping key refuses the response.
    """

    known = _known_secrets(*providers)
    try:
        data, data_hits = screen_envelope(output.data, known)
        warnings, warning_hits = screen_envelope(list(output.warnings), known)
        metadata, metadata_hits = screen_envelope(output.metadata, known)
    except EnvelopeKeyWithheld:
        raise GovernanceError(ErrorCode.ANALYSIS_UNAVAILABLE) from None
    hits = data_hits + warning_hits + metadata_hits
    return data, [*warnings, envelope_warning(hits)] if hits else warnings, metadata, hits


async def entity_dependency_analysis(
    entity_id: str,
    detail_level: Literal["summary", "standard", "evidence"] = "summary",
    include_indirect: bool = False,
    max_depth: Annotated[int, Field(ge=1, le=3)] = 2,
    source_types: list[Literal["automation", "blueprint", "script", "scene", "group", "template", "dashboard"]] = [],
    limit: Annotated[int, Field(ge=1, le=100)] = 50,
    cursor: str = "",
    refresh_index: bool = False,
) -> str:
    """Find bounded static configuration references to one Home Assistant entity.

    The entity may be valid but currently missing. detail_level is summary,
    standard, or evidence. Optional indirect traversal follows only explicit
    group/template and literal script-invocation edges to max_depth 1-3.
    Script discovery is partial; no matches do not prove global absence.
    source_types filters reported sources, including across script intermediates,
    and may contain automation,
    blueprint, script, scene, group, template, or dashboard. Pagination cursors
    are opaque and tied to one dependency-index generation.
    """
    started = time.perf_counter()
    telemetry = current_telemetry()
    try:
        service = DEPENDENCY_ANALYSIS.require()
        output = await service.analyze(
            entity_id=entity_id,
            detail_level=detail_level,
            include_indirect=include_indirect,
            max_depth=max_depth,
            source_types=source_types,
            limit=limit,
            cursor=cursor,
            refresh_index=refresh_index,
        )
        data, warnings, metadata, screened = _final_screen(
            output, getattr(getattr(service, "index", None), "provider", None)
        )
        if telemetry:
            partial = output.partial or screened > 0
            telemetry.result_status = "partial" if partial else "success"
            telemetry.completeness = "partial" if partial else "complete"
        return SuccessResponse(
            operation="entity_dependency_analysis",
            summary=(
                "Found bounded Home Assistant configuration dependencies."
                if output.data["findings"]
                else "No dependencies were detected within the reported source coverage."
            ),
            data=data,
            warnings=warnings,
            metadata=metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
        return FailureResponse(
            operation="entity_dependency_analysis",
            error=client_error_name(exc),
            error_code=code.value,
            message=message,
            details=details,
            retryable=retryable,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)


async def automation_reliability_analysis(
    automation_id: str,
    lookback_hours: Annotated[int, Field(ge=1, le=720)] = 168,
    trace_limit: Annotated[int, Field(ge=1, le=50)] = 10,
    detail_level: Literal["summary", "standard", "evidence"] = "standard",
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    cursor: str = "",
) -> str:
    """Analyze one automation using bounded configuration and runtime evidence.

    automation_id is the internal Home Assistant automation ID returned by
    list_automations, not an automation entity_id. The operation is read-only:
    it cannot trigger an automation, call a service, or modify configuration.
    Results are evidence-backed, paginated, and explicit about partial coverage.
    The additive lifecycle_analysis inspects triggers and inline actions for
    conditional static interruption hazards, not observed failures. Stored script
    bodies and blueprint expansion are outside its scope. Legacy finding counts
    and pagination exclude these separately reported lifecycle hazards.
    """
    started = time.perf_counter()
    telemetry = current_telemetry()
    try:
        output = await RELIABILITY_ANALYSIS.require().analyze(
            automation_id=automation_id,
            lookback_hours=lookback_hours,
            trace_limit=trace_limit,
            detail_level=detail_level,
            limit=limit,
            cursor=cursor,
        )
        if telemetry:
            telemetry.result_status = "partial" if output.partial else "success"
            telemetry.completeness = "partial" if output.partial else "complete"
        return SuccessResponse(
            operation="automation_reliability_analysis",
            summary=(
                "Completed a bounded single-automation reliability analysis with partial evidence."
                if output.partial
                else "Completed a bounded single-automation reliability analysis."
            ),
            data=output.data,
            warnings=output.warnings,
            metadata=output.metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
        return FailureResponse(
            operation="automation_reliability_analysis",
            error=client_error_name(exc),
            error_code=code.value,
            message=message,
            details=details,
            retryable=retryable,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)


async def automation_reliability_batch_analysis(
    automation_ids: Annotated[list[str], Field(min_length=1, max_length=MAX_BATCH_ITEMS)],
    lookback_hours: Annotated[int, Field(ge=1, le=720)] = DEFAULT_BATCH_LOOKBACK_HOURS,
    trace_limit: Annotated[int, Field(ge=1, le=MAX_BATCH_TRACE_LIMIT)] = DEFAULT_BATCH_TRACE_LIMIT,
) -> str:
    """Analyze up to 20 automations in one bounded read-only call.

    automation_ids are internal Home Assistant automation IDs returned by
    list_automations, not automation entity_ids. Each item runs the same
    bounded single-automation analysis as automation_reliability_analysis and
    returns a summary digest; use that tool for findings and evidence. The
    batch has a 45 second budget: items it could not start or finish are
    reported with remaining_automation_ids to resubmit. Per-item failures are
    isolated. The operation cannot trigger an automation, call a service, or
    modify configuration.
    """
    started = time.perf_counter()
    telemetry = current_telemetry()
    limit = min(MAX_BATCH_RESPONSE_CHARS, SETTINGS.response_size_limit)
    routing = _batch_routing()
    try:
        service = RELIABILITY_ANALYSIS.require()
        output = await RELIABILITY_BATCH.analyze(
            service,
            automation_ids=automation_ids,
            lookback_hours=lookback_hours,
            trace_limit=trace_limit,
            response_limit=limit,
        )
        data, warnings, metadata, screened = _final_screen(
            output, getattr(service, "provider", None)
        )
        status = data["batch_result_status"]
        if screened and status == "success":
            status = data["batch_result_status"] = "partial"
        if telemetry:
            telemetry.result_status = (
                "failure" if status == "failed" else "partial" if status == "partial" else "success"
            )
            telemetry.completeness = (
                "failed" if status == "failed" else "partial" if status == "partial" else "complete"
            )
        coverage = data["coverage"]
        response = SuccessResponse(
            operation="automation_reliability_batch_analysis",
            summary=(
                f"Bounded reliability batch: {coverage['analyzed_complete'] + coverage['analyzed_partial']} "
                f"of {coverage['deduplicated']} automations analyzed ({status})."
            ),
            data=data,
            warnings=warnings,
            metadata=metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        )
        rendered, truncated = dump_json_with_truncation(response.as_dict(), limit)
        if truncated:
            # The digest budget is charged before the envelope is built, so a
            # cut envelope is a defect: refuse rather than return a cut list.
            raise GovernanceError(
                ErrorCode.INTERNAL_SERVER_ERROR,
                details={"operation": "automation_reliability_batch_analysis", "reason": "response_bound_exceeded"},
            )
        return rendered
    except Exception as exc:
        return _batch_failure(exc, started, routing)


def _batch_routing() -> dict:
    return {
        "lifecycle_status": "beta_native", "classification": "engineering_native",
        "provider": "engineering", "policy": BATCH_POLICY_ID,
        "access": "read", "fallback_occurred": False,
    }


def _batch_failure(exc: Exception, started: float, routing: dict) -> str:
    code, message, retryable, details = map_exception(exc)
    telemetry = current_telemetry()
    if telemetry:
        telemetry.error_code = code.value
        telemetry.result_status = "failure"
        telemetry.completeness = "failed"
    return FailureResponse(
        operation="automation_reliability_batch_analysis",
        error=client_error_name(exc),
        error_code=code.value,
        message=message,
        details=details,
        retryable=retryable,
        metadata={"routing": routing},
        timing=timing_since(started),
        request_id=current_request_id(),
    ).to_json(SETTINGS.response_size_limit)


class ReliabilityBatchTool(Tool):
    """Codex M1 (PR #402): validate raw arguments before SDK coercion.

    The closed raw contract runs on the uncoerced mapping, so the SDK can
    neither coerce a boolean or numeric string into a bound nor render a
    supplied value into its validation error. A refusal is the tool's own
    bounded ``invalid_request`` response, before any service or provider
    call. Valid arguments then take the unchanged SDK path.
    """

    async def run(self, arguments, context=None, convert_result=False):
        started = time.perf_counter()
        try:
            validate_raw_batch_arguments(arguments)
        except InvalidRequestError as exc:
            rendered = _batch_failure(exc, started, _batch_routing())
            return self.fn_metadata.convert_result(rendered) if convert_result else rendered
        return await super().run(arguments, context, convert_result)


def registered_reliability_batch_tool() -> Tool:
    # Same name, description, schema and (absent) annotations as the plain
    # SDK registration it replaces; only the raw-argument boundary is added.
    return ReliabilityBatchTool.from_function(automation_reliability_batch_analysis)


async def change_impact_analysis(
    entity_id: str,
    operation: Literal["rename_entity", "remove_entity", "disable_entity"],
    replacement_entity_id: str = "",
    include_indirect: bool = True,
    max_depth: Annotated[int, Field(ge=1, le=3)] = 2,
    source_types: list[
        Literal[
            "automation",
            "blueprint",
            "script",
            "scene",
            "group",
            "template",
            "dashboard",
        ]
    ] = [],
    detail_level: Literal["summary", "standard", "evidence"] = "standard",
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    cursor: str = "",
    refresh_index: bool = False,
) -> str:
    """Analyze known effects of renaming, removing, or disabling one entity.

    This operation is read-only. Rename requires a distinct canonical
    replacement_entity_id; remove and disable reject one. It reuses the
    bounded dependency index, reports unsupported sources honestly, and never
    changes Home Assistant, calls a service, or creates a change plan.
    """

    started = time.perf_counter()
    telemetry = current_telemetry()
    try:
        output = await CHANGE_IMPACT_ANALYSIS.require().analyze(
            entity_id=entity_id,
            operation=operation,
            replacement_entity_id=replacement_entity_id,
            include_indirect=include_indirect,
            max_depth=max_depth,
            source_types=source_types,
            detail_level=detail_level,
            limit=limit,
            cursor=cursor,
            refresh_index=refresh_index,
        )
        if telemetry:
            telemetry.result_status = "partial" if output.partial else "success"
            telemetry.completeness = "partial" if output.partial else "complete"
        assessment = output.data.get("final_assessment", "review_required")
        return SuccessResponse(
            operation="change_impact_analysis",
            summary=(
                "Completed bounded single-entity change-impact analysis; blocking impacts were found."
                if assessment == "blocking_impacts_found"
                else "Completed bounded single-entity change-impact analysis; review is required."
                if assessment == "review_required"
                else "Completed bounded single-entity change-impact analysis with incomplete coverage."
                if assessment == "no_known_impacts_with_incomplete_coverage"
                else "Completed bounded single-entity change-impact analysis with complete reported coverage."
            ),
            data=output.data,
            warnings=output.warnings,
            metadata=output.metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
        local_validation = code in {
            ErrorCode.INVALID_REQUEST,
            ErrorCode.VALIDATION_FAILURE,
        }
        metadata = {
            "routing": {
                "lifecycle_status": "beta_native",
                "classification": "engineering_native",
                "provider": "engineering",
                "policy": "single_entity_change_impact_read",
                "access": "read",
                "fallback_occurred": False,
            },
            "source_coverage": [
                {
                    "source_type": "request_validation"
                    if local_validation
                    else "change_impact_evidence",
                    "provider": "engineering",
                    "completeness": "unavailable",
                    "failure_category": "request_validation"
                    if local_validation
                    else "provider_error",
                    "upstream_attempted": bool(
                        telemetry and telemetry.ha_request_count > 0
                    ),
                }
            ],
        }
        return FailureResponse(
            operation="change_impact_analysis",
            error=client_error_name(exc),
            error_code=code.value,
            message=message,
            details=details,
            retryable=retryable,
            metadata=metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)


async def configuration_integrity_analysis(
    source_types: list[
        Literal[
            "automation",
            "blueprint",
            "script",
            "scene",
            "group",
            "template",
            "dashboard",
        ]
    ] = [],
    finding_types: list[
        Literal[
            "missing_entity_reference",
            "disabled_entity_reference",
            "registry_only_entity_reference",
            "unavailable_entity_reference",
            "orphan_registry_candidate",
            "unresolved_dynamic_reference",
            "missing_service_reference",
        ]
    ] = [],
    include_orphan_candidates: bool = True,
    detail_level: Literal["summary", "standard", "evidence", "compact"] = "standard",
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    cursor: str = "",
    refresh_index: bool = False,
    severities: list[Literal["high", "medium", "low", "info"]] = [],
    counts_only: bool = False,
    group_by: Literal["", "target_entity", "source_object"] = "",
) -> str:
    """Audit global Home Assistant configuration integrity using bounded evidence.

    Reports exact references to missing, disabled, or registry-only entities,
    conservative orphan-registry candidates, and unresolved dynamic references.
    It also reports literal service calls to a service Home Assistant does not
    register (missing_service_reference); a templated name is never guessed.
    This read-only operation never deletes, rewrites, or changes Home Assistant.
    To walk every finding, use detail_level compact with limit 100 and follow
    next_cursor; severities and finding_types narrow the walk.
    A compact page holds at most 24000 characters. For the whole-analysis
    counts and coverage with one finding, use detail_level compact with limit 1.
    counts_only true returns those counts and coverage with no findings;
    group_by (target_entity or source_object, with counts_only) adds the 100
    largest groups. To page one finding type or severity, pass finding_types or
    severities. Pages read with next_cursor carry findings, cursor and totals.
    """

    started = time.perf_counter()
    telemetry = current_telemetry()
    rendered = None
    screened = 0
    service = None

    # HAMCP-492: a compact page is rendered against its own budget when that
    # is below the response limit, so the client sees at most that many
    # characters. Every compact rejection is then the budget's, reported as
    # the falsy OVER_COMPACT_PAGE_BUDGET verdict.
    compact_budget = (
        detail_level == COMPACT_DETAIL_LEVEL
        and COMPACT_PAGE_BUDGET_CHARS < SETTINGS.response_size_limit
    )
    page_bound = COMPACT_PAGE_BUDGET_CHARS if compact_budget else SETTINGS.response_size_limit
    rejected = OVER_COMPACT_PAGE_BUDGET if compact_budget else False

    def summary_for(assessment):
        return (
            "Completed bounded configuration-integrity analysis; review is required."
            if assessment == "review_required"
            else "Completed bounded configuration-integrity analysis with incomplete coverage."
            if assessment == "assessment_incomplete"
            else "No confirmed integrity findings were detected within the reported coverage."
        )

    # HAMCP-748: what the service may spend on data, warnings and metadata in
    # the compact form the bound applies to; the rest is this envelope's own
    # fields, with the longest summary and room for the timing to grow.
    skeleton = SuccessResponse(
        operation="configuration_integrity_analysis",
        summary=max((summary_for(value) for value in ("review_required", "assessment_incomplete", "")), key=len),
        data=None,
        timing=timing_since(started),
        request_id=current_request_id(),
    ).as_dict()
    own_chars = len(json.dumps(skeleton, separators=(",", ":"), default=str)) - len(
        json.dumps({"data": None, "warnings": [], "metadata": {}}, separators=(",", ":"))
    )
    page_budget_chars = page_bound - own_chars - 64

    def page_fits(output):
        nonlocal rendered, screened
        summary = summary_for(output.data.get("final_assessment"))
        data, warnings, metadata, hits = _final_screen(
            output, getattr(service, "provider", None)
        )
        try:
            candidate = SuccessResponse(
                operation="configuration_integrity_analysis",
                summary=summary,
                data=data,
                warnings=warnings,
                metadata=metadata,
                timing=timing_since(started),
                request_id=current_request_id(),
            ).to_json(page_bound)
        except ValueError:
            return rejected
        if json.loads(candidate).get("response_completeness", {}).get("truncated"):
            return rejected
        rendered, screened = candidate, hits
        return True

    try:
        service = CONFIGURATION_INTEGRITY_ANALYSIS.require()
        output = await service.analyze(
            source_types=source_types,
            finding_types=finding_types,
            include_orphan_candidates=include_orphan_candidates,
            detail_level=detail_level,
            limit=limit,
            cursor=cursor,
            refresh_index=refresh_index,
            page_fits=page_fits,
            severities=severities,
            counts_only=counts_only,
            group_by=group_by,
            page_budget_chars=page_budget_chars,
        )
        if rendered is None and not page_fits(output):
            raise GovernanceError(ErrorCode.ANALYSIS_UNAVAILABLE)
        if telemetry:
            # Envelope withholds of the accepted page make it partial too.
            partial = output.partial or screened > 0
            telemetry.result_status = "partial" if partial else "success"
            telemetry.completeness = "partial" if partial else "complete"
        # Return exactly the complete envelope accepted before snapshot retirement.
        return rendered
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
        local_validation = code in {
            ErrorCode.INVALID_REQUEST,
            ErrorCode.VALIDATION_FAILURE,
            ErrorCode.INVALID_CURSOR,
            ErrorCode.STALE_CURSOR,
        }
        return FailureResponse(
            operation="configuration_integrity_analysis",
            error=client_error_name(exc),
            error_code=code.value,
            message=message,
            details=details,
            retryable=retryable,
            metadata={
                "routing": {
                    "lifecycle_status": "beta_native",
                    "classification": "engineering_native",
                    "provider": "engineering",
                    "policy": "global_configuration_integrity_read",
                    "access": "read",
                    "fallback_occurred": False,
                },
                "source_coverage": [
                    {
                        "source_type": "request_validation" if local_validation else "configuration_integrity_evidence",
                        "provider": "engineering",
                        "completeness": "unavailable",
                        "failure_category": "request_validation" if local_validation else "provider_error",
                        "upstream_attempted": bool(telemetry and telemetry.ha_request_count > 0),
                    }
                ],
            },
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)


async def incident_correlation(
    focus_entity_id: str = "",
    automation_id: str = "",
    related_entity_ids: list[str] = [],
    lookback_hours: Annotated[int, Field(ge=1, le=168)] = 24,
    correlation_window_minutes: Annotated[int, Field(ge=1, le=60)] = 10,
    trace_limit: Annotated[int, Field(ge=1, le=50)] = 10,
    include_dependency_context: bool = True,
    include_integrity_context: bool = True,
    include_reliability_context: bool = True,
    detail_level: Literal["summary", "standard", "evidence"] = "standard",
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    cursor: str = "",
    refresh_index: bool = False,
) -> str:
    """Correlate bounded evidence around one entity, one automation, or both.

    automation_id is the internal ID returned by list_automations. Hypotheses
    preserve supporting and contradicting evidence, never infer causation from
    timing alone, and never perform a service call, configuration write, or
    remediation. Cursor continuations use a five-minute sanitized snapshot.
    """

    started = time.perf_counter()
    telemetry = current_telemetry()
    try:
        output = await INCIDENT_CORRELATION.require().analyze(
            focus_entity_id=focus_entity_id,
            automation_id=automation_id,
            related_entity_ids=related_entity_ids,
            lookback_hours=lookback_hours,
            correlation_window_minutes=correlation_window_minutes,
            trace_limit=trace_limit,
            include_dependency_context=include_dependency_context,
            include_integrity_context=include_integrity_context,
            include_reliability_context=include_reliability_context,
            detail_level=detail_level,
            limit=limit,
            cursor=cursor,
            refresh_index=refresh_index,
        )
        if telemetry:
            telemetry.result_status = "partial" if output.partial else "success"
            telemetry.completeness = "partial" if output.partial else "complete"
        return SuccessResponse(
            operation="incident_correlation",
            summary=(
                "Completed bounded incident correlation with partial evidence."
                if output.partial
                else "Completed bounded evidence-backed incident correlation."
            ),
            data=output.data,
            warnings=output.warnings,
            metadata=output.metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
        local_validation = code in {
            ErrorCode.INVALID_REQUEST, ErrorCode.VALIDATION_FAILURE,
            ErrorCode.INVALID_CURSOR, ErrorCode.STALE_CURSOR,
        }
        return FailureResponse(
            operation="incident_correlation", error=client_error_name(exc),
            error_code=code.value, message=message, details=details,
            retryable=retryable,
            metadata={
                "routing": {
                    "lifecycle_status": "beta_native", "classification": "engineering_native",
                    "provider": "engineering", "policy": "bounded_incident_correlation_read",
                    "access": "read", "fallback_occurred": False,
                },
                "source_coverage": [{
                    "source_type": "request_validation" if local_validation else "incident_evidence",
                    "provider": "engineering", "completeness": "failed",
                    "failure_category": "request_validation" if local_validation else "provider_error",
                    "upstream_attempted": bool(telemetry and telemetry.ha_request_count > 0),
                }],
            },
            timing=timing_since(started), request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)


async def handoff_generation(
    handoff_type: Literal["system_status", "focused_review", "incident", "change"] = "system_status",
    title: Annotated[str, Field(max_length=200)] = "",
    focus_entity_ids: Annotated[list[str], Field(max_length=20)] = [],
    automation_ids: Annotated[list[str], Field(max_length=20)] = [],
    change_plan_ids: Annotated[list[str], Field(max_length=20)] = [],
    lookback_hours: Annotated[int, Field(ge=1, le=720)] = 168,
    include_runtime_health: bool = True,
    include_governance_context: bool = True,
    include_dependency_context: bool = True,
    include_integrity_context: bool = True,
    include_reliability_context: bool = True,
    include_incident_context: bool = True,
    include_recommendations: bool = True,
    detail_level: Literal["summary", "standard", "evidence"] = "standard",
    output_format: Literal["structured", "markdown", "both"] = "structured",
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    cursor: Annotated[str, Field(max_length=8192)] = "",
    refresh_index: bool = False,
) -> str:
    """Generate one bounded evidence-backed operational handoff.

    A handoff is documentation, never authorization. Facts, inferences,
    recommendations, limitations, current state, completed work, open work, and
    authorization boundaries remain distinct. The operation performs no write,
    service call, physical action, remediation, or background monitoring.
    """
    started = time.perf_counter()
    telemetry = current_telemetry()
    try:
        output = await HANDOFF_GENERATION.require().generate(
            handoff_type=handoff_type, title=title,
            focus_entity_ids=focus_entity_ids, automation_ids=automation_ids,
            change_plan_ids=change_plan_ids, lookback_hours=lookback_hours,
            include_runtime_health=include_runtime_health,
            include_governance_context=include_governance_context,
            include_dependency_context=include_dependency_context,
            include_integrity_context=include_integrity_context,
            include_reliability_context=include_reliability_context,
            include_incident_context=include_incident_context,
            include_recommendations=include_recommendations,
            detail_level=detail_level, output_format=output_format, limit=limit,
            cursor=cursor, refresh_index=refresh_index,
        )
        if telemetry:
            telemetry.result_status = "partial" if output.partial else "success"
            telemetry.completeness = "partial" if output.partial else "complete"
        return SuccessResponse(
            operation="handoff_generation",
            summary="Generated a bounded evidence-backed handoff with open or incomplete context." if output.partial else "Generated a bounded evidence-backed handoff.",
            data=output.data, warnings=output.warnings, metadata=output.metadata,
            timing=timing_since(started), request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        if telemetry:
            telemetry.error_code = code.value
            telemetry.result_status = "failure"
            telemetry.completeness = "failed"
        local = code in {ErrorCode.INVALID_REQUEST, ErrorCode.VALIDATION_FAILURE, ErrorCode.INVALID_CURSOR, ErrorCode.STALE_CURSOR}
        return FailureResponse(
            operation="handoff_generation", error=client_error_name(exc),
            error_code=code.value, message=message, details=details,
            retryable=retryable,
            metadata={
                "routing": {
                    "lifecycle_status": "beta_native", "classification": "engineering_native",
                    "provider": "engineering", "policy": "bounded_handoff_generation_read",
                    "access": "read", "fallback_occurred": False,
                },
                "source_coverage": [{
                    "source_type": "request_validation" if local else "handoff_evidence",
                    "provider": "engineering", "completeness": "failed",
                    "failure_category": "request_validation" if local else "provider_error",
                    "upstream_attempted": bool(telemetry and telemetry.ha_request_count > 0),
                }],
            },
            timing=timing_since(started), request_id=current_request_id(),
        ).to_json(SETTINGS.response_size_limit)
ANALYSIS_TOOLS = (
    entity_dependency_analysis,
    automation_reliability_analysis,
    automation_reliability_batch_analysis,
    change_impact_analysis,
    configuration_integrity_analysis,
    incident_correlation,
    handoff_generation,
)
