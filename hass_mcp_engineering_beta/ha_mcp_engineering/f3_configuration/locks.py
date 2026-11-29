"""Pure F3 lock-set calculation for configuration operations."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ha_mcp_engineering.f3.contracts import LockMode, LockRequest, LockScope
from ha_mcp_engineering.f3.models import MAX_LOCK_TOKENS

from ..dependency.extraction import (
    call_service_exclusions_cover_input_select,
    extract_document_with_obligations,
    valid_entity_id,
)
from ..governance.normalize import stable_hash
from .models import PreparedConfigurationOperation


_LOCK_KEY = re.compile(
    r"^[a-z][a-z0-9_]{0,63}:[a-z0-9][a-z0-9_.-]{0,255}$"
)
_NON_CAUSAL_AUTOMATION_RELATIONS = frozenset(
    {"action_data", "action_target", "service_target"}
)
UNCONSTRAINED_INPUT_BOOLEAN_DEPENDENCY = "input_boolean_dynamic"
#: Helpers whose exact value operations bind automation dependency evidence.
#: HAMCP-145 adds input_select; the unconstrained guard key stays the single
#: shared fence (its historical name is kept so lock sets stay identical).
_DEPENDENCY_HELPER_PREFIXES = ("input_boolean.", "input_select.")
_DEPENDENCY_HELPER_DOMAINS = frozenset({"input_boolean", "input_select"})
#: HAMCP-165: every label create or edit changes the registry's name
#: namespace, so label children of every plan serialize on one exclusive key.
LABEL_NAMESPACE_LOCK_KEY = "label_namespace:registry"


def resource_lock_key(resource_type: str, target_id: str) -> str:
    """Map exact target identity to the frozen lower-case lock namespace."""

    if resource_type == "automation":
        prefix = "automation"
    elif resource_type == "script":
        prefix = "script"
    elif resource_type in {
        "input_boolean",
        "input_number",
        "input_select",
        "timer",
        "input_text",
        "input_datetime",
        "input_button",
        "counter",
    }:
        # HAMCP-145: input_select joins the same exact helper identity space.
        # HAMCP-346: so do the other storage helpers, which makes a settings
        # edit and a HAMCP-145 option set on one input_select serialize.
        prefix = "helper"
    elif resource_type in {
        "entity_registry_metadata",
        "entity_registry_availability",
        "entity_assistant_exposure",
    }:
        # HAMCP-069B: every registry-entry mutation for one entity shares the
        # same exclusive identity, so metadata, availability, and exposure
        # plans for one entity can never run concurrently.
        prefix = "entity_registry"
    elif resource_type == "label_registry_entry":
        prefix = "label_registry"
    elif resource_type == "config_entry_helper_options":
        # HAMCP-232: one exclusive identity per config entry.
        prefix = "config_entry"
    elif resource_type == "dashboard_metadata":
        # HAMCP-106: one exclusive identity per dashboard url_path.
        prefix = "dashboard_metadata"
    elif resource_type == "scene_configuration":
        # HAMCP-071: one exclusive identity per scene config id.
        prefix = "scene_configuration"
    else:
        raise ValueError("configuration resource type has no lock identity")
    key = f"{prefix}:{target_id.lower()}"
    _validate_key(key)
    return key


def helper_dependency_lock_key(entity_id: str) -> str:
    """Return the exact causal-dependency lock for one exact helper."""

    if not valid_entity_id(entity_id) or not entity_id.startswith(
        _DEPENDENCY_HELPER_PREFIXES
    ):
        raise ValueError("helper dependency identity is invalid")
    key = f"helper_dependency:{entity_id}"
    _validate_key(key)
    return key


def unconstrained_helper_dependency_lock_key() -> str:
    key = (
        "helper_dependency:"
        + UNCONSTRAINED_INPUT_BOOLEAN_DEPENDENCY
    )
    _validate_key(key)
    return key


def _automation_helper_dependency_locks(
    operation: PreparedConfigurationOperation,
) -> tuple[LockRequest, ...]:
    if operation.resource_type != "automation":
        return ()
    exact_helpers: set[str] = set()
    unconstrained = False
    configurations = (
        operation.current_config(),
        operation.proposed_config(),
    )
    for index, config in enumerate(configurations):
        if config is None:
            continue
        findings, dynamic, obligations = extract_document_with_obligations(
            source_type="automation",
            source_id=f"lock_projection_{index}",
            source_entity_id=None,
            source_name=None,
            source_state=None,
            config=config,
            secret="",
        )
        exact_helpers.update(
            item.target_entity_id
            for item in findings
            if item.target_entity_id.startswith(_DEPENDENCY_HELPER_PREFIXES)
            and item.relation not in _NON_CAUSAL_AUTOMATION_RELATIONS
        )
        for item in obligations:
            if item.coverage_failure_authority:
                # Failure authority precedes selector-scope narrowing. Any
                # retained exact IDs receive locks too, but a clipped or
                # contradictory record must also hold the global guard.
                exact_helpers.update(
                    entity_id
                    for entity_id in item.exact_entity_ids
                    if entity_id.startswith(_DEPENDENCY_HELPER_PREFIXES)
                )
                unconstrained = True
                continue
            if (
                item.obligation_kind == "structured_entity_reference"
                and item.relation in _NON_CAUSAL_AUTOMATION_RELATIONS
            ):
                # Literal service targets/action data describe the action and
                # are not causal helper reads.  Template-derived obligations
                # at the same paths can read a helper and must participate in
                # exact or conservative dependency locking.
                continue
            exact_helpers.update(
                entity_id
                for entity_id in item.exact_entity_ids
                if entity_id.startswith(_DEPENDENCY_HELPER_PREFIXES)
            )
            if (
                item.obligation_kind == "call_service_event_trigger"
                and item.outcome == "proven_target_exclusion"
            ):
                # HAMCP-145: the extractor proves this disjoint only for
                # input_boolean.  A filter that could still observe
                # input_select.select_option holds the guard; a filter
                # proven disjoint from both keeps the historical lock set.
                if not call_service_exclusions_cover_input_select(config):
                    unconstrained = True
                continue
            scope = item.target_selector_scope or "target_capable"
            if scope == "dependency_neutral":
                continue
            if scope == "closed_finite_candidates":
                continue
            domains = item.possible_entity_domains
            could_select_helper = bool(
                domains is None or _DEPENDENCY_HELPER_DOMAINS & set(domains)
            )
            if scope == "closed_entity_domains":
                unconstrained = bool(unconstrained or could_select_helper)
                continue
            # A target-capable or failed scope remains conservative even when
            # exact IDs survive as inclusion evidence.  Those IDs receive
            # exact locks above; the unresolved remainder receives the guard.
            unconstrained = True
    requests = [
        LockRequest(
            key=helper_dependency_lock_key(entity_id),
            scopes=(LockScope.RESOURCE,),
            mode=LockMode.EXCLUSIVE,
            reason_codes=(
                "automation_helper_dependency_mutation",
            ),
        )
        for entity_id in sorted(
            exact_helpers, key=lambda item: item.encode("utf-8")
        )
    ]
    if unconstrained:
        requests.append(
            LockRequest(
                key=unconstrained_helper_dependency_lock_key(),
                scopes=(LockScope.RESOURCE,),
                mode=LockMode.EXCLUSIVE,
                reason_codes=(
                    "unconstrained_helper_dependency_mutation",
                ),
            )
        )
    return tuple(requests)


def operation_lock_requests(
    operation: PreparedConfigurationOperation,
) -> tuple[LockRequest, ...]:
    """Return the exact resource, matching reload, and core lock graph."""

    reload_key = {
        "automation": "reload:automation",
        "script": "reload:script",
        "input_boolean": "reload:input_boolean",
        "input_number": "reload:input_number",
        # HAMCP-346: a storage helper update sends no reload; these keys keep
        # the uniform configuration lock graph, as for input_number.
        "timer": "reload:timer",
        "input_select": "reload:input_select",
        "input_text": "reload:input_text",
        "input_datetime": "reload:input_datetime",
        "input_button": "reload:input_button",
        "counter": "reload:counter",
        # HAMCP-069A-1 (owner direction, deviation V6): a registry update
        # needs no reload, but it keeps the uniform configuration lock graph
        # rather than a special-case path.
        "entity_registry_metadata": "reload:entity_registry_metadata",
        "entity_registry_availability": (
            "reload:entity_registry_availability"
        ),
        "entity_assistant_exposure": "reload:entity_assistant_exposure",
        "label_registry_entry": "reload:label_registry_entry",
        # HAMCP-232: the options submit reloads only its own entry.
        "config_entry_helper_options": "reload:config_entry_helper_options",
        # HAMCP-106: a metadata update needs no reload; uniform lock graph.
        "dashboard_metadata": "reload:dashboard_metadata",
        # HAMCP-071: Core's post-write hook reloads every homeassistant
        # scene, so a scene edit shares the scene reload identity.
        "scene_configuration": "reload:scene",
    }.get(operation.resource_type)
    if reload_key is None:
        raise ValueError("configuration resource type has no reload lock")

    return normalize_lock_requests(
        (
            LockRequest(
                key=resource_lock_key(
                    operation.resource_type, operation.target.target_id
                ),
                scopes=(LockScope.RESOURCE,),
                mode=LockMode.EXCLUSIVE,
                reason_codes=("configuration_target_mutation",),
            ),
            LockRequest(
                key=reload_key,
                scopes=(LockScope.RESOURCE,),
                mode=LockMode.SHARED,
                reason_codes=("matching_configuration_reload_dependency",),
            ),
            LockRequest(
                key="home_assistant:core",
                scopes=(LockScope.RESOURCE,),
                mode=LockMode.SHARED,
                reason_codes=("home_assistant_availability_dependency",),
            ),
            *_automation_helper_dependency_locks(operation),
            *_label_namespace_locks(operation),
        )
    )


def _label_namespace_locks(
    operation: PreparedConfigurationOperation,
) -> tuple[LockRequest, ...]:
    if operation.resource_type != "label_registry_entry":
        return ()
    return (
        LockRequest(
            key=LABEL_NAMESPACE_LOCK_KEY,
            scopes=(LockScope.RESOURCE,),
            mode=LockMode.EXCLUSIVE,
            reason_codes=("label_namespace_mutation",),
        ),
    )


def complete_configuration_lock_set(
    operations: tuple[PreparedConfigurationOperation, ...]
    | list[PreparedConfigurationOperation],
) -> tuple[LockRequest, ...]:
    """Calculate the complete 1-8 operation lock union before dispatch."""

    if not 1 <= len(operations) <= 8:
        raise ValueError("configuration sequence must contain 1 to 8 operations")
    operation_ids = [operation.operation_id for operation in operations]
    if len(operation_ids) != len(set(operation_ids)):
        raise ValueError("configuration operation IDs must be unique")
    targets = [
        resource_lock_key(
            operation.resource_type, operation.target.target_id
        )
        for operation in operations
    ]
    if len(targets) != len(set(targets)):
        raise ValueError("configuration targets must be unique")
    return normalize_lock_requests(
        request
        for operation in operations
        for request in operation_lock_requests(operation)
    )


def normalize_lock_requests(
    requests: Iterable[LockRequest],
) -> tuple[LockRequest, ...]:
    """Union duplicate evidence, apply exclusive dominance, and byte-sort."""

    merged: dict[
        str, tuple[set[LockScope], LockMode, set[str]]
    ] = {}
    for request in requests:
        _validate_key(request.key)
        if not request.scopes or not request.reason_codes:
            raise ValueError("lock evidence must not be empty")
        if any(not isinstance(scope, LockScope) for scope in request.scopes):
            raise ValueError("lock scope is invalid")
        if not isinstance(request.mode, LockMode):
            raise ValueError("lock mode is invalid")
        if any(not _valid_reason(code) for code in request.reason_codes):
            raise ValueError("lock reason code is invalid")
        scopes, mode, reasons = merged.get(
            request.key,
            (set(), LockMode.SHARED, set()),
        )
        scopes.update(request.scopes)
        reasons.update(request.reason_codes)
        if request.mode == LockMode.EXCLUSIVE:
            mode = LockMode.EXCLUSIVE
        merged[request.key] = scopes, mode, reasons
        if len(merged) > MAX_LOCK_TOKENS:
            raise ValueError("complete lock set exceeds the lock-token limit")

    result = []
    for key in sorted(merged, key=lambda item: item.encode("utf-8")):
        scopes, mode, reasons = merged[key]
        result.append(
            LockRequest(
                key=key,
                scopes=tuple(
                    sorted(scopes, key=lambda item: item.value.encode("utf-8"))
                ),
                mode=mode,
                reason_codes=tuple(
                    sorted(reasons, key=lambda item: item.encode("utf-8"))
                ),
            )
        )
    return tuple(result)


def lock_set_hash(requests: Iterable[LockRequest]) -> str:
    normalized = normalize_lock_requests(requests)
    return stable_hash(
        [
            {
                "key": request.key,
                "scopes": [scope.value for scope in request.scopes],
                "mode": request.mode.value,
                "reason_codes": list(request.reason_codes),
            }
            for request in normalized
        ]
    )


def _validate_key(value: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > 320
        or value.count(":") != 1
        or value != value.lower()
        or not _LOCK_KEY.fullmatch(value)
    ):
        raise ValueError("lock key is not canonical")


def _valid_reason(value: str) -> bool:
    return bool(
        isinstance(value, str)
        and 1 <= len(value) <= 96
        and value == value.lower()
        and value[0].isalpha()
        and value.replace("_", "a").isalnum()
    )
