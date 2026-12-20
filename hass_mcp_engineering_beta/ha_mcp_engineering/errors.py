"""Stable v2 beta error taxonomy and safe exception mapping."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    AUTHENTICATION_FAILURE = "authentication_failure"
    AUTHORIZATION_FAILURE = "authorization_failure"
    INVALID_REQUEST = "invalid_request"
    VALIDATION_FAILURE = "validation_failure"
    HA_UNAVAILABLE = "home_assistant_unavailable"
    HA_API_ERROR = "home_assistant_api_error"
    HA_TIMEOUT = "home_assistant_timeout"
    LOGBOOK_RESPONSE_LIMIT_EXCEEDED = "logbook_response_limit_exceeded"
    LOGBOOK_BUSY = "logbook_busy"
    READ_BUSY = "read_busy"
    ENTITY_NOT_FOUND = "entity_not_found"
    AUTOMATION_NOT_FOUND = "automation_not_found"
    RESOURCE_NOT_FOUND = "resource_not_found"
    ADDON_NOT_FOUND = "addon_not_found"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    CONFIGURATION_CONFLICT = "configuration_conflict"
    RATE_LIMIT_EXCEEDED = "rate_limit_exceeded"
    INTERNAL_SERVER_ERROR = "internal_server_error"
    CHANGE_PLAN_NOT_FOUND = "change_plan_not_found"
    CHANGE_PLAN_EXPIRED = "change_plan_expired"
    CHANGE_PLAN_NOT_APPROVED = "change_plan_not_approved"
    APPROVAL_HASH_MISMATCH = "approval_hash_mismatch"
    APPROVAL_ALREADY_CONSUMED = "approval_already_consumed"
    EXTERNAL_APPROVAL_REQUIRED = "external_approval_required"
    APPROVAL_AUTHORITY_MISMATCH = "approval_authority_mismatch"
    EXTERNAL_APPROVAL_INVALID = "external_approval_invalid"
    EXTERNAL_APPROVAL_EXPIRED = "external_approval_expired"
    CHANGE_PLAN_REJECTED = "change_plan_rejected"
    STALE_TARGET_STATE = "stale_target_state"
    CHANGE_IN_PROGRESS = "change_in_progress"
    UNSUPPORTED_CHANGE_OPERATION = "unsupported_change_operation"
    HIGH_RISK_CHANGE_REJECTED = "high_risk_change_rejected"
    PROHIBITED_CHANGE = "prohibited_change"
    POLICY_SNAPSHOT_REQUIRED = "policy_snapshot_required"
    POLICY_SNAPSHOT_MISMATCH = "policy_snapshot_mismatch"
    ELEVATED_RISK_ACKNOWLEDGEMENT_REQUIRED = (
        "elevated_risk_acknowledgement_required"
    )
    SAFETY_CRITICAL_ACKNOWLEDGEMENT_REQUIRED = (
        "safety_critical_acknowledgement_required"
    )
    SAFETY_CRITICAL_ACKNOWLEDGEMENT_MISMATCH = (
        "safety_critical_acknowledgement_mismatch"
    )
    APPROVAL_PRINCIPAL_MISMATCH = "approval_principal_mismatch"
    APPROVAL_SEQUENCE_FAILURE = "approval_sequence_failure"
    AUTOMATION_VALIDATION_FAILED = "automation_validation_failed"
    AUTOMATION_APPLY_FAILED = "automation_apply_failed"
    AUTOMATION_VERIFICATION_FAILED = "automation_verification_failed"
    CONFIGURATION_VALIDATION_FAILED = "configuration_validation_failed"
    CONFIGURATION_PROJECTION_UNREVIEWABLE = (
        "configuration_projection_unreviewable"
    )
    CONFIGURATION_APPLY_FAILED = "configuration_apply_failed"
    CONFIGURATION_VERIFICATION_FAILED = "configuration_verification_failed"
    CONFIGURATION_PARTIAL_FAILURE = "configuration_partial_failure"
    ROLLBACK_NOT_AVAILABLE = "rollback_not_available"
    ROLLBACK_APPROVAL_REQUIRED = "rollback_approval_required"
    ROLLBACK_FAILED = "rollback_failed"
    CHANGE_PLAN_STORAGE_ERROR = "change_plan_storage_error"
    EXECUTION_TASK_NOT_FOUND = "execution_task_not_found"
    EXECUTION_TASK_STORAGE_ERROR = "execution_task_storage_error"
    EXECUTION_TASK_INVALID_STATE = "execution_task_invalid_state"
    CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH = (
        "cancellation_not_permitted_after_dispatch"
    )
    BACKUP_PROVIDER_UNAVAILABLE = "backup_provider_unavailable"
    BACKUP_PERMISSION_FAILURE = "backup_permission_failure"
    BACKUP_CREATION_REJECTED = "backup_creation_rejected"
    BACKUP_CREATION_FAILED = "backup_creation_failed"
    BACKUP_OPERATION_TIMEOUT = "backup_operation_timeout"
    BACKUP_VERIFICATION_TIMEOUT = "backup_verification_timeout"
    BACKUP_VERIFICATION_FAILED = "backup_verification_failed"
    BACKUP_DISPATCH_INDETERMINATE = "backup_dispatch_indeterminate"
    OPERATIONAL_PROVIDER_UNAVAILABLE = "operational_provider_unavailable"
    SELF_ADDON_IDENTITY_UNAVAILABLE = (
        "self_addon_identity_unavailable"
    )
    OPERATIONAL_CONTRACT_MISMATCH = "operational_contract_mismatch"
    OPERATIONAL_VALIDATION_FAILED = "operational_validation_failed"
    OPERATIONAL_ACTION_REJECTED = "operational_action_rejected"
    OPERATIONAL_VERIFICATION_PENDING = "operational_verification_pending"
    OPERATIONAL_VERIFICATION_FAILED = "operational_verification_failed"
    OPERATIONAL_DISPATCH_INDETERMINATE = (
        "operational_dispatch_indeterminate"
    )
    DUPLICATE_APPLY_ATTEMPT = "duplicate_apply_attempt"
    INTERNAL_INVARIANT_VIOLATION = "internal_invariant_violation"
    INVALID_CURSOR = "invalid_cursor"
    STALE_CURSOR = "stale_cursor"
    ANALYSIS_UNAVAILABLE = "analysis_unavailable"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_ERROR = "provider_error"
    PROVIDER_PROHIBITED = "provider_prohibited"
    UPSTREAM_DASHBOARD_NOT_CONFIGURED = "upstream_dashboard_not_configured"
    UPSTREAM_DASHBOARD_AUTHENTICATION_FAILED = (
        "upstream_dashboard_authentication_failed"
    )
    UPSTREAM_DASHBOARD_ENDPOINT_REJECTED = "upstream_dashboard_endpoint_rejected"
    UPSTREAM_DASHBOARD_CONNECTION_FAILED = "upstream_dashboard_connection_failed"
    UPSTREAM_DASHBOARD_TIMEOUT = "upstream_dashboard_timeout"
    UPSTREAM_DASHBOARD_PROTOCOL_ERROR = "upstream_dashboard_protocol_error"
    UPSTREAM_DASHBOARD_INVALID_RESPONSE = "upstream_dashboard_invalid_response"
    UPSTREAM_DASHBOARD_REQUIRED_TOOL_MISSING = (
        "upstream_dashboard_required_tool_missing"
    )
    UPSTREAM_DASHBOARD_SCHEMA_INCOMPATIBLE = (
        "upstream_dashboard_schema_incompatible"
    )
    UPSTREAM_DASHBOARD_SERVER_IDENTITY_MISMATCH = (
        "upstream_dashboard_server_identity_mismatch"
    )
    UPSTREAM_DASHBOARD_VERSION_MISMATCH = (
        "upstream_dashboard_version_mismatch"
    )
    UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH = (
        "upstream_dashboard_reviewed_contract_mismatch"
    )
    UPSTREAM_DASHBOARD_REVIEWED_ANNOTATION_MISMATCH = (
        "upstream_dashboard_reviewed_annotation_mismatch"
    )
    UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE = (
        "upstream_dashboard_unsupported_trust_profile"
    )
    UPSTREAM_DASHBOARD_PROHIBITED_ARGUMENT = (
        "upstream_dashboard_prohibited_argument"
    )
    UPSTREAM_DASHBOARD_HASH_CONTRACT_MISMATCH = (
        "upstream_dashboard_hash_contract_mismatch"
    )
    UPSTREAM_DASHBOARD_UPSTREAM_ERROR = "upstream_dashboard_upstream_error"
    UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE = "upstream_dashboard_response_too_large"
    UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION = "upstream_dashboard_no_saved_configuration"
    DASHBOARD_NOT_FOUND = "dashboard_not_found"
    UPSTREAM_DASHBOARD_INTERNAL_ERROR = "upstream_dashboard_internal_error"


@dataclass(frozen=True)
class ErrorDefinition:
    message: str
    retryable: bool
    http_status: int
    mcp_mapping: str
    safe_detail_fields: tuple[str, ...] = (
        "reason",
        "operation",
        "resource_id",
        "status",
        "endpoint_category",
    )


ERROR_CATALOG: dict[ErrorCode, ErrorDefinition] = {
    ErrorCode.AUTHENTICATION_FAILURE: ErrorDefinition("Authentication failed.", False, 404, "invalid_request"),
    ErrorCode.AUTHORIZATION_FAILURE: ErrorDefinition(
        "The operation is not authorized.",
        False,
        403,
        "invalid_request",
        safe_detail_fields=(
            "endpoint_category",
            "operation",
            "resource_id",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.INVALID_REQUEST: ErrorDefinition("The request is invalid.", False, 400, "invalid_request"),
    ErrorCode.VALIDATION_FAILURE: ErrorDefinition("Request validation failed.", False, 422, "invalid_params"),
    ErrorCode.HA_UNAVAILABLE: ErrorDefinition("Home Assistant is unavailable.", True, 503, "internal_error"),
    ErrorCode.HA_API_ERROR: ErrorDefinition("Home Assistant rejected the request.", False, 502, "internal_error"),
    ErrorCode.HA_TIMEOUT: ErrorDefinition("Home Assistant timed out.", True, 504, "internal_error"),
    ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED: ErrorDefinition(
        "The logbook response exceeds a processing limit. Reduce hours or select one entity.",
        False, 413, "invalid_request",
        # HAMCP-751: a skipped oversized sub-window's continuation (G4).
        safe_detail_fields=("reason", "limit", "endpoint_category", "continuation"),
    ),
    ErrorCode.LOGBOOK_BUSY: ErrorDefinition(
        "A logbook read is still running. Wait for it to finish before another request.",
        True, 409, "server_error",
    ),
    # HAMCP-513: one shared retryable refusal for a bounded read that found
    # no free read slot (history slices, incident logs and Core logs).
    ErrorCode.READ_BUSY: ErrorDefinition(
        "Another read is in progress. Retry after it completes.",
        True, 409, "server_error",
    ),
    ErrorCode.ENTITY_NOT_FOUND: ErrorDefinition("The entity was not found.", False, 404, "invalid_params"),
    ErrorCode.AUTOMATION_NOT_FOUND: ErrorDefinition("The automation was not found.", False, 404, "invalid_params"),
    ErrorCode.RESOURCE_NOT_FOUND: ErrorDefinition("The requested resource was not found.", False, 404, "invalid_params"),
    ErrorCode.ADDON_NOT_FOUND: ErrorDefinition(
        "The requested installed add-on was not found.",
        False,
        404,
        "invalid_params",
    ),
    ErrorCode.UNSUPPORTED_OPERATION: ErrorDefinition("The operation is unsupported.", False, 405, "method_not_found"),
    ErrorCode.CONFIGURATION_CONFLICT: ErrorDefinition("The configuration conflicts with current state.", False, 409, "invalid_request"),
    ErrorCode.RATE_LIMIT_EXCEEDED: ErrorDefinition("The request rate limit was exceeded.", True, 429, "server_error"),
    ErrorCode.INTERNAL_SERVER_ERROR: ErrorDefinition("An internal server error occurred.", False, 500, "internal_error"),
    ErrorCode.CHANGE_PLAN_NOT_FOUND: ErrorDefinition("The change plan was not found.", False, 404, "invalid_params"),
    ErrorCode.DASHBOARD_NOT_FOUND: ErrorDefinition("The dashboard was not found.", False, 404, "invalid_params"),
    ErrorCode.CHANGE_PLAN_EXPIRED: ErrorDefinition("The change plan has expired.", False, 409, "invalid_request"),
    ErrorCode.CHANGE_PLAN_NOT_APPROVED: ErrorDefinition("The change plan is not approved.", False, 409, "invalid_request"),
    ErrorCode.APPROVAL_HASH_MISMATCH: ErrorDefinition("The approval does not match the immutable plan content.", False, 409, "invalid_request"),
    ErrorCode.APPROVAL_ALREADY_CONSUMED: ErrorDefinition("The approval has already been consumed.", False, 409, "invalid_request"),
    ErrorCode.EXTERNAL_APPROVAL_REQUIRED: ErrorDefinition("External Home Assistant administrator approval is required.", False, 409, "invalid_request"),
    ErrorCode.APPROVAL_AUTHORITY_MISMATCH: ErrorDefinition("The plan uses an approval authority that cannot authorize this release.", False, 409, "invalid_request"),
    ErrorCode.EXTERNAL_APPROVAL_INVALID: ErrorDefinition("The external approval challenge is invalid or no longer active.", False, 409, "invalid_request"),
    ErrorCode.EXTERNAL_APPROVAL_EXPIRED: ErrorDefinition("The external approval challenge has expired.", False, 409, "invalid_request"),
    ErrorCode.CHANGE_PLAN_REJECTED: ErrorDefinition("The change plan was rejected and cannot be reopened.", False, 409, "invalid_request"),
    ErrorCode.STALE_TARGET_STATE: ErrorDefinition("Home Assistant state changed after planning.", False, 409, "invalid_request"),
    ErrorCode.CHANGE_IN_PROGRESS: ErrorDefinition("Another governed change is in progress for this target.", True, 409, "server_error"),
    ErrorCode.UNSUPPORTED_CHANGE_OPERATION: ErrorDefinition("The requested change operation is unsupported.", False, 405, "method_not_found"),
    ErrorCode.HIGH_RISK_CHANGE_REJECTED: ErrorDefinition("High-risk changes cannot be approved or applied in this milestone.", False, 403, "invalid_request"),
    ErrorCode.PROHIBITED_CHANGE: ErrorDefinition(
        "Policy prohibits this change.", False, 403, "invalid_request"
    ),
    ErrorCode.POLICY_SNAPSHOT_REQUIRED: ErrorDefinition(
        "The plan predates the required policy snapshot and must be recreated.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.POLICY_SNAPSHOT_MISMATCH: ErrorDefinition(
        "The persisted policy snapshot does not match the immutable plan.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.ELEVATED_RISK_ACKNOWLEDGEMENT_REQUIRED: ErrorDefinition(
        "A separate elevated-risk acknowledgement is required.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.SAFETY_CRITICAL_ACKNOWLEDGEMENT_REQUIRED: ErrorDefinition(
        "A separate per-object safety-critical acknowledgement is required.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.SAFETY_CRITICAL_ACKNOWLEDGEMENT_MISMATCH: ErrorDefinition(
        "The safety-critical acknowledgement does not match the plan's exact objects.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.APPROVAL_PRINCIPAL_MISMATCH: ErrorDefinition(
        "The elevated-risk acknowledgement must use the same administrator.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.APPROVAL_SEQUENCE_FAILURE: ErrorDefinition(
        "The administrator approval actions were attempted out of sequence.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.AUTOMATION_VALIDATION_FAILED: ErrorDefinition("The proposed automation failed validation.", False, 422, "invalid_params"),
    ErrorCode.AUTOMATION_APPLY_FAILED: ErrorDefinition("Home Assistant could not apply the automation change.", False, 502, "internal_error"),
    ErrorCode.AUTOMATION_VERIFICATION_FAILED: ErrorDefinition("The stored automation did not match the approved configuration.", False, 409, "internal_error"),
    ErrorCode.CONFIGURATION_VALIDATION_FAILED: ErrorDefinition("The proposed configuration operation failed validation.", False, 422, "invalid_params"),
    ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE: ErrorDefinition(
        "The proposed configuration cannot be represented by a complete, trustworthy approval review.",
        False,
        422,
        "invalid_params",
        safe_detail_fields=(
            "endpoint_category",
            "resource_id",
            "operation_id",
            "projection_error",
        ),
    ),
    ErrorCode.CONFIGURATION_APPLY_FAILED: ErrorDefinition("Home Assistant could not apply the configuration operation.", False, 502, "internal_error"),
    ErrorCode.CONFIGURATION_VERIFICATION_FAILED: ErrorDefinition("The stored resource did not match the approved configuration.", False, 409, "internal_error"),
    ErrorCode.CONFIGURATION_PARTIAL_FAILURE: ErrorDefinition("The ordered configuration plan stopped after a write attempt left the overall result partial or uncertain.", False, 409, "internal_error"),
    ErrorCode.ROLLBACK_NOT_AVAILABLE: ErrorDefinition("Rollback is not available for this change.", False, 409, "invalid_request"),
    ErrorCode.ROLLBACK_APPROVAL_REQUIRED: ErrorDefinition("Rollback requires a separate approval.", False, 409, "invalid_request"),
    ErrorCode.ROLLBACK_FAILED: ErrorDefinition("The governed rollback failed.", False, 502, "internal_error"),
    ErrorCode.CHANGE_PLAN_STORAGE_ERROR: ErrorDefinition("Governance storage is unavailable.", True, 503, "internal_error"),
    ErrorCode.EXECUTION_TASK_NOT_FOUND: ErrorDefinition(
        "The execution task was not found.",
        False,
        404,
        "invalid_params",
    ),
    ErrorCode.EXECUTION_TASK_STORAGE_ERROR: ErrorDefinition(
        "Execution-task storage is unavailable.",
        True,
        503,
        "internal_error",
    ),
    ErrorCode.EXECUTION_TASK_INVALID_STATE: ErrorDefinition(
        "The execution task cannot perform that lifecycle transition.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH: ErrorDefinition(
        "An execution task cannot be cancelled after dispatch intent was recorded.",
        False,
        409,
        "invalid_request",
        safe_detail_fields=(
            "endpoint_category",
            "operation",
            "resource_id",
            "task_id",
            "task_state",
            "provider_dispatch_occurred",
        ),
    ),
    ErrorCode.BACKUP_PROVIDER_UNAVAILABLE: ErrorDefinition(
        "The reviewed backup provider is unavailable.",
        True,
        503,
        "internal_error",
        safe_detail_fields=(
            "reason",
            "operation",
            "resource_id",
            "status",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "backup_creation_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.BACKUP_PERMISSION_FAILURE: ErrorDefinition("The backup provider lacks the required permission.", False, 403, "invalid_request"),
    ErrorCode.BACKUP_CREATION_REJECTED: ErrorDefinition("The backup request was rejected before creation could begin.", False, 409, "invalid_request"),
    ErrorCode.BACKUP_CREATION_FAILED: ErrorDefinition("Home Assistant reported that backup creation failed.", False, 502, "internal_error"),
    ErrorCode.BACKUP_OPERATION_TIMEOUT: ErrorDefinition("The backup operation did not complete within its bounded verification window.", False, 504, "internal_error"),
    ErrorCode.BACKUP_VERIFICATION_TIMEOUT: ErrorDefinition("Backup verification is still required; creation will not be retried.", False, 504, "internal_error"),
    ErrorCode.BACKUP_VERIFICATION_FAILED: ErrorDefinition("Independent backup readback did not satisfy the approved verification contract.", False, 409, "internal_error"),
    ErrorCode.BACKUP_DISPATCH_INDETERMINATE: ErrorDefinition("Backup dispatch may have occurred; verification is required and creation will not be retried.", False, 409, "internal_error"),
    ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE: ErrorDefinition(
        "The reviewed operational provider is unavailable.",
        True,
        503,
        "internal_error",
        safe_detail_fields=(
            "reason",
            "operation",
            "resource_id",
            "status",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.SELF_ADDON_IDENTITY_UNAVAILABLE: ErrorDefinition(
        "The current Engineering add-on identity could not be verified.",
        True,
        503,
        "internal_error",
        safe_detail_fields=(
            "endpoint_category",
            "operation",
            "resource_id",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_CONTRACT_MISMATCH: ErrorDefinition(
        "The operational provider no longer matches the reviewed contract.",
        False,
        409,
        "internal_error",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_VALIDATION_FAILED: ErrorDefinition(
        "Operational safety validation failed before dispatch.",
        False,
        422,
        "invalid_params",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_ACTION_REJECTED: ErrorDefinition(
        "The reviewed operational action was rejected.",
        False,
        409,
        "invalid_request",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_VERIFICATION_PENDING: ErrorDefinition(
        "The action was dispatched once and verification remains pending; it will not be redispatched.",
        False,
        409,
        "internal_error",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_VERIFICATION_FAILED: ErrorDefinition(
        "Post-operation readback did not satisfy the approved verification contract.",
        False,
        409,
        "internal_error",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.OPERATIONAL_DISPATCH_INDETERMINATE: ErrorDefinition(
        "The action may have been dispatched; readback-only reconciliation is required and dispatch will not be repeated.",
        False,
        409,
        "internal_error",
        safe_detail_fields=(
            "operation",
            "resource_id",
            "endpoint_category",
            "failure_category",
            "failure_stage",
            "provider_dispatch_occurred",
            "action_attempted",
            "fallback",
            "fallback_occurred",
            "required_action",
        ),
    ),
    ErrorCode.DUPLICATE_APPLY_ATTEMPT: ErrorDefinition("The operational apply already reached a recorded outcome and will not be repeated.", False, 409, "invalid_request"),
    ErrorCode.INTERNAL_INVARIANT_VIOLATION: ErrorDefinition("An operational governance invariant failed closed.", False, 500, "internal_error"),
    ErrorCode.INVALID_CURSOR: ErrorDefinition("The pagination cursor is invalid.", False, 400, "invalid_params"),
    ErrorCode.STALE_CURSOR: ErrorDefinition(
        "The pagination snapshot expired or its dependency index changed; restart pagination.",
        False,
        409,
        "invalid_request",
    ),
    ErrorCode.ANALYSIS_UNAVAILABLE: ErrorDefinition("Analysis evidence is unavailable.", True, 503, "internal_error"),
    ErrorCode.PROVIDER_UNAVAILABLE: ErrorDefinition("The required capability provider is unavailable.", False, 503, "internal_error"),
    ErrorCode.PROVIDER_TIMEOUT: ErrorDefinition("The capability provider timed out.", True, 504, "internal_error"),
    ErrorCode.PROVIDER_ERROR: ErrorDefinition("The capability provider failed.", True, 502, "internal_error"),
    ErrorCode.PROVIDER_PROHIBITED: ErrorDefinition("Provider policy prohibits this operation or fallback.", False, 403, "invalid_request"),
    ErrorCode.UPSTREAM_DASHBOARD_NOT_CONFIGURED: ErrorDefinition(
        "The upstream dashboard provider is not configured.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_AUTHENTICATION_FAILED: ErrorDefinition(
        "The upstream dashboard provider rejected authentication.",
        False,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_ENDPOINT_REJECTED: ErrorDefinition(
        "The configured upstream dashboard endpoint or secret path was rejected.",
        False,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_CONNECTION_FAILED: ErrorDefinition(
        "The upstream dashboard provider could not be reached.",
        True,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_TIMEOUT: ErrorDefinition(
        "The upstream dashboard provider timed out.",
        True,
        504,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_PROTOCOL_ERROR: ErrorDefinition(
        "The upstream dashboard provider returned an incompatible MCP protocol response.",
        False,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_INVALID_RESPONSE: ErrorDefinition(
        "The upstream dashboard provider returned an invalid response.",
        False,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_REQUIRED_TOOL_MISSING: ErrorDefinition(
        "The required upstream dashboard read tool is unavailable.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_SCHEMA_INCOMPATIBLE: ErrorDefinition(
        "The required upstream dashboard read schema is incompatible.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_SERVER_IDENTITY_MISMATCH: ErrorDefinition(
        "The upstream dashboard server identity does not match the reviewed profile.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_VERSION_MISMATCH: ErrorDefinition(
        "The upstream dashboard server version does not match the reviewed profile.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_CONTRACT_MISMATCH: ErrorDefinition(
        "The upstream dashboard tool contract does not match the reviewed profile.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_REVIEWED_ANNOTATION_MISMATCH: ErrorDefinition(
        "The upstream dashboard annotations do not match the reviewed profile.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_UNSUPPORTED_TRUST_PROFILE: ErrorDefinition(
        "The upstream dashboard endpoint does not satisfy a supported trust profile.",
        False,
        503,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_PROHIBITED_ARGUMENT: ErrorDefinition(
        "The dashboard provider rejected a prohibited upstream argument.",
        False,
        403,
        "invalid_request",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_HASH_CONTRACT_MISMATCH: ErrorDefinition(
        "The upstream dashboard hash contract could not be verified.",
        False,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_UPSTREAM_ERROR: ErrorDefinition(
        "The upstream dashboard read failed.",
        True,
        502,
        "internal_error",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE: ErrorDefinition(
        "The dashboard configuration exceeds the Engineering response limit.",
        False,
        413,
        "invalid_request",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_NO_SAVED_CONFIGURATION: ErrorDefinition(
        "Home Assistant has no saved configuration for this dashboard (it may be auto-generated).",
        False,
        404,
        "invalid_params",
    ),
    ErrorCode.UPSTREAM_DASHBOARD_INTERNAL_ERROR: ErrorDefinition(
        "The upstream dashboard provider encountered an internal error.",
        False,
        500,
        "internal_error",
    ),
}


class EngineeringServerError(RuntimeError):
    code = ErrorCode.INTERNAL_SERVER_ERROR

    def __init__(self, message: str | None = None, *, details: dict[str, Any] | None = None):
        definition = ERROR_CATALOG[self.code]
        super().__init__(message or definition.message)
        self.safe_message = message or definition.message
        self.details = details or {}

    @property
    def retryable(self) -> bool:
        return ERROR_CATALOG[self.code].retryable


class ConfigurationError(EngineeringServerError):
    code = ErrorCode.VALIDATION_FAILURE


class AuthenticationError(EngineeringServerError):
    code = ErrorCode.AUTHENTICATION_FAILURE


class AuthorizationError(EngineeringServerError):
    code = ErrorCode.AUTHORIZATION_FAILURE

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        call_not_sent: bool = False,
    ):
        super().__init__(message, details=details)
        # HAMCP-181 b2-A: the WebSocket client sets this only when
        # authorization failed before the command frame was written.
        self.call_not_sent = call_not_sent is True


class InvalidRequestError(EngineeringServerError):
    code = ErrorCode.INVALID_REQUEST


class HomeAssistantUnavailableError(EngineeringServerError):
    code = ErrorCode.HA_UNAVAILABLE


class HomeAssistantApiError(EngineeringServerError):
    code = ErrorCode.HA_API_ERROR


class HomeAssistantTimeoutError(EngineeringServerError):
    code = ErrorCode.HA_TIMEOUT


class EntityNotFoundError(EngineeringServerError):
    code = ErrorCode.ENTITY_NOT_FOUND


class AutomationNotFoundError(EngineeringServerError):
    code = ErrorCode.AUTOMATION_NOT_FOUND


class GovernanceError(EngineeringServerError):
    def __init__(
        self,
        code: ErrorCode,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        retryable: bool | None = None,
    ):
        self.code = code
        # HAMCP-742: an explicit ``retryable`` overrides the catalog value for
        # this one refusal (an apply in an open Core restart window answers
        # as reads in that window do); ``None`` keeps the catalog value.
        self._retryable_override = retryable
        super().__init__(message, details=details)

    @property
    def retryable(self) -> bool:
        override = getattr(self, "_retryable_override", None)
        if override is not None:
            return override
        return ERROR_CATALOG[self.code].retryable


# Dashboard-provider failure categories meaning the exact reviewed provider was
# not admitted (contract, release identity or attestation), raised before any
# upstream tools/call. A same-input retry cannot succeed until the provider
# changes. Signed-registry availability categories keep their own mapping.
DASHBOARD_ADMISSION_REFUSAL_CATEGORIES = frozenset({
    "annotation_mismatch",
    "input_schema_mismatch",
    "output_contract_mismatch",
    "required_tool_missing",
    "reviewed_annotation_mismatch",
    "reviewed_contract_mismatch",
    "runtime_descriptor_semantic_drift",
    "schema_incompatible",
    "security_contract_mismatch",
    "server_identity_mismatch",
    "unsupported_protocol_version",
    "unsupported_trust_profile",
    "upstream_attestation_missing",
    "upstream_attestation_revoked",
    "upstream_contract_family_unknown",
    "upstream_input_contract_mismatch",
    "upstream_output_contract_mismatch",
    "upstream_runtime_contract_mismatch",
    "upstream_security_contract_mismatch",
    "upstream_version_mismatch",
})


class DashboardProviderError(EngineeringServerError):
    """Safe dashboard-provider error with a stable public code."""

    def __init__(
        self,
        code: ErrorCode,
        *,
        details: dict[str, Any] | None = None,
    ):
        if not code.value.startswith("upstream_dashboard_") and code != ErrorCode.DASHBOARD_NOT_FOUND:
            raise ValueError("DashboardProviderError requires a dashboard error code")
        self.code = code
        super().__init__(details=details)


# Compatibility name retained for the scaffold imports.
HomeAssistantError = HomeAssistantApiError


def error_definition(code: ErrorCode | str) -> ErrorDefinition:
    return ERROR_CATALOG[ErrorCode(code)]


# HAMCP-570: a client reply carries a closed reason, never a Python class
# name; the class stays in the audit and log records.
UNMAPPED_EXCEPTION_REASONS = frozenset({"invalid_json", "invalid_arguments", "unclassified"})


def map_exception(exc: Exception) -> tuple[ErrorCode, str, bool, dict[str, Any]]:
    if isinstance(exc, EngineeringServerError):
        return exc.code, exc.safe_message, exc.retryable, dict(exc.details)
    if isinstance(exc, (ValueError, TypeError, json_error_types())):
        definition = ERROR_CATALOG[ErrorCode.INVALID_REQUEST]
        # JSONDecodeError subclasses ValueError, so it is tested first.
        reason = "invalid_json" if isinstance(exc, json_error_types()) else "invalid_arguments"
        return ErrorCode.INVALID_REQUEST, definition.message, definition.retryable, {
            "reason": reason
        }
    definition = ERROR_CATALOG[ErrorCode.INTERNAL_SERVER_ERROR]
    return ErrorCode.INTERNAL_SERVER_ERROR, definition.message, definition.retryable, {
        "reason": "unclassified"
    }


def json_error_types():
    import json

    return json.JSONDecodeError


# HAMCP-570 (Q16 option 1, extended by Q20 A): FailureResponse.error names
# only exception classes Engineering itself defines, under ha_mcp_engineering:
# the EngineeringServerError family and every other class. A builtin or
# third-party class maps to a closed label. tests/test_hamcp570_reason_class.py
# pins this set to the classes the package defines.
CLIENT_ERROR_NAMES = frozenset({
    "EngineeringServerError",
    # EngineeringServerError subclasses.
    "AnalysisError",
    "AuthenticationError",
    "AuthorizationError",
    "AutomationNotFoundError",
    "BackupInventoryError",
    "CaptureError",
    "ConfigurationDefinitionsError",
    "ConfigurationError",
    "ConfigurationMutationCompletedUnexpectedlyError",
    "ConfigurationMutationNotDispatchedError",
    "CoreReadError",
    "DashboardProviderError",
    "DeviceConfigurationRefusal",
    "EntityMetadataUpdateErrorResult",
    "EntityNotFoundError",
    "EntityReconciliationError",
    "FanRefusal",
    "GovernanceError",
    "HelperOptionsSubmitUncertain",
    "HelperRefusal",
    "HelperSettingsError",
    "HistorySlicesError",
    "HomeAssistantApiError",
    "HomeAssistantTimeoutError",
    "HomeAssistantUnavailableError",
    "IncidentLogsError",
    "InspectionError",
    "InvalidRequestError",
    "MarketplaceError",
    "PowerRefusal",
    "RecorderSettingsError",
    "ScriptTraceError",
    "SearchError",
    "SecurityMetadataError",
    "StateRunsError",
    "StatisticsReadError",
    "SkillLibraryError",  # HAMCP-640: shipped skill library integrity
    "TopologyError",
    "TraceSnapshotError",
    "UnsafeRequestPathError",
    # Every other Engineering exception class (Q20 A).
    "AcknowledgementPersistenceUncertain",
    "AcknowledgementStorageError",
    "AdapterContractViolation",
    "AdapterRegistryError",
    "ApprovalProjectionError",
    "ArtifactStorageError",
    "AtomicityGateError",
    "AutomationVerificationNormalizationError",
    "AvailabilityExposureContractError",
    "BaselineValidationError",
    "BeforeDispatchFailure",
    "BlindRedispatchProhibited",
    "BulkExecutorClosed",
    "CatalogValidationFailure",
    "ChangePlanStorageError",
    "CompatibilityFamilyError",
    "CompatibilityModelError",
    "CompositeDeviceCompatibilityError",
    "ConfigurationDeleteProviderError",
    "ConfigurationDeleteRefusal",
    "ContractValidationError",
    "CoreReadmissionError",
    "DashboardFoundationError",
    "DashboardMetadataContractError",
    "DashboardMetadataRefusal",
    "DashboardSaveError",
    "DashboardTransportError",
    "Deferred",
    "DependencyFenceError",
    "DependencyRefreshWithheld",
    "Discontinuity",
    "DispatchAuthorityRefused",
    "DuplicateExecutionActive",
    "DurableLockError",
    "EntityMetadataEvidenceUnavailable",
    "EntityMetadataProviderError",
    "EntityMetadataRefusal",
    "EntityMetadataStateError",
    "EnvelopeKeyWithheld",
    "ExecutionClaimLost",
    "ExecutionRecordCorrupt",
    "ExecutionStorageError",
    "ExecutionTaskStorageError",
    "FilterValueInvalid",
    "FlowLedgerError",
    "HaMcpAuthorityError",
    "HeldFlowRefused",
    "HelperOptionsContractError",
    "HelperOptionsProviderError",
    "HelperOptionsRefusal",
    "HelperStateGatewayError",
    "HistoryTimeOffsetRequired",
    "IdentityMismatch",
    "InputSelectGatewayError",
    "InputSelectOptionRefusal",
    "Invalid",
    "JournalError",
    "JournalShapeError",
    "KnownUpstreamCompatibilityError",
    "LabelRegistryContractError",
    "LifecycleGatewayError",
    "LockConflict",
    "LockLeaseExpired",
    "LockOwnershipError",
    "LockRecordCorrupt",
    "LockStorageError",
    "LockWaitCancelled",
    "LockWaitTimeout",
    "McpSdkCompatibilityError",
    "NativeEnvelopeFailed",
    "NativeOperationalError",
    "ObservationRefused",
    "OperationExecutorError",
    "OperationalAdapterError",
    "OperationalBackupProviderError",
    "OperationalGatewayError",
    "OperationalLifecycleProviderError",
    "OptionalBindingError",
    "OptionsRefusal",  # HAMCP-809 (J-ERR, D105b)
    "PageFailure",
    "PageTooLarge",
    "PatchCompilationError",
    "PatchValidationError",
    "PlanContentRefused",
    "PlanHealthSnapshotSuperseded",
    "PlanningError",
    "PlatformResourceNotFound",
    "PreIntentRetryRequired",
    "PredispatchAuthorityRefused",
    "PreparedOperationInvalid",
    "ProofRefused",
    "ProviderAdmissionError",
    "ProviderAuthorityUnavailableError",
    "RawEvidenceError",
    "ReadTierUnavailable",
    "ReceiptBusy",
    "ReceiptStorageError",
    "RegistryValidationError",
    "ReleaseRegistryOperationalError",
    "ReverificationRefused",
    "RiskAnalysisError",
    "RouteOnlySecretPathError",
    "SceneConfigurationContractError",
    "SceneConfigurationRefusal",
    "SealFailed",
    "SearchSubcallPageFailure",
    "SearchSubcallPageTooLarge",
    "SectionRefused",
    "SelfAddonIdentityError",
    "SemanticDiffError",
    "SemanticProjectionError",
    "SeparatorOnlySecretPathError",
    "SimulatedProcessLoss",
    "StateReadbackIncomplete",
    "StaticToolTargetRefused",
    "StatsCapExceeded",
    "StoreError",
    "SupervisorAddonError",  # HAMCP-809 (J-ERR, D105b)
    "TaskHealthSnapshotSuperseded",
    "TimeBasisMismatch",
    "TimeZoneUnavailable",
    "TransportFailure",  # HAMCP-809 (J-ERR, D105b)
    "UnrecordedLockAuthorityError",
    "UpstreamEndpointRefused",
    "UpstreamToolPolicyError",
    "ValidationContextSuperseded",  # HAMCP-768 D1h: internal health context move
    "VerificationError",
    "YamlReadRefusal",
    "_AnalysisLimit",
    "_Bound",
    "_ConfirmationRequired",
    "_Drift",
    "_DuplicateJsonMember",
    "_EncodingRefused",
    "_EntryUnreadable",
    "_GatewayFailure",
    "_HeldSessionEnded",
    "_Invalid",
    "_ItemNotRead",
    "_NonFiniteJsonConstant",
    "_ParseRefused",
    "_Reread",
    "_Skip",
    "_SourceFailed",
    "_Unbounded",
    "_Undefined",
})
# A listed name counts only for a class defined in this package.
_ENGINEERING_MODULE_PREFIX = "ha_mcp_engineering."
INVALID_REQUEST_LABEL = "InvalidRequest"
INTERNAL_ERROR_LABEL = "InternalError"
# Closed snake_case categories for a class outside EngineeringServerError; an
# EngineeringServerError reports its ErrorCode value.
TIMEOUT_CATEGORY = "timeout"
IO_ERROR_CATEGORY = "io_error"


def client_error_name(exc: BaseException) -> str:
    """The closed FailureResponse.error value for ``exc``."""

    cls = type(exc)
    if cls.__name__ in CLIENT_ERROR_NAMES and cls.__module__.startswith(_ENGINEERING_MODULE_PREFIX):
        return cls.__name__
    if isinstance(exc, EngineeringServerError):
        return "EngineeringServerError"
    if isinstance(exc, (ValueError, TypeError)):
        return INVALID_REQUEST_LABEL
    return INTERNAL_ERROR_LABEL


def client_error_category(exc: BaseException) -> str:
    """The closed snake_case failure_category / error_category for ``exc``."""

    if isinstance(exc, EngineeringServerError):
        code = getattr(exc, "code", None)
        if isinstance(code, ErrorCode):
            return code.value
        return ErrorCode.INTERNAL_SERVER_ERROR.value
    # TimeoutError subclasses OSError, so it is tested first.
    if isinstance(exc, TimeoutError):
        return TIMEOUT_CATEGORY
    if isinstance(exc, OSError):
        return IO_ERROR_CATEGORY
    if isinstance(exc, (ValueError, TypeError)):
        return ErrorCode.INVALID_REQUEST.value
    return ErrorCode.INTERNAL_SERVER_ERROR.value
