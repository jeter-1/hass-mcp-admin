"""Approval, application, verification, rollback, and concurrency workflow."""

from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import json
import os
import re
import secrets
import stat
import time
from typing import Any, Awaitable, Callable, Generator
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import secret_paths, secret_set
from ..audit import AuditLogger, AuditRecord
from ..clients.paths import UnsafeRequestPathError, rest_path
from ..clients.rest import (
    ExpectedHttpStatus,
    HomeAssistantRestClient,
    carried_provider_reason,
)
from ..cooperative import yield_to_due_work as _yield_to_due_work
from ..errors import (
    DASHBOARD_ADMISSION_REFUSAL_CATEGORIES,
    DashboardProviderError,
    EngineeringServerError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    client_error_category,
)
from ..logging_config import get_logger, log_event
from ..models.responses import _compact_json
from ..observability import METRICS, capture_classified_outcomes
from ..request_context import (
    REQUEST_ID_PATTERN,
    current_caller_id,
    current_request_id,
)
from ..sanitization import (
    ReferenceMarkerRegistry,
    SegmentMemo,
    record_marker_collision_refusal,
    cut_text,
    rescan_stored_plan,
    sanitize_untrusted_data,
)
from ..f3_dashboard.approval_projection import (
    build_dashboard_approval_projection,
    validate_dashboard_approval_projection,
)
from ..f3_dashboard.artifact_store import DashboardArtifactStore
from ..f3_dashboard.errors import (
    DashboardFoundationError,
    ProviderAuthorityUnavailableError,
    RiskAnalysisError,
    is_compiler_limit_refusal,
    json_bound_of,
)
from ..f3_dashboard.planning import create_dashboard_update_plan as build_dashboard_update
from ..f3_dashboard.raw_evidence import is_preread_bound_refusal
from ..f3_dashboard.semantic_diff import REDACTED_PREVIEW
from ..f3_dashboard.sensitivity import (
    MAX_SENSITIVE_PATHS,
    effect_sensitive_paths,
)
from ..f3_dashboard.constants import (
    ARTIFACT_SCHEMA,
    MAX_ARTIFACT_BYTES,
    MAX_DESCRIPTION_CHARS,
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    MAX_POINTER_CHARS,
    MAX_TITLE_CHARS,
    NATIVE_DASHBOARD_ARGUMENT_MODEL,
    NATIVE_DASHBOARD_PROVIDER,
    NATIVE_SETTER_COMMAND,
    PRE_NATIVE_DASHBOARD_PROVIDER,
    PRE_NATIVE_DASHBOARD_TOOL,
)
from ..f3_dashboard.json_codec import canonical_json_bytes, engineering_sha256
from ..f3_dashboard.serialization import (
    private_proposal_projection,
    public_proposal_projection,
)
from .historical_policy import (
    HISTORICAL_POLICY_PROJECTION_MODEL,
    HISTORICAL_POLICY_PROJECTION_PROFILES,
    HistoricalPolicyProjectionMatch,
    historical_policy_projection_has_only_approval_mismatch,
    historical_policy_projection_match,
    terminal_nonexecution_projection_match,
)
from .models import (
    ApprovalActionKind,
    ApprovalActionRecord,
    ApprovalPolicyClass,
    ApprovalState,
    ChangeApproval,
    ChangeEvent,
    ChangeOperation,
    ChangePlan,
    ChangeRiskAssessment,
    ChangeRollback,
    ChangeSnapshot,
    ChangeTarget,
    ChangeVerification,
    ConfigurationOperation,
    OperationalPlanDetails,
    PlanStatus,
    RecoveryVerification,
    RiskLevel,
    StepExecutionStatus,
)
from .config_validation import normalize_configuration_validation
from .normalize import (
    AUTOMATION_NORMALIZATION_VERSION,
    normalize_automation,
    stable_hash,
    state_fingerprint,
    structured_diff,
)
from .risk import classify_risk
from .configuration_eligibility import (
    TRIGGER as RETRY_PROOF_TRIGGER,
    ProofRefused,
    derive_proof,
    markers as retry_proof_markers,
    script_baseline,
)
from .physical_effects import (
    CALLED_SCRIPT_MODEL,
    MAX_ACKNOWLEDGED_OBJECTS,
    MAX_CALL_DEPTH,
    MAX_CALLED_SCRIPTS,
    acknowledgement_object_token,
    called_script_references,
    compare_operation,
    compare_physical_effects,
    plan_acknowledgement_binding,
    script_storage_key,
)
from . import configuration_rollback_eligibility as inverse_eligibility
from .projection_diagnostics import (
    PROJECTION_FAILURE_CATEGORY_MODEL,
    UnreadablePlan,
    projection_failure_identification,
)
from . import record_acknowledgement as acknowledgement_ledger
from .record_acknowledgement import (
    AcknowledgementPersistenceUncertain,
    AcknowledgementStorageError,
    AcknowledgementStore,
)
from . import record_inspection
from .policy import (
    POLICY_VERSION,
    configuration_operation_policy,
    evaluate_change_policy,
    persisted_f2_v2_policy_snapshot_matches,
    persisted_historical_policy_snapshot_matches,
    policy_snapshot_matches,
)
from .resources import (
    ConfigurationMutationCompletedUnexpectedlyError,
    ConfigurationMutationNotDispatchedError,
    NAME_ICON_WARNING_HELPER_TYPES,
    RESOURCE_NORMALIZATION_VERSION,
    ResourceVerificationComparison,
    STORAGE_HELPER_UNRECOGNIZED_FIELD_WARNING,
    UPDATE_ONLY_HELPER_TYPES,
    apply_keep_current_fields,
    compare_resource_verification,
    configuration_write_config,
    helper_name_icon_warnings,
    keep_current_fields_refusal,
    normalize_resource_config,
    resource_fingerprint,
    resource_identity_matches,
    MARKER_LIKE_TEXT_ERROR,
    persistence_safety_errors,
    storage_helper_restore_proposal,
    storage_helper_stricter_findings,
    storage_helper_unrecognized_fields,
    structured_resource_diff,
    validate_resource_create_identity,
    validate_resource,
)
from ..f3_runtime import pre_dispatch_reasons
from ..f3_runtime.health_scan import HealthScanFence
from ..f3_runtime.dispatch_facts import (
    PHASE_SEND_UNCERTAIN,
    NOT_SENT_PHASES,
    PHASE_ALREADY_PRESENT,
    PHASE_INTENT_RECORDED_NOT_SENT,
    PHASE_PRE_INTENT,
    SENT_PHASES,
    DISPATCHED_AT_SCOPE_PARENT,
    DispatchFacts,
    dispatch_facts as f3_dispatch_facts,
    legacy_dispatch_facts,
    outcome_counts as dispatch_outcome_counts,
    qualify_counters as dispatch_qualify_counters,
)
from .storage import (
    ChangePlanRepository,
    ChangePlanStorageError,
    PlanContentRefused,
    PlanHealthSnapshotSuperseded,
    PlanRecordEvidence,
    fence_follows,
    is_terminal_plan,
    plan_output_registry,
)
from .task_models import (
    ExecutionTask,
    ExecutionTaskState,
    TERMINAL_TASK_STATES,
    new_execution_task,
    parse_task_timestamp,
)
from .task_storage import (
    F3_EXECUTION_AUTHORITY,
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
    TaskHealthSnapshotSuperseded,
)
from .operational import (
    BackupAdministrationGateway,
    OperationalGatewayError,
    normalize_backup_name,
)
from ..providers import addon_options, supervisor_addons
from ..providers.native_operational import (
    NATIVE_OPERATIONS,
    NATIVE_PROVIDER,
    is_config_entry_id,
    native_provider_evidence,
)
from .operational_lifecycle import (
    CORE_DEPENDENCY_TEXT,
    MANUAL_RESTORE_TEXT,
    UNBOUND_TARGET_WINDOW_TEXT,
    LifecycleGatewayError,
    OperationalLifecycleGateway,
    RESTART_OUTAGE_ELIGIBILITY_WINDOW_SECONDS,
    RELOAD_SERVICES,
    options_state_matches,
)
from .helper_state import (
    HELPER_STATE_PROVIDER,
    HELPER_STATE_PROVIDER_CONTRACT,
    HelperStateGatewayError,
    validate_desired_state,
    validate_input_boolean_entity_id,
)
from .entity_metadata import (
    ENTITY_METADATA_NOT_DISPATCHED_OUTCOME,
    ENTITY_METADATA_NOT_DISPATCHED_TEXT,
    ENTITY_METADATA_RESOURCE_TYPE,
)
from . import entity_metadata_planning
from . import entity_availability_exposure_planning
from . import entity_availability_exposure
from . import label_registry
from . import label_registry_planning
from . import configuration_delete
from . import configuration_delete_planning
from . import created_object_delete
from . import created_object_delete_planning
from . import created_object_rollback
from . import helper_options as helper_options_contract
from . import helper_options_planning
from . import dashboard_metadata as dashboard_metadata_contract
from . import dashboard_metadata_planning
from . import scene_configuration as scene_configuration_contract
from . import scene_configuration_planning
from . import global_reference_disclosure
from .entity_metadata_disclosure import (
    read_cached_dependency_snapshot,
    read_runtime_dependency_snapshot,
)
from . import input_select_option as input_select_contract
from ..ha_core_readmission.routes import (
    SCRIPT_TRACE_PROFILE,
    STORAGE_HELPER_CONFIGURATION_PROFILE,
)
from . import input_select_option_planning
from .input_select_dependency import (
    INPUT_SELECT_DEPENDENCY_COMPATIBLE_MODELS,
    INPUT_SELECT_DEPENDENCY_EXECUTION_MODELS,
    option_trigger_disclosure,
    read_input_select_dependency_risk,
)
from .helper_dependency import (
    HELPER_DEPENDENCY_RISK_COMPATIBLE_MODELS,
    HELPER_DEPENDENCY_RISK_EXECUTION_MODELS,
    HELPER_DEPENDENCY_RISK_MODEL,
    helper_dependency_risk_assessment,
    read_runtime_helper_dependency_risk,
)
from .validation import sanitize_context, validate_automation
from .. import paging
from ..incident_logs.cursor import CursorCodec
from .semantic_projection import (
    SemanticProjectionError,
    build_semantic_projection,
    validate_projection_plan_size,
    validate_semantic_projection,
)


# HAMCP-165: resource types admitted only by an unsigned (dormant) Core
# profile; see ``f3_runtime.runtime.UNSIGNED_PROFILE_REQUIREMENTS``.
DORMANT_PROFILE_RESOURCE_TYPES = frozenset(
    {
        label_registry.LABEL_RESOURCE_TYPE,
        *entity_availability_exposure.RESOURCE_TYPES,
        # HAMCP-106 R1-H1.
        dashboard_metadata_contract.RESOURCE_TYPE,
        # HAMCP-071.
        scene_configuration_contract.RESOURCE_TYPE,
    }
)


# HAMCP-425 (PC-1): list_execution_tasks continuations; one key per process.
EXECUTION_TASK_CURSORS = CursorCodec("list_execution_tasks")
# HAMCP-528 (PC-1): list_change_plans continuations; one key per process.
PLAN_LIST_CURSORS = CursorCodec("list_change_plans")


# A stored refusal code outside this set is reported as "unrecognized".
KNOWN_ERROR_CODE_VALUES = frozenset(code.value for code in ErrorCode)
APPROVAL_AUTHORITY_VERSION = 3
APPROVAL_CHANNEL = "home_assistant_ingress"
APPROVAL_CHALLENGE_TTL = timedelta(minutes=60)
# The anonymous principal that Ingress decisions recorded before HAMCP-205
# when Home Assistant forwarded no user ID. Nothing records it any more; it is
# kept only to recognize those stored decisions, which never authorize
# dispatch (owner decision, HAMCP-205): the plan must be re-approved by a
# verified administrator.
LEGACY_ANONYMOUS_APPROVER_PRINCIPAL = "home_assistant_admin_ingress"
ANONYMOUS_APPROVAL_REAPPROVAL_REASON = "anonymous_approval_requires_reapproval"


def principal_separation_proven(principal: str) -> bool:
    """Return whether an Ingress decision names a distinct identified principal.

    HAMCP-184 F-02: the legacy anonymous principal records that a Home
    Assistant administrator decided through the separate Ingress channel, but
    it does not identify which administrator, so principal separation is not
    proven.
    """

    return principal != LEGACY_ANONYMOUS_APPROVER_PRINCIPAL


def legacy_anonymous_approval(approval: Any) -> bool:
    """Return whether a stored decision names the legacy anonymous principal."""

    return approval.approver_principal == LEGACY_ANONYMOUS_APPROVER_PRINCIPAL


def principal_separation_status(approval: Any) -> dict[str, Any]:
    """Return the truthful public principal-separation projection.

    Records persisted before HAMCP-184 stored ``True`` for the anonymous
    fallback principal; they are projected from the recorded principal so every
    plan read reports the same truth for old and new records. Persisted records
    are never rewritten (F3 approval-bundle hashes bind the stored value).
    """

    evaluated = approval.principal_separation_enforced is not None
    anonymous = evaluated and legacy_anonymous_approval(approval)
    enforced = (
        (approval.principal_separation_enforced is True and not anonymous)
        if evaluated
        else None
    )
    return {
        "evaluated": evaluated,
        "enforced": enforced,
        "reason": (
            # HAMCP-213 OD-4: an unevaluated record has no recorded Ingress
            # decision yet, or it can never be approved.
            (
                "not_approvable"
                if getattr(approval, "bundle_state", None) == "prohibited"
                else "no_decision_recorded"
            )
            if not evaluated
            else "anonymous_fallback_principal" if anonymous
            else "external_administrator_distinct" if enforced
            else "external_principal_not_distinct"
        ),
    }


# HAMCP-213 D1: the ordered second administrator action. The persisted slot
# keeps its historical name ``elevated_risk_acknowledgement``; its ``kind``
# says which action it records. Only the safety-critical acknowledgement uses
# action authority version 4 and binds the recomputed physical-effect
# comparison and the exact acknowledged objects.
SAFETY_CRITICAL_ACKNOWLEDGEMENT_AUTHORITY_VERSION = 4
SECOND_ACTION_PENDING_STATES = {
    ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT: (
        "pending_elevated_risk_acknowledgement"
    ),
    ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT: (
        "pending_safety_critical_acknowledgement"
    ),
}
SECOND_ACTION_EVENT_PREFIXES = {
    ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT: (
        "elevated_risk_acknowledgement"
    ),
    ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT: (
        "safety_critical_acknowledgement"
    ),
}
SECOND_ACTION_VALUES = frozenset(
    kind.value for kind in SECOND_ACTION_PENDING_STATES
)


def second_action_kind(decision: Any) -> ApprovalActionKind | None:
    """Return the decision's ordered second action, or ``None``.

    Callers that need the exact sequence validate it separately; this returns
    the first second-action kind the decision requires.
    """

    if decision is None:
        return None
    for kind in decision.required_acknowledgements:
        if kind in SECOND_ACTION_PENDING_STATES:
            return kind
    return None


def second_action_authority_version(kind: ApprovalActionKind) -> int:
    return (
        SAFETY_CRITICAL_ACKNOWLEDGEMENT_AUTHORITY_VERSION
        if kind is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
        else APPROVAL_AUTHORITY_VERSION
    )


def safety_critical_binding(plan: Any) -> dict[str, Any] | None:
    """Recompute the plan's bounded acknowledgement binding, or ``None``.

    ``None`` means the immutable plan names no acknowledgeable object or more
    than ``MAX_ACKNOWLEDGED_OBJECTS``; either way no acknowledgement can be
    bound to it and the plan fails closed.
    """

    try:
        binding = plan_acknowledgement_binding(plan.operations)
    except Exception:  # noqa: BLE001 - malformed persisted operations fail closed
        return None
    if binding is None or not binding["objects"]:
        return None
    if len(binding["objects"]) > MAX_ACKNOWLEDGED_OBJECTS:
        return None
    return binding


def safety_critical_object_rows(binding: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "operation_id": str(row["operation_id"]),
            "object_id": str(row["object_id"]),
            "object_ref": acknowledgement_object_token(row),
        }
        for row in binding["objects"]
    ]


CONFIGURATION_PLAN_CONTRACT_VERSION = 2
# Bound into every in-memory safety verdict; change it whenever the persisted
# plan safety detector's semantics change so no older verdict can be reused.
SAFETY_VERDICT_DETECTOR_VERSION = "persisted-plan-safety-v1"
BETA6_PROHIBITED_COMPAT_CONTRACT_VERSION = 2
BETA6_LEGACY_EXPIRED_AUTOMATION_CONTRACT_VERSION = 1
OPERATIONAL_PLAN_CONTRACT_VERSION = 3
LIFECYCLE_OPERATIONS = frozenset(
    {
        ChangeOperation.CONTROLLED_RELOAD,
        ChangeOperation.RESTART_ADDON,
        ChangeOperation.RESTART_SELF_ADDON,
        ChangeOperation.START_ADDON,
        ChangeOperation.STOP_ADDON,
        ChangeOperation.UPDATE_ADDON,
        ChangeOperation.SET_ADDON_OPTIONS,
        ChangeOperation.RESTART_HOME_ASSISTANT,
    }
)
# HAMCP-809 (D53): add-on start and stop, native only. ``restart`` keeps
# ``create_addon_restart_plan``'s historical default.
ADDON_PLAN_ACTIONS = {
    "restart": None,
    "start": ChangeOperation.START_ADDON,
    "stop": ChangeOperation.STOP_ADDON,
    "update": ChangeOperation.UPDATE_ADDON,
    "set_addon_options": ChangeOperation.SET_ADDON_OPTIONS,
}
# HAMCP-860 (2.21.0 A2): the two add-on restarts are native and have no flag.
# While this is False, the other four actions (start, stop, update and
# set_addon_options) are refused before any request.  It never decides a
# restart, so no single switch turns on both groups.
ADDON_ACTIONS_BEYOND_RESTART_OFFERED = False
# HAMCP-809 (A2 g, h; A1 O14): the closed password-check result, as the
# sentence the plan and panel show. It is never reported as "not pwned".
ADDON_OPTIONS_PASSWORD_RESULT_TEXT = {
    "match_found": (
        "Password check result: Supervisor's password check found a "
        "password-typed value in its breach list."
    ),
    "failed_enforced": (
        "Password check result: Supervisor's password check could not run "
        "and is enforced."
    ),
    "no_match_or_not_checked": (
        "Password check result: no match was reported, or the check did "
        "not run; this does not mean any password is safe."
    ),
}
ADDON_OPTIONS_MAX_REVIEW_ROWS = 50
ADDON_OPTIONS_REFUSAL_CODES = addon_options.REFUSAL_CODES
ADDON_OPTIONS_NOT_SHOWN_TEXT = "unchanged, value not shown"
# HAMCP-809 (A2 d, e1): an update plan echoes exactly the versions and
# relation it read, so the caller states what it is updating from and to.
ADDON_UPDATE_ACKNOWLEDGEMENT_FIELDS = (
    "installed_version",
    "latest_version",
    "version_relation",
)
ADDON_STATE_OPERATIONS = frozenset(
    {ChangeOperation.START_ADDON, ChangeOperation.STOP_ADDON}
)
ADDON_STATE_ACTIONS = {
    ChangeOperation.START_ADDON: "start",
    ChangeOperation.STOP_ADDON: "stop",
}
# HAMCP-304: an operational plan records its own creation event, never
# ``change_plan_created``. A never-approvable prohibited operational plan is
# recognized only with exactly the event its own create path records.
OPERATIONAL_PLAN_CREATION_EVENTS = {
    ChangeOperation.CREATE_FULL_BACKUP: "operational_backup_plan_created",
    ChangeOperation.CONTROLLED_RELOAD: "controlled_reload_plan_created",
    ChangeOperation.RESTART_ADDON: "restart_addon_plan_created",
    ChangeOperation.RESTART_SELF_ADDON: "restart_self_addon_plan_created",
    ChangeOperation.START_ADDON: "start_addon_plan_created",
    ChangeOperation.STOP_ADDON: "stop_addon_plan_created",
    ChangeOperation.UPDATE_ADDON: "update_addon_plan_created",
    ChangeOperation.SET_ADDON_OPTIONS: "set_addon_options_plan_created",
    ChangeOperation.RESTART_HOME_ASSISTANT: "restart_home_assistant_plan_created",
    ChangeOperation.SET_INPUT_BOOLEAN_STATE: "set_input_boolean_state_plan_created",
    ChangeOperation.SET_INPUT_SELECT_OPTION: "set_input_select_option_plan_created",
}
MAX_CONFIGURATION_OPERATIONS = 8
MAX_PLAN_PROJECTION_FAILURES = 20
# HAMCP-626 (D25): list_plans runs on the event loop, so one call may spend at
# most about this long building rows before it returns a cursor. The row that
# crosses the line is already built, so a page can overshoot by one row.
PLAN_LIST_TIME_BUDGET_SECONDS = 2.0
# HAMCP-738 D1a: on the event loop, list_plans never rebuilds a stale
# projection index in-call; one service-owned background job does, in passes
# that a write during the pass discards. A job runs at most this many passes;
# after a job ends without publishing, no new job starts for this long.
PROJECTION_REBUILD_MAX_PASSES = 3
PROJECTION_REBUILD_BACKOFF_SECONDS = 30.0
PLAN_OBSERVABILITY_CURSOR_VERSION = 3
PLAN_OBSERVABILITY_ORDERING_VERSION = 2
PLAN_OBSERVABILITY_DEFAULT_PAGE_SIZE = 20
PLAN_OBSERVABILITY_MAX_PAGE_SIZE = 100
PLAN_OBSERVABILITY_CURSOR_MAX_CHARS = 2_048
PLAN_OBSERVABILITY_CURSOR_NONCE_BYTES = 12
PLAN_OBSERVABILITY_CURSOR_TAG_BYTES = 16
PLAN_OBSERVABILITY_CURSOR_MAX_OFFSET = (1 << 63) - 1
PLAN_OBSERVABILITY_CURSOR_KEY_CONTEXT = (
    b"ha-mcp-engineering:plan-observability:cursor-encryption-key:v3"
)
PLAN_OBSERVABILITY_CURSOR_ASSOCIATED_DATA = (
    b"ha-mcp-engineering:plan-observability:cursor:v3"
)
PLAN_OBSERVABILITY_CURSOR_BASE64URL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)
PLAN_OBSERVABILITY_RESPONSE_HEADROOM_CHARS = 8_000
PLAN_OBSERVABILITY_FRAGMENT_MODEL = (
    "downstream-profile-canonical-json-utf8-fragment-v1"
)
PLAN_OBSERVABILITY_FRAGMENT_BYTES = 8_192
PLAN_OBSERVABILITY_SECTIONS = frozenset(
    {"summary", "obligation_evidence", "downstream_profiles"}
)
SUPPORTED_CONFIGURATION_RESOURCES = frozenset({"automation", "script", "helper"})
SUPPORTED_HELPER_TYPES = (
    frozenset({"input_boolean", "input_number"}) | UPDATE_ONLY_HELPER_TYPES
)
SUPPORTED_CONFIGURATION_ACTIONS = frozenset({"create", "update"})
AUTOMATION_PROVIDER_RESPONSE_EVENTS = frozenset(
    {
        "automation_provider_completed",
        "automation_provider_failed",
    }
)
PLAN_PROJECTION_FAILURE_CODES = frozenset(
    {
        ErrorCode.POLICY_SNAPSHOT_MISMATCH,
        ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
        ErrorCode.APPROVAL_PRINCIPAL_MISMATCH,
        ErrorCode.APPROVAL_SEQUENCE_FAILURE,
    }
)


MAX_HEALTH_DAMAGED_RECORDS = 10
# HAMCP-879: what health and the approval page say while governed changes are
# off or a record cannot be used. The backup sentences are one fixed rule; keep the wording.
STORAGE_REFUSAL_NEXT_STEP = (
    "Restart the add-on once. If this stays, restore the add-on backup from "
    "before the damage: the whole backup, not one file. Restore an add-on "
    "backup only when more than 24 hours have passed since that backup "
    "finished. If not, stop the add-on and wait before you restore. The "
    "add-on starts by itself after a restore. Keep every stored record and "
    "its quarantine copy."
)


# HAMCP-736: set only by the load-time safety re-scan, on the detector's own
# GovernanceError. Its type, code, details and message are unchanged, so every
# existing caller, client error name and log behaves as it did; a read-only
# projection can count the record as withheld instead of mistaking an
# integrity signal for an I/O error. Nothing serializes the attribute.
UNSAFE_PERSISTED_PLAN_MARKER = "unsafe_persisted_plan"


PROVIDER_RESPONSE_EVIDENCE_INCONSISTENT = (
    "provider_response_evidence_inconsistent"
)
# HAMCP-346 design section 5.8: what a helper configuration update does to
# the running helper, read from each type's ``async_update_config`` and
# start-up code at Core 2026.11.3.  Planning reads the stored item and never
# the helper's state, so a line says what can happen and predicts no value.
# Every line is fixed text: it carries no field value and no entity id.
STORAGE_HELPER_UPDATE_DISCLOSURES: dict[str, str] = {
    "timer_duration": (
        "timer duration changes: an idle timer adopts the new duration. A "
        "running or paused timer keeps its current duration until it "
        "finishes or is cancelled."
    ),
    "input_select_option_removed": (
        "input_select options are removed: Home Assistant does not change "
        "the current option. If the current option is one of the removed "
        "options, the helper stays on a value that is no longer an option."
    ),
    "input_text_limits": (
        "input_text min, max or pattern changes: Home Assistant keeps the "
        "current value even if it no longer fits them."
    ),
    "input_datetime_form": (
        "input_datetime has_date or has_time changes: Home Assistant keeps "
        "the stored date and time and writes the state in the new form. "
        "This can change the state and trigger automations."
    ),
    "counter_bounds": (
        "counter minimum or maximum changes: if the current value is "
        "outside the new bounds, Home Assistant moves it inside them. This "
        "changes the state and can trigger automations."
    ),
    "counter_restore_off": (
        "counter restore is false: Home Assistant sets the counter to "
        "initial every time it starts and does not restore the previous "
        "state. Set restore to true to restore the previous state at start."
    ),
    "input_number_display_unit": (
        "input_number device_class or unit_of_measurement changes: if the "
        "helper has an entity registry entry, Home Assistant may drop its "
        "display unit when it no longer fits."
    ),
}
# Beyond section 5.8: a stored ``initial`` replaces restore-at-start.  Core
# reads it as "no initial" when it is absent, and for input_datetime also
# when it is an empty string.
STORAGE_HELPER_INITIAL_STORED_DISCLOSURE = (
    "{helper_type} initial is stored: Home Assistant sets this value every "
    "time it starts and does not restore the previous state. Omit initial "
    "to restore the previous state at start."
)
# Release 2.12.0 B1b: input_number pops a stored ``initial`` when it loads
# its storage and never applies one on an update.
STORAGE_HELPER_INPUT_NUMBER_INITIAL_DISCLOSURE = (
    "input_number initial is stored: Home Assistant does not apply it and "
    "discards it at the next start."
)


def storage_helper_update_disclosures(
    helper_type: str,
    diff: dict[str, Any],
    current: dict[str, Any] | None,
    proposed: dict[str, Any] | None,
) -> list[str]:
    """Return the consequence lines for one helper configuration update.

    ``diff`` is the operation's ``structured_resource_diff``; ``current`` and
    ``proposed`` are the stored item and the item the update would store.
    """

    if not isinstance(current, dict) or not isinstance(proposed, dict):
        return []
    changed = {
        item.get("field")
        for item in diff.get("changed_fields", [])
        if isinstance(item, dict)
    }
    text = STORAGE_HELPER_UPDATE_DISCLOSURES
    lines: list[str] = []
    if helper_type == "timer":
        if "duration" in changed:
            lines.append(text["timer_duration"])
    elif helper_type == "input_select":
        before = current.get("options")
        after = proposed.get("options")
        if (
            isinstance(before, list)
            and isinstance(after, list)
            and any(option not in after for option in before)
        ):
            lines.append(text["input_select_option_removed"])
        if proposed.get("initial") is not None:
            lines.append(
                STORAGE_HELPER_INITIAL_STORED_DISCLOSURE.format(
                    helper_type=helper_type
                )
            )
    elif helper_type == "input_text":
        if changed & {"min", "max", "pattern"}:
            lines.append(text["input_text_limits"])
        if proposed.get("initial") is not None:
            lines.append(
                STORAGE_HELPER_INITIAL_STORED_DISCLOSURE.format(
                    helper_type=helper_type
                )
            )
    elif helper_type == "input_datetime":
        if changed & {"has_date", "has_time"}:
            lines.append(text["input_datetime_form"])
        if proposed.get("initial"):
            lines.append(
                STORAGE_HELPER_INITIAL_STORED_DISCLOSURE.format(
                    helper_type=helper_type
                )
            )
    elif helper_type == "counter":
        if any(
            bound in changed and proposed.get(bound) is not None
            for bound in ("minimum", "maximum")
        ):
            lines.append(text["counter_bounds"])
        if proposed.get("restore") is False:
            lines.append(text["counter_restore_off"])
    elif helper_type == "input_number":
        if changed & {"device_class", "unit_of_measurement"}:
            lines.append(text["input_number_display_unit"])
        if proposed.get("initial") is not None:
            lines.append(STORAGE_HELPER_INPUT_NUMBER_INITIAL_DISCLOSURE)
    elif helper_type == "input_boolean":
        if proposed.get("initial") is not None:
            lines.append(
                STORAGE_HELPER_INITIAL_STORED_DISCLOSURE.format(
                    helper_type=helper_type
                )
            )
    return lines


# HAMCP-346 sections 5.1, 5.3 and 5.4: fixed refusal and disclosure text for
# the six update-only helper types.  None of it carries a field value.
STORAGE_HELPER_SINGLE_OPERATION_ERROR = (
    "a {helper_type} settings update is the only operation in its plan; "
    "plan each such helper update separately"
)
STORAGE_HELPER_CREATE_ERROR = (
    "{operation_id}: {helper_type} supports update only; creating one is not "
    "supported yet"
)
STORAGE_HELPER_NOT_FOUND_ERROR = (
    "The update target does not exist as a storage item; a helper whose "
    "entity id was renamed is not supported yet."
)
STORAGE_HELPER_FILLED_DEFAULT_DISCLOSURE = (
    "{helper_type} {field} was not stored before; this undo stores Home "
    "Assistant's default for it."
)


def storage_helper_operation_types(operations: Any) -> list[str]:
    """Return the HAMCP-346 helper types any raw helper operation names."""

    return sorted(
        {
            item["helper_type"]
            for item in (operations if isinstance(operations, list) else [])
            if isinstance(item, dict)
            and item.get("resource_type") == "helper"
            and isinstance(item.get("helper_type"), str)
            and item["helper_type"] in UPDATE_ONLY_HELPER_TYPES
        }
    )


def storage_helper_finding_lines(
    helper_type: str,
    kept: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> list[str]:
    """Render stricter-rule waivers and warnings as plan warning lines."""

    lines = [
        f"{helper_type} {', '.join(item['fields'])}: {item['note']} "
        f"(rule {item['rule']})."
        for item in kept
    ]
    lines.extend(item["warning"] for item in warnings)
    return lines


def _usable_invocation_request_id(value: object) -> str | None:
    if not isinstance(value, str) or not REQUEST_ID_PATTERN.fullmatch(value):
        return None
    return value


def _reconciled_persisted_invocation_count(
    plan: ChangePlan,
    task: ExecutionTask | None,
    *,
    plan_event_matches: Callable[[ChangeEvent], bool],
    task_event_types: frozenset[str],
) -> int:
    """Count distinct persisted invocations across legacy and task eras."""

    plan_events = [
        event for event in plan.events if plan_event_matches(event)
    ]
    if task is None:
        return len(plan_events)

    request_ids: set[str] = set()
    anonymous_task_events: set[tuple[int, str]] = set()
    for event in task.events:
        if event.event_type not in task_event_types:
            continue
        request_id = _usable_invocation_request_id(event.request_id)
        if request_id is not None:
            request_ids.add(request_id)
        else:
            anonymous_task_events.add((event.sequence, event.event_type))

    try:
        task_created_at = parse_task_timestamp(task.created_at)
    except (TypeError, ValueError):
        task_created_at = None

    anonymous_legacy_events = 0
    for event in plan_events:
        request_id = _usable_invocation_request_id(event.request_id)
        if request_id is not None:
            request_ids.add(request_id)
            continue
        if task_created_at is None:
            continue
        try:
            event_timestamp = parse_task_timestamp(event.timestamp)
        except (TypeError, ValueError):
            continue
        if event_timestamp < task_created_at:
            anonymous_legacy_events += 1

    return (
        len(request_ids)
        + len(anonymous_task_events)
        + anonymous_legacy_events
    )


MAX_OPERATIONAL_RECONCILIATIONS_PER_PASS = 20
OPERATIONAL_RECONCILIATION_TIME_BUDGET_SECONDS = 10.0
EXECUTION_TASK_POST_DISPATCH_DEADLINE = timedelta(hours=24)
RESTART_RECONCILIATION_BACKOFF_SECONDS = (60, 120, 300, 900)
RESTART_RECONCILIATION_PROBE_TIMEOUT_SECONDS = 10.0
RESTART_VERIFICATION_WINDOW_EXPIRED = (
    "restart_verification_window_expired"
)
RESTART_DISPATCH_TIMESTAMP_UNAVAILABLE = (
    "restart_dispatch_timestamp_unavailable"
)
RESTART_RECONCILIATION_STATE_INVALID = (
    "restart_reconciliation_state_invalid"
)
RESTART_RECONCILIATION_OPERATIONS = frozenset(
    {
        ChangeOperation.RESTART_ADDON,
        ChangeOperation.RESTART_SELF_ADDON,
        ChangeOperation.RESTART_HOME_ASSISTANT,
    }
)
HOME_ASSISTANT_OUTAGE_CATEGORIES = frozenset(
    {"provider_timeout", "provider_unavailable"}
)
HOME_ASSISTANT_RESTART_EVIDENCE_SOURCES = frozenset(
    {
        "home_assistant_core_connection_probe",
        "home_assistant_core_reconnected",
    }
)
# Eight is the practical cardinality limit for the closed evidence-source set.
MAX_RESTART_EVIDENCE_SOURCES = 8
# The larger count bound is defensive against malformed persisted records.
MAX_RESTART_OUTAGE_OBSERVATIONS = 10_000

def _parse_governance_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _earliest_governance_timestamp(
    left: Any, right: str
) -> str:
    left_parsed = _parse_governance_timestamp(left)
    right_parsed = _parse_governance_timestamp(right)
    if left_parsed is None:
        return right
    if right_parsed is None or left_parsed <= right_parsed:
        return str(left)
    return right


def _latest_governance_timestamp(left: Any, right: str) -> str:
    left_parsed = _parse_governance_timestamp(left)
    right_parsed = _parse_governance_timestamp(right)
    if left_parsed is None:
        return right
    if right_parsed is None or left_parsed >= right_parsed:
        return str(left)
    return right


def _bounded_restart_evidence_sources(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value[:MAX_RESTART_EVIDENCE_SOURCES]:
        if (
            isinstance(item, str)
            and item in HOME_ASSISTANT_RESTART_EVIDENCE_SOURCES
            and item not in result
        ):
            result.append(item)
    return result


def _sanitize_configuration_caller_context(
    context: dict[str, Any] | None,
    *,
    known_secrets: tuple[str, ...],
) -> dict[str, Any]:
    """Retain only bounded scalar context entries with no secret detections."""

    if not isinstance(context, dict):
        return {}
    screened: dict[Any, Any] = {}
    for key, value in context.items():
        detection = sanitize_untrusted_data(
            {key: value},
            known_secrets=known_secrets,
        )
        if detection.failed_closed or detection.redaction_applied:
            continue
        screened[key] = value
    # Preserve the established bounded scalar-only caller-context contract.
    # One call over every kept entry, so keys that collide once truncated
    # are withheld together (R-S1-6) rather than the last one overwriting.
    return sanitize_context(screened, known_secrets)


class _MeasuredDashboardReader:
    """Pass one dashboard pre-read through and keep it (HAMCP-273)."""

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway
        self.preread_result: Any = None

    async def preread(self, *, url_path: str) -> Any:
        self.preread_result = await self._gateway.preread(url_path=url_path)
        return self.preread_result


def _dashboard_read_back_size(envelope_size: int, configuration: Any) -> int:
    """The HAMCP-306 measure of a read reply holding ``configuration``.

    ``envelope_size`` is the pre-read reply without its configuration and
    without the digits of its own size field; the size counts those digits,
    so this reaches the same fixed point the provider's measure does.
    """

    size = envelope_size + len(_compact_json(configuration))
    while True:
        measured = envelope_size + len(_compact_json(configuration)) + len(str(size))
        if measured == size:
            return size
        size = measured


def _dashboard_artifact_bound_refusal(
    constraint: str, observed: int, limit: int
) -> GovernanceError:
    """HAMCP-548 (A2a): a plan-store bound, named with its size and limit."""

    return GovernanceError(
        ErrorCode.CONFIGURATION_VALIDATION_FAILED,
        details={
            "reason": "dashboard_artifact_storage_error",
            "dashboard_error_code": "dashboard_artifact_storage_error",
            "constraint": constraint,
            "observed": observed,
            "limit": limit,
            "stage": "artifact",
        },
    )


def _json_shape(value: Any) -> tuple[int, int]:
    """``(nodes, deepest)`` counted as the shared JSON codec counts, unbounded."""

    nodes = deepest = 0
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        nodes += 1
        deepest = max(deepest, depth)
        if isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)
        elif isinstance(current, dict):
            stack.extend((item, depth + 1) for item in current.values())
    return nodes, deepest


def _measured_dashboard_artifact_payload_sha256(proposal: Any) -> str:
    """The payload hash the artifact store will compute, after its bounds.

    HAMCP-548 (A2a): the store refuses an artifact over the shared JSON node
    or depth bound, or over its byte bound, as a bare retryable storage
    error, and a payload over the node bound escaped its hash as an uncaught
    exception. The envelope the store writes is measured here first, so each
    refusal names its bound, the observed size and the limit, before any
    artifact exists. The store keeps its own checks.
    """

    payload = private_proposal_projection(proposal)
    envelope = {
        "schema": ARTIFACT_SCHEMA,
        "plan_id": proposal.plan_id,
        "created_at": proposal.created_at,
        "expires_at": proposal.expires_at,
        "proposal_sha256": proposal.proposal_sha256,
        # One string node; the bytes are measured after the real hash is set.
        "payload_sha256": "0" * 64,
        "payload": payload,
    }
    nodes, deepest = _json_shape(envelope)
    if nodes > MAX_JSON_NODES:
        raise _dashboard_artifact_bound_refusal(
            "artifact_json_nodes", nodes, MAX_JSON_NODES
        )
    if deepest > MAX_JSON_DEPTH:
        raise _dashboard_artifact_bound_refusal(
            "artifact_json_depth", deepest, MAX_JSON_DEPTH
        )
    try:
        envelope["payload_sha256"] = engineering_sha256(payload)
        artifact_bytes = len(canonical_json_bytes(envelope))
    except DashboardFoundationError:
        # The store's own mapping for anything else it would refuse.
        raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from None
    if artifact_bytes > MAX_ARTIFACT_BYTES:
        raise _dashboard_artifact_bound_refusal(
            "artifact_bytes", artifact_bytes, MAX_ARTIFACT_BYTES
        )
    return envelope["payload_sha256"]


class AutomationGateway:
    """Narrow Home Assistant boundary used by governance and test fakes."""

    def __init__(self, client: HomeAssistantRestClient):
        self.client = client

    async def get(self, automation_id: str) -> dict[str, Any] | None:
        value = await self.client.request(
            "GET",
            rest_path("/config/automation/config/{}", automation_id),
            expected_statuses=frozenset({404}),
        )
        if isinstance(value, ExpectedHttpStatus) and value.status == 404:
            return None
        if not isinstance(value, dict):
            raise HomeAssistantApiError(
                details={
                    "operation": "automation_config_read",
                    "resource_id": automation_id,
                    "endpoint_category": "config/automation",
                    "reason": "malformed_response",
                }
            )
        return value

    async def write(self, automation_id: str, config: dict[str, Any]) -> Any:
        try:
            path = rest_path("/config/automation/config/{}", automation_id)
        except UnsafeRequestPathError as exc:
            raise ConfigurationMutationNotDispatchedError(
                details={
                    "operation": "automation_configuration_write",
                    "reason": "invalid_identifier",
                    "provider_response_received": False,
                }
            ) from exc
        # HAMCP-209: the loaded configuration is verified against the stored
        # one for this automation until Home Assistant's reload lands.
        from ..dependency import DEPENDENCY_ANALYSIS

        DEPENDENCY_ANALYSIS.note_automation_write(automation_id)
        try:
            return await self.client.request(
                "POST",
                path,
                body=configuration_write_config("automation", config),
            )
        except HomeAssistantApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            status = details.get("status")
            if type(status) is int and 400 <= status < 500:
                raise ConfigurationMutationNotDispatchedError(
                    details={
                        "operation": "automation_configuration_write",
                        "resource_id": automation_id,
                        "reason": "configuration_write_rejected",
                        "provider_status": status,
                        "provider_response_received": True,
                        **carried_provider_reason(details),
                    }
                ) from exc
            raise

    async def validate(self) -> Any:
        return await self.client.request("POST", rest_path("/config/core/check_config"))


def _on_running_loop() -> bool:
    """True when called on a thread whose event loop is running."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


# HAMCP-738 D1a: a stale index listed a record that has since gone. A
# sentinel, not an exception class: every package exception is a reply
# error name (HAMCP-570).
_VANISHED = object()

# HAMCP-738 D1a: a listed record that moved across an in-row yield.
_MOVED_ROW = object()


def _run_steps(steps: Generator[None, None, Any]) -> Any:
    """HAMCP-738 D1a: run a step generator to its result in one call.

    The synchronous form of a computation that ``async_list_plans`` splits
    at the generator's yields; the code run is the same either way.
    """

    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


@dataclass(frozen=True)
class ValidationContext:
    """HAMCP-768 D1h: the safety-detector inputs one operation validated with.

    ``values`` is the service's ``sensitive_values`` tuple itself,
    ``path_generation`` the ``secret_paths`` generation and
    ``set_generation`` the ``secret_set`` generation, each read once.
    ``digest`` keys derived results: an HMAC under the process-local verdict
    key over the detector version, the values and both generations, so no
    configured value is kept in a key. Built only by
    ``ChangeGovernanceService._capture_validation_context``.
    """

    values: tuple[str, ...]
    path_generation: int
    set_generation: int
    digest: bytes


class ValidationContextSuperseded(Exception):
    """HAMCP-768 D1h: a context input moved after it was captured.

    Internal only. Each consumer turns it into its bounded outcome: the
    ``health_snapshot_superseded`` refusal, a discarded list page, or an
    unpublished projection pass.
    """


def _validation_context_refusal() -> GovernanceError:
    return GovernanceError(
        ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
        details={"reason": "health_snapshot_superseded"},
    )


# HAMCP-870: stored marks that a send happened or may be in flight.
_SENT_PLAN_STATUSES = frozenset({
    PlanStatus.APPLYING,
    PlanStatus.VERIFICATION_REQUIRED,
    PlanStatus.APPLIED,
    PlanStatus.VERIFICATION_FAILED,
    PlanStatus.ROLLBACK_PENDING,
    PlanStatus.ROLLED_BACK,
    PlanStatus.ROLLBACK_FAILED,
})
_SEND_EVENTS = frozenset({
    "change_apply_started",
    "configuration_operation_started",
    "rollback_started",
})
_ROLLBACK_SEND_STATES = frozenset({
    "applying", "rolled_back", "failed", "verification_failed",
})


class ChangeGovernanceService:
    # HAMCP-626: the clock and budget list_plans measures a page against; a
    # test replaces the clock instead of waiting.
    _plan_list_clock = staticmethod(time.monotonic)
    _plan_list_time_budget = PLAN_LIST_TIME_BUDGET_SECONDS
    # HAMCP-738 D1a: the clock the projection rebuild backoff is measured on.
    _projection_rebuild_clock = staticmethod(time.monotonic)

    def __init__(
        self,
        repository: ChangePlanRepository,
        gateway: Any,
        audit: AuditLogger | None = None,
        *,
        now: Callable[[], datetime] | None = None,
        sensitive_values: tuple[str, ...] = (),
        operational_gateway: BackupAdministrationGateway | Any | None = None,
        lifecycle_gateway: OperationalLifecycleGateway | Any | None = None,
        helper_state_gateway: Any | None = None,
        helper_dependency_risk_reader: Callable[..., Awaitable[
            dict[str, Any]
        ]]
        | None = None,
        task_repository: ExecutionTaskRepository | None = None,
        dashboard_gateway: Any | None = None,
        provider_identity_reader: Callable[[], Awaitable[dict[str, str]]] | None = None,
        approval_notifications: Any | None = None,
        plan_observability_cursor_key: bytes | None = None,
        entity_metadata_gateway: Any | None = None,
        entity_metadata_snapshot_reader: Callable[..., Awaitable[Any]]
        | None = None,
        entity_availability_exposure_gateway: Any | None = None,
        entity_availability_exposure_snapshot_reader: Callable[
            ..., Awaitable[Any]
        ]
        | None = None,
        global_reference_snapshot_reader: Callable[[], Any] | None = None,
        label_registry_gateway: Any | None = None,
        configuration_delete_gateway: Any | None = None,
        input_select_gateway: Any | None = None,
        helper_options_gateway: Any | None = None,
        dashboard_metadata_gateway: Any | None = None,
        scene_configuration_gateway: Any | None = None,
        scene_create_gateway: Any | None = None,
        created_object_delete_gateway: Any | None = None,
        input_select_dependency_risk_reader: Callable[..., Awaitable[
            dict[str, Any]
        ]] | None = None,
    ):
        self.repository = repository
        self.gateway = gateway
        self.audit = audit
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sensitive_values = tuple(value for value in sensitive_values if value)
        self.operational_gateway = operational_gateway
        self.lifecycle_gateway = lifecycle_gateway
        self.helper_state_gateway = helper_state_gateway
        self.helper_dependency_risk_reader = (
            helper_dependency_risk_reader
            or read_runtime_helper_dependency_risk
        )
        self.dashboard_gateway = dashboard_gateway
        self.entity_metadata_gateway = entity_metadata_gateway
        self.entity_metadata_snapshot_reader = (
            entity_metadata_snapshot_reader or read_runtime_dependency_snapshot
        )
        self.entity_availability_exposure_gateway = (
            entity_availability_exposure_gateway
        )
        self.entity_availability_exposure_snapshot_reader = (
            entity_availability_exposure_snapshot_reader
            or read_runtime_dependency_snapshot
        )
        # HAMCP-270: the held snapshot only (never a build); its scene, group
        # and dashboard references are disclosed and never bound.
        self.global_reference_snapshot_reader = (
            global_reference_snapshot_reader or read_cached_dependency_snapshot
        )
        # HAMCP-165: closed-vocabulary label registry reads and writes.
        self.label_registry_gateway = label_registry_gateway
        self.configuration_delete_gateway = configuration_delete_gateway
        # HAMCP-145: exact input_select option writes, inactive until a
        # signed registry admits core.typed_input_select_option_operation.
        self.input_select_gateway = input_select_gateway
        # HAMCP-232: options-flow reads and the one submit, inactive until a
        # signed registry admits core.config_entry_helper_options_operation.
        self.helper_options_gateway = helper_options_gateway
        # HAMCP-106: the dashboard list and the one metadata update, inactive
        # until a signed registry admits core.dashboard_metadata_operation.
        self.dashboard_metadata_gateway = dashboard_metadata_gateway
        # HAMCP-071: the scene config reads and the one config POST, inactive
        # until a signed registry admits core.scene_configuration_operation.
        self.scene_configuration_gateway = scene_configuration_gateway
        # HAMCP-329/298: the absent-scene reads and the one create POST, and
        # the created-object reads and the one delete; each inactive until a
        # signed registry admits its own 2026.11.0 runtime-only profile.
        self.scene_create_gateway = scene_create_gateway
        self.created_object_delete_gateway = created_object_delete_gateway
        self.input_select_dependency_risk_reader = (
            input_select_dependency_risk_reader
            or read_input_select_dependency_risk
        )
        self.provider_identity_reader = provider_identity_reader
        self.approval_notifications = approval_notifications
        self._plan_observability_cursor_key = (
            plan_observability_cursor_key or secrets.token_bytes(32)
        )
        cursor_encryption_key = hmac.new(
            self._plan_observability_cursor_key,
            PLAN_OBSERVABILITY_CURSOR_KEY_CONTEXT,
            hashlib.sha256,
        ).digest()
        self._plan_observability_cursor_aead = AESGCM(cursor_encryption_key)
        self.dashboard_artifacts = DashboardArtifactStore(
            repository.root / "dashboard_artifacts",
            retention_days=repository.retention_days,
        )
        self.task_repository = task_repository or ExecutionTaskRepository(
            repository.root,
            retention_days=repository.retention_days,
        )
        # Set only by the reviewed central Beta 20 composition boundary.
        self.f3_runtime: Any | None = None
        self.logger = get_logger("governance")
        self._plan_locks: dict[str, asyncio.Lock] = {}
        self._target_locks: dict[object, asyncio.Lock] = {}
        self._active_lifecycle_reconciliations = 0
        self._active_task_ids_by_plan: dict[str, str] = {}
        self._task_reconciliation_runs = 0
        self._restart_reconciliation_inflight: set[str] = set()
        self._restart_reconciliation_active: dict[str, Any] = {
            "active": False,
            "plan_id": None,
            "task_id": None,
            "task_state": None,
            "operation": None,
            "attempt_count": 0,
            "last_attempt_at": None,
            "next_attempt_at": None,
            "backoff_seconds": 0,
            "evidence_deadline": None,
        }
        self._restart_reconciliation_counters: dict[str, Any] = {
            "last_result": None,
            "expired_record_count": 0,
            "expensive_probe_count": 0,
            "expensive_probes_avoided": 0,
            "cheap_gate_rejection_count": 0,
            "single_flight_collision_count": 0,
            "manual_review_terminalization_count": 0,
            "failure_count": 0,
        }
        # HAMCP-191 A: the plan-content chokepoint reads the current known
        # secrets at every save, recovery writes included.
        bind_known_secrets = getattr(self.repository, "bind_known_secrets", None)
        if bind_known_secrets is not None:
            bind_known_secrets(lambda: self.sensitive_values)
        # HAMCP-213 batch 4 (H6): records an older version quarantined on
        # rollback return to service before recovery and clean-up see them.
        restore_quarantined = getattr(
            self.repository, "restore_quarantined_records", None
        )
        if restore_quarantined is not None:
            restore_quarantined()
        self.repository.recover_incomplete(self._timestamp())
        self._projection_failure_index: dict[str, ErrorCode] = {}
        # HAMCP-777: set by the runtime after its survey of the store.
        self.missing_records: tuple[Any, ...] = ()
        self._historical_policy_projection_index: dict[
            str, HistoricalPolicyProjectionMatch
        ] = {}
        self._projection_index_rebuild_count = 0
        self._projection_index_update_count = 0
        # HAMCP-768 D1h: the context the published index was built under.
        self._projection_index_context: ValidationContext | None = None
        # HAMCP-738 D1a: the background projection rebuild (single-flight).
        self._projection_rebuild_job: asyncio.Task[None] | None = None
        self._projection_rebuild_passes = 0
        self._projection_rebuild_retry_at: float | None = None
        self._hot_path_metrics: dict[str, dict[str, Any]] = {}
        self._health_cache_key: tuple[int, int] | None = None
        self._health_cache: dict[str, Any] | None = None
        # HAMCP-768 D1h: the context ``_health_cache`` was built under.
        self._health_cache_context: ValidationContext | None = None
        # HAMCP-253: administrator acknowledgements of stuck records. Read
        # only by health and inspection; never by approve, apply or recovery.
        self.acknowledgements = AcknowledgementStore(repository.root)
        self._acknowledgement_health_memo: tuple[Any, dict[str, Any]] | None = None
        self._health_cache_built_at: datetime | None = None
        self._health_cache_deadline: datetime | None = None
        self._health_cache_has_lifecycle_provider = False
        self._health_cache_rebuild_count = 0
        self._health_cache_hit_count = 0
        # HAMCP-171 D1: verdicts for unchanged records, in process memory only.
        # Never persisted, empty at every startup, used only by async health.
        self._safety_verdict_cache: dict[
            str, tuple[str, tuple[int, int, int], str, bytes]
        ] = {}
        self._safety_verdict_key = secrets.token_bytes(32)
        self._safety_verdict_last_run: dict[str, Any] | None = None
        self._safety_verdict_totals = {
            "hits": 0, "misses": 0, "not_applicable": 0,
            "deep_rescans": 0, "invalidations": 0,
        }
        self._health_read_lock = asyncio.Lock()
        self._health_validation_job: asyncio.Task[float] | None = None
        # HAMCP-097: health-only incremental state, in process memory only.
        # Each entry is bound to the exact bytes (path, inode, size, mtime_ns,
        # SHA-256) of every record it was derived from; authorization never
        # reads it and deep_storage_audit discards it before a full rescan.
        self._health_projection_memo: dict[
            str, tuple[tuple[Any, ...], ErrorCode | None, tuple[str, ...]]
        ] = {}
        self._health_assembly_memo: dict[str, Any] | None = None
        self._health_actionable_memo: dict[str, tuple[tuple[Any, ...], bool]] = {}
        self._health_actionable_run = {"hits": 0, "misses": 0}
        self._health_incremental_totals = {
            "projection_hits": 0, "projection_misses": 0,
            "projection_invalidations": 0, "assembly_reuses": 0,
            "assembly_rebuilds": 0, "discards": 0,
        }
        self._health_incremental_last_run: dict[str, Any] | None = None
        # HAMCP-097: the startup historical validation runs the same scan as
        # health (snapshot, detector, write-free projection) in the background.
        # Until it completes, a health call waits a bounded budget and then
        # answers with explicit pending markers instead of unvalidated counts.
        self._historical_validation_job: asyncio.Task[None] | None = None
        self._historical_validation: dict[str, Any] = {
            "state": "not_started", "trigger": None, "elapsed_ms": None,
            "plans_validated": None, "tasks_collected": None,
            "deferred_lifecycle_plans": None, "assembly_prewarmed": None,
            "failure_category": None, "quarantine_outcomes": None,
        }
        # Plan and task quarantine outcomes when validation started: the scan
        # keeps the ordinary corrupt-record quarantine, and reports it.
        self._historical_validation_quarantine_baseline: (
            tuple[dict[str, int], dict[str, int]] | None
        ) = None
        self.historical_validation_wait_seconds = HISTORICAL_VALIDATION_WAIT_SECONDS
        # HAMCP-253 R1-M3: finish an acknowledgement whose audit write was
        # interrupted, before the first health summary counts it.
        self._reconcile_acknowledgement_audits_at_start()
        self._health_cache = self._build_health_summary(
            include_provider_health=False
        )
        self._health_cache_rebuild_count += 1
        # Every field a complete governance health summary carries.
        self._health_summary_fields = (
            *self._health_cache, *_HEALTH_OVERLAY_FIELDS,
        )

    def _timestamp(self) -> str:
        return self.now().isoformat()

    def _record_hot_path_metrics(
        self,
        operation: str,
        *,
        started: float,
        records_enumerated: int,
        plans_before: dict[str, int],
        tasks_before: dict[str, int] | None = None,
        recovery_candidates_examined: int = 0,
        validated: bool = False,
    ) -> None:
        plans_after = self.repository.navigation_metrics(**({"validated": True} if validated else {}))
        task_after = self.task_repository.navigation_metrics(**({"validated": True} if validated else {}))
        task_before = tasks_before or task_after
        self._hot_path_metrics[operation] = {
            "last_duration_ms": round(
                (time.monotonic() - started) * 1000.0, 3
            ),
            "records_enumerated": int(records_enumerated),
            "plan_records_deserialized": (
                plans_after["records_deserialized"]
                - plans_before["records_deserialized"]
            ),
            "terminal_plan_records_deserialized": (
                plans_after["terminal_records_deserialized"]
                - plans_before["terminal_records_deserialized"]
            ),
            "task_records_deserialized": (
                task_after["records_deserialized"]
                - task_before["records_deserialized"]
            ),
            "terminal_task_records_deserialized": (
                task_after["terminal_records_deserialized"]
                - task_before["terminal_records_deserialized"]
            ),
            "recovery_candidates_examined": int(
                recovery_candidates_examined
            ),
        }

    def _projection_failure_for_plan(
        self,
        plan: ChangePlan,
        values: tuple[str, ...] | None = None,
        *,
        inspection: bool = True,
    ) -> ErrorCode | None:
        try:
            self._require_v2_persisted_plan_safe(plan, values)
            if plan.policy_decision is not None:
                self._require_projection_policy_snapshot(
                    plan, inspection=inspection
                )
            return None
        except GovernanceError as exc:
            if exc.code not in PLAN_PROJECTION_FAILURE_CODES:
                raise
            return exc.code

    def _is_plan_gap(self, plan_id: str, exc: GovernanceError) -> bool:
        """HAMCP-830: whether this storage error belongs to one plan only.

        True when the plan's own record, or its task, is one the store noted
        as unusable, or when the plan holds what may not be stored. Any other
        storage error, such as an ambiguous ownership, is the store's own and
        still fails the whole read.
        """

        if exc.code == ErrorCode.CHANGE_PLAN_STORAGE_ERROR:
            return (
                getattr(exc, UNSAFE_PERSISTED_PLAN_MARKER, False) is True
                or self.repository.is_unlisted(plan_id)
            )
        if exc.code == ErrorCode.EXECUTION_TASK_STORAGE_ERROR:
            return self.task_repository.is_unlisted(plan_id)
        return False

    def _storage_gaps(self) -> dict[str, ErrorCode]:
        """HAMCP-830: the plans that a list or health cannot show, by id."""

        gaps = {
            plan_id: ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            for plan_id in self.task_repository.unlisted_plan_ids()
            if self.repository.is_listed(plan_id)
        }
        gaps.update(dict.fromkeys(
            self.repository.unlisted_plan_ids(),
            ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
        ))
        return gaps

    def unsafe_plan_ids(self) -> tuple[str, ...]:
        """The readable plans that hold what may not be stored."""

        return tuple(sorted(
            plan_id for plan_id, code in self._projection_failure_index.items()
            if code == ErrorCode.CHANGE_PLAN_STORAGE_ERROR
        ))

    def _projection_failure_or_gap(
        self,
        plan: ChangePlan,
        values: tuple[str, ...],
        *,
        inspection: bool = True,
    ) -> ErrorCode | None:
        try:
            return self._projection_failure_for_plan(
                plan, values, inspection=inspection
            )
        except GovernanceError as exc:
            if not self._is_plan_gap(plan.plan_id, exc):
                raise
            return exc.code

    def _index_projection(
        self,
        plan: ChangePlan,
        failures: dict[str, ErrorCode],
        historical: dict[str, HistoricalPolicyProjectionMatch],
        ctx: ValidationContext,
    ) -> None:
        # HAMCP-768 D1h (H4): validation only. This path never resolves or
        # persists a lifecycle transition.
        error = self._projection_failure_or_gap(
            plan, ctx.values, inspection=False
        )
        if error is not None:
            failures[plan.plan_id] = error
            return
        match = (
            historical_policy_projection_match(plan)
            or terminal_nonexecution_projection_match(
                plan, sensitive_values=ctx.values
            )
        )
        if match is not None:
            historical[plan.plan_id] = match

    def _rebuild_projection_failure_index(
        self, *, invalidate_health: bool = True
    ) -> None:
        ctx = self._capture_validation_context()
        failures: dict[str, ErrorCode] = {}
        historical: dict[str, HistoricalPolicyProjectionMatch] = {}
        for plan in self.repository.list():
            self._index_projection(plan, failures, historical, ctx)
        self._publish_projection_index(
            failures, historical, ctx, invalidate_health=invalidate_health
        )

    def _publish_projection_index(
        self,
        failures: dict[str, ErrorCode],
        historical: dict[str, HistoricalPolicyProjectionMatch],
        ctx: ValidationContext,
        *,
        invalidate_health: bool = True,
    ) -> None:
        # HAMCP-738 D1a (G5): both dicts are replaced whole, never filled in
        # place, so a reader sees the old index or the new one.
        self._projection_failure_index = failures
        self._historical_policy_projection_index = historical
        self._projection_index_context = ctx
        self._projection_index_rebuild_count += 1
        self._observed_plan_index_rebuild_count = (
            self.repository.index_rebuild_count
        )
        if invalidate_health:
            self._health_cache_key = None
            self._health_cache = None
        # A projection-only rebuild cannot certify the health aggregate:
        # it may have discovered changed records. Never retag old health data.

    def projection_index_status(self) -> dict[str, Any]:
        """HAMCP-736: read the projection index state without rebuilding it.

        The failed plan ids are reported only while the index is current; a
        stale index returns None so callers disclose it instead of scanning.
        A plan with a storage code is not among them: such a caller reads it
        and counts it as what it is.
        """

        # HAMCP-768 D1h (M6): the one currency predicate.
        current = self._projection_index_current()
        return {
            "current": current,
            "failure_plan_ids": (
                frozenset(
                    plan_id
                    for plan_id, code in self._projection_failure_index.items()
                    if code in PLAN_PROJECTION_FAILURE_CODES
                )
                if current else None
            ),
        }

    def _projection_index_current(self) -> bool:
        """HAMCP-738 D1a: navigation and projection both current, read
        without rebuilding either.

        HAMCP-768 D1h (M6): and the index was built under the current
        validation context. Every currency reader uses this predicate.
        """

        return (
            self.repository.navigation_current()
            and self._observed_plan_index_rebuild_count
            == self.repository.index_rebuild_count
            and self._context_current(self._projection_index_context)
        )

    def projection_rebuild_job(self) -> asyncio.Task[None] | None:
        """HAMCP-738 D1a: the running background projection rebuild, if any."""

        job = self._projection_rebuild_job
        return job if job is not None and not job.done() else None

    def _start_projection_rebuild(self) -> None:
        """Start the background rebuild unless one runs or a backoff holds."""

        if self.projection_rebuild_job() is not None:
            return
        retry_at = self._projection_rebuild_retry_at
        if retry_at is not None and self._projection_rebuild_clock() < retry_at:
            return
        self._projection_rebuild_job = asyncio.get_running_loop().create_task(
            self._run_projection_rebuild(),
            name="governance-projection-rebuild",
        )

    async def aclose_projection_rebuild(self) -> None:
        """HAMCP-738 D1a (G13): cancel and await the background rebuild.

        At process shutdown ``asyncio.run`` also cancels the job with every
        other outstanding task; the old index stays published either way.
        """

        job, self._projection_rebuild_job = self._projection_rebuild_job, None
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)

    async def _run_projection_rebuild(self) -> None:
        """Rebuild the projection index cooperatively, in at most
        ``PROJECTION_REBUILD_MAX_PASSES`` passes.

        A pass that saw movement is discarded and run again. A job that ends
        without publishing leaves the last published index in use (readers
        keep saying ``rebuilding``), logs a content-free category, raises
        nothing into a reader, and starts the backoff.
        """

        outcome = "superseded"
        passes = 0
        try:
            while passes < PROJECTION_REBUILD_MAX_PASSES:
                if self._projection_index_current():
                    self._projection_rebuild_retry_at = None
                    return
                passes += 1
                self._projection_rebuild_passes += 1
                try:
                    if await self._projection_rebuild_pass():
                        self._projection_rebuild_retry_at = None
                        return
                except ChangePlanStorageError:
                    # Superseded, or a record that moved, went or was
                    # quarantined mid-scan: the next pass reads afresh.
                    continue
        except asyncio.CancelledError:
            raise
        except Exception:
            outcome = "failed"
        self._projection_rebuild_retry_at = (
            self._projection_rebuild_clock()
            + PROJECTION_REBUILD_BACKOFF_SECONDS
        )
        log_event(
            self.logger,
            logging.WARNING,
            "governance_projection_rebuild_incomplete",
            "The background projection index rebuild ended without "
            "publishing; the last published index stays in use.",
            context={"outcome": outcome, "passes": passes},
        )

    async def _projection_rebuild_pass(self) -> bool:
        """One cooperative pass; True when it published.

        The record scan is ``collect_health``'s: it yields between records,
        quarantines a corrupt record as ``list()`` does, and publishes a
        changed navigation index. Each plan's projection check runs in its
        own slice. The final section, from the fence check to the publish,
        has no ``await``: it refuses to publish if ``sensitive_values``, the
        store's generation, index rebuild count or directory token moved, or
        any record read was added, removed or rewritten (M3).
        """

        repository = self.repository
        # HAMCP-768 D1h: the pass's validation context (values and the
        # secret-path generation); a move of either discards the pass.
        ctx = self._capture_validation_context()

        def checkpoint() -> None:
            if not self._context_current(ctx):
                raise PlanHealthSnapshotSuperseded(
                    "projection_rebuild_superseded"
                )

        evidence: dict[str, PlanRecordEvidence] = {}
        plans = await repository.collect_health(
            checkpoint=checkpoint,
            watch=lambda _path: None,
            evidence=evidence,
        )
        fence = repository.projection_fence()
        failures: dict[str, ErrorCode] = {}
        historical: dict[str, HistoricalPolicyProjectionMatch] = {}
        for plan in plans:
            self._index_projection(plan, failures, historical, ctx)
            await _yield_to_due_work()
        # Final section: no await from here to the publish.
        if not self._context_current(ctx) or not repository.records_unmoved(
            evidence, fence
        ):
            return False
        self._publish_projection_index(failures, historical, ctx)
        return True

    def _ensure_projection_index_current(
        self, *, invalidate_health: bool = True
    ) -> None:
        if not self._projection_index_current():
            self._rebuild_projection_failure_index(
                invalidate_health=invalidate_health
            )

    def _update_projection_failure_index(self, plan: ChangePlan) -> None:
        error = self._projection_failure_for_plan(plan, inspection=False)
        if error is None:
            self._projection_failure_index.pop(plan.plan_id, None)
            match = (
                historical_policy_projection_match(plan)
                or terminal_nonexecution_projection_match(
                    plan, sensitive_values=self.sensitive_values
                )
            )
            if match is None:
                self._historical_policy_projection_index.pop(
                    plan.plan_id, None
                )
            else:
                self._historical_policy_projection_index[
                    plan.plan_id
                ] = match
        else:
            self._projection_failure_index[plan.plan_id] = error
            self._historical_policy_projection_index.pop(
                plan.plan_id, None
            )
        self._projection_index_update_count += 1
        self._health_cache_key = None
        self._health_cache = None

    def deep_audit_plan_store(self) -> dict[str, Any]:
        """Deliberately revalidate history and rebuild derived navigation."""

        # HAMCP-171: a deliberate deep audit also discards the in-memory
        # health safety verdicts so the next health scan validates afresh.
        self._safety_verdict_invalidate()
        self._health_incremental_discard()
        plan = self.repository.rebuild_navigation_index()
        task = self.task_repository.rebuild_navigation_index()
        self._rebuild_projection_failure_index()
        return {
            "plan_store": plan,
            "task_store": task,
            "projection_failure_count": len(
                self._projection_failure_index
            ),
            "historical_policy_snapshot_compatibility": (
                self._historical_policy_projection_summary()
            ),
            "authorization_source": "persisted_records",
        }

    def _historical_policy_projection_summary(self) -> dict[str, Any]:
        profiles = {
            profile: 0
            for profile in HISTORICAL_POLICY_PROJECTION_PROFILES
        }
        for match in self._historical_policy_projection_index.values():
            profiles[match.profile] += 1
        return {
            "model": HISTORICAL_POLICY_PROJECTION_MODEL,
            "compatible_count": len(
                self._historical_policy_projection_index
            ),
            "profile_counts": profiles,
            "authorization_effect": "none_projection_only",
        }

    def _new_id(self) -> str:
        while True:
            candidate = uuid.uuid4().hex
            if self.repository.get(candidate) is None:
                return candidate

    @staticmethod
    def plan_hash(plan: ChangePlan) -> str:
        if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
            operational = plan.operational
            if operational is None:
                return stable_hash({"invalid_operational_plan": plan.plan_id})
            immutable = {
                "contract_version": plan.contract_version,
                "plan_family": plan.plan_family,
                "plan_id": plan.plan_id,
                "plan_version": plan.plan_version,
                "operation": plan.operation.value,
                "target_type": plan.target_type,
                "target_id": plan.target_id,
                "expires_at": plan.expires_at,
                "requested_name": operational.requested_name,
                "provider": operational.provider,
                "provider_capability_evidence": (
                    operational.provider_capability_evidence
                ),
                "expected_effects": operational.expected_effects,
                "preconditions": operational.preconditions,
                "verification_contract": operational.verification_contract,
                "baseline": operational.baseline,
                "limitations": operational.limitations,
                "rollback_available": operational.rollback_available,
                "risk_level": plan.risk.level.value,
                "risk_apply_allowed": plan.risk.apply_allowed,
                "approval_kind": plan.approval.approval_kind,
                "approval_authority_version": plan.approval.authority_version,
            }
            if (
                plan.approval.authority_version
                >= APPROVAL_AUTHORITY_VERSION
                and plan.policy_decision is not None
            ):
                immutable["policy_decision"] = (
                    plan.policy_decision.to_dict()
                )
            return stable_hash(immutable)
        if plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION:
            immutable_operations = []
            for operation in sorted(plan.operations, key=lambda item: item.order):
                immutable_operation = {
                    "operation_id": operation.operation_id,
                    "order": operation.order,
                    "depends_on": list(operation.depends_on),
                    "resource_type": operation.resource_type,
                    "helper_type": operation.helper_type,
                    "action": operation.action,
                    "target_id": operation.target_id,
                    "current_state_fingerprint": operation.current_state_fingerprint,
                    "proposed_config_hash": operation.proposed_config_hash,
                    "raw_proposed_config_hash": stable_hash(
                        operation.proposed_config
                    ),
                    "normalized_proposed_config_hash": stable_hash(
                        operation.normalized_proposed_config
                    ),
                    "normalization_version": operation.normalization_version,
                    "risk_level": operation.risk.level.value,
                    "risk_apply_allowed": operation.risk.apply_allowed,
                }
                if operation.semantic_projection_hash is not None:
                    immutable_operation["semantic_projection_hash"] = (
                        operation.semantic_projection_hash
                    )
                if operation.called_scripts is not None:
                    immutable_operation["called_scripts_hash"] = stable_hash(
                        operation.called_scripts
                    )
                immutable_operations.append(immutable_operation)
            immutable = {
                "contract_version": plan.contract_version,
                "plan_id": plan.plan_id,
                "plan_version": plan.plan_version,
                "operation": plan.operation.value,
                "target_type": plan.target_type,
                "target_id": plan.target_id,
                "expires_at": plan.expires_at,
                "operations": immutable_operations,
                "risk_level": plan.risk.level.value,
                "risk_apply_allowed": plan.risk.apply_allowed,
                "approval_kind": plan.approval.approval_kind,
                "approval_authority_version": plan.approval.authority_version,
            }
            if plan.policy_decision is not None:
                immutable["policy_decision"] = (
                    plan.policy_decision.to_dict()
                )
            return stable_hash(immutable)

        # Contract-v1 hashing is intentionally unchanged. Historical and
        # in-flight single-automation plans retain their exact approved hashes.
        calculated_proposed_hash = stable_hash(
            normalize_automation(
                plan.proposed_config,
                normalization_version=plan.normalization_version,
            )
            or {}
        )
        immutable = {
            "plan_id": plan.plan_id,
            "plan_version": plan.plan_version,
            "operation": plan.operation.value,
            "target_type": plan.target_type,
            "target_id": plan.target_id,
            "expires_at": plan.expires_at,
            "current_state_fingerprint": plan.current_state_fingerprint,
            "proposed_config_hash": calculated_proposed_hash,
            "normalization_version": plan.normalization_version,
            "risk_level": plan.risk.level.value,
            "approval_kind": plan.approval.approval_kind,
            "rollback_expected_fingerprint": plan.rollback.expected_current_fingerprint,
        }
        # Beta 24 plan hashes predate external approval authority. Preserve
        # those historical hashes exactly for readable audit/history while
        # requiring every executable Beta 25 plan to bind authority version 2.
        # Legacy active plans still fail closed before any provider access.
        if plan.approval.authority_version >= 2:
            immutable["approval_authority_version"] = plan.approval.authority_version
        if (
            plan.approval.authority_version
            >= APPROVAL_AUTHORITY_VERSION
            and plan.policy_decision is not None
        ):
            immutable["policy_decision"] = plan.policy_decision.to_dict()
        return stable_hash(immutable)

    @staticmethod
    def _bind_new_plan_policy(plan: ChangePlan) -> None:
        decision = plan.policy_decision
        if decision is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        plan.approval.authority_version = APPROVAL_AUTHORITY_VERSION
        plan.approval.policy_decision_hash = (
            decision.policy_decision_hash
        )
        plan.approval.policy_class = decision.policy_class.value
        plan.approval.bundle_state = (
            "prohibited"
            if decision.policy_class == ApprovalPolicyClass.PROHIBITED
            else "pending_plan_approval"
        )
        plan.approval.same_principal_confirmed = None
        kind = second_action_kind(decision)
        if kind is None:
            plan.approval.elevated_risk_acknowledgement = None
            return
        record = ApprovalActionRecord(
            kind=kind,
            authority_version=second_action_authority_version(kind),
        )
        if kind is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT:
            binding = safety_critical_binding(plan)
            if binding is None:
                raise GovernanceError(
                    ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                    details={
                        "reason": "safety_critical_acknowledgement_unbindable",
                        "max_acknowledged_objects": MAX_ACKNOWLEDGED_OBJECTS,
                    },
                )
            record.safety_critical_projection_hash = binding["projection_hash"]
        plan.approval.elevated_risk_acknowledgement = record

    def _require_policy_snapshot(self, plan: ChangePlan, *, projection_only: bool = False) -> None:
        if plan.policy_decision is None:
            raise GovernanceError(
                ErrorCode.POLICY_SNAPSHOT_REQUIRED,
                details={"resource_id": plan.plan_id},
            )
        if not policy_snapshot_matches(plan):
            METRICS.record_classified_outcome(
                ErrorCode.POLICY_SNAPSHOT_MISMATCH.value
            )
            raise GovernanceError(
                ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                details={
                    "resource_id": plan.plan_id,
                    "policy_replan_required": bool(
                        plan.policy_decision.policy_version
                        != POLICY_VERSION
                        and not self._operational_intent_is_durable(plan)
                    ),
                },
            )
        if not projection_only and any(inverse_eligibility.markers(op) for op in plan.operations):
            if self.f3_runtime is None:
                raise GovernanceError(ErrorCode.UNSUPPORTED_CHANGE_OPERATION,
                                      details={"reason": "garage_inverse_f3_unavailable"})
            self.f3_runtime.require_rollback_source(plan)
        bundle_error = self._approval_bundle_integrity_error(plan)
        if bundle_error is not None:
            METRICS.record_classified_outcome(bundle_error.value)
            raise GovernanceError(
                bundle_error,
                details={"resource_id": plan.plan_id},
            )

    def _require_projection_policy_snapshot(
        self, plan: ChangePlan, *, inspection: bool = True
    ) -> None:
        """Validate current authority or exact terminal history for reads.

        Historical compatibility deliberately exists only at projection and
        readback-only recovery boundaries. Approval, apply, rollback, and
        pre-intent execution continue through current-policy authority.

        HAMCP-760: the task-absence check reads the plan's task file as
        stored, without rebuilding task navigation or quarantining anything,
        unless ``inspection`` is False. Only the two projection-index writers
        pass False and keep the navigating, repairing lookup.
        """

        if terminal_nonexecution_projection_match(
            plan, sensitive_values=self.sensitive_values
        ) is not None:
            try:
                task = (
                    self.task_repository.plan_task_for_inspection(plan.plan_id)
                    if inspection
                    else self.task_repository.get_for_plan(plan.plan_id)
                )
            except ExecutionTaskStorageError as exc:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                ) from exc
            if task is None:
                return
            # A task invalidates the never-executed profile. Shared authority
            # checks below retain their original refusal and error semantics.
        if policy_snapshot_matches(plan):
            # A durable inverse intent retains readback/projection authority even
            # when source evidence is unavailable. New writes still require the
            # source at load/apply and the complete-bundle preflight boundary.
            self._require_policy_snapshot(plan, projection_only=True)
            return
        if persisted_historical_policy_snapshot_matches(plan):
            # Exact F2-v1 or F2-v2 is immutable review evidence only. Approval, apply,
            # rollback, and recovery load through _require_policy_snapshot and
            # therefore cannot acquire current execution authority.
            bundle_error = self._approval_bundle_integrity_error(plan)
            if bundle_error is not None:
                METRICS.record_classified_outcome(bundle_error.value)
                raise GovernanceError(
                    bundle_error,
                    details={"resource_id": plan.plan_id},
                )
            return
        if historical_policy_projection_match(plan) is None:
            if historical_policy_projection_has_only_approval_mismatch(plan):
                bundle_error = self._approval_bundle_integrity_error(plan)
                if bundle_error is not None:
                    METRICS.record_classified_outcome(bundle_error.value)
                    raise GovernanceError(
                        bundle_error,
                        details={"resource_id": plan.plan_id},
                    )
            self._require_policy_snapshot(plan)
            return
        bundle_error = self._approval_bundle_integrity_error(plan)
        if bundle_error is not None:
            METRICS.record_classified_outcome(bundle_error.value)
            raise GovernanceError(
                bundle_error,
                details={"resource_id": plan.plan_id},
            )

    def _approval_bundle_integrity_error(
        self,
        plan: ChangePlan,
    ) -> ErrorCode | None:
        """Validate persisted authority-v3 state without upgrading legacy data."""

        decision = plan.policy_decision
        if decision is None:
            return None
        approval = plan.approval
        if approval.authority_version != APPROVAL_AUTHORITY_VERSION:
            return ErrorCode.APPROVAL_AUTHORITY_MISMATCH
        if (
            approval.policy_decision_hash
            != decision.policy_decision_hash
            or approval.policy_class != decision.policy_class.value
        ):
            return ErrorCode.POLICY_SNAPSHOT_MISMATCH

        acknowledgement = approval.elevated_risk_acknowledgement
        if decision.policy_class == ApprovalPolicyClass.PROHIBITED:
            return (
                None
                if self._is_effectively_prohibited_plan(
                    plan, policy_snapshot_validated=True
                )
                else ErrorCode.APPROVAL_SEQUENCE_FAILURE
            )
        if (
            not decision.required_acknowledgements
            or decision.required_acknowledgements[0]
            is not ApprovalActionKind.PLAN_APPROVAL
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        required_kind = second_action_kind(decision)
        if tuple(decision.required_acknowledgements) != (
            (ApprovalActionKind.PLAN_APPROVAL,)
            if required_kind is None
            else (ApprovalActionKind.PLAN_APPROVAL, required_kind)
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if (required_kind is not None) != (acknowledgement is not None):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if acknowledgement is not None and (
            acknowledgement.kind is not required_kind
            or acknowledgement.authority_version
            != second_action_authority_version(required_kind)
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        safety_binding: dict[str, Any] | None = None
        if acknowledgement is not None:
            if (
                required_kind
                is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
            ):
                safety_binding = safety_critical_binding(plan)
                if (
                    safety_binding is None
                    or acknowledgement.safety_critical_projection_hash
                    != safety_binding["projection_hash"]
                ):
                    return ErrorCode.POLICY_SNAPSHOT_MISMATCH
                if acknowledgement.acknowledged_objects is not None and (
                    acknowledgement.acknowledged_objects
                    != safety_binding["objects"]
                ):
                    return ErrorCode.APPROVAL_SEQUENCE_FAILURE
            elif (
                acknowledgement.safety_critical_projection_hash is not None
                or acknowledgement.acknowledged_objects is not None
            ):
                return ErrorCode.APPROVAL_SEQUENCE_FAILURE

        expected_state_pairs: dict[
            str, tuple[ApprovalState, ApprovalState | None]
        ] = {
            "pending_plan_approval": (
                approval.state,
                (
                    acknowledgement.state
                    if acknowledgement is not None
                    else None
                ),
            ),
            **(
                {
                    SECOND_ACTION_PENDING_STATES[required_kind]: (
                        ApprovalState.APPROVED,
                        ApprovalState.EXTERNAL_PENDING,
                    )
                }
                if required_kind is not None
                else {}
            ),
            "fully_approved": (
                ApprovalState.APPROVED,
                (
                    ApprovalState.APPROVED
                    if acknowledgement is not None
                    else None
                ),
            ),
            "consumed": (
                ApprovalState.CONSUMED,
                (
                    ApprovalState.CONSUMED
                    if acknowledgement is not None
                    else None
                ),
            ),
            "rejected": (
                ApprovalState.REJECTED,
                (
                    ApprovalState.REJECTED
                    if acknowledgement is not None
                    else None
                ),
            ),
            "expired": (
                ApprovalState.EXPIRED,
                (
                    ApprovalState.EXPIRED
                    if acknowledgement is not None
                    else None
                ),
            ),
            "invalidated": (
                ApprovalState.INVALIDATED,
                (
                    ApprovalState.INVALIDATED
                    if acknowledgement is not None
                    else None
                ),
            ),
        }
        bundle_state = approval.bundle_state or ""
        if bundle_state not in expected_state_pairs:
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        top_state, acknowledgement_state = expected_state_pairs[bundle_state]
        if bundle_state == "pending_plan_approval":
            if approval.state not in {
                ApprovalState.REQUIRED,
                ApprovalState.EXTERNAL_PENDING,
            }:
                return ErrorCode.APPROVAL_SEQUENCE_FAILURE
            if acknowledgement is not None and acknowledgement.state != (
                ApprovalState.REQUIRED
            ):
                return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        elif approval.state != top_state or (
            acknowledgement is not None
            and acknowledgement.state != acknowledgement_state
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE

        if approval.state in {
            ApprovalState.EXTERNAL_PENDING,
            ApprovalState.APPROVED,
            ApprovalState.CONSUMED,
        } and (
            approval.channel != APPROVAL_CHANNEL
            or approval.bound_plan_hash
            != ChangeGovernanceService.plan_hash(plan)
            or not approval.challenge_id
            or not approval.challenge_expires_at
            or approval.challenge_plan_version != plan.plan_version
            or approval.challenge_target_type != plan.target_type
            or approval.challenge_target_id != plan.target_id
            or approval.challenge_operation != plan.operation.value
            or approval.challenge_risk_level != plan.risk.level.value
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if bundle_state in {"fully_approved", "consumed"} and (
            not approval.approver_principal
            or not approval.approved_at
            or not approval.approval_expires_at
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if acknowledgement is not None and acknowledgement.state in {
            ApprovalState.EXTERNAL_PENDING,
            ApprovalState.APPROVED,
            ApprovalState.CONSUMED,
        } and (
            not acknowledgement.challenge_id
            or not acknowledgement.challenge_expires_at
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if acknowledgement is not None and acknowledgement.challenge_id and (
            acknowledgement.bound_plan_hash
            != ChangeGovernanceService.plan_hash(plan)
            or acknowledgement.policy_decision_hash
            != decision.policy_decision_hash
            or acknowledgement.policy_class
            != decision.policy_class.value
            or acknowledgement.risk_delta != decision.risk_delta.value
            or acknowledgement.physical_consequence
            != decision.physical_consequence.value
        ):
            return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        if bundle_state in {"fully_approved", "consumed"} and (
            acknowledgement is not None
            and (
                not acknowledgement.granted_at
                or acknowledgement.approver_principal
                != approval.approver_principal
                or approval.same_principal_confirmed is not True
            )
        ):
            return ErrorCode.APPROVAL_PRINCIPAL_MISMATCH
        if safety_binding is not None and acknowledgement is not None:
            granted = acknowledgement.acknowledged_objects is not None
            if (
                acknowledgement.state
                in {ApprovalState.APPROVED, ApprovalState.CONSUMED}
                and not granted
            ) or (
                acknowledgement.state
                in {ApprovalState.REQUIRED, ApprovalState.EXTERNAL_PENDING}
                and granted
            ):
                return ErrorCode.APPROVAL_SEQUENCE_FAILURE
        return None

    @staticmethod
    def _prohibited_approval_has_authority_evidence(plan: ChangePlan) -> bool:
        """Return whether a prohibited record contains actionable authority."""

        approval = plan.approval
        return bool(
            approval.channel is not None
            or approval.approver_principal is not None
            or approval.principal_separation_enforced is not None
            or approval.approved_at is not None
            or approval.approving_caller_id is not None
            or approval.approval_note is not None
            or approval.bound_plan_hash is not None
            or approval.consumed_at is not None
            or approval.approval_expires_at is not None
            or approval.challenge_id is not None
            or approval.challenge_requested_at is not None
            or approval.challenge_expires_at is not None
            or approval.challenge_plan_version is not None
            or approval.challenge_target_type is not None
            or approval.challenge_target_id is not None
            or approval.challenge_operation is not None
            or approval.challenge_risk_level is not None
            or approval.request_note is not None
            or approval.csrf_digest is not None
            or approval.csrf_issued_at is not None
            or approval.same_principal_confirmed is not None
            or approval.elevated_risk_acknowledgement is not None
        )

    @staticmethod
    def _prohibited_plan_has_non_event_execution_evidence(
        plan: ChangePlan,
    ) -> bool:
        """Reject compatibility when dispatch or successful work is present."""

        if (
            plan.applied_at is not None
            or plan.apply_request_id is not None
            or plan.post_apply_fingerprint is not None
            or plan.snapshot is not None
            or plan.failure_information is not None
            or plan.verification.status != "not_run"
            or plan.verification.checked_at is not None
            or plan.verification.desired_fingerprint is not None
            or plan.verification.actual_fingerprint is not None
            or plan.verification.config_check_status is not None
            or bool(plan.verification.mismatch_fields)
            or plan.verification.duration_ms is not None
            or plan.configuration_check_status not in {None, "not_run"}
            or plan.rollback.requested_at is not None
            or plan.rollback.approved_at is not None
            or plan.rollback.rolled_back_at is not None
            or plan.rollback.request_id is not None
            or plan.rollback.expected_current_fingerprint is not None
            or plan.rollback.failure_code is not None
            or plan.execution_outcome
            not in {None, "not_started", "not_applied"}
        ):
            return True
        if any(
            operation.execution_status != StepExecutionStatus.PENDING
            or operation.execution_receipt is not None
            or operation.snapshot is not None
            or operation.post_apply_fingerprint is not None
            or operation.failure_information is not None
            or operation.verification.status != "not_run"
            or operation.verification.checked_at is not None
            or operation.verification.desired_fingerprint is not None
            or operation.verification.actual_fingerprint is not None
            or operation.verification.config_check_status is not None
            or bool(operation.verification.mismatch_fields)
            or operation.verification.duration_ms is not None
            for operation in plan.operations
        ):
            return True
        if plan.operational is not None:
            dispatch = plan.operational.dispatch
            if (
                bool(dispatch.get("dispatched"))
                or dispatch.get("attempt_count") not in {None, 0}
                or dispatch.get("attempted_at") is not None
                or dispatch.get("provider_operation_id") is not None
                or dispatch.get("provider_response_received") is True
                or plan.operational.final_outcome is not None
                or plan.operational.verification.status != "not_run"
                or plan.operational.verification.attempt_count != 0
            ):
                return True
        return False

    @staticmethod
    def _prohibited_creation_event(plan: ChangePlan) -> str:
        """The one creation event a reviewed prohibited plan may carry.

        HAMCP-304: a contract-v3 operational plan's create path records its
        own operation's event. Every other plan keeps ``change_plan_created``.
        """

        if (
            not record_inspection.PRE_HAMCP304_PROJECTION.get()
            and plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
            and plan.plan_family == "operational_administration"
            and plan.operational is not None
            and plan.operation in OPERATIONAL_PLAN_CREATION_EVENTS
        ):
            return OPERATIONAL_PLAN_CREATION_EVENTS[plan.operation]
        return "change_plan_created"

    @staticmethod
    def _prohibited_plan_has_execution_evidence(plan: ChangePlan) -> bool:
        """Reject execution evidence under the reviewed default event profile."""

        has_non_event_evidence = (
            ChangeGovernanceService._prohibited_plan_has_non_event_execution_evidence(
                plan
            )
        )
        if has_non_event_evidence:
            return True
        created_event = ChangeGovernanceService._prohibited_creation_event(plan)
        allowed_events = {
            created_event: (
                "success",
                None,
            ),
            "policy_approval_rejected": (
                "rejected",
                ErrorCode.PROHIBITED_CHANGE.value,
            ),
            "change_apply_rejected": (
                "rejected",
                ErrorCode.PROHIBITED_CHANGE.value,
            ),
            "change_plan_superseded": (
                "rejected",
                None,
            ),
        }
        for event in plan.events:
            if event.event not in allowed_events:
                return True
            result_status, required_code = allowed_events[event.event]
            if (
                event.result_status != result_status
                or event.error_code != required_code
            ):
                return True
        event_names = [event.event for event in plan.events]
        if (
            not event_names
            or event_names[0] != created_event
            or event_names.count(created_event) != 1
            or event_names.count("change_plan_superseded") > 1
        ):
            return True
        return False

    @staticmethod
    def _is_beta6_legacy_expired_automation_candidate(
        plan: ChangePlan,
    ) -> bool:
        """Identify the legacy era without treating its fields as proof."""

        return bool(
            plan.contract_version
            == BETA6_LEGACY_EXPIRED_AUTOMATION_CONTRACT_VERSION
            and (
                plan.status == PlanStatus.EXPIRED
                or plan.approval.state == ApprovalState.INVALIDATED
                or plan.approval.bundle_state == "invalidated"
                or any(
                    event.event == "change_plan_expired"
                    for event in plan.events
                )
            )
        )

    def _beta6_legacy_expired_automation_failures(
        self,
        plan: ChangePlan,
        *,
        policy_snapshot_validated: bool = False,
    ) -> tuple[str, ...]:
        """Validate the exact Beta 6 legacy expired-automation profile."""

        failures: list[str] = []
        decision = plan.policy_decision
        approval = plan.approval
        if decision is None:
            failures.append("legacy_policy_snapshot_missing")
        else:
            if decision.policy_class != ApprovalPolicyClass.PROHIBITED:
                failures.append("legacy_policy_class_not_prohibited")
            if decision.required_acknowledgements:
                failures.append("legacy_required_acknowledgements_not_empty")
            if approval.policy_decision_hash != decision.policy_decision_hash:
                failures.append("legacy_approval_policy_hash_mismatch")
            if approval.policy_class != decision.policy_class.value:
                failures.append("legacy_approval_policy_class_mismatch")
            if (
                not policy_snapshot_validated
                and not policy_snapshot_matches(plan)
                and not persisted_historical_policy_snapshot_matches(plan)
            ):
                failures.append("legacy_policy_snapshot_invalid")
        if plan.risk.apply_allowed:
            failures.append("legacy_apply_allowed")
        if (
            plan.contract_version
            != BETA6_LEGACY_EXPIRED_AUTOMATION_CONTRACT_VERSION
        ):
            failures.append("legacy_contract_version_not_supported")
        if plan.plan_version != 1:
            failures.append("legacy_plan_version_not_supported")
        if plan.operation != ChangeOperation.UPDATE_AUTOMATION:
            failures.append("legacy_operation_not_update_automation")
        if plan.target_type != "automation":
            failures.append("legacy_target_type_not_automation")
        if not plan.target_id:
            failures.append("legacy_target_id_empty")
        if plan.target_id == plan.plan_id:
            failures.append("legacy_target_id_matches_plan_id")
        if plan.operations:
            failures.append("legacy_operations_not_empty")
        if plan.status != PlanStatus.EXPIRED:
            failures.append("legacy_status_not_expired")
        if approval.state != ApprovalState.INVALIDATED:
            failures.append("legacy_approval_state_not_invalidated")
        if approval.bundle_state != "invalidated":
            failures.append("legacy_bundle_state_not_invalidated")
        if approval.authority_version != APPROVAL_AUTHORITY_VERSION:
            failures.append("legacy_approval_authority_version_mismatch")
        if approval.approval_kind != "apply":
            failures.append("legacy_approval_kind_not_apply")

        observed_events = tuple(
            (event.event, event.result_status, event.error_code)
            for event in plan.events
        )
        allowed_event_sequences = (
            (
                ("change_plan_created", "success", None),
                (
                    "change_plan_expired",
                    "rejected",
                    ErrorCode.CHANGE_PLAN_EXPIRED.value,
                ),
            ),
            (
                ("change_plan_created", "success", None),
                (
                    "policy_approval_rejected",
                    "rejected",
                    ErrorCode.PROHIBITED_CHANGE.value,
                ),
                (
                    "change_apply_rejected",
                    "rejected",
                    ErrorCode.PROHIBITED_CHANGE.value,
                ),
                (
                    "change_plan_expired",
                    "rejected",
                    ErrorCode.CHANGE_PLAN_EXPIRED.value,
                ),
            ),
        )
        if observed_events not in allowed_event_sequences:
            failures.append("legacy_event_sequence_not_supported")
        if self._prohibited_approval_has_authority_evidence(plan):
            failures.append("legacy_approval_authority_evidence_present")
        if self._prohibited_plan_has_non_event_execution_evidence(plan):
            failures.append("legacy_execution_evidence_present")
        try:
            task = self.task_repository.get_for_plan(plan.plan_id)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        if task is not None:
            failures.append("legacy_execution_task_present")
        return tuple(failures)

    def _effective_prohibited_plan_failures(
        self,
        plan: ChangePlan,
        *,
        policy_snapshot_validated: bool = False,
    ) -> tuple[str, ...]:
        """Explain why a record does not match a reviewed prohibited shape.

        Clause names are private, deterministic, and contain no record data.
        Task storage is consulted exactly once and storage errors remain fatal.
        """

        if self._is_beta6_legacy_expired_automation_candidate(plan):
            return self._beta6_legacy_expired_automation_failures(
                plan,
                policy_snapshot_validated=policy_snapshot_validated,
            )

        failures: list[str] = []
        decision = plan.policy_decision
        approval = plan.approval
        if decision is None:
            failures.append("policy_snapshot_missing")
        else:
            if decision.policy_class != ApprovalPolicyClass.PROHIBITED:
                failures.append("policy_class_not_prohibited")
            if decision.required_acknowledgements:
                failures.append("required_acknowledgements_not_empty")
            if approval.policy_decision_hash != decision.policy_decision_hash:
                failures.append("approval_policy_hash_mismatch")
            if approval.policy_class != decision.policy_class.value:
                failures.append("approval_policy_class_mismatch")
            if (
                not policy_snapshot_validated
                and not policy_snapshot_matches(plan)
                and not persisted_historical_policy_snapshot_matches(plan)
            ):
                failures.append("policy_snapshot_invalid")
        if plan.risk.apply_allowed:
            failures.append("apply_allowed")
        if approval.authority_version != APPROVAL_AUTHORITY_VERSION:
            failures.append("approval_authority_version_mismatch")
        if approval.approval_kind != "apply":
            failures.append("approval_kind_not_apply")
        if self._prohibited_approval_has_authority_evidence(plan):
            failures.append("approval_authority_evidence_present")
        if self._prohibited_plan_has_execution_evidence(plan):
            failures.append("execution_evidence_present")
        try:
            task = self.task_repository.get_for_plan(plan.plan_id)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        if task is not None:
            failures.append("execution_task_present")

        historical_candidate = bool(
            plan.status == PlanStatus.SUPERSEDED
            or approval.state == ApprovalState.INVALIDATED
            or approval.bundle_state == "invalidated"
            or any(
                event.event == "change_plan_superseded"
                for event in plan.events
            )
        )
        current_candidate = bool(
            approval.bundle_state == "prohibited"
            or plan.status == PlanStatus.AWAITING_APPROVAL
        )
        if historical_candidate:
            if (
                plan.contract_version
                != BETA6_PROHIBITED_COMPAT_CONTRACT_VERSION
            ):
                failures.append(
                    "historical_contract_version_not_supported"
                )
            if plan.operation != ChangeOperation.CONFIGURATION_PLAN:
                failures.append("historical_operation_not_configuration_plan")
            if plan.target_type != "configuration_plan":
                failures.append("historical_target_type_not_configuration_plan")
            if plan.target_id != plan.plan_id:
                failures.append("historical_target_id_not_plan_id")
            if not plan.operations:
                failures.append("historical_operations_missing")
            if plan.status != PlanStatus.SUPERSEDED:
                failures.append("historical_status_not_superseded")
            if approval.state != ApprovalState.INVALIDATED:
                failures.append("historical_approval_state_not_invalidated")
            if approval.bundle_state != "invalidated":
                failures.append("historical_bundle_state_not_invalidated")
            if not any(
                event.event == "change_plan_superseded"
                for event in plan.events
            ):
                failures.append("historical_superseded_event_missing")
        elif current_candidate:
            if approval.bundle_state != "prohibited":
                failures.append("current_bundle_state_not_prohibited")
            if approval.state != ApprovalState.REQUIRED:
                failures.append("current_approval_state_not_required")
            if plan.status != PlanStatus.AWAITING_APPROVAL:
                failures.append("current_status_not_awaiting_approval")
        else:
            failures.append("prohibited_representation_not_supported")
        return tuple(failures)

    def _is_effectively_prohibited_plan(
        self,
        plan: ChangePlan,
        *,
        policy_snapshot_validated: bool = False,
    ) -> bool:
        """Recognize current and exact safe Beta 6 prohibited records.

        Beta 6 persisted two reviewed forms: contract-v2 configuration plans
        superseded by a later same-target plan, and contract-v1 automation
        plans expired through the legacy lifecycle. Their immutable F2 policy
        snapshots remained prohibited with no acknowledgement, challenge,
        task, dispatch, apply, or rollback authority. Beta 10 treats only the
        exact source-generated forms as terminal without rewriting them.
        """

        projection_snapshot_validated = bool(
            policy_snapshot_validated
            or historical_policy_projection_match(plan) is not None
        )
        return not self._effective_prohibited_plan_failures(
            plan,
            policy_snapshot_validated=projection_snapshot_validated,
        )

    @staticmethod
    def _approval_bundle_state(plan: ChangePlan) -> str:
        approval = plan.approval
        if approval.bundle_state:
            return approval.bundle_state
        if approval.state == ApprovalState.CONSUMED:
            return "consumed"
        if approval.state == ApprovalState.REJECTED:
            return "rejected"
        if approval.state == ApprovalState.EXPIRED:
            return "expired"
        if approval.state == ApprovalState.INVALIDATED:
            return "invalidated"
        if approval.state == ApprovalState.APPROVED:
            return "fully_approved"
        return "pending_plan_approval"

    @staticmethod
    def _elevated_acknowledgement(
        plan: ChangePlan,
    ) -> ApprovalActionRecord | None:
        return plan.approval.elevated_risk_acknowledgement

    def _identifier_details(self, **identifiers: Any) -> dict[str, Any]:
        """HAMCP-191 H1g: caller identifiers echoed in error details.

        An identifier the strict input check refuses (a known secret or
        secret-bearing text, even one that fits the identifier format) is
        withheld (omitted); an ordinary identifier is echoed unchanged.
        """

        safe: dict[str, Any] = {}
        for key, value in identifiers.items():
            try:
                unsafe = bool(
                    persistence_safety_errors({key: value}, self.sensitive_values)
                )
            except Exception:
                unsafe = True
            if not unsafe:
                safe[key] = value
        return safe

    def _load(
        self,
        plan_id: str,
        *,
        f3_rollback_source: bool = False,
        reverification_history: bool = False,
    ) -> ChangePlan:
        try:
            plan = self.repository.get(plan_id)
        except ChangePlanStorageError as exc:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc
        if plan is None:
            METRICS.record_classified_outcome("change_plan_not_found")
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_NOT_FOUND,
                details=self._identifier_details(resource_id=plan_id),
            )
        self._require_v2_persisted_plan_safe(plan)
        if (
            reverification_history
            and plan.approval.state == ApprovalState.CONSUMED
            and persisted_f2_v2_policy_snapshot_matches(plan)
        ):
            # A consumed pre-HAMCP-213 plan stays readback-only evidence for
            # reverifying its own applied task. Reverification reads and
            # records receipts; it never dispatches under this decision.
            bundle_error = self._approval_bundle_integrity_error(plan)
            if bundle_error is not None:
                METRICS.record_classified_outcome(bundle_error.value)
                raise GovernanceError(
                    bundle_error,
                    details={"resource_id": plan.plan_id},
                )
            return plan
        if plan.policy_decision is not None and not (
            # An exact pre-HAMCP-213 snapshot remains read-only rollback source
            # evidence. F3 evaluates the inverse plan under current policy, so
            # the historical decision never authorizes the new dispatch.
            f3_rollback_source
            and persisted_f2_v2_policy_snapshot_matches(plan)
        ):
            self._require_policy_snapshot(plan)
        return plan

    def _load_for_projection(self, plan_id: str) -> ChangePlan:
        """Load a readable plan without extending historical authority."""

        try:
            plan = self.repository.get(plan_id)
        except ChangePlanStorageError as exc:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc
        if plan is None:
            METRICS.record_classified_outcome("change_plan_not_found")
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_NOT_FOUND,
                details=self._identifier_details(resource_id=plan_id),
            )
        self._require_v2_persisted_plan_safe(plan)
        if plan.policy_decision is not None:
            self._require_projection_policy_snapshot(plan)
        return plan

    def _load_task(self, task_id: str) -> ExecutionTask:
        try:
            task = self.task_repository.get(task_id)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        if task is None:
            METRICS.record_classified_outcome("execution_task_not_found")
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_NOT_FOUND,
                details={"resource_id": task_id},
            )
        return task

    def _save_task(self, task: ExecutionTask) -> None:
        try:
            self.task_repository.save(task)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc

    @staticmethod
    def _task_target(plan: ChangePlan) -> dict[str, Any]:
        return {
            "target_type": plan.target_type,
            "target_id": plan.target_id,
        }

    @staticmethod
    def _task_approval_reference(plan: ChangePlan) -> dict[str, Any]:
        """Persist bounded authority references without approval principals."""

        acknowledgement = (
            plan.approval.elevated_risk_acknowledgement
        )
        value = {
            "approval_kind": plan.approval.approval_kind,
            "authority_version": plan.approval.authority_version,
            "bound_plan_hash": plan.approval.bound_plan_hash,
            "approval_state": plan.approval.state.value,
            "challenge_id": plan.approval.challenge_id,
            "approval_expires_at": plan.approval.approval_expires_at,
            "policy_class": plan.approval.policy_class,
            "policy_decision_hash": (
                plan.approval.policy_decision_hash
            ),
            "required_acknowledgements": (
                [
                    item.value
                    for item in plan.policy_decision.required_acknowledgements
                ]
                if plan.policy_decision is not None
                else []
            ),
            "approval_bundle_state": (
                ChangeGovernanceService._approval_bundle_state(plan)
            ),
            "same_principal_confirmed": (
                plan.approval.same_principal_confirmed
            ),
            "plan_approval": {
                "kind": ApprovalActionKind.PLAN_APPROVAL.value,
                "challenge_id": plan.approval.challenge_id,
                "state": plan.approval.state.value,
                "granted_at": plan.approval.approved_at,
                "consumed_at": plan.approval.consumed_at,
            },
        }
        if acknowledgement is not None:
            value["elevated_risk_acknowledgement"] = {
                "kind": acknowledgement.kind.value,
                "authority_version": acknowledgement.authority_version,
                "bound_plan_hash": acknowledgement.bound_plan_hash,
                "policy_decision_hash": (
                    acknowledgement.policy_decision_hash
                ),
                "policy_class": acknowledgement.policy_class,
                "risk_delta": acknowledgement.risk_delta,
                "physical_consequence": (
                    acknowledgement.physical_consequence
                ),
                "challenge_id": acknowledgement.challenge_id,
                "state": acknowledgement.state.value,
                "granted_at": acknowledgement.granted_at,
                "consumed_at": acknowledgement.consumed_at,
            }
            if (
                acknowledgement.kind
                is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
            ):
                value["elevated_risk_acknowledgement"].update(
                    {
                        "safety_critical_projection_hash": (
                            acknowledgement.safety_critical_projection_hash
                        ),
                        # Task evidence is depth-bounded; record the exact
                        # acknowledged object set as a digest and count. The
                        # plan record keeps the set and dispatch rechecks it.
                        "acknowledged_objects_hash": (
                            stable_hash(acknowledgement.acknowledged_objects)
                            if acknowledgement.acknowledged_objects is not None
                            else None
                        ),
                        "acknowledged_object_count": len(
                            acknowledgement.acknowledged_objects or []
                        ),
                    }
                )
        return value

    def _task_idempotency_key(
        self, plan: ChangePlan, plan_hash: str
    ) -> str:
        return stable_hash(
            {
                "task_schema_version": 1,
                "plan_id": plan.plan_id,
                "plan_hash": plan_hash,
                "operation": plan.operation.value,
                "target": self._task_target(plan),
                "execution_intent": "apply_change_plan",
            }
        )

    def _new_task_id(self) -> str:
        while True:
            candidate = uuid.uuid4().hex
            if self.task_repository.get(candidate) is None:
                return candidate

    def _task_audit(
        self,
        task: ExecutionTask,
        event_type: str,
        result_status: str,
        *,
        error_code: str | None = None,
        failure_information: dict[str, Any] | None = None,
    ) -> None:
        safe = {
            "event": event_type,
            "request_id": current_request_id(),
            "access": "write",
            "operation_class": "execution_task_lifecycle",
            "task_id": task.task_id,
            "plan_id": task.plan_id,
            "operation": task.operation,
            "target_type": task.target.get("target_type"),
            "target_id": task.target.get("target_id"),
            "task_state": task.state.value,
            "terminal_outcome": task.terminal_outcome,
            "result_status": result_status,
            "error_code": error_code,
            "approval_consumed": self._task_approval_consumed(task),
            "approval_authority_version": (
                task.approval_reference.get("authority_version")
            ),
            "policy_class": task.approval_reference.get(
                "policy_class"
            ),
            "policy_decision_hash": task.approval_reference.get(
                "policy_decision_hash"
            ),
            "same_principal_requirement": bool(
                SECOND_ACTION_VALUES.intersection(
                    task.approval_reference.get(
                        "required_acknowledgements"
                    )
                    or []
                )
            ),
            "fallback_occurred": False,
            "fallback": "none",
        }
        # HAMCP-249: a refusal event names its bounded, fixed-vocabulary
        # reason; only the reviewed reason fields are taken.
        reason = pre_dispatch_reasons.log_reason(failure_information)
        if reason is not None:
            safe["check"] = reason["check"]
            safe["failure_information"] = reason
        # HAMCP-181 S12: new entries derive the dispatch fields from the
        # shared projection; historical audit records are not rewritten.
        facts = self._dispatch_facts(task)
        safe["provider_dispatch_occurred"] = facts.provider_dispatch_occurred
        safe["dispatch_phase"] = facts.dispatch_phase
        if self.audit:
            self.audit.write(safe)
        log_event(
            self.logger,
            (
                logging.INFO
                if result_status == "success"
                else logging.WARNING
            ),
            event_type,
            "Durable governed execution-task lifecycle event.",
            context=safe,
        )

    def _record_task_event(
        self,
        task: ExecutionTask,
        event_type: str,
        *,
        new_state: ExecutionTaskState | None = None,
        changes: dict[str, Any] | None = None,
        result_status: str = "success",
        error_code: str | None = None,
        failure_information: dict[str, Any] | None = None,
    ) -> None:
        try:
            task.append_event(
                event_type,
                self._timestamp(),
                new_state=new_state,
                changes=changes,
                request_id=current_request_id(),
            )
        except ValueError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_INVALID_STATE,
                details={
                    "task_id": task.task_id,
                    "task_state": task.state.value,
                },
            ) from exc
        self._save_task(task)
        self._task_audit(
            task,
            event_type,
            result_status,
            error_code=error_code,
            failure_information=failure_information,
        )

    def _create_task_for_plan(
        self, plan: ChangePlan, plan_hash: str, *, persist: bool = True
    ) -> ExecutionTask:
        timestamp = self._timestamp()
        task = new_execution_task(
            task_id=self._new_task_id(),
            plan_id=plan.plan_id,
            plan_hash=plan_hash,
            operation=plan.operation.value,
            target=self._task_target(plan),
            timestamp=timestamp,
            execution_request_id=current_request_id(),
            idempotency_key=self._task_idempotency_key(plan, plan_hash),
            approval_reference=self._task_approval_reference(plan),
            legacy_projection={
                "record_kind": "f1_execution_task",
                "plan_status": plan.status.value,
                "execution_outcome": plan.execution_outcome,
            },
        )
        if persist:
            self._save_task(task)
            self._task_audit(task, "task_created", "success")
        return task

    def _resolve_task_for_apply(
        self, plan: ChangePlan, expected_plan_hash: str
    ) -> tuple[ExecutionTask | None, bool]:
        calculated = self.plan_hash(plan)
        try:
            existing = self.task_repository.get_for_plan(plan.plan_id)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        if existing is not None:
            if (
                existing.plan_hash != calculated
                or existing.idempotency_key
                != self._task_idempotency_key(plan, calculated)
            ):
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                    details={
                        "task_id": existing.task_id,
                        "reason": "task_plan_authority_mismatch",
                    },
                )
            return existing, True

        # Historical completed plans remain taskless legacy records. Invalid or
        # unapproved apply requests are rejected by the existing plan path
        # before they can acquire an execution opportunity.
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.APPLIED:
            return None, False
        if (
            not expected_plan_hash
            or expected_plan_hash != calculated
            or not self._valid_external_approval(plan, "apply")
        ):
            return None, False
        return self._create_task_for_plan(plan, calculated), False

    @staticmethod
    def _task_is_dispatched(task: ExecutionTask) -> bool:
        return bool(task.dispatched_at or task.provider_attempts)

    @staticmethod
    def _task_approval_consumed(task: ExecutionTask) -> bool:
        return task.approval_reference.get("approval_state") == (
            ApprovalState.CONSUMED.value
        )

    def _dispatch_facts(self, task: ExecutionTask) -> DispatchFacts:
        """The shared HAMCP-181 display projection; never authority.

        Eligibility, claim, rollback admission and cancellation keep their
        stored-intent predicates (``_task_is_dispatched``).  Without a
        readable F3 child manifest an F3 task projects as uncertain (c).
        """

        if task.legacy_projection.get("execution_authority") != "f3_child_sequence":
            return legacy_dispatch_facts(task)
        if self.f3_runtime is None:
            return f3_dispatch_facts(task=task, children=None)
        try:
            return self.f3_runtime.dispatch_facts_for_task(task)
        except Exception:
            return f3_dispatch_facts(task=task, children=None)

    @staticmethod
    def duplicate_apply_message(facts: DispatchFacts) -> str:
        """Phase-derived duplicate-apply wording (HAMCP-181 S10, F-03)."""

        if facts.dispatch_phase in {PHASE_PRE_INTENT, PHASE_ALREADY_PRESENT}:
            return (
                "The operational apply already ended without a dispatch "
                "intent and will not be repeated."
            )
        if facts.dispatch_phase == PHASE_INTENT_RECORDED_NOT_SENT:
            return (
                "The operational apply recorded its single dispatch intent, "
                "but the provider call was not sent; it will not be repeated."
            )
        return (
            "The operational apply already recorded its single dispatch "
            "intent and will not be repeated."
        )

    @staticmethod
    def cancel_refusal_message(facts: DispatchFacts) -> str:
        """Phase-derived cancellation-refusal wording (HAMCP-181 S11)."""

        if facts.dispatch_phase in {PHASE_PRE_INTENT, PHASE_ALREADY_PRESENT}:
            return (
                "The execution task can no longer be cancelled in its current "
                "state; no dispatch intent was recorded."
            )
        return (
            "An execution task cannot be cancelled after dispatch intent "
            "was recorded."
        )

    def _task_plan_projection(
        self, task: ExecutionTask, *, facts: DispatchFacts | None = None
    ) -> dict[str, Any]:
        facts = facts if facts is not None else self._dispatch_facts(task)
        value = {
            "record_kind": "f1_execution_task",
            "task_id": task.task_id,
            "task_state": task.state.value,
            "terminal_outcome": task.terminal_outcome,
            "updated_at": task.updated_at,
            "provider_dispatch_occurred": facts.provider_dispatch_occurred,
        }

        if task.legacy_projection.get("execution_authority") == "f3_child_sequence":
            # Use the same authoritative parent/child projection as the task
            # reader. Legacy operational verification remains historical data.
            public_task = (
                self.f3_runtime.decorate_task(task, facts=facts)
                if self.f3_runtime is not None
                else self._public_task(task, include_events=False)
            )
            value["verification_summary"] = deepcopy(
                public_task["verification_summary"]
            )
            # HAMCP-417 (E049): each recorded creation-identity capture, from
            # the same child projection get_execution_task shows.
            value["created_identities"] = [
                {
                    "operation_id": child["operation_id"],
                    "child_execution_id": child["child_execution_id"],
                    "created_identity_capture": child["created_identity_capture"],
                    "created_identity": deepcopy(child["created_identity"]),
                }
                for child in public_task.get("f3_children", ())
                if child.get("created_identity_capture") is not None
            ]
        # HAMCP-181 S4/S5: additive qualifiers from the same facts object.
        projected = facts.public_fields()
        projected.pop("provider_dispatch_occurred")
        value.update(projected)
        return value

    @staticmethod
    def _project_f3_operational_block(
        value: dict[str, Any], task: ExecutionTask, facts: DispatchFacts
    ) -> None:
        """Project the legacy contract-v3 dispatch block of an F3 plan truthfully.

        No F3 writer updates ``plan.operational.dispatch``; the stored block
        stays untouched and only this public copy is derived from the shared
        facts (HAMCP-181 S16).  ``operational.verification`` keeps its stored
        value: ``authoritative_verification_field`` already names the
        execution-task verification summary (RC6).
        """

        operational = value.get("operational")
        if not isinstance(operational, dict):
            return
        dispatch = dict(operational.get("dispatch") or {})
        dispatch.update(
            {
                "dispatched": facts.provider_dispatch_occurred,
                "attempt_count": len(task.provider_attempts),
                "provider_response_received": facts.dispatch_phase in SENT_PHASES,
                "projection_source": "f3_dispatch_facts",
                "authoritative_dispatch_field": "execution_task",
                "dispatch_phase": facts.dispatch_phase,
                "attempt_counts_basis": facts.attempt_counts_basis,
                "attempt_count_scope": "parent_sum_of_child_intents",
                "dispatched_at_basis": facts.dispatched_at_basis,
                "dispatched_at_scope": DISPATCHED_AT_SCOPE_PARENT,
                "dispatch_intent_recorded_at": facts.dispatch_intent_recorded_at,
                "provider_response_recorded_at": (
                    facts.provider_response_recorded_at
                ),
            }
        )
        operational["dispatch"] = dispatch

    def _public_task(
        self, task: ExecutionTask, *, include_events: bool = True
    ) -> dict[str, Any]:
        value = task.to_dict()
        events = list(value.pop("events", []))
        value["provider_attempt_count"] = len(task.provider_attempts)
        value["event_count"] = len(events)
        if include_events:
            value["lifecycle_events"] = events[-100:]
            value["events_truncated"] = len(events) > 100
        return value

    def _public_task_with_facts(
        self, task: ExecutionTask, facts: DispatchFacts
    ) -> dict[str, Any]:
        value = self._public_task(task)
        value.update(facts.public_fields())
        return dispatch_qualify_counters(value, facts)

    def get_execution_task(self, task_id: str) -> dict[str, Any]:
        task = self._load_task(task_id)
        if self.f3_runtime is not None:
            result = self.f3_runtime.decorate_task(task)
            resolution = self.f3_runtime.configuration_reverification.projection(task)
            if resolution is not None:
                result["review_resolution"] = resolution
            return result
        return self._public_task(task)

    async def reverify_configuration_task(
        self, *, task_id: str, expected_plan_hash: str, request_id: str
    ) -> dict[str, Any]:
        if self.f3_runtime is None:
            raise GovernanceError(ErrorCode.PROVIDER_UNAVAILABLE)
        return await self.f3_runtime.configuration_reverification.run(
            task_id=task_id, expected_plan_hash=expected_plan_hash, request_id=request_id,
        )

    def list_execution_tasks(
        self,
        *,
        state: str = "",
        terminal_outcome: str = "",
        plan_id: str = "",
        limit: int = 20,
        cursor: str = "",
        page_budget_chars: int | None = None,
    ) -> dict[str, Any]:
        if state:
            try:
                ExecutionTaskState(state)
            except ValueError as exc:
                raise GovernanceError(ErrorCode.INVALID_REQUEST) from exc
        # HAMCP-425 (PC-1): the cursor is checked before the read; the set
        # digest after it. page_budget_chars bounds the compact page (None:
        # no size bound, for in-process callers).
        codec = EXECUTION_TASK_CURSORS
        fingerprint = codec.fingerprint(
            {"state": state, "terminal_outcome": terminal_outcome, "plan_id": plan_id}
        )
        position = paging.open_cursor(codec, cursor, fingerprint)
        size = max(1, min(int(limit), 100))
        # HAMCP-738 D2: rows are selected and ordered from the task index and
        # only the page is read. A row that no longer reads (gone, or corrupt
        # and quarantined as list() would) leaves the index, and the
        # selection is made again; a cursor issued over the old set then
        # fails its set check, as after any other change between pages.
        for _ in range(size + 1):
            try:
                matched = self.task_repository.select_listed(
                    state=state, terminal_outcome=terminal_outcome,
                    plan_id=plan_id,
                )
            except ExecutionTaskStorageError as exc:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                ) from exc
            digest = paging.set_digest(
                codec, [entry.task_id for entry in matched]
            )
            offset = position.require_set(codec, digest, len(matched))
            try:
                page = [
                    self.task_repository.load_listed(entry)
                    for entry in matched[offset : offset + size]
                ]
            except ExecutionTaskStorageError as exc:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                ) from exc
            if None not in page:
                break
        else:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        summaries = []
        for task in page:
            # HAMCP-181 S6: the summary carries the same facts and counter
            # qualifiers as get_execution_task.
            facts = self._dispatch_facts(task)
            summary = self._public_task(task, include_events=False)
            summary.update(facts.public_fields())
            summaries.append(dispatch_qualify_counters(summary, facts))
        return paging.fill_page(
            summaries,
            codec=codec,
            query=fingerprint,
            digest=digest,
            offset=offset,
            total=len(matched),
            row_key="tasks",
            identity="task_id",
            budget=page_budget_chars,
            legacy_truncated=False,
        )

    async def cancel_execution_task(
        self, task_id: str
    ) -> dict[str, Any]:
        task = self._load_task(task_id)
        plan_lock = self._plan_locks.setdefault(
            task.plan_id, asyncio.Lock()
        )
        async with plan_lock:
            task = self._load_task(task_id)
            if (
                self.f3_runtime is not None
                and task.legacy_projection.get("execution_authority")
                == "f3_child_sequence"
            ):
                return await self.f3_runtime.cancel(task)
            if self._task_is_dispatched(task) or task.state not in {
                ExecutionTaskState.CREATED,
                ExecutionTaskState.PREFLIGHT,
            }:
                self._record_task_event(
                    task,
                    "task_cancellation_rejected",
                    result_status="rejected",
                    error_code=(
                        ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH.value
                    ),
                )
                facts = self._dispatch_facts(task)
                raise GovernanceError(
                    ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH,
                    self.cancel_refusal_message(facts),
                    details={
                        "task_id": task.task_id,
                        "task_state": task.state.value,
                        **facts.public_fields(),
                    },
                )
            self._record_task_event(
                task,
                "task_cancelled_pre_dispatch",
                new_state=ExecutionTaskState.CANCELLED_PRE_DISPATCH,
                changes={
                    "completed_at": self._timestamp(),
                    "terminal_outcome": "cancelled_pre_dispatch",
                    "legacy_projection": {
                        **task.legacy_projection,
                        "task_state": "cancelled_pre_dispatch",
                    },
                },
            )
            return {
                "status": "cancelled_pre_dispatch",
                "provider_dispatch_occurred": False,
                "approval_consumed": self._task_approval_consumed(task),
                "task": self._public_task(task),
            }

    def _save(self, plan: ChangePlan) -> None:
        """Persist through the repository's plan-content chokepoint.

        HAMCP-191 A: ``ChangePlanRepository.save`` strict-sanitizes all new
        content and applies the D11 stored-plan check; a refused creation is
        a validation failure, a refused update a storage failure. Neither
        echoes content.
        """

        plan.updated_at = self._timestamp()
        try:
            self.repository.save(plan)
            self._update_projection_failure_index(plan)
        except PlanContentRefused as exc:
            if exc.creation:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={"reason": "plan_contains_prohibited_sensitive_data"},
                ) from None
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                details={"reason": "unsafe_persisted_configuration_plan"},
            ) from None
        except ChangePlanStorageError as exc:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc

    def _require_strict_new_plan(self, plan: ChangePlan) -> None:
        """HAMCP-191 H1: a new operational plan passes the strict sanitizer.

        The save-time gate is the tolerant D11 stored-plan re-scan, so it
        cannot be the creation gate. Every operational family (backup,
        helper state, reload and restarts) checks its complete new record
        here, before any supersession, persistence or response, so Home
        Assistant text such as a version, location name or dependency
        profile cannot reach the store wrapped or marker-like.

        HAMCP-779: the automation and configuration plans pass it too. It
        judges the complete record, so it also covers what the sites let
        through that judge as the release that stored a plan (called
        scripts, projections, dependency evidence). The refusal names the
        reason and the resource, never the text.
        """

        operations: Any = None
        try:
            record = plan.to_dict()
            operations = record.get("operations")
            errors = persistence_safety_errors(record, self.sensitive_values)
        except Exception:
            errors = ["unreadable"]
        if errors:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "reason": (
                        "plan_contains_text_like_a_redaction_marker"
                        if errors == [MARKER_LIKE_TEXT_ERROR]
                        else "plan_contains_prohibited_sensitive_data"
                    ),
                    **self._refused_resource(
                        operations or [{"target_id": plan.target_id}]
                    ),
                },
            )

    def _refused_resource(self, operations: Any) -> dict[str, Any]:
        """The identifiers of the operation a creation screen refuses: the
        only one, or the first with a find. ``_identifier_details`` leaves
        out an identifier that is itself such text."""

        rows = [item for item in operations if isinstance(item, dict)] if isinstance(operations, list) else []
        for row in rows if len(rows) > 1 else ():
            try:
                found = bool(persistence_safety_errors(row, self.sensitive_values))
            except Exception:
                found = True
            if found:
                rows = [row]
                break
        if len(rows) != 1:
            return {}
        return self._identifier_details(**{
            name: rows[0][key]
            for name, key in (("resource_id", "target_id"), ("operation_id", "operation_id"))
            if isinstance(rows[0].get(key), str)
        })

    def _creation_refusal(
        self, errors: list[str], message: str, **identifiers: Any
    ) -> dict[str, Any]:
        """Details of a refusal by a creation screen: ``message``, and the
        reason when text like a redaction marker is the only find."""

        if errors != [MARKER_LIKE_TEXT_ERROR]:
            return {"validation_errors": [message]}
        return {
            "reason": "plan_contains_text_like_a_redaction_marker",
            **identifiers,
            "validation_errors": [
                "The text looks like a redaction marker and cannot be persisted in a change plan."
            ],
        }

    def _require_v2_persisted_plan_safe(
        self, plan: ChangePlan, values: tuple[str, ...] | None = None
    ) -> None:
        """Reject any unsafe contract-v2 record without echoing its contents.

        Contract-v2 plans persist exact caller and Home Assistant material for
        later hash-bound execution. A redacted copy cannot retain that
        authority, so every loaded or newly saved v2 record fails closed when
        the shared detector finds secret-bearing or otherwise prohibited data.
        Contract-v1 behavior is intentionally unchanged.

        HAMCP-768 D1h: ``values`` is a captured context's values; omitted, the
        service's current ``sensitive_values``.
        """

        try:
            _require_safe_persisted_plan(
                plan, self.sensitive_values if values is None else values
            )
        except GovernanceError as exc:
            setattr(exc, UNSAFE_PERSISTED_PLAN_MARKER, True)
            raise

    def _project_plan_event_to_task(
        self,
        plan: ChangePlan,
        event: str,
        *,
        operation_step: ConfigurationOperation | None = None,
    ) -> None:
        """Project only irreversible/progress facts into the active F1 task."""

        task_id = self._active_task_ids_by_plan.get(plan.plan_id)
        if task_id is None:
            return
        task = self._load_task(task_id)
        if task.state in TERMINAL_TASK_STATES:
            return

        if event == "external_approval_consumed":
            self._record_task_event(
                task,
                "approval_consumed",
                changes={
                    "approval_reference": self._task_approval_reference(
                        plan
                    ),
                },
            )
            return

        dispatch_event = (
            (
                plan.contract_version
                == OPERATIONAL_PLAN_CONTRACT_VERSION
                and event.endswith("_dispatch_recorded")
            )
            or (
                plan.contract_version
                == CONFIGURATION_PLAN_CONTRACT_VERSION
                and event == "configuration_operation_started"
            )
            or (
                plan.contract_version
                < CONFIGURATION_PLAN_CONTRACT_VERSION
                and event == "change_apply_started"
            )
        )
        if dispatch_event:
            if task.approval_reference.get("approval_state") != (
                ApprovalState.CONSUMED.value
            ):
                self._record_task_event(
                    task,
                    "approval_consumed",
                    changes={
                        "approval_reference": (
                            self._task_approval_reference(plan)
                        ),
                    },
                )
            attempted_at = self._timestamp()
            provider = "engineering_configuration_provider"
            if (
                plan.contract_version
                == OPERATIONAL_PLAN_CONTRACT_VERSION
                and plan.operational is not None
            ):
                attempted_at = str(
                    plan.operational.dispatch.get("attempted_at")
                    or attempted_at
                )
                provider = plan.operational.provider
            elif plan.contract_version < CONFIGURATION_PLAN_CONTRACT_VERSION:
                attempted_at = (
                    plan.approval.consumed_at or attempted_at
                )
                provider = "direct_home_assistant_automation"
            parsed = parse_task_timestamp(attempted_at)
            attempts = list(task.provider_attempts)
            attempts.append(
                {
                    "attempt": len(attempts) + 1,
                    "attempted_at": attempted_at,
                    "provider": provider,
                    "operation_id": (
                        operation_step.operation_id
                        if operation_step is not None
                        else None
                    ),
                    "response_received": False,
                }
            )
            first_dispatch = task.dispatched_at is None
            deadline = task.maximum_post_dispatch_deadline
            if first_dispatch:
                deadline = (
                    parsed + EXECUTION_TASK_POST_DISPATCH_DEADLINE
                ).isoformat()
            self._record_task_event(
                task,
                "dispatch_attempted",
                new_state=(
                    ExecutionTaskState.DISPATCHING
                    if first_dispatch
                    else None
                ),
                changes={
                    "started_at": task.started_at or attempted_at,
                    "dispatched_at": task.dispatched_at or attempted_at,
                    "maximum_post_dispatch_deadline": deadline,
                    "provider_attempts": attempts,
                    "legacy_projection": {
                        **task.legacy_projection,
                        "plan_status": plan.status.value,
                        "execution_outcome": plan.execution_outcome,
                    },
                },
            )
            return

        if event.endswith(("_provider_completed", "_provider_failed")):
            response_received = False
            response_recorded_at: str | None = None
            if (
                plan.contract_version
                == CONFIGURATION_PLAN_CONTRACT_VERSION
                and operation_step is not None
                and isinstance(operation_step.execution_receipt, dict)
            ):
                response_received = (
                    operation_step.execution_receipt.get(
                        "provider_response_received"
                    )
                    is True
                )
                recorded = operation_step.execution_receipt.get(
                    "provider_response_recorded_at"
                )
                if isinstance(recorded, str):
                    response_recorded_at = recorded
            elif (
                plan.contract_version
                < CONFIGURATION_PLAN_CONTRACT_VERSION
                and event in AUTOMATION_PROVIDER_RESPONSE_EVENTS
                and plan.events
                and plan.events[-1].event == event
            ):
                # A contract-v1 automation provider event is emitted only
                # after the REST transport returned a response (including an
                # empty successful body) or exposed a bounded received-error
                # marker. The persisted event timestamp is the durable receipt
                # time; readback never manufactures this evidence.
                response_received = True
                response_recorded_at = plan.events[-1].timestamp
            elif plan.operational is not None:
                response_received = bool(
                    plan.operational.dispatch.get(
                        "provider_response_received"
                    )
                )
                recorded = plan.operational.dispatch.get(
                    "provider_response_at"
                )
                if isinstance(recorded, str):
                    response_recorded_at = recorded
            if not response_received:
                self._record_task_event(
                    task,
                    "verification_evidence_updated",
                    new_state=(
                        ExecutionTaskState.OBSERVING
                        if task.state == ExecutionTaskState.DISPATCHING
                        else None
                    ),
                    changes={
                        "verification_summary": {
                            **task.verification_summary,
                            "status": "pending",
                            "provider_response_received": False,
                        },
                    },
                    result_status="partial",
                )
                return
            attempts = list(task.provider_attempts)
            if attempts:
                attempts[-1] = {
                    **attempts[-1],
                    "response_received": True,
                    "response_recorded_at": str(
                        response_recorded_at or self._timestamp()
                    ),
                }
            self._record_task_event(
                task,
                "provider_response_recorded",
                new_state=(
                    ExecutionTaskState.OBSERVING
                    if task.state == ExecutionTaskState.DISPATCHING
                    else None
                ),
                changes={
                    "provider_attempts": attempts,
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "pending",
                        "provider_response_received": True,
                    },
                },
                result_status=(
                    "failure"
                    if event.endswith("_provider_failed")
                    else "success"
                ),
            )
            return

        if event.endswith("_dispatch_indeterminate"):
            # A lost provider response is dispatch evidence, not a response.
            # Preserve the original attempt unchanged and move into
            # readback-only observation without manufacturing response timing.
            self._record_task_event(
                task,
                "verification_evidence_updated",
                new_state=(
                    ExecutionTaskState.OBSERVING
                    if task.state == ExecutionTaskState.DISPATCHING
                    else None
                ),
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "pending",
                        "provider_response_received": False,
                    },
                },
                result_status="partial",
            )
            return

        if event.endswith("_verification_started") and task.state in {
            ExecutionTaskState.DISPATCHING,
            ExecutionTaskState.OBSERVING,
        }:
            self._record_task_event(
                task,
                "verification_started",
                new_state=ExecutionTaskState.VERIFYING,
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "verifying",
                    },
                },
            )

    def _record(
        self,
        plan: ChangePlan,
        event: str,
        result_status: str,
        *,
        error_code: str | None = None,
        duration_ms: float | None = None,
        approval_principal: str | None = None,
        approval_action: str | None = None,
        operation_step: ConfigurationOperation | None = None,
        failure_category: str | None = None,
        failure_stage: str | None = None,
    ) -> None:
        request_id = current_request_id()
        caller_id = current_caller_id()
        plan.events.append(
            ChangeEvent(
                event=event,
                timestamp=self._timestamp(),
                request_id=request_id,
                caller_id=caller_id,
                result_status=result_status,
                error_code=error_code,
                duration_ms=duration_ms,
                operation_id=(
                    operation_step.operation_id if operation_step else None
                ),
                operation_order=operation_step.order if operation_step else None,
                resource_type=(
                    operation_step.resource_type if operation_step else None
                ),
                resource_id=operation_step.target_id if operation_step else None,
            )
        )
        safe = {
            "event": event,
            "request_id": request_id,
            "plan_id": plan.plan_id,
            "target_type": (
                operation_step.resource_type if operation_step else plan.target_type
            ),
            "target_id": (
                operation_step.target_id if operation_step else plan.target_id
            ),
            "operation": (
                f"{operation_step.action}_{operation_step.resource_type}"
                if operation_step
                else plan.operation.value
            ),
            "operation_id": (
                operation_step.operation_id if operation_step else None
            ),
            "operation_order": operation_step.order if operation_step else None,
            "risk_level": (
                operation_step.risk.level.value
                if operation_step
                else plan.risk.level.value
            ),
            "result_status": result_status,
            "error_code": error_code,
            "duration_ms": duration_ms,
            "caller_id": caller_id,
            "approval_state": plan.approval.state.value,
            "approval_authority_version": plan.approval.authority_version,
            "approval_kind": plan.approval.approval_kind,
            "approval_action": approval_action,
            "approval_channel": plan.approval.channel,
            "challenge_id": plan.approval.challenge_id,
            "approval_principal_present": bool(approval_principal),
            "approval_bundle_state": self._approval_bundle_state(plan),
            "same_principal_requirement": (
                second_action_kind(plan.policy_decision) is not None
            ),
            "same_principal_confirmed": (
                plan.approval.same_principal_confirmed
            ),
        }
        if plan.policy_decision is not None:
            safe.update(
                {
                    "policy_class": (
                        plan.policy_decision.policy_class.value
                    ),
                    "risk_delta": plan.policy_decision.risk_delta.value,
                    "physical_consequence": (
                        plan.policy_decision.physical_consequence.value
                    ),
                    "policy_version": (
                        plan.policy_decision.policy_version
                    ),
                    "policy_decision_hash": (
                        plan.policy_decision.policy_decision_hash
                    ),
                }
            )
        if operation_step is None:
            # Contract-v1 audit records predate ordered-operation metadata.
            # Preserve their exact event shape.
            safe.pop("operation_id", None)
            safe.pop("operation_order", None)
        if (
            plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
            and plan.operational is not None
        ):
            safe.update(
                {
                    "plan_family": plan.plan_family,
                    "provider": plan.operational.provider,
                    "provider_dispatch_occurred": bool(
                        plan.operational.dispatch.get("dispatched")
                    ),
                    "provider_operation_id": (
                        plan.operational.dispatch.get(
                            "provider_operation_id"
                        )
                    ),
                    "fallback_occurred": False,
                    "fallback": "none",
                    "rollback_available": False,
                }
            )
            f3_facts = self._f3_plan_dispatch_facts(plan)
            if f3_facts is not None:
                # HAMCP-181 S16: F3 never writes the legacy block, so an
                # F3-backed plan audit derives from the shared facts.
                safe["provider_dispatch_occurred"] = (
                    f3_facts.provider_dispatch_occurred
                )
                safe["dispatch_phase"] = f3_facts.dispatch_phase
            if failure_category is not None:
                safe["failure_category"] = failure_category
            if failure_stage is not None:
                safe["failure_stage"] = failure_stage
        # Persist the event and lifecycle state before emitting a success audit.
        # If storage fails, the caller returns change_plan_storage_error and no
        # misleading success record is produced.
        self._save(plan)
        self._project_plan_event_to_task(
            plan,
            event,
            operation_step=operation_step,
        )
        if self.audit:
            self.audit.write(safe)
        log_event(
            self.logger,
            logging.INFO if result_status == "success" else logging.WARNING,
            event,
            (
                "Governed operational-administration lifecycle event."
                if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
                else "Governed configuration-plan lifecycle event."
                if plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION
                else "Governed automation change lifecycle event."
            ),
            context=safe,
        )
        if self.approval_notifications is not None:
            self.approval_notifications.observe(
                plan,
                event,
                request_id=request_id,
                approval_action=approval_action,
            )

    def _plan_expiration_applies(self, plan: ChangePlan) -> bool:
        """Return whether the current clock makes a plan effectively expired."""

        if is_terminal_plan(plan):
            return False
        if (
            plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
            and plan.status
            in {PlanStatus.APPLYING, PlanStatus.VERIFICATION_REQUIRED}
            and plan.operational is not None
            and plan.operational.dispatch.get("attempt_count") == 1
        ):
            # Expiration limits authority to dispatch. Once exact-once
            # dispatch evidence exists, read-only verification must remain
            # available indefinitely and must never reopen write authority.
            return False
        return self.now() >= datetime.fromisoformat(plan.expires_at)

    @staticmethod
    def _apply_plan_expiration_state(plan: ChangePlan) -> None:
        plan.status = PlanStatus.EXPIRED
        plan.approval.state = ApprovalState.INVALIDATED
        plan.approval.bundle_state = "invalidated"
        plan.approval.csrf_digest = None
        if plan.approval.elevated_risk_acknowledgement is not None:
            plan.approval.elevated_risk_acknowledgement.state = (
                ApprovalState.INVALIDATED
            )
            plan.approval.elevated_risk_acknowledgement.csrf_digest = None

    def _expire_if_needed(
        self,
        plan: ChangePlan,
        *,
        before_persist: Callable[[], None] | None = None,
    ) -> bool:
        # A terminal plan has already completed its lifecycle transition.  In
        # particular, an expired plan must never be "expired" again merely
        # because a read surface inspects it.
        if not self._plan_expiration_applies(plan):
            return False
        if before_persist is not None:
            before_persist()
        self._apply_plan_expiration_state(plan)
        if plan.approval.challenge_id:
            self._record(
                plan,
                "external_approval_invalidated",
                "rejected",
                error_code=ErrorCode.CHANGE_PLAN_EXPIRED.value,
            )
        self._record(
            plan,
            "change_plan_expired",
            "rejected",
            error_code=ErrorCode.CHANGE_PLAN_EXPIRED.value,
        )
        return True

    def _challenge_has_expired(self, plan: ChangePlan) -> bool:
        """Return the effective clock state for an external-pending challenge."""

        action, _challenge_id, _requested_at, expires_at = (
            self._active_challenge_projection(plan)
        )
        pending = (
            plan.approval.state == ApprovalState.EXTERNAL_PENDING
            if action == ApprovalActionKind.PLAN_APPROVAL.value
            else bool(
                plan.approval.elevated_risk_acknowledgement
                and plan.approval.elevated_risk_acknowledgement.state
                == ApprovalState.EXTERNAL_PENDING
            )
        )
        if not pending:
            return False
        try:
            return not expires_at or self.now() >= datetime.fromisoformat(
                expires_at
            )
        except (TypeError, ValueError):
            return True

    @staticmethod
    def _terminal_challenge_requires_invalidation(plan: ChangePlan) -> bool:
        return bool(
            is_terminal_plan(plan)
            and (
                plan.approval.state == ApprovalState.EXTERNAL_PENDING
                or bool(
                    plan.approval.elevated_risk_acknowledgement
                    and plan.approval.elevated_risk_acknowledgement.state
                    == ApprovalState.EXTERNAL_PENDING
                )
            )
        )

    @staticmethod
    def _apply_terminal_challenge_invalidation_state(
        plan: ChangePlan,
    ) -> None:
        plan.approval.state = ApprovalState.INVALIDATED
        plan.approval.bundle_state = "invalidated"
        plan.approval.csrf_digest = None
        if plan.approval.elevated_risk_acknowledgement is not None:
            plan.approval.elevated_risk_acknowledgement.state = (
                ApprovalState.INVALIDATED
            )
            plan.approval.elevated_risk_acknowledgement.csrf_digest = (
                None
            )

    def _invalidate_terminal_challenge_if_needed(
        self,
        plan: ChangePlan,
        *,
        before_persist: Callable[[], None] | None = None,
    ) -> bool:
        """Reconcile an impossible persisted pending challenge on a terminal plan."""

        if not self._terminal_challenge_requires_invalidation(plan):
            return False
        if before_persist is not None:
            before_persist()
        self._apply_terminal_challenge_invalidation_state(plan)
        self._record(
            plan,
            "external_approval_invalidated",
            "rejected",
            error_code=(
                ErrorCode.CHANGE_PLAN_EXPIRED.value
                if plan.status == PlanStatus.EXPIRED
                else ErrorCode.EXTERNAL_APPROVAL_INVALID.value
            ),
        )
        return True

    def _resolve_lifecycle(
        self,
        plan: ChangePlan,
        *,
        before_persist: Callable[[], None] | None = None,
    ) -> tuple[bool, bool]:
        """Persist each effective plan or challenge expiry transition once.

        Every read and enforcement surface uses this resolver so an expired
        challenge cannot remain actionable until a later apply attempt.

        HAMCP-768 D1h: ``before_persist``, when given, runs once inside each
        transition helper after it decides the transition is due and before
        the plan is changed or anything is recorded. If it raises, nothing
        is changed or recorded.
        """

        plan_expired = self._expire_if_needed(
            plan, before_persist=before_persist
        )
        if self._invalidate_terminal_challenge_if_needed(
            plan, before_persist=before_persist
        ):
            return plan_expired, False
        challenge_expired = self._expire_challenge_if_needed(
            plan, before_persist=before_persist
        )
        return plan_expired, challenge_expired

    def _capture_validation_context(self) -> ValidationContext:
        """HAMCP-768 D1h: the only constructor of a ``ValidationContext``."""

        values = self.sensitive_values
        path_generation = secret_paths.generation()
        # The detector's known-secret union reads the set too (HAMCP-726).
        set_generation = secret_set.generation()
        material = json.dumps(
            [
                SAFETY_VERDICT_DETECTOR_VERSION, list(values),
                path_generation, set_generation,
            ],
            separators=(",", ":"),
        ).encode("utf-8")
        return ValidationContext(
            values,
            path_generation,
            set_generation,
            hmac.new(
                self._safety_verdict_key, material, hashlib.sha256
            ).digest(),
        )

    def _context_current(self, ctx: ValidationContext | None) -> bool:
        """HAMCP-768 D1h: whether no input of ``ctx`` has moved.

        ``sensitive_values`` is a tuple of str bound only in ``__init__``, so
        identity is the whole values check.

        Synchronization model: reconfiguration (``secret_paths.configure``,
        ``secret_set.configure`` through ``configure_secret_set``, or a
        rebind of ``sensitive_values``) happens only on the event-loop
        thread, and never re-entrantly from inside a governance synchronous
        section. Within that model a check followed by its action with no
        ``await`` between them cannot be interleaved with a reconfiguration.
        Reconfiguration from another thread is unsupported: such a path
        would have to hold the consumer's critical section, and no lock
        exists for it.
        """

        return (
            ctx is not None
            and self.sensitive_values is ctx.values
            and secret_paths.generation() == ctx.path_generation
            and secret_set.generation() == ctx.set_generation
        )

    def _require_context(self, ctx: ValidationContext | None) -> None:
        if not self._context_current(ctx):
            raise ValidationContextSuperseded()

    def _before_lifecycle_write(
        self,
        plan: ChangePlan,
        ctx: ValidationContext,
        stamp_check: Callable[[], None] | None = None,
    ) -> None:
        """HAMCP-768 D1h: the fresh scan before a lifecycle transition write.

        The plan's health verdict is dropped; the context and the caller's
        record stamp are checked; the detector runs on the exact object about
        to be written; and the context is checked again, with nothing after
        it before the helper changes the plan.
        """

        self._safety_verdict_cache.pop(plan.plan_id, None)
        self._require_context(ctx)
        if stamp_check is not None:
            stamp_check()
        self._require_v2_persisted_plan_safe(plan, ctx.values)
        self._require_context(ctx)

    def _project_effective_lifecycle(self, plan: ChangePlan) -> ChangePlan:
        """Project clock-effective lifecycle truth without persistence."""

        projected = deepcopy(plan)
        if self._plan_expiration_applies(projected):
            self._apply_plan_expiration_state(projected)
        if self._terminal_challenge_requires_invalidation(projected):
            self._apply_terminal_challenge_invalidation_state(projected)
            return projected
        if self._challenge_has_expired(projected):
            self._apply_challenge_expiration_state(projected)
        return projected

    def _f3_plan_dispatch_facts(self, plan: ChangePlan) -> DispatchFacts | None:
        """Shared facts for an F3-backed plan, or ``None`` for legacy plans."""

        try:
            task = self.task_repository.get_for_plan(plan.plan_id)
        except ExecutionTaskStorageError:
            return None
        if (
            task is None
            or task.legacy_projection.get("execution_authority")
            != "f3_child_sequence"
        ):
            return None
        return self._dispatch_facts(task)

    def _handoff_plan_evidence(
        self, plan: ChangePlan, *, applied: bool
    ) -> tuple[bool, bool | None]:
        """(verified, may have sent) for one handoff row, one task read.

        HAMCP-745: ``verified`` is true only for an applied plan whose own
        record, or the record its kind writes instead, proves it.
        """

        loaded: list[tuple[ExecutionTask | None, bool]] = []

        def load() -> tuple[ExecutionTask | None, bool]:
            if not loaded:
                try:
                    task = self.task_repository.get_for_plan(plan.plan_id)
                    loaded.append((task, False))
                except ExecutionTaskStorageError:
                    loaded.append((None, True))
            return loaded[0]

        def f3_facts() -> DispatchFacts | None:
            task = load()[0]
            if (
                task is None
                or task.legacy_projection.get("execution_authority")
                != "f3_child_sequence"
            ):
                return None
            return self._dispatch_facts(task)

        status = plan.verification.status
        verified = applied and (
            status in {"passed", "verified"}
            or (
                status == "not_run"
                and self._verified_outside_plan_record(plan, *load())
            )
        )
        sent = self._dispatch_may_have_occurred(plan, f3_facts=f3_facts)
        # A task that could not be read is missing evidence, not proof of
        # "not sent".
        if sent is False and load()[1]:
            sent = None
        return verified, sent

    @staticmethod
    def _verified_outside_plan_record(
        plan: ChangePlan, task: ExecutionTask | None, unreadable: bool
    ) -> bool:
        """Verification stored somewhere other than ``plan.verification``."""

        if unreadable:
            return False
        if (
            task is not None
            and task.legacy_projection.get("execution_authority")
            == "f3_child_sequence"
        ):
            # F3 operational plans, and F3 records from before HAMCP-214.
            return (
                task.state == ExecutionTaskState.SUCCEEDED_VERIFIED
                and (task.verification_summary or {}).get("status")
                == "verified"
            )
        if plan.operational is not None:
            return plan.operational.verification.status == "verified"
        # Legacy configuration plans verify each operation.
        return (
            plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION
            and bool(plan.operations)
            and plan.configuration_check_status == "valid"
            and all(
                item.execution_status == StepExecutionStatus.APPLIED_VERIFIED
                and item.verification.status in {"passed", "verified"}
                for item in plan.operations
            )
        )

    def _dispatch_may_have_occurred(
        self,
        plan: ChangePlan,
        *,
        f3_facts: Callable[[], DispatchFacts | None] | None = None,
    ) -> bool | None:
        """HAMCP-870: may this plan have sent a change to Home Assistant?

        ``False`` only when stored evidence proves nothing was sent: every
        send path consumes the approval first. Missing or unrecognized
        evidence is ``None`` (unknown), never ``False``. Read-only.
        """

        if plan.rollback.status in _ROLLBACK_SEND_STATES:
            return True
        events = {item.event for item in plan.events}
        acknowledgement = plan.approval.elevated_risk_acknowledgement
        consumed = bool(
            plan.approval.consumed_at
            or getattr(acknowledgement, "consumed_at", None)
            or getattr(plan.approval, "state", None) == ApprovalState.CONSUMED
            or getattr(plan.approval, "bundle_state", None) == "consumed"
            or "external_approval_consumed" in events
        )
        marked = bool(
            plan.applied_at
            or plan.status in _SENT_PLAN_STATUSES
            or any(
                event in _SEND_EVENTS or event.endswith("_dispatch_recorded")
                for event in events
            )
        )
        attempted = self._operational_intent_is_durable(plan)
        receipts = (
            [item.execution_receipt or {} for item in plan.operations]
            if plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION
            else []
        )
        writes = [item.get("write_attempted") for item in receipts]
        # A write Home Assistant answered was sent, even when a rejection
        # records it as not attempted.
        written = any(item is True for item in writes) or any(
            item.get("provider_response_received") is True
            or item.get("write_result") == "provider_rejected"
            for item in receipts
        )
        evidence = bool(consumed or marked or attempted or written)
        if not evidence and f3_facts is None:
            return False
        # F3 never writes the legacy blocks, so its task facts decide.
        facts = (
            self._f3_plan_dispatch_facts(plan)
            if f3_facts is None
            else f3_facts()
        )
        if facts is not None:
            if facts.dispatch_phase in NOT_SENT_PHASES:
                return False
            if (
                facts.dispatch_phase in SENT_PHASES
                or facts.dispatch_phase == PHASE_SEND_UNCERTAIN
            ):
                return True
            return None
        if not evidence:
            return False
        if attempted or written:
            return True
        if writes and all(item is False for item in writes):
            return False
        return True if marked else None

    def _public(
        self,
        plan: ChangePlan,
        *,
        include_configs: bool = True,
        dispatch_facts: DispatchFacts | None = None,
    ) -> dict[str, Any]:
        return _run_steps(
            self._public_steps(
                plan,
                include_configs=include_configs,
                dispatch_facts=dispatch_facts,
            )
        )

    def _public_steps(
        self,
        plan: ChangePlan,
        *,
        include_configs: bool = True,
        dispatch_facts: DispatchFacts | None = None,
    ) -> Generator[None, None, dict[str, Any]]:
        """The public view of ``plan``, in two steps.

        HAMCP-738 D1a: the one yield follows the full stored-record check,
        about half the view's cost. The plan list lets the loop run there and
        re-checks the record's fence before the rest; ``_public`` runs both
        steps in one call.
        """

        self._require_v2_persisted_plan_safe(plan)
        yield
        value = plan.to_dict()
        prohibited = self._is_effectively_prohibited_plan(plan)
        if prohibited:
            # Authority-v3 persists the legacy pre-approval enum values to
            # preserve the closed task/plan schema. Public projections must
            # nevertheless describe the authoritative F2 terminal lifecycle,
            # not an approval action that can never exist.
            value["status"] = "prohibited"
        # CSRF material is private to the Ingress authority and must never be
        # returned through MCP plan reads or summaries.
        if isinstance(value.get("approval"), dict):
            if prohibited:
                value["approval"]["state"] = "prohibited"
            value["approval"].pop("csrf_digest", None)
            value["approval"].pop("csrf_issued_at", None)
            value["approval"].pop("approver_principal", None)
            acknowledgement = value["approval"].get(
                "elevated_risk_acknowledgement"
            )
            if isinstance(acknowledgement, dict):
                acknowledgement.pop("csrf_digest", None)
                acknowledgement.pop("csrf_issued_at", None)
                acknowledgement.pop("approver_principal", None)
            separation = principal_separation_status(plan.approval)
            value["approval"]["principal_separation_status"] = separation
            value["approval"]["principal_separation_enforced"] = separation[
                "enforced"
            ]
        approval_lifecycle = self._approval_lifecycle(plan)
        value["approval_lifecycle"] = approval_lifecycle
        value["approval_bundle_state"] = self._effective_approval_bundle_state(
            plan
        )
        value["approval_effect"] = self._approval_effect(plan)
        value["dispatch_may_have_occurred"] = None  # set from the task below
        value["status_is_legacy"] = not prohibited
        value["authoritative_lifecycle_field"] = "approval_lifecycle"
        value["approval_actionable"] = self._approval_is_actionable(plan)
        value["approval_challenge_created"] = bool(plan.approval.challenge_id)
        replan_required = self._helper_dependency_replan_required(plan)
        value["helper_dependency_replan_required"] = replan_required
        policy_replan_required = self._policy_replan_required(plan)
        value["policy_replan_required"] = policy_replan_required
        value["next_required_operation"] = (
            "create_change_plan"
            if replan_required or policy_replan_required
            else "approve_change_plan"
            if approval_lifecycle == "approval_not_requested"
            and self._approval_is_actionable(plan)
            and (
                plan.policy_decision is None
                or plan.policy_decision.policy_class
                != ApprovalPolicyClass.PROHIBITED
            )
            else None
        )
        value["plan_hash"] = self.plan_hash(plan)
        value["apply_allowed"] = self._valid_external_approval(
            plan, "apply"
        )
        try:
            task = self.task_repository.get_for_plan(plan.plan_id)
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        facts = (
            None
            if task is None
            else dispatch_facts
            if dispatch_facts is not None
            else self._dispatch_facts(task)
        )
        # HAMCP-870: from the task just loaded, so a list page reads no
        # further task records.
        value["dispatch_may_have_occurred"] = self._dispatch_may_have_occurred(
            plan,
            f3_facts=lambda: (
                facts
                if task is not None
                and task.legacy_projection.get("execution_authority")
                == "f3_child_sequence"
                else None
            ),
        )
        value["execution_task"] = (
            self._task_plan_projection(task, facts=facts)
            if task is not None
            else {
                "record_kind": "legacy_plan",
                "task_id": None,
                "task_state": None,
                "terminal_outcome": None,
                "provider_dispatch_occurred": False,
            }
        )
        # Contract-v2 callers receive ordered operation metadata, execution
        # receipts, and verification state, but never raw or normalized
        # configuration/snapshot bodies. Contract-v1 output remains unchanged
        # unless its existing summary-only option is explicitly requested.
        if (
            plan.contract_version >= CONFIGURATION_PLAN_CONTRACT_VERSION
            or not include_configs
        ):
            value.pop("proposed_config", None)
            value.pop("current_config", None)
            value.pop("normalized_proposed_config", None)
            value.pop("normalized_current_config", None)
            value.pop("snapshot", None)
            value.pop("events", None)
            for operation in value.get("operations", []):
                if not isinstance(operation, dict):
                    continue
                operation.pop("proposed_config", None)
                operation.pop("current_config", None)
                operation.pop("normalized_proposed_config", None)
                operation.pop("normalized_current_config", None)
                operation.pop("snapshot", None)
        if plan.contract_version >= CONFIGURATION_PLAN_CONTRACT_VERSION:
            if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
                # Contract-v3 operational plans use the durable operational
                # verification record.  Removing the legacy configuration
                # field avoids a contradictory "not_run" next to a verified
                # restart, reload, or backup result.
                value.pop("verification", None)
                value["authoritative_verification_field"] = (
                    "operational.verification"
                )
                value["generic_configuration_verification_applicable"] = (
                    False
                )
            if "verification_summary" in value["execution_task"]:
                value["authoritative_verification_field"] = (
                    "execution_task.verification_summary"
                )
            if (
                plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
                and task is not None
                and facts is not None
                and task.legacy_projection.get("execution_authority")
                == "f3_child_sequence"
            ):
                self._project_f3_operational_block(value, task, facts)
            # Stored-plan re-scan: D11 exception (HAMCP-207).
            sanitized = rescan_stored_plan(
                value,
                known_secrets=self.sensitive_values,
            )
            if (
                sanitized.failed_closed
                or sanitized.redaction_applied
                or not isinstance(sanitized.value, dict)
            ):
                record_marker_collision_refusal(sanitized)
                raise GovernanceError(
                    ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                    details={
                        "reason": "unsafe_persisted_configuration_plan",
                    },
                )
            return sanitized.value
        return value

    def _effective_approval_bundle_state(self, plan: ChangePlan) -> str:
        return (
            "prohibited"
            if self._is_effectively_prohibited_plan(plan)
            else self._approval_bundle_state(plan)
        )

    def _approval_effect(self, plan: ChangePlan) -> dict[str, Any] | None:
        """Say whether a fully approved record still authorizes dispatch.

        HAMCP-574. Computed at read time from the approval check for the
        stored approval kind: the check apply runs for an apply approval, the
        check rollback runs for a rollback approval (R1-574-01). The stored
        bundle state and the record are never rewritten. The last
        apply refusal since the latest grant is named so an apply that
        stopped before dispatch is visible. Null for every other bundle state.

        HAMCP-740: a plan status that rules out dispatch is the reason, ahead
        of anything about the approval itself (such as its expiry).
        """

        if self._effective_approval_bundle_state(plan) != "fully_approved":
            return None
        kind = plan.approval.approval_kind
        dispatchable_status = (
            PlanStatus.APPROVED
            if kind == "apply"
            else PlanStatus.ROLLBACK_PENDING
        )
        if plan.status != dispatchable_status:
            reason = f"plan_status_{plan.status.value}"
        else:
            error = self._approval_requirement_error(plan, kind)
            reason = None if error is None else error.value
        last_refusal = None
        for event in reversed(plan.events):
            if event.event == "external_approval_granted":
                break
            if event.event == "change_apply_rejected":
                last_refusal = (
                    event.error_code
                    if event.error_code in KNOWN_ERROR_CODE_VALUES
                    else "unrecognized"
                )
                break
        return {
            "effect": (
                "dispatch_authorized"
                if reason is None
                else "approved_not_dispatchable"
            ),
            "reason": reason,
            "last_apply_refusal": last_refusal,
        }

    def _approval_lifecycle(self, plan: ChangePlan) -> str:
        bundle_state = self._effective_approval_bundle_state(plan)
        if bundle_state in SECOND_ACTION_PENDING_STATES.values():
            return bundle_state
        if bundle_state == "fully_approved":
            return "approved"
        if bundle_state == "prohibited":
            return "prohibited"
        return {
            ApprovalState.REQUIRED: "approval_not_requested",
            ApprovalState.EXTERNAL_PENDING: "approval_pending_external",
            ApprovalState.APPROVED: "approved",
            ApprovalState.CONSUMED: "approval_consumed",
            ApprovalState.REJECTED: "approval_rejected",
            ApprovalState.EXPIRED: "approval_expired",
            ApprovalState.INVALIDATED: "approval_invalidated",
        }[plan.approval.state]

    def _effective_plan_status(self, plan: ChangePlan) -> str:
        return (
            "prohibited"
            if self._is_effectively_prohibited_plan(plan)
            else plan.status.value
        )

    def _approval_is_actionable(self, plan: ChangePlan) -> bool:
        """Project actionability without upgrading legacy authority records."""

        if not self._helper_dependency_plan_is_actionable(plan):
            return False

        decision = plan.policy_decision
        if decision is None:
            return bool(
                plan.status
                in {
                    PlanStatus.AWAITING_APPROVAL,
                    PlanStatus.ROLLBACK_PENDING,
                }
                and plan.approval.state
                in {
                    ApprovalState.REQUIRED,
                    ApprovalState.EXTERNAL_PENDING,
                }
            )
        if (
            decision.policy_version != POLICY_VERSION
            or
            self._is_effectively_prohibited_plan(plan)
            or not decision.required_acknowledgements
        ):
            return False
        return bool(
            plan.status
            in {
                PlanStatus.AWAITING_APPROVAL,
                PlanStatus.ROLLBACK_PENDING,
            }
            and self._approval_lifecycle(plan)
            in {
                "approval_not_requested",
                "approval_pending_external",
                *SECOND_ACTION_PENDING_STATES.values(),
            }
        )

    @staticmethod
    def _operational_intent_is_durable(plan: ChangePlan) -> bool:
        """Return whether an irreversible dispatch intent was already recorded.

        Post-intent records keep readback-first recovery: the operation may
        already have reached Home Assistant, so the record must stay
        reconcilable and must never be redispatched.
        """

        operational = plan.operational
        if operational is None:
            return False
        dispatch = (
            operational.dispatch
            if isinstance(operational.dispatch, dict)
            else {}
        )
        attempts = dispatch.get("attempt_count")
        return bool(
            dispatch.get("dispatched") is True
            or (
                isinstance(attempts, int)
                and not isinstance(attempts, bool)
                and attempts >= 1
            )
            or getattr(operational.verification, "attempt_count", 0) > 0
        )

    @staticmethod
    def _helper_dependency_binding(plan: ChangePlan) -> dict[str, Any] | None:
        """Return the persisted helper dependency binding, if any."""

        operational = plan.operational
        baseline = (
            operational.baseline
            if operational is not None
            and isinstance(operational.baseline, dict)
            else {}
        )
        binding = baseline.get("dependency_risk")
        return binding if isinstance(binding, dict) else None

    @staticmethod
    def _helper_dependency_plan_is_actionable(plan: ChangePlan) -> bool:
        """Require current bounded evidence before a helper challenge exists."""

        if plan.operation == ChangeOperation.SET_INPUT_BOOLEAN_STATE:
            execution_models = HELPER_DEPENDENCY_RISK_EXECUTION_MODELS
        elif plan.operation == ChangeOperation.SET_INPUT_SELECT_OPTION:
            execution_models = INPUT_SELECT_DEPENDENCY_EXECUTION_MODELS
        else:
            return True
        binding = ChangeGovernanceService._helper_dependency_binding(plan)
        return bool(
            binding is not None
            # Execution authority, not compatibility.  A binding from a
            # superseded model stays readable and recoverable but can never
            # authorize approval or dispatch.
            and binding.get("model") in execution_models
            and binding.get("execution_contract_complete") is True
            and binding.get("execution_block_reason_codes") == []
            and binding.get("execution_eligible") is True
            and plan.risk.apply_allowed
        )

    @staticmethod
    def _helper_dependency_replan_required(plan: ChangePlan) -> bool:
        """Return whether only a replan can make this helper plan executable.

        A binding written by a superseded but still-compatible model asks a
        dependency question this build no longer answers the same way.  The
        plan must be replanned rather than approved, applied, or presented as
        directly executable.
        """

        if plan.operation == ChangeOperation.SET_INPUT_BOOLEAN_STATE:
            compatible_models = HELPER_DEPENDENCY_RISK_COMPATIBLE_MODELS
            execution_models = HELPER_DEPENDENCY_RISK_EXECUTION_MODELS
        elif plan.operation == ChangeOperation.SET_INPUT_SELECT_OPTION:
            # HAMCP-274: a v1 input_select binding used global relevance.
            compatible_models = INPUT_SELECT_DEPENDENCY_COMPATIBLE_MODELS
            execution_models = INPUT_SELECT_DEPENDENCY_EXECUTION_MODELS
        else:
            return False
        binding = ChangeGovernanceService._helper_dependency_binding(plan)
        if binding is None:
            return False
        model = binding.get("model")
        return bool(
            model in compatible_models
            and model not in execution_models
        )

    @staticmethod
    def _policy_replan_required(plan: ChangePlan) -> bool:
        decision = plan.policy_decision
        return bool(
            decision is not None
            and decision.policy_version != POLICY_VERSION
            and not is_terminal_plan(plan)
            and not ChangeGovernanceService._operational_intent_is_durable(
                plan
            )
        )

    def _summary(self, plan: ChangePlan) -> dict[str, Any]:
        """Return bounded plan inventory; get_change_plan is the detail path."""
        return _run_steps(self._summary_steps(plan))

    def _summary_steps(
        self, plan: ChangePlan
    ) -> Generator[None, None, dict[str, Any]]:
        """``_summary`` in the steps of ``_public_steps`` (HAMCP-738 D1a)."""
        value = {
            "plan_id": plan.plan_id,
            "plan_hash": self.plan_hash(plan),
            "plan_version": plan.plan_version,
            "title": plan.title,
            "status": self._effective_plan_status(plan),
            "approval_lifecycle": self._approval_lifecycle(plan),
            "approval_bundle_state": self._effective_approval_bundle_state(
                plan
            ),
            "approval_effect": self._approval_effect(plan),
            "status_is_legacy": not self._is_effectively_prohibited_plan(
                plan
            ),
            "authoritative_lifecycle_field": "approval_lifecycle",
            "approval_actionable": self._approval_is_actionable(plan),
            "approval_challenge_created": bool(plan.approval.challenge_id),
            "target": {"target_type": plan.target_type, "target_id": plan.target_id},
            "operation": plan.operation.value,
            "risk_level": plan.risk.level.value,
            "policy_class": (
                plan.policy_decision.policy_class.value
                if plan.policy_decision is not None
                else None
            ),
            "risk_delta": (
                plan.policy_decision.risk_delta.value
                if plan.policy_decision is not None
                else None
            ),
            "physical_consequence": (
                plan.policy_decision.physical_consequence.value
                if plan.policy_decision is not None
                else None
            ),
            "created_at": plan.created_at,
            "updated_at": plan.updated_at,
            "expires_at": plan.expires_at,
        }
        # HAMCP-626: the public view rescans the stored plan, so it is built
        # once per row and also feeds execution_task below.
        public = yield from self._public_steps(plan, include_configs=False)
        value["apply_allowed"] = bool(public["apply_allowed"])
        value["dispatch_may_have_occurred"] = public[
            "dispatch_may_have_occurred"
        ]
        if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
            value.update(
                {
                    "contract_version": plan.contract_version,
                    "plan_family": plan.plan_family,
                    "execution_outcome": plan.execution_outcome,
                    "rollback_available": False,
                }
            )
        elif plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION:
            value.update(
                {
                    "contract_version": plan.contract_version,
                    "operation_count": len(plan.operations),
                    "execution_outcome": plan.execution_outcome,
                    "configuration_check_status": plan.configuration_check_status,
                }
            )
        value["execution_task"] = public["execution_task"]
        return value

    @staticmethod
    def _resolved_resource_type(
        resource_type: str, helper_type: str | None
    ) -> str:
        if resource_type == "helper":
            if helper_type not in SUPPORTED_HELPER_TYPES:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            "helper_type must be one of: "
                            + ", ".join(sorted(SUPPORTED_HELPER_TYPES))
                        ]
                    },
                )
            return helper_type
        if helper_type:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "helper_type is permitted only for helper operations"
                    ]
                },
            )
        return resource_type

    @classmethod
    def _operation_target_key(
        cls, operation: ConfigurationOperation
    ) -> tuple[str, str]:
        return (
            cls._resolved_resource_type(
                operation.resource_type, operation.helper_type
            ),
            operation.target_id,
        )

    @classmethod
    def _plan_target_keys(cls, plan: ChangePlan) -> set[tuple[str, str]]:
        if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
            if plan.operation == ChangeOperation.CREATE_FULL_BACKUP:
                return {("operational_backup", "global")}
            return {
                (
                    f"operational_{plan.operation.value}",
                    plan.target_id,
                )
            }
        if plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION:
            return {cls._operation_target_key(item) for item in plan.operations}
        return {(plan.target_type, plan.target_id)}

    async def _read_configuration_resource(
        self, resource_type: str, resource_id: str
    ) -> dict[str, Any] | None:
        reader = getattr(self.gateway, "read", None)
        if callable(reader):
            return await reader(resource_type, resource_id)
        # Existing tests and contract-v1 deployments provide the original
        # automation-only fake gateway. Keep that compatibility path narrow.
        if resource_type == "automation":
            return await self.gateway.get(resource_id)
        raise GovernanceError(
            ErrorCode.CONFIGURATION_APPLY_FAILED,
            details={
                "resource_id": resource_id,
                "reason": "resource_provider_unavailable",
            },
        )

    async def _write_configuration_resource(
        self,
        action: str,
        resource_type: str,
        resource_id: str,
        config: dict[str, Any],
    ) -> Any:
        provider_config = configuration_write_config(
            resource_type, config
        )
        writer = getattr(self.gateway, "write", None)
        if callable(writer):
            if hasattr(self.gateway, "read"):
                return await writer(
                    action, resource_type, resource_id, provider_config
                )
            if resource_type == "automation":
                return await writer(resource_id, provider_config)
        raise GovernanceError(
            ErrorCode.CONFIGURATION_APPLY_FAILED,
            details={
                "resource_id": resource_id,
                "reason": "resource_provider_unavailable",
            },
        )

    async def _validate_all_configuration(self) -> Any:
        validator = getattr(self.gateway, "validate_all", None)
        if callable(validator):
            return await validator()
        return await self.gateway.validate()

    @staticmethod
    def _configuration_risk(
        operation_id: str,
        resource_type: str,
        action: str,
        diff: dict[str, Any],
        proposed: dict[str, Any],
        *,
        current: dict[str, Any] | None = None,
        normalized_current: dict[str, Any] | None = None,
        normalized_proposed: dict[str, Any] | None = None,
        called_scripts: dict[str, Any] | None = None,
    ) -> ChangeRiskAssessment:
        if resource_type == "helper":
            return ChangeRiskAssessment(
                level=RiskLevel.MEDIUM,
                reasons=[
                    "Creating or changing a helper can alter dependent Home Assistant behavior"
                ],
                apply_allowed=True,
                evidence=[
                    {
                        "field": operation_id,
                        "trigger": "helper_configuration_change",
                    }
                ],
                warnings=[],
            )

        def script_view(config: dict[str, Any] | None) -> dict[str, Any] | None:
            if not isinstance(config, dict):
                return config
            view = dict(config)
            if "sequence" in config and not any(
                key in config for key in ("action", "actions")
            ):
                view["action"] = config["sequence"]
            return view

        risk_config = proposed
        risk_current = current
        risk_diff = diff
        if resource_type == "script":
            risk_config = script_view(proposed)
            risk_current = script_view(current)
            risk_diff = dict(diff)
            changed_fields = [
                dict(item)
                for item in diff.get("changed_fields", [])
                if isinstance(item, dict)
            ]
            if any(item.get("field") == "sequence" for item in changed_fields):
                changed_fields.append(
                    {
                        "field": "actions",
                        "change_type": "modified",
                    }
                )
            risk_diff["changed_fields"] = changed_fields
        legacy_operation = (
            ChangeOperation.CREATE_AUTOMATION
            if action == "create"
            else ChangeOperation.UPDATE_AUTOMATION
        )
        comparison = compare_physical_effects(
            resource_type,
            action,
            normalized_current,
            normalized_proposed,
            called_scripts,
        )
        risk = classify_risk(
            legacy_operation,
            risk_diff,
            risk_config,
            current=risk_current,
            protected_effect_verdict=comparison.verdict,
        )
        if (
            resource_type in {"automation", "script"}
            and action in {"update", "create"}
            and not risk.apply_allowed
        ):
            # The risk classifier describes what the stored automation or
            # script may do. For a typed update or create, that consequence
            # does not make the exact configuration provider target or payload
            # ambiguous (HAMCP-213 script parity and OD-6(a)). Policy keeps
            # the high/safety evidence while F3, optimistic state, readback,
            # and verification remain mandatory.
            risk = ChangeRiskAssessment(
                level=risk.level,
                reasons=list(risk.reasons),
                apply_allowed=True,
                evidence=[dict(item) for item in risk.evidence],
                warnings=list(risk.warnings),
            )
        if resource_type == "script":
            # HAMCP-293: reasons now name calls such as automation.trigger;
            # rename the resource word only, never a dotted call name.
            risk.reasons = [
                re.sub(r"(?<!\.)\bautomation\b(?!\.)", "script", reason)
                for reason in risk.reasons
            ]
        return risk

    async def _capture_called_scripts(
        self, operations: list[ConfigurationOperation]
    ) -> None:
        """Capture the scripts each automation or script operation calls.

        HAMCP-213: a call to a script counts as that script's protected
        effects. The called scripts are read through the same governed
        configuration and entity-registry reads as the plan's own targets,
        normalized, and stored on the operation so the comparison stays pure
        and is bound by the plan hash. A script that this plan also changes
        is summarized over its current and proposed configurations. A script
        that cannot be read, is unknown, or carries prohibited data is
        recorded as unresolved (its configuration is never persisted); the
        comparison then requires the acknowledgement.
        """

        cache: dict[str, dict[str, Any]] = {}
        for operation in operations:
            snapshot = await self._called_script_snapshot(
                operation, operations, cache
            )
            if snapshot is None:
                continue
            operation.called_scripts = snapshot
            operation.risk = self._configuration_risk(
                operation.operation_id,
                operation.resource_type,
                operation.action,
                operation.dry_run_results,
                operation.proposed_config,
                current=operation.current_config,
                normalized_current=operation.normalized_current_config,
                normalized_proposed=operation.normalized_proposed_config,
                called_scripts=operation.called_scripts,
            )

    async def _called_script_snapshot(
        self,
        operation: ConfigurationOperation,
        operations: list[ConfigurationOperation],
        cache: dict[str, dict[str, Any]],
        *,
        dispatch_order: int | None = None,
    ) -> dict[str, Any] | None:
        """Build one operation's called-script snapshot from governed reads.

        Used at plan creation and, unchanged, at every dispatch to prove the
        snapshot is still current (HAMCP-213 review H5). ``cache`` holds the
        reads of one capture or one verification. Reads beyond
        ``MAX_CALLED_SCRIPTS`` mark the snapshot ``truncated``.

        A script changed by the same plan is summarized from the plan's own
        bodies: its proposed (post-plan) body and its current body, since a
        non-atomic plan can stop with a caller written and the callee not
        (batch 4 H5). At plan creation (``dispatch_order`` ``None``) it is
        not read. At dispatch, before the operation at ``dispatch_order`` is
        written, it is read live and must match its exact expected state at
        that point in the plan's order: the plan's proposed fingerprint when
        its own operation is ordered earlier (already written), otherwise its
        pre-plan fingerprint. Any other state makes the snapshot stale.
        """

        if operation.resource_type not in {"automation", "script"} or (
            operation.action not in {"create", "update"}
        ):
            return None
        in_plan = {
            item.target_id: item
            for item in operations
            if item.resource_type == "script"
        }
        scripts = cache.setdefault("scripts", {})
        entities = cache.setdefault("entities", {})

        async def read_script(key: str) -> dict[str, Any]:
            if key in scripts:
                return scripts[key]
            planned = in_plan.get(key)
            if planned is not None and dispatch_order is not None:
                # Batch 4 H5: observe, never substitute stored bodies.
                try:
                    live = await self._read_configuration_resource(
                        "script", key
                    )
                    current_matches = (
                        live is None
                        or resource_identity_matches("script", key, live)
                    ) and resource_fingerprint("script", live) == (
                        self._in_plan_callee_expected_fingerprint(
                            planned, dispatch_order
                        )
                    )
                except Exception:  # noqa: BLE001 - unobservable is stale
                    current_matches = False
                if not current_matches:
                    entry = {"stale": "called_script_in_plan_state_mismatch"}
                    scripts[key] = entry
                    return entry
            if planned is not None:
                configs = [
                    config
                    for config in (
                        planned.normalized_current_config,
                        planned.normalized_proposed_config,
                    )
                    if isinstance(config, dict)
                ]
                entry: dict[str, Any] = (
                    {"configs": configs}
                    if configs
                    else {"unresolved": "called_script_unreadable"}
                )
            else:
                try:
                    current = await self._read_configuration_resource(
                        "script", key
                    )
                    if current is None:
                        entry = {"unresolved": "called_script_unknown"}
                    elif (
                        not isinstance(current, dict)
                        or "use_blueprint" in current
                        # Also read before each dispatch, where it must
                        # give the answer the plan was made with.
                        or persistence_safety_errors(
                            current, self.sensitive_values, stored_record=True
                        )
                    ):
                        entry = {"unresolved": "called_script_unreadable"}
                    else:
                        normalized = normalize_resource_config("script", current)
                        entry = (
                            {"configs": [normalized]}
                            if isinstance(normalized, dict)
                            else {"unresolved": "called_script_unreadable"}
                        )
                except Exception:  # noqa: BLE001 - recorded as unresolved
                    entry = {"unresolved": "called_script_unreadable"}
            scripts[key] = entry
            return entry

        async def resolve_entity(entity_id: str) -> Any:
            if entity_id in entities:
                return entities[entity_id]
            try:
                entry = await self._read_configuration_resource(
                    ENTITY_METADATA_RESOURCE_TYPE, entity_id
                )
                unique_id = entry.get("unique_id") if isinstance(entry, dict) else None
                if entry is None:
                    value: Any = {"unresolved": "called_script_unknown"}
                elif (
                    entry.get("platform") == "script"
                    and script_storage_key(unique_id) is not None
                ):
                    value = unique_id
                else:
                    value = {"unresolved": "called_script_entity_unresolved"}
            except Exception:  # noqa: BLE001 - recorded as unresolved
                value = {"unresolved": "called_script_unreadable"}
            entities[entity_id] = value
            return value

        reached: dict[str, Any] = {}
        reached_entities: dict[str, Any] = {}
        truncated = False
        frontier = [
            (operation.resource_type, config)
            for config in (
                operation.normalized_current_config,
                operation.normalized_proposed_config,
            )
            if isinstance(config, dict)
        ]
        for _depth in range(MAX_CALL_DEPTH):
            next_frontier: list[tuple[str, Any]] = []
            for resource_type, config in frontier:
                keys, script_entities = called_script_references(
                    resource_type, config
                )
                for entity_id in script_entities:
                    if entity_id in reached_entities:
                        continue
                    if len(reached_entities) >= MAX_CALLED_SCRIPTS:
                        truncated = True
                        break
                    value = await resolve_entity(entity_id)
                    reached_entities[entity_id] = value
                    if isinstance(value, str):
                        keys = [*keys, value]
                for key in keys:
                    if key in reached:
                        continue
                    if len(reached) >= MAX_CALLED_SCRIPTS:
                        # Review H3: an uncaptured script is a bound overflow.
                        truncated = True
                        break
                    entry = await read_script(key)
                    reached[key] = entry
                    next_frontier.extend(
                        ("script", config) for config in entry.get("configs", [])
                    )
            frontier = next_frontier
            if not frontier:
                break
        if not reached and not reached_entities:
            return None
        snapshot: dict[str, Any] = {
            "model": CALLED_SCRIPT_MODEL,
            "scripts": {key: reached[key] for key in sorted(reached)},
            "entities": {
                key: reached_entities[key] for key in sorted(reached_entities)
            },
        }
        if truncated:
            snapshot["truncated"] = True
        return deepcopy(snapshot)

    @staticmethod
    def _in_plan_callee_expected_fingerprint(
        planned: ConfigurationOperation, dispatch_order: int
    ) -> str:
        """The exact state a script the plan changes has before a write.

        Batch 4 H5: both dispatch paths write in ``order`` and stop at the
        first failure, so before the operation at ``dispatch_order`` is
        written every earlier operation has been written and verified and no
        later one has been attempted.
        """

        if planned.order < dispatch_order:
            return resource_fingerprint(
                "script",
                None if planned.action == "delete" else planned.proposed_config,
            )
        return planned.current_state_fingerprint

    async def _called_scripts_stale(
        self,
        operations: list[ConfigurationOperation],
        *,
        only: ConfigurationOperation | None = None,
        dispatch_order: int | None = None,
    ) -> dict[str, str] | None:
        """Re-read every operation's called scripts; name the first stale one.

        HAMCP-213 review H5: the called-script snapshot is review evidence
        bound by the plan hash and the comparison projection. Every dispatch
        path (configuration service, F3 first dispatch, resume and recovery)
        rebuilds it from fresh governed reads before any write and refuses the
        plan as stale when any operation's snapshot differs. Returns ``None``
        when every snapshot is current. ``only`` limits the check to one
        operation; the whole plan still decides which scripts are in-plan.
        ``dispatch_order`` is the order of the operation about to be written
        (``None``: before the first write). Scripts the plan itself changes
        are read live and checked against their state at that point (batch 4
        H5).
        """

        if dispatch_order is None:
            dispatch_order = min(
                (operation.order for operation in operations), default=0
            )
        cache: dict[str, dict[str, Any]] = {}
        for operation in sorted(operations, key=lambda item: item.order):
            if operation.resource_type not in {"automation", "script"}:
                continue
            if only is not None and operation is not only:
                continue
            try:
                fresh = await self._called_script_snapshot(
                    operation, operations, cache, dispatch_order=dispatch_order
                )
            except Exception:  # noqa: BLE001 - an unreadable snapshot is stale
                fresh = {"unreadable": True}
            if stable_hash(fresh) != stable_hash(operation.called_scripts):
                return {
                    "operation_id": operation.operation_id,
                    "resource_id": operation.target_id,
                    "reason": "stale_called_script",
                }
        return None

    @staticmethod
    def _script_retry_candidate(operations: list[ConfigurationOperation]) -> bool:
        """Whether a plan has the shape of a retry transformation (D4.3)."""

        if (
            len(operations) not in (1, 5)
            or operations[0].resource_type != "script"
            or operations[0].action != "update"
            or not isinstance(operations[0].current_config, dict)
        ):
            return False
        try:
            script_baseline(operations[0].current_config)
        except (
            ProofRefused, KeyError, IndexError, TypeError, ValueError,
            RecursionError, OverflowError,
        ):
            return False
        return True

    @staticmethod
    def _aggregate_configuration_risk(
        operations: list[ConfigurationOperation],
    ) -> ChangeRiskAssessment:
        rank = {RiskLevel.LOW: 0, RiskLevel.MEDIUM: 1, RiskLevel.HIGH: 2}
        level = max(
            (operation.risk.level for operation in operations),
            key=lambda value: rank[value],
        )
        reasons = sorted(
            {
                f"{operation.operation_id}: {reason}"
                for operation in operations
                for reason in operation.risk.reasons
            }
        )
        evidence = [
            {"operation_id": operation.operation_id, **item}
            for operation in operations
            for item in operation.risk.evidence
        ][:100]
        warnings = sorted(
            {
                f"{operation.operation_id}: {warning}"
                for operation in operations
                for warning in operation.risk.warnings
            }
        )
        return ChangeRiskAssessment(
            level=level,
            reasons=reasons,
            apply_allowed=all(
                operation.risk.apply_allowed for operation in operations
            ),
            evidence=evidence,
            warnings=warnings,
        )

    async def create_backup_plan(
        self,
        *,
        backup_name: str = "",
        title: str = "Create governed Home Assistant backup",
        description: str = (
            "Create one reviewed local Home Assistant configuration and add-on backup."
        ),
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a proposal only; provider creation is unreachable here."""

        if self.operational_gateway is None:
            raise GovernanceError(ErrorCode.BACKUP_PROVIDER_UNAVAILABLE)
        now = self.now()
        try:
            normalized_name = normalize_backup_name(
                backup_name, generated_at=now
            )
        except (TypeError, ValueError) as exc:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "invalid_backup_name"},
            ) from exc
        if any(secret and secret in normalized_name for secret in self.sensitive_values):
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "backup_name_contains_sensitive_data"},
            )
        expiration_minutes = max(5, min(int(expiration_minutes), 1440))
        try:
            evidence = await self.operational_gateway.planning_evidence()
        except OperationalGatewayError as exc:
            # A planning refusal names its classified reason and stage; an
            # empty details object told the caller nothing (E022).
            raise GovernanceError(
                self._operational_error_code(exc.category, dispatched=False),
                details={
                    **_operational_failure_details(
                        str(exc.category), dispatched=False
                    ),
                    "failure_stage": "planning",
                },
            ) from None
        provider_evidence = evidence.get("provider")
        baseline = evidence.get("baseline")
        if not isinstance(provider_evidence, dict) or not isinstance(
            baseline, dict
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        if (
            baseline.get("inventory_readable") is not True
            or not isinstance(baseline.get("backup_ids"), list)
            or baseline.get("operation_state") != "idle"
        ):
            raise GovernanceError(
                ErrorCode.BACKUP_PROVIDER_UNAVAILABLE,
                details={
                    **_operational_failure_details(
                        "backup_baseline_unusable", dispatched=False
                    ),
                    "failure_stage": "planning",
                },
            )
        risk = ChangeRiskAssessment(
            level=RiskLevel.MEDIUM,
            reasons=[
                "Backup creation is an administrative infrastructure write.",
                "The operation consumes local storage and cannot be automatically rolled back.",
            ],
            apply_allowed=True,
            evidence=[
                {
                    "field": "operation",
                    "trigger": "governed_full_backup_creation",
                }
            ],
            warnings=[
                "The reviewed provider excludes the recorder database.",
                "Archive-content integrity is not independently validated.",
            ],
        )
        operational = OperationalPlanDetails(
            schema_version=1,
            family="operational_administration",
            operation=ChangeOperation.CREATE_FULL_BACKUP.value,
            requested_name=normalized_name,
            provider=str(provider_evidence.get("provider") or ""),
            provider_capability_evidence=provider_evidence,
            expected_effects=[
                "Create one new local Home Assistant backup archive.",
                "Include Home Assistant configuration and all add-ons when supervised.",
                "Exclude the recorder database under the reviewed upstream contract.",
            ],
            preconditions=[
                "Home Assistant backup inventory is readable.",
                "The exact reviewed upstream backup contract is admitted.",
                "One unexpired external administrator approval is bound to this plan hash.",
            ],
            verification_contract={
                "version": 1,
                "required": [
                    "new_backup_identifier",
                    "not_in_preapply_baseline",
                    "completed_operation_state",
                    "readable_metadata",
                    "exact_name",
                    "creation_time_in_apply_window",
                    "nonzero_size_when_reported",
                    "post_apply_inventory_readable",
                ],
                "archive_integrity_validation": "unsupported",
                "no_blind_redispatch": True,
            },
            baseline=baseline,
            dispatch={
                "attempt_count": 0,
                "dispatched": False,
                "request_id": None,
                "attempted_at": None,
                "provider_operation_id": None,
                "backup_id": None,
            },
            verification=RecoveryVerification(),
            limitations=[
                "Recorder database content is excluded by the reviewed provider.",
                "Archive-content integrity is not independently validated.",
                "Restore, delete, download, retention, and external-storage operations are unavailable.",
            ],
            rollback_available=False,
        )
        plan = ChangePlan(
            plan_id=self._new_id(),
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=expiration_minutes)).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL,
            title=title[:160],
            description=description[:1000],
            requested_by=current_caller_id(),
            target=ChangeTarget("backup", "local_full_backup"),
            operation=ChangeOperation.CREATE_FULL_BACKUP,
            proposed_config={},
            current_config=None,
            normalized_proposed_config={},
            normalized_current_config=None,
            current_state_fingerprint=stable_hash(baseline),
            proposed_config_hash=stable_hash(
                {
                    "operation": ChangeOperation.CREATE_FULL_BACKUP.value,
                    "name": normalized_name,
                }
            ),
            risk=risk,
            normalization_version=1,
            warnings=list(risk.warnings),
            validation_results={
                "valid": True,
                "planning_write_performed": False,
                "provider_available": True,
                "home_assistant_connected": True,
            },
            dry_run_results={
                "operation": ChangeOperation.CREATE_FULL_BACKUP.value,
                "provider_dispatch_occurred": False,
                "rollback_available": False,
            },
            rollback=ChangeRollback(available=False, status="unavailable"),
            caller_context=_sanitize_configuration_caller_context(
                caller_context,
                known_secrets=self.sensitive_values,
            ),
            contract_version=OPERATIONAL_PLAN_CONTRACT_VERSION,
            plan_family="operational_administration",
            operational=operational,
            execution_outcome="not_applied",
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        self._supersede_prior(plan)
        self._record(plan, "operational_backup_plan_created", "success")
        return {
            "status": "awaiting_approval",
            "proposal_only": True,
            "provider_dispatch_occurred": False,
            "plan": self._public(plan, include_configs=False),
        }

    async def create_helper_state_plan(
        self,
        *,
        entity_id: str,
        desired_state: str,
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one exact input-boolean state change without dispatch."""

        if self.helper_state_gateway is None:
            raise GovernanceError(ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        try:
            entity_id = validate_input_boolean_entity_id(entity_id)
            desired_state = validate_desired_state(desired_state)
        except (TypeError, ValueError) as exc:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "invalid_exact_helper_state_request"},
            ) from exc
        expiration_minutes = max(5, min(int(expiration_minutes), 1440))
        try:
            evidence = await self.helper_state_gateway.planning_evidence(
                entity_id
            )
        except HelperStateGatewayError as exc:
            code = {
                "entity_not_found": ErrorCode.ENTITY_NOT_FOUND,
                "permission_failure": ErrorCode.AUTHORIZATION_FAILURE,
                "provider_timeout": ErrorCode.HA_TIMEOUT,
                "provider_unavailable": ErrorCode.HA_UNAVAILABLE,
            }.get(exc.category, ErrorCode.HA_API_ERROR)
            raise GovernanceError(code) from None
        provider_evidence = evidence.get("provider")
        baseline = evidence.get("baseline")
        if (
            not isinstance(provider_evidence, dict)
            or provider_evidence.get("provider") != HELPER_STATE_PROVIDER
            or provider_evidence.get("provider_contract_model")
            != HELPER_STATE_PROVIDER_CONTRACT
            or not isinstance(baseline, dict)
            or baseline.get("entity_id") != entity_id
            or baseline.get("state") not in {"on", "off"}
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        if baseline["state"] == desired_state:
            return {
                "status": "no_change",
                "outcome": "already_in_desired_state",
                "plan_created": False,
                "proposal_only": True,
                "provider_dispatch_occurred": False,
                "verified": True,
                "target_type": "input_boolean",
                "target_id": entity_id,
                "desired_state": desired_state,
                "observed_state_fingerprint": stable_hash(baseline),
                "provider": HELPER_STATE_PROVIDER,
                "fallback": "none",
                "fallback_occurred": False,
            }
        dependency_evidence = await self.helper_dependency_risk_reader(
            entity_id, refresh=True
        )
        dependency_binding = dependency_evidence.get("binding")
        if not isinstance(dependency_binding, dict):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        bound_baseline = {
            **baseline,
            "dependency_risk": dependency_binding,
        }
        now = self.now()
        risk = helper_dependency_risk_assessment(dependency_evidence)
        operational = OperationalPlanDetails(
            schema_version=1,
            family="operational_administration",
            operation=ChangeOperation.SET_INPUT_BOOLEAN_STATE.value,
            requested_name=desired_state,
            provider=HELPER_STATE_PROVIDER,
            provider_capability_evidence=provider_evidence,
            expected_effects=[
                f"Set {entity_id} to the exact state {desired_state}.",
            ],
            preconditions=[
                "The exact entity remains available as an input_boolean.",
                "The planned state fingerprint remains current, or the desired state is already observed.",
                "The normalized dependency-risk evidence remains execution-eligible and unchanged.",
                "One unexpired external administrator approval is bound to this plan hash.",
            ],
            verification_contract={
                "version": 1,
                "operation": ChangeOperation.SET_INPUT_BOOLEAN_STATE.value,
                "required": [
                    "exact_entity_id",
                    "exact_desired_state",
                    "authoritative_state_readback",
                ],
                "no_blind_redispatch": True,
                "idempotent_preflight_noop": True,
            },
            baseline=bound_baseline,
            dispatch={
                "attempt_count": 0,
                "dispatched": False,
                "request_id": None,
                "attempted_at": None,
                "provider_response_received": False,
            },
            verification=RecoveryVerification(),
            limitations=[
                "Only input_boolean on and off are supported.",
                "Toggle, arbitrary services, service data, and fallback are unavailable.",
                "Recovery performs exact readback and never blindly redispatches.",
                "Reversal requires a separately planned and approved opposite state.",
            ],
            rollback_available=False,
        )
        plan = ChangePlan(
            plan_id=self._new_id(),
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(
                now + timedelta(minutes=expiration_minutes)
            ).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL,
            title=f"Set {entity_id} {desired_state}"[:160],
            description=(
                "Set one exact Home Assistant input_boolean state through the "
                "governed direct-provider lifecycle."
            ),
            requested_by=current_caller_id(),
            target=ChangeTarget("input_boolean", entity_id),
            operation=ChangeOperation.SET_INPUT_BOOLEAN_STATE,
            proposed_config={"state": desired_state},
            current_config={"state": baseline["state"]},
            normalized_proposed_config={"state": desired_state},
            normalized_current_config={"state": baseline["state"]},
            current_state_fingerprint=stable_hash(bound_baseline),
            proposed_config_hash=stable_hash(
                {
                    "operation": ChangeOperation.SET_INPUT_BOOLEAN_STATE.value,
                    "entity_id": entity_id,
                    "desired_state": desired_state,
                }
            ),
            risk=risk,
            normalization_version=1,
            warnings=list(risk.warnings),
            validation_results={
                "valid": True,
                "planning_write_performed": False,
                "provider_available": True,
                "entity_state_readable": True,
                "dependency_evidence_complete": (
                    dependency_binding.get("evidence_complete") is True
                ),
                "consequence_evidence_complete": (
                    dependency_binding.get(
                        "consequence_evidence_complete"
                    )
                    is True
                ),
                "execution_contract_complete": (
                    dependency_binding.get("execution_contract_complete")
                    is True
                ),
                "execution_block_reason_codes": dependency_binding.get(
                    "execution_block_reason_codes", []
                ),
                "consequence_uncertainty_reason_codes": (
                    dependency_binding.get(
                        "consequence_uncertainty_reason_codes", []
                    )
                ),
                "owner_decision_required": bool(
                    dependency_binding.get("owner_decision_required")
                ),
                "dependency_coverage_complete": (
                    dependency_binding.get("coverage_complete") is True
                ),
                "dependency_semantic_precision": (
                    dependency_binding.get("semantic_precision")
                ),
                "dependency_execution_eligible": (
                    dependency_binding.get("execution_eligible") is True
                ),
                "dependency_evidence_completeness": (
                    dependency_binding.get("completeness")
                ),
            },
            dry_run_results={
                "operation": ChangeOperation.SET_INPUT_BOOLEAN_STATE.value,
                "from_state": baseline["state"],
                "to_state": desired_state,
                "provider_dispatch_occurred": False,
                "rollback_available": False,
                "dependency_risk": {
                    "completeness": dependency_binding.get(
                        "completeness"
                    ),
                    "physical_consequence": dependency_binding.get(
                        "physical_consequence"
                    ),
                    "evidence_fingerprint": dependency_binding.get(
                        "evidence_fingerprint"
                    ),
                },
            },
            rollback=ChangeRollback(available=False, status="unavailable"),
            caller_context=_sanitize_configuration_caller_context(
                caller_context,
                known_secrets=self.sensitive_values,
            ),
            contract_version=OPERATIONAL_PLAN_CONTRACT_VERSION,
            plan_family="operational_administration",
            operational=operational,
            execution_outcome="not_applied",
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        self._supersede_prior(plan)
        self._record(
            plan,
            "set_input_boolean_state_plan_created",
            "success",
        )
        return {
            "status": "awaiting_approval",
            "proposal_only": True,
            "provider_dispatch_occurred": False,
            "provider": HELPER_STATE_PROVIDER,
            "fallback": "none",
            "fallback_occurred": False,
            # HAMCP-285: a target-scoped binding may name up to the bounded
            # consumer set; the create response pages it like input_select.
            "plan": self._bounded_helper_plan_public(
                self._public(plan, include_configs=False)
            ),
        }

    async def create_input_select_option_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one exact input_select option change (HAMCP-145).

        Admission of the runtime-only
        ``core.typed_input_select_option_operation`` profile is enforced
        first, before input validation, any read and any persistence; it is
        re-checked at the persistence boundary.  Nothing is dispatched.
        """

        self._input_select_core()
        try:
            request = input_select_option_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        lease = self._input_select_planning_lease(request.lease_target_id)
        async with lease:
            baseline, provider_evidence = await self._input_select_planning_read(
                request.entity_id
            )
            if request.option not in baseline["options"]:
                raise self._entity_metadata_refusal_error(
                    input_select_option_planning.Refusal(
                        "option_not_available"
                    ),
                    {"entity_id": request.entity_id},
                )
            if baseline["state"] == request.option:
                return {
                    "status": "no_change",
                    "outcome": "already_desired",
                    "plan_created": False,
                    "proposal_only": True,
                    "provider_dispatch_occurred": False,
                    "verified": True,
                    "target_type": input_select_contract.TARGET_TYPE,
                    "target_id": request.entity_id,
                    "option": request.option,
                    "observed_state_fingerprint": stable_hash(baseline),
                    "provider": input_select_contract.PROVIDER,
                    "fallback": "none",
                    "fallback_occurred": False,
                }
            dependency_evidence = (
                await self.input_select_dependency_risk_reader(
                    request.entity_id, refresh=True
                )
            )
            lease.require_current()
            return self._create_input_select_option_plan(
                request,
                baseline=baseline,
                provider_evidence=provider_evidence,
                dependency_evidence=dependency_evidence,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    async def create_input_select_rollback_plan(
        self, source_plan: ChangePlan
    ) -> dict[str, Any]:
        """Plan the separately approved return to the prior option (OD-12).

        Allowed only after the source plan verified, only while the live
        option still equals that verified readback, and only while the
        captured prior option is still offered.  The reverse is an ordinary
        new plan with its own dependency evidence and approval; nothing is
        dispatched here.
        """

        self._input_select_core()

        def refuse(reason: str) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "reason_code": reason,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )

        operational = source_plan.operational
        baseline = getattr(operational, "baseline", None)
        task = self.task_repository.get_for_plan(source_plan.plan_id)
        if (
            source_plan.operation != ChangeOperation.SET_INPUT_SELECT_OPTION
            or source_plan.target.target_type != input_select_contract.TARGET_TYPE
            or not isinstance(baseline, dict)
            or not isinstance(baseline.get("state"), str)
            or not isinstance(source_plan.proposed_config, dict)
            or not isinstance(source_plan.proposed_config.get("option"), str)
        ):
            raise refuse("input_select_rollback_source_invalid")
        if task is None or task.state.value != "succeeded_verified":
            raise refuse("input_select_rollback_source_not_verified")
        entity_id = source_plan.target.target_id
        prior = baseline["state"]
        applied = source_plan.proposed_config["option"]
        lease = self._input_select_planning_lease(entity_id)
        async with lease:
            current, provider_evidence = await self._input_select_planning_read(
                entity_id
            )
            if current["state"] != applied:
                raise refuse("rollback_baseline_drift")
            if prior not in current["options"]:
                raise refuse("option_not_available")
            dependency_evidence = (
                await self.input_select_dependency_risk_reader(
                    entity_id, refresh=True
                )
            )
            lease.require_current()
            request = input_select_option_planning.Request(
                entity_id,
                prior,
                f"Return {entity_id} to the option captured before plan "
                f"{source_plan.plan_id}.",
                120,
            )
            result = self._create_input_select_option_plan(
                request,
                baseline=current,
                provider_evidence=provider_evidence,
                dependency_evidence=dependency_evidence,
                caller_context=None,
                rollback_source=source_plan.plan_id,
                _before_persist=lease.require_current,
            )
        rollback = result["plan"]
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback["plan_id"],
            "approval_required": True,
            "plan_hash": rollback.get("plan_hash"),
            "provider_dispatch_occurred": False,
            "plan": rollback,
        }

    def _input_select_core(self) -> Any:
        """Return Core only if a signed registry admits the option profile."""

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((input_select_contract.PROFILE,)).get(
                    "available"
                )
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": input_select_contract.PENDING_ADMISSION_REASON,
                    "reason_code": input_select_contract.PENDING_ADMISSION_REASON,
                    "resource_type": input_select_contract.TARGET_TYPE,
                    "core_capability": input_select_contract.PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _input_select_planning_lease(self, entity_id: str) -> Any:
        """Hold exact-target Core authority across one option planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = self._input_select_core()
        return _rollback_planning_lease(
            core,
            ("core.dependency_helper_planning", input_select_contract.PROFILE),
            target={
                "target_type": input_select_contract.TARGET_TYPE,
                "target_id": entity_id,
            },
        )

    async def _input_select_planning_read(
        self, entity_id: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.input_select_gateway is None:
            raise GovernanceError(ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        try:
            evidence = await self.input_select_gateway.planning_evidence(
                entity_id
            )
        except input_select_contract.InputSelectGatewayError as exc:
            code = {
                "entity_not_found": ErrorCode.ENTITY_NOT_FOUND,
                "entity_unavailable": ErrorCode.HA_UNAVAILABLE,
                "permission_failure": ErrorCode.AUTHORIZATION_FAILURE,
                "provider_timeout": ErrorCode.HA_TIMEOUT,
                "provider_unavailable": ErrorCode.HA_UNAVAILABLE,
            }.get(exc.category, ErrorCode.HA_API_ERROR)
            raise GovernanceError(
                code,
                details={
                    "reason": f"input_select_{exc.category}"[:64],
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            ) from None
        provider_evidence = evidence.get("provider")
        baseline = evidence.get("baseline")
        if (
            provider_evidence != input_select_contract.provider_evidence()
            or not isinstance(baseline, dict)
            or set(baseline) != {"entity_id", "state", "options", "last_changed"}
            or baseline.get("entity_id") != entity_id
            or not isinstance(baseline.get("state"), str)
            or not isinstance(baseline.get("options"), list)
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        return baseline, provider_evidence

    def _create_input_select_option_plan(
        self,
        request: Any,
        *,
        baseline: dict[str, Any],
        provider_evidence: dict[str, Any],
        dependency_evidence: dict[str, Any],
        caller_context: dict[str, Any] | None,
        rollback_source: str | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Every persistence path re-checks admission and must hold a current
        # Core lease; neither ever depends on the caller alone.
        self._input_select_core()
        if _before_persist is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        entity_id = request.entity_id
        option = request.option
        operation = ChangeOperation.SET_INPUT_SELECT_OPTION
        dependency_binding = dependency_evidence.get("binding")
        if not isinstance(dependency_binding, dict):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        option_triggers = option_trigger_disclosure(
            dependency_binding, current=baseline["state"], option=option
        )
        bound_baseline = {**baseline, "dependency_risk": dependency_binding}
        now = self.now()
        risk = helper_dependency_risk_assessment(dependency_evidence)
        limitations = [
            "Only input_select.select_option with one exact listed option is supported.",
            "Relative moves, options-list changes, arbitrary services, service data, and fallback are unavailable.",
            "Recovery performs exact readback and never blindly redispatches.",
            "Reversal requires a separately planned and approved return to the prior option.",
            "A helper with an initial value reverts to it at the next restart; YAML initial values cannot be read, so persistence across restart is unknown.",
        ]
        operational = OperationalPlanDetails(
            schema_version=1,
            family="operational_administration",
            operation=operation.value,
            requested_name=option,
            provider=input_select_contract.PROVIDER,
            provider_capability_evidence=provider_evidence,
            expected_effects=[
                f"Select the exact option {option!r} on {entity_id}.",
            ],
            preconditions=[
                "The exact entity remains available as an input_select.",
                "The current option and the exact options list remain unchanged, or the requested option is already selected.",
                "The requested option remains in the options list.",
                "The normalized dependency-risk evidence remains execution-eligible and unchanged.",
                "One unexpired external administrator approval is bound to this plan hash.",
            ],
            verification_contract={
                "version": 1,
                "operation": operation.value,
                "required": [
                    "exact_entity_id",
                    "exact_requested_option",
                    "authoritative_state_readback",
                ],
                "no_blind_redispatch": True,
                "idempotent_preflight_noop": True,
            },
            baseline=bound_baseline,
            dispatch={
                "attempt_count": 0,
                "dispatched": False,
                "request_id": None,
                "attempted_at": None,
                "provider_response_received": False,
            },
            verification=RecoveryVerification(),
            limitations=limitations,
            rollback_available=False,
        )
        dry_run = {
            "operation": operation.value,
            "from_option": baseline["state"],
            "to_option": option,
            "options": list(baseline["options"]),
            "provider_dispatch_occurred": False,
            "rollback_available": False,
            "rollback_route": "separately_approved_return_to_prior_option",
            "option_triggers": option_triggers,
            "dependency_risk": {
                "model": dependency_binding.get("model"),
                "completeness": dependency_binding.get("completeness"),
                "physical_consequence": dependency_binding.get(
                    "physical_consequence"
                ),
                "evidence_fingerprint": dependency_binding.get(
                    "evidence_fingerprint"
                ),
            },
        }
        if rollback_source is not None:
            dry_run["rollback_of_plan_id"] = rollback_source
        plan = ChangePlan(
            plan_id=self._new_id(),
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(
                now + timedelta(minutes=request.expiration_minutes)
            ).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL,
            title=(
                f"Return {entity_id} to its prior option"
                if rollback_source is not None
                else f"Select an option on {entity_id}"
            )[:160],
            description=request.reason[:500],
            requested_by=current_caller_id(),
            target=ChangeTarget(input_select_contract.TARGET_TYPE, entity_id),
            operation=operation,
            proposed_config={"option": option},
            current_config={"option": baseline["state"]},
            normalized_proposed_config={"option": option},
            normalized_current_config={"option": baseline["state"]},
            current_state_fingerprint=stable_hash(bound_baseline),
            proposed_config_hash=stable_hash(
                {
                    "operation": operation.value,
                    "entity_id": entity_id,
                    "option": option,
                }
            ),
            risk=risk,
            normalization_version=1,
            warnings=list(risk.warnings),
            validation_results={
                "valid": True,
                "planning_write_performed": False,
                "provider_available": True,
                "entity_state_readable": True,
                "option_available": True,
                "dependency_evidence_complete": (
                    dependency_binding.get("evidence_complete") is True
                ),
                "consequence_evidence_complete": (
                    dependency_binding.get("consequence_evidence_complete")
                    is True
                ),
                "execution_contract_complete": (
                    dependency_binding.get("execution_contract_complete")
                    is True
                ),
                "execution_block_reason_codes": dependency_binding.get(
                    "execution_block_reason_codes", []
                ),
                "consequence_uncertainty_reason_codes": dependency_binding.get(
                    "consequence_uncertainty_reason_codes", []
                ),
                "owner_decision_required": bool(
                    dependency_binding.get("owner_decision_required")
                ),
                "dependency_coverage_complete": (
                    dependency_binding.get("coverage_complete") is True
                ),
                "dependency_semantic_precision": dependency_binding.get(
                    "semantic_precision"
                ),
                "dependency_execution_eligible": (
                    dependency_binding.get("execution_eligible") is True
                ),
                "dependency_evidence_completeness": dependency_binding.get(
                    "completeness"
                ),
            },
            dry_run_results=dry_run,
            rollback=ChangeRollback(available=False, status="unavailable"),
            caller_context=_sanitize_configuration_caller_context(
                caller_context,
                known_secrets=self.sensitive_values,
            ),
            contract_version=OPERATIONAL_PLAN_CONTRACT_VERSION,
            plan_family="operational_administration",
            operational=operational,
            execution_outcome="not_applied",
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        # Admission and the Core lease are re-checked after the last read
        # and before anything is stored.
        self._input_select_core()
        _before_persist()
        self._supersede_prior(plan)
        self._record(plan, "set_input_select_option_plan_created", "success")
        public = self._bounded_helper_plan_public(
            self._public(plan, include_configs=False)
        )
        return {
            "status": "awaiting_approval",
            "proposal_only": True,
            "provider_dispatch_occurred": False,
            "provider": input_select_contract.PROVIDER,
            "fallback": "none",
            "fallback_occurred": False,
            "plan": public,
        }

    async def create_reload_plan(
        self,
        *,
        reload_target: str,
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one exact allowlisted reload without dispatching it."""

        if reload_target not in RELOAD_SERVICES:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "unsupported_reload_target"},
            )
        return await self._create_lifecycle_plan(
            operation=ChangeOperation.CONTROLLED_RELOAD,
            target_type="reload_domain",
            target_id=reload_target,
            title=f"Reload Home Assistant {reload_target} configuration",
            description=(
                "Run one exact reviewed domain reload after configuration "
                "validation and external administrator approval."
            ),
            expiration_minutes=expiration_minutes,
            caller_context=caller_context,
        )

    async def create_config_entry_reload_plan(
        self,
        *,
        entry_id: str,
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one exact config-entry reload without dispatching it.

        The plan binds ``homeassistant.reload_config_entry`` with the exact
        ``entry_id`` only.  Planning reads the entry and refuses an unknown,
        disabled or ignored one; the post-dispatch readback reads it again.
        """

        if not is_config_entry_id(entry_id):
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "invalid_config_entry_id"},
            )
        return await self._create_lifecycle_plan(
            operation=ChangeOperation.CONTROLLED_RELOAD,
            target_type="reload_domain",
            target_id=entry_id,
            title=f"Reload Home Assistant config entry {entry_id}"[:160],
            description=(
                "Reload one exact Home Assistant config entry after "
                "configuration validation and external administrator "
                "approval."
            ),
            expiration_minutes=expiration_minutes,
            caller_context=caller_context,
        )

    async def create_addon_options_rollback_plan(
        self,
        source_plan: ChangePlan,
        *,
        f3_descriptor: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan the separately approved return of options (A1 O8).

        Allowed only when the source plan's verification prepared a rollback
        descriptor, which needs an ok options POST and an exact read-back.
        A plan applied outside F3 keeps it in its own dispatch and
        verification blocks; an F3 plan's comes from ``f3_descriptor``, which
        the F3 strategy kept in this process only after an ok POST.
        The reverse is an ordinary new options plan through the whole O3
        path, bound to that read-back, with its own approval; nothing is
        dispatched here and nothing is reused from an earlier request.
        """

        def refuse(reason: str) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "reason_code": reason,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )

        operational = source_plan.operational
        if (
            source_plan.operation != ChangeOperation.SET_ADDON_OPTIONS
            or source_plan.target.target_type != "addon"
            or operational is None
        ):
            raise refuse("addon_options_rollback_source_invalid")
        if "options_outcome" in operational.dispatch:
            evidence = getattr(operational.verification, "evidence", None)
            descriptor = (
                evidence.get("rollback_descriptor")
                if isinstance(evidence, dict)
                and operational.dispatch.get("options_outcome") == "ok"
                else None
            )
        else:
            descriptor = f3_descriptor
        if (
            not isinstance(descriptor, dict)
            or descriptor.get("kind") != "addon_options_rollback"
            or descriptor.get("slug") != source_plan.target_id
            or not isinstance(descriptor.get("bound"), dict)
            or not isinstance(descriptor.get("changes"), list)
            or not descriptor["changes"]
            or not all(
                isinstance(change, dict)
                and set(change) == {"path", "value"}
                for change in descriptor["changes"]
            )
        ):
            raise refuse("addon_options_rollback_not_prepared")
        result = await self.create_addon_restart_plan(
            addon_slug=source_plan.target_id,
            action="set_addon_options",
            changes=deepcopy(descriptor["changes"]),
            caller_context=None,
            _options_rollback={
                "source_plan_id": source_plan.plan_id,
                "bound": deepcopy(descriptor["bound"]),
                "process_instance_id": descriptor.get("process_instance_id"),
            },
        )
        rollback = result["plan"]
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback["plan_id"],
            "approval_required": True,
            "plan_hash": rollback.get("plan_hash"),
        }

    async def create_addon_restart_plan(
        self,
        *,
        addon_slug: str,
        action: str = "restart",
        acknowledge_version_relation: dict[str, Any] | None = None,
        changes: list[dict[str, Any]] | None = None,
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
        _options_rollback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one exact installed add-on restart without dispatching it.

        With the native Supervisor client, ``self`` in any case and the
        bound own slug name the Engineering add-on, whose restart is its own
        operation over ``/addons/self/restart`` (D54); no other add-on route
        is ever planned for it.

        ``action`` ``start`` or ``stop`` plans that native operation instead
        (HAMCP-809). The Engineering add-on itself is never started or
        stopped (D53), and any other action is refused before any request.

        ``action`` ``update`` plans one native update of another add-on. It
        requires ``acknowledge_version_relation``: exactly the installed
        version, latest version and version relation the caller read, which
        must still be what Supervisor reports. No other action takes it.

        ``action`` ``set_addon_options`` plans one write of another add-on's shown
        options (A1 O3). It requires ``changes``, the paths and new values;
        no other action takes it. The add-on is not restarted.
        """

        if (
            not isinstance(action, str)
            or action not in ADDON_PLAN_ACTIONS
            # HAMCP-860: only the restart is offered.
            or (
                action != "restart"
                and not ADDON_ACTIONS_BEYOND_RESTART_OFFERED
            )
            or (action == "update")
            != (acknowledge_version_relation is not None)
            or (action == "set_addon_options") != (changes is not None)
            or (_options_rollback is not None and action != "set_addon_options")
            or (
                action == "update"
                and not _valid_version_acknowledgement(
                    acknowledge_version_relation
                )
            )
        ):
            raise GovernanceError(
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                details={
                    **_operational_failure_details(
                        "invalid_request", dispatched=False
                    ),
                    "failure_stage": "planning",
                },
            )
        state_operation = ADDON_PLAN_ACTIONS[action]
        if state_operation == ChangeOperation.SET_ADDON_OPTIONS:
            rollback_source = (
                _options_rollback.get("source_plan_id")
                if isinstance(_options_rollback, dict)
                else None
            )
            return await self._create_lifecycle_plan(
                operation=state_operation,
                target_type="addon",
                target_id=addon_slug,
                title=(
                    f"Set add-on options: return {addon_slug} to the values "
                    f"before plan {rollback_source}"
                    if rollback_source
                    else f"Set add-on options of {addon_slug}"
                )[:160],
                description=(
                    "Set add-on options: change shown option values of one "
                    "exact installed add-on through the Supervisor add-on "
                    "client. The add-on is not restarted; the new values "
                    "take effect at its next start."
                ),
                expiration_minutes=expiration_minutes,
                caller_context=caller_context,
                option_changes=changes,
                options_rollback=_options_rollback,
            )
        if state_operation is not None:
            verb = action.capitalize()
            return await self._create_lifecycle_plan(
                operation=state_operation,
                target_type="addon",
                target_id=addon_slug,
                title=f"{verb} installed add-on {addon_slug}"[:160],
                description=(
                    f"{verb} one exact installed add-on through the "
                    "Supervisor add-on client."
                ),
                expiration_minutes=expiration_minutes,
                caller_context=caller_context,
                version_acknowledgement=acknowledge_version_relation,
            )
        self_target = getattr(
            self.lifecycle_gateway, "self_addon_restart_target", None
        )
        if callable(self_target):
            try:
                own_slug = await self_target(addon_slug)
            except LifecycleGatewayError as exc:
                raise GovernanceError(
                    self._lifecycle_error_code(
                        exc.category, dispatched=False
                    ),
                    details={
                        **_operational_failure_details(
                            str(exc.category), dispatched=False
                        ),
                        "failure_stage": "planning",
                    },
                ) from None
            if own_slug is not None:
                return await self._create_lifecycle_plan(
                    operation=ChangeOperation.RESTART_SELF_ADDON,
                    target_type="addon",
                    target_id=own_slug,
                    title=f"Restart the Engineering add-on {own_slug}"[:160],
                    description=(
                        "Restart the Engineering add-on itself through "
                        "Supervisor's caller-relative self-restart route."
                    ),
                    expiration_minutes=expiration_minutes,
                    caller_context=caller_context,
                )
        return await self._create_lifecycle_plan(
            operation=ChangeOperation.RESTART_ADDON,
            target_type="addon",
            target_id=addon_slug,
            title=f"Restart installed add-on {addon_slug}"[:160],
            description=(
                "Restart one exact installed add-on through the "
                "Supervisor add-on client."
            ),
            expiration_minutes=expiration_minutes,
            caller_context=caller_context,
        )

    async def create_home_assistant_restart_plan(
        self,
        *,
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Propose one governed Home Assistant restart without dispatching it."""

        return await self._create_lifecycle_plan(
            operation=ChangeOperation.RESTART_HOME_ASSISTANT,
            target_type="home_assistant",
            target_id="core",
            title="Restart Home Assistant",
            description=(
                "Restart Home Assistant once after full configuration "
                "validation and external administrator approval."
            ),
            expiration_minutes=expiration_minutes,
            caller_context=caller_context,
        )

    async def _create_lifecycle_plan(
        self,
        *,
        operation: ChangeOperation,
        target_type: str,
        target_id: str,
        title: str,
        description: str,
        expiration_minutes: int,
        caller_context: dict[str, Any] | None,
        version_acknowledgement: dict[str, Any] | None = None,
        option_changes: list[dict[str, Any]] | None = None,
        options_rollback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a fail-closed plan from complete load-bearing evidence.

        Normalization, hashing, approval, pre-dispatch revalidation, and
        recovery bind the operation, exact target and target fingerprint,
        reviewed provider capability, required planning validation, and the
        operation-specific verification contract. Self-restart additionally
        requires a process-instance baseline; Home Assistant restart requires
        Home Assistant identity; and disruptive recovery binds runtime/build
        and tool counts, upstream identity/catalog admission, governance and
        audit persistence, and the expected verification contract. Incomplete
        or synthetic evidence is intentionally rejected by those later
        fail-closed checks rather than normalized into an applicable plan.
        """

        if self.lifecycle_gateway is None:
            raise GovernanceError(
                ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE
            )
        expiration_minutes = max(5, min(int(expiration_minutes), 1440))
        is_options = operation == ChangeOperation.SET_ADDON_OPTIONS
        planning_kwargs: dict[str, Any] = {}
        if is_options:
            planning_kwargs["changes"] = option_changes
            if options_rollback is not None:
                planning_kwargs["before_validation"] = (
                    lambda read: _refuse_options_rollback_drift(
                        options_rollback, read
                    )
                )
        try:
            evidence = await self.lifecycle_gateway.planning_evidence(
                operation.value, target_id, **planning_kwargs
            )
        except (LifecycleGatewayError, KeyError) as exc:
            category = getattr(exc, "category", "invalid_request")
            code = self._lifecycle_error_code(
                category, dispatched=False
            )
            if code == ErrorCode.ADDON_NOT_FOUND:
                METRICS.record_classified_outcome(category)
            # HAMCP-809 (A1 O3): an options refusal names its closed code
            # and, where one may be named, the path or count; never a value.
            detail = getattr(exc, "detail", None)
            # A planning refusal names its classified reason and stage; an
            # empty details object told the caller nothing (E022).
            raise _asked_provider(GovernanceError(
                code,
                details={
                    **_operational_failure_details(
                        str(category), dispatched=False
                    ),
                    "failure_stage": "planning",
                    **(
                        {"options_refusal": dict(detail)}
                        if is_options and isinstance(detail, dict)
                        else {}
                    ),
                },
            ), exc) from None
        provider_evidence = evidence.get("provider")
        baseline = evidence.get("baseline")
        if not isinstance(provider_evidence, dict) or not isinstance(
            baseline, dict
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        if operation == ChangeOperation.UPDATE_ADDON and (
            not isinstance(version_acknowledgement, dict)
            or any(
                version_acknowledgement.get(field) != baseline.get(field)
                for field in ADDON_UPDATE_ACKNOWLEDGEMENT_FIELDS
            )
        ):
            raise GovernanceError(
                ErrorCode.STALE_TARGET_STATE,
                details={
                    **_operational_failure_details(
                        "version_acknowledgement_mismatch", dispatched=False
                    ),
                    "failure_stage": "planning",
                },
            )
        if is_options and (
            not isinstance(baseline.get("options"), dict)
            or not isinstance(baseline.get("options_changes"), list)
            or not baseline["options_changes"]
            or baseline.get("password_check")
            not in ADDON_OPTIONS_PASSWORD_RESULT_TEXT
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        if is_options and options_rollback is not None:
            # A1 O8: the reverse plan is bound to the read-back the source
            # plan verified; any later change to the options refuses it.
            # The gateway already ran this before validation (A2-R1-07);
            # the final baseline is checked again.
            _refuse_options_rollback_drift(options_rollback, baseline)
        validation = baseline.get("configuration_validation")
        if operation in {
            ChangeOperation.CONTROLLED_RELOAD,
            ChangeOperation.RESTART_HOME_ASSISTANT,
        } and (
            not isinstance(validation, dict)
            or validation.get("status") != "valid"
        ):
            raise GovernanceError(
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                details={
                    "failure_stage": "planning",
                    "provider_dispatch_occurred": False,
                },
            )
        now = self.now()
        is_high_risk = operation in {
            ChangeOperation.RESTART_ADDON,
            ChangeOperation.RESTART_SELF_ADDON,
            ChangeOperation.START_ADDON,
            ChangeOperation.STOP_ADDON,
            ChangeOperation.UPDATE_ADDON,
            ChangeOperation.SET_ADDON_OPTIONS,
            ChangeOperation.RESTART_HOME_ASSISTANT,
        }
        risk = ChangeRiskAssessment(
            level=RiskLevel.HIGH if is_high_risk else RiskLevel.MEDIUM,
            reasons=[
                (
                    "The exact add-on restart is a disruptive high-risk "
                    "infrastructure action."
                    if operation == ChangeOperation.RESTART_ADDON
                    else "Restarting the Engineering add-on itself is a "
                    "disruptive high-risk infrastructure action."
                    if operation == ChangeOperation.RESTART_SELF_ADDON
                    else "Starting the exact add-on is a high-risk "
                    "infrastructure action."
                    if operation == ChangeOperation.START_ADDON
                    else "Stopping the exact add-on is a disruptive "
                    "high-risk infrastructure action."
                    if operation == ChangeOperation.STOP_ADDON
                    else "Updating the exact add-on changes its installed "
                    "version and is a high-risk infrastructure action."
                    if operation == ChangeOperation.UPDATE_ADDON
                    else "Setting the exact add-on's options changes how it "
                    "runs from its next start and is a high-risk "
                    "infrastructure action."
                    if is_options
                    else "The Home Assistant restart is a disruptive high-risk infrastructure action."
                    if operation == ChangeOperation.RESTART_HOME_ASSISTANT
                    else "The controlled reload is an infrastructure write."
                ),
                "The action cannot be automatically rolled back.",
            ],
            apply_allowed=True,
            evidence=[
                {
                    "field": "operation",
                    "trigger": operation.value,
                }
            ],
            warnings=[
                "Temporary provider or Home Assistant unavailability may be expected.",
                "A dispatched operation is never blindly repeated.",
                *(
                    [UNBOUND_TARGET_WINDOW_TEXT, MANUAL_RESTORE_TEXT]
                    if operation == ChangeOperation.UPDATE_ADDON
                    else []
                ),
                *(
                    [
                        *addon_options.DISCLOSURES,
                        ADDON_OPTIONS_PASSWORD_RESULT_TEXT[
                            baseline["password_check"]
                        ],
                    ]
                    if is_options
                    else []
                ),
                *(
                    [CORE_DEPENDENCY_TEXT]
                    if is_options or operation in ADDON_STATE_OPERATIONS
                    else []
                ),
            ],
        )
        validation_required = operation in {
            ChangeOperation.CONTROLLED_RELOAD,
            ChangeOperation.RESTART_HOME_ASSISTANT,
        }
        operational = OperationalPlanDetails(
            schema_version=1,
            family="operational_administration",
            operation=operation.value,
            requested_name=target_id,
            provider=str(provider_evidence.get("provider") or ""),
            provider_capability_evidence=provider_evidence,
            expected_effects=_lifecycle_expected_effects(
                operation, target_id
            ),
            preconditions=[
                (
                    "The add-on's Supervisor identity is unchanged."
                    if provider_evidence.get("provider")
                    == supervisor_addons.PROVIDER_ID
                    else "The exact reviewed upstream contract remains admitted."
                ),
                "One unexpired external administrator approval is bound to this plan hash.",
                *(
                    [
                        "The add-on's installed and latest versions are still the planned ones.",
                        "Home Assistant Core can make an add-on backup and no other backup is running.",
                    ]
                    if operation == ChangeOperation.UPDATE_ADDON
                    else []
                ),
                *(
                    [
                        "The add-on's options, schema and installed version are exactly the planned ones, read just before the write.",
                    ]
                    if is_options
                    else []
                ),
                *(
                    [
                        "Full Home Assistant configuration validation remains valid immediately before dispatch."
                    ]
                    if validation_required
                    else []
                ),
            ],
            verification_contract={
                "version": 1,
                "operation": operation.value,
                "required": _lifecycle_verification_requirements(
                    operation, target_id
                ),
                "no_blind_redispatch": True,
                "bounded_initial_response": True,
                "startup_reconciliation": True,
            },
            baseline=baseline,
            dispatch={
                "attempt_count": 0,
                "dispatched": False,
                "request_id": None,
                "attempted_at": None,
                "provider_response_received": False,
                "restart_dispatch_confirmed": False,
                "expected_disruption_observed": False,
                **(
                    {"outage_observation_deadline": None}
                    if operation
                    == ChangeOperation.RESTART_HOME_ASSISTANT
                    else {}
                ),
            },
            verification=RecoveryVerification(),
            limitations=[
                (
                    "Rollback is never automatic. After a verified write a "
                    "separately approved plan back to the earlier values "
                    "may be offered."
                    if is_options
                    else "Rollback is unavailable."
                ),
                "A lost provider response can require readback-only reconciliation or manual review.",
                *([addon_options.ROLLBACK_SPLIT_TEXT] if is_options else []),
            ],
            rollback_available=False,
        )
        plan = ChangePlan(
            plan_id=self._new_id(),
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(
                now + timedelta(minutes=expiration_minutes)
            ).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL,
            title=title[:160],
            description=description[:1000],
            requested_by=current_caller_id(),
            target=ChangeTarget(target_type, target_id),
            operation=operation,
            proposed_config={},
            current_config=None,
            normalized_proposed_config={},
            normalized_current_config=None,
            current_state_fingerprint=stable_hash(baseline),
            proposed_config_hash=stable_hash(
                {
                    "operation": operation.value,
                    "target_type": target_type,
                    "target_id": target_id,
                    **(
                        {"options_changes": baseline["options_changes"]}
                        if is_options
                        else {}
                    ),
                }
            ),
            risk=risk,
            normalization_version=1,
            warnings=list(risk.warnings),
            validation_results={
                "valid": True,
                "planning_write_performed": False,
                "provider_available": True,
                "configuration_validation_required": validation_required,
                "configuration_validation": validation,
            },
            dry_run_results={
                "operation": operation.value,
                "provider_dispatch_occurred": False,
                "rollback_available": False,
                **(
                    {
                        "changed_fields": _options_review_rows(baseline),
                        "password_check": baseline["password_check"],
                        **(
                            {
                                "rollback_source_plan_id": str(
                                    options_rollback.get("source_plan_id")
                                )
                            }
                            if options_rollback is not None
                            else {}
                        ),
                    }
                    if is_options
                    else {
                        "changed_fields": _update_review_rows(baseline)
                    }
                    if operation == ChangeOperation.UPDATE_ADDON
                    else {}
                ),
            },
            rollback=ChangeRollback(available=False, status="unavailable"),
            caller_context=_sanitize_configuration_caller_context(
                caller_context,
                known_secrets=self.sensitive_values,
            ),
            contract_version=OPERATIONAL_PLAN_CONTRACT_VERSION,
            plan_family="operational_administration",
            operational=operational,
            execution_outcome="not_applied",
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        self._supersede_prior(plan)
        self._record(
            plan,
            f"{operation.value}_plan_created",
            "success",
        )
        return {
            "status": "awaiting_approval",
            "proposal_only": True,
            "provider_dispatch_occurred": False,
            "plan": self._public(plan, include_configs=False),
        }

    async def create_plan(
        self,
        *,
        title: str,
        description: str,
        operation: str,
        automation_id: str,
        proposed_config: dict[str, Any],
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            change_operation = ChangeOperation(operation)
        except ValueError as exc:
            raise GovernanceError(ErrorCode.UNSUPPORTED_CHANGE_OPERATION) from exc
        expiration_minutes = max(5, min(int(expiration_minutes), 1440))
        valid, errors, warnings = validate_automation(automation_id, proposed_config)
        encoded_proposal = json.dumps(proposed_config, default=str)
        if any(secret in encoded_proposal for secret in self.sensitive_values):
            raise GovernanceError(
                ErrorCode.AUTOMATION_VALIDATION_FAILED,
                details={"validation_errors": ["The proposal contains prohibited sensitive data."]},
            )
        if any(
            "cannot be persisted" in error
            for error in errors
        ):
            raise GovernanceError(
                ErrorCode.AUTOMATION_VALIDATION_FAILED,
                details={"validation_errors": ["The proposal contains prohibited sensitive data."]},
            )
        # HAMCP-191 H1: every caller-supplied field this plan persists passes
        # the strict sanitizer before any Home Assistant read or persistence.
        # The stored-plan re-scan (D11) tolerates marker-shaped text, so it
        # cannot be the creation gate.  The persisted (truncated) text is
        # checked as well as the full input.  H1g: the automation identifier
        # becomes the plan target and is echoed, so it is checked here too,
        # before the Home Assistant read; an invalid identifier is persisted
        # as a validation-failed plan, so schema rejection is not a gate.
        if errors_found := persistence_safety_errors(
            {
                "automation_id": automation_id,
                "plan_title": title,
                "plan_description": description,
                "persisted_text": [title[:160], description[:1000]],
                "proposed_config": proposed_config,
            },
            self.sensitive_values,
        ):
            raise GovernanceError(
                ErrorCode.AUTOMATION_VALIDATION_FAILED,
                details=self._creation_refusal(
                    errors_found,
                    "The proposal contains prohibited sensitive data.",
                    **self._identifier_details(resource_id=automation_id),
                ),
            )
        current = await self.gateway.get(automation_id) if valid else None
        if current is not None and (
            errors_found := persistence_safety_errors(current, self.sensitive_values)
        ):
            # The before-value is persisted verbatim and returned in the plan.
            raise GovernanceError(
                ErrorCode.AUTOMATION_VALIDATION_FAILED,
                details={
                    "resource_id": automation_id,
                    **self._creation_refusal(
                        errors_found,
                        "The current automation contains prohibited "
                        "sensitive data and cannot be persisted in a "
                        "change plan.",
                    ),
                },
            )
        failure_code = ErrorCode.AUTOMATION_VALIDATION_FAILED
        if valid and change_operation == ChangeOperation.CREATE_AUTOMATION and current is not None:
            errors.append("automation_id already exists")
            valid = False
            failure_code = ErrorCode.CONFIGURATION_CONFLICT
        if valid and change_operation == ChangeOperation.UPDATE_AUTOMATION and current is None:
            errors.append("automation_id does not exist")
            valid = False
            failure_code = ErrorCode.AUTOMATION_NOT_FOUND

        normalized_proposed = normalize_automation(proposed_config) or {}
        normalized_current = normalize_automation(current)
        diff = structured_diff(current, proposed_config)
        if valid and change_operation == ChangeOperation.UPDATE_AUTOMATION and not diff["has_changes"]:
            return {
                "outcome": "no_change",
                "plan_created": False,
                "target_type": "automation",
                "target_id": automation_id,
                "dry_run_results": diff,
                "apply_allowed": False,
            }

        now = self.now()
        risk = classify_risk(change_operation, diff, proposed_config)
        plan = ChangePlan(
            plan_id=self._new_id(),
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=expiration_minutes)).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL if valid else PlanStatus.VALIDATION_FAILED,
            title=title[:160],
            description=description[:1000],
            requested_by=current_caller_id(),
            target=ChangeTarget("automation", automation_id),
            operation=change_operation,
            proposed_config=proposed_config,
            current_config=current,
            normalized_proposed_config=normalized_proposed,
            normalized_current_config=normalized_current,
            current_state_fingerprint=state_fingerprint(current),
            proposed_config_hash=stable_hash(normalized_proposed),
            risk=risk,
            normalization_version=AUTOMATION_NORMALIZATION_VERSION,
            warnings=warnings,
            validation_results={"valid": valid, "errors": errors},
            dry_run_results=diff,
            rollback=ChangeRollback(
                available=False,
                status=("not_yet_available" if change_operation == ChangeOperation.UPDATE_AUTOMATION else "unavailable_for_create"),
            ),
            caller_context=_sanitize_configuration_caller_context(
                caller_context, known_secrets=self.sensitive_values
            ),
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        self._record(
            plan,
            "change_plan_created" if valid else "change_plan_validation_failed",
            "success" if valid else "failure",
            error_code=None if valid else failure_code.value,
        )
        self._supersede_prior(plan)
        if not valid:
            raise GovernanceError(
                failure_code,
                details={"resource_id": plan.plan_id, "validation_errors": errors},
            )
        return self._public(plan)

    def _dashboard_changed_sensitive_paths(self, proposal: Any) -> list[str]:
        """Pointers of the sensitive values a dashboard plan would change.

        Pointers the shared detector would flag are withheld; the list is
        bounded and never carries a value.
        """

        compilation = proposal.compilation
        found: list[str] = []
        for effect in compilation.effects:
            for pointer in effect_sensitive_paths(
                effect,
                current=proposal.raw_evidence.configuration,
                resulting=compilation.resulting_configuration,
            ):
                if pointer not in found:
                    found.append(pointer)
        shown = [
            pointer
            for pointer in found
            if not persistence_safety_errors(pointer, self.sensitive_values)
        ]
        if found and not shown:
            shown = ["*"]
        return shown[:MAX_SENSITIVE_PATHS]

    async def create_dashboard_update_plan(
        self,
        *,
        title: str,
        description: str,
        url_path: str,
        patch_operations: list[dict[str, Any]],
        expiration_minutes: int = 120,
    ) -> dict[str, Any]:
        """Create one externally approved update for an existing dashboard."""

        if (
            self.dashboard_gateway is None
            or self.dashboard_artifacts is None
        ):
            raise GovernanceError(
                ErrorCode.UPSTREAM_DASHBOARD_NOT_CONFIGURED
            )
        # HAMCP-191 H1/M2: the caller's title, description, patch values,
        # dashboard url_path and caller ID are persisted with the plan and
        # its artifact, so they pass the strict sanitizer before any Home
        # Assistant read or persistence.
        if persistence_safety_errors(
            {
                "plan_title": title,
                "plan_description": description,
                "patch_operations": patch_operations,
                "url_path": url_path,
                "requested_by": current_caller_id(),
            },
            self.sensitive_values,
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={"reason": "dashboard_contains_prohibited_sensitive_data"},
            )
        reader = _MeasuredDashboardReader(self.dashboard_gateway)
        try:
            proposal = await build_dashboard_update(
                reader=reader,
                url_path=url_path,
                operations=patch_operations,
                title=title,
                description=description,
                expiration_minutes=expiration_minutes,
                requested_by=current_caller_id(),
                now=self.now(),
                plan_id=self._new_id(),
            )
        except RiskAnalysisError as exc:
            # HAMCP-337: a genuine risk-analysis refusal names its rule and
            # the structural card path only (fixed tokens, counts and list
            # indexes), never a configuration value.
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={**exc.diagnostic_details(), "reason": exc.code},
            ) from None
        except ProviderAuthorityUnavailableError:
            # The getter answered but the write dependencies were not
            # admitted; this is not a property of the dashboard configuration.
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={"reason": "dashboard_provider_not_admitted"},
            ) from None
        except DashboardFoundationError as exc:
            details = {"reason": exc.code}
            # HAMCP-548: a pre-read bound is named like a compiler limit.
            if is_compiler_limit_refusal(exc) or is_preread_bound_refusal(exc):
                details = {**exc.diagnostic_details(), "reason": exc.code}
            elif (bound := json_bound_of(exc)) is not None:
                # HAMCP-548 (A2a): a shared JSON node or depth bound the
                # planner hits is named with its limit. The planner does not
                # measure the count, so ``observed`` is omitted, as the F3
                # contract omits every unmeasured value, and a closed note
                # says so.
                details = {
                    "reason": exc.code,
                    "dashboard_error_code": exc.code,
                    "constraint": f"planning_json_{bound[0]}",
                    "limit": bound[1],
                    "stage": "planning",
                    "observed_status": "not_measured_at_plan_time",
                }
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details=details,
            ) from None
        except GovernanceError:
            raise
        except DashboardProviderError as exc:
            category = exc.details.get("failure_category")
            if category in DASHBOARD_ADMISSION_REFUSAL_CATEGORIES:
                # Not admitted: not a transient outage, so not retryable.
                raise GovernanceError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    details={"reason": "dashboard_provider_not_admitted"},
                ) from None
            if category == "response_too_large":
                # HAMCP-291: the pre-read itself exceeds the response limit.
                # Name that exact refusal and its sizes; a retry of the same
                # plan cannot succeed.
                details = {"reason": "dashboard_read_exceeds_response_limit"}
                for key in ("estimated_serialized_size", "response_limit"):
                    if type(exc.details.get(key)) is int:
                        details[key] = exc.details[key]
                raise GovernanceError(
                    ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE,
                    details=details,
                ) from None
            # HAMCP-291: any other provider failure keeps its closed
            # category, so the refusal no longer hides the real cause.
            details = {"reason": "dashboard_provider_identity_unavailable"}
            if isinstance(category, str):
                details["failure_category"] = category
            raise GovernanceError(
                ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                details=details,
            ) from exc
        except Exception as exc:
            raise GovernanceError(
                ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                details={"reason": "dashboard_provider_identity_unavailable"},
            ) from exc

        if persistence_safety_errors(
            proposal.raw_evidence.configuration, self.sensitive_values
        ) or persistence_safety_errors(
            proposal.compilation.resulting_configuration,
            self.sensitive_values,
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={"reason": "dashboard_contains_prohibited_sensitive_data"},
            )
        # HAMCP-477: the dashboard sensitivity rule over every value an
        # operation adds, replaces or removes. The approval projection holds
        # each exact before/after value, so a credential under a key the
        # shared detector does not name is refused here, before any plan,
        # artifact or write. The refusal names JSON pointers, never values.
        flagged = self._dashboard_changed_sensitive_paths(proposal)
        if flagged:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "reason": "dashboard_contains_prohibited_sensitive_data",
                    "sensitive_paths": flagged,
                },
            )
        # HAMCP-273: the apply reads the resulting configuration back through
        # the same response limit. Refuse a plan whose read-back, measured at
        # plan time, the limit would refuse. This is the plan-time measure: the
        # apply-time read can be larger by the request-id length difference
        # (at most 120 characters) plus the upstream-warning, withheld-count
        # and redaction differences disclosed for HAMCP-273, so a plan near
        # the limit can still be applied and then end unverified.
        response_limit = getattr(self.dashboard_gateway, "response_limit", None)
        envelope_size = getattr(reader.preread_result, "response_envelope_size", None)
        if type(response_limit) is int and type(envelope_size) is int:
            read_back_size = _dashboard_read_back_size(
                envelope_size, proposal.compilation.resulting_configuration
            )
            if read_back_size > response_limit:
                raise GovernanceError(
                    ErrorCode.UPSTREAM_DASHBOARD_RESPONSE_TOO_LARGE,
                    details={
                        "reason": "dashboard_read_back_exceeds_response_limit",
                        "estimated_serialized_size": read_back_size,
                        "response_limit": response_limit,
                    },
                )
        try:
            approval_projection = build_dashboard_approval_projection(
                proposal.compilation,
                known_secrets=tuple(self.sensitive_values),
            )
        except DashboardFoundationError as exc:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details=exc.diagnostic_details(),
            ) from None
        public_projection = public_proposal_projection(proposal)
        # HAMCP-191 D4: the semantic diff's withheld-value preview is
        # Engineering's own marker, kept by object identity only.
        review_registry = ReferenceMarkerRegistry()
        review_registry.register_output(REDACTED_PREVIEW)
        # HAMCP-292: every projected string stays whole up to its reviewed
        # input bound (description 2,000, patch path 1,024, title 160). A
        # shorter cut appended Engineering's own truncation suffix, which the
        # strict creation gate then refused as a marker collision.
        sanitation = sanitize_untrusted_data(
            public_projection,
            known_secrets=self.sensitive_values,
            max_string=max(
                MAX_DESCRIPTION_CHARS, MAX_POINTER_CHARS, MAX_TITLE_CHARS
            ),
            registry=review_registry,
        )
        if sanitation.failed_closed:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={"reason": "dashboard_review_projection_unsafe"},
            )
        public_projection = sanitation.value
        if not isinstance(public_projection, dict):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        # This complete projection is private approval evidence. Contract-v3
        # MCP plan output strips proposed_config, while the authenticated
        # review page renders every exact declared before/after value inertly.
        public_projection["approval_projection"] = approval_projection
        # HAMCP-191 M2: the artifact is written only after the complete new
        # plan passes the strict creation gate, so a refused plan leaves no
        # artifact behind. The plan binds the payload hash the store computes.
        # HAMCP-548: the store's bounds are measured first and named.
        artifact_payload_sha256 = _measured_dashboard_artifact_payload_sha256(
            proposal
        )

        elevated = proposal.risk.manual_review_required or (
            proposal.risk.disposition.value != "standard_review"
        )
        risk = ChangeRiskAssessment(
            level=RiskLevel.HIGH if elevated else RiskLevel.MEDIUM,
            reasons=[
                "Dashboard configuration is a persistent administrative write.",
                "Home Assistant dashboard save is not compare-and-save atomic.",
                *(
                    ["Dashboard action changes require elevated review."]
                    if elevated
                    else []
                ),
            ],
            apply_allowed=True,
            evidence=[
                {
                    "field": "operation",
                    "trigger": "governed_existing_dashboard_update",
                },
                {
                    "field": "concurrency",
                    "trigger": "operator_accepted_non_atomic_dashboard_save",
                },
            ],
            warnings=[
                "Do not edit this dashboard in Home Assistant while the approved update is executing.",
                "A concurrent external edit in the provider read/save gap can be overwritten without detection.",
                "Automatic rollback is unavailable; recovery is readback-only.",
            ],
        )
        baseline = {
            "artifact_schema": ARTIFACT_SCHEMA,
            "artifact_payload_sha256": artifact_payload_sha256,
            "proposal_sha256": proposal.proposal_sha256,
            "current_upstream_config_hash": (
                proposal.raw_evidence.upstream_config_hash
            ),
            "current_engineering_sha256": (
                proposal.raw_evidence.engineering_config_sha256
            ),
            "resulting_upstream_config_hash": (
                proposal.compilation.resulting_upstream_config_hash
            ),
            "resulting_engineering_sha256": (
                proposal.compilation.resulting_sha256
            ),
            "canonical_patch_sha256": (
                proposal.compilation.canonical_patch_sha256
            ),
            "semantic_diff_sha256": (
                proposal.semantic_diff.semantic_diff_sha256
            ),
            "approval_projection_sha256": (
                approval_projection["binding"]["projection_sha256"]
            ),
            "compatibility_entry": (
                proposal.raw_evidence.compatibility_entry
            ),
            "upstream_version": proposal.raw_evidence.upstream_version,
            "protocol_version": proposal.raw_evidence.protocol_version,
            "storage_mode_confirmed": True,
            "non_atomic": True,
            "operator_policy": "bounded_dashboard_update_non_atomic_v1",
            "dashboard_operational_identity": asdict(
                proposal.raw_evidence.operational_identity
            ),
            "dashboard_provider_identity_hash": (
                proposal.raw_evidence.operational_identity.evidence_hash
            ),
        }
        operational = OperationalPlanDetails(
            schema_version=1,
            family="dashboard_update",
            operation=ChangeOperation.UPDATE_DASHBOARD.value,
            requested_name=url_path,
            provider=NATIVE_DASHBOARD_PROVIDER,
            provider_capability_evidence={
                "tool": NATIVE_SETTER_COMMAND,
                "compatibility_entry": proposal.provider_admission.compatibility_entry,
                "provider_contract_hash": proposal.provider_admission.provider_contract_hash,
                "dashboard_provider_identity_hash": (
                    proposal.raw_evidence.operational_identity.evidence_hash
                ),
                "classification": "persistent_write",
                "argument_model": NATIVE_DASHBOARD_ARGUMENT_MODEL,
                "fallback": "none",
            },
            expected_effects=[
                "Update exactly one existing storage-mode dashboard.",
                "Apply only the approved bounded JSON Pointer patch result.",
                "Preserve every undeclared dashboard field.",
            ],
            preconditions=[
                "The target remains one exact storage-mode dashboard.",
                "The complete preread hashes still match while the dashboard lock is held.",
                "The compiled Core dashboard save capability remains admitted.",
                "The external administrator approval remains bound to this plan hash.",
            ],
            verification_contract={
                "model": "f3-dashboard-exact-reread-v1",
                "exact_full_configuration_match": True,
                "declared_patch_effects_required": True,
                "undeclared_fields_preserved": True,
                "no_blind_redispatch": True,
                "non_atomic": True,
            },
            baseline=baseline,
            dispatch={
                "attempt_count": 0,
                "dispatched": False,
                "request_id": None,
                "attempted_at": None,
            },
            verification=RecoveryVerification(),
            limitations=list(risk.warnings),
            rollback_available=False,
        )
        plan = ChangePlan(
            plan_id=proposal.plan_id,
            plan_version=1,
            created_at=proposal.created_at,
            updated_at=proposal.created_at,
            expires_at=proposal.expires_at,
            status=PlanStatus.AWAITING_APPROVAL,
            title=proposal.title,
            description=proposal.description,
            requested_by=current_caller_id(),
            target=ChangeTarget("dashboard", url_path),
            operation=ChangeOperation.UPDATE_DASHBOARD,
            proposed_config={"dashboard_update": public_projection},
            current_config=None,
            normalized_proposed_config={
                "proposal_sha256": proposal.proposal_sha256,
                "resulting_sha256": proposal.compilation.resulting_sha256,
            },
            normalized_current_config=None,
            current_state_fingerprint=(
                proposal.raw_evidence.engineering_config_sha256
            ),
            proposed_config_hash=proposal.compilation.resulting_sha256,
            risk=risk,
            normalization_version=1,
            warnings=list(risk.warnings),
            validation_results={
                "valid": True,
                "planning_write_performed": False,
                "storage_mode_confirmed": True,
                "exact_provider_contract_admitted": True,
                "operator_non_atomic_policy_accepted": True,
                "approval_projection_complete": True,
            },
            dry_run_results={
                "provider_dispatch_occurred": False,
                "patch_operation_count": len(proposal.compilation.operations),
                "semantic_leaf_change_count": (
                    proposal.compilation.semantic_leaf_change_count
                ),
                "semantic_diff": public_projection.get("semantic_diff"),
                "approval_projection_sha256": (
                    approval_projection["binding"]["projection_sha256"]
                ),
                "non_atomic": True,
            },
            rollback=ChangeRollback(available=False, status="unavailable"),
            caller_context={},
            contract_version=OPERATIONAL_PLAN_CONTRACT_VERSION,
            plan_family="dashboard_update",
            operational=operational,
            execution_outcome="not_applied",
        )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        self._require_strict_new_plan(plan)
        try:
            artifact = self.dashboard_artifacts.create(proposal)
        except DashboardFoundationError:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from None
        if (artifact.schema, artifact.payload_sha256) != (
            ARTIFACT_SCHEMA,
            artifact_payload_sha256,
        ):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        self._record(plan, "dashboard_update_plan_created", "success")
        self._supersede_prior(plan)
        return self._public(plan)

    async def create_configuration_plan(
        self,
        *,
        title: str,
        description: str,
        operations: list[dict[str, Any]],
        expiration_minutes: int = 120,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create one immutable, ordered contract-v2 configuration plan."""
        storage_helper = self._storage_helper_planning_target(operations)
        if storage_helper is None:
            return await self._create_configuration_plan(
                title=title, description=description, operations=operations,
                expiration_minutes=expiration_minutes,
                caller_context=caller_context,
            )
        # HAMCP-346 section 5.3: admission was checked first; the one
        # exact-target lease covers the builder's read and its persistence.
        lease = self._storage_helper_configuration_planning_lease(*storage_helper)
        async with lease:
            return await self._create_configuration_plan(
                title=title, description=description, operations=operations,
                expiration_minutes=expiration_minutes,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _storage_helper_planning_target(
        self, operations: Any
    ) -> tuple[str, str] | None:
        """Return the one helper type and target a HAMCP-346 plan leases.

        ``None`` when no raw operation names a new helper type.  Otherwise
        admission is checked before anything else, and the plan must hold
        exactly that one operation (section 5.3).
        """

        helper_types = storage_helper_operation_types(operations)
        if not helper_types:
            return None
        for helper_type in helper_types:
            self._storage_helper_configuration_core(helper_type)
        target_id = operations[0].get("target_id") if len(operations) == 1 else None
        if not isinstance(target_id, str) or not target_id:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        STORAGE_HELPER_SINGLE_OPERATION_ERROR.format(
                            helper_type=helper_types[0]
                        )
                        if len(operations) != 1
                        else "target_id must be a non-empty string"
                    ]
                },
            )
        return operations[0]["helper_type"], target_id

    async def create_entity_metadata_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan one governed entity registry metadata update (HAMCP-069A-1).

        Input is validated before any Home Assistant read.  A request that
        changes nothing returns the bounded no-change result without storing
        a plan.  Otherwise one single-operation contract-v2 configuration
        plan is created; nothing is dispatched here.
        """

        try:
            request = entity_metadata_planning.validate_request(arguments)
            if self.entity_metadata_gateway is None:
                raise entity_metadata_planning.EntityMetadataRefusal(
                    "entity_metadata_provider_unavailable", kind="unavailable"
                )
            prepared = await entity_metadata_planning.prepare(
                self.entity_metadata_gateway,
                self.entity_metadata_snapshot_reader,
                request,
                global_reader=self.global_reference_snapshot_reader,
            )
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, arguments) from None
        if prepared.no_change is not None:
            return prepared.no_change
        return await self._create_configuration_plan(
            title=f"Entity metadata: {request.entity_id}",
            description=(
                "Update entity registry metadata for "
                f"{request.entity_id}: {', '.join(prepared.touched)}."
            ),
            operations=[
                {
                    "operation_id": "entity_metadata",
                    "resource_type": ENTITY_METADATA_RESOURCE_TYPE,
                    "action": "update",
                    "target_id": request.entity_id,
                    "proposed_config": prepared.final,
                }
            ],
            expiration_minutes=request.expiration_minutes,
            caller_context=caller_context,
            _entity_metadata_context=prepared,
        )

    async def create_entity_availability_exposure_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan governed entity enable/disable or exposure (HAMCP-069B).

        Input is validated before any Home Assistant read.  One plan holds
        one operation over 1-8 entities; every child is one exact
        update-only registry or exposure write.  Nothing is dispatched here.
        """

        try:
            request = entity_availability_exposure_planning.validate_request(
                arguments
            )
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        # HAMCP-069B M1: admission is enforced here first, before any Home
        # Assistant read and before persistence, in addition to the MCP
        # gateway and F3 gates.  Unadmitted planning reads nothing and
        # stores nothing.
        lease = self._availability_exposure_planning_lease(request)
        async with lease:
            try:
                if self.entity_availability_exposure_gateway is None:
                    raise entity_metadata_planning.EntityMetadataRefusal(
                        "entity_availability_exposure_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await entity_availability_exposure_planning.prepare(
                    self.entity_availability_exposure_gateway,
                    self.entity_availability_exposure_snapshot_reader,
                    request,
                    global_reader=self.global_reference_snapshot_reader,
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(exc, {}) from None
            lease.require_current()
            return await self._create_availability_exposure_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _availability_exposure_core(self, resource_type: str) -> Any:
        """Return Core only if it admits ``resource_type``'s profile, else refuse.

        Fails closed when no F3 runtime or Core runtime is composed: the 069B
        resource types are admitted only by an owner-signed registry.
        """

        from ..f3_runtime.runtime import ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS

        profile = ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS[resource_type][-1]
        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((profile,)).get("available") is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": entity_availability_exposure.PENDING_ADMISSION_REASON,
                    "reason_code": entity_availability_exposure.PENDING_ADMISSION_REASON,
                    "resource_type": resource_type,
                    "core_capability": profile,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _availability_exposure_planning_lease(self, request: Any) -> Any:
        """Hold exact-target Core authority across one fresh 069B planning."""

        from ..f3_runtime.runtime import (
            ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS,
            _rollback_planning_lease,
        )

        core = self._availability_exposure_core(request.resource_type)
        return _rollback_planning_lease(
            core,
            ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS[request.resource_type],
            target={
                "target_type": request.resource_type,
                "target_id": ",".join(sorted(request.entity_ids)),
            },
        )

    async def _create_availability_exposure_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        title: str | None = None,
        description: str | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        request = prepared.request
        # Every 069B persistence path re-checks admission and must hold a
        # current Core lease; neither ever depends on the caller alone.
        self._availability_exposure_core(request.resource_type)
        if _before_persist is None:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        entity_ids = [item.entity_id for item in prepared.items]
        target = (
            f" for {request.assistant}" if request.assistant is not None else ""
        )
        return await self._create_configuration_plan(
            title=(
                title
                or f"Entity {request.operation}{target}: {len(entity_ids)} entities"
            )[:160],
            description=(
                description
                or f"{request.operation.capitalize()}{target}: "
                + ", ".join(entity_ids)
                + "."
            ),
            operations=[
                {
                    "operation_id": item.operation_id,
                    "resource_type": item.resource_type,
                    "action": "update",
                    "target_id": item.entity_id,
                    "proposed_config": item.final,
                }
                for item in prepared.items
            ],
            expiration_minutes=request.expiration_minutes,
            caller_context=caller_context,
            _availability_exposure_context=prepared,
            _before_persist=_before_persist,
        )

    async def create_label_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan governed label create/edit plus entity assignment (HAMCP-165).

        Admission is checked first: while ``core.label_registry_operation``
        is not admitted by the signed registry the request is refused
        ``pending_signed_registry_admission`` before validation, before any
        Home Assistant read and before persistence.  Admitted planning lists
        the label registry, prepares each entity assignment child through the
        signed 069A path, and stores one ordered plan; nothing dispatches.
        """

        self._label_core()
        try:
            request = label_registry_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        lease = self._label_planning_lease(arguments, request)
        async with lease:
            try:
                if self.label_registry_gateway is None or (
                    request.entity_ids and self.entity_metadata_gateway is None
                ):
                    raise entity_metadata_planning.EntityMetadataRefusal(
                        "label_registry_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await label_registry_planning.prepare(
                    self.label_registry_gateway,
                    self.entity_metadata_gateway,
                    self.entity_metadata_snapshot_reader,
                    request,
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(exc, {}) from None
            lease.require_current()
            return await self._create_label_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _label_core(self) -> Any:
        """Return Core only if it admits the label profile, else refuse.

        Fails closed when no F3 runtime or Core runtime is composed: the
        label profile is admitted only by an owner-signed registry.
        """

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((label_registry.CORE_CAPABILITY,)).get(
                    "available"
                )
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": label_registry.PENDING_ADMISSION_REASON,
                    "reason_code": label_registry.PENDING_ADMISSION_REASON,
                    "resource_type": label_registry.LABEL_RESOURCE_TYPE,
                    "core_capability": label_registry.CORE_CAPABILITY,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _label_planning_lease(self, arguments: Any, request: Any) -> Any:
        """Hold the gateway's exact Core requirements and target for planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease
        from ..ha_core_readmission.routes import (
            LABEL_TOOL,
            static_tool_requirements,
        )

        core = self._label_core()
        return _rollback_planning_lease(
            core,
            static_tool_requirements(LABEL_TOOL, arguments),
            target={
                "target_type": label_registry.LABEL_RESOURCE_TYPE,
                "target_id": ",".join(sorted(request.label_ids)),
            },
        )

    async def _create_label_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Persistence re-checks admission and must hold a current Core lease.
        self._label_core()
        if _before_persist is None:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        labels = [
            item.target_id
            for item in prepared.items
            if item.resource_type == label_registry.LABEL_RESOURCE_TYPE
        ]
        entities = [
            item.target_id
            for item in prepared.items
            if item.resource_type == ENTITY_METADATA_RESOURCE_TYPE
        ]
        description = "Label create/edit: " + ", ".join(labels) + "."
        if entities:
            description += " Assign to: " + ", ".join(entities) + "."
        return await self._create_configuration_plan(
            title=("Labels: " + ", ".join(labels))[:160],
            description=description,
            operations=prepared.operations(),
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _label_context=prepared,
            _before_persist=_before_persist,
        )

    def _require_dormant_profile_admission(
        self,
        operations: Any,
        *,
        label_context: Any | None,
        availability_exposure_context: Any | None,
        helper_options_context: Any | None = None,
        dashboard_metadata_context: Any | None = None,
        scene_configuration_context: Any | None = None,
    ) -> bool:
        """HAMCP-165 review1 M1: admission first in the lowest builder.

        A label or 069B resource type, named by a prepared context or by any
        raw operation (including the generic configuration route), is refused
        ``pending_signed_registry_admission`` before validation, before any
        Home Assistant read and before anything is stored.  Returns whether
        the request involves a dormant profile at all.
        """

        resource_types = {
            item.get("resource_type")
            for item in (operations if isinstance(operations, list) else [])
            if isinstance(item, dict) and isinstance(item.get("resource_type"), str)
        }
        label = (
            label_context is not None
            or label_registry.LABEL_RESOURCE_TYPE in resource_types
        )
        availability_exposure = resource_types & set(
            entity_availability_exposure.RESOURCE_TYPES
        )
        if availability_exposure_context is not None:
            availability_exposure.add(
                availability_exposure_context.request.resource_type
            )
        # HAMCP-232: the options resource type, prepared or raw.
        helper_options = (
            helper_options_context is not None
            or helper_options_contract.RESOURCE_TYPE in resource_types
        )
        # HAMCP-106: the dashboard metadata resource type, prepared or raw.
        dashboard_metadata = (
            dashboard_metadata_context is not None
            or dashboard_metadata_contract.RESOURCE_TYPE in resource_types
        )
        # HAMCP-071: the scene configuration resource type, prepared or raw.
        scene_configuration = (
            scene_configuration_context is not None
            or scene_configuration_contract.RESOURCE_TYPE in resource_types
        )
        # HAMCP-329/298: a scene create or delete is admitted only by the
        # separate create/delete profile, never by the update profile.
        scene_actions = {
            item.get("action")
            for item in (operations if isinstance(operations, list) else [])
            if isinstance(item, dict)
            and item.get("resource_type") == scene_configuration_contract.RESOURCE_TYPE
        }
        if scene_configuration_context is not None:
            scene_actions.add(
                getattr(scene_configuration_context.request, "action", "update")
            )
        if helper_options:
            self._helper_options_core()
        if dashboard_metadata:
            self._dashboard_metadata_core()
        if scene_configuration:
            if scene_configuration_contract.CREATE_ACTION in scene_actions:
                self._scene_create_core()
            if created_object_delete.ACTION in scene_actions:
                self._created_object_delete_core(
                    scene_configuration_contract.RESOURCE_TYPE
                )
            if scene_actions - {
                scene_configuration_contract.CREATE_ACTION,
                created_object_delete.ACTION,
            } or not scene_actions:
                self._scene_configuration_core()
        if label:
            self._label_core()
        for resource_type in sorted(availability_exposure):
            self._availability_exposure_core(resource_type)
        # HAMCP-346: a raw helper operation naming one of the six update-only
        # helper types, on any route, needs the storage helper profile.
        storage_helpers = storage_helper_operation_types(operations)
        for helper_type in storage_helpers:
            self._storage_helper_configuration_core(helper_type)
        return (
            label
            or bool(availability_exposure)
            or helper_options
            or dashboard_metadata
            or scene_configuration
            or bool(storage_helpers)
        )

    async def create_helper_options_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan governed options edits of 1-8 config-entry helpers (HAMCP-232).

        Admission of the runtime-only
        ``core.config_entry_helper_options_operation`` profile is enforced
        first, before input validation, any read and any persistence;
        unadmitted planning reads nothing and stores nothing.  Planning then
        opens and aborts each exact entry's options flow (OD-1) inside the
        Core lease.  Nothing is dispatched.
        """

        self._helper_options_core()
        try:
            request = helper_options_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        lease = self._helper_options_planning_lease(request.lease_target_id)
        async with lease:
            try:
                if self.helper_options_gateway is None:
                    raise helper_options_planning.Refusal(
                        "helper_options_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await helper_options_planning.prepare(
                    self.helper_options_gateway,
                    request,
                    global_reader=self.global_reference_snapshot_reader,
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(exc, {}) from None
            lease.require_current()
            return await self._create_helper_options_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _helper_options_core(self) -> Any:
        """Return Core only if a signed registry admits the options profile."""

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((helper_options_contract.PROFILE,)).get(
                    "available"
                )
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": helper_options_contract.PENDING_ADMISSION_REASON,
                    "reason_code": helper_options_contract.PENDING_ADMISSION_REASON,
                    "resource_type": helper_options_contract.RESOURCE_TYPE,
                    "core_capability": helper_options_contract.PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _helper_options_planning_lease(self, target_id: str) -> Any:
        """Hold exact-target Core authority across one options planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = self._helper_options_core()
        return _rollback_planning_lease(
            core,
            ("core.dependency_helper_planning", helper_options_contract.PROFILE),
            target={
                "target_type": helper_options_contract.RESOURCE_TYPE,
                "target_id": target_id,
            },
        )

    async def _create_helper_options_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Every options persistence path re-checks admission and must hold a
        # current Core lease; neither ever depends on the caller alone.
        self._helper_options_core()
        if _before_persist is None:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        count = len(prepared.items)
        domain = prepared.items[0].domain if prepared.items else "helper"
        verb = (
            "Restore"
            if isinstance(caller_context, dict)
            and "rollback_source_plan_id" in caller_context
            else "Edit"
        )
        return await self._create_configuration_plan(
            title=(
                f"{verb} options of {count} {domain} helper"
                + ("" if count == 1 else "s")
            )[:160],
            description=(
                f"{verb} options: "
                + ", ".join(
                    f"{item.entity_id} ({', '.join(item.intent[helper_options_contract.INTENT_KEY]['requested'])})"
                    for item in prepared.items
                )
                + f". Reason: {prepared.request.reason}"
            )[:2000],
            operations=[
                {
                    "operation_id": item.operation_id,
                    "resource_type": helper_options_contract.RESOURCE_TYPE,
                    "action": helper_options_contract.ACTION,
                    "target_id": item.entry_id,
                    "proposed_config": deepcopy(item.intent),
                }
                for item in prepared.items
            ],
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _helper_options_context=prepared,
            _before_persist=_before_persist,
        )

    async def create_dashboard_metadata_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan one governed dashboard metadata update (HAMCP-106).

        Admission of the runtime-only ``core.dashboard_metadata_operation``
        profile is enforced first, before input validation, any read and any
        persistence; unadmitted planning reads nothing and stores nothing.
        Input is then validated before any Home Assistant read; planning
        reads the dashboard list and the content fingerprint inside the
        exact-target Core lease.  A request that changes nothing is refused
        with a truthful no-change reason.  Nothing is dispatched.
        """

        self._dashboard_metadata_core()
        try:
            request = dashboard_metadata_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        lease = self._dashboard_metadata_planning_lease(request.lease_target_id)
        async with lease:
            try:
                if self.dashboard_metadata_gateway is None:
                    raise dashboard_metadata_planning.Refusal(
                        "dashboard_metadata_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await dashboard_metadata_planning.prepare(
                    self.dashboard_metadata_gateway, request
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(
                    exc, {"url_path": request.url_path}
                ) from None
            lease.require_current()
            return await self._create_dashboard_metadata_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _dashboard_metadata_core(self) -> Any:
        """Return Core only if a signed registry admits the metadata profile."""

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status(
                    (dashboard_metadata_contract.PROFILE,)
                ).get("available")
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": dashboard_metadata_contract.PENDING_ADMISSION_REASON,
                    "reason_code": (
                        dashboard_metadata_contract.PENDING_ADMISSION_REASON
                    ),
                    "resource_type": dashboard_metadata_contract.RESOURCE_TYPE,
                    "core_capability": dashboard_metadata_contract.PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _dashboard_metadata_planning_lease(self, target_id: str) -> Any:
        """Hold exact-target Core authority across one metadata planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = self._dashboard_metadata_core()
        return _rollback_planning_lease(
            core,
            ("core.dashboard_configuration_read", dashboard_metadata_contract.PROFILE),
            target={
                "target_type": dashboard_metadata_contract.RESOURCE_TYPE,
                "target_id": target_id,
            },
        )

    async def _create_dashboard_metadata_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Every metadata persistence path re-checks admission and must hold a
        # current Core lease; neither ever depends on the caller alone.
        self._dashboard_metadata_core()
        if _before_persist is None or len(prepared.items) != 1:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        item = prepared.items[0]
        verb = (
            "Restore"
            if isinstance(caller_context, dict)
            and "rollback_source_plan_id" in caller_context
            else "Update"
        )
        # The untrusted title is never copied into the plan title or
        # description; it is reviewed as data in the field disclosure.
        return await self._create_configuration_plan(
            title=f"{verb} dashboard metadata of {item.url_path}"[:160],
            description=(
                f"{verb} dashboard {item.url_path}: "
                + ", ".join(item.changed)
                + ". Unrequested fields and content are never sent."
            )[:2000],
            operations=[
                {
                    "operation_id": item.operation_id,
                    "resource_type": dashboard_metadata_contract.RESOURCE_TYPE,
                    "action": dashboard_metadata_contract.ACTION,
                    "target_id": item.url_path,
                    "proposed_config": deepcopy(item.proposed),
                }
            ],
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _dashboard_metadata_context=prepared,
            _before_persist=_before_persist,
        )

    async def create_scene_configuration_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan one governed scene configuration update (HAMCP-071).

        Admission of the runtime-only ``core.scene_configuration_operation``
        profile is enforced first, before input validation, any read and any
        persistence; unadmitted planning reads nothing and stores nothing.
        Input is then validated before any Home Assistant read; planning
        reads the stored configuration, the registry entry and the loaded
        scene inside the exact-target Core lease.  A request that changes
        nothing is refused with a truthful no-change reason.  Nothing is
        dispatched and the scene is never activated.
        """

        # HAMCP-329: a create is admitted only by its own runtime-only
        # profile, checked first like the update profile.
        creating = (
            isinstance(arguments, dict)
            and arguments.get("action") == scene_configuration_contract.CREATE_ACTION
        )
        if creating:
            self._scene_create_core()
        else:
            self._scene_configuration_core()
        try:
            request = scene_configuration_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        creating = request.action == scene_configuration_contract.CREATE_ACTION
        lease = (
            self._scene_configuration_planning_lease(
                request.lease_target_id,
                profile=scene_configuration_contract.CREATE_PROFILE,
            )
            if creating
            else self._scene_configuration_planning_lease(request.lease_target_id)
        )
        async with lease:
            try:
                gateway = (
                    self.scene_create_gateway
                    if creating
                    else self.scene_configuration_gateway
                )
                if gateway is None:
                    raise scene_configuration_planning.Refusal(
                        "scene_configuration_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await (
                    scene_configuration_planning.prepare_create(gateway, request)
                    if creating
                    else scene_configuration_planning.prepare(gateway, request)
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(
                    exc, {"config_id": request.config_id}
                ) from None
            lease.require_current()
            return await self._create_scene_configuration_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _scene_configuration_core(self) -> Any:
        """Return Core only if a signed registry admits the scene profile."""

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status(
                    (scene_configuration_contract.PROFILE,)
                ).get("available")
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": scene_configuration_contract.PENDING_ADMISSION_REASON,
                    "reason_code": (
                        scene_configuration_contract.PENDING_ADMISSION_REASON
                    ),
                    "resource_type": scene_configuration_contract.RESOURCE_TYPE,
                    "core_capability": scene_configuration_contract.PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _scene_create_core(self) -> Any:
        """Return Core only if a signed registry admits scene create/delete.

        HAMCP-329/298: ``core.scene_create_delete_operation`` is a separate
        2026.11.0 runtime-only profile; the update profile never admits a
        create or a delete.
        """

        return self._created_object_profile_core(
            created_object_delete.SCENE_PROFILE,
            scene_configuration_contract.RESOURCE_TYPE,
        )

    def _created_object_delete_core(self, resource_type: str) -> Any:
        """Return Core only if the created type's own delete profile is admitted."""

        if resource_type not in created_object_delete.RESOURCE_TYPES:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        return self._created_object_profile_core(
            created_object_delete.profile_for(resource_type), resource_type
        )

    def _created_object_profile_core(self, profile: str, resource_type: str) -> Any:
        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((profile,)).get("available") is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": created_object_delete.PENDING_ADMISSION_REASON,
                    "reason_code": created_object_delete.PENDING_ADMISSION_REASON,
                    "resource_type": resource_type,
                    "core_capability": profile,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _storage_helper_configuration_core(self, helper_type: str) -> Any:
        """Return Core only if a signed registry admits the HAMCP-346 profile.

        The six update-only helper types are admitted only by the runtime-only
        ``core.storage_collection_helper_configuration_operation`` profile;
        until an owner-signed registry names it they are refused
        ``pending_signed_registry_admission`` before any read.
        """

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((STORAGE_HELPER_CONFIGURATION_PROFILE,)).get(
                    "available"
                )
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": "pending_signed_registry_admission",
                    "reason_code": "pending_signed_registry_admission",
                    "resource_type": helper_type,
                    "core_capability": STORAGE_HELPER_CONFIGURATION_PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _storage_helper_configuration_planning_lease(
        self, helper_type: str, target_id: str
    ) -> Any:
        """Hold exact-target Core authority across one HAMCP-346 planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = self._storage_helper_configuration_core(helper_type)
        return _rollback_planning_lease(
            core,
            (STORAGE_HELPER_CONFIGURATION_PROFILE,),
            target={"target_type": helper_type, "target_id": target_id},
        )

    def _scene_configuration_planning_lease(
        self, target_id: str, *, profile: str = scene_configuration_contract.PROFILE
    ) -> Any:
        """Hold exact-target Core authority across one scene planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = (
            self._scene_create_core()
            if profile == scene_configuration_contract.CREATE_PROFILE
            else self._scene_configuration_core()
        )
        return _rollback_planning_lease(
            core,
            (profile,),
            target={
                "target_type": scene_configuration_contract.RESOURCE_TYPE,
                "target_id": target_id,
            },
        )

    async def _create_scene_configuration_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Every scene persistence path re-checks admission and must hold a
        # current Core lease; neither ever depends on the caller alone.
        if _before_persist is None or len(prepared.items) != 1:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        item = prepared.items[0]
        if (
            prepared.request.action == scene_configuration_contract.CREATE_ACTION
        ) != (item.current is None):
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        if item.current is None:
            # HAMCP-329: one absent-id create under the create profile; it is
            # never a restore.
            self._scene_create_core()
            # The only rollback that is a scene create is the recreate of a
            # verified created-scene delete (HAMCP-329 §3.4.3).
            recreating = isinstance(caller_context, dict) and (
                "rollback_source_plan_id" in caller_context
            )
            if recreating and caller_context.get("rollback_model") != (
                created_object_rollback.SCENE_RECREATE_MODEL
            ):
                raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
            verb = "Recreate" if recreating else "Create"
            return await self._create_configuration_plan(
                title=f"{verb} scene configuration {item.config_id}"[:160],
                description=(
                    f"{verb} scene (config id {item.config_id}) with "
                    f"{len(item.proposed['entities'])} member entities. "
                    "Saving does not activate the scene; Home Assistant "
                    "assigns its entity id."
                )[:2000],
                operations=[
                    {
                        "operation_id": item.operation_id,
                        "resource_type": scene_configuration_contract.RESOURCE_TYPE,
                        "action": scene_configuration_contract.CREATE_ACTION,
                        "target_id": item.config_id,
                        "proposed_config": deepcopy(item.proposed),
                    }
                ],
                expiration_minutes=prepared.request.expiration_minutes,
                caller_context=caller_context,
                _scene_configuration_context=prepared,
                _before_persist=_before_persist,
            )
        self._scene_configuration_core()
        verb = (
            "Restore"
            if isinstance(caller_context, dict)
            and "rollback_source_plan_id" in caller_context
            else "Update"
        )
        # The untrusted scene name is never copied into the plan title or
        # description; it is reviewed as data in the field disclosure.
        return await self._create_configuration_plan(
            title=f"{verb} scene configuration {item.config_id}"[:160],
            description=(
                f"{verb} scene {item.current['entity_id']} "
                f"(config id {item.config_id}): "
                + ", ".join(item.changed)
                + ". Saving does not activate the scene; unrequested fields "
                "are sent exactly as stored."
            )[:2000],
            operations=[
                {
                    "operation_id": item.operation_id,
                    "resource_type": scene_configuration_contract.RESOURCE_TYPE,
                    "action": scene_configuration_contract.ACTION,
                    "target_id": item.config_id,
                    "proposed_config": deepcopy(item.proposed),
                }
            ],
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _scene_configuration_context=prepared,
            _before_persist=_before_persist,
        )

    async def create_configuration_delete_plan(
        self,
        arguments: Any,
        *,
        caller_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Plan governed deletion of 1-8 automations or scripts (HAMCP-155).

        Admission of the runtime-only ``core.configuration_delete_operation``
        profile is enforced first, before input validation, any read and any
        persistence; unadmitted planning reads nothing and stores nothing.
        Input is then validated before any Home Assistant read.  Nothing is
        dispatched.
        """

        self._configuration_delete_core()
        try:
            request = configuration_delete_planning.validate_request(arguments)
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self._entity_metadata_refusal_error(exc, {}) from None
        lease = self._configuration_delete_planning_lease(request)
        async with lease:
            try:
                if self.configuration_delete_gateway is None:
                    raise configuration_delete_planning.Refusal(
                        "configuration_delete_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await configuration_delete_planning.prepare(
                    self.configuration_delete_gateway,
                    request,
                    known_secrets=self.sensitive_values,
                    global_reader=self.global_reference_snapshot_reader,
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self._entity_metadata_refusal_error(exc, {}) from None
            lease.require_current()
            return await self._create_configuration_delete_plan(
                prepared,
                caller_context=caller_context,
                _before_persist=lease.require_current,
            )

    def _configuration_delete_core(self) -> Any:
        """Return Core only if a signed registry admits the delete profile.

        Fails closed when no F3 runtime or Core runtime is composed: the
        HAMCP-155 profile is runtime-only and is admitted only by an
        owner-signed registry.
        """

        core = getattr(self.f3_runtime, "core_runtime", None)
        try:
            available = (
                core is not None
                and core.route_status((configuration_delete.PROFILE,)).get(
                    "available"
                )
                is True
            )
        except Exception:
            available = False
        if not available:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": configuration_delete.PENDING_ADMISSION_REASON,
                    "reason_code": configuration_delete.PENDING_ADMISSION_REASON,
                    "resource_type": "configuration_deletion",
                    "core_capability": configuration_delete.PROFILE,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )
        return core

    def _delete_context_core(self, prepared: Any) -> Any:
        """Admit every delete child of a prepared delete context by its type.

        HAMCP-298: an automation or script child needs the HAMCP-155
        profile; a created scene or helper child needs its own created-object
        delete profile.  Admission is checked before any read or persistence.
        """

        items = getattr(prepared, "items", None)
        if not isinstance(items, (tuple, list)) or not items:
            # Not a prepared delete context: the HAMCP-155 admission still
            # runs first, and the exact-context checks refuse it afterwards.
            return self._configuration_delete_core()
        core = None
        for item in items:
            if item.resource_type in created_object_delete.RESOURCE_TYPES:
                core = self._created_object_delete_core(item.resource_type)
            else:
                core = self._configuration_delete_core()
        return core

    def _configuration_delete_planning_lease(self, request: Any) -> Any:
        """Hold exact-target Core authority across one delete planning."""

        from ..f3_runtime.runtime import _rollback_planning_lease

        core = self._configuration_delete_core()
        return _rollback_planning_lease(
            core,
            ("core.dependency_helper_planning", configuration_delete.PROFILE),
            target={
                "target_type": "configuration_deletion",
                "target_id": request.lease_target_id,
            },
        )

    async def _create_configuration_delete_plan(
        self,
        prepared: Any,
        *,
        caller_context: dict[str, Any] | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Every delete persistence path re-checks admission and must hold a
        # current Core lease; neither ever depends on the caller alone.
        self._configuration_delete_core()
        if _before_persist is None:
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        kinds = {item.resource_type for item in prepared.items}
        count = len(prepared.items)
        noun = (
            next(iter(kinds)) if len(kinds) == 1 else "automation/script"
        ) + ("" if count == 1 else "s")
        return await self._create_configuration_plan(
            title=f"Delete {count} {noun}"[:160],
            description=(
                "Delete: "
                + ", ".join(
                    f"{item.resource_type} {item.target_id}"
                    for item in prepared.items
                )
                + f". Reason: {prepared.request.reason}"
            ),
            operations=[
                {
                    "operation_id": item.operation_id,
                    "resource_type": item.resource_type,
                    "action": configuration_delete.ACTION,
                    "target_id": item.target_id,
                    "proposed_config": deepcopy(item.intent),
                }
                for item in prepared.items
            ],
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _configuration_delete_context=prepared,
            _before_persist=_before_persist,
        )

    async def _create_created_object_rollback_plan(
        self,
        prepared: Any,
        *,
        order: list[Any],
        restores: dict[str, str],
        caller_context: dict[str, Any],
        _before_persist: Callable[[], None],
    ) -> dict[str, Any]:
        """HAMCP-298 §3.4.4: one reverse plan of restores and created deletes.

        ``order`` lists, in strict reverse forward order, each restore
        operation (the existing restore child, a generic update) and each
        prepared delete child's operation id.  ``restores`` binds each
        restore to the fingerprint observed inside the caller's lease.
        Supplied only by the F3 created-object rollback route.  A created
        helper child is stored as ``resource_type: helper`` with its
        ``helper_type``, as its create was.
        """

        self._delete_context_core(prepared)
        operations: list[dict[str, Any]] = []
        for entry in order:
            if isinstance(entry, dict):
                operations.append(deepcopy(entry))
                continue
            item = prepared.item(entry)
            operation = {
                "operation_id": item.operation_id,
                "resource_type": created_object_delete_planning.plan_resource_type(
                    item.resource_type
                ),
                "action": configuration_delete.ACTION,
                "target_id": item.target_id,
                "proposed_config": deepcopy(item.intent),
            }
            helper_type = created_object_delete_planning.plan_helper_type(
                item.resource_type
            )
            if helper_type is not None:
                operation["helper_type"] = helper_type
            operations.append(operation)
        return await self._create_configuration_plan(
            title=f"Rollback governed change {caller_context.get('rollback_source_plan_id')}"[:160],
            description=(
                "Separately governed reverse of a verified F3 execution: "
                "restore updated configuration from exact prior evidence and "
                "delete created objects, in strict reverse order. Reason: "
                f"{prepared.request.reason}"
            ),
            operations=operations,
            expiration_minutes=prepared.request.expiration_minutes,
            caller_context=caller_context,
            _configuration_delete_context=prepared,
            _created_object_restores=restores or None,
            _before_persist=_before_persist,
        )

    @staticmethod
    def _entity_metadata_refusal_error(
        exc: Exception, arguments: Any
    ) -> GovernanceError:
        refusal = exc
        kind = getattr(refusal, "kind", "invalid_request")
        code = {
            "permission": ErrorCode.AUTHORIZATION_FAILURE,
            "not_found": ErrorCode.ENTITY_NOT_FOUND,
            "unavailable": ErrorCode.HA_UNAVAILABLE,
            "rollback": ErrorCode.ROLLBACK_NOT_AVAILABLE,
        }.get(kind, ErrorCode.INVALID_REQUEST)
        entity_id = (
            arguments.get("entity_id") if isinstance(arguments, dict) else None
        )
        details: dict[str, Any] = {
            "reason": refusal.reason_code,
            "reason_code": refusal.reason_code,
            "plan_created": False,
            "provider_dispatch_occurred": False,
            **refusal.details,
        }
        if isinstance(entity_id, str) and len(entity_id) <= 255:
            details["resource_id"] = entity_id
        return GovernanceError(code, details=details)

    async def _create_configuration_plan(
        self, *, title: str, description: str, operations: list[dict[str, Any]],
        expiration_minutes: int = 120, caller_context: dict[str, Any] | None = None,
        _rollback_context: dict[str, Any] | None = None,
        _entity_metadata_context: Any | None = None,
        _availability_exposure_context: Any | None = None,
        _label_context: Any | None = None,
        _configuration_delete_context: Any | None = None,
        _helper_options_context: Any | None = None,
        _dashboard_metadata_context: Any | None = None,
        _scene_configuration_context: Any | None = None,
        _created_object_restores: dict[str, str] | None = None,
        _rollback_restore_fingerprints: dict[str, str] | None = None,
        _storage_helper_restore: dict[str, Any] | None = None,
        _storage_helper_restore_fingerprint: str | None = None,
        _before_persist: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Internal builder; only F3's inverse route supplies durable context.

        ``_entity_metadata_context`` is supplied only by
        ``create_entity_metadata_plan`` (and its F3 inverse route).  It admits
        exactly one ``entity_registry_metadata`` update whose current entry,
        final entry and classification were already prepared; the public
        configuration resource set is unchanged.
        ``_availability_exposure_context`` is the HAMCP-069B equivalent from
        ``create_entity_availability_exposure_plan`` (and its F3 inverse
        route): exactly the prepared children, update-only, one resource
        type.
        ``_label_context`` is supplied only by ``create_label_plan``
        (HAMCP-165): exactly the prepared label and entity assignment
        children, in order, and never by a rollback.
        ``_configuration_delete_context`` is supplied only by
        ``create_configuration_delete_plan`` (HAMCP-155): exactly the
        prepared delete children.  Without it ``delete`` is refused, so no
        generic, rollback or internal caller can build a delete.
        ``_helper_options_context`` is supplied only by
        ``create_helper_options_plan`` and its F3 restore route (HAMCP-232):
        exactly the prepared options children, update-only.  Without it the
        options resource type is refused, so no generic caller reaches it.
        ``_dashboard_metadata_context`` is supplied only by
        ``create_dashboard_metadata_plan`` and its F3 restore route
        (HAMCP-106): exactly the one prepared update.  Without it the
        dashboard metadata resource type is refused.
        ``_scene_configuration_context`` is supplied only by
        ``create_scene_configuration_plan`` and its F3 restore route
        (HAMCP-071): exactly the one prepared update.  Without it the scene
        configuration resource type is refused.
        ``_created_object_restores`` is supplied only by the HAMCP-298
        created-object rollback (with ``_configuration_delete_context``): the
        named generic update children restore prior configuration, each
        bound to its lease-observed fingerprint, beside the prepared deletes.
        ``_rollback_restore_fingerprints`` is supplied only by F3's general
        undo routes (HAMCP-563): every operation is bound to the fingerprint
        verified inside the planning lease, and a changed read refuses.
        ``_storage_helper_restore`` is supplied only by the HAMCP-346 undo
        branch: the captured stored item the one update restores.  Its
        proposal must be exactly that item's restore proposal.
        ``_storage_helper_restore_fingerprint`` comes with it: the applied
        state's fingerprint the undo branch checked inside its lease, which
        this builder's own read must still match.
        """

        dormant_profiles = self._require_dormant_profile_admission(
            operations,
            label_context=_label_context,
            availability_exposure_context=_availability_exposure_context,
            helper_options_context=_helper_options_context,
            dashboard_metadata_context=_dashboard_metadata_context,
            scene_configuration_context=_scene_configuration_context,
        )
        if dormant_profiles and _before_persist is None:
            # Every dormant-profile persistence holds a current Core lease.
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        storage_helpers = storage_helper_operation_types(operations)
        if storage_helpers and len(operations) != 1:
            # HAMCP-346 section 5.3: the planning lease covers one target.
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        STORAGE_HELPER_SINGLE_OPERATION_ERROR.format(
                            helper_type=storage_helpers[0]
                        )
                    ]
                },
            )
        if (
            storage_helpers
            or _storage_helper_restore is not None
            or _storage_helper_restore_fingerprint is not None
        ) and (
            not storage_helpers
            or (
                _storage_helper_restore is not None
                and not isinstance(_storage_helper_restore, dict)
            )
            or (_storage_helper_restore is None)
            != (_storage_helper_restore_fingerprint is None)
            or (
                _storage_helper_restore_fingerprint is not None
                and not isinstance(_storage_helper_restore_fingerprint, str)
            )
            or any(
                context is not None
                for context in (
                    _rollback_context,
                    _entity_metadata_context,
                    _availability_exposure_context,
                    _label_context,
                    _configuration_delete_context,
                    _helper_options_context,
                    _dashboard_metadata_context,
                    _scene_configuration_context,
                    _created_object_restores,
                )
            )
        ):
            # HAMCP-346: a new-type update is planned only on the generic
            # route or its own undo branch, never beside another context.
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        if _configuration_delete_context is not None:
            # HAMCP-155: admission first for the internal builder too, before
            # any read or persistence (HAMCP-298: per child type).
            self._delete_context_core(_configuration_delete_context)
        if (
            sum(
                context is not None
                for context in (
                    _entity_metadata_context,
                    _availability_exposure_context,
                    _label_context,
                    _configuration_delete_context,
                    _helper_options_context,
                    _dashboard_metadata_context,
                    _scene_configuration_context,
                )
            )
            > 1
            or (_label_context is not None and _rollback_context is not None)
            or (
                _configuration_delete_context is not None
                and _rollback_context is not None
            )
            or (
                _helper_options_context is not None
                and _rollback_context is not None
            )
            or (
                _dashboard_metadata_context is not None
                and _rollback_context is not None
            )
            or (
                _scene_configuration_context is not None
                and _rollback_context is not None
            )
        ):
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        if _label_context is not None and operations != (
            _label_context.operations()
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "label plans contain exactly the prepared operations"
                    ]
                },
            )
        if _created_object_restores is not None and (
            _configuration_delete_context is None
            or not isinstance(_created_object_restores, dict)
            or not _created_object_restores
            or not isinstance(caller_context, dict)
            or caller_context.get("source") != created_object_rollback.SOURCE
        ):
            # HAMCP-298: restores join a delete plan only on that route.
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        if _rollback_restore_fingerprints is not None and (
            not isinstance(_rollback_restore_fingerprints, dict)
            or not _rollback_restore_fingerprints
            or not all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in _rollback_restore_fingerprints.items()
            )
            or set(_rollback_restore_fingerprints)
            != {
                item.get("operation_id") if isinstance(item, dict) else None
                for item in (operations if isinstance(operations, list) else [])
            }
            or not isinstance(caller_context, dict)
            or caller_context.get("rollback_model")
            != "f3-governed-rollback-plan-v1"
            or _created_object_restores is not None
            or _configuration_delete_context is not None
        ):
            # HAMCP-563: only a general undo binds each restore it verified.
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        if (
            _rollback_restore_fingerprints is not None
            and _storage_helper_restore_fingerprint is not None
        ):
            # HAMCP-563 (Q11): the general undo binding and the HAMCP-346
            # storage-helper undo binding never come together.
            raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
        restore_ids = set(_created_object_restores or ())
        if _configuration_delete_context is not None:
            # Admission was checked above; a delete also needs the caller's
            # current lease and is never a rollback.
            if _before_persist is None or _rollback_context is not None:
                raise GovernanceError(ErrorCode.CONFIGURATION_VALIDATION_FAILED)
            raw_ids = [
                item.get("operation_id") if isinstance(item, dict) else None
                for item in (operations if isinstance(operations, list) else [])
            ]
            if [
                value for value in raw_ids if value not in restore_ids
            ] != [item.operation_id for item in _configuration_delete_context.items] or (
                not restore_ids <= set(raw_ids)
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            "configuration delete plans contain exactly the "
                            "prepared operations"
                        ]
                    },
                )
        if _helper_options_context is not None and (
            _before_persist is None
            or [
                item.get("operation_id") if isinstance(item, dict) else None
                for item in (operations if isinstance(operations, list) else [])
            ]
            != [item.operation_id for item in _helper_options_context.items]
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "helper options plans contain exactly the prepared "
                        "operations"
                    ]
                },
            )
        if _dashboard_metadata_context is not None and (
            _before_persist is None
            or [
                item.get("operation_id") if isinstance(item, dict) else None
                for item in (operations if isinstance(operations, list) else [])
            ]
            != [item.operation_id for item in _dashboard_metadata_context.items]
            or len(_dashboard_metadata_context.items) != 1
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "dashboard metadata plans contain exactly the prepared "
                        "operation"
                    ]
                },
            )
        if _scene_configuration_context is not None and (
            _before_persist is None
            or [
                item.get("operation_id") if isinstance(item, dict) else None
                for item in (operations if isinstance(operations, list) else [])
            ]
            != [item.operation_id for item in _scene_configuration_context.items]
            or len(_scene_configuration_context.items) != 1
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "scene configuration plans contain exactly the prepared "
                        "operation"
                    ]
                },
            )
        if _availability_exposure_context is not None and [
            item.get("operation_id") if isinstance(item, dict) else None
            for item in (operations if isinstance(operations, list) else [])
        ] != [
            item.operation_id for item in _availability_exposure_context.items
        ]:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "entity availability/exposure plans contain exactly "
                        "the prepared operations"
                    ]
                },
            )

        entity_plan_id: str | None = None
        if _label_context is not None:
            entity_plan_id = self._new_id()
        if _availability_exposure_context is not None:
            entity_plan_id = (
                _rollback_context["plan_id"]
                if _rollback_context is not None
                else self._new_id()
            )
        if _entity_metadata_context is not None:
            if len(operations) != 1:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            "entity metadata plans contain exactly one operation"
                        ]
                    },
                )
            entity_plan_id = (
                _rollback_context["plan_id"]
                if _rollback_context is not None
                else self._new_id()
            )

        if not isinstance(operations, list) or not (
            1 <= len(operations) <= MAX_CONFIGURATION_OPERATIONS
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details={
                    "validation_errors": [
                        "operations must contain between 1 and 8 items"
                    ]
                },
            )

        # Inspect all secret-bearing request surfaces before any Home Assistant
        # read or other persistence. Redacting proposed configuration would
        # mutate the exact operational payload, so secret detection rejects the
        # complete request instead.
        if errors_found := persistence_safety_errors(
            {
                "plan_title": title,
                "plan_description": description,
                "operations": operations,
            },
            self.sensitive_values,
        ):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                details=self._creation_refusal(
                    errors_found,
                    "The proposal contains prohibited sensitive data.",
                    **self._refused_resource(operations),
                ),
            )

        prepared: list[ConfigurationOperation] = []
        seen_operation_ids: set[str] = set()
        seen_targets: set[tuple[str, str]] = set()
        required_operation_keys = {
            "operation_id",
            "resource_type",
            "action",
            "target_id",
            "proposed_config",
        }
        allowed_operation_keys = required_operation_keys | {
            "helper_type",
            "depends_on",
            "keep_current_fields",
        }
        for index, raw_operation in enumerate(operations):
            if not isinstance(raw_operation, dict):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"operation {index + 1} must be an object"
                        ]
                    },
                )
            unknown_keys = set(raw_operation) - allowed_operation_keys
            missing_keys = required_operation_keys - set(raw_operation)
            if unknown_keys or missing_keys:
                validation_errors = []
                if missing_keys:
                    validation_errors.append(
                        "operation "
                        f"{index + 1} is missing required fields: "
                        + ", ".join(sorted(missing_keys))
                    )
                if unknown_keys:
                    validation_errors.append(
                        "operation "
                        f"{index + 1} contains unsupported fields: "
                        + ", ".join(
                            sorted(str(key) for key in unknown_keys)
                        )
                    )
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={"validation_errors": validation_errors},
                )

            operation_id_value = raw_operation["operation_id"]
            operation_id = (
                operation_id_value
                if isinstance(operation_id_value, str)
                else ""
            )
            if (
                not operation_id
                or len(operation_id) > 64
                or any(
                    character
                    not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                    for character in operation_id
                )
                or operation_id in seen_operation_ids
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"operation {index + 1} has an invalid or duplicate operation_id"
                        ]
                    },
                )
            resource_type_value = raw_operation["resource_type"]
            resource_type = (
                resource_type_value
                if isinstance(resource_type_value, str)
                else ""
            )
            # HAMCP-298: a restore beside created deletes is a generic update.
            restoring = operation_id in restore_ids
            deleting = _configuration_delete_context is not None and not restoring
            if resource_type not in (
                {_label_context.item(operation_id).resource_type}
                if _label_context is not None
                else {_availability_exposure_context.request.resource_type}
                if _availability_exposure_context is not None
                else {
                    created_object_delete_planning.plan_resource_type(
                        _configuration_delete_context.item(operation_id).resource_type
                    )
                }
                if deleting
                else created_object_rollback.RESTORE_RESOURCE_TYPES
                if restoring
                else {helper_options_contract.RESOURCE_TYPE}
                if _helper_options_context is not None
                else {dashboard_metadata_contract.RESOURCE_TYPE}
                if _dashboard_metadata_context is not None
                else {scene_configuration_contract.RESOURCE_TYPE}
                if _scene_configuration_context is not None
                else SUPPORTED_CONFIGURATION_RESOURCES
                if _entity_metadata_context is None
                else {ENTITY_METADATA_RESOURCE_TYPE}
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: resource_type must be automation, script, or helper"
                        ]
                    },
                )
            # HAMCP-329: a prepared scene create is a create; every other
            # prepared scene or metadata child is an update.
            scene_create = (
                _scene_configuration_context is not None
                and getattr(_scene_configuration_context.request, "action", "update")
                == scene_configuration_contract.CREATE_ACTION
            )
            if scene_create and raw_operation["action"] != (
                scene_configuration_contract.CREATE_ACTION
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: a prepared scene create is a create"
                        ]
                    },
                )
            if (
                _entity_metadata_context is not None
                or _availability_exposure_context is not None
                or _helper_options_context is not None
                or _dashboard_metadata_context is not None
                or (_scene_configuration_context is not None and not scene_create)
                or (
                    _label_context is not None
                    and resource_type == ENTITY_METADATA_RESOURCE_TYPE
                )
            ) and raw_operation["action"] != "update":
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: entity metadata is update-only"
                        ]
                    },
                )
            helper_type_value = raw_operation.get("helper_type")
            if "helper_type" in raw_operation and not isinstance(
                helper_type_value, str
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: helper_type must be a string"
                        ]
                    },
                )
            if (
                resource_type != "helper"
                and "helper_type" in raw_operation
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: helper_type is permitted only for helper operations"
                        ]
                    },
                )
            helper_type = (
                helper_type_value
                if isinstance(helper_type_value, str)
                else None
            )
            resolved_type = self._resolved_resource_type(
                resource_type, helper_type
            )
            action_value = raw_operation["action"]
            action = (
                action_value if isinstance(action_value, str) else ""
            )
            if (
                action != configuration_delete.ACTION
                if deleting
                else action != "update"
                if restoring
                else action not in SUPPORTED_CONFIGURATION_ACTIONS
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: action must be delete"
                            if deleting
                            else f"{operation_id}: a restore is an update"
                            if restoring
                            else f"{operation_id}: action must be create or update"
                        ]
                    },
                )
            storage_helper = (
                resource_type == "helper"
                and resolved_type in UPDATE_ONLY_HELPER_TYPES
            )
            if storage_helper and action != "update":
                # HAMCP-346 section 5.1: HAMCP-328 decides creation later.
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            STORAGE_HELPER_CREATE_ERROR.format(
                                operation_id=operation_id,
                                helper_type=resolved_type,
                            )
                        ]
                    },
                )
            target_id_value = raw_operation["target_id"]
            target_id = (
                target_id_value
                if isinstance(target_id_value, str)
                else ""
            )
            proposed_config = raw_operation["proposed_config"]
            depends_on = raw_operation.get("depends_on", [])
            if not isinstance(depends_on, list) or any(
                not isinstance(value, str) for value in depends_on
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: depends_on must be a list of operation IDs"
                        ]
                    },
                )
            if len(set(depends_on)) != len(depends_on) or any(
                value not in seen_operation_ids for value in depends_on
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: dependencies must be unique earlier operations"
                        ]
                    },
                )
            target_key = (resolved_type, target_id)
            if target_key in seen_targets:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "validation_errors": [
                            f"{operation_id}: duplicate resource target in one plan"
                        ]
                    },
                )
            # HAMCP-346 J-5, judged before any read.  An explicit null is
            # not a list, so it is refused like any other malformed value.
            keep_requested = "keep_current_fields" in raw_operation
            keep_current = raw_operation.get("keep_current_fields")
            keep_refusal = (
                keep_current_fields_refusal(
                    resolved_type,
                    proposed_config,
                    () if keep_current is None else keep_current,
                )
                if keep_requested
                else None
            )
            if keep_refusal is not None:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                        "validation_errors": [keep_refusal[1]],
                        "reason_code": keep_refusal[0],
                    },
                )
            if _helper_options_context is not None:
                options_item = _helper_options_context.item(operation_id)
                errors = helper_options_contract.intent_errors(
                    target_id, proposed_config
                )
                if (
                    depends_on
                    or options_item.entry_id != target_id
                    or proposed_config != options_item.intent
                ):
                    errors.append("options operation does not match its preparation")
                valid, warnings = not errors, []
            elif _dashboard_metadata_context is not None:
                metadata_item = _dashboard_metadata_context.item(operation_id)
                errors = dashboard_metadata_contract.proposed_errors(
                    target_id, proposed_config
                )
                if (
                    depends_on
                    or metadata_item.url_path != target_id
                    or proposed_config != metadata_item.proposed
                ):
                    errors.append(
                        "dashboard metadata operation does not match its "
                        "preparation"
                    )
                valid, warnings = not errors, []
            elif _scene_configuration_context is not None:
                scene_item = _scene_configuration_context.item(operation_id)
                errors = (
                    scene_configuration_contract.create_proposed_errors(
                        target_id, proposed_config
                    )
                    if scene_create
                    else scene_configuration_contract.proposed_errors(
                        target_id, proposed_config
                    )
                )
                if (
                    depends_on
                    or scene_item.config_id != target_id
                    or proposed_config != scene_item.proposed
                ):
                    errors.append(
                        "scene configuration operation does not match its "
                        "preparation"
                    )
                valid, warnings = not errors, []
            elif deleting:
                delete_item = _configuration_delete_context.item(operation_id)
                # HAMCP-298: a created scene or helper child carries the
                # closed created-object intent; automation/script the 155 one.
                errors = (
                    created_object_delete.intent_errors(
                        resolved_type, target_id, proposed_config
                    )
                    if delete_item.resource_type
                    in created_object_delete.RESOURCE_TYPES
                    else configuration_delete.intent_errors(
                        resolved_type, target_id, proposed_config
                    )
                )
                if (
                    depends_on
                    or (delete_item.resource_type, delete_item.target_id)
                    != (resolved_type, target_id)
                    or proposed_config != delete_item.intent
                ):
                    errors.append("delete operation does not match its preparation")
                valid, warnings = not errors, []
            else:
                valid, errors, warnings = validate_resource(
                    resolved_type,
                    target_id,
                    proposed_config,
                    self.sensitive_values,
                )
            if action == "create":
                errors.extend(
                    validate_resource_create_identity(
                        resolved_type,
                        target_id,
                        proposed_config,
                    )
                )
                valid = valid and not errors
            if not valid:
                safe_errors = [
                    "The proposal contains prohibited sensitive data."
                    if (
                        "cannot be persisted" in error
                        or "prohibited sensitive data" in error
                    )
                    else error
                    for error in errors
                ]
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                        "validation_errors": safe_errors,
                    },
                )

            if _entity_metadata_context is not None:
                # The prepared entry is the exact state the classification,
                # disclosure and bindings were derived from; re-reading here
                # could bind a different entry to that review.
                current = _entity_metadata_context.current
            elif _label_context is not None:
                # Same rule for each prepared 165 child.
                current = _label_context.item(operation_id).current
            elif _availability_exposure_context is not None:
                # Same rule for each prepared 069B child.
                current = _availability_exposure_context.item(
                    operation_id
                ).current
            elif _dashboard_metadata_context is not None:
                # The exact metadata row and content fingerprint read inside
                # the planning lease.
                current = deepcopy(
                    _dashboard_metadata_context.item(operation_id).current
                )
            elif _scene_configuration_context is not None:
                # The exact stored configuration and registry identity read
                # inside the planning lease.
                current = deepcopy(
                    _scene_configuration_context.item(operation_id).current
                )
            elif _helper_options_context is not None:
                # The visible options baseline read inside the planning lease.
                current = deepcopy(
                    _helper_options_context.item(operation_id).current
                )
            elif deleting:
                # The prepared pre-image is the exact state the removed
                # effects, intent fingerprint and recreate were bound to.
                current = deepcopy(
                    _configuration_delete_context.item(operation_id).current
                )
            else:
                current = await self._read_configuration_resource(
                    resolved_type, target_id
                )
            if current is not None and (
                errors_found := persistence_safety_errors(current, self.sensitive_values)
            ):
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                        **self._creation_refusal(
                            errors_found,
                            "The current resource contains prohibited "
                            "sensitive data and cannot be persisted in a "
                            "configuration plan.",
                        ),
                    },
                )
            if action == "create" and current is not None:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_CONFLICT,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                    },
                )
            if restoring and (
                current is None
                or resource_fingerprint(resolved_type, current)
                != _created_object_restores[operation_id]
            ):
                # HAMCP-298: the restore target changed since the lease read.
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_CONFLICT,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                    },
                )
            if _rollback_restore_fingerprints is not None and (
                current is None
                or resource_fingerprint(resolved_type, current)
                != _rollback_restore_fingerprints[operation_id]
            ):
                # HAMCP-563: the undo target changed since the lease read.
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_CONFLICT,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                    },
                )
            if _storage_helper_restore_fingerprint is not None and (
                current is None
                or resource_fingerprint(resolved_type, current)
                != _storage_helper_restore_fingerprint
            ):
                # HAMCP-346 (Codex r1 R1): the item changed after the undo
                # branch checked it, so this read is not the state it checked.
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_CONFLICT,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                    },
                )
            if action in {"update", configuration_delete.ACTION} and current is None:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                        "validation_errors": [
                            # HAMCP-346 J-7: a renamed helper fails closed.
                            STORAGE_HELPER_NOT_FOUND_ERROR
                            if storage_helper
                            else "The update target does not exist."
                        ],
                    },
                )
            filled_defaults: list[str] = []
            if storage_helper and keep_requested:
                merged, absent = apply_keep_current_fields(
                    resolved_type, proposed_config, current, keep_current
                )
                if absent is not None or merged is None:
                    reason, message = absent or (
                        "keep_current_field_absent",
                        "keep_current_fields could not be applied",
                    )
                    raise GovernanceError(
                        ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                        details={
                            "resource_id": target_id,
                            "operation_id": operation_id,
                            "validation_errors": [message],
                            "reason_code": reason,
                        },
                    )
                # The kept value joins the proposal the plan binds, so Core's
                # own rules judge the whole item again.
                valid, errors, warnings = validate_resource(
                    resolved_type, target_id, merged, self.sensitive_values
                )
                if not valid:
                    raise GovernanceError(
                        ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                        details={
                            "resource_id": target_id,
                            "operation_id": operation_id,
                            "validation_errors": [
                                "The proposal contains prohibited sensitive "
                                "data."
                                if (
                                    "cannot be persisted" in error
                                    or "prohibited sensitive data" in error
                                )
                                else error
                                for error in errors
                            ],
                        },
                    )
                proposed_config = merged
            if _storage_helper_restore is not None:
                # HAMCP-346 C1/C2: the undo proposal is exactly the captured
                # item, with Core's default for each field it never stored.
                expected, filled_defaults = storage_helper_restore_proposal(
                    resolved_type, _storage_helper_restore
                )
                if keep_requested or stable_hash(proposed_config) != stable_hash(
                    expected
                ):
                    raise GovernanceError(
                        ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                        details={
                            "resource_id": target_id,
                            "operation_id": operation_id,
                            "validation_errors": [
                                "The undo proposal does not match the captured "
                                "item."
                            ],
                        },
                    )

            try:
                if storage_helper:
                    # HAMCP-346 R1: the stricter layer, after the read so a
                    # stored value carried unchanged is waived and disclosed.
                    stricter_errors, kept, found = (
                        storage_helper_stricter_findings(
                            resolved_type,
                            proposed_config,
                            _storage_helper_restore
                            if _storage_helper_restore is not None
                            else current,
                            restoring=_storage_helper_restore is not None,
                        )
                    )
                    if stricter_errors:
                        raise GovernanceError(
                            ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                            details={
                                "resource_id": target_id,
                                "operation_id": operation_id,
                                "validation_errors": stricter_errors,
                            },
                        )
                if deleting:
                    normalized_proposed = (
                        created_object_delete.normalize_intent(proposed_config)
                        if created_object_delete.is_intent(proposed_config)
                        else configuration_delete.normalize_intent(proposed_config)
                    )
                else:
                    normalized_proposed = (
                        normalize_resource_config(
                            resolved_type, proposed_config
                        )
                        or {}
                    )
                normalized_current = normalize_resource_config(
                    resolved_type, current
                )
                proposed_hash = stable_hash(normalized_proposed)
                if _helper_options_context is not None:
                    item = _helper_options_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "config_entry_helper_options": (
                            helper_options_planning.projection(item)
                        ),
                    }
                    risk = helper_options_planning.risk_assessment(
                        operation_id, item.classification
                    )
                elif _dashboard_metadata_context is not None:
                    item = _dashboard_metadata_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "dashboard_metadata": (
                            dashboard_metadata_planning.projection(item)
                        ),
                    }
                    risk = dashboard_metadata_planning.risk_assessment(
                        operation_id, item.classification
                    )
                elif _scene_configuration_context is not None:
                    item = _scene_configuration_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "scene_configuration": (
                            scene_configuration_planning.projection(item)
                        ),
                    }
                    risk = scene_configuration_planning.risk_assessment(
                        operation_id, item.classification
                    )
                elif deleting:
                    item = _configuration_delete_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "configuration_delete": (
                            configuration_delete_planning.projection(item)
                        ),
                    }
                    risk = configuration_delete_planning.risk_assessment(
                        operation_id, item.classification
                    )
                elif _label_context is not None:
                    item = _label_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "label_registry": label_registry_planning.projection(
                            _label_context, item, plan_id=entity_plan_id
                        ),
                    }
                    risk = (
                        label_registry_planning.risk_assessment(
                            operation_id, item
                        )
                        if item.resource_type
                        == label_registry.LABEL_RESOURCE_TYPE
                        else entity_metadata_planning.risk_assessment(
                            operation_id, item.classification
                        )
                    )
                elif _availability_exposure_context is not None:
                    item = _availability_exposure_context.item(operation_id)
                    diff = {
                        "has_changes": True,
                        "entity_availability_exposure": (
                            entity_availability_exposure_planning.projection(
                                _availability_exposure_context,
                                item,
                                plan_id=entity_plan_id,
                            )
                        ),
                    }
                    risk = entity_availability_exposure_planning.risk_assessment(
                        operation_id, item.classification
                    )
                elif _entity_metadata_context is not None:
                    diff = {
                        "has_changes": True,
                        "entity_metadata": entity_metadata_planning.projection(
                            _entity_metadata_context, plan_id=entity_plan_id
                        ),
                    }
                    risk = entity_metadata_planning.risk_assessment(
                        operation_id, _entity_metadata_context.classification
                    )
                else:
                    diff = structured_resource_diff(
                        resolved_type, current, proposed_config
                    )
                    risk = self._configuration_risk(
                        operation_id,
                        resource_type,
                        action,
                        diff,
                        proposed_config,
                        current=current,
                        normalized_current=normalized_current,
                        normalized_proposed=normalized_proposed,
                    )
                    if resource_type == "helper" and action == "update":
                        # HAMCP-346: bound into the plan hash with the other
                        # risk warnings, so the approver reads these lines.
                        risk.warnings.extend(
                            storage_helper_update_disclosures(
                                resolved_type,
                                diff,
                                normalized_current,
                                normalized_proposed,
                            )
                        )
                    if (
                        resource_type == "helper"
                        and resolved_type in NAME_ICON_WARNING_HELPER_TYPES
                        and not deleting
                    ):
                        # Release 2.12.0 Q1: warnings, bound into the hash.
                        risk.warnings.extend(
                            helper_name_icon_warnings(
                                resolved_type, proposed_config, current
                            )
                        )
                    if storage_helper:
                        risk.warnings.extend(
                            storage_helper_finding_lines(resolved_type, kept, found)
                        )
                        unrecognized = (
                            storage_helper_unrecognized_fields(
                                resolved_type, current
                            )
                            if _storage_helper_restore is None
                            else None
                        )
                        if unrecognized is not None:
                            # The architect's ruling: losing a stored field
                            # is a material effect, named, never its value.
                            risk.warnings.append(
                                STORAGE_HELPER_UNRECOGNIZED_FIELD_WARNING.format(
                                    fields=unrecognized
                                )
                            )
                        risk.warnings.extend(
                            STORAGE_HELPER_FILLED_DEFAULT_DISCLOSURE.format(
                                helper_type=resolved_type, field=field
                            )
                            for field in filled_defaults
                        )
            except (TypeError, ValueError, OverflowError) as exc:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE,
                    details={
                        "resource_id": target_id,
                        "operation_id": operation_id,
                        "projection_error": (
                            "projection_input_nondeterministic"
                        ),
                    },
                ) from exc
            prepared_operation = ConfigurationOperation(
                operation_id=operation_id,
                order=index,
                depends_on=list(depends_on),
                resource_type=resource_type,
                action=action,
                target_id=target_id,
                helper_type=helper_type,
                proposed_config=proposed_config,
                current_config=current,
                normalized_proposed_config=normalized_proposed,
                normalized_current_config=normalized_current,
                current_state_fingerprint=resource_fingerprint(
                    resolved_type, current
                ),
                proposed_config_hash=proposed_hash,
                normalization_version=RESOURCE_NORMALIZATION_VERSION,
                risk=risk,
                warnings=warnings,
                validation_results={"valid": True, "errors": []},
                dry_run_results=diff,
            )
            prepared.append(prepared_operation)
            seen_operation_ids.add(operation_id)
            seen_targets.add(target_key)

        await self._capture_called_scripts(prepared)
        # Prove the complete immutable composition before risk/policy projection.
        # Existing unmarked records are never retrofitted by this creation path.
        retry_proof = derive_proof(prepared)
        if retry_proof is not None:
            for operation in prepared:
                operation.risk.apply_allowed = True
                operation.risk.evidence.append(
                    {"trigger": RETRY_PROOF_TRIGGER, "proof": retry_proof}
                )
                operation.risk.warnings.append(
                    "Proved retry transformation; configuration writes are non-atomic, "
                    "runtime activation is unverified, and script restoration is not eligible."
                )
        else:
            # D4.3: the missing-proof warning describes only a plan shaped
            # like a retry transformation; otherwise the comparison explains
            # the script change.
            retry_candidate = self._script_retry_candidate(prepared)
            for operation in prepared:
                if _rollback_context is None and operation.resource_type == "script" and retry_candidate:
                    operation.risk.warnings.append(
                        "No complete retry-transformation proof: required structure "
                        "is unsupported or its proof bounds were exhausted."
                    )
        if _rollback_context is not None:
            proof = inverse_eligibility.build(
                _rollback_context["plan_id"], prepared, _rollback_context
            )
            for operation in prepared:
                operation.risk.apply_allowed = True
                operation.risk.evidence.append(
                    {"trigger": inverse_eligibility.TRIGGER, "proof": proof}
                )
                operation.risk.warnings.append(inverse_eligibility.DISCLOSURE)
        for prepared_operation in prepared:
            operation_policy = configuration_operation_policy(
                prepared_operation
            )
            try:
                (
                    prepared_operation.semantic_projection,
                    prepared_operation.semantic_projection_hash,
                ) = build_semantic_projection(
                    prepared_operation,
                    policy_class=operation_policy.policy_class.value,
                    physical_impact=(
                        operation_policy.physical_consequence.value
                    ),
                    known_secrets=self.sensitive_values,
                )
                validate_semantic_projection(
                    prepared_operation,
                    policy_class=operation_policy.policy_class.value,
                    physical_impact=(
                        operation_policy.physical_consequence.value
                    ),
                    known_secrets=self.sensitive_values,
                )
            except SemanticProjectionError as exc:
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE,
                    details={
                        "resource_id": prepared_operation.target_id,
                        "operation_id": prepared_operation.operation_id,
                        "projection_error": exc.reason,
                    },
                ) from exc

        try:
            validate_projection_plan_size(prepared)
        except SemanticProjectionError as exc:
            raise GovernanceError(
                ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE,
                details={"projection_error": exc.reason},
            ) from exc

        expiration_minutes = max(5, min(int(expiration_minutes), 1440))
        aggregate_risk = self._aggregate_configuration_risk(prepared)
        now = self.now()
        plan_id = (
            entity_plan_id
            if entity_plan_id is not None
            else _rollback_context["plan_id"]
            if _rollback_context is not None
            else self._new_id()
        )
        plan = ChangePlan(
            plan_id=plan_id,
            plan_version=1,
            created_at=now.isoformat(),
            updated_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=expiration_minutes)).isoformat(),
            status=PlanStatus.AWAITING_APPROVAL,
            title=title[:160],
            description=description[:1000],
            requested_by=current_caller_id(),
            target=ChangeTarget("configuration_plan", plan_id),
            operation=ChangeOperation.CONFIGURATION_PLAN,
            proposed_config={},
            current_config=None,
            normalized_proposed_config={},
            normalized_current_config=None,
            current_state_fingerprint=stable_hash(
                [
                    operation.current_state_fingerprint
                    for operation in prepared
                ]
            ),
            proposed_config_hash=stable_hash(
                [operation.proposed_config_hash for operation in prepared]
            ),
            risk=aggregate_risk,
            normalization_version=RESOURCE_NORMALIZATION_VERSION,
            warnings=aggregate_risk.warnings,
            validation_results={"valid": True, "errors": []},
            dry_run_results={
                "has_changes": any(
                    operation.dry_run_results.get("has_changes")
                    for operation in prepared
                ),
                "operation_count": len(prepared),
                "operations": [
                    {
                        "operation_id": operation.operation_id,
                        "order": operation.order,
                        "resource_type": operation.resource_type,
                        "helper_type": operation.helper_type,
                        "action": operation.action,
                        "target_id": operation.target_id,
                        "depends_on": list(operation.depends_on),
                        "dry_run_results": operation.dry_run_results,
                    }
                    for operation in prepared
                ],
            },
            rollback=ChangeRollback(
                available=False,
                status="unavailable_for_configuration_plan",
            ),
            caller_context=_sanitize_configuration_caller_context(
                caller_context,
                known_secrets=self.sensitive_values,
            ),
            contract_version=CONFIGURATION_PLAN_CONTRACT_VERSION,
            operations=prepared,
            execution_outcome="not_started",
            configuration_check_status="not_run",
        )
        if _entity_metadata_context is not None:
            plan.dry_run_results["entity_metadata"] = prepared[0].dry_run_results[
                "entity_metadata"
            ]
        if _availability_exposure_context is not None:
            plan.dry_run_results["entity_availability_exposure"] = deepcopy(
                _availability_exposure_context.plan_disclosure
            )
        if _label_context is not None:
            plan.dry_run_results["label_registry"] = deepcopy(
                _label_context.plan_disclosure
            )
        if _configuration_delete_context is not None:
            plan.dry_run_results["configuration_delete"] = deepcopy(
                _configuration_delete_context.plan_disclosure
            )
        if _helper_options_context is not None:
            plan.dry_run_results["config_entry_helper_options"] = deepcopy(
                _helper_options_context.plan_disclosure
            )
        if _dashboard_metadata_context is not None:
            plan.dry_run_results["dashboard_metadata"] = deepcopy(
                _dashboard_metadata_context.plan_disclosure
            )
        if _scene_configuration_context is not None:
            plan.dry_run_results["scene_configuration"] = deepcopy(
                _scene_configuration_context.plan_disclosure
            )
        # HAMCP-270: the informational scene, group and dashboard references,
        # once per plan.  Dry-run results are never hashed or policy input.
        global_references = next(
            (
                context.global_references
                for context in (
                    _entity_metadata_context,
                    _availability_exposure_context,
                    _configuration_delete_context,
                    _helper_options_context,
                )
                if context is not None and context.global_references
            ),
            None,
        )
        if global_references is not None:
            plan.dry_run_results[global_reference_disclosure.KEY] = deepcopy(
                global_references
            )
        plan.policy_decision = evaluate_change_policy(plan)
        self._bind_new_plan_policy(plan)
        # Before both ends below: the first saves a link in the source plan.
        self._require_strict_new_plan(plan)
        if dormant_profiles:
            # The final persistence boundary re-checks admission itself.
            self._require_dormant_profile_admission(
                operations,
                label_context=_label_context,
                availability_exposure_context=_availability_exposure_context,
                helper_options_context=_helper_options_context,
                dashboard_metadata_context=_dashboard_metadata_context,
                scene_configuration_context=_scene_configuration_context,
            )
        if _before_persist is not None:
            _before_persist()  # HAMCP-189 R1: F3 rollback lease, after last read
        if _rollback_context is not None:
            plan = self.f3_runtime.persist_rollback_plan(plan, _rollback_context)
        else:
            self._record(plan, "change_plan_created", "success")
            self._supersede_prior(plan)
        return self._public(plan)

    def _supersede_prior(self, new_plan: ChangePlan) -> None:
        new_targets = self._plan_target_keys(new_plan)
        try:
            plan_ids = self.repository.active_plan_ids()
        except ChangePlanStorageError as exc:
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR
            ) from exc
        for plan_id in plan_ids:
            try:
                plan = self._load(plan_id)
            except GovernanceError as exc:
                if exc.code in PLAN_PROJECTION_FAILURE_CODES or (
                    exc.code in {ErrorCode.ROLLBACK_NOT_AVAILABLE, ErrorCode.UNSUPPORTED_CHANGE_OPERATION}
                    and exc.details.get("reason") in {"garage_inverse_source_binding_unavailable",
                                                       "garage_inverse_f3_unavailable"}
                ):
                    # A local inverse-authority refusal preserves that record
                    # and must not block unrelated replacement-plan creation.
                    continue
                raise
            self._require_v2_persisted_plan_safe(plan)
            if plan.plan_id == new_plan.plan_id or not bool(
                self._plan_target_keys(plan) & new_targets
            ):
                continue
            if plan.policy_decision is not None:
                try:
                    self._require_policy_snapshot(plan)
                except GovernanceError as exc:
                    if exc.code in {
                        ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                        ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
                        ErrorCode.APPROVAL_PRINCIPAL_MISMATCH,
                        ErrorCode.APPROVAL_SEQUENCE_FAILURE,
                    }:
                        # Invalid historical authority is left byte-for-byte
                        # untouched. It cannot be approved or applied, but it
                        # must not prevent creation of a replacement plan.
                        continue
                    raise
            self._resolve_lifecycle(plan)
            if is_terminal_plan(plan):
                continue
            if plan.status in {
                PlanStatus.AWAITING_APPROVAL,
                PlanStatus.APPROVED,
                PlanStatus.ROLLBACK_PENDING,
            }:
                plan.status = PlanStatus.SUPERSEDED
                plan.approval.state = ApprovalState.INVALIDATED
                plan.approval.bundle_state = "invalidated"
                plan.approval.csrf_digest = None
                if plan.approval.elevated_risk_acknowledgement is not None:
                    plan.approval.elevated_risk_acknowledgement.state = (
                        ApprovalState.INVALIDATED
                    )
                    plan.approval.elevated_risk_acknowledgement.csrf_digest = None
                if plan.approval.challenge_id:
                    self._record(plan, "external_approval_invalidated", "rejected")
                self._record(plan, "change_plan_superseded", "rejected")

    @staticmethod
    def _public_helper_dependency_binding(
        value: dict[str, Any],
    ) -> dict[str, Any] | None:
        operational = value.get("operational")
        baseline = (
            operational.get("baseline")
            if isinstance(operational, dict)
            and isinstance(operational.get("baseline"), dict)
            else {}
        )
        binding = baseline.get("dependency_risk")
        return binding if isinstance(binding, dict) else None

    def _public_plan_observability_projection(
        self,
        plan: ChangePlan,
    ) -> dict[str, Any]:
        """Return one configuration-free, sanitized plan-read projection.

        Legacy ``get_plan`` retains its existing contract-v1 behavior.  The
        bounded observability path is stricter: every contract version first
        drops configuration, snapshot, and event bodies, and contract-v1 then
        passes through the same fail-closed sanitizer already applied to
        contract-v2 and contract-v3 projections.
        """

        value = self._public(plan, include_configs=False)
        value.pop("dry_run_results", None)
        for operation in value.get("operations", []):
            if isinstance(operation, dict):
                operation.pop("dry_run_results", None)
        if plan.contract_version >= CONFIGURATION_PLAN_CONTRACT_VERSION:
            return value
        # Stored-plan re-scan: D11 exception (HAMCP-207).
        sanitized = rescan_stored_plan(
            value,
            known_secrets=self.sensitive_values,
        )
        if (
            sanitized.failed_closed
            or sanitized.redaction_applied
            or not isinstance(sanitized.value, dict)
        ):
            record_marker_collision_refusal(sanitized)
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                details={
                    "reason": "unsafe_persisted_plan_observability_projection",
                },
            )
        return sanitized.value

    @staticmethod
    def _plan_observability_sort_key(
        section: str, item: dict[str, Any]
    ) -> tuple[str, ...]:
        if section == "obligation_evidence":
            fields = (
                "source_object_id",
                "source_entity_id",
                "configuration_path",
                "obligation_kind",
                "target_projection_fingerprint",
                "obligation_fingerprint",
            )
        elif section == "selector_authority":
            fields = (
                "selector_fingerprint",
                "authority_fingerprint",
                "anomaly_fingerprint",
                "diagnostic_fingerprint",
            )
        else:
            fields = (
                "automation_id",
                "automation_resource_id",
                "profile_fingerprint",
                "effect_projection_fingerprint",
            )
        return tuple(str(item.get(field) or "") for field in fields) + (
            stable_hash(item),
        )

    @staticmethod
    def _plan_observability_count(value: Any) -> int | None:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        return None

    def _plan_observability_summary(
        self,
        *,
        public: dict[str, Any],
        binding: dict[str, Any] | None,
        obligation_evidence: list[dict[str, Any]],
        downstream_profiles: list[dict[str, Any]],
        selector_authority: list[dict[str, Any]],
    ) -> dict[str, Any]:
        binding = binding or {}
        retained_count = self._plan_observability_count(
            binding.get("retained_obligation_count")
        )
        if retained_count is None:
            retained_count = len(obligation_evidence)
        non_relevant_count = self._plan_observability_count(
            binding.get("non_relevant_obligation_count")
        )
        overflow_count = self._plan_observability_count(
            binding.get("obligation_overflow_count")
        )
        total_count = retained_count
        if non_relevant_count is not None:
            total_count += non_relevant_count
        if overflow_count is not None:
            total_count += overflow_count
        exact_count = self._plan_observability_count(
            binding.get("exact_dependency_obligation_count")
        )
        if exact_count is None:
            exact_count = self._plan_observability_count(
                binding.get("resolved_target_dynamic_reference_count")
            )
        opaque_count = self._plan_observability_count(
            binding.get("opaque_obligation_count")
        )
        if opaque_count is None:
            opaque_count = self._plan_observability_count(
                binding.get("target_relevant_dynamic_reference_count")
            )
        exclusions = self._plan_observability_count(
            binding.get("proven_target_exclusion_obligation_count")
        )
        neutral = self._plan_observability_count(
            binding.get("proven_dependency_neutral_obligation_count")
        )
        coverage_failures = self._plan_observability_count(
            binding.get("coverage_failure_count")
        )
        raw_reason_codes = binding.get("coverage_failure_reason_codes", [])
        if not isinstance(raw_reason_codes, list):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        reason_codes = sorted(
            {
                item
                for item in raw_reason_codes
                if isinstance(item, str)
            }
        )
        relevant = binding.get("relevant_downstream_object_ids")
        consequential = binding.get("consequential_downstream_object_ids")
        policy = public.get("policy_decision")
        physical_consequence = binding.get("physical_consequence")
        if physical_consequence is None and isinstance(policy, dict):
            physical_consequence = policy.get("physical_consequence")
        approval = public.get("approval")
        approval_state = (
            approval.get("state") if isinstance(approval, dict) else None
        )
        obligation_fingerprint = stable_hash(obligation_evidence)
        profile_fingerprint = stable_hash(downstream_profiles)
        selector_authority_fingerprint = stable_hash(selector_authority)
        return {
            "model": "change-plan-observability-v1",
            "plan_id": public.get("plan_id"),
            "status": public.get("status"),
            "plan_hash": public.get("plan_hash"),
            "approval_state": approval_state,
            "approval_lifecycle": public.get("approval_lifecycle"),
            "approval_bundle_state": public.get(
                "approval_bundle_state"
            ),
            "approval_actionable": bool(
                public.get("approval_actionable")
            ),
            "apply_allowed": bool(public.get("apply_allowed")),
            "next_required_operation": public.get(
                "next_required_operation"
            ),
            "dependency_risk_binding_model": binding.get("model"),
            "dependency_index_generation": binding.get(
                "dependency_index_generation"
            ),
            "dependency_index_fingerprint": binding.get(
                "dependency_index_fingerprint"
            ),
            "dependency_index_source_epoch": binding.get(
                "dependency_index_source_epoch"
            ),
            "helper_dependency_replan_required": bool(
                public.get("helper_dependency_replan_required")
            ),
            "policy_replan_required": bool(
                public.get("policy_replan_required")
            ),
            "coverage_complete": binding.get("coverage_complete"),
            "evidence_complete": binding.get("evidence_complete"),
            "consequence_evidence_complete": binding.get(
                "consequence_evidence_complete"
            ),
            "semantic_precision": binding.get("semantic_precision"),
            "execution_contract_complete": binding.get(
                "execution_contract_complete"
            ),
            "execution_block_reason_codes": binding.get(
                "execution_block_reason_codes"
            ),
            "consequence_uncertainty_reason_codes": binding.get(
                "consequence_uncertainty_reason_codes"
            ),
            "owner_decision_required": binding.get(
                "owner_decision_required"
            ),
            "execution_eligible": binding.get("execution_eligible"),
            "physical_consequence": physical_consequence,
            "exact_dependency_count": exact_count,
            "opaque_obligation_count": opaque_count,
            "proven_exclusion_count": exclusions,
            "proven_neutral_count": neutral,
            "coverage_failure_count": coverage_failures,
            "coverage_failure_reason_codes": reason_codes,
            "retained_obligation_count": retained_count,
            "total_obligation_count": total_count,
            "obligation_detail_record_count": len(obligation_evidence),
            "obligation_overflow_count": overflow_count,
            "obligation_overflow_fingerprint": binding.get(
                "obligation_overflow_fingerprint"
            ),
            "obligation_full_set_fingerprint": obligation_fingerprint,
            "downstream_profile_retained_count": len(downstream_profiles),
            "downstream_profile_total_count": len(downstream_profiles),
            "downstream_profile_full_set_fingerprint": profile_fingerprint,
            "selector_authority_diagnostic_count": len(
                selector_authority
            ),
            "selector_authority_diagnostic_fingerprint": (
                selector_authority_fingerprint
            ),
            "relevant_automation_count": (
                len(relevant) if isinstance(relevant, list) else None
            ),
            "consequential_automation_count": (
                len(consequential) if isinstance(consequential, list) else None
            ),
            "evidence_fingerprint": binding.get("evidence_fingerprint"),
            "evidence_truncated": bool(
                binding.get("truncated") or (overflow_count or 0) > 0
            ),
            "pagination_available": bool(
                obligation_evidence
                or downstream_profiles
                or selector_authority
            ),
            "selector_authority_pagination_required": (
                len(selector_authority)
                > PLAN_OBSERVABILITY_DEFAULT_PAGE_SIZE
            ),
            "obligation_pagination_required": (
                len(obligation_evidence)
                > PLAN_OBSERVABILITY_DEFAULT_PAGE_SIZE
            ),
            "downstream_profile_pagination_required": (
                len(downstream_profiles)
                > PLAN_OBSERVABILITY_DEFAULT_PAGE_SIZE
            ),
            "detail_collections_omitted": True,
            "base_plan_projection_compacted": False,
        }

    def _encode_plan_observability_cursor(
        self, payload_value: dict[str, Any]
    ) -> str:
        payload = json.dumps(
            payload_value,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        nonce = secrets.token_bytes(PLAN_OBSERVABILITY_CURSOR_NONCE_BYTES)
        encrypted = self._plan_observability_cursor_aead.encrypt(
            nonce,
            payload,
            PLAN_OBSERVABILITY_CURSOR_ASSOCIATED_DATA,
        )
        cursor = base64.urlsafe_b64encode(nonce + encrypted).decode().rstrip("=")
        if len(cursor) > PLAN_OBSERVABILITY_CURSOR_MAX_CHARS:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "cursor_exceeds_response_bound"},
            )
        return cursor

    def _decode_plan_observability_cursor(
        self, cursor: str
    ) -> dict[str, Any]:
        try:
            if (
                not isinstance(cursor, str)
                or not cursor
                or len(cursor) > PLAN_OBSERVABILITY_CURSOR_MAX_CHARS
                or "=" in cursor
                or any(
                    character not in PLAN_OBSERVABILITY_CURSOR_BASE64URL_CHARS
                    for character in cursor
                )
            ):
                raise ValueError("cursor encoding is invalid")
            encoded = cursor.encode("ascii")
            raw = base64.b64decode(
                encoded + b"=" * (-len(encoded) % 4),
                altchars=b"-_",
                validate=True,
            )
            if base64.urlsafe_b64encode(raw).decode().rstrip("=") != cursor:
                raise ValueError("cursor encoding is not canonical")
            if len(raw) <= (
                PLAN_OBSERVABILITY_CURSOR_NONCE_BYTES
                + PLAN_OBSERVABILITY_CURSOR_TAG_BYTES
            ):
                raise ValueError("cursor is truncated")
            nonce = raw[:PLAN_OBSERVABILITY_CURSOR_NONCE_BYTES]
            payload = self._plan_observability_cursor_aead.decrypt(
                nonce,
                raw[PLAN_OBSERVABILITY_CURSOR_NONCE_BYTES:],
                PLAN_OBSERVABILITY_CURSOR_ASSOCIATED_DATA,
            )
            value = json.loads(payload.decode("utf-8"))
            canonical_payload = json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            if canonical_payload != payload:
                raise ValueError("cursor claims are not canonical")
            required = {
                "version",
                "plan_id",
                "plan_hash",
                "evidence_fingerprint",
                "section",
                "ordering_version",
                "full_set_fingerprint",
                "offset",
                "fragment_offset",
                "fragment_index",
                "record_fingerprint",
                "page_size",
            }
            if not isinstance(value, dict) or set(value) != required:
                raise ValueError("cursor fields are invalid")
            plan_id = value["plan_id"]
            if (
                not isinstance(plan_id, str)
                or not plan_id
                or len(plan_id) > 256
            ):
                raise ValueError("cursor plan_id is invalid")
            for field in (
                "plan_hash",
                "evidence_fingerprint",
                "full_set_fingerprint",
                "record_fingerprint",
            ):
                field_value = value[field]
                if (
                    not isinstance(field_value, str)
                    or len(field_value) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in field_value
                    )
                ):
                    raise ValueError(f"cursor {field} is invalid")
            if value["section"] not in (
                "summary",
                "obligation_evidence",
                "downstream_profiles",
            ):
                raise ValueError("cursor section is invalid")
            if (
                type(value["version"]) is not int
                or not 1 <= value["version"] <= 255
                or type(value["ordering_version"]) is not int
                or not 1 <= value["ordering_version"] <= 255
            ):
                raise ValueError("cursor version is invalid")
            if (
                type(value["offset"]) is not int
                or not 0
                <= value["offset"]
                <= PLAN_OBSERVABILITY_CURSOR_MAX_OFFSET
                or type(value["fragment_offset"]) is not int
                or not 0
                <= value["fragment_offset"]
                <= PLAN_OBSERVABILITY_CURSOR_MAX_OFFSET
                or type(value["fragment_index"]) is not int
                or not 0
                <= value["fragment_index"]
                <= PLAN_OBSERVABILITY_CURSOR_MAX_OFFSET
            ):
                raise ValueError("cursor offset is invalid")
            if bool(value["fragment_offset"]) != bool(
                value["fragment_index"]
            ):
                raise ValueError("cursor fragment position is invalid")
            if (
                value["section"] != "downstream_profiles"
                and (value["fragment_offset"] or value["fragment_index"])
            ):
                raise ValueError("cursor fragment section is invalid")
            if (
                type(value["page_size"]) is not int
                or not 1
                <= value["page_size"]
                <= PLAN_OBSERVABILITY_MAX_PAGE_SIZE
            ):
                raise ValueError("cursor page size is invalid")
            return value
        except Exception as exc:
            raise GovernanceError(
                ErrorCode.INVALID_CURSOR,
                details={
                    "field": "cursor",
                    "reason": "integrity_or_format_invalid",
                    "operation": "get_change_plan",
                },
            ) from exc

    @staticmethod
    def _plan_observability_encoded_chars(value: dict[str, Any]) -> int:
        return len(
            json.dumps(
                value,
                ensure_ascii=True,
                indent=2,
                default=str,
            )
        )

    @staticmethod
    def _plan_observability_record_bytes(item: dict[str, Any]) -> bytes:
        try:
            return json.dumps(
                item,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc

    @staticmethod
    def _plan_observability_fragment(
        *,
        item: dict[str, Any],
        record_bytes: bytes,
        logical_record_index: int,
        fragment_index: int,
        byte_start: int,
        byte_end: int,
    ) -> dict[str, Any]:
        payload = base64.urlsafe_b64encode(
            record_bytes[byte_start:byte_end]
        ).decode("ascii").rstrip("=")
        material = {
            "model": PLAN_OBSERVABILITY_FRAGMENT_MODEL,
            "logical_record_index": logical_record_index,
            "logical_record_fingerprint": stable_hash(item),
            "profile_fingerprint": str(item.get("profile_fingerprint") or ""),
            "fragment_index": fragment_index,
            "byte_start": byte_start,
            "byte_end": byte_end,
            "total_bytes": len(record_bytes),
            "is_final": byte_end == len(record_bytes),
            "payload_encoding": "canonical-json-utf8-base64url-v1",
            "payload": payload,
        }
        return {
            **material,
            "fragment_fingerprint": stable_hash(material),
        }

    def _plan_observability_cursor_claims(
        self,
        *,
        plan_id: str,
        public: dict[str, Any],
        summary: dict[str, Any],
        detail_section: str,
        full_set_fingerprint: str,
        items: list[dict[str, Any]],
        offset: int,
        fragment_offset: int,
        fragment_index: int,
        page_size: int,
    ) -> dict[str, Any]:
        if not 0 <= offset < len(items):
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "cursor_offset_not_continuable"},
            )
        return {
            "version": PLAN_OBSERVABILITY_CURSOR_VERSION,
            "plan_id": plan_id,
            "plan_hash": public.get("plan_hash"),
            "evidence_fingerprint": summary.get("evidence_fingerprint"),
            "section": detail_section,
            "ordering_version": PLAN_OBSERVABILITY_ORDERING_VERSION,
            "full_set_fingerprint": full_set_fingerprint,
            "offset": offset,
            "fragment_offset": fragment_offset,
            "fragment_index": fragment_index,
            "record_fingerprint": stable_hash(items[offset]),
            "page_size": page_size,
        }

    # HAMCP-274 F: the governed create response omits paged evidence lists
    # once the plan would exceed the response budget.  Every omitted list is
    # named with its exact count and remains readable through the existing
    # get_change_plan detail sections; the plan hash and the evidence
    # fingerprint still bind the complete persisted inputs.
    _HELPER_PLAN_PAGED_SECTIONS = (
        ("obligation_evidence", "obligation_evidence"),
        ("downstream_profiles", "downstream_profiles"),
        ("selector_authority_diagnostics", "summary"),
    )

    def _bounded_helper_plan_public(
        self,
        public: dict[str, Any],
        *,
        response_limit: int = 60_000,
    ) -> dict[str, Any]:
        budget = max(
            4_096,
            int(response_limit) - PLAN_OBSERVABILITY_RESPONSE_HEADROOM_CHARS,
        )
        if self._plan_observability_encoded_chars(public) <= budget:
            return public
        compact = deepcopy(public)
        binding = self._public_helper_dependency_binding(compact)
        omitted: dict[str, Any] = {}
        if binding is not None:
            for key, section in self._HELPER_PLAN_PAGED_SECTIONS:
                items = binding.pop(key, None)
                total = len(items) if isinstance(items, list) else 0
                omitted[key] = {
                    "returned_count": 0,
                    "total_count": total,
                    "truncated": total > 0,
                    "detail_section": section,
                }
        paging = {
            "response_compacted": True,
            "paging_tool": "get_change_plan",
            "plan_id": public.get("plan_id"),
            "omitted_sections": omitted,
        }
        compact["response_paging"] = paging
        if self._plan_observability_encoded_chars(compact) > budget:
            compact = {
                **self._compact_plan_observability_core(public),
                "response_paging": {
                    **paging,
                    "base_plan_projection_compacted": True,
                },
            }
        return compact

    @staticmethod
    def _compact_plan_observability_core(
        public: dict[str, Any]
    ) -> dict[str, Any]:
        keys = (
            "plan_id",
            "plan_version",
            "contract_version",
            "plan_family",
            "created_at",
            "updated_at",
            "expires_at",
            "title",
            "status",
            "target",
            "operation",
            "risk",
            "policy_decision",
            "approval_lifecycle",
            "approval_bundle_state",
            "approval_effect",
            "dispatch_may_have_occurred",
            "status_is_legacy",
            "authoritative_lifecycle_field",
            "approval_actionable",
            "approval_challenge_created",
            "helper_dependency_replan_required",
            "next_required_operation",
            "plan_hash",
            "apply_allowed",
            "execution_task",
            "execution_outcome",
            "failure_information",
            "rollback",
        )
        value = {key: deepcopy(public[key]) for key in keys if key in public}
        if public.get("authoritative_verification_field") == (
            "execution_task.verification_summary"
        ):
            value["authoritative_verification_field"] = public[
                "authoritative_verification_field"
            ]
        return value

    def get_plan_observability(
        self,
        plan_id: str,
        *,
        detail_section: str = "summary",
        cursor: str = "",
        page_size: int = PLAN_OBSERVABILITY_DEFAULT_PAGE_SIZE,
        response_limit: int = 60_000,
    ) -> dict[str, Any]:
        """Return a bounded, persisted-only change-plan projection.

        The canonical summary is independent of the selected detail page.  No
        dependency reader, provider, approval, lock, or persistence method is
        called by this projection.
        """

        if detail_section not in PLAN_OBSERVABILITY_SECTIONS:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"field": "detail_section"},
            )
        if (
            type(page_size) is not int
            or not 1 <= page_size <= PLAN_OBSERVABILITY_MAX_PAGE_SIZE
        ):
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"field": "page_size"},
            )
        decoded_cursor: dict[str, Any] | None = None
        if cursor:
            decoded_cursor = self._decode_plan_observability_cursor(cursor)
            if (
                decoded_cursor.get("version")
                != PLAN_OBSERVABILITY_CURSOR_VERSION
                or decoded_cursor.get("ordering_version")
                != PLAN_OBSERVABILITY_ORDERING_VERSION
            ):
                raise GovernanceError(
                    ErrorCode.INVALID_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "unsupported_version",
                        "operation": "get_change_plan",
                    },
                )
            if (
                decoded_cursor.get("plan_id") != plan_id
                or decoded_cursor.get("section") != detail_section
            ):
                raise GovernanceError(
                    ErrorCode.STALE_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "plan_or_section_binding_changed",
                        "operation": "get_change_plan",
                    },
                )
            if decoded_cursor.get("page_size") != page_size:
                raise GovernanceError(
                    ErrorCode.INVALID_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "page_size_mismatch",
                        "operation": "get_change_plan",
                    },
                )
        try:
            plan = self._load_for_projection(plan_id)
        except GovernanceError as exc:
            if cursor and exc.code in {
                ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
                ErrorCode.APPROVAL_PRINCIPAL_MISMATCH,
                ErrorCode.APPROVAL_SEQUENCE_FAILURE,
            }:
                raise GovernanceError(
                    ErrorCode.STALE_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "persisted_authority_changed",
                        "operation": "get_change_plan",
                    },
                ) from exc
            raise
        persisted_plan_hash = self.plan_hash(plan)
        effective_plan = self._project_effective_lifecycle(plan)
        public = self._public_plan_observability_projection(effective_plan)
        public["plan_hash"] = persisted_plan_hash
        public_binding = self._public_helper_dependency_binding(public)
        binding = public_binding or {}
        raw_obligations = binding.get("obligation_evidence")
        raw_profiles = binding.get("downstream_profiles")
        raw_selector_authority = binding.get(
            "selector_authority_diagnostics"
        )
        if raw_obligations is not None and not isinstance(raw_obligations, list):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if raw_profiles is not None and not isinstance(raw_profiles, list):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if raw_selector_authority is not None and not isinstance(
            raw_selector_authority, list
        ):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if any(not isinstance(item, dict) for item in raw_obligations or []):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if any(not isinstance(item, dict) for item in raw_profiles or []):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if any(
            not isinstance(item, dict)
            for item in raw_selector_authority or []
        ):
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        obligation_evidence = sorted(
            (deepcopy(item) for item in raw_obligations or []),
            key=lambda item: self._plan_observability_sort_key(
                "obligation_evidence", item
            ),
        )
        downstream_profiles = sorted(
            (deepcopy(item) for item in raw_profiles or []),
            key=lambda item: self._plan_observability_sort_key(
                "downstream_profiles", item
            ),
        )
        selector_authority = sorted(
            (deepcopy(item) for item in raw_selector_authority or []),
            key=lambda item: self._plan_observability_sort_key(
                "selector_authority", item
            ),
        )
        summary = self._plan_observability_summary(
            public=public,
            binding=public_binding,
            obligation_evidence=obligation_evidence,
            downstream_profiles=downstream_profiles,
            selector_authority=selector_authority,
        )
        compact_public = deepcopy(public)
        compact_binding = self._public_helper_dependency_binding(compact_public)
        if compact_binding is not None:
            compact_binding.pop("obligation_evidence", None)
            compact_binding.pop("downstream_profiles", None)
            compact_binding.pop("selector_authority_diagnostics", None)
        detail: dict[str, Any] = {
            "section": detail_section,
            "ordering_version": PLAN_OBSERVABILITY_ORDERING_VERSION,
            "returned_count": 0,
            "completed_logical_record_count": 0,
            "returned_fragment_count": 0,
            "total_count": 0,
            "has_more": False,
            "next_cursor": None,
            "full_set_fingerprint": None,
            "items": [],
            "fragment_model": (
                PLAN_OBSERVABILITY_FRAGMENT_MODEL
                if detail_section == "downstream_profiles"
                else None
            ),
            "fragments": [],
        }
        result = {
            "canonical_summary": summary,
            **compact_public,
            "detail": detail,
        }
        response_budget = max(
            4_096,
            int(response_limit) - PLAN_OBSERVABILITY_RESPONSE_HEADROOM_CHARS,
        )
        if self._plan_observability_encoded_chars(result) > response_budget:
            summary["base_plan_projection_compacted"] = True
            result = {
                "canonical_summary": summary,
                **self._compact_plan_observability_core(public),
                "detail": detail,
            }
        if self._plan_observability_encoded_chars(result) > response_budget:
            raise GovernanceError(
                ErrorCode.INVALID_REQUEST,
                details={"reason": "plan_summary_exceeds_response_budget"},
            )
        # Preserve the exact historical summary projection when a persisted
        # plan predates selector diagnostics.  Fresh v12 plans use the same
        # section's existing item/cursor envelope below.
        if detail_section == "summary" and not selector_authority:
            if decoded_cursor is not None:
                raise GovernanceError(
                    ErrorCode.STALE_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "selector_authority_binding_changed",
                        "operation": "get_change_plan",
                    },
                )
            return result
        items = (
            selector_authority
            if detail_section == "summary"
            else obligation_evidence
            if detail_section == "obligation_evidence"
            else downstream_profiles
        )
        full_set_fingerprint = stable_hash(items)
        offset = 0
        fragment_offset = 0
        fragment_index = 0
        if decoded_cursor is not None:
            if (
                decoded_cursor.get("plan_hash") != public.get("plan_hash")
                or decoded_cursor.get("evidence_fingerprint")
                != summary.get("evidence_fingerprint")
                or decoded_cursor.get("full_set_fingerprint")
                != full_set_fingerprint
            ):
                raise GovernanceError(
                    ErrorCode.STALE_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "plan_or_evidence_binding_changed",
                        "operation": "get_change_plan",
                    },
                )
            offset = decoded_cursor["offset"]
            fragment_offset = decoded_cursor["fragment_offset"]
            fragment_index = decoded_cursor["fragment_index"]
        if offset > len(items) or (decoded_cursor is not None and offset == len(items)):
            raise GovernanceError(
                ErrorCode.INVALID_CURSOR,
                details={
                    "field": "cursor",
                    "reason": "offset_out_of_range",
                    "operation": "get_change_plan",
                },
            )
        if decoded_cursor is not None and decoded_cursor.get(
            "record_fingerprint"
        ) != stable_hash(items[offset]):
            raise GovernanceError(
                ErrorCode.STALE_CURSOR,
                details={
                    "field": "cursor",
                    "reason": "logical_record_binding_changed",
                    "operation": "get_change_plan",
                },
            )
        if fragment_offset and detail_section != "downstream_profiles":
            raise GovernanceError(
                ErrorCode.INVALID_CURSOR,
                details={
                    "field": "cursor",
                    "reason": "fragment_section_mismatch",
                    "operation": "get_change_plan",
                },
            )
        detail.update(
            {
                "total_count": len(items),
                "full_set_fingerprint": full_set_fingerprint,
            }
        )
        if not fragment_offset:
            for item in items[offset : offset + page_size]:
                candidate = deepcopy(detail["items"])
                candidate.append(item)
                detail["items"] = candidate
                detail["returned_count"] = len(candidate)
                detail["completed_logical_record_count"] = len(candidate)
                if (
                    self._plan_observability_encoded_chars(result)
                    > response_budget
                ):
                    detail["items"].pop()
                    detail["returned_count"] = len(detail["items"])
                    detail["completed_logical_record_count"] = len(
                        detail["items"]
                    )
                    break

        if offset < len(items) and not detail["items"]:
            if detail_section != "downstream_profiles":
                raise GovernanceError(
                    ErrorCode.INVALID_REQUEST,
                    details={
                        "reason": "detail_record_exceeds_response_budget"
                    },
                )
            record_bytes = self._plan_observability_record_bytes(items[offset])
            if fragment_offset >= len(record_bytes):
                raise GovernanceError(
                    ErrorCode.INVALID_CURSOR,
                    details={
                        "field": "cursor",
                        "reason": "fragment_offset_out_of_range",
                        "operation": "get_change_plan",
                    },
                )
            summary["base_plan_projection_compacted"] = True
            result = {
                "canonical_summary": summary,
                **self._compact_plan_observability_core(public),
                "detail": detail,
            }
            maximum = min(
                PLAN_OBSERVABILITY_FRAGMENT_BYTES,
                len(record_bytes) - fragment_offset,
            )
            low = 1
            high = maximum
            selected: tuple[dict[str, Any], str | None, bool] | None = None
            while low <= high:
                length = (low + high) // 2
                byte_end = fragment_offset + length
                fragment = self._plan_observability_fragment(
                    item=items[offset],
                    record_bytes=record_bytes,
                    logical_record_index=offset,
                    fragment_index=fragment_index,
                    byte_start=fragment_offset,
                    byte_end=byte_end,
                )
                fragment_complete = byte_end == len(record_bytes)
                has_more = not (
                    fragment_complete and offset + 1 == len(items)
                )
                next_cursor = None
                if has_more:
                    next_offset = offset + (1 if fragment_complete else 0)
                    next_fragment_offset = 0 if fragment_complete else byte_end
                    next_fragment_index = (
                        0 if fragment_complete else fragment_index + 1
                    )
                    next_cursor = self._encode_plan_observability_cursor(
                        self._plan_observability_cursor_claims(
                            plan_id=plan_id,
                            public=public,
                            summary=summary,
                            detail_section=detail_section,
                            full_set_fingerprint=full_set_fingerprint,
                            items=items,
                            offset=next_offset,
                            fragment_offset=next_fragment_offset,
                            fragment_index=next_fragment_index,
                            page_size=page_size,
                        )
                    )
                detail.update(
                    {
                        "returned_count": 0,
                        "completed_logical_record_count": (
                            1 if fragment_complete else 0
                        ),
                        "returned_fragment_count": 1,
                        "has_more": has_more,
                        "next_cursor": next_cursor,
                        "items": [],
                        "fragments": [fragment],
                    }
                )
                if (
                    self._plan_observability_encoded_chars(result)
                    <= response_budget
                ):
                    selected = (fragment, next_cursor, has_more)
                    low = length + 1
                else:
                    high = length - 1
            if selected is None:
                raise GovernanceError(
                    ErrorCode.INVALID_REQUEST,
                    details={
                        "reason": "detail_fragment_exceeds_response_budget"
                    },
                )
            fragment, next_cursor, has_more = selected
            detail.update(
                {
                    "returned_count": 0,
                    "completed_logical_record_count": (
                        1 if fragment["is_final"] else 0
                    ),
                    "returned_fragment_count": 1,
                    "has_more": has_more,
                    "next_cursor": next_cursor,
                    "items": [],
                    "fragments": [fragment],
                }
            )
            return result

        next_offset = offset + len(detail["items"])
        detail["has_more"] = next_offset < len(items)
        if detail["has_more"]:
            detail["next_cursor"] = self._encode_plan_observability_cursor(
                self._plan_observability_cursor_claims(
                    plan_id=plan_id,
                    public=public,
                    summary=summary,
                    detail_section=detail_section,
                    full_set_fingerprint=full_set_fingerprint,
                    items=items,
                    offset=next_offset,
                    fragment_offset=0,
                    fragment_index=0,
                    page_size=page_size,
                )
            )
        return result

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        plan = self._load_for_projection(plan_id)
        self._resolve_lifecycle(plan)
        return self._public(plan)

    def _resolved_plans_with_projection_failures(
        self,
        *,
        validate_policy: bool = True,
        ctx: ValidationContext | None = None,
    ) -> tuple[
        list[ChangePlan],
        list[tuple[ChangePlan, ErrorCode]],
    ]:
        """Resolve readable records while isolating bounded plan failures."""

        try:
            plans = self.repository.list()
        except ChangePlanStorageError as exc:
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR
            ) from exc
        resolved: list[ChangePlan] = []
        failures: list[tuple[ChangePlan, ErrorCode]] = []
        for plan in plans:
            try:
                self._require_v2_persisted_plan_safe(plan)
                if validate_policy and plan.policy_decision is not None:
                    self._require_projection_policy_snapshot(plan)
                # HAMCP-768 D1h: sync health passes its context; load,
                # detector and transition share one synchronous section.
                self._resolve_lifecycle(
                    plan,
                    before_persist=(
                        None if ctx is None
                        else lambda plan=plan: self._before_lifecycle_write(
                            plan, ctx
                        )
                    ),
                )
            except GovernanceError as exc:
                if (
                    exc.code not in PLAN_PROJECTION_FAILURE_CODES
                    and not self._is_plan_gap(plan.plan_id, exc)
                ):
                    raise
                failures.append((plan, exc.code))
                continue
            resolved.append(plan)
        resolved, failures = self._with_storage_gaps(resolved, failures)
        return resolved, sorted(
            failures,
            key=lambda item: item[0].plan_id,
        )

    def _with_storage_gaps(
        self,
        resolved: list[ChangePlan],
        failures: list[tuple[ChangePlan, ErrorCode]],
    ) -> tuple[list[ChangePlan], list[tuple[ChangePlan, ErrorCode]]]:
        """HAMCP-830: each plan with an unusable record as one failure."""

        gaps = self._storage_gaps()
        if not gaps:
            return resolved, failures
        named = {plan.plan_id for plan, _code in failures}
        return (
            [plan for plan in resolved if plan.plan_id not in gaps],
            failures + [
                (UnreadablePlan(plan_id), code)
                for plan_id, code in gaps.items() if plan_id not in named
            ],
        )

    def _resolved_plan_ids(
        self,
        plan_ids: tuple[str, ...],
        *,
        validate_policy: bool = True,
        ctx: ValidationContext | None = None,
        gaps: bool = False,
    ) -> tuple[
        list[ChangePlan],
        list[tuple[ChangePlan, ErrorCode]],
    ]:
        """Reload and validate only navigation-selected plan authorities.

        HAMCP-830: with ``gaps`` a plan that cannot be used is one failure
        and the others are still returned.
        """

        resolved: list[ChangePlan] = []
        failures: list[tuple[ChangePlan, ErrorCode]] = []
        for plan_id in plan_ids:
            try:
                plan = (
                    self._load_for_projection(plan_id)
                    if validate_policy
                    else self._load(plan_id)
                )
                # HAMCP-768 D1h: the list candidate passes its page context.
                self._resolve_lifecycle(
                    plan,
                    before_persist=(
                        None if ctx is None
                        else lambda plan=plan: self._before_lifecycle_write(
                            plan, ctx
                        )
                    ),
                )
            except GovernanceError as exc:
                if exc.code not in PLAN_PROJECTION_FAILURE_CODES:
                    if not gaps or not self._is_plan_gap(plan_id, exc):
                        raise
                    failures.append((UnreadablePlan(plan_id), exc.code))
                    continue
                try:
                    failed_plan = self.repository.get(plan_id)
                except ChangePlanStorageError:
                    failed_plan = None
                if failed_plan is not None:
                    failures.append((failed_plan, exc.code))
                continue
            resolved.append(plan)
        return resolved, failures

    def resolved_plans(
        self, *, validate_policy: bool = True
    ) -> list[ChangePlan]:
        """Return persisted plans after applying the shared effective lifecycle."""

        plans, failures = self._resolved_plans_with_projection_failures(
            validate_policy=validate_policy
        )
        if failures:
            failed_plan, error_code = failures[0]
            raise GovernanceError(
                error_code,
                details={"resource_id": failed_plan.plan_id},
            )
        return plans

    def _plan_list_candidate(
        self,
        plan_id: str,
        status: str,
        failures: list[tuple[ChangePlan, ErrorCode]],
        *,
        rebuilding: bool,
        ctx: ValidationContext,
    ) -> Any:
        """The loaded, validated plan for one candidate, or None when it is
        not listed.

        A projection failure is appended to ``failures``. On a page served
        from a stale index (``rebuilding``) a candidate whose record has gone
        returns ``_VANISHED`` instead of failing the call (G14).
        """

        try:
            plans, candidate_failures = self._resolved_plan_ids(
                (plan_id,), ctx=ctx, gaps=True
            )
        except GovernanceError as exc:
            if rebuilding and exc.code == ErrorCode.CHANGE_PLAN_NOT_FOUND:
                return _VANISHED
            raise
        failures.extend(candidate_failures)
        if not plans:
            return None
        plan = plans[0]
        try:
            effective_status = self._effective_plan_status(plan)
        except GovernanceError as exc:
            if (
                exc.code not in PLAN_PROJECTION_FAILURE_CODES
                and not self._is_plan_gap(plan.plan_id, exc)
            ):
                raise
            failures.append((plan, exc.code))
            return None
        if status and effective_status != status:
            return None
        return plan

    def _plan_list_summary(
        self,
        plan: ChangePlan,
        failures: list[tuple[ChangePlan, ErrorCode]],
    ) -> Generator[None, None, dict[str, Any] | None]:
        """The page row for a listed plan, in the steps of ``_summary_steps``;
        a projection failure is appended to ``failures`` instead."""

        try:
            return (yield from self._summary_steps(plan))
        except GovernanceError as exc:
            if (
                exc.code not in PLAN_PROJECTION_FAILURE_CODES
                and not self._is_plan_gap(plan.plan_id, exc)
            ):
                raise
            failures.append((plan, exc.code))
            return None

    def _fenced_plan_list_row(
        self,
        plan_id: str,
        plan: ChangePlan,
        failures: list[tuple[ChangePlan, ErrorCode]],
        ctx: ValidationContext,
    ) -> Generator[None, None, Any]:
        """HAMCP-738 D1a: the row for a loaded plan, built between in-row
        yields; ``_MOVED_ROW`` if the record moved across any of them.

        The first yield follows the load, the next ones are the row's own
        steps. After every yield the record's fence is compared with the one
        taken at the load before ``plan`` is used again, so no part of the
        row is built from a copy that is no longer the stored record.

        HAMCP-768 D1h (H1): every in-row yield is first followed by the
        page's context check, so no part of the row is built after a move.
        """

        fence = self.repository.record_fence(plan_id)
        steps = None
        while True:
            yield
            self._require_context(ctx)
            if fence is None or self.repository.record_fence(plan_id) != fence:
                return _MOVED_ROW
            if steps is None:
                steps = self._plan_list_summary(plan, failures)
            try:
                next(steps)
            except StopIteration as stop:
                return stop.value

    def _recheck_plan_page(
        self,
        status: str,
        candidates: tuple[str, ...],
        appended: list[tuple[str, tuple[Any, ...] | None, int]],
        selected: list[dict[str, Any]],
        positions: list[int],
        moved_ids: set[str],
        *,
        own_bumps: int,
        rebuilding: bool,
    ) -> bool:
        """HAMCP-738 D1a (R1-01): compare the walk with the store after its
        last yield; returns whether the page is rebuilding.

        The yields between rows let the loop save, add or remove plans after
        a row was appended. A row whose fence changed since it was appended
        is dropped from ``selected`` and ``positions`` and added to
        ``moved_ids``. The walk's own lifecycle saves after a row are not a
        change to it: its fence must show the store generation it was
        appended under plus exactly the walk's own bumps since then
        (``own_bumps``, a running count each ``appended`` entry also holds),
        so any other writer's bump still drops it. An index that is no
        longer current makes the page ``rebuilding`` (the single-flight job
        rule is unchanged). On a current index whose candidate list changed,
        each id that joined or left it is added to ``moved_ids``; when only
        the order changed, the first candidate is. So ``current`` with
        ``partial: false`` means nothing moved during the walk other than
        the walk's own lifecycle saves.
        """

        for position in range(len(appended) - 1, -1, -1):
            plan_id, fence, bumps_before = appended[position]
            if fence is not None:
                fence = (fence[0] + own_bumps - bumps_before, *fence[1:])
            if fence is None or self.repository.record_fence(plan_id) != fence:
                del selected[position]
                del positions[position]
                moved_ids.add(plan_id)
        if rebuilding:
            return True
        if not self._projection_index_current():
            self._start_projection_rebuild()
            return True
        now = self.repository.published_navigation_plan_ids(status=status)
        if now != candidates:
            changed = set(now).symmetric_difference(candidates)
            moved_ids.update(changed or {candidates[0]})
        return False

    def list_plans(
        self,
        status: str = "",
        limit: int = 20,
        *,
        cursor: str = "",
        page_budget_chars: int | None = None,
    ) -> dict[str, Any]:
        """One page of plan summaries, built in a single call.

        HAMCP-738 D1a: on the event loop this blocks it for the whole page;
        ``async_list_plans`` builds the same page in slices.
        """

        # HAMCP-768 D1h: a page whose validation context moved is discarded
        # and walked once more from the same cursor, on the same deadline; a
        # second move refuses.
        deadline = self._plan_list_clock() + self._plan_list_time_budget
        for attempt in range(2):
            walk = self._plan_page_walk(
                status, limit, cursor=cursor,
                page_budget_chars=page_budget_chars, deadline=deadline,
            )
            try:
                while True:
                    try:
                        next(walk)
                    except StopIteration as stop:
                        return stop.value
            except ValidationContextSuperseded:
                if attempt:
                    raise _validation_context_refusal() from None
        raise AssertionError("unreachable")

    async def async_list_plans(
        self,
        status: str = "",
        limit: int = 20,
        *,
        cursor: str = "",
        page_budget_chars: int | None = None,
    ) -> dict[str, Any]:
        """HAMCP-738 D1a: ``list_plans``, yielding the event loop inside and
        between rows, so the loop is blocked for about half a row at a time.

        The page budget stays wall-clock time, so other work that runs while
        this yields also uses it.

        HAMCP-768 D1h: as ``list_plans``, a page whose validation context
        moved is walked once more from the same cursor and deadline, and a
        second move refuses.
        """

        deadline = self._plan_list_clock() + self._plan_list_time_budget
        for attempt in range(2):
            walk = self._plan_page_walk(
                status, limit, cursor=cursor,
                page_budget_chars=page_budget_chars, deadline=deadline,
            )
            try:
                while True:
                    try:
                        next(walk)
                    except StopIteration as stop:
                        return stop.value
                    await _yield_to_due_work()
            except ValidationContextSuperseded:
                if attempt:
                    raise _validation_context_refusal() from None
            finally:
                walk.close()
        raise AssertionError("unreachable")

    def _plan_page_walk(
        self,
        status: str,
        limit: int,
        *,
        cursor: str,
        page_budget_chars: int | None,
        deadline: float | None = None,
    ) -> Generator[None, None, dict[str, Any]]:
        """The page walk for both entry points; each bare ``yield`` is a
        point where ``async_list_plans`` lets the loop run.

        HAMCP-738 D1a: two yields sit inside a row: after the plan is loaded
        and validated, and after the summary's full stored-record check.
        Across either, another task can quarantine, retire, rewrite or move
        that record, so the row is built on only while ``record_fence`` is
        unchanged; otherwise it is dropped, counted in ``moved_candidates``
        and the page is partial. The yields between rows are checked once,
        after the last yield (``_recheck_plan_page``, R1-01).

        HAMCP-768 D1h: the page validates under one context captured here.
        Every yield, in a row or between rows, is followed by its check, so
        ``_recheck_plan_page`` runs under it, and the single ``return``
        checks it last. A move raises ``ValidationContextSuperseded`` to the
        driver, which discards the page. ``deadline`` is the driver's, kept
        across that one restart.
        """

        started = time.monotonic()
        ctx = self._capture_validation_context()
        # HAMCP-528 (PC-1): the cursor is checked before the read. The match
        # set is the navigation index's candidates for the status filter, in
        # index order, read without loading any plan; the set digest, offset
        # and total count candidates. Plans are loaded only for the page.
        codec = PLAN_LIST_CURSORS
        fingerprint = codec.fingerprint({"status": status or ""})
        position = paging.open_cursor(codec, cursor, fingerprint)
        # HAMCP-738 D1a: on the event loop a stale index is never rebuilt
        # in-call (13.8 s at house scale). The page is served from the last
        # published navigation and projection indexes, says so, and one
        # background job rebuilds them. Every returned row is still loaded and
        # rescanned below, as before. Without a running loop (sync callers,
        # startup) the in-call rebuild is unchanged.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop = False
        else:
            on_loop = True
        rebuilding = False
        try:
            if on_loop:
                rebuilding = not self._projection_index_current()
                if rebuilding:
                    self._start_projection_rebuild()
                plan_metrics = self.repository.navigation_metrics(
                    validated=True
                )
                candidates = self.repository.published_navigation_plan_ids(
                    status=status
                )
            else:
                plan_metrics = self.repository.navigation_metrics()
                self._ensure_projection_index_current()
                candidates = self.repository.navigation_plan_ids(
                    status=status
                )
        except ChangePlanStorageError as exc:
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR
            ) from exc
        digest = paging.set_digest(codec, candidates)
        offset = position.require_set(codec, digest, len(candidates))
        selected: list[dict[str, Any]] = []
        positions: list[int] = []
        bounded_limit = max(1, min(limit, 100))
        enumerated = 0
        failures: list[tuple[ChangePlan, ErrorCode]] = []
        index = offset
        # HAMCP-626: building a row rescans the stored plan, and this read runs
        # on the event loop. Once the rows kept so far fill the page budget,
        # no later row can be returned, so none is built. A row over half the
        # budget is not counted: fill_page may omit it by name instead of
        # stopping, so counting it could cut a page the earlier walk filled.
        budget_chars = 0
        # HAMCP-626 (D25): the same stop on wall-clock time. HAMCP-738 D1a
        # (G2, G3): it is checked after every examined candidate, kept or
        # skipped, so a filter that skips many candidates also stops on time;
        # the first candidate is always examined, so scan_end advances and
        # the cursor moves on even when the page has no rows.
        if deadline is None:
            deadline = self._plan_list_clock() + self._plan_list_time_budget
        time_stopped = False
        vanished = 0
        moved_ids: set[str] = set()
        appended: list[tuple[str, tuple[Any, ...] | None, int]] = []
        # HAMCP-738 D1a (self-save ruling): the store generation bumps this
        # walk caused itself, by resolving a candidate's lifecycle (an expiry
        # or challenge invalidation is saved there).
        own_bumps = 0
        while len(selected) < bounded_limit and index < len(candidates):
            plan_id = candidates[index]
            index += 1
            enumerated += 1
            row = None
            generation = self.repository.generation
            plan = self._plan_list_candidate(
                plan_id, status, failures, rebuilding=rebuilding, ctx=ctx
            )
            # No yield inside the call, and plans are saved only on the loop
            # thread, so every bump across it is this walk's own.
            own_bumps += self.repository.generation - generation
            if plan is _VANISHED:
                vanished += 1
                plan = None
            if plan is not None:
                row = yield from self._fenced_plan_list_row(
                    plan_id, plan, failures, ctx
                )
                if row is _MOVED_ROW:
                    # Never summarised from the object loaded before a yield.
                    moved_ids.add(plan_id)
                    row = None
            if row is not None:
                selected.append(row)
                positions.append(index - 1)
                if on_loop:
                    # No yield since the row's last in-row check, so this is
                    # the fence the row was built under.
                    appended.append(
                        (
                            plan_id,
                            self.repository.record_fence(plan_id),
                            own_bumps,
                        )
                    )
                if page_budget_chars is not None:
                    size = len(
                        json.dumps(row, separators=(",", ":"), default=str)
                    )
                    if size <= page_budget_chars // 2:
                        budget_chars += size + 1
                        if budget_chars >= page_budget_chars:
                            break
            if (
                len(selected) < bounded_limit
                and self._plan_list_clock() >= deadline
            ):
                time_stopped = True
                break
            yield
            # HAMCP-768 D1h (H1): the between-row check; with the in-row
            # ones, no yield precedes _recheck_plan_page unchecked.
            self._require_context(ctx)
        if on_loop:
            rebuilding = self._recheck_plan_page(
                status, candidates, appended, selected, positions, moved_ids,
                own_bumps=own_bumps, rebuilding=rebuilding,
            )
        moved = len(moved_ids)
        indexed_failures = {
            **self._projection_failure_index, **self._storage_gaps(),
        }
        for plan, error in failures:
            indexed_failures[plan.plan_id] = error
        # HAMCP-633: the failures belong to the result set, not to a page, so
        # only the first page (no cursor) lists the rows; later pages keep the
        # result-set count and partial flag and say the rows are not repeated.
        list_failures = not cursor
        projected_failures = [
            {
                # HAMCP-253 R2-M1 (Josh, 2026-11-03): the health rows' screen.
                # Order, bound and count still use the stored identifier.
                "plan_id": (
                    record_inspection.screened_record_id(plan_id, ctx.values)
                    or record_inspection.UNRECOGNIZED
                ),
                "error_code": error_code.value,
            }
            for plan_id, error_code in sorted(indexed_failures.items())[
                :MAX_PLAN_PROJECTION_FAILURES
            ]
        ]
        failures_truncated = len(indexed_failures) > len(projected_failures)
        if not list_failures:
            projected_failures = []
            failures_truncated = False
        self._record_hot_path_metrics(
            "list_change_plans",
            started=started,
            records_enumerated=enumerated,
            plans_before=plan_metrics,
            validated=on_loop,
        )
        projection_index: dict[str, Any] = {
            "status": "rebuilding" if rebuilding else "current",
            "published_at_rebuild": self._projection_index_rebuild_count,
        }
        if rebuilding:
            projection_index["vanished_candidates"] = vanished
        extra: dict[str, Any] = {
            "projection_failures": projected_failures,
            "projection_failures_listed_on_this_page": list_failures,
            "projection_failure_count": len(indexed_failures),
            "projection_failures_truncated": failures_truncated,
            # HAMCP-738 D1a: partial also covers a stale failure set, and a
            # plan that moved while the page yielded (a dropped row, or a
            # candidate that joined or left the list).
            "partial": bool(indexed_failures) or rebuilding or moved > 0,
            "projection_index": projection_index,
        }
        if moved:
            extra["moved_candidates"] = moved
        page = paging.fill_page(
            selected,
            codec=codec,
            query=fingerprint,
            digest=digest,
            offset=offset,
            total=len(candidates),
            row_key="plans",
            identity="plan_id",
            budget=page_budget_chars,
            legacy_truncated=False,
            extra=extra,
            positions=positions,
            scan_end=index,
        )
        if time_stopped and page["page_limit_reason"] == "limit":
            # fill_page saw a page that ended short of the limit and called it
            # "limit"; the walk stopped on time (a size stop keeps its reason).
            page["page_limit_reason"] = "time_limit"
        # HAMCP-768 D1h (H1): every exit passes this one check last.
        self._require_context(ctx)
        return page

    def approve(self, plan_id: str, expected_plan_hash: str, approval_note: str = "") -> dict[str, Any]:
        """Request external approval without granting authority to the MCP caller."""

        plan = self._load_for_projection(plan_id)
        if (
            plan.policy_decision is not None
            and plan.policy_decision.policy_version != POLICY_VERSION
            and not persisted_historical_policy_snapshot_matches(plan)
        ):
            self._require_policy_snapshot(plan)
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.EXPIRED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
        if plan.status == PlanStatus.REJECTED or plan.approval.state == ApprovalState.REJECTED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_REJECTED)
        if (
            plan.policy_decision is not None
            and plan.policy_decision.policy_version != POLICY_VERSION
            and self._is_effectively_prohibited_plan(plan)
        ):
            # Exact historical prohibited records retain their terminal
            # refusal outcome without being recomputed under current policy.
            raise GovernanceError(ErrorCode.PROHIBITED_CHANGE)
        self._require_policy_snapshot(plan)
        decision = plan.policy_decision
        if decision is None:
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_REQUIRED)
        if decision.policy_class == ApprovalPolicyClass.PROHIBITED:
            self._record(
                plan,
                "policy_approval_rejected",
                "rejected",
                error_code=ErrorCode.PROHIBITED_CHANGE.value,
            )
            raise GovernanceError(ErrorCode.PROHIBITED_CHANGE)
        if not self._helper_dependency_plan_is_actionable(plan):
            replan_required = self._helper_dependency_replan_required(plan)
            self._record(
                plan,
                (
                    "helper_dependency_replan_required"
                    if replan_required
                    else "helper_dependency_approval_rejected"
                ),
                "rejected",
                error_code=ErrorCode.OPERATIONAL_VALIDATION_FAILED.value,
            )
            raise GovernanceError(
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                details={
                    "resource_id": plan.plan_id,
                    "reason": (
                        "helper_dependency_evidence_superseded_replan_required"
                        if replan_required
                        else "helper_dependency_evidence_not_executable"
                    ),
                    "replan_required": replan_required,
                },
            )
        if plan.approval.authority_version != APPROVAL_AUTHORITY_VERSION:
            raise GovernanceError(
                ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
                details={"resource_id": plan.plan_id, "reason": "active_plan_must_be_recreated"},
            )
        # Final preparation is the last semantic recomputation. A failure here
        # cannot create an approval challenge or any durable execution task.
        self._require_configuration_projection(plan, recompute=True)
        self._require_dashboard_approval_projection(plan)
        self._require_current_normalization(plan)
        calculated = self.plan_hash(plan)
        if expected_plan_hash != calculated:
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        if self._active_challenge_matches(plan, calculated):
            return self._approval_pending_response(plan)
        if self._approval_bundle_state(plan) == "fully_approved" or (
            plan.approval.state == ApprovalState.CONSUMED
        ):
            raise GovernanceError(ErrorCode.APPROVAL_ALREADY_CONSUMED)
        if plan.status not in {PlanStatus.AWAITING_APPROVAL, PlanStatus.ROLLBACK_PENDING}:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_NOT_APPROVED)
        if not plan.validation_results.get("valid"):
            raise GovernanceError(
                ErrorCode.CONFIGURATION_VALIDATION_FAILED
                if plan.contract_version >= CONFIGURATION_PLAN_CONTRACT_VERSION
                else ErrorCode.AUTOMATION_VALIDATION_FAILED
            )
        if plan.approval.state == ApprovalState.EXTERNAL_PENDING:
            plan.approval.state = ApprovalState.INVALIDATED
            plan.approval.bundle_state = "invalidated"
            plan.approval.csrf_digest = None
            if plan.approval.elevated_risk_acknowledgement is not None:
                plan.approval.elevated_risk_acknowledgement.state = (
                    ApprovalState.INVALIDATED
                )
                plan.approval.elevated_risk_acknowledgement.csrf_digest = None
            self._record(plan, "external_approval_invalidated", "rejected")

        approval_kind = "rollback" if plan.status == PlanStatus.ROLLBACK_PENDING else "apply"
        requested_at = self._timestamp()
        challenge_expires = min(
            self.now() + APPROVAL_CHALLENGE_TTL,
            datetime.fromisoformat(plan.expires_at),
        ).isoformat()
        second_kind = second_action_kind(decision)
        safety_projection_hash: str | None = None
        if second_kind is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT:
            # D1: the acknowledgement binds the comparison recomputed from the
            # immutable plan, never a caller-supplied value.
            binding = safety_critical_binding(plan)
            if binding is None:
                raise GovernanceError(
                    ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                    details={
                        "resource_id": plan.plan_id,
                        "reason": "safety_critical_acknowledgement_unbindable",
                    },
                )
            safety_projection_hash = binding["projection_hash"]
        # HAMCP-191 A: the sanitized note is Engineering's own output; the
        # plan-content chokepoint keeps that exact object (D4 identity).
        with plan_output_registry() as note_registry:
            sanitized_note = sanitize_untrusted_data(
                approval_note[:500],
                known_secrets=self.sensitive_values,
                max_string=500,
                registry=note_registry,
            ).value
            plan.approval = ChangeApproval(
                state=ApprovalState.EXTERNAL_PENDING,
                authority_version=APPROVAL_AUTHORITY_VERSION,
                channel=APPROVAL_CHANNEL,
                bound_plan_hash=calculated,
                approval_kind=approval_kind,
                challenge_id=secrets.token_urlsafe(24),
                challenge_requested_at=requested_at,
                challenge_expires_at=challenge_expires,
                challenge_plan_version=plan.plan_version,
                challenge_target_type=plan.target_type,
                challenge_target_id=plan.target_id,
                challenge_operation=plan.operation.value,
                challenge_risk_level=plan.risk.level.value,
                request_note=sanitized_note if isinstance(sanitized_note, str) and sanitized_note else None,
                policy_decision_hash=decision.policy_decision_hash,
                policy_class=decision.policy_class.value,
                bundle_state="pending_plan_approval",
                elevated_risk_acknowledgement=(
                    ApprovalActionRecord(
                        kind=second_kind,
                        authority_version=(
                            second_action_authority_version(second_kind)
                        ),
                        bound_plan_hash=calculated,
                        policy_decision_hash=(
                            decision.policy_decision_hash
                        ),
                        policy_class=decision.policy_class.value,
                        risk_delta=decision.risk_delta.value,
                        physical_consequence=(
                            decision.physical_consequence.value
                        ),
                        safety_critical_projection_hash=(
                            safety_projection_hash
                        ),
                    )
                    if second_kind is not None
                    else None
                ),
            )
            self._record(plan, "external_approval_requested", "success")
        return self._approval_pending_response(plan)

    def _approval_pending_response(self, plan: ChangePlan) -> dict[str, Any]:
        action, challenge_id, requested_at, expires_at = (
            self._active_challenge_projection(plan)
        )
        summary = {
            "status": "approval_pending",
            "approval_lifecycle": self._approval_lifecycle(plan),
            "approval_bundle_state": self._approval_bundle_state(plan),
            "approval_challenge_created": True,
            "plan_id": plan.plan_id,
            "approval_kind": plan.approval.approval_kind,
            "approval_action": action,
            "bound_plan_hash": plan.approval.bound_plan_hash,
            "policy_decision_hash": plan.approval.policy_decision_hash,
            "policy_class": plan.approval.policy_class,
            "external_approval_required": True,
            "approval_channel": APPROVAL_CHANNEL,
            "challenge_id": challenge_id,
            "requested_at": requested_at,
            "challenge_expires_at": expires_at,
            "approval_ui": "Open the HA MCP Engineering approval panel in Home Assistant.",
            "plan_expires_at": plan.expires_at,
            "plan_status": plan.status.value,
            "approval_state": plan.approval.state.value,
            "authority_version": APPROVAL_AUTHORITY_VERSION,
        }
        if self.approval_notifications is not None:
            summary["approval_notification"] = (
                self.approval_notifications.status_for(challenge_id)
            )
        return summary

    @staticmethod
    def _active_challenge_projection(
        plan: ChangePlan,
    ) -> tuple[str, str | None, str | None, str | None]:
        acknowledgement = (
            plan.approval.elevated_risk_acknowledgement
        )
        if (
            plan.approval.state == ApprovalState.APPROVED
            and acknowledgement is not None
            and acknowledgement.state == ApprovalState.EXTERNAL_PENDING
        ):
            return (
                acknowledgement.kind.value,
                acknowledgement.challenge_id,
                acknowledgement.challenge_requested_at,
                acknowledgement.challenge_expires_at,
            )
        return (
            ApprovalActionKind.PLAN_APPROVAL.value,
            plan.approval.challenge_id,
            plan.approval.challenge_requested_at,
            plan.approval.challenge_expires_at,
        )

    def _active_challenge_matches(self, plan: ChangePlan, calculated: str) -> bool:
        approval = plan.approval
        action, challenge_id, _requested_at, expires_at = (
            self._active_challenge_projection(plan)
        )
        action_pending = (
            approval.state == ApprovalState.EXTERNAL_PENDING
            if action == ApprovalActionKind.PLAN_APPROVAL.value
            else bool(
                approval.elevated_risk_acknowledgement
                and approval.elevated_risk_acknowledgement.state
                == ApprovalState.EXTERNAL_PENDING
            )
        )
        return bool(
            action_pending
            and plan.status in {PlanStatus.AWAITING_APPROVAL, PlanStatus.ROLLBACK_PENDING}
            and approval.authority_version == APPROVAL_AUTHORITY_VERSION
            and approval.channel == APPROVAL_CHANNEL
            and approval.bound_plan_hash == calculated
            and approval.policy_decision_hash
            == (
                plan.policy_decision.policy_decision_hash
                if plan.policy_decision is not None
                else None
            )
            and approval.policy_class
            == (
                plan.policy_decision.policy_class.value
                if plan.policy_decision is not None
                else None
            )
            and approval.challenge_plan_version == plan.plan_version
            and approval.challenge_target_type == plan.target_type
            and approval.challenge_target_id == plan.target_id
            and approval.challenge_operation == plan.operation.value
            and approval.challenge_risk_level == plan.risk.level.value
            and approval.approval_kind
            == ("rollback" if plan.status == PlanStatus.ROLLBACK_PENDING else "apply")
            and challenge_id
            and expires_at
            and not self._challenge_has_expired(plan)
        )

    @staticmethod
    def _apply_challenge_expiration_state(plan: ChangePlan) -> None:
        if plan.approval.elevated_risk_acknowledgement is not None:
            acknowledgement = plan.approval.elevated_risk_acknowledgement
            acknowledgement.state = ApprovalState.EXPIRED
            acknowledgement.csrf_digest = None
        plan.approval.state = ApprovalState.EXPIRED
        plan.approval.bundle_state = "expired"
        plan.approval.csrf_digest = None

    def _expire_challenge_if_needed(
        self,
        plan: ChangePlan,
        *,
        before_persist: Callable[[], None] | None = None,
    ) -> bool:
        if not self._challenge_has_expired(plan):
            return False
        if before_persist is not None:
            before_persist()
        self._apply_challenge_expiration_state(plan)
        self._record(
            plan,
            "external_approval_expired",
            "rejected",
            error_code=ErrorCode.EXTERNAL_APPROVAL_EXPIRED.value,
        )
        return True

    def pending_external_reviews(self) -> list[dict[str, Any]]:
        started = time.monotonic()
        plan_metrics = self.repository.navigation_metrics()
        reviews: list[dict[str, Any]] = []
        candidate_ids = self.repository.approval_candidate_ids()
        plans, _failures = self._resolved_plan_ids(candidate_ids, gaps=True)
        for plan in plans:
            calculated = self.plan_hash(plan)
            if not self._active_challenge_matches(plan, calculated):
                continue
            reviews.append(self._review_summary(plan))
        self._record_hot_path_metrics(
            "pending_external_reviews",
            started=started,
            records_enumerated=len(candidate_ids),
            plans_before=plan_metrics,
        )
        return reviews

    def pending_external_review(
        self, plan_id: str
    ) -> dict[str, Any] | None:
        """Resolve one requested review directly from persisted authority."""

        started = time.monotonic()
        plan_metrics = self.repository.navigation_metrics()
        try:
            plans, _failures = self._resolved_plan_ids((plan_id,))
        except GovernanceError as exc:
            if exc.code != ErrorCode.CHANGE_PLAN_NOT_FOUND:
                raise
            plans = []
        review = None
        if plans:
            plan = plans[0]
            calculated = self.plan_hash(plan)
            if self._active_challenge_matches(plan, calculated):
                review = self._review_summary(plan)
        self._record_hot_path_metrics(
            "pending_external_review_detail",
            started=started,
            records_enumerated=1,
            plans_before=plan_metrics,
        )
        return review

    def _configuration_approval_review_complete(
        self, plan: ChangePlan
    ) -> bool:
        return self._configuration_projection_error(plan) is None

    def _configuration_projection_error(
        self,
        plan: ChangePlan,
        *,
        recompute: bool = False,
    ) -> str | None:
        """Validate persisted review authority without HA or provider access."""

        if plan.contract_version != CONFIGURATION_PLAN_CONTRACT_VERSION:
            return None
        if (
            plan.operation != ChangeOperation.CONFIGURATION_PLAN
            or not 1 <= len(plan.operations) <= MAX_CONFIGURATION_OPERATIONS
        ):
            return "projection_plan_shape_malformed"
        ordered = sorted(plan.operations, key=lambda item: item.order)
        if [item.order for item in ordered] != list(range(len(ordered))):
            return "projection_operation_order_malformed"
        try:
            for operation in ordered:
                classification = configuration_operation_policy(operation)
                validate_semantic_projection(
                    operation,
                    policy_class=classification.policy_class.value,
                    physical_impact=(
                        classification.physical_consequence.value
                    ),
                    known_secrets=self.sensitive_values,
                    recompute=recompute,
                )
            validate_projection_plan_size(ordered)
        except SemanticProjectionError as exc:
            return exc.reason
        return None

    def _require_configuration_projection(
        self,
        plan: ChangePlan,
        *,
        recompute: bool = False,
    ) -> None:
        reason = self._configuration_projection_error(
            plan, recompute=recompute
        )
        if reason is None:
            return
        raise GovernanceError(
            ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE,
            details={
                "resource_id": plan.plan_id,
                "projection_error": reason,
            },
        )

    def _dashboard_approval_projection_error(
        self, plan: ChangePlan
    ) -> str | None:
        """Validate persisted complete dashboard review authority."""

        if plan.operation is not ChangeOperation.UPDATE_DASHBOARD:
            return None
        proposal = plan.proposed_config.get("dashboard_update")
        baseline = (
            plan.operational.baseline
            if plan.operational is not None
            and isinstance(plan.operational.baseline, dict)
            else {}
        )
        if not isinstance(proposal, dict):
            return "approval_projection_unavailable"
        projection = proposal.get("approval_projection")
        try:
            validate_dashboard_approval_projection(
                projection,
                known_secrets=tuple(self.sensitive_values),
                expected_preread_sha256=baseline.get(
                    "current_engineering_sha256"
                ),
                expected_patch_sha256=baseline.get(
                    "canonical_patch_sha256"
                ),
                expected_resulting_sha256=baseline.get(
                    "resulting_engineering_sha256"
                ),
            )
        except DashboardFoundationError as exc:
            return exc.reason
        if (
            not isinstance(projection, dict)
            or not isinstance(projection.get("binding"), dict)
            or projection["binding"].get("projection_sha256")
            != baseline.get("approval_projection_sha256")
        ):
            return "approval_projection_binding_mismatch"
        return None

    def _require_dashboard_approval_projection(self, plan: ChangePlan) -> None:
        reason = self._dashboard_approval_projection_error(plan)
        if reason is None:
            return
        raise GovernanceError(
            ErrorCode.CONFIGURATION_VALIDATION_FAILED,
            details={
                "resource_id": plan.plan_id,
                "reason": reason,
                "replan_required": True,
            },
        )

    def _review_summary(self, plan: ChangePlan) -> dict[str, Any]:
        self._require_v2_persisted_plan_safe(plan)
        changed_fields = []
        for item in plan.dry_run_results.get("changed_fields", [])[:50]:
            if not isinstance(item, dict):
                continue
            # Stored-plan re-scan: D11 exception (HAMCP-207).
            sanitized = rescan_stored_plan(
                item,
                known_secrets=self.sensitive_values,
            )
            item = sanitized.value if isinstance(sanitized.value, dict) else {}
            changed_fields.append(
                {
                    "field": cut_text(str(item.get("field") or ""), 160),
                    "before": cut_text(str(item.get("before") or ""), 500),
                    "after": cut_text(str(item.get("after") or ""), 500),
                }
            )
        summary = {
            "plan_id": plan.plan_id,
            # Screened whole below, then cut.
            "title": plan.title,
            "description": plan.description,
            "plan_hash": self.plan_hash(plan),
            "plan_version": plan.plan_version,
            "approval_kind": plan.approval.approval_kind,
            "operation": plan.operation.value,
            "target_type": plan.target_type,
            "target_id": plan.target_id,
            "risk_level": plan.risk.level.value,
            "policy_class": (
                plan.policy_decision.policy_class.value
                if plan.policy_decision is not None
                else None
            ),
            "risk_delta": (
                plan.policy_decision.risk_delta.value
                if plan.policy_decision is not None
                else None
            ),
            "physical_consequence": (
                plan.policy_decision.physical_consequence.value
                if plan.policy_decision is not None
                else None
            ),
            "policy_reason_codes": (
                list(plan.policy_decision.reason_codes)
                if plan.policy_decision is not None
                else []
            ),
            "policy_decision_hash": (
                plan.policy_decision.policy_decision_hash
                if plan.policy_decision is not None
                else None
            ),
            "expires_at": plan.expires_at,
            "challenge_id": self._active_challenge_projection(plan)[1],
            "challenge_expires_at": (
                self._active_challenge_projection(plan)[3]
            ),
            "approval_action": self._active_challenge_projection(plan)[0],
            "approval_bundle_state": self._approval_bundle_state(plan),
            "same_principal_requirement": (
                second_action_kind(plan.policy_decision) is not None
            ),
            "request_note": cut_text(str(
                # Stored-plan re-scan: D11 exception (HAMCP-207).
                rescan_stored_plan(
                    plan.approval.request_note or "",
                    known_secrets=self.sensitive_values,
                ).value
            ), 500),
            "changed_fields": changed_fields,
            "warnings": [str(value) for value in plan.warnings[:20]],
            "validation_valid": bool(plan.validation_results.get("valid")),
            "apply_allowed": self._public(plan, include_configs=False)["apply_allowed"],
            "approval_state": plan.approval.state.value,
            "original_apply_timestamp": plan.applied_at if plan.approval.approval_kind == "rollback" else None,
            "current_post_apply_fingerprint": plan.post_apply_fingerprint if plan.approval.approval_kind == "rollback" else None,
            "snapshot_fingerprint": plan.snapshot.fingerprint if plan.snapshot and plan.approval.approval_kind == "rollback" else None,
            "rollback_target": plan.target_id if plan.approval.approval_kind == "rollback" else None,
        }
        second_kind = second_action_kind(plan.policy_decision)
        if second_kind is not None:
            summary["second_action"] = second_kind.value
        if second_kind is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT:
            summary["safety_critical_acknowledgement"] = (
                self._safety_critical_review(plan)
            )
        if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
            operational = plan.operational
            if operational is None:
                raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
            summary["operational_review"] = {
                "family": operational.family,
                "operation": operational.operation,
                "requested_name": operational.requested_name,
                "provider": operational.provider,
                "expected_effects": operational.expected_effects[:10],
                "preconditions": operational.preconditions[:10],
                "verification_contract": operational.verification_contract,
                "limitations": operational.limitations[:10],
                "rollback_available": False,
                "provider_arguments": (
                    {
                        "url_path": plan.target_id,
                        "approved_result_sha256": (
                            operational.baseline.get(
                                "resulting_engineering_sha256"
                            )
                        ),
                        "current_config_hash": (
                            operational.baseline.get(
                                "current_upstream_config_hash"
                            )
                        ),
                        "return_screenshot": False,
                        "non_atomic": True,
                    }
                    if plan.operation
                    == ChangeOperation.UPDATE_DASHBOARD
                    else
                    {
                        "scope": "snapshot",
                        "action": "create",
                        "name": operational.requested_name,
                    }
                    if plan.operation
                    == ChangeOperation.CREATE_FULL_BACKUP
                    else {
                        "entry_id": plan.target_id
                    }
                    if plan.operation
                    == ChangeOperation.CONTROLLED_RELOAD
                    and is_config_entry_id(plan.target_id)
                    else {
                        "target": plan.target_id
                    }
                    if plan.operation
                    == ChangeOperation.CONTROLLED_RELOAD
                    else {
                        "slug": plan.target_id,
                        "action": "restart",
                    }
                    if plan.operation == ChangeOperation.RESTART_ADDON
                    else {
                        "slug": plan.target_id,
                        "action": "self_restart",
                    }
                    if plan.operation == ChangeOperation.RESTART_SELF_ADDON
                    else {
                        "slug": plan.target_id,
                        "action": ADDON_STATE_ACTIONS[plan.operation],
                    }
                    if plan.operation in ADDON_STATE_OPERATIONS
                    else {
                        "slug": plan.target_id,
                        "action": "update",
                    }
                    if plan.operation == ChangeOperation.UPDATE_ADDON
                    else {
                        "slug": plan.target_id,
                        "action": "set_addon_options",
                        "changed_paths": [
                            change.get("path")
                            for change in operational.baseline.get(
                                "options_changes", []
                            )[:ADDON_OPTIONS_MAX_REVIEW_ROWS]
                            if isinstance(change, dict)
                        ],
                        "restart": False,
                    }
                    if plan.operation == ChangeOperation.SET_ADDON_OPTIONS
                    else {
                        "entity_id": plan.target_id,
                        "desired_state": operational.requested_name,
                        "service": (
                            "input_boolean.turn_on"
                            if operational.requested_name == "on"
                            else "input_boolean.turn_off"
                        ),
                    }
                    if plan.operation
                    == ChangeOperation.SET_INPUT_BOOLEAN_STATE
                    else {
                        "entity_id": plan.target_id,
                        "option": operational.requested_name,
                        "service": "input_select.select_option",
                    }
                    if plan.operation
                    == ChangeOperation.SET_INPUT_SELECT_OPTION
                    else {"confirm": True}
                ),
            }
            if plan.operation is ChangeOperation.SET_INPUT_SELECT_OPTION:
                triggers = plan.dry_run_results.get("option_triggers")
                summary["option_trigger_review"] = (
                    deepcopy(triggers) if isinstance(triggers, dict) else {}
                )
            if plan.operation in {
                ChangeOperation.SET_INPUT_BOOLEAN_STATE,
                ChangeOperation.SET_INPUT_SELECT_OPTION,
            }:
                dependency = operational.baseline.get("dependency_risk")
                if not isinstance(dependency, dict):
                    raise GovernanceError(
                        ErrorCode.INTERNAL_INVARIANT_VIOLATION
                    )
                summary["helper_dependency_review"] = {
                    "execution_contract_complete": dependency.get(
                        "execution_contract_complete"
                    ),
                    "execution_block_reason_codes": dependency.get(
                        "execution_block_reason_codes", []
                    ),
                    "consequence_evidence_complete": dependency.get(
                        "consequence_evidence_complete"
                    ),
                    "consequence_uncertainty_reason_codes": dependency.get(
                        "consequence_uncertainty_reason_codes", []
                    ),
                    "owner_decision_required": dependency.get(
                        "owner_decision_required"
                    ),
                    "coverage_complete": dependency.get(
                        "coverage_complete"
                    ),
                    "semantic_precision": dependency.get(
                        "semantic_precision"
                    ),
                    "execution_eligible": dependency.get(
                        "execution_eligible"
                    ),
                    "physical_consequence": dependency.get(
                        "physical_consequence"
                    ),
                    "opaque_obligation_count": dependency.get(
                        "opaque_obligation_count", 0
                    ),
                    "coverage_failure_count": dependency.get(
                        "coverage_failure_count", 0
                    ),
                    "coverage_failure_reason_codes": dependency.get(
                        "coverage_failure_reason_codes", []
                    ),
                    "relevant_downstream_object_ids": dependency.get(
                        "relevant_downstream_object_ids", []
                    ),
                    "downstream_profiles": dependency.get(
                        "downstream_profiles", []
                    ),
                    "obligation_evidence": dependency.get(
                        "obligation_evidence", []
                    ),
                    "dependency_lock_projection": dependency.get(
                        "dependency_lock_projection"
                    ),
                    "evidence_fingerprint": dependency.get(
                        "evidence_fingerprint"
                    ),
                }
            if plan.operation is ChangeOperation.UPDATE_DASHBOARD:
                proposal = plan.proposed_config.get("dashboard_update")
                summary["dashboard_review"] = (
                    proposal if isinstance(proposal, dict) else {}
                )
        elif plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION:
            operation_summaries = []
            for operation in sorted(
                plan.operations, key=lambda item: item.order
            )[:MAX_CONFIGURATION_OPERATIONS]:
                operation_summaries.append(
                    {
                        "operation_id": operation.operation_id,
                        "order": operation.order,
                        "depends_on": list(operation.depends_on),
                        "resource_type": operation.resource_type,
                        "helper_type": operation.helper_type,
                        "action": operation.action,
                        "target_id": operation.target_id,
                        "risk_level": operation.risk.level.value,
                        "risk_reasons": operation.risk.reasons[:20],
                        "warnings": operation.warnings[:20],
                        "validation_valid": bool(
                            operation.validation_results.get("valid")
                        ),
                        # This is the exact persisted, hash-bound projection.
                        # Ingress never regenerates it from current HA state.
                        "semantic_projection": (
                            operation.semantic_projection
                        ),
                        "semantic_projection_hash": (
                            operation.semantic_projection_hash
                        ),
                    }
                )
            summary["operation_summaries"] = operation_summaries
            summary["operation_count"] = len(plan.operations)
            summary["non_atomic_failure_policy"] = (
                "Operations execute in order and stop on first failure; "
                "successful earlier operations are not automatically rolled back."
            )
        # HAMCP-779: what the approval page checks against a hash, or
        # compares with a projection, keeps the text the plan was stored
        # with; the page masks it where it shows it. The projections are
        # judged alone, at the keys and depth they have here, so a find in
        # another field cannot change them.
        projections: dict[str, Any] = {}
        compared: dict[str, Any] = {"challenge_id": summary["challenge_id"]}
        rows = summary.get("operation_summaries")
        if rows is not None:
            projections["operation_summaries"] = [
                {"semantic_projection": row["semantic_projection"]} for row in rows
            ]
            compared["operation_summaries"] = [
                {name: row[name] for name in _REVIEW_COMPARED_FIELDS} for row in rows
            ]
        review = summary.get("dashboard_review")
        if isinstance(review, dict) and "approval_projection" in review:
            projections["dashboard_review"] = {
                "approval_projection": review["approval_projection"]
            }
        # Stored-plan re-scan: D11 exception (HAMCP-207).
        sanitized, *kept = (
            rescan_stored_plan(
                value, known_secrets=self.sensitive_values, judge=judge
            ).value
            for value, judge in (
                (_without_projections(summary), False),
                (projections, True),
                (compared, True),
            )
        )
        if not all(isinstance(value, dict) for value in (sanitized, *kept)):
            raise GovernanceError(ErrorCode.INTERNAL_SERVER_ERROR)
        for part in kept:
            for name, value in part.items():
                if name == "operation_summaries":
                    for row, own in zip(sanitized[name], value, strict=True):
                        row.update(own)
                elif name == "dashboard_review":
                    sanitized[name].update(value)
                else:
                    sanitized[name] = value
        sanitized["title"] = cut_text(sanitized["title"], 160)
        sanitized["description"] = cut_text(
            sanitized["description"], MAX_DESCRIPTION_CHARS
        )
        sanitized["warnings"] = [cut_text(value, 500) for value in sanitized["warnings"]]
        return sanitized

    def _safety_critical_review(self, plan: ChangePlan) -> dict[str, Any]:
        """Return the bounded per-object rows the administrator acknowledges.

        Rows are recomputed from the immutable plan. Each carries the opaque
        token the review form submits; the decision accepts only the exact
        token set of the recomputed binding.
        """

        binding = safety_critical_binding(plan)
        if binding is None:
            return {"available": False, "objects": []}
        rows: list[dict[str, Any]] = []
        for operation in sorted(plan.operations, key=lambda item: item.order):
            comparison = compare_operation(operation)
            if not comparison.protected:
                continue
            for row in (comparison.projection or {}).get("rows", []):
                if not row.get("acknowledgement_required"):
                    continue
                rows.append(
                    {
                        "object_ref": acknowledgement_object_token(
                            {
                                "operation_id": operation.operation_id,
                                "object_id": row["object_id"],
                            }
                        ),
                        "operation_id": operation.operation_id,
                        "operation_order": operation.order,
                        "object_id": row["object_id"],
                        "verdict": row.get("verdict"),
                        "protection": row.get("protection"),
                        "reason_codes": list(row.get("reason_codes") or [])[:16],
                        "before": list(row.get("before") or [])[:16],
                        "after": list(row.get("after") or [])[:16],
                    }
                )
        expected = {
            acknowledgement_object_token(row) for row in binding["objects"]
        }
        if {row["object_ref"] for row in rows} != expected or len(rows) != len(
            expected
        ):
            return {"available": False, "objects": []}
        # Stored-plan re-scan: D11 exception (HAMCP-207).
        sanitized = rescan_stored_plan(
            rows, known_secrets=self.sensitive_values, max_string=500
        ).value
        return {
            "available": True,
            "projection_hash": binding["projection_hash"],
            "objects": sanitized if isinstance(sanitized, list) else [],
        }

    async def issue_external_csrf(self, plan_id: str, challenge_id: str) -> tuple[dict[str, Any], str]:
        lock = self._plan_locks.setdefault(plan_id, asyncio.Lock())
        async with lock:
            plan = self._load(plan_id)
            self._resolve_lifecycle(plan)
            if plan.status == PlanStatus.EXPIRED:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
            if plan.approval.state == ApprovalState.EXPIRED:
                raise GovernanceError(ErrorCode.EXTERNAL_APPROVAL_EXPIRED)
            self._require_configuration_projection(plan)
            self._require_dashboard_approval_projection(plan)
            calculated = self.plan_hash(plan)
            action, active_challenge, _requested, _expires = (
                self._active_challenge_projection(plan)
            )
            if active_challenge != challenge_id or not self._active_challenge_matches(plan, calculated):
                raise GovernanceError(ErrorCode.EXTERNAL_APPROVAL_INVALID)
            nonce = secrets.token_urlsafe(32)
            digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
            if (
                action in SECOND_ACTION_VALUES
                and plan.approval.elevated_risk_acknowledgement
                is not None
            ):
                acknowledgement = (
                    plan.approval.elevated_risk_acknowledgement
                )
                acknowledgement.csrf_digest = digest
                acknowledgement.csrf_issued_at = self._timestamp()
            else:
                plan.approval.csrf_digest = digest
                plan.approval.csrf_issued_at = self._timestamp()
            self._record(
                plan,
                "external_approval_viewed",
                "success",
                approval_action=action,
            )
            return self._review_summary(plan), nonce

    async def decide_external_approval(
        self,
        *,
        plan_id: str,
        challenge_id: str,
        expected_plan_hash: str,
        approval_kind: str,
        csrf_nonce: str,
        decision: str,
        approver_principal: str,
        approval_action: str = ApprovalActionKind.PLAN_APPROVAL.value,
        acknowledged_objects: tuple[str, ...] = (),
        acknowledged_projection_hash: str = "",
    ) -> dict[str, Any]:
        """Perform the private Ingress-authority decision under the plan lock.

        ``acknowledged_objects`` are the opaque row tokens a safety-critical
        acknowledgement form submitted; every other action refuses them.
        """

        lock = self._plan_locks.setdefault(plan_id, asyncio.Lock())
        async with lock:
            plan = self._load(plan_id)
            self._resolve_lifecycle(plan)
            if plan.status == PlanStatus.EXPIRED:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
            if plan.approval.state == ApprovalState.EXPIRED:
                raise GovernanceError(ErrorCode.EXTERNAL_APPROVAL_EXPIRED)
            self._require_policy_snapshot(plan)
            self._require_configuration_projection(plan)
            self._require_dashboard_approval_projection(plan)
            # HAMCP-205: every decision names the verified administrator. A
            # missing or anonymous principal is refused, never defaulted.
            if (
                not approver_principal
                or approver_principal == LEGACY_ANONYMOUS_APPROVER_PRINCIPAL
            ):
                self._reject_external_decision(
                    plan, ErrorCode.EXTERNAL_APPROVAL_INVALID
                )
            calculated = self.plan_hash(plan)
            approval = plan.approval
            (
                active_action,
                active_challenge,
                _requested_at,
                _expires_at,
            ) = self._active_challenge_projection(plan)
            if approval_action != active_action:
                self._reject_external_decision(
                    plan, ErrorCode.APPROVAL_SEQUENCE_FAILURE
                )
            if active_challenge != challenge_id or not self._active_challenge_matches(plan, calculated):
                self._reject_external_decision(plan, ErrorCode.EXTERNAL_APPROVAL_INVALID)
            if expected_plan_hash != calculated or approval.bound_plan_hash != calculated:
                self._reject_external_decision(plan, ErrorCode.APPROVAL_HASH_MISMATCH)
            if (
                plan.policy_decision is None
                or approval.policy_decision_hash
                != plan.policy_decision.policy_decision_hash
                or approval.policy_class
                != plan.policy_decision.policy_class.value
            ):
                self._reject_external_decision(
                    plan, ErrorCode.POLICY_SNAPSHOT_MISMATCH
                )
            if approval_kind != approval.approval_kind:
                self._reject_external_decision(plan, ErrorCode.EXTERNAL_APPROVAL_INVALID)
            csrf_digest = hashlib.sha256(csrf_nonce.encode("utf-8")).hexdigest()
            acknowledgement = approval.elevated_risk_acknowledgement
            expected_csrf = (
                acknowledgement.csrf_digest
                if active_action in SECOND_ACTION_VALUES
                and acknowledgement is not None
                else approval.csrf_digest
            )
            if not expected_csrf or not hmac.compare_digest(
                expected_csrf, csrf_digest
            ):
                self._reject_external_decision(plan, ErrorCode.EXTERNAL_APPROVAL_INVALID)
            if (
                decision == "approve"
                and active_action
                == ApprovalActionKind.PLAN_APPROVAL.value
                and plan.contract_version
                == CONFIGURATION_PLAN_CONTRACT_VERSION
                and not self._configuration_approval_review_complete(plan)
            ):
                self._reject_external_decision(
                    plan, ErrorCode.EXTERNAL_APPROVAL_INVALID
                )
            if (
                active_action in SECOND_ACTION_VALUES
                and acknowledgement is not None
            ):
                acknowledgement.csrf_digest = None
                acknowledgement.csrf_issued_at = None
            else:
                approval.csrf_digest = None
                approval.csrf_issued_at = None
            principal = approver_principal[:160]
            safety_action = (
                active_action
                == ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT.value
            )
            if (acknowledged_objects or acknowledged_projection_hash) and not (
                safety_action and decision == "approve"
            ):
                # Object acknowledgements belong only to the safety-critical
                # approve decision; anywhere else they are a forged form.
                self._reject_external_decision(
                    plan, ErrorCode.EXTERNAL_APPROVAL_INVALID
                )
            if (
                active_action in SECOND_ACTION_VALUES
                and (
                    acknowledgement is None
                    or approval.approver_principal != principal
                )
            ):
                self._record(
                    plan,
                    f"{SECOND_ACTION_EVENT_PREFIXES[ApprovalActionKind(active_action)]}_failed",
                    "rejected",
                    error_code=(
                        ErrorCode.APPROVAL_PRINCIPAL_MISMATCH.value
                    ),
                    approval_action=active_action,
                )
                raise GovernanceError(
                    ErrorCode.APPROVAL_PRINCIPAL_MISMATCH
                )
            if decision == "approve":
                if active_action == ApprovalActionKind.PLAN_APPROVAL.value:
                    approval.state = ApprovalState.APPROVED
                    approval.approved_at = self._timestamp()
                    approval.approval_expires_at = plan.expires_at
                    approval.channel = APPROVAL_CHANNEL
                    approval.approver_principal = principal
                    approval.principal_separation_enforced = (
                        principal_separation_proven(principal)
                    )
                    second_kind = second_action_kind(plan.policy_decision)
                    if second_kind is not None:
                        if (
                            acknowledgement is None
                            or acknowledgement.kind is not second_kind
                        ):
                            self._reject_external_decision(
                                plan,
                                ErrorCode.APPROVAL_SEQUENCE_FAILURE,
                            )
                        requested_at = self._timestamp()
                        acknowledgement.state = (
                            ApprovalState.EXTERNAL_PENDING
                        )
                        acknowledgement.challenge_id = (
                            secrets.token_urlsafe(24)
                        )
                        acknowledgement.challenge_requested_at = (
                            requested_at
                        )
                        acknowledgement.authority_version = (
                            second_action_authority_version(second_kind)
                        )
                        if (
                            second_kind
                            is ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
                        ):
                            binding = safety_critical_binding(plan)
                            if (
                                binding is None
                                or binding["projection_hash"]
                                != acknowledgement.safety_critical_projection_hash
                            ):
                                self._reject_external_decision(
                                    plan, ErrorCode.POLICY_SNAPSHOT_MISMATCH
                                )
                        acknowledgement.bound_plan_hash = calculated
                        acknowledgement.policy_decision_hash = (
                            plan.policy_decision.policy_decision_hash
                        )
                        acknowledgement.policy_class = (
                            plan.policy_decision.policy_class.value
                        )
                        acknowledgement.risk_delta = (
                            plan.policy_decision.risk_delta.value
                        )
                        acknowledgement.physical_consequence = (
                            plan.policy_decision.physical_consequence.value
                        )
                        acknowledgement.challenge_expires_at = min(
                            self.now() + APPROVAL_CHALLENGE_TTL,
                            datetime.fromisoformat(plan.expires_at),
                        ).isoformat()
                        approval.bundle_state = (
                            SECOND_ACTION_PENDING_STATES[second_kind]
                        )
                        approval.same_principal_confirmed = None
                        self._record(
                            plan,
                            "external_approval_granted",
                            "success",
                            approval_principal=principal,
                            approval_action=active_action,
                        )
                        self._record(
                            plan,
                            f"{SECOND_ACTION_EVENT_PREFIXES[second_kind]}_requested",
                            "success",
                            approval_action=second_kind.value,
                        )
                        return self._approval_pending_response(plan)
                    approval.bundle_state = "fully_approved"
                    if approval.approval_kind == "apply":
                        plan.status = PlanStatus.APPROVED
                    else:
                        plan.rollback.approved_at = approval.approved_at
                    self._record(
                        plan,
                        "external_approval_granted",
                        "success",
                        approval_principal=principal,
                        approval_action=active_action,
                    )
                    return {
                        "status": "approved",
                        "plan_id": plan.plan_id,
                        "approval_kind": approval.approval_kind,
                        "approval_action": active_action,
                        "approval_bundle_state": "fully_approved",
                    }

                if (
                    acknowledgement is None
                    or acknowledgement.kind.value != active_action
                ):
                    self._reject_external_decision(
                        plan, ErrorCode.APPROVAL_SEQUENCE_FAILURE
                    )
                if safety_action:
                    binding = safety_critical_binding(plan)
                    if binding is None or (
                        binding["projection_hash"]
                        != acknowledgement.safety_critical_projection_hash
                    ):
                        self._reject_external_decision(
                            plan, ErrorCode.POLICY_SNAPSHOT_MISMATCH
                        )
                    expected_tokens = sorted(
                        row["object_ref"]
                        for row in safety_critical_object_rows(binding)
                    )
                    if (
                        not hmac.compare_digest(
                            acknowledged_projection_hash.encode("utf-8"),
                            binding["projection_hash"].encode("utf-8"),
                        )
                        or len(acknowledged_objects)
                        != len(set(acknowledged_objects))
                        or sorted(acknowledged_objects) != expected_tokens
                    ):
                        self._record(
                            plan,
                            "safety_critical_acknowledgement_failed",
                            "rejected",
                            error_code=(
                                ErrorCode.
                                SAFETY_CRITICAL_ACKNOWLEDGEMENT_MISMATCH.value
                            ),
                            approval_action=active_action,
                        )
                        raise GovernanceError(
                            ErrorCode.SAFETY_CRITICAL_ACKNOWLEDGEMENT_MISMATCH
                        )
                    acknowledgement.acknowledged_objects = [
                        dict(row) for row in binding["objects"]
                    ]
                acknowledgement.state = ApprovalState.APPROVED
                acknowledgement.granted_at = self._timestamp()
                acknowledgement.approver_principal = principal
                approval.same_principal_confirmed = True
                approval.bundle_state = "fully_approved"
                if approval.approval_kind == "apply":
                    plan.status = PlanStatus.APPROVED
                else:
                    plan.rollback.approved_at = approval.approved_at
                self._record(
                    plan,
                    f"{SECOND_ACTION_EVENT_PREFIXES[acknowledgement.kind]}_granted",
                    "success",
                    approval_principal=principal,
                    approval_action=active_action,
                )
                return {
                    "status": "approved",
                    "plan_id": plan.plan_id,
                    "approval_kind": approval.approval_kind,
                    "approval_action": active_action,
                    "approval_bundle_state": "fully_approved",
                }
            if decision == "reject":
                approval.state = ApprovalState.REJECTED
                approval.bundle_state = "rejected"
                approval.channel = APPROVAL_CHANNEL
                approval.approver_principal = principal
                approval.principal_separation_enforced = (
                    principal_separation_proven(principal)
                )
                if acknowledgement is not None:
                    acknowledgement.state = ApprovalState.REJECTED
                    acknowledgement.approver_principal = principal
                plan.status = PlanStatus.REJECTED
                self._record(
                    plan,
                    "external_approval_rejected",
                    "rejected",
                    error_code=ErrorCode.CHANGE_PLAN_REJECTED.value,
                    approval_principal=principal,
                    approval_action=active_action,
                )
                return {
                    "status": "rejected",
                    "plan_id": plan.plan_id,
                    "approval_kind": approval.approval_kind,
                    "approval_action": active_action,
                }
            self._reject_external_decision(plan, ErrorCode.EXTERNAL_APPROVAL_INVALID)

    def _reject_external_decision(self, plan: ChangePlan, code: ErrorCode) -> None:
        action = self._active_challenge_projection(plan)[0]
        self._record(
            plan,
            "external_approval_decision_failed",
            "rejected",
            error_code=code.value,
            approval_action=action,
        )
        raise GovernanceError(code)

    def _terminal_task_apply_result(
        self, task: ExecutionTask, plan: ChangePlan
    ) -> dict[str, Any]:
        self._record_task_event(
            task,
            "duplicate_apply_prevented",
            changes={},
        )
        # HAMCP-181 S10 / audit F-03: one facts object for the details, the
        # wording and the replay result.  The refusal itself is unchanged.
        facts = self._dispatch_facts(task)
        if task.state != ExecutionTaskState.SUCCEEDED_VERIFIED:
            details = {
                "task_id": task.task_id,
                "task_state": task.state.value,
                **facts.public_fields(),
            }
            if facts.not_sent and facts.setter_not_sent:
                # HAMCP-177 R1 (display only): the saved intent keeps the
                # post-intent phase; no dashboard setter call was ever sent.
                # The #253 fields are re-applied verbatim.
                details.update(self.f3_runtime.setter_not_sent_fields())
            if task.state == ExecutionTaskState.CANCELLED_PRE_DISPATCH:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_INVALID_STATE, details=details
                )
            # HAMCP-249: a re-apply of a refused plan names the refusal,
            # including an F3 child refused after an earlier child completed.
            if self.f3_runtime is not None:
                refusal = self.f3_runtime.pre_dispatch_refusal(task)
            elif task.state == ExecutionTaskState.FAILED_PRE_DISPATCH:
                refusal = pre_dispatch_reasons.legacy_f1_refusal(
                    task.last_error, task.target
                )
            else:
                refusal = None
            if refusal is not None:
                details[pre_dispatch_reasons.SUMMARY_KEY] = refusal
            raise GovernanceError(
                ErrorCode.DUPLICATE_APPLY_ATTEMPT,
                self.duplicate_apply_message(facts),
                details=details,
            )
        result = {
            "status": "already_applied",
            "task_id": task.task_id,
            "task_state": task.state.value,
            "task_reused": True,
            "redispatch_performed": False,
            "provider_dispatch_occurred": facts.provider_dispatch_occurred,
            "terminal_outcome": task.terminal_outcome,
            "task": self._public_task_with_facts(task, facts),
            "plan": self._public(
                plan, include_configs=False, dispatch_facts=facts
            ),
        }
        result.update(facts.public_fields())
        if self.f3_runtime is not None:
            # HAMCP-071 option C: a retained scene result keeps its scope.
            scope = self.f3_runtime.scene_scope_fields(task)
            result.update(scope)
            result["task"].update(scope)
        # The status override stays keyed on the stored terminal outcome
        # (status preservation rule, design section 2.4.3 item 4).
        if task.terminal_outcome == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME:
            result.update(
                {
                    "status": "already_present",
                    "outcome_code": ENTITY_METADATA_NOT_DISPATCHED_OUTCOME,
                    "dispatch_performed": False,
                    "changed_by_engineering": False,
                    "result_text": ENTITY_METADATA_NOT_DISPATCHED_TEXT,
                }
            )
        return result

    def _task_deadline_expired(self, task: ExecutionTask) -> bool:
        if (
            not self._task_is_dispatched(task)
            or task.maximum_post_dispatch_deadline is None
        ):
            return False
        try:
            return self.now() >= parse_task_timestamp(
                task.maximum_post_dispatch_deadline
            )
        except ValueError:
            return True

    def _manual_review_task(
        self,
        task: ExecutionTask,
        reason: str,
        plan: ChangePlan | None,
    ) -> None:
        if task.state in TERMINAL_TASK_STATES:
            return
        if task.state not in {
            ExecutionTaskState.DISPATCHING,
            ExecutionTaskState.OBSERVING,
            ExecutionTaskState.VERIFYING,
        }:
            # A contradictory pre-dispatch task cannot be promoted into a
            # dispatched history. Fail it before dispatch instead.
            refusal = pre_dispatch_reasons.legacy_f1_reason(reason, task.target)
            self._record_task_event(
                task,
                "preflight_failed",
                new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
                changes={
                    "completed_at": self._timestamp(),
                    "terminal_outcome": "failed_pre_dispatch",
                    "last_error": {
                        "failure_category": reason,
                        "failure_information": refusal,
                    },
                    "legacy_projection": {
                        **task.legacy_projection,
                        "plan_status": (
                            plan.status.value if plan is not None else "missing"
                        ),
                        "execution_outcome": (
                            plan.execution_outcome
                            if plan is not None
                            else "unavailable"
                        ),
                    },
                },
                result_status="failure",
                error_code=reason,
                failure_information=refusal,
            )
            return
        self._record_task_event(
            task,
            "manual_review_required",
            new_state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            changes={
                "completed_at": self._timestamp(),
                "terminal_outcome": "manual_review_required",
                "manual_review_reason": reason,
                "last_error": {"failure_category": reason},
                "legacy_projection": {
                    **task.legacy_projection,
                    "plan_status": (
                        plan.status.value if plan is not None else "missing"
                    ),
                    "execution_outcome": (
                        plan.execution_outcome
                        if plan is not None
                        else "unavailable"
                    ),
                },
            },
            result_status="partial",
            error_code=reason,
        )

    def _project_task_after_apply(
        self,
        task: ExecutionTask,
        plan: ChangePlan,
        *,
        error_code: str | None = None,
    ) -> None:
        if task.state not in TERMINAL_TASK_STATES:
            self._reconcile_configuration_task_response_evidence(
                task, plan
            )
        if task.state in TERMINAL_TASK_STATES:
            return
        if self._configuration_response_projection_mismatch(task, plan):
            # New authority-v3 executions with affirmative provider-response
            # evidence must not become successful while the durable task says
            # otherwise. Historical terminal tasks are never inspected here.
            self._manual_review_task(
                task,
                PROVIDER_RESPONSE_EVIDENCE_INCONSISTENT,
                plan,
            )
            return
        dispatched = self._task_is_dispatched(task)
        legacy = {
            **task.legacy_projection,
            "plan_status": plan.status.value,
            "execution_outcome": plan.execution_outcome,
        }
        if plan.status == PlanStatus.APPLIED:
            if not dispatched:
                self._record_task_event(
                    task,
                    "task_completed",
                    new_state=ExecutionTaskState.SUCCEEDED_VERIFIED,
                    changes={
                        "completed_at": self._timestamp(),
                        "terminal_outcome": (
                            plan.execution_outcome
                            or "already_desired_verified"
                        ),
                        "verification_summary": {
                            **task.verification_summary,
                            "status": "verified",
                            "plan_status": plan.status.value,
                            "provider_dispatch_occurred": False,
                            **self._configuration_task_verification_evidence(
                                plan
                            ),
                        },
                        "legacy_projection": legacy,
                    },
                )
                return
            if task.state in {
                ExecutionTaskState.DISPATCHING,
                ExecutionTaskState.OBSERVING,
            }:
                self._record_task_event(
                    task,
                    "verification_started",
                    new_state=ExecutionTaskState.VERIFYING,
                    changes={
                        "verification_summary": {
                            **task.verification_summary,
                            "status": "verifying",
                        }
                    },
                )
            self._record_task_event(
                task,
                "task_completed",
                new_state=ExecutionTaskState.SUCCEEDED_VERIFIED,
                changes={
                    "completed_at": self._timestamp(),
                    "terminal_outcome": (
                        plan.operational.final_outcome
                        if plan.operational is not None
                        else plan.execution_outcome or "applied_verified"
                    ),
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "verified",
                        "plan_status": plan.status.value,
                        "provider_response_received": bool(
                            task.provider_attempts
                            and task.provider_attempts[-1].get(
                                "response_received"
                            )
                            is True
                        ),
                        **self._configuration_task_verification_evidence(
                            plan
                        ),
                    },
                    "legacy_projection": legacy,
                },
            )
            return
        if not dispatched:
            if error_code is None:
                return
            refusal = pre_dispatch_reasons.legacy_f1_reason(
                error_code, task.target
            )
            self._record_task_event(
                task,
                "preflight_failed",
                new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
                changes={
                    "completed_at": self._timestamp(),
                    "terminal_outcome": "failed_pre_dispatch",
                    "last_error": {
                        "error_code": error_code,
                        "failure_information": refusal,
                    },
                    "legacy_projection": legacy,
                },
                result_status="failure",
                error_code=error_code,
                failure_information=refusal,
            )
            return
        if plan.status in {
            PlanStatus.FAILED,
            PlanStatus.VERIFICATION_FAILED,
        }:
            if task.state in {
                ExecutionTaskState.DISPATCHING,
                ExecutionTaskState.OBSERVING,
            }:
                self._record_task_event(
                    task,
                    "verification_started",
                    new_state=ExecutionTaskState.VERIFYING,
                    changes={},
                )
            self._record_task_event(
                task,
                "task_completed",
                new_state=ExecutionTaskState.FAILED_POST_DISPATCH,
                changes={
                    "completed_at": self._timestamp(),
                    "terminal_outcome": "failed_post_dispatch",
                    "last_error": {
                        "error_code": (
                            error_code
                            or (plan.failure_information or {}).get(
                                "error_code"
                            )
                            or "verification_failed"
                        )
                    },
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "failed",
                        "provider_response_received": bool(
                            task.provider_attempts
                            and task.provider_attempts[-1].get(
                                "response_received"
                            )
                            is True
                        ),
                        **self._configuration_task_verification_evidence(
                            plan
                        ),
                    },
                    "legacy_projection": legacy,
                },
                result_status="failure",
                error_code=error_code,
            )
            return
        if task.state == ExecutionTaskState.DISPATCHING:
            self._record_task_event(
                task,
                "verification_started",
                new_state=ExecutionTaskState.OBSERVING,
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "pending",
                        "provider_response_received": bool(
                            task.provider_attempts
                            and task.provider_attempts[-1].get(
                                "response_received"
                            )
                            is True
                        ),
                    },
                    "last_error": (
                        {"error_code": error_code}
                        if error_code
                        else task.last_error
                    ),
                    "legacy_projection": legacy,
                },
                result_status="partial",
                error_code=error_code,
            )
        elif task.state == ExecutionTaskState.VERIFYING:
            self._record_task_event(
                task,
                "verification_evidence_updated",
                new_state=ExecutionTaskState.OBSERVING,
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "pending",
                    },
                    "last_error": (
                        {"error_code": error_code}
                        if error_code
                        else task.last_error
                    ),
                    "legacy_projection": legacy,
                },
                result_status="partial",
                error_code=error_code,
            )

    def _decorate_task_result(
        self,
        result: dict[str, Any],
        task: ExecutionTask | None,
        *,
        reused: bool,
    ) -> dict[str, Any]:
        if task is None:
            return result
        facts = self._dispatch_facts(task)
        return {
            **result,
            "task_id": task.task_id,
            "task_state": task.state.value,
            "task_reused": reused,
            "execution_task": {
                "task_id": task.task_id,
                "state": task.state.value,
                "terminal_outcome": task.terminal_outcome,
                "provider_dispatch_occurred": facts.provider_dispatch_occurred,
                "dispatch_phase": facts.dispatch_phase,
                "attempt_counts_basis": facts.attempt_counts_basis,
            },
        }

    async def apply(self, plan_id: str, expected_plan_hash: str = "") -> dict[str, Any]:
        plan_lock = self._plan_locks.setdefault(plan_id, asyncio.Lock())
        async with plan_lock:
            plan = self._load_for_projection(plan_id)
            if (
                plan.policy_decision is not None
                and plan.policy_decision.policy_version != POLICY_VERSION
                and not persisted_historical_policy_snapshot_matches(plan)
            ):
                self._require_policy_snapshot(plan)
            if (
                plan.policy_decision is not None
                and plan.policy_decision.policy_version != POLICY_VERSION
                and self._is_effectively_prohibited_plan(plan)
            ):
                raise GovernanceError(ErrorCode.PROHIBITED_CHANGE)
            try:
                self._require_policy_snapshot(plan)
            except GovernanceError as exc:
                # Preserve the existing durable refusal evidence for a
                # nonterminal historical plan. Projection compatibility does
                # not grant current execution authority, and the rejection is
                # recorded before any task creation or provider work.
                self._record(
                    plan,
                    "change_apply_rejected",
                    "rejected",
                    error_code=exc.code.value,
                )
                raise
            if self.f3_runtime is not None and self.f3_runtime.should_route(plan):
                return await self.f3_runtime.apply(plan, expected_plan_hash)
            if self.f3_runtime is not None and self.f3_runtime.is_covered_plan(plan):
                return self.f3_runtime.handle_legacy_apply(
                    plan, expected_plan_hash
                )
            self._refuse_dormant_profile_without_f3(plan)
            if any(
                op.action == configuration_delete.ACTION for op in plan.operations
            ):
                # HAMCP-155: never a legacy execution task for a delete.
                raise GovernanceError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    details={
                        "reason": configuration_delete.PENDING_ADMISSION_REASON,
                        "reason_code": configuration_delete.PENDING_ADMISSION_REASON,
                        "resource_type": "configuration_deletion",
                        "core_capability": configuration_delete.PROFILE,
                        "provider_dispatch_occurred": False,
                    },
                )
            if any(retry_proof_markers(op) or inverse_eligibility.markers(op) for op in plan.operations):
                # This eligibility class requires F3's whole-bundle checks.
                # Never consume approval or create a legacy execution task
                # when that execution authority is absent.
                self._reject_apply(
                    plan,
                    ErrorCode.UNSUPPORTED_CHANGE_OPERATION,
                    details={"required_action": "active_f3_execution_required"},
                )
            task, reused = self._resolve_task_for_apply(
                plan, expected_plan_hash
            )
            if (
                task is not None
                and task.state in TERMINAL_TASK_STATES
                and task.state
                != ExecutionTaskState.SUCCEEDED_VERIFIED
            ):
                return self._terminal_task_apply_result(task, plan)
            if task is not None and plan.status in {
                PlanStatus.APPLIED,
                PlanStatus.FAILED,
                PlanStatus.VERIFICATION_FAILED,
            }:
                # A crash may persist the operation-specific terminal plan
                # evidence before its task projection. Recover that
                # authoritative terminal result before applying the 24-hour
                # unresolved-evidence deadline.
                self._project_task_after_apply(task, plan)
                task = self._load_task(task.task_id)
                if (
                    task.state in TERMINAL_TASK_STATES
                    and task.state
                    != ExecutionTaskState.SUCCEEDED_VERIFIED
                ):
                    return self._terminal_task_apply_result(task, plan)
            if (
                task is not None
                and task.state not in TERMINAL_TASK_STATES
                and self._task_deadline_expired(task)
            ):
                if self._restart_reconciliation_candidate(plan):
                    self._terminalize_restart_reconciliation(
                        plan,
                        task,
                        RESTART_VERIFICATION_WINDOW_EXPIRED,
                    )
                    task = self._load_task(task.task_id)
                    plan = self._load(plan.plan_id)
                else:
                    self._manual_review_task(
                        task,
                        "maximum_post_dispatch_deadline_exceeded",
                        plan,
                    )
                return self._terminal_task_apply_result(task, plan)
            if (
                task is not None
                and task.state == ExecutionTaskState.CREATED
            ):
                self._record_task_event(
                    task,
                    "preflight_started",
                    new_state=ExecutionTaskState.PREFLIGHT,
                    changes={"started_at": self._timestamp()},
                )
            elif (
                task is not None
                and reused
                and self._task_is_dispatched(task)
            ):
                self._record_task_event(
                    task,
                    "duplicate_apply_prevented",
                    changes={},
                )
            if task is not None:
                self._active_task_ids_by_plan[plan.plan_id] = task.task_id
            try:
                if (
                    plan.contract_version
                    == OPERATIONAL_PLAN_CONTRACT_VERSION
                ):
                    if (
                        plan.operation
                        == ChangeOperation.CREATE_FULL_BACKUP
                    ):
                        result = await self._apply_operational_backup(
                            plan, expected_plan_hash
                        )
                    else:
                        result = await self._apply_operational_lifecycle(
                            plan, expected_plan_hash
                        )
                elif (
                    plan.contract_version
                    == CONFIGURATION_PLAN_CONTRACT_VERSION
                ):
                    result = await self._apply_configuration_plan(
                        plan, expected_plan_hash
                    )
                else:
                    # Reuse an already-present legacy bare-ID lock for
                    # compatibility with existing in-process callers, then
                    # publish the typed key used by both contract versions.
                    legacy_target_lock = self._target_locks.get(
                        plan.target_id
                    )
                    target_lock = self._target_locks.setdefault(
                        ("automation", plan.target_id),
                        legacy_target_lock or asyncio.Lock(),
                    )
                    if target_lock.locked():
                        self._record(
                            plan,
                            "change_apply_rejected",
                            "rejected",
                            error_code=ErrorCode.CHANGE_IN_PROGRESS.value,
                        )
                        raise GovernanceError(
                            ErrorCode.CHANGE_IN_PROGRESS
                        )
                    async with target_lock:
                        result = await self._apply_locked(
                            plan, expected_plan_hash
                        )
            except GovernanceError as exc:
                if task is not None:
                    persisted_plan = self._load(plan.plan_id)
                    task = self._load_task(task.task_id)
                    was_terminal = task.state in TERMINAL_TASK_STATES
                    self._project_task_after_apply(
                        task,
                        persisted_plan,
                        error_code=exc.code.value,
                    )
                    task = self._load_task(task.task_id)
                    if (
                        not was_terminal
                        and task.state == ExecutionTaskState.FAILED_PRE_DISPATCH
                    ):
                        # HAMCP-249: the first refusal names the reason this
                        # call just persisted; the error itself is unchanged.
                        exc.details = {
                            pre_dispatch_reasons.SUMMARY_KEY: (
                                pre_dispatch_reasons.legacy_f1_refusal(
                                    task.last_error, task.target
                                )
                            ),
                            **exc.details,
                        }
                raise
            finally:
                self._active_task_ids_by_plan.pop(plan.plan_id, None)
            if task is not None:
                persisted_plan = self._load(plan.plan_id)
                task = self._load_task(task.task_id)
                self._project_task_after_apply(task, persisted_plan)
                task = self._load_task(task.task_id)
            return self._decorate_task_result(
                result, task, reused=reused
            )

    async def _apply_operational_lifecycle(
        self, plan: ChangePlan, expected_plan_hash: str
    ) -> dict[str, Any]:
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.EXPIRED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
        self._require_current_normalization(plan)
        operational = plan.operational
        if operational is None or self.lifecycle_gateway is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        calculated = self.plan_hash(plan)
        if not expected_plan_hash or expected_plan_hash != calculated:
            self._reject_apply(
                plan,
                ErrorCode.APPROVAL_HASH_MISMATCH,
                details={
                    "hash_validation": {
                        "performed": bool(expected_plan_hash),
                        "result": (
                            "mismatch"
                            if expected_plan_hash
                            else "not_supplied"
                        ),
                    }
                },
            )
        if plan.status == PlanStatus.APPLIED:
            self._record(
                plan,
                f"{plan.operation.value}_apply_attempted",
                "success",
            )
            self._record(
                plan,
                f"{plan.operation.value}_no_redispatch_prevented",
                "success",
            )
            return {
                "status": "already_applied",
                "provider_dispatch_occurred": True,
                "redispatch_performed": False,
                "plan": self._public(plan, include_configs=False),
            }
        if (
            plan.status == PlanStatus.APPLYING
            and operational.dispatch.get("attempt_count") == 1
        ):
            self._record(
                plan,
                f"{plan.operation.value}_apply_attempted",
                "success",
            )
            self._record(
                plan,
                f"{plan.operation.value}_no_redispatch_prevented",
                "success",
            )
            plan.status = PlanStatus.VERIFICATION_REQUIRED
            plan.execution_outcome = "verification_pending"
            operational.final_outcome = "verification_pending"
            operational.verification.status = "verification_pending"
            self._record(
                plan,
                f"{plan.operation.value}_dispatch_recovered",
                "partial",
                error_code=(
                    ErrorCode.OPERATIONAL_DISPATCH_INDETERMINATE.value
                ),
            )
            return await self._resume_lifecycle_verification(plan)
        if plan.status == PlanStatus.VERIFICATION_REQUIRED:
            self._record(
                plan,
                f"{plan.operation.value}_apply_attempted",
                "success",
            )
            self._record(
                plan,
                f"{plan.operation.value}_no_redispatch_prevented",
                "success",
            )
            return await self._resume_lifecycle_verification(plan)
        if plan.status in {
            PlanStatus.FAILED,
            PlanStatus.VERIFICATION_FAILED,
        } or plan.approval.state == ApprovalState.CONSUMED:
            raise GovernanceError(ErrorCode.DUPLICATE_APPLY_ATTEMPT)
        if plan.status == PlanStatus.REJECTED:
            self._reject_apply(plan, ErrorCode.CHANGE_PLAN_REJECTED)
        self._require_dispatch_approval(plan)
        if plan.approval.bound_plan_hash != calculated:
            self._reject_apply(plan, ErrorCode.APPROVAL_HASH_MISMATCH)
        self._record(
            plan,
            f"{plan.operation.value}_apply_attempted",
            "success",
        )

        target_lock = self._target_locks.setdefault(
            _lifecycle_lock_key(plan), asyncio.Lock()
        )
        if target_lock.locked():
            self._reject_apply(plan, ErrorCode.CHANGE_IN_PROGRESS)
        async with target_lock:
            try:
                fresh = await self.lifecycle_gateway.planning_evidence(
                    plan.operation.value,
                    plan.target_id,
                    **_lifecycle_provider_hint(plan),
                )
            except LifecycleGatewayError as exc:
                code = self._lifecycle_error_code(
                    exc.category, dispatched=False
                )
                self._record(
                    plan,
                    f"{plan.operation.value}_preflight_failed",
                    "failure",
                    error_code=code.value,
                    failure_category=exc.category,
                    failure_stage="pre_dispatch",
                )
                raise _asked_provider(GovernanceError(
                    code,
                    details=_operational_failure_details(
                        exc.category, dispatched=False
                    ),
                ), exc) from None
            fresh_provider = fresh.get("provider")
            fresh_baseline = fresh.get("baseline")
            if (
                not isinstance(fresh_provider, dict)
                or not isinstance(fresh_baseline, dict)
                or not self._lifecycle_preflight_matches(
                    plan, fresh_provider, fresh_baseline
                )
            ):
                self._record(
                    plan,
                    f"{plan.operation.value}_preflight_failed",
                    "failure",
                    error_code=ErrorCode.STALE_TARGET_STATE.value,
                    failure_category="stale_target_state",
                    failure_stage="pre_dispatch",
                )
                raise GovernanceError(
                    ErrorCode.STALE_TARGET_STATE,
                    details=_operational_failure_details(
                        "stale_target_state", dispatched=False
                    ),
                )
            apply_validation = fresh_baseline.get(
                "configuration_validation"
            )
            if plan.operation in {
                ChangeOperation.CONTROLLED_RELOAD,
                ChangeOperation.RESTART_HOME_ASSISTANT,
            }:
                operational.dispatch["apply_validation"] = apply_validation
                operational.dispatch["validation_changed_since_planning"] = (
                    _configuration_validation_changed(
                        operational.baseline.get(
                            "configuration_validation"
                        ),
                        apply_validation,
                    )
                )
                if (
                    not isinstance(apply_validation, dict)
                    or apply_validation.get("status") != "valid"
                ):
                    self._record(
                        plan,
                        f"{plan.operation.value}_validation_failed",
                        "failure",
                        error_code=(
                            ErrorCode.OPERATIONAL_VALIDATION_FAILED.value
                        ),
                        failure_category="configuration_invalid",
                        failure_stage="pre_dispatch",
                    )
                    raise GovernanceError(
                        ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                        details=_operational_failure_details(
                            "configuration_invalid", dispatched=False
                        ),
                    )

            async def before_dispatch() -> None:
                self._require_policy_snapshot(plan)
                self._require_dispatch_approval(plan)
                if operational.dispatch.get("attempt_count") not in {
                    0,
                    None,
                }:
                    raise GovernanceError(
                        ErrorCode.DUPLICATE_APPLY_ATTEMPT
                    )
                self._consume_approval_bundle(plan)
                plan.status = PlanStatus.APPLYING
                plan.execution_outcome = "dispatching"
                plan.apply_request_id = current_request_id()
                attempted_at = self._timestamp()
                dispatch_record = {
                    "attempt_count": 1,
                    "dispatched": True,
                    "request_id": plan.apply_request_id,
                    "attempted_at": attempted_at,
                }
                if (
                    plan.operation
                    == ChangeOperation.RESTART_HOME_ASSISTANT
                ):
                    parsed_attempted_at = (
                        _parse_governance_timestamp(attempted_at)
                    )
                    if parsed_attempted_at is None:
                        raise GovernanceError(
                            ErrorCode.INTERNAL_INVARIANT_VIOLATION
                        )
                    dispatch_record[
                        "outage_observation_deadline"
                    ] = (
                        parsed_attempted_at
                        + timedelta(
                            seconds=(
                                RESTART_OUTAGE_ELIGIBILITY_WINDOW_SECONDS
                            )
                        )
                    ).isoformat()
                operational.dispatch.update(dispatch_record)
                self._record(
                    plan,
                    f"{plan.operation.value}_dispatch_recorded",
                    "success",
                )

            try:
                dispatch = await self._dispatch_lifecycle(
                    plan, before_dispatch=before_dispatch
                )
                operational.dispatch.update(
                    {
                        "provider_response_received": (
                            dispatch.provider_response_received
                        ),
                        "provider_response_at": self._timestamp(),
                        "provider_result": dispatch.response,
                        "restart_dispatch_confirmed": (
                            plan.operation
                            == ChangeOperation.RESTART_HOME_ASSISTANT
                            and dispatch.provider_response_received
                        ),
                        **(
                            {
                                "update_sent": dispatch.update_sent,
                                "update_outcome": dispatch.outcome,
                                "pre_update_backup": dict(dispatch.backup),
                            }
                            if plan.operation == ChangeOperation.UPDATE_ADDON
                            else {}
                        ),
                        **(
                            {
                                "options_outcome": dispatch.outcome,
                                "options_binding": dict(dispatch.binding),
                            }
                            if plan.operation
                            == ChangeOperation.SET_ADDON_OPTIONS
                            else {}
                        ),
                    }
                )
                self._record(
                    plan,
                    f"{plan.operation.value}_provider_completed",
                    "success",
                )
            except LifecycleGatewayError as exc:
                if not exc.dispatched:
                    code = self._lifecycle_error_code(
                        exc.category, dispatched=False
                    )
                    plan.failure_information = {
                        "error_code": code.value,
                        **_operational_failure_details(
                            exc.category, dispatched=False
                        ),
                    }
                    self._record(
                        plan,
                        f"{plan.operation.value}_dispatch_rejected",
                        "failure",
                        error_code=code.value,
                        failure_category=exc.category,
                        failure_stage="pre_dispatch",
                    )
                    raise _asked_provider(GovernanceError(
                        code,
                        details=_operational_failure_details(
                            exc.category, dispatched=False
                        ),
                    ), exc) from None
                operational.dispatch["provider_response_received"] = False
                operational.dispatch["failure_category"] = exc.category
                plan.status = PlanStatus.VERIFICATION_REQUIRED
                plan.execution_outcome = "verification_pending"
                operational.final_outcome = "verification_pending"
                self._record(
                    plan,
                    f"{plan.operation.value}_dispatch_indeterminate",
                    "partial",
                    error_code=(
                        ErrorCode.OPERATIONAL_DISPATCH_INDETERMINATE.value
                    ),
                    failure_category=exc.category,
                    failure_stage="post_dispatch",
                )
            return await self._resume_lifecycle_verification(plan)

    async def _dispatch_lifecycle(
        self,
        plan: ChangePlan,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
    ):
        if self.lifecycle_gateway is None:
            raise LifecycleGatewayError("provider_unavailable")
        if plan.operation == ChangeOperation.CONTROLLED_RELOAD:
            return await self.lifecycle_gateway.dispatch_reload(
                plan.target_id, before_dispatch=before_dispatch
            )
        if plan.operation == ChangeOperation.RESTART_ADDON:
            return await self.lifecycle_gateway.dispatch_addon_restart(
                plan.target_id,
                before_dispatch=before_dispatch,
                **_lifecycle_provider_hint(plan),
            )
        if plan.operation == ChangeOperation.RESTART_SELF_ADDON:
            return await self.lifecycle_gateway.dispatch_self_addon_restart(
                plan.target_id,
                before_dispatch=before_dispatch,
                planned_process_instance_id=plan.operational.baseline.get(
                    "process_instance_id"
                ),
                **_lifecycle_provider_hint(plan),
            )
        if plan.operation in ADDON_STATE_OPERATIONS:
            return await self.lifecycle_gateway.dispatch_addon_state(
                plan.target_id,
                action=ADDON_STATE_ACTIONS[plan.operation],
                before_dispatch=before_dispatch,
                **_lifecycle_provider_hint(plan),
            )
        if plan.operation == ChangeOperation.UPDATE_ADDON:
            return await self.lifecycle_gateway.dispatch_addon_update(
                plan.target_id,
                baseline=plan.operational.baseline,
                before_dispatch=before_dispatch,
                **_lifecycle_provider_hint(plan),
            )
        if plan.operation == ChangeOperation.SET_ADDON_OPTIONS:
            return await self.lifecycle_gateway.dispatch_addon_options(
                plan.target_id,
                baseline=plan.operational.baseline,
                before_dispatch=before_dispatch,
                **_lifecycle_provider_hint(plan),
            )
        if plan.operation == ChangeOperation.RESTART_HOME_ASSISTANT:
            return await self.lifecycle_gateway.dispatch_home_assistant_restart(
                before_dispatch=before_dispatch
            )
        raise LifecycleGatewayError("invalid_request")

    async def _resume_lifecycle_verification(
        self, plan: ChangePlan
    ) -> dict[str, Any]:
        operational = plan.operational
        if (
            operational is None
            or self.lifecycle_gateway is None
            or operational.dispatch.get("attempt_count") != 1
        ):
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        verification = operational.verification
        verification.attempt_count += 1
        verification.checked_at = self._timestamp()
        self._record(
            plan,
            f"{plan.operation.value}_verification_started",
            "success",
        )
        try:
            if plan.operation == ChangeOperation.CONTROLLED_RELOAD:
                result = await self.lifecycle_gateway.verify_reload(
                    plan.target_id
                )
            elif plan.operation == ChangeOperation.RESTART_ADDON:
                result = (
                    await self.lifecycle_gateway.verify_addon_restart(
                        plan.target_id,
                        baseline=operational.baseline,
                        provider_response_received=bool(
                            operational.dispatch.get(
                                "provider_response_received"
                            )
                        ),
                        provider_evidence=(
                            operational.provider_capability_evidence
                        ),
                    )
                )
            elif plan.operation == ChangeOperation.RESTART_SELF_ADDON:
                result = (
                    await self.lifecycle_gateway.verify_self_addon_restart(
                        plan.target_id,
                        baseline=operational.baseline,
                        provider_response_received=bool(
                            operational.dispatch.get(
                                "provider_response_received"
                            )
                        ),
                        provider_evidence=(
                            operational.provider_capability_evidence
                        ),
                    )
                )
            elif plan.operation in ADDON_STATE_OPERATIONS:
                result = await self.lifecycle_gateway.verify_addon_state(
                    plan.target_id,
                    action=ADDON_STATE_ACTIONS[plan.operation],
                    baseline=operational.baseline,
                    provider_response_received=bool(
                        operational.dispatch.get(
                            "provider_response_received"
                        )
                    ),
                    provider_evidence=(
                        operational.provider_capability_evidence
                    ),
                )
            elif plan.operation == ChangeOperation.UPDATE_ADDON:
                backup = operational.dispatch.get("pre_update_backup")
                backup_id = (
                    backup.get("backup_id")
                    if isinstance(backup, dict)
                    else None
                )
                result = await self.lifecycle_gateway.verify_addon_update(
                    plan.target_id,
                    baseline=operational.baseline,
                    provider_response_received=bool(
                        operational.dispatch.get(
                            "provider_response_received"
                        )
                    ),
                    backup_id=(
                        backup_id if isinstance(backup_id, str) else None
                    ),
                    # An apply interrupted before its outcome was recorded
                    # may have sent the update: read it back, never assume.
                    update_sent=operational.dispatch.get("update_sent")
                    is not False,
                )
            elif plan.operation == ChangeOperation.SET_ADDON_OPTIONS:
                binding = operational.dispatch.get("options_binding")
                outcome = operational.dispatch.get("options_outcome")
                result = await self.lifecycle_gateway.verify_addon_options(
                    plan.target_id,
                    baseline=operational.baseline,
                    # An apply interrupted before its outcome was recorded
                    # may have sent the write: it is never a success.
                    outcome=(
                        outcome
                        if outcome in {"ok", "definitive", "ambiguous"}
                        else "ambiguous"
                    ),
                    binding=binding if isinstance(binding, dict) else {},
                )
            elif (
                plan.operation
                == ChangeOperation.RESTART_HOME_ASSISTANT
            ):
                outage_state = (
                    self._home_assistant_outage_evidence_state(
                        plan,
                        operational.verification.evidence,
                    )
                )
                result = (
                    await self.lifecycle_gateway.verify_home_assistant_restart(
                        baseline=operational.baseline,
                        restart_dispatch_confirmed=bool(
                            operational.dispatch.get(
                                "restart_dispatch_confirmed"
                            )
                        ),
                        authoritative_outage_observed=bool(
                            outage_state["authoritative"]
                        ),
                        outage_observation_window_open=(
                            outage_state["window_status"] == "open"
                        ),
                        outage_observation_deadline=(
                            operational.dispatch.get(
                                "outage_observation_deadline"
                            )
                        ),
                    )
                )
            else:
                raise LifecycleGatewayError("invalid_request")
        except LifecycleGatewayError as exc:
            result = {
                "status": "pending",
                "mismatch_fields": ["provider_unavailable"],
                "evidence": {
                    "failure_category": exc.category,
                    "redispatch_performed": False,
                },
            }
        if plan.operation == ChangeOperation.RESTART_HOME_ASSISTANT:
            result = self._merge_home_assistant_restart_verification(
                plan, result
            )
        verification.status = str(result.get("status") or "failed")
        verification.operation_completed = (
            verification.status == "verified"
        )
        verification.inventory_readable = (
            verification.status in {"verified", "failed"}
        )
        evidence = dict(result.get("evidence") or {})
        if evidence.get("expected_disruption_observed") is True:
            operational.dispatch["expected_disruption_observed"] = True
        verification.mismatch_fields = [
            str(value)[:160]
            for value in (result.get("mismatch_fields") or [])[:20]
        ]
        verification.evidence = evidence
        if verification.status == "verified":
            plan.status = PlanStatus.APPLIED
            plan.applied_at = self._timestamp()
            plan.execution_outcome = "applied_verified"
            operational.final_outcome = (
                f"{plan.operation.value}_and_verified"
            )
            self._record(
                plan,
                f"{plan.operation.value}_verified",
                "success",
            )
            return {
                "status": "applied",
                "provider_dispatch_occurred": True,
                "provider_response_received": bool(
                    operational.dispatch.get(
                        "provider_response_received"
                    )
                ),
                "expected_disruption_observed": bool(
                    operational.dispatch.get(
                        "expected_disruption_observed"
                    )
                ),
                "redispatch_performed": False,
                "fallback": "none",
                "fallback_occurred": False,
                "verification": verification.__dict__,
                "rollback_available": False,
                "plan": self._public(plan, include_configs=False),
            }
        if verification.status == "pending":
            plan.status = PlanStatus.VERIFICATION_REQUIRED
            plan.execution_outcome = "verification_pending"
            operational.final_outcome = "verification_pending"
            self._record(
                plan,
                f"{plan.operation.value}_verification_deferred",
                "partial",
                error_code=(
                    ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                ),
            )
            return {
                "status": "verification_pending",
                "provider_dispatch_occurred": True,
                "redispatch_performed": False,
                "fallback": "none",
                "fallback_occurred": False,
                "verification": verification.__dict__,
                "plan": self._public(plan, include_configs=False),
            }
        plan.status = PlanStatus.VERIFICATION_FAILED
        plan.execution_outcome = "verification_failed"
        operational.final_outcome = "verification_failed"
        plan.failure_information = {
            "error_code": (
                ErrorCode.OPERATIONAL_VERIFICATION_FAILED.value
            ),
            "mismatch_fields": verification.mismatch_fields,
        }
        self._record(
            plan,
            f"{plan.operation.value}_verification_failed",
            "failure",
            error_code=ErrorCode.OPERATIONAL_VERIFICATION_FAILED.value,
        )
        raise GovernanceError(
            ErrorCode.OPERATIONAL_VERIFICATION_FAILED,
            details={
                "provider_dispatch_occurred": True,
                "failure_stage": "verification",
                "fallback": "none",
                "fallback_occurred": False,
            },
        )

    def _home_assistant_outage_evidence_state(
        self,
        plan: ChangePlan,
        evidence: dict[str, Any],
        *,
        now: str | None = None,
    ) -> dict[str, Any]:
        """Validate one complete persisted Core-outage evidence record."""

        operational = plan.operational
        if operational is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        dispatch = operational.dispatch
        attempted_at = _parse_governance_timestamp(
            dispatch.get("attempted_at")
        )
        deadline_value = dispatch.get("outage_observation_deadline")
        deadline = _parse_governance_timestamp(deadline_value)
        checked_at = _parse_governance_timestamp(
            now if now is not None else self._timestamp()
        )
        expected_deadline = (
            attempted_at
            + timedelta(
                seconds=(
                    RESTART_OUTAGE_ELIGIBILITY_WINDOW_SECONDS
                )
            )
            if attempted_at is not None
            else None
        )
        deadline_valid = (
            isinstance(deadline_value, str)
            and deadline is not None
            and expected_deadline is not None
            and deadline == expected_deadline
            and deadline_value == expected_deadline.isoformat()
        )
        attempt_count = dispatch.get("attempt_count")
        first_unavailable = _parse_governance_timestamp(
            evidence.get("first_unavailable_at")
        )
        last_unavailable = _parse_governance_timestamp(
            evidence.get("last_unavailable_at")
        )
        unavailable_count = evidence.get(
            "unavailable_observation_count"
        )
        sources = _bounded_restart_evidence_sources(
            evidence.get("restart_evidence_sources")
        )
        authoritative = (
            evidence.get("outage_observed") is True
            and evidence.get("home_assistant_core_unavailable") is True
            and plan.approval.state == ApprovalState.CONSUMED
            and dispatch.get("dispatched") is True
            and isinstance(attempt_count, int)
            and not isinstance(attempt_count, bool)
            and attempt_count >= 1
            and attempted_at is not None
            and deadline_valid
            and first_unavailable is not None
            and last_unavailable is not None
            and isinstance(unavailable_count, int)
            and not isinstance(unavailable_count, bool)
            and 1
            <= unavailable_count
            <= MAX_RESTART_OUTAGE_OBSERVATIONS
            and (
                "home_assistant_core_connection_probe"
                in sources
            )
            and evidence.get("outage_failure_category")
            in HOME_ASSISTANT_OUTAGE_CATEGORIES
            and attempted_at <= first_unavailable
            and first_unavailable <= last_unavailable
            and last_unavailable <= deadline
            and (
                checked_at is None
                or last_unavailable <= checked_at
            )
        )
        if authoritative:
            window_status = "qualified"
            reason = None
        elif not deadline_valid:
            window_status = "invalid"
            reason = "restart_evidence_contract_invalid"
        elif checked_at is not None and checked_at > deadline:
            window_status = "expired"
            reason = "restart_evidence_window_expired"
        else:
            window_status = "open"
            reason = "restart_evidence"
        return {
            "authoritative": authoritative,
            "window_status": window_status,
            "reason": reason,
            "attempted_at": (
                attempted_at.isoformat()
                if attempted_at is not None
                else None
            ),
            "deadline": (
                deadline.isoformat() if deadline is not None else None
            ),
            "sources": sources,
            "first_unavailable_at": (
                first_unavailable.isoformat()
                if first_unavailable is not None
                else None
            ),
            "last_unavailable_at": (
                last_unavailable.isoformat()
                if last_unavailable is not None
                else None
            ),
            "unavailable_observation_count": (
                unavailable_count if authoritative else 0
            ),
            "outage_failure_category": (
                evidence.get("outage_failure_category")
                if authoritative
                else None
            ),
        }

    def _home_assistant_reconnection_evidence_state(
        self,
        evidence: dict[str, Any],
        *,
        outage_state: dict[str, Any],
        now: str,
    ) -> dict[str, Any]:
        """Validate an explicit successful identity read after the outage."""

        reconnected_at = _parse_governance_timestamp(
            evidence.get("reconnected_at")
        )
        first_unavailable = _parse_governance_timestamp(
            outage_state.get("first_unavailable_at")
        )
        checked_at = _parse_governance_timestamp(now)
        sources = _bounded_restart_evidence_sources(
            evidence.get("restart_evidence_sources")
        )
        authoritative = (
            outage_state.get("authoritative") is True
            and evidence.get("home_assistant_reconnected") is True
            and reconnected_at is not None
            and first_unavailable is not None
            and reconnected_at > first_unavailable
            and (
                checked_at is None
                or reconnected_at <= checked_at
            )
            and "home_assistant_core_reconnected" in sources
        )
        return {
            "authoritative": authoritative,
            "reconnected_at": (
                reconnected_at.isoformat()
                if authoritative and reconnected_at is not None
                else None
            ),
        }

    def _merge_home_assistant_restart_verification(
        self,
        plan: ChangePlan,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        """Normalize and monotonically merge authoritative Core evidence."""

        operational = plan.operational
        if operational is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        verification = operational.verification
        persisted = dict(verification.evidence)
        current = dict(result.get("evidence") or {})
        observed_at = self._timestamp()
        persisted_state = self._home_assistant_outage_evidence_state(
            plan, persisted, now=observed_at
        )
        persisted_reconnection_state = (
            self._home_assistant_reconnection_evidence_state(
                persisted,
                outage_state=persisted_state,
                now=observed_at,
            )
        )
        current_sources = _bounded_restart_evidence_sources(
            current.get("restart_evidence_sources")
        )
        current_observed_at = current.get("outage_observed_at")
        current_candidate = {
            "outage_observed": current.get("outage_observed"),
            "home_assistant_core_unavailable": current.get(
                "home_assistant_core_unavailable"
            ),
            "first_unavailable_at": current_observed_at,
            "last_unavailable_at": current_observed_at,
            "unavailable_observation_count": 1,
            "outage_failure_category": current.get(
                "failure_category"
            ),
            "restart_evidence_sources": current_sources,
        }
        current_state = self._home_assistant_outage_evidence_state(
            plan,
            current_candidate,
            now=observed_at,
        )

        outage_fields = {
            "outage_observed",
            "expected_disruption_observed",
            "home_assistant_core_unavailable",
            "outage_observed_at",
            "first_unavailable_at",
            "last_unavailable_at",
            "unavailable_observation_count",
            "outage_failure_category",
            "last_unavailable_failure_category",
            "outage_window_status",
            "dispatch_attempted_at",
            "outage_observation_deadline",
        }
        recovery_fields = {
            "home_assistant_reconnected",
            "reconnected_at",
        }
        merged = dict(persisted)
        if not persisted_state["authoritative"]:
            for field in outage_fields | recovery_fields:
                merged.pop(field, None)
            merged["restart_evidence_sources"] = [
                source
                for source in persisted_state["sources"]
                if source
                not in {
                    "home_assistant_core_connection_probe",
                    "home_assistant_core_reconnected",
                }
            ]
            if persisted.get("outage_observed") is True:
                merged["outage_evidence_rejected_reason"] = (
                    persisted_state["reason"]
                )
        for field, value in current.items():
            if (
                field in outage_fields
                or field in recovery_fields
                or field == "restart_evidence_sources"
                or (
                    field == "failure_category"
                    and current.get("outage_observed") is True
                )
            ):
                continue
            if isinstance(value, bool) and isinstance(
                merged.get(field), bool
            ):
                merged[field] = bool(merged[field] or value)
            else:
                merged[field] = value

        if persisted_state["authoritative"]:
            merged.update(
                {
                    "outage_observed": True,
                    "expected_disruption_observed": True,
                    "home_assistant_core_unavailable": True,
                    "first_unavailable_at": persisted_state[
                        "first_unavailable_at"
                    ],
                    "last_unavailable_at": persisted_state[
                        "last_unavailable_at"
                    ],
                    "unavailable_observation_count": persisted_state[
                        "unavailable_observation_count"
                    ],
                    "outage_failure_category": persisted_state[
                        "outage_failure_category"
                    ],
                }
            )
            sources = list(persisted_state["sources"])
        else:
            sources = [
                source
                for source in _bounded_restart_evidence_sources(
                    merged.get("restart_evidence_sources")
                )
                if source
                not in {
                    "home_assistant_core_connection_probe",
                    "home_assistant_core_reconnected",
                }
            ]

        if current_state["authoritative"]:
            merged.update(
                {
                    "outage_observed": True,
                    "expected_disruption_observed": True,
                    "home_assistant_core_unavailable": True,
                    "first_unavailable_at": (
                        _earliest_governance_timestamp(
                            merged.get("first_unavailable_at"),
                            str(
                                current_state[
                                    "first_unavailable_at"
                                ]
                            ),
                        )
                    ),
                    "last_unavailable_at": (
                        _latest_governance_timestamp(
                            merged.get("last_unavailable_at"),
                            str(
                                current_state[
                                    "last_unavailable_at"
                                ]
                            ),
                        )
                    ),
                    "unavailable_observation_count": min(
                        MAX_RESTART_OUTAGE_OBSERVATIONS,
                        int(
                            merged.get(
                                "unavailable_observation_count"
                            )
                            or 0
                        )
                        + 1,
                    ),
                    "outage_failure_category": current_state[
                        "outage_failure_category"
                    ],
                }
            )
            for source in current_state["sources"]:
                if source not in sources:
                    sources.append(source)

        merged["restart_evidence_sources"] = sources[
            :MAX_RESTART_EVIDENCE_SOURCES
        ]
        normalized_state = self._home_assistant_outage_evidence_state(
            plan, merged, now=observed_at
        )
        merged["dispatch_attempted_at"] = operational.dispatch.get(
            "attempted_at"
        )
        merged["outage_observation_deadline"] = (
            operational.dispatch.get("outage_observation_deadline")
        )
        merged["outage_window_status"] = normalized_state[
            "window_status"
        ]
        merged["outage_observed"] = bool(
            normalized_state["authoritative"]
        )
        merged["expected_disruption_observed"] = bool(
            normalized_state["authoritative"]
        )
        if not normalized_state["authoritative"]:
            for field in (
                "home_assistant_core_unavailable",
                "first_unavailable_at",
                "last_unavailable_at",
                "unavailable_observation_count",
                "outage_failure_category",
            ):
                merged.pop(field, None)
            sources = [
                source
                for source in sources
                if source
                not in {
                    "home_assistant_core_connection_probe",
                    "home_assistant_core_reconnected",
                }
            ]
        current_reconnection_state = (
            self._home_assistant_reconnection_evidence_state(
                current,
                outage_state=normalized_state,
                now=observed_at,
            )
        )
        if (
            normalized_state["authoritative"]
            and persisted_reconnection_state["authoritative"]
        ):
            merged["home_assistant_reconnected"] = True
            merged["reconnected_at"] = persisted_reconnection_state[
                "reconnected_at"
            ]
            if "home_assistant_core_reconnected" not in sources:
                sources.append("home_assistant_core_reconnected")
        elif (
            normalized_state["authoritative"]
            and current_reconnection_state["authoritative"]
        ):
            merged["home_assistant_reconnected"] = True
            merged["reconnected_at"] = current_reconnection_state[
                "reconnected_at"
            ]
            for source in current_sources:
                if source not in sources:
                    sources.append(source)
            merged.pop("failure_category", None)
        else:
            merged.pop("home_assistant_reconnected", None)
            merged.pop("reconnected_at", None)
            sources = [
                source
                for source in sources
                if source != "home_assistant_core_reconnected"
            ]
        merged["restart_evidence_sources"] = sources[
            :MAX_RESTART_EVIDENCE_SOURCES
        ]
        merged_reconnection_state = (
            self._home_assistant_reconnection_evidence_state(
                merged,
                outage_state=normalized_state,
                now=observed_at,
            )
        )

        operational.dispatch["expected_disruption_observed"] = bool(
            normalized_state["authoritative"]
        )
        restart_dispatch_confirmed = bool(
            operational.dispatch.get("restart_dispatch_confirmed")
        )
        merged["restart_dispatch_confirmed"] = (
            restart_dispatch_confirmed
        )
        merged["redispatch_performed"] = False
        restart_evidence_complete = (
            restart_dispatch_confirmed
            and normalized_state["authoritative"]
            and merged_reconnection_state["authoritative"]
        )
        mismatch_fields = [
            str(value)[:160]
            for value in (result.get("mismatch_fields") or [])[:20]
            if str(value)
            not in {
                "restart_evidence",
                "restart_evidence_contract_invalid",
                "restart_evidence_window_expired",
            }
        ]
        if not restart_evidence_complete:
            mismatch_fields.append(
                str(normalized_state["reason"] or "restart_evidence")
            )
        status = str(result.get("status") or "failed")
        if status == "verified" and mismatch_fields:
            status = "pending"
        return {
            **result,
            "status": status,
            "mismatch_fields": list(dict.fromkeys(mismatch_fields)),
            "evidence": merged,
        }

    @staticmethod
    def _eligible_lifecycle_reconciliation(plan: ChangePlan) -> bool:
        operational = plan.operational
        return (
            plan.contract_version
            == OPERATIONAL_PLAN_CONTRACT_VERSION
            and plan.operation in LIFECYCLE_OPERATIONS
            and plan.status
            in {
                PlanStatus.APPLYING,
                PlanStatus.VERIFICATION_REQUIRED,
            }
            and operational is not None
            and operational.dispatch.get("attempt_count") == 1
            and operational.dispatch.get("dispatched") is True
            and plan.approval.state == ApprovalState.CONSUMED
        )

    @staticmethod
    def _restart_reconciliation_candidate(plan: ChangePlan) -> bool:
        return bool(
            plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
            and plan.operation in RESTART_RECONCILIATION_OPERATIONS
            and plan.status
            in {
                PlanStatus.APPLYING,
                PlanStatus.VERIFICATION_REQUIRED,
            }
            and plan.operational is not None
        )

    @staticmethod
    def _restart_reconciliation_persisted_state(
        plan: ChangePlan,
        task: ExecutionTask | None,
    ) -> dict[str, Any]:
        plan_state: dict[str, Any] = {}
        if plan.operational is not None:
            candidate = plan.operational.dispatch.get(
                "restart_reconciliation"
            )
            if isinstance(candidate, dict):
                plan_state = dict(candidate)
        if task is not None:
            candidate = task.verification_summary.get(
                "restart_reconciliation"
            )
            if isinstance(candidate, dict) and candidate:
                return dict(candidate)
        return plan_state

    def _restart_evidence_deadline(
        self,
        plan: ChangePlan,
        task: ExecutionTask | None,
    ) -> tuple[datetime | None, str | None]:
        if task is not None:
            if not self._task_is_dispatched(task):
                return None, "restart_task_dispatch_evidence_missing"
            try:
                if task.maximum_post_dispatch_deadline is None:
                    raise ValueError("missing deadline")
                return (
                    parse_task_timestamp(
                        task.maximum_post_dispatch_deadline
                    ),
                    None,
                )
            except (TypeError, ValueError):
                return None, RESTART_RECONCILIATION_STATE_INVALID
        operational = plan.operational
        if operational is None:
            return None, RESTART_RECONCILIATION_STATE_INVALID
        attempted_at = _parse_governance_timestamp(
            operational.dispatch.get("attempted_at")
        )
        if attempted_at is None:
            return None, RESTART_DISPATCH_TIMESTAMP_UNAVAILABLE
        return attempted_at + EXECUTION_TASK_POST_DISPATCH_DEADLINE, None

    def _restart_reconciliation_gate(
        self,
        plan: ChangePlan,
        task: ExecutionTask | None,
    ) -> dict[str, Any]:
        if not self._restart_reconciliation_candidate(plan):
            return {"eligible": False, "reason": "not_restart_candidate"}
        operational = plan.operational
        assert operational is not None
        if task is not None and task.state in TERMINAL_TASK_STATES:
            return {"eligible": False, "reason": "task_terminal"}
        if plan.approval.state != ApprovalState.CONSUMED:
            return {
                "eligible": False,
                "terminal_reason": "restart_approval_consumption_missing",
            }
        if (
            operational.dispatch.get("attempt_count") != 1
            or operational.dispatch.get("dispatched") is not True
        ):
            return {
                "eligible": False,
                "terminal_reason": "restart_dispatch_evidence_invalid",
            }
        deadline, deadline_error = self._restart_evidence_deadline(
            plan, task
        )
        if deadline_error is not None:
            return {
                "eligible": False,
                "terminal_reason": deadline_error,
            }
        assert deadline is not None
        now = self.now()
        if now >= deadline:
            return {
                "eligible": False,
                "terminal_reason": RESTART_VERIFICATION_WINDOW_EXPIRED,
                "evidence_deadline": deadline.isoformat(),
            }
        state = self._restart_reconciliation_persisted_state(plan, task)
        try:
            attempt_count = int(state.get("attempt_count", 0))
            if attempt_count < 0 or isinstance(
                state.get("attempt_count", 0), bool
            ):
                raise ValueError("invalid attempt count")
            next_value = state.get("next_attempt_at")
            next_attempt = (
                parse_task_timestamp(next_value)
                if next_value is not None
                else None
            )
            if next_attempt is not None and next_attempt > deadline:
                raise ValueError("next attempt exceeds deadline")
        except (TypeError, ValueError):
            return {
                "eligible": False,
                "terminal_reason": RESTART_RECONCILIATION_STATE_INVALID,
                "evidence_deadline": deadline.isoformat(),
            }
        if next_attempt is not None and now < next_attempt:
            return {
                "eligible": False,
                "reason": "restart_reconciliation_backoff",
                "backoff": True,
                "attempt_count": attempt_count,
                "next_attempt_at": next_attempt.isoformat(),
                "evidence_deadline": deadline.isoformat(),
            }
        if self.lifecycle_gateway is None:
            return {
                "eligible": False,
                "reason": "restart_reconciliation_provider_unavailable",
                "attempt_count": attempt_count,
                "evidence_deadline": deadline.isoformat(),
            }
        return {
            "eligible": True,
            "attempt_count": attempt_count,
            "evidence_deadline": deadline.isoformat(),
        }

    def _terminalize_restart_reconciliation(
        self,
        plan: ChangePlan,
        task: ExecutionTask | None,
        reason: str,
    ) -> bool:
        if not self._restart_reconciliation_candidate(plan):
            return False
        operational = plan.operational
        assert operational is not None
        now = self._timestamp()
        persisted = self._restart_reconciliation_persisted_state(
            plan, task
        )
        deadline, _deadline_error = self._restart_evidence_deadline(
            plan, task
        )
        operational.dispatch["restart_reconciliation"] = {
            **persisted,
            "next_attempt_at": None,
            "backoff_seconds": 0,
            "evidence_deadline": (
                deadline.isoformat() if deadline is not None else None
            ),
            "last_result": reason,
            "terminalized_at": now,
        }
        plan.status = PlanStatus.VERIFICATION_FAILED
        plan.execution_outcome = "manual_review_required"
        operational.final_outcome = "manual_review_required"
        operational.verification.status = "manual_review_required"
        operational.verification.checked_at = now
        operational.verification.mismatch_fields = list(
            dict.fromkeys(
                [*operational.verification.mismatch_fields, reason]
            )
        )
        plan.failure_information = {
            "error_code": reason,
            "failure_stage": "post_dispatch",
            "provider_dispatch_occurred": True,
            "redispatch_performed": False,
            "fallback": "none",
            "fallback_occurred": False,
        }
        self._record(
            plan,
            f"{plan.operation.value}_reconciliation_terminalized",
            "partial",
            error_code=reason,
            failure_category=reason,
            failure_stage="post_dispatch",
        )
        if task is not None and task.state not in TERMINAL_TASK_STATES:
            task = self._load_task(task.task_id)
            self._manual_review_task(task, reason, self._load(plan.plan_id))
        counters = self._restart_reconciliation_counters
        counters["last_result"] = reason
        counters["manual_review_terminalization_count"] += 1
        if reason == RESTART_VERIFICATION_WINDOW_EXPIRED:
            counters["expired_record_count"] += 1
        return True

    def _begin_restart_reconciliation_attempt(
        self,
        plan: ChangePlan,
        task: ExecutionTask | None,
        *,
        trigger: str,
        evidence_deadline: str,
    ) -> tuple[dict[str, Any], ExecutionTask | None]:
        prior = self._restart_reconciliation_persisted_state(plan, task)
        attempt_count = int(prior.get("attempt_count", 0)) + 1
        backoff_seconds = RESTART_RECONCILIATION_BACKOFF_SECONDS[
            min(
                attempt_count - 1,
                len(RESTART_RECONCILIATION_BACKOFF_SECONDS) - 1,
            )
        ]
        now = self.now()
        deadline = parse_task_timestamp(evidence_deadline)
        next_attempt = min(
            now + timedelta(seconds=backoff_seconds), deadline
        )
        state = {
            "attempt_count": attempt_count,
            "last_attempt_at": now.isoformat(),
            "next_attempt_at": next_attempt.isoformat(),
            "backoff_seconds": backoff_seconds,
            "evidence_deadline": evidence_deadline,
            "last_result": "probe_started",
            "trigger": trigger,
        }
        operational = plan.operational
        assert operational is not None
        operational.dispatch["restart_reconciliation"] = dict(state)
        self._record(
            plan,
            f"{plan.operation.value}_{trigger}_reconciliation_started",
            "success",
        )
        if task is not None:
            task = self._load_task(task.task_id)
            self._record_task_event(
                task,
                "restart_reconciliation_attempted",
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "restart_reconciliation": dict(state),
                    }
                },
            )
        return state, task

    def _complete_restart_reconciliation_attempt(
        self,
        plan: ChangePlan,
        task: ExecutionTask | None,
        state: dict[str, Any],
        *,
        result: str,
        terminal: bool = False,
    ) -> ExecutionTask | None:
        state = {
            **state,
            "last_result": result,
            "next_attempt_at": (
                None if terminal else state.get("next_attempt_at")
            ),
            "backoff_seconds": (
                0 if terminal else state.get("backoff_seconds", 0)
            ),
        }
        operational = plan.operational
        assert operational is not None
        operational.dispatch["restart_reconciliation"] = dict(state)
        self._record(
            plan,
            f"{plan.operation.value}_reconciliation_{result}",
            "success" if terminal else "partial",
            error_code=(
                None
                if terminal
                else ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
            ),
        )
        if task is not None and task.state not in TERMINAL_TASK_STATES:
            task = self._load_task(task.task_id)
            self._record_task_event(
                task,
                "restart_reconciliation_result_recorded",
                changes={
                    "verification_summary": {
                        **task.verification_summary,
                        "restart_reconciliation": dict(state),
                    }
                },
                result_status=("success" if terminal else "partial"),
                error_code=(
                    None
                    if terminal
                    else ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                ),
            )
        self._restart_reconciliation_counters["last_result"] = result
        return task

    def run_retention_cleanup(self) -> int:
        """HAMCP-879: remove ended plans and tasks past their retention time.

        Not in the constructor: a start that later meets a damaged record
        turns governed changes off, and must not have removed anything then.
        The start calls this once, as the last step of a start that ended well.

        HAMCP-878: what a lock, a hold, an unfinished step or an owed audit
        entry still names stays. Only F3 can say that, from the task it reads:
        a plan goes only while its task's file is still that one, and a task
        goes only when its plan is gone, with no copy left in quarantine.
        """

        now, tasks = self.now(), self.task_repository
        plans, ended_tasks = self.repository.aged(now), tasks.aged(now)
        files = ended_tasks | {
            plan_id: ended_tasks.get(plan_id) or tasks.files_of_plan(plan_id)
            for plan_id in plans
        }
        if not files:
            return 0
        keep = (
            None if self.f3_runtime is None
            else self.f3_runtime.plans_still_needed(files)
        )
        if keep is None:
            log_event(
                self.logger,
                logging.WARNING,
                "governance_retention_skipped",
                "Aged records were kept: a list that says what still needs "
                "them cannot be read.",
                context={"aged_plans": len(files)},
            )
            return 0
        try:
            removed = self.repository.cleanup(
                keep=keep,
                aged=plans,
                unchanged=lambda plan_id: files[plan_id] is not None
                and tasks.files_of_plan(plan_id) == files[plan_id],
            )
        finally:
            # Health and the plan list name plans from these two; the store's
            # own counters already make the health totals count again.
            self._projection_failure_index = self._still_stored(
                self._projection_failure_index)
            self._historical_policy_projection_index = self._still_stored(
                self._historical_policy_projection_index)
        stored = frozenset(self._still_stored(ended_tasks))
        # A plan in quarantine is not gone: a later start may put it back.
        copies = self.repository.quarantine_listing()
        if copies is None:
            return removed
        aside = {name.split("/")[-1].split(".")[0] for name in copies}
        return removed + tasks.cleanup(
            keep=keep | stored | aside, aged=ended_tasks)

    def _still_stored(self, index: dict[str, Any]) -> dict[str, Any]:
        return {
            plan_id: value for plan_id, value in index.items()
            if self.repository.stored_record_size(plan_id) is not None
        }

    async def reconcile_execution_tasks(
        self,
        *,
        trigger: str = "periodic",
        max_tasks: int = MAX_OPERATIONAL_RECONCILIATIONS_PER_PASS,
    ) -> dict[str, Any]:
        """Rehydrate task authority without invoking any provider action."""

        if trigger not in {"startup", "periodic", "manual"}:
            raise ValueError("unsupported execution-task trigger")
        started = time.monotonic()
        plan_metrics = self.repository.navigation_metrics()
        task_metrics = self.task_repository.navigation_metrics()
        self._task_reconciliation_runs += 1
        try:
            tasks = self.task_repository.list_nonterminal()
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        checked = completed = pending = manual_review = failed = 0
        for task in tasks:
            if checked >= max(1, min(int(max_tasks), 100)):
                break
            if task.state in TERMINAL_TASK_STATES:
                continue
            checked += 1
            plan_lock = self._plan_locks.setdefault(
                task.plan_id, asyncio.Lock()
            )
            if plan_lock.locked():
                pending += 1
                continue
            async with plan_lock:
                task = self._load_task(task.task_id)
                if not self._task_is_dispatched(
                    task
                ) and self._f3_owns_post_dispatch_reconciliation(task):
                    # HAMCP-797: F3 publishes this task's stored intent. Without
                    # it, "not dispatched" here is not proof that nothing was sent.
                    pending += 1
                    continue
                try:
                    plan = self._load(task.plan_id)
                except GovernanceError as exc:
                    if exc.code in {
                        ErrorCode.CHANGE_PLAN_NOT_FOUND,
                        ErrorCode.POLICY_SNAPSHOT_MISMATCH,
                        ErrorCode.APPROVAL_AUTHORITY_MISMATCH,
                        ErrorCode.APPROVAL_PRINCIPAL_MISMATCH,
                        ErrorCode.APPROVAL_SEQUENCE_FAILURE,
                    }:
                        # A missing immutable authority can never be recovered
                        # by creating or dispatching something new. Invalid F2
                        # authority is likewise terminal for this task owner.
                        dispatched = self._task_is_dispatched(task)
                        self._manual_review_task(
                            task,
                            (
                                "immutable_plan_unavailable"
                                if exc.code
                                == ErrorCode.CHANGE_PLAN_NOT_FOUND
                                else "immutable_plan_authority_invalid"
                            ),
                            None,
                        )
                        if dispatched:
                            manual_review += 1
                        else:
                            failed += 1
                        continue
                    raise
                if (
                    task.plan_hash != self.plan_hash(plan)
                    or task.operation != plan.operation.value
                    or task.target != self._task_target(plan)
                ):
                    self._manual_review_task(
                        task, "task_plan_authority_mismatch", plan
                    )
                    manual_review += 1
                    continue
                if plan.status in {
                    PlanStatus.APPLIED,
                    PlanStatus.FAILED,
                    PlanStatus.VERIFICATION_FAILED,
                } and not (
                    plan.status is PlanStatus.APPLIED
                    and task.legacy_projection.get("execution_authority")
                    == F3_EXECUTION_AUTHORITY
                ):
                    self._project_task_after_apply(task, plan)
                    task = self._load_task(task.task_id)
                    if (
                        task.state
                        == ExecutionTaskState.SUCCEEDED_VERIFIED
                    ):
                        completed += 1
                    else:
                        failed += 1
                    continue
                if self._task_deadline_expired(task):
                    if self._restart_reconciliation_candidate(plan):
                        self._terminalize_restart_reconciliation(
                            plan,
                            task,
                            RESTART_VERIFICATION_WINDOW_EXPIRED,
                        )
                    else:
                        self._manual_review_task(
                            task,
                            "maximum_post_dispatch_deadline_exceeded",
                            plan,
                        )
                    manual_review += 1
                    continue
                if plan.status is PlanStatus.APPLIED:
                    # HAMCP-881, HAMCP-886: F3 ends this task by its children.
                    pending += 1
                    continue
                if not self._task_is_dispatched(task):
                    if (
                        task.state
                        in {
                            ExecutionTaskState.CREATED,
                            ExecutionTaskState.PREFLIGHT,
                        }
                        and self._valid_external_approval(plan, "apply")
                    ):
                        pending += 1
                        continue
                    self._project_task_after_apply(
                        task,
                        plan,
                        error_code="pre_dispatch_authority_invalid",
                    )
                    failed += 1
                    continue
                if (
                    plan.contract_version
                    == OPERATIONAL_PLAN_CONTRACT_VERSION
                    and self._eligible_lifecycle_reconciliation(plan)
                ):
                    pending += 1
                    continue
                self._project_task_after_apply(task, plan)
                task = self._load_task(task.task_id)
                if task.state == ExecutionTaskState.SUCCEEDED_VERIFIED:
                    completed += 1
                elif task.state in TERMINAL_TASK_STATES:
                    failed += 1
                elif self._f3_owns_post_dispatch_reconciliation(task):
                    # HAMCP-263: the F3 recovery pass is this task's readback
                    # reconciler and projects its child's truthful terminal
                    # outcome. It stays pending, bounded by the maximum
                    # post-dispatch deadline checked above.
                    pending += 1
                else:
                    self._manual_review_task(
                        task,
                        "dispatched_task_has_no_readback_reconciler",
                        plan,
                    )
                    manual_review += 1
        result = {
            "checked": checked,
            "completed": completed,
            "pending": pending,
            "manual_review_required": manual_review,
            "failed": failed,
            "provider_dispatches": 0,
            "trigger": trigger,
        }
        self._record_hot_path_metrics(
            "execution_task_recovery",
            started=started,
            records_enumerated=len(tasks),
            plans_before=plan_metrics,
            tasks_before=task_metrics,
            recovery_candidates_examined=checked,
        )
        return result

    def _f3_owns_post_dispatch_reconciliation(
        self, task: ExecutionTask
    ) -> bool:
        """HAMCP-263: whether F3 recovery reconciles this dispatched task."""

        runtime = self.f3_runtime
        if (
            runtime is None
            or task.legacy_projection.get("execution_authority")
            != F3_EXECUTION_AUTHORITY
        ):
            return False
        try:
            return runtime.owns_post_intent_reconciliation(task.task_id) is True
        except Exception:
            # Unreadable child state is surfaced by F3 health. The task waits
            # until the record is readable again; an unpublished task has no
            # maximum post-dispatch deadline that could end the wait.
            return True

    async def reconcile_operational_plans(
        self,
        *,
        trigger: str = "periodic",
        max_plans: int = MAX_OPERATIONAL_RECONCILIATIONS_PER_PASS,
        time_budget_seconds: float = (
            OPERATIONAL_RECONCILIATION_TIME_BUDGET_SECONDS
        ),
    ) -> dict[str, Any]:
        """Boundedly resume eligible readback-only work without redispatch."""

        if trigger not in {"startup", "periodic", "manual"}:
            raise ValueError("unsupported operational reconciliation trigger")
        max_plans = max(1, min(int(max_plans), 100))
        time_budget_seconds = max(
            0.01, min(float(time_budget_seconds), 60.0)
        )
        started = time.monotonic()
        plan_metrics = self.repository.navigation_metrics()
        task_metrics = self.task_repository.navigation_metrics()
        selected = checked = completed = pending = failed = 0
        bounded = False
        candidate_ids = self.repository.recovery_candidate_ids()
        candidates, _failures = self._resolved_plan_ids(
            candidate_ids
        )
        for candidate in candidates:
            restart_candidate = self._restart_reconciliation_candidate(
                candidate
            )
            if not restart_candidate and not (
                self._eligible_lifecycle_reconciliation(candidate)
            ):
                continue
            plan_lock = self._plan_locks.setdefault(
                candidate.plan_id, asyncio.Lock()
            )
            if plan_lock.locked():
                if restart_candidate:
                    self._restart_reconciliation_counters[
                        "single_flight_collision_count"
                    ] += 1
                    self._restart_reconciliation_counters[
                        "expensive_probes_avoided"
                    ] += 1
                pending += 1
                continue
            async with plan_lock:
                plan = self._load(candidate.plan_id)
                restart_candidate = (
                    self._restart_reconciliation_candidate(plan)
                )
                if not restart_candidate and not (
                    self._eligible_lifecycle_reconciliation(plan)
                ):
                    continue
                try:
                    task = self.task_repository.get_for_plan(plan.plan_id)
                except ExecutionTaskStorageError as exc:
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    ) from exc
                if (
                    task is not None
                    and task.legacy_projection.get("execution_authority")
                    == F3_EXECUTION_AUTHORITY
                ):
                    # HAMCP-797: an F3 task decides its own plan.
                    pending += 1
                    continue
                if restart_candidate:
                    gate = self._restart_reconciliation_gate(plan, task)
                    if not gate.get("eligible"):
                        counters = self._restart_reconciliation_counters
                        counters["cheap_gate_rejection_count"] += 1
                        counters["expensive_probes_avoided"] += 1
                        terminal_reason = gate.get("terminal_reason")
                        if isinstance(terminal_reason, str):
                            self._terminalize_restart_reconciliation(
                                plan, task, terminal_reason
                            )
                            failed += 1
                        else:
                            pending += 1
                        continue
                elif task is not None:
                    if task.state in TERMINAL_TASK_STATES:
                        continue
                    if not self._task_is_dispatched(task):
                        self._manual_review_task(
                            task,
                            "plan_dispatch_without_task_dispatch_event",
                            plan,
                        )
                        failed += 1
                        continue
                if (
                    selected >= max_plans
                    or time.monotonic() - started >= time_budget_seconds
                ):
                    bounded = True
                    break
                selected += 1
                reconciliation_key = (
                    task.task_id if task is not None else plan.plan_id
                )
                if (
                    restart_candidate
                    and reconciliation_key
                    in self._restart_reconciliation_inflight
                ):
                    self._restart_reconciliation_counters[
                        "single_flight_collision_count"
                    ] += 1
                    self._restart_reconciliation_counters[
                        "expensive_probes_avoided"
                    ] += 1
                    pending += 1
                    continue
                if task is not None:
                    self._active_task_ids_by_plan[
                        plan.plan_id
                    ] = task.task_id
                target_lock = self._target_locks.setdefault(
                    _lifecycle_lock_key(plan), asyncio.Lock()
                )
                if target_lock.locked():
                    self._active_task_ids_by_plan.pop(
                        plan.plan_id, None
                    )
                    if restart_candidate:
                        self._restart_reconciliation_counters[
                            "single_flight_collision_count"
                        ] += 1
                        self._restart_reconciliation_counters[
                            "expensive_probes_avoided"
                        ] += 1
                    pending += 1
                    continue
                checked += 1
                async with target_lock:
                    if plan.status == PlanStatus.APPLYING:
                        plan.status = PlanStatus.VERIFICATION_REQUIRED
                        plan.execution_outcome = "verification_pending"
                        plan.operational.final_outcome = (
                            "verification_pending"
                        )
                        plan.operational.verification.status = (
                            "verification_pending"
                        )
                    remaining = (
                        time_budget_seconds
                        - (time.monotonic() - started)
                    )
                    if remaining <= 0:
                        pending += 1
                        bounded = True
                        break
                    attempt_state: dict[str, Any] | None = None
                    if restart_candidate:
                        gate = self._restart_reconciliation_gate(plan, task)
                        if not gate.get("eligible"):
                            self._restart_reconciliation_counters[
                                "cheap_gate_rejection_count"
                            ] += 1
                            self._restart_reconciliation_counters[
                                "expensive_probes_avoided"
                            ] += 1
                            terminal_reason = gate.get("terminal_reason")
                            if isinstance(terminal_reason, str):
                                self._terminalize_restart_reconciliation(
                                    plan, task, terminal_reason
                                )
                                failed += 1
                            else:
                                pending += 1
                            self._active_task_ids_by_plan.pop(
                                plan.plan_id, None
                            )
                            continue
                        evidence_deadline = str(
                            gate["evidence_deadline"]
                        )
                        deadline_remaining = (
                            parse_task_timestamp(evidence_deadline)
                            - self.now()
                        ).total_seconds()
                        if deadline_remaining <= 0:
                            self._terminalize_restart_reconciliation(
                                plan,
                                task,
                                RESTART_VERIFICATION_WINDOW_EXPIRED,
                            )
                            self._restart_reconciliation_counters[
                                "expensive_probes_avoided"
                            ] += 1
                            failed += 1
                            self._active_task_ids_by_plan.pop(
                                plan.plan_id, None
                            )
                            continue
                        attempt_state, task = (
                            self._begin_restart_reconciliation_attempt(
                                plan,
                                task,
                                trigger=trigger,
                                evidence_deadline=evidence_deadline,
                            )
                        )
                        self._restart_reconciliation_inflight.add(
                            reconciliation_key
                        )
                        self._restart_reconciliation_active = {
                            "active": True,
                            "plan_id": plan.plan_id,
                            "task_id": (
                                task.task_id if task is not None else None
                            ),
                            "task_state": (
                                task.state.value if task is not None else None
                            ),
                            "operation": plan.operation.value,
                            "attempt_count": attempt_state["attempt_count"],
                            "last_attempt_at": attempt_state[
                                "last_attempt_at"
                            ],
                            "next_attempt_at": attempt_state[
                                "next_attempt_at"
                            ],
                            "backoff_seconds": attempt_state[
                                "backoff_seconds"
                            ],
                            "evidence_deadline": evidence_deadline,
                        }
                        self._restart_reconciliation_counters[
                            "expensive_probe_count"
                        ] += 1
                        remaining = min(
                            remaining,
                            deadline_remaining,
                            RESTART_RECONCILIATION_PROBE_TIMEOUT_SECONDS,
                        )
                    else:
                        self._record(
                            plan,
                            (
                                f"{plan.operation.value}_{trigger}_"
                                "reconciliation_started"
                            ),
                            "success",
                        )
                    self._active_lifecycle_reconciliations += 1
                    try:
                        result = await asyncio.wait_for(
                            self._resume_lifecycle_verification(plan),
                            timeout=remaining,
                        )
                    except TimeoutError:
                        pending += 1
                        bounded = True
                        if restart_candidate and attempt_state is not None:
                            plan = self._load(plan.plan_id)
                            task = self._complete_restart_reconciliation_attempt(
                                plan,
                                task,
                                attempt_state,
                                result="timeout",
                            )
                        else:
                            self._record(
                                plan,
                                (
                                    f"{plan.operation.value}_{trigger}_"
                                    "reconciliation_deferred"
                                ),
                                "partial",
                                error_code=(
                                    ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                                ),
                            )
                        if task is not None:
                            task = self._load_task(task.task_id)
                            self._project_task_after_apply(
                                task,
                                self._load(plan.plan_id),
                                error_code=(
                                    ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                                ),
                            )
                        continue
                    except GovernanceError as exc:
                        failed += 1
                        if restart_candidate and attempt_state is not None:
                            self._restart_reconciliation_counters[
                                "failure_count"
                            ] += 1
                            plan = self._load(plan.plan_id)
                            task = self._complete_restart_reconciliation_attempt(
                                plan,
                                task,
                                attempt_state,
                                result="failed",
                                terminal=plan.status
                                in {
                                    PlanStatus.APPLIED,
                                    PlanStatus.FAILED,
                                    PlanStatus.VERIFICATION_FAILED,
                                },
                            )
                        if task is not None:
                            task = self._load_task(task.task_id)
                            self._project_task_after_apply(
                                task,
                                self._load(plan.plan_id),
                                error_code=exc.code.value,
                            )
                        continue
                    except Exception as exc:
                        failed += 1
                        if restart_candidate:
                            self._restart_reconciliation_counters[
                                "failure_count"
                            ] += 1
                        log_event(
                            self.logger,
                            logging.WARNING,
                            "operational_reconciliation_plan_failed",
                            (
                                "Operational readback reconciliation will "
                                "retry without redispatch."
                            ),
                            context={
                                "operation": plan.operation.value,
                                "trigger": trigger,
                                "error_type": type(exc).__name__,
                            },
                        )
                        if restart_candidate and attempt_state is not None:
                            try:
                                plan = self._load(plan.plan_id)
                                task = (
                                    self._complete_restart_reconciliation_attempt(
                                        plan,
                                        task,
                                        attempt_state,
                                        result="failed",
                                    )
                                )
                            except Exception:
                                pass
                        else:
                            try:
                                self._record(
                                    plan,
                                    (
                                        f"{plan.operation.value}_{trigger}_"
                                        "reconciliation_deferred"
                                    ),
                                    "partial",
                                    error_code=(
                                        ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                                    ),
                                )
                            except Exception:
                                pass
                        if task is not None:
                            task = self._load_task(task.task_id)
                            self._project_task_after_apply(
                                task,
                                self._load(plan.plan_id),
                                error_code=(
                                    ErrorCode.OPERATIONAL_VERIFICATION_PENDING.value
                                ),
                            )
                        continue
                    finally:
                        self._active_lifecycle_reconciliations -= 1
                        self._active_task_ids_by_plan.pop(
                            plan.plan_id, None
                        )
                        if restart_candidate:
                            self._restart_reconciliation_inflight.discard(
                                reconciliation_key
                            )
                            self._restart_reconciliation_active = {
                                "active": False,
                                "plan_id": None,
                                "task_id": None,
                                "task_state": None,
                                "operation": None,
                                "attempt_count": 0,
                                "last_attempt_at": None,
                                "next_attempt_at": None,
                                "backoff_seconds": 0,
                                "evidence_deadline": None,
                            }
                    if restart_candidate and attempt_state is not None:
                        plan = self._load(plan.plan_id)
                        task = self._complete_restart_reconciliation_attempt(
                            plan,
                            task,
                            attempt_state,
                            result=(
                                "verified"
                                if result.get("status") == "applied"
                                else "pending"
                            ),
                            terminal=result.get("status") == "applied",
                        )
                    if task is not None:
                        task = self._load_task(task.task_id)
                        self._project_task_after_apply(
                            task, self._load(plan.plan_id)
                        )
            if result.get("status") == "applied":
                completed += 1
            else:
                pending += 1
        result_summary = {
            "checked": checked,
            "completed": completed,
            "pending": pending,
            "failed": failed,
            "bounded": bounded,
            "provider_dispatches": 0,
        }
        self._record_hot_path_metrics(
            "operational_plan_recovery",
            started=started,
            records_enumerated=len(candidate_ids),
            plans_before=plan_metrics,
            tasks_before=task_metrics,
            recovery_candidates_examined=selected,
        )
        return result_summary

    def _lifecycle_preflight_matches(
        self,
        plan: ChangePlan,
        fresh_provider: dict[str, Any],
        fresh_baseline: dict[str, Any],
    ) -> bool:
        operational = plan.operational
        if operational is None:
            return False
        planned_provider = operational.provider_capability_evidence
        provider_match = all(
            fresh_provider.get(field) == planned_provider.get(field)
            for field in (
                "provider",
                "server_name",
                "server_version",
                "protocol_version",
                "compatibility_entry_id",
                "catalog_fingerprint",
                "tool_contract_fingerprints",
                "argument_constraints",
            )
        )
        if not provider_match:
            return False
        if plan.operation in (
            ChangeOperation.RESTART_ADDON,
            ChangeOperation.RESTART_SELF_ADDON,
            ChangeOperation.START_ADDON,
            ChangeOperation.STOP_ADDON,
            ChangeOperation.UPDATE_ADDON,
            ChangeOperation.SET_ADDON_OPTIONS,
        ):
            planned_addon = operational.baseline.get("addon")
            fresh_addon = fresh_baseline.get("addon")
            identity_matches = isinstance(
                planned_addon, dict
            ) and isinstance(
                fresh_addon, dict
            ) and all(
                planned_addon.get(field) == fresh_addon.get(field)
                for field in ("slug", "name", "version")
            )
            if not identity_matches:
                return False
            # HAMCP-809: a start or stop binds the add-on's planned state and
            # the state it expects to reach; any state change is stale.
            if plan.operation in ADDON_STATE_OPERATIONS and (
                planned_addon.get("state") != fresh_addon.get("state")
                or operational.baseline.get("expected_state")
                != fresh_baseline.get("expected_state")
                or operational.baseline.get("expected_state") is None
            ):
                return False
            # HAMCP-809 (A2 d): an update binds the planned installed and
            # latest versions and their relation; any change is stale.
            if plan.operation == ChangeOperation.UPDATE_ADDON and any(
                operational.baseline.get(field) is None
                or operational.baseline.get(field)
                != fresh_baseline.get(field)
                for field in ADDON_UPDATE_ACKNOWLEDGEMENT_FIELDS
            ):
                return False
            # HAMCP-809 (A1 O4): an options write binds the exact options,
            # schema and version it planned; any change is stale.
            if (
                plan.operation == ChangeOperation.SET_ADDON_OPTIONS
                and not options_state_matches(
                    operational.baseline.get("options"),
                    fresh_baseline.get("options"),
                )
            ):
                return False
            planned_class = operational.baseline.get("target_class")
            if planned_class != fresh_baseline.get("target_class"):
                return False
            planned_target_identity = operational.baseline.get(
                "target_identity"
            )
            fresh_target_identity = fresh_baseline.get("target_identity")
            if isinstance(planned_target_identity, dict) and (
                not isinstance(fresh_target_identity, dict)
                or any(
                    planned_target_identity.get(field)
                    != fresh_target_identity.get(field)
                    for field in (
                        "requested_slug",
                        "resolved_slug",
                        "resolved_name",
                        "resolved_version",
                        "resolved_repository",
                        "identity_source",
                        "authoritative_self_match",
                        "authoritative_upstream_match",
                        "target_class",
                    )
                )
            ):
                return False
            planned_upstream_identity = operational.baseline.get(
                "upstream_addon_identity"
            )
            fresh_upstream_identity = fresh_baseline.get(
                "upstream_addon_identity"
            )
            if isinstance(planned_upstream_identity, dict) and (
                not isinstance(fresh_upstream_identity, dict)
                or planned_upstream_identity != fresh_upstream_identity
            ):
                return False
            if planned_class == "engineering_addon":
                planned_runtime = operational.baseline.get("runtime")
                fresh_runtime = fresh_baseline.get("runtime")
                return isinstance(planned_runtime, dict) and isinstance(
                    fresh_runtime, dict
                ) and all(
                    planned_runtime.get(field)
                    == fresh_runtime.get(field)
                    for field in (
                        "server_version",
                        "build_sha",
                        "registered_tool_count",
                        "engineering_tool_count",
                        "delegated_tool_count",
                    )
                )
            if planned_class == "upstream_ha_mcp_addon":
                planned_runtime = operational.baseline.get("runtime")
                fresh_runtime = fresh_baseline.get("runtime")
                return isinstance(planned_runtime, dict) and isinstance(
                    fresh_runtime, dict
                ) and all(
                    planned_runtime.get(field)
                    == fresh_runtime.get(field)
                    for field in (
                        "upstream_version",
                        "upstream_protocol",
                        "upstream_catalog_fingerprint",
                        "upstream_admission_status",
                    )
                )
            return planned_class == "other_addon"
        if (
            plan.operation
            == ChangeOperation.RESTART_HOME_ASSISTANT
        ):
            planned_ha = operational.baseline.get("home_assistant")
            fresh_ha = fresh_baseline.get("home_assistant")
            planned_runtime = operational.baseline.get("runtime")
            fresh_runtime = fresh_baseline.get("runtime")
            return (
                isinstance(planned_ha, dict)
                and isinstance(fresh_ha, dict)
                and all(
                    planned_ha.get(field) == fresh_ha.get(field)
                    for field in ("location_name", "version")
                )
                and isinstance(planned_runtime, dict)
                and isinstance(fresh_runtime, dict)
                and all(
                    planned_runtime.get(field)
                    == fresh_runtime.get(field)
                    for field in (
                        "server_version",
                        "build_sha",
                        "registered_tool_count",
                        "upstream_version",
                    )
                )
            )
        return bool(fresh_baseline.get("service_available"))

    async def _apply_operational_backup(
        self, plan: ChangePlan, expected_plan_hash: str
    ) -> dict[str, Any]:
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.EXPIRED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
        self._require_current_normalization(plan)
        operational = plan.operational
        if operational is None or self.operational_gateway is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        calculated = self.plan_hash(plan)
        if not expected_plan_hash or expected_plan_hash != calculated:
            self._reject_apply(
                plan,
                ErrorCode.APPROVAL_HASH_MISMATCH,
                details={
                    "hash_validation": {
                        "performed": bool(expected_plan_hash),
                        "result": (
                            "mismatch"
                            if expected_plan_hash
                            else "not_supplied"
                        ),
                    }
                },
            )
        if plan.status == PlanStatus.APPLIED:
            return {
                "status": "already_applied",
                "provider_dispatch_occurred": True,
                "redispatch_performed": False,
                "plan": self._public(plan, include_configs=False),
            }
        if (
            plan.status == PlanStatus.APPLYING
            and operational.dispatch.get("attempt_count") == 1
        ):
            plan.status = PlanStatus.VERIFICATION_REQUIRED
            plan.execution_outcome = "indeterminate"
            operational.final_outcome = "verification_required"
            operational.verification.status = "verification_required"
            operational.verification.evidence = {
                "reason": "resumed_after_incomplete_apply",
                "redispatch_performed": False,
            }
            self._record(
                plan,
                "operational_backup_dispatch_indeterminate",
                "partial",
                error_code=(
                    ErrorCode.BACKUP_DISPATCH_INDETERMINATE.value
                ),
            )
            return await self._resume_operational_verification(plan)
        if plan.status == PlanStatus.VERIFICATION_REQUIRED:
            return await self._resume_operational_verification(plan)
        if plan.status in {
            PlanStatus.FAILED,
            PlanStatus.VERIFICATION_FAILED,
        } or plan.approval.state == ApprovalState.CONSUMED:
            raise GovernanceError(ErrorCode.DUPLICATE_APPLY_ATTEMPT)
        if plan.status == PlanStatus.REJECTED or plan.approval.state == ApprovalState.REJECTED:
            self._reject_apply(plan, ErrorCode.CHANGE_PLAN_REJECTED)
        self._require_dispatch_approval(plan)
        if plan.approval.bound_plan_hash != calculated:
            self._reject_apply(plan, ErrorCode.APPROVAL_HASH_MISMATCH)

        target_lock = self._target_locks.setdefault(
            ("operational_backup", "global"), asyncio.Lock()
        )
        if target_lock.locked():
            self._reject_apply(plan, ErrorCode.CHANGE_IN_PROGRESS)
        async with target_lock:
            try:
                fresh = await self.operational_gateway.planning_evidence()
            except OperationalGatewayError as exc:
                self._record(
                    plan,
                    "operational_backup_preflight_failed",
                    "failure",
                    error_code=self._operational_error_code(
                        exc.category, dispatched=False
                    ).value,
                )
                raise GovernanceError(
                    self._operational_error_code(
                        exc.category, dispatched=False
                    )
                ) from None
            planned_provider = operational.provider_capability_evidence
            observed_provider = fresh.get("provider")
            observed_baseline = fresh.get("baseline")
            if (
                not isinstance(observed_provider, dict)
                or not isinstance(observed_baseline, dict)
                or any(
                    observed_provider.get(field)
                    != planned_provider.get(field)
                    for field in (
                        "provider",
                        "server_name",
                        "server_version",
                        "protocol_version",
                        "compatibility_entry_id",
                        "catalog_fingerprint",
                        "tool_contract_fingerprint",
                    )
                )
                or observed_baseline.get("backup_ids")
                != operational.baseline.get("backup_ids")
                or observed_baseline.get("operation_state") != "idle"
            ):
                self._record(
                    plan,
                    "operational_backup_preflight_failed",
                    "failure",
                    error_code=ErrorCode.STALE_TARGET_STATE.value,
                )
                raise GovernanceError(ErrorCode.STALE_TARGET_STATE)

            async def before_dispatch() -> None:
                self._require_policy_snapshot(plan)
                self._require_dispatch_approval(plan)
                if operational.dispatch.get("attempt_count") not in {0, None}:
                    raise GovernanceError(
                        ErrorCode.DUPLICATE_APPLY_ATTEMPT
                    )
                self._consume_approval_bundle(plan)
                plan.status = PlanStatus.APPLYING
                plan.execution_outcome = "dispatching"
                plan.apply_request_id = current_request_id()
                operational.dispatch.update(
                    {
                        "attempt_count": 1,
                        "dispatched": True,
                        "request_id": plan.apply_request_id,
                        "attempted_at": self._timestamp(),
                    }
                )
                self._record(
                    plan,
                    "operational_backup_dispatch_recorded",
                    "success",
                )

            try:
                dispatch = await self.operational_gateway.create_full_backup(
                    operational.requested_name,
                    before_dispatch=before_dispatch,
                )
                operational.dispatch.update(
                    {
                        "provider_operation_id": dispatch.operation_id,
                        "backup_id": dispatch.backup_id,
                        "provider_response_received": True,
                        "provider_response_at": self._timestamp(),
                    }
                )
                self._record(
                    plan,
                    "operational_backup_provider_completed",
                    "success",
                )
            except OperationalGatewayError as exc:
                if not exc.dispatched:
                    code = self._operational_error_code(
                        exc.category, dispatched=False
                    )
                    failure_details = {
                        "failure_category": exc.category,
                        "failure_stage": "pre_dispatch",
                        "provider_dispatch_occurred": False,
                        "backup_creation_attempted": False,
                        "fallback": "none",
                        "fallback_occurred": False,
                        "required_action": (
                            "refresh_provider_evidence_and_replan"
                        ),
                    }
                    plan.failure_information = {
                        "error_code": code.value,
                        **failure_details,
                    }
                    self._record(
                        plan,
                        "operational_backup_dispatch_rejected",
                        "failure",
                        error_code=code.value,
                        failure_category=exc.category,
                        failure_stage="pre_dispatch",
                    )
                    raise GovernanceError(
                        code, details=failure_details
                    ) from None
                if exc.category in {
                    "permission_failure",
                    "operation_rejected",
                    "backup_rejected",
                    "backup_failed",
                }:
                    code = self._operational_error_code(
                        exc.category, dispatched=True
                    )
                    operational.final_outcome = "provider_rejected"
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = "failed"
                    operational.dispatch["provider_response_received"] = True
                    operational.dispatch["failure_category"] = exc.category
                    plan.failure_information = {
                        "error_code": code.value,
                        "failure_category": exc.category,
                        "provider_dispatch_occurred": True,
                        "redispatch_performed": False,
                    }
                    self._record(
                        plan,
                        "operational_backup_provider_failed",
                        "failure",
                        error_code=code.value,
                    )
                    raise GovernanceError(code) from None
                operational.final_outcome = "verification_required"
                plan.status = PlanStatus.VERIFICATION_REQUIRED
                plan.execution_outcome = "indeterminate"
                operational.dispatch["provider_response_received"] = False
                operational.dispatch["failure_category"] = exc.category
                self._record(
                    plan,
                    "operational_backup_dispatch_indeterminate",
                    "partial",
                    error_code=ErrorCode.BACKUP_DISPATCH_INDETERMINATE.value,
                )
                return await self._resume_operational_verification(
                    plan, initial_error=exc.category
                )
            return await self._resume_operational_verification(plan)

    async def _resume_operational_verification(
        self,
        plan: ChangePlan,
        *,
        initial_error: str | None = None,
    ) -> dict[str, Any]:
        operational = plan.operational
        if operational is None or self.operational_gateway is None:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        if operational.dispatch.get("attempt_count") != 1:
            raise GovernanceError(ErrorCode.INTERNAL_INVARIANT_VIOLATION)
        verification = operational.verification
        verification.attempt_count += 1
        verification.checked_at = self._timestamp()
        self._record(
            plan,
            "operational_backup_verification_started",
            "success",
        )
        try:
            result = await self.operational_gateway.verify_full_backup(
                requested_name=operational.requested_name,
                baseline_ids=list(
                    operational.baseline.get("backup_ids") or []
                ),
                apply_started_at=str(
                    operational.dispatch.get("attempted_at") or plan.updated_at
                ),
                backup_id=operational.dispatch.get("backup_id"),
                operation_id=operational.dispatch.get(
                    "provider_operation_id"
                ),
            )
        except OperationalGatewayError as exc:
            verification.status = "verification_required"
            verification.inventory_readable = False
            verification.evidence = {
                "failure_category": exc.category,
                "redispatch_performed": False,
            }
            plan.status = PlanStatus.VERIFICATION_REQUIRED
            plan.execution_outcome = "indeterminate"
            operational.final_outcome = "verification_required"
            code = self._operational_error_code(
                exc.category, dispatched=True
            )
            self._record(
                plan,
                "operational_backup_verification_deferred",
                "partial",
                error_code=code.value,
            )
            raise GovernanceError(code) from None

        verification.status = str(result.get("status") or "failed")
        verification.operation_completed = result.get(
            "operation_completed"
        )
        verification.inventory_readable = result.get("inventory_readable")
        verification.archive_integrity_validated = False
        verification.mismatch_fields = [
            str(item)[:160]
            for item in (result.get("mismatch_fields") or [])[:20]
        ]
        verification.evidence = dict(result.get("evidence") or {})
        if verification.status == "verified":
            plan.status = PlanStatus.APPLIED
            plan.applied_at = self._timestamp()
            plan.execution_outcome = "applied_verified"
            operational.final_outcome = "backup_created_and_verified"
            self._record(
                plan,
                "operational_backup_verified",
                "success",
            )
            return {
                "status": "applied",
                "provider_dispatch_occurred": True,
                "redispatch_performed": False,
                "verification": verification.__dict__,
                "rollback_available": False,
                "plan": self._public(plan, include_configs=False),
            }
        if verification.status == "pending":
            plan.status = PlanStatus.VERIFICATION_REQUIRED
            plan.execution_outcome = "indeterminate"
            operational.final_outcome = "verification_required"
            code = (
                ErrorCode.BACKUP_DISPATCH_INDETERMINATE
                if initial_error
                else ErrorCode.BACKUP_VERIFICATION_TIMEOUT
            )
            self._record(
                plan,
                "operational_backup_verification_deferred",
                "partial",
                error_code=code.value,
            )
            raise GovernanceError(code)
        plan.status = PlanStatus.VERIFICATION_FAILED
        plan.execution_outcome = "verification_failed"
        operational.final_outcome = "verification_failed"
        plan.failure_information = {
            "error_code": ErrorCode.BACKUP_VERIFICATION_FAILED.value,
            "mismatch_fields": verification.mismatch_fields,
        }
        self._record(
            plan,
            "operational_backup_verification_failed",
            "failure",
            error_code=ErrorCode.BACKUP_VERIFICATION_FAILED.value,
        )
        raise GovernanceError(ErrorCode.BACKUP_VERIFICATION_FAILED)

    @staticmethod
    def _operational_error_code(
        category: str, *, dispatched: bool
    ) -> ErrorCode:
        if dispatched and category in {
            "indeterminate_dispatch",
            "provider_timeout",
            "provider_unavailable",
        }:
            return ErrorCode.BACKUP_DISPATCH_INDETERMINATE
        if not dispatched and category in {
            "catalog_mismatch",
            "provider_held",
            "reviewed_contract_mismatch",
            "server_identity_mismatch",
            "upstream_version_mismatch",
            "unsupported_protocol_version",
            "required_tool_missing",
            "invalid_response",
            "protocol_error",
            "provider_error",
        }:
            return ErrorCode.BACKUP_PROVIDER_UNAVAILABLE
        return {
            "invalid_request": ErrorCode.INVALID_REQUEST,
            "provider_unavailable": ErrorCode.BACKUP_PROVIDER_UNAVAILABLE,
            "permission_failure": ErrorCode.BACKUP_PERMISSION_FAILURE,
            "backup_rejected": ErrorCode.BACKUP_CREATION_REJECTED,
            "operation_rejected": ErrorCode.BACKUP_CREATION_REJECTED,
            "backup_failed": ErrorCode.BACKUP_CREATION_FAILED,
            "provider_timeout": ErrorCode.BACKUP_OPERATION_TIMEOUT,
            "verification_timeout": ErrorCode.BACKUP_VERIFICATION_TIMEOUT,
            "verification_failed": ErrorCode.BACKUP_VERIFICATION_FAILED,
            "indeterminate_dispatch": ErrorCode.BACKUP_DISPATCH_INDETERMINATE,
            "internal_invariant_violation": (
                ErrorCode.INTERNAL_INVARIANT_VIOLATION
            ),
        }.get(category, ErrorCode.BACKUP_CREATION_FAILED)

    @staticmethod
    def _lifecycle_error_code(
        category: str, *, dispatched: bool
    ) -> ErrorCode:
        if dispatched and category in {
            "indeterminate_dispatch",
            "provider_timeout",
            "provider_unavailable",
        }:
            return ErrorCode.OPERATIONAL_DISPATCH_INDETERMINATE
        if category in {
            "catalog_mismatch",
            "provider_held",
            "reviewed_contract_mismatch",
            "server_identity_mismatch",
            "upstream_version_mismatch",
            "unsupported_protocol_version",
            "required_tool_missing",
            "upstream_addon_identity_unavailable",
            "addon_response_contract_mismatch",
            "unsupported_response_contract_model",
        }:
            return ErrorCode.OPERATIONAL_CONTRACT_MISMATCH
        if category in {
            "configuration_invalid",
            "invalid_request",
            "service_unavailable",
            "self_target_refused",
            "target_state_invalid",
            "backup_unavailable",
            "backup_busy",
            # HAMCP-809 (A1 O3, O9, O14): every options refusal is local or
            # Supervisor's validate answer; none sends an options write.
            "supervisor_validation_failed",
            "options_target_withheld",
            "validate_timeout",
            *ADDON_OPTIONS_REFUSAL_CODES,
        }:
            return ErrorCode.OPERATIONAL_VALIDATION_FAILED
        if category in {
            "stale_baseline",
            "stale_state",
            "target_drift",
            "version_acknowledgement_mismatch",
        }:
            return ErrorCode.STALE_TARGET_STATE
        if category == "resource_not_found":
            return ErrorCode.RESOURCE_NOT_FOUND
        if category == "addon_not_found":
            return ErrorCode.ADDON_NOT_FOUND
        if category == "self_addon_identity_unavailable":
            return ErrorCode.SELF_ADDON_IDENTITY_UNAVAILABLE
        if category == "permission_failure":
            return ErrorCode.AUTHORIZATION_FAILURE
        if category in {
            "provider_unavailable",
            "provider_timeout",
            "invalid_response",
            "protocol_error",
            "provider_error",
        }:
            return ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE
        if category in {"operation_rejected", "operation_failed"}:
            return ErrorCode.OPERATIONAL_ACTION_REJECTED
        if category == "verification_failed":
            return ErrorCode.OPERATIONAL_VERIFICATION_FAILED
        if category == "indeterminate_dispatch":
            return ErrorCode.OPERATIONAL_DISPATCH_INDETERMINATE
        return ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE

    def _configuration_writer_available(
        self, operations: list[ConfigurationOperation]
    ) -> bool:
        if callable(getattr(self.gateway, "read", None)) and callable(
            getattr(self.gateway, "write", None)
        ):
            return True
        return bool(
            callable(getattr(self.gateway, "get", None))
            and callable(getattr(self.gateway, "write", None))
            and all(
                self._resolved_resource_type(
                    operation.resource_type, operation.helper_type
                )
                == "automation"
                for operation in operations
            )
        )

    @staticmethod
    def _operation_receipts(plan: ChangePlan) -> list[dict[str, Any]]:
        return [
            {
                "operation_id": operation.operation_id,
                "order": operation.order,
                "resource_type": operation.resource_type,
                "helper_type": operation.helper_type,
                "action": operation.action,
                "target_id": operation.target_id,
                "execution_status": operation.execution_status.value,
                "execution_receipt": operation.execution_receipt,
                "verification": operation.verification.__dict__,
                "failure_information": operation.failure_information,
            }
            for operation in sorted(plan.operations, key=lambda item: item.order)
        ]

    @staticmethod
    def _verification_receipt_evidence(
        comparison: ResourceVerificationComparison,
    ) -> dict[str, Any]:
        return {
            "raw_approved_fingerprint": (
                comparison.raw_approved_fingerprint
            ),
            "raw_observed_fingerprint": (
                comparison.raw_observed_fingerprint
            ),
            "binding_approved_fingerprint": (
                comparison.binding_approved_fingerprint
            ),
            "binding_observed_fingerprint": (
                comparison.binding_observed_fingerprint
            ),
            "normalized_approved_fingerprint": (
                comparison.normalized_approved_fingerprint
            ),
            "normalized_observed_fingerprint": (
                comparison.normalized_observed_fingerprint
            ),
            "canonicalization_categories": list(
                comparison.canonicalization_categories
            ),
            "mismatch_categories": list(
                comparison.mismatch_categories
            ),
            "verification_normalization_version": (
                comparison.verification_normalization_version
            ),
            "observed_available": comparison.observed_available,
            "semantic_verification_result": (
                "matched"
                if comparison.semantic_match
                else "unavailable"
                if not comparison.observed_available
                else "mismatch"
                if comparison.normalization_valid
                else "invalid"
            ),
        }

    def _reconcile_configuration_task_response_evidence(
        self,
        task: ExecutionTask,
        plan: ChangePlan,
    ) -> None:
        """Recover task response truth from a persisted operation receipt.

        Plan storage is committed before task projection. If task storage is
        briefly unavailable after Home Assistant has responded, the immutable
        operation receipt and its matching plan event may safely restore only
        the missing response flag. This path never creates an attempt, reads
        Home Assistant, or dispatches a provider.
        """

        if plan.contract_version < CONFIGURATION_PLAN_CONTRACT_VERSION:
            response_event = next(
                (
                    event
                    for event in reversed(plan.events)
                    if event.event in AUTOMATION_PROVIDER_RESPONSE_EVENTS
                ),
                None,
            )
            if response_event is None:
                return
            try:
                parse_task_timestamp(response_event.timestamp)
            except (TypeError, ValueError):
                return
            attempts = [dict(item) for item in task.provider_attempts]
            if not attempts or attempts[-1].get("response_received") is True:
                return
            attempts[-1] = {
                **attempts[-1],
                "response_received": True,
                "response_recorded_at": response_event.timestamp,
            }
            self._record_task_event(
                task,
                "provider_response_recorded",
                new_state=(
                    ExecutionTaskState.OBSERVING
                    if task.state == ExecutionTaskState.DISPATCHING
                    else None
                ),
                changes={
                    "provider_attempts": attempts,
                    "verification_summary": {
                        **task.verification_summary,
                        "status": "pending",
                        "provider_response_received": True,
                        "response_evidence_source": (
                            "persisted_automation_provider_event"
                        ),
                    },
                },
            )
            return
        if plan.contract_version != CONFIGURATION_PLAN_CONTRACT_VERSION:
            return
        response_events = {
            event.operation_id
            for event in plan.events
            if event.event
            in {
                "configuration_operation_provider_completed",
                "configuration_operation_provider_failed",
                "configuration_operation_not_dispatched",
            }
            and isinstance(event.operation_id, str)
        }
        operations = {
            operation.operation_id: operation
            for operation in plan.operations
        }
        attempts = [dict(item) for item in task.provider_attempts]
        changed = False
        for index, attempt in enumerate(attempts):
            if attempt.get("response_received") is True:
                continue
            operation_id = attempt.get("operation_id")
            operation = operations.get(operation_id)
            if operation is None or operation_id not in response_events:
                continue
            receipt = operation.execution_receipt
            if (
                not isinstance(receipt, dict)
                or receipt.get("provider_response_received") is not True
            ):
                continue
            recorded_at = receipt.get("provider_response_recorded_at")
            try:
                parse_task_timestamp(recorded_at)
            except (TypeError, ValueError):
                continue
            attempts[index] = {
                **attempt,
                "response_received": True,
                "response_recorded_at": recorded_at,
            }
            changed = True
        if not changed:
            return
        self._record_task_event(
            task,
            "provider_response_recorded",
            new_state=(
                ExecutionTaskState.OBSERVING
                if task.state == ExecutionTaskState.DISPATCHING
                else None
            ),
            changes={
                "provider_attempts": attempts,
                "verification_summary": {
                    **task.verification_summary,
                    "status": "pending",
                    "provider_response_received": bool(
                        attempts
                        and attempts[-1].get("response_received") is True
                    ),
                    "response_evidence_source": (
                        "persisted_configuration_operation"
                    ),
                },
            },
        )

    @staticmethod
    def _configuration_response_projection_mismatch(
        task: ExecutionTask,
        plan: ChangePlan,
    ) -> bool:
        """Detect new affirmative response evidence missing from its task."""

        if (
            task.approval_reference.get("authority_version")
            != APPROVAL_AUTHORITY_VERSION
        ):
            return False
        if plan.contract_version < CONFIGURATION_PLAN_CONTRACT_VERSION:
            has_response = any(
                event.event in AUTOMATION_PROVIDER_RESPONSE_EVENTS
                for event in plan.events
            )
            return bool(
                has_response
                and (
                    not task.provider_attempts
                    or task.provider_attempts[-1].get(
                        "response_received"
                    )
                    is not True
                )
            )
        if plan.contract_version != CONFIGURATION_PLAN_CONTRACT_VERSION:
            return False
        response_operation_ids = {
            operation.operation_id
            for operation in plan.operations
            if isinstance(operation.execution_receipt, dict)
            and operation.execution_receipt.get(
                "provider_response_received"
            )
            is True
        }
        for operation_id in response_operation_ids:
            matching = [
                attempt
                for attempt in task.provider_attempts
                if attempt.get("operation_id") == operation_id
            ]
            if not matching or matching[-1].get(
                "response_received"
            ) is not True:
                return True
        return False

    @staticmethod
    def _configuration_response_was_received(
        error: BaseException,
    ) -> bool:
        return (
            isinstance(error, EngineeringServerError)
            and error.details.get("provider_response_received") is True
        )

    @staticmethod
    def _configuration_task_verification_evidence(
        plan: ChangePlan,
    ) -> dict[str, Any]:
        if plan.contract_version != CONFIGURATION_PLAN_CONTRACT_VERSION:
            return {}
        projected: list[dict[str, Any]] = []
        allowed_receipt_fields = (
            "raw_approved_fingerprint",
            "raw_observed_fingerprint",
            "binding_approved_fingerprint",
            "binding_observed_fingerprint",
            "normalized_approved_fingerprint",
            "normalized_observed_fingerprint",
            "canonicalization_categories",
            "verification_normalization_version",
            "observed_available",
            "semantic_verification_result",
        )
        for operation in sorted(
            plan.operations, key=lambda item: item.order
        )[:MAX_CONFIGURATION_OPERATIONS]:
            receipt = (
                operation.execution_receipt
                if isinstance(operation.execution_receipt, dict)
                else {}
            )
            evidence = {
                key: receipt.get(key) for key in allowed_receipt_fields
            }
            mismatch_categories = receipt.get("mismatch_categories")
            if not isinstance(mismatch_categories, list):
                mismatch_categories = operation.verification.mismatch_fields
            bounded_mismatches = sorted(
                str(item)[:120]
                for item in mismatch_categories[:20]
                if isinstance(item, str) and item
            )
            evidence["mismatch_category"] = (
                bounded_mismatches[0] if bounded_mismatches else None
            )
            evidence["operation_id"] = operation.operation_id
            projected.append(evidence)
        return {"configuration_operations": projected}

    def _mark_unattempted_operations(
        self,
        plan: ChangePlan,
        *,
        after_order: int,
        failed_operation_id: str,
        error_code: ErrorCode = ErrorCode.CONFIGURATION_PARTIAL_FAILURE,
    ) -> None:
        for operation in sorted(plan.operations, key=lambda item: item.order):
            if (
                operation.order <= after_order
                or operation.execution_status != StepExecutionStatus.PENDING
            ):
                continue
            operation.execution_status = (
                StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE
            )
            operation.execution_receipt = {
                "write_attempted": False,
                "reason": "prior_operation_failed",
                "blocked_by_operation_id": failed_operation_id,
            }
            self._record(
                plan,
                "configuration_operation_not_attempted",
                "rejected",
                error_code=error_code.value,
                operation_step=operation,
            )

    @staticmethod
    def _invalidate_dependency_index() -> None:
        from ..dependency import DEPENDENCY_ANALYSIS

        DEPENDENCY_ANALYSIS.invalidate()

    async def _apply_configuration_plan(
        self, plan: ChangePlan, expected_plan_hash: str
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if any(
            operation.action == configuration_delete.ACTION
            for operation in plan.operations
        ):
            # HAMCP-155: a delete is dispatched only by the F3 delete
            # adapter under signed Core admission.  This legacy path never
            # reads, writes or records for one, retained or not.
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={
                    "reason": configuration_delete.PENDING_ADMISSION_REASON,
                    "reason_code": configuration_delete.PENDING_ADMISSION_REASON,
                    "resource_type": "configuration_deletion",
                    "core_capability": configuration_delete.PROFILE,
                    "provider_dispatch_occurred": False,
                },
            )
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.EXPIRED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
        # Preserve the stronger historical prohibition outcome before a
        # retained plan is rejected for using an older normalization contract.
        if (
            plan.policy_decision is not None
            and plan.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
        ):
            self._require_policy_snapshot(plan)
            self._reject_apply(plan, ErrorCode.PROHIBITED_CHANGE)
        self._require_current_normalization(plan)
        calculated = self.plan_hash(plan)
        hash_validation = (
            {"performed": True, "result": "matched"}
            if expected_plan_hash
            else {"performed": False, "reason": "not_supplied"}
        )
        if expected_plan_hash and expected_plan_hash != calculated:
            self._reject_apply(
                plan,
                ErrorCode.APPROVAL_HASH_MISMATCH,
                details={
                    "hash_validation": {
                        "performed": True,
                        "result": "mismatch",
                    }
                },
            )

        if plan.status == PlanStatus.APPLIED:
            for operation in sorted(
                plan.operations, key=lambda item: item.order
            ):
                resource_type = self._resolved_resource_type(
                    operation.resource_type, operation.helper_type
                )
                current = await self._read_configuration_resource(
                    resource_type, operation.target_id
                )
                comparison = compare_resource_verification(
                    resource_type,
                    operation.proposed_config,
                    current,
                )
                if (
                    not resource_identity_matches(
                        resource_type, operation.target_id, current
                    )
                    or not comparison.semantic_match
                ):
                    raise GovernanceError(
                        ErrorCode.APPROVAL_ALREADY_CONSUMED,
                        details={
                            "resource_id": operation.target_id,
                            "operation_id": operation.operation_id,
                        },
                    )
            return {
                "status": "already_applied",
                "execution_outcome": plan.execution_outcome,
                "hash_validation": hash_validation,
                "operations": self._operation_receipts(plan),
                "plan": self._public(plan, include_configs=False),
            }

        if plan.status == PlanStatus.REJECTED or plan.approval.state == ApprovalState.REJECTED:
            self._reject_apply(plan, ErrorCode.CHANGE_PLAN_REJECTED)
        if plan.approval.state == ApprovalState.CONSUMED:
            self._reject_apply(plan, ErrorCode.APPROVAL_ALREADY_CONSUMED)
        self._require_dispatch_approval(plan)
        if plan.approval.bound_plan_hash != calculated:
            self._reject_apply(plan, ErrorCode.APPROVAL_HASH_MISMATCH)
        if not self._configuration_writer_available(plan.operations):
            self._reject_apply(
                plan,
                ErrorCode.CONFIGURATION_APPLY_FAILED,
                details={"reason": "resource_provider_unavailable"},
            )

        lock_keys = sorted(self._plan_target_keys(plan))
        locks = [
            self._target_locks.setdefault(key, asyncio.Lock())
            for key in lock_keys
        ]
        if any(lock.locked() for lock in locks):
            self._reject_apply(plan, ErrorCode.CHANGE_IN_PROGRESS)

        async with AsyncExitStack() as stack:
            for lock in locks:
                await stack.enter_async_context(lock)

            # Re-read every target while all typed target locks are held. Any
            # unavailable or stale target stops before approval consumption and
            # before the first write.
            preflight: dict[str, dict[str, Any] | None] = {}
            try:
                for operation in sorted(
                    plan.operations, key=lambda item: item.order
                ):
                    resource_type = self._resolved_resource_type(
                        operation.resource_type, operation.helper_type
                    )
                    current = await self._read_configuration_resource(
                        resource_type, operation.target_id
                    )
                    if current is not None and not resource_identity_matches(
                        resource_type, operation.target_id, current
                    ):
                        self._reject_apply(
                            plan,
                            ErrorCode.CONFIGURATION_VERIFICATION_FAILED,
                            details={
                                "resource_id": operation.target_id,
                                "operation_id": operation.operation_id,
                                "mismatch_fields": ["resource_identity"],
                            },
                        )
                    if (
                        resource_fingerprint(resource_type, current)
                        != operation.current_state_fingerprint
                    ):
                        self._record(
                            plan,
                            "change_apply_rejected",
                            "rejected",
                            error_code=ErrorCode.STALE_TARGET_STATE.value,
                            operation_step=operation,
                        )
                        raise GovernanceError(
                            ErrorCode.STALE_TARGET_STATE,
                            details={
                                "resource_id": operation.target_id,
                                "operation_id": operation.operation_id,
                            },
                        )
                    preflight[operation.operation_id] = current
                # HAMCP-213 review H5: the called scripts are review evidence
                # too; a changed callee refuses the plan as stale.
                stale_callee = await self._called_scripts_stale(plan.operations)
                if stale_callee is not None:
                    self._record(
                        plan,
                        "change_apply_rejected",
                        "rejected",
                        error_code=ErrorCode.STALE_TARGET_STATE.value,
                    )
                    raise GovernanceError(
                        ErrorCode.STALE_TARGET_STATE, details=stale_callee
                    )
            except GovernanceError:
                raise
            except Exception as exc:
                self._record(
                    plan,
                    "change_apply_rejected",
                    "rejected",
                    error_code=ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                )
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_APPLY_FAILED,
                    details={"reason": "resource_preflight_unavailable"},
                ) from exc

            self._require_policy_snapshot(plan)
            self._require_dispatch_approval(plan)
            self._consume_approval_bundle(plan)
            plan.status = PlanStatus.APPLYING
            plan.execution_outcome = "applying"
            plan.apply_request_id = current_request_id()
            self._record(plan, "external_approval_consumed", "success")
            self._record(plan, "change_apply_started", "success")

            attempted_writes = 0
            successful_writes = 0
            verified_writes = 0
            ambiguous_writes = 0
            for operation in sorted(
                plan.operations, key=lambda item: item.order
            ):
                resource_type = self._resolved_resource_type(
                    operation.resource_type, operation.helper_type
                )
                if any(
                    next(
                        (
                            candidate.execution_status
                            for candidate in plan.operations
                            if candidate.operation_id == dependency
                        ),
                        None,
                    )
                    != StepExecutionStatus.APPLIED_VERIFIED
                    for dependency in operation.depends_on
                ):
                    operation.execution_status = (
                        StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE
                    )
                    operation.execution_receipt = {
                        "write_attempted": False,
                        "reason": "dependency_not_applied",
                    }
                    self._record(
                        plan,
                        "configuration_operation_not_attempted",
                        "rejected",
                        error_code=ErrorCode.CONFIGURATION_PARTIAL_FAILURE.value,
                        operation_step=operation,
                    )
                    continue

                # The target locks coordinate Engineering callers only; Home
                # Assistant and other administrators can still edit a resource
                # after the all-target preflight. Re-read the exact target
                # immediately before this operation can transition to a write.
                # A changed or unavailable target consumes no additional
                # approval and must never be overwritten.
                prewrite_current: dict[str, Any] | None = None
                prewrite_fingerprint: str | None = None
                prewrite_failure_reason: str | None = None
                prewrite_failure_category: str | None = None
                try:
                    prewrite_current = (
                        await self._read_configuration_resource(
                            resource_type, operation.target_id
                        )
                    )
                    if (
                        prewrite_current is not None
                        and not resource_identity_matches(
                            resource_type,
                            operation.target_id,
                            prewrite_current,
                        )
                    ):
                        prewrite_failure_reason = "resource_identity_mismatch"
                    prewrite_fingerprint = resource_fingerprint(
                        resource_type, prewrite_current
                    )
                    if (
                        prewrite_fingerprint
                        != operation.current_state_fingerprint
                        and prewrite_failure_reason is None
                    ):
                        prewrite_failure_reason = "stale_target_state"
                except Exception as exc:
                    prewrite_failure_reason = (
                        "resource_revalidation_unavailable"
                    )
                    prewrite_failure_category = client_error_category(exc)
                if (
                    prewrite_failure_reason is None
                    and await self._called_scripts_stale(
                        plan.operations,
                        only=operation,
                        dispatch_order=operation.order,
                    )
                    is not None
                ):
                    prewrite_failure_reason = "stale_called_script"

                if prewrite_failure_reason is not None:
                    stale_target = prewrite_failure_reason in {
                        "resource_identity_mismatch",
                        "stale_target_state",
                        "stale_called_script",
                    }
                    root_error = (
                        ErrorCode.STALE_TARGET_STATE
                        if stale_target
                        else ErrorCode.CONFIGURATION_APPLY_FAILED
                    )
                    operation.execution_status = StepExecutionStatus.FAILED
                    operation.execution_receipt = {
                        "write_attempted": False,
                        "write_completed": False,
                        "readback_completed": (
                            prewrite_failure_category is None
                        ),
                        "outcome": "not_attempted_prewrite_revalidation_failed",
                        "reason": prewrite_failure_reason,
                        "expected_fingerprint": (
                            operation.current_state_fingerprint
                        ),
                        "observed_fingerprint": prewrite_fingerprint,
                    }
                    operation.failure_information = {
                        "error_code": root_error.value,
                        "reason": prewrite_failure_reason,
                        "failure_category": prewrite_failure_category,
                    }
                    self._record(
                        plan,
                        "configuration_operation_prewrite_revalidation_failed",
                        "rejected",
                        error_code=root_error.value,
                        operation_step=operation,
                    )
                    self._mark_unattempted_operations(
                        plan,
                        after_order=operation.order,
                        failed_operation_id=operation.operation_id,
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = (
                        "partial_failure"
                        if attempted_writes
                        else "not_applied"
                    )
                    configuration_check_details: dict[str, Any] | None = None
                    if attempted_writes:
                        (
                            plan.configuration_check_status,
                            configuration_check_details,
                        ) = await self._config_check_with_details()
                        self._invalidate_dependency_index()
                    else:
                        plan.configuration_check_status = "not_run"
                    outward_error = (
                        ErrorCode.CONFIGURATION_PARTIAL_FAILURE
                        if attempted_writes
                        else root_error
                    )
                    plan.failure_information = {
                        "error_code": outward_error.value,
                        "cause_error_code": root_error.value,
                        "failed_operation_id": operation.operation_id,
                        "failure_reason": prewrite_failure_reason,
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                    }
                    if configuration_check_details is not None:
                        plan.failure_information[
                            "configuration_check"
                        ] = configuration_check_details
                    self._record(
                        plan,
                        "change_apply_failed",
                        "failure",
                        error_code=outward_error.value,
                    )
                    details = {
                        "resource_id": operation.target_id,
                        "operation_id": operation.operation_id,
                        "failure_reason": prewrite_failure_reason,
                        "cause_error_code": root_error.value,
                        "write_attempted": False,
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                        "execution_outcome": plan.execution_outcome,
                        "configuration_check_status": (
                            plan.configuration_check_status
                        ),
                        "operations": self._operation_receipts(plan),
                    }
                    if configuration_check_details is not None:
                        details[
                            "configuration_check"
                        ] = configuration_check_details
                    raise GovernanceError(
                        outward_error,
                        details=details,
                    )

                operation.snapshot = ChangeSnapshot(
                    self._timestamp(),
                    prewrite_current,
                    operation.current_state_fingerprint,
                )
                if (
                    operation.action == "update"
                    and not operation.dry_run_results.get("has_changes")
                ):
                    operation.execution_status = (
                        StepExecutionStatus.APPLIED_VERIFIED
                    )
                    operation.post_apply_fingerprint = (
                        operation.proposed_config_hash
                    )
                    operation.verification = ChangeVerification(
                        status="passed",
                        checked_at=self._timestamp(),
                        desired_fingerprint=operation.proposed_config_hash,
                        actual_fingerprint=operation.proposed_config_hash,
                        config_check_status="deferred",
                        mismatch_fields=[],
                    )
                    operation.execution_receipt = {
                        "write_attempted": False,
                        "write_completed": False,
                        "readback_completed": True,
                        "outcome": "already_desired",
                        "resulting_fingerprint": operation.proposed_config_hash,
                    }
                    self._record(
                        plan,
                        "configuration_operation_verified",
                        "success",
                        operation_step=operation,
                    )
                    continue

                operation.execution_status = StepExecutionStatus.APPLYING
                operation.execution_receipt = {
                    "write_attempted": True,
                    "write_completed": False,
                    "readback_completed": False,
                }
                self._record(
                    plan,
                    "configuration_operation_started",
                    "success",
                    operation_step=operation,
                )
                attempted_writes += 1
                try:
                    await self._write_configuration_resource(
                        operation.action,
                        resource_type,
                        operation.target_id,
                        operation.proposed_config,
                    )
                except ConfigurationMutationNotDispatchedError as exc:
                    attempted_writes = max(0, attempted_writes - 1)
                    reason = exc.details.get("reason")
                    if reason not in {
                        "configuration_write_rejected",
                        "target_already_exists",
                        "target_entity_id_reserved",
                        "helper_create_preflight_unavailable",
                    }:
                        reason = "helper_create_preflight_unavailable"
                    root_error = (
                        ErrorCode.CONFIGURATION_CONFLICT
                        if reason
                        in {
                            "target_already_exists",
                            "target_entity_id_reserved",
                        }
                        else ErrorCode.CONFIGURATION_APPLY_FAILED
                    )
                    operation.execution_status = StepExecutionStatus.FAILED
                    operation.execution_receipt = {
                        "write_attempted": False,
                        "write_completed": False,
                        "readback_completed": False,
                        "write_result": (
                            "provider_rejected"
                            if reason == "configuration_write_rejected"
                            else "not_dispatched"
                        ),
                        "outcome": "not_applied",
                        "reason": reason,
                        "provider_response_received": bool(
                            exc.details.get("provider_response_received")
                            is True
                        ),
                        **carried_provider_reason(exc.details),
                    }
                    operation.failure_information = {
                        "error_code": root_error.value,
                        "reason": reason,
                        "mutation_dispatched": False,
                        "provider_response_received": bool(
                            exc.details.get("provider_response_received")
                            is True
                        ),
                        **carried_provider_reason(exc.details),
                    }
                    self._record(
                        plan,
                        "configuration_operation_not_dispatched",
                        "rejected",
                        error_code=root_error.value,
                        operation_step=operation,
                    )
                    has_prior_mutation = attempted_writes > 0
                    self._mark_unattempted_operations(
                        plan,
                        after_order=operation.order,
                        failed_operation_id=operation.operation_id,
                        error_code=(
                            ErrorCode.CONFIGURATION_PARTIAL_FAILURE
                            if has_prior_mutation
                            else root_error
                        ),
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = (
                        "partial_failure"
                        if has_prior_mutation
                        else "not_applied"
                    )
                    configuration_check_details: dict[str, Any] | None = None
                    if has_prior_mutation:
                        (
                            plan.configuration_check_status,
                            configuration_check_details,
                        ) = await self._config_check_with_details()
                        self._invalidate_dependency_index()
                    else:
                        plan.configuration_check_status = "not_run"
                    outward_error = (
                        ErrorCode.CONFIGURATION_PARTIAL_FAILURE
                        if has_prior_mutation
                        else root_error
                    )
                    plan.failure_information = {
                        "error_code": outward_error.value,
                        "cause_error_code": root_error.value,
                        "failed_operation_id": operation.operation_id,
                        "failure_reason": reason,
                        "provider_response_received": bool(
                            exc.details.get("provider_response_received")
                            is True
                        ),
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                    }
                    if configuration_check_details is not None:
                        plan.failure_information[
                            "configuration_check"
                        ] = configuration_check_details
                    self._record(
                        plan,
                        "change_apply_failed",
                        "failure",
                        error_code=outward_error.value,
                    )
                    details = {
                        "resource_id": operation.target_id,
                        "operation_id": operation.operation_id,
                        "failure_reason": reason,
                        "cause_error_code": root_error.value,
                        "write_attempted": False,
                        "write_completed": False,
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                        "execution_outcome": plan.execution_outcome,
                        "configuration_check_status": (
                            plan.configuration_check_status
                        ),
                        "operations": self._operation_receipts(plan),
                    }
                    if configuration_check_details is not None:
                        details[
                            "configuration_check"
                        ] = configuration_check_details
                    raise GovernanceError(
                        outward_error,
                        details=details,
                    ) from exc
                except ConfigurationMutationCompletedUnexpectedlyError as exc:
                    successful_writes += 1
                    candidate = exc.details.get("unexpected_resource_id")
                    unexpected_resource_id = "unknown"
                    if isinstance(candidate, str):
                        domain, separator, object_id = candidate.partition(".")
                        if (
                            separator == "."
                            and domain == resource_type
                            and 0 < len(object_id) <= 128
                            and all(
                                character
                                in "abcdefghijklmnopqrstuvwxyz0123456789_"
                                for character in object_id
                            )
                        ):
                            unexpected_resource_id = candidate
                    operation.execution_status = StepExecutionStatus.FAILED
                    operation.execution_receipt.update(
                        {
                            "write_completed": True,
                            "readback_completed": False,
                            "provider_response_received": True,
                            "provider_response_recorded_at": (
                                self._timestamp()
                            ),
                            "write_result": "completed_unexpectedly",
                            "outcome": "unexpected_resource_created",
                            "unexpected_resource_id": (
                                unexpected_resource_id
                            ),
                            "orphan_risk": True,
                        }
                    )
                    self._record(
                        plan,
                        "configuration_operation_provider_completed",
                        "success",
                        operation_step=operation,
                    )
                    operation.failure_information = {
                        "error_code": ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                        "reason": "generated_identity_mismatch",
                        "mutation_dispatched": True,
                        "mutation_completed": True,
                        "unexpected_resource_id": unexpected_resource_id,
                        "orphan_risk": True,
                    }
                    self._record(
                        plan,
                        "configuration_operation_completed_unexpectedly",
                        "failure",
                        error_code=ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                        operation_step=operation,
                    )
                    self._mark_unattempted_operations(
                        plan,
                        after_order=operation.order,
                        failed_operation_id=operation.operation_id,
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = "partial_failure"
                    self._invalidate_dependency_index()
                    (
                        plan.configuration_check_status,
                        configuration_check_details,
                    ) = await self._config_check_with_details()
                    code = ErrorCode.CONFIGURATION_PARTIAL_FAILURE
                    plan.failure_information = {
                        "error_code": code.value,
                        "cause_error_code": (
                            ErrorCode.CONFIGURATION_APPLY_FAILED.value
                        ),
                        "failed_operation_id": operation.operation_id,
                        "failure_reason": "generated_identity_mismatch",
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                        "unexpected_resource_id": unexpected_resource_id,
                        "orphan_risk": True,
                        "configuration_check": configuration_check_details,
                    }
                    self._record(
                        plan,
                        "change_apply_failed",
                        "failure",
                        error_code=code.value,
                    )
                    raise GovernanceError(
                        code,
                        details={
                            "resource_id": operation.target_id,
                            "operation_id": operation.operation_id,
                            "failure_reason": "generated_identity_mismatch",
                            "attempted_write_count": attempted_writes,
                            "successful_write_count": successful_writes,
                            "verified_write_count": verified_writes,
                            "ambiguous_write_count": ambiguous_writes,
                            "execution_outcome": plan.execution_outcome,
                            "unexpected_resource_id": (
                                unexpected_resource_id
                            ),
                            "orphan_risk": True,
                            "configuration_check": (
                                configuration_check_details
                            ),
                            "operations": self._operation_receipts(plan),
                        },
                    ) from exc
                except Exception as exc:
                    ambiguous_writes += 1
                    unexpected_resource_id: str | None = None
                    if isinstance(exc, HomeAssistantApiError):
                        candidate = exc.details.get(
                            "unexpected_resource_id"
                        )
                        if isinstance(candidate, str):
                            domain, separator, object_id = candidate.partition(
                                "."
                            )
                            if (
                                separator == "."
                                and domain == resource_type
                                and 0 < len(object_id) <= 128
                                and all(
                                    character
                                    in "abcdefghijklmnopqrstuvwxyz0123456789_"
                                    for character in object_id
                                )
                            ):
                                unexpected_resource_id = candidate
                    if self._configuration_response_was_received(exc):
                        operation.execution_receipt.update(
                            {
                                "provider_response_received": True,
                                "provider_response_recorded_at": (
                                    self._timestamp()
                                ),
                            }
                        )
                        self._record(
                            plan,
                            "configuration_operation_provider_failed",
                            "failure",
                            operation_step=operation,
                        )
                    # A transport failure does not prove that Home Assistant
                    # rejected the write. Perform one bounded exact readback,
                    # persist what is known, and stop. Never continue an
                    # ordered plan after an ambiguous write response.
                    actual_after_error: dict[str, Any] | None = None
                    readback_error_category: str | None = None
                    try:
                        actual_after_error = (
                            await self._read_configuration_resource(
                                resource_type, operation.target_id
                            )
                        )
                        operation.execution_receipt[
                            "readback_completed"
                        ] = True
                    except Exception as readback_exc:
                        readback_error_category = client_error_category(readback_exc)

                    comparison = compare_resource_verification(
                        resource_type,
                        operation.proposed_config,
                        actual_after_error,
                        observed_available=bool(
                            operation.execution_receipt[
                                "readback_completed"
                            ]
                        ),
                    )
                    actual_after_error_fingerprint = (
                        comparison.binding_observed_fingerprint
                    )
                    desired_state_proven = (
                        resource_identity_matches(
                            resource_type,
                            operation.target_id,
                            actual_after_error,
                        )
                        and comparison.semantic_match
                    )
                    operation.post_apply_fingerprint = (
                        actual_after_error_fingerprint
                        if operation.execution_receipt["readback_completed"]
                        else None
                    )
                    operation.execution_receipt.update(
                        {
                            "write_result": "ambiguous",
                            "outcome": (
                                "state_proven_desired_after_ambiguous_write"
                                if desired_state_proven
                                else "write_and_resulting_state_unconfirmed"
                            ),
                            "resulting_fingerprint": (
                                actual_after_error_fingerprint
                                if operation.execution_receipt[
                                    "readback_completed"
                                ]
                                else None
                            ),
                            **self._verification_receipt_evidence(
                                comparison
                            ),
                        }
                    )
                    ambiguous_mismatches = list(
                        comparison.mismatch_categories
                    )
                    if not resource_identity_matches(
                        resource_type,
                        operation.target_id,
                        actual_after_error,
                    ):
                        ambiguous_mismatches.append("resource_identity")
                    operation.failure_information = {
                        "error_code": ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                        "failure_category": client_error_category(exc),
                        "readback_failure_category": (
                            readback_error_category
                        ),
                        "desired_state_proven": desired_state_proven,
                        "mismatch_fields": sorted(
                            set(ambiguous_mismatches)
                        ),
                    }
                    if unexpected_resource_id is not None:
                        operation.execution_receipt.update(
                            {
                                "unexpected_resource_id": (
                                    unexpected_resource_id
                                ),
                                "orphan_risk": True,
                            }
                        )
                        operation.failure_information.update(
                            {
                                "unexpected_resource_id": (
                                    unexpected_resource_id
                                ),
                                "orphan_risk": True,
                            }
                        )
                    if desired_state_proven:
                        verified_writes += 1
                        operation.execution_status = (
                            StepExecutionStatus.APPLIED_VERIFIED
                        )
                        operation.verification = ChangeVerification(
                            status="passed",
                            checked_at=self._timestamp(),
                            desired_fingerprint=operation.proposed_config_hash,
                            actual_fingerprint=(
                                actual_after_error_fingerprint
                            ),
                            config_check_status="deferred",
                            mismatch_fields=[],
                        )
                    else:
                        operation.execution_status = (
                            StepExecutionStatus.FAILED
                        )
                    self._record(
                        plan,
                        "configuration_operation_write_ambiguous",
                        "failure",
                        error_code=ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                        operation_step=operation,
                    )
                    self._mark_unattempted_operations(
                        plan,
                        after_order=operation.order,
                        failed_operation_id=operation.operation_id,
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = "partial_failure"
                    self._invalidate_dependency_index()
                    (
                        plan.configuration_check_status,
                        configuration_check_details,
                    ) = await self._config_check_with_details()
                    if desired_state_proven:
                        operation.verification.config_check_status = (
                            plan.configuration_check_status
                        )
                    code = ErrorCode.CONFIGURATION_PARTIAL_FAILURE
                    plan.failure_information = {
                        "error_code": code.value,
                        "failed_operation_id": operation.operation_id,
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                        "configuration_check": configuration_check_details,
                    }
                    if unexpected_resource_id is not None:
                        plan.failure_information.update(
                            {
                                "unexpected_resource_id": (
                                    unexpected_resource_id
                                ),
                                "orphan_risk": True,
                            }
                        )
                    self._record(
                        plan,
                        "change_apply_failed",
                        "failure",
                        error_code=code.value,
                    )
                    failure_details = {
                            "resource_id": operation.target_id,
                            "operation_id": operation.operation_id,
                            "desired_state_proven": desired_state_proven,
                            "attempted_write_count": attempted_writes,
                            "successful_write_count": successful_writes,
                            "verified_write_count": verified_writes,
                            "ambiguous_write_count": ambiguous_writes,
                            "execution_outcome": plan.execution_outcome,
                            "configuration_check": (
                                configuration_check_details
                            ),
                            "operations": self._operation_receipts(plan),
                        }
                    if unexpected_resource_id is not None:
                        failure_details.update(
                            {
                                "unexpected_resource_id": (
                                    unexpected_resource_id
                                ),
                                "orphan_risk": True,
                            }
                        )
                    raise GovernanceError(
                        code,
                        details=failure_details,
                    ) from exc
                else:
                    successful_writes += 1
                    operation.execution_receipt.update(
                        {
                            "write_completed": True,
                            "provider_response_received": True,
                            "provider_response_recorded_at": (
                                self._timestamp()
                            ),
                        }
                    )
                    self._record(
                        plan,
                        "configuration_operation_provider_completed",
                        "success",
                        operation_step=operation,
                    )

                try:
                    actual = await self._read_configuration_resource(
                        resource_type, operation.target_id
                    )
                    operation.execution_receipt["readback_completed"] = True
                except Exception as exc:
                    actual = None
                    operation.failure_information = {
                        "error_code": ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                        "failure_category": client_error_category(exc),
                    }

                comparison = compare_resource_verification(
                    resource_type,
                    operation.proposed_config,
                    actual,
                    observed_available=bool(
                        operation.execution_receipt["readback_completed"]
                    ),
                )
                actual_fingerprint = (
                    comparison.binding_observed_fingerprint
                )
                mismatch = list(comparison.mismatch_categories)
                if not resource_identity_matches(
                    resource_type, operation.target_id, actual
                ):
                    mismatch.append("resource_identity")
                operation.post_apply_fingerprint = actual_fingerprint
                operation.verification = ChangeVerification(
                    status="failed" if mismatch else "passed",
                    checked_at=self._timestamp(),
                    desired_fingerprint=operation.proposed_config_hash,
                    actual_fingerprint=actual_fingerprint,
                    config_check_status="deferred",
                    mismatch_fields=sorted(set(mismatch)),
                )
                operation.execution_receipt.update(
                    {
                        "resulting_fingerprint": actual_fingerprint,
                        "desired_state_proven": not mismatch,
                        **self._verification_receipt_evidence(comparison),
                    }
                )
                if mismatch:
                    operation.execution_status = (
                        StepExecutionStatus.VERIFICATION_FAILED
                    )
                    operation.failure_information = {
                        "error_code": ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                        "mismatch_fields": sorted(set(mismatch)),
                    }
                    self._record(
                        plan,
                        "configuration_operation_verification_failed",
                        "failure",
                        error_code=ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                        operation_step=operation,
                    )
                    self._mark_unattempted_operations(
                        plan,
                        after_order=operation.order,
                        failed_operation_id=operation.operation_id,
                    )
                    plan.status = PlanStatus.VERIFICATION_FAILED
                    plan.execution_outcome = "partial_failure"
                    self._invalidate_dependency_index()
                    (
                        plan.configuration_check_status,
                        configuration_check_details,
                    ) = await self._config_check_with_details()
                    plan.failure_information = {
                        "error_code": ErrorCode.CONFIGURATION_PARTIAL_FAILURE.value,
                        "failed_operation_id": operation.operation_id,
                        "attempted_write_count": attempted_writes,
                        "successful_write_count": successful_writes,
                        "verified_write_count": verified_writes,
                        "ambiguous_write_count": ambiguous_writes,
                        "configuration_check": configuration_check_details,
                    }
                    self._record(
                        plan,
                        "change_verification_failed",
                        "failure",
                        error_code=ErrorCode.CONFIGURATION_PARTIAL_FAILURE.value,
                    )
                    raise GovernanceError(
                        ErrorCode.CONFIGURATION_PARTIAL_FAILURE,
                        details={
                            "resource_id": operation.target_id,
                            "operation_id": operation.operation_id,
                            "mismatch_fields": sorted(set(mismatch)),
                            "attempted_write_count": attempted_writes,
                            "successful_write_count": successful_writes,
                            "verified_write_count": verified_writes,
                            "ambiguous_write_count": ambiguous_writes,
                            "execution_outcome": plan.execution_outcome,
                            "configuration_check": (
                                configuration_check_details
                            ),
                            "operations": self._operation_receipts(plan),
                        },
                    )

                operation.execution_status = (
                    StepExecutionStatus.APPLIED_VERIFIED
                )
                verified_writes += 1
                self._record(
                    plan,
                    "configuration_operation_verified",
                    "success",
                    operation_step=operation,
                )

            duration = round((time.perf_counter() - started) * 1000, 3)
            (
                plan.configuration_check_status,
                configuration_check_details,
            ) = await self._config_check_with_details()
            for operation in plan.operations:
                if operation.verification.status == "passed":
                    operation.verification.config_check_status = (
                        plan.configuration_check_status
                    )
            if plan.configuration_check_status != "valid":
                plan.status = PlanStatus.VERIFICATION_FAILED
                plan.execution_outcome = "verification_failed"
                plan.failure_information = {
                    "error_code": ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                    "reason": "configuration_check_failed",
                    "attempted_write_count": attempted_writes,
                    "successful_write_count": successful_writes,
                    "verified_write_count": verified_writes,
                    "ambiguous_write_count": ambiguous_writes,
                    "configuration_check": configuration_check_details,
                }
                if attempted_writes:
                    self._invalidate_dependency_index()
                self._record(
                    plan,
                    "change_verification_failed",
                    "failure",
                    error_code=ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                    duration_ms=duration,
                )
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VERIFICATION_FAILED,
                    details={
                        "execution_outcome": plan.execution_outcome,
                        "configuration_check_status": plan.configuration_check_status,
                        "configuration_check": configuration_check_details,
                        "operations": self._operation_receipts(plan),
                    },
                )

            plan.status = PlanStatus.APPLIED
            plan.execution_outcome = "applied"
            plan.applied_at = self._timestamp()
            if attempted_writes:
                self._invalidate_dependency_index()
            self._record(
                plan,
                "change_apply_succeeded",
                "success",
                duration_ms=duration,
            )
            return {
                "status": "applied",
                "execution_outcome": plan.execution_outcome,
                "hash_validation": hash_validation,
                "configuration_check_status": plan.configuration_check_status,
                "operations": self._operation_receipts(plan),
                "plan": self._public(plan, include_configs=False),
            }

    async def _apply_locked(self, plan: ChangePlan, expected_plan_hash: str) -> dict[str, Any]:
        started = time.perf_counter()
        self._resolve_lifecycle(plan)
        if plan.status == PlanStatus.EXPIRED:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
        # Preserve the stronger historical prohibition outcome even when a
        # retained plan predates the current normalization contract.  A
        # prohibited plan must never reach normalization or dispatch checks.
        if (
            plan.policy_decision is not None
            and plan.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
        ):
            self._require_policy_snapshot(plan)
            self._reject_apply(plan, ErrorCode.PROHIBITED_CHANGE)
        self._require_current_normalization(plan)
        if _automation_id_mismatch(plan.target_id, plan.proposed_config):
            self._reject_identity_mismatch(plan)
        calculated = self.plan_hash(plan)
        hash_validation = (
            {"performed": True, "result": "matched"}
            if expected_plan_hash
            else {"performed": False, "reason": "not_supplied"}
        )
        if expected_plan_hash and expected_plan_hash != calculated:
            self._reject_apply(
                plan,
                ErrorCode.APPROVAL_HASH_MISMATCH,
                details={"hash_validation": {"performed": True, "result": "mismatch"}},
            )
        if plan.status == PlanStatus.APPLIED:
            current = await self.gateway.get(plan.target_id)
            if (
                not _automation_id_mismatch(plan.target_id, current)
                and state_fingerprint(current) == plan.proposed_config_hash
            ):
                return {
                    "status": "already_applied",
                    "hash_validation": hash_validation,
                    "plan": self._public(plan, include_configs=False),
                }
            mismatch = ["automation_id"] if _automation_id_mismatch(plan.target_id, current) else []
            raise GovernanceError(
                ErrorCode.AUTOMATION_VERIFICATION_FAILED
                if mismatch
                else ErrorCode.APPROVAL_ALREADY_CONSUMED,
                details={"resource_id": plan.plan_id, "mismatch_fields": mismatch},
            )
        if plan.status == PlanStatus.REJECTED or plan.approval.state == ApprovalState.REJECTED:
            self._reject_apply(plan, ErrorCode.CHANGE_PLAN_REJECTED)
        if plan.approval.state == ApprovalState.CONSUMED:
            self._reject_apply(plan, ErrorCode.APPROVAL_ALREADY_CONSUMED)
        self._require_dispatch_approval(plan)
        if (
            stable_hash(normalize_automation(plan.proposed_config) or {})
            != plan.proposed_config_hash
            or plan.approval.bound_plan_hash != calculated
        ):
            self._reject_apply(plan, ErrorCode.APPROVAL_HASH_MISMATCH)
        current = await self.gateway.get(plan.target_id)
        if _automation_id_mismatch(plan.target_id, current):
            self._reject_identity_mismatch(plan)
        if state_fingerprint(current) != plan.current_state_fingerprint:
            self._record(plan, "change_apply_rejected", "rejected", error_code=ErrorCode.STALE_TARGET_STATE.value)
            raise GovernanceError(ErrorCode.STALE_TARGET_STATE)

        self._require_policy_snapshot(plan)
        self._require_dispatch_approval(plan)
        self._consume_approval_bundle(plan)
        plan.snapshot = ChangeSnapshot(self._timestamp(), current, state_fingerprint(current))
        plan.status = PlanStatus.APPLYING
        plan.apply_request_id = current_request_id()
        self._record(plan, "external_approval_consumed", "success")
        self._record(plan, "change_apply_started", "success")
        try:
            await self.gateway.write(plan.target_id, plan.proposed_config)
        except Exception as exc:
            if self._configuration_response_was_received(exc):
                self._record(
                    plan,
                    "automation_provider_failed",
                    "failure",
                    error_code=(
                        exc.code.value
                        if isinstance(exc, EngineeringServerError)
                        else ErrorCode.AUTOMATION_APPLY_FAILED.value
                    ),
                )
            plan.status = PlanStatus.FAILED
            plan.failure_information = {"error_code": ErrorCode.AUTOMATION_APPLY_FAILED.value}
            self._record(plan, "change_apply_failed", "failure", error_code=ErrorCode.AUTOMATION_APPLY_FAILED.value)
            raise GovernanceError(ErrorCode.AUTOMATION_APPLY_FAILED) from exc
        else:
            # Normal return from the transport proves that a response arrived,
            # even when Home Assistant used an empty success body. Persist this
            # fact before readback so later verification cannot erase it.
            self._record(
                plan,
                "automation_provider_completed",
                "success",
            )

        try:
            actual = await self.gateway.get(plan.target_id)
        except Exception as exc:
            plan.status = PlanStatus.FAILED
            plan.failure_information = {
                "error_code": ErrorCode.AUTOMATION_APPLY_FAILED.value
            }
            self._record(
                plan,
                "change_apply_failed",
                "failure",
                error_code=ErrorCode.AUTOMATION_APPLY_FAILED.value,
            )
            raise GovernanceError(
                ErrorCode.AUTOMATION_APPLY_FAILED
            ) from exc

        duration = round((time.perf_counter() - started) * 1000, 3)
        actual_fingerprint = state_fingerprint(actual)
        desired_normalized = normalize_automation(plan.proposed_config) or {}
        mismatch = _mismatch_fields(desired_normalized, normalize_automation(actual) or {})
        if actual is None:
            mismatch.append("automation_existence")
        elif _automation_id_mismatch(plan.target_id, actual):
            mismatch.append("automation_id")
        config_check = await self._config_check()
        plan.verification = ChangeVerification(
            status="passed" if not mismatch and config_check == "valid" else "failed",
            checked_at=self._timestamp(),
            desired_fingerprint=plan.proposed_config_hash,
            actual_fingerprint=actual_fingerprint,
            config_check_status=config_check,
            mismatch_fields=mismatch,
            duration_ms=duration,
        )
        plan.post_apply_fingerprint = actual_fingerprint
        plan.rollback.available = plan.operation == ChangeOperation.UPDATE_AUTOMATION
        plan.rollback.status = "available" if plan.rollback.available else "unavailable_for_create"
        if plan.verification.status != "passed":
            plan.status = PlanStatus.VERIFICATION_FAILED
            plan.failure_information = {"error_code": ErrorCode.AUTOMATION_VERIFICATION_FAILED.value}
            self._record(plan, "change_verification_failed", "failure", error_code=ErrorCode.AUTOMATION_VERIFICATION_FAILED.value, duration_ms=duration)
            raise GovernanceError(
                ErrorCode.AUTOMATION_VERIFICATION_FAILED,
                details={"resource_id": plan.plan_id, "mismatch_fields": mismatch},
            )
        plan.status = PlanStatus.APPLIED
        plan.applied_at = self._timestamp()
        from ..dependency import DEPENDENCY_ANALYSIS
        DEPENDENCY_ANALYSIS.invalidate()
        self._record(plan, "change_apply_succeeded", "success", duration_ms=duration)
        return {
            "status": "applied",
            "hash_validation": hash_validation,
            "plan": self._public(plan, include_configs=False),
        }

    def _refuse_dormant_profile_without_f3(self, plan: ChangePlan) -> None:
        """HAMCP-165: a dormant-profile plan never applies outside F3.

        Label and HAMCP-069B availability/exposure plans need current Core
        admission that only the F3 runtime checks.  Without that route the
        apply refuses before any plan event, task, or Home Assistant request.

        HAMCP-695 (L-E3 C, P1): a config-entry reload joins them.  Only the
        F3 lease declares its ``config_entries/get_single``, so it refuses
        here, before the approval check; a domain reload is unchanged.
        """

        details = {
            "reason": "core_authority_unavailable",
            "reason_code": "core_authority_unavailable",
            "required_action": "active_f3_execution_required",
            "execution_state_persisted": False,
            "provider_dispatch_occurred": False,
        }
        dormant = sorted(
            {
                operation.resource_type
                for operation in plan.operations
                if operation.resource_type in DORMANT_PROFILE_RESOURCE_TYPES
            }
        )
        if dormant:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={**details, "resource_types": dormant},
            )
        if plan.operation == ChangeOperation.CONTROLLED_RELOAD and is_config_entry_id(
            plan.target_id
        ):
            raise GovernanceError(ErrorCode.PROVIDER_UNAVAILABLE, details=details)

    def _reject_apply(
        self,
        plan: ChangePlan,
        code: ErrorCode,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._record(
            plan,
            "change_apply_rejected",
            "rejected",
            error_code=code.value,
        )
        raise GovernanceError(code, details=details)

    def _reject_identity_mismatch(self, plan: ChangePlan) -> None:
        self._record(
            plan,
            "change_apply_rejected",
            "rejected",
            error_code=ErrorCode.AUTOMATION_VERIFICATION_FAILED.value,
        )
        raise GovernanceError(
            ErrorCode.AUTOMATION_VERIFICATION_FAILED,
            details={
                "resource_id": plan.plan_id,
                "mismatch_fields": ["automation_id"],
            },
        )

    def _approval_requirement_error(
        self, plan: ChangePlan, approval_kind: str
    ) -> ErrorCode | None:
        if plan.policy_decision is None:
            return ErrorCode.POLICY_SNAPSHOT_REQUIRED
        if not policy_snapshot_matches(plan):
            return ErrorCode.POLICY_SNAPSHOT_MISMATCH
        if (
            plan.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
        ):
            return ErrorCode.PROHIBITED_CHANGE
        # Preserve the stronger historical prohibition outcome. Every other
        # contract-v2 configuration record must carry a complete Beta 22
        # projection before dispatch approval can be considered.
        if self._configuration_projection_error(plan) is not None:
            return ErrorCode.CONFIGURATION_PROJECTION_UNREVIEWABLE
        approval = plan.approval
        try:
            unexpired = bool(
                approval.approval_expires_at
                and self.now() < datetime.fromisoformat(approval.approval_expires_at)
            )
        except ValueError:
            unexpired = False
        expected_status = (
            PlanStatus.APPROVED
            if approval_kind == "apply"
            else PlanStatus.ROLLBACK_PENDING
        )
        if approval.authority_version != APPROVAL_AUTHORITY_VERSION:
            return ErrorCode.APPROVAL_AUTHORITY_MISMATCH
        if (
            approval.state != ApprovalState.APPROVED
            or approval.channel != APPROVAL_CHANNEL
            or approval.approval_kind != approval_kind
            or not self._external_principal_authority_valid(plan)
            or not approval.approver_principal
            or approval.bound_plan_hash != self.plan_hash(plan)
            or approval.policy_decision_hash
            != plan.policy_decision.policy_decision_hash
            or approval.policy_class
            != plan.policy_decision.policy_class.value
            or not unexpired
        ):
            return ErrorCode.EXTERNAL_APPROVAL_REQUIRED
        if (
            ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT
            in plan.policy_decision.required_acknowledgements
        ):
            acknowledgement = approval.elevated_risk_acknowledgement
            if (
                acknowledgement is None
                or acknowledgement.state != ApprovalState.APPROVED
                or not acknowledgement.granted_at
            ):
                return (
                    ErrorCode.ELEVATED_RISK_ACKNOWLEDGEMENT_REQUIRED
                )
            if (
                acknowledgement.approver_principal
                != approval.approver_principal
                or approval.same_principal_confirmed is not True
            ):
                return ErrorCode.APPROVAL_PRINCIPAL_MISMATCH
        safety_error = self._safety_critical_dispatch_error(plan)
        if safety_error is not None:
            return safety_error
        if plan.status != expected_status:
            return ErrorCode.EXTERNAL_APPROVAL_REQUIRED
        if self._approval_bundle_state(plan) != "fully_approved":
            return ErrorCode.EXTERNAL_APPROVAL_REQUIRED
        return None

    def _safety_critical_dispatch_error(
        self, plan: ChangePlan
    ) -> ErrorCode | None:
        """HAMCP-213 D1: refuse dispatch without the exact acknowledgement.

        This check is independent of the stored bundle state and plan status:
        plan approval alone, or a record that only claims ``fully_approved``,
        never dispatches a plan that requires the safety-critical
        acknowledgement. The binding is recomputed from the immutable plan.
        """

        decision = plan.policy_decision
        if (
            decision is None
            or ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
            not in decision.required_acknowledgements
        ):
            return None
        approval = plan.approval
        acknowledgement = approval.elevated_risk_acknowledgement
        if (
            acknowledgement is None
            or acknowledgement.kind
            is not ApprovalActionKind.SAFETY_CRITICAL_ACKNOWLEDGEMENT
            or acknowledgement.authority_version
            != SAFETY_CRITICAL_ACKNOWLEDGEMENT_AUTHORITY_VERSION
            or acknowledgement.state != ApprovalState.APPROVED
            or not acknowledgement.granted_at
            or not acknowledgement.challenge_id
            or acknowledgement.bound_plan_hash != self.plan_hash(plan)
            or acknowledgement.policy_decision_hash
            != decision.policy_decision_hash
        ):
            return ErrorCode.SAFETY_CRITICAL_ACKNOWLEDGEMENT_REQUIRED
        binding = safety_critical_binding(plan)
        if (
            binding is None
            or acknowledgement.safety_critical_projection_hash
            != binding["projection_hash"]
            or acknowledgement.acknowledged_objects != binding["objects"]
        ):
            return ErrorCode.SAFETY_CRITICAL_ACKNOWLEDGEMENT_MISMATCH
        if (
            not acknowledgement.approver_principal
            or acknowledgement.approver_principal
            != approval.approver_principal
            or approval.same_principal_confirmed is not True
        ):
            return ErrorCode.APPROVAL_PRINCIPAL_MISMATCH
        return None

    @staticmethod
    def _external_principal_authority_valid(plan: ChangePlan) -> bool:
        """Return whether an Ingress decision names an identified principal.

        HAMCP-205 (owner decision): only a decision recorded for an
        identified administrator authorizes dispatch. A stored decision by the
        legacy anonymous principal never does, whatever its recorded
        separation flag (``False`` since HAMCP-184, ``True`` before it) or
        policy class; the plan must be re-approved.
        """

        approval = plan.approval
        return bool(
            approval.principal_separation_enforced is True
            and not legacy_anonymous_approval(approval)
        )

    @staticmethod
    def _approval_refusal_details(
        plan: ChangePlan, error: ErrorCode
    ) -> dict[str, Any] | None:
        """Name the re-approval needed by a legacy anonymous approval."""

        if (
            error == ErrorCode.EXTERNAL_APPROVAL_REQUIRED
            and legacy_anonymous_approval(plan.approval)
        ):
            return {"reason": ANONYMOUS_APPROVAL_REAPPROVAL_REASON}
        return None

    def _valid_external_approval(
        self, plan: ChangePlan, approval_kind: str
    ) -> bool:
        return self._approval_requirement_error(plan, approval_kind) is None

    def _require_dispatch_approval(
        self, plan: ChangePlan, approval_kind: str = "apply"
    ) -> None:
        error = self._approval_requirement_error(plan, approval_kind)
        if error is not None:
            self._reject_apply(
                plan, error, details=self._approval_refusal_details(plan, error)
            )

    def _consume_approval_bundle(self, plan: ChangePlan) -> None:
        """Consume every granted action at the existing dispatch boundary."""

        self._require_policy_snapshot(plan)
        self._require_dispatch_approval(
            plan, plan.approval.approval_kind
        )
        consumed_at = self._timestamp()
        plan.approval.state = ApprovalState.CONSUMED
        plan.approval.consumed_at = consumed_at
        plan.approval.bundle_state = "consumed"
        acknowledgement = (
            plan.approval.elevated_risk_acknowledgement
        )
        if acknowledgement is not None:
            acknowledgement.state = ApprovalState.CONSUMED
            acknowledgement.consumed_at = consumed_at

    def _require_current_normalization(self, plan: ChangePlan) -> None:
        if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION:
            operational = plan.operational
            if plan.operation is ChangeOperation.UPDATE_DASHBOARD:
                evidence = (
                    operational.provider_capability_evidence
                    if operational is not None
                    and isinstance(
                        operational.provider_capability_evidence, dict
                    )
                    else {}
                )
                baseline = (
                    operational.baseline
                    if operational is not None
                    and isinstance(operational.baseline, dict)
                    else {}
                )
                invalid_dashboard = any(
                    (
                        operational is None,
                        getattr(operational, "schema_version", None) != 1,
                        getattr(operational, "family", None)
                        != "dashboard_update",
                        plan.plan_family != "dashboard_update",
                        getattr(operational, "operation", None)
                        != ChangeOperation.UPDATE_DASHBOARD.value,
                        plan.target_type != "dashboard",
                        getattr(operational, "requested_name", None)
                        != plan.target_id,
                        getattr(operational, "provider", None)
                        != NATIVE_DASHBOARD_PROVIDER,
                        evidence.get("tool")
                        != NATIVE_SETTER_COMMAND,
                        evidence.get("classification")
                        != "persistent_write",
                        evidence.get("argument_model")
                        != NATIVE_DASHBOARD_ARGUMENT_MODEL,
                        evidence.get("fallback") != "none",
                        baseline.get("operator_policy")
                        != "bounded_dashboard_update_non_atomic_v1",
                        baseline.get("non_atomic") is not True,
                        baseline.get("storage_mode_confirmed") is not True,
                        baseline.get("current_engineering_sha256")
                        != plan.current_state_fingerprint,
                        baseline.get("resulting_engineering_sha256")
                        != plan.proposed_config_hash,
                        getattr(operational, "rollback_available", None)
                        is not False,
                        plan.rollback.available,
                    )
                )
                if (
                    getattr(operational, "provider", None)
                    == PRE_NATIVE_DASHBOARD_PROVIDER
                    or evidence.get("tool") == PRE_NATIVE_DASHBOARD_TOOL
                ):
                    # HAMCP-641: a dashboard plan written before the native
                    # save names the ha-mcp setter.  It is refused by name and
                    # never reaches a write; the owner plans it again.
                    raise GovernanceError(
                        ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                        details={
                            "resource_id": plan.plan_id,
                            "reason": "dashboard_plan_predates_native_save",
                        },
                    )
                if invalid_dashboard:
                    raise GovernanceError(
                        ErrorCode.APPROVAL_HASH_MISMATCH,
                        details={
                            "resource_id": plan.plan_id,
                            "reason": "dashboard_plan_contract_mismatch",
                        },
                    )
                self._require_v2_persisted_plan_safe(plan)
                return
            constraints = (
                operational.provider_capability_evidence.get(
                    "argument_constraints"
                )
                if operational
                and isinstance(
                    operational.provider_capability_evidence, dict
                )
                else None
            )
            invalid = (
                operational is None
                or operational.schema_version != 1
                or operational.family != "operational_administration"
                or plan.plan_family != "operational_administration"
                or operational.operation != plan.operation.value
                or not isinstance(constraints, dict)
                or operational.rollback_available
                or plan.rollback.available
                or stable_hash(operational.baseline)
                != plan.current_state_fingerprint
            )
            # HAMCP-644: a plan bound to the code-owned native provider must
            # carry exactly that provider's evidence; every other operational
            # plan keeps the legacy ha-mcp constraint checks.
            is_native = (
                operational is not None
                and operational.provider == NATIVE_PROVIDER
            )
            invalid = invalid or (
                is_native
                and (
                    plan.operation.value not in NATIVE_OPERATIONS
                    or operational.provider_capability_evidence
                    != native_provider_evidence(plan.operation.value)
                )
            )
            # HAMCP-809: an add-on operation bound to the Supervisor provider
            # must carry exactly that provider's code-owned evidence (its one
            # action, no other actions), and the Engineering self-restart,
            # start and stop exist only on that provider (D53, D54).
            is_supervisor_addon = (
                operational is not None
                and operational.provider == supervisor_addons.PROVIDER_ID
            )
            supervisor_action = {
                ChangeOperation.RESTART_ADDON: "restart",
                ChangeOperation.RESTART_SELF_ADDON: "self_restart",
                ChangeOperation.START_ADDON: "start",
                ChangeOperation.STOP_ADDON: "stop",
                ChangeOperation.UPDATE_ADDON: "update",
                ChangeOperation.SET_ADDON_OPTIONS: "set_addon_options",
            }.get(plan.operation)
            invalid = invalid or (
                is_supervisor_addon
                and (
                    supervisor_action is None
                    or operational.provider_capability_evidence
                    != supervisor_addons.provider_evidence(supervisor_action)
                )
            )
            invalid = invalid or (
                plan.operation
                in {
                    ChangeOperation.RESTART_SELF_ADDON,
                    ChangeOperation.UPDATE_ADDON,
                    ChangeOperation.SET_ADDON_OPTIONS,
                    *ADDON_STATE_OPERATIONS,
                }
                and not is_supervisor_addon
            )
            if plan.operation == ChangeOperation.CREATE_FULL_BACKUP:
                try:
                    normalized_name = normalize_backup_name(
                        (
                            operational.requested_name
                            if operational
                            else None
                        ),
                        generated_at=self.now(),
                    )
                except (TypeError, ValueError):
                    normalized_name = ""
                invalid = invalid or any(
                    (
                        plan.target_type != "backup",
                        plan.target_id != "local_full_backup",
                        normalized_name
                        != (
                            operational.requested_name
                            if operational
                            else None
                        ),
                        (
                            operational.provider
                            if operational
                            else None
                        )
                        not in {"upstream_operational_backup", NATIVE_PROVIDER},
                        not is_native and constraints.get("scope") != "snapshot",
                        not is_native and constraints.get("action") != "create",
                        not is_native
                        and constraints.get("restore_allowed") is not False,
                        not is_native
                        and constraints.get("delete_allowed") is not False,
                        not is_native
                        and constraints.get("arbitrary_arguments_allowed")
                        is not False,
                        stable_hash(
                            {
                                "operation": (
                                    ChangeOperation.CREATE_FULL_BACKUP.value
                                ),
                                "name": (
                                    operational.requested_name
                                    if operational
                                    else None
                                ),
                            }
                        )
                        != plan.proposed_config_hash,
                    )
                )
            elif plan.operation in LIFECYCLE_OPERATIONS:
                expected_target_type = {
                    ChangeOperation.CONTROLLED_RELOAD: "reload_domain",
                    ChangeOperation.RESTART_ADDON: "addon",
                    ChangeOperation.RESTART_SELF_ADDON: "addon",
                    ChangeOperation.START_ADDON: "addon",
                    ChangeOperation.STOP_ADDON: "addon",
                    ChangeOperation.UPDATE_ADDON: "addon",
                    ChangeOperation.SET_ADDON_OPTIONS: "addon",
                    ChangeOperation.RESTART_HOME_ASSISTANT: (
                        "home_assistant"
                    ),
                }[plan.operation]
                invalid = invalid or any(
                    (
                        plan.target_type != expected_target_type,
                        (
                            operational.requested_name
                            if operational
                            else None
                        )
                        != plan.target_id,
                        (
                            operational.provider
                            if operational
                            else None
                        )
                        not in {
                            "upstream_operational_lifecycle",
                            NATIVE_PROVIDER,
                            supervisor_addons.PROVIDER_ID,
                        },
                        not is_native
                        and constraints.get("arbitrary_arguments_allowed")
                        is not False,
                        (
                            plan.operation
                            == ChangeOperation.CONTROLLED_RELOAD
                            and (
                                (
                                    plan.target_id not in RELOAD_SERVICES
                                    and not (
                                        is_native
                                        and is_config_entry_id(plan.target_id)
                                    )
                                )
                                or (
                                    not is_native
                                    and (
                                        constraints.get("entry_id_allowed")
                                        is not False
                                        or constraints.get(
                                            "reload_all_allowed"
                                        )
                                        is not False
                                    )
                                )
                            )
                        ),
                        (
                            plan.operation
                            == ChangeOperation.RESTART_ADDON
                            and (
                                constraints.get("action") != "restart"
                                or constraints.get(
                                    "other_actions_allowed"
                                )
                                is not False
                            )
                        ),
                        (
                            plan.operation
                            == ChangeOperation.RESTART_HOME_ASSISTANT
                            and not is_native
                            and constraints.get("confirm") is not True
                        ),
                        (
                            plan.operation
                            == ChangeOperation.SET_ADDON_OPTIONS
                            and (
                                operational is None
                                or not isinstance(
                                    operational.baseline.get(
                                        "options_changes"
                                    ),
                                    list,
                                )
                                or not operational.baseline[
                                    "options_changes"
                                ]
                            )
                        ),
                        stable_hash(
                            {
                                "operation": plan.operation.value,
                                "target_type": plan.target_type,
                                "target_id": plan.target_id,
                                # HAMCP-809 (A2 h): an options plan's hash
                                # binds its planned changes as well.
                                **(
                                    {
                                        "options_changes": (
                                            operational.baseline.get(
                                                "options_changes"
                                            )
                                        )
                                    }
                                    if plan.operation
                                    == ChangeOperation.SET_ADDON_OPTIONS
                                    and operational is not None
                                    else {}
                                ),
                            }
                        )
                        != plan.proposed_config_hash,
                    )
                )
            elif plan.operation == ChangeOperation.SET_INPUT_BOOLEAN_STATE:
                try:
                    exact_entity_id = validate_input_boolean_entity_id(
                        plan.target_id
                    )
                    exact_desired_state = validate_desired_state(
                        operational.requested_name if operational else ""
                    )
                except (TypeError, ValueError):
                    exact_entity_id = ""
                    exact_desired_state = ""
                evidence = (
                    operational.provider_capability_evidence
                    if operational is not None
                    and isinstance(
                        operational.provider_capability_evidence, dict
                    )
                    else {}
                )
                baseline = (
                    operational.baseline
                    if operational is not None
                    and isinstance(operational.baseline, dict)
                    else {}
                )
                dependency_risk = baseline.get("dependency_risk")
                invalid = invalid or any(
                    (
                        plan.target_type != "input_boolean",
                        exact_entity_id != plan.target_id,
                        exact_desired_state
                        != (
                            operational.requested_name
                            if operational
                            else None
                        ),
                        baseline.get("entity_id") != plan.target_id,
                        baseline.get("state") not in {"on", "off"},
                        not isinstance(dependency_risk, dict),
                        # Approval and apply are execution authority: only a
                        # current-model binding qualifies.  A superseded but
                        # compatible binding is rejected below with an
                        # explicit replan outcome instead of a hash mismatch.
                        (
                            dependency_risk.get("model")
                            if isinstance(dependency_risk, dict)
                            else None
                        )
                        not in HELPER_DEPENDENCY_RISK_EXECUTION_MODELS,
                        not isinstance(
                            (
                                dependency_risk.get(
                                    "evidence_fingerprint"
                                )
                                if isinstance(dependency_risk, dict)
                                else None
                            ),
                            str,
                        ),
                        (
                            operational.provider
                            if operational
                            else None
                        )
                        != HELPER_STATE_PROVIDER,
                        evidence.get("provider_contract_model")
                        != HELPER_STATE_PROVIDER_CONTRACT,
                        constraints.get("domain") != "input_boolean",
                        constraints.get("target") != "exact_entity_id",
                        constraints.get("arbitrary_service_allowed")
                        is not False,
                        constraints.get(
                            "arbitrary_service_data_allowed"
                        )
                        is not False,
                        constraints.get("fallback_allowed") is not False,
                        stable_hash(
                            {
                                "operation": plan.operation.value,
                                "entity_id": plan.target_id,
                                "desired_state": exact_desired_state,
                            }
                        )
                        != plan.proposed_config_hash,
                    )
                )
            elif plan.operation == ChangeOperation.SET_INPUT_SELECT_OPTION:
                try:
                    exact_entity_id = input_select_contract.validate_entity_id(
                        plan.target_id
                    )
                    exact_option = input_select_contract.validate_option(
                        operational.requested_name if operational else None
                    )
                except (TypeError, ValueError):
                    exact_entity_id = ""
                    exact_option = None
                baseline = (
                    operational.baseline
                    if operational is not None
                    and isinstance(operational.baseline, dict)
                    else {}
                )
                dependency_risk = baseline.get("dependency_risk")
                options = baseline.get("options")
                invalid = invalid or any(
                    (
                        plan.target_type != input_select_contract.TARGET_TYPE,
                        exact_entity_id != plan.target_id,
                        exact_option is None,
                        baseline.get("entity_id") != plan.target_id,
                        not isinstance(baseline.get("state"), str),
                        not isinstance(options, list),
                        exact_option not in (
                            options if isinstance(options, list) else []
                        ),
                        not isinstance(dependency_risk, dict),
                        (
                            dependency_risk.get("model")
                            if isinstance(dependency_risk, dict)
                            else None
                        )
                        not in INPUT_SELECT_DEPENDENCY_EXECUTION_MODELS,
                        not isinstance(
                            (
                                dependency_risk.get("evidence_fingerprint")
                                if isinstance(dependency_risk, dict)
                                else None
                            ),
                            str,
                        ),
                        (operational.provider if operational else None)
                        != input_select_contract.PROVIDER,
                        (
                            operational.provider_capability_evidence
                            if operational
                            else None
                        )
                        != input_select_contract.provider_evidence(),
                        stable_hash(
                            {
                                "operation": plan.operation.value,
                                "entity_id": plan.target_id,
                                "option": exact_option,
                            }
                        )
                        != plan.proposed_config_hash,
                    )
                )
            else:
                invalid = True
            if invalid:
                if self._helper_dependency_replan_required(plan):
                    # The record stays readable and readback-first recovery
                    # stays available; only new execution authority is
                    # withheld, and it can be regained solely by replanning.
                    raise GovernanceError(
                        ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                        details={
                            "resource_id": plan.plan_id,
                            "reason": (
                                "helper_dependency_evidence_superseded"
                                "_replan_required"
                            ),
                            "replan_required": True,
                            "durable_intent": (
                                self._operational_intent_is_durable(plan)
                            ),
                        },
                    )
                raise GovernanceError(
                    ErrorCode.APPROVAL_HASH_MISMATCH,
                    details={
                        "resource_id": plan.plan_id,
                        "reason": "operational_plan_contract_mismatch",
                    },
                )
            self._require_v2_persisted_plan_safe(plan)
            return
        elif plan.contract_version == CONFIGURATION_PLAN_CONTRACT_VERSION:
            self._require_v2_persisted_plan_safe(plan)
            if (
                plan.contract_version != CONFIGURATION_PLAN_CONTRACT_VERSION
                or plan.operation != ChangeOperation.CONFIGURATION_PLAN
                or not 1 <= len(plan.operations) <= MAX_CONFIGURATION_OPERATIONS
            ):
                raise GovernanceError(
                    ErrorCode.APPROVAL_HASH_MISMATCH,
                    details={
                        "resource_id": plan.plan_id,
                        "reason": "configuration_plan_contract_mismatch",
                    },
                )
            seen_ids: set[str] = set()
            seen_targets: set[tuple[str, str]] = set()
            for expected_order, operation in enumerate(
                sorted(plan.operations, key=lambda item: item.order)
            ):
                resource_type = ChangeGovernanceService._resolved_resource_type(
                    operation.resource_type, operation.helper_type
                )
                deleting = operation.action == configuration_delete.ACTION
                if deleting:
                    # HAMCP-155: the proposal is the closed delete intent
                    # (HAMCP-298: the created-object intent for a created
                    # scene or helper).
                    created = created_object_delete.is_intent(
                        operation.proposed_config
                    )
                    valid = not (
                        created_object_delete.intent_errors
                        if created
                        else configuration_delete.intent_errors
                    )(
                        resource_type,
                        operation.target_id,
                        operation.proposed_config,
                    ) and isinstance(operation.current_config, dict)
                    normalized_proposed = (
                        (
                            created_object_delete.normalize_intent
                            if created
                            else configuration_delete.normalize_intent
                        )(operation.proposed_config)
                        if valid
                        else None
                    )
                elif (
                    resource_type == scene_configuration_contract.RESOURCE_TYPE
                    and operation.action == scene_configuration_contract.CREATE_ACTION
                ):
                    # HAMCP-329: the exact proposed stored configuration.
                    valid = (
                        not scene_configuration_contract.create_proposed_errors(
                            operation.target_id, operation.proposed_config
                        )
                        and operation.current_config is None
                    )
                    normalized_proposed = normalize_resource_config(
                        resource_type, operation.proposed_config
                    )
                else:
                    valid, _, _ = validate_resource(
                        resource_type,
                        operation.target_id,
                        operation.proposed_config,
                        self.sensitive_values,
                    )
                    normalized_proposed = normalize_resource_config(
                        resource_type, operation.proposed_config
                    )
                target_key = (resource_type, operation.target_id)
                if (
                    not valid
                    or operation.order != expected_order
                    or not operation.operation_id
                    or operation.operation_id in seen_ids
                    or target_key in seen_targets
                    or any(
                        dependency not in seen_ids
                        for dependency in operation.depends_on
                    )
                    or (
                        not deleting
                        and operation.action
                        not in SUPPORTED_CONFIGURATION_ACTIONS
                    )
                    or operation.normalization_version
                    != RESOURCE_NORMALIZATION_VERSION
                    or normalized_proposed
                    != operation.normalized_proposed_config
                    or normalize_resource_config(
                        resource_type, operation.current_config
                    )
                    != operation.normalized_current_config
                    or stable_hash(operation.normalized_proposed_config)
                    != operation.proposed_config_hash
                    or resource_fingerprint(
                        resource_type, operation.current_config
                    )
                    != operation.current_state_fingerprint
                ):
                    raise GovernanceError(
                        ErrorCode.APPROVAL_HASH_MISMATCH,
                        details={
                            "resource_id": plan.plan_id,
                            "operation_id": operation.operation_id,
                            "reason": "configuration_normalization_mismatch",
                        },
                    )
                seen_ids.add(operation.operation_id)
                seen_targets.add(target_key)
            return

        proposed_hash = stable_hash(normalize_automation(plan.proposed_config) or {})
        current_fingerprint = state_fingerprint(plan.current_config)
        if (
            plan.normalization_version != AUTOMATION_NORMALIZATION_VERSION
            or proposed_hash != plan.proposed_config_hash
            or current_fingerprint != plan.current_state_fingerprint
        ):
            raise GovernanceError(
                ErrorCode.APPROVAL_HASH_MISMATCH,
                details={
                    "resource_id": plan.plan_id,
                    "reason": "normalization_version_mismatch",
                },
            )

    async def _config_check_with_details(
        self,
    ) -> tuple[str, dict[str, Any]]:
        try:
            result = await self._validate_all_configuration()
        except Exception as exc:
            return (
                "failed",
                {
                    "response_type": "exception",
                    "result_present": False,
                    "result": None,
                    "errors_present": False,
                    "errors": None,
                    "reason": "configuration_check_unavailable",
                    "failure_category": client_error_category(exc),
                },
            )

        return normalize_configuration_validation(
            result,
            known_secrets=self.sensitive_values,
        )

    async def _config_check(self) -> str:
        # Contract-v1 compatibility path. Historical automation plans accepted
        # the original Home Assistant response variants; contract-v2 callers
        # use the separate strict _config_check_with_details parser.
        try:
            result = await self.gateway.validate()
        except Exception:
            return "failed"
        if isinstance(result, dict):
            if result.get("errors"):
                return "failed"
            return (
                "valid"
                if result.get("result", "valid") == "valid"
                else "failed"
            )
        return (
            "valid"
            if str(result).lower() in {"valid", "ok", "none"}
            else "failed"
        )

    async def rollback_change(self, plan_id: str, expected_plan_hash: str = "") -> dict[str, Any]:
        plan_lock = self._plan_locks.setdefault(plan_id, asyncio.Lock())
        async with plan_lock:
            plan = self._load(
                plan_id, f3_rollback_source=self.f3_runtime is not None
            )
            if self.f3_runtime is not None:
                return await self.f3_runtime.create_rollback_plan(
                    plan, expected_plan_hash
                )
            self._resolve_lifecycle(plan)
            if plan.status == PlanStatus.EXPIRED:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_EXPIRED)
            if plan.contract_version >= CONFIGURATION_PLAN_CONTRACT_VERSION:
                # Dev14 ordered plans persist per-step snapshots and receipts
                # for diagnosis, but batch rollback is deliberately unavailable.
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            if plan.operation == ChangeOperation.CREATE_AUTOMATION or not plan.snapshot:
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            if plan.status in {PlanStatus.APPLIED, PlanStatus.VERIFICATION_FAILED}:
                plan.plan_version += 1
                plan.status = PlanStatus.ROLLBACK_PENDING
                plan.rollback.available = True
                plan.rollback.status = "awaiting_approval"
                plan.rollback.requested_at = self._timestamp()
                plan.rollback.expected_current_fingerprint = plan.post_apply_fingerprint
                plan.approval = ChangeApproval(
                    authority_version=APPROVAL_AUTHORITY_VERSION,
                    approval_kind="rollback",
                )
                plan.policy_decision = evaluate_change_policy(plan)
                self._bind_new_plan_policy(plan)
                plan.approval.approval_kind = "rollback"
                self._record(plan, "rollback_requested", "success")
                return {
                    "status": "rollback_pending",
                    "plan_id": plan.plan_id,
                    "approval_required": True,
                    "plan_hash": self.plan_hash(plan),
                }
            if plan.status != PlanStatus.ROLLBACK_PENDING:
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            calculated = self.plan_hash(plan)
            hash_validation = (
                {"performed": True, "result": "matched"}
                if expected_plan_hash
                else {"performed": False, "reason": "not_supplied"}
            )
            if expected_plan_hash and expected_plan_hash != calculated:
                self._record(plan, "rollback_failed", "rejected", error_code=ErrorCode.APPROVAL_HASH_MISMATCH.value)
                raise GovernanceError(
                    ErrorCode.APPROVAL_HASH_MISMATCH,
                    details={"hash_validation": {"performed": True, "result": "mismatch"}},
                )
            error = self._approval_requirement_error(plan, "rollback")
            if error is not None:
                self._record(
                    plan,
                    "rollback_failed",
                    "rejected",
                    error_code=error.value,
                )
                raise GovernanceError(
                    error,
                    details={
                        "hash_validation": hash_validation,
                        **(self._approval_refusal_details(plan, error) or {}),
                    },
                )
            if not expected_plan_hash or plan.approval.bound_plan_hash != calculated:
                self._record(plan, "rollback_failed", "rejected", error_code=ErrorCode.APPROVAL_HASH_MISMATCH.value)
                raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
            legacy_target_lock = self._target_locks.get(plan.target_id)
            target_lock = self._target_locks.setdefault(
                ("automation", plan.target_id),
                legacy_target_lock or asyncio.Lock(),
            )
            if target_lock.locked():
                self._record(plan, "rollback_failed", "rejected", error_code=ErrorCode.CHANGE_IN_PROGRESS.value)
                raise GovernanceError(ErrorCode.CHANGE_IN_PROGRESS)
            async with target_lock:
                return await self._rollback_locked(plan)

    async def _rollback_locked(self, plan: ChangePlan) -> dict[str, Any]:
        current = await self.gateway.get(plan.target_id)
        if state_fingerprint(current) != plan.rollback.expected_current_fingerprint:
            self._record(plan, "rollback_failed", "rejected", error_code=ErrorCode.STALE_TARGET_STATE.value)
            raise GovernanceError(ErrorCode.STALE_TARGET_STATE)
        self._consume_approval_bundle(plan)
        self._record(plan, "external_approval_consumed", "success")
        plan.rollback.status = "applying"
        plan.rollback.request_id = current_request_id()
        self._record(plan, "rollback_started", "success")
        if _automation_id_mismatch(plan.target_id, plan.snapshot.config):
            plan.status = PlanStatus.ROLLBACK_FAILED
            plan.rollback.status = "verification_failed"
            plan.rollback.failure_code = ErrorCode.ROLLBACK_FAILED.value
            self._record(plan, "rollback_failed", "failure", error_code=ErrorCode.ROLLBACK_FAILED.value)
            raise GovernanceError(ErrorCode.ROLLBACK_FAILED)
        try:
            await self.gateway.write(plan.target_id, plan.snapshot.config or {})
            actual = await self.gateway.get(plan.target_id)
        except Exception as exc:
            plan.status = PlanStatus.ROLLBACK_FAILED
            plan.rollback.status = "failed"
            plan.rollback.failure_code = ErrorCode.ROLLBACK_FAILED.value
            self._record(plan, "rollback_failed", "failure", error_code=ErrorCode.ROLLBACK_FAILED.value)
            raise GovernanceError(ErrorCode.ROLLBACK_FAILED) from exc
        if (
            actual is None
            or _automation_id_mismatch(plan.target_id, actual)
            or state_fingerprint(actual) != plan.snapshot.fingerprint
            or await self._config_check() != "valid"
        ):
            plan.status = PlanStatus.ROLLBACK_FAILED
            plan.rollback.status = "verification_failed"
            plan.rollback.failure_code = ErrorCode.ROLLBACK_FAILED.value
            self._record(plan, "rollback_failed", "failure", error_code=ErrorCode.ROLLBACK_FAILED.value)
            raise GovernanceError(ErrorCode.ROLLBACK_FAILED)
        plan.status = PlanStatus.ROLLED_BACK
        plan.rollback.status = "rolled_back"
        plan.rollback.rolled_back_at = self._timestamp()
        from ..dependency import DEPENDENCY_ANALYSIS
        DEPENDENCY_ANALYSIS.invalidate()
        self._record(plan, "rollback_succeeded", "success")
        return {"status": "rolled_back", "plan": self._public(plan, include_configs=False)}

    # HAMCP-253: inspect and acknowledge stuck governance records. Inspection
    # reads one record as stored and acknowledgement appends only to its own
    # ledger. Neither saves a plan or task, resolves lifecycle or calls Home
    # Assistant, and nothing that approves, applies or recovers reads either.
    def _inspection_record(self, record_kind: str, record_id: str) -> dict[str, Any]:
        if (
            record_kind not in acknowledgement_ledger.RECORD_KINDS
            or not isinstance(record_id, str)
            or not re.fullmatch(r"[a-f0-9]{32}", record_id)
        ):
            raise GovernanceError(ErrorCode.INVALID_REQUEST)
        if record_kind == "change_plan":
            try:
                plan = self.repository.read_for_inspection(record_id)
            except ChangePlanStorageError:
                return record_inspection.unreadable_view(
                    record_kind, record_id, ErrorCode.CHANGE_PLAN_STORAGE_ERROR
                )
            if plan is None:
                raise GovernanceError(
                    ErrorCode.CHANGE_PLAN_NOT_FOUND,
                    details={"resource_id": record_id},
                )
            return record_inspection.plan_view(self, plan, record_id)
        try:
            task = self.task_repository.read_for_inspection(record_id)
        except ExecutionTaskStorageError:
            return record_inspection.unreadable_view(
                record_kind, record_id, ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            )
        if task is None:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_NOT_FOUND,
                details={"resource_id": record_id},
            )
        return record_inspection.task_view(
            task, record_id, sensitive_values=self.sensitive_values
        )

    def _pre_hamcp304_fingerprint(
        self, record_kind: str, record_id: str
    ) -> str | None:
        """The plan's fingerprint as its pre-HAMCP-304 view computed it.

        An acknowledgement recorded before HAMCP-304 bound that view. The
        same stored record still reproduces it; a changed record does not.
        """

        if record_kind != "change_plan":
            return None
        try:
            plan = self.repository.read_for_inspection(record_id)
        except ChangePlanStorageError:
            return None
        if plan is None:
            return None
        return record_inspection.plan_view(
            self, plan, record_id, pre_hamcp304=True
        )["record_fingerprint"]

    @staticmethod
    def _acknowledgement_projection(
        entry: dict[str, Any] | None,
        current_fingerprint: str | None,
        pre_hamcp304_fingerprint: Callable[[], str | None] | None = None,
    ) -> dict[str, Any]:
        if entry is None:
            return {"state": "unacknowledged", "classification": None,
                    "recorded_at": None, "history_count": 0}

        def reviewed(fingerprint: str | None) -> bool:
            return fingerprint is not None and hmac.compare_digest(
                entry["record_fingerprint"], fingerprint
            )

        state = (
            "revoked" if entry["action"] == "revoke"
            else "acknowledged"
            if reviewed(current_fingerprint)
            or (
                pre_hamcp304_fingerprint is not None
                and reviewed(pre_hamcp304_fingerprint())
            )
            # The record changed after review: the acknowledgement no longer
            # describes it, so the record warns again.
            else "stale"
        )
        return {
            "state": state,
            "classification": entry["classification"] if state == "acknowledged" else None,
            "recorded_at": entry["recorded_at"],
            "history_count": entry["history_count"],
        }

    def inspect_governance_record(
        self, *, record_kind: str, record_id: str
    ) -> dict[str, Any]:
        """Bounded metadata for one exact plan or task, refused or not."""

        view = self._inspection_record(record_kind, record_id)
        try:
            events = self.acknowledgements.read()
            entry = acknowledgement_ledger.current_entries(events).get(
                (record_kind, record_id)
            )
            # A decision whose audit event is not yet written is not in
            # effect; it is shown, never applied (R1-M3).
            audit_pending = any(
                (decision["body"]["record_kind"], decision["body"]["record_id"])
                == (record_kind, record_id)
                for decision in acknowledgement_ledger.pending_decisions(events)
            )
            ledger_status = "ok"
        except AcknowledgementStorageError:
            entry, audit_pending, ledger_status = None, False, "unavailable"
        view["acknowledgement"] = {
            **self._acknowledgement_projection(
                entry, view["record_fingerprint"],
                lambda: self._pre_hamcp304_fingerprint(record_kind, record_id),
            ),
            "audit_pending": audit_pending,
            "ledger_status": ledger_status,
        }
        view["payload_included"] = False
        return view

    def _acknowledgement_audit_enabled(self) -> bool:
        # A disabled logger reports success without writing; it is not an
        # audit destination (R1-M3).
        return (
            self.audit is not None
            and getattr(self.audit, "enabled", False) is True
            and bool(getattr(self.audit, "path", None))
        )

    def _acknowledgement_audit_usable(self) -> bool:
        """Whether the audit destination can take this decision's event.

        HAMCP-253 R2-M2: checked before the acknowledgement ledger is opened,
        so a destination known to be unusable changes no ledger state. The
        log and its lock are opened as the audit logger opens them, without
        writing; an existing target must be a regular file, so a directory
        or a pipe is refused without opening it. A later transient failure
        is still handled by the decision, audit and completion steps.
        """

        if not self._acknowledgement_audit_enabled():
            return False
        path = str(self.audit.path)
        for target, mode in ((path, "ab"), (path + ".lock", "a+b")):
            try:
                try:
                    if not stat.S_ISREG(os.stat(target).st_mode):
                        return False
                except FileNotFoundError:
                    pass
                with open(target, mode):
                    pass
            except (OSError, ValueError):
                return False
        return True

    def _acknowledgement_decision_status(
        self, events: list[dict[str, Any]], body: dict[str, Any]
    ) -> tuple[str, str | None]:
        """What ``body`` would do on top of the effective ``events``."""

        latest = acknowledgement_ledger.current_entries(events).get(
            (body["record_kind"], body["record_id"])
        )
        if body["action"] == "revoke":
            if latest is None:
                return "refused", "record_not_acknowledged"
            return ("no_op" if latest["action"] == "revoke" else "revoked"), None
        effective = self._acknowledgement_projection(
            latest, body["record_fingerprint"]
        )["state"]
        if (
            effective == "acknowledged"
            and latest["classification"] == body["classification"]
            and latest["reason"] == body["reason"]
        ):
            return "no_op", None
        return ("reclassified" if effective == "acknowledged" else "acknowledged"), None

    def _write_acknowledgement_decision_audit(
        self,
        events: list[dict[str, Any]],
        decision: dict[str, Any],
        *,
        reconciled: bool,
    ) -> bool:
        """Durably write the audit event of one decision entry, idempotently."""

        body = decision["body"]
        earlier = [
            event for event in events if event["sequence"] < decision["sequence"]
        ]
        status, _ = self._acknowledgement_decision_status(earlier, body)
        outcome = self._acknowledgement_outcome_body(
            status, None, body["record_kind"], body["record_id"], body["action"],
            body["classification"], body["record_fingerprint"],
            sequence=decision["sequence"],
        )
        record = self._acknowledgement_audit_record(
            outcome, None, body["principal"], body["reason"],
            reconciled=reconciled,
        )
        record["audit_event_id"] = acknowledgement_ledger.audit_event_id(decision)
        if not self._acknowledgement_audit_enabled():
            return False
        try:
            return self.audit.write_batch((record,)) == 1
        except Exception:
            return False

    def _reconcile_acknowledgement_audits(self, transaction: Any) -> None:
        """Record or refuse: a pending decision is never left behind silently.

        Runs inside the ledger transaction. Writing the same audit identifier
        again is a no-op in the audit log, so a decision whose audit event was
        written before a crash is completed without a duplicate.
        """

        for decision in acknowledgement_ledger.pending_decisions(transaction.events):
            if not self._write_acknowledgement_decision_audit(
                transaction.events, decision, reconciled=True
            ):
                raise AcknowledgementStorageError("acknowledgement_audit_pending")
            transaction.complete(decision, "recorded", self._timestamp())

    def _reconcile_acknowledgement_audits_at_start(self) -> None:
        try:
            if self.acknowledgements.token() is None or not (
                acknowledgement_ledger.pending_decisions(self.acknowledgements.read())
            ):
                return
            if not self._acknowledgement_audit_enabled():
                return
            with self.acknowledgements.transaction() as transaction:
                self._reconcile_acknowledgement_audits(transaction)
        except AcknowledgementStorageError:
            # Health reports the pending decision; the next writer retries.
            return
        finally:
            self._acknowledgement_health_memo = None

    def acknowledge_governance_record(
        self,
        *,
        record_kind: str,
        record_id: str,
        action: str,
        classification: str | None,
        reason: str,
        record_fingerprint: str,
        principal: str,
    ) -> dict[str, Any]:
        """One administrator acknowledgement, reclassification or revoke.

        Appends one ledger entry or refuses. The plan or task named is never
        written, and execution eligibility is never consulted or changed.
        """

        refusal: str | None = None
        view: dict[str, Any] | None = None
        if not isinstance(principal, str) or not (
            acknowledgement_ledger.ADMIN_PRINCIPAL.fullmatch(principal)
        ):
            refusal = "administrator_required"
        elif (
            record_kind not in acknowledgement_ledger.RECORD_KINDS
            or not isinstance(record_id, str)
            or not re.fullmatch(r"[a-f0-9]{32}", record_id)
        ):
            refusal = "record_identifier_invalid"
        elif action not in acknowledgement_ledger.ACTIONS:
            refusal = "action_invalid"
        elif (
            classification not in acknowledgement_ledger.CLASSIFICATIONS
            if action == "acknowledge"
            else classification is not None
        ):
            refusal = "classification_invalid"
        elif not isinstance(reason, str) or len(reason) > (
            acknowledgement_ledger.MAX_REASON_CHARS
        ):
            refusal = "reason_oversize"
        elif not acknowledgement_ledger.reason_shape_valid(reason):
            refusal = "reason_invalid"
        elif (
            lambda result: result.failed_closed or result.redaction_applied
        )(sanitize_untrusted_data(reason, known_secrets=self.sensitive_values)):
            # Never store a redacted or secret-bearing reason.
            refusal = "reason_contains_sensitive_value"
        elif not isinstance(record_fingerprint, str) or not re.fullmatch(
            r"[a-f0-9]{64}", record_fingerprint
        ):
            refusal = "record_fingerprint_stale"
        if refusal is None:
            try:
                view = self._inspection_record(record_kind, record_id)
            except GovernanceError:
                other = (
                    self.task_repository if record_kind == "change_plan"
                    else self.repository
                )
                try:
                    exists_as_other = (
                        other.read_for_inspection(record_id) is not None
                    )
                except (ChangePlanStorageError, ExecutionTaskStorageError):
                    # A stored but unreadable record of the other kind.
                    exists_as_other = True
                refusal = (
                    "record_kind_mismatch" if exists_as_other else "record_not_found"
                )
        if refusal is None and view is not None:
            if not view["readable"]:
                refusal = "record_unreadable"
            elif not view["acknowledgeable"]:
                refusal = "record_not_acknowledgeable"
            elif not hmac.compare_digest(
                view["record_fingerprint"], record_fingerprint
            ):
                refusal = "record_fingerprint_stale"
        if refusal is None and not self._acknowledgement_audit_usable():
            # R1-M3/R2-M2: no ledger change without a usable audit
            # destination.
            refusal = "audit_unavailable"
        if refusal is not None:
            return self._acknowledgement_outcome(
                "refused", refusal, record_kind, record_id, action,
                classification, record_fingerprint, principal, reason,
            )
        body = {
            "entry_type": acknowledgement_ledger.DECISION,
            "record_kind": record_kind,
            "record_id": record_id,
            "action": action,
            "classification": classification if action == "acknowledge" else None,
            "reason": reason,
            "record_fingerprint": record_fingerprint,
            "principal": principal,
            "recorded_at": self._timestamp(),
        }
        sequence: int | None = None
        decision: dict[str, Any] | None = None
        decision_audited: bool | None = None
        completed = False
        try:
            with self.acknowledgements.transaction() as transaction:
                self._reconcile_acknowledgement_audits(transaction)
                status, refusal = self._acknowledgement_decision_status(
                    transaction.events, body
                )
                if status in {"acknowledged", "reclassified", "revoked"}:
                    # Decision, then its audit event, then the completion
                    # that makes it effective (R1-M3).
                    try:
                        decision = transaction.append(body)
                    except AcknowledgementPersistenceUncertain as exc:
                        # R2-M3: the decision may persist and be reconciled
                        # later, so it is reported as pending, never refused.
                        decision = exc.candidate
                        raise
                    decision_audited = self._write_acknowledgement_decision_audit(
                        transaction.events, decision, reconciled=False
                    )
                    transaction.complete(
                        decision,
                        "recorded" if decision_audited else "abandoned",
                        self._timestamp(),
                    )
                    completed = True
                    if decision_audited:
                        sequence = decision["sequence"]
                    else:
                        status, refusal = "refused", "audit_write_failed"
        except AcknowledgementStorageError as exc:
            status, refusal, sequence = "refused", str(exc), None
            if decision is not None and not completed:
                # The decision is or may be stored, and its completion is
                # not known to be durable. Whichever completion was lost,
                # the next writer or start can still complete the decision
                # as recorded once its audit event is written (an uncertain
                # `abandoned` may vanish), so it is reported as pending,
                # never as refused or settled (R1-M3, R2-M3).
                status = "pending"
                refusal = "acknowledgement_audit_reconciliation_pending"
                sequence = decision["sequence"]
        finally:
            self._acknowledgement_health_memo = None
        return self._acknowledgement_outcome(
            status, refusal, record_kind, record_id, action, classification,
            record_fingerprint, principal, reason, sequence=sequence,
            # A decision's own audit event is its outcome audit; a failed
            # one is followed by a best-effort refusal audit.
            decision_audited=(
                decision_audited
                if decision is not None and (decision_audited or not completed)
                else None
            ),
        )

    def refuse_governance_record_acknowledgement(
        self, refusal: str, *, record_kind: Any, record_id: Any, principal: Any,
    ) -> dict[str, Any]:
        """Audit an Ingress request refused before its fields were trusted."""

        return self._acknowledgement_outcome(
            "refused", refusal, record_kind, record_id, None, None, None,
            principal, None,
        )

    @staticmethod
    def _acknowledgement_outcome_body(
        status: str,
        refusal: str | None,
        record_kind: Any,
        record_id: Any,
        action: Any,
        classification: Any,
        record_fingerprint: Any,
        *,
        sequence: int | None = None,
    ) -> dict[str, Any]:
        def known(value: Any, allowed: tuple[str, ...]) -> str | None:
            return value if value in allowed else None

        def matching(value: Any, pattern: str) -> str | None:
            return (
                value if isinstance(value, str) and re.fullmatch(pattern, value)
                else None
            )

        return {
            "status": status,
            "refusal_reason": refusal,
            "record_kind": known(record_kind, acknowledgement_ledger.RECORD_KINDS),
            "record_id": matching(record_id, r"[a-f0-9]{32}"),
            "action": known(action, acknowledgement_ledger.ACTIONS),
            "classification": known(
                classification, acknowledgement_ledger.CLASSIFICATIONS
            ),
            "record_fingerprint": matching(record_fingerprint, r"[a-f0-9]{64}"),
            "ledger_sequence": sequence,
            "record_written": False,
            "home_assistant_calls": 0,
            "execution_eligibility_changed": False,
        }

    @staticmethod
    def _acknowledgement_audit_record(
        outcome: dict[str, Any],
        refusal: str | None,
        principal: Any,
        reason: Any,
        *,
        reconciled: bool = False,
    ) -> dict[str, Any]:
        status = outcome["status"]
        return AuditRecord(
            request_id=uuid.uuid4().hex,
            tool_name=None,
            capability_classification="ingress_record_acknowledgement",
            operation_category="governance_record_acknowledgement",
            access=(
                "refused" if status in {"refused", "pending"} else "governance_write"
            ),
            authenticated=refusal != "administrator_required",
            caller_id=(
                principal
                if isinstance(principal, str)
                and acknowledgement_ledger.ADMIN_PRINCIPAL.fullmatch(principal)
                else None
            ),
            # The reason text stays in the ledger; audit records its length
            # only.
            parameters={
                key: outcome[key]
                for key in (
                    "record_kind", "record_id", "action",
                    "classification", "record_fingerprint",
                    "ledger_sequence",
                )
            } | {
                "reason_length": (
                    len(reason) if isinstance(reason, str) else None
                ),
                # Written by reconciliation after an interrupted request.
                "audit_reconciled": reconciled,
            },
            result_status=status,
            error_code=refusal,
            resource_ids=(
                {"record_id": outcome["record_id"]}
                if outcome["record_id"] else {}
            ),
            event="governance_record_acknowledgement",
        ).as_dict()

    def _acknowledgement_outcome(
        self,
        status: str,
        refusal: str | None,
        record_kind: Any,
        record_id: Any,
        action: Any,
        classification: Any,
        record_fingerprint: Any,
        principal: Any,
        reason: Any,
        *,
        sequence: int | None = None,
        decision_audited: bool | None = None,
    ) -> dict[str, Any]:
        outcome = self._acknowledgement_outcome_body(
            status, refusal, record_kind, record_id, action, classification,
            record_fingerprint, sequence=sequence,
        )
        if decision_audited is not None:
            audited = decision_audited
        elif not self._acknowledgement_audit_enabled():
            # A disabled logger reports success without writing.
            audited = False
        else:
            try:
                audited = self.audit.write(
                    self._acknowledgement_audit_record(
                        outcome, refusal, principal, reason
                    )
                ) is True
            except Exception:
                audited = False
        # True only when an audit event for this request is durably written.
        outcome["audit_recorded"] = audited
        return outcome

    def stuck_governance_records(self) -> dict[str, Any]:
        """Projection-failed plans and manual-review tasks with their state.

        HAMCP-738 D1a (J-D1a): on the event loop a stale projection index is
        never replaced by a read of every stored plan, and this list never
        starts the rebuild job: it stays write-free. The plans are then not
        listed, and ``projection_failed_plans_status`` says why: "rebuilding"
        while the background job runs, otherwise "stale" (the next plan list
        rebuilds it). Without a running loop the stored plans are read, as
        before.
        """

        # HAMCP-768 D1h (M6): stale by the one currency predicate, which
        # ``_acknowledgement_health`` uses too, so the loop never reaches its
        # read of every stored plan. One decision per call (761 R1-03): the
        # index may go stale between two observations.
        current = self._projection_index_current()
        if not current and _on_running_loop():
            status = (
                "rebuilding" if self.projection_rebuild_job() is not None
                else "stale"
            )
            records = self._acknowledgement_health(
                storage_read_only=True, unlisted_plans=True
            )
            records["projection_failed_plans_status"] = status
            return records
        return self._acknowledgement_health(
            storage_read_only=True, index_current=current
        )

    def _acknowledgement_health(
        self, *, storage_read_only: bool = False, unlisted_plans: bool = False,
        index_current: bool | None = None,
    ) -> dict[str, Any]:
        # HAMCP-768 D1h: the screen and the memo key use one context.
        ctx = self._capture_validation_context()
        if unlisted_plans:
            # HAMCP-738 D1a: the stale-index stuck list on the loop.
            # HAMCP-768 D1h (H4): no plan is read, so no lifecycle write.
            plan_ids = []
        elif not storage_read_only:
            # A navigation rebuild since the last projection pass leaves the
            # index stale; refresh it the same way the read paths do.
            self._ensure_projection_index_current(invalidate_health=False)
            plan_ids = sorted(self._projection_failure_index)
        elif (
            self._projection_index_current() if index_current is None
            else index_current
        ):
            plan_ids = sorted(self._projection_failure_index)
        else:
            # The Ingress list never rebuilds an index: a rebuild quarantines
            # corrupt records (R1-M1). Read the plans as stored instead.
            # HAMCP-768 D1h (H4): validation only, never a lifecycle write.
            plan_ids = sorted(
                plan.plan_id
                for plan in self.repository.read_all_for_inspection()
                if self._projection_failure_or_gap(plan, ctx.values)
                is not None
            )
        plan_ids = sorted({*plan_ids, *self._storage_gaps()})
        try:
            task_ids = sorted(self.task_repository.manual_review_task_ids())
            task_index_status = "ok"
        except ExecutionTaskStorageError:
            # Task storage health already reports the failure.
            task_ids, task_index_status = [], "unavailable"
        try:
            token = self.acknowledgements.token()
        except AcknowledgementStorageError:
            token = "unavailable"
        key = (
            token, self.repository.generation, self.task_repository.generation,
            tuple(plan_ids), tuple(task_ids), ctx.digest,
        )
        memo = self._acknowledgement_health_memo
        if memo is not None and memo[0] == key:
            return deepcopy(memo[1])
        try:
            events = self.acknowledgements.read()
            entries = acknowledgement_ledger.current_entries(events)
            ledger_status = "ok"
        except AcknowledgementStorageError:
            # An unreadable ledger acknowledges nothing: every record warns.
            events, entries, ledger_status = [], {}, "unavailable"

        def bucket(kind: str, ids: list[str]) -> dict[str, Any]:
            groups: dict[str, list[str]] = {
                "unacknowledged": [], "historical_record": [], "current_defect": [],
            }
            stale = unrecognized = 0
            for record_id in ids:
                if record_inspection.screened_record_id(
                    record_id, ctx.values
                ) is None:
                    # A stored identifier that is not a record ID, or that
                    # holds a sensitive value, is counted and never listed.
                    unrecognized += 1
                    continue
                entry = entries.get((kind, record_id))
                state = "unacknowledged"
                classification = None
                if entry is not None and entry["action"] == "acknowledge":
                    try:
                        current = self._inspection_record(kind, record_id)[
                            "record_fingerprint"
                        ]
                    except Exception:
                        current = None
                    projected = self._acknowledgement_projection(
                        entry, current,
                        lambda: self._pre_hamcp304_fingerprint(kind, record_id),
                    )
                    state, classification = projected["state"], projected["classification"]
                    stale += state == "stale"
                groups[
                    classification if state == "acknowledged" else "unacknowledged"
                ].append(record_id)
            limit = record_inspection.MAX_HEALTH_ACKNOWLEDGEMENT_IDS
            return {
                "unacknowledged_count": len(groups["unacknowledged"]) + unrecognized,
                "unrecognized_identifier_count": unrecognized,
                "acknowledged_historical_count": len(groups["historical_record"]),
                "acknowledged_current_defect_count": len(groups["current_defect"]),
                "stale_acknowledgement_count": stale,
                "unacknowledged_ids": groups["unacknowledged"][:limit],
                "acknowledged_historical_ids": groups["historical_record"][:limit],
                "acknowledged_current_defect_ids": groups["current_defect"][:limit],
                "ids_truncated": any(len(group) > limit for group in groups.values()),
            }

        result = {
            "model": acknowledgement_ledger.MODEL,
            "ledger_status": ledger_status,
            "ledger_entry_count": len(events),
            # Decisions whose audit event is not yet written, and decisions
            # that never took effect because it could not be (R1-M3).
            **acknowledgement_ledger.audit_counts(events),
            "manual_review_index_status": task_index_status,
            "projection_failed_plans": bucket("change_plan", plan_ids),
            "manual_review_tasks": bucket("execution_task", task_ids),
            "acknowledgement_affects_execution": False,
        }
        self._acknowledgement_health_memo = (key, deepcopy(result))
        return result

    def _apply_acknowledgement_health(self, summary: dict[str, Any]) -> None:
        """Only unacknowledged stuck records warn; raw counts stay unchanged."""

        try:
            block = self._acknowledgement_health()
        except Exception:
            # Fail toward warning: raw counts and the original warning stand.
            summary["record_acknowledgement"] = {
                "model": acknowledgement_ledger.MODEL,
                "ledger_status": "unavailable",
                "acknowledgement_affects_execution": False,
            }
            summary["manual_review_warning"] = (
                "one_or_more_execution_tasks_require_manual_review"
                if summary.get("execution_tasks", {}).get("tasks_manual_review")
                else None
            )
            return
        summary["record_acknowledgement"] = block
        plans, tasks = block["projection_failed_plans"], block["manual_review_tasks"]

        def total(bucket: dict[str, Any]) -> int:
            return (
                bucket["unacknowledged_count"]
                + bucket["acknowledged_historical_count"]
                + bucket["acknowledged_current_defect_count"]
            )

        # The raw counts come from the cached build. If the acknowledgement
        # view saw a different record set, it cannot clear the warning.
        raw_plans = summary.get("projection_failure_count") or 0
        raw_tasks = summary.get("execution_tasks", {}).get("tasks_manual_review") or 0
        block["counts_consistent"] = (
            total(plans) == raw_plans and total(tasks) == raw_tasks
        )
        summary["projection_failure_warning"] = (
            "one_or_more_governance_plans_could_not_be_projected"
            if plans["unacknowledged_count"]
            or (raw_plans and total(plans) != raw_plans)
            else None
        )
        summary["manual_review_warning"] = (
            "one_or_more_execution_tasks_require_manual_review"
            if tasks["unacknowledged_count"]
            or (raw_tasks and total(tasks) != raw_tasks)
            else None
        )

    def health_summary(
        self,
        *,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
    ) -> dict[str, Any]:
        """Return live health over a generation-bound persisted aggregate."""

        started = time.monotonic()
        plan_metrics = self.repository.navigation_metrics()
        task_metrics = self.task_repository.navigation_metrics()
        key = (
            self.repository.generation,
            self.task_repository.generation,
        )
        cache_rebuilt = False
        if self._health_cache_needs_rebuild(key):
            self._health_cache = self._build_health_summary(
                include_provider_health=False
            )
            self._health_cache_rebuild_count += 1
            cache_rebuilt = True
        else:
            self._health_cache_hit_count += 1
        return self._health_summary_overlay(
            started=started,
            plan_metrics=plan_metrics, task_metrics=task_metrics,
            cache_rebuilt=cache_rebuilt,
            home_assistant_status=home_assistant_status,
            home_assistant_websocket_status=home_assistant_websocket_status,
        )

    def _health_cache_needs_rebuild(self, key: tuple[int, int]) -> bool:
        now = self.now()
        return (
            self._health_cache is None
            or self._health_cache_key != key
            or self._health_cache_built_at is None
            or now < self._health_cache_built_at
            or (
                self._health_cache_deadline is not None
                and now >= self._health_cache_deadline
            )
            or self._health_cache_has_lifecycle_provider
            != (self.lifecycle_gateway is not None)
            # HAMCP-768 D1h: an aggregate built under another context.
            or not self._context_current(self._health_cache_context)
        )

    async def async_health_summary(
        self,
        *,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
        deep_storage_audit: bool = False,
    ) -> dict[str, Any]:
        """Build public health without monopolizing the loop on safety scans.

        Only the pure detector sees detached records in the worker. Lifecycle
        resolution, repository writes and cache publication stay on the owner
        loop. Cancellation abandons publication, never the single-worker bound.
        Every record is still read and digested on every call. The safety
        detector is skipped for a record whose exact bytes already passed it
        in this process, and a terminal record's decode and projection are
        reused only for byte-identical input (HAMCP-097).
        ``deep_storage_audit`` discards every cached verdict and derived entry
        first and re-validates and re-decodes every record.

        While the startup historical validation is still running, a call waits
        at most ``historical_validation_wait_seconds`` for it. If it is still
        running then, the call answers with ``historical_validation.state ==
        "in_progress"`` and every history-derived field explicitly pending.
        A deep audit always waits for it and then rescans everything.
        """
        requested_at = time.monotonic()
        job = self._historical_validation_job
        if job is not None and not job.done():
            if deep_storage_audit:
                await asyncio.wait({job})
            else:
                await asyncio.wait(
                    {job}, timeout=self.historical_validation_wait_seconds
                )
                if not job.done():
                    return self._historical_validation_pending_summary(
                        requested_at
                    )
        result = await self._async_health_scan(
            requested_at=requested_at,
            home_assistant_status=home_assistant_status,
            home_assistant_websocket_status=home_assistant_websocket_status,
            deep_storage_audit=deep_storage_audit,
        )
        assert result is not None
        return result

    def start_historical_validation(self) -> asyncio.Task[None]:
        """Launch the startup historical validation once, in the background.

        It performs the same snapshot and safety-detector pass as a health
        call and prewarms only write-free terminal projections. It never
        resolves a lifecycle transition that would persist, so it makes no
        lifecycle write; such a plan is left to the next health call. Like
        every health scan it still quarantines a corrupt record it meets,
        and reports how many it quarantined.
        """
        if self._historical_validation_job is None:
            self._historical_validation_quarantine_baseline = (
                dict(self.repository.quarantine_outcomes),
                dict(self.task_repository.quarantine_outcomes),
            )
            self._historical_validation.update(
                state="in_progress", trigger="startup"
            )
            self._historical_validation_job = asyncio.create_task(
                self._run_historical_validation(),
                name="governance-historical-validation",
            )
        return self._historical_validation_job

    async def _run_historical_validation(self) -> None:
        started = time.monotonic()
        state = self._historical_validation
        try:
            outcome = await self._async_health_scan(
                requested_at=started, warmup=True
            )
        except asyncio.CancelledError:
            state.update(state="cancelled")
            raise
        except GovernanceError as exc:
            state.update(
                state="failed",
                failure_category=(
                    "superseded"
                    if exc.details.get("reason") == "health_snapshot_superseded"
                    else exc.code.value
                ),
            )
        except Exception as exc:
            state.update(state="failed", failure_category=client_error_category(exc))
        else:
            assert outcome is not None
            state.update(state="complete", **outcome)
        finally:
            state["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 3)
            state["quarantine_outcomes"] = self._historical_validation_quarantine()

    def _historical_validation_quarantine(self) -> dict[str, dict[str, int]]:
        """Quarantine outcomes since validation started, by outcome and kind.

        Counts plan and task records that were moved to quarantine, removed
        when the move failed, or left in place because both failed, while
        the validation ran, whichever caller met them.
        """
        current = (
            self.repository.quarantine_outcomes,
            self.task_repository.quarantine_outcomes,
        )
        baseline = self._historical_validation_quarantine_baseline or current
        return {
            outcome: {
                kind: now[outcome] - base[outcome]
                for kind, now, base in zip(("plans", "tasks"), current, baseline)
            }
            for outcome in ("moved", "removed", "failed")
        }

    def _historical_validation_health(self) -> dict[str, Any]:
        """Bounded state and counts only; never paths or record content.

        The validation never persists a lifecycle transition. ``writes`` is
        ``corrupt_record_quarantine`` only when a quarantine move or removal
        completed, with those counts in ``quarantined_records``. A record
        whose move and removal both failed is not a write: it is counted in
        ``quarantine_failures`` and makes ``failed_writes``
        ``corrupt_record_quarantine``. Counts freeze when validation ends.
        """
        outcomes = (
            self._historical_validation["quarantine_outcomes"]
            or self._historical_validation_quarantine()
        )
        completed = {
            kind: outcomes["moved"][kind] + outcomes["removed"][kind]
            for kind in ("plans", "tasks")
        }
        failed = dict(outcomes["failed"])
        return {
            **self._historical_validation,
            "scope": "startup_background",
            "writes": (
                "corrupt_record_quarantine" if any(completed.values()) else "none"
            ),
            "failed_writes": (
                "corrupt_record_quarantine" if any(failed.values()) else "none"
            ),
            "lifecycle_writes": "none",
            "quarantined_records": completed,
            "quarantine_failures": failed,
            "quarantine_outcomes": {
                outcome: dict(counts) for outcome, counts in outcomes.items()
            },
            "wait_budget_ms": round(
                self.historical_validation_wait_seconds * 1000.0, 3
            ),
        }

    def _historical_validation_pending_summary(
        self, requested_at: float
    ) -> dict[str, Any]:
        """Truthful governance health while startup validation is running.

        No history-derived value is reported: each such field is ``None`` and
        named in ``pending_fields``. Only process-live state and build-time
        constants (which no record can change) are filled in.
        """
        static = set(_HEALTH_STATIC_FIELDS)
        if self.f3_runtime is None:
            # Without a runtime this is the fixed "unavailable" descriptor.
            static.add("f3")
        pending = sorted(
            set(self._health_summary_fields) - _HEALTH_PENDING_LIVE_FIELDS
            - static
        )
        summary: dict[str, Any] = {field: None for field in pending}
        for field in sorted(static):
            summary[field] = deepcopy(self._health_cache[field])
        summary["status"] = "pending"
        summary["pending_reason"] = "historical_validation_in_progress"
        summary["pending_fields"] = pending
        summary["historical_validation"] = {
            **self._historical_validation_health(),
            "waited_ms": round((time.monotonic() - requested_at) * 1000.0, 3),
        }
        summary["active_apply_operations"] = sum(
            lock.locked() for lock in self._target_locks.values()
        )
        summary["plan_store_scaling"] = {
            "authorization_source": "persisted_records",
            "derived_state_role": "navigation_and_status_only",
            "safety_verdict_cache": self._safety_verdict_health(),
            "incremental_health_index": self._health_incremental_health(),
        }
        return summary

    def _health_lifecycle_would_persist(self, plan: ChangePlan) -> bool:
        """Whether ``_resolve_lifecycle`` would write this plan now."""
        return bool(
            self._plan_expiration_applies(plan)
            or self._terminal_challenge_requires_invalidation(plan)
            or self._challenge_has_expired(plan)
        )

    async def _async_health_scan(
        self,
        *,
        requested_at: float,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
        deep_storage_audit: bool = False,
        warmup: bool = False,
    ) -> dict[str, Any] | None:
        """One serialized health scan; ``warmup`` is the write-free startup run."""
        phases = {
            "historical_validation_wait_ms": (
                0.0 if warmup else (time.monotonic() - requested_at) * 1000.0
            ),
            "reader_wait_ms": 0.0, "abandoned_worker_wait_ms": 0.0,
            "snapshot_ms": 0.0, "validation_wait_ms": 0.0,
            "worker_elapsed_ms": 0.0, "projection_ms": 0.0,
            "assembly_ms": 0.0, "overlay_ms": 0.0,
        }
        lock_requested = time.monotonic()
        async with self._health_read_lock:
            phases["reader_wait_ms"] = (time.monotonic() - lock_requested) * 1000.0
            phase_started = time.monotonic()
            previous = self._health_validation_job
            if previous is not None:
                try:
                    await asyncio.shield(previous)
                except Exception:
                    # Discard only the abandoned job's failure, without its text.
                    # Fresh validation below still propagates its own failures;
                    # caller cancellation (BaseException) must not be swallowed.
                    self._safety_verdict_invalidate()
                finally:
                    if previous.done():
                        self._health_validation_job = None
            phases["abandoned_worker_wait_ms"] = (
                time.monotonic() - phase_started
            ) * 1000.0
            started = time.monotonic()
            phase_started = started
            # Even a warm aggregate is not evidence of today's durable health.
            # Collect/decode once per call and share it with every projection.
            plan_metrics = self.repository.navigation_metrics(validated=True)
            task_metrics = self.task_repository.navigation_metrics(validated=True)
            self._health_cache_key = None
            built_at = self.now()
            # HAMCP-768 D1h: every verdict, key and publish of this scan uses
            # this one context.
            ctx = self._capture_validation_context()
            fence = None
            corruption_before = (self.repository.corruption_count, self.task_repository.corruption_count)
            # While this scan holds its fence, F3 recovery defers (boundedly)
            # only its idle historical-cursor write; real writes still move it.
            fence_holder = self.f3_runtime
            if fence_holder is not None:
                fence_holder._enter_health_fence()
            try:
                sources = [
                    (ErrorCode.CHANGE_PLAN_STORAGE_ERROR, self.repository._directory_token),
                    (ErrorCode.EXECUTION_TASK_STORAGE_ERROR, self.task_repository._directory_token),
                ]
                if self.f3_runtime is not None:
                    sources.extend(self.f3_runtime._health_fence_sources()[2:])
                fence = HealthScanFence(tuple(sources))
                deep = bool(deep_storage_audit) and not warmup
                if deep:
                    # A deep audit re-derives everything from fresh decodes.
                    self._health_incremental_discard()
                try:
                    evidence: dict[str, PlanRecordEvidence] = {}
                    plans = await self.repository.collect_health(
                        checkpoint=fence.check,
                        watch=lambda path: fence.watch(path, code=ErrorCode.CHANGE_PLAN_STORAGE_ERROR),
                        evidence=evidence, reuse_terminal=not deep,
                        moved=fence_follows(fence, 0))
                except (GovernanceError, ChangePlanStorageError):
                    raise
                except Exception as exc:
                    raise ChangePlanStorageError("Governance health collection failed") from exc
                plan_generation = self.repository.generation
                try:
                    task_evidence: dict[str, PlanRecordEvidence] = {}
                    tasks = await self.task_repository.collect_health(
                        checkpoint=fence.check, watch=fence.watch,
                        evidence=task_evidence, reuse_terminal=not deep,
                        moved=fence_follows(fence, 1))
                except (GovernanceError, ExecutionTaskStorageError):
                    raise
                except Exception as exc:
                    raise ExecutionTaskStorageError("Execution-task health collection failed") from exc
                task_generation = self.task_repository.generation
                fence.check()
                self._require_health_generations(plan_generation, task_generation)
                phases["snapshot_ms"] = (time.monotonic() - phase_started) * 1000.0
                phase_started = time.monotonic()
                pending, verdict_run = self._safety_verdict_lookup(
                    plans, evidence, ctx, deep=deep
                )
                # The job is always submitted, even when every verdict hit, so
                # the single-worker drain and cancellation contract is unchanged.
                job = asyncio.create_task(asyncio.to_thread(
                    _validate_health_records,
                    [plan for plan, _proof in pending], ctx.values,
                ))
                self._health_validation_job = job
                job.add_done_callback(lambda completed: (
                    completed.exception() if not completed.cancelled() else None
                ))
                try:
                    phases["worker_elapsed_ms"], unsafe = (
                        await asyncio.shield(job)
                    )
                except Exception:
                    # A failed scan proves nothing about any cached verdict.
                    self._safety_verdict_invalidate()
                    # HAMCP-768 D1h (C1): a failure under a moved context is
                    # the superseded refusal, not a verdict on the plan; the
                    # next call validates under the new context.
                    self._require_context(ctx)
                    raise
                finally:
                    if job.done():
                        self._health_validation_job = None
                # D1h checkpoint (a): no verdict is stored under a moved context.
                self._require_context(ctx)
                self._safety_verdict_store(plans, pending, verdict_run, unsafe)
                phases["validation_wait_ms"] = (time.monotonic() - phase_started) * 1000.0
                # Detect in-place movement before the owner can persist expiry.
                await fence.verify_files()
                # D1h checkpoint (b): with no plans, the last guard before
                # assembly publishes.
                self._require_context(ctx)
                phase_started = time.monotonic()
                resolved: list[ChangePlan] = []
                failures: list[tuple[ChangePlan, ErrorCode]] = []
                context = ctx.digest
                task_proofs = {
                    task.task_id: _health_record_proof(task_evidence.get(task.task_id))
                    for task in tasks
                }
                plan_tasks = {
                    task.plan_id: task_proofs[task.task_id] for task in tasks
                }
                incremental = {
                    "mode": (
                        "startup_validation" if warmup
                        else "deep_rescan" if deep else "incremental"
                    ),
                    "projection_hits": 0, "projection_misses": 0,
                    "projection_invalidations": 0, "assembly": "rebuilt",
                    "actionable_hits": 0, "actionable_misses": 0,
                }
                deferred = 0
                gaps = self._storage_gaps()
                for plan in plans:
                    await asyncio.sleep(0)
                    # D1h checkpoint (c): before this plan's memo and lifecycle.
                    self._require_context(ctx)
                    fence.check()
                    self._require_health_generations(plan_generation, task_generation)
                    # HAMCP-829: its task is unusable, or the plan is unsafe.
                    gap = gaps.get(plan.plan_id) or (
                        ErrorCode.CHANGE_PLAN_STORAGE_ERROR
                        if plan.plan_id in unsafe else None
                    )
                    if gap is not None:
                        self._health_projection_memo.pop(plan.plan_id, None)
                        failures.append((plan, gap))
                        continue
                    proof = _health_record_proof(evidence.get(plan.plan_id))
                    key = (
                        (proof, plan_tasks.get(plan.plan_id, ("absent",)), context)
                        if proof is not None and is_terminal_plan(plan)
                        and plan_tasks.get(plan.plan_id, ("absent",)) is not None
                        else None
                    )
                    memo = self._health_projection_memo.get(plan.plan_id)
                    if not deep and key is not None and memo is not None and memo[0] == key:
                        # Same exact plan and task bytes: replay the identical
                        # outcome, including its classified-outcome counters.
                        code = memo[1]
                        for category in memo[2]:
                            METRICS.record_classified_outcome(category)
                        incremental["projection_hits"] += 1
                    else:
                        if memo is not None:
                            del self._health_projection_memo[plan.plan_id]
                            incremental["projection_invalidations"] += 1
                        if warmup and self._health_lifecycle_would_persist(plan):
                            # The background run never persists; the next
                            # health call resolves (and may persist) it.
                            deferred += 1
                            continue
                        incremental["projection_misses"] += 1
                        with capture_classified_outcomes() as categories:
                            try:
                                if plan.policy_decision is not None:
                                    self._require_projection_policy_snapshot(plan)
                                # HAMCP-768 D1h: a fresh scan, on a 171 hit
                                # or miss alike, before any transition write.
                                self._resolve_lifecycle(
                                    plan,
                                    before_persist=lambda plan=plan: (
                                        self._before_lifecycle_write(
                                            plan, ctx,
                                            lambda plan=plan: self._health_record_unmoved(
                                                fence, plan),
                                        )
                                    ),
                                )
                            except GovernanceError as exc:
                                if (
                                    exc.code not in PLAN_PROJECTION_FAILURE_CODES
                                    and not self._is_plan_gap(plan.plan_id, exc)
                                ):
                                    raise
                                code = exc.code
                            else:
                                code = None
                        if warmup and self.repository.generation != plan_generation:
                            raise RuntimeError("historical validation must not persist")
                        if key is not None and self.repository.generation == plan_generation:
                            # Terminal and nothing persisted: the outcome is a
                            # pure function of the keyed bytes and context.
                            self._health_projection_memo[plan.plan_id] = (
                                key, code, tuple(categories))
                    if code is None:
                        resolved.append(plan)
                    else:
                        failures.append((plan, code))
                    if self.repository.generation != plan_generation:
                        # Only this synchronous owner section may persist this
                        # plan's expiry; no other loop task runs until the yield.
                        path = self.repository._path_for_plan(plan)
                        fence.files[path] = fence.stamp(path)
                        fence.tokens = (self.repository._directory_token(), *fence.tokens[1:])
                        plan_generation = self.repository.generation
                        # The decoded object now differs from its old bytes.
                        self.repository.health_record_memo.forget(str(path))
                        self._health_projection_memo.pop(plan.plan_id, None)
                        evidence.pop(plan.plan_id, None)
                fence.check()
                self._require_health_generations(plan_generation, task_generation)
                seen_plans = {plan.plan_id for plan in plans}
                for plan_id in [item for item in self._health_projection_memo if item not in seen_plans]:
                    del self._health_projection_memo[plan_id]
                    incremental["projection_invalidations"] += 1
                phases["projection_ms"] = (time.monotonic() - phase_started) * 1000.0
                phase_started = time.monotonic()
                resolved, failures = self._with_storage_gaps(resolved, failures)
                failures.sort(key=lambda item: item[0].plan_id)
                if warmup:
                    return self._historical_validation_finish(
                        fence, plans, tasks, evidence, task_proofs, resolved,
                        failures, deferred, incremental,
                        plan_generation, task_generation, built_at, ctx,
                    )
                fingerprint = self._health_assembly_fingerprint(
                    plans, evidence, tasks, task_proofs, failures,
                    plan_generation, task_generation, ctx,
                )
                if not deep and self._health_assembly_reusable(fingerprint):
                    self._health_assembly_restore(ctx)
                    incremental["assembly"] = "reused"
                else:
                    self._health_assembly_memo = None
                    self._health_cache = self._build_health_summary(
                        include_provider_health=False,
                        resolved_history=(resolved, failures),
                        captured_plan_generation=plan_generation,
                        captured_built_at=built_at, collected_tasks=tasks,
                        actionable_keys=self._health_actionable_keys(
                            plans, evidence, tasks, task_proofs, ctx),
                        ctx=ctx,
                    )
                    self._health_cache_rebuild_count += 1
                    self._health_assembly_remember(fingerprint)
                    incremental["actionable_hits"] = self._health_actionable_run["hits"]
                    incremental["actionable_misses"] = self._health_actionable_run["misses"]
                assembled = self._health_cache
                phases["assembly_ms"] = (time.monotonic() - phase_started) * 1000.0
                self._health_incremental_record(incremental)
                phase_started = time.monotonic()
                f3 = None
                f3_operations: dict[str, dict[str, int]] = {}
                if self.f3_runtime is not None:
                    f3 = await self.f3_runtime.async_health(
                        tasks=tasks, plans={plan.plan_id: plan for plan in plans}, fence=fence,
                        operation_counts=f3_operations)
                else:
                    await fence.verify_files()
                # D1h checkpoint (e): after the last await before the overlay.
                self._require_context(ctx)
                fence.check()
                self._require_health_generations(plan_generation, task_generation)
                # 761 R1-04: a projection publish during the await withdrew
                # the assembled aggregate; never overlay another one.
                if self._health_cache is not assembled:
                    HealthScanFence.superseded(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
                phases["overlay_ms"] = (time.monotonic() - phase_started) * 1000.0
                result = self._health_summary_overlay(
                    started=started, plan_metrics=plan_metrics, task_metrics=task_metrics,
                    cache_rebuilt=True,
                    home_assistant_status=home_assistant_status,
                    home_assistant_websocket_status=home_assistant_websocket_status,
                    phase_elapsed_ms=phases, collected_f3=f3,
                    f3_operations=f3_operations, validated=True,
                )
                fence.check()
                self._require_health_generations(plan_generation, task_generation)
                # D1h checkpoint (f): nothing leaves under a moved context.
                self._require_context(ctx)
                return result
            except ValidationContextSuperseded:
                # Verdicts under the old digest can never hit again.
                self._health_cache_key = None
                self._safety_verdict_invalidate()
                raise _validation_context_refusal() from None
            except (PlanHealthSnapshotSuperseded, TaskHealthSnapshotSuperseded) as exc:
                self._health_cache_key = None
                HealthScanFence.superseded(
                    ErrorCode.CHANGE_PLAN_STORAGE_ERROR
                    if isinstance(exc, PlanHealthSnapshotSuperseded)
                    else ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            except (ChangePlanStorageError, ExecutionTaskStorageError) as exc:
                self._health_cache_key = None
                self._safety_verdict_invalidate()
                self._health_incremental_discard()
                if fence is not None and corruption_before == (self.repository.corruption_count, self.task_repository.corruption_count):
                    fence.check_after_failure()
                if isinstance(exc, ExecutionTaskStorageError) and self.f3_runtime is not None:
                    self.f3_runtime._readiness_fault("health")
                raise GovernanceError(
                    ErrorCode.CHANGE_PLAN_STORAGE_ERROR if isinstance(exc, ChangePlanStorageError)
                    else ErrorCode.EXECUTION_TASK_STORAGE_ERROR) from exc
            except GovernanceError as exc:
                self._health_cache_key = None
                if exc.details.get("reason") != "health_snapshot_superseded":
                    self._safety_verdict_invalidate()
                    self._health_incremental_discard()
                if (exc.code == ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                        and exc.details.get("reason") != "health_snapshot_superseded"
                        and self.f3_runtime is not None):
                    self.f3_runtime._readiness_fault("health")
                raise
            except Exception:
                # An unexpected failure proves nothing about derived entries.
                self._health_cache_key = None
                self._health_incremental_discard()
                raise
            except BaseException:
                self._health_cache_key = None
                raise
            finally:
                if fence_holder is not None:
                    fence_holder._exit_health_fence()

    def _health_record_unmoved(
        self, fence: HealthScanFence, plan: ChangePlan
    ) -> None:
        """HAMCP-768 D1h: the scan's fence and this record's own stamp are
        unchanged, or the scan is superseded."""

        fence.check()
        path = self.repository._path_for_plan(plan)
        if path not in fence.files or fence.stamp(path) != fence.files[path]:
            HealthScanFence.superseded(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)

    def _historical_validation_finish(
        self,
        fence: HealthScanFence,
        plans: list[ChangePlan],
        tasks: list[ExecutionTask],
        evidence: dict[str, PlanRecordEvidence],
        task_proofs: dict[str, tuple[str, tuple[int, int, int], str] | None],
        resolved: list[ChangePlan],
        failures: list[tuple[ChangePlan, ErrorCode]],
        deferred: int,
        incremental: dict[str, Any],
        plan_generation: int,
        task_generation: int,
        built_at: datetime,
        ctx: ValidationContext,
    ) -> dict[str, Any]:
        """Prewarm assembly only when every plan was projected write-free."""
        prewarmed = False
        if deferred == 0:
            fingerprint = self._health_assembly_fingerprint(
                plans, evidence, tasks, task_proofs, failures,
                plan_generation, task_generation, ctx,
            )
            self._health_assembly_memo = None
            # HAMCP-768 D1h: publish only under the current context; there
            # is no await from here to the assignment.
            self._require_context(ctx)
            self._health_cache = self._build_health_summary(
                include_provider_health=False,
                resolved_history=(resolved, failures),
                captured_plan_generation=plan_generation,
                captured_built_at=built_at, collected_tasks=tasks,
                actionable_keys=self._health_actionable_keys(
                    plans, evidence, tasks, task_proofs, ctx),
                ctx=ctx,
            )
            self._health_cache_rebuild_count += 1
            self._health_assembly_remember(fingerprint)
            incremental["actionable_hits"] = self._health_actionable_run["hits"]
            incremental["actionable_misses"] = self._health_actionable_run["misses"]
            prewarmed = self._health_assembly_memo is not None
        else:
            incremental["assembly"] = "deferred"
        fence.check()
        self._require_health_generations(plan_generation, task_generation)
        self._health_incremental_record(incremental)
        return {
            "plans_validated": len(plans), "tasks_collected": len(tasks),
            "deferred_lifecycle_plans": deferred,
            "assembly_prewarmed": prewarmed,
        }

    def _health_assembly_fingerprint(
        self,
        plans: list[ChangePlan],
        evidence: dict[str, PlanRecordEvidence],
        tasks: list[ExecutionTask],
        task_proofs: dict[str, tuple[str, tuple[int, int, int], str] | None],
        failures: list[tuple[ChangePlan, ErrorCode]],
        plan_generation: int,
        task_generation: int,
        ctx: ValidationContext,
    ) -> tuple[Any, ...] | None:
        """Exact assembly input, or ``None`` when any record lacks byte proof.

        Quarantine state is input too: a quarantined task file makes its
        plan's ``get_for_plan`` refuse without touching any tracked record,
        so the quarantine listings and the repositories' quarantine
        generations (bumped by every quarantine and restoration) are part of
        the fingerprint, and an unknown listing forbids reuse.
        """
        plan_quarantine = self.repository.quarantine_listing()
        task_quarantine = self.task_repository.quarantine_listing()
        if plan_quarantine is None or task_quarantine is None:
            return None
        plan_part = []
        for plan in plans:
            proof = _health_record_proof(evidence.get(plan.plan_id))
            if proof is None:
                return None
            plan_part.append((plan.plan_id, proof))
        task_part = []
        for task in tasks:
            proof = task_proofs.get(task.task_id)
            if proof is None:
                return None
            task_part.append((task.task_id, proof))
        return (
            plan_generation, task_generation,
            tuple(plan_part), tuple(task_part),
            tuple((plan.plan_id, code.value) for plan, code in failures),
            self.repository.quarantine_generation,
            self.task_repository.quarantine_generation,
            plan_quarantine, task_quarantine,
            self.operational_gateway is not None,
            self.lifecycle_gateway is not None,
            self.helper_state_gateway is not None,
            self.f3_runtime is not None,
            ctx.digest,
        )

    def _health_actionable_keys(
        self,
        plans: list[ChangePlan],
        evidence: dict[str, PlanRecordEvidence],
        tasks: list[ExecutionTask],
        task_proofs: dict[str, tuple[str, tuple[int, int, int], str] | None],
        ctx: ValidationContext,
    ) -> dict[str, tuple[Any, ...]]:
        """Exact per-plan actionability input for terminal plans with proof."""
        owned: dict[str, list[tuple[str, Any]]] = {}
        for task in tasks:
            owned.setdefault(task.plan_id, []).append(
                (task.task_id, task_proofs.get(task.task_id)))
        context = ctx.digest
        keys: dict[str, tuple[Any, ...]] = {}
        for plan in plans:
            proof = _health_record_proof(evidence.get(plan.plan_id))
            plan_tasks = tuple(sorted(owned.get(plan.plan_id, ())))
            if (proof is None or not is_terminal_plan(plan)
                    or any(item[1] is None for item in plan_tasks)):
                continue
            keys[plan.plan_id] = (proof, plan_tasks, context)
        return keys

    def _health_actionable_flags(
        self,
        plans: list[ChangePlan],
        keys: dict[str, tuple[Any, ...]] | None,
    ) -> dict[str, bool]:
        """Approval actionability per plan, for health assembly only.

        With ``keys`` (incremental health), a terminal plan whose exact plan
        bytes, owned task bytes and detector context are unchanged replays
        its earlier answer, unless a task file for it may be quarantined.
        Everything else is evaluated against storage exactly as before.
        """
        quarantined = (
            None if keys is None
            else self.task_repository.quarantined_plan_prefixes()
        )
        run = {"hits": 0, "misses": 0}
        flags: dict[str, bool] = {}
        for plan in plans:
            key = None if keys is None else keys.get(plan.plan_id)
            memo = self._health_actionable_memo.get(plan.plan_id)
            if (key is not None and quarantined is not None
                    and plan.plan_id not in quarantined
                    and memo is not None and memo[0] == key):
                flags[plan.plan_id] = memo[1]
                run["hits"] += 1
                continue
            self._health_actionable_memo.pop(plan.plan_id, None)
            flags[plan.plan_id] = self._approval_is_actionable(plan)
            run["misses"] += 1
            if key is not None:
                self._health_actionable_memo[plan.plan_id] = (
                    key, flags[plan.plan_id])
        for plan_id in [item for item in self._health_actionable_memo if item not in flags]:
            del self._health_actionable_memo[plan_id]
        self._health_actionable_run = run
        return flags

    def _health_assembly_reusable(self, fingerprint: tuple[Any, ...] | None) -> bool:
        """Reuse only identical input before its next clock-driven transition."""
        memo = self._health_assembly_memo
        if fingerprint is None or memo is None or memo["fingerprint"] != fingerprint:
            return False
        now = self.now()
        return bool(
            now >= memo["built_at"]
            and (memo["deadline"] is None or now < memo["deadline"])
        )

    def _health_assembly_remember(self, fingerprint: tuple[Any, ...] | None) -> None:
        if fingerprint is None or self._health_cache_key is None:
            return
        self._health_assembly_memo = {
            "fingerprint": fingerprint,
            "summary": self._health_cache,
            "key": self._health_cache_key,
            "built_at": self._health_cache_built_at,
            "deadline": self._health_cache_deadline,
            "has_lifecycle_provider": self._health_cache_has_lifecycle_provider,
            "projection_failure_index": dict(self._projection_failure_index),
            "historical_index": dict(self._historical_policy_projection_index),
        }

    def _health_assembly_restore(self, ctx: ValidationContext) -> None:
        """Republish the aggregate built from byte-identical input.

        HAMCP-768 D1h: the fingerprint holds ``ctx.digest``, so the memo was
        built under the same detector inputs; it is republished under the
        scan's ``ctx``.
        """
        memo = self._health_assembly_memo
        assert memo is not None
        self._health_cache_context = ctx
        self._projection_index_context = ctx
        self._health_cache = memo["summary"]
        self._health_cache_built_at = memo["built_at"]
        self._health_cache_deadline = memo["deadline"]
        self._health_cache_has_lifecycle_provider = memo["has_lifecycle_provider"]
        self._projection_failure_index = dict(memo["projection_failure_index"])
        self._historical_policy_projection_index = dict(memo["historical_index"])
        self._health_cache_key = memo["key"]

    def _health_incremental_record(self, run: dict[str, Any]) -> None:
        totals = self._health_incremental_totals
        for name in ("projection_hits", "projection_misses", "projection_invalidations"):
            totals[name] += run[name]
        if run["assembly"] == "reused":
            totals["assembly_reuses"] += 1
        elif run["assembly"] == "rebuilt":
            totals["assembly_rebuilds"] += 1
        self._health_incremental_last_run = run

    def _health_incremental_discard(self) -> None:
        """Drop every derived health entry; the next call decodes afresh."""
        self.repository.health_record_memo.discard()
        self.task_repository.health_record_memo.discard()
        if (self._health_projection_memo or self._health_actionable_memo
                or self._health_assembly_memo is not None):
            self._health_projection_memo.clear()
            self._health_actionable_memo.clear()
            self._health_assembly_memo = None
            self._health_incremental_totals["discards"] += 1

    def _health_incremental_health(self) -> dict[str, Any]:
        """Bounded counters only; never paths, digests or record content."""
        return {
            "scope": "process_memory_only",
            "persisted": False,
            "key": "canonical_path_inode_size_mtime_ns_sha256_detector",
            "authoritative_reads_use_index": False,
            "terminal_records_only": True,
            "plan_records": self.repository.health_record_memo.metrics(),
            "task_records": self.task_repository.health_record_memo.metrics(),
            "projection_entries": len(self._health_projection_memo),
            "actionable_entries": len(self._health_actionable_memo),
            "last_run": (
                None if self._health_incremental_last_run is None
                else dict(self._health_incremental_last_run)
            ),
            "totals": dict(self._health_incremental_totals),
        }

    def _safety_verdict_lookup(
        self,
        plans: list[ChangePlan],
        evidence: dict[str, PlanRecordEvidence],
        ctx: ValidationContext,
        *,
        deep: bool,
    ) -> tuple[
        list[tuple[ChangePlan, tuple[str, tuple[int, int, int], str, bytes] | None]],
        dict[str, Any],
    ]:
        """Split collected plans into cached-safe and must-validate records.

        A hit requires an exact match of canonical path, ``(st_ino, st_size,
        st_mtime_ns)``, SHA-256 of the bytes this call parsed and the detector
        context. Missing evidence or a failed stat is always a fresh validation.
        HAMCP-768 D1h: the context is ``ctx.digest``, which also covers the
        secret-path generation.
        """
        if deep:
            self._safety_verdict_cache.clear()
            self._safety_verdict_totals["deep_rescans"] += 1
        context = ctx.digest
        pending: list[
            tuple[ChangePlan, tuple[str, tuple[int, int, int], str, bytes] | None]
        ] = []
        hits = not_applicable = 0
        for plan in plans:
            if plan.contract_version < CONFIGURATION_PLAN_CONTRACT_VERSION:
                # The detector has no rule for these; nothing is cached.
                not_applicable += 1
                continue
            observed = evidence.get(plan.plan_id)
            proof = (
                None
                if observed is None or observed.stat is None
                else (observed.path, observed.stat, observed.sha256, context)
            )
            if (
                not deep
                and proof is not None
                and self._safety_verdict_cache.get(plan.plan_id) == proof
            ):
                hits += 1
            else:
                pending.append((plan, proof))
        run = {
            "mode": "deep_rescan" if deep else "cached",
            "hits": hits,
            "misses": len(pending),
            "not_applicable": not_applicable,
            "pruned": 0,
        }
        return pending, run

    def _safety_verdict_store(
        self,
        plans: list[ChangePlan],
        pending: list[
            tuple[ChangePlan, tuple[str, tuple[int, int, int], str, bytes] | None]
        ],
        run: dict[str, Any],
        unsafe: frozenset[str] = frozenset(),
    ) -> None:
        """Record a verdict for each pending record the worker proved safe."""
        seen = {plan.plan_id for plan in plans}
        stale = [plan_id for plan_id in self._safety_verdict_cache if plan_id not in seen]
        for plan_id in stale:
            del self._safety_verdict_cache[plan_id]
        for plan, proof in pending:
            if proof is None or plan.plan_id in unsafe:
                self._safety_verdict_cache.pop(plan.plan_id, None)
            else:
                self._safety_verdict_cache[plan.plan_id] = proof
        run["pruned"] = len(stale)
        for name in ("hits", "misses", "not_applicable"):
            self._safety_verdict_totals[name] += run[name]
        self._safety_verdict_last_run = run
        if run["mode"] == "cached" and run["hits"]:
            self._health_cache_hit_count += 1

    def _safety_verdict_invalidate(self) -> None:
        if self._safety_verdict_cache:
            self._safety_verdict_cache.clear()
            self._safety_verdict_totals["invalidations"] += 1

    def _safety_verdict_health(self) -> dict[str, Any]:
        """Bounded counters only; never paths, digests or record content."""
        return {
            "scope": "process_memory_only",
            "persisted": False,
            "key": "canonical_path_inode_size_mtime_ns_sha256_detector",
            "authoritative_reads_use_cache": False,
            "deep_rescan_input": "get_server_health.deep_storage_audit",
            "entries": len(self._safety_verdict_cache),
            "last_run": (
                None
                if self._safety_verdict_last_run is None
                else dict(self._safety_verdict_last_run)
            ),
            "totals": dict(self._safety_verdict_totals),
        }

    def _require_health_generations(self, plans: int, tasks: int) -> None:
        if self.repository.generation != plans:
            self._health_cache_key = None
            raise GovernanceError(
                ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
                details={"reason": "health_snapshot_superseded"},
            )
        if self.task_repository.generation != tasks:
            self._health_cache_key = None
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                details={"reason": "health_snapshot_superseded"},
            )

    def _health_summary_overlay(
        self,
        *,
        started: float,
        plan_metrics: dict[str, int],
        task_metrics: dict[str, int],
        cache_rebuilt: bool,
        home_assistant_status: str | None,
        home_assistant_websocket_status: str | None,
        phase_elapsed_ms: dict[str, float] | None = None,
        collected_f3: dict[str, Any] | None = None,
        f3_operations: dict[str, dict[str, int]] | None = None,
        validated: bool = False,
    ) -> dict[str, Any]:
        overlay_started = time.monotonic()
        summary = deepcopy(self._health_cache)

        storage = self.repository.health(**({"validated": True} if validated else {}))
        task_storage = self.task_repository.health(**({"validated": True} if validated else {}))
        summary["storage"] = storage
        summary["storage_status"] = storage["status"]
        summary["storage_corruption_count"] = storage[
            "corruption_count"
        ]
        summary["total_plans"] = storage["total_plans"]
        summary.update(self._damaged_record_health())
        execution = summary["execution_tasks"]
        if execution["storage_status"] == "error":
            # A failed history read must not be hidden by healthy navigation.
            task_storage = {**task_storage, "status": "error"}
        execution["storage"] = task_storage
        execution["storage_status"] = task_storage["status"]
        execution["rehydration_attempts"] = task_storage[
            "rehydration_attempts"
        ]
        execution["record_count"] = task_storage["record_count"]
        execution["event_count"] = task_storage["event_count"]
        execution["reconciliation_runs"] = (
            self._task_reconciliation_runs
        )
        for counter in ("event_write_failures", "materialization_failures"):
            execution[counter] = task_storage[counter]
        summary["active_apply_operations"] = sum(
            lock.locked() for lock in self._target_locks.values()
        )
        summary["historical_validation"] = self._historical_validation_health()
        if self.f3_runtime is not None:
            if collected_f3 is None:
                f3_operations = {}
                collected_f3 = self.f3_runtime.health(operation_counts=f3_operations)
            summary["f3"] = collected_f3
            f3_outcomes = summary["f3"].get("dispatch_outcome_counts")
            if isinstance(f3_outcomes, dict):
                execution["dispatch_outcome_counts"] = {
                    key: int(value) + int(f3_outcomes.get(key, 0))
                    for key, value in execution["dispatch_outcome_counts"].items()
                }
        execution["dispatch_outcome_count_basis"] = (
            "legacy_tasks_only"
            if self.f3_runtime is None
            else "parent_aggregate_phase"
            if isinstance(f3_outcomes, dict)
            # HAMCP-814 (ruling e2): F3 counts unavailable, legacy only.
            else "legacy_tasks_only_f3_unavailable"
        )
        summary["approval_notifications"] = (
            self.approval_notifications.health_snapshot()
            if self.approval_notifications is not None
            else {
                "configured": False,
                "authority": "none",
                "delivery_semantics": "best_effort_advisory",
                "fallback": "none",
                "fallback_count": 0,
            }
        )

        operational = summary["operational_administration"]
        # HAMCP-873: the cached counters hold plans applied before F3 only; a
        # plan has its dispatch facts in one of the two places, never both.
        if self.f3_runtime is not None and isinstance(f3_outcomes, dict):
            for operation, row in operational["operations"].items():
                for counter, count in f3_operations.get(operation, {}).items():
                    row[counter] += count
            operational["backup_applies_attempted"] += f3_operations.get(
                ChangeOperation.CREATE_FULL_BACKUP.value, {}
            ).get("dispatch_attempts", 0)
        operational["counter_sources"]["dispatch"] = (
            "legacy_plans_only"
            if self.f3_runtime is None
            else "legacy_plans_and_f3_tasks"
            if isinstance(f3_outcomes, dict)
            else "legacy_plans_only_f3_unavailable"
        )
        operational["active_operational_applies"] = sum(
            lock.locked()
            for target, lock in self._target_locks.items()
            if (
                isinstance(target, tuple)
                and isinstance(target[0], str)
                and target[0].startswith("operational_")
            )
        )
        backup_provider = self._backup_provider_health_snapshot()
        lifecycle_provider = self._lifecycle_provider_health_snapshot()
        addon_provider = self._supervisor_addon_provider_health_snapshot()
        helper_state_provider = (
            self._helper_state_provider_health_snapshot(
                home_assistant_status=home_assistant_status,
                home_assistant_websocket_status=(
                    home_assistant_websocket_status
                ),
            )
        )
        operational["provider"] = backup_provider
        operational["lifecycle_provider"] = lifecycle_provider
        operational["helper_state_provider"] = helper_state_provider
        # One admission snapshot for all four groups (HAMCP-181 PR2 M2).
        admission = self.core_admission_snapshot()
        operational["core_admission_generation"] = admission["generation"]
        operational["entity_metadata_provider"] = (
            self._entity_metadata_provider_health_snapshot(admission)
        )
        operational["configuration_delete_provider"] = (
            self._configuration_delete_provider_health_snapshot(admission)
        )
        operational["entity_availability_exposure_provider"] = (
            self._entity_availability_exposure_provider_health_snapshot(
                admission
            )
        )
        operational["label_registry_provider"] = (
            self._label_registry_provider_health_snapshot(admission)
        )
        operational["input_select_provider"] = (
            self._input_select_provider_health_snapshot(admission)
        )
        operational["script_trace_provider"] = (
            self._script_trace_provider_health_snapshot(admission)
        )
        operational["helper_options_provider"] = (
            self._helper_options_provider_health_snapshot(admission)
        )
        operational["dashboard_metadata_provider"] = (
            self._dashboard_metadata_provider_health_snapshot(admission)
        )
        operational["scene_configuration_provider"] = (
            self._scene_configuration_provider_health_snapshot(admission)
        )
        # HAMCP-329/298: the two dormant created-object profiles.
        operational["scene_create_delete_provider"] = (
            self._scene_create_delete_provider_health_snapshot(admission)
        )
        operational["created_helper_delete_provider"] = (
            self._created_helper_delete_provider_health_snapshot(admission)
        )
        for operation, operation_health in operational["operations"].items():
            operation_health["active_reconciliations"] = (
                self._active_lifecycle_reconciliations
                if operation in {
                    ChangeOperation.CONTROLLED_RELOAD.value,
                    ChangeOperation.RESTART_ADDON.value,
                    ChangeOperation.RESTART_SELF_ADDON.value,
                    ChangeOperation.START_ADDON.value,
                    ChangeOperation.STOP_ADDON.value,
                    ChangeOperation.UPDATE_ADDON.value,
                    ChangeOperation.SET_ADDON_OPTIONS.value,
                    ChangeOperation.RESTART_HOME_ASSISTANT.value,
                }
                else 0
            )
            provider_health = (
                backup_provider
                if operation == ChangeOperation.CREATE_FULL_BACKUP.value
                # HAMCP-644: reload and restart are the code-owned native
                # provider, whichever gateway holds it.
                else self._native_lifecycle_provider_health_snapshot()
                if operation
                in {
                    ChangeOperation.CONTROLLED_RELOAD.value,
                    ChangeOperation.RESTART_HOME_ASSISTANT.value,
                }
                else helper_state_provider
                if operation
                == ChangeOperation.SET_INPUT_BOOLEAN_STATE.value
                else self._addon_operation_provider_health(
                    operation, addon_provider, lifecycle_provider
                )
            )
            operation_health["provider_identity"] = provider_health.get(
                "provider"
            )
            availability = provider_health.get("operational_status")
            operation_health["provider_availability"] = availability
            operation_health["provider_contract"] = provider_health.get(
                "provider_contract"
            )
            operation_health["fallback"] = provider_health.get(
                "fallback", "none"
            )
            operation_health["provider_contract_status"] = (
                "code_owned_exact"
                if operation
                == ChangeOperation.SET_INPUT_BOOLEAN_STATE.value
                and provider_health.get("provider_contract")
                == HELPER_STATE_PROVIDER_CONTRACT
                else "exact"
                if availability == "available"
                else "unavailable_or_unverified"
            )

        restart_active = dict(self._restart_reconciliation_active)
        restart = summary["restart_reconciliation"]
        restart.update(restart_active)
        current_restart = self._restart_reconciliation_counters
        restart["last_result"] = (
            current_restart["last_result"] or restart.get("last_result")
        )
        for key_name in (
            "expired_record_count",
            "expensive_probe_count",
            "expensive_probes_avoided",
            "cheap_gate_rejection_count",
            "single_flight_collision_count",
            "manual_review_terminalization_count",
            "failure_count",
        ):
            restart[key_name] = max(
                int(restart.get(key_name, 0)),
                int(current_restart[key_name]),
            )

        self._record_hot_path_metrics(
            "governance_health", validated=validated,
            started=started,
            records_enumerated=(
                int(storage["total_plans"])
                + int(task_storage["record_count"])
                if cache_rebuilt
                else 0
            ),
            plans_before=plan_metrics,
            tasks_before=task_metrics,
        )
        if phase_elapsed_ms is not None:
            # Bounded numeric diagnostics, never record content. Worker elapsed
            # is nested within validation wait; these are wall times, not CPU.
            phase_elapsed_ms["overlay_ms"] += (time.monotonic() - overlay_started) * 1000.0
            self._hot_path_metrics["governance_health"]["phase_elapsed_ms"] = {
                name: round(elapsed, 3) for name, elapsed in phase_elapsed_ms.items()
            }
        summary["plan_store_scaling"] = {
            "authorization_source": "persisted_records",
            "derived_state_role": "navigation_and_status_only",
            "plan_navigation": self.repository.navigation_metrics(**({"validated": True} if validated else {})),
            "task_navigation": self.task_repository.navigation_metrics(**({"validated": True} if validated else {})),
            "projection_index_rebuild_count": (
                self._projection_index_rebuild_count
            ),
            "projection_index_update_count": (
                self._projection_index_update_count
            ),
            "health_cache_rebuild_count": (
                self._health_cache_rebuild_count
            ),
            "health_cache_hit_count": self._health_cache_hit_count,
            "safety_verdict_cache": self._safety_verdict_health(),
            "incremental_health_index": self._health_incremental_health(),
            "hot_paths": deepcopy(self._hot_path_metrics),
            "historical_integrity": (
                "validated_at_startup_or_explicit_deep_audit_and_when_"
                "record_becomes_authority_relevant"
            ),
        }
        self._apply_acknowledgement_health(summary)
        # HAMCP-768 D1h: an aggregate whose context moved, before or during
        # the overlay, never leaves.
        if not self._context_current(self._health_cache_context):
            self._health_cache_key = None
            raise _validation_context_refusal()
        return summary

    def _backup_provider_health_snapshot(self) -> dict[str, Any]:
        if self.operational_gateway is None:
            return {
                "provider": "operational_backup_provider",
                "configured": False,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        snapshot = getattr(self.operational_gateway, "health_snapshot", None)
        if not callable(snapshot):
            return {
                "provider": "operational_backup_provider",
                "configured": True,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        return snapshot()

    def _native_lifecycle_provider_health_snapshot(self) -> dict[str, Any]:
        """Code-owned health of the native reload/restart provider (HAMCP-644)."""

        native = getattr(self.lifecycle_gateway, "native", None)
        snapshot = getattr(native, "health_snapshot", None)
        if not callable(snapshot):
            return {
                "provider": NATIVE_PROVIDER,
                "configured": False,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        return snapshot()

    def _supervisor_addon_provider_health_snapshot(self) -> dict[str, Any]:
        """Code-owned health of the native add-on provider (A1-04)."""

        addons = getattr(self.lifecycle_gateway, "addons", None)
        return supervisor_addons.health_snapshot(addons is not None)

    @staticmethod
    def _addon_operation_provider_health(
        operation: str,
        addon_provider: dict[str, Any],
        lifecycle_provider: dict[str, Any],
    ) -> dict[str, Any]:
        """The provider that serves ``operation`` (A1-04).

        Start, stop, update, options and the self restart have only the
        native Supervisor provider. An add-on restart is native whenever
        that provider is configured; otherwise it stays on ha-mcp.
        """

        if operation in {
            ChangeOperation.RESTART_SELF_ADDON.value,
            ChangeOperation.START_ADDON.value,
            ChangeOperation.STOP_ADDON.value,
            ChangeOperation.UPDATE_ADDON.value,
            ChangeOperation.SET_ADDON_OPTIONS.value,
        }:
            return addon_provider
        if (
            operation == ChangeOperation.RESTART_ADDON.value
            and addon_provider.get("configured")
        ):
            return addon_provider
        return lifecycle_provider

    def _lifecycle_provider_health_snapshot(self) -> dict[str, Any]:
        if self.lifecycle_gateway is None:
            return {
                "provider": "upstream_operational_lifecycle",
                "configured": False,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        snapshot = getattr(self.lifecycle_gateway, "health_snapshot", None)
        if not callable(snapshot):
            return {
                "provider": "upstream_operational_lifecycle",
                "configured": True,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        try:
            return snapshot()
        except AttributeError:
            return {
                "provider": "upstream_operational_lifecycle",
                "configured": True,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }

    # HAMCP-181 PR2 review 1 (M2): the Core-admitted provider groups that
    # health and list_capabilities both project from one admission snapshot:
    # (health provider key, catalog tool, Core profiles, pending reason).
    # A group with no catalog tool of its own (HAMCP-329/298) names none; the
    # catalog projects it by provider key into the entry that describes it.
    CORE_ADMISSION_SURFACES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
        (
            "entity_metadata_provider",
            "create_entity_metadata_plan",
            ("core.entity_registry_metadata_operation",),
            "owner_signed_reference_required",
        ),
        (
            "configuration_delete_provider",
            "create_configuration_delete_plan",
            (configuration_delete.PROFILE,),
            configuration_delete.PENDING_ADMISSION_REASON,
        ),
        (
            "entity_availability_exposure_provider",
            "create_entity_availability_exposure_plan",
            (
                "core.entity_registry_availability_operation",
                "core.entity_assistant_exposure_operation",
            ),
            "pending_signed_registry_admission",
        ),
        (
            "label_registry_provider",
            "create_label_plan",
            (label_registry.CORE_CAPABILITY,),
            label_registry.PENDING_ADMISSION_REASON,
        ),
        (
            "input_select_provider",
            "create_input_select_option_plan",
            (input_select_contract.PROFILE,),
            input_select_contract.PENDING_ADMISSION_REASON,
        ),
        (
            "script_trace_provider",
            "list_script_traces",
            (SCRIPT_TRACE_PROFILE,),
            "pending_signed_registry_admission",
        ),
        (
            "script_trace_provider",
            "get_script_trace",
            (SCRIPT_TRACE_PROFILE,),
            "pending_signed_registry_admission",
        ),
        (
            "helper_options_provider",
            "create_helper_options_plan",
            (helper_options_contract.PROFILE,),
            helper_options_contract.PENDING_ADMISSION_REASON,
        ),
        (
            "dashboard_metadata_provider",
            "create_dashboard_metadata_plan",
            (dashboard_metadata_contract.PROFILE,),
            dashboard_metadata_contract.PENDING_ADMISSION_REASON,
        ),
        (
            "scene_configuration_provider",
            "create_scene_configuration_plan",
            (scene_configuration_contract.PROFILE,),
            scene_configuration_contract.PENDING_ADMISSION_REASON,
        ),
        (
            "scene_create_delete_provider",
            "",
            (created_object_delete.SCENE_PROFILE,),
            created_object_delete.PENDING_ADMISSION_REASON,
        ),
        (
            "created_helper_delete_provider",
            "",
            (created_object_delete.HELPER_PROFILE,),
            created_object_delete.PENDING_ADMISSION_REASON,
        ),
    )
    _CORE_ADMISSION_READ_ATTEMPTS = 3

    @staticmethod
    def _core_admission_read(
        core: Any, capabilities: tuple[str, ...]
    ) -> tuple[bool, Any]:
        """One group's local admission and the generation it was read from."""

        try:
            status = core.route_status(capabilities) if core is not None else {}
            admitted = status.get("available") is True
            generation = status.get("generation")
        except Exception:
            admitted = False
            generation = None
        return admitted, generation

    def core_admission_snapshot(self) -> dict[str, Any]:
        """The current Core admission of every governed provider group.

        Reads the local admitted generation only (no Core call) and never
        decides admission.  Health and ``list_capabilities`` both project
        this one snapshot, so they cannot disagree.  Every group is read from
        the same generation: when the generation moves between reads the
        read repeats, and when it does not settle every group reports its
        pending reason.  Any failure reports the pending reason; with no
        admitted generation (a failed read, no runtime, nothing admitted) the
        status says so instead of ``current``.
        """

        core = getattr(self.f3_runtime, "core_runtime", None)
        surfaces = self.CORE_ADMISSION_SURFACES
        for _attempt in range(self._CORE_ADMISSION_READ_ATTEMPTS):
            reads = [
                self._core_admission_read(core, capabilities)
                for _key, _tool, capabilities, _pending in surfaces
            ]
            generations = {generation for _admitted, generation in reads}
            if len(generations) == 1:
                [generation] = generations
                settled = True
                break
        else:
            reads = [(False, None) for _surface in surfaces]
            generation = None
            settled = False
        providers: dict[str, str] = {}
        tools: dict[str, str] = {}
        for (key, tool, _capabilities, pending), (admitted, _generation) in zip(
            surfaces, reads
        ):
            providers[key] = "admitted" if admitted else pending
            if tool:
                tools[tool] = providers[key]
        return {
            "status": (
                "generation_unsettled"
                if not settled
                else "current"
                if generation is not None
                else "no_admitted_generation"
            ),
            "generation": generation,
            "providers": providers,
            "tools": tools,
        }

    def _health_core_admission(
        self, provider: str, admission: dict[str, Any] | None
    ) -> str:
        """One provider group's admission from the shared snapshot."""

        snapshot = admission if admission is not None else (
            self.core_admission_snapshot()
        )
        return snapshot["providers"][provider]

    def _entity_metadata_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the code-owned entity metadata provider without a Core call."""

        configured = self.entity_metadata_gateway is not None
        return {
            "provider": "direct_home_assistant_entity_registry",
            "provider_contract": (
                "compiled-core-entity-registry-metadata-operation-v1"
            ),
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": "core.entity_registry_metadata_operation",
            "core_admission": self._health_core_admission(
                "entity_metadata_provider", admission
            ),
            "label_creation": False,
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _entity_availability_exposure_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-069B providers without a Core call.

        Both resource types stay refused until a signed registry sequence
        admits their profiles; this snapshot shows that state, it does not
        decide it.
        """

        configured = self.entity_availability_exposure_gateway is not None
        return {
            "provider": "direct_home_assistant_entity_registry",
            "provider_contracts": {
                "entity_registry_availability": (
                    "compiled-core-entity-registry-availability-operation-v1"
                ),
                "entity_assistant_exposure": (
                    "compiled-core-entity-assistant-exposure-operation-v1"
                ),
            },
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capabilities": [
                "core.entity_registry_availability_operation",
                "core.entity_assistant_exposure_operation",
            ],
            "core_admission": self._health_core_admission(
                "entity_availability_exposure_provider", admission
            ),
            "writable_assistants": ["cloud.google_assistant", "conversation"],
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _label_registry_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-165 label provider without a Core call.

        Label create and edit stay refused until a signed registry sequence
        admits ``core.label_registry_operation``; this snapshot shows that
        state, it does not decide it.
        """

        configured = self.label_registry_gateway is not None
        return {
            "provider": label_registry.LABEL_PROVIDER,
            "provider_contracts": {
                label_registry.LABEL_RESOURCE_TYPE: (
                    label_registry.LABEL_PROVIDER_CONTRACT
                ),
            },
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capabilities": [label_registry.CORE_CAPABILITY],
            "core_admission": self._health_core_admission(
                "label_registry_provider", admission
            ),
            "label_deletion": False,
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _configuration_delete_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-155 provider without a Core call.

        Deletion stays refused until a signed registry sequence admits its
        profile; this snapshot shows that state, it does not decide it.
        """

        configured = self.configuration_delete_gateway is not None
        return {
            "provider": "direct_home_assistant_configuration",
            "provider_contracts": {
                "automation": configuration_delete.PROVIDER_CONTRACT,
                "script": configuration_delete.PROVIDER_CONTRACT,
            },
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capabilities": [configuration_delete.PROFILE],
            "core_admission": self._health_core_admission(
                "configuration_delete_provider", admission
            ),
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _helper_options_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-232 provider without a Core call."""

        configured = self.helper_options_gateway is not None
        return {
            "provider": helper_options_contract.PROVIDER,
            "provider_contract": helper_options_contract.PROVIDER_CONTRACT,
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": helper_options_contract.PROFILE,
            "core_admission": self._health_core_admission(
                "helper_options_provider", admission
            ),
            "domains": list(helper_options_contract.DOMAINS),
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _dashboard_metadata_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-106 provider without a Core call."""

        configured = self.dashboard_metadata_gateway is not None
        return {
            "provider": dashboard_metadata_contract.PROVIDER,
            "provider_contract": dashboard_metadata_contract.PROVIDER_CONTRACT,
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": dashboard_metadata_contract.PROFILE,
            "core_admission": self._health_core_admission(
                "dashboard_metadata_provider", admission
            ),
            "fields": list(dashboard_metadata_contract.FIELDS),
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _scene_configuration_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-071 provider without a Core call."""

        configured = self.scene_configuration_gateway is not None
        return {
            "provider": scene_configuration_contract.PROVIDER,
            "provider_contract": scene_configuration_contract.PROVIDER_CONTRACT,
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": scene_configuration_contract.PROFILE,
            "core_admission": self._health_core_admission(
                "scene_configuration_provider", admission
            ),
            "fields": list(scene_configuration_contract.FIELDS),
            "activation": "never",
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _scene_create_delete_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-329 scene create and delete profile."""

        configured = (
            self.scene_create_gateway is not None
            and self.created_object_delete_gateway is not None
        )
        return {
            "provider": scene_configuration_contract.PROVIDER,
            "provider_contract": created_object_delete.PROVIDER_CONTRACTS[
                "scene_configuration"
            ],
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": created_object_delete.SCENE_PROFILE,
            "core_admission": self._health_core_admission(
                "scene_create_delete_provider", admission
            ),
            "create": "create_scene_configuration_plan_action_create",
            "delete": "created_object_rollback_only",
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _created_helper_delete_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-298 created-helper delete profile."""

        configured = self.created_object_delete_gateway is not None
        return {
            "provider": created_object_delete.PROVIDER,
            "provider_contract": created_object_delete.PROVIDER_CONTRACTS[
                "input_boolean"
            ],
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": created_object_delete.HELPER_PROFILE,
            "core_admission": self._health_core_admission(
                "created_helper_delete_provider", admission
            ),
            "resource_types": list(created_object_delete.HELPER_TYPES),
            "delete": "created_object_rollback_only",
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _input_select_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant HAMCP-145 provider without a Core call."""

        configured = self.input_select_gateway is not None
        return {
            "provider": input_select_contract.PROVIDER,
            "provider_contract": input_select_contract.PROVIDER_CONTRACT,
            "provider_contract_status": "code_owned_exact",
            "configured": configured,
            "operational_status": (
                "configured_unprobed" if configured else "unavailable"
            ),
            "core_capability": input_select_contract.PROFILE,
            "core_admission": self._health_core_admission(
                "input_select_provider", admission
            ),
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _script_trace_provider_health_snapshot(
        self, admission: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Report the dormant script-trace read provider without a Core call."""

        return {
            "provider": "direct_home_assistant_trace",
            "provider_contract": "compiled-core-script-trace-read-v1",
            "provider_contract_status": "code_owned_exact",
            "core_capability": SCRIPT_TRACE_PROFILE,
            "core_admission": self._health_core_admission(
                "script_trace_provider", admission
            ),
            "read_only": True,
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    def _helper_state_provider_health_snapshot(
        self,
        *,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
    ) -> dict[str, Any]:
        if self.helper_state_gateway is None:
            return {
                "provider": HELPER_STATE_PROVIDER,
                "provider_contract": HELPER_STATE_PROVIDER_CONTRACT,
                "configured": False,
                "operational_status": "unavailable",
                "health": "unavailable",
                "fallback": "none",
                "fallback_count": 0,
                "fallback_policy": "none",
                "last_failure_category": "provider_unconfigured",
            }
        snapshot_reader = getattr(
            self.helper_state_gateway, "health_snapshot", None
        )
        snapshot_failure: str | None = None
        if callable(snapshot_reader):
            try:
                snapshot = dict(snapshot_reader())
            except Exception as exc:
                snapshot = {}
                snapshot_failure = (
                    "helper_state_health_snapshot_failed:"
                    f"{client_error_category(exc)}"
                )
        else:
            snapshot = {}
        result = {
            "provider": HELPER_STATE_PROVIDER,
            "provider_contract": HELPER_STATE_PROVIDER_CONTRACT,
            "configured": True,
            "operational_status": "configured_unprobed",
            "health": "unknown",
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
            "last_failure_category": None,
            **snapshot,
        }
        result["transport_health"] = {
            "rest": home_assistant_status or "not_checked",
            "websocket": (
                home_assistant_websocket_status or "not_checked"
            ),
        }
        # Both read-only probes are required availability evidence for this
        # exact provider: REST supplies state/readback while WebSocket supplies
        # call_service dispatch.  Neither probe claims that an action ran.
        if (
            home_assistant_status == "connected"
            and home_assistant_websocket_status == "connected"
        ):
            result["operational_status"] = "available"
            result["health"] = "healthy"
            result["last_failure_category"] = None
        elif (
            home_assistant_status == "unavailable"
            or home_assistant_websocket_status == "unavailable"
        ):
            result["operational_status"] = "unavailable"
            result["health"] = "degraded"
            result["last_failure_category"] = next(
                category
                for unavailable, category in (
                    (
                        home_assistant_status == "unavailable",
                        "home_assistant_rest_unavailable",
                    ),
                    (
                        home_assistant_websocket_status == "unavailable",
                        "home_assistant_websocket_unavailable",
                    ),
                )
                if unavailable
            )
        if snapshot_failure is not None:
            result["operational_status"] = "unavailable"
            result["health"] = "degraded"
            result["last_failure_category"] = snapshot_failure
        result.update(
            {
                "provider": HELPER_STATE_PROVIDER,
                "provider_contract": HELPER_STATE_PROVIDER_CONTRACT,
                "configured": True,
                "fallback": "none",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        )
        return result

    def _damaged_record_health(self) -> dict[str, Any]:
        """HAMCP-829: the records that cannot be used, by kind and id only.

        Nothing when there is none. ``missing_records`` are the unfinished
        changes of which the start found a half gone (HAMCP-777).
        """

        plans, tasks = self.repository, self.task_repository
        damaged = {("change_plan", plan_id) for plan_id in (
            *plans.set_aside.bad_plans, *plans.unusable_plan_ids(),
        )} | {
            ("execution_task", task_id) for task_id in tasks.set_aside.bad_tasks
        } | {
            ("execution_task", "" if named is None else named[1])
            for named in tasks.unusable_records()
        }
        rows = [
            {
                "kind": kind,
                "id": (
                    record_inspection.screened_record_id(
                        record_id, self.sensitive_values
                    )
                    or record_inspection.UNRECOGNIZED
                ),
                "state": "unusable",
            }
            for kind, record_id in sorted(damaged)
        ] + [
            {
                "kind": "change_plan",
                "id": (
                    record_inspection.screened_record_id(
                        item.plan_id, self.sensitive_values
                    )
                    or record_inspection.UNRECOGNIZED
                ),
                "state": (
                    "plan_and_task_missing"
                    if item.plan_missing and item.task_missing
                    else "plan_missing" if item.plan_missing
                    else "task_missing"
                ),
            }
            for item in self.missing_records
        ]
        if not rows:
            return {}
        return {
            "status": "degraded",
            "damaged_records": rows[:MAX_HEALTH_DAMAGED_RECORDS],
            "damaged_record_count": len(rows),
            "damaged_records_next_step": STORAGE_REFUSAL_NEXT_STEP,
        }

    def _build_health_summary(
        self, *, include_provider_health: bool = True,
        resolved_history: tuple[
            list[ChangePlan], list[tuple[ChangePlan, ErrorCode]]
        ] | None = None,
        captured_plan_generation: int | None = None,
        captured_built_at: datetime | None = None,
        collected_tasks: list[ExecutionTask] | None = None,
        actionable_keys: dict[str, tuple[Any, ...]] | None = None,
        ctx: ValidationContext | None = None,
    ) -> dict[str, Any]:
        # Invalidate before rebuilding: an exception must never leave an old
        # ready aggregate reusable. There is no await/provider read in this
        # persisted snapshot assembly; source generations are checked below.
        self._health_cache_key = None
        built_at = captured_built_at or self.now()
        # Record-level governance projection failures remain visible and
        # non-actionable without hiding otherwise healthy plan accounting.
        # HAMCP-768 D1h: a caller's resolved history comes with the context
        # it was validated under; otherwise this build captures its own.
        listed_tasks = collected_tasks
        listed_generation = self.task_repository.generation
        listing_failure: ExecutionTaskStorageError | None = None
        if resolved_history is None:
            ctx = self._capture_validation_context()
            # HAMCP-829: the tasks first, because a task that is found
            # unusable here makes its plan one failure below.
            try:
                listed_tasks = self.task_repository.list()
                listed_generation = self.task_repository.generation
            except ExecutionTaskStorageError as exc:
                listing_failure = exc
            try:
                plans, projection_failures = (
                    self._resolved_plans_with_projection_failures(ctx=ctx)
                )
            except ValidationContextSuperseded:
                raise _validation_context_refusal() from None
        elif ctx is None:
            raise ValueError("a resolved history needs its validation context")
        else:
            plans, projection_failures = resolved_history
        failure_rows, failures_truncated = (
            projection_failure_identification(
                projection_failures, sensitive_values=ctx.values
            )
        )
        plan_generation = (
            self.repository.generation if captured_plan_generation is None
            else captured_plan_generation
        )
        self._projection_failure_index = {
            plan.plan_id: error_code
            for plan, error_code in projection_failures
            if not isinstance(plan, UnreadablePlan)
        }
        self._historical_policy_projection_index = {
            plan.plan_id: match
            for plan in plans
            if (
                match := (
                    historical_policy_projection_match(plan)
                    or terminal_nonexecution_projection_match(
                        plan, sensitive_values=ctx.values
                    )
                )
            )
            is not None
        }
        self._projection_index_context = ctx
        self._projection_index_rebuild_count += 1
        self._observed_plan_index_rebuild_count = (
            self.repository.index_rebuild_count
        )
        storage = self.repository.health(**({"validated": True} if collected_tasks is not None else {}))
        try:
            if listing_failure is not None:
                raise listing_failure
            tasks = (
                self.task_repository.list()
                if listed_tasks is None or (
                    collected_tasks is None
                    and self.task_repository.generation != listed_generation
                )
                else listed_tasks
            )
            # Bind to the captured task list before health/navigation can
            # observe a newer writer generation. The final check rejects it.
            task_generation = self.task_repository.generation
            task_storage = self.task_repository.health(**({"validated": True} if collected_tasks is not None else {}))
        except ExecutionTaskStorageError:
            tasks = []
            task_generation = self.task_repository.generation
            task_storage = {
                "configured": True,
                "status": "error",
                "record_count": 0,
                "event_count": 0,
                "corruption_count": self.task_repository.corruption_count,
                "write_failures": self.task_repository.write_failures,
                "event_write_failures": (
                    self.task_repository.event_write_failures
                ),
                "materialization_failures": (
                    self.task_repository.materialization_failures
                ),
                "rehydration_attempts": (
                    self.task_repository.rehydration_attempts
                ),
            }
        # Bound reuse by the next clock-dependent transition. Only small
        # timestamp metadata is retained, never cached plan authority.
        deadline: datetime | None = None

        def consider_deadline(value: Any) -> None:
            nonlocal deadline
            parsed = _parse_governance_timestamp(value)
            if parsed is not None and parsed > built_at:
                deadline = parsed if deadline is None else min(deadline, parsed)

        for plan in plans:
            if not is_terminal_plan(plan):
                consider_deadline(plan.expires_at)
            acknowledgement = plan.approval.elevated_risk_acknowledgement
            if (
                plan.approval.state == ApprovalState.EXTERNAL_PENDING
                or (
                    acknowledgement is not None
                    and acknowledgement.state == ApprovalState.EXTERNAL_PENDING
                )
            ):
                consider_deadline(self._active_challenge_projection(plan)[3])
        events = [event.event for plan in plans for event in plan.events]
        task_events = [
            event.event_type for task in tasks for event in task.events
        ]
        operational_plans = [
            plan
            for plan in plans
            if plan.contract_version == OPERATIONAL_PLAN_CONTRACT_VERSION
        ]
        backup_plans = [
            plan
            for plan in operational_plans
            if plan.operation == ChangeOperation.CREATE_FULL_BACKUP
        ]
        operational_failures = sorted(
            (
                event
                for plan in operational_plans
                for event in plan.events
                if event.error_code
            ),
            key=lambda event: event.timestamp,
            reverse=True,
        )
        approval_failures = sorted(
            (
                event
                for plan in plans
                for event in plan.events
                if event.error_code
                and (
                    event.event.startswith("external_approval")
                    or event.event.startswith("elevated_risk")
                    or event.event.startswith("policy_")
                )
            ),
            key=lambda event: event.timestamp,
            reverse=True,
        )
        valid_policy_plans = {
            plan.plan_id: plan.policy_decision is not None for plan in plans
        }
        plans_by_policy_class = {
            policy_class.value: sum(
                valid_policy_plans[plan.plan_id]
                and plan.policy_decision is not None
                and plan.policy_decision.policy_class == policy_class
                for plan in plans
            )
            for policy_class in ApprovalPolicyClass
        }
        plans_by_policy_class["legacy_without_policy_snapshot"] = sum(
            plan.policy_decision is None for plan in plans
        )
        plans_by_policy_class["projection_failed"] = len(
            projection_failures
        )
        total_plans = len(plans) + len(projection_failures)
        policy_class_accounting_valid = bool(
            sum(plans_by_policy_class.values()) == total_plans
        )

        def has_active_action(
            plan: ChangePlan, action: ApprovalActionKind
        ) -> bool:
            if not valid_policy_plans[plan.plan_id]:
                return False
            active_action = self._active_challenge_projection(plan)[0]
            return bool(
                active_action == action.value
                and self._active_challenge_matches(
                    plan, self.plan_hash(plan)
                )
            )

        actionable = self._health_actionable_flags(plans, actionable_keys)
        summary = {
            "enabled": True,
            "storage": storage,
            "storage_status": storage["status"],
            "storage_corruption_count": storage["corruption_count"],
            "total_plans": total_plans,
            "plans_awaiting_approval": sum(
                plan.status == PlanStatus.AWAITING_APPROVAL
                and actionable[plan.plan_id]
                for plan in plans
            ),
            "plans_requiring_approval": sum(
                actionable[plan.plan_id]
                for plan in plans
            ),
            "external_approval_enabled": True,
            "ingress_approval_ui_configured": True,
            "approval_authority_version": APPROVAL_AUTHORITY_VERSION,
            "plans_by_policy_class": plans_by_policy_class,
            "projection_failure_count": len(projection_failures),
            "projection_failure_warning": (
                "one_or_more_governance_plans_could_not_be_projected"
                if projection_failures
                else None
            ),
            # Diagnosis only: fixed categories name the failing check so a
            # record can be retrieved and classified; never record contents.
            "projection_failure_category_model": (
                PROJECTION_FAILURE_CATEGORY_MODEL
            ),
            "projection_failures": failure_rows,
            "projection_failures_truncated": failures_truncated,
            "historical_policy_snapshot_compatibility": (
                self._historical_policy_projection_summary()
            ),
            "policy_class_accounting_valid": (
                policy_class_accounting_valid
            ),
            "pending_plan_approvals": sum(
                has_active_action(
                    plan, ApprovalActionKind.PLAN_APPROVAL
                )
                for plan in plans
            ),
            "pending_elevated_acknowledgements": sum(
                has_active_action(
                    plan,
                    ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT,
                )
                for plan in plans
            ),
            "granted_elevated_acknowledgements": events.count(
                "elevated_risk_acknowledgement_granted"
            ),
            "consumed_standard_approval_bundles": sum(
                bool(
                    plan.policy_decision
                    and plan.policy_decision.policy_class
                    == ApprovalPolicyClass.STANDARD_ADMIN
                    and any(
                        event.event == "external_approval_consumed"
                        for event in plan.events
                    )
                )
                for plan in plans
            ),
            "consumed_elevated_approval_bundles": sum(
                bool(
                    plan.policy_decision
                    and plan.policy_decision.policy_class
                    == ApprovalPolicyClass.ELEVATED_ADMIN
                    and any(
                        event.event == "external_approval_consumed"
                        for event in plan.events
                    )
                )
                for plan in plans
            ),
            "prohibited_policy_decisions": plans_by_policy_class[
                ApprovalPolicyClass.PROHIBITED.value
            ],
            "policy_snapshot_mismatches": sum(
                event.error_code
                == ErrorCode.POLICY_SNAPSHOT_MISMATCH.value
                for plan in plans
                for event in plan.events
            )
            + sum(
                error_code == ErrorCode.POLICY_SNAPSHOT_MISMATCH
                for _plan, error_code in projection_failures
            ),
            "approval_principal_mismatches": sum(
                event.error_code
                == ErrorCode.APPROVAL_PRINCIPAL_MISMATCH.value
                for plan in plans
                for event in plan.events
            )
            + sum(
                error_code == ErrorCode.APPROVAL_PRINCIPAL_MISMATCH
                for _plan, error_code in projection_failures
            ),
            "approval_sequence_failures": sum(
                event.error_code
                == ErrorCode.APPROVAL_SEQUENCE_FAILURE.value
                for plan in plans
                for event in plan.events
            )
            + sum(
                error_code == ErrorCode.APPROVAL_SEQUENCE_FAILURE
                for _plan, error_code in projection_failures
            ),
            "pending_challenge_count": sum(
                self._active_challenge_matches(
                    plan, self.plan_hash(plan)
                )
                for plan in plans
            ),
            "plans_with_pending_external_challenge": sum(
                self._active_challenge_matches(
                    plan, self.plan_hash(plan)
                )
                for plan in plans
            ),
            "externally_approved_plans": sum(
                plan.approval.state == ApprovalState.APPROVED for plan in plans
            ),
            "granted_approval_count": events.count("external_approval_granted"),
            "rejected_approval_count": events.count("external_approval_rejected"),
            "expired_challenge_count": events.count("external_approval_expired"),
            "invalidated_challenge_count": events.count("external_approval_invalidated"),
            "approval_consumption_count": events.count("external_approval_consumed"),
            "last_approval_failure_category": (
                approval_failures[0].error_code if approval_failures else None
            ),
            "rejected_plans": sum(plan.status == PlanStatus.REJECTED for plan in plans),
            "expired_plans": sum(plan.status == PlanStatus.EXPIRED for plan in plans),
            "active_apply_operations": sum(lock.locked() for lock in self._target_locks.values()),
            "failed_apply_count": sum(
                (plan.failure_information or {}).get("error_code")
                in {
                    ErrorCode.AUTOMATION_APPLY_FAILED.value,
                    ErrorCode.CONFIGURATION_APPLY_FAILED.value,
                    ErrorCode.CONFIGURATION_PARTIAL_FAILURE.value,
                    ErrorCode.CONFIGURATION_VERIFICATION_FAILED.value,
                }
                for plan in plans
            ),
            "rollback_pending_count": sum(plan.status == PlanStatus.ROLLBACK_PENDING for plan in plans),
            "last_successful_change_at": next(
                (plan.applied_at for plan in sorted(plans, key=lambda item: item.applied_at or "", reverse=True) if plan.applied_at),
                None,
            ),
            "execution_tasks": {
                "storage": task_storage,
                "storage_configured": bool(
                    task_storage.get("configured")
                ),
                "storage_status": task_storage.get("status"),
                "record_count": len(tasks),
                "event_count": sum(
                    len(task.events) for task in tasks
                ),
                "active_tasks_by_state": {
                    state.value: sum(
                        task.state == state for task in tasks
                    )
                    for state in ExecutionTaskState
                    if state not in TERMINAL_TASK_STATES
                    and state.value
                    not in {
                        "waiting_for_lock",
                        "compensating",
                        "partial_application",
                        "compensated",
                        "superseded",
                    }
                },
                "nonterminal_tasks": sum(
                    task.state not in TERMINAL_TASK_STATES
                    for task in tasks
                ),
                "tasks_verifying": sum(
                    task.state == ExecutionTaskState.VERIFYING
                    for task in tasks
                ),
                "tasks_manual_review": sum(
                    task.state
                    == ExecutionTaskState.MANUAL_REVIEW_REQUIRED
                    for task in tasks
                ),
                "tasks_created": task_events.count("task_created"),
                "verified_successes": sum(
                    task.state
                    == ExecutionTaskState.SUCCEEDED_VERIFIED
                    for task in tasks
                ),
                "failed_pre_dispatch": sum(
                    task.state
                    == ExecutionTaskState.FAILED_PRE_DISPATCH
                    for task in tasks
                ),
                "failed_post_dispatch": sum(
                    task.state
                    == ExecutionTaskState.FAILED_POST_DISPATCH
                    for task in tasks
                ),
                # HAMCP-181 S17: additive outcome sub-counts beside the state
                # counts.  Legacy tasks are counted here from their own
                # record; F3 parents are added by the overlay from F3 health,
                # which already holds their child records.
                "dispatch_outcome_counts": dispatch_outcome_counts(
                    legacy_dispatch_facts(task)
                    for task in tasks
                    if task.legacy_projection.get("execution_authority")
                    != F3_EXECUTION_AUTHORITY
                ),
                "cancellations": sum(
                    task.state
                    == ExecutionTaskState.CANCELLED_PRE_DISPATCH
                    for task in tasks
                ),
                "manual_review_outcomes": sum(
                    task.state
                    == ExecutionTaskState.MANUAL_REVIEW_REQUIRED
                    for task in tasks
                ),
                "no_blind_redispatch_preventions": (
                    task_events.count("duplicate_apply_prevented")
                ),
                "rehydration_attempts": task_storage.get(
                    "rehydration_attempts", 0
                ),
                "reconciliation_runs": self._task_reconciliation_runs,
                "event_write_failures": task_storage.get(
                    "event_write_failures", 0
                ),
                "materialization_failures": task_storage.get(
                    "materialization_failures", 0
                ),
                "last_task_failure_category": next(
                    (
                        str(task.last_error.get("error_code")
                            or task.last_error.get("failure_category"))
                        for task in sorted(
                            tasks,
                            key=lambda item: item.updated_at,
                            reverse=True,
                        )
                        if isinstance(task.last_error, dict)
                        and (
                            task.last_error.get("error_code")
                            or task.last_error.get("failure_category")
                        )
                    ),
                    None,
                ),
            },
        }
        summary["approval_consumption_count"] += sum(
            event.event.endswith("_dispatch_recorded")
            for event in (
                event
                for plan in operational_plans
                for event in plan.events
            )
        )
        lifecycle_types = tuple(
            operation.value
            for operation in (
                ChangeOperation.CREATE_FULL_BACKUP,
                ChangeOperation.CONTROLLED_RELOAD,
                ChangeOperation.RESTART_ADDON,
                ChangeOperation.RESTART_SELF_ADDON,
                ChangeOperation.START_ADDON,
                ChangeOperation.STOP_ADDON,
                ChangeOperation.UPDATE_ADDON,
                ChangeOperation.SET_ADDON_OPTIONS,
                ChangeOperation.RESTART_HOME_ASSISTANT,
                ChangeOperation.SET_INPUT_BOOLEAN_STATE,
            )
        )
        tasks_by_plan = {task.plan_id: task for task in tasks}
        pending_restart_eligible = 0
        pending_restart_backoff = 0
        for plan in operational_plans:
            if not self._restart_reconciliation_candidate(plan):
                continue
            gate = self._restart_reconciliation_gate(
                plan, tasks_by_plan.get(plan.plan_id)
            )
            consider_deadline(gate.get("evidence_deadline"))
            consider_deadline(gate.get("next_attempt_at"))
            if gate.get("eligible"):
                pending_restart_eligible += 1
            elif gate.get("backoff"):
                pending_restart_backoff += 1
        persisted_restart_terminalizations = sum(
            event.event.endswith("_reconciliation_terminalized")
            for plan in operational_plans
            for event in plan.events
        )
        persisted_restart_expirations = sum(
            event.error_code == RESTART_VERIFICATION_WINDOW_EXPIRED
            for plan in operational_plans
            for event in plan.events
        )
        restart_active = dict(self._restart_reconciliation_active)
        restart_counters = dict(self._restart_reconciliation_counters)
        restart_counters["expired_record_count"] = max(
            int(restart_counters["expired_record_count"]),
            persisted_restart_expirations,
        )
        restart_counters["manual_review_terminalization_count"] = max(
            int(restart_counters["manual_review_terminalization_count"]),
            persisted_restart_terminalizations,
        )
        summary["restart_reconciliation"] = {
            **restart_active,
            "last_result": restart_counters["last_result"],
            "pending_eligible_record_count": pending_restart_eligible,
            "pending_backoff_record_count": pending_restart_backoff,
            "terminalized_record_count": (
                persisted_restart_terminalizations
            ),
            "expired_record_count": restart_counters[
                "expired_record_count"
            ],
            "expensive_probe_count": restart_counters[
                "expensive_probe_count"
            ],
            "expensive_probes_avoided": restart_counters[
                "expensive_probes_avoided"
            ],
            "cheap_gate_rejection_count": restart_counters[
                "cheap_gate_rejection_count"
            ],
            "single_flight_collision_count": restart_counters[
                "single_flight_collision_count"
            ],
            "manual_review_terminalization_count": restart_counters[
                "manual_review_terminalization_count"
            ],
            "failure_count": restart_counters["failure_count"],
        }

        def apply_attempt_count(plan: ChangePlan) -> int:
            def plan_event_matches(event: ChangeEvent) -> bool:
                if event.event.endswith("_apply_attempted"):
                    return True
                return (
                    plan.operation == ChangeOperation.CREATE_FULL_BACKUP
                    and event.event
                    == "operational_backup_dispatch_recorded"
                )

            return _reconciled_persisted_invocation_count(
                plan,
                tasks_by_plan.get(plan.plan_id),
                plan_event_matches=plan_event_matches,
                task_event_types=frozenset(
                    {"preflight_started", "duplicate_apply_prevented"}
                ),
            )

        def no_redispatch_prevention_count(plan: ChangePlan) -> int:
            return _reconciled_persisted_invocation_count(
                plan,
                tasks_by_plan.get(plan.plan_id),
                plan_event_matches=lambda event: (
                    event.event.endswith("_no_redispatch_prevented")
                    or event.event.endswith("_dispatch_recovered")
                ),
                task_event_types=frozenset(
                    {"duplicate_apply_prevented"}
                ),
            )

        backup_provider_health = (
            self._backup_provider_health_snapshot()
            if include_provider_health
            else {
                "provider": "operational_backup_provider",
                "configured": self.operational_gateway is not None,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        )
        native_lifecycle_provider_health = (
            self._native_lifecycle_provider_health_snapshot()
            if include_provider_health
            else {
                "provider": NATIVE_PROVIDER,
                "configured": getattr(self.lifecycle_gateway, "native", None)
                is not None,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        )
        lifecycle_provider_health = (
            self._lifecycle_provider_health_snapshot()
            if include_provider_health
            else {
                "provider": "upstream_operational_lifecycle",
                "configured": self.lifecycle_gateway is not None,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        )
        helper_state_provider_health = (
            self._helper_state_provider_health_snapshot()
            if include_provider_health
            else {
                "provider": HELPER_STATE_PROVIDER,
                "provider_contract": HELPER_STATE_PROVIDER_CONTRACT,
                "configured": self.helper_state_gateway is not None,
                "operational_status": "configured_unprobed",
                "health": "unknown",
                "fallback": "none",
                "fallback_count": 0,
                "fallback_policy": "none",
                "last_failure_category": None,
            }
        )
        by_type: dict[str, dict[str, Any]] = {}
        for operation in lifecycle_types:
            operation_plans = [
                plan
                for plan in operational_plans
                if plan.operation.value == operation
            ]
            prefix = (
                "operational_backup"
                if operation == ChangeOperation.CREATE_FULL_BACKUP.value
                else operation
            )
            provider_health = (
                backup_provider_health
                if operation
                == ChangeOperation.CREATE_FULL_BACKUP.value
                else native_lifecycle_provider_health
                if operation
                in {
                    ChangeOperation.CONTROLLED_RELOAD.value,
                    ChangeOperation.RESTART_HOME_ASSISTANT.value,
                }
                else helper_state_provider_health
                if operation
                == ChangeOperation.SET_INPUT_BOOLEAN_STATE.value
                else self._addon_operation_provider_health(
                    operation,
                    self._supervisor_addon_provider_health_snapshot(),
                    lifecycle_provider_health,
                )
            )
            by_type[operation] = {
                "plans_created": sum(
                    event.event == f"{prefix}_plan_created"
                    or (
                        operation
                        == ChangeOperation.CREATE_FULL_BACKUP.value
                        and event.event
                        == "operational_backup_plan_created"
                    )
                    for plan in operation_plans
                    for event in plan.events
                ),
                "apply_attempts": sum(
                    apply_attempt_count(plan)
                    for plan in operation_plans
                ),
                "dispatch_attempts": sum(
                    int(
                        (
                            plan.operational.dispatch.get(
                                "attempt_count"
                            )
                            if plan.operational
                            else 0
                        )
                        or 0
                    )
                    for plan in operation_plans
                ),
                "dispatch_successes": sum(
                    event.event.endswith("_provider_completed")
                    for plan in operation_plans
                    for event in plan.events
                ),
                "verified_successes": sum(
                    plan.status == PlanStatus.APPLIED
                    for plan in operation_plans
                ),
                "pre_dispatch_failures": sum(
                    event.error_code is not None
                    and (
                        event.event.endswith("_preflight_failed")
                        or event.event.endswith(
                            "_validation_failed"
                        )
                        or event.event.endswith(
                            "_dispatch_rejected"
                        )
                    )
                    for plan in operation_plans
                    for event in plan.events
                ),
                "post_dispatch_failures": sum(
                    plan.status
                    in {
                        PlanStatus.FAILED,
                        PlanStatus.VERIFICATION_FAILED,
                    }
                    and bool(
                        plan.operational
                        and plan.operational.dispatch.get(
                            "dispatched"
                        )
                    )
                    for plan in operation_plans
                ),
                "verification_failures": sum(
                    plan.status == PlanStatus.VERIFICATION_FAILED
                    for plan in operation_plans
                ),
                "verification_pending_plans": sum(
                    plan.status == PlanStatus.VERIFICATION_REQUIRED
                    for plan in operation_plans
                ),
                "indeterminate_outcomes": sum(
                    plan.execution_outcome
                    in {"indeterminate", "verification_pending"}
                    for plan in operation_plans
                ),
                "active_reconciliations": (
                    self._active_lifecycle_reconciliations
                    if operation
                    in {
                        ChangeOperation.CONTROLLED_RELOAD.value,
                        ChangeOperation.RESTART_ADDON.value,
                        ChangeOperation.RESTART_SELF_ADDON.value,
                        ChangeOperation.START_ADDON.value,
                        ChangeOperation.STOP_ADDON.value,
                        ChangeOperation.UPDATE_ADDON.value,
                        ChangeOperation.SET_ADDON_OPTIONS.value,
                        ChangeOperation.RESTART_HOME_ASSISTANT.value,
                    }
                    else 0
                ),
                "eligible_readback_reconciliations": sum(
                    self._eligible_lifecycle_reconciliation(plan)
                    for plan in operation_plans
                ),
                "no_blind_redispatch_preventions": sum(
                    no_redispatch_prevention_count(plan)
                    for plan in operation_plans
                ),
                "last_successful_operation_timestamp": next(
                    (
                        plan.applied_at
                        for plan in sorted(
                            operation_plans,
                            key=lambda item: item.applied_at or "",
                            reverse=True,
                        )
                        if plan.applied_at
                    ),
                    None,
                ),
                "last_failure_category": next(
                    (
                        event.error_code
                        for event in sorted(
                            (
                                event
                                for plan in operation_plans
                                for event in plan.events
                                if event.error_code
                            ),
                            key=lambda item: item.timestamp,
                            reverse=True,
                        )
                    ),
                    None,
                ),
                "fallback_count": 0,
                "provider_identity": provider_health.get("provider"),
                "provider_contract": provider_health.get(
                    "provider_contract"
                ),
                "provider_availability": provider_health.get(
                    "operational_status"
                ),
                "provider_contract_status": (
                    "code_owned_exact"
                    if operation
                    == ChangeOperation.SET_INPUT_BOOLEAN_STATE.value
                    and provider_health.get("configured") is True
                    else
                    "exact"
                    if provider_health.get("operational_status")
                    == "available"
                    else "unavailable_or_unverified"
                ),
            }
        summary["operational_administration"] = {
            "counter_sources": {
                "plans_and_outcomes": (
                    "persistent_governance_and_execution_task_state"
                ),
                "active_applies": "current_process_state",
                "provider": "cumulative_process_state",
            },
            "plans_by_type": {
                operation: sum(
                    plan.operation.value == operation
                    for plan in operational_plans
                )
                for operation in lifecycle_types
            },
            "helper_state_provider": helper_state_provider_health,
            "operations": by_type,
            "backup_plans_created": events.count(
                "operational_backup_plan_created"
            ),
            "backup_applies_attempted": events.count(
                "operational_backup_dispatch_recorded"
            ),
            "successful_backups": sum(
                plan.status == PlanStatus.APPLIED
                for plan in backup_plans
            ),
            "failed_backups": sum(
                plan.status
                in {PlanStatus.FAILED, PlanStatus.VERIFICATION_FAILED}
                for plan in backup_plans
            ),
            "indeterminate_outcomes": sum(
                plan.status == PlanStatus.VERIFICATION_REQUIRED
                for plan in operational_plans
            ),
            "verification_failures": sum(
                plan.status == PlanStatus.VERIFICATION_FAILED
                for plan in operational_plans
            ),
            "active_operational_applies": sum(
                lock.locked()
                for key, lock in self._target_locks.items()
                if (
                    key == ("operational_backup", "global")
                    or (
                        isinstance(key, tuple)
                        and isinstance(key[0], str)
                        and key[0].startswith("operational_")
                    )
                )
            ),
            "last_successful_backup_at": next(
                (
                    plan.applied_at
                    for plan in sorted(
                        backup_plans,
                        key=lambda item: item.applied_at or "",
                        reverse=True,
                    )
                    if plan.applied_at
                ),
                None,
            ),
            "last_operational_failure_category": (
                operational_failures[0].error_code
                if operational_failures
                else None
            ),
            "provider": backup_provider_health,
            "lifecycle_provider": lifecycle_provider_health,
            "fallback_count": 0,
            "rollback_available": False,
        }
        summary["f3"] = (
            self.f3_runtime.health()
            if include_provider_health and self.f3_runtime is not None
            else {
                "f3_model": "f3-runtime-integration-v1",
                "status": "unavailable",
                "adapter_registry_status": "unavailable",
                "registered_adapter_count": 0,
                "activated_capability_count": 0,
                "fallback_count": 0,
            }
        )
        # Navigation detects supported external replacements/index damage.
        # Do not attach a new generation to data captured before that change.
        if collected_tasks is None:
            self.repository.navigation_metrics()
            self.task_repository.navigation_metrics()
        if self.repository.generation != plan_generation:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR)
        if self.task_repository.generation != task_generation:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        self._health_cache_built_at = built_at
        self._health_cache_deadline = deadline
        self._health_cache_has_lifecycle_provider = (
            self.lifecycle_gateway is not None
        )
        self._health_cache_context = ctx
        if task_storage["status"] != "error":
            self._health_cache_key = (plan_generation, task_generation)
        return summary


def _mismatch_fields(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    return [
        item["field"]
        for item in structured_diff(expected, actual)["changed_fields"]
    ]


def _configuration_validation_changed(
    planned: Any, current: Any
) -> bool:
    """Compare validation meaning without treating check time as drift."""

    if not isinstance(planned, dict) or not isinstance(current, dict):
        return planned != current
    fields = ("status", "failure_category", "evidence")
    return any(planned.get(field) != current.get(field) for field in fields)


def _lifecycle_expected_effects(
    operation: ChangeOperation, target_id: str
) -> list[str]:
    if operation == ChangeOperation.CONTROLLED_RELOAD and is_config_entry_id(
        target_id
    ):
        return [
            "Invoke exactly homeassistant.reload_config_entry with "
            f"entry_id {target_id} and no other service data.",
            "Keep Home Assistant available while the one config entry reloads.",
        ]
    if operation == ChangeOperation.CONTROLLED_RELOAD:
        return [
            f"Invoke exactly {target_id}.reload with no service data.",
            "Keep Home Assistant available while the selected configuration domain reloads.",
        ]
    if operation == ChangeOperation.RESTART_SELF_ADDON:
        return [
            f"Restart exactly the Engineering add-on {target_id} itself.",
            "Temporarily interrupt this MCP server while preserving its installed version and configuration.",
        ]
    if operation == ChangeOperation.START_ADDON:
        return [
            f"Start exactly the installed add-on {target_id}.",
            "Leave its installed version and configuration unchanged.",
        ]
    if operation == ChangeOperation.UPDATE_ADDON:
        return [
            f"Back up exactly the installed add-on {target_id}, then update it once to the planned latest version.",
            "Interrupt that add-on while it updates; its configuration is kept.",
        ]
    if operation == ChangeOperation.SET_ADDON_OPTIONS:
        return [
            f"Set add-on options: write the planned shown option values of exactly the installed add-on {target_id}.",
            "Keep every other option, including every value not shown, exactly as read; do not restart the add-on.",
        ]
    if operation == ChangeOperation.STOP_ADDON:
        return [
            f"Stop exactly the installed add-on {target_id}.",
            "Interrupt that add-on until it is started again; its installed version and configuration are unchanged.",
        ]
    if operation == ChangeOperation.RESTART_ADDON:
        return [
            f"Restart exactly the installed add-on {target_id}.",
            "Temporarily interrupt that add-on while preserving its installed version and configuration.",
        ]
    return [
        "Restart Home Assistant exactly once.",
        "Temporarily interrupt Home Assistant and dependent providers before full reconciliation.",
    ]


def _lifecycle_verification_requirements(
    operation: ChangeOperation,
    target_id: str = "",
) -> list[str]:
    if operation == ChangeOperation.CONTROLLED_RELOAD and is_config_entry_id(
        target_id
    ):
        return [
            "provider_completion",
            "home_assistant_connected",
            "post_reload_configuration_valid",
            "config_entry_present_and_not_disabled",
            "config_entry_state_loaded",
        ]
    if operation == ChangeOperation.CONTROLLED_RELOAD:
        return [
            "provider_completion",
            "home_assistant_connected",
            "post_reload_configuration_valid",
            "reload_service_available",
            "domain_state_inventory_readable",
        ]
    if operation == ChangeOperation.RESTART_SELF_ADDON:
        return [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "running_state",
            "engineering_process_identity_changed",
            "engineering_process_recovery",
        ]
    if operation == ChangeOperation.UPDATE_ADDON:
        return [
            "exact_slug",
            "exact_name",
            "pre_update_backup_verified",
            "installed_version_is_planned_latest",
            "four_version_readback",
        ]
    if operation == ChangeOperation.SET_ADDON_OPTIONS:
        return [
            "exact_slug",
            "supervisor_options_ok",
            "options_readback_equals_sent",
            "installed_version_and_schema_unchanged",
            "withheld_state_unchanged",
        ]
    if operation in (ChangeOperation.START_ADDON, ChangeOperation.STOP_ADDON):
        return [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "expected_state_reached",
        ]
    if operation == ChangeOperation.RESTART_ADDON:
        return [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "running_state",
            "restart_evidence_beyond_current_running_state",
            "upstream_readmission_when_applicable",
            "engineering_process_recovery_when_self_restart",
        ]
    return [
        "restart_dispatch_evidence",
        "home_assistant_reconnected",
        "home_assistant_identity_unchanged",
        "engineering_runtime_restored",
        "tool_catalog_restored",
        "governance_storage_healthy",
        "audit_storage_healthy",
        "upstream_exact_admission_restored",
        "dependency_index_recovery_reported",
        "post_restart_configuration_valid",
        "zero_fallback",
    ]


# HAMCP-809: restart, start, stop, update and options of one add-on run one
# at a time.
ADDON_LOCK_OPERATIONS = frozenset(
    {
        ChangeOperation.RESTART_ADDON,
        ChangeOperation.UPDATE_ADDON,
        ChangeOperation.SET_ADDON_OPTIONS,
        *ADDON_STATE_OPERATIONS,
    }
)


def _lifecycle_lock_key(plan: ChangePlan) -> tuple[str, str]:
    """The in-process execution lock for one lifecycle plan's target."""

    if plan.operation in ADDON_LOCK_OPERATIONS:
        return ("operational_addon", plan.target_id)
    return (f"operational_{plan.operation.value}", plan.target_id)


def _lifecycle_provider_hint(plan: ChangePlan) -> dict[str, Any]:
    """The add-on restart applies through the provider its plan names."""

    if plan.operation not in (
        ChangeOperation.RESTART_ADDON,
        ChangeOperation.RESTART_SELF_ADDON,
        ChangeOperation.START_ADDON,
        ChangeOperation.STOP_ADDON,
        ChangeOperation.UPDATE_ADDON,
        ChangeOperation.SET_ADDON_OPTIONS,
    ):
        return {}
    # A plan always names its provider; an empty name matches no provider
    # and is refused, never planned anew.
    provider = getattr(plan.operational, "provider", None)
    return {"provider": provider if isinstance(provider, str) else ""}


def _options_field_name(path: Any) -> str:
    """One options path as the review names it, e.g. ``options["a"][0]``."""

    return addon_options.review_field_name(
        path if isinstance(path, list) else []
    )


def _options_review_text(value: Any) -> str:
    return addon_options.review_value_text(value)


def _update_review_rows(baseline: dict[str, Any]) -> list[dict[str, str]]:
    """The review's changed fields for an update plan (A2-R1-03).

    The installed and latest versions and their relation, as Supervisor
    reported them at planning. The warnings carry the unbound-target
    disclosure: what is installed is known only from the read-back.
    """

    return [
        {
            "field": "version",
            "before": str(baseline.get("installed_version"))[:500],
            "after": str(baseline.get("latest_version"))[:500],
        },
        {
            "field": "version relation (latest to installed)",
            "before": "",
            "after": str(baseline.get("version_relation"))[:500],
        },
    ]


def _options_review_rows(baseline: dict[str, Any]) -> list[dict[str, str]]:
    """The review's changed fields for an options plan (A1 O12).

    Each change shows its before and after as JSON text. Each named
    withheld path is "unchanged, value not shown"; unnamed withheld values
    and named ones past the row bound are one count row. No withheld value
    is ever read here: the baseline holds none.
    """

    rows = [
        {
            "field": _options_field_name(change.get("path")),
            "before": _options_review_text(change.get("before")),
            "after": _options_review_text(change.get("after")),
        }
        for change in baseline["options_changes"]
        if isinstance(change, dict)
    ][:ADDON_OPTIONS_MAX_REVIEW_ROWS]
    withheld = baseline["options"].get("withheld_state_map")
    withheld = withheld if isinstance(withheld, dict) else {}
    named = [
        entry
        for entry in withheld.get("named") or []
        if isinstance(entry, dict)
    ]
    # A2-R1-03: a name the page would cut, or would show like another, is
    # counted, not named.
    fitting = [
        entry
        for entry in named
        if len(_options_field_name(entry.get("path")))
        <= addon_options.REVIEW_FIELD_CHARS
        and addon_options.review_representable(
            _options_field_name(entry.get("path"))
        )
    ]
    unnamed = withheld.get("unnamed")
    hidden = len(named) - len(fitting) + sum(
        count
        for count in (unnamed.values() if isinstance(unnamed, dict) else ())
        if isinstance(count, int) and count > 0
    )
    named = fitting
    room = max(0, ADDON_OPTIONS_MAX_REVIEW_ROWS - len(rows) - 1)
    for entry in named[:room]:
        rows.append(
            {
                "field": _options_field_name(entry.get("path")),
                "before": ADDON_OPTIONS_NOT_SHOWN_TEXT,
                "after": ADDON_OPTIONS_NOT_SHOWN_TEXT,
            }
        )
    hidden += max(0, len(named) - room)
    if hidden and len(rows) < ADDON_OPTIONS_MAX_REVIEW_ROWS:
        text = f"{hidden} more unchanged, values not shown"
        rows.append(
            {"field": "options (not named)", "before": text, "after": text}
        )
    return rows


def _refuse_options_rollback_drift(
    rollback: dict[str, Any], baseline: dict[str, Any]
) -> None:
    """Refuse a reverse options plan whose source read-back has moved."""

    reason = _options_rollback_drift(rollback, baseline)
    if reason is not None:
        raise GovernanceError(
            ErrorCode.ROLLBACK_NOT_AVAILABLE,
            details={
                "resource_id": rollback.get("source_plan_id"),
                "reason": reason,
                "reason_code": reason,
                "plan_created": False,
                "provider_dispatch_occurred": False,
            },
        )


def _options_rollback_drift(
    rollback: dict[str, Any], baseline: dict[str, Any]
) -> str | None:
    """Why a reverse options plan cannot bind its source's read-back."""

    if rollback.get("process_instance_id") != baseline.get(
        "process_instance_id"
    ):
        # Digests are keyed per process: a restart means nothing compares.
        return "process_restarted"
    bound = rollback.get("bound")
    options = baseline.get("options")
    if not isinstance(bound, dict) or not isinstance(options, dict):
        return "rollback_baseline_drift"
    if not all(
        addon_options.digests_equal(bound.get(field), options.get(field))
        for field in ("full_digest", "withheld_digest")
    ) or any(
        bound.get(field) is None or bound.get(field) != options.get(field)
        for field in (
            "installed_version",
            "schema_digest",
            "withheld_state_map",
        )
    ):
        return "rollback_baseline_drift"
    return None


def _valid_version_acknowledgement(value: Any) -> bool:
    """An update's echo names exactly its versions and relation."""

    return (
        isinstance(value, dict)
        and set(value) == set(ADDON_UPDATE_ACKNOWLEDGEMENT_FIELDS)
        and all(
            isinstance(value[field], str) and 0 < len(value[field]) <= 64
            for field in ADDON_UPDATE_ACKNOWLEDGEMENT_FIELDS
        )
    )


def _asked_provider(
    error: GovernanceError, cause: BaseException
) -> GovernanceError:
    """Carry which provider failed to the reply's label (HAMCP-858).

    In memory only, and never part of the public ``details``.
    """

    error.asked_provider = getattr(cause, "provider", None)
    error.asked_provider_request_made = (
        getattr(cause, "request_made", False) is True
    )
    return error


def _operational_failure_details(
    category: str, *, dispatched: bool
) -> dict[str, Any]:
    return {
        "failure_category": category,
        "failure_stage": (
            "post_dispatch" if dispatched else "pre_dispatch"
        ),
        "provider_dispatch_occurred": dispatched,
        "action_attempted": dispatched,
        "fallback": "none",
        "fallback_occurred": False,
        "redispatch_performed": False,
        "required_action": (
            "resume_readback_only_verification"
            if dispatched
            else "refresh_provider_evidence_and_replan"
        ),
    }


def _automation_id_mismatch(
    expected_automation_id: str, config: dict[str, Any] | None
) -> bool:
    """Check identity metadata independently from behavioral normalization."""

    return bool(
        isinstance(config, dict)
        and config.get("id") is not None
        and str(config["id"]) != expected_automation_id
    )


# The fields of one operation that ``approval_web`` compares with its
# semantic projection.
_REVIEW_COMPARED_FIELDS = (
    "order", "operation_id", "action", "resource_type", "helper_type",
    "target_id", "risk_level",
)


def _without_projections(summary: dict[str, Any]) -> dict[str, Any]:
    """A review summary with its projections emptied, the keys kept."""

    shown = dict(summary)
    if "operation_summaries" in shown:
        shown["operation_summaries"] = [
            {**row, "semantic_projection": None} for row in shown["operation_summaries"]
        ]
    review = shown.get("dashboard_review")
    if isinstance(review, dict) and "approval_projection" in review:
        shown["dashboard_review"] = {**review, "approval_projection": None}
    return shown


def _require_safe_persisted_plan(
    plan: ChangePlan,
    sensitive_values: tuple[str, ...],
    *,
    segment_memo: SegmentMemo | None = None,
) -> None:
    """Pure fail-closed detector shared by authoritative reads and health."""
    if plan.contract_version < CONFIGURATION_PLAN_CONTRACT_VERSION:
        return
    try:
        # Stored-plan re-scan: D11 exception (HAMCP-207).
        unsafe = bool(persistence_safety_errors(
            plan.to_dict(),
            sensitive_values,
            segment_memo=segment_memo,
            stored_plan=True,
        ))
    except Exception:
        unsafe = True
    if unsafe:
        raise GovernanceError(
            ErrorCode.CHANGE_PLAN_STORAGE_ERROR,
            details={"reason": "unsafe_persisted_configuration_plan"},
        )


# HAMCP-097: bounded wait for the startup historical validation before a
# health call answers with explicit pending markers (cold SLO is 5 s).
HISTORICAL_VALIDATION_WAIT_SECONDS = 3.0
# Fields the overlay adds to the cached aggregate.
_HEALTH_OVERLAY_FIELDS = (
    "storage", "storage_status", "storage_corruption_count", "total_plans",
    "active_apply_operations", "approval_notifications", "f3",
    "historical_validation", "plan_store_scaling",
    # HAMCP-253: history-derived, so pending while validation runs.
    "record_acknowledgement", "manual_review_warning",
)
# Process-live fields a pending summary still reports.
# Build-time constants of every governance summary; never history-derived.
_HEALTH_STATIC_FIELDS = (
    "enabled", "external_approval_enabled", "ingress_approval_ui_configured",
    "approval_authority_version", "projection_failure_category_model",
)
_HEALTH_PENDING_LIVE_FIELDS = frozenset({
    "active_apply_operations", "historical_validation", "plan_store_scaling",
})


def _health_record_proof(
    observed: PlanRecordEvidence | None,
) -> tuple[str, tuple[int, int, int], str] | None:
    """The exact-bytes identity of one read, or ``None`` without a stat."""
    if observed is None or observed.stat is None:
        return None
    return (observed.path, observed.stat, observed.sha256)


def _validate_health_records(
    plans: list[ChangePlan], sensitive_values: tuple[str, ...]
) -> tuple[float, frozenset[str]]:
    """The elapsed time and the ids of the unsafe plans (HAMCP-829).

    No repository, provider, audit, lifecycle or cache access in this worker.

    The segment memo (HAMCP-171 D5) is created for, and dies with, this one
    job: it only reuses the pure scan of an identical string segment.
    """
    started = time.monotonic()
    memo = SegmentMemo(sensitive_values)
    unsafe: set[str] = set()
    for plan in plans:
        try:
            _require_safe_persisted_plan(
                plan, sensitive_values, segment_memo=memo
            )
        except GovernanceError:
            unsafe.add(plan.plan_id)
    return (time.monotonic() - started) * 1000.0, frozenset(unsafe)
