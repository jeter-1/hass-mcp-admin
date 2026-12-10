"""One light/switch target over Core directly (HAMCP-638); fixed ON/OFF arguments."""
from __future__ import annotations

from ..power.contracts import (POWER_CONTRACTS, POWER_NATIVE_CONTRACT, POWER_SEMANTIC_CONTRACTS, PROVIDER,
                               PowerRefusal, PowerRequest, checked_state)
from .native_control import NativeControlProvider


class PowerProvider(NativeControlProvider):
    provider_name = PROVIDER
    request_type = PowerRequest
    refusal = PowerRefusal
    native_contract = POWER_NATIVE_CONTRACT
    legacy_contracts = (*POWER_CONTRACTS, *POWER_SEMANTIC_CONTRACTS.values())
    service_table = {"light": ("turn_on", "turn_off"), "switch": ("turn_on", "turn_off")}

    @staticmethod
    def state_keys(entity_id):
        return ()

    @staticmethod
    def checked_state(raw, entity_id):
        return checked_state(raw, entity_id)
