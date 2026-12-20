"""Operation-specific behavior behind the shared F3 operational adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from ha_mcp_engineering.f3.contracts import F3_ADAPTER_CONTRACT_MODEL

from ..governance.operational import (
    BackupAdministrationGateway,
    OperationalGatewayError,
)
from ..governance.operational_lifecycle import (
    LifecycleGatewayError,
    OperationalLifecycleGateway,
    options_state_matches,
)
from ..governance.helper_state import (
    HelperStateGateway,
    HelperStateGatewayError,
)
from ..governance.input_select_dependency import (
    read_input_select_dependency_risk,
)
from ..governance.input_select_option import (
    InputSelectGateway,
    InputSelectGatewayError,
)
from ..f3_configuration.adapter import (
    PREDISPATCH_AUTHORITY_UNAVAILABLE,
    PREDISPATCH_READ_WINDOW,
    PredispatchAuthorityRefused,
)
from ..providers.native_operational import NATIVE_PROVIDER
from .operational_models import (
    CAPABILITY_IDENTITIES,
    CONTROLLED_RELOAD,
    CREATE_FULL_BACKUP,
    EVIDENCE_DEADLINE_CLASSES,
    PROVIDER_CONTRACT_MODELS,
    PROVIDER_IDENTITIES,
    PROVIDER_OPERATIONS,
    RESTART_ADDON,
    RESTART_HOME_ASSISTANT,
    RESTART_SELF_ADDON,
    SET_INPUT_BOOLEAN_STATE,
    SET_INPUT_SELECT_OPTION,
    START_ADDON,
    STOP_ADDON,
    UPDATE_ADDON,
    SET_ADDON_OPTIONS,
    ADDON_STATE_OPERATIONS,
    SUPERVISOR_ADDON_PROVIDER,
    TARGET_CLASSES,
    VERIFICATION_MODELS,
    OperationalCapabilityDescriptor,
    OperationalEvidenceProjection,
    PreparedOperationalOperation,
    canonical_json,
    stable_hash,
)
from .operational_observability import OperationalMetrics


@dataclass(frozen=True)
class StrategyDispatch:
    response_received: bool
    response_evidence_hash: str | None
    provider_operation_id: str | None = None
    provider_backup_id: str | None = None
    confirmed_failure: bool = False
    diagnostic_code: str = "provider_response_received"
    # HAMCP-181 b5 (helper state only): the gateway declared that its
    # dispatch callback raised before the command was sent.
    call_not_sent: bool = False
    # HAMCP-145: a final pre-intent read refused; nothing was recorded or
    # sent.  Only the input_select strategy sets this.
    predispatch_refusal: tuple[str, ...] = ()


@dataclass(frozen=True)
class StrategyObservation:
    status: str
    mismatch_fields: tuple[str, ...]
    evidence_hash: str
    diagnostic_codes: tuple[str, ...]
    provider_reachable: bool | None
    target_reachable: bool | None


COMMON_PROVIDER_FIELDS = (
    "provider",
    "server_name",
    "server_version",
    "protocol_version",
    "compatibility_entry_id",
    "normalized_catalog_fingerprint",
    "aggregate_fingerprint_model",
    "runtime_contract_fingerprint_model",
    "argument_constraints",
)
BACKUP_PROVIDER_FIELDS = COMMON_PROVIDER_FIELDS + (
    "tool_contract_fingerprint",
)
LIFECYCLE_PROVIDER_FIELDS = COMMON_PROVIDER_FIELDS + (
    "lifecycle_addon_response_contract_model",
    "lifecycle_addon_response_envelope_variant",
    "tool_contract_fingerprints",
)
# HAMCP-809: the code-owned Supervisor add-on provider contract.
SUPERVISOR_ADDON_PROVIDER_FIELDS = (
    "provider",
    "provider_contract_model",
    "provider_operation",
    "argument_constraints",
    "transport",
    "fallback",
    "fallback_occurred",
)
# Supervisor answered a lifecycle POST with a refusal: nothing ran.
SUPERVISOR_ADDON_CONFIRMED_REFUSALS = frozenset(
    {
        "addon_not_found",
        "capability_unavailable",
        "operation_rejected",
        "permission_failure",
    }
)
HELPER_STATE_PROVIDER_FIELDS = (
    "provider",
    "provider_contract_model",
    "provider_operation",
    "transport",
    "readback_transport",
    "argument_constraints",
    "fallback",
    "fallback_occurred",
)


def _provider_matches(
    planned: dict[str, Any], fresh: dict[str, Any], fields: tuple[str, ...]
) -> bool:
    return all(planned.get(field) == fresh.get(field) for field in fields)


def _operational_provider_matches(
    prepared: Any, fresh: dict[str, Any], legacy_fields: tuple[str, ...]
) -> bool:
    """Compare the planned provider with the fresh one under its own fields.

    A plan bound to the code-owned native provider compares the complete
    native evidence.  A plan persisted by an earlier build carries the ha-mcp
    evidence; the fresh evidence is native, so it cannot match and that plan
    fails closed (re-plan) instead of dispatching under another identity.
    """

    fields = (
        HELPER_STATE_PROVIDER_FIELDS
        if prepared.provider_id == NATIVE_PROVIDER
        else legacy_fields
    )
    return _provider_matches(prepared.provider_evidence, fresh, fields)


def _bounded_result(result: Any) -> tuple[str, tuple[str, ...], str]:
    if not isinstance(result, dict):
        return "failed", ("invalid_verification_result",), stable_hash(
            {"status": "invalid"}
        )
    status = result.get("status")
    if status not in {"verified", "pending", "failed"}:
        status = "failed"
    mismatch = tuple(
        str(value)[:96]
        for value in (result.get("mismatch_fields") or ())[:16]
        if isinstance(value, str)
    )
    projection = {
        "status": status,
        "mismatch_fields": list(mismatch),
        "evidence": result.get("evidence") if isinstance(result.get("evidence"), dict) else {},
    }
    try:
        evidence_hash = stable_hash(projection)
    except (TypeError, ValueError, OverflowError):
        return "failed", ("invalid_verification_evidence",), stable_hash(
            {"status": "invalid_evidence"}
        )
    return status, mismatch, evidence_hash


def _capability(
    operation: str,
    *,
    argument_surface: tuple[str, ...],
    limitations: tuple[str, ...],
) -> OperationalCapabilityDescriptor:
    value = OperationalCapabilityDescriptor(
        adapter_id="operational_administration",
        contract_model=F3_ADAPTER_CONTRACT_MODEL,
        operation_family="operational_administration",
        supported_operations=(operation,),
        rollback_supported=False,
        readback_recovery_supported=True,
        exact_provider_contract_required=True,
        capability_id=CAPABILITY_IDENTITIES[operation],
        target_class=TARGET_CLASSES[operation],
        provider=PROVIDER_IDENTITIES[operation],
        provider_contract_model=PROVIDER_CONTRACT_MODELS[operation],
        provider_operation=PROVIDER_OPERATIONS[operation],
        argument_surface=argument_surface,
        verification_contract_model=VERIFICATION_MODELS[operation],
        recovery_supported=True,
        evidence_deadline_class=EVIDENCE_DEADLINE_CLASSES[operation],
        manual_review_hold_model="f3-operational-target-hold-v1",
        limitations=limitations,
    )
    value.validate()
    return value


class OperationalStrategy:
    operation: str
    capability: OperationalCapabilityDescriptor

    def __init__(
        self,
        *,
        metrics: OperationalMetrics,
    ) -> None:
        self.metrics = metrics

    async def preflight_evidence(
        self, prepared: PreparedOperationalOperation
    ) -> tuple[bool, str, tuple[str, ...], dict[str, Any] | None]:
        raise NotImplementedError

    async def dispatch(
        self,
        prepared: PreparedOperationalOperation,
        *,
        before_dispatch: Callable[[], Awaitable[None]],
    ) -> StrategyDispatch:
        raise NotImplementedError

    async def observe(
        self,
        prepared: PreparedOperationalOperation,
        *,
        provider_response_received: bool,
        recovering: bool,
        evidence: OperationalEvidenceProjection,
    ) -> StrategyObservation:
        raise NotImplementedError


class FullBackupOperationStrategy(OperationalStrategy):
    operation = CREATE_FULL_BACKUP
    capability = _capability(
        CREATE_FULL_BACKUP,
        argument_surface=("scope=snapshot", "action=create", "name=exact_planned"),
        limitations=(
            "recorder_database_excluded",
            "archive_integrity_not_independently_validated",
            "restore_delete_download_retention_unavailable",
        ),
    )

    def __init__(
        self,
        gateway: BackupAdministrationGateway,
        *,
        metrics: OperationalMetrics,
    ) -> None:
        super().__init__(metrics=metrics)
        self.gateway = gateway

    async def preflight_evidence(self, prepared):
        self.metrics.increment(self.operation, "inventory_reads")
        try:
            fresh = await self.gateway.planning_evidence()
        except OperationalGatewayError as exc:
            return False, exc.category, ("provider_admission",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _operational_provider_matches(
            prepared, provider, BACKUP_PROVIDER_FIELDS
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("backup_inventory",), fresh
        planned = prepared.baseline
        if (
            baseline.get("inventory_readable") is not True
            or not isinstance(baseline.get("backup_ids"), list)
            or baseline.get("backup_ids") != planned.get("backup_ids")
            or baseline.get("operation_state") != "idle"
        ):
            return False, "stale_baseline", ("backup_inventory",), fresh
        return True, "eligible", (), fresh

    async def _read_backup_inputs(self):
        # HAMCP-713: the agent and password reads run before the dispatch
        # authority is consumed, so on a bound Core runtime they need the
        # pre-dispatch read window, as the input_select drift read does.  A
        # refused or lost window sends nothing.
        window = PREDISPATCH_READ_WINDOW.get()
        if window is None:
            return await self.gateway.read_backup_inputs()
        try:
            async with window():
                return await self.gateway.read_backup_inputs()
        except PredispatchAuthorityRefused:
            raise OperationalGatewayError(
                PREDISPATCH_AUTHORITY_UNAVAILABLE
            ) from None

    async def dispatch(self, prepared, *, before_dispatch):
        # Not dispatched on failure: the executor records it pre-dispatch.
        inputs = await self._read_backup_inputs()
        try:
            result = await self.gateway.create_full_backup(
                prepared.requested_name,
                before_dispatch=before_dispatch,
                inputs=inputs,
            )
        except OperationalGatewayError as exc:
            if not exc.dispatched:
                raise
            # operation_rejected is the native provider's explicit Core
            # rejection (response received); the legacy names stay for the
            # ha-mcp-shaped gateway.
            confirmed = exc.category in {
                "permission_failure",
                "operation_rejected",
                "backup_rejected",
                "backup_failed",
            }
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash(
                    {"category": exc.category, "confirmed": confirmed}
                ),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        response_hash = stable_hash(
            {
                "backup_id": result.backup_id,
                "operation_id": result.operation_id,
                "name": result.name,
                "date": result.date,
                "size_bytes": result.size_bytes,
            }
        )
        return StrategyDispatch(
            response_received=True,
            response_evidence_hash=response_hash,
            provider_operation_id=result.operation_id,
            provider_backup_id=result.backup_id,
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del provider_response_received, recovering
        started_at = evidence.intent_committed_at
        if not isinstance(started_at, str):
            return StrategyObservation(
                status="manual_review",
                mismatch_fields=("dispatch_timestamp",),
                evidence_hash=stable_hash({"reason": "dispatch_timestamp_missing"}),
                diagnostic_codes=("dispatch_timestamp_missing",),
                provider_reachable=None,
                target_reachable=None,
            )
        self.metrics.increment(self.operation, "inventory_reads")
        try:
            result = await self.gateway.verify_full_backup(
                requested_name=prepared.requested_name,
                baseline_ids=list(prepared.baseline.get("backup_ids") or ()),
                apply_started_at=started_at,
                backup_id=(
                    evidence.provider_backup_id
                    if isinstance(evidence.provider_backup_id, str)
                    else None
                ),
                operation_id=(
                    evidence.provider_operation_id
                    if isinstance(evidence.provider_operation_id, str)
                    else None
                ),
            )
        except OperationalGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("backup_inventory",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("backup_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        status, mismatch, evidence_hash = _bounded_result(result)
        if status == "verified":
            self.metrics.increment(self.operation, "new_backup_detections")
        elif status == "pending":
            self.metrics.increment(self.operation, "ambiguous_backup_outcomes")
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"backup_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


class ControlledReloadOperationStrategy(OperationalStrategy):
    operation = CONTROLLED_RELOAD
    capability = _capability(
        CONTROLLED_RELOAD,
        argument_surface=("target=exact_allowlisted_domain",),
        limitations=("direct_reload_effect_signal_unavailable",),
    )

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway

    async def preflight_evidence(self, prepared):
        self.metrics.increment(self.operation, "configuration_checks")
        self.metrics.increment(self.operation, "service_checks")
        self.metrics.increment(self.operation, "domain_inventory_reads")
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation, prepared.target.target_id
            )
        except LifecycleGatewayError as exc:
            return False, exc.category, ("provider_or_home_assistant",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _operational_provider_matches(
            prepared, provider, LIFECYCLE_PROVIDER_FIELDS
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("reload_baseline",), fresh
        if baseline.get("configuration_validation", {}).get("status") != "valid":
            return False, "configuration_invalid", ("configuration_validation",), fresh
        if baseline.get("service_available") is not True:
            return False, "service_unavailable", ("reload_service",), fresh
        domain = baseline.get("domain_evidence")
        if not isinstance(domain, dict) or domain.get("state_inventory_readable") is not True:
            return False, "invalid_provider_response", ("domain_inventory",), fresh
        planned = prepared.baseline
        if (
            baseline.get("service") != planned.get("service")
            or domain != planned.get("domain_evidence")
        ):
            return False, "stale_baseline", ("reload_domain",), fresh
        return True, "eligible", (), fresh

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self.gateway.dispatch_reload(
                prepared.target.target_id, before_dispatch=before_dispatch
            )
        except LifecycleGatewayError as exc:
            if not exc.dispatched:
                raise
            confirmed = exc.category in {"operation_rejected", "operation_failed"}
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash({"category": exc.category}),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(result.response),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del recovering, evidence
        self.metrics.increment(self.operation, "configuration_checks")
        self.metrics.increment(self.operation, "service_checks")
        self.metrics.increment(self.operation, "domain_inventory_reads")
        try:
            result = await self.gateway.verify_reload(prepared.target.target_id)
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("reload_readback",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("reload_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        status, mismatch, evidence_hash = _bounded_result(result)
        result_evidence = result.get("evidence") if isinstance(result, dict) else None
        independent_effect = bool(
            isinstance(result_evidence, dict)
            and result_evidence.get("reload_effect_observed") is True
        )
        if status == "verified" and not (
            provider_response_received or independent_effect
        ):
            status = "pending"
            mismatch = ("reload_effect_evidence",)
            evidence_hash = stable_hash(
                {
                    "status": "pending",
                    "provider_response_received": False,
                    "reload_effect_observed": False,
                }
            )
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"reload_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


class AddonRestartOperationStrategy(OperationalStrategy):
    operation = RESTART_ADDON
    capability = _capability(
        RESTART_ADDON,
        argument_surface=("slug=exact_planned", "action=restart"),
        limitations=("restart_signal_depends_on_target_class",),
    )

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway

    async def preflight_evidence(self, prepared):
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation,
                prepared.target.target_id,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            return False, exc.category, ("addon_identity",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        native = prepared.provider_id == SUPERVISOR_ADDON_PROVIDER
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            SUPERVISOR_ADDON_PROVIDER_FIELDS
            if native
            else LIFECYCLE_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("addon_baseline",), fresh
        addon = baseline.get("addon")
        target = baseline.get("target_identity")
        planned = prepared.baseline
        if not isinstance(addon, dict) or not isinstance(target, dict):
            return False, "invalid_provider_response", ("addon_identity",), fresh
        if addon.get("state") not in {"started", "running"}:
            return False, "target_state_invalid", ("addon_running_state",), fresh
        if any(
            addon.get(field) != planned.get("addon", {}).get(field)
            for field in ("slug", "name", "version")
        ) or any(
            target.get(field) != planned.get("target_identity", {}).get(field)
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
        ):
            return False, "stale_baseline", ("addon_identity",), fresh
        if planned.get("upstream_addon_identity") != baseline.get("upstream_addon_identity"):
            return False, "stale_baseline", ("upstream_addon_identity",), fresh
        self.metrics.increment(self.operation, "identity_bindings")
        if not native:
            model = provider.get("lifecycle_addon_response_contract_model")
            self.metrics.increment(
                self.operation,
                (
                    "structured_response_models"
                    if model == "ha-mcp-lifecycle-addon-structured-content-v1"
                    else "legacy_response_models"
                ),
            )
        return True, "eligible", (), fresh

    def _dispatch_call(self):
        return self.gateway.dispatch_addon_restart

    def _verify_call(self):
        return self.gateway.verify_addon_restart

    def _dispatch_bindings(self, prepared):
        del prepared
        return {}

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self._dispatch_call()(
                prepared.target.target_id,
                before_dispatch=before_dispatch,
                provider=prepared.provider_id,
                **self._dispatch_bindings(prepared),
            )
        except LifecycleGatewayError as exc:
            if not exc.dispatched:
                raise
            confirmed = exc.category in {"operation_rejected", "operation_failed"} or (
                prepared.provider_id == SUPERVISOR_ADDON_PROVIDER
                and exc.category in SUPERVISOR_ADDON_CONFIRMED_REFUSALS
            )
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash({"category": exc.category}),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(result.response),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del recovering, evidence
        try:
            result = await self._verify_call()(
                prepared.target.target_id,
                baseline=prepared.baseline,
                provider_response_received=provider_response_received,
                provider_evidence=prepared.provider_evidence,
            )
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("addon_readback",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("addon_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        status, mismatch, evidence_hash = _bounded_result(result)
        evidence = result.get("evidence") if isinstance(result, dict) else {}
        if isinstance(evidence, dict):
            if evidence.get("restart_proof") in {"process_identity", "provider_acknowledgement"}:
                self.metrics.increment(self.operation, "reconnect_observations")
            if evidence.get("restart_proof") == "upstream_readmission":
                self.metrics.increment(self.operation, "readmission_observations")
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"addon_restart_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


SELF_ADDON_RUNTIME_FIELDS = (
    "server_version",
    "build_sha",
    "registered_tool_count",
    "engineering_tool_count",
    "delegated_tool_count",
)


class SelfAddonRestartOperationStrategy(AddonRestartOperationStrategy):
    """The Engineering add-on restarting itself (HAMCP-809, D54).

    Preflight is the add-on restart's exact identity check plus the planned
    process and runtime snapshot; dispatch sends only
    ``POST /addons/self/restart``; read-back settles the plan from a changed
    process with its runtime restored, never by sending again.
    """

    operation = RESTART_SELF_ADDON
    capability = _capability(
        RESTART_SELF_ADDON,
        argument_surface=("slug=bound_self", "action=self_restart"),
        limitations=("restart_proven_by_new_process_identity",),
    )

    async def preflight_evidence(self, prepared):
        eligible, reason, fields, fresh = await super().preflight_evidence(
            prepared
        )
        if not eligible:
            return eligible, reason, fields, fresh
        # A1-01 (D54): the restart was approved for this process running
        # this server; either changed is stale before any dispatch step.
        planned = prepared.baseline
        baseline = fresh.get("baseline")
        if (
            not isinstance(planned.get("process_instance_id"), str)
            or planned.get("process_instance_id")
            != baseline.get("process_instance_id")
        ):
            return False, "stale_baseline", ("process_instance",), fresh
        planned_runtime = planned.get("runtime")
        fresh_runtime = baseline.get("runtime")
        if (
            not isinstance(planned_runtime, dict)
            or not isinstance(fresh_runtime, dict)
            or any(
                planned_runtime.get(field) != fresh_runtime.get(field)
                for field in SELF_ADDON_RUNTIME_FIELDS
            )
        ):
            return False, "stale_baseline", ("engineering_runtime",), fresh
        return eligible, reason, fields, fresh

    def _dispatch_call(self):
        return self.gateway.dispatch_self_addon_restart

    def _dispatch_bindings(self, prepared):
        # A2-R1-02: only the planned process may send the restart.
        return {
            "planned_process_instance_id": prepared.baseline.get(
                "process_instance_id"
            )
        }

    def _verify_call(self):
        return self.gateway.verify_self_addon_restart


class AddonStateOperationStrategy(OperationalStrategy):
    """Start or stop another add-on over the Supervisor client (HAMCP-809).

    Preflight binds the exact identity, the planned state and the state the
    plan expects; any change is stale. Dispatch sends one start or stop;
    read-back settles from the reached state, never by sending again.
    """

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway

    @property
    def action(self) -> str:
        return ADDON_STATE_OPERATIONS[self.operation]

    async def preflight_evidence(self, prepared):
        if prepared.provider_id != SUPERVISOR_ADDON_PROVIDER:
            return False, "exact_contract_mismatch", ("provider_contract",), None
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation,
                prepared.target.target_id,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            return False, exc.category, ("addon_identity",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            SUPERVISOR_ADDON_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("addon_baseline",), fresh
        addon = baseline.get("addon")
        target = baseline.get("target_identity")
        planned = prepared.baseline
        planned_addon = planned.get("addon")
        planned_target = planned.get("target_identity")
        if not isinstance(addon, dict) or not isinstance(target, dict):
            return False, "invalid_provider_response", ("addon_identity",), fresh
        if not isinstance(planned_addon, dict) or not isinstance(
            planned_target, dict
        ):
            return False, "stale_baseline", ("addon_identity",), fresh
        if any(
            addon.get(field) != planned_addon.get(field)
            for field in ("slug", "name", "version")
        ) or any(
            target.get(field) != planned_target.get(field)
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
        ) or baseline.get("target_class") != "other_addon":
            return False, "stale_baseline", ("addon_identity",), fresh
        self.metrics.increment(self.operation, "identity_bindings")
        self.metrics.increment(self.operation, "state_reads")
        if (
            planned.get("expected_state") is None
            or baseline.get("expected_state") != planned.get("expected_state")
            or addon.get("state") != planned_addon.get("state")
        ):
            return False, "stale_baseline", ("addon_state",), fresh
        return True, "eligible", (), fresh

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self.gateway.dispatch_addon_state(
                prepared.target.target_id,
                action=self.action,
                before_dispatch=before_dispatch,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            if not exc.dispatched:
                raise
            confirmed = exc.category in SUPERVISOR_ADDON_CONFIRMED_REFUSALS
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash({"category": exc.category}),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(result.response),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del recovering, evidence
        try:
            result = await self.gateway.verify_addon_state(
                prepared.target.target_id,
                action=self.action,
                baseline=prepared.baseline,
                provider_response_received=provider_response_received,
                provider_evidence=prepared.provider_evidence,
            )
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("addon_readback",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("addon_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        self.metrics.increment(self.operation, "state_reads")
        status, mismatch, evidence_hash = _bounded_result(result)
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"addon_{self.action}_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


class AddonStartOperationStrategy(AddonStateOperationStrategy):
    operation = START_ADDON
    capability = _capability(
        START_ADDON,
        argument_surface=("slug=exact_planned", "action=start"),
        limitations=("started_state_is_the_only_effect_evidence",),
    )


class AddonStopOperationStrategy(AddonStateOperationStrategy):
    operation = STOP_ADDON
    capability = _capability(
        STOP_ADDON,
        argument_surface=("slug=exact_planned", "action=stop"),
        limitations=("stopped_state_is_the_only_effect_evidence",),
    )


class AddonUpdateOperationStrategy(OperationalStrategy):
    """Update another add-on to the planned version (HAMCP-809, A2 d).

    Preflight binds the exact identity and the planned installed, latest
    and relation; any change is stale. Dispatch is one boundary: the add-on's
    own backup, then at most one update POST. An apply that stopped before
    the POST is a confirmed failure. Read-back compares four versions and
    never sends again; rollback is manual.
    """

    operation = UPDATE_ADDON
    capability = _capability(
        UPDATE_ADDON,
        argument_surface=("slug=exact_planned", "action=update"),
        limitations=(
            "target_version_is_supervisor_last_store_refresh",
            "pre_update_backup_and_update_are_one_dispatch",
            "rollback_is_manual",
        ),
    )

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway

    async def preflight_evidence(self, prepared):
        if prepared.provider_id != SUPERVISOR_ADDON_PROVIDER:
            return False, "exact_contract_mismatch", ("provider_contract",), None
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation,
                prepared.target.target_id,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            return False, exc.category, ("addon_identity",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            SUPERVISOR_ADDON_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("addon_baseline",), fresh
        addon = baseline.get("addon")
        target = baseline.get("target_identity")
        planned = prepared.baseline
        planned_addon = planned.get("addon")
        planned_target = planned.get("target_identity")
        if not isinstance(addon, dict) or not isinstance(target, dict):
            return False, "invalid_provider_response", ("addon_identity",), fresh
        if not isinstance(planned_addon, dict) or not isinstance(
            planned_target, dict
        ):
            return False, "stale_baseline", ("addon_identity",), fresh
        if any(
            addon.get(field) != planned_addon.get(field)
            for field in ("slug", "name", "version")
        ) or any(
            target.get(field) != planned_target.get(field)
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
        ) or baseline.get("target_class") != "other_addon":
            return False, "stale_baseline", ("addon_identity",), fresh
        self.metrics.increment(self.operation, "identity_bindings")
        self.metrics.increment(self.operation, "version_reads")
        if any(
            planned.get(field) is None
            or baseline.get(field) != planned.get(field)
            for field in (
                "installed_version",
                "latest_version",
                "version_relation",
            )
        ):
            return False, "stale_baseline", ("addon_versions",), fresh
        return True, "eligible", (), fresh

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self.gateway.dispatch_addon_update(
                prepared.target.target_id,
                baseline=prepared.baseline,
                before_dispatch=before_dispatch,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            if not exc.dispatched:
                raise
            confirmed = exc.category in SUPERVISOR_ADDON_CONFIRMED_REFUSALS
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash({"category": exc.category}),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        backup = result.backup if isinstance(result.backup, dict) else {}
        operation_id = backup.get("operation_id")
        backup_id = backup.get("backup_id")
        if isinstance(backup_id, str):
            self.metrics.increment(self.operation, "pre_update_backups")
        identities = {
            "provider_operation_id": (
                operation_id if isinstance(operation_id, str) else None
            ),
            "provider_backup_id": (
                backup_id if isinstance(backup_id, str) else None
            ),
        }
        if not result.update_sent:
            # Stopped before the update POST: the add-on was not updated.
            return StrategyDispatch(
                response_received=True,
                response_evidence_hash=stable_hash(
                    {"outcome": result.outcome, "backup": backup}
                ),
                confirmed_failure=True,
                diagnostic_code=f"addon_update_{result.outcome}",
                **identities,
            )
        if result.outcome != "update_accepted":
            confirmed = bool(
                result.provider_response_received
                and result.outcome in SUPERVISOR_ADDON_CONFIRMED_REFUSALS
            )
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash(
                    {"outcome": result.outcome, "response": result.response}
                ),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
                **identities,
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(result.response),
            **identities,
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del recovering
        # A confirmed not-sent apply never reaches observation; a recovered
        # apply whose answer was lost may have sent, so it is read back.
        backup_id = getattr(evidence, "provider_backup_id", None)
        try:
            result = await self.gateway.verify_addon_update(
                prepared.target.target_id,
                baseline=prepared.baseline,
                provider_response_received=provider_response_received,
                backup_id=backup_id if isinstance(backup_id, str) else None,
                update_sent=True,
            )
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("addon_readback",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("addon_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        self.metrics.increment(self.operation, "version_reads")
        status, mismatch, evidence_hash = _bounded_result(result)
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"addon_update_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


#: Bounded per-process memory of options dispatches awaiting read-back and of
#: prepared rollback descriptors. Both hold only per-process digests, which a
#: restart invalidates anyway (A1 O7), so neither is persisted.
MAX_OPTIONS_PROCESS_ENTRIES = 64


class AddonOptionsOperationStrategy(OperationalStrategy):
    """Set another add-on's shown options (HAMCP-809, A2 h; A1 O4, O6, O8).

    Preflight re-reads exactly the state the plan bound; any change, or a
    restart of this process, is stale. Dispatch is one boundary: a fresh
    read, a second read just before the send, then at most one options POST
    of the fresh options with only the planned values changed. Read-back
    never sends again. The add-on is not restarted. A rollback descriptor
    from a verified ok write is kept in this process only, for a separately
    approved reverse plan.
    """

    operation = SET_ADDON_OPTIONS
    capability = _capability(
        SET_ADDON_OPTIONS,
        argument_surface=(
            "slug=exact_planned",
            "action=set_addon_options",
            "changes=plan_bound",
        ),
        limitations=(
            "body_is_fresh_options_with_planned_values",
            "external_write_race_disclosed",
            "addon_not_restarted",
            "rollback_is_a_separate_plan",
        ),
    )

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway
        self._dispatched: dict[str, tuple[str, dict[str, Any]]] = {}
        self._rollback: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _remember(store: dict[str, Any], key: str, value: Any) -> None:
        store.pop(key, None)
        store[key] = value
        while len(store) > MAX_OPTIONS_PROCESS_ENTRIES:
            store.pop(next(iter(store)))

    def rollback_descriptor(self, plan_id: str) -> dict[str, Any] | None:
        """The descriptor a verified read-back prepared, in this process."""

        descriptor = self._rollback.get(plan_id)
        return None if descriptor is None else dict(descriptor)

    async def preflight_evidence(self, prepared):
        if prepared.provider_id != SUPERVISOR_ADDON_PROVIDER:
            return False, "exact_contract_mismatch", ("provider_contract",), None
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation,
                prepared.target.target_id,
                provider=prepared.provider_id,
            )
        except LifecycleGatewayError as exc:
            return False, exc.category, ("addon_options",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            SUPERVISOR_ADDON_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("addon_options",), fresh
        addon = baseline.get("addon")
        target = baseline.get("target_identity")
        planned = prepared.baseline
        planned_addon = planned.get("addon")
        planned_target = planned.get("target_identity")
        if not isinstance(addon, dict) or not isinstance(target, dict):
            return False, "invalid_provider_response", ("addon_identity",), fresh
        if not isinstance(planned_addon, dict) or not isinstance(
            planned_target, dict
        ):
            return False, "stale_baseline", ("addon_identity",), fresh
        if any(
            addon.get(field) != planned_addon.get(field)
            for field in ("slug", "name", "version")
        ) or any(
            target.get(field) != planned_target.get(field)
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
        ) or baseline.get("target_class") != "other_addon":
            return False, "stale_baseline", ("addon_identity",), fresh
        self.metrics.increment(self.operation, "identity_bindings")
        self.metrics.increment(self.operation, "options_reads")
        if (
            baseline.get("process_instance_id")
            != planned.get("process_instance_id")
            or not options_state_matches(
                planned.get("options"), baseline.get("options")
            )
        ):
            return False, "stale_baseline", ("addon_options",), fresh
        return True, "eligible", (), fresh

    async def dispatch(self, prepared, *, before_dispatch):
        # A refusal before the send raises with nothing sent; the gateway
        # raises only before the POST, so a raise is never ambiguous.
        result = await self.gateway.dispatch_addon_options(
            prepared.target.target_id,
            baseline=prepared.baseline,
            before_dispatch=before_dispatch,
            provider=prepared.provider_id,
        )
        outcome = result.outcome if result.outcome in {
            "ok", "definitive", "ambiguous"
        } else "ambiguous"
        binding = result.binding if isinstance(result.binding, dict) else {}
        self._remember(
            self._dispatched,
            prepared.child_execution_id,
            (outcome, dict(binding)),
        )
        if outcome == "ambiguous":
            return StrategyDispatch(
                response_received=False,
                response_evidence_hash=stable_hash({"outcome": outcome}),
                diagnostic_code="provider_response_lost",
            )
        # ok and Supervisor's own refusal are both read back (O6): only the
        # read-back says not_applied, applied or readback_mismatch.
        return StrategyDispatch(
            response_received=True,
            response_evidence_hash=stable_hash(
                {"outcome": outcome, "response": result.response}
            ),
            diagnostic_code=(
                "provider_response_received"
                if outcome == "ok"
                else "provider_rejection_confirmed"
            ),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del provider_response_received, recovering, evidence
        # After a restart nothing was remembered: the read-back reports
        # unknown_state, as the per-process digests require (O7).
        outcome, binding = self._dispatched.get(
            prepared.child_execution_id, ("ambiguous", None)
        )
        try:
            result = await self.gateway.verify_addon_options(
                prepared.target.target_id,
                baseline=prepared.baseline,
                outcome=outcome,
                binding=binding,
            )
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("addon_readback",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("addon_observation_unavailable",),
                provider_reachable=False,
                target_reachable=None,
            )
        self.metrics.increment(self.operation, "options_reads")
        status, mismatch, evidence_hash = _bounded_result(result)
        if status != "pending":
            self._dispatched.pop(prepared.child_execution_id, None)
            descriptor = (
                result.get("evidence", {}).get("rollback_descriptor")
                if isinstance(result, dict)
                and isinstance(result.get("evidence"), dict)
                else None
            )
            if outcome == "ok" and isinstance(descriptor, dict):
                self._remember(self._rollback, prepared.plan_id, descriptor)
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"addon_options_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


class HomeAssistantRestartOperationStrategy(OperationalStrategy):
    operation = RESTART_HOME_ASSISTANT
    capability = _capability(
        RESTART_HOME_ASSISTANT,
        argument_surface=("confirm=true",),
        limitations=("outage_evidence_is_time_bounded",),
    )

    def __init__(self, gateway: OperationalLifecycleGateway, *, metrics):
        super().__init__(metrics=metrics)
        self.gateway = gateway

    async def preflight_evidence(self, prepared):
        self.metrics.increment(self.operation, "cheap_eligibility_checks")
        try:
            fresh = await self.gateway.planning_evidence(
                self.operation, prepared.target.target_id
            )
        except LifecycleGatewayError as exc:
            self.metrics.increment(self.operation, "expensive_probes_avoided")
            return False, exc.category, ("home_assistant_identity",), None
        provider = fresh.get("provider")
        baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _operational_provider_matches(
            prepared, provider, LIFECYCLE_PROVIDER_FIELDS
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(baseline, dict):
            return False, "invalid_provider_response", ("restart_baseline",), fresh
        if baseline.get("configuration_validation", {}).get("status") != "valid":
            return False, "configuration_invalid", ("configuration_validation",), fresh
        runtime = baseline.get("runtime")
        planned_runtime = prepared.baseline.get("runtime")
        identity = baseline.get("home_assistant")
        planned_identity = prepared.baseline.get("home_assistant")
        if not isinstance(runtime, dict) or not isinstance(identity, dict):
            return False, "invalid_provider_response", ("runtime_identity",), fresh
        if any(
            identity.get(field) != planned_identity.get(field)
            for field in ("location_name", "version")
        ) or any(
            runtime.get(field) != planned_runtime.get(field)
            for field in (
                "server_version",
                "build_sha",
                "engineering_tool_count",
            )
        ):
            # A native restart is a Core call.  No ha-mcp version, protocol,
            # catalog or admission state is read or compared here, and the
            # registered and delegated tool counts derive from the upstream
            # catalog, so they are not compared either (R3); only
            # ``restart_addon`` keeps that exact gate.
            return False, "stale_baseline", ("runtime_identity",), fresh
        if (
            runtime.get("governance_storage_status") != "healthy"
            or runtime.get("audit_storage_status") != "healthy"
            or runtime.get("audit_write_failures") != 0
            or runtime.get("fallback_count") not in {0, None}
        ):
            return False, "storage_unhealthy", ("runtime_storage",), fresh
        return True, "eligible", (), fresh

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self.gateway.dispatch_home_assistant_restart(
                before_dispatch=before_dispatch
            )
        except LifecycleGatewayError as exc:
            if not exc.dispatched:
                raise
            confirmed = exc.category in {"operation_rejected", "operation_failed"}
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash({"category": exc.category}),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(result.response),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del recovering
        outage = evidence.outage_observed
        self.metrics.increment(self.operation, "expensive_probes")
        # HAMCP-644 / D24: Core 2026.12 never answers a restart call (its
        # stop handler runs inside the call), so a response is not required.
        # A durable dispatch intent only proves the send was authorized, not
        # that it happened (a connection failure after the intent leaves the
        # intent in place).  The send is confirmed by the exact send time the
        # runtime recorded at the send boundary, and the restart itself is
        # proven by the observed outage plus Core's own "started" logbook
        # entry strictly after that send time and before the deadline.
        send_at = evidence.provider_send_at
        send_confirmed = provider_response_received or send_at is not None
        try:
            result = await self.gateway.verify_home_assistant_restart(
                baseline=prepared.baseline,
                restart_dispatch_confirmed=send_confirmed,
                authoritative_outage_observed=outage,
                outage_observation_window_open=not outage,
                outage_observation_deadline=evidence.evidence_deadline,
                restart_window_start=send_at,
            )
        except LifecycleGatewayError as exc:
            return StrategyObservation(
                status="pending",
                mismatch_fields=("home_assistant_recovery",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=("home_assistant_observation_unavailable",),
                provider_reachable=False,
                target_reachable=False,
            )
        status, mismatch, evidence_hash = _bounded_result(result)
        if status == "verified" and not (
            evidence.outage_observed and evidence.reconnect_observed
        ):
            status = "pending"
            mismatch = ("persisted_outage_reconnect_evidence",)
            evidence_hash = stable_hash(
                {
                    "status": "pending",
                    "outage_observed": evidence.outage_observed,
                    "reconnect_observed": evidence.reconnect_observed,
                }
            )
        return StrategyObservation(
            status=status,
            mismatch_fields=mismatch,
            evidence_hash=evidence_hash,
            diagnostic_codes=(f"home_assistant_restart_{status}",),
            provider_reachable=(status != "pending" or outage),
            target_reachable=(status == "verified"),
        )


class InputBooleanStateOperationStrategy(OperationalStrategy):
    operation = SET_INPUT_BOOLEAN_STATE
    capability = _capability(
        SET_INPUT_BOOLEAN_STATE,
        argument_surface=(
            "domain=input_boolean",
            "service=turn_on|turn_off",
            "target=exact_entity_id",
        ),
        limitations=(
            "input_boolean_only",
            "toggle_unavailable",
            "separate_reverse_plan_required",
        ),
    )

    def __init__(
        self,
        gateway: HelperStateGateway,
        *,
        dependency_risk_reader: Callable[..., Awaitable[
            dict[str, Any]
        ]],
        metrics: OperationalMetrics,
    ) -> None:
        super().__init__(metrics=metrics)
        self.gateway = gateway
        self.dependency_risk_reader = dependency_risk_reader

    async def preflight_evidence(self, prepared):
        self.metrics.increment(self.operation, "state_reads")
        try:
            fresh = await self.gateway.planning_evidence(
                prepared.target.target_id
            )
        except HelperStateGatewayError as exc:
            return False, exc.category, ("entity_state",), None
        provider = fresh.get("provider")
        state_baseline = fresh.get("baseline")
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            HELPER_STATE_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if not isinstance(state_baseline, dict):
            return False, "invalid_provider_response", ("entity_state",), fresh
        try:
            # The complete lock set is already held here, so this refresh is
            # fenced: only a scan whose source read began after the fence may
            # satisfy it.  A build started before the lock describes the
            # pre-lock world and must not decide execution eligibility.
            dependency = await self.dependency_risk_reader(
                prepared.target.target_id, refresh=True, fenced=True
            )
        except Exception:
            dependency = None
        binding = (
            dependency.get("binding")
            if isinstance(dependency, dict)
            else None
        )
        if not isinstance(binding, dict):
            return (
                False,
                "dependency_evidence_unavailable",
                ("dependency_risk",),
                fresh,
            )
        combined = {
            "provider": provider,
            "baseline": {
                **state_baseline,
                "dependency_risk": binding,
            },
        }
        planned = prepared.baseline
        planned_dependency = planned.get("dependency_risk")
        if (
            binding.get("execution_contract_complete") is not True
            or binding.get("execution_eligible") is not True
            or binding.get("execution_block_reason_codes") != []
        ):
            return (
                False,
                "dependency_coverage_failure",
                ("dependency_risk_execution_eligibility",),
                combined,
            )
        if (
            not isinstance(planned_dependency, dict)
            or binding.get("evidence_fingerprint")
            != planned_dependency.get("evidence_fingerprint")
        ):
            return (
                False,
                "dependency_risk_drift",
                ("dependency_risk_fingerprint",),
                combined,
            )
        # A no-op is still an execution outcome bound to the approved
        # consequence disclosure.  Validate current v13 technical authority
        # and the complete evidence fingerprint before accepting it.
        if state_baseline.get("state") == prepared.requested_name:
            return False, "already_desired", (), combined
        planned_state = {
            key: planned.get(key)
            for key in ("entity_id", "state", "last_changed")
        }
        if state_baseline != planned_state:
            return False, "stale_baseline", ("entity_state",), fresh
        return True, "eligible", (), combined

    async def dispatch(self, prepared, *, before_dispatch):
        try:
            result = await self.gateway.set_state(
                prepared.target.target_id,
                prepared.requested_name,
                before_dispatch=before_dispatch,
            )
        except HelperStateGatewayError as exc:
            if exc.call_not_sent:
                return StrategyDispatch(
                    response_received=False,
                    response_evidence_hash=None,
                    diagnostic_code="before_dispatch_failed",
                    call_not_sent=True,
                )
            if not exc.dispatched:
                raise
            confirmed = exc.category == "provider_rejected"
            return StrategyDispatch(
                response_received=confirmed,
                response_evidence_hash=stable_hash(
                    {"category": exc.category, "confirmed": confirmed}
                ),
                confirmed_failure=confirmed,
                diagnostic_code=(
                    "provider_rejection_confirmed"
                    if confirmed
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(
                {
                    "provider_response_received": (
                        result.provider_response_received
                    )
                }
            ),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del provider_response_received, recovering, evidence
        self.metrics.increment(self.operation, "state_reads")
        try:
            state = await self.gateway.read_state(prepared.target.target_id)
        except HelperStateGatewayError as exc:
            status = "failed" if exc.category == "entity_not_found" else "pending"
            return StrategyObservation(
                status=status,
                mismatch_fields=("entity_state",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=(f"helper_state_{status}",),
                provider_reachable=(False if status == "pending" else True),
                target_reachable=(False if status == "failed" else None),
            )
        verified = state.get("state") == prepared.requested_name
        status = "verified" if verified else "failed"
        return StrategyObservation(
            status=status,
            mismatch_fields=() if verified else ("entity_state",),
            evidence_hash=stable_hash(state),
            diagnostic_codes=(f"helper_state_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


_INPUT_SELECT_STATE_FIELDS = ("entity_id", "state", "options", "last_changed")


def _input_select_state(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {key: value.get(key) for key in _INPUT_SELECT_STATE_FIELDS}


class InputSelectOptionOperationStrategy(OperationalStrategy):
    """HAMCP-145: one exact ``input_select.select_option`` (OD-9/OD-11).

    Preflight runs under the held complete lock set with a fenced
    input_select dependency read.  Any change of the current option, the
    ordered options list or ``last_changed`` since planning is refused
    ``stale_target_state``; a requested option that is no longer offered is
    refused ``option_not_available``.  The final pre-intent drift read runs
    inside its own short Core-authority window and refuses with no durable
    intent and no send.
    """

    operation = SET_INPUT_SELECT_OPTION
    capability = _capability(
        SET_INPUT_SELECT_OPTION,
        argument_surface=(
            "domain=input_select",
            "service=select_option",
            "service_data=option",
            "target=exact_entity_id",
        ),
        limitations=(
            "input_select_only",
            "relative_moves_unavailable",
            "options_list_never_changed",
            "separate_reverse_plan_required",
        ),
    )

    def __init__(
        self,
        gateway: InputSelectGateway,
        *,
        dependency_risk_reader: Callable[..., Awaitable[
            dict[str, Any]
        ]],
        metrics: OperationalMetrics,
    ) -> None:
        super().__init__(metrics=metrics)
        self.gateway = gateway
        self.dependency_risk_reader = dependency_risk_reader

    def _drift(self, prepared, current: dict[str, Any]) -> str | None:
        option = prepared.requested_name
        options = current.get("options")
        if not isinstance(options, list) or option not in options:
            return "option_not_available"
        if current != _input_select_state(prepared.baseline):
            return "stale_target_state"
        return None

    async def preflight_evidence(self, prepared):
        if self.gateway is None:
            return False, "provider_unavailable", ("provider_contract",), None
        self.metrics.increment(self.operation, "state_reads")
        try:
            fresh = await self.gateway.planning_evidence(
                prepared.target.target_id
            )
        except InputSelectGatewayError as exc:
            return False, exc.category, ("entity_state",), None
        provider = fresh.get("provider")
        state_baseline = _input_select_state(fresh.get("baseline"))
        if not isinstance(provider, dict) or not _provider_matches(
            prepared.provider_evidence,
            provider,
            HELPER_STATE_PROVIDER_FIELDS,
        ):
            return False, "exact_contract_mismatch", ("provider_contract",), fresh
        if state_baseline is None:
            return False, "invalid_provider_response", ("entity_state",), fresh
        try:
            # Fenced: only a scan whose source read began after the complete
            # lock set was taken may decide execution eligibility.
            dependency = await self.dependency_risk_reader(
                prepared.target.target_id, refresh=True, fenced=True
            )
        except Exception:
            dependency = None
        binding = (
            dependency.get("binding")
            if isinstance(dependency, dict)
            else None
        )
        if not isinstance(binding, dict):
            return (
                False,
                "dependency_evidence_unavailable",
                ("dependency_risk",),
                fresh,
            )
        combined = {
            "provider": provider,
            "baseline": {**state_baseline, "dependency_risk": binding},
        }
        planned_dependency = prepared.baseline.get("dependency_risk")
        if (
            binding.get("execution_contract_complete") is not True
            or binding.get("execution_eligible") is not True
            or binding.get("execution_block_reason_codes") != []
        ):
            return (
                False,
                "dependency_coverage_failure",
                ("dependency_risk_execution_eligibility",),
                combined,
            )
        if (
            not isinstance(planned_dependency, dict)
            or binding.get("evidence_fingerprint")
            != planned_dependency.get("evidence_fingerprint")
        ):
            return (
                False,
                "dependency_risk_drift",
                ("dependency_risk_fingerprint",),
                combined,
            )
        if (
            state_baseline.get("state") == prepared.requested_name
            and isinstance(state_baseline.get("options"), list)
            and prepared.requested_name in state_baseline["options"]
        ):
            return False, "already_desired", (), combined
        drift = self._drift(prepared, state_baseline)
        if drift is not None:
            return False, drift, ("entity_state",), fresh
        return True, "eligible", (), combined

    async def _predispatch_refusal(self, prepared) -> tuple[str, ...]:
        self.metrics.increment(self.operation, "state_reads")
        try:
            current = await self.gateway.read_state(prepared.target.target_id)
        except InputSelectGatewayError as exc:
            return (exc.category,)
        drift = self._drift(prepared, _input_select_state(current) or {})
        return () if drift is None else (drift,)

    async def _windowed_predispatch_refusal(self, prepared) -> tuple[str, ...]:
        window = PREDISPATCH_READ_WINDOW.get()
        if window is None:
            return await self._predispatch_refusal(prepared)
        try:
            async with window():
                refusal = await self._predispatch_refusal(prepared)
        except PredispatchAuthorityRefused:
            # The read result is not evidence and nothing is sent.
            return (PREDISPATCH_AUTHORITY_UNAVAILABLE,)
        return refusal

    async def dispatch(self, prepared, *, before_dispatch):
        refusal = await self._windowed_predispatch_refusal(prepared)
        if refusal:
            return StrategyDispatch(
                response_received=False,
                response_evidence_hash=None,
                diagnostic_code=refusal[0],
                predispatch_refusal=refusal,
            )
        try:
            result = await self.gateway.select_option(
                prepared.target.target_id,
                prepared.requested_name,
                before_dispatch=before_dispatch,
            )
        except InputSelectGatewayError as exc:
            if exc.call_not_sent:
                return StrategyDispatch(
                    response_received=False,
                    response_evidence_hash=None,
                    diagnostic_code="before_dispatch_failed",
                    call_not_sent=True,
                )
            if not exc.dispatched:
                raise
            # Design §4.2: a Core error after the send (an option removed in
            # between) is never proof of failure.  It is not a confirmed
            # failure; the exact-state readback decides.
            responded = exc.category == "provider_rejected"
            return StrategyDispatch(
                response_received=responded,
                response_evidence_hash=stable_hash(
                    {"category": exc.category, "responded": responded}
                ),
                diagnostic_code=(
                    "provider_rejection_readback_decides"
                    if responded
                    else "provider_response_lost"
                ),
            )
        return StrategyDispatch(
            response_received=result.provider_response_received,
            response_evidence_hash=stable_hash(
                {
                    "provider_response_received": (
                        result.provider_response_received
                    )
                }
            ),
        )

    async def observe(
        self,
        prepared,
        *,
        provider_response_received,
        recovering,
        evidence,
    ):
        del provider_response_received, recovering, evidence
        self.metrics.increment(self.operation, "state_reads")
        try:
            state = await self.gateway.read_state(prepared.target.target_id)
        except InputSelectGatewayError as exc:
            status = "failed" if exc.category == "entity_not_found" else "pending"
            return StrategyObservation(
                status=status,
                mismatch_fields=("entity_state",),
                evidence_hash=stable_hash({"category": exc.category}),
                diagnostic_codes=(f"input_select_option_{status}",),
                provider_reachable=(False if status == "pending" else True),
                target_reachable=(False if status == "failed" else None),
            )
        # An error result is never proof: this exact readback decides.
        verified = state.get("state") == prepared.requested_name
        status = "verified" if verified else "failed"
        return StrategyObservation(
            status=status,
            mismatch_fields=() if verified else ("entity_state",),
            evidence_hash=stable_hash(state),
            diagnostic_codes=(f"input_select_option_{status}",),
            provider_reachable=True,
            target_reachable=True,
        )


def default_strategies(
    *,
    backup_gateway: BackupAdministrationGateway,
    lifecycle_gateway: OperationalLifecycleGateway,
    helper_state_gateway: HelperStateGateway,
    helper_dependency_risk_reader: Callable[..., Awaitable[
        dict[str, Any]
    ]],
    metrics: OperationalMetrics,
    input_select_gateway: InputSelectGateway | None = None,
    input_select_dependency_risk_reader: Callable[..., Awaitable[
        dict[str, Any]
    ]]
    | None = None,
) -> dict[str, OperationalStrategy]:
    strategies: tuple[OperationalStrategy, ...] = (
        FullBackupOperationStrategy(
            backup_gateway, metrics=metrics
        ),
        ControlledReloadOperationStrategy(
            lifecycle_gateway, metrics=metrics
        ),
        AddonRestartOperationStrategy(
            lifecycle_gateway, metrics=metrics
        ),
        SelfAddonRestartOperationStrategy(
            lifecycle_gateway, metrics=metrics
        ),
        AddonStartOperationStrategy(lifecycle_gateway, metrics=metrics),
        AddonStopOperationStrategy(lifecycle_gateway, metrics=metrics),
        AddonUpdateOperationStrategy(lifecycle_gateway, metrics=metrics),
        AddonOptionsOperationStrategy(lifecycle_gateway, metrics=metrics),
        HomeAssistantRestartOperationStrategy(
            lifecycle_gateway, metrics=metrics
        ),
        InputBooleanStateOperationStrategy(
            helper_state_gateway,
            dependency_risk_reader=helper_dependency_risk_reader,
            metrics=metrics,
        ),
        InputSelectOptionOperationStrategy(
            input_select_gateway,
            dependency_risk_reader=(
                input_select_dependency_risk_reader
                if input_select_dependency_risk_reader is not None
                else read_input_select_dependency_risk
            ),
            metrics=metrics,
        ),
    )
    return {strategy.operation: strategy for strategy in strategies}
