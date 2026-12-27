"""Shared readback boundary for governed reload and restart operations."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import inspect
import json
import re
import time
from typing import Any, Awaitable, Callable

from ..clients.logbook import decode_records
from ..clients.paths import rest_path
from ..clients.rest import HomeAssistantRestClient
from ..clients.websocket import HomeAssistantWebSocketClient
from ..errors import (
    AuthorizationError,
    ErrorCode,
    GovernanceError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..providers.native_operational import (
    BACKUP_AGENT_SUPERVISED,
    CONFIG_ENTRY_RELOAD_SERVICE,
    NativeOperationalError,
    NativeOperationalProvider,
    is_config_entry_id,
)
from .. import secret_paths
from ..providers import addon_options, supervisor_addons
from ..providers.addon_options import OptionsRefusal
from ..providers.operational_lifecycle import (
    PROVIDER_ID as LEGACY_LIFECYCLE_PROVIDER_ID,
    OperationalDispatchResult,
    OperationalLifecycleProviderError,
    ReviewedOperationalLifecycleProvider,
)
from ..providers.supervisor_addons import (
    SupervisorAddonClient,
    SupervisorAddonError,
)
from ..providers.supervisor_self import (
    SelfAddonIdentityError,
    SupervisorSelfAddonIdentity,
)
from ..request_context import current_telemetry
from ..sanitization import ReferenceMarkerRegistry, sanitize_untrusted_data
from .config_validation import normalize_configuration_validation
from .operational import BackupAdministrationGateway, OperationalGatewayError


# This is the repository source slug, not an installed Supervisor identity.
# Remote and local repositories prepend an installation-specific repository ID.
ENGINEERING_ADDON_SLUG = "hass_mcp_engineering_beta"
UPSTREAM_PROVIDER_CONTRACT_FIELDS = (
    "provider",
    "server_name",
    "server_version",
    "protocol_version",
    "compatibility_entry_id",
    "catalog_fingerprint",
    "tool_contract_fingerprints",
    "argument_constraints",
)
UPSTREAM_PROVIDER_IDENTITY_FIELDS = (
    "provider",
    "server_name",
    "server_version",
    "protocol_version",
    "compatibility_entry_id",
    "catalog_fingerprint",
)
RELOAD_SERVICES = {
    "automation": ("automation", "reload"),
    "script": ("script", "reload"),
    "input_boolean": ("input_boolean", "reload"),
    "input_number": ("input_number", "reload"),
}
MAX_STATES = 20_000
# Config-entry states after a reload (HA ``ConfigEntryState``): ``loaded`` is
# the verified outcome, these two are transitional, everything else failed.
_ENTRY_PENDING_STATES = frozenset({"setup_in_progress", "setup_retry"})
RESTART_DISRUPTION_PROBE_ATTEMPTS = 15
RESTART_DISRUPTION_PROBE_INTERVAL_SECONDS = 1.0
# HAMCP-644 / D24: the bounded read of Core's own "started" logbook entry.
START_EVIDENCE_MAX_ENTRIES = 2_000
START_EVIDENCE_MAX_MATCHES = 5
RESTART_OUTAGE_ELIGIBILITY_WINDOW_SECONDS = 180.0
_SAFE_IDENTITY = re.compile(r"^[^\x00-\x1f\x7f]{1,160}$")
# Supervisor read failures after a dispatch that leave the outcome open.
_NATIVE_ADDON_PENDING_READS = frozenset(
    {"supervisor_unavailable", "addon_not_found"}
)
# HAMCP-809 (A2): each native state action, the state it asks for, and the
# read-back states that prove it. A plan for a state already reached is
# refused: there is nothing to change.
_ADDON_STATE_ACTIONS = {
    "start_addon": "start",
    "stop_addon": "stop",
}
_ADDON_STATE_EXPECTED = {
    "start": ("started", frozenset({"started", "running"})),
    "stop": ("stopped", frozenset({"stopped"})),
}
# HAMCP-809 (A2 d): an update installs the version Supervisor knows from its
# last store refresh. Engineering never reloads the store, so that version is
# disclosed as of that refresh and checked again before each send.
_ADDON_UPDATE_RELATIONS = frozenset({"newer_available", "not_comparable"})
_ADDON_UPDATE_BACKUP_NAME_PREFIX = "Engineering pre-update"
ADDON_UPDATE_BACKUP_WAIT_SECONDS = 600.0
ADDON_UPDATE_BACKUP_POLL_SECONDS = 5.0
UNBOUND_TARGET_WINDOW_TEXT = (
    "Supervisor installs the latest version it knows when the update is "
    "sent. Engineering checks that this is still the planned version before "
    "the backup and again just before the update, but Supervisor's store "
    "can refresh between that last check and the install, so the installed "
    "version is known only from the read-back."
)
MANUAL_RESTORE_TEXT = (
    "Rollback is manual: restore this add-on from its pre-update backup in "
    "Home Assistant's backup settings. Engineering never restores a backup."
)
# HAMCP-809 (A1 O13): Engineering has no signal for which add-ons Home
# Assistant Core depends on, so every start, stop and options plan says so.
CORE_DEPENDENCY_TEXT = (
    "If Home Assistant Core depends on this add-on, for example as its "
    "database, Core can lose that service while the add-on is stopped or "
    "fails to start. Engineering does not detect which add-ons Core depends "
    "on; check before approving."
)
_CONCLUSIVE_PROVIDER_CONTRACT_FAILURES = frozenset(
    {
        "addon_response_contract_mismatch",
        "catalog_mismatch",
        "provider_held",
        "required_tool_missing",
        "reviewed_contract_mismatch",
        "server_identity_mismatch",
        "unsupported_protocol_version",
        "unsupported_response_contract_model",
        "upstream_version_mismatch",
    }
)


def _parse_aware_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _start_evidence(
    status: str,
    reason: str,
    entries_read: int | None = None,
    match_count: int | None = None,
    started_at: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, "reason": reason}
    if entries_read is not None:
        result["entries_read"] = entries_read
    if match_count is not None:
        result["match_count"] = match_count
    if started_at is not None:
        result["started_at"] = started_at
    return result


class LifecycleGatewayError(RuntimeError):
    """Bounded operation failure carrying authoritative dispatch evidence.

    ``detail`` is a closed options refusal (code, a path O1 allows naming,
    a count, the password-check result); it never holds an option value.
    ``provider`` names the provider that was asked and ``request_made`` says
    whether a request reached it (HAMCP-858); both stay in memory and label
    the failure reply only.
    """

    def __init__(
        self,
        category: str,
        *,
        dispatched: bool = False,
        detail: dict[str, Any] | None = None,
        provider: str | None = None,
        request_made: bool = False,
    ) -> None:
        super().__init__("The governed operational lifecycle request failed.")
        self.category = category
        self.dispatched = dispatched
        self.detail = detail
        self.provider = provider
        self.request_made = request_made


def _supervisor_failure(
    exc: SupervisorAddonError, category: str | None = None
) -> LifecycleGatewayError:
    """One native Supervisor failure, naming Supervisor's client."""

    return LifecycleGatewayError(
        exc.code if category is None else category,
        dispatched=exc.dispatched,
        provider=supervisor_addons.PROVIDER_ID,
        request_made=exc.response_received or exc.dispatched,
    )


def _provider_failure(
    exc: OperationalLifecycleProviderError | NativeOperationalError,
) -> LifecycleGatewayError:
    """One ha-mcp or Core provider failure; only ha-mcp's is named."""

    if not isinstance(exc, OperationalLifecycleProviderError):
        return LifecycleGatewayError(exc.category, dispatched=exc.dispatched)
    telemetry = current_telemetry()
    return LifecycleGatewayError(
        exc.category,
        dispatched=exc.dispatched,
        provider=LEGACY_LIFECYCLE_PROVIDER_ID,
        request_made=(
            telemetry is not None and telemetry.upstream_request_count > 0
        ),
    )


@dataclass(frozen=True)
class NativeAddonDispatchResult:
    """One accepted native Supervisor add-on POST (HAMCP-809)."""

    provider_evidence: dict[str, Any]
    provider_response_received: bool
    response: dict[str, Any]


@dataclass(frozen=True)
class NativeAddonOptionsResult:
    """The one options POST of a set-options apply (O4 step 6).

    ``outcome`` is ``ok``, ``definitive`` (Supervisor's own 4xx refusal) or
    ``ambiguous`` (anything else after the send). ``binding`` holds only
    digests under this process's key and the process identity, never an
    option value.
    """

    provider_evidence: dict[str, Any]
    outcome: str
    provider_response_received: bool
    response: dict[str, Any]
    binding: dict[str, Any]


@dataclass(frozen=True)
class NativeAddonUpdateResult:
    """One add-on update apply: its backup and at most one update POST.

    ``outcome`` is ``update_accepted`` only when Supervisor accepted the
    POST. Otherwise it names where the apply stopped; ``update_sent`` says
    whether the update POST may have reached Supervisor.
    """

    provider_evidence: dict[str, Any]
    outcome: str
    update_sent: bool
    provider_response_received: bool
    backup: dict[str, Any]
    response: dict[str, Any]


