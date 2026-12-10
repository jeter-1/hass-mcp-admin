"""Native Core provider for the typed fan, power and helper controls (HAMCP-638).

The three control families used to reach Home Assistant through three ha-mcp
tools.  They now use Core directly: the exact state is a REST read, the
service table is the WebSocket ``get_services`` reply, and the one mutation is
a closed WebSocket ``call_service`` payload.  No ha-mcp catalog, release
registry, transport or authority token is involved, so an unrelated ha-mcp
change, or an absent ha-mcp, cannot affect a control.

Ordering at the one send boundary (the same as ``providers/native_operational``):

1. every read and every payload decision happens first;
2. ``before`` (the intent callback) runs; an exception there propagates, so the
   command is provably not sent;
3. ``mark_provider_send()`` fires;
4. the one command is sent, once, never retried.

After step 3 a failure is uncertain unless the client proves the frame was
never written (``call_not_sent``).  A Core rejection is classified as
``provider_rejected``; every other failure is ``provider_dispatch_uncertain``.
The state readback, not the send result, decides whether the action happened.

Receipts name the provider contract.  A receipt written by the earlier ha-mcp
path keeps its contract string: its state can still be read for recovery, but
it can never be prepared or dispatched again (``contract_retired``); a plan
made before the upgrade must be planned again.
"""
from __future__ import annotations

import inspect
from typing import Any

from ..clients.paths import rest_path
from ..errors import (
    AuthorizationError,
    EntityNotFoundError,
    HomeAssistantApiError,
    HomeAssistantTimeoutError,
    HomeAssistantUnavailableError,
    InvalidRequestError,
)
from ..request_context import mark_provider_send

# The WebSocket client lets a closed or non-text frame surface unclassified
# (aiohttp raises TypeError).  They are contained here and never leave.
_TRANSPORT_FAULTS = (TypeError, ValueError, OSError)
MAX_SERVICE_DOMAINS = 512


