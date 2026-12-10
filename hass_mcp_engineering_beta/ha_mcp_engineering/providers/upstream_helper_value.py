"""One helper target over Core directly (HAMCP-638); closed per-domain services and data.

The request model alone decides the exact service and data keys (see
docs/TYPED_HELPER_CONTROL.md); the entity is sent as the call target.
"""
from __future__ import annotations

from ..helper_value.contracts import (ATTRIBUTE_KEYS, HELPER_ACTIONS, HELPER_NATIVE_CONTRACT,
                                      HELPER_SEMANTIC_CONTRACTS, PROVIDER, HelperRefusal, HelperRequest,
                                      checked_state)
from .native_control import NativeControlProvider


class HelperProvider(NativeControlProvider):
    provider_name = PROVIDER
    request_type = HelperRequest
    refusal = HelperRefusal
    native_contract = HELPER_NATIVE_CONTRACT
    legacy_contracts = tuple(HELPER_SEMANTIC_CONTRACTS.values())
    service_table = dict(HELPER_ACTIONS)

    @staticmethod
    def state_keys(entity_id):
        return ATTRIBUTE_KEYS[entity_id.split(".", 1)[0]]

    @staticmethod
    def checked_state(raw, entity_id):
        return checked_state(raw, entity_id)
