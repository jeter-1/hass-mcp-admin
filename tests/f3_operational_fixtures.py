"""Deterministic offline fixtures for F3-C2 operational conformance."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "hass_mcp_engineering_beta"))

from ha_mcp_engineering.f3.models import (
    ExecutionIdentity,
    ExecutorTiming,
    LockTiming,
)
from ha_mcp_engineering.f3.executor import SharedOperationExecutor
from ha_mcp_engineering.f3.locks import DurableLockStore
from ha_mcp_engineering.f3.operational_adapter import (
    OperationalAdministrationAdapter,
)
from ha_mcp_engineering.f3.operational_models import (
    CONTROLLED_RELOAD,
    CREATE_FULL_BACKUP,
    RESTART_ADDON,
    RESTART_HOME_ASSISTANT,
    RESTART_SELF_ADDON,
    SET_INPUT_BOOLEAN_STATE,
    START_ADDON,
    STOP_ADDON,
    UPDATE_ADDON,
    SET_ADDON_OPTIONS,
    SUPERVISOR_ADDON_PROVIDER_SLUG,
    SET_INPUT_SELECT_OPTION,
    OperationalAuthoritySnapshot,
    OperationalEvidenceProjection,
    OperationalPreparationRequest,
    OPERATIONAL_EVIDENCE_PROJECTION_MODEL,
    OPERATIONAL_PREPARED_AUTHORITY_MODEL,
    stable_hash,
)
from ha_mcp_engineering.f3.persistence import DurableExecutionRepository
from ha_mcp_engineering.providers.native_operational import (
    NATIVE_OPERATIONS,
    NATIVE_PROVIDER_SLUG,
    NativeBackupInputs,
    native_provider_evidence,
)
from ha_mcp_engineering.providers import addon_options, supervisor_addons
from ha_mcp_engineering.governance.helper_dependency import (
    INPUT_BOOLEAN_DEPENDENCY_MODEL,
)
from ha_mcp_engineering.governance import (
    input_select_option as input_select_contract,
)
from ha_mcp_engineering.governance.input_select_dependency import (
    INPUT_SELECT_DEPENDENCY_MODEL,
)
from ha_mcp_engineering.governance.input_select_option import (
    InputSelectGatewayError,
)
from ha_mcp_engineering.governance.models import (
    ApprovalActionKind,
    ApprovalActionRecord,
    ApprovalPolicyClass,
    ApprovalState,
    ChangeApproval,
    ChangeOperation,
    ChangePlan,
    ChangePolicyDecision,
    ChangeRiskAssessment,
    ChangeRollback,
    ChangeTarget,
    OperationalPlanDetails,
    PhysicalConsequence,
    PlanStatus,
    RecoveryVerification,
    RiskDelta,
    RiskLevel,
)
from ha_mcp_engineering.governance.operational import OperationalGatewayError
from ha_mcp_engineering.governance.policy import POLICY_VERSION
from ha_mcp_engineering.governance.operational_lifecycle import (
    UNBOUND_TARGET_WINDOW_TEXT,
    LifecycleGatewayError,
    _options_state,
    _pre_update_backup_contract,
)
from ha_mcp_engineering.governance.helper_state import (
    HELPER_STATE_PROVIDER_SLUG,
    HelperStateGatewayError,
    helper_state_provider_evidence,
)


NOW = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)
PROVIDER_SLUG = "local_ha_mcp"
SELF_ADDON_SLUG = "abcd1234_engineering_synthetic"
TASK_ID = "task-operational-1"
PUBLIC_TASK_ID = "public-task-operational-1"
PLAN_ID = "plan-operational-1"
PLAN_HASH = "a" * 64
POLICY_HASH = "b" * 64
SUBJECT_HASH = "c" * 64
PROVIDER_IDENTITY_HASH = "d" * 64
INPUT_SELECT_ENTITY = "input_select.synthetic_mode"
INPUT_SELECT_OPTIONS = ["Home", "Away", "Night"]
INPUT_SELECT_CURRENT = "Home"
INPUT_SELECT_REQUESTED = "Away"
HELPER_OPERATIONS = frozenset({SET_INPUT_BOOLEAN_STATE, SET_INPUT_SELECT_OPTION})
# HAMCP-809 (A2 c): native Supervisor start and stop of another add-on.
ADDON_STATE_FIXTURE_ACTIONS = {START_ADDON: "start", STOP_ADDON: "stop"}
SUPERVISOR_OPERATIONS = frozenset(
    {
        RESTART_ADDON,
        RESTART_SELF_ADDON,
        START_ADDON,
        STOP_ADDON,
        UPDATE_ADDON,
        SET_ADDON_OPTIONS,
    }
)
# HAMCP-809 (A2 g, h): one synthetic options read, classified by the shipped
# classifier; the plan binds only digests and the O1 view.
OPTIONS_FIXTURE_SCHEMA = [
    {"name": "verbose", "type": "boolean"},
    {"name": "log_level", "type": "select", "options": ["debug", "info", "warning"]},
]
OPTIONS_FIXTURE_VALUES = {"verbose": False, "log_level": "info"}
ELEVATED_OPERATIONS = frozenset(
    {RESTART_HOME_ASSISTANT, *SUPERVISOR_OPERATIONS}
)


def provider_evidence(operation: str, *, version: str = "8.0.0") -> dict[str, Any]:
    if operation == SET_INPUT_BOOLEAN_STATE:
        return helper_state_provider_evidence()
    if operation == SET_INPUT_SELECT_OPTION:
        return input_select_contract.provider_evidence()
    if operation in NATIVE_OPERATIONS:
        # HAMCP-644: reload, Home Assistant restart and backup are direct.
        return native_provider_evidence(operation)
    if operation == RESTART_SELF_ADDON:
        # HAMCP-809 (D54): the Engineering add-on restarts itself only over
        # Supervisor's caller-relative route.
        return supervisor_addons.provider_evidence("self_restart")
    if operation in ADDON_STATE_FIXTURE_ACTIONS:
        return supervisor_addons.provider_evidence(
            ADDON_STATE_FIXTURE_ACTIONS[operation]
        )
    if operation == UPDATE_ADDON:
        return supervisor_addons.provider_evidence("update")
    if operation == SET_ADDON_OPTIONS:
        return supervisor_addons.provider_evidence("set_addon_options")
    if operation == RESTART_ADDON:
        return supervisor_addons.provider_evidence("restart")
    raise ValueError(f"unknown operation {operation}")


class ProductRuntimeSnapshot:
    """The runtime values the product itself gives a restart plan and its proof.

    A constant in their place hid HAMCP-959, 960 and 961: it said "healthy" and
    "complete" whatever the store and the index did. The parts are real; a test
    passes its own ``service`` (anything with a real plan ``repository``) or its
    own dependency runtime to let the values follow what happens to them.
    """

    def __init__(self, root: Path, *, service=None, dependency=None) -> None:
        from ha_mcp_engineering.audit import AuditLogger
        from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime
        from ha_mcp_engineering.governance.runtime import GovernanceRuntime
        from ha_mcp_engineering.governance.storage import ChangePlanRepository

        if not getattr(service, "store_checked", True):
            # HAMCP-388: these values are of a server whose start check of the
            # stored records has ended. Before that they are "not_checked".
            service.health_summary()
        self.audit = AuditLogger(str(Path(root) / "runtime-audit.jsonl"), "synthetic")
        self.governance = GovernanceRuntime()
        self.governance.service = service or SimpleNamespace(
            repository=ChangePlanRepository(Path(root) / "runtime-plans"),
            store_checked=True,
        )
        if dependency is None:
            dependency = DependencyAnalysisRuntime()
            dependency.configure(None, None, secret="synthetic")
        self.dependency = dependency
        self.core = SimpleNamespace(
            health_snapshot=lambda: {
                "observed_core_version": "2026.12.0",
                "current_generation": 1,
                "identity_agreement": True,
            }
        )

    def __call__(self) -> dict[str, Any]:
        from ha_mcp_engineering.application import operational_runtime_snapshot

        return operational_runtime_snapshot(
            self.audit, self.core, self.governance, self.dependency
        )


class StoreReads:
    """What one step reads of a service's plan and task store, from its counters."""

    def __init__(self, service) -> None:
        self._stores = (service.repository, service.task_repository)

    def _counts(self) -> list[int]:
        plans, tasks = self._stores
        return [
            plans.records_deserialized,
            tasks.records_deserialized,
            plans.full_history_scan_count + tasks.full_history_scan_count,
            plans.index_rebuild_count + tasks.index_rebuild_count,
        ]

    def __enter__(self) -> "StoreReads":
        self._before = self._counts()
        return self

    def __exit__(self, *_error) -> None:
        self.plans, self.tasks, self.scans, self.rebuilds = (
            after - before
            for before, after in zip(self._before, self._counts())
        )

    @property
    def records(self) -> tuple[int, int]:
        return self.plans, self.tasks