class NativeControlProvider:
    """Shared Core transport for one control family; subclasses fix the tables.

    A subclass sets ``refusal``, ``request_type``, ``native_contract``,
    ``legacy_contracts``, ``provider_name`` and implements ``state_keys`` and
    ``checked_state``.  The closed payload is derived from the request's own
    ``arguments()`` so the sent bytes and the recorded argument hash agree.
    """

    provider_name = ""
    request_type: Any = None
    refusal: Any = None
    native_contract = ""
    legacy_contracts: tuple[str, ...] = ()
    # The one service table: domain -> services this family may ever call.
    service_table: dict[str, tuple[str, ...]] = {}

    def __init__(self, rest_client, websocket_client):
        self.rest_client = rest_client
        self.websocket_client = websocket_client

    @classmethod
    def configured(cls, settings, rest_client, websocket_client):
        return cls(rest_client, websocket_client)

    # -- family hooks ---------------------------------------------------
    @staticmethod
    def state_keys(entity_id):
        raise NotImplementedError

    @staticmethod
    def checked_state(raw, entity_id):
        raise NotImplementedError

    def health_snapshot(self):
        return {"provider": self.provider_name, "contract": self.native_contract,
                "configured": True, "operational_status": "configured_unprobed",
                "fallback": "none", "fallback_count": 0}

    # -- contracts ------------------------------------------------------
    def _read_contract(self, contract):
        """Recovery may read a receipt of any shipped contract."""
        if contract is not None and contract != self.native_contract \
                and contract not in self.legacy_contracts:
            raise self.refusal("fan_contract_unknown")

    def _write_contract(self, contract):
        """Only the native contract may be prepared or dispatched."""
        if contract is None or contract == self.native_contract:
            return self.native_contract
        if contract in self.legacy_contracts:
            raise self.refusal("fan_contract_retired")
        raise self.refusal("fan_contract_unknown")

    # -- reads ------------------------------------------------------------
    def _read_fault(self, exc):
        if isinstance(exc, EntityNotFoundError):
            return self.refusal("fan_target_not_found")
        if isinstance(exc, AuthorizationError):
            return self.refusal("fan_provider_denied")
        if isinstance(exc, HomeAssistantTimeoutError):
            return self.refusal("fan_provider_timeout")
        if isinstance(exc, HomeAssistantUnavailableError):
            return self.refusal("fan_provider_unavailable")
        if isinstance(exc, HomeAssistantApiError):
            details = exc.details if isinstance(exc.details, dict) else {}
            return self.refusal("fan_provider_denied" if details.get("status") in {401, 403}
                                else "fan_provider_error")
        return self.refusal("fan_provider_unavailable")

    async def state(self, entity_id, authorize, *, contract=None):
        self._read_contract(contract)
        try:
            route = rest_path("/states/{}", entity_id, kinds=("entity_id",))
        except (InvalidRequestError, ValueError):
            raise self.refusal("fan_target_identity_unproven") from None
        authorize()
        try:
            raw = await self.rest_client.request("GET", route)
        except (EntityNotFoundError, AuthorizationError, HomeAssistantApiError,
                HomeAssistantTimeoutError, HomeAssistantUnavailableError, *_TRANSPORT_FAULTS) as exc:
            raise self._read_fault(exc) from None
        authorize()
        if not isinstance(raw, dict):
            raise self.refusal("fan_provider_response_malformed")
        projected = {key: raw.get(key) for key in ("entity_id", "state", "last_updated")}
        keys = self.state_keys(entity_id)
        attributes = raw.get("attributes")
        if keys:
            # Only the attributes this contract names are ever carried further.
            projected["attributes"] = (
                {key: attributes[key] for key in keys if key in attributes}
                if isinstance(attributes, dict) else None
            )
        return self.checked_state(projected, entity_id)

    async def services(self, request, authorize, *, contract=None, signed_core=False):
        selected = self._write_contract(contract)
        request = self.request_type.model_validate(request.model_dump()).checked()
        domain, service = self._target(request)
        authorize()
        try:
            table = await self.websocket_client.command({"type": "get_services"})
        except (AuthorizationError, HomeAssistantApiError, HomeAssistantTimeoutError,
                HomeAssistantUnavailableError, *_TRANSPORT_FAULTS) as exc:
            raise self._read_fault(exc) from None
        authorize()
        if not isinstance(table, dict) or len(table) > MAX_SERVICE_DOMAINS:
            raise self.refusal("fan_provider_response_malformed")
        entry = table.get(domain)
        if not isinstance(entry, dict) or service not in entry:
            raise self.refusal("fan_service_unavailable")
        return selected

    # -- the one mutation -------------------------------------------------
    def _target(self, request):
        arguments = request.arguments()
        domain, service = arguments["domain"], arguments["service"]
        if service not in self.service_table.get(domain, ()):
            raise self.refusal("fan_service_unreviewed")
        return domain, service

    def payload(self, request):
        """The one closed ``call_service`` payload of a request.

        Domain, service and data come from the same ``arguments()`` that the
        receipt hashes; the entity is a target, never service data.
        """
        arguments = request.arguments()
        domain, service = self._target(request)
        payload = {"type": "call_service", "domain": domain, "service": service,
                   "target": {"entity_id": arguments["entity_id"]}}
        if arguments["data"]:
            payload["service_data"] = dict(arguments["data"])
        return payload

    async def dispatch(self, request, before, *, contract=None):
        # Revalidate at the provider boundary: no caller-supplied mapping gets
        # forwarded, even if the caller bypassed the MCP schema.
        request = self.request_type.model_validate(request.model_dump()).checked()
        self._write_contract(contract)
        payload = self.payload(request)
        prepared = before()
        if inspect.isawaitable(prepared):
            await prepared
        mark_provider_send()  # the exact send boundary
        try:
            await self.websocket_client.command(payload)
        except (AuthorizationError, HomeAssistantApiError) as exc:
            if getattr(exc, "call_not_sent", False) is True:
                # The client proved the frame was never written.
                failure = self.refusal("fan_provider_denied")
                failure.call_not_sent = True
                raise failure from None
            details = exc.details if isinstance(exc.details, dict) else {}
            raise self.refusal(
                "fan_provider_rejected" if details.get("provider_response_received") is True
                else "fan_provider_dispatch_uncertain") from None
        except (HomeAssistantTimeoutError, HomeAssistantUnavailableError, *_TRANSPORT_FAULTS):
            raise self.refusal("fan_provider_dispatch_uncertain") from None
        return self.acknowledgement()

    @staticmethod
    def acknowledgement():
        from ..fan.contracts import digest
        return digest({"acknowledged": True})