class OperationalLifecycleGateway:
    """Combine exact upstream actions with independent Home Assistant reads."""

    def __init__(
        self,
        provider: ReviewedOperationalLifecycleProvider | None,
        rest: HomeAssistantRestClient,
        websocket: HomeAssistantWebSocketClient,
        *,
        configuration_validator: Callable[[], Awaitable[Any]],
        runtime_snapshot: Callable[[], dict[str, Any]],
        process_instance_id: str,
        self_addon_identity_resolver: (
            Callable[[], Awaitable[SupervisorSelfAddonIdentity]] | None
        ) = None,
        sensitive_values: tuple[str, ...] = (),
        native: NativeOperationalProvider | None = None,
        addons: SupervisorAddonClient | None = None,
        addon_backups: BackupAdministrationGateway | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        backup_wait_seconds: float = ADDON_UPDATE_BACKUP_WAIT_SECONDS,
        backup_poll_seconds: float = ADDON_UPDATE_BACKUP_POLL_SECONDS,
    ) -> None:
        # HAMCP-644: reload and Home Assistant restart use ``native`` when it
        # is configured. HAMCP-860: every new add-on restart uses ``addons``
        # (the Supervisor itself) when it is configured, whatever ha-mcp
        # address is set. A plan keeps the provider it was made with: an
        # older plan names the ha-mcp provider and applies through it.
        self.native = native
        self.addons = addons
        self.provider = provider
        self.rest = rest
        self.websocket = websocket
        self.configuration_validator = configuration_validator
        self.runtime_snapshot = runtime_snapshot
        self.process_instance_id = process_instance_id
        self.self_addon_identity_resolver = (
            self_addon_identity_resolver
        )
        self.sensitive_values = sensitive_values
        # HAMCP-809 (A2 d): the add-on update's own backup is read back
        # through Core's backup inventory, waiting on an injected clock.
        self.addon_backups = addon_backups
        self.sleep = sleep
        self.monotonic = monotonic
        self.utcnow = utcnow
        self.backup_wait_seconds = backup_wait_seconds
        self.backup_poll_seconds = backup_poll_seconds

    async def planning_evidence(
        self,
        operation: str,
        target: str,
        *,
        provider: str | None = None,
        changes: Any = None,
        before_validation: Any = None,
    ) -> dict[str, Any]:
        """Baseline evidence for a new plan, or fresh evidence for a plan.

        ``provider`` is the provider a plan was made with; ``None`` plans
        anew. Only ``restart_addon`` has more than one provider.
        ``changes`` is the caller's options change list; only
        ``set_addon_options`` takes it, and only when planning anew.
        ``before_validation`` (options only) sees the read baseline before
        any ``options/validate`` is sent, so a caller's binding check can
        refuse with zero validation requests (A2-R1-07).
        """

        if operation == "set_addon_options":
            return await self._addon_options_planning(
                target, provider, changes, before_validation
            )
        if changes is not None or before_validation is not None:
            raise LifecycleGatewayError("invalid_request")
        if operation == "restart_self_addon":
            return await self._self_addon_restart_planning(target, provider)
        if operation in _ADDON_STATE_ACTIONS:
            return await self._addon_state_planning(
                _ADDON_STATE_ACTIONS[operation], target, provider
            )
        if operation == "update_addon":
            return await self._addon_update_planning(target, provider)
        if operation == "restart_addon" and self._addon_restart_is_native(
            provider
        ):
            return await self._native_addon_restart_planning(target)
        try:
            provider = await self._provider_for(operation).probe(operation)
            provider_evidence = provider.as_dict()
            if operation == "controlled_reload" and is_config_entry_id(target):
                if self.native is None:
                    raise LifecycleGatewayError("provider_unavailable")
                validation = await self.configuration_validation()
                services = await self.read_services()
                if not _service_available(
                    services, "homeassistant", CONFIG_ENTRY_RELOAD_SERVICE
                ):
                    raise LifecycleGatewayError("service_unavailable")
                entry = await self.read_config_entry(target)
                baseline = {
                    "configuration_validation": validation,
                    "service_available": True,
                    "service": f"homeassistant.{CONFIG_ENTRY_RELOAD_SERVICE}",
                    "domain_evidence": _entry_identity(entry),
                    # Informational only: the preflight compares the stable
                    # identity above, never the entry's current state.
                    "entry_state": entry["state"],
                }
            elif operation == "controlled_reload":
                validation = await self.configuration_validation()
                services = await self.read_services()
                domain, service = RELOAD_SERVICES[target]
                if not _service_available(services, domain, service):
                    raise LifecycleGatewayError("service_unavailable")
                baseline = {
                    "configuration_validation": validation,
                    "service_available": True,
                    "service": f"{domain}.{service}",
                    "domain_evidence": await self.read_domain(target),
                }
            elif operation == "restart_addon":
                if self.self_addon_identity_resolver is None:
                    raise LifecycleGatewayError(
                        "self_addon_identity_unavailable"
                    )
                try:
                    self_identity = (
                        await self.self_addon_identity_resolver()
                    )
                except SelfAddonIdentityError:
                    raise LifecycleGatewayError(
                        "self_addon_identity_unavailable"
                    ) from None
                addon = await self._legacy().get_addon(target)
                upstream_identity = addon.get(
                    "upstream_addon_identity"
                )
                target_class = _addon_target_class(
                    target,
                    addon,
                    self_identity,
                    upstream_identity,
                )
                upstream_binding = (
                    _upstream_addon_binding(
                        upstream_identity,
                        provider_contract=provider_evidence,
                        require_provider_contract=True,
                    )
                    if target_class != "engineering_addon"
                    else None
                )
                if (
                    upstream_binding is not None
                    and not _provider_identity_matches(
                        upstream_binding["admission_evidence"],
                        provider_evidence,
                    )
                ):
                    raise LifecycleGatewayError(
                        "upstream_addon_identity_unavailable"
                    )
                baseline = {
                    "addon": _addon_identity(addon),
                    "target_class": target_class,
                    "target_identity": {
                        "requested_slug": target,
                        "resolved_slug": addon.get("slug"),
                        "resolved_name": addon.get("name"),
                        "resolved_version": addon.get("version"),
                        "resolved_repository": addon.get("repository"),
                        "identity_source": (
                            self_identity.as_dict().get(
                                "identity_source"
                            )
                            if target_class == "engineering_addon"
                            else upstream_binding.get(
                                "identity_source"
                            )
                        ),
                        "authoritative_self_match": (
                            target_class == "engineering_addon"
                        ),
                        "authoritative_upstream_match": (
                            target_class == "upstream_ha_mcp_addon"
                        ),
                        "target_class": target_class,
                    },
                    "process_instance_id": self.process_instance_id,
                }
                if upstream_binding is not None:
                    baseline["upstream_addon_identity"] = (
                        upstream_binding
                    )
                if target_class in {
                    "engineering_addon",
                    "upstream_ha_mcp_addon",
                }:
                    baseline["runtime"] = self.runtime_snapshot()
            elif operation == "restart_home_assistant":
                validation = await self.configuration_validation()
                baseline = {
                    "configuration_validation": validation,
                    "home_assistant": await self.read_home_assistant_identity(),
                    "runtime": self.runtime_snapshot(),
                    "process_instance_id": self.process_instance_id,
                }
            else:
                raise LifecycleGatewayError("invalid_request")
        except (OperationalLifecycleProviderError, NativeOperationalError) as exc:
            raise _provider_failure(exc) from None
        return {"provider": provider_evidence, "baseline": baseline}

    def _addon_restart_is_native(self, provider: str | None) -> bool:
        """Route one add-on restart by the plan's provider (HAMCP-809)."""

        if provider == LEGACY_LIFECYCLE_PROVIDER_ID:
            return False
        if provider is None:
            return self.addons is not None
        if provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        return True

    async def _native_addon_target(
        self, target: str
    ) -> SupervisorSelfAddonIdentity:
        """Refuse every target the native slug route must never reach.

        Runs before any Supervisor request: the Engineering add-on (``self``
        in any case, or its own slug) and an unknown self identity.
        """

        if isinstance(target, str) and target.casefold() == "self":
            raise LifecycleGatewayError("self_target_refused")
        self_identity = await self._bound_self_identity()
        if target == self_identity.slug:
            raise LifecycleGatewayError("self_target_refused")
        return self_identity

    async def _bound_self_identity(self) -> SupervisorSelfAddonIdentity:
        """The Engineering add-on's own identity, or fail closed."""

        if self.self_addon_identity_resolver is None:
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        try:
            self_identity = await self.self_addon_identity_resolver()
        except SelfAddonIdentityError:
            raise LifecycleGatewayError(
                "self_addon_identity_unavailable"
            ) from None
        if not isinstance(self_identity, SupervisorSelfAddonIdentity):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        return self_identity

    async def self_addon_restart_target(self, target: Any) -> str | None:
        """The bound own slug when ``target`` names Engineering (D54).

        ``self`` in any case and the bound own slug both name the
        Engineering add-on, whose restart is its own operation over the
        caller-relative route. The served runtime always wires the native
        client; a gateway built without it has no self restart of its own.
        An unknown self identity fails closed: no target can be told apart
        from it.
        """

        if self.addons is None:
            return None
        self_identity = await self._bound_self_identity()
        if (
            isinstance(target, str) and target.casefold() == "self"
        ) or target == self_identity.slug:
            return self_identity.slug
        return None

    async def _bound_self_target(
        self, target: str, provider: str | None
    ) -> SupervisorSelfAddonIdentity:
        """Refuse a self-restart that is not exactly the bound own slug.

        Only the native client restarts Engineering itself; a plan names its
        own slug, never ``self``, so nothing else is ever restarted here.
        """

        if provider is not None and provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._bound_self_identity()
        if target != self_identity.slug:
            raise LifecycleGatewayError("invalid_request")
        return self_identity

    async def _native_addon_record(
        self, target: str, *, versions: bool = False
    ) -> dict[str, Any]:
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        try:
            info = await self.addons.addon_info(target)
        except SupervisorAddonError as exc:
            raise _supervisor_failure(exc) from None
        if versions:
            return _native_update_record(info)
        return _native_record(info)

    async def _self_addon_restart_planning(
        self, target: str, provider: str | None
    ) -> dict[str, Any]:
        self_identity = await self._bound_self_target(target, provider)
        assert self.addons is not None
        try:
            addon = _native_record(await self.addons.self_info())
        except SupervisorAddonError:
            raise LifecycleGatewayError(
                "self_addon_identity_unavailable"
            ) from None
        if not _identity_is_complete(addon) or not _is_bound_self_record(
            addon, self_identity
        ):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        return {
            "provider": supervisor_addons.provider_evidence("self_restart"),
            "baseline": {
                "addon": _addon_identity(addon),
                "target_class": "engineering_addon",
                "target_identity": {
                    "requested_slug": target,
                    "resolved_slug": addon["slug"],
                    "resolved_name": addon["name"],
                    "resolved_version": addon["version"],
                    "resolved_repository": addon["repository"],
                    "identity_source": self_identity.as_dict().get(
                        "identity_source"
                    ),
                    "authoritative_self_match": True,
                    "authoritative_upstream_match": False,
                    "target_class": "engineering_addon",
                },
                "process_instance_id": self.process_instance_id,
                "runtime": self.runtime_snapshot(),
            },
        }

    async def _native_addon_restart_planning(
        self, target: str
    ) -> dict[str, Any]:
        self_identity = await self._native_addon_target(target)
        addon = await self._native_addon_record(target)
        if addon["slug"] != target:
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        if not _identity_is_complete(addon):
            raise LifecycleGatewayError("addon_response_contract_mismatch")
        if _self_lookalike(addon, self_identity):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        return {
            "provider": supervisor_addons.provider_evidence("restart"),
            "baseline": {
                "addon": _addon_identity(addon),
                "target_class": "other_addon",
                "target_identity": {
                    "requested_slug": target,
                    "resolved_slug": addon["slug"],
                    "resolved_name": addon["name"],
                    "resolved_version": addon["version"],
                    "resolved_repository": addon["repository"],
                    "identity_source": "supervisor_addon_info",
                    "authoritative_self_match": False,
                    "authoritative_upstream_match": False,
                    "target_class": "other_addon",
                },
                "process_instance_id": self.process_instance_id,
            },
        }

    async def _addon_state_planning(
        self, action: str, target: str, provider: str | None
    ) -> dict[str, Any]:
        """Plan one native start or stop of another add-on (D53).

        Only the Supervisor client starts or stops an add-on; Engineering
        itself is refused before any request.
        """

        if provider is not None and provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._native_addon_target(target)
        addon = await self._native_addon_record(target)
        if addon["slug"] != target:
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        if _self_lookalike(addon, self_identity):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        expected_state, reached = _ADDON_STATE_EXPECTED[action]
        if addon["state"] in reached:
            raise LifecycleGatewayError("target_state_invalid")
        return {
            "provider": supervisor_addons.provider_evidence(action),
            "baseline": {
                "addon": _addon_identity(addon),
                "expected_state": expected_state,
                "target_class": "other_addon",
                "target_identity": {
                    "requested_slug": target,
                    "resolved_slug": addon["slug"],
                    "resolved_name": addon["name"],
                    "resolved_version": addon["version"],
                    "resolved_repository": addon["repository"],
                    "identity_source": "supervisor_addon_info",
                    "authoritative_self_match": False,
                    "authoritative_upstream_match": False,
                    "target_class": "other_addon",
                },
                "process_instance_id": self.process_instance_id,
            },
        }

    async def _addon_update_planning(
        self, target: str, provider: str | None
    ) -> dict[str, Any]:
        """Plan one native update of another add-on (A2 d).

        The plan binds the installed and latest versions Supervisor reported
        as of its last store refresh; Engineering never reloads the store.
        Only an update Supervisor offers, to a newer or not comparable
        version, is planned; Engineering itself is refused before any
        request.
        """

        if provider is not None and provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._native_addon_target(target)
        addon = await self._native_addon_record(target, versions=True)
        if addon["slug"] != target:
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        if _self_lookalike(addon, self_identity):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        if (
            addon["update_available"] is not True
            or addon["version_relation"] not in _ADDON_UPDATE_RELATIONS
        ):
            raise LifecycleGatewayError("target_state_invalid")
        return {
            "provider": supervisor_addons.provider_evidence("update"),
            "baseline": {
                "addon": _addon_identity(addon),
                "installed_version": addon["version"],
                "latest_version": addon["latest_version"],
                "version_relation": addon["version_relation"],
                "latest_version_source": "supervisor_last_store_refresh",
                "store_freshness": "unknown",
                "unbound_target_window": UNBOUND_TARGET_WINDOW_TEXT,
                "pre_update_backup": _pre_update_backup_contract(target),
                "target_class": "other_addon",
                "target_identity": {
                    "requested_slug": target,
                    "resolved_slug": addon["slug"],
                    "resolved_name": addon["name"],
                    "resolved_version": addon["version"],
                    "resolved_repository": addon["repository"],
                    "identity_source": "supervisor_addon_info",
                    "authoritative_self_match": False,
                    "authoritative_upstream_match": False,
                    "target_class": "other_addon",
                },
                "process_instance_id": self.process_instance_id,
            },
        }

    async def _options_snapshot(
        self,
        target: str,
        self_identity: SupervisorSelfAddonIdentity,
    ) -> tuple[Any, dict[str, Any], addon_options.Classification]:
        """One raw options read, checked and classified (O4 S1/S2, O6).

        The raw options stay in this process; only the classification,
        digests and the record leave it.
        """

        assert self.addons is not None
        try:
            snapshot = await self.addons.options_snapshot(target)
        except SupervisorAddonError as exc:
            raise _supervisor_failure(
                exc, _options_supervisor_code(exc.code)
            ) from None
        addon = _native_record(snapshot)
        if addon["slug"] != target or _self_lookalike(addon, self_identity):
            raise LifecycleGatewayError("self_addon_identity_unavailable")
        try:
            addon_options.check_bounds(snapshot.options, snapshot.schema)
            classification = addon_options.classify(
                target, snapshot.version, snapshot.options, snapshot.schema
            )
        except OptionsRefusal as exc:
            raise LifecycleGatewayError(
                exc.code, detail=exc.as_dict()
            ) from None
        return snapshot, addon, classification

    async def _options_target(
        self, target: str, provider: str | None
    ) -> SupervisorSelfAddonIdentity:
        """Refuse every options target before any options read (O7, O9)."""

        if provider is not None and provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._native_addon_target(target)
        if secret_paths.is_withheld_addon_slug(target):
            raise LifecycleGatewayError("options_target_withheld")
        return self_identity

    async def _addon_options_planning(
        self,
        target: str,
        provider: str | None,
        changes: Any,
        before_validation: Any = None,
    ) -> dict[str, Any]:
        """Plan, or re-read for preflight, one options write (A2 g, h).

        Planning anew (``provider`` is ``None``) runs every O3 check in
        memory and then one ``options/validate`` of the bare candidate.
        Preflight passes the plan's provider and no changes: it re-reads the
        state the plan bound, nothing else, and sends no validate.
        """

        self_identity = await self._options_target(target, provider)
        assert self.addons is not None
        if provider is None:
            if changes is None:
                raise LifecycleGatewayError("invalid_request")
            try:
                allowed = await self.addons.options_role_allowed()
            except SupervisorAddonError as exc:
                raise _supervisor_failure(
                    exc, _options_supervisor_code(exc.code)
                ) from None
            if not allowed:
                raise LifecycleGatewayError("capability_unavailable")
        elif changes is not None or before_validation is not None:
            raise LifecycleGatewayError("invalid_request")
        snapshot, addon, classification = await self._options_snapshot(
            target, self_identity
        )
        baseline: dict[str, Any] = {
            "addon": _addon_identity(addon),
            "options": _options_state(snapshot, classification),
            "target_class": "other_addon",
            "target_identity": {
                "requested_slug": target,
                "resolved_slug": addon["slug"],
                "resolved_name": addon["name"],
                "resolved_version": addon["version"],
                "resolved_repository": addon["repository"],
                "identity_source": "supervisor_addon_info",
                "authoritative_self_match": False,
                "authoritative_upstream_match": False,
                "target_class": "other_addon",
            },
            "process_instance_id": self.process_instance_id,
        }
        evidence = supervisor_addons.provider_evidence("set_addon_options")
        if provider is not None:
            return {"provider": evidence, "baseline": baseline}
        if before_validation is not None:
            # A2-R1-07: a reverse plan's binding is checked against this
            # read before the candidate (or its password) is sent anywhere.
            before_validation(baseline)
        try:
            planned = addon_options.plan_changes(
                target,
                snapshot.version,
                snapshot.options,
                snapshot.schema,
                classification,
                changes,
            )
        except OptionsRefusal as exc:
            raise LifecycleGatewayError(
                exc.code, detail=exc.as_dict()
            ) from None
        try:
            validation = await self.addons.validate_options(
                target, planned.candidate, self_slug=self_identity.slug
            )
        except SupervisorAddonError as exc:
            raise _supervisor_failure(
                exc, _options_supervisor_code(exc.code)
            ) from None
        password_check = addon_options.password_check_result(
            validation.pwned
        )
        planned_changes = [change.as_dict() for change in planned.changes]
        if not validation.valid:
            raise LifecycleGatewayError(
                "supervisor_validation_failed",
                detail={
                    "code": "supervisor_validation_failed",
                    "changed_paths": [
                        change["path"] for change in planned_changes
                    ],
                    "password_check": password_check,
                },
            )
        baseline["options_changes"] = planned_changes
        baseline["password_check"] = password_check
        baseline["disclosures"] = list(addon_options.DISCLOSURES)
        return {"provider": evidence, "baseline": baseline}

    def _provider_for(self, operation: str) -> Any:
        if self.native is not None and operation in {
            "controlled_reload",
            "restart_home_assistant",
        }:
            return self.native
        return self._legacy()

    def _legacy(self) -> ReviewedOperationalLifecycleProvider:
        """The ha-mcp provider: add-on restart and its reads only."""

        if self.provider is None:
            raise LifecycleGatewayError("provider_unavailable")
        return self.provider

    async def configuration_validation(self) -> dict[str, Any]:
        checked_at = datetime.now(timezone.utc).isoformat()
        try:
            raw = await self.configuration_validator()
        except AuthorizationError:
            return {
                "status": "unavailable",
                "checked_at": checked_at,
                "failure_category": "permission_failure",
            }
        except (HomeAssistantUnavailableError, HomeAssistantTimeoutError):
            return {
                "status": "unavailable",
                "checked_at": checked_at,
                "failure_category": "home_assistant_unavailable",
            }
        except HomeAssistantApiError:
            return {
                "status": "failed",
                "checked_at": checked_at,
                "failure_category": "configuration_check_failed",
            }
        except Exception:
            return {
                "status": "failed",
                "checked_at": checked_at,
                "failure_category": "configuration_check_failed",
            }
        # HAMCP-191 D4: one identity record for both bounding passes of this
        # check, so the second keeps the first's markers by identity.
        registry = ReferenceMarkerRegistry()
        status, evidence = normalize_configuration_validation(
            raw, known_secrets=self.sensitive_values, registry=registry
        )
        reason = evidence.get("reason")
        if status == "valid":
            normalized = "valid"
        elif reason in {
            "configuration_invalid",
            "configuration_errors_present",
        }:
            normalized = "invalid"
        else:
            normalized = "failed"
        safe = sanitize_untrusted_data(
            evidence,
            known_secrets=self.sensitive_values,
            max_string=500,
            registry=registry,
        )
        return {
            "status": normalized,
            "checked_at": checked_at,
            "evidence": safe.value if isinstance(safe.value, dict) else {},
        }

    async def dispatch_reload(
        self,
        target: str,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
    ) -> OperationalDispatchResult:
        try:
            return await self._provider_for("controlled_reload").reload(
                target, before_dispatch=before_dispatch
            )
        except (OperationalLifecycleProviderError, NativeOperationalError) as exc:
            raise _provider_failure(exc) from None

    async def dispatch_addon_restart(
        self,
        slug: str,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
        provider: str | None = None,
    ) -> OperationalDispatchResult | NativeAddonDispatchResult:
        """Send the plan's one restart through the plan's own provider."""

        if provider == supervisor_addons.PROVIDER_ID:
            return await self._native_addon_restart(
                slug, before_dispatch=before_dispatch
            )
        if provider != LEGACY_LIFECYCLE_PROVIDER_ID and (
            provider is not None or self.addons is not None
        ):
            raise LifecycleGatewayError("provider_identity_mismatch")
        try:
            return await self._legacy().restart_addon(
                slug, before_dispatch=before_dispatch
            )
        except OperationalLifecycleProviderError as exc:
            raise _provider_failure(exc) from None

    async def _native_addon_restart(
        self,
        slug: str,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
    ) -> NativeAddonDispatchResult:
        return await self._native_addon_dispatch(
            "restart", slug, before_dispatch=before_dispatch
        )

    async def dispatch_addon_state(
        self,
        slug: str,
        *,
        action: str,
        before_dispatch: Callable[[], None | Awaitable[None]],
        provider: str | None = None,
    ) -> NativeAddonDispatchResult:
        """Send the plan's one native start or stop of another add-on."""

        if action not in _ADDON_STATE_EXPECTED:
            raise LifecycleGatewayError("invalid_request")
        if provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        return await self._native_addon_dispatch(
            action, slug, before_dispatch=before_dispatch
        )

    async def _native_addon_dispatch(
        self,
        action: str,
        slug: str,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
    ) -> NativeAddonDispatchResult:
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._native_addon_target(slug)
        try:
            accepted = await self.addons.dispatch(
                action,
                slug,
                self_slug=self_identity.slug,
                before_dispatch=before_dispatch,
            )
        except SupervisorAddonError as exc:
            raise _supervisor_failure(exc) from None
        evidence = supervisor_addons.provider_evidence(action)
        return NativeAddonDispatchResult(
            provider_evidence=evidence,
            provider_response_received=True,
            response={
                "provider": evidence["provider"],
                "provider_operation": evidence["provider_operation"],
                "status": accepted.status,
                "response_evidence_hash": accepted.response_evidence_hash,
            },
        )

    async def dispatch_addon_update(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        before_dispatch: Callable[[], None | Awaitable[None]],
        provider: str | None = None,
    ) -> NativeAddonUpdateResult:
        """Back up exactly this add-on, then send its one update (A2 d).

        Everything that can refuse runs before ``before_dispatch``: the
        target, the planned versions, Core's backup inputs and an idle
        backup manager. Then one add-on-only backup is sent and read back,
        bounded by ``backup_wait_seconds``. Only a verified backup of an
        add-on still at the planned versions leads to the one update POST.
        Nothing is ever retried or restored.
        """

        if provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable")
        self_identity = await self._native_addon_target(slug)
        drift = _addon_update_drift(
            baseline, await self._native_addon_record(slug, versions=True)
        )
        if drift is not None:
            raise LifecycleGatewayError(drift)
        if self.native is None or self.addon_backups is None:
            raise LifecycleGatewayError("provider_unavailable")
        try:
            inputs = await self.native.read_backup_inputs()
        except NativeOperationalError as exc:
            raise LifecycleGatewayError(exc.category) from None
        if inputs.agent_id != BACKUP_AGENT_SUPERVISED:
            # Add-ons exist only behind the Supervisor agent; Engineering
            # never falls back to an unencrypted Supervisor backup.
            raise LifecycleGatewayError("backup_unavailable")
        try:
            inventory = await self.addon_backups.read_inventory()
        except OperationalGatewayError as exc:
            raise LifecycleGatewayError(exc.category) from None
        if inventory.get("operation_state") != "idle":
            raise LifecycleGatewayError("backup_busy")
        baseline_ids = [item["backup_id"] for item in inventory["backups"]]
        name = _pre_update_backup_name(slug)
        backup: dict[str, Any] = {
            "backup_id": None,
            "operation_id": None,
            "name": name,
        }
        intent_recorded = False

        async def record_intent() -> None:
            nonlocal intent_recorded
            prepared = before_dispatch()
            if inspect.isawaitable(prepared):
                await prepared
            intent_recorded = True

        apply_started_at = self.utcnow().isoformat()
        try:
            accepted = await self.native.create_addon_backup(
                name, slug, before_dispatch=record_intent, inputs=inputs
            )
        except NativeOperationalError as exc:
            if not intent_recorded:
                raise LifecycleGatewayError(exc.category) from None
            backup["operation_id"] = exc.operation_id
            # Core may have started a backup it never answered for; only a
            # rejection proves there is none.
            return self._update_stopped(
                "pre_update_backup_failed"
                if exc.category == "operation_rejected"
                else "pre_update_backup_unconfirmed",
                backup,
            )
        backup["operation_id"] = accepted.operation_id
        status, backup_id = await self._await_pre_update_backup(
            name, baseline_ids, apply_started_at, accepted.operation_id
        )
        backup["backup_id"] = backup_id
        if status != "verified":
            return self._update_stopped(
                "pre_update_backup_failed"
                if status == "failed"
                else "pre_update_backup_unconfirmed",
                backup,
            )
        # A2-R1-01: a completed backup can still lack the add-on (Supervisor
        # keeps an archive whose add-on failed) or be unencrypted. Only a
        # protected copy holding this add-on at its installed version lets
        # the update be sent.
        assert backup_id is not None
        try:
            contents = await self.native.read_addon_backup_contents(
                backup_id, slug
            )
        except NativeOperationalError:
            backup["content_check"] = "unreadable"
            return self._update_stopped(
                "pre_update_backup_unconfirmed", backup
            )
        gap = _pre_update_backup_gap(
            contents, baseline.get("installed_version")
        )
        backup["content_check"] = gap or "holds_installed_version"
        if gap is not None:
            return self._update_stopped(
                "pre_update_backup_incomplete", backup
            )
        try:
            drift = _addon_update_drift(
                baseline, await self._native_addon_record(slug, versions=True)
            )
        except LifecycleGatewayError as exc:
            drift = exc.category
        if drift is not None:
            return self._update_stopped(drift, backup)
        evidence = supervisor_addons.provider_evidence("update")
        try:
            sent = await self.addons.dispatch(
                "update", slug, self_slug=self_identity.slug
            )
        except SupervisorAddonError as exc:
            return NativeAddonUpdateResult(
                provider_evidence=evidence,
                outcome=exc.code,
                update_sent=exc.dispatched,
                provider_response_received=exc.response_received,
                backup=backup,
                response={"status": exc.status},
            )
        return NativeAddonUpdateResult(
            provider_evidence=evidence,
            outcome="update_accepted",
            update_sent=True,
            provider_response_received=True,
            backup=backup,
            response={
                "provider": evidence["provider"],
                "provider_operation": evidence["provider_operation"],
                "status": sent.status,
                "response_evidence_hash": sent.response_evidence_hash,
            },
        )

    async def dispatch_addon_options(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        before_dispatch: Callable[[], None | Awaitable[None]],
        provider: str | None = None,
    ) -> NativeAddonOptionsResult:
        """Send the plan's one options POST, built from a fresh read (O4).

        S1 must still be exactly the planned state; the body is S1 with only
        the planned values substituted; S2, read just before the send, must
        equal S1. Every refusal comes before ``before_dispatch``. Nothing is
        resent, and no role read runs here.
        """

        if provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        changes = _planned_option_changes(baseline)
        self_identity = await self._options_target(slug, provider)
        assert self.addons is not None
        first, addon, classification = await self._options_snapshot(
            slug, self_identity
        )
        if not _options_addon_matches(baseline, addon) or not (
            options_state_matches(
                baseline.get("options"),
                _options_state(first, classification),
            )
        ):
            raise LifecycleGatewayError("stale_state")
        body = addon_options.apply_changes(first.options, changes)
        try:
            dropped = addon_options.drops_keys(body, first.schema)
            if dropped:
                raise OptionsRefusal("would_drop_keys", count=dropped)
            addon_options.check_options_bounds(body)
        except OptionsRefusal as exc:
            raise LifecycleGatewayError(
                exc.code, detail=exc.as_dict()
            ) from None
        second, _addon, _classification = await self._options_snapshot(
            slug, self_identity
        )
        before_digest = addon_options.full_digest(first.options)
        if (
            second.version != first.version
            or addon_options.schema_digest(second.schema)
            != addon_options.schema_digest(first.schema)
            or not addon_options.digests_equal(
                addon_options.full_digest(second.options), before_digest
            )
        ):
            raise LifecycleGatewayError("stale_state")
        binding = {
            "s2_full_digest": before_digest,
            "expected_full_digest": addon_options.full_digest(body),
            "process_instance_id": self.process_instance_id,
        }
        evidence = supervisor_addons.provider_evidence("set_addon_options")
        try:
            sent = await self.addons.set_addon_options(
                slug,
                body,
                self_slug=self_identity.slug,
                before_dispatch=before_dispatch,
            )
        except SupervisorAddonError as exc:
            if not exc.dispatched:
                raise _supervisor_failure(
                    exc, _options_supervisor_code(exc.code)
                ) from None
            return NativeAddonOptionsResult(
                provider_evidence=evidence,
                outcome=(
                    "ambiguous"
                    if exc.code == "indeterminate_dispatch"
                    else "definitive"
                ),
                provider_response_received=exc.response_received,
                response={"status": exc.status, "code": exc.code},
                binding=binding,
            )
        return NativeAddonOptionsResult(
            provider_evidence=evidence,
            outcome="ok",
            provider_response_received=True,
            response={
                "provider": evidence["provider"],
                "provider_operation": evidence["provider_operation"],
                "status": sent.status,
                "response_evidence_hash": sent.response_evidence_hash,
            },
            binding=binding,
        )

    def _update_stopped(
        self, outcome: str, backup: dict[str, Any]
    ) -> NativeAddonUpdateResult:
        return NativeAddonUpdateResult(
            provider_evidence=supervisor_addons.provider_evidence("update"),
            outcome=outcome,
            update_sent=False,
            provider_response_received=False,
            backup=backup,
            response={},
        )

    async def _await_pre_update_backup(
        self,
        name: str,
        baseline_ids: list[str],
        apply_started_at: str,
        operation_id: str,
    ) -> tuple[str, str | None]:
        """Wait for the named new backup: verified, failed or pending."""

        assert self.addon_backups is not None
        deadline = self.monotonic() + self.backup_wait_seconds
        while True:
            if self.monotonic() + self.backup_poll_seconds > deadline:
                return "pending", None
            await self.sleep(self.backup_poll_seconds)
            try:
                result = await self.addon_backups.verify_full_backup(
                    requested_name=name,
                    baseline_ids=baseline_ids,
                    apply_started_at=apply_started_at,
                    backup_id=None,
                    operation_id=operation_id,
                )
            except OperationalGatewayError:
                # An unreadable inventory is not an answer; keep waiting.
                continue
            status = result.get("status")
            if status == "verified":
                backup_id = result.get("evidence", {}).get("backup_id")
                if isinstance(backup_id, str) and backup_id:
                    return "verified", backup_id
                return "failed", None
            if status == "failed":
                return "failed", None

    async def dispatch_self_addon_restart(
        self,
        slug: str,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
        planned_process_instance_id: Any,
        provider: str | None = None,
    ) -> NativeAddonDispatchResult:
        """Send the one Engineering self-restart (D54).

        Only ``POST /addons/self/restart`` is ever sent: Supervisor resolves
        it to the calling add-on, so it cannot reach another add-on.
        Read-back proves the restart by a process other than the planned
        one, so only the planned process may send it (A2-R1-02): a process
        change before the send would otherwise read as its restart.
        """

        if provider != supervisor_addons.PROVIDER_ID:
            raise LifecycleGatewayError("provider_identity_mismatch")
        if (
            not isinstance(planned_process_instance_id, str)
            or planned_process_instance_id != self.process_instance_id
        ):
            raise LifecycleGatewayError("stale_baseline")
        self_identity = await self._bound_self_target(slug, provider)
        assert self.addons is not None
        try:
            accepted = await self.addons.restart_self(
                expected_slug=self_identity.slug,
                before_dispatch=before_dispatch,
            )
        except SupervisorAddonError as exc:
            raise _supervisor_failure(exc) from None
        evidence = supervisor_addons.provider_evidence("self_restart")
        return NativeAddonDispatchResult(
            provider_evidence=evidence,
            provider_response_received=True,
            response={
                "provider": evidence["provider"],
                "provider_operation": evidence["provider_operation"],
                "status": accepted.status,
                "response_evidence_hash": accepted.response_evidence_hash,
            },
        )

    async def dispatch_home_assistant_restart(
        self,
        *,
        before_dispatch: Callable[[], None | Awaitable[None]],
    ) -> OperationalDispatchResult:
        try:
            return await self._provider_for(
                "restart_home_assistant"
            ).restart_home_assistant(before_dispatch=before_dispatch)
        except (OperationalLifecycleProviderError, NativeOperationalError) as exc:
            raise _provider_failure(exc) from None

    async def verify_config_entry_reload(self, target: str) -> dict[str, Any]:
        validation = await self.configuration_validation()
        if validation.get("status") != "valid":
            return {
                "status": (
                    "pending"
                    if validation.get("status") == "unavailable"
                    else "failed"
                ),
                "mismatch_fields": ["configuration_validation"],
                "evidence": {
                    "configuration_validation": validation,
                    "redispatch_performed": False,
                },
            }
        try:
            entry = await self.read_config_entry(target)
        except LifecycleGatewayError as exc:
            if exc.category in {"resource_not_found", "invalid_response"}:
                return {
                    "status": "failed",
                    "mismatch_fields": ["config_entry"],
                    "evidence": {
                        "failure_category": exc.category,
                        "redispatch_performed": False,
                    },
                }
            raise
        state = entry["state"]
        if state == "loaded":
            status, mismatch = "verified", []
        elif state in _ENTRY_PENDING_STATES:
            status, mismatch = "pending", ["config_entry_state"]
        else:
            status, mismatch = "failed", ["config_entry_state"]
        return {
            "status": status,
            "mismatch_fields": mismatch,
            "evidence": {
                "configuration_validation": validation,
                "service": f"homeassistant.{CONFIG_ENTRY_RELOAD_SERVICE}",
                "service_available": True,
                "domain_evidence": _entry_identity(entry),
                "entry_state": state,
                "home_assistant_connected": True,
                "redispatch_performed": False,
            },
        }

    async def verify_reload(self, target: str) -> dict[str, Any]:
        if is_config_entry_id(target):
            return await self.verify_config_entry_reload(target)
        validation = await self.configuration_validation()
        if validation.get("status") != "valid":
            return {
                "status": (
                    "pending"
                    if validation.get("status") == "unavailable"
                    else "failed"
                ),
                "mismatch_fields": ["configuration_validation"],
                "evidence": {
                    "configuration_validation": validation,
                    "redispatch_performed": False,
                },
            }
        services = await self.read_services()
        domain, service = RELOAD_SERVICES[target]
        if not _service_available(services, domain, service):
            return {
                "status": "failed",
                "mismatch_fields": ["reload_service"],
                "evidence": {
                    "configuration_validation": validation,
                    "redispatch_performed": False,
                },
            }
        domain_evidence = await self.read_domain(target)
        return {
            "status": "verified",
            "mismatch_fields": [],
            "evidence": {
                "configuration_validation": validation,
                "service": f"{domain}.{service}",
                "service_available": True,
                "domain_evidence": domain_evidence,
                "home_assistant_connected": True,
                "redispatch_performed": False,
            },
        }

    async def verify_addon_restart(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        provider_response_received: bool,
        provider_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        if (
            isinstance(provider_evidence, dict)
            and provider_evidence.get("provider")
            == supervisor_addons.PROVIDER_ID
        ):
            try:
                addon = await self._native_addon_record(slug)
            except LifecycleGatewayError as exc:
                if exc.category in _NATIVE_ADDON_PENDING_READS:
                    return {
                        "status": "pending",
                        "mismatch_fields": ["addon_unavailable"],
                        "evidence": {
                            "failure_category": exc.category,
                            "redispatch_performed": False,
                        },
                    }
                raise LifecycleGatewayError(
                    exc.category, dispatched=True
                ) from None
            if not _identities_are_complete(baseline, addon):
                return _identity_unproven_result()
            if baseline.get("target_class") != "other_addon":
                return {
                    "status": "failed",
                    "mismatch_fields": ["addon_identity"],
                    "evidence": {
                        "addon": _addon_identity(addon),
                        "redispatch_performed": False,
                    },
                }
            return await self._addon_restart_outcome(
                addon,
                baseline=baseline,
                provider_response_received=provider_response_received,
                provider_evidence=provider_evidence,
            )
        try:
            addon = await self._legacy().get_addon(slug)
        except OperationalLifecycleProviderError as exc:
            if exc.category in {
                "provider_timeout",
                "provider_unavailable",
                "addon_not_found",
                "resource_not_found",
            }:
                return {
                    "status": "pending",
                    "mismatch_fields": ["addon_unavailable"],
                    "evidence": {
                        "failure_category": exc.category,
                        "redispatch_performed": False,
                    },
                }
            if exc.category in _CONCLUSIVE_PROVIDER_CONTRACT_FAILURES:
                return _upstream_binding_verification_result(
                    "failed",
                    identity_status="provider_contract_mismatch",
                    failure_category=exc.category,
                )
            raise LifecycleGatewayError(
                exc.category, dispatched=True
            ) from None
        return await self._addon_restart_outcome(
            addon,
            baseline=baseline,
            provider_response_received=provider_response_received,
            provider_evidence=provider_evidence,
        )

    async def verify_addon_state(
        self,
        slug: str,
        *,
        action: str,
        baseline: dict[str, Any],
        provider_response_received: bool,
        provider_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """Read back one native start or stop, never sending again.

        The state the plan asked for is verified; a state not yet reached is
        pending; a changed add-on, or a baseline for another class or state,
        is failed.
        """

        if action not in _ADDON_STATE_EXPECTED:
            raise LifecycleGatewayError("invalid_request", dispatched=True)
        try:
            addon = await self._native_addon_record(slug)
        except LifecycleGatewayError as exc:
            if exc.category in _NATIVE_ADDON_PENDING_READS:
                return {
                    "status": "pending",
                    "mismatch_fields": ["addon_unavailable"],
                    "evidence": {
                        "failure_category": exc.category,
                        "redispatch_performed": False,
                    },
                }
            raise LifecycleGatewayError(
                exc.category, dispatched=True
            ) from None
        current = _addon_identity(addon)
        expected_state, reached = _ADDON_STATE_EXPECTED[action]
        planned = baseline.get("addon")
        if (
            baseline.get("target_class") != "other_addon"
            or baseline.get("expected_state") != expected_state
            or not isinstance(planned, dict)
            or any(
                current.get(field) != planned.get(field)
                for field in ("slug", "name", "version")
            )
        ):
            return {
                "status": "failed",
                "mismatch_fields": ["addon_identity"],
                "evidence": {
                    "addon": current,
                    "redispatch_performed": False,
                },
            }
        if current.get("state") not in reached:
            return {
                "status": "pending",
                "mismatch_fields": ["addon_state"],
                "evidence": {
                    "addon": current,
                    "expected_state": expected_state,
                    "redispatch_performed": False,
                },
            }
        return {
            "status": "verified",
            "mismatch_fields": [],
            "evidence": {
                "addon": current,
                "target_class": "other_addon",
                "expected_state": expected_state,
                "provider_response_received": provider_response_received,
                "version_unchanged": True,
                "redispatch_performed": False,
            },
        }

    async def verify_addon_update(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        provider_response_received: bool,
        backup_id: str | None,
        update_sent: bool = True,
    ) -> dict[str, Any]:
        """Read back one update from four versions, never sending again.

        Planned installed and latest against current installed and latest:
        each mismatch class has its own outcome. An apply that stopped
        before the update POST fails as ``update_not_sent`` whatever the
        versions read. Rollback is manual.
        """

        try:
            addon = await self._native_addon_record(slug, versions=True)
        except LifecycleGatewayError as exc:
            if exc.category in _NATIVE_ADDON_PENDING_READS:
                return {
                    "status": "pending",
                    "mismatch_fields": ["addon_unavailable"],
                    "evidence": {
                        "failure_category": exc.category,
                        "pre_update_backup_id": backup_id,
                        "rollback": MANUAL_RESTORE_TEXT,
                        "redispatch_performed": False,
                    },
                }
            raise LifecycleGatewayError(
                exc.category, dispatched=True
            ) from None
        planned_installed = baseline.get("installed_version")
        planned_latest = baseline.get("latest_version")
        installed = addon["version"]
        latest = addon["latest_version"]
        planned = baseline.get("addon")
        if not update_sent:
            outcome, status, mismatch = "update_not_sent", "failed", [
                "update_not_sent"
            ]
        elif (
            baseline.get("target_class") != "other_addon"
            or not isinstance(planned, dict)
            or not isinstance(planned_installed, str)
            or not isinstance(planned_latest, str)
            or any(
                addon.get(field) != planned.get(field)
                for field in ("slug", "name")
            )
        ):
            outcome, status, mismatch = "addon_changed", "failed", [
                "addon_identity"
            ]
        elif installed == planned_latest:
            outcome = (
                "updated" if latest == planned_latest else "updated_store_moved"
            )
            status, mismatch = "verified", []
        elif installed == planned_installed:
            outcome = (
                "unchanged_store_moved"
                if latest != planned_latest
                else "unchanged"
                if provider_response_received
                else "unchanged_unconfirmed"
            )
            # Without Supervisor's answer the update may still be running.
            status = "failed" if provider_response_received else "pending"
            mismatch = ["installed_version_unchanged"]
            if latest != planned_latest:
                mismatch.append("latest_version_changed")
        else:
            outcome, status, mismatch = "other_version", "failed", [
                "installed_version_unexpected"
            ]
        evidence: dict[str, Any] = {
            "outcome_class": outcome,
            "addon": _addon_identity(addon),
            "target_class": "other_addon",
            "read_back": {
                "plan_installed": planned_installed,
                "plan_latest": planned_latest,
                "post_installed": installed,
                "post_latest": latest,
            },
            "store_latest_moved": latest != planned_latest,
            "latest_version_source": "supervisor_last_store_refresh",
            "pre_update_backup_id": backup_id,
            "unbound_target_window": UNBOUND_TARGET_WINDOW_TEXT,
            "provider_response_received": provider_response_received,
            "update_sent": update_sent,
            "redispatch_performed": False,
        }
        if status != "verified":
            evidence["rollback"] = MANUAL_RESTORE_TEXT
        return {"status": status, "mismatch_fields": mismatch, "evidence": evidence}

    async def verify_addon_options(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        outcome: str,
        binding: dict[str, Any],
    ) -> dict[str, Any]:
        """Read one options write back (O6), never sending again.

        Digests are keyed per process: after a restart nothing can be
        compared, so the outcome is unknown. Only Supervisor's ok answer and
        an S3 equal to the sent body verify; a rollback descriptor (O8) is
        offered only when the changed paths can be put back exactly.
        """

        evidence: dict[str, Any] = {
            "options_outcome": outcome,
            "target_class": "other_addon",
            "redispatch_performed": False,
            "rollback_note": addon_options.ROLLBACK_SPLIT_TEXT,
        }
        if (
            not isinstance(binding, dict)
            or binding.get("process_instance_id") != self.process_instance_id
        ):
            evidence["outcome_class"] = "unknown_state"
            return {
                "status": "failed",
                "mismatch_fields": ["process_restarted"],
                "evidence": evidence,
            }
        try:
            self_identity = await self._bound_self_identity()
            third, addon, classification = await self._options_snapshot(
                slug, self_identity
            )
        except LifecycleGatewayError as exc:
            evidence["failure_category"] = exc.category
            if exc.category in _NATIVE_ADDON_PENDING_READS:
                return {
                    "status": "pending",
                    "mismatch_fields": ["addon_unavailable"],
                    "evidence": evidence,
                }
            evidence["outcome_class"] = "unknown_state"
            return {
                "status": "failed",
                "mismatch_fields": ["read_back_unavailable"],
                "evidence": evidence,
            }
        planned = baseline.get("options")
        planned = planned if isinstance(planned, dict) else {}
        evidence["addon"] = _addon_identity(addon)
        current = addon_options.full_digest(third.options)
        same_frame = (
            _options_addon_matches(baseline, addon)
            and third.version == planned.get("installed_version")
            and addon_options.schema_digest(third.schema)
            == planned.get("schema_digest")
        )
        matches_sent = same_frame and addon_options.digests_equal(
            current, binding.get("expected_full_digest")
        )
        matches_before = same_frame and addon_options.digests_equal(
            current, binding.get("s2_full_digest")
        )
        if outcome == "ambiguous":
            evidence["outcome_class"] = "unknown_state"
            evidence["advisory"] = {
                "read_back_matches_sent_body": matches_sent,
                "read_back_matches_prior_options": matches_before,
            }
            return {
                "status": "failed",
                "mismatch_fields": ["dispatch_outcome_unknown"],
                "evidence": evidence,
            }
        if outcome == "definitive":
            if matches_before:
                evidence["outcome_class"] = "not_applied"
                mismatch = ["supervisor_refused"]
            else:
                # O6 4 (A2-R1-08): a refusal whose read-back differs from S2,
                # so the differences are named against S2. No rollback
                # descriptor: O8 needs an ok POST.
                evidence["outcome_class"] = "readback_mismatch"
                evidence["mismatch"] = _options_mismatch(planned, [], classification)
                mismatch = ["options_changed_after_refusal"]
            return {
                "status": "failed",
                "mismatch_fields": mismatch,
                "evidence": evidence,
            }
        if outcome != "ok":
            raise LifecycleGatewayError("invalid_request", dispatched=True)
        changes = _planned_option_changes(baseline)
        if matches_sent:
            evidence["outcome_class"] = "applied"
            status, mismatch = "verified", []
        else:
            evidence["outcome_class"] = "readback_mismatch"
            evidence["mismatch"] = _options_mismatch(
                planned, changes, classification
            )
            status, mismatch = "failed", ["options_readback_mismatch"]
        descriptor = _options_rollback_descriptor(
            slug,
            planned,
            changes,
            binding,
            third,
            classification,
            same_frame=same_frame,
            process_instance_id=self.process_instance_id,
        )
        evidence["rollback_descriptor"] = descriptor
        return {"status": status, "mismatch_fields": mismatch, "evidence": evidence}

    async def verify_self_addon_restart(
        self,
        slug: str,
        *,
        baseline: dict[str, Any],
        provider_response_received: bool,
        provider_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """Read back the Engineering add-on after its own restart (D54).

        Only a changed process with its runtime restored proves the restart,
        so the same process stays pending and a later process settles the
        plan from the persisted baseline, never by sending again.
        """

        if self.addons is None:
            raise LifecycleGatewayError("provider_unavailable", dispatched=True)
        try:
            addon = _native_record(await self.addons.self_info())
        except SupervisorAddonError:
            return {
                "status": "pending",
                "mismatch_fields": ["addon_unavailable"],
                "evidence": {
                    "failure_category": "self_addon_identity_unavailable",
                    "redispatch_performed": False,
                },
            }
        if not _identities_are_complete(baseline, addon):
            return _identity_unproven_result()
        if (
            baseline.get("target_class") != "engineering_addon"
            or addon["slug"] != slug
        ):
            return {
                "status": "failed",
                "mismatch_fields": ["addon_identity"],
                "evidence": {
                    "addon": _addon_identity(addon),
                    "redispatch_performed": False,
                },
            }
        return await self._addon_restart_outcome(
            addon,
            baseline=baseline,
            provider_response_received=provider_response_received,
            provider_evidence=provider_evidence,
        )

    async def _addon_restart_outcome(
        self,
        addon: dict[str, Any],
        *,
        baseline: dict[str, Any],
        provider_response_received: bool,
        provider_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        """Judge one read-back add-on against the plan's baseline."""

        current = _addon_identity(addon)
        expected = baseline.get("addon")
        if not isinstance(expected, dict) or any(
            current.get(field) != expected.get(field)
            for field in ("slug", "name", "version")
        ):
            return {
                "status": "failed",
                "mismatch_fields": ["addon_identity"],
                "evidence": {
                    "addon": current,
                    "redispatch_performed": False,
                },
            }
        if current.get("state") not in {"started", "running"}:
            return {
                "status": "pending",
                "mismatch_fields": ["addon_running_state"],
                "evidence": {
                    "addon": current,
                    "redispatch_performed": False,
                },
            }
        target_class = baseline.get("target_class")
        process_restarted = (
            target_class == "engineering_addon"
            and baseline.get("process_instance_id")
            != self.process_instance_id
        )
        restart_proof: str | None = None
        observed_runtime = self.runtime_snapshot()
        runtime = (
            observed_runtime
            if isinstance(observed_runtime, dict)
            else {}
        )
        if target_class == "engineering_addon":
            planned_runtime = baseline.get("runtime")
            runtime_ready = _engineering_runtime_ready(
                planned_runtime, runtime
            )
            if not runtime_ready:
                return {
                    "status": "pending",
                    "mismatch_fields": ["engineering_runtime"],
                    "evidence": {
                        "addon": current,
                        "target_class": target_class,
                        "process_instance_changed": process_restarted,
                        "runtime_identity_available": _runtime_identity_available(
                            runtime
                        ),
                        "governance_storage_healthy": (
                            runtime.get("governance_storage_status")
                            == "healthy"
                        ),
                        "audit_continuity_available": (
                            runtime.get("audit_storage_status")
                            == "healthy"
                            and runtime.get("audit_write_failures") == 0
                        ),
                        "redispatch_performed": False,
                    },
                }
            if process_restarted:
                restart_proof = "process_identity"
        if target_class == "upstream_ha_mcp_addon":
            planned_identity = baseline.get(
                "upstream_addon_identity"
            )
            try:
                planned_binding = _upstream_addon_binding(
                    planned_identity,
                    require_provider_contract=True,
                )
            except LifecycleGatewayError:
                return _upstream_binding_verification_result(
                    "failed",
                    identity_status="baseline_incomplete",
                )
            fresh_identity = addon.get("upstream_addon_identity")
            if not isinstance(fresh_identity, dict):
                return _upstream_binding_verification_result(
                    "pending",
                    identity_status="fresh_evidence_unavailable",
                )
            fresh_status = fresh_identity.get("status")
            if fresh_status != "bound":
                conclusive = _upstream_binding_failure_is_conclusive(
                    planned_binding,
                    fresh_identity,
                )
                return _upstream_binding_verification_result(
                    "failed" if conclusive else "pending",
                    identity_status=(
                        fresh_status
                        if isinstance(fresh_status, str)
                        else "fresh_evidence_unavailable"
                    ),
                )
            try:
                admitted = await self._legacy().probe("restart_addon")
            except OperationalLifecycleProviderError as exc:
                if exc.category in _CONCLUSIVE_PROVIDER_CONTRACT_FAILURES:
                    return _upstream_binding_verification_result(
                        "failed",
                        identity_status="provider_contract_mismatch",
                        failure_category=exc.category,
                    )
                return {
                    "status": "pending",
                    "mismatch_fields": ["upstream_readmission"],
                    "evidence": {
                        "failure_category": exc.category,
                        "redispatch_performed": False,
                    },
                }
            admitted_evidence = admitted.as_dict()
            try:
                fresh_binding = _upstream_addon_binding(
                    fresh_identity,
                    provider_contract=admitted_evidence,
                    require_provider_contract=True,
                )
            except LifecycleGatewayError:
                return _upstream_binding_verification_result(
                    "failed",
                    identity_status="fresh_evidence_conflicting",
                )
            if fresh_binding != planned_binding:
                return _upstream_binding_verification_result(
                    "failed",
                    identity_status="binding_mismatch",
                )
            if _upstream_readmission_matches(
                provider_evidence,
                admitted_evidence,
                runtime,
            ):
                restart_proof = "upstream_readmission"
        elif (
            target_class == "other_addon"
            and provider_response_received
        ):
            restart_proof = "provider_acknowledgement"
        if restart_proof is None:
            return {
                "status": "pending",
                "mismatch_fields": ["restart_evidence"],
                "evidence": {
                    "addon": current,
                    "target_class": target_class,
                    "provider_response_received": (
                        provider_response_received
                    ),
                    "process_instance_changed": process_restarted,
                    "redispatch_performed": False,
                },
            }
        return {
            "status": "verified",
            "mismatch_fields": [],
            "evidence": {
                "addon": current,
                "target_class": target_class,
                "restart_proof": restart_proof,
                "provider_response_received": provider_response_received,
                "process_instance_changed": process_restarted,
                "version_unchanged": current.get("version")
                == expected.get("version"),
                "running": True,
                "redispatch_performed": False,
            },
        }

    async def verify_home_assistant_restart(
        self,
        *,
        baseline: dict[str, Any],
        restart_dispatch_confirmed: bool,
        authoritative_outage_observed: bool,
        outage_observation_window_open: bool,
        outage_observation_deadline: str | None,
        restart_window_start: str | None = None,
    ) -> dict[str, Any]:
        if (
            not authoritative_outage_observed
            and outage_observation_window_open
        ):
            try:
                disruption = (
                    await self._observe_home_assistant_disruption(
                        outage_observation_deadline
                    )
                )
            except LifecycleGatewayError as exc:
                return {
                    "status": "pending",
                    "mismatch_fields": ["home_assistant_recovery"],
                    "evidence": {
                        "failure_category": exc.category,
                        "redispatch_performed": False,
                    },
                }
            if disruption is not None:
                disruption_category, observed_at = disruption
                return {
                    "status": "pending",
                    "mismatch_fields": ["home_assistant_recovery"],
                    "evidence": {
                        "outage_observed": True,
                        "home_assistant_core_unavailable": True,
                        "failure_category": disruption_category,
                        "outage_observed_at": observed_at,
                        "restart_evidence_sources": [
                            "home_assistant_core_connection_probe"
                        ],
                        "expected_disruption_observed": True,
                        "restart_dispatch_confirmed": (
                            restart_dispatch_confirmed
                        ),
                        "redispatch_performed": False,
                    },
                }
        try:
            identity = await self.read_home_assistant_identity()
        except LifecycleGatewayError as exc:
            evidence: dict[str, Any] = {
                "failure_category": exc.category,
                "redispatch_performed": False,
            }
            observed_at = datetime.now(timezone.utc)
            deadline = _parse_aware_timestamp(
                outage_observation_deadline
            )
            if (
                exc.category
                in {"provider_timeout", "provider_unavailable"}
                and deadline is not None
                and observed_at <= deadline
            ):
                evidence.update(
                    {
                        "outage_observed": True,
                        "home_assistant_core_unavailable": True,
                        "outage_observed_at": observed_at.isoformat(),
                        "restart_evidence_sources": [
                            "home_assistant_core_connection_probe"
                        ],
                        "expected_disruption_observed": True,
                    }
                )
            return {
                "status": "pending",
                "mismatch_fields": ["home_assistant_recovery"],
                "evidence": evidence,
            }
        reconnected_at = (
            datetime.now(timezone.utc).isoformat()
            if authoritative_outage_observed
            else None
        )
        try:
            provider = await self._provider_for(
                "restart_home_assistant"
            ).probe("restart_home_assistant")
        except (OperationalLifecycleProviderError, NativeOperationalError) as exc:
            evidence = {
                "failure_category": exc.category,
                "home_assistant_reconnected": (
                    authoritative_outage_observed
                ),
                "restart_evidence_sources": (
                    ["home_assistant_core_reconnected"]
                    if authoritative_outage_observed
                    else []
                ),
                "redispatch_performed": False,
            }
            if reconnected_at is not None:
                evidence["reconnected_at"] = reconnected_at
            return {
                "status": "pending",
                "mismatch_fields": ["upstream_admission"],
                "evidence": evidence,
            }
        validation = await self.configuration_validation()
        runtime = self.runtime_snapshot()
        expected_identity = baseline.get("home_assistant")
        mismatch: list[str] = []
        identity_unchanged = isinstance(expected_identity, dict) and not any(
            identity.get(field) != expected_identity.get(field)
            for field in ("location_name", "version")
        )
        if not identity_unchanged:
            mismatch.append("home_assistant_identity")
        configuration_valid = validation.get("status") == "valid"
        if not configuration_valid:
            mismatch.append("configuration_validation")
        start_evidence: dict[str, Any] = {
            "status": "unverified",
            "reason": "not_requested",
        }
        if restart_dispatch_confirmed and authoritative_outage_observed:
            start_evidence = await self._restart_start_evidence(
                restart_window_start, outage_observation_deadline
            )
        if start_evidence["status"] != "found":
            mismatch.append("restart_evidence")
        expected_runtime = baseline.get("runtime")
        # The registered and delegated counts derive from the upstream
        # catalog; a native restart compares only Engineering-owned identity
        # (R3).  ``restart_addon`` keeps its exact gate elsewhere.
        if not isinstance(expected_runtime, dict) or any(
            runtime.get(field) != expected_runtime.get(field)
            for field in (
                "server_version",
                "build_sha",
                "engineering_tool_count",
            )
        ):
            mismatch.append("engineering_runtime")
        runtime_checks = {
            "governance_storage_status": runtime.get(
                "governance_storage_status"
            ),
            "audit_storage_status": runtime.get("audit_storage_status"),
            "dependency_index_state": runtime.get("dependency_index_state"),
            "dependency_prewarm_state": runtime.get(
                "dependency_prewarm_state"
            ),
            "governance_plan_count": runtime.get(
                "governance_plan_count"
            ),
            "audit_write_failures": runtime.get(
                "audit_write_failures"
            ),
            "fallback_count": runtime.get("fallback_count"),
        }
        # A native restart reads no ha-mcp version, catalog or admission
        # state (R3); an unrelated upstream change cannot hold it pending.
        if runtime_checks["governance_storage_status"] != "healthy":
            mismatch.append("governance_storage")
        if runtime_checks["audit_storage_status"] != "healthy":
            mismatch.append("audit_storage")
        planned_runtime = baseline.get("runtime", {})
        if (
            not isinstance(runtime_checks["governance_plan_count"], int)
            or runtime_checks["governance_plan_count"]
            < int(planned_runtime.get("governance_plan_count") or 0)
        ):
            mismatch.append("governance_persistence")
        if runtime_checks["audit_write_failures"] != 0:
            mismatch.append("audit_continuity")
        if (
            runtime_checks["dependency_index_state"]
            not in {
                "valid",
                "stale_refreshing",
                "stale_available",
                "refresh_failed_stale_available",
            }
            or runtime_checks["dependency_prewarm_state"] != "complete"
        ):
            mismatch.append("dependency_index_recovery")
        if runtime_checks["fallback_count"] not in {0, None}:
            mismatch.append("fallback")
        return {
            "status": "verified" if not mismatch else "pending",
            "mismatch_fields": mismatch,
            "evidence": {
                "home_assistant": identity,
                "configuration_validation": validation,
                "engineering_runtime": runtime,
                "upstream": provider.as_dict(),
                "restart_dispatch_confirmed": (
                    restart_dispatch_confirmed
                ),
                "outage_observed": authoritative_outage_observed,
                "expected_disruption_observed": (
                    authoritative_outage_observed
                ),
                "home_assistant_reconnected": (
                    authoritative_outage_observed
                ),
                **(
                    {"reconnected_at": reconnected_at}
                    if reconnected_at is not None
                    else {}
                ),
                "home_assistant_identity_unchanged": identity_unchanged,
                "post_restart_configuration_valid": configuration_valid,
                "restart_start_evidence": start_evidence,
                "restart_evidence_sources": (
                    [
                        "home_assistant_core_reconnected",
                        *(
                            ["home_assistant_start_logbook_entry"]
                            if start_evidence["status"] == "found"
                            else []
                        ),
                    ]
                    if authoritative_outage_observed
                    else []
                ),
                "runtime_checks": runtime_checks,
                "redispatch_performed": False,
            },
        }

    async def _observe_home_assistant_disruption(
        self, outage_observation_deadline: str | None
    ) -> tuple[str, str] | None:
        """Boundedly require a real disconnect before restart verification."""

        deadline = _parse_aware_timestamp(outage_observation_deadline)
        if deadline is None:
            return None
        for attempt in range(RESTART_DISRUPTION_PROBE_ATTEMPTS):
            if datetime.now(timezone.utc) > deadline:
                return None
            try:
                await self.read_home_assistant_identity()
            except LifecycleGatewayError as exc:
                observed_at = datetime.now(timezone.utc)
                if exc.category in {
                    "provider_timeout",
                    "provider_unavailable",
                } and observed_at <= deadline:
                    return exc.category, observed_at.isoformat()
                raise
            if attempt + 1 < RESTART_DISRUPTION_PROBE_ATTEMPTS:
                if datetime.now(timezone.utc) >= deadline:
                    return None
                await asyncio.sleep(
                    RESTART_DISRUPTION_PROBE_INTERVAL_SECONDS
                )
        return None

    async def read_services(self) -> dict[str, Any]:
        try:
            raw = await self.websocket.command({"type": "get_services"})
        except AuthorizationError:
            raise LifecycleGatewayError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise LifecycleGatewayError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise LifecycleGatewayError("provider_unavailable") from None
        except HomeAssistantApiError:
            raise LifecycleGatewayError("provider_error") from None
        if not isinstance(raw, dict) or len(raw) > 2_000:
            raise LifecycleGatewayError("invalid_response")
        return raw

    async def read_config_entry(self, entry_id: str) -> dict[str, Any]:
        """Read one exact config entry; refuse unknown, disabled, ignored.

        The result carries the stable identity plus the current state; a
        disabled or ignored entry is refused here so no reload is planned or
        dispatched for it.
        """

        try:
            raw = await self.websocket.command(
                {"type": "config_entries/get_single", "entry_id": entry_id}
            )
        except AuthorizationError:
            raise LifecycleGatewayError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise LifecycleGatewayError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise LifecycleGatewayError("provider_unavailable") from None
        except HomeAssistantApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            if details.get("status") == 404 or details.get("code") == "not_found":
                raise LifecycleGatewayError("resource_not_found") from None
            raise LifecycleGatewayError("provider_error") from None
        entry = raw.get("config_entry") if isinstance(raw, dict) else None
        if (
            not isinstance(entry, dict)
            or entry.get("entry_id") != entry_id
            or not isinstance(entry.get("domain"), str)
            or not _SAFE_IDENTITY.fullmatch(entry["domain"])
            or not isinstance(entry.get("state"), str)
            or not _SAFE_IDENTITY.fullmatch(entry["state"])
            or not isinstance(entry.get("source"), str)
            or not _SAFE_IDENTITY.fullmatch(entry["source"])
        ):
            raise LifecycleGatewayError("invalid_response")
        if entry.get("disabled_by") is not None:
            raise LifecycleGatewayError("invalid_request")
        if entry["source"] == "ignore":
            raise LifecycleGatewayError("invalid_request")
        return {
            "entry_id": entry_id,
            "domain": entry["domain"],
            "source": entry["source"],
            "state": entry["state"],
        }

    async def read_domain(self, target: str) -> dict[str, Any]:
        try:
            raw = await self.websocket.command({"type": "get_states"})
        except AuthorizationError:
            raise LifecycleGatewayError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise LifecycleGatewayError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise LifecycleGatewayError("provider_unavailable") from None
        except HomeAssistantApiError:
            raise LifecycleGatewayError("provider_error") from None
        if not isinstance(raw, list) or len(raw) > MAX_STATES:
            raise LifecycleGatewayError("invalid_response")
        prefix = f"{target}."
        matching = [
            item
            for item in raw
            if isinstance(item, dict)
            and isinstance(item.get("entity_id"), str)
            and item["entity_id"].startswith(prefix)
        ]
        return {
            "domain": target,
            "state_inventory_readable": True,
            "matching_entity_count": len(matching),
        }

    async def read_home_assistant_identity(self) -> dict[str, Any]:
        try:
            raw = await self.rest.request("GET", rest_path("/config"))
        except AuthorizationError:
            raise LifecycleGatewayError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise LifecycleGatewayError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise LifecycleGatewayError("provider_unavailable") from None
        except HomeAssistantApiError as exc:
            if exc.details.get("status") in {502, 503, 504}:
                raise LifecycleGatewayError(
                    "provider_unavailable"
                ) from None
            raise LifecycleGatewayError("provider_error") from None
        if not isinstance(raw, dict):
            raise LifecycleGatewayError("invalid_response")
        location_name = _safe_identity(raw.get("location_name"))
        version = _safe_identity(raw.get("version"))
        if location_name is None or version is None:
            raise LifecycleGatewayError("invalid_response")
        return {
            "location_name": location_name,
            "version": version,
            "connected": True,
        }

    async def read_home_assistant_start_evidence(
        self, since: datetime, until: datetime
    ) -> dict[str, Any]:
        """One bounded, single-attempt look for Core's own "started" entry.

        Core writes ``domain: homeassistant, message: started`` (no
        ``entity_id`` key at all) to its logbook on every start.  Only that
        exact shape, strictly later than ``since`` (the confirmed send) and no
        later than ``until`` (the restart deadline), counts.  The read uses the
        existing bounded logbook transport (``logbook_read``): the 1 MiB body
        cap, identity encoding, no redirect and no reconnect retry.  It is
        never retried and never falls back.  An oversize, malformed or
        ambiguous window is ``unverified`` rather than a pass.  Transport
        failures raise ``LifecycleGatewayError`` like every other read here.
        """

        since_utc = since.astimezone(timezone.utc)
        until_utc = until.astimezone(timezone.utc)
        try:
            text = await self.rest.request(
                "GET",
                rest_path(
                    "/logbook/{}",
                    since_utc.isoformat(),
                    kinds=("timestamp",),
                    query=[("end_time", until_utc.isoformat())],
                ),
                raw=True,
                logbook_read=True,
            )
        except AuthorizationError:
            raise LifecycleGatewayError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise LifecycleGatewayError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise LifecycleGatewayError("provider_unavailable") from None
        except GovernanceError as exc:
            if exc.code is ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED:
                return _start_evidence("unverified", "oversize")
            raise LifecycleGatewayError("provider_error") from None
        except HomeAssistantApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            status = details.get("status")
            if status in {502, 503, 504}:
                raise LifecycleGatewayError(
                    "provider_unavailable"
                ) from None
            if status is None and not details.get("provider_response_received"):
                # The bounded transport refused the body: encoded, redirected,
                # not text or not JSON.
                return _start_evidence("unverified", "malformed")
            raise LifecycleGatewayError("provider_error") from None
        if not isinstance(text, str):
            return _start_evidence("unverified", "malformed")
        try:
            raw = await asyncio.to_thread(decode_records, text)
        except GovernanceError as exc:
            if exc.code is ErrorCode.LOGBOOK_RESPONSE_LIMIT_EXCEEDED:
                return _start_evidence("unverified", "oversize")
            return _start_evidence("unverified", "malformed")
        except HomeAssistantApiError:
            return _start_evidence("unverified", "malformed")
        if len(raw) > START_EVIDENCE_MAX_ENTRIES:
            return _start_evidence("unverified", "oversize", len(raw))
        started: list[datetime] = []
        for item in raw:
            if (
                item.get("domain") != "homeassistant"
                or item.get("message") != "started"
            ):
                continue
            # A start entry has no entity: any ``entity_id`` key (even a
            # falsy one) is a different or malformed row, never a start.
            if "entity_id" in item:
                continue
            when = _parse_aware_timestamp(item.get("when"))
            if when is None:
                return _start_evidence("unverified", "malformed", len(raw))
            when = when.astimezone(timezone.utc)
            if since_utc < when <= until_utc:
                started.append(when)
        if len(started) > START_EVIDENCE_MAX_MATCHES:
            return _start_evidence(
                "unverified", "too_many_matches", len(raw), len(started)
            )
        if not started:
            return _start_evidence("absent", "no_start_entry", len(raw), 0)
        return _start_evidence(
            "found",
            "start_entry_after_send",
            len(raw),
            len(started),
            min(started).isoformat(),
        )

    async def _restart_start_evidence(
        self, window_start: str | None, deadline: str | None
    ) -> dict[str, Any]:
        since = _parse_aware_timestamp(window_start)
        until = _parse_aware_timestamp(deadline)
        if since is None or until is None or until <= since:
            return _start_evidence("unverified", "window_unavailable")
        try:
            return await self.read_home_assistant_start_evidence(
                since, until
            )
        except LifecycleGatewayError as exc:
            return _start_evidence("unverified", exc.category)

    def health_snapshot(self) -> dict[str, Any]:
        if self.provider is None:
            return {
                "provider": "upstream_operational_lifecycle",
                "configured": False,
                "operational_status": "unavailable",
                "fallback_count": 0,
                "fallback_policy": "none",
            }
        return self.provider.health_snapshot()

    async def authoritative_provider_identity(self) -> dict[str, str]:
        """Expose only the exact bounded provider-lock identity evidence."""

        try:
            return await self._legacy().authoritative_provider_identity()
        except Exception:
            raise LifecycleGatewayError(
                "upstream_addon_identity_unavailable"
            ) from None


def _runtime_identity_available(runtime: Any) -> bool:
    if not isinstance(runtime, dict):
        return False
    return (
        isinstance(runtime.get("server_version"), str)
        and bool(runtime.get("server_version"))
        and isinstance(runtime.get("build_sha"), str)
        and bool(runtime.get("build_sha"))
        and all(
            isinstance(runtime.get(field), int)
            for field in (
                "registered_tool_count",
                "engineering_tool_count",
                "delegated_tool_count",
            )
        )
    )


def _engineering_runtime_ready(
    planned: Any, current: Any
) -> bool:
    if not isinstance(planned, dict) or not _runtime_identity_available(
        current
    ):
        return False
    identity_fields = (
        "server_version",
        "build_sha",
        "registered_tool_count",
        "engineering_tool_count",
        "delegated_tool_count",
    )
    if not all(
        current.get(field) == planned.get(field)
        for field in identity_fields
    ):
        return False
    planned_count = planned.get("governance_plan_count")
    current_count = current.get("governance_plan_count")
    return (
        isinstance(planned_count, int)
        and isinstance(current_count, int)
        and current_count >= planned_count
        and current.get("governance_storage_status") == "healthy"
        and current.get("audit_storage_status") == "healthy"
        and current.get("audit_write_failures") == 0
        and current.get("fallback_count") == 0
    )


def _upstream_readmission_matches(
    planned_provider: dict[str, Any],
    admitted_provider: dict[str, Any],
    runtime: Any,
) -> bool:
    if not isinstance(runtime, dict):
        return False
    return (
        _provider_contract_matches(
            admitted_provider, planned_provider
        )
        and runtime.get("upstream_version")
        == planned_provider.get("server_version")
        and runtime.get("upstream_protocol")
        == planned_provider.get("protocol_version")
        and runtime.get("upstream_catalog_fingerprint")
        == planned_provider.get("catalog_fingerprint")
        and runtime.get("upstream_admission_status")
        == "admitted_exact"
        and runtime.get("fallback_count") == 0
    )


def _service_available(
    services: dict[str, Any], domain: str, service: str
) -> bool:
    domain_value = services.get(domain)
    if not isinstance(domain_value, dict):
        return False
    service_value = domain_value.get(service)
    return isinstance(service_value, dict)


def _entry_identity(entry: dict[str, Any]) -> dict[str, Any]:
    """Stable identity of a config entry: no state and no title."""

    return {
        "kind": "config_entry",
        "entry_id": entry["entry_id"],
        "integration_domain": entry["domain"],
        "source": entry["source"],
        "state_inventory_readable": True,
    }


def _safe_identity(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str) and _SAFE_IDENTITY.fullmatch(value)
        else None
    )


def _addon_identity(value: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": value.get("slug"),
        "name": value.get("name"),
        "version": value.get("version"),
        "state": value.get("state"),
    }


def _native_record(info: Any) -> dict[str, Any]:
    record = info.record
    return {
        "slug": record.slug,
        "name": record.name,
        "version": record.installed_version,
        "state": record.state,
        "repository": record.repository,
    }


def _identity_is_complete(addon: Any) -> bool:
    """True when a restart may compare this add-on's name and version.

    The Supervisor client drops a version it cannot show and cuts a name at
    ``TEXT_CAP``, so a missing value, or a name of that length, can stand for
    two different add-ons (PR829-R1-H1).
    """

    if not isinstance(addon, dict):
        return False
    name = addon.get("name")
    return (
        isinstance(addon.get("version"), str)
        and isinstance(name, str)
        and len(name) < supervisor_addons.TEXT_CAP
    )


def _identities_are_complete(
    baseline: dict[str, Any], addon: dict[str, Any]
) -> bool:
    """True when both sides of a restart's read-back can be compared."""

    return _identity_is_complete(
        baseline.get("addon")
    ) and _identity_is_complete(addon)


def _identity_unproven_result() -> dict[str, Any]:
    """An incomplete identity after the send proves neither outcome."""

    return {
        "status": "pending",
        "mismatch_fields": ["addon_identity"],
        "evidence": {
            "failure_category": "addon_identity_incomplete",
            "redispatch_performed": False,
        },
    }


_OPTIONS_SUPERVISOR_CODES = {
    # The role read was checked at planning; a 403 now is a role change.
    "permission_failure": "capability_unavailable",
    "invalid_response": "supervisor_response_invalid",
    "bounded_output_exceeded": "supervisor_response_invalid",
}


def _options_supervisor_code(code: str) -> str:
    return _OPTIONS_SUPERVISOR_CODES.get(code, code)


def _options_state(
    snapshot: Any, classification: addon_options.Classification
) -> dict[str, Any]:
    """What an options plan binds: digests and the O1 view, never a value.

    ``full_digest`` and ``withheld_digest`` are keyed per process, so a plan
    made before a restart is stale after it.
    """

    return {
        "installed_version": snapshot.version,
        "schema_digest": addon_options.schema_digest(snapshot.schema),
        "full_digest": addon_options.full_digest(snapshot.options),
        "withheld_digest": classification.withheld_digest(),
        "shown_entries": classification.shown_entries(),
        "withheld_state_map": classification.withheld_state_map(),
        "classifier_version": addon_options.CLASSIFIER_VERSION,
    }


def options_state_matches(planned: Any, fresh: Any) -> bool:
    """True only when an options plan's bound state is exactly current (O4)."""

    if not isinstance(planned, dict) or not isinstance(fresh, dict):
        return False
    if not all(
        addon_options.digests_equal(planned.get(field), fresh.get(field))
        for field in ("full_digest", "withheld_digest")
    ):
        return False
    if planned.get("installed_version") is None:
        return False
    return planned.get("classifier_version") == (
        addon_options.CLASSIFIER_VERSION
    ) and all(
        planned.get(field) == fresh.get(field)
        for field in (
            "installed_version",
            "schema_digest",
            "shown_entries",
            "withheld_state_map",
            "classifier_version",
        )
    )


def _planned_option_changes(baseline: dict[str, Any]) -> list[dict[str, Any]]:
    """The plan's ``options_changes``, structurally checked, or refuse."""

    changes = baseline.get("options_changes")
    if (
        not isinstance(changes, list)
        or not changes
        or len(changes) > addon_options.MAX_CHANGES
        or not all(
            isinstance(change, dict)
            and set(change) == {"path", "before", "after"}
            and isinstance(change["path"], list)
            and change["path"]
            and all(type(segment) in (str, int) for segment in change["path"])
            for change in changes
        )
    ):
        raise LifecycleGatewayError("invalid_request")
    return changes


def _options_addon_matches(
    baseline: dict[str, Any], addon: dict[str, Any]
) -> bool:
    planned = baseline.get("addon")
    return isinstance(planned, dict) and all(
        planned.get(field) == addon.get(field)
        for field in ("slug", "name", "version")
    )


def _options_mismatch(
    planned: dict[str, Any],
    changes: list[dict[str, Any]],
    classification: addon_options.Classification,
) -> dict[str, Any]:
    """Named differences from the O1 views only; never a withheld value.

    Shown paths carry their expected and observed values (both shown);
    withheld paths carry only their states; everything else is counted.
    """

    expected: dict[str, tuple[list[Any], Any]] = {}
    for entry in planned.get("shown_entries") or []:
        expected[json.dumps(entry["path"])] = (entry["path"], entry["value"])
    for change in changes:
        key = json.dumps(change["path"])
        if key in expected:
            expected[key] = (change["path"], change["after"])
    observed = {
        json.dumps(entry["path"]): (entry["path"], entry["value"])
        for entry in classification.shown_entries()
    }
    named: list[dict[str, Any]] = []
    for key in sorted(
        set(expected) | set(observed),
        key=lambda item: addon_options.path_sort_key(json.loads(item)),
    ):
        left = expected.get(key)
        right = observed.get(key)
        if (
            left is not None
            and right is not None
            and type(left[1]) is type(right[1])
            and left[1] == right[1]
        ):
            continue
        named.append(
            {
                "path": json.loads(key),
                "expected": None if left is None else left[1],
                "observed": None if right is None else right[1],
                "kind": "shown",
            }
        )
    planned_map = planned.get("withheld_state_map") or {}
    current_map = classification.withheld_state_map()
    planned_named = {
        json.dumps(entry["path"]): entry
        for entry in planned_map.get("named") or []
    }
    current_named = {
        json.dumps(entry["path"]): entry for entry in current_map["named"]
    }
    for key in sorted(
        set(planned_named) | set(current_named),
        key=lambda item: addon_options.path_sort_key(json.loads(item)),
    ):
        left = planned_named.get(key)
        right = current_named.get(key)
        if left == right:
            continue
        named.append(
            {
                "path": json.loads(key),
                "planned_state": None if left is None else left.get("state"),
                "observed_state": None if right is None else right.get("state"),
                "kind": "withheld",
            }
        )
    unnamed_planned = planned_map.get("unnamed") or {}
    unnamed_current = current_map["unnamed"]
    unnamed_delta = {
        reason: unnamed_current.get(reason, 0) - unnamed_planned.get(reason, 0)
        for reason in sorted(set(unnamed_planned) | set(unnamed_current))
        if unnamed_current.get(reason, 0) != unnamed_planned.get(reason, 0)
    }
    return {
        "named": named[: addon_options.MAX_NAMED_MISMATCH],
        "named_overflow": max(0, len(named) - addon_options.MAX_NAMED_MISMATCH),
        "unnamed_count_delta": unnamed_delta,
        "withheld_digest_changed": not addon_options.digests_equal(
            classification.withheld_digest(), planned.get("withheld_digest")
        ),
    }


def _options_rollback_descriptor(
    slug: str,
    planned: dict[str, Any],
    changes: list[dict[str, Any]],
    binding: dict[str, Any],
    snapshot: Any,
    classification: addon_options.Classification,
    *,
    same_frame: bool,
    process_instance_id: str,
) -> dict[str, Any] | None:
    """The O8 rollback descriptor, or ``None`` when it cannot be exact.

    Offered only when the frame, schema and withheld state are unchanged,
    every planned path holds its planned before or after value (at least
    one after), and putting the befores back reproduces S2 exactly. The
    descriptor is not validated: materializing it is a new plan.
    """

    if not same_frame or snapshot.schema is None:
        return None
    if classification.shape_mismatch or classification.unknown_type:
        return None
    try:
        if addon_options.drops_keys(snapshot.options, snapshot.schema):
            return None
    except OptionsRefusal:
        return None
    if not addon_options.digests_equal(
        classification.withheld_digest(), planned.get("withheld_digest")
    ) or classification.withheld_state_map() != planned.get(
        "withheld_state_map"
    ):
        return None
    holding_after = []
    for change in changes:
        found, value = addon_options.value_at(snapshot.options, change["path"])
        if not found:
            return None
        if type(value) is type(change["after"]) and value == change["after"]:
            holding_after.append(change)
        elif not (
            type(value) is type(change["before"]) and value == change["before"]
        ):
            return None
    if not holding_after:
        return None
    restored = addon_options.apply_changes(
        snapshot.options,
        [{"path": change["path"], "after": change["before"]} for change in changes],
    )
    if not addon_options.digests_equal(
        addon_options.full_digest(restored), binding.get("s2_full_digest")
    ):
        return None
    rollback = [
        {"path": list(change["path"]), "value": change["before"]}
        for change in holding_after
    ]
    try:
        addon_options.plan_changes(
            slug,
            snapshot.version,
            snapshot.options,
            snapshot.schema,
            classification,
            rollback,
        )
    except OptionsRefusal:
        return None
    return {
        "kind": "addon_options_rollback",
        "validated": False,
        "slug": slug,
        "changes": rollback,
        "bound": {
            "full_digest": addon_options.full_digest(snapshot.options),
            "withheld_digest": classification.withheld_digest(),
            "installed_version": snapshot.version,
            "schema_digest": addon_options.schema_digest(snapshot.schema),
            "withheld_state_map": classification.withheld_state_map(),
        },
        "process_instance_id": process_instance_id,
        "note": addon_options.ROLLBACK_SPLIT_TEXT,
    }


def _native_update_record(info: Any) -> dict[str, Any]:
    record = info.record
    return _native_record(info) | {
        "latest_version": record.latest_version,
        "version_relation": record.version_relation,
        "update_available": record.update_available,
    }


def _pre_update_backup_contract(slug: str) -> dict[str, Any]:
    return {
        "command": "backup/generate",
        "agent_id": BACKUP_AGENT_SUPERVISED,
        "include_addons": [slug],
        "include_homeassistant": False,
        "include_database": False,
        "restore": "manual_only",
    }


def _pre_update_backup_gap(contents: Any, installed_version: Any) -> str | None:
    """Why a verified pre-update backup cannot restore the add-on, or None."""

    if not contents.found:
        return "backup_missing"
    if contents.addon_failed:
        return "addon_failed"
    if not contents.addon_versions:
        return "addon_missing"
    if (
        not isinstance(installed_version, str)
        or contents.addon_versions != (installed_version,)
    ):
        return "addon_version_mismatch"
    if not contents.agent_present or contents.agent_failed:
        return "agent_missing"
    if contents.protected is not True:
        return "unprotected"
    return None


def _pre_update_backup_name(slug: str) -> str:
    name = f"{_ADDON_UPDATE_BACKUP_NAME_PREFIX} {slug}"
    # Core's backup name allowlist is 96 characters; a long slug keeps the
    # name generic. The read-back matches on name and newness together.
    return name if len(name) <= 96 else f"{_ADDON_UPDATE_BACKUP_NAME_PREFIX} add-on"


def _addon_update_drift(
    baseline: dict[str, Any], addon: dict[str, Any]
) -> str | None:
    """Why the add-on no longer matches its update plan, or ``None``."""

    planned = baseline.get("addon")
    if (
        baseline.get("target_class") != "other_addon"
        or not isinstance(planned, dict)
        or any(
            addon.get(field) != planned.get(field)
            for field in ("slug", "name", "version")
        )
        or addon.get("version") != baseline.get("installed_version")
    ):
        return "stale_baseline"
    if (
        not isinstance(baseline.get("latest_version"), str)
        or addon.get("latest_version") != baseline.get("latest_version")
        or addon.get("update_available") is not True
    ):
        return "target_drift"
    return None


def _is_bound_self_record(
    addon: dict[str, Any], self_identity: SupervisorSelfAddonIdentity
) -> bool:
    """True when Supervisor's own record is exactly the bound identity."""

    return (
        addon.get("slug") == self_identity.slug
        and addon.get("name") == self_identity.name
        and addon.get("version") == self_identity.version
        and (
            self_identity.repository is None
            or addon.get("repository") is None
            or addon.get("repository") == self_identity.repository
        )
    )


def _self_lookalike(
    addon: dict[str, Any], self_identity: SupervisorSelfAddonIdentity
) -> bool:
    """True when another add-on cannot be told apart from Engineering."""

    return (
        addon.get("name") == self_identity.name
        and addon.get("version") == self_identity.version
        and (
            self_identity.repository is None
            or addon.get("repository") is None
            or addon.get("repository") == self_identity.repository
        )
    )


def _addon_target_class(
    slug: str,
    addon: dict[str, Any],
    self_identity: SupervisorSelfAddonIdentity,
    upstream_identity: Any,
) -> str:
    if (
        not isinstance(self_identity, SupervisorSelfAddonIdentity)
        or addon.get("slug") != slug
    ):
        raise LifecycleGatewayError("self_addon_identity_unavailable")
    if slug == self_identity.slug:
        if (
            addon.get("name") != self_identity.name
            or addon.get("version") != self_identity.version
            or (
                self_identity.repository is not None
                and addon.get("repository") is not None
                and addon.get("repository") != self_identity.repository
            )
        ):
            raise LifecycleGatewayError(
                "self_addon_identity_unavailable"
            )
        return "engineering_addon"
    if _self_lookalike(addon, self_identity):
        raise LifecycleGatewayError("self_addon_identity_unavailable")
    upstream = _upstream_addon_binding(upstream_identity)
    if slug == upstream["slug"]:
        if (
            addon.get("name") != upstream["name"]
            or addon.get("version") != upstream["installed_version"]
            or (
                upstream.get("repository") is not None
                and addon.get("repository") is not None
                and addon.get("repository") != upstream["repository"]
            )
        ):
            raise LifecycleGatewayError(
                "upstream_addon_identity_unavailable"
            )
        return "upstream_ha_mcp_addon"
    return "other_addon"


def _provider_contract_matches(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    return (
        isinstance(left, dict)
        and isinstance(right, dict)
        and all(
            left.get(field) == right.get(field)
            for field in UPSTREAM_PROVIDER_CONTRACT_FIELDS
        )
    )


def _provider_identity_matches(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    return (
        isinstance(left, dict)
        and isinstance(right, dict)
        and all(
            left.get(field) == right.get(field)
            for field in UPSTREAM_PROVIDER_IDENTITY_FIELDS
        )
    )


def _normalized_upstream_addon_binding(
    value: Any,
    *,
    provider_contract: dict[str, Any] | None = None,
    require_provider_contract: bool = False,
) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("status") != "bound":
        raise LifecycleGatewayError(
            "upstream_addon_identity_unavailable"
        )
    slug = value.get("slug")
    name = _safe_identity(value.get("name"))
    installed_version = _safe_identity(
        value.get("installed_version")
    )
    repository = value.get("repository")
    endpoint_host = value.get("endpoint_host")
    identity_source = value.get("identity_source")
    inventory_arguments = value.get("inventory_arguments")
    admission_evidence = value.get("admission_evidence")
    observed_provider_contract = (
        provider_contract
        if provider_contract is not None
        else value.get("provider_contract")
    )
    if (
        not isinstance(slug, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", slug)
        or name is None
        or installed_version is None
        or (
            repository is not None
            and _safe_identity(repository) is None
        )
        or not isinstance(endpoint_host, str)
        or endpoint_host != slug.replace("_", "-")
        or identity_source
        != "configured_endpoint_supervisor_dns_and_reviewed_admission"
        or inventory_arguments
        != {"source": "installed", "include_stats": False}
        or not isinstance(admission_evidence, dict)
        or any(
            field not in admission_evidence
            for field in UPSTREAM_PROVIDER_CONTRACT_FIELDS
        )
        or (
            require_provider_contract
            and (
                not isinstance(observed_provider_contract, dict)
                or any(
                    field not in observed_provider_contract
                    for field in UPSTREAM_PROVIDER_CONTRACT_FIELDS
                )
            )
        )
    ):
        raise LifecycleGatewayError(
            "upstream_addon_identity_unavailable"
        )
    normalized = {
        "status": "bound",
        "slug": slug,
        "name": name,
        "installed_version": installed_version,
        "repository": repository,
        "endpoint_host": endpoint_host,
        "identity_source": identity_source,
        "inventory_arguments": dict(inventory_arguments),
        "admission_evidence": {
            key: admission_evidence.get(key)
            for key in (
                *UPSTREAM_PROVIDER_CONTRACT_FIELDS,
                "reviewed_source_commit",
                "reviewed_image_index_digest",
                "runtime_artifact_observed",
                "fallback",
                "fallback_occurred",
            )
        },
    }
    if isinstance(observed_provider_contract, dict):
        normalized["provider_contract"] = dict(
            observed_provider_contract
        )
    return normalized


def _upstream_addon_binding(
    value: Any,
    *,
    provider_contract: dict[str, Any] | None = None,
    require_provider_contract: bool = False,
) -> dict[str, Any]:
    return _normalized_upstream_addon_binding(
        value,
        provider_contract=provider_contract,
        require_provider_contract=require_provider_contract,
    )


def _upstream_binding_failure_is_conclusive(
    planned: dict[str, Any],
    fresh: dict[str, Any],
) -> bool:
    status = fresh.get("status")
    if status in {"ambiguous", "conflicting"}:
        return True
    endpoint_host = fresh.get("endpoint_host")
    return (
        isinstance(endpoint_host, str)
        and endpoint_host != planned.get("endpoint_host")
    )


def _upstream_binding_verification_result(
    status: str,
    *,
    identity_status: str,
    failure_category: str | None = None,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "identity_status": identity_status,
        "redispatch_performed": False,
    }
    if failure_category is not None:
        evidence["failure_category"] = failure_category
    return {
        "status": status,
        "mismatch_fields": ["upstream_addon_identity"],
        "evidence": evidence,
    }