@lru_cache(maxsize=1)
def _product_runtime_values() -> dict[str, Any]:
    with TemporaryDirectory() as directory:
        return ProductRuntimeSnapshot(Path(directory))()


def product_runtime_values(**changes: Any) -> dict[str, Any]:
    """The product's values over an empty store and an unbuilt index, once taken."""

    return {**deepcopy(_product_runtime_values()), **changes}


def baseline_for(
    operation: str,
    *,
    target_id: str,
    version: str = "8.0.0",
    target_class: str = "other_addon",
    dependency_automation_ids: tuple[str, ...] = (),
    dependency_risk_model: str | None = None,
    dependency_lock_projection: bool = True,
    conservative_helper_dependency: bool = True,
) -> dict[str, Any]:
    """Build one prepared operational baseline.

    ``dependency_risk_model`` defaults to the current helper dependency risk
    model (HAMCP-285: ``helper-dependency-risk-v14`` for input_boolean).  Passing the superseded ``helper-dependency-risk-v2`` builds a
    compatibility record on purpose, which negative tests use to prove that a
    readable-but-superseded binding carries no execution authority.
    """

    if operation in HELPER_OPERATIONS:
        downstream_profiles = [
            {
                "automation_id": f"automation.{resource_id}",
                "automation_resource_id": resource_id,
                "relationships": ["trigger"],
                "physical_consequence": "none",
                "complete": True,
                "truncated": False,
                "action_domains": ["notify"],
                "services": ["notify.notify"],
                "reason_codes": ["proven_benign_action_family"],
                "effect_projection_model": "automation-action-effect-v2",
                "effect_targets": [],
                "effect_data": [],
                "effect_structure_fingerprint": stable_hash(
                    {"automation": resource_id, "structure": "notify"}
                ),
                "effect_projection_fingerprint": stable_hash(
                    {"automation": resource_id, "effect": "notify"}
                ),
                "effect_projection_clipped": False,
                "profile_fingerprint": stable_hash(
                    {"automation": resource_id, "profile": "benign"}
                ),
            }
            for resource_id in dependency_automation_ids
        ]
        material = {
            "model": (
                dependency_risk_model
                if dependency_risk_model is not None
                else INPUT_SELECT_DEPENDENCY_MODEL
                if operation == SET_INPUT_SELECT_OPTION
                else INPUT_BOOLEAN_DEPENDENCY_MODEL
            ),
            "entity_id": target_id,
            "completeness": "complete",
            "evidence_complete": True,
            "coverage_complete": True,
            "semantic_precision": "exact",
            "execution_contract_complete": True,
            "execution_block_reason_codes": [],
            "consequence_evidence_complete": True,
            "consequence_uncertainty_reason_codes": [],
            "owner_decision_required": False,
            "execution_eligible": True,
            "opaque_obligation_count": 0,
            "coverage_failure_count": 0,
            "coverage_failure_reason_codes": [],
            "obligation_evidence": [],
            "physical_consequence": "none",
            "relevant_downstream_object_ids": [
                f"automation.{resource_id}"
                for resource_id in dependency_automation_ids
            ],
            "downstream_automation_resource_ids": list(
                dependency_automation_ids
            ),
            "consequential_downstream_object_ids": [],
            "downstream_profiles": downstream_profiles,
            "target_relevant_dynamic_reference_count": 0,
            "target_relevant_dynamic_reference_fingerprints": [],
            "unresolved_dynamic_reference_count": 0,
            "truncated": False,
        }
        if dependency_lock_projection:
            material["dependency_lock_projection"] = {
                "exact_helper_dependency": True,
                "conservative_helper_dependency": (
                    conservative_helper_dependency
                ),
                "automation_resource_ids": list(dependency_automation_ids),
                "custom_template_reload": False,
            }
            if material["model"] in {
                INPUT_SELECT_DEPENDENCY_MODEL,
                INPUT_BOOLEAN_DEPENDENCY_MODEL,
            }:
                # HAMCP-274: a v2 projection always states its fence; since
                # HAMCP-285 so does the input_boolean v14 projection.  Legacy
                # input_boolean models must never carry it.
                material["dependency_lock_projection"].update(
                    coarse_automation_fence=False,
                    coarse_automation_fence_reason_codes=[],
                )
        if operation == SET_INPUT_SELECT_OPTION:
            return {
                "entity_id": target_id,
                "state": INPUT_SELECT_CURRENT,
                "options": list(INPUT_SELECT_OPTIONS),
                "last_changed": NOW.isoformat(),
                "dependency_risk": {
                    **material,
                    "evidence_fingerprint": stable_hash(material),
                },
            }
        return {
            "entity_id": target_id,
            "state": "off",
            "last_changed": NOW.isoformat(),
            "dependency_risk": {
                **material,
                "evidence_fingerprint": stable_hash(material),
            },
        }
    if operation == CREATE_FULL_BACKUP:
        return {
            "inventory_readable": True,
            "inventory_count": 1,
            "backup_ids": ["backup-before"],
            "operation_state": "idle",
            "last_action_event": {"state": "completed", "backup_id": "backup-before"},
        }
    if operation == CONTROLLED_RELOAD:
        return {
            "configuration_validation": {
                "status": "valid",
                "checked_at": NOW.isoformat(),
                "evidence": {},
            },
            "service_available": True,
            "service": f"{target_id}.reload",
            "domain_evidence": {
                "domain": target_id,
                "state_inventory_readable": True,
                "matching_entity_count": 2,
            },
        }
    if operation == RESTART_ADDON:
        return {
            "addon": {
                "slug": target_id,
                "name": "Synthetic add-on",
                "version": "1.2.3",
                "state": "started",
            },
            "target_class": target_class,
            "target_identity": {
                "requested_slug": target_id,
                "resolved_slug": target_id,
                "resolved_name": "Synthetic add-on",
                "resolved_version": "1.2.3",
                "resolved_repository": target_id.partition("_")[0],
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": target_class == "engineering_addon",
                "authoritative_upstream_match": False,
                "target_class": target_class,
            },
            "process_instance_id": "process-before",
            "runtime": product_runtime_values(),
        }
    if operation == RESTART_SELF_ADDON:
        return {
            "addon": {
                "slug": target_id,
                "name": "Synthetic Engineering",
                "version": "2.19.0",
                "state": "started",
            },
            "target_class": "engineering_addon",
            "target_identity": {
                "requested_slug": target_id,
                "resolved_slug": target_id,
                "resolved_name": "Synthetic Engineering",
                "resolved_version": "2.19.0",
                "resolved_repository": target_id.partition("_")[0],
                "identity_source": "synthetic_supervisor_self_info",
                "authoritative_self_match": True,
                "authoritative_upstream_match": False,
                "target_class": "engineering_addon",
            },
            "process_instance_id": "process-before",
            "runtime": product_runtime_values(),
        }
    if operation in ADDON_STATE_FIXTURE_ACTIONS:
        return {
            "addon": {
                "slug": target_id,
                "name": "Synthetic add-on",
                "version": "1.2.3",
                "state": "stopped" if operation == START_ADDON else "started",
            },
            "expected_state": (
                "started" if operation == START_ADDON else "stopped"
            ),
            "target_class": "other_addon",
            "target_identity": {
                "requested_slug": target_id,
                "resolved_slug": target_id,
                "resolved_name": "Synthetic add-on",
                "resolved_version": "1.2.3",
                "resolved_repository": target_id.partition("_")[0],
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
            "process_instance_id": "process-before",
        }
    if operation == SET_ADDON_OPTIONS:
        # HAMCP-809 (A2 g, h): the shape _addon_options_planning binds.
        snapshot = SimpleNamespace(
            version="1.2.3",
            options=OPTIONS_FIXTURE_VALUES,
            schema=OPTIONS_FIXTURE_SCHEMA,
        )
        classification = addon_options.classify(
            target_id, "1.2.3", OPTIONS_FIXTURE_VALUES, OPTIONS_FIXTURE_SCHEMA
        )
        return {
            "addon": {
                "slug": target_id,
                "name": "Synthetic add-on",
                "version": "1.2.3",
                "state": "started",
            },
            "options": _options_state(snapshot, classification),
            "target_class": "other_addon",
            "target_identity": {
                "requested_slug": target_id,
                "resolved_slug": target_id,
                "resolved_name": "Synthetic add-on",
                "resolved_version": "1.2.3",
                "resolved_repository": target_id.partition("_")[0],
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
            "process_instance_id": "process-before",
            "options_changes": [
                {"path": ["log_level"], "before": "info", "after": "debug"}
            ],
            "password_check": "no_match_or_not_checked",
            "disclosures": list(addon_options.DISCLOSURES),
        }
    if operation == UPDATE_ADDON:
        # HAMCP-809 (A2 d): the shape _addon_update_planning binds.
        return {
            "addon": {
                "slug": target_id,
                "name": "Synthetic add-on",
                "version": "1.2.3",
                "state": "started",
            },
            "installed_version": "1.2.3",
            "latest_version": "1.3.0",
            "version_relation": "newer_available",
            "latest_version_source": "supervisor_last_store_refresh",
            "store_freshness": "unknown",
            "unbound_target_window": UNBOUND_TARGET_WINDOW_TEXT,
            "pre_update_backup": _pre_update_backup_contract(target_id),
            "target_class": "other_addon",
            "target_identity": {
                "requested_slug": target_id,
                "resolved_slug": target_id,
                "resolved_name": "Synthetic add-on",
                "resolved_version": "1.2.3",
                "resolved_repository": target_id.partition("_")[0],
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
            "process_instance_id": "process-before",
        }
    return {
        "configuration_validation": {
            "status": "valid",
            "checked_at": NOW.isoformat(),
            "evidence": {},
        },
        "home_assistant": {
            "location_name": "Synthetic Home",
            "version": "2026.7.4",
            "connected": True,
        },
        "runtime": product_runtime_values(),
        "process_instance_id": "process-before",
    }


def _policy(operation: str) -> ChangePolicyDecision:
    elevated = operation in ELEVATED_OPERATIONS
    return ChangePolicyDecision(
        policy_version=POLICY_VERSION,
        policy_class=(
            ApprovalPolicyClass.ELEVATED_ADMIN
            if elevated
            else ApprovalPolicyClass.STANDARD_ADMIN
        ),
        risk_delta=(
            RiskDelta.HIGH
            if elevated
            else RiskDelta.LOW
            if operation in HELPER_OPERATIONS
            else RiskDelta.MODERATE
        ),
        physical_consequence=(
            PhysicalConsequence.NONE
            if operation in HELPER_OPERATIONS
            else PhysicalConsequence.INDIRECT
        ),
        reason_codes=(
            "addon_restart_elevated_policy"
            if operation in {RESTART_ADDON, RESTART_SELF_ADDON}
            else "addon_state_elevated_policy"
            if operation in ADDON_STATE_FIXTURE_ACTIONS
            else "addon_update_elevated_policy"
            if operation == UPDATE_ADDON
            else "addon_options_elevated_policy"
            if operation == SET_ADDON_OPTIONS
            else "home_assistant_restart_elevated_policy"
            if operation == RESTART_HOME_ASSISTANT
            else "full_backup_standard_policy"
            if operation == CREATE_FULL_BACKUP
            else "exact_input_boolean_state_standard_policy"
            if operation == SET_INPUT_BOOLEAN_STATE
            else "exact_input_select_option_standard_policy"
            if operation == SET_INPUT_SELECT_OPTION
            else "controlled_reload_standard_policy",
        ),
        required_acknowledgements=(
            (
                ApprovalActionKind.PLAN_APPROVAL,
                ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT,
            )
            if elevated
            else (ApprovalActionKind.PLAN_APPROVAL,)
        ),
        policy_subject_hash=SUBJECT_HASH,
        policy_decision_hash=POLICY_HASH,
    )


def make_plan(
    operation: str,
    *,
    target_id: str | None = None,
    version: str = "8.0.0",
    target_class: str = "other_addon",
    dependency_automation_ids: tuple[str, ...] = (),
    dependency_risk_model: str | None = None,
    dependency_lock_projection: bool = True,
    conservative_helper_dependency: bool = True,
) -> ChangePlan:
    target_id = target_id or {
        CREATE_FULL_BACKUP: "local_full_backup",
        CONTROLLED_RELOAD: "automation",
        RESTART_ADDON: "local_example",
        RESTART_SELF_ADDON: SELF_ADDON_SLUG,
        START_ADDON: "local_example",
        STOP_ADDON: "local_example",
        UPDATE_ADDON: "local_example",
        SET_ADDON_OPTIONS: "local_example",
        RESTART_HOME_ASSISTANT: "core",
        SET_INPUT_BOOLEAN_STATE: "input_boolean.synthetic_exact",
        SET_INPUT_SELECT_OPTION: INPUT_SELECT_ENTITY,
    }[operation]
    target_type = {
        CREATE_FULL_BACKUP: "backup",
        CONTROLLED_RELOAD: "reload_domain",
        RESTART_ADDON: "addon",
        RESTART_SELF_ADDON: "addon",
        START_ADDON: "addon",
        STOP_ADDON: "addon",
        UPDATE_ADDON: "addon",
        SET_ADDON_OPTIONS: "addon",
        RESTART_HOME_ASSISTANT: "home_assistant",
        SET_INPUT_BOOLEAN_STATE: "input_boolean",
        SET_INPUT_SELECT_OPTION: "input_select",
    }[operation]
    baseline = baseline_for(
        operation,
        target_id=target_id,
        version=version,
        target_class=target_class,
        dependency_automation_ids=dependency_automation_ids,
        dependency_risk_model=dependency_risk_model,
        dependency_lock_projection=dependency_lock_projection,
        conservative_helper_dependency=conservative_helper_dependency,
    )
    provider = provider_evidence(operation, version=version)
    elevated = operation in ELEVATED_OPERATIONS
    elevated_record = (
        ApprovalActionRecord(
            kind=ApprovalActionKind.ELEVATED_RISK_ACKNOWLEDGEMENT,
            state=ApprovalState.APPROVED,
            bound_plan_hash=PLAN_HASH,
            policy_decision_hash=POLICY_HASH,
            policy_class="elevated_admin",
            risk_delta="high",
            physical_consequence="indirect",
            approver_principal="synthetic-admin",
        )
        if elevated
        else None
    )
    requested = (
        "Synthetic Backup"
        if operation == CREATE_FULL_BACKUP
        else "on"
        if operation == SET_INPUT_BOOLEAN_STATE
        else INPUT_SELECT_REQUESTED
        if operation == SET_INPUT_SELECT_OPTION
        else target_id
    )
    verification_required = {
        CREATE_FULL_BACKUP: ["new_backup_identifier", "exact_name"],
        CONTROLLED_RELOAD: ["post_reload_configuration_valid"],
        RESTART_ADDON: ["restart_evidence", "running_state"],
        RESTART_SELF_ADDON: [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "running_state",
            "engineering_process_identity_changed",
            "engineering_process_recovery",
        ],
        START_ADDON: [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "expected_state_reached",
        ],
        STOP_ADDON: [
            "exact_slug",
            "exact_name",
            "installed_version_unchanged",
            "expected_state_reached",
        ],
        UPDATE_ADDON: [
            "exact_slug",
            "exact_name",
            "pre_update_backup_verified",
            "installed_version_is_planned_latest",
            "four_version_readback",
        ],
        SET_ADDON_OPTIONS: [
            "exact_slug",
            "supervisor_options_ok",
            "options_readback_equals_sent",
            "installed_version_and_schema_unchanged",
            "withheld_state_unchanged",
        ],
        RESTART_HOME_ASSISTANT: ["outage", "reconnect", "runtime_restored"],
        SET_INPUT_BOOLEAN_STATE: ["exact_entity_id", "exact_desired_state"],
        SET_INPUT_SELECT_OPTION: ["exact_entity_id", "exact_selected_option"],
    }[operation]
    effects = {
        CREATE_FULL_BACKUP: [
            "Create one new local Home Assistant backup archive.",
            "Exclude the recorder database under the reviewed upstream contract.",
        ],
        CONTROLLED_RELOAD: [f"Reload the exact {target_id} configuration domain."],
        RESTART_ADDON: [f"Restart the exact installed add-on {target_id}."],
        RESTART_SELF_ADDON: [f"Restart the Engineering add-on {target_id}."],
        START_ADDON: [f"Start exactly the installed add-on {target_id}."],
        STOP_ADDON: [f"Stop exactly the installed add-on {target_id}."],
        UPDATE_ADDON: [
            f"Back up the installed add-on {target_id}, then update it once."
        ],
        SET_ADDON_OPTIONS: [
            f"Set add-on options: write the planned shown option values of exactly the installed add-on {target_id}."
        ],
        RESTART_HOME_ASSISTANT: ["Restart Home Assistant Core once."],
        SET_INPUT_BOOLEAN_STATE: ["Set the exact input_boolean state to on."],
        SET_INPUT_SELECT_OPTION: ["Select the exact input_select option Away."],
    }[operation]
    limitations = [
        "Rollback is unavailable.",
        "A lost provider response can require readback-only reconciliation or manual review.",
    ]
    if operation == CREATE_FULL_BACKUP:
        limitations.extend(
            [
                "Recorder database content is excluded by the reviewed provider.",
                "Archive-content integrity is not independently validated.",
            ]
        )
    operational = OperationalPlanDetails(
        schema_version=1,
        family="operational_administration",
        operation=operation,
        requested_name=requested,
        provider=provider["provider"],
        provider_capability_evidence=provider,
        expected_effects=effects,
        preconditions=["Exact provider admission and external approval remain valid."],
        verification_contract={
            "version": 1,
            "operation": operation,
            "required": verification_required,
            "no_blind_redispatch": True,
        },
        baseline=baseline,
        dispatch={"attempt_count": 0, "dispatched": False},
        verification=RecoveryVerification(),
        limitations=limitations,
        rollback_available=False,
    )
    policy = _policy(operation)
    approval = ChangeApproval(
        state=ApprovalState.APPROVED,
        channel="external_admin",
        approver_principal="synthetic-admin",
        principal_separation_enforced=True,
        approved_at=NOW.isoformat(),
        bound_plan_hash=PLAN_HASH,
        approval_expires_at=(NOW + timedelta(hours=1)).isoformat(),
        policy_decision_hash=POLICY_HASH,
        policy_class=policy.policy_class.value,
        bundle_state="complete",
        same_principal_confirmed=True,
        elevated_risk_acknowledgement=elevated_record,
    )
    return ChangePlan(
        plan_id=PLAN_ID,
        plan_version=1,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        expires_at=(NOW + timedelta(hours=1)).isoformat(),
        status=PlanStatus.APPROVED,
        title=f"Synthetic {operation}",
        description="Synthetic deterministic operational plan.",
        requested_by="synthetic-requester",
        target=ChangeTarget(target_type, target_id),
        operation=ChangeOperation(operation),
        proposed_config={},
        current_config=None,
        normalized_proposed_config={},
        normalized_current_config=None,
        current_state_fingerprint=stable_hash(baseline),
        proposed_config_hash=stable_hash(
            {
                "operation": operation,
                **(
                    {"entity_id": target_id, "desired_state": requested}
                    if operation == SET_INPUT_BOOLEAN_STATE
                    else {"entity_id": target_id, "option": requested}
                    if operation == SET_INPUT_SELECT_OPTION
                    else {"target_type": target_type, "target_id": target_id}
                ),
            }
        ),
        risk=ChangeRiskAssessment(
            level=(
                RiskLevel.HIGH
                if elevated
                else RiskLevel.LOW
                if operation in HELPER_OPERATIONS
                else RiskLevel.MEDIUM
            ),
            reasons=["Synthetic exact baseline risk."],
            warnings=["A dispatched operation is never blindly repeated."],
        ),
        policy_decision=policy,
        normalization_version=1,
        warnings=["A dispatched operation is never blindly repeated."],
        validation_results={"valid": True, "planning_write_performed": False},
        dry_run_results={"provider_dispatch_occurred": False},
        approval=approval,
        rollback=ChangeRollback(available=False, status="unavailable"),
        contract_version=3,
        plan_family="operational_administration",
        operational=operational,
        execution_outcome="not_applied",
    )


class SyntheticF3EvidenceSource:
    """Test projection of the canonical F3 child record.

    The adapter receives only ``read``.  ``record_observation`` represents the
    future coordinator writing the authoritative child evidence namespace and
    is never called by shipped C2 code.
    """

    def __init__(self, root: Path, trace: list[str]) -> None:
        self.root = root
        self.trace = trace
        self.operation_evidence: dict[str, Any] = {}
        self.corrupt = False
        self.read_count = 0

    def record_observation(self, **values: Any) -> None:
        self.operation_evidence.update(deepcopy(values))

    def read(self, operation) -> OperationalEvidenceProjection:
        self.trace.append("evidence_read")
        self.read_count += 1
        if self.corrupt:
            raise ValueError("synthetic authoritative evidence corrupt")
        record = DurableExecutionRepository(self.root).get(
            operation.child_execution_id
        )
        intent = record.dispatch_intent if record is not None else None
        values = self.operation_evidence
        return OperationalEvidenceProjection(
            source_model=OPERATIONAL_EVIDENCE_PROJECTION_MODEL,
            public_task_id=operation.public_task_id,
            child_execution_id=operation.child_execution_id,
            plan_id=operation.plan_id,
            dispatch_intent_recorded=intent is not None,
            dispatch_count=(record.dispatch_count if record is not None else 0),
            intent_committed_at=(
                values.get("intent_committed_at")
                if "intent_committed_at" in values
                else intent.get("committed_at")
                if isinstance(intent, dict)
                else None
            ),
            evidence_deadline=(
                values.get("evidence_deadline")
                if "evidence_deadline" in values
                else intent.get("evidence_deadline")
                if isinstance(intent, dict)
                else None
            ),
            provider_response_received=(
                record.provider_response_received if record is not None else False
            ),
            provider_send_at=values.get("provider_send_at"),
            provider_operation_id=values.get("provider_operation_id"),
            provider_backup_id=values.get("provider_backup_id"),
            outage_observed=values.get("outage_observed") is True,
            reconnect_observed=values.get("reconnect_observed") is True,
            provider_readmission_observed=(
                values.get("provider_readmission_observed") is True
            ),
            observation_attempt_count=(
                record.observation_attempts if record is not None else 0
            ),
            verification_attempt_count=(
                record.verification_attempts if record is not None else 0
            ),
            restart_backoff_attempt_count=int(
                values.get("restart_backoff_attempt_count", 0)
            ),
            next_eligible_observation_at=values.get(
                "next_eligible_observation_at"
            ),
            manual_review_reason_code=(
                record.evidence.get("manual_review_reason_code")
                if record is not None
                else None
            ),
            selective_hold_keys=tuple(values.get("selective_hold_keys", ())),
            jsonl_authoritative=False,
        )


class SyntheticApprovalAuthority:
    """Idempotent caller-owned authorization callback fixture."""

    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.callback_count = 0
        self.consumption_count = 0
        self.fail = False

    async def consume(self) -> None:
        self.trace.append("approval")
        self.callback_count += 1
        if self.fail:
            raise RuntimeError("synthetic approval consumption failed")
        if self.consumption_count == 0:
            self.consumption_count = 1


class FakeBackupGateway:
    def __init__(
        self,
        evidence: dict[str, Any],
        baseline: dict[str, Any],
        *,
        trace: list[str],
    ) -> None:
        self.evidence = deepcopy(evidence)
        self.baseline = deepcopy(baseline)
        self.behavior = "success"
        self.provider_dispatches = 0
        self.simulated_effects = 0
        self.inventory_reads = 0
        self.new_backup = False
        self.trace = trace
        self.input_reads = 0
        self.send_inputs: list[Any] = []

    async def planning_evidence(self):
        self.inventory_reads += 1
        if self.behavior == "provider_unavailable":
            raise OperationalGatewayError("provider_unavailable")
        return {"provider": deepcopy(self.evidence), "baseline": deepcopy(self.baseline)}

    async def read_backup_inputs(self):
        # HAMCP-713: the agent and password reads, before before_dispatch.
        self.input_reads += 1
        return NativeBackupInputs(agent_id="hassio.local", password="synthetic-key")

    async def create_full_backup(self, name, *, before_dispatch, inputs=None):
        self.send_inputs.append(inputs)
        await before_dispatch()
        self.trace.append("provider")
        self.provider_dispatches += 1
        if self.provider_dispatches > 1:
            raise AssertionError("backup dispatched more than once")
        if self.behavior == "confirmed_rejection":
            raise OperationalGatewayError("operation_rejected", dispatched=True)
        if self.behavior == "response_lost_before_effect":
            raise OperationalGatewayError("indeterminate_dispatch", dispatched=True)
        self.new_backup = True
        self.simulated_effects += 1
        if self.behavior == "response_lost_after_effect":
            raise OperationalGatewayError("indeterminate_dispatch", dispatched=True)
        return SimpleNamespace(
            backup_id="backup-after",
            operation_id="operation-backup-1",
            name=name,
            date=NOW.isoformat(),
            size_bytes=4096,
        )

    async def verify_full_backup(self, **kwargs):
        self.inventory_reads += 1
        if self.behavior == "inventory_unreadable":
            raise OperationalGatewayError("verification_failed", dispatched=True)
        if self.behavior == "metadata_mismatch":
            return {
                "status": "failed",
                "mismatch_fields": ["backup_size"],
                "evidence": {"matching_backup_count": 1},
            }
        if not self.new_backup:
            return {
                "status": "pending",
                "mismatch_fields": ["backup_missing"],
                "evidence": {"matching_backup_count": 0},
            }
        return {
            "status": "verified",
            "mismatch_fields": [],
            "evidence": {
                "backup_id": "backup-after",
                "new_relative_to_baseline": True,
                "archive_integrity_validated": False,
            },
        }


class FakeLifecycleGateway:
    def __init__(
        self,
        operation: str,
        evidence: dict[str, Any],
        baseline: dict[str, Any],
        *,
        authoritative_evidence: SyntheticF3EvidenceSource,
        trace: list[str],
    ) -> None:
        self.operation = operation
        self.evidence = deepcopy(evidence)
        self.baseline = deepcopy(baseline)
        self.behavior = "success"
        self.provider_dispatches = 0
        self.simulated_effects = 0
        self.observations = 0
        self.outage_observed = False
        self.authoritative_evidence = authoritative_evidence
        self.trace = trace

    async def planning_evidence(self, operation: str, target: str, **_kwargs):
        if self.behavior == "provider_unavailable":
            raise LifecycleGatewayError("provider_unavailable")
        return {"provider": deepcopy(self.evidence), "baseline": deepcopy(self.baseline)}

    async def _dispatch(self, *, before_dispatch):
        await before_dispatch()
        self.trace.append("provider")
        self.provider_dispatches += 1
        if self.provider_dispatches > 1:
            raise AssertionError("lifecycle operation dispatched more than once")
        if self.behavior == "confirmed_rejection":
            raise LifecycleGatewayError("operation_rejected", dispatched=True)
        if self.behavior == "response_lost_before_effect":
            raise LifecycleGatewayError("indeterminate_dispatch", dispatched=True)
        self.simulated_effects += 1
        if self.behavior == "response_lost_after_effect":
            raise LifecycleGatewayError("indeterminate_dispatch", dispatched=True)
        return SimpleNamespace(
            provider_response_received=True,
            response={"success": True},
        )

    async def dispatch_reload(self, target, *, before_dispatch):
        return await self._dispatch(before_dispatch=before_dispatch)

    async def dispatch_addon_restart(self, slug, *, before_dispatch, **_kwargs):
        return await self._dispatch(before_dispatch=before_dispatch)

    async def dispatch_home_assistant_restart(self, *, before_dispatch):
        return await self._dispatch(before_dispatch=before_dispatch)

    async def dispatch_addon_state(self, slug, *, action, before_dispatch, **_kwargs):
        return await self._dispatch(before_dispatch=before_dispatch)

    async def dispatch_addon_options(
        self, slug, *, baseline, before_dispatch, provider
    ):
        # The options gateway reports Supervisor's answer as an outcome
        # instead of raising after the send (A1 O4 step 6).
        if self.behavior == "refused_before_send":
            raise LifecycleGatewayError("stale_baseline")
        try:
            result = await self._dispatch(before_dispatch=before_dispatch)
        except LifecycleGatewayError as exc:
            outcome = (
                "definitive"
                if exc.category == "operation_rejected"
                else "ambiguous"
            )
            response = {"code": exc.category}
        else:
            outcome, response = "ok", dict(result.response)
        return SimpleNamespace(
            outcome=outcome,
            response=response,
            binding={"process_instance_id": baseline.get("process_instance_id")},
        )

    async def verify_addon_options(self, slug, *, baseline, outcome, binding):
        self.observations += 1
        if self.behavior == "observation_unavailable":
            raise LifecycleGatewayError("provider_unavailable")
        if outcome == "ok" and self.simulated_effects:
            return {
                "status": "verified",
                "mismatch_fields": [],
                "evidence": {
                    "outcome_class": "applied",
                    "redispatch_performed": False,
                    "rollback_descriptor": {
                        "kind": "addon_options_rollback",
                        "slug": slug,
                        "changes": [{"path": ["log_level"], "value": "info"}],
                        "bound": {"installed_version": "1.2.3"},
                    },
                },
            }
        mismatch = {
            "ok": "options_readback_mismatch",
            "definitive": "supervisor_refused",
        }.get(outcome, "dispatch_outcome_unknown")
        return {
            "status": "failed",
            "mismatch_fields": [mismatch],
            "evidence": {
                "outcome_class": (
                    "not_applied" if outcome == "definitive" else "unknown_state"
                ),
                "redispatch_performed": False,
            },
        }

    async def verify_addon_state(
        self, slug, *, action, baseline, provider_response_received, provider_evidence
    ):
        self.observations += 1
        if self.behavior == "identity_drift":
            return {
                "status": "failed",
                "mismatch_fields": ["addon_identity"],
                "evidence": {"redispatch_performed": False},
            }
        reached = bool(self.simulated_effects)
        return {
            "status": "verified" if reached else "pending",
            "mismatch_fields": [] if reached else ["expected_state"],
            "evidence": {
                "expected_state": baseline.get("expected_state"),
                "redispatch_performed": False,
            },
        }

    async def verify_reload(self, target):
        self.observations += 1
        if self.behavior == "post_config_invalid":
            return {
                "status": "failed",
                "mismatch_fields": ["configuration_validation"],
                "evidence": {"redispatch_performed": False},
            }
        return {
            "status": "verified",
            "mismatch_fields": [],
            "evidence": {
                "configuration_validation": {"status": "valid"},
                "service_available": True,
                "redispatch_performed": False,
            },
        }

    async def verify_addon_restart(self, slug, *, baseline, provider_response_received, provider_evidence):
        self.observations += 1
        if self.behavior == "identity_drift":
            return {
                "status": "failed",
                "mismatch_fields": ["addon_identity"],
                "evidence": {"redispatch_performed": False},
            }
        target_class = baseline.get("target_class")
        proof = (
            "process_identity"
            if target_class == "engineering_addon" and self.simulated_effects
            else "provider_acknowledgement"
            if provider_response_received and self.simulated_effects
            else None
        )
        return {
            "status": "verified" if proof else "pending",
            "mismatch_fields": [] if proof else ["restart_evidence"],
            "evidence": {
                "restart_proof": proof,
                "running": True,
                "redispatch_performed": False,
            },
        }

    async def verify_home_assistant_restart(
        self,
        *,
        baseline,
        restart_dispatch_confirmed,
        authoritative_outage_observed,
        outage_observation_window_open,
        outage_observation_deadline,
        restart_window_start=None,
    ):
        self.observations += 1
        if self.behavior == "identity_drift":
            return {
                "status": "pending",
                "mismatch_fields": ["home_assistant_identity"],
                "evidence": {"redispatch_performed": False},
            }
        if not authoritative_outage_observed:
            self.outage_observed = True
            self.authoritative_evidence.record_observation(
                outage_observed=True,
                restart_backoff_attempt_count=1,
            )
            return {
                "status": "pending",
                "mismatch_fields": ["home_assistant_recovery"],
                "evidence": {
                    "outage_observed": True,
                    "outage_observed_at": (NOW + timedelta(seconds=1)).isoformat(),
                    "expected_disruption_observed": True,
                    "redispatch_performed": False,
                },
            }
        verified = restart_dispatch_confirmed and self.simulated_effects == 1
        if verified:
            self.authoritative_evidence.record_observation(
                outage_observed=True,
                reconnect_observed=True,
                provider_readmission_observed=True,
                restart_backoff_attempt_count=2,
            )
        return {
            "status": "verified" if verified else "pending",
            "mismatch_fields": [] if verified else ["restart_evidence"],
            "evidence": {
                "outage_observed": True,
                "home_assistant_reconnected": True,
                "reconnected_at": (NOW + timedelta(seconds=5)).isoformat(),
                "runtime_checks": product_runtime_values(),
                "redispatch_performed": False,
            },
        }


class FakeHelperStateGateway:
    def __init__(self, baseline: dict[str, Any], *, trace: list[str]) -> None:
        self.baseline = deepcopy(baseline)
        self.trace = trace
        self.provider_dispatches = 0

    async def planning_evidence(self, entity_id: str):
        if entity_id != self.baseline["entity_id"]:
            raise HelperStateGatewayError("entity_not_found")
        return {
            "provider": helper_state_provider_evidence(),
            "baseline": deepcopy(self.baseline),
        }

    async def set_state(self, entity_id, desired_state, *, before_dispatch):
        await before_dispatch()
        self.trace.append("provider")
        self.provider_dispatches += 1
        self.baseline["entity_id"] = entity_id
        self.baseline["state"] = desired_state
        self.baseline["last_changed"] = (
            NOW + timedelta(seconds=1)
        ).isoformat()
        return SimpleNamespace(provider_response_received=True)

    async def read_state(self, entity_id: str):
        if entity_id != self.baseline["entity_id"]:
            raise HelperStateGatewayError("entity_not_found")
        return deepcopy(self.baseline)


class FakeInputSelectGateway:
    """Authority-enforcing fake: only the closed vocabulary is accepted.

    ``select_option`` builds the reviewed payload (rejecting any other
    shape), awaits ``before_dispatch`` before the send, and records the
    exact payload; an option the entity does not offer is a provider error
    after the send, exactly as Core raises it.
    """

    def __init__(self, baseline: dict[str, Any], *, trace: list[str]) -> None:
        self.baseline = deepcopy(baseline)
        self.trace = trace
        self.provider_dispatches = 0
        self.sent_payloads: list[dict[str, Any]] = []
        self.state_reads = 0
        # Optional hook mutating ``baseline`` on a read, keyed by read index.
        self.on_read: dict[int, Any] = {}

    def _read(self, entity_id: str) -> dict[str, Any]:
        input_select_contract.validate_entity_id(entity_id)
        self.state_reads += 1
        hook = self.on_read.get(self.state_reads)
        if hook is not None:
            hook(self.baseline)
        if entity_id != self.baseline["entity_id"]:
            raise InputSelectGatewayError("entity_not_found")
        return deepcopy(self.baseline)

    async def planning_evidence(self, entity_id: str):
        return {
            "provider": input_select_contract.provider_evidence(),
            "baseline": self._read(entity_id),
        }

    async def select_option(self, entity_id, option, *, before_dispatch):
        payload = input_select_contract.select_option_payload(entity_id, option)
        try:
            await before_dispatch()
        except Exception as exc:
            raise InputSelectGatewayError(
                "before_dispatch_failed", call_not_sent=True
            ) from exc
        self.trace.append("provider")
        self.provider_dispatches += 1
        self.sent_payloads.append(payload)
        if option not in self.baseline["options"]:
            raise InputSelectGatewayError("provider_rejected", dispatched=True)
        self.baseline["state"] = option
        self.baseline["last_changed"] = (NOW + timedelta(seconds=1)).isoformat()
        return input_select_contract.InputSelectDispatchResult(
            provider_response_received=True
        )

    async def read_state(self, entity_id: str):
        return self._read(entity_id)


@dataclass
class FixtureContext:
    plan: ChangePlan
    backup: FakeBackupGateway
    lifecycle: FakeLifecycleGateway
    evidence: SyntheticF3EvidenceSource
    approval: SyntheticApprovalAuthority
    adapter: OperationalAdministrationAdapter
    authority: OperationalAuthoritySnapshot
    trace: list[str]
    input_select: FakeInputSelectGateway | None = None


def make_context(
    root: Path,
    operation: str,
    *,
    target_id: str | None = None,
    version: str = "8.0.0",
    target_class: str = "other_addon",
    dependency_automation_ids: tuple[str, ...] = (),
    dependency_drift_on_fenced_read: bool = False,
    dependency_risk_model: str | None = None,
    dependency_lock_projection: bool = True,
    conservative_helper_dependency: bool = True,
) -> FixtureContext:
    """Build one deterministic operational fixture context.

    ``dependency_drift_on_fenced_read`` makes the fenced post-lock read
    observe different dependency evidence from the planned binding, which is
    what a configuration change committed between planning and the lock looks
    like to the final preflight.
    """

    plan = make_plan(
        operation,
        target_id=target_id,
        version=version,
        target_class=target_class,
        dependency_automation_ids=dependency_automation_ids,
        dependency_risk_model=dependency_risk_model,
        dependency_lock_projection=dependency_lock_projection,
        conservative_helper_dependency=conservative_helper_dependency,
    )
    trace: list[str] = []
    backup = FakeBackupGateway(
        provider_evidence(CREATE_FULL_BACKUP, version=version),
        baseline_for(CREATE_FULL_BACKUP, target_id="local_full_backup", version=version),
        trace=trace,
    )
    evidence = SyntheticF3EvidenceSource(root, trace)
    lifecycle = FakeLifecycleGateway(
        operation,
        provider_evidence(operation if operation != CREATE_FULL_BACKUP else CONTROLLED_RELOAD, version=version),
        deepcopy(plan.operational.baseline),
        authoritative_evidence=evidence,
        trace=trace,
    )
    helper = FakeHelperStateGateway(
        {
            key: value
            for key, value in baseline_for(
                SET_INPUT_BOOLEAN_STATE,
                target_id="input_boolean.synthetic_exact",
                version=version,
            ).items()
            if key != "dependency_risk"
        },
        trace=trace,
    )

    input_select = FakeInputSelectGateway(
        {
            key: value
            for key, value in baseline_for(
                SET_INPUT_SELECT_OPTION,
                target_id=INPUT_SELECT_ENTITY,
                version=version,
            ).items()
            if key != "dependency_risk"
        },
        trace=trace,
    )

    async def input_select_dependency_risk_reader(
        entity_id: str, *, refresh: bool = True, fenced: bool = False
    ):
        if entity_id != INPUT_SELECT_ENTITY or refresh is not True:
            raise AssertionError("synthetic input_select dependency read changed")
        trace.append(
            "input_select_dependency_fenced_read"
            if fenced
            else "input_select_dependency_read"
        )
        observed_automations = dependency_automation_ids
        if fenced and dependency_drift_on_fenced_read:
            observed_automations = dependency_automation_ids + (
                "drifted_automation",
            )
        return {
            "binding": deepcopy(
                baseline_for(
                    SET_INPUT_SELECT_OPTION,
                    target_id=entity_id,
                    version=version,
                    dependency_automation_ids=observed_automations,
                    conservative_helper_dependency=(
                        conservative_helper_dependency
                    ),
                )["dependency_risk"]
            ),
            "provenance": {
                "provider": "dependency_index",
                "completeness": "complete",
                "generation": 1,
                "fingerprint": "9" * 64,
                "freshness": "current",
                "fallback": "none",
                "fallback_occurred": False,
            },
        }

    async def helper_dependency_risk_reader(
        entity_id: str, *, refresh: bool = True, fenced: bool = False
    ):
        if entity_id != "input_boolean.synthetic_exact" or refresh is not True:
            raise AssertionError("synthetic helper dependency read changed")
        # B39-136-R2: the post-lock preflight read must be fenced so a scan
        # that began before the lock cannot satisfy it.
        trace.append(
            "helper_dependency_fenced_read"
            if fenced
            else "helper_dependency_read"
        )
        observed_automations = dependency_automation_ids
        if fenced and dependency_drift_on_fenced_read:
            observed_automations = dependency_automation_ids + (
                "drifted_automation",
            )
        return {
            "binding": deepcopy(
                baseline_for(
                    SET_INPUT_BOOLEAN_STATE,
                    target_id=entity_id,
                    version=version,
                    dependency_automation_ids=observed_automations,
                    conservative_helper_dependency=(
                        conservative_helper_dependency
                    ),
                )["dependency_risk"]
            ),
            "provenance": {
                "provider": "dependency_index",
                "completeness": "complete",
                "generation": 1,
                "fingerprint": "9" * 64,
                "freshness": "current",
                "fallback": "none",
                "fallback_occurred": False,
            },
        }
    approval = SyntheticApprovalAuthority(trace)
    approval_hash = stable_hash(
        {
            "authority_version": plan.approval.authority_version,
            "channel": plan.approval.channel,
            "approver_principal": plan.approval.approver_principal,
            "principal_separation_enforced": (
                plan.approval.principal_separation_enforced
            ),
            "bound_plan_hash": plan.approval.bound_plan_hash,
            "approval_kind": plan.approval.approval_kind,
            "approval_expires_at": plan.approval.approval_expires_at,
            "policy_decision_hash": plan.approval.policy_decision_hash,
            "policy_class": plan.approval.policy_class,
            "bundle_state": plan.approval.bundle_state,
            "same_principal_confirmed": plan.approval.same_principal_confirmed,
            "elevated": (
                {
                    "action_kind": (
                        plan.approval.elevated_risk_acknowledgement.kind.value
                    ),
                    "state": (
                        plan.approval.elevated_risk_acknowledgement.state.value
                    ),
                    "principal": (
                        plan.approval.elevated_risk_acknowledgement.approver_principal
                    ),
                    "bound_plan_hash": (
                        plan.approval.elevated_risk_acknowledgement.bound_plan_hash
                    ),
                    "policy_decision_hash": (
                        plan.approval.elevated_risk_acknowledgement.policy_decision_hash
                    ),
                }
                if plan.approval.elevated_risk_acknowledgement is not None
                else None
            ),
        }
    )
    authority = OperationalAuthoritySnapshot(
        plan_id=plan.plan_id,
        plan_hash=PLAN_HASH,
        public_task_id=PUBLIC_TASK_ID,
        child_execution_id=TASK_ID,
        active_child_execution_id=TASK_ID,
        operation=operation,
        target_type=plan.target_type,
        target_id=plan.target_id,
        prepared_authority_model=OPERATIONAL_PREPARED_AUTHORITY_MODEL,
        prepared_operation_hash="0" * 64,
        policy_decision_hash=POLICY_HASH,
        approval_bundle_hash=approval_hash,
        authorization_evidence_status="valid",
        elevated_acknowledgement_bound=operation in ELEVATED_OPERATIONS,
        governance_storage_status="healthy",
        audit_storage_status="healthy",
        execution_task_storage_status="healthy",
        f3_execution_storage_status="healthy",
        f3_lock_storage_status="healthy",
    )
    adapter = OperationalAdministrationAdapter(
        backup_gateway=backup,
        lifecycle_gateway=lifecycle,
        helper_state_gateway=helper,
        helper_dependency_risk_reader=helper_dependency_risk_reader,
        input_select_gateway=input_select,
        input_select_dependency_risk_reader=input_select_dependency_risk_reader,
        evidence_reader=evidence,
        authority_reader=lambda _prepared: authority,
        now=lambda: NOW,
    )
    context = FixtureContext(
        plan,
        backup,
        lifecycle,
        evidence,
        approval,
        adapter,
        authority,
        trace,
        input_select,
    )
    adapter.authority_reader = lambda _prepared: context.authority
    return context


async def prepare_context(context: FixtureContext):
    operation = getattr(context.plan.operation, "value", context.plan.operation)
    direct_helper = operation in HELPER_OPERATIONS
    native = operation in NATIVE_OPERATIONS
    prepared = await context.adapter.prepare(
        OperationalPreparationRequest(
            plan=context.plan,
            expected_plan_hash=PLAN_HASH,
            public_task_id=PUBLIC_TASK_ID,
            child_execution_id=TASK_ID,
            authoritative_provider_slug=(
                HELPER_STATE_PROVIDER_SLUG
                if direct_helper
                else NATIVE_PROVIDER_SLUG
                if native
                else SUPERVISOR_ADDON_PROVIDER_SLUG
                if operation in SUPERVISOR_OPERATIONS
                else PROVIDER_SLUG
            ),
            provider_identity_evidence_hash=(
                stable_hash(input_select_contract.provider_evidence())
                if operation == SET_INPUT_SELECT_OPTION
                else stable_hash(helper_state_provider_evidence())
                if direct_helper
                else stable_hash(native_provider_evidence(operation))
                if native
                else stable_hash(provider_evidence(operation))
                if operation in SUPERVISOR_OPERATIONS
                else PROVIDER_IDENTITY_HASH
            ),
        )
    )
    context.authority = replace(
        context.authority,
        prepared_authority_model=OPERATIONAL_PREPARED_AUTHORITY_MODEL,
        prepared_operation_hash=prepared.prepared_operation_hash,
    )
    return prepared


def make_executor(
    root: Path,
    *,
    prepared,
    now=lambda: NOW,
    execution_fault_hook=None,
    executor_fault_hook=None,
    lock_fault_hook=None,
) -> SharedOperationExecutor:
    return SharedOperationExecutor(
        lock_store=DurableLockStore(root, fault_hook=lock_fault_hook),
        execution_repository=DurableExecutionRepository(
            root, fault_hook=execution_fault_hook
        ),
        lock_timing=LockTiming(
            lease_seconds=60,
            renewal_interval_seconds=10,
            wait_timeout_seconds=0,
        ),
        executor_timing=ExecutorTiming(
            post_dispatch_evidence_seconds=(
                prepared.evidence_deadline_seconds
            ),
            claim_lease_seconds=60,
            max_observation_attempts=3,
            max_verification_attempts=3,
        ),
        now=now,
        fault_hook=executor_fault_hook,
    )


class SendsAndDrops(list):
    """The order of the answered sends and of the index drops (HAMCP-962)."""

    def __init__(self, case: Any) -> None:
        from ha_mcp_engineering.dependency.runtime import DependencyAnalysisRuntime

        super().__init__()
        self.case = case
        self._patch(
            DependencyAnalysisRuntime,
            "invalidate",
            lambda _runtime, *_args, **_kwargs: self.append("drop"),
        )

    def _patch(self, owner: Any, name: str, value: Any) -> None:
        patcher = patch.object(owner, name, value)
        patcher.start()
        self.case.addCleanup(patcher.stop)

    def watch(self, owner: Any, name: str, sends: Any = lambda *_args: True) -> None:
        """Note each call of ``owner.name`` that sends, once it has ended."""

        real = getattr(owner, name)

        async def watched(*args: Any, **kwargs: Any) -> Any:
            try:
                return await real(*args, **kwargs)
            finally:
                if sends(*args):
                    self.append("send")

        self._patch(owner, name, watched)

    def assert_each_send_dropped(self, sends: int) -> None:
        """One drop right after each send; a later one of the plan is allowed."""

        self.case.assertEqual(sends, self.count("send"), self)
        for position, step in enumerate(self):
            if step == "send":
                self.case.assertEqual("drop", (self + ["end"])[position + 1], self)
        self.case.assertEqual("send", (self + ["end"])[0], self)


def execution_identity(*, owner_id: str = "owner-1") -> ExecutionIdentity:
    return ExecutionIdentity(
        task_id=TASK_ID,
        plan_id=PLAN_ID,
        attempt_id="attempt-1",
        request_id="request-1",
        owner_id=owner_id,
    )
