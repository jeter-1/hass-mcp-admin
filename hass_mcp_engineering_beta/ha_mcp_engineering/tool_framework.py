"""Structured response and failure handling for incrementally migrated tools."""

from __future__ import annotations

import inspect
import time
from typing import Any, Awaitable, Callable

from .errors import client_error_name, map_exception
from .models import FailureResponse, SuccessResponse, Timing
from .request_context import current_request_id, current_telemetry


def timing_since(started: float) -> Timing:
    telemetry = current_telemetry()
    tool_ms = round((time.perf_counter() - started) * 1000, 3)
    return Timing(
        total_ms=telemetry.total_duration_ms if telemetry else tool_ms,
        tool_ms=tool_ms,
        home_assistant_ms=round(telemetry.ha_duration_ms, 3) if telemetry else 0.0,
        home_assistant_cumulative_attempt_ms=round(telemetry.ha_duration_ms, 3) if telemetry else 0.0,
        home_assistant_wall_clock_span_ms=telemetry.ha_wall_clock_span_ms if telemetry else 0.0,
        home_assistant_request_count=telemetry.ha_request_count if telemetry else 0,
        upstream_attempted=bool(
            telemetry
            and (telemetry.ha_request_count > 0 or telemetry.upstream_request_count > 0)
        ),
        upstream_ms=round(telemetry.upstream_duration_ms, 3) if telemetry else 0.0,
        upstream_wall_clock_span_ms=(
            telemetry.upstream_wall_clock_span_ms if telemetry else 0.0
        ),
        upstream_request_count=(
            telemetry.upstream_request_count if telemetry else 0
        ),
        provider_operations_concurrent=bool(
            telemetry
            and (
                telemetry.ha_max_concurrent_requests > 1
                or telemetry.upstream_max_concurrent_requests > 1
            )
        ),
        retry_count=telemetry.retry_count if telemetry else 0,
        timeout_occurred=telemetry.timeout_occurred if telemetry else False,
    )


async def run_structured(
    operation: str,
    summary: str,
    action: Callable[[], Any | Awaitable[Any]],
    *,
    warnings: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    response_limit: int = 60_000,
    keep_last: frozenset[tuple] = frozenset(),
) -> str:
    started = time.perf_counter()
    try:
        result = action()
        if inspect.isawaitable(result):
            result = await result
        response = SuccessResponse(
            operation=operation,
            summary=summary,
            data=result,
            warnings=warnings or [],
            metadata=metadata or {},
            timing=timing_since(started),
            request_id=current_request_id(),
        )
    except Exception as exc:
        code, message, retryable, details = map_exception(exc)
        telemetry = current_telemetry()
        if telemetry:
            telemetry.error_code = code.value
        failure_metadata = dict(metadata or {})
        domain_category = {
            "entity_not_found": "domain_outcome_entity_not_found",
            "automation_not_found": "domain_outcome_automation_not_found",
            "resource_not_found": "domain_outcome_resource_not_found",
            "addon_not_found": "domain_outcome_addon_not_found",
            "dashboard_not_found": "domain_outcome_dashboard_not_found",
            "change_plan_not_found": "domain_outcome_change_plan_not_found",
            "execution_task_not_found": (
                "domain_outcome_execution_task_not_found"
            ),
        }.get(code.value)
        if domain_category:
            failure_metadata.setdefault("classification", "domain_outcome")
            failure_metadata.setdefault("completeness", "not_found")
            # HAMCP-858: a missing add-on names the provider that was asked,
            # as the failure itself carries it; an unlabelled one says so.
            provider = (
                getattr(exc, "asked_provider", None) or "unknown"
                if code.value == "addon_not_found"
                else "engineering"
            )
            source_type = (
                "installed_addon_inventory"
                if code.value == "addon_not_found"
                else None
            )
            upstream_attempted = bool(
                code.value == "addon_not_found"
                and getattr(exc, "asked_provider_request_made", False)
            )
            coverage = {
                "provider": provider,
                "completeness": "not_found",
                "failure_category": domain_category,
                "upstream_attempted": upstream_attempted,
                "fallback_occurred": False,
            }
            if source_type is not None:
                coverage["source_type"] = source_type
            failure_metadata.setdefault("source_coverage", [coverage])
        response = FailureResponse(
            operation=operation,
            error=client_error_name(exc),
            error_code=code.value,
            message=message,
            details=details,
            retryable=retryable,
            warnings=warnings or [],
            metadata=failure_metadata,
            timing=timing_since(started),
            request_id=current_request_id(),
        )
    # Formatting follows the action outcome. A serialization failure must not
    # be misclassified as failure of an already completed persisted action.
    if isinstance(response, SuccessResponse):
        return response.to_json(response_limit, keep_last)
    return response.to_json(response_limit)
