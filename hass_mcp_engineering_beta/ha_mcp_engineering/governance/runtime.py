"""Application-configured governance runtime used by beta MCP tools."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
import re
import stat
from typing import Any
import uuid
from urllib.parse import urlsplit

from ..clients.websocket import HomeAssistantWebSocketClient
from ..errors import ErrorCode, GovernanceError
from ..configuration import parse_upstream_dashboard_endpoint
from ..logging_config import get_logger, log_event
from ..providers import supervisor_addons
from ..providers.native_operational import NativeOperationalProvider
from ..providers.supervisor_self import (
    SupervisorSelfAddonIdentityResolver,
)
from ..f3_dashboard.gateway import DashboardExecutionGateway
from .historical_policy import (
    HISTORICAL_POLICY_PROJECTION_MODEL,
    HISTORICAL_POLICY_PROJECTION_PROFILES,
)
from .operational_lifecycle import OperationalLifecycleGateway
from .projection_diagnostics import PROJECTION_FAILURE_CATEGORY_MODEL
from .resources import ConfigurationResourceGateway
from .entity_metadata_disclosure import (
    read_cached_dependency_snapshot,
    read_runtime_dependency_snapshot,
    runtime_consumer_evidence,
)
from .operational import BackupAdministrationGateway
from .input_select_option import InputSelectGateway
from .helper_state import (
    HELPER_STATE_PROVIDER,
    HELPER_STATE_PROVIDER_CONTRACT,
    HelperStateGateway,
)
from . import service as governance_service
from .service import AutomationGateway, ChangeGovernanceService
from .approval_notifications import ApprovalNotificationManager
from .storage import ChangePlanRepository, ChangePlanStorageError
from .task_storage import (
    ExecutionTaskRepository,
    ExecutionTaskStorageError,
)


def _dashboard_content_fingerprint_reader(provider: Any, response_limit: int):
    """HAMCP-106: an async ``url_path -> engineering_config_hash`` reader.

    The read is the existing admitted ``get_dashboard_config``; a result for
    any other dashboard, or without a full fingerprint, is not a proof that
    the content is unchanged, so it fails closed.
    """

    async def read(url_path: str) -> str:
        result = await getattr(provider, "native", provider).get_dashboard_config(
            url_path=url_path, force_reload=True, response_limit=response_limit
        )
        data = getattr(result, "data", None)
        if not isinstance(data, dict) or data.get("url_path") != url_path:
            raise ValueError("dashboard content read did not match the target")
        value = data.get("engineering_config_hash")
        if not isinstance(value, str):
            raise ValueError("dashboard content fingerprint is missing")
        return value

    return read


class _RuntimeGovernanceGateway:
    """Expose both immutable v1 and bounded v2 governance contracts."""

    def __init__(self, rest_client, websocket_client, resources=None):
        self._legacy = AutomationGateway(rest_client)
        self._resources = resources or ConfigurationResourceGateway(
            rest_client, websocket_client
        )

    async def get(self, automation_id: str):
        return await self._legacy.get(automation_id)

    async def write(self, *args):
        if len(args) == 2:
            automation_id, config = args
            return await self._legacy.write(automation_id, config)
        if len(args) == 4:
            action, resource_type, resource_id, config = args
            return await self._resources.write(
                action, resource_type, resource_id, config
            )
        raise TypeError("unsupported governance write signature")

    async def validate(self):
        return await self._legacy.validate()

    async def read(self, resource_type: str, resource_id: str):
        return await self._resources.read(resource_type, resource_id)

    async def validate_all(self):
        return await self._resources.validate_all()


def _supervisor_token() -> str:
    return os.environ.get("SUPERVISOR_TOKEN", "")


def _upstream_addon_host(settings) -> str | None:
    """Host of the configured ha-mcp endpoint; ``None`` when none is set.

    A set endpoint that cannot be parsed gives ``""``: it names no add-on,
    so every add-on target stays on the ha-mcp provider (e8).
    """

    try:
        endpoint = parse_upstream_dashboard_endpoint(
            getattr(settings, "upstream_dashboard_mcp_url", "")
        )
    except ValueError:
        return ""
    if endpoint is None:
        return None
    return urlsplit(endpoint.url).hostname or ""


CHANGE_PLAN_REFUSAL = "change_plan_storage_error"
EXECUTION_TASK_REFUSAL = "execution_task_storage_error"
_GOVERNANCE_REFUSALS = {
    ErrorCode.CHANGE_PLAN_STORAGE_ERROR: CHANGE_PLAN_REFUSAL,
    ErrorCode.EXECUTION_TASK_STORAGE_ERROR: EXECUTION_TASK_REFUSAL,
}


def storage_refusal_code(error: BaseException) -> str | None:
    """HAMCP-879: the closed list of errors that mean a stored record, or the
    lock store, cannot be read. ``None`` is every other error; it still stops
    the start, and so do a refused send and a lost claim, which are kinds of
    ``ExecutionStorageError``.
    """

    from ..f3_runtime.runtime import (
        ExecutionRecordCorrupt,
        ExecutionStorageError,
        LockStorageError,
        UnrecordedLockAuthorityError,
    )

    if isinstance(error, GovernanceError):
        return _GOVERNANCE_REFUSALS.get(error.code)
    if isinstance(error, ChangePlanStorageError):
        return CHANGE_PLAN_REFUSAL
    if type(error) is ExecutionStorageError or isinstance(
        error,
        (
            ExecutionTaskStorageError,
            ExecutionRecordCorrupt,
            LockStorageError,
            UnrecordedLockAuthorityError,
        ),
    ):
        return EXECUTION_TASK_REFUSAL
    return None


# HAMCP-879: what health and the approval page say while governed changes are
# off. The backup sentences are one fixed rule; keep the wording.
STORAGE_REFUSAL_NEXT_STEP = (
    "Restart the add-on once. If this stays, restore the add-on backup from "
    "before the damage: the whole backup, not one file. Restore an add-on "
    "backup only when more than 24 hours have passed since that backup "
    "finished. If not, stop the add-on and wait before you restore. The "
    "add-on starts by itself after a restore. Keep every stored record and "
    "its quarantine copy."
)

MAX_LISTED_RECORDS = 10
MAX_SCANNED_FILES = 20_000
MAX_SCANNED_BYTES = 256 * 1024 * 1024
_RECORD_ID = re.compile(r"[0-9a-f]{32}(?:[0-9a-f]{32})?")
_DIRECT_CONTROL_STORES = (
    "ordinary-fan-v1",
    "ordinary-power-v1",
    "ordinary-helper-value-v1",
    "ordinary-device-configuration-v1",
)


def _record_files(root: Path) -> Iterator[tuple[str, str, Path]]:
    """``(kind, id part of the file name, path)`` of every stored record."""

    tasks = root / "execution-tasks-v1"
    operational = root / "operational-administration-v3"
    yield "lock_store", "", root / "f3-operation-locks-v1" / "state.json"
    for folder in (root, operational):
        for path in folder.glob("*.json"):
            yield "change_plan", path.name.removesuffix(".json"), path
    for path in tasks.glob("*.json"):
        yield "execution_task", path.name.removesuffix(".json").split(".")[-1], path
    children = root / "f3-child-execution-v1"
    for path in children.glob("*.manifest.json"):
        yield "execution_manifest", path.name.split(".")[0], path
    for path in children.glob("*.child.json"):
        yield "execution_child", path.name.split(".")[0], path
    for name in _DIRECT_CONTROL_STORES:
        for folder in (root / name, root / name / "f3-operation-executions-v1"):
            for path in folder.glob("*.json"):
                yield "direct_control", path.name.split(".")[0], path


def _quarantined_files(root: Path) -> Iterator[tuple[int, str, str]]:
    """``(seconds, kind, id)`` of every quarantine copy, from its name."""

    tasks = root / "execution-tasks-v1" / "quarantine"
    for folder in (
        root / "quarantine",
        root / "operational-administration-v3" / "quarantine",
        tasks,
    ):
        for path in folder.glob("*.corrupt"):
            parts = path.name.split(".")
            if len(parts) < 3 or not parts[-2].isdigit():
                continue
            kind = "execution_task" if folder == tasks else "change_plan"
            yield int(parts[-2]), kind, parts[-3]


def _unreadable(path: Path, size: int) -> bool:
    try:
        if size < 0:
            return True
        return not isinstance(json.loads(path.read_bytes()), dict)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True


def damaged_records(root: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], bool]:
    """Name the damaged records under ``root``; ``True`` when some may be missing.

    HAMCP-879: for the health text only. It writes and moves nothing, takes no
    lock and shows only the kind and the id from the file name. The files, the
    bytes read and the answer are bounded.
    """

    root = Path(root)
    found: dict[tuple[str, str | None], str] = {}
    seen = read = 0
    complete = True
    for kind, name, path in _record_files(root):
        try:
            state = path.lstat()
        except OSError:
            continue
        # A link is never followed: only the file itself counts to the limits.
        size = state.st_size if stat.S_ISREG(state.st_mode) else -1
        seen += 1
        read += max(size, 0)
        if (
            seen > MAX_SCANNED_FILES
            or read > MAX_SCANNED_BYTES
            or len(found) > MAX_LISTED_RECORDS
        ):
            complete = False
            break
        if kind == "lock_store":
            if _unreadable(path, size):
                found[kind, None] = "unreadable"
        elif _RECORD_ID.fullmatch(name) and _unreadable(path, size):
            found[kind, name] = "unreadable"
    copies = []
    for copy in _quarantined_files(root):
        if len(copies) >= MAX_SCANNED_FILES:
            complete = False
            break
        copies.append(copy)
    for _seconds, kind, name in sorted(copies, reverse=True):
        if _RECORD_ID.fullmatch(name):
            found.setdefault((kind, name), "quarantined")
    records = [
        {"kind": kind, "record_id": name, "state": state}
        for (kind, name), state in found.items()
    ]
    return (
        records[:MAX_LISTED_RECORDS],
        not complete or len(records) > MAX_LISTED_RECORDS,
    )


class GovernanceRuntime:
    def __init__(self):
        self.service: ChangeGovernanceService | None = None
        self.storage_error: str | None = None
        self.audit: Any = None
        self._root: str | None = None
        self._records: list[dict[str, Any]] = []
        self._records_truncated = False
        self._error_type: str | None = None
        self._retired: ChangeGovernanceService | None = None
        # HAMCP-777: the damaged changes this start set aside, and the changes
        # of which a record is cleanly gone.
        self._survey: Any = None
        self._missing: tuple[Any, ...] = ()

    @property
    def restricted(self) -> bool:
        """Governed changes are off because stored records cannot be read."""

        return self.service is None and self.storage_error is not None

    def restrict(self, code: str, error: BaseException | None = None) -> None:
        """HAMCP-879: refuse every governed change until the add-on restarts.

        Nothing in this process ends the mode. A service that was already
        built is taken out of use; ``close_retired`` ends its background job.
        """

        if self.restricted:
            return
        self._retired, self.service = self.service, None
        self.storage_error = code
        self._error_type = type(error).__name__ if error is not None else None

    def find_damaged_records(self) -> None:
        """Name the damaged records for health. Reads files; never raises."""

        if self._root is None:
            return
        try:
            self._records, self._records_truncated = damaged_records(self._root)
        except OSError:
            self._records, self._records_truncated = [], True

    async def close_retired(self) -> None:
        service, self._retired = self._retired, None
        if service is not None:
            await service.aclose_projection_rebuild()

    def log_restricted(self) -> None:
        log_event(
            get_logger("governance"),
            logging.ERROR,
            "governance_storage_unavailable",
            "Stored records cannot be read. Governed changes stay off until "
            "the add-on restarts; reads work.",
            context={
                "error_code": self.storage_error,
                "error_type": self._error_type,
                "records": list(self._records),
                "records_truncated": self._records_truncated,
            },
        )

    def readiness_state(self) -> dict[str, Any]:
        """The F3 readiness, or why there is none (HAMCP-879)."""

        if self.restricted:
            return {
                "request_ready": True,
                "execution_ready": False,
                "status": "faulted",
                "faults": ["governance_storage"],
                "governance_storage": {
                    "error_code": self.storage_error,
                    "records": [dict(item) for item in self._records],
                    "records_truncated": self._records_truncated,
                    "next_step": STORAGE_REFUSAL_NEXT_STEP,
                },
            }
        f3_runtime = self.require().f3_runtime
        return f3_runtime.readiness_state() if f3_runtime is not None else {}

    def configure(
        self,
        settings,
        audit,
        rest_client,
        websocket_client=None,
        operational_provider=None,
        lifecycle_provider=None,
        runtime_snapshot=None,
        dashboard_provider=None,
        core_runtime=None,
    ) -> None:
        self.audit = audit
        self._root = settings.governance_path
        self._records, self._records_truncated = [], False
        self._error_type = self._retired = self._survey = None
        self._missing = ()
        try:
            sensitive_values = (settings.access_secret, settings.ha_token)
            repository, survey, restored = self._surveyed_plans(
                settings, sensitive_values
            )
            task_repository = ExecutionTaskRepository(
                settings.governance_path,
                retention_days=settings.governance_retention_days,
                set_aside=survey.records,
            )
            websocket_client = (
                websocket_client
                if websocket_client is not None
                else HomeAssistantWebSocketClient(settings)
            )
            self_addon_identity = (
                SupervisorSelfAddonIdentityResolver.from_settings(settings)
            )
            # HAMCP-644: backup create, reload and Home Assistant restart go to
            # Core's WebSocket API through the code-owned native provider;
            # no ha-mcp provider is needed for them.  ``operational_provider``
            # (the reviewed ha-mcp backup provider) is no longer used.
            native_operational = NativeOperationalProvider(websocket_client)
            operational_gateway = BackupAdministrationGateway(
                native_operational, websocket_client
            )
            lifecycle_gateway = (
                OperationalLifecycleGateway(
                    lifecycle_provider,
                    rest_client,
                    websocket_client,
                    configuration_validator=(
                        self._configuration_validator(
                            rest_client, websocket_client
                        )
                    ),
                    runtime_snapshot=runtime_snapshot or (lambda: {}),
                    process_instance_id=uuid.uuid4().hex,
                    self_addon_identity_resolver=(self_addon_identity.resolve),
                    sensitive_values=(
                        settings.access_secret,
                        settings.ha_token,
                    ),
                    native=native_operational,
                    # HAMCP-809 (D123b): no native add-on client in 2.19, so
                    # every add-on restart, self included, stays on the
                    # beta.23 ha-mcp provider and no native write is wired.
                    addons=(
                        supervisor_addons.SupervisorAddonClient(
                            transport=supervisor_addons.SupervisorRestTransport(
                                token_source=_supervisor_token
                            )
                        )
                        if governance_service.NATIVE_ADDON_WRITES_OFFERED
                        else None
                    ),
                    upstream_addon_host=_upstream_addon_host(settings),
                    # HAMCP-809 (A2 d): the add-on update's own backup is
                    # read back through the same backup inventory.
                    addon_backups=operational_gateway,
                )
            )
            dashboard_gateway = (
                DashboardExecutionGateway(
                    dashboard_provider,
                    response_limit=settings.response_size_limit,
                )
                if dashboard_provider is not None
                else None
            )
            provider_identity_reader = (
                lifecycle_gateway.authoritative_provider_identity
                if lifecycle_gateway is not None
                else self._unavailable_provider_identity
            )
            resource_gateway = ConfigurationResourceGateway(
                rest_client, websocket_client
            )
            # Post-lock preflight recheck of an entity metadata plan's bound
            # consumer evidence over the fenced dependency index.
            resource_gateway.entity_metadata_consumer_evidence = (
                runtime_consumer_evidence()
            )
            # HAMCP-069B: the same fenced dependency index backs the
            # post-lock consumer recheck of a disable child.
            resource_gateway.availability_exposure_snapshot_reader = (
                read_runtime_dependency_snapshot
            )
            # HAMCP-106 R1-H1: the metadata write refuses unless this Core
            # runtime currently admits its profile.
            resource_gateway.dashboard_metadata.core_runtime = core_runtime
            # HAMCP-071: the scene POST refuses unless this Core runtime
            # currently admits its profile and the F3 window is open.
            resource_gateway.scene_configuration.core_runtime = core_runtime
            # HAMCP-071 R1-M1: scene consumer disclosure reads only the
            # dependency evidence already held; it never refreshes the index.
            resource_gateway.scene_configuration.consumer_snapshot_reader = (
                read_cached_dependency_snapshot
            )
            # HAMCP-329/298: scene create and created-object deletion refuse
            # unless this Core runtime currently admits their own profiles.
            resource_gateway.scene_create.core_runtime = core_runtime
            resource_gateway.scene_create.consumer_snapshot_reader = (
                read_cached_dependency_snapshot
            )
            resource_gateway.created_object_delete.core_runtime = core_runtime
            if dashboard_provider is not None:
                # HAMCP-106: the content fingerprint is the existing admitted
                # get_dashboard_config read; the configuration itself is
                # discarded here.  Without the provider every metadata read
                # fails closed.
                resource_gateway.dashboard_metadata.content_reader = (
                    _dashboard_content_fingerprint_reader(
                        dashboard_provider, settings.response_size_limit
                    )
                )
            helper_state_gateway = HelperStateGateway(
                rest_client, websocket_client
            )
            # HAMCP-145: refused before any read until a signed registry
            # admits core.typed_input_select_option_operation.
            input_select_gateway = InputSelectGateway(
                rest_client, websocket_client
            )
            approval_notifications = ApprovalNotificationManager(
                rest_client,
                audit,
                service=settings.approval_notification_service,
                timeout_seconds=settings.ha_timeout_seconds,
                addon_identity_resolver=self_addon_identity.resolve,
            )
            self.service = ChangeGovernanceService(
                repository,
                _RuntimeGovernanceGateway(
                    rest_client, websocket_client, resource_gateway
                ),
                audit,
                sensitive_values=sensitive_values,
                operational_gateway=operational_gateway,
                lifecycle_gateway=lifecycle_gateway,
                helper_state_gateway=helper_state_gateway,
                task_repository=task_repository,
                dashboard_gateway=dashboard_gateway,
                provider_identity_reader=provider_identity_reader,
                approval_notifications=approval_notifications,
                entity_metadata_gateway=resource_gateway.entity_metadata,
                entity_availability_exposure_gateway=(
                    resource_gateway.availability_exposure
                ),
                label_registry_gateway=resource_gateway.label_registry,
                # HAMCP-155: planning refuses before this is read unless a
                # signed registry admits core.configuration_delete_operation.
                configuration_delete_gateway=(
                    resource_gateway.configuration_delete
                ),
                input_select_gateway=input_select_gateway,
                # HAMCP-232: refused before any read until a signed registry
                # admits core.config_entry_helper_options_operation.
                helper_options_gateway=resource_gateway.helper_options,
                # HAMCP-106: refused before any read until a signed registry
                # admits core.dashboard_metadata_operation.
                dashboard_metadata_gateway=resource_gateway.dashboard_metadata,
                # HAMCP-071: refused before any read until a signed registry
                # admits core.scene_configuration_operation.
                scene_configuration_gateway=resource_gateway.scene_configuration,
                # HAMCP-329/298: refused before any read until a signed
                # registry admits the scene create/delete or created-helper
                # delete profile.
                scene_create_gateway=resource_gateway.scene_create,
                created_object_delete_gateway=resource_gateway.created_object_delete,
            )
            from ..f3_runtime.runtime import F3RuntimeIntegration

            self.service.f3_runtime = F3RuntimeIntegration(
                service=self.service,
                storage_root=settings.governance_path,
                configuration_gateway=resource_gateway,
                backup_gateway=operational_gateway,
                lifecycle_gateway=lifecycle_gateway,
                helper_state_gateway=helper_state_gateway,
                dashboard_gateway=dashboard_gateway,
                provider_identity_reader=provider_identity_reader,
                retention_days=settings.governance_retention_days,
                core_runtime=core_runtime,
                input_select_gateway=input_select_gateway,
            )
            # The service looked into the quarantine a second time.
            repository.quarantine_restoration["restored"] += restored
            # HAMCP-777: before any pass, apply or background job can run.
            self._missing = self.service.f3_runtime.prove_set_aside(survey)
            self._survey = survey
            self.storage_error = None
        except Exception as exc:
            code = storage_refusal_code(exc)
            if code is None:
                raise
            self.service = self.storage_error = None
            self.restrict(code, exc)
            self.find_damaged_records()

    @staticmethod
    def _surveyed_plans(
        settings: Any, sensitive_values: tuple[str, ...]
    ) -> tuple[ChangePlanRepository, Any, int]:
        """HAMCP-777: the plan store without the damaged changes.

        Every plan and task file is read before a store is built on them. A
        plan that only sits in quarantine gets its chance to return first;
        when one did, the files are read again. Also answers how many did.
        """

        from ..f3_runtime.runtime import publish_set_aside_locks
        from .set_aside import survey_records

        root = settings.governance_path
        # What an earlier configuration of this process reserved is over.
        publish_set_aside_locks(root, None)
        survey = survey_records(root, sensitive_values=sensitive_values)
        records = survey.records
        waiting = survey.only_quarantined
        repository = ChangePlanRepository(
            root,
            retention_days=settings.governance_retention_days,
            set_aside=replace(
                records,
                plan_ids=records.plan_ids - waiting,
                bad_plans=records.bad_plans - waiting,
            ),
        )
        if not waiting:
            return repository, survey, 0
        repository.bind_known_secrets(lambda: sensitive_values)
        restored = repository.restore_quarantined_records()["restored"]
        if restored:
            survey = survey_records(root, sensitive_values=sensitive_values)
        repository.replace_set_aside(survey.records)
        return repository, survey, restored

    @staticmethod
    def _configuration_validator(rest_client, websocket_client):
        resources = ConfigurationResourceGateway(
            rest_client, websocket_client
        )
        return resources.validate_all

    @staticmethod
    async def _unavailable_provider_identity() -> dict[str, str]:
        raise RuntimeError("operational provider identity is unavailable")

    def require(self) -> ChangeGovernanceService:
        if not self.service:
            raise GovernanceError(
                ErrorCode.EXECUTION_TASK_STORAGE_ERROR
                if self.storage_error == EXECUTION_TASK_REFUSAL
                else ErrorCode.CHANGE_PLAN_STORAGE_ERROR
            )
        return self.service

    async def async_health_summary(
        self,
        *,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
        deep_storage_audit: bool = False,
    ) -> dict[str, Any]:
        if self.service is None:
            return self.health_summary(
                home_assistant_status=home_assistant_status,
                home_assistant_websocket_status=home_assistant_websocket_status,
            )
        return await self.service.async_health_summary(
            home_assistant_status=home_assistant_status,
            home_assistant_websocket_status=home_assistant_websocket_status,
            deep_storage_audit=deep_storage_audit,
        )

    def start_historical_validation(self) -> asyncio.Task[None] | None:
        """HAMCP-097: launch the background startup historical validation."""
        if self.service is None:
            return None
        return self.service.start_historical_validation()

    def health_summary(
        self,
        *,
        home_assistant_status: str | None = None,
        home_assistant_websocket_status: str | None = None,
    ) -> dict[str, Any]:
        if not self.service:
            operation_names = (
                "create_full_backup",
                "controlled_reload",
                "restart_addon",
                "restart_self_addon",
                "start_addon",
                "stop_addon",
                "update_addon",
                "set_addon_options",
                "restart_home_assistant",
                "set_input_boolean_state",
            )
            unavailable_operation = {
                "plans_created": 0,
                "apply_attempts": 0,
                "dispatch_attempts": 0,
                "dispatch_successes": 0,
                "verified_successes": 0,
                "pre_dispatch_failures": 0,
                "post_dispatch_failures": 0,
                "verification_failures": 0,
                "verification_pending_plans": 0,
                "indeterminate_outcomes": 0,
                "active_reconciliations": 0,
                "eligible_readback_reconciliations": 0,
                "no_blind_redispatch_preventions": 0,
                "last_successful_operation_timestamp": None,
                "last_failure_category": self.storage_error,
                "fallback_count": 0,
                "fallback": "none",
                "provider_identity": None,
                "provider_contract": None,
                "provider_availability": "unavailable",
                "provider_contract_status": "unavailable_or_unverified",
            }
            restricted = {}
            if self.restricted:
                readiness = self.readiness_state()
                restricted = {
                    "status": "unavailable",
                    "f3": {
                        "status": "unavailable",
                        "execution_ready": False,
                        "readiness": readiness,
                        # Never "drained": what is stored was not read.
                        "downgrade_inventory": {"status": "not_checked"},
                    },
                }
            return {
                **restricted,
                "enabled": True,
                "storage": {"configured": False, "status": "error"},
                "storage_status": "error",
                "storage_corruption_count": 0,
                "error_code": self.storage_error,
                "total_plans": 0,
                "plans_awaiting_approval": 0,
                "external_approval_enabled": True,
                "ingress_approval_ui_configured": True,
                "approval_authority_version": 3,
                "plans_by_policy_class": {
                    "standard_admin": 0,
                    "elevated_admin": 0,
                    "prohibited": 0,
                    "legacy_without_policy_snapshot": 0,
                    "projection_failed": 0,
                },
                "projection_failure_count": 0,
                "projection_failure_warning": None,
                "projection_failure_category_model": (
                    PROJECTION_FAILURE_CATEGORY_MODEL
                ),
                "projection_failures": [],
                "projection_failures_truncated": False,
                "historical_policy_snapshot_compatibility": {
                    "model": HISTORICAL_POLICY_PROJECTION_MODEL,
                    "compatible_count": 0,
                    "profile_counts": dict.fromkeys(
                        HISTORICAL_POLICY_PROJECTION_PROFILES, 0
                    ),
                    "authorization_effect": "none_projection_only",
                },
                "policy_class_accounting_valid": True,
                "pending_plan_approvals": 0,
                "pending_elevated_acknowledgements": 0,
                "granted_elevated_acknowledgements": 0,
                "consumed_standard_approval_bundles": 0,
                "consumed_elevated_approval_bundles": 0,
                "prohibited_policy_decisions": 0,
                "policy_snapshot_mismatches": 0,
                "approval_principal_mismatches": 0,
                "approval_sequence_failures": 0,
                "pending_challenge_count": 0,
                "granted_approval_count": 0,
                "rejected_approval_count": 0,
                "expired_challenge_count": 0,
                "invalidated_challenge_count": 0,
                "approval_consumption_count": 0,
                "last_approval_failure_category": None,
                "rejected_plans": 0,
                "expired_plans": 0,
                "active_apply_operations": 0,
                "failed_apply_count": 0,
                "rollback_pending_count": 0,
                "last_successful_change_at": None,
                "execution_tasks": {
                    "storage": {
                        "configured": False,
                        "status": "error",
                        "record_count": 0,
                        "event_count": 0,
                        "corruption_count": 0,
                        "write_failures": 0,
                        "event_write_failures": 0,
                        "materialization_failures": 0,
                        "rehydration_attempts": 0,
                    },
                    "storage_configured": False,
                    "storage_status": "error",
                    "record_count": 0,
                    "event_count": 0,
                    "active_tasks_by_state": {},
                    "nonterminal_tasks": 0,
                    "tasks_verifying": 0,
                    "tasks_manual_review": 0,
                    "tasks_created": 0,
                    "verified_successes": 0,
                    "failed_pre_dispatch": 0,
                    "failed_post_dispatch": 0,
                    "cancellations": 0,
                    "manual_review_outcomes": 0,
                    "no_blind_redispatch_preventions": 0,
                    "rehydration_attempts": 0,
                    "reconciliation_runs": 0,
                    "event_write_failures": 0,
                    "materialization_failures": 0,
                    "last_task_failure_category": self.storage_error,
                },
                "restart_reconciliation": {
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
                    "last_result": self.storage_error,
                    "pending_eligible_record_count": 0,
                    "pending_backoff_record_count": 0,
                    "terminalized_record_count": 0,
                    "expired_record_count": 0,
                    "expensive_probe_count": 0,
                    "expensive_probes_avoided": 0,
                    "cheap_gate_rejection_count": 0,
                    "single_flight_collision_count": 0,
                    "manual_review_terminalization_count": 0,
                    "failure_count": 0,
                },
                "operational_administration": {
                    "plans_by_type": {
                        operation: 0 for operation in operation_names
                    },
                    "operations": {
                        operation: {
                            **unavailable_operation,
                            **(
                                {
                                    "provider_identity": (
                                        HELPER_STATE_PROVIDER
                                    ),
                                    "provider_contract": (
                                        HELPER_STATE_PROVIDER_CONTRACT
                                    ),
                                    "provider_contract_status": (
                                        "code_owned_exact"
                                    ),
                                }
                                if operation
                                == "set_input_boolean_state"
                                else {}
                            ),
                        }
                        for operation in operation_names
                    },
                    "backup_plans_created": 0,
                    "backup_applies_attempted": 0,
                    "successful_backups": 0,
                    "failed_backups": 0,
                    "indeterminate_outcomes": 0,
                    "verification_failures": 0,
                    "active_operational_applies": 0,
                    "last_successful_backup_at": None,
                    "last_operational_failure_category": None,
                    "provider": {
                        "configured": False,
                        "operational_status": "unavailable",
                        "fallback_count": 0,
                        "fallback_policy": "none",
                    },
                    "lifecycle_provider": {
                        "configured": False,
                        "operational_status": "unavailable",
                        "fallback_count": 0,
                        "fallback_policy": "none",
                    },
                    "helper_state_provider": {
                        "provider": HELPER_STATE_PROVIDER,
                        "provider_contract": (
                            HELPER_STATE_PROVIDER_CONTRACT
                        ),
                        "configured": False,
                        "operational_status": "unavailable",
                        "health": "unavailable",
                        "fallback": "none",
                        "fallback_count": 0,
                        "fallback_policy": "none",
                        "last_failure_category": self.storage_error,
                    },
                    "fallback_count": 0,
                    "rollback_available": False,
                },
            }
        return self.service.health_summary(
            home_assistant_status=home_assistant_status,
            home_assistant_websocket_status=(
                home_assistant_websocket_status
            ),
        )


GOVERNANCE = GovernanceRuntime()
