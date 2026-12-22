"""Schema-preserving facilitator dispatch for canonical MCP handlers."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any, Awaitable, Callable

from ..errors import ErrorCode, GovernanceError, client_error_name, map_exception
from ..capabilities import capability_for_tool
from ..models import FailureResponse, SuccessResponse
from ..models.responses import dump_json, dump_json_with_truncation, earlier_marker
from ..observability import METRICS
from ..request_context import current_request_id, current_telemetry
from ..tool_framework import timing_since
from .models import (
    EvidenceRequest,
    ProviderCompleteness,
    ProviderFailureCategory,
    ProviderResult,
)
from .routing import (
    CapabilityRoute,
    RoutingPolicy,
    direct_ha_exception_for_tool,
    direct_ha_policy_for_tool,
    requires_prevalidation_enforcement,
    routing_for_tool,
)
from .standard_mcp import StandardHaMcpGateway


Action = Callable[[], Any | Awaitable[Any]]


class CanonicalProviderDispatcher:
    """Apply declared routing before invoking a canonical compatibility handler."""

    def __init__(self, standard_provider=None, policy: RoutingPolicy | None = None):
        self.standard_provider = standard_provider or StandardHaMcpGateway()
        self.policy = policy or RoutingPolicy()

    async def execute(
        self,
        tool_name: str,
        action: Action,
        *,
        arguments: dict[str, Any],
        response_limit: int,
        _provider_dispatch_allowed: bool = True,
    ) -> str:
        started = time.perf_counter()
        decision = routing_for_tool(tool_name, self.policy)
        telemetry = current_telemetry()
        provider_id = decision.preferred_provider or "policy"
        provider_result: ProviderResult | None = None
        try:
            if decision.route == CapabilityRoute.STANDARD_MCP_PREFERRED:
                provider_result = (
                    await self._standard(tool_name, decision.capability, arguments)
                    if _provider_dispatch_allowed
                    else self._unavailable_standard_result(decision.capability, started)
                )
                if not provider_result.succeeded:
                    raise _provider_error(provider_result)
                data, inner_warnings, inner_metadata = _normalize_payload(provider_result.data)
            elif decision.route in {CapabilityRoute.DIRECT_HA_REQUIRED, CapabilityRoute.TRANSITIONAL_DIRECT}:
                if not direct_ha_exception_for_tool(tool_name):
                    if tool_name == "upsert_automation":
                        raise GovernanceError(
                            ErrorCode.PROVIDER_PROHIBITED,
                            "Ungoverned automation replacement is prohibited; use the governed change-plan workflow.",
                            details={
                                "reason": "governance_required",
                                "required_workflow": [
                                    "create_change_plan",
                                    "approve_change_plan",
                                    "apply_change_plan",
                                ],
                            },
                        )
                    raise GovernanceError(
                        ErrorCode.PROVIDER_PROHIBITED,
                        details={"reason": "explicit_direct_policy_required"},
                    )
                provider_result, data, inner_warnings, inner_metadata = await self._direct(
                    decision.capability, action
                )
            elif decision.route == CapabilityRoute.PROHIBITED:
                if tool_name == "upsert_automation":
                    raise GovernanceError(
                        ErrorCode.PROVIDER_PROHIBITED,
                        "Ungoverned automation replacement is prohibited; use the governed change-plan workflow.",
                        details={
                            "reason": "governance_required",
                            "replacement": "create_change_plan",
                            "required_workflow": [
                                "create_change_plan",
                                "approve_change_plan",
                                "apply_change_plan",
                            ],
                        },
                    )
                raise GovernanceError(
                    ErrorCode.PROVIDER_PROHIBITED,
                    details={"reason": "operation_prohibited", "fallback": "none"},
                )
            else:
                # Engineering-native tools are intentionally registered without
                # this wrapper; unsupported routes fail closed if encountered.
                raise GovernanceError(ErrorCode.PROVIDER_ERROR)

            carried = inner_metadata.pop(_CARRIED, None)

            def envelope():
                routing_metadata = _routing_metadata(tool_name, decision.route, provider_result)
                if telemetry:
                    telemetry.result_status = "partial" if provider_result.completeness == ProviderCompleteness.PARTIAL else "success"
                    telemetry.completeness = provider_result.completeness.value
                reply = SuccessResponse(
                    operation=tool_name,
                    summary=f"Completed {tool_name} through facilitator provider routing.",
                    data=data,
                    warnings=[*inner_warnings, *provider_result.warnings][:20],
                    metadata={**inner_metadata, **routing_metadata},
                    timing=timing_since(started),
                    request_id=current_request_id(),
                ).as_dict()
                if carried:
                    reply["response_completeness"] = dict(carried)
                return reply

            rendered, truncated = dump_json_with_truncation(envelope(), response_limit)
            if truncated and provider_result.completeness == ProviderCompleteness.COMPLETE:
                # HAMCP-411 (HAAC-E041): content the size bound removed is
                # never reported complete.
                provider_result.completeness = ProviderCompleteness.PARTIAL
                provider_result.warnings = [
                    *provider_result.warnings,
                    "The response exceeded the size limit and was bounded; inspect response_completeness.",
                ]
                rendered, truncated = dump_json_with_truncation(envelope(), response_limit)
            if truncated:
                METRICS.record_evidence_truncation()
            return rendered
        except Exception as exc:
            code, message, retryable, details = map_exception(exc)
            if provider_result is None:
                domain_category = {
                    ErrorCode.ENTITY_NOT_FOUND: ProviderFailureCategory.ENTITY_NOT_FOUND,
                    ErrorCode.AUTOMATION_NOT_FOUND: ProviderFailureCategory.AUTOMATION_NOT_FOUND,
                    ErrorCode.DASHBOARD_NOT_FOUND: ProviderFailureCategory.DASHBOARD_NOT_FOUND,
                    ErrorCode.CHANGE_PLAN_NOT_FOUND: ProviderFailureCategory.CHANGE_PLAN_NOT_FOUND,
                }.get(code)
                failure_category = domain_category
                if failure_category is None:
                    failure_category = (
                        ProviderFailureCategory.PROHIBITED
                        if code == ErrorCode.PROVIDER_PROHIBITED
                        else ProviderFailureCategory.REQUEST_VALIDATION
                        if code in {ErrorCode.INVALID_REQUEST, ErrorCode.VALIDATION_FAILURE}
                        else ProviderFailureCategory.UPSTREAM_ERROR
                    )
                provider_result = ProviderResult(
                    provider_id=provider_id,
                    capability=decision.capability,
                    completeness=ProviderCompleteness.FAILED,
                    timing_ms=(time.perf_counter() - started) * 1000,
                    failure=_failure(
                        failure_category,
                        message,
                        retryable,
                    ),
                )
            if telemetry:
                telemetry.error_code = code.value
                telemetry.result_status = "failure"
                telemetry.completeness = (
                    provider_result.completeness.value if provider_result else "failed"
                )
            metadata = _routing_metadata(tool_name, decision.route, provider_result, provider_id=provider_id)
            failure = FailureResponse(
                operation=tool_name,
                error=client_error_name(exc),
                error_code=code.value,
                message=message,
                details=details,
                retryable=retryable,
                warnings=(provider_result.warnings[:20] if provider_result else []),
                metadata=metadata,
                timing=timing_since(started),
                request_id=current_request_id(),
            ).as_dict()
            cut = getattr(exc, "response_completeness", None)
            if cut:
                failure["response_completeness"] = cut
            return dump_json(failure, response_limit)

    async def enforce_prevalidation(self, tool_name: str, *, response_limit: int) -> str:
        """Render one canonical argument-independent enforcement result.

        Only the four compatibility-visible fail-closed tools are accepted.
        Caller arguments are deliberately unavailable at this boundary, and no
        provider action is permitted while the existing routing policy renders
        the same structured result used by the registered handler.
        """

        if not requires_prevalidation_enforcement(tool_name):
            raise ValueError("Tool is not eligible for pre-validation enforcement.")
        return await self.execute(
            tool_name,
            lambda: None,
            arguments={},
            response_limit=response_limit,
            _provider_dispatch_allowed=False,
        )

    async def _standard(self, tool_name, capability, arguments) -> ProviderResult:
        started = time.perf_counter()
        if not getattr(self.standard_provider, "available", True):
            return self._unavailable_standard_result(capability, started)
        try:
            result = await self.standard_provider.fetch(
                EvidenceRequest(capability=capability, query={"operation": tool_name, "arguments": arguments})
            )
        except (asyncio.TimeoutError, TimeoutError):
            result = ProviderResult(
                provider_id="standard_ha_mcp",
                capability=capability,
                completeness=ProviderCompleteness.FAILED,
                failure=_failure(ProviderFailureCategory.TIMEOUT, "The standard provider timed out.", True),
            )
        except Exception:
            result = ProviderResult(
                provider_id="standard_ha_mcp",
                capability=capability,
                completeness=ProviderCompleteness.FAILED,
                failure=_failure(ProviderFailureCategory.UPSTREAM_ERROR, "The standard provider failed.", True),
            )
        result.timing_ms = result.timing_ms or (time.perf_counter() - started) * 1000
        METRICS.record_provider_result(
            result.provider_id, result.completeness.value, dispatched=True
        )
        return result

    @staticmethod
    def _unavailable_standard_result(capability, started: float) -> ProviderResult:
        return ProviderResult(
            provider_id="standard_ha_mcp",
            capability=capability,
            completeness=ProviderCompleteness.UNAVAILABLE,
            timing_ms=(time.perf_counter() - started) * 1000,
            warnings=["Standard Home Assistant MCP delegation transport is not configured."],
            failure=_failure(
                ProviderFailureCategory.UNAVAILABLE,
                "The standard Home Assistant MCP provider is unavailable.",
                False,
            ),
            metadata={"implementation": "transitional_unavailable"},
        )

    async def _direct(self, capability, action):
        started = time.perf_counter()
        try:
            value = action()
            if inspect.isawaitable(value):
                value = await value
            # Only a reply from Engineering's own tool can carry our marker.
            carried = _carried_marker(value)
            try:
                data, warnings, metadata = _normalize_payload(value)
            except GovernanceError as error:
                error.response_completeness = carried
                raise
            if carried:
                metadata[_CARRIED] = carried
            bounded = bool(carried) or isinstance(data, dict) and (
                data.get("truncated") is True
                # HAMCP-411: a tool's own size bound also cut the content.
                or (isinstance(data.get("response_completeness"), dict)
                    and data["response_completeness"].get("truncated") is True)
            )
            # HAMCP-225: a direct tool that withheld content itself says so in
            # its envelope metadata; it carries its own warning.
            withheld = metadata.get("completeness") == "partial"
            completeness = (
                ProviderCompleteness.PARTIAL
                if bounded or withheld
                else ProviderCompleteness.COMPLETE
            )
            if bounded:
                warnings = [*warnings, "The provider response was safely bounded; inspect truncation metadata."]
            result = ProviderResult(
                provider_id="direct_ha_api",
                capability=capability,
                completeness=completeness,
                timing_ms=(time.perf_counter() - started) * 1000,
            )
            METRICS.record_provider_result(
                result.provider_id, completeness.value, dispatched=True
            )
            return result, data, warnings, metadata
        except Exception as exc:
            code, _, _, _ = map_exception(exc)
            if code in {ErrorCode.ENTITY_NOT_FOUND, ErrorCode.AUTOMATION_NOT_FOUND}:
                METRICS.record_classified_outcome(code.value)
                METRICS.record_provider_result(
                    "direct_ha_api", "complete", dispatched=True
                )
            elif code not in {ErrorCode.INVALID_REQUEST, ErrorCode.VALIDATION_FAILURE}:
                METRICS.record_provider_result(
                    "direct_ha_api", "failed", dispatched=True
                )
            raise


# Private metadata key: an inner reply's truncation marker, moved to the top
# level of the public reply by ``execute``.
_CARRIED = "\x00response_completeness"


def _carried_marker(value):
    if not isinstance(value, str) or '"response_completeness"' not in value:
        return None
    try:
        return earlier_marker(json.loads(value))
    except (json.JSONDecodeError, TypeError):
        return None


def _normalize_payload(value):
    if not isinstance(value, str):
        return value, [], {}
    try:
        payload = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value, [], {}
    if isinstance(payload, dict) and "success" in payload and "operation" in payload:
        if not payload.get("success"):
            try:
                code = ErrorCode(payload.get("error_code"))
            except (ValueError, TypeError):
                code = ErrorCode.PROVIDER_ERROR
            raise GovernanceError(code, details=payload.get("details") or {})
        return payload.get("data"), list(payload.get("warnings") or []), dict(payload.get("metadata") or {})
    return payload, [], {}


def _routing_metadata(tool_name, route, result, provider_id=None):
    identity = result.provider_id if result else provider_id or "unknown"
    completeness = result.completeness.value if result else "failed"
    failure_category = result.failure.category.value if result and result.failure else None
    coverage = {
        "provider": identity,
        "provider_capability": result.capability.value if result else None,
        "completeness": completeness,
        "evidence_count": result.evidence_count if result else 0,
        "warnings": result.warnings[:10] if result else [],
        "duration_ms": round(result.timing_ms, 3) if result else 0.0,
        "failure_category": failure_category,
        "upstream_attempted": failure_category not in {
            ProviderFailureCategory.REQUEST_VALIDATION.value,
            ProviderFailureCategory.PROHIBITED.value,
            ProviderFailureCategory.UNAVAILABLE.value,
        },
        "fallback_occurred": bool(result and result.fallback_occurred),
    }
    return {
        "routing": {
            "lifecycle_status": capability_for_tool(tool_name).get("status", "unknown"),
            "classification": route.value,
            "provider": identity,
            "fallback_occurred": coverage["fallback_occurred"],
            "direct_access_policy": direct_ha_policy_for_tool(tool_name),
        },
        "source_coverage": [coverage],
    }


def _provider_error(result: ProviderResult) -> GovernanceError:
    category = result.failure.category if result.failure else ProviderFailureCategory.UPSTREAM_ERROR
    code = {
        ProviderFailureCategory.UNAVAILABLE: ErrorCode.PROVIDER_UNAVAILABLE,
        ProviderFailureCategory.TIMEOUT: ErrorCode.PROVIDER_TIMEOUT,
        ProviderFailureCategory.PROHIBITED: ErrorCode.PROVIDER_PROHIBITED,
    }.get(category, ErrorCode.PROVIDER_ERROR)
    return GovernanceError(code)


def _failure(category, message, retryable=False):
    from .models import ProviderError

    return ProviderError(category, message, retryable)


CANONICAL_DISPATCHER = CanonicalProviderDispatcher()
