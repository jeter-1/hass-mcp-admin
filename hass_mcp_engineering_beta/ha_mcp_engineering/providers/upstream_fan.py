"""Fan control over Core directly (HAMCP-638); the module path is kept for callers.

The three ha-mcp tools this wrapper used to name are gone.  The state read, the
service table and the one ``call_service`` use Core REST and WebSocket through
``NativeControlProvider``; only the fan tables live here.
"""
from __future__ import annotations

from ..fan.contracts import (FAN_CONTRACTS, FAN_NATIVE_CONTRACT, FAN_SEMANTIC_CONTRACTS, PROVIDER,
                             FanRefusal, FanRequest, checked_state)
from .native_control import NativeControlProvider


class FanProvider(NativeControlProvider):
    provider_name = PROVIDER
    request_type = FanRequest
    refusal = FanRefusal
    native_contract = FAN_NATIVE_CONTRACT
    legacy_contracts = (*FAN_CONTRACTS, *FAN_SEMANTIC_CONTRACTS.values())
    service_table = {"fan": ("turn_on", "turn_off", "set_percentage")}

    @staticmethod
    def state_keys(entity_id):
        return ("percentage", "supported_features")

    @staticmethod
    def checked_state(raw, entity_id):
        return checked_state(raw, entity_id)
