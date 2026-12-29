"""Beta 20 activation of the accepted F3 executor and adapter families."""

from __future__ import annotations

import asyncio
import bisect
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid
from types import MappingProxyType, SimpleNamespace
from typing import Any, Awaitable, Callable

from ..errors import ErrorCode, GovernanceError
from ..request_context import observe_provider_frame, observe_provider_send
from ..cooperative import yield_to_due_work
from .health_scan import HealthScanFence
from ..governance.task_storage import (
    ExecutionTaskStorageError,
    TaskHealthSnapshotSuperseded,
    listed_names,
)
from ..governance.operational_lifecycle import LifecycleGatewayError
from ..f3.executor import (
    CORE_AUTHORITY_RECOVERING,
    DispatchAuthorityRefused,
    PreIntentRetryRequired,
    SharedOperationExecutor,
)
from ..ha_core_readmission.routes import (
    CORE_AUTHORITY_CHANGED_SINCE_PLAN,
    CORE_LEASE_REFUSED,
    CORE_LEASE_STALE_PLAN,
    CORE_REQUIREMENT_UNMAPPED,
    CoreLeaseDecision,
    INPUT_SELECT_PROFILE,
    f3_entry_admission_profiles,
    f3_requirements,
)
from ..ha_core_readmission.runtime import core_recovery_window
from ..f3.contracts import (
    LockMode,
    LockRequest,
    LockScope,
    NormalizedOperationOutcome,
    ObservationResult,
    VerificationResult,
)
from ..governance.set_aside import (
    MissingRecord,
    SetAsideChange,
    StartSurvey,
    changes_with_a_missing_record,
    prove_locks,
    stored_lock_hash,
)
from ..f3.locks import (
    DurableLockError,
    DurableLockStore,
    HoldReleaseResult,
    LockConflict,
    LockLeaseExpired,
    LockOwnershipError,
    LockStorageError,
    LockWaitCancelled,
    SetAsideLocks,
    StaleRecoveryAction,
    StaleRecoveryDecision,
    publish_set_aside_locks,
)
from ..f3.models import (
    EXECUTION_CLASS_POST_INTENT,
    EXECUTION_CLASS_PRE_INTENT,
    EXECUTION_CLASS_TERMINAL_POST_INTENT,
    EXECUTION_CLASS_TERMINAL_PRE_DISPATCH,
    EXECUTION_CLASS_VERIFIED_NO_DISPATCH,
    ExecutionIdentity,
    ExecutorTiming,
    LockHandle,
    LockOwner,
    LockTiming,
    LockToken,
    SHA256_PATTERN,
    parse_timestamp,
    validate_identifier,
    validate_sha256,
)
from ..f3.persistence import (
    MAX_EXECUTION_EVENTS,
    PRE_INTENT_BOUND_REASON,
    PRE_INTENT_SETTLE_BOUND,
    RECORD_AUDIT_PENDING_REASON,
    DuplicateExecutionActive,
    ExecutionClaimLost,
    ExecutionRecordCorrupt,
    ExecutionStorageError,
    record_audit_pending,
)
from ..f3.operational_adapter import (
    OperationalAdministrationAdapter,
    validate_operational_executor_timing,
)
from ..f3.operational_models import (
    CAPABILITY_IDENTITIES,
    EVIDENCE_DEADLINE_SECONDS,
    LEGACY_PROVIDER_IDENTITIES,
    OPERATIONAL_ADAPTER_ID,
    OPERATIONAL_EVIDENCE_PROJECTION_MODEL,
    OPERATIONAL_PREPARED_AUTHORITY_MODEL,
    OperationalAuthoritySnapshot,
    OperationalEvidenceProjection,
    OperationalPreparationRequest,
    RESTART_HOME_ASSISTANT,
    SUPERVISOR_ADDON_PROVIDER,
    SUPERVISOR_ADDON_PROVIDER_SLUG,
    reload_lock_key,
)
from ..f3_configuration.adapter import (
    PREDISPATCH_READ_WINDOW,
    ConfigurationOperationAdapter,
    PredispatchAuthorityRefused,
)
from ..f3_configuration.delete import ConfigurationDeleteAdapter
from ..f3_configuration.created_objects import (
    CreatedObjectDeleteAdapter,
    SceneCreateAdapter,
)
from ..f3_configuration.helper_options import HelperOptionsAdapter
from ..f3_configuration.gateway import ExistingConfigurationGatewayBridge
from ..f3_configuration.locks import lock_set_hash, resource_lock_key
from ..f3_configuration.migration import (
    _risk_evidence_hash,
    proposal_from_configuration_operation,
    proposal_from_legacy_automation_plan,
)
from ..f3_configuration.sequence import prepare_configuration_sequence
from ..f3_dashboard.adapter import (
    ADAPTER_ID as DASHBOARD_ADAPTER_ID,
    CAPABILITY_ID as DASHBOARD_CAPABILITY_ID,
    DashboardPreparationRequest,
    DashboardUpdateAdapter,
)
from ..f3_dashboard.identity import (
    LEGACY_PROVIDER_AUTHORITY_MODEL,
    operational_identity_from_mapping,
)
from ..f3_dashboard.constants import (
    PRE_NATIVE_DASHBOARD_PROVIDER,
    PRE_NATIVE_DASHBOARD_TOOL,
)
from ..f3_dashboard.errors import DashboardFoundationError
from ..governance.models import (
    ApprovalPolicyClass,
    ApprovalState,
    ChangeOperation,
    ChangeVerification,
    PlanStatus,
    StepExecutionStatus,
)
from ..governance import dashboard_metadata as dashboard_metadata_contract
from ..governance import dashboard_metadata_planning
from ..governance import scene_configuration as scene_configuration_contract
from ..governance import scene_configuration_planning
from ..governance import helper_options as helper_options_contract
from ..governance import input_select_option as input_select_contract
from ..governance.helper_state import (
    HELPER_STATE_PROVIDER_SLUG,
    helper_state_provider_evidence,
)
from ..governance.normalize import stable_hash
from ..providers.native_operational import (
    NATIVE_PROVIDER,
    NATIVE_PROVIDER_SLUG,
    native_provider_evidence,
)
from ..providers import addon_options, supervisor_addons
from ..governance import configuration_rollback_eligibility as inverse_eligibility
from ..governance.policy import POLICY_VERSION
from ..governance.entity_metadata import (
    ENTITY_METADATA_CAPABILITY_IDENTITY,
    ENTITY_METADATA_NOT_DISPATCHED_EVENT,
    ENTITY_METADATA_NOT_DISPATCHED_OUTCOME,
    ENTITY_METADATA_NOT_DISPATCHED_TEXT,
    ENTITY_METADATA_BINDINGS_KEY,
    ENTITY_METADATA_RESOURCE_TYPE,
    MANAGED_FIELDS as ENTITY_METADATA_MANAGED_FIELDS,
    entry_errors as entity_metadata_entry_errors,
    entry_fingerprint as entity_metadata_entry_fingerprint,
)
from ..governance import entity_metadata_planning
from ..governance import entity_availability_exposure_planning
from ..governance import configuration_delete_planning
from ..governance import created_object_delete_planning
from ..governance import created_object_identity
from ..governance import created_object_delete as created_object_delete_contract
from ..governance import created_object_rollback
from ..governance import helper_options_planning
from ..governance.helper_options_flows import HelperOptionsFlowLedger
from ..governance.entity_availability_exposure import (
    BINDINGS_KEY as AVAILABILITY_EXPOSURE_BINDINGS_KEY,
    CAPABILITY_IDENTITIES as AVAILABILITY_EXPOSURE_CAPABILITY_IDENTITIES,
    RESOURCE_TYPES as AVAILABILITY_EXPOSURE_RESOURCE_TYPES,
    entry_errors as availability_exposure_entry_errors,
)
from ..governance.configuration_delete import (
    ACTION as CONFIGURATION_DELETE_ACTION,
    CAPABILITY_IDENTITIES as CONFIGURATION_DELETE_CAPABILITY_IDENTITIES,
    PROFILE as CONFIGURATION_DELETE_PROFILE,
    intent as configuration_delete_intent,
)
from ..governance import label_registry_planning
from ..governance.label_registry import (
    CAPABILITY_IDENTITIES as LABEL_CAPABILITY_IDENTITIES,
    CORE_CAPABILITY as LABEL_CORE_CAPABILITY,
    LABEL_RESOURCE_TYPE,
)
from ..governance.resources import (
    STORAGE_HELPER_UNRECOGNIZED_FIELD_UNDO,
    UPDATE_ONLY_HELPER_TYPES,
    resource_fingerprint,
    storage_helper_restore_proposal,
    storage_helper_unrecognized_fields,
)
from ..governance.task_models import (
    ExecutionTask,
    ExecutionTaskState,
    TERMINAL_TASK_STATES,
)
from ..governance.storage import (
    ChangePlanStorageError,
    NOTHING_SET_ASIDE,
    TERMINAL_STATUSES,
    fence_follows,
    is_terminal_plan,
    name_is_free,
)
from ..governance.task_storage import ExecutionTaskStorageError
from ..request_context import begin_request, current_telemetry, end_request
from .registry import (
    HELPER_STATE_REGISTRATION,
    INPUT_SELECT_REGISTRATION,
    OPERATIONAL_REGISTRATIONS,
    ClosedAdapterRegistry,
)
from . import dispatch_facts as dispatch_projection
from . import pre_dispatch_reasons
from .dispatch_facts import (
    PROVIDER_CALL_NOT_SENT,
    PHASE_SEND_UNCERTAIN,
    ChildFacts,
    DispatchFacts,
    child_facts,
    dispatch_facts,
    legacy_dispatch_facts,
)
from .repository import (
    ACTIVE_RECOVERY_CHECKPOINT_LIMIT,
    ChildExecutionRepository,
    UnrecordedLockAuthorityError,
    MAX_F3_PUBLIC_TASKS,
    RECOVERY_DECLARATION_PAGE_SIZE,
    TERMINAL_OBLIGATION_MAX_ATTEMPTS,
    TERMINAL_OBLIGATION_MODEL,
    TERMINAL_OBLIGATION_SCHEMA_VERSION,
    UNRECORDED_LOCKS_BOUND_CODE,
    UNRECORDED_LOCKS_OTHER_CLAIM_CODE,
    canonical_hash,
    child_declaration,
    declared_record_operation,
    deterministic_child_id,
)


F3_RUNTIME_MODEL = "f3-runtime-integration-v1"
F3_EXECUTION_AUTHORITY = "f3_child_sequence"
_INVERSE_LOCK_CAPABILITIES = {"update_automation_configuration", "update_script_configuration"}
PRODUCTION_LOCK_TIMING = LockTiming(120, 20, 0, 0.05)
RECOVERY_CADENCE_SECONDS = 30
# HAMCP-789/797: one sweep reads at most this many obligation files, acts on
# at most this many that are due, and waits this long after a failed duty. The
# drain and the children that end in the same sweep share both limits.
# The four-action limit covers obligation files only. Expired locks are checked
# separately and may also be released in the same sweep, while time remains
# within the sweep's five-second budget.
TERMINAL_OBLIGATION_READS = 16
TERMINAL_OBLIGATION_ACTIONS = 4
TERMINAL_OBLIGATION_RETRY_SECONDS = 30
TERMINAL_OBLIGATION_RETRY_LIMIT_SECONDS = 3_600
# HAMCP-752: for this long after its dispatch intent, a pending
# observation-only operational child (a backup or lifecycle readback) is
# eligible again when the lock lease its last pass holds expires, instead of
# after the doubling backoff: no pass waits on a live lease, and the result is
# read every lease.  The doubling to the 300 s cap resumes afterwards.
PROMPT_OBSERVATION_WINDOW_SECONDS = 600
RECOVERY_BATCH_SIZE = ACTIVE_RECOVERY_CHECKPOINT_LIMIT
RECOVERY_SWEEP_TIME_BUDGET_SECONDS = 5.0
# An idle historical-cursor write may wait for an active deep-health fence at
# most this many consecutive fenced sweeps; the next sweep advances it
# regardless. Any unfenced sweep restores the full allowance.
RECOVERY_CURSOR_HEALTH_DEFERRAL_LIMIT = 3
ORPHAN_RECOVERY_SCAN_LIMIT = RECOVERY_DECLARATION_PAGE_SIZE
# HAMCP-797: children set aside for an open Core restart window, per phase and
# sweep. A phase that stops there resumes at the next child.
CORE_WAITER_LIMIT = 64
ORPHAN_RECONCILIATION_REASON = "orphaned_terminal_parent_recovery"
# O3: a durable operator cancel is recorded on the child before any provider
# contact; recovery and projection honor it by this exact marker.
OPERATOR_CANCEL_REASON = "operator_cancel_requested"
ORPHAN_RECONCILIATION_RESULT = "orphaned_pre_dispatch_child_reconciled"
# HAMCP-263: a post-intent child under an already-terminal parent receives one
# read-only readback that terminalizes only the child and releases its locks.
TERMINAL_PARENT_READBACK_RESULT = "terminal_parent_child_readback_settled"
TERMINAL_PARENT_READBACK_PENDING = "terminal_parent_child_readback_pending"
# HAMCP-263 R1: durable marker written before that readback can terminalize
# the child and cleared only after its last exact-owner lock is released, so
# an interrupted cleanup resumes on a later sweep (including after restart).
TERMINAL_PARENT_CLEANUP_PENDING = "terminal_parent_child_cleanup_pending"
# HAMCP-797: exactly what ``ChangePlanRepository.recover_incomplete`` writes on
# an interrupted first-contract plan, which gets no ``execution_outcome``.
_FIRST_CONTRACT_RESTART_MARK = {
    "error_code": "automation_apply_failed",
    "reason": "An incomplete apply was detected after server restart.",
}
# HAMCP-797: the reason the executor gives a hold on an unresolved dispatch.
UNRESOLVED_DISPATCH_HOLD_REASON = "manual_review_unresolved_dispatch"
# HAMCP-797: why a sent child was settled without a read after its parent ended.
TERMINAL_PARENT_UNVERIFIED_REASON = "terminal_parent_unverified"
# HAMCP-898: why a sent child was settled without a read when its plan names
# the retired ha-mcp provider.
RETIRED_PROVIDER_UNVERIFIED_REASON = "retired_provider_unverified"
# HAMCP-797, D137b: the closed set whose unconfirmed lock ends 24 hours after
# the operation was sent. A new capability is not in it by itself.
_TIMED_HOLD_CAPABILITIES = frozenset(
    {
        "create_full_home_assistant_backup",
        "reload_home_assistant_configuration_domain",
        "restart_installed_home_assistant_addon",
        "restart_engineering_addon_self",
        "restart_home_assistant_core",
    }
)
_TIMED_HOLD_PERIOD = timedelta(hours=24)
# HAMCP-898: the one operation of the retired ha-mcp provider that is not in the
# timed set. A hold on it would last for ever, so its own locks end with its
# settlement, as after the one final read of a dashboard save.
_HA_MCP_RELEASED_CAPABILITIES = frozenset({DASHBOARD_CAPABILITY_ID})
# HAMCP-732: the one operation that takes its own Core authority away, and the
# closes of the Core connection that a restart causes.
_CORE_RESTART_CAPABILITY = "restart_home_assistant_core"
_CORE_RESTART_REQUIREMENTS = f3_requirements(
    SimpleNamespace(
        capability_id=_CORE_RESTART_CAPABILITY, operation=RESTART_HOME_ASSISTANT
    )
)
_CORE_RESTART_CLOSE_CAUSES = frozenset(
    {"transport_error", "server_closed", "heartbeat_timeout"}
)
_TIMED_HOLD_RELEASE_REASON = "unconfirmed_24h_release"
_VERIFIED_HOLD_RELEASE_REASON = "verified_resolution"
# HAMCP-797 (rule 4): what must be zero before an older version is installed.
_DOWNGRADE_DUTIES = (
    "child_not_finished",
    "parent_not_finished",
    "audit_tail_undelivered",
    "hold_not_made",
    "timed_hold_waiting",
    "release_audit_owed",
    "parent_cleanup_pending",
    "unsent_lock_cleanup",
    "finished_lock_cleanup",
    "lock_undetermined",
    "obligation_file",
)
_HOLD_RELEASE_EVENT = "conflict_hold_release_recorded"
# HAMCP-797: held until an administrator releases it, like every undo.
_LASTING_HOLD_CAPABILITIES = frozenset(
    {
        "start_installed_home_assistant_addon",
        "stop_installed_home_assistant_addon",
        "update_installed_home_assistant_addon",
        "set_installed_home_assistant_addon_options",
    }
)
# HAMCP-860 (A2.8): every add-on operation Engineering can send through
# Supervisor. Closed: a new one must also be in the timed or the lasting set.
_NATIVE_ADDON_CAPABILITIES = _LASTING_HOLD_CAPABILITIES | {
    "restart_installed_home_assistant_addon",
    "restart_engineering_addon_self",
}
# HAMCP-797: no rollback plan is ever built with these operations, so such a
# child is not an undo even when its plan is gone. Closed: anything new is held.
_NEVER_AN_UNDO_CAPABILITIES = frozenset(
    {"set_exact_input_boolean_state", "update_existing_dashboard"}
)
# HAMCP-878: an administrator releases a hold whose plan or parent task is gone.
RELEASE_HOLD_WITHOUT_PLAN = "release_hold_without_plan"
_HOLD_RELEASE_DECIDED_EVENT = "f3_hold_release_decided"
_RELEASED_WITHOUT_PLAN_REASON = "released_without_plan"
_HOLD_PROOF_VERIFIED = "verified"
_HOLD_PROOF_24_HOURS = "unconfirmed_24h"
# The key every configuration change shares with an undo of such a change.
_SHARED_CORE_KEY = "home_assistant:core"
RECONCILIATION_LIST_LIMIT = 100
# HAMCP-263: expired leases of a terminal post-intent child with a decided
# outcome are released; an unresolved manual-review child keeps only its
# declared target keys and releases its shared dependency keys.
TERMINAL_POST_INTENT_LOCK_RELEASE = "terminal_post_intent_lock_release"

# HAMCP-777: what a refused step says when a damaged record is in the way. The
# backup sentences are one fixed rule; keep the wording.
_RESTORE_WHOLE_BACKUP = (
    "Restore the add-on backup from before the damage: the whole backup, not "
    "one file. Restore an add-on backup only when more than 24 hours have "
    "passed since that backup finished. If not, stop the add-on and wait "
    "before you restore. The add-on starts by itself after a restore."
)
# A stored task text ends after 320 characters, too few for the rule. The task
# stores this sentence; ``pre_dispatch_refusal`` answers with the whole rule.
_RESTORE_WHOLE_BACKUP_STORED = (
    "Restore the whole add-on backup from before the damage, but only one "
    "that finished more than 24 hours ago."
)
_SET_ASIDE_REFUSAL = (
    "Change {plan_id} is set aside because its stored record is damaged or "
    "cannot be used. It reserves a lock this operation needs. Nothing was "
    "sent for this step. "
)
_ENDS_AFTER_SEND = (
    "That lock ends by itself 24 hours after the change was sent."
)
# HAMCP-878: why the page offers no action for a hold.
_SET_ASIDE_HOLD_NOTE = (
    "This change is set aside because its stored record is damaged or cannot "
    "be used. Its lock cannot be released here. "
)
_UNREADABLE_HOLD_NOTE = (
    "The stored record of this step could not be read. Its lock cannot be "
    "released here. Restart the add-on once. If this stays: "
    + _RESTORE_WHOLE_BACKUP
)
_UNREADABLE_TASK_REFUSAL = (
    "A stored task record could not be read, so it is not known which locks "
    "it needs. Nothing was sent for this step. Restart the add-on once. If "
    "this stays: " + _RESTORE_WHOLE_BACKUP_STORED
)
# The check of a refusal, by the kind of text that replaces its detail.
_LOCK_CHECK = "lock_acquisition"
_LEGACY_TASK_CHECK = "legacy_task_conflict"
MAX_REFUSAL_DETAILS = 64


@dataclass(frozen=True)
class _HoldWithoutPlan:
    """HAMCP-878: a hold an administrator may release, as it was checked."""

    declaration: dict[str, Any]
    runtime: dict[str, Any]
    record: Any
    rows: tuple[Any, ...]
    owner: LockOwner
    proof: str
    missing: tuple[str, ...]

    @property
    def rows_hash(self) -> str:
        return stable_hash({"rows": [item.to_dict() for item in self.rows]})

    def binding(self) -> tuple[int, str, str, str]:
        """What the page showed and the click must still find."""

        return (
            self.runtime["record_generation"],
            self.declaration["prepared_operation_hash"],
            self.proof,
            self.rows_hash,
        )


@dataclass(frozen=True)
class _TerminalDuties:
    """What a finished child is still owed, from its record and lock rows.

    The two duties are independent: a refused audit write never moves the
    lock's time, and a waiting lock never holds back the audit.
    """

    audit: bool
    lock_step: str | None
    lock_due: datetime | None
    disposition: str

    @property
    def open(self) -> bool:
        return self.audit or self.lock_step is not None


def _obligation_progress() -> dict[str, Any]:
    """What one sweep has done with the obligation files so far.

    A read, an action and a change are noted before they are tried, so an
    error on the way can neither exceed a limit nor hide a change.
    """

    return {"read": set(), "acted": 0, "changed": False, "error": None}


def _obligation_limit_reached(progress: dict[str, Any]) -> bool:
    return (
        len(progress["read"]) >= TERMINAL_OBLIGATION_READS
        or progress["acted"] >= TERMINAL_OBLIGATION_ACTIONS
    )


# HAMCP-271: every configuration capability shares this adapter and its one
# exact readback; it has the same 120 s lease and evidence window.
CONFIGURATION_ADAPTER_ID = "configuration_operation"


_CONFIGURATION_PLAN_OPERATIONS = frozenset(
    {
        ChangeOperation.CREATE_AUTOMATION,
        ChangeOperation.UPDATE_AUTOMATION,
        ChangeOperation.CONFIGURATION_PLAN,
    }
)


def _terminal_parent_readback_operations() -> dict[str, Any]:
    """HAMCP-271: families whose stranded post-intent child may be settled.

    Maps an adapter id to its eligible capability ids (``None`` admits every
    capability the registry assigns to that adapter, each then requiring a
    plan operation in ``_CONFIGURATION_PLAN_OPERATIONS``) and the plan
    operation each requires. Only families with an exact read-only readback and a lease
    no longer than their evidence window are listed. Backup, reload and
    restarts keep their own long windows; fan and power are separate. Built
    at call time so it always reflects the imported adapter identities.
    """

    return {
        DASHBOARD_ADAPTER_ID: {
            DASHBOARD_CAPABILITY_ID: ChangeOperation.UPDATE_DASHBOARD,
        },
        CONFIGURATION_ADAPTER_ID: None,
        OPERATIONAL_ADAPTER_ID: {
            HELPER_STATE_REGISTRATION[0]: (
                ChangeOperation.SET_INPUT_BOOLEAN_STATE
            ),
            INPUT_SELECT_REGISTRATION[0]: (
                ChangeOperation.SET_INPUT_SELECT_OPTION
            ),
        },
    }
# O9: abandoned pre-intent work whose dispatch authority has expired keeps its
# bounded retries for this long after the durable expiry, then is rejected
# before dispatch.  Backoff only grows, so at most a handful of retries fit.
EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS = 600
PERSISTED_AUDIT_EVENT_MODEL = "f3-persisted-audit-event-v1"
_RECOVERY_MODE_CHECKPOINT = "checkpoint"
_RECOVERY_MODE_POST_INTENT = "post_intent"
_RECOVERY_MODE_PRE_INTENT = "pre_intent"
_RECOVERY_MODE_TERMINAL_PROJECTION = "terminal_projection"
_RECOVERY_READINESS: ContextVar[tuple[object, int] | None] = ContextVar(
    "f3_recovery_readiness", default=None
)
_ACTIVE_F3_CHILD: ContextVar[str | None] = ContextVar(
    "f3_active_child", default=None
)
# HAMCP-797: one item, the runtime facts an administrator's release is bound to.
_BOUND_CHILD_FACTS: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "f3_bound_child_facts", default=None
)
# HAMCP-177 R1 (display only): a dashboard refusal proven to precede the
# setter tools/call keeps its post-intent F3 phase and stored counters; the
# client results and audit state that no setter request was sent.
SETTER_CALL_NOT_SENT = "setter_call_not_sent"
SETTER_NOT_SENT_COUNTS_BASIS = "saved_dispatch_intent_no_setter_call"
SETTER_NOT_SENT_FIELDS = {
    "provider_dispatch_occurred": False,
    "dispatch_performed": False,
    SETTER_CALL_NOT_SENT: True,
    "changed_by_engineering": False,
    "intent_recorded": True,
    "attempt_counts_basis": SETTER_NOT_SENT_COUNTS_BASIS,
}


_CHILD_AUDIT_FACT_KEYS = (
    "dispatch_phase",
    PROVIDER_CALL_NOT_SENT,
    "dispatch_performed",
    "provider_dispatch_occurred",
    "changed_by_engineering",
)


def _child_audit_facts(event_type: Any, facts: ChildFacts) -> dict[str, Any]:
    """Design section 5.1 child-audit qualifiers for one replayed event."""

    if event_type == "preflight_noop_verified":
        if facts.phase == dispatch_projection.PHASE_ALREADY_PRESENT:
            return {"dispatch_phase": facts.phase}
        return {}
    if event_type != dispatch_projection.DISPATCH_RESULT_EVENT:
        return {}
    value: dict[str, Any] = {"dispatch_phase": facts.phase}
    if (
        facts.phase == dispatch_projection.PHASE_INTENT_RECORDED_NOT_SENT
        and not facts.setter_proof
    ):
        value.update({PROVIDER_CALL_NOT_SENT: True, "dispatch_performed": False})
    elif facts.phase == dispatch_projection.PHASE_SENT_REJECTED_NO_MUTATION:
        value.update(
            {"provider_dispatch_occurred": True, "changed_by_engineering": False}
        )
    elif facts.phase == dispatch_projection.PHASE_SENT_FAILED_MUTATION_UNPROVEN:
        value.update(
            {"provider_dispatch_occurred": True, "changed_by_engineering": None}
        )
    return value


def _setter_call_not_sent_recorded(declaration: Any, record: Any) -> bool:
    """Whether a dashboard child's dispatch result proves no setter call.

    HAMCP-181: a thin wrapper over the single shared (b) predicate.
    """

    return dispatch_projection.is_dashboard_setter_not_sent(
        declaration["capability_id"], record
    )


def _dispatch_authority_expiry(plan: Any) -> datetime:
    """Return the earliest durable instant after which the plan cannot run."""

    values = [plan.expires_at]
    if plan.approval is not None and plan.approval.approval_expires_at:
        values.append(plan.approval.approval_expires_at)
    instants = [datetime.fromisoformat(value) for value in values]
    if any(item.tzinfo is None for item in instants):
        raise ValueError("plan expiry is not timezone-aware")
    return min(instants)


def _historical_policy(plan: Any) -> bool:
    """Whether the plan was decided under another policy version."""

    return bool(
        plan.policy_decision is not None
        and plan.policy_decision.policy_version != POLICY_VERSION
    )


def _ha_mcp_plan_reason(plan: Any) -> str | None:
    """HAMCP-898: the closed reason when a stored plan names ha-mcp, else None.

    A plan keeps its provider for life. Nothing sends or reads through ha-mcp
    any more, so such a plan is only loaded, shown and ended.
    """

    operational = getattr(plan, "operational", None)
    if operational is None:
        return None
    provider = getattr(operational, "provider", None)
    if plan.operation is not ChangeOperation.UPDATE_DASHBOARD:
        legacy = LEGACY_PROVIDER_IDENTITIES.get(plan.operation.value)
        return (
            "operational_plan_predates_native_provider"
            if legacy is not None and provider == legacy
            else None
        )
    # HAMCP-641: a dashboard save that went through ha-mcp holds a v1 authority.
    baseline = getattr(operational, "baseline", None)
    identity = (
        baseline.get("dashboard_operational_identity")
        if isinstance(baseline, dict)
        else None
    )
    authority = identity.get("authority") if isinstance(identity, dict) else None
    evidence = getattr(operational, "provider_capability_evidence", None)
    return (
        "dashboard_plan_predates_native_save"
        if provider == PRE_NATIVE_DASHBOARD_PROVIDER
        or (
            isinstance(authority, dict)
            and authority.get("model") == LEGACY_PROVIDER_AUTHORITY_MODEL
        )
        or (
            isinstance(evidence, dict)
            and evidence.get("tool") == PRE_NATIVE_DASHBOARD_TOOL
        )
        else None
    )


def _unsent_end_codes(retired_provider: bool) -> tuple[str, ...]:
    """Why recovery ended a never-sent child."""

    return ("provider_not_admitted" if retired_provider else "plan_expired",)


def _refuse_ha_mcp_plan(plan: Any) -> None:
    """HAMCP-898: refuse such a plan by name, before any read or send."""

    reason = _ha_mcp_plan_reason(plan)
    if reason is not None:
        raise GovernanceError(
            ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
            details={"resource_id": plan.plan_id, "reason": reason},
            retryable=False,
        )


def _operator_cancelled(record: Any) -> bool:
    """Return whether a child carries a durable pre-intent operator cancel."""

    return bool(
        record is not None
        and record.terminal
        and record.dispatch_intent is None
        and record.normalized_outcome == "cancelled_pre_dispatch"
        and any(
            event.get("event_type") == "execution_cancelled"
            and OPERATOR_CANCEL_REASON
            in tuple(event.get("diagnostic_codes") or ())
            for event in record.events
        )
    )


def _configuration_capability(operation: Any) -> str:
    """The contract-v2 F3 capability identity of one plan operation."""

    if operation.action == created_object_delete_contract.ACTION and (
        created_object_delete_contract.is_intent(operation.proposed_config)
    ):
        # HAMCP-298: a created scene/helper delete has its own identity; an
        # unreviewed type maps to no adapter, so the plan cannot prepare.
        return created_object_delete_contract.CAPABILITY_IDENTITIES.get(
            created_object_identity.created_type(operation) or "",
            "delete_created_unreviewed_configuration",
        )
    resource = operation.helper_type or operation.resource_type
    return f"{operation.action}_{resource}_configuration"


def _refuse_unmapped_f3_operation(prepared: object) -> None:
    """R6: name an F3 operation with no Core route before any lease attempt."""

    if "core.unsupported_f3_operation" in f3_requirements(prepared):
        raise DispatchAuthorityRefused(CORE_REQUIREMENT_UNMAPPED)


def _acquire_f3_lease(
    runtime: Any, prepared: object, plan_created_at: str | None
) -> CoreLeaseDecision:
    """One Core lease decision, classified by Core under the same lock.

    HAMCP-276 R1-M1: the wrappers report from this decision and never
    re-read Core authority to infer why it refused.  A runtime without
    ``acquire_f3_decision`` keeps the plain lease and the generic reason; an
    unrecognized decision is a refusal.
    """

    decide = getattr(runtime, "acquire_f3_decision", None)
    if not callable(decide):
        authority = runtime.acquire_f3(prepared, plan_created_at=plan_created_at)
        return CoreLeaseDecision(
            authority=authority,
            refusal=None if authority is not None else CORE_LEASE_REFUSED,
        )
    decision = decide(prepared, plan_created_at=plan_created_at)
    if not isinstance(decision, CoreLeaseDecision):
        return CoreLeaseDecision(authority=None, refusal=CORE_LEASE_REFUSED)
    return decision


def _refused_lease(decision: CoreLeaseDecision) -> DispatchAuthorityRefused:
    if decision.refusal == CORE_LEASE_STALE_PLAN:
        return DispatchAuthorityRefused(CORE_AUTHORITY_CHANGED_SINCE_PLAN)
    return DispatchAuthorityRefused("dispatch_authority_unavailable")


class _CoreDispatchAuthorityGuard:
    """Bind one F3 dispatch to the exact current Core authority generation."""

    def __init__(self, runtime: Any, plan_created_at: str):
        self.runtime = runtime
        self.plan_created_at = plan_created_at
        # The adapter's dispatch-window authorizer reads these; they are set
        # only by the executor's own acquire/consume calls.
        self.authority: object | None = None
        self.commits: object | None = None

    async def acquire(
        self, prepared: object, preflight: object
    ) -> object | None:
        del preflight
        _refuse_unmapped_f3_operation(prepared)
        # A mutation may not rely on the periodic snapshot alone.  Re-run the
        # bounded two-observation contract after final adapter preflight and
        # before approval consumption; any Core drift retires the old lease.
        await self.runtime.reconcile_once("mutation_pre_dispatch")
        decision = _acquire_f3_lease(
            self.runtime, prepared, self.plan_created_at
        )
        self.authority = decision.authority
        # A granted lease is always returned; a refused lease stays None for
        # the executor's generic refusal, and only a lease Core refused as
        # stale is named (HAMCP-276).
        if self.authority is None and decision.refusal == CORE_LEASE_STALE_PLAN:
            raise DispatchAuthorityRefused(CORE_AUTHORITY_CHANGED_SINCE_PLAN)
        return self.authority

    def consume(self, authority: object) -> object | None:
        commits = self.runtime.consume(authority)
        if authority is self.authority:
            self.commits = commits
        return commits

    def authorizes_current_call(self) -> bool:
        authority, commits = self.authority, self.commits
        if authority is None or commits is None:
            return False
        return self.runtime.revalidate(authority, commits) is True

    def revalidate(self, authority: object, commits: object) -> bool:
        return self.runtime.revalidate(authority, commits)

    def release(self, authority: object) -> bool:
        return self.runtime.release(authority)

    def finish(self, commits: object) -> bool:
        return self.runtime.finish(commits)


def _persisted_audit_event_id(
    child_id: str, event: dict[str, Any]
) -> str:
    """Return the stable identity of one validated persisted F3 event."""

    validate_identifier(child_id, field_name="child_id")
    if (
        not isinstance(event, dict)
        or type(event.get("sequence")) is not int
        or event["sequence"] < 1
    ):
        raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
    value = {
        "model": PERSISTED_AUDIT_EVENT_MODEL,
        "child_id": child_id,
        "event_sequence": event["sequence"],
        "event": event,
    }
    try:
        canonical = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GovernanceError(
            ErrorCode.EXECUTION_TASK_STORAGE_ERROR
        ) from exc
    return hashlib.sha256(canonical).hexdigest()


def _approval_bundle_hash(plan: Any) -> str:
    approval = plan.approval
    elevated = approval.elevated_risk_acknowledgement
    return stable_hash(
        {
            "authority_version": approval.authority_version,
            "channel": approval.channel,
            "approver_principal": approval.approver_principal,
            "principal_separation_enforced": approval.principal_separation_enforced,
            "bound_plan_hash": approval.bound_plan_hash,
            "approval_kind": approval.approval_kind,
            "approval_expires_at": approval.approval_expires_at,
            "policy_decision_hash": approval.policy_decision_hash,
            "policy_class": approval.policy_class,
            "bundle_state": approval.bundle_state,
            "same_principal_confirmed": approval.same_principal_confirmed,
            "elevated": None if elevated is None else {
                "action_kind": elevated.kind.value,
                "state": elevated.state.value,
                "principal": elevated.approver_principal,
                "bound_plan_hash": elevated.bound_plan_hash,
                "policy_decision_hash": elevated.policy_decision_hash,
                # HAMCP-213 D1: present only on a safety-critical
                # acknowledgement, so authority-v3 bundle hashes are unchanged.
                **_safety_critical_bundle_fields(elevated),
            },
        }
    )


def _safety_critical_bundle_fields(record: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if record.safety_critical_projection_hash is not None:
        fields["safety_critical_projection_hash"] = (
            record.safety_critical_projection_hash
        )
    if record.acknowledged_objects is not None:
        fields["acknowledged_objects"] = [
            dict(row) for row in record.acknowledged_objects
        ]
    return fields


def _remove_restart_marks(plan: Any) -> None:
    """HAMCP-889: undo exactly what the start wrote on an unfinished v2 plan."""

    if plan.configuration_check_status == "not_run_after_restart":
        plan.configuration_check_status = "not_run"
    for operation in plan.operations:
        if operation.execution_receipt != _STEP_RESTART_MARK:
            continue
        # 2.20.0 left it also on a step that it sent afterwards.
        operation.execution_receipt = None
        if (
            operation.execution_status
            is StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE
        ):
            operation.execution_status = StepExecutionStatus.PENDING


# HAMCP-883, HAMCP-911: the text ``ChangePlanRepository.recover_incomplete``
# writes on an interrupted plan of which it saw no write.
_START_FAILURES = (
    (
        "operational_provider_unavailable",
        "An operational apply was interrupted before provider dispatch.",
    ),
    (
        "backup_creation_failed",
        "An operational apply was interrupted before provider dispatch.",
    ),
    (
        "configuration_apply_failed",
        "A non-mutating operation failure was recovered after server restart; "
        "execution was not resumed.",
    ),
)


# For a plan stored as failed for another reason, although a step of it was sent,
# when it has no text of its own.
_ALREADY_FAILED = {
    "error_code": "configuration_apply_failed",
    "reason": (
        "The plan was already stored as failed. Its sent steps are still "
        "checked, and no further step is sent."
    ),
}


def _has_start_text(plan: Any) -> bool:
    """Whether the plan's failure text is exactly what the start writes."""

    info = plan.failure_information
    if not info:
        return False
    if plan.contract_version == 1:
        return info == _FIRST_CONTRACT_RESTART_MARK
    return (
        info.get("error_code"), info.get("reason")
    ) in _START_FAILURES and not any(
        value
        for key, value in info.items()
        if key not in {"error_code", "reason"}
    )


def _only_interrupted(plan: Any) -> bool:
    """Whether only the start's own marks say that ``plan`` failed; read-only."""

    failed = plan.status is PlanStatus.FAILED
    # The start always writes its text: failed without it is not its own.
    if (failed or plan.failure_information) and not _has_start_text(plan):
        return False
    if (
        failed
        and plan.contract_version != 1
        and plan.execution_outcome != "not_applied"
    ):
        return False
    # While a sent step is still checked, its plan stores that step as failed.
    checking = plan.execution_outcome == "observing" and plan.status in {
        PlanStatus.VERIFICATION_REQUIRED,
        PlanStatus.EXPIRED,
    }
    for operation in plan.operations:
        status = operation.execution_status
        marked = operation.execution_receipt == _STEP_RESTART_MARK
        if operation.failure_information or (
            operation.execution_receipt and not marked
        ):
            return False
        if status is StepExecutionStatus.PENDING:
            if marked:
                return False
        elif status is StepExecutionStatus.NOT_ATTEMPTED_DEPENDENCY_FAILURE:
            if not marked:
                return False
        elif status is StepExecutionStatus.FAILED:
            if not checking:
                return False
        elif status is not StepExecutionStatus.APPLIED_VERIFIED:
            return False
    return True


def _undo_restart_failure(plan: Any) -> bool:
    """Take back what the start wrote on ``plan``, in memory.

    False when anything else says that the plan failed; ``plan`` is unchanged.
    """

    if not _only_interrupted(plan):
        return False
    plan.failure_information = None
    _remove_restart_marks(plan)
    return True


def _ended_authority(plan: Any, now: datetime) -> ErrorCode | None:
    """HAMCP-912: which authority of ``plan`` has ended at ``now``, if any."""

    if now < _dispatch_authority_expiry(plan):
        return None
    if now >= datetime.fromisoformat(plan.expires_at):
        return ErrorCode.CHANGE_PLAN_EXPIRED
    return ErrorCode.EXTERNAL_APPROVAL_EXPIRED


_STEP_RESTART_MARK = {
    "write_attempted": False,
    "reason": "server_restart_after_incomplete_apply",
}


class RuntimeLockStore(DurableLockStore):
    """Apply child-declared selective hold policy at the core escalation hook."""

    def __init__(
        self,
        root: str,
        children: ChildExecutionRepository,
        *,
        event_sink: Callable[[dict[str, object]], None],
        now: Callable[[], datetime],
    ):
        super().__init__(root, event_sink=event_sink)
        self.children = children
        self.now = now
        self.integration = None

    def acquire_once(self, requests, *, owner, timing, now=None):
        requests = tuple(requests)
        try:
            return self._acquire_once(
                requests, owner=owner, timing=timing, now=now
            )
        except LockConflict:
            if self.integration is not None:
                self.integration._note_set_aside_refusal(
                    owner.task_id,
                    self.set_aside_blockers(requests, now=now or self.now()),
                )
            raise

    def _acquire_once(self, requests, *, owner, timing, now):
        if self.integration is not None and owner.operation_id in _INVERSE_LOCK_CAPABILITIES:
            try:
                transferred = self.integration._inverse_lock_acquire(
                    tuple(requests), owner=owner, timing=timing, now=now or self.now())
            except (LockOwnershipError, LockLeaseExpired) as exc:
                # Exact inverse refusal is not a durable-storage outage. Actual
                # LockStorageError still reaches the executor's fault handling.
                raise LockConflict(tuple(item.key for item in requests)) from exc
            if transferred is not None:
                return transferred
        return super().acquire_once(requests, owner=owner, timing=timing, now=now)

    def expired_records(self, *, now=None):
        """HAMCP-777: without the rows of a set-aside step, with one exception.

        One of the five timed operations that ended with a decided outcome
        gives its rows back like any other, but all of them together: a part
        that stays alone could never be proven again.
        """

        expired = super().expired_records(now=now)
        steps = self.set_aside_locks().steps
        if not steps:
            return expired
        lapsed = {(item.key, item.generation) for item in expired}
        stored = self.records()
        whole = {
            child_id
            for child_id in {item.task_id for item in expired} & set(steps)
            if self.integration is not None
            and self.integration._decided_set_aside_rows(child_id, stored)
            and all(
                (item.key, item.generation) in lapsed
                for item in stored
                if item.task_id == child_id
            )
        }
        return tuple(
            item
            for item in expired
            if item.task_id not in steps or item.task_id in whole
        )

    def release(self, handle, *, pre_dispatch_cleanup=False):
        # Acquisition-failure cleanup already holds the child transaction and
        # has terminal zero-dispatch authority; do not re-enter that transaction.
        if (not pre_dispatch_cleanup and self.integration is not None
                and handle.owner.operation_id in _INVERSE_LOCK_CAPABILITIES
                and self.integration._retain_inverse_locks(handle.owner.task_id)):
            return ()
        return super().release(handle, pre_dispatch_cleanup=pre_dispatch_cleanup)

    def recover_expired(self, decisions, **kwargs):
        if self.integration is not None:
            for record in self.records():
                decision = decisions.get((record.key, record.generation))
                if (decision is not None and decision.action == StaleRecoveryAction.RELEASE
                        and record.operation_id in _INVERSE_LOCK_CAPABILITIES
                        and self.integration._retain_inverse_locks(record.task_id)):
                    raise LockOwnershipError("inverse sequence ownership cannot be released for reacquisition")
        return super().recover_expired(decisions, **kwargs)

    def promote_to_conflict_hold(self, handle, *, reason_code: str) -> None:
        declaration = self.children.declaration(handle.owner.task_id)
        held = self.promote_selective_conflict_hold(
            handle,
            retained_keys=declaration["selective_hold_keys"],
            reason_code=reason_code,
        )
        self.children.update_runtime(
            handle.owner.task_id,
            changes={
                "selective_hold_tokens": [
                    {"key": item.key, "generation": item.generation, "mode": item.mode}
                    for item in held
                ],
                "selective_hold_promoted_at": self.now().isoformat(),
                "selective_hold_reason": reason_code,
            },
        )


class _DispatchDeadlineRepository:
    """Refuse an intent once the authority of its plan has ended.

    HAMCP-797 (R814-C01): reads, writes and lock waits before the intent can
    outlast the approval. The clock is read again inside the intent's own
    transaction, so only that write and the send right after it come later.
    Every other repository method delegates unchanged.
    """

    def __init__(self, repository, plan, now, stored_plan):
        self._repository = repository
        self._plan = plan
        self._now = now
        self._stored_plan = stored_plan
        # HAMCP-912: set when a step was refused and its authority had ended.
        self.ended: GovernanceError | None = None

    def __getattr__(self, name):
        return getattr(self._repository, name)

    def note_ended(self) -> None:
        code = _ended_authority(self._plan, self._now())
        self.ended = None if code is None else GovernanceError(code)

    def commit_dispatch_intent(self, task_id, **kwargs):
        def authorize():
            self.note_ended()
            if self.ended is not None:
                raise self.ended
            # HAMCP-881, HAMCP-886, HAMCP-911: a plan that already says it is
            # applied or failed, or why it failed, has no step to send.
            # Unreadable raises too.
            stored = self._stored_plan(self._plan.plan_id)
            if stored is None:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_NOT_FOUND)
            if (
                stored.status in {PlanStatus.APPLIED, PlanStatus.FAILED}
                # 2.20.0 left the text of the start on a plan that goes on.
                or (stored.failure_information and not _has_start_text(stored))
                or any(item.failure_information for item in stored.operations)
            ):
                raise GovernanceError(ErrorCode.DUPLICATE_APPLY_ATTEMPT)

        return self._repository.commit_dispatch_intent(
            task_id, authorize=authorize, **kwargs
        )


class _InverseAcquisitionRepository:
    """Preserve an exact inverse cancellation at atomic token publication.

    Reuse the existing lock writer with a guarded mutate_claimed boundary.
    Every other repository method delegates to the real repository unchanged.
    The guard runs after its durable read and owner/generation fence, before
    any write; it neither catches storage failures nor releases any locks.
    """

    record_locks = ChildExecutionRepository.record_locks

    def __init__(self, repository, declaration):
        self._repository = repository
        self._declaration = declaration

    def __getattr__(self, name):
        return getattr(self._repository, name)

    def mutate_claimed(self, task_id, *, owner_id, claim_generation, mutator):
        d = self._declaration

        def publish(record):
            if (
                task_id == d["child_id"]
                and record.identity == {
                    "task_id": d["child_id"], "plan_id": d["plan_id"],
                    "attempt_id": d["attempt_id"], "request_id": d["request_id"],
                    "owner_id": owner_id,
                }
                and record.prepared_operation_hash == d["prepared_operation_hash"]
                and record.operation == d["capability_id"]
                and record.target == {"target_type": d["target_type"], "target_id": d["target_id"]}
                and record.terminal
                and record.normalized_outcome == "cancelled_pre_dispatch"
                and record.dispatch_intent is None
                and record.dispatch_count == 0
            ):
                # Recovery may already have bound/settled the transferred set.
                # The executor's existing cancellation path preserves this
                # terminal result; sequence recovery owns exact lock settlement.
                raise LockWaitCancelled("inverse acquisition was cancelled before token publication")
            mutator(record)

        return self._repository.mutate_claimed(
            task_id, owner_id=owner_id, claim_generation=claim_generation,
            mutator=publish,
        )


class _SequenceLockAdapter:
    """Require the full immutable sequence lock union for every child attempt."""

    def __init__(self, adapter: Any, complete_requests: tuple[Any, ...]):
        self._adapter = adapter
        self._complete = complete_requests
        self.capabilities = adapter.capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    def lock_requests(self, _prepared: Any) -> tuple[Any, ...]:
        return self._complete

    async def preflight(self, prepared: Any, *, acquired_locks: tuple[Any, ...]):
        from ..f3.locks import normalize_lock_requests

        if normalize_lock_requests(acquired_locks) != normalize_lock_requests(self._complete):
            raise ValueError("complete configuration sequence locks are not held")
        return await self._adapter.preflight(
            prepared,
            acquired_locks=self._adapter.lock_requests(prepared),
        )


class _RetryBundleAdapter(_SequenceLockAdapter):
    """Whole-bundle checks inside the existing lock/authority envelope.

    Recovery exposes observation only; historical child verification does not
    establish current whole-bundle state. The last child's observation binds
    a separate full-bundle readback without adding a durable success schema.
    """

    def __init__(self, adapter, complete_requests, check, final_member,
                 success_code="retry_bundle_current_verified"):
        super().__init__(adapter, complete_requests)
        self._check = check
        self._final_member = final_member
        self._success_code = success_code

    async def preflight(self, prepared, *, acquired_locks):
        from ..f3.locks import normalize_lock_requests

        if normalize_lock_requests(acquired_locks) != normalize_lock_requests(self._complete):
            raise ValueError("complete configuration sequence locks are not held")
        reason = await self._check(False)
        if reason:
            return self._adapter._preflight_rejected(prepared, (reason,))
        # Preserve the adapter's final current-child validation/stale decision.
        return await super().preflight(prepared, acquired_locks=acquired_locks)

    async def _bundle_observation(self, observation):
        if not self._final_member or not observation.observation_complete:
            return observation
        reason = await self._check(True)
        code = reason or self._success_code
        return replace(
            observation,
            semantic_match=False if reason else observation.semantic_match,
            intended_result_observed=False if reason else observation.intended_result_observed,
            evidence_hash=stable_hash({"child": observation.evidence_hash, "bundle": code}),
            diagnostic_codes=(*observation.diagnostic_codes, code),
        )

    async def observe(self, prepared, dispatch):
        return await self._bundle_observation(await self._adapter.observe(prepared, dispatch))

    async def recover(self, prepared, *, context):
        return await self._bundle_observation(await self._adapter.recover(prepared, context=context))


class _CalledScriptFreshnessAdapter:
    """Refuse a child whose plan's called-script evidence is stale.

    HAMCP-213 review H5: every preflight (first dispatch, re-apply, recovery
    and pre-intent retry) re-reads the scripts each operation of the plan
    calls and compares them with the snapshot bound into the plan. A script
    the same plan changes is read too and must be in its exact state for
    this child's position in the plan's order (batch 4 H5). Any difference
    is a preflight rejection before approval consumption and before any
    write.
    """

    def __init__(self, adapter: Any, check: Any):
        self._adapter = adapter
        self._check = check
        self.capabilities = adapter.capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    async def preflight(self, prepared: Any, *, acquired_locks: tuple[Any, ...]):
        stale = await self._check()
        if stale is not None:
            self._adapter._increment("stale_rejections")
            return self._adapter._preflight_rejected(
                prepared, (str(stale["reason"]),)
            )
        return await self._adapter.preflight(
            prepared, acquired_locks=acquired_locks
        )


class _LegacyConflictAdapter:
    """Refuse new dispatch while a conflicting historical task is active."""

    def __init__(self, adapter: Any, detector: Callable[[tuple[Any, ...]], bool]):
        self._adapter = adapter
        self._detector = detector
        self.capabilities = adapter.capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    async def preflight(self, prepared: Any, *, acquired_locks: tuple[Any, ...]):
        result = await self._adapter.preflight(
            prepared, acquired_locks=acquired_locks
        )
        if not result.eligible:
            return result
        try:
            conflict = self._detector(acquired_locks)
        except ExecutionTaskStorageError:
            # HAMCP-814 (ruling e2): the task store could not be read as
            # indexed, so no conflict can be ruled out. Fail closed.
            return self._rejected(result, "execution_task_storage_error")
        if conflict:
            return self._rejected(result, "legacy_active_task_conflict")
        return result

    @staticmethod
    def _rejected(result: Any, category: str) -> Any:
        return replace(
            result,
            eligible=False,
            outcome=NormalizedOperationOutcome.PREFLIGHT_REJECTED,
            provider_contract=None,
            provider_operation=None,
            provider_arguments_hash=None,
            evidence_hash=stable_hash({"category": category}),
            diagnostic_codes=(category,),
            mismatch_fields=(),
        )


class _core_call_window:
    """Install a chained request authorizer for one bounded call window."""

    def __init__(self, authorize: Callable[[], bool]):
        self._authorize = authorize
        self._telemetry: Any = None
        self._token: Any = None
        self._prior: Any = None

    async def __aenter__(self) -> None:
        telemetry = current_telemetry()
        if telemetry is None:
            telemetry, self._token = begin_request()
        self._telemetry = telemetry
        prior = self._prior = telemetry.core_dispatch_authorizer
        authorize = self._authorize

        def authorize_core_dispatch() -> bool:
            if prior is not None and prior() is not True:
                return False
            return authorize() is True

        telemetry.core_dispatch_authorizer = authorize_core_dispatch

    async def __aexit__(self, *exc_info: Any) -> None:
        telemetry = self._telemetry
        telemetry.core_dispatch_authorizer = lambda: False
        if self._token is not None:
            end_request(self._token)
        else:
            telemetry.core_dispatch_authorizer = self._prior


class _predispatch_read_window:
    """HAMCP-155: one short Core-authority window for a final pre-intent read.

    It is entered inside the dispatch window, whose authorizer admits client
    calls only once ``before_dispatch`` has consumed the guard's authority.
    Like the preflight step it acquires and consumes its own authority for the
    bound operation, admits client calls only while that stays current (and
    while the authorizer outside the dispatch window still admits them),
    re-checks it after the read and finishes it.  It never touches the guard's
    authority, so the dispatch still commits that in ``before_dispatch``.  It
    is single use and refused once the guard's authority has been committed.
    """

    def __init__(
        self,
        core_runtime: Any,
        guard: _CoreDispatchAuthorityGuard | None,
        prepared: Any,
        dispatch_window: _core_call_window,
    ):
        self._core = core_runtime
        self._guard = guard
        self._prepared = prepared
        self._dispatch_window = dispatch_window
        self._used = False
        self._authority: Any = None
        self._commits: Any = None
        self._dispatch_authorizer: Any = None

    def _current(self) -> bool:
        return self._core.revalidate(self._authority, self._commits) is True

    async def __aenter__(self) -> None:
        guard = self._guard
        if guard is None or self._used or guard.commits is not None:
            raise PredispatchAuthorityRefused()
        self._used = True
        # The guard re-ran Core reconciliation immediately before this
        # dispatch began; the lease is bound to that same plan and target.
        authority = self._core.acquire_f3(
            self._prepared, plan_created_at=guard.plan_created_at
        )
        if authority is None:
            raise PredispatchAuthorityRefused()
        commits = self._core.consume(authority)
        if commits is None:
            self._core.release(authority)
            raise PredispatchAuthorityRefused()
        self._authority, self._commits = authority, commits
        telemetry = self._dispatch_window._telemetry
        outer = self._dispatch_window._prior
        self._dispatch_authorizer = telemetry.core_dispatch_authorizer
        current = self._current

        def authorize_core_dispatch() -> bool:
            if outer is not None and outer() is not True:
                return False
            return current()

        telemetry.core_dispatch_authorizer = authorize_core_dispatch

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            self._dispatch_window._telemetry.core_dispatch_authorizer = (
                self._dispatch_authorizer
            )
            current = self._current()
        finally:
            self._core.finish(self._commits)
        if exc_type is None and not current:
            raise PredispatchAuthorityRefused()
        return False


# HAMCP-416 (HAAC-E044): rollback_change names whether it returned the live
# rollback plan already linked to the source or planned a fresh one.
ROLLBACK_RESOLUTION_EXISTING_LIVE = "existing_live_plan_returned"
ROLLBACK_RESOLUTION_FRESH = "fresh_plan_created"
ROLLBACK_PLANNING_REQUIREMENTS = ("core.dependency_helper_planning",)
# The same pair the gateway maps for create_entity_metadata_plan.
ROLLBACK_ENTITY_METADATA_REQUIREMENTS = (
    "core.dependency_helper_planning",
    "core.entity_registry_metadata_operation",
)
# HAMCP-069B: the planner pair for the forward plan's own resource type.
ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS = {
    "entity_registry_availability": (
        "core.dependency_helper_planning",
        "core.entity_registry_availability_operation",
    ),
    "entity_assistant_exposure": (
        "core.dependency_helper_planning",
        "core.entity_assistant_exposure_operation",
    ),
}


# HAMCP-165 review1 H1: resource types admitted only by an unsigned (dormant)
# Core profile.  A plan containing one never reads or writes through F3
# without current Core authority that admits every such profile; a runtime
# composed without Core is refused, not treated as the legacy no-Core mode.
UNSIGNED_PROFILE_CORE_AUTHORITY_UNAVAILABLE = "core_authority_unavailable"
UNSIGNED_PROFILE_PENDING_ADMISSION = "pending_signed_registry_admission"
_UNSIGNED_PROFILE_HOLD_CODES = frozenset(
    {UNSIGNED_PROFILE_CORE_AUTHORITY_UNAVAILABLE, UNSIGNED_PROFILE_PENDING_ADMISSION}
)
UNSIGNED_PROFILE_REQUIREMENTS = MappingProxyType(
    {
        LABEL_RESOURCE_TYPE: LABEL_CORE_CAPABILITY,
        # HAMCP-232: options edits are admitted only by their own profile.
        helper_options_contract.RESOURCE_TYPE: helper_options_contract.PROFILE,
        # HAMCP-106: dashboard metadata is admitted only by its own profile.
        dashboard_metadata_contract.RESOURCE_TYPE: dashboard_metadata_contract.PROFILE,
        # HAMCP-071: scene edits are admitted only by their own profile.
        scene_configuration_contract.RESOURCE_TYPE: (
            scene_configuration_contract.PROFILE
        ),
        **{
            resource_type: requirements[-1]
            for resource_type, requirements in (
                ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS.items()
            )
        },
    }
)


# HAMCP-145: a dormant operational profile keyed by the plan's operation.
# Entry, every dispatch and every readback are gated on its admission.
UNSIGNED_OPERATIONAL_PROFILE_REQUIREMENTS = MappingProxyType(
    {ChangeOperation.SET_INPUT_SELECT_OPTION: INPUT_SELECT_PROFILE}
)


def _unsigned_profiles(plan: Any) -> tuple[str, ...]:
    """Return the dormant Core profiles any child of ``plan`` depends on."""

    profiles = {
        UNSIGNED_PROFILE_REQUIREMENTS[operation.resource_type]
        for operation in plan.operations
        if operation.resource_type in UNSIGNED_PROFILE_REQUIREMENTS
        # HAMCP-329/298: the scene update profile admits only updates.
        and not (
            operation.resource_type == scene_configuration_contract.RESOURCE_TYPE
            and operation.action != scene_configuration_contract.ACTION
        )
    }
    for operation in getattr(plan, "operations", ()) or ():
        # HAMCP-329/298: a scene create and a created scene/helper delete are
        # admitted only by their own runtime-only profile, at entry, every
        # dispatch and every readback.
        if (
            operation.resource_type == scene_configuration_contract.RESOURCE_TYPE
            and operation.action == scene_configuration_contract.CREATE_ACTION
        ):
            profiles.add(scene_configuration_contract.CREATE_PROFILE)
        elif operation.action == created_object_delete_contract.ACTION and (
            created_object_delete_contract.is_intent(operation.proposed_config)
        ):
            created = created_object_identity.created_type(operation)
            if created in created_object_delete_contract.PROFILES:
                profiles.add(created_object_delete_contract.PROFILES[created])
    operational = UNSIGNED_OPERATIONAL_PROFILE_REQUIREMENTS.get(
        getattr(plan, "operation", None)
    )
    if operational is not None:
        profiles.add(operational)
    return tuple(sorted(profiles))


def _unsigned_profile_refusal(
    core_runtime: Any, profiles: tuple[str, ...]
) -> str | None:
    """Return the refusal code unless Core currently admits ``profiles``."""

    if not profiles:
        return None
    if core_runtime is None:
        return UNSIGNED_PROFILE_CORE_AUTHORITY_UNAVAILABLE
    try:
        admitted = core_runtime.route_status(profiles).get("available") is True
    except Exception:
        admitted = False
    return None if admitted else UNSIGNED_PROFILE_PENDING_ADMISSION


_DIRECT_HELPER_OPERATIONS = frozenset(
    {
        ChangeOperation.SET_INPUT_BOOLEAN_STATE,
        ChangeOperation.SET_INPUT_SELECT_OPTION,
    }
)


def _direct_helper_identity(operation: Any) -> dict[str, str]:
    """The code-owned direct-provider identity of one helper value operation."""

    if operation is ChangeOperation.SET_INPUT_SELECT_OPTION:
        return {
            "slug": input_select_contract.PROVIDER_SLUG,
            "evidence_hash": stable_hash(
                input_select_contract.provider_evidence()
            ),
        }
    return {
        "slug": HELPER_STATE_PROVIDER_SLUG,
        "evidence_hash": stable_hash(helper_state_provider_evidence()),
    }


_NATIVE_OPERATIONAL_OPERATIONS = frozenset(
    {
        ChangeOperation.CREATE_FULL_BACKUP,
        ChangeOperation.CONTROLLED_RELOAD,
        ChangeOperation.RESTART_HOME_ASSISTANT,
    }
)


def _native_operational_identity(plan: Any) -> dict[str, str] | None:
    """The code-owned identity of a plan bound to the native provider.

    HAMCP-644: reload, Home Assistant restart and backup create.  HAMCP-809:
    the add-on operations.  A stored plan that names ha-mcp has none, and is
    refused by name (HAMCP-898).
    """

    operational = getattr(plan, "operational", None)
    supervisor_action = {
        ChangeOperation.RESTART_ADDON: "restart",
        ChangeOperation.RESTART_SELF_ADDON: "self_restart",
        ChangeOperation.START_ADDON: "start",
        ChangeOperation.STOP_ADDON: "stop",
        ChangeOperation.UPDATE_ADDON: "update",
        ChangeOperation.SET_ADDON_OPTIONS: "set_addon_options",
    }.get(plan.operation)
    if (
        supervisor_action is not None
        and getattr(operational, "provider", None) == SUPERVISOR_ADDON_PROVIDER
    ):
        # HAMCP-809: Supervisor is addressed directly.
        return {
            "slug": SUPERVISOR_ADDON_PROVIDER_SLUG,
            "evidence_hash": stable_hash(
                supervisor_addons.provider_evidence(supervisor_action)
            ),
        }
    if plan.operation not in _NATIVE_OPERATIONAL_OPERATIONS:
        return None
    if getattr(operational, "provider", None) != NATIVE_PROVIDER:
        return None
    return {
        "slug": NATIVE_PROVIDER_SLUG,
        "evidence_hash": stable_hash(
            native_provider_evidence(plan.operation.value)
        ),
    }


class _UnsignedProfileAdmissionAdapter:
    """No provider read or write unless the plan's dormant profiles are admitted.

    Checked at preflight (before the first read), again inside the
    irreversible boundary before approval consumption, and before every
    recovery or readback observation.  A refused observation is held for
    manual review without a read, and its verification stays held.
    """

    def __init__(self, adapter: Any, refusal: Callable[[], str | None]):
        self._adapter = adapter
        self._refusal = refusal
        self.capabilities = adapter.capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    def _require(self) -> None:
        code = self._refusal()
        if code is not None:
            raise DispatchAuthorityRefused(code)

    @staticmethod
    def _held_observation(code: str) -> ObservationResult:
        return ObservationResult(
            outcome=NormalizedOperationOutcome.MANUAL_REVIEW_REQUIRED,
            attempt_count=1,
            observation_complete=False,
            provider_reachable=None,
            target_reachable=None,
            readback_state_fingerprint=None,
            intended_result_observed=None,
            evidence_hash=stable_hash({"category": code}),
            diagnostic_codes=(code,),
        )

    async def preflight(self, prepared: Any, *, acquired_locks: Any):
        self._require()
        return await self._adapter.preflight(
            prepared, acquired_locks=acquired_locks
        )

    async def dispatch(
        self, prepared: Any, preflight: Any, *, before_dispatch: Any
    ):
        async def admitted_before_dispatch() -> None:
            self._require()
            await before_dispatch()

        return await self._adapter.dispatch(
            prepared, preflight, before_dispatch=admitted_before_dispatch
        )

    async def recover(self, prepared: Any, *, context: Any):
        code = self._refusal()
        if code is not None:
            return self._held_observation(code)
        return await self._adapter.recover(prepared, context=context)

    async def observe(self, prepared: Any, dispatch: Any):
        code = self._refusal()
        if code is not None:
            return self._held_observation(code)
        return await self._adapter.observe(prepared, dispatch)

    async def verify(self, prepared: Any, observation: Any):
        # A held observation never reaches the provider's verifier, which
        # expects its own readback evidence; it stays held for review.
        code = self._refusal()
        if code is None and not (
            type(observation) is ObservationResult
            and observation.outcome
            == NormalizedOperationOutcome.MANUAL_REVIEW_REQUIRED
            and set(observation.diagnostic_codes) & _UNSIGNED_PROFILE_HOLD_CODES
        ):
            return await self._adapter.verify(prepared, observation)
        code = code or observation.diagnostic_codes[0]
        return VerificationResult(
            outcome=NormalizedOperationOutcome.MANUAL_REVIEW_REQUIRED,
            attempt_count=getattr(observation, "attempt_count", 1),
            verified=False,
            resulting_state_fingerprint=None,
            evidence_hash=stable_hash({"category": code}),
            manual_review_reason_code=code,
        )


def _rollback_core_refusal(*, acquired: bool) -> GovernanceError:
    return GovernanceError(
        ErrorCode.PROVIDER_UNAVAILABLE,
        details={
            "reason": "core_capability_unavailable",
            "reason_code": "core_capability_unavailable",
            "core_authority_acquired": acquired,
            "plan_created": False,
            "provider_dispatch_occurred": False,
        },
    )


class _rollback_planning_lease:
    """HAMCP-189 R1: hold current Core authority for one fresh rollback plan.

    ``rollback_change`` is Core-independent at the gateway because an existing
    rollback plan is a local idempotent return.  Fresh planning reads current
    configuration, so the lease is acquired and consumed before the first
    planning read, every read in the window is revalidated, and the caller
    requires the lease to be current before it persists a plan.  A runtime
    composed without Core enforces nothing, like the gateway.
    """

    def __init__(
        self,
        core_runtime: Any,
        requirements: tuple[str, ...],
        *,
        target: dict[str, str] | None = None,
    ):
        self._core = core_runtime
        self._requirements = requirements
        self._target = target
        self._authority: Any = None
        self._commits: Any = None
        self._window: _core_call_window | None = None
        self._refusal: GovernanceError | None = None

    def _authorize(self) -> bool:
        return self._core.revalidate(self._authority, self._commits) is True

    def _refuse(self) -> GovernanceError:
        self._refusal = _rollback_core_refusal(acquired=True)
        return self._refusal

    def require_current(self) -> None:
        if self._core is not None and not self._authorize():
            raise self._refuse()

    async def __aenter__(self) -> "_rollback_planning_lease":
        core = self._core
        if core is None:
            return self
        authority = (
            core.acquire(self._requirements)
            if self._target is None
            else core.acquire(self._requirements, target=self._target)
        )
        if authority is None:
            raise _rollback_core_refusal(acquired=False)
        commits = core.consume(authority)
        if commits is None:
            core.release(authority)
            raise _rollback_core_refusal(acquired=True)
        self._authority, self._commits = authority, commits
        self._window = _core_call_window(self._authorize)
        try:
            await self._window.__aenter__()
        except BaseException:
            core.finish(commits)
            raise
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if self._core is None:
            return False
        # A planning failure while Core retired is reported as the Core
        # refusal, never as a planning verdict reached on unadmitted Core.
        retired = (
            isinstance(exc, Exception)
            and exc is not self._refusal
            and not self._authorize()
        )
        try:
            await self._window.__aexit__(exc_type, exc, tb)
        finally:
            self._core.finish(self._commits)
        if retired:
            raise self._refuse() from None
        return False


class _TerminalParentReadbackLockStore:
    """HAMCP-263: release, never hold, a terminal parent's child lock set.

    The parent already holds the truthful terminal outcome and nothing will
    ever reconcile this child again, so an unresolved readback must not leave
    a conflict hold that blocks later, freshly approved work. Every other lock
    operation, including validation and fenced transfer, is unchanged.
    """

    def __init__(self, store: Any):
        self._store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def promote_to_conflict_hold(self, handle: Any, *, reason_code: str) -> None:
        del reason_code
        self._store.release(handle)


class _ReadbackOnlyRecoveryAdapter:
    """Expose only observation and verification for a durable old intent."""

    def __init__(self, adapter: Any):
        self._adapter = adapter
        self.capabilities = adapter.capabilities

    async def recover(self, prepared: Any, *, context: Any):
        return await self._adapter.recover(prepared, context=context)

    async def observe(self, prepared: Any, dispatch: Any):
        return await self._adapter.observe(prepared, dispatch)

    async def verify(self, prepared: Any, observation: Any):
        return await self._adapter.verify(prepared, observation)


def _open_core_recovery_window(core_runtime: Any) -> dict[str, Any]:
    """The open Core restart window, or ``{}`` (HAMCP-742).

    A projection that cannot be read is no window: doubt never newly blocks.
    """

    projection = getattr(core_runtime, "health_projection", None)
    if not callable(projection):
        return {}
    try:
        return core_recovery_window(projection().get("recovery"))
    except Exception:  # noqa: BLE001 - doubt never newly blocks work
        return {}


class _CoreVerificationAdapter:
    """Require current Core readback authority without enabling redispatch."""

    def __init__(
        self,
        adapter: Any,
        core_runtime: Any,
        dispatch_guard: _CoreDispatchAuthorityGuard | None = None,
    ):
        self._adapter = adapter
        self._core_runtime = core_runtime
        self._dispatch_guard = dispatch_guard
        self.capabilities = adapter.capabilities

    def __getattr__(self, name: str) -> Any:
        return getattr(self._adapter, name)

    def _held_observation(self, prepared: Any) -> ObservationResult:
        if (
            _open_core_recovery_window(self._core_runtime)
            or getattr(prepared, "capability_id", None) == _CORE_RESTART_CAPABILITY
        ):
            # HAMCP-797: authority is only being re-verified; the executor
            # waits for it instead of settling without a read. HAMCP-732: a
            # Core restart takes its own authority away, however that shows.
            outcome = NormalizedOperationOutcome.OBSERVING
            code = CORE_AUTHORITY_RECOVERING
        else:
            outcome = NormalizedOperationOutcome.MANUAL_REVIEW_REQUIRED
            code = "core_verification_authority_unavailable"
        return ObservationResult(
            outcome=outcome,
            attempt_count=1,
            observation_complete=False,
            provider_reachable=None,
            target_reachable=None,
            readback_state_fingerprint=None,
            intended_result_observed=None,
            evidence_hash=stable_hash({"category": code}),
            diagnostic_codes=(code,),
        )

    async def _observe_with_authority(
        self,
        prepared: Any,
        callback: Callable[[], Awaitable[Any]],
    ) -> Any:
        # Readback is authority-bearing evidence.  Refresh Core identity before
        # invoking the existing provider, but recovery remains observation-only.
        await self._core_runtime.reconcile_once("mutation_verification")
        authority = self._core_runtime.acquire_f3(prepared)
        if authority is None:
            return self._held_observation(prepared)
        commits = self._core_runtime.consume(authority)
        if commits is None:
            self._core_runtime.release(authority)
            return self._held_observation(prepared)
        telemetry = current_telemetry()
        request_token = None
        if telemetry is None:
            telemetry, request_token = begin_request()
        prior_authorizer = telemetry.core_dispatch_authorizer

        def authorize_core_dispatch() -> bool:
            if (
                prior_authorizer is not None
                and prior_authorizer() is not True
            ):
                return False
            return self._core_runtime.revalidate(authority, commits)

        telemetry.core_dispatch_authorizer = authorize_core_dispatch
        try:
            if not telemetry.authorize_core_dispatch():
                return self._held_observation(prepared)
            return await callback()
        finally:
            telemetry.core_dispatch_authorizer = lambda: False
            self._core_runtime.finish(commits)
            if request_token is not None:
                end_request(request_token)
            else:
                telemetry.core_dispatch_authorizer = prior_authorizer

    async def preflight(self, prepared: Any, *, acquired_locks: Any):
        # O1: preflight reads may conclude "already satisfied", which is a
        # verified outcome.  Acquire and validate current Core authority
        # before the first read and require it to remain current after the
        # last one; any refusal is raised before a Home Assistant read.
        if self._dispatch_guard is None:
            raise DispatchAuthorityRefused("dispatch_authority_unavailable")
        _refuse_unmapped_f3_operation(prepared)
        await self._core_runtime.reconcile_once("mutation_pre_dispatch")
        decision = _acquire_f3_lease(
            self._core_runtime, prepared, self._dispatch_guard.plan_created_at
        )
        authority = decision.authority
        if authority is None:
            raise _refused_lease(decision)
        commits = self._core_runtime.consume(authority)
        if commits is None:
            self._core_runtime.release(authority)
            raise DispatchAuthorityRefused("dispatch_authority_unavailable")

        def authorize() -> bool:
            return self._core_runtime.revalidate(authority, commits) is True

        try:
            async with _core_call_window(authorize):
                result = await self._adapter.preflight(
                    prepared, acquired_locks=acquired_locks
                )
            if not authorize():
                raise DispatchAuthorityRefused(
                    "dispatch_authority_unavailable"
                )
            return result
        finally:
            self._core_runtime.finish(commits)

    async def dispatch(
        self, prepared: Any, preflight: Any, *, before_dispatch: Any
    ):
        # The executor consumes and revalidates the guard's authority inside
        # before_dispatch; client calls in this window are admitted only
        # after that consumption and only while it remains current.
        guard = self._dispatch_guard
        authorize = (
            guard.authorizes_current_call if guard is not None
            else (lambda: False)
        )
        window = _core_call_window(authorize)
        async with window:
            # HAMCP-155: a final pre-intent read gets its own short window.
            token = PREDISPATCH_READ_WINDOW.set(
                lambda: _predispatch_read_window(
                    self._core_runtime, guard, prepared, window
                )
            )
            try:
                return await self._adapter.dispatch(
                    prepared, preflight, before_dispatch=before_dispatch
                )
            finally:
                PREDISPATCH_READ_WINDOW.reset(token)

    async def recover(self, prepared: Any, *, context: Any):
        return await self._observe_with_authority(
            prepared,
            lambda: self._adapter.recover(prepared, context=context),
        )

    async def observe(self, prepared: Any, dispatch: Any):
        return await self._observe_with_authority(
            prepared,
            lambda: self._adapter.observe(prepared, dispatch),
        )


def _verification_checked_at(record: Any) -> str | None:
    """The time of a child's latest recorded verification (or (a) check)."""

    times = [
        event.get("occurred_at")
        for event in getattr(record, "events", ()) or ()
        if isinstance(event, dict)
        and event.get("event_type")
        in {"verification_recorded", "preflight_noop_verified"}
        and isinstance(event.get("occurred_at"), str)
    ]
    return times[-1] if times else None


def _desired_state_fingerprint(operation: Any) -> str:
    """HAMCP-214: the fingerprint of the state the operation should leave.

    A delete child's ``proposed_config_hash`` hashes its closed delete
    intent, not a state, so its desired state is absence, fingerprinted the
    way the delete readback fingerprints it.
    """

    if operation.action == "delete":
        from ..governance.resources import resource_fingerprint

        # HAMCP-298: a created-helper delete child is stored as
        # ``resource_type == "helper"`` with its concrete ``helper_type``.
        return resource_fingerprint(
            getattr(operation, "helper_type", None) or operation.resource_type, None
        )
    return operation.proposed_config_hash


def _recreate_eligible(operation: Any) -> bool:
    proposed = getattr(operation, "proposed_config", None)
    if created_object_delete_contract.is_intent(proposed):
        # HAMCP-298: a created helper or scene delete child carries its own
        # closed intent; planning recorded whether the body is recreatable.
        intent = created_object_delete_contract.intent(proposed)
        return isinstance(intent, dict) and intent.get("recreate_eligible") is True
    try:
        return configuration_delete_intent(
            operation.proposed_config
        ).get("recreate_eligible") is True
    except (TypeError, KeyError, AttributeError):
        return False


def _delete_child_type(operation: Any) -> str:
    """The concrete type of a delete child (a helper child keeps its type)."""

    return getattr(operation, "helper_type", None) or operation.resource_type


def _created_object_rollback_plan(plan: Any) -> bool:
    """HAMCP-298: a contract-2 plan with a create and only creates/updates.

    Every create is of a captured type and every update is a generic
    configuration update; the reverse plan restores the updates and deletes
    the creates in strict reverse forward order (§3.4.4).
    """

    return bool(
        plan.contract_version == 2
        and plan.operations
        and any(operation.action == "create" for operation in plan.operations)
        and all(
            (
                operation.action == "create"
                and created_object_identity.created_type(operation) is not None
            )
            or (
                operation.action == "update"
                and operation.resource_type
                in created_object_rollback.RESTORE_RESOURCE_TYPES
            )
            for operation in plan.operations
        )
    )


class _AuditedDashboardGateway:
    """Emit bounded provider-boundary events without persisting payloads."""

    def __init__(
        self,
        delegate: Any,
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
    ):
        self.delegate = delegate
        self.auditor = auditor
        self.send_recorder = send_recorder

    async def preread(self, *, url_path: str):
        self.auditor("provider_core_lovelace_config_read")
        return await self.delegate.preread(url_path=url_path)

    async def write(self, **arguments):
        self.auditor("provider_core_lovelace_config_save")
        # OD-6(ii): the provider marks the exact send, after its handshake.
        with observe_provider_send(self.send_recorder):
            return await self.delegate.write(**arguments)


class _OperationalEvidenceReader:
    def __init__(self, runtime: "F3RuntimeIntegration"):
        self.runtime = runtime

    def read(self, operation: Any) -> OperationalEvidenceProjection:
        record = self.runtime.children.get(operation.child_execution_id)
        runtime = self.runtime.children.runtime(operation.child_execution_id)
        if record is None:
            return OperationalEvidenceProjection(
                source_model=OPERATIONAL_EVIDENCE_PROJECTION_MODEL,
                public_task_id=operation.public_task_id,
                child_execution_id=operation.child_execution_id,
                plan_id=operation.plan_id,
                dispatch_intent_recorded=False,
                dispatch_count=0,
                intent_committed_at=None,
                evidence_deadline=None,
                provider_response_received=False,
            )
        intent = record.dispatch_intent
        holds = tuple(
            item["key"] for item in runtime["selective_hold_tokens"]
        )
        reason = record.evidence.get("manual_review_reason_code")
        operation_evidence = runtime["operation_evidence"]
        return OperationalEvidenceProjection(
            source_model=OPERATIONAL_EVIDENCE_PROJECTION_MODEL,
            public_task_id=operation.public_task_id,
            child_execution_id=operation.child_execution_id,
            plan_id=operation.plan_id,
            dispatch_intent_recorded=intent is not None,
            dispatch_count=record.dispatch_count,
            intent_committed_at=(None if intent is None else intent["committed_at"]),
            evidence_deadline=(None if intent is None else intent["evidence_deadline"]),
            provider_response_received=record.provider_response_received,
            provider_operation_id=operation_evidence["provider_operation_id"],
            provider_backup_id=operation_evidence["provider_backup_id"],
            outage_observed=operation_evidence["outage_observed"],
            reconnect_observed=operation_evidence["reconnect_observed"],
            provider_readmission_observed=(
                operation_evidence["provider_readmission_observed"]
            ),
            observation_attempt_count=record.observation_attempts,
            verification_attempt_count=record.verification_attempts,
            restart_backoff_attempt_count=int(runtime["backoff_seconds"] > 0),
            next_eligible_observation_at=runtime["next_eligible_at"],
            manual_review_reason_code=reason,
            selective_hold_keys=holds,
            jsonl_authoritative=False,
            provider_send_at=self._provider_send_at(operation),
        )

    def _provider_send_at(self, operation: Any) -> str | None:
        """The recorded send time of this child, in memory else persisted."""

        child_id = operation.child_execution_id
        observed = self.runtime._provider_call_started_at.get(child_id)
        if isinstance(observed, str):
            return observed
        try:
            task = self.runtime.service._load_task(operation.public_task_id)
        except Exception:
            return None
        stored = task.verification_summary.get(
            dispatch_projection.SEND_TIME_SUMMARY_KEY
        )
        value = stored.get(child_id) if isinstance(stored, dict) else None
        return value if isinstance(value, str) else None


class _AuditedConfigurationGateway:
    """Central fixed bridge that adds no authority or provider arguments."""

    def __init__(
        self,
        delegate: Any,
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
    ):
        self.delegate = delegate
        self.auditor = auditor
        self.send_recorder = send_recorder
        self.provider_admitted = delegate.provider_admitted

    async def read(self, resource_type, target_id):
        return await self.delegate.read(resource_type, target_id)

    async def validate_all(self):
        return await self.delegate.validate_all()

    async def create_target_absent(self, resource_type, target_id):
        return await self.delegate.create_target_absent(resource_type, target_id)

    async def entity_metadata_preflight_evidence(
        self, target_id, current, proposed
    ):
        return await self.delegate.entity_metadata_preflight_evidence(
            target_id, current, proposed
        )

    async def availability_exposure_preflight_evidence(
        self, target_id, current, proposed
    ):
        return await self.delegate.availability_exposure_preflight_evidence(
            target_id, current, proposed
        )

    async def delete_read_config(self, resource_type, target_id):
        return await self.delegate.delete_read_config(resource_type, target_id)

    async def delete_registry_entry(self, resource_type, target_id):
        return await self.delegate.delete_registry_entry(
            resource_type, target_id
        )

    async def delete_state_exists(self, entity_id):
        return await self.delegate.delete_state_exists(entity_id)

    async def read_entity_state(self, entity_id):
        return await self.delegate.read_entity_state(entity_id)

    async def delete_consumer_fingerprint(self, entity_id):
        return await self.delegate.delete_consumer_fingerprint(entity_id)

    async def label_preflight_evidence(self, target_id, current, proposed):
        return await self.delegate.label_preflight_evidence(
            target_id, current, proposed
        )

    async def dashboard_metadata_preflight_evidence(
        self, target_id, current, proposed
    ):
        return await self.delegate.dashboard_metadata_preflight_evidence(
            target_id, current, proposed
        )

    async def scene_configuration_preflight_evidence(
        self, target_id, current, proposed
    ):
        return await self.delegate.scene_configuration_preflight_evidence(
            target_id, current, proposed
        )

    # HAMCP-232: options reads, the held flow and its abort pass through;
    # only the one step submit is the audited send.
    async def options_entry(self, entry_id):
        return await self.delegate.options_entry(entry_id)

    async def options_entry_entities(self, entry_id):
        return await self.delegate.options_entry_entities(entry_id)

    async def options_consumer_fingerprint(self, entity_ids):
        return await self.delegate.options_consumer_fingerprint(entity_ids)

    async def options_read_visible(self, entry_id, *, domain, expected_step_id):
        return await self.delegate.options_read_visible(
            entry_id, domain=domain, expected_step_id=expected_step_id
        )

    async def options_open_held(self, entry_id, *, domain, expected_step_id):
        return await self.delegate.options_open_held(
            entry_id, domain=domain, expected_step_id=expected_step_id
        )

    async def options_abort(self, flow_id):
        return await self.delegate.options_abort(flow_id)

    def options_flow_unreleased(self, flow_id):
        self.delegate.options_flow_unreleased(flow_id)

    async def options_submit(self, flow_id, submit):
        return await self._audited(self.delegate.options_submit(flow_id, submit))

    async def write(self, action, resource_type, target_id, proposed_config):
        return await self._audited(
            self.delegate.write(
                action, resource_type, target_id, proposed_config
            )
        )

    async def delete_configuration(self, resource_type, target_id):
        # HAMCP-155: audited exactly like a write.
        return await self._audited(
            self.delegate.delete_configuration(resource_type, target_id)
        )

    # HAMCP-298: created-object reads pass through; the delete is audited.
    async def created_delete_read_config(self, resource_type, target_id):
        return await self.delegate.created_delete_read_config(
            resource_type, target_id
        )

    async def created_delete_registry_entry(self, resource_type, target_id):
        return await self.delegate.created_delete_registry_entry(
            resource_type, target_id
        )

    async def created_delete_state_exists(self, resource_type, entity_id):
        return await self.delegate.created_delete_state_exists(
            resource_type, entity_id
        )

    async def created_delete_consumer_fingerprint(self, entity_id):
        return await self.delegate.created_delete_consumer_fingerprint(entity_id)

    async def created_delete(self, resource_type, target_id):
        return await self._audited(
            self.delegate.created_delete(resource_type, target_id)
        )

    # HAMCP-329: absent-scene reads pass through; the create POST is audited.
    async def scene_create_target_absent_reason(self, config_id):
        return await self.delegate.scene_create_target_absent_reason(config_id)

    async def scene_create_observation(self, config_id):
        return await self.delegate.scene_create_observation(config_id)

    async def scene_create_write(self, config_id, command):
        return await self._audited(
            self.delegate.scene_create_write(config_id, command)
        )

    async def _audited(self, call):
        self.auditor("provider_invocation_started")
        try:
            # OD-6(ii): the resource gateway marks the exact send, immediately
            # before its client issues the mutating request.
            with observe_provider_send(self.send_recorder):
                result = await call
        except Exception as exc:
            # HAMCP-181 design section 5.1 (PR1 gateway-audit rule): label a
            # received response only when the exception proves one.
            # ``mutation_dispatched is False`` alone also covers local
            # pre-send refusals, so it is not proof of a response.
            details = getattr(exc, "details", {})
            response_received = bool(
                isinstance(details, dict)
                and details.get("provider_response_received") is True
            )
            # PR2 (design section 5.1): a producer that owns the send
            # boundary passes positive not-sent proof on the exception.
            self.auditor(
                "provider_response_received"
                if response_received
                else "provider_call_not_sent"
                if getattr(exc, "call_not_sent", False) is True
                else "provider_result_uncertain"
            )
            raise
        self.auditor("provider_response_received")
        return result


class _AuditedHelperStateGateway:
    """Audit the one direct mutation boundary and bounded exact readbacks."""

    def __init__(
        self,
        delegate: Any,
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
    ):
        self.delegate = delegate
        self.auditor = auditor
        self.send_recorder = send_recorder

    async def planning_evidence(self, entity_id: str):
        self.auditor("provider_readback_started")
        try:
            result = await self.delegate.planning_evidence(entity_id)
        except Exception:
            self.auditor("provider_readback_failed")
            raise
        self.auditor("provider_readback_received")
        return result

    async def read_state(self, entity_id: str):
        self.auditor("provider_readback_started")
        try:
            result = await self.delegate.read_state(entity_id)
        except Exception:
            self.auditor("provider_readback_failed")
            raise
        self.auditor("provider_readback_received")
        return result

    async def set_state(
        self, entity_id: str, desired_state: str, *, before_dispatch
    ):
        async def boundary():
            await before_dispatch()
            self.auditor("provider_invocation_started")
            # OD-6(ii): the provider sends immediately after this callback.
            self.send_recorder()

        try:
            result = await self.delegate.set_state(
                entity_id,
                desired_state,
                before_dispatch=boundary,
            )
        except Exception as exc:
            self.auditor(
                "provider_response_lost"
                if getattr(exc, "dispatched", False)
                else "provider_call_not_sent"
                if getattr(exc, "call_not_sent", False) is True
                else "provider_invocation_refused"
            )
            raise
        self.auditor("provider_response_received")
        return result


class _AuditedInputSelectGateway:
    """HAMCP-145: the same audited boundary for exact ``select_option``."""

    def __init__(
        self,
        delegate: Any,
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
    ):
        self.delegate = delegate
        self.auditor = auditor
        self.send_recorder = send_recorder

    async def _readback(self, read: Callable[[], Awaitable[Any]]):
        self.auditor("provider_readback_started")
        try:
            result = await read()
        except Exception:
            self.auditor("provider_readback_failed")
            raise
        self.auditor("provider_readback_received")
        return result

    async def planning_evidence(self, entity_id: str):
        return await self._readback(
            lambda: self.delegate.planning_evidence(entity_id)
        )

    async def read_state(self, entity_id: str):
        return await self._readback(lambda: self.delegate.read_state(entity_id))

    async def select_option(
        self, entity_id: str, option: str, *, before_dispatch
    ):
        async def boundary():
            await before_dispatch()
            self.auditor("provider_invocation_started")
            # OD-6(ii): the provider sends immediately after this callback.
            self.send_recorder()

        try:
            result = await self.delegate.select_option(
                entity_id, option, before_dispatch=boundary
            )
        except Exception as exc:
            self.auditor(
                "provider_response_lost"
                if getattr(exc, "dispatched", False)
                else "provider_call_not_sent"
                if getattr(exc, "call_not_sent", False) is True
                else "provider_invocation_refused"
            )
            raise
        self.auditor("provider_response_received")
        return result


# A dispatched operational failure whose category says Core or the provider
# answered with an error is a received response, not a lost one (R5).
_OPERATIONAL_REJECTION_CATEGORIES = frozenset(
    {"operation_rejected", "operation_failed", "backup_rejected", "backup_failed"}
)


def _operational_failure_audit(exc: Exception) -> str:
    if not getattr(exc, "dispatched", False):
        return "provider_invocation_refused"
    if getattr(exc, "category", None) in _OPERATIONAL_REJECTION_CATEGORIES:
        return "provider_response_received"
    return "provider_response_lost"


class _EvidenceCapturingBackupGateway:
    """Persist only C2's bounded backup identity evidence."""

    def __init__(
        self,
        delegate: Any,
        recorder: Callable[..., None],
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
    ):
        self.delegate = delegate
        self.recorder = recorder
        self.auditor = auditor
        self.send_recorder = send_recorder

    async def planning_evidence(self):
        return await self.delegate.planning_evidence()

    async def read_backup_inputs(self):
        # HAMCP-713: the reads the provider used to make inside the send call;
        # a failure keeps the refused label it had there.
        try:
            return await self.delegate.read_backup_inputs()
        except Exception as exc:
            self.auditor(_operational_failure_audit(exc))
            raise

    async def create_full_backup(self, name, *, before_dispatch, inputs=None):
        async def boundary():
            await before_dispatch()
            self.auditor("provider_invocation_started")
            # OD-6(ii): the provider sends immediately after this callback.
            self.send_recorder()

        try:
            result = await self.delegate.create_full_backup(
                name, before_dispatch=boundary, inputs=inputs
            )
        except Exception as exc:
            self.auditor(_operational_failure_audit(exc))
            raise
        self.auditor("provider_response_received")
        self.recorder(
            provider_operation_id=getattr(result, "operation_id", None),
            provider_backup_id=getattr(result, "backup_id", None),
        )
        return result

    async def verify_full_backup(self, **kwargs):
        return await self.delegate.verify_full_backup(**kwargs)


# HAMCP-809 (A2-R1-05): the add-on outcome facts a public task result must
# keep, beside the child record and outside its closed runtime schema.
ADDON_OUTCOME_MODEL = "f3_addon_outcome/v1"
ADDON_OUTCOME_FIELDS = frozenset(
    {"model", "child_id", "operation", "dispatch", "readback", "record_hash"}
)
ADDON_OUTCOME_OPERATIONS = frozenset({"update_addon", "set_addon_options"})
ADDON_OUTCOME_OMITTED = "[omitted]"
_OUTCOME_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_OUTCOME_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_OUTCOME_MAX_CODES = 8
_OUTCOME_MAX_NAMED = 16
_OUTCOME_VERSION_CHARS = 64


def _outcome_code(value: Any) -> str | None:
    if isinstance(value, str) and _OUTCOME_CODE.fullmatch(value):
        return value
    return None


def _outcome_codes(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    codes = [code for code in map(_outcome_code, value) if code is not None]
    return codes[:_OUTCOME_MAX_CODES]


def _outcome_identifier(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and _OUTCOME_IDENTIFIER.fullmatch(value):
        return value
    return ADDON_OUTCOME_OMITTED


def _outcome_version(value: Any) -> str | None:
    if value is None:
        return None
    if (
        isinstance(value, str)
        and 0 < len(value) <= _OUTCOME_VERSION_CHARS
        and value.isprintable()
    ):
        return value
    return ADDON_OUTCOME_OMITTED


def _outcome_count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= 1_000_000 else 0


def _addon_update_dispatch_facts(result: Any) -> dict[str, Any]:
    backup = getattr(result, "backup", None)
    backup = backup if isinstance(backup, dict) else {}
    return {
        "outcome": _outcome_code(getattr(result, "outcome", None)),
        "failure_category": None,
        "update_sent": getattr(result, "update_sent", None) is True,
        "provider_response_received": (
            getattr(result, "provider_response_received", None) is True
        ),
        "pre_update_backup_id": _outcome_identifier(backup.get("backup_id")),
        "pre_update_backup_content_check": _outcome_code(
            backup.get("content_check")
        ),
    }


def _addon_options_dispatch_facts(result: Any) -> dict[str, Any]:
    return {
        "outcome": _outcome_code(getattr(result, "outcome", None)),
        "failure_category": None,
        "provider_response_received": (
            getattr(result, "provider_response_received", None) is True
        ),
    }


def _addon_dispatch_failure_facts(exc: Exception) -> dict[str, Any]:
    return {
        "outcome": None,
        "failure_category": _outcome_code(getattr(exc, "category", None)),
        "dispatched": getattr(exc, "dispatched", None) is True,
    }


# HAMCP-809 (A2-R2-02): what each update read-back establishes about a
# manual restore. A pending read-back, or a different add-on at the slug,
# establishes nothing: the need stays unknown (``None``).
_UPDATE_RESTORE_ESTABLISHED = frozenset({"other_version"})
_UPDATE_RESTORE_NOT_NEEDED = frozenset(
    {
        "updated",
        "updated_store_moved",
        "unchanged",
        "unchanged_store_moved",
        "update_not_sent",
    }
)
ADDON_UPDATE_RESTORE_MECHANISM = "manual_restore_from_pre_update_backup"


def _update_manual_restore_required(
    status: str | None, outcome_class: str | None
) -> bool | None:
    if status == "pending":
        return None
    if outcome_class in _UPDATE_RESTORE_ESTABLISHED:
        return True
    if outcome_class in _UPDATE_RESTORE_NOT_NEEDED:
        return False
    return None


def _addon_update_readback_facts(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    evidence = result.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    status = _outcome_code(result.get("status"))
    outcome_class = _outcome_code(evidence.get("outcome_class"))
    backup_id = _outcome_identifier(evidence.get("pre_update_backup_id"))
    read_back = evidence.get("read_back")
    versions = None
    if isinstance(read_back, dict):
        versions = {
            name: _outcome_version(read_back.get(name))
            for name in (
                "plan_installed", "plan_latest", "post_installed", "post_latest"
            )
        }
    return {
        "status": status,
        "outcome_class": outcome_class,
        "mismatch_fields": _outcome_codes(result.get("mismatch_fields")),
        "failure_category": _outcome_code(evidence.get("failure_category")),
        "versions": versions,
        "pre_update_backup_id": backup_id,
        # How a restore would be made, not whether one is needed.
        "manual_restore_mechanism": None
        if backup_id is None
        else ADDON_UPDATE_RESTORE_MECHANISM,
        "manual_restore_required": _update_manual_restore_required(
            status, outcome_class
        ),
    }


def _addon_options_mismatch_facts(value: Any) -> dict[str, Any] | None:
    """Changed paths and withheld states only; never an option value."""

    if not isinstance(value, dict):
        return None
    named: list[dict[str, Any]] = []
    overflow = _outcome_count(value.get("named_overflow"))
    for entry in value.get("named") or []:
        path = entry.get("path") if isinstance(entry, dict) else None
        field = None
        if isinstance(path, list):
            try:
                field = addon_options.review_field_name(path)
            except (TypeError, ValueError):
                field = None
        kind = _outcome_code(entry.get("kind")) if isinstance(entry, dict) else None
        if (
            field is None
            or len(field) > addon_options.REVIEW_FIELD_CHARS
            or not field.isprintable()
            or kind not in {"shown", "withheld"}
            or len(named) >= _OUTCOME_MAX_NAMED
        ):
            overflow += 1
            continue
        row: dict[str, Any] = {"field": field, "kind": kind}
        if kind == "withheld":
            row["planned_state"] = _outcome_code(entry.get("planned_state"))
            row["observed_state"] = _outcome_code(entry.get("observed_state"))
        named.append(row)
    delta = value.get("unnamed_count_delta")
    delta = delta if isinstance(delta, dict) else {}
    return {
        "named": named,
        "named_overflow": overflow,
        "unnamed_count_delta": {
            code: count
            for code, count in sorted(
                (str(key), item) for key, item in delta.items()
            )[:_OUTCOME_MAX_CODES]
            if _outcome_code(code) is not None
            and type(count) is int
            and -1_000_000 <= count <= 1_000_000
        },
        "withheld_digest_changed": value.get("withheld_digest_changed") is True,
    }


def _addon_options_readback_facts(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    evidence = result.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    advisory = evidence.get("advisory")
    return {
        "status": _outcome_code(result.get("status")),
        "outcome_class": _outcome_code(evidence.get("outcome_class")),
        "mismatch_fields": _outcome_codes(result.get("mismatch_fields")),
        "failure_category": _outcome_code(evidence.get("failure_category")),
        "options_mismatch": _addon_options_mismatch_facts(
            evidence.get("mismatch")
        ),
        "ambiguous_read_back": None
        if not isinstance(advisory, dict)
        else {
            name: advisory.get(name) is True
            for name in (
                "read_back_matches_sent_body",
                "read_back_matches_prior_options",
            )
        },
        # History only: whether this read-back prepared a descriptor. The
        # public projection adds current availability (A2-R1-05).
        "rollback_descriptor_prepared": isinstance(
            evidence.get("rollback_descriptor"), dict
        ),
    }


# HAMCP-809 (A2-R2-01): the closed shapes the projections above write. A
# stored record is returned only when every field has its written type and
# bound; anything else is omitted, never raised.
def _shape(value: Any, spec: dict[str, Any]) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == set(spec)
        and all(check(value[name]) for name, check in spec.items())
    )


def _is_none(value: Any) -> bool:
    return value is None


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def _is_code(value: Any) -> bool:
    return isinstance(value, str) and _outcome_code(value) == value


def _is_code_or_none(value: Any) -> bool:
    return value is None or _is_code(value)


def _is_bool_or_none(value: Any) -> bool:
    return value is None or _is_bool(value)


def _is_identifier(value: Any) -> bool:
    return value is None or (
        isinstance(value, str) and _outcome_identifier(value) == value
    )


def _is_version(value: Any) -> bool:
    return value is None or (
        isinstance(value, str) and _outcome_version(value) == value
    )


def _is_count(value: Any) -> bool:
    return type(value) is int and _outcome_count(value) == value


def _is_codes(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= _OUTCOME_MAX_CODES
        and all(map(_is_code, value))
    )


def _is_review_field(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= addon_options.REVIEW_FIELD_CHARS
        and value.isprintable()
    )


def _is_named_row(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("kind") == "shown":
        return _shape(value, {"field": _is_review_field, "kind": _is_code})
    return value.get("kind") == "withheld" and _shape(
        value,
        {
            "field": _is_review_field,
            "kind": _is_code,
            "planned_state": _is_code_or_none,
            "observed_state": _is_code_or_none,
        },
    )


def _is_count_delta(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and len(value) <= _OUTCOME_MAX_CODES
        and all(
            _is_code(code)
            and type(count) is int
            and -1_000_000 <= count <= 1_000_000
            for code, count in value.items()
        )
    )


def _is_options_mismatch(value: Any) -> bool:
    return value is None or _shape(
        value,
        {
            "named": lambda rows: isinstance(rows, list)
            and len(rows) <= _OUTCOME_MAX_NAMED
            and all(map(_is_named_row, rows)),
            "named_overflow": _is_count,
            "unnamed_count_delta": _is_count_delta,
            "withheld_digest_changed": _is_bool,
        },
    )


def _is_ambiguous_read_back(value: Any) -> bool:
    return value is None or _shape(
        value,
        {
            "read_back_matches_sent_body": _is_bool,
            "read_back_matches_prior_options": _is_bool,
        },
    )


def _is_versions(value: Any) -> bool:
    return value is None or _shape(
        value,
        {
            name: _is_version
            for name in (
                "plan_installed", "plan_latest", "post_installed", "post_latest"
            )
        },
    )


_DISPATCH_FAILURE_SHAPE = {
    "outcome": _is_none,
    "failure_category": _is_code_or_none,
    "dispatched": _is_bool,
}
_READBACK_COMMON_SHAPE = {
    "status": _is_code_or_none,
    "outcome_class": _is_code_or_none,
    "mismatch_fields": _is_codes,
    "failure_category": _is_code_or_none,
}
ADDON_OUTCOME_SHAPES = {
    "update_addon": (
        {
            "outcome": _is_code_or_none,
            "failure_category": _is_none,
            "update_sent": _is_bool,
            "provider_response_received": _is_bool,
            "pre_update_backup_id": _is_identifier,
            "pre_update_backup_content_check": _is_code_or_none,
        },
        {
            **_READBACK_COMMON_SHAPE,
            "versions": _is_versions,
            "pre_update_backup_id": _is_identifier,
            "manual_restore_mechanism": lambda value: value is None
            or value == ADDON_UPDATE_RESTORE_MECHANISM,
            "manual_restore_required": _is_bool_or_none,
        },
    ),
    "set_addon_options": (
        {
            "outcome": _is_code_or_none,
            "failure_category": _is_none,
            "provider_response_received": _is_bool,
        },
        {
            **_READBACK_COMMON_SHAPE,
            "options_mismatch": _is_options_mismatch,
            "ambiguous_read_back": _is_ambiguous_read_back,
            "rollback_descriptor_prepared": _is_bool,
        },
    ),
}


def addon_outcome_facts_valid(operation: Any, dispatch: Any, readback: Any) -> bool:
    """Whether stored dispatch and read-back facts have a written shape."""

    if not isinstance(operation, str) or operation not in ADDON_OUTCOME_SHAPES:
        return False
    dispatch_shape, readback_shape = ADDON_OUTCOME_SHAPES[operation]
    return (
        dispatch is None
        or _shape(dispatch, dispatch_shape)
        or _shape(dispatch, _DISPATCH_FAILURE_SHAPE)
    ) and (readback is None or _shape(readback, readback_shape))


# A1-03: the one operation each operational capability's outcome may name.
_OPERATION_FOR_CAPABILITY = {
    capability: operation for capability, operation, _target in OPERATIONAL_REGISTRATIONS
}


class AddonOutcomeStore:
    """One atomic, hash-checked outcome file per child; latest facts win.

    The facts are the bounded projections above, so nothing here is an
    option value, a credential or an authority to act.
    """

    def __init__(self, storage_root: Any) -> None:
        self.root = Path(storage_root) / "addon_outcome"
        self._lock = threading.Lock()

    def _path(self, child_id: str) -> Path:
        name = hashlib.sha256(child_id.encode("utf-8")).hexdigest()
        return self.root / f"{name}.json"

    def record(
        self,
        child_id: str,
        operation: str,
        *,
        dispatch: dict[str, Any] | None = None,
        readback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if operation not in ADDON_OUTCOME_OPERATIONS:
            raise ValueError("add-on outcome operation is not supported")
        with self._lock:
            existing = self.get(child_id)
            if existing is None and not name_is_free(self._path(child_id)):
                # A1-03: a present record that does not read back is kept as
                # evidence; it is never replaced by a value missing its facts.
                raise ValueError("add-on outcome record is unreadable")
            if existing is not None and existing["operation"] != operation:
                raise ValueError("add-on outcome operation changed")
            value = {
                "model": ADDON_OUTCOME_MODEL,
                "child_id": child_id,
                "operation": operation,
                "dispatch": dispatch
                if dispatch is not None
                else None if existing is None else existing["dispatch"],
                "readback": readback
                if readback is not None
                else None if existing is None else existing["readback"],
            }
            if not addon_outcome_facts_valid(
                operation, value["dispatch"], value["readback"]
            ):
                # The reader would omit it: never write what cannot be read.
                raise ValueError("add-on outcome facts are not a written shape")
            value["record_hash"] = stable_hash(value)
            self.root.mkdir(parents=True, exist_ok=True)
            path = self._path(child_id)
            temporary = path.with_name(
                f".outcome.tmp-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
            )
            try:
                with open(temporary, "x", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(value, sort_keys=True, separators=(",", ":"))
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return value

    def get(self, child_id: str) -> dict[str, Any] | None:
        """The stored value only when closed and hash-consistent."""

        try:
            value = json.loads(self._path(child_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            not isinstance(value, dict)
            or set(value) != ADDON_OUTCOME_FIELDS
            or value["model"] != ADDON_OUTCOME_MODEL
            or not isinstance(value["child_id"], str)
            or value["child_id"] != child_id
            or not addon_outcome_facts_valid(
                value["operation"], value["dispatch"], value["readback"]
            )
            or not isinstance(value["record_hash"], str)
            or value["record_hash"]
            != stable_hash(
                {name: item for name, item in value.items() if name != "record_hash"}
            )
        ):
            return None
        return value


class _EvidenceCapturingLifecycleGateway:
    """Persist bounded disruption/readmission facts before adapter projection."""

    def __init__(
        self,
        delegate: Any,
        recorder: Callable[..., None],
        auditor: Callable[[str], None],
        send_recorder: Callable[[], None],
        outcome_recorder: Callable[..., None] | None = None,
    ):
        self.delegate = delegate
        self.recorder = recorder
        self.auditor = auditor
        self.send_recorder = send_recorder
        self.outcome_recorder = outcome_recorder

    def _record_outcome(self, operation: str, **facts: Any) -> None:
        # The gateway's own result is authoritative; a failure to record its
        # bounded facts (an unreadable record included, A1-03) never replaces
        # it. The public outcome then reads ``None``: nothing readable.
        if self.outcome_recorder is None:
            return
        try:
            self.outcome_recorder(operation, **facts)
        except Exception:
            pass

    def _record_failed_dispatch(self, operation: str, exc: Exception) -> None:
        self._record_outcome(
            operation, dispatch=_addon_dispatch_failure_facts(exc)
        )

    async def _dispatch(self, call, *, before_dispatch, frame_written=False):
        async def boundary():
            await before_dispatch()
            self.auditor("provider_invocation_started")
            if not frame_written:
                # OD-6(ii): the provider sends immediately after this callback.
                self.send_recorder()

        try:
            if frame_written:
                # HAMCP-644 (D27): the send time is the instant the command
                # frame was written, not the instant a connection was begun;
                # a call that never wrote its frame records no send time.
                with observe_provider_frame(self.send_recorder):
                    result = await call(boundary)
            else:
                result = await call(boundary)
        except Exception as exc:
            self.auditor(_operational_failure_audit(exc))
            raise
        self.auditor("provider_response_received")
        return result

    async def planning_evidence(self, operation, target, **kwargs):
        return await self.delegate.planning_evidence(operation, target, **kwargs)

    async def dispatch_reload(self, target, *, before_dispatch):
        return await self._dispatch(
            lambda boundary: self.delegate.dispatch_reload(
                target, before_dispatch=boundary
            ),
            before_dispatch=before_dispatch,
        )

    async def dispatch_addon_restart(self, slug, *, before_dispatch, **kwargs):
        return await self._dispatch(
            lambda boundary: self.delegate.dispatch_addon_restart(
                slug, before_dispatch=boundary, **kwargs
            ),
            before_dispatch=before_dispatch,
        )

    async def dispatch_self_addon_restart(self, slug, *, before_dispatch, **kwargs):
        return await self._dispatch(
            lambda boundary: self.delegate.dispatch_self_addon_restart(
                slug, before_dispatch=boundary, **kwargs
            ),
            before_dispatch=before_dispatch,
        )

    async def dispatch_addon_state(self, slug, *, before_dispatch, **kwargs):
        return await self._dispatch(
            lambda boundary: self.delegate.dispatch_addon_state(
                slug, before_dispatch=boundary, **kwargs
            ),
            before_dispatch=before_dispatch,
        )

    async def dispatch_addon_update(self, slug, *, before_dispatch, **kwargs):
        # HAMCP-809 (A2 d): the add-on's own backup and the update are one
        # dispatch boundary; the backup's identity is recorded for read-back.
        try:
            result = await self._dispatch(
                lambda boundary: self.delegate.dispatch_addon_update(
                    slug, before_dispatch=boundary, **kwargs
                ),
                before_dispatch=before_dispatch,
            )
        except LifecycleGatewayError as exc:
            self._record_failed_dispatch("update_addon", exc)
            raise
        # A2-R1-01/R1-05: where the apply stopped and the recovery backup
        # stay readable from the public task result.
        self._record_outcome(
            "update_addon", dispatch=_addon_update_dispatch_facts(result)
        )
        backup = getattr(result, "backup", None)
        if isinstance(backup, dict):
            self.recorder(
                provider_operation_id=backup.get("operation_id"),
                provider_backup_id=backup.get("backup_id"),
            )
        return result

    async def dispatch_addon_options(self, slug, *, before_dispatch, **kwargs):
        # HAMCP-809 (A2 h): one options POST; the add-on is not restarted.
        try:
            result = await self._dispatch(
                lambda boundary: self.delegate.dispatch_addon_options(
                    slug, before_dispatch=boundary, **kwargs
                ),
                before_dispatch=before_dispatch,
            )
        except LifecycleGatewayError as exc:
            self._record_failed_dispatch("set_addon_options", exc)
            raise
        self._record_outcome(
            "set_addon_options", dispatch=_addon_options_dispatch_facts(result)
        )
        return result

    async def dispatch_home_assistant_restart(self, *, before_dispatch):
        return await self._dispatch(
            lambda boundary: self.delegate.dispatch_home_assistant_restart(
                before_dispatch=boundary
            ),
            before_dispatch=before_dispatch,
            frame_written=True,
        )

    async def verify_reload(self, target):
        return await self.delegate.verify_reload(target)

    async def verify_addon_restart(self, slug, **kwargs):
        result = await self.delegate.verify_addon_restart(slug, **kwargs)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            self.recorder(
                provider_readmission_observed=(
                    evidence.get("restart_proof") == "upstream_readmission"
                )
            )
        return result

    async def verify_addon_state(self, slug, **kwargs):
        # HAMCP-809: the reached state is the evidence; no readmission.
        result = await self.delegate.verify_addon_state(slug, **kwargs)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            self.recorder(provider_readmission_observed=False)
        return result

    async def verify_addon_update(self, slug, **kwargs):
        # HAMCP-809 (A2 d): four versions are the evidence; no readmission.
        result = await self.delegate.verify_addon_update(slug, **kwargs)
        facts = _addon_update_readback_facts(result)
        if facts is not None:
            self._record_outcome("update_addon", readback=facts)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            self.recorder(provider_readmission_observed=False)
        return result

    async def verify_addon_options(self, slug, **kwargs):
        # HAMCP-809 (A2 h): the exact read-back is the evidence; no restart.
        result = await self.delegate.verify_addon_options(slug, **kwargs)
        facts = _addon_options_readback_facts(result)
        if facts is not None:
            self._record_outcome("set_addon_options", readback=facts)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            self.recorder(provider_readmission_observed=False)
        return result

    async def verify_self_addon_restart(self, slug, **kwargs):
        # HAMCP-809 (D54): a new Engineering process proves the restart; the
        # Supervisor path has no upstream readmission to record.
        result = await self.delegate.verify_self_addon_restart(slug, **kwargs)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            self.recorder(provider_readmission_observed=False)
        return result

    async def verify_home_assistant_restart(self, **kwargs):
        result = await self.delegate.verify_home_assistant_restart(**kwargs)
        evidence = result.get("evidence") if isinstance(result, dict) else None
        if isinstance(evidence, dict):
            reconnected = evidence.get("home_assistant_reconnected") is True
            self.recorder(
                outage_observed=evidence.get("outage_observed") is True,
                reconnect_observed=reconnected,
                provider_readmission_observed=(
                    reconnected
                    and (
                        evidence.get("post_restart_configuration_valid") is True
                        or isinstance(evidence.get("runtime_checks"), dict)
                    )
                ),
            )
        return result


class F3RuntimeIntegration:
    """Sole Beta 20 execution authority for all accepted covered routes."""

    def __init__(
        self,
        *,
        service: Any,
        storage_root: str,
        configuration_gateway: Any,
        backup_gateway: Any,
        lifecycle_gateway: Any,
        retention_days: int,
        helper_state_gateway: Any = None,
        dashboard_gateway: Any | None = None,
        core_runtime: Any | None = None,
        input_select_gateway: Any = None,
    ):
        self.service = service
        self.core_runtime = core_runtime
        # HAMCP-181 PR2 (OD-6(ii)): in-process exact provider send times by
        # child, persisted into the task verification summary at projection.
        # A restart loses an unprojected value; it is then never invented.
        self._provider_call_started_at: dict[str, str] = {}
        self._storage_root = storage_root
        # HAMCP-777: what a refused step says instead of the general text, by
        # child id. Read once, when the parent of the step is written.
        self._refusal_details: dict[str, tuple[str, str]] = {}
        self.children = ChildExecutionRepository(
            storage_root, retention_days=retention_days,
            event_sink=self._emit_lock_cleanup_audit_event,
            set_aside=getattr(
                service.task_repository, "set_aside", NOTHING_SET_ASIDE
            ),
        )
        # HAMCP-789: a full record may drop bookkeeping only once the audit log
        # has it. Without an audit log nothing is owed to one.
        self.children.audit_absent = lambda: self.service.audit is None
        self.children.audit_flush = self._flush_child_audit
        self.children.recover_initialization(service.task_repository)
        self.locks = RuntimeLockStore(
            storage_root,
            self.children,
            event_sink=self._emit_f3_audit_event,
            now=service.now,
        )
        self.locks.integration = self
        # HAMCP-298: creation-time identity sidecar, keyed by child id.
        self.created_identities = created_object_identity.CreatedIdentityStore(
            storage_root
        )
        # HAMCP-809 (A2-R1-05): bounded add-on outcome facts, keyed by child.
        self.addon_outcomes = AddonOutcomeStore(storage_root)
        self._reconstruct_selective_holds()
        self._finish_pending_hold_releases()
        config_gateway = _AuditedConfigurationGateway(
            ExistingConfigurationGatewayBridge(configuration_gateway),
            self._audit_provider_boundary,
            self._record_provider_send,
        )
        configuration_adapters = {
            f"{action}_{resource}_configuration": ConfigurationOperationAdapter(
                resource, action, config_gateway, now=service.now
            )
            for resource in ("automation", "script", "input_boolean", "input_number")
            for action in ("create", "update")
        }
        # HAMCP-346: storage-collection helper settings are update-only.
        for resource in (
            "counter",
            "input_button",
            "input_datetime",
            "input_select",
            "input_text",
            "timer",
        ):
            configuration_adapters[
                f"update_{resource}_configuration"
            ] = ConfigurationOperationAdapter(
                resource, "update", config_gateway, now=service.now
            )
        # HAMCP-165: label registry entries are created and updated.
        for action, identity in LABEL_CAPABILITY_IDENTITIES.items():
            configuration_adapters[identity] = ConfigurationOperationAdapter(
                LABEL_RESOURCE_TYPE, action, config_gateway, now=service.now
            )
        # HAMCP-069A-1 / 069B: entity registry writes are update-only.
        for resource, identity in AVAILABILITY_EXPOSURE_CAPABILITY_IDENTITIES.items():
            configuration_adapters[identity] = ConfigurationOperationAdapter(
                resource, "update", config_gateway, now=service.now
            )
        configuration_adapters[
            ENTITY_METADATA_CAPABILITY_IDENTITY
        ] = ConfigurationOperationAdapter(
            ENTITY_METADATA_RESOURCE_TYPE,
            "update",
            config_gateway,
            now=service.now,
        )
        # HAMCP-106: dashboard metadata is update-only, one exact dashboard.
        configuration_adapters[
            dashboard_metadata_contract.CAPABILITY_IDENTITY
        ] = ConfigurationOperationAdapter(
            dashboard_metadata_contract.RESOURCE_TYPE,
            dashboard_metadata_contract.ACTION,
            config_gateway,
            now=service.now,
        )
        # HAMCP-071: scene configuration is update-only, one exact scene.
        configuration_adapters[
            scene_configuration_contract.CAPABILITY_IDENTITY
        ] = ConfigurationOperationAdapter(
            scene_configuration_contract.RESOURCE_TYPE,
            scene_configuration_contract.ACTION,
            config_gateway,
            now=service.now,
        )
        # HAMCP-155: governed deletion is a separate adapter class that checks
        # its own sibling-profile admission at preflight and again before
        # durable intent, so it refuses with zero writes even when no Core
        # runtime (and so no Core dispatch guard) is composed.
        for resource, identity in CONFIGURATION_DELETE_CAPABILITY_IDENTITIES.items():
            configuration_adapters[identity] = ConfigurationDeleteAdapter(
                resource,
                config_gateway,
                admission=self._configuration_delete_admitted,
                now=service.now,
                created_object_binding=self._created_object_binding,
            )
        # HAMCP-298: a created scene/helper delete is its own adapter class,
        # admitted only by its type's runtime-only profile and only with the
        # plan-bound created-object ownership marker.
        for resource in created_object_delete_contract.RESOURCE_TYPES:
            configuration_adapters[
                created_object_delete_contract.CAPABILITY_IDENTITIES[resource]
            ] = CreatedObjectDeleteAdapter(
                resource,
                config_gateway,
                admission=partial(self._created_delete_admitted, resource),
                now=service.now,
                created_object_binding=self._created_object_binding,
            )
        # HAMCP-329: scene create is its own adapter class under its own
        # runtime-only profile; the update adapter never creates.
        configuration_adapters[
            scene_configuration_contract.CREATE_CAPABILITY_IDENTITY
        ] = SceneCreateAdapter(
            config_gateway,
            admission=self._scene_create_admitted,
            now=service.now,
        )
        # HAMCP-232 H2-R1: every options flow is recorded under this storage
        # root before it is opened, so an unconfirmed abort survives a
        # restart and is retried by the recovery sweep.  The gateway opens
        # no flow without it.
        self.helper_options_gateway = getattr(configuration_gateway, "helper_options", None)
        self.helper_options_flows: HelperOptionsFlowLedger | None = None
        self._helper_options_flow_sweep: dict[str, int] | None = None
        if self.helper_options_gateway is not None:
            self.helper_options_flows = HelperOptionsFlowLedger(storage_root, now=service.now)
            self.helper_options_gateway.flow_ledger = self.helper_options_flows
        # HAMCP-232: the options-flow edit is a separate adapter class with
        # the same self-checked admission, read again before every readback.
        configuration_adapters[
            helper_options_contract.CAPABILITY_IDENTITY
        ] = HelperOptionsAdapter(
            config_gateway,
            admission=self._helper_options_admitted,
            now=service.now,
        )
        self.evidence_reader = _OperationalEvidenceReader(self)
        captured_backup = (
            None
            if backup_gateway is None
            else _EvidenceCapturingBackupGateway(
                backup_gateway,
                self._record_operation_evidence,
                self._audit_provider_boundary,
                self._record_provider_send,
            )
        )
        captured_lifecycle = (
            None
            if lifecycle_gateway is None
            else _EvidenceCapturingLifecycleGateway(
                lifecycle_gateway,
                self._record_operation_evidence,
                self._audit_provider_boundary,
                self._record_provider_send,
                self._record_addon_outcome,
            )
        )
        self.operational_adapter = OperationalAdministrationAdapter(
            backup_gateway=captured_backup,
            lifecycle_gateway=captured_lifecycle,
            helper_state_gateway=(
                _AuditedHelperStateGateway(
                    helper_state_gateway,
                    self._audit_provider_boundary,
                    self._record_provider_send,
                )
                if helper_state_gateway is not None
                else None
            ),
            helper_dependency_risk_reader=(
                service.helper_dependency_risk_reader
            ),
            input_select_gateway=(
                _AuditedInputSelectGateway(
                    input_select_gateway,
                    self._audit_provider_boundary,
                    self._record_provider_send,
                )
                if input_select_gateway is not None
                else None
            ),
            input_select_dependency_risk_reader=getattr(
                service, "input_select_dependency_risk_reader", None
            ),
            evidence_reader=self.evidence_reader,
            authority_reader=self._operational_authority,
            now=service.now,
        )
        self.dashboard_adapter = DashboardUpdateAdapter(
            _AuditedDashboardGateway(
                dashboard_gateway,
                self._audit_provider_boundary,
                self._record_provider_send,
            )
            if dashboard_gateway is not None
            else None,
            service.dashboard_artifacts,
            now=service.now,
        )
        self.registry = ClosedAdapterRegistry.build(
            configuration_adapters=configuration_adapters,
            operational_adapter=self.operational_adapter,
            dashboard_adapter=self.dashboard_adapter,
        )
        self._configuration_adapters = configuration_adapters
        from ..governance.configuration_reverification import ConfigurationReverification
        self.configuration_reverification = ConfigurationReverification(self, storage_root)
        self._prepared_cache: dict[str, Any] = {}
        self._sequence_lock_cache: dict[str, tuple[Any, ...]] = {}
        # This process-local lifecycle is admission evidence, not a storage cache.
        # Deep health may run in a worker; publish transitions under one short lock.
        self._readiness_lock = threading.RLock()
        self._startup_complete = False
        self._readiness_faults: dict[str, int] = {}
        self._readiness_fault_categories: dict[str, int] = {}
        self._readiness_revision = 0
        self._recovery_running = False
        self._supervisor_task: asyncio.Task | None = None
        self._coordinator_initialized = False
        self._last_sweep_at: str | None = None
        self._next_sweep_at: str | None = None
        self._sweep_collisions = 0
        self._sweep_failures = 0
        # Owner-loop only: deep-health scans currently holding a fence, and
        # consecutive idle historical-cursor writes deferred on their behalf.
        self._health_fence_holders = 0
        self._recovery_cursor_deferrals = 0
        # Navigation only: where a phase stopped among waiting children.
        self._waiter_resume: dict[str, str] = {}
        # Navigation only: children found waiting since the active cursor last
        # moved. More than one sweep may be needed to look at all of them, so
        # ``_still_waits`` looks again before the cursor passes them.
        self._waiters_seen: set[str] = set()
        self._approval_consumption_failures = 0
        self._fallback_count = 0
        self._recovery_monotonic = time.monotonic

    def readiness_state(self) -> dict[str, Any]:
        """Bounded lifecycle observation: no repositories, providers or scheduling."""
        with self._readiness_lock:
            supervisor_stopped = (
                self._supervisor_task is not None and self._supervisor_task.done()
            )
            faulted = bool(self._readiness_faults) or supervisor_stopped
            return {
                "request_ready": self._startup_complete,
                "execution_ready": self._startup_complete and not faulted,
                "status": "faulted" if faulted else (
                    "ready" if self._startup_complete else "initializing"
                ),
                "faults": sorted({
                    *self._readiness_fault_categories
                } | ({"supervisor_stopped"} if supervisor_stopped else set())),
            }

    def _readiness_fault(self, key: str) -> None:
        with self._readiness_lock:
            self._readiness_revision += 1
            if key not in self._readiness_faults:
                category = key.split(":", 1)[0]
                self._readiness_fault_categories[category] = (
                    self._readiness_fault_categories.get(category, 0) + 1
                )
            self._readiness_faults[key] = self._readiness_revision

    def _clear_readiness_fault(self, key: str, revision: int | None) -> None:
        with self._readiness_lock:
            if revision is not None and self._readiness_faults.get(key) == revision:
                del self._readiness_faults[key]
                category = key.split(":", 1)[0]
                self._readiness_fault_categories[category] -= 1
                if not self._readiness_fault_categories[category]:
                    del self._readiness_fault_categories[category]

    def _require_execution_ready(self) -> None:
        with self._readiness_lock:
            if self.readiness_state()["execution_ready"]:
                return
            recovery = _RECOVERY_READINESS.get()
            if (
                recovery is not None and recovery[0] is self
                and "execution_storage" not in self._readiness_faults
                and (self._supervisor_task is None or not self._supervisor_task.done())
                and all(
                    revision <= recovery[1] or (
                        key.startswith("recovery_child:")
                        and key != "recovery_child:" + str(_ACTIVE_F3_CHILD.get())
                    )
                    for key, revision in self._readiness_faults.items()
                )
            ):
                # Only an existing recovery operation in this validated pass.
                # Its exact plan, current authority, locks and intent checks
                # still decide dispatch. This never admits a new apply request.
                return
        raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)

    def _validate_readiness_storage(self) -> None:
        """Recovery-only audit, including history beyond the scheduler's page.

        Never called by readiness. Read every declaration/envelope even when a
        reconciliation response would truncate at 100 pending children. This
        establishes read integrity, not spare capacity or future write success.
        """
        self.children.health()
        self.children.active_recovery_checkpoint()
        self.children.active_recovery_cursor()
        self.children.recovery_cursor()
        self.locks.snapshot()
        # HAMCP-738 D2: the task index, rebuilt (every record read, ambiguous
        # ownership refused) only when stale, instead of a full task scan.
        self.service.task_repository.navigation_metrics()
        for declaration in self.children.all_declarations():
            self.children.get(declaration["child_id"])
            self.children.runtime(declaration["child_id"])
        self._health()
        with self._readiness_lock:
            task_ids = tuple(key.split(":", 1)[1] for key in self._readiness_faults
                             if key.startswith("task_projection:"))
        for task_id in task_ids:
            task = self.service.task_repository.get(task_id)
            if task is None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            self._decorate_task(task)

    def _record_addon_outcome(self, operation: str, **facts: Any) -> None:
        child_id = _ACTIVE_F3_CHILD.get()
        if child_id is None:
            raise RuntimeError("add-on outcome has no active child authority")
        self.addon_outcomes.record(child_id, operation, **facts)

    def _record_operation_evidence(self, **values: Any) -> None:
        child_id = _ACTIVE_F3_CHILD.get()
        if child_id is None:
            raise RuntimeError("operational evidence has no active child authority")
        runtime = self.children.runtime(child_id)
        existing = dict(runtime["operation_evidence"])
        for name in ("provider_operation_id", "provider_backup_id"):
            candidate = values.get(name)
            if candidate is not None:
                if not isinstance(candidate, str) or not candidate:
                    raise RuntimeError("operational identity evidence is invalid")
                if existing[name] not in {None, candidate}:
                    raise RuntimeError("operational identity evidence changed")
                existing[name] = candidate
        for name in (
            "outage_observed", "reconnect_observed",
            "provider_readmission_observed",
        ):
            if values.get(name) is True:
                existing[name] = True
        existing["evidence_hash"] = stable_hash(
            {name: value for name, value in existing.items() if name != "evidence_hash"}
        )
        bound = _BOUND_CHILD_FACTS.get()
        stored = self.children.update_runtime(
            child_id,
            changes={"operation_evidence": existing},
            expected=None if bound is None else bound[0],
        )
        if bound is not None:
            bound[0] = stored

    def _audit_provider_boundary(self, event_type: str) -> None:
        if event_type == "provider_invocation_started":
            self._require_execution_ready()
        child_id = _ACTIVE_F3_CHILD.get()
        if child_id is not None:
            self._emit_f3_audit_event(
                {"event_type": event_type, "task_id": child_id}
            )

    def _record_provider_send(self) -> None:
        """OD-6(ii): record the child's exact provider send time.

        Called only at the send boundary: immediately before the provider
        client issues the one mutating request, never at gateway entry.  The
        first send of a child is its one dispatch, so a time is never replaced.
        """

        child_id = _ACTIVE_F3_CHILD.get()
        if child_id is not None:
            self._provider_call_started_at.setdefault(
                child_id, self.service._timestamp()
            )

    def _record_core_outage(self, declaration: dict[str, Any], record: Any) -> None:
        """HAMCP-732: keep the outage Core's own record shows, written once.

        For a sent, unsettled Core restart only: admitted authority was
        withdrawn because the connection was lost, strictly after the recorded
        send and by the evidence deadline. Nothing is read or claimed. It is
        never proof of success, and no recorded send time means no evidence.
        """

        if (
            declaration["capability_id"] != _CORE_RESTART_CAPABILITY
            or record is None
            or record.terminal
            or record.dispatch_intent is None
        ):
            return
        retirements = getattr(self.core_runtime, "admitted_retirements", None)
        if not callable(retirements):
            return
        child_id = declaration["child_id"]
        try:
            sent_at = parse_timestamp(
                self.evidence_reader._provider_send_at(
                    SimpleNamespace(
                        child_execution_id=child_id,
                        public_task_id=declaration["public_task_id"],
                    )
                ),
                field_name="provider_send_at",
            )
        except ValueError:
            return
        deadline = parse_timestamp(
            record.dispatch_intent["evidence_deadline"],
            field_name="evidence_deadline",
        )
        if not any(
            cause in _CORE_RESTART_CLOSE_CAUSES and sent_at < at <= deadline
            for at, cause in retirements()
        ):
            return
        if self.children.runtime(child_id)["operation_evidence"]["outage_observed"]:
            return
        token = _ACTIVE_F3_CHILD.set(child_id)
        try:
            self._record_operation_evidence(outage_observed=True)
        finally:
            _ACTIVE_F3_CHILD.reset(token)

    def _reconstruct_selective_holds(self) -> None:
        records = self.locks.records()
        for declaration in self.children.all_declarations():
            held = tuple(
                item for item in records
                if item.task_id == declaration["child_id"] and item.conflict_hold
            )
            runtime = self.children.runtime(declaration["child_id"])
            if held and self._hold_mismatch_contained(
                declaration,
                self.children.get(declaration["child_id"]),
                runtime,
                records,
            ):
                # HAMCP-797: every declared key is still blocked by this
                # child's own rows. Start, change nothing, list it in health.
                continue
            stored = runtime["selective_hold_tokens"]
            if held:
                if {item.key for item in held} != set(
                    declaration["selective_hold_keys"]
                ):
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                tokens = [
                    {"key": item.key, "generation": item.generation, "mode": item.mode}
                    for item in held
                ]
                if stored and stored != tokens:
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                if not stored:
                    try:
                        if not self._hold_is_stored(held):
                            continue
                    except LockStorageError:
                        # The recovery sweep stores them, as its own duty.
                        continue
                    self.children.update_runtime(
                        declaration["child_id"],
                        changes={
                            "selective_hold_tokens": tokens,
                            "selective_hold_promoted_at": held[0].last_renewed_at,
                            "selective_hold_reason": "reconstructed_conflict_hold",
                        },
                    )
            elif stored and runtime["hold_release_authority"] is None:
                parent = self.service.task_repository.get(
                    declaration["public_task_id"]
                )
                execution = self.children.get(declaration["child_id"])
                if not (
                    parent is not None
                    and self._is_terminal_zero_dispatch_parent(parent)
                    and execution is not None
                    and execution.dispatch_intent is None
                ):
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    )
                # A process can die after a terminal-parent cancellation or
                # exact lock release but before clearing the runtime token
                # projection. Preserve that evidence for the bounded recovery
                # sweep instead of making startup permanently fail.

    @staticmethod
    def _finished_unresolved(record: Any, runtime: dict[str, Any]) -> bool:
        """A possibly sent child in manual review with no release decided."""

        return bool(
            record is not None
            and record.terminal
            and record.normalized_outcome == "manual_review_required"
            and record.dispatch_intent is not None
            and runtime["hold_release_authority"] is None
        )

    def _hold_mismatch_contained(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
    ) -> bool:
        """HAMCP-797: hold rows disagree with their record, but all block.

        True only for a finished, unresolved child whose hold rows differ from
        its declared keys or stored tokens while every declared key has a row
        with this child's exact owner, plan, attempt and operation. Another
        owner's row never counts. Nothing is written for such a child.
        """

        if not self._finished_unresolved(record, runtime):
            return False
        own = [
            item for item in lock_records
            if item.task_id == declaration["child_id"]
        ]
        held = [item for item in own if item.conflict_hold]
        declared = set(declaration["selective_hold_keys"])
        tokens = [
            {"key": item.key, "generation": item.generation, "mode": item.mode}
            for item in held
        ]
        if not held or (
            {item.key for item in held} == declared
            and runtime["selective_hold_tokens"] in ([], tokens)
        ):
            return False
        identity = record.execution_identity()
        owners = {
            identity.owner_id, *(item["owner_id"] for item in record.lock_tokens)
        }
        return declared <= {
            item.key for item in own
            if item.owner_id in owners
            and item.plan_id == identity.plan_id == declaration["plan_id"]
            and item.attempt_id == identity.attempt_id == declaration["attempt_id"]
            and item.operation_id == record.operation
        }

    def _unfinished_hold(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
    ) -> str | None:
        """HAMCP-797: what a finished child's lock rows still need.

        The executor stores manual review first and makes the hold second; a
        stop between the two leaves ordinary rows. ``promote``: make the hold.
        ``record``: the hold exists, its tokens are not stored. Anything that
        does not match exactly is ``undetermined`` and is never changed.
        """

        if (
            not self._finished_unresolved(record, runtime)
            or runtime["reconciliation_result"] == TERMINAL_PARENT_CLEANUP_PENDING
        ):
            return None
        return self._hold_step(declaration, record, runtime, lock_records)

    def _hold_step(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
    ) -> str | None:
        """The part of ``_unfinished_hold`` that compares the lock rows."""

        declared = set(declaration["selective_hold_keys"])
        own = [
            item for item in lock_records
            if item.task_id == declaration["child_id"]
        ]
        if any(
            item.key not in declared
            and (
                item.conflict_hold
                or not self._lock_record_matches_execution_authority(
                    declaration, record, item
                )
            )
            for item in own
        ):
            # Making the hold releases the other rows of this child. Only an
            # ordinary row with its exact authority may be released that way.
            return "undetermined"
        rows = [item for item in own if item.key in declared]
        stored = runtime["selective_hold_tokens"]
        if not rows and not stored:
            return None
        if {item.key for item in rows} != declared or not all(
            self._lock_record_matches_execution_authority(declaration, record, item)
            for item in rows
        ):
            return "undetermined"
        if not any(item.conflict_hold for item in rows):
            return "undetermined" if stored else "promote"
        if not all(item.conflict_hold for item in rows):
            return "undetermined"
        if not stored:
            return "record"
        by_key = {item["key"]: item for item in stored}
        exact = len(stored) == len(rows) and all(
            by_key.get(item.key)
            == {"key": item.key, "generation": item.generation, "mode": item.mode}
            for item in rows
        )
        return None if exact else "undetermined"

    def _hold_is_stored(self, held: tuple[Any, ...]) -> bool:
        """The hold rows are on the disk, not merely in what a read shows.

        Tokens without their hold stop the next start, so they come second.
        """

        return self.locks.confirm_written(
            lambda rows: all(item in rows for item in held)
        )

    def _finish_hold(
        self, declaration: dict[str, Any], step: str, lock_records: Any
    ) -> None:
        """Do the promotion the executor lost, from the stored rows.

        The clock guard runs inside the lock transaction: while any row still
        has a live lease nothing changes and a later pass tries again.
        """

        child_id = declaration["child_id"]
        own = sorted(
            (item for item in lock_records if item.task_id == child_id),
            key=lambda item: item.key.encode("utf-8"),
        )
        declared = set(declaration["selective_hold_keys"])
        held: tuple[Any, ...] = tuple(item for item in own if item.key in declared)
        if step == "promote":
            held = self.locks.promote_selective_conflict_hold(
                self._observed_lock_handle(own, PRODUCTION_LOCK_TIMING),
                retained_keys=tuple(declaration["selective_hold_keys"]),
                reason_code=UNRESOLVED_DISPATCH_HOLD_REASON,
                require_expired_non_hold=self.service.now,
            )
            if not held:
                return
        elif not self._hold_is_stored(held):
            return
        self.children.update_runtime(
            child_id,
            changes={
                "selective_hold_tokens": [
                    {
                        "key": item.key,
                        "generation": item.generation,
                        "mode": item.mode,
                    }
                    for item in held
                ],
                "selective_hold_promoted_at": self.service.now().isoformat(),
                "selective_hold_reason": UNRESOLVED_DISPATCH_HOLD_REASON,
            },
        )

    def _unsent_lock_step(
        self, declaration: dict[str, Any], record: Any, lock_records: Any
    ) -> str | None:
        """HAMCP-797: own rows of a never-sent child without a plan or task.

        ``release_unsent``: the child has ended and the rows are its own.
        ``undetermined``: rows without a record, which is no proof that
        nothing was sent, or rows the record cannot prove; never changed.
        None while the child is unfinished, without rows, and while its plan
        and task exist: then the cleanup of an ended task owns the rows.
        """

        if record is not None and (
            not record.terminal or record.dispatch_intent is not None
        ):
            return None
        own = [
            item for item in lock_records
            if item.task_id == declaration["child_id"]
        ]
        missing = self._proven_missing(declaration) if own else frozenset()
        if not missing:
            return None
        if record is None or any(item.conflict_hold for item in own):
            return "undetermined"
        if all(
            self._lock_record_matches_execution_authority(
                declaration, record, item
            )
            for item in own
        ) or (
            # Tokens never stored: today's rule needs the ended parent task.
            self._rows_unrecorded(record, own)
            and declaration["plan_contract_version"] in {1, 2, 3}
            and "task" not in missing
        ):
            return "release_unsent"
        return "undetermined"

    # --- HAMCP-777: changes set aside at the start -------------------------

    def prove_set_aside(self, survey: StartSurvey) -> tuple[MissingRecord, ...]:
        """Reserve the locks of every damaged change, before any pass runs.

        Raises when it is not proven which locks one of them can still need;
        then no governed change may run. Answers the changes of which a
        record is cleanly gone: the server opens with those as before.
        """

        rows = self.locks.records()
        missing = changes_with_a_missing_record(
            self._storage_root, survey, children=self.children, rows=rows
        )
        aside = prove_locks(
            survey,
            children=self.children,
            rows=rows,
            rebuild=self._rebuilt_locks,
            ends_after_send=self._ends_after_send,
        )
        publish_set_aside_locks(self._storage_root, aside)
        now = self.service.now()
        for child_id in () if aside is None else aside.steps:
            record = self.children.get(child_id)
            if record is None or not record.terminal:
                continue
            # No pass reads this change any more: only a file leads to what an
            # ended step is still owed.
            declaration = self.children.declaration(child_id)
            runtime = self.children.runtime(child_id)
            duties = self._terminal_duties(
                declaration, record, runtime, rows, now=now
            )
            if duties.open:
                self._write_terminal_obligation(
                    declaration, runtime, duties, reason="adopted", now=now
                )
        return missing

    def _rebuilt_locks(self, change: SetAsideChange) -> dict[str, str] | None:
        """The locks the readable plan asks for, if its steps name the same."""

        steps = change.declarations
        contract = steps[0]["plan_contract_version"]
        provider = steps[0]["provider_dependency_key"]
        if contract != 3 or provider == "home_assistant:core":
            identity = None
        else:
            identity = {
                "slug": provider.partition(":")[2],
                "evidence_hash": steps[0]["provider_identity_evidence_hash"],
            }
        plan = deepcopy(change.plan)
        try:
            preparation = self._prepare(
                plan,
                ExecutionTask.from_dict(change.manifest["public_task"]),
                steps[0]["approval_bundle_hash"],
                identity,
                readback_only=True,
            )
            try:
                preparation.send(None)
            except StopIteration as done:
                _prepared, requests, _sequence_hash = done.value
            else:
                preparation.close()
                requests = None
            if requests is not None and (
                self._complete_lock_hash(plan, tuple(requests))
                != steps[0]["complete_lock_request_hash"]
            ):
                return None
        except Exception:  # noqa: BLE001 - the rows or the declaration decide
            return None
        if requests is None:
            raise ExecutionTaskStorageError(
                "the locks of a plan cannot be rebuilt now")
        return {item.key: item.mode.value for item in requests}

    @staticmethod
    def _ends_after_send(declaration: dict[str, Any], record: Any) -> bool:
        """D137b: one of the five timed operations, and it was sent."""

        return (
            declaration["capability_id"] in _TIMED_HOLD_CAPABILITIES
            and record is not None
            and record.dispatch_intent is not None
        )

    def _whole_lock_set(
        self, declaration: dict[str, Any], record: Any, lock_records: Any
    ) -> bool:
        """The ordinary rows of a step are all it declared and all it recorded."""

        own = [
            item for item in lock_records
            if item.task_id == declaration["child_id"]
        ]

        return (
            bool(own)
            and len(own) == len(record.lock_tokens)
            and all(
                not item.conflict_hold
                and self._lock_record_matches_execution_authority(
                    declaration, record, item
                )
                for item in own
            )
            and stored_lock_hash(declaration["plan_contract_version"], own)
            == declaration["complete_lock_request_hash"]
        )

    def _decided_set_aside_rows(self, child_id: str, lock_records: Any) -> bool:
        """An ended, decided step of a timed operation still has all its rows."""

        record = self.children.get(child_id)
        if (
            record is None
            or not record.terminal
            or record.normalized_outcome == "manual_review_required"
        ):
            return False
        declaration = self.children.declaration(child_id)
        return declaration[
            "capability_id"
        ] in _TIMED_HOLD_CAPABILITIES and self._whole_lock_set(
            declaration, record, lock_records
        )

    def _timed_end(self, record: Any) -> datetime:
        """24 hours after the send, and never before the step's own times end."""

        return max(
            self._committed_at(record) + _TIMED_HOLD_PERIOD,
            parse_timestamp(
                record.dispatch_intent["evidence_deadline"],
                field_name="evidence_deadline",
            ),
            parse_timestamp(record.claim_expires_at, field_name="claim_expires_at"),
        )

    def _set_aside_duties(
        self,
        declaration: dict[str, Any],
        record: Any,
        lock_records: Any,
        duties: _TerminalDuties,
        *,
        now: datetime,
    ) -> _TerminalDuties:
        """Today's duties of a set-aside step, but no new hold before its time.

        A decided release goes on. A hold is made, recorded or released by
        time only for a sent step of the five timed operations, and only when
        24 hours since its send and both times of the step itself are over.
        """

        if (
            duties.lock_step
            not in {"promote", "record", "release_unsent", "timed_release"}
            or declaration["child_id"] not in self.locks.set_aside_locks().steps
        ):
            return duties
        if (
            duties.lock_step != "release_unsent"
            and self._ends_after_send(declaration, record)
            and (
                duties.lock_step in {"record", "timed_release"}
                or self._whole_lock_set(declaration, record, lock_records)
            )
        ):
            return _TerminalDuties(
                duties.audit, duties.lock_step, self._timed_end(record), "hold"
            )
        return _TerminalDuties(duties.audit, "undetermined", now, "undetermined")

    def _end_timed_set_aside_steps(
        self,
        *,
        now: datetime,
        stop: Callable[[], bool],
        progress: dict[str, Any],
    ) -> None:
        """D137b: a sent step of the five ends 24 hours after its send.

        Without a read or a send, and only while its rows are exactly the ones
        it recorded. Then the ordinary loop makes the hold and releases it.
        """

        aside = self.locks.set_aside_locks()
        proven = {owner[0] for owner in aside.proven_owners}
        for child_id, step in aside.steps.items():
            if not step.ends_after_send or child_id not in proven:
                continue
            if stop() or _obligation_limit_reached(progress):
                return
            record = self.children.get(child_id)
            if record.terminal or now < self._timed_end(record):
                continue
            declaration = self.children.declaration(child_id)
            if not self._whole_lock_set(declaration, record, self.locks.records()):
                continue
            self._settle_unread_child(declaration, record, now=now)
            progress["changed"] = True
            self._settle_terminal_obligation(
                self.children.terminal_obligation_name(child_id),
                now=now,
                progress=progress,
            )

    def _drop_ended_reservations(self) -> None:
        """A sent change of the five that ended and has no rows needs none."""

        aside = self.locks.set_aside_locks()
        waiting = {
            item.plan_id for item in aside.reservations
            if aside.steps[item.task_id].ends_after_send
        }
        if not waiting:
            return
        holders = {item.task_id for item in self.locks.records()}
        ended = {
            plan_id
            for plan_id in waiting
            if all(
                child_id not in holders and self.children.get(child_id).terminal
                for child_id, step in aside.steps.items()
                if step.plan_id == plan_id
            )
        }
        if ended:
            publish_set_aside_locks(
                self._storage_root,
                SetAsideLocks(
                    tuple(
                        item for item in aside.reservations
                        if item.plan_id not in ended
                    ),
                    aside.proven_owners,
                    aside.steps,
                ),
            )

    def _note_refusal(self, child_id: str | None, check: str, detail: str) -> None:
        if child_id is None:
            return
        self._refusal_details.pop(child_id, None)
        while len(self._refusal_details) >= MAX_REFUSAL_DETAILS:
            self._refusal_details.pop(next(iter(self._refusal_details)))
        self._refusal_details[child_id] = (check, detail)

    def _note_set_aside_refusal(self, child_id: str, blockers: Any) -> None:
        """Name the change in the way; first one that does not end by itself."""

        self._refusal_details.pop(child_id, None)
        if not blockers:
            return
        first = min(blockers, key=lambda item: item.ends_after_send)
        self._note_refusal(
            child_id,
            _LOCK_CHECK,
            _SET_ASIDE_REFUSAL.format(plan_id=first.plan_id)
            + (
                _ENDS_AFTER_SEND
                if first.ends_after_send
                else _RESTORE_WHOLE_BACKUP_STORED
            ),
        )

    def _refusal_reason(
        self, declaration: dict[str, Any], record: Any
    ) -> dict[str, Any] | None:
        """The reason of a refused step, with the damaged record it met."""

        reason = pre_dispatch_reasons.child_reason(declaration, record)
        check, detail = self._refusal_details.pop(
            declaration["child_id"], (None, None)
        )
        if reason is None or reason["check"] != check:
            return reason
        return {**reason, "detail": detail}

    def _terminal_duties(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
        *,
        now: datetime,
    ) -> _TerminalDuties:
        """HAMCP-777: the duties as today, except those of a set-aside step."""

        return self._set_aside_duties(
            declaration,
            record,
            lock_records,
            self._ordinary_terminal_duties(
                declaration, record, runtime, lock_records, now=now
            ),
            now=now,
        )

    def _ordinary_terminal_duties(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
        *,
        now: datetime,
    ) -> _TerminalDuties:
        """HAMCP-789/797: what is still owed for one finished child.

        Always read from the child record, the audit cursor and the lock rows,
        never from an obligation file. ``lock_records`` is None when the lock
        store could not be read: then the lock duty stays open, undetermined.
        A child without a record can owe only an answer about its lock rows.
        """

        audit = record is not None and self.service.audit is not None and int(
            runtime["audited_event_count"]
        ) < len(record.events)
        if lock_records is None:
            return _TerminalDuties(audit, "undetermined", now, "undetermined")
        step = self._unsent_lock_step(declaration, record, lock_records)
        if step == "release_unsent":
            # A lease that was renewed is waited for.
            return _TerminalDuties(
                audit,
                step,
                max(
                    now,
                    *(
                        parse_timestamp(
                            item.lease_expires_at, field_name="lease_expires_at"
                        )
                        for item in lock_records
                        if item.task_id == declaration["child_id"]
                    ),
                ),
                "release",
            )
        if step is not None or record is None:
            return _TerminalDuties(audit, step, now, "undetermined")
        authority = runtime["hold_release_authority"]
        if authority is not None:
            # A release is decided. The lock goes first, then its audit event.
            if self._release_rows_differ(
                declaration, record, authority["tokens"], lock_records
            ):
                return _TerminalDuties(audit, "undetermined", now, "undetermined")
            if self._authorized_rows(authority, lock_records):
                return _TerminalDuties(audit, "finish_release", now, "release")
            if self.service.audit is None:
                return _TerminalDuties(False, "conclude_release", now, "release")
            return _TerminalDuties(True, None, None, "release")
        step = self._unfinished_hold(declaration, record, runtime, lock_records)
        if (
            step is None
            and declaration["capability_id"] in _TIMED_HOLD_CAPABILITIES
            and runtime["selective_hold_tokens"]
            and self._finished_unresolved(record, runtime)
            and runtime["reconciliation_result"] != TERMINAL_PARENT_CLEANUP_PENDING
        ):
            return _TerminalDuties(
                audit,
                "timed_release",
                self._committed_at(record) + _TIMED_HOLD_PERIOD,
                "hold",
            )
        if step is None:
            return _TerminalDuties(audit, None, None, "release")
        return _TerminalDuties(
            audit, step, now, "undetermined" if step == "undetermined" else "hold"
        )

    def _write_terminal_obligation(
        self,
        declaration: dict[str, Any],
        runtime: dict[str, Any],
        duties: _TerminalDuties,
        *,
        reason: str,
        now: datetime,
        entries: dict[str, dict[str, Any]] | None = None,
    ) -> str:
        """Store one file. ``entries`` are the retry times of failed duties."""

        due = {
            "audit": now if duties.audit else None,
            "lock": duties.lock_due if duties.lock_step is not None else None,
        }
        written = {}
        for duty, moment in due.items():
            entry = (entries or {}).get(duty)
            if moment is None:
                entry = {"attempts": 0, "next_eligible_at": None}
            elif entry is None or entry["next_eligible_at"] is None:
                entry = {"attempts": 0, "next_eligible_at": moment.isoformat()}
            written[duty] = entry
        tokens = {item["key"]: item for item in runtime["selective_hold_tokens"]}
        return self.children.write_terminal_obligation({
            "model": TERMINAL_OBLIGATION_MODEL,
            "schema_version": TERMINAL_OBLIGATION_SCHEMA_VERSION,
            "child_id": declaration["child_id"],
            "plan_hash": declaration["plan_hash"],
            "prepared_operation_hash": declaration["prepared_operation_hash"],
            "reason": reason,
            "disposition": duties.disposition,
            "locks": [
                dict(tokens.get(key) or {"key": key, "generation": None, "mode": None})
                for key in declaration["selective_hold_keys"][:16]
            ],
            **written,
        })

    def _remember_undelivered_tails(
        self, declarations: Any, records: Any
    ) -> None:
        """Before a parent ends: a file for each child with events still owed.

        Afterwards no pass reads this parent for them. Finished work whose
        events are all delivered, the ordinary case, writes nothing.
        """

        if self.service.audit is None:
            return
        for declaration, record in zip(declarations, records, strict=True):
            if record is None or not record.terminal:
                continue
            runtime = self.children.runtime(declaration["child_id"])
            if int(runtime["audited_event_count"]) >= len(record.events):
                continue
            now = self.service.now()
            try:
                lock_records = self.locks.records()
            except LockStorageError:
                lock_records = None
            self._write_terminal_obligation(
                declaration,
                runtime,
                self._terminal_duties(
                    declaration, record, runtime, lock_records, now=now
                ),
                reason="parent_ending",
                now=now,
            )

    def _adopt_terminal_obligation(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        lock_records: Any,
        *,
        names: set[str],
        now: datetime,
    ) -> _TerminalDuties | None:
        """The open duties of a finished child that has no file yet, or None.

        Decided from names and stored state alone; no obligation file is
        opened, so a spoiled one is left to the rotating scan.
        """

        if (
            record is not None and not record.terminal
        ) or self.children.terminal_obligation_name(
            declaration["child_id"]
        ) in names:
            return None
        duties = self._terminal_duties(
            declaration, record, runtime, lock_records, now=now
        )
        return duties if duties.open else None

    @staticmethod
    def _duty_time(
        entry: dict[str, Any] | None, due: datetime, *, now: datetime
    ) -> datetime:
        """When a duty may run: its own time, or the retry time after a failure.

        A retry time further away than the longest wait was written under
        another clock and is not used.
        """

        if (
            entry is None
            or entry["next_eligible_at"] is None
            or entry["attempts"] == 0
        ):
            return due
        retry = parse_timestamp(
            entry["next_eligible_at"], field_name="next_eligible_at"
        )
        if retry > now + timedelta(seconds=TERMINAL_OBLIGATION_RETRY_LIMIT_SECONDS):
            return due
        return max(due, retry)

    @staticmethod
    def _failed_duty(entry: dict[str, Any] | None, *, now: datetime) -> dict[str, Any]:
        attempts = min(
            (0 if entry is None else entry["attempts"]) + 1,
            TERMINAL_OBLIGATION_MAX_ATTEMPTS,
        )
        wait = min(
            TERMINAL_OBLIGATION_RETRY_SECONDS * 2 ** min(attempts - 1, 16),
            TERMINAL_OBLIGATION_RETRY_LIMIT_SECONDS,
        )
        return {
            "attempts": attempts,
            "next_eligible_at": (now + timedelta(seconds=wait)).isoformat(),
        }

    def plans_still_needed(
        self, files: dict[str, tuple[Any, ...] | None]
    ) -> frozenset[str] | None:
        """HAMCP-878: those of these aged plans that something still names.

        A lock row, an owed entry, an unfinished step or a hold names its plan.
        A step is asked for its plan itself: its task's record may be missing,
        and a stored step may be in no list of steps. None when one of these
        lists cannot be read: then nothing is proven.

        ``files`` holds what ``files_of_plan`` answered for each of the plans.
        A plan is judged by the task read here only when that is the one task
        file there: "no task" from a listing that failed is not "no task".
        """

        plan_ids, tasks = frozenset(files), self.service.task_repository
        try:
            aside = tasks.quarantined_plan_prefixes()
            if aside is None:
                return None
            rows = self.locks.records()
            needed = {row.plan_id for row in rows} | aside
            for name in self.children.terminal_obligation_names():
                declaration = self.children.terminal_obligation_child(name)
                if declaration is None:
                    return None
                needed.add(declaration["plan_id"])
            for plan_id in plan_ids - needed:
                try:
                    task = tasks.get_for_plan(plan_id)
                except ExecutionTaskStorageError:
                    # Its own task is set aside or unreadable: no proof.
                    needed.add(plan_id)
                    continue
                seen = [] if task is None else [f"{plan_id}.{task.task_id}.json"]
                if (
                    files[plan_id] is None
                    or [path.name for path, _ in files[plan_id]] != seen
                    or task is not None and task.state not in TERMINAL_TASK_STATES
                ):
                    needed.add(plan_id)
            declared = self.children.all_declarations(strict=True)
            for declaration in (
                *declared, *self.children.undeclared_children(declared)
            ):
                plan_id = declaration["plan_id"]
                if (
                    plan_id in plan_ids
                    and plan_id not in needed
                    and self._child_still_needs_plan(declaration, rows)
                ):
                    needed.add(plan_id)
        except (ExecutionStorageError, LockStorageError):
            return None
        return frozenset(needed & plan_ids)

    def _child_still_needs_plan(self, declaration: dict[str, Any], rows: Any) -> bool:
        child_id = declaration["child_id"]
        if any(row.task_id == child_id for row in rows):
            # Whatever plan the row names. What else is owed for such a row
            # hangs on reads of the plan and the task, and those can fail.
            return True
        record, runtime = self.children.record_and_runtime(child_id)
        now = self.service.now()
        return bool(
            (record is not None and not record.terminal)
            or runtime["selective_hold_tokens"]
            or runtime["hold_release_authority"] is not None
            or self._terminal_duties(
                declaration, record, runtime, rows, now=now
            ).open
            # Whatever the inventory still counts for a finished step.
            or record is not None and self._finished_child_duties(
                declaration, record, runtime, [], rows, now=now,
            )
        )

    def _run_terminal_lock_step(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        duties: _TerminalDuties,
        lock_records: Any,
    ) -> None:
        step = duties.lock_step
        if step in {"promote", "record"}:
            self._finish_hold(declaration, step, lock_records)
        elif step == "release_unsent":
            self._release_orphaned_child_locks(declaration, record)
        elif step == "timed_release":
            self._release_timed_hold(declaration, record, runtime)
        elif step == "finish_release":
            self._release_decided_hold(
                declaration, record, runtime["hold_release_authority"]
            )
        elif step == "conclude_release":
            self._conclude_hold_release(declaration, record)

    def _settle_terminal_obligation(
        self, name: str, *, now: datetime, progress: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Read one file, reload the truth, run what is due. No provider call.

        One synchronous step: nothing else of this process runs between the
        checks and the writes. Every part of it is safe to repeat. What it
        did is added to ``progress`` of the sweep, also when it fails.
        """

        result = _obligation_progress() if progress is None else progress
        result["read"].add(name)
        spoiled = False
        try:
            value = self.children.terminal_obligation(name)
        except ExecutionRecordCorrupt:
            value, spoiled = None, True
        if value is None and not spoiled:
            return result
        declaration = self.children.terminal_obligation_child(name)
        if declaration is None:
            # No child has this name. The file stays and the inventory counts it.
            return result
        child_id = declaration["child_id"]

        def reload() -> tuple[Any, dict[str, Any], Any, _TerminalDuties | None]:
            record = self.children.get(child_id)
            runtime = self.children.runtime(child_id)
            try:
                lock_records = self.locks.records()
            except LockStorageError:
                lock_records = None
            duties = (
                None
                if record is not None and not record.terminal
                else self._terminal_duties(
                    declaration, record, runtime, lock_records, now=now
                )
            )
            return record, runtime, lock_records, duties

        record, runtime, lock_records, duties = reload()
        if duties is None and not spoiled:
            # Written just before the child settles; the scan above ends it.
            return result
        if duties is None or not duties.open:
            result["changed"] = True
            self.children.remove_terminal_obligation(name)
            return result
        if spoiled:
            # Treated like a lost file: written again from the record.
            result["changed"] = True
            self._write_terminal_obligation(
                declaration, runtime, duties, reason="adopted", now=now
            )
            return result
        entries: dict[str, dict[str, Any]] = {
            duty: value[duty] for duty in ("audit", "lock")
        }
        audit_due = duties.audit and self._duty_time(
            entries["audit"], now, now=now
        ) <= now
        lock_due = duties.lock_step is not None and self._duty_time(
            entries["lock"], duties.lock_due, now=now
        ) <= now
        if not audit_due and not lock_due:
            return result
        result["acted"] += 1
        result["changed"] = True
        if lock_due:
            failed = False
            # Hold, release and conclusion are at most four steps in a row.
            for _attempt in range(4):
                step = duties.lock_step
                try:
                    self._run_terminal_lock_step(
                        declaration, record, runtime, duties, lock_records
                    )
                except DurableLockError as exc:
                    self._sweep_failures += 1
                    failed = True
                    if step in {"timed_release", "finish_release"}:
                        # A decided release that cannot be done is reported.
                        result["error"] = result["error"] or exc
                except Exception:  # noqa: BLE001 - counted, retried
                    self._sweep_failures += 1
                    failed = True
                record, runtime, lock_records, duties = reload()
                failed = failed or duties.lock_step == step
                if failed or duties.lock_step is None or duties.lock_due > now:
                    break
            entries["lock"] = (
                self._failed_duty(entries["lock"], now=now)
                if failed
                else {"attempts": 0, "next_eligible_at": None}
            )
            # A lock released just now has its audit event owed from now on.
            audit_due = duties.audit and self._duty_time(
                entries["audit"], now, now=now
            ) <= now
        if audit_due:
            try:
                if self._audit_record_events(declaration, record):
                    self._conclude_hold_release(declaration, record)
            except Exception:  # noqa: BLE001 - counted, retried
                self._sweep_failures += 1
            record, runtime, lock_records, duties = reload()
            if duties.audit:
                entries["audit"] = self._failed_duty(entries["audit"], now=now)
        if duties.open:
            self._write_terminal_obligation(
                declaration,
                runtime,
                duties,
                reason=value["reason"],
                now=now,
                entries=entries,
            )
        else:
            self.children.remove_terminal_obligation(name)
        return result

    async def _drain_terminal_obligations(
        self,
        names: set[str],
        *,
        now: datetime,
        stop: Callable[[], bool],
        progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A rotating scan over the obligation files, bounded per sweep.

        It starts after the last file the previous sweep read. A file that
        waits costs one read, not one of the few actions; one that fails or
        cannot be read never keeps a later one from its turn. The files this
        sweep has settled already are in ``progress`` and count.
        """

        progress = _obligation_progress() if progress is None else progress
        self._end_timed_set_aside_steps(now=now, stop=stop, progress=progress)
        cursor = self.children.terminal_obligation_cursor() if names else None
        ordered = sorted(set(names) - progress["read"])
        if cursor is not None:
            split = bisect.bisect_right(ordered, cursor)
            ordered = ordered[split:] + ordered[:split]
        last = None
        for name in ordered:
            # The first file is read even when the sweep's time is used up.
            if _obligation_limit_reached(progress) or (last is not None and stop()):
                break
            await yield_to_due_work()
            last = name
            try:
                self._settle_terminal_obligation(name, now=now, progress=progress)
            except (ExecutionStorageError, GovernanceError):
                continue
        self._drop_ended_reservations()
        return {
            "acted": progress["acted"],
            "changed": progress["changed"],
            "next_name": None if last == cursor else last,
            "error": progress["error"],
        }

    @staticmethod
    def _token_rows(tokens: list[dict[str, Any]], lock_records: Any) -> list[Any]:
        """The rows with the key and the generation of one of these tokens."""

        named = {(token["key"], token["generation"]) for token in tokens}
        return [item for item in lock_records if (item.key, item.generation) in named]

    def _release_rows_differ(
        self,
        declaration: dict[str, Any],
        record: Any,
        tokens: list[dict[str, Any]],
        lock_records: Any,
    ) -> bool:
        """HAMCP-797: a row these tokens name is not this child's exact hold.

        The child record decides, never the row itself: owner, task, plan,
        attempt, operation and mode, and the row is still a hold. Nothing is
        released, concluded or audited for such a child.
        """

        modes = {(item["key"], item["generation"]): item["mode"] for item in tokens}
        return any(
            not item.conflict_hold
            or item.mode != modes[item.key, item.generation]
            or not self._lock_record_matches_execution_authority(
                declaration, record, item
            )
            for item in self._token_rows(tokens, lock_records)
        )

    def _hold_owner(
        self, declaration: dict[str, Any], record: Any, tokens: list[dict[str, Any]]
    ) -> LockOwner:
        """The owner from the child record, once every row is its exact hold.

        The one check before a release, for a sweep, a start and an
        administrator alike. No await between this check and the release.
        """

        lock_records = self.locks.records()
        rows = self._token_rows(tokens, lock_records)
        if len(rows) != len(tokens) or self._release_rows_differ(
            declaration, record, tokens, lock_records
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        return self._exact_lock_owner(declaration, record, rows)

    @staticmethod
    def _committed_at(record: Any) -> datetime:
        return parse_timestamp(
            record.dispatch_intent["committed_at"], field_name="committed_at"
        )

    @staticmethod
    def _authorized_rows(
        authority: dict[str, Any], lock_records: Any
    ) -> list[dict[str, Any]]:
        """The tokens of a decided release whose lock rows still exist.

        A row that is no longer a hold exists as well: it is not proof that
        the release happened.
        """

        present = {(item.key, item.generation) for item in lock_records}
        return [
            token for token in authority["tokens"]
            if (token["key"], token["generation"]) in present
        ]

    def _release_decided_hold(
        self, declaration: dict[str, Any], record: Any, authority: dict[str, Any]
    ) -> None:
        """Release exactly the rows a stored authority names. Safe to repeat."""

        tokens = authority["tokens"]
        if not self._authorized_rows(authority, self.locks.records()):
            return
        self.locks.release_conflict_hold(
            owner=self._hold_owner(declaration, record, tokens),
            tokens=tuple(
                LockToken(item["key"], item["generation"], item["mode"])
                for item in tokens
            ),
            reason_code=authority["reason_code"],
        )

    def _release_timed_hold(
        self, declaration: dict[str, Any], record: Any, runtime: dict[str, Any]
    ) -> None:
        """HAMCP-797 (J1): the 24 hours after the send are over.

        The outcome stays manual review: nothing is read, sent or marked
        verified. The caller found every row to match the stored tokens and
        this child's exact authority; the same is checked again before the
        authority is written, because a release that is decided is reported
        until it is done. No await between the checks, the authority and the
        release.
        """

        tokens = runtime["selective_hold_tokens"]
        self._hold_owner(declaration, record, tokens)
        authority = {
            "authority_hash": stable_hash({
                "policy": _TIMED_HOLD_RELEASE_REASON,
                "child_id": declaration["child_id"],
                "committed_at": record.dispatch_intent["committed_at"],
            }),
            "authorized_at": self.service.now().isoformat(),
            "reason_code": _TIMED_HOLD_RELEASE_REASON,
            "evidence_hash": stable_hash(record.evidence or {}),
            "tokens": tokens,
        }
        self.children.update_runtime(
            declaration["child_id"],
            changes={"hold_release_authority": authority},
            expected=runtime,
        )
        self._release_decided_hold(declaration, record, authority)

    def _hold_release_entry(
        self, declaration: dict[str, Any], record: Any, authority: dict[str, Any]
    ) -> dict[str, Any]:
        """The one release event, built from the authority and the record only.

        A repeat after a crash therefore has the same identity and content.
        """

        intent = record.dispatch_intent
        entry = self._f3_audit_entry(
            {
                "event_type": _HOLD_RELEASE_EVENT,
                "task_id": declaration["child_id"],
                "audit_event_id": stable_hash({
                    "event": _HOLD_RELEASE_EVENT,
                    "child_id": declaration["child_id"],
                    "authority": authority,
                }),
                "phase": record.state,
                "reason_code": authority["reason_code"],
                "dispatch_count": record.dispatch_count,
                "observation_count": record.observation_attempts,
                "verification_count": record.verification_attempts,
            },
            declaration=declaration,
        )
        return {
            **entry,
            "authority_hash": authority["authority_hash"],
            "authorized_at": authority["authorized_at"],
            "committed_at": None if intent is None else intent["committed_at"],
        }

    def _conclude_hold_release(
        self, declaration: dict[str, Any], record: Any
    ) -> bool:
        """Deliver the release event, then clear tokens and authority together.

        Until the audit log has accepted the event the authority stays: it is
        the durable note that the event is owed. The event follows a lock
        write that succeeded while the rows were gone; rows that are merely
        absent can come back after a power loss.
        """

        child_id = declaration["child_id"]
        authority = self.children.runtime(child_id)["hold_release_authority"]
        if authority is None:
            return True
        if not self.locks.confirm_written(
            lambda rows: not self._authorized_rows(authority, rows)
        ):
            return False
        audit = self.service.audit
        if audit is not None and audit.write_batch(
            [self._hold_release_entry(declaration, record, authority)]
        ) != 1:
            return False
        self.children.update_runtime(
            child_id,
            changes={
                "selective_hold_tokens": [],
                "hold_release_authority": None,
                "last_reconciliation_at": self.service.now().isoformat(),
                "reconciliation_result": "hold_release_finalized",
            },
        )
        return True

    def _note_owed_release(self, declaration: dict[str, Any], record: Any) -> None:
        """HAMCP-892: count the owed release event now, not at the next pass.

        The stored authority already keeps the event, so a failure here loses
        nothing: the next sweep finds it as before.
        """

        now = self.service.now()
        try:
            runtime = self.children.runtime(declaration["child_id"])
            duties = self._terminal_duties(
                declaration, record, runtime, self.locks.records(), now=now
            )
            if duties.open:
                self._write_terminal_obligation(
                    declaration, runtime, duties, reason="adopted", now=now
                )
        except (ExecutionStorageError, LockStorageError):
            self._sweep_failures += 1

    def _finish_pending_hold_releases(self) -> None:
        """Release the lock of a decided release, without provider access.

        A start never needs the audit log: the authority stays, and the next
        sweep delivers the release event and clears it. The start refuses
        holds that are partly gone and holds of more than one owner. Other
        rows that differ from the child's record are left alone and do not
        fail it here; health and the inventory count them.
        """

        for declaration in self.children.all_declarations():
            runtime = self.children.runtime(declaration["child_id"])
            authority = runtime["hold_release_authority"]
            if authority is None:
                continue
            record = self.children.get(declaration["child_id"])
            if record is None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            tokens, lock_records = authority["tokens"], self.locks.records()
            # Only holds count here: a row that is no hold any more is a
            # difference, not a half-done release.
            holds = [
                item
                for item in self._token_rows(tokens, lock_records)
                if item.conflict_hold
            ]
            if holds and len(holds) != len(tokens):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            if len({item.owner_id for item in holds}) > 1:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            if self._release_rows_differ(
                declaration, record, tokens, lock_records
            ):
                continue
            self._release_decided_hold(declaration, record, authority)

    def _f3_audit_entry(
        self,
        event: dict[str, object],
        *,
        declaration: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Project one bounded core or lock event into an audit entry."""

        child_id = event.get("task_id")
        if not isinstance(child_id, str):
            return None
        if declaration is None:
            try:
                declaration = self.children.declaration(child_id)
            except Exception:
                return None
        event_type = str(event.get("event_type", "f3_event"))[:64]
        cleanup_codes: list[str] = []
        if event_type == "lock_failure_cleanup":
            raw_codes = event.get("diagnostic_codes")
            if isinstance(raw_codes, (list, tuple)):
                cleanup_codes = [code for code in raw_codes[:4]
                                 if isinstance(code, str) and code in {
                                     "lock_storage_failure", "lock_cleanup_not_acquired",
                                     "lock_cleanup_completed", "lock_cleanup_failed",
                                     "lock_terminalization_failed",
                                 }]
        return {
            "event": f"f3_{event_type}",
            **(
                {"audit_event_id": event["audit_event_id"]}
                if isinstance(event.get("audit_event_id"), str)
                else {}
            ),
            "request_id": declaration["request_id"],
            "access": "write",
            "operation_class": "f3_execution_lifecycle",
            "task_id": declaration["public_task_id"],
            "child_execution_id": child_id,
            "plan_id": declaration["plan_id"],
            "operation_id": declaration["operation_id"],
            "attempt_id": declaration["attempt_id"],
            "capability_identity": declaration["capability_id"],
            "target_type": declaration["target_type"],
            "target_id": declaration["target_id"],
            "outcome": event_type,
            "dispatch_possible": event_type in {
                "execution_started",
                "locks_acquired",
                "preflight_completed",
                "lock_renewed",
            },
            "evidence_references": {
                key: value
                for key, value in event.items()
                if key in {
                    "lock_key", "generation", "reason_code", "phase",
                    "dispatch_count", "observation_count", "verification_count",
                }
            },
            **({"diagnostic_codes": cleanup_codes} if cleanup_codes else {}),
            **(
                {SETTER_CALL_NOT_SENT: True, "dispatch_performed": False}
                if event.get(SETTER_CALL_NOT_SENT) is True
                else {}
            ),
            **{
                key: event[key]
                for key in _CHILD_AUDIT_FACT_KEYS
                if key in event
            },
            "result_status": "error" if event_type == "lock_failure_cleanup" else "success",
            "fallback_occurred": False,
            "fallback": "none",
        }

    def _configuration_delete_admitted(self) -> bool:
        """Whether a signed registry admits the HAMCP-155 delete profile."""

        core = self.core_runtime
        if core is None:
            return False
        try:
            status = core.route_status((CONFIGURATION_DELETE_PROFILE,))
        except Exception:
            return False
        return isinstance(status, dict) and status.get("available") is True

    def _created_object_binding(self, operation: Any) -> dict[str, Any] | None:
        """HAMCP-298: the plan-bound ownership marker of a delete child.

        ``None`` for an ordinary HAMCP-155 delete.  Raises when the stored
        plan, its operation or its risk evidence no longer matches the
        prepared operation, or when the marker's provenance does not verify
        against the stored source plan and creation-identity record, so the
        preflight refuses with zero writes.
        """

        plan = self.service._load(operation.plan_id)
        source = next(
            item
            for item in plan.operations
            if item.operation_id == operation.operation_id
        )
        if _risk_evidence_hash(source.risk) != operation.risk_evidence_hash:
            raise ValueError("created object binding drifted")
        found = created_object_rollback.markers(source)
        if not found:
            return None
        if len(found) != 1 or not created_object_rollback.valid_marker(
            found[0], source
        ):
            raise ValueError("created object binding invalid")
        if not self._created_object_provenance_verifies(found[0], source):
            raise ValueError("created object binding unverified")
        return dict(found[0])

    def _created_object_provenance_verifies(
        self, marker: dict[str, Any], operation: Any
    ) -> bool:
        """HAMCP-298 §3.5: the marker names a verified create of this object.

        Local facts only, no Home Assistant I/O: the stored source plan still
        hashes to the marker's source hash, the named source child is a
        rollback-eligible create of this exact type and target, and its
        stored creation identity carries the marker's captured values.  A
        self-consistent marker that names anything else is not an ownership
        claim this executor accepts.
        """

        try:
            source_plan = self.service.repository.get(marker["source_plan_id"])
            if (
                source_plan is None
                or self.service.plan_hash(source_plan) != marker["source_plan_hash"]
                or not _created_object_rollback_plan(source_plan)
            ):
                return False
            task = self.service.task_repository.get_for_plan(source_plan.plan_id)
            candidates, _excluded = self._created_object_candidates(
                source_plan, task
            )
        except Exception:
            return False
        for created, child_id, identity, _resulting in candidates:
            if created.operation_id != marker["source_operation_id"]:
                continue
            return bool(
                identity is not None
                and created.action == "create"
                and child_id == marker["source_child_id"]
                and identity["resource_type"] == _delete_child_type(operation)
                and identity["resource_target"] == operation.target_id
                and identity["capture_fingerprint"] == marker["capture_fingerprint"]
                and identity["created_fingerprint"] == marker["created_fingerprint"]
                and identity["registry_entry_id"] == marker["registry_entry_id"]
                and identity["registry_created_at"] == marker["registry_created_at"]
                and identity["registry_modified_at"]
                == marker["captured_modified_at"]
                and identity["entity_id"] == marker["captured_entity_id"]
            )
        return False

    def _created_delete_admitted(self, resource_type: str) -> bool:
        """Whether a signed registry admits this created type's delete profile."""

        profile = created_object_delete_contract.PROFILES.get(resource_type)
        return profile is not None and self._core_admits_profile(profile)

    def _scene_create_admitted(self) -> bool:
        """Whether a signed registry admits the HAMCP-329 scene create profile."""

        return self._core_admits_profile(scene_configuration_contract.CREATE_PROFILE)

    def _helper_options_admitted(self) -> bool:
        """Whether a signed registry admits the HAMCP-232 options profile."""

        core = self.core_runtime
        if core is None:
            return False
        try:
            status = core.route_status((helper_options_contract.PROFILE,))
        except Exception:
            return False
        return isinstance(status, dict) and status.get("available") is True

    async def _retry_helper_options_flows(self, stop: Callable[[], bool]) -> None:
        """HAMCP-232 H2-R1: retry each recorded options-flow abort not yet confirmed.

        Inert unless a recorded flow awaits its abort and a signed registry
        admits the options profile: then no Home Assistant call and no write.
        Each abort is the reviewed DELETE of a flow this gateway opened, by
        its recorded id, in an exact-target Core authority window.  Never
        raises into the sweep.
        """

        ledger, gateway = self.helper_options_flows, self.helper_options_gateway
        if ledger is None or gateway is None:
            return
        try:
            if not ledger.retry_candidates() or not self._helper_options_admitted():
                return
            core = self.core_runtime

            def lease(entry_id: str) -> _rollback_planning_lease:
                return _rollback_planning_lease(
                    core,
                    (helper_options_contract.PROFILE,),
                    target={
                        "target_type": helper_options_contract.RESOURCE_TYPE,
                        "target_id": entry_id,
                    },
                )

            self._helper_options_flow_sweep = await gateway.retry_unconfirmed_aborts(
                lease, stop=stop
            )
        except Exception:  # noqa: BLE001 - reported by the ledger's health
            return

    def _helper_options_flow_health(self) -> dict[str, Any]:
        ledger = self.helper_options_flows
        if ledger is None:
            return {"status": "not_composed"}
        summary = ledger.health_summary()
        summary["last_sweep"] = (
            None if self._helper_options_flow_sweep is None
            else dict(self._helper_options_flow_sweep)
        )
        return summary

    def _emit_lock_cleanup_audit_event(self, event: dict[str, object]) -> bool:
        # This sole repository callback is emitted after its transaction exits.
        # Other repository events keep the existing durable replay path.
        if event.get("event_type") != "lock_failure_cleanup":
            return False
        return self._emit_f3_audit_event(event)

    def _emit_f3_audit_event(self, event: dict[str, object]) -> bool:
        """Project a bounded core or lock event into the existing audit sink."""

        safe = self._f3_audit_entry(event)
        audit = self.service.audit
        return safe is not None and audit is not None and audit.write(safe)

    def _flush_child_audit(self, child_id: str) -> bool:
        """HAMCP-789: deliver what this child still owes the audit log."""

        return self._audit_record_events(
            self.children.declaration(child_id), self.children.get(child_id)
        )

    def _audit_record_events(
        self, declaration: dict[str, Any], record: Any | None
    ) -> bool:
        if record is None:
            return True
        runtime = self.children.runtime(declaration["child_id"])
        start = int(runtime["audited_event_count"])
        if start > len(record.events):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        audit = self.service.audit
        if audit is None:
            return True
        pending: list[dict[str, Any]] = []
        # HAMCP-181 S13: one pure projection of this record (no I/O).
        facts = child_facts(
            record,
            capability=declaration["capability_id"],
            child_id=declaration["child_id"],
        )
        for item in record.events[start:]:
            diagnostics = tuple(item.get("diagnostic_codes") or ())
            audit_event_id = _persisted_audit_event_id(
                declaration["child_id"], item
            )
            not_sent = (
                item.get("event_type") == "dispatch_result_recorded"
                and _setter_call_not_sent_recorded(declaration, record)
            )
            safe = self._f3_audit_entry(
                {
                    "event_type": item["event_type"],
                    "task_id": declaration["child_id"],
                    "audit_event_id": audit_event_id,
                    "phase": record.state,
                    **(
                        {"reason_code": SETTER_CALL_NOT_SENT,
                         SETTER_CALL_NOT_SENT: True}
                        if not_sent
                        else {"reason_code": diagnostics[0]}
                        if diagnostics
                        else {}
                    ),
                    "dispatch_count": record.dispatch_count,
                    "observation_count": record.observation_attempts,
                    "verification_count": record.verification_attempts,
                    **_child_audit_facts(item.get("event_type"), facts),
                },
                declaration=declaration,
            )
            if safe is None:
                break
            pending.append(safe)
        completed = start + audit.write_batch(pending)
        if start != completed and not self.children.advance_audit_cursor(
            declaration["child_id"], record.events, completed
        ):
            # HAMCP-789: the stored history changed meanwhile. These events
            # stay owed and are sent again: a duplicate, never a loss.
            return False
        return completed == len(record.events)

    @staticmethod
    def is_covered_plan(plan: Any) -> bool:
        return (
            plan.contract_version in {1, 2}
            and plan.operation in {
                ChangeOperation.CREATE_AUTOMATION,
                ChangeOperation.UPDATE_AUTOMATION,
                ChangeOperation.CONFIGURATION_PLAN,
            }
        ) or (
            plan.contract_version == 3
            and plan.operation in {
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
                ChangeOperation.SET_INPUT_SELECT_OPTION,
                ChangeOperation.UPDATE_DASHBOARD,
            }
        )

    def should_route(self, plan: Any) -> bool:
        if not self.is_covered_plan(plan):
            return False
        existing = self.service.task_repository.get_for_plan(plan.plan_id)
        if existing is None:
            return True
        return existing.legacy_projection.get("execution_authority") == F3_EXECUTION_AUTHORITY

    def handle_legacy_apply(self, plan: Any, expected_plan_hash: str) -> dict[str, Any]:
        """Refuse new dispatch through a pre-Beta-20 execution authority."""

        task = self.service.task_repository.get_for_plan(plan.plan_id)
        if task is None or task.plan_hash != self.service.plan_hash(plan):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        if not expected_plan_hash or expected_plan_hash != task.plan_hash:
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        if task.state in TERMINAL_TASK_STATES:
            return self.service._terminal_task_apply_result(task, plan)
        self.service._record_task_event(
            task, "duplicate_apply_prevented", changes={}
        )
        facts = legacy_dispatch_facts(task)
        raise GovernanceError(
            ErrorCode.DUPLICATE_APPLY_ATTEMPT,
            message=self.service.duplicate_apply_message(facts),
            details={
                "task_id": task.task_id,
                "task_state": task.state.value,
                "execution_authority": "legacy_pre_beta20",
                **facts.public_fields(),
                "required_action": (
                    "read_only_legacy_reconciliation"
                    if task.dispatched_at
                    else "create_new_plan"
                ),
            },
        )

    @staticmethod
    def _dashboard_provider_identity(plan: Any) -> dict[str, str]:
        operational = getattr(plan, "operational", None)
        baseline = getattr(operational, "baseline", None)
        if not isinstance(baseline, dict):
            raise GovernanceError(ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        value = baseline.get("dashboard_operational_identity")
        if not isinstance(value, dict):
            raise GovernanceError(ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        # HAMCP-641: such a plan can never reach the native save.
        _refuse_ha_mcp_plan(plan)
        try:
            identity = operational_identity_from_mapping(value)
        except ValueError:
            raise GovernanceError(
                ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE,
                details={"reason": "dashboard_provider_identity_invalid"},
            ) from None
        return {
            "slug": identity.authority.provider_slug,
            "evidence_hash": identity.evidence_hash,
        }

    @staticmethod
    def _approved_copy(plan: Any) -> Any:
        value = deepcopy(plan)
        value.status = PlanStatus.APPROVED
        value.approval.state = ApprovalState.APPROVED
        value.approval.bundle_state = "fully_approved"
        if value.approval.elevated_risk_acknowledgement is not None:
            value.approval.elevated_risk_acknowledgement.state = ApprovalState.APPROVED
        return value

    def _historical_approval_witnesses(self, plan, task, declarations):
        """Check consumed history against its original grant without renewing it."""
        approval_hash = _approval_bundle_hash(self._approved_copy(plan))
        sequence_hash = task.legacy_projection.get("sequence_hash")
        if (plan.apply_request_id != task.execution_request_id
                or task.approval_reference != self.service._task_approval_reference(plan)
                or sequence_hash != self.children.manifest_for_task(task.task_id)["sequence_hash"]):
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        expected = {
            "plan_hash": task.plan_hash,
            "policy_decision_hash": plan.approval.policy_decision_hash,
            "approval_bundle_hash": approval_hash,
            "public_task_id": task.task_id,
            "sequence_hash": sequence_hash,
            "consumed_at": plan.approval.consumed_at,
        }
        witnesses = []
        for declaration in declarations:
            witness = self.children.runtime(declaration["child_id"])["approval_consumption_reference"]
            if (declaration["approval_bundle_hash"] != approval_hash
                    or declaration["request_id"] != task.execution_request_id
                    or witness != expected):
                raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
            witnesses.append(witness)
        return witnesses

    async def _prepare(
        self,
        plan: Any,
        task: Any,
        approval_hash: str,
        provider_identity: dict[str, str] | None = None,
        *,
        readback_only: bool = False,
        superseded_binding: bool = False,
    ):
        plan_hash = self.service.plan_hash(plan)
        if plan.contract_version == 2:
            prepared = []
            for operation in sorted(plan.operations, key=lambda item: item.order):
                capability = _configuration_capability(operation)
                adapter = self.registry.adapter(capability)
                proposal = proposal_from_configuration_operation(
                    plan,
                    operation,
                    task_id=task.task_id,
                    plan_hash=plan_hash,
                    approval_bundle_hash=approval_hash,
                    provider_admitted=True,
                    policy_snapshot_valid=True,
                )
                prepared.append(await adapter.prepare(proposal))
            sequence = prepare_configuration_sequence(prepared)
            inverse = inverse_eligibility.bound(plan)
            if inverse is not None:
                from ..f3_configuration.locks import normalize_lock_requests
                # Protect untouched members as well as selected inverse targets.
                requests = normalize_lock_requests((*sequence.lock_requests, *(
                    LockRequest(resource_lock_key(m["resource_type"], m["target_id"]),
                                (LockScope.RESOURCE,), LockMode.EXCLUSIVE,
                                ("hamcp135_inverse_complete_bundle",))
                    for m in inverse["source"]["members"]
                )))
                return tuple(prepared), requests, stable_hash({
                    "model": inverse_eligibility.MODEL,
                    "sequence": sequence.sequence_hash, "lock_set_hash": lock_set_hash(requests),
                })
            return tuple(prepared), sequence.lock_requests, sequence.sequence_hash
        if plan.contract_version == 1:
            capability = (
                "create_automation_configuration"
                if plan.operation == ChangeOperation.CREATE_AUTOMATION
                else "update_automation_configuration"
            )
            adapter = self.registry.adapter(capability)
            proposal = proposal_from_legacy_automation_plan(
                plan,
                task_id=task.task_id,
                plan_hash=plan_hash,
                approval_bundle_hash=approval_hash,
                provider_admitted=True,
                policy_snapshot_valid=True,
            )
            prepared = await adapter.prepare(proposal)
            sequence = prepare_configuration_sequence((prepared,))
            return (prepared,), sequence.lock_requests, sequence.sequence_hash

        if plan.operation in _DIRECT_HELPER_OPERATIONS:
            identity = _direct_helper_identity(plan.operation)
        elif _native_operational_identity(plan) is not None:
            identity = _native_operational_identity(plan)
        elif plan.operation is ChangeOperation.UPDATE_DASHBOARD:
            identity = provider_identity or self._dashboard_provider_identity(
                plan
            )
        else:
            # No provider but the current one of each operation is served.
            raise GovernanceError(ErrorCode.OPERATIONAL_PROVIDER_UNAVAILABLE)
        operation_id = plan.operation.value
        child_id = deterministic_child_id(task.task_id, plan.plan_id, operation_id, 0)
        if plan.operation is ChangeOperation.UPDATE_DASHBOARD:
            prepared = await self.dashboard_adapter.prepare(
                DashboardPreparationRequest(
                    plan=self._approved_copy(plan),
                    expected_plan_hash=plan_hash,
                    approval_bundle_hash=approval_hash,
                    public_task_id=task.task_id,
                    child_execution_id=child_id,
                    authoritative_provider_slug=identity["slug"],
                    provider_identity_evidence_hash=identity["evidence_hash"],
                )
            )
            requests = self.dashboard_adapter.lock_requests(prepared)
            sequence_model = "f3-dashboard-sequence-v1"
        else:
            proposal = OperationalPreparationRequest(
                plan=self._approved_copy(plan),
                expected_plan_hash=plan_hash,
                public_task_id=task.task_id,
                child_execution_id=child_id,
                authoritative_provider_slug=identity["slug"],
                provider_identity_evidence_hash=identity["evidence_hash"],
            )
            if readback_only:
                prepared = (
                    await self.operational_adapter.reconstruct_for_readback(
                        proposal
                    )
                )
                requests = (
                    self.operational_adapter.lock_requests_for_readback(
                        prepared
                    )
                )
            else:
                prepared = await self.operational_adapter.prepare(proposal)
                requests = (
                    # HAMCP-285: an existing task bound to a superseded
                    # helper model keeps its shipped lock graph so its
                    # recorded sequence still validates.  Preflight still
                    # requires the execution graph, so it never dispatches.
                    self.operational_adapter.lock_requests_for_readback(
                        prepared
                    )
                    if superseded_binding
                    else self.operational_adapter.lock_requests(prepared)
                )
            sequence_model = "f3-operational-sequence-v1"
        return (prepared,), requests, stable_hash(
            {
                "model": sequence_model,
                "plan_id": plan.plan_id,
                "public_task_id": task.task_id,
                "prepared_operation_hash": prepared.prepared_operation_hash,
                "lock_set_hash": canonical_hash([
                    {"key": item.key, "mode": item.mode.value}
                    for item in requests
                ]),
            }
        )

    @staticmethod
    def _mark_task_authority(task: Any, sequence_hash: str, child_ids: list[str]) -> None:
        marker = {
            **task.legacy_projection,
            "execution_authority": F3_EXECUTION_AUTHORITY,
            "f3_model": F3_RUNTIME_MODEL,
            "sequence_hash": sequence_hash,
            "child_execution_ids": child_ids,
        }
        task.legacy_projection = marker
        task.events[0].changes["legacy_projection"] = marker

    async def _initialize(self, plan: Any, expected_plan_hash: str):
        if (
            plan.policy_decision is None
            or plan.policy_decision.policy_version != POLICY_VERSION
        ):
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        calculated = self.service.plan_hash(plan)
        if (
            not expected_plan_hash
            or expected_plan_hash != calculated
            or not self.service._valid_external_approval(plan, "apply")
        ):
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        if (
            plan.operation in {
                ChangeOperation.SET_INPUT_SELECT_OPTION,
                ChangeOperation.SET_INPUT_BOOLEAN_STATE,
            }
            and self.service._helper_dependency_replan_required(plan)
        ):
            # HAMCP-274: an input_select plan approved under the superseded v1
            # dependency model has no fresh execution lock authority.
            # HAMCP-285: likewise an input_boolean plan approved under a
            # model before v14.  Refuse before task creation, lock
            # preparation or any persistence; the approval stays unconsumed.
            # Recovery of an existing durable child still reconstructs the
            # shipped graph for readback.
            raise GovernanceError(
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                details={
                    "resource_id": plan.plan_id,
                    "reason": (
                        "helper_dependency_evidence_superseded_replan_required"
                    ),
                    "replan_required": True,
                },
            )
        task = self.service._create_task_for_plan(plan, calculated, persist=False)
        approval_hash = _approval_bundle_hash(plan)
        prepared, complete_requests, sequence_hash = await self._prepare(
            plan, task, approval_hash
        )
        declarations = []
        for ordinal, operation in enumerate(prepared):
            operation_id = getattr(operation, "operation_id", operation.operation)
            child_id = deterministic_child_id(task.task_id, plan.plan_id, operation_id, ordinal)
            attempt_id = (
                f"attempt-{ordinal}-{stable_hash({'child_id': child_id})[:24]}"
            )
            capability = getattr(operation, "capability_identity", None) or getattr(
                operation, "capability_id"
            )
            adapter = self.registry.adapter(capability)
            holds = getattr(operation, "selective_hold_keys", None) or (
                resource_lock_key(operation.resource_type, operation.target.target_id),
            )
            if any(inverse_eligibility.markers(op) for op in plan.operations):
                holds = tuple(item.key for item in complete_requests)
            declarations.append(
                child_declaration(
                    public_task_id=task.task_id,
                    plan_id=plan.plan_id,
                    plan_hash=calculated,
                    plan_contract_version=plan.contract_version,
                    operation_id=operation_id,
                    ordinal=ordinal,
                    dependency_ids=getattr(operation, "depends_on", ()),
                    adapter_id=operation.adapter_id,
                    capability_id=capability,
                    prepared_operation_hash=operation.prepared_operation_hash,
                    target_type=operation.target.target_type,
                    target_id=operation.target.target_id,
                    attempt_id=attempt_id,
                    request_id=task.execution_request_id,
                    idempotency_key=f"{task.idempotency_key}:{ordinal}",
                    complete_lock_request_hash=self._complete_lock_hash(
                        plan, tuple(complete_requests)
                    ),
                    approval_bundle_hash=approval_hash,
                    selective_hold_keys=holds,
                    provider_dependency_key=(
                        (
                            "home_assistant:core"
                            if plan.operation in _DIRECT_HELPER_OPERATIONS
                            or plan.operation is ChangeOperation.UPDATE_DASHBOARD
                            or _native_operational_identity(plan) is not None
                            else f"addon:{operation.authoritative_provider_slug}"
                        )
                        if plan.contract_version == 3
                        else None
                    ),
                    provider_identity_evidence_hash=(
                        operation.provider_identity_evidence_hash
                        if plan.contract_version == 3
                        else None
                    ),
                )
            )
            self._prepared_cache[child_id] = operation
        child_ids = [item["child_id"] for item in declarations]
        self._mark_task_authority(task, sequence_hash, child_ids)
        self.children.initialize_task_sequence(
            task=task,
            task_repository=self.service.task_repository,
            declarations=declarations,
            sequence_hash=sequence_hash,
        )
        self._sequence_lock_cache[task.task_id] = tuple(complete_requests)
        self.service._task_audit(task, "execution_ownership_claimed", "success")
        return task, tuple(prepared), tuple(complete_requests)

    async def _load_prepared(
        self,
        plan: Any,
        task: Any,
        *,
        readback_child_id: str | None = None,
        cancel_only: bool = False,
    ):
        # HAMCP-898: every apply, recovery, re-read and cancel that has to
        # prepare the operation comes through here.
        _refuse_ha_mcp_plan(plan)
        declarations = self.children.declarations_for_task(task.task_id)
        if not declarations:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        readback_only = readback_child_id is not None
        selected = None
        readback_record = None
        if readback_only:
            selected = next(
                (
                    item
                    for item in declarations
                    if item["child_id"] == readback_child_id
                ),
                None,
            )
            readback_record = (
                None
                if selected is None
                else self.children.get(selected["child_id"])
            )
            if (
                readback_record is None
                or readback_record.dispatch_intent is None
                or readback_record.dispatch_count != 1
            ):
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        approval_hash = declarations[0]["approval_bundle_hash"]
        provider_identity = None
        if plan.contract_version == 3:
            provider_identity = (
                _direct_helper_identity(plan.operation)
                if plan.operation in _DIRECT_HELPER_OPERATIONS
                else _native_operational_identity(plan)
                if _native_operational_identity(plan) is not None
                else self._dashboard_provider_identity(plan)
            )
            if declarations[0]["provider_identity_evidence_hash"] != (
                provider_identity["evidence_hash"]
            ):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        superseded_binding = (
            not readback_only
            and plan.operation in {
                ChangeOperation.SET_INPUT_SELECT_OPTION,
                ChangeOperation.SET_INPUT_BOOLEAN_STATE,
            }
            and self.service._helper_dependency_replan_required(plan)
        )
        if (
            superseded_binding
            and not cancel_only
            and task.state not in TERMINAL_TASK_STATES
            and self._pre_intent_task(task)
        ):
            # HAMCP-285: no child holds a dispatch intent, so continuing
            # would be a first dispatch under a superseded binding.  Refuse
            # like a fresh apply, before preflight or any store change.  A
            # terminal task, a durable intent and a cancel keep their paths.
            raise GovernanceError(
                ErrorCode.OPERATIONAL_VALIDATION_FAILED,
                details={
                    "resource_id": plan.plan_id,
                    "reason": (
                        "helper_dependency_evidence_superseded_replan_required"
                    ),
                    "replan_required": True,
                },
            )
        prepared, requests, sequence_hash = await self._prepare(
            plan,
            task,
            approval_hash,
            provider_identity,
            readback_only=readback_only,
            superseded_binding=superseded_binding,
        )
        if sequence_hash != task.legacy_projection.get("sequence_hash"):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        for declaration, operation in zip(declarations, prepared, strict=True):
            if declaration["prepared_operation_hash"] != operation.prepared_operation_hash:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            self._prepared_cache[declaration["child_id"]] = operation
        if readback_only:
            assert selected is not None and readback_record is not None
            operation = prepared[selected["operation_ordinal"]]
            self._require_readback_binding(
                plan=plan,
                declaration=selected,
                operation=operation,
                complete_requests=tuple(requests),
                record=readback_record,
            )
        self._sequence_lock_cache[task.task_id] = tuple(requests)
        return tuple(prepared), tuple(requests)

    @staticmethod
    def _complete_lock_hash(plan: Any, requests: tuple[Any, ...]) -> str:
        if plan.contract_version in {1, 2}:
            return lock_set_hash(requests)
        return canonical_hash(
            [
                {"key": item.key, "mode": item.mode.value}
                for item in requests
            ]
        )

    @staticmethod
    def _prepared_provider_binding(operation: Any) -> tuple[str, str]:
        provider_operation = getattr(operation, "provider_operation", None)
        provider_arguments_hash = getattr(
            operation, "provider_arguments_hash", None
        )
        descriptor = getattr(operation, "provider_descriptor", None)
        if descriptor is not None:
            provider_operation = getattr(descriptor, "operation", None)
            provider_arguments_hash = getattr(
                descriptor, "arguments_hash", None
            )
        try:
            validate_identifier(
                provider_operation, field_name="provider_operation"
            )
            validate_sha256(
                provider_arguments_hash,
                field_name="provider_arguments_hash",
            )
        except (TypeError, ValueError):
            raise GovernanceError(
                ErrorCode.POLICY_SNAPSHOT_MISMATCH
            ) from None
        return provider_operation, provider_arguments_hash

    def _require_readback_binding(
        self,
        *,
        plan: Any,
        declaration: dict[str, Any],
        operation: Any,
        complete_requests: tuple[Any, ...],
        record: Any,
    ) -> None:
        intent = record.dispatch_intent
        if intent is None or record.dispatch_count != 1:
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        provider_operation, provider_arguments_hash = (
            self._prepared_provider_binding(operation)
        )
        expected_tokens = tuple(
            sorted(
                (item.key, item.mode.value) for item in complete_requests
            )
        )

        def token_binding(tokens: Any) -> tuple[tuple[str, str], ...]:
            if not isinstance(tokens, list):
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
            try:
                result = tuple(
                    sorted((item["key"], item["mode"]) for item in tokens)
                )
            except (KeyError, TypeError):
                raise GovernanceError(
                    ErrorCode.POLICY_SNAPSHOT_MISMATCH
                ) from None
            if len(result) != len(set(result)):
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
            return result

        if (
            declaration["plan_contract_version"] != plan.contract_version
            or intent["request_id"] != declaration["request_id"]
            or record.identity["request_id"] != declaration["request_id"]
            or intent["provider_operation"] != provider_operation
            or intent["provider_arguments_hash"] != provider_arguments_hash
            or declaration["complete_lock_request_hash"]
            != self._complete_lock_hash(plan, complete_requests)
            or token_binding(record.lock_tokens) != expected_tokens
            or token_binding(intent["lock_tokens"]) != expected_tokens
        ):
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)

    def _validate_sequence_state(
        self, task: Any, *, health_data: dict[str, Any] | None = None
    ) -> tuple[tuple[dict[str, Any], ...], tuple[Any | None, ...]]:
        declarations = (
            self.children.declarations_for_task(task.task_id) if health_data is None
            else tuple(health_data["manifests"][task.task_id]["declarations"])
        )
        if (
            not declarations
            or [item["operation_ordinal"] for item in declarations]
            != list(range(len(declarations)))
            or len({item["operation_id"] for item in declarations})
            != len(declarations)
            or tuple(task.legacy_projection.get("child_execution_ids", ()))
            != tuple(item["child_id"] for item in declarations)
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        known: set[str] = set()
        records: list[Any | None] = []
        prior_all_verified = True
        active = 0
        for declaration in declarations:
            dependencies = set(declaration["operation_dependency_ids"])
            if not dependencies.issubset(known):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            record = (self.children.get(declaration["child_id"]) if health_data is None
                      else health_data["records"][declaration["child_id"]])
            if record is not None:
                record.execution_class()
                if not prior_all_verified:
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                if not record.terminal:
                    active += 1
                if (
                    record.normalized_outcome == "succeeded_verified"
                    and (
                        (
                            record.dispatch_intent is None
                            and not (
                                record.dispatch_count == 0
                                and record.preflight_completed
                                and any(
                                    event.get("event_type")
                                    == "preflight_noop_verified"
                                    for event in record.events
                                )
                            )
                        )
                        or (
                            record.dispatch_intent is not None
                            and record.dispatch_count != 1
                        )
                    )
                ):
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                prior_all_verified = (
                    record.terminal
                    and record.normalized_outcome == "succeeded_verified"
                )
            else:
                prior_all_verified = False
            records.append(record)
            known.add(declaration["operation_id"])
        if active > 1:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        return declarations, tuple(records)

    @staticmethod
    def _merge_lock_mode(
        values: dict[str, LockMode], key: str, mode: LockMode
    ) -> None:
        if mode == LockMode.EXCLUSIVE or key not in values:
            values[key] = mode

    def _legacy_plan_lock_modes(
        self, plan: Any, provider_keys: tuple[str, ...]
    ) -> dict[str, LockMode]:
        values: dict[str, LockMode] = {}
        if plan.contract_version == 2:
            for operation in plan.operations:
                resource = operation.helper_type or operation.resource_type
                self._merge_lock_mode(
                    values,
                    resource_lock_key(resource, operation.target_id),
                    LockMode.EXCLUSIVE,
                )
                self._merge_lock_mode(
                    values, f"reload:{resource}", LockMode.SHARED
                )
            self._merge_lock_mode(
                values, "home_assistant:core", LockMode.SHARED
            )
            return values
        if plan.contract_version == 1 and plan.operation in {
            ChangeOperation.CREATE_AUTOMATION,
            ChangeOperation.UPDATE_AUTOMATION,
        }:
            self._merge_lock_mode(
                values,
                resource_lock_key("automation", plan.target_id),
                LockMode.EXCLUSIVE,
            )
            self._merge_lock_mode(
                values, "reload:automation", LockMode.SHARED
            )
            self._merge_lock_mode(
                values, "home_assistant:core", LockMode.SHARED
            )
            return values
        if plan.contract_version != 3:
            return values
        self._merge_lock_mode(
            values,
            "home_assistant:core",
            (
                LockMode.EXCLUSIVE
                if plan.operation == ChangeOperation.RESTART_HOME_ASSISTANT
                else LockMode.SHARED
            ),
        )
        for key in provider_keys:
            self._merge_lock_mode(values, key, LockMode.SHARED)
        if plan.operation == ChangeOperation.CREATE_FULL_BACKUP:
            self._merge_lock_mode(
                values, "backup:local_full_backup", LockMode.EXCLUSIVE
            )
        elif plan.operation == ChangeOperation.CONTROLLED_RELOAD:
            self._merge_lock_mode(
                values, reload_lock_key(plan.target_id), LockMode.EXCLUSIVE
            )
        elif plan.operation in (
            ChangeOperation.RESTART_ADDON,
            ChangeOperation.RESTART_SELF_ADDON,
            ChangeOperation.START_ADDON,
            ChangeOperation.STOP_ADDON,
            ChangeOperation.UPDATE_ADDON,
            ChangeOperation.SET_ADDON_OPTIONS,
        ):
            self._merge_lock_mode(
                values, f"addon:{plan.target_id}", LockMode.EXCLUSIVE
            )
        elif plan.operation == ChangeOperation.SET_INPUT_BOOLEAN_STATE:
            self._merge_lock_mode(
                values,
                resource_lock_key("input_boolean", plan.target_id),
                LockMode.EXCLUSIVE,
            )
            self._merge_lock_mode(
                values,
                "reload:input_boolean",
                LockMode.SHARED,
            )
        elif plan.operation == ChangeOperation.SET_INPUT_SELECT_OPTION:
            self._merge_lock_mode(
                values,
                resource_lock_key("input_select", plan.target_id),
                LockMode.EXCLUSIVE,
            )
            self._merge_lock_mode(
                values,
                "reload:input_select",
                LockMode.SHARED,
            )
        return values

    def _has_active_legacy_conflict(
        self, current_requests: tuple[Any, ...]
    ) -> bool:
        current = {item.key: item.mode for item in current_requests}
        provider_keys = tuple(
            item.key
            for item in current_requests
            if LockScope.PROVIDER in item.scopes
        )
        # HAMCP-738 D2: only nonterminal tasks can conflict; read just those,
        # skipping an unreadable record as the full scan did.
        for task in self.service.task_repository.indexed_tasks(nonterminal=True):
            if (
                task.state in TERMINAL_TASK_STATES
                or task.legacy_projection.get("execution_authority")
                == F3_EXECUTION_AUTHORITY
            ):
                continue
            plan = self.service._load(task.plan_id)
            if not self.is_covered_plan(plan):
                continue
            legacy = self._legacy_plan_lock_modes(plan, provider_keys)
            if any(
                key in legacy
                and (
                    mode == LockMode.EXCLUSIVE
                    or legacy[key] == LockMode.EXCLUSIVE
                )
                for key, mode in current.items()
            ):
                self._emit_legacy_conflict()
                return True
        # HAMCP-777: judged after the scan, which may be the first to find a
        # damaged record. No read or rebuild takes a record off this list.
        for named in self.service.task_repository.unusable_records():
            if named is None or not self._locks_known_without_task(*named):
                self._note_refusal(
                    _ACTIVE_F3_CHILD.get(),
                    _LEGACY_TASK_CHECK,
                    _UNREADABLE_TASK_REFUSAL,
                )
                self._emit_legacy_conflict()
                return True
        return False

    def _emit_legacy_conflict(self) -> None:
        self._emit_f3_audit_event(
            {
                "event_type": "legacy_active_task_conflict",
                "task_id": _ACTIVE_F3_CHILD.get(),
            }
        )

    def _locks_known_without_task(self, plan_id: str, task_id: str) -> bool:
        """Its own manifest names this task: its lock rows judge it."""

        try:
            manifest = self.children.manifest_for_task(task_id)
        except ExecutionStorageError:
            return False
        return manifest is not None and (
            manifest["public_task"]["plan_id"],
            manifest["public_task"]["task_id"],
        ) == (plan_id, task_id)

    async def _consume_approval(
        self, plan: Any, task: Any, declaration: dict[str, Any]
    ) -> None:
        self._require_execution_ready()
        authoritative = self.service._load(plan.plan_id)
        if self.service.plan_hash(authoritative) != declaration["plan_hash"]:
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        reference = self.children.runtime(declaration["child_id"])[
            "approval_consumption_reference"
        ]
        if authoritative.approval.state == ApprovalState.CONSUMED:
            sibling_references = [
                self.children.runtime(item["child_id"])["approval_consumption_reference"]
                for item in self.children.declarations_for_task(task.task_id)
            ]
            valid = reference or next((item for item in sibling_references if item), None)
            if valid is None:
                # The plan/task projection is the durable idempotency witness if
                # the process died after consuming approval but before updating
                # the first child envelope.
                if (
                    authoritative.apply_request_id != task.execution_request_id
                    or task.legacy_projection.get("sequence_hash")
                    != self.children.manifest_for_task(task.task_id)["sequence_hash"]
                    or task.approval_reference.get("approval_state")
                    != ApprovalState.CONSUMED.value
                ):
                    raise GovernanceError(ErrorCode.APPROVAL_ALREADY_CONSUMED)
                valid = {
                    "plan_hash": declaration["plan_hash"],
                    "policy_decision_hash": authoritative.approval.policy_decision_hash,
                    "approval_bundle_hash": declaration["approval_bundle_hash"],
                    "public_task_id": task.task_id,
                    "sequence_hash": task.legacy_projection["sequence_hash"],
                    "consumed_at": authoritative.approval.consumed_at,
                }
            if valid.get("sequence_hash") != task.legacy_projection["sequence_hash"]:
                raise GovernanceError(ErrorCode.APPROVAL_ALREADY_CONSUMED)
            if reference is None:
                self.children.update_runtime(
                    declaration["child_id"],
                    changes={"approval_consumption_reference": valid},
                )
            self._ensure_public_approval_consumed(task, authoritative)
            if authoritative.status is PlanStatus.FAILED:
                self._reopen_interrupted_plan(plan.plan_id)
            return
        self.service._require_policy_snapshot(authoritative)
        self.service._require_dispatch_approval(authoritative)
        if _approval_bundle_hash(authoritative) != declaration["approval_bundle_hash"]:
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        self.service._consume_approval_bundle(authoritative)
        authoritative.status = PlanStatus.APPLYING
        authoritative.execution_outcome = "dispatching"
        authoritative.apply_request_id = task.execution_request_id
        self.service._record(authoritative, "external_approval_consumed", "success")
        consumed = {
            "plan_hash": declaration["plan_hash"],
            "policy_decision_hash": authoritative.policy_decision.policy_decision_hash,
            "approval_bundle_hash": declaration["approval_bundle_hash"],
            "public_task_id": task.task_id,
            "sequence_hash": task.legacy_projection["sequence_hash"],
            "consumed_at": authoritative.approval.consumed_at,
        }
        self.children.update_runtime(
            declaration["child_id"],
            changes={"approval_consumption_reference": consumed},
        )
        self._ensure_public_approval_consumed(task, authoritative)

    def _reopen_interrupted_plan(self, plan_id: str) -> None:
        """HAMCP-911: say "applying" again, right before the step is sent.

        Only the start of this server marked the plan failed. Anything else
        stays as stored, and the intent then refuses the step.
        """

        with self.children.public_projection_transaction():
            plan = self.service._load(plan_id)
            if (
                plan.status is not PlanStatus.FAILED
                or _ended_authority(plan, self.service.now()) is not None
                or not _undo_restart_failure(plan)
            ):
                return
            plan.status = PlanStatus.APPLYING
            plan.execution_outcome = "dispatching"
            self.service._save(plan)

    async def _consume_approval_counted(
        self, plan: Any, task: Any, declaration: dict[str, Any]
    ) -> None:
        try:
            await self._consume_approval(plan, task, declaration)
        except (ExecutionStorageError, ExecutionTaskStorageError, LockStorageError):
            self._readiness_fault("execution_storage")
            self._approval_consumption_failures += 1
            raise
        except Exception:
            self._approval_consumption_failures += 1
            raise

    def _ensure_public_approval_consumed(self, task: Any, plan: Any) -> None:
        """Persist the schema-1 approval witness before durable F3 intent."""

        with self.children.public_projection_transaction():
            current = self.service._load_task(task.task_id)
            if current.approval_reference.get("approval_state") == "consumed":
                return
            self.service._record_task_event(
                current,
                "approval_consumed",
                changes={
                    "approval_reference": self.service._task_approval_reference(
                        plan
                    )
                },
            )

    def _executor(
        self,
        evidence_seconds: int,
        *,
        terminal_parent_readback: bool = False,
        final_read_at_deadline: bool = False,
    ) -> SharedOperationExecutor:
        return SharedOperationExecutor(
            lock_store=(
                _TerminalParentReadbackLockStore(self.locks)
                if terminal_parent_readback
                else self.locks
            ),
            execution_repository=self.children,
            lock_timing=PRODUCTION_LOCK_TIMING,
            executor_timing=ExecutorTiming(evidence_seconds, 120, 32, 32),
            event_sink=self._emit_f3_audit_event,
            now=self.service.now,
            # One final read decides an expired evidence deadline.
            final_read_at_deadline=final_read_at_deadline is True,
            # HAMCP-789: the eighth counted failed recovery claim settles to
            # manual review without another read.
            recovery_containment=True,
        )

    async def _retry_bundle_check(self, plan, task, current_order, final):
        from ..governance.configuration_eligibility import bound_proof
        from ..governance.resources import resource_fingerprint, resource_identity_matches

        proof = bound_proof(plan.operations)
        if proof is None:
            return "retry_bundle_proof_invalid"
        declarations = self.children.declarations_for_task(task.task_id)
        for index, operation in enumerate(plan.operations):
            if index < current_order:
                record = self.children.get(declarations[index]["child_id"])
                if record is None or not record.terminal or record.normalized_outcome != "succeeded_verified":
                    return "retry_bundle_prefix_unverified"
            proposed = final or index < current_order
            expected = operation.proposed_config_hash if proposed else operation.current_state_fingerprint
            adapter = self.registry.adapter(f"update_{operation.resource_type}_configuration")
            try:
                current = await adapter.gateway.read(operation.resource_type, operation.target_id)
                if current is None or not resource_identity_matches(operation.resource_type, operation.target_id, current):
                    return "retry_bundle_identity_mismatch"
                if resource_fingerprint(operation.resource_type, current) != expected:
                    return "retry_bundle_state_mismatch"
            except Exception:
                return "retry_bundle_read_unavailable"
        return None

    def _unsigned_profile_admission(self, plan: Any, adapter: Any) -> Any:
        """HAMCP-165 review1 H1: gate every child of a dormant-profile plan."""

        profiles = _unsigned_profiles(plan)
        if not profiles:
            return adapter
        return _UnsignedProfileAdmissionAdapter(
            adapter,
            lambda: _unsigned_profile_refusal(self.core_runtime, profiles),
        )

    @staticmethod
    def _audit_pending(error: BaseException) -> bool:
        """HAMCP-789: is this the wait of a full record for the audit log?"""

        return record_audit_pending(error) or (
            isinstance(error, GovernanceError)
            and (error.details or {}).get("reason") == RECORD_AUDIT_PENDING_REASON
        )

    @contextmanager
    def _audit_wait_refusal(self):
        """Answer that wait as a retryable refusal, not as a storage fault.

        The refused step changed nothing: the record, its locks and its
        dispatch state are as before, and nothing was sent by it.
        """

        try:
            yield
        except ExecutionStorageError as exc:
            if not record_audit_pending(exc):
                raise
            raise GovernanceError(
                ErrorCode.CHANGE_IN_PROGRESS,
                "This change waits until its earlier events are in the audit "
                "log. Nothing was changed by this request. Try again later.",
                details={"reason": RECORD_AUDIT_PENDING_REASON},
                retryable=True,
            ) from exc

    def _wait_for_audit(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> None:
        """Schedule the next try; a waiting record is not a readiness fault."""

        child_id = declaration["child_id"]
        runtime = self.children.runtime(child_id)
        backoff = min(max(5, int(runtime["backoff_seconds"]) * 2), 300)
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                # HAMCP-271: the cleanup marker is itself the obligation.
                "reconciliation_result": (
                    TERMINAL_PARENT_CLEANUP_PENDING
                    if runtime["reconciliation_result"]
                    == TERMINAL_PARENT_CLEANUP_PENDING
                    else RECORD_AUDIT_PENDING_REASON
                ),
                "backoff_seconds": backoff,
                "next_eligible_at": (
                    now + timedelta(seconds=backoff)
                ).isoformat(),
            },
        )

    async def _execute_child(
        self,
        plan: Any,
        task: Any,
        declaration: dict[str, Any],
        prepared: Any,
        complete_requests: tuple[Any, ...],
        *,
        readback_only: bool = False,
        terminal_parent_readback: bool = False,
    ):
        if terminal_parent_readback and not readback_only:
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        adapter = self.registry.adapter(declaration["capability_id"])
        record = self.children.get(declaration["child_id"])
        if (record is not None and not record.terminal and record.dispatch_intent is None
                and any(inverse_eligibility.markers(op) for op in plan.operations)
                and datetime.fromisoformat(record.claim_expires_at) <= self.service.now()
                and any(item.task_id == declaration["child_id"] for item in self.locks.records())):
            # A crash during acquisition/transfer is still zero-dispatch. Stop
            # this inverse without changing the old owner before tokenless
            # reconciliation can prove it. Never release and start a fresh set.
            with self._audit_wait_refusal():
                self.children.cancel(declaration["child_id"], now=self.service.now(),
                    diagnostic_codes=("inverse_interrupted_acquisition",),
                    expected_claim_generation=record.claim_generation, require_expired_claim=True)
            record = self.children.get(declaration["child_id"])
        if readback_only:
            if (
                record is None
                or record.dispatch_intent is None
                or record.dispatch_count != 1
            ):
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
            self._require_readback_binding(
                plan=plan,
                declaration=declaration,
                operation=prepared,
                complete_requests=complete_requests,
                record=record,
            )
        # HAMCP-732: a recheck, a second apply or a checkpointed child can be
        # read before any sweep's discovery kept the outage. After the binding
        # check above, so a refused readback stores nothing.
        self._record_core_outage(declaration, record)
        evidence_seconds = int(
            getattr(prepared, "evidence_deadline_seconds", 120)
        )
        # The ordinary path keeps the one-argument executor contract.
        executor_options: dict[str, bool] = {}
        if terminal_parent_readback:
            executor_options["terminal_parent_readback"] = True
        # HAMCP-263/271: the 120 s apply lease ends with the 120 s evidence
        # window, so readback recovery can only take over at the deadline.
        # In every listed family one read-only final read decides it instead
        # of manual review without any read (as HAMCP-192 does for fan).
        if readback_only and self._terminal_parent_readback_family(
            declaration, record, plan
        ):
            executor_options["final_read_at_deadline"] = True
        executor = self._executor(evidence_seconds, **executor_options)
        deadline = None
        if not readback_only:
            self._release_earlier_verified_steps(plan, task, declaration)
            deadline = _DispatchDeadlineRepository(
                self.children, plan, self.service.now,
                self.service.repository.read_for_inspection)
            executor.execution_repository = deadline
        if plan.contract_version in {1, 2}:
            from ..governance.configuration_eligibility import bound_proof, markers

            if plan.contract_version == 2 and any(inverse_eligibility.markers(op) for op in plan.operations):
                context = self._inverse_lock_context(declaration["child_id"])
                if context is None or declaration not in context[2]:
                    raise LockOwnershipError("inverse acquisition declaration changed")
                executor.execution_repository = _InverseAcquisitionRepository(
                    executor.execution_repository, declaration)
                order = declaration["operation_ordinal"]
                adapter = _RetryBundleAdapter(
                    adapter, complete_requests,
                    lambda final: self._rollback_bundle_check(plan, task, order, final),
                    order == len(plan.operations) - 1,
                    success_code="garage_inverse_bundle_verified",
                )
            elif plan.contract_version == 2 and any(markers(op) for op in plan.operations):
                if bound_proof(plan.operations) is None:
                    raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
                order = declaration["operation_ordinal"]
                adapter = _RetryBundleAdapter(
                    adapter, complete_requests,
                    lambda final: self._retry_bundle_check(plan, task, order, final),
                    order == len(plan.operations) - 1,
                )
            else:
                adapter = _SequenceLockAdapter(adapter, complete_requests)
            if plan.contract_version == 2:
                # Batch 4 H5: a script this plan changes is checked against
                # its exact state before this child's operation is written.
                dispatch_order = next(
                    operation.order
                    for operation in plan.operations
                    if operation.operation_id == declaration["operation_id"]
                )
                adapter = _CalledScriptFreshnessAdapter(
                    adapter,
                    lambda: self.service._called_scripts_stale(
                        plan.operations, dispatch_order=dispatch_order
                    ),
                )
        else:
            if getattr(prepared, "capability_id", None) == DASHBOARD_CAPABILITY_ID:
                if (
                    executor.executor_timing.post_dispatch_evidence_seconds
                    != prepared.evidence_deadline_seconds
                ):
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    )
            else:
                validate_operational_executor_timing(executor, prepared)
        adapter = _LegacyConflictAdapter(
            adapter, self._has_active_legacy_conflict
        )
        adapter = self._unsigned_profile_admission(plan, adapter)
        dispatch_guard = (
            _CoreDispatchAuthorityGuard(self.core_runtime, plan.created_at)
            if self.core_runtime is not None and not readback_only
            else None
        )
        if self.core_runtime is not None:
            adapter = _CoreVerificationAdapter(
                adapter, self.core_runtime, dispatch_guard
            )
        if readback_only:
            # Keep the reduced recovery protocol outermost so none of the
            # normal sequence/conflict wrappers can re-expose preflight or
            # dispatch after durable intent has consumed write authority.
            adapter = _ReadbackOnlyRecoveryAdapter(adapter)
        identity = ExecutionIdentity(
            task_id=declaration["child_id"],
            plan_id=plan.plan_id,
            attempt_id=declaration["attempt_id"],
            request_id=declaration["request_id"],
            owner_id=f"runtime-{uuid.uuid4().hex}",
        )

        async def consume_approval() -> None:
            try:
                await self._consume_approval_counted(plan, task, declaration)
            except GovernanceError:
                if deadline is not None:
                    deadline.note_ended()
                raise

        token = _ACTIVE_F3_CHILD.set(declaration["child_id"])
        try:
            with self._audit_wait_refusal():
                result = await executor.execute(
                    adapter=adapter,
                    prepared=prepared,
                    identity=identity,
                    approval_consumption=consume_approval,
                    dispatch_authority=dispatch_guard,
                )
            if "lock_storage_failure" in result.diagnostic_codes:
                self._readiness_fault("execution_storage")
            if plan.contract_version == 2:
                await self._capture_created_identity(plan, declaration, result)
            return result
        except PreIntentRetryRequired as exc:
            if deadline is None or deadline.ended is None:
                raise
            raise exc from deadline.ended
        finally:
            _ACTIVE_F3_CHILD.reset(token)

    async def _capture_created_identity(
        self, plan: Any, declaration: dict[str, Any], result: Any
    ) -> None:
        """HAMCP-298 §3.2.2: record a verified create's identity, still locked.

        Runs only after this child verified, inside the forward sequence.
        Admission is checked before the first capture read.  Nothing here
        changes the create's own outcome; every problem is a recorded
        capture outcome, and a store failure leaves the child ineligible.
        """

        operation = next(
            (
                item
                for item in plan.operations
                if item.operation_id == declaration["operation_id"]
            ),
            None,
        )
        created = (
            None if operation is None else created_object_identity.created_type(operation)
        )
        if (
            operation is None
            or operation.action != "create"
            or created is None
            or not result.terminal
            or result.outcome != "succeeded_verified"
        ):
            return
        record = self.children.get(declaration["child_id"])
        resulting = (
            record.evidence.get("resulting_state_fingerprint")
            if record is not None
            else None
        )
        if (
            record is None
            or record.normalized_outcome != "succeeded_verified"
            or not isinstance(resulting, str)
            or resulting != operation.proposed_config_hash
            or self.created_identities.get(declaration["child_id"]) is not None
        ):
            return
        # Each created type is captured only through its own delete profile
        # and gateway: automation/script by HAMCP-155, scene and helpers by
        # their HAMCP-298 runtime-only profiles.
        if created in created_object_delete_contract.PROFILES:
            profile = created_object_delete_contract.PROFILES[created]
            gateway = getattr(self.service, "created_object_delete_gateway", None)
        else:
            profile = CONFIGURATION_DELETE_PROFILE
            gateway = self.service.configuration_delete_gateway
        admitted = self._core_admits_profile(profile)
        if not admitted:
            outcome, identity = created_object_identity.CAPABILITY_UNADMITTED, None
        elif gateway is None:
            outcome, identity = created_object_identity.READ_FAILED, None
        else:
            outcome, identity = await created_object_identity.capture(
                gateway, created, operation.target_id, resulting
            )
        try:
            self.created_identities.put(
                child_id=declaration["child_id"],
                plan_id=plan.plan_id,
                operation_id=operation.operation_id,
                resulting_state_fingerprint=resulting,
                outcome=outcome,
                identity=identity,
            )
        except (OSError, ValueError):
            outcome = "store_failed"
        self._emit_f3_audit_event(
            {
                "event_type": "created_identity_capture",
                "task_id": declaration["child_id"],
                "plan_id": plan.plan_id,
                "reason_code": outcome,
            }
        )

    def _project_dispatch(self, task: Any, record: Any, declaration: dict[str, Any]) -> None:
        if record.dispatch_intent is None:
            return
        if any(
            attempt.get("child_execution_id") == declaration["child_id"]
            for attempt in task.provider_attempts
        ):
            return
        committed = record.dispatch_intent["committed_at"]
        attempts = [
            *task.provider_attempts,
            {
                "attempt": len(task.provider_attempts) + 1,
                "provider": declaration["adapter_id"],
                "attempted_at": committed,
                "response_received": record.provider_response_received,
                "child_execution_id": declaration["child_id"],
                "operation_id": declaration["operation_id"],
                "dispatch_count": 1,
            },
        ]
        changes = {"provider_attempts": attempts}
        if task.dispatched_at is None:
            changes.update(
                {
                    "dispatched_at": committed,
                    "maximum_post_dispatch_deadline": (
                        datetime.fromisoformat(committed) + timedelta(hours=24)
                    ).isoformat(),
                }
            )
        self.service._record_task_event(
            task,
            "dispatch_attempted",
            new_state=(
                ExecutionTaskState.DISPATCHING
                if task.state == ExecutionTaskState.PREFLIGHT
                else None
            ),
            changes=changes,
        )

    @staticmethod
    def setter_not_sent_fields() -> dict[str, Any]:
        return dict(SETTER_NOT_SENT_FIELDS)

    def scene_scope_fields(self, task: Any) -> dict[str, Any]:
        """HAMCP-071 option C: what a scene task's verification covers.

        Additive and display only: a scene configuration task states that
        Engineering verifies the saved scene and its registry identity, and
        never the scene Home Assistant has loaded.  Other tasks get nothing.
        """

        declarations = self.children.declarations_for_task(task.task_id)
        if declarations and all(
            item.get("target_type") == scene_configuration_contract.RESOURCE_TYPE
            for item in declarations
        ):
            return scene_configuration_contract.verification_scope_fields()
        return {}

    def dispatch_facts_for_task(
        self,
        task: Any,
        *,
        declarations: Any = None,
        records: Any = None,
    ) -> DispatchFacts:
        """The single display projection of a public task's dispatch facts.

        Read only, never authority.  Must not be called while holding the
        child repository's exclusive transaction (it reads through it).
        Health passes its already-collected ``declarations`` and ``records``
        so the projection adds no reads to the fenced scan.
        """

        if task.legacy_projection.get("execution_authority") != F3_EXECUTION_AUTHORITY:
            return legacy_dispatch_facts(task)
        if declarations is None:
            try:
                declarations = self.children.declarations_for_task(task.task_id)
            except Exception:
                return dispatch_facts(task=task, children=None)
        if not declarations:
            return dispatch_facts(task=task, children=None)
        referenced = {
            item.get("child_execution_id")
            for item in task.provider_attempts
            if isinstance(item, dict)
        }
        incomplete = task.manual_review_reason == "f3_sequence_incomplete"
        children: list[ChildFacts] = []
        for declaration in declarations:
            child_id = declaration["child_id"]
            capability = declaration["capability_id"]
            try:
                record = (
                    self.children.get(child_id)
                    if records is None
                    else records[child_id]
                )
            except Exception:
                children.append(
                    ChildFacts(
                        child_id, capability, PHASE_SEND_UNCERTAIN,
                        evidence_conflict=True,
                    )
                )
                continue
            children.append(
                child_facts(
                    record,
                    capability=capability,
                    child_id=child_id,
                    missing=record is None
                    and (child_id in referenced or incomplete),
                )
            )
        return dispatch_facts(task=task, children=children)

    def public_task_facts(
        self, value: dict[str, Any], task: Any, facts: DispatchFacts | None = None
    ) -> dict[str, Any]:
        """Overlay the shared facts and counter qualifiers on a task view."""

        facts = facts if facts is not None else self.dispatch_facts_for_task(task)
        value.update(facts.public_fields())
        return dispatch_projection.qualify_counters(value, facts)

    @staticmethod
    def _child_projection_entry(declaration: Any, record: Any) -> dict[str, Any]:
        """One ``verification_summary.children`` entry (shape unchanged by PR2)."""

        return {
            "child_execution_id": declaration["child_id"],
            "operation_id": declaration["operation_id"],
            "ordinal": declaration["operation_ordinal"],
            "state": "not_started" if record is None else record.state,
            "normalized_outcome": None if record is None else record.normalized_outcome,
            "dispatch_count": 0 if record is None else record.dispatch_count,
            "terminal": False if record is None else record.terminal,
        }

    def _summary_send_times(
        self, task: Any, declarations: Any, records: Any, facts: DispatchFacts
    ) -> dict[str, Any] | None:
        """The ``verification_summary`` send-time map, keyed by child id.

        OD-6(ii): an intent-bearing child stores the exact provider send time
        observed at the send boundary (``null`` when not observed in-process or
        proven not sent).  The map sits beside ``children`` so each child
        entry keeps its shipped shape.  A stored value is never replaced, and
        a terminal task keeps exactly the map it already stores.
        """

        key = dispatch_projection.SEND_TIME_SUMMARY_KEY
        stored = task.verification_summary.get(key)
        stored = dict(stored) if isinstance(stored, dict) else None
        if task.state in TERMINAL_TASK_STATES:
            return stored
        times = dict(stored or {})
        phases = {child.child_id: child.phase for child in facts.children}
        for declaration, record in zip(declarations, records, strict=True):
            child_id = declaration["child_id"]
            if record is None or record.dispatch_intent is None:
                continue
            if isinstance(times.get(child_id), str):
                continue
            phase = phases.get(child_id, PHASE_SEND_UNCERTAIN)
            times[child_id] = (
                None
                if phase == dispatch_projection.PHASE_INTENT_RECORDED_NOT_SENT
                else self._provider_call_started_at.get(child_id)
            )
        return times or None

    @staticmethod
    def _entity_metadata_not_dispatched(
        declarations: Any, records: Any
    ) -> bool:
        """Whether an entity metadata sequence was verified with no dispatch.

        Scoped to entity metadata (V9); other verified no-dispatch children
        keep their shipped ``succeeded_verified`` projection.  This decides a
        stored terminal outcome, so HAMCP-181 PR1 (no producer changes) keeps
        it verbatim; tests prove it agrees with the shared (a) predicate.
        """

        return bool(declarations) and all(
            declaration["capability_id"]
            in dispatch_projection.ALREADY_PRESENT_CAPABILITY_IDENTITIES
            and record is not None
            and record.dispatch_intent is None
            and record.dispatch_count == 0
            and any(
                event.get("event_type") == "preflight_noop_verified"
                for event in record.events
            )
            for declaration, record in zip(declarations, records, strict=True)
        )

    def _project(self, plan: Any, task: Any) -> None:
        with self.children.public_projection_transaction():
            current = self.service._load_task(task.task_id)
            if current.state not in TERMINAL_TASK_STATES:
                self._project_locked(plan, current)
        if any(inverse_eligibility.markers(op) for op in plan.operations):
            self._settle_inverse_sequence_locks(task)

    def _enter_public_preflight(self, task: Any) -> Any:
        """Idempotently project pre-intent authority into schema-1 state."""

        with self.children.public_projection_transaction():
            current = self.service._load_task(task.task_id)
            if current.state == ExecutionTaskState.CREATED:
                self.service._record_task_event(
                    current,
                    "preflight_started",
                    new_state=ExecutionTaskState.PREFLIGHT,
                    changes={"started_at": self.service._timestamp()},
                )
                current = self.service._load_task(task.task_id)
            return current

    def _project_locked(
        self, plan: Any, task: Any, *, require_audit_complete: bool = False,
        save: bool = True,
    ) -> None:
        terminal_recovery = task.state in TERMINAL_TASK_STATES

        def terminal_event(
            event_type: str, *, new_state: ExecutionTaskState,
            changes: dict[str, Any], result_status: str = "success",
            error_code: str | None = None,
            failure_information: dict[str, Any] | None = None,
        ) -> None:
            if task.state in TERMINAL_TASK_STATES:
                # Reconcile a known child fault without rewriting terminal
                # task history. Exact persisted projection must already agree;
                # only unfinished plan projection/audit may be retried.
                if task.state != new_state or any(
                    getattr(task, key) != value
                    for key, value in changes.items() if key != "completed_at"
                ):
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                return
            self._remember_undelivered_tails(declarations, records)
            self.service._record_task_event(
                task, event_type, new_state=new_state, changes=changes,
                result_status=result_status, error_code=error_code,
                failure_information=failure_information,
            )
            # The terminal summary now stores every captured send time.
            for declaration in declarations:
                self._provider_call_started_at.pop(declaration["child_id"], None)

        declarations, records = self._validate_sequence_state(task)
        if terminal_recovery and not (
            all(record is not None and record.normalized_outcome == "succeeded_verified"
                for record in records)
            or any(record is not None and record.terminal
                   and record.normalized_outcome != "succeeded_verified"
                   for record in records)
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        task = self.service._load_task(task.task_id)
        for declaration, record in zip(declarations, records, strict=True):
            if record is not None:
                audited = self._audit_record_events(declaration, record)
                if require_audit_complete and not audited:
                    raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
                self._project_dispatch(task, record, declaration)
                task = self.service._load_task(task.task_id)
        outcomes = [None if item is None else item.normalized_outcome for item in records]
        completed = [
            declarations[index]["operation_id"]
            for index, outcome in enumerate(outcomes)
            if outcome == "succeeded_verified"
        ]
        facts = self.dispatch_facts_for_task(
            task,
            declarations=declarations,
            records={
                declaration["child_id"]: record
                for declaration, record in zip(declarations, records, strict=True)
            },
        )
        child_projection = [
            self._child_projection_entry(declaration, record)
            for declaration, record in zip(declarations, records, strict=True)
        ]
        summary = {
            **task.verification_summary,
            "f3_model": F3_RUNTIME_MODEL,
            "sequence_hash": task.legacy_projection["sequence_hash"],
            "completed_operation_ids": completed,
            "children": child_projection,
        }
        send_times = self._summary_send_times(task, declarations, records, facts)
        if send_times is not None:
            summary[dispatch_projection.SEND_TIME_SUMMARY_KEY] = send_times
        if all(outcome == "succeeded_verified" for outcome in outcomes):
            # T2 (a): every child verified with no dispatch.  A terminal
            # task written before PR2 keeps its stored outcome verbatim.
            not_dispatched = self._entity_metadata_not_dispatched(
                declarations, records
            ) or (
                facts.already_present
                and (
                    not terminal_recovery
                    or task.terminal_outcome == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                )
            )
            terminal_outcome = (
                ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                if not_dispatched
                else "succeeded_verified"
            )
            verified_summary = {**summary, "status": "verified"}
            if not_dispatched:
                verified_summary.update(
                    {
                        "outcome_code": terminal_outcome,
                        "dispatch_performed": False,
                        "result_text": ENTITY_METADATA_NOT_DISPATCHED_TEXT,
                    }
                )
            if task.state == ExecutionTaskState.DISPATCHING:
                self.service._record_task_event(
                    task, "observation_completed", new_state=ExecutionTaskState.OBSERVING,
                    changes={"verification_summary": summary},
                )
                task = self.service._load_task(task.task_id)
            if task.state == ExecutionTaskState.OBSERVING:
                self.service._record_task_event(
                    task, "verification_started", new_state=ExecutionTaskState.VERIFYING,
                    changes={"verification_summary": summary},
                )
                task = self.service._load_task(task.task_id)
            terminal_event(
                (
                    ENTITY_METADATA_NOT_DISPATCHED_EVENT
                    if not_dispatched
                    else "task_completed"
                ),
                new_state=ExecutionTaskState.SUCCEEDED_VERIFIED,
                changes={
                    "completed_at": self.service._timestamp(),
                    "terminal_outcome": terminal_outcome,
                    "verification_summary": verified_summary,
                },
            )
            plan.status = PlanStatus.APPLIED
            plan.applied_at = (
                task.completed_at if terminal_recovery else self.service._timestamp()
            )
            plan.execution_outcome = terminal_outcome
        else:
            active = next(
                (item for item in records if item is not None and not item.terminal), None
            )
            failed_index = next(
                (index for index, item in enumerate(records) if item is not None and item.terminal and item.normalized_outcome != "succeeded_verified"),
                None,
            )
            if active is not None:
                if not any(
                    item is not None and item.dispatch_intent is not None
                    for item in records
                ):
                    # Preflight progress is not evidence of dispatch. In
                    # particular, do not replace the approved plan status
                    # while its owner awaits Core authority before consuming
                    # approval. Terminal outcomes are still projected below.
                    return
                if task.state == ExecutionTaskState.DISPATCHING:
                    self.service._record_task_event(
                        task, "observation_pending", new_state=ExecutionTaskState.OBSERVING,
                        changes={"verification_summary": {**summary, "status": "pending"}},
                    )
                plan.status = PlanStatus.VERIFICATION_REQUIRED
                plan.execution_outcome = "observing"
            elif failed_index is not None:
                failed = records[failed_index]
                assert failed is not None
                if _operator_cancelled(failed) and all(
                    item is None or item.dispatch_intent is None
                    for item in records
                ):
                    # O3: a durable operator cancel projects exactly as the
                    # cancel call does, including after a restart between
                    # the child cancel and the public event.
                    terminal_event(
                        "task_cancelled_pre_dispatch",
                        new_state=ExecutionTaskState.CANCELLED_PRE_DISPATCH,
                        changes={
                            "completed_at": self.service._timestamp(),
                            "terminal_outcome": "cancelled_pre_dispatch",
                        },
                    )
                    return
                if not completed and failed.dispatch_intent is None:
                    # HAMCP-249 (reporting only): name the refusal on the
                    # parent, its lifecycle event and the add-on log.  A task
                    # already terminal keeps exactly what it stores.
                    reason = self._refusal_reason(
                        declarations[failed_index], failed
                    ) or pre_dispatch_reasons.unknown_legacy(
                        declarations[failed_index]
                    )
                    failed_changes: dict[str, Any] = {
                        "completed_at": self.service._timestamp(),
                        "terminal_outcome": "failed_pre_dispatch",
                        "verification_summary": summary,
                    }
                    # The summary spreads the stored one, so recovery keeps a
                    # persisted reason and never adds one to a legacy task.
                    if not terminal_recovery:
                        summary[pre_dispatch_reasons.SUMMARY_KEY] = reason
                        failed_changes["last_error"] = {
                            "error_code": reason["error_code"],
                            "failure_category": reason["check"],
                            "failure_information": reason,
                        }
                    terminal_event(
                        "preflight_failed", new_state=ExecutionTaskState.FAILED_PRE_DISPATCH,
                        changes=failed_changes,
                        result_status="failure",
                        error_code=reason["error_code"],
                        failure_information=reason,
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = "failed_pre_dispatch"
                elif not completed and failed.normalized_outcome != "manual_review_required":
                    if task.state == ExecutionTaskState.PREFLIGHT:
                        self.service._record_task_event(
                            task, "dispatch_history_recovered",
                            new_state=ExecutionTaskState.DISPATCHING,
                            changes={},
                        )
                        task = self.service._load_task(task.task_id)
                    # T2 (b): every intent proven not sent (P-proof codes
                    # only).  The coarse state stays failed_post_dispatch; a
                    # terminal task written before PR2 keeps its outcome.
                    not_sent = facts.not_sent and (
                        not terminal_recovery
                        or task.terminal_outcome == dispatch_projection.NOT_SENT_OUTCOME
                    )
                    failed_summary = {**summary, "status": "failed_post_dispatch"}
                    terminal_outcome = "failed_post_dispatch"
                    if not_sent:
                        terminal_outcome = dispatch_projection.NOT_SENT_OUTCOME
                        failed_summary.update(
                            {
                                "outcome_code": terminal_outcome,
                                "dispatch_performed": False,
                                (
                                    dispatch_projection.SETTER_CALL_NOT_SENT
                                    if facts.setter_not_sent
                                    else PROVIDER_CALL_NOT_SENT
                                ): True,
                                "result_text": dispatch_projection.NOT_SENT_TEXT,
                            }
                        )
                    terminal_event(
                        "task_failed_post_dispatch",
                        new_state=ExecutionTaskState.FAILED_POST_DISPATCH,
                        changes={
                            "completed_at": self.service._timestamp(),
                            "terminal_outcome": terminal_outcome,
                            "verification_summary": failed_summary,
                        },
                        result_status="failure",
                    )
                    plan.status = PlanStatus.FAILED
                    plan.execution_outcome = terminal_outcome
                else:
                    if task.state == ExecutionTaskState.PREFLIGHT:
                        self.service._record_task_event(
                            task, "dispatch_history_recovered", new_state=ExecutionTaskState.DISPATCHING,
                            changes={},
                        )
                        task = self.service._load_task(task.task_id)
                    # HAMCP-249 (reporting only): a later child refused before
                    # dispatch after an earlier child completed is named on
                    # the parent, on its own child refusal event and log.
                    # The parent stays manual_review_required; nothing about
                    # the completed child or dispatch counts changes.
                    reason = self._refusal_reason(
                        declarations[failed_index], failed
                    )
                    manual_changes: dict[str, Any] = {
                        "completed_at": self.service._timestamp(),
                        "terminal_outcome": "manual_review_required",
                        "manual_review_reason": "f3_sequence_incomplete",
                        "verification_summary": {**summary, "status": "manual_review_required"},
                    }
                    if reason is not None and not terminal_recovery:
                        last_error = {
                            "error_code": reason["error_code"],
                            "failure_category": reason["check"],
                            "failure_information": reason,
                        }
                        manual_changes["verification_summary"][
                            pre_dispatch_reasons.SUMMARY_KEY
                        ] = reason
                        manual_changes["last_error"] = last_error
                        if not any(
                            event.event_type == pre_dispatch_reasons.CHILD_PREFLIGHT_FAILED_EVENT
                            for event in task.events
                        ):
                            self.service._record_task_event(
                                task, pre_dispatch_reasons.CHILD_PREFLIGHT_FAILED_EVENT,
                                changes={"last_error": last_error},
                                result_status="failure",
                                error_code=reason["error_code"],
                                failure_information=reason,
                            )
                            task = self.service._load_task(task.task_id)
                    terminal_event(
                        "manual_review_required",
                        new_state=ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
                        changes=manual_changes,
                        result_status="partial",
                        error_code=None if reason is None else reason["error_code"],
                        failure_information=reason,
                    )
                    plan.status = PlanStatus.VERIFICATION_FAILED
                    plan.execution_outcome = "manual_review_required"
        if plan.contract_version == 2:
            by_id = {item["operation_id"]: item for item in child_projection}
            verified_at: list[str] = []
            for operation in plan.operations:
                child = by_id[operation.operation_id]
                if child["normalized_outcome"] == "succeeded_verified":
                    operation.execution_status = StepExecutionStatus.APPLIED_VERIFIED
                    record = self.children.get(child["child_execution_id"])
                    operation.post_apply_fingerprint = record.evidence.get(
                        "resulting_state_fingerprint"
                    )
                    operation.snapshot = operation.snapshot or None
                    # HAMCP-214: the operation verification is the child's
                    # recorded verification, never a separate check.
                    checked_at = _verification_checked_at(record)
                    operation.verification = ChangeVerification(
                        status="verified",
                        checked_at=checked_at,
                        desired_fingerprint=_desired_state_fingerprint(operation),
                        actual_fingerprint=operation.post_apply_fingerprint,
                    )
                    if checked_at is not None:
                        verified_at.append(checked_at)
                elif child["normalized_outcome"] is not None:
                    operation.execution_status = StepExecutionStatus.FAILED
            if plan.operations and all(
                by_id[operation.operation_id]["normalized_outcome"]
                == "succeeded_verified"
                for operation in plan.operations
            ):
                # HAMCP-214: a succeeded_verified task shows the plan
                # verified.  A single fingerprint exists only for one
                # operation; a multi-operation plan keeps both fingerprints
                # per operation and none at plan level.
                single = plan.operations[0] if len(plan.operations) == 1 else None
                plan.post_apply_fingerprint = (
                    single.post_apply_fingerprint if single is not None else None
                )
                plan.verification = ChangeVerification(
                    status="verified",
                    checked_at=max(verified_at) if verified_at else None,
                    desired_fingerprint=(
                        single.verification.desired_fingerprint
                        if single is not None
                        else None
                    ),
                    actual_fingerprint=plan.post_apply_fingerprint,
                )
            self._project_rollback_availability(
                plan,
                task,
                {
                    declaration["operation_id"]: record
                    for declaration, record in zip(declarations, records, strict=True)
                },
            )
        if save:
            self.service._save(plan)

    def _project_rollback_availability(
        self, plan: Any, task: Any, records: dict[str, Any]
    ) -> None:
        """HAMCP-214: replace the creation placeholder once the task is final.

        Display only: ``rollback_change`` re-derives admission and reads live
        state, so ``available`` means only that its leading conditions hold.
        Only the untouched placeholder is replaced; a rollback request or any
        later status is never rewritten.
        """

        from ..governance.configuration_eligibility import bound_proof

        if (
            plan.rollback.request_id is not None
            or plan.rollback.status != "unavailable_for_configuration_plan"
        ):
            return
        task = self.service._load_task(task.task_id)
        if task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            return
        forward = bound_proof(plan.operations)
        if forward is not None and forward["kind"] == "caller_owned_retry":
            # The garage inverse has its own bundle admission; unchanged.
            return
        operations = [
            (operation, records.get(operation.operation_id))
            for operation in plan.operations
        ]

        def dispatched_once(record: Any) -> bool:
            return bool(
                record is not None
                and record.terminal
                and record.normalized_outcome == "succeeded_verified"
                and record.dispatch_intent is not None
                and record.dispatch_count == 1
            )

        if any(
            operation.resource_type == LABEL_RESOURCE_TYPE
            for operation in plan.operations
        ):
            available, status = False, label_registry_planning.ROLLBACK_NOT_SUPPORTED
        elif any(
            operation.resource_type in AVAILABILITY_EXPOSURE_RESOURCE_TYPES
            for operation in plan.operations
        ):
            available = any(dispatched_once(record) for _, record in operations)
            status = None
        elif any(
            operation.action == CONFIGURATION_DELETE_ACTION
            for operation in plan.operations
        ):
            available = any(
                dispatched_once(record)
                and _recreate_eligible(operation)
                for operation, record in operations
            )
            status = None
        elif any(
            operation.resource_type
            in (
                ENTITY_METADATA_RESOURCE_TYPE,
                dashboard_metadata_contract.RESOURCE_TYPE,
                scene_configuration_contract.RESOURCE_TYPE,
            )
            for operation in plan.operations
        ):
            available = bool(
                len(operations) == 1
                and task.state == ExecutionTaskState.SUCCEEDED_VERIFIED
                and task.terminal_outcome == "succeeded_verified"
                and dispatched_once(operations[0][1])
            )
            status = None
        else:
            available = any(
                operation.action == "update"
                and operation.current_config is not None
                and record is not None
                and record.normalized_outcome == "succeeded_verified"
                and record.evidence.get("resulting_state_fingerprint") is not None
                for operation, record in operations
            )
            status = None
            if not available and _created_object_rollback_plan(plan):
                # HAMCP-298 §3.4.4: display only; rollback_change re-derives
                # admission and ownership from live state.
                candidates, _excluded = self._created_object_candidates(
                    plan, task
                )
                available = bool(candidates)
            if not available and all(
                operation.action == "create" for operation in plan.operations
            ):
                status = "unavailable_for_create"
        plan.rollback.available = available
        plan.rollback.status = status or (
            "available_pending_current_state_check"
            if available
            else "unavailable_no_verified_dispatched_change"
        )

    async def apply(self, plan: Any, expected_plan_hash: str) -> dict[str, Any]:
        if not self.readiness_state()["execution_ready"]:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        try:
            return await self._apply_recording_faults(plan, expected_plan_hash)
        except BaseException:
            # After the fault rules: they record a failed write only while the
            # runtime is still ready, and that fault must outlive this one.
            self._publish_after_a_stop(plan.plan_id)
            raise

    async def _apply_recording_faults(
        self, plan: Any, expected_plan_hash: str
    ) -> dict[str, Any]:
        try:
            return await self._apply(plan, expected_plan_hash)
        except ExecutionRecordCorrupt:
            self._readiness_fault("storage_read")
            raise
        except (ExecutionStorageError, ExecutionTaskStorageError, LockStorageError):
            # A successful read audit cannot certify a failed durable write.
            # Keep this fault until runtime reconstruction; do not replay apply.
            self._readiness_fault("execution_storage")
            raise
        except GovernanceError as exc:
            if (exc.code == ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    and self.readiness_state()["execution_ready"]):
                self._readiness_fault("execution_storage")
            raise
        except DashboardFoundationError:
            # A deterministic per-plan/provider refusal is not evidence that
            # shared F3 execution storage failed. Preserve its exact failure.
            raise
        except Exception:
            # Adapter/provider refusals and unclassified failures are local to
            # this apply. Only the storage failures handled above establish a
            # persistent execution-storage fault. Preserve the original error;
            # do not turn a rejected plan into a restart-required global outage.
            raise

    def _refuse_unadmitted_entry(self, plan: Any) -> None:
        """HAMCP-155 M3 / HAMCP-165: refuse an unadmitted first apply.

        The union of both entry checks.  Every dormant (unsigned) profile the
        plan needs, keyed by resource type (labels and both HAMCP-069B types)
        or, for a contract-v2 plan, by F3 capability identity (deletion and
        both HAMCP-069B types), must be currently admitted by Core.  A refusal
        happens before the plan, task, child, manifest or lock stores change
        and before any Home Assistant request.  The dispatch-time gates
        (``_UnsignedProfileAdmissionAdapter`` and the delete adapter's own
        admission) still apply afterwards.
        """

        codes = {
            profile: _unsigned_profile_refusal(self.core_runtime, (profile,))
            for profile in _unsigned_profiles(plan)
        }
        if plan.contract_version == 2:
            for profile in f3_entry_admission_profiles(
                _configuration_capability(operation)
                for operation in plan.operations
            ):
                if profile not in codes:
                    codes[profile] = (
                        None
                        if self._core_admits_profile(profile)
                        else UNSIGNED_PROFILE_PENDING_ADMISSION
                    )
        for profile, code in sorted(codes.items()):
            if code is not None:
                raise GovernanceError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    details={
                        "reason": code,
                        "reason_code": code,
                        "core_capability": profile,
                        "execution_state_persisted": False,
                        "provider_dispatch_occurred": False,
                    },
                )

    def _refuse_core_recovery_window(self) -> None:
        """HAMCP-742: refuse an apply inside an open Core restart window.

        Reads in that window refuse with the retryable
        ``core_authority_recovering`` (HAMCP-498).  An apply that passed entry
        there used to create its task and fail preflight, leaving the plan
        unappliable.  This refusal comes after the entry admission check (a
        pending signed admission keeps precedence, as for reads) and before
        the task, child, manifest or lock stores change.  A projection that
        cannot be read adds no refusal: the existing gates still decide.
        """

        window = _open_core_recovery_window(self.core_runtime)
        if window:
            raise GovernanceError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                details={**window, "execution_state_persisted": False},
                retryable=True,
            )

    def _core_is_away(self, declaration: dict[str, Any]) -> bool:
        """Whether a sent child's readback has no Core authority to wait for.

        For every operation that is an open Core restart window. HAMCP-732: a
        governed Core restart takes its own authority away, so for that one
        operation it is any unavailable authority. Doubt adds no wait.
        """

        if _open_core_recovery_window(self.core_runtime):
            return True
        if declaration["capability_id"] != _CORE_RESTART_CAPABILITY:
            return False
        try:
            return (
                self.core_runtime.route_status(_CORE_RESTART_REQUIREMENTS)[
                    "available"
                ]
                is False
            )
        except Exception:  # noqa: BLE001 - also without a Core runtime
            return False

    def _waits_for_core(
        self, declaration: dict[str, Any], record: Any, *, now: datetime
    ) -> bool:
        """HAMCP-797: whether a sent child's readback waits for Core.

        While Core is away that read has no authority. A family that still
        gets one final read after its evidence deadline waits until the
        window closes; any other waits up to that deadline.
        """

        if not (
            record is not None
            and not record.terminal
            and record.dispatch_intent is not None
            and self._core_is_away(declaration)
            and (
                now
                < parse_timestamp(
                    record.dispatch_intent["evidence_deadline"],
                    field_name="evidence_deadline",
                )
                or self._terminal_parent_readback_family(declaration, record)
            )
        ):
            return False
        try:
            # HAMCP-898: no read is left for a plan of the retired provider,
            # so there is nothing it could wait for.
            return _ha_mcp_plan_reason(
                self.service._load_for_projection(declaration["plan_id"])
            ) is None
        except Exception:  # noqa: BLE001 - doubt changes nothing: it waits
            return True

    def _unsent_waits_for_core(self, plan: Any, task: Any) -> bool:
        """HAMCP-742/797: whether an unsent child's recovery waits for Core.

        Inside an open Core restart window nothing is prepared or sent. A
        child that is not covered here has something else to be done or
        reported first: another policy version, or a plan Core does not admit.
        """

        return bool(
            _open_core_recovery_window(self.core_runtime)
            and not _historical_policy(plan)
            and (not self._pre_intent_task(task) or self._entry_admitted(plan))
        )

    def _still_waits(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> bool:
        """HAMCP-797: whether recovery would only leave this child waiting.

        Reads only, by the decisions recovery itself uses. Only such a child
        may be passed by the active cursor without another look. Doubt is no.
        """

        try:
            record = self.children.get(declaration["child_id"])
            if self._active_recovery_mode(record) != _RECOVERY_MODE_PRE_INTENT:
                # HAMCP-898: a plan of the retired provider is never read, so
                # recovery settles it without Core. Checked here as well: for
                # a plan that cannot be loaded ``_waits_for_core`` says "it
                # waits", and the cursor must not pass such a child.
                return self._waits_for_core(
                    declaration, record, now=now
                ) and _ha_mcp_plan_reason(
                    self.service._load_for_projection(declaration["plan_id"])
                ) is None
            plan = self.service._load_for_projection(declaration["plan_id"])
            if _ha_mcp_plan_reason(plan) is not None:
                return False
            task = self.service._load_task(declaration["public_task_id"])
            return self._unsent_waits_for_core(
                plan, task
            ) and not self._terminate_expired_pre_intent(
                declaration, now=now, check_plan=plan
            )
        except Exception:  # noqa: BLE001 - recovery itself reports the fault
            return False

    async def _all_still_wait(
        self,
        declarations: tuple[dict[str, Any], ...],
        *,
        now: datetime,
        stop: Callable[[], bool],
    ) -> bool:
        """Whether every child still waits; one not checked in time does not."""

        for declaration in declarations:
            if stop() or not self._still_waits(declaration, now=now):
                return False
            # Many waiters must not hold the event loop.
            await asyncio.sleep(0)
        return True

    def _refuse_sent_task_in_window(
        self, task: Any, *, waiting: bool = False
    ) -> None:
        """HAMCP-797: the retryable window refusal for a task already sent.

        What was sent becomes public first, so the refusal hides nothing.
        ``waiting``: its child waits for Core, with or without a window.
        """

        window = _open_core_recovery_window(self.core_runtime)
        if not window:
            if not waiting:
                return
            window = {
                "reason": "core_authority_recovering",
                "reason_code": "core_authority_recovering",
            }
        self._publish_task_intents(task.task_id, skip_locked=False)
        facts = self.dispatch_facts_for_task(self.service._load_task(task.task_id))
        raise GovernanceError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            details={
                **window,
                "execution_state_persisted": True,
                "provider_dispatch_occurred": facts.provider_dispatch_occurred,
            },
            retryable=True,
        )

    def _refuse_sent_reapply_in_window(self, task: Any) -> None:
        """Refuse a re-apply whose next step has to wait for Core."""

        if task.state in TERMINAL_TASK_STATES:
            return
        for declaration in self.children.declarations_for_task(task.task_id):
            record = self.children.get(declaration["child_id"])
            if record is not None and record.terminal:
                if record.normalized_outcome != "succeeded_verified":
                    return
                continue
            if record is None or record.dispatch_intent is None:
                self._refuse_sent_task_in_window(task)
            elif self._waits_for_core(
                declaration, record, now=self.service.now()
            ):
                self._refuse_sent_task_in_window(task, waiting=True)
            return

    def _from_waiter_resume(self, phase: str, candidates: Any) -> tuple[Any, ...]:
        """The candidates, starting where this phase stopped among waiters."""

        resume = self._waiter_resume.pop(phase, None)
        for index, (declaration, _record) in enumerate(candidates):
            if declaration["child_id"] == resume:
                return (*candidates[index:], *candidates[:index])
        return tuple(candidates)

    def _set_waiters_aside(
        self,
        candidates: tuple[Any, ...],
        *,
        now: datetime,
        stop: Callable[[], bool],
    ) -> tuple[tuple[Any, ...], tuple[str, ...]]:
        """Split fresh sent children into (ready to read, waiting for Core).

        Waiting children take no checkpoint slot and no transition. Children
        not looked at are in neither part, so the cursor cannot pass them.
        """

        ready: set[str] = set()
        waiting: list[str] = []
        for declaration, record in self._from_waiter_resume("sent", candidates):
            if waiting and (len(waiting) >= CORE_WAITER_LIMIT or stop()):
                self._waiter_resume["sent"] = declaration["child_id"]
                break
            if self._waits_for_core(declaration, record, now=now):
                waiting.append(declaration["child_id"])
            else:
                ready.add(declaration["child_id"])
        return (
            tuple(item for item in candidates if item[0]["child_id"] in ready),
            tuple(waiting),
        )

    def _pre_intent_task(self, task: Any) -> bool:
        """Whether no child of ``task`` holds a durable dispatch intent."""

        for declaration in self.children.declarations_for_task(task.task_id):
            record = self.children.get(declaration["child_id"])
            if record is not None and record.dispatch_intent is not None:
                return False
        return True

    def _entry_admitted(self, plan: Any) -> bool:
        try:
            self._refuse_unadmitted_entry(plan)
        except GovernanceError:
            return False
        return True

    def _core_admits_profile(self, profile: str) -> bool:
        """Whether Core currently admits ``profile``; any doubt is refusal."""

        core = self.core_runtime
        if core is None:
            return False
        try:
            return core.route_status((profile,)).get("available") is True
        except Exception:
            return False

    async def _apply(self, plan: Any, expected_plan_hash: str) -> dict[str, Any]:
        existing = self.service.task_repository.get_for_plan(plan.plan_id)
        if existing is None:
            _refuse_ha_mcp_plan(plan)
            self._refuse_unadmitted_entry(plan)
            self._refuse_core_recovery_window()
            try:
                task, prepared, requests = await self._initialize(
                    plan, expected_plan_hash
                )
            except (ExecutionStorageError, ExecutionTaskStorageError) as exc:
                winner = self.service.task_repository.get_for_plan(plan.plan_id)
                if (
                    winner is None
                    or winner.plan_hash != self.service.plan_hash(plan)
                    or winner.legacy_projection.get("execution_authority")
                    != F3_EXECUTION_AUTHORITY
                ):
                    self._readiness_fault(
                        "storage_read" if isinstance(exc, ExecutionRecordCorrupt)
                        else "execution_storage"
                    )
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    ) from None
                existing = winner
                task = winner
                self._refuse_sent_reapply_in_window(task)
                prepared, requests = await self._load_prepared(plan, task)
        else:
            task = existing
            if task.plan_hash != self.service.plan_hash(plan):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            # HAMCP-184 F-01: a re-apply carries the same caller-intent guard
            # as the first apply and the legacy path, before any state change.
            if not expected_plan_hash or expected_plan_hash != task.plan_hash:
                raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
            # HAMCP-898: a finished task returns its recorded result; an open
            # one is refused here, and recovery ends it without a send or read.
            if task.state not in TERMINAL_TASK_STATES:
                _refuse_ha_mcp_plan(plan)
            elif _ha_mcp_plan_reason(plan) is not None:
                return self.service._terminal_task_apply_result(task, plan)
            # HAMCP-232/145 M1: a retained task with no dispatch intent is
            # refused like a first apply, before preparation, preflight or
            # any store changes.  A terminal task still returns its recorded
            # result; a task with a durable intent keeps its recovery path.
            if task.state not in TERMINAL_TASK_STATES and self._pre_intent_task(task):
                self._refuse_unadmitted_entry(plan)
                self._refuse_core_recovery_window()
            self._refuse_sent_reapply_in_window(task)
            prepared, requests = await self._load_prepared(plan, task)
        task = self._enter_public_preflight(task)
        if task.state in TERMINAL_TASK_STATES:
            return self.service._terminal_task_apply_result(task, plan)
        self.service._active_task_ids_by_plan[plan.plan_id] = task.task_id
        joined_active_execution = False
        try:
            declarations, _records = self._validate_sequence_state(task)
            for declaration, operation in zip(declarations, prepared, strict=True):
                record = self.children.get(declaration["child_id"])
                if record is not None and record.terminal:
                    if record.normalized_outcome != "succeeded_verified":
                        break
                    continue
                # HAMCP-797: a sent child gets the sweep's one final read, also
                # after its evidence deadline; it can never send again.
                result = await self._execute_child(
                    plan,
                    task,
                    declaration,
                    operation,
                    requests,
                    readback_only=bool(
                        record is not None
                        and record.dispatch_intent is not None
                        and self._terminal_parent_readback_family(
                            declaration, record, plan
                        )
                    ),
                )
                if result.duplicate_execution:
                    self._emit_f3_audit_event(
                        {
                            "event_type": "duplicate_apply_prevented",
                            "task_id": declaration["child_id"],
                        }
                    )
                if result.duplicate_execution and not result.terminal:
                    joined_active_execution = True
                    break
                if not result.terminal or result.outcome != "succeeded_verified":
                    break
            plan = self.service._load(plan.plan_id)
            task = self.service._load_task(task.task_id)
            if not joined_active_execution:
                self._project(plan, task)
        except PreIntentRetryRequired as exc:
            self._readiness_fault("recovery_child:" + declaration["child_id"])
            ended = exc.__cause__
            if isinstance(ended, GovernanceError):
                # HAMCP-912: this step was not sent because its authority
                # ended; an earlier step may have been.
                raise GovernanceError(
                    ended.code,
                    details={
                        "reason": exc.diagnostic_code,
                        "provider_dispatch_occurred": self.dispatch_facts_for_task(
                            self.service._load_task(task.task_id)
                        ).provider_dispatch_occurred,
                    },
                ) from None
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR,
                details={"reason": exc.diagnostic_code},
            ) from None
        finally:
            self.service._active_task_ids_by_plan.pop(plan.plan_id, None)
        task = self.service._load_task(task.task_id)
        plan = self.service._load(plan.plan_id)
        # HAMCP-181 S1-S3: one facts object for the top level, the
        # execution task and the nested plan.execution_task.
        facts = self.dispatch_facts_for_task(task)
        result = {
            "status": "applied" if task.state == ExecutionTaskState.SUCCEEDED_VERIFIED else "accepted",
            "task_id": task.task_id,
            "task_state": task.state.value,
            "task_reused": existing is not None,
            "provider_dispatch_occurred": facts.provider_dispatch_occurred,
            "redispatch_performed": False,
            "execution_task": self.public_task_facts(
                self.service._public_task(task), task, facts
            ),
            "plan": self.service._public(
                plan, include_configs=False, dispatch_facts=facts
            ),
        }
        result.update(facts.public_fields())
        refusal = self.pre_dispatch_refusal(task)
        if refusal is not None:
            result[pre_dispatch_reasons.SUMMARY_KEY] = refusal
        if facts.not_sent and facts.setter_not_sent:
            result.update(SETTER_NOT_SENT_FIELDS)
            result["execution_task"] = {
                **result["execution_task"], **SETTER_NOT_SENT_FIELDS
            }
        scope = self.scene_scope_fields(task)
        if scope:
            result.update(scope)
            result["execution_task"] = {**result["execution_task"], **scope}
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

    def _operational_authority(self, operation: Any) -> OperationalAuthoritySnapshot:
        declaration = self.children.declaration(operation.child_execution_id)
        task = self.service.task_repository.get(operation.public_task_id)
        runtime = self.children.runtime(operation.child_execution_id)
        if task is None:
            raise ValueError("public task is missing")
        reference = runtime["approval_consumption_reference"]
        audit_state = (
            {} if self.service.audit is None else self.service.audit.state()
        )
        audit_healthy = bool(
            audit_state.get("target_configured")
            and audit_state.get("write_failures") == 0
        )
        return OperationalAuthoritySnapshot(
            plan_id=declaration["plan_id"],
            plan_hash=declaration["plan_hash"],
            public_task_id=declaration["public_task_id"],
            child_execution_id=declaration["child_id"],
            active_child_execution_id=declaration["child_id"],
            operation=operation.operation,
            target_type=declaration["target_type"],
            target_id=declaration["target_id"],
            prepared_authority_model=OPERATIONAL_PREPARED_AUTHORITY_MODEL,
            prepared_operation_hash=declaration["prepared_operation_hash"],
            policy_decision_hash=operation.policy_decision_hash,
            approval_bundle_hash=declaration["approval_bundle_hash"],
            authorization_evidence_status=(
                "valid" if reference is None or reference.get("plan_hash") == declaration["plan_hash"] else "invalid"
            ),
            elevated_acknowledgement_bound=(
                operation.policy_class != "elevated_admin"
                or (
                    "elevated_risk_acknowledgement"
                    not in (
                        task.approval_reference.get(
                            "required_acknowledgements"
                        )
                        or []
                    )
                )
                or task.approval_reference.get("same_principal_confirmed")
                is True
            ),
            governance_storage_status="healthy",
            audit_storage_status=("healthy" if audit_healthy else "unavailable"),
            execution_task_storage_status="healthy",
            f3_execution_storage_status="healthy",
            f3_lock_storage_status="healthy",
            restart_reconciliation_compatible=True,
        )

    async def cancel(self, task: Any) -> dict[str, Any]:
        with self.children.public_projection_transaction():
            current = self.service._load_task(task.task_id)
            return await self._cancel_locked(current)

    def _cancel_recorded(self, task_id: str) -> bool:
        """Return whether durable state records a pre-intent cancel (O3)."""

        current = self.service.task_repository.get(task_id)
        if (
            current is not None
            and current.state == ExecutionTaskState.CANCELLED_PRE_DISPATCH
        ):
            return True
        return any(
            _operator_cancelled(self.children.get(item["child_id"]))
            for item in self.children.declarations_for_task(task_id)
        )

    def _cancel_refusal(self, task: Any) -> GovernanceError:
        facts = self.dispatch_facts_for_task(task)
        details = {"task_id": task.task_id, "task_state": task.state.value}
        details.update(facts.public_fields())
        return GovernanceError(
            ErrorCode.CANCELLATION_NOT_PERMITTED_AFTER_DISPATCH,
            self.service.cancel_refusal_message(facts),
            details=details,
        )

    async def _cancel_locked(self, task: Any) -> dict[str, Any]:
        declarations = self.children.declarations_for_task(task.task_id)
        records = [self.children.get(item["child_id"]) for item in declarations]
        if task.state not in {
            ExecutionTaskState.CREATED,
            ExecutionTaskState.PREFLIGHT,
        } or any(
            item is not None and item.dispatch_intent is not None
            for item in records
        ):
            # The refusal decision above stays on stored intent; the shared
            # facts only describe the refusal (HAMCP-181 S11, display only).
            raise self._cancel_refusal(task)
        plan = self.service._load(task.plan_id)
        # Only the first unresolved child can be active in an ordered sequence.
        # Materializing that exact child before cancellation closes the race in
        # which another process might otherwise create it after a public-only
        # cancellation record.  O3: the durable child cancel is written before
        # any provider contact; an existing record is cancelled directly and a
        # missing one is materialized from the stored declaration identity.
        for index, (declaration, record) in enumerate(
            zip(declarations, records, strict=True)
        ):
            if record is not None and record.terminal:
                if record.normalized_outcome == "succeeded_verified":
                    continue
                break
            identity = ExecutionIdentity(
                task_id=declaration["child_id"],
                plan_id=plan.plan_id,
                attempt_id=declaration["attempt_id"],
                request_id=declaration["request_id"],
                owner_id=f"cancel-{uuid.uuid4().hex}",
            )
            if record is None:
                prepared, _requests = await self._load_prepared(
                    plan, task, cancel_only=True
                )
                operation = prepared[index]
                try:
                    self.children.claim(
                        identity=identity,
                        prepared=operation,
                        timing=ExecutorTiming(
                            int(getattr(operation, "evidence_deadline_seconds", 120)),
                            120,
                            32,
                            32,
                        ),
                        now=self.service.now(),
                    )
                except DuplicateExecutionActive:
                    pass
            with self._audit_wait_refusal():
                cancelled = self.children.cancel(
                    declaration["child_id"],
                    now=self.service.now(),
                    diagnostic_codes=(OPERATOR_CANCEL_REASON,),
                )
            if not cancelled:
                raise self._cancel_refusal(task)
            break
        self._remember_undelivered_tails(
            declarations,
            [self.children.get(item["child_id"]) for item in declarations],
        )
        self.service._record_task_event(
            task,
            "task_cancelled_pre_dispatch",
            new_state=ExecutionTaskState.CANCELLED_PRE_DISPATCH,
            changes={
                "completed_at": self.service._timestamp(),
                "terminal_outcome": "cancelled_pre_dispatch",
            },
        )
        return {
            "status": "cancelled_pre_dispatch",
            "provider_dispatch_occurred": False,
            # The cancel path records locally and never contacts a provider.
            "provider_contacted": False,
            "task": self.service._public_task(task),
        }

    def _inverse_lock_context(self, child_id, *, health_data=None):
        """Bounded durable authority; no callback/cache is a retention receipt."""
        declaration = (self.children.declaration(child_id) if health_data is None
                       else health_data["envelopes"][child_id]["declaration"])
        task_id = declaration["public_task_id"]
        if health_data is not None and task_id in health_data["inverse_contexts"]:
            return health_data["inverse_contexts"][task_id]
        if health_data is None or health_data.get("plans") is None:
            plan = self.service._load_for_projection(declaration["plan_id"])
        else:
            plan = health_data["plans"].get(declaration["plan_id"])
            if plan is None:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_NOT_FOUND)
            # Service collection has validated safety, but projection failures
            # must never grant an inverse lock-retention context.
            if plan.policy_decision is not None:
                self.service._require_projection_policy_snapshot(plan)
        if not any(inverse_eligibility.markers(op) for op in plan.operations):
            if health_data is not None:
                health_data["inverse_contexts"][task_id] = None
            return None
        proof = inverse_eligibility.bound(plan)
        task = (self.service._load_task(task_id) if health_data is None
                else health_data["parents"][task_id])
        if (proof is None or task.plan_hash != self.service.plan_hash(plan)
                or task.legacy_projection.get("execution_authority") != F3_EXECUTION_AUTHORITY):
            raise LockOwnershipError("inverse sequence binding unavailable")
        declarations, records = self._validate_sequence_state(task, health_data=health_data)
        manifest = (self.children.manifest_for_task(task.task_id) if health_data is None
                    else health_data["manifests"][task.task_id])
        if (len(declarations) != len(plan.operations)
                or manifest["sequence_hash"] != task.legacy_projection.get("sequence_hash")):
            raise LockOwnershipError("inverse sequence manifest changed")
        for op, d, record in zip(plan.operations, declarations, records, strict=True):
            if (d["plan_hash"] != task.plan_hash or d["plan_id"] != plan.plan_id
                    or d["public_task_id"] != task.task_id
                    or d["request_id"] != task.execution_request_id
                    or d["operation_id"] != op.operation_id
                    or d["operation_dependency_ids"] != op.depends_on
                    or d["target_type"] != op.resource_type or d["target_id"] != op.target_id
                    or d["capability_id"] != f"update_{op.resource_type}_configuration"):
                raise LockOwnershipError("inverse child declaration changed")
            if record is not None and (
                    record.identity["task_id"] != d["child_id"]
                    or record.identity["plan_id"] != plan.plan_id
                    or record.identity["attempt_id"] != d["attempt_id"]
                    or record.identity["request_id"] != d["request_id"]
                    or record.prepared_operation_hash != d["prepared_operation_hash"]
                    or record.operation != d["capability_id"]
                    or record.target != {"target_type": op.resource_type, "target_id": op.target_id}):
                raise LockOwnershipError("inverse child receipt changed")
        result = plan, task, declarations, records
        if health_data is not None:
            health_data["inverse_contexts"][task_id] = result
        return result

    def _missing_sources(self, declaration: dict[str, Any]) -> frozenset[str]:
        """HAMCP-797: which of a child's plan and parent task are proven gone.

        "Not found" is no proof: an earlier read may have quarantined a
        corrupt plan. Only the inspection reads tell a missing file from a
        damaged one, and anything damaged or unreadable raises here.
        """

        missing = set()
        plan_id = declaration["plan_id"]
        try:
            if self.service.repository.read_for_inspection(plan_id) is None:
                missing.add("plan")
        except ChangePlanStorageError as exc:
            raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc
        tasks = self.service.task_repository
        try:
            if (
                tasks.read_for_inspection(declaration["public_task_id"]) is None
                and tasks.plan_task_for_inspection(plan_id) is None
            ):
                missing.add("task")
        except ExecutionTaskStorageError as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        return frozenset(missing)

    def _proven_missing(self, declaration: dict[str, Any]) -> frozenset[str]:
        """``_missing_sources``, where a damaged source proves nothing."""

        try:
            return self._missing_sources(declaration)
        except GovernanceError:
            return frozenset()

    def absence_is_proven(
        self, kind: str, record_id: str, *, plan_id: str | None = None
    ) -> bool:
        """HAMCP-878: whether a record that was not found is really not there.

        The lookups use ``Path.glob``, which takes a folder that cannot be
        listed for an empty one. Here that proves nothing, and neither does a
        name that is there after all, also a link that leads nowhere. The
        start makes these folders, so one that is gone proves nothing either.
        """

        plans, tasks = self.service.repository, self.service.task_repository
        if kind == "change_plan":
            places = [
                (plans.root, f"{record_id}.json"),
                (plans.operational_root, f"{record_id}.json"),
                (plans.quarantine, f"{record_id}.*.corrupt"),
                (plans.operational_quarantine, f"{record_id}.*.corrupt"),
            ]
        else:
            places = [
                (tasks.root, f"*.{record_id}.json"),
                (tasks.quarantine, f"*.{record_id}.*.corrupt"),
            ]
            if plan_id is not None:
                places += [
                    (tasks.root, f"{plan_id}.*.json"),
                    (tasks.quarantine, f"{plan_id}.*.corrupt"),
                ]
        try:
            return not any(listed_names(*place) for place in places)
        except OSError:
            return False

    def _stored_records_are_alone(
        self, declaration: dict[str, Any], missing: frozenset[str]
    ) -> bool:
        """HAMCP-878: each record that is still stored is there exactly once.

        A plan has one name in the two plan folders; a copy of it in quarantine
        does not matter, as for a start. The task's file is the only one for
        this task and this plan, and there is no damaged copy: with one a start
        takes the change for damaged. A folder that cannot be listed proves
        nothing.
        """

        plans, tasks = self.service.repository, self.service.task_repository
        plan_id, task_id = declaration["plan_id"], declaration["public_task_id"]
        plan_name, task_name = f"{plan_id}.json", f"{plan_id}.{task_id}.json"
        try:
            if "plan" not in missing and [
                *listed_names(plans.root, plan_name),
                *listed_names(plans.operational_root, plan_name),
            ] != [plan_name]:
                return False
            return "task" in missing or (
                all(
                    listed_names(tasks.root, pattern) == [task_name]
                    for pattern in (f"{plan_id}.*.json", f"*.{task_id}.json")
                )
                and not any(
                    listed_names(tasks.quarantine, pattern)
                    for pattern in (
                        f"{plan_id}.*.corrupt", f"*.{task_id}.*.corrupt"
                    )
                )
            )
        except OSError:
            return False

    def _inverse_context_or_missing(
        self, child_id: str, *, health_data: Any = None
    ) -> tuple[Any, frozenset[str]]:
        """The undo context, or the proof that its plan or task is gone."""

        if (
            child_id in self.locks.set_aside_locks().steps
            and self.children.declaration(child_id)["capability_id"]
            in _TIMED_HOLD_CAPABILITIES
        ):
            # HAMCP-777: none of the five is ever a step of an undo.
            return None, frozenset()
        try:
            return (
                self._inverse_lock_context(child_id, health_data=health_data),
                frozenset(),
            )
        except GovernanceError as exc:
            if exc.code not in {
                ErrorCode.CHANGE_PLAN_NOT_FOUND,
                ErrorCode.EXECUTION_TASK_NOT_FOUND,
            }:
                raise
            missing = self._missing_sources(self.children.declaration(child_id))
            if not missing:
                raise
            return None, missing

    def _retain_inverse_locks(self, child_id):
        context, missing = self._inverse_context_or_missing(child_id)
        if missing:
            # HAMCP-797: perhaps an undo. Sent, or without a record, it keeps
            # its keys; a step that ended before it was sent may release them.
            record = self.children.get(child_id)
            return record is None or record.execution_class() not in {
                EXECUTION_CLASS_TERMINAL_PRE_DISPATCH,
                EXECUTION_CLASS_VERIFIED_NO_DISPATCH,
            }
        if context is None:
            return False
        _plan, task, declarations, records = context
        index = next(i for i, d in enumerate(declarations) if d["child_id"] == child_id)
        record = records[index]
        if record is None:
            raise LockOwnershipError("inverse lock owner receipt unavailable")
        # Only durable terminal settlement allows release. An active successor
        # (including its token-persistence crash window) must keep ownership.
        if not record.terminal:
            return True
        if record.normalized_outcome != "succeeded_verified":
            return record.normalized_outcome == "manual_review_required"
        if index == len(records) - 1:
            return False
        successor = records[index + 1]
        if successor is None:
            # HAMCP-888: an ended task starts no further step. A child file that
            # is gone is not a step that was never claimed: it keeps the rows.
            try:
                self.children.runtime(declarations[index + 1]["child_id"])
            except ExecutionStorageError:
                self._readiness_fault("storage_read")
                return True
            return task.state not in TERMINAL_TASK_STATES
        return not (successor.terminal
                    and successor.dispatch_intent is None
                    and successor.normalized_outcome != "succeeded_verified")

    @staticmethod
    def _observed_lock_handle(records, timing):
        first = records[0]
        return LockHandle(
            LockOwner(first.owner_id, first.task_id, first.plan_id, first.operation_id, first.attempt_id),
            tuple(LockToken(item.key, item.generation, item.mode) for item in records),
            first.acquired_at, min(item.lease_expires_at for item in records), timing)

    def _inverse_lock_acquire(self, requests, *, owner, timing, now):
        candidate = self.service.repository.get(owner.plan_id)
        if candidate is None or not any(inverse_eligibility.markers(op) for op in candidate.operations):
            return None
        context = self._inverse_lock_context(owner.task_id)
        if context is None:
            return None
        plan, task, declarations, records = context
        index = next(i for i, d in enumerate(declarations) if d["child_id"] == owner.task_id)
        if index == 0:
            return None
        d, record = declarations[index], records[index]
        if (record is not None and record.terminal and record.dispatch_intent is None
                and record.normalized_outcome == "cancelled_pre_dispatch"):
            raise LockWaitCancelled("inverse successor was cancelled before transfer")
        if (record is None or record.terminal or record.dispatch_intent is not None
                or record.identity["owner_id"] != owner.owner_id
                or owner.plan_id != plan.plan_id or owner.operation_id != d["capability_id"]
                or owner.attempt_id != d["attempt_id"]
                or datetime.fromisoformat(record.claim_expires_at) <= now):
            raise LockOwnershipError("inverse successor has no exact live claim")
        previous = records[index - 1]
        previous_d = declarations[index - 1]
        if (previous is None or not previous.terminal
                or previous.normalized_outcome != "succeeded_verified"
                or previous.dispatch_intent is None or previous.dispatch_count != 1
                or previous.evidence.get("resulting_state_fingerprint")
                != plan.operations[index - 1].proposed_config_hash):
            raise LockOwnershipError("inverse predecessor is not durably verified")
        try:
            self.require_rollback_source(plan)
        except GovernanceError as exc:
            raise LockOwnershipError("inverse source evidence unavailable at transfer") from exc
        typed_requests = tuple(LockRequest(item.key, tuple(LockScope(s) for s in item.scopes),
                                          LockMode(item.mode), item.reason_codes) for item in requests)
        if (self._complete_lock_hash(plan, typed_requests) != d["complete_lock_request_hash"]
                or d["complete_lock_request_hash"] != previous_d["complete_lock_request_hash"]):
            raise LockOwnershipError("inverse complete lock contract changed")
        observed = tuple(item for item in self.locks.records()
                         if item.task_id == previous_d["child_id"])
        if not observed or any(not self._lock_record_matches_execution_authority(previous_d, previous, item)
                               for item in observed):
            raise LockOwnershipError("inverse predecessor ownership unavailable")
        handle = self._observed_lock_handle(observed, timing)
        if len(previous.lock_tokens) != len(handle.tokens):
            raise LockOwnershipError("inverse predecessor ownership incomplete")
        return self.locks.transfer_complete(requests, predecessor=handle,
            expected_records=observed, owner=owner, timing=timing, now=self.service.now,
            valid_until=datetime.fromisoformat(record.claim_expires_at))

    def _settle_inverse_sequence_locks(self, task):
        """Exact terminal cleanup, including a transferred but unrecorded set.

        No live/uncertain owner is released. Expired pre-intent ownership may
        terminate the partial inverse; it never becomes permission to reacquire.
        """
        declarations = self.children.declarations_for_task(task.task_id)
        if not declarations or self._inverse_lock_context(declarations[0]["child_id"]) is None:
            return
        all_locks = self.locks.records()
        for d in declarations:
            observed = tuple(item for item in all_locks if item.task_id == d["child_id"])
            if not observed or self._retain_inverse_locks(d["child_id"]):
                continue
            record = self.children.get(d["child_id"])
            if any(item.conflict_hold for item in observed):
                continue
            if record.lock_tokens:
                if (len(observed) != len(record.lock_tokens) or any(
                        not self._lock_record_matches_execution_authority(d, record, item) for item in observed)):
                    raise LockOwnershipError("inverse settlement ownership changed")
            else:
                # The existing unrecorded-set primitive binds exact acquisition
                # tokens before releasing. It requires expired zero-dispatch
                # authority and checks the immutable full lock hash itself.
                if (record.dispatch_intent is not None or not record.terminal
                        or any(datetime.fromisoformat(item.lease_expires_at) > self.service.now()
                               for item in observed)):
                    continue
                def settle(current_declaration, current_record, persist):
                    if current_declaration != d:
                        raise LockOwnershipError("inverse settlement declaration changed")
                    identity = current_record.execution_identity()
                    return self.locks.settle_unrecorded(
                        owner=LockOwner(identity.owner_id, identity.task_id, identity.plan_id,
                                        current_record.operation, identity.attempt_id),
                        expected_records=observed, complete_request_hash=d["complete_lock_request_hash"],
                        plan_contract_version=d["plan_contract_version"],
                        execution_created_at=current_record.created_at,
                        execution_updated_at=current_record.updated_at, persist_tokens=persist,
                        timing=PRODUCTION_LOCK_TIMING, now=self.service.now())
                self.children.settle_unrecorded_locks(d["child_id"], now=self.service.now(), settle=settle)
                continue
            self.locks.release(self._observed_lock_handle(observed, PRODUCTION_LOCK_TIMING))

    def _rollback_source_snapshot(self, source):
        try:
            return inverse_eligibility.source_snapshot(self, source)
        except (GovernanceError, ExecutionStorageError, ExecutionTaskStorageError,
                ValueError, KeyError, TypeError, AttributeError):
            # Missing/corrupt source evidence is not authority to repair a source
            # record or to manufacture a household-wide persistence fault.
            raise GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={"reason": "garage_inverse_source_unverified"},
            ) from None

    def require_rollback_source(self, plan):
        proof = inverse_eligibility.bound(plan)
        if proof is None:
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        try:
            source = self.service.repository.get(proof["source"]["plan_id"])
            if (source is None or source.rollback.request_id != plan.plan_id
                    or self._rollback_source_snapshot(source) != proof["source"]):
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        except Exception as exc:
            # Read-only source refusal. New plan/child/audit write failures are
            # outside this catch and retain their existing fail-closed behavior.
            raise GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={"reason": "garage_inverse_source_binding_unavailable"},
            ) from exc
        return source, proof

    def _garage_inverse_result(self, plan):
        source, proof = self.require_rollback_source(plan)
        selected = proof["selected"]
        return {
            "status": "rollback_plan_created" if proof["complete"] else "rollback_partial_plan_created",
            "source_plan_id": source.plan_id, "rollback_plan_id": plan.plan_id,
            "approval_required": (plan.status == PlanStatus.AWAITING_APPROVAL
                                  and plan.approval.state in {ApprovalState.REQUIRED, ApprovalState.EXTERNAL_PENDING}),
            "plan_hash": self.service.plan_hash(plan),
            "operations_to_restore": [op.operation_id for op in plan.operations],
            "operations_excluded": [op.operation_id for i, op in enumerate(source.operations) if i not in selected],
            "provider_dispatch_occurred": False,
        }

    def persist_rollback_plan(self, plan, context):
        # The existing short public-projection transaction serializes only
        # durable plan/link issuance. No awaits, HA reads or dispatch under it.
        with self.children.public_projection_transaction():
            lease = context.get("lease")
            if lease is not None:
                # HAMCP-189 R1: the builder's last planning read is awaited
                # after the caller's check; authority must still be current
                # where the plan is saved.
                lease.require_current()
            source = self.service.repository.get(context["snapshot"]["plan_id"])
            if source is None or self._rollback_source_snapshot(source) != context["snapshot"]:
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            existing = self.service.repository.get(plan.plan_id)
            if existing is not None:
                proof = inverse_eligibility.bound(existing)
                if proof is None or proof["source"] != context["snapshot"]:
                    raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
                plan = existing
            proof = inverse_eligibility.bound(plan)
            if source.rollback.request_id != plan.plan_id:
                source.rollback.available = proof["complete"]
                source.rollback.status = "governed_plan_created" if proof["complete"] else "partial_governed_plan_created"
                source.rollback.requested_at = self.service._timestamp()
                source.rollback.request_id = plan.plan_id
                self.service._record(source, "rollback_plan_created", "success")
            if existing is None:
                self.service._record(plan, "change_plan_created", "success")
            # Existing cached prohibited records remain byte-for-byte unchanged.
            return plan

    async def _create_garage_inverse(self, source, expected_plan_hash):
        if expected_plan_hash and expected_plan_hash != self.service.plan_hash(source):
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        self._require_execution_ready()
        snapshot = self._rollback_source_snapshot(source)
        if snapshot["prefix"] == 0:
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        task = self.service.task_repository.get(snapshot["task_id"])
        # Reconstruct with the unchanged shipped forward adapter/sequence
        # contract; declarations alone cannot assert a prepared payload hash.
        prepared, requests = await self._load_prepared(source, task)
        declarations = self.children.declarations_for_task(task.task_id)
        for i in range(snapshot["prefix"]):
            self._require_readback_binding(
                plan=source, declaration=declarations[i], operation=prepared[i],
                complete_requests=requests, record=self.children.get(declarations[i]["child_id"]),
            )
        plan_id = inverse_eligibility.proof_id(snapshot)
        existing = self.service.repository.get(plan_id)
        if existing is not None:
            if inverse_eligibility.bound(existing) is None:
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
            # Recover the single plan-before-backlink crash without changing
            # approval, history, payload, expiration or execution identity.
            self.persist_rollback_plan(existing, {"snapshot": snapshot})
            self._require_live_garage_inverse(source, existing)
            return {
                **self._garage_inverse_result(existing),
                "rollback_plan_resolution": ROLLBACK_RESOLUTION_EXISTING_LIVE,
            }
        if source.rollback.request_id:
            cached = self.service.repository.get(source.rollback.request_id)
            if cached is None and source.rollback.request_id != plan_id:
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            if cached is not None and cached.policy_decision.policy_class.value != "prohibited":
                # Never silently replace a usable historical partial attempt.
                self._require_live_garage_inverse(source, cached)
                return {
                    "status": "rollback_partial_plan_created",
                    "source_plan_id": source.plan_id, "rollback_plan_id": cached.plan_id,
                    "approval_required": cached.status != PlanStatus.APPLIED,
                    "plan_hash": self.service.plan_hash(cached),
                    "rollback_plan_resolution": ROLLBACK_RESOLUTION_EXISTING_LIVE,
                }
        async with _rollback_planning_lease(
            self.core_runtime, ROLLBACK_PLANNING_REQUIREMENTS
        ) as lease:
            result = await self._plan_garage_inverse(
                source, snapshot, plan_id, lease
            )
        return {**result, "rollback_plan_resolution": ROLLBACK_RESOLUTION_FRESH}

    def _require_live_garage_inverse(self, source, plan):
        """Refuse a terminal caller-owned-retry inverse instead of returning it.

        HAMCP-416 (HAAC-E044): the inverse's identity is the deterministic
        proof id of the source snapshot, so a fresh plan cannot be minted
        for it. A terminal one is refused truthfully; the link is kept.
        """

        if self._rollback_plan_live(plan):
            return
        raise GovernanceError(
            ErrorCode.ROLLBACK_NOT_AVAILABLE,
            details={
                "resource_id": source.plan_id,
                "reason": "rollback_plan_terminal",
                "reason_code": "rollback_plan_terminal",
                "rollback_plan_id": plan.plan_id,
                "rollback_plan_status": self._rollback_plan_status(plan),
                "plan_created": False,
                "provider_dispatch_occurred": False,
            },
        )

    def _rollback_plan_status(self, plan) -> str:
        """The public status of an earlier rollback plan, expiry projected.

        A prohibited plan keeps ``awaiting_approval`` as its stored status
        while its bundle is terminal, so it is named for what it is. Any
        other status, ``verification_failed`` included, is its own name.
        """

        projected = self.service._project_effective_lifecycle(plan)
        if (
            projected.status not in TERMINAL_STATUSES
            and projected.policy_decision is not None
            and projected.policy_decision.policy_class
            == ApprovalPolicyClass.PROHIBITED
            and projected.approval.bundle_state == "prohibited"
        ):
            return "prohibited"
        return projected.status.value

    async def _plan_garage_inverse(self, source, snapshot, plan_id, lease):
        from ..governance.resources import resource_identity_matches
        observed = []
        for op in source.operations:
            current = await self.service._read_configuration_resource(op.resource_type, op.target_id)
            if current is None or not resource_identity_matches(op.resource_type, op.target_id, current):
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            observed.append(resource_fingerprint(op.resource_type, current))
        prefix = snapshot["prefix"]
        expected = [op.proposed_config_hash if i < prefix else op.current_state_fingerprint
                    for i, op in enumerate(source.operations)]
        complete = observed == expected
        selected = [i for i in reversed(range(prefix)) if complete or (
            i != 0 and observed[i] == source.operations[i].proposed_config_hash)]
        if not selected:
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        operations = []
        for i in selected:
            op = source.operations[i]
            operations.append({
                "operation_id": f"restore_{i}_{op.operation_id}"[:64],
                "resource_type": op.resource_type, "action": "update", "target_id": op.target_id,
                "proposed_config": deepcopy(op.current_config),
                "depends_on": [] if not operations else [operations[-1]["operation_id"]],
            })
        context = {"plan_id": plan_id, "snapshot": snapshot, "observed": observed,
                   "selected": selected, "complete": complete, "lease": lease}
        lease.require_current()
        created = await self.service._create_configuration_plan(
            title="Restore exact verified garage configuration prefix",
            description=inverse_eligibility.DISCLOSURE,
            operations=operations, _rollback_context=context,
            caller_context={"rollback_source_plan_id": source.plan_id,
                            "rollback_model": inverse_eligibility.MODEL,
                            "excluded_operation_ids": [op.operation_id for i, op in enumerate(source.operations) if i not in selected]},
        )
        return self._garage_inverse_result(self.service._load(created["plan_id"]))

    async def _rollback_bundle_check(self, plan, task, current_order, final):
        try:
            source, proof = self.require_rollback_source(plan)
            source_task = self.service.task_repository.get(proof["source"]["task_id"])
            await self._load_prepared(source, source_task)
        except (GovernanceError, ExecutionStorageError, ExecutionTaskStorageError,
                ValueError, KeyError, TypeError, AttributeError):
            return "garage_inverse_source_unverified"
        selected = proof["selected"]
        declarations = self.children.declarations_for_task(task.task_id)
        expected = list(proof["observed"])
        for ordinal, index in enumerate(selected):
            if ordinal < current_order:
                record = self.children.get(declarations[ordinal]["child_id"])
                if (record is None or not record.terminal or record.normalized_outcome != "succeeded_verified"
                        or record.dispatch_intent is None or record.dispatch_count != 1):
                    return "garage_inverse_prefix_unverified"
            if final or ordinal < current_order:
                expected[index] = source.operations[index].current_state_fingerprint
        from ..governance.resources import resource_identity_matches
        for i, op in enumerate(source.operations):
            adapter = self.registry.adapter(f"update_{op.resource_type}_configuration")
            try:
                current = await adapter.gateway.read(op.resource_type, op.target_id)
                if current is None or not resource_identity_matches(op.resource_type, op.target_id, current):
                    return "garage_inverse_identity_mismatch"
                if resource_fingerprint(op.resource_type, current) != expected[i]:
                    return "garage_inverse_bundle_drift"
            except Exception:
                return "garage_inverse_read_unavailable"
        return None

    async def create_rollback_plan(
        self, source_plan: Any, expected_plan_hash: str
    ) -> dict[str, Any]:
        """Create a separately governed reverse update plan; never execute it."""

        from ..governance.configuration_eligibility import bound_proof

        forward = bound_proof(source_plan.operations)
        if forward is not None and forward["kind"] == "caller_owned_retry":
            return await self._create_garage_inverse(source_plan, expected_plan_hash)
        retry_source = forward is not None
        calculated = self.service.plan_hash(source_plan)
        if expected_plan_hash and expected_plan_hash != calculated:
            raise GovernanceError(ErrorCode.APPROVAL_HASH_MISMATCH)
        if (
            source_plan.contract_version == 3
            and source_plan.operation == ChangeOperation.SET_INPUT_SELECT_OPTION
        ):
            # HAMCP-145 OD-12: a separately approved return to the captured
            # prior option.  Admission is checked first, before any read.
            # It never reuses an earlier plan: each request plans afresh.
            result = await self.service.create_input_select_rollback_plan(
                source_plan
            )
            return {
                **result,
                "rollback_plan_resolution": ROLLBACK_RESOLUTION_FRESH,
            }
        if (
            source_plan.contract_version == 3
            and source_plan.operation == ChangeOperation.SET_ADDON_OPTIONS
        ):
            # HAMCP-809 (A1 O8): a separately approved return of the changed
            # options, from the descriptor the verified read-back prepared.
            # Each request plans afresh through the whole options path. F3
            # never writes the plan's dispatch block, so the descriptor is
            # the one this process's strategy kept (per-process digests).
            result = await self.service.create_addon_options_rollback_plan(
                source_plan,
                f3_descriptor=(
                    self.operational_adapter.addon_options_rollback_descriptor(
                        source_plan.plan_id
                    )
                ),
            )
            return {
                **result,
                "rollback_plan_resolution": ROLLBACK_RESOLUTION_FRESH,
            }
        if source_plan.contract_version == 3:
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        if any(
            operation.resource_type == LABEL_RESOURCE_TYPE
            for operation in source_plan.operations
        ):
            # HAMCP-165: undoing a label create needs deletion (HAMCP-155);
            # a corrective edit is a new plan.  Refused locally: no read.
            raise GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": label_registry_planning.ROLLBACK_NOT_SUPPORTED,
                    "reason_code": label_registry_planning.ROLLBACK_NOT_SUPPORTED,
                    "provider_dispatch_occurred": False,
                },
            )
        replaced: dict[str, Any] = {}
        if source_plan.rollback.request_id:
            existing = self.service.repository.get(source_plan.rollback.request_id)
            if existing is not None and self._rollback_plan_live(existing):
                prohibited = retry_source and existing.policy_decision.policy_class.value == "prohibited"
                partial = retry_source and not prohibited and not source_plan.rollback.available
                return {
                    "status": ("rollback_unavailable" if prohibited else
                               "rollback_partial_plan_created" if partial else "rollback_plan_created"),
                    "source_plan_id": source_plan.plan_id,
                    "rollback_plan_id": existing.plan_id,
                    "approval_required": not prohibited and existing.status != PlanStatus.APPLIED,
                    "plan_hash": self.service.plan_hash(existing),
                    "rollback_plan_resolution": ROLLBACK_RESOLUTION_EXISTING_LIVE,
                }
            if existing is not None:
                # HAMCP-416 (HAAC-E044): a terminal rollback plan is history,
                # not a usable answer. Plan again from fresh evidence; every
                # path below reads current state as on a first request.
                replaced = {
                    "replaced_rollback_plan_id": existing.plan_id,
                    "replaced_rollback_plan_status": (
                        self._rollback_plan_status(existing)
                    ),
                }
        result = await self._create_fresh_rollback_plan(source_plan, retry_source)
        return {
            **result,
            "rollback_plan_resolution": ROLLBACK_RESOLUTION_FRESH,
            **replaced,
        }

    def _rollback_plan_live(self, plan: Any) -> bool:
        """Whether an earlier rollback plan can still be approved or is running.

        Expiry is projected from the clock without persisting it. A plan whose
        execution task has not settled is live whatever its status says, so a
        dispatching rollback is never planned twice. A task held for manual
        review has an unresolved outcome, so it counts as unsettled too: it is
        reverified, never replanned around.
        """

        task = self.service.task_repository.get_for_plan(plan.plan_id)
        if task is not None and (
            task.state not in TERMINAL_TASK_STATES
            or task.state == ExecutionTaskState.MANUAL_REVIEW_REQUIRED
        ):
            return True
        return not is_terminal_plan(self.service._project_effective_lifecycle(plan))

    async def _create_fresh_rollback_plan(
        self, source_plan: Any, retry_source: bool
    ) -> dict[str, Any]:
        task = self.service.task_repository.get_for_plan(source_plan.plan_id)
        if source_plan.contract_version == 2 and any(
            operation.resource_type == helper_options_contract.RESOURCE_TYPE
            for operation in source_plan.operations
        ):
            # HAMCP-232 OD-12: admission first, then its own exact lease.
            return await self._create_helper_options_rollback(source_plan, task)
        if source_plan.contract_version == 2 and any(
            operation.resource_type == dashboard_metadata_contract.RESOURCE_TYPE
            for operation in source_plan.operations
        ):
            # HAMCP-106: admission first, then its own exact lease.
            return await self._create_dashboard_metadata_rollback(
                source_plan, task
            )
        if (
            source_plan.contract_version == 2
            and any(
                operation.resource_type == scene_configuration_contract.RESOURCE_TYPE
                for operation in source_plan.operations
            )
            # HAMCP-329/298: undoing a scene create is a created-object
            # delete (below), never a restore of a prior scene body.
            and not _created_object_rollback_plan(source_plan)
        ):
            if any(
                operation.action == CONFIGURATION_DELETE_ACTION
                for operation in source_plan.operations
            ):
                # HAMCP-329 §3.4.3: undoing a created-scene delete is a scene
                # create under the scene create/delete profile.
                return await self._create_scene_recreate(source_plan, task)
            # HAMCP-071: admission first, then its own exact lease.
            return await self._create_scene_configuration_rollback(
                source_plan, task
            )
        storage_helper_type = next(
            (
                operation.helper_type
                for operation in source_plan.operations
                if operation.resource_type == "helper"
                and operation.helper_type in UPDATE_ONLY_HELPER_TYPES
            ),
            None,
        ) if source_plan.contract_version == 2 else None
        if storage_helper_type is not None:
            # HAMCP-346 section 5.7 item 3: admission first, then its own
            # exact lease; never the generic rollback lease below.
            return await self._create_storage_helper_rollback(
                source_plan, task, retry_source, storage_helper_type
            )
        entity_metadata = source_plan.contract_version == 2 and any(
            operation.resource_type == ENTITY_METADATA_RESOURCE_TYPE
            for operation in source_plan.operations
        )
        availability_exposure = next(
            (
                operation.resource_type
                for operation in source_plan.operations
                if operation.resource_type
                in AVAILABILITY_EXPOSURE_RESOURCE_TYPES
            ),
            None,
        ) if source_plan.contract_version == 2 else None
        configuration_delete = source_plan.contract_version == 2 and any(
            operation.action == CONFIGURATION_DELETE_ACTION
            for operation in source_plan.operations
        )
        if _created_object_rollback_plan(source_plan):
            # HAMCP-298: local checks, then delete admission, then its own
            # exact lease, before any Home Assistant read.
            return await self._create_created_object_rollback(
                source_plan, task
            )
        # HAMCP-189 R1: every return above is local.  Fresh planning reads
        # current state, so it runs inside its own Core lease.
        async with _rollback_planning_lease(
            self.core_runtime,
            (
                ROLLBACK_AVAILABILITY_EXPOSURE_REQUIREMENTS[availability_exposure]
                if availability_exposure is not None
                else ROLLBACK_ENTITY_METADATA_REQUIREMENTS
                if entity_metadata
                else ROLLBACK_PLANNING_REQUIREMENTS
            ),
            target=(
                {
                    "target_type": availability_exposure,
                    "target_id": ",".join(
                        sorted(
                            operation.target_id
                            for operation in source_plan.operations
                        )
                    ),
                }
                if availability_exposure is not None
                else {
                    "target_type": "entity_registry_metadata",
                    "target_id": source_plan.operations[0].target_id,
                }
                if entity_metadata
                else None
            ),
        ) as lease:
            if availability_exposure is not None:
                return await self._create_availability_exposure_rollback(
                    source_plan, task, lease
                )
            if configuration_delete:
                return await self._create_configuration_delete_rollback(
                    source_plan, task, lease
                )
            if entity_metadata:
                return await self._create_entity_metadata_rollback(
                    source_plan, task, lease
                )
            return await self._plan_fresh_rollback(
                source_plan, task, retry_source, lease
            )

    async def _plan_fresh_rollback(
        self, source_plan: Any, task: Any, retry_source: bool, lease: Any
    ) -> dict[str, Any]:
        if task is None or task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        operations: list[dict[str, Any]] = []
        excluded: list[str] = []
        # HAMCP-563: each restore is bound to the state verified below.
        fingerprints: dict[str, str] = {}
        if source_plan.contract_version == 2:
            declarations = self.children.declarations_for_task(task.task_id)
            records = {
                item["operation_id"]: self.children.get(item["child_id"])
                for item in declarations
            }
            for operation in reversed(source_plan.operations):
                record = records.get(operation.operation_id)
                resulting_fingerprint = (
                    record.evidence.get("resulting_state_fingerprint")
                    if record is not None
                    else operation.post_apply_fingerprint
                )
                previously_verified = (
                    record is not None
                    and record.normalized_outcome == "succeeded_verified"
                ) or (
                    record is None
                    and operation.execution_status
                    == StepExecutionStatus.APPLIED_VERIFIED
                )
                if (
                    operation.action != "update"
                    or operation.current_config is None
                    or not previously_verified
                    or resulting_fingerprint is None
                ):
                    excluded.append(operation.operation_id)
                    continue
                resource_type = operation.resource_type
                helper_type = operation.helper_type
                resolved_type = self.service._resolved_resource_type(
                    resource_type, helper_type
                )
                current = await self.service._read_configuration_resource(
                    resolved_type, operation.target_id
                )
                if resource_fingerprint(
                    resolved_type, current
                ) != resulting_fingerprint:
                    excluded.append(operation.operation_id)
                    continue
                suffix = stable_hash(
                    {"source_operation_id": operation.operation_id}
                )[:12]
                operation_id = f"rollback_{operation.operation_id[:42]}_{suffix}"
                proposed_config = deepcopy(operation.current_config)
                if resource_type == "helper":
                    # HAMCP-531 (release 2.11.0 Lane C GO, 2026-11-27;
                    # HAMCP-346 design 5.7 item 1): the captured pre-state is
                    # Core's list item, which carries the storage ``id`` that
                    # no helper proposal accepts. Only ``id`` is dropped; every
                    # other captured field is still validated.
                    proposed_config.pop("id", None)
                fingerprints[operation_id] = resulting_fingerprint
                operations.append(
                    {
                        "operation_id": operation_id,
                        "resource_type": resource_type,
                        "helper_type": helper_type,
                        "action": "update",
                        "target_id": operation.target_id,
                        "proposed_config": proposed_config,
                        "depends_on": (
                            [operations[-1]["operation_id"]] if operations else []
                        ),
                    }
                )
        elif (
            source_plan.operation == ChangeOperation.UPDATE_AUTOMATION
            and source_plan.current_config is not None
        ):
            if self.dispatch_facts_for_task(task).changed_by_engineering is False:
                # OD-11 (refusal only): every child is proven unchanged
                # ((a), (b) or (r-proven)), so there is nothing to reverse.
                # An (r-unproven) child keeps today's admission.
                raise GovernanceError(
                    ErrorCode.ROLLBACK_NOT_AVAILABLE,
                    details={
                        "resource_id": source_plan.plan_id,
                        "reason": "forward_unchanged",
                        "provider_dispatch_occurred": False,
                    },
                )
            operations.append(
                {
                    "operation_id": "rollback_legacy_automation",
                    "resource_type": "automation",
                    "action": "update",
                    "target_id": source_plan.target_id,
                    "proposed_config": deepcopy(source_plan.current_config),
                    "depends_on": [],
                }
            )
        if not operations:
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        # Remove the helper-only field for non-helper operations so the public
        # configuration schema remains byte-for-byte compatible.
        for operation in operations:
            if operation.get("resource_type") != "helper":
                operation.pop("helper_type", None)
        lease.require_current()
        # HAMCP-189 R1: the builder awaits its current-state reads after this
        # check, so authority is checked again where the plan is saved.
        created = await self.service._create_configuration_plan(
            title=f"Rollback governed change {source_plan.plan_id}"[:160],
            description=(
                "Separately governed reverse update using exact prior configuration "
                "evidence from a verified F3 execution."
            ),
            operations=operations,
            caller_context={
                "rollback_source_plan_id": source_plan.plan_id,
                "rollback_model": "f3-governed-rollback-plan-v1",
                "excluded_operation_ids": excluded[:8],
            },
            # The legacy single-automation undo has no verified fingerprint.
            _rollback_restore_fingerprints=fingerprints or None,
            _before_persist=lease.require_current,
        )
        rollback_plan = self.service._load(created["plan_id"])
        prohibited = retry_source and rollback_plan.policy_decision.policy_class.value == "prohibited"
        partial = bool(retry_source and excluded)
        source_plan.rollback.available = not (prohibited or partial)
        source_plan.rollback.status = (
            "unavailable_policy_prohibited" if prohibited else
            "partial_governed_plan_created" if partial else "governed_plan_created"
        )
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": ("rollback_unavailable" if prohibited else
                       "rollback_partial_plan_created" if partial else "rollback_plan_created"),
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": not prohibited,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [item["operation_id"] for item in operations],
            "operations_excluded": excluded,
            "provider_dispatch_occurred": False,
        }

    async def _create_storage_helper_rollback(
        self, source_plan: Any, task: Any, retry_source: bool, helper_type: str
    ) -> dict[str, Any]:
        """Plan the undo of one verified HAMCP-346 helper settings update.

        Admission is checked before any read or lease.  The eligibility and
        bookkeeping are ``_plan_fresh_rollback``'s; one exact-target lease
        for the new profile covers the read and the plan's persistence, and
        the generic rollback lease is never taken (design section 5.7 item
        3).  The reverse proposal is the captured item without ``id``, with
        Core's default for each defaulted field it never stored (C2).
        Nothing is dispatched here.
        """

        self.service._storage_helper_configuration_core(helper_type)
        if (
            len(source_plan.operations) != 1
            or task is None
            or task.state not in {
                ExecutionTaskState.SUCCEEDED_VERIFIED,
                ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
                ExecutionTaskState.FAILED_POST_DISPATCH,
            }
        ):
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        operation = source_plan.operations[0]
        record = next(
            (
                self.children.get(item["child_id"])
                for item in self.children.declarations_for_task(task.task_id)
                if item["operation_id"] == operation.operation_id
            ),
            None,
        )
        resulting_fingerprint = (
            record.evidence.get("resulting_state_fingerprint")
            if record is not None
            else operation.post_apply_fingerprint
        )
        previously_verified = (
            record is not None
            and record.normalized_outcome == "succeeded_verified"
        ) or (
            record is None
            and operation.execution_status == StepExecutionStatus.APPLIED_VERIFIED
        )
        if (
            operation.action != "update"
            or operation.resource_type != "helper"
            or operation.helper_type != helper_type
            or not isinstance(operation.current_config, dict)
            or not previously_verified
            or resulting_fingerprint is None
        ):
            raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
        async with self.service._storage_helper_configuration_planning_lease(
            helper_type, operation.target_id
        ) as lease:
            current = await self.service._read_configuration_resource(
                helper_type, operation.target_id
            )
            if resource_fingerprint(helper_type, current) != resulting_fingerprint:
                # Changed again after the source plan: nothing to restore.
                raise GovernanceError(ErrorCode.ROLLBACK_NOT_AVAILABLE)
            proposed_config, _ = storage_helper_restore_proposal(
                helper_type, operation.current_config
            )
            unrecognized = storage_helper_unrecognized_fields(
                helper_type, operation.current_config
            )
            if unrecognized is not None:
                # The forward plan warned of this loss; say so here.
                raise GovernanceError(
                    ErrorCode.CONFIGURATION_VALIDATION_FAILED,
                    details={
                        "resource_id": operation.target_id,
                        "validation_errors": [
                            f"{helper_type} config contains unsupported "
                            f"fields: {unrecognized}",
                            STORAGE_HELPER_UNRECOGNIZED_FIELD_UNDO.format(
                                fields=unrecognized
                            ),
                        ],
                    },
                )
            suffix = stable_hash({"source_operation_id": operation.operation_id})[:12]
            operation_id = f"rollback_{operation.operation_id[:42]}_{suffix}"
            lease.require_current()
            created = await self.service._create_configuration_plan(
                title=f"Rollback governed change {source_plan.plan_id}"[:160],
                description=(
                    "Separately governed reverse update using exact prior "
                    "configuration evidence from a verified F3 execution."
                ),
                operations=[
                    {
                        "operation_id": operation_id,
                        "resource_type": "helper",
                        "helper_type": helper_type,
                        "action": "update",
                        "target_id": operation.target_id,
                        "proposed_config": proposed_config,
                        "depends_on": [],
                    }
                ],
                caller_context={
                    "rollback_source_plan_id": source_plan.plan_id,
                    "rollback_model": "f3-governed-rollback-plan-v1",
                    "excluded_operation_ids": [],
                },
                _storage_helper_restore=deepcopy(operation.current_config),
                # The builder reads the item again; it must still be this.
                _storage_helper_restore_fingerprint=resulting_fingerprint,
                _before_persist=lease.require_current,
            )
            rollback_plan = self.service._load(created["plan_id"])
            prohibited = (
                retry_source
                and rollback_plan.policy_decision.policy_class.value
                == "prohibited"
            )
            source_plan.rollback.available = not prohibited
            source_plan.rollback.status = (
                "unavailable_policy_prohibited"
                if prohibited
                else "governed_plan_created"
            )
            source_plan.rollback.requested_at = self.service._timestamp()
            source_plan.rollback.request_id = rollback_plan.plan_id
            self.service._record(source_plan, "rollback_plan_created", "success")
            return {
                "status": (
                    "rollback_unavailable" if prohibited else "rollback_plan_created"
                ),
                "source_plan_id": source_plan.plan_id,
                "rollback_plan_id": rollback_plan.plan_id,
                "approval_required": not prohibited,
                "plan_hash": self.service.plan_hash(rollback_plan),
                "operations_to_restore": [operation_id],
                "operations_excluded": [],
                "provider_dispatch_occurred": False,
            }

    async def _create_configuration_delete_rollback(
        self, source_plan: Any, task: Any, lease: Any
    ) -> dict[str, Any]:
        """HAMCP-155 §2.4: plan a governed recreate of verified deletions.

        Each child that dispatched once, was verified absent, captured a
        reviewable pre-image and is still absent becomes one governed
        ``create`` of the exact captured configuration under the existing
        create identities.  Every other child is excluded and listed.  The
        plan is separately approved; nothing is dispatched here.
        """

        if task is None or task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            raise GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": "forward_not_verified",
                    "provider_dispatch_occurred": False,
                },
            )
        records = {
            item["operation_id"]: self.children.get(item["child_id"])
            for item in self.children.declarations_for_task(task.task_id)
        }
        operations: list[dict[str, Any]] = []
        excluded: list[str] = []
        for operation in reversed(source_plan.operations):
            record = records.get(operation.operation_id)
            pre_image = operation.current_config
            # HAMCP-298: a created-helper delete child is ``helper`` with its
            # concrete ``helper_type``; its recreate is the existing governed
            # helper create (``generated_identity_mismatch`` applies).
            kind = _delete_child_type(operation)
            if (
                operation.action != CONFIGURATION_DELETE_ACTION
                or record is None
                or not record.terminal
                or record.normalized_outcome != "succeeded_verified"
                or record.dispatch_intent is None
                or record.dispatch_count != 1
                or not _recreate_eligible(operation)
                or not isinstance(pre_image, dict)
                or resource_fingerprint(kind, pre_image)
                != operation.current_state_fingerprint
            ):
                excluded.append(operation.operation_id)
                continue
            current = await self.service._read_configuration_resource(
                kind, operation.target_id
            )
            if current is not None:
                # Recreated or replaced since: never overwrite it.
                excluded.append(operation.operation_id)
                continue
            suffix = stable_hash(
                {"source_operation_id": operation.operation_id}
            )[:12]
            operation_id = f"recreate_{operation.operation_id[:42]}_{suffix}"
            recreate: dict[str, Any] = {
                "operation_id": operation_id,
                "resource_type": operation.resource_type,
                "action": "create",
                "target_id": operation.target_id,
                "proposed_config": (
                    created_object_delete_planning.recreate_body(kind, pre_image)
                    if kind != operation.resource_type
                    else deepcopy(pre_image)
                ),
                "depends_on": (
                    [operations[-1]["operation_id"]] if operations else []
                ),
            }
            if kind != operation.resource_type:
                recreate["helper_type"] = kind
            operations.append(recreate)
        if not operations:
            raise GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": "no_verified_absent_deletion",
                    "operations_excluded": excluded[:8],
                    "provider_dispatch_occurred": False,
                },
            )
        lease.require_current()
        created = await self.service._create_configuration_plan(
            title=f"Rollback governed change {source_plan.plan_id}"[:160],
            description=configuration_delete_planning.ROLLBACK_DISCLOSURE,
            operations=operations,
            caller_context={
                "rollback_source_plan_id": source_plan.plan_id,
                "rollback_model": "hamcp155-configuration-delete-recreate-v1",
                "excluded_operation_ids": excluded[:8],
            },
            _before_persist=lease.require_current,
        )
        rollback_plan = self.service._load(created["plan_id"])
        partial = bool(excluded)
        source_plan.rollback.available = True
        source_plan.rollback.status = (
            "partial_governed_plan_created" if partial else "governed_plan_created"
        )
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": (
                "rollback_partial_plan_created" if partial else "rollback_plan_created"
            ),
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [item["operation_id"] for item in operations],
            "operations_excluded": excluded,
            "provider_dispatch_occurred": False,
        }

    async def _create_scene_recreate(
        self, source_plan: Any, task: Any
    ) -> dict[str, Any]:
        """HAMCP-329 §3.4.3: plan the recreate of one verified scene delete.

        Local checks come first and read nothing.  The recreate is one scene
        ``create`` of the exact captured body under the same config id,
        planned by the scene create planner: admission of the scene
        create/delete profile first, then the absence check inside its own
        exact lease, so a scene that exists again is never overwritten.
        Nothing is dispatched here and the scene is never activated.
        """

        def refuse(reason: str, **extra: Any) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "reason_code": reason,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                    **extra,
                },
            )

        if len(source_plan.operations) != 1 or task is None:
            raise refuse("forward_not_verified")
        operation = source_plan.operations[0]
        record = next(
            (
                self.children.get(item["child_id"])
                for item in self.children.declarations_for_task(task.task_id)
                if item["operation_id"] == operation.operation_id
            ),
            None,
        )
        pre_image = operation.current_config
        if (
            operation.action != CONFIGURATION_DELETE_ACTION
            or task.state != ExecutionTaskState.SUCCEEDED_VERIFIED
            or record is None
            or not record.terminal
            or record.normalized_outcome != "succeeded_verified"
            or record.dispatch_intent is None
            or record.dispatch_count != 1
            or not _recreate_eligible(operation)
            or not isinstance(pre_image, dict)
            or resource_fingerprint(operation.resource_type, pre_image)
            != operation.current_state_fingerprint
        ):
            raise refuse(
                "no_verified_absent_deletion",
                operations_excluded=[operation.operation_id],
            )
        arguments: dict[str, Any] = {
            "action": scene_configuration_contract.CREATE_ACTION,
            "config_id": operation.target_id,
            **{
                key: deepcopy(value)
                for key, value in pre_image.items()
                if key in scene_configuration_contract.CREATE_FIELDS and key != "id"
            },
        }
        try:
            created = await self.service.create_scene_configuration_plan(
                arguments,
                caller_context={
                    "rollback_source_plan_id": source_plan.plan_id,
                    "rollback_model": created_object_rollback.SCENE_RECREATE_MODEL,
                },
            )
        except GovernanceError as exc:
            reason = (exc.details or {}).get("reason")
            if reason in (
                scene_configuration_contract.CREATE_TARGET_EXISTS_REASON,
                scene_configuration_contract.CREATE_CONFIG_ID_REGISTERED_REASON,
            ):
                # Recreated or replaced since: never overwrite it.
                raise refuse(
                    "no_verified_absent_deletion",
                    operations_excluded=[operation.operation_id],
                    current_state=reason,
                ) from None
            raise
        rollback_plan = self.service._load(created["plan_id"])
        source_plan.rollback.available = True
        source_plan.rollback.status = "governed_plan_created"
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [
                item.operation_id for item in rollback_plan.operations
            ],
            "operations_excluded": [],
            "provider_dispatch_occurred": False,
        }

    def _created_object_candidates(
        self, source_plan: Any, task: Any
    ) -> tuple[list[tuple[Any, str, dict[str, Any] | None, str]], list[dict[str, str]]]:
        """HAMCP-298 §3.4.1 step 2: local eligibility, no Home Assistant I/O.

        Returns, in strict reverse forward order, each verified child as
        ``(operation, child_id, identity, resulting_fingerprint)`` (``identity``
        is ``None`` for an update's restore) and every exclusion with its
        reason.  The prerequisite rule (§3.4.4) excludes every later delete
        once any child is excluded; a restore is never a delete's dependant,
        so it is never excluded by it.  No rollback-time identity is ever
        captured or adopted.
        """

        declarations = (
            self.children.declarations_for_task(task.task_id)
            if task is not None
            else []
        )
        children = {item["operation_id"]: item["child_id"] for item in declarations}
        candidates: list[tuple[Any, str, dict[str, Any] | None, str]] = []
        excluded: list[dict[str, str]] = []
        blocked: str | None = None
        for operation in reversed(source_plan.operations):
            child_id = children.get(operation.operation_id)
            record = self.children.get(child_id) if child_id is not None else None
            resulting = (
                record.evidence.get("resulting_state_fingerprint")
                if record is not None
                else None
            )
            if operation.action == "update":
                # The existing restore child's local eligibility
                # (``_plan_fresh_rollback``).
                if (
                    record is None
                    or record.normalized_outcome != "succeeded_verified"
                    or operation.current_config is None
                    or not isinstance(resulting, str)
                ):
                    excluded.append(
                        {
                            "operation_id": operation.operation_id,
                            "reason": created_object_rollback.RESTORE_NOT_VERIFIED,
                        }
                    )
                    blocked = blocked or operation.operation_id
                    continue
                candidates.append((operation, child_id, None, resulting))
                continue
            if blocked is not None:
                excluded.append(
                    {
                        "operation_id": operation.operation_id,
                        "reason": created_object_rollback.PREREQUISITE_EXCLUDED,
                        "prerequisite": blocked,
                    }
                )
                continue
            reason: str | None = None
            identity = None
            if (
                record is None
                or not record.terminal
                or record.normalized_outcome != "succeeded_verified"
                or record.dispatch_intent is None
                or record.dispatch_count != 1
                or not isinstance(resulting, str)
                # Cursor #393 L1: the verified resulting state equals the
                # planned create (adapter.py:966-968, :1006-1008).
                or resulting != operation.proposed_config_hash
            ):
                reason = created_object_rollback.NOT_VERIFIED
            else:
                identity = self.created_identities.captured_for(
                    child_id=child_id,
                    plan_id=source_plan.plan_id,
                    operation_id=operation.operation_id,
                    resulting_state_fingerprint=resulting,
                )
                if identity is None:
                    reason = created_object_rollback.IDENTITY_NOT_CAPTURED
            if reason is not None:
                excluded.append(
                    {"operation_id": operation.operation_id, "reason": reason}
                )
                blocked = operation.operation_id
                continue
            candidates.append((operation, child_id, identity, resulting))
        return candidates, excluded

    async def _create_created_object_rollback(
        self, source_plan: Any, task: Any
    ) -> dict[str, Any]:
        """HAMCP-298 §3.4: plan the governed reverse of verified creates.

        Order: local eligibility (no I/O); delete admission before any read
        (an unadmitted delete is excluded, and with nothing left the refusal
        reads nothing); current-state and ownership reads inside one planning
        lease; then one separately approved plan in strict reverse forward
        order: restore children for updates (the existing restore child) and
        HAMCP-155 delete children for creates, each delete carrying the
        closed ownership marker.  Nothing is dispatched here.
        """

        def refuse(reason: str, excluded: list[dict[str, str]]) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "reason_code": reason,
                    "operations_excluded": excluded[:8],
                    "provider_dispatch_occurred": False,
                },
            )

        if task is None or task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            raise refuse("forward_not_verified", [])
        candidates, excluded = self._created_object_candidates(source_plan, task)
        if not candidates:
            raise refuse(created_object_rollback.NO_ELIGIBLE_CHILD, excluded)
        created_profiles = created_object_delete_contract.PROFILES
        delete_gateway = self.service.configuration_delete_gateway
        created_gateway = getattr(self.service, "created_object_delete_gateway", None)

        def gateway_for(kind: str | None) -> Any:
            return created_gateway if kind in created_profiles else delete_gateway

        if any(item[2] is not None for item in candidates):
            # Admission before any Home Assistant read, per created type
            # (§3.4.1 step 3): automation/script by the HAMCP-155 profile,
            # a scene or helper by its own created-object delete profile.
            # An unadmitted delete is excluded and is a prerequisite of
            # every later delete (§3.4.4).  With no child left, the refusal
            # is pending_signed_registry_admission with nothing read or
            # stored.
            admission_error: GovernanceError | None = None
            admitted: list[tuple[Any, str, dict[str, Any] | None, str]] = []
            unadmitted: str | None = None
            for item in candidates:
                operation = item[0]
                if item[2] is None:
                    admitted.append(item)
                    continue
                kind = created_object_identity.created_type(operation)
                try:
                    if kind in created_profiles:
                        self.service._created_object_delete_core(kind)
                    else:
                        self.service._configuration_delete_core()
                except GovernanceError as exc:
                    admission_error = admission_error or exc
                    excluded.append(
                        {
                            "operation_id": operation.operation_id,
                            "reason": created_object_rollback.PENDING_ADMISSION,
                        }
                    )
                    unadmitted = unadmitted or operation.operation_id
                    continue
                if unadmitted is not None:
                    excluded.append(
                        {
                            "operation_id": operation.operation_id,
                            "reason": created_object_rollback.PREREQUISITE_EXCLUDED,
                            "prerequisite": unadmitted,
                        }
                    )
                    continue
                admitted.append(item)
            if not admitted and admission_error is not None:
                raise admission_error
            candidates = admitted
        deletes = [item for item in candidates if item[2] is not None]
        delete_kinds = [
            created_object_identity.created_type(item[0]) for item in deletes
        ]
        if any(gateway_for(kind) is None for kind in delete_kinds):
            raise refuse(created_object_rollback.READ_UNAVAILABLE, excluded)
        if deletes and not any(kind in created_profiles for kind in delete_kinds):
            # Automation and script only: the unchanged HAMCP-155 lease.
            try:
                lease_request = configuration_delete_planning.validate_request(
                    {
                        "deletions": [
                            {
                                "resource_type": operation.resource_type,
                                "target_id": operation.target_id,
                            }
                            for operation, _child, _identity, _resulting in deletes
                        ],
                        "reason": created_object_rollback.REASON,
                    }
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self.service._entity_metadata_refusal_error(exc, {}) from None
            planning_lease: Any = self.service._configuration_delete_planning_lease(
                lease_request
            )
        elif deletes:
            # A scene or helper child: the lease holds every involved delete
            # profile for exactly these targets.
            try:
                lease_request = created_object_delete_planning.lease_request(
                    [
                        (kind, operation.target_id)
                        for kind, (operation, _child, _identity, _resulting) in zip(
                            delete_kinds, deletes, strict=True
                        )
                    ],
                    created_object_rollback.REASON,
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise self.service._entity_metadata_refusal_error(exc, {}) from None
            planning_lease = _rollback_planning_lease(
                self.core_runtime,
                (
                    "core.dependency_helper_planning",
                    *sorted(
                        {
                            created_profiles.get(kind, CONFIGURATION_DELETE_PROFILE)
                            for kind in delete_kinds
                        }
                    ),
                ),
                target={
                    "target_type": "configuration_deletion",
                    "target_id": lease_request.lease_target_id,
                },
            )
        else:
            planning_lease = _rollback_planning_lease(
                self.core_runtime, ROLLBACK_PLANNING_REQUIREMENTS
            )
        source_hash = self.service.plan_hash(source_plan)
        async with planning_lease as lease:
            # ("restore", operation, expected fingerprint) or
            # ("delete", operation, binding), in rollback order.
            included: list[tuple[str, Any, Any]] = []
            blocked: str | None = None
            for operation, child_id, identity, resulting in candidates:
                if identity is None:
                    resolved_type = self.service._resolved_resource_type(
                        operation.resource_type, operation.helper_type
                    )
                    try:
                        current = await self.service._read_configuration_resource(
                            resolved_type, operation.target_id
                        )
                    except Exception:
                        excluded.append(
                            {
                                "operation_id": operation.operation_id,
                                "reason": created_object_rollback.READ_UNAVAILABLE,
                            }
                        )
                        blocked = blocked or operation.operation_id
                        continue
                    if resource_fingerprint(resolved_type, current) != resulting:
                        excluded.append(
                            {
                                "operation_id": operation.operation_id,
                                "reason": (
                                    created_object_rollback.RESTORE_TARGET_CHANGED
                                ),
                            }
                        )
                        blocked = blocked or operation.operation_id
                        continue
                    included.append(("restore", operation, resulting))
                    continue
                if blocked is not None:
                    excluded.append(
                        {
                            "operation_id": operation.operation_id,
                            "reason": created_object_rollback.PREREQUISITE_EXCLUDED,
                            "prerequisite": blocked,
                        }
                    )
                    continue
                kind = created_object_identity.created_type(operation)
                gateway = gateway_for(kind)
                try:
                    entry = await gateway.registry_entry(kind, operation.target_id)
                    body = await gateway.read_config(kind, operation.target_id)
                except Exception:
                    excluded.append(
                        {
                            "operation_id": operation.operation_id,
                            "reason": created_object_rollback.READ_UNAVAILABLE,
                        }
                    )
                    blocked = operation.operation_id
                    continue
                ownership = created_object_identity.observed_ownership(
                    identity,
                    entry,
                    resource_fingerprint(kind, body) if body is not None else None,
                )
                status = ownership["status"]
                if status == created_object_rollback.ALREADY_ABSENT:
                    # Nothing to delete; it does not block later children.
                    excluded.append(
                        {"operation_id": operation.operation_id, "reason": status}
                    )
                    continue
                if status not in {
                    created_object_rollback.OWNED,
                    created_object_rollback.MODIFIED_SINCE_CREATE,
                }:
                    excluded.append(
                        {"operation_id": operation.operation_id, "reason": status}
                    )
                    blocked = operation.operation_id
                    continue
                included.append(
                    (
                        "delete",
                        operation,
                        {
                            "child_id": child_id,
                            "identity": identity,
                            "ownership": ownership,
                        },
                    )
                )
            if not included:
                raise refuse(created_object_rollback.NO_ELIGIBLE_CHILD, excluded)
            restores: dict[str, str] = {}
            order: list[dict[str, Any] | str] = []
            for kind, operation, value in included:
                if kind != "restore":
                    order.append(operation.operation_id)
                    continue
                suffix = stable_hash(
                    {"source_operation_id": operation.operation_id}
                )[:12]
                restore = {
                    "operation_id": (
                        f"rollback_{operation.operation_id[:42]}_{suffix}"
                    ),
                    "resource_type": operation.resource_type,
                    "action": "update",
                    "target_id": operation.target_id,
                    "proposed_config": deepcopy(operation.current_config),
                    "depends_on": [],
                }
                if operation.resource_type == "helper":
                    restore["helper_type"] = operation.helper_type
                    # HAMCP-531: the same captured list item as in
                    # ``_plan_fresh_rollback``; only its storage ``id`` is
                    # dropped.
                    restore["proposed_config"].pop("id", None)
                restores[restore["operation_id"]] = value
                order.append(restore)
            excluded_ids = [item["operation_id"] for item in excluded][:8]
            delete_included = [
                (operation, value)
                for kind, operation, value in included
                if kind == "delete"
            ]
            if not delete_included:
                # Only restores remain: the existing restore route's plan.
                lease.require_current()
                operations = [item for item in order if isinstance(item, dict)]
                for index, item in enumerate(operations[1:], start=1):
                    item["depends_on"] = [operations[index - 1]["operation_id"]]
                created = await self.service._create_configuration_plan(
                    title=f"Rollback governed change {source_plan.plan_id}"[:160],
                    description=(
                        "Separately governed reverse update using exact prior "
                        "configuration evidence from a verified F3 execution."
                    ),
                    operations=operations,
                    caller_context={
                        "rollback_source_plan_id": source_plan.plan_id,
                        "rollback_model": "f3-governed-rollback-plan-v1",
                        "excluded_operation_ids": excluded_ids,
                    },
                    # HAMCP-563: each restore is bound to its lease read.
                    _rollback_restore_fingerprints=restores,
                    _before_persist=lease.require_current,
                )
            else:
                included_kinds = [
                    created_object_identity.created_type(operation)
                    for operation, _binding in delete_included
                ]
                try:
                    if any(kind in created_profiles for kind in included_kinds):
                        prepared = await created_object_delete_planning.prepare_mixed(
                            delete_gateway,
                            created_gateway,
                            created_object_delete_planning.lease_request(
                                [
                                    (kind, operation.target_id)
                                    for kind, (operation, _binding) in zip(
                                        included_kinds, delete_included, strict=True
                                    )
                                ],
                                created_object_rollback.REASON,
                            ),
                            known_secrets=self.service.sensitive_values,
                            global_reader=(
                                self.service.global_reference_snapshot_reader
                            ),
                        )
                    else:
                        # Automation and script only: the unchanged
                        # HAMCP-155 preparation.
                        request = configuration_delete_planning.validate_request(
                            {
                                "deletions": [
                                    {
                                        "resource_type": operation.resource_type,
                                        "target_id": operation.target_id,
                                    }
                                    for operation, _binding in delete_included
                                ],
                                "reason": created_object_rollback.REASON,
                            }
                        )
                        prepared = await configuration_delete_planning.prepare(
                            delete_gateway,
                            request,
                            known_secrets=self.service.sensitive_values,
                            global_reader=(
                                self.service.global_reference_snapshot_reader
                            ),
                        )
                except entity_metadata_planning.EntityMetadataRefusal as exc:
                    raise self.service._entity_metadata_refusal_error(exc, {}) from None
                delete_ids: dict[str, str] = {}
                for item, (operation, binding) in zip(
                    prepared.items, delete_included, strict=True
                ):
                    identity = binding["identity"]
                    ownership = binding["ownership"]
                    if (
                        item.target_id != operation.target_id
                        or item.registry_entry_id != identity["registry_entry_id"]
                        or item.entity_id != ownership["observed_entity_id"]
                        or (
                            created_object_delete_contract.intent(item.intent)
                            if created_object_delete_contract.is_intent(item.intent)
                            else configuration_delete_intent(item.intent)
                        ).get("pre_image_fingerprint")
                        != identity["created_fingerprint"]
                    ):
                        # Changed between the ownership read and the delete read.
                        raise refuse(
                            created_object_rollback.IDENTITY_CHANGED,
                            [
                                *excluded,
                                {
                                    "operation_id": operation.operation_id,
                                    "reason": created_object_rollback.IDENTITY_CHANGED,
                                },
                            ],
                        )
                    value = created_object_rollback.marker(
                        operation_id=item.operation_id,
                        identity=identity,
                        ownership=ownership,
                        source_plan_id=source_plan.plan_id,
                        source_plan_hash=source_hash,
                        source_operation_id=operation.operation_id,
                        source_child_id=binding["child_id"],
                    )
                    item.classification["created_object_rollback"] = value
                    item.disclosure["created_object_rollback"] = (
                        created_object_rollback.disclosure(value)
                    )
                    delete_ids[operation.operation_id] = item.operation_id
                prepared.plan_disclosure["created_object_rollback"] = {
                    "model": created_object_rollback.MODEL,
                    "source": created_object_rollback.SOURCE,
                    "source_plan_id": source_plan.plan_id,
                    "operations_excluded": excluded[:8],
                    "operations_restored": list(restores),
                    "residual_limitation": created_object_rollback.RESIDUAL_DISCLOSURE,
                }
                lease.require_current()
                created = await self.service._create_created_object_rollback_plan(
                    prepared,
                    order=[
                        item if isinstance(item, dict) else delete_ids[item]
                        for item in order
                    ],
                    restores=restores,
                    caller_context={
                        "rollback_source_plan_id": source_plan.plan_id,
                        "rollback_model": created_object_rollback.MODEL,
                        "source": created_object_rollback.SOURCE,
                        "excluded_operation_ids": excluded_ids,
                    },
                    _before_persist=lease.require_current,
                )
        rollback_plan = self.service._load(created["plan_id"])
        partial = bool(excluded)
        source_plan.rollback.available = True
        source_plan.rollback.status = (
            "partial_governed_plan_created" if partial else "governed_plan_created"
        )
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        result = {
            "status": (
                "rollback_partial_plan_created" if partial else "rollback_plan_created"
            ),
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_delete": [
                operation.operation_id for operation, _binding in delete_included
            ],
            "operations_excluded": excluded,
            "provider_dispatch_occurred": False,
        }
        if restores:
            result["operations_to_restore"] = list(restores)
        return result

    async def _create_helper_options_rollback(
        self, source_plan: Any, task: Any
    ) -> dict[str, Any]:
        """Plan the separately approved restore of verified options (OD-12).

        Admission is checked before any read.  Each child that dispatched once
        and verified exactly contributes the reverse of its requested fields
        (in reverse order); defaults Home Assistant injected are disclosed as
        not restored.  Fresh planning re-reads every entry by opening and
        aborting its options flow, and the whole rollback is refused unless
        each entry's live options and ``modified_at`` still equal the
        verified result.  Nothing is dispatched.
        """

        self.service._helper_options_core()

        def refuse(reason: str, **extra: Any) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "reason_code": reason,
                    **extra,
                    "plan_created": False,
                    "provider_dispatch_occurred": False,
                },
            )

        if task is None or task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            raise refuse("forward_not_verified")
        records = {
            item["operation_id"]: self.children.get(item["child_id"])
            for item in self.children.declarations_for_task(task.task_id)
        }
        changes: list[dict[str, Any]] = []
        expected: dict[str, str] = {}
        excluded: list[str] = []
        not_restored: list[dict[str, Any]] = []
        for operation in reversed(source_plan.operations):
            record = records.get(operation.operation_id)
            try:
                intent = helper_options_contract.intent(operation.proposed_config)
            except (TypeError, KeyError, ValueError, AttributeError):
                intent = None
            resulting = (
                record.evidence.get("resulting_state_fingerprint")
                if record is not None and isinstance(record.evidence, dict)
                else None
            )
            if (
                operation.resource_type != helper_options_contract.RESOURCE_TYPE
                or intent is None
                or record is None
                or not record.terminal
                or record.normalized_outcome != "succeeded_verified"
                or record.dispatch_intent is None
                or record.dispatch_count != 1
                or not isinstance(resulting, str)
            ):
                excluded.append(operation.operation_id)
                continue
            baseline = intent["baseline"]
            restore: dict[str, Any] = {}
            clear: list[str] = []
            for name in intent["requested"]:
                if name in baseline:
                    value = baseline[name]
                    if (
                        type(value) is float
                        and value.is_integer()
                        and getattr(
                            helper_options_contract.field_spec(
                                intent["domain"], intent["step_id"], name
                            ),
                            "kind",
                            None,
                        )
                        == helper_options_contract.KIND_INT
                    ):
                        value = int(value)
                    restore[name] = deepcopy(value)
                else:
                    clear.append(name)
            not_restored.extend(
                {"operation_id": operation.operation_id, "field": item["field"]}
                for item in intent["normalization_changes"]
            )
            entity_id = intent["entity_ids"][0]
            changes.append(
                {"entity_id": entity_id, "set": restore, "clear": clear}
            )
            expected[entity_id] = resulting
        if not changes:
            raise refuse(
                "no_verified_options_change", operations_excluded=excluded[:8]
            )
        lease = self.service._helper_options_planning_lease(
            ",".join(sorted(expected))
        )
        async with lease:
            try:
                request = helper_options_planning.validate_request(
                    {
                        "changes": changes,
                        "reason": f"Rollback governed change {source_plan.plan_id}",
                    }
                )
                gateway = self.service.helper_options_gateway
                if gateway is None:
                    raise helper_options_planning.Refusal(
                        "helper_options_provider_unavailable", kind="unavailable"
                    )
                prepared = await helper_options_planning.prepare(
                    gateway,
                    request,
                    global_reader=getattr(self.service, "global_reference_snapshot_reader", None),
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise refuse(
                    "helper_options_rollback_baseline_drift"
                    if exc.reason_code == "helper_options_already_desired"
                    else exc.reason_code
                ) from None
            for item in prepared.items:
                intent = item.intent[helper_options_contract.INTENT_KEY]
                live = helper_options_contract.applied_state_fingerprint(
                    intent["baseline"], intent["modified_at"]
                )
                if live != expected.get(item.entity_id):
                    raise refuse("helper_options_rollback_baseline_drift")
            lease.require_current()
            created = await self.service._create_helper_options_plan(
                prepared,
                caller_context={
                    "rollback_source_plan_id": source_plan.plan_id,
                    "rollback_model": "hamcp232-helper-options-restore-v1",
                    "excluded_operation_ids": excluded[:8],
                    "defaults_not_restored": not_restored[:16],
                },
                _before_persist=lease.require_current,
            )
        rollback_plan = self.service._load(created["plan_id"])
        partial = bool(excluded)
        source_plan.rollback.available = True
        source_plan.rollback.status = (
            "partial_governed_plan_created" if partial else "governed_plan_created"
        )
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": (
                "rollback_partial_plan_created" if partial else "rollback_plan_created"
            ),
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [item.operation_id for item in prepared.items],
            "operations_excluded": excluded,
            "defaults_not_restored": not_restored[:16],
            "provider_dispatch_occurred": False,
        }

    async def _create_dashboard_metadata_rollback(
        self, source_plan: Any, task: Any
    ) -> dict[str, Any]:
        """Plan the restore of one verified dashboard metadata update.

        Admission is checked before any read.  The reverse plan restores the
        captured prior value of exactly the fields the forward plan changed.
        It is refused unless the forward child dispatched once and was exactly
        verified, and the live dashboard (metadata row and content
        fingerprint) still equals the verified forward result.  Nothing is
        dispatched here.
        """

        self.service._dashboard_metadata_core()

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

        if len(source_plan.operations) != 1:
            raise refuse("forward_not_verified")
        operation = source_plan.operations[0]
        if (
            task is None
            or task.state != ExecutionTaskState.SUCCEEDED_VERIFIED
            or task.terminal_outcome != "succeeded_verified"
        ):
            raise refuse(
                "forward_not_dispatched"
                if task is not None
                and task.terminal_outcome == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                else "forward_not_verified"
            )
        record = next(
            (
                self.children.get(item["child_id"])
                for item in self.children.declarations_for_task(task.task_id)
                if item["operation_id"] == operation.operation_id
            ),
            None,
        )
        if (
            record is None
            or not record.terminal
            or record.normalized_outcome != "succeeded_verified"
        ):
            raise refuse("forward_not_verified")
        if record.dispatch_intent is None or record.dispatch_count != 1:
            raise refuse("forward_not_dispatched")
        prior = operation.current_config
        forward_result = operation.proposed_config
        if (
            not isinstance(prior, dict)
            or not isinstance(forward_result, dict)
            or dashboard_metadata_contract.state_errors(operation.target_id, prior)
            or dashboard_metadata_contract.proposed_errors(
                operation.target_id, forward_result
            )
        ):
            raise refuse("prior_state_missing")
        if record.evidence.get("resulting_state_fingerprint") != (
            resource_fingerprint(
                dashboard_metadata_contract.RESOURCE_TYPE, forward_result
            )
        ):
            raise refuse("forward_not_verified")
        changed = dashboard_metadata_contract.changed_fields(prior, forward_result)
        if not changed:
            raise refuse("forward_not_dispatched")
        restore = {name: deepcopy(prior[name]) for name in changed}
        lease = self.service._dashboard_metadata_planning_lease(
            operation.target_id
        )
        async with lease:
            try:
                request = dashboard_metadata_planning.validate_request(
                    {"url_path": operation.target_id, **restore}
                )
                gateway = self.service.dashboard_metadata_gateway
                if gateway is None:
                    raise dashboard_metadata_planning.Refusal(
                        "dashboard_metadata_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await dashboard_metadata_planning.prepare(
                    gateway, request, restore=True
                )
            except dashboard_metadata_planning.Refusal as exc:
                raise refuse(
                    "dashboard_metadata_rollback_baseline_drift"
                    if exc.reason_code == dashboard_metadata_planning.NO_CHANGE
                    else exc.reason_code
                ) from None
            item = prepared.items[0]
            # Any drift since the verified forward result (an unrequested
            # field, the content, or the dashboard id) refuses the restore.
            if dashboard_metadata_contract.normalize_state(
                item.current
            ) != dashboard_metadata_contract.normalize_state(forward_result):
                raise refuse("dashboard_metadata_rollback_baseline_drift")
            lease.require_current()
            created = await self.service._create_dashboard_metadata_plan(
                prepared,
                caller_context={
                    "rollback_source_plan_id": source_plan.plan_id,
                    "rollback_model": "hamcp106-dashboard-metadata-restore-v1",
                },
                _before_persist=lease.require_current,
            )
        rollback_plan = self.service._load(created["plan_id"])
        source_plan.rollback.available = True
        source_plan.rollback.status = "governed_plan_created"
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [item.operation_id],
            "operations_excluded": [],
            "restored_fields": list(changed),
            "rollback_disclosure": dashboard_metadata_planning.ROLLBACK_DISCLOSURE,
            "provider_dispatch_occurred": False,
        }

    async def _create_scene_configuration_rollback(
        self, source_plan: Any, task: Any
    ) -> dict[str, Any]:
        """Plan the restore of one verified scene configuration update.

        Admission is checked before any read.  The reverse plan proposes the
        exact captured prior configuration (every field and member value;
        mapping key order is not bound).  It is refused unless the forward child dispatched once and
        was exactly verified, and the live scene still equals the verified
        forward result.  Nothing is dispatched here; the scene is never
        activated.
        """

        self.service._scene_configuration_core()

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

        if len(source_plan.operations) != 1:
            raise refuse("forward_not_verified")
        operation = source_plan.operations[0]
        if (
            task is None
            or task.state != ExecutionTaskState.SUCCEEDED_VERIFIED
            or task.terminal_outcome != "succeeded_verified"
        ):
            raise refuse(
                "forward_not_dispatched"
                if task is not None
                and task.terminal_outcome == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                else "forward_not_verified"
            )
        record = next(
            (
                self.children.get(item["child_id"])
                for item in self.children.declarations_for_task(task.task_id)
                if item["operation_id"] == operation.operation_id
            ),
            None,
        )
        if (
            record is None
            or not record.terminal
            or record.normalized_outcome != "succeeded_verified"
        ):
            raise refuse("forward_not_verified")
        if record.dispatch_intent is None or record.dispatch_count != 1:
            raise refuse("forward_not_dispatched")
        prior = operation.current_config
        forward_result = operation.proposed_config
        if (
            not isinstance(prior, dict)
            or not isinstance(forward_result, dict)
            or scene_configuration_contract.state_errors(operation.target_id, prior)
            or scene_configuration_contract.proposed_errors(
                operation.target_id, forward_result
            )
        ):
            raise refuse("prior_state_missing")
        if record.evidence.get("resulting_state_fingerprint") != (
            resource_fingerprint(
                scene_configuration_contract.RESOURCE_TYPE, forward_result
            )
        ):
            raise refuse("forward_not_verified")
        changed = scene_configuration_contract.changed_fields(prior, forward_result)
        if not changed:
            raise refuse("forward_not_dispatched")
        lease = self.service._scene_configuration_planning_lease(
            operation.target_id
        )
        async with lease:
            try:
                request = scene_configuration_planning.restore_request(
                    operation.target_id, prior
                )
                gateway = self.service.scene_configuration_gateway
                if gateway is None:
                    raise scene_configuration_planning.Refusal(
                        "scene_configuration_provider_unavailable",
                        kind="unavailable",
                    )
                prepared = await scene_configuration_planning.prepare(
                    gateway, request, restore=True
                )
            except scene_configuration_planning.Refusal as exc:
                raise refuse(
                    "scene_configuration_rollback_baseline_drift"
                    if exc.reason_code == scene_configuration_planning.NO_CHANGE
                    else exc.reason_code
                ) from None
            item = prepared.items[0]
            # Any drift since the verified forward result (configuration,
            # metadata or registry identity) refuses the restore.
            if not scene_configuration_contract.exactly_equal(
                scene_configuration_contract.normalize_state(item.current),
                scene_configuration_contract.normalize_state(forward_result),
            ):
                raise refuse("scene_configuration_rollback_baseline_drift")
            lease.require_current()
            created = await self.service._create_scene_configuration_plan(
                prepared,
                caller_context={
                    "rollback_source_plan_id": source_plan.plan_id,
                    "rollback_model": "hamcp071-scene-configuration-restore-v1",
                },
                _before_persist=lease.require_current,
            )
        rollback_plan = self.service._load(created["plan_id"])
        source_plan.rollback.available = True
        source_plan.rollback.status = "governed_plan_created"
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": [item.operation_id],
            "operations_excluded": [],
            "restored_fields": list(changed),
            "rollback_disclosure": scene_configuration_planning.ROLLBACK_DISCLOSURE,
            "provider_dispatch_occurred": False,
        }

    async def _create_entity_metadata_rollback(
        self, source_plan: Any, task: Any, lease: Any
    ) -> dict[str, Any]:
        """Plan the reverse of one verified entity metadata update (§8).

        The reverse plan restores the forward plan's prior value of every
        touched field.  It is refused unless the forward child dispatched once
        and was exactly verified, its prior entry is persisted, and the live
        entry still matches the forward result.  Nothing is dispatched here.
        """

        def refuse(reason: str) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "provider_dispatch_occurred": False,
                },
            )

        if len(source_plan.operations) != 1:
            raise refuse("forward_not_verified")
        operation = source_plan.operations[0]
        if (
            task is None
            or task.state != ExecutionTaskState.SUCCEEDED_VERIFIED
            or task.terminal_outcome != "succeeded_verified"
        ):
            # A forward that ended "desired state already present; not
            # dispatched" made no change, so there is nothing to reverse.
            raise refuse(
                "forward_not_dispatched"
                if task is not None
                and task.terminal_outcome
                == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                else "forward_not_verified"
            )
        record = next(
            (
                self.children.get(item["child_id"])
                for item in self.children.declarations_for_task(task.task_id)
                if item["operation_id"] == operation.operation_id
            ),
            None,
        )
        if (
            record is None
            or not record.terminal
            or record.normalized_outcome != "succeeded_verified"
        ):
            raise refuse("forward_not_verified")
        if record.dispatch_intent is None or record.dispatch_count != 1:
            raise refuse("forward_not_dispatched")
        prior = operation.current_config
        forward_final = operation.proposed_config
        if (
            not isinstance(prior, dict)
            or not isinstance(forward_final, dict)
            or entity_metadata_entry_errors(operation.target_id, prior)
        ):
            raise refuse("prior_state_missing")
        forward_result = {
            key: value
            for key, value in forward_final.items()
            if key != ENTITY_METADATA_BINDINGS_KEY
        }
        if record.evidence.get(
            "resulting_state_fingerprint"
        ) != entity_metadata_entry_fingerprint(forward_result):
            raise refuse("forward_not_verified")
        restore = deepcopy(forward_result)
        for name in ENTITY_METADATA_MANAGED_FIELDS:
            if name in prior:
                restore[name] = deepcopy(prior[name])
            else:
                restore.pop(name, None)
        request = entity_metadata_planning.EntityMetadataRequest(
            operation.target_id, {}, 120
        )
        try:
            if self.service.entity_metadata_gateway is None:
                raise entity_metadata_planning.EntityMetadataRefusal(
                    "entity_metadata_provider_unavailable", kind="unavailable"
                )
            prepared = await entity_metadata_planning.prepare(
                self.service.entity_metadata_gateway,
                self.service.entity_metadata_snapshot_reader,
                request,
                current_override=forward_result,
                final_override=restore,
                global_reader=getattr(self.service, "global_reference_snapshot_reader", None),
            )
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self.service._entity_metadata_refusal_error(
                exc, {"entity_id": operation.target_id}
            ) from None
        if prepared.no_change is not None:
            raise refuse("forward_not_verified")
        lease.require_current()
        created = await self.service._create_configuration_plan(
            title=f"Rollback governed change {source_plan.plan_id}"[:160],
            description=entity_metadata_planning.ROLLBACK_DISCLOSURE.format(
                plan_id=source_plan.plan_id
            ),
            operations=[
                {
                    "operation_id": "rollback_entity_metadata",
                    "resource_type": ENTITY_METADATA_RESOURCE_TYPE,
                    "action": "update",
                    "target_id": operation.target_id,
                    "proposed_config": prepared.final,
                }
            ],
            caller_context={
                "rollback_source_plan_id": source_plan.plan_id,
                "rollback_model": "f3-governed-rollback-plan-v1",
            },
            _entity_metadata_context=prepared,
        )
        rollback_plan = self.service._load(created["plan_id"])
        source_plan.rollback.available = True
        source_plan.rollback.status = "governed_plan_created"
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": "rollback_plan_created",
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "operations_to_restore": ["rollback_entity_metadata"],
            "operations_excluded": [],
            "restored_fields": list(prepared.touched),
            "rollback_disclosure": entity_metadata_planning.ROLLBACK_DISCLOSURE.format(
                plan_id=source_plan.plan_id
            ),
            "provider_dispatch_occurred": False,
        }

    async def _create_availability_exposure_rollback(
        self, source_plan: Any, task: Any, lease: Any
    ) -> dict[str, Any]:
        """Plan the reverse of a verified 069B plan's children (OD-8).

        Only children that dispatched once and were exactly verified are
        reversed; the others are listed as excluded.  Every reversed entity's
        live entry must still match its verified readback, a prior exposure
        preference that was unset is not restorable, and nothing is
        dispatched here.
        """

        def refuse(reason: str, **extra: Any) -> GovernanceError:
            return GovernanceError(
                ErrorCode.ROLLBACK_NOT_AVAILABLE,
                details={
                    "resource_id": source_plan.plan_id,
                    "reason": reason,
                    "provider_dispatch_occurred": False,
                    **extra,
                },
            )

        if task is None or task.state not in {
            ExecutionTaskState.SUCCEEDED_VERIFIED,
            ExecutionTaskState.MANUAL_REVIEW_REQUIRED,
            ExecutionTaskState.FAILED_POST_DISPATCH,
        }:
            raise refuse("forward_not_verified")
        records = {
            item["operation_id"]: self.children.get(item["child_id"])
            for item in self.children.declarations_for_task(task.task_id)
        }
        resource_types = {
            operation.resource_type for operation in source_plan.operations
        }
        if len(resource_types) != 1 or not resource_types <= set(
            AVAILABILITY_EXPOSURE_RESOURCE_TYPES
        ):
            raise refuse("forward_not_verified")
        reversed_ids: list[str] = []
        excluded: list[str] = []
        fingerprints: dict[str, str] = {}
        inverses: set[str] = set()
        assistants: set[str | None] = set()
        for operation in source_plan.operations:
            record = records.get(operation.operation_id)
            if (
                record is None
                or not record.terminal
                or record.normalized_outcome != "succeeded_verified"
                or record.dispatch_intent is None
                or record.dispatch_count != 1
            ):
                excluded.append(operation.operation_id)
                continue
            prior = operation.current_config
            final = operation.proposed_config
            bindings = (
                final.get(AVAILABILITY_EXPOSURE_BINDINGS_KEY)
                if isinstance(final, dict)
                else None
            )
            resulting = record.evidence.get("resulting_state_fingerprint")
            if (
                not isinstance(prior, dict)
                or not isinstance(bindings, dict)
                or availability_exposure_entry_errors(operation.target_id, prior)
                or not isinstance(resulting, str)
            ):
                raise refuse("prior_state_missing")
            assistant = bindings.get("assistant")
            try:
                inverse = entity_availability_exposure_planning.inverse_operation(
                    bindings.get("operation"), prior, assistant
                )
            except entity_metadata_planning.EntityMetadataRefusal as exc:
                raise refuse(exc.reason_code, entity_id=operation.target_id) from None
            inverses.add(inverse)
            assistants.add(assistant)
            reversed_ids.append(operation.target_id)
            fingerprints[operation.target_id] = resulting
        if not reversed_ids:
            raise refuse(
                "forward_not_dispatched"
                if task.terminal_outcome == ENTITY_METADATA_NOT_DISPATCHED_OUTCOME
                or not any(
                    record is not None and record.dispatch_count
                    for record in records.values()
                )
                else "forward_not_verified"
            )
        if len(inverses) != 1 or len(assistants) != 1:
            # One plan approves one operation; mixed priors are not merged.
            raise refuse("rollback_inverse_not_uniform")
        request = entity_availability_exposure_planning.Request(
            inverses.pop(), tuple(reversed_ids), assistants.pop(), 120
        )
        # HAMCP-069B M1: the service-layer admission check precedes every
        # planning read, even when this runtime was composed without Core.
        self.service._availability_exposure_core(request.resource_type)
        try:
            if self.service.entity_availability_exposure_gateway is None:
                raise entity_metadata_planning.EntityMetadataRefusal(
                    "entity_availability_exposure_provider_unavailable",
                    kind="unavailable",
                )
            prepared = await entity_availability_exposure_planning.prepare(
                self.service.entity_availability_exposure_gateway,
                self.service.entity_availability_exposure_snapshot_reader,
                request,
                rollback_fingerprints=fingerprints,
                global_reader=getattr(self.service, "global_reference_snapshot_reader", None),
            )
        except entity_metadata_planning.EntityMetadataRefusal as exc:
            raise self.service._entity_metadata_refusal_error(exc, {}) from None
        lease.require_current()
        disclosure = entity_availability_exposure_planning.ROLLBACK_DISCLOSURE.format(
            plan_id=source_plan.plan_id
        )
        created = await self.service._create_availability_exposure_plan(
            prepared,
            title=f"Rollback governed change {source_plan.plan_id}",
            description=disclosure,
            caller_context={
                "rollback_source_plan_id": source_plan.plan_id,
                "rollback_model": "f3-governed-rollback-plan-v1",
            },
            _before_persist=lease.require_current,
        )
        rollback_plan = self.service._load(created["plan_id"])
        source_plan.rollback.available = True
        source_plan.rollback.status = "governed_plan_created"
        source_plan.rollback.requested_at = self.service._timestamp()
        source_plan.rollback.request_id = rollback_plan.plan_id
        self.service._record(source_plan, "rollback_plan_created", "success")
        return {
            "status": (
                "rollback_partial_plan_created"
                if excluded
                else "rollback_plan_created"
            ),
            "source_plan_id": source_plan.plan_id,
            "rollback_plan_id": rollback_plan.plan_id,
            "approval_required": True,
            "plan_hash": self.service.plan_hash(rollback_plan),
            "rollback_operation": request.operation,
            "entities_to_restore": list(request.entity_ids),
            "operations_excluded": excluded,
            "rollback_disclosure": disclosure,
            "provider_dispatch_occurred": False,
        }

    def decorate_task(
        self, task: Any, *, facts: DispatchFacts | None = None
    ) -> dict[str, Any]:
        try:
            return self._decorate_task(task, facts=facts)
        except Exception:
            self._readiness_fault("task_projection:" + task.task_id)
            raise

    def _decorate_task(
        self, task: Any, *, facts: DispatchFacts | None = None
    ) -> dict[str, Any]:
        value = self.service._public_task(task)
        facts = facts if facts is not None else self.dispatch_facts_for_task(task)
        if task.legacy_projection.get("execution_authority") != F3_EXECUTION_AUTHORITY:
            refusal = self.pre_dispatch_refusal(task)
            if refusal is not None:
                value[pre_dispatch_reasons.SUMMARY_KEY] = refusal
            return self.public_task_facts(value, task, facts)
        rows = self._public_child_projection(task)
        value["f3_children"] = [item["detail"] for item in rows]
        refusal = self.pre_dispatch_refusal(task, rows=rows)
        if refusal is not None:
            value[pre_dispatch_reasons.SUMMARY_KEY] = refusal
        # HAMCP-181: one shared projection for every dispatch field.  The
        # #253 values below are re-applied verbatim (value-identical rule).
        value.update(facts.public_fields())
        value.update(self.scene_scope_fields(task))
        if facts.not_sent and facts.setter_not_sent:
            value.update(SETTER_NOT_SENT_FIELDS)
            for detail in value["f3_children"]:
                if detail["dispatch_count"]:
                    detail[SETTER_CALL_NOT_SENT] = True
                    detail["dispatch_count_basis"] = SETTER_NOT_SENT_COUNTS_BASIS
        if self._is_terminal_zero_dispatch_parent(task):
            # The schema-1 verification summary is historical durable
            # evidence. Normalize only its child rows from the same canonical
            # projection used by f3_children, leaving the parent's causal
            # state, terminal outcome, status, and last_error untouched.
            value["verification_summary"] = {
                **value["verification_summary"],
                "children": [item["summary"] for item in rows],
            }
        return dispatch_projection.qualify_counters(value, facts)

    def pre_dispatch_refusal(
        self, task: Any, *, rows: list[dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        """HAMCP-249: the parent's pre-dispatch refusal reason, or ``None``.

        The persisted reason wins.  A task terminalized before reasons were
        persisted is projected from its failed child's durable terminal
        event codes, else reads ``unknown_legacy``; nothing is rewritten.
        An F3 ``manual_review_required`` parent names a reason only when a
        later child was refused before dispatch after an earlier child
        completed; any other manual review has none.
        """

        f3 = task.legacy_projection.get("execution_authority") == F3_EXECUTION_AUTHORITY
        partial = f3 and task.state == ExecutionTaskState.MANUAL_REVIEW_REQUIRED
        if task.state != ExecutionTaskState.FAILED_PRE_DISPATCH and not partial:
            return None
        stored = pre_dispatch_reasons.recorded(
            task.verification_summary.get(pre_dispatch_reasons.SUMMARY_KEY)
        )
        if stored is not None:
            detail = stored["detail"]
            if isinstance(detail, str) and detail.endswith(
                _RESTORE_WHOLE_BACKUP_STORED
            ):
                stored["detail"] = (
                    detail.removesuffix(_RESTORE_WHOLE_BACKUP_STORED)
                    + _RESTORE_WHOLE_BACKUP
                )
            return stored
        if not f3:
            return pre_dispatch_reasons.legacy_f1_refusal(task.last_error, task.target)
        rows = rows if rows is not None else self._public_child_projection(task)
        return next(
            (
                item["detail"]["pre_dispatch_reason"]
                for item in rows
                if item["detail"]["pre_dispatch_reason"] is not None
            ),
            None if partial else pre_dispatch_reasons.unknown_legacy(),
        )

    def _public_child_projection(self, task: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        lock_records = self.locks.records()
        for declaration in self.children.declarations_for_task(task.task_id):
            record = self.children.get(declaration["child_id"])
            runtime = self.children.runtime(declaration["child_id"])
            state, outcome = self._orphaned_child_state(task, record)
            dispatch_count = 0 if record is None else record.dispatch_count
            rows.append(
                {
                    "detail": {
                        "child_execution_id": declaration["child_id"],
                        "operation_id": declaration["operation_id"],
                        "ordinal": declaration["operation_ordinal"],
                        "prepared_operation_hash": declaration[
                            "prepared_operation_hash"
                        ],
                        "state": state,
                        "normalized_outcome": outcome,
                        "dispatch_count": dispatch_count,
                        "lock_recovery": self._lock_recovery_diagnostics(
                            declaration, record, runtime, lock_records
                        ),
                        "evidence_deadline": (
                            None
                            if record is None
                            or record.dispatch_intent is None
                            else record.dispatch_intent["evidence_deadline"]
                        ),
                        "selective_hold_keys": declaration[
                            "selective_hold_keys"
                        ],
                        # HAMCP-249: derived from the durable terminal event.
                        "pre_dispatch_reason": pre_dispatch_reasons.child_reason(
                            declaration, record
                        ),
                        **self._public_created_identity(declaration),
                        "operational_outcome": self._public_addon_outcome(
                            declaration
                        ),
                    },
                    "summary": {
                        "child_execution_id": declaration["child_id"],
                        "operation_id": declaration["operation_id"],
                        "ordinal": declaration["operation_ordinal"],
                        "state": state,
                        "normalized_outcome": outcome,
                        "dispatch_count": dispatch_count,
                        "terminal": state == "terminal",
                    },
                }
            )
        return rows

    def _public_addon_outcome(
        self, declaration: dict[str, Any]
    ) -> dict[str, Any] | None:
        """HAMCP-809 (A2-R1-05): the recorded add-on outcome, read-only.

        ``None`` means no readable add-on dispatch or read-back is recorded
        for this child's own operation (A1-03). No Home Assistant or
        Supervisor read is made here.
        """

        value = self.addon_outcomes.get(declaration["child_id"])
        if value is None or value["operation"] != _OPERATION_FOR_CAPABILITY.get(
            declaration["capability_id"]
        ):
            return None
        readback = deepcopy(value["readback"])
        if value["operation"] == "set_addon_options" and readback is not None:
            # A2-R1-05: current availability needs the descriptor this
            # process still holds; a restart or eviction loses it.
            readback["rollback_available"] = bool(
                readback["rollback_descriptor_prepared"]
                and self.operational_adapter.addon_options_rollback_descriptor(
                    declaration["plan_id"]
                )
                is not None
            )
        return {
            "operation": value["operation"],
            "dispatch": deepcopy(value["dispatch"]),
            "readback": readback,
        }

    def _public_created_identity(self, declaration: dict[str, Any]) -> dict[str, Any]:
        """HAMCP-417 (E049): the recorded creation-identity capture, read-only.

        Projects the HAMCP-298 sidecar record of this child only when it is
        bound to this child's plan and operation.  ``None`` means no capture
        is recorded: the child is not a verified create, or its capture was
        not stored.  No Home Assistant read is made here.
        """

        value = self.created_identities.get(declaration["child_id"])
        if (
            value is None
            or value["plan_id"] != declaration["plan_id"]
            or value["operation_id"] != declaration["operation_id"]
        ):
            return {"created_identity_capture": None, "created_identity": None}
        identity = value["identity"]
        return {
            "created_identity_capture": value["outcome"],
            "created_identity": None
            if identity is None
            else {
                key: identity[key]
                for key in created_object_identity.PUBLIC_IDENTITY_FIELDS
            },
        }

    def _lock_recovery_diagnostics(self, declaration, record, runtime, lock_records):
        """Bounded projection; never an authority to release or dispatch."""
        related = [item for item in lock_records if item.task_id == declaration["child_id"]]
        now = self.service.now()
        active = sum(item.conflict_hold or datetime.fromisoformat(item.lease_expires_at) > now
                     for item in related)
        missing = record is not None and self._rows_unrecorded(record, related)
        result = runtime["reconciliation_result"]
        category = {
            "unrecorded_locks_authority_unresolved": "ownership_proof_unavailable",
            "unrecorded_locks_storage_error": "storage_error",
            "unrecorded_locks_unexpected_error": "unexpected_error",
        }.get(result)
        return {
            "retained_lock_count": len(related), "active_lock_count": active,
            "expired_lock_count": len(related) - active,
            "token_persistence": "missing" if missing else (
                "persisted" if record is not None and record.lock_tokens else "none_recorded"),
            "waiting_for_claim_expiry": bool(missing and datetime.fromisoformat(record.claim_expires_at) > now),
            "last_reconciliation_at": runtime["last_reconciliation_at"],
            "last_failure_category": category,
            "requires_manual_intervention": category == "ownership_proof_unavailable",
            "next_retry_at": runtime["next_eligible_at"],
        }

    def reconciliation_items(self) -> list[dict[str, Any]]:
        try:
            return self._reconciliation_items()
        except Exception:
            self._readiness_fault("reconciliation")
            raise

    def _reconciliation_items(self) -> list[dict[str, Any]]:
        return self._run_reconciliation_steps()

    def _readable_parent(self, task_id: str) -> Any | None:
        """The parent task, or None when its record is gone or unusable.

        HAMCP-829: one bad task record must not take the whole list away.
        Nothing is concluded from None: the item stays in the list.
        """

        try:
            return self.service.task_repository.get(task_id)
        except ExecutionTaskStorageError:
            return None

    def _undo_may_hold(
        self, child_id: str, *, health_data: Any, page: bool = False
    ) -> bool:
        """Whether an ended step may keep its rows for an undo.

        HAMCP-829: it may when its plan or task cannot be used. This only
        keeps the step in the list; no release is decided here. HAMCP-878: on
        the page also when another step of its change cannot be read.
        """

        try:
            return self._inverse_context_or_missing(
                child_id, health_data=health_data
            ) != (None, frozenset())
        except (GovernanceError, ExecutionTaskStorageError):
            return True
        except ExecutionStorageError:
            if not page:
                raise
            self._readiness_fault("reconciliation")
            return True

    def _step_is_unreadable(self, child_id: str) -> bool:
        """The page goes on without this step's record; the fault is noted."""

        try:
            self.children.record_and_runtime(child_id)
        except ExecutionStorageError:
            self._readiness_fault("reconciliation")
            return True
        return False

    def reconciliation_page(self) -> dict[str, Any]:
        """The list of the page: the items and whether there are more.

        HAMCP-878: also the holds no listed task leads to, found from their
        lock rows. Their task is gone, or their change is set aside.
        """

        try:
            return self._reconciliation_page()
        except Exception:
            self._readiness_fault("reconciliation")
            raise

    def _reconciliation_page(self) -> dict[str, Any]:
        limit = RECONCILIATION_LIST_LIMIT
        lock_records = self.locks.records()
        held = frozenset(row.task_id for row in self._f3_hold_rows(lock_records))
        items = self._run_reconciliation_steps(limit=limit + 1, page_holds=held)
        if len(items) <= limit:
            listed = {item["child_id"] for item in items}
            for child_id in sorted(held - listed):
                items.append(self._hold_item(child_id, lock_records))
                if len(items) > limit:
                    break
        return {"items": items[:limit], "more": len(items) > limit}

    def reconciliation_item(self, child_id: str) -> dict[str, Any] | None:
        """HAMCP-878: one item of that list by its id, wherever it stands."""

        try:
            return self._reconciliation_item(child_id)
        except Exception:
            self._readiness_fault("reconciliation")
            raise

    def _reconciliation_item(self, child_id: str) -> dict[str, Any] | None:
        if not SHA256_PATTERN.fullmatch(child_id):
            return None
        lock_records = self.locks.records()
        if any(
            row.task_id == child_id for row in self._f3_hold_rows(lock_records)
        ):
            return self._hold_item(child_id, lock_records)
        # None without a record; a damaged one raises, as in the list.
        self.children.get(child_id)
        try:
            declaration = self.children.declaration(child_id)
        except ExecutionRecordCorrupt:
            # The same error means a record that is not there and one that
            # broke after the read above. Only a name that is gone is absent.
            try:
                stored = listed_names(
                    self.children.root, self.children._record_name(child_id)
                )
            except OSError as exc:
                raise ExecutionStorageError(
                    "F3 child records cannot be listed"
                ) from exc
            if stored:
                raise
            return None
        if (
            declaration["public_task_id"]
            not in self.service.task_repository.f3_task_ids()
        ):
            return None
        items = self._run_reconciliation_steps(
            declarations=(declaration,), page_holds=frozenset()
        )
        return items[0] if items else None

    @staticmethod
    def _f3_hold_rows(lock_records: Any) -> list[Any]:
        """The holds of F3 steps. Fan, power and device holds have own pages."""

        return [
            row for row in lock_records
            if row.conflict_hold and SHA256_PATTERN.fullmatch(row.task_id)
        ]

    def _is_set_aside(self, child_id: str, plan_id: str, task_id: str | None) -> bool:
        """HAMCP-777: this step belongs to a change that was set aside."""

        plans = self.service.repository.set_aside
        tasks = self.service.task_repository.set_aside
        return (
            child_id in self.locks.set_aside_locks().steps
            or child_id in plans.step_ids | tasks.step_ids
            or plan_id in plans.plan_ids | tasks.plan_ids
            or task_id in plans.task_ids | tasks.task_ids
        )

    def _hold_item(self, child_id: str, lock_records: Any) -> dict[str, Any]:
        """One hold as the page shows it, also when its record cannot be read.

        ``hold_note`` says why the page offers no action for it.
        """

        rows = [row for row in lock_records if row.task_id == child_id]
        try:
            item = self._run_reconciliation_steps(
                declarations=(self.children.declaration(child_id),), keep_all=True
            )[0]
        except ExecutionStorageError:
            item = {
                "child_id": child_id,
                "public_task_id": None,
                "plan_id": rows[0].plan_id,
                "operation_id": rows[0].operation_id,
                "ordinal": None,
                "target": None,
                "prepared_hash": None,
                "state": "unreadable",
                "normalized_outcome": None,
                "intent_timestamp": None,
                "evidence_deadline": None,
                "dispatch_count": None,
                "dispatch_phase": "unknown",
                "provider_response_received": None,
                "observation_count": None,
                "verification_count": None,
                "selective_hold_keys": [row.key for row in rows],
                "hold_tokens": [],
                "record_generation": None,
                "reason_codes": [],
                "last_reconciliation_at": None,
                "last_readback_summary": None,
                "hold_note": _UNREADABLE_HOLD_NOTE,
            }
        if self._is_set_aside(child_id, rows[0].plan_id, item["public_task_id"]):
            step = self.locks.set_aside_locks().steps.get(child_id)
            ends = step is not None and step.ends_after_send
            item["hold_note"] = (
                _SET_ASIDE_HOLD_NOTE
                + (_ENDS_AFTER_SEND + " " if ends else "")
                + _RESTORE_WHOLE_BACKUP
            )
        return item

    def _run_reconciliation_steps(self, **options: Any) -> list[dict[str, Any]]:
        steps = self._reconciliation_steps(**options)
        while True:
            try:
                next(steps)
            except StopIteration as complete:
                return complete.value

    def _reconciliation_steps(
        self,
        health_data=None,
        *,
        limit: int = RECONCILIATION_LIST_LIMIT,
        declarations: Any = None,
        keep_all: bool = False,
        page_holds: frozenset[str] | None = None,
    ):
        """The items, also of given ``declarations`` or without the filters.

        ``page_holds`` is only for the page: the steps with a hold. One whose
        record cannot be read is left out here, and the page adds it from its
        lock rows. For everybody else it stops the list as before.
        """

        items = []
        lock_records = (self.locks.records() if health_data is None
                        else health_data["lock_records"])
        lock_task_ids = {item.task_id for item in lock_records}
        # HAMCP-738 D2 (D2-3): every F3 parent, terminal ones too, from the
        # task index; no parent record is read for its identifier.
        declarations = declarations if declarations is not None else (
            (item for task_id in self.service.task_repository.f3_task_ids()
             for item in self.children.declarations_for_task(task_id))
            if health_data is None else
            (item for task in health_data["parents"].values()
             if task.legacy_projection.get("execution_authority") == F3_EXECUTION_AUTHORITY
             for item in health_data["manifests"].get(task.task_id, {}).get("declarations", ()))
        )
        for declaration in sorted(declarations, key=lambda item: (
            item["public_task_id"], item["operation_ordinal"]
        )):
            yield
            child_id = declaration["child_id"]
            if page_holds and child_id in page_holds and self._step_is_unreadable(
                child_id
            ):
                continue
            record = (self.children.get(child_id) if health_data is None
                      else health_data["records"][child_id])
            runtime = (self.children.runtime(child_id) if health_data is None
                       else health_data["envelopes"][child_id]["runtime"])
            parent = (self._readable_parent(declaration["public_task_id"])
                      if health_data is None else health_data["parents"][declaration["public_task_id"]])
            cleanup_pending = self._orphan_cleanup_pending(
                parent=parent,
                declaration=declaration,
                record=record,
                runtime=runtime,
                lock_records=lock_records,
            )
            if (
                not keep_all
                and record is not None
                and record.terminal
                and not runtime["selective_hold_tokens"]
                and not cleanup_pending
                # HAMCP-263 R1: unfinished terminal-parent lock cleanup is
                # pending reconciliation work until its marker clears.
                and runtime["reconciliation_result"]
                != TERMINAL_PARENT_CLEANUP_PENDING
                # HAMCP-797: also a child whose plan or task is gone.
                and not (declaration["child_id"] in lock_task_ids
                         and self._undo_may_hold(
                             declaration["child_id"], health_data=health_data,
                             page=page_holds is not None,
                         ))
            ):
                continue
            if record is None and parent is not None and not keep_all:
                # A child that never started, under a terminal parent that
                # never dispatched, is not pending reconciliation work.
                projected_state, _ = self._orphaned_child_state(parent, record)
                if (
                    projected_state == "terminal"
                    and declaration["child_id"] not in lock_task_ids
                ):
                    continue
            # HAMCP-181 S18: the counters below are qualified by one projection.
            item_facts = child_facts(
                record,
                capability=declaration.get("capability_id"),
                child_id=declaration["child_id"],
            )
            items.append(
                {
                    "child_id": declaration["child_id"],
                    "public_task_id": declaration["public_task_id"],
                    "plan_id": declaration["plan_id"],
                    "operation_id": declaration["operation_id"],
                    "ordinal": declaration["operation_ordinal"],
                    "target": f"{declaration['target_type']}:{declaration['target_id']}",
                    "prepared_hash": declaration["prepared_operation_hash"],
                    "state": (
                        projected := self._orphaned_child_state(
                            parent, record
                        )
                        if parent is not None or record is not None
                        else ("not_started", None)
                    )[0],
                    "normalized_outcome": projected[1],
                    "intent_timestamp": None if record is None or record.dispatch_intent is None else record.dispatch_intent["committed_at"],
                    "evidence_deadline": None if record is None or record.dispatch_intent is None else record.dispatch_intent["evidence_deadline"],
                    "dispatch_count": 0 if record is None else record.dispatch_count,
                    "dispatch_phase": item_facts.phase,
                    "attempt_counts_basis": item_facts.attempt_counts_basis,
                    "provider_response_received": False if record is None else record.provider_response_received,
                    "observation_count": 0 if record is None else record.observation_attempts,
                    "verification_count": 0 if record is None else record.verification_attempts,
                    "selective_hold_keys": declaration["selective_hold_keys"],
                    "hold_tokens": runtime["selective_hold_tokens"],
                    "record_generation": runtime["record_generation"],
                    "reason_codes": [] if record is None else [
                        value
                        for event in record.events[-4:]
                        for value in event.get("diagnostic_codes", [])
                    ][:16],
                    "last_reconciliation_at": runtime["last_reconciliation_at"],
                    "reconciliation_result": runtime["reconciliation_result"],
                    "last_readback_summary": runtime["last_readback_summary"],
                    "lock_recovery": self._lock_recovery_diagnostics(
                        declaration, record, runtime, lock_records
                    ),
                }
            )
            if len(items) >= limit:
                break
        return items

    async def _read_only_reconciliation(
        self,
        *,
        plan: Any,
        task: Any,
        declaration: dict[str, Any],
        record: Any,
        expected: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read once and store a summary; return it and the stored facts.

        With ``expected`` the summary is stored only if nobody else changed
        the record during the read. Otherwise nothing is stored and it refuses.
        """

        if record.dispatch_intent is None:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
        prepared, _requests = await self._load_prepared(
            plan,
            task,
            readback_child_id=declaration["child_id"],
        )
        operation = prepared[declaration["operation_ordinal"]]
        adapter = self.registry.adapter(declaration["capability_id"])
        adapter = _ReadbackOnlyRecoveryAdapter(
            self._unsigned_profile_admission(plan, adapter)
        )
        # The read may store evidence itself; that write moves the binding on.
        bound = None if expected is None else [expected]
        token = _ACTIVE_F3_CHILD.set(declaration["child_id"])
        bound_token = _BOUND_CHILD_FACTS.set(bound)
        try:
            observation = await adapter.observe(operation, None)
            verification = await adapter.verify(operation, observation)
        except ExecutionClaimLost as exc:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE) from exc
        finally:
            _BOUND_CHILD_FACTS.reset(bound_token)
            _ACTIVE_F3_CHILD.reset(token)
        outcome = getattr(verification.outcome, "value", verification.outcome)
        observed_hash = (
            getattr(verification, "resulting_state_fingerprint", None)
            or getattr(verification, "evidence_hash", None)
        )
        summary = {
            "status": str(outcome),
            "verified": getattr(verification, "verified", None) is True,
            "observed_hash": observed_hash,
            "checked_at": self.service.now().isoformat(),
        }
        try:
            stored = self.children.update_runtime(
                declaration["child_id"],
                changes={"last_readback_summary": summary},
                expected=None if bound is None else bound[0],
            )
        except ExecutionClaimLost as exc:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE) from exc
        return summary, stored

    def _audit_reconciliation_action(
        self,
        *,
        task: Any,
        declaration: dict[str, Any],
        action: str,
        authorized_principal: str,
        result: str,
    ) -> None:
        if self.service.audit is not None:
            self.service.audit.write(
                {
                    "event": "f3_private_reconciliation_action",
                    "request_id": declaration["request_id"],
                    "access": "write",
                    "operation_class": "f3_private_reconciliation",
                    "task_id": task.task_id,
                    "child_execution_id": declaration["child_id"],
                    "plan_id": declaration["plan_id"],
                    "operation_id": declaration["operation_id"],
                    "capability_identity": declaration["capability_id"],
                    "target_type": declaration["target_type"],
                    "target_id": declaration["target_id"],
                    "action": action,
                    "authority_hash": stable_hash(
                        {"principal": authorized_principal}
                    ),
                    "outcome": result,
                    "result_status": "success",
                    "fallback_occurred": False,
                    "fallback": "none",
                }
            )

    @staticmethod
    def _require_ingress_principal(authorized_principal: Any) -> None:
        if (
            not isinstance(authorized_principal, str)
            or not 1 <= len(authorized_principal) <= 180
            or not authorized_principal.startswith("home_assistant_admin_ingress:")
        ):
            raise GovernanceError(ErrorCode.AUTHENTICATION_FAILURE)

    async def reconcile_child(
        self,
        *,
        child_id: str,
        action: str,
        record_generation: int,
        prepared_hash: str,
        hold_generation_binding: str,
        authorized_principal: str,
    ) -> dict[str, Any]:
        allowed = {
            "rerun_observation",
            "rerun_verification",
            "retain_hold",
            "release_hold_after_verified_resolution",
            "close_manual_review_unresolved",
            "create_governed_rollback_plan",
        }
        if action not in allowed:
            raise GovernanceError(ErrorCode.INVALID_REQUEST)
        self._require_ingress_principal(authorized_principal)
        declaration = self.children.declaration(child_id)
        runtime = self.children.runtime(child_id)
        if (
            runtime["record_generation"] != record_generation
            or declaration["prepared_operation_hash"] != prepared_hash
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
        hold_tokens = runtime["selective_hold_tokens"]
        expected_hold_generation_binding = ",".join(
            f"{item['key']}:{item['generation']}" for item in hold_tokens
        )
        if expected_hold_generation_binding != hold_generation_binding:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
        plan = self.service._load_for_projection(declaration["plan_id"])
        task = self.service._load_task(declaration["public_task_id"])
        record = self.children.get(child_id)
        historical_policy = bool(
            plan.policy_decision is not None
            and plan.policy_decision.policy_version != POLICY_VERSION
        )
        if historical_policy and (
            record is None
            or record.dispatch_intent is None
            or action == "create_governed_rollback_plan"
        ):
            # Historical policy can retain only readback/reconciliation for
            # an already durable intent. It can never initialize a child,
            # dispatch another operation, or create new rollback authority.
            raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
        if action in {"rerun_observation", "rerun_verification"}:
            if record is None or record.dispatch_intent is None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            if record.terminal:
                await self._read_only_reconciliation(
                    plan=plan,
                    task=task,
                    declaration=declaration,
                    record=record,
                )
            else:
                if self._waits_for_core(
                    declaration, record, now=self.service.now()
                ):
                    self._refuse_sent_task_in_window(task, waiting=True)
                prepared, requests = await self._load_prepared(
                    plan,
                    task,
                    readback_child_id=child_id,
                )
                await self._execute_child(
                    plan,
                    task,
                    declaration,
                    prepared[declaration["operation_ordinal"]],
                    requests,
                    readback_only=True,
                )
                self._project(plan, task)
            outcome = "read_only_reconciliation_completed"
        elif action == "retain_hold":
            # A decided release keeps its tokens until its audit is delivered.
            if not hold_tokens or runtime["hold_release_authority"] is not None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            outcome = "hold_retained"
        elif action == "release_hold_after_verified_resolution":
            if (
                record is None
                or not hold_tokens
                or runtime["hold_release_authority"] is not None
                # HAMCP-797: rows that do not match are never released here.
                or self._hold_mismatch_contained(
                    declaration, record, runtime, self.locks.records()
                )
            ):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            # HAMCP-878: the stores find a file by its name. Both records must
            # be the declared ones, and each be there exactly once, before
            # anything is read or decided.
            try:
                differ = self._surviving_records_differ(declaration, frozenset())
            except ChangePlanStorageError as exc:
                raise GovernanceError(ErrorCode.CHANGE_PLAN_STORAGE_ERROR) from exc
            except ExecutionTaskStorageError as exc:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                ) from exc
            if differ or not self._stored_records_are_alone(
                declaration, frozenset()
            ):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            # HAMCP-797 (R220-07): bound to the record this request named, and
            # then to the generation that storing the summary returns.
            summary, bound = await self._read_only_reconciliation(
                plan=plan,
                task=task,
                declaration=declaration,
                record=record,
                expected=runtime,
            )
            if not summary["verified"]:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            try:
                self._hold_owner(declaration, record, hold_tokens)
            except GovernanceError:
                if (
                    self.children.runtime(child_id)["record_generation"]
                    != bound["record_generation"]
                ):
                    # Another release finished meanwhile; this one is refused.
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_INVALID_STATE
                    ) from None
                raise
            authority = {
                "authority_hash": stable_hash(
                    {"principal": authorized_principal}
                ),
                "authorized_at": self.service.now().isoformat(),
                "reason_code": _VERIFIED_HOLD_RELEASE_REASON,
                "evidence_hash": summary["observed_hash"] or stable_hash(summary),
                "tokens": hold_tokens,
            }
            try:
                self.children.update_runtime(
                    child_id,
                    changes={"hold_release_authority": authority},
                    expected=bound,
                )
            except ExecutionClaimLost as exc:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_INVALID_STATE
                ) from exc
            try:
                self._release_decided_hold(declaration, record, authority)
                concluded = self._conclude_hold_release(declaration, record)
            except LockStorageError:
                # HAMCP-878: decided and stored, but no lock write succeeded
                # while the rows were gone. The stored authority makes the
                # next sweep finish it; the child's record says no result yet.
                self._note_owed_release(declaration, record)
                self._audit_reconciliation_action(
                    task=task,
                    declaration=declaration,
                    action=action,
                    authorized_principal=authorized_principal,
                    result="hold_release_decided",
                )
                self.service._task_audit(task, "hold_release_decided", "success")
                return {"status": "hold_release_decided", "child_id": child_id}
            # A refused audit write leaves the event owed to the next sweep.
            if not concluded:
                self._note_owed_release(declaration, record)
            outcome = "hold_released_after_verified_resolution"
        elif action == "create_governed_rollback_plan":
            result = await self.create_rollback_plan(
                plan, self.service.plan_hash(plan)
            )
            outcome = "governed_rollback_plan_created"
            self._audit_reconciliation_action(
                task=task,
                declaration=declaration,
                action=action,
                authorized_principal=authorized_principal,
                result=outcome,
            )
            self.service._task_audit(task, outcome, "success")
            return result
        else:
            if record is None or record.normalized_outcome != "manual_review_required":
                raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
            outcome = "manual_review_closed_unresolved_hold_retained"
        now = self.service.now().isoformat()
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now,
                "reconciliation_result": outcome,
            },
        )
        self._audit_reconciliation_action(
            task=task,
            declaration=declaration,
            action=action,
            authorized_principal=authorized_principal,
            result=outcome,
        )
        self.service._task_audit(task, outcome, "success")
        return {"status": outcome, "child_id": child_id}

    def hold_release_offer(self, child_id: str) -> dict[str, Any]:
        """HAMCP-878: whether a hold may be released without its plan, and why."""

        found = self._hold_without_plan(child_id)
        if isinstance(found, str):
            return {"offered": False, "reason": found}
        generation, prepared_hash, proof, rows_hash = found.binding()
        return {
            "offered": True,
            "reason": None,
            "record_generation": generation,
            "prepared_hash": prepared_hash,
            "proof": proof,
            "rows_hash": rows_hash,
            "missing_records": list(found.missing),
        }

    def _hold_without_plan(self, child_id: str) -> _HoldWithoutPlan | str:
        """The checked hold, or the reason that it is not offered.

        Everything is read now, nothing is written and nobody is asked. What
        cannot be read proves nothing, so the hold stays.
        """

        try:
            return self._checked_hold_without_plan(child_id)
        except (
            GovernanceError, ExecutionStorageError, DurableLockError, OSError,
            ChangePlanStorageError, ExecutionTaskStorageError,
        ):
            # OSError: the plan store may not even look up a file (HAMCP-942).
            return "records_unreadable"

    def _surviving_records_differ(
        self, declaration: dict[str, Any], missing: frozenset[str]
    ) -> bool:
        """Whether a record that is still stored is not the declared one.

        The stores find a file by its name; what is in it is compared here.
        """

        plan_id, plan_hash = declaration["plan_id"], declaration["plan_hash"]
        task_id = declaration["public_task_id"]
        if "plan" not in missing:
            plan = self.service.repository.read_for_inspection(plan_id)
            if plan is None:
                raise ChangePlanStorageError("plan went away while it was read")
            if (plan.plan_id, self.service.plan_hash(plan)) != (
                plan_id, plan_hash
            ):
                return True
        if "task" not in missing:
            task = self.service.task_repository.read_for_inspection(task_id)
            if task is None:
                raise ExecutionTaskStorageError("task went away while it was read")
            return (task.task_id, task.plan_id, task.plan_hash) != (
                task_id, plan_id, plan_hash
            )
        return False

    def _checked_hold_without_plan(self, child_id: str) -> _HoldWithoutPlan | str:
        lock_records = self.locks.records()
        rows = tuple(item for item in lock_records if item.task_id == child_id)
        if not rows:
            return "no_hold"
        declaration = self.children.declaration(child_id)
        task_id = declaration["public_task_id"]
        # A start may need these rows as proof of what the change reserves.
        if self._is_set_aside(child_id, declaration["plan_id"], task_id):
            return "set_aside"
        missing = self._missing_sources(declaration)
        if not missing:
            return "records_exist"
        plan_id = declaration["plan_id"]
        if (
            "plan" in missing
            and not self.absence_is_proven("change_plan", plan_id)
        ) or (
            "task" in missing
            and not self.absence_is_proven(
                "execution_task", task_id, plan_id=plan_id
            )
        ) or not self._stored_records_are_alone(declaration, missing):
            return "records_unreadable"
        record = self.children.get(child_id)
        runtime = self.children.runtime(child_id)
        if (
            record is None
            or not record.terminal
            or record.dispatch_intent is None
            or not self._unread_settlement_due(record, now=self.service.now())
        ):
            return "not_finished"
        if runtime["hold_release_authority"] is not None:
            return "release_already_decided"
        parents: dict[str, Any | None] = {}
        if not self._parent_ended_or_missing(task_id, parents) or (
            # Another task names this plan: this parent is not proven gone.
            parents[task_id] is None and "task" not in missing
        ):
            return "parent_active"
        if self._surviving_records_differ(declaration, missing):
            return "records_differ"
        if not all(item.conflict_hold for item in rows):
            return "not_a_hold"
        tokens = runtime["selective_hold_tokens"]
        # The rows against the declared keys, the stored tokens and the
        # execution record itself: a start writes missing tokens from the
        # rows, so the tokens alone would prove nothing.
        # Held rows without stored tokens are a "record" step, so not None.
        if self._hold_step(
            declaration, record, runtime, lock_records
        ) is not None:
            return "rows_differ"
        owner = self._hold_owner(declaration, record, tokens)
        if self._another_step_open(declaration, lock_records):
            return "another_step_open"
        proof = self._hold_proof(declaration, record, runtime)
        if proof is None:
            return "not_proven"
        if (
            any(item.key == _SHARED_CORE_KEY for item in rows)
            and declaration["capability_id"]
            not in _TIMED_HOLD_CAPABILITIES | _NEVER_AN_UNDO_CAPABILITIES
            and ("plan" in missing or self._undoes_a_change(declaration))
        ):
            return "undo_not_ruled_out"
        return _HoldWithoutPlan(
            declaration, runtime, record, rows, owner, proof, tuple(sorted(missing))
        )

    def _another_step_open(
        self, declaration: dict[str, Any], lock_records: Any
    ) -> bool:
        """Another step of the task may still run, or still has lock rows."""

        steps = {
            item["child_id"]
            for item in self.children.declarations_for_task(
                declaration["public_task_id"]
            )
        }
        if declaration["child_id"] not in steps:
            return True  # Without the list the other steps are not known.
        steps.remove(declaration["child_id"])
        if any(item.task_id in steps for item in lock_records):
            return True
        records = [self.children.get(child_id) for child_id in steps]
        return any(item is not None and not item.terminal for item in records)

    def _hold_proof(
        self, declaration: dict[str, Any], record: Any, runtime: dict[str, Any]
    ) -> str | None:
        """Verified, or 24 hours in doubt for an operation of a closed list."""

        if record.normalized_outcome == "succeeded_verified":
            return _HOLD_PROOF_VERIFIED
        if (
            declaration["capability_id"]
            in _TIMED_HOLD_CAPABILITIES | _NEVER_AN_UNDO_CAPABILITIES
            and self._finished_unresolved(record, runtime)
            and self.service.now()
            >= self._committed_at(record) + _TIMED_HOLD_PERIOD
        ):
            return _HOLD_PROOF_24_HOURS
        return None

    def _audit_hold_release_decision(
        self, hold: _HoldWithoutPlan, *, authorized_principal: str, at: str
    ) -> bool:
        """Write the administrator's decision first, whole or not at all.

        It says ``decided``: whether the lock was released is not known yet.
        """

        audit = self.service.audit
        if audit is None or not audit.enabled:
            return False
        declaration = hold.declaration
        generation = hold.runtime["record_generation"]
        entry = {
            "event": _HOLD_RELEASE_DECIDED_EVENT,
            "request_id": declaration["request_id"],
            "access": "write",
            "operation_class": "f3_private_reconciliation",
            "task_id": declaration["public_task_id"],
            "child_execution_id": declaration["child_id"],
            "plan_id": declaration["plan_id"],
            "capability_identity": declaration["capability_id"],
            "action": RELEASE_HOLD_WITHOUT_PLAN,
            "proof": hold.proof,
            "missing_records": list(hold.missing),
            "authority_hash": stable_hash({"principal": authorized_principal}),
            "hold_rows": [item.to_dict() for item in hold.rows],
            "rows_hash": hold.rows_hash,
            "record_generation": generation,
            "decided_at": at,
            "outcome": hold.record.normalized_outcome,
            "result_status": "decided",
            "fallback_occurred": False,
            "fallback": "none",
        }
        entry["audit_event_id"] = stable_hash(
            {
                "event": _HOLD_RELEASE_DECIDED_EVENT,
                "child_id": declaration["child_id"],
                "record_generation": generation,
                "rows_hash": hold.rows_hash,
                "decided_at": at,
            }
        )
        return audit.sanitize(entry) == entry and audit.write_batch([entry]) == 1

    def release_hold_without_plan(
        self,
        *,
        child_id: str,
        record_generation: int,
        prepared_hash: str,
        proof: str,
        rows_hash: str,
        authorized_principal: str,
    ) -> dict[str, Any]:
        """HAMCP-878: an administrator releases a hold whose plan or task is gone.

        The order is the audit entry, the stored tokens, the lock rows. The
        answer says what is stored afterwards, never only what was tried. The
        lock transaction never runs inside the step-record transaction. There
        is no await, so nothing on this server acts in between.
        """

        self._require_ingress_principal(authorized_principal)
        fault = f"recovery_child:{child_id}"
        with self._readiness_lock:
            revision = self._readiness_faults.get(fault)

        def answer(status: str, reason: str | None = None) -> dict[str, Any]:
            return {
                "status": status, "reason": reason, "proof": proof,
                "child_id": child_id,
            }

        hold = self._hold_without_plan(child_id)
        if isinstance(hold, str):
            return answer("refused", hold)
        if hold.binding() != (record_generation, prepared_hash, proof, rows_hash):
            return answer("refused", "changed_since_the_page")
        at = self.service.now().isoformat()
        if not self._audit_hold_release_decision(
            hold, authorized_principal=authorized_principal, at=at
        ):
            return answer("refused", "audit_not_written")
        try:
            stored = self.children.update_runtime(
                child_id,
                changes={"selective_hold_tokens": [], "last_reconciliation_at": at},
                expected=hold.runtime,
            )
        except ExecutionClaimLost:
            return answer("refused", "changed_since_the_page")
        except ExecutionStorageError:
            # The rows were not touched; a start writes missing tokens again.
            return answer("not_released")
        result = self.locks.release_exact_conflict_hold(
            owner=hold.owner,
            rows=hold.rows,
            reason_code=_RELEASED_WITHOUT_PLAN_REASON,
        )
        if result is HoldReleaseResult.UNKNOWN:
            return answer("result_not_known")
        # A release that is not confirmed gets no mark: it would claim more
        # than is known. Its older result stays; if that names a lock cleanup,
        # the next pass ends it.
        if result is not HoldReleaseResult.GONE_UNCONFIRMED:
            try:
                self.children.update_runtime(
                    child_id,
                    changes=(
                        {"reconciliation_result": "hold_release_finalized"}
                        if result is HoldReleaseResult.RELEASED else
                        {"selective_hold_tokens":
                         hold.runtime["selective_hold_tokens"]}
                    ),
                    # Only the record this release wrote: never over a newer one.
                    expected=stored,
                )
            except ExecutionStorageError:
                # Without the mark nothing is owed; without the tokens the rows
                # still block, and a start writes the tokens from them.
                self._sweep_failures += 1
        if result is HoldReleaseResult.UNCHANGED:
            return answer("not_released")
        self._clear_released_fault(child_id, fault, revision)
        return answer(result.value)

    def _clear_released_fault(
        self, child_id: str, fault: str, revision: int | None
    ) -> None:
        """Clear the step's own fault, but only once no row of it is left."""

        try:
            left = any(item.task_id == child_id for item in self.locks.records())
        except DurableLockError:
            return
        if not left:
            self._clear_readiness_fault(fault, revision)

    def _health_fence_sources(self):
        """Describe storage reads without acquiring their initial tokens."""
        return (
            (ErrorCode.CHANGE_PLAN_STORAGE_ERROR, lambda: (
                self.service.repository.generation, self.service.repository._directory_token())),
            (ErrorCode.EXECUTION_TASK_STORAGE_ERROR, self.service.task_repository._directory_token),
            (ErrorCode.EXECUTION_TASK_STORAGE_ERROR, lambda: (
                self.children._health_generation, HealthScanFence.stamp(self.children.root),
                HealthScanFence.stamp(self.children.terminal_obligation_directory))),
            (ErrorCode.EXECUTION_TASK_STORAGE_ERROR, lambda: (
                HealthScanFence.stamp(self.locks.root), HealthScanFence.stamp(self.locks.state_path))),
        )

    def _health_fence(self) -> HealthScanFence:
        return HealthScanFence(self._health_fence_sources())

    def _enter_health_fence(self) -> None:
        self._health_fence_holders += 1

    def _exit_health_fence(self) -> None:
        self._health_fence_holders = max(0, self._health_fence_holders - 1)

    async def async_health(
        self, *, tasks=None, plans=None, fence=None, operation_counts=None
    ) -> dict[str, Any]:
        """Owner-loop deep diagnostic; the collection is discarded after use.

        ``operation_counts``: see ``health``.
        """
        if fence is not None:
            return await self._async_health(tasks=tasks, plans=plans, fence=fence,
                                            operation_counts=operation_counts)
        self._enter_health_fence()
        try:
            return await self._async_health(tasks=tasks, plans=plans, fence=None,
                                            operation_counts=operation_counts)
        finally:
            self._exit_health_fence()

    async def _async_health(
        self, *, tasks, plans, fence, operation_counts=None
    ) -> dict[str, Any]:
        parent_repository = self.service.task_repository
        corruption_before = parent_repository.corruption_count
        try:
            fence = fence or self._health_fence()
            if tasks is None:
                tasks = await parent_repository.collect_health(
                    checkpoint=fence.check, watch=fence.watch,
                    moved=fence_follows(fence, 1))
            task_generation = parent_repository.generation
            data = await self.children.collect_health(fence)
            data["plans"] = plans
            data["parents"] = {task.task_id: task for task in tasks}
            data["inverse_contexts"] = {}
            for task in tasks:
                await yield_to_due_work()
                fence.check()
                if (task.legacy_projection.get("execution_authority") == F3_EXECUTION_AUTHORITY
                        and task.task_id not in data["manifests"]):
                    raise ExecutionStorageError("F3 parent manifest is missing")
            fence.watch(self.locks.state_path)
            data["lock_records"] = self.locks.records()
            steps = self._reconciliation_steps(data)
            while True:
                await yield_to_due_work()
                fence.check()
                if parent_repository.generation != task_generation:
                    fence.superseded()
                try:
                    next(steps)
                except StopIteration as complete:
                    data["reconciliation"] = complete.value
                    break
            pending, permanent, native_addons = await self._downgrade_duties(
                data, fence
            )
            await fence.verify_files()
            if parent_repository.generation != task_generation:
                fence.superseded()
            records = [record for record in data["records"].values() if record is not None]
            data["materialized"] = records
            data["child_health"] = {
                "status": "healthy",
                "record_count": sum(len(m["declarations"]) for m in data["manifests"].values()),
                "materialized_execution_count": len(records),
                "nonterminal_execution_count": sum(not record.terminal for record in records),
                "manual_review_count": sum(record.normalized_outcome == "manual_review_required" for record in records),
            }
            now = datetime.now(timezone.utc)
            locks = data["lock_records"]
            active = sum(self.locks._record_active(record, now) for record in locks)
            data["lock_health"] = self.locks.metrics.snapshot(
                current_active_lock_count=active,
                current_conflict_hold_count=sum(record.conflict_hold for record in locks),
                current_expired_lease_count=len(locks) - active,
            )
            result = self._health(collected=data, operation_counts=operation_counts)
            fence.check()
            # HAMCP-797 (rule 4): said only now, when nothing moved.
            result["downgrade_inventory"] = {
                "status": "pending" if any(pending.values()) else "drained",
                "checked_at": self.service.now().isoformat(),
                "pending": pending,
                "permanent_holds": permanent,
                # HAMCP-860 (A2.8): the permanent holds of native add-on
                # operations. An older version offers no release for them,
                # so a downgrade needs ``drained`` and 0 here.
                "native_addon_holds": native_addons,
            }
            return result
        except TaskHealthSnapshotSuperseded:
            HealthScanFence.superseded()
        except GovernanceError as exc:
            if exc.details.get("reason") != "health_snapshot_superseded":
                self._readiness_fault("health")
            raise
        except Exception:
            # The owner may have quarantined a truly malformed parent. That
            # known corruption is not reclassified as its own directory race.
            if fence is not None and parent_repository.corruption_count == corruption_before:
                fence.check_after_failure()
            self._readiness_fault("health")
            raise

    def _unusable_records(self) -> set[tuple[str, str | None]]:
        """HAMCP-777: every damaged plan or task, each once, ended or not.

        An older version does not start on such a store, or it takes another
        plan's record for this one. So the answer is never ``drained``.
        """

        plans, tasks = self.service.repository, self.service.task_repository
        return (
            {("plan", plan_id) for plan_id in plans.set_aside.bad_plans}
            | {("plan", plan_id) for plan_id in plans.unusable_plan_ids()}
            | {("plan", plan_id) for plan_id in self.service.unsafe_plan_ids()}
            | {("task", task_id) for task_id in tasks.set_aside.bad_tasks}
            | {
                ("task", None if named is None else named[1])
                for named in tasks.unusable_records()
            }
        )

    async def _downgrade_duties(
        self, data: dict[str, Any], fence: HealthScanFence
    ) -> tuple[dict[str, int], int, int]:
        """HAMCP-797 (rule 4): every duty an older version could lose.

        Counted from the child records, the parents and the lock rows of this
        walk. An obligation file is never proof that nothing is owed; a file
        no open duty explains is counted itself. The second value counts
        children whose hold only an administrator ends: beta.24 keeps those.
        The third is how many of them are native add-on operations; only a
        dependency on the add-on that serves ha-mcp (``addon:<slug>``) says
        that one was not native.
        """

        pending = dict.fromkeys(_DOWNGRADE_DUTIES, 0)
        permanent = native_addons = 0
        now = self.service.now()
        parents = data["parents"]
        for task in parents.values():
            pending["parent_not_finished"] += (
                task.legacy_projection.get("execution_authority")
                == F3_EXECUTION_AUTHORITY
                and task.state not in TERMINAL_TASK_STATES
            )
        pending["parent_not_finished"] += len(self._unusable_records())
        rows: dict[str, list[Any]] = {}
        for item in data["lock_records"]:
            rows.setdefault(item.task_id, []).append(item)
        explained = set()
        for child_id, envelope in data["envelopes"].items():
            await yield_to_due_work()
            fence.check()
            declaration, runtime = envelope["declaration"], envelope["runtime"]
            record = data["records"][child_id]
            own = rows.pop(child_id, [])
            if record is None:
                parent = parents.get(declaration["public_task_id"])
                if parent is not None and parent.state not in TERMINAL_TASK_STATES:
                    continue
                found = {"unsent_lock_cleanup"} if own else set()
                if self._unsent_lock_step(declaration, None, own) is not None:
                    found = {"lock_undetermined"}
            elif not record.terminal:
                found = {"child_not_finished"}
            else:
                found = self._finished_child_duties(
                    declaration, record, runtime, own, data["lock_records"], now=now
                )
                lasting = not found - {"audit_tail_undelivered"} and any(
                    item.conflict_hold for item in own
                )
                permanent += lasting
                native_addons += (
                    lasting
                    and declaration["capability_id"] in _NATIVE_ADDON_CAPABILITIES
                    and not str(
                        declaration.get("provider_dependency_key") or ""
                    ).startswith("addon:")
                )
            for kind in found:
                pending[kind] += 1
            if found:
                explained.add(self.children.terminal_obligation_name(child_id))
        # Rows of a child that has no record here: nobody can attribute them.
        pending["lock_undetermined"] += len(rows)
        for name in self.children.terminal_obligation_names():
            await yield_to_due_work()
            fence.check()
            fence.watch(self.children.terminal_obligation_directory / name)
            try:
                self.children.terminal_obligation(name)
            except ExecutionStorageError:
                pending["obligation_file"] += 1
                continue
            pending["obligation_file"] += name not in explained
        return pending, permanent, native_addons

    def _finished_child_duties(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        own: list[Any],
        lock_records: Any,
        *,
        now: datetime,
    ) -> set[str]:
        """The kinds of duty one finished child still has.

        ``own`` are its rows of ``lock_records``. A row of a decided release
        may name another child by now, so that check looks at all of them.
        """

        found = set()
        if self.service.audit is not None and int(
            runtime["audited_event_count"]
        ) < len(record.events):
            found.add("audit_tail_undelivered")
        if runtime["reconciliation_result"] == TERMINAL_PARENT_CLEANUP_PENDING:
            found.add("parent_cleanup_pending")
        authority = runtime["hold_release_authority"]
        if authority is not None:
            if self._release_rows_differ(
                declaration, record, authority["tokens"], lock_records
            ):
                found.add("lock_undetermined")
            return found | {"release_audit_owed"}
        step = self._terminal_duties(
            declaration, record, runtime, own, now=now
        ).lock_step
        if step == "undetermined" or self._hold_mismatch_contained(
            declaration, record, runtime, own
        ):
            found.add("lock_undetermined")
        elif step == "timed_release":
            found.add("timed_hold_waiting")
        elif step in {"promote", "record"}:
            found.add("hold_not_made")
        elif own and record.dispatch_intent is None:
            found.add("unsent_lock_cleanup")
        elif own and not (
            all(item.conflict_hold for item in own)
            and (
                self._finished_unresolved(record, runtime)
                or self._held_without_sources(declaration, record, runtime, own)
            )
        ):
            found.add("finished_lock_cleanup")
        return found

    def _held_without_sources(
        self,
        declaration: dict[str, Any],
        record: Any,
        runtime: dict[str, Any],
        own: list[Any],
    ) -> bool:
        """The complete hold that ``_hold_without_sources`` made, any outcome.

        Recovery never releases it: perhaps it was an undo.
        """

        return (
            self._hold_step(declaration, record, runtime, own) is None
            and self._disposition_without_sources(
                declaration, record, self._proven_missing(declaration)
            )
            == "hold"
        )

    def health(self, *, operation_counts=None) -> dict[str, Any]:
        """The published F3 health.

        HAMCP-873: a caller that also wants the dispatch counts per operation
        passes an empty dict; it is filled from the same pass, and stays empty
        when ``dispatch_outcome_counts`` is ``None``.
        """

        try:
            return self._health(operation_counts=operation_counts)
        except Exception:
            self._readiness_fault("health")
            raise

    def _health(self, *, collected=None, operation_counts=None) -> dict[str, Any]:
        child = self.children.health() if collected is None else collected["child_health"]
        lock = self.locks.snapshot() if collected is None else collected["lock_health"]
        registry = self.registry.health()
        holds = int(lock.get("current_conflict_hold_count", 0))
        task_navigation = (
            self.service.task_repository.navigation_metrics(**({"validated": True} if collected is not None else {}))
        )
        reconciliation = (self.reconciliation_items() if collected is None
                          else collected["reconciliation"])
        dispatch_counts = self._dispatch_outcome_counts(collected)
        dispatch_outcomes, dispatch_operations = dispatch_counts or (None, {})
        if operation_counts is not None:
            operation_counts.update(dispatch_operations)
        pending_reconciliation = bool(reconciliation)
        manual_recovery = any(item["lock_recovery"]["requires_manual_intervention"]
                              for item in reconciliation)
        status = "manual_intervention_required" if holds or manual_recovery else (
            "recovering"
            if child["nonterminal_execution_count"] or pending_reconciliation
            else "ready"
        )
        readiness = self.readiness_state()
        if not readiness["execution_ready"]:
            if readiness["status"] != "faulted":
                status = "recovering"
            elif not (holds or manual_recovery):
                status = "unavailable"
        return {
            "f3_model": F3_RUNTIME_MODEL,
            "status": status,
            "execution_ready": readiness["execution_ready"],
            "readiness": readiness,
            "adapter_registry_status": registry["status"],
            "registered_adapter_count": registry["registered_adapter_count"],
            "activated_capability_count": registry["activated_capability_count"],
            "adapter_registry_sha256": registry["registry_sha256"],
            "dashboard_capability_count": registry["dashboard_capability_count"],
            "execution_ownership_status": "ready",
            "public_child_projection_status": "ready",
            "lock_store_status": "ready",
            "execution_store_status": child["status"],
            "recovery_coordinator_status": (
                "unavailable" if readiness["status"] == "faulted"
                else "ready" if self._coordinator_initialized else "recovering"
            ),
            "last_recovery_sweep_at": self._last_sweep_at,
            "next_recovery_sweep_at": self._next_sweep_at,
            "nonterminal_execution_count": child["nonterminal_execution_count"],
            "observing_count": sum(item.state == "observation" for item in (
                self.children.list() if collected is None else collected["materialized"]
            )),
            "manual_review_count": child["manual_review_count"],
            "manual_review_count_basis": "f3_materialized_children",
            "dispatch_outcome_counts": dispatch_outcomes,
            "dispatch_outcome_count_basis": (
                "f3_parent_aggregate_phase" if dispatch_outcomes is not None
                else "unavailable_task_storage_error"
            ),
            "legacy_task_count": task_navigation["legacy_task_count"],
            "legacy_active_task_count": task_navigation[
                "legacy_active_task_count"
            ],
            "legacy_migration_count": 0,
            "active_conflict_hold_count": holds,
            "active_normal_lock_count": max(
                0, int(lock.get("current_active_lock_count", 0)) - holds
            ),
            "corrupt_record_count": int(lock.get("corrupted_records", 0)),
            "approval_consumption_failure_count": (
                self._approval_consumption_failures
            ),
            "lock_conflict_count": int(lock.get("conflicts", 0)),
            "stale_lock_recovery_count": int(lock.get("stale_recoveries", 0)),
            "duplicate_execution_prevention_count": int(self.children.metrics.snapshot().get("duplicate_execution_preventions", 0)),
            "blind_redispatch_prevention_count": int(self.children.metrics.snapshot().get("blind_redispatch_preventions", 0)),
            "dispatch_intent_failure_count": int(self.children.metrics.snapshot().get("durable_intent_failures", 0)),
            "lock_store_unreadable_count": int(self.children.metrics.snapshot().get("lock_store_unreadable", 0)),
            "verification_mismatch_count": int(self.children.metrics.snapshot().get("verification_mismatches", 0)),
            "fallback_count": self._fallback_count,
            "recovery_single_flight_collisions": self._sweep_collisions,
            "recovery_failures": self._sweep_failures,
            **self._unsettled_counts(collected),
            "terminal_obligations_pending": self._pending_obligation_count(
                collected
            ),
            # Only a complete asynchronous walk replaces this.
            "downgrade_inventory": {"status": "not_checked"},
            "recovery_backlog": {
                "returned_count": len(reconciliation),
                "count_precision": "lower_bound" if len(reconciliation) == 100 else "exact",
                "retained_lock_count": int(lock.get("current_active_lock_count", 0)) + int(lock.get("current_expired_lease_count", 0)),
                "expired_lock_count": int(lock.get("current_expired_lease_count", 0)),
                "pending_children": [
                    {"child_id": item["child_id"], **item["lock_recovery"]}
                    for item in reconciliation[:16]
                ],
                "details_truncated": len(reconciliation) > 16,
                "collection_truncated": len(reconciliation) == 100,
            },
            "recovery_cadence_seconds": RECOVERY_CADENCE_SECONDS,
            "recovery_batch_size": RECOVERY_BATCH_SIZE,
            "helper_options_flows": self._helper_options_flow_health(),
            "lock_profile": {
                "lease_seconds": 120,
                "renewal_interval_seconds": 20,
                "wait_timeout_seconds": 0,
                "poll_interval_seconds": 0.05,
            },
        }

    def _unsettled_counts(self, collected=None) -> dict[str, int]:
        """Children waiting for the audit log, or with rows that do not match.

        A row whose child has no declaration here is counted once per child.
        """

        records = (self.children.list() if collected is None
                   else collected["materialized"])
        lock_records = (self.locks.records() if collected is None
                        else collected["lock_records"])
        waiting = undetermined = 0
        owners = {item.task_id for item in lock_records}
        named = {(item.key, item.generation) for item in lock_records}
        for record in records:
            child_id = record.identity["task_id"]
            settled = (
                record.terminal
                and record.normalized_outcome != "manual_review_required"
                and len(record.events) < PRE_INTENT_SETTLE_BOUND
            )
            if settled and child_id not in owners and not any(
                (item["key"], item["generation"]) in named
                for item in record.lock_tokens
            ):
                continue
            if collected is None:
                declaration = self.children.declaration(child_id)
                runtime = self.children.runtime(child_id)
            else:
                envelope = collected["envelopes"][child_id]
                declaration = envelope["declaration"]
                runtime = envelope["runtime"]
            authority = runtime["hold_release_authority"]
            undetermined += authority is not None and self._release_rows_differ(
                declaration, record, authority["tokens"], lock_records
            )
            if settled:
                continue
            waiting += (
                runtime["reconciliation_result"] == RECORD_AUDIT_PENDING_REASON
                and (
                    not record.terminal
                    or runtime["audited_event_count"] < len(record.events)
                )
            ) or (
                # The cleanup marker of a finished task stays while the record
                # waits (``_wait_for_audit``), so the record itself must tell.
                runtime["reconciliation_result"] == TERMINAL_PARENT_CLEANUP_PENDING
                and len(record.events) >= MAX_EXECUTION_EVENTS
                and self.children._delivered_through(
                    record, int(runtime["audited_event_count"])
                )
                < len(record.events)
            )
            undetermined += (
                self._unfinished_hold(declaration, record, runtime, lock_records)
                == "undetermined"
                or self._hold_mismatch_contained(
                    declaration, record, runtime, lock_records
                )
            )
        by_id = {record.identity["task_id"]: record for record in records}
        for child_id in owners:
            try:
                declaration = (
                    self.children.declaration(child_id) if collected is None
                    else collected["envelopes"][child_id]["declaration"]
                )
            except (ExecutionRecordCorrupt, KeyError):
                undetermined += 1
                continue
            undetermined += (
                self._unsent_lock_step(
                    declaration, by_id.get(child_id), lock_records
                )
                == "undetermined"
            )
        return {
            "audit_blocked_count": waiting,
            "undetermined_lock_count": undetermined,
        }

    def _pending_obligation_count(self, collected=None) -> int:
        """Children with an obligation file, or with locks and no parent task.

        The item list walks the parent tasks, so a child that holds its locks
        after its task was removed is shown only here.
        """

        names = set(self.children.terminal_obligation_names())
        if collected is None:
            rows = self.locks.records()
            known = set(self.service.task_repository.f3_task_ids())
        else:
            rows, known = collected["lock_records"], collected["parents"]
        for child_id in {item.task_id for item in rows}:
            if collected is None:
                try:
                    declaration = self.children.declaration(child_id)
                except ExecutionRecordCorrupt:
                    continue
            elif child_id in collected["envelopes"]:
                declaration = collected["envelopes"][child_id]["declaration"]
            else:
                continue
            # A listed parent is there: no plan or task is read for its child.
            if (
                declaration["public_task_id"] not in known
                and "task" in self._proven_missing(declaration)
            ):
                names.add(self.children.terminal_obligation_name(child_id))
        return len(names)

    def _dispatch_outcome_counts(
        self, collected=None
    ) -> tuple[dict[str, int], dict[str, dict[str, int]]] | None:
        """HAMCP-181 S17: count each F3 parent once under its aggregate phase.

        HAMCP-873: the per-operation counts come from the same pass.

        HAMCP-814 (ruling e2): ``None`` when the task store could not be read
        as indexed; health then discloses the counts as unavailable instead
        of faulting readiness or reporting zero.
        """

        if collected is None:
            # HAMCP-738 D2 (D2-3): every F3 parent, terminal ones too, from the
            # task index; only those parents are read, an unreadable record
            # skipped as the full scan did.
            try:
                indexed = self.service.task_repository.indexed_tasks(f3=True)
            except ExecutionTaskStorageError:
                return None
            parents = [
                task for task in indexed
                if task.legacy_projection.get("execution_authority")
                == F3_EXECUTION_AUTHORITY
            ]
            facts = [
                (task, self.dispatch_facts_for_task(task)) for task in parents
            ]
        else:
            facts = [
                (
                    task,
                    self.dispatch_facts_for_task(
                        task,
                        declarations=collected["manifests"]
                        .get(task.task_id, {})
                        .get("declarations", ()),
                        records=collected["records"],
                    ),
                )
                for task in collected["parents"].values()
                if task.legacy_projection.get("execution_authority")
                == F3_EXECUTION_AUTHORITY
            ]
        return (
            dispatch_projection.outcome_counts(item for _, item in facts),
            dispatch_projection.operation_counts(facts),
        )

    @staticmethod
    def _is_terminal_zero_dispatch_parent(task: Any) -> bool:
        return (
            task.state in TERMINAL_TASK_STATES
            and not task.provider_attempts
            and not task.dispatched_at
        )

    @staticmethod
    def _orphaned_child_state(
        task: Any, record: Any
    ) -> tuple[str, str | None]:
        """Project a never-started child of a terminal, zero-dispatch parent.

        A child with no execution record has literally never started, and
        under a parent that reached a terminal state with no provider attempt
        it never will.  Reporting ``not_started`` there implies pending work
        that cannot exist, which is the parent/child contradiction this
        deficiency describes.  This projects durable facts; it mutates
        nothing.
        """

        if record is not None:
            return record.state, record.normalized_outcome
        if F3RuntimeIntegration._is_terminal_zero_dispatch_parent(task):
            return "terminal", "cancelled_pre_dispatch"
        return "not_started", None

    def _orphan_audit_pending(self, record: Any, runtime: dict[str, Any]) -> bool:
        if self.service.audit is None:
            return False
        start = int(runtime["audited_event_count"])
        if start > len(record.events):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        return any(
            (item["event_type"] == "execution_cancelled"
             and ORPHAN_RECONCILIATION_REASON
             in tuple(item.get("diagnostic_codes") or ()))
            or self._is_unrecorded_binding_event(item)
            for item in record.events[start:]
        )

    @staticmethod
    def _is_unrecorded_binding_event(item: dict[str, Any]) -> bool:
        return (item["event_type"] in {"pre_dispatch_terminal", "execution_cancelled"}
                and not {UNRECORDED_LOCKS_BOUND_CODE, UNRECORDED_LOCKS_OTHER_CLAIM_CODE}
                .isdisjoint(item.get("diagnostic_codes") or ()))

    def _orphan_cleanup_pending(
        self,
        *,
        parent: Any | None,
        declaration: dict[str, Any],
        record: Any | None,
        runtime: dict[str, Any],
        lock_records: tuple[Any, ...],
    ) -> bool:
        """Whether a never-sent child of an ended task still needs its end.

        R814-A2: this holds as well when an earlier step of the task was sent.
        The child itself has no dispatch intent, so nothing of it can be out.
        """

        if (
            parent is None
            or parent.state not in TERMINAL_TASK_STATES
            or record is None
            or record.dispatch_intent is not None
        ):
            return False
        if not record.terminal:
            return True
        if self._related_lock_records(
            declaration, record, lock_records
        ) or runtime["selective_hold_tokens"]:
            return True
        return (
            (record.normalized_outcome == "cancelled_pre_dispatch"
             or any(self._is_unrecorded_binding_event(item)
                    for item in record.events))
            and (
                runtime["reconciliation_result"]
                != ORPHAN_RECONCILIATION_RESULT
                or self._orphan_audit_pending(record, runtime)
            )
        )

    def _active_recovery_candidates(
        self,
        *,
        now: datetime,
        sweep_started: float,
        monotonic: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """Select active work independently from historical declaration scan.

        Navigation is filtered to exact F3 authority before it is bounded and
        remains non-authoritative. Every selected task and child is reloaded
        from its durable authority before it can become a candidate. A
        separate cursor is used only to make an ineligible prefix restart-fair;
        it never authorizes execution and is not advanced past discovered
        eligible work.
        """

        clock = monotonic or time.monotonic
        expected_cursor = self.children.active_recovery_cursor()
        task_ids = list(
            self.service.task_repository.f3_nonterminal_task_ids(
                limit=MAX_F3_PUBLIC_TASKS
            )
        )
        if expected_cursor is not None and task_ids:
            cursor_task = expected_cursor["public_task_id"]
            if cursor_task in task_ids:
                split = task_ids.index(cursor_task) + 1
                task_ids = task_ids[split:] + task_ids[:split]

        candidates: list[tuple[tuple[Any, ...], dict[str, Any], Any | None]] = []
        tasks_examined = 0
        manifests_read = 0
        declarations_examined = 0
        next_cursor = expected_cursor
        for public_task_id in task_ids:
            if (
                clock() - sweep_started
                >= RECOVERY_SWEEP_TIME_BUDGET_SECONDS
            ):
                break
            tasks_examined += 1
            next_cursor = self.children.active_recovery_cursor_for_task(
                public_task_id
            )
            public_task = self.service.task_repository.get(public_task_id)
            if public_task is None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            if public_task.state in TERMINAL_TASK_STATES:
                continue
            if (
                public_task.legacy_projection.get("execution_authority")
                != F3_EXECUTION_AUTHORITY
            ):
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                )
            task_declarations = self.children.declarations_for_task(
                public_task_id
            )
            if not task_declarations:
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                )
            manifests_read += 1
            records = {
                item["operation_id"]: self.children.get(item["child_id"])
                for item in task_declarations
            }
            candidate: tuple[dict[str, Any], Any | None] | None = None
            successful_projection_anchor: (
                tuple[dict[str, Any], Any] | None
            ) = None
            sequence_complete_successfully = True
            for declaration in task_declarations:
                declarations_examined += 1
                record = records[declaration["operation_id"]]
                if record is not None and record.terminal:
                    self._active_recovery_mode(record)
                    if record.normalized_outcome == "succeeded_verified":
                        successful_projection_anchor = (
                            declaration,
                            record,
                        )
                        continue
                    sequence_complete_successfully = False
                    candidate = (declaration, record)
                    break
                sequence_complete_successfully = False
                dependencies = set(
                    declaration["operation_dependency_ids"]
                )
                if any(
                    records.get(dependency) is None
                    or records[dependency].normalized_outcome
                    != "succeeded_verified"
                    for dependency in dependencies
                ):
                    break
                candidate = (declaration, record)
                break
            if (
                candidate is None
                and sequence_complete_successfully
                and successful_projection_anchor is not None
            ):
                # The complete authoritative sequence is already successful,
                # but its nonterminal schema-1 parent still needs projection.
                # The final post-intent success is scheduling evidence only;
                # _project reloads and validates the complete sequence.
                candidate = successful_projection_anchor
            if candidate is None:
                continue
            declaration, record = candidate
            # HAMCP-732: before the backoff, lease and Core waits, so a later
            # change of Core's record cannot erase it.
            self._record_core_outage(declaration, record)
            runtime = self.children.runtime(declaration["child_id"])
            if (
                runtime["next_eligible_at"] is not None
                and datetime.fromisoformat(runtime["next_eligible_at"]) > now
            ):
                continue
            # HAMCP-752: inside the prompt window, a pending observation-only
            # child whose lease is still held waits for it without a pass
            # (the apply's own pass leaves no ``next_eligible_at``).
            if self._prompt_observation_at(
                declaration["child_id"], record, now=now
            ) is not None:
                continue
            self._active_recovery_mode(record)
            priority = self._active_recovery_priority(
                declaration, record, now=now
            )
            candidates.append((priority, declaration, record))

        candidates.sort(key=lambda item: item[0])
        return {
            "candidates": tuple(
                (declaration, record)
                for _priority, declaration, record in candidates
            ),
            "expected_cursor": expected_cursor,
            "next_cursor": next_cursor,
            "tasks_examined": tasks_examined,
            "manifest_reads": manifests_read,
            "declarations_examined": declarations_examined,
        }

    @staticmethod
    def _active_recovery_priority(
        declaration: dict[str, Any], record: Any | None, *, now: datetime
    ) -> tuple[Any, ...]:
        evidence_deadline = (
            None
            if record is None or record.dispatch_intent is None
            else datetime.fromisoformat(
                record.dispatch_intent["evidence_deadline"]
            )
        )
        return (
            0 if evidence_deadline is not None else 1,
            evidence_deadline or datetime.max.replace(tzinfo=now.tzinfo),
            declaration["public_task_id"].encode("utf-8"),
            declaration["operation_ordinal"],
            declaration["child_id"].encode("utf-8"),
        )

    @staticmethod
    def _active_recovery_mode(record: Any | None) -> str:
        """Classify validated child state without granting recovery authority."""

        if record is None:
            return _RECOVERY_MODE_PRE_INTENT
        try:
            execution_class = record.execution_class()
        except (KeyError, TypeError, ValueError) as exc:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
            ) from exc
        if execution_class in {
            EXECUTION_CLASS_TERMINAL_PRE_DISPATCH,
            EXECUTION_CLASS_VERIFIED_NO_DISPATCH,
            EXECUTION_CLASS_TERMINAL_POST_INTENT,
        }:
            return _RECOVERY_MODE_TERMINAL_PROJECTION
        if execution_class == EXECUTION_CLASS_POST_INTENT:
            return _RECOVERY_MODE_POST_INTENT
        if execution_class == EXECUTION_CLASS_PRE_INTENT:
            return _RECOVERY_MODE_PRE_INTENT
        raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)

    def _reload_active_candidate(
        self,
        reference: dict[str, Any],
        *,
        now: datetime,
        recovery_mode: str,
        allow_terminal_parent: bool = False,
    ) -> tuple[str, dict[str, Any] | None, Any | None]:
        """Reload authority and classify non-authoritative scheduling evidence.

        ``dismissed`` is reserved for authority that no longer applies.
        ``deferred`` retains still-applicable work that is inside its durable
        retry backoff.  Keeping those outcomes distinct prevents a failed
        public projection from being mistaken for a settled checkpoint.
        """

        if reference["child_id"] in self.locks.set_aside_locks().steps:
            # HAMCP-777: the stored list is navigation only.
            return "dismissed", None, None
        public_task = self.service.task_repository.get(
            reference["public_task_id"]
        )
        if (
            public_task is None
            or (public_task.state in TERMINAL_TASK_STATES and not allow_terminal_parent)
            or public_task.legacy_projection.get("execution_authority")
            != F3_EXECUTION_AUTHORITY
        ):
            return "dismissed", None, None
        current = next(
            (
                item
                for item in self.children.declarations_for_task(
                    public_task.task_id
                )
                if item["child_id"] == reference["child_id"]
            ),
            None,
        )
        if current is None or any(
            current[name] != reference[name]
            for name in (
                "public_task_id",
                "child_id",
                "operation_id",
                "operation_ordinal",
                "attempt_id",
                "declaration_hash",
            )
        ):
            return "dismissed", None, None
        record = self.children.get(current["child_id"])
        current_mode = self._active_recovery_mode(record)
        allowed_modes = {
            _RECOVERY_MODE_CHECKPOINT: {
                _RECOVERY_MODE_POST_INTENT,
                _RECOVERY_MODE_TERMINAL_PROJECTION,
            },
            # A post-intent child may terminalize after selection. It was
            # checkpointed before this reload, so projection remains safe.
            _RECOVERY_MODE_POST_INTENT: {
                _RECOVERY_MODE_POST_INTENT,
                _RECOVERY_MODE_TERMINAL_PROJECTION,
            },
            _RECOVERY_MODE_TERMINAL_PROJECTION: {
                _RECOVERY_MODE_TERMINAL_PROJECTION,
            },
            _RECOVERY_MODE_PRE_INTENT: {
                _RECOVERY_MODE_PRE_INTENT,
            },
        }
        if recovery_mode not in allowed_modes:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        if current_mode not in allowed_modes[recovery_mode]:
            return "dismissed", None, None
        if record is not None:
            identity = record.execution_identity()
            if (
                identity.task_id != current["child_id"]
                or identity.plan_id != current["plan_id"]
                or identity.attempt_id != current["attempt_id"]
                or record.adapter_id != current["adapter_id"]
                or record.operation
                not in {
                    current["operation_id"],
                    current["capability_id"],
                }
                or record.prepared_operation_hash
                != current["prepared_operation_hash"]
                or record.target
                != {
                    "target_type": current["target_type"],
                    "target_id": current["target_id"],
                }
            ):
                raise GovernanceError(
                    ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                )
        runtime = self.children.runtime(current["child_id"])
        if (
            runtime["next_eligible_at"] is not None
            and datetime.fromisoformat(runtime["next_eligible_at"]) > now
        ):
            return "deferred", current, record
        return "eligible", current, record

    def _checkpointed_priority_candidates(
        self,
        checkpoint: dict[str, Any] | None,
        *,
        now: datetime,
        sweep_started: float,
        monotonic: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        clock = monotonic or time.monotonic
        candidates: list[
            tuple[tuple[Any, ...], dict[str, Any], Any]
        ] = []
        retained: list[dict[str, Any]] = []
        deferred: list[str] = []
        dismissed: list[str] = []
        references = tuple(
            () if checkpoint is None else checkpoint["candidates"]
        )
        examined = 0
        for reference in references:
            if (
                clock() - sweep_started
                >= RECOVERY_SWEEP_TIME_BUDGET_SECONDS
            ):
                break
            examined += 1
            disposition, declaration, record = self._reload_active_candidate(
                reference, now=now, recovery_mode=_RECOVERY_MODE_CHECKPOINT
            )
            if disposition == "dismissed":
                dismissed.append(reference["child_id"])
                continue
            if disposition == "deferred":
                assert declaration is not None
                retained.append(declaration)
                deferred.append(declaration["child_id"])
                continue
            assert declaration is not None and record is not None
            current_mode = self._active_recovery_mode(record)
            candidates.append(
                (
                    (
                        0
                        if current_mode == _RECOVERY_MODE_POST_INTENT
                        else 1,
                        *self._active_recovery_priority(
                            declaration, record, now=now
                        ),
                    ),
                    declaration,
                    record,
                )
            )
        candidates.sort(key=lambda item: item[0])
        return {
            "candidates": tuple(
                (declaration, record)
                for _priority, declaration, record in candidates
            ),
            "retained": (*retained, *references[examined:]),
            "deferred_child_ids": tuple(deferred),
            "dismissed_child_ids": tuple(dismissed),
            "examined": examined,
        }

    @staticmethod
    def _related_lock_records(
        declaration: dict[str, Any],
        record: Any,
        lock_records: tuple[Any, ...] | list[Any],
    ) -> list[Any]:
        token_identities = {
            (item["key"], item["generation"])
            for item in record.lock_tokens
        }
        return [
            item
            for item in lock_records
            if item.task_id == declaration["child_id"]
            or (item.key, item.generation) in token_identities
        ]

    @staticmethod
    def _rows_unrecorded(record: Any, rows: Any) -> bool:
        """Whether the record names none of these rows, found beside it.

        An attempt that stops after it took its rows leaves them so. The
        record then has no tokens, or only those of an earlier attempt.
        """

        recorded = {(item["key"], item["generation"]) for item in record.lock_tokens}
        return bool(rows) and all(
            (item.key, item.generation) not in recorded for item in rows
        )

    @staticmethod
    def _terminal_post_intent_key_releasable(
        declaration: dict[str, Any], record: Any, key: str
    ) -> bool:
        """HAMCP-263: which expired keys of a terminal post-intent owner end.

        A decided outcome releases every key. An unresolved manual-review
        outcome keeps its declared target keys fail-closed, exactly the keys
        a selective conflict hold would retain, and releases only shared
        dependency keys. Unknown hold keys retain everything.
        """

        if not record.terminal or record.dispatch_intent is None:
            return False
        if record.normalized_outcome != "manual_review_required":
            return True
        retained = declaration.get("selective_hold_keys")
        if not isinstance(retained, (list, tuple)) or not retained:
            return False
        return key not in retained

    @staticmethod
    def _lock_record_matches_execution_authority(
        declaration: dict[str, Any], record: Any, lock_record: Any
    ) -> bool:
        identity = record.execution_identity()
        expected_operation = declared_record_operation(
            declaration
        )
        token_matches = [
            item
            for item in record.lock_tokens
            if item["key"] == lock_record.key
            and item["generation"] == lock_record.generation
            and item["mode"] == lock_record.mode
            and item["owner_id"] == lock_record.owner_id
        ]
        return (
            len(token_matches) == 1
            and identity.task_id == declaration["child_id"]
            and lock_record.task_id == declaration["child_id"]
            and identity.plan_id == declaration["plan_id"]
            and lock_record.plan_id == declaration["plan_id"]
            and record.operation == expected_operation
            and lock_record.operation_id == expected_operation
            and identity.attempt_id == declaration["attempt_id"]
            and lock_record.attempt_id == declaration["attempt_id"]
        )

    @staticmethod
    def _waits_after_the_bound(
        declaration: dict[str, Any],
        record: Any,
        lock_record: Any,
        *,
        now: datetime,
    ) -> bool:
        """HAMCP-789: a live lock row of a change that ended at the event bound.

        An attempt that stops between taking its rows and recording them
        leaves rows that no stored token names. While their lease is live they
        wait, and nothing is wrong. This is no proof that they may be
        released: after the lease the ordinary release decides (R814-C03). The
        owner is not compared: each claim of one attempt may come from another
        process.
        """

        operation = declared_record_operation(declaration)
        return (
            record.terminal
            and record.dispatch_intent is None
            and PRE_INTENT_BOUND_REASON in record.events[-1]["diagnostic_codes"]
            and not lock_record.conflict_hold
            and datetime.fromisoformat(lock_record.lease_expires_at) > now
            and lock_record.task_id == declaration["child_id"]
            and lock_record.plan_id == declaration["plan_id"]
            and lock_record.operation_id == operation
            and lock_record.attempt_id == declaration["attempt_id"]
        )

    @staticmethod
    def _exact_lock_owner(
        declaration: dict[str, Any], record: Any, lock_records: list[Any]
    ) -> LockOwner:
        identity = record.execution_identity()
        owners = {
            (
                item.owner_id,
                item.task_id,
                item.plan_id,
                item.operation_id,
                item.attempt_id,
            )
            for item in lock_records
        }
        token_owners = {
            token["owner_id"]
            for token in record.lock_tokens
            if any(
                item.key == token["key"]
                and item.generation == token["generation"]
                for item in lock_records
            )
        }
        if len(token_owners) != 1:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        expected = (
            next(iter(token_owners)),
            declaration["child_id"],
            declaration["plan_id"],
            record.operation,
            identity.attempt_id,
        )
        if owners != {expected}:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        return LockOwner(
            owner_id=expected[0],
            task_id=expected[1],
            plan_id=expected[2],
            operation_id=expected[3],
            attempt_id=expected[4],
        )

    def _release_earlier_verified_steps(
        self, plan: Any, task: Any, declaration: dict[str, Any]
    ) -> None:
        """HAMCP-911: a step must not collide with its own plan's last step.

        A stop between the verified result of a step and the release of its
        locks leaves them. Only exact rows of a verified step go; an undo hands
        its rows on and is left alone, and any doubt leaves the rows.
        """

        if not declaration["operation_ordinal"] or any(
            inverse_eligibility.markers(operation) for operation in plan.operations
        ):
            return
        try:
            holders = {item.task_id for item in self.locks.records()}
            for earlier in self.children.declarations_for_task(task.task_id):
                if earlier["child_id"] not in holders or (
                    earlier["operation_ordinal"] >= declaration["operation_ordinal"]
                ):
                    continue
                record = self.children.get(earlier["child_id"])
                if (
                    record is not None
                    and record.normalized_outcome == "succeeded_verified"
                ):
                    self._release_terminal_parent_child_locks(earlier, record)
        except (DurableLockError, GovernanceError):
            return

    def _release_orphaned_child_locks(
        self, declaration: dict[str, Any], record: Any
    ) -> int:
        """Release only the exact pre-intent child's fenced generations."""

        if record.execution_class() not in {
            EXECUTION_CLASS_TERMINAL_PRE_DISPATCH,
            EXECUTION_CLASS_VERIFIED_NO_DISPATCH,
        }:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
        child_id = declaration["child_id"]
        lock_records = self._related_lock_records(
            declaration, record, self.locks.records()
        )
        if not lock_records:
            return 0

        rows = tuple(lock_records)

        def release_unrecorded(current_declaration, current_record, persist):
            # Each claim of one attempt may come from another process, so rows
            # of an earlier claim can name an owner the record no longer names.
            # The lock store proves one complete, expired acquisition of one
            # owner for exactly this plan, operation and attempt, or refuses.
            if current_declaration != declaration:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            identity = current_record.execution_identity()
            return self.locks.settle_unrecorded(
                owner=LockOwner(owner_id=rows[0].owner_id, task_id=identity.task_id,
                                plan_id=identity.plan_id, operation_id=current_record.operation,
                                attempt_id=identity.attempt_id),
                expected_records=rows,
                complete_request_hash=current_declaration["complete_lock_request_hash"],
                plan_contract_version=current_declaration["plan_contract_version"],
                execution_created_at=current_record.created_at,
                execution_updated_at=current_record.updated_at,
                persist_tokens=persist, timing=PRODUCTION_LOCK_TIMING,
                now=self.service.now(),
            )

        if self._rows_unrecorded(record, rows):
            # R814-07: one way only, in the child store's transaction and with
            # all its checks, whichever claim of this attempt took the rows.
            parent = self.service.task_repository.get(declaration["public_task_id"])
            if (parent is None or parent.state not in TERMINAL_TASK_STATES
                or parent.plan_id != declaration["plan_id"]
                or parent.plan_hash != declaration["plan_hash"]
                or parent.legacy_projection.get("execution_authority") != F3_EXECUTION_AUTHORITY
                or child_id not in parent.legacy_projection.get("child_execution_ids", ())):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            return self.children.settle_unrecorded_locks(
                child_id, now=self.service.now(), settle=release_unrecorded, rows=rows,
            )
        if any(
            not self._lock_record_matches_execution_authority(
                declaration, record, item
            )
            for item in lock_records
        ):
            # A different or later fenced generation is ambiguous authority.
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        owner = self._exact_lock_owner(declaration, record, lock_records)
        released = 0
        regular = sorted(
            (item for item in lock_records if not item.conflict_hold),
            key=lambda item: item.key.encode("utf-8"),
        )
        if regular:
            handle = LockHandle(
                owner=owner,
                tokens=tuple(
                    LockToken(item.key, item.generation, item.mode)
                    for item in regular
                ),
                acquired_at=regular[0].acquired_at,
                lease_expires_at=regular[0].lease_expires_at,
                timing=PRODUCTION_LOCK_TIMING,
            )
            self.locks.release(handle)
            released += len(regular)
        held = sorted(
            (item for item in lock_records if item.conflict_hold),
            key=lambda item: item.key.encode("utf-8"),
        )
        if held:
            self.locks.release_conflict_hold(
                owner=owner,
                tokens=tuple(
                    LockToken(item.key, item.generation, item.mode)
                    for item in held
                ),
                reason_code=ORPHAN_RECONCILIATION_REASON,
            )
            released += len(held)
        return released

    def _task_sent_a_step(self, declaration: dict[str, Any]) -> bool:
        """Whether any step of this child's task has a dispatch intent."""

        steps = self.children.declarations_for_task(declaration["public_task_id"])
        return any(
            step is not None and step.dispatch_intent is not None
            for step in (self.children.get(item["child_id"]) for item in steps)
        )

    def _reconcile_orphaned_child(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> tuple[bool, bool]:
        """Converge one exact orphan through restart-safe durable steps."""

        child_id = declaration["child_id"]
        record = self.children.get(child_id)
        if record is None or record.dispatch_intent is not None:
            return False, False
        live = datetime.fromisoformat(record.claim_expires_at) > now
        if live and (
            self._rows_unrecorded(record, self._related_lock_records(
                declaration, record, self.locks.records()))
            or (not record.terminal and self._task_sent_a_step(declaration))
        ):
            # Never cancel or reconstruct acquisition while its owner can run.
            # An open step of a task that never sent anything and whose rows
            # are recorded is still ended at once.
            return False, False
        terminalized = False
        if not record.terminal:
            if not self.children.cancel(
                child_id,
                now=now,
                diagnostic_codes=(ORPHAN_RECONCILIATION_REASON,),
                expected_claim_generation=record.claim_generation,
                require_expired_claim=not live,
            ):
                return False, False
            terminalized = True
            record = self.children.get(child_id)
        if record is None or not record.terminal:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        if any(
            self._waits_after_the_bound(declaration, record, item, now=now)
            for item in self._related_lock_records(
                declaration, record, self.locks.records()
            )
        ):
            # HAMCP-789: until their lease ends, nothing is wrong and nothing
            # is to be done. Then the release below judges the whole set.
            return False, False

        self._release_orphaned_child_locks(declaration, record)
        record = self.children.get(child_id)
        if record is None:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        if self._related_lock_records(
            declaration, record, self.locks.records()
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)

        runtime = self.children.runtime(child_id)
        pending_audit_result = "orphaned_pre_dispatch_audit_pending"
        if (
            runtime["selective_hold_tokens"]
            or runtime["hold_release_authority"] is not None
            or runtime["selective_hold_promoted_at"] is not None
            or runtime["selective_hold_reason"] is not None
            or runtime["reconciliation_result"]
            not in {pending_audit_result, ORPHAN_RECONCILIATION_RESULT}
            or runtime["backoff_seconds"]
            or runtime["next_eligible_at"] is not None
        ):
            self.children.update_runtime(
                child_id,
                changes={
                    "selective_hold_tokens": [],
                    "hold_release_authority": None,
                    "selective_hold_promoted_at": None,
                    "selective_hold_reason": None,
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": pending_audit_result,
                    "backoff_seconds": 0,
                    "next_eligible_at": None,
                },
            )

        audited = self.service.audit is None or self._audit_record_events(
            declaration, record
        )
        runtime = self.children.runtime(child_id)
        if audited and runtime["reconciliation_result"] != ORPHAN_RECONCILIATION_RESULT:
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": ORPHAN_RECONCILIATION_RESULT,
                },
            )
        return True, terminalized

    def _never_sent_step_ended_with_task(self, child_id: str) -> bool:
        """Whether nothing is left of a step whose task ended before its claim.

        Without a record no pass selects the child again. A step that has a
        record, or only a lock row, keeps its fault until a pass has ended the
        one and released the other.
        """

        declaration = self.children.declaration(child_id)
        task = self.service.task_repository.get(declaration["public_task_id"])
        return (
            task is not None
            and task.state in TERMINAL_TASK_STATES
            and self.children.get(child_id) is None
            and all(item.task_id != child_id for item in self.locks.records())
        )

    def _reconcile_terminal_child_fault(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> None:
        """Finish exact terminal bookkeeping; never prepare, execute or release holds."""
        with self.children.public_projection_transaction():
            disposition, current, record = self._reload_active_candidate(
                declaration, now=now,
                recovery_mode=_RECOVERY_MODE_TERMINAL_PROJECTION,
                allow_terminal_parent=True,
            )
            if disposition != "eligible" or current is None or record is None:
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            task = self.service._load_task(current["public_task_id"])
            plan = self.service._load_for_projection(current["plan_id"])
            if (task.state not in TERMINAL_TASK_STATES
                    or task.plan_id != plan.plan_id
                    or task.plan_hash != self.service.plan_hash(plan)):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            self._project_locked(plan, task, require_audit_complete=True)
            self.children.update_runtime(
                current["child_id"],
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": "transition_processed",
                    "backoff_seconds": 0,
                    "next_eligible_at": None,
                },
            )

    def _parent_ended_or_missing(
        self, public_task_id: str, parents: dict[str, Any | None]
    ) -> bool:
        """A parent that cannot be read stays with active recovery."""

        try:
            if public_task_id not in parents:
                parents[public_task_id] = self.service.task_repository.get(
                    public_task_id
                )
        except Exception:  # noqa: BLE001 - read again by the next pass
            return False
        parent = parents[public_task_id]
        return parent is None or parent.state in TERMINAL_TASK_STATES

    def _undoes_a_change(self, declaration: dict[str, Any], plan: Any = None) -> bool:
        """Whether the child's own plan undoes an earlier one. Doubt raises."""

        if plan is None:
            plan = self.service._load_for_projection(declaration["plan_id"])
        if (
            plan.plan_id != declaration["plan_id"]
            or self.service.plan_hash(plan) != declaration["plan_hash"]
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        return "rollback_source_plan_id" in plan.caller_context or any(
            inverse_eligibility.markers(op) for op in plan.operations
        )

    def _ended_parent_disposition(
        self, declaration: dict[str, Any], record: Any, plan: Any = None
    ) -> str:
        """HAMCP-797: what becomes of a sent child whose parent has ended.

        ``readback``: the reviewed families of HAMCP-263/271 get their one
        read. ``hold``: nothing is read; manual review and a real conflict
        hold. An undo of any family is held, also one of a readback family.
        ``release``: a dashboard save through the retired ha-mcp provider;
        nothing is read and its own exact locks end (HAMCP-898).
        ``undetermined``: an unknown family or a failed lookup; nothing is
        settled or released, and a later pass asks again.
        """

        capability_id = declaration["capability_id"]
        try:
            readback = self._terminal_parent_readback_family(
                declaration, record, plan
            )
            if plan is None:
                plan = self.service._load_for_projection(declaration["plan_id"])
            if self._undoes_a_change(declaration, plan):
                return "hold"
            if _ha_mcp_plan_reason(plan) is not None:
                # HAMCP-898: its provider is gone, so nothing can read it.
                return (
                    "release"
                    if capability_id in _HA_MCP_RELEASED_CAPABILITIES
                    else "hold"
                )
            if readback:
                return "readback"
            if (
                capability_id in _TIMED_HOLD_CAPABILITIES | _LASTING_HOLD_CAPABILITIES
                and self.registry.entry(capability_id).adapter_id
                == record.adapter_id
            ):
                return "hold"
        except Exception:  # noqa: BLE001 - doubt settles and releases nothing
            pass
        return "undetermined"

    def _disposition_without_sources(
        self, declaration: dict[str, Any], record: Any, missing: frozenset[str]
    ) -> str | None:
        """HAMCP-797: a sent child whose plan or parent task is proven gone.

        It is never read or sent. ``release``: its own exact locks end.
        Without the plan nothing tells whether it was an undo, so all but the
        closed list are held. With the plan, the plan tells. None: both are
        there, or neither lookup proved anything.
        """

        if "plan" in missing:
            return (
                "release"
                if declaration["capability_id"] in _NEVER_AN_UNDO_CAPABILITIES
                else "hold"
            )
        if "task" in missing:
            disposition = self._ended_parent_disposition(declaration, record)
            return "release" if disposition == "readback" else disposition
        return None

    @staticmethod
    def _unread_settlement_due(record: Any, *, now: datetime) -> bool:
        """Its own evidence deadline has passed and no claim is live."""

        return now >= max(
            parse_timestamp(
                record.dispatch_intent["evidence_deadline"],
                field_name="evidence_deadline",
            ),
            parse_timestamp(
                record.claim_expires_at, field_name="claim_expires_at"
            ),
        )

    def _settle_unread_child(
        self,
        declaration: dict[str, Any],
        record: Any,
        *,
        now: datetime,
        release: bool = False,
        reason_code: str = TERMINAL_PARENT_UNVERIFIED_REASON,
    ) -> None:
        """HAMCP-797: manual review without a read, then the hold.

        The obligation file comes first, so a stop anywhere later still ends
        in a delivered audit event and a real hold. The plan and the ended
        parent are never rewritten. With ``release`` the child's own locks
        end instead, through the cleanup marker of an ended parent.
        """

        child_id = declaration["child_id"]
        audit = self.service.audit is not None
        self._write_terminal_obligation(
            declaration,
            self.children.runtime(child_id),
            # Without an audit log the lock alone keeps the file valid.
            _TerminalDuties(
                audit,
                "release" if release else "promote",
                now,
                "release" if release else "hold",
            ),
            reason="child_settling",
            now=now,
        )
        # For a hold this also takes away the cleanup marker of an unfinished
        # readback, which would release the lock instead of holding it.
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                "reconciliation_result": (
                    TERMINAL_PARENT_CLEANUP_PENDING
                    if release
                    else "transition_processed"
                ),
                "backoff_seconds": 0,
                "next_eligible_at": None,
            },
        )
        record = self.children.settle_unread_child(
            child_id,
            expected_claim_generation=record.claim_generation,
            reason_code=reason_code,
            now=now,
        )
        if release:
            self._finish_terminal_parent_child_cleanup(declaration, now=now)
            return
        try:
            lock_records = self.locks.records()
            step = self._unfinished_hold(
                declaration, record, self.children.runtime(child_id), lock_records
            )
            if step in {"promote", "record"}:
                self._finish_hold(declaration, step, lock_records)
        except Exception:  # noqa: BLE001 - counted; the file remembers it
            self._sweep_failures += 1

    def _unsent_end_due(
        self, declaration: dict[str, Any], record: Any, parent: Any, *,
        now: datetime,
    ) -> bool | None:
        """HAMCP-797: whether an unfinished, never-sent child may be ended.

        None when its plan and its parent task are not proven gone: then the
        cleanup of an ended task ends it. Its claim has to be over, and a plan
        that still exists must have lost its authority to run.
        """

        missing = self._proven_missing(declaration)
        if not missing or (parent is None and "task" not in missing):
            return None
        if parse_timestamp(
            record.claim_expires_at, field_name="claim_expires_at"
        ) > now:
            return False
        if "plan" in missing:
            return True
        plan = self.service.repository.read_for_inspection(
            declaration["plan_id"]
        )
        return plan is not None and now >= _dispatch_authority_expiry(
            plan
        ) + timedelta(seconds=EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS)

    def _end_unsent_child(
        self,
        declaration: dict[str, Any],
        record: Any,
        *,
        now: datetime,
        progress: dict[str, Any] | None = None,
    ) -> bool:
        """End it as never sent, then release its own locks.

        The obligation file comes first, so a stop between the two is
        finished by the next pass. The answer of ``cancel`` decides nothing:
        only the stored record tells whether the child has ended. Once the
        sweep's limits are used up the file waits for the next sweep.
        """

        progress = _obligation_progress() if progress is None else progress
        child_id = declaration["child_id"]
        name = self._write_terminal_obligation(
            declaration,
            self.children.runtime(child_id),
            # Without an audit log the lock alone keeps the file valid.
            _TerminalDuties(
                self.service.audit is not None, "release_unsent", now, "release"
            ),
            reason="child_settling",
            now=now,
        )
        self.children.cancel(
            child_id,
            now=now,
            diagnostic_codes=(ORPHAN_RECONCILIATION_REASON,),
            expected_claim_generation=record.claim_generation,
            require_expired_claim=True,
        )
        ended = self.children.get(child_id)
        if ended is None or not ended.terminal:
            return False
        if not _obligation_limit_reached(progress):
            self._settle_terminal_obligation(name, now=now, progress=progress)
        return True

    def _hold_without_sources(
        self, declaration: dict[str, Any], record: Any, *, now: datetime
    ) -> None:
        """HAMCP-797: a finished child with ordinary rows whose plan is gone.

        Perhaps an undo, whatever its outcome, so its declared keys become a
        real hold. While its parent is still active nothing changes: the
        generic sweep ends the parent first.
        """

        child_id = declaration["child_id"]
        runtime = self.children.runtime(child_id)
        if (
            not record.terminal
            or runtime["reconciliation_result"] == TERMINAL_PARENT_CLEANUP_PENDING
            or runtime["hold_release_authority"] is not None
            or not self._unread_settlement_due(record, now=now)
            or not self._parent_ended_or_missing(
                declaration["public_task_id"], {}
            )
        ):
            return
        lock_records = self.locks.records()
        step = self._hold_step(declaration, record, runtime, lock_records)
        if step in {"promote", "record"}:
            self._finish_hold(declaration, step, lock_records)

    def _reconcile_orphaned_children(
        self,
        *,
        declarations: tuple[dict[str, Any], ...],
        now: datetime,
        sweep_started: float,
        transition_limit: int,
        start_cursor: dict[str, Any] | None = None,
        monotonic: Callable[[], float] | None = None,
        obligation_names: set[str] | None = None,
        progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a fair historical slice without skipping pending authority.

        ``obligation_names`` are the existing obligation files, listed once
        for the sweep; the names of the files written here are added.
        ``progress`` counts what the sweep has done with these files.
        """

        clock = monotonic or time.monotonic
        if obligation_names is None:
            obligation_names = set(self.children.terminal_obligation_names())
        lock_records = self.locks.records()
        parents: dict[str, Any | None] = {}
        terminal_parent_readbacks: list[dict[str, Any]] = []
        processed = 0
        terminalized = 0
        examined = 0
        waiting_for_core = 0
        next_cursor = start_cursor
        for declaration in declarations:
            if (
                examined >= ORPHAN_RECOVERY_SCAN_LIMIT
                or waiting_for_core >= CORE_WAITER_LIMIT
                or (
                    clock() - sweep_started
                    >= RECOVERY_SWEEP_TIME_BUDGET_SECONDS
                )
            ):
                break
            examined += 1
            public_task_id = declaration["public_task_id"]
            record = self.children.get(declaration["child_id"])
            runtime = self.children.runtime(declaration["child_id"])
            cursor = self.children.recovery_cursor_for_declaration(
                declaration
            )
            # HAMCP-789/797: before the child's own retry time is looked at.
            # That time belongs to one recovery step, not to these duties.
            duties = self._adopt_terminal_obligation(
                declaration, record, runtime, lock_records,
                names=obligation_names, now=now,
            )
            if duties is not None and self._parent_ended_or_missing(
                public_task_id, parents
            ):
                if processed >= transition_limit:
                    break
                processed += 1
                obligation_names.add(
                    self._write_terminal_obligation(
                        declaration, runtime, duties, reason="adopted", now=now
                    )
                )
            if (
                runtime["next_eligible_at"] is not None
                and datetime.fromisoformat(runtime["next_eligible_at"]) > now
            ):
                next_cursor = cursor
                continue
            fault_key = "recovery_child:" + declaration["child_id"]
            with self._readiness_lock:
                fault_revision = self._readiness_faults.get(fault_key)
            # HAMCP-171: child status first. Both decisions below are false
            # without reading the parent unless the child exists and either
            # has no dispatch intent (orphan cleanup) or is terminal with a
            # recorded fault (terminal projection); only then read it.
            parent = None
            if record is not None and (
                record.dispatch_intent is None
                or (fault_revision is not None and record.terminal)
            ):
                if public_task_id not in parents:
                    parents[public_task_id] = (
                        self.service.task_repository.get(public_task_id)
                    )
                parent = parents[public_task_id]
            pending = self._orphan_cleanup_pending(
                parent=parent,
                declaration=declaration,
                record=record,
                runtime=runtime,
                lock_records=lock_records,
            )
            # HAMCP-797: with its plan or its parent task gone, a child that
            # was never sent ends here, and its rows are an obligation.
            unsent_end = None
            if (
                record is not None
                and record.dispatch_intent is None
                and (parent is None or parent.state in TERMINAL_TASK_STATES)
            ):
                if not record.terminal:
                    unsent_end = self._unsent_end_due(
                        declaration, record, parent, now=now
                    )
                elif self._unsent_lock_step(
                    declaration, record, lock_records
                ) is not None:
                    unsent_end = False
            without_sources = unsent_end is not None
            if without_sources:
                pending = False
                if record.terminal:
                    self._clear_readiness_fault(fault_key, fault_revision)
            # HAMCP-263 R1: a terminal-parent child whose durable cleanup
            # marker survived a fault or restart only finishes releasing its
            # exact-owner locks. It never reads, dispatches or projects.
            # HAMCP-271 R1-M1: the marker alone records the obligation. Family
            # eligibility is proved later by the cleanup step, before any
            # release; a transient read failure there keeps the marker, so it
            # never falls through to terminal-fault projection or retry
            # bookkeeping that would overwrite it.
            terminal_parent_cleanup = bool(
                not pending
                and record is not None
                and record.terminal
                and record.dispatch_intent is not None
                and runtime["reconciliation_result"]
                == TERMINAL_PARENT_CLEANUP_PENDING
            )
            # Preserve existing orphan cleanup when it still has work. All
            # other known terminal faults use exact projection reconciliation,
            # including verified no-ops and pre-dispatch terminal outcomes.
            terminal_fault = bool(
                fault_revision is not None
                and parent is not None and parent.state in TERMINAL_TASK_STATES
                and record is not None and record.terminal
                and not pending
                and not without_sources
                and not terminal_parent_cleanup
            )
            # HAMCP-263: a possibly dispatched child under an already
            # terminal parent is excluded from active recovery, so only this
            # historical scan can settle it. It is collected for one async
            # read-only readback; the parent itself is never changed.
            # HAMCP-271: every family listed in
            # _terminal_parent_readback_operations reads once at its expired
            # deadline. HAMCP-797: every other one is settled without a read.
            terminal_parent_readback = False
            settle_unread = False
            release_unread = False
            if (
                not pending
                and not terminal_fault
                and record is not None
                and record.dispatch_intent is not None
                and (terminal_parent_cleanup or not record.terminal)
            ):
                # Only nonterminal post-intent children, or terminal ones with
                # a pending cleanup marker, reach this read; any other
                # terminal dispatched child still reads no parent (HAMCP-171).
                # An unreadable parent stays with active recovery and health.
                try:
                    if public_task_id not in parents:
                        parents[public_task_id] = (
                            self.service.task_repository.get(public_task_id)
                        )
                    readback_parent = parents[public_task_id]
                except Exception:
                    readback_parent = None
                disposition = None
                if (
                    readback_parent is not None
                    and readback_parent.state in TERMINAL_TASK_STATES
                    and readback_parent.legacy_projection.get(
                        "execution_authority"
                    )
                    == F3_EXECUTION_AUTHORITY
                ):
                    disposition = (
                        "readback" if terminal_parent_cleanup
                        else self._ended_parent_disposition(declaration, record)
                    )
                if (
                    readback_parent is None or disposition == "undetermined"
                ) and (
                    terminal_parent_cleanup
                    or self._unread_settlement_due(record, now=now)
                ):
                    # HAMCP-797: its plan or its parent task may be gone.
                    missing = self._proven_missing(declaration)
                    if readback_parent is not None or "task" in missing:
                        disposition = (
                            self._disposition_without_sources(
                                declaration, record, missing
                            )
                            or disposition
                        )
                        if terminal_parent_cleanup:
                            # Its cleanup step asks again before it releases.
                            disposition = "readback"
                terminal_parent_readback = disposition == "readback"
                if (
                    disposition in {"hold", "release", "undetermined"}
                    and self._unread_settlement_due(record, now=now)
                ):
                    settle_unread = disposition != "undetermined"
                    release_unread = disposition == "release"
                    if not settle_unread and self.children.terminal_obligation_name(
                        declaration["child_id"]
                    ) not in obligation_names:
                        # Counted until it is known what may happen to it.
                        if processed >= transition_limit:
                            break
                        processed += 1
                        obligation_names.add(
                            self._write_terminal_obligation(
                                declaration,
                                runtime,
                                _TerminalDuties(
                                    False, "undetermined", now, "undetermined"
                                ),
                                reason="adopted",
                                now=now,
                            )
                        )
                if (
                    terminal_parent_readback
                    and not terminal_parent_cleanup
                    and _open_core_recovery_window(self.core_runtime)
                ):
                    # HAMCP-797: a waiting readback takes no slot here.
                    waiting_for_core += 1
                    terminal_parent_readback = False
            hold_step = self._unfinished_hold(
                declaration, record, runtime, lock_records
            )
            finish_hold = hold_step in {"promote", "record"}
            if (
                not pending
                and not terminal_fault
                and not terminal_parent_readback
                and not settle_unread
                and not unsent_end
                and not finish_hold
            ):
                next_cursor = cursor
                continue
            # Do not advance past work that could not receive this sweep's
            # transition authority. It will be the first historical candidate
            # on the next sweep, rather than waiting for a namespace rotation.
            if (
                processed >= transition_limit
            ):
                break
            processed += 1
            if finish_hold:
                # HAMCP-797: a stop between the finished record and its hold.
                # As for the typed families, a failure is counted and the
                # next pass tries again.
                try:
                    self._finish_hold(declaration, hold_step, lock_records)
                except Exception:  # noqa: BLE001 - counted, retried
                    self._sweep_failures += 1
                if not terminal_fault:
                    next_cursor = cursor
                    continue
            if terminal_parent_readback:
                terminal_parent_readbacks.append(declaration)
                next_cursor = cursor
                continue
            try:
                if terminal_fault:
                    self._reconcile_terminal_child_fault(declaration, now=now)
                elif settle_unread:
                    self._settle_unread_child(
                        declaration, record, now=now, release=release_unread
                    )
                    obligation_names.add(
                        self.children.terminal_obligation_name(
                            declaration["child_id"]
                        )
                    )
                    terminalized += 1
                    finished = True
                elif unsent_end:
                    finished = self._end_unsent_child(
                        declaration, record, now=now, progress=progress
                    )
                    obligation_names.add(
                        self.children.terminal_obligation_name(
                            declaration["child_id"]
                        )
                    )
                    terminalized += int(finished)
                else:
                    finished, child_terminalized = self._reconcile_orphaned_child(
                        declaration, now=now
                    )
                    terminalized += int(child_terminalized)
                if terminal_fault or finished:
                    self._clear_readiness_fault(fault_key, fault_revision)
            except Exception as exc:
                if self._audit_pending(exc):
                    self._wait_for_audit(declaration, now=now)
                    next_cursor = cursor
                    continue
                self._readiness_fault(fault_key)
                self._sweep_failures += 1
                runtime = self.children.runtime(declaration["child_id"])
                backoff = min(
                    max(5, int(runtime["backoff_seconds"]) * 2), 300
                )
                self.children.update_runtime(
                    declaration["child_id"],
                    changes={
                        "last_reconciliation_at": now.isoformat(),
                        "reconciliation_result": (
                            ("unrecorded_locks_authority_unresolved" if isinstance(exc, (UnrecordedLockAuthorityError, LockOwnershipError, GovernanceError))
                             else "unrecorded_locks_storage_error" if isinstance(exc, (ExecutionStorageError, LockStorageError))
                             else "unrecorded_locks_unexpected_error")
                            if record is not None and self._rows_unrecorded(
                                record,
                                self._related_lock_records(declaration, record, lock_records),
                            ) else "bounded_retry"
                        ),
                        "backoff_seconds": backoff,
                        "next_eligible_at": (
                            now + timedelta(seconds=backoff)
                        ).isoformat(),
                    },
                )
            next_cursor = cursor
        return {
            "processed": processed,
            "terminalized": terminalized,
            "examined": examined,
            "next_cursor": next_cursor,
            "terminal_parent_readbacks": tuple(terminal_parent_readbacks),
        }

    async def _recover_terminal_parent_child(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> bool:
        """HAMCP-263: settle a post-intent child of an already-terminal parent.

        Exactly one read-only readback runs through the durable-intent
        recovery path, so dispatch stays unreachable (``readback_only``) and
        the exact prepared readback binding is revalidated. One final read
        decides the long-expired evidence deadline: an exact match verifies,
        a mismatch fails verification, and anything else is indeterminate
        manual review with its reason. The child's locks are released rather
        than held because nothing will ever reconcile this child again. The
        terminal parent record is never rewritten: acknowledgment of its
        outcome is separate operator work. A durable cleanup marker is
        written before the readback can terminalize the child and is cleared
        only once no exact-owner lock remains, so a fault or restart anywhere
        in between resumes through the cleanup-only path without another read.
        Returns whether the child is now terminal with its cleanup complete;
        failure keeps a bounded retry with a readiness fault.
        """

        child_id = declaration["child_id"]
        if self._terminal_parent_cleanup_marked(child_id):
            return self._finish_terminal_parent_child_cleanup(
                declaration, now=now
            )
        fault_key = "recovery_child:" + child_id
        with self._readiness_lock:
            fault_revision = self._readiness_faults.get(fault_key)
        try:
            disposition, current, _record = self._reload_active_candidate(
                declaration,
                now=now,
                recovery_mode=_RECOVERY_MODE_POST_INTENT,
                allow_terminal_parent=True,
            )
            if disposition != "eligible":
                return False
            assert current is not None
            record = self.children.get(child_id)
            if self._active_recovery_mode(record) != _RECOVERY_MODE_POST_INTENT:
                return False
            task = self.service._load_task(current["public_task_id"])
            if task.state not in TERMINAL_TASK_STATES:
                # A nonterminal parent belongs to active recovery.
                return False
            plan = self.service._load_for_projection(current["plan_id"])
            if (
                plan.plan_id != current["plan_id"]
                or self.service.plan_hash(plan) != current["plan_hash"]
            ):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            if (
                self._ended_parent_disposition(current, record, plan)
                != "readback"
            ):
                # An unlisted family has no final read past its deadline;
                # releasing its locks without a read is not authorized here.
                raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
            if _open_core_recovery_window(self.core_runtime):
                # HAMCP-797: before the cleanup marker; nothing is recorded.
                return False
            prepared, requests = await self._load_prepared(
                plan, task, readback_child_id=child_id
            )
            # Durable before the executor can persist a terminal child.
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": TERMINAL_PARENT_CLEANUP_PENDING,
                },
            )
            await self._execute_child(
                plan,
                task,
                current,
                prepared[current["operation_ordinal"]],
                requests,
                readback_only=True,
                terminal_parent_readback=True,
            )
            latest = self.children.get(child_id)
            if latest is None:
                # Never read as "not terminal": that would replace the marker.
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            self._audit_record_events(current, latest)
            terminal = latest.terminal
            # The executor's own release may have been fenced or failed and
            # suppressed; release any remaining exact-owner lock here.
            settled = terminal and not self._release_terminal_parent_child_locks(
                current, latest
            )
            runtime = self.children.runtime(child_id)
            backoff = (
                0
                if settled
                else min(max(30, int(runtime["backoff_seconds"]) * 2), 300)
            )
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": (
                        TERMINAL_PARENT_READBACK_RESULT
                        if settled
                        else TERMINAL_PARENT_CLEANUP_PENDING
                        if terminal
                        else TERMINAL_PARENT_READBACK_PENDING
                    ),
                    "backoff_seconds": backoff,
                    "next_eligible_at": (
                        None
                        if settled
                        else (now + timedelta(seconds=backoff)).isoformat()
                    ),
                },
            )
            self._clear_readiness_fault(fault_key, fault_revision)
            return settled
        except Exception as exc:
            if self._audit_pending(exc):
                self._wait_for_audit(declaration, now=now)
                return False
            self._readiness_fault(fault_key)
            self._sweep_failures += 1
            try:
                runtime = self.children.runtime(child_id)
            except Exception:
                # HAMCP-271 R2-M1: unreadable runtime storage cannot show the
                # marker absent; leave it untouched for the next retry.
                return False
            backoff = min(max(5, int(runtime["backoff_seconds"]) * 2), 300)
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    # HAMCP-271 R2-M1: the durable marker alone keeps the
                    # cleanup obligation; no further child read decides it.
                    "reconciliation_result": (
                        TERMINAL_PARENT_CLEANUP_PENDING
                        if runtime["reconciliation_result"]
                        == TERMINAL_PARENT_CLEANUP_PENDING
                        else "bounded_retry"
                    ),
                    "backoff_seconds": backoff,
                    "next_eligible_at": (
                        now + timedelta(seconds=backoff)
                    ).isoformat(),
                },
            )
            return False

    def _terminal_parent_readback_family(
        self,
        declaration: dict[str, Any],
        record: Any,
        plan: Any = None,
        *,
        strict: bool = False,
    ) -> bool:
        """HAMCP-271: the child is in a family settled by one readback.

        The durable child's adapter, the declaration's registered adapter and
        (when given) the plan operation must all agree with one listed
        family; anything else keeps its existing recovery. Eligibility that
        cannot be proved (a lookup or plan read fails, or the plan read is
        not the declared plan) is never eligible. With ``strict`` it raises
        instead of answering False, so a marked cleanup retries with its
        marker rather than treating unknown as a proven other family.
        """

        families = _terminal_parent_readback_operations()
        adapter_id = getattr(record, "adapter_id", None)
        if adapter_id not in families:
            return False
        capability_id = declaration.get("capability_id")
        try:
            if self.registry.entry(capability_id).adapter_id != adapter_id:
                return False
        except Exception:
            if strict:
                raise
            return False
        capabilities = families[adapter_id]
        if capabilities is not None and capability_id not in capabilities:
            return False
        if capabilities is not None:
            return plan is None or plan.operation is capabilities[capability_id]
        # A governed rollback (inverse) plan keeps HAMCP-135's recovery: its
        # post-intent children stay conflict-held for manual review. Without
        # a given plan, the exact durable plan decides; unreadable is never
        # eligible.
        if plan is None:
            try:
                plan = self.service._load_for_projection(
                    declaration["plan_id"]
                )
                if plan.plan_id != declaration["plan_id"]:
                    raise GovernanceError(
                        ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                    )
            except Exception:
                if strict:
                    raise
                return False
        try:
            if any(inverse_eligibility.markers(op) for op in plan.operations):
                return False
        except Exception:
            if strict:
                raise
            return False
        return plan.operation in _CONFIGURATION_PLAN_OPERATIONS

    def _terminal_parent_cleanup_marked(self, child_id: str) -> bool:
        """HAMCP-263 R1: a terminal child still owes terminal-parent cleanup."""

        record = self.children.get(child_id)
        return bool(
            record is not None
            and record.terminal
            and record.dispatch_intent is not None
            and self.children.runtime(child_id)["reconciliation_result"]
            == TERMINAL_PARENT_CLEANUP_PENDING
        )

    def _release_terminal_parent_child_locks(
        self, declaration: dict[str, Any], record: Any
    ) -> int:
        """HAMCP-263 R1: release a terminal child's exact-owner locks.

        Only records whose key, generation, mode and owner match the child's
        own durable tokens are released, through the fenced exact-handle
        release. Any other related record, or a conflict hold, is ambiguous
        authority and fails closed. Returns how many related records remain.
        """

        if not record.terminal or record.dispatch_intent is None:
            raise GovernanceError(ErrorCode.EXECUTION_TASK_INVALID_STATE)
        lock_records = self._related_lock_records(
            declaration, record, self.locks.records()
        )
        if not lock_records:
            return 0
        if any(
            item.conflict_hold
            or not self._lock_record_matches_execution_authority(
                declaration, record, item
            )
            for item in lock_records
        ):
            raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
        owner = self._exact_lock_owner(declaration, record, lock_records)
        ordered = sorted(lock_records, key=lambda item: item.key.encode("utf-8"))
        self.locks.release(
            LockHandle(
                owner=owner,
                tokens=tuple(
                    LockToken(item.key, item.generation, item.mode)
                    for item in ordered
                ),
                acquired_at=ordered[0].acquired_at,
                lease_expires_at=ordered[0].lease_expires_at,
                timing=PRODUCTION_LOCK_TIMING,
            )
        )
        return len(
            self._related_lock_records(declaration, record, self.locks.records())
        )

    def _finish_terminal_parent_child_cleanup(
        self, declaration: dict[str, Any], *, now: datetime
    ) -> bool:
        """HAMCP-263 R1: resume an interrupted terminal-parent lock cleanup.

        The child already holds its terminal outcome from its one readback,
        so this step never prepares, reads, dispatches or projects, and the
        terminal parent is never rewritten. It rechecks the exact durable
        shape, releases only the child's exact-owner locks and clears the
        marker once none remain. Failure keeps the marker with a bounded
        retry. Returns False: no child is terminalized here.
        """

        child_id = declaration["child_id"]
        fault_key = "recovery_child:" + child_id
        with self._readiness_lock:
            fault_revision = self._readiness_faults.get(fault_key)
        try:
            record = self.children.get(child_id)
            if (
                record is None
                or not self._terminal_parent_cleanup_marked(child_id)
            ):
                return False
            # HAMCP-271 R1-M1: unknown eligibility raises and retries with
            # the marker kept; only a proven other family returns here, and
            # neither releases anything.
            # HAMCP-797: a plan or parent proven gone cannot answer. Then the
            # closed rule for such a child does, in place of the family.
            missing = self._missing_sources(declaration)
            unsourced = self._disposition_without_sources(
                declaration, record, missing
            )
            if unsourced == "undetermined" or (
                unsourced is None
                and not self._terminal_parent_readback_family(
                    declaration, record, strict=True
                )
            ):
                return False
            parent = self.service.task_repository.get(
                declaration["public_task_id"]
            )
            if "task" not in missing and (
                parent is None
                or parent.state not in TERMINAL_TASK_STATES
                or parent.legacy_projection.get("execution_authority")
                != F3_EXECUTION_AUTHORITY
            ):
                return False
            if unsourced == "hold" or (
                unsourced is None
                and record.normalized_outcome == "manual_review_required"
                and self._undoes_a_change(declaration)
            ):
                # HAMCP-797: an earlier version read this undo and marked it
                # for release. An undo keeps its locks: without the marker
                # the next pass makes the hold.
                self.children.update_runtime(
                    child_id,
                    changes={
                        "last_reconciliation_at": now.isoformat(),
                        "reconciliation_result": "transition_processed",
                        "backoff_seconds": 0,
                        "next_eligible_at": None,
                    },
                )
                self._clear_readiness_fault(fault_key, fault_revision)
                return False
            if self._release_terminal_parent_child_locks(declaration, record):
                raise GovernanceError(ErrorCode.EXECUTION_TASK_STORAGE_ERROR)
            self._audit_record_events(declaration, record)
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "reconciliation_result": TERMINAL_PARENT_READBACK_RESULT,
                    "backoff_seconds": 0,
                    "next_eligible_at": None,
                },
            )
            self._clear_readiness_fault(fault_key, fault_revision)
            return False
        except Exception:
            self._readiness_fault(fault_key)
            self._sweep_failures += 1
            runtime = self.children.runtime(child_id)
            backoff = min(max(5, int(runtime["backoff_seconds"]) * 2), 300)
            self.children.update_runtime(
                child_id,
                changes={
                    "last_reconciliation_at": now.isoformat(),
                    "backoff_seconds": backoff,
                    "next_eligible_at": (
                        now + timedelta(seconds=backoff)
                    ).isoformat(),
                },
            )
            return False

    def _end_ha_mcp_child(
        self,
        plan: Any,
        task: Any,
        declaration: dict[str, Any],
        record: Any,
        *,
        now: datetime,
    ) -> None:
        """HAMCP-898: end one child of the retired provider, or wait.

        Never a send, never a read. Unsent: rejected before dispatch, its locks
        free. Sent: manual review once its own evidence deadline has passed;
        then the 24-hour hold, or for a dashboard save the end of its locks.
        While a live claim or that deadline still runs, a later pass looks
        again. A child that cannot be ended safely raises, as any other failed
        recovery.
        """

        child_id = declaration["child_id"]
        if record is None or not (record.terminal or record.dispatch_intent):
            if self._terminate_expired_pre_intent(
                declaration, now=now, retired_provider=True
            ):
                return
            if record is None or parse_timestamp(
                record.claim_expires_at, field_name="claim_expires_at"
            ) <= now:
                _refuse_ha_mcp_plan(plan)
            self._look_again(child_id, now=now)
            return
        if not record.terminal:
            if not self._unread_settlement_due(record, now=now):
                self._look_again(child_id, now=now)
                return
            self._settle_unread_child(
                declaration,
                record,
                now=now,
                release=(
                    declaration["capability_id"] in _HA_MCP_RELEASED_CAPABILITIES
                ),
                reason_code=RETIRED_PROVIDER_UNVERIFIED_REASON,
            )
        self._project(plan, task)
        if self._terminal_parent_cleanup_marked(child_id):
            # The parent has ended now, so the locks can end as well. After a
            # stop before this line the marker is found again.
            self._finish_terminal_parent_child_cleanup(declaration, now=now)
            return
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                "reconciliation_result": "transition_processed",
                "backoff_seconds": 0,
                "next_eligible_at": None,
            },
        )

    def _look_again(self, child_id: str, *, now: datetime) -> None:
        """Give a child that must wait its next turn, 30 to 300 seconds on.

        It then leaves the checkpoint, and active discovery finds it again.
        """

        backoff = min(
            max(30, int(self.children.runtime(child_id)["backoff_seconds"]) * 2),
            300,
        )
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                "reconciliation_result": "observation_pending",
                "backoff_seconds": backoff,
                "next_eligible_at": (now + timedelta(seconds=backoff)).isoformat(),
            },
        )

    def _terminate_expired_pre_intent(
        self,
        declaration: dict[str, Any],
        *,
        now: datetime,
        check_plan: Any = None,
        retired_provider: bool = False,
    ) -> bool:
        """O9: reject abandoned pre-intent work after its expiry deadline.

        Recovery of a child whose plan dispatch authority has expired fails on
        every sweep.  Once the durable expiry plus the retry window has
        passed, the child is rejected before dispatch with the outcome the
        configuration preflight gives an expired plan, its exact locks are
        released and the task is projected.  Anything less certain keeps the
        bounded retry.  The executor is never called.

        HAMCP-797: given ``check_plan``, the plan as loaded, it only says
        whether it would and writes nothing.

        HAMCP-898: ``retired_provider`` ends work whose plan names ha-mcp. It
        can never be sent, so its expiry is not waited for.
        """

        child_id = declaration["child_id"]
        record = self.children.get(child_id)
        if record is None:
            return self._terminate_expired_unclaimed(
                declaration,
                now=now,
                check_plan=check_plan,
                retired_provider=retired_provider,
            )
        if (
            record.terminal
            or record.dispatch_intent is not None
            or record.dispatch_count
            or datetime.fromisoformat(record.claim_expires_at) > now
        ):
            return False
        plan = check_plan or self.service._load_for_projection(
            declaration["plan_id"]
        )
        task = self.service._load_task(declaration["public_task_id"])
        if (
            self.service.plan_hash(plan) != declaration["plan_hash"]
            or self._cancel_recorded(task.task_id)
        ):
            return False
        deadline = _dispatch_authority_expiry(plan) + timedelta(
            seconds=EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS
        )
        if now < deadline and not retired_provider:
            return False
        rows = self._related_lock_records(
            declaration, record, self.locks.records()
        )
        # R814-A2: the attempt stopped before it recorded its rows. Once their
        # lease has ended too, the exact settlement below proves the full set.
        unrecorded = self._rows_unrecorded(record, rows)
        if any(
            item.conflict_hold
            or (
                datetime.fromisoformat(item.lease_expires_at) > now
                if unrecorded
                else not self._lock_record_matches_execution_authority(
                    declaration, record, item
                )
            )
            for item in rows
        ):
            # A hold or another generation needs its own reconciler.
            return False
        if check_plan is not None:
            return True
        record = self.children.terminalize_expired_claim_pre_dispatch(
            child_id,
            expected_claim_generation=record.claim_generation,
            diagnostic_codes=_unsent_end_codes(retired_provider),
            now=now,
        )
        if unrecorded:
            # These rows are bound to the record only under an ended task.
            self._project(plan, task)
        self._release_orphaned_child_locks(declaration, record)
        self._project(plan, task)
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                "reconciliation_result": "transition_processed",
                "backoff_seconds": 0,
                "next_eligible_at": None,
            },
        )
        return True

    def _terminate_expired_unclaimed(
        self,
        declaration: dict[str, Any],
        *,
        now: datetime,
        check_plan: Any = None,
        retired_provider: bool = False,
    ) -> bool:
        """O9: reject expired declared work whose child was never claimed.

        A crash between task initialization and the first child claim leaves a
        declaration without a record, and expired preparation can never build
        one.  After the same deadline, the record is created already terminal
        from the declaration's own identity.  The public projection
        transaction orders this against cancel, and the child transaction
        orders it against a first claim; losing either race changes nothing.

        The same holds for a later step once every step before it is verified,
        for example when recovery refuses it under another policy version.
        """

        child_id = declaration["child_id"]
        plan = check_plan or self.service._load_for_projection(
            declaration["plan_id"]
        )
        task = self.service._load_task(declaration["public_task_id"])
        if (
            self.service.plan_hash(plan) != declaration["plan_hash"]
            or (
                not retired_provider
                and now
                < _dispatch_authority_expiry(plan)
                + timedelta(seconds=EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS)
            )
        ):
            return False
        declarations = self.children.declarations_for_task(task.task_id)
        ordinals = [item["child_id"] for item in declarations]
        if child_id not in ordinals:
            return False
        index = ordinals.index(child_id)
        for position, item in enumerate(declarations):
            current = self.children.get(item["child_id"])
            if position < index and (
                current is None
                or current.normalized_outcome != "succeeded_verified"
            ):
                return False
            if position > index and current is not None:
                return False
        if any(
            item.task_id == child_id for item in self.locks.records()
        ):
            # Locks without a claim record need their own reconciler.
            return False
        with self.children.public_projection_transaction():
            current_task = self.service._load_task(task.task_id)
            # After a verified step the task is already past preflight; the
            # next step then ends in any state that is not terminal.
            if index:
                open_task = current_task.state not in TERMINAL_TASK_STATES
            else:
                open_task = current_task.state in {
                    ExecutionTaskState.CREATED,
                    ExecutionTaskState.PREFLIGHT,
                }
            if not open_task or self._cancel_recorded(task.task_id):
                return False
            if check_plan is not None:
                return True
            record = self.children.materialize_expired_pre_dispatch(
                identity=ExecutionIdentity(
                    task_id=child_id,
                    plan_id=declaration["plan_id"],
                    attempt_id=declaration["attempt_id"],
                    request_id=declaration["request_id"],
                    owner_id=f"expired-{uuid.uuid4().hex}",
                ),
                adapter_id=declaration["adapter_id"],
                operation=declared_record_operation(declaration),
                target_type=declaration["target_type"],
                target_id=declaration["target_id"],
                prepared_operation_hash=declaration["prepared_operation_hash"],
                diagnostic_codes=_unsent_end_codes(retired_provider),
                now=now,
            )
        if record is None:
            return False
        self._project(plan, task)
        self.children.update_runtime(
            child_id,
            changes={
                "last_reconciliation_at": now.isoformat(),
                "reconciliation_result": "transition_processed",
                "backoff_seconds": 0,
                "next_eligible_at": None,
            },
        )
        return True

    def _prompt_observation_at(
        self, child_id: str, record: Any, *, now: datetime
    ) -> datetime | None:
        """HAMCP-752: when a pending observation-only child is read next.

        Inside ``PROMPT_OBSERVATION_WINDOW_SECONDS`` after the dispatch intent
        of a nonterminal operational child, the expiry of the lease its
        recorded locks hold now.  Otherwise, or on any doubt (no live lease,
        a conflict hold, a missing lock or an unreadable time), ``None``: the
        doubling backoff decides, as before.
        """

        if (
            record is None
            or record.terminal
            or record.adapter_id != OPERATIONAL_ADAPTER_ID
            or not isinstance(record.dispatch_intent, dict)
            or not record.lock_tokens
        ):
            return None
        try:
            committed = parse_timestamp(
                record.dispatch_intent.get("committed_at"),
                field_name="committed_at",
            )
            if now >= committed + timedelta(
                seconds=PROMPT_OBSERVATION_WINDOW_SECONDS
            ):
                return None
            tokens = {
                (item["key"], int(item["generation"]))
                for item in record.lock_tokens
            }
            held = [
                item
                for item in self.locks.records()
                if item.task_id == child_id
                and (item.key, item.generation) in tokens
            ]
            if len(held) != len(tokens) or any(
                item.conflict_hold for item in held
            ):
                return None
            expiry = min(
                parse_timestamp(item.lease_expires_at, field_name="lease_expires_at")
                for item in held
            )
        except Exception:  # noqa: BLE001 - doubt keeps the doubling backoff
            return None
        if not now < expiry <= now + timedelta(seconds=300):
            return None
        return expiry

    async def _recover_active_candidates(
        self,
        candidates: tuple[tuple[dict[str, Any], Any | None], ...],
        *,
        now: datetime,
        sweep_started: float,
        transition_limit: int,
        recovery_mode: str,
        monotonic: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """Reload authority, then run active work inside recovery bounds."""

        clock = monotonic or time.monotonic
        processed = 0
        transitions = 0
        selected: list[str] = []
        settled: list[str] = []
        dismissed: list[str] = []
        retry: list[str] = []
        # HAMCP-797: waiting for Core is neither a transition nor a retry.
        waiting_for_core: list[str] = []
        for reference, _selected_record in self._from_waiter_resume(
            recovery_mode, candidates
        ):
            if (
                transitions >= transition_limit
                or len(waiting_for_core) >= CORE_WAITER_LIMIT
                or (
                    clock() - sweep_started
                    >= RECOVERY_SWEEP_TIME_BUDGET_SECONDS
                )
            ):
                if waiting_for_core:
                    self._waiter_resume[recovery_mode] = reference["child_id"]
                break
            disposition, declaration, _current_record = (
                self._reload_active_candidate(
                    reference,
                    now=now,
                    recovery_mode=recovery_mode,
                )
            )
            if disposition == "dismissed":
                dismissed.append(reference["child_id"])
                continue
            if disposition == "deferred":
                retry.append(reference["child_id"])
                continue
            assert declaration is not None
            runtime = self.children.runtime(declaration["child_id"])
            transitions += 1
            selected.append(declaration["child_id"])
            fault_key = "recovery_child:" + declaration["child_id"]
            with self._readiness_lock:
                fault_revision = self._readiness_faults.get(fault_key)
            try:
                joined_active_execution = False
                plan = self.service._load_for_projection(
                    declaration["plan_id"]
                )
                task = self.service._load_task(
                    declaration["public_task_id"]
                )
                record = self.children.get(declaration["child_id"])
                if _ha_mcp_plan_reason(plan) is not None and not (
                    self._cancel_recorded(task.task_id)
                ):
                    # HAMCP-898: before every check that a send or a read
                    # needs, as neither can happen for this plan.
                    self._end_ha_mcp_child(
                        plan, task, declaration, record, now=now
                    )
                    processed += 1
                    settled.append(declaration["child_id"])
                    self._clear_readiness_fault(fault_key, fault_revision)
                    continue
                if (
                    _historical_policy(plan)
                    and self._active_recovery_mode(record)
                    not in {
                        _RECOVERY_MODE_POST_INTENT,
                        _RECOVERY_MODE_TERMINAL_PROJECTION,
                    }
                ):
                    # Old policy may retain only readback/reconciliation for
                    # a durable intent, or projection of an already terminal
                    # record. It can never initialize or dispatch pre-intent
                    # work under current authority.
                    raise GovernanceError(ErrorCode.POLICY_SNAPSHOT_MISMATCH)
                if (record is not None and record.terminal) or (
                    self._cancel_recorded(task.task_id)
                ):
                    # Terminal recovery is projection-only. Keeping this
                    # branch before preparation makes provider preparation
                    # and execution unreachable for both successful and
                    # non-success terminal outcomes, and for any recorded
                    # operator cancel (O3).
                    pass
                else:
                    current_recovery_mode = self._active_recovery_mode(record)
                    post_intent_readback = bool(
                        current_recovery_mode == _RECOVERY_MODE_POST_INTENT
                    )
                    # O9: past the expiry deadline, pre-intent work ends
                    # locally before preparation, so no provider or provider
                    # identity contact can precede, delay or gate it.
                    if (
                        not post_intent_readback
                        and now
                        >= _dispatch_authority_expiry(plan)
                        + timedelta(
                            seconds=EXPIRED_PRE_INTENT_RETRY_WINDOW_SECONDS
                        )
                        and self._terminate_expired_pre_intent(
                            declaration, now=now
                        )
                    ):
                        processed += 1
                        settled.append(declaration["child_id"])
                        self._clear_readiness_fault(fault_key, fault_revision)
                        continue
                    if (
                        self._waits_for_core(declaration, record, now=now)
                        if post_intent_readback
                        else self._unsent_waits_for_core(plan, task)
                    ):
                        # HAMCP-742/797: work inside an open Core restart
                        # window waits before any preparation, preflight,
                        # claim or event, so an unsent task stays applicable
                        # and no readiness fault is recorded.  An unreadable
                        # projection adds no wait (the entry refusal's doubt
                        # rule).  ``_still_waits`` decides the same way.
                        transitions -= 1
                        waiting_for_core.append(declaration["child_id"])
                        continue
                    if (
                        not post_intent_readback
                        and self._pre_intent_task(task)
                        and not self._entry_admitted(plan)
                    ):
                        # HAMCP-232/145 M1: pre-intent recovery of an
                        # unadmitted plan waits, unchanged, for admission.
                        retry.append(declaration["child_id"])
                        continue
                    if post_intent_readback:
                        prepared, requests = await self._load_prepared(
                            plan,
                            task,
                            readback_child_id=declaration["child_id"],
                        )
                    else:
                        prepared, requests = await self._load_prepared(
                            plan, task
                        )
                    operation = prepared[declaration["operation_ordinal"]]
                    # A cancel recorded during the awaits above wins; recovery
                    # never enters preflight or dispatch for it (O3).
                    cancelled_meanwhile = (
                        not post_intent_readback
                        and self._cancel_recorded(task.task_id)
                    )
                    if cancelled_meanwhile:
                        result = None
                    elif post_intent_readback:
                        result = await self._execute_child(
                            plan,
                            task,
                            declaration,
                            operation,
                            requests,
                            readback_only=True,
                        )
                    else:
                        if record is None or record.dispatch_intent is None:
                            task = self._enter_public_preflight(task)
                        result = await self._execute_child(
                            plan,
                            task,
                            declaration,
                            operation,
                            requests,
                        )
                    if result is not None and result.duplicate_execution:
                        self._sweep_collisions += 1
                        # Reusing an expired claim for readback is also marked
                        # duplicate. Only a live ownership collision defers
                        # projection; recovered progress must still publish.
                        joined_active_execution = (
                            not result.terminal
                            and "active_execution_exists" in result.diagnostic_codes
                        )
                if not joined_active_execution:
                    # HAMCP-911: the step may have changed the stored plan.
                    self._project(
                        self.service._load_for_projection(plan.plan_id), task
                    )
                processed += 1
                latest = self.children.get(declaration["child_id"])
                pending = latest is not None and not latest.terminal
                backoff = (
                    min(
                        max(30, int(runtime["backoff_seconds"]) * 2),
                        300,
                    )
                    if pending
                    else 0
                )
                next_eligible = now + timedelta(seconds=backoff)
                prompt_at = (
                    self._prompt_observation_at(
                        declaration["child_id"], latest, now=now
                    )
                    if pending
                    else None
                )
                if prompt_at is not None:
                    # HAMCP-752: read again when the held lease frees.
                    next_eligible = prompt_at
                    backoff = max(
                        1, int(-(-(prompt_at - now).total_seconds() // 1))
                    )
                self.children.update_runtime(
                    declaration["child_id"],
                    changes={
                        "last_reconciliation_at": now.isoformat(),
                        "reconciliation_result": (
                            "observation_pending"
                            if pending
                            else "transition_processed"
                        ),
                        "backoff_seconds": backoff,
                        "next_eligible_at": (
                            next_eligible.isoformat() if pending else None
                        ),
                    },
                )
                settled.append(declaration["child_id"])
                self._clear_readiness_fault(fault_key, fault_revision)
            except Exception as exc:
                waiting = self._audit_pending(exc)
                try:
                    expired_terminal = self._terminate_expired_pre_intent(
                        declaration, now=now
                    )
                except Exception as late:
                    expired_terminal = False
                    # Any other error in either place is still a fault.
                    waiting = waiting and self._audit_pending(late)
                if expired_terminal:
                    processed += 1
                    settled.append(declaration["child_id"])
                    self._clear_readiness_fault(fault_key, fault_revision)
                    continue
                if waiting:
                    self._wait_for_audit(declaration, now=now)
                    retry.append(declaration["child_id"])
                    continue
                self._readiness_fault(fault_key)
                self._sweep_failures += 1
                backoff = min(
                    max(5, int(runtime["backoff_seconds"]) * 2), 300
                )
                self.children.update_runtime(
                    declaration["child_id"],
                    changes={
                        "last_reconciliation_at": now.isoformat(),
                        "reconciliation_result": "bounded_retry",
                        "backoff_seconds": backoff,
                        "next_eligible_at": (
                            now + timedelta(seconds=backoff)
                        ).isoformat(),
                    },
                )
                retry.append(declaration["child_id"])
        return {
            "processed": processed,
            "transitions": transitions,
            "selected_child_ids": tuple(selected),
            "settled_child_ids": tuple(settled),
            "dismissed_child_ids": tuple(dismissed),
            "retry_child_ids": tuple(retry),
            "waiting_child_ids": tuple(waiting_for_core),
        }

    def owns_post_intent_reconciliation(self, public_task_id: str) -> bool:
        """HAMCP-263: F3 recovery owns a parent with a post-intent child.

        Active recovery observes a nonterminal post-intent child and projects
        a terminal one, so the generic governance sweep must not decide the
        parent first. No lock, claim, or provider contact.

        HAMCP-797: a missing or unreadable child or manifest raises. It is also
        recorded as a readiness fault, so new governed changes are refused until
        a complete pass has read everything again. An unknown task is not owned.
        """

        try:
            owned = False
            declarations = self.children.declarations_for_task(public_task_id)
            if (
                not declarations
                and self.service.task_repository.get(public_task_id) is not None
            ):
                raise ExecutionRecordCorrupt("F3 manifest is missing")
            for item in declarations:
                record = self.children.get(item["child_id"])
                if record is None:
                    # Not claimed yet is normal; this raises when no file exists.
                    self.children.runtime(item["child_id"])
                elif record.dispatch_intent is not None:
                    owned = True
            return owned
        except Exception:
            self._readiness_fault("recovery_pass")
            raise

    def _intents_to_publish(self, public_task_id: str) -> tuple[list[Any], Any]:
        """What the public task and plan still lack; read-only.

        Raises for a missing child file or manifest: a lost record is never
        "nothing was sent".
        """

        task = self.service.task_repository.get(public_task_id)
        if task is None or task.state in TERMINAL_TASK_STATES:
            return [], None
        declarations = self.children.declarations_for_task(public_task_id)
        if not declarations:
            raise ExecutionRecordCorrupt("F3 manifest is missing")
        intents = []
        for declaration in declarations:
            record = self.children.get(declaration["child_id"])
            if record is None:
                # No record yet is normal; no file is not, and this raises for it.
                self.children.runtime(declaration["child_id"])
            elif record.dispatch_intent is not None:
                intents.append((declaration, record))
        if not intents:
            return [], None
        published = {
            attempt.get("child_execution_id") for attempt in task.provider_attempts
        }
        plan = self.service.repository.read_for_inspection(task.plan_id)
        if plan is not None and plan.status not in {
            PlanStatus.APPLYING, PlanStatus.FAILED
        }:
            plan = None
        return [
            item for item in intents if item[0]["child_id"] not in published
        ], plan

    def _publish_task_intents(
        self, public_task_id: str, *, skip_locked: bool
    ) -> bool:
        """HAMCP-797: make stored intents public. False: its plan is locked."""

        task = self.service.task_repository.get(public_task_id)
        if task is None:
            return True
        if skip_locked:
            lock = self.service._plan_locks.get(task.plan_id)
            if lock is not None and lock.locked():
                return False
        if (
            task.legacy_projection.get("execution_authority")
            != F3_EXECUTION_AUTHORITY
        ):
            return True
        intents, plan = self._intents_to_publish(public_task_id)
        if not intents and plan is None:
            return True
        with self.children.public_projection_transaction():
            intents, plan = self._intents_to_publish(public_task_id)
            for declaration, record in intents:
                self._project_dispatch(
                    self.service._load_task(public_task_id), record, declaration
                )
            if plan is not None:
                if (
                    plan.status is PlanStatus.FAILED
                    # Otherwise the start's "failed" text is no longer true.
                    and not _undo_restart_failure(plan)
                    and (
                        not plan.failure_information or _has_start_text(plan)
                    )
                ):
                    # It failed for another reason, but a step was sent and
                    # its result is not settled. The text that stays on the
                    # plan makes the intent refuse every later step.
                    plan.failure_information = dict(_ALREADY_FAILED)
                plan.status = PlanStatus.VERIFICATION_REQUIRED
                plan.execution_outcome = "observing"
                self.service._save(plan)
        return True

    def _publish_recorded_intents(self) -> bool:
        """Run the step for every open task. True: at least one was skipped."""

        skipped = False
        try:
            for public_task_id in self.service.task_repository.f3_nonterminal_task_ids(
                limit=MAX_F3_PUBLIC_TASKS
            ):
                if not self._publish_task_intents(public_task_id, skip_locked=True):
                    skipped = True
        except BaseException:
            self._readiness_fault("recovery_pass")
            raise
        return skipped

    def _publish_after_a_stop(self, plan_id: str) -> None:
        """The step for a stopped apply, which still raises its own exception."""

        try:
            task = self.service.task_repository.get_for_plan(plan_id)
            if task is not None:
                self._publish_task_intents(task.task_id, skip_locked=False)
        except Exception:
            self._readiness_fault("recovery_pass")

    async def _correct_verified_plans(self) -> None:
        """HAMCP-883: finish plans whose own verified result was not saved.

        A stop between the end of the task and the save of its plan leaves the
        plan with the text of the next start. Once per start; no provider is
        read and nothing is sent.
        """

        for task_id in self.service.task_repository.f3_task_ids():
            await asyncio.sleep(0)
            try:
                self._correct_verified_plan(task_id)
            except (
                ChangePlanStorageError,
                ExecutionStorageError,
                ExecutionTaskStorageError,
                GovernanceError,
                ValueError,
            ):
                # Not proven: the plan stays as stored.
                continue

    def _verified_task_with_other_plan(self, task_id: str) -> tuple[Any, Any] | None:
        """The verified task and its plan, when the plan says anything else."""

        task = self.service.task_repository.get(task_id)
        if task is None or task.state != ExecutionTaskState.SUCCEEDED_VERIFIED:
            return None
        plan = self.service.repository.read_for_inspection(task.plan_id)
        if (
            plan is None
            or plan.applied_at is not None
            or plan.status
            not in {
                PlanStatus.APPLYING,
                PlanStatus.APPROVED,
                PlanStatus.EXPIRED,
                PlanStatus.FAILED,
                PlanStatus.VERIFICATION_REQUIRED,
            }
        ):
            return None
        return task, plan

    def _correct_verified_plan(self, task_id: str) -> None:
        """Audit event first, then the plan; any doubt leaves it as stored."""

        audit = self.service.audit
        if (
            audit is None
            or not audit.enabled
            or self._verified_task_with_other_plan(task_id) is None
        ):
            return
        with self.children.public_projection_transaction():
            found = self._verified_task_with_other_plan(task_id)
            if found is None:
                return
            task, plan = found
            lock = self.service._plan_locks.get(plan.plan_id)
            if (
                (lock is not None and lock.locked())
                or task.plan_hash != self.service.plan_hash(plan)
                or (
                    plan.operational is not None
                    and plan.operational.dispatch.get("attempt_count") != 0
                )
            ):
                return
            declarations, records = self._validate_sequence_state(task)
            published = {
                attempt.get("child_execution_id")
                for attempt in task.provider_attempts
            }
            if any(
                record is None
                or record.normalized_outcome != "succeeded_verified"
                or (
                    record.dispatch_intent is not None
                    and declaration["child_id"] not in published
                )
                for declaration, record in zip(declarations, records, strict=True)
            ):
                return
            before = {
                "plan_status_before": plan.status.value,
                "plan_outcome_before": plan.execution_outcome,
            }
            if not _undo_restart_failure(plan):
                return
            approval = plan.approval
            if approval.consumed_at is not None:
                # A read after the expiry may have marked a used approval.
                for item in (approval, approval.elevated_risk_acknowledgement):
                    if item is not None:
                        item.state = ApprovalState.CONSUMED
                approval.bundle_state = "consumed"
            self._project_locked(
                plan, task, require_audit_complete=True, save=False
            )
            event = {
                "event": "f3_plan_result_corrected",
                "access": "write",
                "operation_class": "f3_execution_lifecycle",
                "task_id": task_id,
                "plan_id": plan.plan_id,
                **before,
                "plan_status_after": plan.status.value,
                "plan_outcome_after": plan.execution_outcome,
                "reason_code": "stopped_before_plan_save",
            }
            event["audit_event_id"] = stable_hash(event)
            if audit.write_batch([event]) == 1:
                self.service._save(plan)

    async def recover_once(self, trigger: str) -> dict[str, int]:
        skipped = self._publish_recorded_intents()
        with self._readiness_lock:
            if self._recovery_running:
                self._sweep_collisions += 1
                return {"processed": 0, "eligible_limit": RECOVERY_BATCH_SIZE}
            if trigger == "periodic":
                self._supervisor_task = asyncio.current_task()
            self._recovery_running = True
            faults = dict(self._readiness_faults)
            initial = not self._startup_complete
        try:
            # A scheduler page cannot clear corruption outside that page.
            with self._readiness_lock:
                revision = self._readiness_revision
            if initial or faults:
                self._validate_readiness_storage()
            if trigger == "startup" and initial:
                # HAMCP-542: remove plan records written before the helper
                # effect-data credential fix. Only counts reach the audit.
                try:
                    retired = (
                        self.service.repository.retire_pre_fix_effect_records()
                    )
                except Exception:
                    self._readiness_fault("effect_record_upgrade")
                else:
                    if retired["failed"]:
                        self._readiness_fault("effect_record_upgrade")
                    if self.service.audit is not None and any(
                        count for key, count in retired.items()
                        if key != "scanned"
                    ):
                        self.service.audit.write(
                            {
                                "event": "governance_effect_record_upgrade",
                                "access": "write",
                                "operation_class": "governance_storage_upgrade",
                                **{
                                    f"records_{key}": count
                                    for key, count in retired.items()
                                },
                            }
                        )
            token = _RECOVERY_READINESS.set((self, revision))
            try:
                result = await self._recover_once(trigger)
                if trigger == "startup" and initial:
                    await self._correct_verified_plans()
            finally:
                _RECOVERY_READINESS.reset(token)
            for key, fault_revision in faults.items():
                # A fault raised again in this pass has a newer revision.
                if key.startswith(
                    "recovery_child:"
                ) and self._never_sent_step_ended_with_task(key.split(":", 1)[1]):
                    self._clear_readiness_fault(key, fault_revision)
            diagnostic_faults = {
                key: value for key, value in faults.items()
                if key in {"storage_read", "health", "reconciliation", "recovery_pass"}
                or key.startswith("task_projection:")
            }
            if initial or diagnostic_faults:
                self._validate_readiness_storage()
                for key, revision in diagnostic_faults.items():
                    # A pass that skipped a locked task did not read it.
                    if key != "recovery_pass" or (
                        self._last_sweep_complete and not skipped
                    ):
                        self._clear_readiness_fault(key, revision)
            with self._readiness_lock:
                if not self._readiness_faults and self._last_sweep_complete:
                    self._startup_complete = True
            return result
        except BaseException:
            # Cancellation must be visible too; preserve the original exception.
            self._readiness_fault("recovery_pass")
            raise
        finally:
            with self._readiness_lock:
                self._recovery_running = False

    async def _recover_once(self, trigger: str) -> dict[str, int]:
        del trigger
        self._coordinator_initialized = True
        now = self.service.now()
        self._last_sweep_at = now.isoformat()
        self._next_sweep_at = (now + timedelta(seconds=RECOVERY_CADENCE_SECONDS)).isoformat()
        clock = self._recovery_monotonic
        sweep_started = clock()
        deadline_reached = lambda: (
            clock() - sweep_started
            >= RECOVERY_SWEEP_TIME_BUDGET_SECONDS
        )

        # A priority candidate durably checkpointed by a prior bounded
        # discovery sweep receives the first recovery opportunity. This
        # includes observation-only post-intent work and projection-only
        # terminal work. The checkpoint is navigation evidence only: every
        # authority surface is reloaded immediately before recovery.
        checkpoint_expected = self.children.active_recovery_checkpoint()
        checkpoint_selection = self._checkpointed_priority_candidates(
            checkpoint_expected,
            now=now,
            sweep_started=sweep_started,
            monotonic=clock,
        )
        checkpoint_candidates = checkpoint_selection["candidates"]
        checkpoint_recovery = await self._recover_active_candidates(
            checkpoint_candidates,
            now=now,
            sweep_started=sweep_started,
            transition_limit=RECOVERY_BATCH_SIZE,
            recovery_mode=_RECOVERY_MODE_CHECKPOINT,
            monotonic=clock,
        )
        checkpoint_handled_ids = {
            *checkpoint_selection["dismissed_child_ids"],
            *checkpoint_recovery["settled_child_ids"],
            *checkpoint_recovery["dismissed_child_ids"],
            # A waiting child leaves the checkpoint; discovery finds it again.
            *checkpoint_recovery["waiting_child_ids"],
        }
        checkpoint_remaining = (
            *(
                declaration
                for declaration, _record in checkpoint_candidates
                if declaration["child_id"] not in checkpoint_handled_ids
            ),
            *checkpoint_selection["retained"],
        )
        checkpoint_current = (
            self.children.active_recovery_checkpoint_for_candidates(
                checkpoint_remaining
            )
        )
        if checkpoint_current != checkpoint_expected:
            self.children.replace_active_recovery_checkpoint(
                expected=checkpoint_expected,
                next_checkpoint=checkpoint_current,
            )

        # Active work is selected from authoritative nonterminal parent and
        # child state, never from the historical declaration cursor. Discovery
        # runs only after pending post-intent work and stops at the shared
        # deadline. Newly discovered post-intent work is checkpointed before
        # recovery so a budget boundary or crash cannot cause perpetual rescan.
        inactive_cursor = self.children.active_recovery_cursor()
        active_selection: dict[str, Any] = {
            "candidates": (),
            "expected_cursor": inactive_cursor,
            "next_cursor": inactive_cursor,
            "tasks_examined": 0,
            "manifest_reads": 0,
            "declarations_examined": 0,
        }
        remaining_priority_capacity = max(
            0,
            RECOVERY_BATCH_SIZE - checkpoint_recovery["transitions"],
        )
        if remaining_priority_capacity and not deadline_reached():
            active_selection = self._active_recovery_candidates(
                now=now,
                sweep_started=sweep_started,
                monotonic=clock,
            )
        active_candidates = active_selection["candidates"]
        post_intent_candidates = tuple(
            item
            for item in active_candidates
            if self._active_recovery_mode(item[1])
            == _RECOVERY_MODE_POST_INTENT
        )
        post_intent_candidates, sent_waiting_ids = self._set_waiters_aside(
            post_intent_candidates, now=now, stop=deadline_reached
        )
        terminal_projection_candidates = tuple(
            item
            for item in active_candidates
            if self._active_recovery_mode(item[1])
            == _RECOVERY_MODE_TERMINAL_PROJECTION
        )
        pre_intent_candidates = tuple(
            item
            for item in active_candidates
            if self._active_recovery_mode(item[1])
            == _RECOVERY_MODE_PRE_INTENT
        )
        navigation = self.service.task_repository.navigation_metrics()
        has_terminal_history = (
            navigation["record_count"]
            > navigation["nonterminal_record_count"]
            # HAMCP-797: also when a child's parent task is gone.
            or not self.children.manifest_task_ids().issubset(
                self.service.task_repository.f3_task_ids()
            )
        )

        # Nonterminal possibly-dispatched work retains first priority. Exact
        # terminal projection then owns the remaining priority capacity and
        # is checkpointed before any public projection write.
        fresh_post_intent_candidates = post_intent_candidates[
            :remaining_priority_capacity
        ]
        projection_capacity = max(
            0,
            remaining_priority_capacity
            - len(fresh_post_intent_candidates),
        )
        fresh_projection_candidates = terminal_projection_candidates[
            :projection_capacity
        ]
        fresh_priority_candidates = (
            *fresh_post_intent_candidates,
            *fresh_projection_candidates,
        )
        # Deferred checkpoint entries are non-authoritative navigation. When
        # they fill the durable bound, evict only as many deferred references
        # as necessary to checkpoint newly eligible priority work. Evicted
        # children remain reachable through authoritative active discovery;
        # retry IDs also prevent the round-robin cursor from advancing past an
        # unsettled sweep. The original order makes eviction deterministic.
        checkpoint_composition_remaining = checkpoint_remaining
        overflow = max(
            0,
            len(checkpoint_composition_remaining)
            + len(fresh_priority_candidates)
            - ACTIVE_RECOVERY_CHECKPOINT_LIMIT,
        )
        if overflow:
            deferred_ids = set(
                checkpoint_selection["deferred_child_ids"]
            )
            evictable_ids = [
                declaration["child_id"]
                for declaration in reversed(
                    checkpoint_composition_remaining
                )
                if declaration["child_id"] in deferred_ids
            ]
            evicted_ids = set(evictable_ids[:overflow])
            checkpoint_composition_remaining = tuple(
                declaration
                for declaration in checkpoint_composition_remaining
                if declaration["child_id"] not in evicted_ids
            )
        fresh_checkpoint_capacity = max(
            0,
            ACTIVE_RECOVERY_CHECKPOINT_LIMIT
            - len(checkpoint_composition_remaining),
        )
        fresh_priority_candidates = fresh_priority_candidates[
            :fresh_checkpoint_capacity
        ]
        fresh_checkpoint = (
            self.children.active_recovery_checkpoint_for_candidates(
                (
                    *checkpoint_composition_remaining,
                    *(
                        declaration
                        for declaration, _record
                        in fresh_priority_candidates
                    ),
                )
            )
        )
        if fresh_checkpoint != checkpoint_current:
            self.children.replace_active_recovery_checkpoint(
                expected=checkpoint_current,
                next_checkpoint=fresh_checkpoint,
            )
            checkpoint_current = fresh_checkpoint

        # Possibly dispatched work owns the complete available batch before
        # historical cleanup receives a reservation. Recovery remains
        # observation/verification-only because _execute_child enforces the
        # durable-intent no-redispatch boundary.
        fresh_priority = await self._recover_active_candidates(
            fresh_priority_candidates,
            now=now,
            sweep_started=sweep_started,
            transition_limit=remaining_priority_capacity,
            recovery_mode=_RECOVERY_MODE_CHECKPOINT,
            monotonic=clock,
        )
        fresh_handled_ids = {
            *fresh_priority["settled_child_ids"],
            *fresh_priority["dismissed_child_ids"],
            *fresh_priority["waiting_child_ids"],
        }
        fresh_remaining = tuple(
            declaration
            for declaration, _record in fresh_priority_candidates
            if declaration["child_id"] not in fresh_handled_ids
        )
        next_checkpoint = (
            self.children.active_recovery_checkpoint_for_candidates(
                (*checkpoint_composition_remaining, *fresh_remaining)
            )
        )
        if next_checkpoint != checkpoint_current:
            self.children.replace_active_recovery_checkpoint(
                expected=checkpoint_current,
                next_checkpoint=next_checkpoint,
            )
            checkpoint_current = next_checkpoint
        priority_recovery = {
            "processed": (
                checkpoint_recovery["processed"]
                + fresh_priority["processed"]
            ),
            "transitions": (
                checkpoint_recovery["transitions"]
                + fresh_priority["transitions"]
            ),
            "selected_child_ids": (
                *checkpoint_recovery["selected_child_ids"],
                *fresh_priority["selected_child_ids"],
            ),
            "settled_child_ids": (
                *checkpoint_recovery["settled_child_ids"],
                *fresh_priority["settled_child_ids"],
            ),
            "dismissed_child_ids": (
                *checkpoint_selection["dismissed_child_ids"],
                *checkpoint_recovery["dismissed_child_ids"],
                *fresh_priority["dismissed_child_ids"],
            ),
            "retry_child_ids": (
                *checkpoint_selection["deferred_child_ids"],
                *checkpoint_recovery["retry_child_ids"],
                *fresh_priority["retry_child_ids"],
            ),
            "waiting_child_ids": (
                *checkpoint_recovery["waiting_child_ids"],
                *sent_waiting_ids,
                *fresh_priority["waiting_child_ids"],
            ),
        }

        # The historical cursor is separate scheduling evidence for terminal
        # orphan discovery. It advances only through declarations safely
        # examined; an eligible orphan that lacks transition/time capacity is
        # deliberately left immediately before the persisted cursor.
        page = {
            "cursor": self.children.recovery_cursor(),
            "declarations": (),
            "manifest_reads": 0,
        }
        obligation_names = set(self.children.terminal_obligation_names())
        obligation_progress = _obligation_progress()
        orphaned: dict[str, Any] = {
            "processed": 0,
            "terminalized": 0,
            "examined": 0,
            "next_cursor": page["cursor"],
        }
        remaining = max(
            0, RECOVERY_BATCH_SIZE - priority_recovery["transitions"]
        )
        historical_limit = (
            remaining
            if not pre_intent_candidates
            else min(1, remaining)
        )
        if (
            has_terminal_history
            and historical_limit
            and not deadline_reached()
        ):
            page = self.children.recovery_declaration_page(
                limit=RECOVERY_DECLARATION_PAGE_SIZE,
                should_stop=deadline_reached,
            )
            orphaned = self._reconcile_orphaned_children(
                declarations=page["declarations"],
                now=now,
                sweep_started=sweep_started,
                transition_limit=historical_limit,
                start_cursor=page["cursor"],
                monotonic=clock,
                obligation_names=obligation_names,
                progress=obligation_progress,
            )
            for declaration in orphaned["terminal_parent_readbacks"]:
                if deadline_reached():
                    break
                orphaned["terminalized"] += int(
                    await self._recover_terminal_parent_child(
                        declaration, now=now
                    )
                )

        drained = await self._drain_terminal_obligations(
            obligation_names,
            now=now,
            stop=deadline_reached,
            progress=obligation_progress,
        )

        # Historical cleanup receives one bounded fairness slot ahead of
        # lower-priority pre-intent work when both classes exist. Any unused
        # slot returns to pre-intent recovery inside the same batch/time bound.
        pre_intent_limit = max(
            0,
            RECOVERY_BATCH_SIZE
            - priority_recovery["transitions"]
            - orphaned["processed"],
        )
        pre_intent = {
            "processed": 0,
            "transitions": 0,
            "selected_child_ids": (),
            "settled_child_ids": (),
            "dismissed_child_ids": (),
            "retry_child_ids": (),
            "waiting_child_ids": (),
        }
        if (
            pre_intent_candidates
            and pre_intent_limit
            and not deadline_reached()
        ):
            pre_intent = await self._recover_active_candidates(
                pre_intent_candidates,
                now=now,
                sweep_started=sweep_started,
                transition_limit=pre_intent_limit,
                recovery_mode=_RECOVERY_MODE_PRE_INTENT,
                monotonic=clock,
            )
        settled_ids = {
            *priority_recovery["settled_child_ids"],
            *pre_intent["settled_child_ids"],
        }

        stale_release_decisions = {}
        inverse_settled = set()
        held_without_sources = set()
        proven_missing: dict[str, frozenset[str]] = {}
        for lock_record in (
            () if deadline_reached() else self.locks.expired_records(now=now)
        ):
            if deadline_reached():
                break
            try:
                declaration = self.children.declaration(lock_record.task_id)
            except Exception:
                self._readiness_fault("storage_read")
                continue
            # HAMCP-797: a plan or task proven gone does not fail the pass. It
            # is proven once per child: an undo has a row for each of its keys
            # and may keep them all, and its plan is slow to read.
            context, missing = None, proven_missing.get(lock_record.task_id)
            if missing is None:
                context, missing = self._inverse_context_or_missing(
                    lock_record.task_id
                )
                if missing:
                    proven_missing[lock_record.task_id] = missing
            if context is not None:
                _plan, inverse_task, _declarations, _records = context
                if inverse_task.task_id not in inverse_settled:
                    self._settle_inverse_sequence_locks(inverse_task)
                    inverse_settled.add(inverse_task.task_id)
                # Expiration is not fresh inverse admission. Only exact
                # sequence settlement above can release retained generations.
                continue
            execution = self.children.get(lock_record.task_id)
            if (
                missing
                and declaration["capability_id"]
                not in _NEVER_AN_UNDO_CAPABILITIES
                and (execution is None or execution.dispatch_intent is not None)
            ):
                # Perhaps an undo: a sent child is held, never released. The
                # first row makes the hold, which covers the others.
                if execution is not None and (
                    lock_record.task_id not in held_without_sources
                ):
                    held_without_sources.add(lock_record.task_id)
                    self._hold_without_sources(
                        declaration, execution, now=now
                    )
                continue
            execution_class = (
                None
                if execution is None
                else execution.execution_class()
            )
            if (
                execution is not None
                and execution_class
                in {
                    EXECUTION_CLASS_TERMINAL_PRE_DISPATCH,
                    EXECUTION_CLASS_VERIFIED_NO_DISPATCH,
                }
                and self._lock_record_matches_execution_authority(
                    declaration, execution, lock_record
                )
            ):
                stale_release_decisions[
                    (lock_record.key, lock_record.generation)
                ] = StaleRecoveryDecision(
                    StaleRecoveryAction.RELEASE,
                    "terminal_pre_dispatch_lock_release",
                )
            elif (
                execution is not None
                and execution_class == EXECUTION_CLASS_TERMINAL_POST_INTENT
                and self._terminal_post_intent_key_releasable(
                    declaration, execution, lock_record.key
                )
                and self._lock_record_matches_execution_authority(
                    declaration, execution, lock_record
                )
            ):
                # HAMCP-263: a terminal owner never renews or reconciles
                # again, so its expired lease protects nothing and blocks
                # unrelated work. Active leases are never listed here, and
                # conflict-hold records are excluded by expired_records().
                stale_release_decisions[
                    (lock_record.key, lock_record.generation)
                ] = StaleRecoveryDecision(
                    StaleRecoveryAction.RELEASE,
                    TERMINAL_POST_INTENT_LOCK_RELEASE,
                )
        # HAMCP-777: all rows of a set-aside step or none, also when a read of
        # one of them failed above: the rest could never be proven again.
        steps = self.locks.set_aside_locks().steps
        if stale_release_decisions and steps:
            stored = [item for item in self.locks.records() if item.task_id in steps]
            kept = {
                item.task_id
                for item in stored
                if (item.key, item.generation) not in stale_release_decisions
            }
            for item in stored:
                if item.task_id in kept:
                    stale_release_decisions.pop((item.key, item.generation), None)
        if stale_release_decisions and not deadline_reached():
            self.locks.recover_expired(
                stale_release_decisions, now=now
            )

        if not self._health_fence_holders:
            # The bound covers one continuous stretch of fenced sweeps.
            self._recovery_cursor_deferrals = 0
        scan_moved = orphaned["next_cursor"] != page["cursor"]
        drain_moved = drained["next_name"] is not None
        if scan_moved or drain_moved:
            # An idle cursor move is navigation only, yet it writes the fenced
            # children namespace and would supersede an in-flight deep-health
            # scan. Defer only that write, and only for a bounded number of
            # consecutive fenced sweeps. Any real recovery write above still
            # moves the fence; re-examining the same page is idempotent.
            # The two scans share one decision and one count: once either has
            # changed something the fence has moved, so both are saved.
            if (
                self._health_fence_holders
                and orphaned["processed"] == 0
                and not drained["changed"]
                and self._recovery_cursor_deferrals
                < RECOVERY_CURSOR_HEALTH_DEFERRAL_LIMIT
            ):
                self._recovery_cursor_deferrals += 1
            else:
                if scan_moved:
                    self.children.advance_recovery_cursor(
                        expected=page["cursor"],
                        next_cursor=orphaned["next_cursor"],
                    )
                if drain_moved:
                    self.children.advance_terminal_obligation_cursor(
                        drained["next_name"]
                    )
                self._recovery_cursor_deferrals = 0
        self._waiters_seen.update(priority_recovery["waiting_child_ids"])
        self._waiters_seen.update(pre_intent["waiting_child_ids"])
        safely_navigated_ids = {
            *settled_ids,
            *priority_recovery["dismissed_child_ids"],
            *pre_intent["dismissed_child_ids"],
            *(
                item["child_id"]
                for item in (
                    ()
                    if checkpoint_current is None
                    else checkpoint_current["candidates"]
                )
            ),
        }
        unsettled_active = bool(
            priority_recovery["retry_child_ids"]
            or pre_intent["retry_child_ids"]
        )
        not_navigated = tuple(
            declaration
            for declaration, _record in active_candidates
            if declaration["child_id"] not in safely_navigated_ids
        )
        # HAMCP-797: a child found waiting, now or in an earlier sweep, is
        # passed only if it still waits. One that this sweep has no time to
        # check holds the cursor, as does any other unsettled child.
        unprocessed_active = (
            unsettled_active
            or any(
                declaration["child_id"] not in self._waiters_seen
                for declaration in not_navigated
            )
            or not await self._all_still_wait(
                not_navigated, now=now, stop=deadline_reached
            )
        )
        if (
            not unprocessed_active
            and active_selection["next_cursor"]
            != active_selection["expected_cursor"]
        ):
            self.children.advance_active_recovery_cursor(
                expected=active_selection["expected_cursor"],
                next_cursor=active_selection["next_cursor"],
            )
            self._waiters_seen.clear()

        processed = (
            priority_recovery["processed"] + pre_intent["processed"]
        )
        active_transitions = (
            priority_recovery["transitions"] + pre_intent["transitions"]
        )
        if not deadline_reached():
            await self._retry_helper_options_flows(deadline_reached)
        self._last_sweep_complete = not deadline_reached()
        if drained["error"] is not None:
            # Reported once every other part of the sweep has had its turn.
            raise drained["error"]
        return {
            "processed": processed,
            "eligible_limit": RECOVERY_BATCH_SIZE,
            "orphaned_children_terminalized": (
                orphaned["terminalized"]
            ),
            "orphaned_children_processed": orphaned["processed"],
            "recovery_transitions": active_transitions + orphaned["processed"],
            "active_recovery_transitions": active_transitions,
            "active_tasks_examined": active_selection["tasks_examined"],
            "active_manifest_reads": active_selection["manifest_reads"],
            "active_declarations_examined": active_selection[
                "declarations_examined"
            ],
            "declarations_examined": orphaned["examined"],
            "manifest_reads": page["manifest_reads"],
        }

    async def supervise(self) -> None:
        self._supervisor_task = asyncio.current_task()
        await self.recover_once("startup")
        while True:
            await asyncio.sleep(RECOVERY_CADENCE_SECONDS)
            await self.recover_once("periodic")
