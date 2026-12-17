"""Exact, code-owned Home Assistant operational dispatch (HAMCP-644).

Reload of one reviewed domain, Home Assistant restart and full-backup create
go to Core's own WebSocket API through a closed payload table.  No ha-mcp
tool, catalog, release registry or add-on identity read is involved:
the provider evidence is a constant owned by this module, exactly like the
direct helper-state provider (``governance/helper_state.py``).

Dispatch ordering, the same at every send:

1. every read and every payload decision happens first;
2. ``before_dispatch`` runs; an exception there propagates unchanged, so the
   command is provably not sent;
3. ``mark_provider_send()`` fires at the one send boundary;
4. the one command is sent, once, never retried.

After step 3 any failure that is not a provider response is uncertain
(``indeterminate_dispatch``): a handshake refusal, timeout, or lost
connection cannot prove that Core did not act, so nothing is redispatched.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..errors import (
    AuthorizationError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
)
from ..request_context import mark_provider_send
from .supervisor_addons import SupervisorAddonError, validate_slug

NATIVE_PROVIDER = "direct_home_assistant_operational"
NATIVE_PROVIDER_CONTRACT = "direct-ha-operational-v1"
NATIVE_PROVIDER_SLUG = "home-assistant-core"

RELOAD = "controlled_reload"
RESTART = "restart_home_assistant"
BACKUP = "create_full_backup"
NATIVE_OPERATIONS = (BACKUP, RELOAD, RESTART)

NATIVE_PROVIDER_OPERATIONS = {
    BACKUP: "ha_ws_backup_generate",
    RELOAD: "ha_ws_call_service_reload",
    RESTART: "ha_ws_call_service_restart",
}

# The reviewed reload domains and their one fixed service each.
NATIVE_RELOAD_DOMAINS = {
    "automation": "automation",
    "script": "script",
    "input_boolean": "input_boolean",
    "input_number": "input_number",
}

# HAMCP-644 / D22: one exact config entry.  Core's own ids are lower-case
# ULIDs (26) or UUID hex (32); the bound is wider but still disjoint from
# every reload domain name (all shorter than 20), so one target string
# names exactly one kind of reload.
CONFIG_ENTRY_RELOAD_SERVICE = "reload_config_entry"
_CONFIG_ENTRY_ID = re.compile(r"^[A-Za-z0-9]{20,40}$")

# The two Core backup agents the supervised and Supervisor-less installs use
# (``backup_inventory/report.py``).  Nothing else is a backup destination.
BACKUP_AGENT_SUPERVISED = "hassio.local"
BACKUP_AGENT_CORE = "backup.local"

_SAFE_BACKUP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,95}$")
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")

BeforeDispatch = Callable[[], None | Awaitable[None]]


class NativeOperationalError(RuntimeError):
    """Bounded failure that never carries Home Assistant response content."""

    def __init__(
        self,
        category: str,
        *,
        dispatched: bool = False,
        operation_id: str | None = None,
    ) -> None:
        super().__init__("The governed native operational request failed.")
        self.category = category
        self.dispatched = dispatched
        self.operation_id = operation_id


@dataclass(frozen=True)
class NativeProviderEvidence:
    operation: str

    def as_dict(self) -> dict[str, Any]:
        return native_provider_evidence(self.operation)


@dataclass(frozen=True)
class NativeDispatchResult:
    provider_evidence: NativeProviderEvidence
    provider_response_received: bool
    response: dict[str, Any]


@dataclass(frozen=True)
class NativeBackupResult:
    backup_id: str | None
    operation_id: str | None
    name: str
    date: str | None
    size_bytes: int | None
    provider_evidence: NativeProviderEvidence


@dataclass(frozen=True)
class NativeAddonBackupResult:
    """Core accepted one add-on-only backup job; completion is read back."""

    operation_id: str
    name: str


@dataclass(frozen=True)
class NativeBackupInputs:
    """The two reads a backup send needs: its agent and Core's default key.

    HAMCP-713: the governed path reads these inside the F3 pre-dispatch read
    window, before ``before_dispatch``; the send then uses them unchanged.
    The password never appears in a repr.
    """

    agent_id: str
    password: str = field(repr=False)


def _constraints(operation: str) -> dict[str, Any]:
    if operation == RELOAD:
        return {
            "domain_allowlist": sorted(NATIVE_RELOAD_DOMAINS),
            "service": "reload",
            "target": "none",
            "service_data_allowed": False,
            "entry_id_allowed": True,
            "config_entry_reload": {
                "domain": "homeassistant",
                "service": CONFIG_ENTRY_RELOAD_SERVICE,
                "service_data": "entry_id_only",
                "entry_id_pattern": _CONFIG_ENTRY_ID.pattern,
                "refused_entry_states": ["disabled", "ignored", "unknown"],
            },
            "reload_all_allowed": False,
            "arbitrary_service_allowed": False,
        }
    if operation == RESTART:
        return {
            "domain": "homeassistant",
            "service": "restart",
            "service_data_allowed": False,
            "arbitrary_service_allowed": False,
        }
    if operation == BACKUP:
        return {
            "command": "backup/generate",
            "agent_ids": [BACKUP_AGENT_CORE, BACKUP_AGENT_SUPERVISED],
            "include_homeassistant": True,
            "include_database": False,
            "arbitrary_selection_allowed": False,
            "password_source": "home_assistant_default_backup_password",
        }
    raise ValueError("unknown native operational operation")


def native_provider_evidence(operation: str) -> dict[str, Any]:
    """The immutable, code-owned provider contract of one native operation."""

    if operation not in NATIVE_PROVIDER_OPERATIONS:
        raise ValueError("unknown native operational operation")
    return {
        "provider": NATIVE_PROVIDER,
        "provider_contract_model": NATIVE_PROVIDER_CONTRACT,
        "provider_operation": NATIVE_PROVIDER_OPERATIONS[operation],
        "transport": "home_assistant_websocket",
        "readback_transport": "home_assistant_websocket_and_rest",
        "argument_constraints": _constraints(operation),
        "fallback": "none",
        "fallback_occurred": False,
    }


def is_config_entry_id(target: object) -> bool:
    return isinstance(target, str) and _CONFIG_ENTRY_ID.fullmatch(target) is not None


def reload_payload(target: str) -> dict[str, Any]:
    """The one closed ``call_service`` payload of a reload target.

    A reviewed domain reload carries no service data.  An exact config entry
    carries ``entry_id`` only: no entity, device or area target (Core
    deprecates target-based entry reload) and never several entries.
    """

    if is_config_entry_id(target):
        return {
            "type": "call_service",
            "domain": "homeassistant",
            "service": CONFIG_ENTRY_RELOAD_SERVICE,
            "service_data": {"entry_id": target},
        }
    domain = NATIVE_RELOAD_DOMAINS.get(target) if isinstance(target, str) else None
    if domain is None:
        raise NativeOperationalError("invalid_request")
    return {"type": "call_service", "domain": domain, "service": "reload"}


def restart_payload() -> dict[str, Any]:
    return {"type": "call_service", "domain": "homeassistant", "service": "restart"}


def backup_payload(
    name: str, *, agent_id: str, password: str
) -> dict[str, Any]:
    """The one closed ``backup/generate`` payload for the local agent."""

    if (
        not isinstance(name, str)
        or name != name.strip()
        or not _SAFE_BACKUP_NAME.fullmatch(name)
        or ".." in name
        or not isinstance(password, str)
        or not password
    ):
        raise NativeOperationalError("invalid_request")
    if agent_id not in (BACKUP_AGENT_SUPERVISED, BACKUP_AGENT_CORE):
        raise NativeOperationalError("invalid_request")
    return {
        "type": "backup/generate",
        "name": name,
        "agent_ids": [agent_id],
        "include_homeassistant": True,
        "include_database": False,
        # Add-ons exist only behind the Supervisor.
        "include_all_addons": agent_id == BACKUP_AGENT_SUPERVISED,
        "password": password,
    }


def addon_backup_payload(
    name: str, slug: str, *, agent_id: str, password: str
) -> dict[str, Any]:
    """The one closed add-on-only ``backup/generate`` payload (HAMCP-809 e3).

    Taken before an add-on update: exactly that add-on, no Home Assistant
    configuration and no database, encrypted with Core's default key, on the
    Supervisor agent only (add-ons exist only behind the Supervisor). Core's
    own pre-update backup path also prunes old backups; this one never does.
    """

    try:
        slug = validate_slug(slug)
    except SupervisorAddonError:
        raise NativeOperationalError("invalid_request") from None
    payload = backup_payload(name, agent_id=agent_id, password=password)
    if agent_id != BACKUP_AGENT_SUPERVISED:
        raise NativeOperationalError("invalid_request")
    return {
        "type": "backup/generate",
        "name": payload["name"],
        "agent_ids": [BACKUP_AGENT_SUPERVISED],
        "include_addons": [slug],
        "include_all_addons": False,
        "include_homeassistant": False,
        "include_database": False,
        "password": payload["password"],
    }


class NativeOperationalProvider:
    """Reload, Home Assistant restart and backup create over Core's WebSocket."""

    def __init__(self, websocket_client: Any) -> None:
        self.websocket_client = websocket_client

    def health_snapshot(self) -> dict[str, Any]:
        """Code-owned health: there is no remote provider to probe or drift."""

        return {
            "provider": NATIVE_PROVIDER,
            "provider_contract": NATIVE_PROVIDER_CONTRACT,
            "configured": True,
            "operational_status": "available",
            "fallback": "none",
            "fallback_count": 0,
            "fallback_policy": "none",
        }

    async def probe(self, operation: str) -> NativeProviderEvidence:
        """Code-owned evidence; no remote claim is made or needed."""

        if operation not in NATIVE_PROVIDER_OPERATIONS:
            raise NativeOperationalError("invalid_request")
        return NativeProviderEvidence(operation)

    async def reload(
        self, target: str, *, before_dispatch: BeforeDispatch
    ) -> NativeDispatchResult:
        payload = reload_payload(target)
        await self._send(payload, before_dispatch)
        return NativeDispatchResult(
            provider_evidence=NativeProviderEvidence(RELOAD),
            provider_response_received=True,
            response={
                "success": True,
                "target": target,
                "service": f"{payload['domain']}.{payload['service']}",
            },
        )

    async def restart_home_assistant(
        self, *, before_dispatch: BeforeDispatch
    ) -> NativeDispatchResult:
        await self._send(restart_payload(), before_dispatch)
        return NativeDispatchResult(
            provider_evidence=NativeProviderEvidence(RESTART),
            provider_response_received=True,
            response={"success": True, "restart_initiated": True},
        )

    async def read_backup_inputs(self) -> NativeBackupInputs:
        """Read the backup agent and default password; nothing is sent."""

        agent_id = await self._backup_agent()
        password = await self._default_password()
        return NativeBackupInputs(agent_id=agent_id, password=password)

    async def create_full_backup(
        self,
        name: str,
        *,
        before_dispatch: BeforeDispatch,
        inputs: NativeBackupInputs | None = None,
    ) -> NativeBackupResult:
        # Reads first: a failure here is provably before any dispatch.  The
        # governed F3 path passes inputs it read in its pre-dispatch window
        # (HAMCP-713); None keeps the in-call reads for direct callers.
        if inputs is None:
            inputs = await self.read_backup_inputs()
        payload = backup_payload(
            name, agent_id=inputs.agent_id, password=inputs.password
        )
        result = await self._send(payload, before_dispatch)
        job_id = (
            result.get("backup_job_id") if isinstance(result, dict) else None
        )
        if not isinstance(job_id, str) or not _SAFE_IDENTIFIER.fullmatch(job_id):
            raise NativeOperationalError("invalid_response", dispatched=True)
        return NativeBackupResult(
            backup_id=None,
            operation_id=job_id,
            name=name,
            date=None,
            size_bytes=None,
            provider_evidence=NativeProviderEvidence(BACKUP),
        )

    async def create_addon_backup(
        self,
        name: str,
        slug: str,
        *,
        before_dispatch: BeforeDispatch,
        inputs: NativeBackupInputs,
    ) -> NativeAddonBackupResult:
        """Send one add-on-only backup with inputs read before the intent."""

        payload = addon_backup_payload(
            name, slug, agent_id=inputs.agent_id, password=inputs.password
        )
        result = await self._send(payload, before_dispatch)
        job_id = (
            result.get("backup_job_id") if isinstance(result, dict) else None
        )
        if not isinstance(job_id, str) or not _SAFE_IDENTIFIER.fullmatch(job_id):
            raise NativeOperationalError("invalid_response", dispatched=True)
        return NativeAddonBackupResult(operation_id=job_id, name=name)

    async def _backup_agent(self) -> str:
        info = await self._read({"type": "backup/agents/info"})
        agents = info.get("agents") if isinstance(info, dict) else None
        if not isinstance(agents, list):
            raise NativeOperationalError("invalid_response")
        ids = {
            item.get("agent_id")
            for item in agents
            if isinstance(item, dict) and isinstance(item.get("agent_id"), str)
        }
        # The Supervisor agent wins; its absence selects the Core agent.
        for agent_id in (BACKUP_AGENT_SUPERVISED, BACKUP_AGENT_CORE):
            if agent_id in ids:
                return agent_id
        raise NativeOperationalError("provider_unavailable")

    async def _default_password(self) -> str:
        info = await self._read({"type": "backup/config/info"})
        config = info.get("config") if isinstance(info, dict) else None
        create = config.get("create_backup") if isinstance(config, dict) else None
        password = create.get("password") if isinstance(create, dict) else None
        if not isinstance(password, str) or not password:
            # Engineering neither accepts nor invents encryption material.
            raise NativeOperationalError("backup_password_unavailable")
        return password

    async def _read(self, payload: dict[str, Any]) -> Any:
        try:
            return await self.websocket_client.command(payload)
        except AuthorizationError:
            raise NativeOperationalError("permission_failure") from None
        except HomeAssistantTimeoutError:
            raise NativeOperationalError("provider_timeout") from None
        except HomeAssistantUnavailableError:
            raise NativeOperationalError("provider_unavailable") from None
        except HomeAssistantApiError:
            raise NativeOperationalError("provider_error") from None
        except (TypeError, ValueError):
            # The client lets a closed or non-text frame surface unclassified
            # (aiohttp raises TypeError); a read has not sent anything.
            raise NativeOperationalError("provider_unavailable") from None

    async def _send(
        self, payload: dict[str, Any], before_dispatch: BeforeDispatch
    ) -> Any:
        prepared = before_dispatch()
        if inspect.isawaitable(prepared):
            await prepared
        mark_provider_send()  # the exact send boundary
        try:
            return await self.websocket_client.command(payload)
        except (AuthorizationError, HomeAssistantApiError) as exc:
            if getattr(exc, "call_not_sent", False) is True:
                # The client proved the frame was never written.
                raise NativeOperationalError("permission_failure") from None
            details = exc.details if isinstance(exc.details, dict) else {}
            confirmed = details.get("provider_response_received") is True
            raise NativeOperationalError(
                "operation_rejected" if confirmed else "indeterminate_dispatch",
                dispatched=True,
            ) from None
        except (HomeAssistantTimeoutError, HomeAssistantUnavailableError):
            raise NativeOperationalError(
                "indeterminate_dispatch", dispatched=True
            ) from None
        except (TypeError, ValueError):
            # A restart can close the socket before Core answers; aiohttp then
            # raises TypeError out of the client.  The frame may have been
            # written, so the outcome is indeterminate, never a second send.
            raise NativeOperationalError(
                "indeterminate_dispatch", dispatched=True
            ) from None


__all__ = [
    "BACKUP",
    "NATIVE_OPERATIONS",
    "NATIVE_PROVIDER",
    "NATIVE_PROVIDER_CONTRACT",
    "NATIVE_PROVIDER_OPERATIONS",
    "NATIVE_PROVIDER_SLUG",
    "NATIVE_RELOAD_DOMAINS",
    "CONFIG_ENTRY_RELOAD_SERVICE",
    "NativeAddonBackupResult",
    "NativeBackupInputs",
    "NativeBackupResult",
    "NativeDispatchResult",
    "NativeOperationalError",
    "NativeOperationalProvider",
    "NativeProviderEvidence",
    "RELOAD",
    "RESTART",
    "addon_backup_payload",
    "backup_payload",
    "is_config_entry_id",
    "native_provider_evidence",
    "reload_payload",
    "restart_payload",
]
